"""The podcasts page: channels, and the episodes to watch, watched and older."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from tunelink.core.podcasts import REAL_DATE, Channel, Episode, Kind, Source, State
from tunelink.media.channels import FoundChannel, Playlist

from .art import Art
from .cards import label
from .controller import Controller
from .icons import IconButton
from .pages import Button, Choice, ScrollPage, empty
from .playerbar import Elided
from .podcast_desk import PodcastDesk, age_text, day_text, time_text
from .theme import look, plain

TO_WATCH, WATCHED, OLDER = "To watch", "Watched", "Older episodes"
MAX_ROWS = 150
STARTED_MS = 10_000  # from here on an episode counts as begun


def list_of(e: Episode) -> str:
    if e.state is State.KNOWN:
        return OLDER
    return WATCHED if e.state is State.HERE and e.watched_at is not None else TO_WATCH


class Still(QAbstractButton):
    """An episode's picture, with how far it was watched."""

    def __init__(self, art: Art, e: Episode, open: Callable[[], None]):
        super().__init__()
        self._art, self._e = art, e
        self.setFixedSize(112, 63)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the button beside it does the same
        self.setAccessibleName(e.title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(open)
        art.loaded.connect(self._loaded)

    def _loaded(self, url: str) -> None:
        if url == self._e.picture:
            self.update()

    def paintEvent(self, event) -> None:
        e, p, box = self._e, QPainter(self), QRectF(self.rect())
        self._art.paint(p, box, e.picture, e.id, radius=6, glyph="video")
        if e.duration_ms and e.position_ms > STARTED_MS:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 140))
            line = QRectF(0, box.height() - 4, box.width(), 4)
            p.drawRect(line)
            line.setWidth(box.width() * min(1, e.position_ms / e.duration_ms))
            p.setBrush(QColor(look.theme.accent))
            p.drawRect(line)


class EpisodeRow(QWidget):
    def __init__(self, app: Controller, e: Episode, channel: str):
        super().__init__()
        self._app, self._desk, self.e = app, app.podcasts, e
        self._problem = e.problem if e.state in (State.WANTED, State.STUCK) else ""
        words = QVBoxLayout()
        words.setSpacing(2)
        title = Elided(14, 600)
        title.setText(e.title)
        title.setToolTip(plain(e.title))
        facts = [channel]
        if e.duration_ms:
            facts.append(time_text(e.duration_ms))
        if e.published >= REAL_DATE:
            say = age_text if e.rough else day_text
            facts.append(say(e.published, self._desk.engine.store.now()))
        about = Elided(13, 400, muted=True)
        about.setText(" · ".join(filter(None, facts)))
        words.addStretch(1)
        words.addWidget(title)
        words.addWidget(about)
        if self._problem:
            why = Elided(12, 400, muted=True)
            why.setText(self._problem)
            why.setToolTip(plain(self._problem))
            words.addWidget(why)
        words.addStretch(1)
        self.status = label("", "muted")
        text, action, style = self._main_action()
        self.button = Button(text, action, style)
        self.button.setMinimumWidth(96)
        self.button.setAccessibleName(f"{text}: {e.title}")
        self.more = IconButton("more", f"More for {e.title}")
        self.more.clicked.connect(self._show_menu)
        room = self.more.sizePolicy()
        room.setRetainSizeWhenHidden(True)  # so that the buttons stand below each other
        self.more.setSizePolicy(room)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 6, 0, 6)
        row.setSpacing(14)
        row.addWidget(Still(app.art, e, action))
        row.addLayout(words, 1)
        for w in (self.status, self.button, self.more):
            row.addWidget(w)
        self.more.setVisible(bool(self.menu().actions()))
        self.show_status()

    def _main_action(self) -> tuple[str, Callable[[], None], str]:
        e, desk, engine = self.e, self._desk, self._desk.engine
        if e.state is State.HERE:
            begun = e.watched_at is None and e.position_ms > STARTED_MS
            return "Resume" if begun else "Play", lambda: desk.play(e), "primary"
        if engine.is_running(e.id):
            return "Stop", lambda: engine.stop_getting(e.id), ""
        if e.needs_account:
            signed_in = self._app.account.state == "signed_in"
            text = "Use my account" if signed_in else "Sign in"
            return text, lambda: desk.use_account(e), ""
        if e.state is State.WANTED:
            return "Stop", lambda: engine.stop_getting(e.id), ""
        return (
            "Try again" if e.state is State.STUCK else "Download",
            lambda: engine.get(e.id),
            "",
        )

    def show_status(self) -> None:
        e, engine = self.e, self._desk.engine
        now = engine.store.now()
        if engine.is_running(e.id):
            part = engine.progress.get(e.id, 0)
            text = f"Downloading, {round(part * 100)}%" if part else "Downloading"
        elif e.state is State.HERE and e.watched_at is not None:
            at = engine.goes_at(e)
            text = f"Until {day_text(at, now)}" if at else "Kept"
        elif e.state is State.HERE:
            begun = e.duration_ms and e.position_ms > STARTED_MS
            text = f"{time_text(e.duration_ms - e.position_ms)} left" if begun else "New"
            text += " · kept" if e.keep else ""
        elif e.needs_account:
            text = "Needs a sign-in"
        elif e.state is State.STUCK:
            text = "Didn't work"
        elif e.state is State.WANTED and e.problem:
            text = "Tries again later"
        elif e.state is State.WANTED and e.next_try > now:
            text = "Not over yet"
        elif e.state is State.WANTED:
            text = "No room" if engine.is_full else "Waiting"
        else:
            text = ""
        self.status.setText(text)

    def menu(self) -> QMenu:
        e, desk = self.e, self._desk
        menu = QMenu(self)
        if e.state is State.HERE:
            seen = e.watched_at is not None
            text = "Mark as not watched" if seen else "Mark as watched"
            menu.addAction(text, lambda: desk.mark(e, not seen))
            text = "Don't keep for ever" if e.keep else "Keep for ever"
            menu.addAction(text, lambda: desk.set_keep(e, not e.keep))
            menu.addSeparator()
            menu.addAction("Delete", lambda: desk.delete([e]))
        elif e.needs_account or e.state is State.STUCK:
            menu.addAction("Try again without an account", lambda: desk.engine.get(e.id))
            menu.addAction("Don't download it", lambda: desk.engine.stop_getting(e.id))
        return menu

    def _show_menu(self) -> None:
        self.menu().exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))


