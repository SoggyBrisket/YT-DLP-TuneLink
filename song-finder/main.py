"""What song is this? Records a few seconds, makes a fingerprint on this PC with shazamio-core, and asks
Shazam which song it is. A found song opens in TuneLink's search.

It listens only after the person pressed the button, and sends nothing before they agreed once. The
recording stays in memory and is thrown away. Shazam's service has no official way in for programs like
this one, so it can stop answering at any time.
"""

from __future__ import annotations

import array
import asyncio
import io
import json
import math
import os
import re
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal
from PySide6.QtMultimedia import QAudioDevice, QAudioFormat, QAudioSource, QMediaDevices

sys.path.append(str(Path(__file__).resolve().parent))  # TuneLink starts Python without it

PC = "pc"  # in place of a microphone: what the PC plays
TRIES = 5, 11  # seconds of music for the first question and for the second
PAUSE = 5  # seconds between two presses that Shazam hears about
KEPT = 10
MAX_ANSWER = 1_000_000
REST = 180  # seconds without questions, after Shazam asked for a pause
OTHERS_PAUSE = 30  # seconds between two times that other plugins start it
# A wrong answer mostly says that the music is a bit too fast or too slow. So does a right one for a
# recording that really is, so then the second question has to give the same song.
MAX_SKEW = 1e-3
URL = (
    "https://amp.shazam.com/discovery/v5/en-US/GB/iphone/-/tag/{}/{}?sync=true&webv3=true"
    "&sampling=true&connected=&shazamapiversion=v3&sharehub=true&hubv5minorversion=v5.1"
    "&hidelb=true&video=v3"
)
HEADERS = {
    "X-Shazam-Platform": "IPHONE",
    "X-Shazam-AppVersion": "14.1.0",
    "Accept": "*/*",
    "Accept-Language": "en-US",
    "Content-Type": "application/json",
    # It answers nothing else.
    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 6.0.1; SM-G920F Build/MMB29K)",
}


class Trouble(Exception):
    """Its text is meant for the person."""


class Pause(Trouble):
    pass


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
        raw = source.read(struct.unpack("<I", head[1:])[0])
        if head[:1] == b"J":
            give(json.loads(raw))


def as_wav(pcm: bytes, rate: int, channels: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm[: len(pcm) // (2 * channels) * 2 * channels])
    return out.getvalue()


def fingerprint(wav: bytes) -> dict:
    from shazamio_core import Recognizer, SearchParams, SignatureError

    async def make():
        return await Recognizer().recognize_bytes(wav, SearchParams(12))

    try:
        made = asyncio.run(make()).signature
    except SignatureError:
        raise Trouble("There was nothing to recognise. Is the music loud enough?") from None
    return {"uri": made.uri, "samplems": made.samples}


def question(signature: dict) -> dict:
    """All that Shazam gets. It would also take a place and the real time zone, and gets neither."""
    return {
        "timezone": "Europe/London",
        "signature": signature,
        "timestamp": int(time.time() * 1000),
        "context": {},
        "geolocation": {},
    }


def ask(signature: dict) -> dict:
    url = URL.format(str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper())
    body = json.dumps(question(signature)).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, HEADERS), timeout=15) as r:
            return json.loads(r.read(MAX_ANSWER))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise Pause("Shazam wants a pause. Try again in a few minutes.") from None
        raise Trouble(f"Shazam refused the question (code {e.code}).") from None
    except OSError:
        raise Trouble("Shazam couldn't be reached.") from None
    except ValueError:
        raise Trouble("Shazam gave an answer that this plugin doesn't understand.") from None


def song(answer: object) -> tuple[dict | None, bool]:
    """Title and artist, or None if Shazam doesn't know it. And whether that is sure."""
    try:
        first = answer["matches"][0]
        sure = max(abs(first["timeskew"]), abs(first["frequencyskew"])) <= MAX_SKEW
        title, artist = answer["track"]["title"], answer["track"]["subtitle"]
    except (KeyError, IndexError, TypeError):
        return None, False
    if not isinstance(title, str) or not isinstance(artist, str) or not title.strip():
        return None, False
    return {"title": title[:150], "artist": artist[:150]}, sure


def key_of(device: QAudioDevice) -> str:
    return bytes(device.id()).decode("utf-8", "replace")


class Microphone:
    def __init__(self, device: QAudioDevice, parent: QObject):
        form = QAudioFormat()
        form.setSampleRate(48_000)
        form.setChannelCount(1)
        form.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(form):
            form = device.preferredFormat()
            form.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self.rate, self.channels, self.sound = form.sampleRate(), form.channelCount(), bytearray()
        self._source = QAudioSource(device, form, parent)
        self._stream = self._source.start()
        # Qt has these errors twice, and the two don't compare as equal. Their names do.
        if self._stream is None or self._source.error().name != "NoError":
            self._source.deleteLater()
            raise Trouble(
                "Your microphone can't be opened. Check that Windows lets apps use it, under"
                " Settings, Privacy, Microphone."
            )
        self._stream.readyRead.connect(self.read)

    def read(self) -> None:
        self.sound += self._stream.readAll().data()

    def stop(self) -> None:
        self._source.stop()
        self._source.deleteLater()


