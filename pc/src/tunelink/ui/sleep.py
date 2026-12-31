"""The sleep timer: stops the music or the episode after a while, or at the end of what plays."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from .player import Player

MINUTES = (15, 30, 45, 60, 90)
AT_END = "end"  # of the song or episode that plays


class SleepTimer(QObject):
    """It counts once, and is off again after a restart."""

    changed = Signal()

    def __init__(self, player: Player, say: Callable[[str], None], parent: QObject):
        super().__init__(parent)
        self._player, self._say = player, say
        self.pause_episode: Callable[[], None] = lambda: None  # the window knows how
        self.choice: int | str | None = None  # minutes, AT_END, or None when it's off
        self.until: datetime | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)  # others can be minutes off
        self._timer.timeout.connect(self._stop)
        player.ended.connect(self.ended)

    def set(self, choice: int | str | None) -> None:
        self.choice, self.until = choice, None
        self._timer.stop()
        if isinstance(choice, int):
            self.until = datetime.now() + timedelta(minutes=choice)
            self._timer.start(choice * 60_000)
        self._player.stops_at_end = choice == AT_END
        self.changed.emit()

    def ended(self) -> None:
        """The song or episode that played has ended, and nothing follows it."""
        if self.choice == AT_END:
            self._done()

    def _stop(self) -> None:
        self._player.pause()
        self.pause_episode()
        self._done()

    def _done(self) -> None:
        self.set(None)
        self._say("The sleep timer stopped what was playing")
