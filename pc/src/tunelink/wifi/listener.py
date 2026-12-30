"""Waits for the phone on the home network, for a PC without Bluetooth.

It only runs once the person has agreed, because Windows then asks whether the program may listen.
Whoever connects has to prove a paired key or the code on the screen, the same as over Bluetooth.
"""

from __future__ import annotations

import ipaddress
import logging
import select
import socket
import threading
import time
from collections.abc import Callable
from enum import Enum

from tunelink.link.stream import ByteStream

from . import dial
from .dial import MAX_HOSTS, WifiStream

log = logging.getLogger(__name__)

PORTS = range(47800, 47810)  # the phone remembers the port, so it should rarely change
ACCEPT_SECONDS = 0.25
CHECK_SECONDS = 3.0
MAX_HANDLERS = 8
# Adapters that Windows shows like a network card, but that no phone is behind.
_VIRTUAL = ("vethernet", "virtual", "vmware", "vpn", "wsl", "docker", "tailscale", "zerotier",
            "wireguard", "hamachi", "bluetooth", "loopback")  # fmt: skip


class NetworkState(Enum):
    READY = "ready"
    OFF = "off"  # switched off
    NO_NETWORK = "no network"  # or no port to listen on


def home_addresses() -> list[str]:
    """This PC's addresses on cable and Wi-Fi, without those of VPNs and virtual machines."""
    from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface

    kinds = QNetworkInterface.InterfaceType
    flags = QNetworkInterface.InterfaceFlag
    found = []
    for card in QNetworkInterface.allInterfaces():
        name = card.humanReadableName().lower()
        up = flags.IsUp in card.flags() and flags.IsRunning in card.flags()
        if not up or card.type() not in (kinds.Ethernet, kinds.Wifi):
            continue
        if any(word in name for word in _VIRTUAL):
            continue
        for entry in card.addressEntries():
            if entry.ip().protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                found.append(entry.ip().toString())
    return [a for a in found if is_home(a)][:MAX_HOSTS]


def is_home(host: str) -> bool:
    address = ipaddress.ip_address(host)
    return address.version == 4 and any(address in n for n in dial.HOME_NETWORKS)


class NetworkListener:
    """The home network's counterpart of BluetoothListener, with the same rules for its callbacks.

    It listens on the PC's home addresses only, never on all of them, and follows them when they
    change. on_port is told which port it got, to be given as `port` the next time.
    """

    def __init__(
        self,
        on_connection: Callable[[ByteStream], None],
        on_state: Callable[[NetworkState], None] = lambda state: None,
        port: int | None = None,
        on_port: Callable[[int], None] = lambda port: None,
        addresses: Callable[[], list[str]] = home_addresses,
    ):
        self._on_connection, self._on_state = on_connection, on_state
        self._port, self._on_port, self._addresses = port, on_port, addresses
        self._state = NetworkState.OFF
        self._hosts: list[str] = []
        self._lock = threading.Lock()  # guards _stop and _thread
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._handlers = threading.BoundedSemaphore(MAX_HANDLERS)

    @property
    def state(self) -> NetworkState:
        return self._state

    @property
    def addresses(self) -> tuple[str, ...]:
        """Where a phone finds this PC, like 192.168.1.20:47800. Empty unless READY."""
        return tuple(f"{host}:{self._port}" for host in self._hosts)

    def start(self) -> None:
        with self._lock:
            if self._thread is None:
                self._stop = threading.Event()
                self._thread = threading.Thread(
                    target=self._run, args=(self._stop,), name="network", daemon=True
                )
                self._thread.start()

    def close(self) -> None:
        """Stop listening. Connections already handed over stay open. start() begins again."""
        with self._lock:
            thread, self._thread = self._thread, None
            self._stop.set()
        if thread and thread is not threading.current_thread():
            thread.join(1)  # called on the window's thread

    def _run(self, stop: threading.Event) -> None:
        servers: list[socket.socket] = []
        listening: list[str] = []
        check_at = 0.0
        try:
            while not stop.is_set():
                if time.monotonic() >= check_at:
                    check_at = time.monotonic() + CHECK_SECONDS
                    hosts = self._addresses()
                    if hosts != listening or not servers:
                        if servers:  # a code on the screen has the old addresses
                            _close(servers)
                            self._become(NetworkState.NO_NETWORK, [])
                        servers, listening = self._open(hosts), hosts
                        at = [s.getsockname()[0] for s in servers]
                        self._become(NetworkState.READY if at else NetworkState.NO_NETWORK, at)
                if servers:
                    for server in select.select(servers, [], [], ACCEPT_SECONDS)[0]:
                        self._accept(server)
                else:
                    stop.wait(ACCEPT_SECONDS)
        except Exception:
            log.exception("the network listener stopped")
        finally:
            _close(servers)
            if self._stop is stop:  # or else start() was called again meanwhile
                self._become(NetworkState.OFF, [])

    def _open(self, hosts: list[str]) -> list[socket.socket]:
        for port in dict.fromkeys([self._port or PORTS[0], *PORTS]):
            servers = []
            for host in hosts:
                try:
                    servers.append(socket.create_server((host, port), backlog=MAX_HANDLERS))
                except OSError as e:
                    log.info("can't listen on port %s: %s", port, e)
            if servers:
                for server in servers:
                    server.setblocking(False)  # a caller can be gone again before accept
                if port != self._port:
                    self._port = port
                    self._on_port(port)
                return servers
        return []

    def _accept(self, server: socket.socket) -> None:
        try:
            sock, (host, *_) = server.accept()
        except OSError:
            return
        if not is_home(host) or not self._handlers.acquire(blocking=False):
            sock.close()
            return
        threading.Thread(
            target=self._handle, args=(sock,), name="network-peer", daemon=True
        ).start()

    def _handle(self, sock: socket.socket) -> None:
        try:
            self._on_connection(WifiStream(sock))
        except Exception as e:
            log.info("a network connection was dropped: %r", e)
            sock.close()
        finally:
            self._handlers.release()

    def _become(self, state: NetworkState, hosts: list[str]) -> None:
        changed = state is not self._state
        self._hosts = hosts  # first, so that READY never shows without its addresses
        self._state = state
        if changed:
            try:
                self._on_state(state)
            except Exception:
                log.exception("on_state failed")


def _close(servers: list[socket.socket]) -> None:
    for server in servers:
        server.close()
