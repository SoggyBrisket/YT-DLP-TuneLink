"""Plays songs: the queue, smart shuffle, repeat, and songs that are still on their way here."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

from tunelink.core import score
from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media.played import PlayedSongs, Reading
from tunelink.media.service import SUFFIX_BY_MIME, MediaFolder

from .devices_stream import RemoteAudio, RemoteDevice

log = logging.getLogger(__name__)

RESTART_AFTER_MS = 3000  # "previous" starts the song again once it has played this long
MAX_HISTORY = 200
# When a song has played this long, or half of it, the next one is got ready. YouTube can hold a
# song back for 40 seconds, and who listens this long mostly goes on listening.
AHEAD_AFTER_MS = 20_000
MAX_FAILED = 3  # after as many failures in a row the queue stops: probably the internet is gone

_State = QMediaPlayer.PlaybackState
_Status = QMediaPlayer.MediaStatus


class Repeat(Enum):
    OFF = "Repeat is off"
    ALL = "Repeating the queue"
    ONE = "Repeating this song"


@dataclass(frozen=True)
class Origin:
    """Where a queue came from."""

    title: str
    place: str = ""  # the page's key, to show which page is playing
    songs: Callable[[], list[Track]] = list  # asked for every shuffle draw, so edits count
    online: bool = False  # songs needn't be downloaded to be drawn


class Player(QObject):
    changed = Signal()  # the song, whether it plays, or a mode
    queue_changed = Signal()
    moved = Signal(int, int)  # position and length in ms
    said = Signal(str)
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

        self.queue_changed.connect(self._look_again)
        self._audio = QAudioOutput(self)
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

    @property
    def wants(self) -> set[str]:
        """Ids of the song that plays and of the one that is got ready to follow it."""
        return {id for id in (self.track and self.track.id, self._asked_ahead) if id}

    def play(self, songs: list[Track], at: int, origin: Origin) -> None:
        """Play this song, then the ones after it. Ends smart shuffle."""
        self._songs, self.origin, self.shuffling = list(songs), origin, False
        self._drawn = None
        self._start(self._songs[at], at, chosen=True)
        self.queue_changed.emit()

    def shuffle(self, origin: Origin) -> bool:
        """Play a song drawn by chance from there, and go on like that."""
        self._songs, self.origin, self._at = origin.songs(), origin, -1
        self._drawn = None
        self._failed.clear()
        self.shuffling = self._draw()
        self.queue_changed.emit()
        self.changed.emit()
        return self.shuffling

    def set_shuffling(self, on: bool) -> None:
        """From the next song on. The one that plays carries on."""
        self.shuffling = on and self.origin is not None
        self._drawn = None
        if not self.shuffling and self.track:
            ids = [t.id for t in self._songs]
            self._at = ids.index(self.track.id) if self.track.id in ids else self._at
        self.queue_changed.emit()
        self.changed.emit()

    def cycle_repeat(self) -> None:
        order = list(Repeat)
        self.repeat = order[(order.index(self.repeat) + 1) % len(order)]
        self.queue_changed.emit()
        self.changed.emit()

    def add_next(self, tracks: list[Track]) -> None:
        self._extra[:0] = tracks
        self._after_adding()

    def add_last(self, tracks: list[Track]) -> None:
        self._extra += tracks
        self._after_adding()

    def _after_adding(self) -> None:
        if self.track is None:
            self.next()
        self.queue_changed.emit()

    def remove_extra(self, at: int) -> None:
        if 0 <= at < len(self._extra):
            del self._extra[at]
            self.queue_changed.emit()

    def play_extra(self, at: int) -> None:
        if 0 <= at < len(self._extra):
            self._start(self._extra.pop(at), self._at, chosen=True)
            self.queue_changed.emit()

    def play_at(self, at: int) -> None:
        """Jump to a song further on in the queue."""
        if 0 <= at < len(self._songs):
            self._start(self._songs[at], at, chosen=True)
            self.queue_changed.emit()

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
        self._advance(by_person=True)

    def previous(self) -> None:
        if not self.loading and self._media_player.position() > RESTART_AFTER_MS:
            self.seek(0)
        elif self._history:
            track, at = self._history.pop()
            self._start(track, at, remember=False, chosen=True)
            self.queue_changed.emit()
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
        self.queue_changed.emit()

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
            id = self._pick(ready, votes)
        if id is None and self._failed:
            return True  # gone() has said why it is silent
        if id is None:
            self.said.emit(
                f"Nothing to shuffle: it needs downloaded songs with a score above {score.LOWEST}"
            )
            self.changed.emit()
            return False
        ids = [t.id for t in self._songs]
        self._start(ready[id], ids.index(id) if id in ids else self._at)
        return True

    def _pick(self, ready: dict[str, Track], votes: dict[str, int]) -> str | None:
        scores = {id: votes.get(id, 0) for id in ready}
        return score.pick(scores, self.played, random.random())

    # --- playing --------------------------------------------------------------------

    def _start(self, track: Track, at: int, remember: bool = True, chosen: bool = False) -> None:
        if remember and self.track and self.track.id not in self._failed:
            self._history = [*self._history, (self.track, self._at)][-MAX_HISTORY:]
        self._chosen = chosen
        if chosen:
            self._failed.clear()
        if self.track is None or self.track.id != track.id or not self.loading:
            self._asked_at = time.monotonic()
        self._at, self._asked_ahead, self._look_ahead = at, None, True
        self.track = track
        if self._resume and self._resume[0] != track.id:
            self._resume = None
        path = self._media.find(track.id)
        copy = self._copies.find(track.id) if path is None else None
        if copy and copy.done:
            path = copy.path
        elif copy and not copy.can_play:
            copy = None
        remote = self._manager.remote_file(track.id) if path is None and copy is None else None
        self._end_stream()
        self.loading = path is None and copy is None and remote is None
        if self.loading:
            self._media_player.setSource(QUrl())
            self.changed.emit()
            if track.video_id:
                self.wanted.emit(track)
            else:
                self.gone(track, "it isn't on this PC, and the device that has it isn't connected")
            return
        self._failed.clear()
        self.played = [*self.played, track.id][-score.MAX_RECENT :]
        if path:
            self._media_player.setSource(QUrl.fromLocalFile(str(path)))
        elif copy:
            self._play_stream(Reading(copy), copy.path.suffix)
        else:
            self._play_stream(RemoteAudio(*remote), SUFFIX_BY_MIME[remote[1].mime])
        self._media_player.play()
        self.changed.emit()

    def arrived(self, track: Track) -> None:
        """It was wanted, and can be played now."""
        if self.loading and self.track and self.track.id == track.id:
            self._start(track, self._at, remember=False)

    def gone(self, track: Track, why: str | None, stop: bool = False) -> None:
        """A download failed, or with no reason: was cancelled. `stop`: the next would fail too."""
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
            self._advance(by_person=False)

    def _forget(self) -> None:
        self.track, self.loading, self.shuffling = None, False, False
        self.changed.emit()
        self.queue_changed.emit()
        self.moved.emit(0, 0)

    @property
    def playing(self) -> bool:
        return self._media_player.playbackState() == _State.PlayingState

    def position(self) -> int:
        return self._media_player.position()

    def toggle(self) -> None:
        if self.track is None or self.loading:
            return
        if self.playing:
            self._media_player.pause()
        elif self._media_player.source().isEmpty() and self._stream is None:
            self._start(self.track, self._at, remember=False, chosen=True)
        else:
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
        return self._audio.volume()

    def set_volume(self, volume: float) -> None:
        self._audio.setVolume(min(1.0, max(0.0, volume)))

    def stop(self) -> None:
        self._end_stream()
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
        # So that there is no silence between them. Only one song is fetched at a time, so this one
        # has to be here first.
        here = self._stream is None or self._stream.audio.is_complete
        if (
            self._look_ahead
            and here
            and ms > min(AHEAD_AFTER_MS, self._media_player.duration() / 2)
        ):
            if self._media_player.duration() > 0:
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
                self._drawn = ready.get(self._pick(ready, self._store.scores()))
            after = self._drawn
        else:
            at = self._following()
            after = None if at is None else self._songs[at]
        id = after and after.id
        if id == self._asked_ahead:
            return
        self._asked_ahead = id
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
        if self._stream and self._stream.audio.error:
            self._lose_stream()
        elif self.repeat is Repeat.ONE:
            self.seek(0)
            self._media_player.play()
        else:
            self._advance(by_person=False)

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
