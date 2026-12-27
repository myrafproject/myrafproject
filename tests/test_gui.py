"""Phase 7a: the bare window (MDI area, file tree, Import files), themes, logging, jobs and the Ui_* check."""

import gc
import logging
import re
import shutil
import subprocess
import sys
import threading
import weakref
from fnmatch import fnmatch
from importlib import resources
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from myrafgui import app, filetree, groupby, importing, settings, style  # noqa: E402
from myrafgui.filetree import STATS, Imported, format_value  # noqa: E402
from myrafgui.jobs import Job, for_each  # noqa: E402
from myrafgui.main_window import MainWindow, icon  # noqa: E402
from myrafgui.widgets import FITS_FILES, Toaster  # noqa: E402
from myraflib.config import config  # noqa: E402
from myraflib.errors import Cancelled  # noqa: E402
from myraflib.fits import Fits  # noqa: E402


@pytest.fixture
def window(qtbot: Any) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    return main


@pytest.fixture
def frames(tmp_path: Path) -> list[Path]:
    """Four small files: V, R, V, R, with exposures 10, 10, 20, 20."""
    paths = []
    for index, (band, exposure) in enumerate([("V", 10), ("R", 10), ("V", 20), ("R", 20)]):
        path = tmp_path / f"frame{index}.fits"
        header = fits.Header({"FILTER": band, "EXPTIME": exposure, "OBSERVER": "me"})
        fits.PrimaryHDU(np.full((6, 8), index + 1, dtype=np.float32), header).writeto(path)
        paths.append(path)
    return paths


def _import(window: MainWindow, qtbot: Any, paths: list[Path]) -> importing.ImportDialog:
    dialog = window.import_files(paths)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    return dialog


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


# ----- the window ---------------------------------------------------------------------


def test_window(window: MainWindow) -> None:
    assert "MYRaf" in window.windowTitle() and not window.windowIcon().isNull()
    assert window.ui.fileTree.isHeaderHidden()  # no Name / Value header
    title = window.ui.dockFiles.titleBarWidget()
    assert title is not None and title.sizeHint().height() <= 0  # no "Files" title bar
    assert window.ui.mdi is window.centralWidget() and window.ui.dockFiles.isVisible()


def test_window_layout_is_saved_and_restored(qtbot: Any) -> None:
    first = app.create_window()
    qtbot.addWidget(first)
    first.close()
    assert config.get("gui.geometry") and config.get("gui.state")
    second = app.create_window()
    qtbot.addWidget(second)
    assert settings.restore_window(second)


def test_add_window(window: MainWindow) -> None:
    sub = window.add_window(QtWidgets.QLabel("x"), "A window")
    assert sub.windowTitle() == "A window" and window.ui.mdi.subWindowList() == [sub]


