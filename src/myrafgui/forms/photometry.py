"""The Photometry form: ``photometry`` of the marked stars, as IRAF's ``phot``, with star tracking.

Without tracking, the same positions are measured on every image. With it,
they are given on one image, the reference, and followed through the others;
without positions, the reference's own stars are measured. The reference is
the image the stars were marked on unless another is chosen: the viewer may
have moved on to another frame since.

The options are kept in the settings under v3's keys, where v3 had them; the
stars and the reference are not, as they belong to one set of images.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from PySide6 import QtWidgets

from myrafgui import style
from myrafgui.choosing import ImageBox
from myrafgui.forms.base import BaseForm, Operation, read_number
from myrafgui.forms.header import HeaderKeywords
from myrafgui.picking import Point
from myrafgui.positions import PositionsBox
from myrafgui.ui.ui_photometry import Ui_Photometry
from myrafgui.widgets import offer, search_list
from myraflib.config import config
from myraflib.fits import Fits
from myraflib.utils import Fixer

SETTINGS = "operations.photometry"
AUTO = "auto"  # the library's own choice of centring
PLACED = {"match": "matched", "wcs": "placed by the WCS", "none": "not matched", "skipped": "skipped"}


def read_apertures(text: str) -> list[float]:
    """Return the radii typed, separated by spaces or commas; raise ``ValueError`` when there is none."""
    radii = [read_number(part, "apertures") for part in text.replace(",", " ").split()]
    if not radii:
        raise ValueError("give the radius of an aperture, in pixels")
    return radii


class PhotometryForm(BaseForm):
    """Measure stars; the table opens in a result window."""

    title = "Photometry"

    def build(self) -> None:
        self.form = Ui_Photometry()
        self.form.setupUi(self.ui.body)
        self.tracked = False  # whether the last run tracked the stars
        self.ui.formLayout.setStretchFactor(self.ui.body, 1)  # the list takes the window's free height
        for page, button in enumerate((self.form.starsTab, self.form.optionsTab, self.form.headersTab)):
            style.set_role(button, "switcher")
            button.toggled.connect(lambda on, page=page: self.form.pages.setCurrentIndex(page) if on else None)
        style.set_role(self.form.note, "dim")
        self.reference = ImageBox(self, "")
        self.form.referenceLayout.addWidget(self.reference)
        self.positions = PositionsBox(self)
        self.form.positionsLayout.addWidget(self.positions)
        self.headers = HeaderKeywords(self.main, "Tick the keywords to add to the table, as KEYWORD_hea")
        self.form.headersLayout.addWidget(self.headers)
        for box in (self.form.itime, self.form.epadu):
            search_list(box)
        self.headers.header.changed.connect(self._offer)
        self.form.track.toggled.connect(self._update_fields)
        self.form.calgorithm.currentIndexChanged.connect(self._update_fields)
        self.reference.changed.connect(self._update_fields)
        self.positions.picker.changed.connect(self._update_fields)
        self._offer()
        self._update_fields()

    # ----- settings -----------------------------------------------------------

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        """Return the fields whose setting is what they hold."""
        names = {"annulus": self.form.annulus, "dannulus": self.form.dannulus, "cbox": self.form.cbox,
                 "exposure": self.form.itime, "epadu": self.form.epadu, "readnoise": self.form.readnoise,
                 "fwhm_gauss": self.form.fwhmGauss, "track": self.form.track}
        return {"ZMag": self.form.zmag, **{f"{SETTINGS}.{name}": field for name, field in names.items()}}

    def load_settings(self, read: Callable[[str], Any] | None = None) -> None:
        """Fill the fields; v3's empty list of apertures and its exposure "None" are IRAF's defaults."""
        read = read or config.get
        super().load_settings(read)
        if self.form.itime.currentText().strip().lower() in ("", "none"):
            self.form.itime.setEditText("1")
        radii = read(f"{SETTINGS}.apertures") or config.default(f"{SETTINGS}.apertures")
        self.form.apertures.setText(" ".join(str(radius) for radius in radii))
        for box, name in ((self.form.salgorithm, "salgorithm"), (self.form.calgorithm, "calgorithm")):
            box.setCurrentText(read(f"{SETTINGS}.{name}"))  # a name not in the list changes nothing
        self.headers.choose([str(key) for key in read(f"{SETTINGS}.headers_to_extract")])

    def values(self) -> dict[str, Any]:
        return {**super().values(), f"{SETTINGS}.apertures": read_apertures(self.form.apertures.text()),
                f"{SETTINGS}.salgorithm": self.form.salgorithm.currentText(),
                f"{SETTINGS}.calgorithm": self.form.calgorithm.currentText(),
                f"{SETTINGS}.headers_to_extract": self.headers.chosen()}

    # ----- fields -------------------------------------------------------------

    def _offer(self) -> None:
        """Offer the keywords with a number, of the file last clicked in the tree, for the exposure and the gain."""
        numbers = [key for key, (value, _) in self.headers.header.cards.items()
                   if isinstance(value, int | float) and not isinstance(value, bool)]
        offer(self.form.itime, [key for key in numbers if "EXP" in key or "TIME" in key])
        offer(self.form.epadu, [key for key in numbers if "GAIN" in key or "EPADU" in key])

    def _update_fields(self) -> None:
        """Enable the fields in use, and say which image the positions are on."""
        track, marked = self.form.track.isChecked(), self._marked_on()
        self.reference.setEnabled(track)
        self.form.referenceLabel.setEnabled(track)
        cast(QtWidgets.QLineEdit, self.reference.ui.image.lineEdit()).setPlaceholderText(
            "the first of the files" if marked is None else f"{marked.name}, where the stars were marked")
        note = ""
        if track and marked is not None:
            try:
                other = self.reference.path()
            except ValueError:
                other = None  # half typed; Run says what is wrong
            if other not in (None, marked):
                note = f"The stars were marked on {marked.name}: they are taken as positions on the reference"
        elif track and not self.positions.points():
            note = "No position given: the reference's own stars are measured"
        self.form.note.setText(note)
        self.form.note.setVisible(bool(note))
        centring = self.form.calgorithm.currentText()
        self.form.cbox.setEnabled(centring == "centroid" or centring == AUTO and track)

    def _marked_on(self) -> Path | None:
        """Return the image the stars were marked on, if there are any and it is known."""
        return self.positions.picker.marked_on if self.positions.points() else None

    def use(self, points: list[Point], path: Path) -> None:
        """Measure ``points`` of the image ``path`` (a result table's "Use in Photometry")."""
        self.form.starsTab.setChecked(True)
        self.positions.use(points, path)

    # ----- running ------------------------------------------------------------

    def operation(self) -> Operation:
        form, points, track = self.form, self.positions.points(), self.form.track.isChecked()
        if not points and not track:
            raise ValueError("mark the stars to measure, or track those of a reference image")
        path = (self.reference.path() or self._marked_on()) if track else None

        def number(field: QtWidgets.QLineEdit, name: str) -> float:
            return read_number(field.text().strip(), name)

        def number_or_key(box: QtWidgets.QComboBox, name: str) -> float | str:
            value = Fixer.text_value(box.currentText())
            if isinstance(value, bool) or value == "":
                raise ValueError(f"give the {name}: a number, or a header keyword")
            return cast("float | str", value)

        centring = form.calgorithm.currentText()
        options: dict[str, Any] = {
            "apertures": read_apertures(form.apertures.text()), "annulus": number(form.annulus, "sky ring's radius"),
            "dannulus": number(form.dannulus, "sky ring's width"), "salgorithm": form.salgorithm.currentText(),
            "calgorithm": None if centring == AUTO else centring, "cbox": number(form.cbox, "centring box"),
            "zmag": number(form.zmag, "zero point"), "itime": number_or_key(form.itime, "exposure time"),
            "epadu": number_or_key(form.epadu, "gain"), "readnoise": number(form.readnoise, "read noise"),
            "headers": self.headers.chosen(), "fwhm_gauss": form.fwhmGauss.isChecked(), "track": track,
        }
        self.tracked = track
        return lambda images: images.photometry(
            points or None, reference=0 if path is None else Fits.from_path(path), **options)

    def done(self, result: Any) -> None:
        """Open the table; after tracking, mark where the stars were measured and say how the images were placed."""
        window = self.main.show_table(result, f"{self.title} · {self.subject}")
        if self.tracked:
            window.show_marks()
            counts = Counter(result.meta["tracking"].values())
            placed = ", ".join(f"{counts[how]} {words}" for how, words in PLACED.items() if counts[how])
            self.main.show_message(f"{self.title}: {len(self.paths)} image(s): {placed}")
