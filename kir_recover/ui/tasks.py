"""Running slow work off the interface thread."""

from __future__ import annotations

import time
import traceback
from typing import Callable

from PySide6.QtCore import (QBuffer, QIODevice, QObject, QRunnable, QSize, Qt, QThread, QThreadPool,
                            Signal)
from PySide6.QtGui import QImage, QImageReader

from ..core.model import Cancelled, DeletedFile, Health, Progress, read_file
from ..core.volume import NeedsAdmin, Volume, VolumeError

IMAGE_TYPES = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "ico"}
_MAX_IMAGE = 60 << 20


class Task(QThread):
    """Runs ``work(progress)`` and reports how it went. Exactly one end signal fires."""

    progressed = Signal(str, float, int)
    succeeded = Signal(object)
    failed = Signal(str, bool)  # message, needs administrator
    stopped = Signal()

    def __init__(self, work: Callable[[Progress], object], parent: QObject | None = None):
        super().__init__(parent)
        self._work = work
        self._last = 0.0
        self.progress = Progress(self._report)

    def _report(self, text: str, fraction: float, found: int) -> None:
        now = time.monotonic()
        if now - self._last > 0.06:  # Don't flood the interface with updates.
            self._last = now
            self.progressed.emit(text, fraction, found)

    def cancel(self) -> None:
        self.progress.cancel()

    def run(self) -> None:
        try:
            result = self._work(self.progress)
        except Cancelled:
            self.stopped.emit()
        except NeedsAdmin as exc:
            self.failed.emit(str(exc), True)
        except (VolumeError, OSError) as exc:
            self.failed.emit(str(exc), False)
        except Exception as exc:  # A bug must not leave the window stuck on "Scanning".
            traceback.print_exc()
            self.failed.emit(f"Something unexpected went wrong: {exc}", False)
        else:
            self.succeeded.emit(result)


def load_image(volume: Volume, file: DeletedFile, box: QSize) -> QImage:
    if file.ext not in IMAGE_TYPES or file.size > _MAX_IMAGE or file.health == Health.LOST:
        return QImage()
    data = b"".join(read_file(volume, file))
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and (size.width() > box.width() or size.height() > box.height()):
        reader.setScaledSize(size.scaled(box, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


class _Job(QRunnable):
    def __init__(self, loader: "Loader", token: int, file: DeletedFile, box: QSize, text: bool):
        super().__init__()
        self.args = loader, token, file, box, text

    def run(self) -> None:
        loader, token, file, box, text = self.args
        if token < loader.oldest:
            return
        image, sample = QImage(), b""
        try:
            image = load_image(loader.volume, file, box)
            if text and image.isNull() and file.health != Health.LOST:
                sample = b"".join(read_file(loader.volume, file, 4096))
        except Exception:
            pass  # No preview is a normal outcome for a damaged file.
        try:
            loader.ready.emit(token, file, image, sample)
        except RuntimeError:
            pass  # The window closed while this was loading.


class Loader(QObject):
    """Loads previews one at a time, newest request first."""

    ready = Signal(int, object, QImage, bytes)

    def __init__(self, volume: Volume, parent: QObject | None = None):
        super().__init__(parent)
        self.volume = volume
        self.oldest = 0  # Requests older than this are no longer wanted.
        self._token = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)

    def request(self, file: DeletedFile, box: QSize, text: bool = False) -> int:
        self._token += 1
        self._pool.start(_Job(self, self._token, file, box, text), self._token)
        return self._token

    def forget(self) -> None:
        self.oldest = self._token + 1

    def shut_down(self) -> None:
        self._pool.clear()
        self.forget()
        self._pool.waitForDone(5000)
