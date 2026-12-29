"""Albums, artists and playlists, from answers in the shape ytmusicapi documents."""

import pytest

from tunelink.media.pages import Card, Catalog, Kind
from tunelink.media.service import Source, pasted_playlist
from tunelink.media.ytdlp import YtDlpError

PICTURE = [
    {"url": "https://lh3.googleusercontent.com/small"},
    {"url": "https://lh3.googleusercontent.com/big"},
]
BIG = PICTURE[1]["url"]


class FakeMusic:
    def search(self, query):
        artist = {"resultType": "artist", "browseId": "UC1", "artist": "Oasis"}
        return [
            # The top result names an artist in another way than the list below it does.
            {
                "resultType": "artist",
                "category": "Top result",
                "artists": [{"name": "Oasis", "id": "UC1"}],
            },
            {"resultType": "song", "videoId": "ZrOKjDZOtkA", "title": "Wonderwall"},
            {
                "resultType": "album",
                "browseId": "MPREb_1",
                "title": "Morning Glory",
                "artist": "Oasis",
                "year": "1995",
                "thumbnails": PICTURE,
            },
            {"resultType": "playlist", "browseId": "VLPL1", "title": "Britpop", "author": "Tate"},
            {"resultType": "profile", "browseId": "UC9", "title": "Someone"},
            artist,
        ]

    def get_album(self, id):
        assert id == "MPREb_1"
        song = {
            "title": "Hello",
            "artists": [{"name": "Oasis"}],
            "album": "Morning Glory",
            "duration_seconds": 201,
            "thumbnails": None,
        }
        return {
            "title": "Morning Glory",
            "type": "Album",
            "year": "1995",
            "thumbnails": PICTURE,
            "artists": [{"name": "Oasis"}],
            "tracks": [
                song | {"videoId": "aaaaaaaaaaa", "isAvailable": True},
                song | {"videoId": None, "isAvailable": False},
            ],
        }

    def get_artist(self, id):
        return {
            "name": "Oasis",
            "monthlyListeners": "29.1M",
            "songs": {
                "results": [
                    {
                        "videoId": "bbbbbbbbbbb",
                        "title": "Supersonic",
                        "artist": "Oasis",
                        "album": "Live",
                    }
                ]
            },
            "albums": {
                "results": [{"browseId": "MPREb_1", "title": "Morning Glory", "year": "1995"}]
            },
            "related": {"results": [{"browseId": "UC2", "title": "The Verve"}]},
        }


class FakeYtDlp:
    def flat_page(self, url, limit):
        if "PLprivate" in url:
            raise YtDlpError("ERROR: [youtube:tab] This playlist is private")
        self.url = url
        return {"title": "Road songs", "channel": "Tate", "entries": []}

    def flat_list(self, url, limit):
        self.url = url
        return [
            {"id": "ccccccccccc", "title": "A video", "channel": "Someone"},
            {"id": "PL-not-a-video"},
        ]


def test_search_groups_what_can_be_opened():
    shelves = Catalog(ytmusic=FakeMusic()).search("oasis")
    assert [(s.title, [c.title for c in s.cards]) for s in shelves] == [
        ("Artists", ["Oasis"]),
        ("Albums", ["Morning Glory"]),
        ("Playlists", ["Britpop"]),
    ]
    assert shelves[1].cards[0].subtitle == "Oasis · 1995"
    assert shelves[1].cards[0].thumbnail_url == BIG


def test_the_link_of_a_public_playlist_can_be_pasted():
    ytdlp = FakeYtDlp()
    catalog = Catalog(ytmusic=FakeMusic(), ytdlp=ytdlp)
    (shelf,) = catalog.search(
        " https://www.youtube.com/watch?v=ZrOKjDZOtkA&list=PLabcdefghij_1&index=2"
    )
    assert ytdlp.url.endswith("list=PLabcdefghij_1")
    (card,) = shelf.cards
    assert (card.kind, card.id, card.title, card.source) == (
        Kind.PLAYLIST, "PLabcdefghij_1", "Road songs", Source.YOUTUBE,
    )  # fmt: skip
    assert [t.title for t in catalog.open(card).tracks] == ["A video"]


def test_a_private_playlist_says_so():
    with pytest.raises(YtDlpError, match="public or unlisted"):
        Catalog(ytmusic=FakeMusic(), ytdlp=FakeYtDlp()).search(
            "youtube.com/playlist?list=PLprivate12345"
        )


@pytest.mark.parametrize(
    "text",
    [
        "oasis",
        "https://evil.com/playlist?list=PLabcdefghij_1",
        "https://youtube.com/playlist?list=WL",
        "https://music.youtube.com/playlist?list=LM",
        "https://youtube.com/watch?v=ZrOKjDZOtkA&list=RDZrOKjDZOtkA",
        "https://youtube.com/playlist?list=PLabcdefghij_1/../x",
        "http://[bad?list=PLabcdefghij_1",
    ],
)
def test_other_texts_are_searched_for(text):
    assert pasted_playlist(text) is None


def test_an_album_gives_its_songs_its_name_and_picture():
    page = Catalog(ytmusic=FakeMusic()).open(Card(Kind.ALBUM, "MPREb_1", "?"))
    assert (page.title, page.subtitle) == ("Morning Glory", "Album · Oasis · 1995")
    (track,) = page.tracks  # the unavailable one is left out
    assert (track.album, track.thumbnail_url, track.duration_ms) == ("Morning Glory", BIG, 201_000)


def test_an_artist_has_songs_and_more_to_open():
    page = Catalog(ytmusic=FakeMusic()).open(Card(Kind.ARTIST, "UC1", "Oasis"))
    assert page.tracks[0].artists == ("Oasis",) and page.tracks[0].album == "Live"
    assert [s.title for s in page.shelves] == ["Albums", "Fans also like"]


def test_a_youtube_playlist_is_read_with_ytdlp():
    ytdlp = FakeYtDlp()
    card = Card(Kind.PLAYLIST, "PL1", "Videos", source=Source.YOUTUBE)
    page = Catalog(ytdlp).open(card)
    assert ytdlp.url.endswith("playlist?list=PL1")
    assert (page.title, [t.title for t in page.tracks]) == ("Videos", ["A video"])
