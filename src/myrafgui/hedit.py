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
- Edits change the files themselves; the first one asks for confirmation.
  They run behind a progress dialog, on the files that were chosen when the
  button was pressed; Cancel stops before the next file. Afterwards the shown
  header is read again. Success shows no message: the table shows it.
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
from myrafgui.forms.base import ToolWindow
from myrafgui.groupby import SKIPPED
from myrafgui.jobs import Reporter
from myrafgui.messages import error_text
from myrafgui.ui.ui_hedit import Ui_Hedit
from myrafgui.widgets import JobDialog
from myraflib._storage import STORAGE_KEYWORDS
from myraflib.fits import Fits
from myraflib.utils import Checker, Fixer

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

logger = logging.getLogger(__name__)

Cards = dict[str, tuple[Any, str]]  # keyword: (value, comment), in header order
KEY_ROLE = QtCore.Qt.ItemDataRole.UserRole + 20


def read_cards(path: Path) -> Cards:
    """Return a file's header cards (COMMENT, HISTORY, blank cards and the pixel array's keywords left out)."""
    header = Fits.from_path(path).pure_header()
    return {key: (header[key], header.comments[key]) for key in header if key not in SKIPPED}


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
    progress.start("Editing headers", [len(paths)])
    try:
        for path in paths:
            if cancel.is_set():
                result.cancelled = True
                break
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
                result.failed.append((path, error_text(exc)))
            progress.advance(0)
    finally:
        progress.close()
    return result


def show_value(value: Any) -> str:
    """Return a header value as the table shows it (an undefined value as nothing)."""
    if value is None or isinstance(value, fits.card.Undefined):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class HeditWindow(ToolWindow):
    """Edit the headers of the files chosen in the tree; see the module's description."""

    title = "Edit headers"

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.ui = Ui_Hedit()
        self.ui.setupUi(self)
        self.shown: Path | None = None
        self.cards: Cards = {}
        self.confirmed = False
        self.dialog: JobDialog | None = None
        self._pending = False
        header = self.ui.table.horizontalHeader()
        header.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setMinimumSectionSize(90)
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
        window.files.selection_changed.connect(self._tree_changed)
        window.files_changed.connect(self._files_changed)
        self.refresh()
        self.ui.table.setColumnWidth(1, 160)

    # ----- following the tree -------------------------------------------------

    def _tree_changed(self) -> None:
        """The tree's selection changed: refresh once, after the tree has settled."""
        if not self._pending:
            self._pending = True
            QtCore.QTimer.singleShot(0, self._refresh_pending)

    def _refresh_pending(self) -> None:
        self._pending = False
        self.refresh()

    def _files_changed(self, paths: Sequence[Path]) -> None:
        """A form or an edit here changed files: read the header shown again if it is one of theirs."""
        if self.shown in paths:
            self.refresh(force=True)

    def refresh(self, force: bool = False) -> None:
        """Show the header of the tree's last clicked file (re-read when it changed, or with ``force``)."""
        path = self.main.files.current_file() or self.shown
        if path != self.shown or force:
            self.shown = path
            try:
                self.cards = read_cards(path) if path is not None else {}
            except Exception as exc:
                logger.warning("cannot read the header of %s: %s", path, exc)
                self.cards = {}
                name = path.name if path is not None else ""
                self.main.show_error(f"Cannot read the header of {name}", exc)
            self._fill()
        else:
            self._update_buttons()

    # ----- the table ----------------------------------------------------------

    def _fill(self) -> None:
        """Fill the table and the Value-from-key list from ``cards``."""
        table = self.ui.table
        table.blockSignals(True)
        table.clearSelection()
        table.setRowCount(len(self.cards))
        for index, (key, (value, comment)) in enumerate(self.cards.items()):
            for column, text in enumerate([key, show_value(value), comment]):
                item = QtWidgets.QTableWidgetItem(text)
                item.setData(KEY_ROLE, key)
                table.setItem(index, column, item)
        table.blockSignals(False)
        source = self.ui.source
        chosen = source.currentData()
        source.blockSignals(True)
        source.clear()
        for key, (value, _) in self.cards.items():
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
            value, comment = self.cards[keys[0]]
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

    def applies_to(self) -> str:
        """Return what an edit would change now, as the summary line says it."""
        chosen = self.main.files.targets()
        if chosen is None:
            return "select files or a group to edit"
        group, paths, whole = chosen
        if whole:
            return f"applies to all {len(paths)} image(s) of {self.main.files.name(group)}"
        return f"applies to {len(paths)} image(s)"

    def _update_buttons(self) -> None:
        refusal = self._refusal()
        busy = self.busy()
        self.ui.deleteButton.setEnabled(bool(self.selected_keys()) and not busy)
        source_ok = not self.ui.fromKey.isChecked() or self.ui.source.currentData() is not None
        self.ui.saveButton.setEnabled(bool(self.key()) and not refusal and not busy and source_ok)
        shown = self.shown.name if self.shown is not None else "no file"
        self.ui.summary.setText(refusal or f"{shown} · {self.applies_to()}")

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
        if not self.confirmed:
            if not self.ask(f"{action} in {count} image(s)? This changes the files themselves."):
                return None
            self.confirmed = True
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
