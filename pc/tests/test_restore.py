"""Libraries put back from a backup. The rules: docs/data-model.md, "Restored backups"."""

import itertools
import json
import random
import sqlite3
from pathlib import Path

import pytest
from test_store import pull, restored_backup, song, sync, view

from tunelink.core.model import Position
from tunelink.core.store import InvalidRecord, Store, _is_live, merged_marks

VECTORS = json.loads(
    (Path(__file__).parents[2] / "protocol" / "restore-vectors.json").read_text("utf-8")
)


@pytest.fixture
def pc():
    return Store(":memory:")


@pytest.fixture
def phone():
    return Store(":memory:")


def backup(s: Store, path: Path) -> Path:
    s._db.execute("VACUUM INTO ?", (str(path),))
    return path


def before_marks(path: Path) -> None:
    """Make a library look as it did before marks."""
    db = sqlite3.connect(path)
    db.execute("DROP TABLE runs")
    db.execute("DELETE FROM meta WHERE key='marks'")
    db.commit()
    db.close()


def actor(s: Store) -> str:
    return s._get("actor")


def same(*stores: Store) -> bool:
    return all(
        library(s) == library(stores[0]) and s.scores() == stores[0].scores() for s in stores
    )


def library(s: Store):
    """What is alive and what it says. What each device shows can differ: one keeps what
    another deleted."""
    rows = map(s._decode, s._query("SELECT * FROM records WHERE kind != 'vote'"))
    return {(r["kind"], r["id"]): r["fields"] for r in rows if _is_live(r)}


@pytest.mark.parametrize("case", VECTORS["restored"])
def test_shared_restore_vectors(pc, case):
    with pc._tx():
        pc._set("actor", "me")
        pc._set("vv", {"me": case["own"]})
        pc._db.executemany("INSERT INTO runs VALUES (?,?)", case["runs"])
        assert pc._recover_from_rollback(Position(**case["peer"])) is case["restored"]


@pytest.mark.parametrize("case", VECTORS["merged"])
def test_shared_mark_vectors(case):
    assert merged_marks(Position(**case["mine"]), Position(**case["theirs"])) == case["marks"]


@pytest.mark.parametrize("new_songs", range(1, 8))
@pytest.mark.parametrize("phone_first", [False, True])
def test_noticed_however_much_changed_since(tmp_path, phone, new_songs, phone_first):
    """The lost history was 2 changes long, so from 2 new ones the numbers alone don't tell."""
    restored = restored_backup(tmp_path, phone, 1)
    phone.add_track(song(12))
    for n in range(new_songs):
        restored.add_track(song(20 + n))
    if phone_first:
        pull(phone, restored)
    sync(restored, phone)
    assert view(restored) == view(phone)
    assert len(phone.tracks()) == 4 + new_songs


@pytest.mark.parametrize("more", [1, 12])
@pytest.mark.parametrize("phone_first", [False, True])
def test_deleted_live_and_voted_songs(tmp_path, phone, more, phone_first):
    pc = Store(tmp_path / "a.db")
    mix = pc.create_playlist("Mix")
    for n in range(4):
        pc.add_to_playlist(mix, song(n))
    pc.vote(song(1).id, like=True)
    pc.remove_track(song(0).id)
    sync(pc, phone)
    copy = backup(pc, tmp_path / "b.db")
    pc.vote(song(1).id, like=True)  # these four are lost with the restore
    pc.vote(song(2).id, like=False)
    pc.remove_track(song(3).id)
    pc.add_to_playlist(mix, song(5))
    sync(pc, phone)
    phone.vote(song(1).id, like=True)

    restored = Store(copy)
    restored.vote(song(1).id, like=True)
    for n in range(more):
        restored.add_to_playlist(mix, song(20 + n))
    if phone_first:
        pull(phone, restored)
    sync(restored, phone)
    assert same(restored, phone)
    live = {t.id for t in restored.tracks()}
    assert song(0).id not in live  # deleted before the backup, so it stays deleted
    assert song(3).id in live  # deleted after it: the restored library still had the song
    assert {song(n).id for n in (1, 2, 5, 20, 19 + more)} <= live
    assert restored.scores() == {song(1).id: 40, song(2).id: -10}


@pytest.mark.parametrize("songs_before", [0, 1])
@pytest.mark.parametrize("new_songs", [1, 8])
def test_third_device_can_sync_at_once(tmp_path, phone, songs_before, new_songs):
    restored = restored_backup(tmp_path, phone, songs_before)
    for n in range(new_songs):
        restored.add_track(song(20 + n))
    pull(phone, restored)  # the restored side has now dropped its old actor
    tablet = Store(":memory:")
    tablet.add_track(song(5))
    pull(tablet, restored)
    pull(restored, phone)
    sync(restored, tablet)
    sync(restored, phone)
    assert view(restored) == view(phone) == view(tablet)
    assert len(tablet.tracks()) == songs_before + 3 + new_songs


