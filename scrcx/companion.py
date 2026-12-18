"""MirrorLink PC bridge.

Connects to the MirrorLink companion app on the phone through
``adb forward tcp:27183 tcp:27183`` and provides:

* PC clipboard images -> Android clipboard (paste in any app)
* Android notifications -> native Linux notifications with an
  "Open chat" action that opens the app on the mirror display

Text clipboard stays handled by scrcpy; this module never touches it.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import io
import json
import os
import queue
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import zlib

try:
    from .adb import adb, list_devices
except ImportError:  # direct execution / bundled copy
    from adb import adb, list_devices  # type: ignore

STATE_DIR = os.path.expanduser("~/.local/state/scrcx")
TOKEN_PATH = os.path.join(STATE_DIR, "link-token")
PID_PATH = os.path.join(STATE_DIR, "link.pid")
STATUS_PATH = os.path.join(STATE_DIR, "link-status.json")
SOCKET_PATH = os.path.join(STATE_DIR, "link.sock")
LOG_PATH = os.path.join(STATE_DIR, "link.log")
ICON_DIR = os.path.join(STATE_DIR, "link-icons")
SEEN_PATH = os.path.join(STATE_DIR, "link-seen.json")
# Minimum time between automatic MainActivity launches for one phone.  A
# launch is only a bootstrap for the non-exported service; once it fails we
# must not keep throwing the app's UI in front of the user.
LAUNCH_COOLDOWN = 600.0

PKG = "com.franklin.mirrorlink"
PORT = 27183
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_FRAME_BYTES = 32 * 1024 * 1024
CLIPBOARD_MAX_BYTES = 8 * 1024 * 1024  # downscale above this
AUTOPASTE = os.environ.get("SCRCX_CLIPBOARD_AUTOPASTE", "") == "1"


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def _ensure_dirs():
    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(ICON_DIR, exist_ok=True)


def _timestamp():
    return time.strftime("[%H:%M:%S]")


def log(msg, path=LOG_PATH):
    line = f"{_timestamp()} [link] {msg}"
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
    try:
        # The daemon's stdout already points at LOG_PATH; only echo when a
        # human is watching (foreground) or explicitly asked.
        if sys.stdout.isatty() or os.environ.get("SCRCX_LINK_VERBOSE") == "1":
            print(line, flush=True)
    except Exception:
        pass


def load_token():
    _ensure_dirs()
    env = os.environ.get("SCRCX_LINK_TOKEN", "").strip()
    if env:
        return env
    try:
        with open(TOKEN_PATH, "r", encoding="utf-8") as fh:
            tok = fh.read().strip()
            if tok:
                return tok
    except FileNotFoundError:
        pass
    tok = secrets.token_hex(24)
    fd = os.open(TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tok)
    return tok


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def write_json_atomic(path, payload):
    _ensure_dirs()
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    os.replace(tmp, path)


def pick_serial(serial=None):
    if serial:
        return serial
    devices = [d["serial"] for d in list_devices()]
    if len(devices) == 1:
        return devices[0]
    if not devices:
        raise SystemExit("No adb device connected. Connect the phone first.")
    raise SystemExit(
        "Multiple devices connected; pass --serial. Found: " + ", ".join(devices))


def _adb(serial, *args, timeout=30):
    return adb(*args, serial=serial, timeout=timeout)


def _adb_quiet(serial, *args, timeout=30):
    try:
        return _adb(serial, *args, timeout=timeout)
    except Exception:
        return ""


def app_installed(serial):
    return PKG in _adb_quiet(serial, "shell", "pm", "path", PKG)


def app_running(serial):
    """True when the MirrorLink *bridge* service is alive on the phone.

    The process alone is not enough: Android keeps the app process alive for
    the notification listener even after LinkService (the socket server) has
    died.  Treating that as "running" would refuse to bootstrap the bridge
    forever.  The port can still be temporarily down while LinkService is
    starting or reconnecting, so callers use this to tell "service exists"
    apart from "not listening yet".
    """
    out = _adb_quiet(serial, "shell", "dumpsys", "activity", "services", PKG,
                     timeout=20)
    return "LinkService" in out and "ServiceRecord" in out


WIFI_ENDPOINT_PATH = os.path.join(STATE_DIR, "wifi-endpoint")


def load_wifi_endpoint():
    """Last known phone Wi-Fi ADB address (host:port), or empty."""
    try:
        with open(WIFI_ENDPOINT_PATH, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
    except OSError:
        return ""
    return value if re.match(r"^\d+\.\d+\.\d+\.\d+:\d+$", value) else ""


def save_wifi_endpoint(endpoint):
    if not endpoint:
        return
    _ensure_dirs()
    tmp = f"{WIFI_ENDPOINT_PATH}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(endpoint + "\n")
        os.replace(tmp, WIFI_ENDPOINT_PATH)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def discover_wifi_endpoint(serial):
    """Read the phone's current Wi-Fi IPv4 address over adb."""
    out = _adb_quiet(serial, "shell", "ip", "route", timeout=20)
    for line in out.splitlines():
        if "wlan0" not in line and "swlan0" not in line:
            continue
        m = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", line)
        if m:
            return m.group(1) + ":5555"
    out = _adb_quiet(serial, "shell", "ip", "-o", "-4", "addr", "show",
                     timeout=20)
    for line in out.splitlines():
        m = re.search(r"\b(?:s?wlan0)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
        if m:
            return m.group(1) + ":5555"
    return ""


def _connected_serials():
    out = _adb_quiet(None, "devices", timeout=10)
    devices = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


def ensure_transport(serial, logfn=log):
    """Return a live adb serial, failing over USB -> Wi-Fi when possible.

    The bridge can be started on the USB serial and keep running after the
    cable is removed: reconnect the saved Wi-Fi endpoint, then use it (or
    any other authorized transport) for the next LinkClient connection.
    """
    if _adb_quiet(serial, "get-state", timeout=8).strip() == "device":
        if ":" not in serial:
            endpoint = discover_wifi_endpoint(serial)
            if endpoint:
                save_wifi_endpoint(endpoint)
        return serial

    endpoint = load_wifi_endpoint()
    if endpoint:
        _adb_quiet(None, "connect", endpoint, timeout=20)

    devices = _connected_serials()
    if not devices:
        return serial
    if endpoint and endpoint in devices:
        chosen = endpoint
    else:
        tcp = [d for d in devices if ":" in d]
        chosen = tcp[0] if tcp else devices[0]
    if chosen != serial:
        logfn(f"transport switched: {serial} -> {chosen}")
    return chosen


def _launch_state_path(serial):
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", serial or "default")
    return os.path.join(STATE_DIR, f"link-launch-{safe}.json")


def launch_cooldown_remaining(serial):
    """Seconds left before an automatic launch is allowed again."""
    state = read_json(_launch_state_path(serial), {}) or {}
    try:
        last = float(state.get("last_attempt") or 0.0)
    except (TypeError, ValueError):
        last = 0.0
    return max(0.0, LAUNCH_COOLDOWN - (time.time() - last))


def _record_launch(serial, listening):
    write_json_atomic(_launch_state_path(serial), {
        "serial": serial,
        "last_attempt": time.time(),
        "last_result": "listening" if listening else "not_listening",
    })


def port_open(timeout=0.8):
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout):
            return True
    except OSError:
        return False


def app_listening(serial, timeout=10):
    """True when the *phone* app is listening on its port.

    ``port_open`` only proves that adb's forward accepted the PC connection;
    adb accepts even when nothing listens on the device, then closes the
    stream.  Check the device-side socket table to know whether the service
    is actually alive.
    """
    out = _adb_quiet(serial, "shell", "cat", "/proc/net/tcp", "/proc/net/tcp6",
                     timeout=timeout)
    needle = ":%04X" % PORT
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[1].endswith(needle) and fields[3] == "0A":
            return True
    return False


