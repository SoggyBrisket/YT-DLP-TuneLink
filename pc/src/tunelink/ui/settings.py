"""The settings page: a few tabs, each with its cards."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from tunelink.core.podcasts import State
from tunelink.media.account import AccountError, SignInCancelled, firefox_available
from tunelink.media.fetch import LEAST_CHOICE, MOST_CHOICE, STEP, most_to_keep, risk_text
from tunelink.media.played import KEEP_CHOICE, KEEP_STEP
from tunelink.media.podcasts import KEEP_DAYS
from tunelink.media.translate import LANGUAGES
from tunelink.media.video import HEIGHTS

from .art import DISK_BYTES, NO_LIMIT
from .backup import BackupPart
from .cards import Switch, label
from .controller import Controller, songs
from .icons import draw
from .pages import Button, Choice, ScrollPage, empty
from .playerbar import LineSlider
from .sleep import AT_END, MINUTES
from .theme import BY_ID, SYSTEM, THEMES, Theme, look
from .updates import UpdatePart, Updates

_CHECK_SECONDS = 45  # YouTube normally answers in two or three

RISK = (
    "Using an account with an app like this is a risk. YouTube can block it, for a while or for"
    " good, and every song that is fetched with it adds to that."
)
PICTURE_SPACE = (
    ("250 MB", 250 * 10**6),
    ("1 GB", DISK_BYTES),
    ("5 GB", 5 * 10**9),
    ("No limit", NO_LIMIT),
)
ROOMS = (10, 25, 50, 75, 100, 150, 200, 300, 500, 1000)  # GB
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


class _Slider(LineSlider):
    shows_knob = True

    def wheelEvent(self, event) -> None:
        event.ignore()  # it scrolls the page, and must not raise the limit on the way


class _Tabs(QWidget):
    """The names of the tabs, on as many lines as they need."""

    GAP = 8

    def __init__(self):
        super().__init__()
        self.group = QButtonGroup(self)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def add(self, name: str, action: Callable[[], None]) -> Button:
        b = Button(name, action, "chip")
        b.setParent(self)
        b.setCheckable(True)
        self.group.addButton(b)
        return b

    def _places(self, width: int) -> list[QRect]:
        x = y = 0
        places = []
        for b in self.group.buttons():
            size = b.sizeHint()
            if x and x + size.width() > width:
                x, y = 0, y + size.height() + self.GAP
            places.append(QRect(x, y, size.width(), size.height()))
            x += size.width() + self.GAP
        return places

    def heightForWidth(self, width: int) -> int:
        return max((place.bottom() + 1 for place in self._places(width)), default=0)

    def sizeHint(self) -> QSize:
        width = sum(b.sizeHint().width() + self.GAP for b in self.group.buttons())
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        return QSize(100, 34)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        for b, place in zip(self.group.buttons(), self._places(self.width()), strict=True):
            b.setGeometry(place)


class SettingsPage(ScrollPage):
    """Open a tab with Route("settings", its name in small letters)."""

    widest = 880

    def __init__(self, app: Controller, updates: Updates):
        super().__init__(app)
        self._busy: object = None  # the attempt to sign in that is running
        self.body.addWidget(label("Settings", "heading"))
        self._names = _Tabs()
        self.body.addWidget(self._names)
        self._tabs: dict[str, tuple[QWidget, Button]] = {}
        self.tab = ""  # the open one
        for name, fill in (
            ("Playback", self._playback),
            ("Podcasts", self._podcasts),
            ("Account", self._account_part),
            ("Devices", self._devices),
            ("Storage", self._storage),
            ("Appearance", self._themes),
            ("About", lambda: self._about(updates)),
        ):
            self._add_tab(name)
            fill()
        self._show_sizes()
        self.show_tab("playback")

    def _add_tab(self, name: str) -> None:
        """What `_part` makes from now on is in this one."""
        holder, key = QWidget(), name.lower()
        self._cards = QVBoxLayout(holder)
        self._cards.setContentsMargins(0, 0, 0, 0)
        self._cards.setSpacing(16)
        holder.hide()
        self.body.addWidget(holder)
        self._tabs[key] = holder, self._names.add(name, lambda: self.show_tab(key))

    def show_tab(self, key: str) -> None:
        if key not in self._tabs or key == self.tab:
            return
        self.tab = key
        for name, (holder, button) in self._tabs.items():
            holder.setVisible(name == key)
            button.setChecked(name == key)
        self.verticalScrollBar().setValue(0)

    def _about(self, updates: Updates) -> None:
        about = self._part("TuneLink")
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
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)
        layout.addWidget(label(title, "section"))
        self._cards.addWidget(card)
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
            if account.is_bound:
                text = (
                    "Google tied this sign-in to one browser, so it ends often. Sign out and sign"
                    " in again once to get one that lasts."
                )
                add(label(text, "strong", wrap=True))
            self._song_switch()
            self._public_tip()
            self._history()
            add(Button("Sign out", self._sign_out), 0, Qt.AlignmentFlag.AlignLeft)
            return
        if account.state == "expired":
            add(label("Your YouTube sign-in has ended. Please sign in again.", "strong"))
        else:
            text = (
                "Sign in to see your own mixes and playlists. This is optional. TuneLink only reads"
                " your account, and uses it for a song only if YouTube won't give it to you without"
                " a sign-in."
            )
            add(label(text, wrap=True))
        add(label(RISK, "strong", wrap=True))
        self.problem = label(problem, "strong", wrap=True)
        self.problem.setVisible(bool(problem))
        add(self.problem)
        self.window_way = Button("Sign in with Google", self._with_window, "primary")
        self.firefox = Button("Use my Firefox sign-in", self._with_firefox)
        self.firefox.setVisible(firefox_available())
        self.cancel = Button("Cancel", self._cancel)
        self.cancel.hide()
        self.leave = Button("Sign out", self._sign_out)
        self.leave.setVisible(account.state == "expired")
        ways = QHBoxLayout()
        ways.setContentsMargins(0, 0, 0, 0)
        for b in (self.window_way, self.firefox, self.cancel, self.leave):
            ways.addWidget(b)
        ways.addStretch(1)
        holder = QWidget()
        holder.setLayout(ways)
        add(holder)
        text = (
            "Google's own page opens in a small window. TuneLink never sees your password. This"
            " signs in only TuneLink: your account isn't added to Windows or to any browser."
            " Google may email you about a new sign-in on Windows. That is this one."
        )
        add(label(text, "muted", wrap=True))
        self._public_tip()
        self._history()

    def _history(self) -> None:
        """Says why a sign-in ended, in words that the person can pass on."""
        history = self.app.account.history
        if len(history) < 2:  # it only began
            return
        self._account.addWidget(label("What happened to your sign-in", "strong"))
        lines = [
            f"{time.strftime('%d %b, %H:%M', time.localtime(at))}: {what}"
            for at, what in reversed(history)
        ]
        said = label("\n".join(lines), "muted", wrap=True)
        said.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._account.addWidget(said)

    def _song_switch(self) -> None:
        fetcher = self.app.service.fetcher
        self.for_songs = Switch("Use my account for songs that need a sign-in")
        self.for_songs.setChecked(fetcher.uses_account)
        self.for_songs.toggled.connect(self._set_for_songs)
        self._account.addWidget(self.for_songs)
        text = (
            "YouTube refuses some songs without a sign-in. TuneLink then asks once more with your"
            " account, for that song only. The same goes for each song of an album or playlist."
            " When it's off, those songs can't be played or downloaded."
        )
        self._account.addWidget(label(text, "muted", wrap=True))
        self._account.addWidget(label(RISK, "strong", wrap=True))
        self.most = _Slider("Songs an hour with my account")
        self.most.setRange(LEAST_CHOICE, MOST_CHOICE)
        self.most.setSingleStep(STEP)
        self.most.setPageStep(STEP)
        self.most.setValue(fetcher.most)
        self.most.setMaximumWidth(420)
        self.most.setEnabled(fetcher.uses_account)
        self.most.valueChanged.connect(self._set_most)
        self.most_text = label("", wrap=True)
        self.most_risk = label("", "muted", wrap=True)
        for w in (self.most_text, self.most, self.most_risk):
            self._account.addWidget(w)
        self._show_most()

    def _show_most(self) -> None:
        most = self.app.service.fetcher.most
        self.most_text.setText(f"At most {most} songs an hour with your account")
        keep = f"Downloads use at most {most_to_keep(most)} of them, so that songs still play."
        self.most_risk.setText(f"{risk_text(most)} {keep}")

    def _set_most(self, value: int) -> None:
        most = round(value / STEP) * STEP
        if most != value:
            self.most.setValue(most)  # comes back here
            return
        self.app.service.fetcher.most = most
        self.app.store.set_setting("account_songs_an_hour", most)
        self._show_most()

    def _public_tip(self) -> None:
        self._account.addWidget(label("Better: gather music from public playlists", "strong"))
        text = (
            "Search for a playlist, or paste its link into the search box, then press Download all."
            " TuneLink reads public playlists without your account, and uses it only for the songs"
            " that YouTube wants a sign-in for. Your own playlist works too once it is public or"
            " unlisted on YouTube."
        )
        self._account.addWidget(label(text, "muted", wrap=True))
        find = Button("Find a public playlist", lambda: self.app.open("search"))
        self._account.addWidget(find, 0, Qt.AlignmentFlag.AlignLeft)

    def _set_for_songs(self, on: bool) -> None:
        self.app.service.fetcher.uses_account = on
        self.most.setEnabled(on)
        self.app.store.set_setting("account_downloads", on)

    def _with_window(self) -> None:
        text = "Sign in in the window that opens. It closes by itself when you're done."
        self._sign_in(self.app.account.sign_in_window, text)

    def _with_firefox(self) -> None:
        def how(checking: Callable[[], None]) -> None:
            checking()
            self.app.account.sign_in_firefox()

        self._sign_in(how, "Reading Firefox's sign-in…")

    def _sign_in(self, how: Callable[[Callable[[], None]], None], text: str) -> None:
        """Off this thread. Cancel or a slow answer ends it here at once, whatever it still does."""
        self._show_account()
        self._busy = attempt = object()
        for b in (self.window_way, self.firefox, self.leave):
            b.hide()
        self.cancel.show()
        self.problem.setText(text)
        self.problem.show()

        def current() -> bool:
            return isValid(self) and self._busy is attempt

        def checking(*_) -> None:
            if current():
                self.problem.setText("Checking with YouTube…")
                QTimer.singleShot(_CHECK_SECONDS * 1000, self, too_slow)

        def too_slow() -> None:
            if current():
                self._cancel("YouTube took too long to answer. Please try again.")

        def done(_) -> None:
            if current():
                self._busy = None
                self._show_account()
                self.app.say("Signed in to YouTube")

        def failed(e: Exception) -> None:
            if current():
                self._busy = None
                # Any other error could contain part of the sign-in.
                known = "" if isinstance(e, SignInCancelled) else str(e)
                other = "Signing in didn't work. Please try again."
                self._show_account(known if isinstance(e, AccountError) else other)

        self.app.tasks.run(lambda step: how(lambda: step(0, None)), done, failed, checking)

    def _cancel(self, why: str = "") -> None:
        self._busy = None
        self.app.account.cancel_sign_in()
        self._show_account(why)

    def _sign_out(self) -> None:
        self.app.account.sign_out()
        self._show_account()
        self.app.say("Signed out of YouTube on this PC")

    # --- playback and storage -------------------------------------------------------

    def _playback(self) -> None:
        part = self._part("Songs")
        self.fetch = Switch("Play songs from YouTube when the queue reaches them")
        self.fetch.setChecked(self.app.player.fetches)
        self.fetch.toggled.connect(self._set_fetch)
        part.addWidget(self.fetch)
        text = (
            "Playlists and mixes from YouTube then play on by themselves. When it's off, songs that"
            " aren't on this PC or a connected device are skipped."
        )
        part.addWidget(label(text, "muted", wrap=True))

        self.fills = Switch("Play a saved song while the first one loads")
        self.fills.setChecked(self.app.player.fills)
        self.fills.toggled.connect(self._set_fills)
        part.addSpacing(6)
        part.addWidget(self.fills)
        text = (
            "A song from YouTube can take up to 40 seconds to start. If nothing plays meanwhile,"
            " a song you saved does, more likely one with a high score. A song that already plays"
            " always goes on until the one you picked can start."
        )
        part.addWidget(label(text, "muted", wrap=True))

        part = self._part("Even volume")
        self.evens = Switch("Play all songs about equally loud")
        self.evens.setChecked(self.app.player.evens)
        self.evens.toggled.connect(self._set_evens)
        part.addWidget(self.evens)
        text = (
            "Loud songs are turned down and quiet ones up a little, also for plugins like Music"
            " through my mic. Your music files are never changed."
        )
        part.addWidget(label(text, "muted", wrap=True))

        self._sleep_part()
        part = self._part("Lyrics")
        self.lrclib = Switch("Also look for lyrics on LRCLIB")
        self.lrclib.setChecked(self.app.extras.uses_lrclib)
        self.lrclib.toggled.connect(self.app.extras.set_lrclib)
        part.addWidget(self.lrclib)
        text = (
            "Lyrics come from YouTube Music first. If it has none that follow the song, lrclib.net,"
            " a free lyrics site, is sent the song's title, artist, album and length. Nothing about"
            " you or your YouTube account is sent."
        )
        part.addWidget(label(text, "muted", wrap=True))
        row, translations = QHBoxLayout(), self.app.translations
        self.translate_to = Choice()
        system = LANGUAGES[translations.system_language]
        self.translate_to.addItem(f"Same as Windows ({system})", None)
        for code, name in LANGUAGES.items():
            self.translate_to.addItem(name, code)
        self.translate_to.setCurrentIndex(max(0, self.translate_to.findData(translations.chosen)))
        self.translate_to.setAccessibleName("Translate lyrics to")
        self.translate_to.activated.connect(
            lambda: translations.choose(self.translate_to.currentData())
        )
        row.addWidget(label("Translate lyrics to"), 1)
        row.addWidget(self.translate_to)
        part.addLayout(row)
        text = (
            "The Translate button above a song's lyrics sends their words to Google Translate,"
            " without your account, and shows each line in your language under the original. The"
            " translation is kept on this PC."
        )
        part.addWidget(label(text, "muted", wrap=True))

    def _sleep_part(self) -> None:
        part, sleep = self._part("Sleep timer"), self.app.sleep
        row = QHBoxLayout()
        self.sleep_text = label("", wrap=True)
        self.sleep = Choice()
        self.sleep.addItem("Off", None)
        for minutes in MINUTES:
            self.sleep.addItem(f"{minutes} minutes", minutes)
        self.sleep.addItem("When this ends", AT_END)
        self.sleep.setAccessibleName("Sleep timer")
        self.sleep.activated.connect(lambda: sleep.set(self.sleep.currentData()))
        row.addWidget(self.sleep_text, 1)
        row.addWidget(self.sleep)
        part.addLayout(row)
        text = (
            "Pauses songs and episodes on this PC when the time is up. Choose the time again to"
            " start it over. It works once, then it's off."
        )
        part.addWidget(label(text, "muted", wrap=True))
        sleep.changed.connect(self._show_sleep)
        self._show_sleep()

    def _show_sleep(self) -> None:
        sleep = self.app.sleep
        self.sleep.setCurrentIndex(self.sleep.findData(sleep.choice))
        if sleep.until:
            text = f"Stops at {sleep.until:%H:%M}"
        elif sleep.choice == AT_END:
            text = "Stops when this song or episode ends"
        else:
            text = "Fall asleep to music or a podcast"
        self.sleep_text.setText(text)

    def _set_fetch(self, on: bool) -> None:
        self.app.player.fetches = on
        self.app.store.set_setting("fetch", on)
        self.app.player.queue_changed.emit()

    def _set_evens(self, on: bool) -> None:
        self.app.player.set_evens(on)
        self.app.store.set_setting("even_volume", on)

    def _podcasts(self) -> None:
        part = self._part("New episodes")
        desk, now = self.app.podcasts, self.app.podcasts.engine.settings
        background = self.app.background
        self.background = Switch("Keep looking when the window is closed")
        self.background.setChecked(background.wanted)
        self.background.toggled.connect(background.set_wanted)
        part.addWidget(self.background)
        text = (
            "While you follow channels, TuneLink then starts with Windows and stays beside the"
            " clock. It looks for new episodes about every 30 minutes."
        )
        part.addWidget(label(text, "muted", wrap=True))
        self.leave_out = Switch("Leave out Shorts and videos under 10 minutes")
        self.leave_out.setChecked(now.leave_out_short)
        self.leave_out.toggled.connect(lambda on: desk.set(leave_out_short=on))
        part.addWidget(self.leave_out)

        row = QHBoxLayout()
        self.quality = Choice()
        for height in HEIGHTS:
            self.quality.addItem(f"{height}p", height)
        self.quality.setCurrentIndex(self.quality.findData(now.height))
        self.quality.setAccessibleName("Quality of episodes")
        self.quality.currentIndexChanged.connect(
            lambda: desk.set(height=self.quality.currentData())
        )
        row.addWidget(label("Quality, if the episode has it"), 1)
        row.addWidget(self.quality)
        part.addLayout(row)

        part = self._part("Space")
        self.keep_text = label("", wrap=True)
        self.keep_days = _Slider("Days that watched episodes stay")
        self.keep_days.setRange(*KEEP_DAYS)
        self.keep_days.setValue(now.keep_days)
        self.keep_days.valueChanged.connect(self._set_keep_days)
        self.room_text = label("", wrap=True)
        self.room = _Slider("Room for episodes in gigabytes")
        self.room.setRange(0, len(ROOMS) - 1)
        self.room.setValue(min(range(len(ROOMS)), key=lambda n: abs(ROOMS[n] - now.room_gb)))
        self.room.valueChanged.connect(self._set_room)
        for slider in (self.keep_days, self.room):
            slider.setPageStep(1)
            slider.setMaximumWidth(420)
        part.addWidget(self.keep_text)
        part.addWidget(self.keep_days)
        text = "An episode counts as watched at 90%. What you haven't watched is never deleted."
        part.addWidget(label(text, "muted", wrap=True))
        part.addWidget(self.room_text)
        part.addWidget(self.room)
        text = (
            "When it is full, TuneLink stops downloading and tells you. Episodes never use your"
            " YouTube account by themselves."
        )
        part.addWidget(label(text, "muted", wrap=True))
        self._episodes = self._line(part, Button("Open folder", self._open_episodes))

    def _set_keep_days(self, days: int) -> None:
        self.app.podcasts.set(keep_days=days)
        self._show_podcasts()

    def _set_room(self, n: int) -> None:
        self.app.podcasts.set(room_gb=ROOMS[n])
        self._show_podcasts()

    def _show_podcasts(self) -> None:
        engine = self.app.podcasts.engine
        self.keep_text.setText(f"Watched episodes stay for {engine.settings.keep_days} days")
        self.room_text.setText(f"Episodes may take {engine.settings.room_gb} GB")
        here = sum(e.state is State.HERE for e in engine.store.episodes())
        many = "1 episode" if here == 1 else f"{here} episodes"
        self._episodes.setText(f"{many} downloaded, {size_text(engine.store.used())}")

    def _open_episodes(self) -> None:
        folder = self.app.podcasts.engine.folder
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _set_fills(self, on: bool) -> None:
        self.app.player.fills = on
        self.app.store.set_setting("fill_waits", on)

    def _devices(self) -> None:
        part = self._part("Songs from your phone")
        manager = self.app.manager
        self.copies = Switch("Copy songs saved on your phone to this PC")
        self.copies.setChecked(manager.copies_saved)
        self.copies.toggled.connect(manager.set_copies_saved)
        part.addWidget(self.copies)
        text = (
            "This happens by itself while the phone is connected. Songs you only played aren't"
            " copied. Many songs at once can take hours over Bluetooth. When it's off, you can"
            " still copy songs from the Devices page."
        )
        part.addWidget(label(text, "muted", wrap=True))

    def _storage(self) -> None:
        part = self._part("Songs")
        self._music = self._line(part, Button("Open folder", self._open_folder))
        self._played = self._line(part, Button("Clear played songs", self._clear_played))
        self.kept = _Slider("Played songs to keep")
        self.kept.setRange(*KEEP_CHOICE)
        self.kept.setSingleStep(KEEP_STEP)
        self.kept.setPageStep(KEEP_STEP)
        self.kept.setValue(self.app.played.keep)
        self.kept.setMaximumWidth(420)
        self.kept.valueChanged.connect(self._choose_kept)
        self.kept.sliderReleased.connect(self._set_kept)
        self.kept_text = label("", wrap=True)
        self.kept_about = label("", "muted", wrap=True)
        for w in (self.kept_text, self.kept, self.kept_about):
            part.addWidget(w)
        self._show_kept()
        part = self._part("Pictures")
        self._pictures = self._line(part, Button("Clear pictures", self._clear_pictures))
        row = QHBoxLayout()
        title = label("Space for pictures")
        self.space = Choice()
        for text, size in PICTURE_SPACE:
            self.space.addItem(text, size)
        now = self.app.store.setting("picture_bytes")
        self.space.setCurrentIndex(self.space.findData(DISK_BYTES if now is None else now))
        self.space.setAccessibleName("Space for pictures")
        self.space.currentIndexChanged.connect(self._set_space)
        row.addWidget(title, 1)
        row.addWidget(self.space)
        part.addLayout(row)
        text = (
            "Pictures from searches and pages are kept so that they show at once. When the space is"
            " full, the oldest go. Covers of songs in your library are kept with the songs. They"
            " don't count here and are never removed."
        )
        part.addWidget(label(text, "muted", wrap=True))
        self._part("Backup").addWidget(BackupPart(self.app))

    def _show_kept(self) -> None:
        keep = self.kept.value()
        self.kept_text.setText(f"Keep the last {keep} played songs")
        self.kept_about.setText(
            f"The last {keep} songs you played without saving stay here for a while, so that"
            " playing them again or saving them doesn't load them twice. With more, the oldest"
            " go. They aren't in your library and don't go to your devices."
        )

    def _choose_kept(self, value: int) -> None:
        keep = round(value / KEEP_STEP) * KEEP_STEP
        if keep != value:
            self.kept.setValue(keep)  # comes back here
            return
        self._show_kept()
        if not self.kept.isSliderDown():  # on the way to a number, no song may be deleted
            self._set_kept()

    def _set_kept(self) -> None:
        keep = self.kept.value()
        if keep == self.app.played.keep:
            return
        self.app.store.set_setting("played_songs", keep)
        self.app.played.keep = keep
        self._show_sizes()

    def _set_space(self) -> None:
        size = self.space.currentData()
        self.app.store.set_setting("picture_bytes", size)
        self.app.art.set_limit(size)
        self._show_sizes()

    def _line(self, part: QVBoxLayout, action: QWidget) -> QLabel:
        row = QHBoxLayout()
        text = label("", wrap=True)
        row.addWidget(text, 1)
        row.addWidget(action)
        part.addLayout(row)
        return text

    def _show_sizes(self) -> None:
        self._show_podcasts()
        files = self.app.store.files()
        total = size_text(sum(f.size for f in files))
        self._music.setText(f"{songs(len(files))} downloaded, {total}")
        played = self.app.played
        size = size_text(played.bytes())
        self._played.setText(f"{songs(len(played.tracks()))} played but not saved, {size}")
        size = size_text(self.app.art.disk_bytes())
        self._pictures.setText(f"Pictures from the web, {size}")

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.app.media.root)))

    def _clear_played(self) -> None:
        self.app.played.clear()
        self._show_sizes()

    def _clear_pictures(self) -> None:
        self.app.art.clear()
        self._show_sizes()

    def refresh(self) -> None:
        self._show_sizes()
