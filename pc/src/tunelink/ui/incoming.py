"""Importing music files that are already on this PC: choosing them, and how far it is."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMenu, QMessageBox, QWidget
from shiboken6 import isValid

from tunelink.media.incoming import (
    PLAYABLE,
    UNPLAYABLE,
    Heap,
    Outcome,
    find_music,
    import_files,
)

from .art import fit_cover

SHOW_EVERY = 3.0  # seconds; showing a large library anew takes a moment
MANY = 200  # files that couldn't be imported, of which the window names no more


def _songs(n: int) -> str:
    return "1 song" if n == 1 else f"{n:,} songs"


def _files(n: int) -> str:
    return "1 file" if n == 1 else f"{n:,} files"


def _size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6)):,} MB"


def describe(o: Outcome, cancelled: bool) -> str:
    """How it went, in as few sentences as are true."""
    parts = []
    if o.stopped:
        parts.append(o.stopped)
    if o.added or not (o.known or o.filled or o.failed):
        parts.append(f"Imported {_songs(o.added)}.")
    if o.filled:
        parts.append(f"{_songs(o.filled)} of your library got the sound from your files.")
    if o.known:
        parts.append(f"{_songs(o.known)} you already had.")
    if o.failed:
        parts.append(f"{_files(len(o.failed))} couldn't be imported.")
    if o.apple_lossless:
        parts.append(f"{_songs(o.apple_lossless)} in Apple Lossless may not play on the phone.")
    if cancelled:
        parts.insert(0, "Stopped.")
    return " ".join(parts)


class Imports(QObject):
    """One import at a time. `text` says how far it is, and afterwards how it went."""

    changed = Signal()

    def __init__(self, app, window: QWidget):
        super().__init__(window)
        self._app, self._window = app, window
        self._cancel = threading.Event()
        self.text: str | None = None
        self.running = False
        self.failed: list[tuple[str, str]] = []
        self._shown_at = 0.0

    # --- choosing -------------------------------------------------------------------

    def menu(self, parent: QWidget) -> QMenu:
        menu = QMenu(parent)
        menu.addAction("Choose files…", self.choose_files)
        menu.addAction("Choose a folder…", self.choose_folder)
        return menu

    def _start_in(self) -> str:
        last = self._app.store.setting("import_from")
        if last and Path(last).is_dir():
            return last
        return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MusicLocation)

    def choose_files(self) -> None:
        kinds = " ".join(f"*{s}" for s in sorted(PLAYABLE | UNPLAYABLE))
        names, _ = QFileDialog.getOpenFileNames(
            self._window, "Import music", self._start_in(), f"Music ({kinds});;All files (*)"
        )
        if names and not self.running:
            self._app.store.set_setting("import_from", str(Path(names[0]).parent))
            self.start([Path(n) for n in names])

    def choose_folder(self) -> None:
        name = QFileDialog.getExistingDirectory(self._window, "Import a folder", self._start_in())
        if name and not self.running:
            self._app.store.set_setting("import_from", name)
            self.look_in(Path(name))

    def look_in(self, folder: Path) -> None:
        self._begin("Looking for music…")
        own, cancel = self._app.media.root.parent, self._cancel

        def found(heap: Heap) -> None:
            if cancel.is_set():
                self._end(None)
            elif not heap.files:
                self._end("There are no music files in that folder.")
            elif self._may_import(folder, heap):
                self.start(list(heap.files))
            else:
                self._end(None)

        self._app.tasks.run(
            lambda _: find_music([folder], own, cancel),
            found,
            lambda e: self._end(f"That folder can't be read: {e}"),
        )

    def _may_import(self, folder: Path, heap: Heap) -> bool:
        box = QMessageBox(self._window)
        box.setWindowTitle("Import music")
        box.setText(f"Import {_files(len(heap.files))} from “{folder.name or folder}”?")
        box.setInformativeText(
            f"TuneLink makes its own copies, which take up to {_size(heap.size)}. Your files stay"
            " where they are, unchanged."
        )
        go = box.addButton("Import", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(go)
        box.exec()
        return box.clickedButton() is go

    # --- importing ------------------------------------------------------------------

    def start(self, files: list[Path]) -> None:
        cancel = self._begin("Importing…")
        app = self._app

        def progress(n: int, o: Outcome) -> None:
            if cancel.is_set() or not self.running:
                return
            self._say(f"Importing file {n + 1:,} of {len(files):,}")
            if o.added + o.filled and time.monotonic() - self._shown_at > SHOW_EVERY:
                app.library_changed.emit()
                self._shown_at = time.monotonic()

        def done(o: Outcome) -> None:
            self.failed = o.failed
            self._end(describe(o, cancel.is_set()))
            if o.added + o.filled:
                app.library_changed.emit()

        app.tasks.run(
            lambda report: import_files(app.media, files, fit_cover, report, cancel),
            done,
            lambda e: self._end(f"The import stopped: {e}"),
            progress,
        )

    def _begin(self, text: str) -> threading.Event:
        self._cancel, self.running, self.failed = threading.Event(), True, []
        self._shown_at = time.monotonic()
        self._say(text)
        return self._cancel

    def _end(self, text: str | None) -> None:
        self.running = False
        self._say(text)

    def _say(self, text: str | None) -> None:
        self.text = text
        self.changed.emit()

    def stop(self) -> None:
        self._cancel.set()

    def forget(self) -> None:
        self.failed = []
        self._say(None)

    def show_failed(self) -> None:
        box = QMessageBox(self._window)
        box.setWindowTitle("Import music")
        box.setText(f"{_files(len(self.failed))} couldn't be imported")
        lines = [f"{name}: {why}" for name, why in self.failed[:MANY]]
        if len(self.failed) > MANY:
            lines.append(f"and {len(self.failed) - MANY:,} more")
        box.setInformativeText("\n".join(lines[:5]))
        if len(lines) > 5:
            box.setDetailedText("\n".join(lines))
        box.exec()


class ImportLine(QWidget):
    """On the library page while files are imported, and afterwards until OK."""

    def __init__(self, app):
        from .cards import label
        from .pages import Button  # which shows this line

        super().__init__()
        self._imports = app.imports
        self.text = label("", "strong", wrap=True)
        self.which = Button("Which ones?", self._imports.show_failed)
        self.button = Button("Stop", self._press)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self.text, 1)
        row.addWidget(self.which)
        row.addWidget(self.button)
        self._imports.changed.connect(self._show)
        self._show()

    def _show(self) -> None:
        if not isValid(self):
            return
        i = self._imports
        self.setVisible(i.text is not None)
        self.text.setText(i.text or "")
        self.which.setVisible(bool(i.failed))
        self.button.setText("Stop" if i.running else "OK")

    def _press(self) -> None:
        self._imports.stop() if self._imports.running else self._imports.forget()
