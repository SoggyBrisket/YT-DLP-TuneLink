"""The Devices page: pair a phone with a QR code, and sync, copy from and unpair devices."""

from __future__ import annotations

import segno
from PySide6.QtCore import QElapsedTimer, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tunelink.core.model import Peer, Removals
from tunelink.link.manager import DeviceState, Event, LinkManager
from tunelink.link.pairing import OFFER_SECONDS

from .cards import Switch, label, role
from .theme import PAGE_MARGIN

_LISTENER_NOTES = {
    "STARTING": "Starting Bluetooth…",
    "OFF": "Bluetooth is off or missing.",
    "UNSUPPORTED": "Bluetooth connections only work on Windows.",
    "CLOSED": "Bluetooth has stopped.",
}
# What to do about it, by the state of the home network. None: this can't be offered.
_NETWORK_NOTES = {
    "READY": "Phones connect over your home network instead.",
    "OFF": "Turn it on in Windows Settings, or pair over your home network instead.",
    "NO_NETWORK": "This PC isn't on a home network either. Connect it to your router by cable or "
    "Wi-Fi, or turn Bluetooth on.",
    None: "Turn it on in Windows Settings to connect.",
}
FIREWALL_SECONDS = 20  # a phone that scanned the code would have come by then
_PROBLEMS = {
    "sync": "The last sync didn't finish, and nothing was changed. Try Sync now.",
    "files": "Couldn't get the list of songs on this device. Try Sync now.",
    "copy": "Some songs couldn't be copied. Copy again to retry them.",
    "disk": "Copying stopped. Check that this PC has enough free space.",
}
QR_SIZE = 320
QR_MARGIN = 4  # light squares around the code, which the standard asks for


def count(n: int, one: str) -> str:
    return f"{n:,} {one}" if n == 1 else f"{n:,} {one}s"


def describe(removals: Removals) -> str:
    parts = [
        count(n, word)
        for n, word in (
            (len(removals.tracks), "song"),
            (len(removals.playlists), "playlist"),
            (removals.items, "playlist entry"),
        )
        if n
    ]
    text = ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts)
    return text.replace("entrys", "entries")


def status_text(d: DeviceState) -> str:
    if not d.connected:
        return "Not connected. Open TuneLink on the device to connect."
    if d.copying:
        over = "Wi-Fi" if d.wifi else "Bluetooth"
        return f"Copying song {d.copying.song} of {d.copying.songs} over {over}"
    text = "Connected over Wi-Fi." if d.wifi else "Connected."
    if d.syncing:
        return f"{text} Syncing…"
    if d.removals:
        return f"{text} Sync is waiting for your answer."
    if d.synced:
        text += " Library and playlists are up to date."
    if d.songs:
        text += f" {count(d.songs, 'song')} on the device"
        text += f", {d.missing:,} not on this PC." if d.missing else ", all on this PC too."
    return text


def _label(text: str = "", style: str = "") -> QLabel:
    return label(text, style, wrap=True)


