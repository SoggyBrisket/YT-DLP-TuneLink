"""No Wi-Fi here: the simulated phone listens on this machine, and 127.0.0.1 counts as home."""

import hashlib
import ipaddress
import socket
import threading
import time

import pytest
from test_link import Device, as_peer, wait_for

from tunelink.core.model import Track
from tunelink.link import session as link
from tunelink.link.secure import HandshakeFailed, Identity
from tunelink.link.session import RemoteError
from tunelink.link.stream import SocketStream, StreamClosed
from tunelink.wifi import WifiLinks, dial, links


class Phone(Device):
    """What docs/protocol.md asks of the phone: open a door when asked, for one known PC."""

    def __init__(self, root):
        super().__init__(root, "phone")
        self.allow = True
        self.wants = 0
        self.wifi = []
        self.socks = []
        self.hosts = ["127.0.0.1"]
        self.answer = None  # who really answers the door; None is the phone itself
        self.refused = threading.Event()

    def on_wifi(self, message):
        if message["t"] == "wifi.want":
            self.wants += 1
            if self.allow:
                self.offer()

    def offer(self):
        door = socket.create_server(("127.0.0.1", 0))
        door.settimeout(5)
        threading.Thread(target=self._wait, args=(door,), daemon=True).start()
        self.session.send_wifi(
            {"t": "wifi.offer", "hosts": self.hosts, "port": door.getsockname()[1]}
        )

    def _wait(self, door):
        with door:
            try:
                sock = door.accept()[0]
            except OSError:
                return
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.socks.append(sock)
        me = self.answer or self.identity
        try:
            s = link.listen(SocketStream(sock), me, self.store, self.media, "phone", self.desk)
        except HandshakeFailed:
            self.refused.set()
            return
        s.on_wifi = self.on_wifi
        self.wifi.append(s.start())


class Pair:
    def __init__(self, root):
        self.pc, self.phone = Device(root, "pc"), Phone(root)
        self.pc.store.add_peer(as_peer(self.phone))
        self.phone.store.add_peer(as_peer(self.pc))
        self.key = self.phone.identity.public_key
        self.changes, self.library = [], []
        self.wifi = WifiLinks(
            self.pc.identity, self.pc.store, self.pc.media, "pc",
            self.changes.append, self.library.append,
        )  # fmt: skip
        self.wifi.set_enabled(True)
        self.bluetooth()

    def bluetooth(self):
        pc, phone = self.pc, self.phone
        a, b = socket.socketpair()
        got = []

        def answer():
            got.append(link.listen(SocketStream(a), pc.identity, pc.store, pc.media, "pc", pc.desk))

        t = threading.Thread(target=answer)
        t.start()
        phone.session = link.connect(
            SocketStream(b), phone.identity, phone.store, phone.media, "phone", as_peer(pc)
        )
        t.join(5)
        pc.session = got[0]
        self.wifi.attach(pc.session)
        phone.session.on_wifi = phone.on_wifi
        pc.session.start()
        phone.session.start()

    def song(self, n=1, size=2_000_000):
        f = self.phone.add_song(n, size)
        self.pc.store.add_track(Track(f.track_id, "Song"))
        return f

    def lift(self):
        self.phone.offer()
        wait_for(lambda: self.wifi.on_wifi(self.key))
        wait_for(lambda: self.phone.wifi)

    def arrived(self, f):
        path = self.pc.media.find(f.track_id)
        return path is not None and hashlib.sha256(path.read_bytes()).hexdigest() == f.sha256


@pytest.fixture
def pair(tmp_path, monkeypatch):
    here = ipaddress.ip_network("127.0.0.1/32")
    monkeypatch.setattr(dial, "HOME_NETWORKS", [*dial.HOME_NETWORKS, here])
    p = Pair(tmp_path)
    yield p
    p.wifi.close()
    p.pc.session.close()
    for s in p.phone.wifi:
        s.close()


