"""World radio: a map with live radio stations, in a window of its own. TuneLink starts this file as a
program of its own. How the two talk is in TuneLink's plugins/host.py.

Zoomed out, the map only shows how many stations each country has, which is one question to the
directory. Stations are asked for once the map stands still, and only for the part that is shown.
"""

from __future__ import annotations

import array
import contextlib
import json
import math
import os
import struct
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

sys.path.append(str(Path(__file__).resolve().parent))  # TuneLink starts Python without it

from atlas import Atlas, Zones, distance_km, to_degrees, to_map
from directory import Directory, Station, asdict, saved

STATIONS_BELOW = 50.0  # degrees of longitude in view. Above that, only the countries' numbers
CLOSEST = 0.15
STILL_MS = 500  # the map has to rest for so long before anything is asked
DOT = 26  # pixels. Stations nearer than that are drawn as one, with their number
WAIT_MS = 20_000  # for a station's first sound
LATELY = 8
PAUSES = 3  # the version of TuneLink's messages from which it can pause its music
FINDER = "song-finder"  # the plugin that can name the song on air
FINDER_WAIT_MS = 45_000  # for its answer. It listens for up to 17 seconds
ASK = "What's playing?"
SEA, LAND, EDGE, LAKE = QColor("#0E1722"), QColor("#25303F"), QColor("#4A5A70"), QColor("#142030")
TEXT, MUTED, ACCENT, ON_ACCENT = (
    QColor("#F3F4F8"),
    QColor("#A3A9BC"),
    QColor("#8EA2FF"),
    QColor("#0B0D13"),
)
STYLE = """
* { color: #F3F4F8; font-size: 14px; }
QWidget#window { background: #12141C; }
QLabel#title { font-size: 18px; font-weight: 600; }
QLabel#name { font-size: 16px; font-weight: 600; }
QLabel#clock { font-size: 22px; font-weight: 600; }
QLabel#muted { color: #A3A9BC; }
QLineEdit { background: #1B1E29; border: 1px solid #2F3446; border-radius: 8px; padding: 8px; }
QLineEdit:focus { border-color: #8EA2FF; }
QListWidget { background: transparent; border: none; outline: none; }
QListWidget::item { padding: 8px; border-radius: 8px; }
QListWidget::item:hover { background: #1B1E29; }
QListWidget::item:selected { background: #262A38; color: #F3F4F8; }
QPushButton { background: #1B1E29; border: 1px solid #2F3446; border-radius: 8px; padding: 7px 14px; }
QPushButton:hover, QPushButton:focus { background: #262A38; border-color: #8EA2FF; }
QPushButton:disabled { color: #6B7186; }
QSlider::groove:horizontal { height: 4px; background: #2F3446; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #8EA2FF; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; margin: -5px 0; border-radius: 7px; background: #F3F4F8; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #2F3446; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {
  background: transparent; height: 0; }
"""


def tell(t: str, **fields) -> None:
    try:
        sys.stdout.write(json.dumps({"t": t, **fields}) + "\n")
        sys.stdout.flush()
    except OSError:
        os._exit(0)  # TuneLink is gone


def listen(give: Callable[[bytes, bytes], None]) -> None:
    """Messages from TuneLink. When they end, so does this program, whatever it is doing."""
    source = sys.stdin.buffer
    while True:
        head = source.read(5)
        if len(head) < 5:
            os._exit(0)
        give(head[:1], source.read(struct.unpack("<I", head[1:])[0]))


def few(rings: list[list[tuple[float, float]]], gap: float) -> list[list[tuple[float, float]]]:
    """With fewer points, for when the map is small."""
    made = []
    for ring in rings:
        part = [ring[0]]
        for p in ring[1:]:
            if abs(p[0] - part[-1][0]) + abs(p[1] - part[-1][1]) >= gap:
                part.append(p)
        if len(part) > 2:
            made.append(part)
    return made


def path_of(rings: list[list[tuple[float, float]]], closed: bool = True) -> QPainterPath:
    path = QPainterPath()
    for ring in rings:
        path.moveTo(*ring[0])
        for p in ring[1:]:
            path.lineTo(*p)
        if closed:
            path.closeSubpath()
    return path


