from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtCore import QBuffer, QIODevice
import struct

a = []
b = []
sizes = [16, 24, 32, 48, 64, 128, 256]
for size in sizes:
    im = QImage(size, size, QImage.Format_ARGB32)
    im.fill(0)
    p = QPainter(im)
    QSvgRenderer("logo.svg").render(p)
    p.end()
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    im.save(buf, "PNG")
    data = bytes(buf.data())
    a.append(
        struct.pack(
            "<BBBBHHII",
            size % 256,
            size % 256,
            0,
            0,
            1,
            32,
            len(data),
            6 + 16 * len(sizes) + sum(map(len, b)),
        )
    )
    b.append(data)
open("kiwi.ico", "wb").write(struct.pack("<HHH", 0, 1, len(a)) + b"".join(a + b))
