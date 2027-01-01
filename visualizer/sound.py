"""How strong the low and high notes of a song are at a moment. It reads the song's file, so the
picture fits the sound exactly, whatever the volume is.

Each bar is a band of frequencies, all equally wide on the scale of notes. Its height is the band's
strength in dB below the loudest band of the last seconds. Two things are as other analyzers do them:
high notes are raised a little (SLOPE), and bars fall slower than the sound does."""

from __future__ import annotations

import cmath
import math
import random
from array import array

import av

SIZE = 2048  # samples that one moment is made of
RATE = 48_000  # of them in a second, for the higher notes: a moment of 43 ms
LOW_SIZE, LOW_RATE = 1024, 6_000  # for the low ones, which need 171 ms to be told apart
CROSSING = 500  # Hz
# Seconds that are heard before the picture's own time. A moment begins to show a beat before its
# middle, so with this a beat is seen when it is heard.
EARLIER, LOW_EARLIER = 0.006, 0.045
LOWEST, HIGHEST = 30, 16_000  # Hz
RANGE = 40  # dB between nothing and a full bar
SLOPE = 1.5  # dB more for each octave, as music gets weaker towards the high notes
QUIETEST = -55.0  # dB below the loudest possible. What is quieter isn't made bigger any more
LISTENS = 30  # times a second. More can't be seen

