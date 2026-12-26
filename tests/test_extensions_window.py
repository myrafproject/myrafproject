"""Files with several images in the window (issue #177): one row for each, and what the tools do with them."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app, references  # noqa: E402
from myrafgui.choosing import ImageBox  # noqa: E402
from myrafgui.forms.arithmetic import ArithmeticForm  # noqa: E402
from myrafgui.forms.calibration import CCDProcForm, CombineForm  # noqa: E402
from myrafgui.forms.detection import BACKGROUND, DetectionForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

SHAPE = (20, 30)


def _write(path: Path, *values: float) -> Path:
    primary = fits.PrimaryHDU()
    primary.header["OBJECT"] = "M42"
    chips = [fits.ImageHDU(np.full(SHAPE, value, np.float32), fits.Header({"EXTNAME": f"im{number}", "INHERIT": True}))
             for number, value in enumerate(values, start=1)]
    path.parent.mkdir(exist_ok=True)
    fits.HDUList([primary, *chips]).writeto(path)
    return path


@pytest.fixture
def mosaic(tmp_path: Path) -> Path:
    return _write(tmp_path / "mosaic.fits", 10, 20, 30)


@pytest.fixture
def plain(tmp_path: Path) -> Path:
    fits.PrimaryHDU(np.full(SHAPE, 5, np.float32)).writeto(tmp_path / "plain.fits")
    return tmp_path / "plain.fits"


@pytest.fixture
def window(qtbot: Any, mosaic: Path, plain: Path) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    dialog = main.import_files([mosaic, plain])
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    main.files.tree.setCurrentItem(main.files.groups()[0])
    return main


def _select(window: MainWindow, *rows: int) -> None:
    group = window.files.groups()[0]
    window.files.tree.clearSelection()
    for row in rows:
        group.child(row).setSelected(True)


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


def _names(window: MainWindow, group: int) -> list[str]:
    item = window.files.groups()[group]
    return [item.child(row).text(0) for row in range(item.childCount())]


def _values(path: Path) -> list[float]:
    with fits.open(path, memmap=False) as hdul:
        return [float(item.data[5, 5]) for item in hdul if item.data is not None]


def test_one_row_for_each_image(window: MainWindow, mosaic: Path, plain: Path) -> None:
    (group,) = window.files.groups()
    assert group.text(0) == "Group 1 (4)"
    assert _names(window, 0) == ["mosaic.fits[1]  im1", "mosaic.fits[2]  im2", "mosaic.fits[3]  im3", "plain.fits"]
    assert window.files.paths(group) == [Path(f"{mosaic}[{hdu}]") for hdu in (1, 2, 3)] + [plain]
    assert [window.files.stats(group.child(row))["mean"] for row in range(4)] == [10, 20, 30, 5]
    made = window.files.group_by(group, "EXTNAME")
    assert [item.text(0) for item in made] == [
        "Group 1 · im1 (1)", "Group 1 · im2 (1)", "Group 1 · im3 (1)", "Group 1 · no EXTNAME (1)"]
    assert _names(window, 1) == ["mosaic.fits[2]  im2"]  # the row keeps the extension's name


def test_an_image_is_shown_and_compared(window: MainWindow, mosaic: Path) -> None:
    second, third = (Path(f"{mosaic}[{hdu}]") for hdu in (2, 3))
    viewer = window.display([second, third], "two")
    assert viewer.frame is not None and viewer.frame.data[0, 0] == 20 and viewer.ui.fileValue.text() == "mosaic.fits[2]"
    _select(window, 0, 2)
    assert window.files.compare() is not None


def test_a_tool_changes_the_images_chosen(window: MainWindow, qtbot: Any, mosaic: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    asked: list[str] = []
    monkeypatch.setattr(form, "confirm", lambda text: (asked.append(text), (True, False))[1])
    form.confirmed = False
    _select(window, 1, 2)
    qtbot.waitUntil(lambda: form.ui.summary.text() == "applies to 2 image(s)")
    form.form.number.setText("100")
    viewer = window.display([Path(f"{mosaic}[2]")], "one")
    _run(form, qtbot)
    assert _values(mosaic) == [10, 120, 130] and "change 1 file(s) themselves" in asked[0]
    assert "Arithmetic: changed 2 image(s)" in _messages(window)
    qtbot.waitUntil(lambda: viewer.frame is not None and viewer.frame.data[0, 0] == 120)
    group = window.files.groups()[0]
    qtbot.waitUntil(lambda: window.files.stats(group.child(2))["mean"] == 130, timeout=10000)
    assert window.files.stats(group.child(0))["mean"] == 10


def test_copies_are_listed_and_replaced(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    window.files.tree.setCurrentItem(window.files.groups()[0])
    form.form.number.setText("1")
    form.ui.folder.setText(str(tmp_path / "out"))
    _run(form, qtbot)
    qtbot.waitUntil(lambda: len(window.files.groups()) == 2, timeout=10000)
    assert _values(tmp_path / "out" / "mosaic.fits") == [11, 21, 31]
    assert _names(window, 1) == _names(window, 0) and "wrote to out: 4 image(s)" in _messages(window)
    asked: list[str] = []
    form.ask = lambda text: not asked.append(text)
    form.form.number.setText("2")
    window.files.tree.clearSelection()
    window.files.tree.setCurrentItem(window.files.groups()[0])
    _run(form, qtbot)
    qtbot.waitUntil(lambda: len(window.files.groups()) == 3, timeout=10000)
    assert asked == [f"2 of the files exist in {tmp_path / 'out'}. Replace them?"]
    assert _values(tmp_path / "out" / "mosaic.fits") == [12, 22, 32]
    old = window.files.groups()[1]  # the rows of the files that were replaced
    qtbot.waitUntil(lambda: window.files.stats(old.child(1))["mean"] == 22, timeout=10000)


def test_a_copy_does_not_replace_its_own_file(window: MainWindow, qtbot: Any, mosaic: Path) -> None:
    form = _open(window, "Arithmetic", ArithmeticForm)
    _select(window, 0)
    form.form.number.setText("1")
    form.ui.folder.setText(str(mosaic.parent))
    form.ask = lambda text: True
    _run(form, qtbot)
    assert "a copy would replace the file itself" in _messages(window) and _values(mosaic) == [10, 20, 30]


def test_fields_for_one_image(window: MainWindow, qtbot: Any, mosaic: Path, plain: Path, tmp_path: Path,
                              monkeypatch: pytest.MonkeyPatch) -> None:
    form = _open(window, "CCDProc", CCDProcForm)
    box = form.findChildren(ImageBox)[0]
    second = Path(f"{mosaic}[2]")
    box.set_path(second)
    assert box.ui.image.currentText() == "mosaic.fits[2] · Group 1" and box.path() == second
    other = _write(tmp_path / "other" / "two.fits", 1, 2)
    asked: list[list[str]] = []

    def choose(parent: Any, title: str, label: str, names: list[str], **options: Any) -> tuple[str, bool]:
        assert label == "two.fits has 2 images:"
        asked.append(names)
        return names[1], len(asked) > 1

    monkeypatch.setattr(QtWidgets.QInputDialog, "getItem", choose)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *args: (str(other), ""))
    box.browse()
    assert box.path() == second  # Cancel
    box.browse()
    assert asked[1] == ["two.fits[1]", "two.fits[2]"] and box.path() == Path(f"{other}[2]")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *args: (str(plain), ""))
    box.browse()
    assert box.path() == plain and len(asked) == 2
    box.set_path(tmp_path / "no.fits[1]")
    with pytest.raises(ValueError, match="no file"):
        box.path()


def test_a_combined_image_does_not_replace_one_of_the_files(window: MainWindow, qtbot: Any, mosaic: Path) -> None:
    form = _open(window, "Combine", CombineForm)
    _select(window, 0, 1)
    form.ui.folder.setText(str(mosaic))
    _run(form, qtbot)
    assert "mosaic.fits is one of the files combined" in _messages(window)
    form.ui.folder.setText("mean.fits")
    _run(form, qtbot)
    assert float(Fits.from_path(mosaic.parent / "mean.fits").data()[0, 0]) == 15


def test_marks_of_a_table_are_on_their_image(window: MainWindow, qtbot: Any, mosaic: Path) -> None:
    result = window.show_table(FitsArray.from_paths([f"{mosaic}[2]"]).value([3], [4]), "values")
    assert result.marks is not None and result.marks.files() == [Path(f"{mosaic}[2]")]


def test_maps_of_the_background(window: MainWindow, qtbot: Any, mosaic: Path, tmp_path: Path) -> None:
    form = _open(window, "Detection", DetectionForm)
    form.form.find.setCurrentIndex(BACKGROUND)
    _select(window, 0, 1)
    form.ui.folder.setText(str(mosaic.parent))
    _run(form, qtbot)
    assert "the maps would replace the images themselves" in _messages(window) and _values(mosaic) == [10, 20, 30]


def test_references(mosaic: Path, plain: Path, tmp_path: Path) -> None:
    images = [Path(f"{mosaic}[{hdu}]") for hdu in (1, 2, 3)]
    assert references.in_file(mosaic) == images and references.in_file(plain) == [plain]
    assert references.in_file(images[1]) == [images[1]]
    assert references.files_of([*images, plain]) == [mosaic, plain]
    assert references.in_files([mosaic], [plain, *images]) == [mosaic, *images]
    link = tmp_path / "link.fits"
    try:
        link.symlink_to(mosaic)
    except OSError:
        pytest.skip("no links here")
    assert references.in_file(link)[1] == Path(f"{link}[2]") and references.files_of([Path(f"{link}[2]")]) == [mosaic]
