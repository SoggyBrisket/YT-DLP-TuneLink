"""What the pages share: the parts of the app, and everything a person can do with songs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QElapsedTimer, QObject, QTimer, Signal
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox, QWidget

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media.fetch import Resting, checked_most, most_to_keep
from tunelink.media.pages import Card, Catalog
from tunelink.media.played import checked_keep
from tunelink.media.podcasts import Podcasts
from tunelink.media.service import MediaFolder, MediaService, Source

from .art import DISK_BYTES, Art, track_picture
from .downloads import Downloads
from .incoming import Imports
from .player import Origin, Player
from .plugin_desk import PluginDesk
from .podcast_desk import PodcastDesk
from .sleep import SleepTimer
from .tasks import Tasks
from .translations import Translations

MAX_RECENT = 24
FEW_DOWNLOADS = 3  # more than these are told as a list
SETTLE_MS = 800  # while someone skips on faster than this, nothing is fetched


@dataclass(frozen=True)
class Route:
    """A page and what it shows, like a web address."""

    # home, search, library, playlist, card, mine, songs-of, account, devices, settings, playing,
    # podcasts, plugins, plugin or watch
    page: str
    value: Any = None  # the query, an id, Card or Source; for playing "lyrics" or None,
    # for settings the name of a tab or None

    @property
    def key(self) -> str:
        value = self.value
        if self.page in ("playing", "watch", "settings"):
            value = None  # one page, whichever of its sides, episodes or tabs is asked for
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
    offered = Signal(str, str, object)  # a message, a button and what it does
    explained = Signal(str)  # the same, but only if no other message is showing
    opened = Signal(object)  # Route
    extras_changed = Signal(str)  # a song's cover, details or lyrics; its track id
    episode_changed = Signal()  # an episode plays, pauses, or its page is left
    played_changed = Signal(str)  # a song that is played without being saved; its track id

    def __init__(
        self,
        window: QWidget,
        store: Store,
        media: MediaFolder,
        service: MediaService,
        manager: LinkManager,
        catalog: Catalog,
        account: Any,
        podcasts: Podcasts,
    ):
        super().__init__(window)
        self._window = window
        self.store, self.media, self.service, self.manager = store, media, service, manager
        self.catalog, self.account = catalog, account
        self.tasks = Tasks(self, workers=6)
        self.art = Art(media.root.parent / "pictures", self)
        limit = store.setting("picture_bytes")
        self.art.set_limit(DISK_BYTES if limit is None else limit)
        service.fetcher.most = checked_most(store.setting("account_songs_an_hour"))
        service.fetcher.uses_account = store.setting("account_downloads") is not False
        self.extras = service.extras
        self.extras.on_found = self.extras_changed.emit  # comes from another thread
        self.extras_changed.connect(self._use_cover)
        self.library_changed.connect(self._library_changed)
        self._library_changed()
        self.translations = Translations(self)
        self.downloads = Downloads(store, media, service, Tasks(self))
        self.imports = Imports(self, window)
        self.played = service.played
        self.played.keep = checked_keep(store.setting("played_songs"))
        self.played.on_change = self.played_changed.emit  # comes from another thread
        self.played_changed.connect(self._play_what_came)
        self._to_fetch: Track | None = None
        self._last_wish = QElapsedTimer()
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._fetch_now)
        self._to_save: set[str] = set()
        self.player = Player(store, media, manager, self.played, self)
        self.player.fetches = store.setting("fetch") is not False
        self.player.fills = store.setting("fill_waits") is not False
        self.player.set_evens(store.setting("even_volume") is not False)
        self.player.set_volume((store.setting("volume") or 80) / 100)
        self.player.wanted.connect(self._fetch)
        self.player.said.connect(self.say)
        self.player.changed.connect(self._note_recent)
        self.sleep = SleepTimer(self.player, self.say, self)
        podcasts.songs_first = lambda: self.downloads.is_asking
        self.podcasts = PodcastDesk(podcasts, self)
        self.plugins = PluginDesk(self, media.root.parent / "plugins")
        self.downloads.finished.connect(self._downloaded)
        self.downloads.failed.connect(self._download_failed)
        self.downloads.joined.connect(self.library_changed)
        self.downloads.paused.connect(self._downloads_paused)
        self.downloads.ended.connect(self._downloads_ended)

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
        """For playing. It isn't saved and doesn't join the library."""
        quick = self._last_wish.isValid() and self._last_wish.elapsed() < SETTLE_MS
        self._last_wish.start()
        self._to_fetch = track
        if quick:
            self._settle.start(SETTLE_MS)
        else:
            self._fetch_now()

    def _fetch_now(self) -> None:
        self._settle.stop()
        track, self._to_fetch = self._to_fetch, None
        if track is None or track.id not in self.player.wants:
            return
        if self.downloads.is_running(track.id):
            return  # it plays when that is done
        if self.played.get(track).can_play:
            self.player.arrived(track)

    def _play_what_came(self, track_id: str) -> None:
        copy = self.played.find(track_id)
        if copy is None:
            return
        if copy.can_play:
            self.player.arrived(copy.track)
        elif not copy.error:
            pass  # it is held back, which the player bar shows
        else:
            self._note_refusal(copy.error)
            if self._is_awaited(track_id) or not self._is_playing(track_id):
                self._gone(copy.track, copy.error)
        self.player.changed.emit()

    def _note_refusal(self, e: Exception | None) -> None:
        """New episodes would be refused as well. An account that rests says nothing about them."""
        if getattr(e, "refused", False) and not isinstance(e, Resting):
            self.podcasts.engine.leave_alone()

    def _is_awaited(self, track_id: str) -> bool:
        return self.player.awaited is not None and self.player.awaited.id == track_id

    def _is_playing(self, track_id: str) -> bool:
        return self.player.track is not None and self.player.track.id == track_id

    def _downloaded(self, track: Track) -> None:
        self.player.arrived(track)
        if track.id in self._to_save:
            self._to_save.discard(track.id)
            self.say(f"Saved “{track.title}” to your library")
        self.player.changed.emit()

    def _download_failed(self, track: Track, e: Exception | None) -> None:
        self._to_save.discard(track.id)
        self._note_refusal(e)
        if self._is_awaited(track.id) or not self.downloads.was_in_batch(track):
            self._gone(track, e)
        self.player.changed.emit()

    def _downloads_paused(self, track: Track) -> None:
        if self._is_awaited(track.id):
            self._fetch(track)  # playing doesn't have to wait
        self.say(str(self.downloads.batch))

    def _downloads_ended(self) -> None:
        batch = self.downloads.batch
        if batch.sign_in:
            self.offered.emit(str(batch), "Sign in", lambda: self.open("settings", "account"))

    def _gone(self, track: Track, e: Exception | None) -> None:
        self.player.gone(track, str(e) if e else None, getattr(e, "refused", False))
        if getattr(e, "sign_in", False):
            text = f"Couldn't get “{track.title}”: {e}"
            self.offered.emit(text, "Sign in", lambda: self.open("settings", "account"))

    def held_for(self, track: Track) -> float:
        """Seconds until YouTube starts to give a song that is on its way."""
        copy = self.played.find(track.id)
        return copy.held_for if copy else 0

    def is_unsaved(self, track: Track) -> bool:
        """It is only here for a while, because it was played."""
        copy = self.played.find(track.id)
        return bool(copy and not copy.error and not self.media.find(track.id))

    def save(self, track: Track) -> None:
        """Keeps a song that was played."""
        if self.is_unsaved(track):
            self._to_save.add(track.id)
        self.download([track])
        self.player.changed.emit()

    def _save_copies(self, tracks: list[Track]) -> None:
        """What someone likes or puts into the library is saved if it is here anyway. So it never
        has to be fetched a second time."""
        started = [self.downloads.start(t) for t in tracks if self.is_unsaved(t)]
        if any(started):
            self.player.changed.emit()

    def _note_recent(self) -> None:
        t = self.player.track
        self.played.only(self.player.wants)
        if t is None or self.player.loading or self.player.filling:
            return
        self.played.heard(t.id)
        if self.is_unsaved(t) and not self.store.setting("told_unsaved"):
            self.explained.emit("Songs you play are only kept for a while. Press Save to keep one.")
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
        if like:
            self._save_copies(tracks)
        what = f"“{tracks[0].title}”" if len(tracks) == 1 else songs(len(tracks))
        now = f", score {scores[0]}" if len(tracks) == 1 else ""
        self.say(f"{'Liked' if like else 'Disliked'} {what}{now}")

    def add_to_library(self, tracks: list[Track]) -> None:
        tracks = _once(tracks)
        for t in tracks:
            self.store.add_track(t)
        self._save_copies(tracks)
        self.library_changed.emit()
        self.say(f"Added {songs(len(tracks))} to your library")

    def add_to_playlist(self, id: str, tracks: list[Track]) -> None:
        for t in tracks:
            self.store.add_to_playlist(id, t)
        self._save_copies(_once(tracks))
        self.library_changed.emit()
        self.say(f"Added {songs(len(tracks))} to “{self.playlist_name(id)}”")

    def download(self, tracks: list[Track]) -> None:
        if len(tracks) > FEW_DOWNLOADS:
            self.download_in_turn(tracks)
        elif self.downloads.start_all(tracks, first=True):
            self.library_changed.emit()
            batch = self.downloads.batch
            if batch and batch.paused_until:
                self.say(str(batch))

    def download_in_turn(self, tracks: list[Track]) -> None:
        if n := self.downloads.start_all(tracks):
            text = f"Downloading {songs(n)}, one after the other"
            if may := self.may_use_account():
                text += f". {may}"
            self.say(text)

    def may_use_account(self) -> str:
        """What to tell before many songs are downloaded, if they may use the account."""
        fetcher = self.service.fetcher
        if self.account.state != "signed_in" or not fetcher.uses_account:
            return ""
        return (
            "If YouTube wants a sign-in for a song, your account is used for it, for at most"
            f" {most_to_keep(fetcher.most)} songs an hour."
        )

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

    def is_excluded(self, id: str) -> bool:
        return any(p.excluded for p in self.store.playlists() if p.id == id)

    def exclude_playlist(self, id: str, excluded: bool) -> None:
        self.store.exclude_playlist(id, excluded)
        self.library_changed.emit()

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
        exclude = menu.addAction("Exclude from library shuffle")
        exclude.setCheckable(True)
        exclude.setChecked(self.is_excluded(id))
        exclude.triggered.connect(lambda on: self.exclude_playlist(id, on))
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
