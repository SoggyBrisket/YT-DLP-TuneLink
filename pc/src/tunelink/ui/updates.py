"""Tells the person about a newer TuneLink, and installs it when they ask."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from tunelink import __version__
from tunelink.releases import Release, Releases, UpdateError

from .cards import Switch, label
from .controller import Controller
from .pages import Button

log = logging.getLogger(__name__)

CHECK_EVERY_MS = 6 * 3600 * 1000


class Updates(QObject):
    changed = Signal()
    ready = Signal(object)  # the installer's path: close the app, then run it

    def __init__(self, app: Controller, releases: Releases | None):
        super().__init__(app)
        self._app, self._releases = app, releases
        self.release: Release | None = None
        self.busy = ""  # "checking" or "downloading"
        self.percent = 0
        self.note = ""  # how the last check or download ended
        self.put_off = False
        self._timer = QTimer(self, interval=CHECK_EVERY_MS)
        self._timer.timeout.connect(lambda: self.check(asked=False))
        if releases and self.automatic:
            self._timer.start()
            QTimer.singleShot(3000, self, lambda: self.check(asked=False))

    @property
    def can_install(self) -> bool:
        return bool(self._releases and self._releases.can_install)

    @property
    def automatic(self) -> bool:
        return self._app.store.setting("app_updates") is not False

    def set_automatic(self, on: bool) -> None:
        self._app.store.set_setting("app_updates", on)
        if on:
            self._timer.start()
            self.check(asked=False)
        else:
            self._timer.stop()

    def _set(self, busy: str = "", note: str = "") -> None:
        self.busy, self.note = busy, note
        self.changed.emit()

    def check(self, asked: bool = True) -> None:
        if self._releases is None or self.busy:
            return
        self._set("checking")

        def done(release: Release | None) -> None:
            if release != self.release:
                self.put_off = False
            self.release = release
            self._set(note="" if release else "You have the newest version.")

        def failed(_: Exception) -> None:
            self._set(note="Couldn't reach GitHub. Please try again later." if asked else "")

        self._app.tasks.run(lambda _: self._releases.check(), done, failed)

    def later(self) -> None:
        self.put_off = True
        self.changed.emit()

    def install(self) -> None:
        """Asks GitHub once more first: since the last check a still newer version may be out."""
        if self.release is None or self.busy:
            return
        self.put_off = False
        self._set("checking")

        def done(release: Release | None) -> None:
            self.release = release
            if release:
                self._get(release)
            else:
                self._set(note="You have the newest version.")

        def failed(_: Exception) -> None:
            self._get(self.release)  # no answer, but this one is newer than what runs now

        self._app.tasks.run(lambda _: self._releases.check(), done, failed)

    def _get(self, release: Release) -> None:
        if not self.can_install:
            self._set()
            QDesktopServices.openUrl(QUrl(release.page))
            return
        self.percent = 0
        self._set("downloading")

        def done(path: Path) -> None:
            self._set()
            self.ready.emit(path)

        def failed(e: Exception) -> None:
            known = isinstance(e, UpdateError)
            self._set(note=str(e) if known else "The download didn't work. Please try again.")

        def progress(have: int, total: int | None) -> None:
            percent = have * 100 // total if total else 0
            if percent != self.percent:
                self.percent = percent
                self.changed.emit()

        self._app.tasks.run(lambda p: self._releases.download(release, p), done, failed, progress)

    def show_news(self) -> None:
        if self.release:
            QDesktopServices.openUrl(QUrl(self.release.page))

    def stop(self) -> None:
        self._timer.stop()
        if self._releases:
            self._releases.stop()

    def action(self) -> str:
        if self.busy == "downloading":
            return f"Downloading {self.percent}%"
        if self.busy == "checking":
            return "Checking…"
        return "Update and restart" if self.can_install else "Open the download page"


class UpdateBar(QFrame):
    """Above every page while there is a newer version."""

    def __init__(self, updates: Updates):
        super().__init__()
        self._updates = updates
        self.setObjectName("card")
        self.text = label("", "strong", wrap=True)
        self.go = Button("", updates.install, "primary")
        self.news = Button("What's new", updates.show_news)
        self.not_now = Button("Later", updates.later)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 10, 8)
        row.addWidget(self.text, 1)
        for b in (self.news, self.not_now, self.go):
            row.addWidget(b)
        updates.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        u = self._updates
        self.setVisible(u.release is not None and not u.put_off)
        if u.release is None:
            return
        self.text.setText(u.note or f"TuneLink {u.release.version} is ready to install.")
        self.go.setText(u.action())
        self.news.setVisible(u.can_install)  # otherwise both would open the same page
        for b in (self.go, self.not_now):
            b.setEnabled(not u.busy)


class UpdatePart(QWidget):
    """The version, a button and a switch, on the settings page."""

    def __init__(self, updates: Updates):
        super().__init__()
        self._updates = updates
        part = QVBoxLayout(self)
        part.setContentsMargins(0, 0, 0, 0)
        part.setSpacing(10)
        part.addWidget(label(f"TuneLink {__version__}"))
        self.status = label("", "muted", wrap=True)
        self.check = Button("Check for updates", updates.check)
        self.go = Button("", updates.install, "primary")
        row = QHBoxLayout()
        row.addWidget(self.check)
        row.addWidget(self.go)
        row.addStretch(1)
        self.switch = Switch("Look for new versions automatically")
        self.switch.setChecked(updates.automatic)
        self.switch.toggled.connect(updates.set_automatic)
        part.addWidget(self.status)
        part.addLayout(row)
        part.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignLeft)
        text = (
            "New versions come from TuneLink's page on GitHub. Nothing is installed until you press"
            " the button, and your library, settings and paired phone stay."
        )
        part.addWidget(label(text, "muted", wrap=True))
        updates.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        u = self._updates
        text = "Checking…" if u.busy == "checking" else u.note
        if not text and u.release:
            text = f"TuneLink {u.release.version} is ready to install."
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.check.setEnabled(not u.busy)
        self.go.setVisible(u.release is not None)
        self.go.setEnabled(not u.busy)
        self.go.setText(u.action())