_WINDOWS = {
    n: [0.5 - 0.5 * math.cos(2 * math.pi * i / n) for i in range(n)] for n in (SIZE, LOW_SIZE)
}
_TURNS = {
    n: [cmath.exp(-2j * math.pi * k / n) for k in range(n // 2)]
    for n in (2**e for e in range(1, SIZE.bit_length()))
}


def _fft(x: list) -> list:
    n = len(x)
    if n == 4:
        a, b, c, d = x
        s, t, u, v = a + c, b + d, a - c, (b - d) * 1j
        return [s + t, u - v, s - t, u + v]
    even, odd = _fft(x[::2]), _fft(x[1::2])
    odd = [a * b for a, b in zip(odd, _TURNS[n], strict=True)]
    return [a + b for a, b in zip(even, odd, strict=True)] + [
        a - b for a, b in zip(even, odd, strict=True)
    ]


def powers(samples: list[int]) -> list[float]:
    """Of each frequency, a whole number of turns in the samples apart. 1 is the loudest possible tone."""
    n = len(samples)
    x = [a * b for a, b in zip(samples, _WINDOWS[n], strict=True)]
    z = _fft([complex(a, b) for a, b in zip(x[::2], x[1::2], strict=True)])
    back = [z[0], *z[:0:-1]]
    full = (n / 4 * 32768 * 2) ** 2
    return [
        ((v := (a + (c := b.conjugate())) - 1j * t * (a - c)).real ** 2 + v.imag**2) / full
        for a, b, t in zip(z, back, _TURNS[n], strict=True)
    ]


def frequency(t: float) -> float:
    """At a place from 0, the left end, to 1."""
    return LOWEST * (HIGHEST / LOWEST) ** t


def place(hz: float) -> float:
    return math.log(hz / LOWEST) / math.log(HIGHEST / LOWEST)


class _Samples:
    """The last part of the sound at one rate."""

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self.start()

    def start(self) -> None:
        self._resampler = av.AudioResampler("s16", "mono", self._rate)
        self._kept, self._first = bytearray(), None

    @property
    def _end(self) -> int:
        return (self._first or 0) + len(self._kept) // 2

    def add(self, frame: av.AudioFrame) -> None:
        if self._first is None:
            self._first = round((frame.time or 0) * self._rate)
        for f in self._resampler.resample(frame):
            self._kept += bytes(f.planes[0])[: f.samples * 2]

    def reaches(self, seconds: float) -> bool:
        return self._first is not None and self._end >= seconds * self._rate

    def is_past(self, seconds: float) -> bool:
        """Whether this was let go, or the file was started later than there."""
        return bool(self._first) and seconds * self._rate < self._first

    def forget(self, before: float) -> None:
        if self._first is not None and (gone := int(before * self._rate) - self._first) > 0:
            gone = min(gone, len(self._kept) // 2)
            del self._kept[: 2 * gone]
            self._first += gone

    def around(self, seconds: float, size: int) -> list[int]:
        """With silence before and after the song."""
        start = round(seconds * self._rate) - size // 2 - (self._first or 0)
        found = array("h", bytes(self._kept[2 * max(0, start) : 2 * max(0, start + size)]))
        out = [0] * max(0, min(size, -start)) + found.tolist()
        return out + [0] * (size - len(out))


class Song:
    """The sound of a file, wherever it is asked for. Going on from the last place is cheapest."""

    BEFORE, AFTER = 0.2, 0.15  # seconds around a moment that are needed for it

    def __init__(self, file: str) -> None:
        self._source = av.open(file)
        try:
            self._stream = self._source.streams.audio[0]
            length = self._stream.duration
            if length:
                self.seconds = float(length * self._stream.time_base)
            else:
                self.seconds = (self._source.duration or 0) / av.time_base
            if not self.seconds:
                raise ValueError("no length")
        except Exception:
            self._source.close()
            raise
        self._high, self._low = _Samples(RATE), _Samples(LOW_RATE)
        self._start(0)

    def close(self) -> None:
        self._source.close()

    def _start(self, seconds: float) -> None:
        self._source.seek(int(max(0.0, seconds - 0.1) * av.time_base))
        self._frames = self._source.decode(self._stream)
        self._high.start()
        self._low.start()
        self._over, self._last = False, seconds

    def moment(self, seconds: float) -> tuple[list[int], list[int]]:
        """SIZE samples for the higher notes, and LOW_SIZE for the low ones."""
        first, end = max(0.0, seconds - self.BEFORE), seconds + self.AFTER
        if self._high.is_past(first) or seconds > self._last + 3:
            self._start(first)
        self._last = seconds
        while not self._over and not (self._high.reaches(end) and self._low.reaches(end)):
            try:
                frame = next(self._frames)
            except (StopIteration, av.FFmpegError):  # the end, or a damaged place
                self._over = True
                break
            self._low.add(
                frame
            )  # before the other, which can spoil the frame if it has RATE already
            self._high.add(frame)
            self._forget(first)
        self._forget(first)
        return (
            self._high.around(seconds - EARLIER, SIZE),
            self._low.around(seconds - LOW_EARLIER, LOW_SIZE),
        )

    def _forget(self, before: float) -> None:
        self._high.forget(before)
        self._low.forget(before)


class Beat:
    """A made-up tune of two bars that goes on and on, for the preview when no song is here."""

    seconds = 30.0
    _TURN = 4.0

    def __init__(self) -> None:
        self._sounds = {rate: self._make(rate) for rate in (RATE, LOW_RATE)}

    def _make(self, rate: int) -> array:
        sound = [0.0] * int(self._TURN * rate)
        noise = random.Random(1)

        def add(at: float, hz: float, loud: float, length: float) -> None:
            first, much = int(at * rate), int(length * rate)
            turn, fade = 2 * math.pi * hz / rate, math.exp(-4 / much)
            for i in range(min(much, len(sound) - first)):
                sound[first + i] += loud * (math.sin(turn * i) if hz else noise.gauss(0, 0.5))
                loud *= fade

        for n in range(8):
            at = n * 0.5
            add(at, 55, 0.5, 0.25)
            add(at + 0.25, 0, 0.12, 0.08)
            if n % 2:
                add(at, 0, 0.3, 0.15)
            for k, hz in enumerate((220, 330, 440, 660)):
                add(
                    at + k * 0.125,
                    hz * (1.19 if n > 3 else 1) * (2 if (n + k) % 3 else 4),
                    0.15,
                    0.3,
                )
        return array("h", [int(max(-1.0, min(1.0, v)) * 30_000) for v in sound])

    def moment(self, seconds: float) -> tuple[list[int], list[int]]:
        out = []
        for rate, size, earlier in ((RATE, SIZE, EARLIER), (LOW_RATE, LOW_SIZE, LOW_EARLIER)):
            sound = self._sounds[rate]
            first = (round((seconds - earlier) * rate) - size // 2) % len(sound)
            part = sound[first : first + size]
            out.append((part + sound[: size - len(part)]).tolist())
        return out[0], out[1]


def bands(high: list[float], low: list[float], count: int) -> list[float]:
    """The strength of each bar in dB, from what powers() gives for both."""
    out = []
    for n in range(count):
        start, end = frequency(n / count), frequency((n + 1) / count)
        middle = math.sqrt(start * end)
        found, step = (low, LOW_RATE / LOW_SIZE) if middle < CROSSING else (high, RATE / SIZE)
        a, b = start / step, end / step  # each value reaches half a step to both sides
        i, j = int(a + 0.5), int(b + 0.5)
        if i == j:
            power = found[i] * (b - a)
        else:
            power = found[i] * (i + 0.5 - a) + sum(found[i + 1 : j]) + found[j] * (b - j + 0.5)
        k = int(at := middle / step)
        power = max(power, 1.5 * (found[k] + (found[k + 1] - found[k]) * (at - k)))
        for k in range(math.ceil(a), math.ceil(b)) if j - i < 8 else ():
            if found[k - 1] <= found[k] >= found[k + 1]:  # one tone, wider than a narrow band
                power = max(power, sum(found[k - 1 : k + 2]))
        power = max(power / 1.5, 1e-12)  # a tone counts for 1.5 steps with this window
        out.append(10 * math.log10(power) + SLOPE * math.log2(middle / 1000))
    return out


class Ear:
    """Turns the sound into bars from 0 to 1 that jump up quickly and fall slowly."""

    def __init__(self, song: Song | Beat, fps: int) -> None:
        self._song, self._fps = song, fps
        self._top = QUIETEST + 30  # dB: what is a full bar at the moment
        self._bars: list[float] = []
        self._new: list[float] = []
        self.bass = 0.0
        self.wave: list[int] = [0] * SIZE

    def hear(self, frame: int, count: int, strength: float = 0.5, calm: float = 0.5) -> list[float]:
        """`count` bars from low to high. strength and calm go from 0 to 1."""
        if len(self._new) != count or frame % (self._fps // LISTENS) == 0:
            self._new = self._listen(frame / self._fps, count, strength)
        if len(self._bars) != count:
            self._bars = [0.0] * count
        step = 30 / self._fps
        rise = 1 - (0.7 * calm * calm) ** step
        fall = (0.03 + 0.12 * (1 - calm) ** 2) * step
        self._bars = [
            b + (v - b) * rise if v > b else max(v, b - fall - (b - v) * fall)
            for v, b in zip(self._new, self._bars, strict=True)
        ]
        low = self._bars[: max(1, count // 5)]
        self.bass += (sum(low) / len(low) - self.bass) * min(1.0, 0.6 * step)
        return self._bars

    def _listen(self, seconds: float, count: int, strength: float) -> list[float]:
        self.wave, low = self._song.moment(seconds)
        values = bands(powers(self.wave), powers(low), count)
        top = max(values)
        up = 0.7 if top > self._top else 0.25 / LISTENS  # quieter parts get bigger little by little
        self._top = max(QUIETEST, self._top + (top - self._top) * up)
        return [max(0.0, min(1.0, 1 + (v - self._top) / reach(strength))) for v in values]


def reach(strength: float) -> float:
    """dB between nothing and a full bar."""
    return RANGE * (1.5 - strength)
