"""Phase 7f: the import form, which makes FITS files from pictures, a video or a cube."""

import threading
from pathlib import Path
from typing import Any, cast

import cv2
import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms import importing  # noqa: E402
from myrafgui.forms.importing import CUBE, PICTURES, VIDEO, ImportForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib import _readers  # noqa: E402
from myraflib.errors import Cancelled  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

TOOL = "Import pictures, video or cube"


@pytest.fixture
def pictures(tmp_path: Path) -> list[Path]:
    paths = [tmp_path / "pics" / f"{name}.png" for name in ("moon", "sun")]
    paths[0].parent.mkdir()
    for value, path in enumerate(paths, start=1):
        cv2.imwrite(str(path), np.full((6, 8, 3), 50 * value, np.uint8))
    return paths


@pytest.fixture
def video(tmp_path: Path) -> Path:
    """Three frames of 8 × 6 pixels, 10 per second."""
    path = tmp_path / "night.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (8, 6))
    for index in range(3):
        writer.write(np.full((6, 8, 3), 40 * (index + 1), np.uint8))
    writer.release()
    return path


@pytest.fixture
def cube(tmp_path: Path) -> Path:
    """A file with two cubes, in its extensions 1 and 2."""
    path = tmp_path / "stack.fits"
    first, second = np.zeros((4, 5, 6), np.float32), np.arange(2 * 5 * 6, dtype=np.int16).reshape(2, 5, 6)
    fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(first, name="SCI"), fits.ImageHDU(second, name="DQ")]).writeto(path)
    return path


