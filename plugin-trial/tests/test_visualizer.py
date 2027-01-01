"""With a made-up song. What TuneLink's player would ask for is asked here with requests and PyAV."""

import math
import struct
import sys
import time
import wave
from array import array
from pathlib import Path

import av
import pytest
import requests
from test_music_mic import load

sys.path.insert(0, str(Path(__file__).parents[1] / "visualizer"))
main = load("visualizer")
sound, looks, film = (sys.modules[n] for n in ("sound", "looks", "film"))
RATE = 22_050


@pytest.fixture(scope="module")
def song(tmp_path_factory):
    """Two seconds each of nothing, a low note, and a high note."""
    path = tmp_path_factory.mktemp("song") / "song.wav"
    notes = [(0, 0), (80, 9000), (5000, 9000)]
    samples = [
        int(loud * math.sin(6.2832 * hz * i / RATE)) for hz, loud in notes for i in range(2 * RATE)
    ]
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(array("h", samples).tobytes())
    return str(path)


def until(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.01)


def test_low_notes_are_left_and_high_ones_right(song):
    opened = sound.Song(song)
    assert abs(opened.seconds - 6) < 0.05
    ear = sound.Ear(opened, 30)
    strongest = lambda bars: bars.index(max(bars))
    assert max([ear.hear(n, 40) for n in range(30, 45)][-1]) == 0
    low = [ear.hear(n, 40) for n in range(80, 100)][-1]
    assert strongest(low) < 8 and max(low) > 0.9 and ear.bass > 0.3
    high = [ear.hear(n, 40) for n in range(140, 170)][-1]
    assert strongest(high) > 30 and ear.bass < 0.1
    back = [ear.hear(n, 40) for n in range(80, 100)][-1]  # the person went back in the song
    assert strongest(back) < 8
    assert [ear.hear(n, 40) for n in range(185, 260)][-1] == [0] * 40  # after its end
    opened.close()


@pytest.mark.parametrize("shape", looks.SHAPES)
@pytest.mark.parametrize("count, mirror", [(8, True), (96, False), (31, True)])
def test_every_shape_can_be_drawn(song, shape, count, mirror):
    ear = sound.Ear(sound.Song(song), 30)
    painter = looks.Painter(None, (320, 180), 30)
    look = looks.Look(shape, "cover", "white", "cover", count=count, mirror=mirror)
    first = painter.draw(look, ear, 0)
    for n in range(80, 90):
        last = painter.draw(look, ear, n)
    assert (last.width(), last.height()) == (320, 180) and first != last


def test_settings_that_make_no_sense_are_left_out():
    s = main.checked({"look": "nonsense", "count": 1000, "calm": True, "first": "white", "x": 1})
    assert s == main.DEFAULTS | {"count": 100, "first": "white"}
    for look in main.CHOICES["look"]:
        for colours in main.CHOICES["colours"]:
            main.look_of(main.checked({"look": look, "colours": colours}))


@pytest.fixture
def plugin(song, monkeypatch):
    told = []
    monkeypatch.setattr(main, "tell", lambda t, **m: told.append({"t": t, **m}))
    monkeypatch.setattr(main, "AGAIN", 0.05)
    monkeypatch.setattr(main, "LEAVES", 0.1)
    v = main.Visualizer()
    v.covers = lambda: [m for m in told if m["t"] == "cover"]
    v.panel = lambda: {i["id"]: i for i in [m for m in told if m["t"] == "panel"][-1]["items"]}
    v.told = told
    v.play = lambda id="1", **more: v.take(
        {"t": "song", "id": id, "file": song, "large": True, "playing": True} | more
    )
    v.take({"t": "hello", "v": 5, "settings": {}, "components": ""})
    yield v
    v.play("")


