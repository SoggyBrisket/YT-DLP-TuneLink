"""Loads a video from the internet piece by piece, and hands it to TuneLink's player on this computer.
A piece is only fetched once the player gets there. Everything stays in memory and is forgotten."""

from __future__ import annotations

import io
import re
import secrets
import socket
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

PIECE = 1 << 20
KEPT = 6  # pieces. The index is at the front, and the place may be between two pieces
TRIES = 3
TIMEOUT = (10, 20)


class Refused(OSError):
    """YouTube doesn't hand it out any more, which asking again won't change."""


class Pieces(io.RawIOBase):
    """A file on the internet, of which only the pieces that are read are fetched."""

    def __init__(self, url: str, headers: dict[str, str], stopped: threading.Event):
        self._url, self._headers, self._stopped = url, headers, stopped
        self._session = requests.Session()
        self._session.trust_env = True
        self._kept: OrderedDict[int, bytes] = OrderedDict()
        self._lock = threading.Lock()
        self._at = 0
        self.size = 0
        self._piece(0)

    def _piece(self, n: int) -> bytes:
        with self._lock:  # the player opens a second connection when it goes to another place
            return self._get(n)

    def _get(self, n: int) -> bytes:
        if n in self._kept:
            self._kept.move_to_end(n)
            return self._kept[n]
        first = n * PIECE
        headers = self._headers | {"Range": f"bytes={first}-{first + PIECE - 1}"}
        for left in reversed(range(TRIES)):
            if self._stopped.is_set():
                raise OSError("stopped")
            try:
                with self._session.get(self._url, headers=headers, timeout=TIMEOUT) as answer:
                    if answer.status_code in (403, 404, 410):
                        raise Refused(f"HTTP {answer.status_code}")
                    if answer.status_code != 206:
                        raise OSError(f"HTTP {answer.status_code}")
                    data = answer.content
                    self.size = int(answer.headers["Content-Range"].rpartition("/")[2])
                break
            except Refused:
                raise
            except (OSError, ValueError, KeyError):  # requests' errors are OSErrors too
                if not left or self._stopped.wait(1):
                    raise
        if len(data) != min(PIECE, self.size - first):
            raise OSError("a piece is too short")
        self._kept[n] = data
        while len(self._kept) > KEPT:
            self._kept.popitem(last=False)
        return data

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = 0) -> int:
        self._at = offset + (0, self._at, self.size)[whence]
        return self._at

    def read(self, size: int = -1) -> bytes:
        if self._at >= self.size:
            return b""
        data = self.part(self._at)[: size if size >= 0 else None]
        self._at += len(data)
        return data

    def part(self, at: int) -> bytes:
        """What is there of the piece that this byte is in."""
        n, skip = divmod(at, PIECE)
        return self._piece(n)[skip:]


class Server:
    """Only this computer reaches it, and only who knows the address of the video."""

    def __init__(self) -> None:
        self._now: tuple[str, Pieces, threading.Event] | None = None
        self._open: set[socket.socket] = set()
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

    def show(self, video: Pieces, stopped: threading.Event) -> str:
        """The address of this video. The one before it ends."""
        self.clear()
        name = secrets.token_urlsafe(16)
        self._now = (f"/{name}", video, stopped)
        return f"http://127.0.0.1:{self._http.server_port}/{name}"

    def clear(self) -> None:
        now, self._now = self._now, None
        if now:
            now[2].set()
        for s in list(self._open):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _answer(self, to: BaseHTTPRequestHandler) -> None:
        now = self._now
        if now is None or to.path != now[0]:
            to.send_error(404)
            return
        _, video, stopped = now
        asked = re.fullmatch(r"bytes=(\d+)-(\d*)", to.headers.get("Range") or "bytes=0-")
        first = int(asked[1]) if asked else video.size
        if first >= video.size:
            to.send_error(416)
            return
        last = min(int(asked[2] or video.size), video.size - 1)
        to.send_response(206)
        to.send_header("Content-Type", "video/mp4")
        to.send_header("Accept-Ranges", "bytes")
        to.send_header("Content-Range", f"bytes {first}-{last}/{video.size}")
        to.send_header("Content-Length", str(last - first + 1))
        to.send_header("Connection", "close")
        to.end_headers()
        # Or Windows and Linux would take several MB at once, long before the player needs them.
        to.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 256 << 10)
        self._open.add(to.connection)
        try:
            while first <= last and not stopped.is_set():
                data = video.part(first)[: last - first + 1]
                to.wfile.write(data)
                first += len(data)
        except OSError:
            pass  # the player went to another place, or the internet is gone and the cover comes back
        finally:
            self._open.discard(to.connection)
