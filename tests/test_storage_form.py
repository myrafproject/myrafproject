"""Phase 7f: Analyze storage (leftover temporary sessions) and the notice about a full disk."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import psutil
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.analyze import StorageForm, local_time  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib import _writing, temp  # noqa: E402
from myraflib.config import config  # noqa: E402
from myraflib.errors import Cancelled  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

DATE = "2026-12-01T10:00:00+00:00"
Batch = tuple[str, int, int]  # the operation, its frames, how many of them finished


@pytest.fixture(autouse=True)
def keep_leftovers() -> None:
    config.set("temp.auto_clean", False)


def _leftover(name: str, *batches: Batch, computer: str = _writing.COMPUTER) -> Path:
    """Make the session folder of a process that is gone; frame N of a batch holds N."""
    pid = 4_000_000
    while psutil.pid_exists(pid):
        pid += 1
    path = temp.folder() / f"myraf-{computer}-{pid}-{name}"
    path.mkdir()
    held = []
    for number, (operation, count, finished) in enumerate(batches, start=1):
        (path / f"batch{number}").mkdir()
        frames = []
        for index in range(1, count + 1):
            file = f"batch{number}/{index:05d}_m51_{index}.fits"
            if index <= finished:
                fits.PrimaryHDU(np.full((4, 5), index, np.float32)).writeto(path / file)
            frames.append({"source": f"m51_{index}.fits", "file": file, "finished": index <= finished})
        held.append({"batch": number, "operation": operation, "date": DATE, "frames": frames})
    if batches:
        (path / temp.MANIFEST).write_text(json.dumps({"computer": "obs-2", "started_at": 0.0, "created": DATE,
                                                      "batches": held}), encoding="utf-8")
    return path


@pytest.fixture
def window(qtbot: Any) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    return main


def _open(window: MainWindow) -> StorageForm:
    window.tools["Analyze storage"].trigger()
    (form,) = window.ui.mdi.findChildren(StorageForm)
    return cast(StorageForm, form)


def _idle(window: MainWindow, qtbot: Any) -> None:
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _texts(item: QtWidgets.QTreeWidgetItem) -> list[str]:
    return [item.text(column) for column in range(5)]


def _buttons(form: StorageForm) -> tuple[bool, bool, bool]:
    """Return whether Restore, Delete and Delete all can be pressed."""
    return form.ui.runButton.isEnabled(), form.form.deleteButton.isEnabled(), form.form.deleteAllButton.isEnabled()


# ----- the list ---------------------------------------------------------------------------


def test_nothing_left(window: MainWindow) -> None:
    form = _open(window)
    assert form.items() == [] and _buttons(form) == (False, False, False)
    assert form.ui.summary.text() == f"no leftover files in {temp.folder()}"
    assert form.run() is None and form.delete() is None and form.delete_all() is None


def test_sessions_and_batches(window: MainWindow) -> None:
    session = temp.session()
    old, solve = _leftover("a", ("ccdproc", 3, 0), ("shift", 3, 2)), _leftover("solve-b")
    form = _open(window)
    rows = {item.text(0): item for item in form.items()}
    assert set(rows) == {session.name, old.name, solve.name}
    assert _texts(rows[old.name])[1:] == [local_time(DATE), temp.size_text(temp._folder_size(old)), "2 of 6",
                                          "leftover"]
    assert _texts(rows[solve.name]) == [solve.name, "", "0 B", "", "leftover"]
    first, second = rows[old.name].child(0), rows[old.name].child(1)
    assert [first.text(0), first.text(3)] == ["batch 1 · ccdproc", "0 of 3"]
    assert [second.text(0), second.text(3)] == ["batch 2 · shift", "2 of 3"]
    assert rows[old.name].isExpanded()

    tree = form.form.sessions
    assert tree.currentItem() is rows[old.name]  # the first leftover
    assert form.ui.summary.text() == "restores 2 frame(s) of batch 2 (shift)" and _buttons(form) == (True, True, True)
    for item, summary, buttons in ((first, "no finished frames to restore", (False, True, True)),
                                   (second, "restores 2 frame(s) of batch 2 (shift)", (True, True, True)),
                                   (rows[solve.name], "no finished frames to restore", (False, True, True)),
                                   (rows[session.name], "in use by a running MYRaf", (False, False, True))):
        tree.setCurrentItem(item)
        assert form.ui.summary.text() == summary and _buttons(form) == buttons
    tree.clearSelection()
    assert form.ui.summary.text() == "select a session" and _buttons(form) == (False, False, True)


def test_a_session_of_another_computer(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    """It can be restored, but not deleted: it may be in use there."""
    held, solve = (_leftover(name, *batches, computer="0badc0de")
                   for name, batches in (("a", [("shift", 3, 2)]), ("solve-b", [])))
    form = _open(window)
    first, second = form.items()
    assert [_texts(item)[-1] for item in (first, second)] == ["other computer"] * 2
    assert form.ui.summary.text() == f"no leftover files in {temp.folder()}" and _buttons(form) == (False, False, False)
    form.form.sessions.setCurrentItem(second)
    assert form.ui.summary.text() == "no finished frames to restore; may be in use on another computer"
    assert _buttons(form) == (False, False, False)
    form.form.sessions.setCurrentItem(first)
    assert form.ui.summary.text() == "restores 2 frame(s) of batch 1 (shift); may be in use on obs-2"
    assert _buttons(form) == (True, False, False) and form.delete() is None and form.delete_all() is None
    form.ui.folder.setText(str(tmp_path / "back"))
    form.ui.runButton.click()
    _idle(window, qtbot)
    assert "Restore: wrote to back: 2 image(s)" in _messages(window) and held.is_dir() and solve.is_dir()


def test_refresh_keeps_the_selection(window: MainWindow, qtbot: Any) -> None:
    _leftover("a", ("shift", 1, 1))
    second = _leftover("b", ("shift", 1, 1))
    form = _open(window)
    form.form.sessions.setCurrentItem(form.items()[1])
    third = _leftover("c", ("shift", 1, 1))
    form.ui.folder.setFocus()
    qtbot.keyClick(form.ui.folder, QtCore.Qt.Key.Key_F5)
    assert len(form.items()) == 3 and (form.session() or {})["session"] == second.name
    temp.clean(third.name)
    form.form.refreshButton.click()
    assert len(form.items()) == 2
    _leftover("d", ("shift", 1, 1))
    assert _open(window) is form and len(form.items()) == 3  # opening it again looks again


def test_dates_that_are_none() -> None:
    assert local_time("") == "" and local_time("soon") == "soon"


def test_the_box_is_the_setting(window: MainWindow) -> None:
    form = _open(window)
    assert not form.form.autoClean.isChecked()
    form.form.autoClean.click()
    assert config.get("temp.auto_clean") is True
    form.form.autoClean.click()
    assert config.get("temp.auto_clean") is False


# ----- restoring ----------------------------------------------------------------------------


def test_restore(window: MainWindow, qtbot: Any, tmp_path: Path) -> None:
    old = _leftover("a", ("ccdproc", 2, 1), ("shift", 3, 2))
    form = _open(window)
    form.ui.runButton.click()
    assert "Analyze storage: choose a folder for the restored frames" in _messages(window)
    form.ui.folder.setText(str(tmp_path / "back"))
    form.ui.runButton.click()
    _idle(window, qtbot)
    (group,) = window.files.groups()
    made = [tmp_path / "back" / "m51_1.fits", tmp_path / "back" / "m51_2.fits"]
    assert window.files.name(group) == "shift (restored)" and window.files.paths(group) == made
    assert "Restore: wrote to back: 2 image(s)" in _messages(window)
    assert [float(Fits.from_path(path).data()[0, 0]) for path in made] == [1.0, 2.0]
    assert old.is_dir()  # deleting it is up to the user

    form.form.sessions.setCurrentItem(form.items()[0].child(0))  # the other batch
    form.ui.folder.setText(str(tmp_path / "first"))
    form.ui.runButton.click()
    _idle(window, qtbot)
    assert window.files.name(window.files.groups()[-1]) == "ccdproc (restored)"
    assert [path.name for path in (tmp_path / "first").iterdir()] == ["m51_1.fits"]


def test_restore_replaces_only_after_asking(window: MainWindow, qtbot: Any, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    _leftover("a", ("shift", 2, 2))
    taken = tmp_path / "m51_2.fits"
    fits.PrimaryHDU(np.zeros((2, 2))).writeto(taken)
    form = _open(window)
    form.ui.folder.setText(str(tmp_path))
    asked: list[str] = []
    answers = iter([False, True])

    def ask(question: str) -> bool:
        asked.append(question)
        return next(answers)

    monkeypatch.setattr(form, "ask", ask)
    form.ui.runButton.click()
    assert asked == [f"1 of the files exist in {tmp_path}. Replace them?"] and not window.jobs.busy()
    assert fits.getdata(taken).shape == (2, 2) and not (tmp_path / "m51_1.fits").exists()
    changed: list[list[Path]] = []
    window.files_changed.connect(changed.append)
    form.ui.runButton.click()
    _idle(window, qtbot)
    assert fits.getdata(taken).shape == (4, 5) and changed == [[taken]]


def test_restore_of_a_session_gone_since(window: MainWindow, tmp_path: Path) -> None:
    old = _leftover("a", ("shift", 1, 1))
    form = _open(window)
    form.ui.folder.setText(str(tmp_path / "back"))
    temp.clean(old.name)
    form.ui.runButton.click()
    assert "no MYRaf temporary session" in _messages(window) and form.items() == []


def test_one_job_at_a_time(window: MainWindow, qtbot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def wait(*args: Any, cancel: threading.Event, **options: Any) -> FitsArray:
        cancel.wait(10)
        raise Cancelled("cancelled")

    monkeypatch.setattr(FitsArray, "restore", wait)
    _leftover("a", ("shift", 1, 1))
    form = _open(window)
    form.ui.folder.setText(str(tmp_path / "back"))
    form.ui.runButton.click()
    assert form.ui.summary.text() == "running…" and _buttons(form) == (False, False, False)
    assert form.delete_all() is None
    qtbot.waitUntil(lambda: window.jobs.current is not None, timeout=10000)
    window.jobs.cancel()
    _idle(window, qtbot)
    assert "Restore: cancelled; the files already finished are kept" in _messages(window)
    assert _buttons(form) == (True, True, True)


# ----- deleting -----------------------------------------------------------------------------


def test_delete_asks_first(window: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    session = temp.session()
    first, second, third = (_leftover(name, ("shift", 3, 2)) for name in "abc")
    form = _open(window)
    size = temp.size_text(temp._folder_size(first))
    asked: list[str] = []
    answers = iter([False, True, True])

    def ask(question: str) -> bool:
        asked.append(question)
        return next(answers)

    monkeypatch.setattr(form, "ask", ask)
    form.form.deleteButton.click()
    lost = "finished frame(s) can then no longer be restored."
    assert asked == [f"Delete {first.name} ({size})?\n2 {lost}"] and first.is_dir()
    form.ui.folder.setFocus()
    qtbot.keyClick(form.ui.folder, QtCore.Qt.Key.Key_Delete)  # typing a folder: nothing is deleted
    assert len(asked) == 1
    form.form.sessions.setFocus()
    qtbot.keyClick(form.form.sessions, QtCore.Qt.Key.Key_Delete)
    _idle(window, qtbot)
    assert not first.exists() and second.is_dir() and f"Delete: freed {size}" in _messages(window)
    assert (form.session() or {})["session"] == second.name  # the next leftover

    fourth = _leftover("d")  # made after the list was shown: asked about, and deleted, with the others
    form.form.deleteAllButton.click()
    _idle(window, qtbot)
    assert asked[-1].startswith("Delete all 3 leftover sessions (") and asked[-1].endswith(f"\n4 {lost}")
    assert not any(path.exists() for path in (second, third, fourth)) and session.path.is_dir()
    assert form.ui.summary.text() == f"no leftover files in {temp.folder()}"


def test_delete_that_leaves_files(window: MainWindow, qtbot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _leftover("a", ("shift", 1, 1))
    form = _open(window)
    monkeypatch.setattr(form, "ask", lambda question: True)
    monkeypatch.setattr(temp, "_remove", lambda path: 0)  # e.g. another user's folder
    form.form.deleteButton.click()
    _idle(window, qtbot)
    assert "Delete: freed 0 B; 1 session(s) could not be deleted completely" in _messages(window)
    assert len(form.items()) == 1


# ----- the notice about a full disk -----------------------------------------------------------


@pytest.fixture
def full_disk(monkeypatch: pytest.MonkeyPatch) -> Path:
    """A disk 95% full, with a leftover on a tenth of it."""
    old = _leftover("a", ("shift", 1, 1))
    used = temp._folder_size(old)
    monkeypatch.setattr(temp.psutil, "disk_usage", lambda path: SimpleNamespace(total=used * 10, free=used // 2))
    return old


def test_notice_at_start_opens_analyze_storage(full_disk: Path, window: MainWindow, qtbot: Any) -> None:
    notice = window.disk_notice
    assert notice is not None and notice.isVisible() and not window.ui.mdi.subWindowList()  # it does not open itself
    assert notice.label.text().endswith("Cleaning would bring free space from 5% to 15%.")
    qtbot.mouseClick(notice, QtCore.Qt.MouseButton.LeftButton)
    assert notice.isVisible() and not notice.timer.isActive()  # it stays until answered
    notice.buttons[0].click()
    assert not notice.isVisible()
    (form,) = window.ui.mdi.findChildren(StorageForm)
    assert form.items()[0].text(0) == full_disk.name


def test_notice_is_shown_once(full_disk: Path, window: MainWindow, qtbot: Any) -> None:
    assert window.disk_notice is not None
    window.disk_notice.buttons[1].click()  # Not now
    assert not window.ui.mdi.subWindowList()
    temp.disk_check()
    qtbot.wait(20)
    assert not any(toast.isVisible() for toast in window.ui.mdi.findChildren(Toaster))


def test_notice_before_spilling(window: MainWindow, qtbot: Any, request: pytest.FixtureRequest) -> None:
    """A batch over the memory budget checks the disk on the job's thread."""
    assert window.disk_notice is None
    request.getfixturevalue("full_disk")
    window.jobs.submit("spill", lambda progress, cancel: temp.session().start_batch("shift", ["a.fits"]))
    qtbot.waitUntil(lambda: window.disk_notice is not None, timeout=10000)
    _idle(window, qtbot)


def test_no_notice_when_leftovers_are_cleaned(full_disk: Path, qtbot: Any) -> None:
    config.set("temp.auto_clean", True)
    main = app.create_window()
    qtbot.addWidget(main)
    assert not full_disk.exists() and main.disk_notice is None


def test_a_closed_window_gets_no_notice(qtbot: Any) -> None:
    first, second = app.create_window(), app.create_window()
    for main in (first, second):
        qtbot.addWidget(main)
    first.close()
    assert temp.on_disk_notice is second._tell_disk
    second.close()
    assert temp.on_disk_notice is None
