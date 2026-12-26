"""The header forms: Header (headers and history), Hselect (chosen keywords) and the header calculator.

- Header shows, in a result window, the headers of the chosen files
  (``header``), the operations MYRaf recorded in them or every ``HISTORY``
  card (``history``), or every card as text, ``COMMENT`` and ``HISTORY``
  included (``pure_header``). The library leaves out the keywords that only
  describe the pixel array (``BITPIX``, ``NAXIS``...).
- Hselect shows chosen keywords of the chosen files (``hselect``), one row
  per file and keyword; one a file lacks keeps an empty row. The keywords
  offered are those of the file last clicked in the tree, with its values;
  others can be typed.
- Header calculator is ``myraf hcalc``: JD, HJD, BJD, airmass and altitude,
  shown in a result window (``timing``) and, when asked, written to the
  headers (``set_timing``); or a header time moved into another keyword
  (``shift_time``). An empty field means the default it shows in grey. The
  lists offer keywords of the file last clicked, and observatories (the user's
  own are kept in Tools → Observatories). The options are kept, but a target and
  an exposure only as keywords: others would give wrong times for other images.

Header and Hselect only read. Editing headers is the Hedit window's (:mod:`myrafgui.hedit`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from astropy.table import QTable
from PySide6 import QtCore, QtWidgets

from myrafgui import style
from myrafgui.forms.base import BaseForm, Operation, name_entries, read_number
from myrafgui.forms.observatories import read_sites
from myrafgui.hedit import Cards, read_cards, show_value
from myrafgui.keywords import KeywordPicker
from myrafgui.messages import error_text
from myrafgui.ui.ui_header import Ui_Header
from myrafgui.ui.ui_header_calculator import Ui_HeaderCalculator
from myrafgui.widgets import offer, search_list
from myraflib._timing import AIRMASS_TYPES, KEYS, timing_table
from myraflib.config import config
from myraflib.fitsarray import FitsArray
from myraflib.utils import Fixer

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

logger = logging.getLogger(__name__)

TIME, EXPOSURE = "DATE-OBS", "EXPTIME"  # the library's default keywords
UNITS = ("s", "min", "h", "d", "month", "year")  # in the order of the form's list
FORMULAS = ("iraf", "sec z")  # the same, by the names in the settings
CALCULATOR, MOVED = "edit.timing", "edit.shift_time"
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def cards_table(images: FitsArray) -> QTable:
    """Return every header card as text, one row per card: ``image, card``."""
    rows = [(label, line.rstrip()) for label, header in zip(images.labels(), images.pure_header(), strict=True)
            for line in header.tostring(sep="\n", endcard=False, padding=False).rstrip().split("\n")]
    return QTable(rows=rows, names=("image", "card"), dtype=(str, str))


class HeaderForm(BaseForm):
    """The files' headers or their history, in a result window."""

    title = "Header"

    def build(self) -> None:
        self.form = Ui_Header()
        self.form.setupUi(self.ui.body)
        self.showing = self.title  # what the last run read, for the result's title

    def operation(self) -> Operation:
        if self.form.myrafHistory.isChecked():
            self.showing = "MYRaf history"
            return lambda images: images.history()
        if self.form.allHistory.isChecked():
            self.showing = "HISTORY"
            return lambda images: images.history(myraf_only=False)
        if self.form.cards.isChecked():
            self.showing = "Header cards"
            return cards_table
        self.showing = self.title
        return lambda images: images.header()

    def done(self, result: Any) -> None:
        if len(result):
            self.main.show_table(result, f"{self.showing} · {self.subject}")
        else:
            self.main.show_message(f"{self.showing}: nothing in {self.subject}")


class CurrentHeader(QtCore.QObject):
    """The header of the file last clicked in the tree, read again when MYRaf changes that file."""

    changed = QtCore.Signal()

    def __init__(self, window: MainWindow, parent: QtCore.QObject) -> None:
        super().__init__(parent)
        self.main = window
        self.path: Path | None = None
        self.cards: Cards = {}
        self.error = ""  # why the file cannot be read
        self._pending = False
        window.files.selection_changed.connect(self._tree_changed)
        window.files_changed.connect(self._files_changed)
        self.read()

    def read(self) -> None:
        """Read the header of the file last clicked (without one, of the file read before)."""
        self.path = self.main.files.current_file() or self.path
        self.cards, self.error = {}, ""
        if self.path is not None:
            try:
                self.cards = read_cards(self.path)
            except Exception as exc:
                logger.warning("cannot read the header of %s: %s", self.path, exc)
                self.error = error_text(exc)
        self.changed.emit()

    def _tree_changed(self) -> None:
        """Follow the tree once it has settled."""
        if not self._pending:
            self._pending = True
            QtCore.QTimer.singleShot(0, self, self._follow)

    def _follow(self) -> None:
        self._pending = False
        path = self.main.files.current_file()
        if path is not None and path != self.path:
            self.read()

    def _files_changed(self, paths: Sequence[Path]) -> None:
        if self.path in paths:
            self.read()


