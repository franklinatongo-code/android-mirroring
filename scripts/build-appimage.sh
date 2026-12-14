#!/usr/bin/env bash
# Build the single-file Android Mirror AppImage from the sendable folder.
#
# Usage:
#   APPIMAGETOOL=/path/to/appimagetool scripts/build-appimage.sh
#   scripts/build-appimage.sh [BUNDLE_DIR] [OUTPUT_APPIMAGE]
#
# The resulting file is self-contained: scrcpy, adb, portable Python, the
# companion APK and the frame artwork all live inside the AppImage.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUNDLE_DIR="${1:-${REPO_DIR}/../full sendable offline launch}"
OUTPUT="${2:-${REPO_DIR}/../Android-Mirror-x86_64.AppImage}"
APPIMAGETOOL="${APPIMAGETOOL:-appimagetool}"

if [[ ! -x "${BUNDLE_DIR}/run.sh" ]]; then
    echo "error: sendable bundle not found at ${BUNDLE_DIR}" >&2
    exit 1
fi
if ! command -v "${APPIMAGETOOL}" >/dev/null 2>&1; then
    echo "error: appimagetool not found. Set APPIMAGETOOL=/path/to/appimagetool" >&2
    exit 1
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/android-mirror-appimage.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT

APPDIR="${WORK}/Android-Mirror.AppDir"
mkdir -p "${APPDIR}/usr"
cp -a "${BUNDLE_DIR}/." "${APPDIR}/usr/"
rm -rf "${APPDIR}/usr/scrcx/__pycache__"

install -m 755 "${REPO_DIR}/packaging/appimage/AppRun" "${APPDIR}/AppRun"
install -m 644 "${REPO_DIR}/packaging/appimage/android-mirror.desktop" \
    "${APPDIR}/android-mirror.desktop"
install -m 644 "${BUNDLE_DIR}/scrcpy/scrcpy.png" "${APPDIR}/android-mirror.png"
ln -sfn android-mirror.png "${APPDIR}/.DirIcon"

# appimagetool is itself often an AppImage. Extracting it avoids a hard
# dependency on libfuse2 on the build machine; the produced AppImage still
# uses the normal AppImage runtime.
APPIMAGE_EXTRACT_AND_RUN="${APPIMAGE_EXTRACT_AND_RUN:-1}" \
ARCH=x86_64 "${APPIMAGETOOL}" --no-appstream "${APPDIR}" "${OUTPUT}"

chmod +x "${OUTPUT}"
echo
echo "Built: ${OUTPUT}"
ls -lh "${OUTPUT}"
sha256sum "${OUTPUT}"
