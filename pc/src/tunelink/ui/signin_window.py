"""The window in which the person signs in to Google, as a program of its own.

    python -m tunelink.ui.signin_window [--renew] FOLDER      started by media/account.py

It shows Google's own page in a WebView2 browser that only TuneLink uses. FOLDER keeps its files.
With --renew nothing is shown: the browser only opens YouTube Music again, which renews the sign-in.
TuneLink never sees the password: once YouTube Music opens signed in, only its cookies are handed
over. It doesn't pretend to be another browser. Google may refuse to sign in here, and then the
window says so.

The answer is one line of JSON on stdout, because a command line or a file could be read by others:
{"status": "signed_in", "cookies": {...}}, or a status from the constants below. The window closes
when its stdin does, so it can't outlive TuneLink. It has its own process because a browser that
hangs or crashes must never take TuneLink's window along.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tunelink.media.account import (
    NEEDED,
    WINDOW_CLOSED,
    WINDOW_FAILED,
    WINDOW_MISSING,
    WINDOW_REFUSED,
    WINDOW_SIGNED_IN,
    WINDOW_SLOW,
)

from .webview2 import Browser, Missing

MUSIC = "https://music.youtube.com"
START = (
    "https://accounts.google.com/ServiceLogin?service=youtube&continue="
    "https%3A%2F%2Fwww.youtube.com%2Fsignin%3Faction_handle_signin%3Dtrue%26next%3D"
    "https%253A%252F%252Fmusic.youtube.com%252F"
)
GOOGLE = "https://accounts.google.com"
_GOOGLE_DONE = "SID"  # Google sets it once somebody is signed in, after any second step
_COUNTRY = re.compile(r"accounts\.google\.[a-z.]{2,6}")
_START_SECONDS = 30
_LIMIT_SECONDS = 15 * 60
_SETTLE_MS = 1500  # the page renews some cookies just after it opens
_STILL_MS = 2000  # a page that stays this long isn't only passing by
_RENEW_SECONDS = 45
_ASKS_LOOKS = 4  # Google wants the person if its page still stays after so many looks


def is_google(address: str) -> bool:
    """Whether the window may go there. Google also uses its own country addresses."""
    try:
        parts = urlsplit(address)
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme != "https":
        return address == "about:blank"
    own = any(host == site or host.endswith(f".{site}") for site in ("google.com", "youtube.com"))
    return own or bool(_COUNTRY.fullmatch(host))


def is_refusal(address: str) -> bool:
    """Google's page "Couldn't sign you in: this browser or app may not be secure"."""
    parts = urlsplit(address)
    return (parts.hostname or "").startswith("accounts.") and "/signin/rejected" in parts.path


