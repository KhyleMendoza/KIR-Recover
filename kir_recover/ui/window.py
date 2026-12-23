"""The main window: drive picker, scanning, results."""

from __future__ import annotations

import ctypes
import os
import sys

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox, QStackedWidget

from .. import APP_NAME
from ..core.model import ScanResult
from ..core.scanner import deepen, scan
from ..core.volume import Drive, Volume, VolumeError
from . import theme
from .home import HomePage
from .recover_dialog import RecoverDialog
from .results import ResultsPage
from .scanning import ScanningPage
from .tasks import Task


def relaunch_as_admin() -> bool:
    """Ask Windows to start the app again, elevated. False if the person says no."""
    if getattr(sys, "frozen", False):
        program, args, folder = sys.executable, "", None
    else:
        folder = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        windowed = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        program = windowed if os.path.exists(windowed) else sys.executable
        args = "-m kir_recover"
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", program, args, folder, 1) > 32


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1240, 780)
        self.setMinimumSize(920, 560)
        self.home = HomePage()
        self.scanning = ScanningPage()
        self.results: ResultsPage | None = None
        self._volume: Volume | None = None
        self._source = ""
        self._name = ""
        self._task: Task | None = None
        self._stack = QStackedWidget()
        self._stack.addWidget(self.home)
        self._stack.addWidget(self.scanning)
        self.setCentralWidget(self._stack)
        self.home.scan_drive.connect(self.scan_drive)
        self.home.open_image.connect(self._pick_image)
        self.home.restart_as_admin.connect(self._restart)
        self.scanning.stop.connect(lambda: self._task and self._task.cancel())
        self._restyling = False

    # --- Scanning -----------------------------------------------------------------------

    def scan_drive(self, drive: Drive) -> None:
        self._begin(drive.device, drive.letter, drive.title, drive.ssd is not False)

    def _pick_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open a disk image", "",
                                              "Disk images (*.img *.dd *.raw *.bin);;All files (*)")
        if path:
            self.scan_image(path)

    def scan_image(self, path: str) -> None:
        self._begin(path, "Image", os.path.basename(path), True)

    def _begin(self, path: str, source: str, name: str, sample: bool) -> None:
        """``sample`` reads a bit of every file to see if it's intact: slow on hard drives."""
        self._drop_results()
        try:
            self._volume = Volume(path, name)
        except VolumeError as exc:
            self._scan_failed(str(exc), False)
            return
        volume = self._volume
        self._source, self._name = source, name
        self.scanning.begin(name, False)
        self._stack.setCurrentWidget(self.scanning)
        self._run(lambda p: scan(volume, source, p, sample_contents=sample), self._scanned, self._go_home)

    def _run(self, work, done, stopped) -> None:
        self._task = Task(work, self)
        self._task.progressed.connect(self.scanning.update_progress)
        self._task.succeeded.connect(done)
        self._task.stopped.connect(stopped)
        self._task.failed.connect(self._scan_failed)
        self._task.start()

    def _scanned(self, result: ScanResult) -> None:
        self.results = ResultsPage(self._volume, self._name, result)
        self.results.leave.connect(self._leave_results)
        self.results.deep_scan.connect(self._deep_scan)
        self.results.recover.connect(self._recover)
        self._stack.addWidget(self.results)
        self._stack.setCurrentWidget(self.results)

    def _deep_scan(self) -> None:
        volume, source, files = self._volume, self._source, self.results.result.files
        self.scanning.begin(self._name, True)
        self._stack.setCurrentWidget(self.scanning)
        self._run(lambda p: deepen(volume, source, files, p), self._deep_scanned,
                  lambda: self._stack.setCurrentWidget(self.results))

    def _deep_scanned(self, files) -> None:
        self._stack.setCurrentWidget(self.results)
        self.results.add_files(files)

    def _scan_failed(self, message: str, admin: bool) -> None:
        self._stack.setCurrentWidget(self.results or self.home)
        if admin:
            box = QMessageBox(QMessageBox.Icon.Information, APP_NAME,
                              f"{self._name} needs administrator access.\n\n{message}", parent=self)
            restart = box.addButton("Restart as administrator", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is restart:
                self._restart()
        else:
            QMessageBox.warning(self, APP_NAME, message)

    # --- After the scan --------------------------------------------------------------------

    def _recover(self, files) -> None:
        RecoverDialog(self._volume, self._source, files, self).exec()

    def _leave_results(self) -> None:
        if self.results and self.results.ticked:
            answer = QMessageBox.question(self, APP_NAME, "Leave these results? You'd need to scan again "
                                          "to get back to them.")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._go_home()

    def _go_home(self) -> None:
        self._drop_results()
        self.home.refresh()
        self._stack.setCurrentWidget(self.home)

    def _drop_results(self) -> None:
        if self.results:
            self.results.shut_down()
            self._stack.removeWidget(self.results)
            self.results.deleteLater()
            self.results = None
        if self._volume:
            self._volume.close()
            self._volume = None

    def _restart(self) -> None:
        if relaunch_as_admin():
            self.close()

    # --- Window events ------------------------------------------------------------------------

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            if self._stack.currentWidget() is self.home:
                self.home.refresh()
        elif event.type() == QEvent.Type.ThemeChange and not self._restyling:
            self._restyling = True
            QTimer.singleShot(0, self.restyle)

    def restyle(self) -> None:
        theme.apply(QApplication.instance())
        self.home.restyle()
        if self.results:
            self.results.restyle()
        self._restyling = False

    def closeEvent(self, event) -> None:
        if self._task and self._task.isRunning():
            self._task.cancel()
            self._task.wait(10_000)
        self._drop_results()
        super().closeEvent(event)
