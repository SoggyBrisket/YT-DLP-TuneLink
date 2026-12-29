"""Makes tunelink.ico from icon.svg: python packaging/make_icon.py, after changing the drawing."""

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

HERE = Path(__file__).parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 256)


def png(size: int) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    QSvgRenderer(str(HERE / "icon.svg")).render(p)
    p.end()
    out = QBuffer()
    out.open(QBuffer.OpenModeFlag.WriteOnly)
    image.save(out, "PNG")
    return out.data().data()


pictures = [png(s) for s in SIZES]
at = 6 + 16 * len(SIZES)
head = struct.pack("<HHH", 0, 1, len(SIZES))
for size, data in zip(SIZES, pictures, strict=True):
    head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), at)
    at += len(data)
target = HERE.parent / "src" / "tunelink" / "ui" / "tunelink.ico"
target.write_bytes(head + b"".join(pictures))
