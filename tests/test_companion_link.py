import io
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrcx import companion


class NotificationDefaultActionTests(unittest.TestCase):
    """Clicking the desktop notification body must invoke the open flow."""

    def test_body_click_default_action_opens_notification(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "notify-send")
            log = os.path.join(tmp, "notify-send.log")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write(
                    "#!/bin/sh\n"
                    "if [ -n \"$FAKE_NOTIFY_LOG\" ]; then printf '%s\\n' \"$*\" >> \"$FAKE_NOTIFY_LOG\"; fi\n"
                    "case \" $* \" in\n"
                    "  *\" --action=\"*) echo 4242; echo default ;;\n"
                    "esac\n"
                    "exit 0\n"
                )
            os.chmod(fake, 0o755)

            called = []
            opened = threading.Event()

            def on_open(key, event):
                called.append((key, event.get("pkg")))
                opened.set()
                return True, "chat"

            presenter = companion.NotificationPresenter(
                on_open, lambda key: None, logfn=lambda msg: None)
            presenter.seen = companion.SeenStore(path=os.path.join(tmp, "seen.json"))

            event = {
                "key": "bible-key",
                "pkg": "app.bible.lite.offline",
                "app": "Bible",
                "title": "Continue Reading",
                "text": "What could God say to you today?",
                "conversation": "Galatians 5",
                "time": 123456,
            }
            with mock.patch.dict(os.environ,
                                 {"PATH": tmp, "FAKE_NOTIFY_LOG": log}):
                presenter.show(event)
                self.assertTrue(opened.wait(5), "default action did not trigger open")
                time.sleep(0.2)

            self.assertEqual(called, [("bible-key", "app.bible.lite.offline")])
            with open(log, encoding="utf-8") as fh:
                notify_lines = fh.read().splitlines()
            self.assertTrue(any(
                "--action=default=Open chat" in line
                and "--action=open=Open chat" in line
                and "--action=dismiss=Dismiss" in line
                for line in notify_lines), notify_lines)
            presenter.close_all()


