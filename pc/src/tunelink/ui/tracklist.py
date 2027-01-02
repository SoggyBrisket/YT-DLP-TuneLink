"""A list of songs: picture, title, artist, album, where it is, score and length."""

from __future__ import annotations

from collections.abc import Callable
from enum import IntEnum

from PySide6.QtCore import (
    QAbstractTableModel,
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    QRect,
    QRectF,
    Qt,
)
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QMenu,
    QScrollArea,
    QStyledItemDelegate,
    QTableView,
)

from .art import track_picture
from .controller import Controller, Row
from .icons import draw
from .player import Origin
from .theme import look, mix, plain

ROW_HEIGHT = 56
HEADER_HEIGHT = 32
ART = 40


class Column(IntEnum):
    NUMBER = 0
    TITLE = 1
    ALBUM = 2
    STATUS = 3
    SCORE = 4
    LENGTH = 5
    MORE = 6


_HEADINGS = {
    Column.NUMBER: "#",
    Column.TITLE: "Title",
    Column.ALBUM: "Album",
    Column.STATUS: "On this PC",
    Column.SCORE: "Score",
    Column.LENGTH: "Length",
}
_WIDTHS = {
    Column.NUMBER: 48,
    Column.STATUS: 104,
    Column.SCORE: 116,
    Column.LENGTH: 72,
    Column.MORE: 44,
}


def clock_text(ms: int | None) -> str:
    if not ms:
        return ""
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


class _Model(QAbstractTableModel):
    def __init__(self, app: Controller):
        super().__init__()
        self._app = app
        self.rows: list[Row] = []
        self.scores: dict[str, int] = {}
        self.saved: set[str] = set()
        self.last_tip = "More"

    def reset(self, rows: list[Row]) -> None:
        self.beginResetModel()
        self.rows = rows
        self._read()
        self.endResetModel()

    def _read(self) -> None:
        self.scores = self._app.store.scores()
        self.saved = {t.id for t in self._app.store.tracks()}

    def reread(self) -> None:
        self._read()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, Column.MORE))

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(Column)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return _HEADINGS.get(Column(section), "")
        return None

    def status(self, row: Row) -> str:
        done = self._app.downloads.progress(row.track.id)
        if self._app.downloads.is_waiting(row.track.id):
            return "Waiting"
        if done is not None:
            return "Getting…" if done < 0 else f"{done}%"
        if self._app.media.find(row.track.id):
            return "Yes"
        if remote := self._app.manager.remote_file(row.track.id):
            return f"On {remote[0].peer.name}"
        return ""

    def score_text(self, row: Row) -> str:
        return str(self.scores.get(row.track.id, 0)) if row.track.id in self.saved else ""

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row = self.rows[index.row()]
        t, column = row.track, index.column()
        artists = ", ".join(t.artists)
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            spoken = role == Qt.ItemDataRole.AccessibleTextRole
            return {
                Column.NUMBER: str(index.row() + 1),
                Column.TITLE: f"{t.title}, {artists}" if spoken and artists else t.title,
                Column.ALBUM: t.album or "",
                Column.STATUS: self.status(row),
                Column.SCORE: self.score_text(row),
                Column.LENGTH: clock_text(t.duration_ms),
            }.get(column, "")
        if role == Qt.ItemDataRole.ToolTipRole:
            return {
                Column.TITLE: plain("\n".join(filter(None, (t.title, artists)))),
                Column.ALBUM: plain(t.album or ""),
                Column.STATUS: plain(self.status(row)) or "Not downloaded",
                Column.SCORE: "Like or dislike. Songs you like come up more in smart shuffle.",
                Column.MORE: self.last_tip,
            }.get(column)
        return None


