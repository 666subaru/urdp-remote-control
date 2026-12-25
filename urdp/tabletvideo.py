"""A faster picture for the tablet screen.

``krfb-virtualmonitor`` creates the virtual screen, but sends it at most ten
times a second and a tenth of a second late.  KWin itself can deliver the
screen at its refresh rate, so this module asks for it through the
ScreenCast portal (the desktop asks the user once; the answer is remembered
with a restore token), and ``gst-launch-1.0`` turns each frame into a JPEG,
on the GPU when VA-API can, else on the CPU.  The tablet page draws the
JPEGs itself.  Without GStreamer, or when the user says no, the page keeps
using VNC.

When the GPU can encode H.264, the pictures are sent as that instead, which
needs a fraction of the line: ``h264helper`` encodes them, one at a time as
the tablet takes them.  JPEG remains for a tablet that cannot decode H.264.

Only the system's GStreamer tools and libraries are used, not its Python
bindings, so this works from the AppImage too.
"""

from __future__ import annotations

import os
import secrets
import shutil
import struct
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QMetaType, QObject, pyqtSignal, pyqtSlot
from PyQt6.QtDBus import (QDBusArgument, QDBusConnection, QDBusInterface,
                          QDBusMessage, QDBusObjectPath)

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
BOUNDARY = b"urdpframe"
QUALITY = 80
MAX_FRAME = 32 * 1024 * 1024
HELPER = Path(__file__).with_name("h264helper.py")
#: The most an H.264 picture stream starts with, in kbit/s (see tablet.Pace).
START_KBITS = 15000
_SOURCE_MONITOR, _CURSOR_EMBEDDED, _PERSIST_ALWAYS = 1, 2, 2

_checked: dict[str, bool] = {}


def _has_element(name: str) -> bool:
    if name not in _checked:
        try:
            _checked[name] = subprocess.run(
                ["gst-inspect-1.0", "--exists", name], timeout=10,
                capture_output=True).returncode == 0
        except (OSError, subprocess.SubprocessError):
            _checked[name] = False
    return _checked[name]


def available() -> bool:
    return (bool(shutil.which("gst-launch-1.0"))
            and all(_has_element(e) for e in
                    ("pipewiresrc", "jpegenc", "videoconvert", "multipartmux")))


def can_h264() -> bool:
    """Whether trying the H.264 encoder makes sense here."""
    return (HELPER.is_file() and _has_element("vapostproc")
            and (_has_element("vah264enc") or _has_element("vah264lpenc")))


def pipelines(fd: int, node: int, quality: int = QUALITY) -> list[list[str]]:
    """gst-launch arguments to try in turn: the GPU one first."""
    tail = ["!", "multipartmux", f"boundary={BOUNDARY.decode()}",
            "!", "fdsink", "fd=1", "sync=false"]
    source = ["pipewiresrc", f"fd={fd}", f"path={node}"]
    found = []
    if _has_element("vapostproc") and _has_element("vajpegenc"):
        found.append(source + [
            "!", "vapostproc", "!", "video/x-raw(memory:VAMemory),format=NV12",
            "!", "vajpegenc", f"quality={quality}"] + tail)
    found.append(source + [
        "always-copy=true", "!", "videoconvert",
        "!", "video/x-raw,format=I420", "!", "jpegenc", f"quality={quality}"]
        + tail)
    return found


class FrameReader:
    """Splits gst-launch's multipart output into JPEGs."""

    def __init__(self) -> None:
        self.buffer = b""

    def feed(self, data: bytes) -> list[bytes]:
        self.buffer += data
        frames = []
        while True:
            head = self.buffer.find(b"Content-Length: ")
            if head < 0:
                break
            end = self.buffer.find(b"\r\n\r\n", head)
            if end < 0:
                break
            try:
                size = int(self.buffer[head + 16:end].split(b"\r\n")[0])
            except ValueError:
                self.buffer = self.buffer[end + 4:]
                continue
            if not 0 < size <= MAX_FRAME:           # not from multipartmux
                self.buffer = b""
                break
            start = end + 4
            if len(self.buffer) < start + size:
                break
            frames.append(self.buffer[start:start + size])
            self.buffer = self.buffer[start + size:]
        if len(self.buffer) > 64 * 1024 * 1024:       # garbage; start over
            self.buffer = b""
        return frames


class UnitReader:
    """Splits h264helper's output into (key picture?, access unit) pairs."""

    def __init__(self) -> None:
        self.buffer = b""

    def feed(self, data: bytes) -> list[tuple[bool, bytes]]:
        self.buffer += data
        units = []
        while len(self.buffer) >= 5:
            size, key = struct.unpack(">IB", self.buffer[:5])
            if not 0 < size <= MAX_FRAME:
                raise ValueError("not from h264helper")
            if len(self.buffer) < 5 + size:
                break
            units.append((bool(key), self.buffer[5:5 + size]))
            self.buffer = self.buffer[5 + size:]
        return units


def _u32(value: int) -> QDBusArgument:
    return QDBusArgument(value, QMetaType.Type.UInt.value)


