"""Library storage that two devices can change apart and merge without losing anything.

Every record keeps:
  fields + stamp  last writer wins, for edits to the same thing
  writes          newest write per device   {actor: seq}
  seen            what the deleter had seen {actor: seq}
  changes         newest change of any kind per device, used to pick what to send

A record is alive if it has a write that no deleter had seen, so a deletion only removes
what the person deleting could see. All parts merge with max(), so merging is safe to
repeat and ends the same on both sides in any order. Rules: docs/data-model.md.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import rank, score
from .lyrics import Lyrics
from .model import (
    CoverFile,
    Extra,
    LocalFile,
    Peer,
    Playlist,
    PlaylistItem,
    Position,
    Removals,
    Restored,
    Track,
    VersionVector,
)

SCHEMA_VERSION = 1
MAX_RECORD_BYTES = 16 * 1024
_MAX_INT = 2**62
KINDS = ("track", "playlist", "item", "vote")

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE records (
  kind TEXT NOT NULL, id TEXT NOT NULL, fields TEXT NOT NULL,
  hlc INTEGER NOT NULL, hlc_actor TEXT NOT NULL,
  writes TEXT NOT NULL, seen TEXT NOT NULL, changes TEXT NOT NULL,
  alive INTEGER NOT NULL,
  playlist_id TEXT GENERATED ALWAYS AS (json_extract(fields,'$.playlist_id')) VIRTUAL,
  track_id TEXT GENERATED ALWAYS AS (json_extract(fields,'$.track_id')) VIRTUAL,
  PRIMARY KEY (kind, id)
);
CREATE INDEX records_playlist ON records(playlist_id) WHERE kind='item';
CREATE INDEX records_track ON records(track_id) WHERE kind='item';
CREATE TABLE files (
  track_id TEXT PRIMARY KEY, path TEXT NOT NULL, size INTEGER NOT NULL,
  sha256 TEXT NOT NULL, mime TEXT NOT NULL
);
CREATE TABLE peers (
  static_key BLOB PRIMARY KEY, device_id TEXT NOT NULL, name TEXT NOT NULL,
  paired_at INTEGER NOT NULL
);
"""
# Added after the first release. An older app can still open a library that has them.
_ADDITIONS = (
    "CREATE INDEX IF NOT EXISTS records_vote ON records(track_id) WHERE kind='vote'",
    "CREATE TABLE IF NOT EXISTS runs (first_seq INTEGER PRIMARY KEY, mark TEXT NOT NULL)",
    # Deleted elsewhere, and kept on this device. hidden: then deleted here too.
    "CREATE TABLE IF NOT EXISTS kept (kind TEXT NOT NULL, id TEXT NOT NULL,"
    " hidden INTEGER NOT NULL, PRIMARY KEY (kind, id))",
    # Since 0.2: beside the songs, on this device only. rev grows with every change.
    "CREATE TABLE IF NOT EXISTS covers (track_id TEXT PRIMARY KEY, path TEXT NOT NULL,"
    " size INTEGER NOT NULL, sha256 TEXT NOT NULL, mime TEXT NOT NULL, rev INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS lyrics (track_id TEXT PRIMARY KEY, text TEXT NOT NULL,"
    " timed INTEGER NOT NULL, source TEXT NOT NULL, rev INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS looked (track_id TEXT NOT NULL, what TEXT NOT NULL,"
    " at INTEGER NOT NULL, PRIMARY KEY (track_id, what))",
    # Since 0.14. mark says which words were translated: Lyrics.mark.
    "CREATE TABLE IF NOT EXISTS translations (track_id TEXT NOT NULL, language TEXT NOT NULL,"
    " mark TEXT NOT NULL, text TEXT NOT NULL, PRIMARY KEY (track_id, language))",
)
_COVER = "track_id, path, size, sha256, mime"
_MARK = re.compile(r"[0-9a-f]{16}")


class LargeRemoval(Exception):
    """The peer's changes would remove a lot. Nothing was applied; ask the person."""

    def __init__(self, removals: Removals):
        super().__init__("sync would remove many songs or playlists")
        self.removals = removals


class PullAgain(Exception):
    """This library turned out to be an old backup, so the batch was cut short. Nothing was
    applied; ask again with the current position()."""


class InvalidRecord(ValueError):
    pass


def _max_merge(a: VersionVector, b: VersionVector) -> VersionVector:
    return {k: max(a.get(k, 0), b.get(k, 0)) for k in a.keys() | b.keys()}


def _is_live(record: dict[str, Any]) -> bool:
    """It has a write that no deleter had seen."""
    return not _covers(record["seen"], record["writes"])


