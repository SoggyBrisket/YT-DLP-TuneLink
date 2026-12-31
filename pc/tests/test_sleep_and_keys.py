"""The sleep timer, and the keyboard's keys for playing. Windows' side of the keys is tried by
packaging/test_media_keys.py."""

import threading

import pytest
from PySide6.QtGui import QKeySequence
from test_ui import END, FOUND, THIRD, app, fill, play_library, wait_for, window  # noqa: F401

from tunelink.ui.controller import Route
from tunelink.ui.media_keys import MediaKeys
from tunelink.ui.sleep import AT_END


@pytest.fixture
def sounds(window, monkeypatch):  # noqa: F811
    """Whether the player sounds. The songs of these tests hold no real music."""
    state = {"on": True}
    kind = type(window.app.player)
    monkeypatch.setattr(kind, "playing", property(lambda _: state["on"]))
    player = window.app.player._media_player
    monkeypatch.setattr(player, "pause", lambda: state.update(on=False))
    monkeypatch.setattr(player, "play", lambda: state.update(on=True))
    return state


def test_the_time_is_up(app, window, sounds):  # noqa: F811
    fill(window, *FOUND)
    play_library(window)
    said, sleep = [], window.app.sleep
    window.app.said.connect(lambda text, _: said.append(text))
    window.open(Route("settings"))
    choice = window.page.sleep
    choice.setCurrentIndex(choice.findData(30))
    choice.activated.emit(choice.currentIndex())
    assert sleep.choice == 30 and 29 * 60_000 < sleep._timer.remainingTime() <= 30 * 60_000
    assert window.page.sleep_text.text() == f"Stops at {sleep.until:%H:%M}"
    sleep._timer.start(0)
    wait_for(app, lambda: sleep.choice is None)
    assert not sounds["on"] and "sleep timer" in said[-1]
    assert choice.currentText() == "Off" and sleep.until is None


def test_the_time_is_up_during_an_episode(app, window):  # noqa: F811
    paused = []
    window.app.sleep.pause_episode = lambda: paused.append(True)
    window.app.sleep.set(15)
    window.app.sleep._timer.start(0)
    wait_for(app, lambda: paused)


def test_it_stops_when_the_song_ends(app, window, sounds):  # noqa: F811
    fill(window, *FOUND, THIRD)
    player, sleep = play_library(window), window.app.sleep
    sleep.set(AT_END)
    first = player.track
    player._on_status(END)
    assert player.track == first and sleep.choice is None and not player.stops_at_end
    player._on_status(END)  # after that, songs follow one another again
    assert player.track != first
    sleep.set(AT_END)
    sleep.set(None)
    now = player.track
    player._on_status(END)
    assert player.track != now


class FakeControls:
    def __init__(self, pressed):
        self.pressed, self.shown, self.closed = pressed, [], False

    def show(self, *what):
        self.shown.append(what)

    def close(self):
        self.closed = True


def test_the_keys_and_what_windows_shows(app, window, sounds):  # noqa: F811
    keys, made = window.media_keys, []
    keys._make = lambda pressed: made.append(FakeControls(pressed)) or made[-1]
    sounds["on"] = False
    keys.refresh()
    assert not made  # it doesn't take the keys before anything plays
    in_window = [k.toString() for a in window.actions() for k in a.shortcuts()]
    assert "Media Next" in in_window

    sounds["on"] = True
    fill(window, *FOUND)
    player = play_library(window)
    controls = made[0]
    title, artist, playing = controls.shown[-1]
    assert title == player.track.title and artist in player.track.artists and playing
    left = [k for a in window.actions() for k in a.shortcuts()]
    assert not [k for k in left if "Media" in k.toString()] and QKeySequence("Ctrl+P") in left

    def press(act):  # Windows calls from a thread of its own
        t = threading.Thread(target=controls.pressed, args=(act,))
        t.start()
        t.join()
        app.processEvents()

    press("pause")
    assert not sounds["on"]
    player.changed.emit()
    assert controls.shown[-1] == (title, artist, False)
    press("play")
    assert sounds["on"]
    first = player.track
    press("next")
    assert player.track != first and controls.shown[-1][0] == player.track.title
    press("previous")
    assert player.track == first
    many = len(controls.shown)
    player.changed.emit()
    assert len(controls.shown) == many and len(made) == 1
    keys.close()
    assert controls.closed


def test_music_goes_on_without_windows_controls(app, window, sounds):  # noqa: F811
    def fails(pressed):
        raise ImportError("no such part")

    window.media_keys._make = fails
    fill(window, *FOUND)
    assert play_library(window).track
    assert isinstance(window.media_keys, MediaKeys) and window.media_keys._controls is None
    assert "Media Next" in [k.toString() for a in window.actions() for k in a.shortcuts()]
