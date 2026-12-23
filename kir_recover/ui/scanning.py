"""Shown while a scan runs."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget


class ScanningPage(QWidget):
    stop = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._title = QLabel(objectName="title")
        self._step = QLabel(objectName="muted")
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._found = QLabel(objectName="heading")
        self._left = QLabel(objectName="muted")
        self._button = QPushButton()
        self._button.clicked.connect(self._stop)
        box = QWidget()
        box.setFixedWidth(520)
        column = QVBoxLayout(box)
        column.setSpacing(10)
        column.addWidget(self._title)
        column.addWidget(self._step)
        column.addSpacing(8)
        column.addWidget(self._bar)
        row = QHBoxLayout()
        row.addWidget(self._found)
        row.addStretch()
        row.addWidget(self._left)
        column.addLayout(row)
        column.addSpacing(14)
        column.addWidget(self._button, 0, Qt.AlignmentFlag.AlignLeft)
        outer = QVBoxLayout(self)
        outer.addWidget(box, 0, Qt.AlignmentFlag.AlignCenter)

    def begin(self, name: str, deep: bool) -> None:
        self._deep = deep
        self._start = time.monotonic()
        self._title.setText(f"{'Deep scanning' if deep else 'Scanning'} {name}")
        self._step.setText("Opening the drive")
        self._bar.setRange(0, 0)
        self._found.setText("")
        self._left.setText("")
        self._button.setText("Stop and show what was found" if deep else "Stop")
        self._button.setEnabled(True)

    def update_progress(self, text: str, fraction: float, found: int) -> None:
        self._step.setText(text)
        self._found.setText(f"{found:,} found" if found else "")
        if fraction < 0:
            self._bar.setRange(0, 0)
            return
        self._bar.setRange(0, 1000)
        self._bar.setValue(round(fraction * 1000))
        spent = time.monotonic() - self._start
        if self._deep and spent > 8 and fraction > 0.004:
            minutes = spent * (1 - fraction) / fraction / 60
            self._left.setText("Less than a minute left" if minutes < 1 else
                               f"About {minutes:.0f} min left" if minutes < 90 else
                               f"About {minutes / 60:.0f} hours left")

    def _stop(self) -> None:
        self._button.setEnabled(False)
        self._button.setText("Stopping…")
        self.stop.emit()
