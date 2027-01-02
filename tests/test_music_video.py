"""With a made-up video on this computer. YouTube itself isn't asked."""

import http.server
import json
import math
import os
import random
import re
import sys
import threading
import time
import wave
from array import array
from fractions import Fraction
from pathlib import Path
from typing import ClassVar

import av
import pytest
import requests
import yt_dlp
from test_music_mic import load

sys.path.append(str(Path(__file__).parents[1] / "music-video"))
main = load("music-video")
find, stream, match = (sys.modules[n] for n in ("find", "stream", "match"))
RATE = 8000


def result(title, channel="Rosa Vale", id="v", seconds=200, verified=None, **more):
    return {
        "id": id, "title": title, "channel": channel, "channel_is_verified": verified,
        "duration": seconds, "live_status": None,
    } | more  # fmt: skip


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
        result("Paper Boats", "Rosa Vale - Topic", "cover picture"),
        result("Rosa Vale - Paper Boats (Official Music Video)", "Some Fan", "copy"),
        result("Rosa Vale - Paper Boats", "Some Fan", "fan"),
        result("Rosa Vale - Paper Boats (Official Audio)", id="audio"),
        result("Rosa Vale - Paper Boats (Official Lyric Video)", id="lyrics"),
        result("Paper Boats [Visualizer]", id="visualizer"),
        result("Paper Boats Official Video REACTION Rosa Vale", "Watcher", "reaction"),
        result("Paper Boats (Live at Home)", id="live"),
        result("Paper Boats", id="plain"),
        result("Rosa Vale - Paper Boats (Official Video)", "Big Label", "label", verified=True),
        result("Rosa Vale - Paper Boats (Official Video)", "RosaValeVEVO", "official"),
        result("Paper Boats (Official Video)", "Somebody Else", "other artist"),
        result("Paper Boatswain (Official Video)", id="other song"),
        result("Paper Boats (Official Video)", id="short", seconds=30),
        result("Paper Boats (Official Video)", id="hour", seconds=3600),
        result("Paper Boats (Official Video)", id=None),
        "nonsense",
        None,
    ]
    found = find.choose(results, "Paper Boats", ["Rosa Vale"], 200_000)
    assert [v.id for v in found] == ["official", "label", "copy", "plain", "live"]
    assert find.choose(results, "Paper Planes", ["Rosa Vale"], None) == []
    # What is in the song's own name isn't held against the video.
    own = find.choose([result("Audio", id="a")], "Audio", ["Rosa Vale"], None)
    assert [v.id for v in own] == ["a"]


@pytest.mark.parametrize(
    "channel, artist, theirs",
    [("RosaValeVEVO", "Rosa Vale", True), ("Rosa Vale", "Rosa Vale", True), ("Weeknd", "The Weeknd", True),
     ("ROSA VALE Official", "Rosa Vale", True), ("Queen Official", "Queen", True), ("AC/DC", "AC/DC", True),
     ("Rosa Valentine", "Rosa Vale", False), ("Vale", "Rosa Vale", False), ("Music", "", False)],
)  # fmt: skip
def test_whose_channel_it_is(channel, artist, theirs):
    assert find.is_of(channel, artist) is theirs


