import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QPointF
from PySide6.QtWidgets import QApplication
from test_music_mic import load

sys.path.append(str(Path(__file__).parents[1] / "world-radio"))
radio = load("world-radio")
atlas, directory = sys.modules["atlas"], sys.modules["directory"]

RAW = {
    "stationuuid": "a-1", "name": " Radio  <b>One</b>", "url_resolved": "https://radio.example.com/live",
    "countrycode": "fr", "state": "Paris", "geo_lat": 48.85, "geo_long": 2.35, "tags": "news,,talk",
    "language": "french", "bitrate": 128,
}  # fmt: skip


@pytest.fixture(scope="module")
def zones():
    return atlas.Zones()


@pytest.mark.parametrize(
    "x, y, name, clock",
    [(2.35, 48.85, "Europe/Paris", "14:00"), (77.2, 28.6, "Asia/Kolkata", "17:30"),
     (-118.2, 34.0, "America/Los_Angeles", "05:00"), (-0.12, 51.5, "Europe/London", "13:00"),
     (180, -17.8, None, None), (-180, 90, None, None), (0, -90, None, None)],
)  # fmt: skip
def test_the_time_there(zones, x, y, name, clock):
    there = zones.now(x, y, datetime(2026, 7, 1, 12, tzinfo=UTC))  # summer time counts
    if name:
        assert zones.name(x, y) == name and there.strftime("%H:%M") == clock


def test_every_zone_has_rules(zones):
    for name in zones._names:
        zones._zone(name)


def test_there_and_back_on_the_map():
    for x, y in ((0, 0), (-180, 60), (179, -60)):
        assert atlas.to_degrees(*atlas.to_map(x, y)) == pytest.approx((x, y))
    assert atlas.distance_km(2.35, 48.85, -0.12, 51.5) == pytest.approx(343, abs=5)


def test_what_a_station_says_is_checked():
    s = directory.station(RAW)
    assert (s.name, s.code, s.x, s.about) == (
        "Radio <b>One</b>",
        "FR",
        2.35,
        "news, talk · french · 128 kbit/s",
    )
    for bad in (
        {"geo_lat": 95},
        {"geo_long": "2"},
        {"geo_lat": None},
        {"geo_lat": True},
        {"geo_lat": 0, "geo_long": 0},
    ):
        assert directory.station(RAW | bad).x is None
    for bad in (
        {"name": ""},
        {"stationuuid": 5},
        {"url_resolved": "file:///C:/x"},
        {"url_resolved": 7},
    ):
        assert directory.station(RAW | bad) is None
    assert directory.station([]) is None
    assert len(directory.stations([RAW, RAW | {"stationuuid": "b"}, 5])) == 1


@pytest.mark.parametrize(
    "url, good",
    [("http://1.1.1.1:8000/live", True), ("https://a.example.org/x", True), ("http://192.168.1.1/x", False),
     ("http://localhost/x", False), ("http://router.local/x", False), ("http://[::1]/", False),
     ("rtsp://a.example.org/", False), ("http://me:pw@a.example.org/", False), ("http://a.b:99999/", False)],
)  # fmt: skip
def test_only_addresses_on_the_internet(url, good):
    assert directory.is_public(url) is good


def test_a_part_that_is_known_is_not_asked_again():
    app = QCoreApplication.instance() or QApplication([])
    assert app
    d = directory.Directory()
    d._areas = [(2, 48, 500, time.monotonic(), True), (100, 0, 500, time.monotonic(), False)]
    assert d.knows(2, 48, 100) and d.knows(4, 48, 200) and not d.knows(2, 48, 900)
    assert d.knows(100, 0, 480)
    assert not d.knows(100, 0, 100)  # nearer, there may be more than the most popular ones
    d._areas = [(2, 48, 500, time.monotonic() - directory.KEEP - 1, True)]
    assert not d.knows(2, 48, 100)


class FakeDirectory:
    def __init__(self):
        self.asked = []

    def __getattr__(self, name):
        return lambda *a: self.asked.append((name, a))


@pytest.fixture
def it(monkeypatch):
    app = QCoreApplication.instance() or QApplication([])
    told = []
    monkeypatch.setattr(radio, "tell", lambda t, **m: told.append({"t": t, **m}))
    made = radio.Radio(FakeDirectory())
    made.told, made.app = told, app
    monkeypatch.setattr(made.tuner._player, "setSource", lambda url: None)
    monkeypatch.setattr(made.tuner._player, "play", lambda: None)
    made.take({"t": "hello", "v": 3, "settings": {"lately": [{"id": 1}, 5], "volume": "loud"}})
    yield made
    if made.window:
        made.window.close()
    made.clock.stop()


def test_nothing_is_asked_before_the_map_is_opened(it):
    assert it.directory.asked == [] and it.window is None
    it.take({"t": "press", "id": "open"})
    assert [a[0] for a in it.directory.asked] == ["countries"]


def test_stations_are_only_asked_for_once_it_is_near(it):
    it.open()
    m = it.window.map
    it.directory.asked.clear()
    m.counts = {"FR": 5}
    it.look()
    assert "around" not in [a[0] for a in it.directory.asked]
    m.go(2, 48, 5)
    m.zoom(1.1)
    assert "around" not in [a[0] for a in it.directory.asked]  # it still moves
    it.look()
    name, (x, y, km, *_) = it.directory.asked[-1]
    assert name == "around" and (x, y) == pytest.approx((2, 48)) and 100 < km < 500