def _top_activity(serial):
    out = _adb_quiet(serial, "shell", "dumpsys", "activity", "activities",
                     timeout=20)
    for line in out.splitlines():
        line = line.strip()
        if line.startswith(("topResumedActivity=", "mResumedActivity:")):
            m = re.search(r"u0 ([^ }]+)", line)
            if m:
                return m.group(1)
    return ""


def app_on_display(serial, pkg, display_id):
    """True when *pkg* is the top resumed app on *display_id*."""
    if not pkg or display_id is None:
        return False
    out = _adb_quiet(serial, "shell", "dumpsys", "activity", "activities",
                     timeout=30)
    m = re.search(
        r"(?m)^[ \t]*Display #%d \(activities from top to bottom\):(.*?)"
        r"(?=\n[ \t]*Display #|\Z)" % display_id, out, re.S)
    if not m:
        return False
    tm = re.search(r"topResumedActivity=ActivityRecord\{[^ ]+ u0 ([^/ }]+)/",
                   m.group(1))
    return bool(tm and tm.group(1) == pkg)


def wait_app_on_display(serial, pkg, display_id, timeout=4.0):
    """Poll until *pkg* is the top app on *display_id*; never assume."""
    deadline = time.time() + max(0.0, timeout)
    while True:
        if app_on_display(serial, pkg, display_id):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.3)


def tasks_on_display(serial, display_id, pkg=None):
    """Root task ids on a display, optionally only for one package."""
    if display_id is None:
        return []
    out = _adb_quiet(serial, "shell", "dumpsys", "activity", "activities",
                     timeout=30)
    tasks = []
    current = None
    for line in out.splitlines():
        m = re.match(r"\s*Display #(\d+) \(activities from top to bottom\)",
                     line)
        if m:
            current = int(m.group(1))
            continue
        if current != display_id:
            continue
        # Root tasks are the two-space "* Task{...}" lines.
        m = re.match(r"  \* Task\{([^}]*)", line)
        if not m:
            continue
        fields = m.group(1)
        tid = re.search(r"#(\d+)", fields)
        if not tid:
            continue
        owner = re.search(r"A=\d+:([A-Za-z0-9._]+)", fields)
        owner_pkg = owner.group(1) if owner else ""
        if pkg and owner_pkg != pkg:
            continue
        tasks.append((int(tid.group(1)), "visible=true" in fields))
    return tasks


def prune_display_tasks(serial, pkg, display_id):
    """Leave one task for *pkg* on the mirror display (the visible one)."""
    tasks = tasks_on_display(serial, display_id, pkg)
    if len(tasks) <= 1:
        return
    visible = [tid for tid, vis in tasks if vis]
    keep = max(visible) if visible else max(tid for tid, _ in tasks)
    for tid, _ in tasks:
        if tid != keep:
            _adb_quiet(serial, "shell", "am", "stack", "remove", str(tid),
                       timeout=15)


def notification_request_intent(serial, key):
    """Read a notification's content intent from Android's dumpsys.

    Android prints the PendingIntent's base Intent (action, data, component,
    flags), which is enough for deep-link style targets such as WhatsApp
    chats, YouTube videos, and app deep links.  Extras are not printed.
    """
    if not key:
        return None
    out = _adb_quiet(serial, "shell", "dumpsys", "notification", "--noredact",
                     timeout=40)
    idx = out.find("key=" + key)
    if idx < 0:
        return None
    start = out.rfind("NotificationRecord(", 0, idx)
    if start < 0:
        start = max(0, idx - 2000)
    end = out.find("NotificationRecord(", idx)
    block = out[start:end if end >= 0 else len(out)]
    m = re.search(
        r"contentIntent=PendingIntent\{[0-9a-fA-F]+:\s*PendingIntentRecord\{"
        r"([0-9a-fA-F]+)\s+([^\s]+)\s+(\w+)", block)
    if not m or m.group(3) != "startActivity":
        return None
    rid = m.group(1)
    intents = _adb_quiet(serial, "shell", "dumpsys", "activity", "intents",
                         timeout=40)
    ridx = intents.find("PendingIntentRecord{%s " % rid)
    if ridx < 0:
        return None
    tail = intents[ridx:]
    nxt = re.search(r"\n\s*#\d+:\s*PendingIntentRecord\{", tail)
    if nxt:
        tail = tail[:nxt.start()]
    im = re.search(r"\n\s*requestIntent=(.+)", tail)
    if not im:
        return None
    line = im.group(1).strip()

    def grab(name):
        g = re.search(r"(?:^|\s)" + name + r"=(\S+)", line)
        return g.group(1) if g else None

    flags = grab("flg")
    cats = re.search(r"(?:^|\s)cat=\[([^\]]*)\]", line)
    return {
        "pkg": m.group(2),
        "action": grab("act"),
        "data": grab("dat"),
        "type": grab("typ"),
        "component": grab("cmp"),
        "intent_pkg": grab("pkg"),
        "flags": int(flags, 16) if flags and flags.lower().startswith("0x") else 0,
        "categories": [c for c in (cats.group(1).split(",") if cats else [])
                       if c],
    }


def launch_notification_intent(serial, key, display_id, fallback_pkg="",
                               logfn=log):
    """Start the notification's own intent on the mirror display.

    This goes through ``adb shell am start``, so the background-activity
    check that can block the companion's PendingIntent does not apply.  The
    mirror gets a second, independent task, which is what enables two
    different views of the same app at once.
    """
    if not display_id:
        return False
    info = notification_request_intent(serial, key)
    if not info:
        return False
    target = info.get("component") or ""
    target_pkg = info.get("pkg") or (
        target.split("/", 1)[0] if "/" in target else fallback_pkg)
    if not target_pkg:
        return False
    if not (target or info.get("action") or info.get("data")):
        return False
    existing = tasks_on_display(serial, display_id, target_pkg)
    flags = (info.get("flags") or 0) & ~0x08000000
    flags |= 0x10000000  # NEW_TASK
    if not existing:
        flags |= 0x08000000  # MULTIPLE_TASK: create the mirror-side view
    args = ["shell", "am", "start", "--display", str(display_id),
            "-f", "0x%08x" % flags]
    if info.get("action"):
        args += ["-a", info["action"]]
    if info.get("data"):
        args += ["-d", info["data"]]
    if info.get("type"):
        args += ["-t", info["type"]]
    if target:
        args += ["-n", target]
    for cat in info.get("categories") or []:
        args += ["-c", cat]
    try:
        _adb(serial, *args, timeout=30)
    except Exception as exc:
        logfn(f"exact launch failed for {target_pkg}: {exc}")
        return False
    if not wait_app_on_display(serial, target_pkg, display_id, 4):
        logfn(f"exact launch did not reach display {display_id}: {target_pkg}")
        return False
    prune_display_tasks(serial, target_pkg, display_id)
    logfn(f"opened {target_pkg} at its notification item "
          f"on display {display_id}")
    return True


def ensure_forward(serial):
    out = _adb_quiet(serial, "forward", "--list")
    if f"tcp:{PORT} tcp:{PORT}" not in out:
        _adb(serial, "forward", f"tcp:{PORT}", f"tcp:{PORT}", timeout=10)


class _LaunchLock:
    """Cross-process lock so two bridges cannot launch the app at once."""

    def __init__(self, serial):
        self.path = _launch_state_path(serial) + ".lock"
        self.fh = None

    def __enter__(self):
        self.fh = open(self.path, "a+")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
        finally:
            self.fh.close()
            self.fh = None


