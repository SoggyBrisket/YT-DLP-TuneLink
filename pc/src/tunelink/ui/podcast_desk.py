"""Between the podcasts' threads and the window."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Signal

from tunelink.core.podcasts import DAY_MS, Channel, Episode, State
from tunelink.media.podcasts import KEEP_DAYS, ROOM_GB, Podcasts, Settings
from tunelink.media.video import HEIGHTS

UNDO_MS = 12_000


def checked(saved: object) -> Settings:
    """What the person chose, kept within what can be chosen."""
    known, values = Settings(), {}
    for name, value in (saved if isinstance(saved, dict) else {}).items():
        if type(value) is type(getattr(known, name, None)):
            values[name] = value
    s = Settings(**values)
    s.height = s.height if s.height in HEIGHTS else known.height
    s.keep_days = min(max(s.keep_days, KEEP_DAYS[0]), KEEP_DAYS[1])
    s.room_gb = min(max(s.room_gb, ROOM_GB[0]), ROOM_GB[1])
    return s


class PodcastDesk(QObject):
    changed = Signal()  # at most a few times in a second
    progressed = Signal(str)  # an episode's id
    arrived = Signal(object)  # an Episode
    filled = Signal()
    _something = Signal()

    def __init__(self, engine: Podcasts, app):
        super().__init__(app)
        self._app, self.engine = app, engine
        engine.settings = checked(app.store.setting("podcasts"))
        self._soon = QTimer(self, singleShot=True, interval=100)
        self._soon.timeout.connect(self.changed)
        self._something.connect(lambda: self._soon.isActive() or self._soon.start())
        engine.on_change = self._something.emit  # these come from other threads
        engine.on_progress = self.progressed.emit
        engine.on_arrived = self.arrived.emit
        engine.on_full = self.filled.emit
        self._leaving: dict[str, QTimer] = {}  # deleted, but it can still be undone

    def channels(self) -> list[Channel]:
        return self.engine.store.channels()

    def episodes(self) -> list[Episode]:
        return [e for e in self.engine.store.episodes() if e.id not in self._leaving]

    def unwatched(self) -> int:
        return sum(e.state is State.HERE and e.watched_at is None for e in self.episodes())

    def set(self, **values: int | bool) -> None:
        self.engine.set_settings(**values)
        self._app.store.set_setting("podcasts", vars(self.engine.settings).copy())

    # --- what the person can do -----------------------------------------------------

    def play(self, e: Episode) -> None:
        if self.engine.path(e.id):
            self._app.open("watch", e.id)
        else:
            self._app.say(f"“{e.title}” isn't on this PC any more")

    def use_account(self, e: Episode) -> None:
        account = self._app.account
        if account.state != "signed_in":
            self._app.open("settings", "account")
            self._app.say("Sign in to YouTube here first. Then the episode can be downloaded.")
            return
        # Its row shows how it goes, and why it failed.
        self._app.tasks.run(
            lambda _: self.engine.get_signed_in(e.id), lambda _: None, lambda error: None
        )

    def mark(self, e: Episode, watched: bool) -> None:
        self.engine.set_watched(e.id, watched)
        if watched:
            self._app.say(self.farewell(e.id), lambda: self.engine.set_watched(e.id, False))
        else:
            self._app.say(f"“{e.title}” stays until you've watched it")

    def farewell(self, id: str) -> str:
        e = self.engine.store.episode(id)
        at = self.engine.goes_at(e) if e else None
        if at is None:
            return "Marked as watched. It is kept for ever."
        return f"Marked as watched. It stays until {day_text(at, self.engine.store.now())}."

    def set_keep(self, e: Episode, keep: bool) -> None:
        self.engine.set_keep(e.id, keep)
        self._app.say(f"“{e.title}” is {'kept for ever' if keep else 'no longer kept for ever'}")

    def delete(self, episodes: list[Episode]) -> None:
        """Only after the time in which it can be undone."""
        for e in episodes:
            timer = QTimer(self, singleShot=True, interval=UNDO_MS)
            timer.timeout.connect(lambda id=e.id: self._delete_now(id))
            timer.start()
            self._leaving[e.id] = timer
        self.changed.emit()
        many = f"{len(episodes)} episodes"
        name = f"“{episodes[0].title}”" if len(episodes) == 1 else many
        self._app.say(f"Deleted {name}", lambda: self._bring_back([e.id for e in episodes]))

    def _bring_back(self, ids: list[str]) -> None:
        for id in ids:
            if timer := self._leaving.pop(id, None):
                timer.stop()
        self.changed.emit()

    def _delete_now(self, id: str) -> None:
        if self._leaving.pop(id, None) and not self.engine.delete(id):
            self._app.say("The file is in use, so it wasn't deleted")
        self.changed.emit()

    def remove_channel(self, channel: Channel) -> None:
        from tunelink.media.channels import FoundChannel

        self.engine.remove_channel(channel.id)

        def bring_back() -> None:
            self.engine.add_channel(FoundChannel(channel.id, channel.name, channel.picture))
            if channel.chosen:
                self.engine.choose(channel.id, channel.kind, channel.sources, channel.words)

        self._app.say(
            f"Removed {channel.name}. Its downloaded episodes stay.",
            bring_back,
        )

    def stop(self) -> None:
        for id in list(self._leaving):
            self._delete_now(id)
        self.engine.stop()

    def join(self) -> None:
        self.engine.join()


def day_text(at_ms: int, now_ms: int) -> str:
    """today, yesterday, tomorrow, 27 December or 3 January 2025"""
    then, now = datetime.fromtimestamp(at_ms / 1000), datetime.fromtimestamp(now_ms / 1000)
    days = (then.date() - now.date()).days
    if days in (-1, 0, 1):
        return ("yesterday", "today", "tomorrow")[days + 1]
    near = abs(at_ms - now_ms) < 180 * DAY_MS
    return f"{then.day} {then:%B}" if near else f"{then.day} {then:%B} {then.year}"


def age_text(at_ms: int, now_ms: int) -> str:
    """3 years ago, for a date of which nothing better is known."""
    days = max(0, now_ms - at_ms) / DAY_MS
    for unit, length in (("year", 365), ("month", 30), ("week", 7), ("day", 1), ("hour", 1 / 24)):
        if (n := int(days / length)) >= 1:
            return f"{n} {unit}{'s' * (n > 1)} ago"
    return "just now"


def time_text(ms: int) -> str:
    """1 h 32 min"""
    hours, minutes = divmod(max(1, round(ms / 60_000)), 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"
