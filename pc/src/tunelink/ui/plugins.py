"""The Plugins page, and a page for each plugin.

A plugin says what is on its page, and TuneLink draws it."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, QSizeF, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPainterPath
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from tunelink.plugins.featured import Offer
from tunelink.plugins.package import PERMISSIONS, Manifest, Need, Package
from tunelink.plugins.signing import PUBLIC_KEY, is_signed

from .cards import Picture, Switch, breakable, label, role
from .controller import Controller
from .icons import draw
from .pages import Button, Choice, ScrollPage, ShortButton, empty
from .playerbar import Elided, LineSlider
from .plugin_desk import PluginDesk
from .theme import look, plain

LEFT, WIDE = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag(0)
RUNS_CODE = (
    "Runs code. It is a program and can reach other things on your PC. Only add it if you trust who"
    " made it."
)

WIDEST, CONTROL = 880, 420
PREVIEW = 560  # the widest that a video on a plugin's page gets
NARROW = 640  # below that, a plugin's buttons are under its text
# The pictures of those that TuneLink features. Any other gets a plug.
GLYPHS = {
    "music-mic": "mic", "noise-filter": "wave", "song-finder": "ear", "world-radio": "globe",
    "music-video": "video", "visualizer": "bars",
}  # fmt: skip


# Names that fit in the sidebar beside the switch.
SHORT = {"music-mic": "Mic music", "noise-filter": "Noise filter", "song-finder": "Song finder"}


def glyph_of(id: str) -> str:
    return GLYPHS.get(id, "plugin")


class SignedBadge(QLabel):
    """On plugins that are really TuneLink's own. Under the mouse it shows the public key."""

    def __init__(self) -> None:
        super().__init__("Signed by TuneLink")
        role(self, "signed")
        text = f"Checked with TuneLink's public key:\n{PUBLIC_KEY}"
        self.setToolTip(plain(text))
        self.setAccessibleDescription(text)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        draw(QPainter(self), "signed", look.theme.accent, 0, (self.height() - 16) / 2, 16)


class BadgeBar(QFrame):
    """A line above the player bar with what a plugin wants to be seen all the time."""

    def __init__(self, desk: PluginDesk):
        super().__init__()
        self.setObjectName("waiting")
        self._desk = desk
        self.text = Elided(15, 600)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 5, 16, 5)
        layout.addWidget(self.text)
        desk.panel_changed.connect(self.refresh)
        self.refresh()

    def refresh(self, *_) -> None:
        text = "   ".join(f"● {b}" for b in self._desk.badges)
        self.text.setText(text)
        self.setVisible(bool(text))


class _Slider(LineSlider):
    shows_knob = True

    def wheelEvent(self, event) -> None:
        event.ignore()


class _Choice(Choice):
    """As wide as what can be chosen, such as a microphone's long name, if the page has the room."""

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        return QSize(max(CONTROL, size.width() + 24), size.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(160, super().minimumSizeHint().height())


def _open(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


def _need(need: Need) -> list[QWidget]:
    parts: list[QWidget] = [label(breakable(need.text), wrap=True)]
    if need.link:
        parts.append(ShortButton(need.link_text or need.link, lambda: _open(need.link)))
    return parts


class _Preview(QWidget):
    """A silent video that a plugin gives for its page. It only runs while it is on the screen."""

    def __init__(self) -> None:
        super().__init__()
        self._url = ""
        self._picture = QImage()
        self._sink = QVideoSink(self)
        self._sink.videoFrameChanged.connect(self._came)
        self._player = QMediaPlayer(self)
        self._player.setVideoSink(self._sink)
        self._player.setLoops(QMediaPlayer.Loops.Infinite)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return min(width, PREVIEW) * 9 // 16  # asked for the whole page's width too

    def sizeHint(self) -> QSize:
        return QSize(PREVIEW, self.heightForWidth(PREVIEW))

    def show_video(self, url: str) -> None:
        if url != self._url:
            self._url = url
            if self.isVisible():
                self._start()

    def _start(self) -> None:
        self._player.setSource(QUrl(self._url))
        self._player.play()

    def _came(self, frame: QVideoFrame) -> None:
        if frame.isValid():
            self._picture = frame.toImage()
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), 10, 10)
        p.setClipPath(shape)
        p.fillRect(self.rect(), QColor("#08080C"))
        if not self._picture.isNull():
            size = QSizeF(self._picture.size()).scaled(
                QSizeF(self.size()), Qt.AspectRatioMode.KeepAspectRatio
            )
            box = QRectF(QPointF(0, 0), size)
            box.moveCenter(QRectF(self.rect()).center())
            p.drawImage(box, self._picture)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._player.setSource(QUrl())


