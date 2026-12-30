"""Music files that the person already has, from anywhere, as songs of the library.

The files themselves are only read, never changed, moved or deleted: the library gets a copy. The
phone uses `read_song` and `SongIndex` too, through its helper, and does the rest in Kotlin
(Imports.kt).
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from tunelink.core import lyrics as words
from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track

from .service import SUFFIX_BY_MIME, MediaFolder
from .songlist import SongIndex

log = logging.getLogger(__name__)

PLAYABLE = frozenset((".mp3", ".m4a", ".m4b", ".ogg", ".oga", ".opus", ".flac", ".wav", ".webm"))
# Music as well, so the person hears why these were left out: a phone can't play most of them, and
# the devices don't pass the others on.
UNPLAYABLE = frozenset(
    (".wma", ".aac", ".aif", ".aiff", ".ape", ".wv", ".mpc", ".m4p", ".dsf", ".dff", ".amr", ".ra")
)
MAX_BYTES = 2 * 1024**3  # docs/protocol.md
ROOM = 300 * 1024 * 1024  # left free on the disk
_COVER_NAMES = ("cover", "folder", "front", "album")
_NUMBER = re.compile(r"^(?:\d-\d\d\s*[-.)]?\s+|\d{1,3}\s*[-.)]\s+|0\d\s+)(?=\S)")
_YTDLP_ID = re.compile(r"\s*\[[A-Za-z0-9_-]{11}\]$")
_NO_ONE = frozenset(("unknown", "unknown artist", "<unknown>", "artist", ""))


class CantImport(Exception):
    """Its text says why, for the person."""


@dataclass(frozen=True)
class Song:
    """What a file says about itself."""

    track: Track  # without its id
    mime: str
    cover: bytes | None = None  # any size, of any type
    lyrics: Lyrics | None = None
    apple_lossless: bool = False  # Android has no decoder for it


# --- reading one file ---------------------------------------------------------------


def read_song(path: Path, name: str | None = None) -> Song:
    """Never writes. `name` is what the person calls the file, if `path` is only a copy."""
    from mutagen import File, MutagenError
    from mutagen.flac import FLAC
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4
    from mutagen.oggflac import OggFLAC
    from mutagen.oggopus import OggOpus
    from mutagen.oggvorbis import OggVorbis
    from mutagen.wave import WAVE

    name = name or path.name
    if path.suffix.lower() == ".m4p":
        raise CantImport("it is copy-protected")
    if path.suffix.lower() in UNPLAYABLE:
        raise CantImport(f"{path.suffix[1:].upper()} files don't play on both devices")
    size = path.stat().st_size
    if size == 0:
        raise CantImport("the file is empty")
    if size > MAX_BYTES:
        raise CantImport("it is larger than 2 GB")
    if mime := _webm(path):
        return Song(_track({}, name, None), mime)
    try:
        song = File(path)
    except (MutagenError, ValueError, EOFError, IndexError, KeyError) as e:
        log.info("a file can't be read as music: %s", type(e).__name__)
        raise CantImport("it is damaged, or no music") from e
    kinds = {
        MP3: "audio/mpeg", MP4: "audio/mp4", FLAC: "audio/flac", WAVE: "audio/wav",
        OggVorbis: "audio/ogg", OggOpus: "audio/ogg", OggFLAC: "audio/ogg",
    }  # fmt: skip
    mime = kinds.get(type(song))
    if mime is None:
        raise CantImport("it is damaged, or no music" if song is None else "its type doesn't play")
    lossless = False
    if mime == "audio/mp4":
        codec = song.info.codec.lower()
        if codec == "drms":
            raise CantImport("it is copy-protected")
        lossless = codec == "alac"
        if not lossless and not codec.startswith("mp4a"):
            raise CantImport("its type doesn't play")
    try:
        said, cover = _TAGS[mime](song)
    except Exception as e:  # tags are written by all kinds of programs; the music is fine without
        log.info("the tags of a file can't be read: %s", type(e).__name__)
        said, cover = {}, None
    text = str(said.get("lyrics") or "")
    lyrics = words.from_lrc(text) or words.plain(text) if text.strip() else None
    seconds = song.info.length
    return Song(_track(said, name, seconds), mime, cover, lyrics, lossless)


def _webm(path: Path) -> str | None:
    """yt-dlp saves these. Mutagen doesn't know them, and they have no tags worth reading."""
    with path.open("rb") as f:
        start = f.read(64 * 1024)
    if not start.startswith(b"\x1a\x45\xdf\xa3"):
        return None
    if b"V_VP" in start or b"V_AV1" in start or b"V_MPEG" in start:
        raise CantImport("it is a video")
    if b"A_OPUS" not in start and b"A_VORBIS" not in start:
        raise CantImport("its type doesn't play")
    return "audio/webm"


