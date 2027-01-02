"""Music videos: the video of the song that plays, in place of its cover in TuneLink.
TuneLink starts this file as a program of its own. How the two talk is in TuneLink's plugins/host.py.

The song keeps playing with its own sound. TuneLink shows the picture of the video at the place that
belongs to the song, which this program finds by comparing the sound of both. Nothing is looked up
while the large cover isn't on the screen. Without a video, the cover just stays.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))  # TuneLink starts Python without it

from answers import Answers
from find import BUSY as BUSY_TEXT
from find import Busy, File, Place, Trouble, Video, YouTube
from keep import Library, Recording, Saved, SavedParts, usual_folder
from match import loudness, match
from stream import Joined, Parts, Pieces, Refused, Server, TooMany

HEIGHTS = {"1080": "1080p, sharp", "720": "720p", "480": "480p, for slow internet"}
REST = 4.0  # seconds. Who skips through songs doesn't want a video of each
KNOWN_REST = 1.0  # the same, if YouTube isn't asked
SONG_WAIT = 40.0  # seconds for the song's file to be here
TRIED = 2  # videos of a song that are asked for, if the first one can't be had
FRESH = 4 * 3600.0  # seconds. YouTube's addresses are good for about six hours
KEPT = 100  # songs whose videos are remembered, also after a restart
MISSED = 14 * 86400.0  # seconds until a song without a video is looked for again
ROOM = 40_000  # letters of settings. TuneLink keeps up to 50,000
BUSY = 3600.0  # seconds without a question, once YouTube wants fewer of them
IDLE = "Open a song's large cover in TuneLink, and its video starts there."


ROOMS = {"2": "2 GB", "5": "5 GB", "10": "10 GB", "20": "20 GB"}  # for saved videos
QUESTION = "Is this the right video?"
NOT_LINED_UP = " It couldn't be lined up with the song, so it may be off."
VERSION = json.loads(Path(__file__).with_name("plugin.json").read_text("utf-8"))["version"]
CLIP = shutil.which("clip") if sys.platform == "win32" else None


def tell(t: str, **fields) -> None:
    try:
        sys.stdout.write(json.dumps({"t": t, **fields}) + "\n")
        sys.stdout.flush()
    except OSError:
        os._exit(0)  # TuneLink is gone


@dataclass
class Found:
    """What is known of a song's videos."""

    videos: list[Video]
    at: int = 0  # the one that is shown
    chosen: bool = False  # by the person, so no other is tried
    place: Place | None = None
    shifts: list[list[int]] = field(default_factory=list)
    matched: bool = False  # the shifts come from comparing the sound
    looking: bool = False  # the person asked for another one than the right one
    soon: bool = False  # the person waits for it
    when: float = 0.0  # its addresses were given out
    asked: float = 0.0  # the search


def place_of(e: Exception) -> str:
    """What went wrong and where in the code, without any address."""
    files = [
        f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(e.__traceback__)[-3:]
    ]
    said = re.sub(r"https?://\S+", "…", str(e))[:300]
    return f"{type(e).__name__}: {said} (in {' > '.join(files)})"


def copy(text: str) -> bool:
    """Windows' own little program for the clipboard."""
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(
            [CLIP], check=False, input=text.encode("utf-16"), creationflags=hidden, timeout=10
        )
        return True
    except (OSError, subprocess.SubprocessError) as e:
        print(f"not copied: {type(e).__name__}", file=sys.stderr, flush=True)
        return False


def open_first(files: list[File], stopped: threading.Event) -> Pieces | Parts:
    """The first of them that YouTube really hands out."""
    trouble: OSError = OSError("there is none")
    for f in files:
        try:
            made = (Parts if f.in_parts else Pieces)(f.url, f.headers, stopped)
            if isinstance(made, Parts):
                made.check()
            return made
        except OSError as e:
            print(f"not to be had, in parts {f.in_parts}: {e.__class__.__name__}", file=sys.stderr)
            trouble = e
            if isinstance(e, TooMany):
                break
    raise trouble


