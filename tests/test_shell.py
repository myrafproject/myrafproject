"""Phase 7b: the tool panel, menus, Ctrl+K, status bar, MDI layouts and BaseForm (with a small form)."""

import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from myrafgui import app, settings  # noqa: E402
from myrafgui.forms.base import BaseForm, Operation, field_value, set_field  # noqa: E402
from myrafgui.hedit import HeditWindow  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.messages import WORDS, error_text  # noqa: E402
from myrafgui.palette import plain  # noqa: E402
from myrafgui.statusbar import SegmentedBar  # noqa: E402
from myrafgui.tools import GROUPS  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.config import DEFAULT_SETTINGS, SETTINGS_FILE, config  # noqa: E402
from myraflib.errors import Cancelled  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402
from myraflib.utils import Checker  # noqa: E402


@pytest.fixture
def window(qtbot: Any) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    return main


@pytest.fixture
def frames(tmp_path: Path) -> list[Path]:
    paths = []
    for index in range(3):
        path = tmp_path / f"frame{index}.fits"
        fits.PrimaryHDU(np.full((6, 8), index + 1, dtype=np.float32)).writeto(path)
        paths.append(path)
    return paths


@pytest.fixture
def loaded(window: MainWindow, qtbot: Any, frames: list[Path]) -> MainWindow:
    """The window with the frames imported and their group selected."""
    dialog = window.import_files(frames)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    window.files.tree.setCurrentItem(window.files.groups()[0])
    return window


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _idle(window: MainWindow, qtbot: Any) -> None:
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)


class AddForm(BaseForm):
    """Adds a number to the images."""

    title = "Add"
    makes_images = True
    gate: threading.Event | None = None
    fail: BaseException | None = None
    fail_after: BaseException | None = None

    def build(self) -> None:
        self.number = QtWidgets.QDoubleSpinBox(self.ui.body)

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {"operations.arithmetic.default_value": self.number}

    def operation(self) -> Operation:
        number, gate, fail, fail_after = self.number.value(), self.gate, self.fail, self.fail_after
        if number == 0:
            raise ValueError("nothing to add")

        def add(images: Any, save_to: Path | None) -> Any:
            if gate is not None:
                gate.wait(10)
            if fail is not None:
                raise fail
            made = images.imarith(number, "+", save_to=save_to)
            if fail_after is not None:
                raise fail_after
            return made

        return add


class MeanForm(BaseForm):
    """Makes a table, not images."""

    title = "Means"
    result: Any = None

    def operation(self) -> Operation:
        assert self.folder() is None
        return lambda images: images.imstat()

    def done(self, result: Any) -> None:
        self.result = result


# ----- menus, tool panel, palette -----------------------------------------------------


def test_menus_and_tool_panel_show_the_same_tools(window: MainWindow) -> None:
    menus = {plain(action.text()): action.menu() for action in window.ui.menubar.actions()}
    assert list(menus) == ["File", "Edit", "View", "Calibrate", "Geometry", "Measure", "Header", "Window", "Tools",
                           "Help"]
    buttons = [button for button in window.ui.toolPanel.findChildren(QtWidgets.QToolButton) if button.menu()]
    assert [button.text() for button in buttons] == list(GROUPS)
    for button in buttons:
        tools = GROUPS[button.text()]
        assert button.menu() is menus[button.text()] and not button.icon().isNull()
        assert [action.text() for action in button.menu().actions()] == [tool.name for tool in tools]
        for tool in tools:
            action = window.tools[tool.name]
            assert action.isEnabled() and action.toolTip() == tool.about


def test_shortcuts_are_unique(window: MainWindow) -> None:
    keys = [action.shortcut().toString() for top in window.ui.menubar.actions() for action in top.menu().actions()
            if not action.shortcut().isEmpty()]
    assert len(keys) == len(set(keys)) and {"Ctrl+O", "Ctrl+K", "Ctrl+E", "Ctrl+W"} <= set(keys)


def test_keys_reach_the_menu_actions(window: MainWindow, qtbot: Any) -> None:
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow, timeout=5000)
    window.ui.fileTree.setFocus()  # the tree has Ctrl+E in its context menu too: no ambiguity
    qtbot.keyClick(window.ui.fileTree, QtCore.Qt.Key.Key_E, QtCore.Qt.KeyboardModifier.ControlModifier)
    (sub,) = window.ui.mdi.subWindowList()
    assert isinstance(sub.widget(), HeditWindow)
    qtbot.keyClick(window.ui.fileTree, QtCore.Qt.Key.Key_W, QtCore.Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: window.ui.mdi.subWindowList() == [], timeout=5000)


