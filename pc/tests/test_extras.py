"""Covers, details and lyrics: finding, keeping, and bringing them from a paired device."""

import hashlib
import json
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest
import requests
from mutagen.mp4 import MP4
from simulated import wait_for
from test_link import Device
from ytmusicapi.models.lyrics import LyricLine

from tunelink.core import lyrics as words
from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track
from tunelink.core.store import SCHEMA_VERSION, Store
from tunelink.link import session as link
from tunelink.link.stream import SocketStream
from tunelink.media import extras as extras_module
from tunelink.media import service as service_module
from tunelink.media.covers import MAX_COVER, CoverFolder
from tunelink.media.extras import Extras
from tunelink.media.finder import ALL, COVER, DETAILS, LYRICS, Finder, Found, search_names
from tunelink.media.service import MediaFolder, MediaService
from tunelink.media.tags import write_tags

VECTORS = Path(__file__).parents[2] / "protocol" / "lyrics-vectors.json"
TONE = Path(__file__).parent / "data" / "tone.m4a"  # one second, in pieces like YouTube's
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 200
SONG = Track("yt:abcdefghijk", "Song", ("Ann",), duration_ms=61_000)
ALBUM_ART = "https://lh3.googleusercontent.com/abc=w60-h60-l90-rj"
PAGE = {
    "tracks": [
        {
            "videoId": "abcdefghijk", "title": "Song", "year": "1999",
            "artists": [{"name": "Somebody else"}], "album": {"name": "LP"},
            "thumbnail": [{"url": ALBUM_ART}],
        }
    ],
    "lyrics": "MPLY1",
}  # fmt: skip


class Music:
    def __init__(self, page=PAGE, lyrics=None):
        self.page, self.lyrics, self.asked = page, lyrics, []

    def get_watch_playlist(self, videoId, limit):
        self.asked.append(videoId)
        if isinstance(self.page, Exception):
            raise self.page
        return self.page

    def get_lyrics(self, id, timestamps):
        if isinstance(self.lyrics, Exception):
            raise self.lyrics
        return self.lyrics


class Answer:
    def __init__(self, status, body=b""):
        self.status_code, self._body = status, body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, size):
        return (self._body[n : n + size] for n in range(0, len(self._body), size))

    def json(self):
        return json.loads(self._body)


class Web:
    def __init__(self, answers=None):
        self.answers, self.asked = answers or {}, []

    def get(self, url, params=None, **_):
        self.asked.append((url, params))
        found = self.answers.get(url, Answer(404))
        if isinstance(found, Exception):
            raise found
        return found


BIG_ART = ALBUM_ART.replace("w60-h60", "w544-h544")


# --- lyrics as text -----------------------------------------------------------------


def test_lyrics_vectors():
    vectors = json.loads(VECTORS.read_text("utf-8"))
    for v in vectors["timed"]:
        assert Lyrics(v["text"], True).lines() == [tuple(line) for line in v["lines"]]
    for v in vectors["accepted"]:
        got = words.checked(Lyrics(v["text"], v["timed"], v["source"]))
        assert (got is not None) == v["ok"], v


def test_lrc_from_the_web():
    lrc = "[ar: Ann]\r\n[00:10.5][01:00.123] Chorus \r\n[00:01.00]Verse\n"
    assert words.from_lrc(lrc).text == "[00:01.00]Verse\n[00:10.50]Chorus\n[01:00.12]Chorus"
    assert words.from_lrc("no times at all") is None
    assert words.plain("x" * words.MAX_BYTES).text and words.plain("x" * 20481) is None


# --- finding ------------------------------------------------------------------------


