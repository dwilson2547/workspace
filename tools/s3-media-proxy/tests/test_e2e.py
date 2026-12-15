"""End-to-end test: real MinIO container + mitmdump with the addon + curl
through the proxy against a local origin (HTTP and HTTPS/MITM).

Verifies the full second-level cache loop:
  miss -> object in bucket -> hit (served from bucket, origin content ignored)
  no-store -> bypass -> never stored
  expiry -> 304 revalidation -> revalidated, content preserved
  expiry + changed origin -> fresh miss with new content stored
  Range -> bypass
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
BYPASS_SLEEP = 1.5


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

    port = free_port()
    server = serve(str(d), port)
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
        yield f"http://127.0.0.1:{port}"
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
        return status, headers, body_f.read_bytes()


class TestSecondLevelCache:
    def test_miss_then_stored(self, proxy, origin, store):
        d, base = origin
        expected = (d / "img.png").read_bytes()
        status, headers, body = curl(proxy, f"{base}/img.png")
        assert status == 200
        assert body == expected
        assert headers.get("x-s3-media-cache") == "miss"
        meta = store.get_meta(f"{base}/img.png")
        assert meta is not None, "object never landed in the bucket"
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

    def test_range_lifecycle_bypass_seed_then_206_from_cache(self,
                                                             proxy, origin,
                                                             store):
        """Range requests are the video-player path: first one bypasses to
        the origin and triggers a background seed of the full body; the
        next range is served as a 206 slice straight from the bucket."""
        d, base = origin
        full = (d / "video.mp4").read_bytes()

        # 1. uncached: range goes to the origin (206 from origin, bypass)
        status, headers, body = curl(proxy, f"{base}/video.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "bypass"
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
        time.sleep(1.2)  # exceed max-age=1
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
            assert store.get_body(f"{base}/short.png") == body
        finally:
            (d / "short.png").write_bytes(b"SHORTLIVED-CONTENT-v1" + b"y" * 32)

    def test_seed_resumes_after_interrupted_download(self, proxy, origin,
                                                      store):
        """Regression for big-file CDN drops: the origin cuts the first
        un-ranged GET of flaky.mp4 off at half the body. The seed must
        resume with a Range request, assemble the full file, and store
        it byte-exact."""
        d, base = origin
        full = (d / "flaky.mp4").read_bytes()

        status, headers, body = curl(proxy, f"{base}/flaky.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "bypass"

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
        """Regression for signed-CDN token churn (bunkr): each page load
        mints a new ?token=, but the file is one resource. The cache key
        must normalize away the auth layer, or every reload re-seeds the
        same file and duplicates it in the bucket forever."""
        _, base = origin

        # first page load: token aaa
        status, headers, body = curl(proxy, f"{base}/tok.mp4?token=aaa",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "bypass"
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
        """Regression for the bunkr CDN pattern: origin rejects HEAD
        (405, GET/OPTIONS only) and serves the mp4 as
        application/octet-stream. The seed preflight must fall through to
        the GET, and the media check must trust the .mp4 extension."""
        d, base = origin
        full = (d / "octet.mp4").read_bytes()

        status, headers, body = curl(proxy, f"{base}/octet.mp4",
                                    "-H", "Range: bytes=0-99")
        assert status == 206
        assert headers.get("x-s3-media-cache") == "bypass"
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
