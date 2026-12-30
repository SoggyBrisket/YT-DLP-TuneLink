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
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from tunelink.core.model import VIDEO_ID, Track, youtube_track_id

from . import guest
from .updater import python, run_module_args

log = logging.getLogger(__name__)

Progress = Callable[[int, int | None], None]  # bytes so far, total if known
Waits = Callable[[float], None]  # YouTube doesn't give the song before so many seconds are over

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


class PlaylistGone(YtDlpError):
    """YouTube says that there is no such playlist, or that it is private now."""


class SignInNeeded(YtDlpError):
    """YouTube gives this song only to someone who is signed in. `why` says so in one sentence."""

    def __init__(self, why: str, *, refused: bool = False):
        super().__init__(why, refused=refused, sign_in=True)
        self.why = why


class SignInEnded(YtDlpError):
    """YouTube no longer accepts the cookies it was given."""


class Cancelled(Exception):
    pass


# What yt-dlp says when it begins with something, and the name of that in our log.
_STEPS = (
    (": Downloading webpage", "page"),
    ("client config", "settings"),
    (": Downloading player ", "player code"),
    ("player API JSON", "answer"),
    ("Solving JS challenges", "JavaScript"),
    ("[download] Destination", "first piece"),
)
_AD_WAIT = re.compile(r"\[download\] Sleeping ([\d.]+) seconds as required by the site")


