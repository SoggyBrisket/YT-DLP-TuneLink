"""Watches podcast channels, downloads new episodes, and deletes them some time after they were
watched. Two threads: one looks, one downloads.

The rules, which the person was promised:
- the account is never used by itself, only when they press the button for one episode;
- an episode that wasn't watched is never deleted;
- when the room is used up, nothing more is downloaded, and they are told."""

from __future__ import annotations

import logging
import random
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from tunelink.core.podcasts import DAY_MS, Episode, PodcastStore, State

from . import channels, video
from .channels import FeedError, FoundChannel, Upload
from .fetch import Fetcher
from .video import Look, NotYet
from .ytdlp import Cancelled, SignInNeeded, YtDlp, YtDlpError

log = logging.getLogger(__name__)

CHECK_SECONDS = 1800.0
PAUSE_BETWEEN = 5.0  # seconds from one question to YouTube to the next
FEED_BROKEN_MS = 3 * 3_600_000  # then the channel's page is read instead
PAGE_EVERY_MS = 6 * 3_600_000
PAGE_LIMIT = 30
REFUSED_SECONDS = 3600.0
HOUR_MS = 3_600_000
SHORT_MS = 10 * 60_000
MAX_TRIES = 8
KEEP_DAYS = (7, 30)
ROOM_GB = (10, 1000)
SPARE_BYTES = 10**9  # of the disk that stays free
_OFFLINE = ("getaddrinfo", "urlopen error", "timed out", "transporterror", "network is unreachable",
            "connection", "unable to download api page")  # fmt: skip


@dataclass
class Settings:
    height: int = 1080
    keep_days: int = 14
    keep_days_since: int = 0  # ms; when that was chosen
    room_gb: int = 100
    leave_out_short: bool = True


def video_url(id: str) -> str:
    return f"https://www.youtube.com/watch?v={id}"


class _Files:
    """Finished episodes, and a folder for each that is on its way."""

    def __init__(self, root: Path):
        self.root = root
        self.incoming = root / "incoming"
        self.incoming.mkdir(parents=True, exist_ok=True)

    def path(self, id: str) -> Path:
        return self.root / f"{id}.mp4"  # ids are checked before they are stored

    def forget(self, id: str) -> None:
        shutil.rmtree(self.incoming / id, ignore_errors=True)

    def tidy(self, wanted: set[str]) -> None:
        for folder in self.incoming.iterdir():
            if folder.name not in wanted:
                shutil.rmtree(folder, ignore_errors=True)