def test_import_dialog_cancelled_by_the_user(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileNames", lambda *args: ([], ""))
    window.ui.actionImport.trigger()
    assert window.files.groups() == []


# ----- importing ----------------------------------------------------------------------


def test_import_makes_a_group_with_stats(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    dialog = _import(window, qtbot, frames)
    assert dialog.windowModality() == QtCore.Qt.WindowModality.WindowModal
    assert not dialog.isVisible() and dialog.maximum() == 4 and not dialog.wasCanceled()
    (group,) = window.files.groups()
    assert group.text(0) == "Group 1 (4)" and window.files.name(group) == "Group 1"
    assert window.files.paths(group) == frames
    first = group.child(0)
    assert group.isFirstColumnSpanned() and first.isFirstColumnSpanned()
    assert first.text(0) == "frame0.fits" and first.toolTip(0) == str(frames[0])
    assert [first.child(index).text(0) for index in range(first.childCount())] == list(STATS)
    assert window.files.stats(first)["mean"] == pytest.approx(1.0)
    assert first.child(0).text(1) == "48"  # npix
    _import(window, qtbot, frames[:1])
    assert [group.text(0) for group in window.files.groups()] == ["Group 1 (4)", "Group 2 (1)"]


def test_import_through_the_menu(window: MainWindow, qtbot: Any, frames: list[Path],
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileNames", lambda *args: ([str(frames[0])], ""))
    window.ui.actionImport.trigger()
    qtbot.waitUntil(lambda: len(window.files.groups()) == 1, timeout=10000)


def test_import_reports_unreadable_files(window: MainWindow, qtbot: Any, frames: list[Path],
                                         tmp_path: Path) -> None:
    bad = tmp_path / "bad.fits"
    bad.write_text("not a fits file")
    _import(window, qtbot, [frames[0], bad])
    assert window.files.groups()[0].childCount() == 1
    assert "1 file(s) could not be read: bad.fits" in _messages(window)


def test_import_with_nothing_readable(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    bad = [tmp_path / f"bad{index}.fits" for index in range(5)]
    for path in bad:
        path.write_text("no")
    _import(window, qtbot, bad)
    assert window.files.groups() == []
    assert "and 2 more" in _messages(window)


def test_cancel_keeps_what_was_imported(window: MainWindow, qtbot: Any, frames: list[Path],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    gate, calls = threading.Event(), []
    original = Fits.from_path

    def slow(path: Any, hdu: Any = None) -> Fits:
        calls.append(path)
        if len(calls) == 2:
            gate.wait(10)  # the second file is being read when Cancel is pressed
        return original(path, hdu)

    monkeypatch.setattr(importing.Fits, "from_path", staticmethod(slow))
    dialog = window.import_files(frames)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.value() == 1 and len(calls) == 2, timeout=10000)
    dialog.findChild(QtWidgets.QPushButton).click()  # Cancel
    assert dialog.labelText() == "Cancelling…" and dialog.isVisible()
    gate.set()
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    assert dialog.result_ is not None and dialog.result_.cancelled
    assert window.files.groups()[0].childCount() == 2
    assert "Cancelled: imported 2 of 4 files" in _messages(window)


def test_an_import_waits_while_the_window_is_used(window: MainWindow, qtbot: Any, frames: list[Path],
                                                  long_job: Any) -> None:
    end = long_job(window)
    dialog = window.import_files(frames)
    assert dialog is not None and dialog.isVisible() and QtWidgets.QApplication.activeModalWidget() is None
    assert dialog.labelText() == "Importing 4 files…\nWaiting until “A long job” is done."
    end.set()
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    assert dialog.labelText() == "Importing 4 files…" and not dialog.isVisible()
    assert [group.childCount() for group in window.files.groups()] == [4]


def test_an_import_that_waits_is_cancelled_at_once(window: MainWindow, qtbot: Any, frames: list[Path],
                                                   long_job: Any) -> None:
    end = long_job(window)
    dialog, next_ = window.import_files(frames), window.import_files(frames[:1])
    assert dialog is not None and next_ is not None and window.status.job.text() == "A long job (2 waiting)"
    dialog.findChild(QtWidgets.QPushButton).click()  # Cancel
    assert dialog.ended and not dialog.isVisible() and "Cancelled: imported 0 of 4 files" in _messages(window)
    assert window.status.job.text() == "A long job (1 waiting)"
    assert window.jobs.current is not None and not window.jobs.current.cancel.is_set()
    end.set()
    qtbot.waitUntil(lambda: next_.result_ is not None, timeout=10000)  # the others are not touched
    assert [group.childCount() for group in window.files.groups()] == [1]


def test_read_files_alone(frames: list[Path]) -> None:
    class Quiet:
        def start(self, desc: str, sizes: list[int]) -> None:
            self.sizes = sizes

        def advance(self, segment: int) -> None: ...

        def close(self) -> None: ...

    stop = threading.Event()
    result = importing.read_files(frames, Quiet(), stop)  # type: ignore[arg-type]
    assert len(result.entries) == 4 and not result.cancelled
    stop.set()
    assert importing.read_files(frames, Quiet(), stop).cancelled  # type: ignore[arg-type]


def test_for_each() -> None:
    """The progress is closed also after an error, and nothing is left out when Cancel comes with the last one."""
    class Record:
        def __init__(self) -> None:
            self.said: list[Any] = []

        def start(self, desc: str, sizes: list[int]) -> None:
            self.said.append((desc, sizes))

        def advance(self, segment: int) -> None:
            self.said.append(segment)

        def close(self) -> None:
            self.said.append("closed")

    done: list[int] = []
    for last, wanted, cancelled in ((9, [1, 2, 3], False), (3, [1, 2, 3], False), (2, [1, 2], True)):
        record, stop = Record(), threading.Event()
        done.clear()

        def work(item: int, last: int = last, stop: threading.Event = stop) -> None:
            done.append(item)
            if item == last:
                stop.set()

        assert for_each("Work", [1, 2, 3], work, record, stop) is cancelled  # type: ignore[arg-type]
        assert done == wanted and record.said == [("Work", [3]), *[0] * len(wanted), "closed"]
    record = Record()
    with pytest.raises(ZeroDivisionError):
        for_each("Work", [0], lambda item: 1 / item, record, threading.Event())  # type: ignore[arg-type]
    assert record.said == [("Work", [1]), "closed"]


def test_every_dialog_offers_the_same_files(window: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    offered = []

    def choose(parent: Any, title: str, start: str, files: str, **options: Any) -> tuple[Any, str]:
        offered.append(files)
        return "", ""

    for name in ("getOpenFileName", "getOpenFileNames", "getSaveFileName"):
        monkeypatch.setattr(QtWidgets.QFileDialog, name, choose)
    window.import_files()
    importer: Any = window.open_tool("Import pictures, video or cube")
    importer.form.kind.setCurrentIndex(2)
    importer.choose()
    ccdproc: Any = window.open_tool("CCDProc")
    ccdproc.zero.browse()
    combine: Any = window.open_tool("Combine")
    combine.ui.browseButton.click()
    assert offered == [FITS_FILES] * 4
    for name in ("a.fits", "a.fit", "a.fts", "a.fits.gz", "a.fit.bz2", "a.fts.fz", "a.gz"):
        assert any(fnmatch(name, pattern) for pattern in re.findall(r"\*\.\w+", FITS_FILES)), name


def test_a_failing_import_job_is_reported(window: MainWindow, qtbot: Any, frames: list[Path],
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any) -> None:
        raise RuntimeError("disk gone")

    monkeypatch.setattr(importing, "read_files", broken)
    dialog = window.import_files(frames)
    assert dialog is not None
    qtbot.waitUntil(lambda: "Import failed: disk gone" in _messages(window), timeout=10000)


# ----- the file tree ------------------------------------------------------------------


def test_rename_group_keeps_the_count(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    _import(window, qtbot, frames)
    group = window.files.groups()[0]
    group.setSelected(True)
    window.files.rename()
    editor = window.ui.fileTree.findChild(QtWidgets.QLineEdit)
    assert editor is not None and editor.text() == "Group 1"  # the name only, without "(4)"
    editor.setText("Science")
    qtbot.keyClick(editor, QtCore.Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: group.text(0) == "Science (4)", timeout=5000)
    assert window.ui.mdi.subWindowList() == []  # Enter ended the renaming; it did not also Display the group
    assert group.text(0) == "Science (4)" and window.files.group("Science") is group
    group.setText(0, "  ")  # an empty name is not kept
    assert window.files.name(group).startswith("Group ") and group.text(0).endswith("(4)")
    with pytest.raises(KeyError):
        window.files.group("Nothing")
    window.ui.fileTree.clearSelection()
    window.files.rename()  # nothing selected: nothing happens


def test_merge_groups(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    _import(window, qtbot, frames[:2])
    _import(window, qtbot, frames[1:])
    first, second = window.files.groups()
    assert window.files.merge([first]) is None
    assert "two or more groups" in _messages(window)
    first.setSelected(True)
    second.setSelected(True)
    window.files.merge_action.trigger()
    (merged,) = window.files.groups()
    assert merged is first and window.files.paths(merged) == frames and merged.text(0) == "Group 1 (4)"
    assert all(merged.child(index).isFirstColumnSpanned() for index in range(4))
    assert window.files.stats(merged.child(3))["mean"] == pytest.approx(4.0)


def test_the_merged_group_is_selected_while_ctrl_is_held(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    for paths in (frames[:2], frames[2:]):
        _import(window, qtbot, paths)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow, timeout=5000)
    window.ui.fileTree.setFocus()
    groups = window.files.groups()
    for group in groups:
        group.setSelected(True)
    qtbot.keyClick(window.ui.fileTree, QtCore.Qt.Key.Key_M, QtCore.Qt.KeyboardModifier.ControlModifier)
    assert window.files.groups() == groups[:1] == window.files.selected_groups()
    window.files.rename()  # Ctrl is held still
    assert window.files.selected_groups() == groups[:1]


def test_no_key_is_held() -> None:
    assert not QtWidgets.QApplication.keyboardModifiers()  # the test before this one has pressed Ctrl


def test_group_by_replaces_the_group(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    _import(window, qtbot, frames)
    _import(window, qtbot, frames[:1])
    window.files.groups()[0].setText(0, "Night")
    made = window.files.group_by(window.files.groups()[0], "FILTER")
    assert [group.text(0) for group in window.files.groups()] == ["Night · V (2)", "Night · R (2)", "Group 2 (1)"]
    assert made == window.files.groups()[:2]
    assert window.files.paths(made[0]) == [frames[0], frames[2]]
    assert window.files.stats(made[1].child(1))["mean"] == pytest.approx(4.0)
    missing = window.files.group_by(window.files.groups()[2], ["OBJECT"])
    assert missing[0].text(0) == "Group 2 · no OBJECT (1)"


def test_group_by_several_keywords(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    _import(window, qtbot, frames)
    made = window.files.group_by(window.files.groups()[0], ["EXPTIME", "FILTER"])
    assert [group.text(0) for group in made] == ["Group 1 · 10 · V (1)", "Group 1 · 10 · R (1)",
                                                 "Group 1 · 20 · V (1)", "Group 1 · 20 · R (1)"]


def test_group_by_dialog_reads_headers_then_asks(window: MainWindow, qtbot: Any, frames: list[Path],
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    _import(window, qtbot, frames)
    assert window.files.ask_group_by() is None and "Select one group" in _messages(window)
    seen = []

    def answer(dialog: groupby.GroupByDialog) -> int:
        texts = [dialog.picker.ui.keys.item(index).text() for index in range(dialog.picker.ui.keys.count())]
        seen.append(texts)
        dialog.picker.tick("FILTER", "EXPTIME")
        return QtWidgets.QDialog.DialogCode.Accepted

    monkeypatch.setattr(groupby.GroupByDialog, "exec", answer)
    window.files.groups()[0].setSelected(True)
    window.files.group_by_action.trigger()
    qtbot.waitUntil(lambda: len(window.files.groups()) == 4, timeout=10000)
    texts = seen[0]
    assert texts.index("FILTER    2 values") < texts.index("OBSERVER    1 value")  # one value only: last
    assert window.files.name(window.files.groups()[0]) == "Group 1 · V · 10"  # in ticking order
    qtbot.waitUntil(lambda: not window.findChildren(groupby.GroupByDialog), timeout=10000)  # it held every header


def test_group_by_dialog(qtbot: Any, frames: list[Path]) -> None:
    headers = [groupby.read_header(path) for path in frames]
    assert "COMMENT" not in headers[0] and headers[0]["FILTER"] == "V"
    assert groupby.value_counts(headers)["EXPTIME"] == 2
    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    dialog = groupby.GroupByDialog(parent, headers)
    assert not dialog.ok.isEnabled() and "Tick" in dialog.ui.summary.text()
    dialog.picker.tick("FILTER")
    assert dialog.chosen() == ["FILTER"] and dialog.ui.summary.text() == "Makes 2 groups"
    dialog.picker.tick("EXPTIME")
    assert dialog.chosen() == ["FILTER", "EXPTIME"] and dialog.ui.summary.text() == "Makes 4 groups"
    dialog.picker.ui.order.setCurrentRow(1)
    dialog.picker.ui.up.click()
    assert dialog.chosen() == ["EXPTIME", "FILTER"]
    dialog.picker.ui.up.click()  # already first: nothing moves
    dialog.picker.ui.down.click()
    assert dialog.chosen() == ["FILTER", "EXPTIME"]
    dialog.picker.ui.keys.item(0).setCheckState(QtCore.Qt.CheckState.Unchecked)
    assert len(dialog.chosen()) == 1
    dialog.picker.ui.search.setText("filt")
    hidden = [dialog.picker.ui.keys.item(index).isHidden() for index in range(dialog.picker.ui.keys.count())]
    assert hidden.count(False) == 1
    assert dialog.ok.text() == "Group" and dialog.ok.isEnabled()


def test_group_by_split_with_odd_values() -> None:
    headers = [{"A": [1]}, {"A": [1]}, {}]
    assert groupby.split(headers, ["A"]) == {("[1]",): [0, 1], (None,): [2]}


def test_group_by_cancel_and_errors(window: MainWindow, qtbot: Any, frames: list[Path],
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    empty = window.files.add_group([])
    empty.setSelected(True)
    assert window.files.ask_group_by() is None and "has no files" in _messages(window)
    _import(window, qtbot, frames)
    group = window.files.groups()[1]
    window.ui.fileTree.clearSelection()
    group.setSelected(True)
    monkeypatch.setattr(groupby.GroupByDialog, "exec", lambda dialog: QtWidgets.QDialog.DialogCode.Rejected)
    dialog = window.files.ask_group_by()
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.ended, timeout=10000)
    assert window.files.groups()[1] is group  # rejected: nothing changes
    qtbot.waitUntil(lambda: not window.findChildren(groupby.GroupByDialog), timeout=10000)
    frames[1].unlink()
    dialog = window.files.ask_group_by()
    assert dialog is not None
    qtbot.waitUntil(lambda: "Group by:" in _messages(window), timeout=10000)
    assert window.files.group_by(group, "FILTER") == []
    assert "Group by FILTER" in _messages(window) and window.files.groups()[1] is group


def test_group_by_cancelled_while_reading(window: MainWindow, qtbot: Any, frames: list[Path],
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    _import(window, qtbot, frames)
    gate = threading.Event()
    original = groupby.read_header

    def slow(path: Path) -> dict[str, Any]:
        gate.wait(10)
        return original(path)

    monkeypatch.setattr(groupby, "read_header", slow)
    window.files.groups()[0].setSelected(True)
    dialog = window.files.ask_group_by()
    assert dialog is not None
    dialog.findChild(QtWidgets.QPushButton).click()  # Cancel
    gate.set()
    qtbot.waitUntil(lambda: "Group by cancelled" in _messages(window), timeout=10000)
    assert len(window.files.groups()) == 1


@pytest.mark.parametrize("whole", [True, False])
def test_group_by_of_a_group_that_changed_while_it_waited(window: MainWindow, qtbot: Any, frames: list[Path],
                                                          long_job: Any, monkeypatch: pytest.MonkeyPatch,
                                                          whole: bool) -> None:
    _import(window, qtbot, frames)
    (group,) = window.files.groups()
    window.files.tree.setCurrentItem(group)
    end = long_job(window)
    dialog = window.files.ask_group_by()
    assert dialog is not None
    window.files.tree.setCurrentItem(group if whole else group.child(1))
    window.files.remove()
    monkeypatch.setattr(window.files, "choose_keys", lambda *args: pytest.fail("these are the headers of other files"))
    end.set()
    qtbot.waitUntil(lambda: dialog.ended, timeout=10000)
    assert "Group by: the group has changed meanwhile" in _messages(window)
    assert len(window.files.groups()) == (0 if whole else 1)


def test_remove_files_and_groups(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    _import(window, qtbot, frames)
    _import(window, qtbot, frames)
    first, second = window.files.groups()
    first.child(0).setSelected(True)
    window.files.remove_action.trigger()
    assert first.text(0) == "Group 1 (3)" and frames[0].exists()
    window.ui.fileTree.clearSelection()
    second.setSelected(True)
    window.files.remove_group_action.trigger()
    assert window.files.groups() == [first]
    window.ui.fileTree.clearSelection()
    for index in range(first.childCount()):
        first.child(index).setSelected(True)
    window.files.remove()  # every file of the group at once
    assert window.files.groups() == []


def test_selection_rules(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    _import(window, qtbot, frames[:2])
    _import(window, qtbot, frames[2:])
    first, second = window.files.groups()
    first.child(0).setSelected(True)
    first.child(1).setSelected(True)  # files of one group: several at once
    assert len(window.files.selected_files()) == 2
    second.child(0).setSelected(True)  # a file of another group: the other group's files go
    assert window.files.selected_files() == [second.child(0)]
    first.setSelected(True)  # a group: the files go
    assert window.files.selected_files() == [] and window.files.selected_groups() == [first]
    second.child(0).setSelected(True)  # a file: the groups go
    assert window.files.selected_groups() == []
    stat = first.child(0).child(0)
    assert not stat.flags() & QtCore.Qt.ItemFlag.ItemIsSelectable


def _right_click(window: MainWindow, item: Any, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    shown: list[list[str]] = []
    monkeypatch.setattr(window.files, "show_menu", lambda menu, position: shown.append(
        [action.text() for action in menu.actions()]))
    tree = window.ui.fileTree
    if item is not None:
        tree.scrollToItem(item)
    position = tree.visualItemRect(item).center() if item is not None else QtCore.QPoint(5, 5000)
    tree.customContextMenuRequested.emit(position)
    return shown


def test_context_menus(window: MainWindow, qtbot: Any, frames: list[Path], monkeypatch: pytest.MonkeyPatch) -> None:
    _import(window, qtbot, frames[:1])
    group = window.files.groups()[0]
    file = group.child(0)
    file.setExpanded(True)
    # "": the separator
    assert _right_click(window, group, monkeypatch) == [["Rename group", "Merge groups", "Group by…",
                                                        "Remove group", "", "Display", "Edit header…"]]
    assert window.files.selected_groups() == [group]
    assert _right_click(window, file, monkeypatch) == [["Display", "Compare", "Edit header…",
                                                        "Remove from group"]]
    assert window.files.selected_files() == [file]
    assert _right_click(window, file.child(1), monkeypatch) == []  # a statistic: nothing
    assert _right_click(window, None, monkeypatch) == []  # empty space: nothing
    window.files.remove_files_action.trigger()
    assert window.files.groups() == []  # its last file removed: the group goes too


def test_format_value() -> None:
    assert format_value(np.int64(795663)) == "795663"
    assert format_value(3759.0) == "3759"
    assert format_value(9831.481676287574) == "9831.48"
    assert format_value("text") == "text"


def test_add_group_with_a_name(window: MainWindow) -> None:
    group = window.files.add_group([Imported(Path("a.fits"), {"mean": 1.5})], name="Flats")
    assert group.text(0) == "Flats (1)" and group.child(0).child(0).text(1) == "1.5"
    assert filetree.KIND != filetree.PATH


# ----- themes and logging -------------------------------------------------------------


def test_themes(qtbot: Any, caplog: pytest.LogCaptureFixture) -> None:
    names = settings.themes()
    assert names[:4] == ["system", "flat-dark", "flat-light", "myraf"] and "one_dark_two" in names
    qt = QtWidgets.QApplication.instance()
    assert isinstance(qt, QtWidgets.QApplication)
    assert settings.apply_theme() == settings.DEFAULT_THEME == "flat-dark"  # from the gui.theme setting
    assert "QToolButton[linked" in qt.styleSheet()
    assert style.colours() == style.COLOURS["flat-dark"]
    assert settings.apply_theme("flat-light") == "flat-light"
    assert qt.palette().color(QtGui.QPalette.ColorRole.Window).name() == "#fafafa"
    assert settings.apply_theme("myraf") == "myraf"
    assert qt.styleSheet() == ""  # the flat look is gone
    assert settings.apply_theme("system") == "system"
    with caplog.at_level(logging.WARNING):
        assert settings.apply_theme("no such theme") == settings.DEFAULT_THEME
    assert "unknown theme" in caplog.text


def test_flat_style_helpers(qtbot: Any) -> None:
    buttons = [QtWidgets.QToolButton() for _ in range(3)]
    layout = QtWidgets.QHBoxLayout()
    style.link(buttons, layout)
    assert [button.property("linked") for button in buttons] == ["first", "middle", "last"]
    assert layout.spacing() == 0
    style.link(buttons[:1])
    assert buttons[0].property("linked") == "only"
    label = QtWidgets.QLabel()
    style.set_role(label, "dim")
    assert label.property("role") == "dim"
    for name in style.names():
        sheet = style.style_sheet(name)
        assert "{" in sheet and "check.svg" in sheet and style.COLOURS[name].accent in sheet
    assert Path(style.asset("check.svg")).is_file()
    settings.apply_theme("system")
    fallback = style.colours()  # not a flat theme: read from the palette
    assert fallback.window == QtWidgets.QApplication.palette().color(QtGui.QPalette.ColorRole.Window).name()
    assert fallback.hover not in (fallback.window, fallback.text)
    settings.apply_theme("flat-dark")


def test_an_unknown_log_level_counts_as_the_default(caplog: pytest.LogCaptureFixture) -> None:
    config.set("log.level", "chatty")
    try:
        app.apply_log_level()
        assert logging.getLogger("myraflib").level == logging.getLogger("myrafgui").level == logging.INFO
        assert "unknown log level 'CHATTY'" in caplog.text
    finally:
        for name in app.PACKAGES:
            logging.getLogger(name).setLevel(logging.NOTSET)


def test_logging_goes_to_the_settings_folder(config_folder: Path) -> None:
    config.set("log.level", "DEBUG")
    handler = app.setup_logging()
    try:
        logging.getLogger("myrafgui.test").debug("hello log")
        handler.flush()
        assert "hello log" in (config_folder / app.LOG_FILE).read_text()
        assert logging.getLogger("myraflib").level == logging.DEBUG
    finally:
        for name in ("myraflib", "myrafgui"):
            logging.getLogger(name).removeHandler(handler)
            logging.getLogger(name).setLevel(logging.NOTSET)
        handler.close()


def test_without_a_log_file_the_log_goes_to_the_terminal(cannot_store: None,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    handler = app.setup_logging()
    try:
        assert "WARNING myrafgui.app: the log is not kept in a file: " in capsys.readouterr().err
        logging.getLogger("myraflib.test").info("hello log")
        assert "hello log" in capsys.readouterr().err
    finally:
        for name in app.PACKAGES:
            logging.getLogger(name).removeHandler(handler)
            logging.getLogger(name).setLevel(logging.NOTSET)


def test_main_starts_the_window(monkeypatch: pytest.MonkeyPatch, qtbot: Any) -> None:
    shown: list[MainWindow] = []
    frozen: list[int] = []
    monkeypatch.setattr(app, "missing_modules", lambda: [])
    monkeypatch.setattr(app, "setup_logging", lambda: None)
    monkeypatch.setattr(MainWindow, "show", lambda self: shown.append(self))
    monkeypatch.setattr(QtWidgets.QApplication, "exec", staticmethod(lambda: 0))
    monkeypatch.setattr(gc, "freeze", lambda: frozen.append(len(shown)))
    assert app.main() == 0
    assert shown
    assert frozen == [1]  # once the window is there
    qtbot.addWidget(shown[0])


# ----- jobs ---------------------------------------------------------------------------


def test_job_result_arrives_on_the_main_thread(window: MainWindow, qtbot: Any) -> None:
    threads = []

    with qtbot.waitSignal(window.jobs.job_finished, timeout=10000):
        window.jobs.submit("add", lambda progress, cancel: 1 + 1,
                           on_result=lambda result: threads.append(threading.current_thread()))
    assert threads == [threading.main_thread()] and not window.jobs.busy()


def test_job_error_and_cancel(window: MainWindow, qtbot: Any) -> None:
    errors: list[BaseException] = []

    def fail(progress: Any, cancel: Any) -> None:
        raise ValueError("bad value")

    with qtbot.waitSignal(window.jobs.job_finished, timeout=10000):
        window.jobs.submit("fail", fail, on_error=errors.append)
    assert isinstance(errors[0], ValueError)

    cancelled = []

    def stop(progress: Any, cancel: Any) -> None:
        raise Cancelled("stopped")

    with qtbot.waitSignal(window.jobs.job_finished, timeout=10000):
        window.jobs.submit("stop", stop, on_cancelled=lambda: cancelled.append(True))
    assert cancelled


def test_jobs_run_one_at_a_time(window: MainWindow, qtbot: Any) -> None:
    gate, order = threading.Event(), []

    def first(progress: Any, cancel: threading.Event) -> None:
        order.append("first")
        gate.wait(10)
        if cancel.is_set():
            raise Cancelled("stopped")

    with qtbot.waitSignal(window.jobs.job_started, timeout=10000):
        window.jobs.submit("first", first)
    window.jobs.submit("second", lambda progress, cancel: order.append("second"))
    assert window.jobs.busy() and window.jobs.current is not None
    window.jobs.cancel()
    gate.set()
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    assert order == ["first", "second"]


def test_stop_all_drops_waiting_jobs(window: MainWindow, qtbot: Any) -> None:
    gate, ran = threading.Event(), []

    def wait(progress: Any, cancel: threading.Event) -> None:
        gate.wait(10)

    with qtbot.waitSignal(window.jobs.job_started, timeout=10000):
        window.jobs.submit("wait", wait)
    window.jobs.submit("never", lambda progress, cancel: ran.append(True))
    window.jobs.stop_all()
    gate.set()
    assert window.jobs.wait(10000) and not ran


@pytest.mark.parametrize("ending", ["done", "failed", "cancelled", "cancelled while it waits", "dropped"])
def test_a_job_that_has_ended_frees_what_it_was_given(ending: str, window: MainWindow, qtbot: Any, long_job: Any,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """On the main thread, also while somebody still holds the job (issue #191)."""
    monkeypatch.setattr(logging.getLogger("myrafgui.jobs"), "disabled", True)  # pytest keeps the errors in the log

    class Given:
        """Something large."""

    freed: list[threading.Thread] = []
    told: list[str] = []

    def submit() -> Job:
        for_work, for_answer = Given(), Given()
        for given in (for_work, for_answer):
            weakref.finalize(given, lambda: freed.append(threading.current_thread()))

        def work(progress: Any, cancel: threading.Event, given: Given = for_work) -> str:
            progress.start("Working", [1])
            if ending == "cancelled":
                cancel.wait(10)
                raise Cancelled("stopped")
            if ending == "failed":
                raise ValueError("bad value")
            return "result"

        def answer(name: str) -> Any:
            return lambda *result, given=for_answer: told.append(name)

        return window.jobs.submit("work", work, answer("result"), answer("error"), answer("cancelled"),
                                  lambda job: job.reporter.started.connect(answer("progress")))

    waits = ending in ("cancelled while it waits", "dropped")
    end = long_job(window) if waits else None
    job = submit()
    if ending == "cancelled":
        qtbot.waitUntil(lambda: window.jobs.current is job, timeout=10000)
    assert not freed
    if ending == "dropped":
        window.jobs.stop_all()
    elif ending.startswith("cancelled"):
        window.jobs.cancel(job)
    if end is None:
        qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    else:
        assert job.cancel.is_set() and not window.jobs.waiting()  # at once: the long job still runs
        end.set()
    assert freed == [threading.main_thread()] * 2 and job.fn is None
    assert told == {"done": ["progress", "result"], "failed": ["progress", "error"],
                    "cancelled": ["progress", "cancelled"], "cancelled while it waits": ["cancelled"],
                    "dropped": []}[ending]


@pytest.mark.parametrize("stored", [True, False])
def test_closing_stops_a_running_job(qtbot: Any, request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture,
                                     stored: bool) -> None:
    if not stored:
        request.getfixturevalue("cannot_store")
    main = app.create_window()
    qtbot.addWidget(main)
    gate = threading.Event()

    def wait(progress: Any, cancel: threading.Event) -> None:
        while not cancel.is_set():
            gate.wait(0.01)

    with qtbot.waitSignal(main.jobs.job_started, timeout=10000):
        main.jobs.submit("wait", wait)
    assert main.close() and main.jobs.wait(0)
    assert bool(config.get("gui.geometry")) is stored and ("layout is not stored" in caplog.text) is not stored


# ----- widgets, icon and generated modules --------------------------------------------


def test_toaster(window: MainWindow, qtbot: Any) -> None:
    toast = window.show_message("hello", error=True)
    assert toast.isVisible() and toast.label.text() == "hello"
    assert toast.property("role") == "error" and window.show_message("done").property("role") is None
    window.resize(window.width() + 50, window.height())
    qtbot.mouseClick(toast, QtCore.Qt.MouseButton.LeftButton)
    assert not toast.isVisible()


def test_messages_stand_above_each_other(window: MainWindow, qtbot: Any) -> None:
    first, second, third = (window.show_message(text) for text in ("one", "two\nlines", "three"))
    assert first.y() > second.geometry().bottom() and second.y() > third.geometry().bottom()
    place = first.geometry().bottom()
    qtbot.mouseClick(first, QtCore.Qt.MouseButton.LeftButton)
    assert second.geometry().bottom() == place and second.y() > third.geometry().bottom()  # they move down
    height = window.ui.mdi.height()
    window.resize(window.width(), window.height() + 60)
    qtbot.waitUntil(lambda: window.ui.mdi.height() == height + 60, timeout=5000)
    assert second.geometry().bottom() == place + 60 and second.y() > third.geometry().bottom()


def test_icon_loads(qtbot: Any) -> None:
    assert not icon().isNull()


def _uic() -> str | None:
    beside = Path(sys.executable).parent / "pyside6-uic"
    return str(beside) if beside.exists() else shutil.which("pyside6-uic")


def _code(text: str) -> list[str]:
    """The generated code without its comment header (it names the uic version)."""
    return [line for line in text.splitlines() if not line.startswith("#")]


def test_generated_ui_modules_match_their_ui_files(tmp_path: Path) -> None:
    uic = _uic()
    if uic is None:
        pytest.skip("pyside6-uic is not installed")
    folder = resources.files("myrafgui") / "ui"
    ui_files = sorted(entry.name for entry in folder.iterdir() if entry.name.endswith(".ui"))
    assert ui_files
    for name in ui_files:
        with resources.as_file(folder / name) as ui:
            out = tmp_path / f"ui_{name[:-3]}.py"
            subprocess.run([uic, str(ui), "-o", str(out)], check=True)
            committed = (folder / out.name).read_text(encoding="utf-8")
            assert _code(out.read_text(encoding="utf-8")) == _code(committed), (
                f"ui/{out.name} is out of date: run pyside6-uic ui/{name} -o ui/{out.name}")
