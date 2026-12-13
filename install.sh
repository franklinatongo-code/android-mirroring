#!/usr/bin/env bash
# Android Mirror Installer
# Run this after cloning the repo to install the desktop entry

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAUNCHER="${REPO_DIR}/bin/scrcpy-launcher"
DESKTOP_FILE="${HOME}/.local/share/applications/android-mirror.desktop"
DESKTOP_DIR="${HOME}/.local/share/applications"
ICON_NAME="phone"

log_info() { echo -e "\033[0;32m[info]\033[0m $*"; }
log_err() { echo -e "\033[0;31m[err]\033[0m $*"; }

chmod +x "${LAUNCHER}"
chmod +x "${REPO_DIR}/scripts/install-companion.sh" \
         "${REPO_DIR}/scripts/run-companion.sh" 2>/dev/null || true

mkdir -p "${DESKTOP_DIR}"

cat > "${DESKTOP_FILE}" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Android Mirror
Comment=Open the framed live Android phone mirror
Exec=${LAUNCHER}
Path=${REPO_DIR}
Icon=${ICON_NAME}
Terminal=false
Categories=AudioVideo;Utility;
StartupNotify=true
StartupWMClass=scrcx
EOF

log_info "Installed desktop entry to ${DESKTOP_FILE}"

# Also create a symlink on Desktop for easy access
DESKTOP_LINK="${HOME}/Desktop/Android Mirror.desktop"
if [[ -d "${HOME}/Desktop" ]]; then
    ln -sf "${DESKTOP_FILE}" "${DESKTOP_LINK}"
    gio set "${DESKTOP_LINK}" metadata::trusted true 2>/dev/null || true
    chmod +x "${DESKTOP_LINK}"
    log_info "Created desktop shortcut at ${DESKTOP_LINK}"
fi

# Update desktop database
update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true

log_info "Done! Click 'Android Mirror' in your app menu or desktop."
log_info "First run will download scrcpy (~20 MB)."
log_info "The MirrorLink companion app installs itself on the phone on first launch."
log_info "Requirements: adb in PATH, phone connected via USB with USB debugging enabled."