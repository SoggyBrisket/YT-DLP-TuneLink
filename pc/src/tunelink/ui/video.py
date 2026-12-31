"""Where a video is shown, for episodes and in place of the large cover."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt, Signal
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QSizePolicy


def keep_screen_on(on: bool) -> None:
    if sys.platform == "win32":
        import ctypes

        # ES_CONTINUOUS, with ES_SYSTEM_REQUIRED and ES_DISPLAY_REQUIRED
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000003 if on else 0x80000000)


class Video(QVideoWidget):
    pressed = Signal()
    double_pressed = Signal()
    key = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.pressed.emit()

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_pressed.emit()

    def keyPressEvent(self, event) -> None:
        self.key.emit(event)