class SignInWindow(QWidget):
    finished = Signal(dict)

    def __init__(
        self,
        folder: Path,
        start: str = START,
        site: str = MUSIC,
        allowed=is_google,
        google: str = GOOGLE,
        quiet: bool = False,
    ):
        """`quiet`: it is never shown, and only sees whether the browser is still signed in, which
        renews that. The others are for tests with a made-up site."""
        super().__init__()
        self._quiet, self._stays = quiet, 0
        self._start, self._site, self._allowed, self._google = start, site, allowed, google
        self._refused = self._finished = False
        self.setWindowTitle("Sign in to YouTube - TuneLink")
        self._fit_screen()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.bar = QLabel("Opening Google's sign-in…")
        self.bar.setTextFormat(Qt.TextFormat.PlainText)
        self.bar.setWordWrap(True)
        self.bar.setMargin(8)
        self.skip = QPushButton("Skip to YouTube Music")
        self.skip.setToolTip("Leaves this page as it is")
        self.skip.clicked.connect(self._skip)
        self.skip.hide()
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 8, 0)
        top.addWidget(self.bar, 1)
        top.addWidget(self.skip)
        layout.addLayout(top)
        self._place = QWidget()
        self._place.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        layout.addWidget(self._place, 1)

        self._starting = self._after(_START_SECONDS, WINDOW_FAILED)
        self._after(_RENEW_SECONDS if quiet else _LIMIT_SECONDS, WINDOW_SLOW)
        self._settle = QTimer(self, singleShot=True, interval=_SETTLE_MS)
        self._settle.timeout.connect(self._look)
        self._seen = ""
        self._still = QTimer(self, interval=_STILL_MS)
        self._still.timeout.connect(self._offer_skip)
        self._browser: Browser | None = None
        try:
            self._browser = Browser(
                int(self._place.winId()),
                folder,
                ready=self._ready,
                failed=self._failed,
                allowed=allowed,
                arrived=self._arrived,
                new_window=self._new_window,
            )
        except Exception as e:
            error = e  # `finished` has to wait until somebody listens
            QTimer.singleShot(0, self, lambda: self._failed(error))

    def _fit_screen(self) -> None:
        """All of it on the screen: a page's buttons are often at its lower end. At 150% scaling
        a common screen has only about 670 of Qt's pixels."""
        room = self.screen().availableGeometry()
        width, height = min(560, room.width() - 40), min(760, room.height() - 60)
        self.resize(width, height)
        left = room.left() + (room.width() - width) // 2
        self.move(left, room.top() + (room.height() - height - 40) // 2)

    def _after(self, seconds: int, status: str) -> QTimer:
        timer = QTimer(self, singleShot=True, interval=seconds * 1000)
        timer.timeout.connect(lambda: self._finish({"status": status}))
        timer.start()
        return timer

    def _ready(self) -> None:
        self._starting.stop()
        self._fit()
        self._browser.open(self._start)
        if not self._quiet:
            self._browser.focus()
        self._still.start()

    def _offer_skip(self) -> None:
        """Google may still ask for things like a recovery phone after signing in, and nobody
        should be stuck there. It says who is signed in by a cookie, of which only the name
        matters here."""
        if self._finished or self._refused:
            return
        address = self._browser.address
        stayed, self._seen = address == self._seen, address
        if address.startswith(f"{self._site}/"):
            self.skip.hide()
        elif self._quiet:
            self._stays = self._stays + 1 if stayed and self._browser.has_loaded else 0
            if self._stays == _ASKS_LOOKS:
                host = urlsplit(address).hostname or "Google"
                self._finish({"status": WINDOW_CLOSED, "detail": f"{host} asks for you"})
        elif stayed and self.skip.isHidden():
            self._browser.cookies(self._google, self._show_skip)

    def _show_skip(self, cookies: dict[str, str]) -> None:
        self.skip.setVisible(_GOOGLE_DONE in cookies)

    def _skip(self) -> None:
        """Ask for YouTube Music again. Google goes straight on, unless it really needs something,
        and then it shows that page again."""
        self.skip.hide()
        self._seen = ""
        self._browser.open(self._start)

    def _failed(self, error: Exception) -> None:
        missing = isinstance(error, Missing)
        detail = str(error) if type(error) in (OSError, Missing) else type(error).__name__
        self._finish({"status": WINDOW_MISSING if missing else WINDOW_FAILED, "detail": detail})

    def _arrived(self, address: str) -> None:
        self._refused = is_refusal(address)
        if self._refused:
            self.bar.setText(
                "Google doesn't allow signing in from this window. Close it, and TuneLink shows"
                " another way."
            )
            return
        self.bar.setText(urlsplit(address).hostname or "")  # so they see whose page this is
        if address.startswith(f"{self._site}/"):
            self._settle.start()

    def _look(self) -> None:
        if self._browser and not self._finished:
            self._browser.cookies(self._site, self._found)

    def _found(self, cookies: dict[str, str]) -> None:
        if cookies.get(NEEDED):
            self._finish({"status": WINDOW_SIGNED_IN, "cookies": cookies})

    def _new_window(self, address: str) -> None:
        """Help and privacy pages open in the person's own browser."""
        if self._allowed(address) and address.startswith("https:"):
            QDesktopServices.openUrl(QUrl(address))

    def _finish(self, answer: dict) -> None:
        if self._finished:
            return
        self._finished = True
        self.hide()
        # Not from inside the browser's own call.
        QTimer.singleShot(0, self, lambda: self._close_browser(answer))

    def _close_browser(self, answer: dict) -> None:
        if self._browser:
            self._browser.close()
        self.finished.emit(answer)

    def closeEvent(self, event) -> None:
        event.ignore()  # hidden at once, and gone once the browser is closed
        self._finish({"status": WINDOW_REFUSED if self._refused else WINDOW_CLOSED})

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self, self._fit)  # after the layout has moved the parts

    def _fit(self) -> None:
        if self._browser and not self._finished:
            scale = self._place.devicePixelRatioF()
            size = self._place.size()
            self._browser.resize(round(size.width() * scale), round(size.height() * scale))


def _is_alone() -> bool:
    """Whether TuneLink has closed our stdin, which also happens if it crashes. This looks instead
    of waiting for it, because a waiting read blocks everything else that touches the handle."""
    if sys.platform != "win32":
        return False
    import ctypes
    import msvcrt

    look = ctypes.windll.kernel32.PeekNamedPipe
    look.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, *[ctypes.c_void_p] * 3]
    return not look(msvcrt.get_osfhandle(0), None, 0, None, None, None)


def main(**site) -> None:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SoggyBrisket.TuneLink")
    app = QApplication(sys.argv[:1])
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("tunelink.ico"))))
    app.setQuitOnLastWindowClosed(False)
    answers: list[dict] = []
    quiet = "--renew" in sys.argv
    window = SignInWindow(Path(sys.argv[-1]), quiet=quiet, **site)
    # quit() would ask the window first, and that says no.
    window.finished.connect(lambda answer: (answers.append(answer), app.exit()))
    watch = QTimer(interval=300)
    watch.timeout.connect(lambda: window.close() if _is_alone() else None)
    watch.start()
    if not quiet:
        window.show()
        window.raise_()
        window.activateWindow()
    app.exec()
    sys.stdout.write(json.dumps(answers[0] if answers else {"status": WINDOW_CLOSED}))
    sys.stdout.flush()
    os._exit(0)  # the browser's DLL needs no goodbye


if __name__ == "__main__":
    main()
