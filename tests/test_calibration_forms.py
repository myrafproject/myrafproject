"""Phase 7d: the calibration forms CCDProc, Combine and Cosmic clean, and their options in the settings."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.calibration import (  # noqa: E402
    CLIPPINGS, KINDS, METHODS, SETTINGS, CCDProcForm, CombineForm, CosmicCleanForm,
)
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib import choices  # noqa: E402
from myraflib.choices import COMBINE_METHODS, COMBINE_PRESETS, MINREPLACE, REJECTIONS, SCALINGS  # noqa: E402
from myraflib.config import DEFAULT_SETTINGS, config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

SHAPE = (40, 50)


def _write(path: Path, level: float, seed: int, **keys: Any) -> Path:
    path.parent.mkdir(exist_ok=True)
    data = np.random.default_rng(seed).normal(level, 3, SHAPE).astype(np.float32)
    fits.PrimaryHDU(data, fits.Header(keys)).writeto(path)
    return path


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """Five images, each with a cosmic ray."""
    paths = []
    for i in range(5):
        path = _write(tmp_path / f"s{i}.fits", 1000 + 50 * i, i, EXPTIME=30.0 + i)
        with fits.open(path, mode="update") as hdus:
            hdus[0].data[20, 10 + i] = 9000
        paths.append(path)
    return paths


@pytest.fixture
def masters(tmp_path: Path) -> dict[str, Path]:
    folder = tmp_path / "masters"
    return {"zero": _write(folder / "zero.fits", 100, 11), "dark": _write(folder / "dark.fits", 20, 12, EXPTIME=60.0),
            "flat": _write(folder / "flat.fits", 5000, 13)}


@pytest.fixture
def window(qtbot: Any, files: list[Path]) -> MainWindow:
    """The window with the five images, their group selected."""
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    dialog = main.import_files(files)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    main.files.tree.setCurrentItem(main.files.groups()[0])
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


def _same(found: list[Path], expected: Any) -> bool:
    return all(np.array_equal(Fits.from_path(path).data(), image.data(), equal_nan=True)
               for path, image in zip(found, expected, strict=True))


# ----- CCDProc -----------------------------------------------------------------------------------


def test_ccdproc_in_place(window: MainWindow, qtbot: Any, files: list[Path], masters: dict[str, Path],
                          tmp_path: Path) -> None:
    form = _open(window, "CCDProc", CCDProcForm)
    assert form.form.exposure.currentText() == "auto" and not form.form.exposure.isEnabled()
    _run(form, qtbot)
    assert "CCDProc: choose a zero, a dark or a flat" in _messages(window)
    for name, path in masters.items():
        getattr(form, name).set_path(path)
    assert form.form.exposure.isEnabled()
    expected = FitsArray.from_paths(files).ccdproc(*(Fits.from_path(path) for path in masters.values()),
                                                   save_to=tmp_path / "expected")
    _run(form, qtbot)
    assert _same(files, expected) and "CCDProc: changed 5 image(s)" in _messages(window)
    header = fits.getheader(files[1])
    assert header["ZEROCOR"] and header["FLATCOR"] and "scaled by 0.516667" in header["DARKCOR"]
    before = [path.read_bytes() for path in files]
    _run(form, qtbot)
    assert "already zero corrected" in _messages(window) and [path.read_bytes() for path in files] == before
    form.form.force.setChecked(True)
    _run(form, qtbot)
    assert [path.read_bytes() for path in files] != before and config.get("operations.ccdproc.force") is True


@pytest.mark.parametrize(("typed", "exposure"), [("None", None), ("none", None), ("AUTO", "auto"),
                                                 ("exptime", "exptime")])
def test_ccdproc_scales_the_dark(window: MainWindow, qtbot: Any, files: list[Path], masters: dict[str, Path],
                                 tmp_path: Path, typed: str, exposure: str | None) -> None:
    form = _open(window, "CCDProc", CCDProcForm)
    form.dark.set_path(masters["dark"])
    form.form.exposure.setEditText(typed)
    form.ui.folder.setText(str(tmp_path / "out"))
    _run(form, qtbot)
    expected = FitsArray.from_paths(files).ccdproc(dark=Fits.from_path(masters["dark"]), exposure=exposure,
                                                   save_to=tmp_path / "expected")
    assert _same([tmp_path / "out" / path.name for path in files], expected)
    assert config.get("operations.ccdproc.exposure") == typed


def test_ccdproc_refusals(window: MainWindow, qtbot: Any, files: list[Path], masters: dict[str, Path]) -> None:
    form = _open(window, "CCDProc", CCDProcForm)
    before = [path.read_bytes() for path in files]
    form.zero.set_path(files[2])  # one of the files themselves
    _run(form, qtbot)
    assert "s2.fits is one of the images: in place it would be corrected with itself" in _messages(window)
    form.zero.ui.image.setEditText("")
    form.dark.set_path(masters["dark"])
    form.form.exposure.setEditText(" ")
    _run(form, qtbot)
    assert "CCDProc: say what the dark is scaled by" in _messages(window)
    form.form.exposure.setEditText("DARKTIME")
    _run(form, qtbot)
    assert "'DARKTIME' is missing or not a number" in _messages(window)
    assert [path.read_bytes() for path in files] == before


# ----- Combine -----------------------------------------------------------------------------------


def test_the_lists_are_the_librarys() -> None:
    assert set(KINDS) == set(COMBINE_PRESETS) and set(METHODS) == set(COMBINE_METHODS)
    assert set(CLIPPINGS) == set(REJECTIONS)


@pytest.mark.parametrize("kind", KINDS)
def test_the_default_settings_are_the_presets(kind: str) -> None:
    """Also those of options that the kind does not use, which the form's note does not name."""
    stored = dict(DEFAULT_SETTINGS["operations"]["combine"][SETTINGS[kind]])
    weight = {"None": "none", COMBINE_PRESETS[kind]["exposure"]: "exposure"}
    options = {"method": METHODS[stored.pop("method")], "reject": CLIPPINGS[stored.pop("clipping")],
               "scale": weight.get(stored["weight"], stored["weight"]), "exposure": COMBINE_PRESETS[kind]["exposure"]}
    del stored["weight"]
    assert stored.pop("minreplace", None) == (MINREPLACE if kind == "flat" else None)
    assert {**options, **stored} == COMBINE_PRESETS[kind]


