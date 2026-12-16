"""Collecting a file from the bytes the browser is already downloading.

A Partial gathers one file's bytes from whatever the browser fetched: a whole
response, or the several ranges a video player asks for. When the browser stops
early, fetch_missing() downloads the gaps and nothing else, so a file costs its
own size in origin traffic however it was watched.

Threading: the proxy's event loop writes through a Tee while a worker thread may
be running fetch_missing() or an upload, so every access to the file and the
span list holds the lock.
"""

from __future__ import annotations

import io
import ssl
import tempfile
import threading
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Optional

from s3_media_proxy.policy import HOP_BY_HOP, bare_type, parse_content_range

# files up to this size are assembled in memory, larger ones on disk
MEMORY_LIMIT = 4 * 1024 * 1024
CHUNK = 64 * 1024


class Partial:
    def __init__(self, key: str, total: Optional[int]):
        self.key = key
        self.total = total  # None until known (a response with no length)
        self.url = ""
        self.headers: dict[str, str] = {}  # the origin's response headers
        self.request_headers: dict[str, str] = {}  # for fetching the gaps
        self.active = 0  # responses currently writing into this
        self.cancel = threading.Event()  # stops the running gap download
        self.closed = False
        self._lock = threading.Lock()
        self._spans: list[tuple[int, int]] = []  # sorted, disjoint, half-open
        self._file: Any
        if total is None:
            self._file = tempfile.SpooledTemporaryFile(max_size=MEMORY_LIMIT)
        elif total <= MEMORY_LIMIT:
            self._file = io.BytesIO()
        else:
            self._file = tempfile.TemporaryFile()

    # -- identity -----------------------------------------------------------

    def describe(self, url: str, headers: Mapping[str, str],
                 request_headers: Mapping[str, str]) -> None:
        """Remember the latest response: its URL and cookies are the ones
        most likely to still be accepted when the gaps are fetched."""
        self.url = url
        self.headers = {k.lower(): v for k, v in headers.items()}
        self.request_headers = dict(request_headers)

    def same_file(self, total: Optional[int], headers: Mapping[str, str]) -> bool:
        """Whether a response carries the same version of the file. Bytes from
        two versions must never be joined."""
        if self.total != total:
            return False
        new = {k.lower(): v for k, v in headers.items()}
        if new.get("content-encoding") != self.headers.get("content-encoding"):
            return False
        return self.same_version(new) is not False

    def same_version(self, headers: Mapping[str, str]) -> Optional[bool]:
        """By the origin's own word; None when it does not say."""
        new = {k.lower(): v for k, v in headers.items()}
        for name in ("etag", "last-modified"):
            if name in self.headers and name in new:
                return self.headers[name] == new[name]
        return None

    # -- bytes --------------------------------------------------------------

    def write(self, offset: int, data: bytes) -> bool:
        """False when the bytes no longer have a place here (the file was
        stored or dropped meanwhile, or the origin sent more than it said)."""
        end = offset + len(data)
        with self._lock:
            if self.closed or (self.total is not None and end > self.total):
                return False
            self._file.seek(offset)
            self._file.write(data)
            start, spans = offset, []
            for a, b in self._spans:
                if b < start or a > end:
                    spans.append((a, b))
                else:
                    start, end = min(a, start), max(b, end)
            self._spans = sorted([*spans, (start, end)])
            return True

    def read(self, start: int, limit: int) -> bytes:
        """The bytes held from `start` on without a gap, at most `limit`."""
        with self._lock:
            if self.closed:
                return b""
            for a, b in self._spans:
                if a <= start < b:
                    self._file.seek(start)
                    return self._file.read(min(limit, b - start))
            return b""

    def missing(self) -> list[tuple[int, int]]:
        """The gaps, half-open, in order. Needs a known total."""
        assert self.total is not None
        gaps, at = [], 0
        with self._lock:
            for a, b in self._spans:
                if a > at:
                    gaps.append((at, a))
                at = b
        if at < self.total:
            gaps.append((at, self.total))
        return gaps

    @property
    def encoded(self) -> bool:
        """Compressed in transit. Such a body has to arrive in one piece: a
        range of it cannot be asked for again reliably."""
        return self.headers.get(
            "content-encoding", "identity").lower() != "identity"

    @property
    def complete(self) -> bool:
        return self.total is not None and not self.missing()

    @property
    def held(self) -> int:
        with self._lock:
            return sum(b - a for a, b in self._spans)

    def reset(self, headers: Mapping[str, str]) -> None:
        """Start over for a new version of the file."""
        with self._lock:
            self._spans = []
            self.headers = {k.lower(): v for k, v in headers.items()}

    @property
    def file(self) -> Any:
        """The assembled file, for the upload once sealed."""
        return self._file

    def seal(self) -> None:
        """No more changes: the upload reads the file without the lock, and a
        chunk arriving late would move the position under it."""
        with self._lock:
            self.closed = True

    def close(self) -> None:
        with self._lock:
            self.closed = True
            self._file.close()


