"""Tests for the tablet screen: sizes, layout, QR codes and the web bridge."""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from urdp import qr, tablet, tabletcable, tabletvideo    # noqa: E402


#: One application for all tests here: when it goes, so do all Qt objects,
#: and one that a test made for itself could go in the middle of the next.
_QT: list = []


def setUpModule():
    from PyQt6.QtCore import QCoreApplication
    _QT.append(QCoreApplication.instance() or QCoreApplication([]))


def tearDownModule():
    _QT.clear()


class GeometryTest(unittest.TestCase):
    def test_sharp_uses_device_pixels_and_scale(self):
        # Galaxy Tab S9 Ultra in landscape: 1480 x 924 CSS px at ratio 2.
        self.assertEqual(tablet.geometry("sharp", 1480, 924, 2.0),
                         (2960, 1848, 2.0))

    def test_light_uses_css_pixels(self):
        self.assertEqual(tablet.geometry("light", 1480, 924, 2.0),
                         (1480, 924, 1.0))

    def test_fixed_size_ignores_tablet(self):
        self.assertEqual(tablet.geometry("1920x1200", 1480, 924, 2.0),
                         (1920, 1200, 1.0))

    def test_unknown_tablet_gets_default(self):
        self.assertEqual(tablet.geometry("sharp", 0, 0, 0),
                         (*tablet.DEFAULT_SIZE, 1.0))

    def test_scale_is_rounded_and_clamped(self):
        self.assertEqual(tablet.geometry("sharp", 1000, 600, 2.63)[2], 2.75)
        self.assertEqual(tablet.geometry("sharp", 1000, 600, 0.5)[2], 1.0)
        self.assertEqual(tablet.geometry("sharp", 1000, 600, 4.0)[2], 3.0)


def _output(name, x, y, w, h, scale=1, rotation=1):
    return {"name": name, "pos": {"x": x, "y": y}, "scale": scale,
            "rotation": rotation, "enabled": True, "connected": True,
            "currentModeId": "1",
            "modes": [{"id": "1", "size": {"width": w, "height": h}}]}


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.outputs = [_output("eDP-1", 0, 0, 1920, 1080),
                        _output("V", 1920, 0, 1480, 924)]

    def test_right(self):
        self.assertEqual(tablet.layout(self.outputs, "V", 1480, 924, "right"),
                         {"V": (1920, 0), "eDP-1": (0, 0)})

    def test_left_moves_the_others(self):
        self.assertEqual(tablet.layout(self.outputs, "V", 1480, 924, "left"),
                         {"V": (0, 0), "eDP-1": (1480, 0)})

    def test_above_and_below(self):
        self.assertEqual(tablet.layout(self.outputs, "V", 1480, 924, "above"),
                         {"V": (0, 0), "eDP-1": (0, 924)})
        self.assertEqual(tablet.layout(self.outputs, "V", 1480, 924, "below"),
                         {"V": (0, 1080), "eDP-1": (0, 0)})

    def test_scaled_and_rotated_screens_use_logical_size(self):
        outputs = [_output("A", 0, 0, 3840, 2160, scale=2),
                   _output("B", 1920, 0, 1920, 1080, rotation=2),
                   _output("V", 0, 0, 100, 100)]
        # A is 1920 wide logically, B is 1080 wide after rotation.
        self.assertEqual(tablet.layout(outputs, "V", 100, 100, "right"),
                         {"V": (3000, 0), "A": (0, 0), "B": (1920, 0)})

    def test_a_gap_left_by_kwin_is_closed(self):
        outputs = [_output("eDP-1", 2560, 0, 1920, 1080),
                   _output("V", 4480, 0, 1692, 1056)]
        self.assertEqual(tablet.layout(outputs, "V", 1692, 1056, "right"),
                         {"V": (1920, 0), "eDP-1": (0, 0)})


class SettingsTest(unittest.TestCase):
    def test_bad_values_are_replaced(self):
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.dict(
                os.environ, {"XDG_CONFIG_HOME": tmp}):
            path = tablet.settings_path()
            path.write_text(json.dumps({"port": 80, "position": "inside",
                                        "size": "huge", "code": "x"}))
            s = tablet.load_settings()
            self.assertEqual((s.port, s.position, s.size),
                             (tablet.DEFAULT_PORT, "right", "sharp"))
            self.assertEqual(len(s.code), 10)
            tablet.save_settings(s)
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            self.assertEqual(tablet.load_settings().code, s.code)


