#!/bin/bash
# What "GoodGlass.app" runs: start the app in the background (or reuse the running one) and open its window.
NAME="GoodGlass"
APP_HOME="$HOME/Library/Application Support/${NAME}"
PORT="${MEDIA_INDEX_PORT:-8000}"
LOG="$HOME/Library/Logs/${NAME}.log"
mkdir -p "$(dirname "$LOG")"
cd "$APP_HOME/app" || { osascript -e 'display alert "GoodGlass isn'"'"'t installed properly" message "Run the installer again."'; exit 1; }
OPEN="--open"
[ -n "${MEDIA_INDEX_NO_BROWSER:-}" ] && OPEN="--restarted"  # after an update the old window is still open
nohup "$APP_HOME/venv/bin/python" webui.py "$OPEN" >> "$LOG" 2>&1 &

# Wait for it to answer (the first start after installing takes longest), and say so if it never does,
# rather than leaving someone clicking an app that seems to do nothing.
for _ in $(seq 1 120); do
  curl -fs --max-time 1 "http://127.0.0.1:$PORT/api/ping" 2>/dev/null | grep -q media-index && exit 0
  sleep 0.5
done
osascript -e 'display alert "GoodGlass didn'"'"'t start" message "Another program may be using its address (port 8000), or something went wrong. Restart the Mac and open GoodGlass again. If it still won'"'"'t start, ask for help at github.com/joelyoungman/goodglass/issues and attach the file GoodGlass.log from your Library/Logs folder."'
exit 1
