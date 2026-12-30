"""The line above the player bar that says which song is on its way, and when it starts."""

from __future__ import annotations

import math

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton

from .controller import Controller
from .playerbar import Elided


class WaitingBar(QFrame):
    def __init__(self, app: Controller):
        super().__init__()
        self.setObjectName("waiting")
        self._app = app
        self.text = Elided(13)
        self.cancel = QPushButton("Cancel")
        self.cancel.setAccessibleName("Don't wait for this song")
        self.cancel.clicked.connect(app.player.stop_waiting)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 6, 16, 6)
        layout.setSpacing(12)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.cancel)
        self._tick = QTimer(self)
        self._tick.setInterval(500)
        self._tick.timeout.connect(self.refresh)
        app.player.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        player = self._app.player
        track = player.awaited
        self.setVisible(track is not None)
        if track is None:
            self._tick.stop()
            return
        self._tick.start()
        left = math.ceil(self._app.held_for(track))
        when = f"in {left} s (YouTube ads)" if left else "as soon as it’s here"
        if player.filling:
            text = f"A saved song plays until “{track.title}” starts, {when}"
        elif player.loading:
            text = f"“{track.title}” starts {when}"
        else:
            text = f"Next: “{track.title}”, {when}. This song plays until then"
        if text != self.text.text():
            self.text.setText(text)
