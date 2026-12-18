# Android Mirror

<p align="center">
  <img src="docs/banner-light.svg#gh-light-mode-only" alt="scrcx banner" width="100%" height="auto"/>
  <img src="docs/banner-dark.svg#gh-dark-mode-only" alt="scrcx banner (dark)" width="100%" height="auto"/>
</p>

<p align="center">
  <b>A realistic, modern phone frame around a live scrcpy mirror — frame + video glued as one movable, resizable window.</b>
</p>

<p align="center">
  <a href="https://github.com/franklinatongo-code/android-mirroring/releases/latest"><img src="https://img.shields.io/github/release/franklinatongo-code/android-mirroring.svg?label=Latest%20Release&color=0969da"/></a>
  <a href="https://github.com/franklinatongo-code/android-mirroring/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-green"/></a>
  <img src="https://img.shields.io/badge/Linux-supported-0969da"/>
  <img src="https://img.shields.io/badge/Wayland%2FX11-supported-0969da"/>
  <img src="https://img.shields.io/badge/Offline-ready-8250df"/>
  <img src="https://img.shields.io/badge/Python-3.8+-blue"/>
</p>

<p align="center">
  <a href="#watch-it">Watch demo</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="#mirrorlink-pictures--notifications">MirrorLink</a> ·
  <a href="#manual">Manual</a>
</p>

---

## Watch it

<p align="center">
  <img src="docs/demo-preview.gif" alt="Android Mirror demo" width="720"/>
</p>

**[Full demo screencast](docs/demo.mp4)** (110 s): mirror launch, drag & drop sharing into apps, PC picture → phone clipboard, and **clicking a phone notification to open that exact item inside the mirror**.

---

## Download — ready to run (offline)

**Easiest:** download the single-file **AppImage**, allow it to run, and double-click it. The first launch installs the app to `~/.local/share/android-mirror` (about 180 MB) and adds an **Android Mirror** menu/desktop icon. Nothing is downloaded at runtime, and you can delete the AppImage afterward.

| Format | Size | Checksum |
|--------|------|----------|
| `Android-Mirror-x86_64.AppImage` | ~76 MB | `09ab44fc…` |
| `full-sendable-offline-launch.zip` | ~103 MB | `6cc81d83…` |
| `full-sendable-offline-launch.tar.gz` | ~80 MB | `9784e319…` |

Get it from the **[Releases page](https://github.com/franklinatongo-code/android-mirroring/releases/latest)**.

Every format bundles scrcpy 5.0.1, adb, a portable Python 3.12 with Tkinter/Pillow/python-xlib, and the frame artwork. The AppImage installs itself in one click; the archives are portable folders for advanced users. 64-bit Linux (X11 or Wayland/XWayland).

---

## Features

| | |
|---|---|
| 🖼️ **Modern phone frame** | Pixel 9 (default), Pixel 8, or Pixel 3a art with thin bezels, rounded screen corners, punch-hole camera |
| 🔗 **Frame + video = one window** | X11-reparented so dragging never leaves video behind |
| 📱 **Flex display** | Widen the window → Android reflows to tablet proportions |
| 🔊 **PC audio** | AAC → FLAC → raw fallback, cached per device |
| 🖱️ **Drag & drop sharing** | Drop a photo/video/document onto the mirror → shared into the app open on the phone |
| 🖼️ **PC picture → phone clipboard** | Copy an image on the PC, paste it inside any app on the mirror |
| 📢 **Phone notifications on PC** | Every app's notifications as native desktop alerts — click the notification itself (or **Open**) to open that exact video, chat or mail in that app's mirror window; **Dismiss** clears both sides |
| ⌨️ **Keyboard focus** | Managed window — shortcuts like `Alt+H` (Home) just work |
| 🔒 **Fully offline** | No internet or cloud; optional local Wi-Fi fallback reconnects the mirror and notifications if USB is unplugged |

---

## Quick start

### One-click AppImage (recommended)

1. Download `Android-Mirror-x86_64.AppImage`.
2. If double-click does not run it: right-click → **Properties** → **Permissions** → **Allow executing file as program**.
3. Double-click it. The first launch adds the **Android Mirror** icon and opens the mirror.

No terminal, extraction, `adb` setup, or Python install is needed. If the phone is not ready, the app shows the four steps to enable USB debugging and a **Try again** button.

### From source

```bash
# Clone
git clone https://github.com/franklinatongo-code/android-mirroring.git
cd android-mirroring

# Install desktop icons
./install.sh

# Then click "Android Mirror" — or run from terminal:
./bin/scrcpy-launcher
```

**Requirements:** Linux with X11 (Wayland via XWayland), an Android phone, and USB debugging enabled. The AppImage and offline archives bundle adb, scrcpy and Python; a source checkout needs `adb` in PATH. Accept the authorization prompt on the phone. After the first wired launch, the saved Wi-Fi fallback can reconnect without the cable.

**Wireless fallback:** while the phone is on USB, the launcher quietly prepares a local Wi-Fi ADB connection and remembers the phone's address. If the cable is pulled, notifications switch to Wi-Fi and the mirror reopens there. This is local-network only — no internet or cloud. Opt out with `--no-auto-wifi`.

**Options:**
```
./bin/scrcpy-launcher pixel_8 900
./bin/scrcpy-launcher pixel_3a 80% SERIAL123
./bin/scrcpy-launcher --app yt          # YouTube in its own window
./bin/scrcpy-launcher --no-link         # disable MirrorLink bridge for this run
./bin/scrcpy-launcher --no-auto-wifi    # keep the session USB-only
```

---

## MirrorLink — pictures & notifications

A small companion app (**MirrorLink**, bundled at `companion/mirrorlink.apk`) adds two things on top of the mirror:

### 📷 PC clipboard pictures → phone
Copy any image on the PC (`Ctrl+C` in a browser, screenshot tool, …) — or copy a picture **file** in Files/Nautilus. On the mirrored phone, long-press a text field and **Paste** — the image is there. Text clipboard is still handled by scrcpy and is untouched.

### 📢 Phone notifications → desktop
Every notification from every app appears on the PC. Clicking the notification
itself — or **Open** — opens the app on the mirror display **at that
notification's item**: the YouTube video, the chat, the email, the order — not
just the app's home screen. With several app windows open (for example YouTube
and WhatsApp), it uses the window already showing that app instead of the first
one. Chat apps show **Open chat**; everything else shows **Open**.