def test_everything_from_youtube_music():
    timed = {
        "lyrics": [LyricLine("La", 1500, 3000, 1), LyricLine("Li", 3000, 4000, 2)],
        "source": "Source: Musixmatch", "hasTimestamps": True,
    }  # fmt: skip
    web = Web({BIG_ART: Answer(200, JPEG)})
    found = Finder(Music(lyrics=timed), web).find(SONG)
    assert found.track == Track(SONG.id, "Song", ("Ann",), "LP", 61_000, ALBUM_ART, 1999)
    assert found.cover == JPEG
    assert found.lyrics == Lyrics("[00:01.50]La\n[00:03.00]Li", True, "Musixmatch")
    assert found.looked == ALL
    assert [url for url, _ in web.asked] == [BIG_ART]  # LRCLIB wasn't needed


def lrclib(**answer):
    return Web({"https://lrclib.net/api/get": Answer(200, json.dumps(answer).encode())})


def test_lrclib_is_asked_only_if_allowed_and_needed():
    web = lrclib(syncedLyrics=None, plainLyrics="La\nLi")
    finder = Finder(Music(), web)
    assert finder.find(SONG, {LYRICS}, lrclib=False).lyrics is None
    assert web.asked == []
    assert finder.find(SONG, {LYRICS}).lyrics == Lyrics("La\nLi", False, "LRCLIB")
    sent = {"track_name": "Song", "artist_name": "Ann", "album_name": "LP", "duration": "61"}
    assert web.asked == [("https://lrclib.net/api/get", sent)]


def test_lyrics_with_times_are_preferred():
    plain = {"lyrics": "La\nLi", "source": "Source: Musixmatch", "hasTimestamps": False}
    want = Lyrics("La\nLi", False, "Musixmatch")
    web = lrclib(syncedLyrics="[00:01.00]La\n[00:02.00]Li", plainLyrics="La\nLi")
    found = Finder(Music(lyrics=plain), web).find(SONG, {LYRICS})
    assert found.lyrics == Lyrics("[00:01.00]La\n[00:02.00]Li", True, "LRCLIB")
    assert Finder(Music(lyrics=plain), web).find(SONG, {LYRICS}, lrclib=False).lyrics == want
    web = lrclib(syncedLyrics=None, plainLyrics="Other words")
    found = Finder(Music(lyrics=plain), web).find(SONG, {LYRICS})
    assert (found.lyrics, found.looked) == (want, {LYRICS})
    down = Web({"https://lrclib.net/api/get": Answer(503)})
    found = Finder(Music(lyrics=plain), down).find(SONG, {LYRICS})
    assert (found.lyrics, found.looked) == (want, frozenset())  # worth another try


def test_lrclib_may_know_the_song_from_another_album():
    class ByAlbum(Web):
        def get(self, url, params=None, **_):
            self.asked.append(dict(params))
            body = json.dumps({"syncedLyrics": "[00:01.00]La", "plainLyrics": "La"}).encode()
            return Answer(404) if "album_name" in params else Answer(200, body)

    web = ByAlbum()
    assert Finder(Music(), web).find(SONG, {LYRICS}).lyrics.timed
    sent = {"track_name": "Song", "artist_name": "Ann", "duration": "61"}
    assert web.asked == [sent | {"album_name": "LP"}, sent]
    endless = Track("yt:abcdefghijk", "Song", ("Ann",), "LP")  # nothing left to tell it by
    web = ByAlbum()
    assert Finder(Music({}), web).find(endless, {LYRICS}).lyrics is None and len(web.asked) == 1


def test_songs_without_times_are_looked_up_once_more(media):
    store = media.store
    store.set_lyrics(SONG.id, Lyrics("La"))
    store.set_looked(SONG.id, ALL)
    web = lrclib(syncedLyrics="[00:01.00]La", plainLyrics="La")
    extras = Extras(store, media.covers, Finder(Music(), web))
    assert extras.needs(SONG) == set()
    store.look_for_times()
    assert extras.needs(SONG) == {LYRICS}
    assert extras.fetch(SONG) and store.lyrics(SONG.id).timed and extras.needs(SONG) == set()
    store.set_lyrics(SONG.id, Lyrics("La"))
    store.set_looked(SONG.id, ALL)
    store.look_for_times()  # not again
    assert extras.needs(SONG) == set()
    store.set_lyrics(SONG.id, Lyrics("Mine"))
    extras.keep(Found(SONG, lyrics=Lyrics("Other")))
    assert store.lyrics(SONG.id) == Lyrics("Mine")


