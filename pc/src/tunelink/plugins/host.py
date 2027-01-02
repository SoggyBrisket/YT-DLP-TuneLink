"""Runs one plugin in a process of its own, and talks to it.

TuneLink writes to the plugin's standard input. Each message is a letter, the length of what follows
(4 bytes, little-endian), and that many bytes: `J` for JSON, or `S` for sound, which is 48 kHz mono
in 16 bits. The plugin answers on its standard output with one JSON object on a line. When its input
ends, a plugin has to end too.

To the plugin, by `t`:
    hello   v (this version of the messages), settings (what it saved last, or {}), components (the
            folder with a newer yt-dlp and ytmusicapi than Python's own, or "") (4)
    set     id, value: the person changed something on its panel
    press   id: the person pressed a button there
    asked   by (a plugin's id), name, data: another plugin asks for what this one offers (2)
    answer  by, data: from the plugin that was asked, or with `refused` in place of data (2)
    song    the song in the player bar, whenever something of this changes: id, title, artists,
            ms (its length or null), playing, looking (for lyrics), and lyrics: null, or timed,
            source and lines, each with its time in ms or null. Without a song, id is "".
            Only with the permission `song` (4). Also file: where the whole song lies on this PC,
            or "", and large: whether its large cover is on the screen (5). Also cover: where
            TuneLink keeps the song's picture (JPEG, PNG or WebP), or "". A song that is only
            streamed has one too, while the sound file may have none in it (6)
    devices devices: the linked devices that can be reached now, each with id and name, whenever
            that changes. Only with the permission `devices` (6)
    heard   device, name, data: from the same plugin on a linked device. Needs `devices` too (6)
    sample  id, title, file and cover (its picture's file, or "") of a song on this PC, as an
            answer to `sample`. All are "" if there is none (6)
    kept    title, artist (as they were asked for), ok, why: the answer to `keep`. why is "" for a
            song that was saved now, "had", "not found", "busy" or "failed" (7)
From the plugin:
    panel   items: what to show on its card, see ITEMS
    update  id, value: a new value for one of them
    save    settings: an object to be given back at the next start
    sound   on: whether it wants the music's sound. Only with the permission `sound`
    badge   text: shown in the player bar, or nothing if empty
    say     text: a short message
    ask     plugin, data: ask another plugin for what it `offers` in its plugin.json (2). The person
            has to allow that first, for each plugin that asks. Until then it is refused
    answer  plugin, data: to one that asked (2)
    search  text: open TuneLink's search with it, just after the person pressed a button there (2)
    pause   stop TuneLink's own sound, because the plugin plays something itself (3)
    next    go on to the next song. Only with the permission `song` (4)
    cover   song (its id), url, shifts: show a video without sound in place of the large cover,
            while that song plays. It has to come from this PC (http://127.0.0.1:…). shifts says
            where the song is in it: a list of [from which ms of the song on, by how many ms the
            video is later]. Also ask, if wanted: a question to put under the video, with Yes, Maybe
            and No. The answer comes as a press with the id cover:yes, cover:maybe or cover:no,
            and song. Without a
            url, the cover comes back. Needs the permission `cover` (5)
    tell    device (its id), data: an object of at most 4,000 bytes for the same plugin on that
            device. Lost if it can't be reached. Needs the permission `devices` (6)
    sample  asks for any song on this PC, to show on its page what it does. Only with the
            permission `song` (6)
    under   song (its id), text, button: a line under the large cover while that song plays, and
            what stands on a button beside it, if anything. A press of it comes as a press with
            the id cover:again, and song. Without text it goes. Needs the permission `cover`. A
            video from `cover` that can't be played comes back as a press with cover:failed
    keep    title, artist: save this song to the library. Only a song on YouTube Music with that
            title and artist counts. Only with the permission `save` (7)
(2), (3), (4), (5), (6) and (7) came with that version of the messages. Anything
else is passed over, so that both sides can learn new words.
"""

from __future__ import annotations

import json
import logging
import re
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from tunelink.media.updater import python

from .package import API, PROGRAM, Manifest, is_id, is_link

log = logging.getLogger(__name__)

MAX_LINE = 100_000
MAX_WAITING = 200_000  # bytes of sound that the plugin hasn't taken; two seconds
PRESS_LASTS = 3.0  # seconds
MAX_MESSAGES = 100  # in a second
END_MS = 1500
# The fields of each kind of item besides id, with the type each must have.
ITEMS: dict[str, dict[str, type]] = {
    "text": {"text": str},
    "warning": {"text": str},
    "switch": {"text": str, "value": bool},
    "slider": {"text": str, "value": int},  # 0 to 100
    "choice": {"text": str, "value": str, "options": list},
    "button": {"text": str},
    "link": {"text": str, "url": str},
    "meter": {"text": str, "value": int},  # 0 to 100
    # A silent one that goes on and on while the page is open. url is like that of `cover` (6)
    "video": {"text": str, "url": str},
}


