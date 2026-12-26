"""The WCS form: pixels to RA and Dec (``pixels_to_skys``), back (``skys_to_pixels``), and Simbad (``map_to_sky``)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6 import QtWidgets

from myrafgui.forms.base import BaseForm, Operation, name_entries
from myrafgui.positions import PositionsBox
from myrafgui.ui.ui_wcs import Ui_Wcs
from myraflib.choices import simbad_servers
from myraflib.config import SIMBAD_SERVER
from myraflib.errors import CoordinateError
from myraflib.positions import parse_coords

PIXELS, SKYS, SIMBAD = range(3)  # the entries of the list, and their pages


def read_skys(text: str) -> list[str]:
    """Return the sky positions typed, one per line (blank lines skipped); raise ``ValueError`` for a wrong one."""
    lines = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            parse_coords(skys=[line])
        except CoordinateError:
            raise ValueError(f"line {number}: {line.strip()!r} is not a position; "
                             "give RA and Dec, such as 05:41:00 -02:27:00 or 85.25 -2.45") from None
        lines.append(line)
    if not lines:
        raise ValueError("give the RA and Dec of a position")
    parse_coords(skys=lines)  # all of them one way
    return lines


class WcsForm(BaseForm):
    """Convert between pixels and the sky; the table opens in a result window."""

    title = "WCS"
    shared = (SIMBAD_SERVER,)

    def build(self) -> None:
        self.form = Ui_Wcs()
        self.form.setupUi(self.ui.body)
        self.found = PIXELS  # what the last run worked out
        self.ui.formLayout.setStretchFactor(self.ui.body, 1)  # the lists take the window's free height
        self.positions = PositionsBox(self)
        self.form.positionsLayout.addWidget(self.positions)
        self.form.server.addItems(servers := simbad_servers())
        name_entries(self.form.server, servers)
        self.form.convert.currentIndexChanged.connect(self._show_page)

    def _show_page(self, row: int) -> None:
        self.form.pages.setCurrentIndex(row)
        if row != PIXELS:
            self.positions.finish()

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {SIMBAD_SERVER: self.form.server}

    def operation(self) -> Operation:
        self.found = self.form.convert.currentIndex()
        if self.found == SIMBAD:
            server = self.form.server.currentText()
            return lambda images: images.map_to_sky(server)
        if self.found == SKYS:
            skys = read_skys(self.form.skys.toPlainText())
            return lambda images: images.skys_to_pixels(skys)
        points = self.positions.points()
        if not points:
            raise ValueError("give the positions: pick them on the image, or type x and y")
        return lambda images: images.pixels_to_skys(points)

    def done(self, result: Any) -> None:
        """Open the table; mark where the sky positions or the objects are on the images."""
        if self.found == PIXELS:
            super().done(result)
        elif len(result):
            self.show_marked(result)
        else:
            self.main.show_message(f"{self.title}: Simbad has no object in {self.subject}")
