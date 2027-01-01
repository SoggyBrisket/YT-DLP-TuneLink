"""Plays songs: the queue, smart shuffle, repeat, and songs that are still on their way here.

A song that someone picks can take a while to come. Until then the one that plays goes on, with its
queue, and the pick waits with a queue of its own (`_coming`), which takes over once it can start.
If nothing plays, a saved song fills the silence (`filling`).
"""

from __future__ import annotations

import logging
import random
import time
from array import array
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import (
    QAudioBuffer,
    QAudioBufferOutput,
    QAudioFormat,
    QMediaPlayer,
)

from tunelink.core import score
from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media.loudness import TYPICAL, LoudnessBook
from tunelink.media.played import PlayedSongs, Reading
from tunelink.media.service import SUFFIX_BY_MIME, MediaFolder

from .devices_stream import RemoteAudio, RemoteDevice
from .sound_output import Output

log = logging.getLogger(__name__)

RESTART_AFTER_MS = 3000  # "previous" starts the song again once it has played this long
MAX_HISTORY = 200
# In a playlist or album the next song is got ready as soon as this one is all here. After a song
# from a search it waits until this one has played so long, or half of it: people try out several.
AHEAD_AFTER_MS = 20_000
NOT_CONNECTED = "it isn't on this PC, and the device that has it isn't connected"
MAX_FAILED = 3  # after as many failures in a row the queue stops: probably the internet is gone

FILL_AFTER_MS = 2000  # a song that comes sooner needs nothing to fill the silence
FILL_AT_LEAST = 4  # seconds. Nor one that YouTube gives so soon

GLIDE_MS = 50  # one step, when a song that plays turns out louder or quieter than thought
GLIDE = 1.03  # about a quarter of a decibel, so 6 dB take a good second

_State = QMediaPlayer.PlaybackState
_Status = QMediaPlayer.MediaStatus


class Repeat(Enum):
    OFF = "Repeat is off"
    ALL = "Repeating the queue"
    ONE = "Repeating this song"


LIBRARY = "library:"  # the place of the whole library


@dataclass(frozen=True)
class Origin:
    """Where a queue came from."""

    title: str
    place: str = ""  # the page's key, to show which page is playing
    songs: Callable[[], list[Track]] = list  # asked for every shuffle draw, so edits count
    online: bool = False  # songs needn't be downloaded to be drawn

    @property
    def is_list(self) -> bool:
        """A playlist, an album or the like, which people play through."""
        return bool(self.place) and not self.place.startswith("search:")


def library_origin(store: Store) -> Origin:
    """The whole library. Songs of excluded playlists are only played from it by hand."""
    return Origin("Library", LIBRARY, store.mix_tracks)


# What makes up a place in a queue. `_Place` is one that isn't used at the moment.
_FIELDS = (
    "track", "origin", "shuffling", "loading",
    "_songs", "_at", "_extra", "_history", "_drawn", "_chosen", "_asked_at",
)  # fmt: skip
_Place = dict[str, Any]


def louder(sound: bytes, gain: float) -> bytes:
    """Samples of 16 bits, multiplied."""
    if gain == 1.0:
        return sound
    return array("h", [max(-32768, min(32767, int(n * gain))) for n in array("h", sound)]).tobytes()