class Steps:
    """How long each part of getting a song takes, for the log. Holds nothing about the song."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._since = clock()
        self._now = "start"
        self._took: dict[str, float] = {}

    def begin(self, name: str) -> None:
        now = self._clock()
        self._took[self._now] = self._took.get(self._now, 0) + now - self._since
        self._now, self._since = name, now

    def read(self, line: str) -> None:
        if name := next((name for text, name in _STEPS if text in line), None):
            self.begin(name)

    def __str__(self) -> str:
        self.begin("end")
        parts = ", ".join(f"{name} {took:.1f}" for name, took in self._took.items())
        return f"{sum(self._took.values()):.1f} s ({parts})"


class _Helper:
    """A running guest.py or signed_in.py."""

    def __init__(self, command: list[str], process: subprocess.Popen[str]):
        self.command, self.process = command, process
        self.is_ready = False


class _HelperBroken(Exception):
    """It ended before it asked YouTube for anything."""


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
        guest: Callable[[], list[str]] | None = None,
    ):
        """How to run yt-dlp, signed_in.py and guest.py. Without the last, every song starts yt-dlp
        anew."""
        # Asked before every run, so an update applies without restarting the app.
        self._command = command or (lambda: run_module_args("yt_dlp", None))
        self._signed_in = signed_in or (lambda: signed_in_args(None))
        self._guest = guest
        self._spare: _Helper | None = None  # waits for the next song
        self._member: _Helper | None = None  # the same, for one that needs the sign-in
        self._lock = threading.Lock()
        self._running: set[subprocess.Popen[str]] = set()
        self._wants_member = False  # YouTube has refused a song to a guest, and the account got it
        self._stopped = False
        self._described = False  # in the log, once

    def stop(self) -> None:
        self._stopped = True
        for process in list(self._running):
            process.kill()

    @contextmanager
    def _start(
        self, args: list[str], song: tuple[str, str, str] | None = None
    ) -> Iterator[subprocess.Popen[str]]:
        """`song`: its address, its file and the cookies, for signed_in.py."""
        if self._stopped:
            raise Cancelled
        if song is None:
            command = [*self._command(), "--no-warnings", "--ignore-config", *_js_runtime_args()]
            process = self._popen(command + args, stdin=subprocess.DEVNULL)
        else:
            process = self._take_member(args)
        try:
            with process:
                if song:
                    url, target, cookies = song
                    with suppress(OSError):  # it ended already, and its exit code says so
                        process.stdin.write(json.dumps([url, target]) + "\n" + cookies)
                        process.stdin.close()
                yield process
        finally:
            self._running.discard(process)

    def _popen(
        self, command: list[str], stdin: int = subprocess.PIPE, stderr: int = subprocess.PIPE
    ) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            command,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._running.add(process)
        if self._stopped:
            process.kill()
        return process

    def is_stopped(self, cancel: threading.Event | None) -> bool:
        return self._stopped or bool(cancel and cancel.is_set())

    # --- signed_in.py, started before it is needed ----------------------------------

    def _member_command(self, args: list[str]) -> list[str]:
        # No "--no-warnings": a warning is what tells that the sign-in has ended.
        return [*self._signed_in(), "--ignore-config", *_js_runtime_args(), *args]

    def _take_member(self, args: list[str]) -> subprocess.Popen[str]:
        command = self._member_command(args)
        with self._lock:
            if self._member and self._member.command == command:
                member, self._member = self._member, None
                if member.process.poll() is None:
                    return member.process
                self._end_helper(member)
        return self._popen(command)

    def _prepare_member(self) -> None:
        """YouTube wanted a sign-in for a song, so it may for the next one. This only starts the
        program. It gets the sign-in when it is used, for one song, and then ends."""
        command = self._member_command(_audio_args(live=True))
        with suppress(OSError), self._lock:
            if self._member and self._member.command != command:
                self._end_helper(self._member)
                self._member = None
            if self._member is None and not self._stopped:
                self._member = _Helper(command, self._popen(command))

    # --- the helper that is kept ready ----------------------------------------------

    def warm_up(self) -> None:
        """Have a helper ready for the next song. Asks YouTube for nothing."""
        try:
            with self._lock:
                if self._guest and self._spare is None and not self._stopped:
                    self._spare = self._start_helper(self._guest())
        except OSError:
            log.warning("could not start yt-dlp ahead of time", exc_info=True)

    def _start_helper(self, command: list[str]) -> _Helper:
        args = ["--no-warnings", "--ignore-config", *_js_runtime_args(), *_audio_args(live=True)]
        return _Helper(command, self._popen([*command, *args], stderr=subprocess.STDOUT))

    def _take_helper(self) -> _Helper:
        command = self._guest()  # another one after an update
        with self._lock:
            helper, self._spare = self._spare, None
            if helper and helper.command == command and helper.process.poll() is None:
                return helper
            if helper:
                self._end_helper(helper)
            return self._start_helper(command)

    def _end_helper(self, helper: _Helper) -> None:
        helper.process.kill()
        helper.process.wait()
        for pipe in (helper.process.stdin, helper.process.stdout, helper.process.stderr):
            with suppress(OSError):  # what it didn't read any more
                if pipe:
                    pipe.close()
        self._running.discard(helper.process)

    def _play_as_guest(
        self,
        url: str,
        folder: Path,
        on_progress: Progress | None,
        cancel: threading.Event | None,
        on_wait: Waits | None,
        steps: Steps,
    ) -> str:
        """What yt-dlp wrote if it failed, or ""."""
        helper = self._take_helper()
        code = None
        other: list[str] = []

        def lines() -> Iterator[str]:
            nonlocal code
            for line in helper.process.stdout:
                if line.startswith(guest.READY):
                    helper.is_ready = True
                elif line.startswith(guest.DONE):
                    code = int(line.split()[1])
                    return
                else:
                    yield line

        try:
            with _killed_by(cancel, helper.process):
                with suppress(OSError):  # it has ended, and says so below
                    helper.process.stdin.write(json.dumps([url, str(folder)]) + "\n")
                    helper.process.stdin.flush()
                other = _follow(lines(), steps, on_progress, on_wait)
        finally:
            with self._lock:
                keep = code == 0 and self._spare is None and not self._stopped
                keep = keep and not (cancel and cancel.is_set())
                if keep:
                    self._spare = helper
                else:
                    self._end_helper(helper)
            if helper.is_ready:  # else the next one wouldn't start either
                self.warm_up()
        if code == 0:
            return ""
        said = "".join(other)
        if not helper.is_ready and not self._stopped and not (cancel and cancel.is_set()):
            log.warning("yt-dlp can't be kept ready: %s", said[-1000:])
            raise _HelperBroken
        return said or "ERROR: yt-dlp ended"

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

    def note(self, stderr: str, cookies: str | None = None) -> None:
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
            # Takes seconds, and the song may be about to be asked for with the account.
            threading.Thread(target=self._note_versions, name="versions", daemon=True).start()

    def _note_versions(self) -> None:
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

    def flat_page(self, url: str, limit: int) -> dict[str, Any]:
        """What yt-dlp says about a list itself, with its "entries"."""
        out = self._output(["--flat-playlist", "--playlist-end", str(limit), "-J", "--", url])
        return json.loads(out)

    def flat_list(self, url: str, limit: int) -> list[dict[str, Any]]:
        return [e for e in self.flat_page(url, limit).get("entries") or [] if e]

    def dated_list(self, url: str, limit: int) -> list[dict[str, Any]]:
        """With a "timestamp" from YouTube's "3 years ago". Asks once for every 30 or 100 videos,
        with a second in between."""
        args = ["--flat-playlist", "--playlist-end", str(limit), "--sleep-requests", "1"]
        args += ["--extractor-args", "youtubetab:approximate_date", "-J", "--", url]
        page = json.loads(self._output(args, timeout=60 + limit / 10))
        return [e for e in page.get("entries") or [] if e]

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
        on_wait: Waits | None = None,
    ) -> Path:
        """Download into an empty folder that the caller owns, and return the finished file.

        `live`: the file is read while it grows. So it has its final name from the start, nothing
        changes it afterwards, and its full size is only told if YouTube said it.
        As a guest, or with `cookies` as the signed-in person: `Fetcher` decides about that."""
        who = "a guest" if cookies is None else "the signed-in person"
        steps, said = Steps(), None
        if live and cookies is None and self._guest:
            try:
                said = self._play_as_guest(url, folder, on_progress, cancel, on_wait, steps)
            except _HelperBroken:
                self._guest = None
        if said is None:
            said = self._download(url, folder, on_progress, cancel, on_wait, steps, cookies, live)
        if cookies is not None and self._wants_member:
            self._prepare_member()  # for the next song
        cancelled = self.is_stopped(cancel)
        log.info("%s a song as %s: %s", _ending(cancelled, said), who, steps)
        if cancelled:
            raise Cancelled
        if said:
            self.note(said, cookies)
            error = _error(said)
            if live and self._guest and cookies is None and isinstance(error, SignInNeeded):
                self._wants_member = True
            raise error
        finished = [p for p in folder.glob("audio.*") if p.suffix not in (".part", ".ytdl")]
        if len(finished) != 1:
            raise YtDlpError("yt-dlp finished without producing an audio file")
        return finished[0]

    def _download(
        self,
        url: str,
        folder: Path,
        on_progress: Progress | None,
        cancel: threading.Event | None,
        on_wait: Waits | None,
        steps: Steps,
        cookies: str | None,
        live: bool,
    ) -> str:
        """With a yt-dlp of its own. What it wrote if it failed, or ""."""
        target = str(folder).replace("%", "%%") + "/audio.%(ext)s"
        return self.run(
            _audio_args(live), target, url, on_progress, cancel, on_wait, steps, cookies=cookies
        )

    def run(
        self,
        args: list[str],
        target: str,
        url: str,
        on_progress: Progress | None = None,
        cancel: threading.Event | None = None,
        on_wait: Waits | None = None,
        steps: Steps | None = None,
        *,
        cookies: str | None = None,
        output: list[str] | None = None,
    ) -> str:
        """Run yt-dlp for one address. `output` gets the lines that aren't about progress.
        Returns what it wrote if it failed, or ""."""
        starting = (
            self._start([*args, "-o", target, "--", *([url] if url else [])])
            if cookies is None
            else self._start(args, (url, target, cookies))
        )
        with starting as process:
            errors: list[str] = []
            drain = threading.Thread(target=lambda: errors.extend(process.stderr), daemon=True)
            drain.start()
            with _killed_by(cancel, process):
                other = _follow(process.stdout, steps or Steps(), on_progress, on_wait)
                process.wait()
            drain.join(2)
        if output is not None:
            output += other
        return ("".join(errors) or "yt-dlp failed") if process.returncode else ""


def _audio_args(live: bool) -> list[str]:
    return [
        "--no-playlist", "--no-simulate", "--newline", "--progress",
        "--progress-template", f"download:{_EXACT_PROGRESS if live else _PROGRESS}",
        *(["--no-part", "--fixup", "never"] if live else []),
        "-f", AUDIO_FORMAT,
    ]  # fmt: skip


def _ending(cancelled: bool, said: str) -> str:
    return "stopped getting" if cancelled else "failed to get" if said else "got"


@contextmanager
def _killed_by(cancel: threading.Event | None, process: subprocess.Popen[str]) -> Iterator[None]:
    """A stalled download prints nothing, so don't rely on its output."""
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.2):
            if cancel and cancel.is_set():
                process.kill()
                return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()  # so that it can't end a later song


