"""The Detection form: sources (``extract``), stars (``daofind``), and the sky background with its maps.

The sources open in a result window and are marked on the images in the
viewers; without a viewer that has one of the files, one opens. The options
are kept under v3's setting keys; the noise is not kept, as it belongs to one
set of images.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from astropy.table import Table
from PySide6 import QtWidgets

from myrafgui.forms.base import BaseForm, Operation, copies_in, name_entries, read_number
from myrafgui.references import files_of
from myrafgui.ui.ui_detection import Ui_Detection
from myrafgui.widgets import align_labels

EXTRACT, DAOFIND, BACKGROUND = range(3)  # the entries of the first list, and their pages
FOUND = {EXTRACT: "sources", DAOFIND: "stars"}


class DetectionForm(BaseForm):
    """Find sources or stars, or measure the sky."""

    title = "Detection"
    makes_images = True  # the background's maps

    def build(self) -> None:
        self.form = Ui_Detection()
        self.form.setupUi(self.ui.body)
        align_labels(self.form.findLayout, self.form.extractLayout, self.form.daofindLayout,
                     self.form.backgroundLayout)
        self.ui.folder.setPlaceholderText("Empty: only a table of the levels")
        name_entries(self.form.find, ("extract", "daofind", "background"))
        name_entries(self.form.map, (False, True))  # rms
        self.found = ""  # what the last run looked for
        self.form.find.currentIndexChanged.connect(self._update_fields)
        self.form.deblend.toggled.connect(self._update_fields)
        self.ui.folder.textChanged.connect(self._update_fields)
        self._update_fields()

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        extract = {"threshold": self.form.extractThreshold, "n_pixels": self.form.area, "deblend": self.form.deblend,
                   "n_levels": self.form.levels, "contrast": self.form.contrast, "box_size": self.form.boxSize,
                   "filter_size": self.form.filterSize}
        daofind = {"fwhm": self.form.fwhm, "threshold": self.form.daofindThreshold, "ratio": self.form.ratio,
                   "theta": self.form.theta, "sigma_radius": self.form.radius,
                   "sharpness_low": self.form.sharpnessLow, "sharpness_high": self.form.sharpnessHigh,
                   "roundness_low": self.form.roundnessLow, "roundness_high": self.form.roundnessHigh,
                   "exclude_border": self.form.excludeBorder}
        prefix = "operations.photometry.sextractor"
        return {f"{prefix}.find": self.form.find, f"{prefix}.background.rms": self.form.map,
                **{f"{prefix}.extract.{name}": field for name, field in extract.items()},
                **{f"{prefix}.daofind.{name}": field for name, field in daofind.items()}}

    def load_settings(self, read: Callable[[str], Any] | None = None) -> None:
        """Fill the fields; the noise is measured until one is given."""
        super().load_settings(read)
        self.form.noise.clear()

    def _update_fields(self) -> None:
        """Show the options of what is looked for."""
        find = self.form.find.currentIndex()
        self.form.pages.setCurrentIndex(find)
        self.ui.outputRow.setVisible(find == BACKGROUND)
        self.form.map.setEnabled(bool(self.ui.folder.text().strip()))
        self.form.findLayout.setRowVisible(1, find != DAOFIND)  # the mesh of the sky background
        for widget in (self.form.levels, self.form.contrast):
            widget.setEnabled(self.form.deblend.isChecked())

    def writes(self) -> bool:
        """Only the background's maps are written, and only to a folder."""
        return self.form.find.currentIndex() == BACKGROUND and bool(self.ui.folder.text().strip())

    def operation(self) -> Operation:
        form, find = self.form, self.form.find.currentIndex()
        self.found = FOUND.get(find, "")
        mesh = {"box_size": form.boxSize.value(), "filter_size": form.filterSize.value()}
        if find == BACKGROUND:
            folder, chosen = self.folder(), self.main.files.targets()
            if folder is None:
                return lambda images: images.background_level(**mesh)
            paths = chosen[1] if chosen is not None else []
            if {path.resolve() for path in copies_in(folder, paths)} & set(files_of(paths)):
                raise ValueError("the maps would replace the images themselves: choose another folder")
            rms = form.map.currentData()
            return lambda images, save_to: images.background_map(save_to, **mesh, rms=rms)

        def number(field: QtWidgets.QLineEdit, name: str) -> float:
            return read_number(field.text().strip(), name)

        if find == EXTRACT:
            options: dict[str, Any] = {"threshold": number(form.extractThreshold, "threshold"),
                                       "n_pixels": form.area.value(), "deblend": form.deblend.isChecked(), **mesh}
            if form.deblend.isChecked():
                options |= {"n_levels": form.levels.value(), "contrast": number(form.contrast, "contrast")}
            return lambda images: images.extract(**options)
        noise = form.noise.text().strip()
        options = {
            "fwhm": number(form.fwhm, "FWHM"), "threshold": number(form.daofindThreshold, "threshold"),
            "sigma": number(form.noise, "noise") if noise else None, "ratio": number(form.ratio, "ratio"),
            "theta": number(form.theta, "angle"), "sigma_radius": number(form.radius, "kernel radius"),
            "sharpness": (number(form.sharpnessLow, "sharpness"), number(form.sharpnessHigh, "sharpness")),
            "roundness": (number(form.roundnessLow, "roundness"), number(form.roundnessHigh, "roundness")),
            "exclude_border": form.excludeBorder.isChecked(),
        }
        return lambda images: images.daofind(**options)

    def done(self, result: Any) -> None:
        """Open the table and mark what was found on the images; the background's levels or maps as usual."""
        if not self.found or not isinstance(result, Table):
            super().done(result)
            return
        if not len(result):
            self.main.show_message(f"Detection: no {self.found} found")
            return
        self.show_marked(result)
        with_some = len(set(result["image"]))
        self.main.show_message(f"Detection: {len(result)} {self.found} on {with_some} of {len(self.paths)} image(s)")
