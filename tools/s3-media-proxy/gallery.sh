#!/usr/bin/env bash
# Open the media gallery: http://127.0.0.1:8091 (S3MP_GALLERY_PORT to change).
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] || { echo "no .venv — run ./run.sh once first"; exit 1; }
exec .venv/bin/python -m s3_media_proxy.gallery