def test_a_copy_starts_on_bluetooth_and_moves_to_wifi_in_mid_song(pair):
    f = pair.song()
    pair.phone.allow = False  # until the first piece has come over Bluetooth
    used = []

    def progress(done, size):
        used.append(pair.wifi.on_wifi(pair.key))
        if len(used) == 1:
            wait_for(lambda: pair.phone.wants == 1)
            pair.lift()

    assert pair.wifi.fetch_file(pair.key, f, progress).track_id == f.track_id
    assert pair.arrived(f)
    assert used[0] is False and all(used[1:])
    assert pair.changes == [pair.key]


def test_a_copy_asks_the_phone_for_wifi(pair):
    assert pair.wifi.fetch_file(pair.key, pair.song())
    wait_for(lambda: pair.wifi.on_wifi(pair.key))


def test_losing_wifi_in_mid_song_continues_on_bluetooth(pair):
    pair.lift()
    f = pair.song()
    pair.phone.allow = False
    seen = []

    def progress(done, size):
        seen.append(done)
        if len(seen) == 2:
            pair.phone.socks[-1].shutdown(socket.SHUT_RDWR)

    assert pair.wifi.fetch_file(pair.key, f, progress)
    assert pair.arrived(f)
    assert seen == sorted(set(seen)), "nothing was copied twice"
    assert not pair.wifi.on_wifi(pair.key)
    assert pair.wifi.best(pair.key) is pair.pc.session


def test_losing_bluetooth_in_mid_song_continues_on_wifi(pair):
    pair.lift()
    f = pair.song()
    pair.phone.session.close()
    assert pair.wifi.fetch_file(pair.key, f)
    assert pair.arrived(f)
    pair.phone.wifi[-1].notify_library_changed()
    wait_for(lambda: pair.library == [pair.key])
    old = pair.wifi.best(pair.key)
    pair.bluetooth()  # and Bluetooth coming back leaves Wi-Fi alone
    assert pair.wifi.best(pair.key) is old


def test_no_link_left_raises_and_the_next_try_resumes(pair):
    pair.wifi.set_enabled(False)
    f = pair.song()
    with pytest.raises(StreamClosed):
        pair.wifi.fetch_file(pair.key, f, lambda done, size: pair.phone.session.close())
    pair.bluetooth()
    seen = []
    assert pair.wifi.fetch_file(pair.key, f, lambda done, size: seen.append(done))
    assert seen[0] > link.BULK_RANGE
    assert pair.arrived(f)


def test_cancel_and_bad_song(pair):
    f = pair.song()
    cancel = threading.Event()
    assert pair.wifi.fetch_file(pair.key, f, lambda *a: cancel.set(), cancel) is None
    missing = type(f)("yt:nothere0000", "", 5, "0" * 64, "audio/mp4")
    with pytest.raises(RemoteError):
        pair.wifi.fetch_file(pair.key, missing)


def test_a_phone_that_stops_answering_on_wifi_does_not_stop_the_copy(pair, monkeypatch):
    monkeypatch.setattr(link, "REPLY_SECONDS", 0.3)
    pair.lift()
    f = pair.song()
    pair.phone.allow = False
    pair.phone.wifi[-1]._serve = lambda kind, m: None
    assert pair.wifi.fetch_file(pair.key, f)
    assert pair.arrived(f) and not pair.wifi.on_wifi(pair.key)


def test_silence_ends_wifi_soon(pair, monkeypatch):
    monkeypatch.setattr(dial, "SILENCE_SECONDS", 0.3)
    pair.lift()  # nothing to say for 15 seconds, so 0.3 passes in silence
    wait_for(lambda: not pair.wifi.on_wifi(pair.key))
    assert not pair.pc.session.closed


