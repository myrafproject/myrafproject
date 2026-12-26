"""Phase 7e: the Photometry form with star tracking, and "Use in Photometry" of result tables."""

import inspect
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from astropy.io import fits
from astropy.table import QTable

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.photometry import AUTO, PhotometryForm, read_apertures  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.results import ResultWindow, export_table  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib._photometry import CENTER_ALGORITHMS, SKY_ALGORITHMS  # noqa: E402
from myraflib.config import DEFAULT_SETTINGS, config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

SHAPE = (140, 160)
SHIFTS = [(0, 0), (5, -3), (-4, 6)]  # of each image's stars, in pixels
_random = np.random.default_rng(3)
STARS = [(float(x), float(y)) for x, y in zip(_random.permutation(np.arange(20, 145, 10)),
                                              _random.permutation(np.arange(20, 125, 8))[:13], strict=False)]


def _write(path: Path, seed: int, shift: tuple[int, int], stars: bool = True) -> Path:
    y, x = np.indices(SHAPE)
    data = np.random.default_rng(seed).normal(200, 3, SHAPE)
    for number, (x0, y0) in enumerate(STARS if stars else []):
        data += (3000 + 700 * number) * np.exp(-((x - x0 - shift[0]) ** 2 + (y - y0 - shift[1]) ** 2) / (2 * 1.5 ** 2))
    header = fits.Header({"OBJECT": "V1", "EXPTIME": 20.0 + seed, "GAIN": 2.0, "FILTER": "R",
                          "DATE-OBS": f"2026-12-20T20:0{seed}:00"})
    fits.PrimaryHDU(data.astype(np.float32), header).writeto(path)
    return path


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """Three images of the same stars, each moved by a few pixels."""
    return [_write(tmp_path / f"n{seed}.fits", seed, shift) for seed, shift in enumerate(SHIFTS)]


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


def _open(window: MainWindow) -> PhotometryForm:
    window.tools["Photometry"].trigger()
    (form,) = window.ui.mdi.findChildren(PhotometryForm)
    return cast(PhotometryForm, form)


def _wait(window: MainWindow, qtbot: Any) -> None:
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=30000)
    qtbot.waitUntil(lambda: not any(form.busy() for form in window.ui.mdi.findChildren(PhotometryForm)), timeout=5000)


def _run(form: PhotometryForm, qtbot: Any) -> ResultWindow | None:
    """Run the form; return the table's window, or ``None`` when none opened."""
    before = _tables(form.main)
    form.ui.runButton.click()
    _wait(form.main, qtbot)
    new = [table for table in _tables(form.main) if table not in before]
    return new[0] if new else None


def _tables(window: MainWindow) -> list[ResultWindow]:
    return cast(list[ResultWindow], window.ui.mdi.findChildren(ResultWindow))


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _same(window: ResultWindow | None, expected: QTable) -> None:
    assert window is not None
    found = window.model.table
    assert found.colnames == expected.colnames and len(found) == len(expected)
    for name in ("x_centroid", "y_centroid", "aperture", "flux", "mag", "mag_err", "sky"):
        np.testing.assert_allclose(np.asarray(found[name], dtype=float), np.asarray(expected[name], dtype=float))


# ----- the form ------------------------------------------------------------------------------------


def test_defaults_are_the_library_s(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window)
    assert _run(form, qtbot) is None and "mark the stars to measure" in _messages(window)
    form.positions.picker.add(STARS[:4])
    table = _run(form, qtbot)
    _same(table, FitsArray.from_paths(files).photometry(STARS[:4]))
    assert table is not None and not table.marks_action.isChecked() and len(table.model.plain) == 12


def test_every_option_is_used(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window)
    form.positions.picker.add(STARS[:3])
    ui = form.form
    for name, text in {"apertures": "2.5, 4", "annulus": "8", "dannulus": "6", "cbox": "7", "zmag": "23.5",
                       "readnoise": "4"}.items():
        getattr(ui, name).setText(text)
    ui.salgorithm.setCurrentText("median")
    ui.calgorithm.setCurrentText("centroid")
    ui.itime.setEditText("EXPTIME")
    ui.epadu.setEditText("GAIN")
    ui.fwhmGauss.setChecked(True)
    form.headers.choose(["FILTER", "OBJECT"])
    table = _run(form, qtbot)
    _same(table, FitsArray.from_paths(files).photometry(
        STARS[:3], apertures=[2.5, 4], annulus=8, dannulus=6, zmag=23.5, itime="EXPTIME", epadu="GAIN", readnoise=4,
        calgorithm="centroid", cbox=7, salgorithm="median", headers=["FILTER", "OBJECT"], fwhm_gauss=True))
    assert table is not None and table.model.names[-2:] == ["FILTER_hea", "OBJECT_hea"]
    assert table.model.table.meta["readnoise"] == 4 and np.isfinite(table.model.plain["fwhm_gauss"]).all()


