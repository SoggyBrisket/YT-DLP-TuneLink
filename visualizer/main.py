"""Visualizer: pictures that move with the song, in place of its large cover in TuneLink.
TuneLink starts this file as a program of its own. How the two talk is in TuneLink's plugins/host.py.

For each song TuneLink gets the address of a video right away, but nothing is read or drawn before the
large cover is on the screen and asks for it. Music videos gives its video later, so that one wins.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import av
from PySide6.QtGui import QImage

sys.path.append(str(Path(__file__).resolve().parent))  # TuneLink starts Python without it

from film import Server
from looks import COLOURS, GROUNDS, HEIGHT, READY, SHAPES, WIDTH, Look, Painter
from sound import Ear, Song

RUN_UP = 12  # pictures that are heard before the first one after a jump
KEPT = 2  # the player may ask twice for the last ones
AGAIN = 0.3  # seconds
LEAVES = 1.0  # seconds that the player may take to go away by itself
CUSTOM = "custom"
FROM_COVER = "cover"
OWN = "own"
PAIRS = {  # colours for the ready-made looks
    OWN: ("The look's own", None),
    FROM_COVER: ("From the song's cover", (FROM_COVER, FROM_COVER)),
    "sunset": ("Sunset", ("yellow", "pink")),
    "ocean": ("Ocean", ("cyan", "blue")),
    "neon": ("Neon", ("pink", "cyan")),
    "forest": ("Forest", ("green", "yellow")),
    "fire": ("Fire", ("red", "yellow")),
    "white": ("White", ("white", "white")),
}
QUALITIES = {  # with the height and the pictures a second
    "light": ("Light on the PC", (540, 30)),
    "sharp": ("Sharper, for full screen", (720, 30)),
    "smooth": ("Sharper and smoother, the most work for the PC", (720, 60)),
}
DEFAULTS = {
    "look": "bars", "colours": OWN, "quality": "light", "always": False,
    "shape": "bars", "first": "pink", "second": "cyan", "ground": "tint",
    "count": 40, "strength": 50, "calm": 50, "mirror": True, "glow": True,
}  # fmt: skip
CHOICES = {
    "look": {**{k: v[0] for k, v in READY.items()}, CUSTOM: "Custom, make your own"},
    "colours": {k: v[0] for k, v in PAIRS.items()},
    "quality": {k: v[0] for k, v in QUALITIES.items()},
    "shape": SHAPES,
    "first": {**{k: v[0] for k, v in COLOURS.items()}, FROM_COVER: "From the song's cover"},
    "second": {**{k: v[0] for k, v in COLOURS.items()}, FROM_COVER: "From the song's cover"},
    "ground": GROUNDS,
}
IDLE = "Open a song's large cover in TuneLink, and the visualizer is there."


def tell(t: str, **fields) -> None:
    try:
        sys.stdout.write(json.dumps({"t": t, **fields}) + "\n")
        sys.stdout.flush()
    except OSError:
        os._exit(0)  # TuneLink is gone


def later(seconds: float, do: Callable[[], None]) -> None:
    timer = threading.Timer(seconds, do)
    timer.daemon = True
    timer.start()


def checked(saved: dict) -> dict:
    """The saved settings, with the usual ones for what is missing or makes no sense."""
    out = dict(DEFAULTS)
    for k, usual in DEFAULTS.items():
        v = saved.get(k)
        if type(v) is type(usual) and (k not in CHOICES or v in CHOICES[k]):
            out[k] = max(0, min(100, v)) if type(v) is int else v
    return out


def look_of(s: dict) -> Look:
    if s["look"] != CUSTOM:
        look, pair = READY[s["look"]][1], PAIRS[s["colours"]][1]
        return replace(look, first=pair[0], second=pair[1]) if pair else look
    return Look(
        s["shape"], s["first"], s["second"], s["ground"], count=8 + round(s["count"] * 0.88),
        strength=s["strength"] / 100, calm=s["calm"] / 100, mirror=s["mirror"], glow=s["glow"],
    )  # fmt: skip


def cover_in(file: str) -> QImage | None:
    """The cover that TuneLink saved in the song's file, if it did."""
    try:
        with av.open(file) as source:
            for s in source.streams.video:
                for packet in source.demux(s):
                    image = QImage.fromData(bytes(packet))
                    if not image.isNull():
                        side = min(image.width(), image.height())
                        x, y = (image.width() - side) // 2, (image.height() - side) // 2
                        return image.copy(x, y, side, side)
                    break
    except (av.FFmpegError, OSError, ValueError):
        pass
    return None


class SongFilm:
    def __init__(self, plugin: Visualizer, url: str, file: str) -> None:
        self._plugin, self._url = plugin, url
        self._sound = Song(file)
        high, self.fps = QUALITIES[plugin.settings["quality"]][1]
        self.size = high * WIDTH // HEIGHT, high
        self.frames = max(1, int(self._sound.seconds * self.fps) + self.fps)  # and a second more
        self._ear = Ear(self._sound, self.fps)
        self._painter = Painter(cover_in(file), self.size, self.fps)
        self._next = 0
        self._kept: dict[int, bytes] = {}
        self._lock = threading.Lock()

    def picture(self, n: int) -> bytes:
        self._plugin.wait_until_seen(self._url)
        with self._lock:
            if n in self._kept:
                return self._kept[n]
            look = look_of(self._plugin.settings)
            if not self._next <= n <= self._next + RUN_UP:
                self._next = max(0, n - RUN_UP)
            while self._next < n:
                self._ear.hear(self._next, look.count, look.strength, look.calm)
                self._next += 1
            image = self._painter.draw(look, self._ear, n)
            self._next = n + 1
            data = image.constBits().tobytes()
            self._kept[n] = data
            while len(self._kept) > KEPT:
                del self._kept[next(iter(self._kept))]
            return data


