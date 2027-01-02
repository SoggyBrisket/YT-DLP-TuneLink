import random

import pytest

from tunelink.core import rank
from tunelink.core.model import Position, Track
from tunelink.core.store import InvalidRecord, LargeRemoval, PullAgain, Store


def song(n: int) -> Track:
    return Track(f"yt:{n:011d}", f"Song {n}", ("Artist",))


@pytest.fixture
def pc():
    return Store(":memory:")


@pytest.fixture
def phone():
    return Store(":memory:")


def pull(into: Store, source: Store, **kw):
    try:
        return into.merge(*source.changes_since(into.position()), **kw)
    except PullAgain:
        return into.merge(*source.changes_since(into.position()), **kw)


def sync(a: Store, b: Store):
    pull(a, b, allow_large_removal=True)
    pull(b, a, allow_large_removal=True)
    pull(a, b, allow_large_removal=True)


def view(s: Store):
    return (
        [t.id for t in s.tracks()],
        [(p.name, [i.track.id for i in s.items(p.id)]) for p in s.playlists()],
    )


def records(s: Store):
    """What sync makes equal. What each device shows can differ: one keeps what another deleted."""
    rows = s._query(
        "SELECT kind, id, fields, hlc, hlc_actor, writes, seen FROM records ORDER BY kind, id"
    )
    return [tuple(r) for r in rows]


def titles(s: Store, playlist: str):
    return [i.track.title for i in s.items(playlist)]


def test_rank_stays_ordered_under_random_inserts():
    rng, keys = random.Random(1), []
    for _ in range(3000):
        i = rng.randint(0, len(keys))
        low = keys[i - 1] if i else None
        keys.insert(i, rank.between(low, keys[i] if i < len(keys) else None))
    assert keys == sorted(set(keys))
    assert not any(k.endswith("0") for k in keys)


def test_long_playlists_keep_short_ranks():
    last = None
    for _ in range(3000):
        last = rank.between(last, None)
    assert len(last) < 60


def test_playlist_order_and_moves(pc):
    p = pc.create_playlist("Mix")
    ids = [pc.add_to_playlist(p, song(n)) for n in range(4)]
    pc.move_item(ids[3], 0)
    pc.move_item(ids[0], 99)
    assert titles(pc, p) == ["Song 3", "Song 1", "Song 2", "Song 0"]
    pc.remove_item(ids[1])
    assert titles(pc, p) == ["Song 3", "Song 2", "Song 0"]


def test_both_devices_add_to_the_same_playlist(pc, phone):
    p = pc.create_playlist("Mix")
    sync(pc, phone)
    pc.add_to_playlist(p, song(1))
    phone.add_to_playlist(p, song(2))
    sync(pc, phone)
    assert view(pc) == view(phone)
    assert sorted(titles(pc, p)) == ["Song 1", "Song 2"]
    # Both landed on the same rank, so moving something between them must still work.
    pc.add_to_playlist(p, song(3))
    pc.move_item(pc.items(p)[2].id, 1)
    assert titles(pc, p)[1] == "Song 3"


def test_deletion_syncs(pc, phone):
    p = pc.create_playlist("Mix")
    pc.add_to_playlist(p, song(1))
    sync(pc, phone)
    phone.delete_playlist(p)
    sync(pc, phone)
    assert pc.playlists() == [] and [x.name for x in pc.playlists(removed=True)] == ["Mix"]
    assert len(pc.tracks()) == 1
    pc.restore_playlist(p)
    sync(pc, phone)
    assert titles(phone, p) == ["Song 1"]


def test_edit_beats_a_deletion_that_had_not_seen_it(pc, phone):
    p = pc.create_playlist("Mix")
    pc.add_to_playlist(p, song(1))
    sync(pc, phone)
    phone.add_to_playlist(p, song(2))
    pc.delete_playlist(p)  # later than the phone's edit, but unaware of it
    sync(pc, phone)
    assert view(pc) == view(phone)
    assert titles(pc, p) == ["Song 1", "Song 2"]


