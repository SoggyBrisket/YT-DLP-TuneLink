"""Waits for the phone. Keeps itself going when Bluetooth is switched off and on again."""

from __future__ import annotations

import logging
import socket
import sys
import threading
import time
import uuid
from collections.abc import Callable
from enum import Enum

from tunelink.link.stream import ByteStream

from .stream import RfcommStream
from .windows import WindowsBluetooth

log = logging.getLogger(__name__)

SERVICE = uuid.UUID("7b0f4c52-6d1e-4f0a-9c55-2f1f3a8e6d10")
SERVICE_NAME = "TuneLink"
ACCEPT_SECONDS = 0.25
CHECK_SECONDS = 1.0
RETRY_SECONDS = 3.0
MAX_HANDLERS = 8  # anyone in range can connect, so don't let them start endless threads


class ListenerState(Enum):
    STARTING = "starting"
    READY = "ready"
    OFF = "off"  # Bluetooth is off, or this PC has none
    UNSUPPORTED = "unsupported"  # not Windows
    CLOSED = "closed"


class BluetoothListener:
    """Hands each incoming connection to on_connection, on a thread of its own.

    on_connection owns the stream and may block for the handshake, but should return once a
    session is running. If it raises, the stream is closed. on_state runs on the listener's
    thread, never the window's.
    """

    def __init__(
        self,
        on_connection: Callable[[ByteStream], None],
        on_state: Callable[[ListenerState], None] = lambda state: None,
        api=None,  # tests pass a stand-in for WindowsBluetooth
    ):
        self._on_connection, self._on_state, self._api = on_connection, on_state, api
        self._state = ListenerState.STARTING
        self._address: str | None = None
        self._discoverable = False
        self._stop = threading.Event()
        self._handlers = threading.BoundedSemaphore(MAX_HANDLERS)
        self._thread = threading.Thread(target=self._run, name="bluetooth", daemon=True)

    @property
    def state(self) -> ListenerState:
        return self._state

    @property
    def address(self) -> str | None:
        """This PC's Bluetooth address while the state is READY."""
        return self._address

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        """Stop listening. Connections already handed over stay open."""
        self._stop.set()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(1)  # called on the window's thread

    def set_discoverable(self, on: bool) -> None:
        """Let a phone that has never met this PC pair with it. Takes effect within a moment."""
        self._discoverable = on  # the listener's thread does it, since Windows can be slow

    def _run(self) -> None:
        try:
            if self._api is None:
                if sys.platform != "win32":
                    return self._become(ListenerState.UNSUPPORTED)
                try:
                    self._api = WindowsBluetooth()
                except (OSError, AttributeError):
                    log.exception("this Windows has no Bluetooth support")
                    return self._become(ListenerState.UNSUPPORTED)
            while not self._stop.is_set():
                try:
                    self._listen()
                except OSError as e:
                    log.info("Bluetooth is not available: %s", e)
                if not self._stop.is_set():
                    self._become(ListenerState.OFF)
                    self._stop.wait(RETRY_SECONDS)
        except Exception:
            log.exception("the Bluetooth listener stopped")
        finally:
            if self._state is not ListenerState.UNSUPPORTED:
                self._become(ListenerState.CLOSED)

    def _listen(self) -> None:
        """Serve until asked to stop or until Bluetooth goes away."""
        adapter = self._api.adapter()
        if adapter is None:
            raise OSError("no Bluetooth adapter is switched on")
        try:
            self._api.allow_incoming()
        except OSError as e:  # possibly just "already allowed", so carry on
            log.info("%s", e)
        server = self._api.open_server(SERVICE, SERVICE_NAME)
        discoverable = False
        try:
            self._become(ListenerState.READY, adapter.address)
            check_at = time.monotonic() + CHECK_SECONDS
            while not self._stop.is_set():
                if discoverable != self._discoverable:
                    discoverable = self._discoverable
                    self._try_discoverable(discoverable)
                sock = server.accept(ACCEPT_SECONDS)
                if sock is not None:
                    self._hand_over(sock)
                if time.monotonic() >= check_at:
                    # A socket may stay silent for ever after Bluetooth is switched off.
                    if self._api.adapter() != adapter:
                        raise OSError("the Bluetooth adapter went away or changed")
                    check_at = time.monotonic() + CHECK_SECONDS
        finally:
            if discoverable:
                self._try_discoverable(False)
            server.close()

    def _try_discoverable(self, on: bool) -> None:
        try:
            self._api.set_discoverable(on)
        except OSError as e:
            log.warning("%s", e)

    def _hand_over(self, sock: socket.socket) -> None:
        if not self._handlers.acquire(blocking=False):
            log.warning("too many connections at once; refused one")
            sock.close()
            return
        threading.Thread(
            target=self._handle, args=(RfcommStream(sock),), name="bluetooth-peer", daemon=True
        ).start()

    def _handle(self, stream: RfcommStream) -> None:
        try:
            self._on_connection(stream)
        except Exception as e:
            log.info("a Bluetooth connection was dropped: %r", e)
            stream.close()
        finally:
            self._handlers.release()

    def _become(self, state: ListenerState, address: str | None = None) -> None:
        changed = state is not self._state
        self._address = address  # first, so that READY never shows without its address
        self._state = state
        if changed:
            try:
                self._on_state(state)
            except Exception:
                log.exception("on_state failed")