class _QrCode(QWidget):
    """Draws every square as the same whole number of screen pixels. Scaling a picture to fit
    makes squares uneven, and scanners then fail to read a code this dense."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(QR_SIZE, QR_SIZE)
        self._squares: tuple = ()

    def show_text(self, text: str | None) -> None:
        self._squares = segno.make(text, error="l").matrix if text else ()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        # Scanners need dark on light, whatever the theme.
        painter.fillRect(self.rect(), Qt.GlobalColor.white)
        if not self._squares:
            return
        ratio = self.devicePixelRatioF()  # 1.5 on a Windows screen set to 150%
        painter.scale(1 / ratio, 1 / ratio)
        across = int(QR_SIZE * ratio)
        n = len(self._squares)
        size = across // (n + 2 * QR_MARGIN)
        start = (across - n * size) // 2
        for y, row in enumerate(self._squares):
            for x, dark in enumerate(row):
                if dark:
                    painter.fillRect(
                        start + x * size, start + y * size, size, size, Qt.GlobalColor.black
                    )


class DevicesPage(QWidget):
    library_changed = Signal()
    paired = Signal(str)
    state_changed = Signal()  # one connected or went, among others
    _event = Signal(object)  # carries events from the manager's threads to this one

    def __init__(self, manager: LinkManager):
        super().__init__()
        self._manager = manager
        self._cards: dict[bytes, _Card] = {}
        self._build()
        self._event.connect(self._on_event)
        manager.on_event = self._event.emit
        self._refresh()

    def _build(self) -> None:
        self._note = _label()
        self._reset = QPushButton("Reset pairing…")
        self._reset.clicked.connect(self._reset_key)
        self._pair = QPushButton("Pair a phone")
        self._pair.clicked.connect(self._pair_phone)
        role(self._pair, "primary")

        self._qr = _QrCode()
        self._qr.setAccessibleName("Pairing code to scan with the phone")
        self._time_left = _label()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.hide_code)
        steps = QVBoxLayout()
        steps.addWidget(_label("Scan this with your phone", "strong"))
        self._steps = _label()
        steps.addWidget(self._steps)
        steps.addWidget(
            _label("Anyone who scans this code can connect, so only show it to your own phone.")
        )
        steps.addWidget(self._time_left)
        self._firewall = _label(
            "Scanned it, but the phone can't reach this PC? Check that both are on the same "
            "network, and not on guest Wi-Fi. Then open Windows Security, Firewall & network "
            "protection, Allow an app through firewall, and tick Python for your network. "
            "TuneLink runs on Python.",
            "muted",
        )
        steps.addWidget(self._firewall)
        steps.addWidget(cancel, 0, Qt.AlignmentFlag.AlignLeft)
        steps.addStretch(1)
        self._code = QWidget()
        code = QHBoxLayout(self._code)
        code.setContentsMargins(0, 8, 0, 8)
        code.setSpacing(20)
        code.addWidget(self._qr, 0, Qt.AlignmentFlag.AlignTop)
        code.addLayout(steps, 1)
        self._code.hide()
        self._shown_for = QElapsedTimer()
        self._tick = QTimer(self)
        self._tick.setInterval(250)
        self._tick.timeout.connect(self._count_down)

        self._empty = _label(
            "Pair your phone to keep the library and playlists the same on both, and to play or "
            "copy the songs that are on it."
        )
        self._wifi = Switch("Use Wi-Fi for copying songs")
        self._wifi.setChecked(self._manager.wifi_enabled)
        self._wifi.toggled.connect(self._manager.set_wifi)
        self._wifi_note = _label(
            "Faster for big copies. Both devices must be on the same network. Bluetooth is used "
            "when Wi-Fi isn't available.",
            "muted",
        )
        self._network = Switch("Let phones connect without Bluetooth")
        self._network.setChecked(self._manager.network_enabled)
        self._network.toggled.connect(self._manager.set_network)
        self._network_note = _label(
            "Phones you paired can then reach this PC over your home network, by Wi-Fi or cable. "
            "Windows may ask whether Python, which TuneLink runs on, may use it. Allow that.",
            "muted",
        )
        for widget in (self._network, self._network_note):
            widget.setVisible(self._manager.network_state is not None)
        self._code_wanted = False  # as soon as this PC can be reached
        self._list = QVBoxLayout()
        self._list.setSpacing(10)
        inside = QWidget()
        layout = QVBoxLayout(inside)
        inside.setObjectName("page")
        layout.setContentsMargins(PAGE_MARGIN, 24, PAGE_MARGIN, 32)
        layout.setSpacing(12)
        layout.addWidget(label("Devices", "heading"))
        for widget in (self._note, self._reset, self._empty, self._pair):
            layout.addWidget(widget, 0, Qt.AlignmentFlag(0))
        for button in (self._reset, self._pair):
            layout.setAlignment(button, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._code)
        layout.addLayout(self._list)
        layout.addSpacing(8)
        layout.addWidget(self._wifi, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._wifi_note)
        layout.addWidget(self._network, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._network_note)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(inside)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

    # --- state ----------------------------------------------------------------------

    def _on_event(self, event: Event) -> None:
        if event.kind == "library":
            self.library_changed.emit()
            return
        if event.kind == "paired":
            self.hide_code()
            self.paired.emit(event.peer.name)
        self._refresh()
        self.state_changed.emit()

    def _refresh(self) -> None:
        broken = self._manager.key_problem is not None
        state, network = self._manager.listener_state, self._manager.network_state
        if broken:
            note = (
                "This PC's pairing key can't be opened. This happens when TuneLink's files are "
                "copied from another PC or Windows account. Reset pairing to make a new key, then "
                "pair your devices again. Your library and songs stay as they are."
            )
        else:
            note = _LISTENER_NOTES.get(state, "")
            if note and state != "STARTING":
                note += " " + _NETWORK_NOTES[network]
        self._note.setText(note)
        self._note.setVisible(bool(note))
        self._reset.setVisible(broken)
        ready = "READY" in (state, network) and not broken
        if not ready:
            self.hide_code()
        # With the network off, the button offers to switch it on.
        self._pair.setEnabled(ready or (network == "OFF" and state != "STARTING" and not broken))
        if ready and self._code_wanted:
            self._show_code()

        devices = self._manager.devices()
        self._empty.setVisible(not devices and not broken)
        keys = {d.peer.static_key for d in devices}
        for key in self._cards.keys() - keys:
            card = self._cards.pop(key)
            card.hide()
            card.deleteLater()
        for d in devices:
            card = self._cards.get(d.peer.static_key)
            if card is None:
                card = self._cards[d.peer.static_key] = _Card(self._manager, d.peer)
                self._list.addWidget(card)
            card.show_state(d)

    # --- pairing code ---------------------------------------------------------------

    def _pair_phone(self) -> None:
        if "READY" in (self._manager.listener_state, self._manager.network_state):
            self._show_code()
            return
        answer = QMessageBox.question(
            self,
            "Pair without Bluetooth",
            "Bluetooth isn't available on this PC. Let your phone connect over your home network "
            "instead? Both have to be on the same one.\n\nWindows may ask whether Python, which "
            "TuneLink runs on, may use the network. Allow it, or the phone can't get in.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._code_wanted = True
            self._network.setChecked(True)

    def _show_code(self) -> None:
        self._code_wanted = False
        self._by_network = self._manager.listener_state != "READY"
        last = (
            "Keep the phone on the same network as this PC."
            if self._by_network
            else "If Windows or the phone asks to pair over Bluetooth, accept."
        )
        self._steps.setText(
            "1. Open TuneLink on the phone.\n"
            "2. Choose to pair with a PC, and point the camera here.\n"
            f"3. {last}"
        )
        self._qr.show_text(self._manager.show_code().to_uri())
        self._shown_for.start()
        self._tick.start()
        self._count_down()
        self._pair.hide()
        self._code.show()

    def _count_down(self) -> None:
        left = OFFER_SECONDS - self._shown_for.elapsed() // 1000
        if left <= 0:
            self.hide_code()
            return
        self._firewall.setVisible(self._by_network and left <= OFFER_SECONDS - FIREWALL_SECONDS)
        self._time_left.setText(f"This code works once, for {left // 60}:{left % 60:02} more.")

    def hide_code(self) -> None:
        """The code must stop working whenever it is not on screen."""
        self._manager.hide_code()
        self._tick.stop()
        self._qr.show_text(None)
        self._code.hide()
        self._pair.show()

    def hideEvent(self, event) -> None:
        self._code_wanted = False
        self.hide_code()
        super().hideEvent(event)

    def _reset_key(self) -> None:
        answer = QMessageBox.question(
            self,
            "Reset pairing",
            "Make a new key for this PC? Every device has to be paired again. Your library and "
            "songs stay as they are.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._manager.reset_key()


class _Card(QFrame):
    def __init__(self, manager: LinkManager, peer: Peer):
        super().__init__()
        self._manager, self._key, self._name = manager, peer.static_key, peer.name
        self.setObjectName("card")
        self.setAccessibleName(peer.name)
        self.status = _label("", "muted")
        self.problem = _label()
        self.progress = QProgressBar()
        self.progress.setMaximum(1000)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Progress of this song")

        self.question = _label()
        self.keep = role(QPushButton("Keep everything"), "primary")
        self.keep.clicked.connect(lambda: manager.keep_everything(self._key))
        self.allow = QPushButton("Remove them here too")
        self.allow.clicked.connect(lambda: manager.allow_removals(self._key))
        self._ask = QWidget()
        ask = QVBoxLayout(self._ask)
        ask.setContentsMargins(0, 0, 0, 0)
        ask.addWidget(self.question)
        answers = QHBoxLayout()
        answers.addWidget(self.keep)
        answers.addWidget(self.allow)
        answers.addStretch(1)
        ask.addLayout(answers)

        self.sync = QPushButton("Sync now")
        self.sync.clicked.connect(lambda: manager.sync(self._key))
        self.copy = QPushButton()
        self.copy.clicked.connect(lambda: manager.copy_missing(self._key))
        self.stop = QPushButton("Stop copying")
        self.stop.setToolTip("Nothing more is copied by itself until the device connects again")
        self.stop.clicked.connect(lambda: manager.cancel_copy(self._key))
        self.unpair = QPushButton("Unpair…")
        self.unpair.clicked.connect(self._unpair)
        buttons = QHBoxLayout()
        for button in (self.sync, self.copy, self.stop):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(self.unpair)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.addWidget(_label(peer.name, "strong"))
        for widget in (self.status, self.progress, self.problem, self._ask):
            layout.addWidget(widget)
        layout.addLayout(buttons)

    def show_state(self, d: DeviceState) -> None:
        self.status.setText(status_text(d))
        self.problem.setText(_PROBLEMS.get(d.problem, ""))
        self.problem.setVisible(d.problem is not None)
        self.progress.setVisible(d.copying is not None)
        if d.copying:
            self.progress.setValue(1000 * d.copying.done // max(1, d.copying.size))
        self._ask.setVisible(d.connected and d.removals is not None)
        if d.removals:
            self.question.setText(
                f"Changes on {self._name} would remove {describe(d.removals)} from this PC's "
                "library. Nothing has been removed yet. Audio files always stay on the PC."
            )
        self.sync.setVisible(d.connected and d.removals is None)
        self.sync.setEnabled(not d.syncing)
        self.copy.setText(f"Copy {count(d.missing, 'song')} to this PC")
        self.copy.setVisible(d.connected and d.missing > 0 and d.copying is None)
        self.stop.setVisible(d.copying is not None)

    def _unpair(self) -> None:
        answer = QMessageBox.question(
            self,
            "Unpair",
            f"Unpair {self._name}? It can't connect again until you scan a new code. The library "
            "and songs stay on both devices.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._manager.unpair(self._key)
