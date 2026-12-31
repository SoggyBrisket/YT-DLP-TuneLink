"""The file that a library is saved to and brought back from. docs/data-model.md, "Backup files"."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

FORMAT = 1
MAX_BYTES = 64 * 10**6
ENDING = ".tunelink.json"


class BackupError(Exception):
    """Its text is for the person."""


@dataclass(frozen=True)
class Backup:
    made_at: int  # ms
    records: list[Any]
    settings: dict[str, Any] = field(default_factory=dict)
    channels: list[Any] = field(default_factory=list)
    made_on: str = "pc"

    def count(self, kind: str) -> int:
        return sum(isinstance(r, dict) and r.get("kind") == kind for r in self.records)


def write(path: Path, b: Backup) -> None:
    """An older file of that name stays until the new one is complete."""
    data = {
        "tunelink_backup": FORMAT, "from": b.made_on, "made_at": b.made_at,
        "settings": b.settings, "channels": b.channels, "records": b.records,
    }  # fmt: skip
    part = path.with_name(path.name + ".part")
    try:
        with part.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def read(path: Path) -> Backup:
    """The records are checked by Store.restore()."""
    with path.open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
    other = BackupError("That file isn't a TuneLink backup, or it is damaged.")
    if len(raw) > MAX_BYTES:
        raise other
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_refuse)
    except (ValueError, RecursionError):
        raise other from None
    if not isinstance(data, dict) or type(data.get("tunelink_backup")) is not int:
        raise other
    if data["tunelink_backup"] > FORMAT:
        raise BackupError("A newer TuneLink made this backup. Update TuneLink first.")
    b = Backup(
        data.get("made_at"), data.get("records"), data.get("settings", {}),
        data.get("channels", []), data.get("from"),
    )  # fmt: skip
    kinds = (int, list, dict, list, str)
    parts = (b.made_at, b.records, b.settings, b.channels, b.made_on)
    if any(type(p) is not kind for p, kind in zip(parts, kinds, strict=True)):
        raise other
    return b


def _refuse(name: str) -> NoReturn:
    raise ValueError(name)  # NaN and Infinity aren't JSON, and the phone would refuse them
