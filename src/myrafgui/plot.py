"""The plot window: one column of a result table against another, or its histogram (matplotlib).

It draws the rows the result window showed when it was opened. Times are
drawn as dates. The toolbar under the controls zooms, pans and saves the
picture. Magnitudes start with the axis upside down (bright at the top).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt
from astropy.time import Time
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.dates import AutoDateLocator, ConciseDateFormatter
from matplotlib.figure import Figure
from PySide6 import QtWidgets

from myrafgui import style
from myrafgui.ui.ui_plot import Ui_Plot
from myraflib.tables import plain_table

ROW = "row"  # the X choice that is not a column: 1, 2, 3...
POINTS, LINE, HISTOGRAM = range(3)  # the Kind box's rows


class PlotWindow(QtWidgets.QWidget):
    """A plot with its controls; see the module's description."""

    def __init__(self, table: Any, column: str | None = None) -> None:
        """Plot ``table``, starting with ``column`` as Y (default: a magnitude, else the first measured column)."""
        super().__init__()
        self.ui = Ui_Plot()
        self.ui.setupUi(self)
        self.titles: dict[str, str] = {ROW: ROW}
        self.values: dict[str, npt.NDArray[Any]] = {ROW: np.arange(1, len(table) + 1)}
        self.magnitudes: set[str] = set()
        times = {name for name in table.colnames if isinstance(table[name], Time)}
        plain = plain_table(table)
        for name in plain.colnames:
            self._add(name, plain[name], name in times)
        numbers = [name for name in self.values if name != ROW and name not in times]
        self.ui.x.addItems(list(self.values))
        self.ui.y.addItems(numbers)
        measured = [name for name in numbers if self.values[name].dtype.kind == "f"]
        self.ui.x.setCurrentText(next(iter(sorted(times)), ROW))
        self.ui.y.setCurrentText(column or next((name for name in measured if name in self.magnitudes),
                                                next(iter(measured or numbers), "")))
        self.figure = Figure(layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        self.ui.toolbarLayout.addWidget(self.toolbar)
        self.ui.canvasLayout.addWidget(self.canvas)
        self._y_changed()
        self.ui.x.currentIndexChanged.connect(lambda index: self.draw())
        self.ui.y.currentIndexChanged.connect(lambda index: self._y_changed())
        self.ui.kind.currentIndexChanged.connect(lambda index: self.draw())
        self.ui.invert.toggled.connect(lambda on: self.draw())

    def _add(self, name: str, column: Any, time: bool) -> None:
        """Keep a column that can be drawn: numbers (missing ones as NaN), or times as dates."""
        values = np.ma.getdata(np.asarray(column))
        missing = np.ma.getmaskarray(column)
        if values.ndim != 1:
            return
        if time:
            values = np.where(missing, "NaT", values).astype("datetime64[ms]")
        elif values.dtype.kind not in "iuf":
            return
        elif missing.any():
            values = np.where(missing, np.nan, values)
        unit = str(column.unit or "")
        self.values[name] = values
        self.titles[name] = f"{name} ({unit})" if unit else name
        if unit == "mag" and "err" not in name:
            self.magnitudes.add(name)

    def _y_changed(self) -> None:
        """Turn the axis upside down for magnitudes, then draw."""
        self.ui.invert.blockSignals(True)
        self.ui.invert.setChecked(self.ui.y.currentText() in self.magnitudes)
        self.ui.invert.blockSignals(False)
        self.draw()

    def retheme(self) -> None:
        """Draw again, in the colours of a theme chosen while the window is open."""
        self.draw()

    def draw(self) -> None:
        """Draw the plot the controls ask for."""
        x, y, kind = self.ui.x.currentText(), self.ui.y.currentText(), self.ui.kind.currentIndex()
        self.ui.x.setEnabled(kind != HISTOGRAM)
        self.ui.invert.setEnabled(kind != HISTOGRAM)
        theme = style.colours()
        self.figure.clear()
        self.figure.set_facecolor(theme.window)
        axes = self.figure.add_subplot()
        axes.set_facecolor(theme.view)
        axes.tick_params(colors=theme.text, which="both")
        for spine in axes.spines.values():
            spine.set_color(theme.dim)
        for label in (axes.xaxis.label, axes.yaxis.label):
            label.set_color(theme.text)
        axes.xaxis.get_offset_text().set_color(theme.text)
        axes.yaxis.get_offset_text().set_color(theme.text)
        values = self.values[y]
        if kind == HISTOGRAM:
            finite = values[np.isfinite(values)]
            axes.hist(finite, bins="auto" if len(finite) < 100_000 else 200, color=theme.accent)
            axes.set_xlabel(self.titles[y])
            axes.set_ylabel("rows")
        else:
            across = self.values[x]
            if kind == LINE:  # joined in the order of X, whatever the table's order
                order = np.argsort(across, kind="stable")
                axes.plot(across[order], values[order], "-", color=theme.accent)
            else:
                axes.plot(across, values, "o", markersize=4, color=theme.accent)
            if across.dtype.kind == "M":  # short dates that do not run into each other
                locator = AutoDateLocator()
                axes.xaxis.set_major_locator(locator)
                axes.xaxis.set_major_formatter(ConciseDateFormatter(locator))
            axes.set_xlabel(self.titles[x])
            axes.set_ylabel(self.titles[y])
            if self.ui.invert.isChecked():
                axes.invert_yaxis()
        self.toolbar.update()  # forget the zoom history of the plot before
        self.canvas.draw_idle()
