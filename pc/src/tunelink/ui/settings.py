"""The settings page."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from tunelink.media.account import AccountError, firefox_available

from .cards import Switch, label
from .controller import Controller, songs
from .icons import draw
from .pages import Button, ScrollPage, empty
from .theme import BY_ID, SYSTEM, THEMES, Theme, look
from .updates import UpdatePart, Updates

_STEPS = (
    "Open a private window: Ctrl+Shift+N in Chrome and Edge.",
    "Go to music.youtube.com and sign in to the one account you want.",
    "Press F12, and choose the Network tab at the top of the panel that opens.",
    "Type “browse” in that panel's filter box. Then click Library on the YouTube Music page.",
    "A line starting with “browse” appears. Right-click it, then Copy, then Copy as cURL"
    " (any of them).",
    "Come back here and press Paste and sign in.",
    "Close the private window without signing out. Signing out there would end this sign-in too.",
)

LICENCES = Path(sys.prefix).parent / "licences"  # put there by packaging/build_windows.py


def size_text(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{round(n / 1e6):,} MB"


class ThemeButton(QAbstractButton):
    """A small picture of the window in that theme."""

    def __init__(self, choice: str):
        super().__init__()
        self.choice = choice
        self.name = "Match Windows" if choice == SYSTEM else BY_ID[choice].name
        self.setAccessibleName(f"{self.name} theme")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(148, 118)
        look.changed.connect(self.update)

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:
        now = look.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(3, 3, self.width() - 6, 84)
        if self.choice == SYSTEM:
            half = QRectF(box.left(), box.top(), box.width() / 2, box.height())
            p.setClipRect(half)
            self._window(p, box, BY_ID["midnight"])
            p.setClipRect(half.translated(half.width(), 0))
            self._window(p, box, BY_ID["daylight"])
            p.setClipping(False)
        else:
            self._window(p, box, BY_ID[self.choice])
        strong = self.isChecked() or self.hasFocus() or self.underMouse()
        p.setBrush(Qt.BrushStyle.NoBrush)
        colour = now.accent if self.isChecked() else now.text if self.hasFocus() else now.line
        p.setPen(QPen(QColor(colour), 2 if strong else 1))
        p.drawRoundedRect(box, 9, 9)
        font = QFont(self.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight(600 if self.isChecked() else 400))
        p.setFont(font)
        p.setPen(QColor(now.text))
        left = 4
        if self.isChecked():
            draw(p, "check", now.accent, 2, 95, 16)
            left = 22
        p.drawText(QRectF(left, 92, self.width(), 22), Qt.AlignmentFlag.AlignVCenter, self.name)

    @staticmethod
    def _window(p: QPainter, box: QRectF, t: Theme) -> None:
        x, y = box.left(), box.top()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.background))
        p.drawRoundedRect(box, 9, 9)
        p.setBrush(QColor(t.panel))
        p.drawRoundedRect(QRectF(x, y, 34, box.height()), 9, 9)
        p.drawRoundedRect(QRectF(x, y + 64, box.width(), 20), 9, 9)
        p.setBrush(QColor(t.muted))
        for n in range(3):
            p.drawRoundedRect(QRectF(x + 8, y + 12 + n * 10, 18, 3), 1.5, 1.5)
        p.setBrush(QColor(t.text))
        p.drawRoundedRect(QRectF(x + 43, y + 11, 40, 5), 2.5, 2.5)
        p.setBrush(QColor(t.raised))
        for n in range(3):
            p.drawRoundedRect(QRectF(x + 43 + n * 31, y + 24, 26, 26), 4, 4)
        p.setBrush(QColor(t.line))
        p.drawRoundedRect(QRectF(x + 43, y + 73, 66, 3), 1.5, 1.5)
        p.setBrush(QColor(t.accent))
        p.drawRoundedRect(QRectF(x + 43, y + 73, 28, 3), 1.5, 1.5)
        p.drawEllipse(QRectF(x + 23, y + 69, 11, 11))


class SettingsPage(ScrollPage):
    def __init__(self, app: Controller, updates: Updates):
        super().__init__(app)
        self._busy = False
        self.body.addWidget(label("Settings", "heading"))
        self._themes()
        self._account_part()
        self._playback()
        self._storage()
        about = self._part("About")
        about.addWidget(UpdatePart(updates))
        text = (
            "yt-dlp, which finds and downloads the music, updates itself. Only download music you"
            " have the right to download."
        )
        about.addWidget(label(text, "muted", wrap=True))
        if LICENCES.is_dir():  # not when it runs from the source
            open_them = Button("Licences", self._open_licences)
            about.addWidget(open_them, 0, Qt.AlignmentFlag.AlignLeft)

    def _open_licences(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(LICENCES)))

    def _part(self, title: str) -> QVBoxLayout:
        card = QFrame()
        card.setObjectName("card")
        card.setMaximumWidth(880)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)
        layout.addWidget(label(title, "section"))
        self.body.addWidget(card)
        return layout

    # --- themes ---------------------------------------------------------------------

    def _themes(self) -> None:
        part = self._part("Theme")
        self.themes = QButtonGroup(self)
        self._grid = QGridLayout()
        self._grid.setSpacing(12)
        for choice in (SYSTEM, *(t.id for t in THEMES)):
            b = ThemeButton(choice)
            b.setChecked(choice == look.choice)
            b.clicked.connect(lambda _=False, choice=choice: self._choose(choice))
            self.themes.addButton(b)
        part.addLayout(self._grid)
        self._arrange()

    def _arrange(self) -> None:
        across = max(2, min(5, (min(self.width(), 880) - 2 * 52) // 160))
        for n, b in enumerate(self.themes.buttons()):
            self._grid.addWidget(b, n // across, n % across, Qt.AlignmentFlag.AlignLeft)
        for column in range(6):
            self._grid.setColumnStretch(column, 1 if column == across else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _choose(self, choice: str) -> None:
        look.choose(choice)
        self.app.store.set_setting("theme", choice)

    # --- account --------------------------------------------------------------------

    def _account_part(self) -> None:
        part = self._part("YouTube account")
        self._account = QVBoxLayout()
        self._account.setSpacing(10)
        part.addLayout(self._account)
        self._show_account()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._show_account()
        self._show_sizes()

    def _show_account(self, problem: str = "") -> None:
        if self._busy:
            return
        empty(self._account)
        account, add = self.app.account, self._account.addWidget
        if account.state == "signed_in":
            add(label(f"Signed in as {account.name}" if account.name else "Signed in", "strong"))
            text = (
                "Your mixes and playlists are under YouTube Music and YouTube on the left. Signing"
                " out removes the sign-in from this PC."
            )
            add(label(text, "muted", wrap=True))
            add(Button("Sign out", self._sign_out), 0, Qt.AlignmentFlag.AlignLeft)
            return
        firefox = firefox_available()
        if account.state == "expired":
            add(label("Your YouTube sign-in has ended. Please sign in again.", "strong"))
        else:
            text = (
                "Sign in to see your own mixes and playlists. This is optional. TuneLink only reads"
                " your account and doesn't use it for downloads. There is still a risk: YouTube can"
                " block accounts that are used with apps like this, temporarily or permanently."
            )
            add(label(text, wrap=True))
        self.problem = label(problem, "strong", wrap=True)
        self.problem.setVisible(bool(problem))
        add(self.problem)
        add(label("Firefox, the better choice", "strong"))
        if firefox:
            text = (
                "Sign in at music.youtube.com in Firefox first. It lasts as long as you stay signed"
                " in there."
            )
        else:
            text = (
                "It lasts longest. Install Firefox, sign in there at music.youtube.com, then come"
                " back to this page."
            )
        add(label(text, "muted", wrap=True))
        self.firefox = Button("Use my Firefox sign-in", self._with_firefox, "primary")
        self.firefox.setVisible(firefox)
        add(self.firefox, 0, Qt.AlignmentFlag.AlignLeft)
        add(label("Chrome or Edge", "strong"))
        text = (
            "This sign-in can end after some hours, days or weeks, and then has to be done again."
            " Firefox lasts longer."
        )
        add(label(text, "muted", wrap=True))
        add(label("\n".join(f"{n}. {step}" for n, step in enumerate(_STEPS, 1)), wrap=True))
        warning = (
            "What you copy opens your account without a password, so paste it only here. TuneLink"
            " takes it straight from the clipboard, and clears it from there after signing in."
            " If you use Windows clipboard history, also delete it there: Windows key + V."
        )
        add(label(warning, "muted", wrap=True))
        ways = QHBoxLayout()
        self.paste = Button("Paste and sign in", self._with_clipboard, "" if firefox else "primary")
        ways.addWidget(self.paste)
        if account.state == "expired":
            ways.addWidget(Button("Sign out", self._sign_out))
        ways.addStretch(1)
        holder = QWidget()
        ways.setContentsMargins(0, 0, 0, 0)
        holder.setLayout(ways)
        add(holder)

    def _with_firefox(self) -> None:
        self._sign_in(self.app.account.sign_in_firefox, lambda: None)

    def _with_clipboard(self) -> None:
        """Straight from the clipboard, so the sign-in is never on the screen."""
        clipboard = QGuiApplication.clipboard()
        copied = clipboard.text()
        if not copied.strip():
            self._show_account("Nothing is copied yet. Follow the steps above first.")
            return

        def forget() -> None:
            if clipboard.text() == copied:
                clipboard.clear()

        self._sign_in(lambda: self.app.account.sign_in(copied), forget)

    def _sign_in(self, how: Callable[[], None], after: Callable[[], None]) -> None:
        self._show_account()
        self._busy = True
        for b in (self.paste, self.firefox):
            b.setEnabled(False)
        self.problem.setText("Checking with YouTube…")
        self.problem.show()

        def done(_) -> None:
            self._busy = False
            after()
            self._show_account()
            self.app.say("Signed in to YouTube")

        def failed(e: Exception) -> None:
            self._busy = False
            # Any other error could contain part of what was copied.
            known = isinstance(e, AccountError)
            self._show_account(str(e) if known else "Signing in didn't work. Please try again.")

        self.work(how, done, failed)

    def _sign_out(self) -> None:
        self.app.account.sign_out()
        self._show_account()
        self.app.say("Signed out of YouTube on this PC")

    # --- playback and storage -------------------------------------------------------

    def _playback(self) -> None:
        part = self._part("Playback")
        self.fetch = Switch("Download songs when the queue reaches them")
        self.fetch.setChecked(self.app.player.fetches)
        self.fetch.toggled.connect(self._set_fetch)
        part.addWidget(self.fetch)
        text = (
            "Playlists and mixes from YouTube then play on by themselves, and their songs are kept"
            " in your library. When it's off, songs that aren't downloaded are skipped."
        )
        part.addWidget(label(text, "muted", wrap=True))

        self.lrclib = Switch("Also look for lyrics on LRCLIB")
        self.lrclib.setChecked(self.app.extras.uses_lrclib)
        self.lrclib.toggled.connect(self.app.extras.set_lrclib)
        part.addSpacing(6)
        part.addWidget(self.lrclib)
        text = (
            "Lyrics come from YouTube Music first. If it has none, lrclib.net, a free lyrics site,"
            " is sent the song's title, artist, album and length. Nothing about you or your YouTube"
            " account is sent."
        )
        part.addWidget(label(text, "muted", wrap=True))

    def _set_fetch(self, on: bool) -> None:
        self.app.player.fetches = on
        self.app.store.set_setting("fetch", on)
        self.app.player.queue_changed.emit()

    def _storage(self) -> None:
        part = self._part("Storage")
        self._music = self._line(part, Button("Open folder", self._open_folder))
        self._pictures = self._line(part, Button("Clear pictures", self._clear_pictures))
        self._show_sizes()

    def _line(self, part: QVBoxLayout, action: QWidget) -> QLabel:
        row = QHBoxLayout()
        text = label("", wrap=True)
        row.addWidget(text, 1)
        row.addWidget(action)
        part.addLayout(row)
        return text

    def _show_sizes(self) -> None:
        files = self.app.store.files()
        total = size_text(sum(f.size for f in files))
        self._music.setText(f"{songs(len(files))} downloaded, {total}")
        size = size_text(self.app.art.disk_bytes())
        self._pictures.setText(f"Album pictures, {size} of at most 100 MB")

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.app.media.root)))

    def _clear_pictures(self) -> None:
        self.app.art.clear()
        self._show_sizes()

    def refresh(self) -> None:
        self._show_sizes()
