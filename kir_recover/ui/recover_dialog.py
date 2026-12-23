"""Choosing where to save, saving, and the outcome."""

from __future__ import annotations

import os

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QProgressBar, QPushButton, QStackedWidget, QVBoxLayout,
                               QWidget)

from ..core.model import DeletedFile, format_size
from ..core.recover import RecoveryReport, free_space, recover
from ..core.volume import Volume, list_drives
from . import theme
from .models import CheckBox, count_files
from .tasks import Task


def suggest_destination(source: str) -> str:
    """A folder on any drive other than ``source`` ("C:"), or "" if there isn't one."""
    desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
    if desktop and os.path.splitdrive(desktop)[0].upper() != source.upper():
        return os.path.normpath(desktop)
    others = [d for d in list_drives() if d.letter != source and d.free]
    return max(others, key=lambda d: d.free).letter + "\\" if others else ""


class RecoverDialog(QDialog):
    def __init__(self, volume: Volume, source: str, files: list[DeletedFile], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Recover files")
        self.setMinimumWidth(540)
        self._volume, self._source, self._files = volume, source, files
        self._size = sum(f.size for f in files)
        self._task: Task | None = None
        self.report: RecoveryReport | None = None
        self._pages = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 20)
        outer.addWidget(self._pages)
        self._pages.addWidget(self._choose_page())
        self._pages.addWidget(self._progress_page())
        self._pages.addWidget(self._done_page())
        self._path.setText(suggest_destination(source))
        self._check()

    # --- Pages ----------------------------------------------------------------------

    def _choose_page(self) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        column.addWidget(QLabel(f"Recover {count_files(len(self._files))}", objectName="heading"))
        column.addWidget(QLabel(f"{format_size(self._size)} in total. Where should they go?",
                                objectName="muted"))
        row = QHBoxLayout()
        self._path = QLineEdit(placeholderText="Choose a folder on another drive")
        self._path.textChanged.connect(self._check)
        browse = QPushButton("Browse")
        browse.clicked.connect(self._browse)
        row.addWidget(self._path, 1)
        row.addWidget(browse)
        column.addLayout(row)
        self._note = QLabel(objectName="muted", wordWrap=True)
        column.addWidget(self._note)
        self._danger = QWidget(objectName="notice")
        self._danger.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        inner = QVBoxLayout(self._danger)
        inner.setContentsMargins(14, 12, 14, 12)
        warning = QLabel(f"This is the drive you're recovering from ({self._source}). Saving here can "
                         "overwrite the files you're trying to get back. Use another drive or a USB "
                         "stick if you can.", wordWrap=True)
        warning.setFixedWidth(462)
        inner.addWidget(warning)
        self._warning = warning
        self._anyway = CheckBox("Save here anyway")
        self._anyway.toggled.connect(self._check)
        inner.addWidget(self._anyway)
        column.addWidget(self._danger)
        self._keep = CheckBox("Keep the original folders")
        self._keep.setChecked(True)
        column.addWidget(self._keep)
        column.addSpacing(8)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self._go = QPushButton(f"Recover {count_files(len(self._files))}", objectName="primary", default=True)
        self._go.clicked.connect(self._start)
        column.addStretch()
        column.addLayout(self._buttons(cancel, self._go))
        return page

    def _progress_page(self) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        column.addWidget(QLabel("Recovering your files", objectName="heading"))
        self._now = QLabel(objectName="muted")
        self._now.setMaximumWidth(490)
        self._bar = QProgressBar(textVisible=False)
        self._bar.setRange(0, 1000)
        column.addWidget(self._now)
        column.addWidget(self._bar)
        column.addStretch()
        self._stop = QPushButton("Stop")
        self._stop.clicked.connect(self._cancel)
        column.addLayout(self._buttons(self._stop))
        return page

    def _done_page(self) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        self._outcome = QLabel(objectName="heading", wordWrap=True)
        self._detail = QLabel(objectName="muted", wordWrap=True)
        self._detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._problems = QPlainTextEdit(readOnly=True)
        self._problems.setFixedHeight(120)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        self._open = QPushButton("Open folder", objectName="primary")
        self._open.clicked.connect(lambda: os.startfile(self.report.folder))
        column.addWidget(self._outcome)
        column.addWidget(self._detail)
        column.addWidget(self._problems)
        column.addStretch()
        column.addLayout(self._buttons(close, self._open))
        return page

    @staticmethod
    def _buttons(*buttons: QPushButton) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addStretch()
        for button in buttons:
            row.addWidget(button)
        return row

    # --- Behaviour --------------------------------------------------------------------

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Save recovered files in", self._path.text())
        if folder:
            self._path.setText(os.path.normpath(folder))

    def _check(self) -> None:
        path = self._path.text().strip()
        same = bool(path) and os.path.splitdrive(os.path.abspath(path))[0].upper() == self._source.upper()
        self._danger.setVisible(same)
        ready = os.path.isdir(path)
        note = ""
        if path and not ready:
            note = "That folder doesn't exist. Choose one with Browse."
        elif ready:
            free = free_space(path)
            note = f"{format_size(free)} free there. A new folder with today's date will be made for them."
            if free < self._size:
                note = f"Only {format_size(free)} free there. These files need {format_size(self._size)}."
                ready = False
        elif not path:
            note = "Plug in a USB stick or another drive to save to, then choose Browse."
        self._note.setText(note)
        self._fit()
        self._go.setEnabled(ready and (not same or self._anyway.isChecked()))

    def _fit(self) -> None:
        """Give the wrapped warning its full height, which Qt only knows once it's styled."""
        self._warning.ensurePolished()
        self._warning.setMinimumHeight(self._warning.heightForWidth(462))
        self.layout().activate()
        self.adjustSize()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._fit()

    def _start(self) -> None:
        path, keep = os.path.normpath(self._path.text().strip()), self._keep.isChecked()
        self._task = Task(lambda p: recover(self._volume, self._files, path, keep, p), self)
        self._task.progressed.connect(self._progress)
        self._task.succeeded.connect(self._finished)
        self._task.stopped.connect(self.reject)
        self._task.failed.connect(self._failed)
        self._pages.setCurrentIndex(1)
        self._task.start()

    def _progress(self, text: str, fraction: float, _found: int) -> None:
        self._now.setText(self._now.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, 480))
        self._bar.setValue(round(fraction * 1000))

    def _cancel(self) -> None:
        self._stop.setEnabled(False)
        self._stop.setText("Stopping…")
        if self._task:
            self._task.cancel()

    def _finished(self, report: RecoveryReport) -> None:
        self.report = report
        saved = count_files(len(report.saved))
        self._outcome.setText(f"Stopped after recovering {saved}" if report.stopped else
                              f"Recovered {saved}" if report.saved else "Nothing could be recovered")
        text = f"Saved in {report.folder}"
        if any(f.health for f in report.saved):
            text += "\nSome were marked damaged, so open those to check them."
        self._detail.setText(text if report.saved or report.failed else "")
        self._problems.setVisible(bool(report.failed))
        self._problems.setPlainText("\n".join(f"{f.name}: {why}" for f, why in report.failed))
        self._pages.setCurrentIndex(2)

    def _failed(self, message: str, _admin: bool) -> None:
        self._outcome.setText("The files couldn't be saved")
        self._detail.setText(message)
        self._problems.hide()
        self._open.hide()
        self._pages.setCurrentIndex(2)

    def reject(self) -> None:
        if self._task and self._task.isRunning():
            self._cancel()
            return
        super().reject()
