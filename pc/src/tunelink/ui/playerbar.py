"""The player: the bar along the bottom, the queue beside the page, and the large view."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QBoxLayout,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from tunelink.core.model import Track

from .art import Art, track_picture
from .cards import Picture, label, role
from .controller import Controller
from .cover import Cover
from .icons import IconButton
from .lyrics import LyricsView
from .player import Repeat
from .theme import look, plain
from .tracklist import clock_text

BAR_HEIGHT = 88


class Elided(QLabel):
    """One line that ends in … instead of pushing its neighbours away."""

    clicked = Signal()

    def __init__(self, size: int = 14, weight: int = 400, muted: bool = False):
        super().__init__()
        font = self.font()
        font.setPixelSize(size)
        font.setWeight(QFont.Weight(weight))
        self._font, self._muted = font, muted
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(QFontMetrics(font).height() + 2)
        look.changed.connect(self.update)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(plain(text))
        self.setAccessibleName(text)

    def mouseReleaseEvent(self, event) -> None:
        self.clicked.emit()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setFont(self._font)
        p.setPen(QColor(look.theme.muted if self._muted else look.theme.text))
        text = self.text().replace("\n", " ")
        text = QFontMetrics(self._font).elidedText(text, Qt.TextElideMode.ElideRight, self.width())
        flags = self.alignment() | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine
        p.drawText(self.rect(), flags, text)


class LineSlider(QSlider):
    """A thin line that jumps to where it is clicked."""

    shows_knob = False  # else only under the mouse

    def __init__(self, name: str):
        super().__init__(Qt.Orientation.Horizontal)
        self.setAccessibleName(name)
        self.setFixedHeight(20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        look.changed.connect(self.update)

    def _value_at(self, x: float) -> int:
        return QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), round(x) - 6, max(1, self.width() - 12)
        )

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self.maximum():
            return
        self.setSliderDown(True)
        self.setSliderPosition(self._value_at(event.position().x()))

    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown():
            self.setSliderPosition(self._value_at(event.position().x()))

    def mouseReleaseEvent(self, event) -> None:
        self.setSliderDown(False)

    def enterEvent(self, event) -> None:
        self.update()

    def leaveEvent(self, event) -> None:
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(120, 20)

    def paintEvent(self, event) -> None:
        t = look.theme
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        middle, length = self.height() / 2, self.width() - 12
        span = max(1, self.maximum() - self.minimum())
        at = 6 + length * (option.sliderPosition - self.minimum()) / span
        p.setBrush(QColor(t.line))
        p.drawRoundedRect(QRectF(6, middle - 2, length, 4), 2, 2)
        if not self.maximum():
            return
        p.setBrush(QColor(t.accent if self.isEnabled() else t.muted))
        p.drawRoundedRect(QRectF(6, middle - 2, at - 6, 4), 2, 2)
        if self.shows_knob or self.underMouse() or self.isSliderDown() or self.hasFocus():
            p.setBrush(QColor(t.text))
            p.drawEllipse(QRectF(at - 6, middle - 6, 12, 12))


class PlayerBar(QFrame):
    queue_wanted = Signal(bool)

    def __init__(self, app: Controller):
        super().__init__()
        self.setObjectName("playerBar")
        self.setFixedHeight(BAR_HEIGHT)
        self._app = app
        player = app.player

        self.picture = Picture(app.art, 56, radius=6)
        self.title = Elided(14, 600)
        self.artist = Elided(12, muted=True)
        for part in (self.title, self.picture):
            part.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title.clicked.connect(self._open_large)
        self.picture.mouseReleaseEvent = lambda _: self._open_large()
        words = QVBoxLayout()
        words.setSpacing(1)
        words.addStretch(1)
        words.addWidget(self.title)
        words.addWidget(self.artist)
        words.addStretch(1)
        self.like = IconButton("like", "Like", 34)
        self.dislike = IconButton("dislike", "Dislike", 34)
        self.score = label("", "small")
        self.score.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.score.setFixedWidth(32)
        self.score.setToolTip("Score, from −100 to 100")
        self.like.clicked.connect(lambda: self._vote(True))
        self.dislike.clicked.connect(lambda: self._vote(False))
        self.save = QPushButton("Save")
        role(self.save, "save")
        self.save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save.clicked.connect(self._save)
        left = QWidget()
        row = QHBoxLayout(left)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.picture)
        row.addSpacing(8)
        row.addLayout(words, 1)
        for w in (self.save, self.like, self.score, self.dislike):
            row.addWidget(w)

        self.shuffle = IconButton("shuffle", "Smart shuffle")
        self.shuffle.setCheckable(True)
        self.shuffle.clicked.connect(player.set_shuffling)
        self.previous = IconButton("previous", "Previous")
        self.previous.clicked.connect(player.previous)
        self.play = IconButton("play", "Play", 42).set_filled()
        self.play.clicked.connect(player.toggle)
        self.next = IconButton("next", "Next")
        self.next.clicked.connect(player.next)
        self.repeat = IconButton("repeat", Repeat.OFF.value)
        self.repeat.setCheckable(True)
        self.repeat.clicked.connect(player.cycle_repeat)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        for w in (self.shuffle, self.previous, self.play, self.next, self.repeat):
            buttons.addWidget(w)
        buttons.addStretch(1)
        self.seek = LineSlider("Position in the song")
        self.seek.setMaximum(0)
        self.seek.setSingleStep(5000)
        self.seek.setPageStep(30_000)
        self.seek.sliderReleased.connect(lambda: player.seek(self.seek.value()))
        self.seek.sliderMoved.connect(lambda ms: self.elapsed.setText(clock_text(ms) or "0:00"))
        self.seek.actionTriggered.connect(
            lambda _: None if self.seek.isSliderDown() else player.seek(self.seek.sliderPosition())
        )
        self.elapsed, self.length = label("", "small"), label("", "small")
        self.elapsed.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for w in (self.elapsed, self.length):
            w.setFixedWidth(52)
        line = QHBoxLayout()
        line.setSpacing(4)
        line.addWidget(self.elapsed)
        line.addWidget(self.seek, 1)
        line.addWidget(self.length)
        centre = QWidget()
        stack = QVBoxLayout(centre)
        stack.setContentsMargins(0, 6, 0, 4)
        stack.setSpacing(0)
        stack.addLayout(buttons)
        stack.addLayout(line)

        self.lyrics = IconButton("lyrics", "Lyrics")
        self.lyrics.clicked.connect(self._open_lyrics)
        self.queue = IconButton("queue", "Queue")
        self.queue.setCheckable(True)
        self.queue.toggled.connect(self.queue_wanted)
        self.mute = IconButton("volume", "Mute")
        self.mute.clicked.connect(self._toggle_mute)
        self.volume = LineSlider("Volume")
        self.volume.setFixedWidth(110)
        self.volume.setMaximum(100)
        self.volume.setValue(round(player.volume * 100))
        self.volume.valueChanged.connect(self._set_volume)
        self._before_mute = self.volume.value() or 50
        right = QWidget()
        row = QHBoxLayout(right)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addStretch(1)
        for w in (self.lyrics, self.queue, self.mute, self.volume):
            row.addWidget(w)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 16, 0)
        layout.setSpacing(16)
        left.setMinimumWidth(280)
        layout.addWidget(left, 3)
        layout.addWidget(centre, 4)
        layout.addWidget(right, 3)
        self._layout = layout

        player.changed.connect(self.refresh)
        player.moved.connect(self._moved)
        app.scores_changed.connect(self.refresh)
        app.library_changed.connect(self.refresh)
        self.refresh()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        roomy = self.width() >= 980
        self.volume.setVisible(roomy)  # the mute button stays
        self._layout.setStretch(2, 3 if roomy else 0)

    def _open_large(self) -> None:
        if self._app.player.track:
            self._app.open("playing")

    def _open_lyrics(self) -> None:
        if self._app.player.track:
            self._app.open("playing", "lyrics")

    def _save(self) -> None:
        if track := self._app.player.track:
            self._app.save(track)

    def _show_save(self, track: Track | None) -> None:
        """Only for a song that would be gone again after a while."""
        unsaved = track is not None and self._app.is_unsaved(track)
        self.save.setVisible(unsaved)
        # Only songs in the library have a score, so there is room for the title instead.
        scored = not unsaved or self._app.store.track(track.id) is not None
        self.score.setVisible(scored)
        self.dislike.setVisible(scored)
        saving = track is not None and self._app.downloads.is_running(track.id)
        self.save.setEnabled(not saving)
        self.save.setText("Saving…" if saving else "Save")
        name = "Saving this song" if saving else "Save this song to your library"
        self.save.setToolTip(name)
        self.save.setAccessibleName(name)

    def _vote(self, like: bool) -> None:
        if track := self._app.player.track:
            self._app.vote([track], like)

    def _set_volume(self, percent: int) -> None:
        self._app.player.set_volume(percent / 100)
        self._app.store.set_setting("volume", percent)
        self.mute.set_icon("volume" if percent else "mute")
        self.mute.set_label("Mute" if percent else "Unmute")

    def _toggle_mute(self) -> None:
        if self.volume.value():
            self._before_mute = self.volume.value()
            self.volume.setValue(0)
        else:
            self.volume.setValue(self._before_mute)

    def refresh(self) -> None:
        player = self._app.player
        track = player.track
        for w in (self.play, self.previous, self.next, self.like, self.dislike, self.lyrics):
            w.setEnabled(track is not None)
        self.play.setEnabled(track is not None and not player.loading)
        self.play.set_icon("pause" if player.playing else "play")
        self.play.set_label("Pause" if player.playing else "Play")
        self.shuffle.setEnabled(player.origin is not None)
        self.shuffle.setChecked(player.shuffling)
        self.repeat.setChecked(player.repeat is not Repeat.OFF)
        self.repeat.set_label(player.repeat.value)
        self._show_save(track)
        if track is None:
            self.picture.show_picture(None, "")
            self.title.setText("Nothing playing")
            self.artist.setText("Pick a song to start")
            self.score.setText("")
            return
        self.picture.show_picture(track_picture(track), track.id)
        self.title.setText(track.title)
        self.artist.setText(
            "Getting the song…" if player.loading
            else "Waiting for the rest of the song…" if player.stalled
            else ", ".join(track.artists)
        )  # fmt: skip
        self.score.setText(signed(self._app.store.score(track.id)))

    def _moved(self, ms: int, length: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.setMaximum(length)
            self.seek.setValue(ms)
            self.elapsed.setText(clock_text(ms) or "0:00" if length else "")
        self.length.setText(clock_text(length))


def signed(score: int) -> str:
    return f"+{score}" if score > 0 else str(score).replace("-", "−")


class SongButton(QAbstractButton):
    """One small song in the queue."""

    def __init__(self, art: Art, track: Track, current: bool = False):
        super().__init__()
        self._art, self.track, self._current = art, track, current
        self.setFixedHeight(52)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(", ".join((track.title, *track.artists)))
        self.setToolTip(plain(track.title))
        if not current:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        art.loaded.connect(self._loaded)

    def _loaded(self, url: str) -> None:
        if url == track_picture(self.track):
            self.update()

    def enterEvent(self, event) -> None:
        self.update()

    def leaveEvent(self, event) -> None:
        self.update()

    def paintEvent(self, event) -> None:
        t = look.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if (self.underMouse() and not self._current) or self.hasFocus():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.raised))
            p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        box = QRectF(6, 6, 40, 40)
        self._art.paint(p, box, track_picture(self.track), self.track.id, radius=5)
        room = self.width() - 64
        for text, colour, size, weight, top in (
            (self.track.title, t.accent if self._current else t.text, 14, 600, 7),
            (", ".join(self.track.artists), t.muted, 12, 400, 27),
        ):
            font = QFont(self.font())
            font.setPixelSize(size)
            font.setWeight(QFont.Weight(weight))
            p.setFont(font)
            p.setPen(QColor(colour))
            text = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, room)
            p.drawText(QRectF(56, top, room, 20), Qt.AlignmentFlag.AlignVCenter, text)


class QueueList(QWidget):
    """What plays now and next."""

    def __init__(self, app: Controller, with_current: bool = True):
        super().__init__()
        self._app, self._with_current = app, with_current
        self._list = QVBoxLayout()
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(0)
        inside = QWidget()
        inside.setObjectName("page")
        outer = QVBoxLayout(inside)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self._list)
        outer.addStretch(1)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(inside)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll)
        self._shown: object = None
        app.player.queue_changed.connect(self.refresh)
        app.player.changed.connect(self.refresh)
        look.changed.connect(self.update)

    def showEvent(self, event) -> None:
        self.refresh()

    def refresh(self) -> None:
        if not self.isVisible():
            return
        player = self._app.player
        extra, rest = player.upcoming()
        title = player.origin.title if player.origin else ""
        state = (player.track, extra, rest, player.shuffling, title)
        if state == self._shown:
            return
        self._shown = state
        while self._list.count():
            if w := self._list.takeAt(0).widget():
                w.hide()
                w.deleteLater()
        if self._with_current and player.track:
            self._heading("Now playing")
            self._list.addWidget(SongButton(self._app.art, player.track, current=True))
        if extra:
            self._heading("Added by you")
            for n, track in enumerate(extra):
                self._song(
                    track, lambda n=n: player.play_extra(n), lambda n=n: player.remove_extra(n)
                )
        if player.shuffling:
            self._heading("Smart shuffle")
            text = f"Each next song is drawn from {title}. Songs you like come up more often."
            self._list.addWidget(label(text, "muted", wrap=True))
        elif rest:
            self._heading(f"Next from {title}" if title else "Next")
            for n, track in rest:
                self._song(track, lambda n=n: player.play_at(n))
        elif not extra:
            self._list.addWidget(label("Nothing else is in the queue.", "muted", wrap=True))

    def _heading(self, text: str) -> None:
        self._list.addSpacing(12 if self._list.count() else 0)
        self._list.addWidget(label(text, "strong"))
        self._list.addSpacing(4)

    def _song(self, track: Track, play: Callable, remove: Callable | None = None) -> None:
        line = QWidget()
        row = QHBoxLayout(line)
        row.setContentsMargins(0, 0, 0, 0)
        button = SongButton(self._app.art, track)
        button.clicked.connect(lambda: play())
        row.addWidget(button, 1)
        if remove:
            x = IconButton("close", f"Take {track.title} out of the queue", 30)
            x.clicked.connect(lambda: remove())
            row.addWidget(x)
        self._list.addWidget(line)


class QueuePanel(QFrame):
    closed = Signal()

    def __init__(self, app: Controller):
        super().__init__()
        self.setObjectName("queue")
        self.setFixedWidth(320)
        close = IconButton("close", "Close the queue", 32)
        close.clicked.connect(self.closed)
        top = QHBoxLayout()
        top.addWidget(label("Queue", "section"), 1)
        top.addWidget(close)
        self.list = QueueList(app)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 10, 0)
        layout.addLayout(top)
        layout.addWidget(self.list, 1)


PAD, GAP = 12, 14  # around a video, and between it and what is beside or under it
BELOW = 180  # the least height of the lyrics or the queue under a video
WIDEST = 16_777_215  # no limit


class PlayingPage(QWidget):
    """The song that plays, large, with its lyrics or what comes next beside it."""

    def __init__(self, app: Controller):
        super().__init__()
        self._app = app
        self.cover = Cover(app)
        self.picture = self.cover.picture
        self.title = Elided(26, 700)
        self.artist = Elided(16, muted=True)
        self.origin = Elided(13, muted=True)
        self._left = QWidget()
        left = QVBoxLayout(self._left)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)
        left.addStretch(1)
        left.addWidget(self.cover)
        left.addSpacing(18)
        for w in (self.title, self.artist, self.origin):
            w.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            left.addWidget(w)
            left.addSpacing(6)
        left.addStretch(1)
        self._side = QWidget()
        right = QVBoxLayout(self._side)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(12)
        self.up_next, self.words = QPushButton("Up next"), QPushButton("Lyrics")
        chips = QHBoxLayout()
        both = QButtonGroup(self)
        for chip in (self.up_next, self.words):
            role(chip, "chip")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            both.addButton(chip)
            chips.addWidget(chip)
        chips.addStretch(1)
        self.translate = QPushButton("Translate")
        role(self.translate, "chip")
        self.translate.setCheckable(True)
        self.translate.setCursor(Qt.CursorShape.PointingHandCursor)
        self.translate.setChecked(app.translations.is_on)
        self.translate.clicked.connect(app.translations.switch)
        self.translate.hide()
        chips.addWidget(self.translate)
        self.up_next.setChecked(True)
        right.addLayout(chips)
        self.lyrics = LyricsView()
        self.lyrics.seek.connect(app.player.seek)
        self._stack = QStackedWidget()
        self._stack.addWidget(QueueList(app, with_current=False))
        self._stack.addWidget(self.lyrics)
        right.addWidget(self._stack, 1)
        layout = self._layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        layout.addWidget(self._left)
        layout.addWidget(self._side)
        # Or what it shows now would keep the window from getting smaller.
        self.setMinimumSize(320, 240)
        self.cover.changed.connect(self._arrange)
        both.buttonToggled.connect(lambda *_: self._arrange())
        app.player.changed.connect(self.refresh)
        app.player.moved.connect(lambda ms, _: self.lyrics.follow(ms))
        app.library_changed.connect(self._show_lyrics)  # a paired device may have brought them
        app.extras_changed.connect(self._show_lyrics)
        app.translations.changed.connect(self._show_lyrics)
        self.refresh()

    def refresh(self) -> None:
        player = self._app.player
        track = player.track
        if track is None:
            self.picture.show_picture(None, "")
            self.title.setText("Nothing playing")
            self.artist.setText("")
            self.origin.setText("")
        else:
            self.picture.show_picture(track_picture(track), track.id)
            self.title.setText(track.title)
            track = self._app.store.track(track.id) or track  # with details found since
            facts = (", ".join(track.artists), track.album, str(track.year or ""))
            self.artist.setText(" · ".join(filter(None, facts)))
            title = player.origin.title if player.origin else ""
            self.origin.setText(f"Playing from {title}" if title else "")
        self._show_lyrics()

    def show_side(self, name: str) -> None:
        (self.words if name == "lyrics" else self.up_next).setChecked(True)

    def _show_lyrics(self, track_id: str = "") -> None:
        track, app = self._app.player.track, self._app
        if track_id and (track is None or track.id != track_id):
            return
        if not self.words.isChecked():
            self.translate.hide()
        if not self.isVisible() or not self.words.isChecked():
            return
        if track is None:
            self.translate.hide()
            self.lyrics.show_lyrics("", None, "Play a song to see its lyrics.")
            return
        lyrics, message = app.store.lyrics(track.id), "No lyrics for this song."
        if lyrics is None or not lyrics.timed:  # there may be some that follow the song
            app.extras.ask(app.store.track(track.id) or track)
        if lyrics is None:
            if app.extras.is_finding(track.id):
                message = "Looking for the lyrics…"
        translated, note = None, ""
        if lyrics:
            translated, note = app.translations.lines(track.id, lyrics)
        self.translate.setVisible(app.translations.is_offered(lyrics))
        self.translate.setChecked(app.translations.is_on)
        self.lyrics.show_lyrics(track.id, lyrics, message, translated, note)
        self.lyrics.follow(app.player.position())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._show_lyrics()

    def _arrange(self) -> None:
        """In a narrow window there is room for the cover or the lyrics, not both. A video gets as
        much room as there is, with the rest beside it or under it, as leaves it larger."""
        words, roomy = self.words.isChecked(), self.width() > 760
        self._stack.setCurrentIndex(1 if words else 0)
        video = self.cover.shows_video
        self.origin.setVisible(not video)
        under = video and self._fits_under()
        margins = (PAD,) * 4 if video else (32, 24, 32, 24)
        self._layout.setContentsMargins(*margins)
        self._layout.setSpacing(GAP if video else 32)
        self._layout.setDirection(
            QBoxLayout.Direction.TopToBottom if under else QBoxLayout.Direction.LeftToRight
        )
        self._side.setVisible(under or roomy or words)
        self._left.setVisible(under or roomy or not words)
        self._side.setMinimumWidth(0)
        self._side.setMaximumWidth(WIDEST if under else 560 if words else 380)
        if under:
            self._layout.setStretch(0, 0)
            self._layout.setStretch(1, 1)
            self.cover.set_room(self.width() - 2 * PAD, self._under_height())
        elif video:
            self._layout.setStretch(0, 1)
            self._layout.setStretch(1, 0)
            width = self.width() - 2 * PAD
            if self._side.isVisibleTo(self):
                side = self._beside_width()
                self._side.setFixedWidth(side)
                width -= GAP + side
            self.cover.set_room(width, self.height() - 2 * PAD - self._titles())
        else:
            self._layout.setStretch(0, 3)
            self._layout.setStretch(1, 2)
            width = self.width() - 64
            if self._side.isVisibleTo(self):  # as the layout shares it
                width -= 32 + min(self._side.maximumWidth(), (width - 32) * 2 // 5)
            self.cover.set_room(width, self.height() - 210)
        self._show_lyrics()

    def _titles(self) -> int:
        """The height of the song's name and artist under a video."""
        return 30 + self.title.sizeHint().height() + self.artist.sizeHint().height()

    def _beside_width(self) -> int:
        most = 380 if self.words.isChecked() else 300
        return max(240, min(most, (self.width() - 2 * PAD - GAP) * 3 // 10))

    def _under_height(self) -> int:
        """For a video with the lyrics or the queue under it."""
        return self.height() - 2 * PAD - GAP - BELOW - self._titles()

    def _fits_under(self) -> bool:
        """Whether the video gets clearly larger with the rest under it than beside it."""

        def wide(width: int, height: int) -> float:
            return min(width, (height - self.cover.rows) * self.cover.shape)

        if self._under_height() - self.cover.rows < 220:
            return False
        room = self.width() - 2 * PAD
        beside = room - (GAP + self._beside_width() if self.width() > 760 else 0)
        return wide(room, self._under_height()) > 1.1 * wide(
            beside, self.height() - 2 * PAD - self._titles()
        )

    def resizeEvent(self, event) -> None:
        self._arrange()

    def tint(self) -> QColor | None:
        track = self._app.player.track
        return self._app.art.tint(track_picture(track), track.id) if track else None


def wash(widget: QWidget, colour: QColor, top: int, height: int) -> None:
    """The picture's colour, fading into the page. Weak enough to keep text readable."""
    t = look.theme
    fade = QLinearGradient(0, top, 0, top + height)
    fade.setColorAt(0, t.wash(colour))
    fade.setColorAt(1, QColor(t.background))
    QPainter(widget).fillRect(0, top, widget.width(), height, fade)
