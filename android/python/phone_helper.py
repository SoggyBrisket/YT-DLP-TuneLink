"""Runs the PC's search, download and account code on the phone.

The app starts this with the Python inside youtubedl-android and talks to it in lines of JSON over
stdin and stdout. The first line holds the settings. After that:

    app:    {"id": 1, "op": "search", "args": {...}}      {"id": 1, "op": "cancel"}
    helper: {"id": 1, "progress": [done, total]}, then {"id": 1, "result": ...}
            or {"id": 1, "error": "text for the person", "kind": "failed", "cancelled",
             "expired", "refused" or "resting"}; refused: YouTube would refuse the next song too;
             resting: the account may be used again in "seconds". "sign_in": signing in would help
            {"keep": "sign_in", "value": "<base64>" or null}: keep it encrypted, or forget it.
            The same for "pages", the last pages of the account.

The sign-in passes through here, so nothing may write these lines to a log.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TextIO

from tunelink.core import secrets
from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track
from tunelink.media.account import Account, AccountError, SignInExpired, feed_in_process
from tunelink.media.fetch import Fetcher, Resting, checked_most
from tunelink.media.finder import Finder, Found
from tunelink.media.incoming import CantImport, read_song
from tunelink.media.pages import Card, Catalog, Kind, Page, Shelf
from tunelink.media.saved_pages import Saved
from tunelink.media.service import (
    MIME_BY_SUFFIX,
    MediaService,
    Source,
    download_with,
    watch_url,
)
from tunelink.media.songlist import SongIndex, SongListError, all_songs
from tunelink.media.translate import TranslateError, translate
from tunelink.media.ytdlp import Cancelled, YtDlp, YtDlpError


class Store:
    """The app keeps these bytes, encrypted with a key that can't leave the phone."""

    def __init__(self, name: str, settings: dict[str, Any], send: Callable[[dict[str, Any]], None]):
        self._name, self._send = name, send
        self._saved, self._lost = settings.get(name), bool(settings.get(f"{name}_lost"))

    def load(self) -> bytes | None:
        if self._lost:
            raise secrets.Unreadable("the phone can't open it any more")
        return base64.b64decode(self._saved) if self._saved else None

    def save(self, secret: bytes) -> None:
        self._send({"keep": self._name, "value": base64.b64encode(secret).decode()})

    def clear(self) -> None:
        self._send({"keep": self._name, "value": None})