class ChannelButton(QAbstractButton):
    """Shows only this channel's episodes, until it is pressed again."""

    SIDE = 38

    def __init__(self, art: Art, channel: Channel | FoundChannel):
        super().__init__()
        self._art, self.channel = art, channel
        self.setCheckable(True)
        self.setAccessibleName(channel.name)
        self.setToolTip(plain(channel.name))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._font = QFont(self.font())
        self._font.setPixelSize(13)
        art.loaded.connect(self._loaded)
        look.changed.connect(self.update)

    def _loaded(self, url: str) -> None:
        if url == self.channel.picture:
            self.update()

    def sizeHint(self) -> QSize:
        words = QFontMetrics(self._font).horizontalAdvance(self.channel.name)
        return QSize(self.SIDE + 34 + min(words, 200), self.SIDE + 10)

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:
        t, side = look.theme, self.SIDE
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        whole = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        on = self.isChecked()
        if on or self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.raised if on else t.surface))
            p.drawRoundedRect(whole, whole.height() / 2, whole.height() / 2)
        if on or self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t.accent), 2 if self.hasFocus() else 1))
            p.drawRoundedRect(whole, whole.height() / 2, whole.height() / 2)
        c = self.channel
        self._art.paint(
            p, QRectF(5, 5, side, side), c.picture, c.id, radius=side / 2, glyph="podcast"
        )
        p.setFont(self._font)
        p.setPen(QColor(t.text))
        words = QRectF(side + 15, 0, self.width() - side - 27, self.height())
        name = QFontMetrics(self._font).elidedText(
            c.name, Qt.TextElideMode.ElideRight, int(words.width())
        )
        flags = Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine
        p.drawText(words, flags, name)


class Flow(QWidget):
    """Puts things beside each other, and on the next line when there is no more room."""

    GAP = 8

    def __init__(self) -> None:
        super().__init__()
        self.things: list[QWidget] = []

    def fill(self, things: list[QWidget]) -> None:
        for old in self.things:
            old.hide()
            old.deleteLater()
        self.things = things
        for thing in things:
            thing.setParent(self)
            thing.show()
        self._place()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def _place(self) -> None:
        at, line = QPointF(0, 0), 0
        for thing in self.things:
            size = thing.sizeHint()
            if at.x() and at.x() + size.width() > self.width():
                at = QPointF(0, at.y() + line + self.GAP)
                line = 0
            thing.setGeometry(int(at.x()), int(at.y()), size.width(), size.height())
            at.setX(at.x() + size.width() + self.GAP)
            line = max(line, size.height())
        self.setFixedHeight(int(at.y()) + line)


