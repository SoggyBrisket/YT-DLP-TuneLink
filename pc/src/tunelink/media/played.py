"""Songs that are played without being saved.

A song plays while it is still arriving. Its copy stays here for a while, so that hearing it again
or saving it doesn't ask YouTube a second time. The last ones are kept, also after a restart. They
are not in the library, no paired device sees them, and nothing here touches the saved songs.

At most one song is fetched at a time for playing. One that nobody waits for any more is stopped.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from tunelink.core.model import Track

from .ytdlp import Cancelled, Progress, Waits

log = logging.getLogger(__name__)

KEEP = 15  # unless the person chose another number
KEEP_CHOICE = (5, 100)  # in steps of KEEP_STEP. The same as in PlayedSongs.kt
KEEP_STEP = 5
START_BYTES = 192 * 1024  # about 12 seconds of music. With as much, it starts to play
_LOOK_SECONDS = 0.1  # how often to look whether the file has grown

# track, an empty folder, progress, cancel, waits. Writes "audio.<type>" there from its start to its
# end, and tells its full size only if that is certain.
Fetch = Callable[[Track, Path, Progress, threading.Event, Waits], Path]


def checked_keep(value: object) -> int:
    """A number that can be chosen, whatever was stored."""
    if type(value) is not int:
        return KEEP
    return min(max(value, KEEP_CHOICE[0]), KEEP_CHOICE[1])


class Copy:
    """One song: on its way, here, or failed."""

    def __init__(self, track: Track, folder: Path, path: Path | None = None):
        self.track, self.folder, self.path = track, folder, path
        self.done = path is not None
        self.size = path.stat().st_size if path else None
        self.error: Exception | None = None
        self.arrived = 0
        self.wanted_at = time.monotonic()
        self.held_until: float | None = None  # YouTube gives nothing before that
        self.changed = threading.Condition()
        self.cancel = threading.Event()
        self.savers = 0  # who wait for it to save it, so it isn't stopped or thrown away

    @property
    def is_arriving(self) -> bool:
        return not self.done and self.error is None

    @property
    def can_play(self) -> bool:
        if self.error or self.path is None:
            return False
        return self.done or (self.size is not None and self.arrived >= min(START_BYTES, self.size))

    @property
    def held_for(self) -> float:
        """Seconds until YouTube starts to give the song, as far as it has told."""
        return max(0.0, (self.held_until or 0) - time.monotonic())

    def wait(self, on_progress: Progress | None, cancel: threading.Event | None) -> None:
        """Until it is all here."""
        while not self.done:
            if cancel and cancel.is_set():
                raise Cancelled
            if self.error:
                raise self.error
            if on_progress:
                on_progress(self.arrived, self.size)
            with self.changed:
                self.changed.wait(0.2)

    def update(self, **values: object) -> None:
        with self.changed:
            for name, value in values.items():
                setattr(self, name, value)
            self.changed.notify_all()


class Reading:
    """An open copy. Reading waits for what hasn't arrived yet."""

    def __init__(self, copy: Copy):
        self.copy, self.size = copy, copy.size
        self._file = copy.path.open("rb")
        self._lock = threading.Lock()
        self._closed = False

    @property
    def is_complete(self) -> bool:
        return self.copy.done

    @property
    def error(self) -> str | None:
        """Why the rest of it will never come."""
        return str(self.copy.error) if self.copy.error else None

    def read(self, offset: int, length: int) -> bytes:
        """Up to length bytes, or b"" at the end, after close() or when no more will come."""
        length = min(length, self.size - offset)
        if length <= 0:
            return b""
        while True:
            ended = not self.copy.is_arriving  # before looking, or its last piece could be missed
            with self._lock:
                if self._closed:
                    return b""
                self._file.seek(offset)
                data = self._file.read(length)
            if data or ended:
                return data
            with self.copy.changed:
                self.copy.changed.wait(_LOOK_SECONDS)

    def available(self, offset: int) -> int:
        """Bytes that can still be read from offset on, or 0 if none will ever come."""
        with self._lock:
            if self._closed:
                return 0
            here = self.size if self.copy.is_arriving else os.fstat(self._file.fileno()).st_size
            return max(0, min(here, self.size) - offset)

    def close(self) -> None:
        """Wakes a waiting read. Never waits for the network."""
        with self._lock:
            self._closed = True
            self._file.close()
        with self.copy.changed:
            self.copy.changed.notify_all()


