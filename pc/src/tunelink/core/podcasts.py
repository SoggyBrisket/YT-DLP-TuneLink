"""Podcast channels and their episodes, on this PC only. Kept apart from the library, because
paired devices of today would refuse a sync with something they don't know."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
WATCHED_PART = 0.9  # of an episode; many end with minutes of advertising
DAY_MS = 86_400_000
REAL_DATE = 10**11  # smaller ones only keep the order in which YouTube's page had them


class State(StrEnum):
    KNOWN = "known"  # listed, and downloaded only if the person asks
    WANTED = "wanted"  # to be downloaded, or to be looked at again at next_try
    HERE = "here"
    STUCK = "stuck"  # YouTube wouldn't give it; `problem` says why


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    picture: str | None
    added_at: int
    listed_at: int = 0  # when its episodes were last read successfully


@dataclass(frozen=True)
class Episode:
    id: str  # YouTube's id of the video
    channel_id: str
    title: str
    published: int  # ms
    picture: str | None = None
    duration_ms: int | None = None
    state: State = State.KNOWN
    problem: str = ""
    needs_account: bool = False
    by_hand: bool = False  # the person asked for it, so its length doesn't matter
    next_try: int = 0
    tries: int = 0
    size: int = 0
    arrived_at: int = 0
    position_ms: int = 0
    watched_at: int | None = None
    keep: bool = False

    @property
    def watched_from(self) -> int | None:
        """The place from which it counts as watched."""
        return int(self.duration_ms * WATCHED_PART) if self.duration_ms else None


_SCHEMA = (
    "CREATE TABLE channels (id TEXT PRIMARY KEY, name TEXT NOT NULL, picture TEXT,"
    " added_at INTEGER NOT NULL, listed_at INTEGER NOT NULL)",
    "CREATE TABLE episodes (id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, title TEXT NOT NULL,"
    " published INTEGER NOT NULL, picture TEXT, duration_ms INTEGER, state TEXT NOT NULL,"
    " problem TEXT NOT NULL, needs_account INTEGER NOT NULL, by_hand INTEGER NOT NULL,"
    " next_try INTEGER NOT NULL, tries INTEGER NOT NULL, size INTEGER NOT NULL,"
    " arrived_at INTEGER NOT NULL, position_ms INTEGER NOT NULL, watched_at INTEGER,"
    " keep INTEGER NOT NULL)",
    "CREATE INDEX episodes_channel ON episodes(channel_id)",
)
_CHANNEL = [f.name for f in fields(Channel)]
_EPISODE = [f.name for f in fields(Episode)]


def _episode(row: sqlite3.Row) -> Episode:
    values = dict(row)
    for name in ("needs_account", "by_hand", "keep"):
        values[name] = bool(values[name])
    return Episode(**values | {"state": State(values["state"])})


class PodcastStore:
    """Can be used from several threads."""

    def __init__(self, path: Path | str, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self._db.execute("BEGIN")
            for statement in _SCHEMA:
                self._db.execute(statement)
            self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self._db.execute("COMMIT")
        elif version != SCHEMA_VERSION:
            raise RuntimeError(f"podcasts were saved by a different app version ({version})")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def now(self) -> int:
        return int(self._clock() * 1000)

    def _query(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    # --- channels -------------------------------------------------------------------

    def channels(self) -> list[Channel]:
        rows = self._query("SELECT * FROM channels ORDER BY name COLLATE NOCASE, id")
        return [Channel(**r) for r in rows]

    def channel(self, id: str) -> Channel | None:
        rows = self._query("SELECT * FROM channels WHERE id=?", (id,))
        return Channel(**rows[0]) if rows else None

    def add_channel(self, id: str, name: str, picture: str | None) -> bool:
        """False if it is there already."""
        with self._lock:
            made = self._db.execute(
                f"INSERT OR IGNORE INTO channels ({','.join(_CHANNEL)}) VALUES (?,?,?,?,0)",
                (id, name, picture, self.now()),
            )
            return made.rowcount == 1

    def remove_channel(self, id: str) -> None:
        """Its episodes that are here stay until they are deleted. The others go."""
        with self._lock:
            self._db.execute("DELETE FROM channels WHERE id=?", (id,))
            self._db.execute(
                "DELETE FROM episodes WHERE channel_id=? AND state<>?", (id, State.HERE)
            )

    def set_listed(self, id: str) -> None:
        self._query("UPDATE channels SET listed_at=? WHERE id=?", (self.now(), id))

    # --- episodes -------------------------------------------------------------------

    def episodes(self) -> list[Episode]:
        """Newest first."""
        return list(
            map(_episode, self._query("SELECT * FROM episodes ORDER BY published DESC, id"))
        )

    def episode(self, id: str) -> Episode | None:
        rows = self._query("SELECT * FROM episodes WHERE id=?", (id,))
        return _episode(rows[0]) if rows else None

    def known(self, channel_id: str) -> set[str]:
        rows = self._query("SELECT id FROM episodes WHERE channel_id=?", (channel_id,))
        return {r["id"] for r in rows}

    def add(self, e: Episode) -> bool:
        """False if it is known, or its channel was removed meanwhile."""
        marks = ",".join("?" * len(_EPISODE))
        with self._lock:
            if self.channel(e.channel_id) is None:
                return False
            made = self._db.execute(
                f"INSERT OR IGNORE INTO episodes ({','.join(_EPISODE)}) VALUES ({marks})",
                [getattr(e, name) for name in _EPISODE],
            )
            return made.rowcount == 1

    def change(self, id: str, **values: Any) -> None:
        if values.keys() - set(_EPISODE):
            raise ValueError("not a field of an episode")
        what = ",".join(f"{name}=?" for name in values)
        self._query(f"UPDATE episodes SET {what} WHERE id=?", (*values.values(), id))

    def set_missing_date(self, id: str, published: int) -> None:
        self._query(
            "UPDATE episodes SET published=? WHERE id=? AND published<?", (published, id, REAL_DATE)
        )

    def drop(self, id: str) -> None:
        self._query("DELETE FROM episodes WHERE id=?", (id,))

    def next_wanted(self) -> Episode | None:
        """What to get now. What the person asked for goes first, then the oldest."""
        rows = self._query(
            "SELECT * FROM episodes WHERE state=? AND next_try<=?"
            " ORDER BY by_hand DESC, published, id LIMIT 1",
            (State.WANTED, self.now()),
        )
        return _episode(rows[0]) if rows else None

    def used(self) -> int:
        rows = self._query("SELECT TOTAL(size) FROM episodes WHERE state=?", (State.HERE,))
        return int(rows[0][0])

    def finished_with(self, days: int, not_before: int = 0) -> list[Episode]:
        """Watched so long ago that they can go. Before `not_before` none can."""
        now = self.now()
        if now < not_before:
            return []
        rows = self._query(
            "SELECT * FROM episodes WHERE state=? AND NOT keep AND watched_at<=?",
            (State.HERE, now - days * DAY_MS),
        )
        return list(map(_episode, rows))
