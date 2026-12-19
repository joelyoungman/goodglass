#!/bin/bash
# Uninstalls GoodGlass from this Mac. Run by "Uninstall GoodGlass.app" (in the download's folder), or in Terminal:
#   bash ~/Library/Application\ Support/GoodGlass/app/installer/mac/uninstall-mac.sh
# Removes the GoodGlass app, its start-at-login items, and its Python and libraries. The library (index, previews,
# settings and image model) is kept unless you say to delete it: in Terminal it asks (default keep); the app passes
# --delete-data or --keep-data. Photos and videos are never touched.
#   --info   only print where the library is and its size
set -uo pipefail

NAME="GoodGlass"
APP_HOME="$HOME/Library/Application Support/${NAME}"
PORT="${MEDIA_INDEX_PORT:-8000}"
BUNDLE_ID="nz.co.gbiz.goodglass"

DATA="$APP_HOME/data"
if [ -f "$APP_HOME/data-location.txt" ]; then  # moved in Settings: the first line says where
  MOVED="$(LC_ALL=C sed $'1s/^\xEF\xBB\xBF//' "$APP_HOME/data-location.txt" | awk 'NF { print; exit }')"
  [ -n "$MOVED" ] && DATA="$MOVED"
fi

if [ "${1:-}" = "--info" ]; then
  if [ -d "$DATA" ]; then echo "$DATA ($(du -sh "$DATA" 2>/dev/null | cut -f1))"; else echo "$DATA (not found)"; fi
  exit 0
fi

DELETE=""
case "${1:-}" in
  --delete-data) DELETE=1 ;;
  --keep-data) DELETE="" ;;
  *)
    if [ -t 0 ]; then
      echo "Uninstalling ${NAME}. Your photos and videos aren't touched."
      if [ -d "$DATA" ]; then
        echo "Your library (index, previews, stars, names, image model) is in $DATA ($(du -sh "$DATA" 2>/dev/null | cut -f1))."
        read -r -p "Also delete your library? Keep it and reinstalling carries on where you left off. [y/N] " a
        case "$a" in y|Y|yes|Yes) DELETE=1 ;; esac
      fi
    fi ;;
esac

echo "Stopping ${NAME}..."
curl -fs -X POST -H "X-Media-Index: 1" "http://127.0.0.1:$PORT/api/quit" >/dev/null 2>&1 || true
sleep 1
pkill -f "$APP_HOME/app/[a-z_]+\.py" >/dev/null 2>&1 || true  # the app, the MCP service, an index run (not this script)

echo "Removing its start-at-login items..."
for plist in "$HOME/Library/LaunchAgents/${BUNDLE_ID}."*.plist; do
  [ -e "$plist" ] || continue
  launchctl bootout "gui/$(id -u)" "$plist" >/dev/null 2>&1 || launchctl unload "$plist" >/dev/null 2>&1 || true
  rm -f "$plist"
done

echo "Removing the app..."
for dir in "${MEDIA_INDEX_APPS_DIR:-/Applications}" /Applications "$HOME/Applications"; do
  app="$dir/${NAME}.app"
  if [ -d "$app" ] && [ "$(plutil -extract CFBundleIdentifier raw "$app/Contents/Info.plist" 2>/dev/null)" = "$BUNDLE_ID" ]; then
    rm -rf "$app"
  fi
done

echo "Removing Python and the libraries..."
for part in app app-old ffmpeg venv python cache uv setup-log.txt setup-failed.txt; do rm -rf "${APP_HOME:?}/$part"; done

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
inside() { local p f; p="$(lower "${1%/}")"; f="$(lower "${2%/}")"; [ "$p" = "$f" ] || [ "${p#"$f"/}" != "$p" ]; }
holds_photos() {  # is a folder GoodGlass indexes (locations.json) or a culled shoot (shoots.json) inside the library folder?
  local i loc file key
  for file in locations.json:locations.%d.path shoots.json:shoots.%d; do
    [ -f "$DATA/${file%%:*}" ] || continue
    i=0
    while key="$(printf "${file#*:}" "$i")"; loc="$(plutil -extract "$key" raw -o - "$DATA/${file%%:*}" 2>/dev/null)"; do
      inside "$loc" "$DATA" && return 0
      i=$((i + 1))
    done
  done
  return 1
}

if [ -n "$DELETE" ] && [ -d "$DATA" ]; then
  # only a GoodGlass data folder: never a home folder (or one around it), a whole drive, or one holding photos
  if [ "$DATA" = "/" ] || inside "$HOME" "$DATA" || [ "$(dirname "$DATA")" = "/Volumes" ] || \
     { [ ! -f "$DATA/media-index.db" ] && [ "$DATA" != "$APP_HOME/data" ]; } || holds_photos; then
    echo "Kept $DATA: it doesn't look like GoodGlass's own library folder. Delete it yourself if you're sure."
  else
    echo "Deleting your library ($DATA)..."
    # only GoodGlass's own files (the same list as movedata.py): anything else in there stays, and so does the folder then
    for part in thumbs image-model out media-index.db media-index.db-wal media-index.db-shm media-index.db.copying locations.json shoots.json ignored.json videos.json webui-settings.json backup.json locations.tmp shoots.tmp ignored.tmp videos.tmp webui-settings.tmp backup.tmp index.lock moving.lock index-log.txt webui-log.txt mcp-service-log.txt mcp-service.pid migrate-result.json move-result.json; do rm -rf "${DATA:?}/$part"; done
    rm -f "$DATA/.DS_Store"
    rmdir "$DATA" 2>/dev/null || true
    rm -f "$APP_HOME/data-location.txt"
  fi
fi
rmdir "$APP_HOME" 2>/dev/null || true

if [ -d "$DATA" ]; then
  echo "Done. Your library is kept in $DATA: reinstalling carries on where you left off."
else
  echo "Done. ${NAME} is uninstalled."
fi
