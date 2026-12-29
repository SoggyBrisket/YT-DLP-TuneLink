"""One live connection between two paired devices. Both sides run the same code.

Everything is a pull: each side asks for what it lacks, so sync and streaming work the same
in both directions and an interrupted transfer picks up where it stopped. One writer sends
a single small frame at a time, most urgent first, so music keeps playing during a big sync.
Messages: docs/protocol.md.
"""

from __future__ import annotations

import hashlib
import heapq
import itertools
import json
import logging
import queue
import shutil
import struct
import threading
import time
from collections.abc import Callable, Iterator
from enum import IntEnum
from pathlib import Path
from typing import Any

from tunelink.core.model import LocalFile, Peer, Removals
from tunelink.core.store import InvalidRecord, PullAgain, Store, valid_position
from tunelink.media.service import SUFFIX_BY_MIME, MediaFolder

from .pairing import PairingDesk, PairingOffer
from .secure import HandshakeFailed, Identity, SecureChannel, accept, pair, reconnect
from .stream import ByteStream, StreamClosed

log = logging.getLogger(__name__)

PROTOCOL = 1
JSON, DATA = 0, 1
_DATA_HEADER = struct.Struct(">BIQ")  # type, request, offset
CHUNK = 16 * 1024
MAX_RANGE = 1024 * 1024
BULK_RANGE = 256 * 1024
MAX_FILE = 2 * 1024**3
MAX_JOBS = 32
BATCH_BYTES = 24 * 1024
PING_SECONDS = 15
SILENCE_SECONDS = 45
REPLY_SECONDS = 60


class Priority(IntEnum):
    CONTROL = 0
    PLAYING = 1
    LIBRARY = 2
    BULK = 3


class ProtocolError(Exception):
    pass


class RemoteError(Exception):
    """The other device answered that it can't do this."""


def _encode(message: dict[str, Any]) -> bytes:
    body = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode()
    return bytes([JSON]) + body


def _decode(frame: bytes) -> dict[str, Any]:
    if not frame or frame[0] != JSON:
        raise ProtocolError("expected a message")
    try:
        message = json.loads(frame[1:])
    except ValueError as e:
        raise ProtocolError("message is not JSON") from e
    if not isinstance(message, dict) or not isinstance(message.get("t"), str):
        raise ProtocolError("message has no type")
    return message


def _hello(store: Store, name: str) -> bytes:
    return _encode({"t": "hello", "v": PROTOCOL, "device_id": store.device_id, "name": name})


def _read_hello(channel: SecureChannel) -> Peer:
    m = _decode(channel.recv())
    device_id, name = m.get("device_id"), m.get("name")
    if m["t"] != "hello" or not isinstance(device_id, str) or not isinstance(name, str):
        raise ProtocolError("expected a hello")
    if not 0 < len(device_id) <= 64:
        raise ProtocolError("bad device id")
    clean = "".join(c for c in name if c.isprintable())[:40] or "Unnamed device"
    return Peer(channel.peer_key, device_id, clean, int(time.time()))


def connect(
    stream: ByteStream,
    identity: Identity,
    store: Store,
    media: MediaFolder,
    name: str,
    to: PairingOffer | Peer,
) -> LinkSession:
    """Join a device: with a scanned code the first time, with its saved key after that."""
    if isinstance(to, PairingOffer):
        channel = pair(stream, identity, to)
    else:
        channel = reconnect(stream, identity, to.static_key)
    try:
        channel.send(_hello(store, name))
        peer = _read_hello(channel)  # only sent once the other side has accepted us
    except (StreamClosed, ProtocolError) as e:
        channel.close()
        raise HandshakeFailed("the other device did not accept the connection") from e
    if isinstance(to, PairingOffer):
        store.add_peer(peer)
    return LinkSession(channel, peer, store, media)


def listen(
    stream: ByteStream,
    identity: Identity,
    store: Store,
    media: MediaFolder,
    name: str,
    desk: PairingDesk,
) -> LinkSession:
    """Answer an incoming connection."""
    accepted = accept(stream, identity, desk, lambda key: store.peer_by_key(key) is not None)
    channel = accepted.channel
    try:
        peer = _read_hello(channel)  # first encrypted message: now the peer is proven
        if accepted.token is not None:
            if not desk.redeem(accepted.token):
                raise ProtocolError("the pairing code was already used or has expired")
            store.add_peer(peer)
        channel.send(_hello(store, name))
    except (StreamClosed, ProtocolError) as e:
        channel.close()
        raise HandshakeFailed("the connection could not be verified") from e
    return LinkSession(channel, peer, store, media)


