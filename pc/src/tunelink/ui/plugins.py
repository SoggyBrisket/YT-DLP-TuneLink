"""The Plugins page. A plugin says what is on its card, and TuneLink draws it."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from tunelink.plugins.featured import Offer
from tunelink.plugins.package import PERMISSIONS, Manifest, Need, Package

from .cards import Switch, label
from .controller import Controller
from .pages import Button, Choice, ScrollPage, empty
from .playerbar import LineSlider
from .plugin_desk import PluginDesk

LEFT, WIDE = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag(0)
RUNS_CODE = (
    "Runs code. It is a program and can reach other things on your PC. Only add it if you trust who"
    " made it."
)


class BadgeBar(QFrame):
    """A line above the player bar with what a plugin wants to be seen all the time."""

    def __init__(self, desk: PluginDesk):
        super().__init__()
        self.setObjectName("waiting")
        self._desk = desk
        self.text = label("", "strong")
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


def _open(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


def _need(need: Need) -> list[QWidget]:
    parts: list[QWidget] = [label(need.text, wrap=True)]
    if need.link:
        parts.append(Button(need.link_text or need.link, lambda: _open(need.link)))
    return parts


class _Panel(QWidget):
    """What a running plugin shows on its card. TuneLink draws it."""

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
                w = Switch("")
                w.toggled.connect(lambda on, id=id: self._send("set", id=id, value=on))
            elif kind in ("button", "link"):
                w = Button("", lambda id=id: self._press(id))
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
        elif i["kind"] == "meter":
            inner = QProgressBar()
            inner.setRange(0, 100)
            inner.setTextVisible(False)
            inner.setFixedHeight(8)
        else:
            inner = Choice()
            for value, text in i["options"]:
                inner.addItem(text, value)
            inner.activated.connect(lambda _: self._send("set", id=id, value=inner.currentData()))
        inner.setMaximumWidth(420)
        inner.setAccessibleName(i["text"])
        w = QWidget()
        w.inner, w.name = inner, label("", wrap=True)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(w.name)
        layout.addWidget(inner)
        return w

    def _fill(self, i: dict) -> None:
        w = self._widgets[i["id"]]
        w.setEnabled(i["enabled"])
        name = getattr(w, "name", w)
        if name.text() != i["text"]:
            name.setText(i["text"])
            name.updateGeometry()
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


class PluginCard(QFrame):
    """One plugin: offered, or here."""

    def __init__(self, desk: PluginDesk, id: str):
        super().__init__()
        self._desk, self._id = desk, id
        self.setObjectName("card")
        self.setMaximumWidth(880)
        self.name = label("", "section")
        self.about, self.kind = label("", wrap=True), label("", "muted", wrap=True)
        self.need = QVBoxLayout()
        self.need.setSpacing(8)
        self._need: Need | None = None
        self.on = Switch("On")
        self.on.toggled.connect(lambda on: desk.switch(id, on))
        self.get = Button("Install", self._get, "primary")
        self.remove = Button("Remove", self._remove)
        row = QHBoxLayout()
        row.addWidget(self.on)
        row.addWidget(self.get)
        row.addStretch(1)
        row.addWidget(self.remove)
        self.askers = QVBoxLayout()  # switches for the plugins that want to use this one
        self.askers.setSpacing(8)
        self._asking: dict[str, Switch] = {}
        self.panel = _Panel(desk, id)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)
        for w in (self.name, self.about):
            layout.addWidget(w)
        layout.addLayout(self.need)
        layout.addWidget(self.kind)
        layout.addLayout(row)
        layout.addLayout(self.askers)
        layout.addWidget(self.panel)

    @property
    def _offer(self) -> Offer | None:
        return next((o for o in self._desk.offers() if o.id == self._id), None)

    def refresh(self) -> None:
        desk, id = self._desk, self._id
        have, offer = desk.here.get(id), self._offer
        shown = have or offer
        newer = desk.update_for(id)
        self.name.setText(shown.name)
        self.about.setText(shown.about)
        text = RUNS_CODE + (" Featured by TuneLink." if offer else "")
        text += f" Version {shown.version}."
        if have and desk.is_blocked(id):
            text = "Something is wrong with this version, so it can't be switched on. " + text
        self.kind.setText(text)
        if shown.need != self._need:
            self._need = shown.need
            empty(self.need)
            for w in _need(shown.need) if shown.need else ():
                self.need.addWidget(w, 0, WIDE if isinstance(w, QLabel) else LEFT)
        self.on.setVisible(have is not None)
        self.on.setEnabled(not desk.is_blocked(id) or desk.is_on(id))
        self.on.blockSignals(True)
        self.on.setChecked(desk.is_on(id))
        self.on.blockSignals(False)
        self.on.update()
        self.remove.setVisible(have is not None)
        self.remove.setEnabled(not desk.busy)
        self.get.setVisible(have is None or newer is not None)
        self.get.setEnabled(not desk.busy)
        words = f"Update to {newer.version}" if newer else "Install"
        self.get.setText("Getting it…" if desk.busy == id else words)
        self._show_askers(have)
        self.panel.setVisible(desk.is_on(id))
        self.panel.refresh()

    def _show_askers(self, have: Manifest | None) -> None:
        askers = self._desk.askers(self._id) if have and have.offers else {}
        if askers.keys() != self._asking.keys():
            empty(self.askers)
            self._asking = {}
            for a in askers:
                w = Switch(f"Let {self._desk.here[a].name} {have.offers}")
                w.toggled.connect(lambda on, a=a: self._desk.allow(self._id, a, on))
                self._asking[a] = w
                self.askers.addWidget(w, 0, LEFT)
        for a, w in self._asking.items():
            w.blockSignals(True)
            w.setChecked(askers[a])
            w.blockSignals(False)
            w.update()

    def _get(self) -> None:
        if offer := self._desk.update_for(self._id) or self._offer:
            self._desk.get(offer)

    def _remove(self) -> None:
        name = self._desk.here[self._id].name
        answer = QMessageBox.question(self, "Remove", f"Remove {name} and its settings?")
        if answer == QMessageBox.StandardButton.Yes:
            self._desk.remove(self._id)


class PluginsPage(ScrollPage):
    def __init__(self, app: Controller):
        super().__init__(app)
        self.desk = app.plugins
        self.cards: dict[str, PluginCard] = {}
        self.body.addWidget(label("Plugins", "heading"))
        text = (
            "Extras that you add yourself. None is on until you switch it on, and TuneLink"
            " checks what is in a plugin without running it."
        )
        self.body.addWidget(label(text, "muted", wrap=True))
        self.note = label("", "strong", wrap=True)
        self.body.addWidget(self.note)
        self.list = QVBoxLayout()
        self.list.setSpacing(16)
        self.body.addLayout(self.list)
        self.again = Button("Look again", self.desk.look)
        self.body.addWidget(self.again, 0, Qt.AlignmentFlag.AlignLeft)
        self.desk.changed.connect(self.refresh)
        self.desk.confirm.connect(self._ask)
        self._ids: list[str] = []
        self.refresh()
        self.desk.look()

    def refresh(self) -> None:
        desk = self.desk
        ids = list(dict.fromkeys([*desk.here, *(o.id for o in desk.offers())]))
        if ids != self._ids:
            self._ids = ids
            empty(self.list)
            self.cards = {id: PluginCard(desk, id) for id in ids}
            for card in self.cards.values():
                self.list.addWidget(card)
        for card in self.cards.values():
            card.refresh()
        looking = desk.busy == "list" and not ids
        self.note.setText("Looking for plugins…" if looking else desk.note)
        self.note.setVisible(bool(self.note.text()))
        self.again.setVisible(bool(desk.note))

    def _ask(self, found: Package) -> None:
        if confirm_install(self, found):
            self.desk.install(found)


def confirm_install(parent: QWidget, found: Package) -> bool:
    m = found.manifest
    text = [RUNS_CODE, *(PERMISSIONS[p] for p in m.permissions)]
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
