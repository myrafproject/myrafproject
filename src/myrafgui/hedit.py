"""The Hedit window: one file's header, Key / Value / Comment boxes, Delete and Add/Update (like MYRaf 3's).

- One window, opened from the file tree (Edit header…, Ctrl+E) and brought
  to the front when opened again. It follows the tree: the table shows the
  header of the last clicked file (of a group: its first file), and is read
  again whenever another one is clicked.
- The table lists the file's keywords with their values and comments
  (COMMENT, HISTORY and the keywords describing the pixel array, such as
  ``BITPIX`` and ``NAXIS``, left out). Rows are selected whole, several at
  a time; clicking one row puts its key, value and comment in the boxes.
- "Value from key" swaps the Value box for a list of the file's
  "KEY = value": each edited file gets that key's value from its own header,
  or an empty (undefined) value when it does not have that key.
- Add/Update (or Enter in a box) writes Key = Value / Comment, and Delete
  removes the selected keys, in the files selected in the tree, or in every
  file of the selected group. With nothing selected they refuse. The line
  under the boxes says which file is shown and what an edit applies to.
- Edits change the files themselves; the first one asks for confirmation, as
  in the forms (the setting ``gui.confirm_in_place``). They run behind a
  progress dialog, on the files that were chosen when the button was pressed;
  Cancel stops before the next file. Afterwards the shown header is read
  again. Success shows no message: the table shows it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from astropy.io import fits
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import style
from myrafgui.cards import CurrentHeader, show_value
from myrafgui.forms.base import ToolWindow
from myrafgui.jobs import Reporter, for_each
from myrafgui.ui.ui_hedit import Ui_Hedit
from myrafgui.widgets import JobDialog
from myraflib._storage import STORAGE_KEYWORDS
from myraflib.fits import Fits
from myraflib.utils import Checker, Fixer

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

logger = logging.getLogger(__name__)

KEY_ROLE = QtCore.Qt.ItemDataRole.UserRole + 20


@dataclass
class EditResult:
    """What an edit did: the files that failed, and whether it was cancelled."""

    failed: list[tuple[Path, str]] = field(default_factory=list)
    cancelled: bool = False


def edit_files(paths: Sequence[Path], keys: Sequence[str], value: Any, comment: str | None, delete: bool,
               progress: Reporter, cancel: threading.Event, copy: bool = False) -> EditResult:
    """Set ``keys`` to ``value`` (or delete them) in each file, in place; a failing file does not stop the rest.

    With ``copy`` the value is a keyword: each file gets that keyword's value,
    or an undefined value when it does not have the keyword.
    Cancel stops before the next file; files already edited stay edited.
    """
    result = EditResult()

    def edit(path: Path) -> None:
        try:
            image = Fits.from_path(path)
            if delete:
                image.hedit(list(keys), delete=True)
            elif copy and str(value).upper() not in image.pure_header():
                image.hedit(list(keys), fits.card.UNDEFINED, comment)
            else:
                image.hedit(list(keys), value, comment, value_is_key=copy)
        except Exception as exc:
            logger.warning("hedit %s on %s failed: %s", ", ".join(keys), path, exc)
            result.failed.append((path, Fixer.error_text(exc, lambda advice: "")))  # none is for this window

    result.cancelled = for_each("Editing headers", paths, edit, progress, cancel)
    return result


class HeditWindow(ToolWindow):
    """Edit the headers of the files chosen in the tree; see the module's description."""

    title = "Edit headers"

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.ui = Ui_Hedit()
        self.ui.setupUi(self)
        self.header = CurrentHeader(window, self)
        self.dialog: JobDialog | None = None
        titles = self.ui.table.horizontalHeader()
        titles.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        titles.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        titles.setMinimumSectionSize(90)
        style.set_role(self.ui.summary, "dim")
        self.ui.table.itemSelectionChanged.connect(self._selection_changed)
        self.ui.key.textChanged.connect(self._update_buttons)
        for box in (self.ui.key, self.ui.value, self.ui.comment):
            box.returnPressed.connect(self.save)
        self.ui.saveButton.clicked.connect(self.save)
        self.ui.deleteButton.clicked.connect(self.delete)
        self.ui.source.setVisible(False)
        self.ui.fromKey.toggled.connect(self._from_key_toggled)
        self.ui.source.currentIndexChanged.connect(self._update_buttons)
        shortcut = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Delete), self.ui.table)
        shortcut.setContext(QtCore.Qt.ShortcutContext.WidgetShortcut)
        shortcut.activated.connect(self.delete)
        window.files.selection_changed.connect(self._update_buttons)
        self.header.changed.connect(self._show_header)
        self._show_header()
        self.ui.table.setColumnWidth(1, 160)

    # ----- the table ----------------------------------------------------------

    def _show_header(self) -> None:
        """Show the header of the file last clicked, in the table and the Value-from-key list."""
        cards, path = self.header.cards, self.header.path
        if path is not None and self.header.error:
            self.main.show_message(f"Cannot read the header of {path.name}: {self.header.error}", error=True)
        table = self.ui.table
        table.blockSignals(True)
        table.clearSelection()
        table.setRowCount(len(cards))
        for index, (key, (value, comment)) in enumerate(cards.items()):
            for column, text in enumerate([key, show_value(value), comment]):
                item = QtWidgets.QTableWidgetItem(text)
                item.setData(KEY_ROLE, key)
                table.setItem(index, column, item)
        table.blockSignals(False)
        source = self.ui.source
        chosen = source.currentData()
        source.blockSignals(True)
        source.clear()
        for key, (value, _) in cards.items():
            source.addItem(f"{key} = {show_value(value)}", key)
        found = source.findData(chosen)
        source.setCurrentIndex(found if found >= 0 else 0)
        source.blockSignals(False)
        self._update_buttons()

    def selected_keys(self) -> list[str]:
        """Return the keys of the selected rows, in table order."""
        table = self.ui.table
        indexes = sorted({index.row() for index in table.selectionModel().selectedRows()})
        return [str(table.item(row, 0).data(KEY_ROLE)) for row in indexes]

    def select(self, *keys: str) -> None:
        """Select the rows of ``keys`` (others deselected)."""
        table = self.ui.table
        selection = QtCore.QItemSelection()
        for row in range(table.rowCount()):
            if table.item(row, 0).data(KEY_ROLE) in keys:
                selection.select(table.model().index(row, 0), table.model().index(row, 2))
        table.selectionModel().select(selection, QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def _from_key_toggled(self, on: bool) -> None:
        """Swap the Value box for the list of keys to copy from."""
        self.ui.value.setVisible(not on)
        self.ui.source.setVisible(on)
        self._update_buttons()

    def _selection_changed(self) -> None:
        """One row selected: put its key, value and comment in the boxes."""
        keys = self.selected_keys()
        if len(keys) == 1:
            value, comment = self.header.cards[keys[0]]
            self.ui.key.setText(keys[0])
            self.ui.value.setText(show_value(value))
            self.ui.comment.setText(comment)
        self._update_buttons()

    # ----- buttons ------------------------------------------------------------

    def key(self) -> str:
        """Return the keyword typed, upper case."""
        return self.ui.key.text().strip().upper()

    def _refusal(self) -> str:
        """Return why the typed key cannot be saved, or ``""``."""
        if not self.key():
            return ""
        try:
            Checker.editable_keyword(self.key(), STORAGE_KEYWORDS)
        except ValueError as exc:
            return str(exc)
        return ""

    def busy(self) -> bool:
        return self.dialog is not None and not self.dialog.ended

    def _update_buttons(self) -> None:
        refusal = self._refusal()
        busy = self.busy()
        self.ui.deleteButton.setEnabled(bool(self.selected_keys()) and not busy)
        source_ok = not self.ui.fromKey.isChecked() or self.ui.source.currentData() is not None
        self.ui.saveButton.setEnabled(bool(self.key()) and not refusal and not busy and source_ok)
        shown = self.header.path.name if self.header.path is not None else "no file"
        self.ui.summary.setText(refusal or f"{shown} · {self.applies_to(self.main.files.targets())}")

    # ----- editing ------------------------------------------------------------

    def save(self) -> JobDialog | None:
        """Add/Update: write Key = Value / Comment to the chosen files (asks once before the first edit).

        With "Value from key" each file gets the chosen key's value from its own header.
        """
        key = self.key()
        refusal = self._refusal()
        if not key or refusal:
            self.main.show_message(refusal or "Type a key", error=bool(refusal))
            return None
        copy = self.ui.fromKey.isChecked()
        if copy and self.ui.source.currentData() is None:
            self.main.show_message("Pick the key to take the value from")
            return None
        value = self.ui.source.currentData() if copy else Fixer.text_value(self.ui.value.text())
        comment = self.ui.comment.text().strip() or None
        return self._edit(f"Add/Update {key}", [key], value, comment, delete=False, copy=copy)

    def delete(self) -> JobDialog | None:
        """Remove the selected keys from the chosen files; return the dialog."""
        keys = self.selected_keys()
        if not keys:
            self.main.show_message("Select the keys to delete")
            return None
        return self._edit(f"Delete {', '.join(keys)}", keys, None, None, delete=True)

    def _edit(self, action: str, keys: list[str], value: Any, comment: str | None,
              delete: bool, copy: bool = False) -> JobDialog | None:
        if self.busy():
            return None
        chosen = self.main.files.targets()
        if chosen is None:
            self.main.show_message(f"{action}: select files or a group in the tree", error=True)
            return None
        paths = chosen[1]  # fixed now: a later selection does not change what this edit changes
        count = len(paths)
        if not self.may_change(f"{action} in {count} image(s)? This changes the files themselves."):
            return None
        dialog = JobDialog(self.main, self.main.jobs, self.title, f"{action} in {count} image(s)…", count)
        self.dialog = dialog
        self._update_buttons()
        typed = self._typed()

        def done(result: EditResult) -> None:
            self._done(action, paths, result)
            if not delete and self._typed() == typed:  # not when the next edit was typed while this one waited
                self.select(*keys)

        dialog.run(self.title,
                   lambda progress, cancel: edit_files(paths, keys, value, comment, delete, progress, cancel, copy),
                   on_result=done, on_error=lambda exc: self._failed(action, exc),
                   on_cancelled=lambda: done(EditResult(cancelled=True)))
        return dialog

    def _typed(self) -> tuple[str, str, str]:
        return self.key(), self.ui.value.text(), self.ui.comment.text()

    def _done(self, action: str, paths: list[Path], result: EditResult) -> None:
        self._update_buttons()
        self.main.files_changed.emit(paths)
        if result.cancelled:
            self.main.show_message(f"{action}: cancelled")
        elif result.failed:
            names = ", ".join(f"{path.name} ({reason})" for path, reason in result.failed[:3])
            more = f" and {len(result.failed) - 3} more" if len(result.failed) > 3 else ""
            self.main.show_message(f"{action}: {len(result.failed)} image(s) failed: {names}{more}", error=True)
        # success says nothing: the refreshed table shows the result

    def _failed(self, action: str, exc: BaseException) -> None:
        self._update_buttons()
        self.main.show_error(f"{action} failed", exc)