class Helper:
    def __init__(self, out: TextIO, settings: dict[str, Any], **parts: Any):
        """`parts` replaces the pieces that need the internet, for tests."""
        self._out = out
        self._write_lock = threading.Lock()
        self._cancelled: dict[int, threading.Event] = {}
        ytdlp = parts.get("ytdlp") or YtDlp(
            lambda: settings["ytdlp"], lambda: _signed_in_args(settings["ytdlp"])
        )
        music = parts.get("ytmusic")
        self._ytdlp = ytdlp
        self._media = MediaService(None, ytdlp, music)  # the app itself keeps the files
        self._catalog = Catalog(ytdlp, music)
        self._finder = parts.get("finder") or Finder()
        self._translate = parts.get("translate") or translate
        sign_in, pages = (Store(name, settings, self._send) for name in ("sign_in", "pages"))
        self._account = Account(sign_in, pages=pages, feed=feed_in_process)
        self._fetcher = Fetcher(ytdlp, self._account)
        # Downloads take long, so they must not keep a search waiting.
        self._downloads = ThreadPoolExecutor(2)
        self._plays = ThreadPoolExecutor(2)  # someone is waiting to hear these
        self._others = ThreadPoolExecutor(4)

    def serve(self, lines: TextIO) -> None:
        """Until the app closes its end."""
        for line in lines:
            message = json.loads(line)
            id, op = message["id"], message["op"]
            if op == "cancel":
                if event := self._cancelled.get(id):
                    event.set()
                continue
            self._cancelled[id] = threading.Event()
            pool = {"download": self._downloads, "play": self._plays}.get(op, self._others)
            pool.submit(self._answer, id, op, message.get("args") or {})
        self._catalog.stop()

    def _answer(self, id: int, op: str, args: dict[str, Any]) -> None:
        cancel = self._cancelled[id]
        try:
            if cancel.is_set():
                raise Cancelled
            result = getattr(self, f"_do_{op}")(id, cancel, **args)
            answer = {"id": id, "result": result}
        except Cancelled:
            answer = {"id": id, "error": "Cancelled", "kind": "cancelled"}
        except SignInExpired as e:
            answer = {"id": id, "error": str(e), "kind": "expired"}
        except (AccountError, CantImport, SongListError, TranslateError, YtDlpError) as e:
            kind = "refused" if getattr(e, "refused", False) else "failed"
            answer = {"id": id, "error": str(e), "kind": kind}
            if getattr(e, "sign_in", False):
                answer["sign_in"] = True
            if isinstance(e, Resting):
                answer |= {"kind": "resting", "seconds": math.ceil(e.seconds)}
        except Exception as e:  # noqa: BLE001 - its text could hold an answer from the account, so leave it out
            text = f"Something went wrong ({type(e).__name__}). Please try again."
            answer = {"id": id, "error": text, "kind": "failed"}
        finally:
            del self._cancelled[id]
        self._send(answer)

    def _send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message)
        with self._write_lock:
            self._out.write(line + "\n")
            self._out.flush()

    # --- what the app can ask -----------------------------------------------------------

    def _do_search(self, _id, _cancel, query: str, source: str, limit: int = 30) -> Any:
        return [_track(t) for t in self._media.search(query, Source[source], limit)]

    def _do_shelves(self, _id, _cancel, query: str) -> Any:
        return [_shelf(s) for s in self._catalog.search(query)]

    def _do_open(self, _id, _cancel, card: dict[str, Any], own: bool, refresh: bool) -> Any:
        c = _to_card(card)
        if not _is_own(c, own):
            return {"content": _page(self._catalog.open(c)), "at": None}
        page = self._account.open(c, refresh)
        saved = self._account.saved_page(c)
        return {"content": _page(page), "at": _millis(saved)}

    def _do_songs(self, id, cancel, card: dict[str, Any]) -> Any:
        """Everything of an artist or on an album. Never uses the sign-in."""

        def progress(read: int, total: int | None) -> None:
            self._send({"id": id, "progress": [read, total]})

        found = all_songs(self._catalog, _to_card(card), progress, cancel)
        songs = [{"track": _track(s.track), "others": s.others} for s in found.songs]
        return {"songs": songs, "unread": found.unread}

    def _do_saved_page(self, _id, _cancel, card: dict[str, Any], own: bool) -> Any:
        c = _to_card(card)
        saved = self._account.saved_page(c) if _is_own(c, own) else None
        return saved and {"content": _page(saved.content), "at": _millis(saved)}

    def _allow(self, songs_an_hour: int) -> None:
        self._fetcher.uses_account = songs_an_hour > 0
        self._fetcher.most = checked_most(songs_an_hour)

    def _do_play(self, id, cancel, track: dict[str, Any], folder: str, account: int) -> Any:
        """Only the sound, in a file that can be read while it grows."""
        self._allow(account)

        def progress(done: int, total: int | None) -> None:
            self._send({"id": id, "progress": [done, total]})

        def wait(seconds: float) -> None:
            self._send({"id": id, "wait": round(seconds * 1000)})

        url = watch_url(_to_track(track).video_id)
        path = self._fetcher.download_audio(
            url, Path(folder), progress, cancel, live=True, on_wait=wait
        )
        return {"path": str(path)}

    def _do_download(
        self,
        id,
        cancel,
        track: dict[str, Any],
        folder: str,
        lrclib: bool,
        account: int,
        have: str | None = None,
    ) -> Any:
        """`account`: how many songs an hour may use it. Some of them are left for playing.
        `have`: its sound, if it was just played. Then YouTube isn't asked for it again."""
        song = _to_track(track)
        self._allow(account)

        def progress(done: int, total: int | None) -> None:
            self._send({"id": id, "progress": [done, total]})

        path, found = download_with(
            lambda: Path(have)
            if have
            else self._fetcher.download_audio(
                watch_url(song.video_id), Path(folder), progress, cancel, to_keep=True
            ),
            lambda: self._finder.find(song, lrclib=lrclib),
        )
        mime = MIME_BY_SUFFIX.get(path.suffix.lower())
        if mime is None:
            raise YtDlpError(f"unexpected audio type {path.suffix}")
        return {"path": str(path), "mime": mime, "extras": found and _found(found)}

    def _do_extras(self, _id, _cancel, track: dict[str, Any], need: list[str], lrclib: bool) -> Any:
        return _found(self._finder.find(_to_track(track), need, lrclib))

    def _do_translate(self, _id, _cancel, lines: list[str], to: str) -> Any:
        return self._translate(lines, to)

    def _do_read_file(self, _id, _cancel, path: str, name: str) -> Any:
        """A music file that the person already has. Its cover is put beside it."""
        file = Path(path)
        song = read_song(file, name)
        cover = file.with_name("cover") if song.cover else None
        if cover:
            cover.write_bytes(song.cover)
        return {
            "track": _track(song.track),
            "mime": song.mime,
            "cover": cover and str(cover),
            "lyrics": _lyrics(song.lyrics),
            "apple_lossless": song.apple_lossless,
        }

    def _do_same_song(
        self, _id, _cancel, track: dict[str, Any], candidates: list[dict[str, Any]]
    ) -> Any:
        same = SongIndex(map(_to_track, candidates)).find(_to_track(track))
        return same and same.id

    def _do_version(self, _id, _cancel) -> Any:
        return self._ytdlp.version()

    def _do_account(self, _id=None, _cancel=None) -> Any:
        history = [[int(at * 1000), what] for at, what in self._account.history]
        return {"state": self._account.state, "name": self._account.name, "history": history}

    def _do_sign_in(self, _id, _cancel, cookies: str) -> Any:
        self._account.sign_in(cookies)
        return self._do_account()

    def _do_renew(self, _id, _cancel, cookies: str) -> Any:
        self._account.renew(cookies)
        return self._do_account()

    def _do_not_renewed(self, _id, _cancel, why: str, ended: bool) -> Any:
        self._account.not_renewed(why, ended)
        return self._do_account()

    def _do_sign_out(self, _id, _cancel) -> Any:
        self._account.sign_out()
        return self._do_account()

    # These two use the sign-in at most once a day, unless the person asks for a refresh. Call them only
    # when the person opens that page: docs/account.md, "When the sign-in is used".
    def _do_home(self, _id, _cancel, source: str, refresh: bool) -> Any:
        shelves = self._account.home(Source[source], refresh)
        saved = self._account.saved_home(Source[source])
        return {"content": [_shelf(s) for s in shelves], "at": _millis(saved)}

    def _do_saved_home(self, _id, _cancel, source: str) -> Any:
        saved = self._account.saved_home(Source[source])
        return saved and {"content": [_shelf(s) for s in saved.content], "at": _millis(saved)}


