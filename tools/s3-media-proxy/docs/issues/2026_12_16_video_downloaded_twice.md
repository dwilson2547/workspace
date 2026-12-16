# Videos were downloaded twice, and responses were held back

**Status:** fixed 2026-12-16. Everything below was measured or reproduced unless marked otherwise.

## Symptoms

- Watching an uncached video cost up to twice its size in origin traffic.
- Memory grew with every seek into a cached video (499 MB to 1,342 MB after three abandoned seeks).
- Event streams arrived all at once at the end; with S3 accepting connections but not answering, pages never loaded.

## Causes

1. **Two downloads by design.** A range request streamed to the player untouched, while a separate "seed" fetched the
   whole file again for the bucket.
2. **mitmproxy buffers a response unless told otherwise.** Without `flow.response.stream`, the browser gets nothing
   until the body is complete.
3. **Players ask for "the rest of the file" on every seek** (`bytes=N-`) and drop most of it. Answering literally read
   the rest of the file from S3 into memory each time.
4. **No time limit on S3 calls that a page waits for.** A refused connection failed fast; a silent one did not.

## Fix

- `flow.response.stream` is a callable that passes each chunk on and keeps a copy (`capture.py`). Only the gaps the
  player left are fetched afterwards, with the browser's own request headers.
- Replies to media players are capped at 2 MB. Chrome accepts a `206` shorter than it asked for and requests the rest;
  an 86 MB video at 4x speed played without a stall at caps from 256 KB up. `curl` does not follow up, so only requests
  with `Sec-Fetch-Dest: video|audio` are capped.
- Lookups have a deadline, and after a failure S3 is left alone until a background probe succeeds.

Measured with Chrome and an 86 MB video, play, seek 0 → 40 → 10 s, leave:

| | before | after |
|---|---|---|
| origin traffic, first visit | 1.42x the file | 1.10–1.14x |
| origin traffic, seven videos autoplaying (six played) | 1.38x the files | 0.91x |
| origin traffic, second visit | 0 | 0 |
| proxy peak memory | 686 MB | 342–373 MB |

## Worth knowing when changing this

- **One bad object is not an outage.** Metadata without its body first counted as "S3 is down" and switched the cache
  off for everything. `store.py` now raises `EntryUnusable` for one object and `StoreUnavailable` for S3 as a whole.
- **Read the stored body before revalidating.** Once the origin has answered `304` there is no other way to get the
  file, and the browser's own `If-None-Match` has been replaced by ours.
- **Work that requests wait on needs its own thread pool.** Time spent queueing counts against the deadline, so big
  transfers in the same pool look like S3 not answering.
- **An expired link is often answered `200` with an HTML page**, sometimes without a length. The gap download checks
  type, length and validators before writing anything into a half-finished file.
- **boto3 holds upload parts in memory**: ten being sent and ten waiting, 8 MB each, per file, by default. See `UPLOAD`.
- The file handle of a finished file is shared with responses still streaming; `Partial.seal()` stops late writes from
  moving the position under the upload.
