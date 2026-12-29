"""Runs yt-dlp as a separate program.

The phone runs yt-dlp the same way, so both share the arguments in docs/architecture.md.
A separate program can also be updated, or cancelled, without touching the app.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tunelink.core.model import VIDEO_ID, Track, youtube_track_id

from .updater import run_module_args

Progress = Callable[[int, int | None], None]  # bytes so far, total if known

# AAC in m4a first, then Opus: both play on Windows and Android as they are, so nothing is
# re-encoded and ffmpeg is not needed.
AUDIO_FORMAT = "ba[ext=m4a]/ba[ext=webm]/ba"
_PROGRESS = (
    "TUNELINK %(progress.downloaded_bytes)s %(progress.total_bytes,progress.total_bytes_estimate)s"
)


class YtDlpError(Exception):
    pass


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
    def __init__(self, command: Callable[[], list[str]] | None = None):
        # Asked before every run, so an update applies without restarting the app.
        self._command = command or (lambda: run_module_args("yt_dlp", None))
        self._running: set[subprocess.Popen[str]] = set()
        self._stopped = False

    def stop(self) -> None:
        self._stopped = True
        for process in list(self._running):
            process.kill()

    @contextmanager
    def _start(self, args: list[str]) -> Iterator[subprocess.Popen[str]]:
        if self._stopped:
            raise Cancelled
        base = [*self._command(), "--ignore-config", "--no-warnings", *_js_runtime_args()]
        process = subprocess.Popen(
            base + args,
            stdin=subprocess.DEVNULL,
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
            raise YtDlpError(_reason(err))
        return out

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
    ) -> Path:
        """Download into an empty folder that the caller owns, and return the finished file."""
        args = [
            "--no-playlist", "--no-simulate", "--newline", "--progress",
            "--progress-template", f"download:{_PROGRESS}",
            "-f", AUDIO_FORMAT, "-o", str(folder / "audio.%(ext)s"), "--", url,
        ]  # fmt: skip
        with self._start(args) as process:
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
            raise YtDlpError(_reason("".join(errors)))
        finished = [p for p in folder.glob("audio.*") if p.suffix not in (".part", ".ytdl")]
        if len(finished) != 1:
            raise YtDlpError("yt-dlp finished without producing an audio file")
        return finished[0]


def _int(text: str) -> int | None:
    try:
        return int(float(text))
    except ValueError:
        return None


def _reason(stderr: str) -> str:
    lines = [line for line in stderr.splitlines() if line.startswith("ERROR")]
    return (lines or stderr.splitlines() or ["yt-dlp failed"])[-1].removeprefix("ERROR: ")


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
