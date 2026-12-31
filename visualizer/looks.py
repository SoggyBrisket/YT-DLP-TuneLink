"""Draws the pictures. Each one depends on the bars of that moment and a little on those before."""

from __future__ import annotations

import colorsys
import math
import random
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from sound import SIZE, Ear

WIDTH, HEIGHT = 1280, 720  # what everything is measured in. The picture can be smaller
MIDDLE = QPointF(WIDTH / 2, HEIGHT / 2)
SHAPES = {
    "bars": "Bars",
    "blocks": "Blocks",
    "wave": "Wave",
    "circle": "Circle around the cover",
    "stars": "Flying through stars",
}
COLOURS = {  # hue from 0 to 1, saturation, value
    "red": ("Red", (0.99, 0.82, 1.0)),
    "orange": ("Orange", (0.07, 0.85, 1.0)),
    "yellow": ("Yellow", (0.13, 0.75, 1.0)),
    "green": ("Green", (0.39, 0.75, 0.95)),
    "cyan": ("Cyan", (0.5, 0.75, 1.0)),
    "blue": ("Blue", (0.61, 0.75, 1.0)),
    "purple": ("Purple", (0.74, 0.65, 1.0)),
    "pink": ("Pink", (0.89, 0.65, 1.0)),
    "white": ("White", (0.0, 0.0, 1.0)),
}
GROUNDS = {"black": "Black", "tint": "A dark shade of the colors", "cover": "The cover, blurred"}
STARS = 220
_ROUND = Qt.PenCapStyle.RoundCap
_ADD = QPainter.CompositionMode.CompositionMode_Plus


@dataclass(frozen=True)
class Look:
    shape: str
    first: str  # colours: of the low notes, and of the high ones
    second: str
    ground: str = "tint"
    count: int = 48
    strength: float = 0.5
    calm: float = 0.5
    mirror: bool = False
    glow: bool = True


READY = {
    "bars": ("Bars", Look("bars", "purple", "cyan", count=48)),
    "blocks": ("Blocks", Look("blocks", "green", "red", "black", count=28, calm=0.35)),
    "wave": ("Wave", Look("wave", "pink", "blue", count=24, calm=0.7)),
    "circle": ("Circle", Look("circle", "orange", "pink", "cover", count=60, mirror=True)),
    "stars": ("Stars", Look("stars", "cyan", "purple", "black", count=24, strength=0.6)),
}


def colour(name: str) -> QColor:
    return QColor.fromHsvF(*COLOURS[name][1])


def between(a: QColor, b: QColor, t: float) -> QColor:
    """Around the circle of hues the short way, so that it doesn't get grey in the middle."""
    (h1, s1, v1), (h2, s2, v2) = (colorsys.rgb_to_hsv(*c.getRgbF()[:3]) for c in (a, b))
    h1, h2 = (h1 if s1 else h2), (h2 if s2 else h1)
    way = (h2 - h1 + 0.5) % 1 - 0.5
    return QColor.fromHsvF((h1 + way * t) % 1, s1 + (s2 - s1) * t, v1 + (v2 - v1) * t)


def colours_of(cover: QImage) -> tuple[QColor, QColor] | None:
    """The two strongest colours of a picture, bright enough to be seen. None if it has none."""
    small = cover.scaled(24, 24, mode=Qt.TransformationMode.SmoothTransformation)
    weights = [[0.0, 0.0, 0.0] for _ in range(12)]
    for y in range(small.height()):
        for x in range(small.width()):
            h, s, v = colorsys.rgb_to_hsv(*small.pixelColor(x, y).getRgbF()[:3])
            w = weights[int(h * 12) % 12]
            w[0] += s * s * v
            w[1] += s * s * v * h
            w[2] += s * s * v * s
    best = max(range(12), key=lambda i: weights[i][0])
    if weights[best][0] < 2:
        return None
    others = [i for i in range(12) if 2 <= (i - best) % 12 <= 10]
    second = max(others, key=lambda i: weights[i][0])
    if weights[second][0] < weights[best][0] * 0.08:
        second = None

    def bright(i: int, turn: float = 0.0) -> QColor:
        total, hue, saturation = weights[i]
        return QColor.fromHsvF((hue / total + turn) % 1, min(0.85, saturation / total + 0.2), 1.0)

    return bright(best), bright(best, 0.1) if second is None else bright(second)


