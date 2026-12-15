"""Caching policy: what is cacheable, and for how long a stored copy is fresh.

Traced inputs and their producers:
- Cache-Control response header: produced by the origin. Directives we honor:
  ``no-store`` (never store), ``no-cache`` (store, but always revalidate),
  ``max-age``/``s-maxage`` (freshness lifetime in seconds). ``private`` is
  deliberately ignored — this proxy serves exactly one local user, which is
  the party the origin marked private for.
- Expires/Date headers: origin; fallback freshness when max-age absent.
- ETag / Last-Modified: origin; used as revalidation validators.
- Content-Type: origin; must match a configured media prefix.
- Range request header: browser; presence means the browser wants a byte
  range, which the cached full-body store cannot answer -> bypass.
"""

from __future__ import annotations

import time
from email.utils import parsedate_to_datetime
from typing import Optional

# headers that must never be replayed from a stored copy: hop-by-hop framing,
# and content-encoding/length refer to the origin's framing of the body while
# we store the decoded body (mitmproxy decodes before we see it).
HOP_BY_HOP = {
    "content-encoding",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "upgrade",
}


def parse_cache_control(value: str) -> dict[str, str | None]:
    """Parse a Cache-Control header into a directive dict."""
    directives: dict[str, str | None] = {}
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            name, _, val = part.partition("=")
            directives[name.strip().lower()] = val.strip()
        else:
            directives[part.lower()] = None
    return directives


def freshness_lifetime(cache_control: str | None, expires: str | None,
                       date: str | None) -> Optional[float]:
    """Seconds the response is fresh for, or None when unknown (revalidate)."""
    if cache_control:
        directives = parse_cache_control(cache_control)
        for name in ("s-maxage", "max-age"):
            if name in directives and directives[name] is not None:
                try:
                    return max(0.0, float(directives[name]))
                except ValueError:
                    pass
    if expires and date:
        try:
            exp = parsedate_to_datetime(expires)
            dt = parsedate_to_datetime(date)
            if exp is not None and dt is not None:
                return max(0.0, exp.timestamp() - dt.timestamp())
        except (TypeError, ValueError):
            pass
    return None


GENERIC_TYPES = {
    "application/octet-stream",
    "binary/octet-stream",
    "application/binary",
}

# extensions trusted as media when the origin only says "octet-stream"
# (file-host CDNs like bunkr serve videos this way)
MEDIA_EXTENSIONS = (
    ".mp4", ".m4s", ".webm", ".mkv", ".mov", ".avi", ".ts", ".flv",
    ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp", ".svg",
    ".ico", ".woff", ".woff2", ".ttf", ".otf",
)


def is_media_content_type(content_type: str | None, media_prefixes: list[str]) -> bool:
    if not content_type:
        return False
    ct = content_type.split(";")[0].strip().lower()
    return any(ct.startswith(prefix) for prefix in media_prefixes)


def looks_like_media(url: str, content_type: str | None,
                     media_prefixes: list[str]) -> bool:
    """Media check with a filename-extension fallback for generic types.

    Some CDNs (signed-URL file hosts) serve videos as
    application/octet-stream; the URL path is the only media signal."""
    if is_media_content_type(content_type, media_prefixes):
        return True
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        if ct in GENERIC_TYPES:
            from urllib.parse import urlparse

            path = urlparse(url).path.lower()
            return path.endswith(MEDIA_EXTENSIONS)
    return False


# query params that mark a URL as *signed* (rotating auth layer, not
# resource identity). When present, the cache key is the
# scheme+host+path — signed CDNs rotate tokens per page load, and a
# URL-keyed cache would re-download and duplicate the same file forever.
SIGNED_URL_PARAMS = {
    "token", "sig", "signature", "sign", "expires", "expiry", "ex",
    "hmac", "auth", "policy", "se",
    "x-amz-signature", "x-amz-expires", "x-amz-date",
    "x-amz-credential", "x-amz-algorithm",
}


def cache_key(url: str) -> str:
    """Stable cache key for a URL. Plain URLs key on themselves; signed
    URLs (auth params in the query) key on scheme+host+path."""
    if "?" not in url:
        return url
    from urllib.parse import parse_qsl, urlparse

    p = urlparse(url)
    params = parse_qsl(p.query, keep_blank_values=True)
    if any(k.lower() in SIGNED_URL_PARAMS for k, _ in params):
        return f"{p.scheme}://{p.netloc}{p.path}"
    return url


def is_cacheable_request(method: str, scheme: str) -> bool:
    """GET-only, http/https only. Range requests are allowed and served as
    slices from the cached full body (see parse_range)."""
    return method == "GET" and scheme in ("http", "https")


def parse_range(value: str | None, total: int) -> Optional[tuple[int, int]]:
    """Parse a single-range ``bytes=...`` header against a body of ``total``
    bytes. Returns an inclusive (start, end), or None when the header is
    absent, malformed, multi-range, or unsatisfiable.

    Producers: browsers send ``bytes=0-`` for initial streaming probes,
    ``bytes=N-`` for seeks, and ``bytes=-N`` for the last N bytes. Multi-part
    ranges (comma-separated) are rare and deliberately not served.
    """
    if not value:
        return None
    v = value.strip()
    if "," in v:
        return None
    if not v.lower().startswith("bytes="):
        return None
    first, sep, last = v[6:].strip().partition("-")
    if not sep:
        return None
    try:
        if first == "":  # suffix form: last N bytes
            n = int(last)
            if n <= 0:
                return None
            start, end = max(0, total - n), total - 1
        else:
            start = int(first)
            end = int(last) if last else total - 1
    except ValueError:
        return None
    if total == 0 or start >= total or start > end:
        return None
    return start, min(end, total - 1)


def is_cacheable_response(url: str, status_code: int, content_type: str | None,
                          cache_control: str | None,
                          media_prefixes: list[str],
                          body_len: int, max_cache_bytes: int) -> bool:
    """Only 200 media responses that aren't marked no-store get persisted."""
    if status_code != 200:
        return False
    if not looks_like_media(url, content_type, media_prefixes):
        return False
    if cache_control and "no-store" in parse_cache_control(cache_control):
        return False
    if body_len > max_cache_bytes:
        return False
    return True


def is_fresh(expires_at: Optional[float], now: Optional[float] = None) -> bool:
    """A stored copy is fresh only with an explicit unexpired freshness window.

    No expires_at (origin gave no max-age/Expires) means 'revalidate every
    time' — never serve straight from the bucket.
    """
    if expires_at is None:
        return False
    return (now if now is not None else time.time()) < expires_at


def must_always_revalidate(cache_control: str | None) -> bool:
    """``no-cache`` means the origin requires revalidation on every use."""
    if not cache_control:
        return False
    return "no-cache" in parse_cache_control(cache_control)
