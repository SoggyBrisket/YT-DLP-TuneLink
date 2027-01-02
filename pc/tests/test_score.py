import json
import random
import sqlite3
from pathlib import Path

import pytest
from test_store import pull, song, sync

from tunelink.core import score
from tunelink.core.store import InvalidRecord, Store

VECTORS = json.loads(
    (Path(__file__).parents[2] / "protocol" / "score-vectors.json").read_text("utf-8")
)
ONE = song(1).id


@pytest.fixture
def pc():
    s = Store(":memory:")
    s.add_track(song(1))
    return s


@pytest.fixture
def phone(pc):
    s = Store(":memory:")
    sync(pc, s)
    return s


def votes(s: Store, likes: int, dislikes: int = 0) -> int:
    for like in [True] * likes + [False] * dislikes:
        s.vote(ONE, like)
    return s.score(ONE)


@pytest.mark.parametrize("case", VECTORS["scores"])
def test_shared_score_vectors(case):
    assert score.total(case["points"]) == case["score"]


@pytest.mark.parametrize("case", VECTORS["picks"])
def test_shared_pick_vectors(case):
    assert score.pick(case["scores"], case["recent"], case["r"]) == case["pick"]


def test_votes_move_the_score_within_its_limits(pc):
    assert pc.score(ONE) == 0 and pc.scores() == {}
    assert pc.vote(ONE, like=True) == 10
    assert votes(pc, 15) == 100
    assert pc.vote(ONE, like=False) == 90  # extra likes at the top don't pile up
    assert votes(pc, 0, 30) == -100
    assert pc.vote(ONE, like=True) == -90
    assert pc.scores() == {ONE: -90}


def test_a_vote_at_the_limit_writes_nothing(pc):
    votes(pc, 10)
    before = pc.version_vector()
    assert pc.vote(ONE, like=True) == 100
    assert pc.version_vector() == before


def test_only_library_songs_can_be_voted_on(pc):
    with pytest.raises(KeyError):
        pc.vote(song(2).id, like=True)


def test_votes_made_apart_all_count_once(pc, phone):
    votes(pc, 3)
    votes(phone, 2, 1)
    for _ in range(3):
        sync(pc, phone)
    assert pc.score(ONE) == phone.score(ONE) == 40


def test_limits_hold_when_both_reach_them_apart(pc, phone):
    votes(pc, 9)
    sync(pc, phone)
    votes(pc, 1)
    votes(phone, 1)
    sync(pc, phone)
    assert pc.score(ONE) == phone.score(ONE) == 100
    phone.vote(ONE, like=False)
    sync(pc, phone)
    assert pc.score(ONE) == phone.score(ONE) == 90


def test_score_survives_removal_and_a_vote_does_not_undo_one(pc, phone):
    votes(pc, 2)
    sync(pc, phone)
    pc.remove_track(ONE)
    phone.vote(ONE, like=True)
    sync(pc, phone)
    assert pc.tracks() == [] and [t.id for t in phone.tracks()] == [ONE]
    pc.add_track(song(1))
    sync(pc, phone)
    assert pc.score(ONE) == phone.score(ONE) == 30


@pytest.mark.parametrize("phone_first", [False, True])
def test_restored_backup_keeps_votes_from_before_and_after(tmp_path, phone_first):
    pc, phone, copy = Store(tmp_path / "a.db"), Store(":memory:"), tmp_path / "b.db"
    pc.add_track(song(1))
    votes(pc, 1)
    pc._db.execute("VACUUM INTO ?", (str(copy),))
    votes(pc, 3)  # lost with the restore, but the phone has them
    sync(pc, phone)
    votes(phone, 0, 1)
    restored = Store(copy)
    votes(restored, 2)
    if phone_first:
        pull(phone, restored)
    sync(restored, phone)
    assert restored.score(ONE) == phone.score(ONE) == 50


def test_a_library_from_before_scores_opens_with_every_song_at_zero(tmp_path):
    path = tmp_path / "old.db"
    old = Store(path)
    old.add_track(song(1))
    old.close()
    db = sqlite3.connect(path)
    db.execute("DROP INDEX records_vote")
    db.commit()
    db.close()
    s = Store(path)
    assert s.score(ONE) == 0 and len(s.tracks()) == 1
    assert s.vote(ONE, like=True) == 10


@pytest.mark.parametrize(
    "fields",
    [
        {"points": 10},
        {"track_id": "", "points": 10},
        {"track_id": ONE},
        {"track_id": ONE, "points": 101},
        {"track_id": ONE, "points": True},
        {"track_id": ONE, "points": 1.5},
    ],
)
def test_bad_votes_are_refused(pc, phone, fields):
    phone.vote(ONE, like=True)
    records, vv = phone.changes_since(pc.position())
    assert [r["kind"] for r in records] == ["vote"]
    with pytest.raises(InvalidRecord):
        pc.merge([{**records[0], "fields": fields}], vv)
    assert pc.score(ONE) == 0


@pytest.mark.parametrize("seed", range(10))
def test_three_devices_agree_on_every_score(seed):
    rng = random.Random(seed)
    now = [0, 0, 0]
    stores = [Store(":memory:", clock=lambda i=i: now[i]) for i in range(3)]
    for s in stores:
        for n in range(3):
            s.add_track(song(n))
    for _ in range(200):
        i = rng.randrange(3)
        now[i] = max(0, now[i] + rng.randint(-50, 200))
        if rng.random() < 0.8:
            stores[i].vote(song(rng.randrange(3)).id, like=rng.random() < 0.7)
        else:
            pull(stores[i], stores[rng.choice([j for j in range(3) if j != i])])
    for _ in range(3):
        for a in stores:
            for b in stores:
                if a is not b:
                    pull(a, b)
    assert stores[0].scores() == stores[1].scores() == stores[2].scores()
    for id, value in stores[0].scores().items():
        assert -100 <= value <= 100 and value == stores[0].score(id)


def test_shuffle_favours_high_scores():
    rng = random.Random(1)
    scores = {f"s{n:02}": 0 for n in range(20)} | {"up": 50, "down": -50, "never": -100}
    played: list[str] = []
    for _ in range(20_000):
        played.append(score.pick(scores, played, rng.random()))
    assert "never" not in played
    # Skipping recent songs evens things out, so this is less than the 4 to 1 of the weights.
    assert played.count("up") > 1.7 * played.count("s00") > 3 * played.count("down") > 0
    assert all(a != b for a, b in zip(played, played[1:], strict=False))