class Tee:
    """Passed to mitmproxy as the response's stream function: called with each
    chunk on its way to the browser, and with b"" at the end. It must return
    the chunk whatever happens to the copy."""

    def __init__(self, partial: Partial, offset: int, max_bytes: int):
        self.partial = partial
        self.offset = offset
        self.max_bytes = max_bytes
        self.broken = False

    def __call__(self, data: bytes) -> bytes:
        if data and not self.broken:
            try:
                self.broken = self.offset + len(data) > self.max_bytes or \
                    not self.partial.write(self.offset, data)
            except Exception:  # e.g. disk full: lose the copy, not the page
                self.broken = True
            self.offset += len(data)
        return data


# -- downloading the gaps ----------------------------------------------------

_NOT_FORWARDED = HOP_BY_HOP | {
    "host", "range", "if-range", "if-none-match", "if-modified-since",
    "accept-encoding", "proxy-connection", "priority",
}


def forwardable(fields: Any) -> dict[str, str]:
    """The browser's own request headers, for repeating its request: file
    hosts commonly check Referer, cookies and User-Agent. `fields` yields
    (name, value) pairs; HTTP/2 may split Cookie over several of them."""
    out: dict[str, str] = {}
    for name, value in fields:
        name = name.lower()
        if name in _NOT_FORWARDED:
            continue
        sep = "; " if name == "cookie" else ", "
        out[name] = f"{out[name]}{sep}{value}" if name in out else value
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """This URL answered the browser directly a moment ago. A redirect now is
    a login or error page, and following it would hand the browser's cookies
    to another host."""

    def redirect_request(self, *args: Any) -> None:
        return None


def fetch_missing(partial: Partial, attempts: int, verify_tls: bool,
                  cancel: threading.Event, log: Callable[[str], None]) -> bool:
    """Download the gaps of `partial`. True once it is complete; False when it
    was cancelled or is not obtainable. Interrupted downloads continue from
    the last byte received; only fruitless attempts count against the limit."""
    context = None if verify_tls else ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        # like mitmproxy itself, ignore proxy environment variables: they may
        # well point at this proxy
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context), _NoRedirect())
    failures = 0
    while not cancel.is_set() and not partial.closed:
        gaps = partial.missing()
        if not gaps:
            return True
        if failures >= attempts:
            log(f"giving up after {failures} failed attempts")
            return False
        start, end = gaps[0]
        before = partial.held
        try:
            _fetch(opener, partial, start, end, cancel)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code < 500 and exc.code != 429:
                log(f"origin answered {exc.code}")
                return False
        except _NotTheFile as exc:
            log(str(exc))
            return False
        except Exception as exc:  # resets, stalls, short reads: try again
            log(f"interrupted at {partial.held}/{partial.total} bytes ({exc})")
        failures = 0 if partial.held > before else failures + 1
        if failures:
            cancel.wait(min(failures, 3))
    return False


class _NotTheFile(Exception):
    """The origin answered with something that cannot complete this file."""


def _fetch(opener: Any, partial: Partial, start: int, end: int,
           cancel: threading.Event) -> None:
    request = urllib.request.Request(partial.url, headers={
        **partial.request_headers,
        "range": f"bytes={start}-{end - 1}",
        "accept-encoding": "identity",
    })
    with opener.open(request, timeout=30) as resp:
        headers = dict(resp.headers.items())
        if resp.status == 206:
            got = parse_content_range(resp.headers.get("Content-Range"))
            if got is None or got[0] != start:
                raise _NotTheFile("origin sent a different range than asked")
            offset, total = start, got[2]
        elif resp.status == 200:  # ranges not supported: the whole file again
            length = resp.headers.get("Content-Length") or ""
            offset, total = 0, int(length) if length.isdigit() else None
        else:
            raise _NotTheFile(f"origin answered {resp.status}")
        if resp.headers.get("Content-Encoding", "identity") != "identity":
            raise _NotTheFile("origin sent an encoded body")
        # expired links are often answered 200 with a login or error page
        got_type = bare_type(resp.headers.get("Content-Type"))
        expected = bare_type(partial.headers.get("content-type"))
        if got_type and expected and got_type != expected:
            raise _NotTheFile(f"origin sent {got_type}, not {expected}")
        if total is None:
            if not partial.same_version(headers):
                raise _NotTheFile("no telling whether this is the same file")
            total = partial.total
        if total != partial.total:
            raise _NotTheFile("the file changed size meanwhile")
        if not partial.same_file(total, headers):
            partial.reset(headers)  # new version: drop the old bytes
            if offset:
                return  # the next round starts from zero
        while not cancel.is_set():
            chunk = resp.read(CHUNK)
            if not chunk or not partial.write(offset, chunk):
                return
            offset += len(chunk)
