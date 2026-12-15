#!/usr/bin/env bash
# Start the s3-media-proxy and launch Chrome routed through it, with the
# mitmproxy CA trusted in Chrome's NSS store. Close Chrome to stop the proxy.
#
# Usage: ./browse.sh [start-url]
set -euo pipefail
cd "$(dirname "$0")"

# --- config ---------------------------------------------------------------
[ -f .env ] || { echo "ERROR: no .env — 'cp env.example .env' and fill it in first" >&2; exit 1; }
set -a; source .env; set +a
PORT="${S3MP_PROXY_PORT:-8080}"
CA="$HOME/.mitmproxy/mitmproxy-ca-cert.pem"
PROFILE="${S3MP_CHROME_PROFILE:-$HOME/.cache/s3-media-proxy-chrome-profile}"

# --- NSS certutil (needed to trust the CA) --------------------------------
if ! command -v certutil >/dev/null; then
    echo "libnss3-tools not installed — installing (sudo, one time)..."
    sudo apt-get install -y libnss3-tools
fi

# --- ensure the mitmproxy CA exists (generated on first proxy run) --------
if [ ! -d .venv ]; then
    python3 -m venv .venv
    .venv/bin/pip install -q -r requirements.txt
fi
if [ ! -f "$CA" ]; then
    echo "generating mitmproxy CA (first run)..."
    TPORT=$(( (RANDOM % 20000) + 30000 ))
    timeout 3 .venv/bin/mitmdump -p "$TPORT" >/dev/null 2>&1 || true
    [ -f "$CA" ] || { echo "ERROR: mitmproxy CA failed to generate" >&2; exit 1; }
fi

# --- trust the CA in Chrome's NSS store (idempotent) ----------------------
mkdir -p "$HOME/.pki/nssdb"
certutil -D -d "sql:$HOME/.pki/nssdb" -n mitmproxy-ca >/dev/null 2>&1 || true
certutil -A -d "sql:$HOME/.pki/nssdb" -n mitmproxy-ca -t "C,," -i "$CA" >/dev/null
echo "mitmproxy CA trusted in ~/.pki/nssdb (revoke: certutil -D -d sql:~/.pki/nssdb -n mitmproxy-ca)"

# --- start the proxy (same .env) ------------------------------------------
./run.sh
echo -n "waiting for proxy on :$PORT "
for _ in $(seq 1 100); do
    (exec 3<>/dev/tcp/127.0.0.1/$PORT) 2>/dev/null && { exec 3<&-; break; }
    sleep 0.2
done
(exec 3<>/dev/tcp/127.0.0.1/$PORT) 2>/dev/null || { echo "ERROR: proxy never came up — see proxy.log" >&2; exit 1; }
echo "ok"

# --- launch chrome through the proxy, dedicated profile -------------------
# GPU decode flags are OPT-IN (S3MP_CHROME_GPU=1): enabling them without
# nvidia-vaapi-driver installed wedges Chrome's video path in WSLg (videos
# never load, video-heavy pages hang on refresh). Only turn on after
# `sudo apt install nvidia-vaapi-driver vainfo` and `vainfo` shows a
# working decode profile.
GPU_FLAGS=()
if [ "${S3MP_CHROME_GPU:-0}" = "1" ]; then
    GPU_FLAGS=(--ignore-gpu-blocklist
               --enable-features=VaapiVideoDecodeLinuxGL)
fi
echo "launching Chrome — routed via 127.0.0.1:$PORT, dedicated profile"
CMD=(google-chrome
     --user-data-dir="$PROFILE"
     --proxy-server="http://127.0.0.1:$PORT"
     --no-first-run --no-default-browser-check)
CMD+=("${GPU_FLAGS[@]}")
CMD+=("${1:-about:blank}")
"${CMD[@]}" &
CHROME_PID=$!

# --- stop the proxy when chrome exits -------------------------------------
wait "$CHROME_PID" || true
./kill.sh