def test_removed_song_survives_if_just_added_to_a_playlist_elsewhere(pc, phone):
    p = pc.create_playlist("Mix")
    pc.add_track(song(1))
    sync(pc, phone)
    phone.add_to_playlist(p, song(1))
    pc.remove_track(song(1).id)
    sync(pc, phone)
    assert view(pc) == view(phone)
    assert titles(pc, p) == ["Song 1"]


def test_an_empty_or_reinstalled_device_never_deletes(pc, phone):
    for n in range(50):
        pc.add_track(song(n))
    sync(pc, phone)
    assert len(pc.tracks()) == len(phone.tracks()) == 50


def test_large_removal_needs_confirmation_and_changes_nothing(pc, phone):
    lists = [pc.create_playlist(f"P{n}") for n in range(5)]
    sync(pc, phone)
    for playlist in lists[:4]:
        phone.delete_playlist(playlist)
    before = pc.version_vector()
    with pytest.raises(LargeRemoval) as e:
        pull(pc, phone)
    assert len(e.value.removals.playlists) == 4
    assert len(pc.playlists()) == 5 and pc.version_vector() == before
    pull(pc, phone, allow_large_removal=True)
    assert len(pc.playlists()) == 1


def test_a_song_deleted_elsewhere_stays_here_and_out_of_there(pc, phone):
    pc.add_track(song(1))
    mix = pc.create_playlist("Mix")
    pc.add_to_playlist(mix, song(1))
    sync(pc, phone)
    phone.remove_track(song(1).id)
    assert not pull(pc, phone).tracks
    assert titles(pc, mix) == [song(1).title] and pc.playlists()[0].track_count == 1
    # Using it where it was kept doesn't bring it back where it was deleted.
    other = pc.create_playlist("Other")
    pc.add_to_playlist(other, song(1))
    pc.keep_everything()
    sync(pc, phone)
    assert phone.tracks() == [] and phone.items(other) == [] and phone.items(mix) == []
    assert {p.track_count for p in phone.playlists()} == {0}
    # A device that never had it doesn't get it.
    new = Store(":memory:")
    sync(pc, new)
    assert new.tracks() == []
    pc.remove_track(song(1).id)
    sync(pc, phone)
    assert pc.tracks() == phone.tracks() == []
    # Added again by the person, it is a song like any other.
    phone.add_track(song(1))
    sync(pc, phone)
    assert [t.id for t in pc.tracks()] == [song(1).id]


def test_library_restored_from_backup_does_not_hide_new_edits(tmp_path, phone):
    db, copy = tmp_path / "a.db", tmp_path / "b.db"
    pc = Store(db)
    pc.add_track(song(1))
    pc._db.execute("VACUUM INTO ?", (str(copy),))
    pc.add_track(song(2))
    pc.add_track(song(3))
    sync(pc, phone)
    restored = Store(copy)  # same device, older history
    restored.add_track(song(4))
    sync(restored, phone)
    assert view(restored) == view(phone)
    assert len(phone.tracks()) == 4


def restored_backup(tmp_path, phone, songs_before):
    """A library put back to an earlier state after the phone had synced with it."""
    pc, copy = Store(tmp_path / "a.db"), tmp_path / "b.db"
    for n in range(songs_before):
        pc.add_track(song(n))
    pc._db.execute("VACUUM INTO ?", (str(copy),))
    pc.add_track(song(10))
    pc.add_track(song(11))
    sync(pc, phone)
    return Store(copy)


@pytest.mark.parametrize("songs_before", [0, 1])
def test_other_device_may_pull_first_from_a_restored_backup(tmp_path, phone, songs_before):
    restored = restored_backup(tmp_path, phone, songs_before)
    restored.add_track(song(4))
    pull(phone, restored)
    assert song(4).id in view(phone)[0]
    pull(restored, phone)
    pull(phone, restored)
    assert view(restored) == view(phone)
    assert len(phone.tracks()) == songs_before + 3


