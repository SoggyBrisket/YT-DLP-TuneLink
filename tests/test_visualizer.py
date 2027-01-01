"""With a made-up song. What TuneLink's player would ask for is asked here with requests and PyAV."""

import io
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


def write(path, samples, rate=48_000):
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(array("h", [int(v * 32767) for v in samples]).tobytes())
    return str(path)


def tone(hz, loud, seconds, rate=48_000):
    return [loud * math.sin(2 * math.pi * hz * i / rate) for i in range(int(seconds * rate))]


def heights(path, frames, count=48, fps=30):
    ear = sound.Ear(sound.Song(path), fps)
    return [ear.hear(n, count) for n in range(frames)]


def test_low_notes_are_left_and_high_ones_right(song):
    opened = sound.Song(song)
    assert abs(opened.seconds - 6) < 0.05
    ear = sound.Ear(opened, 30)
    strongest = lambda bars: bars.index(max(bars))
    assert max([ear.hear(n, 40) for n in range(30, 45)][-1]) == 0
    low = [ear.hear(n, 40) for n in range(80, 100)][-1]
    assert strongest(low) == int(sound.place(80) * 40) and max(low) > 0.95 and ear.bass > 0.2
    high = [ear.hear(n, 40) for n in range(140, 170)][-1]
    assert strongest(high) == int(sound.place(5000) * 40) and ear.bass < 0.1
    back = [ear.hear(n, 40) for n in range(80, 100)][-1]  # the person went back in the song
    assert strongest(back) == strongest(low)
    assert [ear.hear(n, 40) for n in range(185, 260)][-1] == [0] * 40  # after its end
    opened.close()


@pytest.mark.parametrize("hz", [40, 60, 97, 250, 480, 520, 1000, 4000, 10_000, 15_000])
def test_a_tone_has_its_true_strength_at_its_true_place(tmp_path, hz):
    """-12 dB below the loudest possible, whether it is between two of the steps or not."""
    opened = sound.Song(write(tmp_path / "t", tone(hz, 10 ** (-12 / 20), 0.8)))
    found = sound.bands(*(sound.powers(x) for x in opened.moment(0.4)), 48)
    flat = [
        v - sound.SLOPE * math.log2(sound.frequency((n + 0.5) / 48) / 1000)
        for n, v in enumerate(found)
    ]
    assert max(flat) == pytest.approx(-12, abs=0.5)
    assert abs(flat.index(max(flat)) + 0.5 - sound.place(hz) * 48) < 1.1


def test_half_as_strong_is_as_far_below_as_the_scale_says(tmp_path):
    for down in (6, 20, 30):
        both = [
            a + b
            for a, b in zip(
                tone(1000, 0.5, 1.4), tone(250, 0.5 * 10 ** ((-down + 3) / 20), 1.4), strict=True
            )
        ]  # 250 Hz is two octaves lower, which takes 3 dB
        bars = heights(write(tmp_path / "t", both), 40)[-1]
        k = round(sound.place(250) * 48)
        assert (1 - max(bars[k - 2 : k + 2])) * sound.reach(0.5) == pytest.approx(down, abs=0.7)


@pytest.mark.parametrize("hz", [60, 250, 1000, 6000])
def test_a_beat_is_seen_when_it_is_heard(tmp_path, hz):
    path = write(tmp_path / "t", [0] * 48_000 + tone(hz, 0.8, 0.5))
    first = next(n for n, bars in enumerate(heights(path, 80, fps=60)) if max(bars) > 0.5)
    assert abs(first / 60 - 1) < 0.02


@pytest.mark.parametrize("shape", looks.SHAPES)
@pytest.mark.parametrize("count, mirror", [(8, True), (96, False), (31, True)])
def test_every_shape_can_be_drawn(song, shape, count, mirror):
    ear = sound.Ear(sound.Song(song), 30)
    painter = looks.Painter(None, (320, 180), 30)
    look = looks.Look(shape, "cover", "white", "cover", count=count, mirror=mirror, scale=mirror)
    first = painter.draw(look, ear, 0)
    for n in range(80, 90):
        last = painter.draw(look, ear, n)
    assert (last.width(), last.height()) == (320, 180) and first != last


