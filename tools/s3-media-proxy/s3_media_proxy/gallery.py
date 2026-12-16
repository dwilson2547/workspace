"""Gallery server: browse the cached media in the S3 bucket.

Serves a simple web page at http://127.0.0.1:8091 listing cached media
newest-first (filterable by URL substring), with images streamed straight
from the bucket and displayed inline.

Stdlib only — no extra dependencies.
"""

from __future__ import annotations

import html
import json
import mimetypes
import os
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from .config import Config
from .policy import GENERIC_TYPES, parse_range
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
 .vposter { cursor: pointer; width: 100%; height: 200px; display: flex;
        align-items: center; justify-content: center; background: #0d1b2a; }
 .vposter:hover { background: #16324f; }
 .playbtn { font-size: 40px; color: #4a7dff; }
 .meta { padding: 8px 10px; font-size: 12px; color: #999; overflow-wrap: anywhere; }
 .meta a { color: #7fa8ff; text-decoration: none; }
 .meta a:hover { text-decoration: underline; }
 .stats a { color: #7fa8ff; }
 .footer { text-align: center; padding: 24px; color: #666; }
 .other { color: #777; font-size: 13px; }
</style>
<script>
function load(el, kind, hash) {
  var v = document.createElement(kind);
  v.controls = true;
  v.autoplay = true;
  v.style.maxWidth = '100%';
  v.style.maxHeight = '200px';
  v.src = '/img/' + hash;
  el.replaceWith(v);
}
</script></head><body>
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


def media_type(meta: dict) -> str:
    """What a stored file really is. File hosts commonly serve videos as
    application/octet-stream; the name in the URL then tells."""
    declared = (meta.get("content_type") or "").split(";")[0].strip().lower()
    if declared and declared not in GENERIC_TYPES:
        return declared
    guessed, _ = mimetypes.guess_type(urlparse(meta.get("url") or "").path)
    return guessed or declared or "application/octet-stream"


class Gallery:
    """Reads bucket metadata into an in-memory index (cached with a TTL)
    and serves a gallery page. Video cards are click-to-load: rendering
    hundreds of <video preload=metadata> elements makes Chrome fetch every
    video at once, which is what made the page hang on refresh."""

    INDEX_TTL = 30.0  # seconds
    LIMIT = 5000  # entries indexed, newest first

    def __init__(self) -> None:
        self.config = Config.from_env()
        self.store = S3Store(self.config)
        self._index: list[dict] | None = None
        self._index_ts: float = 0.0
        self._known: dict[str, tuple[str, dict]] = {}  # key -> (etag, meta)
        self.stored = 0  # entries in the bucket, indexed or not

    def items(self, refresh: bool = False) -> list[dict]:
        if refresh or self._index is None or \
                time.time() - self._index_ts > self.INDEX_TTL:
            self._index = self.load_items()
            self._index_ts = time.time()
        return self._index

    def load_items(self) -> list[dict]:
        """Metadata of the newest LIMIT entries, newest first. Listing is
        cheap and in key (hash) order, so everything is listed and sorted by
        date; metadata is only read for entries that are new or changed."""
        def listing(kind: str) -> list[dict]:
            pages = self.store.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.config.bucket,
                Prefix=f"{self.config.prefix}/{kind}/")
            return [o for page in pages for o in page.get("Contents", [])]

        # metadata can outlive its body (see store.py)
        bodies = {o["Key"].rsplit("/", 1)[-1] for o in listing("body")}
        listed = [o for o in listing("meta")
                  if o["Key"].rsplit("/", 1)[-1] in bodies]
        self.stored = len(listed)
        listed.sort(key=lambda o: o["LastModified"], reverse=True)
        etags = {o["Key"]: o["ETag"] for o in listed[:self.LIMIT]}

        def fetch(key: str) -> dict | None:
            try:
                obj = self.store.client.get_object(
                    Bucket=self.config.bucket, Key=key
                )
                m = json.loads(obj["Body"].read().decode())
            except Exception:
                return None  # corrupt/unreadable meta: skip, don't kill the scan
            h = key.rsplit("/", 1)[-1]
            m["hash"] = h
            if m.get("size") is None:
                # entry written before size was tracked
                try:
                    head = self.store.client.head_object(
                        Bucket=self.config.bucket,
                        Key=f"{self.config.prefix}/body/{h}",
                    )
                    m["size"] = head.get("ContentLength", 0)
                except Exception:
                    m["size"] = 0
            return m

        known = {k: v for k, v in self._known.items() if etags.get(k) == v[0]}
        changed = [k for k in etags if k not in known]
        with ThreadPoolExecutor(max_workers=16) as pool:
            for key, meta in zip(changed, pool.map(fetch, changed)):
                if meta:
                    known[key] = (etags[key], meta)
        self._known = known
        items = [meta for _, meta in known.values()]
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

    def render(self, q: str, refresh: bool = False) -> str:
        t0 = time.time()
        cached = self._index is not None and not refresh and \
            time.time() - self._index_ts <= self.INDEX_TTL
        items = self.items(refresh=refresh)
        total = len(items)
        total_size = sum(i["size"] for i in items)
        if q:
            qq = q.lower()
            items = [i for i in items if qq in (i.get("url") or "").lower()]
        cards = []
        for m in items[:400]:
            url = html.escape(m.get("url") or "")
            ct = media_type(m)
            kind = ct.split("/")[0]
            if kind in ("video", "audio"):
                # click-to-load: a poster div that swaps in the player on
                # click, so the page fetches nothing until asked
                inner = (
                    f'<div class="vposter" title="click to load {kind}" '
                    f'onclick="load(this,\'{kind}\',\'{m["hash"]}\')">'
                    f'<span class="playbtn">'
                    f'{"&#9654;" if kind == "video" else "&#9835;"}</span></div>'
                )
            elif kind == "image":
                inner = f'<img loading="lazy" src="/img/{m["hash"]}">'
            else:
                inner = f'<span class="other">{html.escape(ct)}</span>'
            cards.append(
                f'<div class="card"><div class="imgwrap">{inner}</div>'
                f'<div class="meta"><a href="{url}" target="_blank">'
                f"{html.escape((m.get('url') or '')[:120])}</a><br>"
                f"{html.escape(ct)} &middot; {self.size_str(m['size'])} &middot; "
                f"{self.age_str(m.get('stored_at', 0))}</div></div>"
            )
        older = self.stored - total
        stats = (f"{total} items{f' (and {older} older)' if older > 0 else ''}"
                 f" &middot; {self.size_str(total_size)}"
                 f" &middot; {len(items)} matching &middot; "
                 f"{'cached' if cached else 'loaded in ' + f'{time.time() - t0:.1f}s'}"
                 f" &middot; <a href=\"/?{'q=' + quote(q) + '&amp;' if q else ''}"
                 f"refresh=1\">refresh index</a>")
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
            try:
                self._do_get()
            except (BrokenPipeError, ConnectionResetError):
                pass  # client navigated away mid-transfer: normal
            except Exception as exc:
                try:
                    self.send_error(500, str(exc))
                except Exception:
                    pass

        def _do_get(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                params = parse_qs(parsed.query)
                q = params.get("q", [""])[0]
                refresh = params.get("refresh", ["0"])[0] in ("1", "true")
                body = gallery.render(q, refresh=refresh).encode()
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
                except Exception:
                    self.send_error(404)
                    return

                content_type = media_type(meta)
                total = meta.get("size")
                if total is None:
                    try:
                        total = gallery.store.head_body_by_hash(key)
                    except Exception:
                        self.send_error(404)
                        return

                # honor single-range requests (video probing/seeking) with
                # cheap S3 range reads instead of whole-file downloads
                rng = parse_range(self.headers.get("Range"), total)
                try:
                    if rng is not None:
                        start, end = rng
                        data = gallery.store.get_body_range_by_hash(
                            key, start, end)
                        self.send_response(206)
                        self.send_header(
                            "Content-Range", f"bytes {start}-{end}/{total}")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Type", content_type)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    # full body: stream from S3 in chunks so a big video
                    # never sits whole in server RAM
                    obj = gallery.store.client.get_object(
                        Bucket=gallery.config.bucket,
                        Key=f"{gallery.config.prefix}/body/{key}",
                    )
                    self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(total))
                    self.end_headers()
                    body = obj["Body"]
                    while True:
                        chunk = body.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    raise
                except Exception:
                    self.send_error(404)
                    return
            else:
                self.send_error(404)

        def log_message(self, fmt, *args):
            pass

    return Handler


def main() -> None:
    port = int(os.environ.get("S3MP_GALLERY_PORT", "8091"))
    gallery = Gallery()
    # deeper accept backlog + daemon threads: the page fans out dozens of
    # parallel /img/ requests, and the default backlog of 5 drops some
    ThreadingHTTPServer.request_queue_size = 128
    ThreadingHTTPServer.daemon_threads = True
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
