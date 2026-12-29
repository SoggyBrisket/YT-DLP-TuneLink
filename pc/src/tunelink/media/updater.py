"""Keeps yt-dlp and ytmusicapi current, because YouTube changes often.

New versions go into their own folder beside the library, never into the app's folder. A
version is used only after it has started successfully, so a bad or half-finished update
leaves the previous one in place.
"""

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

PACKAGES = ("yt-dlp", "ytmusicapi")
CHECK_EVERY = 6 * 3600
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def python() -> str:
    """The console Python. Under pythonw, child programs would each open a window."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console) if exe.name.lower() == "pythonw.exe" and console.exists() else str(exe)


def run_module_args(module: str, folder: Path | None) -> list[str]:
    """Run a module from an update folder, or the bundled copy if folder is None."""
    if folder is None:
        return [python(), "-m", module]
    code = (
        "import runpy, sys; sys.path.insert(0, sys.argv.pop(1));"
        f"runpy.run_module({module!r}, run_name='__main__', alter_sys=True)"
    )
    return [python(), "-c", code, str(folder)]


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _versions(folder: Path | None) -> dict[str, str]:
    where = {} if folder is None else {"path": [str(folder)]}
    found = {}
    for dist in importlib.metadata.distributions(**where):
        name = (dist.metadata["Name"] or "").lower().replace("_", "-")
        if name in PACKAGES:
            found.setdefault(name, dist.version)
    return found


class Updater:
    def __init__(self, root: Path):
        self._root = root
        self._state = root / "current.json"
        self._bundled = _versions(None)
        self._lock = threading.Lock()
        root.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict:
        try:
            state = json.loads(self._state.read_text("utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, state: dict) -> None:
        new = self._state.with_suffix(".new")
        new.write_text(json.dumps(state), "utf-8")
        os.replace(new, self._state)

    def folder(self) -> Path | None:
        """Where the newest working copy is, or None for the one that came with the app."""
        name = self._read().get("folder")
        if not isinstance(name, str) or Path(name).name != name:
            return None
        folder = self._root / name
        have = _versions(folder) if folder.is_dir() else {}
        if set(have) != set(PACKAGES):
            return None
        # After installing a newer app, its own copy may be the newer one.
        newer = all(_key(have[p]) >= _key(self._bundled.get(p, "0")) for p in PACKAGES)
        return folder if newer else None

    def activate(self) -> None:
        """Call once at start, before ytmusicapi is imported."""
        folder = self.folder()
        if folder:
            sys.path.insert(0, str(folder))
        for old in self._root.iterdir():
            if old.is_dir() and old != folder:
                shutil.rmtree(old, ignore_errors=True)

    def check_in_background(self) -> None:
        threading.Thread(target=self._check, name="updates", daemon=True).start()

    def _check(self) -> None:
        try:
            if abs(time.time() - self._read().get("checked", 0)) >= CHECK_EVERY:
                self.update()
        except Exception:
            log.warning("could not update yt-dlp; the current version stays", exc_info=True)

    def update(self) -> bool:
        """Install newer versions if there are any. yt-dlp uses them right away, and
        ytmusicapi from the next start."""
        with self._lock:
            have = _versions(self.folder()) or self._bundled
            latest = {p: self._latest(p) for p in PACKAGES}
            if all(_key(latest[p]) <= _key(have.get(p, "0")) for p in PACKAGES):
                self._write({**self._read(), "checked": time.time()})
                return False
            log.info("updating to %s", latest)
            folder = Path(tempfile.mkdtemp(prefix="v-", dir=self._root))
            try:
                self._install(latest, folder)
                self._try_out(folder)
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            self._write({"folder": folder.name, "checked": time.time()})
            return True

    def _latest(self, package: str) -> str:
        with urllib.request.urlopen(f"https://pypi.org/pypi/{package}/json", timeout=20) as r:
            return json.load(r)["info"]["version"]

    def _install(self, versions: dict[str, str], folder: Path) -> None:
        wanted = [f"yt-dlp[default]=={versions['yt-dlp']}", f"ytmusicapi=={versions['ytmusicapi']}"]
        self._run(
            [python(), "-m", "pip", "--isolated", "install", "--quiet", "--no-input",
             "--disable-pip-version-check", "--only-binary", ":all:",
             "--target", str(folder), *wanted],
            timeout=600,
        )  # fmt: skip

    def _try_out(self, folder: Path) -> None:
        self._run([*run_module_args("yt_dlp", folder), "--version"], timeout=60)
        code = "import sys; sys.path.insert(0, sys.argv[1]); import ytmusicapi"
        self._run([python(), "-c", code, str(folder)], timeout=60)

    @staticmethod
    def _run(command: list[str], timeout: float) -> None:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, creationflags=_NO_WINDOW,
        )  # fmt: skip
        if done.returncode:
            raise RuntimeError(done.stderr.strip()[-500:] or "command failed")