def _launch_app(serial, logfn):
    """Launch MainActivity once to bootstrap the non-exported service."""
    logfn("MirrorLink service is not listening; launching app")
    top_before = _top_activity(serial)
    _record_launch(serial, False)
    _adb_quiet(serial, "shell", "am", "start", "-n",
               f"{PKG}/.MainActivity", "--ez", "autostart", "true")
    for _ in range(20):
        time.sleep(0.5)
        if app_listening(serial):
            _record_launch(serial, True)
            logfn("MirrorLink service is up")
            # We had to open the app just to start its service.  Leave the
            # phone where it was instead of parking it on the app's UI.
            if top_before and PKG not in top_before:
                _adb_quiet(serial, "shell", "input", "keyevent", "KEYCODE_BACK")
            return True
    logfn("MirrorLink did not open its port; not retrying automatically. "
          "Check notification access on the phone.")
    return False


def ensure_app(serial, logfn=log, force=False):
    """Make sure the companion service is listening.

    Starts MainActivity with the autostart extra only when the app is not
    already running (the service itself is not exported, so shell cannot
    start it directly).  An alive process means the bridge can reconnect on
    its own; relaunching the activity would just show its UI on the phone.
    Failed launches back off for LAUNCH_COOLDOWN so a dead adb link cannot
    turn into a launch loop.  A file lock keeps concurrent callers from
    racing past that check and launching twice.
    """
    if not app_installed(serial):
        logfn("MirrorLink APK is not installed on the phone")
        return False

    if force:
        return _launch_app(serial, logfn)

    with _LaunchLock(serial):
        # Re-check inside the lock: another caller may have launched while
        # this one was waiting for it.
        for _ in range(3):
            if app_listening(serial):
                return True
            time.sleep(0.3)

        if app_running(serial):
            logfn("MirrorLink is already running on the phone; not relaunching")
            return False

        remaining = launch_cooldown_remaining(serial)
        if remaining > 0:
            logfn("MirrorLink launch skipped (%.0fs cooldown left)" % remaining)
            return False

        if _adb_quiet(serial, "get-state", timeout=10).strip() != "device":
            logfn("MirrorLink not launched: phone is not connected")
            return False

        return _launch_app(serial, logfn)


def mime_for_name(name):
    ext = os.path.splitext(name)[1].lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
    }.get(ext, "image/png")


def safe_name(name, fallback="clip.png"):
    base = os.path.basename((name or "").replace("\\", "/"))
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip() or fallback
    if "." not in base:
        base += os.path.splitext(fallback)[1] or ".png"
    return base[:120]


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _clipboard_uri_paths(text):
    """Extract local paths from text/uri-list or GNOME copied-files data."""
    paths = []
    for line in (text or "").replace("\r", "\n").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line in ("copy", "cut"):
            continue
        if line.startswith("file://"):
            parsed = urllib.parse.urlparse(line)
            path = urllib.parse.unquote(parsed.path)
            if parsed.netloc and parsed.netloc not in ("", "localhost"):
                path = f"//{parsed.netloc}{path}"
        elif line.startswith("/"):
            path = line
        else:
            continue
        if path and path not in paths:
            paths.append(path)
    return paths


def _image_from_uri_text(text):
    """Return (mime, bytes) for the first image file in a URI-list."""
    for path in _clipboard_uri_paths(text):
        if os.path.splitext(path)[1].lower() not in IMAGE_EXTS:
            continue
        try:
            if not os.path.isfile(path):
                continue
            if os.path.getsize(path) > MAX_IMAGE_BYTES:
                continue
            with open(path, "rb") as fh:
                data = fh.read(MAX_IMAGE_BYTES + 1)
        except OSError:
            continue
        if data and len(data) <= MAX_IMAGE_BYTES:
            return mime_for_name(path), data
    return None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _run(cmd, timeout=10, binary=False):
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if binary:
            return res.returncode, res.stdout
        return res.returncode, res.stdout.decode("utf-8", "replace")
    except Exception:
        return 1, b"" if binary else ""


# --------------------------------------------------------------------------
# Android side
# --------------------------------------------------------------------------

def resolve_display_id(serial, cache=None, logfn=log):
    """Return the scrcpy virtual display id, or None."""
    if cache is not None and cache.get("value") and time.time() - cache.get("ts", 0) < 10:
        return cache["value"]
    did = None
    out = _adb_quiet(serial, "shell", "dumpsys", "display", timeout=40)
    for pat in (
        r"mUniqueId=virtual:com\.android\.shell,2000,scrcpy",
        r'uniqueId="virtual:com\.android\.shell,2000,scrcpy',
        r'DisplayDeviceInfo\{"scrcpy"',
    ):
        for m in re.finditer(pat, out):
            seg = out[m.start():m.start() + 4000]
            lm = re.search(r"mCurrentLayerStack=(\d+)", seg)
            if lm:
                did = int(lm.group(1))
                break
        if did is not None:
            break
    if did is None:
        out = _adb_quiet(serial, "shell", "dumpsys", "activity", "activities", timeout=40)
        for m in re.finditer(
                r"(?m)^[ \t]*Display #(\d+) \(activities from top to bottom\):(.*?)"
                r"(?=\n[ \t]*Display #|\Z)", out, re.S):
            if "SecondaryDisplayLauncher" in m.group(2):
                did = int(m.group(1))
                break
    if did == 0:
        did = None
    if cache is not None:
        cache["value"] = did
        cache["ts"] = time.time()
    return did


def scrcpy_display_ids(serial):
    """All scrcpy virtual display ids, in Android's own order."""
    out = _adb_quiet(serial, "shell", "dumpsys", "display", timeout=40)
    matches = list(re.finditer(
        r"mUniqueId=virtual:com\.android\.shell,2000,scrcpy", out))
    ids = []
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(out)
        seg = out[match.start():min(end, match.start() + 8000)]
        lm = re.search(r"mCurrentLayerStack=(\d+)", seg)
        if lm:
            did = int(lm.group(1))
            if did and did not in ids:
                ids.append(did)
    return ids


def activity_display_blocks(serial):
    """Map display id -> the activity dump block for that display."""
    out = _adb_quiet(serial, "shell", "dumpsys", "activity", "activities",
                     timeout=40)
    blocks = {}
    current = None
    buf = []

    def flush():
        nonlocal current, buf
        if current is not None:
            blocks[current] = "\n".join(buf)
        current, buf = None, []

    for line in out.splitlines():
        m = re.match(r"\s*Display #(\d+) \(activities from top to bottom\):",
                     line)
        if m:
            flush()
            current = int(m.group(1))
            continue
        if current is None:
            continue
        # The footer and the next top-level dumpsys section contain activities
        # from other displays; anything captured after them is not this
        # display's own list.
        if (re.match(r"\s*Resumed activities in task display areas", line)
                or (line and not line[0].isspace())):
            flush()
            continue
        buf.append(line)
    flush()
    return blocks


def resolve_display_for_package(serial, pkg, logfn=log):
    """Prefer the scrcpy display already showing *pkg*.

    Several app windows each own a virtual display.  Notification opens used
    to take the first scrcpy display, which hijacked whichever app window
    happened to be first.  Prefer the display where *pkg* is the resumed app,
    then one where it still has a task; fall back to the first scrcpy display
    when the app has no window of its own.
    """
    ids = scrcpy_display_ids(serial)
    if not ids:
        return resolve_display_id(serial, None, logfn)
    if pkg:
        blocks = activity_display_blocks(serial)
        pat = re.compile(r"(?:^|[\s=:])" + re.escape(pkg) + r"/")
        # First choice: the app is the resumed/top activity on that display.
        for did in ids:
            for line in (blocks.get(did) or "").splitlines():
                if "topResumedActivity" in line and pat.search(line):
                    return did
        # Next choice: the app merely has a task somewhere on that display.
        for did in ids:
            if pat.search(blocks.get(did) or ""):
                return did
    return ids[0]


