"""Whether a plugin was really made by TuneLink: a signature over all of its files.

The signature lies in the plugin as tunelink.sig, so it also goes along with a plugin that comes as
a file or from another place. It is made with the key of the featured list, which isn't on GitHub.
Nothing that a plugin says about itself counts, and one changed, added or missing file is enough for
the signature to be wrong. Nothing of the plugin runs here.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import shutil
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .package import MAX_FILES, MAX_UNPACKED

log = logging.getLogger(__name__)

PUBLIC_KEY = "+3aUBfjpc1hNdx8sKet0vvbsPzEY036d1Vb99uuS3NU="
SIGNATURE = "tunelink.sig"
CACHE = "__pycache__"


def verified(signature: object, message: bytes, key: str = "") -> bool:
    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(key or PUBLIC_KEY))
        public.verify(base64.b64decode(signature, validate=True), message)
    except (TypeError, ValueError, InvalidSignature):
        return False
    return True


def signed_files(files: dict[str, bytes]) -> bytes:
    """What the signature is for: the name and SHA-256 of every file, except its own."""
    lines = [f"{hashlib.sha256(files[n]).hexdigest()} {n}\n" for n in sorted(files)
             if n != SIGNATURE]  # fmt: skip
    return b"TuneLink plugin\n" + "".join(lines).encode()


def is_signed(files: dict[str, bytes], signature: object = None) -> bool:
    """With the signature among the files, or with the one given here."""
    given = files.get(SIGNATURE) if signature is None else signature
    return verified(given, signed_files(files))


def _read(folder: Path) -> dict[str, bytes]:
    """All files of an installed plugin. Raises OSError if there is more than a plugin can have."""
    files: dict[str, bytes] = {}
    room = MAX_UNPACKED
    for path in folder.rglob("*"):
        if path.is_dir() and not path.is_symlink():
            continue
        room -= path.stat().st_size
        if room < 0 or len(files) >= 2 * MAX_FILES:
            raise OSError("too much in the folder")
        files[path.relative_to(folder).as_posix()] = path.read_bytes()
    return files


def check_installed(folder: Path, offered: str = "") -> bool:
    """Whether the plugin in this folder is signed, as it lies there now.

    `offered` is the signature that the featured list has for this version. Plugins that were
    installed before there were signatures get it that way, if it fits what is here."""
    try:
        files = _read(folder)
        # TuneLink up to 0.15 let Python leave its caches there. They aren't part of the plugin, but
        # Python would run them, so they have to go before the rest can count as signed.
        caches = {n[: n.index(CACHE) + len(CACHE)] for n in files if CACHE in n.split("/")}
        own = {n: data for n, data in files.items() if CACHE not in n.split("/")}
        signed = is_signed(own)
        adopt = not signed and bool(offered) and is_signed(own, offered)
        if not signed and not adopt:
            return is_signed(files)
        for name in caches:
            shutil.rmtree(folder / name)
        if adopt:
            (folder / SIGNATURE).write_text(offered, "ascii")
    except (OSError, UnicodeError):
        log.warning("could not check the signature of %s", folder.name, exc_info=True)
        return False
    return True
