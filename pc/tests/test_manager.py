import os
import stat
import sys
import threading
import time

import pytest
from simulated import FakeListener, Phone, State, wait_for

from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link import keys, manager
from tunelink.link.manager import LinkManager
from tunelink.link.pairing import OFFER_SECONDS, PairingDesk
from tunelink.link.secure import HandshakeFailed, Identity
from tunelink.media.service import MediaFolder
from tunelink.wifi import links


class Pc:
    def __init__(self, root):
        self.root = root
        self.store = Store(root / "pc.db")
        self.media = MediaFolder(root / "pc", self.store)
        self.now = 0.0
        self.open()

    def open(self):
        self.events = []
        desk = PairingDesk(clock=lambda: self.now)
        key = self.root / "device.key"
        self.manager = LinkManager(self.store, self.media, "My PC", key, FakeListener, desk)
        self.listener = self.manager._listener
        self.manager.on_event = self.events.append
        self.manager.start()

    @property
    def device(self):
        (d,) = self.manager.devices()
        return d

    def code(self):
        return self.manager.show_code().to_uri()

    def paired(self):
        return [e.peer.name for e in self.events if e.kind == "paired"]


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


def synced(pc):
    wait_for(lambda: pc.manager.devices() and pc.device.synced and not pc.device.syncing)


# --- the key ------------------------------------------------------------------------


