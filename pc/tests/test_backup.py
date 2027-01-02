"""Backup files. The rules: docs/data-model.md, "Backup files"."""

import json

import pytest
from PySide6.QtWidgets import QFileDialog
from test_store import pull, song, sync, view
from test_ui import app, said, wait_for, window  # noqa: F401 - app and window are fixtures

from tunelink.core import backup
from tunelink.core.backup import Backup, BackupError
from tunelink.core.model import Restored
from tunelink.core.podcasts import Kind, Source
from tunelink.core.store import InvalidRecord, Store
from tunelink.ui.backup import BackupPart, outcome
from tunelink.ui.controller import Route


@pytest.fixture
def full():
    s = Store(":memory:")
    mine = s.create_playlist("Mine")
    for n in (1, 2, 3):
        s.add_to_playlist(mine, song(n))
    s.move_item(s.items(mine)[2].id, 0)
    s.exclude_playlist(s.create_playlist("Memes"), True)
    for _ in range(12):
        s.vote(song(1).id, True)
    s.vote(song(1).id, False)
    s.vote(song(2).id, False)
    return s


def same(a, b):
    return view(a) == view(b) and a.scores() == b.scores()


def everything(s):
    return s._query("SELECT * FROM records ORDER BY kind, id")


def test_an_empty_library_gets_everything_back(full):
    new = Store(":memory:")
    assert new.restore(full.backup()) == Restored(tracks=3, playlists=2, items=3, votes=12)
    assert same(new, full)
    assert new.backup() == full.backup()  # also the old stamps
    assert new.restore(full.backup()) == Restored()


def test_what_is_there_stays(full):
    saved = full.backup()
    mine = next(p.id for p in full.playlists() if p.name == "Mine")
    full.rename_playlist(mine, "Better name")
    full.add_to_playlist(mine, song(4))
    full.move_item(full.items(mine)[0].id, 3)
    full.vote(song(3).id, True)
    before = [tuple(r) for r in everything(full)]
    assert full.restore(saved) == Restored()
    assert [tuple(r) for r in everything(full)] == before


def test_what_was_deleted_comes_back(full):
    saved = full.backup()
    mine = next(p.id for p in full.playlists() if p.name == "Mine")
    order = [i.track.id for i in full.items(mine)]
    full.rename_playlist(mine, "Better name")
    full.remove_track(song(1).id)
    full.delete_playlist(mine)
    assert full.restore(saved) == Restored(tracks=1, playlists=1, items=1)
    assert [i.track.id for i in full.items(mine)] == order
    assert "Better name" in [p.name for p in full.playlists()]


def test_synced_devices_get_it_too(full):
    phone = Store(":memory:")
    sync(full, phone)
    saved = full.backup()
    phone.remove_track(song(1).id)
    sync(full, phone)
    assert full.track(song(1).id) and phone.track(song(1).id) is None
    phone.restore(saved)
    sync(full, phone)
    assert phone.track(song(1).id) and same(full, phone)


def test_newer_edits_elsewhere_win_on_a_new_device(full):
    phone = Store(":memory:")
    sync(full, phone)
    saved = full.backup()
    mine = next(p.id for p in phone.playlists() if p.name == "Mine")
    phone.rename_playlist(mine, "Renamed since")
    phone.move_item(phone.items(mine)[0].id, 2)
    order = [i.track.id for i in phone.items(mine)]
    new = Store(":memory:")
    new.restore(saved)
    pull(new, phone)
    sync(new, phone)
    assert "Renamed since" in [p.name for p in new.playlists()]
    assert [i.track.id for i in new.items(mine)] == order
    assert same(new, phone)


def test_an_item_keeps_its_playlist_and_song_from_a_deletion_not_heard_of_yet(full):
    phone = Store(":memory:")
    sync(full, phone)
    saved = full.backup()
    mine = next(p.id for p in full.playlists() if p.name == "Mine")
    phone.remove_track(song(1).id)
    phone.delete_playlist(mine)
    full.remove_item(next(i.id for i in full.items(mine) if i.track.id == song(1).id))
    assert full.restore(saved) == Restored(items=1)
    sync(full, phone)
    assert same(full, phone)
    assert song(1).id in [i.track.id for i in phone.items(mine)]


def test_an_item_without_its_song_or_playlist_is_left_out(full):
    saved = [r for r in full.backup() if r["id"] != song(1).id]
    new = Store(":memory:")
    assert new.restore(saved).items == 2
    assert new.restore([r for r in saved if r["kind"] == "item"]).items == 0


def test_a_stamp_from_the_future_does_not_stay_there(full):
    saved = full.backup()
    for r in saved:
        r["stamp"][0] = 2**62 - 1
    new = Store(":memory:", clock=lambda: 1_000_000)
    new.restore(saved)
    assert new._get("hlc") == 1_000_000 << 16
    mine = next(p.id for p in new.playlists() if p.name == "Mine")
    new.rename_playlist(mine, "Still works")
    phone = Store(":memory:")
    sync(new, phone)
    assert same(new, phone) and "Still works" in [p.name for p in phone.playlists()]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"kind": "peer", "id": "x", "fields": {}, "stamp": [1, "a"]},
        {"kind": "vote", "id": "x", "fields": {"track_id": "t", "points": 101}, "stamp": [1, "a"]},
        {"kind": "track", "id": "x", "fields": {"title": 5}, "stamp": [1, "a"]},
        {"kind": "track", "id": "x", "fields": {}, "stamp": [2**62, "a"]},
    ],
)
def test_one_bad_record_stops_it_all(full, bad):
    new = Store(":memory:")
    with pytest.raises(InvalidRecord):
        new.restore([*full.backup(), bad])
    assert everything(new) == []


# --- the file -----------------------------------------------------------------------


