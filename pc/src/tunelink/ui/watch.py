"""Plays an episode: picture, controls, and full screen."""

from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCursor
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from tunelink.core.podcasts import Episode

from .cards import label
from .controller import Controller
from .icons import IconButton
from .pages import Button, Choice
from .playerbar import Elided, LineSlider
from .podcast_desk import day_text
from .theme import PAGE_MARGIN

BACK_MS, FORWARD_MS = 10_000, 30_000
SPEEDS = (0.75, 1.0, 1.25, 1.5, 1.75, 2.0)
SAVE_EVERY_MS = 5000
HIDE_AFTER = 12  # turns of 200 ms without the mouse, in full screen

_State, _Status = QMediaPlayer.PlaybackState, QMediaPlayer.MediaStatus


def clock_text(ms: int) -> str:
    seconds = max(0, ms) // 1000
    hours, minutes = seconds // 3600, seconds // 60 % 60
    return f"{hours}:{minutes:02}:{seconds % 60:02}" if hours else f"{minutes}:{seconds % 60:02}"


def keep_screen_on(on: bool) -> None:
    if sys.platform == "win32":
        import ctypes

        # ES_CONTINUOUS, with ES_SYSTEM_REQUIRED and ES_DISPLAY_REQUIRED
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000003 if on else 0x80000000)


class _Video(QVideoWidget):
    pressed = Signal()
    double_pressed = Signal()
    key = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.pressed.emit()

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_pressed.emit()

    def keyPressEvent(self, event) -> None:
        self.key.emit(event)


class Controls(QFrame):
    """Below the picture, or over it in full screen."""

    def __init__(self, page: WatchPage):
        super().__init__()
        self.setObjectName("playerBar")
        self.position = LineSlider("Position")
        self.position.setRange(0, 0)
        self.back = IconButton("earlier", "10 seconds back")
        self.play = IconButton("play", "Play", 44).set_filled()
        self.forward = IconButton("later", "30 seconds on")
        self.time = label("0:00 / 0:00", "small")
        self.speed = Choice()
        self.speed.setAccessibleName("Speed")
        for s in SPEEDS:
            self.speed.addItem(f"{s:g}×", s)
        self.mute = IconButton("volume", "Mute")
        self.volume = LineSlider("Volume")
        self.volume.setRange(0, 100)
        self.volume.setFixedWidth(100)
        self.large = IconButton("expand", "Full screen")
        row = QHBoxLayout()
        row.setSpacing(8)
        for w in (self.back, self.play, self.forward, self.time):
            row.addWidget(w)
        row.addStretch(1)
        for w in (self.speed, self.mute, self.volume, self.large):
            row.addWidget(w)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 8)
        layout.setSpacing(2)
        layout.addWidget(self.position)
        layout.addLayout(row)
        self.installEventFilter(page)