class _Delegate(QStyledItemDelegate):
    def __init__(self, view: TrackList, app: Controller):
        super().__init__(view)
        self._view, self._app = view, app

    def paint(self, p: QPainter, option, index) -> None:
        t, view, column = look.theme, self._view, index.column()
        row = view.model().rows[index.row()]
        box = QRectF(option.rect)
        over = index.row() == view.hovered
        selected = view.selectionModel().isRowSelected(index.row(), QModelIndex())
        track = self._app.player.track
        current = track is not None and track.id == row.track.id
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if over or selected:
            self._background(p, box, column, t.raised if selected else t.surface)
        focused = view.hasFocus() and view.currentIndex().row() == index.row()
        if focused and column == Column.NUMBER:
            p.fillRect(QRectF(box.left(), box.top() + 14, 3, box.height() - 28), QColor(t.accent))
        muted = QColor(t.muted)
        if column == Column.NUMBER:
            if over:
                playing = current and self._app.player.playing
                self._icon(p, box, "pause" if playing else "play", t.text)
            elif current:
                self._icon(p, box, "volume", t.accent, 18)
            else:
                self._text(p, box, str(index.row() + 1), muted, Qt.AlignmentFlag.AlignHCenter)
        elif column == Column.TITLE:
            art = QRectF(box.left() + 4, box.center().y() - ART / 2 + 0.5, ART, ART)
            self._app.art.paint(p, art, track_picture(row.track), row.track.id, radius=5)
            words = box.adjusted(ART + 18, 9, -10, -8)
            upper = QRectF(words.left(), words.top(), words.width(), words.height() / 2)
            lower = upper.translated(0, words.height() / 2)
            artists = ", ".join(row.track.artists)
            title = QColor(t.accent if current else t.text)
            self._text(p, upper if artists else words, row.track.title, title, weight=600)
            self._text(p, lower, artists, muted, size=13)
        elif column == Column.ALBUM:
            self._text(p, box.adjusted(0, 0, -12, 0), row.track.album or "", muted, size=13)
        elif column == Column.STATUS:
            self._status(p, box, row, over)
        elif column == Column.SCORE:
            self._score(p, box, row, over)
        elif column == Column.LENGTH:
            text = clock_text(row.track.duration_ms)
            self._text(p, box.adjusted(0, 0, -8, 0), text, muted, Qt.AlignmentFlag.AlignRight)
        elif column == Column.MORE and view.has_crosses:
            self._icon(p, box, "close", t.text if over or selected else t.muted, 18)
        elif column == Column.MORE and (over or selected):
            self._icon(p, box, "more", t.text)
        p.restore()

    def _background(self, p: QPainter, box: QRectF, column: int, colour: str) -> None:
        shown = self._view.shown_columns()
        first, last = column == shown[0], column == shown[-1]
        shape = QPainterPath()
        # Wider than the cell where the row goes on, so that only its ends are round.
        wide = box.adjusted(0 if first else -12, 0, 0 if last else 12, 0)
        shape.addRoundedRect(wide, 8, 8)
        p.save()
        p.setClipRect(box)
        p.fillPath(shape, QColor(colour))
        p.restore()

    def _status(self, p: QPainter, box: QRectF, row: Row, over: bool) -> None:
        t, text = look.theme, self._view.model().status(row)
        if text == "Yes":
            self._icon(p, box, "check", t.accent, 18)
        elif text.startswith("On "):
            draw(p, "phone", t.muted, box.left() + 4, box.center().y() - 9, 18)
            self._text(p, box.adjusted(26, 0, -4, 0), text[3:], QColor(t.muted), size=12)
        elif text:
            self._text(p, box, text, QColor(t.accent), Qt.AlignmentFlag.AlignHCenter, size=12)
        elif (over or self._view.offers_download) and row.track.video_id:
            self._icon(p, box, "download", t.text if over else t.accent, 18)

    def _score(self, p: QPainter, box: QRectF, row: Row, over: bool) -> None:
        t, text = look.theme, self._view.model().score_text(row)
        points = int(text or 0)
        colour = t.accent if points > 0 else t.text if points < 0 else t.muted
        shown = f"+{text}" if points > 0 else text.replace("-", "−")
        self._text(p, box, shown, QColor(colour), Qt.AlignmentFlag.AlignHCenter, weight=600)
        if over:
            y = box.center().y() - 9
            draw(p, "like", t.text, box.left() + 10, y, 18)
            if text:
                draw(p, "dislike", t.text, box.right() - 28, y, 18)

    def _icon(self, p: QPainter, box: QRectF, name: str, colour: str, size: int = 20) -> None:
        draw(p, name, colour, box.center().x() - size / 2, box.center().y() - size / 2, size)

    def _text(self, p, box, text, colour, align=Qt.AlignmentFlag.AlignLeft, *, size=14, weight=400):
        font = QFont(self._view.font())
        font.setPixelSize(size)
        font.setWeight(QFont.Weight(weight))
        p.setFont(font)
        p.setPen(colour)
        room = Qt.TextElideMode.ElideRight
        text = QFontMetrics(font).elidedText(text.replace("\n", " "), room, int(box.width()))
        p.drawText(box, align | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine, text)


