"""The main window: sidebar, search at the top, the pages with back and forward, the player."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from tunelink.core.podcasts import PodcastStore
from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media.pages import Catalog
from tunelink.media.podcasts import Podcasts
from tunelink.media.service import MediaFolder, MediaService, Source
from tunelink.media.ytdlp import YtDlp
from tunelink.plugins.package import Package
from tunelink.releases import Releases

from .background import Background
from .cards import label
from .controller import Controller, Route
from .devices import DevicesPage
from .icons import IconButton, draw
from .media_keys import MediaKeys, windows_controls
from .pages import AccountPage, CardPage, HomePage, ScrollPage, SearchPage, SongsPage, TempPage
from .playerbar import BAR_HEIGHT, PlayerBar, PlayingPage, QueuePanel, wash
from .plugins import SHORT, BadgeBar, PluginPage, PluginsPage, confirm_install, glyph_of
from .podcasts import PodcastsPage
from .remote import RemoteDesk
from .settings import SettingsPage
from .songlist import SongListPage
from .theme import look, plain
from .updates import UpdateBar, Updates
from .waiting import WaitingBar
from .watch import WatchPage

SIDEBAR_WIDTH = 232
ROOM_FOR_QUEUE = 1080
MAX_HISTORY = 100
MAX_PAGES = 14  # pages kept as they were, so that Back is instant
WASH_HEIGHT = 380
TOAST_MS, TOAST_ACTION_MS = 5000, 12_000
ICON = Path(__file__).with_name("tunelink.ico")  # also on the shortcuts
LIBRARY = Route("library")
_FIXED = {
    "home", "devices", "settings", "playing", "account", "library", "temp", "podcasts", "plugins",
    "plugin",
    "watch",
}  # fmt: skip


_ROUTE, _GLYPH, _COUNT, _ON = (Qt.ItemDataRole.UserRole + n for n in range(4))


def _switch_box(place: QRectF) -> QRectF:
    """Where a plugin's switch is on its place in the sidebar."""
    return QRectF(place.right() - 50, place.center().y() - 9, 32, 18)


class _Places(QListWidget):
    """The sidebar's list. A press on a plugin's switch turns it on or off and opens nothing."""

    switched = Signal(str, bool)

    def _switch_at(self, at: QPoint) -> QListWidgetItem | None:
        item = self.itemAt(at)
        if item is None or item.data(_ON) is None:
            return None
        box = _switch_box(QRectF(self.visualItemRect(item))).adjusted(-6, -8, 8, 8)
        return item if box.contains(QPointF(at)) else None

    def _switch(self, item: QListWidgetItem) -> None:
        self.switched.emit(item.data(_ROUTE).value, not item.data(_ON))

    def mousePressEvent(self, event) -> None:
        if event.button() is not Qt.MouseButton.LeftButton or not self._switch_at(
            event.position().toPoint()
        ):
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        item = self._switch_at(event.position().toPoint())
        if event.button() is Qt.MouseButton.LeftButton and item:
            self._switch(item)
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        item = self.currentItem()
        if event.key() == Qt.Key.Key_Space and item and item.data(_ON) is not None:
            self._switch(item)
        else:
            super().keyPressEvent(event)


