"""Phase 7d: the geometry forms Shift, Rotate, Crop and Bin, and the resampling options they share."""

import inspect
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.align import AlignForm  # noqa: E402
from myrafgui.forms.geometry import (  # noqa: E402
    BIN,
    BOUNDARY,
    INTERPOLANT,
    MATCH_IRAF,
    SHARED,
    BinForm,
    CropForm,
    ResamplingBox,
    RotateForm,
    ShiftForm,
)
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.config import config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.choices import FAST_INTERPOLANTS, INTERPOLANTS  # noqa: E402

SHAPE = (30, 40)


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    paths = [tmp_path / "a.fits", tmp_path / "b.fits"]
    for seed, path in enumerate(paths):
        data = np.random.default_rng(seed).integers(100, 1000, SHAPE).astype(np.int16)
        fits.PrimaryHDU(data, fits.Header({"OBJECT": "M42"})).writeto(path)
    return paths


@pytest.fixture
def window(qtbot: Any, files: list[Path]) -> MainWindow:
    """The window with both files, their group selected."""
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    dialog = main.import_files(files)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    main.files.tree.setCurrentItem(main.files.groups()[0])
    return main


def _open(window: MainWindow, name: str, kind: Any) -> Any:
    """Open a form from its tool; it may change the files without asking."""
    window.tools[name].trigger()
    (form,) = window.ui.mdi.findChildren(kind)
    form.confirmed = True
    return form


def _run(form: Any, qtbot: Any) -> None:
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.main.jobs.busy() and not form.busy(), timeout=20000)


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _data(paths: list[Path]) -> list[Any]:
    return [Fits.from_path(path).data() for path in paths]


def _expected(paths: list[Path], method: str, *args: Any, **options: Any) -> list[Any]:
    """Return what the library makes of the files, without changing them."""
    images = [Fits(ccd=Fits.from_path(path).ccd()) for path in paths]
    return [getattr(image, method)(*args, **options).data() for image in images]


def _same(found: list[Any], expected: list[Any]) -> bool:
    return len(found) == len(expected) and all(
        one.dtype == other.dtype and np.array_equal(one, other) for one, other in zip(found, expected, strict=True))


# ----- resampling ------------------------------------------------------------------------------


def test_resampling_options(qtbot: Any) -> None:
    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    box = ResamplingBox(parent)
    names = box.ui.interpolant
    assert [names.itemData(row) for row in range(names.count())] == list(INTERPOLANTS)
    listed = [names.itemText(row) for row in range(names.count())]
    assert [name for name in listed if not name.endswith(" (as IRAF)")] == list(FAST_INTERPOLANTS)
    assert box.options() == {"interpolant": "linear", "boundary": "nearest", "constant": 0.0, "match_iraf": False}
    names.setCurrentText("spline3")
    box.ui.matchIraf.setChecked(True)
    box.ui.matchIraf.setChecked(False)
    assert names.currentText() == "spline3"  # the choice stays
    names.setCurrentText("sinc (as IRAF)")
    assert box.ui.matchIraf.isChecked() and not box.ui.constant.isEnabled()
    box.ui.boundary.setCurrentText("constant")
    box.ui.constant.setText("-5.5")
    assert box.ui.constant.isEnabled()
    assert box.options() == {"interpolant": "sinc", "boundary": "constant", "constant": -5.5, "match_iraf": True}
    box.ui.matchIraf.setChecked(False)
    assert names.currentText() == "linear"  # sinc needs IRAF's pixels
    box.ui.constant.setText("sky")
    with pytest.raises(ValueError, match="constant: 'sky' is not a number"):
        box.options()
    box.ui.boundary.setCurrentText("wrap")
    assert box.options()["constant"] == 0.0  # not used, so not read


def test_the_defaults_are_the_library_s() -> None:
    """The commands start from these too, whatever the settings are."""
    for method in (Fits.shift, Fits.rotate, Fits.align):
        own = inspect.signature(method).parameters
        assert {key: config.default(key) for key in SHARED} == {
            key: own[key.rpartition(".")[2]].default for key in SHARED}
    assert config.default("operations.transform.align.method") == inspect.signature(Fits.align).parameters[
        "method"].default
    assert config.default(f"{BIN}.method") == inspect.signature(Fits.bin).parameters["method"].default


