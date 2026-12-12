#!/usr/bin/env bash
# Install the MirrorLink companion app and grant its permissions over adb.
#
#   scripts/install-companion.sh [path/to/mirrorlink.apk] [--serial SERIAL]
#
# Safe to re-run: it installs over the existing copy and keeps the pairing
# token unless the app data was cleared.
set -euo pipefail

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ROOT="$(cd "${HERE}/.." && pwd)"

PKG="com.franklin.mirrorlink"
LISTENER="${PKG}/${PKG}.MirrorNotificationListener"
ACCESSIBILITY="${PKG}/${PKG}.PasteAccessibilityService"

say()  { printf '\033[0;32m[companion]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[companion]\033[0m %s\n' "$*"; }

APK=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --serial) export ANDROID_SERIAL="${2:?--serial needs a value}"; shift 2 ;;
        -h|--help)
            sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *) APK="$1"; shift ;;
    esac
done

if [[ -z "${APK}" ]]; then
    for candidate in \
        "${ROOT}/companion/mirrorlink.apk" \
        "${ROOT}/mirrorlink.apk" \
        "${HERE}/mirrorlink.apk"; do
        if [[ -f "${candidate}" ]]; then
            APK="${candidate}"
            break
        fi
    done
fi
if [[ -z "${APK}" || ! -f "${APK}" ]]; then
    warn "MirrorLink APK not found."
    warn "Put it at companion/mirrorlink.apk or pass the path explicitly."
    exit 1
fi

ADB=""
for candidate in \
    "${ROOT}/scrcpy/adb" \
    "${ROOT}/scrcpy-bin/adb"; do
    if [[ -x "${candidate}" ]]; then
        ADB="${candidate}"
        break
    fi
done
if [[ -z "${ADB}" ]]; then
    ADB="$(command -v adb || true)"
fi
if [[ -z "${ADB}" ]]; then
    warn "adb not found (looked in scrcpy/, scrcpy-bin/ and PATH)."
    exit 1
fi

state="$("${ADB}" get-state 2>/dev/null || true)"
if [[ "${state}" != "device" ]]; then
    warn "No authorized phone. Connect USB, enable USB debugging and accept the prompt."
    exit 1
fi

say "Installing $(basename "${APK}") ..."
"${ADB}" install -r "${APK}" >/dev/null

say "Granting notification permission ..."
"${ADB}" shell pm grant "${PKG}" android.permission.POST_NOTIFICATIONS >/dev/null 2>&1 || true

# Notification listener. Prefer the official command (appends on Android 11+),
# then fall back to editing the secure setting for older releases.
say "Enabling notification access ..."
"${ADB}" shell cmd notification allow_listener "${LISTENER}" >/dev/null 2>&1 || true
listeners="$("${ADB}" shell settings get secure enabled_notification_listeners 2>/dev/null | tr -d '\r')"
if [[ "${listeners}" != *"${LISTENER}"* ]]; then
    if [[ -z "${listeners}" || "${listeners}" == "null" ]]; then
        listeners="${LISTENER}"
    else
        listeners="${listeners}:${LISTENER}"
    fi
    "${ADB}" shell settings put secure enabled_notification_listeners "${listeners}" >/dev/null 2>&1 || true
fi

# Accessibility is optional; it lets the bridge paste automatically.
say "Enabling the optional auto-paste service ..."
services="$("${ADB}" shell settings get secure enabled_accessibility_services 2>/dev/null | tr -d '\r')"
if [[ "${services}" != *"${ACCESSIBILITY}"* ]]; then
    if [[ -z "${services}" || "${services}" == "null" ]]; then
        services="${ACCESSIBILITY}"
    else
        services="${services}:${ACCESSIBILITY}"
    fi
    "${ADB}" shell settings put secure enabled_accessibility_services "${services}" >/dev/null 2>&1 || true
fi
"${ADB}" shell settings put secure accessibility_enabled 1 >/dev/null 2>&1 || true

say "Starting MirrorLink ..."
"${ADB}" shell am start -n "${PKG}/.MainActivity" --ez autostart true >/dev/null 2>&1 || true

listeners="$("${ADB}" shell settings get secure enabled_notification_listeners 2>/dev/null | tr -d '\r')"
if [[ "${listeners}" == *"${LISTENER}"* ]]; then
    say "Notification access: enabled."
else
    warn "Notification access could not be set automatically."
    warn "Open MirrorLink on the phone and allow it on the dashboard."
fi

say "Done. Start the PC bridge with:  scripts/run-companion.sh start"
say "Or just launch the mirror:        ./run.sh    (starts it automatically)"
