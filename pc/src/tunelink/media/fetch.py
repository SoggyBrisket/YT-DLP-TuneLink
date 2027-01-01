"""Gets a song's audio: as a guest, and with the person's account only if YouTube insists.

The rules, which docs/account.md promises to the person:
- every song is first asked for as a guest;
- the account is used only if YouTube answers that it wants a sign-in for that song. If it refuses
  because of too many requests, or for any other reason, the account isn't tried;
- one at a time, and no more in an hour than the person chose, `MOST` at first. Songs to keep
  leave some of those to songs that are played, so that a long album doesn't stop the music;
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


class Resting(YtDlpError):
    """The account was used for as many songs as it may be in an hour."""

    def __init__(self, text: str, seconds: float):
        super().__init__(text, refused=True)
        self.seconds = seconds  # until it may be used again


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
        to_keep: bool = False,
        **how: Any,
    ) -> Path:
        """Like `YtDlp.download_audio`. `to_keep`: it isn't for playing."""
        try:
            return self._ytdlp.download_audio(url, folder, on_progress, cancel, **how)
        except SignInNeeded as e:
            asked = e
        account = self._account
        why = asked.why
        if account is None or account.state == "signed_out":
            raise YtDlpError(
                f"{why} You can sign in under Settings.", refused=asked.refused, sign_in=True
            )
        if not self.uses_account:
            raise YtDlpError(
                f"{why} Using your account for this is switched off in Settings.",
                refused=asked.refused,
            )

        def with_cookies(cookies: str) -> Path:
            return self._ytdlp.download_audio(
                url, folder, on_progress, cancel, cookies=cookies, **how
            )

        try:
            return self.with_account(
                why, with_cookies, cancel, lambda: _empty(folder), to_keep=to_keep
            )
        except SignInNeeded as e:
            if e.refused:  # about the connection, so signing in again wouldn't help
                raise YtDlpError(
                    "YouTube isn't sure about this internet connection, and refuses songs even with"
                    " your account. You are still signed in. This often happens with a VPN: try"
                    " another server, or try again later.",
                    refused=True,
                ) from None
            raise YtDlpError(
                f"{e.why} It didn't accept your sign-in for it either. If this happens with every"
                " song, sign out and in again under Settings.",
                refused=e.refused,
            ) from None

    def with_account(
        self,
        why: str,
        work: Callable[[str], T],
        cancel: threading.Event | None = None,
        before: Callable[[], None] = lambda: None,
        *,
        to_keep: bool,
    ) -> T:
        """Do one thing that the person asked for with the cookies, within the hour's limit."""
        if self._account is None:
            raise YtDlpError("You are not signed in to YouTube.", sign_in=True)
        self._wait_for_turn(cancel)
        try:
            self._count(why, most_to_keep(self.most) if to_keep else self.most)
            before()
            return self._account.lend(work)
        finally:
            self._one_at_a_time.release()

    def _wait_for_turn(self, cancel: threading.Event | None) -> None:
        while not self._one_at_a_time.acquire(timeout=0.2):
            if cancel and cancel.is_set():
                raise Cancelled

    def _count(self, why: str, most: int) -> None:
        now = self._clock()
        while self._used and now - self._used[0] >= WITHIN:
            self._used.popleft()
        if (used := len(self._used)) >= most:
            free = self._used[used - most] + WITHIN  # when enough of them are an hour ago
            minutes = max(1, round((free - now) / 60))
            raise Resting(
                f"{why} Your account was used for {used} songs in the last hour, so TuneLink lets"
                f" it rest. Try again in {minutes} minute{'s' if minutes > 1 else ''}.",
                free - now,
            )
        self._used.append(now)


def checked_most(value: object) -> int:
    """A stored choice, kept within what can be chosen."""
    if type(value) is not int:
        return MOST
    return max(LEAST_CHOICE, min(MOST_CHOICE, value))


def most_to_keep(most: int) -> int:
    """How many of an hour's songs downloads may use. The rest is left for playing, which takes some
    20 songs an hour. The phone's song list says the same number."""
    return most - min(20, most // 3)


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