def test_the_key_is_kept(tmp_path):
    path = tmp_path / "device.key"
    first = keys.load_or_create(path)
    assert keys.load_or_create(path) == first
    assert keys.replace(path) != first
    assert os.listdir(tmp_path) == ["device.key"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows encrypts the key instead")
def test_the_key_file_is_private(tmp_path):
    keys.load_or_create(tmp_path / "device.key")
    assert stat.S_IMODE((tmp_path / "device.key").stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_windows_encrypts_the_key(tmp_path):
    identity = keys.load_or_create(tmp_path / "device.key")
    assert identity.private_key not in (tmp_path / "device.key").read_bytes()


@pytest.mark.parametrize("saved", [b"", b"TLKEY1 plain\nshort", b"TLKEY1 dpapi\n" + bytes(99)])
def test_a_key_that_cannot_be_opened_is_not_replaced_unasked(tmp_path, saved):
    path = tmp_path / "device.key"
    path.write_bytes(saved)
    pc = Pc(tmp_path)
    assert pc.manager.key_problem
    assert path.read_bytes() == saved
    assert pc.listener.state is State.STARTING  # not listening
    pc.manager.reset_key()
    assert pc.manager.key_problem is None and pc.listener.state is State.READY
    pc.manager.stop()


# --- pairing ------------------------------------------------------------------------


def test_pair_then_reconnect_after_a_restart(pc, phone):
    phone.join(pc.listener, pc.code())
    wait_for(lambda: pc.paired() == ["My phone"])
    synced(pc)
    assert pc.device.connected
    pc.manager.stop()
    wait_for(lambda: phone.session.closed)
    pc.open()
    assert not pc.device.connected
    phone.join(pc.listener, phone.store.peers()[0])
    synced(pc)
    assert pc.paired() == []


@pytest.mark.parametrize("end", ["hidden", "expired", "used"])
def test_a_code_that_ended_is_refused(pc, phone, tmp_path, end):
    code = pc.code()
    assert pc.listener.discoverable
    if end == "hidden":
        pc.manager.hide_code()
        assert not pc.listener.discoverable
    elif end == "expired":
        pc.now = OFFER_SECONDS
    else:
        Phone(tmp_path, "First").join(pc.listener, code)
        wait_for(lambda: pc.paired())
    before = len(pc.store.peers())
    with pytest.raises(HandshakeFailed):
        phone.join(pc.listener, code)
    assert len(pc.store.peers()) == before


def test_unpairing_cuts_the_link_and_blocks_return(pc, phone):
    phone.join(pc.listener, pc.code())
    synced(pc)
    me = phone.store.peers()[0]
    pc.manager.unpair(phone.identity.public_key)
    assert pc.manager.devices() == []
    wait_for(lambda: phone.session.closed)
    assert phone.store.peers() == []
    with pytest.raises(HandshakeFailed):
        phone.join(pc.listener, me)


def test_unpairing_works_when_the_device_stopped_reading(pc, phone, monkeypatch):
    monkeypatch.setattr(links, "UNPAIR_SECONDS", 0.2)
    phone.join(pc.listener, pc.code())
    synced(pc)
    session = pc.manager._links[phone.identity.public_key].session
    with session._channel._write_lock:  # as if a write never finished
        pc.manager.unpair(phone.identity.public_key)
        wait_for(lambda: session.closed)


def test_the_phone_can_unpair(pc, phone):
    phone.join(pc.listener, pc.code())
    synced(pc)
    phone.session.unpair()
    wait_for(lambda: pc.manager.devices() == [])


def test_a_new_link_replaces_the_old_one(pc, phone):
    old = phone.join(pc.listener, pc.code())
    synced(pc)
    phone.join(pc.listener, phone.store.peers()[0])
    wait_for(lambda: old.closed)
    synced(pc)
    assert pc.device.connected and not phone.session.closed


def claim_id(phone, device_id):
    with phone.store._tx():
        phone.store._set("device_id", device_id)


def test_a_device_cannot_cut_off_another_by_claiming_its_id(pc, phone, tmp_path):
    other = Phone(tmp_path, "Other")
    for device in (phone, other):
        device.join(pc.listener, pc.code())
        wait_for(lambda device=device: device.name in pc.paired())
    other.session.close()
    wait_for(lambda: len(pc.manager._links) == 1)
    claim_id(other, phone.store.device_id)
    other.join(pc.listener, other.store.peers()[0])
    wait_for(lambda: len(pc.manager._links) == 2)
    assert not phone.session.closed
    assert all(d.connected for d in pc.manager.devices())
    other.session.close()


def test_a_changed_id_still_replaces_the_old_link(pc, phone):
    old = phone.join(pc.listener, pc.code())
    synced(pc)
    claim_id(phone, "something else")
    phone.join(pc.listener, phone.store.peers()[0])
    wait_for(lambda: old.closed)
    synced(pc)
    assert len(pc.manager._links) == 1 and not phone.session.closed


def test_pairing_again_with_a_new_key_cuts_the_old_link(pc, phone):
    old = phone.join(pc.listener, pc.code())
    synced(pc)
    phone.identity = Identity.generate()
    phone.join(pc.listener, pc.code())
    wait_for(lambda: old.closed)
    synced(pc)
    assert pc.device.peer.static_key == phone.identity.public_key


def test_silent_strangers_cannot_pile_up(pc, phone, monkeypatch):
    monkeypatch.setattr(manager, "HANDSHAKE_LIMIT_SECONDS", 0.5)
    code = pc.code()
    strangers = [pc.listener.dial() for _ in range(manager.MAX_HANDSHAKES)]
    wait_for(lambda: pc.manager._handshakes._value == 0)
    with pytest.raises(HandshakeFailed):
        phone.join(pc.listener, code)
    wait_for(lambda: pc.manager._handshakes._value == manager.MAX_HANDSHAKES)
    phone.join(pc.listener, code)  # the code is still good
    assert strangers


# --- sync ---------------------------------------------------------------------------


def names(store):
    return [p.name for p in store.playlists()]


def test_changes_on_either_side_arrive_by_themselves(pc, phone):
    phone.store.create_playlist("From phone")
    phone.join(pc.listener, pc.code())
    synced(pc)
    assert names(pc.store) == ["From phone"]

    phone.session.on_library_changed = lambda: heard.append(1)
    heard = []
    pc.store.create_playlist("From PC")
    wait_for(lambda: heard)
    phone.session.sync_library()
    assert names(phone.store) == ["From PC", "From phone"]

    phone.store.create_playlist("Later")
    phone.session.notify_library_changed()
    wait_for(lambda: "Later" in names(pc.store))
    assert any(e.kind == "library" for e in pc.events)


def test_covers_and_lyrics_follow_a_sync_and_are_not_announced_one_by_one(pc, phone, monkeypatch):
    picture = b"\xff\xd8\xff" + os.urandom(1000)
    for n in range(3):
        phone.store.add_track(Track(f"yt:{n}", f"Song {n}"))
        phone.store.set_lyrics(f"yt:{n}", Lyrics(f"Words {n}"))
    phone.media.covers.adopt("yt:0", picture)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: pc.store.lyrics("yt:2") and pc.media.covers.find("yt:0"))
    assert pc.media.covers.find("yt:0").read_bytes() == picture
    (link,) = pc.manager._links.values()
    wait_for(lambda: link._told == link._local_version())
    time.sleep(0.3)  # the songs that came are announced once, which is not what this is about

    heard = []
    phone.session.on_library_changed = lambda: heard.append(1)
    pc.store.set_lyrics("yt:0", Lyrics("[00:01.00]Words", True))
    time.sleep(manager.CHECK_SECONDS * 2.5)
    assert heard == []  # it can wait
    monkeypatch.setattr(manager, "QUIET_SECONDS", 0)
    wait_for(lambda: heard)
    phone.session.sync_extras()
    assert phone.store.lyrics("yt:0").timed


@pytest.mark.parametrize("answer", ["allow", "keep"])
def test_a_large_removal_waits_for_an_answer(pc, phone, answer):
    for n in range(4):
        pc.store.create_playlist(f"P{n}")
    phone.join(pc.listener, pc.code())
    synced(pc)
    phone.session.sync_library()
    for p in phone.store.playlists():
        phone.store.delete_playlist(p.id)
    phone.session.notify_library_changed()
    wait_for(lambda: pc.device.removals and not pc.device.syncing)
    assert len(pc.device.removals.playlists) == 4 and len(pc.store.playlists()) == 4
    key = phone.identity.public_key
    if answer == "allow":
        pc.manager.allow_removals(key)
    else:
        pc.manager.keep_everything(key)
    synced(pc)
    left = 0 if answer == "allow" else 4
    assert pc.device.removals is None and len(pc.store.playlists()) == left
    phone.session.sync_library()
    assert len(phone.store.playlists()) == left


def test_yes_covers_only_what_was_shown(pc, phone):
    playlist = pc.store.create_playlist("Precious")
    old = [pc.store.create_playlist(f"P{n}") for n in range(3)]
    phone.join(pc.listener, pc.code())
    synced(pc)
    phone.session.sync_library()
    for p in old:
        phone.store.delete_playlist(p)
    phone.session.notify_library_changed()
    wait_for(lambda: pc.device.removals and not pc.device.syncing)
    phone.store.delete_playlist(playlist)  # after the question was asked
    pc.manager.allow_removals(phone.identity.public_key)
    wait_for(lambda: len(pc.device.removals.playlists) == 4 and not pc.device.syncing)
    assert len(names(pc.store)) == 4


@pytest.mark.parametrize("how", ["by itself", "sync now"])
def test_sync_recovers_from_an_unexpected_error(pc, phone, monkeypatch, how):
    monkeypatch.setattr(manager, "RETRY_SECONDS", 0.2 if how == "by itself" else 60)
    phone.join(pc.listener, pc.code())
    synced(pc)
    merge = pc.store.merge

    def broken(*args):
        monkeypatch.setattr(pc.store, "merge", merge)  # only once
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pc.store, "merge", broken)
    phone.store.create_playlist("Mix")
    phone.session.notify_library_changed()
    if how == "sync now":
        wait_for(lambda: pc.device.problem == "sync")
        assert not pc.device.syncing and names(pc.store) == []
        pc.manager.sync(phone.identity.public_key)
    wait_for(lambda: names(pc.store) == ["Mix"])
    synced(pc)
    assert pc.device.problem is None and not phone.session.closed


