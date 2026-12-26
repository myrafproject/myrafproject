"""Phase 7f: the Settings window, and a theme changed while windows are open."""

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from astropy.io import fits
from astropy.table import QTable

pytest.importorskip("PySide6")
import qt_themes  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from myrafgui import app, settings, style  # noqa: E402
from myrafgui.forms.analyze import StorageForm  # noqa: E402
from myrafgui.forms.astrometry import AstrometryForm  # noqa: E402
from myrafgui.forms.geometry import (  # noqa: E402
    BOUNDARY,
    CONSTANT,
    INTERPOLANT,
    MATCH_IRAF,
    SHARED,
    ShiftForm,
)
from myrafgui.forms.settings import API_KEY, SettingsWindow, usable_folder  # noqa: E402
from myrafgui.forms.wcs import WcsForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.config import SETTINGS_FILE, config  # noqa: E402
from myraflib.utils import Fixer  # noqa: E402

SERVER = "edit.wcs.simbad_server"
GROUP, ROLE = QtGui.QPalette.ColorGroup, QtGui.QPalette.ColorRole


@pytest.fixture
def window(qtbot: Any) -> Iterator[MainWindow]:
    # Delete the windows of the tests before: no event loop did, and a new theme goes through every widget there is.
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete.value)
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    yield main
    settings.apply_theme(settings.DEFAULT_THEME)  # the application and the loggers outlive the test
    for name in app.PACKAGES:
        logging.getLogger(name).setLevel(logging.NOTSET)


def _open(window: MainWindow, name: str = "Settings", kind: type[QtWidgets.QWidget] = SettingsWindow) -> Any:
    window.tools[name].trigger()
    (form,) = window.ui.mdi.findChildren(kind)
    return form


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _choose(box: QtWidgets.QComboBox, value: str) -> None:
    """Choose an entry as the user does."""
    box.setCurrentIndex(box.findData(value))
    box.activated.emit(box.currentIndex())


def _type(qtbot: Any, line: QtWidgets.QLineEdit, text: str) -> None:
    """Replace a line's text by typing, and press Enter."""
    line.selectAll()
    qtbot.keyClick(line, QtCore.Qt.Key.Key_Delete)
    qtbot.keyClicks(line, text)
    qtbot.keyClick(line, QtCore.Qt.Key.Key_Return)


def _to_front(form: QtWidgets.QWidget) -> None:
    """Tell the window what Qt tells it when MYRaf comes to the front."""
    QtWidgets.QApplication.sendEvent(form, QtCore.QEvent(QtCore.QEvent.Type.WindowActivate))


def _box(ui: Any) -> Any:
    """Return the fields of the resampling options in the Settings window."""
    return ui.resamplingRow.itemAt(0).widget().ui


# ----- showing and storing ------------------------------------------------------------


def test_shows_every_setting_that_no_form_keeps(window: MainWindow) -> None:
    form = _open(window)
    general = {key for key in config.keys() if key.partition(".")[0] not in ("edit", "operations")}
    elsewhere = {"gui.geometry", "gui.state", "gui.tabs", "ZMag", "api_key",  # the main window, Photometry; an alias
                 *(key for key in general if key.startswith("gui.viewer."))}  # what was chosen last there
    assert {field.key for field in form.fields} == (general - elsewhere) | {API_KEY, SERVER, *SHARED}
    assert _options(form) == {"interpolant": "linear", "match_iraf": False, "boundary": "nearest", "constant": 0.0}
    ui = form.ui
    assert ui.theme.currentText() == "MYRaf dark" and ui.level.currentText() == "What it does (INFO)"
    assert (ui.speed.value(), ui.memory.value(), ui.lowFree.value(), ui.minShare.value()) == (100, 50, 10, 5)
    assert ui.workers.value() == 0 and ui.workers.text().startswith("automatic (")
    assert ui.confirm.isChecked() and ui.autoClean.isChecked() and ui.folder.text() == ui.apiKey.text() == ""
    assert ui.server.currentText() == config.default(SERVER) and str(config.folder) in ui.note.text()
    assert "of the free memory" in ui.memoryNote.text()


def _options(form: Any) -> dict[str, Any]:
    options: dict[str, Any] = form.resampling.options()
    return options


