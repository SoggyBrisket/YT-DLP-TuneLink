"""The types every part of the app shares. The wire form is defined in docs/data-model.md."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")

VersionVector = dict[str, int]


@dataclass(frozen=True)
class Position:
    """What a library holds: the newest change by each actor, and those changes' marks."""

    vv: VersionVector
    marks: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Track:
    id: str  # "yt:<videoId>" or "file:<sha256>"
    title: str
    artists: tuple[str, ...] = ()
    album: str | None = None
    duration_ms: int | None = None
    thumbnail_url: str | None = None

    @property
    def video_id(self) -> str | None:
        kind, _, value = self.id.partition(":")
        return value if kind == "yt" and VIDEO_ID.fullmatch(value) else None

    def to_fields(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "artists": list(self.artists),
            "album": self.album,
            "duration_ms": self.duration_ms,
            "thumbnail_url": self.thumbnail_url,
        }

    @classmethod
    def from_fields(cls, id: str, f: dict[str, Any]) -> Track:
        return cls(
            id=id,
            title=str(f.get("title") or id),
            artists=tuple(str(a) for a in f.get("artists") or ()),
            album=f.get("album"),
            duration_ms=f.get("duration_ms"),
            thumbnail_url=f.get("thumbnail_url"),
        )


def youtube_track_id(video_id: str) -> str:
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError(f"not a YouTube video id: {video_id!r}")
    return f"yt:{video_id}"


@dataclass(frozen=True)
class Playlist:
    id: str
    name: str
    track_count: int = 0


@dataclass(frozen=True)
class PlaylistItem:
    id: str
    playlist_id: str
    rank: str
    track: Track


@dataclass(frozen=True)
class LocalFile:
    """Audio held on this device. Never synced as a record: each device lists its own."""

    track_id: str
    path: str
    size: int
    sha256: str
    mime: str


@dataclass(frozen=True)
class Removals:
    """What applying a peer's changes would take out of view on this device."""

    tracks: tuple[str, ...] = ()
    playlists: tuple[str, ...] = ()
    items: int = 0

    @property
    def is_large(self) -> bool:
        return len(self.tracks) >= 20 or len(self.playlists) >= 3 or self.items >= 50


@dataclass(frozen=True)
class Peer:
    static_key: bytes
    device_id: str
    name: str
    paired_at: int
