"""S3/MinIO storage layer: two objects per cached response.

  <prefix>/meta/<sha256(url)>  — JSON metadata (freshness, validators, headers)
  <prefix>/body/<sha256(url)>  — the decoded response body

Nothing is ever deleted — the bucket is a durable archive as well as a cache.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .config import Config


class StoreUnavailable(Exception):
    """Raised when S3 cannot be reached; the addon degrades to passthrough."""


class S3Store:
    def __init__(self, config: Config):
        self.config = config
        self._client: Any = None

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = boto3.client(
                "s3",
                endpoint_url=self.config.endpoint,
                aws_access_key_id=self.config.access_key,
                aws_secret_access_key=self.config.secret_key,
                # MinIO ignores the region; AWS wants one, us-east-1 is the
                # canonical default for non-regional S3 buckets.
                region_name="us-east-1",
            )
        return self._client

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
            self.client.head_bucket(Bucket=self.config.bucket)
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

    # -- operations ---------------------------------------------------------

    def get_meta(self, url: str) -> Optional[dict[str, Any]]:
        try:
            obj = self.client.get_object(
                Bucket=self.config.bucket, Key=self.meta_key(url)
            )
            return json.loads(obj["Body"].read().decode("utf-8"))
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404"):
                return None
            raise StoreUnavailable(str(exc)) from exc
        except BotoCoreError as exc:
            raise StoreUnavailable(str(exc)) from exc

    def get_body(self, url: str) -> bytes:
        try:
            obj = self.client.get_object(
                Bucket=self.config.bucket, Key=self.body_key(url)
            )
            return obj["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable(str(exc)) from exc

    def head_body(self, url: str) -> int:
        """ContentLength of the stored body, for range math."""
        try:
            head = self.client.head_object(
                Bucket=self.config.bucket, Key=self.body_key(url)
            )
            return int(head.get("ContentLength", 0))
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable(str(exc)) from exc

    def get_body_range(self, url: str, start: int, end: int) -> bytes:
        """Fetch just one inclusive byte range of the stored body — serving
        a seek into a 100 MB video must not pull the whole object."""
        try:
            obj = self.client.get_object(
                Bucket=self.config.bucket,
                Key=self.body_key(url),
                Range=f"bytes={start}-{end}",
            )
            return obj["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable(str(exc)) from exc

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
            raise StoreUnavailable(str(exc)) from exc

    def put_stream(self, url: str, meta: dict[str, Any],
                   fileobj: Any, size: int) -> None:
        """Store from a seekable file-like (seed downloads buffer big files
        on disk, not in RAM). upload_fileobj switches to multipart for
        large objects."""
        try:
            fileobj.seek(0)
            self.client.upload_fileobj(
                fileobj, Bucket=self.config.bucket, Key=self.body_key(url)
            )
            meta["size"] = size
            self.client.put_object(
                Bucket=self.config.bucket,
                Key=self.meta_key(url),
                Body=json.dumps(meta).encode("utf-8"),
                ContentType="application/json",
            )
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable(str(exc)) from exc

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
            raise StoreUnavailable(str(exc)) from exc
