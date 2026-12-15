#!/bin/sh
# Start order matters (502 fix, 15 Dec 2026): gunicorn must open the
# port IMMEDIATELY. WARP registration + tunnel handshake used to run
# first and could take ~a minute; during every instance restart
# Render had no open port and users clicking Thumbnail/Transcript
# got Render's 502 page. Now WARP (and bgutil, when enabled) start
# in the background in parallel, the page/health/cached thumbnail
# and transcript serve at once, and the first YouTube extraction
# waits briefly for the tunnel inside app.py (_youtube_proxy).

# PO-token provider on localhost only (unauthenticated, never expose
# it). When WARP is on, its egress IP is the fix, so the bgutil Node
# sidecar stays OFF (saves a whole Node process on Render free).
# It only runs when WARP is disabled, or BGUTIL_ENABLED=1 forces it.
if [ -f /opt/bgutil-server/build/main.js ] \
   && { [ "${BGUTIL_ENABLED:-}" = "1" ] || [ "${WARP_ENABLED:-1}" = "0" ]; }; then
  (cd /opt/bgutil-server && node build/main.js --host 127.0.0.1 --port 4416) &
  echo "bgutil PO-token provider starting on 127.0.0.1:4416"
else
  echo "bgutil PO-token provider OFF (WARP mode; BGUTIL_ENABLED=1 to force)"
fi

# Cloudflare WARP egress for YouTube only (see warp-up.sh):
# registers a free WARP identity and runs wireproxy SOCKS5 on
# 127.0.0.1:1080. BACKGROUND: never delays the port opening.
# app.py can also call "sh warp-up.sh rotate" once for a fresh
# identity/IP when YouTube bot-blocks every player client via WARP.
( sh "$(dirname "$0")/warp-up.sh" || true ) &

# 1 worker: free-tier RAM (~512 MB); extraction is serialized by a
# lock in app.py. 4 threads so page/health/cached thumbnail and
# transcript clicks are served even while a video download streams
# on another thread. --preload loads the app in the master so a
# replacement worker (after an OOM kill) starts fast.
# NO --max-requests: the old 50-request worker recycling restarted
# the only worker right after a few downloads, opening a 502 gap.
# Memory is kept flat instead by the 1-wide extraction lock,
# low-memory ffmpeg, disk streaming and the bounded caches; set
# GUNICORN_MAX_REQUESTS only if a leak is ever proven.
# --timeout 600: long downloads/preview streams must not be killed.
MAX_REQUESTS="${GUNICORN_MAX_REQUESTS:-0}"
if [ "$MAX_REQUESTS" != "0" ]; then
  set -- --max-requests "$MAX_REQUESTS" --max-requests-jitter 50
else
  set --
fi
echo "gunicorn starting now on 0.0.0.0:${PORT:-5000} (WARP continues in background)"
exec gunicorn --bind "0.0.0.0:${PORT:-5000}" --workers 1 --threads 4 \
  --worker-class gthread --preload \
  --timeout 600 --graceful-timeout 30 "$@" app:app
