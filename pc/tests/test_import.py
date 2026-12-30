"""Importing music files. The sounds in data/import were made with ffmpeg."""

import base64
import os
import shutil
import threading
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, USLT
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from simulated import FakeListener, Phone, wait_for

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media import incoming
from tunelink.media.covers import MAX_COVER, picture_type
from tunelink.media.incoming import CantImport, find_music, import_files, read_song
from tunelink.media.service import MediaFolder
from tunelink.media.songlist import SongIndex
from tunelink.ui.art import fit_cover

DATA = Path(__file__).with_name("data") / "import"


def picture(side=64, colour="red", kind="PNG", noise=False):
    QApplication.instance() or QApplication([])
    if noise:
        image = QImage(os.urandom(side * side * 4), side, side, QImage.Format.Format_RGB32).copy()
    else:
        image = QImage(side, side, QImage.Format.Format_RGB32)
        image.fill(QColor(colour))
    out = QBuffer()
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(out, kind)
    return bytes(out.data())


def sound(folder, name, like=None):
    folder.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy(DATA / (like or f"tone{Path(name).suffix}"), folder / name))


def tag_mp3(path, title="Song", artist="Ann", album="LP", **more):
    tags = ID3()
    tags.add(TIT2(encoding=3, text=title))
    tags.add(TPE1(encoding=3, text=artist))
    tags.add(TALB(encoding=3, text=album))
    tags.add(TDRC(encoding=3, text="1999-05-01"))
    if cover := more.get("cover"):
        tags.add(APIC(encoding=3, mime="image/png", type=4, desc="back", data=b"nothing"))
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=cover))
    if words := more.get("words"):
        tags.add(USLT(encoding=3, lang="eng", desc="", text=words))
    tags.save(path, v2_version=more.get("version", 4))
    return path


@pytest.fixture
def media(tmp_path):
    store = Store(tmp_path / "app" / "library.db") if (tmp_path / "app").mkdir() is None else None
    yield MediaFolder(tmp_path / "app" / "music", store)
    store.close()


def bring(media, *files, cancel=None):
    seen = []
    done = import_files(
        media, files, fit_cover, lambda n, _: seen.append(n), cancel or threading.Event()
    )
    assert not list(media.root.glob(".import-*"))
    return done


# --- reading ------------------------------------------------------------------------


def test_every_type_with_its_tags(tmp_path):
    cover = picture()
    mp3 = tag_mp3(sound(tmp_path, "a.mp3"), cover=cover, words="[00:01.00]La", version=3)
    m4a = sound(tmp_path, "a.m4a")
    song = MP4(m4a)
    song["\xa9nam"], song["\xa9ART"], song["\xa9alb"] = ["Song"], ["Ann"], ["LP"]
    song["\xa9day"], song["\xa9lyr"] = ["1999"], ["[00:01.00]La"]
    song["covr"] = [MP4Cover(cover, MP4Cover.FORMAT_PNG)]
    song.save()
    art = Picture()
    art.data, art.type, art.mime = cover, 3, "image/png"
    vorbis = {"title": "Song", "artist": "Ann", "album": "LP", "date": "1999",
              "lyrics": "[00:01.00]La"}  # fmt: skip
    flac, opus = sound(tmp_path, "a.flac"), sound(tmp_path, "a.opus")
    song = FLAC(flac)
    song.update(vorbis)
    song.add_picture(art)
    song.save()
    song = OggOpus(opus)
    song.update({**vorbis, "metadata_block_picture": base64.b64encode(art.write()).decode()})
    song.save()
    types = {mp3: "audio/mpeg", m4a: "audio/mp4", flac: "audio/flac", opus: "audio/ogg"}
    for path, mime in types.items():
        before = path.read_bytes()
        got = read_song(path)
        assert got.mime == mime
        t = got.track
        assert (t.title, t.artists, t.album, t.year) == ("Song", ("Ann",), "LP", 1999), path
        assert 1900 < t.duration_ms < 2300
        assert got.cover == cover, path
        assert (got.lyrics.timed, got.lyrics.text) == (True, "[00:01.00]La")
        assert path.read_bytes() == before


