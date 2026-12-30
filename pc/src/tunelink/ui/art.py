"""Pictures for songs, albums and playlists, loaded from the web while the window stays usable."""

from __future__ import annotations

import hashlib
import logging
import re
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QObject,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QImage,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkDiskCache,
    QNetworkReply,
    QNetworkRequest,
)

from tunelink.core.model import Track
from tunelink.media.covers import MAX_COVER, picture_type

from .icons import draw

log = logging.getLogger(__name__)

DISK_BYTES = 10**9  # unless the person chose another size
NO_LIMIT = 0
MEMORY_BYTES = 64 * 1024 * 1024
MAX_PICTURE_BYTES = 4 * 1024 * 1024
MAX_SIDE = 640
COVER_SIDE, MAX_COVER_SIDE = 1000, 1600  # of covers from music files: made this, if over that
SMALL_SIDE = 240
# A paired phone can send any address with a song, so only YouTube's picture servers are asked.
_HOSTS = re.compile(r"(.+\.)?(ytimg\.com|ggpht\.com|googleusercontent\.com)")
SAVED = "saved:"  # begins the name of a picture that isn't on the web
_SIZE_IN_URL = re.compile(r"=w\d+-h\d+")


def track_picture(track: Track) -> str | None:
    """Where it is on the web. For a file: a name under which only a saved picture is found."""
    if track.thumbnail_url:
        return track.thumbnail_url
    # yt-dlp's search of YouTube Music gives no pictures, but every video has this one.
    return (
        f"https://i.ytimg.com/vi/{track.video_id}/mqdefault.jpg"
        if track.video_id
        else SAVED + track.id
    )


def is_allowed(url: str) -> bool:
    u = QUrl(url)
    return u.isValid() and u.scheme() == "https" and bool(_HOSTS.fullmatch(u.host()))


class Art(QObject):
    """paint() draws the picture if it is here, or a coloured stand-in while it is fetched.
    loaded says to paint again."""

    loaded = Signal(str)

    def __init__(self, folder: Path, parent: QObject | None = None):
        super().__init__(parent)
        self._web = QNetworkAccessManager(self)
        self._disk = QNetworkDiskCache(self)
        self._disk.setCacheDirectory(str(folder))
        self.set_limit(DISK_BYTES)
        self._web.setCache(self._disk)
        self._web.finished.connect(self._arrived)
        self._memory: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._bytes = 0
        self._replies: dict[str, QNetworkReply] = {}
        self._failed: set[str] = set()
        self._saved: dict[str, Path] = {}  # covers of the library, by the address they show
        self._opening: set[str] = set()

    # --- painting -------------------------------------------------------------------

    def paint(
        self,
        painter: QPainter,
        box: QRectF,
        url: str | None,
        seed: str,
        *,
        radius: float = 6,
        glyph: str = "music",
    ) -> None:
        ratio = painter.device().devicePixelRatioF()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(box, radius, radius)
        picture = self._picture(url, box.size().toSize() * ratio)
        if picture:
            painter.setClipPath(shape)
            painter.drawPixmap(box, picture, QRectF(picture.rect()))
        else:
            first, second = stand_in(seed)
            fill = QLinearGradient(box.topLeft(), box.bottomRight())
            fill.setColorAt(0, first)
            fill.setColorAt(1, second)
            painter.fillPath(shape, fill)
            size = round(min(box.width(), box.height()) * 0.42)
            at = box.center() - QPointF(size / 2, size / 2)
            painter.setOpacity(0.75)
            draw(painter, glyph, "#FFFFFF", at.x(), at.y(), size)
        painter.restore()

    def tint(self, url: str | None, seed: str) -> QColor:
        """One colour that stands for the picture."""
        small = self._picture(url, QSize(1, 1))
        return small.toImage().pixelColor(0, 0) if small else stand_in(seed)[0]

    # --- fetching -------------------------------------------------------------------

    def _picture(self, url: str | None, size: QSize) -> QPixmap | None:
        """Cut to this shape, from memory. If it isn't there, it is fetched."""
        if not url:
            return None
        key = (url, size.width(), size.height())
        if key in self._memory:
            self._memory.move_to_end(key)
            return self._memory[key]
        source = f"{url}#large" if size.width() > 160 else url
        whole = self._memory.get((source,)) or self._memory.get((f"{url}#large",))
        if whole is None:
            self._fetch(url, source)
            if source == url or (whole := self._memory.get((url,))) is None:
                return None
        fill = Qt.AspectRatioMode.KeepAspectRatioByExpanding
        cut = whole.scaled(size, fill, Qt.TransformationMode.SmoothTransformation)
        x, y = (cut.width() - size.width()) // 2, (cut.height() - size.height()) // 2
        cut = cut.copy(x, y, size.width(), size.height())
        if source == url or (source,) in self._memory:
            self._keep(key, cut)
        return cut

    def use(self, saved: dict[str, Path]) -> None:
        """Pictures that are kept with the songs. They need no internet."""
        self._saved = saved

    def add(self, url: str, path: Path) -> None:
        if self._saved.get(url) == path:
            return
        self._saved[url] = path
        for source in (url, f"{url}#large"):
            self._failed.discard(source)
        self.loaded.emit(url)

    def _open(self, url: str, source: str, path: Path) -> None:
        self._opening.discard(source)
        try:
            data = QByteArray(path.read_bytes())
        except OSError as e:
            log.info("a saved cover can't be read: %s", e)
            data = QByteArray()
        picture = decode(data, SMALL_SIDE if source == url else MAX_SIDE)
        if picture is None:
            self._saved.pop(url, None)  # from the web then
        else:
            self._keep((source,), QPixmap.fromImage(picture))
        self.loaded.emit(url)

    def _fetch(self, url: str, source: str) -> None:
        if path := self._saved.get(url):
            if source not in self._opening:
                self._opening.add(source)
                # Not now, because this is called while painting.
                QTimer.singleShot(0, self, lambda: self._open(url, source, path))
            return
        if source in self._replies or source in self._failed or not is_allowed(url):
            return
        # The address of a YouTube Music picture says which size to send.
        wanted = _SIZE_IN_URL.sub("=w544-h544", url) if source != url else url
        request = QNetworkRequest(QUrl(wanted))
        request.setAttribute(
            QNetworkRequest.Attribute.CacheLoadControlAttribute,
            QNetworkRequest.CacheLoadControl.PreferCache,
        )
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        request.setTransferTimeout(20_000)
        reply = self._web.get(request)
        reply.setProperty("source", source)
        self._replies[source] = reply

    def _arrived(self, reply: QNetworkReply) -> None:
        source = reply.property("source")
        self._replies.pop(source, None)
        reply.deleteLater()
        ok = (
            reply.error() == QNetworkReply.NetworkError.NoError
            and reply.bytesAvailable() <= MAX_PICTURE_BYTES
        )
        picture = decode(reply.readAll()) if ok else None
        if picture is None:
            self._failed.add(source)  # until the app restarts, or retry()
            return
        self._keep((source,), QPixmap.fromImage(picture))
        self.loaded.emit(source.removesuffix("#large"))

    def retry(self) -> None:
        self._failed.clear()

    def _keep(self, key: tuple, picture: QPixmap) -> None:
        if old := self._memory.pop(key, None):
            self._bytes -= _bytes_of(old)
        self._memory[key] = picture
        self._bytes += _bytes_of(picture)
        while self._bytes > MEMORY_BYTES and len(self._memory) > 1:
            self._bytes -= _bytes_of(self._memory.popitem(last=False)[1])

    def set_limit(self, most: int) -> None:
        """How much of the disk pictures from the web may take. The oldest go first. The covers of
        saved songs are in the music folder and don't count."""
        self._disk.setMaximumCacheSize(most or 2**60)

    def disk_bytes(self) -> int:
        return self._disk.cacheSize()

    def clear(self) -> None:
        self._disk.clear()
        self._memory.clear()
        self._bytes = 0
        self._failed.clear()

    def stop(self) -> None:
        for reply in list(self._replies.values()):
            reply.abort()


