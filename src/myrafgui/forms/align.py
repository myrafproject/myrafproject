"""The Align form: resample the chosen files onto a reference image's pixels (``align``), by their stars or WCS."""

from __future__ import annotations

from collections.abc import Mapping

from PySide6 import QtWidgets

from myrafgui.choosing import ImageBox
from myrafgui.forms.base import BaseForm, Operation, name_entries
from myrafgui.forms.geometry import SHARED, ResamplingBox
from myrafgui.ui.ui_align import Ui_Align
from myrafgui.widgets import align_labels
from myraflib._geometry import ALIGN_METHODS
from myraflib.fits import Fits


class AlignForm(BaseForm):
    """Put the same stars on the same pixels in every image."""

    title = "Align"
    makes_images = True
    shared = SHARED

    def build(self) -> None:
        self.form = Ui_Align()
        self.form.setupUi(self.ui.body)
        name_entries(self.form.method, ALIGN_METHODS)
        self.reference = ImageBox(self, "the first of the files")
        self.form.referenceLayout.addWidget(self.reference)
        self.resampling = ResamplingBox(self)
        self.form.boxLayout.addWidget(self.resampling)
        align_labels(self.form.alignLayout, self.resampling.ui.resamplingLayout)

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {"operations.transform.align.method": self.form.method, **self.resampling.fields()}

    def operation(self) -> Operation:
        path, options = self.reference.path(), self.resampling.options()
        method = self.form.method.currentData()
        chosen = self.main.files.targets()
        if path is None and chosen is not None and len(chosen[1]) == 1:
            raise ValueError("choose the reference: one file cannot be aligned onto itself")
        return lambda images, save_to: images.align(
            0 if path is None else Fits.from_path(path), method, **options, save_to=save_to)
