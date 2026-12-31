"""The featured plugins: a signed list and the plugins themselves, on the `plugins` branch of
TuneLink's repository on GitHub.

The list names each plugin's version and SHA-256. It is signed with a key of its own, which isn't on
GitHub, so somebody who can only change the branch can't send anything to people.
"""

from __future__ import annotations

import base64
import hashlib
import json
import urllib.request
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tunelink import __version__

from .package import (
    MAX_PACKAGE,
    BadPlugin,
    Need,
    Package,
    is_api,
    is_id,
    is_version,
    parse_json,
    read_need,
)
from .package import read_package as read

BRANCH = "https://raw.githubusercontent.com/SoggyBrisket/YT-DLP-TuneLink/plugins/"
LIST = "featured.json"
MAX_LIST = 500_000
PUBLIC_KEY = "+3aUBfjpc1hNdx8sKet0vvbsPzEY036d1Vb99uuS3NU="


@dataclass(frozen=True)
class Offer:
    id: str
    name: str
    version: str
    about: str
    sha256: str
    need: Need | None = None

    @property
    def file(self) -> str:
        return f"{self.id}-{self.version}.zip"


@dataclass(frozen=True)
class Featured:
    number: int  # goes up with every change, so that an old list can't come back
    offers: tuple[Offer, ...]
    blocked: frozenset[tuple[str, str]] = frozenset()  # id and version of bad ones


def signed_text(text: str) -> bytes:
    return b"TuneLink featured plugins\n" + text.encode()


def read_list(raw: bytes, key: str = PUBLIC_KEY) -> Featured:
    outer = parse_json(raw)
    try:
        text, signature = outer["list"], base64.b64decode(outer["signature"], validate=True)
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(key))
        public.verify(signature, signed_text(text))
    except (KeyError, TypeError, ValueError, AttributeError, InvalidSignature):
        raise BadPlugin("The list of plugins isn't signed by TuneLink, so it isn't used.") from None
    data = json.loads(text)  # ours from here on, but it may be from a later TuneLink
    offers = []
    for p in data["plugins"]:
        if is_id(p.get("id")) and is_version(p.get("version")) and is_api(p.get("api")):
            offers.append(
                Offer(p["id"], p["name"], p["version"], p["about"], p["sha256"],
                      read_need(p.get("need")))
            )  # fmt: skip
    blocked = frozenset((b["id"], b["version"]) for b in data.get("blocked", []))
    return Featured(data["number"], tuple(offers), blocked)


def _get(name: str, most: int) -> bytes:
    request = urllib.request.Request(
        BRANCH + name, headers={"User-Agent": f"TuneLink/{__version__}"}
    )
    with urllib.request.urlopen(request, timeout=30) as r:
        raw = r.read(most + 1)
    if len(raw) > most:
        raise BadPlugin("The download is too big.")
    return raw


def get_list() -> Featured:
    return read_list(_get(LIST, MAX_LIST))


def get_plugin(offer: Offer) -> Package:
    """Downloaded and checked, not installed."""
    raw = _get(offer.file, MAX_PACKAGE)
    if hashlib.sha256(raw).hexdigest() != offer.sha256:
        raise BadPlugin("The download isn't what the list says, so it wasn't installed.")
    package = read(raw)
    if (package.manifest.id, package.manifest.version) != (offer.id, offer.version):
        raise BadPlugin("The download isn't what the list says, so it wasn't installed.")
    return package
