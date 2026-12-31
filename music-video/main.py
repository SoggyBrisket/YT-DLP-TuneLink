"""Music videos: the video of the song that plays, in a window of its own with the lyrics beside it.
TuneLink starts this file as a program of its own. How the two talk is in TuneLink's plugins/host.py.

Nothing is looked up while the window is closed. The song plays on until its video is ready. If there is
none, it just goes on playing.
"""

from __future__ import annotations

import contextlib
import json
import os
import struct
import sys
import threading
import time
from bisect import bisect_right
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QKeySequence, QPainter, QPixmap, QPolygonF
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

sys.path.append(str(Path(__file__).resolve().parent))  # TuneLink starts Python without it

from find import Place, Trouble, Video, YouTube
from stream import Stream

HEIGHTS = {"1080": "1080p, sharp", "720": "720p", "480": "480p, for slow internet"}
KEPT_SHIFTS = 300
READING_SECONDS = 5  # after scrolling by hand, before the lyrics follow the video again
SKIP_MS = 10_000
HUSH_SECONDS = 2.0
SIDE = 340
STYLE = """
* { color: #F3F4F8; font-size: 14px; }
QWidget#window, QWidget#words { background: #12141C; }
QWidget#screen { background: #000000; }
QLabel#title { font-size: 18px; font-weight: 600; }
QLabel#name { font-size: 16px; font-weight: 600; }
QLabel#state { font-size: 17px; }
QLabel#muted { color: #A3A9BC; }
QLabel#line { color: #A3A9BC; font-size: 17px; font-weight: 600; }
QLabel#now { color: #F3F4F8; font-size: 17px; font-weight: 600; }
QPushButton { background: #1B1E29; border: 1px solid #2F3446; border-radius: 8px; padding: 7px 14px; }
QPushButton:hover, QPushButton:focus { background: #262A38; border-color: #8EA2FF; }
QPushButton:checked { border-color: #8EA2FF; }
QPushButton:disabled { color: #6B7186; }
QSlider::groove:horizontal { height: 4px; background: #2F3446; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #8EA2FF; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; margin: -5px 0; border-radius: 7px; background: #F3F4F8; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #2F3446; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {
  background: transparent; height: 0; }
"""
Status = QMediaPlayer.MediaStatus


def tell(t: str, **fields) -> None:
    try:
        sys.stdout.write(json.dumps({"t": t, **fields}) + "\n")
        sys.stdout.flush()
    except OSError:
        os._exit(0)  # TuneLink is gone


def listen(give: Callable[[bytes, bytes], None]) -> None:
    """Messages from TuneLink. When they end, so does this program, whatever it is doing."""
    source = sys.stdin.buffer
    while True:
        head = source.read(5)
        if len(head) < 5:
            os._exit(0)
        give(head[:1], source.read(struct.unpack("<I", head[1:])[0]))


def clock(ms: int) -> str:
    return f"{ms // 60_000}:{ms // 1000 % 60:02}"


def label(name: str = "", wraps: bool = True) -> QLabel:
    made = QLabel()
    made.setObjectName(name)
    made.setTextFormat(Qt.TextFormat.PlainText)  # it comes from the internet
    made.setWordWrap(wraps)
    return made


