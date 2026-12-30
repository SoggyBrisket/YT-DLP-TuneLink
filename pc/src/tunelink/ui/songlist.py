"""All songs of an artist, album, EP or single, to choose from before they are downloaded."""

from __future__ import annotations

import threading

from shiboken6 import isValid

from tunelink.core.model import Track
from tunelink.media.pages import Card, Kind
from tunelink.media.songlist import SongList, all_songs
from tunelink.media.ytdlp import Cancelled

from .cards import label
from .controller import Controller, Route, Row, songs
from .pages import Banner, Button, ScrollPage, length_text
from .player import Origin
from .tracklist import TrackList

BYTES_PER_MS = 16  # YouTube's m4a has about 128 kbit/s
LONG_LIST = 10  # songs, from which on the button is below the list too


def size_text(tracks: list[Track]) -> str:
    megabytes = sum(t.duration_ms or 0 for t in tracks) * BYTES_PER_MS / 1_000_000
    if megabytes < 1:
        return ""
    return f"about {megabytes / 1000:.1f} GB" if megabytes >= 1000 else f"about {megabytes:.0f} MB"


class SongListPage(ScrollPage):
    def __init__(self, app: Controller, card: Card):
        super().__init__(app)
        self.card = card
        self.body.setSpacing(14)
        self.banner = Banner(app, "Download all songs")
        self.banner.title.setText(card.title)
        self.banner.show_picture(card.thumbnail_url, card.id)
        self.get = Button("Download", self._download, "primary", "download")
        self.banner.buttons.addWidget(self.get)
        self.banner.buttons.addWidget(Button("Cancel", self._leave))
        self.banner.buttons.addStretch(1)
        self.body.addWidget(self.banner)
        self.found: SongList | None = None
        self.table: TrackList | None = None
        self._left_out: set[str] = set()
        self._cancel = threading.Event()
        app.downloads.batch_changed.connect(self._changed)
        app.library_changed.connect(self._changed)
        self.load()

    def tint(self):
        return self.app.art.tint(self.banner.url, self.banner.seed)

    # --- loading --------------------------------------------------------------------

    def load(self) -> None:
        self.found, self.table = None, None
        self._cancel = cancel = threading.Event()
        self.destroyed.connect(cancel.set)  # nobody would see the answer
        self.get.setEnabled(False)
        self.clear(keep=1)
        self._progress = label("Loading the songs…", "muted")
        self.body.addWidget(self._progress)
        app, card = self.app, self.card

        def show_progress(read: int, total: int | None) -> None:
            if isValid(self) and self._cancel is cancel and self.found is None:
                self._progress.setText(f"Reading album {read + 1:,} of {total:,}…")

        def if_wanted(then):
            return lambda r: then(r) if isValid(self) and self._cancel is cancel else None

        app.tasks.run(
            lambda report: all_songs(app.catalog, card, report, cancel),
            if_wanted(self._arrived),
            if_wanted(self._failed),
            show_progress,
        )

    def _arrived(self, found: SongList) -> None:
        self.found = found
        self.clear(keep=1)
        if found.unread:
            names = ", ".join(found.unread[:4])
            more = f" and {len(found.unread) - 4} more" if len(found.unread) > 4 else ""
            text = f"These couldn't be read, so their songs are missing: {names}{more}."
            self.body.addWidget(label(text, "strong", wrap=True))
            self.body.addWidget(Button("Try again", self.load))
        self.facts = label("", "muted", wrap=True)
        self.body.addWidget(self.facts)
        self.table = TrackList(self.app, has_crosses=True)
        self.table.on_remove = self._remove
        self.body.addWidget(self.table)
        self.get_below = Button("Download", self._download, "primary", "download")
        self.body.addWidget(self.get_below)
        self.refresh()

    def _failed(self, e: Exception) -> None:
        self.clear(keep=1)
        text = "Loading was cancelled." if isinstance(e, Cancelled) else str(e)
        self.notice("music", "The songs couldn't be listed", text,
                    Button("Try again", self.load, "primary"))  # fmt: skip

    # --- the list -------------------------------------------------------------------

    def _is_here(self, id: str) -> bool:
        return bool(self.app.media.find(id)) or self.app.downloads.progress(id) is not None

    def _changed(self) -> None:
        if self.isVisible():  # or showEvent comes back to it
            self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        if self.found is None or self.table is None:
            return
        needed = [s.track for s in self.found.songs
                  if not any(map(self._is_here, (s.track.id, *s.others)))]  # fmt: skip
        tracks = [t for t in needed if t.id not in self._left_out]
        if [r.track for r in self.table.rows] != tracks or not tracks:
            route = Route("songs-of", self.card)
            origin = Origin(self.card.title, route.key, lambda: tracks, online=True)
            self.table.show_rows([Row(t) for t in tracks], origin)
        self.table.setVisible(bool(tracks))
        facts = (songs(len(tracks)), length_text(tracks), size_text(tracks))
        self.banner.facts.setText(" · ".join(filter(None, facts)))
        for button in (self.get, self.get_below):
            button.setText(f"Download {songs(len(tracks))}")
            button.setEnabled(bool(tracks))
        self.get_below.setVisible(len(tracks) > LONG_LIST)
        self.facts.setText(self._explain(len(self.found.songs) - len(needed), bool(tracks)))

    def _explain(self, here: int, any_left: bool) -> str:
        lines = []
        if any_left:
            lines.append("Press ✕ to remove a song, or select several and press Delete.")
            if self.card.kind is Kind.ARTIST:
                lines.append("A song that is on several albums is listed once.")
            if may := self.app.may_use_account():
                lines.append(may)
        elif not self.found.songs:
            lines.append("YouTube Music shows no songs here.")
        elif not here or self._left_out:
            lines.append("Nothing is left to download.")
        if here:
            be = "is" if here == 1 else "are"
            lines.append(f"{songs(here)} {be} on this PC already, or being downloaded.")
        return " ".join(lines)

    def _remove(self, rows: list[Row]) -> None:
        gone = {r.track.id for r in rows}
        self._left_out |= gone
        self.refresh()

        def undo() -> None:
            self._left_out -= gone
            if isValid(self):
                self.refresh()

        self.app.say(f"Removed {songs(len(gone))} from this list", undo)

    def _download(self) -> None:
        if self.table:
            self.app.download_in_turn([r.track for r in self.table.rows])
            self._leave()

    def _leave(self) -> None:
        if self.found is None:
            self._cancel.set()
        self._left_out = set()  # the next time starts with the whole list again
        self.app.open("card", self.card)
