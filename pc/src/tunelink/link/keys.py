"""Keeps this device's private key on disk. `core/secrets.py` says how it is protected."""

from __future__ import annotations

from pathlib import Path

from tunelink.core import secrets

from .secure import Identity

_TAG = b"TLKEY1"
_PURPOSE = b"TuneLink device key"
_KEY_BYTES = 32


class KeyUnavailable(Exception):
    """There is a saved key, but it can't be opened. It is never replaced without asking,
    because every paired device would have to be paired again."""


def load_or_create(path: Path) -> Identity:
    try:
        saved = path.read_bytes()
    except FileNotFoundError:
        identity = Identity.generate()
        _save(path, identity)
        return identity
    except OSError as e:
        raise KeyUnavailable(f"the key file could not be read: {e}") from e
    return Identity(_open(saved))


def replace(path: Path) -> Identity:
    """Start over with a new key. Every device has to be paired again after this."""
    identity = Identity.generate()
    _save(path, identity)
    return identity


def _save(path: Path, identity: Identity) -> None:
    secrets.save(path, _TAG, _PURPOSE, identity.private_key)


def _open(saved: bytes) -> bytes:
    try:
        key = secrets.unlock(saved, _TAG, _PURPOSE)
    except secrets.Unreadable as e:
        raise KeyUnavailable(f"the key could not be opened: {e}") from e
    if len(key) != _KEY_BYTES:
        raise KeyUnavailable("the key file is damaged")
    return key
