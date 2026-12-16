"""End-to-end test: real MinIO container + mitmdump with the addon + curl
through the proxy against a local origin (HTTP and HTTPS/MITM).

Verifies the full second-level cache loop:
  miss -> object in bucket -> hit (served from bucket, origin content ignored)
  no-store -> bypass -> never stored
  expiry -> 304 revalidation -> revalidated, content preserved
  expiry + changed origin -> fresh miss with new content stored
  Range -> streamed and saved; the part not watched is fetched afterwards
  HTTPS -> full MITM path works (miss then hit)
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from s3_media_proxy.store import S3Store  # noqa: E402
from tests.origin_server import serve  # noqa: E402

MINIO_USER = "testaccess"
MINIO_SECRET = "testsecret123"
BIG = os.urandom(1 << 20) * 8  # 8 MB
PLAYER = ("-H", "Sec-Fetch-Dest: video")  # what a <video> element sends


SERVERS: dict = {}  # origin servers by base URL


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            s.settimeout(0.5)
            try:
                s.connect(("127.0.0.1", port))
                return
            except OSError:
                time.sleep(0.1)
    raise TimeoutError(f"port {port} never came up")


class ProxyUrl(str):
    def __new__(cls, url, pid):
        self = super().__new__(cls, url)
        self.pid = pid
        return self

    def rss_mb(self) -> int:
        for line in Path(f"/proc/{self.pid}/status").read_text().splitlines():
            if line.startswith("VmRSS"):
                return int(line.split()[1]) // 1024
        raise RuntimeError("no VmRSS")


def wait_stored(store, url: str, timeout: float = 20.0) -> dict:
    """Storing happens after the browser has its answer."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if (meta := store.get_meta(url)) is not None:
            return meta
        time.sleep(0.1)
    raise AssertionError(f"never stored: {url}")


@pytest.fixture(scope="module")
def minio():
    port = free_port()
    # minio/minio was removed from Docker Hub (and quay.io answers 401);
    # chainguard's image is the maintained drop-in.
    container = subprocess.run(
        ["docker", "run", "-d", "--rm",
         "--name", "s3mp-e2e-minio",
         "-p", f"127.0.0.1:{port}:9000",
         "-e", f"MINIO_ROOT_USER={MINIO_USER}",
         "-e", f"MINIO_ROOT_PASSWORD={MINIO_SECRET}",
         "cgr.dev/chainguard/minio", "server", "/data"],
        capture_output=True, text=True, timeout=300,
    )
    if container.returncode != 0:
        pytest.fail(f"minio container failed to start: {container.stderr}")
    try:
        wait_port(port, timeout=60)
        yield f"http://127.0.0.1:{port}"
    finally:
        subprocess.run(["docker", "rm", "-f", "s3mp-e2e-minio"],
                       capture_output=True, timeout=60)


@pytest.fixture(scope="module")
def origin(tmp_path_factory):
    d = tmp_path_factory.mktemp("origin")
    (d / "img.png").write_bytes(b"PNGDATA-ORIGINAL" + b"x" * 64)
    (d / "img.png.cc").write_text("max-age=3600")
    (d / "short.png").write_bytes(b"SHORTLIVED-CONTENT-v1" + b"y" * 32)
    (d / "short.png.cc").write_text("max-age=1")
    (d / "nostore.png").write_bytes(b"PRIVATE-NEVER-CACHE" + b"z" * 32)
    (d / "nostore.png.cc").write_text("no-store")
    (d / "video.mp4").write_bytes(b"MP4DATA" + b"v" * 2048)
    (d / "flaky.mp4").write_bytes(b"FLAKYVIDEO" + b"f" * 4096)
    (d / "tok.mp4").write_bytes(b"TOKVIDEO" + b"t" * 2048)
    (d / "tok.mp4.cc").write_text("max-age=3600")
    (d / "octet.mp4").write_bytes(b"OCTET-VIDEO" + b"o" * 2048)
    (d / "octet.mp4.cc").write_text("max-age=3600")
    (d / "page.html").write_bytes(b"<html>not media</html>")
    for name in ("once", "left", "seek", "reload", "hot", "private"):
        (d / f"{name}.mp4").write_bytes(name.encode() + BIG)
        (d / f"{name}.mp4.cc").write_text("max-age=3600")
    (d / "private.mp4.cc").write_text("no-store")
    (d / "hot.mp4.need").write_text("Referer")
    (d / "huge.mp4").write_bytes(BIG * 12)
    (d / "huge.mp4.cc").write_text("max-age=3600")
    (d / "file.zip").write_bytes(BIG * 12)
    for name in ("cookie.png", "cors.woff2", "drawing.svg"):
        (d / name).write_bytes(b"<svg>" + name.encode() * 50)
        (d / f"{name}.cc").write_text("max-age=3600")
    (d / "cookie.png.hdr").write_text('{"Set-Cookie": "session=$n"}')
    (d / "cors.woff2.hdr").write_text(
        '{"Access-Control-Allow-Origin": "$origin", "Vary": "Origin"}')

    port = free_port()
    server = SERVERS[f"http://127.0.0.1:{port}"] = serve(str(d), port)
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    wait_port(port)
    yield d, f"http://127.0.0.1:{port}"
    server.shutdown()


