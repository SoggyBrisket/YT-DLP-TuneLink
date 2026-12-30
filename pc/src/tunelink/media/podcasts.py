"""Watches podcast channels, downloads new episodes, and deletes them some time after they were
watched. Two threads: one looks, one downloads.

The rules, which the person was promised:
- the account is never used by itself, only when they press the button for one episode;
- an episode that wasn't watched is never deleted;
- when the room is used up, nothing more is downloaded, and they are told."""

from __future__ import annotations

import logging
import random
import re
import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from tunelink.core.podcasts import (
    DAY_MS,
    REAL_DATE,
    Channel,
    Episode,
    Kind,
    PodcastStore,
    Source,
    State,
)

from . import channels, video
from .channels import FeedError, FoundChannel, Playlist, Upload
from .fetch import Fetcher
from .video import Look, NotYet
from .ytdlp import Cancelled, PlaylistGone, SignInNeeded, YtDlp, YtDlpError

log = logging.getLogger(__name__)

CHECK_SECONDS = 1800.0
PAUSE_BETWEEN = 5.0  # seconds from one question to YouTube to the next
FEED_BROKEN_MS = 3 * 3_600_000  # then the channel's page is read instead
PAGE_EVERY_MS = 6 * 3_600_000
PAGE_LIMIT = 30  # videos that one question brings
WORDS_LIMIT = 900  # videos whose titles are looked through when the words are new
FIRST_READ_MS = 20 * 60_000  # until reading a channel's pages is tried again, before it worked once
PLAYLIST_TOP, PLAYLIST_LIMIT = 100, 5000  # a hundred with each question
MAX_LISTS = 10
JOIN_EVERY_MS, JOIN_WITHIN_MS = 2 * 3_600_000, 3 * DAY_MS
STILL_GOING_MS = 120 * DAY_MS
REFUSED_SECONDS = 3600.0
HOUR_MS = 3_600_000
SHORT_MS = 10 * 60_000
MAX_TRIES = 8
KEEP_DAYS = (7, 30)
ROOM_GB = (10, 1000)
SPARE_BYTES = 10**9  # of the disk that stays free
_OFFLINE = ("getaddrinfo", "urlopen error", "timed out", "transporterror", "network is unreachable",
            "connection", "unable to download api page")  # fmt: skip

_Read = dict[str, tuple[list[Upload], bool]]  # what `read_playlist` said, by the playlist's id
_CALLED_PODCAST = re.compile(r"podcast|full episodes", re.I)


@dataclass
class Settings:
    height: int = 1080
    keep_days: int = 14
    keep_days_since: int = 0  # ms; when that was chosen
    room_gb: int = 100
    leave_out_short: bool = True


def _is_member(channel: Channel, title: str) -> bool:
    """As far as the title says it."""
    if channel.kind is Kind.WORDS:
        return channel.has_words(title)
    return channel.kind is Kind.ALL