class AddChannel(QFrame):
    """The field for a channel's link or name, and what was found."""

    def __init__(self, page: PodcastsPage):
        super().__init__()
        self._page, self._app = page, page.app
        self._search: object = None
        self.setObjectName("card")
        self.field = QLineEdit(placeholderText="A channel's name, @name or link")
        self.field.setAccessibleName("A YouTube channel's name or link")
        self.field.returnPressed.connect(self.find)
        self.go = Button("Find", self.find, "primary")
        self.shut = IconButton("close", "Close")
        self.shut.clicked.connect(self.close_it)
        row = QHBoxLayout()
        for w in (self.field, self.go, self.shut):
            row.addWidget(w)
        self.answer = label("", "muted", wrap=True)
        self.answer.hide()
        self.found = QVBoxLayout()
        self.found.setSpacing(4)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 14, 14)
        layout.setSpacing(10)
        layout.addWidget(label("Add a YouTube channel", "strong"))
        layout.addLayout(row)
        layout.addWidget(self.answer)
        layout.addLayout(self.found)

    def open_it(self) -> None:
        self.show()
        self.field.setFocus()

    def close_it(self) -> None:
        self._search = None
        self.field.clear()
        self._say("")
        empty(self.found)
        self.hide()

    def _say(self, text: str) -> None:
        self.answer.setText(text)
        self.answer.setVisible(bool(text))

    def find(self) -> None:
        words = self.field.text().strip()
        if not words:
            return
        self._search = search = object()
        empty(self.found)
        self._say("Asking YouTube…")

        def done(found: list[FoundChannel]) -> None:
            if self._search is search:
                self._say("" if found else "No channel was found. Try its link.")
                for channel in found:
                    self.found.addWidget(self._result(channel))

        def failed(e: Exception) -> None:
            if self._search is search:
                self._say(str(e))

        self._page.work(lambda: self._app.podcasts.engine.find(words), done, failed)

    def _result(self, channel: FoundChannel) -> QWidget:
        line = QWidget()
        row = QHBoxLayout(line)
        row.setContentsMargins(0, 2, 0, 2)
        name = ChannelButton(self._app.art, channel)
        name.setCheckable(False)
        name.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        name.clicked.connect(lambda: self._add(channel))
        row.addWidget(name)
        row.addWidget(label(channel.about, "muted"), 1)
        there = self._app.podcasts.engine.store.channel(channel.id) is not None
        add = Button("Added" if there else "Add", lambda: self._add(channel))
        add.setAccessibleName(f"Add {channel.name}")
        add.setEnabled(not there)
        row.addWidget(add)
        return line

    def _add(self, channel: FoundChannel) -> None:
        if self._app.podcasts.engine.add_channel(channel):
            text = f"Added {channel.name}. New episodes from now on download by themselves."
            self._app.say(text)
        self.close_it()


def kind_text(channel: Channel) -> str:
    """Which of its videos are episodes."""
    if channel.kind is Kind.UNKNOWN:
        return "Asking YouTube which videos are podcasts"
    if channel.kind is Kind.WORDS:
        words = "” or “".join(w.strip() for w in channel.words.split(",") if w.strip())
        return f"Episodes: videos with “{words}” in the title"
    if channel.kind is Kind.ALL:
        return "Episodes: all videos"
    return f"Episodes: {', '.join(s.name for s in channel.sources)}"


def gone_text(channel: Channel) -> str:
    """Its playlist was removed, and what TuneLink does now."""
    if channel.kind is Kind.UNKNOWN:
        now = "TuneLink is finding out which videos are the episodes."
    elif channel.kind is Kind.WORDS:
        now = f"Now its videos with “{channel.words}” in the title count as episodes."
    elif channel.kind is Kind.ALL:
        now = "Now all its videos count as episodes."
    else:
        now = f"Now this counts: {', '.join(s.name for s in channel.sources)}."
    return f"{channel.name}: “{channel.gone}” is no longer on YouTube. {now}"


