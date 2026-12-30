"""A PC without Bluetooth: the real listener and real sockets, but on this machine only."""

import os
import socket
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QMessageBox
from simulated import FakeListener, Phone, State, wait_for
from test_ui import FakeAccount, FakeCatalog, FakeService, app  # noqa: F401  (fixture)
from test_ui import wait_for as wait_in_window

from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.link.pairing import PairingOffer
from tunelink.link.secure import HandshakeFailed
from tunelink.link.stream import SocketStream
from tunelink.media.service import MediaFolder
from tunelink.ui.controller import Route
from tunelink.ui.window import MainWindow
from tunelink.wifi import listener
from tunelink.wifi.listener import NetworkListener, NetworkState

pytestmark = pytest.mark.usefixtures("local_wifi")


class NoBluetooth(FakeListener):
    address = None

    def start(self):
        self.change(State.OFF)


class Door:
    """Where a phone dials: the listener's half of Phone.join, over the network."""

    def __init__(self, address):
        host, port = address.split(":")
        self.at = host, int(port)

    def dial(self):
        return SocketStream(socket.create_connection(self.at, 3))


class Pc:
    def __init__(self, root):
        self.root, self.hosts, self.events = root, ["127.0.0.1"], []
        self.store = Store(root / "pc.db")
        self.media = MediaFolder(root / "pc", self.store)
        self.open()

    def open(self):
        self.manager = LinkManager(
            self.store, self.media, "My PC", self.root / "device.key", NoBluetooth,
            network=lambda *a: NetworkListener(*a, addresses=lambda: self.hosts),
        )  # fmt: skip
        self.manager.on_event = self.events.append
        self.manager.start()

    def ready(self):
        wait_for(lambda: self.manager.network_state == "READY")

    def code(self):
        self.ready()
        return self.manager.show_code().to_uri()

    @property
    def device(self):
        (d,) = self.manager.devices()
        return d


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(listener, "CHECK_SECONDS", 0.1)


@pytest.fixture
def pc(tmp_path):
    pc = Pc(tmp_path)
    yield pc
    pc.manager.stop()


@pytest.fixture
def phone(tmp_path):
    phone = Phone(tmp_path)
    yield phone
    phone.close()


def pair(pc, phone):
    code = pc.code()
    door = Door(PairingOffer.from_uri(code).network_addresses[0])
    phone.join(door, code)
    wait_for(lambda: pc.manager.devices() and pc.device.synced)
    return door


def test_it_does_not_listen_unasked(pc):
    assert not pc.manager.network_enabled and pc.manager.network_state == "OFF"
    assert PairingOffer.from_uri(pc.manager.show_code().to_uri()).network_addresses == ()


def test_pair_sync_copy_and_come_back_after_a_restart(pc, phone):
    song = phone.add_song(1)
    pc.manager.set_network(True)
    door = pair(pc, phone)
    assert [e.peer.name for e in pc.events if e.kind == "paired"] == ["My phone"]
    assert pc.device.connected and pc.device.wifi
    wait_for(lambda: pc.media.find(song.id))
    assert phone.wants == 0  # it is on the network already, and needs no second link

    pc.manager.stop()
    wait_for(lambda: phone.session.closed)
    with pytest.raises(OSError):
        door.dial()
    pc.open()
    pc.ready()  # by itself, and at the address that the phone remembers
    phone.join(door, phone.store.peers()[0])
    wait_for(lambda: pc.device.synced)


def test_switching_it_off_ends_the_link(pc, phone):
    pc.manager.set_network(True)
    pair(pc, phone)
    pc.manager.set_network(False)
    wait_for(lambda: phone.session.closed and not pc.device.connected)
    assert pc.manager.network_state == "OFF"
    pc.manager.set_network(True)
    door = Door(PairingOffer.from_uri(pc.code()).network_addresses[0])
    phone.join(door, phone.store.peers()[0])
    wait_for(lambda: pc.device.connected)


def test_strangers_are_refused(pc, phone, tmp_path):
    pc.manager.set_network(True)
    door = pair(pc, phone)
    stranger = Phone(tmp_path, "Stranger")
    with pytest.raises(HandshakeFailed):
        stranger.join(door, phone.store.peers()[0])
    old = pc.manager.show_code().to_uri()
    pc.manager.hide_code()
    with pytest.raises(HandshakeFailed):
        stranger.join(door, old)
    stranger.close()
    assert len(pc.manager.devices()) == 1 and pc.device.connected


def test_it_follows_the_network(pc):
    pc.manager.set_network(True)
    pc.ready()
    before = pc.manager._network.addresses
    pc.hosts = []
    wait_for(lambda: pc.manager.network_state == "NO_NETWORK")
    assert pc.manager._network.addresses == ()
    pc.hosts = ["127.0.0.1"]
    pc.ready()
    assert pc.manager._network.addresses == before


def test_a_taken_port(local_wifi):
    ports, states = [], []
    with socket.create_server(("127.0.0.1", 0)) as other:
        taken = other.getsockname()[1]
        net = NetworkListener(
            lambda stream: None, states.append, taken, ports.append, lambda: ["127.0.0.1"]
        )
        net.start()
        wait_for(lambda: net.state is NetworkState.READY)
    assert ports and ports[0] in listener.PORTS
    assert net.addresses == (f"127.0.0.1:{ports[0]}",)
    net.close()
    assert states == [NetworkState.READY, NetworkState.OFF]
    assert "network" not in [t.name for t in threading.enumerate()]


def test_only_home_addresses():
    assert listener.is_home("192.168.1.20") and listener.is_home("10.0.0.5")
    assert not listener.is_home("8.8.8.8") and not listener.is_home("169.254.3.4")


def test_this_computers_own_address():
    """The only test that uses the real network card. A phone would come in the same way."""
    if not listener.home_addresses():
        pytest.skip("this computer isn't on a home network")
    came = threading.Event()
    net = NetworkListener(lambda stream: (came.set(), stream.close()))
    net.start()
    wait_for(lambda: net.state is NetworkState.READY)
    Door(net.addresses[0]).dial().close()
    assert came.wait(5)
    net.close()


def test_pair_from_the_page(app, pc, phone, monkeypatch):  # noqa: F811
    window = MainWindow(
        pc.store, pc.media, FakeService(pc.media), pc.manager, FakeCatalog(), FakeAccount()
    )
    window.app.art._fetch = lambda *a: None
    window.show()
    window.open(Route("devices"))
    page = window.devices
    assert "over your home network instead" in page._note.text() and page._pair.isEnabled()

    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a[2]) or answers.pop(0))
    page._pair.click()
    assert "Windows may ask" in asked[0] and not pc.manager.network_enabled
    shown = []
    show = pc.manager.show_code
    monkeypatch.setattr(pc.manager, "show_code", lambda: shown.append(show()) or shown[-1])
    page._pair.click()
    wait_in_window(app, lambda: page._code.isVisible())
    assert page._network.isChecked() and "same network" in page._steps.text()
    assert not page._firewall.isVisible()
    page.window().grab().save(os.environ.get("PICTURE", os.devnull), "PNG")
    phone.join(Door(shown[0].network_addresses[0]), shown[0].to_uri())
    wait_in_window(app, lambda: page._cards and page._code.isHidden())
    (card,) = page._cards.values()
    wait_in_window(app, lambda: "Connected over Wi-Fi" in card.status.text())
    window.close()
    window.deleteLater()
