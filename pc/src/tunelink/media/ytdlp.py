"""Runs yt-dlp as a separate program.

The phone runs yt-dlp the same way, so both share the arguments in docs/architecture.md.
A separate program can also be updated, or cancelled, without touching the app.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from tunelink.core.model import VIDEO_ID, Track, youtube_track_id

from .updater import python, run_module_args

log = logging.getLogger(__name__)

Progress = Callable[[int, int | None], None]  # bytes so far, total if known

# AAC in m4a first, then Opus: both play on Windows and Android as they are, so nothing is
# re-encoded and ffmpeg is not needed.
AUDIO_FORMAT = "ba[ext=m4a]/ba[ext=webm]/ba"
_PROGRESS = (
    "TUNELINK %(progress.downloaded_bytes)s %(progress.total_bytes,progress.total_bytes_estimate)s"
)
_EXACT_PROGRESS = "TUNELINK %(progress.downloaded_bytes)s %(progress.total_bytes)s"


class YtDlpError(Exception):
    """Something the person can be told, in its text."""

    def __init__(self, text: str, *, refused: bool = False, sign_in: bool = False):
        super().__init__(text)
        self.refused = refused  # YouTube would refuse the next song too, so stop asking
        self.sign_in = sign_in  # signing in would help


class SignInNeeded(YtDlpError):
    """YouTube gives this song only to someone who is signed in. `why` says so in one sentence."""

    def __init__(self, why: str, *, refused: bool = False):
        super().__init__(why, refused=refused, sign_in=True)
        self.why = why


class SignInEnded(YtDlpError):
    """YouTube no longer accepts the cookies it was given."""


class Cancelled(Exception):
    pass


def _js_runtime_args() -> list[str]:
    """yt-dlp needs a JavaScript runtime for YouTube. Prefer the bundled Deno."""
    try:
        import deno

        return ["--js-runtimes", f"deno:{deno.find_deno_bin()}"]
    except (ImportError, FileNotFoundError):
        pass
    if shutil.which("deno"):
        return []  # yt-dlp finds it by itself
    return ["--js-runtimes", "node"] if shutil.which("node") else []


class YtDlp:
    def __init__(
        self,
        command: Callable[[], list[str]] | None = None,
        signed_in: Callable[[], list[str]] | None = None,
    ):
        """How to run yt-dlp, and how to run signed_in.py."""
        # Asked before every run, so an update applies without restarting the app.
        self._command = command or (lambda: run_module_args("yt_dlp", None))
        self._signed_in = signed_in or (lambda: signed_in_args(None))
        self._running: set[subprocess.Popen[str]] = set()
        self._stopped = False
        self._described = False  # in the log, once

    def stop(self) -> None:
        self._stopped = True
        for process in list(self._running):
            process.kill()

    @contextmanager
    def _start(
        self, args: list[str], cookies: str | None = None
    ) -> Iterator[subprocess.Popen[str]]:
        if self._stopped:
            raise Cancelled
        # With the sign-in, a warning is what tells that it has ended.
        command = [*self._command(), "--no-warnings"] if cookies is None else self._signed_in()
        base = [*command, "--ignore-config", *_js_runtime_args()]
        process = subprocess.Popen(
            base + args,
            stdin=subprocess.DEVNULL if cookies is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._running.add(process)
        try:
            with process:
                if cookies is not None:
                    with suppress(OSError):  # it ended already, and its exit code says so
                        process.stdin.write(cookies)
                        process.stdin.close()
                yield process
        finally:
            self._running.discard(process)

    def _output(self, args: list[str], timeout: float = 60) -> str:
        with self._start(args) as process:
            try:
                out, err = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                raise YtDlpError("yt-dlp took too long to answer") from None
        if process.returncode:
            raise _error(err)
        return out

    def _note(self, stderr: str, cookies: str | None) -> None:
        """Log what yt-dlp said, for finding out later why a song didn't come. It says nothing of
        the sign-in by itself, but should a cookie ever be in there, it is taken out."""
        lines = [line for line in stderr.splitlines() if line.startswith(("ERROR", "WARNING"))]
        said = "\n".join(lines[-6:])
        for line in (cookies or "").splitlines():
            if (value := line.rpartition("\t")[2]) and "\t" in line:
                said = said.replace(value, "…")
        who = "a guest" if cookies is None else "the signed-in person"
        log.warning("yt-dlp failed as %s: %s", who, said[:2000] or stderr[-300:] * (not cookies))
        if not self._described:
            self._described = True
            log.warning("that was %s", self._describe())

    def _describe(self) -> str:
        """What a failure can depend on: yt-dlp's version, and whether its JavaScript works."""
        try:
            version = self.version()
        except (YtDlpError, Cancelled, OSError) as e:
            version = f"unknown ({type(e).__name__})"
        runtime = next(iter(_js_runtime_args()[1:]), "none given")
        name, _, path = runtime.partition(":")
        try:
            done = subprocess.run(
                [path or name, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            answer = done.stdout.decode(errors="replace").splitlines()
            works = answer[0] if answer else f"exit code {done.returncode}"
        except (OSError, subprocess.SubprocessError) as e:
            works = f"doesn't start ({type(e).__name__})"
        return f"yt-dlp {version}; JavaScript with {name}: {works}"

    def version(self) -> str:
        return self._output(["--version"]).strip()

    def flat_list(self, url: str, limit: int) -> list[dict[str, Any]]:
        out = self._output(["--flat-playlist", "--playlist-end", str(limit), "-J", "--", url])
        return [e for e in json.loads(out).get("entries") or [] if e]

    def search(self, query: str, limit: int) -> list[Track]:
        entries = self.flat_list(f"ytsearch{limit}:{query}", limit)
        return [t for t in map(track_from_entry, entries) if t]

    def download_audio(
        self,
        url: str,
        folder: Path,
        on_progress: Progress | None = None,
        cancel: threading.Event | None = None,
        *,
        cookies: str | None = None,
        live: bool = False,
    ) -> Path:
        """Download into an empty folder that the caller owns, and return the finished file.

        `live`: the file is read while it grows. So it has its final name from the start, nothing
        changes it afterwards, and its full size is only told if YouTube said it.
        As a guest, or with `cookies` as the signed-in person: `Fetcher` decides about that."""
        args = [
            "--no-playlist", "--no-simulate", "--newline", "--progress",
            "--progress-template", f"download:{_EXACT_PROGRESS if live else _PROGRESS}",
            *(["--no-part", "--fixup", "never"] if live else []),
            "-f", AUDIO_FORMAT, "-o", str(folder / "audio.%(ext)s"), "--", url,
        ]  # fmt: skip
        with self._start(args, cookies) as process:
            errors: list[str] = []
            drain = threading.Thread(target=lambda: errors.extend(process.stderr), daemon=True)
            drain.start()
            done = threading.Event()

            def watch() -> None:  # a stalled download prints nothing, so don't rely on output
                while not done.wait(0.2):
                    if cancel and cancel.is_set():
                        process.kill()
                        return

            threading.Thread(target=watch, daemon=True).start()
            try:
                for line in process.stdout:
                    parts = line.split()
                    if on_progress and len(parts) == 3 and parts[0] == "TUNELINK":
                        on_progress(_int(parts[1]) or 0, _int(parts[2]))
                process.wait()
            finally:
                done.set()
            drain.join(2)
        if cancel and cancel.is_set():
            raise Cancelled
        if process.returncode:
            said = "".join(errors)
            self._note(said, cookies)
            raise _error(said)
        finished = [p for p in folder.glob("audio.*") if p.suffix not in (".part", ".ytdl")]
        if len(finished) != 1:
            raise YtDlpError("yt-dlp finished without producing an audio file")
        return finished[0]


def _int(text: str) -> int | None:
    try:
        return int(float(text))
    except ValueError:
        return None


def signed_in_args(folder: Path | None) -> list[str]:
    return [python(), "-m", "tunelink.media.signed_in", str(folder or "")]


def _error(stderr: str) -> YtDlpError:
    """What went wrong, sorted by what the app can do about it."""
    lines = [line for line in stderr.splitlines() if line.startswith("ERROR")]
    text = (lines or stderr.splitlines() or ["yt-dlp failed"])[-1].removeprefix("ERROR: ")
    text = re.sub(r"^\[[\w:]+\] [\w-]+: ", "", text)
    low = text.lower().replace("\u2019", "'")
    if "cookies are no longer valid" in stderr:
        return SignInEnded("The sign-in has ended.")
    if any(words in low for words in ("rate-limit", "too many requests", "http error 429")):
        return YtDlpError(
            "YouTube refuses more songs for now, because it was asked for too many. Try again in"
            " an hour.",
            refused=True,
        )
    if "not a bot" in low:  # about this internet connection, so every song gets the same answer
        return SignInNeeded("YouTube asks for a sign-in before it gives this song.", refused=True)
    if "confirm your age" in low or "age-restricted" in low:
        return SignInNeeded("This song has an age limit, so YouTube asks for a sign-in.")
    # yt-dlp's own hint about cookies stands behind every other wish for a sign-in.
    if "sign in" in low or "--cookies" in low or "music premium" in low:
        return SignInNeeded("YouTube gives this song only to some accounts.")
    return YtDlpError(text)


def track_from_entry(entry: dict[str, Any]) -> Track | None:
    video_id = str(entry.get("id") or "")
    if not VIDEO_ID.fullmatch(video_id):
        return None  # channels and playlists also appear in results
    if entry.get("live_status") == "is_live":
        return None
    duration = entry.get("duration")
    artist = entry.get("channel") or entry.get("uploader")
    thumbnails = entry.get("thumbnails") or []
    return Track(
        id=youtube_track_id(video_id),
        title=entry.get("title") or video_id,
        artists=(artist,) if artist else (),
        duration_ms=int(duration * 1000) if duration else None,
        thumbnail_url=thumbnails[-1].get("url") if thumbnails else None,
    )
