# A video never loads behind the proxy, but does without it

**Status:** fixed 2026-12-16, checked against the failing server.

**Symptom.** The page works, its video does not. `proxy.log` shows
`Certificate verify failed: unable to get local issuer certificate` for the video's host, on every retry.

**Cause.** The server sent its certificate and Let's Encrypt's `YR2`, but not the next one up, `Root YR` signed by
`ISRG Root X1`. `Root YR` is too new to be in certifi (2026.11.20, the latest), so the chain led nowhere. Chrome
fetches a missing certificate from the address in the one before it; mitmproxy does not. Updating certifi does not
help, and any other server with this gap fails the same way.

**Fix.** `s3_media_proxy/chains.py` does what browsers do. Verification is unchanged: certificates that are expired,
self-signed, for another name, or from an unknown root are still refused (checked against badssl.com and in
`tests/test_chains.py`).

**Worth knowing**

- mitmproxy connects to the server before the browser's request arrives, and answers every later request on that
  browser connection with the recorded error. The `tls_failed_server` hook has to clear `conn.error`, or only a new
  browser connection would benefit.
- `get_peer_cert_chain()` still returns what the server sent after verification has failed, so no second connection is
  needed to see it.
- Setting `ssl_verify_upstream_trusted_confdir` alone makes mitmproxy drop certifi's roots; both options must be set.
- OpenSSL looks that directory up by file name at verification time, so additions take effect without a restart. It
  prefers them over what the server sends, hence the pruning of expired ones at startup.
