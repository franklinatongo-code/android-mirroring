# Android Mirror

A realistic, modern Android phone frame around a live scrcpy mirror. The video and frame are permanently glued as one window — move, resize, or close the frame and the mirror goes with it.

## Download — ready to run (offline)

Grab the self-contained **Full Offline Edition** from the [Releases page](https://github.com/franklinatongo-code/android-mirroring/releases/latest):

- `full-sendable-offline-launch.zip` (81 MB)
- `full-sendable-offline-launch.tar.gz` (59 MB)

It bundles scrcpy 5.0.1, adb, a portable Python 3.12 with Tkinter/Pillow/python-xlib, and the frame artwork. Extract it, run `./install.sh`, then click **Android Mirror** — nothing is downloaded or installed at runtime. 64-bit Linux (X11 or Wayland/XWayland).

The source install below is only needed if you want to modify the code.

## Screenshots

| Overview | Close-up (corners & camera) |
|----------|----------------------------|
| ![Overview](docs/screenshots/frame-overview.png) | ![Close-up](docs/screenshots/frame-closeup.png) |

| Dragging the window | App menu entry |
|---------------------|----------------|
| ![Drag](docs/screenshots/frame-drag.png) | ![Menu](docs/screenshots/frame-menu.png) |

## Features

- **Modern AVD-style frame** — Pixel 9 (default), Pixel 8, or Pixel 3a art with thin bezels, rounded screen corners, and punch-hole camera
- **Perfect alignment** — Screen content fits exactly inside the cut-out (compresses artwork's middle band to match 18.5:9 phone aspect)
- **One window** — Frame and video are X11-reparented; they move, raise, and close together
- **Low latency** — Uses the real `scrcpy` binary with software decoding (`--hwdec=disabled`)
- **PC audio** — Phone sound plays on your speakers (AAC → FLAC → raw fallback, cached per device)
- **Movable** — Drag anywhere on the frame to reposition
- **Keyboard focus** — Managed window (not override-redirect) so shortcuts like `Alt+H` (Home) work

## Quick Start

```bash
git clone https://github.com/franklinatongo-code/android-mirroring.git
cd android-mirroring
./install.sh
```

Then click **Android Mirror** in your app menu or on your desktop.

### Requirements

- Linux with X11 (works on Wayland via XWayland)
- `adb` in PATH
- Android phone connected via USB with **USB debugging enabled**
- Accept the USB debugging authorization prompt on the phone

First run downloads scrcpy v5.0.1 (~20 MB) automatically.

## Usage

```bash
# Run directly (after install)
./bin/scrcpy-launcher

# With options
./bin/scrcpy-launcher [frame] [height] [serial]
./bin/scrcpy-launcher pixel_8 900
./bin/scrcpy-launcher pixel_3a 80% SERIAL123
```

**Frames:** `pixel_9` (default), `pixel_8`, `pixel_3a`  
**Height:** pixels (e.g., `900`) or percentage of screen height (e.g., `90%`)

### Keyboard Shortcuts (when window focused)

- `Alt+H` — Home
- `Alt+B` — Back
- `Alt+R` — Recents
- `Ctrl+Q` / `Escape` — Close window

### Mouse

- Click/tap on screen → taps phone
- Drag on screen → swipes phone
- Drag on frame border → moves entire window

## How It Works

1. **Launcher** (`bin/scrcpy-launcher`) ensures scrcpy is downloaded, finds the device, and invokes the Python viewer.
2. **Viewer** (`scrcx/phone.py`) loads the frame art, creates a shaped Tk window, and launches `scrcpy-real` with `--window-borderless` and exact screen dimensions.
3. **Reparenting** — The scrcpy X11 window is reparented into a container inside the Tk frame using `XReparentWindow`, then forced to `(0,0)` with repeated geometry enforcement (SDL3 repositions after reparent).
4. **Shaping** — The frame window gets a bounding/input shape matching the phone silhouette. A second shaped overlay draws rounded screen corners and the camera cutout *above* the video.
5. **Audio** — Tries AAC (OMX.google.aac.encoder) first, falls back to FLAC, then raw, then no-audio; winner cached in `~/.local/state/scrcx/audio-<serial>.json`.

## Project Structure

```
android-mirror/
├── bin/
│   ├── scrcpy-launcher      # Main entry point (downloads scrcpy, runs viewer)
│   └── install.sh           # Creates desktop entry + desktop shortcut
├── frames/
│   ├── pixel_9/             # Default modern frame (back.webp, mask.webp, layout)
│   ├── pixel_8/             # Alternate modern frame
│   └── pixel_3a/            # Legacy 18.5:9 frame
├── scrcx/
│   ├── phone.py             # Framed mirror viewer (Tk + Xlib)
│   ├── cli.py               # scrcx CLI (see, tap, app-window, etc.)
│   └── ...                  # Other scrcx modules
├── install.sh               # Installer (run this)
└── README.md
```

## Frame Art Credits

- Pixel 8/9 artwork extracted from Android Studio AVD device definitions
- Licensed under the Android Open Source Project (Apache 2.0)
- See `frames/README.md` for details

## Troubleshooting

**Window invisible / not in app menu**  
Run `update-desktop-database ~/.local/share/applications` and log out/in.

**Keyboard shortcuts don't work**  
Click the frame first to focus it. The window uses `_NET_WM_WINDOW_TYPE_NORMAL` with Motif hints to remove decorations while keeping focus ability.

**Green/corrupt video**  
Hardware decoding is disabled (`--hwdec=disabled`). If you modified flags, ensure this stays off.

**Audio not playing**  
Check `pactl list sink-inputs` for `application.name = "scrcpy"`. Try `./bin/scrcpy-launcher pixel_9 900 --no-audio` to test video only.

**Device unauthorized**  
Reconnect USB, enable USB debugging on phone, accept the RSA fingerprint prompt.

## License

MIT — Frame art is Apache 2.0 (AOSP). scrcpy is Apache 2.0 (Genymobile).