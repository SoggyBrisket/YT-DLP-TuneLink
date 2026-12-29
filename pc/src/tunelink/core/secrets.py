"""Keeps small secrets on disk, readable only by the person signed in.

On Windows they are encrypted with DPAPI, so a copy of the file is useless on another PC or in
another Windows account. A program running as the same person can still ask Windows to open it;
DPAPI does not protect against that. Elsewhere, which means development only, the content is
plain and protected by file permissions.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


class Unreadable(Exception):
    """The file is damaged, or was made on another PC or in another Windows account."""


def save(path: Path, tag: bytes, purpose: bytes, secret: bytes) -> None:
    """Replace the file. The tag says what the file holds, and the purpose keeps one kind of
    secret from being opened as another."""
    if sys.platform == "win32":
        data = tag + b" dpapi\n" + _dpapi("CryptProtectData", secret, purpose)
    else:
        data = tag + b" plain\n" + secret
    # mkstemp makes the file private from the start. The rename means there is never half a file.
    handle, temporary = tempfile.mkstemp(prefix=".key-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def unlock(saved: bytes, tag: bytes, purpose: bytes) -> bytes:
    """What `save` was given, from the content of its file."""
    dpapi, plain = tag + b" dpapi\n", tag + b" plain\n"
    if saved.startswith(dpapi) and sys.platform == "win32":
        try:
            return _dpapi("CryptUnprotectData", saved[len(dpapi) :], purpose)
        except OSError as e:
            raise Unreadable("Windows could not unlock it") from e
    if saved.startswith(plain) and sys.platform != "win32":
        return saved[len(plain) :]
    raise Unreadable("the file is damaged or came from another computer")


def _dpapi(function: str, data: bytes, purpose: bytes) -> bytes:
    """Call CryptProtectData or CryptUnprotectData for the current Windows user."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    def blob(value: bytes) -> tuple[Blob, ctypes.Array]:
        buffer = ctypes.create_string_buffer(value, len(value))
        return Blob(len(value), ctypes.cast(buffer, ctypes.c_void_p)), buffer

    call = getattr(ctypes.WinDLL("crypt32", use_last_error=True), function)
    pointer = ctypes.POINTER(Blob)
    call.argtypes = [
        pointer, ctypes.c_void_p, pointer, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        pointer,
    ]  # fmt: skip
    call.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p

    source, keep_source = blob(data)
    entropy, keep_entropy = blob(purpose)
    result = Blob()
    no_prompts = 1  # CRYPTPROTECT_UI_FORBIDDEN
    if not call(
        ctypes.byref(source), None, ctypes.byref(entropy), None, None, no_prompts,
        ctypes.byref(result),
    ):  # fmt: skip
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(result.data, 0, result.size)
        free(result.data)
