"""Just enough OBEX to send one file to a phone, the way "Send via Bluetooth" does.

Android has a receiver for this built in, so the speed can be measured without our phone app.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from tunelink.link.stream import ByteStream, StreamClosed

OBJECT_PUSH = uuid.UUID("00001105-0000-1000-8000-00805f9b34fb")
CONNECT, DISCONNECT, PUT, PUT_FINAL, ABORT = 0x80, 0x81, 0x02, 0x82, 0xFF
CONTINUE, OK = 0x90, 0xA0
NAME, TYPE, BODY, END_OF_BODY, LENGTH = 0x01, 0x42, 0x48, 0x49, 0xC3
OUR_MAX_PACKET = 0xFFFF


class Refused(Exception):
    """The phone, or the person holding it, said no."""


@dataclass(frozen=True)
class Measured:
    bytes: int
    seconds: float
    complete: bool

    @property
    def bits_per_second(self) -> float:
        return self.bytes * 8 / self.seconds


def _header(code: int, value: bytes) -> bytes:
    return bytes([code]) + (len(value) + 3).to_bytes(2, "big") + value


def _ask(stream: ByteStream, code: int, body: bytes) -> tuple[int, bytes]:
    stream.write(bytes([code]) + (len(body) + 3).to_bytes(2, "big") + body)
    head = stream.read_exactly(3)
    size = int.from_bytes(head[1:], "big")
    if size < 3:
        raise StreamClosed("the phone sent something that is not OBEX")
    return head[0], stream.read_exactly(size - 3)


def send_test_file(
    stream: ByteStream,
    size: int,
    limit_seconds: float,
    accepted: Callable[[], None] = lambda: None,
    clock: Callable[[], float] = time.monotonic,
) -> Measured:
    """Send size bytes of filler. Stops early, and tells the phone so, after limit_seconds.

    The clock starts when the phone answers the first packet: that is when the person tapped
    Accept. The bytes of that packet are not counted.
    """
    code, body = _ask(stream, CONNECT, bytes([0x10, 0]) + OUR_MAX_PACKET.to_bytes(2, "big"))
    if code != OK or len(body) < 4:
        raise Refused("the phone did not accept the connection")
    max_packet = int.from_bytes(body[2:4], "big")
    if max_packet < 255:  # the smallest OBEX allows
        raise StreamClosed("the phone sent something that is not OBEX")

    line = b"TuneLink Bluetooth speed test. You can delete this file.\r\n"
    filler = line * (max_packet // len(line) + 1)
    name = "tunelink-speed-test.txt\0".encode("utf-16-be")
    opening = (
        _header(NAME, name)
        + _header(TYPE, b"text/plain\0")
        + bytes([LENGTH])
        + size.to_bytes(4, "big")
    )
    first = min(size - 1, 64)
    code, _ = _ask(stream, PUT, opening + _header(BODY, filler[:first]))
    if code != CONTINUE:
        raise Refused("the file was declined on the phone")
    accepted()

    start, sent = clock(), first
    while sent < size:
        if clock() - start >= limit_seconds:
            measured = Measured(sent - first, clock() - start, complete=False)
            _ask(stream, ABORT, b"")
            return measured
        chunk = filler[: min(size - sent, max_packet - 6)]
        last = sent + len(chunk) == size
        code, _ = _ask(
            stream, PUT_FINAL if last else PUT, _header(END_OF_BODY if last else BODY, chunk)
        )
        if code != (OK if last else CONTINUE):
            raise Refused("the phone stopped the transfer")
        sent += len(chunk)
    measured = Measured(sent - first, clock() - start, complete=True)
    try:
        _ask(stream, DISCONNECT, b"")
    except StreamClosed:
        pass  # some phones hang up first
    return measured
