"""Phase 7d: the forms that need a second image, Arithmetic and Align, and the fields to choose one."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.align import AlignForm  # noqa: E402
from myrafgui.forms.arithmetic import SIGNS, ArithmeticForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.config import config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402
from myraflib.choices import OPERATORS  # noqa: E402


def _write(path: Path, value: float) -> Path:
    path.parent.mkdir(exist_ok=True)
    fits.PrimaryHDU(np.full((20, 30), value, dtype=np.float32)).writeto(path)
    return path


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    return [_write(tmp_path / name, value) for name, value in (("a.fits", 10), ("b.fits", 20), ("c.fits", 40))]


def _import(window: MainWindow, qtbot: Any, paths: list[Path]) -> None:
    dialog = window.import_files(paths)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    window.files.tree.setCurrentItem(window.files.groups()[0])


@pytest.fixture
def window(qtbot: Any, files: list[Path]) -> MainWindow:
    """The window with the three files, their group selected."""
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    _import(main, qtbot, files)
    return main


def _open(window: MainWindow, name: str, kind: Any) -> Any:
    window.tools[name].trigger()
    (form,) = window.ui.mdi.findChildren(kind)
    form.confirmed = True
    return form


def _run(form: Any, qtbot: Any) -> None:
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.main.jobs.busy() and not form.busy(), timeout=20000)


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _values(paths: list[Path]) -> list[float]:
    return [float(Fits.from_path(path).data()[5, 5]) for path in paths]


def _entries(box: QtWidgets.QComboBox) -> list[str]:
    return [box.itemText(row) for row in range(box.count())]


# ----- Arithmetic --------------------------------------------------------------------------------


def test_signs_stand_for_the_operators() -> None:
    assert len(SIGNS) == len(OPERATORS) and tuple(OPERATORS) == ("+", "-", "*", "/", "**")


def test_a_number(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    assert form.form.formula.text() == "each image + 0"
    form.form.number.setText("ten")
    _run(form, qtbot)
    assert "Arithmetic: number: 'ten' is not a number" in _messages(window)
    form.form.number.setText("100")
    form.form.operation.setCurrentIndex(1)
    form.form.reverse.setChecked(True)
    assert form.form.formula.text() == "100 − each image"
    _run(form, qtbot)
    assert _values(files) == [90, 80, 60] and "Arithmetic: changed 3 image(s)" in _messages(window)
    assert config.get("operations.arithmetic.operation") == 1
    assert config.get("operations.arithmetic.default_value") == 100


def test_the_fields_are_kept(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    config.set("operations.arithmetic.operation", 9)  # from another version: no such entry
    form = _open(window, "Arithmetic", ArithmeticForm)
    assert form.form.operation.currentIndex() == 0
    form.form.number.setText("half")  # not in use, so it does not stop the run
    form.form.useImage.setChecked(True)
    form.image.set_path(files[0])
    _run(form, qtbot)
    assert _values(files) == [20, 30, 50]
    assert config.get("operations.arithmetic.default_value") == 0


@pytest.mark.parametrize("index", range(5))
def test_every_operator_as_the_library(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path,
                                       index: int) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    form.form.operation.setCurrentIndex(index)
    form.form.number.setText("2.5")
    form.ui.folder.setText(str(tmp_path / "out"))
    _run(form, qtbot)
    expected = FitsArray.from_paths(files).imarith(2.5, OPERATORS[index], save_to=tmp_path / "expected")
    made = [tmp_path / "out" / path.name for path in files]
    assert _values(made) == [float(image.data()[5, 5]) for image in expected]
    assert _values(files) == [10, 20, 40]


def test_one_image_that_is_among_the_files(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    form.form.useImage.setChecked(True)
    _run(form, qtbot)
    assert "Arithmetic: choose the other image" in _messages(window)
    form.form.operation.setCurrentIndex(1)
    form.image.ui.image.setCurrentText("a.fits · Group 1")
    assert form.form.formula.text() == "each image − a.fits · Group 1"
    _run(form, qtbot)
    assert _values(files) == [0, 10, 30]


def test_a_power_takes_a_number_only(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    form.form.operation.setCurrentIndex(4)
    form.form.useImage.setChecked(True)
    form.image.set_path(files[0])
    _run(form, qtbot)
    assert "'**' supports only an image raised to a plain number" in _messages(window)
    assert _values(files) == [10, 20, 40]


def test_a_group_image_by_image(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    others = [_write(tmp_path / "other" / f"{name}.fits", value) for name, value in (("x", 1), ("y", 2), ("z", 3))]
    form = _open(window, "Arithmetic", ArithmeticForm)
    _import(window, qtbot, others)
    form.form.useGroup.setChecked(True)
    qtbot.waitUntil(lambda: form.form.group.count() == 2)
    form.form.group.setCurrentIndex(1)
    assert form.form.formula.text() == "each image + its partner in Group 2"
    _run(form, qtbot)
    assert _values(files) == [11, 22, 43] and _values(others) == [1, 2, 3]
    window.files.tree.setCurrentItem(window.files.groups()[0].child(0))  # one file, three partners
    _run(form, qtbot)
    assert "has 3 items, expected 1" in _messages(window) and _values(files) == [11, 22, 43]


# ----- choosing ----------------------------------------------------------------------------------


def test_the_choice_follows_the_tree(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    box, groups = form.image.ui.image, form.form.group
    assert _entries(box) == ["a.fits · Group 1", "b.fits · Group 1", "c.fits · Group 1"] and box.currentText() == ""
    form.image.set_path(files[1])
    assert box.currentText() == "b.fits · Group 1" and form.image.path() == files[1]
    window.files.groups()[0].setText(0, "Night 1")
    qtbot.waitUntil(lambda: box.currentText() == "b.fits · Night 1")
    assert _entries(groups) == ["Night 1"] and form.image.path() == files[1]
    _import(window, qtbot, [_write(tmp_path / "other" / "b.fits", 5)])
    qtbot.waitUntil(lambda: groups.count() == 2)
    assert box.currentText() == "b.fits · Night 1" and groups.currentText() == "Night 1"
    window.files.tree.setCurrentItem(window.files.groups()[0])
    window.files.remove()
    qtbot.waitUntil(lambda: groups.count() == 1)
    assert form.image.path() == files[1] and box.currentText() == str(files[1])  # still chosen, by its path
    box.setEditText("nothing.fits")
    with pytest.raises(ValueError, match=r"no file nothing\.fits"):
        form.image.path()


def test_two_files_of_one_name_in_a_group(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    twin = _write(tmp_path / "other" / "a.fits", 5)
    _import(window, qtbot, [twin])
    window.files.merge(window.files.groups())
    qtbot.waitUntil(lambda: form.image.ui.image.count() == 4 and form.form.group.count() == 1)
    assert _entries(form.image.ui.image)[-1] == str(twin)
    form.image.set_path(twin)
    assert form.image.path() == twin


def test_browse(window: MainWindow, qtbot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    form = _open(window, "Align", AlignForm)
    chosen = _write(tmp_path / "other" / "far.fits", 1)
    answers = [("", ""), (str(chosen), "")]
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *args: answers.pop(0))
    form.reference.ui.browseButton.click()
    assert form.reference.path() is None
    form.reference.ui.browseButton.click()
    assert form.reference.path() == chosen


def test_no_group(qtbot: Any) -> None:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    form = _open(main, "Arithmetic", ArithmeticForm)
    form.form.useGroup.setChecked(True)
    assert form.form.formula.text() == "each image + its partner in ?"
    with pytest.raises(ValueError, match="choose a group with images"):
        form.group.paths()


# ----- Align -------------------------------------------------------------------------------------


@pytest.fixture
def stars(tmp_path: Path) -> list[Path]:
    """Three images of one star field, each shifted by whole pixels."""
    rng = np.random.default_rng(4)
    rows, columns = np.indices((200, 220), dtype=float)
    field = rng.normal(100, 2, (200, 220))
    for x, y, peak in zip(rng.uniform(25, 195, 25), rng.uniform(25, 175, 25), rng.uniform(500, 5000, 25), strict=True):
        field += peak * np.exp(-((columns - x) ** 2 + (rows - y) ** 2) / (2 * 1.8 ** 2))
    paths = []
    for name, (dx, dy) in (("s1", (0, 0)), ("s2", (4, -3)), ("s3", (-5, 6))):
        paths.append(tmp_path / f"{name}.fits")
        fits.PrimaryHDU(np.roll(field, (dy, dx), axis=(0, 1)).astype(np.float32)).writeto(paths[-1])
    return paths


@pytest.fixture
def star_window(qtbot: Any, stars: list[Path]) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    _import(main, qtbot, stars)
    return main


def _off(path: Path, reference: Any) -> float:
    """Return the median difference between an image and the reference, away from the edges."""
    return float(np.median(np.abs(Fits.from_path(path).data() - reference)[20:-20, 20:-20]))


def test_align_onto_the_first(star_window: MainWindow, qtbot: Any, stars: list[Path]) -> None:
    form = _open(star_window, "Align", AlignForm)
    reference = Fits.from_path(stars[0]).data()
    assert _off(stars[1], reference) > 1.5
    _run(form, qtbot)
    assert "Align: changed 3 image(s)" in _messages(star_window)
    assert max(_off(path, reference) for path in stars) < 1.0
    assert "align(reference=" in Fits.from_path(stars[1]).history()[-1]


def test_align_with_options_to_a_folder(star_window: MainWindow, qtbot: Any, stars: list[Path],
                                        tmp_path: Path) -> None:
    form = _open(star_window, "Align", AlignForm)
    form.reference.set_path(stars[2])
    form.resampling.ui.interpolant.setCurrentText("spline3")
    form.resampling.ui.boundary.setCurrentText("constant")
    form.resampling.ui.constant.setText("-1")
    form.ui.folder.setText(str(tmp_path / "out"))
    before = [path.read_bytes() for path in stars]
    _run(form, qtbot)
    expected = FitsArray.from_paths(stars).align(Fits.from_path(stars[2]), "stars", "spline3", "constant", -1.0,
                                                 save_to=tmp_path / "expected")
    for path, image in zip(stars, expected, strict=True):
        assert np.array_equal(Fits.from_path(tmp_path / "out" / path.name).data(), image.data())
    assert [path.read_bytes() for path in stars] == before


def test_align_refusals(star_window: MainWindow, qtbot: Any, stars: list[Path]) -> None:
    form = _open(star_window, "Align", AlignForm)
    form.form.method.setCurrentText("WCS")
    before = [path.read_bytes() for path in stars]
    _run(form, qtbot)
    assert "plate" in _messages(star_window).lower() or "wcs" in _messages(star_window).lower()
    star_window.files.tree.setCurrentItem(star_window.files.groups()[0].child(1))
    _run(form, qtbot)
    assert "Align: choose the reference: one file cannot be aligned onto itself" in _messages(star_window)
    assert [path.read_bytes() for path in stars] == before
    form.form.method.setCurrentText("stars")
    form.reference.set_path(stars[0])
    reference = Fits.from_path(stars[0]).data()
    _run(form, qtbot)
    assert _off(stars[1], reference) < 1.0 and _off(stars[2], reference) > 1.5  # only the file selected
