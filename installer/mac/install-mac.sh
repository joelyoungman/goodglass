#!/bin/bash
# GoodGlass installer for macOS (Apple Silicon). Run by "Install GoodGlass.app" (double-click), by install.sh
# (one line in Terminal), or by the app's Update button. Everything goes in ~/Library/Application Support/GoodGlass,
# plus "GoodGlass" in Applications. Nothing else on the Mac is changed, and no admin password is needed.
# Adapted from Photo Cull's installer.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="GoodGlass"
APP_HOME="$HOME/Library/Application Support/${NAME}"
APPS="${MEDIA_INDEX_APPS_DIR:-/Applications}"
PORT="${MEDIA_INDEX_PORT:-8000}"
UV_VERSION="0.13.6"
UV_SHA256="60fbd5c8a1ed681845eea28d9d622fcde03c51e91a43465b64a1e17db1ed3472"  # change with the version
PYTHON_VERSION="3.12"

say() {
  printf '\n\033[1m%s\033[0m\n' "$*"
  if [ -n "${MEDIA_INDEX_STATUS:-}" ]; then echo "$*" >> "$MEDIA_INDEX_STATUS"; fi  # the installer app's progress line
}
fail() {
  printf '\n\033[31mInstall failed: %s\033[0m\n' "$*"
  echo "For help, take a screenshot of this window and open an issue: https://github.com/joelyoungman/goodglass/issues"
  echo "$*" > "$APP_HOME/setup-failed.txt" 2>/dev/null || true  # the app shows it when it opens
  # Put the last version back, and when updating from inside the app start it again, rather than leave nothing running.
  if [ -f "$APP_HOME/app-old/webui.py" ]; then
    rm -rf "$APP_HOME/app"
    mv "$APP_HOME/app-old" "$APP_HOME/app"
  fi
  if [ -n "${MEDIA_INDEX_UPDATING:-}" ] && [ -x "$APP_HOME/app/installer/mac/launcher.sh" ]; then
    MEDIA_INDEX_NO_BROWSER=1 "$APP_HOME/app/installer/mac/launcher.sh" >/dev/null 2>&1 &
  fi
  exit 1
}
trap 'fail "a step stopped unexpectedly (line $LINENO)"' ERR

say "Installing ${NAME}…"
[ "$(uname -m)" = "arm64" ] || fail "this Mac has an Intel processor; ${NAME} needs Apple Silicon (M1 or later)"
if [ -d "$APP_HOME/app" ]; then
  # Stop a running copy so nothing changes under it, and so the new version is what answers.
  curl -fs -X POST -H "X-Media-Index: 1" "http://127.0.0.1:$PORT/api/quit" >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do curl -fs "http://127.0.0.1:$PORT/api/ping" >/dev/null 2>&1 || break; sleep 0.5; done
  # the app, the MCP service (the app starts it again if its switch is on), an index run (it carries on next time)
  pkill -f "$APP_HOME/app/[a-z_]+\.py" >/dev/null 2>&1 || true
fi
mkdir -p "$APP_HOME"
rm -f "$APP_HOME/setup-failed.txt"

# 1. uv: a small tool that downloads the right Python and the libraries the app needs. Kept private to the app.
UV="$APP_HOME/uv/uv"
if [ ! -x "$UV" ] || [ "$("$UV" --version | awk '{print $2}')" != "$UV_VERSION" ]; then
  say "Downloading the installer helper (uv $UV_VERSION)…"
  TMP="$(mktemp -d)"
  URL="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-apple-darwin.tar.gz"
  curl -fsSL "$URL" -o "$TMP/uv.tar.gz" || fail "couldn't download uv: is the Mac online?"
  GOT="$(shasum -a 256 "$TMP/uv.tar.gz" | awk '{print $1}')"
  [ "$GOT" = "$UV_SHA256" ] || fail "uv download is damaged (checksum mismatch)"
  tar -xzf "$TMP/uv.tar.gz" -C "$TMP"
  mkdir -p "$APP_HOME/uv"
  mv -f "$TMP/uv-aarch64-apple-darwin/uv" "$UV"
  rm -rf "$TMP"
fi

# 2. The app's own code and face models. Data (database, thumbnails, settings) is in data/ and never touched.
say "Copying ${NAME}…"
if [ -f "$APP_HOME/app/webui.py" ]; then  # the last version waits in app-old until the new one is known to work
  rm -rf "$APP_HOME/app-old"
  mv "$APP_HOME/app" "$APP_HOME/app-old"
fi
mkdir -p "$APP_HOME/app"
rsync -a --delete "$HERE/app/" "$APP_HOME/app/"
chmod +x "$APP_HOME/app/installer/mac/"*.sh 2>/dev/null || true