def picture(*lights):
    """A small JPEG with stripes this light."""
    frame = av.VideoFrame(120, 90, "yuvj420p")
    for n, plane in enumerate(frame.planes):
        rows = [
            lights[y * len(lights) // plane.height] if n == 0 else 128 for y in range(plane.height)
        ]
        plane.update(b"".join(bytes([v]) * plane.line_size for v in rows))
    made = av.CodecContext.create("mjpeg", "w")
    made.width, made.height, made.pix_fmt, made.time_base = 120, 90, "yuvj420p", Fraction(1, 25)
    return b"".join(bytes(p) for p in [*made.encode(frame), *made.encode()])


def test_a_still_picture_is_no_video(monkeypatch):
    moments = {
        "still": [picture(50, 200), picture(50, 201), picture(51, 200)],
        "moves": [picture(50, 200), picture(120, 30), picture(50, 200)],
        "broken": [b"", b"", b""],
    }

    class Answer:
        def __init__(self, url, timeout):
            id, name = url.split("/")[-2:]
            self.content = moments[id][int(name[0]) - 1]

        def raise_for_status(self):
            pass

    monkeypatch.setattr(find.requests, "get", Answer)
    youtube = find.YouTube()
    still = {id: youtube.is_still(find.Video(id, "", "")) for id in moments}
    assert still == {"still": True, "moves": False, "broken": False}


def test_youtube_itself_is_searched(monkeypatch):
    asked = []

    class Ydl(yt_dlp.YoutubeDL):
        def __init__(self, options):
            assert options["extract_flat"] and not options.get("cookiefile")
            self.params = options

        def extract_info(self, what, download):
            asked.append(what)
            return {"entries": iter([
                result("Rosa Vale - Paper Boats (Official Video)", "RosaValeVEVO", "still"),
                result("Rosa Vale - Paper Boats (Official Video)", id="moves"),
            ])}  # fmt: skip

    monkeypatch.setattr("yt_dlp.YoutubeDL", Ydl)
    monkeypatch.setattr(find.YouTube, "is_still", lambda _, v: v.id == "still")
    found = find.YouTube().videos("Paper Boats [Remastered]", ["Rosa Vale - Topic"], 200_000)
    assert asked == ["ytsearch15:Rosa Vale Paper Boats official music video"]
    assert [v.id for v in found] == ["moves"]


@pytest.mark.parametrize(
    "said, words",
    [("ERROR: Requested format is not available", "can be played"), ("Video unavailable", "here"),
     ("Sign in to confirm you're not a bot", "a break"), ("Sign in to confirm your age", "signed in"),
     ("HTTP Error 500", "try again")],
)  # fmt: skip
def test_why_there_is_no_video(said, words):
    assert words in find.why(said)


def test_youtubes_own_words_are_shown():
    said = "ERROR: [youtube] abcdefghijk: Not in your country. See https://x.y/z for more\nTrace"
    assert find.plainly(said) == "YouTube's answer: Not in your country. See … for more"


def real(monkeypatch, answer):
    """yt-dlp itself, with only YouTube's answer made up."""

    def extract(self, url):
        if isinstance(answer, str):
            self.report_warning("[youtube] n challenge solving failed")
            raise yt_dlp.utils.ExtractorError(answer, expected=True)
        return answer

    monkeypatch.setattr(yt_dlp.extractor.youtube.YoutubeIE, "_real_extract", extract)
    video = find.Video("abcdefghijk", "Paper Boats", "Rosa Vale")
    return find.YouTube().place(video, 1080, threading.Event())


@pytest.mark.parametrize(
    "said, kind, words",
    [("Sign in to confirm your age. This video may be inappropriate", find.Trouble, "signed in"),
     ("Sign in to confirm you’re not a bot", find.Busy, "a break"),
     ("Something new", find.Trouble, "try again")],
)  # fmt: skip
def test_yt_dlps_errors_are_not_lost(monkeypatch, said, kind, words):
    with pytest.raises(find.Trouble) as e:
        real(monkeypatch, said)
    assert type(e.value) is kind and words in str(e.value)
    assert said[:12] in e.value.detail and "n challenge" in e.value.detail


def test_a_refusal_in_a_warning_counts(monkeypatch):
    """yt-dlp goes on after it, and its last words then say nothing of it."""

    def extract(self, url):
        self.report_warning("Unable to download webpage: HTTP Error 429: Too Many Requests")
        raise yt_dlp.utils.ExtractorError("Failed to extract any player response")

    monkeypatch.setattr(yt_dlp.extractor.youtube.YoutubeIE, "_real_extract", extract)
    with pytest.raises(find.Busy) as e:
        find.YouTube().place(find.Video("abcdefghijk", "", ""), 1080, threading.Event())
    assert "429" in e.value.detail and "please report" not in e.value.detail


def test_one_question_costs_little(monkeypatch):
    asked = []

    def send(self, request):
        asked.append(request.url)
        raise yt_dlp.networking.exceptions.TransportError("made up")

    monkeypatch.setattr(yt_dlp.networking.RequestDirector, "send", send)
    y = find.YouTube()
    with pytest.raises(find.Trouble):
        y.videos("Paper Boats", ["Rosa Vale"], None)
    assert len(asked) <= 2
    asked.clear()
    with pytest.raises(find.Trouble):
        y.place(find.Video("abcdefghijk", "", ""), 1080, threading.Event())
    assert len(asked) <= 5


def test_what_yt_dlp_really_gives(monkeypatch):
    plain = {"ext": "mp4", "fps": None, "tbr": None, "available_at": None}
    formats = [
        {"format_id": "sb0", "url": "https://x/sb", "protocol": "mhtml", "ext": "mhtml", "height": 45},
        plain | {"format_id": "233", "url": "https://x/a", "protocol": "m3u8_native", "vcodec": "none"},
        plain | {"format_id": "270", "url": "https://x/v", "protocol": "m3u8_native", "vcodec": "avc1.64",
                 "acodec": "none", "height": 1080, "width": 1920},
        plain | {"format_id": "18", "url": "https://x/18", "vcodec": "avc1.42", "acodec": "mp4a.40.2",
                 "height": 360, "width": None},
    ]  # fmt: skip
    place = real(monkeypatch, {"id": "abcdefghijk", "title": "x", "formats": formats})
    assert [(f.url, f.in_parts) for f in place.pictures] == [
        ("https://x/v", True),
        ("https://x/18", False),
    ]
    assert [f.url for f in place.sounds] == ["https://x/a", "https://x/18"]
    assert "User-Agent" in place.pictures[0].headers
    with pytest.raises(find.Trouble, match="can be played"):
        real(monkeypatch, {"id": "abcdefghijk", "title": "x", "formats": formats[:1]})


def fmt(id, way, lines=None, picture="none", sound="none", **more):
    return {"url": id, "protocol": way, "height": lines, "vcodec": picture, "acodec": sound} | more


def test_both_ways_of_youtube_are_taken():
    https = [
        fmt("small", "https", 360, "avc1.4d", "mp4a.40.2"), fmt("vp9", "https", 1080, "vp9"),
        fmt("avc", "https", 1080, "avc1.64"), fmt("4k", "https", 2160, "vp9"),
        fmt("low", "https", None, sound="opus", tbr=50), fmt("high", "https", None, sound="opus", tbr=130),
        fmt("locked", "https", 1080, "avc1.64", has_drm=True), fmt("board", "mhtml", 90),
    ]  # fmt: skip
    parts = [
        fmt("list", "m3u8_native", 1080, "avc1.64"), fmt("list low", "m3u8_native", 720, "avc1.4d"),
        fmt("heard", "m3u8_native", sound=None),
    ]  # fmt: skip
    names = lambda place: ([f.url for f in place.pictures], [f.url for f in place.sounds])
    assert names(find.pick(https, 1080)) == (["avc"], ["low", "high"])
    assert names(find.pick(parts, 1080)) == (["list"], ["heard"])
    assert names(find.pick(https + parts, 720)) == (["list low", "small"], ["low", "high"])
    assert names(find.pick([], 1080)) == ([], [])
    place = find.pick(https + parts, 1080)
    assert [(f.url, f.in_parts) for f in place.pictures] == [("avc", False), ("list", True)]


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
            if not self.headers["Range"]:
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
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
            ["picture"],
            0,
        )
        self.sound = ""

    def videos(self, title, artists, ms):
        self.asked.append(title)
        return [find.Video(s, f"{title} {s}", "x") for s in self.sounds]

    def place(self, video, height, stopped):
        self.asked.append(video.id)
        if self.busy:
            raise find.Busy(find.BUSY)
        pictures = [find.File(self.web.url + p, {}, p.endswith("m3u8")) for p in self.picture]
        sound = video.id + self.sound
        return find.Place(pictures, [find.File(self.web.url + sound, {}, bool(self.sound))])


