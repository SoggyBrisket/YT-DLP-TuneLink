"""Gives every song in the library its cover, details and lyrics, slowly and in the background."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable

from tunelink.core.model import Track
from tunelink.core.store import Store

from .covers import CoverFolder
from .finder import ALL, COVER, DETAILS, LYRICS, Finder, Found, can_look_up

log = logging.getLogger(__name__)

LRCLIB = "lrclib"  # name of the setting
LOOK_AGAIN_MS = 30 * 24 * 3600 * 1000  # lyrics can be added later
FIRST_SECONDS = 10.0
PAUSE_SECONDS = 3.0  # between songs, so that a large library isn't a flood of questions
TRY_AGAIN_SECONDS = 3600.0  # for one song that gave no clear answer
ASK_AGAIN_SECONDS = 60.0  # for the song that the person looks at
OFFLINE_SECONDS, MAX_OFFLINE_SECONDS = 60.0, 3600.0
OFFLINE_AFTER = 3  # songs in a row


class Extras:
    def __init__(self, store: Store, covers: CoverFolder, finder: Finder | None = None):
        """Without a finder nothing is looked up, and only paired devices bring covers."""
        self.on_found: Callable[[str], None] = lambda track_id: None  # on any thread
        self.covers = covers
        self._store, self._finder = store, finder
        self._asked: deque[Track] = deque()
        self._failed: dict[str, float] = {}
        self._tried: dict[str, float] = {}
        self._finding: set[str] = set()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopped = False
        self._idle = self._changed = False
        self._thread: threading.Thread | None = None

    # --- one song -------------------------------------------------------------------

    @property
    def uses_lrclib(self) -> bool:
        return self._store.setting(LRCLIB) is not False

    def set_lrclib(self, on: bool) -> None:
        self._store.set_setting(LRCLIB, on)
        if on:  # songs without lyrics so far may have some there
            self._store.forget_looked(LYRICS)
            self._wake.set()

    def needs(self, track: Track, looked: set[tuple[str, str]] | None = None) -> set[str]:
        """What it lacks and is worth looking for."""
        if self._finder is None or not can_look_up(track):
            return set()
        if looked is None:
            looked = self._store.looked(LOOK_AGAIN_MS)
        need = {what for what in ALL if (track.id, what) not in looked}
        if track.album and track.year:
            need.discard(DETAILS)
        if COVER in need and self.covers.find(track.id):
            need.discard(COVER)
        if LYRICS in need and (mine := self._store.lyrics(track.id)) and mine.timed:
            need.discard(LYRICS)
        return need

    def is_finding(self, track_id: str) -> bool:
        with self._lock:
            return track_id in self._finding or any(t.id == track_id for t in self._asked)

    def fetch(self, track: Track) -> bool:
        """Look up and keep what the song lacks. Takes seconds. False: try again some time."""
        need = self.needs(track)
        if not need:
            return True
        with self._lock:
            if track.id in self._finding:
                return True
            self._finding.add(track.id)
        try:
            found = self._finder.find(track, need, self.uses_lrclib)
            if self._stopped:
                return True
            self.keep(found)
        finally:
            self._tried[track.id] = time.monotonic()
            with self._lock:
                self._finding.discard(track.id)
            if not self._stopped:
                self.on_found(track.id)
        return found.looked >= need

    def keep(self, found: Found) -> None:
        id = found.track.id
        self._store.amend_track(found.track)
        if found.cover:
            self.covers.adopt(id, found.cover)
        if found.lyrics and (found.lyrics.timed or self._store.lyrics(id) is None):
            self._store.set_lyrics(id, found.lyrics)
        self._store.set_looked(id, found.looked)

    # --- all songs ------------------------------------------------------------------

    def start(self) -> None:
        if self._finder and self._thread is None:
            self._store.look_for_times()
            self._thread = threading.Thread(target=self._run, name="extras", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()

    def join(self, seconds: float = 2) -> None:
        if self._thread:
            self._thread.join(seconds)

    def ask(self, track: Track) -> None:
        """This one next: the person is looking at it."""
        # Its page asks again whenever something changed, so also after a search without an answer.
        if time.monotonic() - self._tried.get(track.id, -ASK_AGAIN_SECONDS) < ASK_AGAIN_SECONDS:
            return
        if not self.needs(track):
            return
        with self._lock:
            if all(t.id != track.id for t in self._asked):
                self._asked.appendleft(track)
        self._wake.set()

    def look_again(self) -> None:
        """The library may have new songs. Doesn't shorten the pause between two of them."""
        self._changed = True
        if self._idle:
            self._wake.set()

    def _lacking(self) -> deque[Track]:
        looked = self._store.looked(LOOK_AGAIN_MS)
        here = {f.track_id for f in self._store.files()}
        now = time.monotonic()
        songs = [
            t
            for t in self._store.tracks()
            if now >= self._failed.get(t.id, 0) and self.needs(t, looked)
        ]
        return deque(sorted(songs, key=lambda t: t.id not in here))  # downloaded ones first

    def _run(self) -> None:
        todo: deque[Track] = deque()
        problems, offline, pause = 0, OFFLINE_SECONDS, FIRST_SECONDS
        while True:
            woken = self._wake.wait(pause)
            self._wake.clear()
            self._idle = False
            if self._stopped:
                return
            if woken or self._changed:
                self._changed = False
                todo.clear()  # so that the list is made again
            try:
                with self._lock:
                    track = self._asked.popleft() if self._asked else None
                if track is None:
                    if woken and problems >= OFFLINE_AFTER:
                        continue  # only what the person looks at is tried before the pause ends
                    todo = todo or self._lacking()
                    track = todo.popleft() if todo else None
                if track is None:
                    pause, self._idle = TRY_AGAIN_SECONDS, True
                    if self._changed:  # just before it was idle
                        self._wake.set()
                    continue
                if self.fetch(track):
                    problems, offline, pause = 0, OFFLINE_SECONDS, PAUSE_SECONDS
                    continue
            except Exception:
                if self._stopped:
                    return
                log.exception("looking for a cover or lyrics failed")
            self._failed[track.id] = time.monotonic() + TRY_AGAIN_SECONDS
            problems += 1
            pause = PAUSE_SECONDS
            if problems >= OFFLINE_AFTER:
                pause, offline = offline, min(offline * 2, MAX_OFFLINE_SECONDS)