def _follow(
    lines: Iterable[str], steps: Steps, on_progress: Progress | None, on_wait: Waits | None
) -> list[str]:
    """Reads what yt-dlp writes for one song. Returns the lines that say something else."""
    other: list[str] = []
    arriving = False
    for line in lines:
        parts = line.split()
        if len(parts) == 3 and parts[0] == "TUNELINK":
            done = _int(parts[1]) or 0
            if done and not arriving:
                arriving = True
                steps.begin("the rest")
            if on_progress:
                on_progress(done, _int(parts[2]))
        elif wait := _AD_WAIT.search(line):
            steps.begin("wait for ads")
            if on_wait:
                on_wait(float(wait[1]))
        else:
            steps.read(line)
            other.append(line)
    return other


def _int(text: str) -> int | None:
    try:
        return int(float(text))
    except ValueError:
        return None


def signed_in_args(folder: Path | None) -> list[str]:
    return [python(), "-m", "tunelink.media.signed_in", str(folder or "")]


def guest_args(folder: Path | None) -> list[str]:
    return [python(), "-m", "tunelink.media.guest", str(folder or "")]


_GONE = re.compile(r"playlist (does not exist|is private|is unviewable|has been removed)", re.I)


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
    # Often only in a warning, before an error that says nothing.
    if _GONE.search(stderr):
        return PlaylistGone("This playlist is no longer on YouTube.")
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