@pytest.fixture
def by_hand(pc):
    """Songs are only copied when the person asks."""
    pc.manager.set_copies_saved(False)


def test_copy_missing_songs(pc, phone, by_hand):
    for n in range(3):
        phone.add_song(n)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: pc.manager.devices() and pc.device.missing == 3)
    assert pc.device.songs == 3
    pc.manager.copy_missing(phone.identity.public_key)
    wait_for(lambda: pc.device.missing == 0 and not pc.device.copying)
    for f in phone.store.files():
        ours = pc.media.find(f.track_id).read_bytes()
        assert ours == phone.media.find(f.track_id).read_bytes()


def test_songs_at_the_lowest_score_are_not_copied(pc, phone):
    disliked, liked = phone.add_song(1), phone.add_song(2)
    for _ in range(10):
        phone.store.vote(disliked.id, like=False)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: has(pc, liked))
    quiet(pc)
    assert not has(pc, disliked) and pc.device.missing == 0
    phone.store.vote(disliked.id, like=True)
    phone.session.notify_library_changed()
    wait_for(lambda: has(pc, disliked))


def test_copying_can_stop_and_continue(pc, phone, by_hand):
    phone.add_song(1, os.urandom(1_000_000))
    phone.join(pc.listener, pc.code(), slow=True)
    wait_for(lambda: pc.manager.devices() and pc.device.missing == 1)
    key = phone.identity.public_key
    pc.manager.copy_missing(key)
    wait_for(lambda: pc.device.copying and pc.device.copying.done)
    pc.manager.cancel_copy(key)
    wait_for(lambda: not pc.device.copying)
    assert pc.device.missing == 1 and pc.device.problem is None
    pc.manager.copy_missing(key)
    wait_for(lambda: pc.device.copying and pc.device.copying.done)
    assert pc.device.copying.done > 262_144  # it did not start over
    wait_for(lambda: pc.device.missing == 0 and not pc.device.copying, 10)


