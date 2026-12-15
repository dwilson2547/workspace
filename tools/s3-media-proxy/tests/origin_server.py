"""Test origin server: serves files from a directory with per-file
Cache-Control (from a sibling ``<name>.cc`` file), ETag/Last-Modified
validators, and conditional GET (304) support. Mutable content: rewrite the
file and the etag changes.

Run directly for manual poking:  python origin_server.py <dir> <port> [certfile keyfile]
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def make_handler(serve_dir: str) -> type[BaseHTTPRequestHandler]:
    root = Path(serve_dir)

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

        def do_GET(self) -> None:  # noqa: N802
            p = self._path()
            if not p.is_file():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = p.read_bytes()
            name = p.name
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
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                self.wfile.write(body[start:end + 1])
                return

            self.send_response(200)
            if cc:
                self.send_header("Cache-Control", cc)
            self.send_header("Content-Type", self.guess_type(name))
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", self.date_time_string(mtime))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self) -> None:  # noqa: N802
            p = self._path()
            if not p.is_file():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = p.read_bytes()
            name = p.name
            self.send_response(200)
            cc = self._cache_control(name)
            if cc:
                self.send_header("Cache-Control", cc)
            self.send_header("Content-Type", self.guess_type(name))
            self.send_header(
                "ETag", f'"{hashlib.md5(body).hexdigest()}"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()

        def guess_type(self, name: str) -> str:
            return {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".mp4": "video/mp4",
                ".woff2": "font/woff2",
                ".html": "text/html",
            }.get(Path(name).suffix, "application/octet-stream")

        def log_message(self, fmt, *args):  # keep test output clean
            pass

    return Handler


def serve(serve_dir: str, port: int, certfile: str | None = None,
          keyfile: str | None = None) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(serve_dir))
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