class PcSound:
    """What the PC plays, from Windows' loopback of the device for output."""

    def __init__(self) -> None:
        import pyaudiowpatch

        self.sound = bytearray()
        self._audio = pyaudiowpatch.PyAudio()
        try:
            device = self._audio.get_default_wasapi_loopback()
            self.rate = int(device["defaultSampleRate"])
            self.channels = int(device["maxInputChannels"])
            self._stream = self._audio.open(
                format=pyaudiowpatch.paInt16,
                channels=self.channels,
                rate=self.rate,
                input=True,
                input_device_index=device["index"],
                frames_per_buffer=self.rate // 10,
                stream_callback=lambda data, *_: (self._add(data), pyaudiowpatch.paContinue),
            )
        except (OSError, LookupError):
            self._audio.terminate()
            raise Trouble("The PC's own sound can't be recorded on this device.") from None

    def _add(self, data: bytes) -> None:
        self.sound += data

    def read(self) -> None:
        pass

    def stop(self) -> None:
        self._stream.stop_stream()
        self._stream.close()
        self._audio.terminate()


def can_hear_pc() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import pyaudiowpatch  # noqa: F401
    except ImportError:
        return False
    return True


class Finder(QObject):
    heard = Signal(object)
    answered = Signal(int, object, bool, str)  # which turn, the song or None, sure, what went wrong

    def __init__(self) -> None:
        super().__init__()
        self.settings: dict = {}
        self.recorder: Microphone | PcSound | None = None
        self.turn = 0  # counts the times that it listened
        self.waiting = 0  # questions without an answer yet
        self.asked = 0  # questions in this turn
        self.last = -math.inf
        self.status = ""
        self.guess: dict | None = None  # of the first question
        self.asker = ""  # another plugin that started it
        self.wanted = ""  # what that one wants it to listen to
        self.pc = can_hear_pc()
        self.heard.connect(self.take, Qt.ConnectionType.QueuedConnection)
        self.answered.connect(self.answer, Qt.ConnectionType.QueuedConnection)
        self.clock = QTimer(self, interval=100)
        self.clock.timeout.connect(self.tick)
        self.devices = QMediaDevices(self)
        self.devices.audioInputsChanged.connect(self.show_panel)

    # --- what TuneLink says -------------------------------------------------------------

    def take(self, m: dict) -> None:
        if m["t"] == "hello":
            self.settings = {"from": "", "agreed": False, "songs": [], **m["settings"]}
            self.show_panel()
        elif m["t"] == "set" and m["id"] == "from":
            self.settings["from"] = m["value"]
            tell("save", settings=self.settings)
        elif m["t"] == "press":
            self.press(m["id"])
        elif m["t"] == "asked":  # only comes if the person has allowed it for that plugin
            why = "busy" if self.recorder else "" if self.settings["agreed"] else "not agreed"
            if time.monotonic() - self.last < OTHERS_PAUSE:
                why = "too soon"
            if why:
                tell("answer", plugin=m["by"], data={"song": None, "why": why})
                return
            self.asker = m["by"]
            data = m.get("data")  # "pc": it plays something on this PC that it wants named
            self.wanted = PC if isinstance(data, dict) and data.get("from") == PC else ""
            self.start(f"Listening, because {m['name']} asked…")

    def press(self, id: str) -> None:
        if id == "agree":
            self.settings["agreed"] = True
            tell("save", settings=self.settings)
            self.show_panel()
        elif id == "listen":
            self.start()
        elif id == "stop":
            self.end("")
        elif id.startswith("song-"):
            number = int(id.removeprefix("song-"))
            if number < len(self.settings["songs"]):
                found = self.settings["songs"][number]
                title = re.sub(
                    r"\s*[(\[](feat|ft|with)\b.*?[)\]]", "", found["title"], flags=re.IGNORECASE
                )
                tell("search", text=f"{found['artist']} {title}")

    # --- listening ----------------------------------------------------------------------

    def source(self) -> str:
        """What is chosen, if it is still there."""
        there = [key_of(d) for d in QMediaDevices.audioInputs()]
        chosen = self.settings["from"]
        if chosen in there or (chosen == PC and self.pc):
            return chosen
        usual = key_of(QMediaDevices.defaultAudioInput())
        return usual if usual in there else PC if self.pc else ""

    def start(self, status: str = "Listening…") -> None:
        if self.recorder or not self.settings["agreed"]:
            return
        if time.monotonic() - self.last < PAUSE:
            self.end("One moment, then press again.")
            return
        chosen = PC if self.wanted == PC and self.pc else self.source()
        try:
            if chosen == PC:
                self.recorder = PcSound()
            else:
                mics = QMediaDevices.audioInputs()
                device = next((d for d in mics if key_of(d) == chosen), None)
                if device is None:
                    raise Trouble("No microphone was found.")
                self.recorder = Microphone(device, self)
        except Trouble as e:
            self.end(str(e))
            return
        self.turn += 1
        self.asked, self.waiting, self.guess = 0, 0, None
        self.began = time.monotonic()
        self.status = status
        self.clock.start()
        self.show_panel()

    def tick(self) -> None:
        r = self.recorder
        if r is None:
            return
        r.read()
        seconds = len(r.sound) / (2 * r.channels * r.rate)
        if self.asked < len(TRIES) and seconds >= TRIES[self.asked]:
            self.asked += 1
            self.waiting += 1
            self.last = time.monotonic()
            sound = bytes(r.sound), r.rate, r.channels
            threading.Thread(target=self.find, args=(self.turn, *sound), daemon=True).start()
        level = array.array("h", bytes(r.sound[-(r.rate * r.channels // 10 * 2) :]))
        peak = max(1, max(level, default=0), -min(level, default=0))
        tell("update", id="level", value=max(0, round(100 + 20 * math.log10(peak / 32768) * 5 / 3)))
        # Windows gives nothing at all while the PC plays nothing.
        if time.monotonic() - self.began > TRIES[-1] + 6 and self.asked < len(TRIES):
            self.end(
                "There was nothing to hear." if not self.asked else "The sound stopped too early."
            )

    def find(self, turn: int, pcm: bytes, rate: int, channels: int) -> None:
        """On a thread of its own."""
        found, sure, trouble = None, False, ""
        try:
            loudest = array.array("h", pcm[: len(pcm) // 2 * 2])
            if max(max(loudest), -min(loudest)) < 60:
                raise Trouble("There was nothing to hear.")
            found, sure = song(ask(fingerprint(as_wav(pcm, rate, channels))))
        except Trouble as e:
            trouble = str(e)
            if isinstance(e, Pause):
                self.last = time.monotonic() + REST
        except Exception as e:  # noqa: BLE001 - a part of it is broken: say so, don't stay silent
            print(repr(e), file=sys.stderr)
            trouble = "Something went wrong while looking for the song."
        self.answered.emit(turn, found, sure, trouble)

    def answer(self, turn: int, found: dict | None, sure: bool, trouble: str) -> None:
        if turn != self.turn or self.recorder is None:
            return  # stopped, or found already
        self.waiting -= 1
        if found and (sure or found == self.guess):
            self.keep(found, "It is")
        elif trouble and trouble != "There was nothing to hear.":
            self.end(trouble)
        elif self.asked == len(TRIES) and not self.waiting:
            if guess := found or self.guess:
                self.keep(guess, "Shazam isn't sure, but perhaps it is")
            else:
                self.end(trouble or "Shazam doesn't know this one. Try a louder part of the song.")
        else:
            self.guess = found or self.guess

    def keep(self, found: dict, words: str) -> None:
        others = [s for s in self.settings["songs"] if s != found]
        self.settings["songs"] = [found, *others][:KEPT]
        tell("save", settings=self.settings)
        self.end(f"{words} “{found['title']}” by {found['artist']}.", found)

    def end(self, status: str, found: dict | None = None) -> None:
        self.clock.stop()
        if self.recorder:
            self.recorder.stop()
        self.recorder = None
        self.status = status
        if self.asker:
            tell("answer", plugin=self.asker, data={"song": found, "why": "" if found else status})
            self.asker = self.wanted = ""
        self.show_panel()

    # --- what is shown ------------------------------------------------------------------

    def show_panel(self) -> None:
        if not self.settings:
            return
        items = []

        def add(kind: str, id: str, text: str, **more) -> None:
            items.append({"kind": kind, "id": id, "text": text, **more})

        listening = self.recorder is not None
        if not self.settings["agreed"]:
            add("text", "rules", "When you press the button, this records up to 11 seconds and makes a "
                "fingerprint of it on your PC. Only the fingerprint goes to Shazam, which belongs to "
                "Apple, and like every website it sees your internet address. Nothing is recorded at "
                "other times.")  # fmt: skip
            add("button", "agree", "I understand")
        options = [[PC, "What this PC plays"]] if self.pc else []
        options += [[key_of(d), d.description()] for d in QMediaDevices.audioInputs()]
        add(
            "choice",
            "from",
            "Listen to",
            value=self.source(),
            options=options,
            enabled=not listening,
        )
        if listening:
            add("button", "stop", "Stop")
            add("meter", "level", "What it hears", value=0)
        else:
            add("button", "listen", "What song is this?", enabled=self.settings["agreed"])
        if self.status:
            add("text", "status", self.status)
        if self.settings["songs"]:
            add("text", "songs", "Found songs. Press one to find it in TuneLink, where you can play or "
                "save it.")  # fmt: skip
            for n, s in enumerate(self.settings["songs"]):
                add("button", f"song-{n}", f"{s['title']} · {s['artist']}")
        tell("panel", items=items)
        tell("badge", text="Listening for a song" if listening else "")


if __name__ == "__main__":
    app = QCoreApplication(sys.argv)
    finder = Finder()
    threading.Thread(target=listen, args=(finder.heard.emit,), daemon=True).start()
    sys.exit(app.exec())
