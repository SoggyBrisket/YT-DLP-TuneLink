"""The person's own YouTube pages: their mixes, playlists and recommendations.

Signing in is optional. YouTube Music and YouTube no longer accept Google's official sign-in for
apps (OAuth), so this uses what a browser gets when the person signs in on Google's own page: in
a window of ours (ui/signin_window.py), or in their Firefox. docs/account.md has the reasons, and
what the phone needs to do the same.

The sign-in opens the whole YouTube account, so treat it like a password:
- it is stored only through `core/secrets.py`, never in the library, which syncs;
- it is never put in a log, an error message, a command line or a plain file;
- requests that carry it can only read (`_ReadOnly` refuses the rest);
- the window's browser keeps its own files beside it, encrypted by itself, because only a browser
  can renew a sign-in. It is opened only for signing in, and once more when the sign-in has ended;
- it is used only when it is required: to sign in, when the person opens or refreshes one of
  their pages and there is no copy from the last day, and for a song that YouTube refuses to
  give a guest (`lend`, with the rules in fetch.py). Nothing asks YouTube at start or by itself.
  A playlist is first asked for without it.

`home`, `open` and the ways to sign in block, so run them off the window's thread. Failures
are `AccountError`, with a text for the person.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import requests

from tunelink.core import secrets
from tunelink.core.model import VIDEO_ID, Track

from .pages import Card, Kind, Page, Shelf, tracks_from_music
from .saved_pages import Saved, SavedPages, SecretStore
from .service import Source
from .updater import python
from .ytdlp import Cancelled, SignInEnded, YtDlpError, track_from_entry

log = logging.getLogger(__name__)
T = TypeVar("T")

SIGNED_OUT, SIGNED_IN, EXPIRED = "signed_out", "signed_in", "expired"

# What the sign-in window answers.
WINDOW_SIGNED_IN, WINDOW_CLOSED, WINDOW_REFUSED = "signed_in", "closed", "refused"
WINDOW_MISSING, WINDOW_FAILED, WINDOW_SLOW = "missing", "failed", "slow"
_WINDOW_SAYS = {
    WINDOW_REFUSED: "Google didn't allow signing in from TuneLink's window.",
    WINDOW_MISSING: "The sign-in window needs Microsoft Edge WebView2, which comes with Windows 11."
    " On Windows 10, install the “Evergreen” WebView2 Runtime from Microsoft and try again.",
    WINDOW_SLOW: "The sign-in window was open for too long, so it was closed. Please try again.",
}

MAX_PLAYLIST_TRACKS = 2000
MIX_TRACKS = 50  # a mix has no end
_HOME_ROWS = 8
_HOME_ENTRIES = 100  # YouTube's home page is mostly videos, with mixes in between
_FEED_SECONDS = 120

_TAG, _PURPOSE = b"TLACCT1", b"TuneLink YouTube sign-in"
NEEDED = "__Secure-3PAPISID"  # the part that ytmusicapi and yt-dlp sign requests with
# Google gives these only to a browser whose sign-in it ties to the PC. They end after minutes, and
# only that browser can renew them, so a copy of such a sign-in soon ends.
_BOUND = ("__Secure-1PSIDRTS", "__Secure-3PSIDRTS")
_HISTORY = 12  # what happened to the sign-in, for the person to look at or pass on
_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_VALUE = re.compile(r"[!#-+\--:<-\[\]-~]*")  # what RFC 6265 allows
# Made for one person: without the sign-in YouTube gives other songs under the same id, or none.
_PERSONAL = ("LL", "LM", "WL", "RDMM", "RDTMAK")
_MIX_SEED = re.compile(rf"RD(?:MM)?({VIDEO_ID.pattern})")


class AccountError(Exception):
    """Something the person can be told, in its text."""


class _Trouble(AccountError):
    """YouTube wasn't reached or wants less traffic. Asking again with the sign-in won't help."""


class SignInExpired(AccountError):
    """YouTube no longer accepts the sign-in. The person has to sign in again."""

    sign_in = True  # as in YtDlpError

    def __init__(
        self, text: str = "Your YouTube sign-in has ended. Please sign in again.", why: str = ""
    ):
        """`why` is for the history, and never holds anything from the account."""
        super().__init__(text)
        self.why = why


class SignInCancelled(AccountError):
    """The person closed the window or pressed Cancel. Nothing was changed."""

    def __init__(self) -> None:
        super().__init__("Signing in was cancelled.")


@dataclass(frozen=True)
class SignIn:
    """What a browser sends to YouTube to show who is signed in."""

    cookies: dict[str, str] = field(repr=False)
    channel: str | None = None  # set when the person uses a second channel of their account
    firefox: bool = False  # read from Firefox each time, so only that fact is stored
    name: str | None = None


def parse_pasted(text: str) -> SignIn:
    """The sign-in from a request copied in the browser's developer tools.

    Takes "Copy as cURL" for either kind of command line, "Copy as fetch (Node.js)" and copied
    request headers, by looking for the one quoted text or line that holds the cookies.
    """
    if '^"' in text:  # cURL for the Windows command line
        text = re.sub(r"\^\r?\n", " ", text)
        text = re.sub(r"\^(.)", r"\1", text)
    text = text.replace('"%"', "%")
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)
    at = text.find(f"{NEEDED}=")
    if at < 0:
        if re.search(r"youtube\.com|cookie", text, re.IGNORECASE):
            raise AccountError(
                "There is no sign-in in this copy. Check that you are signed in on"
                " music.youtube.com, and copy a request whose name starts with “browse”."
            )
        raise AccountError("This isn't a copied YouTube request. Please follow the steps again.")
    # Searching for all of this with one expression took minutes for a long copy, and froze the app.
    start = max(text.rfind(c, 0, at) for c in "\r\n'\"") + 1
    line = re.split(r"[\r\n'\"]", text[start:], maxsplit=1)[0]
    cookies = {}
    for pair in re.sub(r"^.*?cookie:\s*", "", line, flags=re.IGNORECASE).split(";"):
        name, _, value = pair.strip().partition("=")
        if _NAME.fullmatch(name) and _VALUE.fullmatch(value):
            cookies[name] = value
    if not cookies.get(NEEDED):
        raise AccountError("The copy is damaged. Please copy the request again.")
    account = re.search(r"x-goog-authuser\W{1,6}(\d+)", text, re.IGNORECASE)
    if account and int(account[1]):
        # YouTube's own pages would show the first account, and YouTube Music this one.
        raise AccountError(
            "This browser is signed in to more than one Google account. Open a private window,"
            " sign in to only the one you want, and copy from there."
        )
    channel = re.search(r"x-goog-pageid\W{1,6}(\d+)", text, re.IGNORECASE)
    return SignIn(cookies, channel[1] if channel else None)


def _clean(cookies: dict[str, str]) -> dict[str, str]:
    return {n: v for n, v in cookies.items() if _NAME.fullmatch(n) and _VALUE.fullmatch(v)}


def firefox_available() -> bool:
    root = os.environ.get("APPDATA")
    return bool(root) and any(Path(root, "Mozilla/Firefox/Profiles").glob("*/cookies.sqlite"))


def _from_firefox() -> SignIn:
    from yt_dlp.cookies import extract_cookies_from_browser

    try:
        jar = extract_cookies_from_browser("firefox")
    except Exception as e:
        log.warning("could not read Firefox's cookies: %s", type(e).__name__)
        raise AccountError("Firefox's sign-in could not be read. Try the other way.") from None
    cookies = {c.name: c.value or "" for c in jar if c.domain == ".youtube.com"}
    if not cookies.get(NEEDED):
        raise SignInExpired(
            "Firefox isn't signed in to YouTube. Sign in there, then try again.",
            "Firefox isn't signed in",
        )
    return SignIn(cookies, firefox=True)


def _delete(folder: Path, tries: int = 10) -> None:
    """The browser's programs need a moment to let go of its files."""
    for n in range(tries):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        if n + 1 < tries:
            time.sleep(0.3)


