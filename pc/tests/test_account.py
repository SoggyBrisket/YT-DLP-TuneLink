"""The account pages against made-up answers in YouTube's form. YouTube itself was not asked."""

import json
import logging
import subprocess
import sys
import threading
import time

import pytest
import requests

from tunelink.core.store import Store
from tunelink.media import account, feed
from tunelink.media.account import (
    EXPIRED,
    SIGNED_IN,
    SIGNED_OUT,
    Account,
    AccountError,
    SignIn,
    SignInCancelled,
    SignInExpired,
    parse_pasted,
)
from tunelink.media.pages import Card, Kind
from tunelink.media.service import Source

SECRET = "s3cr3t/PAPISID-value"
COOKIE = f"PREF=tz=Europe.Oslo&f4=4000; __Secure-3PAPISID={SECRET}; LOGIN_INFO=AFmm:QUQ3a%3D%3D"
COOKIES = {
    "PREF": "tz=Europe.Oslo&f4=4000",
    "__Secure-3PAPISID": SECRET,
    "LOGIN_INFO": "AFmm:QUQ3a%3D%3D",
}
URL = "https://music.youtube.com/youtubei/v1/browse?prettyPrint=false"
BASH = f"curl '{URL}' \\\n  -H 'accept: */*' \\\n  -b '{COOKIE}' \\\n  -H 'x-goog-authuser: 0' \\\n  --data-raw $'{{}}'"  # noqa: E501
CMD = (
    f'curl ^"{URL}^" ^\r\n  -H ^"accept: */*^" ^\r\n'
    f'  -b ^"{COOKIE.replace("%", "^%").replace("&", "^&")}^" ^\r\n'
    '  -H ^"x-goog-authuser: 0^" ^\r\n  --data-raw ^"^{^\\^"a^\\^":1^}^"'
)
FIREFOX = f"curl '{URL}' --compressed -X POST -H 'X-Goog-AuthUser: 0' -H 'Cookie: {COOKIE}'"
HEADERS = f"POST /youtubei/v1/browse HTTP/2\r\nHost: music.youtube.com\r\nCookie: {COOKIE}\r\nX-Goog-AuthUser: 0\r\n"  # noqa: E501
FETCH = f'fetch("{URL}", {{\n  "headers": {{\n    "cookie": "{COOKIE}",\n    "x-goog-authuser": "0"\n  }}}});'  # noqa: E501
PANE = f"accept\n*/*\ncookie\n{COOKIE}\nx-goog-authuser\n0\n"


@pytest.mark.parametrize("text", [BASH, CMD, FIREFOX, HEADERS, FETCH, PANE])
def test_every_way_of_copying_gives_the_same_sign_in(text):
    assert parse_pasted(text).cookies == COOKIES


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("hello", "isn't a copied"),
        (f"curl '{URL}' -H 'accept: */*'", "no sign-in in this copy"),
        (BASH.replace("authuser: 0", "authuser: 1"), "more than one Google account"),
        (BASH.replace(SECRET, ""), "damaged"),
    ],
)
def test_a_wrong_paste_says_what_to_do(text, says):
    with pytest.raises(AccountError, match=says) as e:
        parse_pasted(text)
    assert SECRET not in str(e.value)


def test_a_second_channel_is_kept():
    text = BASH.replace("-H 'accept", "-H 'x-goog-pageid: 1234' -H 'accept")
    assert parse_pasted(text).channel == "1234"


# --- YouTube Music, through the real ytmusicapi ---------------------------------------


def runs(*texts):
    return {"runs": [{"text": t} for t in texts]}


def tile(title, browse_id, page_type, subtitle):
    endpoint = {
        "browseId": browse_id,
        "browseEndpointContextSupportedConfigs": {
            "browseEndpointContextMusicConfig": {"pageType": f"MUSIC_PAGE_TYPE_{page_type}"}
        },
    }
    name = {"text": title, "navigationEndpoint": {"browseEndpoint": endpoint}}
    return {
        "musicTwoRowItemRenderer": {
            "title": {"runs": [name]},
            "subtitle": runs(*subtitle),
            "thumbnailRenderer": {
                "musicThumbnailRenderer": {"thumbnail": {"thumbnails": [{"url": "pic"}]}}
            },
        }
    }


def song_tile(title, video_id):
    item = tile(title, "x", "x", ("Song", " • ", "An Artist"))["musicTwoRowItemRenderer"]
    item["title"] = runs(title)
    item["navigationEndpoint"] = {"watchEndpoint": {"videoId": video_id}}
    return {"musicTwoRowItemRenderer": item}


def carousel(title, *items):
    header = {"musicCarouselShelfBasicHeaderRenderer": {"title": runs(title)}}
    return {"musicCarouselShelfRenderer": {"header": header, "contents": list(items)}}


def tabbed(section_list):
    tab = {"tabRenderer": {"content": {"sectionListRenderer": section_list}}}
    return {"contents": {"singleColumnBrowseResultsRenderer": {"tabs": [tab]}}}


