"""Gets one video: YouTube gives picture and sound as two files, which are joined here.

Nothing is encoded again. PyAV, which contains ffmpeg's libraries, only puts both into one file."""

from __future__ import annotations

import heapq
import json
import logging
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ytdlp import Cancelled, Progress, Steps, YtDlp, YtDlpError, _error

log = logging.getLogger(__name__)

HEIGHTS = (1080, 720, 480)
AUDIO_BYTES_A_SECOND = 16_500  # YouTube's usual sound, 128 kbit/s
VIDEO_BYTES_A_SECOND = 500_000  # only for guessing when YouTube doesn't say a size
_LATER = re.compile(r"premieres? in|will begin|live event|premiere will|has not started", re.I)
_DAYS = re.compile(r"\bin \d+ (day|week|month)", re.I)
_PROGRESS = "TUNELINK %(progress.downloaded_bytes)s %(progress.total_bytes)s"


class NotYet(Exception):
    """A premiere or livestream that isn't over, so there is no complete video."""

    def __init__(self, days: bool = False):
        super().__init__("It isn't over yet.")
        self.days = days  # more than a day away


@dataclass(frozen=True)
class Choice:
    formats: tuple[str, ...]  # YouTube's names of the files to get
    size: int  # of all, estimated if YouTube doesn't say


@dataclass(frozen=True)
class Look:
    """What YouTube says about a video before anything is downloaded."""

    title: str
    duration_ms: int | None
    live: str  # yt-dlp's live_status
    choice: Choice | None
    info: Path  # all of it, so that downloading doesn't ask again


def look(
    ytdlp: YtDlp, url: str, folder: Path, height: int, cancel: threading.Event | None = None
) -> Look:
    """Ask as a guest."""
    output: list[str] = []
    said = ytdlp.run(["--no-playlist", "-J"], "-", url, None, cancel, output=output)
    if ytdlp.is_stopped(cancel):
        raise Cancelled
    if said:
        if _LATER.search(said):
            raise NotYet(bool(_DAYS.search(said)))
        ytdlp.note(said)
        raise _error(said)
    try:
        info = json.loads("".join(output))
        duration = info.get("duration")
        ms = int(duration * 1000) if duration else None
        found = Look(
            str(info.get("title") or ""),
            ms,
            str(info.get("live_status") or ""),
            choose(info.get("formats") or [], height, ms),
            folder / "info.json",
        )
    except (ValueError, TypeError, AttributeError) as e:
        raise YtDlpError("YouTube's answer couldn't be read") from e
    found.info.write_text("".join(output), "utf-8")
    return found


def choose(formats: list[dict[str, Any]], height: int, duration_ms: int | None) -> Choice | None:
    """The sharpest picture up to this height, as H.264 if that is as sharp, because every PC and
    phone plays it easily. yt-dlp's list goes from worst to best."""

    def has(f: dict[str, Any], what: str) -> bool:
        return (f.get(what) or "none") != "none"

    def lines(f: dict[str, Any]) -> int:
        sides = [n for n in (f.get("width"), f.get("height")) if n]
        return min(sides, default=0)  # for upright videos too

    usable = [
        (n, f) for n, f in enumerate(formats)
        if "m3u8" not in str(f.get("protocol")) and not f.get("has_drm")
    ]  # fmt: skip
    pictures = [(n, f) for n, f in usable if has(f, "vcodec") and 0 < lines(f) <= height]
    alone = [(n, f) for n, f in pictures if not has(f, "acodec")]
    sounds = [(n, f) for n, f in usable if has(f, "acodec") and not has(f, "vcodec")]
    seconds = (duration_ms or 3_600_000) / 1000

    def by_picture(at: tuple[int, dict[str, Any]]) -> tuple:
        n, f = at
        return lines(f), str(f["vcodec"]).startswith("avc1"), n

    def by_sound(at: tuple[int, dict[str, Any]]) -> tuple:
        n, f = at  # the original language before dubbed ones
        return f.get("language_preference") or -1, f.get("ext") == "m4a", n

    def size(f: dict[str, Any], a_second: int) -> int:
        rate = f.get("tbr")
        guess = seconds * (rate * 125 if rate else a_second)
        return int(f.get("filesize") or f.get("filesize_approx") or guess)

    if alone and sounds:
        picture, sound = max(alone, key=by_picture)[1], max(sounds, key=by_sound)[1]
        both = size(picture, VIDEO_BYTES_A_SECOND) + size(sound, AUDIO_BYTES_A_SECOND)
        return Choice((picture["format_id"], sound["format_id"]), both)
    if whole := [(n, f) for n, f in pictures if has(f, "acodec")]:
        f = max(whole, key=by_picture)[1]
        return Choice((f["format_id"],), size(f, VIDEO_BYTES_A_SECOND))
    return None


def _args(formats: str) -> list[str]:
    return [
        "--no-playlist", "--no-simulate", "--newline", "--progress", "--fixup", "never",
        "--progress-template", f"download:{_PROGRESS}", "-f", formats,
    ]  # fmt: skip