class Screen(QObject):
    """Plays one video. Going to another place in it starts a new stream from there."""

    changed = Signal()
    ready = Signal()  # it is about to start
    ended = Signal()
    broke = Signal(bool)  # whether YouTube refused

    def __init__(self) -> None:
        super().__init__()
        self.widget = QVideoWidget()
        self.out = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self.out)
        self._player.setVideoOutput(self.widget)
        self._player.mediaStatusChanged.connect(self._status)
        self._player.playbackStateChanged.connect(lambda _: self.changed.emit())
        self._place: Place | None = None
        self._stream: Stream | None = None
        self._from = 0
        self._wants = False  # to play as soon as it can
        self.over = False

    @property
    def is_here(self) -> bool:
        return self._place is not None

    @property
    def playing(self) -> bool:
        return self._wants and not self.over

    @property
    def length(self) -> int:
        return self._place.ms if self._place else 0

    def position(self) -> int:
        return self._from + self._player.position()

    def play(self, place: Place) -> None:
        self.clear()
        self._place = place
        self._begin(0)

    def _begin(self, ms: int, play: bool = True) -> None:
        self._end()
        self._from, self._wants, self.over = ms, play, False
        self._stream = stream = Stream(self._place.urls, self._place.headers, ms, self)
        stream.began.connect(lambda at: self._began(stream, at))
        stream.failed.connect(lambda refused: self._failed(stream, refused))
        self._player.setSourceDevice(stream, QUrl("video.mkv"))
        self._player.play() if play else self._player.pause()
        self.changed.emit()

    def _began(self, stream: Stream, at: int) -> None:
        if stream is self._stream and self._from:
            self._from = at

    def _failed(self, stream: Stream, refused: bool) -> None:
        if stream is self._stream:
            self.clear()
            self.broke.emit(refused)

    def _status(self, status: QMediaPlayer.MediaStatus) -> None:
        # Stopping one comes back to this status too.
        if status == Status.LoadedMedia and self._wants and self._stream:
            self.ready.emit()
        elif status == Status.EndOfMedia and self._stream:
            self.over = True
            self.ended.emit()
            self.changed.emit()
        elif status == Status.InvalidMedia and self._stream:
            # A stream that failed says why itself, a moment later.
            stream = self._stream
            QTimer.singleShot(500, self, lambda: self._failed(stream, False))

    def toggle(self) -> None:
        self.pause() if self.playing else self.resume()

    def pause(self) -> None:
        if self._place and self.playing:
            self._wants = False
            self._player.pause()
            self.changed.emit()

    def resume(self) -> None:
        if self._place is None:
            return
        if self.over:
            self._begin(0)
            return
        self._wants = True
        self.ready.emit()
        self._player.play()
        self.changed.emit()

    def seek(self, ms: int) -> None:
        if self._place:
            # Not quite to the end, where nothing would be left to show.
            self._begin(max(0, min(ms, self.length - 2000)), self.playing or self.over)

    def _end(self) -> None:
        if self._stream:
            stream, self._stream = self._stream, None
            stream.end()  # first, or the player would wait for a piece that is on its way
            self._player.stop()
            self._player.setSource(QUrl())
            stream.deleteLater()

    def clear(self) -> None:
        self._end()
        self._place, self._from, self._wants, self.over = None, 0, False, False
        self.changed.emit()


class Line(QLabel):
    pressed = Signal(int)

    def __init__(self, ms: int | None, words: str):
        super().__init__(words or ("♪" if ms is not None else ""))
        self.setObjectName("line")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self._ms = ms
        if ms is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_now(self, now: bool) -> None:
        self.setObjectName("now" if now else "line")
        self.style().unpolish(self)
        self.style().polish(self)

    def mouseReleaseEvent(self, _event) -> None:
        if self._ms is not None:
            self.pressed.emit(self._ms)


