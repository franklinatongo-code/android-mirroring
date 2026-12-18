# MirrorLink companion — pictures and notifications on the PC

MirrorLink is the small Android app that closes the last two gaps between the
phone and the desktop:

- **PC clipboard pictures → phone clipboard.** Copy an image anywhere on the
  PC (browser, screenshot tool, image viewer) — or copy a picture **file** in
  Files/Nautilus — and paste it inside any Android app on the mirrored screen.
- **Phone notifications → native desktop notifications.** Every app's
  notifications appear on the PC. Click the notification itself (or **Open**,
  or **Open chat** for chat apps) to launch the app in its own mirror window at
  that notification's exact item — the video, the conversation, the mail — and
  confirm with a toast. **Dismiss** clears it on the phone too.

Text clipboard is deliberately **not** touched — scrcpy keeps handling it
exactly as before.

The bridge is `scrcx/companion.py`. The Android side is the
`com.franklin.mirrorlink` APK (version 1.0, Android 7.0+). The offline edition
ships it at `companion/mirrorlink.apk`.

---

## 1. Install the app (automatic)

You normally do not need to do anything. On the first launch,
`bin/scrcpy-launcher` notices that the phone does not have the app, installs
`companion/mirrorlink.apk` over the bundled adb, grants the permissions, and
starts it. This happens once per phone.

To install it ahead of time (or on a phone that is not the one you mirror), run
the same steps manually:

```bash
scripts/install-companion.sh
```

The script uses the bundled `scrcpy/adb`, installs `companion/mirrorlink.apk`,
and grants what the app needs:

- notification access (notification listener service)
- POST_NOTIFICATIONS on Android 13+
- the optional accessibility service used for auto-paste
- starts the app once so its foreground service is up

You can also install the APK by hand:

```bash
adb install -r companion/mirrorlink.apk
```

Then open **MirrorLink** on the phone and follow the permission cards on its
dashboard. The two that matter are **Notification access** and **Post
notifications**; **Accessibility** is optional (only for auto-paste).

> The bundled APK is version 1.0. Re-running the installer is safe and only
> refreshes it.

### Manual fallback (if the script cannot grant access)

- **Notification access:** Settings → Notifications → Device & app
  notifications (or Special app access) → **MirrorLink** → allow.
- **Accessibility (optional):** Settings → Accessibility → **MirrorLink** →
  on.
- Open the app and tap **Start** if the dashboard says the service is off.

---

## 2. Start the bridge

Nothing extra to do when you use the normal launcher: `bin/scrcpy-launcher`
starts the bridge automatically whenever the companion APK is installed.
Use `--no-link` to opt out for one run, or `--link` to force it.

Manual control:

```bash
./bin/scrcx link start          # background daemon (survives the mirror closing)
./bin/scrcx link status         # connection, display id, counters, last error
./bin/scrcx link stop

scripts/run-companion.sh start  # same, but uses the bundled Python for friends
scripts/run-companion.sh stop
scripts/run-companion.sh status
```

The first `hello` pairs the PC with the phone (trust on first use). The token
lives in `~/.local/state/scrcx/link-token` (mode `0600`). Pairing is cleared
with:

```bash
./bin/scrcx link reset          # clears the app's pairing and relaunches it
```

### Self-test

```bash
./bin/scrcx link test
```

This pushes a small generated PNG to the phone clipboard and posts a test
notification, which should appear on the desktop with both buttons. No phone
interaction is needed for the image; paste it somewhere to confirm.

---

## 3. Using it

### Pictures

1. Copy any picture on the PC (`Ctrl+C` in a browser, screenshot tool, etc.).
   Copying a picture **file** in Files/Nautilus works the same way.
2. On the mirrored phone, long-press a text field and choose **Paste** — or
   just `Ctrl+V` if the app supports it.
3. A short **“Image copied to phone clipboard”** toast confirms the transfer.

Details:

- The watcher polls the desktop clipboard about twice a second, so copying is
  enough; no extra shortcut.
- Two clipboard shapes are handled: a raw image (`image/png`, `image/jpeg`,
  `image/webp`, `image/gif`) and a copied image file exposed as
  `text/uri-list` / `x-special/gnome-copied-files`. The file is read from disk
  and sent as an image; `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif` and `.bmp`
  are recognised.
