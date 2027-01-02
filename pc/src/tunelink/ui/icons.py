"""The app's own line icons, drawn on a 24 by 24 grid and coloured from the theme."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QAbstractButton, QWidget

from .theme import look, mix, plain

_THUMB = (
    "M7 11v9H4.5A1.5 1.5 0 0 1 3 18.5v-6A1.5 1.5 0 0 1 4.5 11zM7 11l3.6-7.4c1.5 0 2.7 1.2 2.7 2.7"
    "V9.5h5.1c1.3 0 2.3 1.2 2.1 2.5l-1 6c-.2 1.2-1.2 2-2.3 2H7"
)
# "fill:" shapes are solid, all others are lines.
_SHAPES = {
    "home": "M4 11l8-7 8 7v8.5a1 1 0 0 1-1 1h-4.5V14h-5v6.5H5a1 1 0 0 1-1-1z",
    "search": "M10.5 4a6.5 6.5 0 1 0 0 13a6.5 6.5 0 0 0 0-13zM15.3 15.3L20.5 20.5",
    "library": "M5 4v16M10 4v16M14.5 4.6l5 14.8",
    "devices": "M3 5.5h12.5v3M3 5.5v9.5h9M7 19h5M15 10.5h6v10h-6zM17.5 18h1",
    "settings": "M4 7h9M18 7h2M4 17h2M11 17h9M15.5 4.7a2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 0 0 0-4.6z"
    "M8.5 14.7a2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 0 0 0-4.6z",
    "music": "M9 17.5V5.5l10-2v12M6.5 15a2.5 2.5 0 1 0 0 5a2.5 2.5 0 0 0 0-5z"
    "M16.5 13a2.5 2.5 0 1 0 0 5a2.5 2.5 0 0 0 0-5z",
    "video": "M3 6.5h18v11H3zM10 9.5l5 2.5-5 2.5z",
    "playlist": "M4 6h12M4 11h12M4 16h6M17 19v-6l4 1.5M15 17a2 2 0 1 0 0 4a2 2 0 0 0 0-4z",
    "podcast": "M12 8a2.4 2.4 0 1 0 0 4.8a2.4 2.4 0 0 0 0-4.8zM7.2 15.6a7.4 7.4 0 1 1 9.6 0"
    "M12 13v7.5",
    "earlier": "M5 4.5v5h5M5.4 9.3a7.8 7.8 0 1 1-1 5.2",
    "later": "M19 4.5v5h-5M18.6 9.3a7.8 7.8 0 1 0 1 5.2",
    "expand": "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
    "shrink": "M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5",
    "plugin": "M9 3.5v5M15 3.5v5M6 8.5h12v4a6 6 0 0 1-12 0zM12 18.5v2.5",
    "mic": "M12 3.5a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0v-5a3 3 0 0 0-3-3zM5.5 11.5a6.5 6.5 0 0 0 13 0"
    "M12 18v3M8.5 21h7",
    "wave": "M3 12h2.5M8 8.5v7M11 5v14M14 9v6M17 7v10M19.5 12H21",
    "bars": "M4.5 20v-6M9.5 20V7M14.5 20v-9M19.5 20V4",
    "globe": "M12 3.5a8.5 8.5 0 1 0 0 17a8.5 8.5 0 0 0 0-17zM3.5 12h17"
    "M12 3.5c5 5 5 12 0 17M12 3.5c-5 5-5 12 0 17",
    "ear": "M9 17.5V5.5l8-1.7V12M6.7 15.2a2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 0 0 0-4.6z"
    "M17 14.2a2.8 2.8 0 1 0 0 5.6a2.8 2.8 0 0 0 0-5.6zM19 19l2 2",
    "plus": "M12 5v14M5 12h14",
    "signed": "M12 3.5l7 2.5v5.5c0 4.3-2.9 7.6-7 9c-4.1-1.4-7-4.7-7-9V6zM9 11.8l2.2 2.2 4-4.2",
    "check": "M5 12.5l4.5 4.5L19 7.5",
    "download": "M12 4v11M7.5 11l4.5 4.5L16.5 11M5 20h14",
    "phone": "M7.5 3h9v18h-9zM11 18h2",
    "close": "M6 6l12 12M18 6L6 18",
    "back": "M14.5 5.5L8 12l6.5 6.5",
    "forward": "M9.5 5.5L16 12l-6.5 6.5",
    "down": "M5.5 9.5L12 16l6.5-6.5",
    "queue": "M4 6h16M4 11h16M4 16h9M16 14.5v6l4.5-3z",
    "lyrics": "M4 5h16v11h-8l-4 4v-4H4zM8 9h8M8 12.5h5",
    "volume": "M4 9.5v5h3.5l4.5 4V5.5l-4.5 4zM15.5 9a4 4 0 0 1 0 6M18 6.5a8 8 0 0 1 0 11",
    "mute": "M4 9.5v5h3.5l4.5 4V5.5l-4.5 4zM16 9.5l5 5M21 9.5l-5 5",
    "shuffle": "M3 7h3.5c4.5 0 6 10 10.5 10h3.5M3 17h3.5c1.7 0 3-1.4 4-3.2"
    "M13.2 9.5C14.2 8 15.4 7 17 7h3.5M18 4.5L20.5 7 18 9.5M18 14.5l2.5 2.5-2.5 2.5",
    "repeat": "M17 3.5L20 6.5 17 9.5M20 6.5H7.5a3.5 3.5 0 0 0-3.5 3.5v1.5"
    "M7 20.5L4 17.5 7 14.5M4 17.5h12.5a3.5 3.5 0 0 0 3.5-3.5v-1.5",
    "like": _THUMB,
    "play": "fill:M7 4.2c0-.8.9-1.3 1.6-.9l11.5 7.8c.6.4.6 1.3 0 1.7L8.6 20.7"
    "c-.7.5-1.6 0-1.6-.8z",
    "pause": "fill:M6 4h4.2v16H6zM13.8 4H18v16h-4.2z",
    "next": "fill:M5 5.2c0-.8.9-1.2 1.5-.8L15 11V5h3v14h-3v-6l-8.5 6.6c-.6.4-1.5 0-1.5-.8z",
    "previous": "fill:M19 5.2c0-.8-.9-1.2-1.5-.8L9 11V5H6v14h3v-6l8.5 6.6c.6.4 1.5 0 1.5-.8z",
    "more": "fill:M5 10.2a1.8 1.8 0 1 0 0 3.6a1.8 1.8 0 0 0 0-3.6z"
    "M12 10.2a1.8 1.8 0 1 0 0 3.6a1.8 1.8 0 0 0 0-3.6z"
    "M19 10.2a1.8 1.8 0 1 0 0 3.6a1.8 1.8 0 0 0 0-3.6z",
}  # fmt: skip


@lru_cache(maxsize=400)
def pixmap(name: str, colour: str, size: int, ratio: float = 1.0, solid: bool = False) -> QPixmap:
    turned = name == "dislike"
    shape = _SHAPES["like" if turned else name]
    filled = shape.startswith("fill:")
    paint = (
        f'fill="{colour}"'
        if filled
        else f'fill="{colour if solid else "none"}" stroke="{colour}" stroke-width="1.8"'
        ' stroke-linecap="round" stroke-linejoin="round"'
    )
    turn = ' transform="rotate(180 12 12)"' if turned else ""
    path = shape.removeprefix("fill:")
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{path}" {paint}{turn}/></svg>'
    )
    picture = QPixmap(round(size * ratio), round(size * ratio))
    picture.setDevicePixelRatio(ratio)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(0, 0, size, size))
    painter.end()
    return picture


def draw(painter: QPainter, name: str, colour, x: float, y: float, size: int, solid=False) -> None:
    ratio = painter.device().devicePixelRatioF()
    colour = QColor(colour).name()
    painter.drawPixmap(round(x), round(y), pixmap(name, colour, size, ratio, solid))


def icon(name: str) -> QIcon:
    return QIcon(pixmap(name, look.theme.text, 20, 2.0))


class IconButton(QAbstractButton):
    """An icon with a round highlight. label is its tooltip and what screen readers say."""

    def __init__(self, name: str, label: str, size: int = 36, parent: QWidget | None = None):
        super().__init__(parent)
        self._name = name
        self._filled = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_label(label)
        look.changed.connect(self.update)

    def set_label(self, label: str) -> None:
        if label != self.accessibleName():
            self.setToolTip(plain(label))
            self.setAccessibleName(label)

    def set_icon(self, name: str) -> None:
        if name != self._name:
            self._name = name
            self.update()

    def set_filled(self) -> IconButton:
        """On a disc in the theme's colour: the one main button of its area."""
        self._filled = True
        return self

    def sizeHint(self) -> QSize:
        return self.size()

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:
        t = look.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        disc = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        over = self.underMouse() and self.isEnabled()
        p.setPen(Qt.PenStyle.NoPen)
        if self._filled:
            on = mix(t.accent, t.text, 0.2) if over else QColor(t.accent)
            p.setBrush(on if self.isEnabled() else QColor(t.raised))
            p.drawEllipse(disc)
            colour = t.on_accent
        else:
            if over:
                p.setBrush(QColor(t.raised))
                p.drawEllipse(disc)
            colour = t.accent if self.isChecked() else t.text if over else t.muted
        if not self.isEnabled():
            colour = mix(t.background, t.muted, 0.5)
        size = round(self.width() * (0.5 if self._filled else 0.56))
        at = (self.width() - size) / 2
        draw(p, self._name, colour, at, at, size, self.isChecked() and "like" in self._name)
        if self.isChecked() and not self._filled:  # not by colour alone
            p.setBrush(QColor(t.accent))
            p.drawEllipse(QRectF(self.width() / 2 - 2, self.height() - 5, 4, 4))
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t.text if self._filled else t.accent), 2))
            p.drawEllipse(disc)
