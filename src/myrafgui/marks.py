"""Marks on the images for the rows of result tables: the stars found, the positions measured.

A result window with pixel positions has a :class:`TableMarks`. While its
Marks button is on, it is one of the :class:`Layers` of the main window, which
every viewer draws on the images it shows: each image gets the marks of its
own rows. The marks only show; picking (:mod:`myrafgui.picking`) is something
else, and is drawn over them.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from PySide6 import QtCore

from myrafgui.picking import draw_marks
from myrafgui.references import file_of
from myraflib.tables import position_columns

COLOURS = ("deepskyblue", "magenta", "yellow", "tomato")  # one for each table with marks, then again


IMAGE_COLUMNS = ("image", "file")  # which image a row is of: photometry's tables call it file


def mark_columns(names: Sequence[str]) -> tuple[str, str, str] | None:
    """Return the columns with the image and the pixel position, or ``None`` for a table without them."""
    image = next((name for name in IMAGE_COLUMNS if name in names), None)
    pair = position_columns(names)
    return None if image is None or pair is None else (image, *pair)


class TableMarks(QtCore.QObject):
    """The positions of a table's rows, by image; see the module's description."""

    changed = QtCore.Signal()

    def __init__(self, images: npt.NDArray[Any], xs: npt.NDArray[Any], ys: npt.NDArray[Any], names: Sequence[str],
                 parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.points = np.column_stack([xs, ys]).astype(np.float64)
        self.names = list(names)
        self.colour = COLOURS[0]
        labels, first, place = np.unique(images.astype(str), return_index=True, return_inverse=True)
        self._image = place
        self._labels = [Path(label) for label in labels.tolist()]
        order = np.argsort(place, kind="stable")
        rows = np.split(order, np.cumsum(np.bincount(place, minlength=len(labels)))[:-1])
        self.images = {self._labels[i]: rows[i] for i in np.argsort(first)}  # rows by image, in the table's order
        self.shown = np.ones(len(self.points), dtype=bool)
        self.selected = np.zeros(len(self.points), dtype=bool)

    def set_rows(self, shown: npt.NDArray[np.intp], selected: npt.NDArray[np.intp]) -> None:
        """Mark only the rows ``shown``, those ``selected`` highlighted."""
        for mask, rows in ((self.shown, shown), (self.selected, selected)):
            mask[:] = False
            mask[rows] = True
        self.changed.emit()

    def on(self, path: Path) -> npt.NDArray[np.intp]:
        """Return the rows marked on the image ``path``."""
        rows = self.images.get(path, np.empty(0, dtype=np.intp))
        return rows[self.shown[rows] & np.isfinite(self.points[rows]).all(axis=1)]

    def place(self, row: int) -> tuple[Path, float, float]:
        """Return the image and the position of a row."""
        x, y = self.points[row].tolist()
        return self._labels[self._image[row]], x, y

    def files(self) -> list[Path]:
        """Return the images that are files on disk, in the table's order."""
        return [path for path in self.images if file_of(path).is_file()]

    def draw(self, path: Path, view: Any, context: Any) -> None:
        """Draw the marks of the image ``path`` on ``view``."""
        rows = self.on(path)
        # a star has a row for each aperture: one mark, highlighted when any of them is selected
        points, first, mark = np.unique(self.points[rows], axis=0, return_index=True, return_inverse=True)
        draw_marks(view, context, points, [self.names[row] for row in rows[first].tolist()],
                   set(mark[self.selected[rows]].tolist()), self.colour)


class Layers(QtCore.QObject):
    """The marks drawn on every viewer's images."""

    changed = QtCore.Signal()

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.marks: list[TableMarks] = []

    def add(self, marks: TableMarks) -> None:
        """Draw ``marks``, in a colour no other has if there is one left."""
        if marks in self.marks:
            return
        used = [other.colour for other in self.marks]
        marks.colour = min(COLOURS, key=used.count)
        self.marks.append(marks)
        marks.changed.connect(self.changed)
        self.changed.emit()

    def remove(self, marks: TableMarks) -> None:
        """Stop drawing ``marks``."""
        if marks in self.marks:
            self.marks.remove(marks)
            marks.changed.disconnect(self.changed)
            self.changed.emit()

    def draw(self, path: Path, view: Any, context: Any) -> None:
        """Draw every table's marks of the image ``path`` on ``view``."""
        for marks in self.marks:
            marks.draw(path, view, context)