def _in_order(uploads: list[Upload], known: dict[str, Episode], now: int) -> list[Upload]:
    """Keeps what is below an episode with an exact date below it. "1 week ago" can be 13 days, so
    a rough date may be moved back, but no further than what YouTube said allows."""
    done, above = [], now
    for u in uploads:
        e = known.get(u.id)
        if e and not e.rough and e.published >= REAL_DATE:
            above = min(above, e.published)
        elif u.published is not None and u.published >= above:
            days = (now - u.published) / DAY_MS
            unit = next(
                (n for limit, n in ((1, 1 / 24), (7, 1), (30, 7), (365, 31)) if days < limit), 366
            )
            if u.published - above < unit * DAY_MS:
                above -= 1
                u = replace(u, published=above)
        done.append(u)
    return done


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
        known = self.store.known(channel_id)
        try:
            uploads = channels.read_feed(channel_id)
        except FeedError as e:
            log.info("a channel's feed failed: %s", e)
            if not channel.read_at:
                self._read(channel, FIRST_READ_MS)
            elif self.store.now() - channel.listed_at > FEED_BROKEN_MS:
                self._read(channel, PAGE_EVERY_MS)
            return
        fresh = [u for u in uploads if u.id not in known]
        whole, new = ([u for u in some if not u.is_short] for some in (uploads, fresh))
        for u in fresh:
            # Whether it is in a playlist is only known once that is read.
            member = _is_member(channel, u.title)
            self._add(channel, u, u.published, member and u.published >= channel.new_from, member)
        for u in uploads:
            if u.id in known:
                self.store.set_missing_date(u.id, u.published)
        self.store.set_listed(channel_id)
        self._tell(bool(fresh))
        if not channel.read_at:
            self._read(channel, FIRST_READ_MS)
        elif known and whole and len(new) == len(whole):
            # More came than the feed holds, perhaps because this PC was off for long.
            self._read(channel, 0 if channel.kind is Kind.PLAYLISTS else PAGE_EVERY_MS)
        elif channel.kind is Kind.PLAYLISTS:
            if new:
                self._read(channel, 0)
            elif self._may_still_join(channel):
                self._read(channel, JOIN_EVERY_MS)

    def _may_still_join(self, channel: Channel) -> bool:
        """Some channels put a video into their playlist hours after it appeared."""
        since = max(channel.new_from, self.store.now() - JOIN_WITHIN_MS)
        others = self.store.all_of(channel.id).values()
        return any(not e.member and e.published >= since for e in others)

    def _read(self, channel: Channel, wait_ms: int) -> None:
        """What the channel has, from its pages: at most once in `wait_ms`."""
        now = self.store.now()
        last = self._page_read.get(channel.id)
        if (last is not None and now - last < wait_ms) or now < self.refused_until:
            return
        self._page_read[channel.id] = now
        read: _Read = {}
        try:
            if channel.kind is Kind.PLAYLISTS:
                channel = self._without_removed(channel, read)
                if channel is None:
                    return
            if channel.kind is Kind.UNKNOWN:
                kind, sources, words = self._decide(channel, read)
                with self._lock:
                    now_is = self.store.channel(channel.id)
                    if now_is is None or now_is.kind is not Kind.UNKNOWN:
                        return  # the person has chosen meanwhile
                    self.store.set_kind(channel.id, kind, sources, words)
                channel = self.store.channel(channel.id)
                if channel is None:
                    return
            lists, sources = self._lists_of(channel, read)
        except YtDlpError as e:
            log.info("a channel's page failed: %s", e)
            if e.refused:
                self.leave_alone()
            return
        except Cancelled:
            return
        with self._lock:
            now_is = self.store.channel(channel.id)
            if now_is is None or (now_is.kind, now_is.words, now_is.sources, now_is.new_from) != (
                channel.kind, channel.words, channel.sources, channel.new_from
            ):  # fmt: skip
                return
            with self.store.together():
                more = self._take(channel, lists)
                self.store.set_read(channel.id, sources)
                self.store.set_listed(channel.id)
        if not channel.read_at:
            self._page_read.pop(channel.id, None)  # what comes right after it may be looked up
        self._tell(more)

    def _decide(self, channel: Channel, read: _Read) -> tuple[Kind, tuple[Source, ...], str]:
        """The channel's podcasts, as YouTube lists them. Else its one playlist that is called a
        podcast. Else the videos whose titles are counted. Else all. Playlists that have ended
        only count if there is nothing better."""
        found = channels.read_lists(self._ytdlp, channel.id, "podcasts")[:MAX_LISTS]
        podcasts = tuple(Source(p.id, p.name) for p in found)
        if any(self._goes_on(p, read) for p in podcasts):
            return Kind.PLAYLISTS, podcasts, ""
        podcasts = tuple(p for p in podcasts if p.id in read)
        self._rest()
        lists = channels.read_lists(self._ytdlp, channel.id, "playlists")
        named = [Source(p.id, p.name) for p in lists if _CALLED_PODCAST.search(p.name)]
        if len(named) == 1 and named[0] not in podcasts and self._goes_on(named[0], read):
            return Kind.PLAYLISTS, tuple(named), ""
        shows = []
        self._rest()
        for uploads in channels.read_page(self._ytdlp, channel.id, 2 * PAGE_LIMIT):
            newest = max((u.published or 0 for u in uploads), default=0)
            if newest >= self.store.now() - STILL_GOING_MS:
                long = [u for u in uploads if (u.duration_ms or 0) >= SHORT_MS]
                shows += channels.numbered(long)
        if shows:
            return Kind.WORDS, (), ", ".join(dict.fromkeys(shows))
        return (Kind.PLAYLISTS, podcasts, "") if podcasts else (Kind.ALL, (), "")

    def _rest(self) -> None:
        """Between two questions to YouTube."""
        if self._stopping.wait(PAUSE_BETWEEN):
            raise Cancelled

    def _goes_on(self, source: Source, read: _Read) -> bool:
        self._rest()
        try:
            read[source.id] = channels.read_playlist(self._ytdlp, source.id, PLAYLIST_LIMIT)
        except PlaylistGone:
            return False
        uploads, _ = read[source.id]
        newest = max((u.published or 0 for u in uploads), default=0)
        return newest >= self.store.now() - STILL_GOING_MS

    def _read_source(self, source: Source, first: bool, read: _Read) -> None:
        limit = PLAYLIST_TOP if source.grows_at_top and not first else PLAYLIST_LIMIT
        self._rest()
        read[source.id] = channels.read_playlist(self._ytdlp, source.id, limit)

    def _without_removed(self, channel: Channel, read: _Read) -> Channel | None:
        """Drops playlists that YouTube has removed. Without any left, its episodes have to be
        recognised again. Only if YouTube says so for that playlist, and shows the channel's others
        without it: any other failure passes. None if the person changed the channel meanwhile."""
        lost: list[Source] = []
        for source in channel.sources:
            try:
                self._read_source(source, not channel.read_at, read)
            except PlaylistGone as e:
                lost.append(source)
                error = e
        if not lost:
            return channel
        listed: set[str] = set()
        for tab in ("podcasts", "playlists"):
            self._rest()
            listed |= {p.id for p in channels.read_lists(self._ytdlp, channel.id, tab)}
        if any(s.id in listed for s in lost):
            raise error
        left = tuple(s for s in channel.sources if s not in lost)
        with self._lock:
            now_is = self.store.channel(channel.id)
            if now_is is None or (now_is.sources, now_is.new_from) != (
                channel.sources, channel.new_from
            ):  # fmt: skip
                return None
            log.info("%d of a channel's playlists are gone, %d are left", len(lost), len(left))
            self.store.note_gone(channel.id, [s.name for s in lost])
            if left:
                self.store.set_read(channel.id, left)
            else:
                self.store.forget_playlists(channel.id)
        self.on_change()
        return self.store.channel(channel.id)

    def _lists_of(
        self, channel: Channel, read: _Read
    ) -> tuple[list[list[Upload]], tuple[Source, ...]]:
        """`read`: playlists that were read a moment ago, to decide."""
        first = not channel.read_at
        if channel.kind is not Kind.PLAYLISTS:
            many = WORDS_LIMIT if channel.kind is Kind.WORDS else 2 * PAGE_LIMIT
            limit = many if first else PAGE_LIMIT
            self._rest()
            return channels.read_page(self._ytdlp, channel.id, limit), ()
        lists, sources = [], []
        for source in channel.sources:
            if source.id not in read:
                self._read_source(source, first, read)
            uploads, at_top = read[source.id]
            lists.append(uploads)
            sources.append(replace(source, grows_at_top=at_top))
        return lists, tuple(sources)

    def _take(self, channel: Channel, lists: list[list[Upload]]) -> bool:
        """Adds what is new, and sorts what is known into episodes and others."""
        now, known, seen, more = self.store.now(), self.store.all_of(channel.id), set(), False
        for uploads in lists:
            at = next((n for n, u in enumerate(uploads) if u.id in known), None)
            for n, u in enumerate(_in_order(uploads, known, now)):
                if u.id in seen:
                    continue
                seen.add(u.id)
                member = channel.kind is Kind.PLAYLISTS or (
                    _is_member(channel, u.title)
                    and not u.is_short
                    and not self._is_short(u.duration_ms)
                )
                if e := known.get(u.id):
                    more |= self._sort_in(channel, e, u, member)
                    continue
                published = u.published
                if published is not None:
                    is_new = published >= channel.new_from
                else:  # YouTube said no dates: it is new if it stands above one that is known
                    is_new = bool(channel.read_at) and at is not None and n < at
                    published = now - n * 1000 if is_new else 1000 - n
                more |= self._add(channel, u, published, is_new and member, member)
        if not channel.read_at:
            for e in known.values():
                if e.id not in seen:
                    self._sort_in(channel, e, None, _is_member(channel, e.title))
        return more

    def _sort_in(self, channel: Channel, e: Episode, u: Upload | None, member: bool) -> bool:
        """True if it is to be downloaded now."""
        values = {}
        if u and u.published is not None and (e.rough or e.published < REAL_DATE):
            values = {"published": u.published, "rough": u.is_rough}
        if u and u.duration_ms and not e.duration_ms:
            values["duration_ms"] = u.duration_ms
        starts = False
        if member != e.member:
            values["member"] = member
            published = values.get("published", e.published)
            if member and e.state is State.KNOWN and published >= channel.new_from:
                starts = not self._is_short(values.get("duration_ms", e.duration_ms))
                values |= {"state": State.WANTED} if starts else {}
            elif not member and e.state in (State.WANTED, State.STUCK) and not e.by_hand:
                values |= {"state": State.KNOWN, "problem": "", "needs_account": False}
                if cancel := self._cancel.get(e.id):
                    cancel.set()
        if values:
            self.store.change(e.id, **values)
        return starts

    def _add(self, channel: Channel, u: Upload, published: int, wanted: bool, member: bool) -> bool:
        if wanted and (u.is_short or self._is_short(u.duration_ms)):
            wanted = False
        if u.is_short and self.settings.leave_out_short:
            return False
        state = State.WANTED if wanted else State.KNOWN
        picture = f"https://i.ytimg.com/vi/{u.id}/mqdefault.jpg"
        return self.store.add(
            Episode(
                u.id,
                channel.id,
                u.title,
                published,
                picture,
                u.duration_ms,
                state,
                member=member,
                rough=u.is_rough and u.published is not None,
            )  # fmt: skip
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
        self._page_read.pop(found.id, None)
        self._look_now.set()
        self.on_change()
        return added

    def lists_of(self, channel_id: str) -> tuple[list[Playlist], list[Playlist]]:
        """The channel's podcasts, and its other playlists."""
        pods = channels.read_lists(self._ytdlp, channel_id, "podcasts")
        ids = {p.id for p in pods}
        lists = channels.read_lists(self._ytdlp, channel_id, "playlists")
        return pods, [p for p in lists if p.id not in ids]

    def choose(
        self, channel_id: str, kind: Kind, sources: Iterable[Source] = (), words: str = ""
    ) -> None:
        """The person says which videos are episodes. What was downloaded stays."""
        with self._lock:
            self.store.set_kind(channel_id, kind, sources, words, chosen=True)
            self._due.pop(channel_id, None)
            self._page_read.pop(channel_id, None)
        self.refused_until = 0
        self._look_now.set()
        self.on_change()

    def confirm(self, channel_id: str) -> None:
        """The person is fine with what was decided."""
        self.store.confirm_kind(channel_id)
        self.on_change()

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
        short = values.get("leave_out_short", self.settings.leave_out_short)
        if short != self.settings.leave_out_short:
            for channel in self.store.channels():
                self.store.read_again(channel.id)
                self._due.pop(channel.id, None)
                self._page_read.pop(channel.id, None)
            self._look_now.set()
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
