"""Uses Wi-Fi beside Bluetooth while it is there, and Bluetooth alone when it is not.
A phone that came in over the network itself (listener.py) needs no second link.

Each link is a complete LinkSession of its own. A copy moves between them at the boundary of a
range, and continues the same partial file, so changing links can't damage a song.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tunelink.core.model import LocalFile
from tunelink.core.store import Store
from tunelink.link import session as link
from tunelink.link.secure import HANDSHAKE_SECONDS, HandshakeFailed, Identity
from tunelink.link.session import LinkSession
from tunelink.link.stream import StreamClosed
from tunelink.media.service import MediaFolder

from .dial import WifiStream, dial, read_offer

log = logging.getLogger(__name__)

FIRST_RETRY_SECONDS = 30.0
MAX_RETRY_SECONDS = 600.0
UNPAIR_SECONDS = 5.0
JOIN_SECONDS = 1.0


@dataclass
class _Phone:
    first: LinkSession | None = None  # over Bluetooth, or over the network if `network`
    network: bool = False
    wifi: LinkSession | None = None
    dialing: threading.Thread | None = None
    opening: WifiStream | None = None  # connected, but not yet proven to be the phone
    next_try: float = 0.0
    retry: float = FIRST_RETRY_SECONDS


class _Stop:
    """Looks like an Event to fetch_file. Set when cancelled, or when another link is better."""

    def __init__(self, cancel: threading.Event | None, moved: Callable[[], bool]):
        self._cancel, self._moved = cancel, moved

    def cancelled(self) -> bool:
        return self._cancel is not None and self._cancel.is_set()

    def is_set(self) -> bool:
        return self.cancelled() or self._moved()


class WifiLinks:
    """Both callbacks may run on any thread, and must not block.

    on_change(peer_key): a Wi-Fi link opened or closed.
    on_library_changed(peer_key): the phone said so over Wi-Fi.
    on_remote(peer_key, message): from the phone's remote control, over any link.
    """

    def __init__(
        self,
        identity: Identity,
        store: Store,
        media: MediaFolder,
        name: str,
        on_change: Callable[[bytes], None] = lambda peer_key: None,
        on_library_changed: Callable[[bytes], None] = lambda peer_key: None,
        on_remote: Callable[[bytes, dict[str, Any]], None] = lambda peer_key, message: None,
    ):
        self._identity, self._store, self._media, self._name = identity, store, media, name
        self._on_change, self._on_library_changed = on_change, on_library_changed
        self._on_remote = on_remote
        self._enabled = False
        self._lock = threading.Lock()  # never held while calling a session or a callback
        self._phones: dict[bytes, _Phone] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, on: bool) -> None:
        if not on:
            self._stop()
            return
        with self._lock:
            self._enabled = True
            for phone in self._phones.values():
                phone.next_try, phone.retry = 0.0, FIRST_RETRY_SECONDS

    def close(self) -> None:
        """Turn off, and return once no thread from here uses the store any more."""
        sessions, dialing = self._stop()
        for thread in (*sessions, *dialing):
            thread.join(JOIN_SECONDS)

    def _stop(self) -> tuple[list[LinkSession], list[threading.Thread]]:
        with self._lock:
            self._enabled = False
            phones = list(self._phones.values())
            sessions = [p.wifi for p in phones if p.wifi]
            opening = [p.opening for p in phones if p.opening]
            # One still waiting to connect needs no wait: it stops before it touches the store.
            dialing = [p.dialing for p in phones if p.opening and p.dialing]
        for each in (*opening, *sessions):
            each.close()
        return sessions, dialing

    def attach(self, session: LinkSession, network: bool = False) -> None:
        """Tell this about a link that the phone opened, over Bluetooth or the home network: after
        setting its callbacks, before starting it."""
        key = session.peer.static_key
        with self._lock:
            phone = self._phones.setdefault(key, _Phone())
            phone.first, phone.network = session, network
            others = [(k, p.wifi) for k, p in self._phones.items() if k != key and p.wifi]
        for other_key, wifi in others:  # a device paired afresh has a new key
            if self._store.peer_by_key(other_key) is None:
                wifi.close()
        session.on_wifi = lambda message: self._on_message(key, session, message)
        session.on_remote = lambda message: self._on_remote(key, message)
        self._watch(key, session)

    def best(self, peer_key: bytes) -> LinkSession | None:
        with self._lock:
            phone = self._phones.get(peer_key)
            links = (phone.wifi, phone.first) if phone else ()
        return next((s for s in links if s is not None and not s.closed), None)

    def on_wifi(self, peer_key: bytes) -> bool:
        with self._lock:
            phone = self._phones.get(peer_key)
            links = (phone.wifi, phone.first if phone.network else None) if phone else ()
        return any(s is not None and not s.closed for s in links)

    def unpair(self, peer_key: bytes) -> None:
        """Forget the device now. It is told over every link, which are soon cut either way."""
        self._store.remove_peer(peer_key)  # first, so that a dial in progress is refused
        with self._lock:
            phone = self._phones.pop(peer_key, _Phone())
            opening = phone.opening
        if opening is not None:
            opening.close()
        for session in (phone.wifi, phone.first):
            if session is not None:
                _later(UNPAIR_SECONDS, session.close)
                threading.Thread(target=session.unpair, name="unpair", daemon=True).start()

    def fetch_file(
        self,
        peer_key: bytes,
        f: LocalFile,
        on_progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> LocalFile | None:
        """LinkSession.fetch_file, over whichever link is best at each moment."""
        self._ask_for_wifi(peer_key)
        while True:
            session = self.best(peer_key)
            if session is None:
                raise StreamClosed("not connected")

            def moved(using: LinkSession = session) -> bool:
                return self.best(peer_key) is not using

            stop = _Stop(cancel, moved)
            try:
                done = session.fetch_file(f, on_progress, stop)
            except StreamClosed:
                if not session.closed:  # it answers pings but not requests
                    with self._lock:
                        phone = self._phones.get(peer_key)
                        is_wifi = phone is not None and phone.wifi is session
                    if not is_wifi:
                        raise
                    session.close()
                if self.best(peer_key) is None:
                    raise
                continue
            if done is not None or stop.cancelled():
                return done

    def _ask_for_wifi(self, peer_key: bytes) -> None:
        now = time.monotonic()
        with self._lock:
            phone = self._phones.get(peer_key)
            if not self._enabled or phone is None or phone.dialing or now < phone.next_try:
                return
            if phone.network or (phone.wifi is not None and not phone.wifi.closed):
                return
            phone.next_try = now + phone.retry
            phone.retry = min(phone.retry * 2, MAX_RETRY_SECONDS)
            first = phone.first
        if first is not None and not first.closed:
            first.send_wifi({"t": "wifi.want"})

    def _on_message(self, key: bytes, source: LinkSession, message: dict[str, Any]) -> None:
        if message["t"] != "wifi.offer":
            return
        hosts, port = read_offer(message)
        with self._lock:
            phone = self._phones.get(key)
            if not self._enabled or phone is None or phone.dialing or not hosts:
                return
            args = (key, phone, source, hosts, port)
            phone.dialing = threading.Thread(target=self._dial, args=args, name="wifi", daemon=True)
            phone.dialing.start()

    def _dial(
        self, key: bytes, phone: _Phone, source: LinkSession, hosts: list[str], port: int
    ) -> None:
        opened = False
        try:
            for host in hosts:
                if session := self._join(key, phone, source, host, port):
                    opened = self._adopt(key, phone, source, session)
                    break
        except Exception:
            log.exception("opening the Wi-Fi link failed")
        finally:
            with self._lock:
                phone.dialing = phone.opening = None
        if opened:
            self._on_change(key)

    def _join(
        self, key: bytes, phone: _Phone, source: LinkSession, host: str, port: int
    ) -> LinkSession | None:
        stream = dial(host, port) if self._enabled else None
        if stream is None:
            return None
        with self._lock:
            wanted = self._enabled and self._phones.get(key) is phone
            if wanted:
                phone.opening = stream
        if not wanted:
            stream.close()
            return None
        limit = _later(HANDSHAKE_SECONDS, stream.close)  # the handshake's own limit is per read
        try:
            return link.connect(
                stream, self._identity, self._store, self._media, self._name, source.peer
            )
        except HandshakeFailed as e:
            log.info("the device at the phone's Wi-Fi address was not the phone: %s", e)
            return None
        finally:
            limit.cancel()

    def _adopt(self, key: bytes, phone: _Phone, source: LinkSession, session: LinkSession) -> bool:
        session.on_library_changed = lambda: self._on_library_changed(key)
        session.on_wifi = lambda message: self._on_message(key, session, message)
        session.on_remote = lambda message: self._on_remote(key, message)
        self._watch(key, session)
        paired = self._store.peer_by_key(key) is not None
        with self._lock:
            wanted = self._enabled and paired and self._phones.get(key) is phone
            if wanted:
                old, phone.wifi = phone.wifi, session
                phone.next_try, phone.retry = 0.0, FIRST_RETRY_SECONDS
        if not wanted:
            session.close()
            return False
        session.start()
        if old is not None:
            old.close()
        return True

    def _watch(self, key: bytes, session: LinkSession) -> None:
        then = session.on_closed

        def closed() -> None:
            with self._lock:
                phone = self._phones.get(key)
                was_wifi = phone is not None and phone.wifi is session
                if was_wifi:
                    phone.wifi = None
                others = [phone.wifi, phone.first] if phone else []
            if self._store.peer_by_key(key) is None:  # losing the pairing ends every link
                for other in others:
                    if other is not None and other is not session:
                        other.close()
            if was_wifi:
                self._on_change(key)
            then()

        session.on_closed = closed


def _later(seconds: float, action: Callable[[], None]) -> threading.Timer:
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.start()
    return timer
