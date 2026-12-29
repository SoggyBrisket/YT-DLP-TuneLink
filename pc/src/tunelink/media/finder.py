"""Looks up a song's cover, missing details and lyrics on the web. The phone runs this too.

It never uses the YouTube sign-in. YouTube Music is asked first. Only if that has no lyrics, and the
person allows it, LRCLIB is asked: docs/architecture.md says what it is sent.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import Any

import requests

from tunelink.core import lyrics as words
from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track

from .covers import MAX_COVER, picture_type

log = logging.getLogger(__name__)

DETAILS, COVER, LYRICS = "details", "cover", "lyrics"
ALL = frozenset((DETAILS, COVER, LYRICS))
LRCLIB = "https://lrclib.net/api/get"
TIMEOUT = 15
# The only servers that pictures come from. A paired device could send any address with a song.
_PICTURES = re.compile(
    r"https://(?:[a-z0-9-]+\.)*(?:ytimg\.com|ggpht\.com|googleusercontent\.com)/[!-\[\]-~]*"
)
_SIZE = re.compile(r"=w\d+-h\d+")
_NOISE = re.compile(
    r"\s*[(\[][^)\]]*\b(?:official|video|audio|lyrics?|visuali[sz]er|hd|hq|4k)\b[^)\]]*[)\]]", re.I
)


@dataclass(frozen=True)
class Found:
    track: Track  # with the details filled in that were missing
    cover: bytes | None = None
    lyrics: Lyrics | None = None
    # What got a clear answer, also if that was "there is none". The rest is worth another try.
    looked: frozenset[str] = field(default_factory=frozenset)


class Finder:
    def __init__(self, music: Any = None, web: Any = None):
        self._music, self._web = music, web or requests.Session()
        # ytmusicapi changes itself while it asks for lyrics, so nothing else may use this one,
        # and only one question may run at a time.
        self._lock = threading.Lock()

    def find(self, track: Track, need: Collection[str] = ALL, lrclib: bool = True) -> Found:
        if track.video_id is None:
            return Found(track, looked=frozenset(need))
        page, sure = self._page(track.video_id)
        song = _song(page, track.video_id)
        looked = {DETAILS} if sure else set()
        cover = text = None
        full = _filled(track, song)
        if COVER in need:
            cover, clear = self._cover(track, _picture(song))
            if cover or (clear and sure):
                looked.add(COVER)
        if LYRICS in need:
            text, clear = self._lyrics(page.get("lyrics"), full, lrclib)
            if text or (clear and sure):
                looked.add(LYRICS)
        return Found(full, cover, text, frozenset(looked & set(need)))

    def _page(self, video_id: str) -> tuple[dict[str, Any], bool]:
        """What YouTube Music shows beside a playing song, and whether it gave a clear answer."""
        try:
            with self._lock:
                if self._music is None:
                    from ytmusicapi import YTMusic

                    self._music = YTMusic()
                return self._music.get_watch_playlist(videoId=video_id, limit=1), True
        except Exception as e:
            # Its text can hold the whole answer, so only the kind of problem is written down.
            log.info("no details from YouTube Music: %s", type(e).__name__)
            return {}, "No content returned" in str(e)

    # --- pictures -------------------------------------------------------------------

    def _cover(self, track: Track, album: str | None) -> tuple[bytes | None, bool]:
        still = f"https://i.ytimg.com/vi/{track.video_id}/"
        clear = True
        for url in (album, track.thumbnail_url, still + "hq720.jpg", still + "mqdefault.jpg"):
            if not url or not _PICTURES.fullmatch(url):
                continue
            # The address of a YouTube Music picture says which size to send.
            data, gone = self._get_picture(_SIZE.sub("=w544-h544", url))
            if data:
                return data, True
            clear = clear and gone
        return None, clear

    def _get_picture(self, url: str) -> tuple[bytes | None, bool]:
        try:
            with self._web.get(url, timeout=TIMEOUT, allow_redirects=False, stream=True) as r:
                if r.status_code != 200:
                    return None, r.status_code in (400, 404, 410)
                data = bytearray()
                for part in r.iter_content(16 * 1024):
                    data += part
                    if len(data) > MAX_COVER:
                        return None, True
                return (bytes(data) if picture_type(bytes(data)) else None), True
        except requests.RequestException as e:
            log.info("no picture: %s", type(e).__name__)
            return None, False

    # --- lyrics ---------------------------------------------------------------------

    def _lyrics(self, id: str | None, track: Track, lrclib: bool) -> tuple[Lyrics | None, bool]:
        found, clear = self._from_music(id) if id else (None, True)
        if found is None and lrclib:
            found, also = self._from_lrclib(track)
            clear = clear and also
        return found, clear

    def _from_music(self, id: str) -> tuple[Lyrics | None, bool]:
        try:
            with self._lock:
                answer = self._music.get_lyrics(id, timestamps=True)
        except Exception as e:
            log.info("no lyrics from YouTube Music: %s", type(e).__name__)
            return None, False
        if not answer:
            return None, True
        source = str(answer.get("source") or "").removeprefix("Source: ")
        if answer["hasTimestamps"]:
            return words.timed([(n.start_time, n.text) for n in answer["lyrics"]], source), True
        return words.plain(answer["lyrics"], source), True

    def _from_lrclib(self, track: Track) -> tuple[Lyrics | None, bool]:
        title, artist = search_names(track)
        if not title or not artist:
            return None, True
        ask = {"track_name": title, "artist_name": artist}
        if track.album:
            ask["album_name"] = track.album
        if track.duration_ms:
            ask["duration"] = str(round(track.duration_ms / 1000))
        try:
            r = self._web.get(LRCLIB, params=ask, timeout=TIMEOUT, allow_redirects=False)
            if r.status_code != 200:
                return None, r.status_code in (400, 404)
            answer = r.json()
            timed, plain = answer.get("syncedLyrics"), answer.get("plainLyrics")
            found = words.from_lrc(timed, "LRCLIB") if timed else None
            return found or (words.plain(plain, "LRCLIB") if plain else None), True
        except (requests.RequestException, ValueError, AttributeError, TypeError) as e:
            log.info("no lyrics from LRCLIB: %s", type(e).__name__)
            return None, False


def search_names(track: Track) -> tuple[str, str]:
    """Title and artist as a lyrics site knows them. Videos often have both in the title."""
    title = _NOISE.sub("", track.title).strip()
    artist = track.artists[0].removesuffix(" - Topic").strip() if track.artists else ""
    parts = re.split(r"\s+[-\u2013\u2014]\s+", title, maxsplit=1)
    if track.album is None and len(parts) == 2 and all(parts):
        artist, title = parts
    return title, artist


def _song(page: dict[str, Any], video_id: str) -> dict[str, Any]:
    return next((t for t in page.get("tracks") or [] if t.get("videoId") == video_id), {})


def _picture(song: dict[str, Any]) -> str | None:
    """The album's square picture. A video has only a still, which _cover() finds by itself."""
    pictures = [p.get("url") or "" for p in song.get("thumbnail") or []]
    return next((u for u in reversed(pictures) if "googleusercontent.com/" in u), None)


def _filled(track: Track, song: dict[str, Any]) -> Track:
    year = str(song.get("year") or "")
    artists = tuple(a["name"] for a in song.get("artists") or [] if a.get("name"))
    return replace(
        track,
        artists=track.artists or artists,
        album=track.album or (song.get("album") or {}).get("name"),
        thumbnail_url=track.thumbnail_url or _picture(song),
        year=track.year or (int(year) if re.fullmatch(r"[12]\d{3}", year, re.ASCII) else None),
    )
