"""Every option of the library has a place in the window, and every form remembers its options (issue #175).

One that is missing on purpose stands here with the reason.
"""

import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.base import BaseForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.tools import GROUPS  # noqa: E402
from myraflib.config import config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

HEADER = {"OBJECT": "Horsehead", "RA": "05:41:00", "DEC": "-02:27:00", "DATE-OBS": "2020-01-01T20:00:00",
          "EXPTIME": 60.0, "SITELAT": 36.8, "SITELONG": 30.3, "SITEELEV": 2500.0, "SKYPOS": "05:41:00 -02:27:00"}


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    paths = [tmp_path / "a.fits", tmp_path / "b.fits"]
    for seed, path in enumerate(paths):
        data = np.random.default_rng(seed).integers(100, 1000, (30, 40)).astype(np.int16)
        fits.PrimaryHDU(data, fits.Header(HEADER)).writeto(path)
    return paths


@pytest.fixture
def window(qtbot: Any, files: list[Path], monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    """The window with both files, the first one clicked and both chosen."""
    monkeypatch.setattr("myraflib.config.Config._astropy_sites", lambda *args: ["TUG"])
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    dialog = main.import_files(files)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    group = main.files.groups()[0]
    main.files.tree.setCurrentItem(group.child(0))
    main.files.tree.setCurrentItem(group)
    return main


# ----- the options of the library ---------------------------------------------------------------


class Recorder:
    """Stands in for the images, and notes which options of which method a form gives."""

    def __init__(self, paths: list[Path]) -> None:
        self.images = FitsArray.from_paths(paths)
        self.given: dict[str, set[str]] = {}

    def __getattr__(self, name: str) -> Callable[..., Any]:
        method = getattr(FitsArray, name)

        def call(*args: Any, **options: Any) -> Any:
            given = inspect.signature(method).bind(self.images, *args, **options).arguments
            given.update(given.pop("options", {}))
            self.given.setdefault(name, set()).update(set(given) - {"self"})
            return getattr(self.images, name)(*args, **options) if name in ("labels", "timing") else None

        return call


def _set(form: Any, **values: Any) -> None:
    """Fill fields of a form by their names; a list by an entry's number."""
    for name, value in values.items():
        widget = getattr(form.form, name)
        if isinstance(widget, QtWidgets.QAbstractButton):
            widget.setChecked(value)
        elif isinstance(widget, QtWidgets.QComboBox):
            widget.setCurrentIndex(value)
        else:
            widget.setText(value)


def _masters(form: Any, path: Path) -> None:
    for box in (form.zero, form.dark, form.flat):
        box.set_path(path)


# What must be filled in before a form runs, for each thing it can do.
RUNS: dict[str, list[Callable[[Any, Path], object]]] = {
    "CCDProc": [_masters],
    "Combine": [lambda form, path, kind=kind, reject=reject: (
        _set(form, kind=kind), form.ui.folder.setText("new.fits"), form.form.scale.setCurrentText("exposure"),
        form.form.reject.setCurrentText(reject)) for kind in range(4) for reject in ("minmax", "avsigclip")],
    "Cosmic clean": [lambda form, path: _set(form, fsmode=1, psfmodel=form.form.psfmodel.findText("moffat"))],
    "Align": [lambda form, path: None],
    "Shift": [lambda form, path: _set(form, xShift="1")],
    "Rotate": [lambda form, path: _set(form, angle="1")],
    "Crop": [lambda form, path: (form.form.widthBox.setValue(5), form.form.heightBox.setValue(5))],
    "Bin": [lambda form, path: None],
    "Statistics": [lambda form, path: None,
                   lambda form, path: (_set(form, values=True), form.positions.use([(1.0, 2.0)], path))],
    "Detection": [lambda form, path: _set(form, find=0), lambda form, path: _set(form, find=1),
                  lambda form, path: _set(form, find=2),
                  lambda form, path: (_set(form, find=2), form.ui.folder.setText(str(path.parent / "maps")))],
    "Photometry": [lambda form, path: form.positions.use([(1.0, 2.0)], path)],
    "WCS": [lambda form, path: (_set(form, convert=0), form.positions.use([(1.0, 2.0)], path)),
            lambda form, path: (_set(form, convert=1), form.form.skys.setPlainText("85.25 -2.45")),
            lambda form, path: _set(form, convert=2)],
    "Astrometry": [lambda form, path: _set(form, apiKey="key")],
    "Header": [lambda form, path: None, lambda form, path: _set(form, myrafHistory=True),
               lambda form, path: _set(form, allHistory=True)],
    "Hselect": [lambda form, path: form.picker.choose(["OBJECT"])],
    "Header calculator": [lambda form, path: None, lambda form, path: _set(form, shift=True, amount="1")],
    "Arithmetic": [lambda form, path: _set(form, number="2")],
    "Convert": [lambda form, path: (_set(form, kind=0), form.ui.folder.setText(str(path.parent / "singles"))),
                lambda form, path: (_set(form, kind=3, low="1", high="2"), form.ui.folder.setText("new"))],
}

# The windows that call the library in their own way: which field gives an option.
OTHERS = {
    "Hedit": {"hedit": {"keys": "key", "values": "value", "comments": "comment", "delete": "deleteButton",
                        "value_is_key": "fromKey"}},
    "Import pictures, video or cube": {
        "from_images": {"paths": "pictures"}, "from_video": {"path": "video", "start_time": "start"},
        "from_adv": {"path": "video", "calibration": "calibration"},
        "from_cube": {"path": "cube", "hdu": "hdu", "step": "cubeStep", "start_time": "cubeStart"}},
}

# Options without a field, and why.
RUNNING = {"progress": "the status bar", "cancel": "the status bar", "workers": "a setting, for all forms",
           "save_to": "Save to", "overwrite": "the window asks"}
WITHOUT: dict[str, dict[str, str]] = {
    "hedit": {"save_to": "Hedit changes the files themselves (plan, v0.0.145)"},
    "photometry": {"ys": "the positions are given together"},
    "pixels_to_skys": {"ys": "the positions are given together"},
    "skys_to_pixels": {"ra": "the positions are given together", "dec": "the positions are given together"},
    "background_map": {"overwrite": "the window asks"},
    "save": {"dtype": "the type follows from the pixels (plan, v0.0.145)"},
}

# Methods that no form calls, and why.
SCRIPTS = "gives the pixels, headers or names to a script"
ELSEWHERE = {
    **dict.fromkeys(("background", "ccd", "data", "estimate_bytes", "files", "from_data_header", "from_image", "hdu",
                     "label", "labels", "path", "pure_header", "sample"), SCRIPTS),
    **dict.fromkeys(("append", "merge", "group_by"), "the groups of the file tree"),
    **dict.fromkeys(("zero_correction", "dark_correction", "flat_correction"), "CCDProc does all three"),
    **dict.fromkeys(("from_path", "from_paths", "from_pattern"), "File → Import files, a row for each image"),
    **dict.fromkeys(("show", "coordinate_picker"), "the viewer"),
    "restore": "Analyze storage",
}


def _parameters(name: str) -> set[str]:
    """Return the options of a method; those of ``combine`` too for the methods that pass theirs on."""
    parameters = dict(inspect.signature(getattr(FitsArray, name)).parameters)
    if parameters.pop("options", None) is not None:
        parameters |= inspect.signature(FitsArray.combine).parameters
    return set(parameters) - {"self"}


def _missing(name: str, given: set[str]) -> set[str]:
    return _parameters(name) - given - set(WITHOUT.get(name, {})) - set(RUNNING)


@pytest.fixture
def given(window: MainWindow, files: list[Path], qtbot: Any) -> dict[str, set[str]]:
    """Return the options that the forms give, by method."""
    recorder = Recorder(files)
    for tool, runs in RUNS.items():
        form: Any = window.open_tool(tool)
        qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
        for fill in runs:
            fill(form, files[0])
            qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
            operation = form.operation()
            if form.writes():
                operation(recorder, files[0].parent / "out")
            else:
                operation(recorder)
    return recorder.given


def test_the_forms_give_every_option_of_the_library(given: dict[str, set[str]]) -> None:
    missing = {name: options for name, there in given.items() if (options := _missing(name, there))}
    assert not missing, "options without a field in the form; add one, or the reason to WITHOUT"


def test_every_method_has_a_place(given: dict[str, set[str]]) -> None:
    methods = {name for kind in (Fits, FitsArray) for name in dir(kind) if not name.startswith("_")}
    others = {name for windows in OTHERS.values() for name in windows}
    assert methods - set(given) - others - set(ELSEWHERE) == set(), "add a form, or the reason to ELSEWHERE"
    assert not (set(given) | others) & set(ELSEWHERE) - {"labels", "pure_header"}


def test_the_other_windows_have_every_option(window: MainWindow) -> None:
    for tool, methods in OTHERS.items():
        opened: Any = window.open_tool(tool)
        ui = opened.ui if tool == "Hedit" else opened.form
        for name, places in methods.items():
            assert not _missing(name, set(places)), f"{tool}: options of {name} without a field"
            assert all(isinstance(getattr(ui, place), QtWidgets.QWidget) for place in places.values()), name


def test_the_reasons_are_needed(given: dict[str, set[str]]) -> None:
    """A reason for an option that has a field by now, or is gone, is wrong."""
    for name, reasons in WITHOUT.items():
        assert set(reasons) <= _parameters(name) - given.get(name, set()), name


# ----- remembering ----------------------------------------------------------------------------------

MARKS = "belongs to one set of images"
CHOICE = "says what to do, not how"
NOT_KEPT: dict[str, dict[str, str]] = {
    "CCDProc": {"image": MARKS},
    "Combine": {"kind": CHOICE},
    "Cosmic clean": {"kernel": MARKS},
    "Align": {"image": MARKS},
    "Shift": {"xShift": MARKS, "yShift": MARKS},
    "Rotate": {"angle": MARKS},
    "Crop": dict.fromkeys(("x", "y", "widthBox", "heightBox"), MARKS),
    "Detection": {"noise": MARKS},
    "Photometry": {"image": MARKS, "search": "finds a keyword"},
    "WCS": {"convert": CHOICE},
    "Hselect": {"search": "finds a keyword"},
    "Header calculator": {"amount": MARKS},
    "Arithmetic": {"image": MARKS, "group": MARKS, "reverse": CHOICE},
    "Convert": {"low": MARKS, "high": MARKS},
}


def _start(form: Any) -> None:
    """Show what is stored, with everything in use that can be."""
    form.load_settings()
    if form.title == "Combine":
        _set(form, kind=3)
        form.form.scale.setCurrentText("exposure")
    if form.title == "Astrometry":  # the key is stored only then
        _set(form, remember=True)


def _change(widget: QtWidgets.QWidget) -> None:
    """Give a field another value, as the user could."""
    if isinstance(widget, QtWidgets.QAbstractButton):
        widget.setChecked(not widget.isChecked())
    elif isinstance(widget, QtWidgets.QComboBox) and widget.isEditable():
        widget.setEditText("SKYPOS")
    elif isinstance(widget, QtWidgets.QComboBox):
        widget.setCurrentIndex((widget.currentIndex() + 1) % widget.count())
    elif isinstance(widget, QtWidgets.QSpinBox | QtWidgets.QDoubleSpinBox):
        before = widget.value()
        widget.stepUp()
        if widget.value() == before:
            widget.stepDown()
    elif isinstance(widget, QtWidgets.QLineEdit):
        widget.setText("7")


def _inputs(form: BaseForm) -> list[QtWidgets.QWidget]:
    """Return what the user can fill in, choose or tick in a form. Round buttons say what to do: they are not kept."""
    kinds = (QtWidgets.QCheckBox, QtWidgets.QComboBox, QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox,
             QtWidgets.QLineEdit)
    return [widget for widget in form.ui.body.findChildren(QtWidgets.QWidget) if isinstance(widget, kinds)
            and widget.objectName() and not widget.objectName().startswith("qt_")]


FORMS = [tool.name for tools in GROUPS.values() for tool in tools if tool.name in RUNS]


@pytest.mark.parametrize("tool", FORMS)
def test_a_form_remembers_its_options(window: MainWindow, qtbot: Any, tool: str) -> None:
    form: Any = window.open_tool(tool)
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    forgotten = set()
    for widget in _inputs(form):
        _start(form)
        before = form.values()
        _change(widget)
        after = form.values()
        if all(after.get(key, value) == value for key, value in before.items()):
            forgotten.add(widget.objectName())
    assert forgotten == set(NOT_KEPT.get(tool, {}))
    assert form.ui.defaultsButton.isHidden() == (not form.values())


@pytest.mark.parametrize("tool", FORMS)
def test_defaults_puts_everything_back(window: MainWindow, qtbot: Any, tool: str) -> None:
    form: Any = window.open_tool(tool)
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    before = form.values()
    for widget in _inputs(form):
        if widget.objectName() not in (*NOT_KEPT.get(tool, {}), "remember", "apiKey"):
            _change(widget)
    assert form.values() != before or not before
    assert window.store(form.values())
    form.ui.defaultsButton.click()
    assert form.values() == before
    assert {key: config.default(key) for key in before} == {
        key: config._converted(key, value, config.default(key)) for key, value in before.items()}
