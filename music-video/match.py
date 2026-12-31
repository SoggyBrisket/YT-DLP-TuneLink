"""Finds out where in a video each part of a song is, by listening to both.

A video often begins with a scene before the song, and some stop the song for one in the middle. What is
compared is only how the loudness goes up and down, which is the same for the same recording."""

from __future__ import annotations

import math
from array import array
from collections.abc import Callable
from typing import BinaryIO

import av

RATE = 8000
FINE = 50  # values in a second
STEP = 5  # that many of them make one rough value
ROUGH = FINE // STEP
PART = 12  # seconds that are looked for at once
HOP = 4
EARLY = 60  # seconds of the song that may be missing at the video's start
ALIKE = 0.7  # the same recording gives about 0.95, another song with the same beat up to 0.65
UNLIKE = 0.5  # and less says nothing, as after the video's end
JUMP = 1.0  # what a jump has to be worth, or each refrain would be found in another place
MOST = 15 * 60  # seconds


def loudness(file: BinaryIO | str, stopped: Callable[[], bool]) -> array:
    """In steps of 20 ms, as a logarithm."""
    values, rest, size = array("f"), b"", 2 * RATE // FINE
    with av.open(file) as source:
        resampler = av.AudioResampler("s16", "mono", RATE)
        for frame in source.decode(source.streams.audio[0]):
            if stopped() or len(values) > MOST * FINE:
                break
            rest += b"".join(bytes(f.planes[0])[: f.samples * 2] for f in resampler.resample(frame))
            whole = len(rest) - len(rest) % size
            for at in range(0, whole, size):
                part = array("h", rest[at : at + size]).tolist()
                values.append(math.log10(1 + math.sumprod(part, part) / len(part)))
            rest = rest[whole:]
    return values


def _changes(values: array, step: int) -> list[float]:
    """How much louder each moment is than the time around it."""
    sums = [0.0]
    for v in values:
        sums.append(sums[-1] + v)
    last, near, far = len(values), step, FINE

    def mean(a: int, b: int) -> float:
        a, b = max(0, a), min(last, b)
        return (sums[b] - sums[a]) / (b - a) if b > a else 0.0

    return [
        mean(n, n + near) - mean(n - far // 2, n + near + far // 2) for n in range(0, last, step)
    ]


class _Finder:
    """How well a part of the song fits at each place of the video."""

    def __init__(self, song: array, video: array, step: int):
        self.song, self.video = _changes(song, step), _changes(video, step)
        self.second = FINE // step
        self._before = EARLY * self.second
        # Nothing but silence around the video, so that a part can reach over its ends.
        self.long = [0.0] * self._before + self.video + [0.0] * PART * self.second
        self._squares = [0.0]
        for v in self.long:
            self._squares.append(self._squares[-1] + v * v)

    def part(self, second: int) -> list[float]:
        return self.song[second * self.second : (second + PART) * self.second]

    def like(self, second: int, lag: int, part: list[float], power: float) -> float:
        """Up to 1, if the video is `lag` steps later than the song there."""
        first = second * self.second + lag + self._before
        last = first + len(part)
        if first < 0 or last > len(self.long):
            return 0.0
        power *= self._squares[last] - self._squares[first]
        return math.sumprod(part, self.long[first:last]) / math.sqrt(power) if power > 1e-6 else 0.0

    def at(self, second: float, lag: int) -> float:
        """The video's value there."""
        n = round(second * self.second) + lag + self._before
        return self.long[n] if 0 <= n < len(self.long) else 0.0


def _places(rough: _Finder, seconds: range) -> set[int]:
    """The lags worth a closer look: the best of each part, and the best for the whole song."""
    found, total = set(), {}
    for s in seconds:
        part = rough.part(s)
        power = math.sumprod(part, part)
        first = -s * rough.second - EARLY * rough.second
        here = [
            (rough.like(s, lag, part, power), lag)
            for lag in range(first, len(rough.video) - s * rough.second)
        ]
        for like, lag in here:
            total[lag] = total.get(lag, 0.0) + like
        found.update(lag for _, lag in sorted(here)[-2:])
    return found | set(sorted(total, key=total.get)[-10:])


def match(song: array, video: array) -> list[list[int]] | None:
    """From which ms of the song on the video is how many ms later. None if they are different
    recordings."""
    if len(song) < PART * FINE or len(video) < PART * FINE:
        return None
    rough, fine = _Finder(song, video, STEP), _Finder(song, video, 1)
    seconds = range(0, len(song) // FINE - PART + 1, HOP)
    lags: dict[int, list[float]] = {}  # in fine steps, with how well each part fits
    parts = [fine.part(s) for s in seconds]
    powers = [math.sumprod(p, p) for p in parts]
    middle = [n for n in range(len(parts)) if n % 3 == 0]
    for place in _places(rough, seconds):

        def fits(lag: int, some) -> list[float]:
            return [fine.like(seconds[n], lag, parts[n], powers[n]) for n in some]

        around = range((place - 1) * STEP + 1, (place + 1) * STEP)
        exact = max(around, key=lambda lag: max(fits(lag, middle)))
        if exact not in lags:
            lags[exact] = fits(exact, range(len(parts)))
    # The way through the song that fits best with few jumps.
    worth = {lag: 0.0 for lag in lags}
    came: list[dict[int, int]] = []
    for n in range(len(parts)):
        ahead = max(worth, key=worth.get)
        step = {lag: ahead if worth[ahead] - JUMP > worth[lag] else lag for lag in lags}
        worth = {
            lag: max(worth[ahead] - JUMP, worth[lag]) + max(0.0, lags[lag][n] - UNLIKE) * 2
            for lag in lags
        }
        came.append(step)
    lag = max(worth, key=worth.get)
    way = [lag]
    for step in reversed(came[1:]):
        way.append(step[way[-1]])
    way.reverse()
    # A video doesn't go back. What looks like it is a refrain, after the video has ended.
    reached = -EARLY * FINE
    for n, lag in enumerate(way):
        if n and lag != way[n - 1] and seconds[n] * FINE + lag < reached:
            way[n] = lag = way[n - 1]
        if lags[lag][n] >= ALIKE:
            reached = seconds[n] * FINE + lag
    if sum(lags[lag][n] >= ALIKE for n, lag in enumerate(way)) < len(parts) * 0.4:
        return None
    found = [[0, way[0]]]
    for n in range(1, len(way)):
        if way[n] != way[n - 1]:
            found.append([_turn(rough, seconds[n], way[n - 1], way[n]), way[n]])
    return [[ms, lag * 1000 // FINE] for ms, lag in found]


def _turn(rough: _Finder, second: int, old: int, new: int) -> int:
    """Where near there the song goes from one place of the video to the other, in ms. If the video
    leaves out a part of the song, that is where it has the song again."""
    old, new, per = old // STEP, new // STEP, rough.second
    gap = max(0, old - new)
    first = max(0, (second - PART) * per - gap)
    last = min((second + PART) * per, len(rough.song))

    def fits(lag: int) -> list[float]:
        """How much of the song from `first` on the video explains there, added up."""
        sums = [0.0]
        for n in range(first, last):
            here = rough.song[n]
            sums.append(sums[-1] + here**2 - (here - rough.at(n / per, lag)) ** 2)
        return sums

    before, after = fits(old), fits(new)
    best = max(range(gap, len(before)), key=lambda n: before[n - gap] - after[n], default=gap)
    return (first + best) * 1000 // per
