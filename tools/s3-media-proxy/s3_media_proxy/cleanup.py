"""One-off tidy-up of entries written by earlier versions.

  python -m s3_media_proxy.cleanup            show what would change
  python -m s3_media_proxy.cleanup --apply    do it

Three things, all safe to repeat:
  headers  drop stored headers that are no longer stored (see replayable_headers)
  move     entries filed under a key the proxy no longer looks up, to the
           current one, so they can be served again
  delete   further copies of a file that end up under the same key; the newest
           is kept, and only copies with identical content are deleted
  differs  same key but other content: listed, and left alone

The proxy may keep running: whatever it has stored or updated since the plan
was made is skipped, and left for the next run.
"""

from __future__ import annotations

import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .config import Config
from .policy import cache_key, replayable_headers, variant_keys
from .store import S3Store


def content_hash(store: S3Store, h: str) -> str:
    digest = hashlib.sha256()
    body = store.client.get_object(
        Bucket=store.config.bucket, Key=f"{store.config.prefix}/body/{h}"
    )["Body"]
    for chunk in iter(lambda: body.read(1 << 20), b""):
        digest.update(chunk)
    return digest.hexdigest()


def load(store: S3Store, h: str) -> dict[str, Any] | None:
    """One entry's metadata with its hash; None when it is gone."""
    try:
        raw = store.client.get_object(
            Bucket=store.config.bucket, Key=f"{store.config.prefix}/meta/{h}")
    except store.client.exceptions.NoSuchKey:
        return None
    return {**json.loads(raw["Body"].read()), "hash": h}


def plan(store: S3Store) -> dict[str, list[Any]]:
    """What to change. Reads only."""
    bucket, prefix = store.config.bucket, store.config.prefix
    hashes = [
        o["Key"].rsplit("/", 1)[-1]
        for page in store.client.get_paginator("list_objects_v2").paginate(
            Bucket=bucket, Prefix=f"{prefix}/meta/")
        for o in page.get("Contents", [])
    ]

    with ThreadPoolExecutor(16) as pool:
        entries = [e for e in pool.map(lambda h: load(store, h), hashes) if e]

    groups: dict[str, list[dict]] = {}
    for e in entries:
        key = cache_key(e["url"])
        key = next((k for k in variant_keys(key)
                    if e["hash"] == store._hash(k)), key)
        e["key"] = key
        groups.setdefault(key, []).append(e)

    todo: dict[str, list[Any]] = {"headers": [], "move": [], "delete": [],
                                  "differs": []}
    for key, group in groups.items():
        group.sort(key=lambda e: e.get("stored_at", 0), reverse=True)
        keep, rest = group[0], group[1:]
        if rest:
            kept_hash = content_hash(store, keep["hash"])
            for e in rest:
                same = content_hash(store, e["hash"]) == kept_hash
                todo["delete" if same else "differs"].append(e)
        occupied = any(e["hash"] == store._hash(key) for e in todo["differs"])
        if keep["hash"] != store._hash(key) and not occupied:
            todo["move"].append(keep)
        if replayable_headers(keep["headers"]) != keep["headers"]:
            todo["headers"].append(keep)
        todo["headers"].extend(
            e for e in rest if e in todo["differs"]
            and replayable_headers(e["headers"]) != e["headers"])
    return todo


def apply(store: S3Store, todo: dict[str, list[Any]]) -> int:
    """Returns how many entries were skipped."""
    bucket, prefix = store.config.bucket, store.config.prefix

    def delete(h: str) -> None:
        # metadata first: an entry without its body must never be found
        for kind in ("meta", "body"):
            store.client.delete_object(
                Bucket=bucket, Key=f"{prefix}/{kind}/{h}")

    def clean(e: dict[str, Any]) -> dict[str, Any]:
        return {**{k: v for k, v in e.items() if k not in ("hash", "key")},
                "headers": replayable_headers(e["headers"])}

    def changed(e: dict[str, Any]) -> bool:
        return load(store, e["hash"]) != {
            k: v for k, v in e.items() if k != "key"}

    skipped = 0
    moved = {e["hash"] for e in todo["move"]}
    replaced = {}  # copies sitting where the kept one moves to
    for e in todo["delete"]:
        if e["hash"] == store._hash(e["key"]):
            replaced[e["hash"]] = e
        else:
            delete(e["hash"])
    for e in todo["move"]:
        target = store._hash(e["key"])
        if changed(replaced[target]) if target in replaced \
                else load(store, target):
            skipped += 1
            continue
        store.client.copy(
            {"Bucket": bucket, "Key": f"{prefix}/body/{e['hash']}"},
            bucket, store.body_key(e["key"]))
        store.touch_meta(e["key"], clean(e))
        delete(e["hash"])
    for e in todo["headers"]:
        if e["hash"] in moved:
            continue
        if changed(e):
            skipped += 1
        else:
            store.client.put_object(
                Bucket=bucket, Key=f"{prefix}/meta/{e['hash']}",
                Body=json.dumps(clean(e)).encode(),
                ContentType="application/json")
    return skipped


def main() -> None:
    store = S3Store(Config.from_env())
    todo = plan(store)
    print(f"bucket {store.config.bucket!r} at {store.config.endpoint}")
    print(f"headers to drop: {len(todo['headers'])} entries")
    for what in ("move", "delete", "differs"):
        size = sum(e.get("size") or 0 for e in todo[what])
        print(f"{what}: {len(todo[what])} entries, {size / 1e6:.1f} MB")
        for e in todo[what]:
            print(f"  {e['hash'][:12]}  {(e.get('size') or 0) / 1e6:8.1f} MB"
                  f"  {cache_key(e['url'])[:100]}")
    if "--apply" in sys.argv[1:]:
        skipped = apply(store, todo)
        print(f"done; {skipped} skipped because they changed meanwhile")
    else:
        print("nothing changed; run again with --apply to do this")


if __name__ == "__main__":
    main()
