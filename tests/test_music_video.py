"""With a made-up video on this computer. YouTube itself isn't asked."""

import http.server
import math
import re
import sys
import threading
import time
from pathlib import Path

import av
import pytest
from PySide6.QtWidgets import QApplication
from test_music_mic import load

sys.path.append(str(Path(__file__).parents[1] / "music-video"))
main = load("music-video")
find, stream = sys.modules["find"], sys.modules["stream"]
SECONDS = 30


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


# --- playing ---------------------------------------------------------------------------


def make(path, what):
    """Four seconds between whole pictures, and each file with its index at the front, as YouTube's."""
    with av.open(
        str(path),
        "w",
        format="mp4",
        options={"movflags": "frag_keyframe+empty_moov+default_base_moof+global_sidx"},
    ) as out:
        if what == "video":
            s = out.add_stream("libx264", rate=10)
            s.codec_context.width, s.codec_context.height = 320, 180
            s.codec_context.pix_fmt, s.codec_context.gop_size = "yuv420p", 40
            s.codec_context.options = {"sc_threshold": "0", "bf": "0"}
            for n in range(SECONDS * 10):
                frame = av.VideoFrame(320, 180, "yuv420p")
                for p, value in zip(frame.planes, (n % 200 + 20, 90, 160), strict=True):
                    p.update(bytes([value]) * p.buffer_size)
                frame.pts = n
                out.mux(s.encode(frame))
        else:
            s = out.add_stream("aac", rate=44100)
            for n in range(SECONDS * 44100 // 1024):
                frame = av.AudioFrame("fltp", "mono", 1024)
                frame.planes[0].update(bytes(frame.planes[0].buffer_size))
                frame.sample_rate, frame.pts = 44100, n * 1024
                out.mux(s.encode(frame))
        out.mux(s.encode())


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    folder = tmp_path_factory.mktemp("web")
    make(folder / "video", "video")
    make(folder / "audio", "audio")

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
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
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


def until(condition, seconds=8):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it took too long"
        QApplication.processEvents()
        time.sleep(0.005)


class FakeYouTube:
    def __init__(self, web):
        self.web, self.found, self.asked, self.broken = web, True, [], False

    def videos(self, title, artists, ms):
        self.asked.append(title)
        return [find.Video(f"{title}-{n}", f"{title} {n}", "x") for n in "ab"] if self.found else []

    def place(self, video, height, stopped):
        if self.broken:
            return find.Place([self.web + "refused", self.web + "audio"], {}, SECONDS * 1000)
        return find.Place([self.web + "video", self.web + "audio"], {}, SECONDS * 1000)


def song(id="1", playing=True, **more):
    lines = [[1000, "first"], [3000, "second"], [20_000, "third"]]
    lyrics = {"timed": True, "source": "LRCLIB", "lines": lines}
    return {
        "t": "song", "id": id, "title": f"Song {id}", "artists": ["Rosa Vale"], "ms": 30_000,
        "playing": playing, "looking": False, "lyrics": lyrics,
    } | more  # fmt: skip


@pytest.fixture
def show(web, monkeypatch):
    told = []
    monkeypatch.setattr(main, "tell", lambda t, **m: told.append({"t": t, **m}))
    youtube = FakeYouTube(web)
    s = main.Show(lambda _: youtube)
    s.told, s.fake = told, youtube
    s.said = lambda t: [m for m in told if m["t"] == t]
    s.take({"t": "hello", "v": 4, "settings": {"shifts": {"Song 1-a": "?"}}, "components": ""})
    yield s
    if s.window:
        s.window.close()
        s.window.deleteLater()


def test_a_closed_window_asks_for_nothing(show):
    show.take(song())
    assert show.fake.asked == [] and show.said("pause") == []


def test_the_song_plays_until_its_video_starts(show):
    show.take(song())
    show.take({"t": "press", "id": "open"})
    screen = show.window.screen_
    assert show.fake.asked == ["Song 1"] or not show.said("pause")
    until(lambda: screen.position() > 300)
    assert show.said("pause") and show.state == "" and screen.playing
    show.take(song(playing=False))
    assert screen.playing
    show._hushed = -math.inf  # a while later
    show.take(song(playing=True))  # the person presses Play in TuneLink
    assert not screen.playing
    show.window.close()
    assert not screen.is_here


def test_seeking_lyrics_and_the_next_song(show):
    show.take(song())
    show.open()
    w, screen = show.window, show.window.screen_
    until(lambda: screen.position() > 100)
    screen.seek(21_000)
    # It begins where a whole picture is.
    until(lambda: screen._from == 20_000 and screen.position() > 20_200)
    until(lambda: w.lyrics._now == 2)
    w.lyrics.lines[0].pressed.emit(1000)  # the first line is sung only now
    assert w.lyrics._now == 0
    assert show.shift() == pytest.approx(19_300, abs=600)
    assert show.said("save")[-1]["settings"]["shifts"]["Song 1-a"] == show.shift()
    show.another()
    assert show.video.id == "Song 1-b" and show.shift() == 0
    until(lambda: screen.position() > 100)
    screen.seek(SECONDS * 1000)
    until(lambda: show.said("next"))
    show.take(song("2"))
    until(lambda: show.video and show.video.id == "Song 2-a" and screen.position() > 100)
    show.settings["go_on"] = False
    told = len(show.said("next"))
    screen.seek(SECONDS * 1000)
    until(lambda: screen.over)
    assert len(show.said("next")) == told
    show.toggle()
    until(lambda: not screen.over and screen.position() > 100)


def test_no_video_and_one_that_is_refused(show):
    show.fake.found = False
    show.take(song(lyrics=None))
    show.open()
    until(lambda: "no music video" in show.state)
    assert not show.said("pause")  # the song plays on
    assert "No lyrics" in show.window.lyrics._shown[1]
    show.fake.found = show.fake.broken = True
    show.take(song("2"))
    until(lambda: "hand out" in show.state)
    assert not show.said("pause")
    show.fake.broken = False
    show.toggle()  # Play tries again
    until(lambda: show.window.screen_.position() > 100)
    show.fake.found, told = False, len(show.said("pause"))
    show.take(song("3"))
    until(lambda: "no music video" in show.state)
    assert len(show.said("pause")) == told  # stopping the old video doesn't stop the new song


def test_closing_does_not_wait_for_the_internet(web):
    screen = main.Screen()
    screen.play(find.Place([web + "video", web + "audio"], {}, SECONDS * 1000))
    began = time.monotonic()
    screen.clear()
    assert time.monotonic() - began < 0.5
