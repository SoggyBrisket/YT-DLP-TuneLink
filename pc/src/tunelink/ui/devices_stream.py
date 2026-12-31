"""Plays a song straight from a connected device, without adding it to the music folder."""

from __future__ import annotations

import logging
import tempfile
import threading

from PySide6.QtCore import QIODevice, QObject

from tunelink.core.model import LocalFile
from tunelink.link.manager import DeviceLink
from tunelink.link.session import ProtocolError, RemoteError
from tunelink.link.stream import StreamClosed
from tunelink.media.played import Reading

log = logging.getLogger(__name__)

BLOCK = 64 * 1024  # about a third of a second over Bluetooth, so seeking feels quick


class RemoteAudio:
    """A remote file that fills a temporary one in the background, starting at the place last
    read. Reading waits for the data. Once it is all here, a lost link no longer matters."""

    def __init__(self, link: DeviceLink, f: LocalFile):
        self.size = f.size
        self.error: str | None = None
        self._link, self._file = link, f
        self._blocks = -(-f.size // BLOCK)
        self._have = bytearray(self._blocks)
        self._next = 0
        self._closed = False
        self._changed = threading.Condition()
        self._disk = tempfile.TemporaryFile(prefix="tunelink-")
        self._thread = threading.Thread(target=self._fill, name="stream", daemon=True)
        self._thread.start()

    @property
    def is_complete(self) -> bool:
        with self._changed:
            return 0 not in self._have

    def read(self, offset: int, length: int) -> bytes:
        """Up to length bytes, or b"" at the end, after close() or when the link is lost."""
        length = min(length, self.size - offset, BLOCK - offset % BLOCK)
        if length <= 0:
            return b""
        block = offset // BLOCK
        with self._changed:
            self._next = block
            while not self._have[block]:
                if self._closed or self.error:
                    return b""
                self._changed.wait()
            if self._closed:
                return b""
            self._disk.seek(offset)
            return self._disk.read(length)

    def read_all(self) -> bytes:
        """The whole file, once it is complete."""
        parts, at = [], 0
        while part := self.read(at, BLOCK):
            parts.append(part)
            at += len(part)
        return b"".join(parts)

    def available(self, offset: int) -> int:
        """Bytes that can still be read from offset on, or 0 if none will ever come."""
        with self._changed:
            over = self._closed or offset >= self.size
            if over or (self.error and not self._have[offset // BLOCK]):
                return 0
            return self.size - offset

    def close(self) -> None:
        """Wakes a waiting read. Never waits for the network."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()

    def _fill(self) -> None:
        try:
            while (block := self._choose()) is not None:
                offset = block * BLOCK
                data = self._link.read(self._file, offset, BLOCK)
                with self._changed:
                    self._disk.seek(offset)
                    self._disk.write(data)
                    self._have[block] = 1
                    self._changed.notify_all()
        except (StreamClosed, RemoteError, ProtocolError, OSError) as e:
            log.info("streaming stopped: %s", e)
            with self._changed:
                self.error = str(e)
                self._changed.notify_all()
        finally:
            with self._changed:
                while not self._closed:  # what did arrive can still be played
                    self._changed.wait()
                self._disk.close()

    def _choose(self) -> int | None:
        """The first block still needed from the reading position on, then any before it."""
        with self._changed:
            while not self._closed:
                block = self._have.find(0, self._next)
                if block < 0:
                    block = self._have.find(0)
                if block >= 0:
                    return block
                self._changed.wait()  # it is all here: stay until close() to tidy up
        return None


class RemoteDevice(QIODevice):
    """RemoteAudio, or a song from YouTube that is still arriving (played.Reading), in the form
    Qt's player reads. Qt calls readData on its own thread."""

    def __init__(self, audio: RemoteAudio | Reading, parent: QObject | None = None):
        super().__init__(parent)
        self.audio = audio
        self.open(QIODevice.OpenModeFlag.ReadOnly | QIODevice.OpenModeFlag.Unbuffered)

    def isSequential(self) -> bool:
        return False

    def size(self) -> int:
        return self.audio.size

    def bytesAvailable(self) -> int:
        # Zero means the end. Without it Qt's player would ask for ever after the data stops.
        return self.audio.available(self.pos())

    def readData(self, length: int) -> bytes:
        return self.audio.read(self.pos(), length)

    def writeData(self, data: bytes, length: int) -> int:
        return -1
