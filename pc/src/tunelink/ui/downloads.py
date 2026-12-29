"""Downloads in progress, one per song, and the queue of those that were asked for together.

YouTube refuses guests who ask for some 300 songs in an hour, so the queue takes one at a time and
rests in between, as yt-dlp's wiki advises. It never uses the person's account, and stops when
YouTube refuses. Songs that were asked for alone don't wait for it."""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, QTimer, Signal

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.media.service import MediaFolder, MediaService
from tunelink.media.ytdlp import Cancelled

from .tasks import Tasks

REST_MS = (5000, 8000)
MAX_FAILED = 5  # in a row, after which the queue stops


@dataclass(frozen=True)
class Batch:
    """Songs that were asked for together."""

    total: int
    done: int = 0
    failed: tuple[Track, ...] = ()
    ended: str | None = None  # how it went, once it is over


class Downloads(QObject):
    changed = Signal(str)  # track id
    joined = Signal()  # a song from the queue came into the library, because its turn has come
    batch_changed = Signal()
    finished = Signal(object)  # Track
    failed = Signal(object, object)  # Track, and the error, or None if the person cancelled it

    def __init__(self, store: Store, media: MediaFolder, service: MediaService, tasks: Tasks):
        super().__init__()
        self._store, self._media, self._service, self._tasks = store, media, service, tasks
        self._active: dict[str, tuple[threading.Event, int | None]] = {}
        self.batch: Batch | None = None
        self._waiting: dict[str, Track] = {}
        self._current: str | None = None  # the song from the queue that is being downloaded
        self._failed_in_a_row = 0
        self._rest = QTimer(self)
        self._rest.setSingleShot(True)
        self._rest.timeout.connect(self._next)

    def progress(self, track_id: str) -> int | None:
        """Percent done, -1 while that is unknown, or None if it isn't being downloaded."""
        active = self._active.get(track_id)
        if track_id in self._waiting:
            return -1
        return None if active is None else -1 if active[1] is None else active[1]

    def is_running(self, track_id: str) -> bool:
        return track_id in self._active

    def is_waiting(self, track_id: str) -> bool:
        return track_id in self._waiting

    def _is_needed(self, track: Track) -> bool:
        return bool(
            track.video_id and track.id not in self._active and not self._media.find(track.id)
        )

    def start(self, track: Track) -> bool:
        """False if there is nothing to do: it is here, on its way, or not from YouTube."""
        if not self._is_needed(track):
            return False
        if self._waiting.pop(track.id, None):  # it is wanted now, so it leaves the queue
            self._count(total=-1)
        self._store.add_track(track)
        cancel = threading.Event()
        many = track.id == self._current
        self._active[track.id] = (cancel, None)
        self.changed.emit(track.id)

        def progress(done: int, total: int | None) -> None:
            if track.id in self._active:
                self._active[track.id] = (cancel, min(100, done * 100 // total) if total else None)
                self.changed.emit(track.id)

        def finish(error: Exception | None) -> None:
            self._active.pop(track.id, None)
            cancelled = isinstance(error, Cancelled)
            if track.id == self._current:
                self._take_down(track, error, cancelled)
            self.changed.emit(track.id)
            if error is None:
                self.finished.emit(track)
            else:
                self.failed.emit(track, None if cancelled else error)

        self._tasks.run(
            lambda report: self._service.download(track, report, cancel, many=many),
            lambda _: finish(None),
            finish,
            progress,
        )
        return True

    # --- many together --------------------------------------------------------------

    def start_all(self, tracks: list[Track]) -> int:
        """Puts them in the queue, and says how many there was something to do for. They join the
        library when their turn comes."""
        new = {t.id: t for t in tracks if t.id not in self._waiting and self._is_needed(t)}
        if not new:
            return 0
        if self.batch is None or self.batch.ended:
            self.batch = Batch(0)
            self._failed_in_a_row = 0
        self._waiting |= new
        self._count(total=len(new))
        self.changed.emit("")
        if self._current is None and not self._rest.isActive():
            self._next()
        return len(new)

    def stop_all(self) -> None:
        """Ends the queue. What it has finished stays."""
        if self.batch and not self.batch.ended:
            self._end(f"Stopped. {self._done_text()}")

    def forget_batch(self) -> None:
        """The person has seen how it went."""
        if self.batch and self.batch.ended:
            self.batch = None
            self.batch_changed.emit()

    def was_in_batch(self, track: Track) -> bool:
        """Whether its failure is told with the others at the end."""
        return bool(self.batch and track in self.batch.failed)

    def _count(self, total: int = 0, done: int = 0, failed: tuple[Track, ...] = ()) -> None:
        b = self.batch
        self.batch = replace(
            b, total=b.total + total, done=b.done + done, failed=(*b.failed, *failed)
        )
        self.batch_changed.emit()

    def _next(self) -> None:
        while self._waiting:
            track = self._waiting.pop(next(iter(self._waiting)))
            self._current = track.id
            if self.start(track):
                self.joined.emit()
                return
            self._current = None  # it came here in another way meanwhile
            self._count(total=-1)
        if self.batch and not self.batch.ended:
            self._end(self._done_text())

    def _take_down(self, track: Track, error: Exception | None, cancelled: bool) -> None:
        """How the queue's song went."""
        self._current = None
        if self.batch is None or self.batch.ended:
            return
        if error is None:
            self._failed_in_a_row = 0
            self._count(done=1)
        elif cancelled:
            self._count(total=-1)
        else:
            self._failed_in_a_row += 1
            self._count(failed=(track,))
            if getattr(error, "refused", False):
                self._end(f"Stopped. {error} {self._done_text()}")
                return
            if self._failed_in_a_row == MAX_FAILED:
                self._end(
                    f"Stopped after {MAX_FAILED} songs in a row that couldn't be downloaded:"
                    f" {error}. {self._done_text()}"
                )
                return
        if self._waiting:
            self._rest.start(random.randint(*REST_MS))
        else:
            self._next()

    def _done_text(self) -> str:
        b = self.batch
        text = f"{b.done:,} of {b.total:,} songs downloaded."
        if b.failed:
            names = ", ".join(f"“{t.title}”" for t in b.failed[:3])
            more = f" and {len(b.failed) - 3} more" if len(b.failed) > 3 else ""
            text += f" These didn't work: {names}{more}."
        return text

    def _end(self, text: str) -> None:
        self._rest.stop()
        self._waiting.clear()
        self.batch = replace(self.batch, ended=text) if self.batch.total else None
        if self._current:
            self._active[self._current][0].set()
            self._current = None
        self.batch_changed.emit()
        self.changed.emit("")

    def cancel(self, track_id: str) -> None:
        if self._waiting.pop(track_id, None):
            self._count(total=-1)
            self.changed.emit(track_id)
            if not self._waiting and self._current is None:
                self._rest.stop()
                self._next()
        if active := self._active.get(track_id):
            active[0].set()

    def cancel_all(self) -> None:
        self._rest.stop()
        self._waiting.clear()
        self.batch = None
        for cancel, _ in self._active.values():
            cancel.set()

    def wait(self) -> None:
        self._tasks.wait()
