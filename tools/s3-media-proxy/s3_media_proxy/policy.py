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
- Range request header: browser; answered as a slice of the stored body.
- Vary / Accept, Access-Control-Allow-Origin / Origin: origin / browser; a
  stored response is only reused for a request the origin would have answered
  the same way (see accept_allows and cors_allows).
"""

from __future__ import annotations

import ipaddress
import time
from email.utils import parsedate_to_datetime
from itertools import combinations
from typing import Iterable, Mapping, Optional
from urllib.parse import unquote_plus, urlsplit, urlunsplit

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

# headers that belong to one response at one moment, not to the file: they are
# neither stored nor replayed. Content-Range and Age describe the exchange the
# bytes came from; the others act on the browser each time they are received.
PER_RESPONSE = {
    "set-cookie", "set-cookie2", "clear-site-data", "age", "content-range",
}


def replayable_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """The part of a response's headers that describes the file itself. Applied
    when storing and again when serving, so older entries are covered too."""
    return {k: v for k, v in headers.items()
            if k.lower() not in HOP_BY_HOP and k.lower() not in PER_RESPONSE}


def header(headers: Mapping[str, str], name: str) -> Optional[str]:
    """Case-insensitive lookup in a stored (plain dict) header mapping."""
    return next((v for k, v in headers.items() if k.lower() == name), None)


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
# (some file hosts serve videos this way)
MEDIA_EXTENSIONS = (
    ".mp4", ".m4s", ".webm", ".mkv", ".mov", ".avi", ".ts", ".flv",
    ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp", ".svg",
    ".ico", ".woff", ".woff2", ".ttf", ".otf",
)


def bare_type(content_type: str | None) -> str:
    """``Video/MP4; codecs=x`` -> ``video/mp4``; "" when there is none."""
    return (content_type or "").split(";")[0].strip().lower()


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


# Query params that sign a URL: they rotate per page load and say nothing about
# which file it is. Only these are dropped from the cache key. An unknown param
# always stays: the worst that does is store a file twice, while dropping one
# that names the file would serve the wrong file.
#
# Unambiguous signing schemes (S3, GCS), dropped from any URL:
SIGNING_PREFIXES = ("x-amz-", "x-goog-")
# Generic names, which some sites use to identify the file (/download?token=ID).
# Dropped only when the path itself names a media file.
SIGNING_PARAMS = {
    "token", "sig", "signature", "sign", "hmac", "auth", "policy",
    "expires", "expiry", "ex", "se", "is", "hm",
    "key-pair-id", "awsaccesskeyid", "googleaccessid",
}


def cache_key(url: str) -> str:
    """Stable cache key for a URL: the URL minus its signing params."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    names_a_file = parts.path.lower().endswith(MEDIA_EXTENSIONS)

    def signs(param: str) -> bool:
        name = unquote_plus(param.partition("=")[0]).lower()
        return name.startswith(SIGNING_PREFIXES) or (
            names_a_file and name in SIGNING_PARAMS)

    params = parts.query.split("&")
    kept = [p for p in params if not signs(p)]
    if len(kept) == len(params):
        return url
    return urlunsplit(parts._replace(query="&".join(kept), fragment=""))


# image formats an origin only sends to clients that ask for them by name
NEGOTIATED_FORMATS = ("avif", "jxl", "webp")


def accept_allows(meta: dict, accept: str | None) -> bool:
    """Whether a stored, content-negotiated image suits this client. Browsers
    name the modern formats in Accept; a client that does not (``*/*``) would
    have been sent something else by the origin."""
    stored = bare_type(meta.get("content_type"))
    vary = (header(meta.get("headers", {}), "vary") or "").lower()
    if stored not in [f"image/{f}" for f in NEGOTIATED_FORMATS] or \
            "accept" not in [v.strip() for v in vary.split(",")]:
        return True
    return stored in (accept or "").lower()


def variant_key(key: str, accept: str | None) -> str:
    """Key for the copy kept for clients that accept_allows() turned away: one
    per set of formats they name, so that each only ever meets responses sent
    to its own kind, and they do not keep overwriting each other's entry."""
    named = [f for f in NEGOTIATED_FORMATS
             if f"image/{f}" in (accept or "").lower()]
    return f"{key}#{'+'.join(named) or 'plain'}"


def variant_keys(key: str) -> list[str]:
    """Everything variant_key() may return for this key."""
    return [variant_key(key, ",".join(f"image/{f}" for f in formats))
            for n in range(len(NEGOTIATED_FORMATS) + 1)
            for formats in combinations(NEGOTIATED_FORMATS, n)]


def cors_allows(headers: Mapping[str, str], origin: str | None) -> bool:
    """Whether stored CORS headers let this page read the response. Browsers
    send Origin only when the response will be CORS-checked; a copy fetched for
    another site, or by a plain <img>, carries headers that would fail it."""
    if not origin:
        return True
    return header(headers, "access-control-allow-origin") in ("*", origin)


def is_cacheable_request(method: str, scheme: str) -> bool:
    """GET-only, http/https only. Range requests are allowed and served as
    slices from the cached full body (see parse_range)."""
    return method == "GET" and scheme in ("http", "https")


class HostList:
    """Hosts named by address (``127.0.0.1``), network (``192.168.0.0/16``) or
    name; a name covers its subdomains as well."""

    def __init__(self, entries: Iterable[str]):
        self.networks, self.names = [], []
        for entry in entries:
            try:
                self.networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                name = entry.lower().removeprefix("*").strip(".")
                if not name or set(name) & set("/*:"):
                    raise ValueError(
                        f"{entry!r} is not a host name, an address or a "
                        f"network like 192.168.0.0/16 (ports do not count)") from None
                self.names.append(name)

    def __contains__(self, host: str | None) -> bool:
        host = (host or "").strip("[]").rstrip(".").lower()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return any(host == name or host.endswith(f".{name}")
                       for name in self.names)
        # IPv4 on a dual-stack socket: ::ffff:192.168.0.1
        address = getattr(address, "ipv4_mapped", None) or address
        return any(address in network for network in self.networks)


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


def parse_content_range(value: str | None) -> Optional[tuple[int, int, int]]:
    """``bytes a-b/total`` as (start, inclusive end, total); None when absent,
    malformed, or when the origin does not say the total (``/*``)."""
    unit, _, rest = (value or "").strip().partition(" ")
    span, _, total = rest.partition("/")
    first, _, last = span.partition("-")
    if unit.lower() != "bytes":
        return None
    try:
        start, end, size = int(first), int(last), int(total)
    except ValueError:
        return None
    return (start, end, size) if 0 <= start <= end < size else None
