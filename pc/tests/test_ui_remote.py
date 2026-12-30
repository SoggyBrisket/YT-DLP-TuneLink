"""The phone's remote control for this PC, over the real link."""

import pytest
from simulated import Phone
from test_podcasts import make
from test_ui import FOUND, THIRD, app, window  # noqa: F401
from test_ui_podcasts import film, pods, until  # noqa: F401

from tunelink.core.lyrics import Lyrics
from tunelink.ui import remote
from tunelink.ui.controller import Route
from tunelink.ui.player import Origin, Repeat

LIBRARY = Origin("Library", "library:")


@pytest.fixture
def tone(tmp_path):
    """A real song, so that Qt's player really plays."""
    path = tmp_path / "tone.m4a"
    make(path, "audio", 60)
    return path


class Watcher:
    """The phone with a watch."""

    def __init__(self, qt, window, root):  # noqa: F811
        self.qt, self.heard, self.passed = qt, [], 0
        window.remote._heard.connect(self._pass)
        self.phone = Phone(root)
        manager = window.app.manager
        session = self.phone.join(manager._listener, manager.show_code().to_uri())
        session.on_remote = self.heard.append
        self.session = session

    def _pass(self):
        self.passed += 1  # the PC has just done what it was told, and answered

    @property
    def now(self):
        return self.heard[-1]

    def ask(self, kind="remote.on", **fields):
        n = self.passed
        self.session.send_remote({"t": kind, **fields})
        until(self.qt, lambda: self.passed > n)
        self.session.sync_library()  # the answer went ahead of this one
        return self.now

    def do(self, act, value=0, song=None):
        return self.ask("remote.do", act=act, value=value, song=song)


@pytest.fixture
def watcher(app, window, tmp_path):  # noqa: F811
    w = Watcher(app, window, tmp_path)
    yield w
    w.phone.close()


@pytest.fixture
def playing(app, window, tone):  # noqa: F811
    for t in (*FOUND, THIRD):
        window.app.store.add_track(t)
        copy = tone.with_name(f"{t.video_id}.m4a")
        copy.write_bytes(tone.read_bytes())
        window.app.media.adopt(t.id, copy, "audio/mp4")
    window.app.library_changed.emit()
    player = window.app.player
    player.play([*FOUND, THIRD], 0, LIBRARY)
    until(app, lambda: player.playing and player.position() > 0)
    return player


def test_the_watch_pauses_the_pc_and_plays_on(app, window, playing, watcher):  # noqa: F811
    now = watcher.ask()
    assert now["kind"] == "song" and now["playing"] and not now["waiting"]
    assert now["song"]["title"] == "First song" and now["next"] == "Second song"
    assert now["duration"] > 50_000 and 0 <= now["ago"] < 20_000
    assert not watcher.do("pause")["playing"] and not playing.playing
    assert not watcher.do("pause")["playing"] and not playing.playing  # twice is still a pause
    watcher.do("play")
    until(app, lambda: playing.playing and watcher.now["playing"])
    watcher.do("play")
    assert playing.playing


def test_every_button_of_the_music(app, window, playing, watcher):  # noqa: F811
    first, second = FOUND[0].id, FOUND[1].id
    watcher.do("next")
    until(app, lambda: watcher.now["song"]["id"] == second)
    watcher.do("like", song=first)  # pressed while the first was still shown
    assert window.app.store.scores() == {first: 10}
    assert watcher.do("dislike", song=second)["song"]["score"] == -10
    watcher.do("previous")
    until(app, lambda: watcher.now["song"]["id"] == first)
    assert watcher.do("repeat", 2)["repeat"] == "one" and playing.repeat is Repeat.ONE
    assert watcher.do("smart", 1)["smart"] and playing.shuffling
    watcher.do("seek", 30_000, song=second)  # a late press
    assert playing.position() < 20_000
    watcher.do("seek", 30_000, song=first)
    until(app, lambda: playing.position() >= 30_000)
    assert watcher.do("volume", 10)["volume"] == 10 and window.player_bar.volume.value() == 50
    assert watcher.do("volume", 999)["volume"] == remote.STEPS
    for bad in ({"act": None}, {"act": "repeat", "value": 9}, {"act": "seek", "value": "x"}):
        watcher.ask("remote.do", **bad)
    assert not watcher.session.closed