def resolve_launcher(serial, pkg):
    out = _adb_quiet(serial, "shell", "cmd", "package", "resolve-activity",
                     "--brief", pkg, timeout=20)
    for line in reversed(out.splitlines()):
        line = line.strip()
        if "/" in line and not line.startswith("priority") and " " not in line:
            return line
    return None


def bring_app_to_display(serial, pkg, display_id, logfn=log):
    """Open *pkg* on the mirror display and prove it is really there.

    A start with an existing task on that display reuses it.  When the app
    only has a task on the phone display, Android ignores the requested
    display; MULTIPLE_TASK is the only way to get a second, independent
    view.  That is the two-view behavior MirrorLink is built around, so use
    it deliberately and verify the result instead of trusting ``am``.
    """
    if not display_id or not pkg:
        return False
    if app_on_display(serial, pkg, display_id):
        return True
    comp = resolve_launcher(serial, pkg)
    if not comp:
        logfn(f"cannot resolve launcher for {pkg}")
        return False
    existing = tasks_on_display(serial, display_id, pkg)
    flags = "0x10000000" if existing else "0x1c000000"
    for _ in range(2):
        _adb_quiet(serial, "shell", "am", "start", "--display",
                   str(display_id), "-f", flags,
                   "-a", "android.intent.action.MAIN",
                   "-c", "android.intent.category.LAUNCHER",
                   "-n", comp, timeout=20)
        if wait_app_on_display(serial, pkg, display_id, 4):
            prune_display_tasks(serial, pkg, display_id)
            logfn(f"opened {comp} on display {display_id}")
            return True
    logfn(f"could not open {pkg} on display {display_id}")
    return False


def raise_mirror(logfn=log, pkg=""):
    """Best-effort raise of the mirror window, preferring *pkg*'s window."""
    if not shutil.which("xdotool"):
        return
    code, out = _run(["xdotool", "search", "--name", "Android Mirror"],
                     timeout=4)
    wids = [w.strip() for w in out.split() if w.strip().isdigit()]
    if not wids:
        return
    target = wids[-1]
    if pkg:
        want = f"Android Mirror — {pkg}"
        for wid in reversed(wids):
            code, name = _run(["xdotool", "getwindowname", wid], timeout=4)
            if code == 0 and name.strip() == want:
                target = wid
                break
    _run(["xdotool", "windowactivate", "--sync", target], timeout=4)


# --------------------------------------------------------------------------
# protocol client
# --------------------------------------------------------------------------

class TokenRejected(RuntimeError):
    pass


class LinkClient:
    FRAME = struct.Struct(">I")

    def __init__(self, serial, token, on_event, on_removed=None, logfn=log):
        self.serial = serial
        self.token = token
        self.on_event = on_event
        self.on_removed = on_removed
        self.log = logfn
        self.device = ""
        self.pkg = ""
        self.sock = None
        self.alive = threading.Event()
        self._reader = None
        self._send_lock = threading.Lock()
        self._cmd_lock = threading.Lock()
        self._ack_q = queue.Queue()
        self._closed = False

    # -- frames ---------------------------------------------------------
    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def _read_frame(self):
        hdr = self._recv_exact(4)
        if hdr is None:
            return None
        (length,) = self.FRAME.unpack(hdr)
        if length <= 0 or length > MAX_FRAME_BYTES:
            raise ConnectionError(f"invalid frame length {length}")
        body = self._recv_exact(length)
        if body is None:
            return None
        return json.loads(body.decode("utf-8"))

    def _write_frame(self, payload):
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if len(data) > MAX_FRAME_BYTES:
            raise ValueError("frame too large")
        with self._send_lock:
            self.sock.sendall(self.FRAME.pack(len(data)) + data)

    # -- connection -----------------------------------------------------
    def connect(self, timeout=8):
        self.sock = socket.create_connection(("127.0.0.1", PORT), timeout=timeout)
        self.sock.settimeout(None)
        self._write_frame({"t": "hello", "v": 1, "token": self.token})
        frame = self._read_frame()
        if frame is None:
            raise ConnectionError("app closed the connection during handshake")
        if frame.get("t") == "hello_ok":
            self.device = frame.get("device", "")
            self.pkg = frame.get("pkg", "")
            self.alive.set()
            self._reader = threading.Thread(
                target=self._read_loop, name="link-reader", daemon=True)
            self._reader.start()
            return frame
        if frame.get("t") == "ack" and frame.get("for") == "hello":
            raise TokenRejected(frame.get("error") or "token rejected")
        raise ConnectionError(f"unexpected handshake reply: {frame}")

    def _read_loop(self):
        try:
            while not self._closed:
                frame = self._read_frame()
                if frame is None:
                    break
                t = frame.get("t")
                if t == "ack":
                    self._ack_q.put(frame)
                elif t == "pong":
                    self._ack_q.put({"t": "ack", "for": "pong", "ok": True})
                elif t == "notification":
                    try:
                        self.on_event(frame)
                    except Exception as exc:
                        self.log(f"notification handler error: {exc}")
                elif t == "notification_removed":
                    if self.on_removed:
                        try:
                            self.on_removed(frame.get("key", ""))
                        except Exception:
                            pass
                else:
                    self.log(f"unknown frame: {t}")
        except Exception as exc:
            if not self._closed:
                self.log(f"reader stopped: {exc}")
        finally:
            self.alive.clear()

    def request(self, payload, ack_for, timeout=12):
        if not self.alive.is_set():
            raise ConnectionError("not connected")
        with self._cmd_lock:
            self._write_frame(payload)
            deadline = time.time() + timeout
            while True:
                remain = deadline - time.time()
                if remain <= 0:
                    raise TimeoutError(f"no ack for {ack_for}")
                try:
                    ack = self._ack_q.get(timeout=remain)
                except queue.Empty:
                    raise TimeoutError(f"no ack for {ack_for}")
                if ack.get("for") == ack_for:
                    return ack
                # stale ack from an earlier timeout: ignore

    def ping(self, timeout=4):
        return self.request({"t": "ping"}, "pong", timeout=timeout)

    def send_image(self, name, mime, data, timeout=25):
        b64 = base64.b64encode(data).decode("ascii")
        return self.request({
            "t": "clipboard_image",
            "name": name,
            "mime": mime,
            "data_b64": b64,
        }, "clipboard_image", timeout=timeout)

    def send_text(self, text):
        return self.request({"t": "clipboard_text", "text": text}, "clipboard_text")

    def open_notification(self, key, display_id):
        return self.request({
            "t": "open_notification",
            "key": key,
            "display_id": int(display_id) if display_id else -1,
        }, "open_notification", timeout=12)

    def dismiss(self, key):
        return self.request({"t": "dismiss_notification", "key": key},
                            "dismiss_notification", timeout=8)

    def paste_now(self):
        return self.request({"t": "paste_now"}, "paste_now", timeout=8)

    def close(self):
        self._closed = True
        self.alive.clear()
        try:
            if self.sock:
                self.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
# notification presentation
# --------------------------------------------------------------------------

_ACTION_NAMES = ("open", "dismiss", "default")


class _Presented:
    def __init__(self, key):
        self.key = key
        self.nid = None
        self.proc = None
        self.event = None
        self.icon = None
        self.created = time.time()
        self.lock = threading.Lock()