HOME = tabbed(
    {
        "contents": [
            carousel(
                "Listen again",
                song_tile("A Song", "abcdefghijk"),
                tile("An Album", "MPREb_1", "ALBUM", ("Album", " • ", "2020")),
                tile("My Supermix", "VLRDTMAK5uy_super", "PLAYLIST", ("Mix for you",)),
            ),
            carousel(
                "Mixed for you",
                tile("My Supermix", "VLRDTMAK5uy_super", "PLAYLIST", ("Mix for you",)),
                tile("Discover Mix", "VLRDTMAK5uy_discover", "PLAYLIST", ("New music",)),
            ),
        ]
    }
)
LIBRARY = tabbed(
    {
        "contents": [
            {
                "gridRenderer": {
                    "items": [
                        {"musicTwoRowItemRenderer": {}},  # the "New playlist" tile
                        tile("Liked Music", "VLLM", "PLAYLIST", ("Auto playlist",)),
                        tile("Gym", "VLPLgym", "PLAYLIST", ("Me", " • ", "12 songs")),
                        tile("Episodes for Later", "VLSE", "PLAYLIST", ("Auto playlist",)),
                    ]
                }
            }
        ]
    }
)


def column(text, endpoint=None):
    name = runs(text)
    if endpoint:
        name["runs"][0]["navigationEndpoint"] = endpoint
    return {"musicResponsiveListItemFlexColumnRenderer": {"text": name}}


