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

# Cloudflare WARP egress for YouTube only (see Dockerfile + app.py):
# wgcf registers a free WARP identity, wireproxy (userspace WireGuard,
# no TUN device or root needed) exposes it as SOCKS5 on 127.0.0.1:1080,
# and app.py sends only yt-dlp YouTube traffic through YT_PROXY.
# Instagram/Pinterest always go direct. Every step here is best-effort:
# if registration or the tunnel fails, the app still starts and YouTube
# falls back to a direct connection. Identity files contain a private
# key: they live in a private dir, are chmod 600, and are never logged.
# The filesystem is ephemeral on Render, so a fresh free identity is
# registered on each deploy/restart. Disable with WARP_ENABLED=0.
WARP_DIR="${WARP_DIR:-/tmp/warp}"
if [ "${WARP_ENABLED:-1}" != "0" ] \
   && command -v wgcf >/dev/null 2>&1 \
   && command -v wireproxy >/dev/null 2>&1; then
  mkdir -p "$WARP_DIR" && chmod 700 "$WARP_DIR"
  (
    cd "$WARP_DIR" || exit 0
    if [ ! -f wgcf-account.toml ]; then
      # Free account; --accept-tos accepts Cloudflare's ToS for the
      # WARP client. One retry covers a transient network/429 failure.
      wgcf register --accept-tos >/dev/null 2>&1 \
        || { sleep 3; wgcf register --accept-tos >/dev/null 2>&1; } \
        || echo "WARP: wgcf register failed; YouTube will go direct"
    fi
    if [ -f wgcf-account.toml ]; then
      chmod 600 wgcf-account.toml
      wgcf generate >/dev/null 2>&1 \
        || { wgcf update >/dev/null 2>&1 && wgcf generate >/dev/null 2>&1; } \
        || echo "WARP: wgcf generate failed; YouTube will go direct"
    fi
    if [ -f wgcf-profile.conf ]; then
      chmod 600 wgcf-profile.conf
      # Pin the WireGuard endpoint to an IPv4 address: the endpoint
      # hostname is dual-stack and Render has no IPv6 route (Errno 101
      # lesson from the Invidious fallback), so a hostname endpoint can
      # make wireproxy pick an unreachable IPv6 address.
      endpoint_ip="$(python3 -c '
import socket, sys
try:
    print(socket.getaddrinfo("engage.cloudflareclient.com", 2408,
                             socket.AF_INET, socket.SOCK_DGRAM)[0][4][0])
except Exception:
    sys.exit(1)
' 2>/dev/null)"
      if [ -n "$endpoint_ip" ]; then
        sed -i "s|^Endpoint = .*|Endpoint = ${endpoint_ip}:2408|" \
          wgcf-profile.conf
        echo "WARP: endpoint pinned to IPv4 ${endpoint_ip}:2408"
      fi
      printf 'WGConfig = %s/wgcf-profile.conf\n\n[Socks5]\nBindAddress = 127.0.0.1:1080\n' \
        "$WARP_DIR" > wireproxy.conf
      chmod 600 wireproxy.conf
      wireproxy -c "$WARP_DIR/wireproxy.conf" &
      echo "WARP: wireproxy SOCKS5 starting on 127.0.0.1:1080"
      # Verify the tunnel actually carries traffic (warp=on/plus) so the
      # deploy log shows whether YouTube will use WARP or fall back.
      # Bounded wait: never hold app startup hostage to the tunnel.
      i=0
      while [ "$i" -lt 15 ]; do
        trace="$(curl -fsS --max-time 4 \
          --socks5-hostname 127.0.0.1:1080 \
          https://www.cloudflare.com/cdn-cgi/trace 2>/dev/null)"
        case "$trace" in
          *warp=on*|*warp=plus*)
            echo "WARP: tunnel verified ($(echo "$trace" | grep -E '^(ip|warp)=[^ ]*' | tr '\n' ' '))"
            break ;;
        esac
        i=$((i + 1))
        sleep 1
      done
      if [ "$i" -ge 15 ]; then
        echo "WARP: tunnel not verified yet; app.py will fall back to direct if the proxy stays down"
      fi
    fi
  )
else
  echo "WARP: disabled or wgcf/wireproxy missing; YouTube will go direct"
fi

# 1 worker x 2 threads: free-tier RAM. Extraction itself is serialized
# by a lock in app.py; the 2nd thread only serves page/health/thumbnail
# while a download runs. --max-requests recycles the worker periodically
# so leaked yt-dlp/JS-engine memory cannot accumulate until OOM.
# --timeout 600: long downloads/preview streams must not be killed.
exec gunicorn --bind "0.0.0.0:${PORT:-5000}" --workers 1 --threads 2 \
  --timeout 600 --graceful-timeout 30 \
  --max-requests 50 --max-requests-jitter 10 app:app
