import functools
import http.server
import json
import sqlite3
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
import yt_dlp

from tunelink.core import podcasts as core
from tunelink.core.podcasts import DAY_MS, Kind, PodcastStore, State
from tunelink.media import channels, podcasts, video
from tunelink.media.channels import FeedError, FoundChannel, Playlist, Upload
from tunelink.media.fetch import Fetcher, Resting, most_to_keep
from tunelink.media.podcasts import Podcasts
from tunelink.media.video import Choice, Look, NotYet
from tunelink.media.ytdlp import Cancelled, PlaylistGone, SignInNeeded, YtDlp, YtDlpError, _error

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


@pytest.fixture(autouse=True)
def no_rests(monkeypatch):
    monkeypatch.setattr(podcasts, "PAUSE_BETWEEN", 0)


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
        self.pods.choose = functools.partial(self._choose, self.pods.choose)
        self.podcasts, self.playlists, self.videos = [], [], {}  # on the tabs, and in the lists
        self.arrived, self.told_full = [], 0
        self.pods.on_arrived = lambda e: self.arrived.append(e.id)
        self.pods.on_full = self._full
        monkeypatch.setattr(channels, "read_feed", self._feed)
        monkeypatch.setattr(channels, "read_page", self._page)
        monkeypatch.setattr(channels, "read_lists", self._lists)
        monkeypatch.setattr(channels, "read_playlist", self._playlist)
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
        return self.pages or []

    def _lists(self, _, channel, tab):
        return self.podcasts if tab == "podcasts" else self.playlists

    def _playlist(self, _, id, limit):
        self.asked.append((id, limit))
        if isinstance(self.videos[id], Exception):
            raise self.videos[id]
        return self.videos[id][:limit], True

    def _choose(self, choose, *args):
        choose(CHANNEL, *args)
        self.check()
        self.asked.clear()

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
    w.asked.clear()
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


PL, OTHER = "PL" + "p" * 32, "PL" + "o" * 32
SHOW = Playlist(PL, "The show")


def ago(world, id, days, **more):
    """As a page has it, whose dates are only "3 years ago"."""
    return world.upload(id, -24 * days, is_rough=True, **more)


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.pods.add_channel(FoundChannel(CHANNEL, "A show"))
    yield w
    w.pods.stop()
    w.store.close()


def older(world):
    return [e.id for e in world.store.episodes() if e.state is State.KNOWN]


def test_only_the_channels_podcasts_are_listed_newest_first(fresh):
    clip, ancient = "clipclipcli", "ancientanci"
    fresh.podcasts = [SHOW]
    fresh.videos[PL] = [ago(fresh, OLD, 40), ago(fresh, ancient, 15 * 365)]
    fresh.feed = [fresh.upload(clip, -1), fresh.upload(OLD, -45)]
    fresh.check()
    assert older(fresh) == [OLD, ancient]
    assert not fresh.store.episode(OLD).rough and fresh.store.episode(ancient).rough
    channel = fresh.store.channel(CHANNEL)
    assert (channel.kind, channel.sources[0].name) == (Kind.PLAYLISTS, "The show")
    assert fresh.asked == [(PL, podcasts.PLAYLIST_LIMIT)]  # not again after it was decided


def test_new_episodes_follow_the_playlist_also_when_they_join_it_later(fresh):
    clip, late = "clipclipcli", "latelatelat"
    fresh.podcasts, fresh.videos[PL] = [SHOW], [ago(fresh, OLD, 40)]
    fresh.check()
    fresh.pass_hours(1)
    fresh.feed = [fresh.upload(i) for i in (NEW, clip, late)]
    fresh.videos[PL].insert(0, ago(fresh, NEW, 0))
    fresh.check()
    assert [fresh.state(i) for i in (NEW, clip, late)] == [State.WANTED, State.KNOWN, State.KNOWN]
    fresh.pass_hours(1)
    fresh.videos[PL].insert(0, ago(fresh, late, 1 / 24))
    fresh.asked.clear()
    fresh.check()
    assert not fresh.asked  # it was read an hour ago
    fresh.pass_hours(1.1)
    fresh.check()
    assert fresh.asked == [(PL, podcasts.PLAYLIST_TOP)]
    assert (fresh.state(late), fresh.state(clip)) == (State.WANTED, State.KNOWN)
    assert older(fresh) == [OLD]
    fresh.pods.stop_getting(late)
    fresh.pass_hours(3)
    fresh.check()
    assert fresh.state(late) is State.KNOWN  # the person's word holds