class _Panel(QWidget):
    """What a running plugin shows on its page. TuneLink draws it."""

    def __init__(self, desk: PluginDesk, id: str):
        super().__init__()
        self._desk, self._id = desk, id
        self._shape: list | None = None
        self._widgets: dict[str, QWidget] = {}
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 4, 0, 0)
        self._layout.setSpacing(8)
        desk.panel_changed.connect(self._changed)  # a lambda would outlive this widget
        desk.updated.connect(self._update)
        self.refresh()

    def refresh(self) -> None:
        host = self._desk.hosts.get(self._id)
        items = host.items if host else []
        # The same widgets stay while only values change, or a slider would vanish under the mouse.
        shape = [(i["id"], i["kind"], i.get("options")) for i in items]
        if shape != self._shape:
            self._shape = shape
            self._build(items)
        for i in items:
            self._fill(i)

    def _build(self, items: list[dict]) -> None:
        empty(self._layout)
        self._widgets.clear()
        for i in items:
            id, kind = i["id"], i["kind"]
            if kind in ("text", "warning"):
                w = label("", "strong" if kind == "warning" else "muted", wrap=True)
            elif kind == "switch":
                w = Switch("", wrap=True)
                w.toggled.connect(lambda on, id=id: self._send("set", id=id, value=on))
            elif kind in ("button", "link"):
                w = ShortButton("", lambda id=id: self._press(id))
            else:
                w = self._with_name(i)
            self._widgets[id] = w
            self._layout.addWidget(w, 0, LEFT if kind in ("switch", "button", "link") else WIDE)

    def _with_name(self, i: dict) -> QWidget:
        id = i["id"]
        if i["kind"] == "slider":
            inner = _Slider(i["text"])
            inner.setRange(0, 100)
            inner.valueChanged.connect(lambda v: self._send("set", id=id, value=v))
        elif i["kind"] == "video":
            inner = _Preview()
        elif i["kind"] == "meter":
            inner = QProgressBar()
            inner.setRange(0, 100)
            inner.setTextVisible(False)
            inner.setFixedHeight(8)
        else:
            inner = _Choice()
            for value, text in i["options"]:
                inner.addItem(text, value)
            inner.activated.connect(lambda _: self._send("set", id=id, value=inner.currentData()))
        if i["kind"] != "choice":
            inner.setMaximumWidth(PREVIEW if i["kind"] == "video" else CONTROL)
        inner.setAccessibleName(i["text"])
        w = QWidget()
        w.inner, w.name = inner, label("", wrap=True)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(w.name)
        layout.addWidget(inner, 0, LEFT if i["kind"] == "choice" else WIDE)
        return w

    def _fill(self, i: dict) -> None:
        w = self._widgets[i["id"]]
        w.setEnabled(i["enabled"])
        name = getattr(w, "name", w)
        text = i["text"] if isinstance(w, ShortButton) else breakable(i["text"])
        if name.text() != text:
            name.setText(text)
            name.updateGeometry()
        if i["kind"] == "video":
            w.inner.show_video(i["url"])
        if "value" in i:
            self._show_value(w, i["value"])

    def _show_value(self, w: QWidget, value: Any) -> None:
        w = getattr(w, "inner", w)
        if isinstance(w, LineSlider) and w.isSliderDown():
            return
        w.blockSignals(True)
        if isinstance(w, Switch):
            w.setChecked(value)
        elif isinstance(w, (LineSlider, QProgressBar)):
            w.setValue(value)
        else:
            w.setCurrentIndex(w.findData(value))
        w.blockSignals(False)
        w.update()

    def _changed(self, id: str) -> None:
        if id == self._id:
            self.refresh()

    def _update(self, id: str, item: str, value: object) -> None:
        if id == self._id and item in self._widgets:
            self._show_value(self._widgets[item], value)

    def _send(self, t: str, **fields: Any) -> None:
        if host := self._desk.hosts.get(self._id):
            for i in host.items:
                if t == "set" and i["id"] == fields["id"]:
                    i["value"] = fields["value"]
            host.send(t, **fields)

    def _press(self, id: str) -> None:
        host = self._desk.hosts.get(self._id)
        item = next((i for i in host.items if i["id"] == id), None) if host else None
        if item and item["kind"] == "link":
            _open(item["url"])
        elif item:
            host.press(id)


