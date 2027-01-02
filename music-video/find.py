"""Finds the music video of a song, and where YouTube has its picture and sound. Always as a guest."""

from __future__ import annotations

import io
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import av
import requests

# An artist's channel also has uploads without a real video, and other things about the song.
NOT_IT = re.compile(
    r"\b(audio|lyrics?|letra|legendad[oa]|paroles|visuali[sz]er|karaoke|reaction|teaser|trailer|"
    r"snippet|instrumental|cover|slowed|sped up|nightcore|8d|behind the scenes|making of|interview|"
    r"tutorial|lesson|piano|drums?|bass|guitar|parody|mashup|fan ?made|unofficial|full album|"
    r"playlist|[0-9]+ hours?|loop|shorts?|bass boosted|explained|breakdown|ai)\b"
)
VIDEO = re.compile(
    r"\b(music video|official video|official \w+ video|videoclip|video clip|mv|m v)\b"
)
TOPIC = re.compile(r" - Topic$", re.IGNORECASE)  # songs with a cover, put there by YouTube itself
CHANNEL = re.compile(r"(official|vevo|music|band|tv|channel)+$")
LATER = re.compile(r"\b(live|remix|acoustic|session|performance|tour|concert|edit|version)\b")
BRACKETS = re.compile(r"[(\[][^)\]]*[)\]]")
GUESTS = re.compile(r"\s(?:feat|ft|featuring)\b\.?.*", re.IGNORECASE)
SUFFIX = re.compile(
    r"\b(remaster\w*|version|edit|\w*mix|live|mono|stereo|bonus|single|from|acoustic|demo|original)\b",
    re.IGNORECASE,
)
BUSY = "YouTube asks for a break, because it got too many questions from this internet address."
RESULTS = 15
MOMENTS = "https://i.ytimg.com/vi"
STILL = 3.0  # the same picture twice differs by less, because of how it is stored
MOST = 5  # videos of one song to choose from
# One try each, and nothing that isn't needed here, such as the page's comments and suggestions.
SPARING = (
    "--ignore-config", "--extractor-retries", "0",
    "--extractor-args", "youtube:player_skip=initial_data;skip=dash,translated_subs",
)  # fmt: skip


@dataclass(frozen=True)
class Video:
    id: str
    title: str
    artist: str
    seconds: int = 0


@dataclass(frozen=True)
class File:
    """One file, or with `in_parts` a list (HLS) of many short ones."""

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    in_parts: bool = False


@dataclass(frozen=True)
class Place:
    """Where the video is: its picture, the best way to get it first, and its sound, which is only
    compared with the song's."""

    pictures: list[File]
    sounds: list[File]


class Trouble(Exception):
    """Something the person can be told, and what yt-dlp said in full."""

    def __init__(self, text: str, detail: str = "") -> None:
        super().__init__(text)
        self.detail = detail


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


def squeeze(text: str) -> str:
    return fold(text).replace(" ", "")


def is_of(channel: str, artist: str) -> bool:
    """Whether it is the artist's channel by its name, such as RosaValeVEVO."""
    channel, artist = squeeze(channel), squeeze(artist)
    names = {channel, CHANNEL.sub("", channel)}
    return bool(artist) and bool(names & {artist, artist.removeprefix("the")})