# 3. Python and libraries (first install downloads ~500 MB; updates only what changed). A Mac's torch includes
#    Apple Silicon's GPU.
say "Setting up Python and libraries (a few minutes the first time)…"
export UV_PYTHON_INSTALL_DIR="$APP_HOME/python"
export UV_CACHE_DIR="$APP_HOME/cache"
export UV_PROJECT_ENVIRONMENT="$APP_HOME/venv"
LOG="$APP_HOME/setup-log.txt"
if ! "$UV" sync --frozen --no-dev --extra cpu --python "$PYTHON_VERSION" --managed-python --project "$APP_HOME/app" 2>&1 | tee "$LOG"; then
  if grep -qiE "No space left|not enough space" "$LOG"; then
    fail "the disk is full: free some space and install again"
  elif grep -qiE "error sending request|dns error|tcp connect|timed out|Failed to (fetch|download)|connection (reset|refused|closed)|certificate" "$LOG"; then
    fail "couldn't download the libraries: is the Mac online? (details in $LOG)"
  fi
  fail "couldn't set up the libraries. uv said: $(grep -i error "$LOG" | tail -1) (details in $LOG)"
fi
"$UV" cache prune --ci >/dev/null 2>&1 || true

say "Getting ffmpeg, for videos…"  # photos work without it, so a failure here isn't one
"$APP_HOME/venv/bin/python" "$APP_HOME/app/getffmpeg.py" "$APP_HOME/ffmpeg" 2>&1 | tee -a "$LOG" || true

say "Checking it works…"
(cd "$APP_HOME/app" && "$APP_HOME/venv/bin/python" -c "import desktop, mediaindex, webui; print('ok')") \
  || fail "${NAME} didn't pass its self-check"

# 4. The "GoodGlass" app. Built here by macOS's own AppleScript compiler (osacompile), which gives a native
#    Apple Silicon app (a shell-script app would make macOS ask to install Rosetta). All it does is run launcher.sh,
#    which starts the app in the background and opens its window.
say "Adding ${NAME} to Applications…"
if ! mkdir -p "$APPS" 2>/dev/null || [ ! -w "$APPS" ]; then APPS="$HOME/Applications"; mkdir -p "$APPS"; fi
BUNDLE="$APPS/${NAME}.app"
VERSION="$(grep -m1 '^version' "$HERE/app/pyproject.toml" | cut -d'"' -f2)"
SCRIPT="$(mktemp -d)/${NAME}.applescript"
cat > "$SCRIPT" <<'APPLESCRIPT'
set launcher to POSIX path of (path to library folder from user domain) & "Application Support/GoodGlass/app/installer/mac/launcher.sh"
do shell script quoted form of launcher & " > /dev/null 2>&1 &"
APPLESCRIPT
rm -rf "$BUNDLE"
osacompile -o "$BUNDLE" "$SCRIPT" || fail "couldn't build the ${NAME} app"
PLIST="$BUNDLE/Contents/Info.plist"
plutil -replace CFBundleIdentifier -string "nz.co.gbiz.goodglass" "$PLIST"
plutil -replace CFBundleName -string "${NAME}" "$PLIST"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PLIST"
plutil -replace CFBundleVersion -string "$VERSION" "$PLIST"
plutil -replace LSUIElement -bool true "$PLIST"  # no Dock icon: the app itself lives in a browser window
ICONSET="$(mktemp -d)/GoodGlass.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$HERE/app/installer/mac/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null 2>&1 || true
  sips -z $((s*2)) $((s*2)) "$HERE/app/installer/mac/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null 2>&1 || true
done
if iconutil -c icns "$ICONSET" -o "$BUNDLE/Contents/Resources/applet.icns" 2>/dev/null; then
  plutil -remove CFBundleIconName "$PLIST" >/dev/null 2>&1 || true  # else macOS shows the icon in Assets.car
  rm -f "$BUNDLE/Contents/Resources/Assets.car"
  plutil -replace CFBundleIconFile -string "applet" "$PLIST"
fi
# Files we made here never came from the internet, so macOS won't ask about them again.
xattr -dr com.apple.quarantine "$BUNDLE" "$APP_HOME/app" 2>/dev/null || true
# Re-seal it with a free "ad-hoc" signature made on this Mac (no Apple account needed), then tell macOS about it.
codesign --force --deep --sign - "$BUNDLE" >/dev/null 2>&1 || echo "(couldn't sign the app; it may still open)"
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
[ -x "$LSREGISTER" ] && "$LSREGISTER" -f "$BUNDLE" >/dev/null 2>&1 || true
touch "$BUNDLE"

rm -rf "$APP_HOME/app-old"
say "Done! ${NAME} is in $APPS."
echo "Open it like any app (Launchpad, Spotlight, or the Applications folder)."
if [ -n "${MEDIA_INDEX_UPDATING:-}" ]; then
  # The window that asked for the update is still open and reloads itself when the app is back.
  MEDIA_INDEX_NO_BROWSER=1 "$APP_HOME/app/installer/mac/launcher.sh" || true
elif [ -z "${MEDIA_INDEX_NO_OPEN:-}" ]; then
  if ! open "$BUNDLE" 2>/dev/null; then
    "$APP_HOME/app/installer/mac/launcher.sh" || true
  fi
  echo "You can close this window."
fi
