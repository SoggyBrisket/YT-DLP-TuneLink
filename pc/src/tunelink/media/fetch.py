"""Gets a song's audio: as a guest, and with the person's account only if YouTube insists.

The rules, which docs/account.md promises to the person:
- every song is first asked for as a guest;
- the account is used only if YouTube answers that it wants a sign-in for that song. If it refuses
  because of too many requests, or for any other reason, the account isn't tried;
- never for many songs at once (`many`), however they are refused;
- one at a time, and no more in an hour than the person chose, `MOST` at first;
- not at all once the person has switched it off.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar

from .ytdlp import Cancelled, Progress, SignInNeeded, YtDlp, YtDlpError

T = TypeVar("T")

MOST = 30  # songs with the account in an hour, unless the person chose another number
# yt-dlp's wiki says that YouTube stops guests at about 300 songs an hour and accounts at 2,000,
# that an account can be banned, and to download little with it. So the most to choose is a third
# of what stops a guest, and far from what stops an account.
LEAST_CHOICE, MOST_CHOICE, STEP = 10, 100, 10
WITHIN = 3600  # seconds


class Lender(Protocol):
    """`Account`, as far as it matters here."""

    state: str

    def lend(self, work: Callable[[str], T]) -> T:
        """Call `work` with the cookies. Raises an exception with a text for the person if the
        sign-in has ended."""


class Fetcher:
    def __init__(
        self,
        ytdlp: YtDlp,
        account: Lender | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._ytdlp, self._account, self._clock = ytdlp, account, clock
        self.uses_account = True  # the person's switch
        self.most = MOST  # and their slider
        self._one_at_a_time = threading.Lock()
        self._used: deque[float] = deque()  # when the account was used in the last hour

    def download_audio(
        self,
        url: str,
        folder: Path,
        on_progress: Progress | None = None,
        cancel: threading.Event | None = None,
        *,
        many: bool = False,
        **how: Any,
    ) -> Path:
        """Like `YtDlp.download_audio`. `many`: the song is one of a long list."""
        try:
            return self._ytdlp.download_audio(url, folder, on_progress, cancel, **how)
        except SignInNeeded as e:
            asked = e
        account = self._account
        why = asked.why
        if many:
            raise YtDlpError(
                f"{why} TuneLink doesn't use an account for many songs at once, to keep it safe."
                " You can still play or download the song by itself.",
                refused=asked.refused,
            )
        if account is None or account.state == "signed_out":
            raise YtDlpError(
                f"{why} You can sign in under Settings.", refused=asked.refused, sign_in=True
            )
        if not self.uses_account:
            raise YtDlpError(
                f"{why} Using your account for this is switched off in Settings.",
                refused=asked.refused,
            )
        self._wait_for_turn(cancel)
        try:
            self._count(why)
            _empty(folder)
            return account.lend(
                lambda cookies: self._ytdlp.download_audio(
                    url, folder, on_progress, cancel, cookies=cookies, **how
                )
            )
        except SignInNeeded as e:
            raise YtDlpError(
                f"{e.why} It didn't accept your sign-in for it either. If this happens with every"
                " song, sign out and in again under Settings.",
                refused=e.refused,
            ) from None
        finally:
            self._one_at_a_time.release()

    def _wait_for_turn(self, cancel: threading.Event | None) -> None:
        while not self._one_at_a_time.acquire(timeout=0.2):
            if cancel and cancel.is_set():
                raise Cancelled

    def _count(self, why: str) -> None:
        now = self._clock()
        while self._used and now - self._used[0] >= WITHIN:
            self._used.popleft()
        if (used := len(self._used)) >= self.most:
            free = self._used[used - self.most] + WITHIN  # when enough of them are an hour ago
            minutes = max(1, round((free - now) / 60))
            raise YtDlpError(
                f"{why} Your account was used for {used} songs in the last hour, so TuneLink lets"
                f" it rest. Try again in {minutes} minute{'s' if minutes > 1 else ''}.",
                refused=True,
            )
        self._used.append(now)


def checked_most(value: object) -> int:
    """A stored choice, kept within what can be chosen."""
    if type(value) is not int:
        return MOST
    return max(LEAST_CHOICE, min(MOST_CHOICE, value))


def risk_text(most: int) -> str:
    """What the slider's position means for the account. The phone's Settings say the same."""
    if most <= MOST:
        return "The lowest risk of these, but not zero. 30 is enough to listen without a break."
    if most <= 60:
        return "A higher risk. This is more than anyone listens to, so it can look like a program."
    return (
        "The highest risk: YouTube may block your account, for a while or for good. Choose this"
        " only with an account that you can do without."
    )


def _empty(folder: Path) -> None:
    """The guest's try may have left something."""
    for file in folder.iterdir():
        file.unlink()