def test_a_playlist_called_podcast_is_used_only_while_it_goes_on(fresh):
    fresh.playlists = [Playlist(OTHER, "Trailers"), Playlist(PL, "The Podcast (full)")]
    fresh.videos[PL] = [ago(fresh, OLD, 400)]
    fresh.check()
    assert fresh.store.channel(CHANNEL).kind is Kind.ALL
    fresh.pods.remove_channel(CHANNEL)
    fresh.pods.add_channel(FoundChannel(CHANNEL, "A show"))
    fresh.videos[PL] = [ago(fresh, OLD, 4)]
    fresh.check()
    assert fresh.store.channel(CHANNEL).sources[0].id == PL


def counted(world, *numbers):
    return [
        replace(world.upload(f"count{n:06}", -(30 - n) * 24), title=f"PKA {n}", duration_ms=HOUR)
        for n in numbers
    ]


def test_a_removed_playlist_is_noticed_and_the_episodes_are_recognised_again(fresh):
    fresh.pods.add_channel(FoundChannel(CHANNEL, "A show"))
    fresh.videos[PL] = [ago(fresh, OLD, 2)]
    fresh.pods.choose(Kind.PLAYLISTS, [core.Source(PL, "The show")])
    fresh.feed = [fresh.upload(OLD, -48)]
    fresh.pass_hours(24)
    fresh.check()
    fresh.pass_hours(24)
    # Removed, and one episode and another video have come since it was last read.
    fresh.videos[PL] = PlaylistGone("gone")
    episode, talk = replace(fresh.upload(NEW), title="PKA 30"), fresh.upload("t" * 11)
    fresh.pages = [[replace(episode, duration_ms=HOUR), *counted(fresh, 27, 26, 25, 24)]]
    fresh.feed = [episode, talk, *fresh.feed]
    fresh.check()
    channel = fresh.store.channel(CHANNEL)
    assert (channel.kind, channel.words, channel.gone) == (Kind.WORDS, "PKA", "The show")
    assert fresh.state(NEW) is State.WANTED and fresh.state("t" * 11) is State.KNOWN
    # The ones from before the last look are listed, and don't all come at once.
    assert older(fresh) == [f"count{n:06}" for n in (27, 26, 25, 24)]
    fresh.pods.confirm(CHANNEL)
    assert fresh.store.channel(CHANNEL).gone == ""


@pytest.mark.parametrize(
    "error, listed",
    [
        (YtDlpError("HTTP Error 500"), False),
        (YtDlpError("Failed to resolve url (does the playlist exist?)"), False),
        (YtDlpError("refused", refused=True), False),
        (PlaylistGone("gone"), True),  # YouTube contradicts itself
    ],
)
def test_a_playlist_that_only_fails_for_a_while_stays_chosen(fresh, error, listed):
    fresh.videos[PL] = [ago(fresh, OLD, 2)]
    fresh.pods.choose(Kind.PLAYLISTS, [core.Source(PL, "The show")])
    fresh.pass_hours(1)
    fresh.playlists = [SHOW] if listed else []
    videos, fresh.videos[PL] = fresh.videos[PL], error
    fresh.feed = [fresh.upload(NEW)]
    fresh.check()
    channel = fresh.store.channel(CHANNEL)
    assert (channel.kind, channel.chosen, channel.gone) == (Kind.PLAYLISTS, True, "")
    assert fresh.state(NEW) is State.KNOWN
    fresh.videos[PL] = [ago(fresh, NEW, 0), *videos]
    fresh.pass_hours(2.1)
    fresh.check()
    assert fresh.state(NEW) is State.WANTED  # nothing was missed