class DisplaySelectionTests(unittest.TestCase):
    DISPLAY_DUMP = """\
DISPLAY MANAGER (dumpsys display)
  mViewports=[DisplayViewport{type=INTERNAL, displayId=0, uniqueId='local:0'}, DisplayViewport{type=VIRTUAL, displayId=9, uniqueId='virtual:com.android.shell,2000,scrcpy,0'}]
  DisplayDeviceInfo{"Built-in Screen": uniqueId="local:0"}
    mCurrentLayerStack=0
  DisplayDeviceInfo{"scrcpy": uniqueId="virtual:com.android.shell,2000,scrcpy,0", 1152 x 676, type VIRTUAL}
    mUniqueId=virtual:com.android.shell,2000,scrcpy,0
    mCurrentLayerStack=9
  DisplayDeviceInfo{"scrcpy": uniqueId="virtual:com.android.shell,2000,scrcpy,1", 676 x 602, type VIRTUAL}
    mUniqueId=virtual:com.android.shell,2000,scrcpy,1
    mCurrentLayerStack=10
"""


    ACTIVITY_DUMP = """\
ACTIVITY MANAGER ACTIVITIES (dumpsys activity activities)
Display #0 (activities from top to bottom):
  * Task{aaa #1 type=standard A=1000:com.android.chrome}
    topResumedActivity=ActivityRecord{aaa u0 com.android.chrome/com.google.android.apps.chrome.Main} t1}
  Resumed activities in task display areas (from top to bottom):
    Resumed: ActivityRecord{aaa u0 com.android.chrome/com.google.android.apps.chrome.Main} t1}

Display #9 (activities from top to bottom):

  * Task{bbb #2 type=standard A=10496:com.google.android.youtube}
    topResumedActivity=ActivityRecord{bbb u0 com.google.android.youtube/.app.honeycomb.Shell$HomeActivity} t2}
  Resumed activities in task display areas (from top to bottom):
    Resumed: ActivityRecord{bbb u0 com.google.android.youtube/.app.honeycomb.Shell$HomeActivity} t2}

  ResumedActivity: ActivityRecord{aaa u0 com.android.chrome/com.android.chrome.Main} t1}

ActivityTaskSupervisor state:
  Display: mDisplayId=0
  mFocusedApp=ActivityRecord{aaa u0 com.android.chrome/com.android.chrome.Main} t1}
Display #10 (activities from top to bottom):
  * Task{ccc #3 type=standard A=10492:com.whatsapp}
    topResumedActivity=ActivityRecord{ccc u0 com.whatsapp/.home.ui.HomeActivity} t3}
  Resumed activities in task display areas (from top to bottom):
    Resumed: ActivityRecord{ccc u0 com.whatsapp/.home.ui.HomeActivity} t3}
"""

    def test_scrcpy_display_ids_reads_all_scrcpy_displays(self):
        with mock.patch.object(companion, "_adb_quiet",
                               return_value=self.DISPLAY_DUMP):
            self.assertEqual(companion.scrcpy_display_ids("serial"), [9, 10])

    def test_activity_blocks_stop_before_global_footer(self):
        with mock.patch.object(companion, "_adb_quiet",
                               return_value=self.ACTIVITY_DUMP):
            blocks = companion.activity_display_blocks("serial")
        self.assertEqual(set(blocks), {0, 9, 10})
        self.assertIn("com.google.android.youtube/", blocks[9])
        self.assertNotIn("com.android.chrome/", blocks[9])
        self.assertNotIn("com.whatsapp/", blocks[9])
        self.assertNotIn("com.android.chrome/", blocks[10])
        self.assertIn("com.android.chrome/", blocks[0])

    def test_notification_uses_apps_own_mirror_window(self):
        blocks = {
            9: "topResumedActivity=ActivityRecord{bbb u0 "
               "com.google.android.youtube/.Home} t2}\n"
               "* Hist #0: ActivityRecord{ddd u0 com.example.chat/.Main} t4}",
            10: "topResumedActivity=ActivityRecord{ccc u0 "
                "com.whatsapp/.home.ui.HomeActivity} t3}",
        }
        with mock.patch.object(companion, "scrcpy_display_ids",
                               return_value=[9, 10]), \
                mock.patch.object(companion, "activity_display_blocks",
                                  return_value=blocks):
            self.assertEqual(
                companion.resolve_display_for_package(
                    "serial", "com.whatsapp"), 10)
            # An app that only has a background task still gets its window.
            self.assertEqual(
                companion.resolve_display_for_package(
                    "serial", "com.example.chat"), 9)
            # No window of its own -> fall back to the first mirror display.
            self.assertEqual(
                companion.resolve_display_for_package(
                    "serial", "com.example.mail"), 9)


class RaiseMirrorTests(unittest.TestCase):
    def test_raise_prefers_exact_package_window(self):
        calls = []

        def fake_run(cmd, timeout=10, binary=False):
            calls.append(cmd)
            if cmd[:2] == ["xdotool", "search"]:
                return 0, "101\n202\n303\n"
            if cmd[:2] == ["xdotool", "getwindowname"]:
                return 0, {
                    "101": "Android Mirror\n",
                    "202": "Android Mirror — com.google.android.youtube\n",
                    "303": "Android Mirror — com.android.settings\n",
                }[cmd[2]]
            return 0, ""

        with mock.patch.object(companion.shutil, "which",
                               return_value="/usr/bin/xdotool"), \
                mock.patch.object(companion, "_run", side_effect=fake_run):
            companion.raise_mirror(pkg="com.google.android.youtube")
        self.assertIn(["xdotool", "windowactivate", "--sync", "202"], calls)

    def test_raise_falls_back_to_last_mirror_window(self):
        calls = []

        def fake_run(cmd, timeout=10, binary=False):
            calls.append(cmd)
            if cmd[:2] == ["xdotool", "search"]:
                return 0, "101\n202\n"
            if cmd[:2] == ["xdotool", "getwindowname"]:
                return 0, "Android Mirror — other\n"
            return 0, ""

        with mock.patch.object(companion.shutil, "which",
                               return_value="/usr/bin/xdotool"), \
                mock.patch.object(companion, "_run", side_effect=fake_run):
            companion.raise_mirror(pkg="app.not.open")
        self.assertIn(["xdotool", "windowactivate", "--sync", "202"], calls)


if __name__ == "__main__":
    unittest.main()