def test_one_bad_song_does_not_stop_the_others(pc, phone, by_hand):
    for n in range(3):
        phone.add_song(n)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: pc.manager.devices() and pc.device.missing == 3)
    phone.media.find("yt:00000000000").unlink()
    pc.manager.copy_missing(phone.identity.public_key)
    wait_for(lambda: pc.device.missing == 1 and not pc.device.copying)
    assert pc.device.problem == "copy"


def test_a_copy_ends_when_the_link_is_lost(pc, phone, by_hand):
    phone.add_song(1, os.urandom(2_000_000))
    phone.join(pc.listener, pc.code(), slow=True)
    wait_for(lambda: pc.manager.devices() and pc.device.missing == 1)
    pc.manager.copy_missing(phone.identity.public_key)
    wait_for(lambda: pc.device.copying and pc.device.copying.done)
    phone.session.close()
    wait_for(lambda: not pc.device.connected)
    assert pc.device.copying is None and pc.manager.remote_file("yt:00000000001") is None


# --- songs saved on the phone come by themselves ----------------------------------------


def has(pc, *tracks):
    return all(pc.media.find(t.id) for t in tracks)


def quiet(pc):
    """Long enough for the PC to have started a copy if it wanted to."""
    synced(pc)
    time.sleep(manager.CHECK_SECONDS * 1.5)
    assert not pc.device.copying


def test_saved_songs_come_by_themselves(pc, phone):
    before = [phone.add_song(n) for n in range(2)]
    phone.join(pc.listener, pc.code())
    wait_for(lambda: has(pc, *before))
    later = phone.add_song(5)
    phone.session.notify_library_changed()
    wait_for(lambda: has(pc, later) and not pc.device.copying)
    assert pc.device.missing == 0 and pc.device.problem is None
    assert pc.media.find(later.id).read_bytes() == phone.media.find(later.id).read_bytes()


