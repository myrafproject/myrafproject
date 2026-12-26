"""Phase 7c: the header calculator form (``myraf hcalc`` in the GUI)."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.header import HeaderCalculatorForm, read_place  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.results import ResultWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib import _timing  # noqa: E402
from myraflib.config import Config, config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402

VALUES = ("jd", "hjd", "bjd", "airmass", "altitude")
HEADER = {"DATE-OBS": "2020-01-01T20:00:00", "DATE-END": "2020-01-01T20:02:00", "EXPTIME": 120.0, "OBJECT": "Horsehead",
          "RA": 85.25, "DEC": -2.45, "SITELAT": 36.8, "SITELONG": 30.3, "SITEELEV": 2500.0, "FILTER": "V"}


@pytest.fixture(autouse=True)
def _sites(monkeypatch: pytest.MonkeyPatch) -> None:
    """Astropy's list of sites is downloaded: use a short one."""
    monkeypatch.setattr(Config, "_astropy_sites", staticmethod(lambda: ["Keck Observatory", "TUG"]))


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """Two exposures an hour apart; the second has its exposure under EXPOSURE."""
    paths = [tmp_path / "a.fits", tmp_path / "b.fits"]
    second = dict(HEADER, **{"DATE-OBS": "2020-01-01T21:00:00", "DATE-END": "2020-01-01T21:02:00", "EXPOSURE": 120.0})
    del second["EXPTIME"]
    for path, cards in zip(paths, (HEADER, second), strict=True):
        fits.PrimaryHDU(np.ones((4, 5), dtype=np.int16), fits.Header(cards)).writeto(path)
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


@pytest.fixture
def form(window: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> HeaderCalculatorForm:
    """The open form; questions about changing files are noted in ``form.asked`` and answered yes."""
    window.tools["Header calculator"].trigger()
    (made,) = window.ui.mdi.findChildren(HeaderCalculatorForm)
    made.asked = []
    monkeypatch.setattr(made, "confirm", lambda text: (made.asked.append(text) or True, False))
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    return made


def _run(form: Any, qtbot: Any) -> ResultWindow | None:
    """Run the form; return the result window it opened, if any."""
    before = form.main.ui.mdi.subWindowList()
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.main.jobs.busy() and not form.busy(), timeout=10000)
    made = [sub.widget() for sub in form.main.ui.mdi.subWindowList() if sub not in before]
    assert len(made) < 2 and all(isinstance(widget, ResultWindow) for widget in made)
    return made[0] if made else None


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _listed(box: QtWidgets.QComboBox) -> list[str]:
    return [box.itemText(row) for row in range(box.count())]


def _numbers(results: ResultWindow | None) -> np.ndarray:
    """Return the table's values, one row per file."""
    assert results is not None
    return np.array([results.model.table[name] for name in results.model.names[1:]], dtype=float).T


def _expected(paths: list[Path], **options: Any) -> np.ndarray:
    values = [Fits.from_path(path).timing(**options) for path in paths]
    return np.array([[getattr(value, name) for name in VALUES] for value in values])


# ----- JD, HJD, BJD, airmass and altitude -----------------------------------------------------


