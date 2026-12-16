"""mitmproxy addon: reach servers that send an incomplete certificate chain.

A server should send every certificate between its own and a trusted root. Many
leave one out. Browsers then fetch it from the address named in the certificate
before it ("CA Issuers", RFC 5280 4.2.2.1), so nobody notices. mitmproxy does
not, and the site fails behind the proxy only.

This adds that step. It does not loosen verification: what is fetched only fills
the gap between the server's certificate and a root that is trusted already,
and mitmproxy then verifies the connection itself, as always.

Fetched certificates are kept in a directory that OpenSSL consults by file name
(<subject hash>.<n>), so each is fetched once.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import certifi
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
from mitmproxy import ctx, tls
from OpenSSL import crypto

MISSING_ISSUER = "unable to get local issuer certificate"
MAX_LINKS = 4  # certificates fetched per chain
MAX_BYTES = 64 * 1024
TIMEOUT = 5.0
RETRY_AFTER = 60.0  # seconds before trying a hopeless server again


def default_directory() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "s3-media-proxy" / "intermediates"


def issuer_url(cert: x509.Certificate) -> Optional[str]:
    """Where the certificate says its issuer's certificate can be had."""
    try:
        access = cert.extensions.get_extension_for_class(
            x509.AuthorityInformationAccess).value
    except (x509.ExtensionNotFound, ValueError):
        return None
    for entry in access:
        where = entry.access_location
        if entry.access_method == x509.AuthorityInformationAccessOID.CA_ISSUERS \
                and isinstance(where, x509.UniformResourceIdentifier) \
                and where.value.lower().startswith("http://"):
            return where.value
    return None


def fetch(url: str) -> list[x509.Certificate]:
    # ignore proxy settings from the environment: they may point at this proxy
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=TIMEOUT) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{url}: too big for a certificate")
    for parse in (lambda: [x509.load_der_x509_certificate(data)],
                  lambda: pkcs7.load_der_pkcs7_certificates(data),
                  lambda: x509.load_pem_x509_certificates(data)):
        try:
            return parse()
        except ValueError:
            continue
    raise ValueError(f"{url}: not a certificate")


def verifies(leaf: x509.Certificate, others: list[x509.Certificate],
             roots: str) -> bool:
    store = crypto.X509Store()
    store.load_locations(roots)
    try:
        crypto.X509StoreContext(
            store, crypto.X509.from_cryptography(leaf),
            [crypto.X509.from_cryptography(c) for c in others],
        ).verify_certificate()
    except crypto.X509StoreContextError:
        return False
    return True


def missing_links(sent: list[x509.Certificate],
                  roots: str) -> list[x509.Certificate]:
    """The certificates that connect what the server sent to a trusted root;
    empty when there are none to be had."""
    leaf, known, fetched = sent[0], list(sent[1:]), []
    for _ in range(MAX_LINKS):
        last = leaf  # follow the chain up as far as it goes
        for _ in range(len(known) + 1):
            above = next((c for c in known if c.subject == last.issuer
                          and c.subject != last.subject), None)
            if above is None:
                break
            last = above
        url = issuer_url(last)
        if last.issuer == last.subject or url is None:
            return []
        new = [c for c in fetch(url) if c not in known]
        if not new:
            return []
        known += new
        fetched += new
        if verifies(leaf, known, roots):
            # a self-signed one would be a root, and those are not ours to add
            return [c for c in fetched if c.issuer != c.subject]
    return []


def save(cert: x509.Certificate, directory: Path) -> None:
    name = f"{crypto.X509.from_cryptography(cert).subject_name_hash():08x}"
    pem = cert.public_bytes(Encoding.PEM)
    for n in range(100):
        path = directory / f"{name}.{n}"
        if not path.exists():
            draft = directory / f"{name}.new"
            draft.write_bytes(pem)
            draft.replace(path)  # never half-written for a reader
            return
        if path.read_bytes() == pem:
            return


def prune(directory: Path) -> None:
    """OpenSSL prefers these over what a server sends, so an expired one would
    break sites that send its successor."""
    now, paths, kept = datetime.now(timezone.utc), list(directory.iterdir()), []
    for path in paths:
        try:
            cert = x509.load_pem_x509_certificate(path.read_bytes())
        except ValueError:
            continue
        if cert.not_valid_after_utc > now:
            kept.append(cert)
    if len(kept) < len(paths):
        for path in paths:
            path.unlink()
        for cert in kept:  # numbered anew: OpenSSL stops at the first gap
            save(cert, directory)


class ChainAddon:
    def __init__(self, directory: Optional[Path] = None):
        self.directory = directory or default_directory()
        self.roots = ""
        # both by the server's certificate, not its name: the next one on the
        # same name may be fine
        self._running: dict[x509.Certificate, asyncio.Future] = {}
        self._hopeless: dict[x509.Certificate, float] = {}  # -> try again at

    def running(self) -> None:
        if ctx.options.ssl_verify_upstream_trusted_confdir not in (
                None, str(self.directory)):
            logging.info("chains: off, a directory of CAs is configured")
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        prune(self.directory)
        # naming a directory makes mitmproxy drop its default list of roots
        # unless that is named as well
        self.roots = ctx.options.ssl_verify_upstream_trusted_ca or \
            certifi.where()
        ctx.options.update(
            ssl_verify_upstream_trusted_ca=self.roots,
            ssl_verify_upstream_trusted_confdir=str(self.directory))

    async def tls_failed_server(self, data: tls.TlsData) -> None:
        if not self.roots or not data.ssl_conn or \
                MISSING_ISSUER not in (data.conn.error or ""):
            return
        sent = [c.to_cryptography() for c in
                data.ssl_conn.get_peer_cert_chain() or []]
        if not sent:
            return
        leaf, host = sent[0], data.conn.sni or str(data.conn.address)
        if time.monotonic() < self._hopeless.get(leaf, 0):
            return
        # a page opens several connections to a host at once: one fetch
        task = self._running.get(leaf)
        if task is None:
            task = self._running[leaf] = asyncio.ensure_future(
                asyncio.to_thread(self._complete, host, sent))
            task.add_done_callback(lambda _: self._running.pop(leaf, None))
        if await asyncio.shield(task):
            # mitmproxy answers further requests on this browser connection
            # with the recorded error; without one it connects again
            data.conn.error = None
        else:
            self._hopeless[leaf] = time.monotonic() + RETRY_AFTER

    def _complete(self, host: str, sent: list[x509.Certificate]) -> bool:
        try:
            links = missing_links(sent, self.roots)
            for cert in links:
                save(cert, self.directory)
        except Exception as exc:  # unreachable, malformed, disk full
            logging.warning(f"chains: {host}: {exc}")
            return False
        if links:
            logging.info(f"chains: {host} does not send "
                         f"{', '.join(c.subject.rfc4514_string() for c in links)}"
                         f"; fetched it")
        else:
            logging.warning(f"chains: {host}: no path to a trusted root")
        return bool(links)


addons = [ChainAddon()]