class Lyrics(QWidget):
    """The words, which follow the video. A video often starts sooner or later than the song, so a press
    on the line that is being sung puts them right."""

    sung_now = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("words")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedWidth(SIDE)
        self._title, self.hint = label("title"), label("muted")
        self._title.setText("Lyrics")
        self.hint.setText("Too early or too late? Press the line that is being sung right now.")
        self.area = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        self.area.setStyleSheet("QScrollArea { background: transparent; }")
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.verticalScrollBar().sliderMoved.connect(self._by_hand)
        self.area.viewport().installEventFilter(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 8, 8)
        for part in (self._title, self.hint, self.area):
            layout.addWidget(part)
        self._shown: object = None
        self.lines: list[Line] = []
        self._times: list[int] = []
        self._now = -1
        self._scrolled = 0.0
        self.show_words(None, "")

    def show_words(self, lyrics: dict | None, message: str) -> None:
        if (lyrics, message) == self._shown:
            return
        self._shown = (lyrics, message)
        self.lines, self._times, self._now, self._scrolled = [], [], -1, 0.0
        inside = QWidget(objectName="words")
        layout = QVBoxLayout(inside)
        layout.setContentsMargins(0, 8, 12, 24)
        timed = bool(lyrics and lyrics["timed"])
        layout.setSpacing(10 if timed else 2)
        for ms, words in lyrics["lines"] if lyrics else ():
            line = Line(ms if timed else None, words)
            line.pressed.connect(self._pressed)
            self.lines.append(line)
            layout.addWidget(line)
        if timed:
            self._times = [ms for ms, _ in lyrics["lines"]]
        source = lyrics["source"] if lyrics else ""
        if note := message or (source and f"Lyrics from {source}"):
            below = label("muted")
            below.setText(note)
            layout.addWidget(below)
        layout.addStretch(1)
        self.area.setWidget(inside)
        self.hint.setVisible(timed)

    def follow(self, ms: int) -> None:
        now = bisect_right(self._times, ms) - 1
        if now != self._now:
            for n in (self._now, now):
                if 0 <= n < len(self.lines):
                    self.lines[n].set_now(n == now)
            self._now = now
            self._centre()

    def _centre(self) -> None:
        if self._now >= 0 and time.monotonic() - self._scrolled > READING_SECONDS:
            line = self.lines[self._now]
            middle = line.y() + (line.height() - self.area.viewport().height()) // 2
            self.area.verticalScrollBar().setValue(max(0, middle))

    def _pressed(self, ms: int) -> None:
        self._scrolled = 0.0
        self.sung_now.emit(ms)

    def _by_hand(self, *_) -> None:
        self._scrolled = time.monotonic()

    def eventFilter(self, _watched, event) -> bool:
        if event.type() == event.Type.Wheel:
            self._by_hand()
        return False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._centre()


class Slider(QSlider):
    """Jumps to where it is pressed."""

    def __init__(self, name: str):
        super().__init__(Qt.Orientation.Horizontal)
        self.setAccessibleName(name)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the arrow keys move in the video

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            share = (event.position().x() - 7) / max(1, self.width() - 14)
            span = self.maximum() - self.minimum()
            self.setValue(self.minimum() + round(span * min(1, max(0, share))))
        super().mousePressEvent(event)


