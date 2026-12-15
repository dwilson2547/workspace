"""mitmproxy addon: intercepts media responses, tees them to S3, and serves
repeat requests from the bucket while fresh.

Flow states carried in flow.metadata["s3mp_action"]:
  bypass      — not our business (non-GET, Range, non-media, no-store)
  miss        — no cached copy; origin response will be teed to S3
  hit         — served straight from the bucket (fresh copy)
  revalidate  — stale copy exists; conditional request sent upstream
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import urllib.request
from typing import Any, Optional

# mitmproxy loads this file as a standalone module (__mitmproxy_script__),
# so package-relative imports fail. Bootstrap the package root from the
# script's own location, then import absolutely. Harmless when imported
# normally as s3_media_proxy.addon.
_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from mitmproxy import ctx, http

from s3_media_proxy.config import Config
from s3_media_proxy.policy import (
    HOP_BY_HOP,
    cache_key,
    freshness_lifetime,
    is_cacheable_request,
    is_cacheable_response,
    is_fresh,
    looks_like_media,
    must_always_revalidate,
    parse_range,
)
from s3_media_proxy.store import S3Store, StoreUnavailable

DEBUG_HEADER = "x-s3-media-cache"  # lowercase: mitmproxy logs a complaint
#                                          for uppercase headers on HTTP/2
SEED_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120 Safari/537.36"
)


class MediaCacheAddon:
    def __init__(self, store: Optional[S3Store] = None,
                 config: Optional[Config] = None):
        self.config = config or Config.from_env()
        self.store = store or S3Store(self.config)
        self._ok = False
        self._seeding: set[str] = set()
        self._seed_skip: set[str] = set()  # URLs proven not worth caching
        self._seed_sem = asyncio.Semaphore(self.config.seed_concurrency)
        self.stats = {"hit": 0, "hit-range": 0, "miss": 0, "revalidated": 0,
                      "bypass": 0, "seeded": 0, "seed-skipped": 0,
                      "stored_bytes": 0, "served_bytes": 0}

    # -- lifecycle ----------------------------------------------------------

    def load(self, loader: Any) -> None:
        try:
            self.store.ensure_bucket()
            self._ok = True
            ctx.log.info(
                f"s3-media-proxy: bucket '{self.config.bucket}' ready at "
                f"{self.config.endpoint}"
            )
        except StoreUnavailable as exc:
            self._ok = False
            ctx.log.warn(f"s3-media-proxy: S3 unavailable, proxying only: {exc}")

    # -- helpers ------------------------------------------------------------

    def _action(self, flow: http.HTTPFlow) -> Optional[str]:
        return flow.metadata.get("s3mp_action")

    def _serve_from_cache(self, flow: http.HTTPFlow, meta: dict[str, Any],
                          body: bytes, outcome: str) -> None:
        headers = {
            k: v for k, v in meta.get("headers", {}).items()
            if k.lower() not in HOP_BY_HOP
        }
        flow.response = http.Response.make(
            meta.get("status", 200), body, headers
        )
        flow.response.headers[DEBUG_HEADER] = outcome
        self.stats[outcome] = self.stats.get(outcome, 0) + 1
        self.stats["served_bytes"] += len(body)

    def _serve_range_from_cache(self, flow: http.HTTPFlow, meta: dict[str, Any],
                                start: int, end: int, total: int,
                                body: bytes) -> None:
        """Serve one byte range as a 206 slice of the cached full body."""
        headers = {
            k: v for k, v in meta.get("headers", {}).items()
            if k.lower() not in HOP_BY_HOP
        }
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        headers["Accept-Ranges"] = "bytes"
        headers.pop("Content-Length", None)
        flow.response = http.Response.make(206, body, headers)
        flow.response.headers[DEBUG_HEADER] = "hit-range"
        self.stats["hit-range"] += 1
        self.stats["served_bytes"] += len(body)

    def _storeable_meta(self, flow: http.HTTPFlow, response: http.Response,
                        body_len: int, lifetime: Optional[float]) -> dict[str, Any]:
        now = time.time()
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in HOP_BY_HOP}
        return {
            "url": flow.request.pretty_url,
            "status": response.status_code,
            "size": body_len,
            "stored_at": now,
            "expires_at": (now + lifetime) if lifetime is not None else None,
            "etag": response.headers.get("etag"),
            "last_modified": response.headers.get("last-modified"),
            "content_type": response.headers.get("content-type"),
            "cache_control": response.headers.get("cache-control"),
            "headers": headers,
        }

    # -- streaming ------------------------------------------------------------

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        """Runs when origin response headers arrive, before anything is sent
        to the browser. For range-bypassed media (uncached videos being
        streamed past), switch the response into streaming mode: the browser
        gets bytes as they arrive from the origin instead of waiting for
        mitmproxy to buffer the whole file. The background seed captures the
        full body for the cache independently."""
        if not self._ok:
            return
        req = flow.request
        if self._action(flow) == "bypass" and req.headers.get("range"):
            resp = flow.response
            if resp is not None and resp.status_code in (200, 206):
                resp.stream = True
                resp.headers[DEBUG_HEADER] = "bypass"

    # -- hooks ---------------------------------------------------------------

    async def request(self, flow: http.HTTPFlow) -> None:
        if not self._ok:
            return
        req = flow.request
        if not is_cacheable_request(req.method, req.scheme):
            flow.metadata["s3mp_action"] = "bypass"
            return
        range_value = req.headers.get("range")
        key = cache_key(req.pretty_url)
        flow.metadata["s3mp_key"] = key

        try:
            meta = await asyncio.to_thread(self.store.get_meta, key)
        except StoreUnavailable as exc:
            ctx.log.warn(f"s3-media-proxy: meta lookup failed: {exc}")
            return  # passthrough; upstream tee may also fail and warn

        # Range request: video players stream/seek this way. Ranges are
        # served from the bucket whenever an entry exists and the origin
        # didn't demand per-request revalidation (no-cache) — media CDN
        # bodies are effectively immutable, and range revalidation would
        # require serving a 206 against a 304, which HTTP doesn't express.
        if range_value:
            if meta is not None and \
                    not must_always_revalidate(meta.get("cache_control")):
                total = meta.get("size")
                if total is None:  # entry written before size was tracked
                    try:
                        total = await asyncio.to_thread(
                            self.store.head_body, key)
                    except StoreUnavailable as exc:
                        ctx.log.warn(f"s3-media-proxy: head failed: {exc}")
                        return
                rng = parse_range(range_value, total)
                if rng is not None:
                    start, end = rng
                    try:
                        body = await asyncio.to_thread(
                            self.store.get_body_range, key, start, end)
                    except StoreUnavailable as exc:
                        ctx.log.warn(
                            f"s3-media-proxy: range body fetch failed: {exc}")
                        return
                    flow.metadata["s3mp_action"] = "hit"
                    self._serve_range_from_cache(
                        flow, meta, start, end, total, body)
                    return
                # unsatisfiable/multi-range: fall through to origin
            elif meta is None and self.config.seed_ranges and \
                    key not in self._seed_skip:
                # not cached yet: seed the full body in the background so
                # subsequent range requests (and scrubbing) come from S3
                asyncio.get_running_loop().create_task(
                    self._seed(req.pretty_url)
                )
            flow.metadata["s3mp_action"] = "bypass"
            return

        if meta is None:
            flow.metadata["s3mp_action"] = "miss"
            return

        # no-cache directives force revalidation even within freshness
        if not must_always_revalidate(meta.get("cache_control")) and is_fresh(
            meta.get("expires_at")
        ):
            try:
                body = await asyncio.to_thread(self.store.get_body, key)
            except StoreUnavailable as exc:
                ctx.log.warn(f"s3-media-proxy: body fetch failed: {exc}")
                return
            flow.metadata["s3mp_action"] = "hit"
            self._serve_from_cache(flow, meta, body, "hit")
            return

        # stale (or no-cache): revalidate against the origin
        flow.metadata["s3mp_action"] = "revalidate"
        flow.metadata["s3mp_meta"] = meta
        if meta.get("etag"):
            req.headers["if-none-match"] = meta["etag"]
        if meta.get("last_modified"):
            req.headers["if-modified-since"] = meta["last_modified"]

    # -- range seeding -------------------------------------------------------

    async def _seed(self, url: str) -> None:
        """Fetch the full body of a range-requested media URL once, directly
        from the origin, and store it. The triggering request itself goes to
        the origin normally; this makes every later range request cacheable.
        Concurrency is capped so a fast scroll through many videos doesn't
        saturate the connection with parallel full-file fetches.

        A URL that turns out uncacheable (non-media, too big, error) is
        remembered in _seed_skip for the rest of the session — otherwise
        every range request of a long video would re-trigger a doomed
        full-file download and eat the connection."""
        key = cache_key(url)
        if key in self._seeding or key in self._seed_skip:
            return
        self._seeding.add(key)
        stored = False
        try:
            async with self._seed_sem:
                stored = await asyncio.to_thread(self._seed_sync, url)
        except Exception as exc:  # never break the event loop
            ctx.log.warn(f"s3-media-proxy: seed failed for {url}: {exc}")
        finally:
            self._seeding.discard(key)
        if not stored:
            self._seed_skip.add(key)
            self.stats["seed-skipped"] += 1

    def _seed_preflight(self, url: str) -> Optional[bool]:
        """HEAD the URL and decide without committing download bandwidth.
        True: worth fetching. False: definitely not cacheable. None: HEAD
        unhelpful — fall through to a capped GET.

        A rejected HEAD (403/405) does NOT mean the file is uncacheable:
        many CDNs only allow GET/OPTIONS (bunkr's is one). Only a
        successful HEAD with definitive signals (wrong type, over-cap
        size) rules the URL out; anything else defers to the GET."""
        req = urllib.request.Request(
            url, method="HEAD",
            headers={"User-Agent": SEED_UA, "Accept": "*/*"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as head:
                if head.status != 200:
                    return None  # HEAD rejected — the GET decides
                ct = head.headers.get("Content-Type")
                if ct and not looks_like_media(url, ct,
                                               self.config.content_types):
                    return False
                cl = head.headers.get("Content-Length")
                if cl:
                    try:
                        if int(cl) > self.config.max_cache_bytes:
                            return False
                    except ValueError:
                        pass
                return True
        except Exception:
            return None  # HEAD unsupported or transient — the GET decides

    def _seed_sync(self, url: str) -> bool:
        """Download the full body, resuming from the byte offset when an
        attempt is interrupted (CDN resets and stalls are routine for big
        files on throttled hosts). Buffers to disk (spills past 64 MB), so
        a near-cap video never sits whole in RAM."""
        key = cache_key(url)
        if self.store.get_meta(key) is not None:
            return True  # raced with a normal full GET; already cached
        if self._seed_preflight(url) is False:
            ctx.log.info(
                f"s3-media-proxy: seed skipped (HEAD says uncacheable) "
                f"{url[:100]}"
            )
            return False

        import tempfile

        max_bytes = self.config.max_cache_bytes
        buf = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
        received = 0
        expected: Optional[int] = None
        content_type: Optional[str] = None
        resp_headers: Any = None

        for attempt in range(1, self.config.seed_attempts + 1):
            headers = {"User-Agent": SEED_UA, "Accept": "*/*"}
            if received:
                # resume from where the last attempt was cut off
                headers["Range"] = f"bytes={received}-"
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=120) as resp:
                    if resp.status not in (200, 206):
                        ctx.log.info(
                            f"s3-media-proxy: seed aborted "
                            f"(HTTP {resp.status}) {url[:100]}")
                        return False
                    if resp.status == 206 and received:
                        pass  # resumed as asked
                    elif resp.status == 206 and not received:
                        ctx.log.info(
                            f"s3-media-proxy: seed aborted (unexpected 206) "
                            f"{url[:100]}")
                        return False
                    elif received:
                        # origin ignored the Range: start over
                        buf.seek(0)
                        buf.truncate()
                        received = 0
                    ct = resp.headers.get("Content-Type")
                    if not looks_like_media(url, ct,
                                            self.config.content_types):
                        ctx.log.info(
                            f"s3-media-proxy: seed skipped (not media) "
                            f"{url[:100]}")
                        return False
                    content_type = ct
                    resp_headers = dict(resp.headers.items())
                    cl = resp.headers.get("Content-Length")
                    total: Optional[int] = None
                    cr = resp.headers.get("Content-Range")
                    if resp.status == 206 and cr and "/" in cr:
                        try:
                            total = int(cr.rsplit("/", 1)[1])
                        except ValueError:
                            total = None
                    elif cl:
                        try:
                            total = int(cl)
                        except ValueError:
                            total = None
                    if total is not None:
                        if total > max_bytes:
                            ctx.log.info(
                                f"s3-media-proxy: seed skipped "
                                f"({total} bytes over cap) {url[:100]}")
                            return False
                        expected = total
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        received += len(chunk)
                        if received > max_bytes:
                            ctx.log.info(
                                f"s3-media-proxy: seed skipped (over cap, no "
                                f"Content-Length) {url[:100]}")
                            return False
                        buf.write(chunk)
                if expected is None or received >= expected:
                    break  # complete
                ctx.log.warn(
                    f"s3-media-proxy: seed attempt {attempt} short read "
                    f"({received}/{expected} bytes), resuming {url[:100]}")
            except Exception as exc:
                if received and attempt < self.config.seed_attempts:
                    time.sleep(min(attempt, 3))  # brief backoff before resume
                    ctx.log.warn(
                        f"s3-media-proxy: seed attempt {attempt} interrupted "
                        f"at {received} bytes ({exc}); resuming {url[:100]}")
                    continue
                if received:
                    ctx.log.warn(
                        f"s3-media-proxy: seed failed after {attempt} "
                        f"attempts, {received} bytes ({exc}) {url[:100]}")
                    return False
                # nothing received at all — could be transient
                if attempt < self.config.seed_attempts:
                    continue
                ctx.log.warn(
                    f"s3-media-proxy: seed failed ({exc}) {url[:100]}")
                return False
        else:
            ctx.log.warn(
                f"s3-media-proxy: seed incomplete after "
                f"{self.config.seed_attempts} attempts, giving up on "
                f"{url[:100]}")
            return False

        now = time.time()
        lifetime = freshness_lifetime(
            resp_headers.get("Cache-Control") if resp_headers else None,
            resp_headers.get("Expires") if resp_headers else None,
            resp_headers.get("Date") if resp_headers else None,
        )
        meta = {
            "url": url,
            "status": 200,
            "size": received,
            "stored_at": now,
            "expires_at": (now + lifetime) if lifetime is not None else None,
            "etag": (resp_headers or {}).get("ETag"),
            "last_modified": (resp_headers or {}).get("Last-Modified"),
            "content_type": content_type,
            "cache_control": (resp_headers or {}).get("Cache-Control"),
            "headers": {k: v for k, v in (resp_headers or {}).items()
                        if k.lower() not in HOP_BY_HOP},
        }
        meta["url"] = url  # keep the real (tokened) URL for the gallery
        self.store.put_stream(key, meta, buf, received)
        buf.close()
        self.stats["seeded"] += 1
        self.stats["stored_bytes"] += received
        ctx.log.info(
            f"s3-media-proxy: seeded {url[:100]} ({received} bytes)"
        )
        return True

    async def response(self, flow: http.HTTPFlow) -> None:
        if not self._ok:
            return
        action = self._action(flow)
        response = flow.response
        assert response is not None

        # already served from the bucket by the request hook
        if action == "hit":
            return

        # request was judged not ours (Range, non-GET, ...): the response
        # must not be teed either
        if action == "bypass":
            response.headers.setdefault(DEBUG_HEADER, "bypass")
            return

        # 304 from origin on a revalidation: serve the stored copy back as a
        # full 200 — the browser may not have anything cached to pair with
        # the 304, and we are its cache.
        if action == "revalidate" and response.status_code == 304:
            meta = flow.metadata.get("s3mp_meta")
            if not meta:
                return
            key = flow.metadata.get("s3mp_key") or \
                cache_key(flow.request.pretty_url)
            try:
                body = await asyncio.to_thread(self.store.get_body, key)
            except StoreUnavailable as exc:
                ctx.log.warn(f"s3-media-proxy: revalidate body fetch failed: {exc}")
                return
            # refresh freshness from the 304's headers if the origin sent new
            # ones, else keep the old window extended from now (a 304 means
            # the stored copy is still current).
            new_lifetime = freshness_lifetime(
                response.headers.get("cache-control"),
                response.headers.get("expires"),
                response.headers.get("date"),
            )
            if new_lifetime is not None:
                meta["expires_at"] = time.time() + new_lifetime
                if response.headers.get("cache-control"):
                    meta["cache_control"] = response.headers["cache-control"]
            elif meta.get("expires_at") is not None:
                meta["expires_at"] = time.time() + max(
                    0.0,
                    (meta.get("expires_at", 0) or 0)
                    - (meta.get("stored_at", time.time())),
                )
            meta["stored_at"] = time.time()
            try:
                await asyncio.to_thread(self.store.touch_meta, key, meta)
            except StoreUnavailable as exc:
                ctx.log.warn(f"s3-media-proxy: meta refresh failed: {exc}")
            self._serve_from_cache(flow, meta, body, "revalidated")
            return

        # everything else: decide whether to tee this response to S3
        cacheable = is_cacheable_response(
            flow.request.pretty_url,
            response.status_code,
            response.headers.get("content-type"),
            response.headers.get("cache-control"),
            self.config.content_types,
            len(response.content or b""),
            self.config.max_cache_bytes,
        )
        if not cacheable:
            flow.metadata["s3mp_action"] = "bypass"
            self.stats["bypass"] += 1
            response.headers.setdefault(DEBUG_HEADER, "bypass")
            return

        body = response.content or b""
        key = flow.metadata.get("s3mp_key") or \
            cache_key(flow.request.pretty_url)
        meta = self._storeable_meta(
            flow, response, len(body),
            freshness_lifetime(
                response.headers.get("cache-control"),
                response.headers.get("expires"),
                response.headers.get("date"),
            ),
        )
        try:
            await asyncio.to_thread(self.store.put, key, meta, body)
        except StoreUnavailable as exc:
            ctx.log.warn(f"s3-media-proxy: store failed: {exc}")
            response.headers[DEBUG_HEADER] = "store-failed"
            return
        flow.metadata["s3mp_action"] = "miss"
        self.stats["miss"] += 1
        self.stats["stored_bytes"] += len(body)
        response.headers[DEBUG_HEADER] = "miss"

    # -- reporting ------------------------------------------------------------

    def done(self) -> None:
        ctx.log.info(f"s3-media-proxy stats: {self.stats}")


addons = [MediaCacheAddon()]