def test_files_without_tags_are_named_after_the_file(tmp_path):
    for name, artists, title in (
        ("01 - Ann - Song.mp3", ("Ann",), "Song"),
        ("03. Song.mp3", (), "Song"),
        ("1-02 Song.mp3", (), "Song"),
        ("99 Problems.mp3", (), "99 Problems"),
        ("1979.mp3", (), "1979"),
        ("Ann - Song [dQw4w9WgXcQ].webm", ("Ann",), "Song"),
        ("Dr. No.mp3", (), "Dr. No"),
        ("tone.ogg", (), "tone"),
    ):
        t = read_song(sound(tmp_path, name)).track
        assert (t.artists, t.title) == (artists, title), name
    copy = sound(tmp_path, "x.mp3")
    assert read_song(copy, "Bo – Tune.mp3").track.artists == ("Bo",)
    odd = tag_mp3(sound(tmp_path, "Ann - Song.mp3"), "", "Unknown Artist", " ")
    t = read_song(odd).track
    assert (t.title, t.artists, t.album) == ("Song", ("Ann",), None)


def test_strange_tags_fit_the_library(media, tmp_path):
    path = tag_mp3(sound(tmp_path, "a.mp3"), "T\x01i\n" + "ü" * 9000, "A" * 9000, "L" * 9000)
    assert bring(media, path).added == 1
    (t,) = media.store.tracks()
    assert t.title.startswith("Ti ü") and len(t.title) == 500


def test_what_cannot_be_imported(media, tmp_path):
    wrong = {
        "film.webm": "it is a video", "noise.mp3": "it is damaged, or no music",
        "empty.mp3": "the file is empty", "old.wma": "WMA files don't play on both devices",
        "bought.m4p": "it is copy-protected", "gone.mp3": "it can't be read",
    }  # fmt: skip
    sound(tmp_path, "film.webm", "film.webm")
    (tmp_path / "noise.mp3").write_bytes(b"\0" * 50_000)
    (tmp_path / "empty.mp3").touch()
    for name in ("old.wma", "bought.m4p"):
        (tmp_path / name).write_bytes(b"x")
    done = bring(media, *(tmp_path / n for n in wrong), tag_mp3(sound(tmp_path, "good.mp3")))
    assert dict(done.failed) == wrong
    assert done.added == 1  # one bad file doesn't stop the rest


# --- into the library ---------------------------------------------------------------


def test_a_song_joins_the_library(media, tmp_path):
    big = picture(1800, noise=True)
    assert len(big) > MAX_COVER
    path = tag_mp3(sound(tmp_path / "from", "a.mp3"), cover=big, words="La\nLi")
    before = path.read_bytes()
    done = bring(media, path)
    assert (done.added, done.known, done.failed) == (1, 0, [])
    (t,) = media.store.tracks()
    f = media.store.file(t.id)
    assert t.id == f"file:{f.sha256}"  # the same file gets the same id on both devices
    assert media.find(t.id).read_bytes() == before == path.read_bytes()
    assert media.store.score(t.id) == 0
    assert media.store.lyrics(t.id).text == "La\nLi"
    cover = media.covers.find(t.id).read_bytes()
    assert picture_type(cover) == "image/jpeg" and len(cover) <= MAX_COVER


def test_wav_and_apple_lossless(media, tmp_path):
    path = tmp_path / "Ann - Wave.wav"
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(bytes(16_000))
    done = bring(media, path, sound(tmp_path, "l.m4a", "lossless.m4a"))
    assert (done.added, done.apple_lossless) == (2, 1)
    assert sorted(f.mime for f in media.store.files()) == ["audio/mp4", "audio/wav"]


def test_songs_that_are_known_already(media, tmp_path):
    here = Track("yt:aaaaaaaaaaa", "Song (Remastered 2011)", ("Ann - Topic",), "LP", 2100)
    lacking = Track("yt:bbbbbbbbbbb", "Other", ("Ann", "Bo"), None, 2100)
    for t in (here, lacking):
        media.store.add_track(t)
    copy = media.root / "new"
    copy.write_bytes(b"sound")
    media.adopt(here.id, copy, "audio/mp4")

    files = [
        tag_mp3(sound(tmp_path, "1.mp3")),
        tag_mp3(sound(tmp_path, "2.mp3"), "Other", "ann & bo", "Anything"),
        tag_mp3(sound(tmp_path, "3.mp3"), "Third"),
        tag_mp3(sound(tmp_path, "3b.mp3"), "Third", album="Best of"),  # another album stays
        tag_mp3(sound(tmp_path, "3c.mp3"), "Third", album="Third album"),
        sound(tmp_path, "untitled.mp3"),
        sound(tmp_path, "untitled too.mp3"),  # the very same bytes
    ]
    done = bring(media, *files)
    assert (done.known, done.filled, done.added) == (2, 1, 4)
    assert media.find(here.id).read_bytes() == b"sound"
    assert media.find(lacking.id).read_bytes() == files[1].read_bytes()
    assert media.store.track(lacking.id).title == "Other"
    again = bring(media, *files)
    assert (again.known, again.added, again.filled) == (7, 0, 0)

    third = next(t for t in media.store.tracks() if t.title == "Third" and t.album == "LP")
    media.store.vote(third.id, True)
    media.store.remove_track(third.id)
    assert bring(media, files[2]).added == 1  # it comes back, and so does its score
    assert media.store.score(third.id) == 10