def test_switched_off_means_no_wifi_at_all(pair, monkeypatch):
    pair.lift()
    pair.wifi.set_enabled(False)
    wait_for(lambda: pair.phone.wifi[-1].closed)
    monkeypatch.setattr(links, "dial", lambda *a: pytest.fail("dialed while off"))
    pair.phone.offer()
    f = pair.song()
    assert pair.wifi.fetch_file(pair.key, f)
    assert pair.phone.wants == 0


def test_a_phone_without_wifi_is_not_asked_for_every_song(pair):
    pair.phone.allow = False
    for n in range(3):
        assert pair.wifi.fetch_file(pair.key, pair.song(n, 1000))
    wait_for(lambda: pair.phone.wants == 1)


def test_someone_else_at_the_address_gets_nowhere(pair):
    pair.phone.answer = Identity.generate()
    pair.phone.offer()
    assert pair.phone.refused.wait(5)
    wait_for(lambda: pair.wifi._phones[pair.key].dialing is None)
    assert not pair.wifi.on_wifi(pair.key)
    assert not pair.pc.session.closed


def test_only_home_addresses_are_dialed(pair, monkeypatch):
    dialed = []
    monkeypatch.setattr(links, "dial", lambda host, port: dialed.append(host))
    pair.phone.hosts = ["8.8.8.8", "169.254.1.1", "192.168.1.7", "100.64.0.1"]
    pair.phone.offer()
    wait_for(lambda: dialed)
    wait_for(lambda: pair.wifi._phones[pair.key].dialing is None)
    assert dialed == ["192.168.1.7"]


@pytest.mark.parametrize(
    "offer",
    [
        {},
        {"hosts": [], "port": 5000},
        {"hosts": ["10.0.0.1"] * 5, "port": 5000},
        {"hosts": ["home.example"], "port": 5000},
        {"hosts": [5], "port": 5000},
        {"hosts": ["10.0.0.1"], "port": 80},
        {"hosts": ["10.0.0.1"], "port": True},
    ],
)
def test_malformed_offers_are_refused(offer):
    with pytest.raises(ValueError):
        dial.read_offer(offer)


def test_unpairing_here_ends_both_links_and_tells_the_phone(pair):
    pair.lift()
    pair.pc.store.remove_peer(pair.key)
    pair.wifi.unpair(pair.key)
    wait_for(lambda: pair.pc.session.closed and pair.phone.wifi[-1].closed)
    wait_for(lambda: not pair.phone.store.peers())
    assert pair.wifi.best(pair.key) is None


@pytest.mark.parametrize("over", ["wifi", "bluetooth"])
def test_unpairing_on_the_phone_over_either_link_ends_both(pair, over):
    pair.lift()
    (pair.phone.wifi[-1] if over == "wifi" else pair.phone.session).unpair()
    wait_for(lambda: pair.pc.session.closed and not pair.wifi.on_wifi(pair.key))
    assert not pair.pc.store.peers()


def test_unpairing_wins_over_a_link_that_is_opening(pair, monkeypatch):
    opened, go = [], threading.Event()
    connect = link.connect

    def slow(*args):
        session = connect(*args)
        opened.append(session)
        go.wait(5)
        return session

    monkeypatch.setattr(links.link, "connect", slow)
    pair.phone.offer()
    wait_for(lambda: opened)
    pair.pc.store.remove_peer(pair.key)
    pair.wifi.unpair(pair.key)
    go.set()
    wait_for(lambda: opened[0].closed)
    assert pair.changes == []


def test_close_is_quick_even_while_a_link_is_opening(pair):
    door = socket.create_server(("127.0.0.1", 0))  # accepts, and never says a word
    offer = {"t": "wifi.offer", "hosts": ["127.0.0.1"], "port": door.getsockname()[1]}
    pair.phone.session.send_wifi(offer)
    wait_for(lambda: pair.wifi._phones[pair.key].opening)
    thread = pair.wifi._phones[pair.key].dialing
    start = time.monotonic()
    pair.wifi.close()
    assert time.monotonic() - start < 1
    assert not thread.is_alive()
    door.close()
