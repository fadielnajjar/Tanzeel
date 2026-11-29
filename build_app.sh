#!/bin/bash
# Build (or rebuild) Tanzeel.app in ~/Applications.
set -euo pipefail
cd "$(dirname "$0")"

SUPPORT="$HOME/Library/Application Support/Tanzeel"
APP="$HOME/Applications/Tanzeel.app"
ID="local.tanzeel.app"
# Homebrew lives in /opt/homebrew on Apple Silicon and /usr/local on Intel.
PYTHON=/opt/homebrew/bin/python3
[ -x "$PYTHON" ] || PYTHON=/usr/local/bin/python3

command -v ffmpeg >/dev/null || [ -x /opt/homebrew/bin/ffmpeg ] ||
    [ -x /usr/local/bin/ffmpeg ] ||
    { echo "ffmpeg is missing. Install it with: brew install ffmpeg"; exit 1; }
if [ -e "$APP" ] && ! grep -q "$ID" "$APP/Contents/Info.plist" 2>/dev/null; then
    echo "$APP exists and is not ours; not touching it."; exit 1
fi

if [ ! -x "$SUPPORT/venv/bin/python" ]; then
    [ -x "$PYTHON" ] ||
        { echo "Python is missing. Install it with: brew install python"; exit 1; }
    "$PYTHON" -m venv "$SUPPORT/venv"
fi
"$SUPPORT/venv/bin/python" -m pip install -q -U -r requirements.txt

rm -rf "$APP"
RES="$APP/Contents/Resources"
mkdir -p "$APP/Contents/MacOS" "$RES/ui"
cp app.py media_engine.py subtitle_engine.py queue_state.py "$RES/"
cp ui/index.html "$RES/ui/"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
"$SUPPORT/venv/bin/python" -B make_icon.py "$WORK/icon.png"
mkdir "$WORK/icon.iconset"
for size in 16 32 128 256 512; do
    sips -z $size $size "$WORK/icon.png" --out "$WORK/icon.iconset/icon_${size}x${size}.png" >/dev/null
    sips -z $((size * 2)) $((size * 2)) "$WORK/icon.png" --out "$WORK/icon.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$WORK/icon.iconset" -o "$RES/icon.icns"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
    <key>CFBundleName</key><string>Tanzeel</string>
    <key>CFBundleDisplayName</key><string>Tanzeel</string>
    <key>CFBundleIdentifier</key><string>$ID</string>
    <key>CFBundleExecutable</key><string>Tanzeel</string>
    <key>CFBundleIconFile</key><string>icon</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>1.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>LSArchitecturePriority</key><array><string>arm64</string><string>x86_64</string></array>
</dict></plist>
PLIST

cat > "$APP/Contents/MacOS/Tanzeel" <<'LAUNCH'
#!/bin/bash
SUPPORT="$HOME/Library/Application Support/Tanzeel"
mkdir -p "$SUPPORT"
export TANZEEL_STATE_DIR="$SUPPORT/state" PYTHONUTF8=1
exec "$SUPPORT/venv/bin/python" -B "$(dirname "$0")/../Resources/app.py" >> "$SUPPORT/app.log" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/Tanzeel"
touch "$APP"
echo "Installed: $APP"