- Wayland uses `wl-paste` (package `wl-clipboard`); X11 uses `xclip`. The
  offline edition's host still needs one of them installed.
- Images above 8 MiB are downscaled with Pillow when available; the app's hard
  limit is 20 MiB.
- Images are cached on the phone in the app's cache and inserted into
  MediaStore, so pasting works in apps that only accept content URIs.

### Notifications

Android notifications from **all apps** appear as ordinary desktop
notifications, with no allowlist and no per-app setup:

- **Click the notification** (its body), or **Open** (chat apps say **Open
  chat**), launches the app on the mirror display **at that notification's
  item**. A YouTube notification opens the video, a chat opens the
  conversation, a mail notification opens the message. With several app
  mirror windows open (for example YouTube and WhatsApp), the open targets the
  window already showing the notifying app instead of whichever window happens
  to be first; if the app has no window of its own, it falls back to the
  first mirror display. The matching mirror window is raised as well.
  If the notification carries a `PendingIntent` (the normal case), the bridge
  pre-opens the notifying app on the mirror, waits until it is the top app
  there, then sends the notification's own intent with
  `setLaunchDisplayId`. Android only allows that launch when the creator app is
  visible — the pre-open is what makes every app work without special
  permissions. If the phone app's in-memory store has lost that
  `PendingIntent`, the bridge reads the same intent from Android and starts
  it on the mirror display as shell, which is not subject to the
  background-activity rule. The PC notification is then replaced with a toast:
  **“Now in chat with <name>”** for chat apps, or
  **“Opened <app> in the mirror”** for everything else.
- **Dismiss** sends the dismiss command back to Android, so the notification
  disappears from the phone too.
- If the mirror is not running, **Open** still opens the app on the phone and
  says so in the confirmation.
- If the notification has no launchable intent at all, the bridge falls back
  to the app's launcher activity on the mirror display.
- The mirror is a real second Android display. An app can keep its task on the
  phone and open a second, independent task on the mirror, so the phone can
  stay on one WhatsApp chat while the mirror opens another. Whether Android
  permits that second task depends on the app's launch mode.
- Reconnects do not replay old notifications: what was shown is remembered in
  `~/.local/state/scrcx/link-seen.json` (24 h, max 500 entries).
- At most five notifications are kept on screen; older ones are closed as new
  ones arrive.
- The app dashboard can pause mirroring or exclude specific apps. Ongoing
  media/sync notifications are filtered out, except calls and messages.

> Action buttons and clicking the body need a notification daemon that
> supports actions. KDE Plasma is verified. On desktops without action
> support the notification still appears, but Open/Dismiss and body clicks
> cannot be delivered.

### Auto-paste (optional)

With the accessibility service enabled, set:

```bash
SCRCX_CLIPBOARD_AUTOPASTE=1 ./bin/scrcpy-launcher
```

Then each image is copied **and** a paste is injected into the focused input
field on the phone. Without it, the image is still placed on the clipboard and
you paste manually.

---

## 4. How it works

```
PC clipboard ── wl-paste / xclip ─┐
                                  ▼
  scrcx/companion.py daemon ── adb forward tcp:27183 ──┐
        ▲                                              ▼
        │                                   com.franklin.mirrorlink
        │  Unix socket (~/.local/state/scrcx/link.sock)
        │                                   LinkService (phone)
   ./bin/scrcx link …  ◄── CLI                 │
                                               ├─ ClipboardHelper → clipboard
                                               └─ NotificationListener → events
```

- The app listens on `127.0.0.1:27183` inside the phone. `adb forward` exposes
  that port only on the PC's loopback interface.
- Frames are `uint32` big-endian length + UTF-8 JSON (`hello`/`hello_ok`,
  `notification`, `notification_removed`, and acks).
- The app accepts one client, so the long-running daemon owns the connection
  and the CLI talks to the daemon through a local Unix socket.
