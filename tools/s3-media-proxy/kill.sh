#!/usr/bin/env bash
# Stop the s3-media-proxy started by run.sh.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f proxy.pid ]; then
    echo "no proxy.pid — nothing to stop"
    exit 0
fi
PID="$(cat proxy.pid)"
if kill -0 "$PID" 2>/dev/null; then
    kill "$PID"
    sleep 0.5
    kill -0 "$PID" 2>/dev/null && kill -9 "$PID" || true
    echo "proxy stopped (pid $PID)"
else
    echo "stale proxy.pid (pid $PID not running)"
fi
rm -f proxy.pid
