#!/usr/bin/env bash
# Prepare BeeWare Python-3.12 iOS support, pure-Python packages, backend, webapp, dict and icons
# into ios/build/ so xcodegen + xcodebuild can produce an unsigned arm64 .ipa for self-signing.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
IOS_DIR="$ROOT/ios"
BUILD_DIR="$IOS_DIR/build"
RES_DIR="$BUILD_DIR/Resources"
FW_DIR="$BUILD_DIR/Frameworks"
PY_SUPPORT_URL="https://github.com/beeware/Python-Apple-support/releases/download/3.12-b13/Python-3.12-iOS-support.b13.tar.gz"
PY_TARBALL="$BUILD_DIR/Python-3.12-iOS-support.b13.tar.gz"

VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
[ -n "$VERSION" ] || VERSION="2.0.0"

mkdir -p "$BUILD_DIR" "$RES_DIR" "$FW_DIR"

echo "==> [1/6] Fetch BeeWare Python-3.12 iOS support"
if [ ! -f "$PY_TARBALL" ]; then
  curl -fL --retry 3 -o "$PY_TARBALL" "$PY_SUPPORT_URL"
fi

PY_EXTRACT="$BUILD_DIR/python-support"
rm -rf "$PY_EXTRACT" "$FW_DIR/Python.xcframework" "$RES_DIR/python-stdlib"
mkdir -p "$PY_EXTRACT"
tar -xzf "$PY_TARBALL" -C "$PY_EXTRACT"

# Locate Python.xcframework & stdlib inside extracted tarball
XC_SRC="$(find "$PY_EXTRACT" -maxdepth 3 -name "Python.xcframework" -type d | head -n 1)"
[ -n "$XC_SRC" ] || { echo "Python.xcframework not found in tarball" >&2; exit 1; }
cp -R "$XC_SRC" "$FW_DIR/Python.xcframework"

# Copy iOS arm64 stdlib (plus lib-dynload) from Python.xcframework
STDLIB_SRC="$(find "$FW_DIR/Python.xcframework" -path "*ios-arm64*" -name "python3.12" -type d | head -n 1)"
if [ -z "$STDLIB_SRC" ]; then
  STDLIB_SRC="$(find "$PY_EXTRACT" -maxdepth 3 -name "python-stdlib" -type d | head -n 1)"
fi
[ -n "$STDLIB_SRC" ] || { echo "python-stdlib not found in tarball" >&2; exit 1; }
cp -R "$STDLIB_SRC" "$RES_DIR/python-stdlib"
# Strip test suites & pycache to keep IPA lean
rm -rf "$RES_DIR/python-stdlib/test" "$RES_DIR/python-stdlib/idlelib" "$RES_DIR/python-stdlib/tkinter" "$RES_DIR/python-stdlib/turtledemo"
find "$RES_DIR/python-stdlib" -name "__pycache__" -type d -exec rm -rf {} +

echo "==> [2/6] Install pure-Python dependencies (android/requirements.txt, --no-deps)"
rm -rf "$RES_DIR/app_packages"
mkdir -p "$RES_DIR/app_packages"
python3 -m pip install \
  --no-deps \
  --only-binary=:all: \
  --platform any \
  --python-version 3.12 \
  --implementation py \
  --abi none \
  --target "$RES_DIR/app_packages" \
  -r "$ROOT/android/requirements.txt"
find "$RES_DIR/app_packages" -name "__pycache__" -type d -exec rm -rf {} +

echo "==> [3/6] Stage backend/app + ios_server.py"
rm -rf "$RES_DIR/backend"
mkdir -p "$RES_DIR/backend"
cp -R "$ROOT/backend/app" "$RES_DIR/backend/app"
cp "$IOS_DIR/python/ios_server.py" "$RES_DIR/backend/ios_server.py"
rm -rf "$RES_DIR/backend/app/pipeline" "$RES_DIR/backend/app/local_inference.py" "$RES_DIR/backend/app/api/local_model.py"
find "$RES_DIR/backend" -name "__pycache__" -type d -exec rm -rf {} +

echo "==> [4/6] Stage frontend webapp + build.json"
rm -rf "$RES_DIR/webapp"
cp -R "$ROOT/frontend" "$RES_DIR/webapp"
rm -rf "$RES_DIR/webapp/tests"
GIT_HEAD="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
BUILT_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf '{"version":"%s","commit":"%s","builtAt":"%s","platform":"ios"}\n' "$VERSION" "$GIT_HEAD" "$BUILT_AT" > "$RES_DIR/webapp/build.json"

echo "==> [5/6] Stage offline dictionary (if present)"
rm -rf "$RES_DIR/dict"
mkdir -p "$RES_DIR/dict"
if [ -f "$ROOT/backend/data/dict.db" ]; then
  python3 -c "import sqlite3,sys; s=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" \
    "$ROOT/backend/data/dict.db" "$RES_DIR/dict/dict.db"
else
  touch "$RES_DIR/dict/.placeholder"
fi

echo "==> [6/6] Generate Assets.xcassets (AppIcon + BrandLogo)"
ASSETS="$RES_DIR/Assets.xcassets"
rm -rf "$ASSETS"
mkdir -p "$ASSETS/AppIcon.appiconset" "$ASSETS/BrandLogo.imageset"
LOGO_SRC="$ROOT/frontend/assets/brand/new-logo-original.png"

cat > "$ASSETS/Contents.json" <<'EOF'
{ "info": { "author": "xcode", "version": 1 } }
EOF

cp "$LOGO_SRC" "$ASSETS/BrandLogo.imageset/brand_logo.png"
cat > "$ASSETS/BrandLogo.imageset/Contents.json" <<'EOF'
{
  "images": [{ "filename": "brand_logo.png", "idiom": "universal" }],
  "info": { "author": "xcode", "version": 1 }
}
EOF

# Generate 1024x1024 single-size iOS AppIcon (Xcode 14+ standard)
if command -v sips >/dev/null 2>&1; then
  sips -z 1024 1024 "$LOGO_SRC" --out "$ASSETS/AppIcon.appiconset/icon-1024.png" >/dev/null
else
  cp "$LOGO_SRC" "$ASSETS/AppIcon.appiconset/icon-1024.png"
fi
cat > "$ASSETS/AppIcon.appiconset/Contents.json" <<'EOF'
{
  "images": [{ "filename": "icon-1024.png", "idiom": "universal", "platform": "ios", "size": "1024x1024" }],
  "info": { "author": "xcode", "version": 1 }
}
EOF

echo "✓ iOS resources staged successfully in $BUILD_DIR"
