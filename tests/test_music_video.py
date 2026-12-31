"""With a made-up video on this computer. YouTube itself isn't asked."""

import http.server
import math
import random
import re
import sys
import threading
import time
import wave
from array import array
from pathlib import Path
from typing import ClassVar

import pytest
import requests
from test_music_mic import load

sys.path.append(str(Path(__file__).parents[1] / "music-video"))
main = load("music-video")
find, stream, match = (sys.modules[n] for n in ("find", "stream", "match"))
RATE = 8000


def result(title, artist="Rosa Vale", kind=find.OFFICIAL, id="v", seconds=200):
    return {
        "title": title, "artists": [{"name": artist, "id": None}], "videoType": kind, "videoId": id,
        "duration_seconds": seconds,
    }  # fmt: skip


@pytest.mark.parametrize(
    "title, artists, good",
    [
        ("Paper Boats", ["Rosa Vale"], ("Paper Boats", ["Rosa Vale"])),
        ("Paper Boats (feat. Kit) [Remastered]", ["Rosa Vale - Topic"], ("Paper Boats", ["Rosa Vale"])),
        ("Rosa Vale - Paper Boats (Official Audio)", ["RosaValeVEVO"],
         ("Paper Boats", ["Rosa Vale", "RosaVale"])),
        ("Rosa Vale - Paper Boats", ["Rosa Vale"], ("Paper Boats", ["Rosa Vale"])),
        ("Paper Boats - Remastered 2011", ["Rosa Vale"], ("Paper Boats", ["Rosa Vale"])),
        ("(I)", [], ("(I)", [])),
    ],
)  # fmt: skip
def test_the_name_of_a_song(title, artists, good):
    assert find.names(title, artists) == good


def test_only_real_videos_of_the_same_song():
    results = [
        result("Paper Boats", kind="MUSIC_VIDEO_TYPE_UGC", id="fan"),
        result("Paper Boats", kind="MUSIC_VIDEO_TYPE_ATV", id="cover picture"),
        result("Paper Boats (Official Audio)", id="audio"),
        result("Paper Boats (Lyric Video)", id="lyrics"),
        result("Paper Boats (Live at Home)", id="live"),
        result("Paper Boats", id="plain"),
        result("Rosa Vale - Paper Boats (Official Video)", "RosaValeVEVO", id="official"),
        result("Paper Boats", "Somebody Else", id="other artist"),
        result("Paper Boatswain", id="other song"),
        result("Paper Boats", id="short", seconds=30),
        result("Paper Boats", id=None),
        "nonsense",
    ]
    found = find.choose(results, "Paper Boats", ["Rosa Vale"], 200_000)
    assert [v.id for v in found] == ["official", "plain", "live"]
    assert find.choose(results, "Paper Planes", ["Rosa Vale"], None) == []
    # What is in the song's own name isn't held against the video.
    live = find.choose([result("Audio", id="a")], "Audio", ["Rosa Vale"], None)
    assert [v.id for v in live] == ["a"]


@pytest.mark.parametrize(
    "said, words",
    [("ERROR: Requested format is not available", "can be played"), ("Video unavailable", "here"),
     ("Sign in to confirm you're not a bot", "an hour"), ("Sign in to confirm your age", "signed in"),
     ("HTTP Error 500", "try again")],
)  # fmt: skip
def test_why_there_is_no_video(said, words):
    assert words in find.why(said)


# --- where the song is in the video ------------------------------------------------------


def tune(seconds, seed):
    """Notes in a beat that is the same for all, with bars that come again."""
    r = random.Random(seed)
    sound = [0.0] * (seconds * RATE)
    note = [math.exp(-i / 500) * math.sin(6.283 * 220 * i / RATE) for i in range(1600)]
    n = 0
    while (t := n * 0.25) < seconds - 1:
        if n % 64 == 0 and (n == 0 or r.random() < 0.6):
            bar = [r.random() < 0.55 for _ in range(16)]
        if bar[n % 16] or r.random() < 0.12:
            loud, first = r.uniform(0.2, 0.7), int(t * RATE)
            for i, v in enumerate(note):
                sound[first + i] += loud * v
        n += 1
    return sound


def hiss(seconds, seed=3):
    r = random.Random(seed)
    return [r.gauss(0, 0.1) for _ in range(int(seconds * RATE))]


def write(path, sound, loud=1.0):
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(array("h", [int(max(-3, min(3, loud * v)) * 9000) for v in sound]).tobytes())
    return path


SONG = tune(80, 1)


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    f = tmp_path_factory.mktemp("web")
    write(f / "song", SONG)
    write(f / "other", tune(80, 2))
    write(f / "intro", hiss(7.4) + SONG, 0.6)
    (f / "picture").write_bytes(random.Random(1).randbytes(3 * stream.PIECE + 1000))
    return f


@pytest.mark.parametrize(
    "video, places",
    [
        (hiss(7.4) + SONG, [[0, 7400]]),
        (SONG[5 * RATE :], [[0, -5000]]),
        (SONG[: 50 * RATE] + hiss(9) + SONG[50 * RATE :], [[0, 0], [50_000, 9000]]),
        (SONG[: 40 * RATE] + SONG[56 * RATE :], [[0, 0], [56_000, -16_000]]),
        (SONG[: 40 * RATE], [[0, 0]]),  # it ends before the song
        (tune(80, 2), None),
        (SONG[:RATE], None),
    ],
)
def test_where_the_song_is_in_the_video(folder, tmp_path, video, places):
    never = lambda: False
    ours = match.loudness(str(folder / "song"), never)
    found = match.match(ours, match.loudness(str(write(tmp_path / "v", video, 0.6)), never))
    if places is None:
        assert found is None
        return
    assert len(found) == len(places)
    for (at, shift), (want_at, want_shift) in zip(found, places, strict=True):
        assert abs(at - want_at) <= 1000 and abs(shift - want_shift) <= 40