class Window(QWidget):
    closed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle("Music videos")
        self.setStyleSheet(STYLE)
        self.setMinimumSize(700, 420)
        self.screen_ = Screen()
        self.screen_.widget.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        self.state = label("state")
        self.state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state.setContentsMargins(40, 0, 40, 0)
        dark = QWidget(objectName="screen")
        QVBoxLayout(dark).addWidget(self.state)
        self.middle = QStackedWidget()
        self.middle.addWidget(dark)
        self.middle.addWidget(self.screen_.widget)
        self.lyrics = Lyrics()

        self.name, self.what = label("name", False), label("muted", False)
        for words in (self.name, self.what):  # long ones don't push the buttons away
            words.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.play = QPushButton("Pause")
        self.other = QPushButton("Another video")
        self.words = QPushButton("Lyrics", checkable=True, checked=True)
        self.full = QPushButton("Full screen")
        self.time, self.volume = Slider("Place in the video"), Slider("Volume")
        self.volume.setRange(0, 100)
        self.volume.setFixedWidth(110)
        self.at = label("muted", False)
        for b in (self.play, self.other, self.words, self.full):
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)

        along = QHBoxLayout()
        along.setSpacing(12)
        along.addWidget(self.time, 1)
        along.addWidget(self.at)
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addWidget(self.name)
        names.addWidget(self.what)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.play)
        row.addLayout(names, 1)
        for part in (self.other, self.words, self.full, self.volume):
            row.addWidget(part)
        self.bar = QWidget()
        under = QVBoxLayout(self.bar)
        under.setContentsMargins(16, 8, 16, 12)
        under.setSpacing(8)
        under.addLayout(along)
        under.addLayout(row)
        top = QHBoxLayout()
        top.setSpacing(0)
        top.addWidget(self.middle, 1)
        top.addWidget(self.lyrics)
        whole = QVBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addLayout(top, 1)
        whole.addWidget(self.bar)
        self.resize(1200, 660)
        self.full.clicked.connect(self.toggle_full)

    def show_state(self, text: str) -> None:
        """Words in place of the picture, or the picture if there are none."""
        self.state.setText(text)
        self.middle.setCurrentIndex(0 if text else 1)

    def toggle_full(self) -> None:
        full = not self.isFullScreen()
        self.bar.setVisible(not full)
        self.showFullScreen() if full else self.showNormal()

    def mouseDoubleClickEvent(self, event) -> None:
        if self.middle.geometry().contains(event.position().toPoint()):
            self.toggle_full()

    def keyPressEvent(self, event) -> None:
        key, screen = event.key(), self.screen_
        if key == Qt.Key.Key_Space:
            self.play.click()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            screen.seek(screen.position() + (SKIP_MS if key == Qt.Key.Key_Right else -SKIP_MS))
        elif key in (Qt.Key.Key_F, Qt.Key.Key_F11) or (
            key == Qt.Key.Key_Escape and self.isFullScreen()
        ):
            self.toggle_full()
        elif event.matches(QKeySequence.StandardKey.Close):
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        if self.isFullScreen():
            self.toggle_full()
        super().closeEvent(event)
        self.closed.emit()