@pytest.fixture
def show(web, folder, monkeypatch, tmp_path):
    told = []
    monkeypatch.setattr(main, "tell", lambda t, **m: told.append({"t": t, **m}))
    monkeypatch.setattr(main, "REST", 0.05)
    monkeypatch.setattr(main, "KNOWN_REST", 0.01)
    youtube = FakeYouTube(web)
    s = main.Show(lambda _: youtube, tmp_path / "saved", tmp_path / "downloads")
    s.told = told
    s.fake = youtube
    s.covers = lambda: [m for m in told if m["t"] == "cover" and "url" in m]
    s.saved = lambda: [m["settings"] for m in told if m["t"] == "save"][-1]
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


def test_only_one_video_is_asked_for_until_the_person_wants_another(show):
    show.fake.sounds = ["other", "intro"]
    show.play()
    until(show.covers)
    assert show.fake.asked == ["Song 1", "other"] and show.covers()[0]["shifts"] == [[0, 0]]
    show.take({"t": "press", "id": "other"})
    assert show.last() == [{"t": "cover"}]
    until(lambda: len(show.covers()) == 2)
    assert show.known["1"].at == 1 and show.covers()[1]["shifts"] != [[0, 0]]


def test_what_was_found_is_remembered(show):
    show.play()
    until(show.covers)
    show.fake.sounds = []
    show.play("2")
    until(lambda: "No music video" in show.state)
    show.take({"t": "hello", "v": 5, "settings": show.saved(), "components": ""})
    show.known["1"].place = None
    show.fake.asked.clear()
    show.play("1")
    until(lambda: len(show.covers()) == 2)
    show.play("2")
    until(lambda: "No music video" in show.state)
    assert show.fake.asked == ["intro"]  # its address, but no search
    for odd in ({"seen": 1}, {"seen": {"a": 1, "b": [1, [[1]]]}, "quiet_until": "x"}):
        show.remember(odd)
    assert set(show.known) == {"1", "2"}


