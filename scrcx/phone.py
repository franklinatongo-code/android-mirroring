"""Framed scrcpy mirror: the real scrcpy window glued inside AVD phone art.

The downloaded scrcpy binary does the mirroring (video + audio on the PC at
full speed).  Its X11 window is reparented into a container inside this Tk
window, so the frame and the video are literally one window: moving, raising,
or closing the frame does the same to the mirror.

Modern Android Studio device art (Pixel 8/9) is 20:9 while this phone is
18.5:9.  Instead of stretching the video, the straight middle band of the
artwork is compressed so the cut-out exactly matches the phone screen.  A
second, shaped child window draws the rounded screen corners and the punch-hole
camera above the video, and lets clicks through to scrcpy.
"""

import json
import os
import queue
import re
import shutil
import signal
import subprocess
import time
import tkinter as tk
import traceback
from tkinter import messagebox

from PIL import Image, ImageChops, ImageTk

try:
    from . import dnd
except ImportError:  # allow running this file directly
    import dnd

STATE = os.path.expanduser("~/.local/state/scrcx")
TMP = "/tmp/opencode"
FRAMES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frames")
DEFAULT_FRAME = "pixel_9"
FALLBACK_ASPECT = 1280.0 / 622.0

AUDIO_TRIES = [
    ("aac", ["--audio-codec=aac", "--audio-encoder=OMX.google.aac.encoder"]),
    ("default", []),
    ("flac", ["--audio-codec=flac", "--audio-encoder=OMX.google.flac.encoder"]),
    ("none", ["--no-audio"]),
]


# ---------------------------------------------------------------- artwork


def _parse_layout(path):
    raw = open(path).read()
    dm = re.search(r"display\s*\{[^}]*?width\s+(\d+)[^}]*?height\s+(\d+)", raw, re.S)
    lm = re.search(r"layouts\s*\{.*?width\s+(\d+).*?height\s+(\d+)", raw, re.S)
    pm = re.search(r"part2\s*\{\s*name\s+device\s*x\s+(\d+)\s*y\s+(\d+)", raw, re.S)
    bm = re.search(r"background\s*\{[^}]*?image\s+([\w.-]+)", raw, re.S)
    fm = re.search(r"foreground\s*\{[^}]*?mask\s+([\w.-]+)", raw, re.S)
    if not (dm and lm and pm):
        raise RuntimeError(f"cannot parse frame layout: {path}")
    return {
        "screen": (int(dm.group(1)), int(dm.group(2))),
        "display_xy": (int(pm.group(1)), int(pm.group(2))),
        "size": (int(lm.group(1)), int(lm.group(2))),
        "bg_image": bm.group(1) if bm else None,
        "fg_image": fm.group(1) if fm else None,
    }


def _pick_art(folder, preferred, candidates):
    for name in ([preferred] if preferred else []) + list(candidates):
        if name and os.path.isfile(os.path.join(folder, name)):
            return name
    return None


def _nine_slice(img, rect, size, edges):
    """Stretch the bezel strips only, keeping the four rounded corners sharp.

    ``rect`` is the screen cut-out in the source image; ``edges`` is the
    target (left, top, right, bottom) bezel thickness.  The corners are
    rescaled as whole quarter-rounds, so widening the frame makes a wider
    tablet without ever squaring the corners.
    """
    w0, h0 = img.size
    x0, y0, x1, y1 = rect
    left, top, right, bottom = edges
    tw, th = size
    out = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    pieces = [
        ((0, 0, x0, y0), (0, 0, left, top)),
        ((x1, 0, w0, y0), (tw - right, 0, tw, top)),
        ((0, y1, x0, h0), (0, th - bottom, left, th)),
        ((x1, y1, w0, h0), (tw - right, th - bottom, tw, th)),
        ((x0, 0, x1, y0), (left, 0, tw - right, top)),
        ((x0, y1, x1, h0), (left, th - bottom, tw - right, th)),
        ((0, y0, x0, y1), (0, top, left, th - bottom)),
        ((x1, y0, w0, y1), (tw - right, top, tw, th - bottom)),
    ]
    for src, dst in pieces:
        dw, dh = dst[2] - dst[0], dst[3] - dst[1]
        if dw <= 0 or dh <= 0:
            continue
        piece = img.crop(src).resize((dw, dh), Image.Resampling.LANCZOS)
        out.alpha_composite(piece, (dst[0], dst[1]))
    return out


