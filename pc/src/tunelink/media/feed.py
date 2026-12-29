"""Reads one YouTube list as the signed-in person. Runs as a separate program, like yt-dlp.

    python -m tunelink.media.feed [folder with a newer yt-dlp]

The request comes in through stdin, because a command line can be seen by other programs, and
yt-dlp's own way of taking cookies needs them in a plain file. The answer goes to stdout and
never contains them.
"""

from __future__ import annotations

import io
import json
import sys
from typing import Any

_ENDED = ("cookies are no longer valid", "login details are needed")


class _Messages:
    """yt-dlp's messages, kept to tell an ended sign-in from other trouble."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def debug(self, message: str) -> None:
        pass

    info = debug

    def warning(self, message: str) -> None:
        self.lines.append(message)

    error = warning


def read(request: dict[str, Any]) -> dict[str, Any]:
    import yt_dlp

    messages = _Messages()
    options = {
        "cookiefile": io.StringIO(request["cookies"]),  # holds none when asking as a visitor
        "extract_flat": True,
        "playlistend": request["limit"],
        "logger": messages,
        "noprogress": True,
        "mark_watched": False,
        "cachedir": False,
    }
    answer: dict[str, Any] = {"entries": [], "error": None, "trouble": False}
    with yt_dlp.YoutubeDL(options) as ydl:
        try:
            info = ydl.extract_info(request["url"], download=False) or {}
            if info.get("_type") == "url":  # YouTube's address for a list can lead to another
                info = ydl.extract_info(info["url"], download=False) or {}
            answer["title"] = info.get("title")
            answer["entries"] = [_entry(e) for e in info.get("entries") or () if e]
        except yt_dlp.utils.YoutubeDLError as e:
            answer["error"] = str(e).removeprefix("ERROR: ")
            answer["trouble"] = _is_trouble(e)
    said = " ".join([*messages.lines, answer["error"] or ""]).lower()
    answer["ended"] = any(words in said for words in _ENDED)
    return answer


def _is_trouble(e: BaseException | None) -> bool:
    """YouTube wasn't reached or refuses this much traffic, so it said nothing about the list."""
    from yt_dlp.networking.exceptions import HTTPError, RequestError

    text = str(e).lower()
    if "not a bot" in text or "too many requests" in text or "rate-limit" in text:
        return True
    while e is not None:
        if isinstance(e, HTTPError):
            return e.status == 429 or e.status >= 500
        if isinstance(e, RequestError):
            return True
        inner = getattr(e, "exc_info", None)
        e = getattr(e, "cause", None) or (inner[1] if inner and inner[1] is not e else None)
    return False


def _entry(e: dict[str, Any]) -> dict[str, Any]:
    names = ("id", "ie_key", "title", "channel", "uploader", "duration", "live_status")
    pictures = [{"url": t["url"]} for t in e.get("thumbnails") or () if t.get("url")]
    return {n: e.get(n) for n in names} | {"thumbnails": pictures[-1:]}


def main() -> None:
    if len(sys.argv) > 1:
        sys.path.insert(0, sys.argv[1])
    request = json.loads(sys.stdin.buffer.read())
    sys.stdout.buffer.write(json.dumps(read(request)).encode())


if __name__ == "__main__":
    main()
