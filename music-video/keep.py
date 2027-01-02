"""The videos that are saved on this PC, if the person wants that.

A video is saved from the pieces that were loaded to show it, so that YouTube isn't asked for it a
second time. Only one that was watched nearly to its end is saved: the little that is missing then is
loaded after it. One that was skipped is forgotten."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path

from stream import PIECE, Parts, Pieces

SHARE = 0.8  # of a video that has to be loaded already, for the rest to be fetched
SPARE = 2 << 30  # bytes that stay free on the disk
LIST = "list.m3u8"
ABOUT = "about.json"
_KEY = re.compile(r"[A-Za-z0-9_-]{1,20}-[0-9]{3,4}")  # the video and the picture's height


def usual_folder() -> Path:
    local = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else None
    return Path(local or Path.home() / ".local" / "share") / "TuneLink music videos"


class Saved:
    """A video in one file, read as Pieces is."""

    def __init__(self, path: Path):
        self._path, self.size = path, path.stat().st_size

    def part(self, at: int) -> bytes:
        with self._path.open("rb") as f:
            f.seek(at)
            return f.read(PIECE)


class SavedParts(Parts):
    """A video in short parts, read as Parts is."""

    def __init__(self, folder: Path):
        self._folder = folder
        self.list = (folder / LIST).read_text("utf-8")
        self.names = re.findall(
            r"^(?:#EXT-X-MAP:URI=\")?(\d+\.(?:mp4|m4s|ts))", self.list, re.MULTILINE
        )
        self.files = dict.fromkeys(self.names)

    def get(self, name: str) -> bytes:
        return (self._folder / name).read_bytes()


class Recording:
    """Takes down what is loaded of one video while it is shown."""

    def __init__(self, library: Library, key: str, video: Pieces | Parts, about: dict):
        self._library, self._video, self._about = library, video, about
        self._final = library.folder / key
        self._part = Path(tempfile.mkdtemp(prefix=f"{key}.", suffix=".part", dir=library.folder))
        self._have: set = set()
        self._lock = threading.Lock()
        self._done = False
        for name, data in list(video._kept.items()):  # loaded before this began
            self.take(name, data)
        video.taken = self.take

    def _all(self) -> list:
        if isinstance(self._video, Parts):
            return self._video.names
        return list(range(-(-self._video.size // PIECE)))

    def take(self, name: int | str, data: bytes) -> None:
        with self._lock:
            if self._done or name in self._have:
                return
            try:
                (self._part / str(name)).write_bytes(data)
            except OSError:
                return
            self._have.add(name)
            saved = len(self._have) == len(self._all()) and self._finish()
        if saved:  # not under the lock: it tells the plugin, which may be waiting for the lock
            self._library.trim(self._final)

    def end(self, may_ask: bool) -> None:
        """The video isn't shown any more."""
        with self._lock:
            if self._done:
                return
            missing = [n for n in self._all() if n not in self._have]
            if not may_ask or len(missing) > len(self._all()) * (1 - SHARE):
                self._drop()
                return
        threading.Thread(target=self._fetch, args=(missing,), daemon=True).start()

    def _fetch(self, missing: list) -> None:
        video = self._video
        video._stopped = threading.Event()  # the old one said that nobody watches
        try:
            for name in missing:
                data = video.get(name) if isinstance(video, Parts) else video._piece(name)
                self.take(name, data)
        except OSError as e:
            print(f"not saved: {type(e).__name__}", file=sys.stderr, flush=True)
        with self._lock:
            if not self._done:
                self._drop()

    def _drop(self) -> None:
        self._done = True
        shutil.rmtree(self._part, ignore_errors=True)

    def _finish(self) -> bool:
        self._done = True
        try:
            if isinstance(self._video, Parts):
                (self._part / LIST).write_text(self._video.list, "utf-8")
            else:
                with (self._part / "video.mp4").open("wb") as out:
                    for n in self._all():
                        out.write((self._part / str(n)).read_bytes())
                        (self._part / str(n)).unlink()
            (self._part / ABOUT).write_text(json.dumps(self._about), "utf-8")
            shutil.rmtree(self._final, ignore_errors=True)
            self._part.rename(self._final)
        except OSError as e:
            print(f"not saved: {type(e).__name__}", file=sys.stderr, flush=True)
            shutil.rmtree(self._part, ignore_errors=True)
            return False
        return True


class Library:
    def __init__(self, folder: Path):
        self.folder = folder
        self.room = 0  # bytes
        self.changed = lambda: None
        for left in folder.glob("*.part"):  # TuneLink was closed while one was being saved
            if _KEY.fullmatch(left.name.split(".")[0]):
                shutil.rmtree(left, ignore_errors=True)

    def _saved(self) -> list[Path]:
        """Only what this plugin made, so that nothing else is ever deleted."""
        try:
            return [
                p for p in self.folder.iterdir() if _KEY.fullmatch(p.name) and (p / ABOUT).is_file()
            ]
        except OSError:
            return []

    def totals(self) -> tuple[int, int]:
        """How many, and their bytes."""
        saved = self._saved()
        return len(saved), sum(map(_size, saved))

    def about(self, key: str) -> dict | None:
        try:
            about = json.loads((self.folder / key / ABOUT).read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return about if isinstance(about, dict) else None

    def open(self, key: str) -> Saved | SavedParts | None:
        folder = self.folder / key
        try:
            os.utime(folder)  # the one that wasn't watched the longest goes first
            if (folder / LIST).exists():
                made = SavedParts(folder)
                return made if all((folder / n).is_file() for n in made.names) else None
            return Saved(folder / "video.mp4")
        except OSError:
            return None

    def record(self, key: str, video: Pieces | Parts, about: dict) -> Recording | None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.folder).free < SPARE:
                return None
            return Recording(self, key, video, about)
        except OSError as e:
            print(f"not saved: {type(e).__name__}", file=sys.stderr, flush=True)
            return None

    def trim(self, newest: Path | None = None) -> None:
        """Deletes those watched longest ago until the rest fits."""
        saved = sorted(self._saved(), key=lambda p: (p == newest, p.stat().st_mtime))
        sizes = [_size(p) for p in saved]
        total = sum(sizes)
        for path, size in zip(saved, sizes, strict=True):
            if total <= self.room:
                break
            shutil.rmtree(path, ignore_errors=True)
            total -= size
        self.changed()

    def clear(self) -> None:
        for path in self._saved():
            shutil.rmtree(path, ignore_errors=True)
        self.changed()


def _size(folder: Path) -> int:
    try:
        return sum(f.stat().st_size for f in folder.iterdir())
    except OSError:
        return 0