def _id3(song: Any) -> tuple[dict[str, Any], bytes | None]:
    tags = song.tags
    if tags is None:
        return {}, None

    def texts(key: str) -> list[str]:
        return [str(t) for f in tags.getall(key) for t in f.text]

    pictures = sorted(tags.getall("APIC"), key=lambda p: p.type != 3)  # 3 is the front
    said = {"title": texts("TIT2"), "artists": texts("TPE1"), "album": texts("TALB"),
            "date": texts("TDRC"),
            "lyrics": next((f.text for f in tags.getall("USLT")), None)}  # fmt: skip
    return said, pictures[0].data if pictures else None


def _mp4(song: Any) -> tuple[dict[str, Any], bytes | None]:
    tags = song.tags or {}
    said = {"title": tags.get("\xa9nam"), "artists": tags.get("\xa9ART"),
            "album": tags.get("\xa9alb"), "date": tags.get("\xa9day"),
            "lyrics": (tags.get("\xa9lyr") or [None])[0]}  # fmt: skip
    pictures = tags.get("covr") or []
    return said, bytes(pictures[0]) if pictures else None


def _vorbis(song: Any) -> tuple[dict[str, Any], bytes | None]:
    from mutagen.flac import Picture

    tags = song.tags or {}
    text = tags.get("lyrics") or tags.get("unsyncedlyrics") or [None]
    said = {"title": tags.get("title"), "artists": tags.get("artist"), "album": tags.get("album"),
            "date": tags.get("date") or tags.get("year"), "lyrics": text[0]}  # fmt: skip
    pictures = list(getattr(song, "pictures", ()))
    try:
        for one in tags.get("metadata_block_picture") or ():
            pictures.append(Picture(base64.b64decode(one)))
    except Exception as e:  # a broken picture mustn't cost the title
        log.info("a picture in a file can't be read: %s", type(e).__name__)
    pictures.sort(key=lambda p: p.type != 3)
    return said, pictures[0].data if pictures else None


_TAGS: dict[str, Callable[[Any], tuple[dict[str, Any], bytes | None]]] = {
    "audio/mpeg": _id3, "audio/wav": _id3, "audio/mp4": _mp4,
    "audio/flac": _vorbis, "audio/ogg": _vorbis,
}  # fmt: skip


def _track(said: dict[str, Any], name: str, seconds: float | None) -> Track:
    title, album = _line(said.get("title")), _line(said.get("album"))
    artists = [
        a for t in said.get("artists") or () if (a := _line([t], 200)).lower() not in _NO_ONE
    ]
    if not title:
        title = _NUMBER.sub("", _YTDLP_ID.sub("", _line([_stem(name)]))).strip()
        parts = re.split(r"\s+[-\u2013\u2014]\s+", title, maxsplit=1)
        if len(parts) == 2 and all(parts):
            if not artists:
                artists, title = [parts[0]], parts[1]
            elif parts[0].casefold() == artists[0].casefold():
                title = parts[1]
    year = re.match(r"[12]\d{3}(?!\d)", _line(said.get("date")), re.ASCII)
    return Track(
        id="",
        title=title or "Untitled",
        artists=tuple(dict.fromkeys(artists))[:10],
        album=album or None,
        duration_ms=round(seconds * 1000) if seconds and seconds > 0 else None,
        year=int(year[0]) if year else None,
    )


def _stem(name: str) -> str:
    stem, dot, suffix = name.rpartition(".")
    return stem if dot and stem and len(suffix) <= 4 else name


def _line(values: Any, most: int = 500) -> str:
    """The first of them, in one line that both devices can store."""
    first = str(values[0]) if values else ""
    return " ".join(words.clean(first).split())[:most].strip()


# --- finding files ------------------------------------------------------------------


@dataclass(frozen=True)
class Heap:
    """What there is to import."""

    files: tuple[Path, ...]
    size: int = 0