class HeaderKeywords(KeywordPicker):
    """Choosing among the keywords of the file last clicked in the tree, shown with their values."""

    def __init__(self, window: MainWindow, tip: str) -> None:
        super().__init__(tip, "Order in the table", typing=True)
        self.header = CurrentHeader(window, self)
        self.header.changed.connect(self._list)
        self._list()

    def _list(self) -> None:
        path, error = self.header.path, self.header.error
        if path is None:
            source = "Click a file to list its keywords"
        else:
            source = f"{path.name}: cannot be read ({error})" if error else f"Keywords of {path.name}"
        self.set_keywords({key: show_value(value) for key, (value, _) in self.header.cards.items()}, source)


class HselectForm(BaseForm):
    """Chosen header keywords of the files, in a result window."""

    title = "Hselect"

    def build(self) -> None:
        self.picker = HeaderKeywords(self.main, "Tick the keywords to show")
        layout = QtWidgets.QVBoxLayout(self.ui.body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.picker)
        self.ui.formLayout.setStretchFactor(self.ui.body, 1)  # the lists take the window's free height

    def operation(self) -> Operation:
        keys = self.picker.chosen()
        if not keys:
            raise ValueError("tick the keywords to show, or type one and press Enter")
        return lambda images: images.hselect(keys)


def read_place(text: str) -> str | tuple[float, ...] | None:
    """Return the observatory typed: a name or keyword, ``(latitude, longitude, height)``, or ``None`` when empty."""
    parts = text.replace(",", " ").split()
    try:
        numbers = tuple(float(part) for part in parts)
    except ValueError:
        return text
    if numbers and len(numbers) != 3:
        raise ValueError("observatory: give latitude, longitude and height, such as 36.8 30.3 2500")
    return numbers or None


