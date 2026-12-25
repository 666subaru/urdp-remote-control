"""The H.264 encoder of the fast picture, in a process of its own.

``tabletvideo`` runs this file as a script.  It uses the system's GStreamer
libraries through ctypes, so it needs neither GStreamer's Python bindings nor
anything from the AppImage, and a graphics driver that crashes takes only
this process with it.

A picture is encoded only when one is asked for, and then the newest there
is: a slow line gets fewer pictures, never old ones.  When the screen stops
changing, the last picture is encoded a few more times, which sharpens what
was sent in a hurry.

    h264helper.py SOURCE KBITS

SOURCE is the start of a gst-launch pipeline (``pipewiresrc fd=… path=…``).
Commands on stdin are a letter and a 32-bit number: ``n`` one more picture,
``k`` the next one must stand on its own (a key picture), ``b`` the most
kilobits a second.  Each picture on stdout is its length (32 bits), a byte
that is 1 for a key picture, and H.264 in Annex B form.  Ends with stdin.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import time

#: Seconds without a change after which the last picture is sharpened, and
#: how often that is done after much and after little movement.
STILL = 0.066
SHARPEN_MUCH, SHARPEN_LITTLE = 12, 2
#: Seconds to wait for a change before looking at the commands again.
IDLE = 0.2
#: The quality aimed at (lower is better; 18 shows blocks in dark scenes,
#: 10 no longer looks better).  The bitrate only limits pictures that would
#: need more than it allows.
QUALITY = 14
#: The rate control assumes this many pictures a second, whatever comes, so
#: one picture may take a thirtieth of the bitrate.
PICTURES = 30

_NONE = 2 ** 64 - 1
_PLAYING, _NULL = 4, 1
_ERROR_OR_EOS = 3

_COMMON = "ref-frames=1 b-frames=0 key-int-max=1024"
#: Tried in turn: what the graphics hardware offers differs widely.
ENCODERS = [
    f"vah264enc rate-control=qvbr qpi={QUALITY} bitrate={{kbits}} {_COMMON}",
    f"vah264enc rate-control=vbr min-qp=16 bitrate={{kbits}} {_COMMON}",
    f"vah264enc rate-control=cbr min-qp=16 bitrate={{kbits}} {_COMMON}",
    f"vah264lpenc rate-control=qvbr qpi={QUALITY} bitrate={{kbits}} {_COMMON}",
    f"vah264lpenc rate-control=vbr min-qp=16 bitrate={{kbits}} {_COMMON}",
    f"vah264lpenc rate-control=cbr min-qp=16 bitrate={{kbits}} {_COMMON}",
    f"vah264lpenc rate-control=cqp qpi={{qp}} qpp={{qp}} {_COMMON}",
    f"vah264enc rate-control=cqp qpi={{qp}} qpp={{qp}} {_COMMON}",
]
_NV12 = "video/x-raw(memory:VAMemory),format=NV12"
_H264 = ("video/x-h264,stream-format=byte-stream,alignment=au,"
         "profile=high")
_SINK = "sync=false async=false enable-last-sample=false"


def quantizer(kbits: int) -> int:
    """For encoders without a bitrate: 20 at 24 Mbit/s, 5 more each time it
    halves."""
    qp, limit = 20, 24000
    while kbits < limit and qp < 40:
        qp, limit = qp + 5, limit / 2
    return qp


def _function(library, name: str, result, *arguments):
    found = getattr(library, name)
    found.restype, found.argtypes = result, list(arguments)
    return found


class Gst:
    """The few GStreamer calls needed."""

    def __init__(self) -> None:
        core = ctypes.CDLL("libgstreamer-1.0.so.0")
        app = ctypes.CDLL("libgstapp-1.0.so.0")
        video = ctypes.CDLL("libgstvideo-1.0.so.0")
        ptr, text, size = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        num, big = ctypes.c_int, ctypes.c_uint64
        _function(core, "gst_init", None, ptr, ptr)(None, None)
        self._parse = _function(core, "gst_parse_launch", ptr, text, ptr)
        self._child = _function(core, "gst_bin_get_by_name", ptr, ptr, text)
        self.state = _function(core, "gst_element_set_state", num, ptr, num)
        self._bus = _function(core, "gst_element_get_bus", ptr, ptr)
        self._pop = _function(core, "gst_bus_timed_pop_filtered", ptr, ptr,
                              big, num)
        self.unref = _function(core, "gst_mini_object_unref", None, ptr)
        self.release = _function(core, "gst_object_unref", None, ptr)
        self._buffer = _function(core, "gst_sample_get_buffer", ptr, ptr)
        self._size = _function(core, "gst_buffer_get_size", size, ptr)
        self._extract = _function(core, "gst_buffer_extract", size, ptr, size,
                                  ptr, size)
        self.set = _function(core, "gst_util_set_object_arg", None, ptr, text,
                             text)
        self._send = _function(core, "gst_element_send_event", num, ptr, ptr)
        self._key = _function(video,
                              "gst_video_event_new_upstream_force_key_unit",
                              ptr, big, num, ctypes.c_uint)
        self._pull = _function(app, "gst_app_sink_try_pull_sample", ptr, ptr,
                               big)
        self.push = _function(app, "gst_app_src_push_sample", num, ptr, ptr)

    def pipeline(self, description: str) -> int:
        made = self._parse(description.encode(), None)
        if not made:
            raise RuntimeError("no such pipeline")
        return made

    def child(self, pipeline: int, name: str) -> int:
        return self._child(pipeline, name.encode())

    def bus(self, pipeline: int) -> int:
        return self._bus(pipeline)

    def ended(self, bus: int) -> bool:
        """Whether an error or the end of the stream was reported."""
        message = self._pop(bus, 0, _ERROR_OR_EOS)
        if message:
            self.unref(message)
        return bool(message)

    def pull(self, sink: int, seconds: float) -> int | None:
        return self._pull(sink, int(seconds * 1e9))

    def take(self, sample: int) -> bytes:
        """The bytes of *sample*, which is given back."""
        buffer = self._buffer(sample)
        size = self._size(buffer)
        data = ctypes.create_string_buffer(size)
        self._extract(buffer, 0, data, size)
        self.unref(sample)
        return data.raw

    def ask_key(self, sink: int) -> None:
        self._send(sink, self._key(_NONE, 1, 1))


def is_key(unit: bytes) -> bool:
    """Whether the access unit holds an IDR picture."""
    at = unit.find(b"\0\0\1")
    while 0 <= at < len(unit) - 3:
        kind = unit[at + 3] & 31
        if kind == 5:
            return True
        if kind == 1:
            return False
        at = unit.find(b"\0\0\1", at + 3)
    return False


def working_encoder(gst: Gst, kbits: int) -> str:
    """The first of ENCODERS that really makes a picture here."""
    for template in ENCODERS:
        described = template.format(kbits=kbits, qp=quantizer(kbits))
        try:
            pipeline = gst.pipeline(
                "videotestsrc num-buffers=2 ! video/x-raw,width=640,"
                "height=480,framerate=30/1 ! vapostproc ! "
                f"{_NV12} ! {described} ! {_H264} ! appsink name=out {_SINK}")
        except RuntimeError:
            continue
        sink, bus = gst.child(pipeline, "out"), gst.bus(pipeline)
        found = None
        if gst.state(pipeline, _PLAYING):
            deadline = time.monotonic() + 2
            while not found and time.monotonic() < deadline:
                found = gst.pull(sink, 0.05)
                if not found and gst.ended(bus):
                    break
        if found:
            gst.unref(found)
        gst.state(pipeline, _NULL)
        for item in (sink, bus, pipeline):
            gst.release(item)
        if found:
            return template
    return ""


class Commands:
    """What was asked on stdin, read in a thread of its own."""

    def __init__(self, kbits: int) -> None:
        self._changed = threading.Condition()
        self._wanted = True                 # the first picture, unasked
        self._key = False
        self._kbits, self._shown_kbits = kbits, kbits
        self.closed = False

    def read(self, fd: int) -> None:
        held = b""
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                data = b""
            with self._changed:
                if not data:
                    self.closed = True
                    self._changed.notify_all()
                    return
                held += data
                while len(held) >= 5:
                    letter, number = held[:1], struct.unpack(">I", held[1:5])[0]
                    held = held[5:]
                    if letter == b"n":
                        self._wanted = True
                    elif letter == b"k":
                        self._key = True
                    elif letter == b"b":
                        self._kbits = max(300, min(200000, number))
                self._changed.notify_all()

    def wait(self) -> bool:
        """Until a picture is wanted; False when it is time to end."""
        with self._changed:
            while not self._wanted and not self.closed:
                self._changed.wait()
            return not self.closed

    def key(self) -> bool:
        return self._key

    def begin(self) -> tuple[bool, int]:
        """A picture is made now: whether it must be a key picture, and the
        new bitrate or 0."""
        with self._changed:
            key, self._key, self._wanted = self._key, False, False
            kbits = 0
            if self._kbits != self._shown_kbits:
                kbits = self._shown_kbits = self._kbits
            return key, kbits


def run(source: str, kbits: int) -> int:
    gst = Gst()
    template = working_encoder(gst, kbits)
    if not template:
        return 3
    described = template.format(kbits=kbits, qp=quantizer(kbits))
    described = described.replace(" ", " name=encoder ", 1)
    pipeline = gst.pipeline(
        f"{source} ! vapostproc ! {_NV12},colorimetry=bt709 ! "
        f"appsink name=screen max-buffers=1 drop=true {_SINK} "
        f"appsrc name=in is-live=true format=time ! {described} ! {_H264} ! "
        f"appsink name=out {_SINK}")
    screen, into, out, encoder = (gst.child(pipeline, name) for name in
                                  ("screen", "in", "out", "encoder"))
    bus = gst.bus(pipeline)
    commands = Commands(kbits)
    threading.Thread(target=commands.read, args=(0,), daemon=True).start()
    if not gst.state(pipeline, _PLAYING):
        return 4
    output = os.fdopen(1, "wb", buffering=0)
    last, sharpen = None, 0
    recent: list[tuple[float, int]] = []        # sizes of the last second
    looked = 0.0
    while commands.wait():
        fresh = gst.pull(screen, STILL if sharpen or commands.key() else IDLE)
        if fresh:
            if last:
                gst.unref(last)
            last = fresh
        if not fresh or time.monotonic() - looked > 1:
            looked = time.monotonic()           # also empties the bus
            if gst.ended(bus):
                return 5
        if not fresh and (last is None or not (sharpen or commands.key())):
            continue                            # nothing new to show
        key, new_kbits = commands.begin()
        if new_kbits:
            kbits = new_kbits
            if "bitrate=" in template:
                gst.set(encoder, b"bitrate", str(kbits).encode())
            else:
                qp = str(quantizer(kbits)).encode()
                gst.set(encoder, b"qpi", qp)
                gst.set(encoder, b"qpp", qp)
        if key:
            gst.ask_key(out)
        if gst.push(into, last) != 0:
            return 6
        made = gst.pull(out, 2)
        if not made:
            return 7
        unit = gst.take(made)
        now = time.monotonic()
        recent = [(t, n) for t, n in recent if now - t < 1] + [(now, len(unit))]
        if fresh:
            much = sum(n for _, n in recent) * 8 > kbits * 1000 * 0.4
            sharpen = SHARPEN_MUCH if much else SHARPEN_LITTLE
        elif sharpen:
            sharpen -= 1
        output.write(struct.pack(">IB", len(unit), is_key(unit)))
        view = memoryview(unit)
        while view:
            view = view[output.write(view):]
    return 0


if __name__ == "__main__":
    try:
        status = run(sys.argv[1], int(sys.argv[2]))
    except (OSError, RuntimeError, AttributeError, ValueError, IndexError):
        status = 2
    sys.stdout = None
    os._exit(status)        # the driver's own threads must not hold us up
