"""Phase 7c: the Header and Hselect forms, and the keyword list they share with Group by."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.header import HeaderForm, HselectForm  # noqa: E402
from myrafgui.keywords import KeywordPicker  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.results import ResultWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.fits import Fits  # noqa: E402

CHECKED, UNCHECKED = QtCore.Qt.CheckState.Checked, QtCore.Qt.CheckState.Unchecked


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """Two files: the first with a filter, a comment, another program's history and MYRaf's."""
    paths = [tmp_path / "a.fits", tmp_path / "b.fits"]
    header = fits.Header({"FILTER": "V", "EXPTIME": 30.5, "OBJECT": "M42"})
    header["COMMENT"] = "taken by hand"
    header["HISTORY"] = "bias subtracted elsewhere"
    fits.PrimaryHDU(np.ones((4, 5), dtype=np.int16), header).writeto(paths[0])
    fits.PrimaryHDU(np.ones((4, 5), dtype=np.int16), fits.Header({"EXPTIME": "30s", "GAIN": 2})).writeto(paths[1])
    Fits.from_path(paths[0]).hedit("OBSERVER", "Ada")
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


def _run(form: Any, qtbot: Any) -> ResultWindow | None:
    """Run the form; return the result window it opened, if any."""
    before = form.main.ui.mdi.subWindowList()
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.main.jobs.busy() and not form.busy(), timeout=10000)
    made = [sub.widget() for sub in form.main.ui.mdi.subWindowList() if sub not in before]
    assert len(made) < 2 and all(isinstance(widget, ResultWindow) for widget in made)
    return made[0] if made else None


def _column(results: ResultWindow | None, name: str) -> list[str]:
    assert results is not None
    model = results.model
    return [model.data(model.index(row, model.names.index(name))) for row in range(model.rowCount())]


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _offered(picker: KeywordPicker) -> list[str]:
    return [picker.ui.keys.item(row).text() for row in range(picker.ui.keys.count())]


def _item(picker: KeywordPicker, key: str) -> QtWidgets.QListWidgetItem:
    (item,) = [picker.ui.keys.item(row) for row in range(picker.ui.keys.count())
               if picker.ui.keys.item(row).text().split()[0] == key]
    return item


# ----- the Header form ---------------------------------------------------------------------


def test_header_form(window: MainWindow, qtbot: Any) -> None:
    window.tools["Header"].trigger()
    (form,) = window.ui.mdi.findChildren(HeaderForm)
    assert not form.ui.outputRow.isVisible()  # it changes nothing
    results = _run(form, qtbot)
    assert results is not None and results.title == "Header · Group 1"
    assert results.model.names == ["image", "key", "value", "comment"]
    assert _column(results, "image")[0] == "a.fits" and _column(results, "image")[-1] == "b.fits"
    keys = _column(results, "key")
    assert "FILTER" in keys and "HISTORY" not in keys and "COMMENT" not in keys
    results.model.filter("exptime")
    assert _column(results, "value") == ["30.5", "30s"]

    form.form.myrafHistory.setChecked(True)
    history = _run(form, qtbot)
    assert history is not None and history.title == "MYRaf history · Group 1"
    (entry,) = _column(history, "history")
    assert "hedit(" in entry and "OBSERVER" in entry and _column(history, "image") == ["a.fits"]

    form.form.allHistory.setChecked(True)
    every = _run(form, qtbot)
    assert every is not None and every.title == "HISTORY · Group 1"
    assert "bias subtracted elsewhere" in _column(every, "history") and len(_column(every, "history")) > 1

    window.files.tree.setCurrentItem(window.files.groups()[0].child(0))
    form.form.cards.setChecked(True)
    cards = _run(form, qtbot)
    assert cards is not None and cards.title == "Header cards · a.fits" and cards.model.names == ["image", "card"]
    text = _column(cards, "card")
    assert text[0].startswith("FILTER  = 'V") and "COMMENT taken by hand" in text
    assert "HISTORY bias subtracted elsewhere" in text and not any(line.startswith("END") for line in text)


def test_a_file_without_history(window: MainWindow, qtbot: Any) -> None:
    window.tools["Header"].trigger()
    (form,) = window.ui.mdi.findChildren(HeaderForm)
    window.files.tree.setCurrentItem(window.files.groups()[0].child(1))
    form.form.myrafHistory.setChecked(True)
    assert _run(form, qtbot) is None and "MYRaf history: nothing in b.fits" in _messages(window)


# ----- the Hselect form --------------------------------------------------------------------


def _hselect(window: MainWindow) -> HselectForm:
    window.tools["Hselect"].trigger()
    (form,) = window.ui.mdi.findChildren(HselectForm)
    return form


def test_hselect_form(window: MainWindow, qtbot: Any) -> None:
    form = _hselect(window)
    picker = form.picker
    assert picker.ui.source.text() == "Keywords of a.fits"  # the group's first file
    offered = _offered(picker)
    assert "FILTER    V" in offered and "EXPTIME    30.5" in offered and "OBSERVER    Ada" in offered
    assert not any(text.startswith(("HISTORY", "COMMENT")) for text in offered)
    assert _run(form, qtbot) is None and "Hselect: tick the keywords to show" in _messages(window)
    picker.tick("FILTER", "EXPTIME")
    picker.ui.order.setCurrentRow(1)
    picker.ui.up.click()
    first = picker.chosen()
    results = _run(form, qtbot)
    assert results is not None and results.title == "Hselect · Group 1"
    assert _column(results, "key") == first * 2 and sorted(first) == ["EXPTIME", "FILTER"]
    found = dict(zip(zip(_column(results, "image"), _column(results, "key"), strict=True), _column(results, "value"),
                     strict=True))
    assert found == {("a.fits", "FILTER"): "V", ("a.fits", "EXPTIME"): "30.5", ("b.fits", "FILTER"): "",
                     ("b.fits", "EXPTIME"): "30s"}  # b.fits has no filter: its row is there, empty


def test_hselect_follows_the_tree(window: MainWindow, qtbot: Any) -> None:
    form = _hselect(window)
    picker, group = form.picker, window.files.groups()[0]
    picker.tick("FILTER", "EXPTIME")
    chosen = picker.chosen()
    window.files.tree.setCurrentItem(group.child(1))
    qtbot.waitUntil(lambda: picker.ui.source.text() == "Keywords of b.fits", timeout=5000)
    assert picker.chosen() == chosen  # choosing files does not change the choice of keywords
    assert "GAIN    2" in _offered(picker) and "FILTER    not in this header" in _offered(picker)
    assert _item(picker, "EXPTIME").checkState() == _item(picker, "FILTER").checkState() == CHECKED
    _item(picker, "FILTER").setCheckState(UNCHECKED)
    assert picker.chosen() == ["EXPTIME"]
    window.files.tree.clearSelection()
    window.files.tree.setCurrentItem(None)
    qtbot.wait(20)
    assert picker.ui.source.text() == "Keywords of b.fits" and not form.ui.runButton.isEnabled()


@pytest.mark.parametrize("how", ["click", "arrow keys"])
@pytest.mark.parametrize("tool", ["Hselect", "Header calculator", "Photometry", "Hedit"])
def test_tools_open_at_a_row_of_statistics(window: MainWindow, qtbot: Any, files: list[Path], tool: str,
                                           how: str) -> None:
    """Such a row cannot be selected, but it is the tree's current one: it stands for its file."""
    tree, file = window.files.tree, window.files.groups()[0].child(1)
    file.setExpanded(True)
    row = file.child(2)
    if how == "click":
        tree.scrollToItem(row)
        qtbot.mouseClick(tree.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=tree.visualItemRect(row).center())
    else:
        tree.setCurrentItem(file)
        for _ in range(3):
            qtbot.keyClick(tree, QtCore.Qt.Key.Key_Down)
    assert tree.currentItem() is row and window.files.current_file() == files[1]
    before = window.ui.mdi.subWindowList()
    if tool == "Hedit":
        window.files.hedit_action.trigger()
    else:
        window.tools[tool].trigger()
    assert len(window.ui.mdi.subWindowList()) == len(before) + 1
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)