def test_nothing_is_decided_while_the_channels_own_lists_fail(fresh, monkeypatch):
    fresh.videos[PL] = [ago(fresh, OLD, 2)]
    fresh.pods.choose(Kind.PLAYLISTS, [core.Source(PL, "The show")])

    def fails(*_):
        raise YtDlpError("timed out")

    monkeypatch.setattr(channels, "read_lists", fails)
    fresh.videos[PL] = PlaylistGone("gone")
    fresh.feed = [fresh.upload(NEW)]
    fresh.check()
    assert fresh.store.channel(CHANNEL).kind is Kind.PLAYLISTS


def test_the_other_playlists_go_on_when_one_is_removed(fresh):
    fresh.videos = {PL: [ago(fresh, OLD, 2)], OTHER: [ago(fresh, SHORT, 3)]}
    fresh.pods.choose(Kind.PLAYLISTS, [core.Source(PL, "One"), core.Source(OTHER, "Two")])
    fresh.pass_hours(1)
    fresh.videos |= {PL: PlaylistGone("gone"), OTHER: [ago(fresh, NEW, 0), *fresh.videos[OTHER]]}
    fresh.feed = [fresh.upload(NEW)]
    fresh.check()
    channel = fresh.store.channel(CHANNEL)
    assert ([s.name for s in channel.sources], channel.chosen, channel.gone) == (
        ["Two"],
        True,
        "One",
    )
    assert fresh.state(NEW) is State.WANTED and OLD in older(fresh)


@pytest.mark.parametrize(
    "said, gone",
    [
        ("WARNING: [youtube:tab] YouTube said: ERROR - The playlist does not exist.\n"
         "ERROR: [youtube:tab] PLx: Unable to download API page: HTTP Error 404", True),
        ("ERROR: [youtube:tab] PLx: YouTube said: This playlist is private.", True),
        ("ERROR: [youtube:tab] PLx: The channel/playlist does not exist and the URL redirected to"
         " youtube.com home page", True),
        ("ERROR: [youtube:tab] PLx: Failed to resolve url (does the playlist exist?)", False),
        ("ERROR: [youtube:tab] PLx: Unable to download API page: HTTP Error 404", False),
        ("WARNING: [youtube:tab] YouTube said: ERROR - The playlist does not exist.\n"
         "ERROR: [youtube:tab] PLx: HTTP Error 429: Too Many Requests", False),
    ],
)  # fmt: skip
def test_yt_dlps_words_for_a_removed_playlist(said, gone):
    assert isinstance(_error(said), PlaylistGone) is gone


def test_the_persons_choice_sorts_what_is_known_and_downloads_nothing_from_before(world):
    talk = "talktalktal"
    world.feed = [world.upload(NEW), *world.feed]
    world.check()
    assert world.state(NEW) is State.WANTED
    world.pass_hours(1)
    world.pages = [[ago(world, NEW, 0), Upload(talk, "Podcast  #12", ago(world, NEW, 9).published)]]
    world.pods.choose(Kind.WORDS, (), "episode, podcast #")
    assert (older(world), world.state(NEW)) == ([talk], State.KNOWN)
    world.pass_hours(1)
    later = "laterlaterl"
    world.feed = [replace(world.upload(later), title="PODCAST #13"), world.upload("x" * 11)]
    world.check()
    assert (world.state(later), world.state("x" * 11)) == (State.WANTED, State.KNOWN)
    world.pass_hours(1)
    world.pods.choose(Kind.ALL)
    assert set(older(world)) == {NEW, OLD, talk, "x" * 11}


