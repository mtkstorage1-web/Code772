#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PKG_DIR="$ROOT_DIR/macos/Code772App"
DIST_DIR="$ROOT_DIR/macos/dist"
APP_BUNDLE="$DIST_DIR/Code772.app"
INSTALL_APP="/Applications/Code772.app"
DO_INSTALL=1

if [[ "${1:-}" == "--no-install" ]]; then
    DO_INSTALL=0
fi

echo "Building Code772App (release)..."
swift build --disable-sandbox --package-path "$PKG_DIR" -c release

BIN_PATH="$PKG_DIR/.build/release/Code772App"
if [[ ! -x "$BIN_PATH" ]]; then
    echo "Error: compiled binary not found at $BIN_PATH" >&2
    exit 1
fi

echo "Packaging $APP_BUNDLE..."
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$BIN_PATH" "$APP_BUNDLE/Contents/MacOS/Code772App"
if [[ -d "$PKG_DIR/Sources/Code772App/Resources" ]]; then
    cp -R "$PKG_DIR/Sources/Code772App/Resources/." "$APP_BUNDLE/Contents/Resources/"
fi

# Generate AppIcon.icns if icon generator exists
ICON_SCRIPT="$ROOT_DIR/macos/make_icon.swift"
if [[ -f "$ICON_SCRIPT" ]]; then
    ICONSET_ROOT="/tmp/code772-iconset-$$"
    ICONSET_DIR="$ICONSET_ROOT/AppIcon.iconset"
    mkdir -p "$ICONSET_DIR"
    BASE_PNG="$ICONSET_ROOT/icon_1024.png"
    swift "$ICON_SCRIPT" "$BASE_PNG"
    for sz in 16 32 128 256 512; do
        sips -z $sz $sz "$BASE_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}.png" >/dev/null
        sz2=$((sz * 2))
        sips -z $sz2 $sz2 "$BASE_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}@2x.png" >/dev/null
    done
    iconutil -c icns "$ICONSET_DIR" -o "$APP_BUNDLE/Contents/Resources/AppIcon.icns"
    rm -rf "$ICONSET_ROOT"
fi

cat > "$APP_BUNDLE/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleExecutable</key>
    <string>Code772App</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>com.code772.app</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>Code772</string>
    <key>CFBundleDisplayName</key>
    <string>Code772</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>0.1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
PLIST

if [[ "$DO_INSTALL" -eq 1 ]]; then
    echo "Installing to $INSTALL_APP..."
    rm -rf "$INSTALL_APP"
    cp -R "$APP_BUNDLE" "$INSTALL_APP"
    echo "Installed: $INSTALL_APP"
else
    echo "Built: $APP_BUNDLE"
fi
