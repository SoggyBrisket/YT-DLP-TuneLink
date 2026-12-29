"""The one thing a transport must provide: a reliable, ordered, two-way byte stream.

Bluetooth RFCOMM on each platform implements this. Tests use a local socket pair.
"""

from __future__ import annotations

import socket
from typing import Protocol


class StreamClosed(Exception):
    pass


class ByteStream(Protocol):
    def read_exactly(self, n: int) -> bytes:
        """Block until n bytes arrive. Raise StreamClosed if the link ends first."""

    def write(self, data: bytes) -> None:
        """Block until the data is accepted. Raise StreamClosed if the link has ended."""

    def set_timeout(self, seconds: float | None) -> None:
        """Limit how long a read may block. A timeout raises StreamClosed."""

    def close(self) -> None:
        """End the link and wake any blocked reader. Safe to call twice, from any thread."""


class SocketStream:
    def __init__(self, sock: socket.socket):
        self._sock = sock

    def read_exactly(self, n: int) -> bytes:
        parts = bytearray()
        while len(parts) < n:
            try:
                chunk = self._sock.recv(n - len(parts))
            except OSError as e:
                raise StreamClosed(str(e)) from e
            if not chunk:
                raise StreamClosed("the other device closed the link")
            parts += chunk
        return bytes(parts)

    def write(self, data: bytes) -> None:
        try:
            self._sock.sendall(data)
        except OSError as e:
            raise StreamClosed(str(e)) from e

    def set_timeout(self, seconds: float | None) -> None:
        self._sock.settimeout(seconds)

    def close(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()