def test_a_song_saved_during_a_copy_comes_too(pc, phone):
    first = phone.add_song(1, os.urandom(500_000))
    phone.join(pc.listener, pc.code(), slow=True)
    wait_for(lambda: pc.manager.devices() and pc.device.copying and pc.device.copying.done)
    second = phone.add_song(2, os.urandom(100_000))
    phone.session.notify_library_changed()
    wait_for(lambda: has(pc, first, second), 10)


def test_audio_of_songs_that_are_not_in_the_library_stays_away(pc, phone):
    removed = phone.add_song(1)
    phone.store.remove_track(removed.id)  # its audio is still on the phone
    phone.join(pc.listener, pc.code())
    synced(pc)
    assert pc.device.songs == 1
    quiet(pc)
    assert not has(pc, removed) and pc.store.tracks() == []


@pytest.mark.parametrize("side", ["pc", "phone"])
def test_a_removed_song_does_not_come_back(pc, phone, side):
    gone, kept = phone.add_song(1), phone.add_song(2)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: has(pc, gone, kept))
    phone.session.sync_library()
    (pc if side == "pc" else phone).store.remove_track(gone.id)
    phone.session.close()
    wait_for(lambda: not pc.device.connected)
    phone.join(pc.listener, phone.store.peers()[0])
    quiet(pc)
    phone.session.sync_library()
    remover, other = (pc, phone) if side == "pc" else (phone, pc)
    assert [t.id for t in remover.store.tracks()] == [kept.id]
    assert {t.id for t in other.store.tracks()} == {gone.id, kept.id}


def test_audio_deleted_on_the_pc_only_comes_back_when_asked(pc, phone):
    song = phone.add_song(1)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: has(pc, song) and not pc.device.copying)
    pc.media.find(song.id).unlink()
    phone.session.close()
    wait_for(lambda: not pc.device.connected)
    phone.join(pc.listener, phone.store.peers()[0])
    quiet(pc)
    assert not has(pc, song) and pc.device.missing == 1
    pc.manager.copy_missing(phone.identity.public_key)
    wait_for(lambda: has(pc, song))


def test_songs_wait_while_the_person_is_asked_about_a_removal(pc, phone, by_hand):
    for n in range(3):
        phone.add_song(n, b"x" * 1000)
    lists = [phone.store.create_playlist(f"P{n}") for n in range(4)]
    phone.join(pc.listener, pc.code())
    synced(pc)
    phone.session.sync_library()
    for p in lists:
        phone.store.delete_playlist(p)
    phone.session.notify_library_changed()
    wait_for(lambda: pc.device.removals and not pc.device.syncing)
    pc.manager.set_copies_saved(True)
    time.sleep(manager.CHECK_SECONDS * 1.5)
    assert pc.store.files() == [] and not pc.device.copying
    pc.manager.allow_removals(phone.identity.public_key)
    wait_for(lambda: len(pc.store.files()) == 3)


def test_a_broken_copy_goes_on_at_the_next_connection(pc, phone):
    song = phone.add_song(1, os.urandom(1_000_000))
    phone.join(pc.listener, pc.code(), slow=True)
    wait_for(lambda: pc.manager.devices() and pc.device.copying and pc.device.copying.done)
    phone.session.close()
    wait_for(lambda: not pc.device.connected)
    asked = []
    phone.join(pc.listener, phone.store.peers()[0])
    serve = phone.session._serve_file
    phone.session._serve_file = lambda req, m: asked.append(m["offset"]) or serve(req, m)
    wait_for(lambda: has(pc, song))
    assert 0 not in asked


def test_stop_lasts_until_the_next_connection(pc, phone):
    song = phone.add_song(1, os.urandom(1_000_000))
    phone.join(pc.listener, pc.code(), slow=True)
    wait_for(lambda: pc.manager.devices() and pc.device.copying and pc.device.copying.done)
    pc.manager.cancel_copy(phone.identity.public_key)
    wait_for(lambda: not pc.device.copying)
    phone.store.create_playlist("Makes it sync")
    phone.session.notify_library_changed()
    wait_for(lambda: names(pc.store))
    quiet(pc)
    assert not has(pc, song)
    phone.join(pc.listener, phone.store.peers()[0])
    wait_for(lambda: has(pc, song))


