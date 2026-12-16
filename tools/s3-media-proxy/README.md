# s3-media-proxy

A local proxy that keeps page media in S3 for a week, so that neither the browser nor scripts download it twice.
As you browse, images/video/audio/fonts are saved to a MinIO/S3 bucket as they stream past; repeat
requests are served straight from the bucket while the cached copy is fresh, with 304
revalidation when it goes stale. The browser keeps its own local cache — this sits in front of
it as a shared tier that survives clearing the browser.

```text
browser ──► mitmproxy (this addon) ──► internet
              │  miss: stream to the browser, keep a copy, upload it
              │  hit:  serve from S3 (no origin request)
              │  stale: conditional request → 304 → serve S3 copy
              ▼
           MinIO / S3 bucket (files expire after 7 days)
```

## How it behaves

Every media response carries an `X-S3-Media-Cache` debug header:

| Value | Meaning |
|---|---|
| `miss` | streaming from origin, a copy is being saved |
| `hit` | served from the bucket, origin not contacted |
| `revalidated` | copy was stale; origin returned 304; stored copy served |
| `hit-range` | a `Range` request served as a `206` slice of the cached body, or of a file still being saved |
| `bypass` | streamed through, not saved (non-GET, non-media, `no-store`, too big, excluded host, S3 unavailable) |

Policy details (see `s3_media_proxy/policy.py`):
- Only `GET`, `200`, and content types matching `S3MP_CONTENT_TYPES` (default `image/,video/,audio/,font/`) are cached.
- Nothing from this machine or the home network is cached, by address (`localhost`, `192.168.*`) or by a name that leads
  there. `S3MP_NO_CACHE_HOSTS` replaces that list: host names (subdomains included), addresses, and networks such as
  `10.0.0.0/8`.
- `Cache-Control: no-store` is honored (never stored). `no-cache` is stored but always revalidated. `private` is ignored — this proxy serves exactly one local user.
- Freshness comes from `max-age`/`s-maxage`, falling back to `Expires - Date`; responses without any freshness info are cached but revalidated on every use.
- Stale copies revalidate with `If-None-Match`/`If-Modified-Since`; a 304 refreshes the entry, a changed 200 replaces it.
- Files are deleted 7 days after they were downloaded (`S3MP_EXPIRE_DAYS`; `0` keeps them forever). The proxy sets
  this as a lifecycle rule on its prefix when it starts, and S3 does the deleting, so it also happens while the proxy
  is off. Being used again does not extend it. S3 rounds up to the next midnight UTC.
- Every origin response streams to the browser as it arrives; nothing waits for the whole body or for the upload.
- If S3 stops answering, the request that notices waits at most a few seconds (`S3MP_S3_TIMEOUT`), then the proxy
  passes everything through and checks every 5 s until S3 is back. The same applies when S3 is down at startup.
- Headers that belong to one response rather than to the file (`Set-Cookie`, `Age`, …) are neither stored nor replayed.
- A stored copy only answers requests the origin would have answered the same way: a copy with another site's
  `Access-Control-Allow-Origin` is fetched anew, and AVIF/WebP/JXL stored from a `Vary: Accept` response only go to
  clients that name the format in `Accept` (others get an entry of their own, one per set of formats they name).
- Metadata without its body (deleted by hand, or by a lifecycle rule) counts as a miss, and the file is stored again.

### Sites that only fail behind the proxy

Many servers leave a certificate out of their chain. Browsers fetch the missing one themselves; mitmproxy alone answers
`502` with `Certificate verify failed: unable to get local issuer certificate`, which shows as a video that never
loads. `chains.py` fetches it as a browser would, once, into `~/.cache/s3-media-proxy/intermediates`. Verification
stays as strict as before: the result still has to lead to a trusted root.

### Cache keys

A URL is its own key, minus the query parameters that only sign it, since those change on every page load
(`SIGNING_PARAMS` in `policy.py`). `X-Amz-*` and `X-Goog-*` are dropped from any URL. Generic names such as `token` or
`expires` are dropped only when the path names a media file (`/x.mp4?token=…`), because elsewhere they may be what
identifies the file (`/download?token=…`). Unknown parameters always stay. That errs towards storing a file twice
rather than ever serving the wrong one.

### Video: one download per file

Players fetch a video in ranges: the start, perhaps the index at the end, then onwards from each seek.

1. Each range streams to the player while its bytes are written to the file being assembled (`capture.py`).
2. When the player has left a file alone for `S3MP_SEED_IDLE` seconds, the part it never fetched is downloaded with
   the browser's own request headers (cookies, `Referer`), continuing after interruptions. If the player comes back
   meanwhile, that download stops and the player's takes over.
3. The complete file is uploaded. Until then, a player returning to a part already held is answered from it.

