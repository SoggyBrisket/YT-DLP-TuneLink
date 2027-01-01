"""Sound through the output that is chosen in Windows, also when that changes."""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices


class Output(QAudioOutput):
    """Qt takes the output that is chosen when this is made, and stays with it: a headset that
    connects later would stay silent."""

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._devices = QMediaDevices(self)
        self._devices.audioOutputsChanged.connect(self._follow)  # also for another choice

    def _follow(self) -> None:
        self.setDevice(QMediaDevices.defaultAudioOutput())
