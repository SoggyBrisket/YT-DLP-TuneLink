"""The words of the song that plays. With times, they follow the music."""

from __future__ import annotations

import time
from bisect import bisect_right

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from tunelink.core.lyrics import Lyrics

from .cards import label, role

READING_SECONDS = 5  # after scrolling by hand, before it follows the music again


class _Line(QLabel):
    pressed = Signal(int)

    def __init__(self, words: str, ms: int | None):
        super().__init__(words or "♪")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self._ms = ms
        role(self, "lyric")
        if ms is None:
            self.setText(words)
            self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_now(self, now: bool) -> None:
        role(self, "lyricNow" if now else "lyric")
        self.style().unpolish(self)
        self.style().polish(self)

    def mouseReleaseEvent(self, event) -> None:
        if self._ms is not None:
            self.pressed.emit(self._ms)
        super().mouseReleaseEvent(event)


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
        for signal in (
            self.verticalScrollBar().sliderMoved,
            self.verticalScrollBar().sliderPressed,
        ):
            signal.connect(self._by_hand)

    def show_lyrics(self, song: str, lyrics: Lyrics | None, message: str = "") -> None:
        """message stands there when there are no lyrics."""
        if (song, lyrics, message) == self._shown:
            return
        self._shown = (song, lyrics, message)
        self._lines, self._times, self._now, self._scrolled = [], [], -1, 0.0
        inside = QWidget()
        inside.setObjectName("page")
        layout = QVBoxLayout(inside)
        layout.setContentsMargins(0, 4, 12, 24)
        layout.setSpacing(10 if lyrics and lyrics.timed else 2)
        if lyrics is None:
            layout.addWidget(label(message, "muted", wrap=True))
        else:
            for ms, words in lyrics.lines():
                line = _Line(words, ms)
                line.pressed.connect(self._chosen)
                self._lines.append(line)
                layout.addWidget(line)
            if lyrics.timed:
                self._times = [ms for ms, _ in lyrics.lines()]
            if lyrics.source:
                layout.addSpacing(16)
                layout.addWidget(label(f"Lyrics from {lyrics.source}", "small", wrap=True))
        layout.addStretch(1)
        self.setWidget(inside)

    def follow(self, ms: int) -> None:
        now = bisect_right(self._times, ms) - 1
        if now == self._now or not self._times:
            return
        for n in (self._now, now):
            if n >= 0:
                self._lines[n].set_now(n == now)
        self._now = now
        self._centre()

    def _centre(self) -> None:
        if self._now < 0 or time.monotonic() - self._scrolled < READING_SECONDS:
            return
        line = self._lines[self._now]
        middle = line.y() + line.height() // 2 - self.viewport().height() // 2
        self.verticalScrollBar().setValue(max(0, middle))

    def _chosen(self, ms: int) -> None:
        self._scrolled = 0.0
        self.seek.emit(ms)

    def _by_hand(self, *_) -> None:
        self._scrolled = time.monotonic()

    def wheelEvent(self, event) -> None:
        self._by_hand()
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        self._by_hand()
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._centre()
