import hashlib
import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest
from noise.connection import Keypair, NoiseConnection

from tunelink.core.model import Peer, Track
from tunelink.core.store import LargeRemoval, Store
from tunelink.link import session as link
from tunelink.link.pairing import OFFER_SECONDS, PairingDesk, PairingOffer
from tunelink.link.secure import HandshakeFailed, Identity
from tunelink.link.session import RemoteError
from tunelink.link.stream import SocketStream, StreamClosed
from tunelink.media.service import MediaFolder


class Device:
    def __init__(self, root, name):
        self.name = name
        self.store = Store(root / f"{name}.db")
        self.media = MediaFolder(root / name, self.store)
        self.identity = Identity.generate()
        self.now = 0.0
        self.desk = PairingDesk(clock=lambda: self.now)
        self.session = None

    def add_song(self, n, size=300_000):
        track = Track(f"yt:{n:011d}", f"Song {n}")
        self.store.add_track(track)
        source = self.media.root / "incoming"
        source.write_bytes(os.urandom(size))
        return self.media.adopt(track.id, source, "audio/mp4")


class Tap(SocketStream):
    """Records what crosses the air."""

    def __init__(self, sock):
        super().__init__(sock)
        self.sent = bytearray()

    def write(self, data):
        self.sent += data
        super().write(data)


@pytest.fixture
def pc(tmp_path):
    return Device(tmp_path, "pc")


@pytest.fixture
def phone(tmp_path):
    return Device(tmp_path, "phone")


@pytest.fixture
def join(pc, phone):
    opened = []

    def run(to, start=True):
        a, b = socket.socketpair()
        taps = Tap(a), Tap(b)
        result = {}

        def answer():
            try:
                result["pc"] = link.listen(
                    taps[1], pc.identity, pc.store, pc.media, "My PC", pc.desk
                )
            except HandshakeFailed as e:
                result["error"] = e

        t = threading.Thread(target=answer)
        t.start()
        try:
            phone.session = link.connect(
                taps[0], phone.identity, phone.store, phone.media, "My phone", to
            )
        finally:
            t.join(5)
            run.pc_error = result.get("error")
        pc.session = result["pc"]
        opened.extend([pc.session, phone.session])
        if start:
            pc.session.start()
            phone.session.start()
        return taps

    yield run
    for s in opened:
        s.close()


def offer(pc):
    # Go through the text in the QR code, as a real phone would.
    return PairingOffer.from_uri(pc.desk.open("My PC", pc.identity.public_key).to_uri())


def as_peer(d):
    return Peer(d.identity.public_key, d.store.device_id, d.name, 0)


def wait_for(condition):
    end = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_pair_then_reconnect_without_the_code(pc, phone, join):
    join(offer(pc))
    assert [p.name for p in pc.store.peers()] == ["My phone"]
    assert [p.name for p in phone.store.peers()] == ["My PC"]
    phone.session.close()
    wait_for(lambda: pc.session.closed)
    join(phone.store.peers()[0])
    assert phone.session.peer.device_id == pc.store.device_id


def test_code_works_once(pc, phone, join):
    code = offer(pc)
    join(code)
    with pytest.raises(HandshakeFailed):
        join(code)
    assert len(pc.store.peers()) == 1


def test_expired_wrong_or_closed_codes_are_refused(pc, phone, join):
    code = offer(pc)
    pc.now = OFFER_SECONDS
    with pytest.raises(HandshakeFailed):
        join(code)
    code = offer(pc)
    wrong = PairingOffer(code.name, code.static_key, os.urandom(32), code.token)
    with pytest.raises(HandshakeFailed):
        join(wrong)
    impostor = PairingOffer(code.name, Identity.generate().public_key, code.secret, code.token)
    with pytest.raises(HandshakeFailed):
        join(impostor)
    pc.desk.close()
    with pytest.raises(HandshakeFailed):
        join(code)
    assert pc.store.peers() == phone.store.peers() == []


def test_a_guessed_token_does_not_use_up_the_code(pc, phone, join):
    code = offer(pc)
    with pytest.raises(HandshakeFailed):
        join(PairingOffer(code.name, code.static_key, os.urandom(32), code.token))
    join(code)
    assert len(pc.store.peers()) == 1


