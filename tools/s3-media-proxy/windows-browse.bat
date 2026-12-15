@echo off
rem s3-media-proxy browser: Windows Chrome -> WSL proxy
rem
rem Why: WSL's GPU passthrough does not expose NVIDIA's video decode
rem engines, so Chrome inside WSL must software-decode video on the CPU
rem (stalls with multiple autoplaying videos). Windows Chrome gets full
rem hardware decode AND the S3 media cache by pointing at the WSL proxy.
rem
rem Double-click: starts the proxy in WSL (no-op if already running),
rem trusts the mitmproxy CA (one-time Windows confirmation dialog),
rem launches Chrome with a dedicated profile through the proxy.
rem Closing Chrome does NOT stop the proxy; run ./kill.sh in WSL for that.

rem start / confirm the proxy in WSL (idempotent)
wsl.exe -d Ubuntu-22.04 -e bash -lc "cd /home/daniel/documents/workspace/tools/s3-media-proxy && ./run.sh"

rem give the proxy a moment to bind
timeout /t 3 /nobreak >nul

rem trust the mitmproxy CA in the Windows user cert store
rem (first import shows a security confirmation - click Yes)
certutil.exe -addstore -user Root "\\wsl.localhost\Ubuntu-22.04\home\daniel\.mitmproxy\mitmproxy-ca-cert.pem" >nul 2>&1

rem launch Chrome through the proxy, dedicated profile
start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" ^
  --proxy-server="http://127.0.0.1:8090" ^
  --user-data-dir="%USERPROFILE%\s3-media-proxy-chrome" ^
  --no-first-run --no-default-browser-check