class Painter:
    """One song's pictures."""

    def __init__(self, cover: QImage | None, size: tuple[int, int], fps: int) -> None:
        self._cover, self._size, self._fps = cover, size, fps
        self._own = colours_of(cover) if cover else None
        self._look: Look | None = None
        self._sky: list[list[float]] = []
        self._random = random.Random(1)
        self._turn = self._drift = 0.0
        self._caps: list[float] = []

    def draw(self, look: Look, ear: Ear, frame: int) -> QImage:
        if look != self._look:
            self._prepare(look)
        count = look.count
        bars = ear.hear(frame, count, look.strength, look.calm)
        if look.mirror and look.shape != "circle":  # low notes in the middle
            bars = [*bars[::-2], *bars[count % 2 :: 2]]
        front = QImage(*self._size, QImage.Format.Format_ARGB32_Premultiplied)
        front.fill(0)
        p = self._painter(front)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        getattr(self, f"_{look.shape}")(p, bars, ear)
        p.end()
        out = self._ground.copy()
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        wide, high = self._size
        if look.glow:
            p.setCompositionMode(_ADD)
            smooth = Qt.TransformationMode.SmoothTransformation
            ratio = Qt.AspectRatioMode.IgnoreAspectRatio
            soft = front.scaled(160, 90).scaled(40, 23, ratio, smooth)
            soft = soft.scaled(160, 90, ratio, smooth)
            p.setOpacity(0.35 + 0.45 * min(1.0, ear.bass))
            p.drawImage(QRectF(0, 0, wide, high), soft)
            p.setOpacity(1)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.drawImage(0, 0, front)
        if self._disc:  # it doesn't glow, so it isn't in front
            p.scale(wide / WIDTH, high / HEIGHT)
            r = self._radius(ear)
            p.drawImage(QRectF(MIDDLE.x() - r, MIDDLE.y() - r, 2 * r, 2 * r), self._disc)
        p.end()
        return out

    def _painter(self, on: QImage) -> QPainter:
        p = QPainter(on)
        p.scale(on.width() / WIDTH, on.height() / HEIGHT)
        return p

    def _prepare(self, look: Look) -> None:
        self._look = look
        own = self._own or (colour("purple"), colour("cyan"))
        one = own[0] if look.first == "cover" else colour(look.first)
        two = own[1] if look.second == "cover" else colour(look.second)
        self._colours = [between(one, two, n / 63) for n in range(64)]
        self._caps = []
        across = QLinearGradient(0, 0, WIDTH, 0)
        for n in range(0, 64, 9):
            across.setColorAt(n / 63, self._colours[n])
        self._across = across
        ground = QImage(*self._size, QImage.Format.Format_RGB32)
        ground.fill(QColor(8, 8, 12))
        p = self._painter(ground)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if look.ground == "cover" and self._cover:
            side = self._cover.width() * HEIGHT / WIDTH
            part = self._cover.copy(
                0, round((self._cover.height() - side) / 2), self._cover.width(), round(side)
            )
            smooth, ratio = (
                Qt.TransformationMode.SmoothTransformation,
                Qt.AspectRatioMode.IgnoreAspectRatio,
            )
            tiny = (
                part.scaled(6, 4, ratio, smooth)
                .scaled(48, 27, ratio, smooth)
                .scaled(320, 180, ratio, smooth)
            )
            p.drawImage(QRectF(0, 0, WIDTH, HEIGHT), tiny)
            p.fillRect(0, 0, WIDTH, HEIGHT, QColor(6, 6, 10, 165))
        elif look.ground != "black":
            fill = QLinearGradient(0, 0, WIDTH, HEIGHT)
            fill.setColorAt(0, one.darker(700))
            fill.setColorAt(1, two.darker(900))
            p.fillRect(0, 0, WIDTH, HEIGHT, fill)
        p.end()
        self._ground = ground
        self._disc = self._make_disc(one, two) if look.shape == "circle" else None

    def _colour(self, t: float, alpha: float = 1.0) -> QColor:
        c = QColor(self._colours[round(max(0.0, min(1.0, t)) * 63)])
        c.setAlphaF(alpha)
        return c

    # --- the shapes ---------------------------------------------------------------------

    def _bars(self, p: QPainter, bars: list[float], ear: Ear) -> None:
        step = WIDTH * 0.9 / len(bars)
        wide, floor, most = step * 0.66, HEIGHT * 0.72, HEIGHT * 0.6
        for n, v in enumerate(bars):
            x, h = WIDTH * 0.05 + n * step + (step - wide) / 2, max(wide * 0.5, v * most)
            t = n / max(1, len(bars) - 1)
            r = min(wide / 2, 8)
            p.setBrush(self._colour(t))
            p.drawRoundedRect(QRectF(x, floor - h, wide, h), r, r)
            p.setBrush(self._colour(t, 0.18))  # as if it stood on glass
            p.drawRoundedRect(QRectF(x, floor + 8, wide, h * 0.35), r, r)

    def _blocks(self, p: QPainter, bars: list[float], ear: Ear) -> None:
        rows, step = 18, WIDTH * 0.92 / len(bars)
        high, wide = HEIGHT * 0.84 / rows, step * 0.8
        if len(self._caps) != len(bars):
            self._caps = [0.0] * len(bars)
        self._caps = [max(v, c - 0.35 / self._fps) for v, c in zip(bars, self._caps, strict=True)]
        for n, v in enumerate(bars):
            x, lit, cap = WIDTH * 0.04 + n * step, round(v * rows), round(self._caps[n] * rows)
            for row in range(rows):
                on = row < lit or (row == cap - 1)
                p.setBrush(self._colour(row / (rows - 1), 1.0 if on else 0.09))
                p.drawRect(QRectF(x, HEIGHT * 0.92 - (row + 1) * high, wide, high * 0.72))

    def _wave(self, p: QPainter, bars: list[float], ear: Ear) -> None:
        self._drift += (0.4 + ear.bass) / self._fps
        points = 48
        for layer in range(5):
            line = QPainterPath()
            part = bars[layer * len(bars) // 5 : (layer + 1) * len(bars) // 5] or [0.0]
            loud = sum(part) / len(part)
            high = HEIGHT * (0.03 + 0.4 * loud)
            for n in range(points + 1):
                t = n / points
                ends = math.sin(math.pi * t) ** 1.5
                y = math.sin(t * (5 + 2.3 * layer) + self._drift * (2.2 + layer * 0.7) + layer)
                y += 0.35 * math.sin(t * (13 + 3 * layer) - self._drift * 3.1)
                at = QPointF(t * WIDTH, HEIGHT / 2 + y * high * ends)
                line.lineTo(at) if n else line.moveTo(at)
            p.strokePath(line, QPen(self._across, 5 - 0.6 * layer))
        # And the sound itself, as an oscilloscope shows it.
        line, wave = QPainterPath(), ear.wave
        loudest = max(4000, max(wave), -min(wave))
        for n in range(0, SIZE, 8):
            t = n / (SIZE - 8)
            y = wave[n] / loudest * math.sin(math.pi * t) * HEIGHT * 0.16
            at = QPointF(t * WIDTH, HEIGHT / 2 + y)
            line.lineTo(at) if n else line.moveTo(at)
        p.strokePath(line, QPen(QColor(255, 255, 255, 170), 2))

    def _make_disc(self, one: QColor, two: QColor) -> QImage:
        side = 400
        disc = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
        disc.fill(0)
        p = QPainter(disc)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        round_ = QPainterPath()
        round_.addEllipse(0, 0, side, side)
        p.setClipPath(round_)
        if self._cover:
            p.drawImage(QRectF(0, 0, side, side), self._cover)
        else:  # a record
            p.fillRect(0, 0, side, side, QColor(18, 18, 24))
            p.setPen(QPen(QColor(255, 255, 255, 22), 1.5))
            for r in range(80, 200, 9):
                p.drawEllipse(QPointF(side / 2, side / 2), r, r)
            fill = QLinearGradient(130, 130, 270, 270)
            fill.setColorAt(0, one)
            fill.setColorAt(1, two)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawEllipse(QPointF(side / 2, side / 2), 66, 66)
            p.setBrush(QColor(18, 18, 24))
            p.drawEllipse(QPointF(side / 2, side / 2), 9, 9)
        p.end()
        return disc

    @staticmethod
    def _radius(ear: Ear) -> float:
        return HEIGHT * (0.225 + 0.03 * ear.bass)

    def _circle(self, p: QPainter, bars: list[float], ear: Ear) -> None:
        inner = self._radius(ear)
        if self._look.mirror:  # both halves alike, with the low notes at the bottom
            bars = [*bars, *bars[::-1]]
        self._turn += 0.12 / self._fps
        start = math.pi / 2 + (0 if self._look.mirror else self._turn)
        wide = 2 * math.pi * inner / len(bars) * 0.6
        for n, v in enumerate(bars):
            a = start + 2 * math.pi * (n + 0.5) / len(bars)
            t = n / len(bars)
            c, s = math.cos(a), math.sin(a)
            near, far = inner + 10 + wide / 2, inner + 12 + wide / 2 + v * HEIGHT * 0.21
            p.setPen(QPen(self._colour(1 - abs(1 - 2 * t)), wide, c=_ROUND))
            p.drawLine(MIDDLE + QPointF(c, s) * near, MIDDLE + QPointF(c, s) * far)

    def _star(self, depth: float) -> list[float]:
        """Where it is, seen from the middle, how far away, and which note moves it."""
        r = self._random
        angle, off = r.uniform(0, 2 * math.pi), r.uniform(0.06, 1)
        return [math.cos(angle) * off, math.sin(angle) * off, depth, r.random()]

    def _stars(self, p: QPainter, bars: list[float], ear: Ear) -> None:
        if not self._sky:
            self._sky = [self._star(self._random.uniform(0.08, 1)) for _ in range(STARS)]
        speed = (0.08 + 1.1 * ear.bass**2) / self._fps
        for star in self._sky:
            x, y, depth, t = star
            star[2] = depth - speed
            loud = bars[min(len(bars) - 1, int(t * len(bars)))]
            at = MIDDLE + QPointF(x, y) * (HEIGHT * 0.3 / depth)
            far = MIDDLE + QPointF(x, y) * (HEIGHT * 0.3 / (depth + 0.02 + speed * 3))
            near = min(1.0, 1.15 - depth)
            c = between(self._colour(t), QColor("white"), 0.35)
            c.setAlphaF(min(1.0, near * (0.35 + 0.9 * loud)))
            p.setPen(QPen(c, (1.2 + 5 * loud) * near + 0.8, c=_ROUND))
            p.drawLine(far, at)
            if depth - speed < 0.08 or abs(at.x() - MIDDLE.x()) > WIDTH * 0.55:
                star[:] = self._star(1.0)
        r = HEIGHT * (0.03 + 0.09 * ear.bass)
        p.setPen(Qt.PenStyle.NoPen)
        for n in range(4):  # what they come from
            p.setBrush(self._colour(n / 3, 0.22 + 0.2 * n * ear.bass))
            p.drawEllipse(MIDDLE, r * (1.9 - 0.4 * n), r * (1.9 - 0.4 * n))
