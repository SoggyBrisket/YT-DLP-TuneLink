"""Song pictures kept on this device, so that they are there without the internet."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from tunelink.core.model import CoverFile
from tunelink.core.store import Store

MAX_COVER = 512 * 1024
SUFFIXES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def picture_type(data: bytes) -> str | None:
    """By how the file begins: neither a web server nor a peer is believed."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class CoverFolder:
    """Files are named by what is in them, so the songs of an album share one."""

    def __init__(self, root: Path, store: Store):
        self.root = root
        self._store = store

    def find(self, track_id: str) -> Path | None:
        return self.path_of(self._store.cover(track_id))

    def path_of(self, c: CoverFile | None) -> Path | None:
        path = self.root / c.path if c else None
        return path if path and path.is_file() else None

    def adopt(self, track_id: str, data: bytes) -> CoverFile:
        mime = picture_type(data)
        if mime is None or len(data) > MAX_COVER:
            raise ValueError("not a picture that can be kept")
        digest = hashlib.sha256(data).hexdigest()
        target = self.root / (digest[:32] + SUFFIXES[mime])
        if not target.is_file():
            self.root.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(prefix=".new-", dir=self.root)
            try:
                with os.fdopen(handle, "wb") as f:
                    f.write(data)
                os.replace(name, target)
            except BaseException:
                Path(name).unlink(missing_ok=True)
                raise
        c = CoverFile(track_id, target.name, len(data), digest, mime)
        self._store.set_cover(c)
        return c

    def share(self, track_id: str, sha256: str) -> bool:
        """Use a picture that another song already has here."""
        c = self._store.cover_by_hash(sha256)
        if self.path_of(c) is None:
            return False
        self._store.set_cover(CoverFile(track_id, c.path, c.size, c.sha256, c.mime))
        return True

    def by_picture(self, sha256: str) -> Path | None:
        return self.path_of(self._store.cover_by_hash(sha256))
