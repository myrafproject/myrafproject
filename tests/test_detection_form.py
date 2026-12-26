"""Phase 7e: the Detection form, the marks of result tables on the images, and the background's levels and maps."""

from pathlib import Path
from typing import Any, cast

import numpy as np
import numpy.typing as npt
import pytest
from astropy.io import fits
from astropy.table import QTable

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.detection import BACKGROUND, DAOFIND, EXTRACT, DetectionForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.marks import COLOURS, Layers, TableMarks, position_columns  # noqa: E402
from myrafgui.results import ResultWindow  # noqa: E402
from myrafgui.viewer import Viewer  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.config import config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

STARS = [(20.0, 15.0), (60.0, 40.0), (85.0, 70.0), (30.0, 62.0)]
SHAPE = (90, 110)


def _field(stars: list[tuple[float, float]], seed: int, sky: float = 100.0) -> npt.NDArray[np.float32]:
    """Return an image with noise 2 on a flat sky, and round stars of FWHM 2.5."""
    y, x = np.indices(SHAPE)
    data = np.random.default_rng(seed).uniform(sky - 3.46, sky + 3.46, SHAPE)  # no peaks far above the noise
    for x0, y0 in stars:
        data += 500 * np.exp(-((x - x0) ** 2 + (y - y0) ** 2) / (2 * (2.5 / 2.3548) ** 2))
    return data.astype(np.float32)


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """Three images: four stars, the same less one, and none."""
    paths = [tmp_path / name for name in ("a.fits", "b.fits", "empty.fits")]
    for seed, (path, stars) in enumerate(zip(paths, (STARS, STARS[:3], []), strict=True)):
        fits.PrimaryHDU(_field(stars, seed), fits.Header({"OBJECT": path.stem})).writeto(path)
    return paths


@pytest.fixture
def window(qtbot: Any, files: list[Path]) -> MainWindow:
    """The window with the three images, their group selected."""
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    dialog = main.import_files(files)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    main.files.tree.setCurrentItem(main.files.groups()[0])
    return main


def _open(window: MainWindow) -> DetectionForm:
    window.tools["Detection"].trigger()
    (form,) = window.ui.mdi.findChildren(DetectionForm)
    return cast(DetectionForm, form)


def _run(form: DetectionForm, qtbot: Any) -> None:
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.main.jobs.busy() and not form.busy(), timeout=20000)


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _tables(window: MainWindow) -> list[ResultWindow]:
    return cast(list[ResultWindow], window.ui.mdi.findChildren(ResultWindow))


def _close(widget: QtWidgets.QWidget) -> None:
    """Close the window ``widget`` is in."""
    window = widget.parentWidget()
    assert window is not None
    window.close()


def _found(window: MainWindow, qtbot: Any, find: int = DAOFIND) -> ResultWindow:
    """Run the form and return the table of what it found."""
    form = _open(window)
    form.form.find.setCurrentIndex(find)
    _run(form, qtbot)
    (table,) = _tables(window)
    return table


def _same(found: Any, expected: QTable) -> None:
    assert found.colnames == expected.colnames and len(found) == len(expected)
    for name in ("x_centroid", "y_centroid"):
        np.testing.assert_allclose(found[name], expected[name])


# ----- the form ------------------------------------------------------------------------------------


