"""mitmproxy addon: saves media responses to S3 as they stream to the browser,
and serves repeat requests from the bucket while fresh.

Nothing is held back: every origin response is streamed to the browser as it
arrives. For media, the stream passes through a Tee that keeps a copy (see
capture.py); once the copy is complete it is uploaded in the background.

Flow states carried in flow.metadata["s3mp_action"]:
  bypass      — not our business (non-GET, or a range we cannot answer)
  miss        — no usable cached copy; the origin response may be saved
  hit         — served straight from the bucket, or from a copy being saved
  revalidate  — stale copy exists; conditional request sent upstream
(absent)      — S3 is unavailable; plain passthrough
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Coroutine, Optional

# mitmproxy loads this file as a standalone module (__mitmproxy_script__),
# so package-relative imports fail. Bootstrap the package root from the
# script's own location, then import absolutely. Harmless when imported
# normally as s3_media_proxy.addon.
_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)
# mitmproxy runs this file again whenever it changes, but would go on using the
# other modules as they were when it started
if __name__.startswith("__mitmproxy_script__"):
    for _name in [n for n in sys.modules if n.startswith("s3_media_proxy.")]:
        del sys.modules[_name]

from mitmproxy import ctx, http
from mitmproxy.net import encoding

from s3_media_proxy.capture import (
    MEMORY_LIMIT,
    Partial,
    Tee,
    fetch_missing,
    forwardable,
)
from s3_media_proxy.config import Config
from s3_media_proxy.policy import (
    HostList,
    accept_allows,
    cache_key,
    cors_allows,
    freshness_lifetime,
    is_cacheable_request,
    is_cacheable_response,
    is_fresh,
    must_always_revalidate,
    parse_content_range,
    parse_range,
    replayable_headers,
    variant_key,
)
from s3_media_proxy.store import EntryUnusable, S3Store, StoreUnavailable

DEBUG_HEADER = "x-s3-media-cache"  # lowercase: mitmproxy logs a complaint
#                                          for uppercase headers on HTTP/2

PROBE_INTERVAL = 5.0  # seconds between checks while S3 is unavailable
SKIP_SECONDS = 600.0  # how long to leave a file alone after a failed download
UNFINISHED_SECONDS = 600.0  # keep a partial this long when seeding is off
# smallest piece of a half-saved file worth answering a player with; below it
# the player has caught up, and streaming from the origin serves it better
MIN_PARTIAL_READ = 256 * 1024


class MediaCacheAddon:
    def __init__(self, store: Optional[S3Store] = None,
                 config: Optional[Config] = None):
        self.config = config or Config.from_env()
        self.store = store or S3Store(self.config)
        self._no_cache = HostList(self.config.no_cache_hosts)
        self._ok = False  # S3 is answering; only the probe sets it
        self._probing = False
        self._partials: dict[str, Partial] = {}  # by cache key
        self._live: dict[str, tuple[Partial, Tee]] = {}  # by flow id
        self._storing: dict[str, int] = {}  # cache key -> size
        self._skip_until: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()
        self.seeding = self.config.seed_ranges and \
            self.config.seed_concurrency > 0
        seeds = max(1, self.config.seed_concurrency)
        # separate pools, so that slow transfers never delay the lookups
        # requests are waiting on, which would look like S3 not answering
        self._lookups = ThreadPoolExecutor(16, "s3mp-lookup")
        self._reads = ThreadPoolExecutor(8, "s3mp-read")
        self._uploads = ThreadPoolExecutor(4, "s3mp-upload")
        self._seeds = ThreadPoolExecutor(seeds, "s3mp-seed")
        self._seed_sem = asyncio.Semaphore(seeds)
        self.stats = {"hit": 0, "hit-range": 0, "miss": 0, "revalidated": 0,
                      "bypass": 0, "seeded": 0, "seed-failed": 0,
                      "seeded_bytes": 0, "stored_bytes": 0, "served_bytes": 0}

    # -- lifecycle ----------------------------------------------------------

    def running(self) -> None:
        self._probe_store()

    def done(self) -> None:
        for task in self._tasks:
            task.cancel()
        for partial in self._partials.values():
            partial.cancel.set()
        for pool in (self._lookups, self._reads, self._uploads, self._seeds):
            pool.shutdown(wait=False, cancel_futures=True)
        ctx.log.info(f"s3-media-proxy stats: {self.stats}")

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        """Run in the background. The loop itself only keeps weak references
        to tasks, so they are held here until they finish."""
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- S3 availability ----------------------------------------------------

    async def _lookup(self, fn: Callable[..., Any], *args: Any) -> Any:
        """A store call that a request is waiting on."""
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(self._lookups, fn, *args),
                # the store's own timeouts apply to each network step; this
                # bounds the whole call
                self.config.s3_timeout * 2)
        except asyncio.TimeoutError:
            raise StoreUnavailable("timed out") from None

    def _store_failed(self, exc: object) -> None:
        """Stop consulting S3 until a probe succeeds, so that one outage costs
        the requests in flight a short wait and later ones nothing."""
        if self._ok:
            ctx.log.warn(f"s3-media-proxy: S3 unavailable, proxying only: {exc}")
        self._ok = False
        self._probe_store()

    def _probe_store(self) -> None:
        if not self._probing:
            self._probing = True
            self._spawn(self._probe())

    async def _probe(self) -> None:
        reported = False
        try:
            while True:
                try:
                    await self._lookup(self.store.ensure_bucket)
                except StoreUnavailable as exc:
                    if not reported:
                        ctx.log.warn(f"s3-media-proxy: waiting for S3: {exc}")
                        reported = True
                    await asyncio.sleep(PROBE_INTERVAL)
                    continue
                self._ok = True
                ctx.log.info(
                    f"s3-media-proxy: bucket '{self.config.bucket}' ready at "
                    f"{self.config.endpoint}")
                return
        finally:
            self._probing = False

    # -- answering from the cache -------------------------------------------

    def _action(self, flow: http.HTTPFlow) -> Optional[str]:
        return flow.metadata.get("s3mp_action")

    def _answer(self, flow: http.HTTPFlow, headers: dict[str, str],
                body: bytes, outcome: str,
                span: Optional[tuple[int, int]] = None) -> None:
        """Respond with a whole body, or with `body` as the part of a file
        that starts at span[0] of span[1] total bytes."""
        response = http.Response.make(
            206 if span else 200, body, replayable_headers(headers))
        if span:
            start, total = span
            response.headers["Content-Range"] = \
                f"bytes {start}-{start + len(body) - 1}/{total}"
            response.headers["Accept-Ranges"] = "bytes"
        response.headers[DEBUG_HEADER] = outcome
        flow.response = response
        flow.metadata["s3mp_action"] = "hit"
        self.stats[outcome] += 1
        self.stats["served_bytes"] += len(body)

    def _range_limit(self, flow: http.HTTPFlow) -> Optional[int]:
        """Browser media players ask for everything from here to the end on
        each seek, then follow up by themselves when they get less. Other
        clients (curl, scrapers) would take a short reply for the whole."""
        dest = flow.request.headers.get("sec-fetch-dest", "")
        if dest in ("video", "audio"):
            return self.config.range_chunk_bytes
        return None

    async def _find(self, flow: http.HTTPFlow) -> Optional[dict[str, Any]]:
        """The stored entry this request may be answered with. Also settles
        the key under which a fresh copy would be stored."""
        req = flow.request
        accept = req.headers.get("accept")
        key = cache_key(req.pretty_url)
        meta = await self._lookup(self.store.get_meta, key)
        if meta is not None and not accept_allows(meta, accept):
            key = variant_key(key, accept)
            meta = await self._lookup(self.store.get_meta, key)
        flow.metadata["s3mp_key"] = key
        if meta is not None and not cors_allows(
                meta.get("headers", {}), req.headers.get("origin")):
            return None
        return meta

    # -- hooks ---------------------------------------------------------------

    async def request(self, flow: http.HTTPFlow) -> None:
        req = flow.request
        if not is_cacheable_request(req.method, req.scheme) or \
                req.pretty_host in self._no_cache:
            flow.metadata["s3mp_action"] = "bypass"
            return
        if not self._ok:
            return
        # as the browser sent them; a revalidation adds conditions below
        flow.metadata["s3mp_request_headers"] = forwardable(
            req.headers.items(multi=True))
        try:
            meta = await self._find(flow)
            handle = self._request_range if "range" in req.headers \
                else self._request_full
            try:
                await handle(flow, meta)
            except EntryUnusable:  # its body is gone: store it anew
                await handle(flow, None)
        except StoreUnavailable as exc:
            flow.metadata.pop("s3mp_action", None)
            self._store_failed(exc)

    async def _request_range(self, flow: http.HTTPFlow,
                             meta: Optional[dict[str, Any]]) -> None:
        """Video players stream and seek with ranges. They are served from the
        bucket whenever an entry exists and the origin didn't demand
        per-request revalidation (no-cache): media CDN bodies are effectively
        immutable, and a 304 cannot be turned into a 206."""
        key = flow.metadata["s3mp_key"]
        wanted = flow.request.headers["range"]
        limit = self._range_limit(flow)

        if meta is None:
            flow.metadata["s3mp_action"] = "miss"
            partial = self._partials.get(key)
            # a player returning to a file that is still being saved gets the
            # part already here, rather than downloading it again
            if limit and partial and partial.total and cors_allows(
                    partial.headers, flow.request.headers.get("origin")):
                span = parse_range(wanted, partial.total)
                if span is None:
                    return
                length = min(limit, span[1] - span[0] + 1)
                body = partial.read(span[0], length)
                if len(body) >= min(MIN_PARTIAL_READ, length):
                    self._answer(flow, partial.headers, body, "hit-range",
                                 (span[0], partial.total))
            return

        flow.metadata["s3mp_action"] = "bypass"
        if must_always_revalidate(meta.get("cache_control")):
            return
        total = meta.get("size")
        if total is None:  # entry written before size was tracked
            total = await self._lookup(self.store.head_body, key)
        span = parse_range(wanted, total)
        if span is None:
            return  # unsatisfiable or multi-range: the origin's business
        start, end = span
        if limit:
            end = min(end, start + limit - 1)
        body = await self._read_body(
            self.store.get_body_range, end - start + 1, key, start, end)
        self._answer(flow, meta.get("headers", {}), body, "hit-range",
                     (start, total))

    async def _request_full(self, flow: http.HTTPFlow,
                            meta: Optional[dict[str, Any]]) -> None:
        if meta is None:
            flow.metadata["s3mp_action"] = "miss"
            return
        # read before asking the origin whether it is current: once the
        # origin has answered "yes" there is no other way to get the file
        body = await self._read_body(
            self.store.get_body, meta.get("size") or 0,
            flow.metadata["s3mp_key"])
        # no-cache directives force revalidation even within freshness
        if not must_always_revalidate(meta.get("cache_control")) and is_fresh(
            meta.get("expires_at")
        ):
            self._answer(flow, meta.get("headers", {}), body, "hit")
            return
        flow.metadata["s3mp_action"] = "revalidate"
        flow.metadata["s3mp_stored"] = (meta, body)
        for name in ("if-none-match", "if-modified-since"):
            # the browser's own conditions are about its copy, not ours
            flow.request.headers.pop(name, None)
        if meta.get("etag"):
            flow.request.headers["if-none-match"] = meta["etag"]
        if meta.get("last_modified"):
            flow.request.headers["if-modified-since"] = meta["last_modified"]

    async def _read_body(self, fn: Callable[..., bytes], size: int,
                         *args: Any) -> bytes:
        """Small reads are bounded like a lookup. A big one may rightly take
        longer; the store still gives up when the data stops coming."""
        if size <= self.config.range_chunk_bytes:
            return await self._lookup(fn, *args)
        return await asyncio.get_running_loop().run_in_executor(
            self._reads, fn, *args)

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        """Runs when the origin's headers arrive, before anything is sent to
        the browser. Everything streams from here on: holding a response back
        until it is complete freezes event streams and fills memory."""
        action, response = self._action(flow), flow.response
        assert response is not None
        if action == "hit" or response.status_code < 200:
            return
        if action == "revalidate" and response.status_code == 304:
            return  # bodyless; response() puts the stored copy in its place
        flow.metadata.pop("s3mp_stored", None)  # outdated: free the memory
        tee = self._open_capture(flow) if action in ("miss", "revalidate") \
            else None
        response.stream = tee or True
        outcome = "miss" if tee else "bypass"
        response.headers[DEBUG_HEADER] = outcome
        self.stats[outcome] += 1

    async def response(self, flow: http.HTTPFlow) -> None:
        if flow.id in self._live:
            self._close_capture(flow, finished=True)
        elif self._action(flow) == "revalidate" and \
                flow.response is not None and \
                flow.response.status_code == 304:
            self._serve_revalidated(flow)

    def error(self, flow: http.HTTPFlow) -> None:
        """The browser went away or the origin broke off, partway."""
        flow.metadata.pop("s3mp_stored", None)
        self._close_capture(flow, finished=False)

    def _serve_revalidated(self, flow: http.HTTPFlow) -> None:
        """304 on a revalidation: serve the stored copy as a full 200. The
        browser may have nothing of its own to pair with the 304."""
        response = flow.response
        assert response is not None
        meta, body = flow.metadata.pop("s3mp_stored")
        # refresh freshness from the 304's headers if the origin sent new
        # ones, else start the old window again from now (a 304 means the
        # stored copy is still current).
        now = time.time()
        lifetime = freshness_lifetime(
            response.headers.get("cache-control"),
            response.headers.get("expires"),
            response.headers.get("date"),
        )
        if lifetime is not None:
            if response.headers.get("cache-control"):
                meta["cache_control"] = response.headers["cache-control"]
        elif meta.get("expires_at") is not None:
            lifetime = max(0.0, meta["expires_at"] - meta.get("stored_at", now))
        meta["expires_at"] = None if lifetime is None else now + lifetime
        meta["stored_at"] = now
        meta["headers"] = replayable_headers(meta.get("headers", {}))
        self._answer(flow, meta["headers"], body, "revalidated")
        self._spawn(self._touch(flow.metadata["s3mp_key"], meta))

    async def _touch(self, key: str, meta: dict[str, Any]) -> None:
        try:
            await self._lookup(self.store.touch_meta, key, meta)
        except EntryUnusable as exc:  # the next request asks the origin again
            ctx.log.warn(f"s3-media-proxy: not updated: {exc}")
        except StoreUnavailable as exc:
            self._store_failed(exc)

    # -- saving what streams past --------------------------------------------

    def _open_capture(self, flow: http.HTTPFlow) -> Optional[Tee]:
        """Decide whether to keep a copy of this response, and where in the
        file its bytes belong."""
        response, key = flow.response, flow.metadata["s3mp_key"]
        assert response is not None
        # a name that turned out to lead to an excluded address; behind another
        # proxy the address is that proxy's and says nothing
        server = flow.server_conn
        if server.peername and not server.via and \
                server.peername[0] in self._no_cache:
            return None
        start, total = 0, None
        encoded = response.headers.get(
            "content-encoding", "identity").lower() != "identity"
        if response.status_code == 206:
            part = parse_content_range(response.headers.get("content-range"))
            if part is None or encoded:
                return None
            start, _, total = part
        elif response.status_code == 200:
            length = response.headers.get("content-length", "")
            total = int(length) if length.isdigit() else None
        else:
            return None
        if total == 0 or key in self._storing or not is_cacheable_response(
            flow.request.pretty_url, 200,
            response.headers.get("content-type"),
            response.headers.get("cache-control"),
            self.config.content_types, total or 0,
            self.config.max_cache_bytes,
        ):
            return None

        headers = dict(response.headers.items())
        partial = self._partials.get(key)
        if partial and not partial.same_file(total, headers):
            self._drop(partial)
            partial = None
        if partial is None:
            spooled = sum(self._storing.values()) + sum(
                p.total or p.held for p in self._partials.values())
            if spooled + (total or 0) > self.config.spool_max_bytes:
                return None
            partial = self._partials[key] = Partial(key, total)
        partial.describe(flow.request.pretty_url, headers,
                         flow.metadata["s3mp_request_headers"])
        # the browser is fetching this file itself again
        partial.cancel.set()
        partial.active += 1
        tee = Tee(partial, start, self.config.max_cache_bytes)
        self._live[flow.id] = (partial, tee)
        return tee

    def _close_capture(self, flow: http.HTTPFlow, finished: bool) -> None:
        """A response that was being saved has ended. Upload the file if that
        completed it, otherwise see to the rest once the browser is done."""
        entry = self._live.pop(flow.id, None)
        if entry is None:
            return
        partial, tee = entry
        partial.active -= 1
        if self._partials.get(partial.key) is not partial:
            return  # replaced by a newer version, or already being stored
        if partial.total is None:
            if not finished or tee.broken or not tee.offset:
                # without a length there is no telling what is missing
                if not partial.active:
                    self._drop(partial)
                return
            partial.total = tee.offset
        if partial.complete:
            self._begin_store(partial)
        elif partial.active:
            return  # another response is still adding to it
        elif partial.encoded:
            self._drop(partial)
        else:
            partial.cancel = cancel = threading.Event()
            self._spawn(self._complete(partial, cancel))

    def _drop(self, partial: Partial) -> None:
        if self._partials.get(partial.key) is partial:
            del self._partials[partial.key]
        partial.cancel.set()
        partial.close()

    async def _complete(self, partial: Partial,
                        cancel: threading.Event) -> None:
        """Download the part of the file the browser skipped. `cancel` is set
        as soon as the browser comes back for the file."""
        if not self.seeding:
            await asyncio.sleep(UNFINISHED_SECONDS)
            if not cancel.is_set():
                self._drop(partial)
            return
        await asyncio.sleep(self.config.seed_idle)
        if cancel.is_set():
            return
        now = time.monotonic()
        self._skip_until = {
            k: t for k, t in self._skip_until.items() if t > now}
        if partial.key in self._skip_until:
            self._drop(partial)
            return

        def log(message: str) -> None:
            ctx.log.info(f"s3-media-proxy: {partial.url[:100]}: {message}")

        async with self._seed_sem:
            if cancel.is_set():
                return
            before = partial.held
            done = await asyncio.get_running_loop().run_in_executor(
                self._seeds, fetch_missing, partial,
                self.config.seed_attempts, not ctx.options.ssl_insecure,
                cancel, log)
        fetched = max(0, partial.held - before)
        self.stats["seeded_bytes"] += fetched
        if self._partials.get(partial.key) is not partial:
            return
        if done and partial.complete:
            self.stats["seeded"] += 1
            log(f"fetched the remaining {fetched} of {partial.total} bytes")
            self._begin_store(partial)
        elif not cancel.is_set():
            self.stats["seed-failed"] += 1
            self._skip_until[partial.key] = time.monotonic() + SKIP_SECONDS
            self._drop(partial)

    def _begin_store(self, partial: Partial) -> None:
        self._partials.pop(partial.key, None)
        partial.cancel.set()
        partial.seal()
        self._storing[partial.key] = partial.total or 0
        self._spawn(self._store(partial))

    async def _store(self, partial: Partial) -> None:
        try:
            size = await asyncio.get_running_loop().run_in_executor(
                self._uploads, self._upload, partial)
            self.stats["stored_bytes"] += size
        except StoreUnavailable as exc:
            ctx.log.warn(f"s3-media-proxy: store failed: {exc}")
            self._store_failed(exc)
        except Exception as exc:  # e.g. a body that does not decode
            ctx.log.warn(
                f"s3-media-proxy: not stored: {partial.url[:100]}: {exc}")
        finally:
            partial.close()
            self._storing.pop(partial.key, None)

    def _upload(self, partial: Partial) -> int:
        headers, size = partial.headers, partial.total
        assert size is not None
        now = time.time()
        lifetime = freshness_lifetime(
            headers.get("cache-control"), headers.get("expires"),
            headers.get("date"))
        meta = {
            "url": partial.url,  # the real (signed) URL, for the gallery
            "status": 200,
            "size": size,
            "stored_at": now,
            "expires_at": (now + lifetime) if lifetime is not None else None,
            "etag": headers.get("etag"),
            "last_modified": headers.get("last-modified"),
            "content_type": headers.get("content-type"),
            "cache_control": headers.get("cache-control"),
            "headers": replayable_headers(headers),
        }
        if partial.encoded or size <= MEMORY_LIMIT:
            partial.file.seek(0)
            body = partial.file.read()
            if partial.encoded:  # text formats (svg): stored decoded
                decoded = encoding.decode(body, headers["content-encoding"])
                body = decoded.encode() if isinstance(decoded, str) else decoded
                meta["size"] = len(body)
            self.store.put(partial.key, meta, body)
        else:
            self.store.put_stream(partial.key, meta, partial.file, size)
        return meta["size"]


addons = [MediaCacheAddon()]
