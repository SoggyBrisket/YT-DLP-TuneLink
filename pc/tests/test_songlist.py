"""Every song of an artist, from answers in the shape ytmusicapi documents."""

import threading

import pytest

from tunelink.core.model import Track
from tunelink.media import songlist
from tunelink.media.pages import Card, Catalog, Kind
from tunelink.media.songlist import SongListError, all_songs, once
from tunelink.media.ytdlp import Cancelled

ARTIST = Card(Kind.ARTIST, "UC1", "Oasis")


def song(id, title, seconds=200, artist="Oasis"):
    return {
        "videoId": id * 11,
        "title": title,
        "duration_seconds": seconds,
        "artists": [{"name": artist}],
        "isAvailable": True,
    }


class FakeMusic:
    """The page shows one album, and links to the full list, as for an artist with many."""

    def __init__(self):
        self.albums = {
            "A1": [song("a", "Hello"), song("b", "Wonderwall", 258)],
            "A2": [song("c", "Hello (Remastered)", 201), song("d", "Hello (Live)", 240)],
            "S1": [song("e", "Wonderwall", 259), song("f", "Round Are Way")],
        }
        self.asked = []
        self.broken = set()

    def get_artist(self, id):
        return {
            "name": "Oasis",
            "songs": {"results": [song("b", "Wonderwall", None), song("g", "A guest", None)]},
            "albums": {
                "browseId": "MPAD1",
                "params": "p",
                "results": [{"browseId": "A1", "title": "One"}],
            },
            "singles": {"results": [{"browseId": "S1", "title": "Single"}]},
        }

    def get_artist_albums(self, id, params, limit=100):
        assert (id, params, limit) == ("MPAD1", "p", None)
        if "list" in self.broken:
            raise KeyError("contents")
        return [{"browseId": "A1", "title": "One"}, {"browseId": "A2", "title": "Two"}]

    def get_album(self, id):
        self.asked.append(id)
        if id in self.broken:
            raise KeyError("contents")
        return {"title": id, "type": "Album", "tracks": self.albums[id]}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(songlist, "PAUSE", 0)


def titles(found):
    return [s.track.title for s in found.songs]


def test_an_artist_has_the_songs_of_all_albums_and_singles_once():
    music, seen = FakeMusic(), []
    found = all_songs(Catalog(ytmusic=music), ARTIST, lambda *p: seen.append(p))
    assert music.asked == ["A1", "A2", "S1"]
    assert titles(found) == ["Hello", "Wonderwall", "Hello (Live)", "Round Are Way", "A guest"]
    assert [s.others for s in found.songs[:2]] == [("yt:" + "c" * 11,), ("yt:" + "e" * 11,)]
    assert seen == [(0, 3), (1, 3), (2, 3)] and found.unread == ()


def test_one_broken_album_is_named_and_the_rest_is_there():
    music = FakeMusic()
    music.broken = {"A2", "list"}
    found = all_songs(Catalog(ytmusic=music), ARTIST)
    assert found.unread == ("more albums",) and "Hello (Live)" not in titles(found)
    music.broken = {"A2"}
    assert all_songs(Catalog(ytmusic=music), ARTIST).unread == ("Two",)


def test_it_gives_up_when_nothing_answers():
    music = FakeMusic()
    music.broken = {"A1", "A2", "S1"}
    with pytest.raises(SongListError):
        all_songs(Catalog(ytmusic=music), ARTIST)


def test_it_can_be_cancelled_between_albums():
    music, cancel = FakeMusic(), threading.Event()
    with pytest.raises(Cancelled):
        all_songs(Catalog(ytmusic=music), ARTIST, lambda n, _: n and cancel.set(), cancel)
    assert music.asked == ["A1"]


def test_an_album_keeps_songs_that_only_look_alike():
    music = FakeMusic()
    music.albums["A1"] = [song("a", "Interlude"), song("b", "Interlude"), song("a", "Interlude")]
    found = all_songs(Catalog(ytmusic=music), Card(Kind.ALBUM, "A1", "One"))
    assert [s.track.id[3] for s in found.songs] == ["a", "b"]


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("Song", "song (feat. Somebody)", True),
        ("Song", "Song - 2011 Remaster", True),
        ("Song", "Song (2011 Remastered Version)", True),
        ("Song", "Song (Acoustic)", False),
        ("Song", "Song (Somebody Remix)", False),
        ("Don't", "Don’t", True),
        ("Remastered", "Remaster", False),
    ],
)
def test_which_titles_are_the_same_song(one, other, same):
    tracks = [Track(f"yt:{n}", t, ("A",), None, 200_000) for n, t in enumerate((one, other))]
    assert len(once(tracks)) == (1 if same else 2)


def test_the_same_title_by_another_artist_is_another_song():
    assert len(once([Track("yt:1", "Intro", ("A",)), Track("yt:2", "Intro", ("B",))])) == 2