def test_daofind_finds_and_marks_the_stars(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = _found(window, qtbot)
    _same(table.model.table, FitsArray.from_paths(files).daofind())
    assert "Detection: 7 stars on 2 of 3 image(s)" in _messages(window)
    assert table.marks is not None and window.layers.marks == [table.marks]
    assert table.ui.marksButton.isChecked() and not table.ui.marksButton.icon().isNull()
    (viewer,) = window.viewers()  # opened to show the marks
    assert viewer.paths == files and window.ui.mdi.activeSubWindow().widget() is table
    rows = table.marks.on(files[0])
    assert sorted(map(tuple, table.marks.points[rows].round().tolist())) == sorted(STARS)
    assert len(table.marks.on(files[1])) == 3 and len(table.marks.on(files[2])) == 0


def test_extract_uses_every_option(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window)
    form.form.extractThreshold.setText("4")
    form.form.area.setValue(3)
    form.form.levels.setValue(16)
    form.form.contrast.setText("0.01")
    form.form.boxSize.setValue(30)
    form.form.filterSize.setValue(1)
    _run(form, qtbot)
    images = FitsArray.from_paths(files)
    _same(_tables(window)[0].model.table, images.extract(4, 3, True, 16, 0.01, 30, 1))
    form.form.deblend.setChecked(False)
    assert not form.form.levels.isEnabled() and not form.form.contrast.isEnabled()
    form.form.contrast.setText("not used")
    _run(form, qtbot)
    _same(_tables(window)[1].model.table, images.extract(4, 3, False, box_size=30, filter_size=1))


def test_daofind_uses_every_option(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window)
    form.form.find.setCurrentIndex(DAOFIND)
    values = {"fwhm": "3", "daofindThreshold": "5", "noise": "2.5", "ratio": "0.9", "theta": "10", "radius": "2",
              "sharpnessLow": "0.1", "sharpnessHigh": "1.1", "roundnessLow": "-0.9", "roundnessHigh": "0.8"}
    for name, value in values.items():
        getattr(form.form, name).setText(value)
    form.form.excludeBorder.setChecked(True)
    _run(form, qtbot)
    expected = FitsArray.from_paths(files).daofind(3, 5, 2.5, 0.9, 10, 2, (0.1, 1.1), (-0.9, 0.8), True)
    _same(_tables(window)[0].model.table, expected)


def test_fields_follow_what_is_looked_for(window: MainWindow) -> None:
    form = _open(window)
    seen = []
    for find in (EXTRACT, DAOFIND, BACKGROUND):
        form.form.find.setCurrentIndex(find)
        assert form.form.pages.currentIndex() == find
        seen.append((form.form.boxSize.isVisible(), form.ui.outputRow.isVisible()))
    assert seen == [(True, False), (False, False), (True, True)]
    assert not form.form.map.isEnabled()
    form.ui.folder.setText("maps")
    assert form.form.map.isEnabled() and form.writes()
    form.form.find.setCurrentIndex(EXTRACT)
    assert not form.writes()  # the folder is for the maps only


def test_nothing_found_and_wrong_numbers(window: MainWindow, qtbot: Any) -> None:
    form = _open(window)
    form.form.find.setCurrentIndex(DAOFIND)
    form.form.fwhm.setText("wide")
    _run(form, qtbot)
    assert "FWHM" in _messages(window) and not _tables(window)
    form.form.fwhm.setText("2.5")
    form.form.daofindThreshold.setText("1e6")
    _run(form, qtbot)
    assert "Detection: no stars found" in _messages(window)
    assert not _tables(window) and not window.viewers()


def test_options_are_kept_and_defaults_are_the_library_s(window: MainWindow, qtbot: Any) -> None:
    form = _open(window)
    form.form.find.setCurrentIndex(DAOFIND)
    form.form.fwhm.setText("3.5")
    form.form.noise.setText("2")
    form.form.levels.setValue(20)
    _run(form, qtbot)
    prefix = "operations.photometry.sextractor"
    assert float(config.get(f"{prefix}.daofind.fwhm")) == 3.5 and config.get(f"{prefix}.extract.n_levels") == 20
    assert config.get(f"{prefix}.daofind.sigma") == 3.0  # v3's, left alone
    form.load_settings(config.default)
    assert float(form.form.fwhm.text()) == 2.5 and form.form.levels.value() == 32 and not form.form.noise.text()


def test_default_options_are_the_library_s() -> None:
    import inspect

    prefix = "operations.photometry.sextractor."
    options = {key.removeprefix(prefix): config.default(key) for key in config.keys() if key.startswith(prefix)}
    assert options.pop("find") == "extract"
    assert options.pop("background.rms") is inspect.signature(Fits.background_map).parameters["rms"].default
    assert len(options) == 17
    extract = {name: each.default for name, each in inspect.signature(Fits.extract).parameters.items()}
    daofind = {name: each.default for name, each in inspect.signature(Fits.daofind).parameters.items()}
    for key, value in options.items():
        find, name = key.split(".")
        if name.endswith(("_low", "_high")):
            assert value == daofind[name.split("_")[0]][name.endswith("_high")], name
        else:
            assert value == {"extract": extract, "daofind": daofind}[find][name], name


# ----- the background ------------------------------------------------------------------------------


def test_background_levels_and_maps(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window)
    form.form.find.setCurrentIndex(BACKGROUND)
    form.form.boxSize.setValue(30)
    _run(form, qtbot)
    (table,) = _tables(window)
    assert table.model.names == ["image", "background", "rms"] and len(table.model.plain) == 3
    assert table.model.plain["background"] == pytest.approx([100] * 3, abs=1)
    assert table.model.plain["rms"] == pytest.approx([2] * 3, abs=0.3)
    assert table.marks is None and table.ui.marksButton.isHidden() and table.ui.showButton.isHidden()
    before = [path.read_bytes() for path in files]
    for kind, name in enumerate(("background", "background_rms")):
        form.ui.folder.setText(str(tmp_path / name))
        form.form.map.setCurrentIndex(kind)
        _run(form, qtbot)
        for path in files:
            expected = getattr(Fits.from_path(path).background(30), name)
            np.testing.assert_allclose(fits.getdata(tmp_path / name / path.name), expected, rtol=1e-6)
    assert [path.read_bytes() for path in files] == before
    assert [window.files.name(group) for group in window.files.groups()][1:] == [
        "Detection · background", "Detection · background_rms"]


def test_maps_never_replace_the_images(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    before = [path.read_bytes() for path in files]
    form = _open(window)
    monkeypatch.setattr(form, "ask", lambda question: pytest.fail("asked"))
    form.form.find.setCurrentIndex(BACKGROUND)
    form.ui.folder.setText(str(files[0].parent))
    _run(form, qtbot)
    assert "Detection: the maps would replace the images themselves: choose another folder" in _messages(window)
    assert [path.read_bytes() for path in files] == before


def test_background_map_of_the_library(files: list[Path], tmp_path: Path) -> None:
    image = Fits.from_path(files[0])
    saved = image.background_map(tmp_path / "one", 30)
    assert saved.path == tmp_path / "one" / "a.fits" and saved.data().dtype == np.float32
    assert saved.pure_header()["OBJECT"] == "a" and "background_map" in str(saved.history())
    images = FitsArray.from_paths(files)
    maps = images.background_map(tmp_path / "all", 30, rms=True)
    assert [each.path.name for each in maps if each.path] == ["a.fits", "b.fits", "empty.fits"]
    with pytest.raises(OSError):
        images.background_map(tmp_path / "all", 30)
    again = images.background_map(tmp_path / "all", 30, overwrite=True)
    np.testing.assert_allclose(again[0].data(), saved.data())
    before = files[0].read_bytes()
    with pytest.raises(ValueError, match="another folder"):
        images.background_map(tmp_path, 30, overwrite=True)
    assert files[0].read_bytes() == before


# ----- the marks -----------------------------------------------------------------------------------


def test_filter_and_selection_change_the_marks(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = _found(window, qtbot)
    assert table.marks is not None
    table.ui.filter.setText("x_centroid > 50")
    table.apply_filter()
    assert (table.marks.points[table.marks.on(files[0])][:, 0] > 50).all() and len(table.marks.on(files[0])) == 2
    table.model.sort(table.model.names.index("x_centroid"), QtCore.Qt.SortOrder.DescendingOrder)
    table.ui.table.selectRow(0)
    (row,) = np.flatnonzero(table.marks.selected).tolist()
    assert table.marks.points[row, 0] == max(table.marks.points[:, 0])
    table.ui.filter.setText("")
    table.apply_filter()
    assert len(table.marks.on(files[0])) == 4 and not table.marks.selected.any()


def _count(viewer: Viewer, colour: tuple[int, int, int], view: Any = None) -> int:
    """Return how many pixels of the image view have about this colour."""
    image = (view or viewer.canvas).get_widget().grab().toImage().convertToFormat(QtGui.QImage.Format.Format_RGB888)
    rows = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
    picture = rows[:, :3 * image.width()].reshape(image.height(), image.width(), 3).astype(int)
    return int((np.abs(picture - np.array(colour)).max(axis=-1) < 40).sum())


BLUE, ORANGE = (0, 191, 255), (255, 165, 0)


def test_marks_are_drawn_on_each_frame(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = _found(window, qtbot)
    (viewer,) = window.viewers()
    qtbot.waitUntil(lambda: _count(viewer, BLUE) > 0, timeout=5000)
    assert _count(viewer, ORANGE) == 0
    table.ui.table.selectRow(0)
    qtbot.waitUntil(lambda: _count(viewer, ORANGE) > 0, timeout=5000)
    viewer.show_frame(2)  # nothing was found there
    qtbot.waitUntil(lambda: _count(viewer, BLUE) == 0, timeout=5000)
    viewer.show_frame(0)
    qtbot.waitUntil(lambda: _count(viewer, BLUE) > 0, timeout=5000)
    table.ui.marksButton.click()
    assert not window.layers.marks and table.ui.marksButton.icon().isNull()
    qtbot.waitUntil(lambda: _count(viewer, BLUE) == 0, timeout=5000)
    table.marks_action.trigger()
    assert table.ui.marksButton.isChecked() and window.layers.marks == [table.marks]


def test_closing_the_table_removes_its_marks(window: MainWindow, qtbot: Any) -> None:
    table = _found(window, qtbot)
    (viewer,) = window.viewers()
    qtbot.waitUntil(lambda: _count(viewer, BLUE) > 0, timeout=5000)
    _close(table)
    assert not window.layers.marks
    qtbot.waitUntil(lambda: _count(viewer, BLUE) == 0, timeout=5000)


def test_closed_viewers_are_no_longer_drawn(window: MainWindow, qtbot: Any) -> None:
    table = _found(window, qtbot)
    (viewer,) = window.viewers()
    with qtbot.waitSignal(viewer.destroyed, timeout=5000):
        _close(viewer)
    table.show_marks(False)  # would raise if the viewer were still told
    table.show_marks()


def test_compare_marks_each_image_with_its_own(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    compare = window.compare(files[0], files[2])
    _found(window, qtbot)
    assert len(window.viewers()) == 1  # the open one has the files
    qtbot.waitUntil(lambda: _count(compare, BLUE) > 0, timeout=5000)
    assert _count(compare, BLUE, compare.second) == 0
    compare.swap()
    qtbot.waitUntil(lambda: _count(compare, BLUE) == 0 and _count(compare, BLUE, compare.second) > 0, timeout=5000)


def test_show_goes_to_the_position(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = _found(window, qtbot)
    (viewer,) = window.viewers()
    labels = table.model.values[table.model.names.index("image")]
    row = int(np.flatnonzero(labels == str(files[1]))[0])
    table.ui.table.selectRow(row)
    table.show_action.trigger()
    assert viewer.index == 1 and window.ui.mdi.activeSubWindow().widget() is viewer
    viewer.canvas.zoom_to(5)
    table.ui.table.doubleClicked.emit(table.model.index(0, 0))
    current = table.ui.table.currentIndex()
    assert table.marks is not None
    path, x, y = table.marks.place(int(table.model.rows[current.row()]))
    assert viewer.paths[viewer.index] == path
    assert viewer.canvas.get_pan() == pytest.approx((x, y))


def test_show_opens_a_viewer_if_none_has_the_image(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = _found(window, qtbot)
    _close(window.viewers()[0])
    qtbot.waitUntil(lambda: not window.viewers(), timeout=5000)
    table.show_marks(False)
    table.show_on_image()
    (viewer,) = window.viewers()
    assert viewer.paths == files[:2] and table.marks_action.isChecked()  # the files with rows
    _close(viewer)
    qtbot.waitUntil(lambda: not window.viewers(), timeout=5000)
    files[0].unlink()
    table.show_on_image()
    assert "a.fits is not there any more" in _messages(window) and not window.viewers()


def test_changed_images_are_said(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = _found(window, qtbot)
    window.files_changed.emit([files[0], files[2]])
    assert "1 image(s) changed since" in table.ui.summary.text()  # nothing was found on the other


def test_marks_menu(window: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[list[str]] = []
    monkeypatch.setattr(window, "show_menu",
                        lambda menu, position: shown.append([action.text() for action in menu.actions()]))
    table = _found(window, qtbot)
    table._context_menu(QtCore.QPoint(5, 5))
    assert shown == [["Marks", "Show", "Use in Photometry", "", "Copy", "Export…", "Plot…"]]


def test_position_columns_and_colours() -> None:
    assert position_columns(["image", "x", "y"]) == ("image", "x", "y")
    assert position_columns(["file", "x", "y", "x_centroid", "y_centroid"]) == ("file", "x_centroid", "y_centroid")
    assert position_columns(["x", "y"]) is None and position_columns(["image", "x"]) is None
    layers = Layers()
    tables = [TableMarks(np.array(["a.fits"]), np.array([1.0]), np.array([np.nan]), ["1"])
              for _ in range(len(COLOURS) + 1)]
    for marks in tables:
        layers.add(marks)
    assert [marks.colour for marks in tables] == [*COLOURS, COLOURS[0]]
    layers.remove(tables[1])
    layers.add(tables[1])
    assert tables[1].colour == COLOURS[1]  # the one free
    assert len(tables[0].on(Path("a.fits"))) == 0  # no position, no mark
