#!/bin/bash

set -euo pipefail
shopt -s nullglob

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_NAME="CryptET Trader"
OUTPUT_ZIP="$ROOT/dist/$APP_NAME-macOS-arm64.zip"
OUTPUT_DMG="$ROOT/dist/$APP_NAME.dmg"
OUTPUT_CHECKSUMS="$ROOT/dist/SHA256SUMS"
PY_LOCK="$ROOT/macos/embedded-python.lock"
STAGE="$(mktemp -d /private/tmp/cryptet-trader-build.XXXXXX)"
trap 'rm -rf "$STAGE"' EXIT
APP="$STAGE/$APP_NAME.app"
DMG_ROOT="$STAGE/dmg-root"
SWIFT_BUILD="$ROOT/build/swift"
ICON_WORK="$STAGE/icon"
PY_SRC="/Library/Frameworks/Python.framework/Versions/3.14"
PY_BUILD_EXE="$PY_SRC/bin/python3"
PY_FRAMEWORK="$APP/Contents/Frameworks/Python.framework"
PY_DST="$PY_FRAMEWORK/Versions/3.14"
PY_STDLIB="$PY_DST/lib/python3.14"
SITE_SRC="$PY_SRC/lib/python3.14/site-packages"
SITE_DST="$PY_STDLIB/site-packages"
PY_EXE="$PY_DST/Resources/Python.app/Contents/MacOS/Python"
BACKEND="$APP/Contents/Resources/backend"

clear_bundle_metadata() {
    local bundle="$1"
    xattr -d com.apple.FinderInfo "$bundle" 2>/dev/null || true
    xattr -d 'com.apple.fileprovider.fpfs#P' "$bundle" 2>/dev/null || true
}

if [[ "$(uname -m)" != "arm64" ]]; then
    echo "This local build currently supports Apple Silicon (arm64) only." >&2
    exit 1
fi

for required in \
    "$PY_BUILD_EXE" \
    "$PY_LOCK" \
    "$PY_SRC/Python" \
    "$PY_SRC/Resources/Python.app" \
    "$PY_SRC/lib/libssl.3.dylib" \
    "$PY_SRC/lib/libcrypto.3.dylib" \
    "$SITE_SRC/fastapi" \
    "$SITE_SRC/pydantic_core" \
    "$SITE_SRC/certifi/cacert.pem"; do
    if [[ ! -e "$required" ]]; then
        echo "Missing build dependency: $required" >&2
        exit 1
    fi
done

echo "[1/10] Verifying locked embedded Python dependencies"
"$PY_BUILD_EXE" - "$PY_LOCK" <<'PY'
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import platform
import sys

lock_path = Path(sys.argv[1])
locked = {}
errors = []

for line_number, raw_line in enumerate(lock_path.read_text(encoding="utf-8").splitlines(), 1):
    line = raw_line.strip()
    if not line or line.startswith("#"):
        continue
    if line.count("==") != 1:
        errors.append(f"{lock_path}:{line_number}: expected name==version")
        continue
    name, expected = (part.strip() for part in line.split("==", 1))
    if not name or not expected:
        errors.append(f"{lock_path}:{line_number}: empty name or version")
        continue
    normalized = name.lower().replace("_", "-")
    if normalized in locked:
        errors.append(f"{lock_path}:{line_number}: duplicate distribution {name}")
        continue
    locked[normalized] = expected

if "python" not in locked:
    errors.append(f"{lock_path}: missing python version")

for name, expected in locked.items():
    if name == "python":
        actual = platform.python_version()
    else:
        try:
            actual = version(name)
        except PackageNotFoundError:
            errors.append(f"{name}: not installed (locked {expected})")
            continue
    if actual != expected:
        errors.append(f"{name}: installed {actual}, locked {expected}")

