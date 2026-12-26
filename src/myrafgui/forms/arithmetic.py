"""The Arithmetic form: ``imarith`` of the chosen files with a number, one image, or a group image by image."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6 import QtWidgets

from myrafgui import style
from myrafgui.choosing import GroupList, ImageBox
from myrafgui.forms.base import BaseForm, Operation, read_number
from myrafgui.ui.ui_arithmetic import Ui_Arithmetic
from myraflib.choices import OPERATORS
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray

SIGNS = ("+", "−", "×", "÷", "**")  # OPERATORS, as the form shows them


class ArithmeticForm(BaseForm):
    """Add, subtract, multiply, divide or raise the images."""

    title = "Arithmetic"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_Arithmetic()
        self.form.setupUi(self.ui.body)
        style.set_role(self.form.formula, "dim")
        self.image = ImageBox(self, "choose an image")
        self.form.imageLayout.addWidget(self.image)
        self.group = GroupList(self.form.group, self)
        for button in (self.form.useNumber, self.form.useImage, self.form.useGroup, self.form.reverse):
            button.toggled.connect(self._update_fields)
        self.form.operation.currentIndexChanged.connect(self._update_fields)
        self.form.group.currentIndexChanged.connect(self._update_fields)
        self.form.number.textChanged.connect(self._update_fields)
        self.image.changed.connect(self._update_fields)
        self._update_fields()

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {"operations.arithmetic.operation": self.form.operation,
                "operations.arithmetic.default_value": self.form.number}

    def _update_fields(self) -> None:
        """Enable the field in use, and write out what Run would compute."""
        self.form.number.setEnabled(self.form.useNumber.isChecked())
        self.image.setEnabled(self.form.useImage.isChecked())
        self.form.group.setEnabled(self.form.useGroup.isChecked())
        if self.form.useNumber.isChecked():
            other = self.form.number.text().strip() or "?"
        elif self.form.useImage.isChecked():
            other = self.image.ui.image.currentText().strip() or "?"
        else:
            other = f"its partner in {self.form.group.currentText() or '?'}"
        sign = SIGNS[self.form.operation.currentIndex()]
        self.form.formula.setText(f"{other} {sign} each image" if self.form.reverse.isChecked()
                                  else f"each image {sign} {other}")

    def operation(self) -> Operation:
        operator, reverse = OPERATORS[self.form.operation.currentIndex()], self.form.reverse.isChecked()
        read = self._other()
        return lambda images, save_to: images.imarith(read(), operator, reverse=reverse, save_to=save_to)

    def _other(self) -> Any:
        """Return a function giving the number, the image or the images to use; raise ``ValueError`` to refuse."""
        if self.form.useNumber.isChecked():
            number = read_number(self.form.number.text().strip(), "number")
            return lambda: number
        if self.form.useImage.isChecked():
            path = self.image.path()
            if path is None:
                raise ValueError("choose the other image")
            return lambda: Fits.from_path(path)
        paths = self.group.paths()
        return lambda: FitsArray.from_paths(paths)
