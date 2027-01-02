"""Keeps the links to paired devices: pairing, automatic library sync, copying and streaming.

The user interface calls this from the window's thread. Slow work happens on threads owned here,
and on_event is called from those threads, so the interface must pass it on to its own.
Nothing here knows about Bluetooth: listeners hand over streams, and tests use a socket pair.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from tunelink.core.model import LocalFile, Peer, Removals
from tunelink.core.score import LOWEST
from tunelink.core.store import InvalidRecord, LargeRemoval, PullAgain, Store
from tunelink.media.service import MediaFolder
from tunelink.wifi import WifiLinks, WifiStream

from . import keys
from .pairing import PairingDesk, PairingOffer
from .secure import HandshakeFailed, Identity
from .session import LinkSession, ProtocolError, RemoteError, listen
from .stream import ByteStream, StreamClosed

log = logging.getLogger(__name__)

MAX_HANDSHAKES = 4  # strangers in radio range can open connections, so limit the work they cause
HANDSHAKE_LIMIT_SECONDS = 25  # for all of it; the handshake's own timeout is per read
CHECK_SECONDS = 1.0  # how often to look for changes made on this device
QUIET_SECONDS = 60.0  # how long the device may wait to hear about covers and lyrics found here
RETRY_SECONDS = 30.0  # after an unexpected error while syncing
PLAYING_SECONDS = 3.0  # an automatic copy waits until a device has asked for no music this long
WIFI = "wifi"  # names of settings
NETWORK = "network"
NETWORK_PORT = "network_port"
COPY_SAVED = "copy_saved"


class Listener(Protocol):
    """What waits for devices to connect: tunelink.first.BluetoothListener, or a stand-in."""

    address: str | None
    state: Any  # an enum: STARTING, READY, OFF, UNSUPPORTED or CLOSED

    def start(self) -> None: ...
    def close(self) -> None: ...
    def set_discoverable(self, on: bool) -> None: ...


ListenerFactory = Callable[[Callable[[ByteStream], None], Callable[[Any], None]], Listener]


class Network(Protocol):
    """What waits on the home network: tunelink.wifi.NetworkListener, or a stand-in."""

    addresses: tuple[str, ...]
    state: Any  # an enum: READY, OFF or NO_NETWORK

    def start(self) -> None: ...
    def close(self) -> None: ...


# Takes the two callbacks of a Listener, the port to use again, and what to tell a new port.
NetworkFactory = Callable[
    [Callable[[ByteStream], None], Callable[[Any], None], int | None, Callable[[int], None]],
    Network,
]


@dataclass(frozen=True)
class CopyState:
    """Copying songs from a device to this one."""

    song: int  # which one is being copied, from 1
    songs: int
    done: int = 0  # bytes of this song
    size: int = 0


@dataclass(frozen=True)
class DeviceState:
    peer: Peer
    connected: bool = False
    wifi: bool = False  # connected over Wi-Fi, perhaps beside Bluetooth
    syncing: bool = False
    synced: bool = False  # up to date since it connected
    songs: int = 0  # audio files on the device
    missing: int = 0  # of those, how many this device doesn't have
    copying: CopyState | None = None
    removals: Removals | None = None  # sync waits for an answer about these
    problem: str | None = None


@dataclass(frozen=True)
class Event:
    kind: str  # "state": look at the properties again. "library": it changed. "paired": see peer
    peer: Peer | None = None


class _Attempt:
    """The pairing desk as one connection sees it, to know if that connection used the code."""

    def __init__(self, desk: PairingDesk):
        self.find = desk.find
        self._desk = desk
        self.used_code = False

    def redeem(self, token: bytes) -> bool:
        self.used_code = self._desk.redeem(token)
        return self.used_code


class LinkManager:
    def __init__(
        self,
        store: Store,
        media: MediaFolder,
        name: str,
        key_file: Path,
        listener: ListenerFactory,
        desk: PairingDesk | None = None,
        network: NetworkFactory | None = None,
    ):
        self.on_event: Callable[[Event], None] = lambda event: None
        self.on_remote: Callable[[bytes, dict[str, Any]], None] = lambda key, message: None
        self.on_plugin: Callable[[Peer, dict[str, Any]], None] = lambda peer, message: None
        self.key_problem: str | None = None
        self._store, self._media, self._name = store, media, name
        self._key_file = key_file
        self._identity: Identity | None = None
        self._desk = desk or PairingDesk()
        self._lock = threading.Lock()  # guards _links, _stopped and which peers are paired
        self._emitting = threading.RLock()  # held while on_event runs, so that stop can wait
        self._links: dict[bytes, DeviceLink] = {}
        self._handshakes = threading.BoundedSemaphore(MAX_HANDSHAKES)
        self._copying = threading.Lock()  # one copy at a time: they share the radio and the disk
        self._stopped = False
        self._discoverable = False
        self._wifi: WifiLinks | None = None  # as soon as there is a key
        self._listener = listener(self._on_connection, lambda _: self._changed())
        self._network = network and network(
            self._on_connection,
            lambda _: self._changed(),
            store.setting(NETWORK_PORT),
            lambda port: store.set_setting(NETWORK_PORT, port),
        )

    def start(self) -> None:
        """Call after setting on_event."""
        try:
            identity = keys.load_or_create(self._key_file)
        except (keys.KeyUnavailable, OSError) as e:
            log.warning("the device key is not available: %s", e)
            self.key_problem = str(e)
        else:
            self._begin(identity)

    def _begin(self, identity: Identity) -> None:
        self._wifi = WifiLinks(
            identity, self._store, self._media, self._name,
            on_change=self._on_wifi_change, on_library_changed=self.sync,
            on_remote=self._on_remote,
        )  # fmt: skip
        self._wifi.set_enabled(self.wifi_enabled)
        self._identity = identity
        self._listener.start()
        if self._network and self.network_enabled:
            self._network.start()

    def stop(self) -> None:
        """End everything. The store may be closed after this returns, and on_event isn't called
        any more: what it reports to may be gone."""
        with self._emitting, self._lock:
            self._stopped = True
            links = list(self._links.values())
        self._desk.close()
        self._listener.close()
        if self._network:
            self._network.close()
        for link in links:
            link.end()
            link.first.close()
        if self._wifi:
            self._wifi.close()
        for link in links:
            link.join()

    # --- state, for the user interface ----------------------------------------------

    @property
    def listener_state(self) -> str:
        return self._listener.state.name

    def devices(self) -> list[DeviceState]:
        with self._lock:
            links = dict(self._links)
        found = []
        for peer in self._store.peers():
            link = links.get(peer.static_key)
            found.append(link.state if link else DeviceState(peer))
        return found

    @property
    def wifi_enabled(self) -> bool:
        return bool(self._store.setting(WIFI))

    def set_wifi(self, on: bool) -> None:
        """Whether copies may use Wi-Fi. Turning it off carries on over Bluetooth."""
        self._store.set_setting(WIFI, on)
        if self._wifi:
            self._wifi.set_enabled(on)
        self._changed()

    @property
    def network_enabled(self) -> bool:
        """Whether phones may connect over the home network, without Bluetooth. Off at first,
        because Windows asks about programs that listen."""
        return bool(self._store.setting(NETWORK))

    @property
    def network_state(self) -> str | None:
        """READY, OFF or NO_NETWORK. None if there is no such listener."""
        return self._network.state.name if self._network else None

    def set_network(self, on: bool) -> None:
        """Turning it off also ends the links that came in this way."""
        if self._network is None:
            return
        self._store.set_setting(NETWORK, on)
        if on and self._identity:
            self._network.start()
        elif not on:
            self._network.close()
            with self._lock:
                ending = [link.first for link in self._links.values() if link.network]
            for session in ending:
                session.close()
        self._changed()

    @property
    def copies_saved(self) -> bool:
        """Whether songs saved on a device are copied here by themselves. On at first."""
        return self._store.setting(COPY_SAVED) is not False

    def set_copies_saved(self, on: bool) -> None:
        """Turning it off also ends a copy that began by itself."""
        self._store.set_setting(COPY_SAVED, on)
        with self._lock:
            links = list(self._links.values())
        for link in links:
            link.copies_saved_changed(on)

    def remote_file(self, track_id: str) -> tuple[DeviceLink, LocalFile] | None:
        """Where to stream a song from, if a connected device has it."""
        with self._lock:
            links = list(self._links.values())
        for link in links:
            f = link.files.get(track_id)
            if f and link.session:
                return link, f
        return None

    # --- pairing --------------------------------------------------------------------

    def show_code(self) -> PairingOffer:
        """Start a pairing code. It ends when used, after OFFER_SECONDS, or at hide_code()."""
        if self._identity is None:
            raise RuntimeError("this device has no key")
        network = self._network.addresses if self._network else ()
        offer = self._desk.open(
            self._name, self._identity.public_key, self._listener.address, network
        )
        self._listener.set_discoverable(True)
        self._discoverable = True
        return offer

    def hide_code(self) -> None:
        self._desk.close()
        if self._discoverable:
            self._discoverable = False
            self._listener.set_discoverable(False)

    def unpair(self, static_key: bytes) -> None:
        """Forget a device now, and tell it if it is connected."""
        with self._lock:
            self._store.remove_peer(static_key)
            link = self._links.pop(static_key, None)
        if link:
            link.end()
        if self._wifi:
            self._wifi.unpair(static_key)  # tells the device over every link, and cuts them
        self._changed()

    def reset_key(self) -> None:
        """Replace a key that can't be opened. Old pairings are useless without it."""
        identity = keys.replace(self._key_file)
        for peer in self._store.peers():
            self._store.remove_peer(peer.static_key)
        self.key_problem = None
        self._begin(identity)
        self._changed()

    # --- sync and copy --------------------------------------------------------------

    def sync(self, static_key: bytes) -> None:
        if link := self._link(static_key):
            link.pull()

    def allow_removals(self, static_key: bytes) -> None:
        """Yes: let the device's changes remove what DeviceState.removals lists."""
        if link := self._link(static_key):
            link.allow_removals()

    def keep_everything(self, static_key: bytes) -> None:
        """No: keep it all here, which also brings it back on the device."""
        if link := self._link(static_key):
            link.keep_everything()

    def copy_missing(self, static_key: bytes) -> None:
        """Copy every song the device has and this one lacks. Continues where it stopped."""
        if link := self._link(static_key):
            link.copy_missing()

    def cancel_copy(self, static_key: bytes) -> None:
        """Also keeps songs from being copied by themselves until the device connects again."""
        if link := self._link(static_key):
            link.stop_copying()

    def _link(self, static_key: bytes) -> DeviceLink | None:
        with self._lock:
            return self._links.get(static_key)

    def send_remote(self, static_key: bytes, message: dict[str, Any]) -> None:
        """To the phone's remote control or a plugin. Lost if the device isn't connected."""
        link = self._link(static_key)
        if link and (session := link.session):
            session.send_remote(message)

    def _on_remote(self, static_key: bytes, message: dict[str, Any]) -> None:
        link = self._link(static_key)
        with self._emitting:
            if self._stopped:
                return
            if message["t"] != "plugin":
                self.on_remote(static_key, message)
            elif link:
                self.on_plugin(link.state.peer, message)

    # --- connections ----------------------------------------------------------------

    def _on_connection(self, stream: ByteStream) -> None:
        """Runs on the listener's thread for this connection."""
        if self._identity is None or not self._handshakes.acquire(blocking=False):
            stream.close()
            return
        attempt = _Attempt(self._desk)
        deadline = _later(HANDSHAKE_LIMIT_SECONDS, stream.close)
        try:
            session = listen(stream, self._identity, self._store, self._media, self._name, attempt)
        except HandshakeFailed as e:
            log.info("refused a connection: %s", e)
            return
        finally:
            deadline.cancel()
            self._handshakes.release()

        key = session.peer.static_key
        network = isinstance(stream, WifiStream)
        with self._lock:
            # It may have been unpaired, or the app closed, during the handshake.
            welcome = not self._stopped and self._store.peer_by_key(key) is not None
            old = []
            if welcome:
                # Any device whose key this pairing replaced is gone.
                paired = {p.static_key for p in self._store.peers()}
                gone = [self._links.pop(k) for k in list(self._links) if k not in paired]
                old = [link.first for link in gone]
                # The same device again: its Wi-Fi link lives on, or it lost Bluetooth before this
                # side noticed. Only the key says so: the handshake proves it, while a device id
                # is just a claim.
                link = self._links.get(key)
                if link:
                    old.append(link.first)
                    link.first = session
                else:
                    link = self._links[key] = DeviceLink(self, session, self._wifi)
                link.network = network
                link.joining += 1  # so that it isn't taken for disconnected meanwhile
        if not welcome:
            session.close()
            return
        # Without the lock, because this can close other links, and they report back here.
        link.attach(session, network)
        unwanted = network and not self.network_enabled
        # The rest was checked above, but can have changed since.
        if unwanted or self._stopped or self._store.peer_by_key(key) is None:
            session.close()
        session.start()
        for other in old:
            other.close()
        with self._lock:
            link.joining -= 1
        self._check(link)
        if attempt.used_code:
            self._emit(Event("paired", session.peer))

    def _on_wifi_change(self, static_key: bytes) -> None:
        if link := self._link(static_key):
            self._check(link)

    def _check(self, link: DeviceLink) -> None:
        """A session of this device opened or closed. The last one to close ends its link."""
        with self._lock:
            over = not link.joining and link.session is None
            if over and self._links.get(link.key) is link:
                del self._links[link.key]
        if over:
            link.end()
            self._changed()
        else:
            link.moved()

    def _changed(self) -> None:
        self._emit(Event("state"))

    def _emit(self, event: Event) -> None:
        with self._emitting:
            if not self._stopped:
                self.on_event(event)