class Map(QWidget):
    """Where it looks is `middle`, on the square map of 1 by 1, and `size`, that map's width in pixels."""

    rested = Signal()
    picked_country = Signal(str)
    picked = Signal(object, bool)  # stations, and whether they all lie on one spot

    def __init__(self, atlas: Atlas):
        super().__init__()
        self.atlas = atlas
        self.middle, self.size_ = [0.53, 0.40], 0.0
        self.counts: dict[str, int] = {}
        self.stations: dict[str, Station] = {}
        self.playing = ""
        self._spots: list[tuple[QRectF, str | list[Station]]] = []
        self._grouped: list[tuple[float, float, list[Station]]] = []
        self._grouped_for: tuple[float, int] | None = None
        self._pressed: QPointF | None = None
        self._dragged = False
        shapes = [c.rings for c in atlas.countries]
        self._land = [
            [path_of(r) for r in shapes],
            [path_of(r) for r in (few(s, 0.0012) for s in shapes)],
        ]
        self._lakes, self._states = path_of(atlas.lakes), path_of(atlas.states, closed=False)
        self._rest = QTimer(self, singleShot=True, interval=STILL_MS)
        self._rest.timeout.connect(self.rested)
        self.setMinimumSize(420, 320)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Map of the world")

    # --- where it looks -----------------------------------------------------------------

    @property
    def degrees(self) -> float:
        """How much of the world's width is in view."""
        return 360 * self.width() / self.size_ if self.size_ else 360.0

    @property
    def shows_stations(self) -> bool:
        return self.degrees < STATIONS_BELOW

    def view(self) -> tuple[float, float, float]:
        """The circle around all that is in view: its middle in degrees, and km to the corners."""
        x, y = to_degrees(*self.middle)
        corners = [
            to_degrees(*self._at(QPointF(px, py)))
            for px in (0, self.width())
            for py in (0, self.height())
        ]
        return x, y, max(distance_km(x, y, *c) for c in corners)

    def _at(self, p: QPointF) -> tuple[float, float]:
        return (
            self.middle[0] + (p.x() - self.width() / 2) / self.size_,
            self.middle[1] + (p.y() - self.height() / 2) / self.size_,
        )

    def _pixel(self, u: float, v: float) -> QPointF:
        return QPointF(
            (u - self.middle[0]) * self.size_ + self.width() / 2,
            (v - self.middle[1]) * self.size_ + self.height() / 2,
        )

    def _moved(self) -> None:
        smallest = max(self.width(), self.height() / 0.8)
        self.size_ = max(smallest, min(self.size_, self.width() * 360 / CLOSEST))
        half = self.width() / self.size_ / 2, self.height() / self.size_ / 2
        top, bottom = to_map(0, 84)[1], to_map(0, -70)[1]
        self.middle[0] = max(half[0], min(1 - half[0], self.middle[0]))
        low, high = top + half[1], bottom - half[1]
        self.middle[1] = max(low, min(high, self.middle[1])) if low < high else (low + high) / 2
        self._rest.start()
        self.update()

    def zoom(self, by: float, around: QPointF | None = None) -> None:
        p = around or QPointF(self.width() / 2, self.height() / 2)
        u, v = self._at(p)
        self.size_ = max(self.width(), min(self.size_ * by, self.width() * 360 / CLOSEST))
        self.middle = [
            u - (p.x() - self.width() / 2) / self.size_,
            v - (p.y() - self.height() / 2) / self.size_,
        ]
        self._moved()

    def go(self, x: float, y: float, degrees: float) -> None:
        self.middle, self.size_ = list(to_map(x, y)), self.width() * 360 / degrees
        self._moved()

    def go_to_country(self, code: str) -> None:
        if not (c := self.atlas.by_code.get(code)):
            return
        ring = max(c.rings, key=lambda r: abs(area_of(r)))
        across = [p[0] for p in ring]
        down = [p[1] for p in ring]
        wide = (max(across) - min(across)) * 1.3 * 360
        high = (max(down) - min(down)) * 1.3 * 360 * self.width() / max(1, self.height())
        self.go(c.x, c.y, max(1.0, min(STATIONS_BELOW * 0.95, max(wide, high))))

    # --- drawing ------------------------------------------------------------------------

    def resizeEvent(self, _event) -> None:
        self._moved()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), SEA)
        origin = self._pixel(0, 0)
        turn = QTransform(self.size_, 0, 0, self.size_, origin.x(), origin.y())
        shown = turn.inverted()[0].mapRect(QRectF(self.rect()))
        pen = QPen(EDGE, 1)
        pen.setCosmetic(True)
        p.save()
        p.setTransform(turn, True)
        p.setPen(pen)
        p.setBrush(LAND)
        for path in self._land[self.degrees > 120]:
            if path.boundingRect().intersects(shown):
                p.drawPath(path)
        if self.shows_stations:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(LAKE)
            p.drawPath(self._lakes)
            pen.setColor(QColor("#38465A"))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(self._states)
        p.restore()
        self._spots = []
        self._draw_stations(p) if self.shows_stations else self._draw_countries(p)
        p.setPen(MUTED)
        p.setFont(self._font(11))
        credit = (
            "Stations: Radio Browser · Map: Natural Earth · Time zones © OpenStreetMap contributors"
        )
        p.drawText(
            self.rect().adjusted(0, 0, -8, -6),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
            credit,
        )

    def _font(self, pixels: int, bold: bool = False) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(pixels)
        font.setBold(bold)
        return font

    def _bubble(
        self, p: QPainter, at: QPointF, r: float, text: str, what, marked: bool = False
    ) -> None:
        p.setPen(QPen(TEXT, 3) if marked else QPen(SEA, 1.5))
        p.setBrush(ACCENT)
        p.drawEllipse(at, r, r)
        if text:
            p.setPen(ON_ACCENT)
            p.drawText(
                QRectF(at.x() - r, at.y() - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter, text
            )
        reach = max(r, 12)
        self._spots.append((QRectF(at.x() - reach, at.y() - reach, 2 * reach, 2 * reach), what))

    def _draw_countries(self, p: QPainter) -> None:
        """The bigger ones first. One that would cover another shows once the map is nearer."""
        p.setFont(self._font(12, bold=True))
        taken: list[tuple[QPointF, float]] = []
        for code, n in sorted(self.counts.items(), key=lambda c: -c[1]):
            if not (c := self.atlas.by_code.get(code)):
                continue
            at = self._pixel(*to_map(c.x, c.y))
            r = 11 + 2.2 * math.log2(1 + n / 40)
            if any(math.dist((at.x(), at.y()), (q.x(), q.y())) < r + s - 4 for q, s in taken):
                continue
            taken.append((at, r))
            if self.rect().adjusted(-40, -40, 40, 40).contains(at.toPoint()):
                self._bubble(
                    p,
                    at,
                    r,
                    f"{n / 1000:.0f}k"
                    if n >= 9950
                    else f"{n / 1000:.1f}k"
                    if n >= 1000
                    else str(n),
                    code,
                )

    def _groups(self) -> list[tuple[float, float, list[Station]]]:
        """The stations, with those together that would touch. Kept until the map zooms."""
        state = self.size_, len(self.stations)
        if state == self._grouped_for:
            return self._grouped
        squares: dict[tuple[int, int], list[tuple[float, float, Station]]] = {}
        for s in self.stations.values():
            u, v = to_map(s.x, s.y)
            # The squares belong to the map, not to the window, or dots would jump while it moves.
            square = int(u * self.size_ // DOT), int(v * self.size_ // DOT)
            squares.setdefault(square, []).append((u, v, s))
        made: dict[tuple[int, int], tuple[float, float, list[Station]]] = {}
        for (a, b), g in sorted(squares.items(), key=lambda q: -len(q[1])):
            u, v = sum(p[0] for p in g) / len(g), sum(p[1] for p in g) / len(g)
            around = ((a + i, b + j) for i in (-1, 0, 1) for j in (-1, 0, 1))
            for near in around:  # a town can lie where squares meet
                if (n := made.get(near)) and math.dist((u, v), n[:2]) * self.size_ < DOT * 0.8:
                    n[2].extend(p[2] for p in g)
                    break
            else:
                made[a, b] = u, v, [p[2] for p in g]
        self._grouped, self._grouped_for = list(made.values()), state
        return self._grouped

    def _draw_stations(self, p: QPainter) -> None:
        area = QRectF(self.rect()).adjusted(-DOT, -DOT, DOT, DOT)
        spots = [(self._pixel(u, v), g) for u, v, g in self._groups()]
        spots = [(at, g) for at, g in spots if area.contains(at)]
        self._draw_places(p, [at for at, _ in spots])
        p.setFont(self._font(11, bold=True))
        for at, g in sorted(spots, key=lambda s: len(s[1])):
            r = 6 if len(g) == 1 else min(18, 9 + 1.5 * math.log2(len(g)))
            marked = any(s.id == self.playing for s in g)
            self._bubble(p, at, r, str(len(g)) if len(g) > 1 else "", g, marked)

    def _draw_places(self, p: QPainter, dots: list[QPointF]) -> None:
        p.setFont(self._font(12))
        level = math.log2(self.size_ / 256)
        taken = [QRectF(d.x() - 7, d.y() - 7, 14, 14) for d in dots]
        most = len(taken) + 60
        for zoom, name, u, v in self.atlas.places:
            if zoom > level + 1 or len(taken) > most:
                break  # they are in order, the big ones first
            at = self._pixel(u, v)
            if not self.rect().contains(at.toPoint()):
                continue
            size = QRectF(p.fontMetrics().boundingRect(name))
            # Beside its spot, or below or above it if stations are in the way.
            ways = [
                QPointF(14, 5),
                QPointF(-size.width() / 2, 40),
                QPointF(-size.width() / 2, 24),
                QPointF(-size.width() / 2, -16),
            ]
            free = (w for w in ways if not self._meets(size.translated(at + w), taken))
            if (way := next(free, None)) is None:
                continue
            taken.append(size.translated(at + way))
            p.setPen(QPen(QColor(14, 23, 34, 200), 3))
            outline = QPainterPath()
            outline.addText(at + way, p.font(), name)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(outline)
            p.fillPath(outline, MUTED)

    @staticmethod
    def _meets(box: QRectF, taken: list[QRectF]) -> bool:
        wide = box.adjusted(-6, -4, 6, 4)
        return any(wide.intersects(t) for t in taken)

    # --- the mouse and the keys ---------------------------------------------------------

    def _spot(self, p: QPointF):
        return next((what for box, what in reversed(self._spots) if box.contains(p)), None)

    def wheelEvent(self, event) -> None:
        self.zoom(2 ** (event.angleDelta().y() / 240), event.position())

    def mousePressEvent(self, event) -> None:
        if event.button() is Qt.MouseButton.LeftButton:
            self._pressed, self._dragged = event.position(), False

    def mouseMoveEvent(self, event) -> None:
        if self._pressed is None:
            what = self._spot(event.position())
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if what else Qt.CursorShape.OpenHandCursor
            )
            name = (
                self.atlas.by_code[what].name
                if isinstance(what, str)
                else what[0].name
                if what
                else ""
            )
            if what and not isinstance(what, str) and len(what) > 1:
                name = f"{len(what)} stations"
            self.setToolTip(name.replace("&", "&amp;").replace("<", "&lt;"))
            return
        by = event.position() - self._pressed
        if self._dragged or by.manhattanLength() > 5:
            self._dragged = True
            self._pressed = event.position()
            self.middle[0] -= by.x() / self.size_
            self.middle[1] -= by.y() / self.size_
            self._moved()

    def mouseReleaseEvent(self, event) -> None:
        pressed, self._pressed = self._pressed, None
        if pressed is None or self._dragged:
            return
        what = self._spot(event.position())
        if isinstance(what, str):
            self.picked_country.emit(what)
        elif what:
            spread = max(abs(s.x - what[0].x) + abs(s.y - what[0].y) for s in what)
            together = spread < 0.02 or self.degrees <= CLOSEST * 1.1
            self.picked.emit(what, together)

    def mouseDoubleClickEvent(self, event) -> None:
        if not self._spot(event.position()):
            self.zoom(2, event.position())

    def keyPressEvent(self, event) -> None:
        step, key = 80 / self.size_, event.key()
        ways = {
            Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
            Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step),
        }  # fmt: skip
        if key in ways:
            self.middle = [a + b for a, b in zip(self.middle, ways[key], strict=True)]
            self._moved()
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom(1.5)
        elif key == Qt.Key.Key_Minus:
            self.zoom(1 / 1.5)
        else:
            super().keyPressEvent(event)


