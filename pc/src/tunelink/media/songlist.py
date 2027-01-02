"""Every song of an artist, or of one album, EP or single, to choose from before downloading.

The same song is often on a single, an album and its deluxe edition, each with an id of its own.
It is listed once, with the other ids beside it, so that the app can see whether a copy is here."""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from tunelink.core.model import Track

from .ytdlp import Cancelled

if TYPE_CHECKING:
    from .pages import Card, Catalog

log = logging.getLogger(__name__)

PAUSE = 0.3  # seconds between two albums, so that a long list isn't a burst of questions
MAX_FAILED = 3  # albums in a row, after which YouTube is taken to be out of reach
SAME_LENGTH_MS = 3000

_GUESTS = re.compile(r"\s*[(\[](?:feat|ft|featuring|with)\b[^)\]]*[)\]]", re.IGNORECASE)
_REMASTER = re.compile(
    r"\s*(?:-\s*|[(\[])(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+version)?"
    r"(?:\s+\d{4})?[)\]]?\s*$",
    re.IGNORECASE,
)


class SongListError(Exception):
    """Its text is for the person."""


@dataclass(frozen=True)
class Listed:
    track: Track
    others: tuple[str, ...] = ()  # ids of the same song on other releases


@dataclass(frozen=True)
class SongList:
    songs: tuple[Listed, ...]
    unread: tuple[str, ...] = ()  # what couldn't be read, by title


def all_songs(
    catalog: Catalog,
    card: Card,
    on_progress: Callable[[int, int | None], None] | None = None,  # albums read, of how many
    cancel: threading.Event | None = None,
) -> SongList:
    """Blocks, for an artist with many albums up to a minute. Never uses the sign-in."""
    from .pages import Kind

    cancel = cancel or threading.Event()
    if card.kind is not Kind.ARTIST:
        tracks = catalog.open(card).tracks
        return SongList(tuple(Listed(t) for t in {t.id: t for t in tracks}.values()))
    releases, popular, unread = catalog.releases(card)
    tracks: list[Track] = []
    failed = 0
    for n, release in enumerate(releases):
        if on_progress:
            on_progress(n, len(releases))
        if (n and cancel.wait(PAUSE)) or cancel.is_set() or catalog.stopped:
            raise Cancelled
        try:
            tracks += catalog.open(release).tracks
            failed = 0
        except Exception as e:  # ytmusicapi raises anything when YouTube changes something
            log.warning("an album couldn't be read: %s", type(e).__name__)
            unread.append(release.title)
            failed += 1
            if failed == MAX_FAILED:
                raise SongListError(
                    "YouTube Music stopped answering. Please try again in a few minutes."
                ) from e
    if releases and len(unread) >= len(releases) and not tracks:
        raise SongListError("None of the albums could be read. Please try again.")
    # The popular ones are on the albums, except where the artist is a guest or an album failed.
    return SongList(once([*tracks, *popular]), tuple(unread))


def once(tracks: Iterable[Track]) -> tuple[Listed, ...]:
    """Each song once: the first copy stays, so give albums before singles."""
    songs: list[Listed] = []
    by_title: dict[str, list[int]] = {}
    for t in tracks:
        same = by_title.setdefault(_plain_title(t.title), [])
        for n in same:
            if _is_same(songs[n].track, t):
                known = songs[n]
                if t.id != known.track.id and t.id not in known.others:
                    songs[n] = replace(known, others=(*known.others, t.id))
                break
        else:
            same.append(len(songs))
            songs.append(Listed(t))
    return tuple(songs)


class SongIndex:
    """Tells whether a music file is a song that is already known, whatever the ids are. Stricter
    than `once`, because leaving a song out by mistake would lose it."""

    def __init__(self, tracks: Iterable[Track] = ()):
        self._by_title: dict[str, list[Track]] = {}
        for t in tracks:
            self.add(t)

    def add(self, track: Track) -> None:
        self._by_title.setdefault(_plain_title(track.title), []).append(track)

    def find(self, track: Track) -> Track | None:
        names = _names(track)
        for t in self._by_title.get(_plain_title(track.title), ()):
            if not names & _names(t) or track.duration_ms is None or t.duration_ms is None:
                continue
            if abs(track.duration_ms - t.duration_ms) > SAME_LENGTH_MS:
                continue
            both_files = track.video_id is None and t.video_id is None
            if both_files and track.album and t.album and _fold(track.album) != _fold(t.album):
                continue  # someone who has it on two albums may want both to be complete
            return t
        return None


def named(title: str, artist: str, tracks: Iterable[Track]) -> Track | None:
    """The first of these with this title by this artist, whatever its length."""
    ours = _names(Track(id="", title=title, artists=(artist,)))
    wanted = _plain_title(title)
    return next((t for t in tracks if _plain_title(t.title) == wanted and ours & _names(t)), None)


_BETWEEN_NAMES = re.compile(r"\s*(?:[,;&/]|\bfeat\b\.?|\bft\b\.?)\s*", re.IGNORECASE)


def _names(track: Track) -> set[str]:
    """Files often have all artists in one text, and YouTube has them one by one."""
    whole = {_fold(a.removesuffix(" - Topic")) for a in track.artists}
    return (whole | {part for a in whole for part in _BETWEEN_NAMES.split(a)}) - {""}


def _fold(text: str) -> str:
    plain = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return " ".join(plain.split())


def _plain_title(title: str) -> str:
    plain = _REMASTER.sub("", _GUESTS.sub("", title)) or title
    return _fold(plain)


def _is_same(a: Track, b: Track) -> bool:
    """For two with the same title. A live or longer version has another length."""
    if a.id == b.id:
        return True
    ours, theirs = ({name.casefold() for name in t.artists} for t in (a, b))
    if ours and theirs and not ours & theirs:
        return False
    if a.duration_ms is None or b.duration_ms is None:
        return True
    return abs(a.duration_ms - b.duration_ms) <= SAME_LENGTH_MS