def _target(folder: Path) -> str:
    return str(folder).replace("%", "%%") + "/part-%(format_id)s.%(ext)s"


def _parts(folder: Path) -> list[Path]:
    return [p for p in sorted(folder.glob("part-*")) if p.suffix not in (".part", ".ytdl")]


def _whole(on_progress: Progress | None, size: int | None) -> Progress | None:
    """One progress for files that come one after the other."""
    if on_progress is None:
        return None
    before = last = 0

    def step(done: int, _: int | None) -> None:
        nonlocal before, last
        if done < last:  # the next file began
            before += last
        last = done
        on_progress(before + done, size and max(size, before + done))

    return step


def download(
    ytdlp: YtDlp,
    found: Look,
    folder: Path,
    on_progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """As a guest. What an earlier try left in the folder is used again."""
    choice = found.choice
    if choice is None:
        raise YtDlpError("YouTube has no version of it that fits the chosen quality")
    for old in folder.glob("*"):
        if old != found.info and not old.name.startswith(
            tuple(f"part-{f}." for f in choice.formats)
        ):
            old.unlink()
    args = [*_args(",".join(choice.formats)), "--load-info-json", str(found.info)]
    steps = Steps()
    progress = _whole(on_progress, choice.size)
    said = ytdlp.run(args, _target(folder), "", progress, cancel, None, steps)
    if ytdlp.is_stopped(cancel):
        raise Cancelled
    if said:
        ytdlp.note(said)
        raise _error(said)
    log.info("got a video as a guest: %s", steps)
    parts = _parts(folder)
    if len(parts) != len(choice.formats):
        raise YtDlpError("yt-dlp finished without producing the video")
    return finish(parts, folder, found.duration_ms, cancel)


def download_signed_in(
    ytdlp: YtDlp,
    url: str,
    folder: Path,
    height: int,
    cookies: str,
    on_progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """As the signed-in person, in one go, so that the account is used only once."""
    for old in folder.glob("*"):
        old.unlink()
    direct = f"[height<={height}][protocol!*=m3u8]"
    formats = (
        f"bv{direct}[vcodec^=avc1]/bv{direct}/b[height<={height}],"
        "ba[ext=m4a][protocol!*=m3u8]/ba[protocol!*=m3u8]"
    )
    progress = _whole(on_progress, None)
    said = ytdlp.run(_args(formats), _target(folder), url, progress, cancel, cookies=cookies)
    if ytdlp.is_stopped(cancel):
        raise Cancelled
    if said:
        ytdlp.note(said, cookies)
        raise _error(said)
    parts = _parts(folder)
    if not parts:
        raise YtDlpError("yt-dlp finished without producing the video")
    return finish(parts, folder, None, cancel)


def finish(
    parts: list[Path], folder: Path, duration_ms: int | None, cancel: threading.Event | None
) -> Path:
    """Join them, check the result, and remove them."""
    import av  # large, and only needed here

    made = folder / "whole.mp4"
    try:
        if len(parts) == 1:
            made = parts[0].replace(made)
        else:
            join(*parts, made, cancel)
        with av.open(str(made)) as whole:
            length = (whole.duration or 0) // 1000  # microseconds
            if not whole.streams.video or not whole.streams.audio:
                raise YtDlpError("the download has no picture or no sound")
    except av.FFmpegError as e:
        for part in parts:
            part.unlink(missing_ok=True)  # else the next try would trip over them again
        raise YtDlpError("the picture and the sound couldn't be joined") from e
    if duration_ms and length < duration_ms * 0.97:
        for part in parts:
            part.unlink(missing_ok=True)
        raise YtDlpError("the download is incomplete")
    for part in parts:
        part.unlink(missing_ok=True)
    return made


def join(picture: Path, sound: Path, target: Path, cancel: threading.Event | None = None) -> None:
    """In either order."""
    import av

    sources = [av.open(str(p)) for p in (picture, sound)]
    try:
        with av.open(str(target), "w", format="mp4") as out:
            packets = []
            for order, source in enumerate(sources):
                stream = (*source.streams.video, *source.streams.audio)[0]
                copy = out.add_stream_from_template(stream)
                packets.append(_packets(source, stream, copy, order))
            for n, (_, _, packet) in enumerate(heapq.merge(*packets, key=lambda p: p[:2])):
                if n % 2000 == 0 and cancel and cancel.is_set():
                    raise Cancelled
                out.mux(packet)
    finally:
        for source in sources:
            source.close()


def _packets(source: Any, stream: Any, copy: Any, order: int) -> Iterator[tuple]:
    for packet in source.demux(stream):
        if packet.dts is None:
            continue  # marks the end
        when = float(packet.dts * packet.time_base)
        packet.stream = copy
        yield when, order, packet


def duration_ms(path: Path) -> int | None:
    import av

    with av.open(str(path)) as whole:
        return whole.duration // 1000 if whole.duration else None