def _covers(vv: VersionVector, other: VersionVector) -> bool:
    return all(vv.get(k, 0) >= n for k, n in other.items())


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


class Store:
    def __init__(self, path: Path | str, clock=lambda: int(time.time() * 1000)):
        self._clock = clock
        self._lock = threading.RLock()
        self._depth = 0
        self.amendments = 0  # since it was opened: changes that nobody waits for
        self._mark = secrets.token_hex(8)  # tells this opening's changes from a restored copy's
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        with self._tx():
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in _SCHEMA.split(";\n"):
                    if statement.strip():
                        self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                self._set("device_id", str(uuid.uuid4()))
                self._set("actor", uuid.uuid4().hex)
                self._set("vv", {})
                self._set("hlc", 0)
            elif version != SCHEMA_VERSION:
                raise RuntimeError(f"library was made by a different app version ({version})")
            for statement in _ADDITIONS:
                self._db.execute(statement)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- plumbing -------------------------------------------------------------------

    @contextmanager
    def _tx(self) -> Iterator[None]:
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self._db.execute("COMMIT")

    def _query(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def _get(self, key: str) -> Any:
        rows = self._query("SELECT value FROM meta WHERE key=?", (key,))
        return json.loads(rows[0][0]) if rows else None

    def _set(self, key: str, value: Any) -> None:
        self._db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, _dumps(value)))

    @property
    def device_id(self) -> str:
        return self._get("device_id")

    def version_vector(self) -> VersionVector:
        return self._get("vv")

    def position(self) -> Position:
        with self._tx():
            actor, vv = self._get("actor"), self._get("vv")
            marks = {a: m for a, m in (self._get("marks") or {}).items() if a in vv}
            if mine := self._mark_of(vv.get(actor, 0)):
                marks[actor] = mine
            return Position(vv, marks)

    def _mark_of(self, seq: int) -> str | None:
        """The mark of one of this device's own changes."""
        rows = self._query(
            "SELECT mark FROM runs WHERE first_seq<=? ORDER BY first_seq DESC LIMIT 1", (seq,)
        )
        return rows[0]["mark"] if rows else None

    def setting(self, name: str) -> Any:
        """A choice made on this device, or None. Settings are never synced."""
        return self._get(f"setting.{name}")

    def set_setting(self, name: str, value: Any) -> None:
        with self._tx():
            self._set(f"setting.{name}", value)

    def _next_seq(self) -> tuple[str, int]:
        actor, vv = self._get("actor"), self._get("vv")
        vv[actor] = vv.get(actor, 0) + 1
        self._set("vv", vv)
        if self._mark_of(vv[actor]) != self._mark:
            self._db.execute("INSERT INTO runs VALUES (?,?)", (vv[actor], self._mark))
        return actor, vv[actor]

    def _next_hlc(self) -> int:
        # Wall-clock milliseconds plus a counter that never goes back, even if the clock does.
        hlc = max(self._get("hlc") + 1, self._clock() << 16)
        self._set("hlc", hlc)
        return hlc

    def _load(self, kind: str, id: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM records WHERE kind=? AND id=?", (kind, id))
        return self._decode(rows[0]) if rows else None

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "kind": row["kind"],
            "id": row["id"],
            "fields": json.loads(row["fields"]),
            "stamp": [row["hlc"], row["hlc_actor"]],
            "writes": json.loads(row["writes"]),
            "seen": json.loads(row["seen"]),
            "changes": json.loads(row["changes"]),
        }

    def _save(self, r: dict[str, Any]) -> None:
        alive = _is_live(r)
        key = (r["kind"], r["id"])
        if alive:
            self._db.execute("DELETE FROM kept WHERE kind=? AND id=?", key)
        else:  # "alive" in the table means shown here: alive everywhere, or kept
            alive = bool(
                self._query("SELECT 1 FROM kept WHERE kind=? AND id=? AND NOT hidden", key)
            )
        self._db.execute(
            "INSERT OR REPLACE INTO records"
            "(kind,id,fields,hlc,hlc_actor,writes,seen,changes,alive) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                r["kind"], r["id"], _dumps(r["fields"]), r["stamp"][0], r["stamp"][1],
                _dumps(r["writes"]), _dumps(r["seen"]), _dumps(r["changes"]), alive,
            ),
        )  # fmt: skip

    def _write(self, kind: str, id: str, fields: dict[str, Any]) -> None:
        actor, seq = self._next_seq()
        r = self._load(kind, id) or {
            "kind": kind, "id": id, "fields": {}, "writes": {}, "seen": {}, "changes": {},
        }  # fmt: skip
        r["fields"] = {**r["fields"], **fields}  # keep fields a newer app version added
        if len(_dumps(r["fields"]).encode()) > MAX_RECORD_BYTES:
            raise InvalidRecord("record is too large")
        r["stamp"] = [self._next_hlc(), actor]
        r["writes"][actor] = r["changes"][actor] = seq
        self._save(r)

    def amend_track(self, found: Track) -> bool:
        """Fill in details that a song in the library lacks. Never replaces any, and is not a use
        of the song: a deletion made elsewhere still removes it."""
        with self._tx():
            if not self._is_alive("track", found.id):
                return False
            r = self._load("track", found.id)
            new = {k: v for k, v in found.to_fields().items() if v and not r["fields"].get(k)}
            if not new:
                return False
            r["fields"] = {**r["fields"], **new}
            _validated(r)
            actor, seq = self._next_seq()
            r["stamp"] = [self._next_hlc(), actor]
            r["changes"][actor] = seq
            self._save(r)
            self.amendments += 1
            return True

    def _touch(self, kind: str, id: str) -> None:
        """Count as a use of the record, so a deletion made elsewhere can't remove it unseen."""
        r = self._load(kind, id)
        if r is None:
            raise KeyError(id)
        # Kept after a deletion elsewhere: a use here must not bring it back over there.
        if not _is_live(r) and self._is_kept(kind, id):
            self._hide(kind, id, False)
            return
        actor, seq = self._next_seq()
        r["writes"][actor] = r["changes"][actor] = seq
        self._save(r)

    def _delete(self, kind: str, id: str) -> None:
        r = self._load(kind, id)
        if r is None:
            raise KeyError(id)
        # Already deleted elsewhere and only kept here, so there is nobody to tell.
        if not _is_live(r) and self._is_kept(kind, id):
            self._hide(kind, id, True)
            return
        actor, seq = self._next_seq()
        r["changes"][actor] = seq
        r["seen"] = _max_merge(r["seen"], self.version_vector())
        self._save(r)

    def _is_kept(self, kind: str, id: str) -> bool:
        return bool(self._query("SELECT 1 FROM kept WHERE kind=? AND id=?", (kind, id)))

    def _hide(self, kind: str, id: str, hidden: bool) -> None:
        """Show a kept record here, or take it out of view here. Nothing of this is synced."""
        self._db.execute("INSERT OR REPLACE INTO kept VALUES (?,?,?)", (kind, id, hidden))
        self._db.execute(
            "UPDATE records SET alive=? WHERE kind=? AND id=?", (not hidden, kind, id)
        )

    def _is_alive(self, kind: str, id: str) -> bool:
        return bool(
            self._query("SELECT 1 FROM records WHERE kind=? AND id=? AND alive", (kind, id))
        )

    def _require(self, kind: str, id: str) -> None:
        if not self._is_alive(kind, id):
            raise KeyError(id)

    # --- library --------------------------------------------------------------------

    def add_track(self, track: Track) -> None:
        with self._tx():
            if self._is_alive("track", track.id):
                return
            self._write("track", track.id, track.to_fields())

    def track(self, track_id: str) -> Track | None:
        """A song of the library."""
        rows = self._query(
            "SELECT fields FROM records WHERE kind='track' AND id=? AND alive", (track_id,)
        )
        return Track.from_fields(track_id, json.loads(rows[0]["fields"])) if rows else None

    def tracks(self) -> list[Track]:
        rows = self._query("SELECT id, fields FROM records WHERE kind='track' AND alive")
        found = [Track.from_fields(r["id"], json.loads(r["fields"])) for r in rows]
        return sorted(found, key=lambda t: (t.title.casefold(), t.id))

    def excluded_ids(self) -> set[str]:
        """The songs of playlists that are kept out of the normal mix."""
        rows = self._query(
            "SELECT DISTINCT i.track_id AS id FROM records p JOIN records i"
            " ON i.kind='item' AND i.alive AND i.playlist_id=p.id"
            " WHERE p.kind='playlist' AND p.alive AND json_extract(p.fields,'$.excluded')=1"
        )
        return {row["id"] for row in rows}

    def mix_tracks(self) -> list[Track]:
        """What the app may pick from by itself when it picks from the whole library."""
        excluded = self.excluded_ids()
        return [t for t in self.tracks() if t.id not in excluded]

    def remove_track(self, track_id: str) -> list[str]:
        """Remove from the library and every playlist. The audio file stays on disk.
        Returns the playlist entries it removed, so restore_track() can undo all of it."""
        with self._tx():
            self._require("track", track_id)
            rows = self._query(
                "SELECT id FROM records WHERE kind='item' AND alive AND track_id=?", (track_id,)
            )
            items = [row["id"] for row in rows]
            for id in items:
                self._delete("item", id)
            self._delete("track", track_id)
        return items

    def removed_tracks(self) -> list[Track]:
        rows = self._query("SELECT id, fields FROM records WHERE kind='track' AND NOT alive")
        return [Track.from_fields(r["id"], json.loads(r["fields"])) for r in rows]

    def restore_track(self, track_id: str, items: Iterable[str] = ()) -> None:
        with self._tx():
            self._touch("track", track_id)
            for id in items:
                self._touch("item", id)

    # --- scores ---------------------------------------------------------------------

    def vote(self, track_id: str, like: bool) -> int:
        """Like or dislike a song in the library. Returns its new score.

        Every vote is a record of its own, so votes made on two devices apart all count."""
        points = score.VOTE_POINTS if like else -score.VOTE_POINTS
        with self._tx():
            self._require("track", track_id)
            before = self.score(track_id)
            after = score.add(before, points)
            if after != before:
                self._write("vote", str(uuid.uuid4()), {"track_id": track_id, "points": points})
        return after

    def score(self, track_id: str) -> int:
        rows = self._query(
            "SELECT json_extract(fields,'$.points') AS points FROM records"
            " WHERE kind='vote' AND alive AND track_id=? ORDER BY hlc, hlc_actor, id",
            (track_id,),
        )
        return score.total(row["points"] for row in rows)

    def scores(self) -> dict[str, int]:
        """Songs that have been voted on. Any other song is at 0."""
        rows = self._query(
            "SELECT track_id, json_extract(fields,'$.points') AS points FROM records"
            " WHERE kind='vote' AND alive ORDER BY hlc, hlc_actor, id"
        )
        found: dict[str, int] = {}
        for row in rows:
            found[row["track_id"]] = score.add(found.get(row["track_id"], 0), row["points"])
        return found

    # --- playlists ------------------------------------------------------------------

    def create_playlist(self, name: str) -> str:
        id = str(uuid.uuid4())
        with self._tx():
            self._write("playlist", id, {"name": self._clean_name(name)})
        return id

    @staticmethod
    def _clean_name(name: str) -> str:
        name = " ".join(name.split())
        if not name or len(name) > 200:
            raise ValueError("a playlist name needs 1 to 200 characters")
        return name

    def rename_playlist(self, playlist_id: str, name: str) -> None:
        with self._tx():
            self._require("playlist", playlist_id)
            self._write("playlist", playlist_id, {"name": self._clean_name(name)})

    def exclude_playlist(self, playlist_id: str, excluded: bool) -> None:
        """Keep its songs out of mix_tracks(), or let them in again."""
        with self._tx():
            self._require("playlist", playlist_id)
            self._write("playlist", playlist_id, {"excluded": excluded})

    def delete_playlist(self, playlist_id: str) -> None:
        """Items stay behind it, so if it comes back, it comes back whole."""
        with self._tx():
            self._require("playlist", playlist_id)
            self._delete("playlist", playlist_id)

    def restore_playlist(self, playlist_id: str) -> None:
        with self._tx():
            self._touch("playlist", playlist_id)

    def playlists(self, removed: bool = False) -> list[Playlist]:
        rows = self._query(
            "SELECT p.id, p.fields, (SELECT COUNT(*) FROM records i WHERE i.kind='item'"
            " AND i.alive AND i.playlist_id=p.id AND EXISTS(SELECT 1 FROM records t"
            " WHERE t.kind='track' AND t.id=i.track_id AND t.alive)) AS n"
            " FROM records p WHERE p.kind='playlist' AND p.alive=?",
            (0 if removed else 1,),
        )
        found = []
        for r in rows:
            fields = json.loads(r["fields"])
            name, excluded = str(fields.get("name") or "Untitled"), fields.get("excluded") is True
            found.append(Playlist(r["id"], name, r["n"], excluded))
        return sorted(found, key=lambda p: (p.name.casefold(), p.id))

    def items(self, playlist_id: str) -> list[PlaylistItem]:
        rows = self._query(
            "SELECT i.id, i.fields, t.id AS tid, t.fields AS tfields FROM records i"
            " JOIN records t ON t.kind='track' AND t.id=i.track_id"
            " WHERE i.kind='item' AND i.alive AND t.alive AND i.playlist_id=?",
            (playlist_id,),
        )
        found = [
            PlaylistItem(
                r["id"], playlist_id, str(json.loads(r["fields"]).get("rank") or ""),
                Track.from_fields(r["tid"], json.loads(r["tfields"])),
            )
            for r in rows
        ]  # fmt: skip
        return sorted(found, key=lambda i: (i.rank, i.id))

    def add_to_playlist(self, playlist_id: str, track: Track) -> str:
        with self._tx():
            self._require("playlist", playlist_id)
            self.add_track(track)
            current = self.items(playlist_id)
            id = str(uuid.uuid4())
            last = current[-1].rank if current else None
            self._put_item(id, playlist_id, track.id, rank.between(last, None))
        return id

    def _put_item(self, id: str, playlist_id: str, track_id: str, position: str) -> None:
        self._write(
            "item", id, {"playlist_id": playlist_id, "track_id": track_id, "rank": position}
        )
        self._touch("playlist", playlist_id)
        self._touch("track", track_id)

    def remove_item(self, item_id: str) -> None:
        with self._tx():
            self._require("item", item_id)
            self._delete("item", item_id)

    def restore_item(self, item_id: str) -> None:
        with self._tx():
            self._touch("item", item_id)
            self._touch("track", self._load("item", item_id)["fields"]["track_id"])

    def move_item(self, item_id: str, new_index: int) -> None:
        with self._tx():
            self._require("item", item_id)
            playlist_id = self._load("item", item_id)["fields"]["playlist_id"]
            items = self.items(playlist_id)
            moved = next(i for i in items if i.id == item_id)
            others = [i for i in items if i.id != item_id]
            new_index = max(0, min(new_index, len(others)))
            before = others[new_index - 1].rank if new_index else None
            after = others[new_index].rank if new_index < len(others) else None
            if before is not None and after is not None and before >= after:
                # Both devices added at the same spot. Spread everything out once.
                others.insert(new_index, moved)
                position = None
                for item in others:
                    position = rank.between(position, None)
                    self._put_item(item.id, playlist_id, item.track.id, position)
            else:
                self._put_item(item_id, playlist_id, moved.track.id, rank.between(before, after))

    # --- sync -----------------------------------------------------------------------

    def changes_since(self, peer: Position) -> tuple[list[dict[str, Any]], Position]:
        """Records the peer lacks, and the position they bring it up to."""
        with self._tx():
            self._recover_from_rollback(peer)
            records = [self._decode(r) for r in self._query("SELECT * FROM records")]
            records = [r for r in records if not _covers(peer.vv, r["changes"])]
            return records, self.position()

    def _recover_from_rollback(self, peer: Position) -> bool:
        """If the peer knows a longer or different history of ours than we do, this library was
        restored from a backup. Reusing old numbers would hide edits, so continue as a new
        actor, forget the old one everywhere, and re-announce everything alive. That may
        bring back a deleted song, never lose one."""
        old, vv = self._get("actor"), self._get("vv")
        known, mark = peer.vv.get(old, 0), peer.marks.get(old)
        longer = known > vv.get(old, 0)
        different = known > 0 and mark is not None and mark != self._mark_of(known)
        if not longer and not different:
            return False
        alive = self._query("SELECT kind, id FROM records WHERE alive")
        dead = []
        for row in self._query("SELECT * FROM records"):
            r = self._decode(row)
            gone = not _is_live(r)
            named = [r[part].pop(old, None) for part in ("writes", "seen", "changes")]
            if any(n is not None for n in named):
                self._save(r)
                if gone:
                    dead.append(r)
        vv.pop(old, None)  # absent if the backup predates any change
        self._set("vv", vv)
        self._set("actor", uuid.uuid4().hex)
        self._db.execute("DELETE FROM runs")
        for row in alive:
            self._touch(row["kind"], row["id"])
        for r in dead:  # the old actor may have been the only trace of the deletion
            actor, seq = self._next_seq()
            r["changes"][actor] = seq
            self._save(r)
        return True

    def keep_everything(self) -> None:
        """Count as a use of everything in the library, so that deletions made elsewhere and not
        merged yet can't remove any of it."""
        with self._tx():
            for row in self._query("SELECT kind, id FROM records WHERE alive"):
                self._touch(row["kind"], row["id"])

    def _keep_songs(self, deleted: list[dict[str, Any]]) -> None:
        """Sync deletes no song. One deleted elsewhere stays here, in the playlists it was in."""
        songs = {r["id"] for r in deleted if r["kind"] == "track"}
        for id in songs:
            self._hide("track", id, False)
        for r in deleted:
            if r["kind"] == "item" and r["fields"]["track_id"] in songs:
                self._hide("item", r["id"], False)

    def _visible(self) -> tuple[dict[str, str], dict[str, str], set[str]]:
        tracks = {t.id: t.title for t in self.tracks()}
        lists = {p.id: p.name for p in self.playlists()}
        items = {
            r["id"]
            for r in self._query("SELECT id, playlist_id FROM records WHERE kind='item' AND alive")
            if r["playlist_id"] in lists
        }
        return tracks, lists, items

    def merge(
        self, records: list[dict[str, Any]], position: Position, allow_large_removal: bool = False
    ) -> Removals:
        """Apply a complete batch from changes_since(). All of it, or none of it."""
        records = [_validated(r) for r in records]
        position = valid_position(position.vv, position.marks)
        for r in records:
            if not _covers(position.vv, r["changes"]):
                raise InvalidRecord("batch does not cover its own records")
        with self._tx():
            rolled_back = self._recover_from_rollback(position)
        if rolled_back:
            raise PullAgain
        with self._tx():
            before = self._visible()
            newest = self._get("hlc")
            deleted = []
            for incoming in records:
                mine = self._load(incoming["kind"], incoming["id"])
                if mine:
                    if tuple(mine["stamp"]) > tuple(incoming["stamp"]):
                        incoming["fields"], incoming["stamp"] = mine["fields"], mine["stamp"]
                    for part in ("writes", "seen", "changes"):
                        incoming[part] = _max_merge(mine[part], incoming[part])
                newest = max(newest, incoming["stamp"][0])
                self._save(incoming)
                if mine and _is_live(mine) and not _is_live(incoming):
                    deleted.append(incoming)
            self._keep_songs(deleted)
            self._set("hlc", newest)
            mine = self.position()
            self._set("vv", _max_merge(mine.vv, position.vv))
            self._set("marks", merged_marks(mine, position))
            after = self._visible()
            removals = Removals(
                tracks=tuple(t for id, t in before[0].items() if id not in after[0]),
                playlists=tuple(n for id, n in before[1].items() if id not in after[1]),
                items=len(before[2] - after[2]),
            )
            if removals.is_large and not allow_large_removal:
                raise LargeRemoval(removals)  # rolls back
            return removals

    # --- backup files ---------------------------------------------------------------

    def backup(self) -> list[dict[str, Any]]:
        """Everything in the library, for a file. Without the counting that belongs to sync."""
        rows = map(self._decode, self._query("SELECT * FROM records WHERE alive ORDER BY kind, id"))
        return [{k: r[k] for k in ("kind", "id", "fields", "stamp")} for r in rows]

    def restore(self, records: Iterable[Any]) -> Restored:
        """Bring back what backup() had and the library lacks. Changes and removes nothing that is
        there. All of it or nothing. The rules: docs/data-model.md, "Backup files"."""
        none = {"writes": {}, "seen": {}, "changes": {}}
        found = [_validated({**r, **none} if isinstance(r, dict) else r) for r in records]
        found.sort(key=lambda r: KINDS.index(r["kind"]))  # an item needs its playlist and song
        back: dict[str, set[str]] = {kind: set() for kind in KINDS}
        used = set()
        with self._tx():
            newest = self._get("hlc")
            latest = max(newest, self._clock() << 16)
            for r in found:
                kind, id = r["kind"], r["id"]
                if self._is_alive(kind, id):
                    continue
                if kind == "item":
                    of = {
                        ("playlist", r["fields"]["playlist_id"]),
                        ("track", r["fields"]["track_id"]),
                    }
                    if not all(self._is_alive(*o) for o in of):
                        continue
                    used |= of
                if self._load(kind, id):
                    self._touch(kind, id)
                else:
                    # The old stamp, so that newer edits on other devices win.
                    r["stamp"] = [min(r["stamp"][0], latest), r["stamp"][1]]
                    newest = max(newest, r["stamp"][0])
                    actor, seq = self._next_seq()
                    r["writes"], r["changes"] = {actor: seq}, {actor: seq}
                    self._save(r)
                back[kind].add(id)
            for kind, id in sorted(used):
                if id not in back[kind]:
                    self._touch(kind, id)
            self._set("hlc", newest)
        return Restored(*(len(back[kind]) for kind in KINDS))

    # --- this device only: audio files and paired devices ---------------------------

    def set_file(self, f: LocalFile) -> None:
        with self._tx():
            self._db.execute(
                "INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
                (f.track_id, f.path, f.size, f.sha256, f.mime),
            )

    def file(self, track_id: str) -> LocalFile | None:
        rows = self._query("SELECT * FROM files WHERE track_id=?", (track_id,))
        return LocalFile(**rows[0]) if rows else None

    def files(self) -> list[LocalFile]:
        return [LocalFile(**r) for r in self._query("SELECT * FROM files ORDER BY track_id")]

    # Covers and lyrics are kept here for the same reason as audio: docs/data-model.md.

    def _next_rev(self) -> int:
        rev = self.extras_rev() + 1
        self._set("extras_rev", rev)
        return rev

    def extras_rev(self) -> int:
        """Grows whenever a cover or lyrics are added."""
        return self._get("extras_rev") or 0

    def set_cover(self, c: CoverFile) -> None:
        with self._tx():
            self._db.execute(
                "INSERT OR REPLACE INTO covers VALUES (?,?,?,?,?,?)",
                (c.track_id, c.path, c.size, c.sha256, c.mime, self._next_rev()),
            )

    def cover(self, track_id: str) -> CoverFile | None:
        rows = self._query(f"SELECT {_COVER} FROM covers WHERE track_id=?", (track_id,))
        return CoverFile(**rows[0]) if rows else None

    def cover_by_hash(self, sha256: str) -> CoverFile | None:
        """The songs of an album share one picture."""
        rows = self._query(f"SELECT {_COVER} FROM covers WHERE sha256=? LIMIT 1", (sha256,))
        return CoverFile(**rows[0]) if rows else None

    def covers(self) -> list[CoverFile]:
        return [CoverFile(**r) for r in self._query(f"SELECT {_COVER} FROM covers")]

    def set_lyrics(self, track_id: str, lyrics: Lyrics) -> None:
        with self._tx():
            self._db.execute(
                "INSERT OR REPLACE INTO lyrics VALUES (?,?,?,?,?)",
                (track_id, lyrics.text, lyrics.timed, lyrics.source, self._next_rev()),
            )

    def lyrics(self, track_id: str) -> Lyrics | None:
        rows = self._query("SELECT text, timed, source FROM lyrics WHERE track_id=?", (track_id,))
        return Lyrics(rows[0]["text"], bool(rows[0]["timed"]), rows[0]["source"]) if rows else None

    def set_translation(
        self, track_id: str, language: str, lyrics: Lyrics, lines: list[str]
    ) -> None:
        with self._tx():
            self._db.execute(
                "INSERT OR REPLACE INTO translations VALUES (?,?,?,?)",
                (track_id, language, lyrics.mark, "\n".join(lines)),
            )

    def translation(self, track_id: str, language: str, lyrics: Lyrics) -> list[str] | None:
        """One line for each of these lyrics, empty where there was nothing to translate."""
        rows = self._query(
            "SELECT text FROM translations WHERE track_id=? AND language=? AND mark=?",
            (track_id, language, lyrics.mark),
        )
        return rows[0]["text"].split("\n") if rows else None

    def lyrics_kinds(self) -> dict[str, str]:
        """ "timed" or "plain", by track id."""
        rows = self._query("SELECT track_id, timed FROM lyrics")
        return {r["track_id"]: "timed" if r["timed"] else "plain" for r in rows}

    def extras_after(self, rev: int) -> tuple[list[Extra], int]:
        """Covers and lyrics that were added after that extras_rev(), and what it is now."""
        with self._tx():
            covers = {
                r["track_id"]: CoverFile(**r)
                for r in self._query(f"SELECT {_COVER} FROM covers WHERE rev>?", (rev,))
            }
            lyrics = {
                r["track_id"]: "timed" if r["timed"] else "plain"
                for r in self._query("SELECT track_id, timed FROM lyrics WHERE rev>?", (rev,))
            }
            ids = sorted(covers.keys() | lyrics.keys())
            return [Extra(id, covers.get(id), lyrics.get(id)) for id in ids], self.extras_rev()

    def set_looked(self, track_id: str, what: Iterable[str]) -> None:
        """Remember that the web was asked, so that it isn't asked again every day."""
        with self._tx():
            for name in what:
                self._db.execute(
                    "INSERT OR REPLACE INTO looked VALUES (?,?,?)", (track_id, name, self._clock())
                )

    def looked(self, max_age_ms: int) -> set[tuple[str, str]]:
        """Track id and what was looked for, not longer ago than that."""
        rows = self._query(
            "SELECT track_id, what FROM looked WHERE at>?", (self._clock() - max_age_ms,)
        )
        return {(r["track_id"], r["what"]) for r in rows}

    def forget_looked(self, what: str) -> None:
        with self._tx():
            self._db.execute("DELETE FROM looked WHERE what=?", (what,))

    def look_for_times(self) -> None:
        """Once: up to 0.13 the search ended with lyrics that have no times."""
        with self._tx():
            if self._get("looked_for_times") is None:
                self._db.execute(
                    "DELETE FROM looked WHERE what='lyrics'"
                    " AND track_id IN (SELECT track_id FROM lyrics WHERE timed=0)"
                )
                self._set("looked_for_times", 1)

    def add_peer(self, peer: Peer) -> None:
        with self._tx():
            # Pairing a device again replaces its old key.
            self._db.execute("DELETE FROM peers WHERE device_id=?", (peer.device_id,))
            self._db.execute(
                "INSERT OR REPLACE INTO peers VALUES (?,?,?,?)",
                (peer.static_key, peer.device_id, peer.name, peer.paired_at),
            )

    def peers(self) -> list[Peer]:
        return [Peer(**r) for r in self._query("SELECT * FROM peers ORDER BY paired_at")]

    def peer_by_key(self, static_key: bytes) -> Peer | None:
        return next((p for p in self.peers() if p.static_key == static_key), None)

    def remove_peer(self, static_key: bytes) -> None:
        with self._tx():
            self._db.execute("DELETE FROM peers WHERE static_key=?", (static_key,))