class WhatCounts(QFrame):
    """Says which videos of the chosen channel are episodes, and lets the person change it."""

    def __init__(self, page: PodcastsPage):
        super().__init__()
        self._page, self.channel = page, None
        self._question: object = None
        self._offers: list[tuple[str, Kind, tuple[Source, ...]]] = []
        self.setObjectName("card")
        self.text = label("", "strong", wrap=True)
        self.change = Button("Change", self.open_it)
        top = QHBoxLayout()
        top.addWidget(self.text, 1)
        top.addWidget(self.change)
        self.answer = label("", "muted", wrap=True)
        self.choice = Choice()
        self.choice.setAccessibleName("Which videos are episodes")
        self.choice.currentIndexChanged.connect(self._picked)
        self.words = QLineEdit(placeholderText="Such as: podcast, episode")
        self.words.setAccessibleName("Words in the titles of episodes, with commas between them")
        self.words.textChanged.connect(self._picked)
        self.words.returnPressed.connect(self._use)
        self.use = Button("Use this", self._use, "primary")
        self.shut = Button("Cancel", self.close_it)
        row = QHBoxLayout()
        row.addWidget(self.choice, 1)
        row.addWidget(self.use)
        row.addWidget(self.shut)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 12, 10)
        layout.setSpacing(10)
        layout.addLayout(top)
        layout.addWidget(self.answer)
        layout.addLayout(row)
        layout.addWidget(self.words)
        self.close_it()

    def show_for(self, channel: Channel | None) -> None:
        if channel is None or self.channel is None or channel.id != self.channel.id:
            self.close_it()
        self.channel = channel
        self.setVisible(channel is not None)
        if channel:
            self.text.setText(kind_text(channel))

    def close_it(self) -> None:
        self._question = None
        for w in (self.answer, self.choice, self.words, self.use, self.shut):
            w.hide()
        self.change.show()

    def open_it(self) -> None:
        channel, engine = self.channel, self._page.desk.engine
        self._question = question = object()
        self.change.hide()
        self.shut.show()
        self.answer.setText("Asking YouTube for its playlists…")
        self.answer.show()

        def done(found: tuple[list[Playlist], list[Playlist]]) -> None:
            if self._question is question:
                self.answer.hide()
                self._offer(channel, *found)

        def failed(e: Exception) -> None:
            if self._question is question:
                self.answer.setText(f"Its playlists couldn't be read: {e}")
                self._offer(channel, [], [])

        self._page.work(lambda: engine.lists_of(channel.id), done, failed)

    def _offer(self, channel: Channel, podcasts: list[Playlist], others: list[Playlist]) -> None:
        def source(p: Playlist) -> Source:
            return Source(p.id, p.name)

        offers: list[tuple[str, tuple[Source, ...]]] = []
        if len(podcasts) > 1:
            offers.append(("All its podcasts", tuple(map(source, podcasts))))
        offers += [(f"Podcast: {p.name}", (source(p),)) for p in podcasts]
        offers += [(f"Playlist: {p.name}", (source(p),)) for p in others]
        now = {s.id for s in channel.sources}
        if channel.kind is Kind.PLAYLISTS and not any({s.id for s in o[1]} == now for o in offers):
            offers.insert(0, (", ".join(s.name for s in channel.sources), channel.sources))
        self._offers = [
            *((name, Kind.PLAYLISTS, sources) for name, sources in offers),
            ("Videos with words in the title", Kind.WORDS, ()),
            ("All its videos", Kind.ALL, ()),
        ]
        self.choice.blockSignals(True)
        self.choice.clear()
        self.choice.addItems([name for name, _, _ in self._offers])
        for n, (_, kind, sources) in enumerate(self._offers):
            if kind is channel.kind and {s.id for s in sources} == now:
                self.choice.setCurrentIndex(n)
        self.choice.blockSignals(False)
        self.words.setText(channel.words)
        self.choice.show()
        self.use.show()
        self._picked()
        self.choice.setFocus()

    def _chosen(self) -> tuple[Kind, tuple[Source, ...]]:
        _, kind, sources = self._offers[max(0, self.choice.currentIndex())]
        return kind, sources

    def _picked(self) -> None:
        if not self._offers:
            return
        kind = self._chosen()[0]
        self.words.setVisible(kind is Kind.WORDS)
        self.use.setEnabled(kind is not Kind.WORDS or bool(self.words.text().strip(" ,")))

    def _use(self) -> None:
        if not self.use.isEnabled():
            return
        kind, sources = self._chosen()
        words = " ".join(self.words.text().split()) if kind is Kind.WORDS else ""
        channel = self.channel
        self.close_it()
        self._page.desk.engine.choose(channel.id, kind, sources, words)
        self._page.app.say(f"New episodes of {channel.name} follow this from now on")


