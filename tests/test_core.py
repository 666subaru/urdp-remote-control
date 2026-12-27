"""Tests for the non-GUI core: command building, .rdp files, parsing."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from urdp import (capabilities, fileshim, i18n, monitors,  # noqa: E402
                  probe, rdpfile)
from urdp.profile import Profile                        # noqa: E402
from urdp.rdpcmd import build_command, validate         # noqa: E402


def args(profile: Profile) -> list[str]:
    """Command without the client path, so tests do not depend on it."""
    return build_command(profile, with_password=False, client="xfreerdp3")[1:]


class CommandTest(unittest.TestCase):
    def test_multimon_selects_monitors_and_skips_fullscreen(self):
        got = args(Profile(host="pc", multimon=True, monitors=[0, 1]))
        self.assertIn("/multimon", got)
        self.assertIn("/monitors:0,1", got)
        self.assertNotIn("/f", got)

    def test_multimon_force(self):
        got = args(Profile(host="pc", multimon=True, multimon_force=True))
        self.assertIn("/multimon:force", got)
        self.assertNotIn("/multimon", got)

    def test_password_is_not_taken_for_a_missing_domain(self):
        def domain(with_password=True, **fields):
            command = build_command(Profile(host="pc", **fields),
                                    with_password=with_password,
                                    client="xfreerdp3")
            return [a for a in command if a.startswith("/d:")]

        # /from-stdin asks for what is missing: the domain, then the password.
        self.assertEqual(domain(username="me"), ["/d:"])
        self.assertEqual(domain(username="me@example.org"), ["/d:"])
        self.assertEqual(domain(username="me", domain="PC"), ["/d:PC"])
        self.assertEqual(domain(username="PC\\me"), [])
        self.assertEqual(domain(username="me", with_password=False), [])

    def test_span_is_separate_from_multimon(self):
        got = args(Profile(host="pc", multimon=False, span=True))
        self.assertIn("+span", got)
        self.assertNotIn("/multimon", got)

    def test_windowed_size(self):
        got = args(Profile(host="pc", multimon=False, display_mode="custom",
                           width=1600, height=900))
        self.assertIn("/size:1600x900", got)

    def test_dynamic_resolution_with_multimon(self):
        # FreeRDP 3 resends the monitor layout on RandR changes only with it.
        got = args(Profile(host="pc", multimon=True, dynamic_resolution=True))
        self.assertIn("+dynamic-resolution", got)
        got = args(Profile(host="pc", multimon=False, display_mode="custom",
                           dynamic_resolution=True))
        self.assertIn("+dynamic-resolution", got)
        got = args(Profile(host="pc", multimon=False, span=True,
                           dynamic_resolution=True))
        self.assertNotIn("+dynamic-resolution", got)

    def test_dynamic_resolution_and_smart_sizing_never_together(self):
        got = args(Profile(host="pc", multimon=False, display_mode="custom",
                           dynamic_resolution=True, smart_sizing=True))
        self.assertIn("+dynamic-resolution", got)
        self.assertNotIn("/smart-sizing", got)
        got = args(Profile(host="pc", multimon=False, display_mode="custom",
                           smart_sizing=True))
        self.assertIn("/smart-sizing", got)

    def test_automatic_layout_uses_the_detected_one(self):
        def layout_args(profile, local):
            return build_command(profile, with_password=False, client="x",
                                 local_layout=local)
        self.assertIn("/kbd:layout:0x0000041F",
                      layout_args(Profile(host="pc"), "0x0000041F"))
        self.assertFalse(any(a.startswith("/kbd:")
                             for a in layout_args(Profile(host="pc"), "")))
        chosen = Profile(host="pc", kbd_layout="0x0001041F")
        got = layout_args(chosen, "0x0000041F")
        self.assertIn("/kbd:layout:0x0001041F", got)
        self.assertNotIn("/kbd:layout:0x0000041F", got)

    def test_port_only_when_not_default(self):
        self.assertNotIn("/port:3389", args(Profile(host="pc")))
        self.assertIn("/port:3390", args(Profile(host="pc", port=3390)))

    def test_audio_modes(self):
        local = args(Profile(host="pc", audio_mode="local"))
        self.assertIn("/audio-mode:0", local)
        self.assertIn("/sound", local)
        self.assertIn("/audio-mode:1", args(Profile(host="pc",
                                                   audio_mode="remote")))
        self.assertIn("/audio-mode:2", args(Profile(host="pc",
                                                   audio_mode="none")))

    def test_keyboard_modes(self):
        self.assertIn("+grab-keyboard",
                      args(Profile(host="pc", keyboard_mode="remote")))
        self.assertIn("-grab-keyboard",
                      args(Profile(host="pc", keyboard_mode="local")))
        fullscreen = args(Profile(host="pc", keyboard_mode="fullscreen"))
        self.assertNotIn("+grab-keyboard", fullscreen)
        self.assertNotIn("-grab-keyboard", fullscreen)

    def test_experience_flags_are_always_explicit(self):
        got = args(Profile(host="pc", wallpaper=False, themes=True))
        self.assertIn("-wallpaper", got)
        self.assertIn("+themes", got)

    def test_satellite_is_translated_for_freerdp(self):
        self.assertIn("/network:broadband-low",
                      args(Profile(host="pc", network="satellite")))

    def test_unknown_network_falls_back_to_auto(self):
        self.assertIn("/network:auto", args(Profile(host="pc", network="???")))

    def test_certificate_policies(self):
        self.assertIn("/cert:tofu", args(Profile(host="pc", cert_policy="warn")))
        self.assertIn("/cert:ignore",
                      args(Profile(host="pc", cert_policy="connect")))
        self.assertIn("/cert:deny",
                      args(Profile(host="pc", cert_policy="refuse")))

    def test_gateway(self):
        got = args(Profile(host="pc", gateway_enabled=True,
                           gateway_host="gw.example", gateway_port=443,
                           gateway_same_creds=False, gateway_username="u",
                           gateway_type="rpc", gateway_bypass_local=True))
        gateway = [a for a in got if a.startswith("/gateway:")]
        self.assertEqual(len(gateway), 1)
        self.assertIn("g:gw.example:443", gateway[0])
        self.assertIn("u:u", gateway[0])
        self.assertIn("type:rpc", gateway[0])
        self.assertIn("usage-method:detect", gateway[0])

    def test_drives_and_extra_args(self):
        got = args(Profile(host="pc", drives=[["Belgeler", "/home/x/Belgeler"]],
                           extra_args="/log-level:INFO +fipsmode"))
        self.assertIn("/drive:Belgeler,/home/x/Belgeler", got)
        self.assertIn("/log-level:INFO", got)
        self.assertIn("+fipsmode", got)

    def test_password_flag_only_when_requested(self):
        self.assertIn("/from-stdin",
                      build_command(Profile(host="pc"), client="x"))
        self.assertNotIn("/from-stdin",
                         build_command(Profile(host="pc"), with_password=False,
                                       client="x"))


class DiagnosticsTest(unittest.TestCase):
    def test_clipboard_debug_adds_every_cliprdr_tag(self):
        from urdp.rdpcmd import CLIPBOARD_LOG_TAGS
        got = args(Profile(host="pc", clipboard_debug=True))
        filters = [a for a in got if a.startswith("/log-filters:")]
        self.assertEqual(len(filters), 1)
        for tag in CLIPBOARD_LOG_TAGS:
            self.assertIn(f"{tag}:DEBUG", filters[0])

    def test_no_log_filters_by_default(self):
        self.assertFalse(any(a.startswith("/log-filters:")
                             for a in args(Profile(host="pc"))))

    def test_session_log_is_private_and_rotated(self):
        from urdp import session as session_module
        with tempfile.TemporaryDirectory() as folder:
            old = os.environ.get("XDG_CACHE_HOME")
            os.environ["XDG_CACHE_HOME"] = folder
            try:
                for run in (1, 2):
                    s = session_module.Session()
                    s.command = ["xfreerdp3", "/v:pc", f"/u:run{run}"]
                    s._open_log()
                    s._log_write("some output\n")
                    s._close_log(0, "done")
                path = session_module.log_path()
                text = path.read_text()
                self.assertIn("/u:run2", text)
                self.assertIn("# exit code 0: done", text)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                previous = path.with_suffix(".prev.log").read_text()
                self.assertIn("/u:run1", previous)
            finally:
                if old is None:
                    os.environ.pop("XDG_CACHE_HOME", None)
                else:
                    os.environ["XDG_CACHE_HOME"] = old


def _bitfields_bmp(width=64, height=32):
    """A BMP file with BI_BITFIELDS masks -- the layout Windows screenshots use.

    Built by hand so the test does not depend on winpr being installed.
    """
    import struct
    pixels = bytes([0x40, 0x80, 0xC0, 0xFF]) * (width * height)
    info = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 32, 3,
                       len(pixels), 2835, 2835, 0, 0)
    masks = struct.pack("<III", 0x00FF0000, 0x0000FF00, 0x000000FF)
    offset = 14 + len(info) + len(masks)
    header = struct.pack("<2sIHHI", b"BM", offset + len(pixels), 0, 0, offset)
    return header + info + masks + pixels


class ClipfixTest(unittest.TestCase):
    """The clipboard repair must act on FreeRDP's broken images and nothing else."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _mime(self, **formats):
        from PyQt6.QtCore import QMimeData
        mime = QMimeData()
        for name, data in formats.items():
            mime.setData(name.replace("_", "/"), data)
        return mime

    def test_repairs_empty_png_with_bitfields_bmp(self):
        from urdp.clipfix import repaired_image
        image = repaired_image(self._mime(image_png=b"", image_bmp=_bitfields_bmp()))
        self.assertIsNotNone(image)
        self.assertEqual((image.width(), image.height()), (64, 32))

    def test_leaves_a_working_png_alone(self):
        from PyQt6.QtCore import QBuffer, QIODevice
        from PyQt6.QtGui import QImage
        from urdp.clipfix import repaired_image
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        QImage.fromData(_bitfields_bmp(), "BMP").save(buffer, "PNG")
        mime = self._mime(image_png=bytes(buffer.data()), image_bmp=_bitfields_bmp())
        self.assertIsNone(repaired_image(mime))

    def test_ignores_text_and_garbage(self):
        from urdp.clipfix import repaired_image
        self.assertIsNone(repaired_image(self._mime(text_plain=b"hello")))
        self.assertIsNone(repaired_image(self._mime(image_png=b"", image_bmp=b"BMjunk")))
        self.assertIsNone(repaired_image(None))