class FrameArt:
    def __init__(self, name, height, screen_aspect=FALLBACK_ASPECT, width=None):
        folder = os.path.join(FRAMES_DIR, name)
        if not os.path.isdir(folder):
            raise RuntimeError(f"frame {name!r} not found in {FRAMES_DIR}")
        lay = _parse_layout(os.path.join(folder, "layout"))
        self.name = name
        dw, dh = lay["screen"]
        dx, dy = lay["display_xy"]
        ar_w, ar_h = lay["size"]

        bg_name = _pick_art(folder, lay["bg_image"], ("back.webp", "port_back.webp"))
        if not bg_name:
            raise RuntimeError(f"frame {name!r} has no body image")
        fg_name = _pick_art(folder, lay["fg_image"], ("mask.webp", "rounded_corners.webp"))
        bg = Image.open(os.path.join(folder, bg_name)).convert("RGBA")
        if bg.size != (ar_w, ar_h):
            ar_w, ar_h = bg.size

        # Bezel thickness follows the height; the width then stretches the
        # screen (and the straight bezel strips), never the rounded corners.
        band_ratio = screen_aspect / (dh / dw) if dh and dw else 1.0
        band_ratio = max(0.5, min(1.5, band_ratio))
        natural_h = ar_h - dh + dh * band_ratio
        scale = float(height) / natural_h if natural_h else 1.0

        self.height = max(8, int(round(height)))
        if width is None:
            width = ar_w * scale
        self.width = max(8, int(round(width)))

        left = max(1, round(dx * scale))
        right = max(1, round((ar_w - dx - dw) * scale))
        top = max(1, round(dy * scale))
        bottom = max(1, round((ar_h - dy - dh) * scale))
        if self.width < left + right + 8:
            self.width = left + right + 8
        if self.height < top + bottom + 8:
            self.height = top + bottom + 8

        self.screen_pos = (left, top)
        self.screen_size = (self.width - left - right, self.height - top - bottom)
        self.back = _nine_slice(
            bg, (dx, dy, dx + dw, dy + dh), (self.width, self.height),
            (left, top, right, bottom),
        )

        self.fore = None
        fpath = os.path.join(folder, "port_fore.webp")
        if os.path.isfile(fpath):
            candidate = Image.open(fpath).convert("RGBA")
            if candidate.getchannel("A").getextrema()[1] > 0:
                self.fore = candidate.resize((self.width, self.height), Image.Resampling.LANCZOS)

        self.fg = None
        if fg_name:
            self.fg = Image.open(os.path.join(folder, fg_name)).convert("RGBA").resize(
                self.screen_size, Image.Resampling.LANCZOS
            )
            self._keep_punch_hole_round(folder, fg_name)

        self.rgba = self._compose()
        self._shape = self._make_shape()

    def _keep_punch_hole_round(self, folder, fg_name):
        """The mask is stretched with the screen; redraw the camera hole as a
        circle so it never becomes an oval on a wide tablet frame."""
        src = Image.open(os.path.join(folder, fg_name)).convert("RGBA")
        mask = src.getchannel("A")
        w, h = src.size
        # Punch-hole: opaque blob near the top centre (border arcs live at
        # the sides and top edge, so this window isolates the camera).
        try:
            import numpy as np

            band = np.array(mask)[8:max(9, int(h * 0.18)), int(w * 0.28):int(w * 0.72)]
            ys, xs = np.where(band > 40)
            if len(xs) == 0:
                return
            cx0 = int(w * 0.28) + int(xs.min())
            cx1 = int(w * 0.28) + int(xs.max()) + 1
            cy0 = 8 + int(ys.min())
            cy1 = 8 + int(ys.max()) + 1
        except Exception:
            return
        if cx1 - cx0 < 6 or cy1 - cy0 < 6:
            return

        sw, sh = self.screen_size
        k = sh / h
        d = max(6, int(round((cy1 - cy0) * k)))
        dx = int(round((cx0 + cx1) / 2 * sw / w)) - d // 2
        dy = int(round((cy0 + cy1) / 2 * sh / h)) - d // 2
        # Wipe the stretched oval, then paste the round hole.
        self.fg.paste((0, 0, 0, 0), (
            int(cx0 * sw / w), int(cy0 * sh / h),
            int(cx1 * sw / w) + 1, int(cy1 * sh / h) + 1,
        ))
        hole = src.crop((cx0, cy0, cx1, cy1)).resize((d, d), Image.Resampling.LANCZOS)
        self.fg.alpha_composite(hole, (dx, dy))

    def _compose(self):
        """Body plus mask/camera, with the screen area left transparent."""
        img = self.back.copy()
        if self.fore is not None:
            img.alpha_composite(self.fore, (0, 0))

        sx, sy = self.screen_pos
        sw, sh = self.screen_size
        base = img.crop((sx, sy, sx + sw, sy + sh))
        layer = base.copy()
        keep = base.getchannel("A").copy()
        if self.fg is not None:
            layer.alpha_composite(self.fg)
            keep = ImageChops.lighter(keep, self.fg.getchannel("A"))
        keep = keep.point(lambda a: 255 if a > 0 else 0)

        img.paste((0, 0, 0, 0), (sx, sy, sx + sw, sy + sh))
        img.paste(layer, (sx, sy), keep)
        return img

    def _make_shape(self):
        mask = self.rgba.getchannel("A").point(lambda a: 255 if a > 24 else 0).convert("L")
        sx, sy = self.screen_pos
        sw, sh = self.screen_size
        mask.paste(255, (sx, sy, sx + sw, sy + sh))
        return mask.convert("1", dither=Image.Dither.NONE)

    def image(self):
        """Full frame RGB for the Tk background (screen area is black)."""
        bg = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 255))
        bg.alpha_composite(self.rgba)
        return bg.convert("RGB")

    def shape_mask(self):
        """Whole phone silhouette, including the screen rectangle."""
        return self._shape

    def input_mask(self):
        """Whole silhouette: the child video window handles its own clicks."""
        return self._shape

    def overlay(self):
        """Mask/camera pixels that must be drawn above the video."""
        sx, sy = self.screen_pos
        sw, sh = self.screen_size
        crop = self.rgba.crop((sx, sy, sx + sw, sy + sh))
        alpha = crop.getchannel("A").point(lambda a: 255 if a > 24 else 0)
        bg = Image.new("RGBA", crop.size, (0, 0, 0, 255))
        bg.alpha_composite(crop)
        return bg.convert("RGB"), alpha.convert("1", dither=Image.Dither.NONE)


# ---------------------------------------------------------------- device


def _device_aspect(serial, binary):
    folder = os.path.dirname(os.path.abspath(binary))
    adb = os.path.join(folder, "adb")
    if not os.path.isfile(adb):
        adb = shutil.which("adb") or "adb"
    try:
        res = subprocess.run(
            [adb, "-s", serial, "shell", "wm", "size"],
            capture_output=True, text=True, timeout=5,
        )
        matches = re.findall(r"(?:Override|Physical) size:\s*(\d+)x(\d+)", res.stdout)
        if matches:
            w, h = map(int, matches[-1])
            if w > 0 and h > 0:
                return h / w
    except Exception:
        pass
    return FALLBACK_ASPECT


# ---------------------------------------------------------------- x11


def _window_title(wid):
    from Xlib import display

    d = display.Display()
    try:
        win = d.create_resource_object("window", int(wid))
        name = win.get_wm_name()
        if not name:
            try:
                prop = win.get_full_property(d.intern_atom("_NET_WM_NAME"), 0)
                if prop is not None:
                    name = prop.value
            except Exception:
                pass
        if isinstance(name, bytes):
            name = name.decode("utf-8", "replace")
        return name or ""
    except Exception:
        return ""
    finally:
        d.close()


def _find_window(title, proc=None, timeout=12.0):
    """Find a window by exact title using Xlib (no xdotool dependency)."""
    from Xlib import display

    deadline = time.time() + timeout
    while time.time() < deadline:
        d = display.Display()
        try:
            stack = [d.screen().root]
            while stack:
                win = stack.pop()
                try:
                    if _window_name(win, d) == title:
                        return str(win.id)
                    stack.extend(win.query_tree().children)
                except Exception:
                    continue
        finally:
            d.close()
        if proc is not None and proc.poll() is not None:
            return None
        time.sleep(0.15)
    return None