class SeenStore:
    """Remembers what was already shown so USB reconnects do not re-spam."""

    MAX_AGE = 24 * 3600

    def __init__(self, path=SEEN_PATH):
        self.path = path
        self._lock = threading.Lock()
        self._data = read_json(path, {}) or {}
        self._dirty = False
        self._stop = threading.Event()
        threading.Thread(target=self._flusher, name="seen-flush",
                         daemon=True).start()

    def duplicate(self, key, digest):
        now = time.time()
        with self._lock:
            rec = self._data.get(key)
            return bool(rec and rec.get("sig") == digest
                        and now - rec.get("ts", 0) < self.MAX_AGE)

    def remember(self, key, digest):
        now = time.time()
        with self._lock:
            self._data[key] = {"sig": digest, "ts": now}
            if len(self._data) > 500:
                oldest = sorted(self._data.items(), key=lambda kv: kv[1].get("ts", 0))
                for k, _ in oldest[: len(self._data) - 400]:
                    self._data.pop(k, None)
            self._dirty = True

    def _flusher(self):
        while not self._stop.wait(2.0):
            self.flush()

    def flush(self):
        with self._lock:
            if not self._dirty:
                return
            data = dict(self._data)
            self._dirty = False
        try:
            write_json_atomic(self.path, data)
        except Exception:
            pass


class NotificationPresenter:
    """Shows Android notifications through notify-send with actions."""

    MAX_VISIBLE = 5

    def __init__(self, on_open, on_dismiss, logfn=log):
        self.on_open = on_open
        self.on_dismiss = on_dismiss
        self.log = logfn
        self._items = {}
        self._lock = threading.Lock()
        self._icons = {}
        self._last_sig = {}
        self.seen = SeenStore()

    # -- icon cache -----------------------------------------------------
    def _icon_path(self, event):
        b64 = event.get("icon_png_b64") or ""
        if not b64:
            return None
        digest = sha(b64.encode("ascii"))[:16]
        path = os.path.join(ICON_DIR, digest + ".png")
        if os.path.exists(path):
            return path
        try:
            data = base64.b64decode(b64)
            with open(path, "wb") as fh:
                fh.write(data)
            return path
        except Exception:
            return None

    # -- notify-send ----------------------------------------------------
    def _spawn(self, args, item, wait=True):
        proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1)
        item.proc = proc

        def reader():
            action = None
            nid = None
            try:
                for line in proc.stdout:
                    line = line.strip()
                    if not line:
                        continue
                    if line.isdigit():
                        nid = int(line)
                        with item.lock:
                            item.nid = nid
                        continue
                    if line in _ACTION_NAMES:
                        action = line
                    elif line != "Wait timeout expired":
                        self.log(f"notify-send: {line}")
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            if action and wait:
                self._handle_action(item, action)

        threading.Thread(target=reader, name="notify-reader", daemon=True).start()

    def _close_nid(self, nid):
        if not nid:
            return
        if shutil.which("gdbus"):
            _run([
                "gdbus", "call", "--session",
                "--dest", "org.freedesktop.Notifications",
                "--object-path", "/org/freedesktop/Notifications",
                "--method", "org.freedesktop.Notifications.CloseNotification",
                f"uint32 {int(nid)}",
            ], timeout=4)

    def _handle_action(self, item, action):
        event = item.event or {}
        with self._lock:
            self._items.pop(item.key, None)
        if action == "dismiss":
            try:
                self.on_dismiss(item.key)
            except Exception:
                pass
            self._close_nid(item.nid)
            return
        if action not in ("open", "default"):
            return
        ok, mode = False, "failed"
        try:
            ok, mode = self.on_open(item.key, event)
        except Exception as exc:
            self.log(f"open failed: {exc}")
        app = event.get("app") or "the app"
        who = event.get("conversation") or event.get("title") or ""
        if ok and mode == "chat":
            body = f"Now in chat with {who}" if who else "Now in the chat"
        elif ok and mode == "phone":
            body = f"Opened {app} on the phone (mirror is off)"
        elif ok:
            body = f"Opened {app} in the mirror"
        else:
            body = "Could not open it - is the mirror running?"
        replace_id = item.nid
        if ok:
            # The app is in the mirror now; retire the desktop notification
            # instead of leaving a stale popup behind.
            try:
                if item.proc and item.proc.poll() is None:
                    item.proc.kill()
            except Exception:
                pass
            self._close_nid(item.nid)
            replace_id = None
        self._toast(
            "MirrorLink", body,
            replace_id=replace_id, expire=6000, icon=item.icon,
            app_name=app)

    def _toast(self, title, body, replace_id=None, expire=4000,
               icon=None, app_name="MirrorLink", urgency="normal"):
        args = ["notify-send", "--app-name", app_name,
                "--urgency", urgency, "--expire-time", str(expire)]
        if replace_id:
            args += ["--replace-id", str(replace_id)]
        if icon:
            args += ["--icon", icon]
        args += [title, body]
        subprocess.Popen(args, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)

    def close_all(self):
        self.seen.flush()
        with self._lock:
            items = list(self._items.values())
            self._items.clear()
        for item in items:
            try:
                if item.proc and item.proc.poll() is None:
                    item.proc.kill()
            except Exception:
                pass
            self._close_nid(item.nid)

    # -- public ---------------------------------------------------------
    def show(self, event):
        pkg = event.get("pkg") or ""
        if pkg in (PKG, "android", "com.android.systemui"):
            return
        category = (event.get("category") or "").lower()
        ongoing = bool(event.get("ongoing"))
        if ongoing and category not in ("msg", "call", "email", "social", "event"):
            # media players, sync progress, ...
            return
        title = event.get("title") or ""
        text = event.get("text") or ""
        big = event.get("big_text") or ""
        messages = event.get("messages") or []
        if not text and messages:
            last = messages[-1]
            text = last.get("text") or ""
        if not text and big:
            text = big.splitlines()[0]
        if not text:
            return
        app = event.get("app") or pkg or "App"
        who = event.get("conversation") or title or app
        headline = app if who == app else f"{app} · {who}"
        body = text.strip()
        if len(body) > 350:
            body = body[:347] + "..."

        sig = (headline, body, event.get("time"))
        key = event.get("key") or headline
        digest = sha(json.dumps(sig, default=str).encode("utf-8"))
        if self.seen.duplicate(key, digest):
            return
        with self._lock:
            if self._last_sig.get(key) == sig:
                return
            self._last_sig[key] = sig
            old = self._items.get(key)
            if old:
                self._items.pop(key, None)
        self.seen.remember(key, digest)
        replace_id = None
        if old:
            try:
                if old.proc and old.proc.poll() is None:
                    old.proc.kill()
            except Exception:
                pass
            replace_id = old.nid
        item = _Presented(key)
        item.event = event
        item.icon = self._icon_path(event)
        evicted = None
        with self._lock:
            self._items[key] = item
            if len(self._items) > self.MAX_VISIBLE:
                oldest = min(self._items.values(), key=lambda it: it.created)
                if oldest is not item:
                    evicted = self._items.pop(oldest.key, None)
        if evicted:
            try:
                if evicted.proc and evicted.proc.poll() is None:
                    evicted.proc.kill()
            except Exception:
                pass
            self._close_nid(evicted.nid)

        is_chat = bool(event.get("conversation")) or category in (
            "msg", "email", "social", "call")
        open_label = "Open chat" if is_chat else "Open"
        args = ["notify-send", "--app-name", app,
                "--urgency", "low" if ongoing else "normal",
                "--expire-time", "15000",
                "--print-id", "--wait",
                f"--action=default={open_label}",
                f"--action=open={open_label}",
                "--action=dismiss=Dismiss"]
        if replace_id:
            args += ["--replace-id", str(replace_id)]
        if item.icon:
            args += ["--icon", item.icon]
        args += [headline, body]
        try:
            self._spawn(args, item)
        except Exception as exc:
            self.log(f"notify-send failed: {exc}")

    def removed(self, key):
        with self._lock:
            item = self._items.pop(key, None)
        if not item:
            return
        try:
            if item.proc and item.proc.poll() is None:
                item.proc.kill()
        except Exception:
            pass
        self._close_nid(item.nid)

    def find(self, key):
        with self._lock:
            item = self._items.get(key)
            return item.event if item else None

    def keys(self):
        with self._lock:
            return list(self._items.keys())

    def nid_for(self, key):
        with self._lock:
            item = self._items.get(key)
            return item.nid if item else None

    def simulate_action(self, key, action="open"):
        with self._lock:
            item = self._items.get(key)
        if not item:
            return False
        self._handle_action(item, action)
        return True


