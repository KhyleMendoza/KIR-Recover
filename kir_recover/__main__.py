"""Run with ``python -m kir_recover``, or ``python -m kir_recover disk.img``."""

import ctypes
import sys

from PySide6.QtWidgets import QApplication

from kir_recover import APP_NAME
from kir_recover.ui import theme
from kir_recover.ui.window import MainWindow


def main() -> int:
    # Gives the app its own taskbar icon instead of Python's.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("KIR.Recover")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setWindowIcon(theme.app_icon())
    theme.apply(app)
    window = MainWindow()
    window.show()
    if len(sys.argv) > 1:
        window.scan_image(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