def _window_name(win, d):
    try:
        name = win.get_wm_name()
    except Exception:
        name = None
    if not name:
        try:
            prop = win.get_full_property(d.intern_atom("_NET_WM_NAME"), 0)
            if prop is not None:
                name = prop.value
        except Exception:
            pass
    if isinstance(name, bytes):
        name = name.decode("utf-8", "replace")
    return name or ""


def _wm_frame_id(widget):
    try:
        return int(widget.wm_frame(), 16)
    except Exception:
        return 0


def _client_id(widget):
    """The WM client window, skipping Tk's inner window and any WM frame."""
    from Xlib import display

    d = display.Display()
    try:
        root_id = d.screen().root.id
        wm_frame = _wm_frame_id(widget)
        win = d.create_resource_object("window", widget.winfo_id())
        while True:
            parent = win.query_tree().parent
            if parent is None or parent.id == root_id or parent.id == wm_frame:
                return win.id
            win = parent
    finally:
        d.close()


def _toplevel_ids(widget):
    """The Tk content window and the WM client window that carries it."""
    inner = widget.winfo_id()
    client = _client_id(widget)
    return [inner] if client == inner else [inner, client]


def _shape_window(wid, bounding, input_mask=None):
    from Xlib import display
    from Xlib.ext import shape

    d = display.Display()
    try:
        win = d.create_resource_object("window", wid)
        for kind, mask in ((shape.SK.Bounding, bounding), (shape.SK.Input, input_mask)):
            if mask is None:
                continue
            pixmap = win.create_pixmap(mask.width, mask.height, 1)
            gc = pixmap.create_gc(foreground=1, background=0)
            pixmap.put_pil_image(gc, 0, 0, mask)
            win.shape_mask(shape.SO.Set, kind, 0, 0, pixmap)
        d.sync()
    finally:
        d.close()


def _shape_main(widget, bounding, input_mask):
    for wid in _toplevel_ids(widget):
        _shape_window(wid, bounding, input_mask)


def _reparent(wid, parent, width, height):
    from Xlib import X, display

    d = display.Display()
    try:
        src = d.create_resource_object("window", int(wid))
        dst = d.create_resource_object("window", parent.winfo_id())
        src.reparent(dst, 0, 0)
        src.configure(x=0, y=0, width=width, height=height, stack_mode=X.Above)
        src.map()
        d.sync()
    finally:
        d.close()


def _window_geometry(wid):
    from Xlib import display

    d = display.Display()
    try:
        win = d.create_resource_object("window", int(wid))
        g = win.get_geometry()
        return g.x, g.y, g.width, g.height
    except Exception:
        return None
    finally:
        d.close()


def _move_resize_window(wid, x, y, width=None, height=None):
    from Xlib import display

    d = display.Display()
    try:
        win = d.create_resource_object("window", int(wid))
        kwargs = {"x": int(x), "y": int(y)}
        if width is not None:
            kwargs["width"] = int(width)
        if height is not None:
            kwargs["height"] = int(height)
        win.configure(**kwargs)
        d.sync()
    finally:
        d.close()


def _raise_window(wid):
    from Xlib import X, display

    d = display.Display()
    try:
        win = d.create_resource_object("window", int(wid))
        win.configure(stack_mode=X.Above)
        d.sync()
    finally:
        d.close()


def _undecorate(widget):
    """Ask the WM to drop the titlebar while keeping a normal managed window."""
    from Xlib import display

    d = display.Display()
    try:
        win = d.create_resource_object("window", _client_id(widget))
        atom = d.intern_atom("_MOTIF_WM_HINTS")
        # flags=DECORATIONS, decorations=0
        win.change_property(atom, atom, 32, [2, 0, 0, 0, 0])
        d.sync()
    finally:
        d.close()


def _remap_window(widget):
    """Unmap/map so the WM re-reads the decoration hints."""
    from Xlib import display

    d = display.Display()
    try:
        win = d.create_resource_object("window", _client_id(widget))
        win.unmap()
        d.sync()
        time.sleep(0.05)
        win.map()
        d.sync()
        time.sleep(0.15)
    finally:
        d.close()


def _raise_toplevel(widget):
    from Xlib import X, display

    d = display.Display()
    try:
        win = d.create_resource_object("window", _client_id(widget))
        win.configure(stack_mode=X.Above)
        d.sync()
    finally:
        d.close()


# ---------------------------------------------------------------- audio


def _audio_cache_path(serial):
    return os.path.join(STATE, f"audio-{serial}.json")


def _read_audio_cache(serial):
    try:
        with open(_audio_cache_path(serial)) as fh:
            d = json.load(fh)
        return str(d.get("name")), list(d.get("flags") or [])
    except Exception:
        return None, None


def _write_audio_cache(serial, name, flags):
    try:
        os.makedirs(STATE, exist_ok=True)
        with open(_audio_cache_path(serial), "w") as fh:
            json.dump({"name": name, "flags": flags}, fh)
    except Exception:
        pass


def _audio_candidates(serial, enable):
    if not enable:
        return [("none", ["--no-audio"])]
    cached_name, cached_flags = _read_audio_cache(serial)
    tries = []
    if cached_flags is not None:
        tries.append((cached_name or "cached", cached_flags))
    tries.extend(AUDIO_TRIES)
    seen = set()
    out = []
    for name, flags in tries:
        key = tuple(flags)
        if key not in seen:
            seen.add(key)
            out.append((name, flags))
    return out