# --------------------------------------------------------------------------
# clipboard watcher
# --------------------------------------------------------------------------

class ClipboardWatcher(threading.Thread):
    def __init__(self, daemon, interval=0.4):
        super().__init__(name="clip-watch", daemon=True)
        self.daemon_bridge = daemon
        self.interval = interval
        self._stop = threading.Event()
        self._last = None

    def stop(self):
        self._stop.set()

    def _wayland(self):
        if not os.environ.get("WAYLAND_DISPLAY"):
            return None
        if not shutil.which("wl-paste"):
            return None
        code, types = _run(["wl-paste", "--list-types"], timeout=2)
        if code != 0:
            return None
        for mime in ("image/png", "image/jpeg", "image/webp", "image/gif"):
            if mime in types:
                code, data = _run(["wl-paste", "--no-newline", "--type", mime],
                                  timeout=4, binary=True)
                if code == 0 and data:
                    return mime, data
        # Files/Nautilus exposes a copied picture as a file URI, not as
        # image/png.  Read the image file itself so copying a photo still
        # lands on the phone clipboard.
        for mime in ("text/uri-list", "x-special/gnome-copied-files"):
            if mime not in types:
                continue
            code, raw = _run(["wl-paste", "--no-newline", "--type", mime],
                             timeout=3)
            if code == 0 and raw:
                got = _image_from_uri_text(raw)
                if got:
                    return got
        return None

    def _x11(self):
        if not os.environ.get("DISPLAY") or not shutil.which("xclip"):
            return None
        code, types = _run(
            ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
            timeout=2)
        if code != 0:
            return None
        for mime in ("image/png", "image/jpeg", "image/webp", "image/gif"):
            if mime in types:
                code, data = _run(
                    ["xclip", "-selection", "clipboard", "-t", mime, "-o"],
                    timeout=4, binary=True)
                if code == 0 and data:
                    return mime, data
        for mime in ("text/uri-list", "x-special/gnome-copied-files"):
            if mime not in types:
                continue
            code, raw = _run(
                ["xclip", "-selection", "clipboard", "-t", mime, "-o"],
                timeout=3)
            if code == 0 and raw:
                got = _image_from_uri_text(raw)
                if got:
                    return got
        return None

    def _read(self):
        got = self._wayland()
        if got is None:
            got = self._x11()
        return got

    def run(self):
        while not self._stop.is_set():
            try:
                if self.daemon_bridge.connected():
                    got = self._read()
                    if got:
                        mime, data = got
                        digest = sha(data)
                        if digest != self._last:
                            self._last = digest
                            self.daemon_bridge.send_clipboard_image(
                                data, mime, "clip-" + time.strftime("%Y%m%d-%H%M%S"))
            except Exception as exc:
                log(f"clipboard watcher: {exc}")
            self._stop.wait(self.interval)


# --------------------------------------------------------------------------
# daemon
# --------------------------------------------------------------------------