def test_wrong_values_are_refused(window: MainWindow, qtbot: Any) -> None:
    form = _open(window)
    form.positions.picker.add(STARS[:1])
    for field, text, message in ((form.form.apertures, "", "give the radius of an aperture"),
                                 (form.form.apertures, "3 wide", "'wide' is not a number"),
                                 (form.form.zmag, "", "give the zero point"),
                                 (form.form.annulus, "x", "sky ring's radius")):
        before = field.text()
        field.setText(text)
        assert _run(form, qtbot) is None and message in _messages(window)
        field.setText(before)
    form.form.itime.setEditText(" ")
    assert _run(form, qtbot) is None and "give the exposure time" in _messages(window)
    form.form.itime.setEditText("NOTHERE")
    assert _run(form, qtbot) is None and "NOTHERE" in _messages(window)  # the library's own refusal


def test_apertures_typed() -> None:
    assert read_apertures("3 5,8.5, 10") == [3, 5, 8.5, 10]


def test_lists_match_the_library(window: MainWindow) -> None:
    form = _open(window).form
    assert tuple(form.salgorithm.itemText(row) for row in range(form.salgorithm.count())) == SKY_ALGORITHMS
    assert tuple(form.calgorithm.itemText(row) for row in range(form.calgorithm.count())) == (AUTO, *CENTER_ALGORITHMS)


def test_pages_and_fields_in_use(window: MainWindow) -> None:
    form = _open(window)
    for page, button in enumerate((form.form.starsTab, form.form.optionsTab, form.form.headersTab)):
        button.click()
        assert form.form.pages.currentIndex() == page
    assert not form.form.cbox.isEnabled() and not form.reference.isEnabled()
    form.form.track.setChecked(True)
    assert form.form.cbox.isEnabled() and form.reference.isEnabled()  # auto centres when tracking
    form.form.calgorithm.setCurrentText("none")
    assert not form.form.cbox.isEnabled()
    offered = [form.form.itime.itemText(row) for row in range(form.form.itime.count())]
    assert offered == ["EXPTIME"] and form.form.epadu.itemText(0) == "GAIN"  # of the file clicked


# ----- settings ------------------------------------------------------------------------------------


def test_options_are_kept(window: MainWindow, qtbot: Any) -> None:
    form = _open(window)
    form.positions.picker.add(STARS[:2])
    form.form.apertures.setText("3 6.5")
    form.form.zmag.setText("22.25")
    form.form.itime.setEditText("EXPTIME")
    form.form.salgorithm.setCurrentText("mean")
    form.headers.choose(["FILTER", "AIRMASS"])  # the second is not in the header
    _run(form, qtbot)
    prefix = "operations.photometry"
    assert config.get(f"{prefix}.apertures") == [3, 6.5] and config.get("ZMag") == 22.25
    assert config.get(f"{prefix}.exposure") == "EXPTIME" and config.get(f"{prefix}.salgorithm") == "mean"
    assert config.get(f"{prefix}.headers_to_extract") == ["FILTER", "AIRMASS"]
    window.ui.mdi.closeAllSubWindows()
    qtbot.waitUntil(lambda: not window.ui.mdi.findChildren(PhotometryForm), timeout=5000)
    again = _open(window)
    assert read_apertures(again.form.apertures.text()) == [3, 6.5] and again.form.itime.currentText() == "EXPTIME"
    assert again.headers.chosen() == ["FILTER", "AIRMASS"] and not again.positions.points()
    again.ui.defaultsButton.click()
    assert again.form.apertures.text() == "3.0" and again.form.itime.currentText() == "1"
    assert again.form.salgorithm.currentText() == "mode" and again.headers.chosen() == []


