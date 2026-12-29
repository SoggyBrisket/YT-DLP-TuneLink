"""The account pages as they were last read, so that opening one again asks YouTube nothing.

They are personal. They stay on this device, encrypted, apart from the library that syncs, and
go when the person signs out.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Generic, Protocol, TypeVar

from tunelink.core import secrets
from tunelink.core.model import Track

from .pages import Card, Kind, Page, Shelf
from .service import Source

log = logging.getLogger(__name__)
T = TypeVar("T")

MAX_AGE = 24 * 3600  # YouTube makes new mixes about once a day
_MAX_PAGES = 30  # opened playlists and mixes; the oldest go first


class SecretStore(Protocol):
    """Keeps one secret between runs. What it gets has to be stored encrypted."""

    def load(self) -> bytes | None:
        """What was saved, or None if nothing was. Raises `secrets.Unreadable` if it is lost."""

    def save(self, secret: bytes) -> None: ...

    def clear(self) -> None: ...


@dataclass(frozen=True)
class Saved(Generic[T]):
    content: T
    at: float  # when it was read from YouTube, in seconds as time.time() gives

    def is_fresh(self, now: float) -> bool:
        return 0 <= now - self.at < MAX_AGE  # below 0 if the clock was set back


class SavedPages:
    """Not safe for several threads by itself: `Account` holds its lock around every call."""

    def __init__(self, store: SecretStore | None):
        self._store = store
        self._pages: dict[str, dict[str, Any]] = {}
        try:
            self._pages = json.loads((store and store.load()) or b"{}")
        except (OSError, secrets.Unreadable, ValueError) as e:
            log.warning("the saved account pages can't be opened: %s", type(e).__name__)

    def home(self, source: Source) -> Saved[list[Shelf]] | None:
        return self._get(_home_key(source), lambda d: [_shelf(s) for s in d])

    def page(self, card: Card) -> Saved[Page] | None:
        return self._get(_page_key(card), lambda d: _page(card, d))

    def keep_home(self, source: Source, shelves: list[Shelf], at: float) -> None:
        self._put(_home_key(source), [_shelf_data(s) for s in shelves], at)

    def keep_page(self, card: Card, page: Page, at: float) -> None:
        self._put(_page_key(card), [_track_data(t) for t in page.tracks], at)

    def clear(self) -> None:
        self._pages = {}
        if self._store:
            self._store.clear()

    def _get(self, key: str, read: Any) -> Saved[Any] | None:
        try:
            saved = self._pages[key]
            return Saved(read(saved["content"]), saved["at"])
        except (KeyError, TypeError, ValueError):
            return None  # not there, or from another version of the app

    def _put(self, key: str, content: Any, at: float) -> None:
        self._pages[key] = {"at": at, "content": content}
        pages = [k for k in self._pages if k.startswith("page ")]
        for old in sorted(pages, key=lambda k: self._pages[k]["at"])[:-_MAX_PAGES]:
            del self._pages[old]
        if self._store:
            try:
                self._store.save(json.dumps(self._pages).encode())
            except OSError as e:  # a full disk must not hide a page that was read
                log.warning("the account pages could not be saved: %s", type(e).__name__)


def _home_key(source: Source) -> str:
    return f"home {source.name}"


def _page_key(card: Card) -> str:
    return f"page {card.source.name} {card.id}"


def _track_data(t: Track) -> dict[str, Any]:
    return {"id": t.id, **t.to_fields()}


def _track(d: dict[str, Any]) -> Track:
    return Track.from_fields(d["id"], d)


def _card_data(c: Card) -> list[Any]:
    return [c.kind.name, c.id, c.title, c.subtitle, c.thumbnail_url, c.source.name]


def _card(d: list[Any]) -> Card:
    kind, id, title, subtitle, picture, source = d
    return Card(Kind[kind], id, title, subtitle, picture, Source[source])


def _shelf_data(s: Shelf) -> dict[str, Any]:
    return {
        "title": s.title,
        "cards": [_card_data(c) for c in s.cards],
        "tracks": [_track_data(t) for t in s.tracks],
    }


def _shelf(d: dict[str, Any]) -> Shelf:
    return Shelf(d["title"], tuple(map(_card, d["cards"])), tuple(map(_track, d["tracks"])))


def _page(card: Card, tracks: list[dict[str, Any]]) -> Page:
    return Page(card.title, card.subtitle, card.thumbnail_url, tuple(map(_track, tracks)))
