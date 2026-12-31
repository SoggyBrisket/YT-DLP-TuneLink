"""Saving the library to a file and bringing it back, on the settings page."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget

from tunelink.core import backup
from tunelink.core.backup import Backup, BackupError
from tunelink.core.model import Restored
from tunelink.core.podcasts import Channel, Kind, Source
from tunelink.link.manager import COPY_SAVED
from tunelink.media.channels import CHANNEL_ID, PLAYLIST_ID, FoundChannel
from tunelink.media.extras import LRCLIB
from tunelink.media.fetch import checked_most
from tunelink.media.played import checked_keep
from tunelink.media.translate import LANGUAGES

from .art import NO_LIMIT
from .cards import label
from .controller import Controller, songs
from .pages import Button
from .theme import BY_ID, SYSTEM
from .translations import LANGUAGE as TRANSLATE_TO
from .translations import ON as TRANSLATE

log = logging.getLogger(__name__)


def _switch(value: object) -> bool:
    return isinstance(value, bool)


# What goes into the file, and what is accepted from one. No keys, network or plugin permissions.
SETTINGS: dict[str, Callable[[Any], bool]] = {
    "theme": lambda v: isinstance(v, str) and (v == SYSTEM or v in BY_ID),
    "account_songs_an_hour": lambda v: type(v) is int and checked_most(v) == v,
    "account_downloads": _switch,
    "fetch": _switch,
    "fill_waits": _switch,
    "even_volume": _switch,
    "played_songs": lambda v: type(v) is int and checked_keep(v) == v,
    LRCLIB: _switch,
    TRANSLATE: _switch,
    TRANSLATE_TO: LANGUAGES.__contains__,
    COPY_SAVED: _switch,
    "background": _switch,
    "app_updates": _switch,
    "picture_bytes": lambda v: type(v) is int and (v == NO_LIMIT or 10**8 <= v < 2**53),
    "podcasts": lambda v: isinstance(v, dict),  # podcast_desk.checked() reads it
}


def many(n: int, one: str, more: str) -> str:
    return f"1 {one}" if n == 1 else f"{n:,} {more}"


def joined(parts: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(parts[:-1]), parts[-1]]))


class BackupPart(QWidget):
    def __init__(self, app: Controller):
        super().__init__()
        self._app = app
        text = (
            "Saves your songs, playlists, likes and scores, settings and podcast channels to one"
            " file. The music itself isn't in it: songs from YouTube can be downloaded again, and"
            " music files you imported need a copy of their own. Your YouTube sign-in, linked"
            " devices and plugins aren't in it either."
        )
        part = QVBoxLayout(self)
        part.setContentsMargins(0, 0, 0, 0)
        part.setSpacing(10)
        part.addWidget(label(text, "muted", wrap=True))
        self.save = Button("Save a backup…", self._choose_new)
        self.back = Button("Restore a backup…", self._choose_old)
        row = QHBoxLayout()
        row.addWidget(self.save)
        row.addWidget(self.back)
        row.addStretch(1)
        part.addLayout(row)
        text = (
            "Restoring only adds what is missing. Nothing in your library is removed or replaced."
            " A backup from your phone works here too."
        )
        part.addWidget(label(text, "muted", wrap=True))

    def _choose_new(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        first = Path(folder) / f"TuneLink {datetime.now():%Y-%m-%d}{backup.ENDING}"
        name, _ = QFileDialog.getSaveFileName(
            self, "Save a backup", str(first), f"TuneLink backup (*{backup.ENDING})"
        )
        if name:
            self.save_to(Path(name))

    def _choose_old(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        name, _ = QFileDialog.getOpenFileName(
            self, "Restore a backup", folder, "TuneLink backup (*.json);;All files (*)"
        )
        if name:
            self.look_at(Path(name))

    def save_to(self, path: Path) -> None:
        app = self._app
        app.tasks.run(
            lambda _: save(app, path),
            lambda b: app.say(f"Saved {contents(b)} to {path.name}"),
            lambda e: app.say(f"The backup couldn't be saved: {reason(e)}"),
        )

    def look_at(self, path: Path) -> None:
        def failed(e: Exception) -> None:
            self._app.say(
                str(e) if isinstance(e, BackupError) else f"Couldn't read it: {reason(e)}"
            )

        self._app.tasks.run(lambda _: backup.read(path), self._offer, failed)

    def _offer(self, b: Backup) -> None:
        if not self._may_restore(b):
            return
        app = self._app

        def done(back: Restored) -> None:
            channels = restore_channels(app, b.channels)
            settings = restore_settings(app, b)
            app.library_changed.emit()
            app.say(outcome(back, channels, settings))

        def failed(e: Exception) -> None:
            app.say("This backup can't be restored. Nothing was changed.")

        app.tasks.run(lambda _: app.store.restore(b.records), done, failed)

    def _may_restore(self, b: Backup) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Restore a backup")
        box.setText(f"Restore the backup{day(b.made_at)}?")
        box.setInformativeText(
            f"It has {contents(b)}. What is missing here comes back, also what you deleted since"
            " then, and linked devices get it too. Nothing is removed or replaced."
        )
        go = box.addButton("Restore", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is go


def reason(e: Exception) -> str:
    return (e.strerror if isinstance(e, OSError) else None) or "something went wrong"


def day(at_ms: int) -> str:
    try:
        then = datetime.fromtimestamp(at_ms / 1000)
    except (ValueError, OverflowError, OSError):
        return ""
    return f" from {then.day} {then:%B %Y}"


def contents(b: Backup) -> str:
    playlists = many(b.count("playlist"), "playlist", "playlists")
    return f"{songs(b.count('track'))} and {playlists}"


def outcome(back: Restored, channels: int, settings: int) -> str:
    counts = (
        (back.tracks, "song", "songs"),
        (back.playlists, "playlist", "playlists"),
        (back.items, "playlist entry", "playlist entries"),
        (back.votes, "like or dislike", "likes and dislikes"),
        (channels, "podcast channel", "podcast channels"),
        (settings, "setting", "settings"),
    )
    parts = [many(*c) for c in counts if c[0]]
    if not parts:
        return "Nothing was missing, so nothing changed"
    later = ". Settings count from the next start of TuneLink" if settings else ""
    return f"Brought back {joined(parts)}{later}"


def save(app: Controller, path: Path) -> Backup:
    chosen = {name: app.store.setting(name) for name in SETTINGS}
    settings = {name: value for name, value in chosen.items() if value is not None}
    channels = [_channel(c) for c in app.podcasts.engine.store.channels()]
    b = Backup(int(time.time() * 1000), app.store.backup(), settings, channels)
    backup.write(path, b)
    return b


def restore_settings(app: Controller, b: Backup) -> int:
    """Only where nothing was chosen on this PC yet."""
    n = 0
    for name, fits in SETTINGS.items() if b.made_on == "pc" else ():
        if name in b.settings and app.store.setting(name) is None and fits(b.settings[name]):
            app.store.set_setting(name, b.settings[name])
            n += 1
    return n


def _channel(c: Channel) -> dict[str, Any]:
    sources = [[s.id, s.name, s.grows_at_top] for s in c.sources]
    return {
        "id": c.id, "name": c.name, "picture": c.picture,
        "kind": c.kind.value, "sources": sources, "words": c.words, "chosen": c.chosen,
    }  # fmt: skip


def restore_channels(app: Controller, saved: list[Any]) -> int:
    """Those that aren't followed. What counts as an episode comes back if the person chose it."""
    engine, n = app.podcasts.engine, 0
    for c in saved:
        try:
            if not CHANNEL_ID.fullmatch(c["id"]):
                continue
            picture = c["picture"] if str(c["picture"]).startswith("https://") else None
            found = FoundChannel(c["id"], str(c["name"])[:200], picture)
            sources = [Source(id, str(name)[:200], top is True) for id, name, top in c["sources"]]
            kind, words, chosen = Kind(c["kind"]), str(c["words"])[:1000], c["chosen"] is True
            if not all(PLAYLIST_ID.fullmatch(s.id) for s in sources):
                continue
        except (KeyError, TypeError, ValueError):
            log.warning("left out a channel of the backup")
            continue
        if engine.add_channel(found):
            n += 1
            if chosen:
                engine.choose(found.id, kind, sources, words)
    return n
