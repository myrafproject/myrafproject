"""The file tree: groups of files, each file with its statistics as rows under it.

- Each import makes a new group, shown as "name (number of files)". Groups
  are renamed in place (F2 or double-click; the count stays), merged
  (Ctrl+M) and split by one or more header keywords (Group by, which
  replaces the group with one group per combination of values). Delete removes groups or files from the tree
  (never from disk).
- Selection: either groups, or files of one group (several at once); the
  statistics rows cannot be selected. Right click on a group gives the group
  actions, on a file the file actions, on a statistic nothing.
- Display (Enter, or the context menu) opens a viewer of the selected files
  (several become frames) or of a group's files; double-click on a file
  shows it in the active viewer (Shift+double-click: a new one). Compare
  shows two selected files side by side.
- Under each file are the values ``myraf stat`` gives (``imstat``): ``npix``,
  ``mean``, ``stddev``, ``min``, ``max``, read once, when the file is imported.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui.groupby import GroupByDialog, Headers, read_header, read_headers, split
from myrafgui.widgets import JobDialog

if TYPE_CHECKING:
    from myrafgui.compare import CompareViewer
    from myrafgui.hedit import HeditWindow
    from myrafgui.main_window import MainWindow

logger = logging.getLogger(__name__)

STATS = ("npix", "mean", "stddev", "min", "max")
KIND = QtCore.Qt.ItemDataRole.UserRole
PATH = QtCore.Qt.ItemDataRole.UserRole + 1
VALUE = QtCore.Qt.ItemDataRole.UserRole + 2
NAME = QtCore.Qt.ItemDataRole.UserRole + 3
GROUP, FILE, STAT = "group", "file", "stat"


@dataclass
class Imported:
    """An image read by an import, with its statistics; ``name`` is the extension's, for one of several in a file."""

    path: Path
    stats: dict[str, Any]
    name: str = ""


