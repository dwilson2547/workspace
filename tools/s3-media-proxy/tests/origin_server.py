"""Test origin server: serves files from a directory with per-file
Cache-Control (from a sibling ``<name>.cc`` file), ETag/Last-Modified
validators, and conditional GET (304) support. Mutable content: rewrite the
file and the etag changes.

More per-file behaviour, from sibling files:
  <name>.hdr   JSON of extra response headers; the value "$origin" echoes the
               request's Origin, "$n" counts requests for the file
  <name>.need  name of a request header without which the answer is 403
and two special paths: /events (one server-sent event every 0.5 s) and
/negotiated (AVIF or JPEG depending on Accept).

The server object records what it did: ``requests`` is a list of
(method, path, headers) and ``sent`` the body bytes written per path.

Run directly for manual poking:  python origin_server.py <dir> <port> [certfile keyfile]
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def make_handler(serve_dir: str) -> type[BaseHTTPRequestHandler]:
    root = Path(serve_dir)
    flaky_state = {"cut_off": True}  # first long reply of flaky.mp4 drops

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _path(self) -> Path:
            name = self.path.split("?")[0].lstrip("/")
            return root / name

        def _cache_control(self, name: str) -> str | None:
            cc_file = root / f"{name}.cc"
            if cc_file.exists():
                value = cc_file.read_text().strip()
                return value or None
            return None

        def _extra_headers(self, name: str) -> dict[str, str]:
            extra = root / f"{name}.hdr"
            if not extra.exists():
                return {}
            count = sum(1 for _, path, _ in self.server.requests
                        if path.split("?")[0] == f"/{name}")
            values = {"$origin": self.headers.get("Origin"), "$n": str(count)}
            out = {k: values.get(v, v)
                   for k, v in json.loads(extra.read_text()).items()}
            return {k: v for k, v in out.items() if v is not None}

        def _write(self, data: bytes) -> None:
            view, name = memoryview(data), self.path.split("?")[0]
            for i in range(0, len(view), 65536):
                # counted first: once the client has the bytes, it may look
                self.server.sent[name] = self.server.sent.get(name, 0) + \
                    len(view[i:i + 65536])
                self.wfile.write(view[i:i + 65536])

        def _events(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for i in range(6):
                self.wfile.write(f"data: {i}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.5)
            self.close_connection = True

        def _negotiated(self) -> None:
            accept = self.headers.get("Accept", "")
            kind = next((k for k in ("avif", "webp") if f"image/{k}" in accept),
                        "jpeg")
            self.send_response(200)
            self.send_header("Content-Type", f"image/{kind}")
            self.send_header("Cache-Control", "max-age=3600")
            self.send_header("Vary", "Accept")
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(kind.encode())

        def do_GET(self) -> None:  # noqa: N802
            self.server.requests.append(
                (self.command, self.path, dict(self.headers.items())))
            special = {"/events": self._events, "/negotiated": self._negotiated}
            if self.path in special:
                special[self.path]()
                return
            p = self._path()
            if not p.is_file():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = p.read_bytes()
            name = p.name
            need = root / f"{name}.need"
            if need.exists() and not self.headers.get(need.read_text().strip()):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            extra = self._extra_headers(name)
            etag = f'"{hashlib.md5(body).hexdigest()}"'
            mtime = int(p.stat().st_mtime)

            if_match = self.headers.get("If-None-Match")
            if since := self.headers.get("If-Modified-Since"):
                try:
                    from email.utils import parsedate_to_datetime

                    since_ts = int(parsedate_to_datetime(since).timestamp())
                except (TypeError, ValueError):
                    since_ts = -1
            else:
                since_ts = -1

            not_modified = (if_match == etag) or (
                if_match is None and since is not None and since_ts >= mtime
            )
            if not_modified:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Last-Modified",
                                 self.date_time_string(mtime))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            cc = self._cache_control(name)

            # single-range support so the e2e can exercise the proxy's
            # range path against a real origin
            rng = None
            if (range_hdr := self.headers.get("Range")) and "," not in range_hdr:
                spec = range_hdr.strip()
                if spec.lower().startswith("bytes="):
                    first, _, last = spec[6:].partition("-")
                    try:
                        if first == "":
                            n = int(last)
                            start, end = max(0, len(body) - n), len(body) - 1
                        else:
                            start = int(first)
                            end = int(last) if last else len(body) - 1
                    except ValueError:
                        start, end = 0, -1
                    if 0 <= start <= end < len(body):
                        rng = (start, end)

            if rng is not None:
                start, end = rng
                self.send_response(206)
                if cc:
                    self.send_header("Cache-Control", cc)
                self.send_header("Content-Type", self.guess_type(name))
                self.send_header("ETag", etag)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header(
                    "Content-Range", f"bytes {start}-{end}/{len(body)}")
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                # flaky.mp4: the first long reply is cut off mid-body, like a
                # CDN connection reset during a large download — the proxy
                # must continue from there and complete the file anyway
                if name == "flaky.mp4" and end - start > 1000 and \
                        flaky_state["cut_off"]:
                    flaky_state["cut_off"] = False
                    self._write(body[start:start + (end - start) // 2])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self._write(body[start:end + 1])
                return

            if name.endswith(".svg"):
                body = gzip.compress(body)
                extra["Content-Encoding"] = "gzip"
            self.send_response(200)
            for k, v in extra.items():
                self.send_header(k, v)
            if cc:
                self.send_header("Cache-Control", cc)
            self.send_header("Content-Type", self.guess_type(name))
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", self.date_time_string(mtime))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self._write(body)

        def do_HEAD(self) -> None:  # noqa: N802
            # reject HEAD like CDNs that only allow GET/OPTIONS (e.g. bunkr's
            # signed-URL CDN): the proxy must not depend on HEAD
            self.send_response(405)
            self.send_header("Allow", "GET, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def guess_type(self, name: str) -> str:
            # files named octet* are served as generic octet-stream, like
            # file-host CDNs that ignore the real media type
            if name.startswith("octet"):
                return "application/octet-stream"
            return {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".mp4": "video/mp4",
                ".m4s": "video/iso.segment",
                ".webm": "video/webm",
                ".svg": "image/svg+xml",
                ".zip": "application/zip",
                ".woff2": "font/woff2",
                ".html": "text/html",
            }.get(Path(name).suffix, "application/octet-stream")

        def log_message(self, fmt, *args):  # keep test output clean
            pass

    return Handler


def serve(serve_dir: str, port: int, certfile: str | None = None,
          keyfile: str | None = None) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(serve_dir))
    httpd.requests, httpd.sent = [], {}
    httpd.handle_error = lambda *args: None  # clients hanging up is expected
    if certfile and keyfile:
        import ssl

        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile, keyfile)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    return httpd


if __name__ == "__main__":
    d, port = sys.argv[1], int(sys.argv[2])
    cert = sys.argv[3] if len(sys.argv) > 3 else None
    key = sys.argv[4] if len(sys.argv) > 4 else None
    server = serve(d, port, cert, key)
    print(f"origin on 127.0.0.1:{port} (https={bool(cert)})", flush=True)
    server.serve_forever()
