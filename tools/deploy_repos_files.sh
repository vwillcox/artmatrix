#!/usr/bin/env bash
# Copies the plugin-repositories update to the board: firmware/main.py to :/main.py and the
# two pages to :/html, one file at a time, each with its own time limit. Then ALWAYS resets
# the board, waits for its web page, and checks /index.json answers. To undo, copy the files
# in board-backup-*/ back the same way.
#
# Set ARTMATRIX_HOST to the board's address, the name you gave it in setup with .local,
# e.g. ARTMATRIX_HOST=myart.local. ARTMATRIX_PORT is its USB serial port, found by
# mpremote when not set. Needs uv (for uvx mpremote) and curl.
HOST="${ARTMATRIX_HOST:?set ARTMATRIX_HOST to the board, e.g. ARTMATRIX_HOST=myart.local}"
PORT="${ARTMATRIX_PORT:-auto}"
cd "$(dirname "$0")/../firmware" || exit 1

for file in html/settings.html html/install.html main.py; do
  if timeout 90 uvx mpremote connect "$PORT" fs cp "$file" ":$file" > /dev/null 2>&1; then
    echo "copied $file"
  else
    echo "FAILED to copy $file"
  fi
done

timeout 30 uvx mpremote connect "$PORT" reset > /dev/null 2>&1
echo "reset exit: $?"
if curl -s -o /dev/null --max-time 3 --retry 20 --retry-delay 2 --retry-all-errors "http://$HOST/plugins.json"; then
  echo "board healthy: web page is up"
else
  echo "BOARD DID NOT COME BACK"
  exit 1
fi
sleep 5
curl -s --max-time 10 "http://$HOST/index.json" | python3 -c "
import json, sys
raw = sys.stdin.read()
try:
    d = json.loads(raw)
except Exception:
    print('index.json:', raw[:80]); sys.exit()
if isinstance(d, dict):
    print('index.json: %d plugins, repositories=%s' % (len(d.get('plugins', {})), d.get('repositories')))
else:
    print('index.json:', str(d)[:80])"
