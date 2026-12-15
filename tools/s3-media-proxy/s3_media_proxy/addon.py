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
    freshness_lifetime,
    is_cacheable_request,
    is_cacheable_response,
    is_fresh,
    must_always_revalidate,
)
from s3_media_proxy.store import S3Store, StoreUnavailable

DEBUG_HEADER = "X-S3-Media-Cache"


class MediaCacheAddon:
    def __init__(self, store: Optional[S3Store] = None,
                 config: Optional[Config] = None):
        self.config = config or Config.from_env()
        self.store = store or S3Store(self.config)
        self._ok = False
        self.stats = {"hit": 0, "miss": 0, "revalidated": 0, "bypass": 0,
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

    def _storeable_meta(self, flow: http.HTTPFlow, response: http.Response,
                        lifetime: Optional[float]) -> dict[str, Any]:
        now = time.time()
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in HOP_BY_HOP}
        return {
            "url": flow.request.pretty_url,
            "status": response.status_code,
            "stored_at": now,
            "expires_at": (now + lifetime) if lifetime is not None else None,
            "etag": response.headers.get("etag"),
            "last_modified": response.headers.get("last-modified"),
            "content_type": response.headers.get("content-type"),
            "cache_control": response.headers.get("cache-control"),
            "headers": headers,
        }

    # -- hooks ---------------------------------------------------------------

    async def request(self, flow: http.HTTPFlow) -> None:
        if not self._ok:
            return
        req = flow.request
        if not is_cacheable_request(
            req.method, "range" in req.headers, req.scheme
        ):
            flow.metadata["s3mp_action"] = "bypass"
            return

        try:
            meta = await asyncio.to_thread(
                self.store.get_meta, req.pretty_url
            )
        except StoreUnavailable as exc:
            ctx.log.warn(f"s3-media-proxy: meta lookup failed: {exc}")
            return  # passthrough; upstream tee may also fail and warn

        if meta is None:
            flow.metadata["s3mp_action"] = "miss"
            return

        # no-cache directives force revalidation even within freshness
        if not must_always_revalidate(meta.get("cache_control")) and is_fresh(
            meta.get("expires_at")
        ):
            try:
                body = await asyncio.to_thread(
                    self.store.get_body, req.pretty_url
                )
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
            try:
                body = await asyncio.to_thread(
                    self.store.get_body, flow.request.pretty_url
                )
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
                await asyncio.to_thread(
                    self.store.touch_meta, flow.request.pretty_url, meta
                )
            except StoreUnavailable as exc:
                ctx.log.warn(f"s3-media-proxy: meta refresh failed: {exc}")
            self._serve_from_cache(flow, meta, body, "revalidated")
            return

        # everything else: decide whether to tee this response to S3
        cacheable = is_cacheable_response(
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
        meta = self._storeable_meta(
            flow, response,
            freshness_lifetime(
                response.headers.get("cache-control"),
                response.headers.get("expires"),
                response.headers.get("date"),
            ),
        )
        try:
            await asyncio.to_thread(self.store.put, flow.request.pretty_url,
                                    meta, body)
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
