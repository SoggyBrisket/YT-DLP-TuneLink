"""A ByteStream over a connected RFCOMM socket."""

from __future__ import annotations

import select
import socket
import threading
import time

from tunelink.link.stream import StreamClosed

# Whether closing a socket wakes a thread blocked on it depends on the driver, so never block
# for longer than this without looking.
SLICE_SECONDS = 0.25
WRITE_BYTES = 8 * 1024


class RfcommStream:
    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._timeout: float | None = None
        self._closed = threading.Event()
        sock.setblocking(False)

    def read_exactly(self, n: int) -> bytes:
        deadline = self._deadline()
        parts = bytearray()
        while len(parts) < n:
            self._wait(True, deadline)
            try:
                chunk = self._sock.recv(n - len(parts))
            except BlockingIOError:
                continue
            except OSError as e:
                raise StreamClosed(str(e)) from e
            if not chunk:
                raise StreamClosed("the other device closed the link")
            parts += chunk
        return bytes(parts)

    def write(self, data: bytes) -> None:
        rest = memoryview(data)
        while rest:
            # The limit applies to each step, so a slow link is fine but a stuck one is not.
            self._wait(False, self._deadline())
            try:
                rest = rest[self._sock.send(rest[:WRITE_BYTES]) :]
            except BlockingIOError:
                continue
            except OSError as e:
                raise StreamClosed(str(e)) from e

    def set_timeout(self, seconds: float | None) -> None:
        self._timeout = seconds

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()

    def _deadline(self) -> float | None:
        return None if self._timeout is None else time.monotonic() + self._timeout

    def _wait(self, reading: bool, deadline: float | None) -> None:
        while not self._closed.is_set():
            left = SLICE_SECONDS if deadline is None else deadline - time.monotonic()
            if left <= 0:
                raise StreamClosed("the other device stopped answering")
            mine = [self._sock]
            try:
                ready = select.select(
                    mine if reading else [], [] if reading else mine, [], min(left, SLICE_SECONDS)
                )
            except (OSError, ValueError) as e:  # ValueError: closed by another thread
                raise StreamClosed("the link was closed") from e
            if ready[0] or ready[1]:
                return
        raise StreamClosed("the link was closed")
