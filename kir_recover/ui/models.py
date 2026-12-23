"""Item models and painting for the folder tree, the file list and the thumbnail grid."""

from __future__ import annotations

from PySide6.QtCore import (QAbstractItemModel, QAbstractTableModel, QEvent, QModelIndex, QPointF, QRect,
                            QRectF, QSize, Qt, Signal)
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QCheckBox, QStyle, QStyledItemDelegate

from ..core.model import DeletedFile, Health, format_size, format_time
from ..core.tree import FileTree, Folder, kind_of
from . import theme
from .tasks import IMAGE_TYPES, Loader

ITEM = Qt.ItemDataRole.UserRole
Item = Folder | DeletedFile
NAME, STATUS, SIZE, DELETED, MODIFIED, LOCATION = range(6)
THUMB = QSize(148, 104)


class FolderModel(QAbstractItemModel):
    """The left-hand tree. Shows folders only."""

    def __init__(self, tree: FileTree, parent=None):
        super().__init__(parent)
        self._top = tree.top

    def reset(self, tree: FileTree) -> None:
        self.beginResetModel()
        self._top = tree.top
        self.endResetModel()

    def folder(self, index: QModelIndex) -> Folder:
        return index.internalPointer() if index.isValid() else self._top

    def index_of(self, folder: Folder) -> QModelIndex:
        if folder.parent is None:
            return QModelIndex()
        return self.createIndex(folder.parent.subfolders().index(folder), 0, folder)

    def index(self, row, column, parent=QModelIndex()):
        rows = self.folder(parent).subfolders()
        return self.createIndex(row, column, rows[row]) if 0 <= row < len(rows) else QModelIndex()

    def parent(self, index=QModelIndex()):
        up = self.folder(index).parent if index.isValid() else None
        return QModelIndex() if up is None else self.index_of(up)

    def rowCount(self, parent=QModelIndex()):
        return len(self.folder(parent).children)

    def hasChildren(self, parent=QModelIndex()):
        return bool(self.folder(parent).children)

    def columnCount(self, parent=QModelIndex()):
        return 1

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        folder = self.folder(index)
        if role == Qt.ItemDataRole.DisplayRole:
            return folder.name
        if role == Qt.ItemDataRole.DecorationRole:
            return theme.icon("folder-gone" if folder.gone else "folder", theme.colors().folder)
        if role == Qt.ItemDataRole.ToolTipRole:
            state = "Deleted folder" if folder.gone else "Folder still on the drive"
            return f"{folder.path}\n{state}, {count_files(folder.count)} found"
        return None


def count_files(n: int) -> str:
    return f"{n:,} file" if n == 1 else f"{n:,} files"


