"""Servers that leave a certificate out of their chain, through a real mitmdump.

A CA of our own issues root -> intermediate -> server certificate; the HTTPS
server sends only its own, and a plain HTTP server hands out the intermediate,
like a real CA does."""

import datetime
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding, NoEncryption, PrivateFormat,
)

from s3_media_proxy.chains import missing_links, prune, save
from tests.test_e2e import PROJECT, free_port, wait_port

NOW = datetime.datetime.now(datetime.timezone.utc)
DAY = datetime.timedelta(days=1)


class Issued:
    def __init__(self, name, issuer=None, *, ca=True, host="localhost",
                 aia=None, expires=NOW + 30 * DAY):
        self.key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name.from_rfc4514_string(f"CN={name}")
        build = (
            x509.CertificateBuilder().subject_name(subject)
            .issuer_name(issuer.cert.subject if issuer else subject)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(NOW - 60 * DAY).not_valid_after(expires)
            .add_extension(x509.BasicConstraints(ca, None), critical=True))
        if not ca:
            build = build.add_extension(x509.SubjectAlternativeName(
                [x509.DNSName(host)]), critical=False)
        if aia:
            build = build.add_extension(x509.AuthorityInformationAccess([
                x509.AccessDescription(
                    x509.AuthorityInformationAccessOID.CA_ISSUERS,
                    x509.UniformResourceIdentifier(aia))]), critical=False)
        self.cert = build.sign(
            issuer.key if issuer else self.key, hashes.SHA256())

    def pem(self):
        return self.cert.public_bytes(Encoding.PEM)


def serve(answer, cert=None, tmp=None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            server.seen.append(self.path)
            status, body = answer(self.path)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.seen = []
    if cert:
        path = tmp / f"{server.server_port}.pem"
        path.write_bytes(cert.pem() + cert.key.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="module")
def pki():
    files: dict[str, bytes] = {}
    ca = serve(lambda path: (200, files[path]) if path in files else (404, b""))
    base = f"http://127.0.0.1:{ca.server_port}"
    root, stranger = Issued("Root"), Issued("Stranger")
    middle = Issued("Middle", root)
    files["/middle"] = middle.cert.public_bytes(Encoding.DER)
    files["/stranger"] = stranger.cert.public_bytes(Encoding.DER)
    return {
        "ca": ca, "root": root, "middle": middle,
        "good": Issued("good", middle, ca=False, aia=f"{base}/middle"),
        "mismatch": Issued("other", middle, ca=False, host="other.test",
                           aia=f"{base}/middle"),
        "untrusted": Issued("rogue", stranger, ca=False, aia=f"{base}/stranger"),
        "gone": Issued("gone", middle, ca=False, aia=f"{base}/nothing"),
        "silent": Issued("silent", middle, ca=False),
    }


@pytest.fixture
def through(pki, tmp_path):
    """get(name) -> HTTP status of a server with that certificate."""
    running = []

    def start(*scripts):
        port = free_port()
        (tmp_path / "root.pem").write_bytes(pki["root"].pem())
        running.append(subprocess.Popen(
            [str(PROJECT / ".venv/bin/mitmdump"), "-q", "-p", str(port),
             "--listen-host", "127.0.0.1",
             "--set", f"ssl_verify_upstream_trusted_ca={tmp_path}/root.pem",
             *[a for s in scripts for a in ("-s", str(PROJECT / s))]],
            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                 "XDG_CACHE_HOME": str(tmp_path)}))
        wait_port(port)
        servers = {}

        def get(name):
            if name not in servers:
                servers[name] = serve(lambda _: (200, b"ok"), pki[name], tmp_path)
            result = subprocess.run(
                ["curl", "-sk", "-o", "/dev/null", "-w", "%{http_code}",
                 "--max-time", "20", "-x", f"http://127.0.0.1:{port}",
                 f"https://localhost:{servers[name].server_port}/"],
                capture_output=True, text=True)
            return int(result.stdout)

        return get

    yield start
    for process in running:
        process.terminate()
        process.wait(timeout=10)


def stored(tmp_path):
    return list((tmp_path / "s3-media-proxy/intermediates").iterdir())


def test_the_missing_certificate_is_fetched_once(pki, through, tmp_path):
    assert through()("good") == 502, "mitmproxy by itself"
    get = through("s3_media_proxy/chains.py")
    pki["ca"].seen.clear()
    assert [get("good") for _ in range(3)] == [200] * 3
    assert pki["ca"].seen == ["/middle"]
    assert len(stored(tmp_path)) == 1
    # and not again after a restart
    assert through("s3_media_proxy/chains.py")("good") == 200
    assert pki["ca"].seen == ["/middle"]


def test_verification_is_as_strict_as_before(pki, through, tmp_path):
    get = through("s3_media_proxy/chains.py")
    assert get("untrusted") == 502 and stored(tmp_path) == []
    # completing the chain does not excuse the wrong name
    assert get("mismatch") == 502
    assert get("good") == 200 and get("untrusted") == 502


def test_a_hopeless_server_is_not_tried_every_time(pki, through):
    get = through("s3_media_proxy/chains.py")
    pki["ca"].seen.clear()
    assert [get("gone") for _ in range(3)] + [get("silent")] == [502] * 4
    assert pki["ca"].seen == ["/nothing"]


def test_a_root_is_never_added(pki, tmp_path):
    (tmp_path / "root.pem").write_bytes(pki["root"].pem())
    assert missing_links([pki["untrusted"].cert], str(tmp_path / "root.pem")) == []
    assert missing_links([pki["good"].cert], str(tmp_path / "root.pem")) == \
        [pki["middle"].cert]


def test_expired_certificates_are_dropped(pki, tmp_path):
    # same name, so they share a file name: x.0 (expired) and x.1
    old = Issued("Middle", pki["root"], expires=NOW - DAY)
    for cert in (old.cert, pki["middle"].cert, pki["middle"].cert):
        save(cert, tmp_path)
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".0", ".1"]
    prune(tmp_path)
    left, = tmp_path.iterdir()
    assert left.suffix == ".0" and left.read_bytes() == pki["middle"].pem()