class _ReadOnly(requests.Session):
    """Lets through only what reads pages, so no mistake can change the person's account."""

    _POST = re.compile(
        r"https://music\.youtube\.com/youtubei/v1/(browse|next|account/account_menu)"
    )

    def __init__(self, signed_in: bool):
        super().__init__()
        self._signed_in = signed_in

    def request(self, method, url, **options):
        options.setdefault("timeout", 30)
        if method.upper() == "GET" and url == "https://music.youtube.com":
            return super().request(method, url, **options)  # carries no sign-in
        if method.upper() != "POST" or not self._POST.fullmatch(url.partition("?")[0]):
            raise PermissionError("the account is read-only")
        response = super().request(method, url, **{**options, "allow_redirects": False})
        if response.status_code == 429:
            raise _Trouble("YouTube asks to slow down. Please try again in an hour.")
        if self._signed_in and response.status_code == 401:
            raise SignInExpired(why="YouTube refused it")
        if self._signed_in and _says_signed_out(response):
            raise SignInExpired(why="YouTube answered as if nobody was signed in")
        return response


def _says_signed_out(response: requests.Response) -> bool:
    """An ended sign-in isn't always refused: YouTube may answer with a visitor's page."""
    services = response.json().get("responseContext", {}).get("serviceTrackingParams") or []
    given = [p for s in services for p in s.get("params") or []]
    return {"key": "logged_in", "value": "0"} in given