def test_unknown_device_cannot_reconnect(pc, phone, join):
    with pytest.raises(HandshakeFailed):
        join(as_peer(pc))


def test_unpairing_removes_both_sides_and_blocks_return(pc, phone, join):
    join(offer(pc))
    pc.session.unpair()
    wait_for(lambda: phone.store.peers() == [])
    with pytest.raises(HandshakeFailed):
        join(as_peer(pc))


def test_replayed_pairing_message_changes_nothing(pc, phone, join):
    taps = join(offer(pc))
    pc.store.remove_peer(phone.identity.public_key)
    a, b = socket.socketpair()
    a.sendall(bytes(taps[0].sent))  # everything the phone ever sent, replayed
    a.shutdown(socket.SHUT_WR)
    with pytest.raises(HandshakeFailed):
        link.listen(SocketStream(b), pc.identity, pc.store, pc.media, "My PC", pc.desk)
    assert pc.store.peers() == []


def test_nothing_readable_crosses_the_link(pc, phone, join):
    pc.store.create_playlist("Very secret playlist")
    taps = join(offer(pc))
    phone.session.sync_library()
    air = bytes(taps[0].sent + taps[1].sent)
    assert phone.store.playlists()
    for text in (b"Very secret", b"playlist", b"My phone", b"hello", phone.identity.public_key):
        assert text not in air


def test_altered_message_ends_the_link(pc, phone, join):
    join(offer(pc), start=False)
    channel = phone.session._channel
    body = bytearray(channel._noise.encrypt(b"\x00{}"))
    body[0] ^= 1
    channel._stream.write(len(body).to_bytes(2, "big") + bytes(body))
    with pytest.raises(StreamClosed):
        pc.session._channel.recv()


def test_library_syncs_both_ways(pc, phone, join):
    p = pc.store.create_playlist("From PC")
    for n in range(400):  # several batches
        pc.store.add_to_playlist(p, Track(f"yt:{n:011d}", f"Sång {n} 音楽"))
    phone.store.create_playlist("From phone")
    join(offer(pc))
    phone.session.sync_library()
    pc.session.sync_library()
    names = ["From PC", "From phone"]
    assert [x.name for x in pc.store.playlists()] == names
    assert [x.name for x in phone.store.playlists()] == names
    assert len(phone.store.items(p)) == 400


def test_large_removal_asks_first(pc, phone, join):
    for n in range(30):
        pc.store.add_track(Track(f"yt:{n:011d}", "x"))
    join(offer(pc))
    phone.session.sync_library()
    for t in phone.store.tracks():
        phone.store.remove_track(t.id)
    with pytest.raises(LargeRemoval):
        pc.session.sync_library()
    assert len(pc.store.tracks()) == 30
    pc.session.sync_library(allow_large_removal=True)
    assert pc.store.tracks() == []


@pytest.mark.parametrize("direction", ["pc to phone", "phone to pc"])
def test_audio_copies_both_ways(pc, phone, join, direction):
    source, target = (pc, phone) if direction == "pc to phone" else (phone, pc)
    original = source.add_song(1, size=700_001)
    join(offer(pc))
    target.session.sync_library()
    (f,) = target.session.missing_files()
    copy = target.session.fetch_file(f)
    data = target.media.find(f.track_id).read_bytes()
    assert hashlib.sha256(data).hexdigest() == original.sha256 == copy.sha256
    assert target.session.missing_files() == []


def test_interrupted_copy_resumes(pc, phone, join):
    pc.add_song(1, size=900_000)
    join(offer(pc))
    phone.session.sync_library()
    (f,) = phone.session.missing_files()
    cancel, seen = threading.Event(), []

    def progress(done, total):
        seen.append(done)
        cancel.set()

    assert phone.session.fetch_file(f, progress, cancel) is None
    phone.session.close()
    wait_for(lambda: pc.session.closed)
    join(phone.store.peers()[0])
    second = []
    phone.session.fetch_file(f, lambda done, total: second.append(done))
    assert second[0] > seen[-1] and second[-1] == 900_000