def test_excluding_a_playlist_syncs_and_ends_with_it():
    a, b = Store(":memory:"), Store(":memory:")
    p = a.create_playlist("Memes")
    a.add_to_playlist(p, song(1))
    a.add_track(song(2))
    a.exclude_playlist(p, True)
    a.rename_playlist(p, "Mic spam")
    sync(a, b)
    assert b.playlists()[0].excluded and [t.id for t in b.mix_tracks()] == [song(2).id]
    b.delete_playlist(p)
    assert len(b.mix_tracks()) == 2
    b.restore_playlist(p)
    assert len(b.mix_tracks()) == 1
    b.exclude_playlist(p, False)
    sync(a, b)
    assert not a.excluded_ids() and len(a.mix_tracks()) == 2


def test_newer_edit_wins_whatever_the_order():
    a, b = Store(":memory:", clock=lambda: 1000), Store(":memory:", clock=lambda: 2000)
    p = a.create_playlist("Old")
    sync(a, b)
    b.rename_playlist(p, "From b")
    a.rename_playlist(p, "From a")
    sync(a, b)
    assert a.playlists()[0].name == b.playlists()[0].name == "From b"


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "peer"},
        {"stamp": [True, "x"]},
        {"writes": {"a": -1}},
        {"fields": {"title": 5}},
        {"changes": {"a": 99}},
        {"fields": {"title": "x" * 20000}},
    ],
)
def test_bad_records_are_refused_whole(pc, phone, bad):
    phone.add_track(song(1))
    phone.add_track(song(2))
    records, vv = phone.changes_since(Position({}))
    records[1] = {**records[1], **bad}
    with pytest.raises(InvalidRecord):
        pc.merge(records, vv)
    assert pc.tracks() == []


@pytest.mark.parametrize("seed", range(25))
def test_three_devices_converge_and_lose_no_unseen_add(seed):
    rng = random.Random(seed)
    now = [0, 0, 0]
    stores = [Store(":memory:", clock=lambda i=i: now[i]) for i in range(3)]
    for _ in range(120):
        i = rng.randrange(3)
        s = stores[i]
        now[i] = max(0, now[i] + rng.randint(-50, 200))  # clocks drift and jump back
        lists = s.playlists()
        action = rng.random()
        if action < 0.12 or not lists:
            s.create_playlist(f"P{rng.randrange(5)}")
        elif action < 0.5:
            s.add_to_playlist(rng.choice(lists).id, song(rng.randrange(30)))
        elif action < 0.6 and (items := s.items(rng.choice(lists).id)):
            s.move_item(rng.choice(items).id, rng.randrange(6))
        elif action < 0.7 and (items := s.items(rng.choice(lists).id)):
            s.remove_item(rng.choice(items).id)
        elif action < 0.75:
            s.delete_playlist(rng.choice(lists).id)
        elif action < 0.8 and s.tracks():
            s.remove_track(rng.choice(s.tracks()).id)
        else:
            other = stores[rng.choice([j for j in range(3) if j != i])]
            pull(s, other, allow_large_removal=True)
    unseen = Track("yt:unseen_____", "Unseen")
    keep = stores[0].create_playlist("Keep")
    stores[0].add_to_playlist(keep, unseen)
    for _ in range(3):
        for a in stores:
            for b in stores:
                if a is not b:
                    pull(a, b, allow_large_removal=True)
    assert records(stores[0]) == records(stores[1]) == records(stores[2])
    assert titles(stores[2], keep) == ["Unseen"]
    for s in stores:  # nothing left to send
        assert s.changes_since(s.position())[0] == []
        live = {t.id for t in s.tracks()}
        assert all(i.track.id in live for p in s.playlists() for i in s.items(p.id))
