"""Drives the real window through a scan, a folder tick and a recovery."""

import os
import time

import pytest
from PySide6.QtCore import Qt

import demo
from kir_recover.core.model import Health
from kir_recover.ui.recover_dialog import RecoverDialog
from kir_recover.ui.window import MainWindow


@pytest.fixture
def window(qtbot, tmp_path):
    path = tmp_path / "demo.img"
    path.write_bytes(demo.build())
    w = MainWindow()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    w.scan_image(str(path))
    qtbot.waitUntil(lambda: w.results is not None, timeout=15_000)
    yield w
    w.close()


def names(page):
    return [i.name for i in page.model.items]


def test_recover_a_whole_deleted_folder(window, qtbot, tmp_path):
    page = window.results
    assert names(page)[0] == "Palawan trip 2025"  # Newest first, folder as one item.
    page._table.selectRow(0)
    page._toggle_selected()
    assert len(page.ticked) == 8
    dialog = RecoverDialog(window._volume, "Image", list(page.ticked.values()), window)
    dialog._path.setText(str(tmp_path))
    dialog._start()
    qtbot.waitUntil(lambda: dialog.report is not None, timeout=15_000)
    trip = os.path.join(dialog.report.folder, "Users", "Maria", "Pictures", "Palawan trip 2025")
    with open(os.path.join(trip, "IMG_20250412.jpg"), "rb") as f:
        assert f.read() == demo.scene(0)
    assert os.path.isfile(os.path.join(trip, "Day 2 - El Nido", "island-hopping-1.jpg"))


def test_browsing_searching_and_filters(window, qtbot):
    page = window.results
    page.go(page.model.items[0])
    assert names(page)[0] == "Day 2 - El Nido"
    page._go_up()
    assert page._place.name == "Pictures"
    page._go_back()
    page._go_back()
    assert page._place == "Recently deleted"
    page._search.setText("budget")
    qtbot.waitUntil(lambda: names(page) == ["Budget 2025.xlsx"], timeout=2000)
    page._search.clear()
    page._set_period(3600)
    qtbot.waitUntil(lambda: "Budget 2025.xlsx" not in names(page) and len(names(page)) == 2, timeout=2000)
    page._set_period(0)
    page._show_everything()
    page.go("Documents")
    lost = next(i for i in page.model.items if i.name.startswith("Birth"))
    assert lost.health == Health.LOST


def test_deep_scan_keeps_ticks(window, qtbot):
    page = window.results
    page.model.tick([page.model.items[0]], True)
    page.deep_scan.emit()
    qtbot.waitUntil(lambda: page.deep_done, timeout=20_000)
    assert len(page.ticked) == 8


def test_warns_before_saving_to_the_same_drive(window, tmp_path):
    source = os.path.splitdrive(str(tmp_path))[0]
    dialog = RecoverDialog(window._volume, source, window.results.result.files[:1], window)
    dialog._path.setText(str(tmp_path))
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    assert dialog._warning.height() >= dialog._warning.heightForWidth(462)  # Not cut off.
    assert not dialog._go.isEnabled()
    dialog._anyway.setChecked(True)
    assert dialog._go.isEnabled()
