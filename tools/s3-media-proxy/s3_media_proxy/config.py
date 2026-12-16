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


# this machine and the home network: already as close as the bucket is
NO_CACHE_HOSTS = "localhost,127.0.0.0/8,::1,192.168.0.0/16"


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
    # hosts whose files are never cached: names, addresses or networks
    no_cache_hosts: list[str] = field(
        default_factory=lambda: NO_CACHE_HOSTS.split(",")
    )
    # days until S3 deletes a stored file; 0 keeps files forever
    expire_days: int = 7
    # larger files are passed through, never stored
    max_cache_bytes: int = 100 * 1024 * 1024
    # create the bucket if it does not exist (convenient for dev MinIO)
    create_bucket: bool = True
    # when the browser stops partway through a file, download the part it
    # skipped so the whole file can be stored
    seed_ranges: bool = True
    # max concurrent downloads of skipped parts
    seed_concurrency: int = 3
    # fruitless attempts per file before giving up (each retry continues from
    # the last byte received)
    seed_attempts: int = 5
    # seconds the browser must have left a file alone before its missing part
    # is downloaded; a player often reconnects a moment later
    seed_idle: float = 3.0
    # longest reply to a browser's media player, which asks for "the rest of
    # the file" on every seek and follows up on a shorter reply by itself
    range_chunk_bytes: int = 2 * 1024 * 1024
    # disk space for files being assembled; beyond it media still passes
    # through, unsaved
    spool_max_bytes: int = 4 * 1024 * 1024 * 1024
    # seconds to wait for S3 while a request is held up by it
    s3_timeout: float = 2.0
    # proxy listen port (used by run.sh / mitmdump)
    proxy_port: int = 8080

    @classmethod
    def from_env(cls) -> "Config":
        _load_env_file()
        def _int(name: str, default: int) -> int:
            raw = os.environ.get(name, "").strip()
            return int(raw) if raw else default

        def _float(name: str, default: float) -> float:
            raw = os.environ.get(name, "").strip()
            return float(raw) if raw else default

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
            # set but empty means no exceptions
            no_cache_hosts=[
                h.strip()
                for h in os.environ.get(
                    "S3MP_NO_CACHE_HOSTS", NO_CACHE_HOSTS
                ).split(",")
                if h.strip()
            ],
            expire_days=_int("S3MP_EXPIRE_DAYS", cls.expire_days),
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
            seed_idle=_float("S3MP_SEED_IDLE", cls.seed_idle),
            range_chunk_bytes=_int(
                "S3MP_RANGE_CHUNK_BYTES", cls.range_chunk_bytes),
            spool_max_bytes=_int("S3MP_SPOOL_MAX_BYTES", cls.spool_max_bytes),
            s3_timeout=_float("S3MP_S3_TIMEOUT", cls.s3_timeout),
            proxy_port=_int("S3MP_PROXY_PORT", cls.proxy_port),
        )