class PlayedSongs:
    def __init__(self, root: Path, fetch: Fetch):
        # A copy can be played now, is complete, failed, or YouTube holds it back for a while. Its
        # track id, on any thread.
        self.on_change: Callable[[str], None] = lambda track_id: None
        self._root, self._fetch = root, fetch
        self._keep = KEEP
        self._lock = threading.RLock()
        self._turn = threading.Condition(self._lock)
        self._copies: dict[str, Copy] = {}  # the one played last at the end
        self._ending: set[Copy] = set()  # stopped, but not over yet. Nobody gets these any more
        self._wanted: set[str] = set()  # what plays now, and what comes next
        self._threads: set[threading.Thread] = set()
        self._stopped = False
        self._load()

    def find(self, track_id: str) -> Copy | None:
        with self._lock:
            return self._copies.get(track_id)

    def tracks(self) -> list[Track]:
        """The songs that are here, the one played last first."""
        with self._lock:
            return [c.track for c in reversed(self._copies.values()) if c.done]

    def get(self, track: Track) -> Copy:
        """Its copy. Fetches the song unless it is here or on its way."""
        with self._lock:
            copy = self._copies.get(track.id)
            if copy and not copy.error:
                return copy
            self._copies.pop(track.id, None)
            self._wanted.add(track.id)
            self._root.mkdir(parents=True, exist_ok=True)
            copy = Copy(track, Path(tempfile.mkdtemp(dir=self._root)))
            self._copies[track.id] = copy
            thread = threading.Thread(target=self._run, args=(copy,), name="play", daemon=True)
            self._threads.add(thread)
            thread.start()
            return copy

    def only(self, wanted: set[str]) -> None:
        """What plays now and next. Anything else that is on its way is stopped."""
        with self._lock:
            self._wanted = set(wanted)
            for id, copy in list(self._copies.items()):
                if copy.is_arriving and id not in wanted and not copy.savers:
                    # Off the list at once, so that someone who comes back doesn't get this one.
                    del self._copies[id]
                    self._ending.add(copy)
                    copy.cancel.set()

    def heard(self, track_id: str) -> None:
        """It has started to play."""
        with self._lock:
            if track_id in self._copies and next(reversed(self._copies)) != track_id:
                self._copies[track_id] = self._copies.pop(track_id)
                self._save()

    def copy_to(
        self,
        track_id: str,
        folder: Path,
        on_progress: Progress | None = None,
        cancel: threading.Event | None = None,
    ) -> Path | None:
        """Puts another copy into the folder, once it is all here. None if there is none."""
        with self._lock:
            copy = self._copies.get(track_id)
            if copy is None or copy.error or copy.cancel.is_set():
                return None
            copy.savers += 1
        try:
            copy.wait(on_progress, cancel)
            return Path(shutil.copyfile(copy.path, folder / copy.path.name))
        except FileNotFoundError:
            log.warning("a played song has gone from the disk")
            return None
        finally:
            with self._lock:
                copy.savers -= 1
                self.only(self._wanted)
                self._trim()

    def bytes(self) -> int:
        with self._lock:
            return sum(c.size or 0 for c in self._copies.values() if c.done)

    @property
    def keep(self) -> int:
        """How many stay."""
        return self._keep

    @keep.setter
    def keep(self, songs: int) -> None:
        with self._lock:
            self._keep = songs
            self._trim()

    def clear(self) -> None:
        """All but what plays now and next."""
        with self._lock:
            self._trim(keep=0)

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            for copy in self._copies.values():
                copy.cancel.set()
            self._turn.notify_all()

    def join(self, seconds: float = 5) -> None:
        end = time.monotonic() + seconds
        for thread in list(self._threads):
            thread.join(max(0, end - time.monotonic()))

    # --- fetching -------------------------------------------------------------------

    def _run(self, copy: Copy) -> None:
        try:
            self._wait_for_turn(copy)
            if (waited := time.monotonic() - copy.wanted_at) >= 0.5:
                log.info("a song waited %.1f s for the one before it", waited)
            path = self._fetch(
                copy.track,
                copy.folder,
                lambda *n: self._progress(copy, *n),
                copy.cancel,
                lambda seconds: self._held(copy, seconds),
            )
            size = path.stat().st_size
            with self._lock:
                if self._copies.setdefault(copy.track.id, copy) is not copy:
                    raise Cancelled  # it was stopped too late, and is being fetched again
                copy.update(path=path, done=True, size=size, arrived=size)
                self._trim()
                self._save()
        except Exception as e:
            cancelled = isinstance(e, Cancelled) or copy.cancel.is_set()
            if not cancelled:
                log.warning("a song could not be fetched for playing: %s", e)
            copy.update(error=Cancelled() if cancelled else e)
            with self._lock:
                if cancelled and self._copies.get(copy.track.id) is copy:
                    del self._copies[copy.track.id]
            _delete(copy)
            if cancelled:
                return
        finally:
            with self._lock:
                self._ending.discard(copy)
                self._threads.discard(threading.current_thread())
                self._turn.notify_all()
        self._tell(copy)

    def _wait_for_turn(self, copy: Copy) -> None:
        """One after the other. A copy that is being saved counts as a download instead."""
        with self._turn:
            while True:
                if copy.cancel.is_set() or self._stopped:
                    raise Cancelled
                before = list(self._copies.values())
                before = before[: before.index(copy)] if copy in before else []
                if not self._ending and not any(c.is_arriving and not c.savers for c in before):
                    return
                self._turn.wait(0.2)

    def _held(self, copy: Copy, seconds: float) -> None:
        copy.update(held_until=time.monotonic() + seconds)
        self._tell(copy)

    def _progress(self, copy: Copy, done: int, total: int | None) -> None:
        could = copy.can_play
        path = next(copy.folder.glob("audio.*"), None)
        copy.update(arrived=done, size=total, path=path)
        if copy.can_play and not could:
            self._tell(copy)

    def _tell(self, copy: Copy) -> None:
        if not self._stopped:
            self.on_change(copy.track.id)

    # --- what stays -----------------------------------------------------------------

    def _trim(self, keep: int | None = None) -> None:
        keep = self._keep if keep is None else keep
        here = [id for id, c in self._copies.items() if c.done]
        free = [id for id in here if id not in self._wanted and not self._copies[id].savers]
        for id in free[: max(0, len(here) - keep)]:
            _delete(self._copies.pop(id))
        self._save()

    @property
    def _index(self) -> Path:
        return self._root / "played.json"

    def _save(self) -> None:
        songs = [
            {"id": c.track.id, **c.track.to_fields(), "path": f"{c.folder.name}/{c.path.name}"}
            for c in self._copies.values()
            if c.done
        ]
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            new = self._index.with_suffix(".new")
            new.write_text(json.dumps(songs), "utf-8")
            os.replace(new, self._index)
        except OSError:
            log.warning("could not write down which songs were played", exc_info=True)

    def _load(self) -> None:
        """What an earlier run kept. Everything else in the folder is left over from it."""
        try:
            for s in json.loads(self._index.read_text("utf-8")):
                path = self._root / s["path"]
                if path.is_file():
                    self._copies[s["id"]] = Copy(Track.from_fields(s["id"], s), path.parent, path)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError):
            log.warning("the list of played songs can't be read", exc_info=True)
        kept = {c.folder.name for c in self._copies.values()}
        for folder in self._root.glob("*/"):
            if folder.name not in kept:
                shutil.rmtree(folder, ignore_errors=True)


def _delete(copy: Copy) -> None:
    # Windows refuses while the file is open. The next start of the app deletes it then.
    shutil.rmtree(copy.folder, ignore_errors=True)
