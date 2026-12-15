"""Desktop → phone drag and drop for the framed mirror.

Tk has no XDND support, and KWin (Wayland) sends XDND messages only to the
X11 *top-level* window, which Tk owns.  So we:

* advertise ``XdndAware`` on the Tk toplevel,
* tap the ClientMessage events delivered to it with the X RECORD extension
  (Tk still ignores them; we do not change the window or its input shape),
* answer XdndStatus / XdndFinished and fetch ``text/uri-list`` ourselves.

Dropped files and folders are pushed with the bundled adb to ``/sdcard/TEMP``.
A single regular file is then shared with the Android app currently open on
the mirrored virtual display using ACTION_SEND — the same intent the Android
share sheet uses (e.g. WhatsApp's contact picker).  Everything in TEMP is
owned by the mirror and is deleted after a grace period, so drops never fill
the phone's storage.
"""

import json
import mimetypes
import os
import queue
import re
import shlex
import struct
import subprocess
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from Xlib import X, display, protocol
from Xlib.ext import record

# Dedicated staging folder.  It belongs to the mirror, so every file dropped
# there can be removed on schedule without risking the user's own files.
PUSH_DIR = "/sdcard/TEMP"
CONTENT_AUTHORITY = "com.android.externalstorage.documents"
# The system shell app exposes a FileProvider whose ``bugreports/`` root is
# backed by device-encrypted storage.  Copying a dropped file there lets us
# hand out an instantly-resolvable content:// URI with no MediaStore lookup.
PROVIDER_ROOT = "/data/user_de/0/com.android.shell/files/bugreports/scrcx-share"
PROVIDER_URI = "content://com.android.shell/bugreports/scrcx-share"
# Dropped files are only needed long enough for the target app to read them.
# Keep a grace period, then remove both copies so phone storage does not fill.
CLEANUP_DELAY = int(os.environ.get("SCRCX_DND_KEEP_SECONDS", "900"))
STATE_DIR = os.path.expanduser("~/.local/state/scrcx")

FD_URI_LIST = 0
FD_TEXT = 1


def _atom(d, name):
    return d.intern_atom(name)


def set_xdnd_aware(window_ids):
    """Make the Tk toplevel a valid XDND 5 target."""
    d = display.Display()
    try:
        aware = _atom(d, "XdndAware")
        atom_type = _atom(d, "ATOM")
        for wid in window_ids:
            try:
                win = d.create_resource_object("window", int(wid))
                win.change_property(aware, atom_type, 32, [5])
            except Exception:
                pass
        d.sync()
    finally:
        d.close()


def clear_xdnd_aware(window_ids):
    """Disable scrcpy's native XDND so every drop goes through our handler."""
    d = display.Display()
    try:
        aware = _atom(d, "XdndAware")
        for wid in window_ids:
            try:
                win = d.create_resource_object("window", int(wid))
                win.delete_property(aware)
            except Exception:
                pass
        d.sync()
    finally:
        d.close()


def file_uri_list(raw):
    """Decode an XDND text/uri-list payload into local paths."""
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", "replace")
    else:
        text = str(raw)
    text = text.replace("\x00", "")
    paths = []
    seen = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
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
        if path and path not in seen:
            seen.add(path)
            paths.append(path)
    return paths


