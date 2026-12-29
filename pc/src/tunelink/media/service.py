"""Search and download, as the user interface and other parts of the app see them."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import threading
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import quote

from tunelink.core.model import LocalFile, Track, youtube_track_id
from tunelink.core.store import Store

from .ytdlp import Progress, YtDlp, track_from_entry

log = logging.getLogger(__name__)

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


class MediaFolder:
    """Audio files on this device. File names come from a hash, never from a peer or a title."""

    def __init__(self, root: Path, store: Store):
        self.root = root
        self._store = store
        root.mkdir(parents=True, exist_ok=True)

    def path_for(self, track_id: str, mime: str) -> Path:
        name = hashlib.sha256(track_id.encode()).hexdigest()[:32]
        return self.root / (name + SUFFIX_BY_MIME[mime])

    def find(self, track_id: str) -> Path | None:
        f = self._store.file(track_id)
        path = self.root / f.path if f else None
        return path if path and path.is_file() else None

    def adopt(self, track_id: str, source: Path, mime: str) -> LocalFile:
        """Move a finished file into place, then record it."""
        digest = file_sha256(source)
        size = source.stat().st_size
        target = self.path_for(track_id, mime)
        os.replace(source, target)
        f = LocalFile(track_id, target.name, size, digest, mime)
        self._store.set_file(f)
        return f


def file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class MediaService:
    def __init__(self, media: MediaFolder, ytdlp: YtDlp | None = None, ytmusic: Any = None):
        self._media = media
        self._ytdlp = ytdlp or YtDlp()
        self._ytmusic = ytmusic

    def stop(self) -> None:
        """End running searches and downloads, for when the app closes."""
        self._ytdlp.stop()

    def search(self, query: str, source: Source, limit: int = 20) -> list[Track]:
        query = query.strip()
        if not query:
            return []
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

    def download(
        self,
        track: Track,
        on_progress: Progress | None = None,
        cancel: threading.Event | None = None,
    ) -> LocalFile:
        if track.video_id is None:
            raise ValueError("only YouTube tracks can be downloaded")
        # Same disk as the library, so the last step is a rename and never half a file.
        folder = Path(tempfile.mkdtemp(prefix=".download-", dir=self._media.root))
        try:
            path = self._ytdlp.download_audio(
                watch_url(track.video_id), folder, on_progress, cancel
            )
            mime = MIME_BY_SUFFIX.get(path.suffix.lower())
            if mime is None:
                raise ValueError(f"unexpected audio type {path.suffix}")
            return self._media.adopt(track.id, path, mime)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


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