def test_no_answer_is_not_the_same_as_none():
    offline = requests.ConnectionError("offline")
    nothing = Finder(Music(offline), Web()).find(SONG)
    assert (nothing.cover, nothing.lyrics, nothing.looked) == (None, None, frozenset())
    # The cover's server fails, everything else is clear.
    web = Web({BIG_ART: Answer(503)})
    assert Finder(Music(), web).find(SONG).looked == {DETAILS, LYRICS}
    # A video that YouTube Music doesn't know is a clear answer.
    unknown = Exception("No content returned by the server.")
    assert Finder(Music(unknown), Web()).find(SONG).looked == ALL


def test_pictures_only_from_youtube_and_only_pictures():
    bad = [
        "http://i.ytimg.com/x.jpg", "https://evil.com/ytimg.com/", "https://ytimg.com.evil.com/x",
        "https://evil.com\\@i.ytimg.com/x", "https://a@evil.com/i.ytimg.com/",
    ]  # fmt: skip
    for url in bad:
        web = Web()
        Finder(Music({}), web).find(Track(SONG.id, "Song", thumbnail_url=url), {COVER})
        assert all(asked.startswith("https://i.ytimg.com/vi/") for asked, _ in web.asked), url
    for body in (b"<html>", b"\xff\xd8\xff" + bytes(MAX_COVER)):
        web = Web({BIG_ART: Answer(200, body)})
        assert Finder(Music(), web).find(SONG, {COVER}).cover is None


def test_a_search_result_s_webp_still_is_not_taken():
    still = f"https://i.ytimg.com/vi/{SONG.video_id}/"
    signed = still + "hq720.jpg?sqp=abc&rs=def"
    webp = b"RIFF\0\0\0\0WEBP" + bytes(100)
    web = Web({signed: Answer(200, webp), still + "hq720.jpg": Answer(200, JPEG)})
    track = Track(SONG.id, "Song", thumbnail_url=signed)
    assert Finder(Music({}), web).find(track, {COVER}).cover == JPEG


def test_names_for_a_lyrics_site():
    video = Track("yt:abcdefghijk", "Ann & Bo - Song (Official Music Video) [HD]", ("AnnVEVO",))
    assert search_names(video) == ("Song", "Ann & Bo")
    dash = Track("yt:abcdefghijk", "Ann \u2013 Song", ("AnnVEVO",))
    assert search_names(dash) == ("Song", "Ann")
    assert search_names(Track("yt:abcdefghijk", "A - B", ("Ann",), "LP")) == ("A - B", "Ann")
    assert search_names(Track("yt:abcdefghijk", "Song (Live)", ("Ann - Topic",))) == (
        "Song (Live)", "Ann",
    )  # fmt: skip


# --- keeping ------------------------------------------------------------------------


@pytest.fixture
def media(tmp_path):
    return MediaFolder(tmp_path / "music", Store(tmp_path / "library.db"))


