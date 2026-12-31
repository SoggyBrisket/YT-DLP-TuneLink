"""Pictures with a title below that open or play something, and rows of them."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from tunelink.media.pages import Card, Kind

from .art import Art
from .icons import IconButton, draw
from .theme import look, mix, plain

GAP = 16
WORDS = 52  # height of the two lines under a picture
_GLYPHS = {
    Kind.ALBUM: "music",
    Kind.ARTIST: "music",
    Kind.PLAYLIST: "playlist",
    Kind.MIX: "shuffle",
}


def role(widget: QWidget, name: str) -> QWidget:
    """Which of the theme's styles it gets."""
    widget.setProperty("role", name)
    return widget


def label(text: str, style: str = "", wrap: bool = False) -> QLabel:
    made = QLabel(text)
    made.setTextFormat(Qt.TextFormat.PlainText)  # much of it comes from the web or a phone
    made.setWordWrap(wrap)
    return role(made, style)


def breakable(text: str) -> str:
    """Lets a line also end inside a very long word, such as an address. It would push the whole
    page past its edge otherwise."""
    return re.sub(r"\S{12}(?=\S{12})", lambda m: m[0] + "\u200b", text)


class Switch(QCheckBox):
    """A check box that looks like an on and off switch."""

    def __init__(self, text: str, wrap: bool = False):
        super().__init__(text)
        self._wrap = wrap
        if wrap:
            policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        look.changed.connect(self.update)

    def sizeHint(self) -> QSize:
        return QSize(56 + self.fontMetrics().horizontalAdvance(self.text()), 30)

    def minimumSizeHint(self) -> QSize:
        return QSize(180, 30).boundedTo(self.sizeHint()) if self._wrap else self.sizeHint()

    def heightForWidth(self, width: int) -> int:
        if not self._wrap:
            return super().heightForWidth(width)
        words = QRect(0, 0, max(1, width - 54), 10_000)
        flags = Qt.TextFlag.TextWordWrap
        return max(30, self.fontMetrics().boundingRect(words, flags, self.text()).height() + 12)

    def hitButton(self, at: QPoint) -> bool:
        return self.rect().contains(at)

    def paintEvent(self, event) -> None:
        t, on = look.theme, self.isChecked()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        middle = self.height() / 2
        track = QRectF(2, middle - 11, 40, 22)
        p.setPen(QPen(QColor(t.accent if on else t.muted), 1.5))
        p.setBrush(QColor(t.accent if on else t.surface))
        p.drawRoundedRect(track, 11, 11)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.on_accent if on else t.muted))
        p.drawEllipse(QPointF(31 if on else 13, middle), 7, 7)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t.text), 1.5))
            p.drawRoundedRect(track.adjusted(-1, -2, 1, 2), 13, 13)
        p.setPen(QColor(t.text))
        words = QRectF(54, 0, self.width() - 54, self.height())
        flags = Qt.AlignmentFlag.AlignVCenter | (Qt.TextFlag.TextWordWrap if self._wrap else 0)
        p.drawText(words, flags, self.text())


@dataclass(frozen=True)
class Tile:
    title: str
    subtitle: str
    picture: str | None
    seed: str
    open: Callable[[], None]
    play: Callable[[], None] | None = None
    glyph: str = "music"
    wide: bool = False  # for videos
    round: bool = False  # for artists


def card_tile(card: Card, open: Callable[[], None], play: Callable[[], None] | None) -> Tile:
    return Tile(
        card.title, card.subtitle or card.kind.value, card.thumbnail_url, card.id, open,
        None if card.kind is Kind.ARTIST else play,
        _GLYPHS[card.kind], round=card.kind is Kind.ARTIST,
    )  # fmt: skip


