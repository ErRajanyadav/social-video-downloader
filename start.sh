#!/bin/sh
# PO-token provider on localhost only (unauthenticated, never expose it).
# Memory: Render free is ~512 MB and the instance was dying during
# YouTube extraction. When WARP is on, its egress IP is the fix, so the
# bgutil Node sidecar stays OFF (saves a whole Node process). It only
# runs when WARP is disabled, or BGUTIL_ENABLED=1 forces it.
if [ -f /opt/bgutil-server/build/main.js ] \
   && { [ "${BGUTIL_ENABLED:-}" = "1" ] || [ "${WARP_ENABLED:-1}" = "0" ]; }; then
  (cd /opt/bgutil-server && node build/main.js --host 127.0.0.1 --port 4416) &
  echo "bgutil PO-token provider starting on 127.0.0.1:4416"
else
  echo "bgutil PO-token provider OFF (WARP mode; BGUTIL_ENABLED=1 to force)"
fi

# Cloudflare WARP egress for YouTube only (see warp-up.sh): registers
# a free WARP identity and runs wireproxy SOCKS5 on 127.0.0.1:1080.
# app.py can also call "sh warp-up.sh rotate" once for a fresh
# identity/IP when YouTube bot-blocks every player client via WARP.
# Best-effort: failure here never blocks app startup.
sh "$(dirname "$0")/warp-up.sh" || true

# 1 worker x 2 threads: free-tier RAM. Extraction itself is serialized
# by a lock in app.py; the 2nd thread only serves page/health/thumbnail
# while a download runs. --max-requests recycles the worker periodically
# so leaked yt-dlp/JS-engine memory cannot accumulate until OOM.
# --timeout 600: long downloads/preview streams must not be killed.
exec gunicorn --bind "0.0.0.0:${PORT:-5000}" --workers 1 --threads 2 \
  --timeout 600 --graceful-timeout 30 \
  --max-requests 50 --max-requests-jitter 10 app:app
