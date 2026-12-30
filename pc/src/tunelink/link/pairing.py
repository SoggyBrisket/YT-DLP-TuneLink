"""QR pairing offers. An offer works once, for two minutes, and only while it is on screen."""

from __future__ import annotations

import base64
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit

OFFER_SECONDS = 120


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str, size: int) -> bytes:
    data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(data) != size:
        raise ValueError("wrong length in pairing code")
    return data


@dataclass(frozen=True)
class PairingOffer:
    name: str
    static_key: bytes  # the PC's public key, so the phone knows who it is talking to
    secret: bytes = field(repr=False)  # proves that the phone saw this screen
    token: bytes
    bluetooth_address: str | None = None
    network_addresses: tuple[str, ...] = ()  # like 192.168.1.20:47800

    def to_uri(self) -> str:
        fields = {
            "v": "1",
            "n": self.name[:40],
            "k": _b64(self.static_key),
            "s": _b64(self.secret),
            "t": _b64(self.token),
        }
        if self.bluetooth_address:
            fields["a"] = self.bluetooth_address
        if self.network_addresses:
            fields["w"] = ",".join(self.network_addresses)
        return "tunelink://pair?" + urlencode(fields, safe=":,")  # shorter, so easier to scan

    @classmethod
    def from_uri(cls, uri: str) -> PairingOffer:
        parts = urlsplit(uri)
        if parts.scheme != "tunelink" or parts.netloc != "pair":
            raise ValueError("this is not a TuneLink pairing code")
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if q.get("v") != "1":
            raise ValueError("this pairing code needs a newer version of the app")
        try:
            return cls(
                q["n"], _unb64(q["k"], 32), _unb64(q["s"], 32), _unb64(q["t"], 8), q.get("a"),
                tuple(q["w"].split(",")) if "w" in q else (),
            )  # fmt: skip
        except KeyError as e:
            raise ValueError("this pairing code is incomplete") from e


class PairingDesk:
    """Holds the single offer the PC is showing. The PC's own clock decides when it ends."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._offer: PairingOffer | None = None
        self._ends = 0.0

    def open(
        self,
        name: str,
        static_key: bytes,
        address: str | None = None,
        network: tuple[str, ...] = (),
    ) -> PairingOffer:
        secret, token = secrets.token_bytes(32), secrets.token_bytes(8)
        offer = PairingOffer(name, static_key, secret, token, address, network)
        with self._lock:
            self._offer, self._ends = offer, self._clock() + OFFER_SECONDS
        return offer

    def close(self) -> None:
        with self._lock:
            self._offer = None

    def find(self, token: bytes) -> PairingOffer | None:
        with self._lock:
            return self._current(token)

    def redeem(self, token: bytes) -> bool:
        """Use the offer up. True for exactly one caller, and only before it ends."""
        with self._lock:
            valid = self._current(token) is not None
            if valid:
                self._offer = None
            return valid

    def _current(self, token: bytes) -> PairingOffer | None:
        if self._offer is None or self._clock() >= self._ends:
            return None
        return self._offer if secrets.compare_digest(self._offer.token, token) else None