class _PlaceDelegate(QStyledItemDelegate):
    """Sidebar entries: an icon and a name, with a bar beside the open one."""

    def sizeHint(self, option, index) -> QSize:
        heading = index.data(_ROUTE) is None
        return QSize(0, 40 if heading else 38)

    def paint(self, p, option, index) -> None:
        t = look.theme
        box = QRectF(option.rect).adjusted(8, 1, -8, -1)
        text = index.data()
        font = QFont(option.font)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if index.data(_ROUTE) is None:
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.DemiBold)
            p.setFont(font)
            p.setPen(QColor(t.muted))
            low = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom
            p.drawText(box.adjusted(12, 0, 0, -6), low, text)
            p.restore()
            return
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        over = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.setPen(Qt.PenStyle.NoPen)
        if chosen or over:
            p.setBrush(QColor(t.raised if chosen else t.surface))
            p.drawRoundedRect(box, 8, 8)
        if option.state & QStyle.StateFlag.State_HasFocus:
            p.setPen(QColor(t.accent))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box, 8, 8)
        colour = QColor(t.text if chosen or over else t.muted)
        glyph = index.data(_GLYPH)
        draw(p, glyph, t.accent if chosen else colour, box.left() + 12, box.center().y() - 10, 20)
        font.setPixelSize(14)
        font.setWeight(QFont.Weight(600 if chosen else 500))
        p.setFont(font)
        p.setPen(QColor(t.text) if chosen else colour)
        room = box.adjusted(44, 0, -8, 0)
        if (on := index.data(_ON)) is not None:
            track = _switch_box(QRectF(option.rect))
            p.setPen(QPen(QColor(t.accent if on else t.muted), 1.3))
            p.setBrush(QColor(t.accent if on else t.surface))
            p.drawRoundedRect(track, 9, 9)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.on_accent if on else t.muted))
            knob = track.right() - 9 if on else track.left() + 9
            p.drawEllipse(QPointF(knob, track.center().y()), 5.5, 5.5)
            p.setPen(QColor(t.text) if chosen else colour)
            room.setRight(track.left() - 6)
        if count := index.data(_COUNT):
            small = QFont(font)
            small.setPixelSize(12)
            small.setWeight(QFont.Weight.DemiBold)
            wide = max(20, QFontMetrics(small).horizontalAdvance(count) + 12)
            pill = QRectF(room.right() - wide, box.center().y() - 9, wide, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.accent))
            p.drawRoundedRect(pill, 9, 9)
            p.setPen(QColor(t.on_accent))
            p.setFont(small)
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, count)
            p.setFont(font)
            p.setPen(QColor(t.text) if chosen else colour)
            room.setRight(pill.left() - 6)
        text = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, int(room.width()))
        p.drawText(room, Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine, text)
        p.restore()


