"""The local keyboard layout that "Automatic" passes under Wayland."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from urdp import kbdlayout, tabletuse                     # noqa: E402


def fake_run(answers: dict[str, str]):
    """A stand-in for kbdlayout._run: the answer whose key is in the call."""
    def run(arguments: list[str]) -> str:
        line = " ".join(arguments)
        for key, answer in answers.items():
            if key in line:
                return answer
        return ""
    return run


KDE_TWO = 'a(sss) 2 "us" "" "English (US)" "tr" "" "Turkish (F)"\n'


class KlidTest(unittest.TestCase):
    def test_layouts_and_variants(self):
        self.assertEqual("0x0000041F", kbdlayout.klid("tr"))
        self.assertEqual("0x0001041F", kbdlayout.klid("tr", "f"))
        self.assertEqual("0x0000041F", kbdlayout.klid("TR", ""))
        # An unlisted variant keeps its layout's keys...
        self.assertEqual("0x00000407", kbdlayout.klid("de", "nodeadkeys"))
        # ...unless the keys sit elsewhere: then FreeRDP decides.
        self.assertEqual("", kbdlayout.klid("us", "colemak"))
        self.assertEqual("0x00010409", kbdlayout.klid("us", "dvorak"))
        self.assertEqual("", kbdlayout.klid("xx"))

    def test_ids_are_full_length(self):
        for name, value in kbdlayout.KLIDS.items():
            self.assertRegex(value, r"^0x[0-9A-F]{8}$", name)


class DetectTest(unittest.TestCase):
    def setUp(self):
        self.config = tempfile.TemporaryDirectory()
        patcher = unittest.mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": self.config.name, "WAYLAND_DISPLAY": "wayland-0",
            "XDG_CURRENT_DESKTOP": "KDE"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.config.cleanup)

    def detect(self, answers: dict[str, str]) -> tuple[str, str]:
        with unittest.mock.patch.object(kbdlayout, "_run", fake_run(answers)):
            return kbdlayout.detect_xkb()

    def test_not_needed_under_x11(self):
        with unittest.mock.patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}):
            os.environ.pop("WAYLAND_DISPLAY")
            self.assertEqual("", kbdlayout.detect())

    def test_kde_active_layout_with_its_variant(self):
        (Path(self.config.name) / "kxkbrc").write_text(
            "[Layout]\nLayoutList=us,tr\nVariantList=,f\nUse=true\n", "utf-8")
        got = self.detect({"getLayoutsList": KDE_TWO, "getLayout": "u 1\n"})
        self.assertEqual(("tr", "f"), got)
        got = self.detect({"getLayoutsList": KDE_TWO, "getLayout": "u 0\n"})
        self.assertEqual(("us", ""), got)

    def test_kde_without_its_own_settings_uses_the_system_variant(self):
        got = self.detect({
            "getLayoutsList": 'a(sss) 1 "tr" "" "Türkçe"\n',
            "getLayout": "u 0\n",
            "X11Layout": 's "tr"\n', "X11Variant": 's "f"\n'})
        self.assertEqual(("tr", "f"), got)

    def test_system_layout_when_kde_does_not_answer(self):
        got = self.detect({"X11Layout": 's "de,us"\n',
                           "X11Variant": 's "nodeadkeys,"\n'})
        self.assertEqual(("de", "nodeadkeys"), got)

    def test_gnome(self):
        os.environ["XDG_CURRENT_DESKTOP"] = "GNOME"
        got = self.detect({"mru-sources": "[('xkb', 'tr+f'), ('xkb', 'us')]\n"})
        self.assertEqual(("tr", "f"), got)

    def test_nothing_known(self):
        os.environ.pop("XKB_DEFAULT_LAYOUT", None)
        self.assertEqual(("", ""), self.detect({}))
        with unittest.mock.patch.object(kbdlayout, "_run", fake_run({})):
            self.assertEqual("", kbdlayout.detect())


class UseWatchTest(unittest.TestCase):
    def test_source_running(self):
        listing = ("57\talsa_input.pci\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n"
                   "62\turdp_tablet_mic\tPipeWire\tfloat32le 1ch 48000Hz\tIDLE\n")
        self.assertFalse(tabletuse.source_running(listing, "urdp_tablet_mic"))
        self.assertTrue(tabletuse.source_running(
            listing.replace("IDLE", "RUNNING"), "urdp_tablet_mic"))
        self.assertFalse(tabletuse.source_running("", "urdp_tablet_mic"))

    def test_device_users(self):
        with tempfile.TemporaryDirectory() as root:
            device = Path(root) / "video9"
            device.write_bytes(b"")
            proc = Path(root) / "proc"
            for pid, target in ((100, device), (200, device),
                                (300, Path(root) / "other")):
                (proc / str(pid) / "fd").mkdir(parents=True)
                os.symlink(target, proc / str(pid) / "fd" / "3")
            (proc / "self").mkdir()
            got = tabletuse.device_users(str(device), {200}, str(proc))
            self.assertEqual({100}, got)

    def test_demand_on_at_once_off_after_hold(self):
        seen = []
        changed = threading.Event()

        def note(on):
            seen.append(on)
            changed.set()

        demand = tabletuse.Demand(note, hold=0.1)
        demand.update(True)
        demand.update(True)
        self.assertEqual([True], seen)
        demand.update(False)
        demand.update(True)                 # back before the hold ran out
        time.sleep(0.2)
        self.assertEqual([True], seen)
        changed.clear()
        demand.update(False)
        self.assertTrue(changed.wait(2))
        self.assertEqual([True, False], seen)
        demand.close()
        demand.update(True)
        self.assertEqual([True, False], seen)

    def test_demand_ignores_a_timer_that_was_replaced(self):
        # The hold ran out at the very moment the device was opened again:
        # the timer fired, but update(True) had already taken it back.
        seen = []
        demand = tabletuse.Demand(seen.append, hold=60)
        demand.update(True)
        demand.update(False)
        fired = demand._timer
        demand.update(True)                 # cancels; fired is no longer it
        demand._timer = None
        with unittest.mock.patch.object(threading, "current_thread",
                                        return_value=fired):
            demand._release()
        self.assertEqual([True], seen)
        self.assertTrue(demand.wanted)
        demand.close()

    def test_mic_events_that_concern_us(self):
        watch = tabletuse.MicWatch("urdp_tablet_mic", lambda on: None)
        self.assertTrue(watch._concerns_us(b"Event 'change' on source #3\n"))
        watch._index = "62"
        self.assertFalse(watch._concerns_us(b"Event 'change' on source #3\n"))
        self.assertFalse(watch._concerns_us(b"Event 'change' on source #620\n"))
        self.assertTrue(watch._concerns_us(b"Event 'change' on source #62\n"))
        self.assertTrue(watch._concerns_us(
            b"Event 'new' on source-output #90\n"))
        self.assertEqual((True, "62"), tabletuse.source_state(
            "62\turdp_tablet_mic\tPipeWire\tx\tRUNNING\n", "urdp_tablet_mic"))


class StaleWatcherTest(unittest.TestCase):
    def test_a_stopped_watcher_has_no_say(self):
        from urdp import tablet
        owner = unittest.mock.Mock()
        owner._tell_lock = threading.Lock()
        owner._mic_bridge = owner._camera_bridge = None
        current, old = object(), object()
        owner._mic_watch = owner._camera_watch = current
        owner._mic_wanted = owner._camera_wanted = False
        tablet.TabletScreen._mic_use(owner, True, old)
        tablet.TabletScreen._camera_use(owner, True, old)
        self.assertFalse(owner._mic_wanted)
        self.assertFalse(owner._camera_wanted)
        tablet.TabletScreen._mic_use(owner, True, current)
        tablet.TabletScreen._camera_use(owner, True, current)
        self.assertTrue(owner._mic_wanted)
        self.assertTrue(owner._camera_wanted)


if __name__ == "__main__":
    unittest.main()