def fit_cover(data: bytes) -> bytes | None:
    """A cover from a music file, in a size that devices keep and send. Files hold some of many
    megabytes. None if it isn't a picture."""
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    size = QImageReader(buffer).size()
    fits = 0 < max(size.width(), size.height()) <= MAX_COVER_SIDE
    if fits and len(data) <= MAX_COVER and picture_type(data):
        return data
    picture = decode(QByteArray(data), COVER_SIDE)
    if picture is None:
        return None
    # JPEG has no transparency, and would show it as black.
    whole = QImage(picture.size(), QImage.Format.Format_RGB32)
    whole.fill(QColor("white"))
    painter = QPainter(whole)
    painter.drawImage(0, 0, picture)
    painter.end()
    for quality in (90, 75, 50):
        out = QBuffer()
        out.open(QBuffer.OpenModeFlag.WriteOnly)
        whole.save(out, "JPEG", quality)
        if 0 < out.size() <= MAX_COVER:
            return bytes(out.data())
    return None


def decode(data: QByteArray, side: int = MAX_SIDE) -> QImage | None:
    buffer = QBuffer(data)
    buffer.open(QBuffer.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if not size.isValid() or max(size.width(), size.height()) > 8000:
        return None
    if max(size.width(), size.height()) > side:
        reader.setScaledSize(size.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio))
    picture = reader.read()
    return None if picture.isNull() else picture


def stand_in(seed: str) -> tuple[QColor, QColor]:
    """Two colours that always belong to the same song or playlist."""
    number = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:4])
    hue = number % 360
    return QColor.fromHsl(hue, 105, 118), QColor.fromHsl((hue + 38) % 360, 120, 62)


def _bytes_of(p: QPixmap) -> int:
    return p.width() * p.height() * 4


def first_picture(tracks: Iterable[Track]) -> str | None:
    """From the web if there is one: a file may have no picture at all."""
    found = [u for t in tracks if (u := track_picture(t))]
    return next((u for u in found if not u.startswith(SAVED)), found[0] if found else None)
