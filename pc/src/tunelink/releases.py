"""Finds newer versions of TuneLink itself on GitHub, and installs them on Windows.

The installer is run only if it carries a signature made with the project's own key. The key is
not on the releases page, so somebody who can only change the files there can't get theirs run.
The signature covers the version too: an old installer can't be passed off as a new one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from tunelink import __version__

log = logging.getLogger(__name__)

PROJECT = "SoggyBrisket/YT-DLP-TuneLink"
RELEASES = f"https://api.github.com/repos/{PROJECT}/releases?per_page=50"
MAX_LIST, MAX_SIGNATURE, MAX_INSTALLER = 5_000_000, 4_000, 1_000_000_000
# The public half of the key that also signs the Android app.
PUBLIC_KEY = b"""-----BEGIN PUBLIC KEY-----
MIICIjANBgkqhkiG9w0BAQEFAAOCAg8AMIICCgKCAgEAmWu5kZSlDYhtIDoAsGpN
rdTx7B30xx+jl/0IWY+o0MHZiuOvLRnFTfQ25t0qqahb/C4ukwwFuBwTtDFW15Ig
ZZXFLs2XL2mSSb521N3wMNwCrw9YRNXPu6riqyJc0tYirAiQXyk/g2lFvLnpdVvJ
fFNiIYwyIt9L+b4E6tjoW/LX4MuQMZqDkj3MxBIKAJ5WYhFIRHVNWmgrdU2d21n2
ZtxTCbfZgvcvrpXABLANW/9XPuIyFKCm/FYyq2rcJjBwN0DQ+uq3utuioBwB/SRR
3VHEnKMQ1uvhMQHaFC4njAZyAbU/AkFexfSOrM8eBWaOUAK2fbDq2aamvIvyb4BE
R/e6Kx48wOwNHcj2URxYtyQXKqSJLxFgZTf0TeNlpGs8HIgt+kVwa2u0znIMS9iD
t+17HBI3A7pMi6/sY6rmxXrnJsy26nFLJamsTVK9JvJUcI6buoC+AvSaD3zbOe9S
mdPl7L3ouwvCxa4Nk32Rfm8b9XZtHFkC9SA6v3+7aZfxsePgsSFscdlrMA/pPDWK
+au7WoQvf2XhB5mN++M1Sj1yw36Bgfzwt08rLWfx5fEzNqJRhBtKWbfDkn3AulCE
eUjc36M46UnAX5BMvpKelSRhFpTzQikVMLwSt1JNkek6TEo3Wlf5NRci7YHPT1Qx
3IULVekpgYTiZZ2ltkKIbv8CAwEAAQ==
-----END PUBLIC KEY-----
"""
_PADDING = padding.PSS(padding.MGF1(hashes.SHA256()), padding.PSS.MAX_LENGTH)


class UpdateError(Exception):
    """Its text is meant for the person."""


def numbers(version: str) -> tuple[int, ...]:
    """1.2 and 1.2.0 are the same version. Raises ValueError for anything but numbers."""
    if not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6}){1,3}", version):
        raise ValueError(f"not a version: {version!r}")
    parts = [int(n) for n in version.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def installer_name(version: str) -> str:
    return f"TuneLink-{version}-setup.exe"


def signed_text(version: str, sha256: str) -> bytes:
    return f"TuneLink for Windows\n{version}\n{sha256}\n".encode()


def sign(private_key, version: str, installer: Path) -> str:
    text = signed_text(version, _sha256(installer))
    return base64.b64encode(private_key.sign(text, _PADDING, hashes.SHA256())).decode()


def check_signature(signature: str, version: str, sha256: str, key: bytes) -> None:
    try:
        raw = base64.b64decode(signature.strip(), validate=True)
        load_pem_public_key(key).verify(
            raw, signed_text(version, sha256), _PADDING, hashes.SHA256()
        )
    except (ValueError, InvalidSignature):
        raise UpdateError(
            "The update isn't signed by TuneLink, so it was not installed. Your version stays."
        ) from None


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    signature_url: str
    size: int

    @property
    def page(self) -> str:
        return f"https://github.com/{PROJECT}/releases/tag/v{self.version}"


def newest(releases: object, current: str) -> Release | None:
    """The highest version above the current one that has an installer. Releases for the phone
    only, drafts and releases without files are passed over."""
    best = None
    for entry in releases if isinstance(releases, list) else []:
        try:
            if entry["draft"] or entry["prerelease"]:
                continue
            version = entry["tag_name"].removeprefix("v")
            if numbers(version) <= numbers(best.version if best else current):
                continue
            files = {a["name"]: a for a in entry["assets"]}
            setup = files[installer_name(version)]
            signature = files[installer_name(version) + ".sig"]
            urls = setup["browser_download_url"], signature["browser_download_url"]
            if all(u.startswith("https://") for u in urls) and 0 < setup["size"] <= MAX_INSTALLER:
                best = Release(version, *urls, setup["size"])
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return best


def _open(url: str):
    # GitHub refuses requests that don't say what program they come from.
    request = urllib.request.Request(url, headers={"User-Agent": f"TuneLink/{__version__}"})
    return urllib.request.urlopen(request, timeout=30)


def installed_with_setup() -> bool:
    """False for a copy that was unzipped or runs from the source: setup can't update those."""
    app = Path(sys.prefix).parents[1:2]
    return sys.platform == "win32" and any((a / "unins000.exe").exists() for a in app)


class Releases:
    def __init__(self, folder: Path, current: str = __version__, key: bytes = PUBLIC_KEY):
        self._folder, self.current, self._key = folder, current, key
        self.can_install = installed_with_setup()
        self._stopped = False
        shutil.rmtree(folder, ignore_errors=True)  # the installer that brought this version

    def stop(self) -> None:
        self._stopped = True

    def check(self) -> Release | None:
        with _open(RELEASES) as r:
            return newest(json.loads(r.read(MAX_LIST)), self.current)

    def download(self, release: Release, progress: Callable[[int, int | None], None]) -> Path:
        """The path of an installer whose signature is right."""
        with _open(release.signature_url) as r:
            signature = r.read(MAX_SIGNATURE).decode("ascii", "replace")
        self._folder.mkdir(parents=True, exist_ok=True)
        path = self._folder / installer_name(release.version)
        digest, done = hashlib.sha256(), 0
        try:
            with _open(release.url) as r, path.open("wb") as f:
                while block := r.read(1 << 18):
                    done += len(block)
                    if self._stopped or done > release.size:
                        break
                    digest.update(block)
                    f.write(block)
                    progress(done, release.size)
            if self._stopped:
                raise UpdateError("The update was stopped.")
            if done != release.size:
                raise UpdateError("The download is incomplete. Please try again.")
            check_signature(signature, release.version, digest.hexdigest(), self._key)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path


def start_installer(path: Path) -> None:
    """Call last: setup waits until this program has ended, then opens the new version."""
    log.info("starting %s", path.name)
    # /SILENT shows only the progress, and still shows a message if something goes wrong.
    command = [str(path), "/SILENT", "/SP-", "/NOCANCEL", "/NORESTART", "/UPDATE=1"]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(command, cwd=os.path.dirname(path), close_fds=True, creationflags=flags)
