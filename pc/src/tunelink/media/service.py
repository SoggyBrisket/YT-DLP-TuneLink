"""Search and download, as the user interface and other parts of the app see them."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from tunelink.core.model import LocalFile, Track, youtube_track_id
from tunelink.core.store import Store

from .covers import CoverFolder
from .extras import Extras
from .fetch import Fetcher
from .finder import Found
from .played import PlayedSongs
from .tags import write_tags
from .ytdlp import Progress, Waits, YtDlp, track_from_entry

log = logging.getLogger(__name__)

EXTRAS_SECONDS = 10  # how long a finished download waits for its cover and lyrics

MIME_BY_SUFFIX = {
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
}
SUFFIX_BY_MIME = {"audio/ogg": ".ogg"} | {
    m: s for s, m in MIME_BY_SUFFIX.items() if m != "audio/ogg"
}


class Source(Enum):
    YOUTUBE = "YouTube"
    YOUTUBE_MUSIC = "YouTube Music"


# Lists that anyone can be given. Liked songs, Watch later and personal mixes have other names.
_PUBLIC_LIST = re.compile(r"(?:PL|UU|FL|OLAK5uy_|RDCLAK)[A-Za-z0-9_-]{10,}")


def pasted_playlist(text: str) -> tuple[str, Source] | None:
    """The playlist that a YouTube address leads to, if the text is one."""
    if " " in text.strip() or "list=" not in text:
        return None
    try:
        url = urlsplit(text.strip() if "://" in text else f"https://{text.strip()}")
    except ValueError:
        return None
    host = (url.hostname or "").removeprefix("www.").removeprefix("m.")
    id = parse_qs(url.query).get("list", [""])[0]
    if host not in ("youtube.com", "music.youtube.com", "youtu.be"):
        return None
    if not _PUBLIC_LIST.fullmatch(id):
        return None
    return id, Source.YOUTUBE_MUSIC if host.startswith("music.") else Source.YOUTUBE


class MediaFolder:
    """Audio files on this device. File names come from a hash, never from a peer or a title."""

    def __init__(self, root: Path, store: Store):
        self.root = root
        self.store = store
        self.covers = CoverFolder(root / "covers", store)
        root.mkdir(parents=True, exist_ok=True)

    def path_for(self, track_id: str, mime: str) -> Path:
        name = hashlib.sha256(track_id.encode()).hexdigest()[:32]
        return self.root / (name + SUFFIX_BY_MIME[mime])

    def find(self, track_id: str) -> Path | None:
        f = self.store.file(track_id)
        path = self.root / f.path if f else None
        return path if path and path.is_file() else None

    def adopt(self, track_id: str, source: Path, mime: str) -> LocalFile:
        """Move a finished file into place, then record it."""
        digest = file_sha256(source)
        size = source.stat().st_size
        target = self.path_for(track_id, mime)
        os.replace(source, target)
        f = LocalFile(track_id, target.name, size, digest, mime)
        self.store.set_file(f)
        return f


def file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class MediaService:
    def __init__(
        self,
        media: MediaFolder,
        ytdlp: YtDlp | None = None,
        ytmusic: Any = None,
        extras: Extras | None = None,
        fetcher: Fetcher | None = None,
    ):
        self._media = media
        self.extras = extras or (Extras(media.store, media.covers) if media else None)
        self._ytdlp = ytdlp or YtDlp()
        self.fetcher = fetcher or Fetcher(self._ytdlp)
        self._ytmusic = ytmusic
        self.played = (
            PlayedSongs(media.root.parent / "played", self.fetch_to_play) if media else None
        )

    def stop(self) -> None:
        """End running searches and downloads, for when the app closes."""
        if self.played:
            self.played.stop()
        self._ytdlp.stop()
        if self.played:
            self.played.join()

    def search(self, query: str, source: Source, limit: int = 20) -> list[Track]:
        query = query.strip()
        if not query or pasted_playlist(query):
            return []  # `Catalog.search` finds the playlist
        if source is Source.YOUTUBE:
            return self._ytdlp.search(query, limit)
        try:
            return self._search_music(query, limit)
        except Exception:
            # ytmusicapi reads an unofficial API that changes. yt-dlp still finds the songs,
            # but gives only their titles.
            log.warning("ytmusicapi search failed, using yt-dlp instead", exc_info=True)
            url = f"https://music.youtube.com/search?q={quote(query)}#songs"
            entries = self._ytdlp.flat_list(url, limit)
            return [t for t in map(track_from_entry, entries) if t]

    def _search_music(self, query: str, limit: int) -> list[Track]:
        if self._ytmusic is None:
            from ytmusicapi import YTMusic

            self._ytmusic = YTMusic()
        found = self._ytmusic.search(query, filter="songs", limit=limit)
        return [t for t in map(track_from_music, found[:limit]) if t]

    def fetch_to_play(
        self,
        track: Track,
        folder: Path,
        on_progress: Progress,
        cancel: threading.Event,
        on_wait: Waits,
    ) -> Path:
        """For `played`, which keeps the file for a while. Asks YouTube by the same rules."""
        return self.fetcher.download_audio(
            watch_url(track.video_id), folder, on_progress, cancel, live=True, on_wait=on_wait
        )

    def download(
        self,
        track: Track,
        on_progress: Progress | None = None,
        cancel: threading.Event | None = None,
        *,
        many: bool = False,
    ) -> LocalFile:
        """Saves the song. If it was just played, that copy is used and YouTube isn't asked.
        `many`: the song is one of a long list, for which the account is never used."""
        if track.video_id is None:
            raise ValueError("only YouTube tracks can be downloaded")
        # Same disk as the library, so the last step is a rename and never half a file.
        folder = Path(tempfile.mkdtemp(prefix=".download-", dir=self._media.root))
        try:
            path, _ = download_with(
                lambda: (
                    self.played.copy_to(track.id, folder, on_progress, cancel)
                    or self.fetcher.download_audio(
                        watch_url(track.video_id), folder, on_progress, cancel, many=many
                    )
                ),
                lambda: self._extras_of(track),
            )
            mime = MIME_BY_SUFFIX.get(path.suffix.lower())
            if mime is None:
                raise ValueError(f"unexpected audio type {path.suffix}")
            return self._media.adopt(track.id, path, mime)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _extras_of(self, track: Track) -> Found:
        self.extras.fetch(track)
        cover = self._media.covers.find(track.id)
        details = self._media.store.track(track.id) or track
        lyrics = self._media.store.lyrics(track.id)
        return Found(details, cover.read_bytes() if cover else None, lyrics)


def download_with(
    download: Callable[[], Path], look_up: Callable[[], Found]
) -> tuple[Path, Found | None]:
    """Download a song and look for its cover, details and lyrics at the same time, then write them
    into the file. The song never waits long for them, and never fails because of them."""
    found: list[Found] = []

    def look() -> None:
        try:
            found.append(look_up())
        except Exception as e:
            log.warning("no cover or lyrics for this song: %s", type(e).__name__)

    looking = threading.Thread(target=look, name="look up", daemon=True)
    looking.start()
    path = download()
    looking.join(EXTRAS_SECONDS)
    if not found:
        return path, None
    write_tags(path, found[0].track, found[0].cover, found[0].lyrics)
    return path, found[0]


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def track_from_music(r: dict[str, Any]) -> Track | None:
    if not r.get("videoId"):
        return None
    seconds = r.get("duration_seconds")
    thumbnails = r.get("thumbnails") or []
    return Track(
        id=youtube_track_id(r["videoId"]),
        title=r.get("title") or r["videoId"],
        artists=tuple(a["name"] for a in r.get("artists") or [] if a.get("name")),
        album=(r.get("album") or {}).get("name"),
        duration_ms=seconds * 1000 if seconds else None,
        thumbnail_url=thumbnails[-1].get("url") if thumbnails else None,
    )