CHANGES: dict[str, tuple[Callable[[Any, Any], object], object]] = {
    "gui.theme": (lambda ui, qtbot: _choose(ui.theme, "flat-light"), "flat-light"),
    "display.interval": (lambda ui, qtbot: ui.speed.setValue(250), 250),
    "log.level": (lambda ui, qtbot: _choose(ui.level, "DEBUG"), "DEBUG"),
    "gui.confirm_in_place": (lambda ui, qtbot: ui.confirm.click(), False),
    "workers": (lambda ui, qtbot: ui.workers.setValue(1), 1),
    "memory.fraction": (lambda ui, qtbot: ui.memory.setValue(25), 0.25),
    "temp.auto_clean": (lambda ui, qtbot: ui.autoClean.click(), False),
    "temp.low_free": (lambda ui, qtbot: ui.lowFree.setValue(20), 0.2),
    "temp.min_share": (lambda ui, qtbot: ui.minShare.setValue(0), 0.0),
    BOUNDARY: (lambda ui, qtbot: _choose(_box(ui).boundary, "wrap"), "wrap"),
    CONSTANT: (lambda ui, qtbot: _type(qtbot, _box(ui).constant, "5"), 5.0),
    INTERPOLANT: (lambda ui, qtbot: _choose(_box(ui).interpolant, "spline3"), "spline3"),
    MATCH_IRAF: (lambda ui, qtbot: _box(ui).matchIraf.click(), True),
    API_KEY: (lambda ui, qtbot: _type(qtbot, ui.apiKey, " secret "), "secret"),
    SERVER: (lambda ui, qtbot: _choose(ui.server, "simbad.harvard.edu"), "simbad.harvard.edu"),
}


@pytest.mark.parametrize("key", CHANGES)
def test_a_change_is_stored_at_once_and_told(window: MainWindow, qtbot: Any, key: str) -> None:
    if key == CONSTANT:  # it is in use only then
        config.set(BOUNDARY, "constant")
    form = _open(window)
    told: list[str] = []
    window.settings_changed.connect(lambda changed: told.append(changed))
    change, value = CHANGES[key]
    change(form.ui, qtbot)
    assert config.get(key) == value and told == [key]
    now = Fixer.flatten(config.settings())
    assert {name for name in now if now[name] != config.default(name)} - {BOUNDARY} == {key} - {BOUNDARY}


def test_an_interpolant_of_irafs_only_turns_as_iraf_on(window: MainWindow) -> None:
    shift = cast(ShiftForm, _open(window, "Shift", ShiftForm))
    form = _open(window)
    box = _box(form.ui)
    _choose(box.interpolant, "sinc")
    assert (config.get(INTERPOLANT), config.get(MATCH_IRAF)) == ("sinc", True) and box.matchIraf.isChecked()
    assert shift.resampling.options()["interpolant"] == "sinc" and shift.resampling.options()["match_iraf"]
    box.matchIraf.click()  # sinc is only there as IRAF has it
    assert (config.get(INTERPOLANT), config.get(MATCH_IRAF)) == ("linear", False)
    assert box.interpolant.currentText() == "linear" and not box.constant.isEnabled()
    assert shift.resampling.options() == _options(form)
    config.set(BOUNDARY, "constant")
    config.set(INTERPOLANT, "drizzle")  # myraf config, in a terminal
    _to_front(form)
    assert box.constant.isEnabled() and box.interpolant.currentData() == "drizzle" and box.matchIraf.isChecked()
    form.ask = lambda question: True
    form.ui.defaultsButton.click()
    assert [config.get(key) for key in SHARED] == [config.default(key) for key in SHARED]
    assert shift.resampling.options() == _options(form) and _options(form)["interpolant"] == "linear"


def test_a_constant_that_is_no_number_is_refused(window: MainWindow, qtbot: Any) -> None:
    config.set(BOUNDARY, "constant")
    box = _box(_open(window).ui)
    _type(qtbot, box.constant, "sky")
    assert config.get(CONSTANT) == 0.0 and box.constant.text() == "0.0" and "'sky'" in _messages(window)


def test_theme_and_log_level_take_effect_at_once(window: MainWindow) -> None:
    form = _open(window)
    _choose(form.ui.theme, "flat-light")
    assert QtWidgets.QApplication.palette().color(ROLE.Window).name() == style.COLOURS["flat-light"].window
    _choose(form.ui.level, "ERROR")
    assert logging.getLogger("myraflib").level == logging.getLogger("myrafgui").level == logging.ERROR