class PodcastsPage(ScrollPage):
    def __init__(self, app: Controller):
        super().__init__(app)
        self.desk: PodcastDesk = app.podcasts
        self.only: str | None = None  # a channel's id
        self.rows: dict[str, EpisodeRow] = {}
        self._shown: Any = None
        self._most = MAX_ROWS
        self.body.setSpacing(14)
        self.add = Button("Add channel", self._open_adding, "primary", "plus")
        self.again = Button("Look now", self._look_now)
        top = QHBoxLayout()
        top.addWidget(label("Podcasts", "heading"), 1)
        top.addWidget(self.again)
        top.addWidget(self.add)
        self.facts = label("", "muted")
        self.adding = AddChannel(self)
        self.adding.hide()
        self.notices = QVBoxLayout()
        self.channels = Flow()
        self.lists = QButtonGroup(self)
        chips = QHBoxLayout()
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(8)
        for name in (TO_WATCH, WATCHED, OLDER):
            chip = Button(name, self._from_the_top, "chip")
            chip.setCheckable(True)
            chip.setChecked(name == TO_WATCH)
            self.lists.addButton(chip)
            chips.addWidget(chip)
        chips.addStretch(1)
        self.remove = Button("Remove channel", self._remove_channel)
        chips.addWidget(self.remove)
        self.what = WhatCounts(self)
        self.chips = QWidget()
        self.chips.setLayout(chips)
        self.list = QVBoxLayout()
        self.list.setSpacing(0)
        self.body.addLayout(top)
        self.body.addWidget(self.facts)
        self.body.addWidget(self.adding)
        self.body.addLayout(self.notices)
        self.body.addWidget(self.channels)
        self.body.addWidget(self.what)
        self.body.addWidget(self.chips)
        self.body.addLayout(self.list)
        self.into = self.list
        self.desk.changed.connect(self._changed)
        self.desk.progressed.connect(self._progressed)
        self.refresh()

    @property
    def chosen(self) -> str:
        return self.lists.checkedButton().text()

    def _from_the_top(self) -> None:
        self._most = MAX_ROWS
        self.refresh()

    def _show_more(self) -> None:
        self._most += MAX_ROWS
        self.refresh()

    def _open_adding(self) -> None:
        self.adding.open_it()
        self.ensureWidgetVisible(self.adding)

    def _look_now(self) -> None:
        self.desk.engine.check_soon()
        self.app.say("Looking for new episodes")

    def _changed(self) -> None:
        if self.isVisible():
            self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _progressed(self, id: str) -> None:
        if row := self.rows.get(id):
            row.show_status()

    def refresh(self) -> None:
        channels, engine = self.desk.channels(), self.desk.engine
        if self.only not in {c.id for c in channels}:
            self.only = None
        self.what.show_for(next((c for c in channels if c.id == self.only), None))
        now = engine.store.now()
        episodes = self.desk.episodes()
        listed = [
            e for e in episodes
            if list_of(e) == self.chosen and self.only in (None, e.channel_id)
        ]  # fmt: skip
        shown = listed[: self._most]
        self._show_facts(channels, now)
        self._show_notices(channels, episodes, now)
        running = [e.id for e in shown if engine.is_running(e.id)]
        state = (
            channels and [(c.id, c.name, c.picture) for c in channels], shown,
            len(listed), running, self.only,
            self.chosen, engine.is_full, self.app.account.state, day_text(now, now),
            engine.settings.keep_days, bool(episodes),
        )  # fmt: skip
        if state == self._shown:
            for row in self.rows.values():
                row.show_status()
            return
        self._shown = state
        place, focus = self.verticalScrollBar().value(), self._focused()
        self._show_channels(channels)
        self.chips.setVisible(bool(channels or episodes))
        self.again.setVisible(bool(channels))
        self.remove.setVisible(self.only is not None)
        empty(self.list)
        names = {c.id: c.name for c in channels}
        self.rows = {
            e.id: EpisodeRow(self.app, e, names.get(e.channel_id, "Removed channel")) for e in shown
        }
        for row in self.rows.values():
            self.list.addWidget(row)
        if len(listed) > len(shown):
            more = Button("Show more", self._show_more)
            self.list.addWidget(more, 0, Qt.AlignmentFlag.AlignHCenter)
        if not shown:
            self._say_empty(bool(channels), bool(episodes))
        if focus and (row := self.rows.get(focus)):
            row.button.setFocus()
        self.widget().adjustSize()
        self.verticalScrollBar().setValue(place)

    def _focused(self) -> str | None:
        return next((id for id, r in self.rows.items() if r.button.hasFocus()), None)

    def _show_facts(self, channels: list[Channel], now: int) -> None:
        engine = self.desk.engine
        parts = ["1 channel" if len(channels) == 1 else f"{len(channels)} channels"]
        looked = [c.listed_at for c in channels if c.listed_at]
        if len(looked) < len(channels):
            parts.append("looking now")
        elif looked:
            minutes = (now - min(looked)) // 60_000
            ago = f"{minutes} min" if minutes < 90 else f"{round(minutes / 60)} hours"
            parts.append("looked just now" if minutes < 2 else f"looked {ago} ago")
        used = engine.store.used() / 1e9
        parts.append(f"{used:.1f} of {engine.settings.room_gb} GB used")
        self.facts.setText(" · ".join(parts))
        self.facts.setVisible(bool(channels))

    def _show_notices(self, channels: list[Channel], episodes: list[Episode], now: int) -> None:
        empty(self.notices)
        engine = self.desk.engine
        if engine.is_full:
            seen = [e for e in episodes if list_of(e) == WATCHED and not e.keep]
            text = "The room for episodes is used up. Nothing was deleted, and new ones wait."
            buttons = [Button("Change the room", lambda: self.app.open("settings", "podcasts"))]
            if seen:
                many = f"Delete {len(seen)} watched"
                buttons.insert(0, Button(many, lambda: self.desk.delete(seen), "primary"))
            self._notice(text, buttons)
        if engine.refused_until > now:
            text = "YouTube refuses downloads for now. TuneLink tries again within an hour."
            self._notice(text, [])
        for c in channels:
            if c.gone and self.only in (None, c.id):
                change = Button("Change", lambda id=c.id: self._choose_what(id), "primary")
                fine = Button("That's fine", lambda id=c.id: engine.confirm(id))
                self._notice(gone_text(c), [change, fine])
        unsure = [
            c for c in channels
            if c.kind in (Kind.ALL, Kind.WORDS) and not c.chosen and not c.gone
        ]  # fmt: skip
        if unsure and self.only is None:
            c = unsure[0]
            which = f"those with “{c.words}” in the title" if c.words else "all its videos"
            text = f"YouTube lists no podcast for {c.name}, so {which} count as episodes."
            choose = Button("Choose", lambda: self._choose_what(c.id), "primary")
            self._notice(text, [choose, Button("That's fine", lambda: engine.confirm(c.id))])

    def _choose_what(self, id: str) -> None:
        self.only = id
        self.refresh()
        self.what.open_it()

    def _notice(self, text: str, buttons: list[Button]) -> None:
        card = QFrame()
        card.setObjectName("card")
        row = QHBoxLayout(card)
        row.setContentsMargins(16, 10, 12, 10)
        row.addWidget(label(text, "strong", wrap=True), 1)
        for b in buttons:
            row.addWidget(b)
        self.notices.addWidget(card)

    def _show_channels(self, channels: list[Channel]) -> None:
        def button(c: Channel) -> ChannelButton:
            made = ChannelButton(self.app.art, c)
            made.setChecked(c.id == self.only)
            made.clicked.connect(lambda: self._choose_channel(c.id))
            return made

        self.channels.fill([button(c) for c in channels])
        self.channels.setVisible(bool(channels))

    def _choose_channel(self, id: str) -> None:
        self.only = None if self.only == id else id
        self._from_the_top()

    def _remove_channel(self) -> None:
        channel = next((c for c in self.desk.channels() if c.id == self.only), None)
        if channel:
            self.only = None
            self.desk.remove_channel(channel)

    def _say_empty(self, channels: bool, episodes: bool) -> None:
        if not channels and not episodes:
            text = (
                "Add a YouTube channel. TuneLink downloads its new episodes by itself and keeps"
                " them until you've watched them."
            )
            button = Button("Add channel", self._open_adding, "primary")
            self.notice("podcast", "Podcasts that wait for you", text, button)
        elif self.chosen == TO_WATCH:
            text = "New episodes appear here by themselves. Those from before are under Older."
            self.notice("podcast", "Nothing to watch right now", text)
        elif self.chosen == WATCHED:
            days = self.desk.engine.settings.keep_days
            text = f"What you've watched stays here for {days} days, then it is deleted."
            self.notice("check", "Nothing watched yet", text)
        else:
            text = "Episodes from before you added a channel are listed here, to download by hand."
            self.notice("podcast", "No older episodes", text)
