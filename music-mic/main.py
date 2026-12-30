"""Music through my mic: mixes the person's voice with TuneLink's music, and plays both into a virtual
audio cable. The game uses the other end of the cable as its microphone.

It never touches the game: no reading of its memory, no pressing of its keys, nothing drawn over it.
TuneLink starts this file as a program of its own. How the two talk is in TuneLink's plugins/host.py.
"""

from __future__ import annotations

import array
import json
import math
import os
import struct
import sys
import threading
import time
from collections import deque

RATE = 48_000
BLOCK = RATE // 100  # samples in 10 ms
# In ms: how much to gather before starting, how much to keep in hand, and the most to hold.
VOICE_WAITS = 15, 6, 200
MUSIC_WAITS = 150, 40, 1000
CABLE_IN, CABLE_OUT = "CABLE Input", "CABLE Output"
TEST_SECONDS = 5
# Qt has these states twice, and the two don't compare as equal. Their names do.
FINE, STOPPED = "NoError", "StoppedState"
QUIET = 330  # about -40 dB: louder than that counts as talking
HOLD_BLOCKS = 45  # the music stays low for so long after a word
KEYS = {
    "": ("Off", 0, 0),
    "ctrl+alt+m": ("Ctrl + Alt + M", 0x0003, 0x4D),
    "ctrl+alt+p": ("Ctrl + Alt + P", 0x0003, 0x50),
    "ctrl+shift+f9": ("Ctrl + Shift + F9", 0x0006, 0x78),
    "ctrl+shift+f10": ("Ctrl + Shift + F10", 0x0006, 0x79),
}


