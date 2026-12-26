"""Phase 7a: the Hedit window: one file's header, following the file tree; edits the chosen files in place."""

import threading
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtWidgets  # noqa: E402

from myrafgui import app, cards, hedit  # noqa: E402
from myrafgui.hedit import HeditWindow  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.config import config  # noqa: E402


@pytest.fixture
def window(qtbot: Any) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    return main


@pytest.fixture
def frames(tmp_path: Path) -> list[Path]:
    """Four small files: FILTER V, R, V, R; EXPTIME 10, 10, 20, 20; OBJECT only in the first two."""
    paths = []
    for index, (band, exposure) in enumerate([("V", 10), ("R", 10), ("V", 20), ("R", 20)]):
        path = tmp_path / f"frame{index}.fits"
        header = fits.Header({"FILTER": band, "EXPTIME": exposure})
        if index < 2:
            header["OBJECT"] = "M42"
        fits.PrimaryHDU(np.full((6, 8), index + 1, dtype=np.float32), header).writeto(path)
        paths.append(path)
    return paths


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _header(path: Path) -> fits.Header:
    return fits.getheader(path)


def _open(window: MainWindow, qtbot: Any, frames: list[Path], monkeypatch: pytest.MonkeyPatch,
          answer: bool = True) -> HeditWindow:
    """Import the frames, select the group, and open Hedit through the context-menu action."""
    dialog = window.import_files(frames)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    window.files.tree.setCurrentItem(window.files.groups()[0])  # selects the group, shows frame0
    monkeypatch.setattr(HeditWindow, "confirm", lambda editor, text: (answer, False))
    window.files.hedit_action.trigger()
    qtbot.waitUntil(lambda: bool(window.ui.mdi.findChildren(HeditWindow)), timeout=10000)
    (editor,) = window.ui.mdi.findChildren(HeditWindow)
    return editor


def _run(editor: HeditWindow, qtbot: Any, action: Any) -> Any:
    dialog = action()
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.ended, timeout=10000)
    return dialog


def _column(editor: HeditWindow, column: int) -> dict[str, str]:
    table = editor.ui.table
    return {table.item(row, 0).text(): table.item(row, column).text() for row in range(table.rowCount())}


def _click(window: MainWindow, qtbot: Any, editor: HeditWindow, *files: int) -> None:
    """Select files of group 1 (the last one becomes the current, last clicked, file)."""
    tree = window.files.tree
    group = window.files.groups()[0]
    tree.clearSelection()
    for index in files:
        tree.setCurrentItem(group.child(index), 0, QtCore.QItemSelectionModel.SelectionFlag.Select)
    qtbot.waitUntil(lambda: editor.header.path is not None and editor.header.path.name == f"frame{files[-1]}.fits",
                    timeout=5000)


