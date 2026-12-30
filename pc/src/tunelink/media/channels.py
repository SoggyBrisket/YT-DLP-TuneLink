"""Finds YouTube channels and their newest videos, always as a guest.

YouTube has a small public list for every channel, made for feed readers: its 15 newest videos,
Shorts and livestreams among them. It fails for some hours on many days, so the channel's page,
read by yt-dlp, stands in for it."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import pairwise
from typing import Any
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree

import requests

from tunelink import __version__
from tunelink.core.model import VIDEO_ID

from .ytdlp import YtDlp, YtDlpError

log = logging.getLogger(__name__)

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id="
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
PLAYLIST_ID = re.compile(r"PL[A-Za-z0-9_-]{10,60}")
NO_TAB = "does not have a"  # yt-dlp: This channel does not have a podcasts tab
_NUMBERED = (
    re.compile(r"^([^\W\d][^\d,|]{1,40}?)[\s#:.\-–]*(\d{1,4})(?!\d)"),
    re.compile(r"(?<!\w)(episode|ep)\b[\s#:.\-–]*(\d{1,4})(?!\d)", re.I),
)
MAX_FEED_BYTES = 2_000_000
MAX_TITLE = 300
_HOSTS = re.compile(r"(www\.|m\.|music\.)?youtube\.com|youtu\.be")
_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_CHANNELS_ONLY = "EgIQAg%3D%3D"  # YouTube's own search filter


class FeedError(Exception):
    pass


@dataclass(frozen=True)
class FoundChannel:
    id: str
    name: str
    picture: str | None = None
    about: str = ""  # such as "1.2M subscribers"


@dataclass(frozen=True)
class Upload:
    id: str
    title: str
    published: int | None = None  # ms
    duration_ms: int | None = None
    is_short: bool = False
    is_rough: bool = False  # the date is only from "3 years ago"


@dataclass(frozen=True)
class Playlist:
    id: str
    name: str


def _open(url: str) -> bytes:
    headers = {"User-Agent": f"TuneLink/{__version__}"}
    try:
        with requests.get(
            url, headers=headers, timeout=30, stream=True, allow_redirects=False
        ) as answer:
            if answer.status_code != 200:
                raise FeedError(f"YouTube answered {answer.status_code}")
            data = b""
            for block in answer.iter_content(1 << 16):
                data += block
                if len(data) > MAX_FEED_BYTES:
                    raise FeedError("YouTube's list is too long")
            return data
    except requests.RequestException as e:
        raise FeedError(type(e).__name__) from None


def read_feed(channel_id: str) -> list[Upload]:
    """Newest first."""
    return parse_feed(_open(FEED + quote(channel_id)))


def parse_feed(data: bytes) -> list[Upload]:
    if b"<!DOCTYPE" in data[:2000]:  # a web page, or something that defines entities
        raise FeedError("YouTube answered with something else")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        raise FeedError("YouTube's list can't be read") from None
    if root.tag != f"{_ATOM}feed":
        raise FeedError("YouTube answered with something else")
    found = []
    for entry in root.iter(f"{_ATOM}entry"):
        id = entry.findtext(f"{_YT}videoId") or ""
        link = entry.find(f"{_ATOM}link")
        try:
            at = datetime.fromisoformat(entry.findtext(f"{_ATOM}published") or "")
        except ValueError:
            continue
        if VIDEO_ID.fullmatch(id):
            address = link.get("href", "") if link is not None else ""
            title = entry.findtext(f"{_ATOM}title") or id
            published = int(at.timestamp() * 1000)
            found.append(Upload(id, _clean(title), published, None, "/shorts/" in address))
    return found


def read_lists(ytdlp: YtDlp, channel_id: str, tab: str) -> list[Playlist]:
    """What the channel shows under "podcasts" or "playlists". Empty if it has no such tab."""
    try:
        entries = ytdlp.flat_list(f"https://www.youtube.com/channel/{channel_id}/{tab}", 100)
    except YtDlpError as e:
        if NO_TAB in str(e):
            return []
        raise
    found = {str(e.get("id")): _clean(str(e.get("title") or "")) for e in entries}
    return [Playlist(id, name or id) for id, name in found.items() if PLAYLIST_ID.fullmatch(id)]


def read_page(ytdlp: YtDlp, channel_id: str, limit: int) -> list[list[Upload]]:
    """The channel's videos and its livestreams, each newest first."""
    lists = []
    problem = None
    for tab in ("videos", "streams"):
        url = f"https://www.youtube.com/channel/{channel_id}/{tab}"
        try:
            entries = ytdlp.dated_list(url, limit)
        except YtDlpError as e:
            if e.refused:
                raise
            problem = e  # many channels have no livestreams
            continue
        lists.append(_dated([u for u in map(_upload, entries) if u]))
    if not lists:
        raise problem
    return lists


