"""Loads a video from the internet piece by piece, and hands it to TuneLink's player on this computer.
A piece is only fetched once the player gets there. It stays in memory and is forgotten, unless
keep.py takes it down."""

from __future__ import annotations

import contextlib
import io
import re
import secrets
import socket
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin

import requests

PIECE = 1 << 20
KEPT = 6  # pieces. The index is at the front, and the place may be between two pieces
TRIES = 3
TIMEOUT = (10, 20)
KEPT_TAGS = (
    "#EXTM3U", "#EXTINF", "#EXT-X-VERSION", "#EXT-X-TARGETDURATION", "#EXT-X-ENDLIST",
    "#EXT-X-PLAYLIST-TYPE", "#EXT-X-MEDIA-SEQUENCE", "#EXT-X-DISCONTINUITY",
)  # fmt: skip


class Refused(OSError):
    """YouTube doesn't hand it out any more, which asking again won't change."""


class TooMany(Refused):
    """YouTube wants fewer questions."""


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
        self.taken = lambda n, data: None  # hears of each piece that is fetched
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
                    if answer.status_code == 429:
                        raise TooMany("HTTP 429")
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
        self.taken(n, data)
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


class Parts:
    """A video as a list of short parts (HLS). Each is fetched when the player gets there."""

    def __init__(self, url: str, headers: dict[str, str], stopped: threading.Event):
        self._headers, self._stopped = headers, stopped
        self._session = requests.Session()
        self._kept: OrderedDict[str, bytes] = OrderedDict()
        self._lock = threading.Lock()
        self.taken = lambda name, data: None
        self.files: dict[str, tuple[str, str]] = {}  # by our names: the address and which bytes
        self.list = self._read(url, self._fetch(url, "").decode("utf-8", "replace"))
        self.names = list(self.files)
        if not self.names:
            raise OSError("an empty list")

    def _read(self, base: str, text: str) -> str:
        """The list, with our names in place of the addresses."""
        lines, span, end = [], "", 0
        for line in map(str.strip, text.splitlines()):
            if line.startswith(("#EXT-X-STREAM-INF", "#EXT-X-KEY")) and "METHOD=NONE" not in line:
                raise OSError("a list of another kind")
            if found := re.match(r"#EXT-X-MAP:.*URI=\"([^\"]+)\"", line):
                part = re.search(r"BYTERANGE=\"(\d+)@(\d+)\"", line)
                which = f"{part[2]}-{int(part[2]) + int(part[1]) - 1}" if part else ""
                lines.append(
                    f'#EXT-X-MAP:URI="{self._name(urljoin(base, found[1]), which, "mp4")}"'
                )
            elif found := re.match(r"#EXT-X-BYTERANGE:(\d+)(?:@(\d+))?", line):
                first = int(found[2]) if found[2] else end
                end = first + int(found[1])
                span = f"{first}-{end - 1}"
            elif line and not line.startswith("#"):
                fragments = any(x.startswith("#EXT-X-MAP") for x in lines)
                kind = "m4s" if fragments else "ts"
                lines.append(self._name(urljoin(base, line), span, kind))
                span = ""
            elif line.startswith(KEPT_TAGS):
                lines.append(line)
        return "\n".join(lines) + "\n"

    def _name(self, url: str, span: str, kind: str) -> str:
        name = f"{len(self.files)}.{kind}"
        self.files[name] = (url, span)
        return name

    def _fetch(self, url: str, span: str) -> bytes:
        headers = self._headers | ({"Range": f"bytes={span}"} if span else {})
        for left in reversed(range(TRIES)):
            if self._stopped.is_set():
                raise OSError("stopped")
            try:
                with self._session.get(url, headers=headers, timeout=TIMEOUT) as answer:
                    if answer.status_code == 429:
                        raise TooMany("HTTP 429")
                    if answer.status_code in (403, 404, 410):
                        raise Refused(f"HTTP {answer.status_code}")
                    answer.raise_for_status()
                    return answer.content
            except Refused:
                raise
            except OSError:
                if not left or self._stopped.wait(1):
                    raise
        raise OSError("not reached")

    def get(self, name: str) -> bytes:
        with self._lock:
            if name not in self._kept:
                self._kept[name] = self._fetch(*self.files[name])
                self.taken(name, self._kept[name])
                while len(self._kept) > KEPT:
                    self._kept.popitem(last=False)
            return self._kept[name]

    def check(self) -> None:
        """Whether YouTube gives the parts too, not only the list."""
        self.get(self.names[0])


class Joined:
    """All parts as one file that is read once from its start."""

    def __init__(self, parts: Parts):
        self._parts, self._left, self._data = parts, iter(parts.names), b""

    def read(self, size: int = -1) -> bytes:
        while not self._data:
            name = next(self._left, None)
            if name is None:
                return b""
            self._data = self._parts.get(name)
        size = len(self._data) if size < 0 else size
        data, self._data = self._data[:size], self._data[size:]
        return data


class Server:
    """Only this computer reaches it, and only who knows the address of the video."""

    def __init__(self) -> None:
        self._now: tuple[str, Pieces | Parts, threading.Event] | None = None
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

    def show(self, video: Pieces | Parts, stopped: threading.Event) -> str:
        """The address of this video. The one before it ends."""
        self.clear()
        name = secrets.token_urlsafe(16)
        self._now = (f"/{name}", video, stopped)
        end = "/index.m3u8" if isinstance(video, Parts) else ""
        return f"http://127.0.0.1:{self._http.server_port}/{name}{end}"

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
        if now and isinstance(now[1], Parts):
            self._answer_part(to, now[0], now[1])
            return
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

    def _answer_part(self, to: BaseHTTPRequestHandler, base: str, video: Parts) -> None:
        name = to.path.removeprefix(f"{base}/")
        try:
            if name == "index.m3u8":
                data, kind = video.list.encode(), "application/vnd.apple.mpegurl"
            elif name in video.files:
                data, kind = video.get(name), "video/mp2t" if name.endswith("ts") else "video/mp4"
            else:
                to.send_error(404)
                return
        except OSError:
            to.send_error(502)
            return
        to.send_response(200)
        to.send_header("Content-Type", kind)
        to.send_header("Content-Length", str(len(data)))
        to.send_header("Connection", "close")
        to.end_headers()
        with contextlib.suppress(OSError):
            to.wfile.write(data)
