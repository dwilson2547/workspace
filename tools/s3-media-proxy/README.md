# s3-media-proxy

A local proxy that gives your browser a durable, S3-backed second-level cache for page media.
As you browse, images/video/audio/fonts are teed to a MinIO/S3 bucket on retrieval; repeat
requests are served straight from the bucket while the cached copy is fresh, with 304
revalidation when it goes stale. The browser keeps its own local cache — this sits in front of
it as a shared, wipe-proof tier.

```text
browser ──► mitmproxy (this addon) ──► internet
              │  miss: tee media to S3
              │  hit:  serve from S3 (no origin request)
              │  stale: conditional request → 304 → serve S3 copy
              ▼
           MinIO / S3 bucket (durable archive — nothing is ever deleted)
```

## How it behaves

Every media response carries an `X-S3-Media-Cache` debug header:

| Value | Meaning |
|---|---|
| `miss` | fetched from origin, stored in the bucket |
| `hit` | served from the bucket, origin not contacted |
| `revalidated` | copy was stale; origin returned 304; stored copy served |
| `hit-range` | a `Range` request served as a `206` slice of the cached body |
| `bypass` | not eligible (non-GET, non-media, `no-store`, uncached Range) |

Policy details (see `s3_media_proxy/policy.py`):
- Only `GET`, `200`, and content types matching `S3MP_CONTENT_TYPES` (default `image/,video/,audio/,font/`) are cached.
- `Cache-Control: no-store` is honored (never stored). `no-cache` is stored but always revalidated. `private` is ignored — this proxy serves exactly one local user.
- Freshness comes from `max-age`/`s-maxage`, falling back to `Expires - Date`; responses without any freshness info are cached but revalidated on every use.
- Stale copies revalidate with `If-None-Match`/`If-Modified-Since`; a 304 refreshes the entry, a changed 200 replaces it.
- Nothing is ever evicted: the bucket doubles as a browsing-media archive.
- If S3 is unreachable, the proxy degrades to plain passthrough (browsing keeps working).

## Setup

```bash
cd tools/s3-media-proxy
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp env.example .env   # then fill in your MinIO endpoint / keys / bucket
./run.sh              # starts mitmdump, log in proxy.log
```

Then in your browser:
1. Set the HTTP/HTTPS proxy to `127.0.0.1:8080` (or your `S3MP_PROXY_PORT`).
2. Trust the mitmproxy CA: import `~/.mitmproxy/mitmproxy-ca-cert.pem` as a
   certificate authority for websites (browsers require this for HTTPS
   interception; it is generated on first run of `./run.sh`).
3. Browse image-heavy sites and check `proxy.log` or the `X-S3-Media-Cache`
   response header (devtools → network tab).

`./kill.sh` stops it.

`./gallery.sh` opens a local gallery at `http://127.0.0.1:8091` — every cached
media item rendered inline (images, video players), newest first, with source
URL, type, size and age; filter by URL substring in the search box. Runs off
the bucket directly, no proxy needed.

### One-command browser launch (WSL Chrome)

```bash
./browse.sh [start-url]
```

Note: WSL's GPU passthrough does not expose NVIDIA video decode, so
Chrome inside WSL software-decodes video on the CPU — multiple
autoplaying videos can stall. The GPU flags are opt-in
(`S3MP_CHROME_GPU=1`) and only safe if `vainfo` shows a decode profile,
which on NVIDIA+WSL it currently cannot.

### Windows Chrome + WSL proxy (recommended: hardware video decode)

`windows-browse.bat` (also copied to the Windows desktop) starts the
proxy in WSL, imports the mitmproxy CA into the Windows user cert store,
and launches Windows Chrome through `127.0.0.1:8090` with a dedicated
profile. Full DXVA hardware decode + the whole S3 media cache. Verify
media serving with the `x-s3-media-cache` response header in devtools;
the gallery is reachable from Windows at `http://127.0.0.1:8091`.

Starts the proxy, trusts the mitmproxy CA in Chrome's NSS store (installs
`libnss3-tools` with sudo the first time), and launches Chrome routed through
the proxy with a dedicated profile (`~/.cache/s3-media-proxy-chrome-profile`).
Closing Chrome stops the proxy. Revoke the CA later with
`certutil -D -d sql:~/.pki/nssdb -n mitmproxy-ca`.

### Quick check without a browser

```bash
curl -x http://127.0.0.1:8080 -D - -o /dev/null https://www.wikipedia.org/portal/wikipedia.org/assets/img/Wikipedia-logo-v2.png
```

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `S3MP_ENDPOINT` | `http://127.0.0.1:9000` | S3/MinIO endpoint |
| `S3MP_ACCESS_KEY` / `S3MP_SECRET_KEY` | — | credentials |
| `S3MP_BUCKET` | `media-cache` | bucket name (created if missing) |
| `S3MP_PROXY_PORT` | `8080` | proxy listen port |
| `S3MP_CONTENT_TYPES` | `image/,video/,audio/,font/` | cacheable content-type prefixes |
| `S3MP_MAX_CACHE_BYTES` | `104857600` | responses larger than this are not stored |
| `S3MP_SEED_RANGES` | `1` | seed uncached range-requested media with a background full fetch |
| `S3MP_SEED_CONCURRENCY` | `3` | max concurrent background seed fetches |
| `S3MP_PREFIX` | `s3mp` | object key prefix (`<prefix>/meta|body/<sha256(url)>`) |

## Tests

```bash
.venv/bin/python -m pytest tests/ -v
```

- `tests/test_policy.py` — unit tests for cacheability/freshness rules.
- `tests/test_e2e.py` — spins up a real MinIO container, a local origin with
  conditional-GET support, and the proxy; drives it with curl over both HTTP
  and HTTPS (full MITM path) and asserts bucket contents.

The dev MinIO used by tests is `cgr.dev/chainguard/minio` — `minio/minio` was
removed from Docker Hub and `quay.io/minio/minio` returns 401 for all tags.
A `docker-compose.yml` is included if you want a standing local MinIO on
`127.0.0.1:9000` instead of your real node.

## Limitations / deferred

- `Range` requests (video streaming/seeking) are served as `206` slices from
  the cached full body, read from S3 as byte ranges (a seek into a 100 MB
  video pulls only the requested slice from the bucket).
- Uncached video range requests stream through to the browser as bytes arrive
  (mitmproxy streaming mode) while one background full fetch seeds the cache;
  at most `S3MP_SEED_CONCURRENCY` (default 3) seeds run at once so fast
  scrolling doesn't saturate the connection. `S3MP_SEED_RANGES=0` disables
  seeding. Tradeoff: the first watch of each video costs roughly double
  bandwidth, and only media up to `S3MP_MAX_CACHE_BYTES` gets cached.
- Seeds are decided by a HEAD preflight (type + size) before any download
  bandwidth is committed, and a URL that proves uncacheable (too big,
  non-media, error) is negatively cached for the session — without this,
  every range request of an over-cap video re-triggered a doomed full-file
  download, which is what stalls long videos.
- Signed/authenticated media URLs (query-signature CDNs) cache per-URL, so
  signature rotation defeats reuse for those.
- MSE video chunks often arrive via XHR/fetch with short or absent freshness
  info — they are stored, but generally revalidated rather than served fresh.
- Single-user by design; do not share the bucket between people, since
  `private` content is treated as cacheable.

tier: experiment