def read_playlist(ytdlp: YtDlp, id: str, limit: int) -> tuple[list[Upload], bool]:
    """Newest first, whatever its own order is. And whether new ones appear at its top, so that
    reading that is enough."""
    entries = ytdlp.dated_list(f"https://www.youtube.com/playlist?list={quote(id)}", limit)
    uploads = [u for u in map(_upload, entries) if u]
    dates = [u.published for u in uploads if u.published is not None]
    rises = sum(a < b for a, b in pairwise(dates))
    falls = sum(a > b for a, b in pairwise(dates))
    if rises > falls:
        uploads.reverse()
    return _dated(uploads), rises <= len(dates) // 50


def numbered(uploads: list[Upload]) -> list[str]:
    """What stands before the number in the titles, if they are counted: "PKA" for "PKA 836 W/ …"
    after "PKA 835 …". There can be several shows. `uploads`: newest first."""
    names: dict[str, str] = {}
    counts: dict[str, list[int]] = {}
    for u in uploads:
        for pattern in _NUMBERED:
            if found := pattern.search(u.title):
                name = found[1].strip()
                key = name.casefold()
                names.setdefault(key, name)
                counts.setdefault(key, []).append(int(found[2]))
                break
    return [names[key] for key, numbers in counts.items() if _counts_up(numbers)]


def _counts_up(newest_first: list[int]) -> bool:
    steps = [a - b for a, b in pairwise(newest_first)]
    # Not every one: a number can be mistyped, and a rough date can swap two.
    return len(set(newest_first)) >= 4 and sum(0 < s <= 5 for s in steps) >= 0.7 * len(steps)


def _dated(uploads: list[Upload]) -> list[Upload]:
    """YouTube's page only says "3 years ago", so the list's order decides between equal ones. One
    without a date, such as a premiere, gets the date of the one below it."""
    done, below = [], None
    for n, u in reversed(list(enumerate(uploads))):
        at = below if u.published is None else u.published
        below = at
        done.append(replace(u, published=None if at is None else at - n, is_rough=True))
    return done[::-1]


def _upload(entry: dict[str, Any]) -> Upload | None:
    id, seconds, at = str(entry.get("id") or ""), entry.get("duration"), entry.get("timestamp")
    title = _clean(str(entry.get("title") or id))
    if not VIDEO_ID.fullmatch(id) or title in ("[Private video]", "[Deleted video]"):
        return None
    ms = int(seconds * 1000) if seconds else None
    is_short = "/shorts/" in str(entry.get("url") or "")
    return Upload(id, title, int(at * 1000) if at else None, ms, is_short)


def find(ytdlp: YtDlp, text: str) -> list[FoundChannel]:
    """A channel by its link, @name, or a link to one of its videos; else a search."""
    text = " ".join(text.split())
    if CHANNEL_ID.fullmatch(text):
        text = f"https://www.youtube.com/channel/{text}"
    elif re.fullmatch(r"@[\w.\-·]+", text):
        text = f"https://www.youtube.com/{quote(text, safe='@')}"
    elif re.match(r"(www\.|m\.)?(youtube\.com|youtu\.be)/", text, re.I):
        text = f"https://{text}"
    if re.match(r"https?://", text, re.I):
        parts = urlsplit(text)
        if not _HOSTS.fullmatch((parts.hostname or "").lower()):
            raise YtDlpError("That isn't a link to YouTube.")
        page = ytdlp.flat_page(parts._replace(scheme="https", netloc=parts.hostname).geturl(), 1)
        found = _channel(page)
        if found is None:
            raise YtDlpError("There is no channel behind that link.")
        return [found]
    url = f"https://www.youtube.com/results?search_query={quote(text)}&sp={_CHANNELS_ONLY}"
    return [c for c in map(_channel, ytdlp.flat_list(url, 8)) if c]


def _channel(entry: dict[str, Any]) -> FoundChannel | None:
    id = str(entry.get("channel_id") or entry.get("id") or "")
    if not CHANNEL_ID.fullmatch(id):
        return None
    name = entry.get("channel") or entry.get("uploader") or entry.get("title") or id
    followers = entry.get("channel_follower_count")
    about = f"{followers:,} subscribers" if isinstance(followers, int) else ""
    # A video's own pictures are of the video.
    pictures = [] if entry.get("duration") else entry.get("thumbnails") or []
    return FoundChannel(id, _clean(str(name)), _avatar(pictures), about)


def _avatar(pictures: list[dict[str, Any]]) -> str | None:
    square = [
        p for p in pictures
        if p.get("url") and ("avatar" in str(p.get("id")) or p.get("width") == p.get("height"))
    ]  # fmt: skip
    sized = [p for p in square if p.get("width")]
    best = max(sized, key=lambda p: p["width"]) if sized else (square or [None])[0]
    if best is None:
        return None
    url = str(best["url"])
    return f"https:{url}" if url.startswith("//") else url


def _clean(title: str) -> str:
    return " ".join(title.split())[:MAX_TITLE]
