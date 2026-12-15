#!/bin/sh
# Cloudflare WARP egress for YouTube only: wgcf registers a free WARP
# identity, wireproxy (userspace WireGuard, no TUN device or root
# needed) exposes it as SOCKS5 on 127.0.0.1:1080, and app.py sends
# only yt-dlp YouTube traffic through YT_PROXY. Instagram/Pinterest
# always go direct.
#
# Usage:
#   sh warp-up.sh          start wireproxy if it is not running
#   sh warp-up.sh rotate   fresh identity: kill wireproxy, delete the
#                          registration, register a new free identity
#                          (new WARP egress IP), restart wireproxy.
#                          app.py calls this ONCE when YouTube still
#                          bot-blocks every player client via WARP.
#
# Best-effort throughout: any failure exits non-zero and the app
# falls back to a direct connection. Identity files contain a
# private key: private dir, chmod 600, never logged. The filesystem
# is ephemeral on Render, so a fresh identity is registered on each
# deploy/restart anyway. Disable with WARP_ENABLED=0.
WARP_DIR="${WARP_DIR:-/tmp/warp}"
PID_FILE="$WARP_DIR/wireproxy.pid"

if [ "${WARP_ENABLED:-1}" = "0" ] \
   || ! command -v wgcf >/dev/null 2>&1 \
   || ! command -v wireproxy >/dev/null 2>&1; then
  echo "WARP: disabled or wgcf/wireproxy missing; YouTube will go direct"
  exit 1
fi

mkdir -p "$WARP_DIR" && chmod 700 "$WARP_DIR"
cd "$WARP_DIR" || exit 1

wireproxy_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE" 2>/dev/null)" 2>/dev/null
}

if [ "${1:-}" = "rotate" ]; then
  if wireproxy_running; then
    kill "$(cat "$PID_FILE")" 2>/dev/null
    sleep 1
    kill -9 "$(cat "$PID_FILE")" 2>/dev/null
  fi
  rm -f "$PID_FILE" wgcf-account.toml wgcf-profile.conf wireproxy.conf
  echo "WARP: rotating identity (fresh registration, new egress IP)"
elif wireproxy_running; then
  echo "WARP: wireproxy already running"
  exit 0
fi

if [ ! -f wgcf-account.toml ]; then
  # Free account; --accept-tos accepts Cloudflare's ToS for the WARP
  # client. One retry covers a transient network/429 failure.
  wgcf register --accept-tos >/dev/null 2>&1 \
    || { sleep 3; wgcf register --accept-tos >/dev/null 2>&1; } \
    || { echo "WARP: wgcf register failed; YouTube will go direct"; exit 1; }
fi
chmod 600 wgcf-account.toml
wgcf generate >/dev/null 2>&1 \
  || { wgcf update >/dev/null 2>&1 && wgcf generate >/dev/null 2>&1; } \
  || { echo "WARP: wgcf generate failed; YouTube will go direct"; exit 1; }
[ -f wgcf-profile.conf ] || exit 1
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
  sed -i "s|^Endpoint = .*|Endpoint = ${endpoint_ip}:2408|" wgcf-profile.conf
  echo "WARP: endpoint pinned to IPv4 ${endpoint_ip}:2408"
fi

printf 'WGConfig = %s/wgcf-profile.conf\n\n[Socks5]\nBindAddress = 127.0.0.1:1080\n' \
  "$WARP_DIR" > wireproxy.conf
chmod 600 wireproxy.conf
nohup wireproxy -c "$WARP_DIR/wireproxy.conf" \
  >>"$WARP_DIR/wireproxy.log" 2>&1 &
echo $! > "$PID_FILE"
echo "WARP: wireproxy SOCKS5 starting on 127.0.0.1:1080"

# Verify the tunnel actually carries traffic (warp=on/plus) so logs
# show whether YouTube will use WARP or fall back. Bounded wait:
# never hold app startup or a request hostage to the tunnel.
i=0
while [ "$i" -lt 15 ]; do
  trace="$(curl -fsS --max-time 3 \
    --socks5-hostname 127.0.0.1:1080 \
    https://www.cloudflare.com/cdn-cgi/trace 2>/dev/null)"
  case "$trace" in
    *warp=on*|*warp=plus*)
      echo "WARP: tunnel verified ($(echo "$trace" | grep -E '^(ip|warp)=[^ ]*' | tr '\n' ' '))"
      exit 0 ;;
  esac
  i=$((i + 1))
  sleep 1
done
echo "WARP: tunnel not verified yet; app.py will fall back to direct if the proxy stays down"
exit 1
