"""Configuration, loaded from environment / .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dotenv is a hard dep in requirements
    load_dotenv = None


def _load_env_file() -> None:
    if load_dotenv is None:
        return
    # explicit override wins, else .env next to the project root
    env_file = os.environ.get("S3MP_ENV_FILE")
    if env_file:
        load_dotenv(env_file)
        return
    default = Path(__file__).resolve().parent.parent / ".env"
    if default.exists():
        load_dotenv(default)


@dataclass
class Config:
    endpoint: str = "http://127.0.0.1:9000"
    access_key: str = ""
    secret_key: str = ""
    bucket: str = "media-cache"
    prefix: str = "s3mp"

    # content-type prefixes eligible for caching
    content_types: list[str] = field(
        default_factory=lambda: ["image/", "video/", "audio/", "font/"]
    )
    # responses larger than this are streamed through, never stored
    max_cache_bytes: int = 100 * 1024 * 1024
    # create the bucket if it does not exist (convenient for dev MinIO)
    create_bucket: bool = True
    # fetch the full body of an uncached media URL when a Range request
    # arrives (video players), so later ranges are served from S3
    seed_ranges: bool = True
    # max concurrent background seed fetches (each is a full-file download)
    seed_concurrency: int = 3
    # attempts per seed before giving up (retries resume from the byte
    # offset where the previous attempt was interrupted)
    seed_attempts: int = 5
    # proxy listen port (used by run.sh / mitmdump)
    proxy_port: int = 8080

    @classmethod
    def from_env(cls) -> "Config":
        _load_env_file()
        def _int(name: str, default: int) -> int:
            raw = os.environ.get(name, "").strip()
            return int(raw) if raw else default

        return cls(
            endpoint=os.environ.get("S3MP_ENDPOINT", cls.endpoint),
            access_key=os.environ.get("S3MP_ACCESS_KEY", ""),
            secret_key=os.environ.get("S3MP_SECRET_KEY", ""),
            bucket=os.environ.get("S3MP_BUCKET", cls.bucket),
            prefix=os.environ.get("S3MP_PREFIX", cls.prefix),
            content_types=[
                t.strip().lower()
                for t in os.environ.get(
                    "S3MP_CONTENT_TYPES", "image/,video/,audio/,font/"
                ).split(",")
                if t.strip()
            ],
            max_cache_bytes=_int("S3MP_MAX_CACHE_BYTES", cls.max_cache_bytes),
            create_bucket=os.environ.get(
                "S3MP_CREATE_BUCKET", "1" if cls.create_bucket else "0"
            )
            in ("1", "true", "yes"),
            seed_ranges=os.environ.get(
                "S3MP_SEED_RANGES", "1" if cls.seed_ranges else "0"
            )
            in ("1", "true", "yes"),
            seed_concurrency=_int(
                "S3MP_SEED_CONCURRENCY", cls.seed_concurrency),
            seed_attempts=_int("S3MP_SEED_ATTEMPTS", cls.seed_attempts),
            proxy_port=_int("S3MP_PROXY_PORT", cls.proxy_port),
        )