def valid_vector(value: Any) -> VersionVector:
    if not isinstance(value, dict) or len(value) > 256:
        raise InvalidRecord("bad version vector")
    for k, n in value.items():
        if not isinstance(k, str) or not 0 < len(k) <= 64:
            raise InvalidRecord("bad version vector key")
        if type(n) is not int or not 0 <= n < _MAX_INT:
            raise InvalidRecord("bad version vector value")
    return dict(value)


def valid_position(vv: Any, marks: Any = None) -> Position:
    vv, marks = valid_vector(vv), {} if marks is None else marks
    if not isinstance(marks, dict) or not marks.keys() <= vv.keys():
        raise InvalidRecord("bad marks")
    if not all(isinstance(m, str) and _MARK.fullmatch(m) for m in marks.values()):
        raise InvalidRecord("bad mark")
    return Position(vv, dict(marks))


def merged_marks(mine: Position, theirs: Position) -> dict[str, str]:
    """A mark belongs to one change, so it goes with the larger number."""
    found = {}
    for actor in mine.vv.keys() | theirs.vv.keys():
        a, b = mine.vv.get(actor, 0), theirs.vv.get(actor, 0)
        mark = mine.marks.get(actor) if a >= b else theirs.marks.get(actor)
        if a == b and mark is None:
            mark = theirs.marks.get(actor)
        if mark is not None:
            found[actor] = mark
    return found