class TileButton(QAbstractButton):
    def __init__(self, art: Art, tile: Tile, parent: QWidget | None = None):
        super().__init__(parent)
        self._art, self.tile = art, tile
        self.setAccessibleName(f"{tile.title}, {tile.subtitle}" if tile.subtitle else tile.title)
        self.setToolTip(plain(tile.title))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(lambda: tile.open())
        self._play = None
        if tile.play:
            self._play = IconButton("play", f"Play {tile.title}", 44, self).set_filled()
            self._play.clicked.connect(lambda: tile.play())
            self._play.hide()
        art.loaded.connect(self._loaded)
        look.changed.connect(self.update)

    def _loaded(self, url: str) -> None:
        if url == self.tile.picture:
            self.update()

    def height_for(self, width: int) -> int:
        return self._picture_height(width) + WORDS

    def _picture_height(self, width: int) -> int:
        return round(width * 9 / 16) if self.tile.wide else width

    def resizeEvent(self, event) -> None:
        if self._play:
            bottom = self._picture_height(self.width()) - 52
            self._play.move(self.width() - 52, bottom)

    def event(self, event) -> bool:
        kinds = (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.FocusIn, QEvent.Type.FocusOut)
        handled = super().event(event)
        if event.type() in kinds:
            if self._play:
                focused = self.hasFocus() or self._play.hasFocus()
                self._play.setVisible(self.underMouse() or focused)
            self.update()
        return handled

    def paintEvent(self, event) -> None:
        t = look.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(1, 1, self.width() - 2, self._picture_height(self.width()) - 2)
        radius = box.width() / 2 if self.tile.round else 8
        self._art.paint(p, box, self.tile.picture, self.tile.seed, radius=radius,
                        glyph=self.tile.glyph)  # fmt: skip
        if self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 60))
            p.drawRoundedRect(box, radius, radius)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t.accent), 2))
            p.drawRoundedRect(box, radius, radius)
        align = Qt.AlignmentFlag.AlignHCenter if self.tile.round else Qt.AlignmentFlag.AlignLeft
        for text, colour, size, weight, top in (
            (self.tile.title, t.text, 14, 600, 8),
            (self.tile.subtitle, t.muted, 13, 400, 28),
        ):
            font = QFont(self.font())
            font.setPixelSize(size)
            font.setWeight(QFont.Weight(weight))
            p.setFont(font)
            p.setPen(QColor(colour))
            text = QFontMetrics(font).elidedText(
                text.replace("\n", " "), Qt.TextElideMode.ElideRight, self.width()
            )
            p.drawText(QRectF(0, box.bottom() + top, self.width(), 20), align, text)


class TileGrid(QWidget):
    """Tiles that share the width. One row with buttons to move along it, or all rows."""

    def __init__(self, art: Art, title: str, tiles: list[Tile], one_row: bool = True):
        super().__init__()
        self._one_row = one_row
        self._first = 0
        self._area = QWidget()
        self.tiles = [TileButton(art, tile, self._area) for tile in tiles]
        self._least = 230 if tiles and tiles[0].wide else 150
        self._back = IconButton("back", f"Earlier in {title}")
        self._forward = IconButton("forward", f"More in {title}")
        self._back.clicked.connect(lambda: self._turn(-1))
        self._forward.clicked.connect(lambda: self._turn(1))
        self.top = QHBoxLayout()
        self.top.addWidget(label(title, "section"), 1)
        self.top.addWidget(self._back)
        self.top.addWidget(self._forward)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        if title:
            layout.addLayout(self.top)
        layout.addWidget(self._area)

    def _across(self) -> int:
        return max(2, (self.width() + GAP) // (self._least + GAP))

    def _turn(self, by: int) -> None:
        self._first = max(0, min(self._first + by * self._across(), len(self.tiles) - 1))
        self._place()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def _place(self) -> None:
        across = self._across()
        self._first -= self._first % across
        width = (self.width() - GAP * (across - 1)) // across
        height = self.tiles[0].height_for(width) if self.tiles else 0
        shown = range(self._first, self._first + across) if self._one_row else range(10**6)
        last = 0
        for n, tile in enumerate(self.tiles):
            tile.setVisible(n in shown)
            if n in shown:
                line, column = divmod(n - self._first, across)
                tile.setGeometry(column * (width + GAP), line * (height + GAP), width, height)
                last = line
        self._area.setFixedHeight((last + 1) * (height + GAP) - GAP if self.tiles else 0)
        more = self._one_row and len(self.tiles) > across
        for button in (self._back, self._forward):
            button.setVisible(more)
        self._back.setEnabled(self._first > 0)
        self._forward.setEnabled(self._first + across < len(self.tiles))


class Picture(QWidget):
    """One large or small picture that follows what it is told to show."""

    def __init__(self, art: Art, size: int, glyph: str = "music", radius: float = 8):
        super().__init__()
        self._art, self._glyph, self._radius = art, glyph, radius
        self._url: str | None = None
        self._seed = ""
        self.setFixedSize(size, size)
        art.loaded.connect(self._loaded)
        look.changed.connect(self.update)

    def _loaded(self, url: str) -> None:
        if url == self._url:
            self.update()

    def show_picture(self, url: str | None, seed: str) -> None:
        self._url, self._seed = url, seed
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        box = QRectF(self.rect())
        if self._seed:
            self._art.paint(p, box, self._url, self._seed, radius=self._radius, glyph=self._glyph)
            return
        t = look.theme
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.surface))
        p.drawRoundedRect(box, self._radius, self._radius)
        size = round(self.width() * 0.4)
        at = box.center() - QPointF(size / 2, size / 2)
        draw(p, self._glyph, mix(t.background, t.muted, 0.6), at.x(), at.y(), size)