class DropListener:
    """Watch XDND ClientMessages delivered to the mirror's toplevel window.

    Runs an X RECORD context on a daemon thread.  The callback receives the
    event bytes before/independent of Tk, replies to the drag source directly
    and fetches the URI list from the source selection.
    """

    def __init__(self, window_ids, on_paths, log=print):
        self.window_ids = [int(w) for w in window_ids if w]
        self.targets = set(self.window_ids)
        self.on_paths = on_paths
        self.log = log
        self._thread = None
        self._source = 0
        self._version = 0
        self._target_atom = None
        self._d = None
        self._pd = None
        self._req = None
        self._atoms = {}

    def start(self):
        if not self.window_ids:
            raise RuntimeError("no window id for XDND")
        set_xdnd_aware(self.window_ids)
        self._thread = threading.Thread(target=self._run, name="xdnd", daemon=True)
        self._thread.start()

    def stop(self):
        """Stop answering drops (the daemon record thread ends with the app)."""
        self.targets.clear()

    # -- record stream -------------------------------------------------

    def _run(self):
        d = display.Display()
        d.set_error_handler(lambda *args: None)
        self._d = d
        # XDND replies and the selection fetch run on a second connection:
        # making synchronous requests on the recording connection from inside
        # the record callback would interleave with the record stream.
        pd = display.Display()
        pd.set_error_handler(lambda *args: None)
        self._pd = pd
        names = [
            "XdndEnter", "XdndPosition", "XdndStatus", "XdndLeave",
            "XdndDrop", "XdndFinished", "XdndSelection", "XdndActionCopy",
            "XdndTypeList", "text/uri-list", "text/plain", "UTF8_STRING",
            "application/x-kde4-urilist", "ATOM", "SCRCX_DND",
        ]
        self._atoms = {n: _atom(pd, n) for n in names}
        self._preferred = [
            self._atoms["text/uri-list"],
            self._atoms["application/x-kde4-urilist"],
            self._atoms["text/plain"],
            self._atoms["UTF8_STRING"],
        ]
        try:
            self._req = pd.screen().root.create_window(
                -10, -10, 1, 1, 0, 0, X.InputOnly, X.CopyFromParent,
                event_mask=X.PropertyChangeMask)
            self._req.map()
            pd.flush()
        except Exception:
            self._req = None
        ranges = [{
            "core_requests": (0, 0),
            "core_replies": (0, 0),
            "ext_requests": (0, 0, 0, 0),
            "ext_replies": (0, 0, 0, 0),
            "delivered_events": (X.ClientMessage, X.ClientMessage),
            "device_events": (0, 0),
            "errors": (0, 0),
            "client_started": False,
            "client_died": False,
        }]
        ctx = d.record_create_context(0, [record.AllClients], ranges)
        self.log("[dnd] listening for drops")
        d.record_enable_context(ctx, self._record_cb)
        d.close()

    def _record_cb(self, r):
        try:
            if r.category != record.FromServer:
                return
            data = r.data
            if len(data) < 32 or (data[0] & 0x7F) != X.ClientMessage:
                return
            window = struct.unpack_from("<I", data, 4)[0]
            if window not in self.targets:
                return
            mtype = struct.unpack_from("<I", data, 8)[0]
            vals = list(struct.unpack_from("<5I", data, 12))
        except Exception:
            return

        A = self._atoms
        try:
            if mtype == A["XdndEnter"]:
                self._on_enter(vals)
            elif mtype == A["XdndPosition"]:
                self._on_position(window, vals)
            elif mtype == A["XdndDrop"]:
                self._on_drop(window, vals)
            elif mtype == A["XdndLeave"]:
                self._source = 0
                self._target_atom = None
        except Exception as exc:
            self.log(f"[dnd] {exc}")
            self._source = 0
            self._target_atom = None

    # -- protocol ------------------------------------------------------

    def _on_enter(self, vals):
        d = self._pd
        A = self._atoms
        source = vals[0]
        self._source = source
        self._version = (vals[1] >> 24) & 0xFF
        types = [t for t in vals[2:5] if t]
        if vals[1] & 1:
            try:
                swin = d.create_resource_object("window", source)
                prop = swin.get_full_property(A["XdndTypeList"], X.AnyPropertyType)
                if prop is not None and prop.value:
                    types = [int(t) for t in prop.value]
            except Exception:
                pass
        self._target_atom = next((t for t in self._preferred if t in types), None)
        self.log(f"[dnd] enter source={source} version={self._version} types={len(types)}")

    def _on_position(self, window, vals):
        A = self._atoms
        accept = 1 if self._target_atom else 0
        self._send(self._source, A["XdndStatus"], [
            window, accept, 0, 0, A["XdndActionCopy"] if accept else 0,
        ])

    def _on_drop(self, window, vals):
        d = self._pd
        A = self._atoms
        source = self._source or vals[0]
        if not self._target_atom or not source:
            self._send(source, A["XdndFinished"], [window, 0, 0, 0, 0])
            return
        t = vals[2] or X.CurrentTime
        prop = A["SCRCX_DND"]
        raw = None
        if self._req is not None:
            try:
                self._req.convert_selection(
                    A["XdndSelection"], self._target_atom, prop, t)
                d.flush()
            except Exception:
                pass
            deadline = time.time() + 8.0
            while time.time() < deadline:
                try:
                    got = self._req.get_full_property(prop, X.AnyPropertyType)
                except Exception:
                    got = None
                if got is not None:
                    raw = got.value
                    break
                time.sleep(0.04)
            try:
                self._req.delete_property(prop)
            except Exception:
                pass
        paths = file_uri_list(raw) if raw else []
        self._send(source, A["XdndFinished"], [
            window, 1 if paths else 0, A["XdndActionCopy"], 0, 0,
        ])
        self._source = 0
        self._target_atom = None
        if paths:
            self.log(f"[dnd] dropped {paths}")
            try:
                self.on_paths(paths)
            except Exception as exc:
                self.log(f"[dnd] handler failed: {exc}")

    def _send(self, wid, atom, vals):
        if not wid:
            return
        d = self._pd
        try:
            data = list(vals) + [0] * (5 - len(vals))
            win = d.create_resource_object("window", int(wid))
            ev = protocol.event.ClientMessage(
                window=win, client_type=atom, data=(32, data))
            win.send_event(ev, event_mask=0)
            d.flush()
        except Exception:
            pass


