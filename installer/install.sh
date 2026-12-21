#!/bin/bash
# Install or update GoodGlass on a Mac from the latest release, without the download/unzip/"Open Anyway" steps.
# Used by the app's Update button; also works as one line in Terminal:
#
#   curl -fsSL https://github.com/joelyoungman/goodglass/releases/latest/download/install.sh | bash
set -euo pipefail

ZIP="${MEDIA_INDEX_ZIP:-https://github.com/${MEDIA_INDEX_RELEASES:-joelyoungman/goodglass}/releases/latest/download/GoodGlass-mac.zip}"
ZIP_SHA256=""  # filled in by scripts/build_installer.py: the zip built with this copy
# Without it nothing vouches for the download, wherever it comes from, so nothing is downloaded or run.
[ -n "$ZIP_SHA256" ] || { echo "This copy of the installer has no checksum in it. Get install.sh from the GoodGlass releases page."; exit 1; }
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "Downloading GoodGlass…"
curl -fsSL "$ZIP" -o "$TMP/GoodGlass-mac.zip" || { echo "Couldn't download GoodGlass: is the Mac online?"; exit 1; }
if [ "$(shasum -a 256 "$TMP/GoodGlass-mac.zip" | awk '{print $1}')" != "$ZIP_SHA256" ]; then
  echo "The download is damaged, or a newer version came out just now. Try again."; exit 1
fi
ditto -x -k "$TMP/GoodGlass-mac.zip" "$TMP"
PAYLOAD="$TMP/GoodGlass/Install GoodGlass.app/Contents/Resources/payload"
[ -d "$PAYLOAD" ] || { echo "The download is missing its installer. Try again."; exit 1; }
bash "$PAYLOAD/install-mac.sh"