def test_palette_finds_and_runs_a_tool(window: MainWindow, qtbot: Any) -> None:
    palette = window.find_tool()
    qtbot.waitUntil(palette.search.hasFocus, timeout=5000)
    names = [entry.name for entry in palette.entries]
    assert {"Hedit", "Photometry", "Import files", "Tile"} <= set(names) and "Find a tool" not in names
    palette.search.setText("zero dark")  # found by what it does
    assert "CCDProc" in [entry.name for entry in palette.shown]
    palette.search.setText("compare")
    assert palette.shown[0].name == "Compare" and not palette.shown[0].action.isEnabled()
    palette.run()  # not without two images: nothing happens
    assert palette.isVisible()
    palette.search.setText("no such tool")
    assert palette.shown == []
    palette.move_by(1)
    palette.search.setText("hed")
    assert palette.shown[0].name == "Hedit" and palette.list.currentRow() == 0
    qtbot.keyClick(palette.search, QtCore.Qt.Key.Key_Return)
    assert isinstance(window.ui.mdi.subWindowList()[0].widget(), HeditWindow)


def test_palette_keys_move_among_what_can_run(window: MainWindow, qtbot: Any) -> None:
    palette = window.find_tool()
    enabled = sum(entry.action.isEnabled() for entry in palette.shown)
    assert all(entry.action.isEnabled() for entry in palette.shown[:enabled]) and enabled < len(palette.shown)
    qtbot.keyClick(palette.search, QtCore.Qt.Key.Key_Down)
    assert palette.list.currentRow() == 1
    for _ in range(9):
        qtbot.keyClick(palette.search, QtCore.Qt.Key.Key_PageDown)
    assert palette.list.currentRow() == enabled - 1
    qtbot.keyClick(palette.search, QtCore.Qt.Key.Key_Up)
    assert palette.list.currentRow() == enabled - 2


def test_quit(window: MainWindow) -> None:
    window.ui.actionQuit.trigger()
    assert not window.isVisible()


# ----- the MDI area -------------------------------------------------------------------


def test_tile_cascade_and_tabs(window: MainWindow, qtbot: Any) -> None:
    subs = [window.add_window(QtWidgets.QLabel(str(index)), str(index)) for index in range(2)]
    modes = QtWidgets.QMdiArea.ViewMode
    window.ui.actionTabs.trigger()
    assert window.ui.mdi.viewMode() == modes.TabbedView and config.get("gui.tabs") is True
    second = app.create_window()  # kept for the next start
    qtbot.addWidget(second)
    assert second.ui.mdi.viewMode() == modes.TabbedView
    window.ui.actionTile.trigger()
    assert window.ui.mdi.viewMode() == modes.SubWindowView and config.get("gui.tabs") is False
    assert not subs[0].geometry().intersects(subs[1].geometry())
    window.ui.actionCascade.trigger()
    assert subs[0].geometry().intersects(subs[1].geometry())
    window.ui.actionCloseAll.trigger()
    assert window.ui.mdi.subWindowList() == []


def test_tile_keeps_the_size_of_the_window(window: MainWindow, qtbot: Any) -> None:
    """Where there is too little room, the area gets scroll bars: the window may have no more room on the screen."""
    window.resize(1000, 700)
    size, mdi = window.size(), window.ui.mdi
    bars = mdi.horizontalScrollBar(), mdi.verticalScrollBar()
    assert not any(bar.isVisible() for bar in bars)
    subs = []
    for index in range(4):
        widget = QtWidgets.QLabel(str(index))
        widget.setMinimumSize(500, 400)
        subs.append(window.add_window(widget, str(index)))
    window.ui.actionTile.trigger()
    qtbot.waitUntil(lambda: all(bar.isVisible() and bar.maximum() > 200 for bar in bars), timeout=5000)
    assert window.size() == size and all(sub.width() >= 500 and sub.height() >= 400 for sub in subs)
    assert not any(one.geometry().intersects(other.geometry()) for one in subs for other in subs if one is not other)
    window.ui.actionCloseAll.trigger()
    qtbot.waitUntil(lambda: not any(bar.isVisible() for bar in bars), timeout=5000)


