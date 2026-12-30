"""Downloads in progress, and the queue that every song waits in before YouTube is asked for it.

YouTube refuses guests who ask for some 300 songs in an hour, so the queue takes one at a time and
rests in between, as yt-dlp's wiki advises. It stops when YouTube refuses, and pauses when the
person's account was used enough for this hour. Songs that are played don't come through here."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, QTimer, Signal

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.media.account import SignInExpired
from tunelink.media.fetch import Resting
from tunelink.media.service import MediaFolder, MediaService
from tunelink.media.ytdlp import Cancelled

from .tasks import Tasks

REST_MS = (5000, 8000)
LOOK_MS = 5000  # how often a paused queue looks at the clock and the person's choice
MAX_FAILED = 5  # in a row, after which the queue stops


@dataclass(frozen=True)
class Batch:
    """Songs that were asked for together."""

    total: int
    done: int = 0
    failed: tuple[Track, ...] = ()
    ended: str | None = None  # how it went, once it is over
    is_small: bool = False  # only songs picked by hand, so nobody needs to hear that it went well
    paused_until: float | None = None  # time.time()
    sign_in: bool = False  # signing in would help with some that failed

    def __str__(self) -> str:
        if self.ended:
            return self.ended
        if self.paused_until:
            at = time.strftime("%H:%M", time.localtime(self.paused_until))
            return (
                f"{self.so_far} It goes on by itself at {at}, so that your account isn't used"
                " too much."
            )
        now = min(self.done + len(self.failed) + 1, self.total)
        return f"Downloading song {now:,} of {self.total:,}"

    @property
    def so_far(self) -> str:
        return f"{self.done:,} of {self.total:,} song{'s' * (self.total != 1)} downloaded."


class Downloads(QObject):
    changed = Signal(str)  # track id
    joined = Signal()  # a song from the queue came into the library, because its turn has come
    batch_changed = Signal()
    paused = Signal(object)  # the Track that has to wait
    ended = Signal()  # the batch has, and didn't vanish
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
        self._most = 0  # the person's choice when the queue paused

    @property
    def is_asking(self) -> bool:
        """The queue asks YouTube for one song after the other. Any thread may ask."""
        b = self.batch
        return bool(b and not b.ended and not b.paused_until)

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

    def _has_copy(self, track: Track) -> bool:
        """It was played, so YouTube isn't asked for it again."""
        copy = self._service.played.find(track.id)
        return bool(copy and not copy.error and not copy.cancel.is_set())

    def start(self, track: Track) -> bool:
        """Right now: for a song from the queue, or one that was just played. False if there is
        nothing to do: it is here, on its way, or not from YouTube."""
        if not self._is_needed(track):
            return False
        if self._waiting.pop(track.id, None):  # it is wanted now, so it leaves the queue
            self._count(total=-1)
        self._store.add_track(track)
        cancel = threading.Event()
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
                if isinstance(error, Resting):
                    self._pause(track, error.seconds)
                    return
                self._take_down(track, error, cancelled)
            self.changed.emit(track.id)
            if error is None:
                self.finished.emit(track)
            else:
                self.failed.emit(track, None if cancelled else error)

        self._tasks.run(
            lambda report: self._service.download(track, report, cancel),
            lambda _: finish(None),
            finish,
            progress,
        )
        return True

    # --- the queue ------------------------------------------------------------------

    def start_all(self, tracks: list[Track], first: bool = False) -> int:
        """Puts them in the queue, and says how many there was something to do for. They join the
        library when their turn comes. `first`: picked by hand, so they go before a long list and
        join the library now."""
        needed = {t.id: t for t in tracks if self._is_needed(t)}
        ready = [t for t in needed.values() if self._has_copy(t)]
        for track in ready:
            self.start(track)
        new = {id: t for id, t in needed.items()
               if id not in self._waiting and id not in self._active}  # fmt: skip
        if first:
            for track in new.values():
                self._store.add_track(track)
            asked = {t.id: t for t in tracks if t.id in self._waiting} | new
            self._waiting = asked | self._waiting
        else:
            self._waiting |= new
        if new:
            if self.batch is None or self.batch.ended:
                self.batch = Batch(0, is_small=first)
                self._failed_in_a_row = 0
            elif not first:
                self.batch = replace(self.batch, is_small=False)
            self._count(total=len(new))
            self.changed.emit("")
            self._next()
        return len(new) + len(ready)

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
        if self._current or self._rest.isActive():
            return
        if self._waiting and self.batch.paused_until:
            left = self.batch.paused_until - time.time()
            if left > 0 and self._service.fetcher.most <= self._most:
                self._rest.start(min(LOOK_MS, int(left * 1000) + 1))
                return
            self.batch = replace(self.batch, paused_until=None)
            self.batch_changed.emit()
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

    def _take_a_rest(self) -> None:
        """Also after the last one, because the person may ask for another right away."""
        self._rest.start(random.randint(*REST_MS))

    def _pause(self, track: Track, seconds: float) -> None:
        """The account may not be used for this song yet."""
        self._current = None
        self._waiting = {track.id: track} | self._waiting
        self._most = self._service.fetcher.most
        self.batch = replace(self.batch, paused_until=time.time() + seconds)
        self._next()
        self.batch_changed.emit()
        self.changed.emit(track.id)
        self.paused.emit(track)

    def _take_down(self, track: Track, error: Exception | None, cancelled: bool) -> None:
        """How the queue's song went."""
        self._current = None
        self._take_a_rest()
        if error is None:
            self._failed_in_a_row = 0
            self._count(done=1)
        elif cancelled:
            self._count(total=-1)
        else:
            self._failed_in_a_row += 1
            if getattr(error, "sign_in", False):
                self.batch = replace(self.batch, sign_in=True)
            self._count(failed=(track,))
            if getattr(error, "refused", False) or isinstance(error, SignInExpired):
                self._end(f"Stopped. {error} {self.batch.so_far}")
                return
            if self._failed_in_a_row == MAX_FAILED:
                self._end(
                    f"Stopped after {MAX_FAILED} songs in a row that couldn't be downloaded:"
                    f" {str(error).rstrip('.')}. {self._done_text()}"
                )
                return
        if not self._waiting:
            self._end(self._done_text())

    def _done_text(self) -> str:
        b = self.batch
        text = b.so_far
        if b.failed:
            names = ", ".join(f"“{t.title}”" for t in b.failed[:3])
            more = f" and {len(b.failed) - 3} more" if len(b.failed) > 3 else ""
            text += f" These didn't work: {names}{more}."
            if b.sign_in:
                text += " YouTube wants a sign-in for some songs."
        return text

    def _end(self, text: str) -> None:
        b = self.batch
        if b.paused_until:
            self._rest.stop()
        self._waiting.clear()
        # The person hears of a single song's failure anyway.
        is_told = b.total == 0 or (b.is_small and (not b.failed or b.total == 1))
        self.batch = None if is_told else replace(b, ended=text, paused_until=None)
        if self._current:
            self._active[self._current][0].set()
            self._current = None
            self._take_a_rest()
        self.batch_changed.emit()
        self.changed.emit("")
        if self.batch:
            self.ended.emit()

    def cancel(self, track_id: str) -> None:
        if self._waiting.pop(track_id, None):
            self._count(total=-1)
            self.changed.emit(track_id)
            if not self._waiting and self._current is None:
                self._end(self._done_text())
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
