"""Whether a program on this computer uses the tablet's microphone or camera.

The tablet records only while something here listens, like a real webcam
whose light comes on when a program opens it: a camera and a microphone
that run all the time empty the tablet's battery and keep showing it as in
use.  Each watcher calls *on_change* with True or False from its own thread.

* The microphone: PipeWire / PulseAudio reports the "URDP Tablet Microphone"
  source as RUNNING while a program records from it.  ``pactl subscribe``
  says when to look again.
* The camera (a v4l2loopback device): a program that uses it has the device
  open.  inotify says when someone opens or closes it; then the open files in
  ``/proc`` tell who, not counting our own writer.

A camera published through PipeWire instead has no such signal here, so it
is reported as always in use, which is how it behaved before.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import select
import subprocess
import threading
from collections.abc import Callable

#: After the last program stops, the tablet keeps recording this long, so a
#: program that closes and reopens the device does not toggle it.
HOLD = 8.0

_IN_OPEN, _IN_CLOSE_WRITE, _IN_CLOSE_NOWRITE = 0x20, 0x08, 0x10
_IN_CLOEXEC, _IN_NONBLOCK = 0o2000000, 0o4000


def source_state(listing: str, name: str) -> tuple[bool, str]:
    """From ``pactl list short sources``: (is source *name* RUNNING, its
    index or "" when it is not there)."""
    for line in listing.splitlines():
        parts = line.split("\t")
        if len(parts) >= 5 and parts[1] == name:
            return parts[4].strip() == "RUNNING", parts[0].strip()
    return False, ""


def source_running(listing: str, name: str) -> bool:
    return source_state(listing, name)[0]


def device_users(device: str, ignore: set[int], proc: str = "/proc") -> set[int]:
    """Processes that have *device* open, apart from *ignore*."""
    target = os.path.realpath(device)
    found = set()
    try:
        entries = os.listdir(proc)
    except OSError:
        return found
    for entry in entries:
        if not entry.isdigit() or int(entry) in ignore:
            continue
        fds = os.path.join(proc, entry, "fd")
        try:
            names = os.listdir(fds)
        except OSError:                     # gone, or not ours to look at
            continue
        for name in names:
            try:
                if os.readlink(os.path.join(fds, name)) == target:
                    found.add(int(entry))
                    break
            except OSError:
                continue
    return found


class Demand:
    """Turns "in use now" into "the tablet should record": on at once, off
    only after :data:`HOLD` seconds without use.  *on_change* is called with
    the lock held, so the calls arrive in the order the state changed."""

    def __init__(self, on_change: Callable[[bool], None],
                 hold: float = HOLD) -> None:
        self.on_change = on_change
        self.hold = hold
        self.wanted = False
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._closed = False

    def update(self, busy: bool) -> None:
        with self._lock:
            if self._closed:
                return
            if busy:
                # A timer that already fired is no longer ours: _release
                # sees that and does nothing.
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                if not self.wanted:
                    self.wanted = True
                    self.on_change(True)
            elif self.wanted and self._timer is None:
                timer = threading.Timer(self.hold, self._release)
                timer.daemon = True
                self._timer = timer
                timer.start()

    def _release(self) -> None:
        with self._lock:
            if (self._closed or not self.wanted
                    or self._timer is not threading.current_thread()):
                return
            self._timer = None
            self.wanted = False
            self.on_change(False)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None


#: Runs ``pactl subscribe`` until its standard input closes, which happens
#: when URDP stops it and also when URDP dies: pactl itself ignores a closed
#: pipe and would stay connected to the sound server for good.
_SUBSCRIBE = ('pactl subscribe & child=$!; '
              'cat >/dev/null; kill "$child" 2>/dev/null; wait "$child"')


class MicWatch:
    """Watches the PulseAudio/PipeWire source named *source*."""

    def __init__(self, source: str, on_change: Callable[[bool], None]) -> None:
        self.source = source
        self.demand = Demand(on_change)
        self._process: subprocess.Popen | None = None
        self._index = ""

    def _check(self) -> None:
        try:
            listing = subprocess.run(
                ["pactl", "list", "short", "sources"], capture_output=True,
                text=True, timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout
        except (OSError, subprocess.SubprocessError):
            return
        running, self._index = source_state(listing, self.source)
        self.demand.update(running)

    def _concerns_us(self, events: bytes) -> bool:
        """Recording streams come and go as source-outputs; a change on a
        source matters only when it is ours (others change all the time,
        a browser's gain control for one)."""
        ours = f"on source #{self._index}\n".encode() if self._index else None
        return b"on source-output" in events or (
            ours is not None and ours in events) or not self._index

    def start(self) -> bool:
        try:
            self._process = subprocess.Popen(
                ["/bin/sh", "-c", _SUBSCRIBE], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={**os.environ, "LC_ALL": "C"}, start_new_session=True)
        except OSError:
            return False
        threading.Thread(target=self._run, args=(self._process,),
                         daemon=True).start()
        return True

    def _run(self, process: subprocess.Popen) -> None:
        fd = process.stdout.fileno()
        self._check()
        pending = b""
        try:
            while True:
                data = os.read(fd, 4096)
                if not data:
                    break
                # One look after a burst of events is enough.
                while select.select([fd], [], [], 0.2)[0]:
                    more = os.read(fd, 4096)
                    if not more:
                        break
                    data += more
                lines = pending + data
                pending = lines[lines.rfind(b"\n") + 1:]
                if process is self._process and self._concerns_us(lines):
                    self._check()
        except OSError:
            pass
        process.stdout.close()
        if process is self._process:
            # The sound server went away (a restart): without events the
            # state would freeze, so record as before, all the time.
            self.demand.update(True)

    def stop(self) -> None:
        self.demand.close()
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()               # the wrapper kills pactl
        except OSError:
            pass
        try:
            process.wait(2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, 15)
            except OSError:
                pass
            try:
                process.wait(2)
            except subprocess.TimeoutExpired:
                process.kill()


class CameraWatch:
    """Watches who has the v4l2loopback *device* open, apart from the
    processes *ignore* returns (our writer)."""

    def __init__(self, device: str, ignore: Callable[[], set[int]],
                 on_change: Callable[[bool], None]) -> None:
        self.device = device
        self.ignore = ignore
        self.demand = Demand(on_change)
        self._fd = -1
        self._stop = threading.Event()

    def _check(self) -> None:
        own = {os.getpid()} | self.ignore()
        self.demand.update(bool(device_users(self.device, own)))

    def start(self) -> bool:
        path = ctypes.util.find_library("c") or "libc.so.6"
        try:
            libc = ctypes.CDLL(path, use_errno=True)
            fd = libc.inotify_init1(_IN_CLOEXEC | _IN_NONBLOCK)
        except (OSError, AttributeError):
            return False
        if fd < 0:
            return False
        mask = _IN_OPEN | _IN_CLOSE_WRITE | _IN_CLOSE_NOWRITE
        if libc.inotify_add_watch(fd, os.fsencode(self.device), mask) < 0:
            os.close(fd)
            return False
        self._fd = fd
        threading.Thread(target=self._run, args=(fd,), daemon=True).start()
        return True

    def _run(self, fd: int) -> None:
        try:
            self._check()
            while not self._stop.is_set():
                ready, _, _ = select.select([fd], [], [], 1.0)
                if not ready:
                    continue
                try:
                    data = os.read(fd, 4096)
                except BlockingIOError:
                    continue
                if not data:
                    break
                # Opens and closes come in bursts (a program probing every
                # camera); one look after the burst is enough.
                while select.select([fd], [], [], 0.2)[0]:
                    try:
                        if not os.read(fd, 4096):
                            break
                    except BlockingIOError:
                        break
                if not self._stop.is_set():
                    self._check()
        except OSError:
            pass
        finally:
            os.close(fd)
        if not self._stop.is_set():
            self.demand.update(True)            # cannot tell any more: on

    def stop(self) -> None:
        self.demand.close()
        self._stop.set()