_HERE = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/[A-Za-z0-9._~/-]{0,200}")
MAX_SHIFTS, MAX_MS = 500, 24 * 3600 * 1000


@dataclass(frozen=True)
class CoverVideo:
    """A video for the place of the large cover."""

    song: str
    url: str
    shifts: tuple[tuple[int, int], ...]
    ask: str = ""  # a yes-or-no question about it, for under the video

    def at(self, ms: int) -> int:
        """The place in the video that belongs to this moment of the song. It can be outside."""
        return ms + next((s for start, s in reversed(self.shifts) if start <= ms), 0)


def checked_cover(m: dict[str, Any]) -> CoverVideo | None:
    song, url, shifts = m.get("song"), m.get("url"), m.get("shifts", [])
    if not isinstance(song, str) or not isinstance(url, str) or not _HERE.fullmatch(url):
        return None
    if not isinstance(shifts, list) or len(shifts) > MAX_SHIFTS:
        return None
    for s in shifts:
        if not isinstance(s, list) or len(s) != 2 or any(type(n) is not int for n in s):
            return None
        if any(abs(n) > MAX_MS for n in s):
            return None
    ask = m.get("ask")
    ask = " ".join(ask.split())[:80] if isinstance(ask, str) else ""
    return CoverVideo(song, url, tuple(sorted((a, b) for a, b in shifts)), ask)


@dataclass(frozen=True)
class Under:
    """A line under the large cover, with a button if it names one."""

    song: str
    text: str
    button: str = ""


def checked_under(m: dict[str, Any]) -> Under | None:
    song, text, button = (m.get(k, "") for k in ("song", "text", "button"))
    if not all(isinstance(x, str) for x in (song, text, button)) or not (text := text.strip()):
        return None
    return Under(song, " ".join(text.split())[:240], " ".join(button.split())[:40])


def checked_items(value: object) -> list[dict[str, Any]]:
    """What can be shown of a panel."""
    items = []
    for n, item in enumerate(value[:40] if isinstance(value, list) else []):
        if not isinstance(item, dict) or not isinstance(kind := item.get("kind"), str):
            continue
        fields = ITEMS.get(kind)
        if fields is None or any(type(item.get(k)) is not t for k, t in fields.items()):
            continue
        if kind == "link" and not is_link(item["url"]):
            continue
        if kind == "video" and not _HERE.fullmatch(item["url"]):
            continue
        made = {k: item[k][:1000] if fields[k] is str else item[k] for k in fields}
        if kind == "choice":
            made["options"] = [
                (o[0][:300], o[1][:200])
                for o in item["options"][:100]
                if isinstance(o, list) and len(o) == 2 and all(isinstance(x, str) for x in o)
            ]
        given = item.get("id")
        id = given[:60] if isinstance(given, str) else f"#{n}"
        items.append({"id": id, "kind": kind, "enabled": item.get("enabled") is not False, **made})
    return items