def test_shows_the_last_clicked_file(window: MainWindow, qtbot: Any, frames: list[Path],
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    assert window.ui.mdi.subWindowList()[-1].windowTitle() == "Hedit"
    assert editor.header.path == frames[0]  # the group's first file
    values = _column(editor, 1)
    assert values["OBJECT"] == "M42" and values["FILTER"] == "V" and "COMMENT" not in values
    assert editor.ui.summary.text() == "frame0.fits · applies to all 4 image(s) of Group 1"
    assert "BITPIX" not in values and "NAXIS" not in values  # the pixel array's keywords are left out
    _click(window, qtbot, editor, 1, 3)
    assert _column(editor, 1)["FILTER"] == "R" and "OBJECT" not in _column(editor, 1)
    assert editor.ui.summary.text() == "frame3.fits · applies to 2 image(s)"
    assert window.files.edit_header() is editor  # one window: opening again brings it to the front
    assert len(window.ui.mdi.findChildren(HeditWindow)) == 1


def test_clicking_a_row_fills_the_boxes(window: MainWindow, qtbot: Any, frames: list[Path],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    editor.select("OBJECT")
    assert (editor.ui.key.text(), editor.ui.value.text()) == ("OBJECT", "M42")
    editor.select("OBJECT", "FILTER")  # several: the boxes stay
    assert sorted(editor.selected_keys()) == ["FILTER", "OBJECT"] and editor.ui.deleteButton.isEnabled()
    assert editor.ui.key.text() == "OBJECT"


def test_add_update_the_group_or_the_selected_files(window: MainWindow, qtbot: Any, frames: list[Path],
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    editor.ui.key.setText("gain")
    editor.ui.value.setText("1.5")
    editor.ui.comment.setText("e-/ADU")
    _run(editor, qtbot, editor.save)
    for path in frames:
        assert _header(path)["GAIN"] == 1.5 and _header(path).comments["GAIN"] == "e-/ADU"
    assert _column(editor, 1)["GAIN"] == "1.5" and editor.selected_keys() == ["GAIN"]
    assert _messages(window) == ""  # success says nothing: the table shows it
    _click(window, qtbot, editor, 2)
    editor.ui.key.setText("GAIN")
    editor.ui.value.setText("true")
    editor.ui.value.returnPressed.emit()  # Enter saves too
    qtbot.waitUntil(lambda: _column(editor, 1)["GAIN"] == "true", timeout=10000)
    assert [_header(path)["GAIN"] for path in frames] == [1.5, 1.5, True, 1.5]


def test_nothing_selected_is_refused(window: MainWindow, qtbot: Any, frames: list[Path],
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    window.files.tree.clearSelection()
    qtbot.waitUntil(lambda: "select files or a group" in editor.ui.summary.text(), timeout=5000)
    assert editor.header.path == frames[0]  # still shows the last file
    editor.ui.key.setText("GAIN")
    editor.ui.value.setText("1")
    assert editor.save() is None and "select files or a group in the tree" in _messages(window)
    editor.select("FILTER")
    assert editor.delete() is None
    assert all("GAIN" not in _header(path) and "FILTER" in _header(path) for path in frames)


def test_a_file_that_left_the_list(window: MainWindow, qtbot: Any, frames: list[Path],
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """Hedit goes on showing it, also when it is changed then."""
    editor = _open(window, qtbot, frames, monkeypatch)
    window.files.remove()
    qtbot.waitUntil(lambda: window.files.current_file() is None, timeout=5000)
    fits.setval(frames[0], "FILTER", value="B")
    window.files_changed.emit([frames[0]])
    assert editor.header.path == frames[0] and _column(editor, 1)["FILTER"] == "B"


def test_value_from_another_key(window: MainWindow, qtbot: Any, frames: list[Path],
                                monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    assert editor.ui.source.isHidden() and not editor.ui.value.isHidden()
    editor.ui.fromKey.setChecked(True)
    assert not editor.ui.source.isHidden() and editor.ui.value.isHidden()
    texts = [editor.ui.source.itemText(index) for index in range(editor.ui.source.count())]
    assert "OBJECT = M42" in texts and "FILTER = V" in texts
    editor.ui.source.setCurrentIndex(editor.ui.source.findData("OBJECT"))
    editor.ui.key.setText("TARGET")
    _run(editor, qtbot, editor.save)
    assert [_header(path)["TARGET"] for path in frames] == ["M42", "M42", None, None]  # missing: undefined
    assert editor.ui.source.currentData() == "OBJECT"  # kept after the refresh
    assert _messages(window) == ""
    editor.ui.source.clear()
    assert not editor.ui.saveButton.isEnabled() and editor.save() is None
    assert "Pick the key" in _messages(window)
    editor.ui.fromKey.setChecked(False)
    assert editor.ui.source.isHidden()


def test_layout_and_minimum_size(window: MainWindow, qtbot: Any, frames: list[Path],
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    assert editor.ui.saveButton.text() == "Add/Update" and editor.ui.deleteButton.text() == "Delete"
    assert editor.ui.deleteButton.y() > editor.ui.comment.y() and editor.ui.saveButton.y() > editor.ui.comment.y()
    window.ui.mdi.subWindowList()[-1].resize(50, 50)  # cannot shrink below the minimum
    assert editor.width() >= 480 and editor.height() >= 400


def test_delete_follows_the_selection(window: MainWindow, qtbot: Any, frames: list[Path],
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    assert editor.delete() is None and "Select the keys" in _messages(window)
    _click(window, qtbot, editor, 0, 1)
    editor.select("OBJECT", "EXPTIME")
    _run(editor, qtbot, editor.delete)
    assert ["OBJECT" in _header(path) or "EXPTIME" in _header(path) for path in frames] == [
        False, False, True, True]
    assert "OBJECT" not in _column(editor, 1) and not editor.ui.deleteButton.isEnabled()
    assert "Delete" not in _messages(window)  # success says nothing


def test_a_failing_file_does_not_stop_the_rest(window: MainWindow, qtbot: Any, frames: list[Path],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    original = hedit.Fits.from_path

    def fussy(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name == "frame2.fits":
            raise OSError("locked")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(hedit.Fits, "from_path", staticmethod(fussy))
    editor.ui.key.setText("NAME")
    editor.ui.value.setText("x")
    _run(editor, qtbot, editor.save)
    assert [_header(path).get("NAME") for path in frames] == ["x", "x", None, "x"]
    assert "1 image(s) failed: frame2.fits (locked)" in _messages(window)


def test_refused_keys_and_confirmation(window: MainWindow, qtbot: Any, frames: list[Path],
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch, answer=False)
    editor.ui.key.setText("NAXIS1")
    assert not editor.ui.saveButton.isEnabled() and "describes the stored array" in editor.ui.summary.text()
    assert editor.save() is None and "describes the stored array" in _messages(window)
    editor.ui.key.setText("")
    assert editor.save() is None and "Type a key" in _messages(window)
    editor.ui.key.setText("GAIN")
    editor.ui.value.setText("2")
    assert editor.save() is None  # the user said no
    assert "GAIN" not in _header(frames[0]) and not editor.confirmed


def test_the_question_is_asked_once(window: MainWindow, qtbot: Any, frames: list[Path],
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """A no is no answer for the next time; "Don't ask again" is for every tool, and kept in the settings."""
    editor = _open(window, qtbot, frames, monkeypatch)
    asked: list[str] = []
    answers = [(False, False), (True, False)]
    monkeypatch.setattr(editor, "confirm", lambda text: asked.append(text) or answers.pop(0))
    editor.ui.key.setText("GAIN")
    editor.ui.value.setText("2")
    assert editor.save() is None and "GAIN" not in _header(frames[0])
    _run(editor, qtbot, editor.save)
    _run(editor, qtbot, editor.save)
    assert asked == ["Add/Update GAIN in 4 image(s)? This changes the files themselves."] * 2
    assert config.get("gui.confirm_in_place") is True
    editor.confirmed = False
    monkeypatch.setattr(editor, "confirm", lambda text: (True, True))
    _run(editor, qtbot, editor.save)
    assert config.get("gui.confirm_in_place") is False


def test_no_question_when_the_setting_is_off(window: MainWindow, qtbot: Any, frames: list[Path],
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    config.set("gui.confirm_in_place", False)
    editor = _open(window, qtbot, frames, monkeypatch)
    monkeypatch.setattr(editor, "confirm", lambda text: pytest.fail("asked"))
    editor.select("FILTER")
    _run(editor, qtbot, editor.delete)
    assert not any("FILTER" in _header(path) for path in frames)


def test_cancel_stops_before_the_next_file(window: MainWindow, qtbot: Any, frames: list[Path],
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    gate = threading.Event()
    original = hedit.Fits.from_path

    def slow(path: Any, *args: Any, **kwargs: Any) -> Any:
        gate.wait(10)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(hedit.Fits, "from_path", staticmethod(slow))
    editor.ui.key.setText("GAIN")
    editor.ui.value.setText("3")
    dialog = editor.save()
    assert dialog is not None
    assert not editor.ui.saveButton.isEnabled() and editor.save() is None  # busy
    dialog.findChild(QtWidgets.QPushButton).click()  # Cancel
    gate.set()
    qtbot.waitUntil(lambda: dialog.ended, timeout=10000)
    edited = sum("GAIN" in _header(path) for path in frames)
    assert edited < 4 and "Add/Update GAIN: cancelled" in _messages(window)


def test_an_edit_that_waits(window: MainWindow, qtbot: Any, frames: list[Path], monkeypatch: pytest.MonkeyPatch,
                            long_job: Any) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)
    end = long_job(window)
    editor.ui.key.setText("GAIN")
    editor.ui.value.setText("3")
    dialog = editor.save()
    assert dialog is not None and not dialog.isModal() and editor.save() is None  # one at a time
    dialog.findChild(QtWidgets.QPushButton).click()  # Cancel
    assert dialog.ended and "Add/Update GAIN: cancelled" in _messages(window) and editor.ui.saveButton.isEnabled()

    dialog = editor.save()
    assert dialog is not None and not editor.parentWidget().close()  # the result needs it
    assert "Edit headers is running: cancel it before closing" in _messages(window)
    _click(window, qtbot, editor, 1)  # the edit is of the files that were chosen
    editor.ui.key.setText("NEXT")
    end.set()
    qtbot.waitUntil(lambda: dialog.ended, timeout=10000)
    assert [_header(path)["GAIN"] for path in frames] == [3] * 4
    assert editor.key() == "NEXT" and editor.selected_keys() == []  # what was typed meanwhile stays
    assert editor.parentWidget().close()


def test_job_errors_and_unreadable_files(window: MainWindow, qtbot: Any, frames: list[Path],
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    editor = _open(window, qtbot, frames, monkeypatch)

    def broken(*args: Any) -> Any:
        raise RuntimeError("disk gone")

    monkeypatch.setattr(hedit, "edit_files", broken)
    editor.ui.key.setText("GAIN")
    editor.ui.value.setText("1")
    _run(editor, qtbot, editor.save)
    assert "Add/Update GAIN failed: disk gone" in _messages(window)
    frames[3].unlink()
    _click(window, qtbot, editor, 3)
    assert editor.ui.table.rowCount() == 0 and "Cannot read the header of frame3.fits" in _messages(window)


def test_helpers(frames: list[Path]) -> None:
    assert cards.show_value(True) == "true" and cards.show_value(2.5) == "2.5"
    assert cards.show_value(None) == "" and cards.show_value(fits.card.UNDEFINED) == ""
    result = hedit.edit_files([frames[0], frames[0].with_name("gone.fits")], ["GAIN"], 1, None, False,
                              _Progress(), threading.Event())
    assert len(result.failed) == 1 and cards.read_cards(frames[0])["GAIN"] == (1, "") and not result.cancelled
    frames[1].chmod(0o444)
    result = hedit.edit_files([frames[1]], ["GAIN"], 1, None, False, _Progress(), threading.Event())
    frames[1].chmod(0o644)
    assert result.failed == [(frames[1], f"{frames[1]}: the file is write-protected")]  # Hedit writes no copies
    stop = threading.Event()
    stop.set()
    result = hedit.edit_files(frames, ["GAIN"], 2, None, False, _Progress(), stop)
    assert result.cancelled and not result.failed and cards.read_cards(frames[0])["GAIN"] == (1, "")


class _Progress:
    def start(self, desc: str, sizes: list[int]) -> None:
        pass

    def advance(self, segment: int) -> None:
        pass

    def close(self) -> None:
        pass
