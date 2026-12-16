#!/usr/bin/env bash
# Start the s3-media-proxy (mitmproxy + caching addon).
# Config comes from .env next to this script (see .env.example).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
    echo "no .venv found; creating one"
    python3 -m venv .venv
    .venv/bin/pip install -q -r requirements.txt
fi

# pick up S3MP_* values (port at least) from .env for the shell side
if [ -f .env ]; then
    set -a; source .env; set +a
fi
PORT="${S3MP_PROXY_PORT:-8080}"

if [ -f proxy.pid ] && kill -0 "$(cat proxy.pid)" 2>/dev/null; then
    echo "proxy already running (pid $(cat proxy.pid))"
    exit 0
fi

EXTRA=()
[ "${S3MP_SSL_INSECURE:-0}" = "1" ] && EXTRA+=(--set ssl_insecure=true)

nohup .venv/bin/mitmdump \
    -s s3_media_proxy/addon.py \
    -s s3_media_proxy/chains.py \
    --listen-host "${S3MP_LISTEN_HOST:-127.0.0.1}" \
    -p "$PORT" \
    "${EXTRA[@]-}" \
    >> proxy.log 2>&1 &
echo $! > proxy.pid
echo "proxy started: pid $(cat proxy.pid), port $PORT, log: proxy.log"
echo "browser proxy settings: 127.0.0.1:$PORT"
echo "CA cert (install in browser): ~/.mitmproxy/mitmproxy-ca-cert.pem"