def _box() -> tuple[QFrame, QVBoxLayout]:
    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(20, 16, 20, 18)
    layout.setSpacing(12)
    return box, layout


class PluginPage(ScrollPage):
    """One plugin that is here: its switch, what it shows, and what there is to know about it."""

    widest = WIDEST

    def __init__(self, app: Controller, id: str):
        super().__init__(app)
        self.desk, self.id = app.plugins, id
        self.picture = Picture(app.art, 96, glyph_of(id), radius=16)
        self.picture.show_picture(None, id)
        self.name, self.about = label("", "heading", wrap=True), label("", "muted", wrap=True)
        self.on = Switch("")
        self.on.toggled.connect(lambda on: self.desk.switch(id, on))
        self.update_it = Button("", self._update, "primary")
        words = QVBoxLayout()
        words.setSpacing(6)
        self.signed = SignedBadge()
        words.addWidget(self.name)
        words.addWidget(self.signed, 0, LEFT)
        words.addWidget(self.about)
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(self.on)
        row.addWidget(self.update_it)
        row.addStretch(1)
        words.addLayout(row)
        top = QHBoxLayout()
        top.setSpacing(20)
        top.addWidget(self.picture, 0, Qt.AlignmentFlag.AlignTop)
        top.addLayout(words, 1)
        self.body.addLayout(top)
        self.trouble = label("", "strong", wrap=True)
        self.body.addWidget(self.trouble)

        self.controls, inside = _box()
        self.askers = QVBoxLayout()  # switches for the plugins that want to use this one
        self.askers.setSpacing(8)
        self._asking: dict[str, Switch] = {}
        self.panel = _Panel(self.desk, id)
        inside.addLayout(self.askers)
        inside.addWidget(self.panel)
        self.body.addWidget(self.controls)

        facts, inside = _box()
        self.need = QVBoxLayout()
        self.need.setSpacing(12)
        self._need: Need | None = None
        self.kind = label("", "muted", wrap=True)
        inside.addWidget(label("About this plugin", "strong"))
        inside.addLayout(self.need)
        inside.addWidget(self.kind)
        self.body.addWidget(facts)
        self.desk.changed.connect(self.refresh)
        self.refresh()

    def tint(self) -> Any:
        return self.app.art.tint(None, self.id)

    def refresh(self) -> None:
        desk, id = self.desk, self.id
        have = desk.here.get(id)
        if have is None:
            return  # it was removed, and the window drops this page
        on, blocked, newer = desk.is_on(id), desk.is_blocked(id), desk.update_for(id)
        self.name.setText(breakable(have.name))
        self.signed.setVisible(desk.is_signed(id))
        self.about.setText(breakable(have.about))
        self.on.setText("On" if on else "Off")
        self.on.setAccessibleName(have.name)
        self.on.setEnabled(on or not blocked)
        self.on.blockSignals(True)
        self.on.setChecked(on)
        self.on.blockSignals(False)
        self.on.updateGeometry()
        self.on.update()
        self.update_it.setVisible(newer is not None)
        self.update_it.setEnabled(not desk.busy)
        if newer:
            words = "Getting it…" if desk.busy == id else f"Update to {newer.version}"
            self.update_it.setText(words)
        bad = "Something is wrong with this version, so it can't be switched on." if blocked else ""
        self.trouble.setText(bad or desk.note)
        self.trouble.setVisible(bool(self.trouble.text()))
        if have.need != self._need:
            self._need = have.need
            empty(self.need)
            for w in _need(have.need) if have.need else ():
                self.need.addWidget(w, 0, WIDE if isinstance(w, QLabel) else LEFT)
        self.kind.setText(f"{RUNS_CODE} {_origin(desk, id)}Version {have.version}.")
        self._show_askers(have)
        self.panel.setVisible(on)
        self.panel.refresh()
        self.controls.setVisible(on or bool(self._asking))

    def _show_askers(self, have: Manifest) -> None:
        askers = self.desk.askers(self.id) if have.offers else {}
        if askers.keys() != self._asking.keys():
            empty(self.askers)
            self._asking = {}
            for a in askers:
                w = Switch(breakable(f"Let {self.desk.here[a].name} {have.offers}"), wrap=True)
                w.toggled.connect(lambda on, a=a: self.desk.allow(self.id, a, on))
                self._asking[a] = w
                self.askers.addWidget(w, 0, LEFT)
        for a, w in self._asking.items():
            w.blockSignals(True)
            w.setChecked(askers[a])
            w.blockSignals(False)
            w.update()

    def _update(self) -> None:
        if offer := self.desk.update_for(self.id):
            self.desk.get(offer)


