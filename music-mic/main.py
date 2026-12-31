"""Music through my mic: mixes the person's voice with TuneLink's music, and plays both into a virtual
audio cable. The game uses the other end of the cable as its microphone.

It never touches the game: no reading of its memory, no pressing of its keys, nothing drawn over it.
TuneLink starts this file as a program of its own. How the two talk is in TuneLink's plugins/host.py.
"""

from __future__ import annotations

import array
import sys
import threading
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QCoreApplication, Qt, Signal

sys.path.append(str(Path(__file__).resolve().parent))  # TuneLink starts Python without it

from mic_path import (
    BLOCK,
    RATE,
    TEST_SECONDS,
    VOICE_WAITS,
    MicPlugin,
    Stream,
    percent,
    run,
    tell,
)

MUSIC_WAITS = 150, 40, 1000  # like VOICE_WAITS
QUIET = 330  # about -40 dB: louder than that counts as talking
HOLD_BLOCKS = 45  # the music stays low for so long after a word
TAIL_BLOCKS = 20  # the voice stays on for so long after the talk button, for the end of a word
# What the person can hold to talk, with Windows' number for it.
TALK = {
    "": ("None. My voice is always on", 0),
    "mouse4": ("Mouse side button, back", 0x05),
    "mouse5": ("Mouse side button, forward", 0x06),
    "mouse3": ("Mouse wheel button", 0x04),
    **{c.lower(): (f"{c} key", ord(c)) for c in "BCGHJKNTVXYZ"},
    "alt": ("Left Alt", 0xA4),
    "ctrl": ("Left Ctrl", 0xA2),
}
KEYS = {
    "": ("Off", 0, 0),
    "ctrl+alt+m": ("Ctrl + Alt + M", 0x0003, 0x4D),
    "ctrl+alt+p": ("Ctrl + Alt + P", 0x0003, 0x50),
    "ctrl+shift+f9": ("Ctrl + Shift + F9", 0x0006, 0x78),
    "ctrl+shift+f10": ("Ctrl + Shift + F10", 0x0006, 0x79),
}


class Mixer:
    def __init__(self) -> None:
        self.voice, self.music = Stream(*VOICE_WAITS), Stream(*MUSIC_WAITS)
        self.music_on = False
        self.voice_on = True
        self.lower = True  # the music, while the person talks
        self.held: bool | None = (
            None  # the talk button. None: there is none, the voice is always on
        )
        self.loudness = 0.3
        self.voice_peak = self.peak = 0  # since somebody last looked
        self._gain = 0.0
        self._talked = 0
        self._tail = 0
        self._open = False

    def _gate(self, voice: array.array | None) -> array.array | None:
        """With a talk button, the voice only while it is held. It fades, or it would click."""
        self._tail = TAIL_BLOCKS if self.held else max(0, self._tail - 1)
        was, self._open = self._open, self.held is None or self._tail > 0
        if voice is None or was == self._open:
            return voice if self._open else None
        rising = [(i + 1) / BLOCK for i in range(BLOCK)]
        return array.array(
            "h", [int(v * (g if self._open else 1 - g)) for v, g in zip(voice, rising)]
        )

    def block(self) -> array.array:
        """The next 10 ms. It never waits: without voice or music there is silence."""
        voice, music = self._gate(self.voice.take()), self.music.take()
        loudest = max(max(voice), -min(voice)) if voice else 0
        self.voice_peak = max(self.voice_peak, loudest)
        if not self.voice_on and self.held is None:
            voice, loudest = None, 0
        self._talked = HOLD_BLOCKS if loudest > QUIET else max(0, self._talked - 1)
        wanted = self.loudness if self.music_on else 0.0
        if self._tail if self.held is not None else self.lower and self._talked:
            wanted *= 0.3
        # Quickly down, slowly up, and never in one jump, which would crackle.
        start = self._gain
        self._gain += max(-0.04, min(0.012, wanted - start))
        if music is None or (start == 0 and self._gain == 0):
            mixed = voice or array.array("h", bytes(2 * BLOCK))
        else:
            step = (self._gain - start) / BLOCK
            base = voice or [0] * BLOCK
            mixed = array.array(
                "h",
                [
                    max(-32768, min(32767, int(v + m * (start + step * i))))
                    for i, (v, m) in enumerate(zip(base, music))
                ],
            )
        self.peak = max(self.peak, max(mixed), -min(mixed))
        return mixed