def samples(raw: bytes) -> array.array:
    made = array.array("h")
    made.frombytes(raw[: len(raw) // 2 * 2])
    return made


def to_mono(raw: bytes, channels: int, floats: bool) -> array.array:
    if not floats and channels == 1:
        return samples(raw)
    sound = array.array("f" if floats else "h")
    whole = channels * sound.itemsize
    sound.frombytes(raw[: len(raw) // whole * whole])
    scale = (32767 if floats else 1) / channels
    parts = zip(*(sound[c::channels] for c in range(channels)))
    return array.array("h", [max(-32768, min(32767, int(sum(p) * scale))) for p in parts])


class Stream:
    """Sound that comes in at one clock, often in lumps, and leaves at another. What is always left
    over is only delay, so it is kept near `spare`: a few samples at a time, which nobody hears, or
    in one cut if it is a lot."""

    def __init__(self, first_ms: int, spare_ms: int, most_ms: int):
        ms = RATE // 1000
        self._first, self._spare, self._most = first_ms * ms, spare_ms * ms, most_ms * ms
        self._held = array.array("h")
        self.clear()

    def clear(self) -> None:
        del self._held[:]
        self._ready = False
        self._start_window()
        self._fix = 0  # samples still to drop, or to repeat if below 0

    def _start_window(self) -> None:
        self._blocks, self._least = 0, self._most

    def add(self, sound: array.array) -> None:
        self._held.extend(sound)
        if len(self._held) > self._most:
            del self._held[: len(self._held) - self._first - BLOCK]

    def _check(self) -> None:
        """After each block: how much was left at the lowest point of the last half second?"""
        self._blocks += 1
        self._least = min(self._least, len(self._held))
        if self._blocks < 50:
            return
        extra = self._least - self._spare
        if extra > self._spare + BLOCK:
            del self._held[:extra]
            self._fix = 0
        else:
            self._fix = max(-49, min(49, extra)) if abs(extra) > 2 * RATE // 1000 else 0
        self._start_window()

    def take(self) -> array.array | None:
        """One block, or None if there isn't enough yet."""
        held = self._held
        if not self._ready:
            if len(held) < self._first + BLOCK:
                return None
            self._ready = True
            self._start_window()
        step = (self._fix > 0) - (self._fix < 0)
        n = BLOCK + step
        if len(held) < n:
            rest = held[:]
            self.clear()
            rest.extend([0] * (BLOCK - len(rest)))
            return rest[:BLOCK]
        block = held[:n]
        del held[:n]
        self._fix -= step
        if step > 0:
            block.pop()
        elif step < 0:
            block.append(block[-1])
        self._check()
        return block


class Mixer:
    def __init__(self) -> None:
        self.voice, self.music = Stream(*VOICE_WAITS), Stream(*MUSIC_WAITS)
        self.music_on = False
        self.voice_on = True
        self.lower = True  # the music, while the person talks
        self.loudness = 0.3
        self.voice_peak = self.peak = 0  # since somebody last looked
        self._gain = 0.0
        self._talked = 0

    def block(self) -> array.array:
        """The next 10 ms. It never waits: without voice or music there is silence."""
        voice, music = self.voice.take(), self.music.take()
        loudest = max(max(voice), -min(voice)) if voice else 0
        self.voice_peak = max(self.voice_peak, loudest)
        if not self.voice_on:
            voice, loudest = None, 0
        self._talked = HOLD_BLOCKS if loudest > QUIET else max(0, self._talked - 1)
        wanted = self.loudness if self.music_on else 0.0
        if self.lower and self._talked:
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


def percent(peak: int) -> int:
    """How far a level meter goes: 0 at -60 dB and 100 at the loudest."""
    return max(0, min(100, round(100 + 20 * math.log10(max(1, peak) / 32768) * 100 / 60)))


def loudness(value: int) -> float:
    """Of a slider. Ears hear it in steps that get bigger."""
    return (value / 100) ** 2


def tell(t: str, **fields) -> None:
    try:
        sys.stdout.write(json.dumps({"t": t, **fields}) + "\n")
        sys.stdout.flush()
    except OSError:
        os._exit(0)  # TuneLink is gone


def listen(give) -> None:
    """Messages from TuneLink. When they end, so does this program, whatever it is doing."""
    source = sys.stdin.buffer
    while True:
        head = source.read(5)
        if len(head) < 5:
            os._exit(0)
        kind, size = head[:1], struct.unpack("<I", head[1:])[0]
        raw = source.read(size)
        if len(raw) < size:
            os._exit(0)
        give(kind, raw)


def main() -> None:
    from PySide6.QtCore import QBuffer, QByteArray, QCoreApplication, QObject, Qt, QTimer, Signal
    from PySide6.QtMultimedia import (
        QAudioDevice,
        QAudioFormat,
        QAudioSink,
        QAudioSource,
        QMediaDevices,
    )

    sample = QAudioFormat.SampleFormat

    def convert(mono: array.array, form: QAudioFormat) -> bytes:
        channels = form.channelCount()
        if form.sampleFormat() is sample.Float:
            made = array.array("f", [s / 32768 for s in mono])
        else:
            made = mono
        if channels > 1:
            wide = array.array(made.typecode, bytes(len(made) * channels * made.itemsize))
            for c in range(min(channels, 2)):  # the front ones
                wide[c::channels] = made
            made = wide
        return made.tobytes()

    def fitting(device: QAudioDevice) -> QAudioFormat | None:
        """48 kHz, in the first shape that the device takes."""
        form = QAudioFormat()
        form.setSampleRate(RATE)
        own = device.preferredFormat()
        for channels in (2, 1, own.channelCount()):
            for kind in (sample.Int16, sample.Float):
                form.setChannelCount(channels)
                form.setSampleFormat(kind)
                if device.isFormatSupported(form):
                    return form
        return None

    class Mic(QObject):
        heard = Signal(object)
        pressed = Signal()  # the hotkey

        def __init__(self) -> None:
            super().__init__()
            self.mixer = Mixer()
            self.settings: dict = {}
            self.devices = QMediaDevices(self)
            self.devices.audioInputsChanged.connect(self.start)
            self.devices.audioOutputsChanged.connect(self.start)
            self.source = self.sink = self.voice_in = self.cable = None
            self.source_id = self.sink_id = None
            self.out_form = QAudioFormat()
            self.problems: dict[str, str] = {}  # of the microphone and the cable
            self.waiting = b""  # made, but the cable had no room yet
            self.test: array.array | None = None
            self.playback = None
            self.last = time.monotonic()
            self.owed = 0.0
            self.key_thread = 0
            self.key_problem = ""
            self.heard.connect(self.take, Qt.ConnectionType.QueuedConnection)
            self.pressed.connect(self.toggle_music, Qt.ConnectionType.QueuedConnection)
            self.sounds: deque[bytes] = deque()
            self.clock = QTimer(self, interval=5, timerType=Qt.TimerType.PreciseTimer)
            self.clock.timeout.connect(self.turn)
            self.meters = QTimer(self, interval=100)
            self.meters.timeout.connect(self.show_meters)
            self.shown = 0

        # --- what TuneLink says ---------------------------------------------------------

        def give(self, kind: bytes, raw: bytes) -> None:
            """On the reading thread."""
            if kind == b"S":
                self.sounds.append(raw)
            elif kind == b"J":
                self.heard.emit(json.loads(raw))

        def take(self, m: dict) -> None:
            if m["t"] == "hello":
                self.settings = {
                    "mic": "", "music": 55, "lower": True, "voice": True, "key": "", "asked": False,
                    **m["settings"],
                }  # fmt: skip
                self.use_settings()
                self.set_key()
                self.start()
                self.clock.start()
                self.meters.start()
            elif m["t"] == "set":
                self.change(m["id"], m["value"])
            elif m["t"] == "press":
                if m["id"] == "test":
                    self.start_test()
                elif m["id"] == "agree":
                    self.settings["asked"] = True
                    self.save()
                    self.show_panel()

        def change(self, id: str, value) -> None:
            if id == "music_on":
                self.set_music(value)
                return
            if id not in self.settings:
                return
            self.settings[id] = value
            self.use_settings()
            self.save()
            if id == "key":
                self.set_key()
                self.show_panel()
            elif id == "mic":
                self.start()
            elif id == "voice":
                self.show_panel()

        def save(self) -> None:
            tell("save", settings=self.settings)

        def use_settings(self) -> None:
            s = self.settings
            self.mixer.voice_on, self.mixer.lower = bool(s["voice"]), bool(s["lower"])
            self.mixer.loudness = loudness(int(s["music"]))

        # --- the devices ----------------------------------------------------------------

        def microphones(self) -> list[QAudioDevice]:
            return [d for d in QMediaDevices.audioInputs() if CABLE_OUT not in d.description()
                    and "VB-Audio" not in d.description()]  # fmt: skip

        def start(self) -> None:
            """Open the microphone and the cable that are there now, unless they are open."""
            if not self.settings:
                return
            mics = self.microphones()
            chosen = next((d for d in mics if self.key_of(d) == self.settings["mic"]), None)
            usual = QMediaDevices.defaultAudioInput()
            chosen = chosen or next((d for d in mics if d.id() == usual.id()), None)
            chosen = chosen or (mics[0] if mics else None)
            cable = next(
                (d for d in QMediaDevices.audioOutputs() if CABLE_IN in d.description()), None
            )
            if self.source is None or chosen is None or chosen.id() != self.source_id:
                self.open_mic(chosen)
            if self.sink is None or cable is None or cable.id() != self.sink_id:
                self.open_cable(cable)
            self.show_panel()

        @staticmethod
        def key_of(device: QAudioDevice) -> str:
            return bytes(device.id()).decode("utf-8", "replace")

        def close(self, part) -> None:
            if part is not None:
                part.stateChanged.disconnect()
                part.stop()
                part.deleteLater()

        def open_mic(self, device: QAudioDevice | None) -> None:
            self.close(self.source)
            self.source = self.voice_in = self.source_id = None
            self.mixer.voice.clear()
            self.problems.pop("mic", None)
            if device is None:
                self.problems["mic"] = "No microphone was found. Teammates only hear the music."
                return
            simple = QAudioFormat()
            simple.setSampleRate(RATE)
            simple.setChannelCount(1)
            simple.setSampleFormat(sample.Int16)
            for form in (simple, fitting(device)):
                if form is None:
                    continue
                source = QAudioSource(device, form, self)
                source.setBufferSize(form.bytesForDuration(40_000))
                self.voice_in = source.start()
                if self.voice_in is not None and source.error().name == FINE:
                    break
                source.deleteLater()
                self.voice_in = None
            if self.voice_in is None:
                self.problems["mic"] = (
                    "Your microphone can't be opened. Check that Windows lets apps use it, under"
                    " Settings, Privacy, Microphone."
                )
                return
            self.voice_form = form
            self.source, self.source_id = source, device.id()
            source.stateChanged.connect(self.state_changed)

        def open_cable(self, device: QAudioDevice | None) -> None:
            self.close(self.sink)
            self.sink = self.cable = self.sink_id = None
            self.waiting = b""
            self.problems.pop("cable", None)
            if device is None:
                self.problems["cable"] = (
                    "VB-CABLE isn't installed yet, so games can't hear this. You can already try the"
                    " test below."
                )
                return
            form = fitting(device)
            if form is None:
                self.problems["cable"] = "Set CABLE Input to 48000 Hz in Windows' sound settings."
                return
            sink = QAudioSink(device, form, self)
            sink.setBufferSize(form.bytesForDuration(40_000))
            self.cable = sink.start()
            if self.cable is None or sink.error().name != FINE:
                sink.deleteLater()
                self.cable = None
                self.problems["cable"] = (
                    "CABLE Input can't be opened. Close other apps that use it."
                )
                return
            self.sink, self.sink_id, self.out_form = sink, device.id(), form
            sink.stateChanged.connect(self.state_changed)

        def state_changed(self, state) -> None:
            """A device was unplugged, or Windows took it away."""
            if state.name != STOPPED:
                return
            for name in ("source", "sink"):
                part = getattr(self, name)
                if part is not None and part.state().name == STOPPED:
                    self.close(part)
                    setattr(self, name, None)
                    setattr(self, "voice_in" if name == "source" else "cable", None)
            QTimer.singleShot(1000, self.start)

        # --- sound ----------------------------------------------------------------------

        def turn(self) -> None:
            while self.sounds:
                self.mixer.music.add(samples(self.sounds.popleft()))
            if self.voice_in is not None and (raw := self.voice_in.readAll().data()):
                floats = self.voice_form.sampleFormat() is sample.Float
                self.mixer.voice.add(to_mono(raw, self.voice_form.channelCount(), floats))
            now = time.monotonic()
            if self.cable is not None:
                self.fill_cable()
            else:  # without a cable the test still works, by the clock
                self.owed = min(self.owed + (now - self.last) * RATE, RATE / 5)
                while self.owed >= BLOCK:
                    self.owed -= BLOCK
                    self.next_block()
            self.last = now

        def fill_cable(self) -> None:
            for _ in range(10):
                if not self.waiting:
                    room = self.sink.bytesFree() if self.sink else 0
                    if room < self.out_form.bytesForFrames(BLOCK):
                        return
                    self.waiting = convert(self.next_block(), self.out_form)
                n = self.cable.write(self.waiting)
                if n <= 0:
                    return
                self.waiting = self.waiting[n:]

        def next_block(self) -> array.array:
            block = self.mixer.block()
            if self.test is not None:
                self.test.extend(block)
                if len(self.test) >= TEST_SECONDS * RATE:
                    self.play_test()
            return block

        def start_test(self) -> None:
            if self.test is None and self.playback is None:
                self.test = array.array("h")
                self.show_panel()

        def play_test(self) -> None:
            """To the person's own headphones."""
            recorded, self.test = self.test, None
            device = QMediaDevices.defaultAudioOutput()
            if CABLE_IN in device.description():
                others = [
                    d for d in QMediaDevices.audioOutputs() if CABLE_IN not in d.description()
                ]
                device = others[0] if others else device
            form = fitting(device)
            if form is None:
                tell("say", text="The recording can't be played on your headphones.")
                self.show_panel()
                return
            data = QBuffer(self)
            data.setData(QByteArray(convert(recorded, form)))
            data.open(QBuffer.OpenModeFlag.ReadOnly)
            sink = QAudioSink(device, form, self)
            self.playback = sink, data
            sink.start(data)

            def over() -> None:
                sink.stop()
                sink.deleteLater()
                data.deleteLater()
                self.playback = None
                self.show_panel()

            QTimer.singleShot(TEST_SECONDS * 1000 + 700, over)
            self.show_panel()

        # --- the music for teammates ----------------------------------------------------

        def set_music(self, on: bool) -> None:
            if on and not self.settings["asked"]:
                on = False
            self.mixer.music_on = on
            self.show_panel()
            # Only with a cable does anybody hear it.
            self.badge()

        def badge(self) -> None:
            heard = self.mixer.music_on and self.cable is not None
            tell("badge", text="Teammates can hear your music" if heard else "")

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

        # --- what is shown --------------------------------------------------------------

        def show_panel(self) -> None:
            s, items = self.settings, []

            def add(kind: str, id: str, text: str, **more) -> None:
                items.append({"kind": kind, "id": id, "text": text, **more})

            for part, problem in self.problems.items():
                add("warning", f"{part}-problem", problem)
            if CABLE_IN in QMediaDevices.defaultAudioOutput().description():
                add("warning", "stolen", "Windows now plays all sound into the cable, so you hear "
                    "nothing and teammates hear everything. Open Windows' sound settings and choose "
                    "your headphones for output.")  # fmt: skip
            if not s["asked"]:
                add("text", "rules", "Teammates will hear your music. Ask them first, and check the "
                    "server's rules: some forbid it. Players can report you, and games can mute or "
                    "ban for disruptive voice chat. No game maker has approved this plugin.")  # fmt: skip
                add("button", "agree", "I understand")
            add("switch", "music_on", "Teammates hear my music", value=self.mixer.music_on,
                enabled=bool(s["asked"]))  # fmt: skip
            add("slider", "music", "How loud the music is for them. Your own volume doesn't change it.",
                value=int(s["music"]))  # fmt: skip
            add("switch", "lower", "Lower the music while I talk", value=bool(s["lower"]))
            add("switch", "voice", "Teammates hear my voice", value=bool(s["voice"]))
            mics = [[self.key_of(d), d.description()] for d in self.microphones()]
            now = bytes(self.source_id).decode("utf-8", "replace") if self.source_id else ""
            add("choice", "mic", "Your own microphone", value=now, options=mics)
            add("meter", "voice_level", "Your voice", value=0)
            add("meter", "level", "What teammates get", value=0)
            if sys.platform == "win32":
                add("choice", "key", "Hotkey that switches the music on and off",
                    value=s["key"] if s["key"] in KEYS else "",
                    options=[[k, v[0]] for k, v in KEYS.items()])  # fmt: skip
                if self.key_problem:
                    add("warning", "key-problem", self.key_problem)
            busy = self.test is not None or self.playback is not None
            text = (
                "Recording, say something…" if self.test is not None
                else "Playing it to you…" if busy
                else "Record 5 seconds and let me hear them"
            )  # fmt: skip
            add("button", "test", text, enabled=not busy)
            add("text", "how", "In the game, choose CABLE Output as the microphone. Warzone has that in "
                "its audio settings. Squad may use the one that Windows or Steam is set to. With push "
                "to talk, the music is only heard while you hold the key. This plugin has to stay on "
                "while the game uses the cable, or nobody hears you.")  # fmt: skip
            tell("panel", items=items)
            tell("sound", on=True)
            self.badge()

        def show_meters(self) -> None:
            tell("update", id="voice_level", value=percent(self.mixer.voice_peak))
            tell("update", id="level", value=percent(self.mixer.peak))
            self.mixer.voice_peak = self.mixer.peak = 0

    app = QCoreApplication(sys.argv)
    mic = Mic()
    threading.Thread(target=listen, args=(mic.give,), daemon=True).start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
