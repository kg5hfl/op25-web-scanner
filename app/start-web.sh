#!/usr/bin/env bash
# Starts the web page with the settings in op25.conf. The scanner-web service runs this.
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$APP_DIR/op25.conf" ] || { echo "Nothing is set up yet. Run: scanner setup" >&2; exit 1; }
# shellcheck source=/dev/null
. "$APP_DIR/op25.conf"
SITES=()
for f in "$APP_DIR"/sites/*.conf; do   # the second receiver, if there is one
  [ -f "$f" ] || continue
  # shellcheck source=/dev/null
  SITES+=(--site "$(. "$f"; echo "$SITE_NAME,http://127.0.0.1:$OP25_HTTP_PORT/,$UDP_PORT,$SITE_GROUPS")")
done
exec python3 "$APP_DIR/server.py" --system "$APP_DIR/systems/$SYSTEM" --port "$WEB_PORT" \
  --op25-url "http://127.0.0.1:$OP25_HTTP_PORT/" --udp-port "$UDP_PORT" --site-name "$SITE_NAME" \
  --site-groups "$SITE_GROUPS" ${SITES[@]+"${SITES[@]}"}