def test_the_switch_ends_and_starts_a_copy_and_is_remembered(pc, phone):
    assert pc.manager.copies_saved
    song = phone.add_song(1, os.urandom(1_000_000))
    phone.join(pc.listener, pc.code(), slow=True)
    wait_for(lambda: pc.manager.devices() and pc.device.copying and pc.device.copying.done)
    pc.manager.set_copies_saved(False)
    wait_for(lambda: not pc.device.copying)
    quiet(pc)
    assert not has(pc, song)
    pc.manager.set_copies_saved(True)
    wait_for(lambda: has(pc, song), 10)
    pc.manager.set_copies_saved(False)
    pc.manager.stop()
    pc.open()
    assert not pc.manager.copies_saved


def test_the_switch_leaves_a_copy_that_was_asked_for(pc, phone, by_hand):
    song = phone.add_song(1, os.urandom(800_000))
    phone.join(pc.listener, pc.code(), slow=True)
    wait_for(lambda: pc.manager.devices() and pc.device.missing == 1)
    pc.manager.copy_missing(phone.identity.public_key)
    wait_for(lambda: pc.device.copying and pc.device.copying.done)
    pc.manager.set_copies_saved(False)
    wait_for(lambda: has(pc, song), 10)


def test_a_song_that_fails_is_not_tried_again_and_again(pc, phone):
    bad, good = phone.add_song(1), phone.add_song(2)
    asked = []
    phone.join(pc.listener, pc.code())
    serve = phone.session._serve_file

    def refuse_one(req, m):
        if m["track_id"] == bad.id:
            asked.append(req)
            m = {**m, "sha256": "0" * 64}
        serve(req, m)

    phone.session._serve_file = refuse_one
    wait_for(lambda: has(pc, good) and not pc.device.copying)
    phone.session.notify_library_changed()
    quiet(pc)
    assert len(asked) <= 1 and pc.device.connected


def test_a_full_disk_pauses_it(pc, phone, monkeypatch):
    phone.add_song(1)
    tries = []

    def full(*args):
        tries.append(1)
        raise OSError("not enough free space for this song")

    monkeypatch.setattr(links.WifiLinks, "fetch_file", full)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: tries and pc.device.problem == "disk")
    phone.session.notify_library_changed()
    quiet(pc)
    assert len(tries) == 1


def test_it_waits_while_the_phone_plays_from_here(pc, phone, monkeypatch):
    monkeypatch.setattr(manager, "PLAYING_SECONDS", 0.6)
    here = Track("yt:pc", "On the PC")
    pc.store.add_track(here)
    source = pc.root / "source"
    source.write_bytes(os.urandom(300_000))
    f = pc.media.adopt(here.id, source, "audio/mp4")
    phone.join(pc.listener, pc.code())
    synced(pc)
    song = phone.add_song(1, os.urandom(1_000_000))
    phone.session.notify_library_changed()
    end = time.monotonic() + 2
    while time.monotonic() < end:
        assert len(phone.session.read(f, 0, 1000)) == 1000
        time.sleep(0.05)
    assert not has(pc, song) and pc.device.copying.done == 0
    wait_for(lambda: has(pc, song))


# --- Wi-Fi beside Bluetooth -----------------------------------------------------------


@pytest.fixture
def both(pc, phone, local_wifi):
    """Connected over Bluetooth and Wi-Fi."""
    pc.manager.set_wifi(True)
    phone.join(pc.listener, pc.code())
    synced(pc)
    phone.open_wifi()
    wait_for(lambda: pc.device.wifi and phone.wifi)
    return phone