def test_type_a_keyword(window: MainWindow, qtbot: Any) -> None:
    picker = _hselect(window).picker
    search = picker.ui.search
    search.setFocus()
    qtbot.keyClicks(search, "gai")
    assert all(picker.ui.keys.item(row).isHidden() for row in range(picker.ui.keys.count()))
    qtbot.keyClicks(search, "n")
    qtbot.keyClick(search, QtCore.Qt.Key.Key_Return)
    assert picker.chosen() == ["GAIN"] and search.text() == "" and "GAIN    not in this header" in _offered(picker)
    assert not _item(picker, "FILTER").isHidden()  # the search is over
    qtbot.keyClicks(search, "filter")
    qtbot.keyClick(search, QtCore.Qt.Key.Key_Return)
    qtbot.keyClicks(search, "gain")
    qtbot.keyClick(search, QtCore.Qt.Key.Key_Return)  # again: once is enough
    qtbot.keyClick(search, QtCore.Qt.Key.Key_Return)  # nothing typed
    assert picker.chosen() == ["GAIN", "FILTER"] and len(_offered(picker)) == len(set(_offered(picker)))


def test_open_windows_read_changed_headers_again(window: MainWindow, qtbot: Any, files: list[Path],
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    picker = _hselect(window).picker
    hedit = window.open_hedit()
    monkeypatch.setattr(hedit, "confirm", lambda question: (True, False))
    hedit.ui.key.setText("FILTER")
    hedit.ui.value.setText("R")
    hedit.save()
    qtbot.waitUntil(lambda: "FILTER    R" in _offered(picker), timeout=10000)
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    assert hedit.selected_keys() == ["FILTER"]
    Fits.from_path(files[0]).hedit("FILTER", "B")  # as a form working in place does
    window.refresh_files(files)
    assert "FILTER    B" in _offered(picker) and str(hedit.header.cards["FILTER"][0]) == "B"
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)


def test_without_a_file_or_with_an_unreadable_one(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    window.files.tree.clearSelection()
    window.files.tree.setCurrentItem(None)
    form = _hselect(window)
    assert _offered(form.picker) == [] and form.picker.ui.source.text() == "Click a file to list its keywords"
    files[1].write_text("not a FITS file", encoding="utf-8")
    window.files.tree.setCurrentItem(window.files.groups()[0].child(1))
    qtbot.waitUntil(lambda: "b.fits: cannot be read" in form.picker.ui.source.text(), timeout=5000)
    assert _offered(form.picker) == []
