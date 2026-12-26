"""The result window: any table of the library, to sort, filter, copy, export and plot.

- Columns show their unit. Numbers show 12 significant digits, files only
  their name; the tooltip, Copy and Export have the full value.
- Click a column's title to sort by it, again to reverse, a third time for
  the table's own order. Missing values (and NaN) always come last.
- Filter: every word must appear in the row (``v2 fits``), and conditions
  compare a column (``mean > 100``, ``flag = ok``, ``datetime < 2026-01-01``).
  Missing values and NaN meet no condition. In a column with numbers and
  text (header values), a number is compared with the numbers only.
- Copy (Ctrl+C) puts the selected cells on the clipboard with their column
  titles, ready for a spreadsheet; without a selection, the whole table.
- Copy, Export and Plot work on what is shown: the filtered rows, as sorted.
- A table with pixel positions can mark them on the images in the viewers
  (Marks; :mod:`myrafgui.marks`): the rows shown are marked, the selected
  ones in orange. Show (Ctrl+I, or a double-click on a row) goes to the row's
  position in a viewer. Use in Photometry puts the rows shown of one image in
  the Photometry form's list.
"""

from __future__ import annotations

import logging
import re
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import numpy.typing as npt
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import style
from myrafgui.marks import TableMarks, position_columns
from myrafgui.ui.ui_results import Ui_Results
from myrafgui.widgets import ask_where
from myraflib.utils import Fixer

if TYPE_CHECKING:
    from myrafgui.forms.photometry import PhotometryForm
    from myrafgui.main_window import MainWindow
    from myrafgui.plot import PlotWindow

logger = logging.getLogger(__name__)

FILE_COLUMNS = ("image", "file")  # shown by file name, the folder in the tooltip
CONDITION = re.compile(r'([A-Za-z_][\w-]*)\s*(<=|>=|!=|==|=|<|>)\s*("[^"]*"|[^\s"]*)')
FORMATS = {  # by extension: what the dialog says, astropy's format name
    ".ecsv": ("ECSV, keeps units, times and sky positions", "ascii.ecsv"),
    ".csv": ("CSV", "ascii.csv"),
    ".fits": ("FITS table", "fits"),
    ".vot": ("VOTable", "votable"),
}

Index = QtCore.QModelIndex | QtCore.QPersistentModelIndex


NUMBER = re.compile(r"[\d.+\-einfa]+")  # the characters a number is shown with (1e-05, inf, nan)


def show_value(value: Any, full: bool = False) -> str:
    """Return a cell's text: floats to 12 significant digits unless ``full``."""
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, bool):
        return "true" if value else "false"
    return f"{value:.12g}" if isinstance(value, float) and not full else str(value)


def _is_number(text: str) -> bool:
    try:
        return not np.isnan(float(text))
    except ValueError:
        return False


