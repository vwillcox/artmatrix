#!/usr/bin/env bash
# Copies the board's current main.py, html/settings.html and html/install.html to this
# computer (board-backup-<date>/), before the plugin-repositories update. Reads only:
# nothing is written to the board. Then ALWAYS resets it and waits for its web page.
#
# Set ARTMATRIX_HOST to the board's address, the name you gave it in setup with .local,
# e.g. ARTMATRIX_HOST=myart.local. ARTMATRIX_PORT is its USB serial port, found by
# mpremote when not set. Needs uv (for uvx mpremote) and curl.
HOST="${ARTMATRIX_HOST:?set ARTMATRIX_HOST to the board, e.g. ARTMATRIX_HOST=myart.local}"
PORT="${ARTMATRIX_PORT:-auto}"
cd "$(dirname "$0")/.." || exit 1
OUT="board-backup-$(date +%Y-%m-%d-%H%M)"
mkdir -p "$OUT/html"

timeout 30 uvx mpremote connect "$PORT" fs ls : 2>&1 | tail -30
timeout 30 uvx mpremote connect "$PORT" fs ls :html 2>&1 | tail -20
for file in main.py html/settings.html html/install.html; do
  if timeout 60 uvx mpremote connect "$PORT" fs cp ":$file" "$OUT/$file" > /dev/null 2>&1; then
    echo "backed up $file ($(wc -c < "$OUT/$file") bytes)"
  else
    echo "FAILED to back up $file"
  fi
done

timeout 30 uvx mpremote connect "$PORT" reset > /dev/null 2>&1
echo "reset exit: $?"
if curl -s -o /dev/null --max-time 3 --retry 15 --retry-delay 2 --retry-all-errors "http://$HOST/plugins.json"; then
  echo "board healthy: web page is up"
else
  echo "BOARD DID NOT COME BACK"
  exit 1
fi
echo "backup in $PWD/$OUT"