class PushManager:
    """Push dropped paths to the phone and share the first file with the app."""

    def __init__(self, serial, adb, on_status, log=print, display_id=None):
        self.serial = serial
        self.adb = adb
        self.on_status = on_status
        self.log = log
        self._queue = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()
        # This mirror's own virtual display, read from scrcpy's startup log.
        # Without it, several app windows all resolve to the first scrcpy
        # display and drops land in the wrong app.
        self._fixed_display_id = (
            int(display_id) if display_id is not None else None)
        self._display_cache = None
        self._display_cache_time = 0.0
        self._pending = []
        self._pending_lock = threading.Lock()
        self._cleanup_thread = None
        self._state_file = os.path.join(
            STATE_DIR, f"dnd-pending-{serial}.json")

    def submit(self, paths):
        paths = [os.path.abspath(p) for p in paths if p]
        if not paths:
            return
        with self._lock:
            self._queue.put(paths)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="push", daemon=True)
                self._thread.start()

    def prefetch(self):
        """Resolve the mirror display in the background so the first drop
        does not pay for a dumpsys round trip.  Also resumes the cleanup of
        temporary share files left by an earlier run."""
        threading.Thread(target=self._display_id, name="dnd-prefetch",
                         daemon=True).start()
        threading.Thread(target=self._load_pending, name="dnd-resume-cleanup",
                         daemon=True).start()

    # -- temporary file cleanup ----------------------------------------

    def _delete_remote(self, paths):
        paths = sorted({p for p in paths if p})
        if not paths:
            return True
        try:
            # -r so dropped folders are cleaned up too.
            res = self._shell(
                "rm -rf " + " ".join(shlex.quote(p) for p in paths),
                timeout=60)
            return res.returncode == 0
        except Exception as exc:
            self.log(f"[dnd] cleanup failed: {exc}")
            return False

    def _load_pending(self):
        try:
            with open(self._state_file, "r", encoding="utf-8") as fh:
                rows = json.load(fh)
        except Exception:
            rows = []
        if not isinstance(rows, list):
            rows = []
        rows = [r for r in rows if isinstance(r, dict)]
        now = time.time()
        due = [r for r in rows if r.get("due", 0) <= now]
        keep = [r for r in rows if r.get("due", 0) > now]
        if due:
            ok = self._delete_remote(
                [r.get("remote") for r in due]
                + [r.get("provider") for r in due])
            if ok:
                self.log(f"[dnd] cleaned {len(due)} expired drop file(s)")
            else:
                keep += due
        with self._pending_lock:
            merged = {}
            for row in keep + self._pending:
                key = (row.get("remote"), row.get("provider"),
                       row.get("due"))
                merged[key] = row
            self._pending = list(merged.values())
        self._save_pending()
        self._ensure_cleanup_thread()

    def _save_pending(self):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            with self._pending_lock:
                rows = list(self._pending)
            tmp = self._state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rows, fh)
            os.replace(tmp, self._state_file)
        except Exception as exc:
            self.log(f"[dnd] cleanup state save failed: {exc}")

    def _ensure_cleanup_thread(self):
        with self._pending_lock:
            alive = (self._cleanup_thread is not None
                     and self._cleanup_thread.is_alive())
            if alive:
                return
            self._cleanup_thread = threading.Thread(
                target=self._cleanup_loop, name="dnd-cleanup", daemon=True)
            self._cleanup_thread.start()

    def _schedule_cleanup(self, remote, provider, name):
        due = time.time() + CLEANUP_DELAY
        with self._pending_lock:
            self._pending.append({
                "due": due,
                "remote": remote,
                "provider": provider,
                "name": name,
            })
        self._save_pending()
        self._ensure_cleanup_thread()
        when = time.strftime("%H:%M:%S", time.localtime(due))
        self.log(f"[dnd] will remove {name} from the phone at {when}")

    def _cleanup_loop(self):
        while True:
            time.sleep(30)
            now = time.time()
            with self._pending_lock:
                due = [r for r in self._pending if r.get("due", 0) <= now]
            if not due:
                continue
            if not self._delete_remote(
                    [r.get("remote") for r in due]
                    + [r.get("provider") for r in due]):
                continue
            due_ids = {id(r) for r in due}
            with self._pending_lock:
                self._pending = [
                    r for r in self._pending if id(r) not in due_ids]
            self._save_pending()
            self.log(f"[dnd] cleaned {len(due)} expired drop file(s)")

    def _status(self, text):
        try:
            self.on_status(text)
        except Exception:
            pass

    # -- worker --------------------------------------------------------

    def _run(self):
        while True:
            try:
                batch = self._queue.get(timeout=1.0)
            except queue.Empty:
                with self._lock:
                    if self._queue.empty():
                        self._thread = None
                        return
                continue
            try:
                self._batch(batch)
            except Exception as exc:
                self.log(f"[dnd] batch error: {exc}")
                self._status(f"Drop failed: {exc}")

    def _batch(self, paths):
        installed = []
        files = []
        folders = []
        for path in paths:
            if not os.path.exists(path):
                self._status(f"Not found: {os.path.basename(path)}")
                continue
            name = os.path.basename(path.rstrip("/")) or path
            if os.path.isfile(path) and name.lower().endswith(".apk"):
                self._status(f"Installing {name}…")
                installed.append(self._install_apk(path, name))
            elif os.path.isdir(path):
                folders.append((path, name))
            else:
                files.append((path, name))

        # Push plain files first and share immediately; a big folder in the
        # same drop must not delay the app hand-off.
        pushed = []
        for path, name in files:
            self._status(f"Sending {name}…")
            ok, remote, detail = self._push(path, name)
            if ok:
                pushed.append({
                    "path": path, "name": name, "remote": remote,
                    "dir": False, "detail": detail,
                })
            else:
                self._status(f"Could not send {name}: {detail}")
        if pushed:
            self._finish_pushed(pushed)

        pushed_dirs = []
        for path, name in folders:
            self._status(f"Sending {name}…")
            ok, remote, detail = self._push(path, name)
            if ok:
                pushed_dirs.append({
                    "path": path, "name": name, "remote": remote,
                    "dir": True, "detail": detail,
                })
            else:
                self._status(f"Could not send {name}: {detail}")
        if pushed_dirs:
            self._finish_pushed(pushed_dirs)

        if installed:
            self._status(installed[-1] if len(installed) == 1
                         else f"Installed {len(installed)} apps")

    def _adb(self, args, timeout=1800):
        return subprocess.run(
            [self.adb, "-s", self.serial, *args],
            capture_output=True, text=True, timeout=timeout)

    def _shell(self, command, timeout=60):
        return subprocess.run(
            [self.adb, "-s", self.serial, "shell", command],
            capture_output=True, text=True, timeout=timeout)

    def _install_apk(self, path, name):
        self.log(f"[dnd] install {path}")
        try:
            res = self._adb(["install", "-r", path], timeout=300)
        except Exception as exc:
            return f"Install failed: {exc}"
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        if res.returncode == 0 and "Success" in text:
            return f"Installed {name}"
        last = text.splitlines()[-1] if text else f"exit {res.returncode}"
        return f"Install failed: {last}"

    def _remote_exists(self, remote):
        try:
            res = self._shell(
                f"[ -e {shlex.quote(remote)} ] && echo yes || echo no",
                timeout=20)
            return "yes" in (res.stdout or "")
        except Exception:
            # If the check fails, assume the path is taken: better a
            # timestamped copy than overwriting something already in TEMP.
            return True

    def _push(self, path, name):
        remote = f"{PUSH_DIR}/{name}"
        # TEMP also holds the user's own files, so never clobber a same-name
        # file or folder: stage under a timestamped name instead.
        if self._remote_exists(remote):
            stem, ext = os.path.splitext(name)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            remote = f"{PUSH_DIR}/{stem}-{stamp}{ext}"
        self.log(f"[dnd] push {path} -> {remote}")
        started = time.time()
        try:
            # TEMP may not exist yet (first drop, or the user cleared it).
            self._shell(f"mkdir -p {shlex.quote(PUSH_DIR)}", timeout=20)
        except Exception:
            pass
        try:
            res = self._adb(["push", path, remote], timeout=1800)
        except Exception as exc:
            return False, remote, str(exc)
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        if res.returncode != 0:
            last = text.splitlines()[-1] if text else f"exit {res.returncode}"
            return False, remote, last
        self.log(f"[dnd] pushed {name} in {time.time() - started:.2f}s")
        return True, remote, text

    def _finish_pushed(self, pushed):
        names = [p["name"] for p in pushed]
        if len(pushed) > 1:
            self._status(f"Saved {len(pushed)} items to TEMP")
        else:
            item = pushed[0]
            if item["dir"]:
                count = self._count_files(item["path"])
                extra = f" ({count} files)" if count else ""
                self._status(f"{item['name']}/ saved to TEMP{extra}")
            else:
                self._status(f"{item['name']} saved to TEMP")

        # TEMP is exclusively our staging area, so schedule removal for every
        # item we pushed — files and folders alike.  Provider copies are only
        # created for files.
        for item in pushed:
            provider = (None if item["dir"]
                        else f"{PROVIDER_ROOT}/"
                        f"{self._provider_name(item['path'], item['name'])}")
            self._schedule_cleanup(
                item["remote"], provider, item["name"])

        files = [p for p in pushed if not p["dir"]]
        if not files:
            return
        first = files[0]
        try:
            share_msg = self._share(first)
        except Exception as exc:
            self.log(f"[dnd] share error: {exc}")
            share_msg = ""
        if share_msg:
            if len(pushed) > 1:
                self._status(share_msg + f" • {len(pushed)} items saved")
            else:
                self._status(share_msg)

    def _count_files(self, path):
        total = 0
        try:
            for _root, _dirs, files in os.walk(path):
                total += len(files)
                if total > 9999:
                    return total
        except Exception:
            pass
        return total

    # -- Android side --------------------------------------------------

    def _display_id(self, force=False):
        now = time.time()
        # scrcpy told us exactly which display it created for this window.
        # Trust it even when force=True: another mirror's display may be the
        # first match in dumpsys.
        if self._fixed_display_id is not None:
            return self._fixed_display_id
        # The virtual display lives exactly as long as this mirror process,
        # so resolve it once and keep it.
        if not force and self._display_cache is not None:
            return self._display_cache
        did = None
        try:
            res = self._shell("dumpsys display", timeout=40)
            out = res.stdout or ""
            # The first mention of the scrcpy uniqueId in dumpsys is a
            # viewport table whose nearby layer stack is 0; use the logical
            # display record (mUniqueId=...scrcpy) that carries the real
            # mCurrentLayerStack.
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
        except Exception:
            pass
        if did is None:
            try:
                out = self._shell("dumpsys activity activities", timeout=40).stdout or ""
                for m in re.finditer(
                        r"Display #(\d+) \(activities from top to bottom\):(.*?)"
                        r"(?=\n  Display #|\Z)", out, re.S):
                    if "SecondaryDisplayLauncher" in m.group(2):
                        did = int(m.group(1))
                        break
            except Exception:
                pass
        if did == 0:
            did = None
        self._display_cache = did
        self._display_cache_time = now
        return did

    def _foreground_package(self, did):
        try:
            out = self._shell("dumpsys activity activities", timeout=40).stdout or ""
            m = re.search(
                rf"Display #{did} \(activities from top to bottom\):(.*?)"
                r"(?=\n  Display #|\Z)", out, re.S)
            if not m:
                return None
            block = m.group(1)
            m2 = re.search(
                r"topResumedActivity=ActivityRecord\{\S+ u\d+ ([^/\s]+)/", block)
            if not m2:
                m2 = re.search(r"mResumedActivity.*? u\d+ ([^/\s]+)/", block)
            pkg = m2.group(1) if m2 else None
        except Exception:
            pkg = None
        if pkg in (None, "android", "com.android.systemui", "com.android.launcher3"):
            return None
        return pkg

    def _share(self, item):
        path = item["path"]
        name = item["name"]
        remote = item["remote"]
        t0 = time.time()
        did = self._display_id()
        t_did = time.time() - t0
        if not did:
            self.log(f"[dnd] share {name}: mirror display not found")
            return f"{name} → TEMP (share unavailable)"
        t0 = time.time()
        mime = _mime(path)
        provider_name = self._provider_name(path, name)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pkg_future = pool.submit(self._foreground_package, did)
            uri_future = pool.submit(
                self._share_uri, remote, mime, provider_name)
            pkg = pkg_future.result()
            uri = uri_future.result()
        t_prep = time.time() - t0
        def intent(mime_type, target=None):
            # Passing the URI as the intent data is what carries the grant to
            # apps that have no storage/media permission (e.g. ChatGPT).
            cmd = (
                f"am start --display {did} "
                f"-a android.intent.action.SEND -d {shlex.quote(uri)} "
                f"-t {shlex.quote(mime_type)} "
                f"-f 0x10000000 --grant-read-uri-permission "
                f"--eu android.intent.extra.STREAM {shlex.quote(uri)}"
            )
            if target:
                cmd += f" -p {shlex.quote(target)}"
            return cmd

        candidates = _mime_candidates(mime, path)
        self.log(
            f"[dnd] share {name}: display={did} app={pkg} mime={mime} uri={uri} "
            f"candidates={candidates} (display {t_did:.2f}s, prep {t_prep:.2f}s)")
        command_started = time.time()
        if pkg:
            for candidate in candidates:
                if self._am_ok(intent(candidate, pkg)):
                    how = "exact" if candidate == mime else f"{candidate} fallback"
                    self.log(f"[dnd] shared {name} via {pkg} ({how}) "
                             f"in {time.time() - command_started:.2f}s")
                    return f"{name} → TEMP • {_app_label(pkg)} share open"
                self.log(f"[dnd] {pkg} did not accept {candidate}")
            # Same-app delivery failed: last resort is the system chooser,
            # preferring a generic type if the exact one matched nothing.
            for candidate in candidates:
                if self._am_ok(intent(candidate)):
                    self.log(f"[dnd] shared {name} via chooser ({candidate}) "
                             f"in {time.time() - command_started:.2f}s")
                    return f"{name} → TEMP • choose an app to share"
        else:
            for candidate in candidates:
                if self._am_ok(intent(candidate)):
                    self.log(f"[dnd] shared {name} via chooser ({candidate}) "
                             f"in {time.time() - command_started:.2f}s")
                    return f"{name} → TEMP • choose an app to share"
        self.log(f"[dnd] share {name} failed on display {did}")
        return f"{name} → TEMP (not shared)"

    def _provider_name(self, path, name):
        """FileProvider copy name (its extension defines the provider MIME).

        Claude validates the ContentResolver type of the stream URI, not just
        the intent MIME.  An unknown extension would look like
        ``application/octet-stream`` even when we send ``text/plain``, so text
        files without a known type get a ``.txt`` copy.
        """
        if _mime(path) == "application/octet-stream" and _looks_text(path):
            return name + ".txt"
        return name

    def _share_uri(self, remote, mime, name):
        """Return a content URI for the pushed file.

        The shell FileProvider is effectively free (the file is already on the
        device, so this is just a local copy), while the MediaStore lookup
        costs 1.5s on this phone.  Try the provider first, MediaStore second.
        """
        try:
            started = time.time()
            dst = f"{PROVIDER_ROOT}/{name}"
            cmd = (
                f"mkdir -p {shlex.quote(PROVIDER_ROOT)} && "
                f"cp {shlex.quote(remote)} {shlex.quote(dst)}"
            )
            res = self._shell(cmd, timeout=300)
            if res.returncode == 0:
                self.log(f"[dnd] share uri via shell provider "
                         f"in {time.time() - started:.2f}s")
                return PROVIDER_URI + "/" + urllib.parse.quote(name, safe="")
            detail = ((res.stderr or "") + (res.stdout or "")).strip()
            self.log(f"[dnd] shell provider unavailable: {detail}")
        except Exception as exc:
            self.log(f"[dnd] shell provider failed: {exc}")

        kind = mime.split("/", 1)[0] if "/" in mime else ""
        collection = {"image": "images", "video": "video", "audio": "audio"}.get(kind)
        if not collection:
            return _content_uri(remote)
        device_path = remote
        if device_path.startswith("/sdcard/"):
            device_path = "/storage/emulated/0/" + device_path[len("/sdcard/"):]
        where = "_data=" + _sql_quote(device_path)
        mid = self._media_id(collection, where)
        if mid:
            return f"content://media/external/{collection}/media/{mid}"
        # adb push normally indexes media automatically; if not, nudge the
        # scanner once and retry before giving up on the DocumentsProvider.
        try:
            file_uri = "file://" + urllib.parse.quote(remote)
            self._shell(
                "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE "
                "-d " + shlex.quote(file_uri), timeout=10)
            time.sleep(0.25)
        except Exception:
            pass
        mid = self._media_id(collection, where)
        if mid:
            return f"content://media/external/{collection}/media/{mid}"
        return _content_uri(remote)

    def _media_id(self, collection, where):
        try:
            res = self._shell(
                "content query --uri content://media/external/%s/media "
                "--projection _id --where %s"
                % (collection, shlex.quote(where)),
                timeout=25,
            )
            m = re.search(r"_id=(\d+)", res.stdout or "")
            return m.group(1) if m else None
        except Exception as exc:
            self.log(f"[dnd] media uri lookup failed: {exc}")
            return None

    def _am_ok(self, cmd):
        try:
            res = self._shell(cmd, timeout=40)
        except Exception:
            return False
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        if "Error:" in text or "unable to resolve" in text:
            return False
        if "Starting:" in text:
            return True
        # An already-running target reports these instead of "Starting:".
        # They still mean the intent was delivered, so do not pop the chooser.
        return ("intent has been delivered" in text
                or "brought to the front" in text
                or "Warning: Activity not started" in text)


