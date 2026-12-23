"""Builds the app into dist/. Needs: pip install pyinstaller"""

import os
import struct
import subprocess
import sys

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication

from kir_recover.ui import theme


def write_icon(path: str) -> None:
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        theme.app_pixmap(size).save(buffer, "PNG")
        images.append((size, bytes(buffer.data())))
    at = 6 + 16 * len(images)
    head, body = struct.pack("<HHH", 0, 1, len(images)), b""
    for size, data in images:
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), at + len(body))
        body += data
    with open(path, "wb") as out:
        out.write(head + body)


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    app = QGuiApplication(sys.argv)
    os.makedirs("build", exist_ok=True)
    write_icon("build/app.ico")
    sys.exit(subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", "KIR-Recover.spec"]))
