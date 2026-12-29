"""What the pages share: the parts of the app, and everything a person can do with songs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox, QWidget

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media.pages import Card, Catalog
from tunelink.media.service import MediaFolder, MediaService, Source

from .art import Art, track_picture
from .downloads import Downloads
from .player import Origin, Player
from .tasks import Tasks

MAX_RECENT = 24
FEW_DOWNLOADS = 3  # more than these go one after the other


@dataclass(frozen=True)
class Route:
    """A page and what it shows, like a web address."""

    # home, search, library, playlist, card, mine, songs-of, account, devices, settings or playing
    page: str
    value: Any = None  # the query, playlist id, Card or Source; for playing "lyrics" or None

    @property
    def key(self) -> str:
        value = self.value
        if self.page == "playing":
            value = None  # one page, whichever of its sides is asked for
        elif isinstance(value, Card):
            value = f"{value.source.name}:{value.id}"
        elif isinstance(value, Source):
            value = value.name
        return f"{self.page}:{value or ''}"


@dataclass(frozen=True)
class Row:
    track: Track
    item_id: str | None = None  # set when the row is an entry in one of our playlists


def songs(n: int) -> str:
    return "1 song" if n == 1 else f"{n:,} songs"


class Controller(QObject):
    library_changed = Signal()  # songs or playlists
    scores_changed = Signal()
    said = Signal(str, object)  # a message, and a function that undoes it or None
    opened = Signal(object)  # Route
    extras_changed = Signal(str)  # a song's cover, details or lyrics; its track id

    def __init__(
        self,
        window: QWidget,
        store: Store,
        media: MediaFolder,
        service: MediaService,
        manager: LinkManager,
        catalog: Catalog,
        account: Any,
    ):
        super().__init__(window)
        self._window = window
        self.store, self.media, self.service, self.manager = store, media, service, manager
        self.catalog, self.account = catalog, account
        self.tasks = Tasks(self, workers=6)
        self.art = Art(media.root.parent / "pictures", self)
        self.extras = service.extras
        self.extras.on_found = self.extras_changed.emit  # comes from another thread
        self.extras_changed.connect(self._use_cover)
        self.library_changed.connect(self._library_changed)
        self._library_changed()
        self.downloads = Downloads(store, media, service, Tasks(self))
        self.player = Player(store, media, manager, self)
        self.player.fetches = store.setting("fetch") is not False
        self.player.set_volume((store.setting("volume") or 80) / 100)
        self.player.wanted.connect(self._fetch)
        self.player.said.connect(self.say)
        self.player.changed.connect(self._note_recent)
        self.downloads.finished.connect(self.player.arrived)
        self.downloads.failed.connect(self._download_failed)
        self.downloads.joined.connect(self.library_changed)

    def say(self, text: str, undo: Callable[[], None] | None = None) -> None:
        self.said.emit(text, undo)

    def open(self, page: str, value: Any = None) -> None:
        self.opened.emit(Route(page, value))

    # --- covers and lyrics ----------------------------------------------------------

    def _library_changed(self) -> None:
        saved = {c.track_id: c for c in self.store.covers()}
        pictures = {}
        for t in self.store.tracks():
            path = self.media.covers.path_of(saved.get(t.id))
            if path and (url := track_picture(t)):
                pictures[url] = path
        self.art.use(pictures)
        self.extras.look_again()

    def _use_cover(self, track_id: str) -> None:
        track, path = self.store.track(track_id), self.media.covers.find(track_id)
        if track and path and (url := track_picture(track)):
            self.art.add(url, path)

    # --- playing --------------------------------------------------------------------

    def _fetch(self, track: Track) -> None:
        if self.downloads.start(track):
            self.library_changed.emit()  # a song that is downloaded is in the library too

    def _download_failed(self, track: Track, e: Exception | None) -> None:
        playing = self.player.track
        waits = self.player.loading and playing is not None and playing.id == track.id
        if waits or not self.downloads.was_in_batch(track):
            self.player.gone(track, str(e) if e else None)

    def _note_recent(self) -> None:
        t = self.player.track
        if t is None or self.player.loading:
            return
        recent = self.store.setting("recent") or []
        if recent[:1] != [t.id]:
            recent = [t.id, *(id for id in recent if id != t.id)][:MAX_RECENT]
            self.store.set_setting("recent", recent)

    def play_all(self, tracks: list[Track], at: int, origin: Origin) -> None:
        if tracks:
            self.player.play(tracks, at, origin)

    # --- songs ----------------------------------------------------------------------

    def vote(self, tracks: list[Track], like: bool) -> None:
        tracks = _once(tracks)
        saved = {t.id for t in self.store.tracks()}
        if like and any(t.id not in saved for t in tracks):
            for t in tracks:
                self.store.add_track(t)  # liking a song you found keeps it
            self.library_changed.emit()
        try:
            scores = [self.store.vote(t.id, like) for t in tracks]
        except KeyError:
            self.say("Only songs in your library can be disliked")
            return
        self.scores_changed.emit()
        what = f"“{tracks[0].title}”" if len(tracks) == 1 else songs(len(tracks))
        now = f", score {scores[0]}" if len(tracks) == 1 else ""
        self.say(f"{'Liked' if like else 'Disliked'} {what}{now}")

    def add_to_library(self, tracks: list[Track]) -> None:
        tracks = _once(tracks)
        for t in tracks:
            self.store.add_track(t)
        self.library_changed.emit()
        self.say(f"Added {songs(len(tracks))} to your library")

    def add_to_playlist(self, id: str, tracks: list[Track]) -> None:
        for t in tracks:
            self.store.add_to_playlist(id, t)
        self.library_changed.emit()
        self.say(f"Added {songs(len(tracks))} to “{self.playlist_name(id)}”")

    def download(self, tracks: list[Track]) -> None:
        if len(tracks) > FEW_DOWNLOADS:
            self.download_in_turn(tracks)
        elif any([self.downloads.start(t) for t in tracks]):
            self.library_changed.emit()

    def download_in_turn(self, tracks: list[Track]) -> None:
        if n := self.downloads.start_all(tracks):
            self.say(f"Downloading {songs(n)}, one after the other")

    def remove(self, rows: list[Row]) -> None:
        """From the library, or from the playlist these rows are entries of."""
        if not rows:
            return
        if rows[0].item_id is None:
            removed = {r.track.id: self.store.remove_track(r.track.id) for r in rows}

            def undo() -> None:
                for id, items in removed.items():
                    self.store.restore_track(id, items)

            where = "your library and playlists"
        else:
            for r in rows:
                self.store.remove_item(r.item_id)

            def undo() -> None:
                for r in rows:
                    self.store.restore_item(r.item_id)

            where = "this playlist"
        self.library_changed.emit()
        self.say(f"Removed {songs(len(rows))} from {where}", self._then_refresh(undo))

    def _then_refresh(self, undo: Callable[[], None]) -> Callable[[], None]:
        def run() -> None:
            undo()
            self.library_changed.emit()

        return run

    # --- playlists ------------------------------------------------------------------

    def playlist_name(self, id: str) -> str | None:
        return next((p.name for p in self.store.playlists() if p.id == id), None)

    def _ask_name(self, title: str, current: str = "") -> str | None:
        name, ok = QInputDialog.getText(self._window, title, "Playlist name:", text=current)
        return name if ok and name.strip() else None

    def new_playlist(self, tracks: list[Track] | None = None, name: str = "") -> None:
        name = self._ask_name("New playlist", name)
        if name is None:
            return
        try:
            id = self.store.create_playlist(name)
        except ValueError as e:
            QMessageBox.warning(self._window, "New playlist", str(e))
            return
        if tracks:
            self.add_to_playlist(id, tracks)
        else:
            self.library_changed.emit()
            self.open("playlist", id)

    def rename_playlist(self, id: str) -> None:
        name = self._ask_name("Rename playlist", self.playlist_name(id) or "")
        if name is None:
            return
        try:
            self.store.rename_playlist(id, name)
        except ValueError as e:
            QMessageBox.warning(self._window, "Rename playlist", str(e))
        self.library_changed.emit()

    def delete_playlist(self, id: str) -> None:
        name = self.playlist_name(id)
        self.store.delete_playlist(id)
        self.library_changed.emit()
        undo = self._then_refresh(lambda: self.store.restore_playlist(id))
        self.say(f"Deleted “{name}”", undo)

    def playlist_menu(self, id: str, parent: QWidget) -> QMenu:
        menu = QMenu(parent)
        menu.addAction("Rename…", lambda: self.rename_playlist(id))
        menu.addAction("Delete playlist", lambda: self.delete_playlist(id))
        return menu

    # --- menus ----------------------------------------------------------------------

    def song_menu(self, rows: list[Row], parent: QWidget, more: Callable[[QMenu], None]) -> QMenu:
        """more adds what only makes sense on the page the menu is opened from."""
        menu = QMenu(parent)
        tracks = [r.track for r in rows]
        if not tracks:
            return menu
        menu.addAction("Play next", lambda: self._queue(tracks, first=True))
        menu.addAction("Add to queue", lambda: self._queue(tracks, first=False))
        menu.addSeparator()
        saved = {t.id for t in self.store.tracks()}
        if any(t.id not in saved for t in tracks):
            menu.addAction("Add to library", lambda: self.add_to_library(tracks))
        self.add_to_menu(menu, tracks)
        if any(self.downloads.progress(t.id) is not None for t in tracks):
            menu.addAction("Cancel download", lambda: [self.downloads.cancel(t.id) for t in tracks])
        elif any(t.video_id and self.media.find(t.id) is None for t in tracks):
            menu.addAction("Download", lambda: self.download(tracks))
        menu.addSeparator()
        menu.addAction("Like", lambda: self.vote(tracks, True))
        if all(t.id in saved for t in tracks):
            menu.addAction("Dislike", lambda: self.vote(tracks, False))
        more(menu)
        return menu

    def add_to_menu(self, menu: QMenu, tracks: list[Track], new_name: str = "") -> None:
        add = menu.addMenu("Add to playlist")
        for p in self.store.playlists():
            add.addAction(
                p.name.replace("&", "&&"), lambda id=p.id: self.add_to_playlist(id, tracks)
            )
        add.addSeparator()
        add.addAction("New playlist…", lambda: self.new_playlist(tracks, new_name))

    def _queue(self, tracks: list[Track], first: bool) -> None:
        (self.player.add_next if first else self.player.add_last)(tracks)
        self.say(f"Added {songs(len(tracks))} to the queue")


def _once(tracks: list[Track]) -> list[Track]:
    return list({t.id: t for t in tracks}.values())  # a playlist can hold a song twice