| Action | What happens |
|--------|--------------|
| **Click notification / Open / Open chat** | The notifying app is brought up in its own mirror window, then its own notification intent is delivered, so Android opens the exact item. Chat apps confirm with **"Now in chat with …"**; other apps with **"Opened <app> in the mirror"**. |
| **Dismiss** | Clears the notification on the phone and on the PC. |

**No per-app setup.** Android normally blocks an app in the background from
starting an activity from its notification. MirrorLink pre-opens the notifying
app on the mirror display, waits until it is visible, then sends the
notification's own `PendingIntent` with `setLaunchDisplayId`. That is the same
trick that makes iPhone Mirroring feel native, and it works for any app with a
normal notification intent. If the mirror is off, the app opens on the phone
and the toast tells you so.

**Nothing to install by hand:** the launcher installs the bundled app automatically
the first time it finds a phone without it, grants notification access, and
starts the bridge. The APK lives at `companion/mirrorlink.apk`. If you prefer to
install it ahead of time:

```bash
scripts/install-companion.sh
```

Then just launch the mirror — the PC bridge starts automatically whenever the app is installed. Manual control:

```bash
./bin/scrcx link status   # connected? which mirror display?
./bin/scrcx link test     # test picture + test notification
./bin/scrcx link stop
```

Full guide: **[docs/COMPANION-LINK.md](docs/COMPANION-LINK.md)** — permissions, troubleshooting, auto-paste, security notes.

---

## Screenshots

<p align="center">
  <a href="docs/screenshots/frame-overview.png"><img src="docs/screenshots/frame-overview.png" alt="Overview" width="320"/></a>
  <a href="docs/screenshots/frame-closeup.png"><img src="docs/screenshots/frame-closeup.png" alt="Close-up" width="320"/></a>
</p>

<p align="center">
  <a href="docs/screenshots/frame-drag.png"><img src="docs/screenshots/frame-drag.png" alt="Dragging" width="320"/></a>
  <a href="docs/screenshots/frame-menu.png"><img src="docs/screenshots/frame-menu.png" alt="App menu" width="320"/></a>
</p>

---

## Project structure

```
android-mirroring/
├── bin/                         # scrcpy-launcher, scrcx CLI entry point
├── companion/                   # MirrorLink Android APK (bundled)
├── docs/                        # banners, demo gif/mp4, screenshots
├── scripts/                     # install-companion.sh, run-companion.sh
├── scrcx/                       # Python modules (phone, dnd, companion, cli, …)
├── frames/                      # Pixel 9 / 8 / 3a frame artwork
├── tests/                       # e2e video tests
├── vendor/                      # scrcpy-server
├── README.md                    # this file
├── MANUAL.md                    # full user manual
├── COMPANION-LINK.md            # MirrorLink pictures + notifications guide
├── install.sh                   # creates desktop entries + icons
└── LICENSE                      # MIT
```

---

## Manual

For the complete command reference (`scrcx see/tap/text/clip`, sessions, rewind, audio, camera, HID, …), see **[MANUAL.md](MANUAL.md)**.

---

## License

MIT — Frame art is Apache 2.0 (AOSP). scrcpy is Apache 2.0 (Genymobile).