def test_much_is_not_kept(show):
    for n in range(300):
        videos = [find.Video("v" * 11, "t" * 200, "a" * 99)] * 5
        show.known[str(n)] = main.Found(videos, asked=1.0)
    show.save()
    assert len(repr(show.saved())) < 50_000 and "299" in show.saved()["seen"]


def test_the_cover_stays_without_a_video(show):
    show.fake.sounds = []
    show.play()
    until(lambda: "No music video" in show.state)
    show.fake.sounds, show.fake.picture = ["intro"], ["refused"]
    show.play("2")
    until(lambda: "HTTP 403" in show.state)
    assert show.covers() == []


def test_the_next_video_is_tried_if_youtube_refuses_one(show, monkeypatch):
    show.fake.sounds, place = ["intro", "other", "third"], show.fake.place

    def refuse(video, *more):
        if video.id == "intro":
            raise find.Trouble("only for grown-ups")
        return place(video, *more)

    show.fake.place = refuse
    show.play()
    until(show.covers)
    assert show.known["1"].at == 1


def test_a_bug_says_where_it_is_and_can_be_copied(show, monkeypatch):
    copied = []
    monkeypatch.setattr(main, "CLIP", "clip")
    monkeypatch.setattr(main, "copy", lambda text: copied.append(text) or True)
    show.fake.place = lambda *_: None.get("https://a.b")
    show.play()
    until(lambda: "loaded" in show.state)
    assert "no attribute 'get' (in main.py:" in show.state and show.failed
    show.take({"t": "press", "id": "copy"})
    assert copied == [f"Music videos {main.VERSION}: {show.state}"]


def test_youtube_is_left_alone_once_it_wants_that(show):
    show.fake.busy, show.fake.sounds = 1, ["other", "intro"]
    show.play()
    until(lambda: find.BUSY in show.state)
    assert show.fake.asked == ["Song 1", "other"] and re.search(r"until \d\d:\d\d", show.state)
    show.play("2")
    until(lambda: find.BUSY in show.state)
    assert show.fake.asked == ["Song 1", "other"] and show.covers() == []
    show._quiet_until = 0
    show.take({"t": "hello", "v": 5, "settings": show.saved(), "components": ""})
    assert show._quiet_until > time.time() + 3000  # a restart doesn't end it
    show.fake.busy = 0
    show.take({"t": "press", "id": "again"})
    until(show.covers)


