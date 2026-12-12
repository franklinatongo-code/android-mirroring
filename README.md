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

**[Full demo screencast](docs/demo.mp4)** (110 s): mirror launch, drag & drop sharing into apps, PC picture → phone clipboard, and MirrorLink notifications with **Open chat** / **Dismiss**.

---

## Download — ready to run (offline)

Grab the self-contained **Full Offline Edition**. Nothing is downloaded or installed at runtime:

| Format | Size | Checksum |
|--------|------|----------|
| `full-sendable-offline-launch.zip` | ~102 MB | `61d91b14…` |
| `full-sendable-offline-launch.tar.gz` | ~79 MB | `02fce207…` |

Get it from the **[Releases page](https://github.com/franklinatongo-code/android-mirroring/releases/latest)**.

It bundles scrcpy 5.0.1, adb, a portable Python 3.12 with Tkinter/Pillow/python-xlib, and the frame artwork. Extract it, run `./install.sh`, then click **Android Mirror** — nothing is downloaded or installed at runtime. 64-bit Linux (X11 or Wayland/XWayland).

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
| 📢 **Phone notifications on PC** | Native desktop notifications with **Open chat** and **Dismiss** |
| ⌨️ **Keyboard focus** | Managed window — shortcuts like `Alt+H` (Home) just work |
| 🔒 **Fully offline** | USB/localhost only; no network or cloud |

---

## Quick start

```bash
# Clone
git clone https://github.com/franklinatongo-code/android-mirroring.git
cd android-mirroring

# Install desktop icons
./install.sh

# Then click "Android Mirror" — or run from terminal:
./bin/scrcpy-launcher
```

**Requirements:** Linux with X11 (Wayland via XWayland), `adb` in PATH, Android phone connected via USB with USB debugging enabled, and accept the authorization prompt on the phone.

**Options:**
```
./bin/scrcpy-launcher pixel_8 900
./bin/scrcpy-launcher pixel_3a 80% SERIAL123
./bin/scrcpy-launcher --app yt          # YouTube in its own window
./bin/scrcpy-launcher --no-link         # disable MirrorLink bridge for this run
```

---

## MirrorLink — pictures & notifications

A small companion app (**MirrorLink**, bundled at `companion/mirrorlink.apk`) adds two things on top of the mirror:

### 📷 PC clipboard pictures → phone
Copy any image on the PC (`Ctrl+C` in a browser, screenshot tool, …). On the mirrored phone, long-press a text field and **Paste** — the image is there. Text clipboard is still handled by scrcpy and is untouched.

### 📢 Phone notifications → desktop
Every phone notification appears on the PC with two buttons:

| Action | What happens |
|--------|--------------|
| **Open chat** | Opens that conversation on the mirror display → toast reads **"Now in chat with …"** |
| **Dismiss** | Also clears the notification on the phone |

Install once (phone connected, USB debugging on):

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