class QrTest(unittest.TestCase):
    def test_sizes_and_finder_patterns(self):
        for text, size in (("A", 21), ("x" * 40, 29), ("x" * 200, 57)):
            modules = qr.encode(text)
            self.assertEqual(len(modules), size)
            for x0, y0 in ((0, 0), (size - 7, 0), (0, size - 7)):
                ring = [modules[y0][x0 + i] for i in range(7)]
                self.assertEqual(ring, [True] * 7)
                self.assertFalse(modules[y0 + 1][x0 + 1])
                self.assertTrue(modules[y0 + 3][x0 + 3])

    def test_too_long(self):
        with self.assertRaises(ValueError):
            qr.encode("x" * 300)

    @unittest.skipUnless(shutil.which("zbarimg"), "zbarimg not installed")
    def test_a_reader_decodes_it(self):
        import zlib
        text = "http://192.168.1.20:1701/#k=abcdefghjk"
        modules = qr.encode(text)
        n = len(modules) + 8
        scale = 4
        rows = []
        for y in range(n * scale):
            yy = y // scale - 4
            rows.append(b"\0" + bytes(
                0 if 0 <= yy < len(modules) and 0 <= x // scale - 4 < len(modules)
                and modules[yy][x // scale - 4] else 255
                for x in range(n * scale)))

        def chunk(kind, data):
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data)))

        png = (b"\x89PNG\r\n\x1a\n"
               + chunk(b"IHDR", struct.pack(">IIBBBBB", n * scale, n * scale,
                                            8, 0, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(b"".join(rows)))
               + chunk(b"IEND", b""))
        with tempfile.NamedTemporaryFile(suffix=".png") as fh:
            fh.write(png)
            fh.flush()
            out = subprocess.run(["zbarimg", "-q", "--raw", fh.name],
                                 capture_output=True, text=True).stdout
        self.assertEqual(out.strip(), text)


class WebSocketTest(unittest.TestCase):
    def test_accept_key_matches_rfc_6455(self):
        self.assertEqual(tablet._accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
                         "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_unmask_round_trip(self):
        key = b"\x01\x02\x03\x04"
        data = bytes(range(37))
        self.assertEqual(tablet._unmask(tablet._unmask(data, key), key), data)
        self.assertEqual(tablet._unmask(b"\x01\x02", key), b"\x00\x00")

    def test_frame_lengths(self):
        self.assertEqual(tablet._frame(2, b"ab")[:2], b"\x82\x02")
        self.assertEqual(tablet._frame(2, b"x" * 300)[:4],
                         b"\x82\x7e\x01\x2c")
        self.assertEqual(tablet._frame(2, b"x" * 70000)[1], 127)


class _Owner:
    """Stands in for TabletScreen, with its real challenge, wrong-code and
    ticket logic: the code is "goodcode00", VNC is local."""

    key = tablet.TabletScreen.key
    new_nonce = tablet.TabletScreen.new_nonce
    check_proof = tablet.TabletScreen.check_proof
    new_ticket = tablet.TabletScreen.new_ticket
    use_ticket = tablet.TabletScreen.use_ticket
    audio_opened = tablet.TabletScreen.audio_opened
    audio_closed = tablet.TabletScreen.audio_closed
    _audio_out = tablet.TabletScreen._audio_out
    video_opened = tablet.TabletScreen.video_opened
    video_closed = tablet.TabletScreen.video_closed
    _video_out = tablet.TabletScreen._video_out
    _unit_out = tablet.TabletScreen._unit_out
    want_jpeg = tablet.TabletScreen.want_jpeg
    mic_opened = tablet.TabletScreen.mic_opened
    mic_closed = tablet.TabletScreen.mic_closed
    mic_in = tablet.TabletScreen.mic_in
    camera_opened = tablet.TabletScreen.camera_opened
    camera_closed = tablet.TabletScreen.camera_closed
    camera_in = tablet.TabletScreen.camera_in
    _mic_use = tablet.TabletScreen._mic_use
    _camera_use = tablet.TabletScreen._camera_use
    last_frame = tablet.TabletScreen.last_frame

    def __init__(self, vnc_port):
        self.vnc_port = vnc_port
        self.vnc_password = "pw123456"
        self.settings = tablet.Settings(code="goodcode00")
        self.salt = "0011223344556677"
        self._key = None
        self._lock = threading.Lock()
        self._bad_codes = 0
        self._bad_from = {}
        self._nonces = {}
        self._tickets = {}
        self._locked = unittest.mock.Mock()
        self.seen = []
        self.clients = []
        self.has_input = True
        self.has_audio = True
        self._audio = None
        self.has_video = True
        self._video = None
        self.heard = []
        self._mic = unittest.mock.Mock(write=self.heard.append)
        self._mic_bridge = None
        self.has_mic = True
        self.seen_pictures = []
        self._camera = unittest.mock.Mock(write=self.seen_pictures.append)
        self._camera_bridge = None
        self._mic_wanted = self._camera_wanted = False
        self._tell_lock = threading.Lock()
        self.camera_facing = "user"
        self._video_ready = True
        self._video_kbits = tabletvideo.START_KBITS
        self._capture = None
        self._last_frame = b""
        self._epoch = 1
        self.messages = []
        self.inputs = []

    def tablet_seen(self, w, h, ratio):
        self.seen.append((w, h, ratio))
        return False

    def bridge_opened(self, bridge, address):
        self.clients.append(address)

    def bridge_closed(self, bridge):
        self.clients.append(None)

    def input_opened(self, bridge):
        self.inputs.append("open")

    def input_closed(self, bridge):
        self.inputs.append("closed")

    def input_message(self, payload):
        self.messages.append(payload)


class ServerTest(unittest.TestCase):
    def setUp(self):
        # A fake VNC server that echoes whatever it gets, upper-cased.
        self.vnc = socket.socket()
        self.vnc.bind(("127.0.0.1", 0))
        self.vnc.listen(1)

        def echo():
            conn, _ = self.vnc.accept()
            with conn:
                while data := conn.recv(4096):
                    conn.sendall(data.upper())

        threading.Thread(target=echo, daemon=True).start()
        self.owner = _Owner(self.vnc.getsockname()[1])
        self.server = tablet._WebServer(0, self.owner)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.vnc.close()

    def get(self, path, headers=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                         headers=headers or {})
        with urllib.request.urlopen(request) as r:
            return r.status, r.headers, r.read()

    def hello(self, code="goodcode00", extra="", nonce=None):
        """The page's side of the challenge; returns (answer, key, nonce)."""
        challenge = json.loads(self.get("/nonce")[2])
        nonce = nonce or challenge["nonce"]
        key = tablet.derive_key(code, challenge["salt"])
        proof = tablet.proof(key, "hello", nonce).hex()
        _, _, body = self.get(f"/hello?n={nonce}&p={proof}{extra}")
        return json.loads(body), key, nonce

    def test_page_and_novnc_are_served_with_a_policy(self):
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"tablet.js", body)
        policy = headers["Content-Security-Policy"]
        self.assertIn("default-src 'self'", policy)
        self.assertIn("connect-src 'self';", policy)
        status, _, body = self.get("/novnc/core/rfb.js")
        self.assertIn(b"export default class RFB", body)
        status, headers, body = self.get("/keepawake.mp4")
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertEqual(body[4:8], b"ftyp")

    def test_no_files_outside_the_web_folder(self):
        for path in ("/../tablet.py", "/novnc/../../tablet.py",
                     "/%2e%2e/tablet.py", "/novnc/LICENSE.txt"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self.get(path)
            self.assertEqual(cm.exception.code, 404)
        with socket.create_connection(("127.0.0.1", self.port), 5) as sock:
            sock.sendall(b"GET /a\0.js HTTP/1.1\r\nHost: x\r\n\r\n")
            self.assertIn(b" 404 ", sock.recv(64))

    def test_hello_proves_the_code_without_sending_it(self):
        challenge = json.loads(self.get("/nonce")[2])
        self.assertEqual(challenge["rounds"], tablet.KEY_ROUNDS)
        self.assertIn("connecting", challenge["strings"])
        answer, _, _ = self.hello("badcode000")
        self.assertEqual((answer["ok"], answer["reason"]), (False, "code"))
        self.assertNotIn("password", answer)
        self.assertNotIn("ticket", answer)
        answer, key, nonce = self.hello(extra="&w=1480&h=924&dpr=2")
        self.assertTrue(answer["ok"])
        # The password is sealed: only the code's key opens it.
        self.assertNotIn("pw123456", json.dumps(answer))
        opened = bytes.fromhex(answer["password"])
        pad = tablet.proof(key, "vnc", nonce)
        self.assertEqual(bytes(a ^ b for a, b in zip(opened, pad)), b"pw123456")
        self.assertEqual(self.owner.seen, [(1480.0, 924.0, 2.0)])
        self.assertTrue(answer["ticket"])

    def test_a_challenge_answers_once(self):
        answer, _, nonce = self.hello()
        self.assertTrue(answer["ok"])
        answer, _, _ = self.hello(nonce=nonce)
        self.assertFalse(answer["ok"])
        answer, _, _ = self.hello(nonce="00" * 16)     # never handed out
        self.assertFalse(answer["ok"])
        self.assertEqual(self.owner._bad_codes, 0)     # not guesses

    def test_an_address_that_guesses_waits(self):
        _, _, body = self.get("/hello?n=x&p=")
        self.assertEqual(self.owner._bad_codes, 0)     # no answer, no guess
        for _ in range(tablet.IP_TRIES):
            self.assertEqual(self.hello("badcode000")[0]["reason"], "code")
        self.assertEqual(self.hello()[0]["reason"], "wait")
        self.owner._bad_from["127.0.0.1"] = (tablet.IP_TRIES, 0.0)
        self.assertTrue(self.hello()[0]["ok"])         # its wait is over
        self.assertNotIn("127.0.0.1", self.owner._bad_from)

    def test_lockout_after_many_wrong_answers(self):
        self.owner._bad_codes = tablet.MAX_BAD_CODES - 1
        self.assertEqual(self.hello("badcode000")[0]["reason"], "code")
        self.owner._locked.emit.assert_called_once()
        self.assertEqual(self.hello()[0]["reason"], "locked")

    def test_other_sites_are_turned_away(self):
        for headers in ({"Sec-Fetch-Site": "cross-site"},
                        {"Origin": "http://evil.example"}):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self.get("/hello?n=x&p=00", headers)
            self.assertEqual(cm.exception.code, 403)
        self.assertEqual(self.owner._bad_codes, 0)
        status, _, _ = self.get("/nonce", {"Sec-Fetch-Site": "same-origin",
                                            "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 200)

    def test_tickets_are_for_one_address_and_one_use(self):
        ticket = self.owner.new_ticket("10.0.0.5")
        self.assertFalse(self.owner.use_ticket(ticket, "ws", "10.0.0.6"))
        self.assertTrue(self.owner.use_ticket(ticket, "ws", "10.0.0.5"))
        self.assertFalse(self.owner.use_ticket(ticket, "ws", "10.0.0.5"))
        self.assertTrue(self.owner.use_ticket(ticket, "input", "10.0.0.5"))
        self.assertFalse(self.owner.use_ticket("made-up", "ws", "10.0.0.5"))

    def test_idle_connections_time_out(self):
        self.assertEqual(tablet._Handler.timeout, 15)
        self.assertEqual(self.server._slots._value, tablet.MAX_CONNECTIONS)

    def _ticket(self):
        return self.hello()[0]["ticket"]

    def _handshake(self, ticket, path="/ws", origin=None):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        extra = f"Origin: {origin}\r\n" if origin else ""
        sock.sendall((f"GET {path}?t={ticket} HTTP/1.1\r\nHost: x\r\n"
                      "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {key}\r\n{extra}"
                      "Sec-WebSocket-Protocol: binary\r\n"
                      "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += sock.recv(1)
        return sock, key, head.decode()

    def test_websocket_refuses_without_a_ticket(self):
        sock, _, head = self._handshake("wrong")
        sock.close()
        self.assertIn(" 403 ", head.splitlines()[0])

    def test_websocket_refuses_another_origin(self):
        sock, _, head = self._handshake(self._ticket(),
                                        origin="http://evil.example")
        sock.close()
        self.assertIn(" 403 ", head.splitlines()[0])

    def test_websocket_bridges_to_vnc(self):
        ticket = self._ticket()
        sock, key, head = self._handshake(ticket, origin="http://x")
        self.assertIn(" 101 ", head.splitlines()[0])
        self.assertIn(tablet._accept_key(key), head)
        self.assertIn("Sec-WebSocket-Protocol: binary", head)
        mask = b"\x11\x22\x33\x44"
        payload = b"hello vnc"
        sock.sendall(bytes([0x82, 0x80 | len(payload)]) + mask
                     + tablet._unmask(payload, mask))
        first, length = sock.recv(2)
        data = b""
        while len(data) < length:
            data += sock.recv(length - len(data))
        self.assertEqual((first, data), (0x82, b"HELLO VNC"))
        sock.sendall(bytes([0x88, 0x80]) + mask)      # close
        sock.close()
        self.assertEqual(self.owner.clients[0], "127.0.0.1")
        again, _, head = self._handshake(ticket)      # used up
        again.close()
        self.assertIn(" 403 ", head.splitlines()[0])

    def test_input_channel_delivers_messages(self):
        sock, _, head = self._handshake(self._ticket(), "/input")
        self.assertIn(" 101 ", head.splitlines()[0])
        mask = b"\x01\x02\x03\x04"
        for text in (b'["t","d",1,0.5,0.5]', b'["p","h",0.1,0.2,0,0,0,0,0]'):
            sock.sendall(bytes([0x81, 0x80 | len(text)]) + mask
                         + tablet._unmask(text, mask))
        sock.sendall(bytes([0x88, 0x80]) + mask)
        sock.recv(16)
        sock.close()
        for _ in range(50):
            if "closed" in self.owner.inputs:
                break
            threading.Event().wait(0.02)
        self.assertEqual(self.owner.messages,
                         [b'["t","d",1,0.5,0.5]', b'["p","h",0.1,0.2,0,0,0,0,0]'])
        self.assertEqual(self.owner.inputs, ["open", "closed"])

    def test_audio_channel_sends_the_sound(self):
        sock, _, head = self._handshake(self._ticket(), "/audio")
        self.assertIn(" 101 ", head.splitlines()[0])
        for _ in range(50):
            if self.owner._audio is not None:
                break
            threading.Event().wait(0.02)
        piece = bytes(range(256)) * 15                  # 3840 bytes
        self.owner._audio_out(piece)
        first, length = sock.recv(2)
        self.assertEqual((first, length), (0x82, 126))
        size = struct.unpack("!H", sock.recv(2))[0]
        data = b""
        while len(data) < size:
            data += sock.recv(size - len(data))
        self.assertEqual(data, piece)
        sock.sendall(bytes([0x88, 0x80]) + b"\0\0\0\0")
        sock.close()
        for _ in range(100):
            if self.owner._audio is None:
                break
            threading.Event().wait(0.02)
        self.assertIsNone(self.owner._audio)
        self.owner._audio_out(piece)                    # nobody listening

    def _frame(self, sock):
        first, length = sock.recv(2)
        if length == 126:
            length = struct.unpack("!H", sock.recv(2))[0]
        data = b""
        while len(data) < length:
            data += sock.recv(length - len(data))
        return first, data

    def test_video_sends_the_newest_frame(self):
        self.owner._video_out(b"old frame")
        sock, _, head = self._handshake(self._ticket(), "/video")
        self.assertIn(" 101 ", head.splitlines()[0])
        self.assertEqual(self._frame(sock), (0x82, b"old frame"))  # at once
        self.owner._video_out(b"new frame")
        self.assertEqual(self._frame(sock), (0x82, b"new frame"))
        self.assertEqual(self.owner.clients[0], "127.0.0.1")       # status
        sock.sendall(bytes([0x88, 0x80]) + b"\0\0\0\0")
        sock.close()

    def _say(self, sock, word):
        mask = b"\x01\x02\x03\x04"
        sock.sendall(bytes([0x81, 0x80 | len(word)]) + mask
                     + tablet._unmask(word, mask))

    def test_video_pauses_while_the_page_is_hidden(self):
        self.owner._video_out(b"first")
        sock, _, head = self._handshake(self._ticket(), "/video")
        self.assertIn(" 101 ", head.splitlines()[0])
        self.assertEqual(self._frame(sock), (0x82, b"first"))
        self._say(sock, b"pause")
        threading.Event().wait(0.3)
        self.owner._video_out(b"while hidden")
        sock.settimeout(1.0)
        with self.assertRaises(socket.timeout):
            sock.recv(1)
        sock.settimeout(5)
        self._say(sock, b"resume")            # the newest comes at once
        self.assertEqual(self._frame(sock), (0x82, b"while hidden"))
        sock.sendall(bytes([0x88, 0x80]) + b"\0\0\0\0")
        sock.close()

    def _until(self, true):
        limit = time.monotonic() + 5
        while not true():
            self.assertLess(time.monotonic(), limit, "it never happened")
            time.sleep(0.01)

    def test_video_as_h264(self):
        source = self.owner._capture = _Source()
        sock, _, head = self._handshake(self._ticket() + "&c=h264", "/video")
        self.assertIn(" 101 ", head.splitlines()[0])
        self._until(lambda: source.asked[-2:] == ["key", "more"])
        self.owner._unit_out(True, b"unit")
        self.assertEqual(self._frame(sock), (0x82, b"\2unit"))
        self._until(lambda: source.asked.count("more") == 2)    # the next
        self._say(sock, b"a")
        self.owner._unit_out(False, b"more")
        self.assertEqual(self._frame(sock), (0x82, b"\1more"))
        source.jpeg_wanted.emit.assert_not_called()
        self._say(sock, b"jpeg")                  # it cannot decode them
        self._until(lambda: source.jpeg_wanted.emit.called)
        self.owner._unit_out(True, b"on its way")               # left out
        self.owner._video_out(b"\xff\xd8")
        self.assertEqual(self._frame(sock), (0x82, b"\xff\xd8"))
        sock.close()

    def test_the_older_page_is_told_that_another_took_its_place(self):
        self.owner._video_out(b"\xff\xd8")
        first, _, _ = self._handshake(self._ticket(), "/video")
        self.assertEqual(self._frame(first)[0], 0x82)
        second, _, _ = self._handshake(self._ticket(), "/video")
        self.assertEqual(self._frame(first),
                         (0x88, struct.pack("!H", tablet.TAKEN)))
        self.assertEqual(self._frame(second)[0], 0x82)
        first.close()
        second.close()

    def test_a_page_without_h264_gets_jpegs(self):
        source = self.owner._capture = _Source()
        sock, _, _ = self._handshake(self._ticket(), "/video")
        self._until(lambda: source.jpeg_wanted.emit.called)
        self.assertNotIn("more", source.asked)
        sock.close()

    def test_the_line_is_remembered_for_the_next_page(self):
        source = self.owner._capture = _Source()
        self.owner._video_kbits = 7000
        sock, _, _ = self._handshake(self._ticket() + "&c=h264", "/video")
        self._until(lambda: "more" in source.asked)
        self.assertEqual(source.asked[0], 7000)
        sock.close()

    def test_mic_and_camera_are_told_when_to_record(self):
        for path, use in (("/mic", self.owner._mic_use),
                          ("/camera", self.owner._camera_use)):
            sock, _, head = self._handshake(self._ticket(), path)
            self.assertIn(" 101 ", head.splitlines()[0])
            self.assertEqual(self._frame(sock), (0x81, b"off"), path)
            use(True)
            self.assertEqual(self._frame(sock), (0x81, b"on"), path)
            use(False)
            self.assertEqual(self._frame(sock), (0x81, b"off"), path)
            use(True)                         # a reconnect learns it at once
            sock.sendall(bytes([0x88, 0x80]) + b"\0\0\0\0")
            sock.close()
            again, _, _ = self._handshake(self._ticket(), path)
            self.assertEqual(self._frame(again), (0x81, b"on"), path)
            again.close()

    def test_channels_from_before_new_code_are_turned_away(self):
        bridge = unittest.mock.Mock()
        self.assertIsNotNone(self.owner.video_opened(bridge, 1))
        self.assertIsNotNone(self.owner.audio_opened(bridge, 1))
        self.owner._epoch = 2                       # New Code or Stop
        self.assertIsNone(self.owner.video_opened(bridge, 1))
        self.assertIsNone(self.owner.audio_opened(bridge, 1))
        ticket = self.owner.new_ticket("10.0.0.5")
        self.assertEqual(self.owner.use_ticket(ticket, "video", "10.0.0.5"), 2)
        self.owner._video_ready = False             # picture stopped
        self.assertIsNone(self.owner.video_opened(bridge, 2))

    def test_video_needs_the_fast_picture(self):
        self.owner.has_video = False
        sock, _, head = self._handshake(self._ticket(), "/video")
        sock.close()
        self.assertIn(" 503 ", head.splitlines()[0])

    def test_audio_needs_a_ticket_and_sound(self):
        sock, _, head = self._handshake("wrong", "/audio")
        sock.close()
        self.assertIn(" 403 ", head.splitlines()[0])
        self.owner.has_audio = False
        sock, _, head = self._handshake(self._ticket(), "/audio")
        sock.close()
        self.assertIn(" 503 ", head.splitlines()[0])

    def test_mic_channel_takes_the_sound(self):
        sock, _, head = self._handshake(self._ticket(), "/mic")
        self.assertIn(" 101 ", head.splitlines()[0])
        mask = b"\x05\x06\x07\x08"
        piece = bytes(range(200)) * 4 + bytes(160)      # 960 bytes: 10 ms
        sock.sendall(bytes([0x82, 0xFE]) + struct.pack("!H", len(piece))
                     + mask + tablet._unmask(piece, mask))
        for _ in range(100):
            if self.owner.heard:
                break
            threading.Event().wait(0.02)
        self.assertEqual(self.owner.heard, [piece])
        sock.sendall(bytes([0x88, 0x80]) + mask)
        sock.recv(16)
        sock.close()
        for _ in range(100):
            if self.owner._mic_bridge is None:
                break
            threading.Event().wait(0.02)
        self.assertIsNone(self.owner._mic_bridge)

    def test_mic_needs_a_ticket_and_the_microphone(self):
        sock, _, head = self._handshake("wrong", "/mic")
        sock.close()
        self.assertIn(" 403 ", head.splitlines()[0])
        self.owner.has_mic = False
        sock, _, head = self._handshake(self._ticket(), "/mic")
        sock.close()
        self.assertIn(" 503 ", head.splitlines()[0])

    def test_camera_channel_takes_pictures(self):
        sock, _, head = self._handshake(self._ticket(), "/camera")
        self.assertIn(" 101 ", head.splitlines()[0])
        mask = b"\x0a\x0b\x0c\x0d"
        picture = b"\xff\xd8" + os.urandom(70_000) + b"\xff\xd9"
        sock.sendall(bytes([0x82, 0xFF]) + struct.pack("!Q", len(picture))
                     + mask + tablet._unmask(picture, mask))
        for _ in range(100):
            if self.owner.seen_pictures:
                break
            threading.Event().wait(0.02)
        self.assertEqual(self.owner.seen_pictures, [picture])
        sock.close()

    def test_camera_needs_a_ticket_and_the_camera(self):
        sock, _, head = self._handshake("wrong", "/camera")
        sock.close()
        self.assertIn(" 403 ", head.splitlines()[0])
        self.owner.camera_facing = ""
        sock, _, head = self._handshake(self._ticket(), "/camera")
        sock.close()
        self.assertIn(" 503 ", head.splitlines()[0])

    def test_hello_says_which_camera(self):
        answer = self.hello()[0]
        self.assertEqual((answer["mic"], answer["camera"]), (True, "user"))

    def test_only_the_newest_mic_is_heard(self):
        old, new = unittest.mock.Mock(), unittest.mock.Mock()
        self.assertTrue(self.owner.mic_opened(old, 1))
        self.assertTrue(self.owner.mic_opened(new, 1))
        old.close.assert_called_once()
        self.owner.mic_in(old, b"ab")
        self.owner.mic_in(new, b"cd")
        self.assertEqual(self.owner.heard, [b"cd"])
        self.owner._epoch = 2
        self.assertFalse(self.owner.mic_opened(old, 1))

    def test_input_channel_needs_a_ticket(self):
        sock, _, head = self._handshake("wrong", "/input")
        sock.close()
        self.assertIn(" 403 ", head.splitlines()[0])


class VideoTest(unittest.TestCase):
    def test_frames_are_split_however_they_arrive(self):
        from urdp import tabletvideo

        def part(data):
            return (b"--urdpframe\r\nContent-Type: image/jpeg\r\n"
                    b"Content-Length: %d\r\n\r\n" % len(data) + data + b"\r\n")

        stream = part(b"\xff\xd8one") + part(b"\xff\xd8two\r\n\r\nxx")
        for step in (1, 7, len(stream)):
            reader = tabletvideo.FrameReader()
            got = []
            for i in range(0, len(stream), step):
                got += reader.feed(stream[i:i + step])
            self.assertEqual(got, [b"\xff\xd8one", b"\xff\xd8two\r\n\r\nxx"])

    def test_a_bad_length_does_not_hang(self):
        from urdp import tabletvideo
        reader = tabletvideo.FrameReader()
        for length in (b"-24", b"0", b"999999999999"):
            self.assertEqual(reader.feed(
                b"--x\r\nContent-Length: " + length + b"\r\n\r\nabc"), [])
            self.assertEqual(reader.buffer, b"")

    def test_newest_frame_only(self):
        viewer = tablet._Viewer()
        viewer.start(b"a")
        viewer.put(b"b")
        viewer.put(b"c")
        self.assertEqual(viewer.take(0), b"c")
        self.assertEqual(viewer.take(0.01), b"")

    def test_gpu_pipeline_comes_first(self):
        from urdp import tabletvideo
        with unittest.mock.patch.object(tabletvideo, "_has_element",
                                        return_value=True):
            tries = tabletvideo.pipelines(7, 42)
        self.assertEqual(len(tries), 2)
        self.assertIn("vajpegenc", tries[0])
        self.assertIn("jpegenc", tries[1])
        for t in tries:
            self.assertEqual(t[:3], ["pipewiresrc", "fd=7", "path=42"])
            self.assertEqual(t[-3:], ["fdsink", "fd=1", "sync=false"])
        with unittest.mock.patch.object(tabletvideo, "_has_element",
                                        side_effect=lambda e: e != "vajpegenc"):
            self.assertEqual(len(tabletvideo.pipelines(7, 42)), 1)


class PaceTest(unittest.TestCase):
    """Pictures of *size* bytes over a line that carries *line* kbit/s."""

    def run_line(self, pace, line, seconds, fps=24, share=0.8, base=0.02):
        """Each picture fills *share* of what the bitrate allows; the page
        answers when it arrived.  Returns the longest any picture took."""
        free = self.now
        end, worst, answers = self.now + seconds, 0.0, []
        while self.now < end:
            size = int(pace.kbits * 1000 / 30 / 8 * share)
            self.count += 1
            if self.count % 4 == 0:             # they are never all alike
                size //= 3
            pace.sent(size)
            free = max(free, self.now) + size * 8 / (line * 1000)
            answers.append(free + base)
            worst = max(worst, free + base - self.now)
            step = self.now + 1 / fps
            # The next one waits while the oldest is late, like wait() does.
            while True:
                while answers and answers[0] <= max(self.now, step):
                    self.now = max(self.now, answers.pop(0))
                    pace.arrived()
                if (not answers or step - (answers[0] - base) < pace.SLACK):
                    break
                step = answers[0]
            self.now = max(self.now, step)
        for at in answers:
            self.now = max(self.now, at)
            pace.arrived()
        return worst

    def setUp(self):
        self.now, self.count = 100.0, 0
        self.pace = tablet.Pace(15000, clock=lambda: self.now)

    def test_a_fast_line_gets_better_pictures(self):
        self.run_line(self.pace, 300000, 40)
        self.assertEqual(self.pace.kbits, tablet.Pace.MOST)

    def test_a_slow_line_gets_smaller_ones_soon(self):
        self.run_line(self.pace, 5000, 6)
        self.assertLess(self.pace.kbits, 6500)
        self.assertLess(self.run_line(self.pace, 5000, 20), 0.25)
        self.assertGreaterEqual(self.pace.kbits, tablet.Pace.LEAST)

    def test_it_settles_below_what_the_line_carries(self):
        seen = set()
        for _ in range(30):
            self.run_line(self.pace, 20000, 2)
            seen.add(self.pace.kbits)
        self.assertLess(max(seen), 26000)
        self.assertLessEqual(len(seen), 3)

    def test_small_pictures_leave_the_bitrate_alone(self):
        self.run_line(self.pace, 300000, 30, share=0.1)
        self.assertEqual(self.pace.kbits, 15000)

    def test_an_answer_too_many_is_ignored(self):
        self.assertEqual(self.pace.arrived(), 0)

    def test_the_next_picture_waits_for_a_late_one_but_not_for_ever(self):
        pace = tablet.Pace()
        open_ = threading.Event()
        pace.wait(open_)                        # nothing sent yet
        pace.sent(1000)
        pace.arrived()
        pace.sent(1000)
        begun = time.monotonic()
        threading.Timer(0.4, pace.arrived).start()
        time.sleep(0.15)
        pace.wait(open_)
        self.assertLess(0.3, time.monotonic() - begun)
        pace.sent(1000)                         # never answered
        time.sleep(0.15)
        with unittest.mock.patch.object(tablet.Pace, "SLACK", 0.01):
            begun = time.monotonic()
            pace.wait(open_)
        self.assertLess(time.monotonic() - begun, 3)


class _Source:
    """Stands in for Capture while it makes H.264."""

    def __init__(self, codec="h264"):
        self.codec = codec
        self.asked = []
        self.jpeg_wanted = unittest.mock.Mock()

    def more(self):
        self.asked.append("more")

    def key(self):
        self.asked.append("key")

    def bitrate(self, kbits):
        self.asked.append(kbits)


class ViewerTest(unittest.TestCase):
    def test_h264_starts_with_a_key_picture_and_leaves_none_out(self):
        source = _Source()
        viewer = tablet._Viewer(source, True)
        viewer.start()
        self.assertEqual(source.asked, ["key", "more"])
        viewer.put_unit(False, b"for the page before")
        self.assertEqual(viewer.take(0), b"")
        self.assertEqual(source.asked, ["key", "more"] * 2)     # asks again
        viewer.put_unit(True, b"K")
        viewer.put_unit(False, b"a")
        viewer.put_unit(False, b"b")
        self.assertEqual([viewer.take(0) for _ in range(4)],
                         [b"\2K", b"\1a", b"\1b", b""])

    def test_pause_and_start_again(self):
        source = _Source()
        viewer = tablet._Viewer(source, True)
        viewer.put_unit(True, b"K")
        viewer.pause()
        self.assertEqual(viewer.take(0), b"")
        viewer.put_unit(True, b"while hidden")
        self.assertEqual(viewer.take(0), b"")
        self.assertEqual(source.asked, [])
        viewer.start()
        self.assertEqual(source.asked, ["key", "more"])
        viewer.put_unit(True, b"new")
        self.assertEqual(viewer.take(0), b"\2new")

    def test_jpegs_take_over_and_only_the_newest_waits(self):
        viewer = tablet._Viewer(_Source(), True)
        viewer.put_unit(True, b"K")
        viewer.put(b"\xff\xd8old")
        viewer.put(b"\xff\xd8new")
        self.assertEqual(viewer.take(0), b"\xff\xd8new")
        self.assertEqual(viewer.take(0), b"")

    def test_the_next_h264_picture_is_asked_for_when_one_is_sent(self):
        source = _Source()
        viewer = tablet._Viewer(source, True)
        viewer.sent(b"\2K", threading.Event())
        viewer.sent(b"\xff\xd8jpeg", threading.Event())
        self.assertEqual(source.asked, ["more"])


class H264Test(unittest.TestCase):
    def test_units_are_split_across_reads(self):
        reader = tabletvideo.UnitReader()
        data = (struct.pack(">IB", 3, 1) + b"abc"
                + struct.pack(">IB", 2, 0) + b"de")
        units = []
        for at in range(len(data)):
            units += reader.feed(data[at:at + 1])
        self.assertEqual(units, [(True, b"abc"), (False, b"de")])
        with self.assertRaises(ValueError):
            reader.feed(b"\0\0\0\0\0")

    def test_h264_is_tried_first_and_given_up_when_it_fails(self):
        with unittest.mock.patch.object(tabletvideo, "_has_element",
                                        return_value=True):
            capture = tabletvideo.Capture(print, None, print)
            self.assertEqual([w[0] for w in capture._ways(3)],
                             ["h264", "jpeg0", "jpeg1"])
            capture._failed.add("h264")
            self.assertEqual([w[0] for w in capture._ways(3)],
                             ["jpeg0", "jpeg1"])
            only_jpeg = tabletvideo.Capture(print)
            self.assertEqual(only_jpeg._ways(3)[0][0], "jpeg0")

    def test_helper_makes_pictures_on_request(self):
        """The real encoder, where this computer has one."""
        if not tabletvideo.can_h264():
            self.skipTest("no VA-API H.264 encoder")
        source = ("videotestsrc is-live=true pattern=ball ! video/x-raw,"
                  "width=640,height=480,framerate=30/1")
        process = subprocess.Popen(
            [sys.executable, "-I", str(tabletvideo.HELPER), source, "4000"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        reader, units = tabletvideo.UnitReader(), []

        def ask(letter, number=0):
            process.stdin.write(struct.pack(">cI", letter, number))
            process.stdin.flush()

        def wait_for(count):
            while len(units) < count:
                data = os.read(process.stdout.fileno(), 65536)
                if not data:
                    status = process.wait(5)
                    if status == 3:
                        self.skipTest("the encoder does not work here")
                    self.fail(f"the helper ended with {status}")
                units.extend(reader.feed(data))

        try:
            wait_for(1)                         # the first comes unasked
            self.assertTrue(units[0][0])
            ask(b"n")
            wait_for(2)
            self.assertFalse(units[1][0])
            ask(b"k")
            ask(b"n")
            wait_for(3)
            self.assertTrue(units[2][0])
            ask(b"b", 2000)
            ask(b"n")
            wait_for(4)
            self.assertTrue(units[3][1].startswith(b"\0\0"))
        finally:
            process.stdin.close()               # which also ends it
            self.assertEqual(process.wait(5), 0)

    def test_quantizer_and_key_pictures(self):
        from urdp import h264helper
        self.assertEqual(h264helper.quantizer(30000), 20)
        self.assertEqual(h264helper.quantizer(12000), 25)
        self.assertLessEqual(h264helper.quantizer(300), 40)
        self.assertTrue(h264helper.is_key(b"\0\0\0\1\x67x\0\0\1\x65yy"))
        self.assertFalse(h264helper.is_key(b"\0\0\0\1\x41yyyy"))


#: Stands in for adb: answers from files next to it and notes what it is
#: asked, with what came on stdin.
_FAKE_ADB = """#!/bin/sh
here=$(dirname "$0")
echo "$*" >> "$here/asked"
case "$*" in
*devices*) cat "$here/devices" ;;
*characteristics*) case "$*" in *PHONE*) echo phone ;; *) echo tablet,nosdcard ;; esac ;;
*device_name*) printf 'My <b>Tab</b>\\033[1m\\n' ;;
*"reverse tcp"*) if [ -e "$here/taken" ]; then
    echo "adb: error: cannot bind listener: Address already in use" >&2; exit 1; fi ;;
*shell) cat >> "$here/script" ;;
esac
"""


class CableTest(unittest.TestCase):
    PAGE = "https://localhost:1701/#k=goodcode22"

    def setUp(self):
        from PyQt6.QtCore import QCoreApplication
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.here = Path(self.tmp.name)
        (self.here / "adb").write_text(_FAKE_ADB)
        (self.here / "adb").chmod(0o755)
        self.devices("TAB1 device usb:2-1 product:x model:Some_Tab device:x")
        env = unittest.mock.patch.dict(os.environ, {
            "PATH": f"{self.here}:{os.environ['PATH']}"})
        env.start()
        self.addCleanup(env.stop)
        self.usb = {"2-1:5"}
        plugged = unittest.mock.patch.object(
            tabletcable, "plugged", lambda: frozenset(self.usb))
        plugged.start()
        self.addCleanup(plugged.stop)
        self.cable = tabletcable.Cable()
        self.addCleanup(self.cable.stop)
        self.states = []
        self.cable.changed.connect(lambda *a: self.states.append(a))

    def devices(self, *lines):
        (self.here / "devices").write_text(
            "List of devices attached\n" + "\n".join(lines) + "\n\n")

    def text(self, name):
        path = self.here / name
        return path.read_text() if path.exists() else ""

    def until(self, true, seconds=5):
        limit = time.monotonic() + seconds
        while not true():
            self.app.processEvents()
            self.assertLess(time.monotonic(), limit, self.states)
            time.sleep(0.01)

    def state(self):
        return self.states[-1][0] if self.states else None

    def test_only_devices_on_usb_count(self):
        found = tabletcable.parse_devices(
            "* daemon started successfully\n"
            "List of devices attached\n"
            "TAB1      device usb:2-1 product:p model:Some_Tab device:d\n"
            "192.0.2.7:5555 device product:tv model:TV device:tv\n"
            "emulator-5554 device product:e model:E device:e\n"
            "ZY22 unauthorized usb:1-2 transport_id:4\n"
            "NOPE no permissions (missing udev rules?); see [http://x/] usb:1-3\n"
            "bad;serial device usb:1-4 model:x\n")
        self.assertEqual([(d.serial, d.state, d.model) for d in found], [
            ("TAB1", "device", "Some Tab"), ("ZY22", "unauthorized", ""),
            ("NOPE", "no permissions (missing udev rules?); see [http://x/]",
             "")])

    def test_it_opens_the_way_and_the_page(self):
        self.cable.open(1701, self.PAGE)
        self.until(lambda: self.state() == "ready")
        self.assertEqual(self.states[0], ("looking", ""))
        self.assertEqual(self.states[-1][1], "My <b>Tab</b>[1m")
        self.assertIn("-s TAB1 reverse tcp:1701 tcp:1701\n", self.text("asked"))
        self.assertIn(f"-d '{self.PAGE}'", self.text("script"))
        # Everyone here can read arguments.
        self.assertNotIn("goodcode22", self.text("asked"))
        self.cable.stop()
        self.until(lambda: "reverse --remove tcp:1701" in self.text("asked"))
        self.assertEqual(self.states[-1], ("", ""))

    def test_only_the_page_reaches_the_tablets_shell(self):
        self.cable.open(1701, "https://localhost:1701/#k=a'; reboot; '")
        self.until(lambda: self.state() == "ready")
        self.assertEqual(self.text("script"), "")

    def test_a_tablet_before_a_phone(self):
        self.devices("PHONE device usb:1-1 model:P", "TAB2 device usb:2-1 model:T")
        self.cable.open(1701, self.PAGE)
        self.until(lambda: self.state() == "ready")
        self.assertIn("-s TAB2 reverse tcp", self.text("asked"))
        self.assertNotIn("-s PHONE reverse", self.text("asked"))

    def test_it_waits_until_the_tablet_allows_it(self):
        self.devices("TAB1 unauthorized usb:2-1 transport_id:1")
        self.cable.open(1701, self.PAGE)
        self.until(lambda: self.state() == "ask")
        self.assertNotIn("reverse", self.text("asked"))
        self.devices("TAB1 device usb:2-1 model:Some_Tab")
        self.until(lambda: self.state() == "ready")

    def test_a_device_that_never_stops_talking(self):
        (self.here / "adb").write_text("#!/bin/sh\nexec yes\n")
        begun = time.monotonic()
        ok, said = tabletcable._adb("devices")
        self.assertFalse(ok)
        self.assertEqual(len(said), tabletcable.LIMIT)
        (self.here / "adb").write_text("#!/bin/sh\nexec sleep 30\n")
        with unittest.mock.patch.object(tabletcable, "TIMEOUT", 0.2):
            self.assertFalse(tabletcable._adb("devices")[0])
        self.assertLess(time.monotonic() - begun, 5)

    def test_why_it_did_not_work(self):
        self.devices()
        self.cable.open(1701, self.PAGE)
        self.until(lambda: self.state() == "none")
        self.devices("TAB1 device usb:2-1 model:Some_Tab")
        (self.here / "taken").touch()
        self.cable.open(1701, self.PAGE)
        self.until(lambda: self.state() == "failed")
        self.assertIn("Address already in use", self.states[-1][1])
        with unittest.mock.patch.object(tabletcable, "available",
                                        return_value=False):
            self.cable.open(1701, self.PAGE)
        self.assertEqual(self.state(), "missing")

    def test_kept_open_when_plugged_in_again(self):
        self.usb = set()
        self.cable._timer.setInterval(20)
        self.cable.keep(1701)
        self.app.processEvents()
        self.assertEqual(self.text("asked"), "")    # adb is not run for nothing
        self.usb = {"2-1:5"}
        self.until(lambda: self.state() == "ready")
        self.assertEqual(self.text("script"), "")   # the page is open already
        self.usb = set()
        self.until(lambda: self.state() == "")
        self.usb = {"2-1:6"}
        self.until(lambda: self.state() == "ready")
        self.assertEqual(self.text("asked").count("reverse tcp:"), 2)

    def test_the_page_opens_once_the_tablet_can(self):
        """Pressed first, then debugging turned on and the cable plugged in."""
        self.usb, self.cable._again = set(), False
        self.devices()
        self.cable._timer.setInterval(20)
        self.cable.open(1701, self.PAGE)
        self.until(lambda: self.state() == "none")
        self.devices("TAB1 unauthorized usb:2-1 transport_id:1")
        self.usb = {"2-1:7"}
        self.until(lambda: self.state() == "ask")
        self.devices("TAB1 device usb:2-1 model:Some_Tab")
        self.until(lambda: self.state() == "ready")
        self.assertEqual(self.text("script").count(self.PAGE), 1)
        self.usb = {"2-1:8"}                        # plugged in again
        self.until(lambda: self.text("asked").count("reverse tcp:") == 2)
        self.assertEqual(self.text("script").count(self.PAGE), 1)

    def test_pressed_while_it_is_busy(self):
        self.cable._timer.setInterval(20)
        self.cable._busy.acquire()
        self.cable.open(1701, self.PAGE)
        self.app.processEvents()
        self.assertEqual(self.text("asked"), "")
        self.cable._busy.release()
        self.until(lambda: self.state() == "ready")
        self.assertIn(self.PAGE, self.text("script"))

    def test_quiet_until_the_tablet_allows_it_when_kept(self):
        self.devices("TAB1 unauthorized usb:2-1 transport_id:1")
        self.cable._timer.setInterval(20)
        self.cable.keep(1701)
        self.until(lambda: self.text("asked").count("devices") >= 2)
        self.assertEqual(self.states, [])
        self.devices("TAB1 device usb:2-1 model:Some_Tab")
        self.until(lambda: self.state() == "ready")

    def test_plugged_reads_sysfs(self):
        root = self.here / "usb"
        for name, kind in (("2-1:1.0", "06"), ("2-1:1.3", "ff"), ("1-4:1.0", "ff")):
            folder = root / name
            folder.mkdir(parents=True)
            (folder / "bInterfaceClass").write_text(kind + "\n")
            (folder / "bInterfaceSubClass").write_text(
                "42\n" if name == "2-1:1.3" else "00\n")
            (folder / "bInterfaceProtocol").write_text("01\n")
        (root / "2-1").mkdir()
        (root / "2-1" / "devnum").write_text("5\n")
        self.assertEqual(_PLUGGED(root), {"2-1:5"})
        self.assertEqual(_PLUGGED(root / "nothing"), frozenset())

    def test_the_first_success_is_remembered(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            screen = tablet.TabletScreen()
            screen.connect_cable()                      # not sharing: nothing
            self.assertEqual(screen.cable.state, "")
            screen._cable_changed("failed", "")
            self.assertFalse(tablet.load_settings().cable)
            screen._cable_changed("ready", "x")
            self.assertTrue(tablet.load_settings().cable)


#: The real one; the tests above replace it.
_PLUGGED = tabletcable.plugged


class LeftBehindTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("setpriv"), "needs util-linux")
    def test_the_screen_goes_when_urdp_is_killed(self):
        code = ("import subprocess, sys, time\n"
                "from urdp.tablet import ends_with_us\n"
                "program, arguments = ends_with_us('sleep', ['60'])\n"
                "child = subprocess.Popen([program, *arguments])\n"
                "print(child.pid, flush=True)\n"
                "time.sleep(60)\n")
        with subprocess.Popen([sys.executable, "-c", code], text=True,
                              stdout=subprocess.PIPE,
                              cwd=Path(__file__).parent.parent) as urdp:
            child = Path("/proc", urdp.stdout.readline().strip())
            self.addCleanup(lambda: child.exists()
                            and os.kill(int(child.name), 15))
            limit = time.monotonic() + 5
            while (child / "comm").read_text().strip() != "sleep":
                self.assertLess(time.monotonic(), limit)
                time.sleep(0.02)
            urdp.kill()
        while child.exists():
            self.assertLess(time.monotonic(), limit, "it was left behind")
            time.sleep(0.02)

    def test_without_the_tool_the_command_is_left_as_it_is(self):
        with unittest.mock.patch.object(shutil, "which", return_value=None):
            self.assertEqual(tablet.ends_with_us("a", ["b"]), ("a", ["b"]))


class VideoStateTest(unittest.TestCase):
    def _screen(self, tmp):
        from PyQt6.QtCore import QCoreApplication
        # Kept: once the application goes, so do the objects made in it.
        self.app = QCoreApplication.instance() or QCoreApplication([])
        return tablet.TabletScreen()

    def test_wrong_screen_forgets_the_choice(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            screen = self._screen(tmp)
            screen.settings.video_token = "tok"
            notices = []
            screen.notice.connect(notices.append)
            screen._server = object()
            screen._video_failed("wrong screen")
            self.assertEqual(tablet.load_settings().video_token, "")
            self.assertIn("URDP-Tablet", notices[-1])
            screen._server = None

    def test_new_code_closes_every_channel(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            screen = self._screen(tmp)
            channels = [unittest.mock.Mock() for _ in range(6)]
            screen._bridges = [channels[0]]
            screen._input_bridge = channels[1]
            screen._audio = (channels[2], None)
            screen._video = (channels[3], None)
            screen._mic_bridge = channels[4]
            screen._camera_bridge = channels[5]
            epoch = screen._epoch
            screen.new_code()
            for channel in channels:
                channel.close.assert_called()
            self.assertEqual((screen._audio, screen._video, screen._mic_bridge,
                              screen._camera_bridge), (None,) * 4)
            self.assertEqual(screen._epoch, epoch + 1)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class TlsTest(unittest.TestCase):
    """The page over HTTPS: the same server, behind tablettls."""

    def setUp(self):
        from urdp import tablettls
        self.tmp = tempfile.TemporaryDirectory()
        self.env = unittest.mock.patch.dict(os.environ,
                                            {"XDG_CONFIG_HOME": self.tmp.name})
        self.env.start()
        self.made = tablettls.context()
        self.assertIsNotNone(self.made)
        self.owner = _Owner(0)
        self.server = tablet._WebServer(0, self.owner, self.made)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = ssl.create_default_context()
        self.client.check_hostname = False
        self.client.verify_mode = ssl.CERT_NONE

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()
        self.tmp.cleanup()

    def test_certificate_is_kept_and_its_key_private(self):
        from urdp import tablettls
        folder = Path(self.tmp.name) / "urdp" / "tablet-tls"
        self.assertEqual((folder / "key.pem").stat().st_mode & 0o777, 0o600)
        first = tablettls.fingerprint()
        self.assertEqual(len(first.split(":")), 32)
        self.assertIsNotNone(tablettls.context())
        self.assertEqual(tablettls.fingerprint(), first)    # not made again

    def test_screen_shows_the_certificate_it_serves(self):
        # What the window shows must be what a browser gets.
        import hashlib
        from urdp import tablettls
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        with self.client.wrap_socket(raw) as sock:
            der = sock.getpeercert(binary_form=True)
        served = ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())
        self.assertEqual(tablet.TabletScreen().tls_fingerprint(), served)
        with unittest.mock.patch.object(tablettls, "context",
                                        return_value=None):
            self.assertEqual(tablet.TabletScreen().tls_fingerprint(), "")

    def test_a_chain_still_shows_the_certificate_served(self):
        # A leaf signed by an authority, both in cert.pem: the leaf counts.
        import hashlib
        from urdp import tablettls
        folder = Path(self.tmp.name) / "urdp" / "tablet-tls"
        work = Path(self.tmp.name)

        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=work, check=True,
                           capture_output=True, timeout=30)
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt",
                "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
                "-subj", "/CN=Test Authority", "-keyout", "ca.key",
                "-out", "ca.pem")
        openssl("req", "-new", "-key", str(folder / "key.pem"),
                "-subj", "/CN=Test Leaf", "-out", "leaf.csr")
        openssl("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem",
                "-CAkey", "ca.key", "-set_serial", "2", "-days", "1",
                "-out", "leaf.pem")
        leaf, ca = ((work / name).read_text("ascii")
                    for name in ("leaf.pem", "ca.pem"))
        (folder / "cert.pem").write_text(leaf + ca, "ascii")

        def sha(pem):
            der = ssl.PEM_cert_to_DER_cert(pem)
            return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())
        served = tablettls.served_fingerprint(tablettls.context())
        self.assertEqual(served, sha(leaf))
        self.assertNotEqual(served, sha(ca))

    def test_page_comes_over_https(self):
        request = urllib.request.Request(f"https://127.0.0.1:{self.port}/")
        with urllib.request.urlopen(request, context=self.client) as r:
            self.assertEqual(r.status, 200)
            self.assertIn(b"tablet.js", r.read())

    def test_plain_http_is_sent_on(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall(b"GET /?x=1 HTTP/1.1\r\nHost: 10.0.0.9:1701\r\n\r\n")
        head = b""
        while b"\r\n\r\n" not in head:
            head += sock.recv(1)
        sock.close()
        self.assertIn(b" 301 ", head)
        self.assertIn(b"Location: https://10.0.0.9:1701/?x=1\r\n", head)
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall(b"GET / HTTP/1.1\r\nHost: a\"b\r\n\r\n")
        self.assertIn(b" 400 ", sock.recv(100))
        sock.close()

    def test_a_tablet_that_stops_reading_gives_its_slot_back(self):
        """It cannot hold a thread for ever: the pump gives up after STALL
        seconds without progress, and the slot comes back with it."""
        from urdp import tablettls
        pumps = lambda: sum(t._target is tablettls._pump              # noqa: E731
                            for t in threading.enumerate()
                            if hasattr(t, "_target"))
        raw = socket.socket()
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        raw.connect(("127.0.0.1", self.port))
        sock = self.client.wrap_socket(raw)
        # Many requests for a big file, never read: replies pile up.
        sock.sendall(b"GET /novnc/core/rfb.js HTTP/1.1\r\nHost: x\r\n\r\n" * 40)
        busy = tablet.MAX_CONNECTIONS - 1
        with unittest.mock.patch.object(tablettls, "STALL", 1), \
                unittest.mock.patch.object(tablettls, "LINGER", 1):
            for _ in range(100):
                if self.server._slots._value == busy:
                    break
                threading.Event().wait(0.05)
            self.assertEqual(self.server._slots._value, busy)   # still held
            for _ in range(200):
                if self.server._slots._value == tablet.MAX_CONNECTIONS:
                    break
                threading.Event().wait(0.05)
        self.assertEqual(self.server._slots._value, tablet.MAX_CONNECTIONS)
        self.assertEqual(pumps(), 0)            # the pump itself is gone
        sock.close()

    def test_a_request_head_must_come_in_time(self):
        with unittest.mock.patch.object(tablet, "HEAD_DEADLINE", 0.5):
            raw = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            sock = self.client.wrap_socket(raw)
            sock.sendall(b"GET / HTTP/1.1\r\n")       # and then a trickle
            started = threading.Event()
            started.wait(1.5)
            try:
                sock.sendall(b"X-Slow: 1\r\n")
                data = sock.recv(100)
            except OSError:
                data = b""
            self.assertEqual(data, b"")                  # dropped
            sock.close()

    def test_little_waits_unsent_on_a_slow_line(self):
        """Else a slow Wi-Fi shows the screen as it was a second ago."""
        from urdp import tablettls
        option = getattr(socket, "TCP_NOTSENT_LOWAT", 25)
        with socket.create_server(("127.0.0.1", 0)) as server, \
                socket.create_connection(server.getsockname()) as sock:
            tablettls.keep_short(sock)
            self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, option),
                             tablettls.WAITING)
            self.assertTrue(sock.getsockopt(socket.IPPROTO_TCP,
                                            socket.TCP_NODELAY))
        with unittest.mock.patch.object(tablettls, "keep_short",
                                        wraps=tablettls.keep_short) as short:
            with urllib.request.urlopen(f"https://127.0.0.1:{self.port}/",
                                        context=self.client) as answer:
                self.assertEqual(answer.status, 200)
            short.assert_called()

    def test_websocket_through_tls_both_ways(self):
        """Large frames out while the page talks: the pump must not stall
        or mix them up."""
        with urllib.request.urlopen(
                f"https://127.0.0.1:{self.port}/nonce",
                context=self.client) as r:
            challenge = json.loads(r.read())
        key = tablet.derive_key("goodcode00", challenge["salt"])
        proof = tablet.proof(key, "hello", challenge["nonce"]).hex()
        with urllib.request.urlopen(
                f"https://127.0.0.1:{self.port}/hello?n={challenge['nonce']}"
                f"&p={proof}", context=self.client) as r:
            ticket = json.loads(r.read())["ticket"]
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        sock = self.client.wrap_socket(raw)
        sock.sendall((f"GET /video?t={ticket} HTTP/1.1\r\nHost: x\r\n"
                      "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                      "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += sock.recv(1)
        self.assertIn(b" 101 ", head)
        frames = [os.urandom(700_000) for _ in range(3)]
        got = []

        def read_exact(n):
            data = b""
            while len(data) < n:
                data += sock.recv(n - len(data))
            return data

        for frame in frames:
            self.owner._video_out(frame)
            mask = b"\x09\x08\x07\x06"
            sock.sendall(bytes([0x89, 0x84]) + mask                  # ping
                         + tablet._unmask(b"ping", mask))
            while True:
                first, length = read_exact(2)
                if length == 127:
                    length = struct.unpack("!Q", read_exact(8))[0]
                elif length == 126:
                    length = struct.unpack("!H", read_exact(2))[0]
                data = read_exact(length)
                if first == 0x82:
                    got.append(data)
                    break
                self.assertEqual((first, data), (0x8A, b"ping"))    # pong
        self.assertEqual(got, frames)
        sock.close()


# Runs in a child process: a window needs a QApplication, and the tests
# here share a QCoreApplication.
_DIALOG_PROBE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from PyQt6.QtWidgets import QApplication
app = QApplication([])
from urdp import tabletcamera, tablettls, tabletdialog, tabletvideo
# Not wanted here, and asking GStreamer can take seconds.
tabletvideo.available = tabletcamera.available = lambda: False
dialog = tabletdialog.TabletDialog()
screen = dialog.screen_
def seen():
    return [not w.isHidden() for w in (
        dialog.tls_print_note, dialog.tls_print, dialog.tls_print_differs)]
out = {"before": seen()}
screen._server = object()                 # as if sharing had started
dialog._show_state("waiting", "")
out["running"] = seen()
out["text"] = dialog.tls_print.text()
out["fingerprint"] = tablettls.fingerprint()
screen._server = None
dialog._show_state("stopped", "")
out["after"] = seen()
print(json.dumps(out))
"""


class FingerprintTest(unittest.TestCase):
    """The window shows the certificate's fingerprint, to be compared with
    the one in the tablet's browser."""

    def test_lines(self):
        from urdp.tabletdialog import fingerprint_lines
        whole = ":".join(f"{b:02X}" for b in range(32))
        lines = fingerprint_lines(whole).split("\n")
        self.assertEqual(len(lines), 2)
        self.assertEqual(" ".join(lines).split(), whole.split(":"))
        self.assertNotIn(":", fingerprint_lines(whole))  # as Chrome shows it
        self.assertEqual(fingerprint_lines(""), "")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_window_shows_it_while_sharing_over_https(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
                   "XDG_CONFIG_HOME": tmp,
                   "XDG_CACHE_HOME": str(Path(tmp) / "cache")}
            done = subprocess.run(
                [sys.executable, "-c", _DIALOG_PROBE, str(root)], cwd=tmp,
                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        out = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(out["before"], [False] * 3)
        self.assertEqual(out["running"], [True] * 3)
        self.assertEqual(out["after"], [False] * 3)
        self.assertEqual(len(out["fingerprint"].split(":")), 32)
        self.assertEqual(out["text"].split(), out["fingerprint"].split(":"))


class RecoveryTest(unittest.TestCase):
    """A URDP that crashed left its speaker or microphone as the default."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = unittest.mock.patch.dict(os.environ,
                                            {"XDG_CONFIG_HOME": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _undo(self, pid, default="urdp_tablet_mic"):
        from urdp import tabletaudio
        tabletaudio.remember("source", "built-in")
        note = tabletaudio._note("source")
        note.write_text(f"built-in\n{pid}\n")
        calls = []

        def pactl(*args):
            calls.append(args)
            return default if args[0] == "get-default-source" else ""

        with unittest.mock.patch.object(tabletaudio, "_pactl", pactl):
            tabletaudio.undo("source", "urdp_tablet_mic", ["8", "7"])
        return calls, note.exists()

    def test_the_default_comes_back_after_a_crash(self):
        dead = subprocess.Popen(["true"])
        dead.wait()
        calls, kept = self._undo(dead.pid)
        self.assertEqual(calls, [("get-default-source",),
                                 ("set-default-source", "built-in"),
                                 ("unload-module", "8"),
                                 ("unload-module", "7")])
        self.assertFalse(kept)

    def test_a_running_urdp_is_left_alone(self):
        alive = subprocess.Popen(["sleep", "30"])
        try:
            calls, kept = self._undo(alive.pid)
        finally:
            alive.kill()
            alive.wait()
        self.assertEqual(calls, [])
        self.assertTrue(kept)

    def test_a_default_the_user_changed_is_kept(self):
        dead = subprocess.Popen(["true"])
        dead.wait()
        calls, _kept = self._undo(dead.pid, default="headset")
        self.assertNotIn(("set-default-source", "built-in"), calls)


class MicrophoneTest(unittest.TestCase):
    def test_finds_its_own_modules_source_first(self):
        from urdp import tabletmic
        listing = ("7\tmodule-null-sink\tsink_name=urdp_tablet_mic_in rate=48000\t\n"
                   "8\tmodule-remap-source\tsource_name=urdp_tablet_mic master=x\t\n"
                   "9\tmodule-null-sink\tsink_name=urdp_tablet\t\n"
                   "10\tmodule-remap-source\tsource_name=other\t\n")
        with unittest.mock.patch.object(tabletmic, "_pactl",
                                        return_value=listing):
            self.assertEqual(tabletmic._our_modules(), ["8", "7"])

    def test_gives_the_default_input_back(self):
        from urdp import tabletmic
        calls = []

        def pactl(*args):
            calls.append(args)
            return {"get-default-source": "urdp_tablet_mic"}.get(args[0], "")

        mic = tabletmic.Microphone()
        mic._modules, mic._previous = ["8", "7"], "built-in"
        with unittest.mock.patch.object(tabletmic, "_pactl", pactl):
            mic.stop()
        self.assertEqual(calls, [("get-default-source",),
                                 ("set-default-source", "built-in"),
                                 ("unload-module", "8"),
                                 ("unload-module", "7")])

    def test_a_stuck_player_never_blocks_the_tablet(self):
        from urdp import tabletmic
        mic = tabletmic.Microphone()
        # A pacat that never reads: the pipe fills, then pieces are dropped.
        process = subprocess.Popen(["sleep", "30"], stdin=subprocess.PIPE)
        os.set_blocking(process.stdin.fileno(), False)
        mic._process = process
        try:
            piece = b"\1\2" * 480
            done = threading.Event()

            def flood():
                for _ in range(2000):                   # 20 s of sound
                    mic.write(piece)
                done.set()

            threading.Thread(target=flood, daemon=True).start()
            self.assertTrue(done.wait(5))
            mic.write(b"\1")                             # odd: ignored
            mic.write(bytes(tabletmic.MAX_PIECE + 2))      # too big: ignored
        finally:
            process.kill()
            process.wait()
            mic._process = None


def _jpeg(width, height, padding):
    """Enough of a JPEG for the checks: SOI, an APP0, a SOF0, EOI."""
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = (b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big")
           + width.to_bytes(2, "big") + b"\x03" + bytes(9))
    return b"\xff\xd8" + app0 + sof + bytes(padding) + b"\xff\xd9"


class CameraTest(unittest.TestCase):
    def test_picture_size_is_read_from_the_frame_header(self):
        from urdp import tabletcamera
        self.assertEqual(tabletcamera.picture_size(_jpeg(960, 1280, 5)),
                         (960, 1280))
        self.assertEqual(tabletcamera.picture_size(b"\xff\xd8\xff\xda\x00\x02"),
                         (0, 0))
        self.assertEqual(tabletcamera.picture_size(b"\xff\xd8\x00\x00"), (0, 0))
        self.assertEqual(tabletcamera.picture_size(b"\xff\xd8\xff\xe0\x00\x00"),
                         (0, 0))

    def test_pipewire_without_a_loopback_device(self):
        from urdp import tabletcamera
        args = tabletcamera.pipeline("")
        self.assertIn("pipewiresink", args)
        # One argument, quoted for gst-launch, keeps the name with spaces.
        self.assertTrue(args[-1].startswith('stream-properties="'))
        self.assertIn('node.description=\\"URDP Tablet Camera\\"', args[-1])
        args = tabletcamera.pipeline("/dev/video7")
        self.assertEqual(args[-3:], ["v4l2sink", "device=/dev/video7",
                                     "sync=false"])

    def test_only_loopback_devices_are_used(self):
        from urdp import tabletcamera
        with tempfile.TemporaryDirectory() as tmp:
            for name, where, label in (
                    ("video0", "pci0000:00/usb3/video4linux", "URDP Tablet Camera"),
                    ("video8", "virtual/video4linux", "OBS Virtual Camera"),
                    ("video9", "virtual/video4linux", "URDP Tablet Camera")):
                target = Path(tmp, "devices", where, name)
                target.mkdir(parents=True)
                (target / "name").write_text(label + "\n")
                os.symlink(target, Path(tmp, name))
            with unittest.mock.patch.object(
                    tabletcamera.glob, "glob",
                    return_value=[str(Path(tmp, n))
                                  for n in ("video0", "video8", "video9")]), \
                    unittest.mock.patch.object(tabletcamera.os, "access",
                                               return_value=True) as access:
                self.assertEqual(tabletcamera.loopback(), "/dev/video9")
                access.assert_called_once_with("/dev/video9", os.W_OK)

    def test_pictures_go_whole_or_not_at_all(self):
        from urdp import tabletcamera
        camera = tabletcamera.Camera()
        process = subprocess.Popen(["sleep", "30"], stdin=subprocess.PIPE)
        fd = process.stdin.fileno()
        os.set_blocking(fd, False)
        camera._process = process
        try:
            picture = _jpeg(1280, 720, 100_000)
            for bad in (b"not a jpeg", b"\xff\xd8" + bytes(10),
                        b"\xff\xd8" + bytes(100) + b"\xff\xd9",       # no size
                        _jpeg(65000, 65000, 10),                       # bomb
                        _jpeg(1280, 720, tabletcamera.MAX_PICTURE)):
                camera.write(bad)
            self.assertEqual(self._waiting(fd), 0)
            done = threading.Event()

            def flood():
                for _ in range(50):                  # nobody reads: no block
                    camera.write(picture)
                done.set()

            threading.Thread(target=flood, daemon=True).start()
            self.assertTrue(done.wait(5))
            waiting = self._waiting(fd)
            self.assertEqual(waiting % len(picture), 0)           # whole ones
            self.assertLessEqual(waiting, tabletcamera.BACKLOG * len(picture))
        finally:
            process.kill()
            process.wait()
            camera._process = None

    @staticmethod
    def _waiting(fd):
        import fcntl
        import termios
        return int.from_bytes(fcntl.ioctl(fd, termios.FIONREAD, b"\0" * 4),
                              "little")

    def test_camera_follows_the_setting(self):
        from PyQt6.QtCore import QCoreApplication
        from urdp import tabletcamera
        self.app = QCoreApplication.instance() or QCoreApplication([])

        class FakeCamera:
            kind = "pipewire"

            def start(self):
                return True

            def stop(self):
                pass

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}), \
                unittest.mock.patch.object(tabletcamera, "Camera", FakeCamera):
            screen = tablet.TabletScreen()
            screen._server = unittest.mock.Mock(tls=object())   # HTTPS on
            self.assertEqual(screen.camera_facing, "")
            screen.set_camera("back")
            self.assertEqual((screen.camera_facing, screen.camera_kind),
                             ("environment", "pipewire"))
            old = unittest.mock.Mock()
            screen._camera_bridge = old
            screen.set_camera("front")                # the page reconnects
            old.close.assert_called_once()
            self.assertEqual(screen.camera_facing, "user")
            self.assertEqual(tablet.load_settings().camera, "front")
            screen.set_camera("off")
            self.assertEqual((screen.camera_facing, screen.camera_kind), ("", ""))
            screen._server = unittest.mock.Mock(tls=None)       # plain HTTP
            screen.set_camera("back")
            self.assertEqual(screen.camera_facing, "")
            screen._server = None


class SpeakerTest(unittest.TestCase):
    def test_finds_its_own_sinks_only(self):
        from urdp import tabletaudio
        listing = ("12\tmodule-null-sink\tsink_name=urdp_tablet rate=48000\t\n"
                   "13\tmodule-null-sink\tsink_name=other\t\n"
                   "14\tmodule-loopback\tsink_name=urdp_tablet\t\n")
        with unittest.mock.patch.object(tabletaudio, "_pactl",
                                        return_value=listing):
            self.assertEqual(tabletaudio._our_modules(), ["12"])

    def test_gives_the_default_output_back(self):
        from urdp import tabletaudio
        calls = []

        def pactl(*args):
            calls.append(args)
            return {"get-default-sink": "urdp_tablet"}.get(args[0], "")

        speaker = tabletaudio.Speaker(lambda piece: None)
        speaker._module, speaker._previous = "42", "speakers"
        with unittest.mock.patch.object(tabletaudio, "_pactl", pactl):
            speaker.stop()
        self.assertEqual(calls, [("get-default-sink",),
                                 ("set-default-sink", "speakers"),
                                 ("unload-module", "42")])

    def test_silence_is_not_sent(self):
        from urdp import tabletaudio
        got = []
        speaker = tabletaudio.Speaker(got.append)
        sound = b"\1\2" * (tabletaudio.CHUNK // 2)
        data = bytes(tabletaudio.CHUNK) + sound + sound[:100]
        process = subprocess.Popen(["cat"], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE)
        process.stdin.write(data)
        process.stdin.close()
        speaker._read(process)
        process.wait()
        self.assertEqual(got, [sound])


class SoundSwitchTest(unittest.TestCase):
    def test_sound_moves_while_sharing(self):
        from PyQt6.QtCore import QCoreApplication
        from urdp import tabletaudio
        _app = QCoreApplication.instance() or QCoreApplication([])
        started, stopped = [], []

        class FakeSpeaker:
            def __init__(self, listener):
                pass

            def start(self):
                started.append(1)
                return True

            def stop(self):
                stopped.append(1)

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}), \
                unittest.mock.patch.object(tabletaudio, "Speaker", FakeSpeaker):
            screen = tablet.TabletScreen()
            screen.settings.sound = "computer"
            screen._server = object()                    # "running"
            bridge = unittest.mock.Mock()
            screen._bridges = [bridge]
            screen.set_sound("tablet")
            self.assertTrue(screen.has_audio)
            bridge.close.assert_called_once()            # page reconnects
            self.assertEqual(tablet.load_settings().sound, "tablet")
            screen.set_sound("computer")
            self.assertFalse(screen.has_audio)
            self.assertEqual((started, stopped), ([1], [1]))
            screen._server = None


class _FakeInput:
    def __init__(self):
        self.calls = []

    def touch_event(self, *a):
        self.calls.append(("touch", *a))

    def pen_event(self, *a):
        self.calls.append(("pen", *a))

    def touch_as_mouse(self, *a):
        self.calls.append(("mouse-touch", *a))

    def pen_as_mouse(self, *a):
        self.calls.append(("mouse-pen", *a))

    def scroll(self, *a):
        self.calls.append(("scroll", *a))

    def release_all(self):
        self.calls.append(("release",))


class InputMessageTest(unittest.TestCase):
    def test_messages_reach_the_devices(self):
        from PyQt6.QtCore import QCoreApplication
        _app = QCoreApplication.instance() or QCoreApplication([])
        screen = tablet.TabletScreen()
        fake = _FakeInput()
        screen._input = fake
        screen.settings.input = "mouse"
        screen.input_message(b'["t","d",3,0.25,0.75]')
        screen.input_message(b'["p","h",0.5,0.5,0,0,0,1,0]')
        self.assertEqual(fake.calls, [("mouse-touch", "down", 3, 0.25, 0.75),
                                      ("mouse-pen", "hover", 0.5, 0.5, True)])
        fake.calls.clear()
        screen.settings.input = "tablet"
        screen.input_message(b'["t","d",3,0.25,0.75]')
        screen.input_message(b'["p","d",0.5,0.5,0.8,10,-5,1,0]')
        screen.input_message(b'["w",0,-200]')
        screen.input_message(b'not json')
        screen.input_message(b'["t","x",1,0,0]')
        self.assertEqual(fake.calls, [
            ("touch", "down", 3, 0.25, 0.75),
            ("pen", "down", 0.5, 0.5, 0.8, 10.0, -5.0, True, False),
            ("scroll", 0.0, -50.0)])
        screen.input_closed(None)
        self.assertEqual(fake.calls[-1], ("release",))

    def test_hostile_messages_are_dropped_quietly(self):
        from PyQt6.QtCore import QCoreApplication
        _app = QCoreApplication.instance() or QCoreApplication([])
        screen = tablet.TabletScreen()
        fake = _FakeInput()
        screen._input = fake
        for payload in (b'["t","d",1,Infinity,0]', b'["w",1e999,0]',
                        b'["p","h",NaN,0,0,0,0,0,0]',
                        b"[" * 100000 + b"]" * 100000):
            screen.input_message(payload)
        self.assertEqual(fake.calls, [])


class UinputTest(unittest.TestCase):
    def _ioc(self, direction, number, size):
        return (direction << 30) | (size << 16) | (ord("U") << 8) | number

    def test_ioctl_numbers_match_the_kernel_structs(self):
        from urdp import uinput
        # struct uinput_setup: input_id (4 x u16) + name[80] + u32
        self.assertEqual(uinput.UI_DEV_SETUP, self._ioc(1, 3, 8 + 80 + 4))
        # struct uinput_abs_setup: u16 code, padding, input_absinfo (6 x s32)
        self.assertEqual(uinput.UI_ABS_SETUP, self._ioc(1, 4, 4 + 24))
        self.assertEqual(uinput.UI_SET_EVBIT, self._ioc(1, 100, 4))
        self.assertEqual(uinput.UI_SET_PROPBIT, self._ioc(1, 110, 4))
        self.assertEqual(uinput._ui_get_sysname(64), self._ioc(2, 44, 64))
        self.assertEqual(struct.calcsize("<qqHHi"), 24)    # input_event

    def test_pen_barrel_is_its_own_frame(self):
        from urdp import uinput
        frames = []

        class Recorder:
            def __init__(self):
                self.events = []

            def emit(self, kind, code, value):
                self.events.append((kind, code, value))

            def sync(self):
                frames.append(self.events)
                self.events = []

        pen = uinput.TabletInput.__new__(uinput.TabletInput)
        pen.pen = Recorder()
        pen._pen_in = pen._pen_down = pen._rubber = pen._barrel = False
        pen.pen_event("down", 0.5, 0.5, 0.7, 0, 0, True, False)
        pen.pen_event("up", 0.5, 0.5, 0, 0, 0, False, False)
        keys = [[(c, v) for k, c, v in f if k == uinput.EV_KEY] for f in frames]
        barrel, tip = uinput.BARREL, uinput.BTN_TOUCH
        # Frame 0 brings the pen in with the button held, before the tip.
        self.assertIn((barrel, 1), keys[0])
        self.assertNotIn((tip, 1), keys[0])
        self.assertIn((tip, 1), keys[1])
        self.assertIn((tip, 0), keys[2])
        self.assertEqual(keys[3], [(barrel, 0)])


class MouseModeTest(unittest.TestCase):
    def setUp(self):
        from urdp import uinput
        self.u = uinput
        self.events = []
        events = self.events

        class Recorder:
            def __init__(self):
                self.frame = []

            def emit(self, kind, code, value):
                self.frame.append((kind, code, value))

            def sync(self):
                events.append(self.frame)
                self.frame = []

        dev = uinput.TabletInput.__new__(uinput.TabletInput)
        dev.wheel = Recorder()
        dev._area = (0.5, 0.0, 0.5, 1.0)        # right half of the desktop
        dev._buttons = 0
        dev._fingers = {}
        dev._finger_pressed = dev._scrolling = dev._scrolled = False
        dev._scroll_rest = [0.0, 0.0]
        self.dev = dev

    def buttons(self):
        u = self.u
        return [(c, v) for f in self.events for k, c, v in f
                if k == u.EV_KEY]

    def test_mouse_stays_on_the_tablet_screen(self):
        self.dev.pen_as_mouse("hover", -3.0, 0.5, False)
        x = [v for k, c, v in self.events[0] if c == self.u.ABS_X][0]
        self.assertEqual(x, round(0.5 * self.u.SPAN))     # its left edge

    def test_fingers_are_limited(self):
        for ident in range(1000):
            self.dev.touch_as_mouse("down", ident, 0.5, 0.5)
        self.assertEqual(len(self.dev._fingers), self.u.SLOTS)

    def test_area_maps_to_the_desktop(self):
        self.dev.pen_as_mouse("hover", 0.5, 0.5, False)
        x = [v for k, c, v in self.events[0] if c == self.u.ABS_X][0]
        self.assertEqual(x, round(0.75 * self.u.SPAN))

    def test_pen_tip_left_and_barrel_right(self):
        u = self.u
        self.dev.pen_as_mouse("down", 0.1, 0.1, False)
        self.dev.pen_as_mouse("up", 0.1, 0.1, False)
        self.dev.pen_as_mouse("down", 0.1, 0.1, True)
        self.dev.pen_as_mouse("up", 0.1, 0.1, False)
        self.assertEqual(self.buttons(), [(u.BTN_LEFT, 1), (u.BTN_LEFT, 0),
                                          (u.BTN_RIGHT, 1), (u.BTN_RIGHT, 0)])

    def test_tap_clicks_and_drag_drags(self):
        u = self.u
        t = self.dev.touch_as_mouse
        t("down", 1, 0.2, 0.2)
        t("up", 1, 0.2, 0.2)
        self.assertEqual(self.buttons(), [(u.BTN_LEFT, 1), (u.BTN_LEFT, 0)])
        self.events.clear()
        t("down", 1, 0.2, 0.2)
        t("move", 1, 0.3, 0.3)
        self.assertEqual(self.buttons(), [(u.BTN_LEFT, 1)])
        t("up", 1, 0.3, 0.3)
        self.assertEqual(self.buttons()[-1], (u.BTN_LEFT, 0))

    def test_two_fingers_scroll_or_right_click(self):
        u = self.u
        t = self.dev.touch_as_mouse
        t("down", 1, 0.5, 0.5)
        t("down", 2, 0.6, 0.5)
        t("move", 1, 0.5, 0.6)
        t("move", 2, 0.6, 0.6)
        t("up", 1, 0.5, 0.6)
        t("up", 2, 0.6, 0.6)
        wheel = [v for f in self.events for k, c, v in f
                 if c == u.REL_WHEEL_HI_RES]
        self.assertTrue(wheel and all(v > 0 for v in wheel))   # hand down
        self.assertEqual(self.buttons(), [])                   # no clicks
        self.events.clear()
        t("down", 1, 0.5, 0.5)
        t("down", 2, 0.6, 0.5)
        t("up", 1, 0.5, 0.5)
        t("up", 2, 0.6, 0.5)
        self.assertEqual(self.buttons(), [(u.BTN_RIGHT, 1), (u.BTN_RIGHT, 0)])


class KeyboardTest(unittest.TestCase):
    def _recorder(self):
        from urdp import uinput
        sent = []

        class Recorder:
            def emit(self, kind, code, value):
                if kind == uinput.EV_KEY:
                    sent.append((code, value))

            def sync(self):
                pass

        board = uinput.TabletInput.__new__(uinput.TabletInput)
        board.keyboard = Recorder()
        board._pressed = set()
        return board, sent

    def test_text_uses_the_layout_with_modifiers(self):
        import time
        board, sent = self._recorder()
        board._keymap = {"a": (30, ()), "A": (30, (42,)), "@": (16, (100,))}
        board._keymap_at = time.monotonic()
        board.type_text("aA@\n€")
        self.assertEqual(sent, [
            (30, 1), (30, 0),
            (42, 1), (30, 1), (30, 0), (42, 0),
            (100, 1), (16, 1), (16, 0), (100, 0),
            (28, 1), (28, 0)])              # Enter; € is not on this layout

    def test_keys_are_not_pressed_twice_and_get_released(self):
        board, sent = self._recorder()
        board.key(29, True)
        board.key(29, True)
        board.key(999, True)
        for code in (116, 142, 205, 247):         # power, sleep, suspend, radio
            board.key(code, True)
        board._slots = {}
        board.pen = type("P", (), {"emit": lambda *a: None,
                                   "sync": lambda *a: None})()
        board._pen_in = board._pen_down = board._barrel = False
        board._rubber = False
        board.release_all()
        self.assertEqual(sent, [(29, 1), (29, 0)])

    def test_turkish_layout_from_xkbcommon(self):
        from urdp import keymap
        table = keymap.build("tr")
        if not table:
            self.skipTest("libxkbcommon not available")
        self.assertEqual(table["ı"], (23, ()))
        self.assertEqual(table["İ"], (40, (42,)))
        self.assertEqual(table["ş"], (39, ()))
        self.assertEqual(table["/"], (8, (42,)))       # Shift+7, not keypad
        self.assertEqual(table["@"], (16, (100,)))     # AltGr+Q


class RouteTest(unittest.TestCase):
    def test_reports_a_vpn_that_took_the_lan(self):
        address = tablet.Address("wlan0", "192.168.1.20", 24)
        reply = json.dumps([{"dst": "192.168.1.1", "dev": "tailscale0"}])
        with unittest.mock.patch.object(
                tablet.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, reply, "")
        ) as run:
            self.assertEqual(tablet.misrouted(address, 1701), "tailscale0")
        argv = run.call_args.args[0]
        self.assertEqual(argv[5:8], ["192.168.1.1", "from", "192.168.1.20"])
        self.assertIn("1701", argv)

    def test_quiet_when_the_lan_is_direct(self):
        address = tablet.Address("wlan0", "192.168.1.20", 24)
        reply = json.dumps([{"dst": "192.168.1.1", "dev": "wlan0"}])
        with unittest.mock.patch.object(
                tablet.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, reply, "")):
            self.assertEqual(tablet.misrouted(address, 1701), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