def test_timing_in_place(form: Any, window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    expected = _expected(files)
    results = _run(form, qtbot)
    assert results is not None and results.title == "Header calculator · Group 1"
    assert results.model.names == ["image", "MY-JD", "MY-HJD", "MY-BJD", "MY-ARMSS", "altitude"]
    assert np.array_equal(_numbers(results), expected)
    assert len(form.asked) == 1 and "change 2 file(s) themselves" in form.asked[0]
    for path, row in zip(files, expected, strict=True):
        header = fits.getheader(path)
        assert [header[key] for key in ("MY-JD", "MY-HJD", "MY-BJD", "MY-ARMSS")] == pytest.approx(row[:4], abs=1e-9)
        assert header["OBJECT"] == "Horsehead" and "JD" not in header


def test_only_show_with_every_option(form: Any, window: MainWindow, qtbot: Any, files: list[Path],
                                     tmp_path: Path) -> None:
    before = [path.read_bytes() for path in files]
    ui = form.form
    form.ui.folder.setText(str(tmp_path / "unused"))
    ui.write.setChecked(False)
    assert not form.ui.outputRow.isEnabled() and not ui.irafKeys.isEnabled()
    assert np.array_equal(_numbers(_run(form, qtbot)), _expected(files))
    ui.westLongitude.setChecked(True)
    west = _numbers(_run(form, qtbot))
    assert np.array_equal(west, _expected(files, west_longitude=True)) and not np.allclose(west, _expected(files))
    ui.target.setEditText("05:41:00 +12:27:00")
    ui.location.setEditText("28.76, -17.88, 2396")
    ui.time.setEditText("date-end")
    ui.exposure.setEditText("600")
    ui.airmass.setCurrentIndex(3)
    ui.formula.setCurrentIndex(1)
    assert not ui.scale.isEnabled()
    options = {"target": "05:41:00 +12:27:00", "location": (28.76, -17.88, 2396), "time": "DATE-END",
               "exposure": 600, "airmass": "end"}
    assert np.array_equal(_numbers(_run(form, qtbot)), _expected(files, **options, scale=None))
    ui.formula.setCurrentIndex(0)
    ui.scale.setText("500")
    assert np.array_equal(_numbers(_run(form, qtbot)), _expected(files, **options, scale=500.0))
    assert form.asked == [] and [path.read_bytes() for path in files] == before  # nothing was written
    assert not (tmp_path / "unused").exists() and len(window.files.groups()) == 1


@pytest.mark.parametrize("text", ["", "mid", "MID", " Mid "])
def test_mid_is_the_middle_of_the_exposure(form: Any, qtbot: Any, files: list[Path], text: str) -> None:
    form.form.write.setChecked(False)
    form.form.time.setEditText(text)
    assert np.array_equal(_numbers(_run(form, qtbot)), _expected(files))


def test_a_missing_keyword_is_named_without_pythons_quotes(form: Any, window: MainWindow, qtbot: Any,
                                                           files: list[Path]) -> None:
    form.form.write.setChecked(False)
    form.form.time.setEditText("nope")
    assert _run(form, qtbot) is None
    assert _messages(window) == f"Header calculator failed: {files[0]}: the header has no 'NOPE' keyword"


def test_timing_to_a_folder_with_irafs_keywords(form: Any, window: MainWindow, qtbot: Any, files: list[Path],
                                                tmp_path: Path) -> None:
    before = [path.read_bytes() for path in files]
    form.form.irafKeys.setChecked(True)
    form.ui.folder.setText(str(tmp_path / "out"))
    results = _run(form, qtbot)
    assert results is not None and results.model.names == ["image", "JD", "HJD", "MY-BJD", "AIRMASS", "altitude"]
    header = fits.getheader(tmp_path / "out" / "b.fits")
    assert [header[key] for key in ("JD", "HJD", "MY-BJD", "AIRMASS")] == pytest.approx(_numbers(results)[1][:4])
    assert form.asked == [] and [path.read_bytes() for path in files] == before
    assert [window.files.name(group) for group in window.files.groups()] == ["Group 1", "Header calculator · out"]


@pytest.mark.parametrize("shift", [False, True])
def test_a_file_that_fails_leaves_every_file_unchanged(form: Any, window: MainWindow, qtbot: Any, files: list[Path],
                                                       shift: bool) -> None:
    fits.setval(files[1], "DATE-OBS", value="unknown")
    before = [path.read_bytes() for path in files]
    form.form.shift.setChecked(shift)
    form.form.amount.setText("1")
    assert _run(form, qtbot) is None and "Header calculator failed" in _messages(window)
    assert f"{files[1]}: " in _messages(window)
    assert [path.read_bytes() for path in files] == before


def test_the_values_are_calculated_once(form: Any, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    config.set("workers", 1)
    calculated: list[Any] = []
    timing = _timing.timing
    monkeypatch.setattr(_timing, "timing", lambda *args, **options: calculated.append(args) or timing(*args, **options))
    assert _run(form, qtbot) is not None and len(calculated) == 2


@pytest.mark.parametrize(("field", "text", "message"), [
    ("location", "36.8 30.3", "observatory: give latitude, longitude and height"),
    ("scale", "high", "scale height: 'high' is not a number"), ("scale", " ", "give the scale height")])
def test_timing_refuses(form: Any, window: MainWindow, qtbot: Any, field: str, text: str, message: str) -> None:
    widget = getattr(form.form, field)
    (widget.setEditText if field == "location" else widget.setText)(text)
    assert _run(form, qtbot) is None and message in _messages(window) and form.asked == []


def test_read_place() -> None:
    assert read_place("") is None and read_place("TUG") == "TUG"
    assert read_place("36.8, 30.3, 2500") == read_place("36.8 30.3 2500") == (36.8, 30.3, 2500.0)
    assert read_place("Palomar 48 inch") == "Palomar 48 inch"


# ----- moving a time ---------------------------------------------------------------------------


def test_shift(form: Any, window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    ui = form.form
    ui.write.setChecked(False)
    ui.shift.setChecked(True)
    assert ui.pages.currentWidget() is ui.shiftPage and form.ui.outputRow.isEnabled()  # moving a time always writes
    assert _run(form, qtbot) is None and "give the amount" in _messages(window)
    ui.amount.setText("half")
    assert _run(form, qtbot) is None and "amount: 'half' is not a number" in _messages(window) and form.asked == []
    ui.amount.setText("-30")
    ui.unit.setCurrentIndex(1)
    assert _run(form, qtbot) is None and len(form.asked) == 1
    assert "MY-DATE written to 2 image(s)" in _messages(window)
    assert [fits.getheader(path)["MY-DATE"] for path in files] == ["2020-01-01T19:30:00.000", "2020-01-01T20:30:00.000"]

    ui.shiftKey.setEditText("date-end")
    ui.outputKey.setText("date-end")
    ui.amount.setText("1")
    ui.unit.setCurrentIndex(4)
    form.ui.folder.setText(str(tmp_path / "out"))
    assert _run(form, qtbot) is None
    assert fits.getheader(tmp_path / "out" / "a.fits")["DATE-END"] == "2020-02-01T20:02:00.000"
    assert fits.getheader(files[0])["DATE-END"] == HEADER["DATE-END"]
    ui.amount.setText("1.5")
    form.ui.folder.setText(str(tmp_path / "other"))
    assert _run(form, qtbot) is None and "months must be a whole number" in _messages(window)


# ----- remembering -----------------------------------------------------------------------------


def test_options_are_kept(form: Any, window: MainWindow, qtbot: Any) -> None:
    ui = form.form
    ui.write.setChecked(False)
    ui.location.setEditText("28.76, -17.88, 2396")
    ui.time.setEditText("DATE-END")
    ui.airmass.setCurrentIndex(3)
    ui.scale.setText("500")
    ui.target.setEditText("RA")  # a keyword of the header, though not a useful one
    ui.exposure.setEditText("EXPTIME")
    assert window.store(form.values())
    ui.target.setEditText("05:41:00 +12:27:00")  # for these images only, as the seconds are
    ui.exposure.setEditText("600")
    ui.formula.setCurrentIndex(1)
    assert _run(form, qtbot) is not None
    window.ui.mdi.closeAllSubWindows()
    window.tools["Header calculator"].trigger()
    again = next(made for made in window.ui.mdi.findChildren(HeaderCalculatorForm) if made is not form)
    ui = again.form
    assert (ui.target.currentText(), ui.exposure.currentText()) == ("RA", "EXPTIME")
    assert (ui.location.currentText(), ui.time.currentText()) == ("28.76, -17.88, 2396", "DATE-END")
    assert (ui.airmass.currentIndex(), ui.formula.currentIndex()) == (3, 1) and not ui.scale.isEnabled()
    assert not ui.write.isChecked() and not ui.irafKeys.isEnabled() and not again.ui.outputRow.isEnabled()
    again.ui.defaultsButton.click()
    assert ui.target.currentText() == ui.location.currentText() == ui.exposure.currentText() == ""
    assert ui.write.isChecked() and again.ui.outputRow.isEnabled() and float(ui.scale.text()) == 750
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)


# ----- the lists -------------------------------------------------------------------------------


def test_lists_follow_the_tree(form: Any, window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    ui = form.form
    assert _listed(ui.time) == _listed(ui.shiftKey) == ["DATE-OBS", "DATE-END"]
    assert _listed(ui.exposure) == ["EXPTIME"] and ui.note.text() == ""
    assert "OBJECT" in _listed(ui.target) and "DATE-OBS" not in _listed(ui.target) and "RA" not in _listed(ui.target)
    assert all(box.currentText() == "" for box in (ui.time, ui.shiftKey, ui.exposure, ui.target, ui.location))
    ui.target.setEditText("M 42")
    window.files.tree.setCurrentItem(window.files.groups()[0].child(1))
    qtbot.waitUntil(lambda: _listed(ui.exposure) == ["EXPOSURE"], timeout=5000)
    assert ui.note.text() == "b.fits has no EXPTIME: its exposure counts as 0" and ui.target.currentText() == "M 42"
    ui.exposure.setCurrentIndex(0)
    assert ui.exposure.currentText() == "EXPOSURE" and ui.note.text() == ""
    ui.exposure.setEditText("30")
    assert ui.note.text() == ""


def test_observatories(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    config.add_observatory("Home", 40, 30, 1000)
    window.tools["Header calculator"].trigger()
    (form,) = window.ui.mdi.findChildren(HeaderCalculatorForm)
    assert "Home" in _listed(form.form.location)  # at once
    form.form.location.setEditText("Ho")  # typed while the list is read
    qtbot.waitUntil(lambda: _listed(form.form.location) == ["Home", "Keck Observatory", "TUG"], timeout=10000)
    assert form.form.location.currentText() == "Ho"
    form.form.location.setCurrentIndex(0)
    form.form.write.setChecked(False)
    assert np.array_equal(_numbers(_run(form, qtbot)), _expected(files, location=(40, 30, 1000)))


def test_closed_before_the_observatories_are_read(window: MainWindow, qtbot: Any) -> None:
    window.tools["Header calculator"].trigger()
    window.ui.mdi.activeSubWindow().close()
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    qtbot.wait(20)
    assert "failed" not in _messages(window)
