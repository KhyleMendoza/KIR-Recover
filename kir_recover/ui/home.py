"""First screen: pick the drive the files were on."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from ..core.model import format_size
from ..core.volume import Drive, is_admin, list_drives
from . import theme


class DriveCard(QPushButton):
    def __init__(self, drive: Drive):
        super().__init__()
        self.drive = drive
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(300, 104)
        kind = "USB drive" if drive.removable else {True: "SSD", False: "Hard drive"}.get(drive.ssd, "Drive")
        self.detail = " · ".join(x for x in (kind, drive.filesystem or "Unreadable") if x)
        self.setAccessibleName(f"{drive.title}, {self.detail}")

    def sizeHint(self):
        return QSize(340, 104)

    def paintEvent(self, _event):
        c = theme.colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        on = self.isChecked()
        border = c.accent if on or self.hasFocus() else c.muted if self.underMouse() else c.line
        p.setPen(QPen(QColor(border), 2 if on or self.hasFocus() else 1))
        p.setBrush(QColor(c.wash if on else c.surface))
        p.drawRoundedRect(rect, 11, 11)
        p.drawPixmap(18, 22, theme.pixmap("usb" if self.drive.removable else "drive",
                                          c.accent if on else c.muted, 34, self.devicePixelRatioF()))
        x, w = 68, self.width() - 86
        bold = QFont(self.font())
        bold.setPointSizeF(11)
        bold.setWeight(QFont.Weight.DemiBold)
        p.setFont(bold)
        p.setPen(QColor(c.text))
        p.drawText(QRectF(x, 14, w, 22), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(self.drive.title, Qt.TextElideMode.ElideRight, w))
        small = QFont(self.font())
        small.setPointSizeF(9)
        p.setFont(small)
        p.setPen(QColor(c.muted))
        p.drawText(QRectF(x, 37, w, 18), Qt.AlignmentFlag.AlignVCenter, self.detail)
        if self.drive.total:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c.line))
            p.drawRoundedRect(QRectF(x, 63, w, 5), 2.5, 2.5)
            used = 1 - self.drive.free / self.drive.total
            p.setBrush(QColor(c.accent if on else c.muted))
            p.drawRoundedRect(QRectF(x, 63, max(w * used, 5), 5), 2.5, 2.5)
            p.setPen(QColor(c.muted))
            p.drawText(QRectF(x, 74, w, 18), Qt.AlignmentFlag.AlignVCenter,
                       f"{format_size(self.drive.free)} free of {format_size(self.drive.total)}")


class HomePage(QWidget):
    scan_drive = Signal(object)
    open_image = Signal()
    restart_as_admin = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._drives: list[Drive] = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        column = QVBoxLayout()
        column.setSpacing(6)
        title = QLabel("Where were the deleted files?", objectName="title")
        intro = QLabel("Pick the drive they were on. Scanning only reads it, so nothing on it changes.",
                       objectName="muted")
        intro.setWordWrap(True)
        column.addWidget(title)
        column.addWidget(intro)
        column.addSpacing(14)

        self.admin = QWidget(objectName="notice")
        self.admin.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self.admin)
        row.setContentsMargins(14, 10, 10, 10)
        note = QLabel("Windows only lets administrators scan most drives.")
        note.setWordWrap(True)
        self.shield = QLabel()
        restart = QPushButton("Restart as administrator")
        restart.clicked.connect(self.restart_as_admin)
        row.addWidget(self.shield)
        row.addWidget(note, 1)
        row.addWidget(restart)
        self.admin.setVisible(not is_admin())
        column.addWidget(self.admin)
        column.addSpacing(4)

        self._cards = QGridLayout()
        self._cards.setSpacing(12)
        column.addLayout(self._cards)
        column.addSpacing(10)

        self.advice = QLabel(objectName="muted")
        self.advice.setWordWrap(True)
        self.advice.setMinimumHeight(40)
        self.advice.setAlignment(Qt.AlignmentFlag.AlignTop)
        column.addWidget(self.advice)

        self.scan = QPushButton("Find deleted files", objectName="primary")
        self.scan.clicked.connect(self._start)
        refresh = QPushButton("Refresh drives", objectName="link")
        refresh.clicked.connect(self.refresh)
        image = QPushButton("Open a disk image", objectName="link")
        image.setToolTip("Scan a copy of a drive saved as an .img, .dd or .raw file")
        image.clicked.connect(self.open_image)
        actions = QHBoxLayout()
        actions.setSpacing(18)
        actions.addWidget(self.scan)
        actions.addWidget(refresh)
        actions.addWidget(image)
        actions.addStretch()
        column.addLayout(actions)
        column.addStretch()

        inner = QWidget(objectName="page")
        inner.setMaximumWidth(760)
        inner.setLayout(column)
        column.setContentsMargins(32, 44, 32, 32)
        center = QWidget(objectName="page")
        side = QHBoxLayout(center)
        side.setContentsMargins(0, 0, 0, 0)
        side.addStretch(1)
        side.addWidget(inner, 20)
        side.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(center)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self.restyle()
        self.refresh()

    def restyle(self) -> None:
        self.shield.setPixmap(theme.pixmap("shield", theme.colors().partial, 22, self.devicePixelRatioF()))

    def refresh(self) -> None:
        drives = list_drives()
        if drives == self._drives and drives:
            return
        chosen = self.chosen()
        self._drives = drives
        while self._cards.count():
            card = self._cards.takeAt(0).widget()
            self._group.removeButton(card)
            card.deleteLater()
        for i, drive in enumerate(drives):
            card = DriveCard(drive)
            card.clicked.connect(self._picked)
            self._group.addButton(card)
            self._cards.addWidget(card, i // 2, i % 2)
            if chosen and drive.letter == chosen.letter:
                card.setChecked(True)
        self._picked()

    def chosen(self) -> Drive | None:
        card = self._group.checkedButton()
        return card.drive if card else None

    def _picked(self) -> None:
        drive = self.chosen()
        self.scan.setEnabled(drive is not None)
        if not self._drives:
            self.advice.setText("No drives found. Plug one in, then choose Refresh drives.")
        elif drive is None:
            self.advice.setText("")
        elif drive.ssd:
            self.advice.setText("This is an SSD, and SSDs often wipe deleted files within minutes. Scan now, and "
                                "avoid saving or installing anything on this drive.")
        else:
            self.advice.setText("Until you have your files back, avoid saving or installing anything on "
                                "this drive. New files can overwrite deleted ones.")

    def _start(self) -> None:
        if self.chosen():
            self.scan_drive.emit(self.chosen())