def test_two_restores_of_one_backup(tmp_path, phone):
    restored_backup(tmp_path, phone, 1)
    copies = [backup(Store(tmp_path / "b.db"), tmp_path / f"{n}.db") for n in range(2)]
    for n, copy in enumerate(copies, 2):
        s = Store(copy)
        for i in range(6):
            s.add_track(song(10 * n + i))
        sync(s, phone)
        assert view(s) == view(phone)
    assert len(phone.tracks()) == 3 + 6 + 6


def test_reopening_is_not_a_restore(tmp_path, phone):
    paths = tmp_path / "a.db", tmp_path / "b.db"
    stores = [Store(p) for p in paths]
    first = [actor(s) for s in stores]
    rng = random.Random(3)
    for n in range(150):
        i = rng.randrange(2)
        action = rng.random()
        if action < 0.4:
            stores[i].close()
            stores[i] = Store(paths[i])
        elif action < 0.7:
            stores[i].add_track(song(n))
        else:
            pull(stores[i], stores[1 - i])
    sync(*stores)
    assert same(*stores) and [actor(s) for s in stores] == first


@pytest.mark.parametrize("seed", range(15))
def test_random_use_with_restores_between_two_devices(tmp_path, seed):
    rng, names = random.Random(seed), itertools.count()
    stores = [Store(tmp_path / f"{i}.db") for i in range(2)]
    copies = [backup(s, tmp_path / f"c{next(names)}.db") for s in stores]

    def sync_keeps_everything():
        have = [{t.id for t in s.tracks()} for s in stores]
        votes = {
            r["id"] for s in stores for r in s._query("SELECT id FROM records WHERE kind='vote'")
        }
        sync(*stores)
        assert same(*stores)
        assert {t.id for t in stores[0].tracks()} == have[0] | have[1]
        rows = stores[1]._query("SELECT id FROM records WHERE kind='vote' AND alive")
        assert {r["id"] for r in rows} == votes

    for n in range(80):
        i = rng.randrange(2)
        action = rng.random()
        if action < 0.06:
            copies[i] = backup(stores[i], tmp_path / f"c{next(names)}.db")
        elif action < 0.12:
            stores[i] = Store(backup(Store(copies[i]), tmp_path / f"r{next(names)}.db"))
        elif action < 0.5:
            stores[i].add_track(song(n))
        elif action < 0.8 and stores[i].tracks():
            stores[i].vote(rng.choice(stores[i].tracks()).id, like=rng.random() < 0.6)
        elif action > 0.9:
            sync_keeps_everything()
    sync_keeps_everything()


@pytest.mark.parametrize("own_write", [False, True])
@pytest.mark.parametrize("pc_first", [False, True])
def test_a_song_deleted_after_the_restore(tmp_path, pc, own_write, pc_first):
    """The song stays deleted where it was deleted, and the other device keeps it. One that the
    lost actor had written comes back,
    because the peer can't tell which of its writes the restored library had seen."""
    pc.add_track(song(1))
    phone = Store(tmp_path / "a.db")
    pull(phone, pc)
    phone.add_track(song(2))
    if own_write:
        phone.add_to_playlist(phone.create_playlist("Mix"), song(1))
    copy = backup(phone, tmp_path / "b.db")
    phone.add_track(song(3))
    pull(pc, phone)
    restored = Store(copy)
    restored.remove_track(song(1).id)
    if pc_first:
        pull(pc, restored)
    sync(restored, pc)
    assert same(restored, pc)
    assert (song(1).id in {t.id for t in restored.tracks()}) is own_write
    assert song(1).id in {t.id for t in pc.tracks()}
    assert {song(2).id, song(3).id} <= {t.id for t in pc.tracks()}


def edit(rng: random.Random, s: Store, new: int) -> None:
    """One thing a person might do."""
    tracks, lists = s.tracks(), s.playlists()
    action = rng.choice("add add vote remove remove undo create list unlist move drop back".split())
    if action == "add" or not tracks:
        s.add_track(song(new))
    elif action == "vote":
        s.vote(rng.choice(tracks).id, like=rng.random() < 0.6)
    elif action == "remove":
        s.remove_track(rng.choice(tracks).id)
    elif action == "undo" and (gone := s.removed_tracks()):
        s.restore_track(rng.choice(gone).id)
    elif action == "back" and (gone := s.playlists(removed=True)):
        s.restore_playlist(rng.choice(gone).id)
    elif action == "create" or not lists:
        s.create_playlist(f"P{new}")
    else:
        p = rng.choice(lists).id
        items = s.items(p)
        if action == "drop":
            s.delete_playlist(p)
        elif action == "unlist" and items:
            s.remove_item(rng.choice(items).id)
        elif action == "move" and items:
            s.move_item(rng.choice(items).id, rng.randrange(4))
        else:
            s.add_to_playlist(p, rng.choice(tracks))


