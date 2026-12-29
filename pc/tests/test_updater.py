import json
import sys
import time

import pytest

from tunelink.media import updater as module
from tunelink.media.updater import PACKAGES, Updater, run_module_args
from tunelink.media.ytdlp import YtDlp


def fake_install(versions, folder, broken=False):
    for name in PACKAGES:
        code = name.replace("-", "_")
        (folder / code).mkdir()
        (folder / code / "__init__.py").write_text("")
        body = "raise SystemExit('broken')" if broken else f"print({versions[name]!r})"
        (folder / code / "__main__.py").write_text(body)
        info = folder / f"{code}-{versions[name]}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Name: {name}\nVersion: {versions[name]}\n")


@pytest.fixture
def updater(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    u = Updater(tmp_path / "with space" / "components")
    u.latest = {"yt-dlp": "2099.1.2", "ytmusicapi": "99.0"}
    u._latest = lambda package: u.latest[package]
    u._install = fake_install
    return u


def test_update_is_used_right_away_and_after_restart(updater):
    ytdlp = YtDlp(lambda: run_module_args("yt_dlp", updater.folder()))
    before = ytdlp.version()
    assert updater.folder() is None
    assert updater.update()
    assert ytdlp.version() == "2099.1.2" != before
    again = Updater(updater._root)
    again.activate()
    assert sys.path[0] == str(again.folder()) == str(updater.folder())
    assert not updater.update()


def test_broken_update_is_not_used(updater):
    updater._install = lambda v, f: fake_install(v, f, broken=True)
    with pytest.raises(RuntimeError, match="broken"):
        updater.update()
    assert updater.folder() is None
    assert [p for p in updater._root.iterdir() if p.is_dir()] == []


def test_older_copy_gives_way_to_a_newer_app(updater):
    updater.update()
    updater._bundled = {"yt-dlp": "2100.1.1", "ytmusicapi": "99.0"}
    assert updater.folder() is None
    updater.activate()
    assert [p for p in updater._root.iterdir() if p.is_dir()] == []


@pytest.mark.parametrize("state", ["", "[]", '{"folder": "../../elsewhere"}', '{"folder": "gone"}'])
def test_damaged_state_falls_back_to_the_bundled_copy(updater, state):
    updater._state.write_text(state)
    assert updater.folder() is None


def test_checks_only_now_and_then(updater):
    updater._state.write_text(json.dumps({"checked": time.time() - 60}))
    updater._check()
    assert updater.folder() is None
    updater._state.write_text(json.dumps({"checked": time.time() - module.CHECK_EVERY - 1}))
    updater._check()
    assert updater.folder()
