"""The USB cable as a way to an Android tablet.

Where the Wi-Fi is poor, or there is none, the page can reach URDP through
the cable: ``adb reverse`` makes a port of the tablet itself lead to the same
port here, so its browser opens ``https://localhost:1701``.  Nothing more is
opened on the network for it, and the page asks for the code as always.

It takes the ``adb`` tool here and USB debugging allowed on the tablet.  adb
is run when the user asks for the cable; once that has worked, also when a
device that offers USB debugging is plugged in while sharing runs.  That is
seen in sysfs, so adb's background server is not started for nothing.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

SYSFS = Path("/sys/bus/usb/devices")
#: Class, subclass and protocol of the interface that USB debugging offers.
_DEBUGGING = ("ff", "42", "01")
#: Seconds for one adb command (the first starts its server), and for the
#: user to allow USB debugging on the tablet.
TIMEOUT, PATIENCE = 15, 60
LIMIT = 64 * 1024
#: Nothing was looked at yet.
_UNKNOWN = frozenset({"?"})
_SERIAL = re.compile(r"[A-Za-z0-9._:-]{1,64}")
#: The page's address goes through the tablet's shell, so nothing else may.
_PAGE = re.compile(r"https?://localhost:\d{1,5}/#k=[a-z0-9]+")


@dataclass(frozen=True)
class Device:
    serial: str
    state: str                  # adb's word: "device" is ready
    model: str = ""


def available() -> bool:
    return bool(shutil.which("adb"))


def parse_devices(text: str) -> list[Device]:
    """The devices on USB in ``adb devices -l``; those reached over the
    network (televisions, emulators) are not on a cable."""
    found = []
    for line in text.splitlines():
        match = re.match(r"(\S+)\s+(.+?)\s+usb:\S+(.*)$", line)
        if not match or not _SERIAL.fullmatch(match[1]):
            continue
        model = re.search(r"\bmodel:(\S+)", match[3])
        found.append(Device(match[1], match[2],
                            model[1].replace("_", " ") if model else ""))
    return found


def plugged(root: Path = SYSFS) -> frozenset[str]:
    """What offers USB debugging right now; unplugging and plugging in again
    gives a new name."""
    found = set()
    try:
        interfaces = list(root.glob("*:*"))
    except OSError:
        return frozenset()
    for interface in interfaces:
        try:
            kind = tuple((interface / name).read_text().strip() for name in
                         ("bInterfaceClass", "bInterfaceSubClass",
                          "bInterfaceProtocol"))
            if kind == _DEBUGGING:
                device = root / interface.name.split(":")[0]
                found.add(device.name + ":"
                          + (device / "devnum").read_text().strip())
        except (OSError, UnicodeDecodeError):
            continue                            # gone while we looked
    return frozenset(found)


def _adb(*arguments: str, serial: str = "",
         script: str = "") -> tuple[bool, str]:
    """Runs adb; *script* goes to its stdin.  Returns whether it worked and
    what it said, which can be a strange device's word: no more than LIMIT
    of it is read, for no longer than TIMEOUT."""
    command = ["adb", *(("-s", serial) if serial else ()), *arguments]
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT)
    except OSError as exc:
        return False, str(exc)
    late = threading.Timer(TIMEOUT, process.kill)
    late.daemon = True
    late.start()
    with process:
        try:
            process.stdin.write(script.encode())
            process.stdin.close()
        except OSError:
            pass                                # it ended without reading
        said = process.stdout.read(LIMIT)
        if len(said) == LIMIT:
            process.kill()
    late.cancel()
    text = said.decode("utf-8", "replace")
    return process.returncode == 0, text or f"adb: {process.returncode}"


def _line(text: str) -> str:
    """The last line of *text*, fit to be shown: it comes from the tablet."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "".join(c for c in (lines[-1] if lines else "")
                   if c.isprintable())[:120]


def _is_tablet(device: Device) -> bool:
    ok, said = _adb("shell", "getprop", "ro.build.characteristics",
                    serial=device.serial)
    return ok and "tablet" in said


def _name(device: Device) -> str:
    """What its owner called it, else its model."""
    ok, said = _adb("shell", "settings", "get", "global", "device_name",
                    serial=device.serial)
    name = _line(said) if ok else ""
    return name if name not in ("", "null") else device.model or device.serial