PLAY_SONG = {"watchEndpoint": {"videoId": "abcdefghijk"}}
PLAY = {
    "musicItemThumbnailOverlayRenderer": {
        "content": {"musicPlayButtonRenderer": {"playNavigationEndpoint": PLAY_SONG}}
    }
}
PLAYLIST = {
    "contents": {
        "twoColumnBrowseResultsRenderer": {
            "tabs": [
                {
                    "tabRenderer": {
                        "content": {
                            "sectionListRenderer": {
                                "contents": [
                                    {
                                        "musicResponsiveHeaderRenderer": {
                                            "title": runs("Gym"),
                                            "subtitle": runs("Playlist", " • ", "2020"),
                                            "secondSubtitle": runs("1 song"),
                                        }
                                    }
                                ]
                            }
                        }
                    }
                }
            ],
            "secondaryContents": {
                "sectionListRenderer": {
                    "contents": [
                        {
                            "musicPlaylistShelfRenderer": {
                                "contents": [
                                    {
                                        "musicResponsiveListItemRenderer": {
                                            "overlay": PLAY,
                                            "flexColumns": [
                                                column("Lift", PLAY_SONG),
                                                column("Someone"),
                                            ],
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                }
            },
        }
    }
}
MENU = {
    "actions": [
        {
            "openPopupAction": {
                "popup": {
                    "multiPageMenuRenderer": {
                        "header": {
                            "activeAccountHeaderRenderer": {
                                "accountName": runs("Sample Person"),
                                "accountPhoto": {"thumbnails": [{"url": "face"}]},
                            }
                        }
                    }
                }
            }
        }
    ]
}
QUEUE = {
    "contents": {
        "singleColumnMusicWatchNextResultsRenderer": {
            "tabbedRenderer": {
                "watchNextTabbedResultsRenderer": {
                    "tabs": [
                        {
                            "tabRenderer": {
                                "content": {
                                    "musicQueueRenderer": {
                                        "content": {
                                            "playlistPanelRenderer": {
                                                "contents": [
                                                    {
                                                        "playlistPanelVideoRenderer": {
                                                            "videoId": "abcdefghijk",
                                                            "title": runs("In the mix"),
                                                            "lengthText": runs("3:20"),
                                                            "longBylineText": runs("Someone"),
                                                            "menu": {"menuRenderer": {"items": []}},
                                                            "navigationEndpoint": {
                                                                "watchEndpoint": {
                                                                    "videoId": "abcdefghijk",
                                                                    "playlistId": "RDx",
                                                                }
                                                            },
                                                        }
                                                    }
                                                ]
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    ]
                }
            }
        }
    }
}
SIGNED_OUT_PAGE = {
    "responseContext": {
        "serviceTrackingParams": [
            {"service": "GFEEDBACK", "params": [{"key": "logged_in", "value": "0"}]}
        ]
    }
}


class Web:
    """Stands in for the network below ytmusicapi."""

    def __init__(self):
        self.answers = {
            "account_menu": MENU, "FEmusic_home": HOME,
            "FEmusic_liked_playlists": LIBRARY, "next": QUEUE, "VLPLgym": PLAYLIST,
        }  # fmt: skip
        self.status = 200
        self.asked = []
        self.private = set()  # what a visitor is refused

    def signed(self):
        """What was asked for with the sign-in."""
        return [what for what, headers, _ in self.asked if "cookie" in headers]

    def request(self, session, method, url, **options):
        response = requests.Response()
        response.status_code, response.reason = self.status, "made up"
        if method.upper() == "GET":
            assert "cookie" not in {k.lower() for k in options["headers"]}
            response._content = b""
            return response
        endpoint = url.partition("?")[0].rpartition("/")[2]
        what = options["json"].get("browseId", endpoint)
        self.asked.append((what, options["headers"], options["json"]))
        response._content = json.dumps(self.answers[what]).encode()
        if what in self.private and "cookie" not in options["headers"]:
            response.status_code = 404
            response._content = b'{"error": {"message": "Requested entity was not found."}}'
        return response


@pytest.fixture
def web(monkeypatch):
    web = Web()
    monkeypatch.setattr(
        requests.Session, "request", lambda s, m, u, **options: web.request(s, m, u, **options)
    )
    return web


@pytest.fixture
def file(tmp_path):
    return tmp_path / "account.bin"


@pytest.fixture
def signed_in(web, file):
    a = Account(file, feed=lambda *_: [])
    a.sign_in(BASH)
    return a


def test_signing_in_is_kept_and_signing_out_leaves_nothing(signed_in, file):
    assert (signed_in.state, signed_in.name) == (SIGNED_IN, "Sample Person")
    again = Account(file)
    assert (again.state, again.name, again._sign_in.cookies) == (
        SIGNED_IN, "Sample Person", COOKIES,
    )  # fmt: skip
    signed_in.sign_out()
    assert (signed_in.state, signed_in.name) == (SIGNED_OUT, None)
    assert list(file.parent.iterdir()) == []
    with pytest.raises(AccountError, match="not signed in"):
        signed_in.home(Source.YOUTUBE_MUSIC)


def test_the_phone_can_bring_its_own_store(web):
    class Memory:
        saved = None

        def load(self):
            return self.saved

        def save(self, secret):
            self.saved = secret

        def clear(self):
            self.saved = None

    store = Memory()
    Account(store, pages=Memory()).sign_in(HEADERS)
    again = Account(store, pages=Memory())
    assert (again.state, again._sign_in.cookies) == (SIGNED_IN, COOKIES)
    again.sign_out()
    assert store.saved is None and Account(store, pages=Memory()).state == SIGNED_OUT


def test_cookies_alone_are_enough_to_sign_in():
    assert parse_pasted(COOKIE).cookies == COOKIES  # what a phone's WebView gives


def test_music_home(signed_in):
    mixes, playlists, again = signed_in.home(Source.YOUTUBE_MUSIC)
    assert mixes.title == "Your mixes"
    assert [(c.kind, c.id, c.title) for c in mixes.cards] == [
        (Kind.MIX, "RDTMAK5uy_super", "My Supermix"),
        (Kind.MIX, "RDTMAK5uy_discover", "Discover Mix"),
    ]
    assert [(c.id, c.title) for c in playlists.cards] == [("LM", "Liked Music"), ("PLgym", "Gym")]
    assert again.title == "Listen again"
    assert [(c.kind, c.id) for c in again.cards] == [(Kind.ALBUM, "MPREb_1")]
    assert [(t.id, t.title) for t in again.tracks] == [("yt:abcdefghijk", "A Song")]


def test_a_mix_opens_with_its_songs(signed_in, web):
    page = signed_in.open(Card(Kind.MIX, "RDTMAK5uy_super", "My Supermix"))
    (track,) = page.tracks
    assert (track.title, track.artists, track.duration_ms) == ("In the mix", ("Someone",), 200_000)
    _, headers, body = web.asked[-1]
    assert body["playlistId"] == "RDTMAK5uy_super"
    assert headers["cookie"] == COOKIE and headers["authorization"].startswith("SAPISIDHASH 1")


@pytest.mark.parametrize("how", ["refused", "visitor"])
def test_an_ended_sign_in_is_noticed(signed_in, web, how):
    if how == "refused":
        web.status = 401
    else:
        web.answers["FEmusic_home"] = SIGNED_OUT_PAGE
    with pytest.raises(SignInExpired):
        signed_in.home(Source.YOUTUBE_MUSIC)
    assert signed_in.state == EXPIRED
    web.status, web.answers["FEmusic_home"] = 200, HOME
    signed_in.sign_in(BASH)
    assert signed_in.state == SIGNED_IN


def test_a_refused_sign_in_is_not_kept(web, file):
    web.status = 401
    a = Account(file)
    with pytest.raises(SignInExpired):
        a.sign_in(BASH)
    assert a.state == SIGNED_OUT and not file.exists()


def test_the_account_can_only_be_read(signed_in):
    for change in (
        lambda c: c.rate_playlist("PLgym", "LIKE"),
        lambda c: c.create_playlist("x", "y"),
        lambda c: c.delete_playlist("PLgym"),
        lambda c: c.add_playlist_items("PLgym", ["abcdefghijk"]),
    ):
        with pytest.raises(PermissionError):
            change(signed_in._client)


def test_an_answer_that_makes_no_sense_stays_out_of_the_log(signed_in, web, caplog):
    web.answers["FEmusic_home"] = {"contents": {"private": "my own playlist"}}
    with caplog.at_level(logging.DEBUG), pytest.raises(AccountError, match="understood") as e:
        signed_in.home(Source.YOUTUBE_MUSIC)
    logging.getLogger("x").warning("as Tasks does", exc_info=e.value)
    assert "my own playlist" not in caplog.text and SECRET not in caplog.text
    assert SECRET not in repr(signed_in._sign_in)


def test_the_library_never_holds_the_sign_in(signed_in, tmp_path):
    store = Store(tmp_path / "library.db")
    signed_in.home(Source.YOUTUBE_MUSIC)
    store.close()
    for path in tmp_path.glob("library.db*"):
        assert SECRET.encode() not in path.read_bytes()


def test_firefox_is_read_again_when_its_sign_in_changed(web, file, monkeypatch):
    values = iter(["one", "two", "three"])

    def firefox():
        return SignIn({**COOKIES, "__Secure-3PAPISID": next(values)}, firefox=True)

    monkeypatch.setattr(account, "_from_firefox", firefox)
    Account(file).sign_in_firefox()
    assert b"one" not in file.read_bytes()
    a = Account(file)  # after a restart
    real = web.request

    def ended_once(session, method, url, **options):
        web.status = 401 if "two" in options["headers"].get("cookie", "") else 200
        return real(session, method, url, **options)

    web.request = ended_once
    assert a.home(Source.YOUTUBE_MUSIC) and a.state == SIGNED_IN
    assert "three" in web.asked[-1][1]["cookie"]


# --- YouTube, through the real yt-dlp ---------------------------------------------------


def lockup(id, title):
    return {
        "lockupViewModel": {
            "contentId": id,
            "contentType": "LOCKUP_CONTENT_TYPE_PLAYLIST",
            "metadata": {"lockupMetadataViewModel": {"title": {"content": title}}},
        }
    }


def video(id, title):
    return {"videoRenderer": {"videoId": id, "title": runs(title), "lengthText": runs("3:20")}}


def grid(browse_id, *items):
    contents = [{"richItemRenderer": {"content": i}} for i in items]
    tab = {
        "selected": True,
        "tabIdentifier": browse_id,
        "content": {"richGridRenderer": {"contents": contents}},
    }
    return {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": tab}]}}}


@pytest.fixture
def youtube(monkeypatch):
    """Answers the pages yt-dlp asks for, and returns the cookies that came with them."""
    from yt_dlp.extractor.youtube import YoutubeTabIE

    pages, seen = {}, []

    def page(self, url, *args, **kwargs):
        seen.append({n: c.value for n, c in self._get_cookies(url).items()})
        config = json.dumps({"INNERTUBE_CONTEXT": {"client": {"clientName": "WEB"}}})
        data = json.dumps(pages[url.partition("?")[0].rpartition("/")[2]])
        html = f"<script>ytcfg.set({config});</script><script>var ytInitialData = {data};</script>"
        return html, None

    monkeypatch.setattr(YoutubeTabIE, "_download_webpage_handle", page)
    return pages, seen


def test_youtube_home(web, file, youtube):
    pages, seen = youtube
    pages["playlists"] = grid("FEplaylist_aggregation", lockup("PLcook", "Cooking"))
    pages["recommended"] = grid(
        "FEwhat_to_watch",
        video("abcdefghijk", "A video"),
        lockup("RDMMabcdefghijk", "My Mix"),
        lockup("RDabcdefghijk", "Mix – Someone"),
    )
    a = Account(file, feed=account.feed_in_process)
    a.sign_in(BASH)
    mixes, playlists = a.home(Source.YOUTUBE)
    assert [(c.kind, c.id, c.title) for c in mixes.cards] == [
        (Kind.MIX, "RDMMabcdefghijk", "My Mix"),
        (Kind.MIX, "RDabcdefghijk", "Mix – Someone"),
    ]
    assert [c.id for c in playlists.cards] == ["LL", "WL", "PLcook"]
    assert all(c.source is Source.YOUTUBE for c in (*mixes.cards, *playlists.cards))
    for name in ("__Secure-3PAPISID", "LOGIN_INFO"):  # yt-dlp sets PREF itself
        assert seen[0][name] == COOKIES[name]


def test_a_youtube_mix_is_opened_through_its_first_song(web, file):
    asked = []

    def entries(_, url, limit):
        asked.append((url, limit))
        return [{"id": "abcdefghijk", "title": "V", "duration": 12.0}]

    a = Account(file, feed=entries)
    a.sign_in(BASH)
    page = a.open(Card(Kind.MIX, "RDMMabcdefghijk", "My Mix", source=Source.YOUTUBE))
    assert [t.title for t in page.tracks] == ["V"]
    a.open(Card(Kind.PLAYLIST, "WL", "Watch later", source=Source.YOUTUBE))
    assert asked == [
        ("https://www.youtube.com/watch?v=abcdefghijk&list=RDMMabcdefghijk", 50),
        ("https://www.youtube.com/playlist?list=WL", 2000),
    ]
    odd = a.open(Card(Kind.MIX, "RDGMEMx", "Another", source=Source.YOUTUBE))
    assert [t.title for t in odd.tracks] == ["In the mix"]  # YouTube Music opens the rest


def test_the_separate_program_gets_the_sign_in_only_through_stdin(web, file, tmp_path):
    """A stand-in for yt-dlp in the update folder reports how it was started."""
    package = tmp_path / "components" / "yt_dlp"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "import json, os, sys\n"
        "class YoutubeDL:\n"
        "    def __init__(self, options): self.cookies = options['cookiefile'].read()\n"
        "    def __enter__(self): return self\n"
        "    def __exit__(self, *a): pass\n"
        "    def extract_info(self, url, download):\n"
        "        started = json.dumps([sys.orig_argv, dict(os.environ)])\n"
        "        return {'entries': [{'id': self.cookies, 'title': started}]}\n"
        "class utils:\n"
        "    class YoutubeDLError(Exception): pass\n"
    )
    a = Account(file, lambda: package.parent)
    s = SignIn(COOKIES)
    (entry,) = a._run_feed(s, "https://www.youtube.com/feed/playlists", 5)
    assert f"\t__Secure-3PAPISID\t{SECRET}\n" in entry["id"]
    assert SECRET not in entry["title"] and "tunelink.media.feed" in entry["title"]


def test_yt_dlps_word_that_the_sign_in_ended_is_understood(monkeypatch):
    import yt_dlp

    class Ended(yt_dlp.YoutubeDL):
        def extract_info(self, *a, **k):
            self.report_warning("The provided YouTube account cookies are no longer valid.")
            return {"entries": []}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Ended)
    request = {"cookies": account._cookie_file(COOKIES), "url": "x", "limit": 1}
    assert feed.read(request)["ended"] is True


# --- the sign-in is used only when it is required ----------------------------------------

GYM = Card(Kind.PLAYLIST, "PLgym", "Gym")
VIDEOS = Card(Kind.PLAYLIST, "PLcook", "Cooking", source=Source.YOUTUBE)


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def signed_feeds():
    """The YouTube addresses asked for, and if the sign-in went along."""
    return []


@pytest.fixture
def start(web, file, clock, signed_feeds):
    """Starts the app, as often as wanted, with the same files."""

    def entries(s, url, limit):
        signed_feeds.append((url.rpartition("/")[2], bool(s.cookies)))
        if "recommended" in url:
            return [{"id": "RDMMabcdefghijk", "ie_key": "YoutubeTab", "title": "My Mix"}]
        return [{"id": "abcdefghijk", "title": "V"}]

    a = Account(file, clock=clock, feed=entries)
    a.sign_in(BASH)
    web.asked.clear()
    return lambda: Account(file, clock=clock, feed=entries)


def test_starting_asks_nothing_and_a_page_is_asked_for_once_a_day(start, web, clock):
    a = start()
    assert a.saved_home(Source.YOUTUBE_MUSIC) is None
    assert web.asked == []

    first = a.home(Source.YOUTUBE_MUSIC)
    once = ["FEmusic_home", "FEmusic_liked_playlists"]
    assert web.signed() == once
    read_at = clock.now

    clock.now += 23 * 3600
    a = start()
    assert a.home(Source.YOUTUBE_MUSIC) == first
    saved = a.saved_home(Source.YOUTUBE_MUSIC)
    assert (saved.content, saved.at) == (first, read_at)
    assert web.signed() == once

    a.home(Source.YOUTUBE_MUSIC, refresh=True)
    assert web.signed() == once * 2
    clock.now += 25 * 3600
    assert a.saved_home(Source.YOUTUBE_MUSIC).content == first  # shown while the new one loads
    assert web.signed() == once * 2
    a.home(Source.YOUTUBE_MUSIC)
    assert web.signed() == once * 3


def test_the_youtube_page_is_kept_too(start, web, signed_feeds):
    first = start().home(Source.YOUTUBE)
    assert signed_feeds == [("playlists", True), ("recommended", True)]
    assert start().home(Source.YOUTUBE) == first
    assert len(signed_feeds) == 2 and web.signed() == []


def test_a_public_playlist_is_opened_without_the_sign_in(start, web, signed_feeds):
    a = start()
    page = a.open(GYM)
    assert [(t.title, t.artists) for t in page.tracks] == [("Lift", ("Someone",))]
    assert [t.title for t in a.open(VIDEOS).tracks] == ["V"]
    assert [what for what, _, _ in web.asked] == ["VLPLgym"] and web.signed() == []
    assert signed_feeds == [("playlist?list=PLcook", False)]
    assert start().open(GYM) == page == start().saved_page(GYM).content
    assert len(web.asked) == 1


def test_a_private_playlist_needs_the_sign_in_once(start, web):
    web.private.add("VLPLgym")
    a = start()
    assert a.open(GYM).tracks
    assert web.signed() == ["VLPLgym"] and len(web.asked) == 2
    a.open(GYM)
    assert len(web.asked) == 2


def test_a_private_youtube_playlist_needs_the_sign_in(web, file):
    asked = []

    def entries(s, url, limit):
        asked.append(bool(s.cookies))
        if not s.cookies:
            raise AccountError("The playlist does not exist.")
        return [{"id": "abcdefghijk", "title": "V"}]

    a = Account(file, feed=entries)
    a.sign_in(BASH)
    assert a.open(VIDEOS).tracks and asked == [False, True]


@pytest.mark.parametrize("id", ["LM", "LL", "WL", "RDMMabcdefghijk", "RDTMAK5uy_super"])
def test_what_is_made_for_the_person_is_not_asked_for_as_a_visitor(start, web, signed_feeds, id):
    """A visitor would get other songs under the same id."""
    kind = Kind.MIX if id.startswith("RD") else Kind.PLAYLIST
    web.answers["VLLM"] = PLAYLIST
    source = Source.YOUTUBE_MUSIC if id in ("LM", "RDTMAK5uy_super") else Source.YOUTUBE
    start().open(Card(kind, id, "x", source=source))
    assert len(web.signed()) + len(signed_feeds) == 1
    assert len(web.asked) == len(web.signed()) and all(signed for _, signed in signed_feeds)


@pytest.mark.parametrize("trouble", ["offline", "too much"])
def test_the_sign_in_is_not_tried_when_youtube_is_the_trouble(start, web, monkeypatch, trouble):
    if trouble == "too much":
        web.status = 429
    else:

        def offline(session, method, url, **options):
            web.asked.append((url, options["headers"], None))
            raise requests.ConnectionError

        web.request = offline
    a = start()
    with pytest.raises(AccountError, match="slow down|reach"):
        a.open(GYM)
    assert web.signed() == [] and a.state == SIGNED_IN


def test_stopping_a_visitors_request_does_not_start_a_signed_in_one(web, file, tmp_path):
    package = tmp_path / "components" / "yt_dlp"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("import sys; sys.exit(1)")  # as if it was killed
    a = Account(file, lambda: package.parent)
    a.sign_in(BASH)
    real, started = a._feed, []
    a._feed = lambda s, *rest: (started.append(bool(s.cookies)), real(s, *rest))[1]
    with pytest.raises(AccountError):
        a.open(VIDEOS)
    assert started == [False]


def test_an_ended_sign_in_is_not_used_again_by_itself(start, web, clock):
    a = start()
    shelves = a.home(Source.YOUTUBE_MUSIC)
    clock.now += 25 * 3600
    web.status = 401
    with pytest.raises(SignInExpired):
        a.home(Source.YOUTUBE_MUSIC)
    asked = len(web.asked)
    with pytest.raises(SignInExpired):
        a.home(Source.YOUTUBE_MUSIC)
    assert len(web.asked) == asked
    assert a.saved_home(Source.YOUTUBE_MUSIC).content == shelves
    with pytest.raises(SignInExpired):
        a.home(Source.YOUTUBE_MUSIC, refresh=True)
    assert len(web.asked) == asked + 1


def test_pressing_refresh_twice_asks_once(start, web, clock):
    a = start()
    real, waiting, go = web.request, threading.Event(), threading.Event()

    def slow(*args, **options):
        waiting.set()
        go.wait(5)
        clock.now += 1
        return real(*args, **options)

    web.request = slow
    presses = [threading.Thread(target=a.home, args=(Source.YOUTUBE_MUSIC, True)) for _ in range(2)]
    presses[0].start()
    waiting.wait(5)
    presses[1].start()
    time.sleep(0.1)  # let the second one start waiting
    go.set()
    for press in presses:
        press.join(5)
    assert web.signed() == ["FEmusic_home", "FEmusic_liked_playlists"]


def test_saved_pages_are_private_and_go_with_the_account(start, web, file):
    a = start()
    a.home(Source.YOUTUBE_MUSIC)
    a.open(GYM)
    assert {p.name for p in file.parent.iterdir()} == {"account.bin", "account-pages.bin"}
    a.sign_in(BASH)  # perhaps to another account
    assert a.saved_home(Source.YOUTUBE_MUSIC) is None
    a.home(Source.YOUTUBE_MUSIC)
    a.sign_out()
    assert list(file.parent.iterdir()) == []
    assert a.saved_home(Source.YOUTUBE_MUSIC) is None and a.saved_page(GYM) is None


def test_a_page_that_arrives_after_signing_out_is_not_saved(start, web, file):
    a = start()
    real = web.request

    def sign_out_meanwhile(session, method, url, **options):
        if options.get("json", {}).get("browseId") == "FEmusic_liked_playlists":
            a.sign_out()
        return real(session, method, url, **options)

    web.request = sign_out_meanwhile
    a.home(Source.YOUTUBE_MUSIC)
    assert list(file.parent.iterdir()) == []


def test_a_damaged_copy_is_read_again(start, web, file):
    start().home(Source.YOUTUBE_MUSIC)
    file.with_name("account-pages.bin").write_bytes(b"rubbish")
    a = start()
    assert a.state == SIGNED_IN and a.saved_home(Source.YOUTUBE_MUSIC) is None
    assert a.home(Source.YOUTUBE_MUSIC)


def test_network_trouble_is_told_from_a_refusal():
    from yt_dlp.networking.exceptions import TransportError
    from yt_dlp.utils import DownloadError, ExtractorError

    def failed(cause):
        inner = ExtractorError("Unable to download API page", cause=cause)
        return DownloadError(str(inner), (type(inner), inner, None))

    assert feed._is_trouble(failed(TransportError("no route")))
    assert feed._is_trouble(DownloadError("Sign in to confirm you're not a bot"))
    assert not feed._is_trouble(DownloadError("The playlist does not exist."))


# --- the sign-in window -------------------------------------------------------------


def window_that(monkeypatch, tmp_path, code):
    """Another program in place of the window. It gets the folder like the real one."""
    program = tmp_path / "window.py"
    program.write_text(f"import json, sys, time\n{code}")
    real = subprocess.Popen
    monkeypatch.setattr(
        account.subprocess,
        "Popen",
        lambda args, **options: real([sys.executable, str(program), *args[3:]], **options),
    )


def answer(**content):
    return f"print(json.dumps({content!r}))"


def browser_files(file):
    return [p.name for p in file.with_name("account-browser").glob("*")]


def test_the_window_signs_in_and_keeps_its_browser_until_signing_out(
    web, file, tmp_path, monkeypatch
):
    old = file.with_name("account-browser")
    old.mkdir()
    (old / "somebody").touch()  # left behind, and not to be signed in as
    code = "open(sys.argv[1] + '/browser', 'w').close();"
    cookies = {**COOKIES, "bad name": "x"}
    window_that(monkeypatch, tmp_path, code + answer(status="signed_in", cookies=cookies))
    a, steps = Account(file), []
    a.sign_in_window(lambda: steps.append(a.state))
    assert (a.state, a._sign_in.cookies, steps) == (SIGNED_IN, COOKIES, ["signed_out"])
    assert browser_files(file) == ["browser"]
    assert Account(file).state == SIGNED_IN and browser_files(file) == ["browser"]
    a.sign_out()
    assert not old.exists()


def ends_for(web, value):
    """YouTube no longer accepts this value of the sign-in."""
    real = web.request

    def request(session, method, url, **options):
        web.status = 401 if value in options["headers"].get("cookie", "") else 200
        return real(session, method, url, **options)

    web.request = request


def signed_in_by_window(monkeypatch, tmp_path, file, renewal):
    first = answer(status="signed_in", cookies=COOKIES)
    note = "open(sys.argv[-1] + '/renewals', 'a').write('x')"
    code = f"if sys.argv[1] == '--renew':\n {note}; {renewal}\nelse:\n {first}"
    window_that(monkeypatch, tmp_path, code)
    Account(file).sign_in_window()
    return Account(file)  # after a restart


def renewals(file):
    path = file.with_name("account-browser") / "renewals"
    return len(path.read_text()) if path.exists() else 0


def test_an_ended_sign_in_is_renewed_by_its_browser(web, file, tmp_path, monkeypatch):
    new = {**COOKIES, "__Secure-3PAPISID": "renewed"}
    a = signed_in_by_window(monkeypatch, tmp_path, file, answer(status="signed_in", cookies=new))
    assert a.home(Source.YOUTUBE_MUSIC) and renewals(file) == 0  # only when it is needed
    ends_for(web, COOKIES["__Secure-3PAPISID"])
    assert a.home(Source.YOUTUBE_MUSIC, refresh=True)
    assert (a.state, a.name, renewals(file)) == (SIGNED_IN, "Sample Person", 1)
    again = Account(file)
    assert again._sign_in.cookies == new and again.saved_home(Source.YOUTUBE_MUSIC)
    assert again.home(Source.YOUTUBE_MUSIC, refresh=True) and renewals(file) == 1


@pytest.mark.parametrize(
    "status, error, state",
    [("closed", SignInExpired, EXPIRED), ("slow", AccountError, SIGNED_IN)],
)
def test_a_renewal_that_fails(web, file, tmp_path, monkeypatch, status, error, state):
    a = signed_in_by_window(monkeypatch, tmp_path, file, answer(status=status))
    ends_for(web, COOKIES["__Secure-3PAPISID"])
    with pytest.raises(error):
        a.home(Source.YOUTUBE_MUSIC)
    assert a.state == state and renewals(file) == 1
    if state == EXPIRED:  # not again by itself
        with pytest.raises(SignInExpired):
            a.home(Source.YOUTUBE_MUSIC)
        assert renewals(file) == 1


def test_a_tied_sign_in_makes_way_for_an_ordinary_one(web, file, tmp_path, monkeypatch):
    """Google would go straight on with the tied one if the window still knew it."""
    tied = {**COOKIES, "__Secure-1PSIDRTS": "x"}
    window_that(monkeypatch, tmp_path, answer(status="signed_in", cookies=tied))
    Account(file).sign_in_window()
    a = Account(file)
    assert a.is_bound and "tied" in a.history[0][1]
    (file.with_name("account-browser") / "old").touch()
    window_that(monkeypatch, tmp_path, answer(status="signed_in", cookies=COOKIES))
    a.sign_in_window()
    assert not a.is_bound and browser_files(file) == []
    (file.with_name("account-browser") / "kept").touch()
    a.sign_in_window()
    assert browser_files(file) == ["kept"]


def test_the_history_says_why_and_goes_with_the_account(web, file, tmp_path, monkeypatch, clock):
    asks = answer(status="closed", detail="accounts.google.com asks for you")
    a = signed_in_by_window(monkeypatch, tmp_path, file, asks)
    ends_for(web, COOKIES["__Secure-3PAPISID"])
    for _ in range(2):
        with pytest.raises(SignInExpired):
            a.home(Source.YOUTUBE_MUSIC, refresh=True)
    said = [what for _, what in Account(file).history]
    assert said[:3] == [
        "Signed in", "Ended: YouTube refused it", "Ended: accounts.google.com asks for you",
    ]  # fmt: skip
    assert len(said) <= 12
    a.sign_out()
    assert a.history == [] and not file.exists()


def test_the_phone_tells_a_slow_renewal_from_an_ended_sign_in(start, web):
    a = start()
    ends_for(web, COOKIES["__Secure-3PAPISID"])
    with pytest.raises(SignInExpired):
        a.home(Source.YOUTUBE_MUSIC)
    a.not_renewed("the page took too long", ended=False)
    assert a.state == SIGNED_IN
    a.not_renewed("accounts.google.com asks for you", ended=True)
    assert a.state == EXPIRED and "asks for you" in a.history[-1][1]


def test_the_phone_brings_a_renewed_sign_in(start, web):
    a = start()
    ends_for(web, COOKIES["__Secure-3PAPISID"])
    with pytest.raises(SignInExpired):
        a.home(Source.YOUTUBE_MUSIC)
    a.renew("; ".join(f"{k}={v}" for k, v in {**COOKIES, "__Secure-3PAPISID": "new"}.items()))
    assert a.home(Source.YOUTUBE_MUSIC) and (a.state, a.name) == (SIGNED_IN, "Sample Person")


@pytest.mark.parametrize(
    "code, error, says",
    [
        (answer(status="closed"), SignInCancelled, "cancelled"),
        (answer(status="refused"), AccountError, "Google didn't allow"),
        (answer(status="missing"), AccountError, "WebView2"),
        (answer(status="slow"), AccountError, "too long"),
        (answer(status="signed_in", cookies={}), AccountError, "didn't work"),
        ("sys.exit(3)", AccountError, "didn't work"),
    ],
)
def test_a_window_without_a_sign_in_changes_nothing(
    web, file, tmp_path, monkeypatch, code, error, says
):
    window_that(monkeypatch, tmp_path, code)
    a = Account(file)
    with pytest.raises(error, match=says):
        a.sign_in_window()
    assert a.state == SIGNED_OUT and not file.exists() and not web.asked
    assert not file.with_name("account-browser").exists()


def test_cancelling_closes_the_window(web, file, tmp_path, monkeypatch):
    window_that(monkeypatch, tmp_path, f"sys.stdin.read(); {answer(status='closed')}")
    a, ended = Account(file), []

    def sign_in():
        with pytest.raises(SignInCancelled):
            a.sign_in_window()
        ended.append(True)

    thread = threading.Thread(target=sign_in)
    thread.start()
    while not a._window:
        time.sleep(0.01)
    a.cancel_sign_in()
    thread.join(5)
    assert ended and a.state == SIGNED_OUT


def test_an_answer_after_cancelling_is_thrown_away(file):
    class Slow:
        def __init__(self, _):
            pass

        def get_account_info(self):
            a.cancel_sign_in()
            return {"accountName": "Somebody"}

    a = Account(file, music=Slow)
    with pytest.raises(SignInCancelled):
        a.sign_in(BASH)
    assert a.state == SIGNED_OUT and not file.exists()


def test_a_long_copy_is_read_quickly():
    """It once took minutes, in which the whole app stood still."""
    started = time.monotonic()
    with pytest.raises(AccountError, match="no sign-in"):
        parse_pasted("youtube.com " + "a" * 1_000_000)
    assert parse_pasted("a" * 1_000_000 + "\n" + BASH).cookies == COOKIES
    assert time.monotonic() - started < 2


def test_the_window_stays_on_googles_pages():
    from tunelink.ui.signin_window import START, is_google, is_refusal

    for good in (START, "https://accounts.google.co.uk/x", "https://consent.youtube.com/m"):
        assert is_google(good)
    for bad in (
        "http://accounts.google.com/",
        "https://google.com.example.org/",
        "https://notyoutube.com/",
        "https://accounts.google.com@example.org/",
        "file:///c:/x",
        "https://[",
    ):
        assert not is_google(bad)
    assert is_refusal("https://accounts.google.com/v3/signin/rejected?rrk=46")
    assert not is_refusal("https://accounts.google.com/v3/signin/identifier?x=/signin/rejected")
