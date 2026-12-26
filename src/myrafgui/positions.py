"""The list of positions a form works on: picked on the image, typed, pasted, detected or read from a file.

:class:`PositionsBox` goes into a form (Statistics, Photometry, WCS). It
owns a :class:`myrafgui.picking.MarkPicker`, so the list and the marks on the
image always show the same thing: a change or a selection in one shows in the
other.

- "Pick on image" picks on the viewer used last; without one, the files
  chosen in the tree are opened first.
- The last, empty row takes a new position; pasting takes one ``x y`` per line.
- Detect replaces the list with the stars ``daofind`` finds (its defaults).
- Load reads any table with pixel positions, or with RA and Dec (in the units of
  the columns, or in degrees; placed with the image's WCS). Rows without a
  position are left out. Save writes ``id, x, y`` and, with a WCS, ``ra, dec``
  in degrees, which the CLI's ``--positions`` reads too.

Positions are 0-based pixels.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.table import QTable
from astropy.wcs import WCS
from PySide6 import QtCore, QtWidgets

from myrafgui import style
from myrafgui.picking import MarkPicker, PickButton, Point, sky_columns
from myrafgui.results import TableModel, export_table
from myrafgui.ui.ui_positions import Ui_Positions
from myrafgui.viewer import celestial_wcs, sky_position
from myraflib import _sky
from myraflib._astrometry import table_positions
from myraflib.fits import Fits
from myraflib.utils import Fixer

if TYPE_CHECKING:
    from myrafgui.forms.base import BaseForm

logger = logging.getLogger(__name__)

Index = QtCore.QModelIndex | QtCore.QPersistentModelIndex

TITLES = ("x", "y", "RA", "Dec")
TABLES = "Tables (*.ecsv *.csv *.fits *.vot *.txt *.dat);;All files (*)"
NUMBER = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"


def parse_positions(text: str) -> list[Point]:
    """Return the positions in ``text``, one ``x y`` or ``x, y`` per line (blank lines skipped)."""
    points = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        match = re.fullmatch(rf"\s*({NUMBER})\s*[\s,;]\s*({NUMBER})\s*", line)
        if match is None:
            raise ValueError(f"line {number}: {line.strip()!r} is not a position; give x y, counted from 0")
        points.append((float(match[1]), float(match[2])))
    return points


def table_points(table: QTable, wcs: WCS | None) -> list[Point]:
    """Return the pixel positions of ``table``, leaving out rows without one; sky positions are placed with ``wcs``."""
    found = table_positions(table)
    if isinstance(found, SkyCoord):
        if wcs is None:
            raise ValueError("RA and Dec need an image with a WCS: open it, or pick on it, first")
        found = np.column_stack(_sky.to_pixels(wcs, found))
    return [(x, y) for x, y in found[np.isfinite(found).all(axis=1)].tolist()]


class PositionsModel(QtCore.QAbstractTableModel):
    """A picker's marks as rows, and one empty row at the end to type a new one."""

    def __init__(self, picker: MarkPicker, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.picker = picker
        self.points = list(picker.points)
        self.typed: dict[int, float] = {}  # the empty row, while only one of its numbers is typed
        self._sky: dict[Point, tuple[str, str]] = {}
        picker.image_changed.connect(self._image_changed)

    def update(self) -> None:
        """Show the picker's list (the box calls this when it changed).

        Rows come and go at the end, so the view stays where it is.
        """
        if self.points == self.picker.points:
            return
        points, old = list(self.picker.points), len(self.points)
        parent = QtCore.QModelIndex()
        if len(points) > old:
            self.beginInsertRows(parent, old, len(points) - 1)
            self.points = points
            self.endInsertRows()
        elif len(points) < old:
            self.beginRemoveRows(parent, len(points), old - 1)
            self.points = points
            self.endRemoveRows()
        self.points = points
        self._refresh()

    def _refresh(self) -> None:
        self.dataChanged.emit(self.index(0, 0), self.index(len(self.points), len(TITLES) - 1))

    def _image_changed(self) -> None:
        self._sky.clear()
        self._refresh()

    def rowCount(self, parent: Index = QtCore.QModelIndex()) -> int:  # noqa: N802, B008 (Qt's name and default)
        return 0 if parent.isValid() else len(self.points) + 1

    def columnCount(self, parent: Index = QtCore.QModelIndex()) -> int:  # noqa: N802, B008 (Qt's name and default)
        return 0 if parent.isValid() else len(TITLES)

    def headerData(self, section: int, orientation: QtCore.Qt.Orientation,  # noqa: N802 (Qt's name)
                   role: int = QtCore.Qt.ItemDataRole.DisplayRole) -> Any:
        if role == QtCore.Qt.ItemDataRole.ToolTipRole and orientation == QtCore.Qt.Orientation.Horizontal:
            return "Pixels, counted from 0" if section < 2 else "ICRS, from the WCS of the image picked on"
        if role != QtCore.Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == QtCore.Qt.Orientation.Horizontal:
            return TITLES[section]
        return str(section + 1) if section < len(self.points) else "+"

    def data(self, index: Index, role: int = QtCore.Qt.ItemDataRole.DisplayRole) -> Any:
        row, column = index.row(), index.column()
        if role not in (QtCore.Qt.ItemDataRole.DisplayRole, QtCore.Qt.ItemDataRole.EditRole):
            return None
        if row >= len(self.points):
            return f"{self.typed[column]:.2f}" if column in self.typed else ""
        point = self.points[row]
        if column < 2:
            return f"{point[column]:.2f}" if role == QtCore.Qt.ItemDataRole.DisplayRole else repr(point[column])
        if self.picker.wcs is None:
            return ""
        if point not in self._sky:  # only the rows in view are asked for
            self._sky[point] = sky_position(self.picker.wcs, *point)
        return self._sky[point][column - 2]

    def flags(self, index: Index) -> QtCore.Qt.ItemFlag:
        flags = super().flags(index)
        if index.column() < 2:
            flags |= QtCore.Qt.ItemFlag.ItemIsEditable
        if index.row() >= len(self.points):  # not a mark yet
            flags &= ~QtCore.Qt.ItemFlag.ItemIsSelectable
        return flags

    def setData(self, index: Index, value: Any, role: int = QtCore.Qt.ItemDataRole.EditRole) -> bool:  # noqa: N802
        """Take a number typed in ``x`` or ``y``; the empty row becomes a mark once it has both."""
        row, column = index.row(), index.column()
        try:
            number = float(str(value).strip())
        except ValueError:
            return False
        if role != QtCore.Qt.ItemDataRole.EditRole or column > 1 or not np.isfinite(number):
            return False
        if row < len(self.points):
            point = self.points[row]
            self.picker.set_point(row, *((number, point[1]) if column == 0 else (point[0], number)))
            return True
        self.typed[column] = number
        if len(self.typed) == 2:
            point = (self.typed[0], self.typed[1])
            self.typed.clear()
            self.picker.add([point])
        else:
            self._refresh()
        return True


class PositionsBox(QtWidgets.QWidget):
    """The list of positions with its buttons; see the module's description."""

    def __init__(self, form: BaseForm) -> None:
        super().__init__(form)
        self.form, self.main = form, form.main
        self.ui = Ui_Positions()
        self.ui.setupUi(self)
        self.picker = MarkPicker(form.title, self)
        self.model = PositionsModel(self.picker, self)
        self._syncing = False
        table = self.ui.table
        table.setModel(self.model)
        table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        style.set_role(self.ui.summary, "dim")
        self.paste_action = self.picker.action("Paste", self.paste, "Ctrl+V")
        table.addActions([self.picker.remove_action, self.picker.undo_action, self.paste_action])
        for button, action in ((self.ui.removeButton, self.picker.remove_action),
                               (self.ui.removeAllButton, self.picker.remove_all_action),
                               (self.ui.undoButton, self.picker.undo_action),
                               (self.ui.snapButton, self.picker.snap_action)):
            button.setDefaultAction(action)
        self.pick_button = PickButton(self.ui.pickButton, self.picker, form)
        self.ui.detectButton.clicked.connect(lambda checked=False: self.detect())
        self.ui.loadButton.clicked.connect(lambda checked=False: self.load())
        self.ui.saveButton.clicked.connect(lambda checked=False: self.save())
        table.selectionModel().selectionChanged.connect(self._table_selected)
        self.picker.changed.connect(self._show)
        self.picker.selection_changed.connect(self._show)
        self.picker.image_changed.connect(self._show)
        self._show()

    def points(self) -> list[Point]:
        """Return the positions, in the order of the list."""
        return list(self.picker.points)

    # ----- the list and the image -----------------------------------------------

    def _show(self) -> None:
        """Show the picker's list and selection in the table, and count."""
        chosen, model = self.picker.selected, self.ui.table.selectionModel()
        self._syncing = True  # Qt moves the selection when rows come and go: that is not the user selecting
        self.model.update()
        self._syncing = False
        if self._table_rows() != chosen:
            selection = QtCore.QItemSelection()
            rows = np.array(sorted(chosen), dtype=int)
            for run in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):  # rows in a row are one range
                if len(run):
                    selection.select(self.model.index(int(run[0]), 0),
                                     self.model.index(int(run[-1]), len(TITLES) - 1))
            flags = QtCore.QItemSelectionModel.SelectionFlag
            self._syncing = True
            model.select(selection, flags.ClearAndSelect)
            self._syncing = False
            if len(chosen) == 1:
                self.ui.table.scrollTo(self.model.index(min(chosen), 0))
        self.ui.saveButton.setEnabled(bool(self.picker.points))
        where = f" on {self.picker.path.name}" if self.picker.path is not None and self.picker.points else ""
        self.ui.summary.setText(f"{self.picker.summary()}{where}")
        self.ui.summary.setToolTip(str(self.picker.path or ""))

    def _table_rows(self) -> set[int]:
        """Return the rows selected in the table."""
        ranges = list(self.ui.table.selectionModel().selection())
        return {row for each in ranges for row in range(each.top(), each.bottom() + 1)}

    def _table_selected(self) -> None:
        if not self._syncing:
            self.picker.select(self._table_rows())

    def pick(self, on: bool = True) -> None:
        """Start picking on the image, or stop (see :class:`myrafgui.picking.PickButton`)."""
        self.pick_button.pick(on)

    def finish(self) -> None:
        """End the picking."""
        self.picker.finish()

    # ----- filling the list ---------------------------------------------------------

    def paste(self) -> None:
        """Add the positions on the clipboard, one ``x y`` per line."""
        try:
            self.picker.add(parse_positions(QtWidgets.QApplication.clipboard().text()))
        except ValueError as exc:
            self.main.show_error("Not pasted", exc)

    def source(self) -> Path | None:
        """Return the image Detect works on: the one picked on, else shown last, else the first file chosen."""
        viewer = self.picker.viewer or self.main.last_viewer()
        if viewer is not None:
            return viewer.paths[viewer.index]  # also one that cannot be read, so that Detect says so
        chosen = self.main.files.targets()
        return chosen[1][0] if chosen is not None else None

    def detect(self) -> None:
        """Replace the list with the stars ``daofind`` finds, in the background."""
        path = self.source()
        if path is None:
            self.main.show_message("Detect: open an image, or select files, first", error=True)
            return

        def find(progress: Any, cancel: Any) -> Any:
            image = Fits.from_path(path)
            return image.daofind(), celestial_wcs(image.pure_header())

        def found(result: Any) -> None:
            table, wcs = result
            points = table_points(table, None)
            if points:
                self._fill(points, path, wcs)
            self.main.show_message(f"Detect: {len(points) or 'no'} star(s) on {path.name}")

        self.form.start(f"Detect · {path.name}", find, found)

    def _fill(self, points: list[Point], path: Path, wcs: WCS | None) -> None:
        if self.picker.viewer is None:
            self.picker.set_image(path, wcs)
        self.picker.replace(points, path)

    def use(self, points: list[Point], path: Path) -> None:
        """Replace the list with ``points`` measured on the image ``path``, once its header is read (for the WCS)."""
        def read(progress: Any, cancel: Any) -> Any:
            return celestial_wcs(Fits.from_path(path).pure_header())

        def filled(wcs: Any) -> None:
            self._fill(points, path, wcs)
            self.main.show_message(f"{self.form.title}: {len(points)} position(s) of {path.name}")

        self.form.start(f"Positions · {path.name}", read, filled)

    def load(self) -> None:
        """Ask for a table file and replace the list with its positions."""
        name, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load positions", "", TABLES)
        if not name:
            return
        viewer = self.main.last_viewer()
        if self.picker.path is None and viewer is not None and viewer.frame is not None:
            self.picker.look_at(viewer.frame)
        try:
            table = Fixer.read_table(name)
            points = table_points(table, self.picker.wcs)
            if not points:
                raise ValueError("no positions in it")
        except Exception as exc:
            logger.warning("cannot load positions from %s: %s", name, exc)
            self.main.show_error(f"{Path(name).name} not loaded", exc)
            return
        self.picker.replace(points)
        without = len(table) - len(points)
        self.main.show_message(f"Loaded {len(points)} position(s) from {Path(name).name}"
                               + (f"; {without} row(s) have none" if without else ""))

    def table(self) -> QTable:
        """Return the list as a table: ``id, x, y`` and, with a WCS, ``ra, dec`` in degrees."""
        points = self.points()
        table = QTable({"id": np.arange(1, len(points) + 1), "x": [x for x, _ in points], "y": [y for _, y in points]})
        if self.picker.wcs is not None:
            ra, dec = sky_columns(self.picker.wcs, points)
            table["ra"], table["dec"] = ra * u.deg, dec * u.deg
        return table

    def save(self) -> Path | None:
        """Ask for a file and write the list to it; return the file, or ``None`` when nothing was written."""
        name = self.picker.path.stem if self.picker.path is not None else self.form.title
        return export_table(self.main, self, TableModel(self.table()), f"{name} positions", "Save positions")
