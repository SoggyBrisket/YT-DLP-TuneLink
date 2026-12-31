"""Asks Radio Browser (https://www.radio-browser.info) for stations, and only for what is looked at.

Its data is in the public domain and anybody can add to it, so nothing in it is trusted."""

from __future__ import annotations

import ipaddress
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from urllib.parse import quote, urlencode, urlsplit

from atlas import distance_km
from PySide6.QtCore import QObject, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

SERVERS = "all.api.radio-browser.info", "de1.api.radio-browser.info", "fi1.api.radio-browser.info"
MOST = 500  # stations in one answer
KEEP = 3600  # seconds
AGENT = b"TuneLink-WorldRadio/1.0"
MAX_ANSWER = 8_000_000
TIMEOUT = 15_000


@dataclass(frozen=True)
class Station:
    id: str
    name: str
    url: str
    code: str  # of the country
    state: str
    x: float | None  # degrees; None if nobody has put it on the map
    y: float | None
    about: str  # what it plays, and in which quality


def is_public(url: object) -> bool:
    """An address on the internet, not one inside the person's own home."""
    if not isinstance(url, str) or len(url) > 2000:
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        parts.port  # noqa: B018 - it raises an error if it is no number
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or parts.username is not None:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".lan", ".home", ".internal", ".arpa"))


def _text(value: object, most: int) -> str:
    return " ".join(value.split())[:most] if isinstance(value, str) else ""


def station(raw: object) -> Station | None:
    if not isinstance(raw, dict):
        return None
    id, name = _text(raw.get("stationuuid"), 40), _text(raw.get("name"), 120)
    url = raw.get("url_resolved") or raw.get("url")
    if not id or not name or not is_public(url):
        return None
    x, y = raw.get("geo_long"), raw.get("geo_lat")
    good = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y))
    if not good or not (-180 <= x <= 180 and -90 <= y <= 90) or x == y == 0:
        x = y = None
    tags = ", ".join(t.strip() for t in _text(raw.get("tags"), 300).split(",")[:3] if t.strip())
    rate = raw.get("bitrate")
    kbit = f"{rate} kbit/s" if type(rate) is int and 0 < rate < 10_000 else ""
    about = " · ".join(p for p in (tags, _text(raw.get("language"), 40), kbit) if p)
    code = _text(raw.get("countrycode"), 2).upper()
    return Station(id, name, url, code, _text(raw.get("state"), 80), x, y, about)


def stations(answer: object) -> list[Station]:
    """Many are entered twice: only the more popular one stays."""
    made, seen = [], set()
    for raw in answer if isinstance(answer, list) else []:
        s = station(raw)
        if s and s.url not in seen and (s.name.lower(), s.code) not in seen:
            seen |= {s.url, (s.name.lower(), s.code)}
            made.append(s)
    return made


def saved(raw: object) -> Station | None:
    """One that asdict() made for the settings."""
    try:
        s = Station(**raw)
    except TypeError:
        return None
    return s if is_public(s.url) else None


__all__ = ["Directory", "Station", "asdict", "saved"]