class Capture(QObject):
    """One screen through the ScreenCast portal, as JPEGs or, with *on_unit*
    and where the GPU can, as H.264.  Lives in the GUI thread; *on_frame*
    (a JPEG) and *on_unit* (whether it is a key picture, and the access unit)
    are called from a reader thread.

    JPEGs come by themselves.  H.264 pictures are asked for one by one with
    ``more()``, since none of them may be left out; ``key()`` makes the next
    one stand on its own and ``bitrate()`` limits their size.  These three
    may be called from any thread."""

    #: frames are flowing
    ready = pyqtSignal()
    #: it did not work; the reason, for the user ("" when they declined)
    failed = pyqtSignal(str)
    #: the portal's restore token, to be kept for the next time
    token = pyqtSignal(str)
    _ended = pyqtSignal(object, int)
    #: asks for JPEGs from another thread (the tablet cannot decode H.264)
    jpeg_wanted = pyqtSignal()

    def __init__(self, on_frame: Callable[[bytes], None],
                 parent: QObject | None = None,
                 on_unit: Callable[[bool, bytes], None] | None = None) -> None:
        super().__init__(parent)
        self.on_frame = on_frame
        self.on_unit = on_unit
        #: what is being made: "h264" or "jpeg"
        self.codec = "jpeg"
        self._way = ""
        self._failed: set[str] = set()
        self._asking = threading.Lock()
        self.jpeg_wanted.connect(self.use_jpeg)
        self.bus = QDBusConnection.sessionBus()
        self.portal = QDBusInterface(PORTAL, PORTAL_PATH,
                                     "org.freedesktop.portal.ScreenCast",
                                     self.bus)
        self.output = ""
        self.session = ""
        self.node = 0
        self._waiting: dict[str, Callable[[int, dict], None]] = {}
        self._process: subprocess.Popen | None = None
        self._got_frame = False
        self.running = False
        self._ended.connect(self._on_ended)

    # ----------------------------------------------------------- portal
    def start(self, output: str, restore_token: str) -> None:
        """Share *output* (a KWin output name)."""
        self.stop()
        self.output = output
        self.running = True
        self._failed.clear()
        self._restore = restore_token
        self._request("CreateSession", [], {
            "session_handle_token": "urdp" + secrets.token_hex(6)},
            self._created)

    def _request(self, method: str, arguments: list, options: dict,
                 then: Callable[[int, dict], None]) -> None:
        handle = "urdp" + secrets.token_hex(6)
        sender = self.bus.baseService()[1:].replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{handle}"
        self._waiting[path] = then
        self.bus.connect(PORTAL, path, "org.freedesktop.portal.Request",
                         "Response", self._response)
        options["handle_token"] = handle
        reply = self.portal.call(method, *arguments, options)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            self._waiting.pop(path, None)
            self._fail(reply.errorMessage())

    @pyqtSlot(QDBusMessage)
    def _response(self, message: QDBusMessage) -> None:
        then = self._waiting.pop(message.path(), None)
        self.bus.disconnect(PORTAL, message.path(),
                            "org.freedesktop.portal.Request", "Response",
                            self._response)
        arguments = message.arguments()
        code = arguments[0] if arguments else 2
        results = arguments[1] if len(arguments) > 1 else {}
        if then is None or not self.running:
            # Stopped while the portal answered: close what it opened.
            late = results.get("session_handle") if isinstance(results, dict) else None
            if late and late != self.session:
                QDBusInterface(PORTAL, str(late), "org.freedesktop.portal.Session",
                               self.bus).call("Close")
            return
        then(int(code), results if isinstance(results, dict) else {})

    def _created(self, code: int, results: dict) -> None:
        if code != 0:
            self._fail("" if code == 1 else "CreateSession")
            return
        self.session = str(results.get("session_handle", ""))
        options = {"types": _u32(_SOURCE_MONITOR),
                   "cursor_mode": _u32(_CURSOR_EMBEDDED),
                   "persist_mode": _u32(_PERSIST_ALWAYS),
                   "multiple": False}
        if self._restore:
            options["restore_token"] = self._restore
        self._request("SelectSources", [QDBusObjectPath(self.session)],
                      options, self._selected)

    def _selected(self, code: int, _results: dict) -> None:
        if code != 0:
            self._fail("" if code == 1 else "SelectSources")
            return
        self._request("Start", [QDBusObjectPath(self.session), ""], {},
                      self._started)

    def _started(self, code: int, results: dict) -> None:
        if code != 0:
            self._fail("" if code == 1 else "Start")
            return
        streams = results.get("streams") or []
        node = 0
        for stream in streams:
            try:
                ident, props = int(stream[0]), stream[1]
            except (TypeError, ValueError, IndexError, KeyError):
                continue
            if isinstance(props, dict) and props.get("mapping_id") == self.output:
                node = ident
        if node <= 0:
            self._fail("wrong screen")
            return
        # Kept only for the right screen: the desktop restores the choice
        # without asking.
        token = results.get("restore_token")
        if isinstance(token, str) and token:
            self.token.emit(token)
        self.node = node
        self._launch()

    # ---------------------------------------------------------- encoder
    def _remote(self) -> int:
        reply = self.portal.call("OpenPipeWireRemote",
                                 QDBusObjectPath(self.session), {})
        arguments = reply.arguments()
        if (reply.type() == QDBusMessage.MessageType.ErrorMessage
                or not arguments or not hasattr(arguments[0], "fileDescriptor")):
            return -1
        return os.dup(arguments[0].fileDescriptor())

    def _launch(self) -> None:
        fd = self._remote()
        if fd < 0:
            self._fail("OpenPipeWireRemote")
            return
        ways = self._ways(fd)
        if not ways:
            os.close(fd)
            self._fail("gst-launch-1.0")
            return
        self._way, arguments = ways[0]
        codec = "h264" if self._way == "h264" else "jpeg"
        self._got_frame = False
        if codec == "h264":
            command = [sys.executable, "-I", str(HELPER), *arguments]
        else:
            command = ["gst-launch-1.0", "-q", *arguments]
        try:
            process = subprocess.Popen(
                command, pass_fds=(fd,), stdout=subprocess.PIPE,
                stdin=(subprocess.PIPE if codec == "h264"
                       else subprocess.DEVNULL),
                stderr=subprocess.DEVNULL)
        except OSError:
            os.close(fd)
            self._fail("gst-launch-1.0")
            return
        os.close(fd)
        if process.stdin is not None:
            # A helper that hangs must not hold up whoever asks it.
            os.set_blocking(process.stdin.fileno(), False)
        self.codec = codec
        self._process = process
        threading.Thread(target=self._read, args=(process, codec),
                         daemon=True).start()

    def _ways(self, fd: int) -> list[tuple[str, list[str]]]:
        """What to run, with its name, the best first, without those that
        failed here already."""
        ways = [(f"jpeg{i}", arguments)
                for i, arguments in enumerate(pipelines(fd, self.node))]
        if self.on_unit is not None and can_h264():
            ways.insert(0, ("h264", [f"pipewiresrc fd={fd} path={self.node}",
                                     str(START_KBITS)]))
        return [way for way in ways if way[0] not in self._failed]

    def _read(self, process: subprocess.Popen, codec: str) -> None:
        reader = UnitReader() if codec == "h264" else FrameReader()
        fd = process.stdout.fileno()
        while True:
            try:
                data = os.read(fd, 1 << 20)
            except OSError:
                break
            if not data:
                break
            if process is not self._process:
                break                         # stopped: drop what is left
            try:
                frames = reader.feed(data)
            except ValueError:
                process.kill()
                break
            for frame in frames:
                if not self._got_frame:
                    self._got_frame = True
                    self.ready.emit()
                try:
                    if codec == "h264":
                        self.on_unit(*frame)
                    else:
                        self.on_frame(frame)
                except Exception:                     # noqa: BLE001
                    pass
        process.stdout.close()
        self._ended.emit(process, process.wait())

    # ------------------------------------------------- asking for H.264
    def _ask(self, letter: bytes, number: int = 0) -> None:
        with self._asking:
            process = self._process
            if process is None or process.stdin is None:
                return
            try:
                os.write(process.stdin.fileno(),
                         struct.pack(">cI", letter, number))
            except (OSError, ValueError):
                pass                  # it hangs, or ended: _on_ended follows

    def more(self) -> None:
        self._ask(b"n")

    def key(self) -> None:
        self._ask(b"k")

    def bitrate(self, kbits: int) -> None:
        self._ask(b"b", kbits)

    @pyqtSlot()
    def use_jpeg(self) -> None:
        """From now on JPEGs, until sharing starts again."""
        self._failed.add("h264")
        if self.codec == "h264" and self.running and self._process is not None:
            self._end_process()
            self._launch()

    def _on_ended(self, process: subprocess.Popen, _status: int) -> None:
        if process is not self._process or not self.running:
            return
        self._end_process()
        if not self._got_frame or self.codec == "h264":
            # The GPU could not, or its driver gave up: the next way.
            self._failed.add(self._way)
            if self._ways(-1):
                self._launch()
                return
        self._fail("stream ended")

    # ------------------------------------------------------------- stop
    def _fail(self, reason: str) -> None:
        self.stop()
        self.failed.emit(reason)

    def _end_process(self) -> None:
        with self._asking:
            process, self._process = self._process, None
            if process is not None and process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
        if process is not None:
            process.terminate()
            try:
                process.wait(2)
            except subprocess.TimeoutExpired:
                process.kill()

    def stop(self) -> None:
        self.running = False
        self._end_process()
        if self.session:
            QDBusInterface(PORTAL, self.session,
                           "org.freedesktop.portal.Session",
                           self.bus).call("Close")
            self.session = ""
        for path in self._waiting:
            self.bus.disconnect(PORTAL, path, "org.freedesktop.portal.Request",
                                "Response", self._response)
        self._waiting.clear()