class Host(QObject):
    changed = Signal()  # its panel or its badge
    updated = Signal(str, object)  # one item's new value
    said = Signal(str)
    saved = Signal(object)
    sound_wanted = Signal(bool)
    search_wanted = Signal(str)
    pause_wanted = Signal()
    next_wanted = Signal()
    sample_wanted = Signal()
    keep_wanted = Signal(str, str)  # a song's title and artist
    cover_wanted = Signal(object)  # a CoverVideo or None
    under_wanted = Signal(object)  # an Under or None
    tells = Signal(str, object)  # a linked device's id, and data for it
    asks = Signal(str, object)  # another plugin's id, and data for it
    answers = Signal(str, object)
    ended = Signal(bool)  # whether it ended by itself, which it shouldn't

    def __init__(
        self,
        manifest: Manifest,
        folder: Path,
        settings: dict,
        parent: QObject,
        components: Path | None = None,
    ):
        super().__init__(parent)
        self.manifest, self.folder = manifest, folder
        self.items: list[dict[str, Any]] = []
        self.badge = ""
        self._stopping = False
        self._line = b""
        self._process = QProcess(self)
        self._process.setWorkingDirectory(str(folder))
        self._process.readyReadStandardOutput.connect(self._read)
        self._process.readyReadStandardError.connect(self._read_errors)
        self._process.finished.connect(lambda *_: self._over())
        self._process.errorOccurred.connect(self._failed)
        # -I also keeps Python from loading anything that lies beside main.py. -B keeps it from
        # leaving its caches there, because the signature is for everything in the folder.
        self._process.start(python(), ["-I", "-B", "-u", str(folder / PROGRAM)])
        self.send("hello", v=API, settings=settings, components=str(components or ""))
        self._second = QTimer(self, interval=1000)
        self._second.timeout.connect(self._new_second)
        self._second.start()
        self._messages = 0
        self._pressed = -PRESS_LASTS

    # --- to the plugin --------------------------------------------------------------

    def send(self, t: str, **fields: Any) -> None:
        raw = json.dumps({"t": t, **fields}).encode()
        self._write(b"J", raw)

    def press(self, id: str, **more: Any) -> None:
        self._pressed = time.monotonic()
        self.send("press", id=id, **more)

    def sound(self, pcm: bytes) -> None:
        if self._process.bytesToWrite() < MAX_WAITING:  # else it hangs: let this part go
            self._write(b"S", pcm)

    def _write(self, kind: bytes, raw: bytes) -> None:
        if self._process.state() != QProcess.ProcessState.NotRunning and not self._stopping:
            self._process.write(kind + struct.pack("<I", len(raw)) + raw)

    # --- from the plugin ------------------------------------------------------------

    def _new_second(self) -> None:
        self._messages = 0

    def _read_errors(self) -> None:
        text = self._process.readAllStandardError().data()[-4000:].decode("utf-8", "replace")
        log.info("plugin %s: %s", self.manifest.id, text.strip())

    def _read(self) -> None:
        *lines, self._line = (self._line + self._process.readAllStandardOutput().data()).split(
            b"\n"
        )
        if len(self._line) > MAX_LINE:
            self._line = b""
        for line in lines:
            self._messages += 1
            if self._messages > MAX_MESSAGES or len(line) > MAX_LINE or self._stopping:
                continue
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(message, dict):
                self._take(message)

    def _take(self, m: dict[str, Any]) -> None:
        t, text = m.get("t"), m.get("text")
        if t == "panel":
            self.items = checked_items(m.get("items"))
            self.changed.emit()
        elif t == "update" and type(m.get("value")) in (int, bool, str):
            for item in self.items:
                if item["id"] == m.get("id") and type(item.get("value")) is type(m["value"]):
                    item["value"] = m["value"]
                    self.updated.emit(item["id"], m["value"])
        elif t == "save" and isinstance(m.get("settings"), dict):
            self.saved.emit(m["settings"])
        elif t == "sound" and "sound" in self.manifest.permissions:
            self.sound_wanted.emit(m.get("on") is True)
        elif t == "badge" and isinstance(text, str):
            self.badge = " ".join(text.split())[:60]
            self.changed.emit()
        elif t in ("ask", "answer") and is_id(m.get("plugin")) and isinstance(m.get("data"), dict):
            (self.asks if t == "ask" else self.answers).emit(m["plugin"], m["data"])
        elif t == "search" and isinstance(text, str):
            # Only as an answer to a press, so that a plugin can't change the page by itself.
            words = " ".join(text.split())[:200]
            if words and time.monotonic() - self._pressed < PRESS_LASTS:
                self._pressed = -PRESS_LASTS
                self.search_wanted.emit(words)
        elif t == "pause":
            self.pause_wanted.emit()
        elif t == "next" and "song" in self.manifest.permissions:
            self.next_wanted.emit()
        elif t == "sample" and "song" in self.manifest.permissions:
            self.sample_wanted.emit()
        elif t == "keep" and "save" in self.manifest.permissions:
            title, artist = m.get("title"), m.get("artist")
            if all(isinstance(x, str) and x.strip() for x in (title, artist)):
                self.keep_wanted.emit(title[:150], artist[:150])
        elif t == "cover" and "cover" in self.manifest.permissions:
            self.cover_wanted.emit(checked_cover(m))
        elif t == "under" and "cover" in self.manifest.permissions:
            self.under_wanted.emit(checked_under(m))
        elif t == "tell" and "devices" in self.manifest.permissions:
            device, data = m.get("device"), m.get("data")
            if isinstance(device, str) and isinstance(data, dict):
                self.tells.emit(device, data)
        elif t == "say" and isinstance(text, str):
            self.said.emit(" ".join(text.split())[:200])

    # --- the end --------------------------------------------------------------------

    def _failed(self, error: QProcess.ProcessError) -> None:
        if error is QProcess.ProcessError.FailedToStart:
            self._over()

    def _over(self) -> None:
        self._second.stop()
        self.items, self.badge = [], ""
        self.ended.emit(not self._stopping)

    def stop(self) -> None:
        """Returns once it is gone, and doesn't wait long for that."""
        if self._stopping:
            return
        self._stopping = True
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.closeWriteChannel()
            if not self._process.waitForFinished(END_MS):
                self._process.kill()
                self._process.waitForFinished(END_MS)
