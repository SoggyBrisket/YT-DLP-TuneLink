"""The words of a song, as text that both devices store and send alike: docs/data-model.md."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

MAX_BYTES = 20 * 1024  # with its escapes, this still fits in one message
MAX_SOURCE = 100
_STAMP = re.compile(r"\[(\d{2,3}):([0-5]\d)\.(\d\d)\](.*)", re.ASCII)
_LOOSE_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]", re.ASCII)


@dataclass(frozen=True)
class Lyrics:
    text: str  # if timed, each line starts with its time: [mm:ss.cc]
    timed: bool = False
    source: str = ""  # who wrote them down, to show below them

    def lines(self) -> list[tuple[int | None, str]]:
        """When each line starts, in milliseconds, and its words."""
        if not self.timed:
            return [(None, line) for line in self.text.split("\n")]
        found = []
        for line in self.text.split("\n"):
            if m := _STAMP.fullmatch(line):
                minutes, seconds, hundredths = (int(m[n]) for n in (1, 2, 3))
                found.append((minutes * 60_000 + seconds * 1000 + hundredths * 10, m[4].strip()))
        return found

    @property
    def plain(self) -> str:
        return "\n".join(words for _, words in self.lines()).strip("\n")


def clean(text: str) -> str:
    """No control characters, one kind of line end, no spaces at the ends of lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if not _is_control(c))
    text = text.encode("utf-8", "ignore").decode()  # half characters can't be stored or sent
    return "\n".join(line.strip() for line in text.split("\n")).strip("\n")


def _is_control(c: str) -> bool:
    return (c < " " and c != "\n") or "\x7f" <= c <= "\x9f"


def plain(text: str, source: str = "") -> Lyrics | None:
    return checked(Lyrics(clean(text), False, clean(source).replace("\n", " ")[:MAX_SOURCE]))


def timed(lines: Iterable[tuple[int, str]], source: str = "") -> Lyrics | None:
    made = []
    for ms, words in sorted(lines, key=lambda line: line[0]):
        hundredths = max(0, ms) // 10
        stamp = f"[{hundredths // 6000:02}:{hundredths // 100 % 60:02}.{hundredths % 100:02}]"
        made.append(stamp + clean(words).replace("\n", " "))
    source = clean(source).replace("\n", " ")[:MAX_SOURCE]
    return checked(Lyrics("\n".join(made), True, source))


def from_lrc(text: str, source: str = "") -> Lyrics | None:
    """LRC as found on the web: a line can have several times, or none if it isn't sung."""
    lines = []
    for line in clean(text).split("\n"):
        times = []
        while m := _LOOSE_STAMP.match(line):
            part = int((m[3] or "0").ljust(3, "0"))
            times.append(int(m[1]) * 60_000 + int(m[2]) * 1000 + part)
            line = line[m.end() :].lstrip()
        lines += [(ms, line) for ms in times]
    return timed(lines, source)


def checked(lyrics: Lyrics) -> Lyrics | None:
    """None if there are no words in it, or it breaks the limits. Also for what a peer sent."""
    text, source = lyrics.text, lyrics.source
    if any(map(_is_control, text + source)) or "\n" in source:
        return None
    if len(text.encode("utf-8", "replace")) > MAX_BYTES or len(source) > MAX_SOURCE:
        return None
    return lyrics if any(words.strip() for _, words in lyrics.lines()) else None