def loudness(value: int) -> float:
    """Of a slider. Ears hear it in steps that get bigger."""
    return (value / 100) ** 2


class MusicMic(MicPlugin):
    ID, NAME, RANK = "music-mic", "Music through my mic", 10
    DEFAULTS: ClassVar[dict] = {
        "mic": "", "music": 55, "lower": True, "voice": True, "key": "", "talk": "",
        "asked": False,
    }  # fmt: skip

    pressed = Signal()  # the hotkey

    def __init__(self) -> None:
        self.mixer = Mixer()
        super().__init__(self.mixer.voice)
        self.test: array.array | None = None
        self.talk_key = 0
        self.key_thread = 0
        self.key_problem = ""
        self.pressed.connect(self.toggle_music, Qt.ConnectionType.QueuedConnection)

    def _take(self, m: dict) -> None:
        super()._take(m)
        if m["t"] == "hello":
            tell("sound", on=True)
            self.set_key()
            self.show_panel()

    def take_music(self, sound: array.array) -> None:
        self.mixer.music.add(sound)

    def press(self, id: str) -> None:
        if id == "test" and self.test is None and self.playback is None:
            self.test = array.array("h")
        elif id == "agree":
            self.settings["asked"] = True
            self.save()
        self.show_panel()

    def change(self, id: str, value) -> None:
        if id == "music_on":
            self.set_music(value)
            return
        super().change(id, value)
        if id == "key":
            self.set_key()
        if id in ("key", "talk"):
            self.show_panel()

    def use_settings(self) -> None:
        s = self.settings
        self.mixer.voice_on, self.mixer.lower = bool(s["voice"]), bool(s["lower"])
        self.mixer.loudness = loudness(int(s["music"]))
        self.talk_key = TALK.get(s["talk"], TALK[""])[1] if sys.platform == "win32" else 0

    def is_held(self) -> bool | None:
        """Asks Windows about this one button. Nothing is hooked, and no other key is looked at."""
        if not self.talk_key:
            return None
        import ctypes

        return bool(ctypes.windll.user32.GetAsyncKeyState(self.talk_key) & 0x8000)

    def next_block(self) -> array.array:
        self.mixer.held = self.is_held()
        block = self.mixer.block()
        if self.test is not None:
            self.test.extend(block)
            if len(self.test) >= TEST_SECONDS * RATE:
                recorded, self.test = self.test, None
                self.play(recorded, self.show_panel)
                self.show_panel()
        return block

    # --- the music for teammates --------------------------------------------------------

    def set_music(self, on: bool) -> None:
        self.mixer.music_on = on and bool(self.settings["asked"])
        self.show_panel()

    def toggle_music(self) -> None:
        self.set_music(not self.mixer.music_on)

    def set_key(self) -> None:
        """Windows tells only about this one key, so nothing else that is typed comes here."""
        self.key_problem = ""
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes

        user = ctypes.windll.user32
        if self.key_thread:
            user.PostThreadMessageW(self.key_thread, 0x0012, 0, 0)  # WM_QUIT
            self.key_thread = 0
        _, modifiers, key = KEYS.get(self.settings["key"], KEYS[""])
        if not key:
            return
        started, ok = threading.Event(), []

        def wait() -> None:
            message = wintypes.MSG()
            user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)  # makes the queue
            self.key_thread = ctypes.windll.kernel32.GetCurrentThreadId()
            no_repeat = 0x4000
            ok.append(user.RegisterHotKey(None, 1, modifiers | no_repeat, key))
            started.set()
            while ok[0] and user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == 0x0312:  # WM_HOTKEY
                    self.pressed.emit()
            user.UnregisterHotKey(None, 1)

        threading.Thread(target=wait, daemon=True).start()
        started.wait(2)
        if not (ok and ok[0]):
            self.key_thread = 0
            self.key_problem = "Another program already uses this hotkey. Choose another one."

    # --- what is shown ------------------------------------------------------------------

    def show_panel(self) -> None:
        s, items = self.settings, self.warnings()

        def add(kind: str, id: str, text: str, **more) -> None:
            items.append({"kind": kind, "id": id, "text": text, **more})

        if not s["asked"]:
            add("text", "rules", "Teammates will hear your music. Ask them first, and check the "
                "server's rules: some forbid it. Players can report you, and games can mute or "
                "ban for disruptive voice chat. No game maker has approved this plugin.")  # fmt: skip
            add("button", "agree", "I understand")
        add("switch", "music_on", "Teammates hear my music", value=self.mixer.music_on,
            enabled=bool(s["asked"]))  # fmt: skip
        add("slider", "music", "How loud the music is for them. Your own volume doesn't change it.",
            value=int(s["music"]))  # fmt: skip
        if sys.platform == "win32":
            add("choice", "talk", "Talk button. While you hold it, teammates hear you and the music "
                "gets quieter", value=s["talk"] if s["talk"] in TALK else "",
                options=[[k, v[0]] for k, v in TALK.items()])  # fmt: skip
        if self.talk_key:
            add("text", "talk-how", "Teammates hear your voice only while you hold it. Choose a button "
                "that does nothing else in the game, and set the game to open mic. If it does "
                "nothing while the game is in front, don't run the game as administrator. The plugin "
                "only asks Windows whether this one button is down and never touches the game, but "
                "no game maker has approved it.")  # fmt: skip
        else:
            add("switch", "lower", "Lower the music while I talk", value=bool(s["lower"]))
            add("switch", "voice", "Teammates hear my voice", value=bool(s["voice"]))
        items.append(self.mic_choice())
        add(
            "meter",
            "voice_level",
            "Your voice, while you hold the talk button" if self.talk_key else "Your voice",
            value=0,
        )
        add("meter", "level", "What teammates get", value=0)
        if sys.platform == "win32":
            add("choice", "key", "Hotkey that switches the music on and off",
                value=s["key"] if s["key"] in KEYS else "",
                options=[[k, v[0]] for k, v in KEYS.items()])  # fmt: skip
            if self.key_problem:
                add("warning", "key-problem", self.key_problem)
        busy = self.test is not None or self.playback is not None
        text = (
            "Recording, hold your talk button and say something…" if self.test is not None and self.talk_key
            else "Recording, say something…" if self.test is not None
            else "Playing it to you…" if busy
            else "Record 5 seconds and let me hear them"
        )  # fmt: skip
        add("button", "test", text, enabled=not busy)
        add("text", "how", "In the game, choose CABLE Output as the microphone. Warzone has that in "
            "its audio settings. Squad may use the one that Windows or Steam is set to. Set the "
            "voice chat to open mic, not push to talk, or the music is only heard while you hold the "
            "game's own key. This plugin has to stay on "
            "while the game uses the cable, or nobody hears you.")  # fmt: skip
        tell("panel", items=items)
        # Only with a cable does anybody hear it.
        heard = self.mixer.music_on and self.cable is not None
        tell("badge", text="Teammates can hear your music" if heard else "")

    def show_meters(self) -> None:
        tell("update", id="voice_level", value=percent(self.mixer.voice_peak))
        tell("update", id="level", value=percent(self.mixer.peak))
        self.mixer.voice_peak = self.mixer.peak = 0


if __name__ == "__main__":
    app = QCoreApplication(sys.argv)
    plugin = MusicMic()
    run(plugin)
    sys.exit(app.exec())