def test_a_library_from_0_1_0_opens_with_everything_in_it(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    store.add_track(SONG)
    store.vote(SONG.id, True)
    store.close()
    with sqlite3.connect(path) as db:  # what 0.1.0 didn't have
        for table in ("covers", "lyrics", "looked"):
            db.execute(f"DROP TABLE {table}")
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 1
    db.close()
    store = Store(path)
    assert (store.tracks(), store.score(SONG.id)) == ([SONG], 10)
    extras = Extras(store, CoverFolder(tmp_path / "covers", store), Finder(Music(), Web()))
    assert extras.needs(SONG) == ALL


def test_details_only_fill_gaps_and_do_not_revive(tmp_path):
    a, b = Store(tmp_path / "a.db"), Store(tmp_path / "b.db")
    a.add_track(SONG)
    b.merge(*a.changes_since(b.position()))
    assert a.amend_track(Track(SONG.id, "Other", ("Bo",), "LP", 5, None, 1999))
    assert not a.amend_track(Track(SONG.id, "Other", (), "LP 2"))
    want = Track(SONG.id, "Song", ("Ann",), "LP", 61_000, None, 1999)
    assert a.tracks() == [want]
    b.remove_track(SONG.id)  # meanwhile, without knowing
    a.merge(*b.changes_since(a.position()))
    b.merge(*a.changes_since(b.position()))
    assert a.tracks() == [want] and b.tracks() == []  # a keeps it, and b stays without
    b.restore_track(SONG.id)
    a.merge(*b.changes_since(a.position()))
    assert a.tracks() == b.tracks() == [want]


def test_an_album_shares_one_picture(media):
    covers = media.covers
    first = covers.adopt("yt:1", JPEG)
    assert covers.share("yt:2", first.sha256) and not covers.share("yt:3", "0" * 64)
    assert covers.find("yt:1") == covers.find("yt:2")
    assert len(list(covers.root.iterdir())) == 1
    with pytest.raises(ValueError):
        covers.adopt("yt:4", b"<svg>")
    covers.find("yt:1").unlink()
    assert covers.find("yt:2") is None and not covers.share("yt:3", first.sha256)


def test_the_file_is_tagged_and_its_sound_untouched(tmp_path):
    path = tmp_path / "a.m4a"
    shutil.copy(TONE, path)
    lyrics = Lyrics("[00:01.00]La\n[00:02.00]Li", True)
    assert write_tags(path, Track("yt:x", "Süng", ("Ann", "Bo"), "LP", year=1999), JPEG, lyrics)
    tags = MP4(path).tags
    got = [tags[k] for k in ("\xa9nam", "\xa9ART", "\xa9alb", "\xa9day", "\xa9lyr")]
    assert got == [["Süng"], ["Ann, Bo"], ["LP"], ["1999"], ["La\nLi"]]
    assert bytes(tags["covr"][0]) == JPEG
    before, after = TONE.read_bytes(), path.read_bytes()
    assert before[before.index(b"moof") :] == after[after.index(b"moof") :]


def test_a_file_that_cannot_be_tagged_stays_as_it_is(tmp_path):
    for name in ("a.m4a", "a.webm"):
        path = tmp_path / name
        path.write_bytes(b"not audio")
        assert not write_tags(path, SONG, JPEG, None)
        assert path.read_bytes() == b"not audio"
    assert len(list(tmp_path.iterdir())) == 2


class Loader:
    def download_audio(self, url, folder, on_progress=None, cancel=None):
        shutil.copy(TONE, folder / "audio.m4a")
        return folder / "audio.m4a"


def test_a_download_brings_its_cover_and_lyrics(media):
    web = Web({BIG_ART: Answer(200, JPEG)})
    music = Music(lyrics={"lyrics": "La", "source": None, "hasTimestamps": False})
    extras = Extras(media.store, media.covers, Finder(music, web))
    media.store.add_track(SONG)
    f = MediaService(media, Loader(), extras=extras).download(SONG)
    path = media.find(SONG.id)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == f.sha256
    tags = MP4(path).tags
    assert (tags["\xa9alb"], tags["\xa9lyr"]) == (["LP"], ["La"])
    assert media.covers.find(SONG.id).read_bytes() == JPEG
    assert media.store.tracks()[0].year == 1999


def test_a_download_does_not_wait_for_slow_extras(media, monkeypatch):
    monkeypatch.setattr(service_module, "EXTRAS_SECONDS", 0.05)
    release = threading.Event()

    class Slow(Music):
        def get_watch_playlist(self, videoId, limit):
            release.wait(5)
            return PAGE

    extras = Extras(media.store, media.covers, Finder(Slow(), Web({BIG_ART: Answer(200, JPEG)})))
    MediaService(media, Loader(), extras=extras).download(SONG)
    assert media.find(SONG.id).read_bytes() == TONE.read_bytes()
    release.set()
    wait_for(lambda: media.covers.find(SONG.id))  # it still arrives


# --- the whole library, in the background --------------------------------------------


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(extras_module, "FIRST_SECONDS", 0.0)
    monkeypatch.setattr(extras_module, "PAUSE_SECONDS", 0.01)


def songs(store, count):
    made = [Track(f"yt:{n:011d}", f"Song {n}", ("Ann",)) for n in range(count)]
    for t in made:
        store.add_track(t)
    return made


def test_songs_already_saved_are_filled_in_once(media, fast):
    made = songs(media.store, 5)
    music = Music({"tracks": [], "lyrics": None})
    still = {f"https://i.ytimg.com/vi/{t.video_id}/hq720.jpg": Answer(200, JPEG) for t in made}
    extras = Extras(media.store, media.covers, Finder(music, Web(still)))
    extras.start()
    wait_for(lambda: len(media.store.covers()) == 5 and extras._idle)
    late = Track("yt:lateeeeeeee", "Late")
    media.store.add_track(late)
    extras.look_again()
    wait_for(lambda: len(music.asked) == 6 and extras._idle)
    extras.stop()
    extras.join()
    again = Extras(media.store, media.covers, Finder(music, Web()))
    assert not again._lacking()


def test_offline_it_stops_asking_and_the_open_song_goes_first(media, fast):
    made = songs(media.store, 20)
    music = Music(requests.ConnectionError("offline"))
    extras = Extras(media.store, media.covers, Finder(music, Web()))
    # Its picture servers are away too.
    extras._finder._web.get = lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError())
    extras.start()
    wait_for(lambda: len(music.asked) == 3)
    extras.look_again()
    extras.ask(made[15])
    wait_for(lambda: len(music.asked) == 4)
    assert music.asked[3] == made[15].video_id
    threading.Event().wait(0.1)
    assert len(music.asked) == 4
    extras.stop()
    extras.join()