class Player(QObject):
    changed = Signal()  # the song, whether it plays, or a mode
    queue_changed = Signal()
    moved = Signal(int, int)  # position and length in ms
    said = Signal(str)
    sound = Signal(bytes)  # what plays, while share_sound is on: 48 kHz mono in 16 bits
    ended = Signal()  # stops_at_end did its work
    _measured = Signal(str)  # from another thread: a track id
    wanted = Signal(object)  # a Track to fetch; call arrived() or gone() afterwards

    def __init__(
        self,
        store: Store,
        media: MediaFolder,
        manager: LinkManager,
        played: PlayedSongs,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._store, self._media, self._manager, self._copies = store, media, manager, played
        self.fetches = True  # play songs from YouTube when the queue reaches them, or skip them
        self.track: Track | None = None
        self.loading = False  # the song is on its way and plays when it's here
        self.origin: Origin | None = None
        self.shuffling = False
        self.repeat = Repeat.OFF
        self.played: list[str] = []  # every song that started, newest last, for smart shuffle
        self._songs: list[Track] = []
        self._at = -1  # in _songs
        self._extra: list[Track] = []  # put in the queue by hand; these go first
        self._history: list[tuple[Track, int]] = []
        self._asked_ahead: str | None = None  # the song that was got ready to follow
        self._look_ahead = True  # what follows isn't known yet, or may have changed
        self._drawn: Track | None = None  # by smart shuffle, to follow this song
        self._asked_at: float | None = None  # when this song was asked for, until it sounds
        self._chosen = False  # the person picked this song, so the queue doesn't leave it
        self._failed: list[str] = []  # songs the queue passed since one last played
        self._coming: _Place | None = None  # where to go on once its song can start
        self.filling = False  # a saved song plays only until the coming one starts
        self.fills = True  # the person's switch for that
        self._hushed = False  # paused while a song only filled in, so the coming one waits too
        self._picking = False  # a person is choosing, so what plays may go on meanwhile
        self._outcome = ""  # of that: "started", "waits", "refused" or nothing happened
        self.stops_at_end = False  # of the song that plays, for the sleep timer
        self._fill_timer = QTimer(self)
        self._fill_timer.setSingleShot(True)
        self._fill_timer.setInterval(FILL_AFTER_MS)
        self._fill_timer.timeout.connect(self._fill)

        self.queue_changed.connect(self._look_again)
        self._audio = Output(self)
        self._shared: QAudioBufferOutput | None = None
        self._volume = self._audio.volume()  # what the person chose
        self._evens = True
        self._gain = self._gain_to = 1.0  # for the song that plays, to make all about equally loud
        self._loudness = LoudnessBook(media.root.parent / "loudness.txt")
        self._loudness.on_found = self._measured.emit
        self._measured.connect(self._on_measured)
        self._glide = QTimer(self)
        self._glide.setInterval(GLIDE_MS)
        self._glide.timeout.connect(self._glide_on)
        self._media_player = QMediaPlayer(self)
        self._media_player.setAudioOutput(self._audio)
        self._media_player.playbackStateChanged.connect(lambda _: self.changed.emit())
        self._media_player.mediaStatusChanged.connect(self._on_status)
        self._media_player.errorOccurred.connect(self._on_error)
        self._media_player.positionChanged.connect(self._on_position)
        self._media_player.durationChanged.connect(lambda _: self._report())

        self._stream: RemoteDevice | None = None  # set while playing what may not all be here
        self._stream_at = -1
        self.stalled = False  # it plays, but waits for the next part of the song
        self._resume: tuple[str, int] | None = None  # a song that broke off, and where
        self._stream_watch = QTimer(self)
        self._stream_watch.setInterval(1000)
        self._stream_watch.timeout.connect(self._watch_stream)

    # --- choosing what plays --------------------------------------------------------

    def is_ready(self, track: Track) -> bool:
        """It can play now, without asking YouTube."""
        copy = self._copies.find(track.id)
        return bool(
            self._media.find(track.id)
            or (copy and copy.done)
            or self._manager.remote_file(track.id)
        )

    def file_of(self, track_id: str) -> Path | None:
        """Where all of the song lies on this PC."""
        copy = self._copies.find(track_id)
        return self._media.find(track_id) or (copy.path if copy and copy.done else None)

    @property
    def wants(self) -> set[str]:
        """Ids of the song that plays, the one waited for, and the one got ready to follow."""
        songs = {t.id for t in (self.track, self.awaited) if t}
        return songs | {self._asked_ahead} if self._asked_ahead else songs

    @property
    def awaited(self) -> Track | None:
        """The song that starts as soon as it can."""
        if self._coming:
            return self._coming["track"]
        return self.track if self.loading else None

    # --- picking a song while another one plays -------------------------------------

    def _place(self) -> _Place:
        values = {name: getattr(self, name) for name in _FIELDS}
        return {k: list(v) if isinstance(v, list) else v for k, v in values.items()}

    def _go_to(self, place: _Place) -> None:
        for name, value in place.items():
            setattr(self, name, value)

    @contextmanager
    def _pick(self, further: bool = False) -> Iterator[None]:
        """Around a change of the queue that starts a song. If the song isn't here and another one
        plays, all of the change is put aside until it is. `further`: count from the song that
        is waited for, not from the one that plays."""
        now = self._place()
        if further and self._coming:
            self._go_to(self._coming)
        self._picking, self._outcome = True, ""
        try:
            yield
        finally:
            self._picking = False
        if self._outcome != "started":
            then = self._place()
            self._go_to(now)
            if self._outcome == "waits":
                self._coming, self._asked_ahead, self._look_ahead = then, None, True
                if self.filling:
                    self._show_queue_of_coming()
        self.queue_changed.emit()
        self.changed.emit()
        if self._outcome == "waits":
            self.wanted.emit(self._coming["track"])  # last, because it may be here at once

    def _switch(self, play: bool = True) -> None:
        """To the song that was waited for, whether it is here or not."""
        place, self._coming = self._coming, None
        self._go_to(place)
        self._start(self.track, self._at, remember=False, chosen=self._chosen, play=play)
        self.queue_changed.emit()

    def _show_queue_of_coming(self) -> None:
        """While a saved song fills the silence, with the coming song in front."""
        filler = self.track
        self._go_to(self._coming)
        self.track, self.loading, self._asked_at = filler, False, None
        self._extra, self._history = list(self._extra), list(self._history)
        if self._songs[self._at : self._at + 1] == [self._coming["track"]] and self._at >= 0:
            self._at -= 1

    def stop_waiting(self) -> None:
        """What plays goes on. If nothing does, the song stays in the bar, and Play tries again."""
        if self.filling:
            self._songs, self._at, self.origin, self.shuffling = [], -1, None, False
        self._end_waiting()

    def _end_waiting(self) -> None:
        self.filling = False
        self._coming, self.loading, self._look_ahead = None, False, True
        self._hushed = False
        self._fill_timer.stop()
        self.queue_changed.emit()
        self.changed.emit()

    def _fill(self) -> None:
        """Play a saved song while the silence would last."""
        if not self.fills or not self.loading:
            return
        copy = self._copies.find(self.track.id)
        if copy and 0 < copy.held_for < FILL_AT_LEAST:
            return
        saved, votes = {f.track_id for f in self._store.files()}, self._store.scores()
        mix = self._store.mix_tracks()
        songs = {t.id: t for t in mix if t.id in saved and t.id != self.track.id}
        id = self._draw_from(songs, votes)
        path = id and self._media.find(id)
        if not path:
            return
        self._coming, self.filling = self._place(), True
        self.track = songs[id]
        self._show_queue_of_coming()
        self._even_out(at_once=True)
        self._media_player.setSource(QUrl.fromLocalFile(str(path)))
        self._media_player.play()
        self.queue_changed.emit()
        self.changed.emit()

    def play(self, songs: list[Track], at: int, origin: Origin) -> None:
        """Play this song, then the ones after it. Ends smart shuffle."""
        with self._pick():
            self._songs, self.origin, self.shuffling = list(songs), origin, False
            self._drawn = None
            self._start(self._songs[at], at, chosen=True)

    def shuffle(self, origin: Origin) -> bool:
        """Play a song drawn by chance from there, and go on like that."""
        self._failed.clear()
        with self._pick():
            self._songs, self.origin, self._at = origin.songs(), origin, -1
            self._drawn = None
            found = self.shuffling = self._draw()
        return found

    def set_shuffling(self, on: bool) -> None:
        """From the next song on. The one that plays carries on."""
        self.shuffling = on and self.origin is not None
        self._drawn = None
        if self._coming:
            self._coming.update(shuffling=on and self._coming["origin"] is not None, _drawn=None)
        if not self.shuffling and self.track:
            ids = [t.id for t in self._songs]
            self._at = ids.index(self.track.id) if self.track.id in ids else self._at
        self.queue_changed.emit()
        self.changed.emit()

    def cycle_repeat(self) -> None:
        order = list(Repeat)
        self.set_repeat(order[(order.index(self.repeat) + 1) % len(order)])

    def set_repeat(self, repeat: Repeat) -> None:
        self.repeat = repeat
        self.queue_changed.emit()
        self.changed.emit()

    def add_next(self, tracks: list[Track]) -> None:
        for extra in self._extras():
            extra[:0] = tracks
        self._after_adding()

    def add_last(self, tracks: list[Track]) -> None:
        for extra in self._extras():
            extra += tracks
        self._after_adding()

    def _extras(self) -> list[list[Track]]:
        """Songs added by hand stand in both queues while a song is waited for."""
        return [self._extra, self._coming["_extra"]] if self._coming else [self._extra]

    def _after_adding(self) -> None:
        if self.track is None:
            self.next()
        self.queue_changed.emit()

    def remove_extra(self, at: int) -> None:
        if 0 <= at < len(self._extra):
            track = self._extra.pop(at)
            if self._coming and track in self._coming["_extra"]:
                self._coming["_extra"].remove(track)
            elif self._coming and track == self._coming["track"]:
                self.stop_waiting()
            self.queue_changed.emit()

    def play_extra(self, at: int) -> None:
        if 0 <= at < len(self._extra):
            with self._pick():
                self._start(self._extra.pop(at), self._at, chosen=True)

    def play_at(self, at: int) -> None:
        """Jump to a song further on in the queue."""
        if 0 <= at < len(self._songs):
            with self._pick():
                self._start(self._songs[at], at, chosen=True)

    def upcoming(self, limit: int = 50) -> tuple[list[Track], list[tuple[int, Track]]]:
        """Songs added by hand, then the rest of the list with their place in it."""
        if self.shuffling:
            return list(self._extra), []
        rest = list(enumerate(self._songs))[self._at + 1 :]
        if self.repeat is Repeat.ALL:
            rest += list(enumerate(self._songs))[: self._at + 1]
        return list(self._extra), rest[:limit]

    def next(self) -> None:
        self._failed.clear()
        with self._pick(further=True):
            self._advance(by_person=True)

    def previous(self) -> None:
        if self._coming and not self.filling:
            self.stop_waiting()  # back to the song that still plays
        elif not self.awaited and self._media_player.position() > RESTART_AFTER_MS:
            self.seek(0)
        elif self._history:
            with self._pick():
                track, at = self._history.pop()
                self._start(track, at, remember=False, chosen=True)
        elif self.track:
            self.seek(0)

    def _advance(self, by_person: bool) -> None:
        if self._extra:
            self._start(self._extra.pop(0), self._at)
        elif self.shuffling:
            self.shuffling = self._draw()
        elif (at := self._following()) is not None:
            self._start(self._songs[at], at)
        elif by_person and self.track:
            self.said.emit("That was the last song in the queue")

    def _following(self) -> int | None:
        """The next song of the list that can play."""
        order = list(range(self._at + 1, len(self._songs)))
        if self.repeat is Repeat.ALL:
            order += range(0, self._at + 1)
        return next((n for n in order if self._can_play(self._songs[n])), None)

    def _can_play(self, track: Track) -> bool:
        if track.id in self._failed:
            return False
        return self.is_ready(track) or (self.fetches and track.video_id is not None)

    def _candidates(self) -> dict[str, Track]:
        """What smart shuffle can draw from."""
        songs = {t.id: t for t in self.origin.songs()}
        return {
            id: t for id, t in songs.items()
            if self._can_play(t) and (self.origin.online or self.is_ready(t))
        }  # fmt: skip

    def _draw(self) -> bool:
        ready, votes = self._candidates(), self._store.scores()
        ahead, self._drawn = self._drawn, None
        if ahead and ahead.id in ready and votes.get(ahead.id, 0) > score.LOWEST:
            id = ahead.id
        else:
            id = self._draw_from(ready, votes)
        if id is None and self._failed:
            return True  # gone() has said why it is silent
        if id is None:
            text = (
                f"Nothing to shuffle: it needs downloaded songs with a score above {score.LOWEST}"
            )
            if self.origin.place == LIBRARY and self._store.excluded_ids():
                text += " that aren't in an excluded playlist"
            self.said.emit(text)
            return False
        ids = [t.id for t in self._songs]
        self._start(ready[id], ids.index(id) if id in ids else self._at)
        return True

    def _draw_from(self, ready: dict[str, Track], votes: dict[str, int]) -> str | None:
        scores = {id: votes.get(id, 0) for id in ready}
        return score.pick(scores, self.played, random.random())

    # --- playing --------------------------------------------------------------------

    def _start(
        self,
        track: Track,
        at: int,
        remember: bool = True,
        chosen: bool = False,
        play: bool = True,
    ) -> None:
        # What only filled the silence, or was skipped before it came, isn't gone back to.
        played = self.track and not self.filling and not self.loading
        if remember and played and self.track.id not in self._failed:
            self._history = [*self._history, (self.track, self._at)][-MAX_HISTORY:]
        self._chosen = chosen
        if chosen:
            self._failed.clear()
        if self.track is None or self.track.id != track.id or not self.loading:
            self._asked_at = time.monotonic()
        self._at, self.track = at, track
        path = self._media.find(track.id)
        copy = self._copies.find(track.id) if path is None else None
        if copy and copy.done:
            path = copy.path
        elif copy and not copy.can_play:
            copy = None
        remote = self._manager.remote_file(track.id) if path is None and copy is None else None
        self.loading = path is None and copy is None and remote is None
        if self.loading and self._picking and self.playing and not self.stalled:
            self._outcome = "waits" if track.video_id else "refused"
            if not track.video_id:
                self._say_missing(track)
            return
        self._outcome = "started"
        self._coming, self.filling, self._hushed = None, False, False
        self._asked_ahead, self._look_ahead = None, True
        if self._resume and self._resume[0] != track.id:
            self._resume = None
        self._end_stream()
        self._fill_timer.stop()
        if self.loading:
            self._media_player.setSource(QUrl())
            self.changed.emit()
            if track.video_id:
                self._fill_timer.start()
                self.wanted.emit(track)
            else:
                self.gone(track, NOT_CONNECTED)
            return
        self._failed.clear()
        self.played = [*self.played, track.id][-score.MAX_RECENT :]
        self._even_out(at_once=True)
        if path:
            self._media_player.setSource(QUrl.fromLocalFile(str(path)))
        elif copy:
            self._play_stream(Reading(copy), copy.path.suffix)
        else:
            self._play_stream(RemoteAudio(*remote), SUFFIX_BY_MIME[remote[1].mime])
        if play:
            self._media_player.play()
        self.changed.emit()

    def _say_missing(self, track: Track) -> None:
        self.said.emit(f"Couldn't get “{track.title}”: {NOT_CONNECTED}")

    def arrived(self, track: Track) -> None:
        """It was wanted, and can be played now."""
        self._measure(track)
        if self._coming and self._coming["track"].id == track.id:
            # Paused means silence. But a song that only filled in is paused to get rid of it.
            self._switch(play=self.playing or (self.filling and not self._hushed))
        elif self.loading and self.track and self.track.id == track.id:
            self._start(track, self._at, remember=False)

    def gone(self, track: Track, why: str | None, stop: bool = False) -> None:
        """A download failed, or with no reason: was cancelled. `stop`: the next would fail too."""
        if self._coming and self._coming["track"].id == track.id:
            self._coming_failed(track, why, stop)
            return
        here = self.loading and self.track is not None and self.track.id == track.id
        if here:
            self.loading = False  # it stays in the bar, where toggle() tries again
            self.changed.emit()
        if not why:
            return
        go_on = here and not self._chosen and not stop
        if go_on:
            self._failed.append(track.id)
        if go_on and len(self._failed) >= MAX_FAILED:
            self.said.emit(
                f"Stopped after {MAX_FAILED} songs in a row that couldn't be loaded: {why}"
            )
            return
        self.said.emit(f"Couldn't get “{track.title}”: {why}")
        if go_on:
            self._go_on()

    def _coming_failed(self, track: Track, why: str | None, stop: bool) -> None:
        """What plays goes on. If nobody picked that very song, the one after it is tried."""
        if not why or self._coming["_chosen"] or stop or self._hushed:
            if self.filling:
                self._at = self._coming["_at"]  # the songs after it can still come
            self._end_waiting()
            if why:
                self.said.emit(f"Couldn't get “{track.title}”: {why}")
            return
        self._failed.append(track.id)
        self.said.emit(f"Couldn't get “{track.title}”: {why}")
        if len(self._failed) < MAX_FAILED:
            with self._pick(further=True):
                self._advance(by_person=False)
        if self._coming and self._coming["track"].id == track.id:
            self._end_waiting()  # there is no other

    def _go_on(self) -> None:
        self._advance(by_person=False)
        self.queue_changed.emit()
        self.changed.emit()

    def _forget(self) -> None:
        self.track, self.loading, self.shuffling = None, False, False
        self._coming, self.filling = None, False
        self.changed.emit()
        self.queue_changed.emit()
        self.moved.emit(0, 0)

    @property
    def playing(self) -> bool:
        return self._media_player.playbackState() == _State.PlayingState

    def position(self) -> int:
        return self._media_player.position()

    def length(self) -> int:
        return self._media_player.duration()

    @property
    def drawn(self) -> Track | None:
        """What smart shuffle plays next, once it has chosen."""
        return self._drawn if self.shuffling and not self._extra else None

    def around(self) -> list[Track]:
        """The song that plays, those before it, and those of the queue."""
        before = [t for t, _ in reversed(self._history)]
        return [*([self.track] if self.track else []), *before, *self._extra, *self._songs]

    def pause(self) -> None:
        """Silence, also from a song that is still on its way."""
        if self.loading:
            self.stop_waiting()
        elif self.playing:
            self._hushed = self.filling
            self._media_player.pause()

    def toggle(self) -> None:
        if self.track is None or self.loading:
            return
        if self.playing:
            self._media_player.pause()
        elif self._media_player.source().isEmpty() and self._stream is None:
            self._start(self.track, self._at, remember=False, chosen=True)
        else:
            self._hushed = False
            self._media_player.play()

    def seek(self, ms: int) -> None:
        if self.stalled and isinstance(self._stream.audio, Reading):
            # Qt's player would first wait for the place it was sent to before.
            self._resume = (self.track.id, ms)
            self._start(self.track, self._at, remember=False, chosen=self._chosen)
        else:
            self._media_player.setPosition(ms)

    @property
    def volume(self) -> float:
        return self._volume

    def set_volume(self, volume: float) -> None:
        self._volume = min(1.0, max(0.0, volume))
        self._use_volume()

    # --- all songs about equally loud ------------------------------------------------

    @property
    def evens(self) -> bool:
        """The person's switch. Only how loud a song is played changes, never its file."""
        return self._evens

    def set_evens(self, on: bool) -> None:
        self._evens = on
        self._even_out()

    def _measure(self, track: Track) -> None:
        """Find out how loud it is, once all of it is here."""
        if not self._evens or not self._loudness.needs(track.id):
            return
        if path := self.file_of(track.id):
            self._loudness.ask(track.id, path.read_bytes)
        elif track == self.track and self._stream and self._stream.audio.is_complete:
            self._loudness.ask(track.id, self._stream.audio.read_all)

    def _on_measured(self, track_id: str) -> None:
        if self.track and self.track.id == track_id:
            self._even_out()

    def _even_out(self, at_once: bool = False) -> None:
        """For the song that plays, or starts now."""
        self._gain_to = 1.0
        if self._evens and self.track:
            self._measure(self.track)
            self._gain_to = (self._loudness.find(self.track.id) or TYPICAL).gain
        if at_once:
            self._gain = self._gain_to
            self._use_volume()
        self._glide.start()

    def _glide_on(self) -> None:
        """A jump in the middle of a song would be heard."""
        if self._gain < self._gain_to:
            self._gain = min(self._gain * GLIDE, self._gain_to)
        else:
            self._gain = max(self._gain / GLIDE, self._gain_to)
        if self._gain == self._gain_to:
            self._glide.stop()
        self._use_volume()

    def _use_volume(self) -> None:
        # A quiet song can only get louder than its file as far as the person's volume leaves room.
        self._audio.setVolume(min(1.0, self._volume * self._gain))

    def share_sound(self, on: bool) -> None:
        """Also hand out the sound of the music, all songs about equally loud if that is on. The
        volume here doesn't change it."""
        if on == (self._shared is not None):
            return
        if not on:
            self._media_player.setAudioBufferOutput(None)
            self._shared.deleteLater()
            self._shared = None
            return
        form = QAudioFormat()
        form.setSampleRate(48_000)
        form.setChannelCount(1)
        form.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self._shared = QAudioBufferOutput(form, self)
        self._shared.audioBufferReceived.connect(self._share)
        self._media_player.setAudioBufferOutput(self._shared)

    def _share(self, buffer: QAudioBuffer) -> None:
        if buffer.isValid():
            self.sound.emit(louder(bytes(buffer.constData()), self._shared_gain()))

    def _shared_gain(self) -> float:
        """No volume leaves room here, so a quiet song only gets as loud as its peaks allow."""
        known = self._loudness.find(self.track.id) if self.track else None
        return min(self._gain, max(1.0, 1 / known.peak if known and known.peak else 1.0))

    def stop(self) -> None:
        self._end_stream()
        self._glide.stop()
        self._loudness.stop()
        self._media_player.stop()

    # --- what the media player reports ----------------------------------------------

    def _report(self) -> None:
        self.moved.emit(self._media_player.position(), self._media_player.duration())

    def _on_position(self, ms: int) -> None:
        self._report()
        if ms > 0 and self._asked_at is not None:
            log.info(
                "a song sounds %.1f s after it was asked for", time.monotonic() - self._asked_at
            )
            self._asked_at = None
        if self.track and (self._stream is None or self._stream.audio.is_complete):
            self._measure(self.track)
        # So that there is no silence between them. Only one song is fetched at a time, so this one
        # has to be here first.
        if not self._look_ahead or self._coming:
            return
        here = self._stream is None or self._stream.audio.is_complete
        length = self._media_player.duration()
        through = self.shuffling or self.origin is not None and self.origin.is_list
        if here and length > 0 and ms > (0 if through else min(AHEAD_AFTER_MS, length / 2)):
            self._look_ahead = False
            self._get_next_ready()

    def _look_again(self) -> None:
        self._look_ahead = True

    def _get_next_ready(self) -> None:
        if not self.fetches or self.repeat is Repeat.ONE:
            return
        if self._extra:
            after = self._extra[0]
        elif self.shuffling:
            ready = self._candidates()
            if self._drawn is None or self._drawn.id not in ready:
                self._drawn = ready.get(self._draw_from(ready, self._store.scores()))
            after = self._drawn
        else:
            at = self._following()
            after = None if at is None else self._songs[at]
        id = after and after.id
        if id == self._asked_ahead:
            return
        self._asked_ahead = id
        if after:
            self._measure(after)
        self.changed.emit()  # stops one that was asked for before, and doesn't follow any more
        if after and after.video_id and not self.is_ready(after):
            self.wanted.emit(after)

    def _on_status(self, status: _Status) -> None:
        if self.track is None:
            return
        if status in (_Status.LoadedMedia, _Status.BufferedMedia) and self._resume:
            ms, self._resume = self._resume[1], None
            self.seek(ms)
        if status != _Status.EndOfMedia:
            return
        broke_off = self._stream is not None and self._stream.audio.error
        if self.stops_at_end and not broke_off:
            self.stops_at_end = False
            self.stop_waiting()
            self.ended.emit()
        elif self._coming:
            self._switch()
        elif broke_off:
            self._lose_stream()
        elif self.repeat is Repeat.ONE:
            self.seek(0)
            self._media_player.play()
        else:
            self._go_on()

    def _on_error(self, _, text: str) -> None:
        if self.track and not self.loading:
            self.said.emit(f"Can't play “{self.track.title}”: {text}")

    # --- while it arrives, from YouTube or another device ----------------------------

    def _play_stream(self, audio: Reading | RemoteAudio, suffix: str) -> None:
        self._stream = RemoteDevice(audio, self)
        self._stream_at = -1
        self._stream_watch.start()
        self._media_player.setSourceDevice(self._stream, QUrl(f"song{suffix}"))

    def _watch_stream(self) -> None:
        """Seeking to a part that never arrived leaves Qt's player "playing" silence for ever."""
        at, self._stream_at = self._stream_at, self._media_player.position()
        stands = self.playing and at == self._stream_at
        if self._stream.audio.error and stands:
            self._lose_stream()
            return
        stalled = stands and not self._stream.audio.is_complete
        if stalled != self.stalled:
            self.stalled = stalled
            self.changed.emit()

    def _lose_stream(self) -> None:
        if self._coming:
            self._switch()
            return
        audio = self._stream.audio
        if isinstance(audio, Reading):  # it stays in the bar, where Play goes on from here
            self._resume = (self.track.id, self._media_player.position())
            why = audio.error
            self._end_stream()
            self.changed.emit()
            self.said.emit(f"“{self.track.title}” broke off: {why}")
            return
        self._end_stream()
        self._forget()
        self.said.emit("The song stopped because the connection to the device was lost")

    def _end_stream(self) -> None:
        self._stream_watch.stop()
        self.stalled = False
        if self._stream:
            self._stream.audio.close()  # first, or the player could wait for the network
            self._media_player.setSource(QUrl())
            self._stream.deleteLater()
            self._stream = None