def area_of(ring: list[tuple[float, float]]) -> float:
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1], strict=True))


class Tuner(QObject):
    """Plays one station."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.station: Station | None = None
        self.state = ""  # "", "waiting", "playing" or "failed"
        self._out = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._out)
        self._player.errorOccurred.connect(lambda *_: self._fail())
        self._player.mediaStatusChanged.connect(self._status)
        self._player.positionChanged.connect(self._sounds)
        self._late = QTimer(self, singleShot=True, interval=WAIT_MS)
        self._late.timeout.connect(self._fail)

    def set_volume(self, value: int) -> None:
        self._out.setVolume((value / 100) ** 2)

    def play(self, s: Station) -> None:
        self.stop()
        self.station, self.state = s, "waiting"
        self._player.setSource(QUrl(s.url))
        self._player.play()
        self._late.start()
        self.changed.emit()

    def stop(self) -> None:
        self.state = ""
        self._late.stop()
        self._player.stop()
        self._player.setSource(QUrl())
        self.changed.emit()

    def _sounds(self, ms: int) -> None:
        if self.state == "waiting" and ms > 0:
            self._late.stop()
            self.state = "playing"
            self.changed.emit()

    def _status(self, status: QMediaPlayer.MediaStatus) -> None:
        # Live radio has no end, so an end means that the station let go.
        if status in (QMediaPlayer.MediaStatus.EndOfMedia, QMediaPlayer.MediaStatus.InvalidMedia):
            self._fail()

    def _fail(self) -> None:
        if self.state in ("waiting", "playing"):
            self._late.stop()
            self.state = "failed"
            self._player.stop()
            self.changed.emit()


def label(name: str = "", wraps: bool = True) -> QLabel:
    made = QLabel()
    made.setTextFormat(Qt.TextFormat.PlainText)  # stations' names are written by strangers
    made.setWordWrap(wraps)
    made.setObjectName(name)
    return made


class Window(QWidget):
    def __init__(self, radio: Radio):
        super().__init__()
        self.radio = radio
        self.setObjectName("window")
        self.setWindowTitle("World radio")
        self.setStyleSheet(STYLE)
        self.map = Map(radio.atlas)
        self.search = QLineEdit(
            placeholderText="Search stations by name", clearButtonEnabled=True, maxLength=80
        )
        self.title, self.note = label("title"), label("muted")
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.name, self.what, self.clock, self.where = (
            label("name", False),
            label("muted", False),
            label("clock", False),
            label("muted", False),
        )
        self.play = QPushButton("Play")
        self.ask, self.found = QPushButton(ASK), label("muted")
        self.ask.setToolTip("Names the song on air and saves it to your library")
        self.volume = QSlider(Qt.Orientation.Horizontal, minimum=0, maximum=100)
        self.volume.setFixedWidth(120)
        self.volume.setAccessibleName("Radio volume")

        nearer, farther, world = QPushButton("+"), QPushButton("−"), QPushButton("Whole world")
        nearer.setAccessibleName("Zoom in")
        farther.setAccessibleName("Zoom out")
        nearer.clicked.connect(lambda: self.map.zoom(2))
        farther.clicked.connect(lambda: self.map.zoom(0.5))
        world.clicked.connect(lambda: self.map.go(10, 25, 360))
        over = QHBoxLayout(self.map)
        over.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        for b in (nearer, farther, world):
            over.addWidget(b)

        side = QVBoxLayout()
        side.setContentsMargins(14, 14, 14, 6)
        for part in (self.search, self.title, self.note, self.list):
            side.addWidget(part)
        side_box = QWidget()
        side_box.setLayout(side)
        side_box.setFixedWidth(330)
        top = QHBoxLayout()
        top.setSpacing(0)
        top.addWidget(self.map, 1)
        top.addWidget(side_box)

        names, times = QVBoxLayout(), QVBoxLayout()
        names.addWidget(self.name)
        names.addWidget(self.what)
        times.addWidget(self.clock)
        times.addWidget(self.where)
        bar = QHBoxLayout()
        bar.setContentsMargins(16, 10, 16, 12)
        bar.setSpacing(20)
        bar.addWidget(self.play)
        bar.addLayout(names, 1)
        bar.addWidget(self.found, 1)
        bar.addWidget(self.ask)
        bar.addLayout(times)
        bar.addWidget(self.volume)
        whole = QVBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addLayout(top, 1)
        whole.addLayout(bar)
        self.resize(1180, 740)

        self.list.itemClicked.connect(lambda i: radio.play(i.data(Qt.ItemDataRole.UserRole)))
        self.list.itemActivated.connect(lambda i: radio.play(i.data(Qt.ItemDataRole.UserRole)))
        self.search.returnPressed.connect(lambda: radio.search(self.search.text()))
        self.play.clicked.connect(radio.toggle)
        self.ask.clicked.connect(radio.name_song)
        self.map.rested.connect(radio.look)
        self.map.picked_country.connect(radio.open_country)
        self.map.picked.connect(radio.open_spot)

    def show_list(self, title: str, note: str, stations: list[Station]) -> None:
        self.title.setText(title)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.list.clear()
        for s in stations:
            place = ", ".join(p for p in (s.state, self.radio.country(s.code)) if p)
            item = QListWidgetItem(s.name + "\n" + " · ".join(p for p in (place, s.about) if p))
            item.setData(Qt.ItemDataRole.UserRole, s)
            self.list.addItem(item)
        self.list.scrollToTop()

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        self.radio.window_closed()


class Radio(QObject):
    heard = Signal(object)

    def __init__(self, directory: Directory | None = None, finder: Path | None = None) -> None:
        super().__init__()
        self.atlas, self.zones = Atlas(), Zones()
        self.directory = directory or Directory(self)
        self.settings: dict = {}
        self.window: Window | None = None
        self.tuner = Tuner()
        self.tuner.changed.connect(self.show_state)
        self.speaks = 1  # TuneLink's version of the messages
        self.trouble = ""
        self._music = -math.inf  # when TuneLink's music was last heard
        self._began = 0.0
        self._hears = False
        self._quiet = False  # whether that music has been silent since the station began
        self.heard.connect(self.take, Qt.ConnectionType.QueuedConnection)
        # TuneLink keeps all installed plugins side by side.
        self._finder = finder or Path(__file__).resolve().parent.parent / FINDER / "plugin.json"
        self.can_name = False
        self.asking = False  # the song finder or TuneLink hasn't answered yet
        self.note = ""  # what came of it
        self.unsaved: dict | None = None  # a named song that wasn't saved, to search for
        self._given_up = QTimer(self, singleShot=True, interval=FINDER_WAIT_MS)
        self._given_up.timeout.connect(lambda: self.report("No answer. Please try again."))
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.tick)
        self.clock.start()

    # --- what TuneLink says -------------------------------------------------------------

    def give(self, kind: bytes, raw: bytes) -> None:
        """On the reading thread."""
        if kind == b"J":
            self.heard.emit(json.loads(raw))
        elif kind == b"S":
            sound = array.array("h", raw[: len(raw) // 2 * 2])
            if sound and max(max(sound), -min(sound)) > 30:
                self._music = time.monotonic()

    def take(self, m: dict) -> None:
        if m["t"] == "hello":
            kept = m["settings"]
            lately = [s for s in map(saved, kept.get("lately", [])) if s]
            volume = kept.get("volume")
            self.settings = {
                "lately": lately[:LATELY],
                "volume": volume if type(volume) is int else 70,
            }
            self.speaks = m.get("v", 1)
            self.tuner.set_volume(self.settings["volume"])
            self.can_name = self._finder.is_file()
            self.show_state()
        elif m["t"] == "press" and m["id"] == "name":
            self.name_song()
        elif m["t"] == "press" and m["id"] == "find" and self.unsaved:
            tell("search", text=f"{self.unsaved['artist']} {self.unsaved['title']}")
        elif m["t"] == "answer" and m.get("by") == FINDER and self.asking:
            self.named(m)
        elif m["t"] == "kept":
            self.kept(m)
        elif m["t"] == "press" and m["id"] == "open":
            self.open()
        elif m["t"] == "press" and m["id"] == "toggle":
            self.toggle()
        elif m["t"] == "set" and m["id"] == "volume":
            self.set_volume(m["value"])

    # --- the song on air ----------------------------------------------------------------

    def name_song(self) -> None:
        """Only ever after a press: Shazam refuses whoever asks it all the time."""
        if not self.can_name or self.asking or self.tuner.state != "playing":
            return
        self.asking, self.note, self.unsaved = True, "Listening…", None
        self._given_up.start()
        tell("ask", plugin=FINDER, data={"from": "pc"})
        self.show_state()

    def named(self, m: dict) -> None:
        """What the song finder says."""
        if refused := m.get("refused"):
            self.report(
                {
                    "not allowed": "Allow World radio on the page of “What song is this?”, then "
                    "press again.",
                    "off": "Switch on “What song is this?” first.",
                }.get(refused, "“What song is this?” can't be asked. Is it up to date?")
            )
            return
        data = m.get("data") or {}
        song, why = data.get("song"), str(data.get("why", ""))
        if isinstance(song, dict) and song.get("title") and song.get("artist"):
            self.unsaved = {"title": str(song["title"]), "artist": str(song["artist"])}
            self.note = f"It is {self.words()}. Saving it…"
            self._given_up.start()
            tell("keep", **self.unsaved)
            self.show_state()
        else:
            self.report(
                {
                    "not agreed": "Open “What song is this?” and press “I understand” first.",
                    "busy": "“What song is this?” is already listening.",
                    "too soon": "Wait half a minute, then press again.",
                }.get(why, why or "The song wasn't recognised.")
            )

    def words(self) -> str:
        return f"“{self.unsaved['title']}” by {self.unsaved['artist']}" if self.unsaved else ""

    def kept(self, m: dict) -> None:
        """What TuneLink did with it."""
        if not self.unsaved or (m.get("title"), m.get("artist")) != (
            self.unsaved["title"][:150],
            self.unsaved["artist"][:150],
        ):
            return
        song, why = self.words(), m.get("why")
        if m.get("ok"):
            self.unsaved = None
            self.report(
                f"{song} " + ("is in your library already." if why == "had" else "was saved.")
            )
        else:
            self.report(f"It is {song}, but it couldn't be saved. Search for it from World radio's "
                      "page in TuneLink.")  # fmt: skip

    def report(self, note: str) -> None:
        self.asking, self.note = False, note
        self._given_up.stop()
        self.show_state()

    def save(self) -> None:
        tell(
            "save",
            settings={**self.settings, "lately": [asdict(s) for s in self.settings["lately"]]},
        )

    # --- the window ---------------------------------------------------------------------

    def open(self) -> None:
        if self.window is None:
            self.window = Window(self)
            self.window.volume.setValue(self.settings["volume"])
            self.window.volume.valueChanged.connect(self.set_volume)
            self.show_lately()
            self.show_state()
        w = self.window
        w.setWindowState(w.windowState() & ~Qt.WindowState.WindowMinimized)
        w.show()
        w.raise_()
        w.activateWindow()
        w.map.setFocus()
        if not w.map.counts:
            self.directory.countries(self._counted, self._failed)

    def window_closed(self) -> None:
        self.save()

    def _counted(self, counts: dict[str, int]) -> None:
        self._worked()
        self.window.map.counts = counts
        self.window.map.update()

    def _failed(self, why: str) -> None:
        self.trouble = why
        self.show_state()
        if not self.window.list.count():
            self.window.note.setText(why)
            self.window.note.show()

    def _worked(self) -> None:
        self.trouble = ""
        self.show_state()

    def country(self, code: str) -> str:
        c = self.atlas.by_code.get(code)
        return c.name if c else ""

    # --- finding stations ---------------------------------------------------------------

    def look(self) -> None:
        """The map stands still."""
        m = self.window.map
        if not m.shows_stations:
            self.directory.stop("around")
            if not m.counts:
                self.directory.countries(self._counted, self._failed)
            return

        def found(stations: list[Station]) -> None:
            self._worked()
            m.stations.update({s.id: s for s in stations if s.x is not None})
            m.update()

        self.directory.around(*m.view(), found, self._failed)

    def _show_found(self, title: str, note: str, none: str) -> Callable[[list[Station]], None]:
        def found(stations: list[Station]) -> None:
            self._worked()
            self.window.show_list(title, note if stations else none, stations)

        return found

    def open_country(self, code: str) -> None:
        name = self.country(code)
        self.window.map.go_to_country(code)
        self.window.show_list(name, "Loading…", [])
        note = "The most popular ones. Not all of them have a place on the map."
        self.directory.of_country(
            code, self._show_found(name, note, "No stations found."), self._failed
        )

    def open_spot(self, stations: list[Station], together: bool) -> None:
        self.directory.stop("list")
        if len(stations) == 1:
            self.play(stations[0])
        elif not together:
            m = self.window.map
            wide = max(s.x for s in stations) - min(s.x for s in stations)
            high = max(s.y for s in stations) - min(s.y for s in stations)
            x = sum(s.x for s in stations) / len(stations)
            y = sum(s.y for s in stations) / len(stations)
            m.go(x, y, max(CLOSEST, min(m.degrees / 2, 2 * max(wide, 2 * high))))
        self.window.show_list("Stations here", "", stations)

    def search(self, words: str) -> None:
        words = " ".join(words.split())
        if len(words) < 2:
            self.directory.stop("list")
            self.show_lately()
            return
        title = f"“{words}”"
        self.window.show_list(title, "Searching…", [])
        self.directory.named(words, self._show_found(title, "", "No stations found."), self._failed)

    def show_lately(self) -> None:
        lately = self.settings["lately"]
        note = "" if lately else "Press a country, or zoom in, to find stations."
        self.window.show_list("Played lately" if lately else "Welcome", note, lately)

    # --- playing ------------------------------------------------------------------------

    def play(self, s: Station) -> None:
        self._began, self._quiet = time.monotonic(), False
        if not self.asking:
            self.note, self.unsaved = "", None  # it was about the last one
        tell("pause")
        self.tuner.play(s)
        self.directory.count_click(s)
        others = [o for o in self.settings["lately"] if o.id != s.id]
        self.settings["lately"] = [s, *others][:LATELY]
        self.save()

    def toggle(self) -> None:
        if self.tuner.state in ("waiting", "playing"):
            self.stop()
        elif s := self.tuner.station or next(iter(self.settings["lately"]), None):
            self.play(s)

    def stop(self) -> None:
        self.tuner.stop()

    def set_volume(self, value: int) -> None:
        if value == self.settings["volume"]:
            return
        self.settings["volume"] = value
        self.tuner.set_volume(value)
        if self.window:
            self.window.volume.setValue(value)
        tell("update", id="volume", value=value)
        self._unsaved = True

    _unsaved = False

    def tick(self) -> None:
        if self._unsaved:
            self._unsaved = False
            self.save()
        if self.settings and self._finder.is_file() is not self.can_name:
            self.can_name = not self.can_name  # installed or removed just now
            self.show_state()
        if self.tuner.state in ("waiting", "playing"):
            now = time.monotonic()
            music = now - self._music < 0.7
            if not music and now - self._began > 1.5:
                self._quiet = True
            elif music and self._quiet:
                self.stop()  # the person started a song
        self.show_clock()

    # --- what is shown ------------------------------------------------------------------

    def time_there(self) -> tuple[str, str]:
        s = self.tuner.station
        if s is None:
            return "", ""
        if s.x is not None:
            there, where = self.zones.now(s.x, s.y), "there now"
        elif town := self.atlas.town(s.code, s.state):
            there, where = self.zones.now(*town[1:]), f"in {town[0]}"
        else:
            return "", ""
        return there.strftime("%H:%M"), f"{there.strftime('%A')} {where}"

    def show_clock(self) -> None:
        if self.window:
            clock, where = self.time_there()
            self.window.clock.setText(clock)
            self.window.where.setText(where)

    def status(self) -> str:
        s, state = self.tuner.station, self.tuner.state
        if state == "waiting":
            return "Connecting…"
        if state == "failed":
            return "This station doesn't answer. Try another one."
        if state == "playing":
            place = ", ".join(p for p in (s.state, self.country(s.code)) if p)
            return " · ".join(p for p in ("Live", place) if p)
        return "Stopped" if s else ""

    def show_state(self) -> None:
        s, active = self.tuner.station, self.tuner.state in ("waiting", "playing")
        if not self.settings:
            return
        if active != self._hears:  # only to notice when TuneLink's own music plays
            self._hears = active
            tell("sound", on=active)
        if w := self.window:
            w.name.setText(s.name if s else "Pick a station")
            w.what.setText(self.trouble or self.status())
            w.what.setVisible(bool(w.what.text()))
            w.play.setText("Stop" if active else "Play")
            w.play.setEnabled(bool(s or self.settings["lately"]))
            w.map.playing = s.id if s and active else ""
            w.ask.setVisible(self.can_name)
            w.ask.setEnabled(not self.asking and self.tuner.state == "playing")
            w.found.setText(self.note)
            w.found.setVisible(bool(self.note))
            w.map.update()
            self.show_clock()
        items = [{"kind": "button", "id": "open", "text": "Open the map"}]
        if s:
            lines = f"{s.name}\n{self.status()}"
            items.append({"kind": "text", "id": "now", "text": lines})
        if self.can_name and self.tuner.state == "playing":
            items.append({"kind": "button", "id": "name", "text": ASK,
                          "enabled": not self.asking})  # fmt: skip
        if self.note:
            items.append({"kind": "text", "id": "song", "text": self.note})
        if self.unsaved and not self.asking:
            items.append({"kind": "button", "id": "find", "text": "Find it in TuneLink"})
        last = s or next(iter(self.settings["lately"]), None)
        if last:
            text = "Stop" if active else f"Play {last.name}"
            items.append({"kind": "button", "id": "toggle", "text": text})
        items.append(
            {
                "kind": "slider",
                "id": "volume",
                "text": "Radio volume",
                "value": self.settings["volume"],
            }
        )
        if self.speaks < PAUSES:
            items.append({"kind": "text", "id": "pause", "text": "Pause your music yourself before you start a station. "
                "A newer TuneLink will do that for you. The radio stops when you play a song."})  # fmt: skip
        tell("panel", items=items)
        tell("badge", text=f"Radio: {s.name}"[:60] if active else "")


def icon() -> QIcon:
    picture = QPixmap(64, 64)
    picture.fill(Qt.GlobalColor.transparent)
    p = QPainter(picture)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(ACCENT, 5))
    for box in ((5, 5, 54, 54), (20, 5, 24, 54)):
        p.drawEllipse(*box)
    p.drawLine(5, 32, 59, 32)
    p.end()
    return QIcon(picture)


if __name__ == "__main__":
    if sys.platform == "win32":  # else the taskbar shows it as Python
        import ctypes

        with contextlib.suppress(OSError, AttributeError):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TuneLink.WorldRadio")
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    QGuiApplication.setWindowIcon(icon())
    radio = Radio()
    threading.Thread(target=listen, args=(radio.give,), daemon=True).start()
    sys.exit(app.exec())