# --- between devices ----------------------------------------------------------------


@pytest.fixture
def pair(tmp_path):
    import socket

    pc, phone = Device(tmp_path, "pc"), Device(tmp_path, "phone")
    a, b = socket.socketpair()
    offer = pc.desk.open("PC", pc.identity.public_key, None)
    opened = []

    def answer():
        opened.append(link.listen(SocketStream(b), pc.identity, pc.store, pc.media, "PC", pc.desk))

    thread = threading.Thread(target=answer)
    thread.start()
    session = link.connect(
        SocketStream(a), phone.identity, phone.store, phone.media, "Phone", offer
    )
    thread.join(5)
    pc.session, phone.session = opened[0].start(), session.start()
    yield pc, phone
    phone.session.close()
    pc.session.close()


def test_covers_and_lyrics_travel(pair):
    pc, phone = pair
    made = songs(pc.store, 3)
    long = words.plain('"\\é\n' * 4000)
    for t in made:
        pc.media.covers.adopt(t.id, JPEG)
    pc.store.set_lyrics(made[0].id, long)
    pc.store.set_lyrics("yt:notinphone0", Lyrics("x"))
    phone.session.sync_library()
    phone.store.set_lyrics(made[1].id, Lyrics("mine"))
    pc.store.set_lyrics(made[1].id, Lyrics("theirs"))
    assert phone.session.sync_extras() == (4, False)
    assert [phone.media.covers.find(t.id).read_bytes() for t in made] == [JPEG] * 3
    assert phone.store.lyrics(made[0].id) == long
    assert phone.store.lyrics(made[1].id).text == "mine"
    assert phone.store.lyrics("yt:notinphone0") is None
    assert phone.session.sync_extras() == (0, False)
    pc.store.set_lyrics(made[1].id, Lyrics("[00:01.00]theirs", True))  # these can follow the song
    assert phone.session.sync_extras() == (1, False)
    assert phone.store.lyrics(made[1].id).timed
    # And the other way.
    phone.store.set_lyrics(made[2].id, Lyrics("from the phone"))
    pc.session.sync_extras()
    assert pc.store.lyrics(made[2].id).text == "from the phone"


