"""A phone without a phone: the real protocol code on both sides of a local socket pair.
Nothing here uses Bluetooth."""

import enum
import os
import socket
import threading
import time

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link import session as link
from tunelink.link.pairing import PairingDesk, PairingOffer
from tunelink.link.secure import Identity
from tunelink.link.stream import SocketStream
from tunelink.media.service import MediaFolder

State = enum.Enum("State", ["STARTING", "READY", "OFF", "UNSUPPORTED", "CLOSED"])


class FakeListener:
    """The same shape as tunelink.bluetooth.BluetoothListener."""

    address = "AA:BB:CC:DD:EE:FF"

    def __init__(self, on_connection, on_state):
        self._on_connection, self._on_state = on_connection, on_state
        self.state = State.STARTING
        self.discoverable = False

    def start(self):
        self.change(State.READY)

    def change(self, state):
        self.state = state
        self._on_state(state)

    def close(self):
        self.state = State.CLOSED

    def set_discoverable(self, on):
        self.discoverable = on

    def dial(self):
        """What a phone does: returns its end of a new connection."""
        ours, theirs = socket.socketpair()
        threading.Thread(
            target=self._on_connection, args=(SocketStream(ours),), daemon=True
        ).start()
        return SocketStream(theirs)


class SlowStream(SocketStream):
    """Sends about as fast as Bluetooth: 1.5 Mbit/s."""

    def write(self, data):
        time.sleep(len(data) * 8 / 1.5e6)
        super().write(data)


class Phone:
    def __init__(self, root, name="My phone"):
        self.name = name
        self.store = Store(root / f"{name}.db")
        self.media = MediaFolder(root / name, self.store)
        self.identity = Identity.generate()
        self.session = None
        self.wants = 0  # how often the PC asked for Wi-Fi
        self.wifi = []

    def on_wifi(self, message):
        """Open a door on this machine, as docs/protocol.md asks of the phone."""
        if message["t"] == "wifi.want":
            self.wants += 1
            self.open_wifi()

    def open_wifi(self):
        door = socket.create_server(("127.0.0.1", 0))
        door.settimeout(5)
        threading.Thread(target=self._answer, args=(door,), daemon=True).start()
        port = door.getsockname()[1]
        self.session.send_wifi({"t": "wifi.offer", "hosts": ["127.0.0.1"], "port": port})

    def _answer(self, door):
        with door:
            sock = door.accept()[0]
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s = link.listen(
            SocketStream(sock), self.identity, self.store, self.media, self.name, PairingDesk()
        )
        self.wifi.append(s.start())

    def close(self):
        for s in (self.session, *self.wifi):
            if s:
                s.close()

    def add_song(self, n, data=None, mime="audio/mp4", title=None):
        track = Track(f"yt:{n:011d}", title or f"Song {n}")
        self.store.add_track(track)
        source = self.media.root / "incoming"
        source.write_bytes(data or os.urandom(300_000))
        self.media.adopt(track.id, source, mime)
        return track

    def join(self, listener, to, slow=False):
        """Pair with a scanned code, given as its text, or reconnect to a Peer."""
        if isinstance(to, str):
            to = PairingOffer.from_uri(to)
        stream = listener.dial()
        if slow:
            stream = SlowStream(stream._sock)
        self.session = link.connect(stream, self.identity, self.store, self.media, self.name, to)
        self.session.on_wifi = self.on_wifi
        return self.session.start()


def wait_for(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)