def choose(
    results: Iterable[Any], title: str, artists: Iterable[str], ms: int | None
) -> list[Video]:
    """The real videos of this song among what the search on YouTube found, the likeliest first."""
    name, by = names(title, artists)
    whole, name = fold(title), fold(name)
    by = [a for a in by if fold(a)]
    good = []
    for n, r in enumerate(results):
        if not isinstance(r, dict) or not r.get("id") or r.get("live_status") == "is_live":
            continue
        called, channel = (
            str(r.get("title") or ""),
            str(r.get("channel") or r.get("uploader") or ""),
        )
        text = fold(called)
        theirs = any(is_of(channel, a) for a in by)
        if TOPIC.search(channel) or not has(name, text):
            continue
        if by and not theirs and not any(has(fold(a), text) for a in by):
            continue
        if any(not has(w, whole) for w in NOT_IT.findall(text)):
            continue
        ours, length = (ms or 0) / 1000, r.get("duration")
        known = ours and isinstance(length, (int, float))
        if known and not ours / 2 <= length <= max(ours * 2.5, ours + 360):
            continue
        # Labels put videos on channels of their own. A stranger's copy has to say what it is.
        marked, verified = VIDEO.search(text) is not None, r.get("channel_is_verified") is True
        if not (theirs or marked):
            continue
        later = any(not has(w, whole) for w in LATER.findall(text))
        rank = (later, not marked, not (theirs or verified), not theirs, n)
        video = Video(str(r["id"]), called, channel, int(length or 0))
        good.append((rank, video))
    return [v for _, v in sorted(good, key=lambda g: g[0])][:MOST]


def grey(frame: av.VideoFrame) -> bytes:
    """Very small and without colours."""
    plane = frame.reformat(32, 24, "gray").planes[0]
    data = bytes(plane)
    return b"".join(data[y * plane.line_size :][:32] for y in range(24))


def unlike(a: bytes, b: bytes) -> float:
    """How far the lightness is apart, on average, from 0 to 255."""
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


class Quiet:
    """yt-dlp would write to where TuneLink listens."""

    def __init__(self) -> None:
        self.warnings: list[str] = []  # the cause is often in one, before an error that says little

    def debug(self, text: str) -> None: ...

    def warning(self, text: str) -> None:
        self.warnings.append(text)
        print(text[:500], file=sys.stderr, flush=True)

    def error(self, text: str) -> None:
        print(text[:500], file=sys.stderr, flush=True)  # TuneLink puts it in its log


def _lines(f: dict[str, Any]) -> int:
    return f.get("height") if isinstance(f.get("height"), int) else 0


def pick(found: Iterable[dict[str, Any]], height: int) -> Place:
    """YouTube gives a video as whole files, in short parts, or both. Which of them depends on what
    it thinks of who asks, so all of them are taken."""
    pictures, sounds = [], []
    for f in found:
        way = str(f.get("protocol") or "")
        if f.get("has_drm") or not f.get("url") or way not in ("https", "m3u8", "m3u8_native"):
            continue
        file = File(f["url"], dict(f.get("http_headers") or {}), way != "https")
        picture, sound = (f.get(k) not in (None, "none") for k in ("vcodec", "acodec"))
        if picture and 0 < _lines(f) <= height:
            # H.264 first, because every PC plays it easily. Nobody hears the sound that may be in it.
            easy = str(f["vcodec"]).startswith("avc1")
            pictures.append(((easy, _lines(f), not file.in_parts, not sound), file))
        if sound or (not picture and f.get("vcodec") == "none"):  # some lists don't name the sound
            sounds.append(((not picture, not file.in_parts, -(f.get("tbr") or 0)), file))
    best = lambda files: [f for _, f in sorted(files, key=lambda g: g[0], reverse=True)]
    pictures = best(pictures)
    # The best of each way: if YouTube refuses one of them, the other may still work.
    ways = {f.in_parts: f for f in reversed(pictures)}
    return Place([f for f in pictures if ways[f.in_parts] is f], best(sounds)[:2])