class Podcasts:
    """The callbacks run on any thread and must not block.

    on_change(): channels, episodes or what is going on
    on_progress(id): a download went on
    on_arrived(episode): a new one can be watched
    on_full(): the room is used up"""

    def __init__(self, store: PodcastStore, root: Path, ytdlp: YtDlp, fetcher: Fetcher):
        self.store, self._ytdlp, self._fetcher = store, ytdlp, fetcher
        self._files = _Files(root)
        self.settings = Settings()
        self.on_change: Callable[[], None] = lambda: None
        self.on_progress: Callable[[str], None] = lambda id: None
        self.on_arrived: Callable[[Episode], None] = lambda episode: None
        self.on_full: Callable[[], None] = lambda: None
        # Whether songs that the person waits for are being asked for one after the other.
        self.songs_first: Callable[[], bool] = lambda: False
        self.playing: str | None = None  # an episode that must not be deleted now
        self.progress: dict[str, float] = {}  # of downloads that run, 0 to 1
        self.is_full = False
        self.refused_until = 0  # ms; YouTube wants to be left alone
        self._lock = threading.RLock()  # between a finished download and what the person does
        self._stopping = threading.Event()
        self._look_now, self._get_now = threading.Event(), threading.Event()
        self._cancel: dict[str, threading.Event] = {}
        self._needs: dict[str, int] = {}  # bytes, once YouTube has said it
        self._due: dict[str, float] = {}  # when a channel is looked at next, in ms
        self._page_read: dict[str, int] = {}
        self._threads: list[threading.Thread] = []

    # --- running --------------------------------------------------------------------

    def start(self) -> None:
        self._files.tidy({e.id for e in self.store.episodes() if e.state is State.WANTED})
        for work, name in ((self._look, "podcast channels"), (self._get, "podcast downloads")):
            thread = threading.Thread(target=work, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stopping.set()
        self._look_now.set()
        self._get_now.set()
        with self._lock:
            for cancel in self._cancel.values():
                cancel.set()

    def join(self) -> None:
        for thread in self._threads:
            thread.join(10)

    def _wait(self, event: threading.Event, seconds: float) -> None:
        event.wait(seconds)
        event.clear()

    # --- looking for episodes -------------------------------------------------------

    def _look(self) -> None:
        while not self._stopping.is_set():
            try:
                self.clean_up()
                for channel in self.store.channels():
                    if self._stopping.is_set():
                        return
                    if self._due.get(channel.id, 0) <= self.store.now():
                        self.check(channel.id)
                        self._stopping.wait(PAUSE_BETWEEN)
            except Exception:
                if self._stopping.is_set():
                    return
                log.exception("looking for episodes failed")
            self._wait(self._look_now, 30)

    def check_soon(self) -> None:
        """Because the person asked."""
        self._due.clear()
        self._look_now.set()

    def check(self, channel_id: str) -> None:
        channel = self.store.channel(channel_id)
        if channel is None:
            return
        wait = CHECK_SECONDS * random.uniform(0.9, 1.1)
        self._due[channel_id] = self.store.now() + wait * 1000
        first = not channel.listed_at
        known = self.store.known(channel_id)
        try:
            uploads = channels.read_feed(channel_id)
        except FeedError as e:
            log.info("a channel's feed failed: %s", e)
            broken_since = channel.listed_at
            if self.store.now() - broken_since > FEED_BROKEN_MS:
                self._read_page(channel_id, known, first)
            return
        fresh = [u for u in uploads if u.id not in known]
        if known and uploads and len(fresh) == len(uploads):
            # More came than the feed holds, perhaps because this PC was off for long.
            self._read_page(channel_id, known, first)
        for u in fresh:
            is_new = not first and u.published >= channel.added_at
            self._add(channel_id, u, u.published, is_new and not u.is_short)
        for u in uploads:
            if u.id in known:
                self.store.set_missing_date(u.id, u.published)
        self.store.set_listed(channel_id)
        self._tell(bool(fresh))

    def _read_page(self, channel_id: str, known: set[str], first: bool) -> None:
        """Without dates, an episode is new if it stands above one that is known."""
        now = self.store.now()
        if now - self._page_read.get(channel_id, 0) < PAGE_EVERY_MS or now < self.refused_until:
            return
        self._page_read[channel_id] = now
        try:
            lists = channels.read_page(self._ytdlp, channel_id, PAGE_LIMIT)
        except YtDlpError as e:
            log.info("a channel's page failed: %s", e)
            if e.refused:
                self.leave_alone()
            return
        except Cancelled:
            return
        added = False
        for uploads in lists:
            at = next((n for n, u in enumerate(uploads) if u.id in known), None)
            if first:
                at = None  # also when an episode outlived the channel, which is back now
            elif at is None:
                continue  # can't tell, and the feed will
            for n, u in enumerate(uploads):
                if u.id not in known:
                    is_new = at is not None and n < at
                    # Keeps them in the page's order.
                    added |= self._add(
                        channel_id, u, now - n * 1000 if is_new else 1000 - n, is_new
                    )
        self.store.set_listed(channel_id)
        self._tell(added)

    def _add(self, channel_id: str, u: Upload, published: int, wanted: bool) -> bool:
        if wanted and self._is_short(u.duration_ms):
            wanted = False
        if u.is_short and self.settings.leave_out_short:
            return False
        state = State.WANTED if wanted else State.KNOWN
        picture = f"https://i.ytimg.com/vi/{u.id}/mqdefault.jpg"
        return self.store.add(
            Episode(u.id, channel_id, u.title, published, picture, u.duration_ms, state)
        )

    def _is_short(self, duration_ms: int | None) -> bool:
        short = duration_ms is not None and duration_ms < SHORT_MS
        return self.settings.leave_out_short and short

    def _tell(self, more: bool) -> None:
        if more:
            self._get_now.set()
        self.on_change()

    # --- channels -------------------------------------------------------------------

    def find(self, text: str) -> list[FoundChannel]:
        return channels.find(self._ytdlp, text)

    def add_channel(self, found: FoundChannel) -> bool:
        added = self.store.add_channel(found.id, found.name, found.picture)
        self._due.pop(found.id, None)
        self._look_now.set()
        self.on_change()
        return added

    def remove_channel(self, id: str) -> None:
        with self._lock:
            for e in self.store.episodes():
                if e.channel_id == id and e.id in self._cancel:
                    self._cancel[e.id].set()
            self.store.remove_channel(id)
        self.on_change()

    # --- downloading ----------------------------------------------------------------

    def _get(self) -> None:
        while not self._stopping.is_set():
            try:
                episode = self._next()
                if episode:
                    self._fetch(episode)
                    self._stopping.wait(PAUSE_BETWEEN)
                    continue
            except Exception:
                if self._stopping.is_set():
                    return
                log.exception("getting an episode failed")
            self._wait(self._get_now, 60)

    def _next(self) -> Episode | None:
        if self.store.now() < self.refused_until:
            return None
        episode = self.store.next_wanted()
        if episode and not episode.by_hand and self.songs_first():
            return None
        if episode and self.is_full and not self._has_room(self._needs.get(episode.id, 0)):
            return None  # so that YouTube isn't asked again and again
        return episode

    def leave_alone(self) -> None:
        """YouTube refused, here or for a song, so nothing is asked by itself for a while."""
        self.refused_until = self.store.now() + int(REFUSED_SECONDS * 1000)

    def _has_room(self, need: int) -> bool:
        within = self.store.used() + need <= self.settings.room_gb * 10**9
        # While they are joined, the parts and the result are both there.
        free = shutil.disk_usage(self._files.root).free
        room = within and free >= 2 * need + SPARE_BYTES
        if room:
            if self.is_full:
                self.is_full = False
                self.on_change()
        elif not self.is_full:
            self.is_full = True
            self.on_change()
            self.on_full()
        return room

    def _begin(self, id: str) -> threading.Event | None:
        """None if it is running, or no longer wanted."""
        with self._lock:
            now = self.store.episode(id)
            if now is None or now.state is State.HERE or id in self._cancel:
                return None
            self._cancel[id] = cancel = threading.Event()
            if self._stopping.is_set():
                cancel.set()
            self.progress[id] = 0.0
        self.on_change()
        return cancel

    def _end(self, id: str) -> None:
        with self._lock:
            self._cancel.pop(id, None)
            self.progress.pop(id, None)
            e = self.store.episode(id)
            if e is None or e.state in (State.KNOWN, State.HERE):
                self._files.forget(id)
        self.on_change()

    def _on_bytes(self, id: str) -> Callable[[int, int | None], None]:
        def step(done: int, total: int | None) -> None:
            part = min(done / total, 0.99) if total else 0.0
            if part - self.progress.get(id, 0) >= 0.01:
                self.progress[id] = part
                self.on_progress(id)

        return step

    def _fetch(self, e: Episode) -> None:
        cancel = self._begin(e.id)
        if cancel is None:
            return
        try:
            folder = self._files.incoming / e.id
            folder.mkdir(exist_ok=True)
            found = video.look(self._ytdlp, video_url(e.id), folder, self.settings.height, cancel)
            if not self._wants(e, found):
                return
            need = found.choice.size if found.choice else 0
            self._needs[e.id] = need
            if not self._has_room(need):
                return
            path = video.download(self._ytdlp, found, folder, self._on_bytes(e.id), cancel)
            self._arrived(e.id, path, found.duration_ms, cancel)
        except Cancelled:
            pass
        except NotYet as later:
            self.store.change(e.id, next_try=self.store.now() + (12 if later.days else 1) * HOUR_MS)
        except Exception as error:
            self._failed(e, error)
        finally:
            self._end(e.id)

    def _wants(self, e: Episode, found: Look) -> bool:
        values = {"duration_ms": found.duration_ms or e.duration_ms}
        if found.title:
            values["title"] = found.title[: channels.MAX_TITLE]
        over = found.live not in ("is_live", "is_upcoming", "post_live")
        if found.live == "post_live" and e.tries >= 24:
            over = True  # YouTube normally has the whole of it within hours
        if not over:
            next_try = self.store.now() + HOUR_MS
            self.store.change(e.id, next_try=next_try, tries=e.tries + 1)
            return False
        self.store.change(e.id, **values)
        if not e.by_hand and self._is_short(found.duration_ms):
            self.store.change(e.id, state=State.KNOWN)
            self._files.forget(e.id)
            return False
        return True

    def _arrived(
        self, id: str, path: Path, duration_ms: int | None, cancel: threading.Event
    ) -> None:
        with self._lock:
            if cancel.is_set() or self.store.episode(id) is None:
                raise Cancelled
            size = path.stat().st_size
            path.replace(self._files.path(id))
            length = {"duration_ms": duration_ms} if duration_ms else {}
            self.store.change(
                id, state=State.HERE, problem="", needs_account=False, tries=0, next_try=0,
                size=size, arrived_at=self.store.now(), **length,
            )  # fmt: skip
            self._needs.pop(id, None)
            here = self.store.episode(id)
        self.on_arrived(here)

    def _failed(self, e: Episode, error: Exception) -> None:
        if not isinstance(error, (YtDlpError, OSError)):
            log.exception("an episode failed")
        text = _of_episode(error)
        now = self.store.now()
        refused = getattr(error, "refused", False)
        if refused:
            self.leave_alone()
        needs_account = isinstance(error, SignInNeeded)
        if needs_account and not refused:
            self.store.change(e.id, state=State.STUCK, problem=text, needs_account=True)
            return
        if refused or any(sign in str(error).lower() for sign in _OFFLINE):
            tries, wait = e.tries, HOUR_MS if refused else HOUR_MS // 6
        else:
            tries = e.tries + 1
            wait = min(6 * HOUR_MS, HOUR_MS // 6 * 2**tries)
        self.store.change(
            e.id, problem=text, needs_account=needs_account, tries=tries, next_try=now + wait,
            state=State.STUCK if tries >= MAX_TRIES else State.WANTED,
        )  # fmt: skip

    # --- what the person can do -----------------------------------------------------

    def path(self, id: str) -> Path | None:
        """None if it isn't here, also when somebody has deleted the file."""
        path = self._files.path(id)
        if path.is_file():
            return path
        e = self.store.episode(id)
        if e and e.state is State.HERE:
            self.store.change(id, state=State.KNOWN, size=0)
            self.on_change()
        return None

    @property
    def folder(self) -> Path:
        return self._files.root

    def is_running(self, id: str) -> bool:
        return id in self._cancel

    def get(self, id: str) -> None:
        """Download it, or try again now."""
        e = self.store.episode(id)
        again = {"position_ms": 0} if e and e.watched_at is not None else {}  # to be seen anew
        self.store.change(
            id, state=State.WANTED, by_hand=True, next_try=0, tries=0, problem="",
            needs_account=False, watched_at=None, **again,
        )  # fmt: skip
        self.refused_until = 0
        self._get_now.set()
        self.on_change()

    def get_signed_in(self, id: str) -> None:
        """Blocks. With the account, for this one episode, because the person pressed the button."""
        cancel = self._begin(id)
        if cancel is None:
            return
        try:
            folder = self._files.incoming / id
            folder.mkdir(exist_ok=True)
            if not self._has_room(self._needs.get(id, 0)):
                raise YtDlpError("There is no room for more episodes")

            def work(cookies: str) -> Path:
                url, height = video_url(id), self.settings.height
                step = self._on_bytes(id)
                return video.download_signed_in(
                    self._ytdlp, url, folder, height, cookies, step, cancel
                )

            path = self._fetcher.with_account(
                "YouTube wants a sign-in.", work, cancel, to_keep=True
            )
            self._arrived(id, path, video.duration_ms(path), cancel)
        except Cancelled:
            pass
        except Exception as error:
            text = _of_episode(error)
            self.store.change(id, state=State.STUCK, problem=text)
            raise
        finally:
            self._end(id)

    def stop_getting(self, id: str) -> None:
        with self._lock:
            if cancel := self._cancel.get(id):
                cancel.set()
            e = self.store.episode(id)
            if e and e.state is not State.HERE:
                self.store.change(id, state=State.KNOWN, problem="", needs_account=False)
        self.on_change()

    def set_position(self, id: str, ms: int) -> bool:
        """True if it counts as watched from now on."""
        e = self.store.episode(id)
        if e is None:
            return False
        self.store.change(id, position_ms=max(0, ms))
        # Only when it gets there: past it, the person may have said that it isn't watched.
        if e.watched_at is None and e.watched_from and e.position_ms < e.watched_from <= ms:
            self.set_watched(id, True)
            return True
        return False

    def set_watched(self, id: str, watched: bool) -> None:
        self.store.change(id, watched_at=self.store.now() if watched else None)
        self.on_change()

    def set_keep(self, id: str, keep: bool) -> None:
        e = self.store.episode(id)
        # No longer kept, a watched one gets its days again. It could be due long ago.
        again = (
            {} if keep or e is None or e.watched_at is None else {"watched_at": self.store.now()}
        )
        self.store.change(id, keep=keep, **again)
        self.on_change()

    def goes_at(self, e: Episode) -> int | None:
        """When it is deleted, in ms."""
        if e.state is not State.HERE or e.keep or e.watched_at is None:
            return None
        return max(e.watched_at + self.settings.keep_days * DAY_MS, self._not_before)

    @property
    def _not_before(self) -> int:
        """Moving the slider by accident must not delete anything at once."""
        return self.settings.keep_days_since + DAY_MS

    def delete(self, id: str) -> bool:
        """Removes the file and keeps the entry. False if the file is in use."""
        with self._lock:
            try:
                self._files.path(id).unlink(missing_ok=True)
            except OSError as e:
                log.info("an episode can't be deleted now: %s", type(e).__name__)
                return False
            self.store.change(id, state=State.KNOWN, size=0, keep=False)
            if (e := self.store.episode(id)) and self.store.channel(e.channel_id) is None:
                self.store.drop(id)
        self._get_now.set()  # there may be room again
        self.on_change()
        return True

    def clean_up(self) -> None:
        for e in self.store.finished_with(self.settings.keep_days, self._not_before):
            with self._lock:
                now = self.store.episode(e.id)  # deleting the others took a while
                due = self.goes_at(now) if now else None
                if due is not None and due <= self.store.now() and e.id != self.playing:
                    self.delete(e.id)

    def set_settings(self, **values: int | bool) -> None:
        if values.get("keep_days", self.settings.keep_days) != self.settings.keep_days:
            values["keep_days_since"] = self.store.now()
        self.settings = replace(self.settings, **values)
        self._get_now.set()
        self.on_change()


def _of_episode(error: Exception) -> str:
    """The messages for songs, about an episode."""
    if not isinstance(error, YtDlpError) and not str(error).startswith("You"):
        return "Something went wrong on this PC. TuneLink's log says more."
    text = error.why if isinstance(error, SignInNeeded) else str(error)
    for song, episode in (("this song", "this episode"), ("This song", "This episode"),
                          ("more songs", "more downloads")):  # fmt: skip
        text = text.replace(song, episode)
    return text