def test_a_refused_file_makes_a_break_too(show, web, monkeypatch):
    def refuse(*_):
        raise stream.TooMany("HTTP 429")

    monkeypatch.setattr(main, "Pieces", refuse)
    show.fake.sounds = ["other", "intro"]
    show.play()
    until(lambda: find.BUSY in show.state)
    assert show.fake.asked == ["Song 1", "other"] and show.detail == "HTTP 429"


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


def cut(path, to, size=30_000):
    """A file as a list of parts, cut anywhere: here they are only put together again."""
    data, names = path.read_bytes(), []
    for n, first in enumerate(range(0, len(data), size)):
        names.append(f"{to.stem} {n}")
        (to.parent / names[-1]).write_bytes(data[first : first + size])
    lines = [f"#EXTINF:5.0,\n/{n.replace(' ', '%20')}" for n in names]
    to.write_text("\n".join(["#EXTM3U", "#EXT-X-TARGETDURATION:5", *lines, "#EXT-X-ENDLIST"]))
    return len(names)


def test_a_video_in_parts(show, web, folder):
    many = cut(folder / "picture", folder / "picture.m3u8")
    cut(folder / "intro", folder / "intro.m3u8")
    for name in list(folder.iterdir()):  # the server is asked for the names as they are written
        name.rename(folder / name.name.replace(" ", "%20"))
    show.fake.picture, show.fake.sound = ["refused", "picture.m3u8"], ".m3u8"
    show.fake.sounds = ["intro"]
    show.play()
    until(show.covers)
    cover = show.covers()[0]
    assert cover["shifts"] != [[0, 0]]  # its sound was compared, too
    text = requests.get(cover["url"]).text
    assert web.url not in text and "#EXT-X-ENDLIST" in text
    parts = [x for x in text.splitlines() if not x.startswith("#")]
    base = cover["url"].rpartition("/")[0]
    assert len(parts) == many
    whole = b"".join(requests.get(f"{base}/{p}").content for p in parts)
    assert whole == (folder / "picture").read_bytes()
    assert requests.get(f"{base}/9999.ts").status_code == 404
    assert requests.get(f"{base}x/index.m3u8").status_code == 404


def test_the_list_of_parts(monkeypatch):
    lists = {
        "https://a.b/c/list": '#EXTM3U\n#EXT-X-MAP:URI="head",BYTERANGE="10@0"\n#EXT-X-OTHER:https://x.y'
        "\n#EXTINF:5,\n#EXT-X-BYTERANGE:20@10\nall\n#EXTINF:5,\n#EXT-X-BYTERANGE:5\nall\n",
        "https://a.b/many": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nother",
        "https://a.b/none": "",
    }
    monkeypatch.setattr(stream.Parts, "_fetch", lambda _, url, span: lists[url].encode())
    made = stream.Parts("https://a.b/c/list", {}, threading.Event())
    assert list(made.files.values()) == [
        ("https://a.b/c/head", "0-9"), ("https://a.b/c/all", "10-29"), ("https://a.b/c/all", "30-34"),
    ]  # fmt: skip
    assert made.list == '#EXTM3U\n#EXT-X-MAP:URI="0.mp4"\n#EXTINF:5,\n1.m4s\n#EXTINF:5,\n2.m4s\n'
    for other in ("https://a.b/many", "https://a.b/none"):
        with pytest.raises(OSError):
            stream.Parts(other, {}, threading.Event())


def keep(show, on=True):
    show.take({"t": "set", "id": "keep", "value": on})


def test_nothing_is_saved_unless_that_is_switched_on(show):
    show.play()
    until(show.covers)
    assert requests.get(show.covers()[0]["url"]).ok
    show.play("2")
    assert not show.library.folder.exists()