@pytest.mark.parametrize("seed", range(40))
def test_any_edits_around_a_restore_end_the_same_on_both(tmp_path, seed):
    """Every round puts one device back after the other has pulled what the backup lacks."""
    rng, new = random.Random(seed), itertools.count()
    stores = [Store(tmp_path / f"{i}.db") for i in range(2)]
    for turn in range(4):

        def edits(i, at_least=0):
            for _ in range(rng.randint(at_least, 5)):
                edit(rng, stores[i], next(new))  # noqa: B023

        i = rng.randrange(2)
        edits(i)
        edits(1 - i)
        pull(stores[i], stores[1 - i], allow_large_removal=True)
        copy = backup(stores[i], tmp_path / f"copy{turn}.db")
        edits(i, 1)
        pull(stores[1 - i], stores[i], allow_large_removal=True)
        edits(1 - i)
        stores[i] = Store(copy)
        edits(i)
        if rng.random() < 0.5:
            pull(stores[1 - i], stores[i], allow_large_removal=True)
        sync(*stores)
        assert same(*stores)


@pytest.mark.parametrize("seed", range(15))
def test_three_devices_with_restores_never_get_stuck(tmp_path, seed):
    """They may miss edits (a known limit), but every sync works and later edits arrive."""
    rng, names = random.Random(seed), itertools.count()
    stores = [Store(tmp_path / f"{i}.db") for i in range(3)]
    copies = [backup(s, tmp_path / f"c{next(names)}.db") for s in stores]
    for n in range(100):
        i, j = rng.sample(range(3), 2)
        action = rng.random()
        if action < 0.06:
            copies[i] = backup(stores[i], tmp_path / f"c{next(names)}.db")
        elif action < 0.12:
            stores[i] = Store(backup(Store(copies[i]), tmp_path / f"r{next(names)}.db"))
        elif action < 0.6:
            stores[i].add_track(song(n))
        else:
            pull(stores[i], stores[j])  # a second PullAgain in a row would fail here
    for _ in range(3):
        for a, b in itertools.permutations(stores, 2):
            pull(a, b)
    actors = [actor(s) for s in stores]
    for n, s in enumerate(stores):
        s.add_track(song(200 + n))
    for _ in range(3):
        for a, b in itertools.permutations(stores, 2):
            pull(a, b)
    assert [actor(s) for s in stores] == actors
    for s in stores:
        assert {song(200 + n).id for n in range(3)} <= {t.id for t in s.tracks()}


def test_a_failed_change_does_not_lose_the_mark(pc):
    with pytest.raises(RuntimeError), pc._tx():
        pc.add_track(song(1))
        raise RuntimeError
    pc.add_track(song(2))
    assert len(pc.position().marks) == 1


def test_a_library_from_before_marks_goes_on_as_it_was(tmp_path, phone):
    old = Store(tmp_path / "a.db")
    old.add_track(song(1))
    sync(old, phone)
    old.close()
    before_marks(tmp_path / "a.db")
    phone._db.execute("DELETE FROM meta WHERE key='marks'")
    pc = Store(tmp_path / "a.db")
    before = actor(pc)
    assert pc.position().marks == {}
    sync(pc, phone)
    pc.add_track(song(2))
    sync(pc, phone)
    assert actor(pc) == before and before in phone.position().marks
    assert same(pc, phone)


def test_a_backup_from_before_marks_is_noticed(tmp_path, phone):
    old = Store(tmp_path / "a.db")
    old.add_track(song(1))
    copy = backup(old, tmp_path / "b.db")
    old.close()
    before_marks(copy)
    pc = Store(tmp_path / "a.db")
    pc.add_track(song(2))
    sync(pc, phone)
    restored = Store(copy)
    for n in range(5):
        restored.add_track(song(20 + n))
    sync(restored, phone)
    assert same(restored, phone) and len(phone.tracks()) == 7


def test_a_peer_without_marks_still_syncs(pc, phone):
    pc.add_track(song(1))
    phone.add_track(song(2))
    for a, b in ((pc, phone), (phone, pc)):
        records, at = b.changes_since(Position(a.position().vv))
        a.merge(records, Position(at.vv))
    assert same(pc, phone) and pc.position().marks.keys() == {actor(pc)}


@pytest.mark.parametrize("marks", [[], {"b": "0" * 16}, {"a": "0" * 15}, {"a": 1}, {"a": "G" * 16}])
def test_bad_marks_are_refused(pc, marks):
    with pytest.raises(InvalidRecord):
        pc.merge([], Position({"a": 1}, marks))