if errors:
    print("Embedded Python lock check failed:", file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    raise SystemExit(1)

print(f"Verified Python {locked['python']} and {len(locked) - 1} locked distributions")
PY

echo "[2/10] Building native Swift launcher"
mkdir -p "$ROOT/build" "$ROOT/dist"
swift build \
    --disable-sandbox \
    --package-path "$ROOT/macos" \
    --scratch-path "$SWIFT_BUILD" \
    --configuration release \
    --arch arm64

SWIFT_BIN="$SWIFT_BUILD/arm64-apple-macosx/release/CryptETTrader"
if [[ ! -x "$SWIFT_BIN" ]]; then
    echo "Swift executable was not produced at $SWIFT_BIN" >&2
    exit 1
fi

echo "[3/10] Creating application bundle"
rm -rf "$APP"
mkdir -p \
    "$APP/Contents/MacOS" \
    "$APP/Contents/Resources" \
    "$APP/Contents/Frameworks" \
    "$BACKEND" \
    "$STAGE"
cp -p "$SWIFT_BIN" "$APP/Contents/MacOS/CryptETTrader"
cp -p "$ROOT/macos/Info.plist" "$APP/Contents/Info.plist"
cp -p "$PY_LOCK" "$APP/Contents/Resources/embedded-python.lock"
printf 'APPL????' > "$APP/Contents/PkgInfo"

rsync -a --exclude='__pycache__' --exclude='*.pyc' \
    "$ROOT/trading_app" "$BACKEND/"
rsync -a --exclude='__pycache__' --exclude='*.pyc' \
    "$ROOT/web" "$BACKEND/"
cp -p "$ROOT/backend_main.py" "$BACKEND/backend_main.py"

echo "[4/10] Generating application icon"
rm -rf "$ICON_WORK"
ASSET_CATALOG="$ICON_WORK/Assets.xcassets"
ICON_SET="$ASSET_CATALOG/AppIcon.appiconset"
mkdir -p "$ICON_SET"
cp -p "$ROOT/macos/Assets.xcassets/Contents.json" "$ASSET_CATALOG/Contents.json"
cp -p \
    "$ROOT/macos/Assets.xcassets/AppIcon.appiconset/Contents.json" \
    "$ICON_SET/Contents.json"
ICON_MASTER="$ROOT/macos/AppIcon.png"
if [[ ! -f "$ICON_MASTER" ]]; then
    echo "Missing application icon: $ICON_MASTER" >&2
    exit 1
fi

make_icon() {
    local pixels="$1"
    local output="$2"
    sips -z "$pixels" "$pixels" "$ICON_MASTER" --out "$ICON_SET/$output" >/dev/null
}

make_icon 16 icon_16x16.png
make_icon 32 icon_16x16@2x.png
make_icon 32 icon_32x32.png
make_icon 64 icon_32x32@2x.png
make_icon 128 icon_128x128.png
make_icon 256 icon_128x128@2x.png
make_icon 256 icon_256x256.png
make_icon 512 icon_256x256@2x.png
make_icon 512 icon_512x512.png
make_icon 1024 icon_512x512@2x.png
xcrun actool \
    --compile "$APP/Contents/Resources" \
    --platform macosx \
    --minimum-deployment-target 14.0 \
    --app-icon AppIcon \
    --output-partial-info-plist "$ICON_WORK/asset-info.plist" \
    --warnings \
    --notices \
    "$ASSET_CATALOG"

echo "[5/10] Embedding private Python runtime"
mkdir -p "$PY_DST/lib" "$SITE_DST"
cp -p "$PY_SRC/Python" "$PY_DST/Python"
ditto "$PY_SRC/Resources/Python.app" "$PY_DST/Resources/Python.app"
rm -rf "$PY_DST/Resources/Python.app/Contents/_CodeSignature"
cp -p "$PY_SRC/Resources/Info.plist" "$PY_DST/Resources/Info.plist"
ln -s 3.14 "$PY_FRAMEWORK/Versions/Current"
ln -s Versions/Current/Python "$PY_FRAMEWORK/Python"
ln -s Versions/Current/Resources "$PY_FRAMEWORK/Resources"

rsync -a \
    --exclude='site-packages' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='tkinter' \
    --exclude='idlelib' \
    --exclude='turtledemo' \
    --exclude='curses' \
    --exclude='compression/zstd' \
    --exclude='lib-dynload/_tkinter*.so' \
    --exclude='lib-dynload/_curses*.so' \
    --exclude='lib-dynload/_zstd*.so' \
    "$PY_SRC/lib/python3.14/" "$PY_STDLIB/"

cp -p "$PY_SRC/lib/libssl.3.dylib" "$PY_DST/lib/libssl.3.dylib"
cp -p "$PY_SRC/lib/libcrypto.3.dylib" "$PY_DST/lib/libcrypto.3.dylib"

packages=(
    fastapi
    uvicorn
    starlette
    pydantic
    pydantic_core
    anyio
    typing_inspection
    annotated_types
    annotated_doc
    click
    h11
    idna
    sniffio
    certifi
    websockets
)
metadata_patterns=(
    fastapi
    uvicorn
    starlette
    pydantic
    pydantic_core
    anyio
    typing_inspection
    annotated_types
    annotated_doc
    click
    h11
    idna
    sniffio
    certifi
    typing_extensions
    websockets
)

for package in "${packages[@]}"; do
    if [[ ! -e "$SITE_SRC/$package" ]]; then
        echo "Missing Python package: $package" >&2
        exit 1
    fi
    ditto "$SITE_SRC/$package" "$SITE_DST/$package"
done
cp -p "$SITE_SRC/typing_extensions.py" "$SITE_DST/typing_extensions.py"

for pattern in "${metadata_patterns[@]}"; do
    matches=("$SITE_SRC"/"$pattern"-*.dist-info)
    if [[ ${#matches[@]} -eq 0 ]]; then
        echo "Missing package metadata: $pattern" >&2
        exit 1
    fi
    for metadata in "${matches[@]}"; do
        ditto "$metadata" "$SITE_DST/$(basename "$metadata")"
    done
done

find "$SITE_DST" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$SITE_DST" -type f -name '*.pyc' -delete

echo "[6/10] Relinking embedded libraries"
SSL_SO=("$PY_STDLIB"/lib-dynload/_ssl*.so)
HASH_SO=("$PY_STDLIB"/lib-dynload/_hashlib*.so)
if [[ ${#SSL_SO[@]} -ne 1 || ${#HASH_SO[@]} -ne 1 ]]; then
    echo "Could not identify embedded SSL extension modules" >&2
    exit 1
fi

install_name_tool -change \
    "$PY_SRC/Python" \
    '@executable_path/../../../../Python' \
    "$PY_EXE"
install_name_tool -change \
    "$PY_SRC/lib/libssl.3.dylib" \
    '@loader_path/../../libssl.3.dylib' \
    "${SSL_SO[0]}"
install_name_tool -change \
    "$PY_SRC/lib/libcrypto.3.dylib" \
    '@loader_path/../../libcrypto.3.dylib' \
    "${SSL_SO[0]}"
install_name_tool -change \
    "$PY_SRC/lib/libcrypto.3.dylib" \
    '@loader_path/../../libcrypto.3.dylib' \
    "${HASH_SO[0]}"
install_name_tool -change \
    "$PY_SRC/lib/libcrypto.3.dylib" \
    '@loader_path/libcrypto.3.dylib' \
    "$PY_DST/lib/libssl.3.dylib"
install_name_tool -id '@rpath/libssl.3.dylib' "$PY_DST/lib/libssl.3.dylib"
install_name_tool -id '@rpath/libcrypto.3.dylib' "$PY_DST/lib/libcrypto.3.dylib"

echo "[7/10] Signing the embedded runtime (ad-hoc)"
xattr -cr "$APP"
while IFS= read -r -d '' binary; do
    codesign --force --sign - --timestamp=none "$binary" 2>/dev/null
done < <(find "$PY_DST" -type f \( -name '*.so' -o -name '*.dylib' \) -print0)
codesign --force --sign - --timestamp=none "$PY_DST/Python" 2>/dev/null
clear_bundle_metadata "$PY_DST/Resources/Python.app"
codesign --force --deep --sign - --timestamp=none "$PY_DST/Resources/Python.app" 2>/dev/null
clear_bundle_metadata "$PY_FRAMEWORK"
codesign --force --deep --sign - --timestamp=none "$PY_FRAMEWORK" 2>/dev/null

echo "[8/10] Verifying the private runtime"
mkdir -p "$STAGE/runtime-data"
(
    cd "$BACKEND"
    env \
        PYTHONHOME="$PY_DST" \
        PYTHONPATH="$BACKEND:$SITE_DST" \
        PYTHONNOUSERSITE=1 \
        PYTHONDONTWRITEBYTECODE=1 \
        PYTHONUTF8=1 \
        SSL_CERT_FILE="$SITE_DST/certifi/cacert.pem" \
        CRYPTET_TERMINAL_DATA_DIR="$STAGE/runtime-data" \
        "$PY_EXE" -c \
        'import asyncio, fastapi, h11, pydantic, ssl, uvicorn, websockets; from trading_app.api import create_app; assert create_app(session_token="x" * 64)'
)

if otool -L "$PY_EXE" | grep -Fq "$PY_SRC/Python"; then
    echo "Embedded Python still links to the machine-wide framework" >&2
    exit 1
fi
if otool -L "${SSL_SO[0]}" | grep -Fq "$PY_SRC/lib/"; then
    echo "Embedded SSL still links to machine-wide libraries" >&2
    exit 1
fi

echo "[9/10] Signing, validating and archiving application (ad-hoc)"
clear_bundle_metadata "$APP"
codesign --force --deep --sign - --timestamp=none "$APP" 2>/dev/null

plutil -lint "$APP/Contents/Info.plist"
codesign --verify --deep --strict --verbose=2 "$APP"
test "$(plutil -extract CFBundlePackageType raw "$APP/Contents/Info.plist")" = "APPL"
test "$(plutil -extract CFBundleIdentifier raw "$APP/Contents/Info.plist")" = "com.cryptet.trader"

ZIP_TMP="$STAGE/$APP_NAME-macOS-arm64.zip"
ditto -c -k --keepParent --norsrc --noextattr --noqtn --noacl \
    "$APP" "$ZIP_TMP"
unzip -tq "$ZIP_TMP"
mv -f "$ZIP_TMP" "$OUTPUT_ZIP"

echo "[10/10] Creating and verifying disk image"
mkdir -p "$DMG_ROOT"
# Rehydrate the exact app that was just validated and archived. Copying an
# already signed bundle with ditto can be denied by macOS provenance controls
# for individual files; extraction also guarantees ZIP and DMG contain the
# same application bytes.
ditto -x -k "$OUTPUT_ZIP" "$DMG_ROOT"
ln -s /Applications "$DMG_ROOT/Applications"

DMG_TMP="$STAGE/$APP_NAME.dmg"
hdiutil create \
    -quiet \
    -ov \
    -fs HFS+ \
    -format UDZO \
    -imagekey zlib-level=9 \
    -volname "$APP_NAME" \
    -srcfolder "$DMG_ROOT" \
    "$DMG_TMP"
hdiutil verify "$DMG_TMP"
mv -f "$DMG_TMP" "$OUTPUT_DMG"

(
    cd "$ROOT/dist"
    shasum -a 256 "$(basename "$OUTPUT_DMG")" "$(basename "$OUTPUT_ZIP")"
) > "$STAGE/SHA256SUMS"
mv -f "$STAGE/SHA256SUMS" "$OUTPUT_CHECKSUMS"

SIZE="$(du -sh "$APP" | awk '{print $1}')"
echo
echo "Built application size: $SIZE"
echo "Verified disk image: $OUTPUT_DMG"
echo "Verified ZIP archive: $OUTPUT_ZIP"
echo "SHA-256 manifest: $OUTPUT_CHECKSUMS"
echo "Signing: ad-hoc only; artifacts are not Developer ID signed or notarized."
