"""Pages that can be opened from a search: albums, artists and playlists, with their songs.

The account pages use the same types. Everything here blocks, so run it off the window's thread."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from tunelink.core.model import Track

from .service import Source, pasted_playlist, track_from_music
from .ytdlp import YtDlp, YtDlpError, track_from_entry

log = logging.getLogger(__name__)

MAX_PAGE_TRACKS = 1000


class Kind(Enum):
    ALBUM = "Album"
    ARTIST = "Artist"
    PLAYLIST = "Playlist"
    MIX = "Mix"


@dataclass(frozen=True)
class Card:
    """Something that opens as a page of its own."""

    kind: Kind
    id: str
    title: str
    subtitle: str = ""
    thumbnail_url: str | None = None
    source: Source = Source.YOUTUBE_MUSIC


@dataclass(frozen=True)
class Shelf:
    """A titled row of a page: cards, or songs."""

    title: str
    cards: tuple[Card, ...] = ()
    tracks: tuple[Track, ...] = ()


@dataclass(frozen=True)
class Page:
    title: str
    subtitle: str = ""
    thumbnail_url: str | None = None
    tracks: tuple[Track, ...] = ()
    shelves: tuple[Shelf, ...] = ()


class Catalog:
    """What anyone can see on YouTube Music and YouTube, without signing in."""

    def __init__(self, ytdlp: YtDlp | None = None, ytmusic: Any = None):
        self._ytdlp = ytdlp or YtDlp()
        self._ytmusic = ytmusic
        self.stopped = False

    @property
    def _music(self) -> Any:
        if self._ytmusic is None:
            from ytmusicapi import YTMusic

            self._ytmusic = YTMusic()
        return self._ytmusic

    def stop(self) -> None:
        """End what is running, for when the app closes."""
        self.stopped = True
        self._ytdlp.stop()

    def search(self, query: str) -> list[Shelf]:
        """Artists, albums and playlists for these words, or the playlist whose address this is.
        Songs come from MediaService."""
        if pasted := pasted_playlist(query):
            return [Shelf("Playlists", (self._pasted(*pasted),))]
        found: dict[Kind, list[Card]] = {Kind.ARTIST: [], Kind.ALBUM: [], Kind.PLAYLIST: []}
        for r in self._music.search(query):
            card = card_from_music(r)
            if card and card not in found[card.kind]:
                found[card.kind].append(card)
        return _shelves((f"{kind.value}s", cards) for kind, cards in found.items())

    def _pasted(self, id: str, source: Source) -> Card:
        try:
            if source is Source.YOUTUBE_MUSIC:
                p = self._music.get_playlist(id, limit=1)
                author, picture = (p.get("author") or {}).get("name"), _picture(p)
            else:
                p = self._ytdlp.flat_page(_playlist_url(id), 1)
                author, picture = p.get("channel") or p.get("uploader"), _picture(p)
        except Exception as e:  # ytmusicapi has no error of its own for a private one
            log.warning("a pasted playlist can't be read: %s", type(e).__name__)
            raise YtDlpError(
                "This playlist can't be opened. It has to be public or unlisted. If it is, check"
                " your internet connection and try again."
            ) from None
        return Card(Kind.PLAYLIST, id, p.get("title") or "Playlist", author or "", picture, source)

    def open(self, card: Card) -> Page:
        if card.kind is Kind.ARTIST:
            return self._artist(card)
        if card.kind is Kind.ALBUM:
            return self._album(card)
        if card.source is Source.YOUTUBE:
            entries = self._ytdlp.flat_list(_playlist_url(card.id), MAX_PAGE_TRACKS)
            tracks = tuple(t for t in map(track_from_entry, entries) if t)
            return Page(card.title, card.subtitle, card.thumbnail_url, tracks)
        p = self._music.get_playlist(card.id, limit=MAX_PAGE_TRACKS)
        author = (p.get("author") or {}).get("name")
        subtitle = _join("Playlist", author, p.get("year"))
        return Page(
            p.get("title") or card.title,
            subtitle,
            _picture(p) or card.thumbnail_url,
            tracks_from_music(p.get("tracks")),
        )

    def _album(self, card: Card) -> Page:
        a = self._music.get_album(card.id)
        picture = _picture(a) or card.thumbnail_url
        title = a.get("title") or card.title
        return Page(
            title,
            _join(a.get("type") or "Album", _names(a.get("artists")), a.get("year")),
            picture,
            tracks_from_music(a.get("tracks"), album=title, picture=picture),
        )

    def _artist(self, card: Card) -> Page:
        a = self._music.get_artist(card.id)
        name = a.get("name") or card.title
        rows = {key: (a.get(key) or {}).get("results") or [] for key in _ARTIST_ROWS}
        shelves = _shelves(
            (title, [c for r in rows[key] if (c := _artist_card(r, kind, name))])
            for key, (title, kind) in _ARTIST_ROWS.items()
        )
        listeners = a.get("monthlyListeners")
        return Page(
            name,
            _join("Artist", f"{listeners} monthly listeners" if listeners else None),
            _picture(a) or card.thumbnail_url,
            tracks_from_music((a.get("songs") or {}).get("results"), artist=name),
            tuple(shelves),
        )

    def releases(self, card: Card) -> tuple[list[Card], tuple[Track, ...], list[str]]:
        """All albums, then all singles and EPs of an artist, also those that the artist's page only
        links to; the popular songs; and the names of rows that couldn't be read to their end."""
        a = self._music.get_artist(card.id)
        name = a.get("name") or card.title
        cards: dict[str, Card] = {}
        unread = []
        for key in ("albums", "singles"):
            title, kind = _ARTIST_ROWS[key]
            row = a.get(key) or {}
            found = row.get("results") or []
            if row.get("browseId") and row.get("params"):
                try:
                    full = self._music.get_artist_albums(row["browseId"], row["params"], limit=None)
                    found = [*full, *found]
                except Exception as e:  # keep the first few, which the page itself has
                    log.warning("not all %s could be listed: %s", key, type(e).__name__)
                    unread.append(f"more {title.lower().replace('eps', 'EPs')}")
            for r in found:
                if c := _artist_card(r, kind, name):
                    cards.setdefault(c.id, c)
        popular = tracks_from_music((a.get("songs") or {}).get("results"), artist=name)
        return list(cards.values()), popular, unread