def test_v3_settings_are_read(window: MainWindow) -> None:
    config.set("operations.photometry.exposure", "None")
    config.set("operations.photometry.apertures", [])
    config.set("ZMag", 21)
    form = _open(window)
    assert form.form.itime.currentText() == "1" and form.form.apertures.text() == "3.0"
    assert float(form.form.zmag.text()) == 21


def test_default_options_are_the_library_s() -> None:
    library = {name: each.default for name, each in inspect.signature(FitsArray.photometry).parameters.items()}
    options = DEFAULT_SETTINGS["operations"]["photometry"]
    assert DEFAULT_SETTINGS["ZMag"] == library["zmag"] and options["apertures"] == [library["apertures"]]
    assert float(options["exposure"]) == library["itime"] and float(options["epadu"]) == library["epadu"]
    assert options["calgorithm"] == AUTO and library["calgorithm"] is None
    for name in ("annulus", "dannulus", "salgorithm", "cbox", "readnoise", "fwhm_gauss", "track"):
        assert options[name] == library[name], name


# ----- tracking ------------------------------------------------------------------------------------


def test_tracking_follows_the_stars(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window)
    viewer = window.display(files, "n")
    viewer.show_frame(1)
    form.positions.pick()
    dx, dy = SHIFTS[1]
    points = [(x + dx, y + dy) for x, y in STARS[:5]]
    form.positions.picker.add(points)
    viewer.show_frame(2)  # looking at another frame does not move the stars there
    form.form.track.setChecked(True)
    line = form.reference.ui.image.lineEdit()
    assert line is not None and line.placeholderText() == "n1.fits, where the stars were marked"
    table = _run(form, qtbot)
    _same(table, FitsArray.from_paths(files).photometry(points, track=True, reference=1))
    assert table is not None and "Photometry: 3 image(s): 3 matched" in _messages(window)
    plain = table.model.plain
    for path, shift in zip(files, SHIFTS, strict=True):
        rows = plain[plain["file"] == str(path)]
        assert list(rows["id"]) == [1, 2, 3, 4, 5]
        expected = np.asarray(STARS[:5]) + shift
        np.testing.assert_allclose(np.column_stack([rows["x_centroid"], rows["y_centroid"]]), expected, atol=0.1)
    assert table.marks_action.isChecked() and table.marks is not None and len(table.marks.on(files[2])) == 5


def test_tracking_without_positions(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window)
    form.form.track.setChecked(True)
    assert form.form.note.text().startswith("No position given")
    _same(_run(form, qtbot), FitsArray.from_paths(files).photometry(track=True))


def test_another_reference(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    other = _write(tmp_path / "other.fits", 7, (8, 8))
    form = _open(window)
    form.form.track.setChecked(True)
    form.positions.picker.add([(x + 8, y + 8) for x, y in STARS[:4]])
    assert form.positions.picker.marked_on is None and not form.form.note.isVisibleTo(form)  # typed: on no image
    form.positions.picker.set_image(files[0], None)
    form.positions.picker.add([(STARS[4][0] + 8, STARS[4][1] + 8)])
    form.reference.set_path(other)
    assert "were marked on n0.fits" in form.form.note.text()
    points = [(x + 8, y + 8) for x, y in STARS[:5]]
    expected = FitsArray.from_paths(files).photometry(points, track=True, reference=Fits.from_path(other))
    _same(_run(form, qtbot), expected)
    form.reference.ui.image.setEditText("nowhere.fits")
    assert _run(form, qtbot) is None and "no file nowhere.fits" in _messages(window)


def test_images_that_cannot_be_matched_are_told(window: MainWindow, qtbot: Any, files: list[Path],
                                                tmp_path: Path) -> None:
    _write(files[2].with_name("blank.fits"), 8, (0, 0), stars=False)
    window.add_files([files[0], files[1], tmp_path / "blank.fits"], "mixed")
    qtbot.waitUntil(lambda: len(window.files.groups()) == 2, timeout=10000)
    window.files.tree.setCurrentItem(window.files.groups()[1])
    form = _open(window)
    form.form.track.setChecked(True)
    form.positions.picker.add(STARS[:3])
    table = _run(form, qtbot)
    assert table is not None and "2 matched, 1 " in _messages(window)


def test_tracked_table_can_be_exported(window: MainWindow, qtbot: Any, tmp_path: Path,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    form = _open(window)
    form.form.track.setChecked(True)
    table = _run(form, qtbot)
    assert table is not None
    for ending in ("ecsv", "csv", "fits", "vot"):
        target = tmp_path / f"phot.{ending}"
        monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(target), ""))
        assert export_table(window, table, table.model, "phot", "Export") == target and target.stat().st_size