def test_values_the_fields_do_not_have_are_kept(window: MainWindow, caplog: pytest.LogCaptureFixture) -> None:
    """``myraf config`` takes any value: the window shows it, and changing another setting leaves it."""
    odd = {"gui.theme": "mine", "log.level": "TRACE", "workers": 500, "display.interval": 5, "memory.fraction": 1.5,
           SERVER: "my.server"}
    for key, value in odd.items():
        config.set(key, value)
    form = _open(window)
    ui = form.ui
    for box, name in ((ui.theme, "mine"), (ui.level, "TRACE"), (ui.server, "my.server")):
        assert box.currentIndex() == -1 and name in box.placeholderText()
    assert (ui.workers.value(), ui.speed.value(), ui.memory.value()) == (500, 5, 150)
    ui.confirm.click()
    assert {key: config.get(key) for key in odd} == odd and config.get("gui.confirm_in_place") is False
    by_hand = dict(config.settings(), memory={"fraction": 1e300}, workers=10 ** 12)  # more than the fields can hold
    (config.folder / SETTINGS_FILE).write_text(json.dumps(by_hand))
    _to_front(form)
    assert (ui.workers.value(), ui.memory.value()) == (500, 150) and ui.memoryNote.text() == ""
    assert "memory.fraction not shown: 1e+300" in caplog.text and "workers not shown: 1000000000000" in caplog.text
    ui.memory.setValue(40)  # it can be put right here
    assert config.get("memory.fraction") == 0.4 and "of the free memory" in ui.memoryNote.text()