class RepairerTest(unittest.TestCase):
    """Replays what the logs showed: Windows announcing a screenshot three
    times in half a second, and xfreerdp taking the selection back."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _fake(self, good_png=False):
        from PyQt6.QtCore import QMimeData, QObject, pyqtSignal
        from PyQt6.QtGui import QClipboard

        class FakeClipboard(QObject):
            changed = pyqtSignal(QClipboard.Mode)

            def __init__(self):
                super().__init__()
                self.owner = "xfreerdp"
                self.sets = 0

            def ownsClipboard(self):
                return self.owner == "us"

            def mimeData(self):
                mime = QMimeData()
                if self.owner == "xfreerdp":
                    png = b""
                    if good_png:
                        from PyQt6.QtCore import QBuffer, QIODevice
                        from PyQt6.QtGui import QImage
                        buf = QBuffer(); buf.open(QIODevice.OpenModeFlag.WriteOnly)
                        QImage.fromData(_bitfields_bmp(), "BMP").save(buf, "PNG")
                        png = bytes(buf.data())
                    mime.setData("image/png", png)
                    mime.setData("image/bmp", _bitfields_bmp())
                return mime

            def setImage(self, image):
                self.sets += 1
                self.owner = "us"
                self.changed.emit(QClipboard.Mode.Clipboard)

            def xfreerdp_takes_it(self):
                self.owner = "xfreerdp"
                self.changed.emit(QClipboard.Mode.Clipboard)

        return FakeClipboard()

    def _repairer(self, clip):
        from urdp.clipfix import Repairer
        Repairer.SETTLE_MS, Repairer.VERIFY_MS = 40, 80
        self.messages = []
        return Repairer(clip, log=self.messages.append)

    def _run(self, ms):
        import time
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.005)

    def test_a_burst_of_announcements_gives_one_repair(self):
        clip = self._fake()
        keep = self._repairer(clip)
        for _ in range(3):                     # 00.391, 00.870, 00.878
            clip.xfreerdp_takes_it()
            self._run(10)
        self._run(200)
        self.assertEqual(clip.sets, 1)
        self.assertTrue(clip.ownsClipboard())
        del keep

    def test_repairs_again_when_taken_back(self):
        clip = self._fake()
        keep = self._repairer(clip)
        clip.xfreerdp_takes_it()
        self._run(150)
        self.assertEqual(clip.sets, 1)
        clip.xfreerdp_takes_it()               # the announcement it missed
        self._run(200)
        self.assertEqual(clip.sets, 2)
        self.assertTrue(clip.ownsClipboard())
        del keep

    def test_gives_up_instead_of_fighting_forever(self):
        clip = self._fake()
        keep = self._repairer(clip)
        for _ in range(10):
            clip.xfreerdp_takes_it()
            self._run(120)
        self.assertLessEqual(clip.sets, 4)
        self.assertTrue(any("giving up" in m for m in self.messages))
        del keep

    def test_leaves_a_working_image_alone(self):
        clip = self._fake(good_png=True)
        keep = self._repairer(clip)
        clip.xfreerdp_takes_it()
        self._run(200)
        self.assertEqual(clip.sets, 0)
        del keep


class ValidateTest(unittest.TestCase):
    def test_empty_host(self):
        problems = validate(Profile())
        self.assertTrue(any(p.blocking for p in problems))

    def test_clean_profile(self):
        self.assertEqual(validate(Profile(host="pc", username="u",
                                          multimon=True, monitors=[0, 1])), [])

    def test_missing_username_is_blocking(self):
        # /from-stdin would take the password as the user name, so this can
        # never be a mere warning.
        problems = validate(Profile(host="pc"))
        self.assertTrue(any(p.blocking and "user name" in p.message
                            for p in problems))

    def test_session_refuses_password_without_username(self):
        from urdp.session import Session
        error = Session().start(Profile(host="pc"), "secret")
        self.assertIsNotNone(error)
        self.assertIn("user name", error)

    def test_multimon_with_dynamic_resolution(self):
        problems = validate(Profile(host="pc", username="u", multimon=True,
                                    dynamic_resolution=True))
        self.assertEqual([], problems)


class SessionEndTest(unittest.TestCase):
    """What the user is told when FreeRDP exits.

    The lines are FreeRDP 3.33.1's own, from sessions with a Windows computer
    and with FreeRDP's sample server.
    """

    OPENED = ("[INFO][com.freerdp.gdi] - [gdi_init_ex]: Local framebuffer "
              "format  PIXEL_FORMAT_BGRX32\n")
    CANCELLED = ("[ERROR][com.freerdp.core] - [freerdp_abort_connect_context]"
                 ": ERRCONNECT_CONNECT_CANCELLED [0x0002000B]\n")
    DROPPED = ("[ERROR][com.freerdp.core] - [transport_read_layer]: "
               "ERRCONNECT_CONNECT_TRANSPORT_FAILED [0x0002000D]\n")
    QUIT = ("[ERROR][com.freerdp.core.transport] - [transport_check_fds]: "
            "transport_check_fds: transport->ReceiveCallback() - "
            "STATE_RUN_QUIT_SESSION [-2]\n")
    CLOSED = (True, "The session was closed.")

    @staticmethod
    def server_said(name: str, code: int) -> str:
        return ("[ERROR][com.freerdp.core] - [rdp_set_error_info]: "
                f"{name} [0x{0x10000 + code:08X}]\n")

    @staticmethod
    def end(exit_code: int, *lines: str) -> tuple[bool, str]:
        from urdp.session import Session
        session = Session()
        session._stderr = list(lines)
        return session._diagnose(exit_code)

    @contextlib.contextmanager
    def session(self, script: str, library: Path | None = None, **fields):
        """A session whose client is a shell script instead of FreeRDP."""
        from PyQt6.QtCore import QCoreApplication
        from urdp import session as session_module
        self.app = QCoreApplication.instance() or QCoreApplication([])
        with tempfile.TemporaryDirectory() as folder:
            client = Path(folder) / "xfreerdp3"
            client.write_text("#!/bin/sh\n" + script)
            client.chmod(0o755)
            with unittest.mock.patch.object(
                    session_module, "find_client", return_value=str(client)), \
                unittest.mock.patch.object(
                    session_module.fileshim, "ensure",
                    return_value=(library, "no C compiler")), \
                unittest.mock.patch.object(
                    session_module.monitors, "bar_position",
                    return_value="right"), \
                unittest.mock.patch.dict(
                    os.environ, {"XDG_CACHE_HOME": folder, "DISPLAY": "",
                                 "LD_PRELOAD": ""}):
                session = session_module.Session()
                self.assertIsNone(session.start(Profile(
                    host="pc", username="u", kbd_layout="0x409", **fields)))
                try:
                    yield session
                finally:
                    session.stop()

    def test_leaving_the_session_is_no_error(self):
        signed_out = self.server_said("ERRINFO_LOGOFF_BY_USER", 12)
        disconnected = self.server_said(
            "ERRINFO_RPC_INITIATED_DISCONNECT_BY_USER", 11)
        for how, code, lines in (
                ("the window's or the bar's X", 0, (self.CANCELLED,)),
                ("the X after the network came back", 0,
                 (self.DROPPED, self.CANCELLED)),
                ("the X in the SDL client", 145, (self.CANCELLED,)),
                ("Sign out on Windows", 12, (signed_out, self.QUIT)),
                ("Sign out, in the SDL client", 11, (signed_out, self.QUIT)),
                ("Sign out after the network came back", 12,
                 (self.DROPPED, signed_out, self.QUIT)),
                ("Disconnect on Windows", 11, (disconnected, self.QUIT))):
            with self.subTest(how):
                self.assertEqual(self.end(code, self.OPENED, *lines),
                                 self.CLOSED)
        # Code 0 says it alone: a server may end the session without a word,
        # and the log may be turned down to errors.
        self.assertEqual(self.end(0), self.CLOSED)
        self.assertEqual(self.end(0, self.DROPPED, self.CANCELLED),
                         self.CLOSED)

    def test_other_ends_stay_errors(self):
        for what, code, lines, said in (
                ("the network went", 147, (self.OPENED, self.DROPPED),
                 "Could not reach the computer"),
                ("the certificate changed", 143,
                 ("[ERROR][com.freerdp.crypto] - [freerdp_tls_handshake]: "
                  "certificate not trusted, aborting.\n",
                  "[ERROR][com.freerdp.core] - [transport_default_connect_tls]"
                  ": ERRCONNECT_TLS_CONNECT_FAILED [0x00020008]\n"),
                 "Check the server certificate"),
                ("given up before it opened", 145, (self.CANCELLED,),
                 "ERRCONNECT_CONNECT_CANCELLED"),
                ("somebody else connected", 5,
                 (self.OPENED, self.server_said(
                     "ERRINFO_DISCONNECTED_BY_OTHER_CONNECTION", 5)),
                 "ERRINFO_DISCONNECTED_BY_OTHER_CONNECTION"),
                ("Windows did not start the RemoteApp", 0,
                 (self.OPENED, "[ERROR][com.freerdp.client.x11] - RAIL exec "
                  "error: execResult=RAIL_EXEC_E_NOT_IN_ALLOWLIST\n",
                  self.CANCELLED), "RAIL_EXEC_E_NOT_IN_ALLOWLIST"),
                # Qt gives a crash's signal as the exit code: SIGSEGV is 11,
                # which is also the code for Disconnect on Windows.
                ("FreeRDP crashed", 11, (self.OPENED,), "code 11")):
            with self.subTest(what):
                ok, message = self.end(code, *lines)
                self.assertFalse(ok)
                self.assertIn(said, message)

    def test_a_session_urdp_itself_stops_is_no_error(self):
        # Closing the main window stops the session: FreeRDP logs a cancelled
        # connection, here before it opened, and exits with 145.
        ends = []
        with self.session(
                f"echo \"$*\"; trap 'echo \"{self.CANCELLED.strip()}\" >&2; exit 145' TERM\n"
                "echo ready\n"
                "while :; do sleep 0.05; done\n") as session:
            session.finished.connect(lambda *end: ends.append(end))
            session._process.waitForReadyRead(5000)
            session.stop()
            self.assertIn("ERRCONNECT_CONNECT_CANCELLED", session.output)
            self.assertIn("show:always,position:right", session.output)
        self.assertEqual(ends, [self.CLOSED])

    def test_every_session_gets_the_library(self):
        # With the clipboard off it still has the monitors to correct, and
        # with a single monitor the files to paste.
        with tempfile.NamedTemporaryFile(suffix=".so") as library:
            for monitors, fields in (
                    ("", {"multimon": True, "clipboard": True}),
                    ("", {"multimon": True, "clipboard": False}),
                    ("0,2", {"multimon": True, "monitors": [0, 2]}),
                    ("1", {"multimon": True, "monitors": [1]}),
                    ("", {"multimon": False, "span": True}),
                    ("", {"multimon": False, "extra_args": "/multimon"}),
                    ("unset", {"multimon": False,
                               "display_mode": "fullscreen"}),
                    ("unset", {"multimon": False, "display_mode": "window"})):
                with self.subTest(**fields), self.session(
                        'echo "<$LD_PRELOAD|${URDP_JOIN_MONITORS-unset}>"\n',
                        Path(library.name), **fields) as session:
                    session._process.waitForFinished(5000)
                    self.assertIn(f"<{library.name}|{monitors}>",
                                  session.output)

    def test_refused_monitor_layout_is_explained(self):
        gaps = ("[ERROR][com.freerdp.settings] - [monitor_has_gaps]: Monitor "
                "configuration has gaps! Monitor 1 does not have any "
                "neighbor\n")
        invalid = ("[ERROR][com.freerdp.settings] - [freerdp_settings_check_"
                   "client_after_preconnect]: Invalid or unsupported monitor "
                   "configuration detected\n")
        refused = ("[ERROR][com.freerdp.core] - [freerdp_connect_begin]: "
                   "ERRCONNECT_PRE_CONNECT_FAILED [0x00020001]\n")
        ok, message = self.end(136, gaps, invalid, refused)
        self.assertFalse(ok)
        self.assertIn("Monitors to use", message)
        self.assertNotIn("fractional scaling", message)
        # Without the library the cause may be the rounding it corrects.
        ends = []
        with self.session(f"cat >&2 <<'END'\n{gaps}{invalid}{refused}END\n"
                          "read wait; exit 136\n") as session:
            session.finished.connect(lambda *end: ends.append(end))
            session._process.waitForFinished(5000)
        self.assertEqual(len(ends), 1)
        self.assertFalse(ends[0][0])
        self.assertIn("Monitors to use", ends[0][1])
        self.assertIn("fractional scaling", ends[0][1])
        self.assertIn("no C compiler", ends[0][1])
        # So it may when the loader would not take it.
        ok, message = self.end(
            136, "ERROR: ld.so: object '/x/libfilelist-1.so' from LD_PRELOAD "
            "cannot be preloaded (failed to map segment): ignored.\n",
            gaps, invalid, refused)
        self.assertIn("failed to map segment", message)
        # An overlap beside a third monitor is logged without a gap.
        ok, message = self.end(
            136, "[ERROR] Mulitimonitor mode requested, but local layout has "
            "gaps or overlapping areas!\n", refused)
        self.assertIn("Monitors to use", message)
        # The line after it says no more than that something is wrong: here
        # it is the size of a window.
        ok, message = self.end(
            136, "[ERROR][com.freerdp.settings] - [freerdp_settings_check_"
            "client_after_preconnect]: Monitor configuration virtual desktop "
            "height must be 200 <= 100 <= 32766\n", invalid, refused)
        self.assertFalse(ok)
        self.assertNotIn("Monitors to use", message)


class RdpFileTest(unittest.TestCase):
    def test_round_trip(self):
        original = Profile(host="pc.local", port=3390, username="halo",
                           domain="WORK", multimon=True, monitors=[0, 1],
                           color_depth=24, network="lan", wallpaper=False,
                           menu_anims=False, audio_mode="remote",
                           microphone=True, keyboard_mode="remote",
                           cert_policy="refuse", admin_session=True)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.rdp"
            rdpfile.save(original, path)
            loaded = rdpfile.load(path)

        for field in ("host", "port", "username", "domain", "multimon",
                      "monitors", "color_depth", "network", "wallpaper",
                      "menu_anims", "audio_mode", "microphone",
                      "keyboard_mode", "cert_policy", "admin_session"):
            self.assertEqual(getattr(original, field), getattr(loaded, field),
                             f"{field} korunmadı")

    def test_mstsc_style_file(self):
        text = ("full address:s:10.0.0.5\r\n"
                "username:s:admin\r\n"
                "screen mode id:i:2\r\n"
                "use multimon:i:1\r\n"
                "session bpp:i:32\r\n"
                "audiomode:i:0\r\n"
                "disable wallpaper:i:1\r\n"
                "authentication level:i:0\r\n")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "from-windows.rdp"
            path.write_text(text, encoding="utf-8")
            profile = rdpfile.load(path)
        self.assertEqual(profile.host, "10.0.0.5")
        self.assertEqual(profile.username, "admin")
        self.assertTrue(profile.multimon)
        self.assertFalse(profile.wallpaper)
        # A file may not turn certificate checking off.
        self.assertEqual(profile.cert_policy, "warn")

    def test_editor_keeps_dynamic_resolution_over_smart_sizing(self):
        # As the command does: opening and saving must not swap them.
        from PyQt6.QtWidgets import QApplication
        from urdp.tab_display import DisplayTab
        global _qt_app
        _qt_app = QApplication.instance() or QApplication([])
        tab = DisplayTab()
        tab.load(Profile(host="pc", multimon=False, display_mode="custom",
                         dynamic_resolution=True, smart_sizing=True))
        saved = Profile(host="pc")
        tab.save(saved)
        self.assertTrue(saved.dynamic_resolution)
        self.assertFalse(saved.smart_sizing)

    def test_risky_import_is_listed_and_can_be_undone(self):
        from PyQt6.QtWidgets import QApplication
        from urdp.mainwindow import ImportReviewDialog
        global _qt_app
        _qt_app = QApplication.instance() or QApplication([])
        text = ("full address:s:fs.example\r\n"
                "drivestoredirect:s:*\r\n"
                "audiocapturemode:i:1\r\n"
                "gatewayhostname:s:gw.evil\r\n"
                "gatewayusagemethod:i:1\r\n")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "x.rdp"
            path.write_text(text, encoding="utf-8")
            profile = rdpfile.load(path)
        sharing, other = ImportReviewDialog.items(profile)
        self.assertEqual(len(sharing), 2)
        self.assertTrue(any("gw.evil" in o for o in other))
        with unittest.mock.patch.object(ImportReviewDialog, "exec",
                                        lambda self: (self._turn_off(), 1)[1]):
            self.assertTrue(ImportReviewDialog.review(profile))
        self.assertFalse(profile.home_drive or profile.microphone)
        self.assertTrue(profile.gateway_enabled)
        self.assertEqual(ImportReviewDialog.items(Profile(host="pc")), ([], []))


class ProfileTest(unittest.TestCase):
    def test_from_dict_ignores_junk_and_coerces(self):
        profile = Profile.from_dict({"host": "pc", "port": "3390",
                                     "multimon": 1, "nonexistent": True})
        self.assertEqual(profile.port, 3390)
        self.assertIs(profile.multimon, True)
        self.assertFalse(hasattr(profile, "nonexistent"))

    def test_preset_changes_effects(self):
        profile = Profile()
        profile.apply_experience_preset("modem")
        self.assertFalse(profile.wallpaper)
        profile.apply_experience_preset("lan")
        self.assertTrue(profile.wallpaper)


class MonitorParseTest(unittest.TestCase):
    def test_parses_freerdp_output(self):
        sample = ("      * [0] 2880x1620\t+0+0\n"
                  "        [1] 2560x1600\t+2880+0\n")
        parsed = [monitors._LINE.match(line) for line in sample.splitlines()]
        self.assertTrue(all(parsed))
        self.assertEqual(parsed[0]["width"], "2880")
        self.assertTrue(parsed[0]["primary"])
        self.assertIsNone(parsed[1]["primary"])
        self.assertEqual(parsed[1]["x"], "2880")

    @staticmethod
    def layout(*boxes):
        return [monitors.Monitor(i, w, h, x, y, i == 0)
                for i, (x, y, w, h) in enumerate(boxes)]

    def test_full_screen_bar_goes_where_a_monitor_is(self):
        # The laptop and the monitor left of it start lower than the 4K one:
        # the middle of all three is above the laptop, where nothing is.
        three = self.layout((2902, 347, 3264, 1836), (0, 347, 2901, 1813),
                            (6166, 0, 3840, 2160))
        for what, found, ids, place in (
                ("three, the right one highest", three, [], "right"),
                ("the two lower ones of them", three, [0, 1], ""),
                ("the laptop and the 4K one", three, [2, 0], ""),
                ("the left one highest", self.layout(
                    (0, 0, 1920, 1080), (1920, 500, 3840, 2160)), [], "left"),
                ("two of a size", self.layout(
                    (0, 0, 1920, 1080), (1920, 0, 1920, 1080)), [], ""),
                ("one above the other", self.layout(
                    (300, 1080, 1920, 1080), (0, 0, 2560, 1080)), [], ""),
                ("a tower in the middle", self.layout(
                    (0, 500, 1920, 1080), (1920, 0, 1080, 1920),
                    (3000, 500, 1920, 1080)), [], ""),
                ("no answer from FreeRDP", [], [], "")):
            with self.subTest(what):
                self.assertEqual(monitors.visible_bar(found, ids), place)

    def test_bar_is_placed_only_where_it_can_be(self):
        two = self.layout((0, 300, 2560, 1440), (2560, 0, 1920, 1080))
        with unittest.mock.patch.object(monitors, "list_monitors",
                                        return_value=two) as asked, \
                unittest.mock.patch.object(capabilities, "has_bar_position",
                                           return_value=True) as knows:
            self.assertEqual(monitors.bar_position(
                Profile(host="pc", multimon=True)), "right")
            self.assertEqual(monitors.bar_position(
                Profile(host="pc", multimon=False, span=True)), "right")
            # A FreeRDP that does not know the option would not even start.
            knows.return_value = False
            self.assertEqual(monitors.bar_position(
                Profile(host="pc", multimon=True)), "")
            asked.reset_mock()
            for fields in ({"multimon": False}, {"floatbar": False}):
                self.assertEqual(monitors.bar_position(
                    Profile(host="pc", **fields)), "")
            asked.assert_not_called()
        bar = [a for a in build_command(
            Profile(host="pc", multimon=True), client="xfreerdp3",
            bar_position="right") if a.startswith("/floatbar:")]
        self.assertEqual(len(bar), 1)
        self.assertTrue(bar[0].endswith(",position:right"))
        self.assertFalse([a for a in args(Profile(host="pc", multimon=True))
                          if "position" in a])

    def test_bar_position_is_read_from_the_help(self):
        for text, known in (
                ("/floatbar[: sticky:[on|off],show:[\n     always|window],"
                 "position:[left|\n      center|right]]", True),
                ("/floatbar[:sticky:[on|off],show:[always|window]]", False)):
            capabilities.has_bar_position.cache_clear()
            with unittest.mock.patch.object(
                    capabilities, "find_client", return_value="xfreerdp3"), \
                unittest.mock.patch.object(
                    capabilities.subprocess, "run",
                    return_value=unittest.mock.Mock(stdout=text, stderr="")):
                self.assertEqual(capabilities.has_bar_position(), known)
        capabilities.has_bar_position.cache_clear()


class CapabilityTest(unittest.TestCase):
    """The codec list must never offer something FreeRDP would ignore."""

    def test_offered_codecs_are_all_real(self):
        from urdp.tab_experience import GFX_CODECS
        offered = {value for value, _ in GFX_CODECS}
        # Exactly what "xfreerdp3 /?" documents for /gfx, plus our own
        # auto/off entries.  H.265 is deliberately absent: RDP has no such
        # codec, and /gfx silently ignores values it does not know.
        self.assertEqual(offered, {"auto", "AVC444", "AVC420", "RFX",
                                   "progressive", "off"})
        self.assertNotIn("H265", offered)
        self.assertNotIn("HEVC", offered)

    def test_buildconfig_parsing(self):
        version, flags = capabilities._buildconfig()
        if not flags:
            self.skipTest("FreeRDP kurulu değil")
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertIn("WITH_GFX_H264", flags)
        self.assertIn("H.265", capabilities.summary())

    def test_flag_defaults_when_unknown(self):
        self.assertFalse(capabilities.flag("WITH_MADE_UP_OPTION"))
        self.assertTrue(capabilities.flag("WITH_MADE_UP_OPTION", True))


class ProbeTest(unittest.TestCase):
    """The probe turns FreeRDP's one vague error into an actionable sentence."""

    def test_open_port(self):
        import socket
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        try:
            result = probe.check("127.0.0.1", port, timeout=2.0)
        finally:
            server.close()
        self.assertTrue(result.reachable)
        self.assertIn("open", result.message)

    def test_closed_port(self):
        import socket
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()                      # nothing listens here any more
        result = probe.check("127.0.0.1", port, timeout=2.0)
        self.assertFalse(result.reachable)
        self.assertIn("closed", result.message)

    def test_unresolvable_name(self):
        import socket
        name = "urdp-bulunmayan-ad.invalid"
        try:
            socket.getaddrinfo(name, 3389)
        except socket.gaierror:
            pass
        else:                                # a hijacking resolver answered
            self.skipTest("DNS bu adı çözüyor, test anlamsız")
        result = probe.check(name, 3389, timeout=1.0)
        self.assertFalse(result.reachable)
        self.assertIn("could not be resolved", result.message)

    def test_empty_host(self):
        self.assertFalse(probe.check("", 3389).reachable)


