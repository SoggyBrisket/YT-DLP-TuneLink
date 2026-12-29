"""Reaching the phone over Wi-Fi.

The PC dials and the phone listens, because Windows asks the person about programs that listen.
Where to dial comes over the encrypted Bluetooth link, so nothing is announced on the network.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
from typing import Any

from tunelink.bluetooth.stream import RfcommStream

log = logging.getLogger(__name__)

HOME_NETWORKS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
MAX_HOSTS = 4
CONNECT_SECONDS = 3.0
SILENCE_SECONDS = 20.0  # must exceed the 15 seconds between pings


class WifiStream(RfcommStream):
    """The Bluetooth stream suits any socket. Wi-Fi only gives up on silence sooner, because
    a phone that leaves the network says nothing, and Bluetooth is there to carry on."""

    def __init__(self, sock: socket.socket):
        super().__init__(sock)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.set_timeout(None)

    def set_timeout(self, seconds: float | None) -> None:
        super().set_timeout(SILENCE_SECONDS if seconds is None else min(seconds, SILENCE_SECONDS))


def read_offer(message: dict[str, Any]) -> tuple[list[str], int]:
    """The usable hosts, and the port. Raises ValueError if the message is malformed."""
    hosts, port = message.get("hosts"), message.get("port")
    if not isinstance(hosts, list) or not 0 < len(hosts) <= MAX_HOSTS:
        raise ValueError("bad Wi-Fi hosts")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("bad Wi-Fi port")
    if not all(isinstance(h, str) for h in hosts):
        raise ValueError("bad Wi-Fi hosts")
    addresses = [ipaddress.IPv4Address(h) for h in hosts]
    return [str(a) for a in addresses if any(a in n for n in HOME_NETWORKS)], port


def dial(host: str, port: int) -> WifiStream | None:
    try:
        return WifiStream(socket.create_connection((host, port), CONNECT_SECONDS))
    except OSError as e:
        log.info("could not reach the phone over Wi-Fi: %s", e)
        return None
