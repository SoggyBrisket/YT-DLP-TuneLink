"""Song scores and smart shuffle. The rules are in docs/data-model.md."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

LOWEST, HIGHEST = -100, 100
VOTE_POINTS = 10  # one like or dislike
DOUBLES_EVERY = 25  # points that make a song twice as likely
MAX_RECENT = 25


def add(score: int, points: int) -> int:
    return min(HIGHEST, max(LOWEST, score + points))


def total(points: Iterable[int]) -> int:
    """The score after these votes, oldest first."""
    score = 0
    for p in points:
        score = add(score, p)
    return score


def pick(scores: Mapping[str, int], recent: Sequence[str], r: float) -> str | None:
    """The next song for smart shuffle, or None if there is nothing to choose from.

    scores: the songs that can be played now. recent: songs played, newest last.
    r: a random number from 0 up to but not including 1."""
    songs = sorted(id for id, score in scores.items() if score > LOWEST)
    if len(songs) > 1:
        skip = set(recent[-min(MAX_RECENT, max(1, len(songs) // 3)) :])
        songs = [id for id in songs if id not in skip]
    if not songs:
        return None
    weights = [2 ** (scores[id] / DOUBLES_EVERY) for id in songs]
    target = r * sum(weights)
    running = 0.0
    for id, weight in zip(songs, weights, strict=True):
        running += weight
        if running > target:
            return id
    return songs[-1]  # only through rounding