class BridgeDaemon:
    def __init__(self, serial, token=None, logfn=log):
        self.serial = serial
        self.token = token or load_token()
        self.log = logfn
        self.client = None
        self.stop_event = threading.Event()
        self.presenter = NotificationPresenter(self.open_key, self.dismiss_key, logfn)
        self._display_cache = {}
        self._status_lock = threading.Lock()
        self._status = {
            "pid": os.getpid(),
            "serial": serial,
            "connected": False,
            "device": "",
            "pkg": "",
            "since": None,
            "last_event": None,
            "last_error": None,
            "display_id": None,
            "images_sent": 0,
            "notifications": 0,
        }
        self._write_status()
        self.watcher = ClipboardWatcher(self)
        self._last_app_probe = 0.0

    # -- status ---------------------------------------------------------
    def _write_status(self, **updates):
        with self._status_lock:
            self._status.update(updates)
            payload = dict(self._status)
        write_json_atomic(STATUS_PATH, payload)

    def status(self):
        with self._status_lock:
            return dict(self._status)

    def connected(self):
        return bool(self.client and self.client.alive.is_set())

    # -- lifecycle ------------------------------------------------------
    def run(self):
        _ensure_dirs()
        write_json_atomic(PID_PATH, {
            "pid": os.getpid(), "serial": self.serial, "started": time.time()})
        self._write_status(connected=False, since=None)
        control = ControlServer(self)
        control.start()
        self.watcher.start()
        log(f"bridge started for {self.serial}")
        backoff = 1.0
        try:
            while not self.stop_event.is_set():
                try:
                    live_serial = ensure_transport(self.serial, self.log)
                    if live_serial != self.serial:
                        self.serial = live_serial
                        self._display_cache.clear()
                        pid_payload = read_json(PID_PATH, {}) or {}
                        pid_payload.update({"pid": os.getpid(),
                                            "serial": self.serial})
                        pid_payload.setdefault("started", time.time())
                        write_json_atomic(PID_PATH, pid_payload)
                        self._write_status(serial=self.serial, display_id=None)
                    ensure_forward(self.serial)
                    if not app_listening(self.serial):
                        now = time.time()
                        if now - self._last_app_probe > 30:
                            self._last_app_probe = now
                            ensure_app(self.serial, self.log)
                    client = LinkClient(
                        self.serial, self.token,
                        self.on_notification, self.on_removed, self.log)
                    client.connect()
                    self.client = client
                    self._write_status(
                        connected=True, since=time.time(),
                        device=client.device, pkg=client.pkg,
                        last_error=None)
                    log(f"connected to {client.device} ({client.pkg})")
                    self._watch_loop(client)
                except TokenRejected:
                    self._write_status(
                        connected=False,
                        last_error="token rejected - reset pairing on the phone")
                    log("token rejected. On the phone open MirrorLink and use "
                        "'Reset pairing' (or run: scrcx link reset).")
                    # keep running: the user may reset pairing while we wait
                    self.stop_event.wait(5)
                except Exception as exc:
                    self._write_status(connected=False, last_error=str(exc))
                    log(f"connect failed: {exc}")
                    self.stop_event.wait(backoff)
                    backoff = min(backoff * 2, 10.0)
                    continue
                finally:
                    if self.client:
                        self.client.close()
                        self.client = None
                    self._write_status(connected=False)
                    backoff = 1.0
        finally:
            self.presenter.close_all()
            control.stop()
            self.watcher.stop()
            for path in (PID_PATH, SOCKET_PATH):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            log("bridge stopped")

    def _watch_loop(self, client):
        last_ping = 0.0
        while not self.stop_event.is_set() and client.alive.is_set():
            time.sleep(1.0)
            if time.time() - last_ping > 25:
                last_ping = time.time()
                try:
                    client.ping(timeout=6)
                except Exception as exc:
                    log(f"ping failed: {exc}")
                    break

    def stop(self):
        self.stop_event.set()

    # -- notification events -------------------------------------------
    def on_notification(self, event):
        try:
            self.presenter.show(event)
        except Exception as exc:
            log(f"presenter error: {exc}")
        self._write_status(last_event=time.time(),
                           notifications=self.status().get("notifications", 0) + 1)

    def on_removed(self, key):
        self.presenter.removed(key)

    # -- actions --------------------------------------------------------
    def open_key(self, key, event=None):
        if not self.connected():
            return False, "failed"
        event = event or self.presenter.find(key) or {}
        pkg = event.get("pkg") or ""
        if not pkg:
            info = notification_request_intent(self.serial, key)
            pkg = (info or {}).get("pkg") or ""
        # Use the app's own mirror window when it has one.  With several
        # windows open, taking the first scrcpy display opened the app in
        # whichever window happened to be first.
        did = resolve_display_for_package(self.serial, pkg, self.log)
        if did is None:
            # A dumpsys read during display transition can miss it; retry once
            # before concluding there is no mirror.
            did = resolve_display_for_package(self.serial, pkg, self.log)
        self._write_status(display_id=did)
        is_chat = bool(event.get("conversation")) or (
            event.get("category") or "").lower() in ("msg", "email", "social", "call")
        # Pre-open on the mirror so the notification PendingIntent is allowed
        # to start its activity there. bring_app_to_display verifies the app
        # is actually visible; a log line alone is not proof.
        if did and pkg and not app_on_display(self.serial, pkg, did):
            bring_app_to_display(self.serial, pkg, did, self.log)
        try:
            ack = self.client.open_notification(key, did)
        except Exception as exc:
            log(f"open_notification failed: {exc}")
            ack = {"ok": False, "error": str(exc)}
        detail = ack.get("detail") or ""
        error = ack.get("error") or ""
        log(f"companion open {pkg or key}: {detail or error or 'unknown'}"
            + (f" ({error})" if error and detail and detail != error else ""))
        if ack.get("ok") and not did:
            # No mirror is running: the app opened on the phone itself.
            return True, "phone"
        if ack.get("ok") and detail == "pending-intent-display":
            if wait_app_on_display(self.serial, pkg, did, 4):
                raise_mirror(self.log, pkg)
                return True, "chat" if is_chat else "app"
            log(f"notification intent did not reach display {did}: {pkg}")
        # The companion stores PendingIntents in memory; an app update or a
        # removal race can drop one. Read the same notification intent from
        # Android and start it as shell, bypassing the background-start check.
        if did and launch_notification_intent(self.serial, key, did, pkg,
                                              self.log):
            raise_mirror(self.log, pkg)
            return True, "chat" if is_chat else "app"
        if did and pkg and bring_app_to_display(self.serial, pkg, did,
                                                self.log):
            raise_mirror(self.log, pkg)
            return True, "app"
        if ack.get("ok"):
            # It launched somewhere (normally the phone display).
            return True, "phone"
        log(f"open failed for {key}: {error or 'no launchable intent'}")
        return False, "failed"

    def dismiss_key(self, key):
        if not self.connected():
            return
        try:
            self.client.dismiss(key)
        except Exception:
            pass

    def paste_now(self):
        if not self.connected():
            return False
        try:
            ack = self.client.paste_now()
            return bool(ack.get("ok"))
        except Exception:
            return False

    # -- clipboard ------------------------------------------------------
    def _prepare_image(self, data, mime):
        if len(data) <= CLIPBOARD_MAX_BYTES:
            return data, mime
        try:
            from PIL import Image
        except Exception:
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError("image is too large and Pillow is unavailable")
            return data, mime
        im = Image.open(io.BytesIO(data))
        im.thumbnail((4096, 4096))
        out = io.BytesIO()
        if mime == "image/jpeg" or im.mode in ("RGB", "L"):
            im.convert("RGB").save(out, format="JPEG", quality=88, optimize=True)
            return out.getvalue(), "image/jpeg"
        im.save(out, format="PNG", optimize=True)
        return out.getvalue(), "image/png"

    def send_clipboard_image(self, data, mime, name="clip.png", source="clipboard"):
        if not self.connected():
            return {"ok": False, "error": "not connected"}
        try:
            data, mime = self._prepare_image(data, mime)
        except Exception as exc:
            log(f"image rejected: {exc}")
            return {"ok": False, "error": str(exc)}
        if len(data) > MAX_IMAGE_BYTES:
            log("image rejected: over 20 MiB")
            return {"ok": False, "error": "over 20 MiB"}
        ext = {"image/png": ".png", "image/jpeg": ".jpg",
               "image/webp": ".webp", "image/gif": ".gif"}.get(mime)
        if ext and not os.path.splitext(name)[1]:
            name += ext
        name = safe_name(name, "clip.png")
        t0 = time.time()
        try:
            ack = self.client.send_image(name, mime, data)
        except Exception as exc:
            log(f"send image failed: {exc}")
            return {"ok": False, "error": str(exc)}
        if ack.get("ok"):
            log(f"image {name} -> phone clipboard ({len(data)} bytes, "
                f"{time.time() - t0:.2f}s)")
            self._write_status(images_sent=self.status().get("images_sent", 0) + 1)
            if source == "clipboard":
                self.presenter._toast("MirrorLink", "Image copied to phone clipboard",
                                      urgency="low", expire=2200)
            if AUTOPASTE:
                time.sleep(0.35)
                self.paste_now()
        else:
            log(f"image rejected by app: {ack.get('error')}")
        return ack

    def send_image_file(self, path):
        with open(path, "rb") as fh:
            data = fh.read()
        return self.send_clipboard_image(
            data, mime_for_name(path), os.path.basename(path), "cli")

    def notify_test(self):
        return post_test_notification(self.serial)


# --------------------------------------------------------------------------
# local control socket (CLI -> daemon)
# --------------------------------------------------------------------------

class ControlServer(threading.Thread):
    def __init__(self, daemon):
        super().__init__(name="link-control", daemon=True)
        self.daemon_bridge = daemon
        self.sock = None
        self._stop = threading.Event()

    def start(self):
        _ensure_dirs()
        try:
            os.unlink(SOCKET_PATH)
        except OSError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(SOCKET_PATH)
        os.chmod(SOCKET_PATH, 0o600)
        s.listen(8)
        s.settimeout(1.0)
        self.sock = s
        super().start()

    def run(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(30)
            buf = b""
            while b"\n" not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            line = buf.split(b"\n", 1)[0]
            req = json.loads(line.decode("utf-8"))
            cmd = req.get("cmd")
            d = self.daemon_bridge
            if cmd == "status":
                reply = {"ok": True, "status": d.status(), "live": d.connected()}
            elif cmd == "keys":
                reply = {"ok": True, "keys": d.presenter.keys()}
            elif cmd == "nid":
                reply = {"ok": True,
                         "nid": d.presenter.nid_for(req.get("key", ""))}
            elif cmd == "send-image":
                reply = d.send_image_file(req["path"])
            elif cmd == "open-key":
                ok, mode = d.open_key(req.get("key", ""), req.get("event"))
                reply = {"ok": ok, "detail": mode}
            elif cmd == "simulate-open":
                reply = {"ok": d.presenter.simulate_action(
                    req.get("key", ""), "open")}
            elif cmd == "force-show":
                d.presenter.show(req.get("event") or {})
                reply = {"ok": True}
            elif cmd == "notify-test":
                reply = d.notify_test()
            elif cmd == "paste":
                reply = {"ok": d.paste_now()}
            elif cmd == "stop":
                reply = {"ok": True}
                conn.sendall(json.dumps(reply).encode() + b"\n")
                d.stop()
                return
            else:
                reply = {"ok": False, "error": "unknown command"}
            conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")
        except Exception as exc:
            try:
                conn.sendall(json.dumps({"ok": False, "error": str(exc)}).encode() + b"\n")
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


def control_call(payload, timeout=40):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(SOCKET_PATH)
    s.sendall(json.dumps(payload).encode("utf-8") + b"\n")
    buf = b""
    while b"\n" not in buf:
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
    s.close()
    return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))