def test_one_set_of_options_for_all_three(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    config.set("operations.transform.align.method", "wcs")
    shift, rotate = _open(window, "Shift", ShiftForm), _open(window, "Rotate", RotateForm)
    align = _open(window, "Align", AlignForm)
    assert align.form.method.currentText() == "WCS"
    shift.form.xShift.setText("1.5")
    shift.resampling.ui.interpolant.setCurrentText("poly5 (as IRAF)")
    shift.resampling.ui.boundary.setCurrentText("constant")
    shift.resampling.ui.constant.setText("3")
    chosen = {"interpolant": "poly5", "match_iraf": True, "boundary": "constant", "constant": 3.0}
    assert rotate.resampling.options() != chosen  # not before Run
    _run(shift, qtbot)
    assert [form.resampling.options() for form in (shift, rotate, align)] == [chosen] * 3
    assert align.form.method.currentText() == "WCS"
    window.ui.mdi.closeAllSubWindows()
    qtbot.waitUntil(lambda: not window.ui.mdi.findChildren(RotateForm), timeout=5000)
    again = _open(window, "Rotate", RotateForm)
    assert again.resampling.options() == chosen and again.form.angle.text() == ""
    again.resampling.ui.matchIraf.setChecked(False)  # back to linear
    again.form.angle.setText("5")
    _run(again, qtbot)
    assert config.get(INTERPOLANT) == "linear" and config.get(MATCH_IRAF) is False
    qtbot.waitUntil(lambda: not window.ui.mdi.findChildren(AlignForm), timeout=5000)
    assert _open(window, "Align", AlignForm).resampling.options() == {
        **chosen, "interpolant": "linear", "match_iraf": False}


def test_settings_that_do_not_fit(window: MainWindow, caplog: pytest.LogCaptureFixture) -> None:
    config.set(INTERPOLANT, "sinc")  # with myraf config; IRAF alone has it
    config.set(BOUNDARY, "mirror")
    form = _open(window, "Shift", ShiftForm)
    assert form.resampling.options() == {"interpolant": "sinc", "match_iraf": True, "boundary": "nearest",
                                         "constant": 0.0}
    assert f"setting {BOUNDARY} not used: no entry mirror in the list" in caplog.text


# ----- Shift and Rotate --------------------------------------------------------------------------


def test_shift_in_place(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Shift", ShiftForm)
    _run(form, qtbot)
    assert "Shift: give the shift along x or y" in _messages(window)
    form.form.yShift.setText("up")
    _run(form, qtbot)
    assert "Shift: y shift: 'up' is not a number" in _messages(window)
    form.form.xShift.setText("2.5")
    form.form.yShift.setText("-1")
    form.resampling.ui.boundary.setCurrentText("constant")
    form.resampling.ui.constant.setText("7")
    expected = _expected(files, "shift", 2.5, -1.0, boundary="constant", constant=7.0)
    _run(form, qtbot)
    assert _same(_data(files), expected) and "Shift: changed 2 image(s)" in _messages(window)
    assert "shift(" in Fits.from_path(files[0]).history()[-1]


def test_rotate_to_a_folder(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window, "Rotate", RotateForm)
    _run(form, qtbot)
    assert "Rotate: give the angle" in _messages(window)
    before = _data(files)
    form.form.angle.setText("12.5")
    form.resampling.ui.interpolant.setCurrentText("poly3 (as IRAF)")
    form.ui.folder.setText(str(tmp_path / "out"))
    _run(form, qtbot)
    made = [tmp_path / "out" / path.name for path in files]
    assert _same(_data(made), _expected(files, "rotate", 12.5, interpolant="poly3", match_iraf=True))
    assert _same(_data(files), before) and "Rotate: wrote to out: 2 image(s)" in _messages(window)
    assert [window.files.name(group) for group in window.files.groups()] == ["Group 1", "Rotate · out"]


# ----- Crop --------------------------------------------------------------------------------------


def _values(form: CropForm) -> tuple[int, ...]:
    return tuple(box.value() for box in form.boxes)


def test_crop_typed(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Crop", CropForm)
    form.form.x.setValue(3)
    form.form.widthBox.setValue(10)
    _run(form, qtbot)
    assert "Crop: draw the part to keep on the image, or type its width and height" in _messages(window)
    form.form.heightBox.setValue(12)
    assert form.picker.rectangle == (3, 0, 10, 12)
    expected = _expected(files, "crop", 3, 0, 10, 12)
    _run(form, qtbot)
    assert _same(_data(files), expected) and _values(form) == (3, 0, 10, 12)  # ready for the next group


def test_crop_drawn_on_the_image(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Crop", CropForm)
    form.form.pickButton.click()  # no viewer is open: it opens the files chosen
    (viewer,) = window.viewers()
    assert viewer.picker is form.picker and form.form.pickButton.isChecked()
    form.picker.press(5, 4, 1)
    form.picker.drag(24, 13)
    form.picker.drop()
    assert _values(form) == (5, 4, 20, 10)
    form.form.y.setValue(6)
    assert form.picker.rectangle == (5, 6, 20, 10)
    form.form.widthBox.setValue(0)  # while another width is typed
    assert form.picker.rectangle is None and _values(form) == (5, 6, 0, 10)
    form.picker.undo()
    assert _values(form) == (5, 6, 20, 10)
    form.picker.remove_action.trigger()
    assert _values(form) == (0, 0, 0, 0)
    form.picker.undo()
    expected = _expected(files, "crop", 5, 6, 20, 10)
    _run(form, qtbot)
    assert _same(_data(files), expected)
    assert viewer.picker is None and not form.form.pickButton.isChecked()  # the image is the part now
    qtbot.waitUntil(lambda: viewer.frame is not None and viewer.frame.data.shape == (10, 20), timeout=5000)


def test_crop_copies_keep_the_rectangle(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window, "Crop", CropForm)
    form.form.pickButton.click()
    form.picker.set((0, 0, 5, 5))
    form.ui.folder.setText(str(tmp_path / "out"))
    _run(form, qtbot)
    assert _data([tmp_path / "out" / "a.fits"])[0].shape == (5, 5) and _data(files)[0].shape == SHAPE
    assert form.picker.viewer is not None and form.picker.rectangle == (0, 0, 5, 5)


def test_crop_refuses_a_smaller_file_before_changing_any(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    Fits.from_path(files[1]).bin(2)
    before = [path.read_bytes() for path in files]
    form = _open(window, "Crop", CropForm)
    form.picker.set((0, 0, 30, 20))
    _run(form, qtbot)
    assert "b.fits: crop (0, 0, 30, 20) is outside the image (20 x 15)" in _messages(window)
    assert [path.read_bytes() for path in files] == before


def test_compare_follows_an_image_of_another_size(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    viewer = window.compare(*files)
    viewer.ui.difference.setChecked(True)
    window.files.tree.setCurrentItem(window.files.groups()[0].child(0))
    form = _open(window, "Bin", BinForm)
    _run(form, qtbot)
    qtbot.waitUntil(lambda: viewer.frame is not None and viewer.frame.data.shape == (15, 20), timeout=5000)
    assert not viewer.ui.difference.isChecked() and not viewer.ui.difference.isEnabled()


# ----- Bin ---------------------------------------------------------------------------------------


def test_bin(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Bin", BinForm)
    form.form.x.setValue(1)
    form.form.y.setValue(1)
    _run(form, qtbot)
    assert "Bin: 1 along x and y changes nothing" in _messages(window)
    form.form.x.setValue(4)
    form.form.y.setValue(3)
    form.form.method.setCurrentText("sum")
    expected = _expected(files, "bin", (4, 3), "sum")
    _run(form, qtbot)
    assert _data(files)[0].shape == (10, 10)  # whole numbers are stored as integers: only the values are compared
    assert all(np.array_equal(one, other) for one, other in zip(_data(files), expected, strict=True))
    assert [config.get(f"{BIN}.{name}") for name in ("x", "y", "method")] == [4, 3, "sum"]
    form.form.x.setValue(2)
    form.form.y.setValue(2)
    _run(form, qtbot)
    assert "bin(factor=2" in Fits.from_path(files[0]).history()[-1]