@pytest.fixture
def form(qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> ImportForm:
    """The form in a window without files; a path typed is looked into at once."""
    monkeypatch.setattr(importing, "READ_DELAY", 0)
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    main.tools[TOOL].trigger()
    (made,) = main.ui.mdi.findChildren(ImportForm)
    return cast(ImportForm, made)


def _settle(form: ImportForm, qtbot: Any) -> None:
    """Wait until the form has looked into the file chosen, and no job runs."""
    qtbot.waitUntil(lambda: not form.timer.isActive() and not form.busy() and not form.main.jobs.busy(), timeout=10000)


def _choose(form: ImportForm, qtbot: Any, kind: int, path: Path) -> None:
    form.form.kind.setCurrentIndex(kind)
    form.lines[kind].setText(str(path))
    _settle(form, qtbot)


def _run(form: ImportForm, qtbot: Any) -> None:
    form.ui.runButton.click()
    _settle(form, qtbot)


def _messages(form: ImportForm) -> str:
    return " | ".join(toast.label.text() for toast in form.main.ui.mdi.findChildren(Toaster))


def _group(window: MainWindow) -> tuple[str, list[Path]]:
    """Return the name and the files of the tree's last group."""
    group = window.files.groups()[-1]
    return window.files.name(group), window.files.paths(group)


def test_pictures(form: ImportForm, qtbot: Any, pictures: list[Path], tmp_path: Path) -> None:
    assert not form.ui.runButton.isEnabled() and form.ui.summary.text() == "add the pictures"
    form.add([*pictures, pictures[0]])
    form.add(pictures[:1])
    assert form.pictures() == pictures and form.ui.summary.text() == "makes 2 FITS file(s)"
    _run(form, qtbot)
    assert "Import: choose a folder for the FITS files" in _messages(form) and not form.main.files.groups()
    form.ui.folder.setText(str(tmp_path / "out" / "fits"))  # made when it is not there
    _run(form, qtbot)
    made = [tmp_path / "out" / "fits" / name for name in ("moon.fits", "sun.fits")]
    assert _group(form.main) == ("Pictures · pics", made)
    assert "Import: wrote to fits: 2 image(s)" in _messages(form)
    assert Fits.from_path(made[1]).data().tolist() == np.full((6, 8), 100).tolist()
    assert Fits.from_path(made[0]).history()[0].startswith("from_image(path=")


def test_pictures_are_taken_off_the_list(form: ImportForm, qtbot: Any, pictures: list[Path]) -> None:
    form.add(pictures)
    assert not form.form.removeButton.isEnabled()
    form.form.pictures.item(0).setSelected(True)
    form.form.removeButton.click()
    assert form.pictures() == pictures[1:] and form.ui.summary.text() == "makes 1 FITS file(s)"
    form.form.pictures.setFocus()
    form.form.pictures.item(0).setSelected(True)
    form.remove()
    assert not form.pictures() and not form.ui.runButton.isEnabled()


def test_video(form: ImportForm, qtbot: Any, video: Path, tmp_path: Path) -> None:
    _choose(form, qtbot, VIDEO, video)
    assert form.form.videoNote.text() == "3 frames of 8 × 6, 10 per second"
    assert form.form.start.placeholderText().endswith("(when the file was last changed)")
    assert form.ui.summary.text() == "makes 3 FITS file(s), about 144 B"
    form.ui.folder.setText(str(tmp_path / "frames"))
    form.form.start.setText("yesterday")
    _run(form, qtbot)
    assert "is not a time" in _messages(form) and not (tmp_path / "frames").exists()
    form.form.start.setText("2459000.5")
    _run(form, qtbot)
    name, files = _group(form.main)
    assert name == "night.avi" and [path.name for path in files] == [f"night_0000{index}.fits" for index in range(3)]
    assert fits.getheader(files[1])["DATE-OBS"].startswith("2020-05-31T00:00:00.1")


def test_video_start_is_its_own_date_without_another(form: ImportForm, qtbot: Any, video: Path,
                                                     tmp_path: Path) -> None:
    _choose(form, qtbot, VIDEO, video)
    form.ui.folder.setText(str(tmp_path / "frames"))
    _run(form, qtbot)
    start = form.form.start.placeholderText().split(" ")[0]
    assert fits.getheader(tmp_path / "frames" / "night_00000.fits")["DATE-OBS"] == start


def test_video_that_does_not_state_its_frames(form: ImportForm, qtbot: Any, video: Path, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_readers, "video_info", lambda path: (0, None, 8, 6))
    _choose(form, qtbot, VIDEO, video)
    assert "no frame rate in the file" in form.form.videoNote.text()
    assert form.ui.summary.text() == "makes one FITS file for each frame"
    form.ui.folder.setText(str(tmp_path / "frames"))
    _run(form, qtbot)
    assert len(_group(form.main)[1]) == 3


def test_cube(form: ImportForm, qtbot: Any, cube: Path, tmp_path: Path) -> None:
    _choose(form, qtbot, CUBE, cube)
    names = [form.form.hdu.itemText(row) for row in range(form.form.hdu.count())]
    assert names == ["1 · SCI: 4 planes of 6 × 5", "2 · DQ: 2 planes of 6 × 5"]
    assert form.ui.summary.text() == "makes 4 FITS file(s), about 480 B"
    form.form.hdu.setCurrentIndex(1)
    assert form.ui.summary.text() == "makes 2 FITS file(s), about 120 B"
    form.ui.folder.setText(str(tmp_path / "planes"))
    _run(form, qtbot)
    name, files = _group(form.main)
    assert name == "stack.fits" and [path.name for path in files] == ["stack_00000.fits", "stack_00001.fits"]
    np.testing.assert_array_equal(Fits.from_path(files[1]).data(), np.arange(30, 60).reshape(5, 6))


def test_the_times_of_a_cube(form: ImportForm, qtbot: Any, cube: Path, tmp_path: Path) -> None:
    """The form shows what the header says, and what it lacks until it is given."""
    header = fits.Header({"DATE-OBS": "2026-12-01T20:00:00", "TFRAME": 0.5})
    fits.append(cube, np.zeros((3, 5, 6), np.int16), header)
    ui = form.form
    assert ui.cubeStep.placeholderText() == ui.cubeStart.placeholderText() == "as the cube says"
    _choose(form, qtbot, CUBE, cube)
    assert ui.cubeStep.placeholderText() == ui.cubeStart.placeholderText() == "not in the cube"
    assert ui.cubeNote.text().startswith("the cube does not say when its planes were taken")
    ui.cubeStep.setText("2")
    assert ui.cubeNote.text() == ""
    ui.cubeStep.clear()
    ui.hdu.setCurrentIndex(2)
    assert ui.cubeStep.placeholderText() == "0.5" and ui.cubeStart.placeholderText() == "2026-12-01T20:00:00.000"
    assert ui.cubeNote.text() == "0.5 s apart from 2026-12-01T20:00:00.000"
    form.ui.folder.setText(str(tmp_path / "planes"))
    ui.cubeStep.setText("fast")
    _run(form, qtbot)
    assert "Step: 'fast' is not a number" in _messages(form) and not (tmp_path / "planes").exists()
    ui.cubeStep.setText("2")
    ui.cubeStart.setText("2459000.5")
    _run(form, qtbot)
    dates = [fits.getheader(path)["DATE-OBS"] for path in _group(form.main)[1]]
    assert dates == [f"2020-05-31T00:00:0{second}.000" for second in (0, 2, 4)]


def test_files_are_replaced_only_after_asking(form: ImportForm, qtbot: Any, pictures: list[Path], tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "out"
    folder.mkdir()
    old = folder / "sun.fits"
    fits.PrimaryHDU(np.zeros((2, 2), np.uint8)).writeto(old)
    asked: list[str] = []
    answers = iter([False, True])

    def ask(question: str) -> bool:
        asked.append(question)
        return next(answers)

    monkeypatch.setattr(form, "ask", ask)
    form.add(pictures)
    form.ui.folder.setText(str(folder))
    _run(form, qtbot)
    assert asked == [f"1 of the files exist in {folder}. Replace them?"]
    assert list(folder.iterdir()) == [old] and fits.getdata(old).shape == (2, 2)
    changed: list[list[Path]] = []
    form.main.files_changed.connect(changed.append)
    _run(form, qtbot)
    assert len(asked) == 2 and fits.getdata(old).shape == (6, 8) and changed == [[old]]  # viewers read it again


def test_files_that_cannot_be_read(form: ImportForm, qtbot: Any, pictures: list[Path], tmp_path: Path) -> None:
    _choose(form, qtbot, VIDEO, pictures[0].parent / "missing.avi")
    assert not form.ui.runButton.isEnabled() and form.ui.summary.text() == "choose a video"
    junk = tmp_path / "junk.avi"
    junk.write_bytes(b"not a video")
    _choose(form, qtbot, VIDEO, junk)
    assert "cannot be read as a video" in _messages(form) and not form.ui.runButton.isEnabled()
    flat = tmp_path / "flat.fits"
    fits.PrimaryHDU(np.zeros((3, 3))).writeto(flat)
    _choose(form, qtbot, CUBE, flat)
    assert "Read flat.fits failed: it has no 3-D image" in _messages(form)
    assert not form.ui.runButton.isEnabled() and form.ui.summary.text() == "choose a FITS cube"


def test_another_path_forgets_what_was_found(form: ImportForm, qtbot: Any, video: Path, cube: Path) -> None:
    form.lines[VIDEO].setText(str(video))
    form.lines[CUBE].setText(str(cube))  # both are looked into, one after the other
    qtbot.waitUntil(lambda: set(form.found) == {VIDEO, CUBE}, timeout=10000)
    _settle(form, qtbot)
    form.form.kind.setCurrentIndex(VIDEO)
    assert form.ui.runButton.isEnabled()
    form.lines[VIDEO].setText(str(video) + "x")
    assert not form.ui.runButton.isEnabled() and not form.form.videoNote.text()
    form.form.kind.setCurrentIndex(CUBE)
    assert form.ui.runButton.isEnabled()


def test_dialogs(form: ImportForm, qtbot: Any, pictures: list[Path], video: Path, cube: Path,
                 monkeypatch: pytest.MonkeyPatch) -> None:
    dialog = QtWidgets.QFileDialog
    monkeypatch.setattr(dialog, "getOpenFileNames", lambda *args: ([str(path) for path in pictures], ""))
    form.form.addButton.click()
    assert form.kind() == PICTURES and form.pictures() == pictures
    for kind, path, button in ((VIDEO, video, form.form.videoButton), (CUBE, cube, form.form.cubeButton)):
        form.form.kind.setCurrentIndex(kind)
        monkeypatch.setattr(dialog, "getOpenFileName", lambda *args, path=path: (str(path), ""))
        button.click()
        assert form.lines[kind].text() == str(path)
        monkeypatch.setattr(dialog, "getOpenFileName", lambda *args: ("", ""))
        button.click()  # closed without choosing: nothing changes
        assert form.lines[kind].text() == str(path)
        _settle(form, qtbot)


def test_cancel_keeps_the_finished_files(form: ImportForm, qtbot: Any, pictures: list[Path], tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    def wait(paths: Any, progress: Any, cancel: threading.Event, **options: Any) -> FitsArray:
        cancel.wait(10)
        raise Cancelled("cancelled")

    monkeypatch.setattr(FitsArray, "from_images", wait)
    form.add(pictures)
    form.ui.folder.setText(str(tmp_path / "out"))
    form.ui.runButton.click()
    assert form.ui.summary.text() == "running…" and form.run() is None
    qtbot.waitUntil(lambda: form.main.jobs.current is not None, timeout=10000)
    form.main.jobs.cancel()
    _settle(form, qtbot)
    assert "Import: cancelled; the files already finished are kept" in _messages(form)


def test_the_tree_s_selection_does_not_matter(form: ImportForm, qtbot: Any, pictures: list[Path],
                                              cube: Path) -> None:
    form.add(pictures)
    dialog = form.main.import_files([cube])  # not an image: only its message
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    form.main.files.tree.clearSelection()
    QtCore.QCoreApplication.processEvents()
    assert form.ui.runButton.isEnabled() and form.ui.summary.text() == "makes 2 FITS file(s)"
