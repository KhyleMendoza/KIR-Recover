"""The file explorer for everything a scan found."""

from __future__ import annotations

import time

from PySide6.QtCore import QItemSelectionModel, QModelIndex, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QFrame, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem,
                               QMenu, QPlainTextEdit, QPushButton, QSizePolicy, QSplitter,
                               QStackedWidget, QTableView, QToolButton, QTreeView, QVBoxLayout, QWidget)

from ..core.model import DeletedFile, Health, ScanResult, format_size, format_time
from ..core.tree import KINDS, FileTree, Folder, is_system
from ..core.volume import Volume
from . import theme
from .models import (DELETED, ITEM, LOCATION, MODIFIED, NAME, SIZE, STATUS, FolderModel, ItemModel,
                     RowDelegate, TileDelegate, count_files, item_icon)
from .tasks import Loader

RECENT = "Recently deleted"
_PERIODS = (("Deleted any time", 0), ("In the last hour", 3600), ("In the last 24 hours", 86400),
            ("In the last 7 days", 7 * 86400), ("In the last 30 days", 30 * 86400))


class Preview(QFrame):
    """Right-hand panel describing the current item."""

    def __init__(self, loader: Loader):
        super().__init__(objectName="panel")
        self.setMinimumWidth(220)
        self._loader = loader
        self._token = -1
        self._item: Folder | DeletedFile | None = None
        self._image = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self._image.setMinimumHeight(170)
        self._image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._text = QPlainTextEdit(readOnly=True)
        self._text.setFixedHeight(190)
        self._name = QLabel(objectName="heading", wordWrap=True)
        self._status = QLabel(wordWrap=True)
        self._reason = QLabel(objectName="muted", wordWrap=True)
        self._facts = QLabel(wordWrap=True)
        self._facts.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column = QVBoxLayout(self)
        column.setContentsMargins(16, 16, 16, 16)
        column.setSpacing(8)
        for widget in (self._image, self._text, self._name, self._status, self._reason, self._facts):
            column.addWidget(widget)
        column.addStretch()
        loader.ready.connect(self._ready)
        self.show_item(None)

    def show_item(self, item: Folder | DeletedFile | None) -> None:
        self._item = item
        self._text.hide()
        self._image.show()
        self._token = -1
        for label in (self._status, self._reason, self._facts):
            label.setVisible(item is not None)
        c = theme.colors()
        dpr = self.devicePixelRatioF()
        if item is None:
            self._image.setPixmap(theme.pixmap("folder-gone", c.muted, 72, dpr))
            self._name.setText("Select a file or folder to see it here")
            return
        name, tint = item_icon(item)
        self._image.setPixmap(theme.pixmap(name, tint, 84, dpr))
        self._name.setText(_breakable(item.name))
        if isinstance(item, Folder):
            self._status.setText("Deleted folder" if item.gone else "This folder is still on the drive")
            lost = item.count - item.savable
            self._reason.setText(
                f"Tick it to recover the {count_files(item.savable)} inside, with subfolders kept."
                + (f" {lost:,} can't be recovered." if lost else ""))
            self._facts.setText(self._table(("Size", format_size(item.size)),
                                            ("Deleted", format_time(item.deleted)),
                                            ("Path", item.path)))
            return
        color = theme.health_color(item.health)
        self._status.setText(f'<span style="color:{color}">●</span>&nbsp; '
                             f'<b>{theme.HEALTH_LABEL[item.health]}</b>')
        self._reason.setText(item.reason)
        self._facts.setText(self._table(
            ("Size", format_size(item.size)), ("Deleted", format_time(item.deleted)),
            ("Modified", format_time(item.modified)), ("Folder", item.folder)))
        self._token = self._loader.request(item, QSize(900, 700), text=True)

    @staticmethod
    def _table(*rows: tuple[str, str]) -> str:
        muted = theme.colors().muted
        cells = "".join(f'<tr><td style="color:{muted}; padding:3px 12px 3px 0">{k}</td>'
                        f'<td style="padding:3px 0">{_escape(_breakable(v))}</td></tr>'
                        for k, v in rows if v)
        return f"<table>{cells}</table>"

    def _ready(self, token: int, _file: DeletedFile, image: QImage, sample: bytes) -> None:
        if token != self._token:
            return
        if not image.isNull():
            dpr = self.devicePixelRatioF()
            fitted = image.scaled(QSize(self.width() - 34, 230) * dpr, Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
            fitted.setDevicePixelRatio(dpr)
            self._image.setPixmap(QPixmap.fromImage(fitted))
        elif text := _as_text(sample):
            self._text.setPlainText(text)
            self._image.hide()
            self._text.show()


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def _breakable(text: str) -> str:
    """Let long names and paths wrap, which Qt only does at spaces."""
    return "".join(ch + "\u200b" if ch in "\\_-." or i % 18 == 17 else ch for i, ch in enumerate(text))


def _as_text(sample: bytes) -> str:
    if not sample:
        return ""
    if sample[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return sample.decode("utf-16", "replace")
    if any(b < 9 or 13 < b < 32 for b in sample):
        return ""
    try:
        return sample.decode("utf-8")
    except UnicodeDecodeError as exc:
        return sample.decode("utf-8" if exc.start > len(sample) - 4 else "cp1252", "replace")


class FolderTree(QTreeView):
    """A tree view with our own expand arrows, so they match in light and dark."""

    def drawBranches(self, painter, rect, index):
        if index.model().hasChildren(index):
            glyph = "down" if self.isExpanded(index) else "right"
            icon = theme.pixmap(glyph, theme.colors().muted, 14, self.devicePixelRatioF())
            painter.drawPixmap(rect.right() - 14, rect.center().y() - 6, icon)


class ResultsPage(QWidget):
    recover = Signal(list)
    deep_scan = Signal()
    leave = Signal()

    def __init__(self, volume: Volume, name: str, result: ScanResult):
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.volume = volume
        self.result = result
        self.ticked: dict[int, DeletedFile] = {}
        self.deep_done = False
        self._show_lost = False
        self._show_system = False
        self._place: str | Folder = RECENT
        self._history: list[str | Folder] = []
        self._loader = Loader(volume, self)
        self.tree = FileTree([], set(), self.ticked)

        # --- Top row ---
        self._back = self._icon_button("back", "Back (Alt+Left)", self._go_back)
        self._up = self._icon_button("up", "Up one folder (Backspace)", self._go_up)
        self._crumbs = QHBoxLayout()
        self._crumbs.setSpacing(0)
        crumbs = QWidget()
        crumbs.setLayout(self._crumbs)
        crumbs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._search = QLineEdit(placeholderText=f"Search {name}", clearButtonEnabled=True)
        self._search.setFixedWidth(230)
        self._search_icon = QAction(self)
        self._search.addAction(self._search_icon, QLineEdit.ActionPosition.LeadingPosition)
        self._typing = QTimer(self, singleShot=True, interval=250)
        self._typing.timeout.connect(self._fill)
        self._search.textChanged.connect(lambda: self._typing.start())
        self._seconds = 0
        self._period = QToolButton(popupMode=QToolButton.ToolButtonPopupMode.InstantPopup)
        self._period.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        periods = QMenu(self._period)
        self._period_group = QActionGroup(self)
        for label, seconds in _PERIODS:
            action = periods.addAction(label, lambda s=seconds: self._set_period(s))
            action.setCheckable(True)
            action.setData(seconds)
            self._period_group.addAction(action)
        self._period.setMenu(periods)
        self._filter = QToolButton(text="Show", popupMode=QToolButton.ToolButtonPopupMode.InstantPopup)
        self._filter.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        menu = QMenu(self._filter)
        self._lost_action = menu.addAction("Files that can't be recovered")
        self._system_action = menu.addAction("System and temporary files")
        for action in (self._lost_action, self._system_action):
            action.setCheckable(True)
            action.toggled.connect(self._filters_changed)
        self._filter.setMenu(menu)
        self._as_list = self._icon_button("list", "List", None, checkable=True)
        self._as_grid = self._icon_button("grid", "Thumbnails", None, checkable=True)
        views = QButtonGroup(self)
        views.addButton(self._as_list, 0)
        views.addButton(self._as_grid, 1)
        self._as_list.setChecked(True)
        views.idToggled.connect(lambda i, on: on and self._views.setCurrentIndex(i))
        top = QHBoxLayout()
        top.setContentsMargins(12, 10, 12, 10)
        top.setSpacing(6)
        for widget in (self._back, self._up):
            top.addWidget(widget)
        top.addWidget(crumbs, 1)
        top.addWidget(self._search)
        top.addWidget(self._period)
        top.addWidget(self._filter)
        top.addWidget(self._as_list)
        top.addWidget(self._as_grid)

        # --- Left side ---
        self._quick = QListWidget(objectName="side")
        self._quick.setFrameShape(QFrame.Shape.NoFrame)
        self._quick.setIconSize(QSize(20, 20))
        for place in (RECENT, *KINDS):
            self._quick.addItem(QListWidgetItem(place))
        self._quick.setFixedHeight(self._quick.count() * 35 + 6)
        self._quick.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._quick.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._quick.itemClicked.connect(lambda item: self.go(item.data(ITEM)))
        self._quick.itemActivated.connect(lambda item: self.go(item.data(ITEM)))
        self._folders = FolderTree(objectName="side", headerHidden=True)
        self._folders.setIconSize(QSize(20, 20))
        self._folders.setUniformRowHeights(True)
        self._folders.setIndentation(16)
        self._folder_model = FolderModel(self.tree, self)
        self._folders.setModel(self._folder_model)
        self._folders.clicked.connect(lambda i: self.go(self._folder_model.folder(i)))
        self._folders.activated.connect(lambda i: self.go(self._folder_model.folder(i)))
        side = QWidget()
        left = QVBoxLayout(side)
        left.setContentsMargins(10, 0, 6, 8)
        left.setSpacing(4)
        left.addWidget(self._quick)
        left.addSpacing(8)
        left.addWidget(QLabel("Folders", objectName="small"))
        left.addWidget(self._folders, 1)

        # --- Middle ---
        self.model = ItemModel(self.tree, self._loader, self)
        self.model.ticked.connect(self._ticks_changed)
        self._table = QTableView(showGrid=False, sortingEnabled=True)
        self._table.setModel(self.model)
        self._table.setItemDelegate(RowDelegate(self._table))
        self._table.verticalHeader().hide()
        self._table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._table.verticalHeader().setDefaultSectionSize(RowDelegate.HEIGHT)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setMouseTracking(True)
        self._table.setWordWrap(False)
        header = self._table.horizontalHeader()
        header.setHighlightSections(False)
        header.setMinimumSectionSize(70)
        header.setSectionResizeMode(NAME, QHeaderView.ResizeMode.Stretch)
        for column, width in ((STATUS, 128), (SIZE, 74), (DELETED, 126), (MODIFIED, 126), (LOCATION, 130)):
            header.resizeSection(column, width)
        self._tiles = QListView(viewMode=QListView.ViewMode.IconMode, uniformItemSizes=True)
        self._tiles.setResizeMode(QListView.ResizeMode.Adjust)
        self._tiles.setMovement(QListView.Movement.Static)
        self._tiles.setModel(self.model)
        self._tiles.setItemDelegate(TileDelegate(self._tiles))
        self._tiles.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._tiles.setMouseTracking(True)
        self._tiles.setSpacing(4)
        self._tiles.setSelectionModel(self._table.selectionModel())
        self._table.selectionModel().currentChanged.connect(self._current_changed)
        for view in (self._table, self._tiles):
            view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            view.doubleClicked.connect(self._open)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(lambda at, v=view: self._context_menu(v, at))
        self._views = QStackedWidget()
        self._views.addWidget(self._table)
        self._views.addWidget(self._tiles)
        self._empty = QWidget()
        blank = QVBoxLayout(self._empty)
        blank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_title = QLabel(objectName="heading", alignment=Qt.AlignmentFlag.AlignCenter)
        self._empty_text = QLabel(objectName="muted", alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        self._empty_text.setFixedWidth(400)
        self._empty_action = QPushButton()
        self._empty_action.clicked.connect(lambda: self._empty_do())
        self._empty_do = lambda: None
        blank.addWidget(self._empty_title)
        blank.addWidget(self._empty_text)
        blank.addSpacing(6)
        blank.addWidget(self._empty_action, 0, Qt.AlignmentFlag.AlignCenter)
        self._middle = QStackedWidget()
        self._middle.addWidget(self._views)
        self._middle.addWidget(self._empty)
        center = QFrame(objectName="panel")
        inside = QVBoxLayout(center)
        inside.setContentsMargins(1, 6, 1, 6)
        inside.setSpacing(0)
        inside.addWidget(self._middle, 1)
        self._hidden = QPushButton(objectName="link")
        self._hidden.clicked.connect(self._show_everything)
        self._hidden.setStyleSheet("margin-left: 12px; font-size: 9pt;")
        inside.addWidget(self._hidden)

        self.preview = Preview(self._loader)
        split = QSplitter()
        split.setHandleWidth(8)
        split.setStyleSheet("QSplitter::handle { background: transparent; }")
        for i, (widget, width, stretch) in enumerate(((side, 230, 0), (center, 700, 1),
                                                      (self.preview, 270, 0))):
            split.addWidget(widget)
            split.setStretchFactor(i, stretch)
            split.setCollapsible(i, False)
        split.setSizes([215, 740, 250])
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 12, 12)
        body.addWidget(split)

        # --- Bottom bar ---
        bar = QWidget(objectName="bar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        bottom = QHBoxLayout(bar)
        bottom.setContentsMargins(16, 10, 16, 10)
        bottom.setSpacing(10)
        other = QPushButton("Choose another drive")
        other.clicked.connect(self.leave)
        self._deep = QPushButton("Deep scan")
        self._deep.setToolTip("Reads all the free space looking for files by their contents. "
                              "Slower, and names are lost, but it finds more.")
        self._deep.clicked.connect(self.deep_scan)
        self._summary = QLabel()
        self._clear = QPushButton("Clear", objectName="link")
        self._clear.clicked.connect(self._untick_all)
        self._recover = QPushButton("Recover", objectName="primary")
        self._recover.clicked.connect(lambda: self.recover.emit(list(self.ticked.values())))
        bottom.addWidget(other)
        bottom.addWidget(self._deep)
        bottom.addStretch()
        bottom.addWidget(self._summary)
        bottom.addWidget(self._clear)
        bottom.addSpacing(6)
        bottom.addWidget(self._recover)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addLayout(top)
        outer.addLayout(body, 1)
        outer.addWidget(bar)

        for keys, action in (("Alt+Left", self._go_back), ("Ctrl+F", self._search.setFocus)):
            QShortcut(QKeySequence(keys), self, action)
        for view in (self._table, self._tiles):
            for keys, action in (("Space", self._toggle_selected), ("Backspace", self._go_up),
                                 ("Return", lambda: self._open(self._table.currentIndex())),
                                 ("Enter", lambda: self._open(self._table.currentIndex()))):
                QShortcut(QKeySequence(keys), view, action,
                          context=Qt.ShortcutContext.WidgetShortcut)
        self.restyle()
        self.set_result(result)

    def _icon_button(self, name, tip, action, checkable=False) -> QToolButton:
        button = QToolButton(objectName="icon", toolTip=tip, checkable=checkable)
        button.setAccessibleName(tip)
        button.setProperty("glyph", name)
        button.setIconSize(QSize(20, 20))
        if action:
            button.clicked.connect(lambda: action())
        return button

    def restyle(self) -> None:
        c = theme.colors()
        for button in self.findChildren(QToolButton):
            if button.property("glyph"):
                button.setIcon(theme.icon(button.property("glyph")))
        self._filter.setIcon(theme.icon("filter"))
        self._period.setIcon(theme.icon("clock"))
        self._search_icon.setIcon(theme.icon("search", c.muted))
        for i in range(self._quick.count()):
            place = self._quick.item(i).data(ITEM) or self._quick.item(i).text()
            self._quick.item(i).setIcon(theme.icon("clock" if place == RECENT else place, c.accent))
            self._quick.item(i).setData(ITEM, place)
        self.preview.show_item(self.preview._item)

    # --- Data -------------------------------------------------------------------------

    def set_result(self, result: ScanResult) -> None:
        self.result = result
        self._system = {id(f) for f in result.files if is_system(f)}
        self._timed = any(f.deleted for f in result.files)
        self._period.setVisible(self._timed)
        self._rebuild()

    def add_files(self, files: list[DeletedFile]) -> None:
        """Merge in what a deep scan found, and go there."""
        self.deep_done = True
        self.result.files += files
        self.set_result(self.result)
        found = self.tree.top.children.get("Found by deep scan")
        if files and found:
            self.go(found)

    def _set_period(self, seconds: int) -> None:
        self._seconds = seconds
        self._rebuild()

    def _filters_changed(self) -> None:
        self._show_lost = self._lost_action.isChecked()
        self._show_system = self._system_action.isChecked()
        self._rebuild()

    def _rebuild(self) -> None:
        for action in self._period_group.actions():
            if action.data() == self._seconds:
                action.setChecked(True)
                self._period.setText(action.text())
        seconds = self._seconds if self._timed else 0
        since = time.time() - seconds if seconds else 0
        kept = []
        self._hidden_lost = self._hidden_system = 0
        for f in self.result.files:
            if since and (f.deleted or 0) < since:
                continue
            if not self._show_system and id(f) in self._system:
                self._hidden_system += 1
            elif not self._show_lost and f.health == Health.LOST:
                self._hidden_lost += 1
            else:
                kept.append(f)
        self.tree = FileTree(kept, self.result.deleted_folders, self.ticked)
        self._folder_model.reset(self.tree)
        first = self._folder_model.index(0, 0)
        if first.isValid():
            self._folders.expand(first)
        self._history = [p for p in (self._still_here(h) for h in self._history) if p is not None]
        self._place = self._still_here(self._place) or RECENT
        self._arrive()
        self._ticks_changed()

    def _still_here(self, place: str | Folder) -> str | Folder | None:
        return self.tree.by_path.get(place.path) if isinstance(place, Folder) else place

    # --- Moving around ------------------------------------------------------------------

    def go(self, place: str | Folder) -> None:
        if isinstance(place, Folder) and place.parent is None:
            place = RECENT
        searching = bool(self._search.text())
        if place is self._place and not searching:
            return
        self._history.append(self._place)
        self._place = place
        if searching:
            self._search.blockSignals(True)
            self._search.clear()
            self._search.blockSignals(False)
        self._arrive()

    def _go_back(self) -> None:
        if self._history:
            self._place = self._history.pop()
            self._arrive()

    def _go_up(self) -> None:
        if isinstance(self._place, Folder):
            self.go(self._place.parent)

    def _open(self, index: QModelIndex) -> None:
        item = index.data(ITEM) if index.isValid() else None
        if isinstance(item, Folder):
            self.go(item)
        elif item is not None and index.column() != NAME:
            self.model.tick([item], self.model.check(item) != Qt.CheckState.Checked)

    def _arrive(self) -> None:
        self._back.setEnabled(bool(self._history))
        self._up.setEnabled(isinstance(self._place, Folder))
        while self._crumbs.count():
            widget = self._crumbs.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        if isinstance(self._place, Folder):
            chain: list[str | Folder] = list(self._place.ancestors()[1:])
            if len(chain) > 4:
                chain = [chain[0], "…", *chain[-3:]]
        else:
            chain = [self._place]
        for i, place in enumerate(chain):
            if i:
                arrow = QLabel()
                arrow.setPixmap(theme.pixmap("right", theme.colors().muted, 14, self.devicePixelRatioF()))
                self._crumbs.addWidget(arrow)
            if place == "…":
                self._crumbs.addWidget(QLabel("…", objectName="muted"))
                continue
            text = place.name if isinstance(place, Folder) else place
            crumb = QPushButton(text if len(text) < 28 else text[:26] + "…", objectName="crumb")
            crumb.setProperty("last", i == len(chain) - 1)
            crumb.setToolTip(place.path if isinstance(place, Folder) else "")
            crumb.clicked.connect(lambda _=False, p=place: self.go(p))
            self._crumbs.addWidget(crumb)
        self._crumbs.addStretch()

        self._quick.clearSelection()
        if isinstance(self._place, Folder):
            index = self._folder_model.index_of(self._place)
            self._folders.selectionModel().setCurrentIndex(
                index, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            self._folders.scrollTo(index)
        else:
            self._folders.clearSelection()
            self._quick.setCurrentRow([RECENT, *KINDS].index(self._place))
        self._fill()

    def _fill(self) -> None:
        text = self._search.text().strip()
        column, order = NAME, Qt.SortOrder.AscendingOrder
        newest = (DELETED if self._timed else MODIFIED, Qt.SortOrder.DescendingOrder)
        flat = True
        if text:
            items = self.tree.search(text)
        elif isinstance(self._place, Folder):
            items = [*self._place.children.values(), *self._place.files]
            flat = False
        elif self._place == RECENT:
            items = self.tree.recent()
            column, order = newest
        else:
            items = self.tree.of_kind(self._place)
            column, order = newest
        self._loader.forget()
        self.model.show(self.tree, items, column, order)
        header = self._table.horizontalHeader()
        header.blockSignals(True)
        header.setSortIndicator(column, order)
        header.blockSignals(False)
        self._table.setColumnHidden(DELETED, not self._timed)
        self._table.setColumnHidden(MODIFIED, self._timed)
        self._table.setColumnHidden(LOCATION, not flat)
        self._table.scrollToTop()
        self._tiles.scrollToTop()
        self.preview.show_item(None)
        self._middle.setCurrentIndex(0 if items else 1)
        if not items:
            self._explain_empty(text)
        hidden = self._hidden_lost + self._hidden_system
        self._hidden.setVisible(bool(hidden and items))
        self._hidden.setText(f"{count_files(hidden)} hidden (system, temporary or lost). Show all")

    def _explain_empty(self, text: str) -> None:
        hidden = self._hidden_lost + self._hidden_system
        self._empty_action.show()
        words = text.lower().split()
        matches = sum(all(w in f.name.lower() for w in words) for f in self.result.files) if text else 0
        if matches and hidden:
            self._set_empty(f"{count_files(matches)} matching “{text}” can't be shown here",
                            "They are lost, belong to Windows, are temporary, or were deleted at another time.",
                            "Show them", self._show_all_matches)
        elif text:
            self._set_empty(f"Nothing matches “{text}”", "Try part of the name, or an ending like .jpg."
                            + (f" {count_files(hidden)} are hidden." if hidden else ""),
                            "Clear search", self._search.clear)
        elif self._seconds and self._timed:
            self._set_empty("Nothing was deleted in this period", "Files from other times may still be here.",
                            "Show any time", lambda: self._set_period(0))
        elif hidden:
            self._set_empty("Nothing to show here", f"{count_files(hidden)} are hidden because they belong to "
                            "Windows, are temporary, or can't be recovered.", "Show all", self._show_everything)
        elif not self.deep_done:
            note = self.result.notes[0] + " " if self.result.notes else ""
            self._set_empty("No deleted files here", note + "A deep scan searches the free space directly and "
                            "can find files this scan can't.", "Deep scan", self.deep_scan.emit)
        else:
            self._set_empty("No deleted files here", "Their space has most likely been reused or wiped.", "",
                            lambda: None)
            self._empty_action.hide()

    def _set_empty(self, title: str, text: str, action: str, do) -> None:
        self._empty_title.setText(title)
        self._empty_text.setText(text)
        self._empty_action.setText(action)
        self._empty_do = do

    def _show_all_matches(self) -> None:
        self._seconds = 0
        self._show_everything()

    def _show_everything(self) -> None:
        for action in (self._lost_action, self._system_action):
            action.blockSignals(True)
            action.setChecked(True)
            action.blockSignals(False)
        self._filters_changed()

    # --- Choosing -----------------------------------------------------------------------

    def _selected(self) -> list[Folder | DeletedFile]:
        rows = {i.row() for i in self._table.selectionModel().selectedIndexes()}
        return [self.model.items[r] for r in sorted(rows)]

    def _toggle_selected(self) -> None:
        items = self._selected()
        if items:
            self.model.tick(items, any(self.model.check(x) != Qt.CheckState.Checked for x in items))

    def _untick_all(self) -> None:
        self.ticked.clear()
        for folder in self.tree.top.walk():
            folder.ticked = 0
        self.model.tick([], False)

    def _context_menu(self, view, at) -> None:
        index = view.indexAt(at)
        menu = QMenu(self)
        if index.isValid():
            items = self._selected() or [index.data(ITEM)]
            if len(items) == 1 and isinstance(items[0], Folder):
                menu.addAction("Open", lambda: self.go(items[0]))
            menu.addAction("Tick", lambda: self.model.tick(items, True))
            menu.addAction("Untick", lambda: self.model.tick(items, False))
            if len(items) == 1 and isinstance(items[0], DeletedFile):
                folder = self.tree.home.get(id(items[0]))
                if folder and folder is not self._place:
                    menu.addAction("Go to its folder", lambda: self.go(folder))
            menu.addSeparator()
        menu.addAction("Tick everything here", lambda: self.model.tick(self.model.items, True))
        menu.exec(view.viewport().mapToGlobal(at))

    def _current_changed(self, index: QModelIndex, _old: QModelIndex) -> None:
        self.preview.show_item(index.data(ITEM) if index.isValid() else None)

    def _ticks_changed(self) -> None:
        n = len(self.ticked)
        size = sum(f.size for f in self.ticked.values())
        self._summary.setText(f"{count_files(n)} ticked, {format_size(size)}" if n else
                              "Tick files or whole folders to recover them")
        self._clear.setVisible(bool(n))
        self._recover.setEnabled(bool(n))
        self._recover.setText(f"Recover {count_files(n)}" if n else "Recover")

    def shut_down(self) -> None:
        self._loader.shut_down()