def test_a_channel_from_the_version_before_is_sorted_without_adding_it_again(tmp_path, monkeypatch):
    path = tmp_path / "podcasts.db"
    db = sqlite3.connect(path)
    for statement in core._SCHEMA:
        db.execute(statement)
    db.execute("INSERT INTO channels VALUES (?,'A show',NULL,1,1)", (CHANNEL,))
    # As 0.6.2 listed pages: the first video, the first livestream, the second video.
    for id, at, state in ((OLD, 1000, "known"), ("s" * 11, 999, "known"), (NEW, 998, "known"),
                          ("w" * 11, 1_797_000_000_000, "wanted"),
                          ("h" * 11, 1_796_000_000_000, "here")):  # fmt: skip
        db.execute(
            "INSERT INTO episodes VALUES (?,?,?,?,NULL,NULL,?,'',0,0,0,0,0,0,0,NULL,0)",
            (id, CHANNEL, id, at, state),
        )
    db.execute("PRAGMA user_version=1")
    db.commit()
    db.close()
    w = World(tmp_path, monkeypatch)
    w.pods._files.path("h" * 11).write_bytes(b"film")
    w.podcasts, w.feed = [SHOW], FeedError("404")
    w.videos[PL] = [ago(w, NEW, 2), ago(w, OLD, 30)]
    w.check()
    assert older(w) == [NEW, OLD]
    assert w.state("w" * 11) is State.KNOWN  # it waited, and isn't an episode
    w.pods.start()  # which tidies the folder
    assert w.pods.path("h" * 11) and w.state("h" * 11) is State.HERE  # downloaded ones stay
    assert "h" * 11 in [e.id for e in w.store.episodes()]
    w.pods.stop()
    w.pods.join()
    w.store.close()


def test_a_rough_date_does_not_put_an_episode_above_the_ones_after_it(fresh):
    fresh.podcasts = [SHOW]
    fresh.feed = [fresh.upload(NEW, -24 * 10)]
    # "1 week ago" for one of 13 days, "3 years ago" for one that can't be below by much.
    fresh.videos[PL] = [ago(fresh, NEW, 7), ago(fresh, OLD, 7), ago(fresh, SHORT, 0.5)]
    fresh.check()
    assert older(fresh) == [SHORT, NEW, OLD]


# --- what yt-dlp makes of YouTube's pages -------------------------------------------


def lockup(id, title, when, length="1:02:03", kind="VIDEO"):
    """The part of YouTube's page that yt-dlp reads, for a channel's tabs."""
    parts = [{"text": {"content": t}, "accessibilityLabel": t} for t in ("2.1K views", when)]
    badge = {"thumbnailBadgeViewModel": {"text": length, "badgeStyle": "DEFAULT"}}
    overlay = {"thumbnailBottomOverlayViewModel": {"badges": [badge]}}
    rows = {"metadataRows": [{"metadataParts": parts}]}
    return {
        "contentId": id,
        "contentType": f"LOCKUP_CONTENT_TYPE_{kind}",
        "contentImage": {"thumbnailViewModel": {"overlays": [overlay]}},
        "metadata": {"lockupMetadataViewModel": {
            "title": {"content": title}, "metadata": {"contentMetadataViewModel": rows},
        }},
    }  # fmt: skip


def in_playlist(id, title, when):
    return {
        "videoId": id, "title": {"runs": [{"text": title}]}, "lengthSeconds": "3723",
        "videoInfo": {"runs": [{"text": "50K views"}, {"text": " • "}, {"text": when}]},
    }  # fmt: skip


class RealYtDlp(YtDlp):
    """The real arguments and the real reading of the page, without the network."""

    def __init__(self, pages):
        super().__init__()
        self.pages = pages

    def _output(self, args, timeout=60):
        options = yt_dlp.parse_options([*args[:-1], args[-1]])
        page = self.pages.get(options.urls[0].split("youtube.com/")[1])
        if page is None:
            tab = options.urls[0].rpartition("/")[2]
            raise YtDlpError(f"[youtube:tab] {CHANNEL}: This channel does not have a {tab} tab")
        with yt_dlp.YoutubeDL({**options.ydl_opts, "quiet": True}) as ydl:
            tabs = ydl.get_info_extractor("YoutubeTab")
            read = tabs._extract_video if "playlist?" in options.urls[0] else (
                tabs._extract_lockup_view_model
            )  # fmt: skip
            return json.dumps({"entries": [read(p) for p in page]})