def _launch_scrcpy(binary, serial, art, title, max_size, fps, audio, app_package=None, power_off_on_close=False, flex_display=False):
    env = os.environ.copy()
    env["SDL_VIDEODRIVER"] = "x11"
    folder = os.path.dirname(os.path.abspath(binary))
    server = os.path.join(folder, "scrcpy-server")
    if os.path.isfile(server):
        env.setdefault("SCRCPY_SERVER_PATH", server)
    adb = os.path.join(folder, "adb")
    if os.path.isfile(adb):
        env["PATH"] = folder + os.pathsep + env.get("PATH", "")

    # Use phone screen size as the virtual display size (starts at phone size, resizable like rolling phones)
    vw, vh = art.screen_size
    os.makedirs(TMP, exist_ok=True)
    # One log per mirror process.  Two app windows used to share
    # scrcpy-phone.log, so one overwrote the other's display id and DND
    # could target the wrong virtual display.
    log_path = os.path.join(TMP, f"scrcpy-phone-{os.getpid()}.log")
    last_error = ""

    for name, flags in _audio_candidates(serial, audio):
        cmd = [
            binary, "-s", serial,
            "--window-title", title,
            "--window-borderless",
            "--window-x=0",
            "--window-y=0",
            f"--max-size={max_size}",
            f"--max-fps={fps}",
            "--audio-buffer=50",
            "--no-window-aspect-ratio-lock",
            "--render-fit=stretched",
            "--hwdec=disabled",
            *flags,
        ]
        # Always use flex-display with phone-size virtual display
        # This creates a separate display that starts at phone size but can be resized
        cmd.extend(["--flex-display", f"--new-display={vw}x{vh}"])
        if app_package:
            cmd.extend(["--start-app", app_package])
        if power_off_on_close:
            cmd.append("--power-off-on-close")
        logf = open(log_path, "w")
        proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env)
        print(f"[phone] scrcpy audio={name} pid={proc.pid} log={log_path} app={app_package or 'mirror'} flex_display={flex_display} display={vw}x{vh}", flush=True)
        wid = _find_window(title, proc, timeout=15.0)
        if wid:
            # scrcpy logs the exact virtual display it created, e.g.
            # "[server] INFO: New display: 400x800/150 (id=18)".
            # Keep this mirror's id so DND shares to the window that was
            # actually dropped on, not the first scrcpy display it finds.
            display_id = None
            deadline = time.time() + 2.0
            while time.time() < deadline:
                try:
                    with open(log_path, "r", encoding="utf-8",
                              errors="replace") as fh:
                        m = re.search(
                            r"New display:.*?\(id=(\d+)\)", fh.read())
                    if m:
                        display_id = int(m.group(1))
                        break
                except OSError:
                    pass
                time.sleep(0.05)
            _write_audio_cache(serial, name, flags)
            return proc, wid, name, logf, display_id
        last_error = f"scrcpy exited with code {proc.poll()}"
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        logf.close()
    raise RuntimeError("could not start scrcpy (" + last_error + f"); see {log_path}")


# ---------------------------------------------------------------- mirror


