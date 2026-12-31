"""The keyboard's keys for playing, also while a game or another app is in front.

Windows gives these keys to the app that played last and told it so, through its "system media
transport controls". They also show the song above the volume. No key is taken from other apps.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import Any, Protocol

from PySide6.QtCore import QObject, Signal

log = logging.getLogger(__name__)


class Controls(Protocol):
    def show(self, title: str, artist: str, playing: bool) -> None: ...
    def close(self) -> None: ...


class _WindowsControls:
    def __init__(self, window: int, pressed: Callable[[str], None]):
        """`pressed` is called from a thread of Windows' own."""
        from winrt.windows.media import (
            MediaPlaybackStatus,
            MediaPlaybackType,
            SystemMediaTransportControlsButton,
        )
        from winrt.windows.media.interop import get_for_window

        self._status, self._music = MediaPlaybackStatus, MediaPlaybackType.MUSIC
        button = SystemMediaTransportControlsButton
        acts = {
            button.PLAY: "play", button.PAUSE: "pause", button.STOP: "pause",
            button.NEXT: "next", button.PREVIOUS: "previous",
        }  # fmt: skip

        def on_press(_, about) -> None:
            if act := acts.get(about.button):
                pressed(act)

        self._controls = c = get_for_window(window)
        c.is_enabled = True
        c.is_play_enabled = c.is_pause_enabled = c.is_stop_enabled = True
        c.is_next_enabled = c.is_previous_enabled = True
        self._token = c.add_button_pressed(on_press)

    def show(self, title: str, artist: str, playing: bool) -> None:
        shown = self._controls.display_updater
        shown.type = self._music
        shown.music_properties.title = title
        shown.music_properties.artist = artist
        shown.update()
        status = self._status.PLAYING if playing else self._status.PAUSED
        self._controls.playback_status = status

    def close(self) -> None:
        self._controls.remove_button_pressed(self._token)
        self._controls.is_enabled = False


def windows_controls(window: int, pressed: Callable[[str], None]) -> Controls | None:
    return _WindowsControls(window, pressed) if sys.platform == "win32" else None


class MediaKeys(QObject):
    """Starts with the first sound, so that TuneLink doesn't take the keys before it plays."""

    started = Signal()  # from now on the keys come through Windows, also to the open window
    _pressed = Signal(str)  # to this thread

    def __init__(
        self,
        now: Callable[[], dict[str, Any]],
        do: Callable[[str], None],
        make: Callable[[Callable[[str], None]], Controls | None],
        parent: QObject,
    ):
        super().__init__(parent)
        self._now, self._make = now, make
        self._controls: Controls | None = None
        self._tried = False
        self._shown: tuple[str, str, bool] | None = None
        self._pressed.connect(do)

    def refresh(self) -> None:
        now = self._now()
        if not self._tried and now["playing"]:
            self._tried = True
            try:
                self._controls = self._make(self._pressed.emit)
            except Exception:  # whatever this Windows lacks, the music goes on
                log.warning("the media keys only work in the window", exc_info=True)
            if self._controls:
                self.started.emit()
        song = now["song"]
        if self._controls is None or song is None:
            return
        shown = song["title"], song["artist"], now["playing"]
        if shown == self._shown:
            return
        self._shown = shown
        try:
            self._controls.show(*shown)
        except OSError:
            log.warning("can't tell Windows what plays", exc_info=True)

    def close(self) -> None:
        if self._controls:
            controls, self._controls = self._controls, None
            try:
                controls.close()
            except OSError:
                log.warning("can't let go of the media keys", exc_info=True)
