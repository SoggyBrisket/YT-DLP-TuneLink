"""How strong the low and high notes of a song are at a moment. It reads the song's file, so the
picture fits the sound exactly, whatever the volume is."""

from __future__ import annotations

import cmath
import math
from array import array

import av

RATE = 24_000
SIZE = 2048  # samples that one moment is made of, about 85 ms
HALF = SIZE // 2
LOWEST, HIGHEST = 40, 11_000  # Hz
RANGE = 42  # dB between nothing and a full bar
QUIETEST = 52  # dB. In a part that is quieter than this nothing is made louder
LISTENS = 30  # times a second. More can't be seen

_WINDOW = [0.5 - 0.5 * math.cos(2 * math.pi * i / SIZE) for i in range(SIZE)]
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


def strengths(samples: list[int]) -> list[float]:
    """Of SIZE samples: the strength of each frequency, RATE / SIZE apart."""
    x = [a * b for a, b in zip(samples, _WINDOW, strict=True)]
    z = _fft([complex(a, b) for a, b in zip(x[::2], x[1::2], strict=True)])
    back = [z[0], *z[:0:-1]]
    return [
        abs((a + (c := b.conjugate())) - 1j * t * (a - c)) / 2
        for a, b, t in zip(z, back, _TURNS[SIZE], strict=True)
    ]


class Song:
    """The sound of a file, wherever it is asked for. Going on from the last place is cheapest."""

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
        self._start(0)

    def close(self) -> None:
        self._source.close()

    def _start(self, at: int) -> None:
        """`at` is a sample."""
        seconds = max(0.0, at / RATE - 0.1)
        self._source.seek(int(seconds * av.time_base))
        self._frames = self._source.decode(self._stream)
        self._resampler = av.AudioResampler("s16", "mono", RATE)
        self._kept, self._first, self._over = bytearray(), None, False

    def _more(self) -> None:
        try:
            frame = next(self._frames)
        except (StopIteration, av.FFmpegError):  # the end, or a damaged place
            self._over = True
            return
        if self._first is None:
            self._first = round((frame.time or 0) * RATE)
        for f in self._resampler.resample(frame):
            self._kept += bytes(f.planes[0])[: f.samples * 2]

    def samples(self, middle: int) -> list[int]:
        """SIZE samples around this one, with silence before and after the song."""
        first = middle - HALF
        if self._first is not None:
            end = self._first + len(self._kept) // 2
            if first < self._first and self._first > 0 or first > end + 2 * RATE:
                self._start(first)
        while not self._over and (
            self._first is None or self._first + len(self._kept) // 2 < first + SIZE
        ):
            self._more()
            if self._first is not None and first - self._first > RATE:
                gone = min(first - self._first, len(self._kept) // 2)
                del self._kept[: 2 * gone]
                self._first += gone
        start = first - (self._first or 0)
        found = array("h", bytes(self._kept[2 * max(0, start) : 2 * max(0, start + SIZE)]))
        out = [0] * max(0, min(SIZE, -start)) + found.tolist()
        return out + [0] * (SIZE - len(out))


class Ear:
    """Turns the sound into bars from 0 to 1 that jump up quickly and fall slowly."""

    def __init__(self, song: Song, fps: int) -> None:
        self._song, self._fps = song, fps
        self._top = QUIETEST + 20.0  # dB: what is a full bar at the moment
        self._bars: list[float] = []
        self._new: list[float] = []
        self.bass = 0.0
        self.wave: list[int] = [0] * SIZE

    def hear(self, frame: int, count: int, strength: float = 0.5, calm: float = 0.5) -> list[float]:
        """`count` bars from low to high. strength and calm go from 0 to 1."""
        if len(self._new) != count or frame % (self._fps // LISTENS) == 0:
            self._new = self._listen(frame, count, strength)
        if len(self._bars) != count:
            self._bars = [0.0] * count
        step = 30 / self._fps
        rise = 1 - (0.15 + 0.6 * calm) ** step
        fall = (0.03 + 0.12 * (1 - calm) ** 2) * step
        self._bars = [
            b + (v - b) * rise if v > b else max(v, b - fall - (b - v) * fall)
            for v, b in zip(self._new, self._bars, strict=True)
        ]
        low = self._bars[: max(1, count // 6)]
        self.bass += (sum(low) / len(low) - self.bass) * min(1.0, 0.6 * step)
        return self._bars

    def _listen(self, frame: int, count: int, strength: float) -> list[float]:
        self.wave = self._song.samples(round(frame * RATE / self._fps))
        found = strengths(self.wave)
        values = [self._loud(found, n, count) for n in range(count)]
        top = max(values)
        up = 0.5 if top > self._top else 0.25 / LISTENS  # quieter parts get bigger little by little
        self._top = max(QUIETEST, self._top + (top - self._top) * up)
        reach = RANGE * (1.35 - 0.7 * strength)
        new = [max(0.0, min(1.0, 1 + (v - self._top) / reach)) for v in values]
        return [v ** (0.9 + 0.6 * strength) for v in new]

    @staticmethod
    def _loud(found: list[float], n: int, count: int) -> float:
        """dB. High notes are weaker in all music, so they count for more."""
        span = HIGHEST / LOWEST
        low, high = (LOWEST * span ** (k / count) * SIZE / RATE for k in (n, n + 1))
        if high - low < 1.5:  # between two of the frequencies
            at = (low + high) / 2
            i = int(at)
            value = found[i] + (found[i + 1] - found[i]) * (at - i)
        else:
            value = max(found[round(low) : max(round(low) + 1, round(high))])
        return 20 * math.log10(1 + value / HALF * 8) + 3.0 * math.log2((low + high) / 2 / 4 + 1)
