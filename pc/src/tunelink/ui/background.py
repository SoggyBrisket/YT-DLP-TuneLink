"""TuneLink without its window: an icon beside the clock, starting with Windows, and only one
TuneLink at a time."""

from __future__ import annotations

import hashlib
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from tunelink.core.podcasts import Episode
from tunelink.releases import installed_with_setup

from .controller import Controller

if TYPE_CHECKING:
    from .window import MainWindow

log = logging.getLogger(__name__)

_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"  # windows.iss removes the entry
_NAME = "TuneLink"


def start_with_windows(on: bool) -> None:
    """Only for a copy that was installed, and only for this Windows user. Windows shows it under
    Settings, Apps, Startup, where it can be switched off as well."""
    if sys.platform != "win32" or not installed_with_setup():
        return
    import winreg

    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
            if on:
                program = Path(sys.executable).with_name("pythonw.exe")
                command = f'"{program}" -I -m tunelink --hidden'
                winreg.SetValueEx(key, _NAME, 0, winreg.REG_SZ, command)
            else:
                winreg.DeleteValue(key, _NAME)
    except FileNotFoundError:
        pass  # there was none
    except OSError:
        log.warning("can't change what starts with Windows", exc_info=True)


class Background(QObject):
    """Keeps TuneLink going when its window is closed, if there are channels to watch
    or a plugin is on."""

    def __init__(self, window: MainWindow, app: Controller):
        super().__init__(window)
        self._window, self._app = window, app
        self._tray = QSystemTrayIcon(window.windowIcon(), self)
        self._tray.setToolTip("TuneLink")
        self._menu = QMenu()
        self._menu.addAction("Open TuneLink", window.bring_up)
        self._menu.addAction("Look for episodes now", app.podcasts.engine.check_soon)
        self._menu.addSeparator()
        self._menu.addAction("Quit TuneLink", window.quit)
        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._activated)
        self._tray.messageClicked.connect(self._open_podcasts)
        app.podcasts.changed.connect(self.refresh)
        app.plugins.changed.connect(self.refresh)
        app.podcasts.arrived.connect(self._arrived)
        app.podcasts.filled.connect(self._filled)
        self._was: bool | None = None
        self._starts: bool | None = None
        self.refresh()

    @property
    def wanted(self) -> bool:
        """The person's switch."""
        return self._app.store.setting("background") is not False

    def set_wanted(self, on: bool) -> None:
        self._app.store.set_setting("background", on)
        self.refresh()

    @property
    def stays(self) -> bool:
        """Closing the window leaves TuneLink running."""
        # Without an icon there would be no way back to it.
        return bool(self._was) and QSystemTrayIcon.isSystemTrayAvailable()

    def refresh(self) -> None:
        looks = self.wanted and bool(self._app.podcasts.channels())
        on = looks or bool(self._app.plugins.hosts)
        if on != self._was:
            self._was = on
            self._tray.setVisible(on)
        if looks != self._starts:
            self._starts = looks
            start_with_windows(looks)

    def explain(self) -> None:
        """Once, when the window is closed for the first time."""
        told = "told_background" if self._starts else "told_background_plugins"
        if not self._app.store.setting(told):
            self._app.store.set_setting(told, True)
            does = "looking for new episodes" if self._starts else "your plugins going"
            text = f"It keeps {does}. To end it, right-click this icon."
            self._tray.showMessage("TuneLink is still running", text, self._window.windowIcon())

    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._window.bring_up()

    def _open_podcasts(self) -> None:
        self._window.bring_up()
        self._app.open("podcasts")

    def _arrived(self, e: Episode) -> None:
        self._note("New episode", f"“{e.title}” is ready to watch")

    def _filled(self) -> None:
        text = "The room for episodes is used up. Nothing was deleted, and new ones wait."
        self._note("Podcasts", text)

    def _note(self, title: str, text: str) -> None:
        if self._window.isActiveWindow():
            self._app.say(text)
        elif self._was:
            self._tray.showMessage(title, text, self._window.windowIcon())

    def stop(self) -> None:
        self._tray.hide()


class OneInstance(QObject):
    """Opening TuneLink again shows the one that runs. Two would share one library."""

    wanted = Signal()

    def __init__(self, root: Path):
        super().__init__()
        self._name = "TuneLink-" + hashlib.sha256(str(root).lower().encode()).hexdigest()[:16]
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._asked)

    def is_second(self, show: bool) -> bool:
        socket = QLocalSocket()
        socket.connectToServer(self._name)
        if socket.waitForConnected(500):
            if show:
                if sys.platform == "win32":
                    import ctypes

                    # Else Windows only lets the other one's button blink on the taskbar.
                    ctypes.windll.user32.AllowSetForegroundWindow(-1)
                socket.write(b"show")
                socket.waitForBytesWritten(1000)
                socket.waitForReadyRead(3000)  # Windows can lose what wasn't read before the end
            socket.disconnectFromServer()
            return True
        QLocalServer.removeServer(self._name)  # left behind by a crash; not needed on Windows
        if not self._server.listen(self._name):
            log.warning("can't tell whether TuneLink is opened twice")
        return False

    def _asked(self) -> None:
        while socket := self._server.nextPendingConnection():
            socket.disconnected.connect(socket.deleteLater)

            def read(socket=socket) -> None:
                if socket.readAll().data().startswith(b"show"):
                    socket.write(b"yes")
                    socket.flush()
                    self.wanted.emit()

            socket.readyRead.connect(read)
            if socket.bytesAvailable():
                read()

    def close(self) -> None:
        self._server.close()
