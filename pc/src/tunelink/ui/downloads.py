"""Downloads in progress, one per song."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.media.service import MediaFolder, MediaService
from tunelink.media.ytdlp import Cancelled

from .tasks import Tasks


class Downloads(QObject):
    changed = Signal(str)  # track id
    finished = Signal(object)  # Track
    failed = Signal(object, object)  # Track, and the error, or None if the person cancelled it

    def __init__(self, store: Store, media: MediaFolder, service: MediaService, tasks: Tasks):
        super().__init__()
        self._store, self._media, self._service, self._tasks = store, media, service, tasks
        self._active: dict[str, tuple[threading.Event, int | None]] = {}

    def progress(self, track_id: str) -> int | None:
        """Percent done, -1 while that is unknown, or None if it isn't being downloaded."""
        active = self._active.get(track_id)
        return None if active is None else -1 if active[1] is None else active[1]

    def start(self, track: Track) -> bool:
        """False if there is nothing to do: it is here, on its way, or not from YouTube."""
        if track.id in self._active or self._media.find(track.id) or not track.video_id:
            return False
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
            self.changed.emit(track.id)
            if error is None:
                self.finished.emit(track)
            else:
                self.failed.emit(track, None if isinstance(error, Cancelled) else error)

        self._tasks.run(
            lambda report: self._service.download(track, report, cancel),
            lambda _: finish(None),
            finish,
            progress,
        )
        return True

    def cancel(self, track_id: str) -> None:
        if active := self._active.get(track_id):
            active[0].set()

    def cancel_all(self) -> None:
        for cancel, _ in self._active.values():
            cancel.set()

    def wait(self) -> None:
        self._tasks.wait()