def test_out_of_time_it_goes_on_later(pair):
    pc, phone = pair
    for n, t in enumerate(songs(pc.store, 3)):
        pc.media.covers.adopt(t.id, JPEG + bytes([n]))
    phone.session.sync_library()
    assert phone.session.sync_extras(seconds=0) == (0, True)
    assert phone.session.sync_extras() == (3, False)


def test_a_damaged_or_missing_picture_is_left_out(pair):
    pc, phone = pair
    made = songs(pc.store, 3)
    for n, t in enumerate(made):
        pc.media.covers.adopt(t.id, JPEG + bytes([n]))
    path = pc.media.covers.find(made[0].id)
    path.write_bytes(bytes(path.stat().st_size))
    pc.media.covers.find(made[1].id).unlink()
    phone.session.sync_library()
    assert phone.session.sync_extras() == (1, False)
    assert phone.media.covers.find(made[2].id)
    assert not phone.session.closed


@pytest.mark.parametrize(
    "row",
    [
        {"track_id": 5},
        {"track_id": "yt:1", "lyrics": "maybe"},
        {"track_id": "yt:1", "cover": {"sha256": "../x", "size": 5, "mime": "image/jpeg"}},
        {"track_id": "yt:1", "cover": {"sha256": "0" * 64, "size": 10**9, "mime": "image/jpeg"}},
        {"track_id": "yt:1", "cover": {"sha256": "0" * 64, "size": 5, "mime": "image/svg+xml"}},
    ],
)
def test_a_bad_list_is_refused(row):
    with pytest.raises(link.ProtocolError):
        link._remote_extra(row)


def test_0_1_0_is_never_asked(pair):
    pc, phone = pair
    phone.session.knows_extras = False
    sent = []
    phone.session._send = sent.append
    assert phone.session.sync_extras() == (0, False)
    assert sent == []


# --- songs that came from files -----------------------------------------------------

FILE = Track("file:" + "0" * 64, "Song", ("Ann",), None, 60_000)


class Searching(Music):
    results = [
        {"videoId": "liveliveliv", "title": "Song", "artists": [{"name": "Ann"}],
         "duration_seconds": 200},
        {"videoId": SONG.video_id, "title": "Song", "artists": [{"name": "Ann"}],
         "duration_seconds": 61},
    ]  # fmt: skip

    def search(self, words, filter, limit):
        self.words = words
        if isinstance(self.results, Exception):
            raise self.results
        return self.results


def test_a_file_is_looked_up_by_its_title_and_artist():
    music = Searching()
    found = Finder(music, Web({BIG_ART: Answer(200, JPEG)})).find(FILE, {DETAILS, COVER})
    assert music.words == "Song Ann"
    assert (found.track.id, found.track.album, found.track.year) == (FILE.id, "LP", 1999)
    assert found.cover == JPEG and found.looked == {DETAILS, COVER}


def test_a_file_that_youtube_music_lacks_still_gets_lyrics():
    music = Searching()
    music.results = music.results[:1]  # only a live version
    web = lrclib(syncedLyrics=None, plainLyrics="La")
    found = Finder(music, web).find(FILE)
    assert (found.cover, found.lyrics.text, found.looked) == (None, "La", ALL)
    assert [url for url, _ in web.asked] == ["https://lrclib.net/api/get"]
    music.results = ConnectionError()
    assert COVER not in Finder(music, Web()).find(FILE).looked  # tried again later


def test_a_file_without_an_artist_is_not_looked_up(tmp_path):
    store = Store(tmp_path / "library.db")
    extras = Extras(store, CoverFolder(tmp_path / "covers", store), Finder(Music(), Web()))
    assert extras.needs(Track(FILE.id, "Track 1")) == set()
    assert extras.needs(FILE) == ALL
    store.close()