def test_lyrics_and_changes_come_by_themselves(app, window, playing, watcher):  # noqa: F811
    assert watcher.ask()["song"]["words"] is None
    window.app.store.set_lyrics(FOUND[0].id, Lyrics("La la"))
    until(app, lambda: watcher.now["song"]["words"])
    window.player_bar.volume.setValue(25)
    until(app, lambda: watcher.now["volume"] == 5)
    playing.toggle()
    until(app, lambda: not watcher.now["playing"])
    n = len(watcher.heard)
    with pytest.raises(AssertionError):
        until(app, lambda: len(watcher.heard) > n, 1.2)  # nothing changes, so nothing is said
    watcher.session.send_remote({"t": "remote.off"})
    until(app, lambda: not window.remote._phones)
    playing.toggle()
    until(app, lambda: playing.playing)
    assert len(watcher.heard) == n


def test_it_is_quiet_once_the_phone_is(app, window, watcher, monkeypatch):  # noqa: F811
    monkeypatch.setattr(remote, "SILENCE", 0.3)
    now = watcher.ask()
    assert now["song"] is None and now["ago"] is None and not now["playing"]
    until(app, lambda: not window.remote._timer.isActive())


def test_play_with_nothing_there_starts_smart_shuffle(app, window, playing, watcher):  # noqa: F811
    playing.stop()
    playing._forget()
    watcher.do("play")
    until(app, lambda: watcher.now["song"] and watcher.now["smart"])


def test_only_a_real_start_counts(app, window, playing, monkeypatch):  # noqa: F811
    desk, clock = window.remote, [1000.0]
    monkeypatch.setattr(remote.time, "monotonic", lambda: clock[0])
    started = desk._started
    playing.next()
    until(app, lambda: playing.playing and playing.track == FOUND[1])
    assert desk._started == started
    playing.toggle()
    until(app, lambda: not playing.playing)
    clock[0] += 60
    playing.toggle()
    until(app, lambda: playing.playing)
    assert desk._started == clock[0]


def test_pause_also_stops_a_song_on_its_way(app, window, watcher, monkeypatch):  # noqa: F811
    player = window.app.player
    monkeypatch.setattr(window.app, "_fetch_now", lambda: None)
    player.play([THIRD], 0, LIBRARY)
    now = watcher.ask()
    assert now["playing"] and now["waiting"]
    assert not watcher.do("pause")["playing"]
    player.arrived(THIRD)
    assert not player.playing and not player.loading


def test_pause_during_a_filling_song_is_silence(app, window, playing, watcher):  # noqa: F811
    player, wanted = playing, FOUND[1]
    player.toggle()
    until(app, lambda: not player.playing)
    path = window.app.media.find(wanted.id)
    kept = path.read_bytes()
    path.unlink()
    window.app._fetch = lambda track: None
    player.play([wanted], 0, LIBRARY)
    player._fill()
    until(app, lambda: player.filling and player.playing)
    watcher.do("pause")
    path.write_bytes(kept)
    player.arrived(wanted)
    assert player.track == wanted and not player.playing
    watcher.do("play")
    until(app, lambda: player.playing)


def test_an_episode_can_be_paused_and_skipped(app, window, film, pods, watcher):  # noqa: F811
    from test_ui_podcasts import A

    window.app.podcasts.play(pods.store.episode(A))
    page = window.page
    until(app, lambda: page.playing and page.player.position() > 20_000)
    now = watcher.ask()
    assert now["kind"] == "episode" and now["playing"] and now["ago"] is not None
    assert now["song"]["title"] == "Episode a" and now["song"]["artist"] == "The Long Bench"
    assert not watcher.do("pause")["playing"] and not page.playing
    at = page.player.position()
    watcher.do("previous")
    until(app, lambda: page.player.position() <= at - 9_000)
    watcher.do("volume", 4)
    assert page.controls.volume.value() == 20
    watcher.do("play")
    until(app, lambda: page.playing)
    window.open(Route("podcasts"))
    until(app, lambda: watcher.now["kind"] == "song" and watcher.now["song"] is None)
