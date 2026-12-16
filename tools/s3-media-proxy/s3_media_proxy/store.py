"""S3/MinIO storage layer: two objects per cached response.

  <prefix>/meta/<sha256(url)>  — JSON metadata (freshness, validators, headers)
  <prefix>/body/<sha256(url)>  — the decoded response body

S3 itself deletes both after Config.expire_days, through a lifecycle rule on
the prefix. Updating the metadata (a revalidation) restarts its days but not the
body's, so metadata can outlive its body; that counts as a missing entry.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from typing import Any, Optional

import boto3
from boto3.exceptions import Boto3Error
from boto3.s3.transfer import TransferConfig
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from .config import Config


# parts of a big upload (8 MB each) are held in memory while being sent or
# waiting to be; the defaults allow ten of each per file, far more than a
# background upload to a nearby server needs
UPLOAD = TransferConfig(max_concurrency=2)
UPLOAD.max_in_memory_upload_chunks = 2


class StoreUnavailable(Exception):
    """Raised when S3 cannot be reached; the addon degrades to passthrough."""


class EntryUnusable(Exception):
    """S3 is fine, but this one object is missing or was refused."""


def _failure(exc: Exception, writing: bool = False) -> Exception:
    """Tell the two apart. Mistaking one bad object for an outage would switch
    the cache off for everything each time that object is asked for."""
    if isinstance(exc, ClientError):  # S3 answered
        code = exc.response.get("Error", {}).get("Code", "")
        status = exc.response.get("ResponseMetadata", {}).get(
            "HTTPStatusCode", 0)
        # credentials, rate limits and server errors concern every read; a
        # refused write leaves reading as it was
        ours = 400 <= status < 500 and status not in (401, 403, 429)
        if code != "NoSuchBucket" and (writing or ours):
            return EntryUnusable(str(exc))
    return StoreUnavailable(str(exc))


class S3Store:
    def __init__(self, config: Config):
        self.config = config
        self._client: Any = None
        self._fast: Any = None
        self._lock = threading.Lock()  # clients are created on first use

    def _connect(self, **options: Any) -> Any:
        return boto3.session.Session().client(
            "s3",
            endpoint_url=self.config.endpoint,
            aws_access_key_id=self.config.access_key,
            aws_secret_access_key=self.config.secret_key,
            # MinIO ignores the region; AWS wants one, us-east-1 is the
            # canonical default for non-regional S3 buckets.
            region_name="us-east-1",
            # never through a proxy from the environment: it may be this one
            config=BotoConfig(proxies={}, max_pool_connections=32, **options),
        )

    @property
    def client(self) -> Any:
        """For background work (uploads, metadata updates) and the gallery."""
        with self._lock:
            if self._client is None:
                self._client = self._connect(
                    connect_timeout=5, read_timeout=30,
                    retries={"total_max_attempts": 3})
            return self._client

    @property
    def fast(self) -> Any:
        """For reads a browser request is waiting on: one attempt, and an
        answer within the configured timeout either way."""
        with self._lock:
            if self._fast is None:
                self._fast = self._connect(
                    connect_timeout=self.config.s3_timeout,
                    read_timeout=self.config.s3_timeout,
                    retries={"total_max_attempts": 1})
            return self._fast

    # -- keys ---------------------------------------------------------------

    def _hash(self, url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def meta_key(self, url: str) -> str:
        return f"{self.config.prefix}/meta/{self._hash(url)}"

    def body_key(self, url: str) -> str:
        return f"{self.config.prefix}/body/{self._hash(url)}"

    # -- lifecycle ----------------------------------------------------------

    def ensure_bucket(self) -> None:
        try:
            self.fast.head_bucket(Bucket=self.config.bucket)
        except ClientError:
            if self.config.create_bucket:
                try:
                    self.client.create_bucket(Bucket=self.config.bucket)
                except (ClientError, BotoCoreError) as exc:
                    raise StoreUnavailable(f"cannot create bucket: {exc}") from exc
            else:
                raise StoreUnavailable(
                    f"bucket {self.config.bucket!r} does not exist"
                )
        except BotoCoreError as exc:
            raise StoreUnavailable(f"S3 unreachable: {exc}") from exc
        try:
            self.ensure_expiry()
        except (ClientError, BotoCoreError) as exc:
            # worth knowing, but no reason to go without the cache
            logging.warning(f"s3-media-proxy: files will not expire: {exc}")

    def ensure_expiry(self) -> None:
        """Have S3 delete entries after expire_days, which then also happens
        while the proxy is not running. Other rules on the bucket stay."""
        bucket, days = self.config.bucket, self.config.expire_days
        name = f"s3-media-proxy {self.config.prefix}"
        try:
            rules = self.fast.get_bucket_lifecycle_configuration(
                Bucket=bucket)["Rules"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NoSuchLifecycleConfiguration":
                raise
            rules = []
        ours = [r for r in rules if r.get("ID") == name]
        if [r.get("Expiration", {}).get("Days") for r in ours] == \
                ([days] if days > 0 else []):
            return
        rules = [r for r in rules if r not in ours]
        if days > 0:
            rules.append({
                "ID": name, "Status": "Enabled",
                "Filter": {"Prefix": f"{self.config.prefix}/"},
                "Expiration": {"Days": days},
            })
        if rules:
            self.fast.put_bucket_lifecycle_configuration(
                Bucket=bucket, LifecycleConfiguration={"Rules": rules})
        else:
            self.fast.delete_bucket_lifecycle(Bucket=bucket)

    # -- operations ---------------------------------------------------------

    def get_meta(self, url: str) -> Optional[dict[str, Any]]:
        try:
            obj = self.fast.get_object(
                Bucket=self.config.bucket, Key=self.meta_key(url)
            )
            return json.loads(obj["Body"].read().decode("utf-8"))
        except ValueError:
            return None  # unreadable entry: treat as absent, gets rewritten
        except (ClientError, BotoCoreError) as exc:
            failure = _failure(exc)
            if isinstance(failure, EntryUnusable):
                return None
            raise failure from exc

    def get_body(self, url: str) -> bytes:
        try:
            obj = self.fast.get_object(
                Bucket=self.config.bucket, Key=self.body_key(url)
            )
            return obj["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            raise _failure(exc) from exc

    def head_body(self, url: str) -> int:
        """ContentLength of the stored body, for range math."""
        try:
            head = self.fast.head_object(
                Bucket=self.config.bucket, Key=self.body_key(url)
            )
            return int(head.get("ContentLength", 0))
        except (ClientError, BotoCoreError) as exc:
            raise _failure(exc) from exc

    def get_body_range(self, url: str, start: int, end: int) -> bytes:
        """Fetch just one inclusive byte range of the stored body — serving
        a seek into a 100 MB video must not pull the whole object."""
        try:
            obj = self.fast.get_object(
                Bucket=self.config.bucket,
                Key=self.body_key(url),
                Range=f"bytes={start}-{end}",
            )
            return obj["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            raise _failure(exc) from exc

    # -- by-hash variants (gallery serves objects it discovered via listing,
    #    without a URL to hash) ----------------------------------------------

    def get_body_by_hash(self, h: str) -> bytes:
        try:
            obj = self.client.get_object(
                Bucket=self.config.bucket,
                Key=f"{self.config.prefix}/body/{h}",
            )
            return obj["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable(str(exc)) from exc

    def get_body_range_by_hash(self, h: str, start: int, end: int) -> bytes:
        try:
            obj = self.client.get_object(
                Bucket=self.config.bucket,
                Key=f"{self.config.prefix}/body/{h}",
                Range=f"bytes={start}-{end}",
            )
            return obj["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable(str(exc)) from exc

    def head_body_by_hash(self, h: str) -> int:
        try:
            head = self.client.head_object(
                Bucket=self.config.bucket,
                Key=f"{self.config.prefix}/body/{h}",
            )
            return int(head.get("ContentLength", 0))
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable(str(exc)) from exc

    def put(self, url: str, meta: dict[str, Any], body: bytes) -> None:
        """Store body and metadata. Metadata last: a meta object only exists
        once its body is durable."""
        try:
            self.client.put_object(
                Bucket=self.config.bucket, Key=self.body_key(url), Body=body
            )
            self.client.put_object(
                Bucket=self.config.bucket,
                Key=self.meta_key(url),
                Body=json.dumps(meta).encode("utf-8"),
                ContentType="application/json",
            )
        except (ClientError, BotoCoreError) as exc:
            raise _failure(exc, writing=True) from exc

    def put_stream(self, url: str, meta: dict[str, Any],
                   fileobj: Any, size: int) -> None:
        """Store from a seekable file-like (big files are assembled on disk,
        not in RAM). upload_fileobj switches to multipart for large objects."""
        try:
            fileobj.seek(0)
            self.client.upload_fileobj(
                fileobj, Bucket=self.config.bucket, Key=self.body_key(url),
                Config=UPLOAD,
            )
            meta["size"] = size
            self.client.put_object(
                Bucket=self.config.bucket,
                Key=self.meta_key(url),
                Body=json.dumps(meta).encode("utf-8"),
                ContentType="application/json",
            )
        except (ClientError, BotoCoreError, Boto3Error) as exc:
            raise _failure(exc, writing=True) from exc

    def touch_meta(self, url: str, meta: dict[str, Any]) -> None:
        """Update metadata only (post-304 revalidation refresh)."""
        try:
            self.client.put_object(
                Bucket=self.config.bucket,
                Key=self.meta_key(url),
                Body=json.dumps(meta).encode("utf-8"),
                ContentType="application/json",
            )
        except (ClientError, BotoCoreError) as exc:
            raise _failure(exc, writing=True) from exc
