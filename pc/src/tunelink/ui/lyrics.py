"""The words of the song that plays. With times, they follow the music."""

from __future__ import annotations

import time
from bisect import bisect_right

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from tunelink.core.lyrics import Lyrics

from .cards import label, role

READING_SECONDS = 5  # after scrolling by hand, before it follows the music again
GLIDE_MS = 350


class _Line(QLabel):
    pressed = Signal(int)

    def __init__(self, words: str, ms: int | None, under: str = ""):
        super().__init__(words or "♪")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self._ms = ms
        self.under = _Under(under, self) if under else None  # the same in the person's language
        role(self, "lyric")
        if ms is None:
            self.setText(words)
            self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_now(self, now: bool) -> None:
        _restyle(self, "lyricNow" if now else "lyric")
        if self.under:
            _restyle(self.under, "lyricUnderNow" if now else "lyricUnder")

    def mouseReleaseEvent(self, event) -> None:
        if self._ms is not None:
            self.pressed.emit(self._ms)
        super().mouseReleaseEvent(event)


class _Under(QLabel):
    """A press on it counts for its line."""

    def __init__(self, words: str, line: _Line):
        super().__init__(words)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self._line = line
        role(self, "lyricUnder")
        if line._ms is None:
            self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if self._line._ms is not None:
            self._line.pressed.emit(self._line._ms)
        super().mouseReleaseEvent(event)


def _restyle(widget: QWidget, name: str) -> None:
    role(widget, name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class LyricsView(QScrollArea):
    seek = Signal(int)  # the person chose this line's time, in ms

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName("Lyrics")
        self._shown: object = None
        self._lines: list[_Line] = []
        self._times: list[int] = []
        self._now = -1
        self._scrolled = 0.0
        self._glide = QPropertyAnimation(self.verticalScrollBar(), b"value", self)
        self._glide.setDuration(GLIDE_MS)
        self._glide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._catch_up = QTimer(self)
        self._catch_up.setSingleShot(True)
        self._catch_up.timeout.connect(self._centre)
        for signal in (
            self.verticalScrollBar().sliderMoved,
            self.verticalScrollBar().sliderPressed,
        ):
            signal.connect(self._by_hand)

    def show_lyrics(
        self,
        song: str,
        lyrics: Lyrics | None,
        message: str = "",
        translated: list[str] | None = None,
        note: str = "",
    ) -> None:
        """message stands there when there are no lyrics, note above them. translated has a line
        for each of theirs."""
        if (song, lyrics, message, translated, note) == self._shown:
            return
        self._shown = (song, lyrics, message, translated, note)
        self._glide.stop()
        self._catch_up.stop()
        self._lines, self._times, self._now, self._scrolled = [], [], -1, 0.0
        inside = QWidget()
        inside.setObjectName("page")
        layout = QVBoxLayout(inside)
        layout.setContentsMargins(0, 4, 12, 24)
        layout.setSpacing(10 if lyrics and lyrics.timed else 2)
        if lyrics is None:
            layout.addWidget(label(message, "muted", wrap=True))
        else:
            if note:
                layout.addWidget(label(note, "small", wrap=True))
            lines = lyrics.lines()
            for (ms, words), under in zip(lines, translated or [""] * len(lines), strict=True):
                line = _Line(words, ms, under)
                line.pressed.connect(self._chosen)
                self._lines.append(line)
                if line.under:
                    pair = QVBoxLayout()
                    pair.setSpacing(2)
                    pair.addWidget(line)
                    pair.addWidget(line.under)
                    layout.addLayout(pair)
                else:
                    layout.addWidget(line)
            if lyrics.timed:
                self._times = [ms for ms, _ in lyrics.lines()]
            by = [f"Lyrics from {lyrics.source}"] if lyrics.source else []
            by += ["Translated by Google"] if translated else []
            if by:
                layout.addSpacing(16)
                layout.addWidget(label(" · ".join(by), "small", wrap=True))
        layout.addStretch(1)
        self.setWidget(inside)
        self._make_room()

    def follow(self, ms: int) -> None:
        now = bisect_right(self._times, ms) - 1
        if now == self._now or not self._times:
            return
        for n in (self._now, now):
            if n >= 0:
                self._lines[n].set_now(n == now)
        first = self._now < 0
        self._now = now
        self._centre(glide=not first)

    def _make_room(self) -> None:
        """Below the last line, so that it can be in the middle too."""
        if self._times and (inside := self.widget()):
            inside.layout().setContentsMargins(0, 4, 12, max(24, self.viewport().height() // 2))

    def _settle(self) -> None:
        """The line that is sung is larger, so others move. Now, not at the next event."""
        inside, view = self.widget(), self.viewport()
        inside.layout().activate()
        high = inside.layout().heightForWidth(view.width())
        inside.resize(view.width(), max(high, view.height()))
        inside.layout().activate()

    def _centre(self, glide: bool = True) -> None:
        if self._now < 0 or time.monotonic() - self._scrolled < READING_SECONDS:
            return
        self._settle()
        line, bar = self._lines[self._now], self.verticalScrollBar()
        end = (line.under or line).geometry().bottom()
        middle = max(0, (line.y() + end - self.viewport().height()) // 2)
        self._glide.stop()
        if glide and self.isVisible():
            self._glide.setStartValue(bar.value())
            self._glide.setEndValue(middle)
            self._glide.start()
        else:
            bar.setValue(middle)

    def _chosen(self, ms: int) -> None:
        self._scrolled = 0.0
        self.seek.emit(ms)

    def _by_hand(self, *_) -> None:
        self._glide.stop()
        self._scrolled = time.monotonic()
        self._catch_up.start(READING_SECONDS * 1000 + 50)

    def wheelEvent(self, event) -> None:
        self._by_hand()
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        self._by_hand()
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._make_room()
        self._centre(glide=False)