def find_music(places: Iterable[Path], own: Path, cancel: threading.Event | None = None) -> Heap:
    """Files as they are, and everything inside folders. `own` is TuneLink's folder, whose songs are
    in the library already."""
    files: list[Path] = []
    size = 0
    own = own.resolve()

    def add(path: Path) -> None:
        nonlocal size
        try:
            size += path.stat().st_size
        except OSError:
            pass  # reading it will say what is wrong
        files.append(path)

    for place in places:
        if not place.is_dir():
            add(place)
            continue
        for folder, inner, names in os.walk(place):
            if cancel and cancel.is_set():
                return Heap(())
            here = Path(folder)
            inner[:] = sorted(d for d in inner if d != "__MACOSX" and (here / d).resolve() != own)
            if here.resolve() == own:
                inner.clear()
                continue
            for name in sorted(names):
                known = Path(name).suffix.lower() in PLAYABLE | UNPLAYABLE
                if known and not name.startswith("._"):  # what a Mac leaves beside each file
                    add(here / name)
    return Heap(tuple(dict.fromkeys(files)), size)


# --- into the library ---------------------------------------------------------------


@dataclass
class Outcome:
    added: int = 0
    known: int = 0  # already in the library, with their sound
    filled: int = 0  # in the library, but without their sound on this device until now
    apple_lossless: int = 0  # of those added
    failed: list[tuple[str, str]] = field(default_factory=list)  # file name, reason
    stopped: str | None = None  # why it ended early, if it wasn't the person


def import_files(
    media: MediaFolder,
    files: Iterable[Path],
    fit_cover: Callable[[bytes], bytes | None],
    on_progress: Callable[[int, Outcome], None],
    cancel: threading.Event,
) -> Outcome:
    """Blocks. Each song is complete before the next begins, so it can stop at any time."""
    store = media.store
    outcome = Outcome()
    index = SongIndex(store.tracks())
    covers: dict[Path, bytes | None] = {}  # of the folder that is being read
    # Same disk as the library, so the last step is a rename and never half a file.
    work = Path(tempfile.mkdtemp(prefix=".import-", dir=media.root))
    try:
        for n, path in enumerate(files):
            if cancel.is_set():
                break
            on_progress(n, outcome)
            try:
                song = read_song(path)
                same = index.find(song.track)
                if same and media.find(same.id):
                    outcome.known += 1
                    continue
                if shutil.disk_usage(work).free < path.stat().st_size + ROOM:
                    outcome.stopped = "The disk is almost full."
                    break
                copy = work / f"song{SUFFIX_BY_MIME[song.mime]}"
                digest = _copy(path, copy, cancel)
                if digest is None:
                    break
                id = same.id if same else f"file:{digest}"
                was_known = store.track(id) is not None
                if was_known and media.find(id):
                    outcome.known += 1
                    continue
                track = replace(song.track, id=id)
                media.adopt(id, copy, song.mime)
                store.add_track(track)
            except CantImport as e:
                outcome.failed.append((path.name, str(e)))
                continue
            except OSError as e:
                log.warning("a file can't be imported: %s", type(e).__name__)
                outcome.failed.append((path.name, "it can't be read"))
                continue
            index.add(track)
            if was_known:
                outcome.filled += 1
            else:
                outcome.added += 1
            outcome.apple_lossless += song.apple_lossless
            _keep_extras(media, id, song, path, covers, fit_cover)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return outcome


def _copy(source: Path, target: Path, cancel: threading.Event) -> str | None:
    """Copies it and says its SHA-256. None if the person stopped it."""
    digest = hashlib.sha256()
    with source.open("rb") as f, target.open("wb") as out:
        while part := f.read(1024 * 1024):
            if cancel.is_set():
                return None
            digest.update(part)
            out.write(part)
    return digest.hexdigest()


def _keep_extras(
    media: MediaFolder,
    id: str,
    song: Song,
    path: Path,
    covers: dict[Path, bytes | None],
    fit_cover: Callable[[bytes], bytes | None],
) -> None:
    """The song is in the library already, and stays there whatever goes wrong here."""
    try:
        if media.covers.find(id) is None:
            cover = fit_cover(song.cover) if song.cover else None
            if cover is None:
                if path.parent not in covers:
                    covers.clear()
                    beside = _picture_beside(path.parent)
                    covers[path.parent] = fit_cover(beside) if beside else None
                cover = covers[path.parent]
            if cover:
                media.covers.adopt(id, cover)
        if song.lyrics and media.store.lyrics(id) is None:
            media.store.set_lyrics(id, song.lyrics)
    except (OSError, ValueError) as e:
        log.info("no cover or lyrics from a file: %s", type(e).__name__)


def _picture_beside(folder: Path) -> bytes | None:
    """Many collections have the album's cover as a file next to the songs."""
    found = {
        f.stem.lower(): f for f in folder.iterdir() if f.suffix.lower() in (".jpg", ".jpeg", ".png")
    }
    for name in _COVER_NAMES:
        if (f := found.get(name)) and f.stat().st_size <= 20 * 1024 * 1024:
            return f.read_bytes()
    return None