def test_old_livestreams_no_longer_stand_among_the_newest_videos(tmp_path, monkeypatch):
    """What the person saw in 0.6.2: the tabs' lists were laid into each other."""
    at = f"channel/{CHANNEL}"
    videos = [lockup(f"video{n:06}", f"V{n}", f"{n + 1} days ago") for n in range(3)]
    streams = [lockup(f"strea{n:06}", f"S{n}", f"Streamed {n + 13} years ago") for n in range(3)]
    ytdlp = RealYtDlp({f"{at}/videos": videos, f"{at}/streams": streams})
    monkeypatch.setattr(channels, "read_feed", lambda _: [])
    store = PodcastStore(tmp_path / "p.db")
    pods = Podcasts(store, tmp_path / "p", ytdlp, Fetcher(ytdlp, None))
    pods.add_channel(FoundChannel(CHANNEL, "A show"))
    pods.check(CHANNEL)
    assert [e.title for e in store.episodes()] == ["V0", "V1", "V2", "S0", "S1", "S2"]
    assert store.episodes()[0].duration_ms == 3_723_000
    store.close()


# Real titles and dates of WoodysGamertag's videos, from a site that lists them. The lengths, the
# two without a number and the short ones of 2026 are made up.
WOODY = [
    ("PKA 836 W/ F1nn5ter & Harley: BRAND New H3 Revelations", "4 days ago", "4:10:02"),
    ("Flying my paramotor again", "9 days ago", "14:02"),
    ("PKA 835 W/ Christopher Michaels: Its Twins", "13 days ago", "4:02:11"),
    ("PKA 834 W/ OVERT & Sabrina Banks: Taylor's Baby Reveal", "2 weeks ago", "4:12:45"),
    ("PKA 833 Goblin Smells Death on OnlyUseMeBlade", "3 weeks ago", "4:18:00"),
    ("PKA clip of the week", "3 weeks ago", "3:10"),
    ("PKA 832: The Thanksgiving Episode Extravaganza", "1 month ago", "4:06:20"),
    ("PKA798 W/ Wolf: Trashy Hook Up Stories", "8 months ago", "4:00:00"),
    ("Hope's Prom, Lighting Lessons, Tractors, and more", "10 years ago", "16:40"),
    ("PKA 118 Coming Soon", "14 years ago", "1:31"),
    ("MW3: Calling Hookers, PC Build, Next Game", "14 years ago", "12:09"),
]


def test_a_personal_channel_with_a_podcast_shows_the_counted_episodes(tmp_path, monkeypatch):
    at = f"channel/{CHANNEL}"
    videos = [lockup(f"video{n:06}", *video) for n, video in enumerate(WOODY)]
    stream = lockup("s" * 11, "MW3 live with subscribers", "Streamed 15 years ago")
    pages = {f"{at}/videos": videos, f"{at}/streams": [stream]}
    pages[f"{at}/playlists"] = [lockup(PL, "Old podcast", "", "90 videos", "PLAYLIST")]
    pages[f"playlist?list={PL}"] = [in_playlist("o" * 11, "PKA 90", "14 years ago")]
    ytdlp = RealYtDlp(pages)
    store = PodcastStore(tmp_path / "p.db")
    pods = Podcasts(store, tmp_path / "p", ytdlp, Fetcher(ytdlp, None))
    now = store.now()
    feed = [Upload("video000000", WOODY[0][0], now - 4 * DAY_MS)]
    monkeypatch.setattr(channels, "read_feed", lambda _: feed)
    pods.add_channel(FoundChannel(CHANNEL, "WoodysGamertag"))
    pods.check(CHANNEL)
    channel = store.channel(CHANNEL)
    assert (channel.kind, channel.words, channel.chosen) == (Kind.WORDS, "PKA", False)
    assert [e.title.split()[0] + e.title.split()[1][:4] for e in store.episodes()] == [
        "PKA836", "PKA835", "PKA834", "PKA833", "PKA832:", "PKA798W/",
    ]  # fmt: skip
    # New ones, which the feed gives without their length.
    at = store.now() + 1000
    feed[:0] = [Upload("n" * 11, "PKA 837 W/ Wings: Back", at), Upload("t" * 11, "Trees", at)]
    pods.check(CHANNEL)
    assert store.episode("n" * 11).state is State.WANTED
    assert store.episode("t" * 11).state is State.KNOWN and len(store.episodes()) == 7
    store.close()