def _signed_in_args(ytdlp: list[str]) -> list[str]:
    """The same Python and arguments. It finds yt-dlp itself on PYTHONPATH."""
    python, _, *args = ytdlp
    return [python, "-m", "tunelink.media.signed_in", "", *args]


def _millis(saved: Saved | None) -> int | None:
    return round(saved.at * 1000) if saved else None


def _is_own(c: Card, own: bool) -> bool:
    """Albums and artists are public, so they never need the account."""
    return own and c.kind in (Kind.PLAYLIST, Kind.MIX)


def _track(t: Track) -> dict[str, Any]:
    return {"id": t.id, **t.to_fields()}


def _to_track(t: dict[str, Any]) -> Track:
    return Track.from_fields(t["id"], t)


def _found(f: Found) -> dict[str, Any]:
    return {
        "track": _track(f.track),
        "cover": base64.b64encode(f.cover).decode() if f.cover else None,
        "lyrics": _lyrics(f.lyrics),
        "looked": sorted(f.looked),
    }


def _lyrics(found: Lyrics | None) -> dict[str, Any] | None:
    return found and {"text": found.text, "timed": found.timed, "source": found.source}


def _card(c: Card) -> dict[str, Any]:
    return {
        "kind": c.kind.name,
        "id": c.id,
        "title": c.title,
        "subtitle": c.subtitle,
        "thumbnail_url": c.thumbnail_url,
        "source": c.source.name,
    }


def _to_card(c: dict[str, Any]) -> Card:
    return Card(
        Kind[c["kind"]], c["id"], c["title"], c["subtitle"], c["thumbnail_url"], Source[c["source"]]
    )


def _shelf(s: Shelf) -> dict[str, Any]:
    tracks = [_track(t) for t in s.tracks]
    return {"title": s.title, "cards": [_card(c) for c in s.cards], "tracks": tracks}


def _page(p: Page) -> dict[str, Any]:
    return {
        "title": p.title,
        "subtitle": p.subtitle,
        "thumbnail_url": p.thumbnail_url,
        "tracks": [_track(t) for t in p.tracks],
        "shelves": [_shelf(s) for s in p.shelves],
    }


def main() -> None:
    logging.disable()  # nobody reads it, and it must never hold anything from the account
    out = sys.stdout
    sys.stdout = sys.stderr  # a stray print must not end up between the answers
    settings = json.loads(sys.stdin.readline())
    Helper(out, settings).serve(sys.stdin)


if __name__ == "__main__":
    main()