class SecretFile:
    """The PC's store. The phone brings its own, on the Android Keystore."""

    def __init__(self, path: Path):
        self._path = path

    def load(self) -> bytes | None:
        try:
            return secrets.unlock(self._path.read_bytes(), _TAG, _PURPOSE)
        except FileNotFoundError:
            return None

    def save(self, secret: bytes) -> None:
        secrets.save(self._path, _TAG, _PURPOSE, secret)

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


class Account:
    def __init__(
        self,
        store: SecretStore | Path,
        components: Callable[[], Path | None] = lambda: None,
        *,
        pages: SecretStore | None = None,
        clock: Callable[[], float] = time.time,
        music: Callable[[SignIn], Any] | None = None,
        feed: Callable[[SignIn, str, int], list[dict[str, Any]]] | None = None,
    ):
        """`store` keeps the sign-in and `pages` the last pages; with a path for the first, both
        are files there. `components` says where a newer yt-dlp is. `feed` can be
        `feed_in_process`, for the phone. The rest is for tests."""
        self._browser: Path | None = None  # the files of the sign-in window's browser
        if isinstance(store, Path):
            self._browser = store.with_name(f"{store.stem}-browser")
            pages = pages or SecretFile(store.with_name(f"{store.stem}-pages{store.suffix}"))
            store = SecretFile(store)
        self._store, self._clock = store, clock
        self._pages = SavedPages(pages)
        self._reading: dict[Any, threading.Lock] = {}
        self._visitor: Any = None
        self.components = components
        self._make_music, self._feed = music or _music_client, feed or self._run_feed
        self._lock = threading.Lock()  # held only briefly, never while asking YouTube
        self._preparing = threading.Lock()
        self._browsing = threading.Lock()  # one window at a time uses the browser's files
        self._running: set[subprocess.Popen[bytes]] = set()
        self._window: subprocess.Popen[bytes] | None = None
        self._attempt = object()  # replaced when signing in starts or is cancelled
        self._client: Any = None
        self._sign_in: SignIn | None = None
        self._state = SIGNED_OUT
        self._history: list[tuple[float, str]] = []
        self._load()
        if self._state == SIGNED_OUT and self._browser:
            _delete(self._browser, tries=1)  # what was still open when they signed out

    @property
    def state(self) -> str:
        return self._state

    @property
    def name(self) -> str | None:
        return self._sign_in.name if self._sign_in else None

    @property
    def is_bound(self) -> bool:
        """Whether Google tied this sign-in to the window's browser, so that it ends often.
        The window asks for an ordinary one since 0.14.2."""
        s = self._sign_in
        return bool(s) and not s.firefox and any(n in s.cookies for n in _BOUND)

    @property
    def history(self) -> list[tuple[float, str]]:
        """When the sign-in began, ended and was renewed, and why. Oldest first."""
        with self._lock:
            return list(self._history)

    def _note(self, what: str) -> None:
        with self._lock:
            if self._sign_in is None or self._history and self._history[-1][1] == what:
                return
            self._remember(what)
            try:
                self._save(self._sign_in)
            except OSError as e:
                log.warning("the sign-in's history can't be saved: %s", type(e).__name__)

    def _remember(self, what: str) -> None:
        self._history = [*self._history, (self._clock(), what)][-_HISTORY:]

    # --- signing in and out -----------------------------------------------------------

    def sign_in(self, pasted: str) -> None:
        """With cookies or a copied request. The phone gives what its own window got."""
        attempt = self._begin()
        self._accept(parse_pasted(pasted), attempt)
        self._forget_browser()

    def sign_in_firefox(self) -> None:
        """Use whatever Firefox is signed in to, now and from here on."""
        attempt = self._begin()
        self._accept(_from_firefox(), attempt)
        self._forget_browser()

    def sign_in_window(self, checking: Callable[[], None] = lambda: None) -> None:
        """Let the person sign in on Google's page in a window of its own. Blocks until they are
        done with it. `checking` is called when only YouTube's answer is still missing."""
        attempt = self._begin()
        with self._browsing:
            try:
                if self._sign_in is None or self.is_bound:
                    # So that it doesn't know anybody. Or else Google would go on with the tied one.
                    _delete(self._browser)
                self._sign_in_window(attempt, checking)
            finally:
                if self._state == SIGNED_OUT:
                    _delete(self._browser)

    def _sign_in_window(self, attempt: object, checking: Callable[[], None]) -> None:
        answer = self._ask_window(attempt)
        status = answer.get("status")
        if status == WINDOW_CLOSED:
            raise SignInCancelled
        if status != WINDOW_SIGNED_IN:
            log.warning("the sign-in window ended: %s %s", status, answer.get("detail", ""))
            raise AccountError(
                _WINDOW_SAYS.get(status, "The sign-in window didn't work. Please try again.")
            )
        cookies = _clean(answer["cookies"])
        if not cookies.get(NEEDED):
            raise AccountError("The sign-in window didn't work. Please try again.")
        checking()
        self._accept(SignIn(cookies), attempt)

    def cancel_sign_in(self) -> None:
        """Doesn't block. An answer that still arrives is thrown away."""
        with self._lock:
            self._attempt = object()
            window, self._window = self._window, None
        if window:
            window.stdin.close()  # asks it to close, so that the browser can end properly
            late = threading.Timer(5, window.kill)
            late.daemon = True
            late.start()

    def _begin(self) -> object:
        self.cancel_sign_in()  # one at a time
        with self._lock:
            return self._attempt

    def _renewed(self) -> dict[str, str]:
        """The sign-in as the window's own browser renews it, like any browser does when it is
        opened again. Nothing is shown. Google decides whether that is enough."""
        with self._browsing:
            with self._lock:
                attempt = self._attempt
            answer = self._ask_window(attempt, quiet=True)
        if answer.get("status") == WINDOW_SIGNED_IN:
            cookies = _clean(answer["cookies"])
            if cookies.get(NEEDED):
                log.info("the YouTube sign-in was renewed")
                return cookies
        log.warning(
            "the YouTube sign-in wasn't renewed: %s %s", answer.get("status"), answer.get("detail")
        )
        if answer.get("status") in (WINDOW_CLOSED, WINDOW_MISSING):  # only the person can do it
            raise SignInExpired(why=answer.get("detail") or "the browser was closed")
        self._note(f"Not renewed, will try again: the browser was {answer.get('status')}")
        raise _Trouble("Your YouTube sign-in could not be renewed just now. Please try again.")

    def _forget_browser(self) -> None:
        """Doesn't block for long. What is still open is deleted a little later."""
        if self._browser is None:
            return
        _delete(self._browser, tries=1)
        if self._browser.exists():

            def later() -> None:
                with self._browsing:
                    if self._state == SIGNED_OUT or self._sign_in and self._sign_in.firefox:
                        _delete(self._browser)

            threading.Thread(target=later, name="forget browser", daemon=True).start()

    def _ask_window(self, attempt: object, quiet: bool = False) -> dict[str, Any]:
        self._browser.mkdir(parents=True, exist_ok=True)
        how = ["--renew"] if quiet else []
        process = subprocess.Popen(
            [python(), "-m", "tunelink.ui.signin_window", *how, str(self._browser)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._running.add(process)
        try:
            with self._lock:
                cancelled = self._attempt is not attempt
                if not cancelled:
                    self._window = process
            if cancelled:
                raise SignInCancelled
            if sys.platform == "win32" and not quiet:  # or it could open behind TuneLink
                import ctypes

                ctypes.windll.user32.AllowSetForegroundWindow(process.pid)
            out = process.stdout.read()
        finally:
            with self._lock:
                if self._window is process:
                    self._window = None
            process.kill()
            process.wait()
            self._running.discard(process)
        with self._lock:
            if self._attempt is not attempt:
                raise SignInCancelled
        try:
            return json.loads(out)
        except ValueError:  # it crashed
            return {"status": WINDOW_FAILED, "detail": f"exit code {process.returncode}"}

    def sign_out(self) -> None:
        """Forget everything about the account on this PC."""
        self.cancel_sign_in()
        with self._lock:
            self._sign_in = self._client = None
            self._state = SIGNED_OUT
            self._history = []
            self._store.clear()
            self._pages.clear()
        self.stop()
        self._forget_browser()

    def stop(self) -> None:
        """End what is running, for when the app closes."""
        for process in list(self._running):
            process.kill()

    def _accept(self, new: SignIn, attempt: object) -> None:
        """Keep a sign-in only once YouTube has answered to it."""
        with _explained():
            client = self._make_music(new)
            name = client.get_account_info()["accountName"]
        new = SignIn(new.cookies, new.channel, new.firefox, name)
        with self._lock:
            if self._attempt is not attempt:
                raise SignInCancelled
            self._pages.clear()  # they may be another account's
            self._sign_in, before = new, self._sign_in
            tied = ", but Google tied it to one browser, so it may end soon"
            self._remember("Signed in" + (tied if self.is_bound else ""))
            try:
                self._save(new)
            except BaseException:
                self._sign_in = before
                raise
            self._client, self._state = client, SIGNED_IN

    def _save(self, s: SignIn) -> None:
        stored = {"firefox": s.firefox, "name": s.name, "channel": s.channel}
        stored["history"] = self._history
        if not s.firefox:
            stored["cookies"] = s.cookies
        self._store.save(json.dumps(stored).encode())

    def _load(self) -> None:
        try:
            saved = self._store.load()
            if saved is None:
                return
            stored = json.loads(saved)
            self._sign_in = SignIn(
                stored.get("cookies") or {}, stored["channel"], stored["firefox"], stored["name"]
            )
            self._history = [(at, what) for at, what in stored.get("history", [])]
            self._state = SIGNED_IN
        except (OSError, secrets.Unreadable, ValueError, KeyError) as e:
            log.warning("the saved YouTube sign-in can't be opened: %s", type(e).__name__)
            self._state = EXPIRED

    # --- pages ------------------------------------------------------------------------

    def saved_home(self, source: Source) -> Saved[list[Shelf]] | None:
        """The last copy of `home`, whatever its age, and when it was read. Doesn't block."""
        with self._lock:
            return self._pages.home(source) if self._sign_in else None

    def saved_page(self, card: Card) -> Saved[Page] | None:
        """The last copy of `open`, whatever its age, and when it was read. Doesn't block."""
        with self._lock:
            return self._pages.page(card) if self._sign_in else None

    def home(self, source: Source, refresh: bool = False) -> list[Shelf]:
        """The person's mixes, playlists and, on YouTube Music, the other rows made for them.

        YouTube is asked only for a refresh, or when there is no copy from the last day."""
        work = self._music_home if source is Source.YOUTUBE_MUSIC else self._youtube_home
        return self._read(
            source,
            lambda: self._pages.home(source),
            lambda: self._with_sign_in(work, refresh),
            lambda shelves, at: self._pages.keep_home(source, shelves, at),
            refresh,
        )

    def open(self, card: Card, refresh: bool = False) -> Page:
        """A playlist or mix from `home`, from a copy on the same terms. Albums and artists are
        public: use `Catalog`."""
        if card.kind not in (Kind.PLAYLIST, Kind.MIX):
            raise ValueError(f"not an account page: {card.kind}")

        def ask() -> Page:
            tracks = None if card.id.startswith(_PERSONAL) else self._public_tracks(card)
            if not tracks:  # an empty one may be a private one
                tracks = self._with_sign_in(lambda c, s: self._tracks(card, c, s), refresh)
            return Page(card.title, card.subtitle, card.thumbnail_url, tracks)

        return self._read(
            (card.source, card.id),
            lambda: self._pages.page(card),
            ask,
            lambda page, at: self._pages.keep_page(card, page, at),
            refresh,
        )

    def _read(
        self,
        key: Any,
        find: Callable[[], Saved[Any] | None],
        ask: Callable[[], Any],
        keep: Callable[[Any, float], None],
        refresh: bool,
    ) -> Any:
        started = self._clock()
        with self._lock:
            one_at_a_time = self._reading.setdefault(key, threading.Lock())
        with one_at_a_time:  # a second press waits for the first and takes its answer
            with self._lock:
                s, saved = self._sign_in, find()
            now = self._clock()
            if s and saved and saved.is_fresh(now) and (not refresh or saved.at > started):
                return saved.content
            if s is None:
                raise self._not_signed_in()
            content = ask()
            with self._lock:
                if self._sign_in is s:  # not if they signed out or changed account meanwhile
                    keep(content, self._clock())
            return content

    def _public_tracks(self, card: Card) -> tuple[Track, ...] | None:
        """The songs as any visitor sees them, or None if YouTube doesn't show them."""
        try:
            with _explained():
                nobody = SignIn({})
                if self._visitor is None:
                    self._visitor = self._make_music(nobody)
                return self._tracks(card, self._visitor, nobody)
        except _Trouble:
            raise
        except AccountError:
            return None

    def _tracks(self, card: Card, client: Any, s: SignIn) -> tuple[Track, ...]:
        if card.source is Source.YOUTUBE:
            url = f"https://www.youtube.com/playlist?list={card.id}"
            if card.kind is Kind.PLAYLIST:
                return _videos(self._feed(s, url, MAX_PLAYLIST_TRACKS))
            if seed := _MIX_SEED.fullmatch(card.id):
                url = f"https://www.youtube.com/watch?v={seed[1]}&list={card.id}"
                return _videos(self._feed(s, url, MIX_TRACKS))
        if card.kind is Kind.MIX:
            found = client.get_watch_playlist(playlistId=card.id, limit=MIX_TRACKS)
            return tracks_from_music(map(_queued, found["tracks"]))
        found = client.get_playlist(card.id, limit=MAX_PLAYLIST_TRACKS)
        return tracks_from_music(found["tracks"])

    def _music_home(self, client: Any, _: SignIn) -> list[Shelf]:
        rows, mixes = [], {}
        for row in client.get_home(limit=_HOME_ROWS):
            contents = [c for c in row.get("contents") or [] if isinstance(c, dict)]
            cards = list(filter(None, map(_music_card, contents)))
            mixes |= {c.id: c for c in cards if c.kind is Kind.MIX}
            cards = tuple(c for c in cards if c.kind is not Kind.MIX)
            songs = tracks_from_music(c for c in contents if c.get("videoId"))
            if cards or songs:
                rows.append(Shelf(row.get("title") or "For you", cards, songs))
        playlists = map(_music_card, client.get_library_playlists(limit=None))
        return [*_own(mixes.values(), filter(None, playlists)), *rows]

    def _youtube_home(self, client: Any, s: SignIn) -> list[Shelf]:
        playlists = self._feed(s, "https://www.youtube.com/feed/playlists", 500)
        recommended = self._feed(s, "https://www.youtube.com/feed/recommended", _HOME_ENTRIES)
        if not playlists and not recommended:
            client.get_account_info()  # nothing at all: find out if the sign-in has ended
        saved = list(filter(None, map(_youtube_card, playlists)))
        listed = {c.id for c in saved}
        always = [("LL", "Liked videos"), ("WL", "Watch later")]
        fixed = [
            Card(Kind.PLAYLIST, id, title, source=Source.YOUTUBE)
            for id, title in always
            if id not in listed
        ]
        mixes = [c for c in map(_youtube_card, recommended) if c and c.kind is Kind.MIX]
        mixes += [c for c in saved if c.kind is Kind.MIX]
        return _own(mixes, [*fixed, *(c for c in saved if c.kind is Kind.PLAYLIST)])

    def lend(self, work: Callable[[str], T]) -> T:
        """Do something with the cookies, in the form of a cookie file. Only for `Fetcher`."""

        def run(_: Any, s: SignIn) -> T:
            try:
                return work(_cookie_file(s.cookies))
            except SignInEnded:
                raise SignInExpired(why="YouTube ended it while a song was loaded") from None

        return self._with_sign_in(run, refresh=False)

    def _not_signed_in(self) -> AccountError:
        if self._state == EXPIRED:
            return SignInExpired()
        return AccountError("You are not signed in to YouTube.")

    def _with_sign_in(self, work: Callable[[Any, SignIn], Any], refresh: bool) -> Any:
        """Do the work as the person. A browser renews its sign-in, so once it has ended for us,
        it is read again: from Firefox, or from the window's own browser. If that doesn't help,
        only a refresh or a new sign-in tries it again."""
        for renew in (False, True):
            s = self._sign_in
            if s is None:
                raise self._not_signed_in()
            if self._state == EXPIRED and not s.firefox and not refresh:
                raise SignInExpired
            try:
                with _explained():
                    client, used = self._ready(s, renew)
                    result = work(client, used)
                with self._lock:
                    if self._sign_in is s:
                        self._state = SIGNED_IN
                return result
            except SignInExpired as e:
                self._note(f"Ended: {e.why or 'no reason given'}")
                if not renew and (s.firefox or self._browser and self._browser.is_dir()):
                    continue
                with self._lock:
                    if self._sign_in is s:  # not if they signed in again or out meanwhile
                        self._state = EXPIRED
                raise

    def _ready(self, s: SignIn, renew: bool) -> tuple[Any, SignIn]:
        # Its own lock, because this can wait for the network and `saved_home` must not.
        with self._preparing:
            with self._lock:
                if self._sign_in is not s:
                    raise AccountError("You signed out meanwhile.")
                client = self._client
            if renew or not s.cookies:
                cookies = _from_firefox().cookies if s.firefox else self._renewed()
                s.cookies.clear()
                s.cookies.update(cookies)
                client = None
            if client is None:
                client = self._make_music(s)
            with self._lock:
                if self._sign_in is not s:
                    raise AccountError("You signed out meanwhile.")
                self._client = client
                if renew and not s.firefox:
                    self._remember("Renewed by TuneLink's own browser")
                    self._save(s)
            return client, s

    def renew(self, cookies: str) -> None:
        """For the phone, whose own window keeps the browser: the same sign-in, renewed there."""
        new = parse_pasted(cookies)
        with self._preparing, self._lock:
            if self._sign_in is None:
                raise self._not_signed_in()
            self._sign_in = SignIn(new.cookies, self._sign_in.channel, name=self._sign_in.name)
            self._client, self._state = None, SIGNED_IN
            self._remember("Renewed by TuneLink's own browser")
            self._save(self._sign_in)

    def not_renewed(self, why: str, ended: bool) -> None:
        """For the phone. Unless it has `ended`, the browser just couldn't tell, so the next
        question tries again."""
        self._note(f"Ended: {why}" if ended else f"Not renewed, will try again: {why}")
        with self._lock:
            if self._sign_in is not None:
                self._state = EXPIRED if ended else SIGNED_IN

    def _run_feed(self, s: SignIn, url: str, limit: int) -> list[dict[str, Any]]:
        folder = self.components()
        process = subprocess.Popen(
            [python(), "-m", "tunelink.media.feed", *([str(folder)] if folder else [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._running.add(process)
        try:
            request = _feed_request(s, url, limit)
            out, _ = process.communicate(json.dumps(request).encode(), timeout=_FEED_SECONDS)
        except subprocess.TimeoutExpired:
            raise _Trouble("YouTube took too long to answer. Please try again.") from None
        finally:
            process.kill()
            process.wait()
            self._running.discard(process)
        if process.returncode:
            raise _Trouble("YouTube's pages could not be read. Please try again.")
        return _entries(json.loads(out))


def feed_in_process(s: SignIn, url: str, limit: int) -> list[dict[str, Any]]:
    """For the phone, whose Python is already a program of its own: starts no second one."""
    from . import feed

    return _entries(feed.read(_feed_request(s, url, limit)))


def _feed_request(s: SignIn, url: str, limit: int) -> dict[str, Any]:
    return {"cookies": _cookie_file(s.cookies), "url": url, "limit": limit}


def _entries(answer: dict[str, Any]) -> list[dict[str, Any]]:
    if answer["ended"]:
        raise SignInExpired(why="YouTube ended it while a list was read")
    if answer["error"]:
        kind = _Trouble if answer["trouble"] else AccountError
        raise kind(f"YouTube's page could not be read: {answer['error']}")
    return answer["entries"]


@contextmanager
def _explained() -> Iterator[None]:
    """Turn any failure into a text for the person. The original stays out of the log, because
    ytmusicapi puts whole answers from the account into its errors."""
    try:
        yield
    except (AccountError, Cancelled, YtDlpError):
        raise
    except requests.RequestException:
        raise _Trouble("Can't reach YouTube. Check your internet connection.") from None
    except Exception as e:
        at = traceback.extract_tb(e.__traceback__)[-1]
        log.warning("account page: %s in %s line %s", type(e).__name__, at.name, at.lineno)
        raise AccountError(
            "YouTube's answer could not be understood. TuneLink updates itself for such changes,"
            " so restart it and try again later."
        ) from None


def _music_client(s: SignIn) -> Any:
    import ytmusicapi

    if not s.cookies:
        return ytmusicapi.YTMusic(requests_session=_ReadOnly(signed_in=False))
    headers = {
        "cookie": "; ".join(f"{k}={v}" for k, v in s.cookies.items()),
        "authorization": "SAPISIDHASH",  # says which kind of sign-in; signed anew each time
        "x-goog-authuser": "0",
    }
    if s.channel:
        headers["x-goog-pageid"] = s.channel
    raw = "\n".join(f"{k}: {v}" for k, v in headers.items())
    return ytmusicapi.YTMusic(
        ytmusicapi.setup(headers_raw=raw), requests_session=_ReadOnly(signed_in=True)
    )


def _cookie_file(cookies: dict[str, str]) -> str:
    lines = (
        f".youtube.com\tTRUE\t/\tTRUE\t2147483647\t{name}\t{value}"
        for name, value in cookies.items()
    )
    return "\n".join(["# Netscape HTTP Cookie File", *lines, ""])


def _own(mixes: Iterable[Card], playlists: Iterable[Card]) -> list[Shelf]:
    rows = (("Your mixes", mixes), ("Your playlists", playlists))
    shelves = (Shelf(title, tuple({c.id: c for c in cards}.values())) for title, cards in rows)
    return [s for s in shelves if s.cards]


def _is_mix(id: str) -> bool:
    return id.startswith("RD") and not id.startswith("RDCLAK")  # those are made by editors


def _music_card(r: dict[str, Any]) -> Card | None:
    """Something on the YouTube Music home page or in the library, if it opens as a page."""
    if r.get("videoId") or not r.get("title"):
        return None
    pictures = r.get("thumbnails") or []
    picture = pictures[-1].get("url") if pictures else None
    if id := r.get("playlistId"):
        if id == "SE":
            return None  # saved podcast episodes
        kind = Kind.MIX if _is_mix(id) else Kind.PLAYLIST
        return Card(kind, id, r["title"], r.get("description") or "", picture)
    id = r.get("browseId") or ""
    if id.startswith("MPREb"):
        artists = ", ".join(a["name"] for a in r.get("artists") or [] if a.get("name"))
        return Card(Kind.ALBUM, id, r["title"], artists or r.get("year") or "", picture)
    if id.startswith("UC"):
        return Card(Kind.ARTIST, id, r["title"], "Artist", picture)
    return None


def _youtube_card(e: dict[str, Any]) -> Card | None:
    id = e.get("id") or ""
    if e.get("ie_key") != "YoutubeTab" or not e.get("title") or id.startswith("UC"):
        return None
    kind = Kind.MIX if _is_mix(id) else Kind.PLAYLIST
    pictures = e.get("thumbnails") or []
    picture = pictures[-1]["url"] if pictures else None
    return Card(kind, id, e["title"], e.get("channel") or "", picture, Source.YOUTUBE)


def _videos(entries: list[dict[str, Any]]) -> tuple[Track, ...]:
    return tuple(filter(None, map(track_from_entry, entries)))


def _queued(r: dict[str, Any]) -> dict[str, Any]:
    """A song in a mix, in the form that ytmusicapi gives songs elsewhere."""
    seconds = 0
    for part in (r.get("length") or "0").split(":"):
        seconds = seconds * 60 + int(part)
    return {**r, "duration_seconds": seconds or None, "thumbnails": r.get("thumbnail")}