def test_the_map_groups_what_would_touch_and_finds_what_is_pressed(it):
    it.open()
    m = it.window.map
    m.resize(800, 600)
    m.go(2, 48, 10)
    near = [
        directory.Station(str(i), "x", "https://a.b/", "FR", "", 2 + i / 100, 48, "")
        for i in range(5)
    ]
    far = directory.Station("far", "x", "https://a.b/", "FR", "", 4, 49, "")
    m.stations = {s.id: s for s in [*near, far]}
    assert sorted(len(g) for *_, g in m._groups()) == [1, 5]
    m.grab()
    assert len(m._spot(QPointF(m.width() / 2, m.height() / 2))) == 5
    m.zoom(100)
    assert len(m._groups()) == 6


def test_playing_pauses_tunelink_and_a_song_stops_the_radio(it):
    s = directory.station(RAW)
    it.play(s)
    assert {"t": "pause"} in it.told
    assert [m["on"] for m in it.told if m["t"] == "sound"][-1] is True
    assert it.directory.asked[-1] == ("count_click", (s,))
    it.tuner._sounds(100)
    assert it.tuner.state == "playing" and it.told[-1]["text"] == "Radio: Radio <b>One</b>"
    loud = b"\x00\x10" * 480
    it.give(b"S", loud)
    it.tick()
    assert it.tuner.state == "playing"  # the end of the song that was still playing
    it._began -= 5
    it._music -= 5
    it.tick()
    it.give(b"S", bytes(960))
    it.tick()
    assert it.tuner.state == "playing"
    it.give(b"S", loud)
    it.tick()
    assert [m["on"] for m in it.told if m["t"] == "sound"][-1] is False
    assert it.tuner.state == "" and it.told[-1] == {"t": "badge", "text": ""}


def test_what_is_kept_comes_back(it):
    s = directory.station(RAW)
    it.play(s)
    kept = json.loads(json.dumps(next(m for m in reversed(it.told) if m["t"] == "save")))[
        "settings"
    ]
    it.stop()
    it.take({"t": "hello", "v": 1, "settings": kept})
    assert it.settings["lately"] == [s]
    kept["lately"][0]["url"] = "http://192.168.0.1/reboot"
    it.take({"t": "hello", "v": 1, "settings": kept})
    assert it.settings["lately"] == []


def test_the_time_of_a_station_without_a_place(it):
    it.tuner.station = directory.station(
        RAW | {"geo_lat": None, "countrycode": "US", "state": "California"}
    )
    assert it.time_there()[1].endswith("in Los Angeles")
    it.tuner.station = directory.station(RAW | {"geo_lat": None, "countrycode": "ZZ"})
    assert it.time_there() == ("", "")


def test_a_station_that_does_not_answer_says_so(it):
    it.play(directory.station(RAW))
    it.tuner._late.timeout.emit()
    assert "doesn't answer" in it.status() and it.told[-1] == {"t": "badge", "text": ""}


def playing(it, tmp_path):
    finder = tmp_path / "plugin.json"
    finder.write_text("{}")
    it._finder = finder
    it.tick()
    it.play(directory.station(RAW))
    it.tuner._sounds(100)
    it.told.clear()


def sent(it, kind):
    return [m for m in it.told if m["t"] == kind]


def test_without_the_song_finder_there_is_no_button(it, tmp_path):
    it._finder = tmp_path / "gone"
    it.tick()
    it.open()
    it.play(directory.station(RAW))
    it.tuner._sounds(100)
    assert it.window.ask.isHidden()
    it.name_song()
    assert not sent(it, "ask")


def test_one_press_names_the_song_and_saves_it(it, tmp_path):
    playing(it, tmp_path)
    it.tick()
    assert not sent(it, "ask")  # never by itself
    it.take({"t": "press", "id": "name"})
    it.take({"t": "press", "id": "name"})
    assert sent(it, "ask") == [{"t": "ask", "plugin": "song-finder", "data": {"from": "pc"}}]
    song = {"title": "A song", "artist": "Somebody"}
    it.take({"t": "answer", "by": "song-finder", "data": {"song": song, "why": ""}})
    assert sent(it, "keep") == [{"t": "keep", **song}]
    it.take({"t": "kept", **song, "ok": True, "why": ""})
    assert "was saved" in it.note and not it.asking


def test_a_song_that_cannot_be_saved_can_be_searched(it, tmp_path):
    playing(it, tmp_path)
    it.name_song()
    song = {"title": "A song", "artist": "Somebody"}
    it.take({"t": "answer", "by": "song-finder", "data": {"song": song, "why": ""}})
    it.take({"t": "kept", **song, "ok": False, "why": "not found"})
    assert [i["id"] for i in sent(it, "panel")[-1]["items"]].count("find") == 1
    it.take({"t": "press", "id": "find"})
    assert it.told[-1] == {"t": "search", "text": "Somebody A song"}


def test_a_refusal_says_what_to_do(it, tmp_path):
    playing(it, tmp_path)
    it.name_song()
    it.take({"t": "answer", "by": "song-finder", "refused": "not allowed"})
    assert "Allow World radio" in it.note and not it.asking