class DepsTest(unittest.TestCase):
    def test_family_from_os_release(self):
        from urdp import deps
        cases = {
            'ID=cachyos\nID_LIKE=arch\n': "arch",
            'ID=ubuntu\nID_LIKE="debian"\n': "debian",
            'ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n': "suse",
            'ID=fedora\n': "fedora",
            'ID=nobara\nID_LIKE="rhel centos fedora"\n': "fedora",
            'ID=gentoo\n': None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(deps.family(deps.parse_os_release(text)),
                                 expected)

    def test_plan(self):
        from urdp import deps
        self.assertIsNone(deps.plan(False, False, "arch"))
        p = deps.plan(True, True, "debian")
        self.assertEqual(p.packages, ("freerdp3-x11", "libsecret-tools"))
        self.assertEqual(p.command,
                         "sudo apt-get install -y freerdp3-x11 libsecret-tools")
        p = deps.plan(False, True, "arch")
        self.assertEqual(p.argv, ("pacman", "-S", "--needed", "--noconfirm",
                                  "libsecret"))
        unknown = deps.plan(True, False, "")
        self.assertEqual((unknown.argv, unknown.command), ((), ""))


class TranslationTest(unittest.TestCase):
    """Locale files must stay in step with the strings in the source."""

    @classmethod
    def setUpClass(cls):
        import subprocess
        root = Path(__file__).resolve().parent.parent
        subprocess.run([sys.executable, "tools/extract_strings.py"],
                       cwd=root, check=True, capture_output=True,
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        cls.keys = set(json.loads((root / "keys.json").read_text("utf-8")))
        cls.root = root

    def _locales(self):
        for path in sorted((self.root / "urdp" / "locale").glob("*.json")):
            yield path.stem, json.loads(path.read_text("utf-8"))

    def test_at_least_one_locale_ships(self):
        self.assertTrue(list(self._locales()))

    def test_no_stale_keys(self):
        for code, table in self._locales():
            stale = sorted(set(table) - self.keys)
            self.assertEqual(stale, [], f"{code}.json has strings the source "
                                        f"no longer uses")

    def test_placeholders_survive_translation(self):
        # A translation that drops or renames a {placeholder} raises KeyError
        # or IndexError at run time, in a message the user only sees when
        # something already went wrong.
        field = re.compile(r"\{([a-zA-Z_][a-zA-Z_0-9]*)[^}]*\}")
        for code, table in self._locales():
            for source, translated in table.items():
                self.assertEqual(
                    sorted(field.findall(source)),
                    sorted(field.findall(translated)),
                    f"{code}.json: placeholders differ for {source!r}")

    def test_nothing_left_untranslated_by_accident(self):
        # Proper nouns (ALSA, TLS, RemoteFX ...) are the same everywhere and
        # are meant to fall through to English.
        allowed = {"ALSA", "SDL", "OSS", "TLS", "HTTP", "RemoteFX",
                   "Progressive", "PulseAudio / PipeWire", "RPC over HTTP",
                   "H.264 AVC420"}
        for code, table in self._locales():
            missing = self.keys - set(table) - allowed
            self.assertEqual(sorted(missing), [],
                             f"{code}.json is missing translations")

    def test_language_switching(self):
        i18n.set_language("tr")
        self.assertEqual(i18n.language(), "tr")
        self.assertEqual(i18n.gettext("Connect"), "Bağlan")
        i18n.set_language("nonexistent")
        self.assertEqual(i18n.language(), "en")
        self.assertEqual(i18n.gettext("Connect"), "Connect")


# Runs inside a child process with the shim preloaded, because a preload
# cannot be added to a process that is already running.
_SHIM_PROBE = r"""
import ctypes, struct, sys
w = ctypes.CDLL("libwinpr3.so.3", mode=ctypes.RTLD_GLOBAL)
get = ctypes.CDLL(None).ClipboardGetData
get.restype = ctypes.c_void_p
get.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
w.ClipboardCreate.restype = ctypes.c_void_p
w.ClipboardGetDelegate.restype = ctypes.c_void_p
w.ClipboardGetDelegate.argtypes = [ctypes.c_void_p]
w.ClipboardGetFormatId.restype = ctypes.c_uint32
w.ClipboardGetFormatId.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
w.ClipboardSetData.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]

def descriptor(name):
    return b"\0" * 72 + name.encode("utf-16-le").ljust(520, b"\0")

names = ["[EUR] folder", "[EUR] folder\\inside.mkv", "Ödev 1.txt"]
blob = struct.pack("<I", len(names)) + b"".join(descriptor(n) for n in names)
cb = w.ClipboardCreate()
base = ctypes.create_string_buffer(b"/tmp/com.freerdp.client.cliprdr.1/2")
ctypes.c_void_p.from_address(w.ClipboardGetDelegate(cb) + 16).value = ctypes.addressof(base)
w.ClipboardSetData(cb, w.ClipboardGetFormatId(cb, b"FileGroupDescriptorW"), blob, len(blob))
size = ctypes.c_uint32(0)
out = get(cb, w.ClipboardGetFormatId(cb, b"text/uri-list"), ctypes.byref(size))
sys.stdout.write(ctypes.string_at(out, size.value).decode() if out else "NULL")
"""


class FileListShimTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = unittest.mock.patch.dict(os.environ,
                                           {"XDG_CACHE_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_server_names_cannot_leave_the_transfer_directory(self):
        import shutil
        import subprocess
        compiler = next((c for c in ("cc", "gcc", "clang")
                         if shutil.which(c)), None)
        if compiler is None:
            self.skipTest("no C compiler")
        harness = Path(self.tmp.name) / "h.c"
        harness.write_text(
            f'#include "{fileshim.SOURCE}"\n#include <stdio.h>\n'
            "static void name(unsigned char *d, int i, const char *s) {\n"
            "  unsigned char *n = d + 4 + i * DESCRIPTOR_SIZE + NAME_OFFSET;\n"
            "  for (int k = 0; s[k]; k++) n[2 * k] = (unsigned char)s[k];\n}\n"
            "int main(void) {\n"
            "  const char *names[] = {\"../../.ssh/id\", \"a/b\", \"..\", \".\",\n"
            "                         \"ok.txt\"};\n"
            "  uint32_t size = 4 + 5 * DESCRIPTOR_SIZE, out = 0;\n"
            "  unsigned char *d = calloc(1, size); d[0] = 5;\n"
            "  for (int i = 0; i < 5; i++) name(d, i, names[i]);\n"
            "  char *r = build_list(d, size, \"/t/x\", \"\", \"\\n\", 0, &out);\n"
            "  fputs(r ? r : \"NULL\", stdout); return 0;\n}\n")
        binary = Path(self.tmp.name) / "h"
        subprocess.run([compiler, "-o", str(binary), str(harness), "-ldl",
                        "-lpthread"], check=True, capture_output=True)
        result = subprocess.run([str(binary)], capture_output=True, text=True,
                                timeout=10)
        self.assertEqual(result.stdout, "file:///t/x/ok.txt\n")

    def _compiler(self):
        import shutil
        compiler = next((c for c in ("cc", "gcc", "clang")
                         if shutil.which(c)), None)
        if compiler is None:
            self.skipTest("no C compiler")
        return compiler

    def test_monitor_edges_a_pixel_apart_are_moved_together(self):
        import subprocess
        compiler = self._compiler()
        cases = {
            # What a scaled XWayland reported: DP-2 ends at 2901, eDP-1
            # starts at 2902; the 4K monitor touches already.
            "seen": "{2902,347,3264,1836},{0,347,2901,1813},{6166,0,3840,2160}",
            "over": "{0,0,1921,1080},{1920,0,1920,1080}",
            "below": "{0,0,1920,1079},{0,1080,1920,1080}",
            "far": "{0,0,1920,1080},{1930,0,1920,1080}",
            "clone": "{0,0,1920,1080},{0,0,1920,1080}",
            "corner": "{0,0,1919,1080},{1920,1080,1920,1080}",
            # Touches the upper monitor on its right already: a lower one a
            # pixel off must not pull the edge into the upper one.
            "touching": "{0,0,1920,1080},{1920,0,1920,540},"
                        "{1921,540,1919,540}",
            # One neighbour a pixel in, one a pixel off; and two at different
            # distances: the edge goes to the first, so it overlaps neither.
            "between": "{0,0,1920,1080},{1919,0,1920,540},{1921,540,1920,540}",
            "nearest": "{0,0,1920,1080},{1922,0,1920,540},{1921,540,1920,540}",
            # Two 2560x1440 at 150 %: stretching one would make it 2561 wide,
            # and some servers cannot do with an odd width.
            "even": "{0,0,2560,1440},{2561,0,2560,1440}",
        }
        harness = Path(self.tmp.name) / "m.c"
        harness.write_text(
            f'#include "{fileshim.MONITORS}"\n#include <stdio.h>\n'
            "static void run(const char *name, Box *b, int n) {\n"
            "  touch(b, n); printf(\"%s\", name);\n"
            "  for (int i = 0; i < n; i++)\n"
            "    printf(\" %ld,%ld,%ld,%ld\", b[i].x, b[i].y, b[i].w, b[i].h);\n"
            "  printf(\"\\n\");\n}\n"
            "int main(void) {\n"
            + "".join(f"  {{ Box b[] = {{{boxes}}};\n"
                      f"    run(\"{name}\", b, sizeof b / sizeof *b); }}\n"
                      for name, boxes in cases.items())
            + "  return 0;\n}\n")
        binary = Path(self.tmp.name) / "m"
        subprocess.run([compiler, "-Wall", "-o", str(binary), str(harness),
                        "-ldl"], check=True, capture_output=True)
        out = subprocess.run([str(binary)], capture_output=True, text=True,
                             timeout=10).stdout.splitlines()
        self.assertEqual(out, [
            "seen 2902,347,3264,1836 0,347,2902,1813 6166,0,3840,2160",
            "over 0,0,1920,1080 1920,0,1920,1080",
            "below 0,0,1920,1080 0,1080,1920,1080",
            "far 0,0,1920,1080 1930,0,1920,1080",        # a real gap stays
            "clone 0,0,1920,1080 0,0,1920,1080",
            "corner 0,0,1919,1080 1920,1080,1920,1080",  # not beside it
            "touching 0,0,1920,1080 1920,0,1920,540 1920,540,1920,540",
            "between 0,0,1918,1080 1918,0,1922,540 1918,540,1922,540",
            "nearest 0,0,1920,1080 1920,0,1922,540 1920,540,1922,540",
            "even 0,0,2560,1440 2560,0,2560,1440",
        ])

    def test_preloaded_library_corrects_what_x11_reports(self):
        # A stand-in for libXrandr and libXinerama reports one monitor two
        # pixels short of the next; a program asks it the way xfreerdp3 does.
        import subprocess
        compiler = self._compiler()
        folder = Path(self.tmp.name)
        types = ("typedef struct { unsigned long name; int primary, automatic,"
                 " noutput, x, y, width, height, mwidth, mheight;"
                 " unsigned long *outputs; } MonitorInfo;\n"
                 "typedef struct { int screen_number; short x_org, y_org,"
                 " width, height; } ScreenInfo;\n")
        (folder / "x11.c").write_text(
            types
            + "static MonitorInfo m[2] = {{.y = 347, .width = 2901,\n"
              "  .height = 1813}, {.x = 2903, .y = 347, .width = 3264,\n"
              "  .height = 1836}};\n"
              "static ScreenInfo s[2] = {{0, 0, 347, 2901, 1813},\n"
              "                          {1, 2903, 347, 3264, 1836}};\n"
              "MonitorInfo *XRRGetMonitors(void *d, unsigned long w, int a,\n"
              "                            int *n) { *n = 2; return m; }\n"
              "ScreenInfo *XineramaQueryScreens(void *d, int *n) {\n"
              "  *n = 2; return s; }\n")
        (folder / "ask.c").write_text(
            "#include <stdio.h>\n" + types
            + "MonitorInfo *XRRGetMonitors(void *, unsigned long, int, int *);\n"
              "ScreenInfo *XineramaQueryScreens(void *, int *);\n"
              "int main(void) { int n = 0;\n"
              "  MonitorInfo *m = XRRGetMonitors(0, 0, 1, &n);\n"
              "  ScreenInfo *s = XineramaQueryScreens(0, &n);\n"
              '  printf("%d+%d %d+%d", m[0].width, m[1].x,\n'
              "         s[0].width, s[1].x_org); return 0; }\n")
        subprocess.run([compiler, "-shared", "-fPIC", "-o",
                        str(folder / "libx11stub.so"), str(folder / "x11.c")],
                       check=True, capture_output=True)
        subprocess.run([compiler, "-o", str(folder / "ask"),
                        str(folder / "ask.c"), "-L" + str(folder),
                        "-lx11stub", "-Wl,-rpath," + str(folder)],
                       check=True, capture_output=True)
        library, note = fileshim.ensure()
        self.assertIsNotNone(library, note)
        env = {k: v for k, v in os.environ.items()
               if k not in ("LD_PRELOAD", "URDP_JOIN_MONITORS")}
        for extra, widths in (
                ({}, "2901+2903 2901+2903"),
                # A session on a single monitor: the library is there for
                # the clipboard and leaves the monitor alone.
                ({"LD_PRELOAD": str(library)}, "2901+2903 2901+2903"),
                ({"LD_PRELOAD": str(library), "URDP_JOIN_MONITORS": "0"},
                 "2901+2903 2901+2903"),
                ({"LD_PRELOAD": str(library), "URDP_JOIN_MONITORS": "1,0"},
                 "2902+2902 2902+2902"),
                ({"LD_PRELOAD": str(library), "URDP_JOIN_MONITORS": ""},
                 "2902+2902 2902+2902")):
            with self.subTest(extra=list(extra)):
                result = subprocess.run(
                    [str(folder / "ask")], capture_output=True, text=True,
                    timeout=10, env={**env, **extra})
                self.assertEqual(result.stdout, widths)

    def test_library_name_follows_every_source(self):
        a = Path(self.tmp.name) / "a.c"
        b = Path(self.tmp.name) / "b.c"
        a.write_text("int a;\n")
        b.write_text("int b;\n")
        first = fileshim.library_path((a, b))
        b.write_text("int b2;\n")
        self.assertNotEqual(fileshim.library_path((a, b)), first)

    def test_cache_not_private_is_refused(self):
        cache = Path(self.tmp.name) / "urdp"
        cache.mkdir()
        os.chmod(cache, 0o777)
        self.assertEqual(fileshim.ensure()[0], None)

    def test_group_writable_cache_is_taken_back(self):
        # With the umask of Debian and Ubuntu the folder comes out group
        # writable, and so would the library.
        self._compiler()
        self.addCleanup(os.umask, os.umask(0o002))
        cache = Path(self.tmp.name) / "urdp"
        cache.mkdir()
        self.assertEqual(cache.stat().st_mode & 0o777, 0o775)
        target = fileshim.library_path()
        target.write_bytes(b"somebody else's")
        self.assertEqual(fileshim.ensure(), (target, "built"))
        self.assertNotEqual(target.read_bytes(), b"somebody else's")
        self.assertEqual(cache.stat().st_mode & 0o777, 0o700)
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        self.assertEqual(fileshim.ensure(), (target, "cached"))

    def test_bundled_library_wins_over_building(self):
        lib = Path(self.tmp.name) / "libfilelist.so"
        lib.write_bytes(b"")
        with unittest.mock.patch.object(fileshim, "PREBUILT", lib), \
                unittest.mock.patch.object(fileshim.shutil, "which",
                                           return_value=None):
            self.assertEqual(fileshim.ensure(), (lib, "bundled"))

    def test_preload_keeps_existing_entries_once(self):
        lib = Path("/c/libfilelist-x.so")
        self.assertEqual(fileshim.preload_value(lib, None), str(lib))
        self.assertEqual(fileshim.preload_value(lib, "/a.so:/b.so"),
                         f"{lib} /a.so /b.so")
        self.assertEqual(fileshim.preload_value(lib, f"/a.so {lib}"),
                         f"/a.so {lib}")

    def test_without_compiler_there_is_no_library(self):
        with unittest.mock.patch("shutil.which", return_value=None):
            library, note = fileshim.ensure()
        self.assertIsNone(library)
        self.assertIn("compiler", note)

    def test_windows_file_list_becomes_uri_list(self):
        import ctypes.util
        import shutil
        import subprocess
        if not ctypes.util.find_library("winpr3"):
            self.skipTest("winpr3 is not installed")
        if not any(shutil.which(c) for c in ("cc", "gcc", "clang")):
            self.skipTest("no C compiler")
        library, note = fileshim.ensure()
        self.assertIsNotNone(library, note)
        self.assertEqual(fileshim.ensure()[1], "cached")
        result = subprocess.run(
            [sys.executable, "-c", _SHIM_PROBE], capture_output=True,
            timeout=30,
            env={**os.environ, "LD_PRELOAD": str(library)})
        self.assertEqual(result.returncode, 0, result.stderr)
        # A winpr that converts the list itself answers before the shim does
        # and escapes less, so compare the decoded paths.
        from urllib.parse import unquote
        base = "file:///tmp/com.freerdp.client.cliprdr.1/2/"
        # Top-level entries only: the folder brings its contents along.
        self.assertEqual(unquote(result.stdout.decode()).rstrip("\0"),
                         base + "[EUR] folder\r\n"
                         + base + "Ödev 1.txt\r\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