class TrackList(QTableView):
    """As tall as its songs, so that the page around it scrolls as one."""

    def __init__(self, app: Controller, headed: bool = True, has_crosses: bool = False):
        """has_crosses: each row ends in a cross that takes it off the list, instead of its menu."""
        super().__init__()
        self._app, self._headed, self.has_crosses = app, headed, has_crosses
        self.hovered = -1
        self.offers_download = False  # the button shows on every row, not only under the pointer
        self._pressed_at = 0.0
        self.origin = Origin("")
        self.on_remove: Callable[[list[Row]], None] | None = None
        self.on_move: Callable[[Row, int], None] | None = None
        self.setModel(_Model(app))
        if has_crosses:
            self.model().last_tip = "Remove from this list"
        self.setItemDelegate(_Delegate(self, app))
        self.setAccessibleName("Songs")
        self.setMouseTracking(True)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setTabKeyNavigation(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(0)
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        header = _Header(self)
        self.setHorizontalHeader(header)
        header.setVisible(headed)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(Column.TITLE, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(1)
        for column, width in _WIDTHS.items():
            self.setColumnWidth(column, width)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda at: self.menu().exec(self.viewport().mapToGlobal(at))
        )
        self.clicked.connect(self._on_click)
        self.doubleClicked.connect(self._on_double_click)
        self._shortcut("Return", self.play_selected)
        self._shortcut("Enter", self.play_selected)
        self._shortcut(QKeySequence.StandardKey.Delete, self.remove_selected)
        self._shortcut("Alt+Up", lambda: self.move_selected(-1))
        self._shortcut("Alt+Down", lambda: self.move_selected(1))
        app.art.loaded.connect(self._repaint)
        app.downloads.changed.connect(self._repaint)
        app.player.changed.connect(self._repaint)
        app.scores_changed.connect(self.model().reread)
        app.library_changed.connect(self.model().reread)
        look.changed.connect(self._repaint)

    def _repaint(self, *_) -> None:
        self.viewport().update()

    def _shortcut(self, key, action: Callable[[], None]) -> None:
        a = QAction(self)
        a.setShortcut(QKeySequence(key))
        a.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        a.triggered.connect(lambda: action())
        self.addAction(a)

    # --- contents -------------------------------------------------------------------

    @property
    def rows(self) -> list[Row]:
        return self.model().rows

    def show_rows(self, rows: list[Row], origin: Origin) -> None:
        """Keeps what is selected, as far as it's still there."""
        chosen = {r.item_id or r.track.id for r in self.selected()}
        self.origin = origin
        self.model().reset(rows)
        self.setFixedHeight(len(rows) * ROW_HEIGHT + (HEADER_HEIGHT if self._headed else 0) + 2)
        self._arrange()
        for n, r in enumerate(rows):
            if (r.item_id or r.track.id) in chosen:
                self._select(n, QItemSelectionModel.SelectionFlag.Select)

    def _select(self, n: int, flag: QItemSelectionModel.SelectionFlag) -> None:
        rows = QItemSelectionModel.SelectionFlag.Rows
        self.selectionModel().select(self.model().index(n, 0), flag | rows)

    def selected(self) -> list[Row]:
        chosen = self.selectionModel().selectedRows()
        return [self.rows[i.row()] for i in sorted(chosen, key=lambda i: i.row())]

    def shown_columns(self) -> list[int]:
        return [c for c in Column if not self.isColumnHidden(c)]

    def _arrange(self) -> None:
        width = self.viewport().width()
        self.setColumnHidden(Column.ALBUM, width < 720 or not any(r.track.album for r in self.rows))
        self.setColumnHidden(Column.LENGTH, width < 460)
        self.setColumnHidden(Column.STATUS, width < 560 and not self.offers_download)
        self.setColumnWidth(Column.ALBUM, int(width * 0.24))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def currentChanged(self, current, previous) -> None:
        super().currentChanged(current, previous)
        self._repaint()
        page = self.parentWidget()
        while page and not isinstance(page, QScrollArea):
            page = page.parentWidget()
        if page and current.isValid() and self.hasFocus():
            middle = self.viewport().mapTo(page.widget(), self.visualRect(current).center())
            page.ensureVisible(page.widget().width() // 2, middle.y(), 0, ROW_HEIGHT)

    # --- pointing -------------------------------------------------------------------

    def _hover(self, row: int) -> None:
        if row != self.hovered:
            self.hovered = row
            self._repaint()

    def mouseMoveEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        self._hover(index.row())
        active = (Column.NUMBER, Column.STATUS, Column.SCORE, Column.MORE)
        hand = index.isValid() and index.column() in active
        self.setCursor(Qt.CursorShape.PointingHandCursor if hand else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._pressed_at = event.position().x()
        super().mousePressEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover(-1)
        super().leaveEvent(event)

    def _on_click(self, index: QModelIndex) -> None:
        row, column = self.rows[index.row()], index.column()
        box = self.visualRect(index)
        x = self._pressed_at - box.left()
        if column == Column.NUMBER:
            track = self._app.player.track
            if track and track.id == row.track.id and not self._app.player.loading:
                self._app.player.toggle()
            else:
                self.play_row(index.row())
        elif column == Column.SCORE:
            self.click_score(row, x / max(1, box.width()))
        elif column == Column.STATUS and not self.model().status(row):
            if self.offers_download:
                self._app.save(row.track)  # which also says when it is done
            else:
                self._app.download([row.track])
        elif column == Column.MORE and self.has_crosses:
            self.on_remove([row])
        elif column == Column.MORE:
            self.menu().exec(self.viewport().mapToGlobal(QPoint(box.left(), box.bottom())))

    def click_score(self, row: Row, part: float) -> None:
        if part < 0.38:
            self._app.vote([row.track], True)
        elif part > 0.62 and row.track.id in self.model().saved:
            self._app.vote([row.track], False)

    def _on_double_click(self, index: QModelIndex) -> None:
        if index.column() in (Column.TITLE, Column.ALBUM, Column.LENGTH):
            self.play_row(index.row())

    # --- doing ----------------------------------------------------------------------

    def play_row(self, n: int) -> None:
        self._app.play_all([r.track for r in self.rows], n, self.origin)

    def play_selected(self) -> None:
        if rows := self.selected():
            self.play_row(self.rows.index(rows[0]))

    def remove_selected(self) -> None:
        if self.on_remove and (rows := self.selected()):
            self.on_remove(rows)

    def move_selected(self, by: int) -> None:
        rows = self.selected()
        if self.on_move is None or len(rows) != 1:
            return
        to = self.rows.index(rows[0]) + by
        if 0 <= to < len(self.rows):
            self.on_move(rows[0], to)
            self.setCurrentIndex(self.model().index(to, Column.TITLE))

    def menu(self) -> QMenu:
        rows = self.selected()

        def more(menu: QMenu) -> None:
            if self.on_move and len(rows) == 1:
                menu.addSeparator()
                menu.addAction("Move up\tAlt+Up", lambda: self.move_selected(-1))
                menu.addAction("Move down\tAlt+Down", lambda: self.move_selected(1))
            if self.on_remove:
                menu.addSeparator()
                where = "this playlist" if rows[0].item_id else "library"
                where = "this list" if self.has_crosses else where
                menu.addAction(f"Remove from {where}\tDel", self.remove_selected)

        menu = self._app.song_menu(rows, self, more)
        if len(rows) == 1:
            first = menu.actions()[0]
            play = QAction("Play", menu)
            play.triggered.connect(self.play_selected)
            menu.insertAction(first, play)
        return menu


class _Header(QHeaderView):
    def __init__(self, parent: QTableView):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFixedHeight(HEADER_HEIGHT)
        self.setSectionsClickable(False)
        self.setAccessibleName("Column names")

    def paintSection(self, p: QPainter, box: QRect, section: int) -> None:
        t = look.theme
        p.save()
        p.setPen(mix(t.background, t.line, 0.8))
        p.drawLine(box.bottomLeft(), box.bottomRight())
        font = QFont(self.font())
        font.setPixelSize(12)
        p.setFont(font)
        p.setPen(QColor(t.muted))
        middle = (Column.NUMBER, Column.STATUS, Column.SCORE)
        align = Qt.AlignmentFlag.AlignLeft
        if section in middle:
            align = Qt.AlignmentFlag.AlignHCenter
        elif section == Column.LENGTH:
            align, box = Qt.AlignmentFlag.AlignRight, box.adjusted(0, 0, -8, 0)
        elif section == Column.TITLE:
            box = box.adjusted(4, 0, 0, 0)
        text = _HEADINGS.get(Column(section), "")
        p.drawText(box, align | Qt.AlignmentFlag.AlignVCenter, text)
        p.restore()

    def paintEvent(self, event) -> None:
        p = QPainter(self.viewport())
        for section in range(self.count()):
            if not self.isSectionHidden(section):
                at = self.sectionViewportPosition(section)
                self.paintSection(
                    p, QRect(at, 0, self.sectionSize(section), HEADER_HEIGHT), section
                )