def format_value(value: Any) -> str:
    """Return a statistic as shown in the tree: whole numbers as they are, others to 6 significant digits."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer() and abs(number) < 1e15:
        return str(int(number))
    return f"{number:.6g}"


def children(item: QtWidgets.QTreeWidgetItem) -> list[QtWidgets.QTreeWidgetItem]:
    """Return the child rows of ``item``, in order."""
    return [cast(QtWidgets.QTreeWidgetItem, item.child(index)) for index in range(item.childCount())]


class _GroupNameDelegate(QtWidgets.QStyledItemDelegate):
    """Edits a group's name without its "(number of files)"."""

    def setEditorData(self, editor: QtWidgets.QWidget, index: QtCore.QModelIndex | QtCore.QPersistentModelIndex,
                      ) -> None:  # noqa: N802 (Qt's name)
        name = index.data(NAME)
        if isinstance(editor, QtWidgets.QLineEdit) and name is not None:
            editor.setText(str(name))
        else:
            super().setEditorData(editor, index)

    def eventFilter(self, editor: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802 (Qt's name)
        """Keep Enter for the editor: it ends the renaming, and must not also run Display."""
        if (isinstance(event, QtGui.QKeyEvent) and event.type() == QtCore.QEvent.Type.ShortcutOverride
                and event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter)):
            event.accept()
            return True
        return super().eventFilter(editor, event)


class FileTree(QtCore.QObject):
    """Runs the tree widget of the main window's Files dock."""

    display_requested = QtCore.Signal(list, str, bool)  # paths, window title, in a new window
    selection_changed = QtCore.Signal()  # the selection, the current row, the rows or a group's name changed

    def __init__(self, tree: QtWidgets.QTreeWidget, window: MainWindow) -> None:
        super().__init__(window)
        self.tree = tree
        self.window = window
        self._next = 1
        tree.setItemDelegateForColumn(0, _GroupNameDelegate(tree))
        self.display_action = self._action("Display", "Return", self.display)
        self.compare_action = QtGui.QAction("Compare", self.tree)
        self.compare_action.setToolTip("Show the two selected files side by side")
        self.compare_action.setEnabled(False)
        self.compare_action.triggered.connect(lambda checked=False: self.compare())
        self.selection_changed.connect(lambda: self.compare_action.setEnabled(len(self.selected_files()) == 2))
        self.hedit_action = QtGui.QAction("Edit header…", self.tree)  # for the context menu, which shows the key;
        self.hedit_action.setShortcut(QtGui.QKeySequence("Ctrl+E"))  # the key itself belongs to the Header menu
        self.hedit_action.triggered.connect(lambda checked=False: self.edit_header())
        self.rename_action = self._action("Rename group", "F2", self.rename)
        self.merge_action = self._action("Merge groups", "Ctrl+M", self.merge)
        self.group_by_action = self._action("Group by…", "", self.ask_group_by)
        self.remove_action = self._action("Remove", "Delete", self.remove)
        self.remove_group_action = QtGui.QAction("Remove group", self.tree)
        self.remove_group_action.triggered.connect(lambda checked=False: self.remove())
        self.remove_files_action = QtGui.QAction("Remove from group", self.tree)
        self.remove_files_action.triggered.connect(lambda checked=False: self.remove())
        tree.customContextMenuRequested.connect(self._context_menu)
        tree.setHeaderHidden(True)
        header = tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        tree.itemChanged.connect(self._renamed)
        tree.itemDoubleClicked.connect(self._double_clicked)
        tree.selectionModel().selectionChanged.connect(self._selection_changed)
        tree.currentItemChanged.connect(lambda *args: self.selection_changed.emit())
        model = tree.model()
        model.rowsInserted.connect(lambda *args: self.selection_changed.emit())
        model.rowsRemoved.connect(lambda *args: self.selection_changed.emit())

    def _action(self, text: str, shortcut: str, slot: Any) -> QtGui.QAction:
        action = QtGui.QAction(text, self.tree)
        if shortcut:
            action.setShortcut(QtGui.QKeySequence(shortcut))
            action.setShortcutContext(QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        action.triggered.connect(lambda checked=False: slot())
        self.tree.addAction(action)
        return action

    # ----- reading the tree ---------------------------------------------------

    def groups(self) -> list[QtWidgets.QTreeWidgetItem]:
        """Return the group rows, in order."""
        return children(self.tree.invisibleRootItem())

    def name(self, group: QtWidgets.QTreeWidgetItem) -> str:
        """Return a group's name, without its number of files."""
        return str(group.data(0, NAME))

    def group(self, name: str) -> QtWidgets.QTreeWidgetItem:
        """Return the group called ``name``."""
        for item in self.groups():
            if self.name(item) == name:
                return item
        raise KeyError(name)

    def paths(self, group: QtWidgets.QTreeWidgetItem) -> list[Path]:
        """Return the files of ``group``, in order."""
        return [Path(file.data(0, PATH)) for file in children(group)]

    def stats(self, file: QtWidgets.QTreeWidgetItem) -> dict[str, Any]:
        """Return the statistics stored under a file row."""
        return {row.text(0): row.data(1, VALUE) for row in children(file)}

    def selected_groups(self) -> list[QtWidgets.QTreeWidgetItem]:
        """Return the selected groups, in tree order."""
        chosen = {id(item) for item in self.tree.selectedItems() if item.data(0, KIND) == GROUP}
        return [group for group in self.groups() if id(group) in chosen]

    def selected_files(self) -> list[QtWidgets.QTreeWidgetItem]:
        """Return the selected file rows (all in one group), in tree order."""
        chosen = {id(item) for item in self.tree.selectedItems() if item.data(0, KIND) == FILE}
        return [file for group in self.groups() for file in children(group) if id(file) in chosen]

    def _selection_changed(self, selected: QtCore.QItemSelection, deselected: QtCore.QItemSelection) -> None:
        """Keep the selection to groups only, or to files of one group: the newest choice wins."""
        self._keep_selection(selected)
        self.selection_changed.emit()

    def _keep_selection(self, selected: QtCore.QItemSelection) -> None:
        indexes = selected.indexes()
        if not indexes:
            return
        newest = self.tree.itemFromIndex(indexes[-1])
        if newest is None:
            return
        kind = newest.data(0, KIND)
        self.tree.blockSignals(True)
        model = self.tree.selectionModel()
        model.blockSignals(True)
        for item in self.tree.selectedItems():
            keep = (item.data(0, KIND) == GROUP) if kind == GROUP else (
                item.data(0, KIND) == FILE and item.parent() is newest.parent())
            if not keep:
                item.setSelected(False)
        model.blockSignals(False)
        self.tree.blockSignals(False)
        self.tree.viewport().update()

    # ----- changing the tree --------------------------------------------------

    def add_group(self, entries: Sequence[Imported], name: str | None = None,
                  index: int | None = None) -> QtWidgets.QTreeWidgetItem:
        """Add a group of ``entries`` (default name "Group N") at ``index`` (default: last); return it."""
        if name is None:
            name = f"Group {self._next}"
            self._next += 1
        group = QtWidgets.QTreeWidgetItem([name, ""])
        group.setData(0, KIND, GROUP)
        group.setData(0, NAME, name)
        group.setFlags(group.flags() | QtCore.Qt.ItemFlag.ItemIsEditable)
        font = group.font(0)
        font.setBold(True)
        group.setFont(0, font)
        for entry in entries:
            group.addChild(self._file_item(entry))
        self.tree.blockSignals(True)
        if index is None:
            self.tree.addTopLevelItem(group)
        else:
            self.tree.insertTopLevelItem(index, group)
        self.tree.blockSignals(False)
        self._count(group)
        group.setFirstColumnSpanned(True)
        for file in children(group):
            file.setFirstColumnSpanned(True)
        group.setExpanded(True)
        return group

    def _file_item(self, entry: Imported) -> QtWidgets.QTreeWidgetItem:
        item = QtWidgets.QTreeWidgetItem([entry.path.name + (f"  {entry.name}" if entry.name else ""), ""])
        item.setData(0, KIND, FILE)
        item.setData(0, PATH, str(entry.path))
        item.setData(0, NAME, entry.name)
        item.setToolTip(0, str(entry.path))
        for key, value in entry.stats.items():
            row = QtWidgets.QTreeWidgetItem([key, format_value(value)])
            row.setData(0, KIND, STAT)
            row.setData(1, VALUE, value)
            row.setTextAlignment(1, QtCore.Qt.AlignmentFlag.AlignRight)
            row.setFlags(row.flags() & ~QtCore.Qt.ItemFlag.ItemIsSelectable)
            item.addChild(row)
        return item

    def _count(self, group: QtWidgets.QTreeWidgetItem) -> None:
        """Show the group as "name (number of files)"."""
        self.tree.blockSignals(True)
        group.setText(0, f"{self.name(group)} ({group.childCount()})")
        self.tree.blockSignals(False)

    def update_stats(self, entries: Sequence[Imported]) -> None:
        """Show new statistics under every row of the files in ``entries``."""
        stats = {entry.path: entry.stats for entry in entries}
        for group in self.groups():
            for file in children(group):
                for row in children(file):
                    value = stats.get(Path(file.data(0, PATH)), {}).get(row.text(0))
                    if value is not None:
                        row.setData(1, VALUE, value)
                        row.setText(1, format_value(value))

    def _choose(self, item: QtWidgets.QTreeWidgetItem) -> None:
        """Select ``item`` and nothing else; without the flags Qt would take it out while Ctrl is held (Ctrl+M)."""
        flags = QtCore.QItemSelectionModel.SelectionFlag
        self.tree.setCurrentItem(item, 0, flags.ClearAndSelect | flags.Rows)

    def rename(self, group: QtWidgets.QTreeWidgetItem | None = None) -> None:
        """Start editing the name of ``group`` (default: the current group)."""
        if group is None:
            groups = self.selected_groups()
            if not groups:
                return
            group = groups[0]
        self._choose(group)
        self.tree.editItem(group, 0)

    def _renamed(self, item: QtWidgets.QTreeWidgetItem, column: int) -> None:
        """Store an edited group name (an empty one becomes "Group N") and show the count again."""
        if item.data(0, KIND) != GROUP or column != 0:
            return
        name = item.text(0).strip()
        if not name:
            name = f"Group {self._next}"
            self._next += 1
        self.tree.blockSignals(True)
        item.setData(0, NAME, name)
        self.tree.blockSignals(False)
        self._count(item)
        self.selection_changed.emit()  # forms show the group's name

    def merge(self, groups: Sequence[QtWidgets.QTreeWidgetItem] | None = None) -> QtWidgets.QTreeWidgetItem | None:
        """Move the files of the other groups into the first one (a file already there is not added twice)."""
        groups = list(groups) if groups is not None else self.selected_groups()
        if len(groups) < 2:
            self.window.show_message("Select two or more groups to merge")
            return None
        first, *others = groups
        present = set(self.paths(first))
        for other in others:
            while other.childCount():
                file = cast(QtWidgets.QTreeWidgetItem, other.takeChild(0))
                if Path(file.data(0, PATH)) not in present:
                    present.add(Path(file.data(0, PATH)))
                    first.addChild(file)
                    file.setFirstColumnSpanned(True)
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(other))
        self._count(first)
        self._choose(first)
        return first

    def display(self) -> bool:
        """Ask for a viewer of the selected files, or of the selected group's files; return whether one was asked.

        One file shows alone; several become frames. Display opens a new viewer.
        """
        chosen = self.targets()
        if chosen is None:
            return False
        group, paths, _ = chosen
        title = paths[0].name if len(paths) == 1 else f"{self.name(group)} ({len(paths)} frames)"
        self.display_requested.emit(paths, title, True)
        return True

    def compare(self) -> CompareViewer | None:
        """Show the two selected files side by side; ``None`` unless exactly two are selected."""
        files = [Path(file.data(0, PATH)) for file in self.selected_files()]
        return self.window.compare(*files) if len(files) == 2 else None

    def targets(self) -> tuple[QtWidgets.QTreeWidgetItem, list[Path], bool] | None:
        """Return the chosen files: ``(group, paths, whole)``, or ``None`` when nothing is selected.

        The selected files (``whole`` false), or else every file of the first
        selected group (``whole`` true).
        """
        files = self.selected_files()
        if files:
            group = cast(QtWidgets.QTreeWidgetItem, files[0].parent())
            return group, [Path(file.data(0, PATH)) for file in files], False
        groups = self.selected_groups()
        if not groups or not groups[0].childCount():
            return None
        return groups[0], self.paths(groups[0]), True

    def current_file(self) -> Path | None:
        """Return the last clicked file (of a group its first, of a row of statistics theirs), or ``None``."""
        item = self.tree.currentItem()
        if item is not None and item.data(0, KIND) == GROUP:
            item = item.child(0)  # None in an empty group
        elif item is not None and item.data(0, KIND) == STAT:
            item = item.parent()
        return Path(item.data(0, PATH)) if item is not None else None

    def edit_header(self) -> HeditWindow:
        """Open the Hedit window (or bring it to the front); it follows the tree's selection."""
        return self.window.open_hedit()

    def _double_clicked(self, item: QtWidgets.QTreeWidgetItem, column: int) -> None:
        """Double-click on a file shows it in the active viewer (Shift: in a new one)."""
        if item.data(0, KIND) != FILE:
            return
        path = Path(item.data(0, PATH))
        shift = bool(QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier)
        self.display_requested.emit([path], path.name, shift)

    def ask_group_by(self) -> JobDialog | None:
        """Read the selected group's headers (with Cancel), then let the user choose the keywords."""
        groups = self.selected_groups()
        if len(groups) != 1:
            self.window.show_message("Select one group to group by")
            return None
        group = groups[0]
        paths = self.paths(group)
        if not paths:
            self.window.show_message("Group by: the group has no files")
            return None
        count = len(paths)
        dialog = JobDialog(self.window, self.window.jobs, "Group by", f"Reading {count} header" +
                           ("" if count == 1 else "s") + "…", count)

        def choose(headers: Headers) -> None:
            if self.tree.indexOfTopLevelItem(group) < 0 or self.paths(group) != paths:  # while the job waited
                self.window.show_message("Group by: the group has changed meanwhile", error=True)
            else:
                self.choose_keys(group, headers)

        dialog.run("Read headers", lambda progress, cancel: read_headers(paths, progress, cancel), on_result=choose,
                   on_error=lambda exc: self.window.show_error("Group by", exc),
                   on_cancelled=lambda: self.window.show_message("Group by cancelled"))
        return dialog

    def choose_keys(self, group: QtWidgets.QTreeWidgetItem, headers: Headers) -> list[QtWidgets.QTreeWidgetItem]:
        """Show the Group by dialog for ``group`` and split it by the keywords chosen; return the new groups."""
        chooser = GroupByDialog(self.window, headers)
        chosen = chooser.chosen() if chooser.exec() == QtWidgets.QDialog.DialogCode.Accepted else None
        chooser.deleteLater()  # else the window keeps it, and with it the headers of all the images
        return [] if chosen is None else self.group_by(group, chosen, headers)

    def group_by(self, group: QtWidgets.QTreeWidgetItem, keys: str | Sequence[str],
                 headers: Headers | None = None) -> list[QtWidgets.QTreeWidgetItem]:
        """Replace ``group`` with one group per combination of the values of ``keys``; return the new groups.

        New groups are named "<name> · <value> · <value>…" ("no KEY" for a
        missing keyword), in order of first appearance. ``headers`` (one per
        file, from :func:`read_headers`) are read here when not given.
        """
        keys = [keys] if isinstance(keys, str) else list(keys)
        paths = self.paths(group)
        if headers is None:
            try:
                headers = [read_header(path) for path in paths]
            except Exception as exc:
                logger.exception("group by %s failed", keys)
                self.window.show_error(f"Group by {', '.join(keys)}", exc)
                return []
        files = children(group)
        position = self.tree.indexOfTopLevelItem(group)
        name = self.name(group)
        self.tree.takeTopLevelItem(position)
        made = []
        for offset, (values, positions) in enumerate(split(headers, keys).items()):
            labels = [f"no {key}" if value is None else str(value) for key, value in zip(keys, values, strict=True)]
            entries = [Imported(paths[index], self.stats(files[index]), files[index].data(0, NAME))
                       for index in positions]
            made.append(self.add_group(entries, name=" · ".join([name, *labels]), index=position + offset))
        return made

    def remove(self) -> None:
        """Remove the selected groups and files from the tree (the files stay on disk).

        A group left without files is removed too.
        """
        for item in self.tree.selectedItems():
            kind = item.data(0, KIND)
            if kind == GROUP and self.tree.indexOfTopLevelItem(item) >= 0:
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
            elif kind == FILE and (group := item.parent()) is not None:
                group.removeChild(item)
                if group.childCount():
                    self._count(group)
                else:
                    self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(group))

    def _context_menu(self, position: QtCore.QPoint) -> None:
        """Group actions on a group, file actions on a file, nothing on a statistic or empty space."""
        item = self.tree.itemAt(position)
        kind = item.data(0, KIND) if item is not None else None
        if item is None or kind not in (GROUP, FILE):
            return
        if not item.isSelected():
            self.tree.clearSelection()
            item.setSelected(True)
        self.tree.setCurrentItem(item, 0, QtCore.QItemSelectionModel.SelectionFlag.NoUpdate)
        menu = QtWidgets.QMenu(self.tree)
        if kind == GROUP:  # the group actions, a separator, then Display
            actions = [self.rename_action, self.merge_action, self.group_by_action, self.remove_group_action,
                       None, self.display_action, self.hedit_action]
        else:
            actions = [self.display_action, self.compare_action, self.hedit_action, self.remove_files_action]
        for action in actions:
            if action is None:
                menu.addSeparator()
            else:
                menu.addAction(action)
        self.show_menu(menu, self.tree.viewport().mapToGlobal(position))

    def show_menu(self, menu: QtWidgets.QMenu, position: QtCore.QPoint) -> None:
        """Open a context menu and wait for the choice (tests replace this)."""
        menu.exec(position)
