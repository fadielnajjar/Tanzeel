#!/bin/bash
# One-time setup: registers the native messaging host so the Chrome
# extension is allowed to launch native_host.sh.
#
# Usage: ./install_native_host.sh <EXTENSION_ID>
# (Get the extension ID from chrome://extensions after loading it unpacked.)

set -e

EXT_ID="$1"
if [ -z "$EXT_ID" ]; then
    echo "Usage: $0 <EXTENSION_ID>"
    echo "Load the extension unpacked in chrome://extensions first, then copy its ID."
    exit 1
fi

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
HOST_NAME="com.fadielnajjar.subtitledownloader"
TARGET_DIR="$HOME/Library/Application Support/Google/Chrome/NativeMessagingHosts"

mkdir -p "$TARGET_DIR"

cat > "$TARGET_DIR/$HOST_NAME.json" << EOF
{
  "name": "$HOST_NAME",
  "description": "Playlist Subtitle Downloader native host",
  "path": "$APP_DIR/native_host.sh",
  "type": "stdio",
  "allowed_origins": [
    "chrome-extension://$EXT_ID/"
  ]
}
EOF

echo "Installed native messaging host manifest to:"
echo "  $TARGET_DIR/$HOST_NAME.json"
echo "Restart Chrome, then try the extension."