class FramedMirror:
    def __init__(self, root, serial, binary, frame=DEFAULT_FRAME, height=None,
                 max_size=1152, fps=60, audio=True, flex=False, app_package=None,
                 power_off_on_close=False):
        self.root = root
        self.serial = serial
        self.binary = binary
        self.proc = None
        self.logf = None
        self.scrcpy_wid = None
        self.display_id = None
        self.alive = False
        self.flex = flex
        self.app_package = app_package
        self.power_off_on_close = power_off_on_close
        self._resize_job = None
        self._dnd_queue = queue.Queue()
        self._dnd_listener = None
        self._pusher = None
        self._toast = None
        self._toast_label = None
        self._toast_job = None

        root.withdraw()
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        if not height:
            height = min(int(screen_h * 0.90), 1180)

        aspect = _device_aspect(serial, binary)
        self.art = FrameArt(frame, height, screen_aspect=aspect)
        self._original_frame = frame
        fw, fh = self.art.width, self.art.height
        fx = max(0, (screen_w - fw) // 2)
        fy = max(0, (screen_h - fh) // 2)
        sx, sy = self.art.screen_pos
        sw, sh = self.art.screen_size

        # One managed top-level: body canvas + video container + mask.
        title = f"Android Mirror — {app_package}" if app_package else "Android Mirror"
        root.title(title)
        root.configure(bg="#000000")
        root.geometry(f"{fw}x{fh}+{fx}+{fy}")
        root.resizable(True, True)
        root.minsize(180, 360)
        root.attributes("-topmost", True)

        # Hyprland/Wayland: force floating, no decorations
        try:
            root.attributes("-type", "normal")
        except tk.TclError:
            pass
        # Set WM_CLASS for Hyprland window rules (via xprop after window mapped)
        self._set_wm_class = True

        # Main canvas with frame art
        self.canvas = tk.Canvas(root, width=fw, height=fh, highlightthickness=0,
                                bd=0, bg="#000000", cursor="fleur")
        self.canvas.pack(fill="both", expand=True)
        self.tkimg = ImageTk.PhotoImage(self.art.image())
        self.frame_item = self.canvas.create_image(0, 0, anchor="nw", image=self.tkimg)
        self._drag = None
        self._resize_handle = None
        self._resize_start_geom = None
        self._mode = "auto"  # auto, resize, drag
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<Leave>", self._on_leave)
        root.bind("<Control-q>", lambda e: self.close())
        root.bind("<Escape>", lambda e: self.close())
        root.bind("<Configure>", self._on_configure)
        # Keyboard shortcuts
        root.bind("<KeyPress-r>", lambda e: self._set_mode("resize"))
        root.bind("<KeyRelease-r>", lambda e: self._set_mode("auto"))
        root.bind("<KeyPress-d>", lambda e: self._set_mode("drag"))
        root.bind("<KeyRelease-d>", lambda e: self._set_mode("auto"))
        root.bind("<KeyPress-h>", lambda e: self._toggle_handles())
        root.bind("<KeyPress-R>", lambda e: self._reset_size())
        root.focus_set()

        # Video holder - will be scaled with frame
        self.holder = tk.Frame(root, bg="#000000", bd=0, highlightthickness=0)
        self.holder.place(x=sx, y=sy, width=sw, height=sh)

        # Overlay (rounded corners + camera)
        overlay_img, overlay_mask = self.art.overlay()
        self.overlay = tk.Canvas(root, width=sw, height=sh, bd=0,
                                 highlightthickness=0, bg="#000000")
        self.overlay.place(x=sx, y=sy, width=sw, height=sh)
        self.overlay_tk = ImageTk.PhotoImage(overlay_img)
        self.overlay.create_image(0, 0, anchor="nw", image=self.overlay_tk)
        self.overlay_mask = overlay_mask

        # Resize handles (invisible until hover)
        self._handles = {}
        self._create_handles()
        self._handles_visible = False

        # Flex state
        self.flex = flex
        self._resize_job = None
        self._last_scale = 1.0
        self._target_scale = 1.0
        self._animating = False
        self._app_mode = False  # auto-flex when app opens

        root.update_idletasks()
        root.deiconify()
        root.update()
        _undecorate(root)
        _remap_window(root)
        root.update()
        # Set WM_CLASS for Hyprland window rules
        try:
            from Xlib import display, X
            d = display.Display()
            win = d.create_resource_object("window", root.winfo_id())
            # WM_CLASS is two null-terminated strings: instance, class
            win.change_property(
                d.intern_atom("WM_CLASS"),
                d.intern_atom("STRING"),
                8,
                b"AndroidMirror\0AndroidMirror\0"
            )
            # Also set _NET_WM_WINDOW_TYPE to dialog/tooltip for floating
            win.change_property(
                d.intern_atom("_NET_WM_WINDOW_TYPE"),
                d.intern_atom("ATOM"),
                32,
                [d.intern_atom("_NET_WM_WINDOW_TYPE_DIALOG")]
            )
            # Set _NET_WM_STATE_ABOVE and _NET_WM_STATE_SKIP_TASKBAR
            win.change_property(
                d.intern_atom("_NET_WM_STATE"),
                d.intern_atom("ATOM"),
                32,
                [
                    d.intern_atom("_NET_WM_STATE_ABOVE"),
                    d.intern_atom("_NET_WM_STATE_SKIP_TASKBAR"),
                    d.intern_atom("_NET_WM_STATE_SKIP_PAGER")
                ]
            )
            d.sync()
            d.close()
        except Exception as e:
            print(f"[phone] WM_CLASS set failed: {e}", flush=True)
        _raise_window(self.overlay.winfo_id())
        self._update_handles()
        fx = root.winfo_rootx()
        fy = root.winfo_rooty()

        tag = f"scrcpy-frame-{serial}-{os.getpid()}"
        (self.proc, self.scrcpy_wid, audio_name, self.logf,
         self.display_id) = _launch_scrcpy(
            binary, serial, self.art, tag, max_size, fps, audio, self.app_package, self.power_off_on_close, self.flex
        )
        print(f"[phone] {'app' if self.app_package else 'mirror'} running "
              f"(audio={audio_name}) window={self.scrcpy_wid} "
              f"display={self.display_id} flex_display={self.flex}",
              flush=True)

        # Reparent scrcpy into the holder so frame + video are ONE window:
        # dragging/resizing the frame moves the video with it (no lag).
        try:
            _reparent(self.scrcpy_wid, self.holder, sw, sh)
            _move_resize_window(self.scrcpy_wid, 0, 0, sw, sh)
        except Exception as exc:
            print(f"[phone] reparent failed: {exc}", flush=True)
        print(f"[phone] glued at frame ({fx},{fy}) {fw}x{fh}; "
              f"screen ({sx},{sy}) {sw}x{sh}", flush=True)

        try:
            _shape_main(root, self.art.shape_mask(), self.art.input_mask())
        except Exception as exc:
            print(f"[phone] frame shape failed: {exc}", flush=True)
        try:
            from PIL import Image as _Image
            empty = _Image.new("1", (sw, sh), 0)
            _shape_window(self.overlay.winfo_id(), self.overlay_mask, empty)
        except Exception as exc:
            print(f"[phone] overlay shape failed: {exc}", flush=True)

        _raise_toplevel(root)
        self._focus_scrcpy()

        root.protocol("WM_DELETE_WINDOW", self.close)
        self.alive = True
        self._start_dnd()
        root.after(500, self._poll)

    # -- desktop drag and drop -----------------------------------------

    def _dnd_log(self, text):
        now = time.time()
        stamp = time.strftime("%H:%M:%S", time.localtime(now))
        stamp += f".{int(now * 1000) % 1000:03d}"
        print(f"[{stamp}] {text}", flush=True)

    def _start_dnd(self):
        """Accept files/folders dropped on the frame and push them to Android.

        KWin sends XDND to the Tk toplevel only, so the listener taps the
        ClientMessages with X RECORD while Tk ignores them.  scrcpy's own
        XDND target is switched off so X11 drag sources resolve to us too.
        """
        adb = os.path.join(os.path.dirname(os.path.abspath(self.binary)), "adb")
        if not os.path.isfile(adb):
            adb = shutil.which("adb") or "adb"
        self._pusher = dnd.PushManager(
            self.serial, adb, self._dnd_status, log=self._dnd_log,
            display_id=self.display_id)
        self._pusher.prefetch()
        try:
            targets = _toplevel_ids(self.root)
            if self.scrcpy_wid:
                dnd.clear_xdnd_aware([self.scrcpy_wid])
            self._dnd_listener = dnd.DropListener(
                targets, self._dnd_paths, log=self._dnd_log)
            self._dnd_listener.start()
            print(f"[phone] drag&drop ready on windows {targets}", flush=True)
        except Exception as exc:
            print(f"[phone] drag&drop unavailable: {exc}", flush=True)
        self.root.after(120, self._poll_dnd)

    def _dnd_paths(self, paths):
        """Called from the XDND thread when a drop finishes."""
        names = ", ".join(
            os.path.basename(p.rstrip("/")) or p for p in paths)
        self._dnd_queue.put(("status", f"Receiving {names}…"))
        # PushManager.submit is thread-safe; start the copy immediately
        # instead of waiting for the next Tk poll tick.
        try:
            if self._pusher is not None:
                self._pusher.submit(paths)
        except Exception as exc:
            self._dnd_log(f"[dnd] submit failed: {exc}")

    def _dnd_status(self, text):
        self._dnd_queue.put(("status", text))

    def _poll_dnd(self):
        if not self.alive:
            return
        while True:
            try:
                kind, payload = self._dnd_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                self._show_toast(payload)
        self.root.after(80, self._poll_dnd)

    def _show_toast(self, text):
        if self._toast is None:
            self._toast = tk.Toplevel(self.root)
            self._toast.overrideredirect(True)
            self._toast.attributes("-topmost", True)
            try:
                self._toast.attributes("-type", "tooltip")
            except tk.TclError:
                pass
            self._toast.configure(bg="#10131a")
            self._toast_label = tk.Label(
                self._toast, text=text, bg="#10131a", fg="#eaf1ff",
                font=("DejaVu Sans", 10, "bold"), padx=14, pady=8,
                justify="center", wraplength=360, bd=0,
            )
            self._toast_label.pack()
        self._toast_label.config(text=text)
        self._toast.update_idletasks()
        tw = self._toast.winfo_reqwidth()
        th = self._toast.winfo_reqheight()
        rx = self.root.winfo_rootx()
        ry = self.root.winfo_rooty()
        rw = self.root.winfo_width()
        rh = self.root.winfo_height()
        x = max(8, rx + (rw - tw) // 2)
        y = ry - th - 10
        if y < 8:
            y = min(self.root.winfo_screenheight() - th - 8, ry + rh + 10)
        self._toast.geometry(f"{tw}x{th}+{x}+{y}")
        self._toast.deiconify()
        self._toast.lift()
        if self._toast_job:
            try:
                self.root.after_cancel(self._toast_job)
            except Exception:
                pass
        self._toast_job = self.root.after(3200, self._hide_toast)

    def _hide_toast(self):
        self._toast_job = None
        if self._toast is not None:
            try:
                self._toast.withdraw()
            except Exception:
                pass

    # -- actions

    def _create_handles(self):
        """Create invisible resize handles on all edges and corners."""
        handle_size = 16  # Larger hit area
        handles = {
            'nw': (0, 0, 'top_left_corner'),
            'ne': (1, 0, 'top_right_corner'),
            'sw': (0, 1, 'bottom_left_corner'),
            'se': (1, 1, 'bottom_right_corner'),
            'n': (0.5, 0, 'top_side'),
            's': (0.5, 1, 'bottom_side'),
            'w': (0, 0.5, 'left_side'),
            'e': (1, 0.5, 'right_side'),
        }
        for name, (rx, ry, cursor) in handles.items():
            h = tk.Frame(self.root, bg="#000000", width=handle_size, height=handle_size, cursor=cursor)
            h.bind("<ButtonPress-1>", lambda e, n=name: self._resize_start(e, n))
            h.bind("<B1-Motion>", lambda e, n=name: self._resize_motion(e, n))
            h.bind("<ButtonRelease-1>", self._resize_end)
            h.bind("<Enter>", lambda e, n=name: self._hover_handle(n))
            h.bind("<Leave>", lambda e, n=name: self._unhover_handle(n))
            self._handles[name] = h

    def _hover_handle(self, name):
        if not self._handles_visible and not self._resize_handle:
            self._handles[name].config(bg="#007AFF")

    def _unhover_handle(self, name):
        if not self._handles_visible and not self._resize_handle:
            self._handles[name].config(bg="#000000")

    def _update_handles(self):
        """Position handles at window edges."""
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        hs = 16
        positions = {
            'nw': (0, 0),
            'ne': (w - hs, 0),
            'sw': (0, h - hs),
            'se': (w - hs, h - hs),
            'n': (w // 2 - hs // 2, 0),
            's': (w // 2 - hs // 2, h - hs),
            'w': (0, h // 2 - hs // 2),
            'e': (w - hs, h // 2 - hs // 2),
        }
        for name, (x, y) in positions.items():
            self._handles[name].place(x=x, y=y)

    def _show_handles(self):
        if not self._handles_visible:
            self._handles_visible = True
            for h in self._handles.values():
                h.config(bg="#007AFF")
                h.lift()

    def _hide_handles(self):
        if self._handles_visible and not self._resize_handle:
            self._handles_visible = False
            for h in self._handles.values():
                h.config(bg="#000000")

    def _on_hover(self, event):
        """Change the cursor when the pointer nears an edge."""
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        margin = 20  # Larger hover area
        near_edge = (event.x <= margin or event.x >= w - margin or
                     event.y <= margin or event.y >= h - margin)
        if near_edge and self._mode == "auto":
            self.canvas.config(cursor="sizing")
        else:
            self.canvas.config(cursor="crosshair" if self._mode == "resize" else "fleur")

    def _on_leave(self, event):
        pass

    def _on_press(self, event):
        """Unified press handler - drag or resize.
        - Click near edge (20px) → resize
        - Hold Shift + click anywhere → resize from nearest edge
        - Click center → drag window
        - Hold Alt + click anywhere → drag window
        - Hold R key → resize mode
        - Hold D key → drag mode
        """
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        margin = 20

        # Check for keyboard modifiers
        shift = bool(event.state & 0x0001)  # Shift key
        alt = bool(event.state & 0x0008)    # Alt key (Mod1)

        # Mode-based behavior (R/D keys)
        if self._mode == "resize":
            self._resize_handle = self._nearest_edge(event.x, event.y, w, h, margin)
            self._resize_start_geom = (
                self.root.winfo_rootx(), self.root.winfo_rooty(),
                self.root.winfo_width(), self.root.winfo_height()
            )
            self._resize_press = (event.x_root, event.y_root)
            self._show_handles()
            return "break"
        elif self._mode == "drag":
            self._resize_handle = None
            self._drag = (event.x_root, event.y_root,
                          self.root.winfo_rootx(), self.root.winfo_rooty())
            return "break"

        # Alt + click = drag (like iPhone mirroring)
        if alt:
            self._resize_handle = None
            self._drag = (event.x_root, event.y_root,
                          self.root.winfo_rootx(), self.root.winfo_rooty())
            return "break"

        # Shift + click = resize from nearest edge
        if shift:
            self._resize_handle = self._nearest_edge(event.x, event.y, w, h, margin)
            self._resize_start_geom = (
                self.root.winfo_rootx(), self.root.winfo_rooty(),
                self.root.winfo_width(), self.root.winfo_height()
            )
            self._resize_press = (event.x_root, event.y_root)
            self._show_handles()
            return "break"

        # Normal: click near edge = resize, center = drag
        if event.x <= margin:
            if event.y <= margin: self._resize_handle = 'nw'
            elif event.y >= h - margin: self._resize_handle = 'sw'
            else: self._resize_handle = 'w'
        elif event.x >= w - margin:
            if event.y <= margin: self._resize_handle = 'ne'
            elif event.y >= h - margin: self._resize_handle = 'se'
            else: self._resize_handle = 'e'
        elif event.y <= margin:
            self._resize_handle = 'n'
        elif event.y >= h - margin:
            self._resize_handle = 's'
        else:
            self._resize_handle = None
            self._drag = (event.x_root, event.y_root,
                          self.root.winfo_rootx(), self.root.winfo_rooty())
        if self._resize_handle:
            self._resize_start_geom = (
                self.root.winfo_rootx(), self.root.winfo_rooty(),
                self.root.winfo_width(), self.root.winfo_height()
            )
            self._resize_press = (event.x_root, event.y_root)
        return "break"

    def _nearest_edge(self, x, y, w, h, margin):
        """Find nearest edge for Shift+click resize."""
        dist_left = x
        dist_right = w - x
        dist_top = y
        dist_bottom = h - y
        min_dist = min(dist_left, dist_right, dist_top, dist_bottom)
        if min_dist == dist_left:
            if y <= margin: return 'nw'
            elif y >= h - margin: return 'sw'
            return 'w'
        elif min_dist == dist_right:
            if y <= margin: return 'ne'
            elif y >= h - margin: return 'se'
            return 'e'
        elif min_dist == dist_top:
            return 'n'
        else:
            return 's'

    def _on_motion(self, event):
        if self._resize_handle:
            self._resize_motion(event, self._resize_handle)
        elif self._drag:
            self._drag_move(event)
        return "break"

    def _on_release(self, event):
        if self._resize_handle:
            self._resize_end(event)
        elif self._drag:
            self._drag_end(event)
        self._resize_handle = None
        self._resize_start_geom = None
        return "break"

    def _resize_start(self, event, handle):
        self._resize_handle = handle
        self._resize_start_geom = (
            self.root.winfo_rootx(), self.root.winfo_rooty(),
            self.root.winfo_width(), self.root.winfo_height()
        )
        self._resize_press = (event.x_root, event.y_root)
        return "break"

    def _resize_motion(self, event, handle):
        if not self._resize_start_geom:
            return "break"
        x0, y0, w0, h0 = self._resize_start_geom
        prx, pry = self._resize_press
        dx = event.x_root - prx
        dy = event.y_root - pry
        nx, ny, nw, nh = x0, y0, w0, h0
        min_w, min_h = 180, 360
        if 'w' in handle:
            nw = max(min_w, w0 - dx)
            nx = x0 + (w0 - nw)
        if 'e' in handle:
            nw = max(min_w, w0 + dx)
        if 'n' in handle:
            nh = max(min_h, h0 - dy)
            ny = y0 + (h0 - nh)
        if 's' in handle:
            nh = max(min_h, h0 + dy)
        self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")
        # Show live resize dimensions
        self._show_resize_indicator(nw, nh)
        return "break"

    def _show_resize_indicator(self, w, h):
        """Show a subtle tooltip with current dimensions during resize."""
        if not hasattr(self, '_resize_tooltip'):
            self._resize_tooltip = tk.Toplevel(self.root)
            self._resize_tooltip.overrideredirect(True)
            self._resize_tooltip.attributes("-topmost", True)
            self._resize_tooltip.attributes("-alpha", 0.9)
            self._resize_label = tk.Label(self._resize_tooltip, text="",
                                          bg="#1a1a2e", fg="#00d4ff",
                                          font=("SF Pro Display", 11, "bold"),
                                          padx=12, pady=6,
                                          relief="flat", bd=0)
            self._resize_label.pack()
        # Position near cursor
        x = self.root.winfo_pointerx() + 20
        y = self.root.winfo_pointery() + 20
        self._resize_tooltip.geometry(f"+{x}+{y}")
        self._resize_label.config(text=f"{w} × {h}")
        self._resize_tooltip.deiconify()

    def _hide_resize_indicator(self):
        if hasattr(self, '_resize_tooltip') and self._resize_tooltip:
            self._resize_tooltip.withdraw()

    def _resize_end(self, event):
        self._resize_handle = None
        self._resize_start_geom = None
        if hasattr(self, '_resize_press'):
            del self._resize_press
        self._hide_resize_indicator()
        self._hide_handles()
        # Configure events during the drag were intentionally skipped;
        # rebuild the frame once the drag finishes.
        if self._resize_job:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(10, self._apply_resize)
        self._focus_scrcpy()
        return "break"

    def _drag_start(self, event):
        self._drag = (
            event.x_root,
            event.y_root,
            self.root.winfo_rootx(),
            self.root.winfo_rooty(),
        )
        return "break"

    def _drag_move(self, event):
        if self._drag is None:
            return "break"
        px, py, wx, wy = self._drag
        nx = wx + event.x_root - px
        ny = wy + event.y_root - py
        nx = max(60 - self.art.width, min(nx, self.root.winfo_screenwidth() - 60))
        ny = max(0, min(ny, self.root.winfo_screenheight() - 60))
        self.root.geometry(f"+{nx}+{ny}")
        return "break"

    def _drag_end(self, _event):
        if self._drag is not None:
            self._drag = None
            self._focus_scrcpy()
        return "break"

    def _set_mode(self, mode):
        """Set interaction mode: 'auto', 'resize', 'drag'."""
        self._mode = mode
        if mode == "resize":
            self._show_handles()
            self.canvas.config(cursor="crosshair")
        elif mode == "drag":
            self.canvas.config(cursor="fleur")
            self._hide_handles()
        else:
            self.canvas.config(cursor="fleur")
            self._hide_handles()

    def _toggle_handles(self):
        """Toggle handle visibility (H key)."""
        if self._handles_visible:
            self._hide_handles()
        else:
            self._show_handles()

    def _reset_size(self):
        """Reset to default phone size (Shift+R)."""
        fw, fh = self.art.width, self.art.height
        x = self.root.winfo_rootx()
        y = self.root.winfo_rooty()
        self.root.geometry(f"{fw}x{fh}+{x}+{y}")

    def _on_configure(self, event):
        """Handle window resize - debounced."""
        if event.widget is not self.root:
            return
        self._update_handles()
        # Skip auto-resize during manual drag operations
        if self._resize_handle or self._drag:
            return
        if self._resize_job:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(50, self._apply_resize)

    def _apply_resize(self):
        """Rebuild the frame at the window's exact size, then resize the
        embedded video so flex-display reflows Android to the same size."""
        if not self.alive:
            return
        self._resize_job = None
        nw = self.root.winfo_width()
        nh = self.root.winfo_height()
        if nw <= 1 or nh <= 1:
            return
        if (nw, nh) == (self.art.width, self.art.height):
            return

        try:
            # Frame art fills the window exactly; extra width becomes a
            # wider screen (tablet morph) while corners stay rounded.
            self.art = FrameArt(self._original_frame, nh, width=nw)
            self.tkimg = ImageTk.PhotoImage(self.art.image())
            self.canvas.itemconfig(self.frame_item, image=self.tkimg)
            self.canvas.config(width=nw, height=nh)
            # Reposition video holder & mask overlay
            sx, sy = self.art.screen_pos
            sw, sh = self.art.screen_size
            self.holder.place(x=sx, y=sy, width=sw, height=sh)
            overlay_img, overlay_mask = self.art.overlay()
            self.overlay_tk = ImageTk.PhotoImage(overlay_img)
            self.overlay.itemconfig(self.overlay.find_all()[0], image=self.overlay_tk)
            self.overlay.config(width=sw, height=sh)
            self.overlay.place(x=sx, y=sy, width=sw, height=sh)
            self.overlay_mask = overlay_mask
            # Clip the whole phone (body + screen) to the curved silhouette
            _shape_main(self.root, self.art.shape_mask(), self.art.input_mask())
            from PIL import Image as _Image
            empty = _Image.new("1", (sw, sh), 0)
            _shape_window(self.overlay.winfo_id(), self.overlay_mask, empty)
            # The video is a child of the frame: size it inside the cut-out.
            # This is what tells flex-display the new virtual display size.
            if self.scrcpy_wid:
                print(f"[phone] resize video to {sw}x{sh}", flush=True)
                self._position_scrcpy(0, 0, sw, sh)
            self._update_handles()
        except Exception as exc:
            print(f"[phone] flex resize failed: {exc}", flush=True)

    def _focus_scrcpy(self):
        if not self.scrcpy_wid:
            return
        try:
            from Xlib import X, display

            d = display.Display()
            try:
                win = d.create_resource_object("window", int(self.scrcpy_wid))
                win.set_input_focus(X.RevertToParent, X.CurrentTime)
                d.sync()
            finally:
                d.close()
        except Exception:
            pass

    def _position_scrcpy(self, x, y, w, h):
        """Resize the embedded scrcpy window inside the frame's holder."""
        if not self.scrcpy_wid:
            return
        try:
            _move_resize_window(self.scrcpy_wid, x, y, w, h)
        except Exception as e:
            print(f"[phone] position scrcpy failed: {e}", flush=True)



    def _poll(self):
        if not self.alive:
            return
        if self.proc.poll() is not None:
            print(f"[phone] scrcpy exited ({self.proc.returncode})", flush=True)
            self.close()
            return
        # Auto-detect app launch for flex mode
        if not self._app_mode and self.scrcpy_wid:
            self._check_app_mode()
        self.root.after(500, self._poll)

    def _check_app_mode(self):
        """Detect if an app is open (window title changed from generic)."""
        try:
            title = _window_title(self.scrcpy_wid)
            if title and "scrcpy-frame-" not in title and len(title) > 10:
                # App likely opened - enable flex mode
                self._enable_app_mode()
        except Exception:
            pass

    def _enable_app_mode(self):
        """Switch to flex mode when app detected."""
        if self._app_mode:
            return
        self._app_mode = True
        self.flex = True
        self.root.resizable(True, True)
        self.root.minsize(180, 360)
        self._show_handles()
        print("[phone] App mode detected - flex enabled", flush=True)

    def close(self):
        if not self.alive:
            return
        self.alive = False
        try:
            if self._toast is not None:
                self._toast.destroy()
        except Exception:
            pass
        try:
            if self._dnd_listener is not None:
                self._dnd_listener.stop()
        except Exception:
            pass
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=4)
                except Exception:
                    self.proc.kill()
        except Exception:
            pass
        try:
            if self.logf:
                self.logf.close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


def run(serial, binary, frame=DEFAULT_FRAME, height=None, max_size=1152, fps=60, audio=True, flex=False, app_package=None, power_off_on_close=False):
    root = tk.Tk(className="AndroidMirror")
    mirror = None
    try:
        try:
            mirror = FramedMirror(root, serial, binary, frame=frame, height=height,
                                  max_size=max_size, fps=fps, audio=audio, flex=flex,
                                  app_package=app_package, power_off_on_close=power_off_on_close)
        except Exception as exc:
            traceback.print_exc()
            root.deiconify()
            messagebox.showerror("scrcpy framed mirror", str(exc))
            return 1

        def stop(_signum, _frame):
            if mirror is not None:
                root.after(0, mirror.close)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        root.mainloop()
    finally:
        if mirror is not None and mirror.alive:
            mirror.close()
        try:
            root.destroy()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    import sys
    import argparse
    parser = argparse.ArgumentParser(description="Framed scrcpy mirror")
    parser.add_argument("serial", help="Device serial")
    parser.add_argument("binary", help="Path to scrcpy-real binary")
    parser.add_argument("--frame", default=DEFAULT_FRAME, help="Frame name (pixel_9, pixel_8, pixel_3a)")
    parser.add_argument("--height", type=int, help="Window height in pixels")
    parser.add_argument("--max-size", type=int, default=1152, help="Max size")
    parser.add_argument("--fps", type=int, default=60, help="Max FPS")
    parser.add_argument("--no-audio", action="store_true", help="Disable audio")
    parser.add_argument("--flex", action="store_true", help="Enable flex display mode")
    parser.add_argument("--app-package", help="App package to launch")
    parser.add_argument("--power-off-on-close", action="store_true", help="Turn off screen on close")
    args = parser.parse_args()

    sys.exit(run(
        serial=args.serial,
        binary=args.binary,
        frame=args.frame,
        height=args.height,
        max_size=args.max_size,
        fps=args.fps,
        audio=not args.no_audio,
        flex=args.flex,
        app_package=args.app_package,
        power_off_on_close=args.power_off_on_close,
    ))
