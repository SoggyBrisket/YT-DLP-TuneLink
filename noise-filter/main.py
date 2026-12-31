"""Background noise filter: takes the noise out of the person's microphone with RNNoise, which runs on
this PC. The game uses the virtual cable as its microphone.

Alone it opens the microphone and the cable. Together with another plugin that does, such as Music
through my mic, it cleans the voice for that one, before the music is added. See mic_path.py.
"""

from __future__ import annotations

import array
import ctypes
import json
import sys
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QCoreApplication

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE))  # TuneLink starts Python without it

from mic_path import BLOCK, RATE, TEST_SECONDS, MicPlugin, percent, run, tell

DELAY = 2 * BLOCK  # of RNNoise
Frame = ctypes.c_float * BLOCK


def library() -> ctypes.CDLL:
    lib = ctypes.CDLL(str(HERE / ("rnnoise.dll" if sys.platform == "win32" else "librnnoise.so")))
    lib.rnnoise_create.argtypes, lib.rnnoise_create.restype = [ctypes.c_void_p], ctypes.c_void_p
    lib.rnnoise_process_frame.argtypes = [ctypes.c_void_p, Frame, Frame]
    lib.rnnoise_process_frame.restype = ctypes.c_float
    if lib.rnnoise_get_frame_size() != BLOCK:
        raise OSError("another RNNoise")
    return lib


class Cleaner:
    """Takes sound in any length, and gives it back 20 to 30 ms later."""

    def __init__(self, lib: ctypes.CDLL):
        self._lib, self._state = lib, lib.rnnoise_create(None)
        self._rest = array.array("h")
        self._before = array.array(
            "h", bytes(2 * DELAY)
        )  # as it came, just as late as the clean one
        self.share = self._share = 1.0  # how much of the noise goes

    def clean(self, sound: array.array) -> array.array:
        self._rest.extend(sound)
        done = array.array("h")
        while len(self._rest) >= BLOCK:
            block = self._rest[:BLOCK]
            del self._rest[:BLOCK]
            self._before.extend(block)
            before = self._before[:BLOCK]
            del self._before[:BLOCK]
            out = Frame()
            self._lib.rnnoise_process_frame(self._state, out, Frame(*block))
            # A change comes in over the whole block, since a jump would crackle.
            start, step = self._share, (self.share - self._share) / BLOCK
            self._share = self.share
            done.extend(
                [
                    max(-32768, min(32767, int(b + (c - b) * (start + step * i))))
                    for i, (b, c) in enumerate(zip(before, out))
                ]
            )
        return done


class NoiseFilter(MicPlugin):
    ID, NAME = "noise-filter", "Background noise filter"
    DEFAULTS: ClassVar[dict] = {"mic": "", "on": True, "strength": 95}

    def __init__(self) -> None:
        super().__init__()
        self.cleaner = Cleaner(library())
        self.peaks = [0, 0]  # before and after
        self.test: tuple[array.array, array.array] | None = None

    def use_settings(self) -> None:
        s = self.settings
        self.cleaner.share = int(s["strength"]) / 100 if s["on"] else 0.0

    def filter(self, sound: array.array) -> array.array:
        cleaned = self.cleaner.clean(sound)
        for i, part in enumerate((sound, cleaned)):
            if part:
                self.peaks[i] = max(self.peaks[i], max(part), -min(part))
            if self.test:
                self.test[i].extend(part)
        if self.test and len(self.test[1]) >= TEST_SECONDS * RATE:
            before, after = self.test
            self.test = None
            pause = array.array("h", bytes(RATE))  # half a second
            self.play(before + pause + after, self.show_panel)
            self.show_panel()
        return cleaned

    def press(self, id: str) -> None:
        if id == "test" and self.test is None and self.playback is None:
            self.test = array.array("h"), array.array("h")
            self.show_panel()

    def old_music_plugin(self) -> bool:
        """1.0 doesn't know how to share the microphone."""
        try:
            text = (HERE.parent / "music-mic" / "plugin.json").read_text("utf-8")
            return json.loads(text)["version"].startswith("1.0.")
        except (OSError, ValueError, KeyError):
            return False

    def show_panel(self) -> None:
        s, items = self.settings, self.warnings()

        def add(kind: str, id: str, text: str, **more) -> None:
            items.append({"kind": kind, "id": id, "text": text, **more})

        if self.old_music_plugin():
            add("warning", "old", "Update Music through my mic, on this page. With its old version, "
                "teammates hear your voice twice when both plugins are on.")  # fmt: skip
        add("switch", "on", "Take out background noise", value=bool(s["on"]))
        add("slider", "strength", "How much of it goes", value=int(s["strength"]))
        if self.home:
            add("text", "together", f"Works together with {self.home_name or 'another plugin'}: it "
                "cleans your voice before the music is added. The microphone is chosen there.")  # fmt: skip
        else:
            items.append(self.mic_choice())
        add("meter", "before", "Your microphone", value=0)
        add("meter", "after", "What is left of it", value=0)
        busy = self.test is not None or self.playback is not None
        text = (
            "Recording, say something…" if self.test is not None
            else "Playing it: first without the filter, then with it" if busy
            else "Record 5 seconds and let me hear the difference"
        )  # fmt: skip
        add("button", "test", text, enabled=not busy)
        add("text", "how", "In the game, choose CABLE Output as the microphone. This plugin or another "
            "one that uses the cable has to stay on, or nobody hears you. Switch off a noise filter "
            "in the game or in Windows, because two at once make a voice sound thin.")  # fmt: skip
        tell("panel", items=items)

    def show_meters(self) -> None:
        for id, peak in zip(("before", "after"), self.peaks):
            tell("update", id=id, value=percent(peak))
        self.peaks = [0, 0]


if __name__ == "__main__":
    app = QCoreApplication(sys.argv)
    plugin = NoiseFilter()
    run(plugin)
    sys.exit(app.exec())