def test_a_watched_video_is_saved_and_not_asked_for_again(show, web, folder):
    keep(show)
    show.play()
    until(show.covers)
    whole = requests.get(show.covers()[0]["url"]).content
    until(lambda: show.library.totals()[0] == 1)
    assert show.library.totals()[1] > len(whole)
    show.play("2", large=False)
    # Later, also while YouTube wants to be left alone.
    show.take({"t": "hello", "v": 5, "settings": show.saved(), "components": ""})
    show.known["1"].place, show._quiet_until = None, time.time() + 3000
    show.fake.asked.clear()
    web.asked.clear()
    show.play("1")
    until(lambda: len(show.covers()) == 2)
    again = show.covers()[1]
    assert again["shifts"] == show.covers()[0]["shifts"] != [[0, 0]]
    assert requests.get(again["url"]).content == whole == (folder / "picture").read_bytes()
    assert show.fake.asked == [] and web.asked == []
    show.take({"t": "press", "id": "forget"})
    assert show.library.totals() == (0, 0)


def test_the_rest_is_fetched_only_of_a_video_that_was_nearly_watched(show, monkeypatch):
    monkeypatch.setattr(stream, "PIECE", 20_000)
    monkeypatch.setattr(sys.modules["keep"], "PIECE", 20_000)
    keep(show)
    show.play()
    until(show.covers)
    show.play("2", large=False)  # skipped after its first piece
    assert show.library.totals() == (0, 0) and list(show.library.folder.iterdir()) == []
    show.play("1")
    until(lambda: len(show.covers()) == 2)
    url = show.covers()[1]["url"]
    size = int(
        requests.get(url, headers={"Range": "bytes=0-0"}).headers["Content-Range"].split("/")[1]
    )
    requests.get(url, headers={"Range": f"bytes=0-{int(size * 0.9)}"})
    show.play("2", large=False)
    until(lambda: show.library.totals()[0] == 1)
    assert show.library.totals()[1] > size


def test_the_one_watched_longest_ago_makes_room(show):
    library = show.library
    for n, name in enumerate(["a" * 11 + "-720", "b" * 11 + "-720", "not ours"]):
        (library.folder / name).mkdir(parents=True)
        (library.folder / name / "video.mp4").write_bytes(bytes(1000))
        if name != "not ours":
            (library.folder / name / "about.json").write_text("{}")
        os.utime(library.folder / name, (n, n))
    library.room = 1500
    library.trim()
    assert sorted(p.name for p in library.folder.iterdir()) == ["b" * 11 + "-720", "not ours"]
    library.clear()
    assert [p.name for p in library.folder.iterdir()] == ["not ours"]


def answer(show, yes, song="1"):
    show.take({"t": "press", "id": "cover:yes" if yes else "cover:no", "song": song})


def test_the_right_video_is_remembered_and_can_be_exported(show, tmp_path):
    show.fake.sounds = ["other", "intro"]
    show.play()
    until(show.covers)
    assert show.covers()[0]["ask"] == main.QUESTION
    answer(show, True, "another song")  # a press that comes late
    assert len(show.answers) == 0
    answer(show, False)
    until(lambda: len(show.covers()) == 2)
    assert show.known["1"].videos[show.known["1"].at].id == "intro"
    answer(show, True)
    assert len(show.answers) == 1

    # After a restart, with nothing else remembered: no search, and no question.
    again = main.Show(lambda _: show.fake, show.library.folder, tmp_path / "downloads")
    assert again.answers.right("1").id == "intro" and again.answers.wrong("1") == {"other"}
    show.known.clear()
    show.play("2")
    show.fake.asked.clear()
    show.play("1")
    until(lambda: any(c["song"] == "1" for c in show.covers()[2:]))
    assert show.fake.asked == ["intro"] and "ask" not in show.covers()[-1]

    show.take({"t": "press", "id": "export"})
    [path] = (tmp_path / "downloads").iterdir()
    text = path.read_text("utf-8")
    [one] = json.loads(text)["answers"]
    assert one["song"] == "Song 1" and one["artists"] == ["Rosa"] and one["seconds"] == 80
    assert one["right"]["id"] == "intro" and [v["id"] for v in one["wrong"]] == ["other"]
    assert [v["id"] for v in one["offered"]] == ["other", "intro"]
    assert str(tmp_path) not in text


def test_a_video_said_no_to_does_not_come_back(show):
    show.play()
    until(show.covers)
    answer(show, False)
    until(lambda: "said no to every video" in show.state)
    show.play("2")
    show.play("1")
    until(lambda: "said no to every video" in show.state)
    assert [c["song"] for c in show.covers()] == ["1"]