def test_the_folder(window: MainWindow, qtbot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ui = _open(window).ui
    (tmp_path / "temp").mkdir()
    (tmp_path / "file").write_text("")
    monkeypatch.chdir(tmp_path)
    for text in ("nowhere", "file", "~no-such-user-here/temp"):
        _type(qtbot, ui.folder, text)
        assert config.get("temp.folder") == "" and ui.folder.text() == ""  # refused: back to what is stored
    assert "there is no folder" in _messages(window) and "no-such-user-here" in _messages(window)
    _type(qtbot, ui.folder, "temp")  # kept as a full path: MYRaf may start elsewhere
    assert config.get("temp.folder") == str(tmp_path / "temp") == ui.folder.text()
    chosen = iter(["", str(tmp_path)])
    monkeypatch.setattr(QtWidgets.QFileDialog, "getExistingDirectory", lambda *args: next(chosen))
    ui.browseButton.click()  # cancelled
    assert config.get("temp.folder") == str(tmp_path / "temp")
    ui.browseButton.click()
    assert config.get("temp.folder") == str(tmp_path)
    _type(qtbot, ui.folder, "")
    assert config.get("temp.folder") == ""
    monkeypatch.setattr("myrafgui.forms.settings.os.access", lambda path, mode: False)
    with pytest.raises(ValueError, match="nothing can be written to"):
        usable_folder(str(tmp_path))


def test_a_field_only_passed_through_is_not_stored(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    config.set("temp.folder", str(tmp_path / "unplugged"))  # a disk that is away for now
    ui = _open(window).ui
    qtbot.keyClick(ui.folder, QtCore.Qt.Key.Key_Return)
    assert config.get("temp.folder") == str(tmp_path / "unplugged") and _messages(window) == ""


def test_a_setting_that_cannot_be_written(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    config.set("workers", 1)
    form, storage = _open(window), window.open_tool("Analyze storage")
    ui = form.ui

    def refuse(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("myraflib.config.Config._write", refuse)
    ui.memory.setValue(30)
    assert "Settings: disk full" in _messages(window) and ui.memory.value() == 50
    storage.form.autoClean.click()
    assert _messages(window).count("cannot be stored: disk full") == 1 and storage.form.autoClean.isChecked()
    form.ask = lambda question: True
    ui.defaultsButton.click()
    assert _messages(window).count("cannot be stored: disk full") == 2 and ui.workers.value() == 1


def test_the_key_can_be_shown(window: MainWindow) -> None:
    ui, modes = _open(window).ui, QtWidgets.QLineEdit.EchoMode
    assert ui.apiKey.echoMode() == modes.Password
    ui.showKey.click()
    assert ui.apiKey.echoMode() == modes.Normal
    assert ui.keyHelp.openExternalLinks() and "nova.astrometry.net" in ui.keyHelp.text()


def test_defaults_keep_the_key_and_the_forms_options(window: MainWindow, tmp_path: Path) -> None:
    changed = {API_KEY: "secret", "workers": 1, "gui.theme": "nord", "temp.folder": str(tmp_path),
               "operations.photometry.annulus": 12.0}
    for key, value in changed.items():
        config.set(key, value)
    form = _open(window)
    form.ask = lambda question: False
    form.ui.defaultsButton.click()
    assert {key: config.get(key) for key in changed} == changed
    form.ask = lambda question: "key is kept" in question
    form.ui.defaultsButton.click()
    assert (config.get("workers"), config.get("gui.theme"), config.get("temp.folder")) == (0, "flat-dark", "")
    assert config.get(API_KEY) == "secret" and config.get("operations.photometry.annulus") == 12
    assert form.ui.theme.currentText() == "MYRaf dark" and form.ui.workers.value() == 0
    assert QtWidgets.QApplication.palette().color(ROLE.Window).name() == style.COLOURS["flat-dark"].window


def test_the_wheel_changes_only_the_field_in_use(window: MainWindow, qtbot: Any) -> None:
    ui = _open(window).ui
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow, timeout=5000)

    def wheel(field: QtWidgets.QWidget) -> None:
        centre, none = QtCore.QPointF(field.rect().center()), QtCore.Qt.MouseButton.NoButton
        QtWidgets.QApplication.sendEvent(field, QtGui.QWheelEvent(
            centre, field.mapToGlobal(centre), QtCore.QPoint(), QtCore.QPoint(0, 120), none,
            QtCore.Qt.KeyboardModifier.NoModifier, QtCore.Qt.ScrollPhase.NoScrollPhase, False))

    ui.speed.setFocus()
    wheel(ui.memory)
    wheel(ui.theme)
    assert ui.memory.value() == 50 and config.get("gui.theme") == "flat-dark"
    ui.memory.setFocus()
    wheel(ui.memory)
    assert ui.memory.value() == 51 and config.get("memory.fraction") == 0.51


# ----- together with the other windows ------------------------------------------------


def test_shows_what_a_command_changed(window: MainWindow, qtbot: Any) -> None:
    form = _open(window)
    config.set("workers", 1)  # myraf config, in a terminal
    qtbot.keyClicks(form.ui.folder, "/ha")
    _to_front(form)
    assert form.ui.workers.value() == 1 and form.ui.folder.text() == "/ha"  # what is being typed stays


def test_the_storage_window_has_the_same_box(window: MainWindow) -> None:
    storage = cast(StorageForm, _open(window, "Analyze storage", StorageForm))
    ui = _open(window).ui
    storage.form.autoClean.click()
    assert config.get("temp.auto_clean") is False and not ui.autoClean.isChecked()
    ui.autoClean.click()
    assert config.get("temp.auto_clean") is True and storage.form.autoClean.isChecked()


def test_open_forms_take_the_key_and_the_server(window: MainWindow, qtbot: Any) -> None:
    astrometry = cast(AstrometryForm, _open(window, "Astrometry", AstrometryForm))
    wcs = cast(WcsForm, _open(window, "WCS", WcsForm))
    ui = _open(window).ui
    assert not astrometry.form.remember.isChecked()
    _type(qtbot, ui.apiKey, "one")
    assert astrometry.form.apiKey.text() == "one" and astrometry.form.remember.isChecked()
    astrometry.form.apiKey.setText("two")
    window.store(astrometry.values())  # as Run does
    assert ui.apiKey.text() == config.get(API_KEY) == "two"
    _choose(ui.server, "simbad.harvard.edu")
    assert wcs.form.server.currentText() == "simbad.harvard.edu"
    wcs.form.server.setCurrentText("simbad.cds.unistra.fr")
    window.store(wcs.values())
    assert ui.server.currentText() == "simbad.cds.unistra.fr"
    astrometry.form.timeout.setValue(300)
    astrometry.ui.defaultsButton.click()
    assert astrometry.form.timeout.value() == 120 and astrometry.form.apiKey.text() == "two"  # the key stays
    assert astrometry.form.remember.isChecked()


def test_never_ask_again_shows_here(window: MainWindow) -> None:
    form = _open(window)
    window.tools["Bin"].trigger()
    (binning,) = [each.widget() for each in window.ui.mdi.subWindowList() if each.windowTitle() == "Bin"]
    binning.confirm = lambda question: (True, True)  # yes, and never again
    assert binning.may_change("Bin: change 3 file(s) themselves?")
    assert config.get("gui.confirm_in_place") is False and not form.ui.confirm.isChecked()


def test_a_closed_settings_window_is_told_nothing(window: MainWindow, qtbot: Any) -> None:
    _open(window)
    window.ui.mdi.closeAllSubWindows()
    qtbot.waitUntil(lambda: window.ui.mdi.findChildren(SettingsWindow) == [], timeout=5000)
    window.settings_changed.emit("workers")  # no error from a deleted window


# ----- themes -------------------------------------------------------------------------


def _drawn(widget: QtWidgets.QWidget, colour: QtGui.QColor) -> bool:
    """Return whether ``widget`` has a pixel in ``colour``."""
    image = widget.grab().toImage()
    return any(image.pixelColor(x, y).name() == colour.name()
               for y in range(image.height()) for x in range(image.width()))


def test_a_new_theme_reaches_what_is_open(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    path = tmp_path / "m51.fits"
    fits.PrimaryHDU(np.arange(1200, dtype=np.float32).reshape(30, 40)).writeto(path)
    viewer = window.display([path], "m51")
    results = window.show_table(QTable({"image": ["m51.fits"], "mean": [1.5]}), "Statistics")
    plot = results.plot()
    form = _open(window)
    ui, tree = form.ui, window.files.tree
    for name in ("one_dark_two", "nord", "flat-light", "system", "github_light", "flat-dark", "myraf"):
        _choose(ui.theme, name)
        usual, theme = QtWidgets.QApplication.palette(), style.colours()
        for widget in (tree, tree.viewport(), results.ui.table, ui.theme.view()):
            for role in (ROLE.Base, ROLE.Text):
                assert widget.palette().color(GROUP.Active, role) == usual.color(GROUP.Active, role), (name, widget)
        assert (viewer.bar.color, viewer.bar.bgcolor) == (theme.text, theme.window)
        assert QtGui.QColor.fromRgbF(*plot.figure.get_facecolor()).name() == theme.window
        assert window.ui.mdi.background().color() == usual.color(ROLE.Dark)
        assert _drawn(ui.keyHelp, usual.color(ROLE.Link)), name
        icon = window.group_buttons["Tools"].icon().pixmap(48).toImage()
        assert theme.text in {icon.pixelColor(x, y).name() for x in range(icon.width()) for y in range(icon.height())
                              if icon.pixelColor(x, y).alpha() == 255}
        for sub in window.ui.mdi.subWindowList():  # the title bar is shaded a little
            bar = theme.hover if sub is window.ui.mdi.activeSubWindow() else theme.window
            painted = sub.grab(QtCore.QRect(24, sub.contentsMargins().top() // 2, 1, 1)).toImage().pixelColor(0, 0)
            assert abs(painted.lightness() - QtGui.QColor(bar).lightness()) < 13, (name, sub.windowTitle())
            assert sub.widget().palette().color(GROUP.Active, ROLE.Highlight) == usual.color(
                GROUP.Active, ROLE.Highlight)


@pytest.mark.parametrize("name", settings.themes())
def test_selected_text_stands_out_in_every_theme(qtbot: Any, name: str) -> None:
    assert settings.apply_theme(name) == name and settings.theme_title(name)[0].isupper()
    palette = QtWidgets.QApplication.palette()
    for group in (GROUP.Active, GROUP.Inactive):  # Inactive: while a dialog is in front, for instance
        behind, text = (palette.color(group, role).lightness() for role in (ROLE.Highlight, ROLE.HighlightedText))
        assert abs(behind - text) > 80
    settings.apply_theme(settings.DEFAULT_THEME)


def test_the_titles_differ() -> None:
    titles = [settings.theme_title(name) for name in settings.themes()]
    assert len(set(titles)) == len(titles) and set(qt_themes.get_themes()) < set(settings.themes())