- For **Open**, the bridge reads the scrcpy display id from `dumpsys display`
  (fallback: `dumpsys activity activities`) each time, so it survives mirror
  restarts. It launches the notifying app there with `am start --display` and
  waits until `dumpsys` confirms it is the top app on that display. It then
  asks the phone app to send the notification's `PendingIntent` with
  `ActivityOptions.setLaunchDisplayId`. If that fails (the in-memory
  `PendingIntent` store can lose an entry), the bridge reads the intent from
  `dumpsys` and starts it on the mirror display itself; shell is not subject
  to the background-activity rule, so the exact item still opens. Older tasks
  for that app are pruned, leaving one task on the mirror.
- `xdotool` is used, when present, to raise the mirror window after opening a
  chat. It is optional.

### Requirements on the PC

| Need | Package |
|------|---------|
| Desktop notifications + actions | `notify-send` (libnotify), `gdbus` (glib2) |
| Clipboard images on Wayland | `wl-paste` (`wl-clipboard`) |
| Clipboard images on X11 | `xclip` |
| Raise mirror window (optional) | `xdotool` |
| Python | 3.8+ (`python/` is bundled in the offline edition) |

The bridge itself is stdlib-only; Pillow is used only for downscaling.

---

## 5. Files and state

| Path | Purpose |
|------|---------|
| `~/.local/state/scrcx/link-token` | Paired token, `0600` |
| `~/.local/state/scrcx/link.pid` | Daemon pid |
| `~/.local/state/scrcx/link.sock` | CLI → daemon control socket, `0600` |
| `~/.local/state/scrcx/link-status.json` | Live status snapshot |
| `~/.local/state/scrcx/link.log` | Bridge log |
| `~/.local/state/scrcx/link-seen.json` | Notification dedupe store |
| `~/.local/state/scrcx/link-icons/` | Cached notification icons |

---

## 6. Troubleshooting

**“token rejected — reset pairing on the phone”**  
The app has a different token (reinstall, `pm clear`, or another PC paired).
Run `./bin/scrcx link reset`, or open the app and use **Reset pairing**, then
`./bin/scrcx link start`.

**Bridge is connected but no notifications appear**  
Check the phone's notification access for MirrorLink, that the app is not
paused, and that the notification is not in an excluded app. Ongoing
media/sync notifications are filtered on purpose. Also check the desktop's Do
Not Disturb mode.

**Notifications appear but without Open / Open chat / Dismiss**

The desktop notification daemon does not render actions. KDE Plasma does;
some minimal panels do not. `gdbus call … GetCapabilities` should include
`actions`.

**Open opens the app on the phone instead of the mirror**

The mirror was not running when you clicked, the display id could not be
resolved, or the app has no launchable activity for the bridge to pre-open
(some launchers and system tools). Start the mirror first; the bridge retries
the display lookup on every click. Check `~/.local/state/scrcx/link.log` for
`pre-opened <package> on display <id>` followed by
`open <package>: pending-intent-display`. The toast tells you which path ran.

**“Could not open it”**  
The notification was cleared and the app has no launcher activity for that
package (rare). Open the app manually on the mirror.

**Pictures do not reach the phone**  
- Is the bridge connected? `./bin/scrcx link status`
- Is `wl-paste`/`xclip` installed? The watcher logs the failure.
- Is the image over 20 MiB even after downscaling? It is rejected.
- Copied image files are supported; if an app only offers a URI with an
  unusual scheme, retry from a different app, or use `./bin/scrcx link
  clipboard-image path/to/pic.png`.

**After a USB reconnect**  
The daemon retries and re-pairs automatically. Seen notifications are not
replayed. If the app was killed by the system, the bridge checks the phone's
socket table (`/proc/net/tcp`) and relaunches its main activity with
`autostart` when nothing is listening — adb's forward alone is not treated as
proof of life.

**Log**  
`~/.local/state/scrcx/link.log` is appended by the daemon. Run
`./bin/scrcx link start --foreground` to watch it live, or set
`SCRCX_LINK_VERBOSE=1`.

---

## 7. Security notes

- The listener is reachable only through the adb forward on `127.0.0.1`; it is
  not exposed to the network.
- The token file and control socket are `0600` in the user's state directory.
- Pairing is trust-on-first-use. `scrcx link reset` clears the app data
  (`pm clear`), removing the stored token.
- The bridge never reads the phone's clipboard back to the PC; only PC → phone
  images are sent.
