"""Encrypted, mutually authenticated channel over a ByteStream, using the Noise framework.

Pairing    Noise_IKpsk2: the QR code gives the phone the PC's key and a one-time secret.
Reconnect  Noise_IK: both sides already trust each other's key.

In both, the first handshake message can be a replay. The responder therefore changes
nothing until the first encrypted message arrives. Wire format: docs/protocol.md.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from noise.connection import Keypair, NoiseConnection
from noise.exceptions import NoiseInvalidMessage

from .pairing import PairingDesk, PairingOffer
from .stream import ByteStream, StreamClosed

MAGIC = b"TL\x01"  # last byte: protocol version
PAIR, RECONNECT = b"P", b"R"
TOKEN_BYTES = 8
_SUITE = "25519_ChaChaPoly_SHA256"
MAX_PLAINTEXT = 65535 - 16
HANDSHAKE_SECONDS = 15


class HandshakeFailed(Exception):
    pass


@dataclass(frozen=True)
class Identity:
    private_key: bytes

    @classmethod
    def generate(cls) -> Identity:
        return cls(X25519PrivateKey.generate().private_bytes_raw())

    @property
    def public_key(self) -> bytes:
        key = X25519PrivateKey.from_private_bytes(self.private_key)
        return key.public_key().public_bytes_raw()

    def __repr__(self) -> str:
        return f"Identity(public_key={self.public_key.hex()})"


class SecureChannel:
    def __init__(self, stream: ByteStream, noise: NoiseConnection, peer_key: bytes):
        self._stream = stream
        self._noise = noise
        self._write_lock = threading.Lock()  # the nonce order must match the wire order
        self.peer_key = peer_key

    def send(self, plaintext: bytes) -> None:
        with self._write_lock:
            _write(self._stream, self._noise.encrypt(plaintext))

    def recv(self) -> bytes:
        data = _read(self._stream)
        try:
            return bytes(self._noise.decrypt(data))
        except (InvalidTag, NoiseInvalidMessage) as e:
            self._stream.close()
            raise StreamClosed("a message was altered on the way") from e

    def set_timeout(self, seconds: float | None) -> None:
        self._stream.set_timeout(seconds)

    def close(self) -> None:
        self._stream.close()


def _write(stream: ByteStream, data: bytes) -> None:
    stream.write(len(data).to_bytes(2, "big") + bytes(data))


def _read(stream: ByteStream) -> bytes:
    return stream.read_exactly(int.from_bytes(stream.read_exactly(2), "big"))


def _noise(pattern: str, identity: Identity, prologue: bytes, secret: bytes | None):
    noise = NoiseConnection.from_name(f"Noise_{pattern}_{_SUITE}".encode())
    noise.set_prologue(prologue)
    noise.set_keypair_from_private_bytes(Keypair.STATIC, identity.private_key)
    if secret is not None:
        noise.set_psks(secret)
    return noise


def pair(stream: ByteStream, identity: Identity, offer: PairingOffer) -> SecureChannel:
    """The side that scanned the code."""
    prologue = MAGIC + PAIR + offer.token
    return _initiate(stream, identity, "IKpsk2", prologue, offer.static_key, offer.secret)


def reconnect(stream: ByteStream, identity: Identity, peer_key: bytes) -> SecureChannel:
    return _initiate(stream, identity, "IK", MAGIC + RECONNECT, peer_key, None)


def _initiate(stream, identity, pattern, prologue, peer_key, secret) -> SecureChannel:
    noise = _noise(pattern, identity, prologue, secret)
    noise.set_as_initiator()
    noise.set_keypair_from_public_bytes(Keypair.REMOTE_STATIC, peer_key)
    try:
        stream.set_timeout(HANDSHAKE_SECONDS)
        noise.start_handshake()
        stream.write(prologue)
        _write(stream, noise.write_message())
        noise.read_message(_read(stream))
    except (InvalidTag, ValueError, StreamClosed) as e:
        stream.close()
        raise HandshakeFailed("the other device did not accept the connection") from e
    return SecureChannel(stream, noise, peer_key)


@dataclass(frozen=True)
class Accepted:
    channel: SecureChannel
    token: bytes | None  # set when pairing: redeem it after the first encrypted message


def accept(
    stream: ByteStream,
    identity: Identity,
    desk: PairingDesk,
    is_paired: Callable[[bytes], bool],
) -> Accepted:
    """The side that showed the code. Every refusal looks the same from outside."""
    try:
        stream.set_timeout(HANDSHAKE_SECONDS)
        prologue = stream.read_exactly(len(MAGIC) + 1)
        if prologue[:-1] != MAGIC:
            raise HandshakeFailed("unknown protocol version")
        mode, token, secret = prologue[-1:], None, None
        if mode == PAIR:
            token = stream.read_exactly(TOKEN_BYTES)
            prologue += token
            offer = desk.find(token)
            if offer is None:
                raise HandshakeFailed("no such pairing code, or it has expired")
            secret = offer.secret
        elif mode != RECONNECT:
            raise HandshakeFailed("unknown connection type")
        noise = _noise("IKpsk2" if secret else "IK", identity, prologue, secret)
        noise.set_as_responder()
        noise.start_handshake()
        noise.read_message(_read(stream))
        peer_key = bytes(noise.noise_protocol.handshake_state.rs.public_bytes)
        if mode == RECONNECT and not is_paired(peer_key):
            raise HandshakeFailed("that device is not paired")
        _write(stream, noise.write_message())
        return Accepted(SecureChannel(stream, noise, peer_key), token)
    except (InvalidTag, ValueError, StreamClosed) as e:
        stream.close()
        raise HandshakeFailed("the connection could not be verified") from e
    except HandshakeFailed:
        stream.close()
        raise