class HeaderCalculatorForm(BaseForm):
    """JD, HJD, BJD, airmass and altitude (``timing``, ``set_timing``), or a time moved (``shift_time``)."""

    title = "Header calculator"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_HeaderCalculator()
        self.form.setupUi(self.ui.body)
        style.set_role(self.form.note, "dim")
        self.table: QTable | None = None  # the values of the last run
        self.output_key = ""  # what the last run wrote a moved time to
        for names_of, names in ((self.form.airmass, AIRMASS_TYPES), (self.form.formula, FORMULAS),
                                (self.form.unit, UNITS)):
            name_entries(names_of, names)
        for box in (self.form.target, self.form.location, self.form.time, self.form.exposure, self.form.shiftKey):
            search_list(box)
        for box, default in ((self.form.target, "from the header: RA and DEC, else OBJECT"),
                             (self.form.location, "from the header: OBSGEO or SITELAT"),
                             (self.form.time, "mid-exposure"), (self.form.exposure, EXPOSURE),
                             (self.form.shiftKey, TIME)):
            cast(QtWidgets.QLineEdit, box.lineEdit()).setPlaceholderText(default)
        self.form.shift.toggled.connect(self._update_fields)
        self.form.write.toggled.connect(self._update_fields)
        self.form.formula.currentIndexChanged.connect(self._update_fields)
        self.form.exposure.editTextChanged.connect(self._update_note)
        self.header = CurrentHeader(self.main, self)
        self.header.changed.connect(self._offer)
        self._offer()
        self.sites: list[str] = []  # astropy's
        self._offer_places()
        self.main.observatories_changed.connect(self._offer_places)
        self.main.jobs.submit("Reading observatory names", read_sites, on_result=self._sites_read)
        self._update_fields()

    # ----- settings -----------------------------------------------------------

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        form = self.form
        timing = {"target": form.target, "location": form.location, "time": form.time, "exposure": form.exposure,
                  "west_longitude": form.westLongitude, "airmass": form.airmass, "formula": form.formula,
                  "scale": form.scale, "write": form.write, "iraf_keys": form.irafKeys}
        moved = {"unit": form.unit, "key": form.shiftKey, "output_key": form.outputKey}
        return {**{f"{CALCULATOR}.{name}": field for name, field in timing.items()},
                **{f"{MOVED}.{name}": field for name, field in moved.items()}}

    def values(self) -> dict[str, Any]:
        """Return the options without what is true for one set of images only: a target's name, or seconds."""
        values = super().values()
        target, exposure = (self.form.target.currentText().strip().upper(), self.form.exposure.currentText().strip())
        if target and target not in self.header.cards:
            del values[f"{CALCULATOR}.target"]
        if exposure and not isinstance(Fixer.text_value(exposure), str):
            del values[f"{CALCULATOR}.exposure"]
        return values

    # ----- fields -------------------------------------------------------------

    def writes(self) -> bool:
        return self.form.shift.isChecked() or self.form.write.isChecked()

    def _update_fields(self) -> None:
        self.form.pages.setCurrentWidget(self.form.shiftPage if self.form.shift.isChecked() else self.form.timingPage)
        self.form.irafKeys.setEnabled(self.form.write.isChecked())
        self.form.scale.setEnabled(self.form.formula.currentIndex() == 0)
        self.ui.outputRow.setEnabled(self.writes())

    def _offer(self) -> None:
        """Offer the keywords of the file last clicked in the lists they fit; what is typed stays."""
        values = {key: value for key, (value, _) in self.header.cards.items()}
        times = [key for key, value in values.items() if isinstance(value, str) and DATE.match(value)]
        offer(self.form.time, times)
        offer(self.form.shiftKey, times)
        offer(self.form.target, [key for key, value in values.items() if isinstance(value, str) and key not in times])
        offer(self.form.exposure, [key for key, value in values.items() if isinstance(value, int | float)
                                   and not isinstance(value, bool) and ("EXP" in key or "TIME" in key)])
        self._update_note()

    def _sites_read(self, sites: list[str]) -> None:
        self.sites = sites
        self._offer_places()

    def _offer_places(self) -> None:
        offer(self.form.location, config.own_observatories() + self.sites)

    def _update_note(self) -> None:
        """Say when the file last clicked lacks the exposure keyword: the library then takes 0 seconds."""
        key = self.form.exposure.currentText().strip().upper() or EXPOSURE
        lacks = bool(self.header.cards) and isinstance(Fixer.text_value(key), str) and key not in self.header.cards
        self.form.note.setText(f"{self.header.path.name} has no {key}: its exposure counts as 0"
                               if lacks and self.header.path is not None else "")

    def operation(self) -> Operation:
        self.table = None
        return self._shift() if self.form.shift.isChecked() else self._timing()

    def _shift(self) -> Operation:
        amount = read_number(self.form.amount.text().strip(), "amount")
        unit = self.form.unit.currentData()
        key = self.form.shiftKey.currentText().strip().upper() or TIME
        output_key = self.output_key = self.form.outputKey.text().strip().upper() or KEYS["time"]
        return lambda images, save_to: images.shift_time(amount, unit, key=key, output_key=output_key,
                                                         save_to=save_to)

    def _timing(self) -> Operation:
        write = self.form.write.isChecked()
        iraf_keys = write and self.form.irafKeys.isChecked()
        time = self.form.time.currentText().strip().upper()  # a keyword, or "mid" as the library writes it
        options: dict[str, Any] = {
            "target": self.form.target.currentText().strip() or None,
            "location": read_place(self.form.location.currentText().strip()),
            "time": "mid" if time in ("", "MID") else time,
            "exposure": Fixer.text_value(self.form.exposure.currentText().strip() or EXPOSURE),
            "west_longitude": self.form.westLongitude.isChecked(),
            "airmass": self.form.airmass.currentData(),
            "scale": (read_number(self.form.scale.text().strip(), "scale height")
                      if self.form.formula.currentIndex() == 0 else None),
        }

        def run(images: FitsArray, save_to: Path | None = None) -> FitsArray | None:
            values = images.timing(**options)
            self.table = timing_table(images.labels(), values, iraf_keys)
            return images.set_timing(**options, iraf_keys=iraf_keys, values=values, save_to=save_to) if write else None

        return run

    def done(self, result: Any) -> None:
        if self.table is not None:
            super().done(self.table)
        else:
            self.main.show_message(f"{self.title}: {self.output_key} written to {len(result)} image(s)")