class Cable(QObject):
    """Keeps the way through the cable open while sharing runs.  Lives in
    the GUI thread; adb runs in threads of its own."""

    #: "looking", "missing" (no adb), "none" (no device), "ask" (the tablet
    #: asks whether to allow it), "ready" (with its name), "failed" (with
    #: adb's words) or "" (nothing to say)
    changed = pyqtSignal(str, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.state = self.detail = ""
        self.port = 0
        self._serial = ""
        self._seen: frozenset[str] = frozenset()
        self._again = False                 # the tablet has not answered yet
        self._page = ""                     # to be opened when it is ready
        self._busy = threading.Lock()
        #: moves on with stop(), so a thread from before is not listened to
        self._turn = 0
        self._timer = QTimer(self)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self._look)
        self._said.connect(self._say)

    _said = pyqtSignal(int, str, str, str)

    # ------------------------------------------------------ from the GUI
    def keep(self, port: int) -> None:
        """Opens the way whenever the tablet is plugged in."""
        self.port = port
        self._seen = frozenset()
        self._timer.start()
        self._look()

    def open(self, port: int, page: str) -> None:
        """Opens the way, and *page* in the tablet's browser: now, or as soon
        as the tablet is plugged in with USB debugging allowed."""
        self.port = port
        if not available():
            self._say(self._turn, "missing", "", "")
            return
        self._page = page
        self._timer.start()
        # When a thread is at it already, the timer comes back to it.
        self._seen = plugged() if self._run() else _UNKNOWN

    def stop(self) -> None:
        self._turn += 1
        self._timer.stop()
        self._page = ""
        serial, self._serial = self._serial, ""
        if serial:
            # Not waited for: it also runs while URDP is closing.
            try:
                subprocess.Popen(
                    ["adb", "-s", serial, "reverse", "--remove",
                     f"tcp:{self.port}"], stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)
            except OSError:
                pass
        self._say(self._turn, "", "", "")

    # ------------------------------------------------------------- inside
    def _look(self) -> None:
        now = plugged()
        if now == self._seen and not self._again:
            return
        if not now and self._seen is not _UNKNOWN:
            self._seen, self._again = now, False
            self._serial = ""                   # unplugged: gone by itself
            if not self._page:
                self._say(self._turn, "", "", "")
        elif available() and self._run():
            self._seen = now

    def _run(self) -> bool:
        if not self._busy.acquire(blocking=False):
            return False                        # one is at it already
        if self._page and self.state != "ask":
            self._say(self._turn, "looking", "", "")
        threading.Thread(target=self._work,
                         args=(self._turn, self.port, self._page),
                         daemon=True).start()
        return True

    def _say(self, turn: int, state: str, detail: str, serial: str) -> None:
        if turn != self._turn:
            return
        if state == "ready":
            self._serial, self._page = serial, ""
        self.state, self.detail = state, detail
        self.changed.emit(state, detail)

    def _work(self, turn: int, port: int, page: str) -> None:
        try:
            state, detail, serial = self._open(turn, port, page)
        except Exception as exc:                        # noqa: BLE001
            state, detail, serial = "failed", _line(str(exc)), ""
        finally:
            self._busy.release()
        if serial and turn != self._turn:       # stopped meanwhile
            _adb("reverse", "--remove", f"tcp:{port}", serial=serial)
        self._again = state == "ask"
        # What was not asked for just now fails quietly.
        if page or state == "ready":
            self._said.emit(turn, state, detail, serial)

    def _find(self, turn: int, page: str) -> tuple[Device | None, str, str]:
        """The device to use, else why there is none."""
        limit, asked = time.monotonic() + PATIENCE, False
        while True:
            ok, said = _adb("devices", "-l")
            if not ok:
                return None, "failed", _line(said)
            devices = parse_devices(said)
            ready = [d for d in devices if d.state == "device"]
            if ready:
                return self._tablet(ready), "", ""
            waiting = any(d.state in ("unauthorized", "authorizing", "offline")
                          for d in devices)
            if not waiting or not page or turn != self._turn:
                if devices and not waiting:
                    return None, "failed", _line(devices[0].state)
                return None, "ask" if waiting else "none", ""
            if time.monotonic() > limit:
                return None, "ask", ""
            if not asked:
                asked = True
                self._said.emit(turn, "ask", "", "")
            time.sleep(1)

    @staticmethod
    def _tablet(ready: list[Device]) -> Device:
        """A tablet before a phone."""
        if len(ready) > 1:
            for device in ready:
                if _is_tablet(device):
                    return device
        return ready[0]

    def _open(self, turn: int, port: int, page: str) -> tuple[str, str, str]:
        device, state, detail = self._find(turn, page)
        if device is None:
            return state, detail, ""
        way = f"tcp:{port}"
        ok, said = _adb("reverse", way, way, serial=device.serial)
        if not ok:
            return "failed", _line(said), ""
        if page and _PAGE.fullmatch(page) and turn == self._turn:
            # Through stdin: arguments can be read by everyone here, and the
            # address holds the code.
            _adb("shell", serial=device.serial, script=(
                "am start --user current -a android.intent.action.VIEW "
                f"-d '{page}' >/dev/null\nexit\n"))
        return "ready", _name(device), device.serial