def test_the_file(tmp_path, full):
    path = tmp_path / "a.tunelink.json"
    b = Backup(5, full.backup(), {"theme": "ocean"}, [])
    backup.write(path, b)
    assert backup.read(path) == b
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


def test_a_failed_save_leaves_the_old_file(tmp_path):
    path = tmp_path / "a.json"
    path.write_text("old")
    with pytest.raises(TypeError):
        backup.write(path, Backup(5, [object()]))
    assert path.read_text() == "old" and len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize(
    "text",
    [
        "", "[]", "{}", "[" * 100_000, "\udcff",
        '{"tunelink_backup": true, "made_at": 1, "from": "pc", "records": []}',
        '{"tunelink_backup": 1, "made_at": 1, "from": "pc"}',
        '{"tunelink_backup": 1, "made_at": NaN, "from": "pc", "records": []}',
        '{"tunelink_backup": 1, "made_at": 1, "from": "pc", "records": [], "settings": []}',
    ],
)  # fmt: skip
def test_other_files(tmp_path, text):
    path = tmp_path / "x.json"
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    with pytest.raises(BackupError, match="isn't a TuneLink backup"):
        backup.read(path)


def test_a_file_from_a_newer_version(tmp_path):
    path = tmp_path / "x.json"
    path.write_text('{"tunelink_backup": 2}')
    with pytest.raises(BackupError, match="Update TuneLink first"):
        backup.read(path)


# --- the window ---------------------------------------------------------------------


@pytest.fixture
def part(window):  # noqa: F811
    window.app.podcasts.engine._look_now.set = lambda: None  # no test goes to the web
    window.open(Route("settings", "storage"))
    return window.page.findChild(BackupPart)


def test_saving_and_restoring(app, window, part, tmp_path, monkeypatch):  # noqa: F811
    store, engine = window.app.store, window.app.podcasts.engine
    mine = store.create_playlist("Mine")
    store.add_to_playlist(mine, song(1))
    store.set_setting("fetch", False)
    store.set_setting("theme", "ocean")
    store.set_setting("searches", ["private words"])
    store.set_setting("plugins_allowed", {"x": True})
    pka = "UC" + "a" * 22
    engine.store.add_channel(pka, "PKA", "https://yt3.example/p.jpg")
    pods = (Source("PL" + "b" * 16, "Episodes", True),)
    engine.store.set_kind(pka, Kind.PLAYLISTS, pods, chosen=True)
    path = tmp_path / "mine.tunelink.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    part.save.click()
    wait_for(app, lambda: said(window) == "Saved 1 song and 1 playlist to mine.tunelink.json")
    text = path.read_text("utf-8")
    assert "private words" not in text and "plugins" not in text
    assert store.device_id not in text
    assert json.loads(text)["settings"] == {"theme": "ocean", "fetch": False}

    store.remove_track(song(1).id)
    engine.store.remove_channel(pka)
    store._db.execute("DELETE FROM meta WHERE key='setting.fetch'")
    store.set_setting("theme", "plum")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    asked = []
    monkeypatch.setattr(part, "_may_restore", lambda b: asked.append(b) or len(asked) > 1)
    part.back.click()
    wait_for(app, lambda: asked)
    assert store.tracks() == []
    part.back.click()
    wait_for(app, lambda: said(window).startswith("Brought back"))
    assert said(window) == (
        "Brought back 1 song, 1 playlist entry, 1 podcast channel and 1 setting."
        " Settings count from the next start of TuneLink"
    )
    assert [i.track.id for i in store.items(mine)] == [song(1).id]
    assert store.setting("fetch") is False and store.setting("theme") == "plum"
    [channel] = engine.store.channels()
    assert (channel.name, channel.sources, channel.chosen) == ("PKA", pods, True)


def test_what_a_file_can_not_do(app, window, part, tmp_path, monkeypatch):  # noqa: F811
    settings = {
        "theme": "no such", "fetch": "yes", "picture_bytes": 1, "account_songs_an_hour": 10**6,
        "network": True, "plugins_on": ["evil"], "volume": 5,
        "even_volume": 1, "played_songs": 5000,
    }  # fmt: skip
    channels = [None, {}, {"id": "../x"}, {"id": "UC" + "a" * 22, "name": "No kind"}]
    path = tmp_path / "x.json"
    monkeypatch.setattr(part, "_may_restore", lambda b: True)
    before = window.app.store._query("SELECT * FROM meta")
    backup.write(path, Backup(1, [], settings, channels))
    part.look_at(path)
    wait_for(app, lambda: said(window).startswith("Nothing was missing"))
    backup.write(path, Backup(1, [], {"fetch": False}, [], "phone"))
    window.message.setText("")
    part.look_at(path)
    wait_for(app, lambda: said(window).startswith("Nothing was missing"))
    assert window.app.store._query("SELECT * FROM meta") == before
    assert window.app.podcasts.engine.store.channels() == []
    backup.write(path, Backup(1, [{"kind": "track"}]))
    part.look_at(path)
    wait_for(app, lambda: said(window) == "This backup can't be restored. Nothing was changed.")
    path.write_text("holiday photo")
    part.look_at(path)
    wait_for(app, lambda: "isn't a TuneLink backup" in said(window))


def test_the_question(window, part, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda b: shown.append(b.text() + b.informativeText()))
    assert part._may_restore(Backup(1_798_722_000_000, [{"kind": "track"}])) is False
    assert shown[0].startswith("Restore the backup from 31 December 2026?It has 1 song and 0 play")


def test_words():
    assert outcome(Restored(), 0, 0) == "Nothing was missing, so nothing changed"
    assert outcome(Restored(1200, 1), 0, 0) == "Brought back 1,200 songs and 1 playlist"
