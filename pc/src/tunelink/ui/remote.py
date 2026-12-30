"""The other end of a remote control: a phone asks what plays here, for a watch, and passes on its
buttons. docs/protocol.md has the messages.

Everything here happens on the window's thread, and only while a phone asks.
"""

from __future__ import annotations

import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from tunelink.core.model import Track
from tunelink.link.manager import LinkManager

from .controller import Controller
from .player import Origin, Repeat
from .playerbar import LineSlider
from .watch import WatchPage

SILENCE = 16.0  # a phone with an open watch asks every 5 seconds
EVERY_MS = 500
JUMP_MS = 1500  # the phone lets the time run by itself, so only a jump is worth a message
BREATH = 2.0  # silence between two songs, which isn't a new start
STEPS = 20  # of the volume: as many as a phone has, or the crown would turn for ever
MAX_TEXT = 200
_REPEATS = (Repeat.OFF, Repeat.ALL, Repeat.ONE)


@dataclass
class _Phone:
    seen: float
    sent: dict[str, Any] | None = None
    sent_at: float = 0.0


class RemoteDesk(QObject):
    _heard = Signal(bytes, object)  # carries messages from the links' threads to this one

    def __init__(
        self,
        app: Controller,
        manager: LinkManager,
        episode_page: Callable[[], WatchPage | None],
        music_volume: LineSlider,
        parent: QObject,
    ):
        super().__init__(parent)
        self._app, self._manager, self._episode_page = app, manager, episode_page
        self._music_volume = music_volume
        self._phones: dict[bytes, _Phone] = {}
        self._part: Any = None  # what sounded last: the player or the episodes' page
        self._quiet_at: float | None = None  # when that fell silent, or None while it sounds
        self._started: float | None = None
        self._words: tuple[tuple[str, int], int | None] | None = None
        self._timer = QTimer(self, interval=EVERY_MS)
        self._timer.timeout.connect(self._tell_all)
        self._soon = QTimer(self, interval=0, singleShot=True)
        self._soon.timeout.connect(self._tell_all)
        for signal in (app.player.changed, app.player.queue_changed, app.episode_changed):
            signal.connect(self._changed)
        app.scores_changed.connect(self._changed)
        self._heard.connect(self._on_message)
        manager.on_remote = self._heard.emit

    # --- what plays -----------------------------------------------------------------

    def _episodes(self) -> WatchPage | None:
        """The page with the episode, unless this is about music."""
        page = self._episode_page()
        if page is None or page.episode is None:
            return None
        return None if self._music_sounds() and not page.playing else page

    def _music_sounds(self) -> bool:
        return self._app.player.playing or self._app.player.loading

    def _changed(self) -> None:
        self._note_start()
        if self._phones:
            self._soon.start()

    def _note_start(self) -> None:
        """The phone gives the watch to the device that started last. A song that follows another
        by itself is no start."""
        page, now = self._episodes(), time.monotonic()
        part = page or self._app.player
        sounds = page.playing if page else self._music_sounds()
        if not sounds:
            if self._quiet_at is None:
                self._quiet_at = now
            return
        rested = self._quiet_at is not None and now - self._quiet_at > BREATH
        if self._started is None or part is not self._part or rested:
            self._started = now
        self._part, self._quiet_at = part, None

    def _now(self) -> dict[str, Any]:
        page = self._episodes()
        now = self._episode(page) if page else self._music()
        started = self._started
        ago = None if started is None else int((time.monotonic() - started) * 1000)
        return {**now, "loudest": STEPS, "ago": ago}

    def _episode(self, page: WatchPage) -> dict[str, Any]:
        e = page.episode
        channel = self._app.podcasts.engine.store.channel(e.channel_id)
        song = {
            "id": f"episode:{e.id}", "title": e.title[:MAX_TEXT],
            "artist": channel.name[:MAX_TEXT] if channel else "", "score": 0, "unsaved": False,
            "words": None, "picture": e.picture,
        }  # fmt: skip
        return {
            "kind": "episode", "song": song, "playing": page.playing, "waiting": False,
            "position": page.player.position(), "duration": page.player.duration(),
            "repeat": "off", "smart": False, "next": None,
            "volume": 0 if page.muted else _steps(page.controls.volume.value()),
        }  # fmt: skip

    def _music(self) -> dict[str, Any]:
        app, player = self._app, self._app.player
        t, song = player.track, None
        if t:
            song = {
                "id": t.id, "title": t.title[:MAX_TEXT], "artist": ", ".join(t.artists)[:MAX_TEXT],
                "score": app.store.scores().get(t.id, 0), "unsaved": app.is_unsaved(t),
                "words": self._words_of(t), "picture": t.thumbnail_url,
            }  # fmt: skip
        extra, rest = player.upcoming(1)
        after = player.drawn or (extra[0] if extra else rest[0][1] if rest else None)
        return {
            "kind": "song", "song": song, "playing": self._music_sounds(),
            "waiting": player.loading or player.stalled,
            "position": 0 if player.loading else max(0, player.position()),
            "duration": 0 if player.loading else max(0, player.length()),
            "repeat": player.repeat.name.lower(),
            "smart": player.shuffling, "next": after.title[:MAX_TEXT] if after else None,
            "volume": _steps(self._music_volume.value()),
        }  # fmt: skip

    def _words_of(self, track: Track) -> int | None:
        """A number that changes with the lyrics. Asks the store only when there may be new ones."""
        key = (track.id, self._app.store.extras_rev())
        if self._words is None or self._words[0] != key:
            lyrics = self._app.store.lyrics(track.id)
            number = zlib.crc32(f"{lyrics.timed}{lyrics.text}".encode()) if lyrics else None
            self._words = key, number
        return self._words[1]

    # --- telling the phones ---------------------------------------------------------

    def _tell_all(self) -> None:
        clock = time.monotonic()
        for key, phone in list(self._phones.items()):
            if clock - phone.seen > SILENCE:
                del self._phones[key]
        if not self._phones:
            self._timer.stop()
            return
        now = self._now()
        for key, phone in self._phones.items():
            if _is_news(phone, now, clock):
                self._tell(key, phone, now)

    def _tell(self, key: bytes, phone: _Phone, now: dict[str, Any]) -> None:
        phone.sent, phone.sent_at = now, time.monotonic()
        self._manager.send_remote(key, {"t": "remote.now", **now})

    def _on_message(self, key: bytes, message: dict[str, Any]) -> None:
        kind = message["t"]
        if kind == "remote.off":
            self._phones.pop(key, None)
            return
        if kind == "remote.do":
            self._do(message)
        elif kind != "remote.on":
            return
        phone = self._phones.setdefault(key, _Phone(0))
        phone.seen = time.monotonic()
        # Always an answer, so that the phone knows that this PC is still there.
        self._tell(key, phone, self._now())
        if not self._timer.isActive():
            self._timer.start()

    # --- its buttons ----------------------------------------------------------------

    def _do(self, m: dict[str, Any]) -> None:
        act, value = m.get("act"), m.get("value")
        value = value if type(value) is int else 0
        if page := self._episodes():
            self._do_episode(page, act, m.get("song"), value)
        else:
            self._do_music(act, m.get("song"), value)

    def _do_episode(self, page: WatchPage, act: Any, song: Any, value: int) -> None:
        if act == "pause" and page.playing or act == "play" and not page.playing:
            page.toggle()
        elif act == "next":
            page.next()
        elif act == "previous":
            page.previous()
        elif act == "seek" and song == f"episode:{page.episode.id}":
            page.seek(value)
        elif act == "volume":
            page.set_volume(_percent(value))

    def _do_music(self, act: Any, song: Any, value: int) -> None:
        app, player = self._app, self._app.player
        shown = next((t for t in player.around() if t.id == song), None)
        if act == "pause":
            player.pause()
        elif act == "play" and player.track is None:
            player.shuffle(Origin("Library", "library:", app.store.tracks))
        elif act == "play" and not player.playing:
            player.toggle()
        elif act == "next" and player.track:
            player.next()
        elif act == "previous" and player.track:
            player.previous()
        elif act in ("like", "dislike") and shown:
            app.vote([shown], act == "like")
        elif act == "save" and shown and app.is_unsaved(shown):
            app.save(shown)
        elif act == "smart":
            player.set_shuffling(value == 1)
        elif act == "repeat" and 0 <= value < len(_REPEATS):
            player.set_repeat(_REPEATS[value])
        elif act == "seek" and player.track and player.track.id == song and not player.loading:
            player.seek(max(0, min(value, player.length())))
        elif act == "volume":
            self._music_volume.setValue(_percent(value))


def _steps(percent: int) -> int:
    return -(-percent * STEPS // 100)  # rounded up: what can be heard isn't 0


def _percent(steps: int) -> int:
    return max(0, min(steps, STEPS)) * 100 // STEPS


def _is_news(phone: _Phone, now: dict[str, Any], clock: float) -> bool:
    old = phone.sent
    if old is None:
        return True
    moving = ("position", "ago")
    if any(old[k] != v for k, v in now.items() if k not in moving):
        return True
    ran = (clock - phone.sent_at) * 1000 if old["playing"] and not old["waiting"] else 0
    return abs(old["position"] + ran - now["position"]) > JUMP_MS
