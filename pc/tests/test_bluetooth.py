"""No radio here: sockets stand in for RFCOMM and FakeRadio for Windows."""

import ctypes
import queue
import socket
import threading
import time
import uuid

import pytest

from tunelink.bluetooth import BluetoothListener, ListenerState, listener, obex, speed, windows
from tunelink.bluetooth.stream import RfcommStream
from tunelink.core.store import Store
from tunelink.link import session as link
from tunelink.link.pairing import PairingDesk, PairingOffer
from tunelink.link.secure import Identity
from tunelink.link.stream import StreamClosed
from tunelink.media.service import MediaFolder

ADDRESS = "AA:BB:CC:DD:EE:FF"


def wait_for(condition):
    end = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.fixture
def ends():
    a, b = socket.socketpair()
    yield RfcommStream(a), b
    a.close()
    b.close()


def closed_after(stream, action):
    """Run action on a thread, close the stream, and return what action raised."""
    raised = queue.Queue()

    def run():
        try:
            action()
        except Exception as e:
            raised.put(e)

    threading.Thread(target=run, daemon=True).start()
    time.sleep(0.1)
    assert raised.empty(), "should have been blocked"
    stream.close()
    return raised.get(timeout=2)


# --- stream -------------------------------------------------------------------------


def test_reads_across_small_pieces(ends):
    stream, other = ends
    for piece in (b"ab", b"c", b"defg"):
        other.sendall(piece)
    assert stream.read_exactly(5) == b"abcde"
    assert stream.read_exactly(2) == b"fg"


def test_close_wakes_a_blocked_read(ends):
    stream, _ = ends
    assert isinstance(closed_after(stream, lambda: stream.read_exactly(1)), StreamClosed)
    stream.close()


def test_close_wakes_a_blocked_write(ends):
    stream, _ = ends
    assert isinstance(closed_after(stream, lambda: stream.write(bytes(10**8))), StreamClosed)


def test_other_side_leaving_ends_a_read(ends):
    stream, other = ends
    other.sendall(b"ab")
    other.close()
    with pytest.raises(StreamClosed):
        stream.read_exactly(3)


def test_timeout_covers_the_whole_read(ends):
    stream, other = ends
    stream.set_timeout(0.3)
    stop = threading.Event()

    def drip():
        while not stop.wait(0.1):
            try:
                other.send(b"x")
            except OSError:
                return

    threading.Thread(target=drip, daemon=True).start()
    start = time.monotonic()
    with pytest.raises(StreamClosed):
        stream.read_exactly(1000)
    stop.set()
    assert time.monotonic() - start < 2


def test_stuck_write_times_out(ends):
    stream, _ = ends
    stream.set_timeout(0.2)
    with pytest.raises(StreamClosed):
        stream.write(bytes(10**8))


# --- listener -----------------------------------------------------------------------


class FakeRadio:
    def __init__(self):
        self.on = True
        self.incoming = queue.Queue()
        self.published = 0
        self.discoverable = False

    def adapter(self):
        return windows.Adapter(ADDRESS, "PC") if self.on else None

    def allow_incoming(self):
        raise OSError("already allowed")  # must not stop the listener

    def set_discoverable(self, on):
        self.discoverable = on

    def open_server(self, service, name):
        assert str(service) == "7b0f4c52-6d1e-4f0a-9c55-2f1f3a8e6d10"
        self.published += 1
        return self

    def accept(self, seconds):
        try:
            return self.incoming.get(timeout=min(seconds, 0.02))
        except queue.Empty:
            return None

    def close(self):
        self.published -= 1

    def dial(self):
        a, b = socket.socketpair()
        self.incoming.put(a)
        return RfcommStream(b)


@pytest.fixture
def radio(monkeypatch):
    monkeypatch.setattr(listener, "CHECK_SECONDS", 0.05)
    monkeypatch.setattr(listener, "RETRY_SECONDS", 0.05)
    return FakeRadio()


@pytest.fixture
def listen(radio):
    made = []

    def run(on_connection=lambda s: None):
        states = []
        made.append(BluetoothListener(on_connection, states.append, radio))
        made[-1].start()
        return made[-1], states

    yield run
    for each in made:
        each.close()


def test_pairs_and_syncs_over_the_listener(tmp_path, radio, listen):
    def device(name):
        store = Store(tmp_path / f"{name}.db")
        return Identity.generate(), store, MediaFolder(tmp_path / name, store), name

    pc, phone, desk, sessions = device("pc"), device("phone"), PairingDesk(), queue.Queue()
    server, _ = listen(lambda s: sessions.put(link.listen(s, *pc, desk).start()))
    wait_for(lambda: server.address)
    offer = PairingOffer.from_uri(desk.open("pc", pc[0].public_key, server.address).to_uri())
    assert offer.bluetooth_address == ADDRESS
    theirs = link.connect(radio.dial(), *phone, offer).start()
    ours = sessions.get(timeout=5)
    playlist = pc[1].create_playlist("Road trip")
    theirs.sync_library()
    assert playlist in [p.id for p in phone[1].playlists()]
    theirs.close()
    wait_for(lambda: ours.closed)


def test_recovers_when_bluetooth_is_switched_off_and_on(radio, listen):
    server, states = listen()
    wait_for(lambda: server.state is ListenerState.READY)
    server.set_discoverable(True)
    wait_for(lambda: radio.discoverable)
    radio.on = False
    wait_for(lambda: server.state is ListenerState.OFF)
    assert server.address is None
    radio.discoverable = False
    radio.on = True
    wait_for(lambda: server.state is ListenerState.READY and radio.discoverable)
    server.close()
    server.close()
    assert [s.name for s in states] == ["READY", "OFF", "READY", "CLOSED"]
    assert radio.published == 0
    assert not radio.discoverable