def picture(*colours):
    image = looks.QImage(60, 60, looks.QImage.Format.Format_RGB32)
    p = looks.QPainter(image)
    for n, c in enumerate(colours):
        p.fillRect(0, n * 60 // len(colours), 60, 60, looks.QColor(*c))
    p.end()
    return image


def test_the_colours_of_covers():
    hues = lambda image: [round(c.hsvHueF() * 360) for c in looks.colours_of(image)]
    assert hues(picture((10, 10, 120), (10, 10, 120), (200, 120, 0))) == [240, 36]
    assert hues(picture((0, 0, 0), (0, 30, 0), (0, 0, 0))) == [120, 156]  # very dark, but green
    for grey in (picture((0, 0, 0)), picture((90, 90, 92), (250, 250, 248))):
        first, second = looks.colours_of(grey)
        assert first.valueF() > 0.9 and second.valueF() > 0.9 and first.hsvSaturationF() < 0.1
    assert looks.colours_for("a") == looks.colours_for("a") != looks.colours_for("b")


def test_the_scale_is_where_the_bars_are():
    labels = looks.make_labels([540])
    look = looks.Look("bars", "white", "white", "black", glow=False, scale=True)

    class Only:
        bass = 0

        def hear(self, *_):
            return [1.0 if n == int(sound.place(1000) * 48) else 0.0 for n in range(48)]

    painter = looks.Painter(None, (960, 540), 30, "", labels)
    drawn = painter.draw(look, Only(), 0)
    lit = [x for x in range(70, 930) if drawn.pixelColor(x, 300).value() > 200]
    at = 960 * (0.07 + 0.9 * sound.place(1000))
    assert lit and min(lit) - 12 < at < max(lit) + 12
    bare = looks.Painter(None, (960, 540), 30).draw(look, Only(), 0)
    assert bare != drawn  # without letters it still works


def test_old_settings_get_the_songs_colours():
    old = {"look": "circle", "colours": "own", "first": "pink", "second": "cyan", "glow": False}
    new = main.checked(main.from_before(old))
    assert (new["colours"], new["first"], new["look"]) == ("cover", "cover", "circle")
    assert main.from_before(old | {"colours": "neon", "look": "custom"})["first"] == "pink"
    assert main.from_before(old | {"colours": "neon"})["colours"] == "neon"
    kept = new | {"colours": "own"}
    assert main.from_before(kept) == kept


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
    v.shown = lambda: [m for m in told if m["t"] == "cover"]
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
    [cover] = plugin.shown()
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


def test_a_song_without_a_cover_gets_youtubes(plugin, monkeypatch, tmp_path):
    asked = []
    data = looks.QImage(320, 180, looks.QImage.Format.Format_RGB32)
    data.fill(looks.QColor(0, 200, 0))
    data.save(str(tmp_path / "c.png"))

    class Raw(io.BytesIO):
        def read(self, n, decode_content):
            return super().read(n)

    class Answer:
        raw = property(lambda _: Raw((tmp_path / "c.png").read_bytes()))
        __enter__ = lambda s: s
        __exit__ = lambda *_: None

        def raise_for_status(self):
            if "gone" in asked[-1]:
                raise requests.HTTPError

    monkeypatch.setattr(main.requests, "get", lambda url, **_: asked.append(url) or Answer())
    found = []
    plugin.covers.find("yt:abcdefghijk", found.append)
    until(lambda: found)
    assert (found[0].width(), found[0].height()) == (180, 180)
    plugin.covers.find("yt:abcdefghijk", found.append)
    plugin.covers.find("yt:../../evil", found.append)
    plugin.covers.find("file:abcdefghijk", found.append)
    assert len(found) == 2 and asked == ["https://i.ytimg.com/vi/abcdefghijk/mqdefault.jpg"]
    plugin.covers.find("yt:gonegonegon", found.append)
    until(lambda: len(asked) == 2)
    time.sleep(0.05)
    assert len(found) == 2


def test_the_cover_that_tunelink_keeps_comes_first(plugin, monkeypatch, tmp_path):
    got = []
    set_cover = looks.Painter.set_cover
    monkeypatch.setattr(
        looks.Painter,
        "set_cover",
        lambda p, c: got.append(c.pixelColor(5, 5).name()) or set_cover(p, c),
    )
    guess = []
    monkeypatch.setattr(plugin.covers, "find", lambda _, then: guess.append(then))
    for name, c in (("a", (255, 0, 0)), ("b", (0, 0, 255))):
        picture(c).save(str(tmp_path / f"{name}.png"))
    plugin.play(cover=str(tmp_path / "a.png"))
    assert requests.get(plugin.shown()[0]["url"], headers={"Range": "bytes=0-9"}).ok
    assert got == ["#ff0000"] and not guess
    plugin.play("2", cover=None)  # TuneLink still looks for this one's
    assert requests.get(plugin.shown()[1]["url"], headers={"Range": "bytes=0-9"}).ok
    assert len(got) == 1 and len(guess) == 1
    plugin.play("2", cover=str(tmp_path / "b.png"))
    until(lambda: got == ["#ff0000", "#0000ff"])
    guess[0](picture((0, 255, 0)))  # YouTube's came last, but isn't the better one
    assert len(got) == 2


def test_the_preview(plugin, song):
    samples = lambda: [m for m in plugin.told if m["t"] == "sample"]
    plugin.take({"t": "set", "id": "look", "value": "wave"})
    assert not samples() and "preview" not in plugin.panel()  # this TuneLink has no place for it
    plugin.take({"t": "hello", "v": 6, "settings": {}, "components": ""})
    assert len(samples()) == 1
    plugin.take({"t": "sample", "id": "x", "title": "Paper Boats", "file": song})
    item = plugin.panel()["preview"]
    assert "Paper Boats" in item["text"]
    with av.open(item["url"]) as video:
        stream = video.streams.video[0]
        assert float(stream.duration * stream.time_base) == pytest.approx(6, abs=0.1)
        assert next(video.decode(stream)).width == 640
    plugin.take({"t": "set", "id": "strength", "value": 80})
    assert len(samples()) == 1  # the same goes on while a slider is moved
    plugin.take({"t": "set", "id": "look", "value": "stars"})
    assert len(samples()) == 2
    for file in ("", song + "x"):  # no song here, or one that can't be read
        plugin.take({"t": "sample", "id": "", "title": "", "file": file})
        assert "made-up" in plugin.panel()["preview"]["text"] or file
        with av.open(plugin.panel()["preview"]["url"]) as video:
            assert next(video.decode(video=0)).height == 360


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
    with requests.get(plugin.shown()[0]["url"], stream=True) as answer:
        until(lambda: drawn)
        plugin.play(large=False)  # minimized, as the player doesn't go away
        time.sleep(0.1)
        n = len(drawn)
        until(lambda: not plugin.server.is_watched)
        assert len(drawn) == n
        with pytest.raises(requests.RequestException):
            for _ in answer.iter_content(1 << 20):
                pass
    assert len(plugin.shown()) == 1
    plugin.play()
    assert len(plugin.shown()) == 2 and plugin.shown()[0]["url"] != plugin.shown()[1]["url"]


def test_music_videos_goes_first_unless_the_person_wants_it_otherwise(plugin):
    plugin.play()
    url = plugin.shown()[0]["url"]

    def look_away():
        with requests.get(url, stream=True) as answer:
            next(answer.iter_content(1000))
        until(lambda: not plugin.server.is_watched)
        time.sleep(0.2)

    look_away()
    plugin.play(large=False)
    plugin.play()
    assert len(plugin.shown()) == 1
    plugin.take({"t": "set", "id": "always", "value": True})
    assert len(plugin.shown()) == 2
    look_away()
    assert len(plugin.shown()) == 3 and plugin.shown()[2]["url"] == url


def test_a_song_that_isnt_here_yet_or_is_broken(plugin, tmp_path):
    import threading

    got = []
    get = lambda: got.append(requests.get(plugin.shown()[-1]["url"], stream=True).status_code)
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
    assert not {"colours", "count", "mirror", "scale"} & plugin.panel().keys()
    assert plugin.told[-2]["settings"]["shape"] == "stars"
    plugin.take({"t": "set", "id": "shape", "value": "nonsense"})
    assert plugin.settings["shape"] == "stars"