class WatchPage(QWidget):
    def __init__(self, app: Controller):
        super().__init__()
        self.app, self._desk = app, app.podcasts
        self.episode: Episode | None = None
        self._resume = 0  # where to go once the file is open
        self._saved_at = 0
        self._still = 0  # turns since the mouse moved, in full screen
        self._mouse = QPoint()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._audio = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self._audio)
        self.video = _Video()
        self.player.setVideoOutput(self.video)
        self.controls = Controls(self)
        self.title = Elided(19, 650)
        self.about = label("", "muted")
        self.mark = Button("Mark as watched", self._mark)
        self.keep = Button("Keep for ever", self._keep)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(self.title)
        words.addWidget(self.about)
        facts = QHBoxLayout()
        facts.addLayout(words, 1)
        facts.addWidget(self.mark)
        facts.addWidget(self.keep)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(PAGE_MARGIN, 8, PAGE_MARGIN, 16)
        self._layout.setSpacing(12)
        self._layout.addWidget(self.video, 1)
        self._layout.addWidget(self.controls)
        self._layout.addLayout(facts)

        c = self.controls
        c.back.clicked.connect(self.previous)
        c.forward.clicked.connect(self.next)
        c.play.clicked.connect(self.toggle)
        c.large.clicked.connect(self._switch_full_screen)
        c.position.sliderMoved.connect(self._show_time)
        c.position.sliderReleased.connect(lambda: self.seek(c.position.value()))
        c.mute.clicked.connect(lambda: self._set_muted(not self._audio.isMuted()))
        c.volume.valueChanged.connect(self._set_volume)
        c.speed.currentIndexChanged.connect(self._set_speed)
        c.volume.setValue(self._setting("podcast_volume", 80))
        c.speed.setCurrentIndex(max(0, c.speed.findData(self._setting("podcast_speed", 1.0))))
        self.video.pressed.connect(self.toggle)
        self.video.double_pressed.connect(self._switch_full_screen)
        self.video.key.connect(self.keyPressEvent)
        self.video.fullScreenChanged.connect(self._full_screen_changed)
        self.player.positionChanged.connect(self._moved)
        self.player.durationChanged.connect(lambda ms: c.position.setRange(0, ms))
        self.player.playbackStateChanged.connect(self._state_changed)
        self.player.mediaStatusChanged.connect(self._status_changed)
        self.player.errorOccurred.connect(self._failed)
        self._desk.changed.connect(self._refresh)
        self._watch_mouse = QTimer(self, interval=200)
        self._watch_mouse.timeout.connect(self._mouse_turn)

    def _setting(self, name: str, other: float) -> float:
        saved = self.app.store.setting(name)
        return saved if isinstance(saved, (int, float)) else other

    # --- which episode --------------------------------------------------------------

    def show_episode(self, id: str, play: bool = True) -> None:
        """From where it was left."""
        if self.episode and self.episode.id == id and not self.player.source().isEmpty():
            if play:
                self._start()
            return
        self._save()
        path = self._desk.engine.path(id)
        self.episode = self._desk.engine.store.episode(id) if path else None
        self._refresh()
        if self.episode is None:
            self.player.setSource(QUrl())
            return
        self._desk.engine.playing = id
        at, length = self.episode.position_ms, self.episode.duration_ms
        self._resume = 0 if length and at > length * 0.98 else at  # seen to the end
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        if play:
            self._start()
        else:
            self.player.pause()  # shows the picture there
        self.setFocus()

    def _start(self) -> None:
        if self.app.player.awaited:
            self.app.player.stop_waiting()  # or the song would start during the episode
        if self.app.player.playing:
            self.app.player.toggle()
        self.player.play()

    def _refresh(self) -> None:
        if self.episode:
            self.episode = self._desk.engine.store.episode(self.episode.id)
        e = self.episode
        for b in (self.mark, self.keep, self.controls):
            b.setEnabled(e is not None)
        if e is None:
            self.title.setText("This episode isn't on this PC any more")
            self.about.setText("")
            return
        engine = self._desk.engine
        now = engine.store.now()
        channel = engine.store.channel(e.channel_id)
        facts = [channel.name if channel else "", day_text(e.published, now)]
        if e.watched_at is not None:
            at = engine.goes_at(e)
            facts.append(f"watched, stays until {day_text(at, now)}" if at else "watched, kept")
        elif e.watched_from:
            facts.append(f"counts as watched from {clock_text(e.watched_from)}")
        self.title.setText(e.title)
        self.about.setText(" · ".join(filter(None, facts)))
        self.mark.setText("Mark as watched" if e.watched_at is None else "Mark as not watched")
        self.keep.setText("Don't keep for ever" if e.keep else "Keep for ever")

    def _mark(self) -> None:
        self._desk.mark(self.episode, self.episode.watched_at is None)

    def _keep(self) -> None:
        self._desk.set_keep(self.episode, not self.episode.keep)

    # --- playing --------------------------------------------------------------------

    @property
    def playing(self) -> bool:
        return self.player.playbackState() == _State.PlayingState

    def toggle(self) -> None:
        if self.episode is None:
            return
        if self.playing:
            self.player.pause()
        else:
            self._start()

    def seek(self, ms: int) -> None:
        self.player.setPosition(max(0, min(ms, self.player.duration())))

    def previous(self) -> None:
        self.seek(self.player.position() - BACK_MS)

    def next(self) -> None:
        self.seek(self.player.position() + FORWARD_MS)

    @property
    def muted(self) -> bool:
        return self._audio.isMuted()

    def set_volume(self, percent: int) -> None:
        self.controls.volume.setValue(percent)
        self._set_muted(False)

    def _moved(self, ms: int) -> None:
        if not self.controls.position.isSliderDown():
            self.controls.position.setValue(ms)
            self._show_time(ms)
        if self.playing and abs(ms - self._saved_at) >= SAVE_EVERY_MS:
            self._save()

    def _show_time(self, ms: int) -> None:
        self.controls.time.setText(f"{clock_text(ms)} / {clock_text(self.player.duration())}")

    def _save(self, ms: int | None = None) -> None:
        if self.episode is None or self._resume:
            return  # it hasn't got to its place yet
        self._saved_at = self.player.position() if ms is None else ms
        if self._desk.engine.set_position(self.episode.id, self._saved_at):
            id = self.episode.id
            text = self._desk.farewell(id).replace("Marked as watched", "Counts as watched")
            self.app.say(text, lambda: self._desk.engine.set_watched(id, False))

    def _state_changed(self) -> None:
        self.controls.play.set_icon("pause" if self.playing else "play")
        self.controls.play.set_label("Pause" if self.playing else "Play")
        keep_screen_on(self.playing)
        if self.player.playbackState() == _State.PausedState:
            self._save()
        self.app.episode_changed.emit()

    def _status_changed(self, status: _Status) -> None:
        if status in (_Status.LoadedMedia, _Status.BufferedMedia) and self._resume:
            at, self._resume = self._resume, 0
            if at < self.player.duration():
                self.player.setPosition(at)
        elif status == _Status.EndOfMedia:
            self._save(self.player.duration())
            self._desk.engine.set_position(self.episode.id, 0)  # Play begins it again
            self.video.setFullScreen(False)
            self.app.sleep.ended()

    def _failed(self, _, text: str) -> None:
        self.app.say(f"This episode can't be played: {text}")

    def _set_volume(self, percent: int) -> None:
        self._audio.setVolume((percent / 100) ** 2)  # sounds even along the slider
        self._set_muted(False)
        self.app.store.set_setting("podcast_volume", percent)

    def _set_muted(self, on: bool) -> None:
        self._audio.setMuted(on)
        self.controls.mute.set_icon("mute" if on else "volume")
        self.controls.mute.set_label("Unmute" if on else "Mute")

    def _set_speed(self) -> None:
        speed = self.controls.speed.currentData()
        self.player.setPlaybackRate(speed)
        self.app.store.set_setting("podcast_speed", speed)

    # --- full screen ----------------------------------------------------------------

    def _switch_full_screen(self) -> None:
        self.video.setFullScreen(not self.video.isFullScreen())

    def _full_screen_changed(self, on: bool) -> None:
        c = self.controls
        c.large.set_icon("shrink" if on else "expand")
        c.large.set_label("Leave full screen" if on else "Full screen")
        if on:
            # A window of its own, because nothing can be drawn over a video on Windows.
            c.setParent(self.video, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
            self._still, self._mouse = 0, QCursor.pos()
            self._show_controls()
            self._watch_mouse.start()
            self.video.activateWindow()
            self.video.setFocus()
        else:
            self._watch_mouse.stop()
            self.video.unsetCursor()
            c.setParent(self)
            c.setWindowFlags(Qt.WindowType.Widget)
            self._layout.insertWidget(1, c)
            c.show()
            self.setFocus()

    def _show_controls(self) -> None:
        screen = self.video.screen().geometry()
        height = self.controls.sizeHint().height()
        width = min(1100, screen.width() - 40)
        left = screen.left() + (screen.width() - width) // 2
        self.controls.setGeometry(left, screen.bottom() - height - 24, width, height)
        self.controls.show()
        self.video.unsetCursor()

    def _mouse_turn(self) -> None:
        now = QCursor.pos()
        c = self.controls
        if now != self._mouse:
            self._mouse, self._still = now, 0
            if not c.isVisible():
                self._show_controls()
            return
        self._still += 1
        busy = c.underMouse() or c.speed.view().isVisible() or c.position.isSliderDown()
        if self._still >= HIDE_AFTER and self.playing and not busy and c.isVisible():
            c.hide()
            self.video.setCursor(Qt.CursorShape.BlankCursor)

    # --- keys and leaving -----------------------------------------------------------

    def eventFilter(self, watched, event) -> bool:
        """In full screen the controls are a window of their own, which gets the keys."""
        if event.type() == QEvent.Type.KeyPress and self.video.isFullScreen():
            self.keyPressEvent(event)
            return event.isAccepted()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Space, Qt.Key.Key_K):
            self.toggle()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_J):
            self.previous()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_L):
            self.next()
        elif key == Qt.Key.Key_F:
            self._switch_full_screen()
        elif key == Qt.Key.Key_M:
            self._set_muted(not self._audio.isMuted())
        elif key == Qt.Key.Key_Escape and self.video.isFullScreen():
            self.video.setFullScreen(False)
        else:
            event.ignore()
            super().keyPressEvent(event)
            return
        event.accept()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if not event.spontaneous():
            self.leave()

    def leave(self) -> None:
        """Another page, or the window was closed. The file is let go, so that it can be deleted."""
        if self.episode is None:
            return
        self.video.setFullScreen(False)
        self._save()
        self.player.stop()
        self.player.setSource(QUrl())
        keep_screen_on(False)
        self._desk.engine.playing = None
        self.episode = None
        self.app.episode_changed.emit()

    stop = leave