def test_the_player_can_read_it_and_go_to_any_place(plugin):
    plugin.play()
    [cover] = plugin.covers()
    assert cover["song"] == "1" and cover["shifts"] == [[0, 0]]
    with av.open(cover["url"]) as video:
        stream = video.streams.video[0]
        assert (stream.width, stream.height, stream.average_rate) == (960, 540, 30)
        assert float(stream.duration * stream.time_base) == pytest.approx(7, abs=0.1)
        first = next(video.decode(stream))
        assert first.time == 0
        video.seek(3_000_000)
        later = next(video.decode(stream))
        assert later.time == 3 and bytes(later.planes[0]) != bytes(first.planes[0])
    url = cover["url"]
    whole = requests.get(url, headers={"Range": "bytes=0-99"})
    size = int(whole.headers["Content-Range"].rpartition("/")[2])
    assert size > 200 * 960 * 540 * 4 and len(whole.content) == 100
    assert requests.get(url, headers={"Range": f"bytes={size}-"}).status_code == 416
    assert requests.get(url + "x").status_code == 404


def test_the_head_of_a_long_song():
    class Long:
        size, fps, frames = (1280, 720), 60, 3 * 3600 * 60

        def picture(self, n):
            raise AssertionError

    head = film.head(Long())
    at = head.index(b"co64") + 12
    assert struct.unpack(">Q", head[at : at + 8])[0] == len(head)
    assert struct.unpack(">Q", head[-8:])[0] == 16 + Long.frames * 1280 * 720 * 4


def test_nothing_is_drawn_unseen(plugin, monkeypatch):
    drawn = []
    draw = looks.Painter.draw
    monkeypatch.setattr(looks.Painter, "draw", lambda *a: drawn.append(1) or draw(*a))
    plugin.play()
    with requests.get(plugin.covers()[0]["url"], stream=True) as answer:
        until(lambda: drawn)
        plugin.play(large=False)  # minimized, as the player doesn't go away
        time.sleep(0.1)
        n = len(drawn)
        until(lambda: not plugin.server.is_watched)
        assert len(drawn) == n
        with pytest.raises(requests.RequestException):
            for _ in answer.iter_content(1 << 20):
                pass
    assert len(plugin.covers()) == 1
    plugin.play()
    assert len(plugin.covers()) == 2 and plugin.covers()[0]["url"] != plugin.covers()[1]["url"]


def test_music_videos_goes_first_unless_the_person_wants_it_otherwise(plugin):
    plugin.play()
    url = plugin.covers()[0]["url"]

    def look_away():
        with requests.get(url, stream=True) as answer:
            next(answer.iter_content(1000))
        until(lambda: not plugin.server.is_watched)
        time.sleep(0.2)

    look_away()
    plugin.play(large=False)
    plugin.play()
    assert len(plugin.covers()) == 1
    plugin.take({"t": "set", "id": "always", "value": True})
    assert len(plugin.covers()) == 2
    look_away()
    assert len(plugin.covers()) == 3 and plugin.covers()[2]["url"] == url


def test_a_song_that_isnt_here_yet_or_is_broken(plugin, tmp_path):
    import threading

    got = []
    get = lambda: got.append(requests.get(plugin.covers()[-1]["url"], stream=True).status_code)
    plugin.play(file="")
    threading.Thread(target=get, daemon=True).start()
    time.sleep(0.2)
    assert got == []
    plugin.play()
    until(lambda: got)
    assert got == [206]
    (tmp_path / "bad").write_bytes(b"nonsense" * 100)
    plugin.play("2", file=str(tmp_path / "bad"))
    get()
    assert got[1] == 404 and "couldn't be read" in plugin.panel()["state"]["text"]
    plugin.play("3")
    assert "large cover" in plugin.panel()["state"]["text"]


def test_the_page_shows_what_the_look_needs(plugin):
    assert "colours" in plugin.panel() and "shape" not in plugin.panel()
    plugin.take({"t": "set", "id": "look", "value": "custom"})
    assert {"shape", "first", "count", "glow"} <= plugin.panel().keys()
    plugin.take({"t": "set", "id": "shape", "value": "stars"})
    assert not {"colours", "count", "mirror"} & plugin.panel().keys()
    assert plugin.told[-2]["settings"]["shape"] == "stars"
    plugin.take({"t": "set", "id": "shape", "value": "nonsense"})
    assert plugin.settings["shape"] == "stars"