class YouTube:
    def __init__(self, components: str = ""):
        """`components` is TuneLink's folder with a newer yt-dlp and ytmusicapi, or ""."""
        if components and components not in sys.path:
            sys.path.insert(0, components)
        self._lock = threading.Lock()  # one question at a time
        self._asking: dict[str, Any] = {}  # kept, so that YouTube's player code is loaded only once

    def videos(self, title: str, artists: list[str], ms: int | None) -> list[Video]:
        """From YouTube itself. YouTube Music mostly has the song with its cover."""
        name, by = names(title, artists)
        words = " ".join([*by[:1], name])[:200]
        args = ["--flat-playlist"]
        found = self._ask(args, f"ytsearch{RESULTS}:{words} official music video").get("entries")
        videos = choose(found or [], title, artists, ms)
        while videos and self.is_still(videos[0]):  # the others are looked at if they get there
            del videos[0]
        return videos

    def _ask(self, args: list[str], what: str) -> dict[str, Any]:
        import yt_dlp

        with self._lock:
            quiet = Quiet()
            try:
                ydl = self._asking.get(" ".join(args))
                if ydl is None:
                    # As a program, yt-dlp only writes an error down and gives nothing back.
                    options = yt_dlp.parse_options([*SPARING, *args]).ydl_opts | {
                        "quiet": True, "ignoreerrors": False,
                    }  # fmt: skip
                    ydl = self._asking[" ".join(args)] = yt_dlp.YoutubeDL(options)
                ydl.params["logger"] = quiet
                info = ydl.extract_info(what, download=False)
            except Exception as e:
                # YouTube's refusal is often only in a warning, before an error that says little.
                every = [str(e), *quiet.warnings]
                text = BUSY if any(why(said) == BUSY for said in every) else why(str(e))
                detail = " | ".join(
                    re.split(r"; please report|\n", said)[0][:400] for said in every[:5]
                )
                if text == BUSY:
                    raise Busy(BUSY, detail) from e
                raise Trouble(f"{text} {plainly(str(e))}", detail) from e
        if not isinstance(info, dict):
            raise Trouble("YouTube gave an empty answer. Please try again.")
        return info

    def is_still(self, video: Video) -> bool:
        """Whether it only shows a picture. YouTube has small pictures of three moments of each."""
        try:
            moments = [self._moment(video.id, n) for n in (1, 2, 3)]
        except (OSError, ValueError, av.FFmpegError) as e:
            print(f"no moments: {type(e).__name__}", file=sys.stderr, flush=True)
            return False
        return max(unlike(moments[0], moments[1]), unlike(moments[1], moments[2])) < STILL

    def _moment(self, id: str, n: int) -> bytes:
        answer = requests.get(f"{MOMENTS}/{quote(id, safe='')}/{n}.jpg", timeout=10)
        answer.raise_for_status()
        with av.open(io.BytesIO(answer.content)) as file:
            return grey(next(file.decode(video=0)))

    def place(self, video: Video, height: int, stopped: threading.Event) -> Place:
        args = ["--no-playlist", *js_runtime(), "-f", "bv*/b/ba"]
        info = self._ask(args, f"https://www.youtube.com/watch?v={video.id}")
        found = info.get("formats") or [info]
        place = pick(found, height)
        if not place.pictures:
            ways = sorted({f"{f.get('protocol')} {_lines(f)}" for f in found})
            print(f"no usable picture among {ways}", file=sys.stderr, flush=True)
            raise Trouble(
                f"YouTube gave no picture that can be played. It has: {', '.join(ways)[:200]}"
            )
        # YouTube hands it out only once its adverts would be over.
        wait = max(f.get("available_at") or 0 for f in found) - time.time()
        stopped.wait(min(max(wait, 0), 60))
        return place


def plainly(said: str, who: str = "YouTube's answer") -> str:
    """yt-dlp's own words, short enough to show."""
    said = re.sub(r"^(ERROR: )?(\[[\w:]+\] )?([\w-]{11}: )?", "", said.strip().partition("\n")[0])
    said = re.sub(r"https?://\S+", "…", said)
    return f"{who}: {said[:250]}" if said else ""


def js_runtime() -> list[str]:
    try:
        import deno

        return ["--js-runtimes", f"deno:{deno.find_deno_bin()}"]
    except (ImportError, FileNotFoundError):
        return []


def why(said: str) -> str:
    low = said.lower()
    if any(w in low for w in ("rate-limit", "too many requests", "not a bot", "http error 429")):
        return BUSY
    if any(w in low for w in ("sign in", "your age", "age-restricted", "private")):
        return "YouTube shows this video only to people who are signed in."
    if "requested format" in low:
        return "YouTube gave nothing of this video that can be played."
    if "country" in low or "not available" in low or "unavailable" in low:
        return "YouTube doesn't show this video here."
    return "YouTube didn't give the video. Please try again."