def test_a_failing_handler_closes_only_its_own_stream(radio, listen):
    calls = []

    def handler(stream):
        calls.append(stream)
        if len(calls) == 1:
            raise ValueError("bad handshake")
        stream.write(b"hi")

    listen(handler)
    with pytest.raises(StreamClosed):
        radio.dial().read_exactly(1)
    assert radio.dial().read_exactly(2) == b"hi"


def test_too_many_connections_are_refused(radio, listen):
    release = threading.Event()
    listen(lambda s: release.wait(5))
    held = [radio.dial() for _ in range(listener.MAX_HANDLERS)]
    extra = radio.dial()
    extra.set_timeout(3)
    with pytest.raises(StreamClosed, match="closed the link"):
        extra.read_exactly(1)
    release.set()
    assert held


def test_says_so_when_not_on_windows(monkeypatch):
    monkeypatch.setattr(listener.sys, "platform", "linux")
    states = queue.Queue()
    server = BluetoothListener(lambda s: None, states.put)
    server.start()
    assert states.get(timeout=5) is ListenerState.UNSUPPORTED
    server.close()
    assert states.empty()


# --- Windows structures -------------------------------------------------------------


def test_layouts_match_the_windows_headers():
    """Sizes and offsets printed by a C program built with the 64-bit Windows headers."""

    def layout(cls, *fields):
        return [ctypes.sizeof(cls), *(getattr(cls, f).offset for f in fields)]

    assert layout(windows.SockaddrBth, "address", "service", "port") == [30, 2, 10, 26]
    assert layout(windows.CsaddrInfo, "remote", "socket_type") == [40, 16, 32]
    assert layout(
        windows.WsaQuerySet, "service", "namespace", "address_count", "addresses", "blob"
    ) == [120, 16, 40, 88, 96, 112]
    assert layout(windows.RadioInfo, "address", "name", "device_class") == [520, 8, 16, 512]
    assert layout(windows.DeviceSearchParams, "timeout", "radio") == [40, 24, 32]
    assert layout(windows.DeviceInfo, "address", "device_class", "authenticated", "name") == [
        560, 8, 16, 28, 64,
    ]  # fmt: skip


def test_addresses_and_guids():
    assert windows.format_address(windows.parse_address(ADDRESS)) == ADDRESS
    with pytest.raises(ValueError):
        windows.parse_address("AA:BB")
    guid = windows.Guid.of(uuid.UUID("00112233-4455-6677-8899-aabbccddeeff"))
    assert bytes(guid).hex() == "33221100554477668899aabbccddeeff"


# --- speed test ---------------------------------------------------------------------


def phone(sock, answers=(0x90,), max_packet=1000):
    """A pretend OBEX receiver. Returns the queue that will hold what it received."""
    out = queue.Queue()

    def run():
        stream, body, codes = RfcommStream(sock), bytearray(), []
        try:
            while True:
                head = stream.read_exactly(3)
                rest = stream.read_exactly(int.from_bytes(head[1:], "big") - 3)
                assert len(rest) + 3 <= max_packet
                codes.append(head[0])
                reply = b""
                if head[0] == obex.CONNECT:
                    code, reply = 0xA0, bytes([0x10, 0]) + max_packet.to_bytes(2, "big")
                elif head[0] in (obex.PUT, obex.PUT_FINAL):
                    while rest:
                        if rest[0] == obex.LENGTH:
                            rest = rest[5:]
                            continue
                        size = int.from_bytes(rest[1:3], "big")
                        if rest[0] in (obex.BODY, obex.END_OF_BODY):
                            body += rest[3:size]
                        rest = rest[size:]
                    code = 0xA0 if head[0] == obex.PUT_FINAL else answers[0]
                else:
                    code = 0xA0
                stream.write(bytes([code]) + (len(reply) + 3).to_bytes(2, "big") + reply)
        except StreamClosed:
            out.put((len(body), codes))

    threading.Thread(target=run, daemon=True).start()
    return out


def test_speed_test_sends_the_whole_file(ends):
    stream, other = ends
    received = phone(other)
    result = obex.send_test_file(stream, 20_000, 60)
    stream.close()
    size, codes = received.get(timeout=5)
    assert (size, codes[-2:]) == (20_000, [obex.PUT_FINAL, obex.DISCONNECT])
    assert result.complete and result.bytes == 20_000 - 64


def test_speed_test_stops_at_the_time_limit(ends):
    stream, other = ends
    received = phone(other)
    ticks = iter(range(1000))
    result = obex.send_test_file(stream, 10**6, 5, clock=lambda: next(ticks))
    stream.close()
    assert received.get(timeout=5)[1][-1] == obex.ABORT
    assert not result.complete and 0 < result.bytes < 10**6


def test_speed_test_declined_on_the_phone(ends):
    stream, other = ends
    phone(other, answers=(0xC3,))
    with pytest.raises(obex.Refused):
        obex.send_test_file(stream, 20_000, 60)


def test_report_reads_plainly():
    text = speed.report(obex.Measured(3_750_000, 20.0, True))
    assert "1.50 Mbit/s" in text
    assert "20 seconds" in text and "34 minutes" in text and "5.7 hours" in text
    assert "12 times faster" in text