class DeviceLink:
    """One connected device, over Bluetooth, Wi-Fi or both: pulls its library when either side
    changes, and copies songs. It lives until the last session with the device closes."""

    def __init__(self, manager: LinkManager, session: LinkSession, wifi: WifiLinks):
        self.key = session.peer.static_key
        self.first = session  # the latest one that the phone opened, perhaps closed
        self.network = False  # whether that came over the home network, not Bluetooth
        self.joining = 0  # sessions being added; guarded by the manager's lock
        self.state = DeviceState(session.peer, connected=True)
        self.files: dict[str, LocalFile] = {}
        self.cancel_copy = threading.Event()
        self._manager = manager
        self._wifi = wifi
        self._store, self._media = manager._store, manager._media
        self._ended = threading.Event()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._pull_wanted = True
        self._allowed: Removals | None = None
        self._keep = False
        # What this device's library looked like when the peer last heard.
        self._told: Any = self._local_version()
        self._told_quiet: Any = self._quiet_version()
        self._told_at = time.monotonic()
        self._more_extras = False
        self._sync_thread = threading.Thread(target=self._sync_loop, name="sync", daemon=True)
        self._copy_thread: threading.Thread | None = None
        self._by_hand = False  # the person asked for the copy that is running
        self._resting = False  # nothing is copied by itself until the device connects again
        self._tried: set[tuple[str, str]] = set()  # track and SHA-256 that came or failed

    @property
    def session(self) -> LinkSession | None:
        """The best open session for asking the device something, or None if there is none."""
        return self._wifi.best(self.key)

    @property
    def peer(self) -> Peer:
        return self.state.peer

    def attach(self, session: LinkSession, network: bool) -> None:
        """Take a new session that the phone opened. The caller starts it."""
        session.on_library_changed = self.pull
        session.on_closed = lambda: self._manager._check(self)
        self._wifi.attach(session, network)
        self._resting = False
        self._tried.clear()
        self._set(peer=session.peer)
        with self._lock:
            first = self._sync_thread.ident is None
            if first:
                self._sync_thread.start()
        if not first:
            self.pull()

    def moved(self) -> None:
        """The device can be reached another way now, or one way fewer."""
        self._told = None  # the last word about our library may have been lost with a session
        self._set(wifi=self._wifi.on_wifi(self.key))

    def end(self) -> None:
        self._ended.set()
        self.cancel_copy.set()
        self._wake.set()

    def join(self) -> None:
        for thread in (self._sync_thread, self._copy_thread):
            if thread and thread.ident:
                thread.join(5)
        self.first.join(1)

    def read(self, f: LocalFile, offset: int, length: int) -> bytes:
        """Part of a song to play, from whichever session is best at the moment."""
        while session := self.session:
            try:
                return session.read(f, offset, length)
            except StreamClosed:
                if not session.closed:  # it stopped answering
                    raise
        raise StreamClosed("not connected")

    def pull(self) -> None:
        self._pull_wanted = True
        self._wake.set()

    def allow_removals(self) -> None:
        self._allowed = self.state.removals
        self.pull()

    def keep_everything(self) -> None:
        self._keep = True
        self.pull()

    def _set(self, **changes: Any) -> None:
        with self._lock:
            self.state = replace(self.state, **changes)
        self._manager._changed()

    # --- library --------------------------------------------------------------------

    def _local_version(self) -> Any:
        """Without what was only filled in, or each song found would start a sync."""
        changes = sum(self._store.version_vector().values()) - self._store.amendments
        return changes, len(self._store.files())

    def _quiet_version(self) -> Any:
        return self._store.amendments, self._store.extras_rev()

    def _sync_loop(self) -> None:
        while not self._ended.is_set():
            self._wake.clear()
            try:
                self._look()
                pause = 0 if self._more_extras else CHECK_SECONDS
            except Exception:
                if self._ended.is_set():
                    return
                log.exception("syncing failed, trying again in a while")
                self._pull_wanted = True
                self._set(syncing=False, synced=False, problem="sync")
                pause = RETRY_SECONDS
            self._wake.wait(pause)  # pull() ends the pause

    def _look(self) -> None:
        """Pull if there is a reason to, and tell the device if something changed here."""
        if self._pull_wanted:
            self._pull_wanted = False
            self._sync()
        elif self._more_extras:
            self._pull_extras()
        now, quiet = self._local_version(), self._quiet_version()
        waited = time.monotonic() - self._told_at >= QUIET_SECONDS
        if now != self._told or (quiet != self._told_quiet and waited):
            self._told, self._told_quiet, self._told_at = now, quiet, time.monotonic()
            if session := self.session:
                session.notify_library_changed()
            self._count_missing()
            self._copy_saved()

    def _sync(self) -> None:
        session = self.session
        if session is None:
            return  # about to end, or to get a new session, which asks for a pull
        self._set(syncing=True)
        before = self._store.version_vector()
        removals = problem = None
        if self._keep:
            self._keep = False
            self._store.keep_everything()
        try:
            self._pull(session)
            if self._store.version_vector() != before:
                self._manager._emit(Event("library"))
        except LargeRemoval as e:
            removals = e.removals
        except StreamClosed:
            self._retry()
            return
        except (RemoteError, ProtocolError, InvalidRecord, PullAgain) as e:
            log.warning("sync with %s failed: %r", self.peer.name, e)
            problem = "sync"
        try:
            self.files = {f.track_id: f for f in session.remote_files()}
        except StreamClosed:
            self._retry()
            return
        except (RemoteError, ProtocolError) as e:
            log.warning("could not list the songs on %s: %r", self.peer.name, e)
            problem = problem or "files"
        self._set(
            syncing=False, synced=not (removals or problem), removals=removals, problem=problem
        )
        self._count_missing()
        self._manager._emit(Event("library"))  # which songs can be streamed may have changed
        self._copy_saved()
        if not removals:
            self._pull_extras()

    def _pull_extras(self) -> None:
        """Some at a time, so that a change to the library never waits for a hundred covers."""
        self._more_extras = False
        session = self.session
        if session is None:
            return
        before = self._quiet_version()
        try:
            came, self._more_extras = session.sync_extras()
        except StreamClosed:
            self._more_extras = True  # another session may be open; a new one lists them again
            return
        except (RemoteError, ProtocolError) as e:
            log.warning("could not get covers from %s: %r", self.peer.name, e)
            return
        if came:
            if before == self._told_quiet:
                self._told_quiet = self._quiet_version()  # they came from there
            self._manager._emit(Event("library"))

    def _retry(self) -> None:
        """The session went away under a sync. Another may be open, so look again soon."""
        self._pull_wanted = True
        self._set(syncing=False)

    def _pull(self, session: LinkSession) -> None:
        allowed, self._allowed = self._allowed, None
        try:
            session.sync_library()
        except LargeRemoval as e:
            if e.removals != allowed:  # the person agreed to something else, or not yet
                raise
            session.sync_library(allow_large_removal=True)

    def _missing(self) -> list[LocalFile]:
        """Library songs the device has and this PC lacks, but none at the lowest score."""
        scores = self._store.scores()
        wanted = [t.id for t in self._store.tracks() if scores.get(t.id, 0) > LOWEST]
        files = self.files
        return [files[id] for id in wanted if id in files and self._media.find(id) is None]

    def _count_missing(self) -> None:
        songs, missing = len(self.files), len(self._missing())
        if (songs, missing) != (self.state.songs, self.state.missing):
            self._set(songs=songs, missing=missing)

    # --- copying --------------------------------------------------------------------

    def copy_missing(self) -> None:
        with self._lock:
            self._by_hand, self._resting = True, False
            self._tried.clear()
        self._start_copy()

    def stop_copying(self) -> None:
        self._resting = True
        self.cancel_copy.set()

    def copies_saved_changed(self, on: bool) -> None:
        if on:
            self._resting = False
            self._copy_saved()
        elif not self._by_hand:
            self.cancel_copy.set()

    def _copy_saved(self) -> None:
        """Start copying by itself, if that is wanted and there is something to copy."""
        if not self.state.copying and self._to_copy(by_hand=False):
            self._start_copy()

    def _to_copy(self, by_hand: bool) -> list[LocalFile]:
        if not by_hand:
            # Not synced can mean that the person is being asked whether these songs shall go.
            if self._resting or not self.state.synced or not self._manager.copies_saved:
                return []
        return [
            f
            for f in self._missing()
            if (f.track_id, f.sha256) not in self._tried
            # Its audio was here and someone deleted it: only bring it back when asked.
            and (by_hand or self._store.file(f.track_id) is None)
        ]

    def _start_copy(self) -> None:
        with self._lock:
            # The state says whether a copy runs. Its thread lives on a little after it is done.
            if self.state.copying:
                return
            self.cancel_copy.clear()
            if self._ended.is_set():
                return
            copying = CopyState(1, max(1, self.state.missing))
            self.state = replace(self.state, copying=copying, problem=None)
            self._copy_thread = threading.Thread(target=self._copy, name="copy", daemon=True)
            self._copy_thread.start()
        self._manager._changed()

    def _copy(self) -> None:
        problem = None
        lost = False
        n = 0
        try:
            # Looks again for every song, because some can be saved or removed meanwhile.
            while not self.cancel_copy.is_set() and (left := self._to_copy(self._by_hand)):
                f = left[0]
                n += 1
                try:
                    self._copy_one(n, n - 1 + len(left), f)
                except (RemoteError, ProtocolError) as e:
                    log.warning("could not copy %s: %r", f.track_id, e)
                    problem = "copy"  # carry on with the others
                if not self.cancel_copy.is_set():
                    self._tried.add((f.track_id, f.sha256))
        except StreamClosed:
            lost = True
        except OSError as e:
            log.warning("copying stopped: %s", e)
            problem = "disk"
            self._resting = True
        self._by_hand = False
        # A sync that failed meanwhile has said so, and that stays on screen.
        missing = self.state.missing if self._ended.is_set() else len(self._missing())
        self._set(copying=None, missing=missing, problem=problem or self.state.problem)
        if self._ended.is_set():
            return
        self._count_missing()
        self._manager._emit(Event("library"))
        if lost:
            self.pull()  # another session may be open; the copy goes on after the sync
        else:
            self._copy_saved()  # a song may have come just as this ended

    def _give_way(self) -> None:
        """Wait while the device plays a song from here: both would share the radio."""
        while not self._by_hand and not self.cancel_copy.is_set():
            sessions = (self.session, self.first)
            played_at = max(s.played_at for s in sessions if s)
            if time.monotonic() - played_at >= PLAYING_SECONDS:
                return
            self.cancel_copy.wait(0.2)

    def _copy_one(self, n: int, songs: int, f: LocalFile) -> None:
        def progress(done: int, size: int) -> None:
            self._set(copying=CopyState(n, songs, done, size))
            self._give_way()

        progress(0, f.size)
        while not self._manager._copying.acquire(timeout=0.2):  # another device is copying
            if self.cancel_copy.is_set():
                return
        try:
            if self._media.find(f.track_id) is None:
                self._wifi.fetch_file(self.key, f, progress, self.cancel_copy)
        finally:
            self._manager._copying.release()
        self._manager._emit(Event("library"))


def _later(seconds: float, action: Callable[[], None]) -> threading.Timer:
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.start()
    return timer