# --------------------------------------------------------------------------
# command-line entry points
# --------------------------------------------------------------------------

def daemon_pid():
    info = read_json(PID_PATH, {}) or {}
    pid = int(info.get("pid") or 0)
    if pid <= 0:
        return 0
    try:
        os.kill(pid, 0)
    except OSError:
        return 0
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmd = fh.read().decode("utf-8", "replace")
        if "scrcx.companion" not in cmd:
            return 0
    except Exception:
        pass
    return pid


def daemon_serial():
    """Serial the running bridge is using, even if USB is now gone."""
    if not daemon_pid():
        return ""
    info = read_json(PID_PATH, {}) or {}
    return info.get("serial") or ""


def start(serial, foreground=False):
    _ensure_dirs()
    token = load_token()
    if not app_installed(serial):
        print(f"MirrorLink ({PKG}) is not installed on {serial}.")
        print("Install it first: scripts/install-companion.sh")
        return 1
    pid = daemon_pid()
    if pid:
        print(f"MirrorLink bridge already running (pid {pid}).")
        print_status(serial)
        return 0
    ensure_forward(serial)
    ensure_app(serial)
    if foreground:
        BridgeDaemon(serial, token).run()
        return 0
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = root + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("PYTHONUNBUFFERED", "1")
    with open(LOG_PATH, "ab") as logf:
        proc = subprocess.Popen(
            [sys.executable, "-m", "scrcx.companion", "serve", "--serial", serial],
            cwd=root, env=env, stdout=logf, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(20):
        time.sleep(0.25)
        if daemon_pid() or os.path.exists(SOCKET_PATH):
            break
    if daemon_pid():
        print(f"MirrorLink bridge started (pid {proc.pid}); log: {LOG_PATH}")
        time.sleep(0.4)
        print_status(serial)
        return 0
    print("Bridge failed to start; see log:", LOG_PATH)
    return 1


def stop(serial=None):
    try:
        control_call({"cmd": "stop"}, timeout=3)
    except Exception:
        pass
    pid = daemon_pid()
    if not pid:
        print("MirrorLink bridge is not running.")
        return 0
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    for _ in range(30):
        time.sleep(0.15)
        try:
            os.kill(pid, 0)
        except OSError:
            break
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    for path in (PID_PATH, SOCKET_PATH):
        try:
            os.unlink(path)
        except OSError:
            pass
    print("MirrorLink bridge stopped.")
    return 0


def print_status(serial=None):
    pid = daemon_pid()
    status = read_json(STATUS_PATH, {}) or {}
    if not pid:
        print("MirrorLink bridge: stopped")
    else:
        print(f"MirrorLink bridge: running (pid {pid})")
    if status:
        print(f"  device:      {status.get('device') or '-'}")
        print(f"  connected:   {'yes' if status.get('connected') else 'no'}")
        print(f"  display id:  {status.get('display_id') or '-'}")
        print(f"  images sent: {status.get('images_sent', 0)}")
        print(f"  notes seen:  {status.get('notifications', 0)}")
        if status.get("last_error"):
            print(f"  last error:  {status['last_error']}")
    if serial and pid:
        did = resolve_display_id(serial)
        print(f"  mirror display now: {did if did is not None else 'not running'}")
    return 0 if pid else 1


def one_shot_image(serial, path):
    if not os.path.exists(path):
        print("No such file:", path)
        return 1
    if os.path.exists(SOCKET_PATH) and daemon_pid():
        try:
            reply = control_call({"cmd": "send-image", "path": os.path.abspath(path)})
            print(json.dumps(reply, indent=2))
            return 0 if reply.get("ok") else 1
        except Exception as exc:
            print("daemon call failed, falling back to direct send:", exc)
    if not ensure_app(serial):
        return 1
    token = load_token()
    client = LinkClient(serial, token, lambda ev: None)
    client.connect()
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        ack = client.send_image(os.path.basename(path), mime_for_name(path), data)
        print(json.dumps(ack, indent=2))
        return 0 if ack.get("ok") else 1
    finally:
        client.close()


def post_test_notification(serial, text="MirrorLink test notification from the PC"):
    _adb_quiet(serial, "shell", "cmd", "notification", "post",
               "-S", "bigtext", "-t", "MirrorLink",
               "mirrorlink-test", text, timeout=15)
    return {"ok": True, "detail": "notification posted"}


def make_test_png(width=480, height=270):
    """Small gradient PNG without external libraries."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw += bytes((30 + (x * 200 // width),
                          60 + (y * 150 // height),
                          180, 255))
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))


def test(serial):
    ok = True
    ensure_forward(serial)
    if not ensure_app(serial):
        return 1
    # image through the daemon when available, otherwise direct
    if os.path.exists(SOCKET_PATH) and daemon_pid():
        try:
            reply = control_call({"cmd": "send-image",
                                  "path": _write_test_image()})
            print("image:", json.dumps(reply))
            ok = ok and bool(reply.get("ok"))
            reply = control_call({"cmd": "notify-test"})
            print("notification:", json.dumps(reply))
        except Exception as exc:
            print("daemon test failed:", exc)
            ok = False
    else:
        token = load_token()
        client = LinkClient(serial, token, lambda ev: None)
        client.connect()
        try:
            ack = client.send_image("mirrorlink-test.png", "image/png",
                                    make_test_png())
            print("image:", json.dumps(ack))
            ok = ok and bool(ack.get("ok"))
        finally:
            client.close()
        _adb_quiet(serial, "shell", "cmd", "notification", "post",
                   "-S", "bigtext", "-t", "MirrorLink",
                   "mirrorlink-test", "MirrorLink test notification", timeout=15)
    if not os.path.exists(SOCKET_PATH):
        print("(bridge not running: notifications are not mirrored)")
    return 0 if ok else 1


def _write_test_image():
    path = os.path.join(STATE_DIR, "mirrorlink-test.png")
    with open(path, "wb") as fh:
        fh.write(make_test_png())
    return path


def reset_pairing(serial):
    stop(serial)
    _adb_quiet(serial, "shell", "pm", "clear", PKG, timeout=20)
    # Explicit reset: start once even if a previous failed launch is cooling
    # down, because pm clear just killed the app.
    ensure_app(serial, force=True)
    print("Pairing cleared. Start the bridge again; it will pair on first hello.")
    return 0


def serve(serial):
    daemon = BridgeDaemon(serial)
    def _sig(_signum, _frame):
        daemon.stop()
    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    daemon.run()
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="scrcx.companion")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--serial", required=True)
    s = sub.add_parser("start")
    s.add_argument("--serial")
    s.add_argument("--foreground", action="store_true")
    s = sub.add_parser("stop")
    s.add_argument("--serial")
    s = sub.add_parser("status")
    s.add_argument("--serial")
    s = sub.add_parser("test")
    s.add_argument("--serial")
    s = sub.add_parser("clipboard-image")
    s.add_argument("path")
    s.add_argument("--serial")
    s = sub.add_parser("reset")
    s.add_argument("--serial")
    args = p.parse_args(argv)
    serial = pick_serial(getattr(args, "serial", None)) if args.cmd != "serve" else args.serial
    if args.cmd == "serve":
        return serve(serial)
    if args.cmd == "start":
        return start(serial, foreground=args.foreground)
    if args.cmd == "stop":
        return stop(serial)
    if args.cmd == "status":
        return print_status(serial)
    if args.cmd == "test":
        return test(serial)
    if args.cmd == "clipboard-image":
        return one_shot_image(serial, args.path)
    if args.cmd == "reset":
        return reset_pairing(serial)
    return 1


if __name__ == "__main__":
    sys.exit(main())