class MainWindow(QMainWindow):
    closed = Signal()  # for good, not only out of sight

    def __init__(
        self,
        store: Store,
        media: MediaFolder,
        service: MediaService,
        manager: LinkManager,
        catalog: Catalog | None = None,
        account: Any = None,
        releases: Releases | None = None,
        podcasts: Podcasts | None = None,
    ):
        super().__init__()
        look.start(QApplication.instance(), store.setting("theme"))
        if account is None:
            from tunelink.media.account import Account

            account = Account(media.root.parent / "account.bin")
        if podcasts is None:
            root = media.root.parent
            podcasts = Podcasts(
                PodcastStore(root / "podcasts.db"), root / "podcasts", YtDlp(), service.fetcher
            )
        self.app = Controller(
            self, store, media, service, manager, catalog or Catalog(), account, podcasts
        )
        self._quitting = False
        self.updates = Updates(self.app, releases)
        self.setWindowTitle("TuneLink")
        self.setMinimumSize(780, 560)
        self.resize(1240, 800)
        self._history: list[Route] = []
        self._at = -1
        self._pages: OrderedDict[str, QWidget] = OrderedDict()
        self._action: Callable[[], None] | None = None
        self._build()
        self.app.said.connect(self._show_message)
        self.app.offered.connect(self._show_offer)
        self.app.explained.connect(self._explain_saving)
        self.app.opened.connect(self.open)
        self.app.library_changed.connect(self._on_library_changed)
        look.changed.connect(self.places.viewport().update)
        self.setWindowIcon(QIcon(str(ICON)))
        self.remote = RemoteDesk(
            self.app, manager, lambda: self._pages.get("watch:"), self.player_bar.volume, self
        )
        self.media_keys = MediaKeys(
            self.remote.now,
            lambda act: self.remote.do({"act": act}),
            lambda pressed: windows_controls(int(self.winId()), pressed),
            self,
        )
        self.media_keys.started.connect(self._leave_media_keys)
        self.app.player.changed.connect(self.media_keys.refresh)
        self.app.episode_changed.connect(self.media_keys.refresh)
        self.app.sleep.pause_episode = self._pause_episode
        self.background = self.app.background = Background(self, self.app)
        self.app.podcasts.changed.connect(self._refresh_places)
        self.open(Route("home"))
        self.search_box.setFocus()
        manager.start()
        self.app.plugins.start()

    # --- layout ---------------------------------------------------------------------

    def _build(self) -> None:
        name = QHBoxLayout()
        name.setContentsMargins(20, 18, 8, 10)
        name.addWidget(label("TuneLink", "section"))
        self.places = _Places()
        self.places.switched.connect(self._switch_plugin)
        self.places.setAccessibleName("Pages and playlists")
        self.places.setItemDelegate(_PlaceDelegate(self.places))
        self.places.setMouseTracking(True)
        self.places.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.places.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.places.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.places.customContextMenuRequested.connect(self._place_menu)
        self.places.itemClicked.connect(self._open_place)
        self.places.itemActivated.connect(self._open_place)
        self.new_playlist = QPushButton("New playlist")
        self.new_playlist.clicked.connect(lambda: self.app.new_playlist())
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 12)
        side.setSpacing(6)
        side.addLayout(name)
        side.addWidget(self.places, 1)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(16, 6, 16, 4)
        bottom.addWidget(self.new_playlist)
        side.addLayout(bottom)

        self.back = IconButton("back", "Back")
        self.back.clicked.connect(lambda: self._step(-1))
        self.forward = IconButton("forward", "Forward")
        self.forward.clicked.connect(lambda: self._step(1))
        self.search_box = QLineEdit(placeholderText="Search songs, artists, albums and videos")
        self.search_box.setObjectName("search")
        self.search_box.setAccessibleName("Search YouTube Music and YouTube")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setMaximumWidth(560)
        self.search_box.returnPressed.connect(self._search)
        _Glass(self.search_box)
        top = QHBoxLayout()
        top.setContentsMargins(24, 12, 24, 8)
        top.setSpacing(6)
        top.addWidget(self.back)
        top.addWidget(self.forward)
        top.addSpacing(8)
        top.addWidget(self.search_box, 10)
        top.addStretch(1)

        self.stack = QStackedWidget()
        self.devices = DevicesPage(self.app.manager)
        self.devices.library_changed.connect(self.app.library_changed)
        self.devices.state_changed.connect(self.app.plugins.tell_devices)
        self.devices.paired.connect(lambda name: self.app.say(f"Paired with {name}"))
        self._pages["devices:"] = self.devices
        self.stack.addWidget(self.devices)
        self.middle = _Middle(self)
        middle = QVBoxLayout(self.middle)
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(0)
        middle.addLayout(top)
        notice = QHBoxLayout()
        notice.setContentsMargins(24, 0, 24, 8)
        notice.addWidget(UpdateBar(self.updates))
        middle.addLayout(notice)
        middle.addWidget(self.stack, 1)

        self.queue = QueuePanel(self.app)
        upper = self._upper = QHBoxLayout()
        upper.setSpacing(0)
        upper.addWidget(sidebar)
        upper.addWidget(self.middle, 1)
        self.player_bar = PlayerBar(self.app)
        self.player_bar.queue_wanted.connect(self._show_queue)
        self.queue.closed.connect(lambda: self.player_bar.queue.setChecked(False))
        whole = QWidget()
        layout = QVBoxLayout(whole)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(upper, 1)
        layout.addWidget(BadgeBar(self.app.plugins))
        self.app.plugins.pause_wanted.connect(self._pause_episode)
        self.app.plugins.changed.connect(self._on_plugins_changed)
        self.app.plugins.confirm.connect(self._ask_about_plugin)
        self.app.plugins.installed.connect(lambda id: self.open(Route("plugin", id)))
        layout.addWidget(WaitingBar(self.app))
        layout.addWidget(self.player_bar)
        self.setCentralWidget(whole)
        self.queue.setParent(whole)
        self.queue.hide()

        self.toast = QFrame(whole)
        self.toast.setObjectName("toast")
        self.message = label("")
        self.action = QPushButton("Undo")
        self.action.clicked.connect(self._run_action)
        row = QHBoxLayout(self.toast)
        row.setContentsMargins(16, 8, 10, 8)
        row.addWidget(self.message)
        row.addWidget(self.action)
        self.toast.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)

        player = self.app.player
        self._play_keys: list[QAction] = []
        for keys, action in (
            (("Alt+Left", QKeySequence.StandardKey.Back), lambda: self._step(-1)),
            (("Alt+Right", QKeySequence.StandardKey.Forward), lambda: self._step(1)),
            (("Ctrl+F", "Ctrl+L", "Ctrl+K"), self._focus_search),
            (
                ("Ctrl+P", "Media Play", "Media Pause", "Toggle Media Play/Pause"),
                lambda: self._playing_part(player).toggle(),
            ),
            (("Ctrl+Right", "Media Next"), lambda: self._playing_part(player).next()),
            (("Ctrl+Left", "Media Previous"), lambda: self._playing_part(player).previous()),
        ):
            a = QAction(self)
            a.setShortcuts([QKeySequence(k) for k in keys])
            a.triggered.connect(lambda _=False, action=action: action())
            self.addAction(a)
            if any("Media" in str(k) for k in keys):
                self._play_keys.append(a)

    def _leave_media_keys(self) -> None:
        """Windows brings them from now on, and one press mustn't count twice."""
        for a in self._play_keys:
            a.setShortcuts([k for k in a.shortcuts() if "Media" not in k.toString()])

    def _playing_part(self, player: Any) -> Any:
        """What the keys for playing are about: the open episode, or the music."""
        return self.page if isinstance(self.page, WatchPage) else player

    def _pause_episode(self) -> None:
        if (watch := self._pages.get("watch:")) and watch.playing:
            watch.toggle()

    # --- pages ----------------------------------------------------------------------

    @property
    def route(self) -> Route:
        return self._history[self._at]

    @property
    def page(self) -> QWidget:
        return self.stack.currentWidget()

    def open(self, route: Route) -> None:
        if self._at >= 0 and route.key == self.route.key:
            if route.page == "search" and route.value:
                self.page.search()
            elif route.page == "playing" and route.value:
                self.page.show_side(route.value)
            elif route.page == "settings" and route.value:
                self.page.show_tab(route.value)
            elif route.page == "watch":
                self._history[self._at] = route
                self.page.show_episode(route.value)
            return
        self._history = [*self._history[: self._at + 1], route][-MAX_HISTORY:]
        self._at = len(self._history) - 1
        self._show_route()

    def _step(self, by: int) -> None:
        if 0 <= self._at + by < len(self._history):
            self._at += by
            self._show_route()

    def _show_route(self) -> None:
        route = self.route
        self.app.art.retry()  # pictures that failed, perhaps because the internet was away
        page = self._pages.get(route.key)
        if page is None:
            page = self._pages[route.key] = self._make(route)
            self.stack.addWidget(page)
            self.middle.follow(page)
        self._pages.move_to_end(route.key)
        self.stack.setCurrentWidget(page)
        if route.page in ("library", "playlist", "temp"):
            page.refresh()  # it may have changed while it was out of sight
        elif route.page == "playing" and route.value:
            page.show_side(route.value)
        elif route.page == "settings" and route.value:
            page.show_tab(route.value)
        elif route.page == "watch":
            page.show_episode(route.value)
        self.player_bar.setVisible(route.page != "watch")
        self._show_queue(self.player_bar.queue.isChecked())
        self.middle.update()
        self._forget_old_pages()
        self.search_box.setText((route.value or "") if route.page == "search" else "")
        self.back.setEnabled(self._at > 0)
        self.forward.setEnabled(self._at < len(self._history) - 1)
        self._refresh_places()

    def _make(self, route: Route) -> QWidget:
        app, value = self.app, route.value
        return {
            "home": lambda: HomePage(app),
            "search": lambda: SearchPage(app, value),
            "library": lambda: SongsPage(app),
            "temp": lambda: TempPage(app),
            "playlist": lambda: SongsPage(app, value),
            "card": lambda: CardPage(app, value, "card"),
            "mine": lambda: CardPage(app, value, "mine"),
            "songs-of": lambda: SongListPage(app, value),
            "account": lambda: AccountPage(app, value),
            "settings": lambda: SettingsPage(app, self.updates),
            "playing": lambda: PlayingPage(app),
            "podcasts": lambda: PodcastsPage(app),
            "plugins": lambda: PluginsPage(app),
            "plugin": lambda: PluginPage(app, value),
            "watch": lambda: WatchPage(app),
        }[route.page]()

    def _forget_old_pages(self) -> None:
        old = [k for k in self._pages if k.partition(":")[0] not in _FIXED]
        for key in old[: max(0, len(old) - MAX_PAGES)]:
            self._drop(key)

    def _drop(self, key: str) -> None:
        page = self._pages.pop(key)
        self.stack.removeWidget(page)
        page.deleteLater()

    def _on_library_changed(self) -> None:
        gone = {
            r.key
            for r in self._history
            if r.page == "playlist" and self.app.playlist_name(r.value) is None
        }
        self._leave(gone)
        if hasattr(self.page, "refresh"):
            self.page.refresh()
            self.middle.update()
        self._refresh_places()

    def _on_plugins_changed(self) -> None:
        here = self.app.plugins.here
        gone = {r.key for r in self._history if r.page == "plugin" and r.value not in here}
        self._leave(gone, Route("plugins"))
        self._refresh_places()

    def _ask_about_plugin(self, found: Package) -> None:
        if confirm_install(self, found):
            self.app.plugins.install(found)

    def _switch_plugin(self, id: str, on: bool) -> None:
        def switch() -> None:
            if on and self.app.plugins.is_blocked(id):
                self.open(Route("plugin", id))  # which says why it can't be switched on
            else:
                self.app.plugins.switch(id, on)

        QTimer.singleShot(0, switch)  # not from inside the list's event: this rebuilds the list

    def _leave(self, gone: set[str], instead: Route = LIBRARY) -> None:
        """Forget these pages, and show the one before if one of them is open."""
        if gone:
            here = self.route.key in gone
            before = [r for r in self._history[: self._at + 1] if r.key not in gone]
            after = [r for r in self._history[self._at + 1 :] if r.key not in gone]
            before = before or [instead]
            self._history, self._at = before + after, len(before) - 1
            if here:
                self._show_route()
            for key in gone & self._pages.keys():
                self._drop(key)

    # --- sidebar --------------------------------------------------------------------

    def _refresh_places(self) -> None:
        lists, plugins = self.app.store.playlists(), self.app.plugins
        entries: list[tuple[str, str, Route | None]] = [
            ("Home", "home", Route("home")),
            ("Search", "search", Route("search")),
            ("Library", "library", Route("library")),
            ("Temp songs", "music", Route("temp")),
            ("Podcasts", "podcast", Route("podcasts")),
            ("From your account", "", None),
            ("YouTube Music", "music", Route("account", Source.YOUTUBE_MUSIC)),
            ("YouTube", "video", Route("account", Source.YOUTUBE)),
            ("This app", "", None),
            ("Devices", "devices", Route("devices")),
            ("Settings", "settings", Route("settings")),
            ("Plugins", "", None),
            *(
                (SHORT.get(id, m.name), glyph_of(id), Route("plugin", id))
                for id, m in plugins.here.items()
            ),
            ("Get plugins", "plus", Route("plugins")),
            ("Playlists", "", None),
            *((p.name, "playlist", Route("playlist", p.id)) for p in lists),
        ]
        here = "search:" if self.route.page == "search" else self.route.key
        here = "podcasts:" if self.route.page == "watch" else here
        updates = sum(plugins.update_for(id) is not None for id in plugins.here)
        unwatched = self.app.podcasts.unwatched()
        scrolled = self.places.verticalScrollBar().value()
        self.places.blockSignals(True)
        self.places.clear()
        for text, glyph, route in entries:
            item = QListWidgetItem(text)
            if route is None:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                item.setData(_ROUTE, route)
                item.setData(_GLYPH, glyph)
                item.setToolTip(plain(text))
                if route.page == "podcasts" and unwatched:
                    item.setData(_COUNT, str(unwatched))
                    words = f"{text}, {unwatched} to watch"
                    item.setData(Qt.ItemDataRole.AccessibleTextRole, words)
                elif route.page == "plugins" and updates:
                    item.setData(_COUNT, str(updates))
                    item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{text}, {updates} to update")
                elif route.page == "plugin":
                    text = plugins.here[route.value].name
                    item.setToolTip(plain(text))
                    on = plugins.is_on(route.value)
                    item.setData(_ON, on)
                    words = f"{text}, {'on' if on else 'off'}. Space switches it"
                    item.setData(Qt.ItemDataRole.AccessibleTextRole, words)
            self.places.addItem(item)
            if route and route.key == here:
                self.places.setCurrentItem(item)
        self.places.blockSignals(False)
        self.places.verticalScrollBar().setValue(scrolled)

    def _open_place(self, item: QListWidgetItem) -> None:
        if route := item.data(_ROUTE):
            # Not from inside the list's own event, because opening a page rebuilds the list.
            QTimer.singleShot(0, lambda: self._open_from_sidebar(route))

    def _open_from_sidebar(self, route: Route) -> None:
        self.open(route)
        if route.page == "search":
            self._focus_search()

    def _place_menu(self, at) -> None:
        item = self.places.itemAt(at)
        route = item.data(_ROUTE) if item else None
        if route and route.page == "playlist":
            self.app.playlist_menu(route.value, self).exec(self.places.mapToGlobal(at))

    # --- search ---------------------------------------------------------------------

    def _focus_search(self) -> None:
        self.search_box.setFocus()
        self.search_box.selectAll()

    def _search(self) -> None:
        if words := " ".join(self.search_box.text().split()):
            self.open(Route("search", words))

    # --- messages -------------------------------------------------------------------

    def _show_message(self, text: str, undo: Callable[[], None] | None) -> None:
        self._show_toast(text, "Undo", undo and (lambda: (undo(), self.app.say("Undone"))))

    def _explain_saving(self, text: str) -> None:
        """Once ever, and never over a message about something that went wrong."""
        if not self.toast.isVisible():
            self.app.store.set_setting("told_unsaved", True)
            self._show_toast(text, "", None)

    def _show_offer(self, text: str, button: str, action: Callable[[], None]) -> None:
        self._show_toast(text, button, action)

    def _show_toast(self, text: str, button: str, action: Callable[[], None] | None) -> None:
        self.message.setText(text)
        self._action = action
        self.action.setText(button)
        self.action.setVisible(action is not None)
        self.toast.show()
        self.toast.raise_()
        self._place_toast()
        self._toast_timer.start(TOAST_ACTION_MS if action else TOAST_MS)
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, text))

    def _place_toast(self) -> None:
        room = self.stack.width() - 48
        self.message.setWordWrap(False)
        self.toast.adjustSize()
        if self.toast.width() > room:
            self.message.setWordWrap(True)
            self.toast.resize(room, self.toast.heightForWidth(room))
        corner = self.stack.mapTo(self.centralWidget(), self.stack.rect().bottomLeft())
        x = corner.x() + (self.stack.width() - self.toast.width()) // 2
        self.toast.move(x, corner.y() - self.toast.height() - 14)

    def _show_queue(self, on: bool) -> None:
        self.queue.setVisible(on and self.route.page != "watch")
        self._place_queue()

    def _place_queue(self) -> None:
        """Beside the page, or over it when the window is too narrow for both."""
        beside = self._upper.indexOf(self.queue) >= 0
        if self.width() >= ROOM_FOR_QUEUE:
            if not beside:
                self._upper.addWidget(self.queue)
            return
        if beside:
            self._upper.removeWidget(self.queue)
        whole = self.centralWidget()
        width, height = self.queue.width(), whole.height() - BAR_HEIGHT
        self.queue.setGeometry(whole.width() - width, 0, width, height)
        self.queue.raise_()

    def _run_action(self) -> None:
        if self._action:
            action, self._action = self._action, None
            self.toast.hide()
            action()

    # --- the window itself ----------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_queue()
        if self.toast.isVisible():
            self._place_toast()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.BackButton:
            self._step(-1)
        elif event.button() == Qt.MouseButton.ForwardButton:
            self._step(1)
        super().mouseReleaseEvent(event)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.devices.hide_code()
        super().changeEvent(event)

    def bring_up(self) -> None:
        self.showNormal() if self.isMinimized() else self.show()
        self.raise_()
        self.activateWindow()
        if self.route.page == "watch" and self.page.episode is None:
            self.page.show_episode(self.route.value, play=False)  # closing had ended it

    def quit(self) -> None:
        self._quitting = True
        self.close()

    def closeEvent(self, event) -> None:
        self.hide()
        app = self.app
        if not self._quitting and self.background.stays:
            event.ignore()
            self.devices.hide_code()
            if app.player.playing:
                app.player.toggle()
            self.background.explain()
            return
        self.background.stop()
        self.media_keys.close()
        if watch := self._pages.get("watch:"):
            watch.stop()
        app.plugins.stop()
        app.podcasts.stop()
        self.updates.stop()
        app.player.stop()
        app.extras.stop()
        app.manager.stop()
        app.downloads.cancel_all()
        app.imports.stop()
        app.service.stop()
        app.catalog.stop()
        app.account.stop()
        app.art.stop()
        app.tasks.wait()
        app.downloads.wait()
        app.extras.join()
        app.podcasts.join()
        super().closeEvent(event)
        self.closed.emit()


class _Middle(QWidget):
    """Behind the search box and the page: the colour of what the page is about."""

    def __init__(self, window: MainWindow):
        super().__init__()
        self._window = window
        for signal in (window.app.art.loaded, window.app.player.changed, look.changed):
            signal.connect(self._repaint)

    def _repaint(self, *_) -> None:
        self.update()

    def follow(self, page: QWidget) -> None:
        if isinstance(page, ScrollPage):
            page.verticalScrollBar().valueChanged.connect(self.update)

    def paintEvent(self, event) -> None:
        page = self._window.page
        if isinstance(page, ScrollPage):
            top, height = -page.verticalScrollBar().value(), WASH_HEIGHT
        elif isinstance(page, PlayingPage):
            top, height = 0, self.height()
        else:
            return
        if colour := page.tint():
            wash(self, colour, top, height)


class _Glass(QWidget):
    """The magnifier inside the search box."""

    def __init__(self, box: QLineEdit):
        super().__init__(box)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(13, 10, 20, 20)
        look.changed.connect(self.update)

    def paintEvent(self, event) -> None:
        draw(QPainter(self), "search", look.theme.muted, 0, 0, 20)