@pytest.fixture(scope="module")
def mitm_ca():
    ca = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"
    mitmdump_help = subprocess.run(
        [str(PROJECT / ".venv/bin/mitmdump"), "--version"],
        capture_output=True, text=True,
    )
    assert mitmdump_help.returncode == 0, "mitmdump not runnable"
    if not ca.exists():
        # generating the CA happens on first run; do a no-op run
        port = free_port()
        p = subprocess.Popen(
            [str(PROJECT / ".venv/bin/mitmdump"), "-p", str(port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time.sleep(2.0)
        p.terminate()
        p.wait(timeout=10)
    assert ca.exists(), "mitmproxy CA cert never generated"
    return ca


@pytest.fixture(scope="module")
def proxy(minio, mitm_ca):
    port = free_port()
    env = dict(os.environ)
    env.update({
        "S3MP_ENDPOINT": minio,
        "S3MP_ACCESS_KEY": MINIO_USER,
        "S3MP_SECRET_KEY": MINIO_SECRET,
        "S3MP_BUCKET": "e2e-media-cache",
        "S3MP_CREATE_BUCKET": "1",
        # never pick up a stray .env
        "S3MP_ENV_FILE": "/nonexistent",
        "S3MP_SEED_IDLE": "0.5",
        "S3MP_NO_CACHE_HOSTS": "",  # the test origin is on this machine
        "S3MP_S3_TIMEOUT": "1",
    })
    import tempfile

    log = tempfile.NamedTemporaryFile(
        mode="w+", prefix="s3mp-proxy-", suffix=".log", delete=False
    )
    proc = subprocess.Popen(
        [str(PROJECT / ".venv/bin/mitmdump"),
         "-s", str(PROJECT / "s3_media_proxy/addon.py"),
         "-p", str(port),
         "--set", "ssl_insecure=true",
         "--set", "connection_strategy=lazy"],
        env=env, stdout=log, stderr=subprocess.STDOUT, text=True,
    )
    try:
        wait_port(port, timeout=30)
        time.sleep(1.0)  # let the addon's bucket check finish
        yield ProxyUrl(f"http://127.0.0.1:{port}", proc.pid)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log.flush()
        with open(log.name) as f:
            marker = [l for l in f.read().splitlines()
                      if "s3-media-proxy" in l or "error" in l.lower()]
        if marker:
            print("\n".join(marker), file=sys.stderr)
        os.unlink(log.name)


@pytest.fixture(scope="module")
def store(minio):
    os.environ.update({
        "S3MP_ENDPOINT": minio,
        "S3MP_ACCESS_KEY": MINIO_USER,
        "S3MP_SECRET_KEY": MINIO_SECRET,
        "S3MP_BUCKET": "e2e-media-cache",
    })
    from s3_media_proxy.config import Config

    return S3Store(Config.from_env())


def curl(proxy, url: str, *extra: str, ca: Path | None = None) -> tuple[int, dict, bytes]:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        head_f = Path(td) / "h.txt"
        body_f = Path(td) / "b.bin"
        cmd = ["curl", "-s", "-x", proxy,
               "-D", str(head_f), "-o", str(body_f),
               "-w", "%{http_code}", url]
        if ca:
            cmd += ["--cacert", str(ca)]
        cmd += list(extra)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        assert r.stdout.strip().isdigit(), f"curl failed: {r.stderr}"
        status = int(r.stdout.strip())
        headers = {}
        for line in head_f.read_text(errors="replace").splitlines():
            if ":" in line:
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip()
        # curl creates no file for a response without a body (304)
        return status, headers, body_f.read_bytes() if body_f.exists() else b""


class TestSecondLevelCache:
    def test_miss_then_stored(self, proxy, origin, store):
        d, base = origin
        expected = (d / "img.png").read_bytes()
        status, headers, body = curl(proxy, f"{base}/img.png")
        assert status == 200
        assert body == expected
        assert headers.get("x-s3-media-cache") == "miss"
        meta = wait_stored(store, f"{base}/img.png")
        assert meta["content_type"] == "image/png"
        assert store.get_body(f"{base}/img.png") == expected

    def test_hit_serves_from_bucket_not_origin(self, proxy, origin):
        d, base = origin
        original = (d / "img.png").read_bytes()
        (d / "img.png").write_bytes(b"MUTATED-AT-ORIGIN" + b"q" * 64)
        try:
            status, headers, body = curl(proxy, f"{base}/img.png")
            assert status == 200
            assert headers.get("x-s3-media-cache") == "hit"
            assert body == original, "should serve the cached copy, not origin's"
        finally:
            (d / "img.png").write_bytes(original)

    def test_no_store_bypasses_and_never_stored(self, proxy, origin, store):
        _, base = origin
        status, headers, body = curl(proxy, f"{base}/nostore.png")
        assert status == 200
        assert headers.get("x-s3-media-cache") == "bypass"
        assert store.get_meta(f"{base}/nostore.png") is None

    def test_range_lifecycle_save_complete_then_206_from_cache(self,
                                                             proxy, origin,
                                                             store):
        """Range requests are the video-player path: the first one streams
        from the origin and is saved, the rest of the file is fetched
        afterwards; the next range is served as a 206 slice from the bucket."""
        d, base = origin
        full = (d / "video.mp4").read_bytes()

        # 1. uncached: range goes to the origin (206 from origin)
        status, headers, body = curl(proxy, f"{base}/video.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "miss"
        assert body == full[:100]

        # 2. background seed lands in the bucket shortly after
        deadline = time.time() + 15
        while time.time() < deadline:
            if store.get_meta(f"{base}/video.mp4") is not None:
                break
            time.sleep(0.5)
        meta = store.get_meta(f"{base}/video.mp4")
        assert meta is not None, "seed never stored the full body"
        assert store.get_body(f"{base}/video.mp4") == full

        # 3. repeat range: 206 slice served from the bucket
        status, headers, body = curl(proxy, f"{base}/video.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "hit-range"
        assert headers.get("content-range") == f"bytes 0-99/{len(full)}"
        assert body == full[:100]

        # 4. seek (open-ended from offset)
        status, headers, body = curl(proxy, f"{base}/video.mp4",
                                    "-H", "Range: bytes=1000-")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "hit-range"
        assert body == full[1000:]

        # 5. tail (suffix form)
        status, headers, body = curl(proxy, f"{base}/video.mp4",
                                    "-H", "Range: bytes=-64")
        assert status == 206
        assert body == full[-64:]

    def test_revalidation_304_preserves_content(self, proxy, origin):
        _, base = origin
        status, headers, body = curl(proxy, f"{base}/short.png")
        assert headers.get("x-s3-media-cache") == "miss"
        first = body
        time.sleep(1.5)  # exceed max-age=1
        status, headers, body = curl(proxy, f"{base}/short.png")
        assert status == 200
        assert headers.get("x-s3-media-cache") == "revalidated"
        assert body == first, "304 revalidation must serve the stored copy"

    def test_revalidation_200_stores_new_content(self, proxy, origin, store):
        d, base = origin
        time.sleep(1.2)  # ensure stale
        (d / "short.png").write_bytes(b"SHORTLIVED-CONTENT-v2" + b"y" * 32)
        try:
            status, headers, body = curl(proxy, f"{base}/short.png")
            assert status == 200
            assert headers.get("x-s3-media-cache") == "miss"
            assert b"v2" in body
            time.sleep(0.5)
            assert store.get_body(f"{base}/short.png") == body
        finally:
            (d / "short.png").write_bytes(b"SHORTLIVED-CONTENT-v1" + b"y" * 32)

    def test_seed_resumes_after_interrupted_download(self, proxy, origin,
                                                      store):
        """Regression for big-file CDN drops: the origin cuts the first long
        reply of flaky.mp4 off halfway. The download must continue from
        there, assemble the full file, and store it byte-exact."""
        d, base = origin
        full = (d / "flaky.mp4").read_bytes()

        status, headers, body = curl(proxy, f"{base}/flaky.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "miss"

        deadline = time.time() + 20
        while time.time() < deadline:
            if store.get_meta(f"{base}/flaky.mp4") is not None:
                break
            time.sleep(0.5)
        meta = store.get_meta(f"{base}/flaky.mp4")
        assert meta is not None, "seed never completed after the cutoff"
        assert meta["size"] == len(full)
        assert store.get_body(f"{base}/flaky.mp4") == full

        status, headers, body = curl(proxy, f"{base}/flaky.mp4",
                                    "-H", "Range: bytes=0-99")
        assert headers.get("x-s3-media-cache") == "hit-range"
        assert body == full[:100]

    def test_rotating_signed_tokens_share_one_cache_entry(self, proxy,
                                                           origin, store):
        """Regression for signed-CDN token churn: each page load
        mints a new ?token=, but the file is one resource. The cache key
        must normalize away the auth layer, or every reload re-seeds the
        same file and duplicates it in the bucket forever."""
        _, base = origin

        # first page load: token aaa
        status, headers, body = curl(proxy, f"{base}/tok.mp4?token=aaa",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "miss"
        key = f"{base}/tok.mp4"
        deadline = time.time() + 15
        while time.time() < deadline:
            if store.get_meta(key) is not None:
                break
            time.sleep(0.5)
        assert store.get_meta(key) is not None, "seed never stored"

        # second page load: fresh token bbb — must hit the same entry
        status, headers, body = curl(proxy, f"{base}/tok.mp4?token=bbb",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "hit-range"
        # and no new entry was created under the tokened URLs
        assert store.get_meta(f"{base}/tok.mp4?token=bbb") is None

    def test_head_rejecting_octet_stream_origin_still_caches(self, proxy,
                                                             origin, store):
        """Regression for a file-host CDN pattern: origin rejects HEAD
        (405, GET/OPTIONS only) and serves the mp4 as
        application/octet-stream. Nothing may depend on HEAD, and the media
        check must trust the .mp4 extension."""
        d, base = origin
        full = (d / "octet.mp4").read_bytes()

        status, headers, body = curl(proxy, f"{base}/octet.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "miss"
        assert body == full[:100]

        deadline = time.time() + 15
        while time.time() < deadline:
            if store.get_meta(f"{base}/octet.mp4") is not None:
                break
            time.sleep(0.5)
        meta = store.get_meta(f"{base}/octet.mp4")
        assert meta is not None, "seed never fell through HEAD-405 to GET"
        assert meta["content_type"] == "application/octet-stream"
        assert store.get_body(f"{base}/octet.mp4") == full

        status, headers, body = curl(proxy, f"{base}/octet.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "hit-range"
        assert body == full[:100]


@pytest.fixture
def server(origin):
    """The origin's record of requests and bytes sent, emptied."""
    srv = SERVERS[origin[1]]
    srv.requests.clear()
    srv.sent.clear()
    return srv


class TestOneDownload:
    """Whatever the player does, a file costs its own size once."""

    def test_playing_it_through(self, proxy, origin, store, server):
        d, base = origin
        _, headers, body = curl(proxy, f"{base}/once.mp4", *PLAYER,
                                "-H", "Range: bytes=0-")
        assert headers["x-s3-media-cache"] == "miss"
        assert wait_stored(store, f"{base}/once.mp4")["size"] == len(body)
        time.sleep(1)
        assert server.sent["/once.mp4"] == len(body)
        assert len(server.requests) == 1
        assert store.get_body(f"{base}/once.mp4") == body

    def test_leaving_early_fetches_only_the_rest(self, proxy, origin, store,
                                                 server):
        d, base = origin
        full = (d / "left.mp4").read_bytes()
        subprocess.run(
            ["curl", "-s", "-x", proxy, *PLAYER, "-H", "Range: bytes=0-",
             "--limit-rate", "2M", "--max-time", "1", "-o", "/dev/null",
             f"{base}/left.mp4"], timeout=10)
        wait_stored(store, f"{base}/left.mp4")
        assert store.get_body(f"{base}/left.mp4") == full
        ranges = [h["Range"] for _, _, h in server.requests]
        assert len(ranges) == 2 and ranges[1] != "bytes=0-", ranges
        # the origin may have written into socket buffers nobody read
        assert server.sent["/left.mp4"] < len(full) * 1.75

    def test_pieces_from_seeking_are_joined(self, proxy, origin, store, server):
        d, base = origin
        full = (d / "seek.mp4").read_bytes()
        for span in ("6000000-", "0-2999999", "3000000-5999999"):
            curl(proxy, f"{base}/seek.mp4", "-H", f"Range: bytes={span}")
        wait_stored(store, f"{base}/seek.mp4")
        assert store.get_body(f"{base}/seek.mp4") == full
        assert server.sent["/seek.mp4"] == len(full)

    def test_player_returning_before_it_is_stored(self, proxy, origin, server):
        d, base = origin
        full = (d / "reload.mp4").read_bytes()
        curl(proxy, f"{base}/reload.mp4", "-H", "Range: bytes=0-4999999")
        _, headers, body = curl(proxy, f"{base}/reload.mp4", *PLAYER,
                                "-H", "Range: bytes=1000000-")
        assert headers["x-s3-media-cache"] == "hit-range"
        assert body == full[1000000:1000000 + (2 << 20)]
        assert headers["content-range"] == \
            f"bytes 1000000-{1000000 + (2 << 20) - 1}/{len(full)}"

    def test_the_browsers_own_headers_are_used(self, proxy, origin, store,
                                               server):
        _, base = origin
        curl(proxy, f"{base}/hot.mp4", "-e", "https://site/",
             "-H", "Cookie: a=1", "-H", "Range: bytes=0-99")
        wait_stored(store, f"{base}/hot.mp4")
        assert server.requests[-1][2]["Cookie"] == "a=1"

    def test_no_store_video_is_never_stored(self, proxy, origin, store, server):
        _, base = origin
        _, headers, _ = curl(proxy, f"{base}/private.mp4",
                             "-H", "Range: bytes=0-99")
        assert headers["x-s3-media-cache"] == "bypass"
        time.sleep(1.5)
        assert store.get_meta(f"{base}/private.mp4") is None
        assert len(server.requests) == 1


class TestDamagedEntries:
    """Metadata without its body: one object's problem, not an outage."""

    @pytest.fixture
    def damaged(self, proxy, origin, store, request):
        d, base = origin
        name, max_age = request.param
        (d / name).write_bytes(name.encode() * 300)
        (d / f"{name}.cc").write_text(f"max-age={max_age}")
        url = f"{base}/{name}"
        curl(proxy, url)
        wait_stored(store, url)
        store.client.delete_object(
            Bucket=store.config.bucket, Key=store.body_key(url))
        time.sleep(max_age + 0.5 if max_age < 10 else 0)
        return url, (d / name).read_bytes()

    @pytest.mark.parametrize("damaged", [("lost.png", 3600), ("lost1.png", 1)],
                             indirect=True, ids=["fresh", "stale"])
    def test_is_fetched_and_stored_again(self, proxy, origin, store, damaged):
        url, full = damaged
        status, headers, body = curl(proxy, url)
        assert (status, headers["x-s3-media-cache"]) == (200, "miss")
        assert body == full
        _, headers, _ = curl(proxy, f"{origin[1]}/img.png")
        assert headers["x-s3-media-cache"] == "hit", "cache went off"
        time.sleep(0.5)
        assert store.get_body(url) == full

    @pytest.mark.parametrize("damaged", [("lost.mp4", 3600)], indirect=True)
    def test_range(self, proxy, store, damaged):
        url, full = damaged
        status, headers, body = curl(proxy, url, "-H", "Range: bytes=10-99")
        assert (status, headers["x-s3-media-cache"]) == (206, "miss")
        assert body == full[10:100]
        deadline = time.time() + 10
        while time.time() < deadline:
            _, headers, body = curl(proxy, url, "-H", "Range: bytes=10-99")
            if headers["x-s3-media-cache"] == "hit-range":
                assert body == full[10:100]
                return
            time.sleep(0.5)
        raise AssertionError("never stored again")

    @pytest.mark.parametrize("damaged", [("lost2.png", 1)], indirect=True)
    def test_a_browser_with_its_own_copy_keeps_it(self, proxy, damaged):
        import hashlib

        url, full = damaged
        etag = hashlib.md5(full).hexdigest()
        status, _, _ = curl(proxy, url, "-H", f'If-None-Match: "{etag}"')
        assert status == 304


class TestNothingIsHeldBack:
    def test_event_stream_arrives_as_it_happens(self, proxy, origin):
        r = subprocess.run(
            ["curl", "-s", "-x", proxy, "-o", "/dev/null", "-w",
             "%{time_starttransfer} %{time_total}", f"{origin[1]}/events"],
            capture_output=True, text=True, timeout=20)
        first, total = map(float, r.stdout.split())
        assert total > 2.5 and first < 0.5

    def test_memory_stays_flat(self, proxy, origin, store):
        _, base = origin
        before = proxy.rss_mb()
        curl(proxy, f"{base}/file.zip")  # 96 MB, not media
        curl(proxy, f"{base}/huge.mp4", *PLAYER, "-H", "Range: bytes=0-")
        size = wait_stored(store, f"{base}/huge.mp4")["size"]
        for start in (0, 10_000_000, 20_000_000, 30_000_000):
            _, headers, body = curl(proxy, f"{base}/huge.mp4", *PLAYER,
                                    "-H", f"Range: bytes={start}-")
            assert headers["x-s3-media-cache"] == "hit-range"
            assert len(body) == 2 << 20
            assert headers["content-range"] == \
                f"bytes {start}-{start + len(body) - 1}/{size}"
        # some 200 MB went through
        assert proxy.rss_mb() - before < 150

    def test_other_clients_get_the_whole_range(self, proxy, origin):
        # curl and scrapers would take a short reply for the complete file
        d, base = origin
        _, _, body = curl(proxy, f"{base}/huge.mp4", "-H", "Range: bytes=5-")
        assert len(body) == (d / "huge.mp4").stat().st_size - 5


class TestReplayedHeaders:
    def test_cookies_are_neither_stored_nor_replayed(self, proxy, origin, store):
        url = f"{origin[1]}/cookie.png"
        _, first, _ = curl(proxy, url)
        assert first["set-cookie"].startswith("session=")
        meta = wait_stored(store, url)
        assert "set-cookie" not in {k.lower() for k in meta["headers"]}
        # an entry written before this rule
        meta["headers"]["Set-Cookie"] = "session=old"
        store.touch_meta(url, meta)
        _, second, _ = curl(proxy, url)
        assert second["x-s3-media-cache"] == "hit"
        assert "set-cookie" not in second

    def test_cors_headers_match_the_asking_site(self, proxy, origin, store):
        url = f"{origin[1]}/cors.woff2"
        seen = []
        for site in ("https://a", "https://b", "https://b"):
            _, h, _ = curl(proxy, url, "-H", f"Origin: {site}")
            assert h["access-control-allow-origin"] == site
            seen.append(h["x-s3-media-cache"])
            wait_stored(store, url)
            time.sleep(0.5)
        assert seen == ["miss", "miss", "hit"]

    def test_image_format_suits_the_client(self, proxy, origin, store):
        url = f"{origin[1]}/negotiated"
        seen = []
        for accept, format in 2 * (("image/avif,image/webp,*/*", b"avif"),
                                   ("image/webp,*/*", b"webp"),
                                   ("*/*", b"jpeg")):
            _, h, body = curl(proxy, url, "-H", f"Accept: {accept}")
            assert body == format
            seen.append(h["x-s3-media-cache"])
            time.sleep(0.5)
        assert seen == ["miss"] * 3 + ["hit"] * 3

    def test_compressed_svg_is_stored_decoded(self, proxy, origin, store):
        d, base = origin
        full = (d / "drawing.svg").read_bytes()
        curl(proxy, f"{base}/drawing.svg", "--compressed")
        assert wait_stored(store, f"{base}/drawing.svg")["size"] == len(full)
        _, headers, body = curl(proxy, f"{base}/drawing.svg")
        assert headers["x-s3-media-cache"] == "hit" and body == full


class TestHttpsMitm:
    def test_https_miss_and_hit(self, proxy, origin, mitm_ca, tmp_path,
                                 store):
        # separate https origin on another port
        import subprocess as sp

        d, _ = origin
        port = free_port()
        cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
        sp.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(key), "-out", str(cert),
                "-days", "2", "-nodes", "-subj", "/CN=127.0.0.1"],
               capture_output=True, check=True, timeout=60)
        server = serve(str(d), port, str(cert), str(key))
        import threading

        threading.Thread(target=server.serve_forever, daemon=True).start()
        wait_port(port)
        base = f"https://127.0.0.1:{port}"

        status, headers, body = curl(proxy, f"{base}/img.png", ca=mitm_ca)
        assert status == 200
        assert headers.get("x-s3-media-cache") == "miss"
        original = (d / "img.png").read_bytes()
        assert body == original
        wait_stored(store, f"{base}/img.png")

        (d / "img.png").write_bytes(b"HTTPS-MUTATED" + b"w" * 64)
        try:
            status, headers, body = curl(proxy, f"{base}/img.png", ca=mitm_ca)
            # cached 1s ago with max-age=3600 -> must be a bucket hit serving
            # the pre-mutation bytes, proving the full MITM path caches
            assert headers.get("x-s3-media-cache") == "hit"
            assert body == original
        finally:
            (d / "img.png").write_bytes(original)
        server.shutdown()


class TestBucketTools:
    """The gallery and the cleanup, on a bucket prefix of their own."""

    @pytest.fixture
    def box(self, store, request):
        from dataclasses import replace

        return S3Store(replace(store.config, prefix=request.node.name))

    @staticmethod
    def entry(box, key, body=b"body", stored_at=1.0, url=None, **meta):
        box.put(key, {"url": url or key, "stored_at": stored_at,
                      "size": len(body), "headers": {}, **meta}, body)

    @staticmethod
    def names(box) -> set[str]:
        return {o["Key"].split("/", 1)[1] for o in box.client.list_objects_v2(
            Bucket=box.config.bucket, Prefix=box.config.prefix + "/")
            .get("Contents", [])}

    def test_cleanup(self, box):
        from s3_media_proxy.cleanup import apply, plan

        u = "https://x.y"
        for n in (1, 2, 3):  # one file under three signed URLs
            self.entry(box, f"{u}/v.mp4?token={n}", b"video", stored_at=n)
        self.entry(box, f"{u}/a.png", headers={"Set-Cookie": "s=1", "Vary": "x"})
        self.entry(box, f"{u}/fine.png", headers={"Vary": "x"})
        for kind in ("", "#webp", "#plain"):  # one URL, three kinds of client
            self.entry(box, f"{u}/n{kind}", kind.encode(), url=f"{u}/n")
        # the target key is taken by something else: hands off
        self.entry(box, f"{u}/w.mp4", b"other", stored_at=1)
        self.entry(box, f"{u}/w.mp4?token=1", b"newer", stored_at=2)
        before = self.names(box)

        todo = plan(box)
        assert self.names(box) == before, "planning must not write"
        # the proxy updates one entry and stores another before it is applied
        self.entry(box, f"{u}/busy.png", headers={"Age": "1"}, stored_at=1)
        self.entry(box, f"{u}/late.mp4?token=1", b"old", stored_at=1)
        stale = plan(box)
        self.entry(box, f"{u}/busy.png", b"v2", headers={"Age": "2"}, stored_at=9)
        self.entry(box, f"{u}/late.mp4", b"new", stored_at=9)
        assert apply(box, {**stale, "delete": [], "differs": [],
                           "headers": [e for e in stale["headers"] if "busy" in e["key"]],
                           "move": [e for e in stale["move"] if "late" in e["key"]]}) == 2
        assert box.get_meta(f"{u}/busy.png")["headers"] == {"Age": "2"}
        assert box.get_body(f"{u}/late.mp4") == b"new"
        for key in (f"{u}/busy.png", f"{u}/late.mp4", f"{u}/late.mp4?token=1"):
            for k in (box.meta_key(key), box.body_key(key)):
                box.client.delete_object(Bucket=box.config.bucket, Key=k)

        assert {k: len(v) for k, v in todo.items()} == {
            "headers": 1, "move": 1, "delete": 2, "differs": 1}
        assert apply(box, todo) == 0

        assert box.get_body(f"{u}/v.mp4") == b"video"
        assert box.get_meta(f"{u}/v.mp4")["url"] == f"{u}/v.mp4?token=3"
        assert box.get_meta(f"{u}/a.png")["headers"] == {"Vary": "x"}
        assert box.get_body(f"{u}/w.mp4") == b"other"
        assert box.get_body(f"{u}/w.mp4?token=1") == b"newer"
        assert len(self.names(box)) == 2 * 8
        again = plan(box)
        assert not (again["headers"] or again["move"] or again["delete"])

    def test_expiry(self, proxy, box, store):
        from dataclasses import replace
        from datetime import datetime, timezone

        def rules():
            return {r["ID"]: r["Expiration"]["Days"] for r in
                    box.client.get_bucket_lifecycle_configuration(
                        Bucket=box.config.bucket)["Rules"]}

        assert rules() == {"s3-media-proxy s3mp": 7}, "set by the proxy"
        box.ensure_expiry()
        mine = f"s3-media-proxy {box.config.prefix}"
        assert rules() == {"s3-media-proxy s3mp": 7, mine: 7}
        self.entry(box, "https://x.y/a.png")
        head = box.client.head_object(
            Bucket=box.config.bucket, Key=box.body_key("https://x.y/a.png"))
        # the server's own calculation: whole days, rounded up to midnight
        assert mine in head["Expiration"]
        when = datetime.strptime(head["Expiration"].split('"')[1],
                                 "%a, %d %b %Y %H:%M:%S GMT")
        days = (when.replace(tzinfo=timezone.utc) -
                datetime.now(timezone.utc)).total_seconds() / 86400
        assert 7 <= days <= 8
        S3Store(replace(box.config, expire_days=3)).ensure_expiry()
        assert rules()[mine] == 3
        S3Store(replace(box.config, expire_days=0)).ensure_expiry()
        assert rules() == {"s3-media-proxy s3mp": 7}
        S3Store(replace(store.config, expire_days=0)).ensure_expiry()
        with pytest.raises(ClientError):
            rules()
        store.ensure_bucket()
        assert rules() == {"s3-media-proxy s3mp": 7}

    def test_gallery(self, box, monkeypatch):
        from s3_media_proxy.gallery import Gallery

        for key, value in {"ENDPOINT": box.config.endpoint,
                           "PREFIX": box.config.prefix,
                           "ENV_FILE": "/nonexistent"}.items():
            monkeypatch.setenv(f"S3MP_{key}", value)
        gallery = Gallery()
        gallery.LIMIT = 3
        u = "https://x.y"
        self.entry(box, f"{u}/oldest.png", content_type="image/png")
        time.sleep(1.1)  # S3 dates have whole seconds
        self.entry(box, f"{u}/v.mp4?token=1", stored_at=2,
                   content_type="application/octet-stream")
        self.entry(box, f"{u}/a.mp3", stored_at=3, content_type="audio/mpeg")
        self.entry(box, f"{u}/f.woff2", stored_at=4, content_type="font/woff2")

        self.entry(box, f"{u}/expired.png", content_type="image/png")
        box.client.delete_object(
            Bucket=box.config.bucket, Key=box.body_key(f"{u}/expired.png"))

        page = gallery.render("")
        assert "expired.png" not in page
        assert page.index("f.woff2") < page.index("a.mp3") < page.index("v.mp4")
        assert "oldest.png" not in page and "3 items (and 1 older)" in page
        assert "load(this,'video'" in page and "load(this,'audio'" in page
        assert "<img" not in page
        # styles belong inside the style element, not on the page
        assert ".footer" not in page.split("</style>", 1)[1]

        # a refresh reads only what changed
        reads = []
        real = gallery.store.client.get_object
        monkeypatch.setattr(gallery.store.client, "get_object",
                            lambda **kw: reads.append(kw["Key"]) or real(**kw))
        time.sleep(1.1)
        self.entry(box, f"{u}/new.png", stored_at=5, content_type="image/png")
        assert "new.png" in gallery.render("", refresh=True)
        assert reads == [box.meta_key(f"{u}/new.png")]


class TestStoreOutage:
    """Last in the file: it takes the module's MinIO away for a while."""

    def test_browsing_goes_on_and_caching_comes_back(self, proxy, origin):
        _, base = origin

        def page() -> float:
            t0 = time.time()
            status, _, _ = curl(proxy, f"{base}/page.html")
            assert status == 200
            return time.time() - t0

        # paused: connections are accepted and never answered, the worst case
        subprocess.run(["docker", "pause", "s3mp-e2e-minio"], check=True,
                       capture_output=True, timeout=30)
        try:
            assert page() < 4  # the one that finds out
            assert page() < 0.5
            _, headers, _ = curl(proxy, f"{base}/img.png")
            assert headers["x-s3-media-cache"] == "bypass"
        finally:
            subprocess.run(["docker", "unpause", "s3mp-e2e-minio"],
                           capture_output=True, timeout=30)
        deadline = time.time() + 20
        while time.time() < deadline:
            _, headers, _ = curl(proxy, f"{base}/img.png")
            if headers["x-s3-media-cache"] == "hit":
                return
            time.sleep(0.5)
        raise AssertionError("caching never resumed")
