"""The geometry forms: Shift, Rotate, Crop and Bin. Each changes the files, or makes copies with "Save to".

- Shift (``shift``) and Rotate (``rotate``) resample the pixels;
  :class:`ResamplingBox` holds how, and goes into the Align form too.
- Crop (``crop``) keeps a rectangle, drawn on an image or typed: the fields
  and the rectangle on the image always show the same thing.
- Bin (``bin``) joins blocks of pixels into one.

The shift, the angle and the rectangle belong to one set of images, and are not kept.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6 import QtWidgets

from myrafgui.forms.base import BaseForm, Operation, name_entries, read_number
from myrafgui.picking import PickButton, RectanglePicker
from myrafgui.ui.ui_bin import Ui_Bin
from myrafgui.ui.ui_crop import Ui_Crop
from myrafgui.ui.ui_resampling import Ui_Resampling
from myrafgui.ui.ui_rotate import Ui_Rotate
from myrafgui.ui.ui_shift import Ui_Shift
from myrafgui.widgets import align_labels
from myraflib._geometry import BIN_METHODS
from myraflib.utils import BOUNDARIES, FAST_INTERPOLANTS, INTERPOLANTS


RESAMPLING = "operations.transform.resampling"
INTERPOLANT, MATCH_IRAF, BOUNDARY, CONSTANT = (f"{RESAMPLING}.{name}" for name in (
    "interpolant", "match_iraf", "boundary", "constant"))
SHARED = (MATCH_IRAF, INTERPOLANT, BOUNDARY, CONSTANT)
BIN = "operations.transform.bin"


class ResamplingBox(QtWidgets.QWidget):
    """The options of every operation that resamples: interpolant, as IRAF or not, and pixels from outside.

    Align, Shift, Rotate and the Settings window have one, all for the same settings. Some interpolants there are
    only as IRAF has them: choosing one ticks that box, and without the tick it goes back to linear.
    """

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.ui = Ui_Resampling()
        self.ui.setupUi(self)
        self.ui.interpolant.addItems([name if name in FAST_INTERPOLANTS else f"{name} (as IRAF)"
                                      for name in INTERPOLANTS])
        name_entries(self.ui.interpolant, INTERPOLANTS)
        self.ui.boundary.addItems(BOUNDARIES)
        name_entries(self.ui.boundary, BOUNDARIES)
        self.ui.interpolant.currentIndexChanged.connect(self.update_fields)
        self.ui.boundary.currentIndexChanged.connect(self.update_fields)
        self.ui.matchIraf.toggled.connect(self._iraf_toggled)
        self.ui.interpolant.setCurrentText("linear")
        self.update_fields()

    def fields(self) -> dict[str, QtWidgets.QWidget]:
        """Return the fields by setting key; the tick comes first, as it may change the interpolant."""
        return {MATCH_IRAF: self.ui.matchIraf, INTERPOLANT: self.ui.interpolant, BOUNDARY: self.ui.boundary,
                CONSTANT: self.ui.constant}

    def _iraf_needed(self) -> bool:
        return self.ui.interpolant.currentData() not in (None, *FAST_INTERPOLANTS)

    def _iraf_toggled(self, on: bool) -> None:
        if not on and self._iraf_needed():
            self.ui.interpolant.setCurrentText("linear")

    def update_fields(self) -> None:
        """Tick "As IRAF" for an interpolant that needs it, and enable the constant only while it is used."""
        if self._iraf_needed():
            self.ui.matchIraf.setChecked(True)
        self.ui.constant.setEnabled(self.ui.boundary.currentData() == "constant")

    def options(self) -> dict[str, Any]:
        """Return the options as ``shift``, ``rotate`` and ``align`` take them; raise ``ValueError`` to refuse."""
        boundary = self.ui.boundary.currentData()
        return {"interpolant": self.ui.interpolant.currentData(), "boundary": boundary,
                "constant": read_number(self.ui.constant.text().strip(), "constant") if boundary == "constant" else 0.0,
                "match_iraf": self.ui.matchIraf.isChecked()}


class ShiftForm(BaseForm):
    """Move the images by some pixels (``shift``)."""

    title = "Shift"
    makes_images = True
    shared = SHARED

    def build(self) -> None:
        self.form = Ui_Shift()
        self.form.setupUi(self.ui.body)
        self.resampling = ResamplingBox(self)
        self.form.boxLayout.addWidget(self.resampling)
        align_labels(self.form.shiftLayout, self.resampling.ui.resamplingLayout)

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return self.resampling.fields()

    def operation(self) -> Operation:
        x_shift = read_number(self.form.xShift.text().strip() or "0", "x shift")
        y_shift = read_number(self.form.yShift.text().strip() or "0", "y shift")
        if not x_shift and not y_shift:
            raise ValueError("give the shift along x or y")
        options = self.resampling.options()
        return lambda images, save_to: images.shift(x_shift, y_shift, **options, save_to=save_to)


class RotateForm(BaseForm):
    """Turn the images about their centre (``rotate``)."""

    title = "Rotate"
    makes_images = True
    shared = SHARED

    def build(self) -> None:
        self.form = Ui_Rotate()
        self.form.setupUi(self.ui.body)
        self.resampling = ResamplingBox(self)
        self.form.boxLayout.addWidget(self.resampling)
        align_labels(self.form.rotateLayout, self.resampling.ui.resamplingLayout)

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return self.resampling.fields()

    def operation(self) -> Operation:
        angle, options = read_number(self.form.angle.text().strip(), "angle"), self.resampling.options()
        return lambda images, save_to: images.rotate(angle, **options, save_to=save_to)


class CropForm(BaseForm):
    """Keep a rectangle of the images (``crop``)."""

    title = "Crop"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_Crop()
        self.form.setupUi(self.ui.body)
        self.picker = RectanglePicker(self.title, self)
        self.pick_button = PickButton(self.form.pickButton, self.picker, self)
        self.boxes = (self.form.x, self.form.y, self.form.widthBox, self.form.heightBox)
        self._typing = False
        self.picker.changed.connect(self._drawn)
        for box in self.boxes:
            box.valueChanged.connect(self._typed)

    def _drawn(self) -> None:
        """Show the rectangle drawn on the image in the fields."""
        if self._typing:
            return
        for box, value in zip(self.boxes, self.picker.rectangle or (0, 0, 0, 0), strict=True):
            box.blockSignals(True)
            box.setValue(value)
            box.blockSignals(False)

    def _typed(self) -> None:
        """Show the rectangle typed in the fields on the image, once it has a size."""
        x, y, width, height = (box.value() for box in self.boxes)
        self._typing = True
        self.picker.set((x, y, width, height) if width and height else None)
        self._typing = False

    def operation(self) -> Operation:
        x, y, width, height = (box.value() for box in self.boxes)
        if not width or not height:
            raise ValueError("draw the part to keep on the image, or type its width and height")
        return lambda images, save_to: images.crop(x, y, width, height, save_to=save_to)

    def done(self, result: Any) -> None:
        super().done(result)
        if self.save_to is None:  # the image shown is the part now: the rectangle is no longer on it
            self.picker.finish()


class BinForm(BaseForm):
    """Join blocks of pixels into one (``bin``)."""

    title = "Bin"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_Bin()
        self.form.setupUi(self.ui.body)
        self.form.method.addItems(BIN_METHODS)
        name_entries(self.form.method, BIN_METHODS)

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {f"{BIN}.x": self.form.x, f"{BIN}.y": self.form.y, f"{BIN}.method": self.form.method}

    def operation(self) -> Operation:
        x, y, method = self.form.x.value(), self.form.y.value(), self.form.method.currentData()
        if x == y == 1:
            raise ValueError("1 along x and y changes nothing")
        return lambda images, save_to: images.bin(x if x == y else (x, y), method, save_to=save_to)
