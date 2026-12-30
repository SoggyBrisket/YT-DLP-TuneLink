import functools
import http.server
import json
import threading
import time
from types import SimpleNamespace

import pytest

from tunelink.core.podcasts import DAY_MS, PodcastStore, State
from tunelink.media import channels, podcasts, video
from tunelink.media.channels import FeedError, FoundChannel, Upload
from tunelink.media.fetch import Fetcher, Resting, most_to_keep
from tunelink.media.podcasts import Podcasts
from tunelink.media.video import Choice, Look, NotYet
from tunelink.media.ytdlp import Cancelled, SignInNeeded, YtDlp, YtDlpError

av = pytest.importorskip("av")

CHANNEL = "UC" + "a" * 22
HOUR = 3_600_000
NEW, OLD, SHORT = "newnewnewne", "oldoldoldol", "shortshorts"

FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
 xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
 <title>A show</title>
 <entry><id>yt:video:{NEW}</id><yt:videoId>{NEW}</yt:videoId><title>New &amp; good</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v={NEW}"/>
  <published>2026-12-28T15:00:06+00:00</published></entry>
 <entry><yt:videoId>{SHORT}</yt:videoId><title>Tiny</title>
  <link rel="alternate" href="https://www.youtube.com/shorts/{SHORT}"/>
  <published>2026-12-27T15:00:06+00:00</published></entry>
 <entry><yt:videoId>../../etc</yt:videoId><title>Bad</title>
  <published>2026-12-27T15:00:06+00:00</published></entry>