APP_LABELS = {
    "com.whatsapp": "WhatsApp",
    "com.instagram.android": "Instagram",
    "com.instagram.barcelona": "Threads",
    "com.snapchat.android": "Snapchat",
    "com.google.android.apps.photos": "Photos",
    "com.google.android.youtube": "YouTube",
    "com.android.chrome": "Chrome",
    "com.google.android.gm": "Gmail",
    "org.telegram.messenger": "Telegram",
    "com.facebook.katana": "Facebook",
    "com.facebook.orca": "Messenger",
    "com.discord": "Discord",
    "com.twitter.android": "X",
    "com.google.android.apps.messaging": "Messages",
}


def _app_label(pkg):
    return APP_LABELS.get(pkg, pkg)


def _mime(path):
    ext = os.path.splitext(path)[1].lower()
    # Python maps .ts to the Qt translation type, but most users mean
    # TypeScript; plain text is the safest common denominator.
    if ext == ".ts":
        return "text/plain"
    mime, _ = mimetypes.guess_type(path)
    if mime:
        return mime
    return {
        ".heic": "image/heic",
        ".heif": "image/heif",
        ".webp": "image/webp",
        ".mkv": "video/x-matroska",
        ".opus": "audio/opus",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".apk": "application/vnd.android.package-archive",
    }.get(ext, "application/octet-stream")


