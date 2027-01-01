"""The microphone and the virtual cable, shared by all plugins that do something with the voice.

Each plugin that is on is a program of its own, but only one of them, the owner, opens the microphone and
the cable. The others join it over a local connection: the owner sends them the voice, 10 ms or so at a
time, and each sends it back as it should be. The last one's answer goes into the cable. So:

    microphone > filter > filter > (the owner adds the music) > cable

Whoever holds the lock file is the owner. A plugin with a higher RANK takes over from one with a lower
one, and when the owner ends, somebody else becomes it. A filter that doesn't answer in time is left out
until it has caught up, so it can't hold up the voice.

build.py puts this file into every plugin that uses it.
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import os
import struct
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QBuffer, QByteArray, QLockFile, QObject, Qt, QTimer, Signal
from PySide6.QtMultimedia import (
    QAudioDevice,
    QAudioFormat,
    QAudioSink,
    QAudioSource,
    QMediaDevices,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket

RATE = 48_000
BLOCK = RATE // 100  # samples in 10 ms
# In ms: how much to gather before starting, how much to keep in hand, and the most to hold.
VOICE_WAITS = 15, 6, 200
CABLE_IN, CABLE_OUT = "CABLE Input", "CABLE Output"
TEST_SECONDS = 5
LATE = RATE // 10  # a filter that is so far behind is left out
MAX_MESSAGE = 1_000_000
# Qt has these states twice, and the two don't compare as equal. Their names do.
FINE, STOPPED = "NoError", "StoppedState"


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


def percent(peak: int) -> int:
    """How far a level meter goes: 0 at -60 dB and 100 at the loudest."""
    return max(0, min(100, round(100 + 20 * math.log10(max(1, peak) / 32768) * 100 / 60)))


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


def key_of(device: QAudioDevice) -> str:
    return bytes(device.id()).decode("utf-8", "replace")


class Wire(QObject):
    """One end of a connection between two plugins: a letter, the length, and J for JSON or S for
    sound."""

    got_sound = Signal(object)
    told = Signal(object)
    gone = Signal()

    def __init__(self, socket: QLocalSocket, parent: QObject):
        super().__init__(parent)
        self._socket, self._in = socket, bytearray()
        socket.setParent(self)
        socket.readyRead.connect(self._read)
        socket.disconnected.connect(self.gone)
        self.rank, self.id = 0, ""  # of the other one
        self.behind, self.late = 0, False  # in samples, for the owner

    def _write(self, kind: bytes, raw: bytes) -> None:
        self._socket.write(kind + struct.pack("<I", len(raw)) + raw)
        self._socket.flush()

    def tell(self, **message) -> None:
        self._write(b"J", json.dumps(message).encode())

    def sound(self, sound: array.array) -> None:
        self._write(b"S", sound.tobytes())

    def _read(self) -> None:
        self._in += self._socket.readAll().data()
        while len(self._in) >= 5:
            size = struct.unpack("<I", self._in[1:5])[0]
            if size > MAX_MESSAGE:
                self.close()
                return
            if len(self._in) < 5 + size:
                return
            kind, raw = self._in[:1], bytes(self._in[5 : 5 + size])
            del self._in[: 5 + size]
            if kind == b"S":
                self.got_sound.emit(samples(raw))
            else:
                self.told.emit(json.loads(raw))

    def close(self) -> None:
        self._socket.abort()


class MicPlugin(QObject):
    """What a plugin with the microphone has in common with the others. It overrides what it needs."""

    ID, NAME, RANK = "", "", 0
    DEFAULTS: ClassVar[dict] = {"mic": ""}

    heard = Signal(object)

    def __init__(self, voice: Stream | None = None) -> None:
        super().__init__()
        self.settings: dict = {}
        self.voice = voice or Stream(*VOICE_WAITS)
        self.devices = QMediaDevices(self)
        self.devices.audioInputsChanged.connect(self.open_devices)
        self.devices.audioOutputsChanged.connect(self.open_devices)
        self.source = self.sink = self.voice_in = self.cable = None
        self.source_id = self.sink_id = None
        self.out_form = self.voice_form = QAudioFormat()
        self.problems: dict[str, str] = {}  # of the microphone and the cable
        self.waiting = b""  # made, but the cable had no room yet
        self.playback = None
        self.last = time.monotonic()
        self.owed = 0.0
        self.sounds: deque[bytes] = deque()
        self.heard.connect(self._take, Qt.ConnectionType.QueuedConnection)
        self.clock = QTimer(self, interval=5, timerType=Qt.TimerType.PreciseTimer)
        self.clock.timeout.connect(self._turn)
        self.meters = QTimer(self, interval=100)
        self.meters.timeout.connect(self.show_meters)

        # One owner for each person and folder of plugins.
        place = str(Path(__file__).resolve().parents[1]) + os.environ.get("USERNAME", "")
        name = "tunelink-mic-" + hashlib.sha256(place.encode()).hexdigest()[:16]
        self.lock = QLockFile(str(Path(tempfile.gettempdir()) / f"{name}.lock"))
        self.lock.setStaleLockTime(0)  # only when its program is gone
        self.name = name
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._joined)
        self.owner = False
        self.wires: list[Wire] = []  # of the owner: the filters, in their order
        self.home: Wire | None = None  # of the others: to the owner
        self.home_name = ""
        self.settling = QTimer(self, singleShot=True)
        self.settling.timeout.connect(self._settle)

    # --- for the plugin to fill in ------------------------------------------------------

    def filter(self, sound: array.array) -> array.array | None:
        """The voice as it should be, in any length. None: this plugin doesn't change it."""
        return None

    def next_block(self) -> array.array:
        """The next 10 ms for the cable. It never waits."""
        return self.voice.take() or array.array("h", bytes(2 * BLOCK))

    def take_music(self, sound: array.array) -> None:
        pass

    def use_settings(self) -> None:
        pass

    def change(self, id: str, value) -> None:
        if id in self.settings:
            self.settings[id] = value
            self.use_settings()
            self.save()
            if id == "mic":
                self.open_devices()

    def press(self, id: str) -> None:
        pass

    def show_panel(self) -> None:
        pass

    def show_meters(self) -> None:
        pass

    # --- what TuneLink says -------------------------------------------------------------

    def give(self, kind: bytes, raw: bytes) -> None:
        """On the reading thread."""
        if kind == b"S":
            self.sounds.append(raw)
        elif kind == b"J":
            self.heard.emit(json.loads(raw))

    def _take(self, m: dict) -> None:
        if m["t"] == "hello":
            self.settings = {**self.DEFAULTS, **m["settings"]}
            self.use_settings()
            self._settle()
            self.clock.start()
            self.meters.start()
            self.show_panel()
        elif m["t"] == "set":
            self.change(m["id"], m["value"])
        elif m["t"] == "press":
            self.press(m["id"])

    def save(self) -> None:
        tell("save", settings=self.settings)

    # --- who is the owner ---------------------------------------------------------------

    def _settle(self) -> None:
        if self.owner or self.home:
            return
        if self.lock.tryLock(0):
            QLocalServer.removeServer(self.name)  # what a killed one left behind
            if self.server.listen(self.name):
                self.owner = True
                self.open_devices()
                return
            self.lock.unlock()
        else:
            socket = QLocalSocket()
            socket.connectToServer(self.name)
            if socket.waitForConnected(200):
                self.home = Wire(socket, self)
                self.home.got_sound.connect(self._clean_for_owner)
                self.home.told.connect(self._owner_says)
                self.home.gone.connect(self._owner_gone)
                self.home.tell(t="join", id=self.ID, rank=self.RANK)
                return
        self.settling.start(100)

    def _owner_says(self, m: dict) -> None:
        if m.get("t") == "welcome":
            self.home_name = str(m.get("name", ""))
            self.show_panel()

    def _owner_gone(self) -> None:
        if self.home:
            self.home.deleteLater()
            self.home, self.home_name = None, ""
        # The one with the highest rank comes first.
        self.settling.start(20 if self.RANK else 400)

    def _clean_for_owner(self, sound: array.array) -> None:
        cleaned = self.filter(sound)
        if self.home:
            self.home.sound(sound if cleaned is None else cleaned)

    def _joined(self) -> None:
        while socket := self.server.nextPendingConnection():
            wire = Wire(socket, self)
            wire.told.connect(lambda m, w=wire: self._member_says(w, m))
            wire.got_sound.connect(lambda sound, w=wire: self._cleaned(w, sound))
            wire.gone.connect(lambda w=wire: self._member_gone(w))

    def _member_says(self, wire: Wire, m: dict) -> None:
        if m.get("t") != "join" or not self.owner:
            return
        wire.id, wire.rank = str(m.get("id", "")), int(m.get("rank", 0))
        if wire.rank > self.RANK:
            self._step_down()
            return
        self.wires = sorted([*self.wires, wire], key=lambda w: w.id)
        wire.tell(t="welcome", name=self.NAME)

    def _member_gone(self, wire: Wire) -> None:
        if wire in self.wires:
            self.wires.remove(wire)
        wire.deleteLater()

    def _step_down(self) -> None:
        self.owner = False
        self._open_mic(None)
        self._open_cable(None)
        self.problems.clear()
        self.lock.unlock()
        self.server.close()
        for wire in self.findChildren(Wire):
            wire.close()
        self.wires = []
        self.settling.start(400)
        self.show_panel()

    # --- the voice on its way -----------------------------------------------------------

    def _pass_on(self, sound: array.array, at: int = 0) -> None:
        """To the filter with this number, or to the end."""
        for wire in self.wires[at:]:
            if wire.behind < RATE:  # else it hangs: don't pile it up
                wire.behind += len(sound)
                wire.sound(sound)
            if wire.behind > LATE:
                wire.late = True
            if not wire.late:
                return
        self.voice.add(sound)

    def _cleaned(self, wire: Wire, sound: array.array) -> None:
        if wire not in self.wires:
            return
        wire.behind = max(0, wire.behind - len(sound))
        if not wire.late:
            self._pass_on(sound, self.wires.index(wire) + 1)
        elif wire.behind < 2 * BLOCK:
            wire.late = False

    def _turn(self) -> None:
        while self.sounds:
            self.take_music(samples(self.sounds.popleft()))
        now = time.monotonic()
        if self.owner:
            if self.voice_in is not None and (raw := self.voice_in.readAll().data()):
                floats = self.voice_form.sampleFormat() is sample.Float
                sound = to_mono(raw, self.voice_form.channelCount(), floats)
                cleaned = self.filter(sound)
                self._pass_on(sound if cleaned is None else cleaned)
            if self.cable is not None:
                self._fill_cable()
            else:  # without a cable the test still works, by the clock
                self.owed = min(self.owed + (now - self.last) * RATE, RATE / 5)
                while self.owed >= BLOCK:
                    self.owed -= BLOCK
                    self.next_block()
        self.last = now

    def _fill_cable(self) -> None:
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

    # --- the devices --------------------------------------------------------------------

    def microphones(self) -> list[QAudioDevice]:
        return [
            d
            for d in QMediaDevices.audioInputs()
            if CABLE_OUT not in d.description() and "VB-Audio" not in d.description()
        ]

    def open_devices(self) -> None:
        """Open the microphone and the cable that are there now, unless they are open."""
        if not self.owner:
            return
        mics = self.microphones()
        chosen = next((d for d in mics if key_of(d) == self.settings["mic"]), None)
        usual = QMediaDevices.defaultAudioInput()
        chosen = chosen or next((d for d in mics if d.id() == usual.id()), None)
        chosen = chosen or (mics[0] if mics else None)
        cable = next((d for d in QMediaDevices.audioOutputs() if CABLE_IN in d.description()), None)
        if self.source is None or chosen is None or chosen.id() != self.source_id:
            self._open_mic(chosen)
        if self.sink is None or cable is None or cable.id() != self.sink_id:
            self._open_cable(cable)
        self.show_panel()

    def _close(self, part) -> None:
        if part is not None:
            part.stateChanged.disconnect()
            part.stop()
            part.deleteLater()

    def _open_mic(self, device: QAudioDevice | None) -> None:
        self._close(self.source)
        self.source = self.voice_in = self.source_id = None
        self.voice.clear()
        self.problems.pop("mic", None)
        if device is None:
            self.problems["mic"] = "No microphone was found."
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
        source.stateChanged.connect(self._state_changed)

    def _open_cable(self, device: QAudioDevice | None) -> None:
        self._close(self.sink)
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
            self.problems["cable"] = "CABLE Input can't be opened. Close other apps that use it."
            return
        self.sink, self.sink_id, self.out_form = sink, device.id(), form
        sink.stateChanged.connect(self._state_changed)

    def _state_changed(self, state) -> None:
        """A device was unplugged, or Windows took it away."""
        if state.name != STOPPED:
            return
        for name in ("source", "sink"):
            part = getattr(self, name)
            if part is not None and part.state().name == STOPPED:
                self._close(part)
                setattr(self, name, None)
                setattr(self, "voice_in" if name == "source" else "cable", None)
        QTimer.singleShot(1000, self.open_devices)

    # --- a recording for the person's own headphones ------------------------------------

    def play(self, recorded: array.array, then) -> None:
        device = QMediaDevices.defaultAudioOutput()
        if CABLE_IN in device.description():
            others = [d for d in QMediaDevices.audioOutputs() if CABLE_IN not in d.description()]
            device = others[0] if others else device
        form = fitting(device)
        if form is None:
            tell("say", text="The recording can't be played on your headphones.")
            then()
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
            then()

        QTimer.singleShot(len(recorded) * 1000 // RATE + 700, over)

    # --- what every panel shows ---------------------------------------------------------

    def warnings(self) -> list[dict]:
        items = [
            {"kind": "warning", "id": f"{part}-problem", "text": problem}
            for part, problem in self.problems.items()
        ]
        if CABLE_IN in QMediaDevices.defaultAudioOutput().description():
            text = (
                "Windows now plays all sound into the cable, so you hear nothing and teammates hear"
                " everything. Open Windows' sound settings and choose your headphones for output."
            )
            items.append({"kind": "warning", "id": "stolen", "text": text})
        return items

    def mic_choice(self) -> dict:
        options = [[key_of(d), d.description()] for d in self.microphones()]
        now = bytes(self.source_id).decode("utf-8", "replace") if self.source_id else ""
        return {
            "kind": "choice", "id": "mic", "text": "Your own microphone", "value": now,
            "options": options,
        }  # fmt: skip


def run(plugin: MicPlugin) -> None:
    threading.Thread(target=listen, args=(plugin.give,), daemon=True).start()
