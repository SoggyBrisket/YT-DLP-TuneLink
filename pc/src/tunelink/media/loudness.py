"""How loud songs are, so that the player can play them all about equally loud.

A song is measured once (EBU R 128, as radio and YouTube do it) and never changed. The results stay
in a small file. The phone's twin is play/Loudness.kt.
"""

from __future__ import annotations

import io
import json
import logging
import math
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .ytdlp import Cancelled

log = logging.getLogger(__name__)

TARGET = -16.0  # LUFS. Most music is louder, so it is turned down and nothing gets distorted
MOST_BOOST = 12.0  # dB, or the noise of a nearly silent song would be all that is heard
SILENCE = -60.0  # LUFS. Nothing is known about a song without any sound


@dataclass(frozen=True)
class Loudness:
    lufs: float
    peak: float  # the loudest sample, 1.0 is full scale

    @property
    def gain(self) -> float:
        """What to multiply the sound with."""
        if self.lufs <= SILENCE:
            return 1.0
        return 10 ** (min(TARGET - self.lufs, MOST_BOOST) / 20)


# For a song that isn't measured yet: most of today's music is about as loud as this. Better a
# little too quiet for a moment than much too loud.
TYPICAL = Loudness(-10.0, 1.0)


def measure(data: bytes, stop: threading.Event | None = None) -> Loudness:
    """Of a whole music file. Takes about half a second for a song."""
    import av  # here, because loading it takes a while
    from av.filter import Graph

    last: dict[str, str] = {}
    with av.open(io.BytesIO(data)) as file:
        stream = file.streams.audio[0]
        graph = Graph()
        source = graph.add_abuffer(template=stream)
        # dualmono: a song with one channel comes out of both speakers.
        meter = graph.add("ebur128", "metadata=1:peak=sample:dualmono=1")
        sink = graph.add("abuffersink")
        source.link_to(meter)
        meter.link_to(sink)
        graph.configure()

        def drain() -> None:
            nonlocal last
            while True:
                try:
                    last = graph.pull().metadata or last
                except (av.BlockingIOError, av.EOFError):
                    return

        for frame in file.decode(stream):
            if stop and stop.is_set():
                raise Cancelled
            graph.push(frame)
            drain()
        graph.push(None)
        drain()
    found = Loudness(float(last["lavfi.r128.I"]), float(last["lavfi.r128.sample_peak"]))
    if not (math.isfinite(found.lufs) and math.isfinite(found.peak)):
        raise ValueError("no loudness")
    return found


class LoudnessBook:
    """What was measured so far. Measures one song at a time, on a thread of its own."""

    def __init__(self, path: Path):
        self.on_found: Callable[[str], None] = lambda track_id: (
            None
        )  # on that thread, don't wait there
        self._path = path
        self._lock = threading.Lock()
        self._known: dict[str, Loudness] = {}
        self._asked: set[str] = set()  # also those that can't be measured, until the next start
        self._stopped = threading.Event()
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="loudness")
        self._load()

    def find(self, track_id: str) -> Loudness | None:
        with self._lock:
            return self._known.get(track_id)

    def needs(self, track_id: str) -> bool:
        with self._lock:
            return track_id not in self._known and track_id not in self._asked

    def ask(self, track_id: str, read: Callable[[], bytes]) -> None:
        """Measure it, unless that was done. `read` gets the whole file, on another thread."""
        with self._lock:
            if self._stopped.is_set() or track_id in self._known or track_id in self._asked:
                return
            self._asked.add(track_id)
            self._worker.submit(self._measure, track_id, read)

    def stop(self) -> None:
        """on_found isn't called any more after this."""
        with self._lock:
            self._stopped.set()
        self._worker.shutdown(wait=False, cancel_futures=True)

    def _measure(self, track_id: str, read: Callable[[], bytes]) -> None:
        try:
            found = measure(read(), self._stopped)
        except Cancelled:
            return
        except Exception as e:  # a damaged file can fail in many ways, and plays as it is
            log.warning("the loudness of a song can't be measured: %s", type(e).__name__)
            return
        try:
            with self._path.open("a", encoding="utf-8") as f:
                f.write(json.dumps([track_id, found.lufs, found.peak]) + "\n")
        except OSError:
            log.warning("could not write down how loud a song is", exc_info=True)
        with self._lock:
            self._known[track_id] = found
            if not self._stopped.is_set():
                self.on_found(track_id)

    def _load(self) -> None:
        try:
            lines = self._path.read_text("utf-8").splitlines()
        except (OSError, ValueError):
            return
        for line in lines:
            try:
                id, lufs, peak = json.loads(line)
                self._known[str(id)] = Loudness(float(lufs), float(peak))
            except (ValueError, TypeError):
                pass  # the app was ended while it wrote this line
