"""Reads and unpacks a plugin without ever running any of it.

A plugin is a zip file with plugin.json, main.py and whatever else it needs. Everything here treats
those files as plain bytes. Nothing is imported, started or handed to another program, and all that
TuneLink says about a plugin comes from its JSON or from the names of its files.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

MANIFEST, PROGRAM, RULES = "plugin.json", "main.py", "recipe.json"
# Of the messages between TuneLink and a plugin, see host.py. A plugin says which one it needs.
API, OLDEST_API = 7, 1
MAX_PACKAGE, MAX_UNPACKED, MAX_FILES, MAX_MANIFEST = 10_000_000, 30_000_000, 200, 64_000
# What a plugin may ask TuneLink for, in words for the person.
PERMISSIONS = {
    "sound": "It gets the sound of the music that plays.",
    "song": "It sees which song plays, its lyrics and files of your songs, and can go on to the"
    " next song.",
    "cover": "It can show a video in place of the large cover.",
    "save": "It can save songs to your library.",
    "devices": "It sees the names of your linked devices, and can send messages to TuneLink there.",
}

_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_VERSION = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){1,3}")
_LINK = re.compile(r"https://[a-z0-9.-]+/[A-Za-z0-9._~/?#=&%+-]*")
_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]*")
_DEVICES = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)


class BadPlugin(Exception):
    """Its text is meant for the person."""


@dataclass(frozen=True)
class Need:
    """Something that has to be installed first."""

    text: str
    link: str = ""
    link_text: str = ""


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    version: str
    about: str
    permissions: tuple[str, ...] = ()
    need: Need | None = None
    after_off: str = ""  # what to think of once it is switched off
    offers: str = ""  # what other plugins may ask it to do, such as "listen for a song"


@dataclass(frozen=True)
class Package:
    manifest: Manifest
    files: dict[str, bytes] = field(repr=False)


def is_id(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 40 and _ID.fullmatch(value) is not None


def is_version(value: object) -> bool:
    return isinstance(value, str) and _VERSION.fullmatch(value) is not None


def is_link(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 300 and _LINK.fullmatch(value) is not None


def is_api(value: object) -> bool:
    return type(value) is int and OLDEST_API <= value <= API


def runs_code(names: set[str]) -> bool:
    """Only what is nothing but one recipe is just rules. Anything more, or unknown, is code."""
    return names != {RULES}


def parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise BadPlugin("A file of the plugin is damaged.") from None


def _text(data: dict[str, Any], key: str, most: int, wanted: bool = False) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > most or (wanted and not value.strip()):
        raise BadPlugin(f"The plugin's “{key}” isn't right.")
    return " ".join(value.split())


def read_need(value: object) -> Need | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise BadPlugin("The plugin's “need” isn't right.")
    link = value.get("link", "")
    if link and not is_link(link):
        raise BadPlugin("The plugin's link isn't right.")
    return Need(_text(value, "text", 600, wanted=True), link, _text(value, "link_text", 60))


def read_manifest(raw: bytes) -> Manifest:
    if len(raw) > MAX_MANIFEST:
        raise BadPlugin("The plugin's description is too long.")
    data = parse_json(raw)
    if not isinstance(data, dict):
        raise BadPlugin("The plugin's description is damaged.")
    if not is_api(data.get("tunelink_plugin")):
        raise BadPlugin("This plugin was made for another version of TuneLink.")
    if not is_id(data.get("id")) or not is_version(data.get("version")):
        raise BadPlugin("The plugin's id or version isn't right.")
    asked = data.get("permissions", [])
    if not isinstance(asked, list) or not all(isinstance(p, str) for p in asked):
        raise BadPlugin("The plugin's permissions aren't right.")
    if not set(asked) <= PERMISSIONS.keys():
        raise BadPlugin("This plugin asks for something that this TuneLink doesn't know.")
    return Manifest(
        data["id"],
        _text(data, "name", 60, wanted=True),
        data["version"],
        _text(data, "about", 600, wanted=True),
        tuple(p for p in PERMISSIONS if p in asked),
        read_need(data.get("need")),
        _text(data, "after_off", 300),
        _text(data, "offers", 60),
    )


def _checked_name(info: zipfile.ZipInfo) -> str:
    name = info.orig_filename  # zipfile cuts `filename` off at a zero byte
    parts = name.split("/")
    good = len(name) <= 120 and all(
        _PART.fullmatch(p) and not _DEVICES.fullmatch(p) and p[-1] not in ". " for p in parts
    )
    kind = stat.S_IFMT(info.external_attr >> 16)
    if not good or kind not in (0, stat.S_IFREG) or info.flag_bits & 0x1:
        raise BadPlugin("The plugin has a file with a name or type that isn't allowed.")
    return name


def read_package(raw: bytes) -> Package:
    """All of the plugin, in memory. One bad file refuses the whole of it."""
    if len(raw) > MAX_PACKAGE:
        raise BadPlugin("The plugin is too big.")
    files: dict[str, bytes] = {}
    room = MAX_UNPACKED
    try:
        with zipfile.ZipFile(BytesIO(raw)) as z:
            entries = [i for i in z.infolist() if not i.is_dir()]
            if len(entries) > MAX_FILES:
                raise BadPlugin("The plugin has too many files.")
            for info in entries:
                name = _checked_name(info)
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise BadPlugin("The plugin is packed in a way that isn't allowed.")
                with z.open(info) as f:
                    data = f.read(room + 1)  # the size that the zip file claims can be wrong
                room -= len(data)
                if room < 0:
                    raise BadPlugin("The plugin is too big.")
                files[name] = data
    except BadPlugin:
        raise
    except Exception:  # zipfile has many ways to say that a file is damaged
        raise BadPlugin("The plugin is damaged.") from None
    # Windows takes A.py and a.py for the same file, and a file can't also be a folder.
    lower = {n.lower() for n in files}
    folders = {n[:i] for n in lower for i, c in enumerate(n) if c == "/"}
    if len(lower) != len(entries) or folders & lower:
        raise BadPlugin("The plugin has the same file twice.")
    if not runs_code(set(files)):
        raise BadPlugin("Plugins that are just rules need a newer TuneLink.")
    if MANIFEST not in files or PROGRAM not in files:
        raise BadPlugin("This isn't a TuneLink plugin.")
    return Package(read_manifest(files[MANIFEST]), files)


def install(package: Package, root: Path) -> Path:
    """Put it in its place, instead of an older version. Nothing of it runs."""
    root.mkdir(parents=True, exist_ok=True)
    waiting = Path(tempfile.mkdtemp(prefix=".waiting-", dir=root))
    target = root / package.manifest.id
    old = waiting / "old"
    try:
        new = waiting / "new"
        for name, data in package.files.items():
            path = new.joinpath(*name.split("/"))
            if not path.resolve().is_relative_to(new.resolve()):
                raise BadPlugin("The plugin has a file with a name or type that isn't allowed.")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if target.exists():
            os.replace(target, old)
        try:
            os.replace(new, target)
        except OSError:
            if old.exists():
                os.replace(old, target)
            raise
    finally:
        shutil.rmtree(waiting, ignore_errors=True)
    return target


def installed(root: Path) -> dict[str, Manifest]:
    """Those that are here and can be read."""
    found = {}
    for path in sorted(root.glob("*/" + MANIFEST)) if root.is_dir() else ():
        if not is_id(path.parent.name):
            continue
        try:
            with path.open("rb") as f:
                manifest = read_manifest(f.read(MAX_MANIFEST + 1))
        except (BadPlugin, OSError):
            continue
        if manifest.id == path.parent.name and (path.parent / PROGRAM).is_file():
            found[manifest.id] = manifest
    return found


def remove(id: str, root: Path) -> None:
    """Raises OSError if a part of it can't be deleted."""
    if is_id(id) and (root / id).is_dir():
        shutil.rmtree(root / id)
