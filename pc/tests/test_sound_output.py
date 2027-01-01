from PySide6.QtMultimedia import QAudioDevice, QMediaDevices
from test_ui import app  # noqa: F401

from tunelink.ui.sound_output import Output


def test_follows_the_output_chosen_in_windows(app, monkeypatch):  # noqa: F811
    output, headset, taken = Output(app), QAudioDevice(), []
    monkeypatch.setattr(QMediaDevices, "defaultAudioOutput", lambda: headset)
    monkeypatch.setattr(output, "setDevice", taken.append, raising=False)
    output._devices.audioOutputsChanged.emit()
    assert taken == [headset]
