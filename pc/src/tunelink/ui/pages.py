"""The pages: home, search, library, playlists, albums, artists and the YouTube account."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from tunelink.core.model import Track
from tunelink.media.account import AccountError
from tunelink.media.pages import Card, Kind, Page, Shelf
from tunelink.media.service import Source

from .art import first_picture, track_picture
from .cards import Picture, Switch, Tile, TileGrid, card_tile, label, role
from .controller import Controller, Route, Row, songs
from .icons import IconButton, draw
from .icons import pixmap as icon_pixmap
from .incoming import ImportLine
from .player import Origin, library_origin
from .playerbar import Elided
from .theme import PAGE_MARGIN, look, plain
from .tracklist import TrackList

FEW_SONGS = 6
MAX_SEARCHES = 10
EXCLUDE_HELP = (
    "Keeps these songs out of what TuneLink picks from your whole library."
    " They still play from this playlist, from others they are in, and when you pick them."
)


class Button(QPushButton):
    def __init__(self, text: str, action: Callable[[], Any], style: str = "", icon: str = ""):
        super().__init__(text)
        role(self, style)
        self._style, self._icon = style, icon
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda: action())
        look.changed.connect(self._paint_icon)
        self._paint_icon()

    def _paint_icon(self) -> None:
        if self._icon:
            colour = look.theme.on_accent if self._style == "primary" else look.theme.text
            self.setIcon(QIcon(icon_pixmap(self._icon, colour, 18, 2.0)))


class ShortButton(Button):
    """A button that ends its text in … when there is no room for all of it."""

    def __init__(self, text: str, action: Callable[[], Any]):
        super().__init__(text, action)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setAccessibleName(text)

    def minimumSizeHint(self) -> QSize:
        return QSize(80, super().minimumSizeHint().height()).boundedTo(self.sizeHint())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        short = self.width() < self.sizeHint().width()
        self.setToolTip(plain(self.text()) if short else "")

    def paintEvent(self, event) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        room = self.width() - (self.sizeHint().width() - self._wide(self.text()))
        if self._wide(self.text()) > room:
            option.text = self.fontMetrics().elidedText(
                self.text(), Qt.TextElideMode.ElideRight, room
            )
        QStylePainter(self).drawControl(QStyle.ControlElement.CE_PushButton, option)

    def _wide(self, text: str) -> int:
        return self.fontMetrics().horizontalAdvance(text)


def empty(layout: QVBoxLayout, keep: int = 0) -> None:
    """Remove all but the first few things in it."""
    while layout.count() > keep:
        if w := layout.takeAt(keep).widget():
            w.hide()
            w.deleteLater()


def length_text(tracks: list[Track]) -> str:
    minutes = round(sum(t.duration_ms or 0 for t in tracks) / 60_000)
    if minutes < 1:
        return ""
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


class ScrollPage(QScrollArea):
    """A page that scrolls as one, like a web page."""

    # The most that its contents take, for pages of text. Boxes in it mustn't have a maximum width
    # of their own: Qt then works out their height as if they were as wide as the page, and cuts
    # their texts off.
    widest: int | None = None

    def __init__(self, app: Controller):
        super().__init__()
        self.app = app
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inside = QWidget()
        inside.setObjectName("page")
        # Not body.setAlignment(AlignTop): that never gives it more height than its texts would need
        # on a wide page, and cuts them off on a narrow one.
        whole = QVBoxLayout(inside)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        self.body = QVBoxLayout()
        whole.addLayout(self.body)
        whole.addStretch(1)
        self.body.setContentsMargins(PAGE_MARGIN, 24, PAGE_MARGIN, 32)
        self.body.setSpacing(20)
        self.setWidget(inside)
        self.into = self.body  # where shelves and notices are added

    def resizeEvent(self, event) -> None:
        if self.widest:
            spare = self.viewport().width() - PAGE_MARGIN - self.widest
            self.body.setContentsMargins(PAGE_MARGIN, 24, max(PAGE_MARGIN, spare), 32)
        super().resizeEvent(event)

    def tint(self) -> Any:
        """The colour at the top of the page, or None."""
        return None

    def refresh(self) -> None:
        """The library changed."""

    def clear(self, keep: int = 0) -> None:
        empty(self.body, keep)

    def work(self, job: Callable[[], Any], done: Callable, failed: Callable) -> None:
        """Do slow work, and drop the answer if this page is gone by then."""

        def only_if_here(then: Callable) -> Callable:
            return lambda result: then(result) if isValid(self) else None

        self.app.tasks.run(lambda _: job(), only_if_here(done), only_if_here(failed))

    # --- parts ----------------------------------------------------------------------

    def tile(self, card: Card, mine: bool = False) -> Tile:
        page = "mine" if mine and card.kind in (Kind.PLAYLIST, Kind.MIX) else "card"
        return card_tile(
            card, lambda: self.app.open(page, card), lambda: self._play_card(card, page)
        )

    def _play_card(self, card: Card, page: str) -> None:
        self.app.say(f"Opening “{card.title}”…")

        def play(found: Page) -> None:
            if not found.tracks:
                self.app.say(f"“{card.title}” has no songs that can play")
                return
            tracks = list(found.tracks)
            origin = Origin(card.title, Route(page, card).key, lambda: tracks, online=True)
            self.app.play_all(tracks, 0, origin)

        def job() -> Page:
            try:
                return fetch(self.app, card, page)
            except AccountError:
                if page == "mine" and (saved := self.app.account.saved_page(card)):
                    return saved.content
                raise

        self.work(job, play, lambda e: self.app.say(f"Couldn't open “{card.title}”: {e}"))

    def track_tile(self, tracks: list[Track], n: int, origin: Origin, wide: bool = False) -> Tile:
        t = tracks[n]

        def play() -> None:
            self.app.play_all(tracks, n, origin)

        return Tile(t.title, ", ".join(t.artists), track_picture(t), t.id, play, play,
                    "video" if wide else "music", wide=wide)  # fmt: skip

    def shelf(self, title: str, tiles: list[Tile], one_row: bool = True) -> TileGrid:
        grid = TileGrid(self.app.art, title, tiles, one_row)
        self.into.addWidget(grid)
        return grid

    def add_shelves(self, shelves: list[Shelf] | tuple[Shelf, ...], mine: bool = False) -> None:
        for s in shelves:
            tracks = list(s.tracks)
            origin = Origin(s.title, "", lambda tracks=tracks: tracks, online=True)
            tiles = [self.tile(c, mine) for c in s.cards]
            tiles += [self.track_tile(tracks, n, origin) for n in range(len(tracks))]
            if tiles:
                self.shelf(s.title, tiles, one_row=not mine or not s.title.startswith("Your "))

    def notice(
        self, glyph: str, title: str, text: str, action: QPushButton | None = None
    ) -> QWidget:
        """Says why there is nothing here, and what to do about it."""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 64, 0, 32)
        layout.setSpacing(10)
        middle = Qt.AlignmentFlag.AlignHCenter
        layout.addWidget(_Glyph(glyph), 0, middle)
        layout.addWidget(label(title, "section"), 0, middle)
        words = label(text, "muted", wrap=True)
        words.setAlignment(middle)
        words.setFixedWidth(440)
        words.setMinimumHeight(words.heightForWidth(440))
        layout.addWidget(words, 0, middle)
        if action:
            layout.addSpacing(6)
            layout.addWidget(action, 0, middle)
        self.into.addWidget(box)
        return box


class Choice(QComboBox):
    def wheelEvent(self, event) -> None:
        event.ignore()  # it scrolls the page, and must not change the choice on the way

    def paintEvent(self, event) -> None:
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = self.fontMetrics().elidedText(
            self.currentText(), Qt.TextElideMode.ElideRight, self.width() - 46
        )
        p = QStylePainter(self)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        middle = (self.height() - 16) // 2
        draw(p, "down", look.theme.muted, self.width() - 26, middle, 16)


class _Glyph(QWidget):
    def __init__(self, name: str):
        super().__init__()
        self._name = name
        self.setFixedSize(56, 56)
        look.changed.connect(self.update)

    def paintEvent(self, event) -> None:
        draw(QPainter(self), self._name, look.theme.muted, 4, 4, 48)


def fetch(app: Controller, card: Card, page: str, refresh: bool = False) -> Page:
    """Blocks. The account answers from what it kept, unless refresh asks YouTube again."""
    if page == "mine":
        return app.account.open(card, refresh=refresh)
    return app.catalog.open(card)


def updated_text(at: float, now: datetime | None = None) -> str:
    then, now = datetime.fromtimestamp(at), now or datetime.now()
    days = (now.date() - then.date()).days
    if days <= 0:
        return f"Updated today at {then:%H:%M}"
    if days == 1:
        return f"Updated yesterday at {then:%H:%M}"
    return f"Updated {then.day} {then:%B}"


# --- home ---------------------------------------------------------------------------


class HomePage(ScrollPage):
    def __init__(self, app: Controller):
        super().__init__(app)
        self._shown: object = None
        app.scores_changed.connect(self.refresh)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        if self._shown is not None and not self.isVisible():
            return  # showEvent comes back to it
        store = self.app.store
        known = {t.id: t for t in store.tracks()}
        played = {t.id: t for t in self.app.played.tracks()} | known
        recent = [played[id] for id in store.setting("recent") or [] if id in played][:12]
        scores = store.scores()
        liked = sorted((t for t in known.values() if scores.get(t.id, 0) > 0),
                       key=lambda t: -scores[t.id])[:12]  # fmt: skip
        lists = store.playlists()
        state = (list(known), recent, liked, lists, time.localtime().tm_hour)
        if state == self._shown:
            return
        self._shown = state
        self.clear()
        hour = time.localtime().tm_hour
        part = "morning" if 4 <= hour < 12 else "afternoon" if 12 <= hour < 18 else "evening"
        self.body.addWidget(label(f"Good {part}", "display"))
        if not known and not lists and not recent:
            self.notice(
                "search", "Find your first song",
                "Search YouTube Music and YouTube. Songs you save or add are kept in your library.",
                Button("Search", lambda: self.app.open("search"), "primary"),
            )  # fmt: skip
            return
        for title, tracks in (("Recently played", recent), ("Songs you like most", liked)):
            origin = Origin(title, "", lambda tracks=tracks: tracks)
            tiles = [self.track_tile(tracks, n, origin) for n in range(len(tracks))]
            if tiles:
                self.shelf(title, tiles)
        if lists:
            self.shelf(
                "Your playlists", [self._playlist(p.id, p.name, p.track_count) for p in lists]
            )
        if not recent and not liked:
            tracks = list(known.values())[:12]
            origin = library_origin(self.app.store)
            tiles = [self.track_tile(tracks, n, origin) for n in range(len(tracks))]
            self.shelf("In your library", tiles)

    def _playlist(self, id: str, name: str, count: int) -> Tile:
        tracks = [i.track for i in self.app.store.items(id)]

        def play() -> None:
            now = [i.track for i in self.app.store.items(id)]
            self.app.play_all(now, 0, playlist_origin(self.app, id))

        return Tile(name, songs(count), first_picture(tracks), id,
                    lambda: self.app.open("playlist", id), play if tracks else None,
                    "playlist")  # fmt: skip


def playlist_origin(app: Controller, id: str) -> Origin:
    def tracks() -> list[Track]:
        if app.playlist_name(id) is None:
            return []  # it was deleted meanwhile
        return [i.track for i in app.store.items(id)]

    return Origin(app.playlist_name(id) or "", f"playlist:{id}", tracks)


# --- search -------------------------------------------------------------------------


class SearchPage(ScrollPage):
    """Results in sections that fill in as they arrive."""

    def __init__(self, app: Controller, query: str | None):
        super().__init__(app)
        self.query = query
        self.songs: list[Track] = []
        self.videos: list[Track] = []
        self.shelves: list[Shelf] = []
        self.errors: dict[str, str] = {}
        self._waiting: set[str] = set()
        self.show_only: str = "All"
        if not query:
            self._show_start()
            return
        self._chips = QButtonGroup(self)
        row = QHBoxLayout()
        row.setSpacing(8)
        for name in ("All", Source.YOUTUBE_MUSIC.value, Source.YOUTUBE.value):
            chip = Button(name, lambda name=name: self._choose(name), "chip")
            chip.setCheckable(True)
            chip.setChecked(name == "All")
            self._chips.addButton(chip)
            row.addWidget(chip)
        row.addStretch(1)
        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(14)
        top_layout.addWidget(label(f"Results for “{query}”", "heading"))
        top_layout.addLayout(row)
        self.body.addWidget(top)
        # A part is only built anew when its own results arrive, so the others stay as they are
        # under the person's hands.
        self._parts: dict[str, QVBoxLayout] = {}
        for name in ("songs", "shelves", "videos", "notes"):
            box = QWidget()
            self._parts[name] = QVBoxLayout(box)
            self._parts[name].setContentsMargins(0, 0, 0, 0)
            self._parts[name].setSpacing(self.body.spacing())
            self.body.addWidget(box)
        self.search()

    def _show_start(self) -> None:
        self.body.addWidget(label("Search", "heading"))
        past = self.app.store.setting("searches") or []
        if not past:
            self.notice("search", "Search YouTube Music and YouTube",
                        "Type a song, an artist or an album in the box at the top, or paste the"
                        " link of a public playlist.")  # fmt: skip
            return
        hint = "You can also paste the link of a public playlist into the box at the top."
        self.body.addWidget(label(hint, "muted", wrap=True))
        self.body.addWidget(label("Recent searches", "section"))
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        for words in past:
            again = Button(
                words.replace("&", "&&"), lambda w=words: self.app.open("search", w), "link"
            )
            layout.addWidget(again, 0, Qt.AlignmentFlag.AlignLeft)
        clear = Button("Clear recent searches", self._forget)
        layout.addSpacing(10)
        layout.addWidget(clear, 0, Qt.AlignmentFlag.AlignLeft)
        self.body.addWidget(box)

    def _forget(self) -> None:
        self.app.store.set_setting("searches", [])
        self.clear()
        self._show_start()

    def search(self) -> None:
        past = [w for w in self.app.store.setting("searches") or [] if w != self.query]
        self.app.store.set_setting("searches", [self.query, *past][:MAX_SEARCHES])
        self.errors.clear()
        self._waiting = {"songs", "shelves", "videos"}
        service, query = self.app.service, self.query
        jobs = {
            "songs": lambda: service.search(query, Source.YOUTUBE_MUSIC),
            "shelves": lambda: self.app.catalog.search(query),
            "videos": lambda: service.search(query, Source.YOUTUBE),
        }
        for name, job in jobs.items():
            self.work(job, lambda found, name=name: self._found(name, found),
                      lambda e, name=name: self._failed(name, e))  # fmt: skip
        self._show("notes")

    def _found(self, name: str, found: list) -> None:
        setattr(self, name, found)
        self._waiting.discard(name)
        self._show(name, "notes")

    def _failed(self, name: str, e: Exception) -> None:
        self.errors[name] = str(e)
        self._waiting.discard(name)
        self._show("notes")

    def _choose(self, name: str) -> None:
        self.show_only = name
        self.verticalScrollBar().setValue(0)
        self._show(*self._parts)

    def _list(self, title: str, tracks: list[Track], source: Source) -> None:
        few = self.show_only == "All"
        top = QWidget()
        row = QHBoxLayout(top)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(label(title, "section"), 1)
        if few and len(tracks) > FEW_SONGS:
            more = Button("Show all", lambda: self._press(source.value), "link")
            row.addWidget(more)
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(top)
        table = TrackList(self.app, headed=not few)
        shown = tracks[:FEW_SONGS] if few else tracks
        origin = Origin(f"“{self.query}”", Route("search", self.query).key, lambda: tracks, True)
        table.show_rows([Row(t) for t in shown], origin)
        layout.addWidget(table)
        self.into.addWidget(box)

    def _press(self, name: str) -> None:
        next(b for b in self._chips.buttons() if b.text() == name).click()

    def lists(self) -> list[TrackList]:
        return [t for t in self.findChildren(TrackList) if t.isVisibleTo(self)]

    def _show(self, *names: str) -> None:
        music = self.show_only != Source.YOUTUBE.value
        youtube = self.show_only != Source.YOUTUBE_MUSIC.value
        for name in names:
            self.into = self._parts[name]
            empty(self.into)
            if name == "songs" and music and self.songs:
                self._list("Songs", self.songs, Source.YOUTUBE_MUSIC)
            elif name == "shelves" and music:
                self.add_shelves(self.shelves)
            elif name == "videos" and youtube and self.videos:
                self._show_videos()
            elif name == "notes":
                self._notes(music, youtube)
            self.into.parentWidget().setVisible(self.into.count() > 0)
        self.into = self.body

    def _show_videos(self) -> None:
        if self.show_only != "All":
            self._list("Videos", self.videos, Source.YOUTUBE)
            return
        videos = self.videos
        origin = Origin(f"“{self.query}” on YouTube", "", lambda: videos, True)
        tiles = [self.track_tile(videos, n, origin, wide=True) for n in range(len(videos))]
        self.shelf("Videos on YouTube", tiles)

    def _notes(self, music: bool, youtube: bool) -> None:
        waiting = self._waiting & ({"songs", "shelves"} if music else set())
        waiting |= self._waiting & ({"videos"} if youtube else set())
        anything = (music and (self.songs or self.shelves)) or (youtube and self.videos)
        if waiting:
            self.into.addWidget(
                label("Searching…" if not anything else "Searching for more…", "muted")
            )
            return
        wrong = {e for name, e in self.errors.items()
                 if (youtube if name == "videos" else music)}  # fmt: skip
        if anything:
            if wrong:
                text = f"Some results are missing: {'; '.join(sorted(wrong))}"
                self.into.addWidget(label(text, "muted", wrap=True))
        elif wrong:
            again = Button("Try again", self.search, "primary")
            self.notice("search", "The search didn't work", "\n".join(sorted(wrong)), again)
        else:
            self.notice("search", f"Nothing found for “{self.query}”",
                        "Check the spelling, or try fewer words.")  # fmt: skip


# --- songs: library, playlists, and pages from YouTube ------------------------------


class Banner(QWidget):
    """The top of a page about one thing: picture, kind, name, facts and buttons."""

    def __init__(self, app: Controller, kind: str, glyph: str = "music"):
        super().__init__()
        self.picture = Picture(app.art, 168, glyph, 10)
        self.kind = label(kind, "muted")
        self.title = Elided(34, 700)
        self.facts = label("", "muted", wrap=True)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(10)
        words = QVBoxLayout()
        words.setSpacing(4)
        words.addStretch(1)
        for w in (self.kind, self.title, self.facts):
            words.addWidget(w)
        words.addSpacing(12)
        words.addLayout(self.buttons)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 4)
        layout.setSpacing(24)
        layout.addWidget(self.picture, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(words, 1)

    def minimumSizeHint(self) -> QSize:
        room = self.picture.width() + self.layout().spacing()
        size = super().minimumSizeHint()
        return size if self.picture.isHidden() else QSize(size.width() - room, size.height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.picture.setVisible(self.width() >= 620)

    def show_picture(self, url: str | None, seed: str) -> None:
        self.url, self.seed = url, seed
        self.picture.show_picture(url, seed)


class BatchLine(QWidget):
    """How far the downloads are that were asked for together, or how they went."""

    def __init__(self, app: Controller):
        super().__init__()
        self._app = app
        self.text = label("", "strong", wrap=True)
        self.sign_in = Button("Sign in", lambda: app.open("settings", "account"), "primary")
        self.button = Button("Stop", self._press)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self.text, 1)
        row.addWidget(self.sign_in)
        row.addWidget(self.button)
        app.downloads.batch_changed.connect(self._show)
        self._show()

    def _show(self) -> None:
        b = self._app.downloads.batch
        self.setVisible(b is not None)
        if b is None:
            return
        self.text.setText(str(b))
        self.sign_in.setVisible(bool(b.ended and b.sign_in))
        self.button.setText("OK" if b.ended else "Stop")

    def _press(self) -> None:
        downloads = self._app.downloads
        if downloads.batch and downloads.batch.ended:
            downloads.forget_batch()
        else:
            downloads.stop_all()


class SongsPage(ScrollPage):
    """The library, or one of our playlists."""

    SORTS = {
        "Title": lambda t, _: t.title.casefold(),
        "Artist": lambda t, _: (", ".join(t.artists).casefold(), t.title.casefold()),
        "Album": lambda t, _: ((t.album or "\uffff").casefold(), t.title.casefold()),
        "Highest score": lambda t, scores: (-scores.get(t.id, 0), t.title.casefold()),
    }

    def __init__(self, app: Controller, playlist: str | None = None):
        super().__init__(app)
        self.playlist = playlist
        self.body.setSpacing(14)
        self.banner = Banner(app, "Playlist" if playlist else "Your music",
                             "playlist" if playlist else "library")  # fmt: skip
        self.play = Button("Play", self._play, "primary", "play")
        self.shuffle = Button("Smart shuffle", self._shuffle, "", "shuffle")
        self.shuffle.setToolTip(
            "Plays downloaded songs from here by chance. Songs you like come up more often."
            " Press again for another song."
        )
        self.banner.buttons.addWidget(self.play)
        self.banner.buttons.addWidget(self.shuffle)
        if playlist:
            more = IconButton("more", "Rename or delete this playlist")
            more.clicked.connect(lambda: app.playlist_menu(playlist, more).exec(
                more.mapToGlobal(more.rect().bottomLeft())))  # fmt: skip
            self.banner.buttons.addWidget(more)
        else:
            self.bring = Button("Import music", lambda: self._import(self.bring), "", "plus")
            self.bring.setToolTip("Adds music files that you already have")
            self.banner.buttons.addWidget(self.bring)
        self.banner.buttons.addStretch(1)
        self.find = QLineEdit(placeholderText="Find in these songs")
        self.find.setAccessibleName("Find in these songs")
        self.find.setClearButtonEnabled(True)
        self.find.setMaximumWidth(280)
        self.find.textChanged.connect(lambda _: self.refresh())
        self.sort = Choice()
        self.sort.setAccessibleName("Sort by")
        self.sort.addItems([f"Sort by {s.lower()}" for s in self.SORTS])
        self.sort.setVisible(not playlist)
        self.exclude = Switch("Exclude from library shuffle")
        self.exclude.setToolTip(EXCLUDE_HELP)
        self.exclude.setVisible(bool(playlist))
        self.exclude.clicked.connect(lambda on: app.exclude_playlist(playlist, on))
        self.sort.currentIndexChanged.connect(lambda _: self.refresh())
        tools = QWidget()
        row = QHBoxLayout(tools)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.find, 1)
        row.addStretch(1)
        row.addWidget(self.sort)
        row.addWidget(self.exclude)
        self._tools = tools
        self.table = TrackList(app)
        self.table.on_remove = app.remove
        self.body.addWidget(self.banner)
        self.body.addWidget(BatchLine(app))
        if not playlist:
            self.body.addWidget(ImportLine(app))
        self.body.addWidget(tools)
        self.body.addWidget(self.table)
        self._empty: QWidget | None = None
        self.refresh()

    def tint(self):
        if self.banner.seed and self.table.rows:
            return self.app.art.tint(self.banner.url, self.banner.seed)
        return None

    def _origin(self) -> Origin:
        if self.playlist:
            return playlist_origin(self.app, self.playlist)
        return library_origin(self.app.store)

    def _all(self) -> list[Row]:
        store = self.app.store
        if self.playlist:
            return [Row(i.track, i.id) for i in store.items(self.playlist)]
        key = list(self.SORTS.values())[self.sort.currentIndex()]
        scores = store.scores()
        return [Row(t) for t in sorted(store.tracks(), key=lambda t: key(t, scores))]

    def refresh(self) -> None:
        name = self.app.playlist_name(self.playlist) if self.playlist else "Library"
        if name is None:
            return  # deleted; the window leaves this page
        rows = self._all()
        tracks = [r.track for r in rows]
        self.banner.title.setText(name)
        if self.playlist:
            self.exclude.setChecked(self.app.is_excluded(self.playlist))
        facts = " · ".join(filter(None, (songs(len(rows)), length_text(tracks))))
        self.banner.facts.setText(facts)
        url = first_picture(tracks) if self.playlist else None
        self.banner.show_picture(url, self.playlist or "library")
        words = self.find.text().casefold().split()
        found = [r for r in rows if all(w in _searchable(r.track) for w in words)]
        # Moving a song only makes sense in the whole list.
        self.table.on_move = self._move if self.playlist and not words else None
        self.table.show_rows(found, self._origin())
        for w in (self.play, self.shuffle):
            w.setEnabled(bool(rows))
        self._tools.setVisible(bool(rows))
        self.table.setVisible(bool(found))
        self._say_empty(bool(rows), bool(found))

    def _say_empty(self, any_songs: bool, found: bool) -> None:
        if self._empty:
            self.body.removeWidget(self._empty)
            self._empty.hide()
            self._empty.deleteLater()
            self._empty = None
        if found:
            return
        if any_songs:
            self._empty = self.notice("search", "No song here matches", "Try fewer words.")
            return
        text = (
            "Right-click any song, or press ⋯ beside it, and choose Add to playlist."
            if self.playlist
            else "Songs you download, import or add from a search show up here."
        )
        title = "This playlist is empty" if self.playlist else "Your library is empty"
        self._empty = self.notice("music", title, text,
                                  Button("Search for songs", lambda: self.app.open("search"),
                                         "primary"))  # fmt: skip

    def _import(self, button: QPushButton) -> None:
        if self.app.imports.running:
            self.app.say("An import is running already")
            return
        at = button.mapToGlobal(button.rect().bottomLeft())
        self.app.imports.menu(button).exec(at)

    def _play(self) -> None:
        self.table.play_row(0) if self.table.rows else None

    def _shuffle(self) -> None:
        self.app.player.shuffle(self._origin())

    def _move(self, row: Row, to: int) -> None:
        self.app.store.move_item(row.item_id, to)
        self.app.library_changed.emit()


def _searchable(t: Track) -> str:
    return " ".join((t.title, *t.artists, t.album or "")).casefold()


class TempPage(ScrollPage):
    """Songs that were played without being saved. They are only kept for a while, so each one has
    its download button in sight."""

    def __init__(self, app: Controller):
        super().__init__(app)
        self.body.setSpacing(14)
        self.body.addWidget(label("Temp songs", "heading"))
        self.about = label("", "muted", wrap=True)
        self.body.addWidget(self.about)
        self.body.addWidget(BatchLine(app))
        self.table = TrackList(app)
        self.table.offers_download = True
        self.body.addWidget(self.table)
        self._shown: list[str] | None = None
        self._empty: QWidget | None = None
        for changed in (app.played_changed, app.player.changed, app.downloads.finished):
            changed.connect(self._look_again)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _look_again(self, *_) -> None:
        if self.isVisible():
            self.refresh()

    def _songs(self) -> list[Track]:
        """The one played last first."""
        return [t for t in self.app.played.tracks() if not self.app.media.find(t.id)]

    def refresh(self) -> None:
        self.about.setText(
            f"The last {self.app.played.keep} songs you played without saving are kept for a while."
            " Press the download button beside one to keep it. Settings says how many stay."
        )
        tracks = self._songs()
        if (ids := [t.id for t in tracks]) == self._shown:
            return
        self._shown = ids
        origin = Origin("Temp songs", Route("temp").key, self._songs)
        self.table.show_rows([Row(t) for t in tracks], origin)
        self.table.setVisible(bool(tracks))
        if self._empty:
            self.body.removeWidget(self._empty)
            self._empty.hide()
            self._empty.deleteLater()
            self._empty = None
        if not tracks:
            self._empty = self.notice("music", "No temp songs",
                                      "Songs you play without saving show up here.")  # fmt: skip


class CardPage(ScrollPage):
    """An album, artist, playlist or mix from YouTube."""

    TOP = 4  # what is always there: the banner, and the lines for messages

    def __init__(self, app: Controller, card: Card, page: str):
        super().__init__(app)
        self.card, self._page = card, page
        self.body.setSpacing(14)
        self.banner = Banner(app, card.kind.value)
        self.banner.title.setText(card.title)
        self.banner.facts.setText(card.subtitle)
        self.banner.show_picture(card.thumbnail_url, card.id)
        self.tracks: list[Track] = []
        self.origin = Origin(card.title, Route(page, card).key, lambda: self.tracks, online=True)
        self.play = Button(
            "Play", lambda: app.play_all(self.tracks, 0, self.origin), "primary", "play"
        )
        self.shuffle = Button(
            "Smart shuffle", lambda: app.player.shuffle(self.origin), "", "shuffle"
        )
        self.keep = Button("Save as playlist", self._keep, "", "plus")
        self.keep.setAccessibleName("Save as playlist")
        self.keep.setToolTip(
            "Save as playlist: copies these songs into a playlist of your own, which also syncs"
        )
        for w in (self.play, self.shuffle, self.keep):
            w.setEnabled(False)
            self.banner.buttons.addWidget(w)
        self.get_all = Button("Download all songs", self._get_all, "", "download")
        is_list = card.kind is Kind.PLAYLIST
        self.get_all.setToolTip(
            "One after the other, never with your account"
            if is_list
            else "Shows the songs first, so that you can remove some"
        )
        self.get_all.setVisible(card.kind in (Kind.ARTIST, Kind.ALBUM, Kind.PLAYLIST))
        self.get_all.setEnabled(not is_list)  # its songs aren't here yet
        self.banner.buttons.addWidget(self.get_all)
        self.again = IconButton("repeat", "Refresh from YouTube")
        self.again.clicked.connect(lambda: self.load(refresh=True))
        self.again.setVisible(page == "mine")
        self.banner.buttons.addWidget(self.again)
        self.banner.buttons.addStretch(1)
        self.updated = label("", "small")
        self.updated.hide()
        self.trouble = label("", "strong", wrap=True)
        self.trouble.hide()
        self.body.addWidget(self.banner)
        self.body.addWidget(self.updated)
        self.body.addWidget(self.trouble)
        self.body.addWidget(BatchLine(app))
        self.table: TrackList | None = None
        self._shown: Page | None = None
        if page != "mine":
            self.load()

    def showEvent(self, event) -> None:
        """An account page is looked at again when it is opened again, because its copy ages."""
        super().showEvent(event)
        if self._page == "mine" and self.again.isEnabled() and not event.spontaneous():
            self.load()

    def tint(self):
        return self.app.art.tint(self.banner.url, self.banner.seed)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        crowded = self.width() < 720 and not self.get_all.isHidden()
        self.keep.setText("" if crowded else "Save as playlist")
        self.get_all.setText("Download all" if crowded else "Download all songs")

    def _get_all(self) -> None:
        if self.card.kind is Kind.PLAYLIST:
            self.app.download_in_turn(self.tracks)
        else:
            self.app.open("songs-of", self.card)

    def _keep(self) -> None:
        self.app.new_playlist(self.tracks, self.card.title)

    def load(self, refresh: bool = False) -> None:
        account = self.app.account
        saved = account.saved_page(self.card) if self._page == "mine" else None
        self.trouble.hide()
        if saved:
            self._show(saved.content)
            if account.state == "expired" and not refresh:
                self._complain(ENDED)
                return
        else:
            self._shown, self.table, self.tracks = None, None, []
            self.updated.hide()
            for w in (self.play, self.shuffle, self.keep):
                w.setEnabled(False)
            if self.card.kind is Kind.PLAYLIST:
                self.get_all.setEnabled(False)
            self.clear(keep=self.TOP)
            self.body.addWidget(label("Loading…", "muted"))
        self.again.setEnabled(False)
        self._for = self._whose()
        self.work(
            lambda: fetch(self.app, self.card, self._page, refresh), self._arrived, self._failed
        )

    def _whose(self) -> tuple | None:
        """Whose page this is. It must not appear for somebody else, or after signing out."""
        account = self.app.account
        return (account.state == "signed_out", account.name) if self._page == "mine" else None

    def _arrived(self, page: Page) -> None:
        if self._for == self._whose():
            self._show(page)
        else:
            self.load()

    def _complain(self, text: str) -> None:
        self.trouble.setText(text)
        self.trouble.show()

    def _show(self, page: Page) -> None:
        self.again.setEnabled(True)
        if self._page == "mine" and (saved := self.app.account.saved_page(self.card)):
            self.updated.setText(updated_text(saved.at))
            self.updated.show()
        if page == self._shown:
            return  # nothing new, so leave what is selected as it is
        self._shown = page
        self.clear(keep=self.TOP)
        self.tracks = list(page.tracks)
        self.banner.title.setText(page.title)
        count = "" if self.card.kind is Kind.ARTIST else songs(len(self.tracks))
        parts = (page.subtitle, count, length_text(self.tracks) if count else "")
        kind, _, rest = " · ".join(filter(None, parts)).partition(" · ")
        same = kind == self.card.kind.value
        self.banner.facts.setText(rest if same else " · ".join(filter(None, (kind, rest))))
        self.banner.show_picture(page.thumbnail_url or self.card.thumbnail_url, self.card.id)
        for w in (self.play, self.shuffle, self.keep):
            w.setEnabled(bool(self.tracks))
        if self.card.kind is Kind.PLAYLIST:
            self.get_all.setEnabled(bool(self.tracks))
        if self.tracks:
            if self.card.kind is Kind.ARTIST:
                self.body.addWidget(label("Popular", "section"))
            self.table = TrackList(self.app, headed=self.card.kind is not Kind.ARTIST)
            self.table.show_rows([Row(t) for t in self.tracks], self.origin)
            self.body.addWidget(self.table)
        self.body.setSpacing(20 if page.shelves else 14)
        self.add_shelves(page.shelves)
        if not self.tracks and not page.shelves:
            self.notice("music", "Nothing to play here", "It has no songs that TuneLink can play.")

    def _failed(self, e: Exception) -> None:
        if self._for != self._whose():
            self.load()
            return
        self.again.setEnabled(True)
        if self._shown:
            self._complain(str(e))
            return
        self.clear(keep=self.TOP)
        self.notice("music", "This page didn't open", str(e),
                    Button("Try again", lambda: self.load(refresh=True), "primary"))  # fmt: skip

    def refresh(self) -> None:
        if self.table and isValid(self.table):
            self.table.model().reread()


# --- the person's YouTube account ---------------------------------------------------


ENDED = "Your YouTube sign-in has ended. Please sign in again."


class AccountPage(ScrollPage):
    """Their own mixes and playlists. One page for YouTube Music and one for YouTube.

    To use the sign-in as little as possible, YouTube is only asked when the person opens the
    page or presses Refresh, and the account answers from what it kept for a day."""

    KEEP = 2  # the title, and the line for messages

    def __init__(self, app: Controller, source: Source):
        super().__init__(app)
        self.source = source
        self._for: object = None  # the sign-in that is on screen
        self._loading = False
        self._shown: list[Shelf] | None = None
        self.again = Button("Refresh", lambda: self.load(refresh=True))
        self.facts = label("", "muted")
        top = QWidget()
        row = QHBoxLayout(top)
        row.setContentsMargins(0, 0, 0, 0)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(source.value, "heading"))
        words.addWidget(self.facts)
        row.addLayout(words, 1)
        row.addWidget(self.again)
        self.trouble = QWidget()
        line = QHBoxLayout(self.trouble)
        line.setContentsMargins(0, 0, 0, 0)
        self.trouble_text = label("", "strong", wrap=True)
        self.sign_in = Button("Open Settings", lambda: app.open("settings", "account"), "primary")
        line.addWidget(self.trouble_text, 1)
        line.addWidget(self.sign_in)
        self.trouble.hide()
        self.body.addWidget(top)
        self.body.addWidget(self.trouble)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._loading and not event.spontaneous():  # that is only the window coming back
            self.load()

    def _sign_in_now(self) -> tuple:
        return self.app.account.state, self.app.account.name

    def load(self, refresh: bool = False) -> None:
        account = self.app.account
        if account.name != (self._for or (None, None))[1] or account.state == "signed_out":
            self._forget()
        self._for = self._sign_in_now()
        self.trouble.hide()
        self.again.setVisible(account.state != "signed_out")
        saved = account.saved_home(self.source) if account.state != "signed_out" else None
        if saved:
            self._put(saved.content)
        self._say_when()
        if account.state == "signed_out":
            self._ask()
            return
        if account.state == "expired" and not refresh:
            self._complain(ENDED, sign_in=True)
            return
        if not saved:
            self._forget()
            slow = " YouTube can take up to a minute." if self.source is Source.YOUTUBE else ""
            self.body.addWidget(label(f"Loading your mixes and playlists…{slow}", "muted"))
        self._loading = True
        self.again.setEnabled(False)
        self.work(lambda: account.home(self.source, refresh=refresh), self._show, self._failed)

    def _forget(self) -> None:
        self._shown = None
        self.clear(self.KEEP)

    def _say_when(self) -> None:
        account = self.app.account
        saved = account.saved_home(self.source) if account.state != "signed_out" else None
        name = f"Signed in as {account.name}" if account.state == "signed_in" else ""
        parts = (name if account.name else "", updated_text(saved.at) if saved else "")
        self.facts.setText(" · ".join(filter(None, parts)))
        self.facts.setVisible(bool(self.facts.text()))

    def _complain(self, text: str, sign_in: bool) -> None:
        self.trouble_text.setText(text)
        self.sign_in.setVisible(sign_in)
        self.trouble.show()

    def _ask(self) -> None:
        text = (
            f"Sign in to see your own {self.source.value} mixes and playlists here. Searching and"
            " downloading work without it."
        )
        self.notice("playlist", "See your mixes and playlists", text,
                    Button("Open Settings to sign in", lambda: self.app.open("settings", "account"),
                           "primary"))  # fmt: skip

    def _still_theirs(self) -> bool:
        """False if they signed out or in as somebody else meanwhile. The page is loaded anew."""
        self._loading = False
        self.again.setEnabled(True)
        account = self.app.account
        if account.state != "signed_out" and account.name == self._for[1]:
            return True
        self.load()
        return False

    def _show(self, shelves: list[Shelf]) -> None:
        if self._still_theirs():
            self._for = self._sign_in_now()
            self._put(shelves)
            self._say_when()

    def _put(self, shelves: list[Shelf]) -> None:
        shelves = list(shelves)
        if shelves == self._shown:
            return
        self._forget()
        self._shown = shelves
        self.add_shelves(shelves, mine=True)
        if not shelves:
            self.notice("playlist", "Nothing here yet",
                        f"Your {self.source.value} account has no mixes or playlists.")  # fmt: skip

    def _failed(self, e: Exception) -> None:
        if not self._still_theirs():
            return
        self._for = self._sign_in_now()
        self._say_when()
        ended = self.app.account.state == "expired"
        if self._shown is not None or ended:
            if self._shown is None:
                self._forget()  # the loading line
            self._complain(str(e), sign_in=ended)
            return
        self._forget()
        self.notice("playlist", "This page didn't load", str(e),
                    Button("Try again", lambda: self.load(refresh=True), "primary"))  # fmt: skip