def test_every_kind_starts_as_iraf(window: MainWindow) -> None:
    form = _open(window, "Combine", CombineForm)
    ui = form.form
    entries = {name: [box.itemText(row) for row in range(box.count())]
               for name, box in (("method", ui.method), ("reject", ui.reject), ("scale", ui.scale))}
    assert entries == {"method": list(COMBINE_METHODS), "reject": list(REJECTIONS), "scale": list(SCALINGS)}
    for row, kind in enumerate(KINDS):
        form.form.kind.setCurrentIndex(row)
        assert form.kind == kind and form.form.note.text() == f"as IRAF's {SETTINGS[kind]}"
        options = form.options()
        assert {name: options[name] for name in ("method", "reject", "scale")} == {
            name: COMBINE_PRESETS[kind][name] for name in ("method", "reject", "scale")}


@pytest.mark.parametrize("kind", KINDS)
def test_combine_as_the_library(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path, kind: str) -> None:
    form = _open(window, "Combine", CombineForm)
    form.form.kind.setCurrentIndex(KINDS.index(kind))
    form.ui.folder.setText("master")
    before = [path.read_bytes() for path in files]
    _run(form, qtbot)
    made = tmp_path / "master.fits"  # next to the images
    images = FitsArray.from_paths(files)
    method = images.combine if kind == "plain" else getattr(images, f"{kind}_combine")
    assert _same([made], [method(tmp_path / "expected.fits")]) and [path.read_bytes() for path in files] == before
    assert "Combine: wrote master.fits" in _messages(window)
    assert [window.files.name(group) for group in window.files.groups()] == ["Group 1", "Combine · master.fits"]