Replies to a browser's media player are at most `S3MP_RANGE_CHUNK_BYTES` long; the player asks for the next piece by
itself. Other clients always get the full range they asked for, because `curl` or a scraper would take a short reply
for the whole file.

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

`./gallery.sh` opens a local gallery at `http://127.0.0.1:8091` — cached media
rendered inline (images, click-to-load video and audio), newest first, with
source URL, type, size and age; filter by URL substring in the search box. The
newest 5000 entries are indexed. Runs off the bucket directly, no proxy needed.

`.venv/bin/python -m s3_media_proxy.cleanup` lists what earlier versions left
in the bucket that the current one would file differently: outdated stored
headers, entries under old keys, and identical copies. Nothing changes until
it is run again with `--apply`.

### From scripts

Through the proxy, like the browser (a miss is downloaded and stored):

```bash
curl -x http://127.0.0.1:8080 --cacert ~/.mitmproxy/mitmproxy-ca-cert.pem -o out.mp4 "$URL"
```

Or straight from the bucket, without contacting the origin. This also works when the proxy is off, when the copy is
stale, and when a signed link has expired (through the proxy, a stale copy needs the origin to confirm it):

```python
# run in this folder with .venv/bin/python
from s3_media_proxy.config import Config
from s3_media_proxy.policy import cache_key
from s3_media_proxy.store import S3Store

store = S3Store(Config.from_env())
key = cache_key(url)  # drops signing parameters, so any signed link to the file will do
if meta := store.get_meta(key):  # url, content_type, size, stored_at, headers, ...
    body = store.get_body(key)
```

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
| `S3MP_LISTEN_HOST` | `127.0.0.1` | proxy listen address |
| `S3MP_EXPIRE_DAYS` | `7` | days until S3 deletes a stored file; `0` keeps files forever |
| `S3MP_CONTENT_TYPES` | `image/,video/,audio/,font/` | cacheable content-type prefixes |
| `S3MP_NO_CACHE_HOSTS` | `localhost,127.0.0.0/8,::1,192.168.0.0/16` | hosts whose files are never cached; empty for none |
| `S3MP_MAX_CACHE_BYTES` | `104857600` | responses larger than this are not stored |
| `S3MP_SEED_RANGES` | `1` | download the part of a file the player skipped, so it can be stored |
| `S3MP_SEED_CONCURRENCY` | `3` | how many files at once; `0` is the same as `S3MP_SEED_RANGES=0` |
| `S3MP_SEED_IDLE` | `3` | seconds to leave a file alone before doing so |
| `S3MP_SEED_ATTEMPTS` | `5` | fruitless attempts in a row before giving up on a file for 10 minutes |
| `S3MP_RANGE_CHUNK_BYTES` | `2097152` | longest reply to a browser media player |
| `S3MP_SPOOL_MAX_BYTES` | `4294967296` | disk space (in `$TMPDIR`) for files being assembled; beyond it media streams through unsaved |
| `S3MP_S3_TIMEOUT` | `2` | seconds to wait for S3 while a request is held up by it |
| `S3MP_PREFIX` | `s3mp` | object key prefix (`<prefix>/meta|body/<sha256(url)>`) |

## Tests

```bash
.venv/bin/python -m pytest tests/ -v
```

- `tests/test_policy.py` — unit tests for cacheability/freshness rules.
- `tests/test_capture.py` — assembling files from pieces, interruptions, changed files.
- `tests/test_addon.py` — the addon's decisions when the store fails or is busy.
- `tests/test_chains.py` — incomplete, untrusted and mismatched certificate chains, with a CA of its own.
- `tests/test_e2e.py` — spins up a real MinIO container, a local origin with
  conditional-GET support, and the proxy; drives it with curl over both HTTP
  and HTTPS (full MITM path) and asserts bucket contents.

The dev MinIO used by tests is `cgr.dev/chainguard/minio` — `minio/minio` was
removed from Docker Hub and `quay.io/minio/minio` returns 401 for all tags.
A `docker-compose.yml` is included if you want a standing local MinIO on
`127.0.0.1:9000` instead of your real node.

Why it works the way it does: `docs/issues/2026_12_16_video_downloaded_twice.md`.

## Limitations / deferred

- With seeding on, a video you only glance at is still downloaded completely
  afterwards. `S3MP_SEED_RANGES=0` keeps only what was played in full.
- A seek back before a part already fetched streams over that part again, so a
  first visit with much seeking can cost somewhat more than the file's size
  (1.13x in a test with Chrome, seeking 0 → 40 → 10 s in a 60 s video).
- Files being assembled are lost when the proxy stops; the next visit starts
  them over.
- A whole-file request for a big cached file (curl, scrapers; not players)
  is read into memory before it is answered.
- MSE video chunks often arrive via XHR/fetch with short or absent freshness
  info — they are stored, but generally revalidated rather than served fresh.
- Single-user by design; do not share the bucket between people, since
  `private` content is treated as cacheable.

tier: experiment