def test_damaged_copy_is_thrown_away(pc, phone, join):
    f = pc.add_song(1)
    path = pc.media.find(f.track_id)
    join(offer(pc))
    phone.session.sync_library()
    (remote,) = phone.session.missing_files()
    path.write_bytes(os.urandom(f.size))
    with pytest.raises(link.ProtocolError):
        phone.session.fetch_file(remote)
    assert phone.media.find(f.track_id) is None
    assert list(phone.media.root.iterdir()) == []


def test_seeking_reads_the_right_bytes_and_refuses_bad_ranges(pc, phone, join):
    f = pc.add_song(1)
    data = pc.media.find(f.track_id).read_bytes()
    join(offer(pc))
    assert phone.session.read(f, 123_456, 50_000) == data[123_456:173_456]
    assert phone.session.read(f, f.size - 10, 50_000) == data[-10:]
    assert phone.session.read(f, f.size, 10) == b""
    with pytest.raises(RemoteError):
        phone.session.read(f, -5, 10)


def test_playing_goes_ahead_of_bulk_copying(pc, phone, join):
    f = pc.add_song(1, size=2_000_000)
    join(offer(pc), start=False)
    order = []
    send = pc.session._channel.send

    def slow_send(frame):  # about the speed of Bluetooth
        if frame[0] == link.DATA:
            order.append(link._DATA_HEADER.unpack_from(frame)[1])
            time.sleep(0.005)
        send(frame)

    pc.session._channel.send = slow_send
    pc.session.start()
    phone.session.start()
    bulk = threading.Thread(target=lambda: phone.session.read(f, 0, 1_000_000, playing=False))
    bulk.start()
    wait_for(lambda: len(order) > 3)
    phone.session.read(f, 1_500_000, 160_000)
    bulk.join(5)
    playing = [i for i, req in enumerate(order) if req == 2]
    assert len(playing) == 10
    assert playing[-1] - playing[0] == 9  # nothing from the bulk copy in between
    assert order[-1] == 1


def test_lost_link_ends_waiting_calls(pc, phone, join):
    f = pc.add_song(1)
    join(offer(pc), start=False)
    phone.session.start()  # the PC never answers
    threading.Timer(0.1, pc.session.close).start()
    with pytest.raises(StreamClosed):
        phone.session.read(f, 0, 100)


def test_hostile_messages_close_the_link(pc, phone, join):
    join(offer(pc))
    phone.session._send({"t": "file.get", "req": "x"})
    wait_for(lambda: pc.session.closed)


VECTORS = Path(__file__).parents[2] / "protocol" / "noise-vectors.json"


@pytest.mark.filterwarnings("ignore:One of ephemeral keypairs")
@pytest.mark.parametrize(
    "v", json.loads(VECTORS.read_text())["vectors"], ids=lambda v: v["protocol_name"]
)
def test_encryption_matches_published_noise_vectors(v):
    """The phone uses another Noise library. Both must match these, or they can't talk."""
    sides = []
    for who in ("init", "resp"):
        n = NoiseConnection.from_name(v["protocol_name"].encode())
        n.set_as_initiator() if who == "init" else n.set_as_responder()
        n.set_prologue(bytes.fromhex(v[f"{who}_prologue"]))
        for kind, key in ((Keypair.STATIC, "static"), (Keypair.EPHEMERAL, "ephemeral")):
            n.set_keypair_from_private_bytes(kind, bytes.fromhex(v[f"{who}_{key}"]))
        if f"{who}_psks" in v:
            n.set_psks(bytes.fromhex(v[f"{who}_psks"][0]))
        sides.append(n)
    sides[0].set_keypair_from_public_bytes(
        Keypair.REMOTE_STATIC, bytes.fromhex(v["init_remote_static"])
    )
    for n in sides:
        n.start_handshake()
    for i, m in enumerate(v["messages"]):
        source, target = sides[i % 2], sides[1 - i % 2]
        payload = bytes.fromhex(m["payload"])
        sealed = bytes(source.write_message(payload) if i < 2 else source.encrypt(payload))
        assert sealed.hex() == m["ciphertext"]
        opened = target.read_message(sealed) if i < 2 else target.decrypt(sealed)
        assert opened == payload