class Show:
    def __init__(
        self,
        youtube: Callable[[str], YouTube] = YouTube,
        folder: Path | None = None,
        downloads: Path | None = None,
    ) -> None:
        self._make_youtube = youtube
        self.youtube: YouTube | None = None
        self.settings: dict = {}
        self.song: dict = {"id": ""}
        self.known: dict[str, Found] = {}
        self.state, self.detail, self.failed = IDLE, "", False
        self._quiet_until = 0.0
        self.server = Server()
        self._job: threading.Event | None = None  # set when nobody wants its result any more
        self._lock = threading.RLock()
        self._file_here = threading.Condition(self._lock)
        self.library = Library(folder or usual_folder())
        self.library.changed = self._saved_changed
        self._recording: Recording | None = None
        self.answers = Answers((folder or usual_folder()) / "answers.json")
        self._downloads = downloads or Path.home() / "Downloads"
        self._shown: tuple[dict, Video, list[Video]] | None = None  # the song, and what it got

    # --- what TuneLink says -------------------------------------------------------------

    def take(self, m: dict) -> None:
        t, id = m["t"], m.get("id")
        with self._lock:
            if t == "hello":
                height = m["settings"].get("height")
                room = m["settings"].get("room")
                self.settings = {
                    "height": height if height in HEIGHTS else "1080",
                    "keep": m["settings"].get("keep") is True,
                    "room": room if room in ROOMS else "5",
                }
                self.library.room = int(self.settings["room"]) << 30
                self.remember(m["settings"])
                self.youtube = self._make_youtube(m.get("components") or "")
                self.show_panel()
            elif t == "song":
                self.take_song(m)
            elif t == "press" and id == "copy" and CLIP:
                text = f"Music videos {VERSION}: {self.state} {self.detail}".strip()
                tell("say", text="Copied." if copy(text) else "Windows didn't take the text.")
            elif t == "press" and id == "again":
                self._quiet_until = 0.0
                self.save()
                if self.song["id"] and self.song.get("large"):
                    self.begin()
                else:
                    self.say(IDLE)
            elif t == "press" and id in ("cover:yes", "cover:no"):
                self.answer(id == "cover:yes", m.get("song"))
            elif t == "press" and id in ("right", "wrong"):
                self.answer(id == "right", self.song["id"])
            elif t == "press" and id == "export":
                path = self.answers.export(self._downloads, VERSION)
                text = f"Saved in Downloads as “{path.name}”." if path else "It couldn't be saved."
                tell("say", text=text)
            elif t == "press" and id == "copy_answers" and CLIP:
                done = copy(self.answers.text(VERSION))
                tell("say", text="Copied." if done else "Windows didn't take the text.")
            elif t == "press" and id == "other":
                self.another()
            elif t == "set" and id == "height" and m["value"] in HEIGHTS:
                self.settings["height"] = m["value"]
                self.save()
                for f in self.known.values():
                    f.place = None
                if self._job:
                    self.begin()
            elif t == "set" and id == "keep" and isinstance(m["value"], bool):
                self.settings["keep"] = m["value"]
                self.save()
                if not m["value"] and self._recording:
                    self._recording.end(may_ask=False)
                    self._recording = None
                elif m["value"] and self._job:
                    self.begin()
                self.show_panel()
            elif t == "set" and id == "room" and m["value"] in ROOMS:
                self.settings["room"] = m["value"]
                self.library.room = int(m["value"]) << 30
                self.save()
                self.library.trim()
            elif t == "press" and id == "forget":
                if self._recording:
                    self._recording.end(may_ask=False)
                    self._recording = None
                self.end()
                self.library.clear()
                self.say(IDLE)

    def remember(self, saved: dict) -> None:
        """What the last start had found, so that YouTube isn't asked for it again."""
        until, seen = saved.get("quiet_until"), saved.get("seen")
        if isinstance(until, (int, float)):
            self._quiet_until = min(until, time.time() + BUSY)
        for id, one in seen.items() if isinstance(seen, dict) else ():
            try:
                self.known[id] = Found(
                    [Video(*map(str, v[:3]), *map(int, v[3:4])) for v in one[1]],
                    asked=float(one[0]),
                )
            except (TypeError, ValueError, IndexError):
                continue

    def save(self) -> None:
        seen = {
            id: [int(f.asked), [[v.id, v.title[:100], v.artist[:50], v.seconds] for v in f.videos]]
            for id, f in self.known.items()
        }
        while len(repr(seen)) > ROOM:
            del seen[next(iter(seen))]
        tell("save", settings=self.settings | {"seen": seen, "quiet_until": self._quiet_until})

    def take_song(self, song: dict) -> None:
        if song["id"] != self.song["id"]:
            self.end()
            self.say(IDLE)
        self.song = song
        self._file_here.notify_all()
        if song["id"] and song.get("large") and self._job is None:
            self.begin()

    def another(self) -> None:
        found = self.known.get(self.song["id"])
        if found and len(found.videos) > 1:
            found.at, found.place, found.chosen = (found.at + 1) % len(found.videos), None, True
            found.looking = found.soon = True
            self.begin()

    def answer(self, yes: bool, song: str | None) -> None:
        """What the person says of the video that is shown."""
        if not self._shown or self._shown[0]["id"] != song:
            return
        (playing, video, offered), self._shown = self._shown, None
        self.answers.note(playing, video, offered, yes)
        found = self.known.get(song)
        if yes or not found:
            if found:
                found.looking, found.chosen = False, True
            self.show_panel()
            return
        if self._recording:
            self._recording.end(may_ask=False)  # a wrong one isn't worth the room
            self._recording = None
        found.videos = [v for v in found.videos if v.id != video.id]
        found.at, found.place, found.shifts = 0, None, []
        found.chosen = found.looking = False
        found.soon = True
        self.save()
        self.begin()

    def _apply(self, found: Found, song: str) -> None:
        """Takes what the person has said about this song's videos."""
        shown = found.videos[found.at].id if found.videos else None
        wrong, right = self.answers.wrong(song), self.answers.right(song)
        found.videos = [v for v in found.videos if v.id not in wrong]
        ids = [v.id for v in found.videos]
        if right and not found.looking:  # "Another video" was pressed otherwise
            if right.id not in ids:
                found.videos.insert(0, right)
                ids.insert(0, right.id)
            found.at, found.chosen = ids.index(right.id), True
        else:
            found.at = ids.index(shown) if shown in ids else 0
        if not found.videos or found.videos[found.at].id != shown:
            found.place, found.shifts = None, []

    def _tell_cover(self, song: dict, found: Found, url: str, shifts: list[list[int]]) -> None:
        video = found.videos[found.at]
        said = self.answers.right(song["id"])
        ask = {} if said and said.id == video.id else {"ask": QUESTION}
        self._shown = (song, video, list(found.videos)) if ask else None
        tell("cover", song=song["id"], url=url, shifts=shifts, **ask)

    def _saved_changed(self) -> None:
        with self._lock:
            if self.settings:
                self.show_panel()

    def show_panel(self) -> None:
        count, size = self.library.totals()
        found = self.known.get(self.song["id"])
        tell("panel", items=[
            {"kind": "text", "id": "state", "text": self.state},
            *([{"kind": "button", "id": "copy", "text": "Copy this message"}]
              if self.failed and CLIP else []),
            *([{"kind": "button", "id": "again", "text": "Ask YouTube again now"}]
              if self._quiet_until > time.time() else []),
            *([{"kind": "button", "id": "right", "text": "This is the right video"},
               {"kind": "button", "id": "wrong", "text": "This is the wrong video"}]
              if self._shown and self._shown[0]["id"] == self.song["id"] else []),
            {"kind": "button", "id": "other", "text": "Another video for this song",
             "enabled": bool(found and len(found.videos) > 1)},
            {"kind": "choice", "id": "height", "text": "Picture", "value": self.settings["height"],
             "options": [[k, v] for k, v in HEIGHTS.items()]},
            {"kind": "switch", "id": "keep", "text": "Save the videos that you watch",
             "value": self.settings["keep"]},
            *([{"kind": "choice", "id": "room", "text": "Room for them", "value": self.settings["room"],
                "options": [[k, v] for k, v in ROOMS.items()]}]
              if self.settings["keep"] or count else []),
            *([{"kind": "button", "id": "forget",
                "text": f"Delete the saved videos ({count}, {size / (1 << 30):.1f} GB)"}]
              if count else []),
            *([{"kind": "button", "id": "export",
                "text": f"Save my answers to Downloads ({len(self.answers)})"}]
              if len(self.answers) else []),
            *([{"kind": "button", "id": "copy_answers", "text": "Copy my answers"}]
              if len(self.answers) and CLIP else []),
        ])  # fmt: skip

    def say(self, text: str, failed: bool = False, detail: str = "") -> None:
        """On the plugin's page. Nothing is written over the cover."""
        self.state, self.failed, self.detail = text, failed, detail
        self.show_panel()

    # --- the video of the song ----------------------------------------------------------

    def end(self) -> None:
        self._shown = None
        if self._job:
            self._job.set()
            self._job = None
            self._file_here.notify_all()
            tell("cover")
            self.server.clear()
        if self._recording:
            self._recording.end(may_ask=time.time() >= self._quiet_until)
            self._recording = None

    def begin(self) -> None:
        self.end()
        if not self.song["id"]:
            return
        self._job = job = threading.Event()
        threading.Thread(target=self._run, args=(job, dict(self.song)), daemon=True).start()

    def _run(self, job: threading.Event, song: dict) -> None:
        failed, detail = True, ""
        try:
            said = self._find(job, song)
        except Busy as e:
            detail = e.detail
            with self._lock:
                self._quiet_until = time.time() + BUSY
                self.save()
                said = self._break()
        except Trouble as e:
            said, detail = str(e), e.detail
        except Refused as e:
            said = f"YouTube refused to hand out this video ({e})."
            self._forget_place(song)
        except Exception as e:  # noqa: BLE001 - YouTube changed something, or the internet is gone
            said = f"The video couldn't be loaded. {place_of(e)}"
            print(said, file=sys.stderr, flush=True)
            self._forget_place(song)
        else:
            failed = False
        with self._lock:
            if not job.is_set():
                self.say(said, failed, detail)

    def _break(self) -> str:
        until = time.strftime("%H:%M", time.localtime(self._quiet_until))
        return (
            f"{BUSY_TEXT} This plugin asks nothing until {until}, and covers stay. With a VPN, "
            "others who share your address count too."
        )

    def _forget_place(self, song: dict) -> None:
        if found := self.known.get(song["id"]):
            found.place = None

    def _find(self, job: threading.Event, song: dict) -> str:
        found = self.known.get(song["id"])
        if found and not found.videos and time.time() - found.asked > MISSED:
            found = None
        right = self.answers.right(song["id"])
        with self._lock:
            if found is None and right:  # no search is needed
                found = self.known[song["id"]] = Found([right])
            if found:
                self._apply(found, song["id"])
        saved = self._saved(found)
        known = found and (found.place or saved or found.soon or not found.videos)
        if job.wait(KNOWN_REST if known else REST):
            return ""
        fresh = found and found.place and time.time() - found.when < FRESH
        may_show = fresh or saved or (found and not found.videos)
        if time.time() < self._quiet_until and not may_show:
            return self._break()
        if found is None:
            self._tell_state(job, "Looking for the video…")
            videos = self.youtube.videos(song["title"], song["artists"], song["ms"])
            with self._lock:
                found = self.known[song["id"]] = Found(videos, asked=time.time())
                self._apply(found, song["id"])
                while len(self.known) > KEPT:
                    del self.known[next(iter(self.known))]
                self.save()
        if not found.videos and self.answers.wrong(song["id"]):
            return "You said no to every video that was found, so the cover stays."
        if not found.videos:
            return "No music video of this song was found on YouTube, so its cover stays."
        if saved:
            return self._show_saved(job, song, found, saved)
        recorded = None
        if fresh:
            picture = open_first(found.place.pictures, job)
            recorded = picture
        else:
            self._tell_state(job, "Loading the video…")
            picture = self._choose(job, found)
            recorded = picture
        with self._lock:
            if job.is_set() or picture is None:
                return ""
            if self.settings["keep"] and recorded:
                self._record(song, found, recorded)
            url = self.server.show(picture, job)
            self._tell_cover(song, found, url, found.shifts)
        return self._showing(found)

    def _showing(self, found: Found) -> str:
        unsure = "" if found.matched else NOT_LINED_UP
        return f"Showing “{found.videos[found.at].title}”.{unsure}"

    # --- saved videos -------------------------------------------------------------------

    def _key(self, found: Found) -> str:
        return f"{found.videos[found.at].id}-{self.settings['height']}"

    def _saved(self, found: Found | None) -> tuple[Saved | SavedParts, dict] | None:
        """The saved video of this song and what was noted with it, if there is one."""
        if not (found and found.videos):
            return None
        key = self._key(found)
        about, picture = self.library.about(key), self.library.open(key)
        return (picture, about) if about is not None and picture else None

    def _show_saved(self, job: threading.Event, song: dict, found: Found, saved: tuple) -> str:
        """Without a question to YouTube."""
        picture, about = saved
        shifts = about.get("songs", {}).get(song["id"])
        found.matched = shifts is not None
        with self._lock:
            if job.is_set():
                return ""
            url = self.server.show(picture, job)
            self._tell_cover(song, found, url, shifts or [[0, 0]])
        return self._showing(found)

    def _record(self, song: dict, found: Found, picture: Pieces | Parts) -> None:
        songs = {song["id"]: found.shifts} if found.matched else {}
        about = {"title": found.videos[found.at].title, "songs": songs}
        self._recording = self.library.record(self._key(found), picture, about)

    def _tell_state(self, job: threading.Event, text: str) -> None:
        with self._lock:
            if not job.is_set():
                self.say(text)

    def _choose(self, job: threading.Event, found: Found) -> Pieces | Parts | None:
        """Opens the likeliest video, or the next one if YouTube doesn't give it."""
        height, trouble = int(self.settings["height"]), None
        count = len(found.videos)
        for n in [found.at] if found.chosen else range(count)[found.at : found.at + TRIED]:
            try:
                place = self.youtube.place(found.videos[n], height, job)
                picture = open_first(place.pictures, job)
            except TooMany as e:
                raise Busy(BUSY_TEXT, str(e)) from e
            except Busy:
                raise
            except (Trouble, OSError) as e:
                trouble = trouble or e
                continue
            shifts = self._compare(job, place)
            if job.is_set():
                return None
            found.at, found.place, found.shifts = n, place, shifts or [[0, 0]]
            found.matched = bool(shifts)
            found.when = time.time()
            return picture
        raise trouble

    def _compare(self, job: threading.Event, place: Place) -> list[list[int]] | None:
        with self._file_here:
            self._file_here.wait_for(lambda: job.is_set() or self.song.get("file"), SONG_WAIT)
            file = self.song.get("file")
        if job.is_set() or not file:
            return None
        try:
            sound = open_first(place.sounds, job)
            theirs = loudness(Joined(sound) if isinstance(sound, Parts) else sound, job.is_set)
            ours = loudness(file, job.is_set)
        except Exception as e:  # noqa: BLE001 - PyAV has errors of its own for what is damaged
            print(f"not compared: {type(e).__name__}", file=sys.stderr, flush=True)
            return None
        return None if job.is_set() else match(ours, theirs)


def main() -> None:
    """Messages from TuneLink. When they end, so does this program, whatever it is doing."""
    show, source = Show(), sys.stdin.buffer
    while len(head := source.read(5)) == 5:
        raw = source.read(struct.unpack("<I", head[1:])[0])
        if head[:1] == b"J":
            show.take(json.loads(raw))
    os._exit(0)


if __name__ == "__main__":
    main()
