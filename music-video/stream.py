"""Plays a video from the internet piece by piece. YouTube gives picture and sound as two files. Here
both are read a small piece at a time, only as far as they are needed soon, and handed to Qt's player
as one. Everything stays in memory, and is forgotten once it has been played."""

from __future__ import annotations

import io
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable

import av
import requests
from PySide6.QtCore import QIODevice, QObject, Signal

log = logging.getLogger(__name__)

PIECE = 1 << 20
KEPT = 6  # pieces of each file. Its index is at the front, and its place may be between two pieces
AHEAD = 6 << 20  # bytes that wait for the player: about ten seconds or more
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
        self._at = 0
        self.size = 0
        self._piece(0)

    def _piece(self, n: int) -> bytes:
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
        n, skip = divmod(self._at, PIECE)
        data = self._piece(n)[skip : skip + size if size >= 0 else None]
        self._at += len(data)
        return data


class Stream(QIODevice):
    """What Qt's player reads: picture and sound from one moment on, joined."""

    began = Signal(int)  # the moment it really starts with, in ms: where a whole picture is
    failed = Signal(bool)  # whether YouTube refused

    def __init__(
        self, urls: list[str], headers: dict[str, str], start_ms: int, parent: QObject | None = None
    ):
        super().__init__(parent)
        self._urls, self._headers, self._start = urls, headers, start_ms
        self._stopped = threading.Event()
        self._change = threading.Condition()
        self._ready = bytearray()
        self._over = False
        self.open(QIODevice.OpenModeFlag.ReadOnly)
        threading.Thread(target=self._run, daemon=True).start()

    # --- the player's side ----------------------------------------------------------

    def isSequential(self) -> bool:
        return True

    def bytesAvailable(self) -> int:
        with self._change:
            more = 0 if self._over or self._stopped.is_set() else 1
            return len(self._ready) + super().bytesAvailable() + more

    def readData(self, most: int) -> bytes:
        """Waits for what hasn't arrived yet. It is Qt's own thread that waits."""
        with self._change:
            while not self._ready and not self._over and not self._stopped.is_set():
                self._change.wait(0.5)
            if self._stopped.is_set():
                return b""
            data = bytes(self._ready[:most])
            del self._ready[:most]
            self._change.notify_all()
            return data

    def atEnd(self) -> bool:
        return self.bytesAvailable() == 0

    def writeData(self, _data: bytes) -> int:
        return -1

    def end(self) -> None:
        """Wakes everything that waits. Call it before the player lets go of this."""
        self._stopped.set()
        with self._change:
            self._change.notify_all()

    # --- what brings the pieces -----------------------------------------------------

    def _run(self) -> None:
        refused = None
        try:
            self._join()
        except Refused:
            refused = True
        except Exception as e:  # noqa: BLE001 - PyAV has errors of its own for what is damaged
            log.warning("the video broke off: %s", type(e).__name__)
            refused = False
        with self._change:
            self._over = True
            self._change.notify_all()
        if refused is not None and not self._stopped.is_set():
            self._tell(self.failed, refused)

    def _tell(self, signal: Signal, value: int | bool) -> None:
        try:
            signal.emit(value)
        except RuntimeError:  # the window was closed meanwhile
            pass

    def _join(self) -> None:
        problems: list[OSError] = []
        inputs = []
        for url in self._urls:
            inputs.append(av.open(_Watched(Pieces(url, self._headers, self._stopped), problems)))
        try:
            self._copy(inputs)
        except Exception:
            if problems:
                raise problems[0] from None
            raise
        finally:
            for i in inputs:
                i.close()
        if problems:
            raise problems[0]

    def _copy(self, inputs: list) -> None:
        streams = [inputs[0].streams.video[0], inputs[-1].streams.audio[0]]
        start = self._start * 1000  # in microseconds, as PyAV counts
        if start:
            inputs[0].seek(start)
        apart = len(inputs) > 1
        pictures = inputs[0].demux(streams[:1] if apart else streams)
        first = next(p for p in pictures if p.dts is not None and p.stream.type == "video")
        began = max(0.0, float(first.pts * first.time_base))
        if apart and began:
            inputs[1].seek(int(began * 1_000_000))
        self._tell(self.began, round(began * 1000))
        sources = [pictures, inputs[1].demux(streams[1])] if apart else [pictures]
        # Clusters are what the player gets at once, so short ones let it start soon.
        options = {"cluster_time_limit": "500", "live": "1"}
        with av.open(_Sink(self._give), "w", format="matroska", options=options) as out:
            made = {
                s.index if not apart else s.type: out.add_stream_from_template(s) for s in streams
            }
            for packet in _by_time(sources, first):
                if self._stopped.is_set():
                    return
                base = packet.time_base
                shift = round(began / base)
                packet.pts, packet.dts = packet.pts - shift, packet.dts - shift
                if packet.stream.type == "audio" and packet.pts < 0:
                    continue
                packet.stream = made[packet.stream.type if apart else packet.stream.index]
                out.mux(packet)

    def _give(self, data: bytes) -> None:
        with self._change:
            while len(self._ready) > AHEAD and not self._stopped.is_set():
                self._change.wait(0.5)
            if not self._stopped.is_set():
                self._ready += data
                self._change.notify_all()


class _Watched:
    """PyAV hides why reading failed, so this remembers it, and the file seems to end there."""

    def __init__(self, file: Pieces, problems: list[OSError]):
        self._file, self._problems = file, problems
        self.seek, self.tell = file.seek, file.tell

    def read(self, size: int) -> bytes:
        try:
            return self._file.read(size)
        except OSError as e:
            self._problems.append(e)
            return b""


class _Sink:
    def __init__(self, give: Callable[[bytes], None]):
        self._give = give

    def write(self, data: bytes) -> int:
        self._give(bytes(data))
        return len(data)


def _by_time(sources: list, first):
    """The packets of all files, in the order in which they are needed."""

    def usable(source):
        return next((p for p in source if p.dts is not None and p.pts is not None), None)

    waiting = [first, *(usable(s) for s in sources[1:])]
    while any(waiting):
        n = min(
            (n for n, p in enumerate(waiting) if p),
            key=lambda n: waiting[n].dts * waiting[n].time_base,
        )
        yield waiting[n]
        waiting[n] = usable(sources[n])
