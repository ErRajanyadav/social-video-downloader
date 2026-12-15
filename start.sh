#!/bin/sh
# PO-token provider on localhost only (unauthenticated, never expose it).
if [ -f /opt/bgutil-server/build/main.js ]; then
  (cd /opt/bgutil-server && node build/main.js --host 127.0.0.1 --port 4416) &
  echo "bgutil PO-token provider starting on 127.0.0.1:4416"
fi
exec gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 600 app:app
