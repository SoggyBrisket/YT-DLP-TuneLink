"""The large cover, or a video in its place that a plugin gives for the song.

The song is what sounds. The video has no sound and follows the song: it waits when the song does,
and goes where the song goes. The cover is there until the first picture of the video has come, and
comes back whenever there is none for this moment. If more than one plugin gives a video, the last
one given is shown, and another stands in when that one fails or has nothing for this moment.
"""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from tunelink.plugins.host import CoverVideo

from .cards import Picture
from .controller import Controller
from .icons import IconButton
from .video import Video, keep_screen_on

log = logging.getLogger(__name__)

TURN_MS = 200
CLOSE_MS = 60  # nobody sees that lips are so much off
FAR_MS = 800  # more than that isn't caught up by playing faster, but by a jump
REST = 3.0  # seconds between two jumps, as one takes time over the internet
SKIP_MS = 10_000
GIVE_UP = 15.0  # seconds without a picture, before another video takes the place
SMALLEST, LARGEST = 180, 460  # of the cover, which is square
_State, _Status = QMediaPlayer.PlaybackState, QMediaPlayer.MediaStatus


class Cover(QWidget):
    changed = Signal()  # between cover and video, or what stands under them

    def __init__(self, app: Controller):
        super().__init__()
        self._app, self._desk, self._song = app, app.plugins, app.player
        self.picture = Picture(app.art, 360, radius=14)
        self.video = Video()
        self.video.setMinimumSize(0, 0)
        self.video.hide()
        self.large = IconButton("expand", "Full screen", 34)
        self.large.clicked.connect(self._switch_full_screen)
        self.video.double_pressed.connect(self._switch_full_screen)
        self.video.key.connect(self._key)
        self._line = QWidget()  # what a plugin says under the cover
        row = QHBoxLayout(self._line)
        row.setContentsMargins(0, 0, 0, 0)
        self.line, self.again = QLabel(), QPushButton()
        self.line.setTextFormat(Qt.TextFormat.PlainText)
        self.line.setWordWrap(True)
        self.line.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.line, 1)
        row.addWidget(self.again)
        self.again.clicked.connect(self._press_again)
        self._line.hide()
        self._said = None  # the Under that is shown
        self._room = QSize(360, 360)
        self._shape = 16 / 9
        self._under = QWidget()  # as wide as the video
        self._under.hide()
        under = QHBoxLayout(self._under)
        under.setContentsMargins(0, 0, 0, 0)
        self._question = QWidget()  # what the plugin asks about its video
        row = QHBoxLayout(self._question)
        row.setContentsMargins(0, 0, 0, 0)
        self.asked = QLabel()
        self.asked.setTextFormat(Qt.TextFormat.PlainText)
        self.yes, self.maybe, self.no = (QPushButton(t) for t in ("Yes", "Maybe", "No"))
        for part in (self.asked, self.yes, self.maybe, self.no):
            row.addWidget(part)
        self.yes.clicked.connect(lambda: self._answer("yes"))
        self.maybe.clicked.connect(lambda: self._answer("maybe"))
        self.no.clicked.connect(lambda: self._answer("no"))
        self._question.hide()
        under.addWidget(self._question)
        under.addStretch(1)
        under.addWidget(self.large)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.picture, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.video, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._under, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._line, 0, Qt.AlignmentFlag.AlignHCenter)

        self._player = QMediaPlayer(self)  # without an audio output, so it is silent
        self._player.setVideoOutput(self.video)
        self._player.errorOccurred.connect(self._failed)
        self.video.videoSink().videoFrameChanged.connect(self._came)
        self._now: CoverVideo | None = None
        self._has_frame = self._awake = False
        self._jumped = 0.0  # when
        self._late = 0  # ms that a jump takes until its picture is there
        self._awaits: float | None = None  # since when, after a jump
        self._seen = 0.0  # when the last picture came, or when none was wanted
        self._bad: set[str] = set()  # addresses of videos that failed
        self._lengths: dict[str, int] = {}  # of the videos that were loaded, in ms
        self._answered: set[str] = set()  # addresses of videos whose question was answered
        self._timer = QTimer(self, interval=TURN_MS)
        self._timer.timeout.connect(self._turn)
        self._desk.cover_changed.connect(self.refresh)
        self._song.changed.connect(self.refresh)

    # --- which one ------------------------------------------------------------------

    def refresh(self) -> None:
        self._say()
        video = self._pick() if self.isVisible() or self.video.isFullScreen() else None
        if video != self._now:
            self._seen = time.monotonic()
            self._now, self._has_frame, self._awaits = video, False, None
            self._player.setPlaybackRate(1.0)
            self._player.setSource(QUrl(video.url) if video else QUrl())
            self._timer.start() if video else self._timer.stop()
            if video:
                self._player.pause()
        self._ask()
        self._turn()

    def _ask(self) -> None:
        video = self._now
        wanted = bool(video and video.ask and video.url not in self._answered)
        if wanted:
            self.asked.setText(video.ask)
        self._question.setVisible(wanted)

    def _answer(self, said: str) -> None:
        if self._now is None:
            return
        self._answered.add(self._now.url)
        self._desk.answer_cover(self._now, said)
        self._ask()

    def _say(self) -> None:
        said = self._desk.under
        if said == self._said:
            return
        self._said = said
        if said:
            self.line.setText(said.text)
            self.again.setText(said.button)
            self.again.setVisible(bool(said.button))
        self._line.setVisible(said is not None)
        self._fit()
        self.changed.emit()

    def _press_again(self) -> None:
        if self._said and not self.again.isHidden():
            self.again.setVisible(False)  # one press, one try
            self._desk.press_under(self._said)

    def _pick(self) -> CoverVideo | None:
        """The first video that works and has something for this moment. If none has, the first
        that works, which then waits for its time."""
        good = [v for v in self._desk.covers if v.url not in self._bad]
        return next((v for v in good if self._has_now(v)), good[0] if good else None)

    def _has_now(self, video: CoverVideo) -> bool:
        place = video.at(self._song.position())
        length = self._lengths.get(video.url)
        return place >= 0 and (not length or place < length - TURN_MS)

    def _failed(self, _, text: str) -> None:
        log.info("the video in place of the cover ended: %s", text)
        self._drop()

    def _drop(self) -> None:
        """The one that is loaded won't do. Another takes its place, or the cover comes back."""
        if self._now is None:
            return
        self._bad.add(self._now.url)
        self._desk.cover_failed(self._now)
        self._has_frame = False
        self._show(False)
        QTimer.singleShot(0, self.refresh)  # not while the player is still reporting

    def _came(self, frame: QVideoFrame) -> None:
        if not frame.isValid() or self._now is None:
            return
        self._has_frame = True
        self._seen = time.monotonic()
        if self._awaits is not None:
            took = round((time.monotonic() - self._awaits) * 1000)
            self._late, self._awaits = min(took, 3000), None
        size = frame.size()
        if size.height() and abs(size.width() / size.height() - self._shape) > 0.01:
            self._shape = min(3.0, max(0.4, size.width() / size.height()))
            self._fit()
            self.changed.emit()

    # --- following the song ---------------------------------------------------------

    def _turn(self) -> None:
        if self._now is None:
            self._show(False)
            return
        if self._pick() != self._now:
            self.refresh()
            return
        now = time.monotonic()
        if not self._song.playing or self._song.stalled:
            self._seen = now
        elif now - self._seen > GIVE_UP and len(self._desk.covers) > len(self._bad) + 1:
            self._drop()  # only if there is another to show: a slow one is better than none
            return
        if self._player.mediaStatus() in (_Status.NoMedia, _Status.LoadingMedia):
            return
        song, player = self._song, self._player
        length = player.duration()
        if length > 0:
            self._lengths[self._now.url] = length
        place = self._now.at(song.position())
        if not 0 <= place < (length or place + 1) - TURN_MS:
            player.pause()
            self._show(False)
            self._seen = time.monotonic()
            return
        plays = song.playing and not song.stalled
        behind = place - player.position()
        if abs(behind) > FAR_MS or (not plays and abs(behind) > 2 * CLOSE_MS):
            if now - self._jumped > (REST if plays else 0.5):
                self._jumped = self._awaits = now
                player.setPlaybackRate(1.0)
                player.setPosition(place + (self._late if plays else 0))
        elif plays and self._awaits is None:
            rate = 1.0
            if abs(behind) > CLOSE_MS or (player.playbackRate() != 1 and abs(behind) > 20):
                rate = 1 + max(-0.25, min(0.25, behind / 1000))
            if abs(rate - player.playbackRate()) > 0.01:
                player.setPlaybackRate(rate)
        if plays != (player.playbackState() == _State.PlayingState):
            player.play() if plays else player.pause()
        if self._has_frame and abs(behind) <= FAR_MS:
            self._show(True)

    def _show(self, video: bool) -> None:
        """The video, or the cover."""
        if not video and self.video.isFullScreen():
            self.video.setFullScreen(False)
        if self._awake != (awake := video and self._song.playing):
            self._awake = awake
            keep_screen_on(awake)
        if video == self.video.isHidden():
            self.picture.setVisible(not video)
            self.video.setVisible(video)
            self._under.setVisible(video)
            self.changed.emit()

    @property
    def shows_video(self) -> bool:
        return not self.video.isHidden()

    @property
    def shape(self) -> float:
        """The video's width by its height."""
        return self._shape

    @property
    def rows(self) -> int:
        """The height of what stands under the video."""
        return self.large.sizeHint().height() + (0 if self._line.isHidden() else 48)

    # --- its size -------------------------------------------------------------------

    def set_room(self, width: int, height: int) -> None:
        self._room = QSize(width, height)
        self._fit()

    def _fit(self) -> None:
        line = 0 if self._line.isHidden() else 48  # two lines of text, or the button
        side = max(SMALLEST, min(LARGEST, self._room.height() - line, self._room.width()))
        self.picture.setFixedSize(side, side)
        self._line.setFixedWidth(max(SMALLEST, min(LARGEST, self._room.width())))
        height = max(SMALLEST // 2, self._room.height() - self.rows)
        width = max(SMALLEST, min(self._room.width(), round(height * self._shape)))
        self._under.setFixedWidth(width)
        if not self.video.isFullScreen():
            self.video.setFixedSize(width, round(width / self._shape))

    # --- full screen ----------------------------------------------------------------

    def _switch_full_screen(self) -> None:
        full = not self.video.isFullScreen()
        if full:
            self.video.setMaximumSize(16_777_215, 16_777_215)
            self.video.setMinimumSize(0, 0)
        self.video.setFullScreen(full)
        if full:
            self.video.activateWindow()
            self.video.setFocus()
        else:
            self._fit()

    def _key(self, event) -> None:
        key, song = event.key(), self._song
        if key in (Qt.Key.Key_Space, Qt.Key.Key_K):
            song.toggle()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            by = SKIP_MS if key == Qt.Key.Key_Right else -SKIP_MS
            song.seek(max(0, min(song.position() + by, song.length())))
        elif key in (Qt.Key.Key_F, Qt.Key.Key_F11) or (
            self.video.isFullScreen() and event.matches(QKeySequence.StandardKey.Cancel)
        ):
            self._switch_full_screen()

    # --- on the screen or not ---------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._desk.set_large(True)
        self.refresh()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if not self.video.isFullScreen():
            self._desk.set_large(False)
            self._bad.clear()  # tried again the next time
            self.refresh()