def test_new_windows_open_inside_the_area(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    """All of a new window is seen, also in the small area of a laptop, and it covers the others least."""
    mdi = window.ui.mdi

    def inside() -> bool:
        return all(mdi.viewport().rect().contains(sub.geometry()) for sub in mdi.subWindowList())

    window.resize(1280, 800)
    qtbot.waitUntil(lambda: mdi.viewport().width() > 800, timeout=5000)
    viewer = window.display(frames, "one").parentWidget()
    assert (viewer.width(), viewer.height()) == (640, mdi.viewport().height()) and inside()  # 860 is too tall
    form = window.open_once(HeditWindow, "Hedit").parentWidget()
    assert (form.width(), form.height()) == (620, 620) and form.x() == mdi.viewport().width() - 620 and inside()
    window.compare(*frames[:2])
    window.display(frames, "two")
    assert inside() and not mdi.horizontalScrollBar().isVisible() and not mdi.verticalScrollBar().isVisible()
    window.ui.actionCloseAll.trigger()
    window.resize(1900, 1000)
    qtbot.waitUntil(lambda: mdi.viewport().height() > 860, timeout=5000)
    places = [window.display(frames, title).parentWidget().geometry() for title in ("one", "two")]
    assert [place.getRect() for place in places] == [(0, 0, 640, 860), (640, 0, 640, 860)]


def test_mdi_context_menu_only_on_empty_space(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    menus: list[list[str]] = []
    monkeypatch.setattr(window, "show_menu",
                        lambda menu, position: menus.append([plain(action.text()) for action in menu.actions()]))
    sub = window.add_window(QtWidgets.QLabel("x"), "x")
    sub.setGeometry(0, 0, 100, 100)
    window.ui.mdi.customContextMenuRequested.emit(QtCore.QPoint(50, 50))
    assert menus == []
    window.ui.mdi.customContextMenuRequested.emit(QtCore.QPoint(300, 300))
    assert menus == [["Tile", "Cascade", "Tabs"]]


# ----- the status bar -----------------------------------------------------------------


def test_segmented_bar(qtbot: Any) -> None:
    bar = SegmentedBar()
    qtbot.addWidget(bar)
    bar.grab()  # nothing to draw yet
    bar.start([2, 2])
    for segment in (0, 1, 1, 1, 7):  # one too many, and a segment that does not exist
        bar.advance(segment)
    assert bar.done == [1, 2] and bar.toolTip() == "3 of 4"
    image = bar.grab().toImage()
    ratio = image.width() / bar.width()
    colours = [image.pixelColor(int(x * ratio), 5).name() for x in (10, 100, 120, 210)]
    assert colours[0] == colours[2] == colours[3] != colours[1]


def test_status_bar_follows_the_jobs(window: MainWindow, qtbot: Any) -> None:
    gate = threading.Event()

    def work(progress: Any, cancel: threading.Event) -> None:
        progress.start("work", [2, 1])
        progress.advance(1)
        gate.wait(10)
        if cancel.is_set():
            raise Cancelled("stopped")

    status = window.status
    assert not status.job.isVisible() and not status.cancel.isVisible()
    window.jobs.submit("First", work)
    window.jobs.submit("Second", lambda progress, cancel: None)
    qtbot.waitUntil(lambda: status.progress.done == [0, 1], timeout=10000)
    assert status.job.text() == "First (1 waiting)" and status.cancel.isVisible()
    status.cancel.click()
    assert status.job.text().startswith("Cancelling First") and not status.cancel.isEnabled()
    gate.set()
    _idle(window, qtbot)
    assert not status.job.isVisible() and not status.progress.isVisible()


def test_status_bar_shows_the_cursor(window: MainWindow, frames: list[Path]) -> None:
    viewer = window.display(frames[:1], "frame0")
    viewer._motion(None, None, 2.0, 3.0)
    assert window.status.cursor.text() == "x 2.0  y 3.0 (0-based)   1"
    window.add_window(QtWidgets.QLabel("x"), "x")  # another window: no position
    assert window.status.cursor.text() == ""


def test_status_bar_follows_the_viewer_where_the_mouse_was(window: MainWindow, frames: list[Path]) -> None:
    first, second = (window.display(frames, title) for title in ("first", "second"))
    first._motion(None, None, 2.0, 3.0)
    first.step(1)
    assert window.status.cursor.text() == "x 2.0  y 3.0 (0-based)   2"
    second._motion(None, None, 1.0, 1.0)
    first.step(1)  # as when it plays in the background
    assert first.ui.valueValue.text() == "3" and window.status.cursor.text() == "x 1.0  y 1.0 (0-based)   1"
    window.add_window(QtWidgets.QLabel("x"), "x")
    second.step(1)
    assert second.ui.valueValue.text() == "2" and window.status.cursor.text() == ""


# ----- BaseForm -----------------------------------------------------------------------


def test_form_opens_once_and_follows_the_tree(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    form = window.open_once(AddForm, "Add")
    assert window.open_once(AddForm, "Add") is form and len(window.ui.mdi.subWindowList()) == 1
    assert not form.ui.runButton.isEnabled() and "select files" in form.ui.summary.text()
    assert form.run() is None and "select files or a group" in _messages(window)
    dialog = window.import_files(frames)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    group = window.files.groups()[0]
    window.files.tree.setCurrentItem(group)
    assert form.ui.runButton.isEnabled() and form.ui.summary.text() == "applies to all 3 image(s) of Group 1"
    window.files.tree.setCurrentItem(group.child(1))
    assert form.ui.summary.text() == "applies to 1 image(s)"


def test_form_in_place_asks_once_then_refreshes(loaded: MainWindow, qtbot: Any, frames: list[Path],
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    answers, asked = [(False, False), (True, False)], []

    def confirm(form: AddForm, text: str) -> tuple[bool, bool]:
        asked.append(text)
        return answers.pop(0)

    monkeypatch.setattr(AddForm, "confirm", confirm)
    viewer = loaded.display(frames, "all")
    form = loaded.open_once(AddForm, "Add")
    assert form.run() is None and "nothing to add" in _messages(loaded) and not asked  # refused before asking
    form.number.setValue(10)
    assert form.run() is None and fits.getdata(frames[0])[0, 0] == 1  # said no
    for expected in (11, 21):
        assert form.run() is not None
        assert form.busy() and form.run() is None and not form.ui.runButton.isEnabled()
        _idle(loaded, qtbot)
        assert fits.getdata(frames[0])[0, 0] == expected
        assert loaded.files.stats(loaded.files.groups()[0].child(0))["mean"] == pytest.approx(expected)
        assert viewer.frame is not None and viewer.frame.data[0, 0] == expected
    assert len(asked) == 2 and "3 file(s)" in asked[0]  # no, yes, then not asked again
    assert config.get("operations.arithmetic.default_value") == 10 and form.ui.runButton.isEnabled()


def test_form_dont_ask_again(loaded: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def press(box: QtWidgets.QMessageBox) -> int:
        check = box.checkBox()
        assert check is not None
        check.setChecked(True)
        return int(QtWidgets.QMessageBox.StandardButton.Yes)

    monkeypatch.setattr(QtWidgets.QMessageBox, "exec", press)
    form = loaded.open_once(AddForm, "Add")
    form.number.setValue(1)
    form.run()
    _idle(loaded, qtbot)
    assert config.get("gui.confirm_in_place") is False
    form.confirmed = False
    monkeypatch.setattr(AddForm, "confirm", lambda form, text: pytest.fail("asked again"))
    form.run()
    _idle(loaded, qtbot)


def test_settings_that_cannot_be_stored_give_a_message(loaded: MainWindow, qtbot: Any, frames: list[Path],
                                                       cannot_store: None, monkeypatch: pytest.MonkeyPatch) -> None:
    loaded.ui.actionTabs.setChecked(True)
    assert loaded.ui.mdi.viewMode() == QtWidgets.QMdiArea.ViewMode.TabbedView
    assert _messages(loaded).count("The settings cannot be stored: ") == 1
    monkeypatch.setattr(AddForm, "confirm", lambda form, text: (True, True))  # yes, and don't ask again
    form = loaded.open_once(AddForm, "Add")
    form.number.setValue(5)
    assert form.run() is not None
    _idle(loaded, qtbot)
    assert fits.getdata(frames[0])[0, 0] == 6 and _messages(loaded).count("The settings cannot be stored: ") == 3
    assert config.get("gui.confirm_in_place") is True and config.get("operations.arithmetic.default_value") == 0


def test_form_saves_to_a_folder(loaded: MainWindow, qtbot: Any, frames: list[Path], tmp_path: Path,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    form = loaded.open_once(AddForm, "Add")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getExistingDirectory", lambda *args: str(out))
    form.ui.browseButton.click()
    form.number.setValue(5)
    form.ui.runButton.click()
    _idle(loaded, qtbot)
    assert fits.getdata(frames[0])[0, 0] == 1 and fits.getdata(out / "frame0.fits")[0, 0] == 6
    made = loaded.files.group("Add · out")
    assert loaded.files.paths(made) == [out / path.name for path in frames]
    assert loaded.files.stats(made.child(2))["mean"] == pytest.approx(8)


def test_form_asks_before_it_replaces_files(loaded: MainWindow, qtbot: Any, frames: list[Path], tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    out.mkdir()
    for path in frames[1:]:
        fits.PrimaryHDU(np.zeros((6, 8), dtype=np.float32)).writeto(out / path.name)
    before = {path.name: path.read_bytes() for path in out.iterdir()}
    viewer = loaded.display([out / frames[1].name], "old")
    form = loaded.open_once(AddForm, "Add")
    form.ui.folder.setText(str(out))
    asked: list[str] = []
    answers = [False, True, True, True]
    monkeypatch.setattr(form, "ask", lambda question: asked.append(question) or answers.pop(0))
    monkeypatch.setattr(form, "confirm", lambda text: pytest.fail("the files themselves are not changed"))
    assert form.run() is None and "nothing to add" in _messages(loaded) and not asked  # refused before asking
    form.number.setValue(5)
    assert form.run() is None  # said no
    form.fail_after = RuntimeError("disk full")  # all three were written by then
    form.run()
    _idle(loaded, qtbot)
    assert "Add failed: disk full" in _messages(loaded)
    form.fail_after = Cancelled("cancelled")
    form.run()
    _idle(loaded, qtbot)
    assert "Add: cancelled; no file was replaced" in _messages(loaded)
    assert {path.name: path.read_bytes() for path in out.iterdir()} == before
    form.fail_after = None
    form.run()
    _idle(loaded, qtbot)
    assert asked == [f"2 of the files exist in {out}. Replace them?"] * 4
    assert [fits.getdata(out / path.name)[0, 0] for path in frames] == [6, 7, 8] and len(list(out.iterdir())) == 3
    assert loaded.files.paths(loaded.files.group("Add · out")) == [out / path.name for path in frames]
    assert viewer.frame is not None and viewer.frame.data[0, 0] == 7


def test_form_does_not_replace_a_file_that_came_later(loaded: MainWindow, qtbot: Any, frames: list[Path],
                                                      tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    form = loaded.open_once(AddForm, "Add")
    monkeypatch.setattr(form, "ask", lambda question: pytest.fail("asked"))
    form.ui.folder.setText(str(out))
    form.number.setValue(5)
    form.gate = threading.Event()
    form.run()
    out.mkdir()
    (out / frames[2].name).write_bytes(b"mine")
    form.gate.set()
    _idle(loaded, qtbot)
    assert _messages(loaded).endswith(f"Add failed: {out / frames[2].name} exists")  # no advice for a script
    assert [path.read_bytes() for path in out.iterdir()] == [b"mine"]


def test_errors_are_in_the_words_of_the_window(window: MainWindow, tmp_path: Path) -> None:
    packed = tmp_path / "a.fits.bz2"
    fits.writeto(packed, np.ones((4, 4), np.int16))

    def said(function: Any, *arguments: Any) -> str:
        with pytest.raises(Exception) as raised:  # noqa: PT011
            function(*arguments)
        return error_text(raised.value)

    assert said(Checker.overwrite, [packed], False) == f"{packed} exists"
    corrected = said(Checker.not_corrected, {"FLATCOR": "done"}, "FLATCOR", "flat", False)
    assert corrected == ("the image is already flat corrected (FLATCOR = 'done'); "
                         "tick “Correct again” to correct it again")
    assert said(Checker.resampling, "sinc", "wrap", False).endswith(
        "'spline3', or tick “As IRAF (exact pixels, slower)”")
    assert said(Fits.from_path(packed).hedit, "A", 1) == (
        f"{packed.name}: a bzip2 file cannot be edited in place; write a copy")
    images = FitsArray([Fits.from_path(packed)])
    assert said(images.ccdproc, images[0]).endswith("leave it out, or write copies")
    assert said(Fits.from_path(packed).shift_time, 1) == f"{packed}: the header has no 'DATE-OBS' keyword"  # no quotes
    assert error_text(RuntimeError()) == "RuntimeError"
    for tool, field in (("CCDProc", "force"), ("Shift", "matchIraf")):  # the fields have these names
        window.tools[tool].trigger()
        (box,) = [box for box in window.ui.mdi.findChildren(QtWidgets.QCheckBox) if box.objectName() == field]
        assert any(f"“{box.text()}”" in words for words in WORDS.values())


def test_form_errors_cancel_and_closing(loaded: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AddForm, "confirm", lambda form, text: (True, False))
    form = loaded.open_once(AddForm, "Add")
    form.number.setValue(1)
    form.fail = RuntimeError("disk full")
    form.run()
    _idle(loaded, qtbot)
    assert "Add failed: disk full" in _messages(loaded)
    form.fail, form.gate = None, threading.Event()
    form.run()
    loaded.ui.mdi.closeAllSubWindows()  # its result needs the form: it stays
    assert len(loaded.ui.mdi.subWindowList()) == 1 and "cancel it before closing" in _messages(loaded)
    qtbot.waitUntil(lambda: loaded.jobs.current is not None, timeout=10000)
    loaded.status.cancel.click()
    form.gate.set()
    _idle(loaded, qtbot)
    assert "Add: cancelled; the files already finished are kept" in _messages(loaded)
    loaded.ui.mdi.closeAllSubWindows()
    assert loaded.ui.mdi.subWindowList() == []


def test_form_with_a_table(loaded: MainWindow, qtbot: Any) -> None:
    form = loaded.open_once(MeanForm, "Means")
    assert not form.ui.outputRow.isVisible()
    form.ui.folder.setText("/nowhere")  # hidden, so not used
    form.run()
    _idle(loaded, qtbot)
    assert list(form.result["mean"]) == [1, 2, 3]


def test_operation_is_the_forms_own(window: MainWindow) -> None:
    form = window.open_once(BaseForm, "Base")
    with pytest.raises(NotImplementedError):
        form.operation()


def test_added_files_that_cannot_be_read(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    assert window.add_files([], "none") is None
    window.add_files([tmp_path / "gone.fits"], "gone")
    _idle(window, qtbot)
    assert window.files.groups() == [] and "gone.fits" in _messages(window)


def test_fields(qtbot: Any, window: MainWindow) -> None:
    combo = QtWidgets.QComboBox(window)
    combo.addItems(["a", "b"])
    for widget, value in [(combo, 1), (QtWidgets.QCheckBox(window), True), (QtWidgets.QSpinBox(window), 7),
                          (QtWidgets.QDoubleSpinBox(window), 2.5), (QtWidgets.QLineEdit(window), "text")]:
        set_field(widget, value)
        assert field_value(widget) == value
    with pytest.raises(TypeError):
        field_value(QtWidgets.QLabel(window))
    with pytest.raises(TypeError):
        set_field(QtWidgets.QLabel(window), 1)


@pytest.mark.parametrize("odd", [{int: 10 ** 12, float: float("inf")}, {}], ids=["huge numbers", "text"])
def test_every_tool_opens_whatever_the_settings_file_holds(window: MainWindow, monkeypatch: pytest.MonkeyPatch,
                                                           caplog: pytest.LogCaptureFixture,
                                                           odd: dict[type, float]) -> None:
    """Numbers that no field can hold, and text in place of numbers and lists: slips made by hand."""
    def spoilt(tree: dict[str, Any]) -> dict[str, Any]:
        return {key: spoilt(value) if isinstance(value, dict) else odd.get(type(value), "ödd")
                for key, value in tree.items()}

    monkeypatch.setattr(type(config), "_astropy_sites", staticmethod(lambda: ["TUG"]))
    config.set("workers", 1)
    (config.folder / SETTINGS_FILE).write_text(json.dumps(spoilt(DEFAULT_SETTINGS)))
    settings.restore_window(window)  # as when MYRaf starts
    for tool in (tool for tools in GROUPS.values() for tool in tools):
        tool.open(window)
    assert len(window.ui.mdi.subWindowList()) == sum(map(len, GROUPS.values()))
    assert "not used" in caplog.text


def test_tool_icons_take_the_text_colour(window: MainWindow) -> None:
    from myrafgui import style

    image = style.tool_icon("geometry.svg").pixmap(24, 24).toImage()
    lit = [QtGui.QColor(image.pixelColor(x, y)) for x in range(24) for y in range(24)
           if image.pixelColor(x, y).alpha() > 250]
    assert lit and all(colour.name() == style.colours().text for colour in lit)