def _validated(r: Any) -> dict[str, Any]:
    """Peer data is untrusted input, even from a paired device."""
    if not isinstance(r, dict):
        raise InvalidRecord("record is not an object")
    kind, id, fields, stamp = r.get("kind"), r.get("id"), r.get("fields"), r.get("stamp")
    if kind not in KINDS or not isinstance(id, str) or not 0 < len(id) <= 128:
        raise InvalidRecord("bad record kind or id")
    if not isinstance(fields, dict) or len(_dumps(fields).encode()) > MAX_RECORD_BYTES:
        raise InvalidRecord("bad fields")
    if (
        not isinstance(stamp, list)
        or len(stamp) != 2
        or type(stamp[0]) is not int
        or not 0 <= stamp[0] < _MAX_INT
        or not isinstance(stamp[1], str)
    ):
        raise InvalidRecord("bad stamp")

    def optional(name: str, type_: type) -> None:
        if fields.get(name) is not None and type(fields[name]) is not type_:
            raise InvalidRecord(f"bad {name}")

    if kind == "track":
        for name in ("title", "album", "thumbnail_url"):
            optional(name, str)
        optional("artists", list)
        optional("duration_ms", int)
        optional("year", int)
    elif kind == "playlist":
        optional("name", str)
        optional("excluded", bool)
    elif kind == "vote":
        if not isinstance(fields.get("track_id"), str) or not fields["track_id"]:
            raise InvalidRecord("bad track_id")
        points = fields.get("points")
        if type(points) is not int or not score.LOWEST <= points <= score.HIGHEST:
            raise InvalidRecord("bad points")
    else:
        for name in ("playlist_id", "track_id", "rank"):
            if not isinstance(fields.get(name), str) or not fields[name]:
                raise InvalidRecord(f"bad {name}")
        if any(c not in rank.DIGITS for c in fields["rank"]) or fields["rank"].endswith("0"):
            raise InvalidRecord("bad rank")
    return {
        "kind": kind, "id": id, "fields": fields, "stamp": stamp,
        "writes": valid_vector(r.get("writes")), "seen": valid_vector(r.get("seen")),
        "changes": valid_vector(r.get("changes")),
    }  # fmt: skip
