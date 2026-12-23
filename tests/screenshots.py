"""Redraws the README screenshots in docs/ from sample data: ``python tests/screenshots.py``."""

import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]

from PySide6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import demo  # noqa: E402
from kir_recover.core.volume import Drive  # noqa: E402
from kir_recover.ui import home, recover_dialog, theme  # noqa: E402
from kir_recover.ui.recover_dialog import RecoverDialog  # noqa: E402
from kir_recover.ui.window import MainWindow  # noqa: E402

GB = 1 << 30
DRIVES = [Drive("C:", "Windows", "NTFS", 476 * GB, 190 * GB, False, True),
          Drive("D:", "Data", "NTFS", 931 * GB, 420 * GB, False, False),
          Drive("E:", "USB STICK", "exFAT", 58 * GB, 41 * GB, True, None)]


def wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def save(widget, name: str) -> None:
    wait(350)
    widget.grab().save(os.path.join(ROOT, "docs", f"{name}.png"))


def main() -> None:
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    home.list_drives = lambda: DRIVES
    home.is_admin = lambda: True
    app = QApplication([])
    app.setStyle("Fusion")
    theme.force(theme.LIGHT)
    theme.apply(app)
    with tempfile.TemporaryDirectory() as folder:
        image = os.path.join(folder, "demo.img")
        with open(image, "wb") as out:
            out.write(demo.build())
        window = MainWindow()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(1180, 700)
        window.show()
        window.home._group.buttons()[1].click()
        save(window, "drives")
        window._begin(image, "D:", "Data (D:)", True)
        end = time.monotonic() + 15
        while window.results is None and time.monotonic() < end:
            wait(50)
        page = window.results
        trip = page.model.items[0]
        page.model.tick([trip], True)
        page._table.selectRow(0)
        save(window, "results")
        dialog = RecoverDialog(window._volume, "D:", list(page.ticked.values()), window)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        recover_dialog.free_space = lambda _: 420 * GB
        is_dir, os.path.isdir = os.path.isdir, lambda _: True
        dialog._path.setText("D:\\Recovered")
        os.path.isdir = is_dir
        dialog.show()
        save(dialog, "recover")
        theme.force(theme.DARK)
        window.restyle()
        page.go(trip)
        page._as_grid.click()
        page._table.selectRow(2)
        wait(400)
        save(window, "thumbnails-dark")
        window.close()


if __name__ == "__main__":
    main()
