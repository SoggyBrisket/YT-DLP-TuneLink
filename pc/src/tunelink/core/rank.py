"""Sortable position keys: a new key always fits between two others, so moving one
song rewrites one record instead of renumbering the playlist. See docs/data-model.md."""

DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"  # ASCII order
_BASE = len(DIGITS)


def between(low: str | None, high: str | None) -> str:
    """A key strictly between low and high. None means "before all" / "after all"."""
    if low is not None and high is not None and low >= high:
        raise ValueError("low must sort before high")
    return _mid(low or "", high)


def _mid(a: str, b: str | None) -> str:
    if b:
        n = 0
        while n < len(b) and (a[n] if n < len(a) else DIGITS[0]) == b[n]:
            n += 1
        if n:
            return b[:n] + _mid(a[n:], b[n:])
    da = DIGITS.index(a[0]) if a else 0
    if b is None:
        # Appending: step by one, so long playlists keep short keys.
        return DIGITS[da + 1] if da + 1 < _BASE else DIGITS[da] + _mid(a[1:], None)
    db = DIGITS.index(b[0])
    if db - da > 1:
        return DIGITS[(da + db) // 2]
    if len(b) > 1:
        return b[0]
    return DIGITS[da] + _mid(a[1:], None)