class Show(QObject):
    heard = Signal(object)
    _done = Signal(object, object)  # a job's number, and what came of it

    def __init__(self, youtube: Callable[[str], YouTube] = YouTube) -> None:
        super().__init__()
        self._make_youtube = youtube
        self.youtube: YouTube | None = None
        self.settings: dict = {}
        self.window: Window | None = None
        self.song: dict = {"id": ""}
        self.videos: list[Video] = []
        self.video: Video | None = None
        self.state = ""  # in place of the picture
        self._job = threading.Event()  # set when nobody wants its answer any more
        self._hushed = -HUSH_SECONDS  # when TuneLink was told to pause
        self.heard.connect(self.take, Qt.ConnectionType.QueuedConnection)
        self._done.connect(self._came, Qt.ConnectionType.QueuedConnection)
        self._tick = QTimer(self, interval=200)
        self._tick.timeout.connect(self.tick)

    # --- what TuneLink says -------------------------------------------------------------

    def give(self, kind: bytes, raw: bytes) -> None:
        """On the reading thread."""
        if kind == b"J":
            self.heard.emit(json.loads(raw))

    def take(self, m: dict) -> None:
        t, id = m["t"], m.get("id")
        if t == "hello":
            kept, volume = m["settings"], m["settings"].get("volume")
            shifts = kept.get("shifts")
            self.settings = {
                "height": kept["height"] if kept.get("height") in HEIGHTS else "1080",
                "go_on": kept.get("go_on") is not False,
                "volume": volume if type(volume) is int else 80,
                "shifts": shifts if isinstance(shifts, dict) else {},
            }
            self.youtube = self._make_youtube(m.get("components") or "")
            self.show_panel()
        elif t == "song":
            self.take_song({k: v for k, v in m.items() if k != "t"})
        elif t == "press" and id == "open":
            self.open()
        elif t == "set" and id in ("height", "go_on"):
            self.settings[id] = m["value"]
            tell("save", settings=self.settings)

    def take_song(self, song: dict) -> None:
        new = song["id"] != self.song["id"]
        self.song = song
        if self.window is None or not self.window.isVisible():
            return
        if new:
            self.find()
        elif song.get("playing") and self.window.screen_.playing:
            if time.monotonic() - self._hushed < HUSH_SECONDS:
                tell("pause")  # the song came just as the video began
            else:
                self.window.screen_.pause()  # the person went back to the song
        self.show_words()

    def show_panel(self) -> None:
        tell("panel", items=[
            {"kind": "button", "id": "open", "text": "Open the video window"},
            {"kind": "text", "id": "how", "text": "While that window is open, the video of each song "
             "you play starts there with its own sound, and the song pauses. Close the window to go "
             "back to only music."},
            {"kind": "switch", "id": "go_on", "text": "Go on with the next song when a video ends",
             "value": self.settings["go_on"]},
            {"kind": "choice", "id": "height", "text": "Picture", "value": self.settings["height"],
             "options": [[k, v] for k, v in HEIGHTS.items()]},
        ])  # fmt: skip

    # --- the window ---------------------------------------------------------------------

    def open(self) -> None:
        if self.window is None:
            self.window = w = Window()
            w.volume.setValue(self.settings["volume"])
            w.closed.connect(self.close)
            w.play.clicked.connect(self.toggle)
            w.other.clicked.connect(self.another)
            w.words.toggled.connect(w.lyrics.setVisible)
            w.volume.valueChanged.connect(self.set_volume)
            w.time.sliderReleased.connect(lambda: w.screen_.seek(w.time.value()))
            w.lyrics.sung_now.connect(self.sung_now)
            w.screen_.changed.connect(self.show_controls)
            w.screen_.ready.connect(self.hush)
            w.screen_.ended.connect(self.ended)
            w.screen_.broke.connect(self.broke)
            self.set_volume(self.settings["volume"])
        was = self.window.isVisible()
        self.window.showNormal() if self.window.isMinimized() else self.window.show()
        self.window.raise_()
        self.window.activateWindow()
        if not was:
            self._tick.start()
            self.find()
            self.show_words()

    def close(self) -> None:
        self._tick.stop()
        self.drop()
        tell("save", settings=self.settings)

    def drop(self) -> None:
        self._job.set()
        self.videos, self.video = [], None
        self.window.screen_.clear()
        keep_awake(False)

    def set_volume(self, value: int) -> None:
        self.settings["volume"] = value
        # The ear hears loudness in steps of a factor, not in equal ones.
        self.window.screen_.out.setVolume((value / 100) ** 2)

    # --- finding the video --------------------------------------------------------------

    def _run(self, work: Callable[[threading.Event], object]) -> None:
        self._job.set()
        self._job = job = threading.Event()

        def run() -> None:
            try:
                found = work(job)
            except Trouble as e:
                found = e
            except Exception as e:  # noqa: BLE001 - YouTube changed something
                print(f"{type(e).__name__}", file=sys.stderr, flush=True)
                found = Trouble("Something went wrong with this video. Please try again.")
            self._done.emit(job, found)

        threading.Thread(target=run, daemon=True).start()

    def find(self) -> None:
        self.drop()
        song = self.song
        if not song["id"]:
            self.say("Play a song in TuneLink, and its video starts here.")
            return
        self.say("Looking for the video…")
        self._run(lambda _: self.youtube.videos(song["title"], song["artists"], song["ms"]))

    def get(self, video: Video) -> None:
        self.window.screen_.clear()
        self.video = video
        self.say("Loading the video…")
        height = int(self.settings["height"])
        self._run(lambda job: self.youtube.place(video, height, job))

    def _came(self, job: threading.Event, found: object) -> None:
        if job is not self._job or job.is_set():
            return
        if isinstance(found, Place):
            self.window.screen_.play(found)
        elif isinstance(found, Trouble):
            self.say(str(found))
        elif found:
            self.videos = found
            self.get(found[0])
        else:
            self.say("This song has no music video on YouTube Music, so the song plays on.")

    def another(self) -> None:
        if len(self.videos) > 1 and self.video in self.videos:
            self.get(self.videos[(self.videos.index(self.video) + 1) % len(self.videos)])

    # --- playing ------------------------------------------------------------------------

    def hush(self) -> None:
        if self.state:
            self.say("")
        self._hushed = time.monotonic()
        tell("pause")
        keep_awake(True)

    def toggle(self) -> None:
        if self.window.screen_.is_here:
            self.window.screen_.toggle()
        elif self.song["id"]:
            self.get(self.video) if self.video else self.find()

    def ended(self) -> None:
        keep_awake(False)
        if self.settings["go_on"]:
            tell("next")

    def broke(self, refused: bool) -> None:
        keep_awake(False)
        self.say(
            "YouTube doesn't hand out this video any more. Press Play to try again."
            if refused
            else "The video broke off. Check your internet, then press Play to try again."
        )

    def shift(self) -> int:
        value = self.settings["shifts"].get(self.video.id) if self.video else 0
        return value if type(value) is int else 0

    def sung_now(self, ms: int) -> None:
        screen = self.window.screen_
        if self.video and screen.is_here:
            shifts = self.settings["shifts"]
            shifts.pop(self.video.id, None)
            shifts[self.video.id] = screen.position() - ms
            for old in list(shifts)[:-KEPT_SHIFTS]:
                del shifts[old]
            tell("save", settings=self.settings)
            self.tick()

    # --- what is shown ------------------------------------------------------------------

    def say(self, text: str) -> None:
        self.state = text
        self.window.show_state(text)
        self.show_controls()

    def show_words(self) -> None:
        song, message = self.song, ""
        if song["id"] and not song["lyrics"]:
            message = "Looking for the lyrics…" if song["looking"] else "No lyrics for this song."
        self.window.lyrics.show_words(song.get("lyrics"), message)

    def show_controls(self) -> None:
        w, song = self.window, self.song
        screen = w.screen_
        by = ", ".join(song.get("artists") or [])
        w.name.setText(song.get("title") or "Music videos")
        w.what.setText(self.video.title if self.video else by)
        w.what.setToolTip(w.what.text())
        w.setWindowTitle(" · ".join(p for p in (song.get("title"), by) if p) or "Music videos")
        w.play.setText("Pause" if screen.playing else "Play")
        w.play.setEnabled(screen.is_here or bool(song["id"] and "…" not in self.state))
        w.other.setVisible(len(self.videos) > 1)
        w.time.setEnabled(screen.is_here)
        self.tick()

    def tick(self) -> None:
        w = self.window
        ms, length = w.screen_.position(), w.screen_.length
        if not w.screen_.is_here:
            ms = 0
        if w.time.maximum() != length:
            w.time.setRange(0, length)
        if not w.time.isSliderDown():
            w.time.setValue(min(ms, length))
        w.at.setText(f"{clock(min(ms, length))} / {clock(length)}")
        if w.screen_.is_here:
            w.lyrics.follow(ms - self.shift())


def keep_awake(on: bool) -> None:
    """Windows would switch the display off while nobody touches the mouse."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000002 if on else 0x80000000)


def icon() -> QIcon:
    picture = QPixmap(64, 64)
    picture.fill(Qt.GlobalColor.transparent)
    p = QPainter(picture)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#8EA2FF"))
    p.drawRoundedRect(QRectF(3, 9, 58, 46), 10, 10)
    p.setBrush(QColor("#0B0D13"))
    p.drawPolygon(QPolygonF([QPointF(25, 21), QPointF(25, 43), QPointF(45, 32)]))
    p.end()
    return QIcon(picture)


if __name__ == "__main__":
    if sys.platform == "win32":  # else the taskbar shows it as Python
        import ctypes

        with contextlib.suppress(OSError, AttributeError):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TuneLink.MusicVideos")
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    QGuiApplication.setWindowIcon(icon())
    show = Show()
    threading.Thread(target=listen, args=(show.give,), daemon=True).start()
    sys.exit(app.exec())
