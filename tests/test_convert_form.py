"""The convert form (issue #180), and ADV files in the import form."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms import importing  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib import _readers, choices  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

KINDS = tuple(choices.FILE_KINDS)


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """An image alone, and a file with two."""
    folder = tmp_path / "night"
    folder.mkdir()
    pixels = np.arange(30 * 40, dtype=np.int16).reshape(30, 40)
    header = fits.Header({"DATE-OBS": "2026-12-09T21:30:00", "EXPTIME": 1.0})
    fits.PrimaryHDU(pixels, header).writeto(folder / "a.fits")
    fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(pixels + 1, header), fits.ImageHDU(pixels + 2, header)]
                 ).writeto(folder / "mosaic.fits")
    return [folder / "a.fits", folder / "mosaic.fits"]


@pytest.fixture
def window(qtbot: Any, files: list[Path]) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    dialog = main.import_files(files)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    main.files.tree.setCurrentItem(main.files.groups()[0])
    return main


def _form(window: MainWindow, qtbot: Any, kind: str, folder: str) -> Any:
    form: Any = window.open_tool("Convert")
    form.form.kind.setCurrentIndex(KINDS.index(kind))
    form.ui.folder.setText(folder)
    return form


def _run(form: Any, qtbot: Any) -> None:
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.busy() and not form.main.jobs.busy(), timeout=20000)


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _names(window: MainWindow) -> list[tuple[str, list[str]]]:
    return [(window.files.name(group), [path.name for path in window.files.paths(group)])
            for group in window.files.groups()]


@pytest.mark.parametrize("kind", ["cube", "mp4", "gif", "adv"])
def test_one_file_of_another_kind(window: MainWindow, qtbot: Any, files: list[Path], kind: str) -> None:
    """A name alone goes next to the images and gets its ending. The tree cannot show these files."""
    form = _form(window, qtbot, kind, "all")
    assert form.ui.folderLabel.text() == "Save as" and form.ui.summary.text().startswith("applies to all 3 image(s)")
    _run(form, qtbot)
    made = files[0].parent / f"all{choices.FILE_KINDS[kind]}"
    assert made.stat().st_size > 1000 and f"Convert: wrote {made.name}" in _messages(window)
    assert len(_names(window)) == 1


def test_one_fits_file(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    _run(_form(window, qtbot, "multi", "all"), qtbot)
    made = FitsArray.from_paths([files[0].parent / "all.fits"])
    assert [int(image.data()[0, 0]) for image in made] == [0, 1, 2]
    assert _names(window)[1:] == [("Convert · all.fits", ["all.fits[1]", "all.fits[2]", "all.fits[3]"])]


def test_single_files(window: MainWindow, qtbot: Any, files: list[Path], monkeypatch: pytest.MonkeyPatch) -> None:
    form = _form(window, qtbot, "single", "")
    assert form.ui.folderLabel.text() == "Save to"
    _run(form, qtbot)
    assert "choose a folder for the new files" in _messages(window)
    folder = files[0].parent.parent / "singles"
    form.ui.folder.setText(str(folder))
    _run(form, qtbot)
    names = ["a.fits", "mosaic_1.fits", "mosaic_2.fits"]
    assert sorted(path.name for path in folder.iterdir()) == names
    assert _names(window)[1:] == [("Convert · singles", names)]
    asked = []
    monkeypatch.setattr(form, "ask", lambda question: asked.append(question) or False)
    fits.setval(folder / "mosaic_2.fits", "OBJECT", value="old")
    window.files.tree.setCurrentItem(window.files.groups()[0])
    _run(form, qtbot)
    assert asked and asked[0].startswith("3 of the files exist")
    assert fits.getval(folder / "mosaic_2.fits", "OBJECT") == "old"


def test_another_kind_while_it_runs(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _form(window, qtbot, "single", str(files[0].parent.parent / "singles"))
    form.ui.runButton.click()
    form.form.kind.setCurrentIndex(KINDS.index("cube"))
    qtbot.waitUntil(lambda: not form.busy() and not window.jobs.busy(), timeout=20000)
    assert "Convert: wrote to singles: 3 image(s)" in _messages(window)


def test_single_files_beside_the_mosaic(window: MainWindow, qtbot: Any, files: list[Path],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """They have other names, so they may go where the mosaic is, also in place of those of the last time."""
    form = _form(window, qtbot, "single", str(files[0].parent))
    monkeypatch.setattr(form, "ask", lambda question: True)
    before = files[1].read_bytes()
    for _ in range(2):
        _run(form, qtbot)
    assert "Error" not in _messages(window) and files[1].read_bytes() == before
    assert (files[0].parent / "mosaic_2.fits").is_file()


def test_grey_levels_and_speed(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _form(window, qtbot, "gif", "ramp")
    assert form.form.fps.isEnabled() and form.form.low.isEnabled()
    form.form.fps.setValue(4)
    form.form.low.setText("0")
    _run(form, qtbot)
    assert "give the value of white" in _messages(window)
    form.form.high.setText("-1")
    _run(form, qtbot)
    assert "black must be below white" in _messages(window) and not (files[0].parent / "ramp.gif").exists()
    form.form.high.setText("2000")
    _run(form, qtbot)
    from PIL import Image

    with Image.open(files[0].parent / "ramp.gif") as picture:
        assert picture.info["duration"] == 250
        got = np.asarray(picture.convert("L"))[::-1]
    np.testing.assert_array_equal(got, np.round(np.arange(1200).reshape(30, 40) * 255 / 2000))
    form.form.kind.setCurrentIndex(KINDS.index("cube"))
    assert not form.form.fps.isEnabled() and not form.form.high.isEnabled()


@pytest.mark.parametrize(("kind", "name", "message"), [
    ("multi", "mosaic", "mosaic.fits is one of the files chosen"), ("mp4", "a.gif", "ends in .mp4"),
    ("cube", "", "give the file to write"), ("cube", ".", "is a folder")])
def test_refused(window: MainWindow, qtbot: Any, files: list[Path], kind: str, name: str, message: str) -> None:
    before = {path: path.read_bytes() for path in files}
    _run(_form(window, qtbot, kind, str(files[0].parent) if name == "." else name), qtbot)
    assert message in _messages(window)
    assert {path: path.read_bytes() for path in files[0].parent.iterdir()} == before


def test_replacing_a_file(window: MainWindow, qtbot: Any, files: list[Path], monkeypatch: pytest.MonkeyPatch) -> None:
    form, answers = _form(window, qtbot, "cube", "all"), [False, True]
    monkeypatch.setattr(form, "ask", lambda question: answers.pop(0))
    target = files[0].parent / "all.fits"
    target.write_text("old")
    _run(form, qtbot)
    assert target.read_text() == "old"
    _run(form, qtbot)
    assert _readers.cubes(target)[0].planes == 3 and not answers


def test_a_replaced_file_is_shown_again(window: MainWindow, qtbot: Any, files: list[Path],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """The images are in the list from the first time, with the numbers of the old pixels."""
    form = _form(window, qtbot, "multi", "all")
    monkeypatch.setattr(form, "ask", lambda question: True)
    _run(form, qtbot)
    row = window.files.groups()[1].child(0)
    assert row is not None
    before = window.files.stats(row)
    fits.setval(files[0], "EXPTIME", value=1.0)
    with fits.open(files[0], mode="update") as hdul:
        hdul[0].data += 100
    window.files.tree.setCurrentItem(window.files.groups()[0])
    _run(form, qtbot)
    after = window.files.stats(row)
    assert after.keys() == before.keys() and after != before


def test_browse_offers_files_of_the_kind(window: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    offered = []

    def choose(parent: Any, title: str, start: str, kinds: str, **options: Any) -> tuple[str, str]:
        offered.append(kinds.split(" (")[0])
        return "/night/all", ""

    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", choose)
    for kind in KINDS[1:]:
        form = _form(window, qtbot, kind, "")
        form.ui.browseButton.click()
        assert Path(form.ui.folder.text()) == Path("/night/all")
    assert dict(zip(KINDS[1:], offered, strict=True)) == {
        "multi": "FITS files", "cube": "FITS files", "mp4": "Videos", "gif": "GIF pictures", "adv": "ADV files"}


def test_a_name_with_points(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    _run(_form(window, qtbot, "adv", "night 2026.12.09"), qtbot)
    assert (files[0].parent / "night 2026.12.09.adv").is_file()
    assert "wrote night 2026.12.09.adv" in _messages(window)


def test_the_kind_is_remembered(window: MainWindow, qtbot: Any) -> None:
    _run(_form(window, qtbot, "adv", "all"), qtbot)
    window.ui.mdi.closeAllSubWindows()
    qtbot.waitUntil(lambda: not window.ui.mdi.subWindowList(), timeout=5000)
    form: Any = window.open_tool("Convert")
    assert form.kind == "adv" and form.ui.folderLabel.text() == "Save as" and not form.form.fps.isEnabled()


# ----- ADV in the import form -------------------------------------------------------------------------


@pytest.fixture
def importer(window: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(importing, "READ_DELAY", 0)
    form: Any = window.open_tool("Import pictures, video or cube")
    form.form.kind.setCurrentIndex(importing.VIDEO)
    return form


def _choose(form: Any, qtbot: Any, path: Path) -> None:
    form.form.video.setText(str(path))
    qtbot.waitUntil(lambda: not form.timer.isActive() and not form.busy() and not form.main.jobs.busy(), timeout=10000)


def test_import_adv(importer: Any, qtbot: Any, tmp_path: Path) -> None:
    header = {"DATE-OBS": "2026-12-09T21:30:00", "EXPTIME": 0.5}
    pixels = [np.full((6, 8), 50 * number, np.uint8) for number in range(3)]
    images = FitsArray([Fits.from_data_header(plane, fits.Header(header)) for plane in pixels])
    path = images.save(tmp_path / "star.adv", save_as="adv")
    _choose(importer, qtbot, path)
    ui = importer.form
    assert ui.videoNote.text() == "3 frames of 8 × 6; the file has the time of each"
    assert ui.start.placeholderText() == "2026-12-09T21:30:00.000" and not ui.start.isEnabled()
    assert not ui.calibration.isEnabled() and importer.ui.summary.text() == "makes 3 FITS file(s), about 144 B"
    importer.ui.folder.setText(str(tmp_path / "frames"))
    _run(importer, qtbot)
    made = sorted((tmp_path / "frames").iterdir())
    assert [file.name for file in made] == [f"star_0000{number}.fits" for number in range(3)]
    assert Fits.from_path(made[2]).pure_header()["EXPTIME"] == 0.5 and Fits.from_path(made[2]).data().max() == 100


def test_import_calibration_frames(importer: Any, qtbot: Any, tmp_path: Path) -> None:
    from test_adv import RAW, _raw, _write

    _choose(importer, qtbot, _write(tmp_path / "both.adv", RAW, [_raw(0)], [_raw(7), _raw(8)]))
    ui = importer.form
    assert ui.videoNote.text() == "1 frames of 6 × 4, and 2 for the calibration; the file has the time of each"
    assert ui.calibration.isEnabled() and importer.ui.summary.text() == "makes 1 FITS file(s), about 48 B"
    ui.calibration.setChecked(True)
    assert importer.ui.summary.text() == "makes 2 FITS file(s), about 96 B"
    importer.ui.folder.setText(str(tmp_path / "frames"))
    _run(importer, qtbot)
    assert [int(Fits.from_path(path).data()[0, 0]) for path in sorted((tmp_path / "frames").iterdir())] == [7, 8]
    (tmp_path / "bad.adv").write_bytes(b"FSTF\x01")
    _choose(importer, qtbot, tmp_path / "bad.adv")
    assert "version 1 (AAV)" in _messages(importer.main)
    assert not ui.calibration.isEnabled() and not ui.calibration.isChecked() and ui.start.isEnabled()
