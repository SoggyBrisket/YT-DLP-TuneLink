"""Hands the pictures to TuneLink's player as a video from this computer.

The video is as long as the song but isn't stored anywhere: every picture has the same number of
bytes, so it is known where each one would be, and it is only drawn once the player gets there. They are
not compressed. That would take more work than all the drawing, and they never leave this computer."""

from __future__ import annotations

import re
import secrets
import socket
import struct
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Protocol


class Film(Protocol):
    size: tuple[int, int]
    fps: int
    frames: int

    def picture(self, n: int) -> bytes:
        """Four bytes for each point: blue, green, red and 255. Raises OSError once nobody wants it."""


def bytes_of(film: Film) -> int:
    return film.size[0] * film.size[1] * 4


def _box(name: bytes, *parts: bytes) -> bytes:
    data = b"".join(parts)
    return struct.pack(">I", 8 + len(data)) + name + data


def _ints(*values: int) -> bytes:
    return struct.pack(f">{len(values)}I", *values)


def head(film: Film) -> bytes:
    """What stands before the pictures in a QuickTime file."""
    (wide, high), frames, fps, one = film.size, film.frames, film.fps, bytes_of(film)
    same = _ints(1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30)  # neither turned nor stretched
    kind = _box(
        b"BGRA", bytes(6), struct.pack(">H", 1), bytes(16), struct.pack(">HH", wide, high),
        _ints(72 << 16, 72 << 16, 0), struct.pack(">H", 1), bytes(32), struct.pack(">Hh", 32, -1),
    )  # fmt: skip
    first = _box(b"ftyp", b"qt  ", _ints(0), b"qt  ")

    def moov(start: int) -> bytes:
        table = _box(
            b"stbl",
            _box(b"stsd", _ints(0, 1), kind),
            _box(b"stts", _ints(0, 1, frames, 1)),
            _box(b"stsc", _ints(0, 1, 1, frames, 1)),
            _box(b"stsz", _ints(0, one, frames)),
            _box(b"co64", _ints(0, 1), struct.pack(">Q", start)),
        )
        here = _box(b"dinf", _box(b"dref", _ints(0, 1), _box(b"url ", _ints(1))))
        media = _box(
            b"mdia",
            _box(b"mdhd", _ints(0, 0, 0, fps, frames, 0)),
            _box(b"hdlr", _ints(0), b"mhlrvide", bytes(13)),
            _box(b"minf", _box(b"vmhd", _ints(1, 0, 0)), here, table),
        )
        track = _box(b"tkhd", _ints(7, 0, 0, 1, 0, frames, 0, 0, 0, 0), same,
                     _ints(wide << 16, high << 16))  # fmt: skip
        movie = _box(b"mvhd", _ints(0, 0, 0, fps, frames, 1 << 16, 0x01000000, 0, 0), same,
                     bytes(24), _ints(2))  # fmt: skip
        return _box(b"moov", movie, _box(b"trak", track, media))

    start = len(first) + len(moov(0)) + 16
    data = struct.pack(">I4sQ", 1, b"mdat", 16 + frames * one)
    return first + moov(start) + data


class Server:
    """Only this computer reaches it, and only who knows the address."""

    def __init__(self, dropped: Callable[[], None] = lambda: None) -> None:
        self._name, self._make = "", None
        self._film: Film | None = None
        self._dropped = dropped
        self._open: set[socket.socket] = set()
        self._lock = threading.Lock()
        mine = self

        class Answer(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                mine._answer(self)

            def log_message(self, *_) -> None:
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        self._http.daemon_threads = True
        self._http.handle_error = lambda *_: None  # the player went to another place
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def show(self, make: Callable[[str], Film | None]) -> str:
        """The address of a new film. `make` gets that and gives the film, once a player comes."""
        self.clear()
        with self._lock:
            self._name, self._make = secrets.token_urlsafe(16), make
            return self._address(self._name)

    def _address(self, name: str) -> str:
        return f"http://127.0.0.1:{self._http.server_port}/{name}"

    @property
    def is_watched(self) -> bool:
        return bool(self._open)

    def clear(self) -> None:
        with self._lock:
            self._name, self._make, self._film = "", None, None
        for s in list(self._open):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _answer(self, to: BaseHTTPRequestHandler) -> None:
        name, make = self._name, self._make
        if not name or to.path != f"/{name}":
            to.send_error(404)
            return
        asked = re.fullmatch(r"bytes=(\d+)-(\d*)", to.headers.get("Range") or "bytes=0-")
        first = int(asked[1]) if asked else 0
        self._open.add(to.connection)
        try:
            film = self._film
            if first == 0 or film is None:  # a player that starts, maybe with other settings
                film = make(self._address(name))
                with self._lock:
                    if film is None or name != self._name:
                        to.send_error(404)
                        return
                    self._film = film
            self._send(to, film, first, asked and asked[2])
        except OSError:
            pass  # the player went to another place, or shows something else now
        finally:
            self._open.discard(to.connection)
            if name == self._name and not self._open:
                self._dropped()

    def _send(self, to: BaseHTTPRequestHandler, film: Film, first: int, last: str | None) -> None:
        before, one = head(film), bytes_of(film)
        size = len(before) + film.frames * one
        if first >= size:
            to.send_error(416)
            return
        end = min(int(last) + 1 if last else size, size)
        to.send_response(206)
        to.send_header("Content-Type", "video/quicktime")
        to.send_header("Accept-Ranges", "bytes")
        to.send_header("Content-Range", f"bytes {first}-{end - 1}/{size}")
        to.send_header("Content-Length", str(end - first))
        to.send_header("Connection", "close")
        to.end_headers()
        # Or the system would take pictures long before the player needs them.
        to.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        while first < end:
            if first < len(before):
                data = before[first:end]
            else:
                n, skip = divmod(first - len(before), one)
                data = memoryview(film.picture(n))[skip : skip + end - first]
            to.wfile.write(data)
            first += len(data)
