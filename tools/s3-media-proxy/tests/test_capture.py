"""Scenario tests for assembling a file from the pieces a player fetches.

Producers: mitmproxy calls the Tee once per chunk on the event loop while
fetch_missing() may be writing from a worker thread; the origin decides what a
range request is answered with (the part, the whole file, a newer version, an
error page), and may hang up at any byte."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from s3_media_proxy.capture import (
    MEMORY_LIMIT, Partial, Tee, fetch_missing, forwardable,
)
from tests.origin_server import serve

BODY = bytes(range(256)) * 40  # 10240 bytes, every offset distinguishable


def partial(total=len(BODY), **headers):
    p = Partial("key", total)
    p.describe("http://x/v.mp4", headers, {})
    return p


class TestPartial:
    def test_out_of_order_and_overlapping_pieces(self):
        # a player reads the start, jumps to the index at the end, seeks back
        p = partial()
        assert p.write(0, BODY[:1000])
        assert p.write(9000, BODY[9000:])
        assert p.missing() == [(1000, 9000)]
        assert p.write(500, BODY[500:5000])
        assert p.write(5000, BODY[5000:9500])
        assert p.missing() == [] and p.complete
        assert p.read(0, 1 << 20) == BODY

    def test_read_stops_at_the_first_gap(self):
        p = partial()
        p.write(0, BODY[:1000])
        p.write(2000, BODY[2000:3000])
        assert p.read(900, 500) == BODY[900:1000]
        assert p.read(1000, 500) == b""  # not held: must not return zeros
        assert p.read(2000, 100) == BODY[2000:2100]

    def test_big_files_go_to_disk_without_filling_the_gap(self):
        p = partial(MEMORY_LIMIT * 100)
        p.write(MEMORY_LIMIT * 99, b"tail")
        import os
        assert os.fstat(p.file.fileno()).st_blocks * 512 < MEMORY_LIMIT

    def test_more_than_the_announced_size_is_refused(self):
        assert partial(10).write(8, b"xyz") is False

    def test_late_chunks_after_close_are_ignored(self):
        p = partial()
        p.close()
        assert p.write(0, b"late") is False
        assert p.read(0, 10) == b""

    def test_versions_are_never_joined(self):
        p = partial(etag='"a"')
        assert p.same_file(len(BODY), {"ETag": '"a"'})
        assert not p.same_file(len(BODY), {"ETag": '"b"'})
        assert not p.same_file(len(BODY) + 1, {"ETag": '"a"'})
        assert not p.same_file(len(BODY), {"ETag": '"a"',
                                           "Content-Encoding": "gzip"})


class TestTee:
    def test_passes_the_chunk_on_whatever_happens_to_the_copy(self):
        p = partial()
        tee = Tee(p, 0, max_bytes=1500)
        assert tee(BODY[:1000]) == BODY[:1000]
        assert tee(BODY[1000:2000]) == BODY[1000:2000]  # over the cap
        assert tee.broken and p.held == 1000
        p.close()
        assert Tee(p, 0, 1 << 20)(b"abc") == b"abc"
        assert tee(b"") == b""  # end of stream


def test_forwardable_headers():
    out = forwardable([
        ("Referer", "https://site/"), ("cookie", "a=1"), ("cookie", "b=2"),
        ("Range", "bytes=0-"), ("If-None-Match", "x"), ("Host", "h"),
        ("Accept-Encoding", "gzip"), ("Connection", "keep-alive"),
    ])
    assert out == {"referer": "https://site/", "cookie": "a=1; b=2"}


class TestFetchMissing:
    @pytest.fixture
    def origin(self, tmp_path):
        (tmp_path / "v.mp4").write_bytes(BODY)
        (tmp_path / "flaky.mp4").write_bytes(BODY)
        server = serve(str(tmp_path), 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield tmp_path, server, f"http://127.0.0.1:{server.server_port}"
        server.shutdown()

    def run(self, p, cancel=None):
        log = []
        ok = fetch_missing(p, 3, True, cancel or threading.Event(), log.append)
        return ok, log

    def test_downloads_only_the_gaps(self, origin):
        _, server, base = origin
        p = partial()
        p.describe(f"{base}/v.mp4", {}, {"referer": "https://site/"})
        p.write(0, BODY[:4000])
        p.write(6000, BODY[6000:9000])
        assert self.run(p)[0] and p.read(0, 1 << 20) == BODY
        assert server.sent["/v.mp4"] == len(BODY) - 7000
        assert [h["Range"] for _, _, h in server.requests] == \
            ["bytes=4000-5999", "bytes=9000-10239"]
        assert all(h["Referer"] == "https://site/"
                   for _, _, h in server.requests)

    def test_continues_after_the_origin_hangs_up(self, origin):
        _, server, base = origin
        p = partial()
        p.describe(f"{base}/flaky.mp4", {}, {})
        assert self.run(p)[0] and p.read(0, 1 << 20) == BODY
        assert len(server.requests) == 2
        assert server.sent["/flaky.mp4"] == len(BODY)

    def test_starts_over_when_the_file_changed(self, origin):
        _, _, base = origin
        p = partial(etag='"older-version"')
        p.url = f"{base}/v.mp4"
        p.write(0, b"\0" * 4000)
        assert self.run(p)[0]
        assert p.read(0, 1 << 20) == BODY, "joined two versions"

    def test_gives_up_on_a_refusal(self, origin):
        _, server, base = origin
        p = partial()
        p.describe(f"{base}/gone.mp4", {}, {})
        assert self.run(p) == (False, ["origin answered 404"])
        assert len(server.requests) == 1

    @pytest.mark.parametrize("length", [True, False])
    @pytest.mark.parametrize("kind", ["text/html", "video/mp4"])
    def test_another_page_never_becomes_part_of_the_file(self, length, kind):
        """An expired link is often answered 200 with a login page, and a
        chunked reply does not even say how long it is."""
        class Page(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                if length:
                    self.send_header("Content-Length", str(len(BODY)))
                else:
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"<html>" * (len(BODY) // 6) + b"    ")

            def log_message(self, *args):
                pass

        if length and kind == "video/mp4":
            pytest.skip("nothing tells this one from the file itself")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        p = partial()
        p.describe(f"http://127.0.0.1:{server.server_port}/v.mp4",
                   {"content-type": "video/mp4"}, {})
        p.write(0, BODY[:4000])
        p.write(4100, BODY[4100:])
        try:
            assert self.run(p)[0] is False
        finally:
            server.shutdown()
        assert p.read(0, 1 << 20) == BODY[:4000]
        assert p.missing() == [(4000, 4100)]

    def test_stops_when_cancelled(self, origin):
        _, server, base = origin
        p = partial()
        p.describe(f"{base}/v.mp4", {}, {})
        cancel = threading.Event()
        cancel.set()
        assert self.run(p, cancel)[0] is False and server.requests == []


def test_late_chunks_do_not_disturb_the_upload():
    """Two responses can overlap on one file. When the first completes it, the
    upload reads the file from another thread while the second still streams;
    both use the file's one position."""
    body = bytes(range(256)) * 64 * 1024  # 16 MB
    p = partial(len(body))
    p.write(0, body)
    p.seal()
    late, stop = Tee(p, 0, 1 << 30), threading.Event()

    def stream():
        while not stop.is_set():
            late(body[:65536])

    thread = threading.Thread(target=stream)
    thread.start()
    try:
        p.file.seek(0)
        uploaded = b"".join(iter(lambda: p.file.read(100_000), b""))
    finally:
        stop.set()
        thread.join()
    assert uploaded == body