def _looks_text(path, limit=16384):
    """True when a file looks like UTF-8 text.

    Used to share files with unknown extensions (``.ipynb``, ``.mjs`` …) as
    ``text/plain`` instead of an opaque ``application/octet-stream``, which
    many apps refuse.
    """
    try:
        with open(path, "rb") as fh:
            chunk = fh.read(limit)
    except Exception:
        return False
    if b"\x00" in chunk:
        return False
    try:
        chunk.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _mime_candidates(mime, path=None):
    """Share types to try, from most precise to most generic.

    Some apps only declare a wildcard filter (ChatGPT declares ``image/*``)
    and reject an exact type such as ``image/jpeg``.  A generic retry avoids
    falling back to the system chooser for those apps.  Unknown text files get
    a final ``text/plain`` attempt so document apps can still attach them.
    """
    out = [mime]
    kind = mime.split("/", 1)[0] if "/" in mime else ""
    if kind in ("image", "video", "audio", "text"):
        generic = kind + "/*"
        if generic != mime:
            out.append(generic)
    if (mime == "application/octet-stream" and path
            and _looks_text(path) and "text/plain" not in out):
        out.append("text/plain")
    return out


def _content_uri(remote):
    prefix = "/sdcard/"
    rel = remote[len(prefix):] if remote.startswith(prefix) else remote.lstrip("/")
    doc_id = "primary:" + rel
    return (
        f"content://{CONTENT_AUTHORITY}/document/"
        + urllib.parse.quote(doc_id, safe="")
    )


def _sql_quote(value):
    return "'" + str(value).replace("'", "''") + "'"