# ----- where the marks are -------------------------------------------------------------------------


def test_marks_remember_their_image(window: MainWindow, files: list[Path]) -> None:
    picker = _open(window).positions.picker
    viewer = window.display(files, "n")
    picker.start(viewer)
    picker.add(STARS[:2])
    assert picker.marked_on == files[0]
    viewer.show_frame(1)
    assert picker.path == files[1] and picker.marked_on == files[0]
    picker.set_point(0, 30, 30)
    assert picker.marked_on == files[1]
    picker.undo()
    assert picker.marked_on == files[0] and picker.points == STARS[:2]
    picker.replace(STARS[:2], files[2])  # the same positions, on another image
    assert picker.marked_on == files[2]


# ----- Use in Photometry ---------------------------------------------------------------------------


def _detected(window: MainWindow, files: list[Path]) -> ResultWindow:
    return window.show_table(FitsArray.from_paths(files).daofind(threshold=20), "found")


def test_use_in_photometry(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = _detected(window, files)
    table.ui.photometryButton.click()
    _wait(window, qtbot)
    (form,) = window.ui.mdi.findChildren(PhotometryForm)
    first = Fits.from_path(files[0]).daofind(threshold=20)
    np.testing.assert_allclose(form.positions.points(), np.column_stack([first["x_centroid"], first["y_centroid"]]))
    assert form.positions.picker.marked_on == files[0]
    assert f"Photometry: {len(first)} position(s) of n0.fits" in _messages(window)
    # the image in the viewer used last, the rows shown and their order
    form.form.optionsTab.click()
    window.display(files, "n").show_frame(1)
    table.ui.filter.setText("x_centroid > 80")
    table.apply_filter()
    table.model.sort(table.model.names.index("flux"))
    table.photometry_action.trigger()
    _wait(window, qtbot)
    second = Fits.from_path(files[1]).daofind(threshold=20)
    second = second[second["x_centroid"] > 80]
    second.sort("flux")
    np.testing.assert_allclose(form.positions.points(), np.column_stack([second["x_centroid"], second["y_centroid"]]))
    assert form.positions.picker.marked_on == files[1] and form.form.starsTab.isChecked()
    form.positions.picker.undo()
    assert len(form.positions.points()) == len(first) and form.positions.picker.marked_on == files[0]


def test_use_photometry_s_own_table(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    table = window.show_table(FitsArray.from_paths(files[:1]).photometry(STARS[:3], apertures=[3, 5, 8]), "phot")
    assert len(table.model.plain) == 9 and table.marks is not None
    table.use_in_photometry()
    _wait(window, qtbot)
    (form,) = window.ui.mdi.findChildren(PhotometryForm)
    assert form.positions.points() == STARS[:3]  # each star once


def test_use_in_photometry_needs_a_row(window: MainWindow, files: list[Path]) -> None:
    table = _detected(window, files)
    table.ui.filter.setText("x_centroid > 9999")
    table.apply_filter()
    table.use_in_photometry()
    assert "no row with a position is shown" in _messages(window)
    assert not window.ui.mdi.findChildren(PhotometryForm)
    plain = window.show_table(FitsArray.from_paths(files).imstat(), "imstat")
    assert plain.ui.photometryButton.isHidden()


def test_a_star_in_several_apertures_is_one_mark(window: MainWindow, files: list[Path],
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from myrafgui import marks

    drawn: list[Any] = []
    monkeypatch.setattr(marks, "draw_marks", lambda *args: drawn.append(args))
    table = window.show_table(FitsArray.from_paths(files[:1]).photometry(STARS[:3], apertures=[3, 5]), "phot")
    table.ui.table.selectRow(3)  # the second star, in its second aperture
    assert table.marks is not None
    table.marks.draw(files[0], None, None)
    _, _, points, names, selected, _ = drawn[-1]
    assert sorted(map(tuple, points.tolist())) == sorted(STARS[:3])
    assert [names[index] for index in selected] == ["2"]