class Directory(QObject):
    def __init__(self, parent: QObject | None = None, base: str = "https://{}"):
        super().__init__(parent)
        self._net = QNetworkAccessManager(self)
        self._net.setTransferTimeout(TIMEOUT)
        self._base, self._server = base, 0
        self._areas: list[tuple[float, float, float, float, bool]] = []  # x, y, km, when, whole
        self._lists: dict[str, tuple[float, list[Station]]] = {}
        self._reply: dict[str, QNetworkReply] = {}  # by its kind: a new one replaces it

    def _get(self, kind: str, path: str, done: Callable, failed: Callable, tries: int = 0) -> None:
        if old := self._reply.pop(kind, None):
            old.abort()
        url = self._base.format(SERVERS[self._server]) + path
        request = QNetworkRequest(QUrl.fromEncoded(url.encode()))
        request.setRawHeader(b"User-Agent", AGENT)
        reply = self._reply[kind] = self._net.get(request)

        def progress(got: int, _all: int) -> None:
            if got > MAX_ANSWER:
                reply.abort()

        def finished() -> None:
            reply.deleteLater()
            if self._reply.get(kind) is not reply:
                return  # something newer was asked
            del self._reply[kind]
            answer = None
            if reply.error() == QNetworkReply.NetworkError.NoError:
                try:
                    answer = json.loads(reply.readAll().data())
                except (ValueError, RecursionError):
                    pass
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if isinstance(answer, (list, dict)):
                done(answer)
            elif status == 429:
                failed("The station directory wants a pause. Try again in a few minutes.")
            elif tries + 1 < len(SERVERS):
                self._server = (self._server + 1) % len(SERVERS)
                self._get(kind, path, done, failed, tries + 1)
            else:
                failed("The station directory can't be reached. Try again later.")

        reply.downloadProgress.connect(progress)
        reply.finished.connect(finished)

    def stop(self, kind: str) -> None:
        if old := self._reply.pop(kind, None):
            old.abort()

    def _search(self, kind: str, done: Callable, failed: Callable, **wanted) -> None:
        wanted = {"hidebroken": "true", "order": "clickcount", "reverse": "true", **wanted}
        path = "/json/stations/search?" + urlencode(wanted, quote_via=quote)
        self._get(kind, path, done, failed)

    # --- what the map asks --------------------------------------------------------------

    def countries(self, done: Callable, failed: Callable) -> None:
        def read(answer: object) -> None:
            counts = {}
            for c in answer if isinstance(answer, list) else []:
                code, n = (
                    (c.get("iso_3166_1"), c.get("stationcount")) if isinstance(c, dict) else ("", 0)
                )
                if isinstance(code, str) and len(code) == 2 and type(n) is int and n > 0:
                    counts[code.upper()] = counts.get(code.upper(), 0) + n
            done(counts)

        self._get("countries", "/json/countries?hidebroken=true", read, failed)

    def knows(self, x: float, y: float, km: float) -> bool:
        """Whether an earlier answer already covers this part."""
        now = time.monotonic()
        self._areas = [a for a in self._areas if now - a[3] < KEEP]
        return any(
            distance_km(x, y, ax, ay) + km <= akm + 1
            if whole
            # The most popular ones of about the same part would be the same again.
            else distance_km(x, y, ax, ay) < km / 5 and 0.7 < km / akm < 1.3
            for ax, ay, akm, _, whole in self._areas
        )

    def around(self, x: float, y: float, km: float, done: Callable, failed: Callable) -> bool:
        """The most popular stations in a circle. False if nothing has to be asked."""
        if self.knows(x, y, km):
            self.stop("around")
            return False

        def read(answer: object) -> None:
            whole = isinstance(answer, list) and len(answer) < MOST
            self._areas.append((x, y, km, time.monotonic(), whole))
            done(stations(answer))

        self._search("around", read, failed, has_geo_info="true", geo_lat=round(y, 3),
                     geo_long=round(x, 3), geo_distance=round(km * 1000), limit=MOST)  # fmt: skip
        return True

    def _list(self, key: str, done: Callable, failed: Callable, **wanted) -> None:
        when, known = self._lists.get(key, (-KEEP, []))
        if time.monotonic() - when < KEEP:
            self.stop("list")
            done(known)
            return

        def read(answer: object) -> None:
            self._lists[key] = time.monotonic(), stations(answer)
            done(self._lists[key][1])

        self._search("list", read, failed, **wanted)

    def of_country(self, code: str, done: Callable, failed: Callable) -> None:
        """Also those that aren't on the map, which are most of them."""
        self._list(f"country {code}", done, failed, countrycode=code, limit=200)

    def named(self, words: str, done: Callable, failed: Callable) -> None:
        self._list(f"name {words.lower()}", done, failed, name=words, limit=100)

    def count_click(self, s: Station) -> None:
        """The directory asks for this. Its order by popularity comes from it."""
        self._get("click", f"/json/url/{quote(s.id, safe='')}", lambda _: None, lambda _: None, 9)
