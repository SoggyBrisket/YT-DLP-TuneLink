"""Runs slow work off the window's thread and delivers the result back on it."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

log = logging.getLogger(__name__)


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(object)
    progress = Signal(object, object)


class _Task(QRunnable):
    def __init__(self, work: Callable[..., Any], signals: _Signals):
        super().__init__()
        self._work, self._signals = work, signals

    @Slot()
    def run(self) -> None:
        try:
            result = self._work(self._signals.progress.emit)
        except Exception as e:
            log.warning("background work failed", exc_info=True)
            self._signals.failed.emit(e)
        else:
            self._signals.done.emit(result)


class Tasks(QObject):
    def __init__(self, parent: QObject, workers: int = 3):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(workers)
        self._live: set[_Signals] = set()

    def run(
        self,
        work: Callable[..., Any],  # called with a progress(done, total) function
        done: Callable[[Any], None],
        failed: Callable[[Exception], None],
        progress: Callable[[int, int | None], None] | None = None,
    ) -> None:
        signals = _Signals(self)  # lives on this thread, so its slots run here
        self._live.add(signals)
        signals.done.connect(done)
        signals.failed.connect(failed)
        if progress:
            signals.progress.connect(progress)
        for finished in (signals.done, signals.failed):
            finished.connect(lambda *_: self._release(signals))
        self._pool.start(_Task(work, signals))

    def _release(self, signals: _Signals) -> None:
        self._live.discard(signals)
        signals.deleteLater()

    def wait(self) -> None:
        self._pool.waitForDone()