class ItemModel(QAbstractTableModel):
    """What the list and the grid both show: folders and files in the current place."""

    ticked = Signal()
    HEADERS = ("Name", "Status", "Size", "Deleted", "Modified", "Original folder")

    def __init__(self, tree: FileTree, loader: Loader, parent=None):
        super().__init__(parent)
        self.tree = tree
        self.items: list[Item] = []
        self._sort = (NAME, Qt.SortOrder.AscendingOrder)
        self._loader = loader
        self._thumbs: dict[int, QPixmap | None] = {}
        loader.ready.connect(self._thumb_ready)

    def show(self, tree: FileTree, items: list[Item], column: int, order: Qt.SortOrder) -> None:
        self.beginResetModel()
        self.tree = tree
        self.items = items
        self._sort = (column, order)
        self._arrange()
        self.endResetModel()

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if (column, order) == self._sort:
            return
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        held = [(i, self.items[i.row()]) for i in old]
        self._sort = (column, order)
        self._arrange()
        rows = {id(item): row for row, item in enumerate(self.items)} if held else {}
        self.changePersistentIndexList(old, [self.index(rows[id(x)], i.column()) for i, x in held])
        self.layoutChanged.emit()

    def _arrange(self) -> None:
        column, order = self._sort
        down = order == Qt.SortOrder.DescendingOrder
        keys = {
            NAME: lambda x: x.name.lower(),
            STATUS: lambda x: 0 if isinstance(x, Folder) else x.health,
            SIZE: lambda x: x.size,
            DELETED: lambda x: x.deleted or 0,
            MODIFIED: lambda x: x.modified or 0,
            LOCATION: lambda x: location(x).lower(),
        }
        self.items.sort(key=keys[column], reverse=down)
        if column not in (DELETED, MODIFIED):  # By date, a folder belongs among the files.
            self.items.sort(key=lambda x: isinstance(x, DeletedFile))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 6

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return self.HEADERS[section]
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return int(Qt.AlignmentFlag.AlignVCenter | (
                    Qt.AlignmentFlag.AlignRight if section == SIZE else Qt.AlignmentFlag.AlignLeft))
        return None

    def flags(self, index):
        return (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                | (Qt.ItemFlag.ItemIsUserCheckable if index.column() == NAME else Qt.ItemFlag(0)))

    def check(self, item: Item) -> Qt.CheckState:
        if isinstance(item, Folder):
            return Qt.CheckState(self.tree.state(item))
        return Qt.CheckState.Checked if id(item) in self.tree.ticked else Qt.CheckState.Unchecked

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item = self.items[index.row()]
        column = index.column()
        if role == ITEM:
            return item
        if role == Qt.ItemDataRole.DisplayRole:
            if column == NAME:
                return item.name
            if column == STATUS:
                if isinstance(item, Folder):
                    return (f"{item.savable:,} of {item.count:,} files"
                            if item.savable != item.count else count_files(item.count))
                return theme.HEALTH_LABEL[item.health]
            if column == SIZE:
                return format_size(item.size) if item.size else ""
            if column == DELETED:
                return format_time(item.deleted)
            if column == MODIFIED:
                return format_time(item.modified)
            return location(item)
        if role == Qt.ItemDataRole.CheckStateRole and column == NAME:
            return self.check(item)
        if role == Qt.ItemDataRole.TextAlignmentRole and column == SIZE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole and column > STATUS:
            return QColor(theme.colors().muted)
        if role == Qt.ItemDataRole.ToolTipRole:
            return item.path if isinstance(item, Folder) else f"{item.path}\n{item.reason}"
        if role == Qt.ItemDataRole.AccessibleTextRole and column == NAME:
            if isinstance(item, Folder):
                return f"{item.name}, {'deleted folder' if item.gone else 'folder'}"
            return f"{item.name}, {theme.HEALTH_LABEL[item.health]}"
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole or not index.isValid():
            return False
        self.tick([self.items[index.row()]], Qt.CheckState(value) == Qt.CheckState.Checked)
        return True

    def tick(self, items: list[Item], on: bool) -> None:
        for item in items:
            if isinstance(item, Folder):
                self.tree.tick_folder(item, on)
            else:
                self.tree.tick_file(item, on)
        if self.items:  # A search can list a folder and its files, so refresh them all.
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.items) - 1, 0))
        self.ticked.emit()

    # --- Thumbnails -----------------------------------------------------------------

    def thumb(self, item: Item) -> QPixmap | None:
        if (isinstance(item, Folder) or item.ext not in IMAGE_TYPES or item.health == Health.LOST):
            return None
        if id(item) not in self._thumbs:
            self._thumbs[id(item)] = None
            self._loader.request(item, THUMB * 2)
        return self._thumbs[id(item)]

    def _thumb_ready(self, _token: int, file: DeletedFile, image: QImage, _text: bytes) -> None:
        if id(file) not in self._thumbs or self._thumbs[id(file)] or image.isNull():
            return
        self._thumbs[id(file)] = QPixmap.fromImage(image.scaled(
            THUMB * 2, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        for row, item in enumerate(self.items):
            if item is file:
                self.dataChanged.emit(self.index(row, 0), self.index(row, 0))
                break


def location(item: Item) -> str:
    if isinstance(item, Folder):
        return item.parent.path if item.parent else ""
    return item.folder


def item_icon(item: Item) -> tuple[str, str]:
    c = theme.colors()
    if isinstance(item, Folder):
        return ("folder-gone" if item.gone else "folder"), c.folder
    return kind_of(item.ext), c.muted


def draw_check(painter: QPainter, box: QRectF, state: Qt.CheckState) -> None:
    c = theme.colors()
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    on = state != Qt.CheckState.Unchecked
    painter.setPen(QPen(QColor(c.accent if on else c.muted), 1.4))
    painter.setBrush(QColor(c.accent if on else c.surface))
    painter.drawRoundedRect(box, 4, 4)
    painter.setPen(QPen(QColor(c.on_accent), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin))
    x, y, w = box.x(), box.y(), box.width()
    if state == Qt.CheckState.Checked:
        painter.drawPolyline([QPointF(x + w * .25, y + w * .52), QPointF(x + w * .43, y + w * .70),
                              QPointF(x + w * .76, y + w * .32)])
    elif state == Qt.CheckState.PartiallyChecked:
        painter.drawLine(QPointF(x + w * .28, y + w * .5), QPointF(x + w * .72, y + w * .5))
    painter.restore()


class CheckBox(QCheckBox):
    """A checkbox drawn like the ones in the file list."""

    def paintEvent(self, _event):
        painter = QPainter(self)
        c = theme.colors()
        draw_check(painter, QRectF(1, self.height() / 2 - 8.5, 17, 17), self.checkState())
        painter.setPen(QColor(c.text))
        area = QRectF(27, 0, self.width() - 27, self.height())
        flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        painter.drawText(area, flags, self.text())
        if self.hasFocus():
            painter.setPen(QPen(QColor(c.accent), 1, Qt.PenStyle.DotLine))
            painter.drawRect(painter.boundingRect(area, flags, self.text()).adjusted(-3, -1, 3, 1))

    def sizeHint(self):
        return QSize(QFontMetrics(self.font()).horizontalAdvance(self.text()) + 34, 24)


class _TickDelegate(QStyledItemDelegate):
    """Shared behaviour: click the box, or press Space, to tick."""

    def box(self, rect: QRect) -> QRect:
        raise NotImplementedError

    def editorEvent(self, event, model, option, index):
        if index.column() != NAME:
            return False
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                            QEvent.Type.MouseButtonRelease):
            if not self.box(option.rect).adjusted(-7, -7, 7, 7).contains(event.position().toPoint()):
                return False
            if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                item = index.data(ITEM)
                model.tick([item], model.check(item) != Qt.CheckState.Checked)
            return True
        return False


class RowDelegate(_TickDelegate):
    HEIGHT = 38

    def box(self, rect):
        return QRect(rect.x() + 12, rect.center().y() - 8, 17, 17)

    def sizeHint(self, option, index):
        return QSize(super().sizeHint(option, index).width(), self.HEIGHT)

    def paint(self, painter, option, index):
        c = theme.colors()
        rect = option.rect
        item = index.data(ITEM)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        if chosen:
            painter.fillRect(rect, QColor(c.wash))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.fillRect(rect, QColor(c.hover))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        metrics = QFontMetrics(option.font)
        painter.setFont(option.font)
        text = index.data() or ""
        lost = isinstance(item, DeletedFile) and item.health == Health.LOST
        color = QColor(c.muted if index.column() > STATUS or lost else c.text)
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        area = rect.adjusted(8, 0, -8, 0)
        elide = Qt.TextElideMode.ElideRight
        if index.column() == NAME:
            draw_check(painter, QRectF(self.box(rect)), Qt.CheckState(index.data(Qt.ItemDataRole.CheckStateRole)))
            name, tint = item_icon(item)
            dpr = painter.device().devicePixelRatioF()
            painter.drawPixmap(rect.x() + 40, rect.center().y() - 10, theme.pixmap(name, tint, 21, dpr))
            area = rect.adjusted(70, 0, -8, 0)
            elide = Qt.TextElideMode.ElideMiddle
        elif index.column() == STATUS and isinstance(item, DeletedFile):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.health_color(item.health)))
            painter.drawEllipse(QPointF(rect.x() + 13, rect.center().y() + 1), 4, 4)
            area = rect.adjusted(24, 0, -8, 0)
        elif index.column() == SIZE:
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight
        elif index.column() == LOCATION:
            elide = Qt.TextElideMode.ElideLeft
        painter.setPen(color)
        painter.drawText(area, align, metrics.elidedText(text, elide, area.width()))
        painter.restore()