class TableModel(QtCore.QAbstractTableModel):
    """A table for Qt: sorted and filtered as an index of rows, so large tables stay fast."""

    def __init__(self, table: Any, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.table = table
        self.plain = Fixer.plain_table(table)
        self.names: list[str] = list(self.plain.colnames)
        self.values: list[npt.NDArray[Any]] = []
        self.missing: list[npt.NDArray[np.bool_]] = []  # masked cells, shown empty
        self.absent: list[npt.NDArray[np.bool_]] = []  # masked or NaN: sorted last, meet no condition
        self.numbers: dict[int, npt.NDArray[np.float64]] = {}  # columns with numbers and text: NaN where not a number
        for name in self.names:
            column = self.plain[name]
            values = np.ma.getdata(np.asarray(column))
            missing = np.ma.getmaskarray(column)
            if values.ndim > 1:  # an array in each cell: as text
                values = np.array([str(cell) for cell in values])
                missing = missing.reshape(len(values), -1).all(axis=1)
            self.values.append(values)
            self.missing.append(missing)
            self.absent.append(missing | np.isnan(values) if values.dtype.kind == "f" else missing)
            if values.dtype.kind == "U" and name in table.colnames and (
                    getattr(table[name], "dtype", None) == object):  # header values
                self.numbers[len(self.values) - 1] = np.array(
                    [float(cell) if isinstance(cell, int | float) and not isinstance(cell, bool) else np.nan
                     for cell in np.ma.getdata(np.asarray(table[name])).tolist()], dtype=np.float64)
        self.rows = np.arange(len(self.plain))  # the table's rows shown, in order
        self._keep = np.ones(len(self.plain), dtype=bool)
        self._sort = (-1, False)
        self._lower: dict[int, npt.NDArray[np.str_]] = {}  # columns as lower-case text, for the words of a filter

    # ----- for Qt ---------------------------------------------------------------

    def rowCount(self, parent: Index = QtCore.QModelIndex()) -> int:  # noqa: N802, B008 (Qt's name and default)
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: Index = QtCore.QModelIndex()) -> int:  # noqa: N802, B008 (Qt's name and default)
        return 0 if parent.isValid() else len(self.names)

    def data(self, index: Index, role: int = QtCore.Qt.ItemDataRole.DisplayRole) -> Any:
        column, row = index.column(), int(self.rows[index.row()])
        if role == QtCore.Qt.ItemDataRole.DisplayRole:
            text = self.text(row, column)
            return Path(text).name if self.names[column] in FILE_COLUMNS else text
        if role == QtCore.Qt.ItemDataRole.ToolTipRole:
            return self.text(row, column, full=True)
        if role == QtCore.Qt.ItemDataRole.TextAlignmentRole:
            side = QtCore.Qt.AlignmentFlag.AlignRight if self.numeric(column) else QtCore.Qt.AlignmentFlag.AlignLeft
            return side | QtCore.Qt.AlignmentFlag.AlignVCenter
        return None

    def headerData(self, section: int, orientation: QtCore.Qt.Orientation,  # noqa: N802 (Qt's name)
                   role: int = QtCore.Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation != QtCore.Qt.Orientation.Horizontal or role != QtCore.Qt.ItemDataRole.DisplayRole:
            return None
        return self.title(section)

    def sort(self, column: int, order: QtCore.Qt.SortOrder = QtCore.Qt.SortOrder.AscendingOrder) -> None:
        """Sort by ``column`` (-1: the table's own order); rows that tie keep the table's order."""
        self._sort = (column, order == QtCore.Qt.SortOrder.DescendingOrder)
        self._arrange()

    # ----- reading --------------------------------------------------------------

    def numeric(self, column: int) -> bool:
        """Return whether ``column`` holds numbers."""
        return self.values[column].dtype.kind in "iuf"

    def title(self, column: int) -> str:
        """Return a column's name with its unit."""
        unit = str(self.plain[self.names[column]].unit or "")
        return f"{self.names[column]} ({unit})" if unit else self.names[column]

    def text(self, row: int, column: int, full: bool = False) -> str:
        """Return the text of a cell of the table (``row`` counts in the table, not on screen)."""
        return "" if self.missing[column][row] else show_value(self.values[column][row], full)

    def texts(self, rows: npt.NDArray[np.intp], column: int, full: bool = False) -> list[str]:
        """Return the texts of many cells of a column, as :meth:`text` gives them one by one."""
        cells = [show_value(value, full) for value in self.values[column][rows].tolist()]
        for position in np.flatnonzero(self.missing[column][rows]):
            cells[position] = ""
        return cells

    # ----- filtering and sorting ------------------------------------------------

    def filter(self, text: str) -> None:
        """Show only the rows ``text`` asks for (see the module's description); raise ``ValueError`` to refuse."""
        keep = np.ones(len(self.plain), dtype=bool)

        def condition(match: re.Match[str]) -> str:
            if match[3]:  # still being typed: no condition yet
                keep[:] &= self._meets(match[1], match[2], match[3].strip('"'))
            return " "

        for word in CONDITION.sub(condition, text).lower().split():
            keep &= self._contains(word)
        self._keep = keep
        self._arrange()

    def _meets(self, name: str, operator: str, value: str) -> npt.NDArray[np.bool_]:
        """Return which rows meet ``name operator value``: as numbers, or as text without regard to case."""
        names = [each.lower() for each in self.names]
        if name.lower() not in names:
            raise ValueError(f"no column {name}")
        column = names.index(name.lower())
        cells: npt.NDArray[Any] = self.values[column]
        wanted: Any = value.lower()
        if self.numeric(column):
            try:
                wanted = float(value)
            except ValueError:
                raise ValueError(f"{name}: {value} is not a number") from None
        elif column in self.numbers and _is_number(value):
            cells, wanted = self.numbers[column], float(value)  # a text is neither less, equal nor greater
        else:
            cells = np.char.lower(cells.astype(str))
        compare = {"<": np.less, "<=": np.less_equal, ">": np.greater, ">=": np.greater_equal,
                   "!=": np.not_equal}.get(operator, np.equal)
        result: npt.NDArray[np.bool_] = compare(cells, wanted) & ~self.absent[column]
        return result

    def _contains(self, word: str) -> npt.NDArray[np.bool_]:
        """Return which rows have ``word`` (lower case) in one of their cells."""
        found = np.zeros(len(self.plain), dtype=bool)
        everything = np.arange(len(self.plain))
        for column in range(len(self.names)):
            if self.numeric(column) and NUMBER.fullmatch(word) is None:
                continue  # no number can contain it: do not turn the column into text
            if column not in self._lower:
                self._lower[column] = np.array(self.texts(everything, column), dtype=str)
                self._lower[column] = np.char.lower(self._lower[column])
            found |= np.char.find(self._lower[column], word) >= 0
        return found

    def _arrange(self) -> None:
        """Work out the rows to show, from the filter and the sorting."""
        rows = np.flatnonzero(self._keep)
        column, descending = self._sort
        if 0 <= column < len(self.names) and len(rows):
            absent = self.absent[column][rows]
            present = rows[~absent]
            _, rank = np.unique(self.values[column][present], return_inverse=True)
            if column in self.numbers:  # the numbers in their order, then the texts
                numbers = self.numbers[column][present]
                rank = np.where(np.isnan(numbers), len(present) + rank, np.unique(numbers, return_inverse=True)[1])
            order = np.argsort(-rank if descending else rank, kind="stable")
            rows = np.concatenate([present[order], rows[absent]])
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    # ----- taking the table out ---------------------------------------------------

    def tsv(self, rows: npt.NDArray[np.intp], columns: list[int]) -> str:
        """Return cells as tab-separated text with a line of titles, values in full."""
        titles = "\t".join(self.title(column) for column in columns)
        cells = zip(*(self.texts(rows, column, full=True) for column in columns), strict=True)
        return "\n".join([titles, *map("\t".join, cells)]) + "\n"

    def write(self, path: Path) -> None:
        """Write the rows shown to ``path``, in the format its extension names.

        ECSV gets the table as the library made it; the others get plain
        columns (sky positions as degrees, times as text). A CSV with pixel
        positions says where they count from, as the CLI's does.
        """
        _, name = FORMATS[path.suffix.lower()]
        table = (self.table if name == "ascii.ecsv" else self.plain)[self.rows]
        if name == "ascii.csv":
            note = Fixer.origin_note(table)
            with path.open("w", encoding="utf-8", newline="") as stream:
                stream.write(f"# {note}\n" if note else "")
                table.write(stream, format=name)
            return
        with warnings.catch_warnings():  # FITS keywords are short: astropy warns for each longer one
            warnings.simplefilter("ignore")
            table.write(path, format=name, overwrite=True)


def export_table(window: MainWindow, parent: QtWidgets.QWidget, model: TableModel, title: str,
                 heading: str = "Export") -> Path | None:
    """Ask for a file and write ``model``'s rows to it; return the file, or ``None`` when nothing was written."""
    path = ask_where(window, parent, heading, title, {extension: text for extension, (text, _) in FORMATS.items()})
    if path is None:
        return None
    try:
        model.write(path)
    except Exception as exc:
        logger.exception("export to %s failed", path)
        window.show_error("Export failed", exc)
        return None
    window.show_message(f"Exported {len(model.rows)} row(s) to {path.name}")
    return path


class ResultWindow(QtWidgets.QWidget):
    """A table in a window of the MDI area; see the module's description."""

    def __init__(self, window: MainWindow, table: Any, title: str) -> None:
        super().__init__()
        self.main = window
        self.title = title
        self.ui = Ui_Results()
        self.ui.setupUi(self)
        self.model = TableModel(table, self)
        view = self.ui.table
        view.setModel(self.model)
        view.setTextElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        header = view.horizontalHeader()
        header.setSortIndicatorClearable(True)
        header.setSortIndicator(-1, QtCore.Qt.SortOrder.AscendingOrder)
        view.setSortingEnabled(True)
        header.setResizeContentsPrecision(50)  # look at the first rows only: large tables open at once
        view.resizeColumnsToContents()
        style.set_role(self.ui.summary, "dim")
        self.copy_action = self._action("Copy", "Ctrl+C", self.copy, self.ui.copyButton)
        self.export_action = self._action("Export…", "Ctrl+S", self.export, self.ui.exportButton)
        self.plot_action = self._action("Plot…", "Ctrl+P", self.plot, self.ui.plotButton)
        self.plot_action.setEnabled(any(map(self.model.numeric, range(len(self.model.names)))))
        self.ui.plotButton.setEnabled(self.plot_action.isEnabled())
        self._add_marks()
        view.customContextMenuRequested.connect(self._context_menu)
        self.typing = QtCore.QTimer(self, singleShot=True, interval=200)  # filter once the typing pauses
        self.typing.timeout.connect(self.apply_filter)
        self.ui.filter.textChanged.connect(lambda text: self.typing.start())
        self.ui.filter.returnPressed.connect(self.apply_filter)
        self._summary()

    def retheme(self) -> None:
        """Fit the columns to the text as the theme now in use writes it."""
        self.ui.table.resizeColumnsToContents()

    def _action(self, text: str, keys: str, slot: Any, button: QtWidgets.QPushButton) -> QtGui.QAction:
        """Return an action of this window, also run by ``button``."""
        action = QtGui.QAction(text, self)
        action.setShortcut(QtGui.QKeySequence(keys))
        action.setShortcutContext(QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        action.triggered.connect(lambda checked=False: slot())
        button.clicked.connect(lambda checked=False: action.trigger())
        button.setToolTip(action.shortcut().toString(QtGui.QKeySequence.SequenceFormat.NativeText))
        self.addAction(action)
        return action

    # ----- marks on the images ----------------------------------------------------

    def _add_marks(self) -> None:
        """Offer marks and Show for a table with images and pixel positions; hide their buttons for others."""
        self.marks: TableMarks | None = None
        self.changed_images: set[Path] = set()  # written since the table was made
        ui, columns = self.ui, position_columns(self.model.names)
        for button in (ui.marksButton, ui.showButton, ui.photometryButton):
            button.setVisible(columns is not None)
        if columns is None:
            return
        images, xs, ys = (self.model.values[self.model.names.index(name)] for name in columns)
        self.marks = TableMarks(images, xs, ys, self._row_names(), self)
        self.marks_action: QtGui.QAction = self._action(
            "Marks", "", lambda: self.show_marks(self.marks_action.isChecked()), ui.marksButton)
        self.marks_action.setCheckable(True)
        ui.marksButton.setToolTip("Mark the rows shown on the images in the viewers")
        self.show_action = self._action("Show", "Ctrl+I", self.show_on_image, ui.showButton)
        ui.showButton.setToolTip("Go to the row's position on its image (Ctrl+I, or double-click the row)")
        self.photometry_action = self._action("Use in Photometry", "", self.use_in_photometry, ui.photometryButton)
        ui.photometryButton.setToolTip("Measure these stars: put the rows shown, of one image, in the Photometry form")
        ui.table.doubleClicked.connect(lambda index: self.show_on_image())
        ui.table.selectionModel().selectionChanged.connect(lambda *args: self._mark_rows())
        self.model.modelReset.connect(self._mark_rows)
        self.main.files_changed.connect(self._images_changed)

    def _row_names(self) -> list[str]:
        """Return what each mark is called: the row's ``name``, ``id`` or ``label`` (may be empty), else its number."""
        for name in ("name", "id", "label"):
            if name in self.model.names:
                column = self.model.names.index(name)
                values, missing = self.model.values[column].tolist(), self.model.missing[column].tolist()
                return ["" if gone else str(value) for value, gone in zip(values, missing, strict=True)]
        return [str(number) for number in range(1, len(self.model.plain) + 1)]

    def show_marks(self, on: bool = True) -> None:
        """Mark the rows shown on the images, or stop."""
        if self.marks is None:
            return
        self.marks_action.setChecked(on)
        self.ui.marksButton.setChecked(on)
        if on:
            self.main.layers.add(self.marks)
        else:
            self.main.layers.remove(self.marks)
        self.ui.marksButton.setIcon(style.dot_icon(self.marks.colour) if on else QtGui.QIcon())

    def _mark_rows(self) -> None:
        """Mark the rows shown, the selected ones highlighted."""
        if self.marks is not None:
            ranges = list(self.ui.table.selectionModel().selection())
            places = sorted({row for each in ranges for row in range(each.top(), each.bottom() + 1)})
            chosen = [row for row in places if row < len(self.model.rows)]  # a new filter keeps no selection
            self.marks.set_rows(self.model.rows, self.model.rows[chosen])

    def show_on_image(self) -> None:
        """Go to the current row's position (without one, the first row's) in a viewer; open one if none has it."""
        if self.marks is None or not len(self.model.rows):
            return
        current = self.ui.table.currentIndex()
        path, x, y = self.marks.place(int(self.model.rows[current.row() if current.isValid() else 0]))
        viewer = self.main.viewer_of(path)
        if viewer is None:
            files = self.marks.files()
            if path not in files:
                self.main.show_message(f"{path.name} is not there any more", error=True)
                return
            viewer = self.main.display(files, self.title)
        viewer.look_at(path, x, y)
        self.show_marks()
        self.main.activate(viewer)

    def use_in_photometry(self) -> None:
        """Put the rows shown in the Photometry form's list: those of the image in the viewer used last, if any.

        Without one, those of the first image shown. A star measured in several apertures goes in once.
        """
        if self.marks is None:
            return
        viewer = self.main.last_viewer()
        paths = [viewer.frame.path] if viewer is not None and viewer.frame is not None else []
        path = next((path for path in (*paths, *self.marks.images) if len(self.marks.on(path))), None)
        if path is None:
            self.main.show_message("Use in Photometry: no row with a position is shown", error=True)
            return
        rows = self.model.rows[np.isin(self.model.rows, self.marks.on(path))]  # in the order shown
        points = list(dict.fromkeys((x, y) for x, y in self.marks.points[rows].tolist()))
        cast("PhotometryForm", self.main.open_tool("Photometry")).use(points, path)

    def _images_changed(self, paths: list[Path]) -> None:
        """Say that an image was written since: the positions may not fit it any more."""
        if self.marks is not None:
            self.changed_images |= set(paths) & set(self.marks.images)
            self._summary()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        """Take the marks off the images."""
        self.show_marks(False)
        super().closeEvent(event)

    # ----- filtering ------------------------------------------------------------

    def apply_filter(self) -> None:
        """Filter by the text typed; one that cannot be used says why and leaves the rows as they are."""
        self.typing.stop()
        try:
            self.model.filter(self.ui.filter.text())
        except ValueError as exc:
            self.ui.summary.setText(str(exc))
            return
        self._summary()

    def _summary(self) -> None:
        shown, total = len(self.model.rows), len(self.model.plain)
        text = f"{shown} of {total} rows" if shown != total else f"{total} row" + ("" if total == 1 else "s")
        if Fixer.origin_note(self.model.plain):
            text += " · positions count from 0"
        if self.changed_images:
            text += f" · {len(self.changed_images)} image(s) changed since"
        self.ui.summary.setText(text)
        self.ui.summary.setToolTip(text)

    # ----- copy, export, plot -----------------------------------------------------

    def copy(self) -> None:
        """Put the selected cells (none: the whole table) on the clipboard, with their titles."""
        rows, columns = self.model.rows, list(range(len(self.model.names)))
        ranges = list(self.ui.table.selectionModel().selection())
        if ranges:
            chosen = sorted({row for each in ranges for row in range(each.top(), each.bottom() + 1)})
            rows = rows[chosen]
            columns = sorted({column for each in ranges for column in range(each.left(), each.right() + 1)})
        QtWidgets.QApplication.clipboard().setText(self.model.tsv(rows, columns))

    def export(self) -> Path | None:
        """Ask for a file and write the rows shown to it; return the file, or ``None`` when nothing was written."""
        return export_table(self.main, self, self.model, self.title)

    def plot(self) -> PlotWindow:
        """Open a plot of the rows shown; it starts with the current column when that holds numbers."""
        from myrafgui.plot import PlotWindow  # matplotlib is loaded with the first plot

        current = self.ui.table.currentIndex().column()
        window = PlotWindow(self.model.table[self.model.rows],
                            self.model.names[current] if current >= 0 and self.model.numeric(current) else None)
        self.main.add_window(window, f"Plot · {self.title}", 640, 480)
        return window

    def _context_menu(self, position: QtCore.QPoint) -> None:
        menu = QtWidgets.QMenu(self)
        if self.marks is not None:
            menu.addActions([self.marks_action, self.show_action, self.photometry_action])
            menu.addSeparator()
        menu.addActions([self.copy_action, self.export_action, self.plot_action])
        self.main.show_menu(menu, self.ui.table.viewport().mapToGlobal(position))