def test_copying_uses_wifi_only_when_switched_on(pc, phone, local_wifi, by_hand):
    phone.add_song(1)
    phone.join(pc.listener, pc.code())
    wait_for(lambda: pc.manager.devices() and pc.device.missing == 1)
    key = phone.identity.public_key
    pc.manager.copy_missing(key)
    wait_for(lambda: pc.device.missing == 0 and not pc.device.copying)
    assert phone.wants == 0 and not pc.device.wifi

    pc.manager.set_wifi(True)
    phone.add_song(2, os.urandom(3_000_000))
    phone.session.notify_library_changed()
    wait_for(lambda: pc.device.missing == 1)
    pc.manager.copy_missing(key)
    wait_for(lambda: pc.device.missing == 0 and not pc.device.copying)
    wait_for(lambda: pc.device.wifi)
    pc.manager.set_wifi(False)
    wait_for(lambda: not pc.device.wifi)
    assert pc.device.connected and not phone.session.closed


def test_the_switch_is_remembered(pc):
    assert not pc.manager.wifi_enabled
    pc.manager.set_wifi(True)
    pc.manager.stop()
    pc.open()
    assert pc.manager.wifi_enabled and pc.manager._wifi.enabled


def test_wifi_carries_on_without_bluetooth(pc, both, by_hand):
    phone = both
    songs = [phone.add_song(n, os.urandom(1_000_000)) for n in range(5)]
    phone.wifi[0].notify_library_changed()
    wait_for(lambda: pc.device.missing == 5)
    pc.manager.copy_missing(phone.identity.public_key)
    wait_for(lambda: pc.device.copying)
    phone.session.close()
    wait_for(lambda: pc.device.missing == 0 and not pc.device.copying)
    assert pc.device.connected and pc.device.wifi and pc.device.problem is None
    assert all(pc.media.find(t.id) for t in songs)

    heard = []
    phone.wifi[0].on_library_changed = lambda: heard.append(1)
    pc.store.create_playlist("From PC")
    phone.store.create_playlist("From phone")
    phone.wifi[0].notify_library_changed()
    wait_for(lambda: heard and "From phone" in names(pc.store))

    phone.join(pc.listener, phone.store.peers()[0])  # Bluetooth comes back beside it
    wait_for(lambda: pc.manager._link(phone.identity.public_key).first.closed is False)
    assert pc.device.wifi and not phone.wifi[0].closed
    phone.session.close()
    phone.wifi[0].close()
    wait_for(lambda: not pc.device.connected)


def test_losing_wifi_falls_back_to_bluetooth(pc, both):
    song = both.add_song(1, os.urandom(500_000))
    both.wifi[0].notify_library_changed()
    wait_for(lambda: pc.manager.remote_file(song.id))
    link, f = pc.manager.remote_file(song.id)
    assert len(link.read(f, 0, 1000)) == 1000
    both.wifi[0].close()
    data = both.media.find(song.id).read_bytes()
    assert link.read(f, 1000, 1000) == data[1000:2000]
    wait_for(lambda: not pc.device.wifi)
    both.store.create_playlist("After")
    both.session.notify_library_changed()
    wait_for(lambda: "After" in names(pc.store))


@pytest.mark.parametrize("side", ["pc", "phone"])
def test_unpairing_ends_both_links(pc, both, side):
    if side == "pc":
        pc.manager.unpair(both.identity.public_key)
    else:
        both.wifi[0].unpair()
    wait_for(lambda: both.session.closed and both.wifi[0].closed)
    assert pc.manager.devices() == [] and not pc.manager._links


def test_stopping_waits_for_an_event_on_its_way(pc):
    """The window is deleted after stop, and an event that reached it later crashed the app."""
    began, finished, late = threading.Event(), threading.Event(), []

    def slow(_):
        began.set()
        time.sleep(0.2)
        finished.set()

    pc.manager.on_event = slow
    thread = threading.Thread(target=pc.manager._changed)
    thread.start()
    assert began.wait(5)
    pc.manager.stop()
    assert finished.is_set()
    pc.manager.on_event = late.append
    pc.manager._changed()
    thread.join(5)
    assert not late
