"""Phase 7b: the result window (sort, filter, copy, export, plot) and the Statistics form."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.table import MaskedColumn, QTable
from astropy.time import Time

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtWidgets  # noqa: E402

from myrafgui import app, plot  # noqa: E402
from myrafgui.forms.statistics import StatisticsForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.results import ResultWindow, TableModel, show_value  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402

ASCENDING, DESCENDING = QtCore.Qt.SortOrder.AscendingOrder, QtCore.Qt.SortOrder.DescendingOrder


@pytest.fixture
def window(qtbot: Any) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    return main


@pytest.fixture
def table() -> QTable:
    """Photometry-like: files, times, a sky position, magnitudes with a NaN, ids with a missing one."""
    return QTable({
        "file": ["/data/v2.fits", "/data/v1.fits", "/data/R3.fits", "/data/v4.fits"],
        "datetime": Time(["2026-01-02T00:00:00", "2026-01-01T00:00:00", "2026-01-03T00:00:00",
                          "2026-01-04T00:00:00"]),
        "id": MaskedColumn([10, 9, 2, 1], mask=[False, False, False, True]),
        "x": [1.5, 2.5, 3.5, 4.5] * u.pix,
        "sky": SkyCoord([10, 20, 30, 40] * u.deg, [1, 2, 3, 4] * u.deg),
        "mag": [15.123456789012344, 14.0, np.nan, 14.0] * u.mag,
    })


@pytest.fixture
def results(window: MainWindow, table: QTable) -> ResultWindow:
    return window.show_table(table, "Photometry · Night 1")


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _shown(model: TableModel, name: str) -> list[str]:
    column = model.names.index(name)
    return [model.data(model.index(row, column)) for row in range(model.rowCount())]


def _click_title(results: ResultWindow, qtbot: Any, name: str) -> None:
    header = results.ui.table.horizontalHeader()
    column = results.model.names.index(name)
    qtbot.mouseClick(header.viewport(), QtCore.Qt.MouseButton.LeftButton,
                     pos=QtCore.QPoint(header.sectionViewportPosition(column) + 12, header.height() // 2))


# ----- what is shown ------------------------------------------------------------------


def test_cells_titles_and_tooltips(results: ResultWindow) -> None:
    model = results.model
    assert model.names == ["file", "datetime", "id", "x", "ra", "dec", "mag"]
    across = QtCore.Qt.Orientation.Horizontal
    assert model.headerData(3, across) == "x (pix)" and model.headerData(0, across) == "file"
    assert model.headerData(0, QtCore.Qt.Orientation.Vertical) is None
    assert _shown(model, "file") == ["v2.fits", "v1.fits", "R3.fits", "v4.fits"]
    assert _shown(model, "id") == ["10", "9", "2", ""]
    assert _shown(model, "mag") == ["15.123456789", "14", "nan", "14"]
    tip, align = QtCore.Qt.ItemDataRole.ToolTipRole, QtCore.Qt.ItemDataRole.TextAlignmentRole
    assert model.data(model.index(0, 0), tip) == "/data/v2.fits"
    assert model.data(model.index(0, 6), tip) == "15.123456789012344"
    assert model.data(model.index(0, 6), align) & QtCore.Qt.AlignmentFlag.AlignRight
    assert model.data(model.index(0, 0), align) & QtCore.Qt.AlignmentFlag.AlignLeft
    assert model.data(model.index(0, 0), QtCore.Qt.ItemDataRole.DecorationRole) is None
    assert model.rowCount(model.index(0, 0)) == model.columnCount(model.index(0, 0)) == 0
    assert results.ui.summary.text() == "4 rows · positions count from 0"


def test_show_value() -> None:
    assert [show_value(value) for value in (np.True_, False, np.int16(3), 2.0, "a")] == ["true", "false", "3", "2", "a"]


def test_other_tables(window: MainWindow) -> None:
    arrays = window.show_table(QTable({"name": ["a", "b"], "cells": [[1, 2], [3, 4]], "ok": [True, False]}), "Arrays")
    assert _shown(arrays.model, "cells") == ["[1 2]", "[3 4]"] and _shown(arrays.model, "ok") == ["true", "false"]
    assert not arrays.ui.plotButton.isEnabled() and arrays.ui.summary.text() == "2 rows"  # no numbers to plot
    empty = window.show_table(QTable({"x": np.array([], dtype=float)}), "Empty")
    empty.ui.filter.setText("a x > 1")
    empty.apply_filter()
    empty.model.sort(0)
    empty.copy()
    assert empty.model.rowCount() == 0 and QtWidgets.QApplication.clipboard().text() == "x\n"
    assert window.show_table(QTable({"n": [1]}), "One").ui.summary.text() == "1 row"


# ----- sorting ------------------------------------------------------------------------


def test_sorting_keeps_missing_values_last(results: ResultWindow) -> None:
    model = results.model
    number, mag = model.names.index("id"), model.names.index("mag")
    model.sort(number, ASCENDING)
    assert _shown(model, "id") == ["2", "9", "10", ""]  # as numbers, not as text
    model.sort(number, DESCENDING)
    assert _shown(model, "id") == ["10", "9", "2", ""]
    model.sort(mag, ASCENDING)
    assert _shown(model, "file") == ["v1.fits", "v4.fits", "v2.fits", "R3.fits"]  # ties in the table's order
    model.sort(mag, DESCENDING)
    assert _shown(model, "file") == ["v2.fits", "v1.fits", "v4.fits", "R3.fits"]


def test_clicking_a_title_sorts_then_reverses_then_restores(results: ResultWindow, qtbot: Any) -> None:
    results.ui.table.setColumnWidth(0, 150)
    orders = []
    for _ in range(3):
        _click_title(results, qtbot, "file")
        orders.append(_shown(results.model, "file"))
    assert orders == [["R3.fits", "v1.fits", "v2.fits", "v4.fits"], ["v4.fits", "v2.fits", "v1.fits", "R3.fits"],
                      ["v2.fits", "v1.fits", "R3.fits", "v4.fits"]]
    assert results.ui.table.columnWidth(0) == 150  # the user's widths stay


# ----- filtering ----------------------------------------------------------------------


@pytest.mark.parametrize(("text", "files"), [
    ("", ["v2", "v1", "R3", "v4"]),
    ("r3", ["R3"]),
    ("DATA v", ["v2", "v1", "v4"]),
    ("mag < 15", ["v1", "v4"]),
    ("mag != 14", ["v2"]),  # NaN meets no condition
    ("id >= 2 id<10", ["v1", "R3"]),
    ("id > 0", ["v2", "v1", "R3"]),  # nor does a missing value
    ("datetime > 2026-01-02T12", ["R3", "v4"]),
    ('file = "/data/r3.fits"', ["R3"]),
    ("v mag <= 14 x > 3", ["v4"]),
    ("mag <", ["v2", "v1", "R3", "v4"]),  # still being typed
    ("nothing like this", []),
])
def test_filter(results: ResultWindow, text: str, files: list[str]) -> None:
    results.model.filter(text)
    assert _shown(results.model, "file") == [f"{name}.fits" for name in files]


def test_filter_box(results: ResultWindow, qtbot: Any) -> None:
    results.model.sort(results.model.names.index("file"), DESCENDING)
    results.ui.filter.setText("mag < 15")
    qtbot.waitUntil(lambda: results.model.rowCount() == 2, timeout=5000)  # once the typing pauses
    assert _shown(results.model, "file") == ["v4.fits", "v1.fits"]  # still sorted
    assert results.ui.summary.text().startswith("2 of 4 rows")
    for text, reason in (("colour > 3", "no column colour"), ("mag > faint", "mag: faint is not a number")):
        results.ui.filter.setText(text)
        qtbot.keyClick(results.ui.filter, QtCore.Qt.Key.Key_Return)
        assert results.ui.summary.text() == reason and results.model.rowCount() == 2  # as it was


# ----- copy and export ----------------------------------------------------------------


def test_copy_the_selection_or_everything(results: ResultWindow, qtbot: Any) -> None:
    clipboard = QtWidgets.QApplication.clipboard()
    model, view = results.model, results.ui.table
    model.filter("mag < 16")
    results.ui.copyButton.click()
    lines = clipboard.text().splitlines()
    titles = ["file", "datetime", "id", "x (pix)", "ra (deg)", "dec (deg)", "mag (mag)"]
    assert len(lines) == 4 and lines[0].split("\t") == titles
    assert lines[1].split("\t")[0] == "/data/v2.fits" and lines[1].endswith("15.123456789012344")
    selection = QtCore.QItemSelection(model.index(1, 2), model.index(2, 3))
    view.selectionModel().select(selection, QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect)
    results.main.activateWindow()
    qtbot.waitUntil(results.main.isActiveWindow, timeout=5000)
    view.setFocus()
    qtbot.keyClick(view, QtCore.Qt.Key.Key_C, QtCore.Qt.KeyboardModifier.ControlModifier)
    assert clipboard.text() == "id\tx (pix)\n9\t2.5\n\t4.5\n"


def _choose(monkeypatch: pytest.MonkeyPatch, path: Path | str, chosen: str = "") -> list[str]:
    asked: list[str] = []

    def dialog(parent: Any, title: str, suggested: str, filters: str) -> tuple[str, str]:
        asked.append(suggested)
        return str(path), chosen or filters.split(";;")[0]

    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", dialog)
    return asked


@pytest.mark.parametrize("extension", [".ecsv", ".csv", ".fits", ".vot"])
def test_export_what_is_shown(results: ResultWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                              extension: str) -> None:
    path = tmp_path / f"out{extension}"
    path.write_text("old")  # the dialog asked before replacing it
    asked = _choose(monkeypatch, path)
    results.model.filter("mag > 0")
    results.model.sort(results.model.names.index("mag"), DESCENDING)
    assert results.export() == path and "Exported 3 row(s)" in _messages(results.main)
    assert asked == ["Photometry_Night_1.ecsv"]
    if extension == ".csv":
        text = path.read_text()
        assert text.startswith("# pixel positions count from 0 (add 1 for IRAF/DS9)\nfile,datetime,id,x,ra,dec,mag\n")
        read = QTable.read(path, format="ascii.csv", comment="#")
    else:
        read = QTable.read(path)
    assert list(np.asarray(read["mag"], dtype=float)) == [15.123456789012344, 14, 14]
    if extension == ".ecsv":  # the library's own table: times and sky positions as they were
        assert isinstance(read["datetime"], Time) and isinstance(read["sky"], SkyCoord) and read["mag"].unit == u.mag


def test_export_adds_the_extension_chosen(results: ResultWindow, tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    _choose(monkeypatch, tmp_path / "night.v1", "CSV (*.csv)")
    results.ui.exportButton.click()
    assert (tmp_path / "night.v1.csv").exists()
    before = (tmp_path / "night.v1.csv").read_text()
    results.model.filter("r3")
    assert results.export() is None and "night.v1.csv exists" in _messages(results.main)
    assert (tmp_path / "night.v1.csv").read_text() == before


def test_export_cancelled_or_failed(results: ResultWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _choose(monkeypatch, "")
    assert results.export() is None and _messages(results.main) == ""
    _choose(monkeypatch, tmp_path / "no such folder" / "a.csv")
    assert results.export() is None and "Export failed" in _messages(results.main)


def test_context_menu(results: ResultWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    menus: list[list[str]] = []
    monkeypatch.setattr(results.main, "show_menu",
                        lambda menu, position: menus.append([action.text() for action in menu.actions()]))
    results.ui.table.customContextMenuRequested.emit(QtCore.QPoint(5, 5))
    assert menus == [["Copy", "Export…", "Plot…"]]


# ----- plot ---------------------------------------------------------------------------


def test_plot_starts_with_magnitudes_over_time(results: ResultWindow) -> None:
    results.model.filter("v")
    results.ui.plotButton.click()
    (made,) = results.main.ui.mdi.findChildren(plot.PlotWindow)
    assert (made.ui.x.currentText(), made.ui.y.currentText()) == ("datetime", "mag") and made.ui.invert.isChecked()
    (axes,) = made.figure.axes
    assert axes.get_ylabel() == "mag (mag)" and axes.yaxis_inverted()
    assert list(axes.lines[0].get_ydata()) == [15.123456789012344, 14, 14]  # the rows shown only
    assert [made.ui.x.itemText(index) for index in range(made.ui.x.count())] == [
        "row", "datetime", "id", "x", "ra", "dec", "mag"]
    assert made.ui.y.findText("datetime") < 0


def test_plot_the_current_column_as_line_and_histogram(results: ResultWindow) -> None:
    results.ui.table.setCurrentIndex(results.model.index(0, results.model.names.index("id")))
    made = results.plot()
    assert made.ui.y.currentText() == "id" and not made.ui.invert.isChecked()
    assert np.isnan(made.figure.axes[0].lines[0].get_ydata()[3])  # missing: not drawn
    made.ui.kind.setCurrentIndex(plot.LINE)
    assert list(made.figure.axes[0].lines[0].get_ydata())[:3] == [9, 10, 2]  # joined in time order
    made.ui.x.setCurrentText("row")
    assert made.figure.axes[0].get_xlabel() == "row"
    made.ui.y.setCurrentText("mag")
    made.ui.kind.setCurrentIndex(plot.HISTOGRAM)
    axes = made.figure.axes[0]
    assert sum(bar.get_height() for bar in axes.patches) == 3 and axes.get_xlabel() == "mag (mag)"
    assert not made.ui.x.isEnabled() and not made.ui.invert.isEnabled()
    made.grab()


def test_header_values_compare_as_numbers(window: MainWindow) -> None:
    """A column with numbers and text (header values): numbers come first, and compare with numbers only."""
    values = MaskedColumn(length=7, dtype=object, name="value", mask=True)
    for row, value in enumerate([100, "R", 15.5, True, "9", 2]):
        values[row] = value
        values.mask[row] = False
    model = window.show_table(QTable({"key": list("ABCDEFG"), "value": values}), "Header").model
    model.sort(1)
    assert _shown(model, "value") == ["2", "15.5", "100", "9", "R", "True", ""]
    model.sort(1, DESCENDING)
    assert _shown(model, "value") == ["True", "R", "9", "100", "15.5", "2", ""]
    model.sort(-1)
    for text, keys in (("value > 9", "AC"), ("value = 100", "A"), ("value != 2", "ABCDE"), ("value = r", "B"),
                       ("value >= nan", "BD"), ("value < 50 c", "C")):
        model.filter(text)
        assert "".join(_shown(model, "key")) == keys, text


def test_plot_leaves_out_what_cannot_be_drawn(window: MainWindow) -> None:
    made = window.show_table(QTable({"cells": [[1, 2], [3, 4]], "name": ["a", "b"], "n": [1, 2]}), "Odd").plot()
    assert list(made.values) == ["row", "n"] and made.ui.y.currentText() == "n"


# ----- the Statistics form ------------------------------------------------------------


def _form(window: MainWindow, qtbot: Any, tmp_path: Path) -> StatisticsForm:
    paths = []
    for index in range(3):
        paths.append(tmp_path / f"frame{index}.fits")
        fits.PrimaryHDU(np.arange(48, dtype=np.int16).reshape(6, 8) + 100 * index).writeto(paths[-1])
    dialog = window.import_files(paths)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    window.files.tree.setCurrentItem(window.files.groups()[0])
    window.tools["Statistics"].trigger()
    (form,) = window.ui.mdi.findChildren(StatisticsForm)
    return form


def _run(form: StatisticsForm, qtbot: Any) -> ResultWindow:
    before = form.main.ui.mdi.subWindowList()
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.main.jobs.busy(), timeout=10000)
    (made,) = [sub for sub in form.main.ui.mdi.subWindowList() if sub not in before]
    results = made.widget()
    assert isinstance(results, ResultWindow) and made.windowTitle() == results.title
    return results


def test_statistics_open_in_a_result_window(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    form = _form(window, qtbot, tmp_path)
    assert not form.ui.outputRow.isVisible() and not form.positions.isEnabled()
    results = _run(form, qtbot)
    assert results.title == "Statistics · Group 1"
    assert results.model.names == ["image", "npix", "mean", "stddev", "min", "max"]
    assert _shown(results.model, "image") == ["frame0.fits", "frame1.fits", "frame2.fits"]
    assert _shown(results.model, "mean") == ["23.5", "123.5", "223.5"]
    group = window.files.groups()[0]
    window.files.tree.setCurrentItem(group.child(1))
    assert _run(form, qtbot).title == "Statistics · frame1.fits"  # each run has its own window
    group.child(2).setSelected(True)
    assert _run(form, qtbot).title == "Statistics · 2 images of Group 1"


def test_pixel_values(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    form = _form(window, qtbot, tmp_path)
    form.form.values.setChecked(True)
    assert form.positions.isEnabled()
    form.ui.runButton.click()
    assert "give the positions to read" in _messages(window) and not window.jobs.busy()
    form.positions.picker.replace([(3.4, 1.6), (7, 5)])  # each is in one pixel
    results = _run(form, qtbot)
    assert _shown(results.model, "value") == ["19", "47", "119", "147", "219", "247"]
    assert results.ui.summary.text() == "6 rows · positions count from 0"
    form.positions.picker.replace([(8, 0)])
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    assert "pixel outside the image (8 x 6)" in _messages(window)