# --- the whole ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def web(folder):
    class Server(http.server.BaseHTTPRequestHandler):
        asked: ClassVar = []

        def do_GET(self):
            self.asked.append((self.path[1:], self.headers["Range"]))
            if self.path == "/refused":
                self.send_error(403)
                return
            data = (folder / self.path[1:]).read_bytes()
            first, last = map(
                int, re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups()
            )
            part = data[first : last + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {first}-{first + len(part) - 1}/{len(data)}")
            self.send_header("Content-Length", str(len(part)))
            self.end_headers()
            self.wfile.write(part)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.asked = Server.asked
    server.url = f"http://127.0.0.1:{server.server_port}/"
    yield server
    server.shutdown()


def until(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.01)


class FakeYouTube:
    """`sounds` are the videos of each song, by the sound they have."""

    def __init__(self, web):
        self.web, self.sounds, self.asked, self.picture, self.busy = (
            web,
            ["intro"],
            [],
            "picture",
            0,
        )

    def videos(self, title, artists, ms):
        self.asked.append(title)
        return [find.Video(s, f"{title} {s}", "x") for s in self.sounds]

    def place(self, video, height, stopped):
        self.asked.append(video.id)
        if self.busy:
            raise find.Busy(find.BUSY)
        return find.Place(self.web.url + self.picture, self.web.url + video.id, {})


@pytest.fixture
def show(web, folder, monkeypatch):
    told = []
    monkeypatch.setattr(main, "tell", lambda t, **m: told.append({"t": t, **m}))
    monkeypatch.setattr(main, "REST", 0.05)
    youtube = FakeYouTube(web)
    s = main.Show(lambda _: youtube)
    s.fake = youtube
    s.covers = lambda: [m for m in told if m["t"] == "cover" and "url" in m]
    s.last = lambda: [m for m in told if m["t"] == "cover"][-1:]
    s.song = {"id": ""}
    s.play = lambda id="1", **more: s.take({
        "t": "song", "id": id, "title": f"Song {id}", "artists": ["Rosa"], "ms": 80_000,
        "playing": True, "file": str(folder / "song"), "large": True,
    } | more)  # fmt: skip
    s.take({"t": "hello", "v": 5, "settings": {"volume": 80}, "components": ""})
    yield s
    with s._lock:
        s.end()


def test_nothing_is_asked_while_the_large_cover_is_closed(show):
    show.play(large=False)
    time.sleep(0.2)
    assert show.fake.asked == []
    show.play()
    until(show.covers)
    [cover] = show.covers()
    assert cover["song"] == "1" and abs(cover["shifts"][0][1] - 7400) <= 40
    show.play(large=False)
    show.play()  # back again
    time.sleep(0.2)
    assert show.fake.asked == ["Song 1", "intro"] and len(show.covers()) == 1


def test_skipped_songs_are_not_looked_up(show):
    for id in "123":
        show.play(id)
    until(show.covers)
    assert show.fake.asked == ["Song 3", "intro"] and show.covers()[0]["song"] == "3"


def test_the_video_with_the_songs_own_recording_is_taken(show):
    show.fake.sounds = ["other", "intro"]
    show.play()
    until(show.covers)
    assert show.known["1"].at == 1 and "intro" in show.state
    show.take({"t": "press", "id": "other"})  # the person wants the first one all the same
    assert show.last() == [{"t": "cover"}]
    until(lambda: len(show.covers()) == 2)
    assert show.known["1"].at == 0 and show.covers()[1]["shifts"] == [[0, 0]]


def test_the_cover_stays_without_a_video(show):
    show.fake.sounds = []
    show.play()
    until(lambda: "no music video" in show.state)
    show.fake.sounds, show.fake.picture = ["intro"], "refused"
    show.play("2")
    until(lambda: "hand out" in show.state)
    assert show.covers() == []


def test_youtube_is_left_alone_once_it_wants_that(show):
    show.fake.busy, show.fake.sounds = 1, ["other", "intro"]
    show.play()
    until(lambda: show.state == find.BUSY)
    assert show.fake.asked == ["Song 1", "other"]
    show.play("2")
    until(lambda: show.state == find.BUSY)
    assert show.fake.asked == ["Song 1", "other"] and show.covers() == []


def test_the_player_gets_the_video_piece_by_piece(show, web, folder):
    show.play()
    until(show.covers)
    url, whole = show.covers()[0]["url"], (folder / "picture").read_bytes()
    pieces = lambda: {r for p, r in web.asked if p == "picture"}
    web.asked.clear()
    part = requests.get(url, headers={"Range": f"bytes={stream.PIECE - 5}-{stream.PIECE + 4}"})
    assert part.status_code == 206 and part.content == whole[stream.PIECE - 5 : stream.PIECE + 5]
    assert len(pieces()) == 1  # the first one was here already
    assert requests.get(url).content == whole
    assert requests.get(url + "x").status_code == 404
    assert requests.get(url, headers={"Range": "bytes=99999999-"}).status_code == 416
    show.play("2")
    assert requests.get(url).status_code == 404
