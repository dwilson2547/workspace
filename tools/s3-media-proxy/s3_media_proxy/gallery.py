"""Gallery server: browse the cached media in the S3 bucket.

Serves a simple web page at http://127.0.0.1:8091 listing cached media
newest-first (filterable by URL substring), with images streamed straight
from the bucket and displayed inline.

Stdlib only — no extra dependencies.
"""

from __future__ import annotations

import html
import json
import os
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .config import Config
from .store import S3Store

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>s3-media-proxy gallery</title>
<style>
 body { font-family: system-ui, sans-serif; margin: 0; background: #111; color: #ddd; }
 form { position: sticky; top: 0; background: #1b1b1b; padding: 10px 16px; display: flex;
        gap: 8px; align-items: center; border-bottom: 1px solid #333; }
 input[type=text] { flex: 1; padding: 8px 12px; border-radius: 6px; border: 1px solid #444;
        background: #222; color: #eee; font-size: 14px; }
 button { padding: 8px 14px; border-radius: 6px; border: 0; background: #4a7dff; color: #fff;
        cursor: pointer; font-size: 14px; }
 .stats { color: #888; font-size: 13px; margin-left: 12px; }
 .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
        gap: 12px; padding: 14px; }
 .card { background: #1b1b1b; border-radius: 8px; overflow: hidden;
        border: 1px solid #2a2a2a; }
 .imgwrap { height: 200px; display: flex; align-items: center; justify-content: center;
        background: #000; }
 img { max-width: 100%; max-height: 200px; object-fit: contain; }
 video { max-width: 100%; max-height: 200px; }
 .meta { padding: 8px 10px; font-size: 12px; color: #999; overflow-wrap: anywhere; }
 .meta a { color: #7fa8ff; text-decoration: none; }
 .meta a:hover { text-decoration: underline; }
 .footer { text-align: center; padding: 24px; color: #666; }
 .footer a { color: #7fa8ff; }
</style></head><body>
<form onsubmit="return false">
  <input id="q" type="text" placeholder="filter by URL substring..." value="__Q__"
         onkeydown="if(event.key==='Enter'){window.location='/?q='+encodeURIComponent(this.value)}">
  <button onclick="window.location='/?q='+encodeURIComponent(document.getElementById('q').value)">filter</button>
  <button onclick="window.location='/'">clear</button>
  <span class="stats">__STATS__</span>
</form>
__GRID__
<div class="footer">__FOOTER__</div>
</body></html>"""


class Gallery:
    def __init__(self) -> None:
        self.config = Config.from_env()
        self.store = S3Store(self.config)

    def load_items(self, limit: int = 2000) -> list[dict]:
        """Load metadata for up to `limit` entries, newest first."""
        keys: list[str] = []
        token = None
        while len(keys) < limit:
            kwargs: dict = {
                "Bucket": self.config.bucket,
                "Prefix": f"{self.config.prefix}/meta/",
                "MaxKeys": min(1000, limit - len(keys)),
            }
            if token:
                kwargs["ContinuationToken"] = token
            resp = self.store.client.list_objects_v2(**kwargs)
            keys.extend(o["Key"] for o in resp.get("Contents", []))
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")

        def fetch(key: str) -> dict | None:
            obj = self.store.client.get_object(
                Bucket=self.config.bucket, Key=key
            )
            m = json.loads(obj["Body"].read().decode())
            h = key.rsplit("/", 1)[-1]
            body_key = f"{self.config.prefix}/body/{h}"
            head = self.store.client.head_object(
                Bucket=self.config.bucket, Key=body_key
            )
            m["hash"] = h
            m["size"] = head.get("ContentLength", 0)
            return m

        with ThreadPoolExecutor(max_workers=16) as pool:
            metas = list(pool.map(fetch, keys))
        items = [m for m in metas if m]
        items.sort(key=lambda m: m.get("stored_at", 0), reverse=True)
        return items

    @staticmethod
    def age_str(stored_at: float) -> str:
        s = max(0, time.time() - stored_at)
        for div, unit in ((86400 * 30, "mo"), (86400, "d"),
                          (3600, "h"), (60, "m")):
            if s >= div:
                return f"{int(s // div)}{unit} ago"
        return f"{int(s)}s ago"

    @staticmethod
    def size_str(n: int) -> str:
        for div, unit in ((1024**2, "MB"), (1024, "KB")):
            if n >= div:
                return f"{n / div:.1f} {unit}"
        return f"{n} B"

    def render(self, q: str) -> str:
        t0 = time.time()
        items = self.load_items()
        total = len(items)
        total_size = sum(i["size"] for i in items)
        if q:
            qq = q.lower()
            items = [i for i in items if qq in (i.get("url") or "").lower()]
        cards = []
        for m in items[:400]:
            url = html.escape(m.get("url") or "")
            ct = m.get("content_type") or "?"
            if ct.startswith("video/"):
                inner = (f'<video controls preload="metadata">'
                         f'<source src="/img/{m["hash"]}"></video>')
            else:
                inner = f'<img loading="lazy" src="/img/{m["hash"]}">'
            cards.append(
                f'<div class="card"><div class="imgwrap">{inner}</div>'
                f'<div class="meta"><a href="{url}" target="_blank">'
                f"{html.escape((m.get('url') or '')[:120])}</a><br>"
                f"{html.escape(ct)} &middot; {self.size_str(m['size'])} &middot; "
                f"{self.age_str(m.get('stored_at', 0))}</div></div>"
            )
        stats = (f"{total} items &middot; {self.size_str(total_size)}"
                 f" &middot; {len(items)} matching &middot; "
                 f"loaded in {time.time() - t0:.1f}s")
        footer = ""
        if len(items) > 400:
            footer = f"showing newest 400 of {len(items)} matches"
        return (PAGE.replace("__Q__", html.escape(q)).replace("__STATS__", stats)
                .replace("__GRID__", f'<div class="grid">{"".join(cards)}</div>')
                .replace("__FOOTER__", footer))


def make_handler(gallery: Gallery) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/":
                q = parse_qs(parsed.query).get("q", [""])[0]
                body = gallery.render(q).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif parsed.path.startswith("/img/"):
                key = parsed.path[len("/img/"):].strip("/")
                if not key.isalnum():
                    self.send_error(400)
                    return
                body_key = f"{gallery.config.prefix}/body/{key}"
                meta_key = f"{gallery.config.prefix}/meta/{key}"
                try:
                    meta = json.loads(
                        gallery.store.client.get_object(
                            Bucket=gallery.config.bucket, Key=meta_key
                        )["Body"].read()
                    )
                    obj = gallery.store.client.get_object(
                        Bucket=gallery.config.bucket, Key=body_key
                    )
                    data = obj["Body"].read()
                except Exception:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header(
                    "Content-Type", meta.get("content_type") or
                    "application/octet-stream"
                )
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_error(404)

        def log_message(self, fmt, *args):
            pass

    return Handler


def main() -> None:
    port = int(os.environ.get("S3MP_GALLERY_PORT", "8091"))
    gallery = Gallery()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(gallery))
    url = f"http://127.0.0.1:{port}"
    print(f"gallery: {url}  (bucket {gallery.config.bucket!r} "
          f"at {gallery.config.endpoint})")
    if os.environ.get("S3MP_GALLERY_NO_OPEN") != "1":
        try:
            webbrowser.open(url)
        except Exception:
            pass
    server.serve_forever()


if __name__ == "__main__":
    main()