class Visualizer:
    def __init__(self) -> None:
        self.settings = dict(DEFAULTS)
        self.song: dict = {"id": ""}
        self.trouble = ""
        self._cover: dict | None = None  # what TuneLink was told to show
        self._asleep = False  # while TuneLink is minimized
        self._changed = threading.Condition(threading.RLock())
        self.server = Server(self._dropped)

    # --- what TuneLink says -------------------------------------------------------------

    def take(self, m: dict) -> None:
        t, id = m["t"], m.get("id")
        with self._changed:
            if t == "hello":
                self.settings = checked(m["settings"])
                self.show_panel()
            elif t == "song":
                self.take_song(m)
            elif t == "set" and id in DEFAULTS:
                self.change(id, m["value"])

    def take_song(self, song: dict) -> None:
        was, self.song = self.song, song
        if song["id"] != was["id"]:
            self._cover = None
            if song["id"]:
                self._give(song["id"])
            else:
                self.server.clear()
            if self.trouble:
                self.trouble = ""
                self.show_panel()
        elif song.get("large") and not was.get("large"):
            if self._asleep:
                self._give(song["id"])
            self._insist()
        elif was.get("large") and not song.get("large"):
            later(LEAVES, self._rest)
        self._changed.notify_all()

    def _give(self, id: str) -> None:
        self._asleep = False
        url = self.server.show(self._film)
        self._cover = {"song": id, "url": url, "shifts": [[0, 0]]}
        tell("cover", **self._cover)

    def _rest(self) -> None:
        """On another page the player goes away. If it is still there, TuneLink was minimized. A player
        that had to wait for long would be at the wrong place for a while, so it gets a new start."""
        with self._changed:
            if self._cover and not self.song.get("large") and self.server.is_watched:
                self._asleep, self._cover = True, None
                self.server.clear()
                self._changed.notify_all()

    def change(self, id: str, value) -> None:
        if value == self.settings[id] or checked({id: value})[id] != value:
            return
        self.settings[id] = value
        tell("save", settings=self.settings)
        if id in ("look", "shape"):
            self.show_panel()
        elif id == "always":
            self._insist()

    # --- the pictures -------------------------------------------------------------------

    def _wait(self, url: str, ready: Callable[[], object]) -> None:
        """For the song that is shown at this address."""
        gone = lambda: self._cover is None or self._cover["url"] != url
        self._changed.wait_for(lambda: gone() or ready())
        if gone():
            raise OSError("something else is shown")

    def _film(self, url: str) -> SongFilm | None:
        """Waits for the song to be here as a whole, which takes a moment for a new one."""
        with self._changed:
            self._wait(url, lambda: self.song.get("file"))
            file = self.song["file"]
        try:
            return SongFilm(self, url, file)
        except Exception as e:  # noqa: BLE001 - PyAV has errors of its own for what is damaged
            print(f"no pictures: {type(e).__name__}", file=sys.stderr, flush=True)
            with self._changed:
                if self._cover and self._cover["url"] == url:
                    self.trouble = "This song's file couldn't be read, so its cover stays."
                    self.show_panel()
            return None

    def wait_until_seen(self, url: str) -> None:
        """Nothing is drawn while TuneLink is minimized."""
        with self._changed:
            self._wait(url, lambda: self.song.get("large"))

    def _dropped(self) -> None:
        """The player went away: to another page, or because Music videos took the place."""
        later(AGAIN, self._insist)

    def _insist(self) -> None:
        with self._changed:
            if self.settings["always"] and self._cover and self.song.get("large"):
                tell("cover", **self._cover)

    # --- the page -----------------------------------------------------------------------

    def show_panel(self) -> None:
        s, items = self.settings, []

        def add(kind: str, id: str, text: str, **more) -> None:
            value = {"value": s[id]} if id in s else {}
            if kind == "choice":
                more["options"] = [[k, v] for k, v in CHOICES[id].items()]
            items.append({"kind": kind, "id": id, "text": text, **value, **more})

        add("text", "state", self.trouble or IDLE)
        add("choice", "look", "Look")
        if s["look"] != CUSTOM:
            add("choice", "colours", "Colors")
        else:
            names = {"wave": None, "stars": None, "circle": "Rays"}
            count = names.get(s["shape"], "Bars")
            add("choice", "shape", "Shape")
            add("choice", "first", "Color of the low notes" if count else "First color")
            add("choice", "second", "Color of the high notes" if count else "Second color")
            add("choice", "ground", "Background")
            if count:
                add("slider", "count", f"{count}, from few to many")
            add("slider", "strength", "How strongly it reacts")
            add("slider", "calm", "How calmly it moves")
            if count:
                add("switch", "mirror", "Both halves alike")
            add("switch", "glow", "Glow")
        add("choice", "quality", "Quality")
        add("switch", "always", "Show it even when Music videos has a video")
        tell("panel", items=items)


def step_back() -> None:
    """Games and TuneLink itself go first when the processor is busy."""
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()), 0x4000)  # below normal
    else:
        os.nice(5)


def main() -> None:
    """Messages from TuneLink. When they end, so does this program, whatever it is doing."""
    step_back()
    plugin, source = Visualizer(), sys.stdin.buffer
    while len(start := source.read(5)) == 5:
        raw = source.read(struct.unpack("<I", start[1:])[0])
        if start[:1] == b"J":
            plugin.take(json.loads(raw))
    os._exit(0)


if __name__ == "__main__":
    main()