def _origin(desk: PluginDesk, id: str) -> str:
    return "Featured by TuneLink. " if desk.is_featured(id) else ""


class PluginRow(QFrame):
    """One plugin on the Plugins page: offered, or here."""

    def __init__(self, app: Controller, id: str):
        super().__init__()
        self._app, self._desk, self._id = app, app.plugins, id
        self.setObjectName("card")
        picture = Picture(app.art, 64, glyph_of(id), radius=12)
        picture.show_picture(None, id)
        self.name, self.about = label("", "strong", wrap=True), label("", "muted", wrap=True)
        self.kind = label("", "small", wrap=True)
        self.open = Button("Open", lambda: app.open("plugin", id))
        self.get = Button("Install", self._get, "primary")
        self.remove = Button("Remove", self._remove, "link")
        words = QVBoxLayout()
        words.setSpacing(4)
        self.signed = SignedBadge()
        words.addWidget(self.name)
        words.addWidget(self.signed, 0, LEFT)
        words.addWidget(self.about)
        words.addWidget(self.kind)
        shown = QHBoxLayout()
        shown.setSpacing(16)
        shown.addWidget(picture, 0, Qt.AlignmentFlag.AlignTop)
        shown.addLayout(words, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for b in (self.remove, self.get, self.open):
            buttons.addWidget(b)
        self._row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._row.setContentsMargins(16, 14, 16, 14)
        self._row.setSpacing(12)
        self._row.addLayout(shown, 1)
        self._row.addLayout(buttons)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        ways = QBoxLayout.Direction
        self._row.setDirection(ways.TopToBottom if self.width() < NARROW else ways.LeftToRight)

    @property
    def _offer(self) -> Offer | None:
        return next((o for o in self._desk.offers() if o.id == self._id), None)

    def refresh(self) -> None:
        desk, id = self._desk, self._id
        have, newer = desk.here.get(id), desk.update_for(id)
        shown = have or self._offer
        self.name.setText(breakable(shown.name))
        self.about.setText(breakable(shown.about))
        self.signed.setVisible(desk.is_signed(id))
        origin = _origin(desk, id).rstrip(". ") or (
            "" if desk.is_signed(id) else "Not from TuneLink"
        )
        self.kind.setText(
            " · ".join(filter(None, ("Runs code", origin, f"Version {shown.version}")))
        )
        self.open.setVisible(have is not None)
        self.remove.setVisible(have is not None)
        self.remove.setEnabled(not desk.busy)
        self.get.setVisible(have is None or newer is not None)
        self.get.setEnabled(not desk.busy)
        words = "Update" if newer else "Install"
        self.get.setText("Getting it…" if desk.busy == id else words)
        self.get.setToolTip(f"Version {newer.version}" if newer else "")

    def _get(self) -> None:
        if offer := self._desk.update_for(self._id) or self._offer:
            self._desk.get(offer)

    def _remove(self) -> None:
        name = self._desk.here[self._id].name
        answer = QMessageBox.question(self, "Remove", f"Remove {name} and its settings?")
        if answer == QMessageBox.StandardButton.Yes:
            self._desk.remove(self._id)


class PluginsPage(ScrollPage):
    """Where plugins are found, installed, updated and removed. They are used from the sidebar."""

    widest = WIDEST

    def __init__(self, app: Controller):
        super().__init__(app)
        self.desk = app.plugins
        self.rows: dict[str, PluginRow] = {}
        self.body.addWidget(label("Plugins", "heading"))
        text = (
            "Extras that you add yourself. Once installed, a plugin is in the sidebar, where you"
            " switch it on."
        )
        self.body.addWidget(label(text, "muted", wrap=True))
        self.note = label("", "strong", wrap=True)
        self.body.addWidget(self.note)
        self.lists: list[tuple[QLabel, QVBoxLayout]] = []
        for title in ("Installed", "More plugins"):
            heading, rows = label(title, "section"), QVBoxLayout()
            rows.setSpacing(10)
            self.body.addWidget(heading)
            self.body.addLayout(rows)
            self.lists.append((heading, rows))
        self.again = Button("Look again", self.desk.look)
        self.body.addWidget(self.again, 0, Qt.AlignmentFlag.AlignLeft)
        self.desk.changed.connect(self.refresh)
        self._ids: tuple[list[str], list[str]] = [], []
        self.refresh()
        self.desk.look()

    def refresh(self) -> None:
        desk = self.desk
        here = list(desk.here)
        ids = here, [o.id for o in desk.offers() if o.id not in desk.here]
        if ids != self._ids:
            self._ids, self.rows = ids, {}
            for some, (heading, rows) in zip(ids, self.lists, strict=True):
                empty(rows)
                heading.setVisible(bool(some))
                for id in some:
                    self.rows[id] = PluginRow(self.app, id)
                    rows.addWidget(self.rows[id])
        elif not any(ids):
            for heading, _ in self.lists:
                heading.hide()
        for row in self.rows.values():
            row.refresh()
        looking = desk.busy == "list" and not any(ids)
        self.note.setText("Looking for plugins…" if looking else desk.note)
        self.note.setVisible(bool(self.note.text()))
        self.again.setVisible(bool(desk.note))


def confirm_install(parent: QWidget, found: Package) -> bool:
    m = found.manifest
    signed = [f"Signed by TuneLink. Public key: {PUBLIC_KEY}"] if is_signed(found.files) else []
    text = [*signed, RUNS_CODE, *(PERMISSIONS[p] for p in m.permissions)]
    if m.need:
        text.append(m.need.text)
    box = QMessageBox(parent)
    box.setWindowTitle("Install a plugin")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(f"Install {m.name} {m.version}?")
    box.setInformativeText("\n\n".join(text))
    yes = box.addButton("Install", QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(no)
    box.exec()
    return box.clickedButton() is yes