class TileDelegate(_TickDelegate):
    SIZE = QSize(THUMB.width() + 20, THUMB.height() + 62)

    def box(self, rect):
        return QRect(rect.x() + 16, rect.y() + 14, 18, 18)

    def sizeHint(self, option, index):
        return self.SIZE

    def paint(self, painter, option, index):
        c = theme.colors()
        item = index.data(ITEM)
        model = index.model()
        state = model.check(item)
        rect = QRectF(option.rect).adjusted(4, 4, -4, -4)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if option.state & QStyle.StateFlag.State_Selected or state != Qt.CheckState.Unchecked:
            painter.setPen(QPen(QColor(c.accent), 1.6 if state != Qt.CheckState.Unchecked else 1))
            painter.setBrush(QColor(c.wash))
            painter.drawRoundedRect(rect, 9, 9)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(c.hover))
            painter.drawRoundedRect(rect, 9, 9)
        frame = QRectF(rect.x() + 6, rect.y() + 6, rect.width() - 12, THUMB.height())
        thumb = model.thumb(item)
        dpr = painter.device().devicePixelRatioF()
        if thumb:
            size = thumb.size().scaled(frame.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRectF(frame.center().x() - size.width() / 2, frame.center().y() - size.height() / 2,
                            size.width(), size.height())
            painter.drawPixmap(target, thumb, QRectF(thumb.rect()))
        else:
            if isinstance(item, DeletedFile):
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(c.raised))
                painter.drawRoundedRect(frame, 6, 6)
            name, tint = item_icon(item)
            side = 74 if isinstance(item, Folder) else 40
            painter.drawPixmap(QPointF(frame.center().x() - side / 2, frame.center().y() - side / 2),
                               theme.pixmap(name, tint, side, dpr))
        draw_check(painter, QRectF(self.box(option.rect)), state)
        metrics = QFontMetrics(option.font)
        painter.setFont(option.font)
        painter.setPen(QColor(c.text))
        line = QRectF(rect.x() + 8, frame.bottom() + 5, rect.width() - 16, 20)
        painter.drawText(line, Qt.AlignmentFlag.AlignCenter,
                         metrics.elidedText(item.name, Qt.TextElideMode.ElideMiddle, int(line.width())))
        painter.setPen(QColor(c.muted))
        line.translate(0, 19)
        if isinstance(item, Folder):
            painter.drawText(line, Qt.AlignmentFlag.AlignCenter, count_files(item.count))
        else:
            size = format_size(item.size)
            wide = metrics.horizontalAdvance(size)
            x = line.center().x() - wide / 2
            painter.drawText(line.translated(6, 0), Qt.AlignmentFlag.AlignCenter, size)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.health_color(item.health)))
            painter.drawEllipse(QPointF(x - 5, line.center().y() + 1), 3.5, 3.5)
        painter.restore()


def file_icon(item: Item) -> QIcon:
    return theme.icon(*item_icon(item))