def test_combine_options(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window, "Combine", CombineForm)
    ui = form.form
    ui.kind.setCurrentIndex(3)
    assert not ui.nlow.isEnabled() and ui.lsigma.isEnabled() and ui.nkeep.isEnabled() and not ui.exposure.isEnabled()
    ui.method.setCurrentText("median")
    ui.reject.setCurrentText("minmax")
    ui.nlow.setValue(1)
    ui.nhigh.setValue(2)
    ui.scale.setCurrentText("exposure")
    ui.exposure.setText("EXPTIME")
    ui.blank.setText("-1")
    ui.minreplace.setText("2.5")
    assert ui.nlow.isEnabled() and not ui.lsigma.isEnabled() and ui.exposure.isEnabled()
    assert ui.note.text() == "not as IRAF's flatcombine: method, reject, scale, blank, nhigh, minreplace"
    form.ui.folder.setText(str(tmp_path / "new" / "flat.fits"))
    _run(form, qtbot)
    expected = FitsArray.from_paths(files).flat_combine(
        tmp_path / "expected.fits", method="median", reject="minmax", nlow=1, nhigh=2, scale="exposure", blank=-1.0,
        minreplace=2.5)
    assert _same([tmp_path / "new" / "flat.fits"], [expected])
    stored = config.settings()["operations"]["combine"]
    assert stored["flatcombine"] == {"method": 2, "clipping": 2, "weight": "EXPTIME", "nlow": 1, "nhigh": 2,
                                     "nkeep": 1, "lsigma": 3.0, "hsigma": 3.0, "blank": -1.0,
                                     "minreplace": 2.5}
    assert stored["zerocombine"] == DEFAULT_SETTINGS["operations"]["combine"]["zerocombine"]
    ui.kind.setCurrentIndex(1)
    assert not ui.minreplace.isEnabled() and "minreplace" not in form.options()
    ui.kind.setCurrentIndex(3)
    assert ui.minreplace.isEnabled() and ui.minreplace.text() == "2.5"
    assert ui.method.currentText() == "median" and ui.exposure.text() == "EXPTIME"  # kept for this kind
    form.ui.defaultsButton.click()
    assert ui.note.text() == "as IRAF's flatcombine" and ui.blank.text() == "1.0"
    assert ui.minreplace.text() == "1.0"
    ui.lsigma.setText("few")
    _run(form, qtbot)
    assert "Combine: sigma below: 'few' is not a number" in _messages(window)
    ui.lsigma.setText("3")
    ui.minreplace.setText("")
    _run(form, qtbot)
    assert "Combine: give the lowest value" in _messages(window)


def test_the_options_of_a_version_3_file(window: MainWindow) -> None:
    """v3's numbers mean what they meant there; what it stored is shown, and said not to be IRAF's."""
    for name, value in (("method", 2), ("clipping", 1), ("weight", "GAIN")):
        config.set(f"operations.combine.zerocombine.{name}", value)
    for name, value in (("method", 1), ("clipping", 7), ("weight", "Custom")):
        config.set(f"operations.combine.darkcombine.{name}", value)
    form = _open(window, "Combine", CombineForm)
    form.form.kind.setCurrentIndex(1)
    options = form.options()
    assert (options["method"], options["reject"], options["scale"]) == ("median", "sigclip", "exposure")
    assert options["exposure"] == "GAIN" and "not as IRAF's zerocombine: method, reject" in form.form.note.text()
    form.form.kind.setCurrentIndex(2)
    options = form.options()
    assert (options["method"], options["reject"], options["scale"]) == ("average", "minmax", "none")