class LinkSession:
    def __init__(self, channel: SecureChannel, peer: Peer, store: Store, media: MediaFolder):
        self.peer = peer
        self.on_library_changed: Callable[[], None] = lambda: None
        self.on_closed: Callable[[], None] = lambda: None
        # Wi-Fi messages (docs/protocol.md). Must not block; a ValueError closes the link.
        self.on_wifi: Callable[[dict[str, Any]], None] = lambda message: None
        self._channel = channel
        self._store = store
        self._media = media
        self._closed = threading.Event()
        self._requests = itertools.count(1)
        self._waiting: dict[int, queue.Queue] = {}
        self._waiting_lock = threading.Lock()
        self._jobs: list[tuple[int, int, int | None, Iterator[bytes]]] = []
        self._jobs_ready = threading.Condition()
        self._job_order = itertools.count()
        self._cancelled: set[int] = set()
        self._sync_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        channel.set_timeout(SILENCE_SECONDS)

    def start(self) -> LinkSession:
        """Call after setting the callbacks. They run on the session's own thread."""
        for target in (self._read_loop, self._write_loop):
            thread = threading.Thread(target=target, name=target.__name__, daemon=True)
            thread.start()
            self._threads.append(thread)
        return self

    def join(self, seconds: float) -> None:
        """After close(): wait until the session's own threads have let go of the store."""
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(seconds)

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self) -> None:
        with self._waiting_lock:
            first = not self._closed.is_set()
            self._closed.set()
            waiting = list(self._waiting.values())
        if not first:
            return
        self._channel.close()
        for q in waiting:
            q.put(None)
        with self._jobs_ready:
            self._jobs_ready.notify_all()
        self.on_closed()

    def unpair(self) -> None:
        """Forget the device, and tell it to forget us if it is still listening."""
        self._store.remove_peer(self.peer.static_key)
        try:
            self._channel.send(_encode({"t": "unpaired"}))
        except StreamClosed:
            pass
        self.close()

    # --- asking the other device ----------------------------------------------------

    def notify_library_changed(self) -> None:
        self._send({"t": "library.changed"})

    def send_wifi(self, message: dict[str, Any]) -> None:
        """Send wifi.want or wifi.offer."""
        self._send(message)

    def sync_library(self, allow_large_removal: bool = False) -> Removals:
        """Pull the peer's changes. Raises LargeRemoval, with nothing applied, if they would
        remove a lot: show the person, then call again with allow_large_removal=True."""
        with self._sync_lock:
            try:
                return self._pull(allow_large_removal)
            except PullAgain:
                return self._pull(allow_large_removal)

    def _pull(self, allow_large_removal: bool) -> Removals:
        records: list[dict[str, Any]] = []
        at = self._store.position()
        for m in self._ask({"t": "sync.get", "vv": at.vv, "marks": at.marks}):
            if m["t"] == "sync.end":
                if m.get("count") != len(records):
                    raise ProtocolError("some library changes went missing")
                reached = valid_position(m.get("vv"), m.get("marks"))
                return self._store.merge(records, reached, allow_large_removal)
            records += m["records"]
        raise ProtocolError("sync ended early")

    def remote_files(self) -> list[LocalFile]:
        found: list[LocalFile] = []
        for m in self._ask({"t": "files.get"}):
            found += [_remote_file(f) for f in m.get("files") or []]
            if m["t"] == "files.end":
                return found
        raise ProtocolError("file list ended early")

    def missing_files(self) -> list[LocalFile]:
        """Audio the peer has for songs in this library that this device can't play yet."""
        wanted = {t.id for t in self._store.tracks()}
        return [
            f
            for f in self.remote_files()
            if f.track_id in wanted and self._media.find(f.track_id) is None
        ]

    def read(self, f: LocalFile, offset: int, length: int, playing: bool = True) -> bytes:
        """Part of a remote file, at most MAX_RANGE bytes. Streaming and seeking use this."""
        length = min(length, f.size - offset, MAX_RANGE)
        if length <= 0:
            return b""
        ask = {
            "t": "file.get", "track_id": f.track_id, "sha256": f.sha256,
            "offset": offset, "length": length, "playing": playing,
        }  # fmt: skip
        got = bytearray()
        for part in self._ask(ask):
            if not isinstance(part, tuple):
                raise ProtocolError("expected audio data")
            at, data = part
            if at != offset + len(got) or len(got) + len(data) > length:
                raise ProtocolError("audio data out of order")
            got += data
            if len(got) == length:
                break
        return bytes(got)

    def fetch_file(
        self,
        f: LocalFile,
        on_progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> LocalFile | None:
        """Copy a whole file here, continuing an earlier attempt. None if cancelled."""
        name = hashlib.sha256(f.track_id.encode()).hexdigest()[:32]
        part = self._media.root / f"{name}.{f.sha256[:16]}.part"
        done = part.stat().st_size if part.exists() else 0
        if done > f.size:
            part.unlink()
            done = 0
        if shutil.disk_usage(self._media.root).free < f.size - done + 100 * 1024**2:
            raise OSError("not enough free space for this song")
        with part.open("ab") as out:
            while done < f.size:
                if cancel and cancel.is_set():
                    return None
                data = self.read(f, done, BULK_RANGE, playing=False)
                out.write(data)
                out.flush()
                done += len(data)
                if on_progress:
                    on_progress(done, f.size)
        with part.open("rb") as check:
            matches = hashlib.file_digest(check, "sha256").hexdigest() == f.sha256
        if not matches:  # after closing it: Windows can't delete an open file
            part.unlink(missing_ok=True)
            raise ProtocolError("the copied file did not match the original")
        return self._media.adopt(f.track_id, part, f.mime)

    def _ask(self, message: dict[str, Any]) -> Iterator[Any]:
        req = next(self._requests)
        answers: queue.Queue = queue.Queue()
        with self._waiting_lock:
            if self._closed.is_set():
                raise StreamClosed("not connected")
            self._waiting[req] = answers
        finished = False
        try:
            self._send({**message, "req": req})
            while True:
                try:
                    answer = answers.get(timeout=REPLY_SECONDS)
                except queue.Empty:
                    raise StreamClosed("the other device stopped answering") from None
                if answer is None:
                    raise StreamClosed("the link was lost")
                if isinstance(answer, dict) and answer["t"] == "error":
                    finished = True
                    raise RemoteError(str(answer.get("reason"))[:200])
                yield answer
        except GeneratorExit:
            finished = True
            raise
        finally:
            with self._waiting_lock:
                self._waiting.pop(req, None)
            if not finished and not self._closed.is_set():
                self._send({"t": "cancel", "req": req})

    # --- sending --------------------------------------------------------------------

    def _send(self, message: dict[str, Any]) -> None:
        self._add_job(Priority.CONTROL, None, iter([_encode(message)]))

    def _add_job(self, priority: Priority, req: int | None, frames: Iterator[bytes]) -> None:
        with self._jobs_ready:
            heapq.heappush(self._jobs, (priority, next(self._job_order), req, frames))
            self._jobs_ready.notify()

    def _write_loop(self) -> None:
        try:
            while not self._closed.is_set():
                with self._jobs_ready:
                    if not self._jobs and not self._jobs_ready.wait(PING_SECONDS):
                        frame = _encode({"t": "ping"})
                    elif not self._jobs:
                        continue
                    else:
                        priority, order, req, frames = heapq.heappop(self._jobs)
                        if req in self._cancelled:
                            self._cancelled.discard(req)
                            continue
                        frame = next(frames, None)
                        if frame is None:
                            continue
                        heapq.heappush(self._jobs, (priority, order, req, frames))
                self._channel.send(frame)  # outside the lock: this can block on a slow link
        except StreamClosed:
            pass
        except Exception:
            log.exception("sending failed")
        finally:
            self.close()

    # --- receiving ------------------------------------------------------------------

    def _read_loop(self) -> None:
        try:
            while not self._closed.is_set():
                self._receive(self._channel.recv())
        except StreamClosed:
            pass
        except (ProtocolError, InvalidRecord, KeyError, TypeError, ValueError) as e:
            log.warning("closing the link after a bad message: %r", e)
        except Exception:
            log.exception("receiving failed")
        finally:
            self.close()

    def _receive(self, frame: bytes) -> None:
        if frame and frame[0] == DATA:
            if len(frame) < _DATA_HEADER.size:
                raise ProtocolError("short data frame")
            _, req, offset = _DATA_HEADER.unpack_from(frame)
            self._answer(req, (offset, frame[_DATA_HEADER.size :]))
            return
        m = _decode(frame)
        kind = m["t"]
        if kind in ("sync.part", "sync.end", "files.part", "files.end", "error"):
            self._answer(m["req"], m)
        elif kind == "library.changed":
            self.on_library_changed()
        elif kind in ("wifi.want", "wifi.offer"):
            self.on_wifi(m)
        elif kind == "unpaired":
            self._store.remove_peer(self.peer.static_key)
            self.close()
        elif kind == "cancel":
            with self._jobs_ready:
                if any(job[2] == m["req"] for job in self._jobs):
                    self._cancelled.add(m["req"])
        elif kind in ("sync.get", "files.get", "file.get"):
            self._serve(kind, m)
        # Anything else is from a newer version: ignore it.

    def _answer(self, req: int, answer: Any) -> None:
        with self._waiting_lock:
            q = self._waiting.get(req)
        if q is not None:  # late answers to a cancelled request are normal
            q.put(answer)

    def _serve(self, kind: str, m: dict[str, Any]) -> None:
        req = m["req"]
        if type(req) is not int or not 0 < req < 2**32:
            raise ProtocolError("bad request number")
        with self._jobs_ready:
            if sum(job[2] is not None for job in self._jobs) >= MAX_JOBS:
                raise ProtocolError("too many requests at once")
        if kind == "sync.get":
            peer = valid_position(m["vv"], m.get("marks"))
            records, at = self._store.changes_since(peer)
            end = {
                "t": "sync.end", "req": req, "count": len(records), "vv": at.vv, "marks": at.marks,
            }  # fmt: skip
            parts = _batches({"t": "sync.part", "req": req}, "records", records)
            self._add_job(Priority.LIBRARY, req, itertools.chain(parts, [_encode(end)]))
        elif kind == "files.get":
            files = [
                {"track_id": f.track_id, "size": f.size, "sha256": f.sha256, "mime": f.mime}
                for f in self._store.files()
                if self._media.find(f.track_id)
            ]
            parts = _batches({"t": "files.part", "req": req}, "files", files)
            end = _encode({"t": "files.end", "req": req})
            self._add_job(Priority.LIBRARY, req, itertools.chain(parts, [end]))
        else:
            self._serve_file(req, m)

    def _serve_file(self, req: int, m: dict[str, Any]) -> None:
        offset, length = m["offset"], m["length"]
        if type(offset) is not int or type(length) is not int:
            raise ProtocolError("bad range")
        f = self._store.file(m["track_id"])
        path = self._media.find(m["track_id"])
        if f is None or path is None or f.sha256 != m["sha256"]:
            self._send({"t": "error", "req": req, "reason": "this song is not on the device"})
        elif offset < 0 or not 0 < length <= MAX_RANGE or offset + length > f.size:
            self._send({"t": "error", "req": req, "reason": "bad range"})
        else:
            priority = Priority.PLAYING if m.get("playing") else Priority.BULK
            self._add_job(priority, req, _file_frames(path, req, offset, length))


def _batches(head: dict[str, Any], key: str, rows: list[dict[str, Any]]) -> Iterator[bytes]:
    batch: list[dict[str, Any]] = []
    size = 0
    for row in rows:
        cost = len(json.dumps(row, ensure_ascii=False).encode())
        if batch and size + cost > BATCH_BYTES:
            yield _encode({**head, key: batch})
            batch, size = [], 0
        batch.append(row)
        size += cost
    if batch:
        yield _encode({**head, key: batch})


def _file_frames(path: Path, req: int, offset: int, length: int) -> Iterator[bytes]:
    try:
        with path.open("rb") as f:
            f.seek(offset)
            while length > 0:
                data = f.read(min(CHUNK, length))
                if not data:
                    raise OSError("file is shorter than expected")
                yield _DATA_HEADER.pack(DATA, req, offset) + data
                offset += len(data)
                length -= len(data)
    except OSError:
        yield _encode({"t": "error", "req": req, "reason": "the song could not be read"})


def _remote_file(f: Any) -> LocalFile:
    if (
        not isinstance(f, dict)
        or not isinstance(f.get("track_id"), str)
        or not isinstance(f.get("sha256"), str)
        or len(f["sha256"]) != 64
        or any(c not in "0123456789abcdef" for c in f["sha256"])
        or type(f.get("size")) is not int
        or not 0 < f["size"] <= MAX_FILE
        or f.get("mime") not in SUFFIX_BY_MIME
    ):
        raise ProtocolError("bad file entry")
    return LocalFile(f["track_id"], "", f["size"], f["sha256"], f["mime"])
