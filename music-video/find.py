"""Finds the music video of a song, and where YouTube has its picture and sound. Always as a guest."""

from __future__ import annotations

import re
import sys
import threading
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

# What YouTube Music calls a video by the artist. Songs that only show their cover have another type.
OFFICIAL = "MUSIC_VIDEO_TYPE_OMV"
# An artist's channel also has uploads without a real video, and other things about the song.
NOT_IT = re.compile(
    r"\b(audio|lyrics?|letra|paroles|visuali[sz]er|karaoke|reaction|teaser|trailer|snippet|"
    r"instrumental|cover|slowed|sped up|nightcore|8d|behind the scenes|making of|interview)\b"
)
LATER = re.compile(r"\b(live|remix|acoustic|session|performance|tour|concert|edit|version)\b")
BRACKETS = re.compile(r"[(\[][^)\]]*[)\]]")
GUESTS = re.compile(r"\s(?:feat|ft|featuring)\b\.?.*", re.IGNORECASE)
SUFFIX = re.compile(
    r"\b(remaster\w*|version|edit|\w*mix|live|mono|stereo|bonus|single|from|acoustic|demo|original)\b",
    re.IGNORECASE,
)
BUSY = "YouTube wants fewer questions for now, so covers stay for an hour."
MOST = 5  # videos of one song to choose from


@dataclass(frozen=True)
class Video:
    id: str
    title: str
    artist: str


@dataclass(frozen=True)
class Place:
    """Where the video is: its picture, and its sound, which is only compared with the song's."""

    picture: str
    sound: str
    headers: dict[str, str]


class Trouble(Exception):
    """Something the person can be told."""


class Busy(Trouble):
    """YouTube wants to be left alone for a while."""


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "").replace("'", "")
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def names(title: str, artists: Iterable[str]) -> tuple[str, list[str]]:
    """The song's plain name and its artists. Songs from someone's upload are often called
    "Artist - Song (Official Audio)", with the uploader as the artist."""
    artists = [re.sub(r"( - Topic|VEVO)$", "", a).strip() for a in artists]
    plain = GUESTS.sub("", BRACKETS.sub("", title)).strip() or title
    left, dash, right = plain.partition(" - ")
    if dash and left.strip() and right.strip():
        known = fold(left) in {fold(a) for a in artists}
        # "Song - Remastered 2011" has a dash too.
        if known or not SUFFIX.search(right):
            return right.strip(), artists if known else [left.strip(), *artists]
        plain = left.strip()
    return plain, artists


def has(words: str, text: str) -> bool:
    return bool(words) and f" {words} " in f" {text} "


def choose(
    results: list[dict[str, Any]], title: str, artists: Iterable[str], ms: int | None
) -> list[Video]:
    """The real videos of this song among what the search found, the likeliest first."""
    name, by = names(title, artists)
    whole, name = fold(title), fold(name)
    by = [a for a in map(fold, by) if a]
    good = []
    for n, r in enumerate(results):
        if not isinstance(r, dict) or r.get("videoType") != OFFICIAL or not r.get("videoId"):
            continue
        called = str(r.get("title") or "")
        makers = [str(a.get("name") or "") for a in r.get("artists") or [] if isinstance(a, dict)]
        text = fold(called)
        everything = fold(" ".join([called, *(re.sub("VEVO$", "", m) for m in makers)]))
        if not has(name, text) or (by and not any(has(a, everything) for a in by)):
            continue
        other = [w for w in NOT_IT.findall(text) if not has(w, whole)]
        seconds = r.get("duration_seconds")
        if other or (ms and isinstance(seconds, int) and seconds * 1000 < ms / 2):
            continue
        later = any(not has(w, whole) for w in LATER.findall(text))
        good.append(
            (later, "official" not in text, n, Video(r["videoId"], called, ", ".join(makers)))
        )
    return [v for *_, v in sorted(good, key=lambda g: g[:3])][:MOST]


class Quiet:
    """yt-dlp would write to where TuneLink listens."""

    def debug(self, text: str) -> None: ...

    def warning(self, text: str) -> None: ...

    def error(self, text: str) -> None:
        print(text[:500], file=sys.stderr, flush=True)  # TuneLink puts it in its log


def formats(height: int) -> str:
    """H.264 first, because every PC plays it easily. The smallest sound will do, nobody hears it."""
    pick, sound = f"[protocol=https][height<={height}]", "wa[protocol=https]"
    return f"bv{pick}[vcodec^=avc1]+{sound}/bv{pick}+{sound}/b{pick}"


class YouTube:
    def __init__(self, components: str = ""):
        """`components` is TuneLink's folder with a newer yt-dlp and ytmusicapi, or ""."""
        if components and components not in sys.path:
            sys.path.insert(0, components)
        self._music = None
        self._lock = threading.Lock()  # one question at a time

    def videos(self, title: str, artists: list[str], ms: int | None) -> list[Video]:
        name, by = names(title, artists)
        try:
            with self._lock:
                if self._music is None:
                    from ytmusicapi import YTMusic

                    self._music = YTMusic()
                words = " ".join([*by[:1], name])[:200]
                found = self._music.search(words, filter="videos", limit=20)
        except Exception as e:  # its text can hold the whole answer
            print(f"no search: {type(e).__name__}", file=sys.stderr, flush=True)
            raise Trouble("YouTube Music didn't answer. Please try again.") from e
        return choose(found, title, artists, ms)

    def place(self, video: Video, height: int, stopped: threading.Event) -> Place:
        import yt_dlp

        args = ["--ignore-config", "--no-playlist", *js_runtime(), "-f", formats(height)]
        options = yt_dlp.parse_options(args).ydl_opts | {"logger": Quiet(), "quiet": True}
        try:
            with self._lock, yt_dlp.YoutubeDL(options) as ydl:
                url = f"https://www.youtube.com/watch?v={video.id}"
                info = ydl.extract_info(url, download=False)
        except Exception as e:
            text = why(str(e))
            raise (Busy if text == BUSY else Trouble)(text) from e
        parts = info.get("requested_formats") or [info]
        # YouTube hands it out only once its adverts would be over.
        wait = max(p.get("available_at") or 0 for p in parts) - time.time()
        stopped.wait(min(max(wait, 0), 60))
        headers = dict(parts[0].get("http_headers") or {})
        return Place(parts[0]["url"], parts[-1]["url"], headers)


def js_runtime() -> list[str]:
    try:
        import deno

        return ["--js-runtimes", f"deno:{deno.find_deno_bin()}"]
    except (ImportError, FileNotFoundError):
        return []


def why(said: str) -> str:
    low = said.lower()
    if "rate-limited" in low or "not a bot" in low or "429" in low:
        return BUSY
    if "sign in" in low or "age" in low.split() or "private" in low:
        return "YouTube shows this video only to people who are signed in."
    if "requested format" in low:
        return "YouTube doesn't give this video in a way that can be played here."
    if "country" in low or "not available" in low or "unavailable" in low:
        return "YouTube doesn't show this video here."
    return "YouTube didn't give the video. Please try again."