def test_combine_replaces_only_after_asking(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    form = _open(window, "Combine", CombineForm)
    _run(form, qtbot)
    assert "Combine: give the file to write in \"Save as\"" in _messages(window)
    form.ui.folder.setText(str(files[1]))
    _run(form, qtbot)
    assert "s1.fits is one of the files chosen: give another name" in _messages(window)
    (tmp_path / "a.dir").mkdir()
    form.ui.folder.setText("a.dir")
    _run(form, qtbot)
    assert "is a folder: give the name of the file to write" in _messages(window)
    form.ui.folder.setText("master.fits")
    _run(form, qtbot)
    first = (tmp_path / "master.fits").read_bytes()
    form.form.method.setCurrentText("sum")
    asked: list[str] = []
    answers = [False, True]
    monkeypatch.setattr(form, "ask", lambda question: asked.append(question) or answers.pop(0))
    _run(form, qtbot)
    assert (tmp_path / "master.fits").read_bytes() == first
    _run(form, qtbot)
    assert (tmp_path / "master.fits").read_bytes() != first
    assert asked == [f"master.fits exists in {tmp_path}. Replace it?"] * 2
    assert len(window.files.groups()) == 2  # in the tree already: read again, not added twice


def test_combine_to_a_name_with_a_point(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window, "Combine", CombineForm)
    form.ui.folder.setText("flat.B")
    _run(form, qtbot)
    assert (tmp_path / "flat.B.fits").is_file() and "Combine: wrote flat.B.fits" in _messages(window)
    form.ui.folder.setText("flat.png")
    _run(form, qtbot)
    assert "flat.png: the name of this kind of file ends in .fits" in _messages(window)


def test_combine_browse(window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    form = _open(window, "Combine", CombineForm)
    assert form.ui.folderLabel.text() == "Save as"
    answers = [("", ""), (str(tmp_path / "m.fits"), "")]
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args, **options: answers.pop(0))
    form.ui.browseButton.click()
    assert form.folder() is None
    form.ui.browseButton.click()
    assert form.folder() == tmp_path / "m.fits"


# ----- Cosmic clean ------------------------------------------------------------------------------


def test_cosmic_clean_in_place(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path) -> None:
    form = _open(window, "Cosmic clean", CosmicCleanForm)
    expected = FitsArray.from_paths(files).cosmic_clean(save_to=tmp_path / "expected")  # the library's defaults
    _run(form, qtbot)
    assert _same(files, expected) and Fits.from_path(files[0]).data()[20, 10] < 1100
    assert "Cosmic clean: changed 5 image(s)" in _messages(window)


def test_cosmic_clean_passes_every_option(window: MainWindow, qtbot: Any, tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(FitsArray, "cosmic_clean", lambda self, **options: calls.append(options) or self)
    form = _open(window, "Cosmic clean", CosmicCleanForm)
    ui = form.form
    assert not ui.psfmodel.isEnabled() and not ui.kernel.isEnabled()
    ui.fsmode.setCurrentText("convolve")
    assert ui.psfmodel.isEnabled() and not ui.psfbeta.isEnabled()
    ui.psfmodel.setCurrentText("moffat")
    numbers = {"sigclip": 5.5, "sigfrac": 0.4, "objlim": 6.5, "gain": 1.5, "readnoise": 7.5, "satlevel": 60000.5,
               "psffwhm": 3.5, "psfbeta": 4.5}
    for name, value in numbers.items():
        getattr(ui, name).setText(str(value))
    ui.niter.setValue(6)
    ui.psfsize.setValue(9)
    ui.sepmed.setChecked(False)
    ui.gainApply.setChecked(False)
    ui.cleantype.setCurrentText("idw")
    form.ui.folder.setText(str(tmp_path / "out"))
    _run(form, qtbot)
    assert calls[0] == {**numbers, "niter": 6, "psfsize": 9, "sepmed": False, "gain_apply": False, "cleantype": "idw",
                        "fsmode": "convolve", "psfmodel": "moffat", "psfk": None, "save_to": tmp_path / "out"}
    stored = config.settings()["edit"]["cosmic_clean"]
    assert stored == {**numbers, "niter": 6, "psfsize": 9, "sepmed": False, "gain_apply": False, "cleantype": 3,
                      "fsmode": 1, "psfmodel": 1}  # v3's numbers
    np.save(tmp_path / "psf.npy", np.ones((5, 5)))
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *args: (str(tmp_path / "psf.npy"), ""))
    ui.kernelButton.click()
    assert not ui.psfmodel.isEnabled()
    _run(form, qtbot)
    assert calls[1]["psfk"].shape == (5, 5) and "psffwhm" not in calls[1]
    ui.kernel.setText(str(tmp_path / "none.npy"))
    ui.gain.setText("")
    _run(form, qtbot)
    assert "Cosmic clean: give the gain" in _messages(window)
    ui.gain.setText("1")
    _run(form, qtbot)
    assert "Cosmic clean: cannot read a PSF from" in _messages(window) and len(calls) == 2
    form.ui.defaultsButton.click()
    assert ui.gain.text() == "1.0" and ui.cleantype.currentText() == "meanmask" and ui.sepmed.isChecked()


def test_the_cosmic_lists_are_the_clis(window: MainWindow) -> None:
    ui = _open(window, "Cosmic clean", CosmicCleanForm).form
    lists = [[box.itemText(row) for row in range(box.count())] for box in (ui.cleantype, ui.fsmode, ui.psfmodel)]
    assert lists[0] == list(choices.CLEAN_TYPES) and lists[1] == list(choices.FS_MODES)
    assert lists[2] == ["gauss", "moffat", "gaussx", "gaussy"] and set(lists[2]) == set(choices.PSF_MODELS)


def test_a_refused_clean_changes_nothing(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    form = _open(window, "Cosmic clean", CosmicCleanForm)
    before = [path.read_bytes() for path in files]
    form.form.gain.setText("0")
    _run(form, qtbot)
    assert "gain=0.0 must be above 0" in _messages(window) and [path.read_bytes() for path in files] == before