def test_only_sure_matches_count_as_the_same():
    index = SongIndex([Track("yt:aaaaaaaaaaa", "Intro", ("Ann",), "LP", 60_000)])
    assert index.find(Track("", "intro", ("ANN",), "Other", 62_000))
    assert index.find(Track("", "Intro (feat. Bo)", ("Ann feat. Bo",), None, 60_000))
    for other in (
        Track("", "Intro", (), None, 60_000), Track("", "Intro", ("Bo",), None, 60_000),
        Track("", "Intro", ("Ann",), None, 70_000), Track("", "Intro", ("Ann",)),
        Track("", "Intro (Live)", ("Ann",), None, 60_000),
    ):  # fmt: skip
        assert index.find(other) is None, other


def test_the_cover_beside_the_songs(media, tmp_path):
    album = tmp_path / "album"
    files = [tag_mp3(sound(album, f"{n}.mp3"), f"Song {n}") for n in "12"]
    (album / "Folder.JPG").write_bytes(picture(kind="JPG"))
    alone = tag_mp3(sound(tmp_path / "other", "3.mp3"), "Alone")
    bring(media, *files, alone)
    names = {t.title: media.covers.find(t.id) for t in media.store.tracks()}
    assert names["Song 1"] == names["Song 2"] is not None
    assert names["Alone"] is None


def test_stopping_and_a_full_disk(media, tmp_path, monkeypatch):
    files = [tag_mp3(sound(tmp_path, f"{n}.mp3"), f"Song {n}") for n in range(4)]
    cancel = threading.Event()
    done = import_files(
        media, files, fit_cover, lambda n, _: cancel.set() if n == 2 else None, cancel
    )
    assert done.added == 2 == len(media.store.tracks())
    monkeypatch.setattr(incoming, "ROOM", 2**62)
    done = bring(media, *files)
    assert (done.known, done.added, done.stopped) == (2, 0, "The disk is almost full.")


def test_finding_music_in_a_folder(media, tmp_path):
    top = tmp_path / "from"
    wanted = [sound(top, "a.mp3"), sound(top / "x" / "y", "b.FLAC", "tone.flac")]
    (top / "x" / "old.wma").write_bytes(b"x")
    for name in ("a.jpg", "._a.mp3", "list.m3u"):
        (top / name).touch()
    sound(top / "__MACOSX", "c.mp3")
    own = top / "TuneLink"
    sound(own / "music", "d.mp3")
    heap = find_music([top], own)
    assert set(heap.files) == {*wanted, top / "x" / "old.wma"}
    assert heap.size == sum(p.stat().st_size for p in heap.files)
    assert find_music([own], own).files == ()


def test_covers_that_need_no_change_or_are_none():
    small = picture()
    assert fit_cover(small) is small
    assert picture_type(fit_cover(picture(kind="BMP"))) == "image/jpeg"
    assert fit_cover(b"\xff\xd8\xffnothing") is None


def test_protected_and_unknown_codecs(tmp_path):
    path = sound(tmp_path, "a.m4a")
    path.write_bytes(path.read_bytes().replace(b"mp4a", b"drms"))
    with pytest.raises(CantImport):
        read_song(path)


def test_a_song_imported_on_the_phone_comes_to_the_pc_whole(media, tmp_path):
    """And the same file imported on both sides is one song."""
    both = tag_mp3(sound(tmp_path, "b.mp3"), "Both")
    mine = tag_mp3(sound(tmp_path, "m.mp3"), "Mine", cover=picture(), words="La")
    phone = Phone(tmp_path)
    bring(phone.media, both, mine)
    bring(media, both)
    pc = LinkManager(media.store, media, "My PC", tmp_path / "app" / "key", FakeListener)
    pc.start()
    try:
        phone.join(pc._listener, pc.show_code().to_uri())
        wait_for(lambda: len(media.store.tracks()) == 2)
        song = next(t for t in media.store.tracks() if t.title == "Mine")
        wait_for(lambda: media.find(song.id) and media.covers.find(song.id))
        assert media.find(song.id).read_bytes() == mine.read_bytes()
        wait_for(lambda: media.store.lyrics(song.id))
    finally:
        phone.close()
        pc.stop()
        phone.store.close()