def _playlist_url(id: str) -> str:
    return f"https://www.youtube.com/playlist?list={id}"


_ARTIST_ROWS = {
    "albums": ("Albums", Kind.ALBUM),
    "singles": ("Singles and EPs", Kind.ALBUM),
    "related": ("Fans also like", Kind.ARTIST),
}


def card_from_music(r: dict[str, Any]) -> Card | None:
    """A search result from ytmusicapi, or None if it isn't something that opens."""
    kinds = {"album": Kind.ALBUM, "artist": Kind.ARTIST, "playlist": Kind.PLAYLIST}
    kind = kinds.get(r.get("resultType"))
    id = r.get("browseId") or _first_artist(r).get("id")
    title = r.get("title") or r.get("artist") or _first_artist(r).get("name")
    if kind is None or not id or not title:
        return None
    if kind is Kind.ALBUM:
        subtitle = _join(_names(r.get("artists")) or r.get("artist"), r.get("year"))
    elif kind is Kind.PLAYLIST:
        subtitle = r.get("author") or ""
    else:
        subtitle = "Artist"
    return Card(kind, id, title, subtitle, _picture(r))


def tracks_from_music(
    found: Iterable[dict[str, Any]] | None,
    *,
    album: str | None = None,
    artist: str | None = None,
    picture: str | None = None,
) -> tuple[Track, ...]:
    """Songs from an album, artist or playlist page, which leave out what the page itself says."""
    tracks = []
    for r in found or ():
        if r.get("isAvailable") is False:
            continue
        r = dict(r)
        name = r.get("album") or album
        r["album"] = {"name": name} if isinstance(name, str) else name
        single = r.get("artist") or artist
        if not r.get("artists") and isinstance(single, str):
            r["artists"] = [{"name": single}]
        if not r.get("thumbnails") and picture:
            r["thumbnails"] = [{"url": picture}]
        if track := track_from_music(r):
            tracks.append(track)
    return tuple(tracks)


def _artist_card(r: dict[str, Any], kind: Kind, artist: str) -> Card | None:
    if not r.get("browseId") or not r.get("title"):
        return None
    subtitle = str(r.get("year") or artist) if kind is Kind.ALBUM else "Artist"
    return Card(kind, r["browseId"], r["title"], subtitle, _picture(r))


def _shelves(rows: Iterable[tuple[str, list[Card]]]) -> list[Shelf]:
    return [Shelf(title, tuple(cards)) for title, cards in rows if cards]


def _picture(r: dict[str, Any]) -> str | None:
    pictures = r.get("thumbnails") or []
    return pictures[-1].get("url") if pictures else None


def _first_artist(r: dict[str, Any]) -> dict[str, Any]:
    artists = r.get("artists") or [{}]
    return artists[0] if isinstance(artists[0], dict) else {}


def _names(artists: list[dict[str, Any]] | None) -> str:
    return ", ".join(a["name"] for a in artists or [] if a.get("name"))


def _join(*parts: Any) -> str:
    return " · ".join(str(p) for p in parts if p)
