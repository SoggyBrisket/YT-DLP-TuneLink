"""What the person said about the videos: which is a song's right one, and which are wrong.

It stays on this PC. The person can save or copy it, to show where the search goes wrong, so nothing
is in it that says something about them or their PC: only songs, videos and the answers."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Iterable
from pathlib import Path

from find import Video


def _told(v: Video) -> dict:
    return {"id": v.id, "title": v.title, "channel": v.artist, "seconds": v.seconds}


class Answers:
    def __init__(self, path: Path):
        self._path = path
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        self._songs: dict[str, dict] = data if isinstance(data, dict) else {}

    def __len__(self) -> int:
        return len(self._songs)

    def right(self, song: str) -> Video | None:
        v = self._songs.get(song, {}).get("right")
        return Video(v["id"], v["title"], v["channel"], v["seconds"]) if v else None

    def wrong(self, song: str) -> set[str]:
        return {v["id"] for v in self._songs.get(song, {}).get("wrong", [])}

    def note(self, song: dict, video: Video, offered: Iterable[Video], yes: bool) -> None:
        """`offered` are the videos that the search had for this song, the likeliest first."""
        entry = self._songs.setdefault(song["id"], {"right": None, "wrong": [], "offered": []})
        entry.update(
            song=song.get("title", ""),
            artists=song.get("artists", []),
            seconds=(song.get("ms") or 0) // 1000,
            date=time.strftime("%Y-%m-%d"),
        )
        # The first list is the search's own. Later ones lack what was said no to.
        entry["offered"] = entry["offered"] or [_told(v) for v in offered]
        entry["wrong"] = [v for v in entry["wrong"] if v["id"] != video.id]
        if yes:
            entry["right"] = _told(video)
        else:
            entry["wrong"].append(_told(video))
            if entry["right"] and entry["right"]["id"] == video.id:
                entry["right"] = None
        self._write(self._path, json.dumps(self._songs))

    def text(self, version: str) -> str:
        songs = [{"song_id": id} | entry for id, entry in self._songs.items()]
        return json.dumps({"plugin": "music-video", "version": version, "answers": songs}, indent=1)

    def export(self, folder: Path, version: str) -> Path | None:
        path = folder / "TuneLink video answers.json"
        return path if self._write(path, self.text(version)) else None

    def _write(self, path: Path, text: str) -> bool:
        """Never only half of it."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            new = path.with_name(path.name + ".new")
            new.write_text(text, "utf-8")
            os.replace(new, path)
        except OSError as e:
            print(f"answers not written: {type(e).__name__}", file=sys.stderr, flush=True)
            return False
        return True