@pytest.mark.parametrize(
    "titles, shows",
    [
        (["PKA 9: x", "PKN 5", "PKA 8 y", "PKN 4", "PKA 7", "PKN 3", "PKA6", "PKN 2"],
         ["PKA", "PKN"]),
        ([f"Joe Rogan Experience #{2400 - n} - Somebody" for n in range(5)],
         ["Joe Rogan Experience"]),
        ([f"What we learned about {w} | Ep. {90 - n}" for n, w in enumerate("abcde")], ["Ep"]),
        ([f"Top {n} cars of 2026" for n in (10, 5, 10, 7, 10)], []),
        ([f"Black Ops 2 map {n}" for n in "abcde"], []),
        (["A walk", "2026 in review", "7 things"], []),
    ],
)  # fmt: skip
def test_counted_titles_are_recognised(titles, shows):
    uploads = [Upload(str(n), t) for n, t in enumerate(titles)]
    assert channels.numbered(uploads) == shows


def test_words_count_only_where_a_word_begins():
    channel = core.Channel("c", "n", None, 0, words=" ep , full  episode,")
    titles = ["EP 4", "Step 4", "The Full Episode", "keep", "Ep4"]
    assert [channel.has_words(t) for t in titles] == [True, False, True, False, True]


def test_a_playlist_that_runs_oldest_first_is_turned_around():
    page = [
        in_playlist(f"video{n:06}", f"E{n}", when)
        for n, when in enumerate(["15 years ago", "2 years ago", "2 years ago", "3 days ago"])
    ]
    page.insert(1, in_playlist("p" * 11, "[Private video]", ""))
    url = f"playlist?list={PL}"
    uploads, at_top = channels.read_playlist(RealYtDlp({url: page}), PL, 100)
    assert [u.title for u in uploads] == ["E3", "E2", "E1", "E0"] and not at_top
    assert sorted((u.published for u in uploads), reverse=True) == [u.published for u in uploads]
    assert channels.read_playlist(RealYtDlp({url: page[::-1]}), PL, 100)[1]


def test_the_podcasts_tab_is_read_and_may_be_missing():
    show = lockup(PL, "The show", "Updated today", "120 episodes", "PODCAST")
    ytdlp = RealYtDlp({f"channel/{CHANNEL}/podcasts": [show]})
    assert channels.read_lists(ytdlp, CHANNEL, "podcasts") == [SHOW]
    assert channels.read_lists(ytdlp, CHANNEL, "playlists") == []


def test_the_page_stands_in_for_a_feed_that_stays_broken(world):
    world.feed = FeedError("404")
    pages = [[world.upload(NEW), world.upload(OLD)], [world.upload("streamstrea")]]
    world.pages = [[replace(u, published=None) for u in page] for page in pages]
    world.check()
    assert not world.asked  # it was read an hour ago
    world.pass_hours(3)
    world.check()
    world.check()
    assert world.asked == ["page"]
    assert world.state(NEW) is State.WANTED
    assert world.state("streamstrea") is State.KNOWN  # nothing says whether it is new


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