</feed>""".encode()


class Clock:
    def __init__(self):
        self.now = 1_798_000_000.0

    def __call__(self):
        return self.now


class World:
    """What YouTube would answer."""

    def __init__(self, tmp_path, monkeypatch):
        self.clock = Clock()
        self.feed, self.pages, self.looks, self.asked = [], None, {}, []
        self.store = PodcastStore(tmp_path / "podcasts.db", self.clock)
        self.account = SimpleNamespace(state="signed_in", lend=lambda work: work("cookies"))
        ytdlp = YtDlp()
        self.pods = Podcasts(self.store, tmp_path / "podcasts", ytdlp, Fetcher(ytdlp, self.account))
        self.arrived, self.told_full = [], 0
        self.pods.on_arrived = lambda e: self.arrived.append(e.id)
        self.pods.on_full = self._full
        monkeypatch.setattr(channels, "read_feed", self._feed)
        monkeypatch.setattr(channels, "read_page", self._page)
        monkeypatch.setattr(video, "look", self._look)
        monkeypatch.setattr(video, "download", self._download)

    def _full(self):
        self.told_full += 1

    def _feed(self, _):
        if isinstance(self.feed, Exception):
            raise self.feed
        return self.feed

    def _page(self, *_):
        self.asked.append("page")
        if isinstance(self.pages, Exception):
            raise self.pages
        return self.pages

    def _look(self, _, url, folder, height, cancel):
        id = url[-11:]
        self.asked.append(id)
        answer = self.looks.get(id, 3_600_000)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, Look):
            return answer
        return Look(f"Title {id}", answer, "not_live", Choice(("1", "2"), 1000), folder / "i")

    def _download(self, _, found, folder, on_progress, cancel):
        on_progress(500, 1000)
        path = folder / "whole.mp4"
        path.write_bytes(bytes(1000))
        return path

    def upload(self, id, hours=0.0, **more):
        return Upload(id, id, int((self.clock.now + hours * 3600) * 1000), **more)

    def pass_hours(self, hours):
        self.clock.now += hours * 3600

    def check(self):
        self.pods.check(CHANNEL)

    def work(self):
        """One turn of the downloading thread."""
        if e := self.pods._next():
            self.pods._fetch(e)

    def state(self, id):
        return self.store.episode(id).state


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.pods.add_channel(FoundChannel(CHANNEL, "A show"))
    w.feed = [w.upload(OLD, -24)]
    w.check()
    w.pass_hours(1)
    yield w
    w.pods.stop()
    w.store.close()


def test_the_feed_is_read_and_bad_ids_are_left_out():
    found = channels.parse_feed(FEED)
    assert [(u.id, u.title, u.is_short) for u in found] == [
        (NEW, "New & good", False),
        (SHORT, "Tiny", True),
    ]
    assert found[0].published == 1_798_470_006_000


@pytest.mark.parametrize("data", [b"<!DOCTYPE html><html></html>", b"<feed/>", b"nothing", b""])
def test_something_else_than_a_feed_is_refused(data):
    with pytest.raises(FeedError):
        channels.parse_feed(data)


def test_only_what_comes_after_adding_the_channel_downloads_by_itself(world):
    assert world.state(OLD) is State.KNOWN
    world.feed = [world.upload(NEW), *world.feed]
    world.check()
    world.work()
    world.work()
    assert (world.state(NEW), world.state(OLD)) == (State.HERE, State.KNOWN)
    assert world.arrived == [NEW] and world.asked == [NEW]
    assert world.pods.path(NEW).stat().st_size == 1000 == world.store.used()
    assert not list(world.pods._files.incoming.iterdir())
    world.pods.get(OLD)
    world.work()
    assert world.state(OLD) is State.HERE


def test_short_ones_are_left_out_unless_asked_for(world):
    clip = "clipclipcli"
    world.feed = [world.upload(SHORT, is_short=True), world.upload(clip), *world.feed]
    world.looks[clip] = 5 * 60_000
    world.check()
    world.work()
    assert world.store.episode(SHORT) is None
    assert world.state(clip) is State.KNOWN and not world.arrived
    world.pods.get(clip)
    world.work()
    assert world.state(clip) is State.HERE


def test_a_livestream_waits_until_it_is_over(world):
    world.feed = [world.upload(NEW), *world.feed]
    world.looks[NEW] = NotYet()
    world.check()
    world.work()
    world.work()
    assert world.asked == [NEW] and world.state(NEW) is State.WANTED
    world.pass_hours(1.1)
    world.looks[NEW] = Look("t", None, "is_live", None, None)
    world.work()
    assert world.state(NEW) is State.WANTED
    world.pass_hours(1.1)
    world.looks[NEW] = HOUR
    world.work()
    assert world.arrived == [NEW]


def test_the_page_stands_in_for_a_feed_that_stays_broken(world):
    world.feed = FeedError("404")
    world.pages = [[world.upload(NEW), world.upload(OLD)], [world.upload("streamstrea")]]
    world.check()
    assert not world.asked  # it was read an hour ago
    world.pass_hours(3)
    world.check()
    world.check()
    assert world.asked == ["page"]
    assert world.state(NEW) is State.WANTED
    assert world.store.episode("streamstrea") is None  # nothing says whether it is new


def test_the_page_is_read_when_more_came_than_the_feed_holds(world):
    ids = [f"many{n:07}" for n in range(3)]
    world.feed = [world.upload(ids[0]), world.upload(ids[1])]
    world.pages = [[world.upload(i) for i in (*ids, OLD)]]
    world.check()
    assert {world.state(i) for i in ids} == {State.WANTED}


def test_a_full_room_stops_downloads_and_deletes_nothing(world):
    world.feed = [world.upload(NEW), *world.feed]
    world.pods.settings.room_gb = 0
    world.pods.get(OLD)
    world.work()
    world.check()
    asked = len(world.asked)
    for _ in range(3):
        world.work()
    assert world.pods.is_full and world.told_full == 1 and len(world.asked) <= asked + 1
    assert not world.arrived
    world.pods.set_settings(room_gb=10)
    world.work()
    world.work()
    assert not world.pods.is_full and len(world.arrived) == 2


def test_watched_at_ninety_percent_then_deleted_after_the_chosen_days(world):
    world.pods.get(OLD)
    world.work()
    pods = world.pods
    assert not pods.set_position(OLD, int(HOUR * 0.89))
    assert pods.set_position(OLD, int(HOUR * 0.9))
    assert not pods.set_position(OLD, int(HOUR * 0.95))  # said once
    world.pass_hours(24 * 14 - 1)
    pods.clean_up()
    assert pods.path(OLD)
    world.pass_hours(2)
    pods.playing = OLD
    pods.clean_up()
    assert pods.path(OLD)
    pods.playing = None
    pods.clean_up()
    assert pods.path(OLD) is None and world.state(OLD) is State.KNOWN


def test_unwatched_and_kept_episodes_are_never_deleted(world):
    world.feed = [world.upload(NEW), *world.feed]
    world.check()
    world.work()
    world.pods.get(OLD)
    world.work()
    world.pods.set_watched(OLD, True)
    world.pods.set_keep(OLD, True)
    world.pass_hours(24 * 400)
    world.pods.clean_up()
    assert world.pods.path(OLD) and world.pods.path(NEW)


def test_what_the_person_says_about_watching_holds(world):
    pods = world.pods
    pods.get(OLD)
    world.work()
    assert pods.set_position(OLD, int(HOUR * 0.92))
    pods.set_watched(OLD, False)
    assert not pods.set_position(OLD, int(HOUR * 0.93))
    assert world.store.episode(OLD).watched_at is None
    pods.set_position(OLD, 0)  # seen from the start again
    assert pods.set_position(OLD, int(HOUR * 0.92))
    pods.delete(OLD)
    pods.get(OLD)
    assert world.store.episode(OLD).position_ms == 0


def test_an_episode_that_is_no_longer_kept_gets_its_days_again(world):
    world.pods.get(OLD)
    world.work()
    world.pods.set_watched(OLD, True)
    world.pods.set_keep(OLD, True)
    world.pass_hours(24 * 100)
    world.pods.set_keep(OLD, False)
    world.pods.clean_up()
    assert world.pods.path(OLD)
    world.pass_hours(24 * 15)
    world.pods.clean_up()
    assert world.pods.path(OLD) is None


def test_moving_the_slider_deletes_nothing_for_a_day(world):
    world.pods.get(OLD)
    world.work()
    world.pods.set_watched(OLD, True)
    world.pass_hours(24 * 10)
    world.pods.set_settings(keep_days=7)
    world.pods.clean_up()
    assert world.pods.path(OLD)
    assert world.pods.goes_at(world.store.episode(OLD)) == world.store.now() + DAY_MS
    world.pass_hours(25)
    world.pods.clean_up()
    assert world.pods.path(OLD) is None


def test_the_account_is_used_only_when_asked(world, monkeypatch):
    used = []

    def signed_in(_, url, folder, height, cookies, *rest):
        used.append(cookies)
        path = folder / "whole.mp4"
        path.write_bytes(bytes(10))
        return path

    monkeypatch.setattr(video, "download_signed_in", signed_in)
    monkeypatch.setattr(video, "duration_ms", lambda _: HOUR)
    world.looks[OLD] = SignInNeeded("YouTube gives this song only to some accounts.")
    world.pods.get(OLD)
    for _ in range(5):
        world.work()
        world.pass_hours(5)
    e = world.store.episode(OLD)
    assert (e.state, e.needs_account, used) == (State.STUCK, True, [])
    assert "this episode" in e.problem
    world.pods.get_signed_in(OLD)
    assert used == ["cookies"] and world.state(OLD) is State.HERE


def test_a_refusal_is_respected_for_an_hour(world):
    world.looks[OLD] = YtDlpError("YouTube refuses more songs for now", refused=True)
    world.pods.get(OLD)
    world.work()
    world.work()
    assert world.asked == [OLD]
    world.pass_hours(1.1)
    world.looks.clear()
    world.work()
    assert world.arrived == [OLD]


def test_new_episodes_wait_while_songs_are_downloaded_one_by_one(world):
    world.feed = [world.upload(NEW), *world.feed]
    world.pods.songs_first = lambda: True
    world.check()
    world.work()
    assert world.asked == [] and world.state(NEW) is State.WANTED
    world.pods.get(OLD)  # the person waits for this one
    world.work()
    assert world.arrived == [OLD]
    world.work()
    assert world.arrived == [OLD]
    world.pods.songs_first = lambda: False
    world.work()
    assert world.arrived == [OLD, NEW]


def test_an_episode_leaves_part_of_the_accounts_hour_to_playing(world, monkeypatch):
    monkeypatch.setattr(video, "download_signed_in", lambda *_: pytest.fail("asked"))
    fetcher = world.pods._fetcher
    for _ in range(most_to_keep(fetcher.most)):
        fetcher.with_account("", lambda cookies: None, to_keep=False)
    with pytest.raises(Resting):
        world.pods.get_signed_in(OLD)
    fetcher.with_account("", lambda cookies: None, to_keep=False)


def test_failures_are_tried_less_and_less_and_then_given_up(world):
    world.looks[OLD] = YtDlpError("the video was removed")
    world.pods.get(OLD)
    for _ in range(60):
        world.work()
        world.pass_hours(1)
    assert len(world.asked) == podcasts.MAX_TRIES
    e = world.store.episode(OLD)
    assert e.state is State.STUCK and e.problem == "the video was removed"


def test_stopping_and_removing_a_channel_while_an_episode_comes(world, monkeypatch):
    def download(_, found, folder, on_progress, cancel):
        world.pods.remove_channel(CHANNEL)
        assert cancel.is_set()
        path = folder / "whole.mp4"
        path.write_bytes(bytes(10))
        return path

    monkeypatch.setattr(video, "download", download)
    world.pods.get(OLD)
    world.work()
    assert world.store.episode(OLD) is None and not world.arrived
    assert [p.name for p in world.pods.folder.iterdir()] == ["incoming"]


def test_an_episode_outlives_its_channel_until_it_is_deleted(world):
    world.pods.get(OLD)
    world.work()
    world.pods.remove_channel(CHANNEL)
    assert world.pods.path(OLD)
    world.pods.delete(OLD)
    assert world.store.episode(OLD) is None


def test_a_channel_that_comes_back_starts_anew(world):
    world.pods.get(OLD)
    world.work()
    world.pods.remove_channel(CHANNEL)
    world.pass_hours(24 * 60)
    world.pods.add_channel(FoundChannel(CHANNEL, "A show"))
    world.feed = FeedError("404")
    world.pages = [[world.upload(NEW), world.upload(OLD)]]
    world.check()
    assert world.state(NEW) is State.KNOWN and world.state(OLD) is State.HERE


def test_the_threads_do_all_of_it_by_themselves(world, monkeypatch):
    monkeypatch.setattr(podcasts, "PAUSE_BETWEEN", 0.0)
    world.feed = [world.upload(NEW), *world.feed]
    world.pods.start()
    world.pods.check_soon()
    end = time.monotonic() + 10
    while not world.arrived and time.monotonic() < end:
        time.sleep(0.02)
    world.pods.stop()
    world.pods.join()
    assert world.arrived == [NEW]


# --- finding channels ---------------------------------------------------------------


class Pages:
    def __init__(self, answer):
        self.answer, self.urls = answer, []

    def flat_page(self, url, limit):
        self.urls.append(url)
        return self.answer

    def flat_list(self, url, limit):
        self.urls.append(url)
        return self.answer


@pytest.mark.parametrize(
    "text, url",
    [
        ("@some.show", "https://www.youtube.com/@some.show"),
        ("youtube.com/@some", "https://youtube.com/@some"),
        (CHANNEL, f"https://www.youtube.com/channel/{CHANNEL}"),
        ("http://user:pw@youtu.be/abc", "https://youtu.be/abc"),
    ],
)
def test_a_channel_is_found_by_link_or_name(text, url):
    pages = Pages(
        {
            "channel_id": CHANNEL, "channel": "Show", "channel_follower_count": 1234,
            "thumbnails": [
                {"id": "banner", "url": "https://yt3.ggpht.com/b", "width": 1000, "height": 200},
                {"id": "7", "url": "//yt3.ggpht.com/a", "width": 900, "height": 900},
            ],
        }
    )  # fmt: skip
    found = channels.find(pages, text)
    assert found == [FoundChannel(CHANNEL, "Show", "https://yt3.ggpht.com/a", "1,234 subscribers")]
    assert pages.urls == [url]


def test_other_sites_are_refused_and_words_are_searched():
    with pytest.raises(YtDlpError):
        channels.find(Pages({}), "https://youtube.com.example.org/@x")
    pages = Pages([{"id": CHANNEL, "title": "Show"}, {"id": "PL123", "title": "A list"}])
    assert [c.name for c in channels.find(pages, "a  show&x")] == ["Show"]
    assert "search_query=a%20show%26x&sp=" in pages.urls[0]


# --- the video files ----------------------------------------------------------------


def make(path, kind, seconds=4):
    with av.open(str(path), "w", format="mp4") as out:
        if kind == "video":
            s = out.add_stream("mpeg4", rate=10)
            s.cctx.width, s.cctx.height, s.cctx.pix_fmt = 64, 48, "yuv420p"
            for _ in range(seconds * 10):
                out.mux(s.encode(av.VideoFrame(64, 48, "yuv420p")))
        else:
            s = out.add_stream("aac", rate=44100, layout="mono")
            for _ in range(seconds * 44100 // 1024):
                f = av.AudioFrame("fltp", "mono", 1024)
                f.sample_rate = 44100
                f.planes[0].update(bytes(f.planes[0].buffer_size))
                out.mux(s.encode(f))
        out.mux(s.encode(None))


F = {"protocol": "https", "acodec": "none", "vcodec": "none"}
FORMATS = [
    F | {"format_id": "140", "acodec": "mp4a", "ext": "m4a", "language_preference": 10, "tbr": 128},
    F | {"format_id": "251", "acodec": "opus", "ext": "webm", "language_preference": 10},
    F | {"format_id": "140-fr", "acodec": "mp4a", "ext": "m4a", "language_preference": -1},
    F | {"format_id": "18", "acodec": "mp4a", "vcodec": "avc1", "width": 640, "height": 360},
    F | {"format_id": "136", "vcodec": "avc1.4d", "width": 1280, "height": 720, "filesize": 10},
    F | {"format_id": "137", "vcodec": "avc1.64", "width": 1920, "height": 1080, "filesize": 70},
    F | {"format_id": "248", "vcodec": "vp9", "width": 1920, "height": 1080, "filesize": 50},
    F | {"format_id": "96", "vcodec": "avc1", "height": 1080, "protocol": "m3u8_native"},
    F | {"format_id": "401", "vcodec": "av01", "width": 3840, "height": 2160},
]


def test_h264_at_the_chosen_height_with_the_original_sound():
    best = video.choose(FORMATS, 1080, 1000_000)
    assert best == Choice(("137", "140"), 70 + 128 * 125 * 1000)
    assert video.choose(FORMATS, 720, None).formats == ("136", "140")
    assert video.choose(FORMATS[3:4], 1080, None).formats == ("18",)
    upright = [FORMATS[0], F | {"format_id": "u", "vcodec": "vp9", "width": 1080, "height": 1920}]
    assert video.choose(upright, 1080, None).formats == ("u", "140")
    assert video.choose([], 1080, None) is None


@pytest.fixture
def server(tmp_path, monkeypatch):
    web = tmp_path / "web"
    web.mkdir()

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    handler = functools.partial(Quiet, directory=str(web))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield web, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def look_at(server, folder, duration_ms=4000):
    """What `look` leaves behind for a video with two files on this machine."""
    web, base = server
    formats = [
        F | {"format_id": "137", "vcodec": "mpeg4", "ext": "mp4", "url": f"{base}/v.mp4"},
        F | {"format_id": "140", "acodec": "aac", "ext": "m4a", "url": f"{base}/a.m4a"},
    ]
    info = {
        "id": NEW, "title": "T", "extractor": "youtube", "extractor_key": "Youtube",
        "webpage_url": f"{base}/none", "formats": formats, "duration": 4,
    }  # fmt: skip
    folder.mkdir(exist_ok=True)
    (folder / "info.json").write_text(json.dumps(info))
    size = sum(p.stat().st_size for p in web.iterdir())
    choice = Choice(("137", "140"), size)
    return Look("T", duration_ms, "not_live", choice, folder / "info.json")


def test_real_yt_dlp_gets_both_files_and_they_are_joined(server, tmp_path):
    web, _ = server
    make(web / "v.mp4", "video")
    make(web / "a.m4a", "audio")
    folder, seen = tmp_path / "100% in", []
    found = look_at(server, folder)
    made = video.download(YtDlp(), found, folder, lambda *a: seen.append(a))
    with av.open(str(made)) as whole:
        assert len(whole.streams.video) == len(whole.streams.audio) == 1
        assert 3_800_000 < whole.duration < 4_200_000
        assert sum(1 for _ in whole.decode(video=0)) == 40
    assert seen[-1] == (found.choice.size, found.choice.size)
    assert sorted(p.name for p in folder.iterdir()) == ["info.json", "whole.mp4"]


def test_an_incomplete_download_is_noticed(server, tmp_path):
    web, _ = server
    make(web / "v.mp4", "video", 2)
    make(web / "a.m4a", "audio", 2)
    folder = tmp_path / "in"
    with pytest.raises(YtDlpError, match="incomplete"):
        video.download(YtDlp(), look_at(server, folder), folder)
    assert not list(folder.glob("part-*"))


def test_a_cancelled_download_ends(server, tmp_path):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        video.download(YtDlp(), look_at(server, tmp_path / "in"), tmp_path / "in", None, cancel)


@pytest.mark.parametrize(
    "said, days",
    [("ERROR: [youtube] x: Premieres in 3 days", True),
     ("ERROR: [youtube] x: This live event will begin in 2 hours.", False)],
)  # fmt: skip
def test_yt_dlps_words_for_later_are_understood(said, days, tmp_path, monkeypatch):
    ytdlp = YtDlp()
    monkeypatch.setattr(ytdlp, "run", lambda *a, **k: said)
    with pytest.raises(NotYet) as e:
        video.look(ytdlp, "https://x", tmp_path, 1080)
    assert e.value.days == days
