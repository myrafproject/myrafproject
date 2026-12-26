"""The convert form: the files chosen as another kind of file (``FitsArray.save(save_as=...)``).

For one FITS file for each image the form asks for a folder ("Save to"), for every other kind for
the file to write ("Save as"). New FITS images become a new group in the tree; a cube, a video and an
ADV file cannot be shown there.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from PySide6 import QtWidgets

from myrafgui import style
from myrafgui.forms.base import BaseForm, Operation, name_entries, read_number
from myrafgui.ui.ui_convert import Ui_Convert
from myrafgui.widgets import FITS_FILES
from myraflib.choices import FILE_KINDS, MOVIE_KINDS
from myraflib.files import single_names
from myraflib.fitsarray import FitsArray

NOTES = {
    "single": "each image of a file with several gets a file of its own, such as mosaic_2.fits",
    "multi": "each image in an extension, with its header, mask and uncertainty",
    "cube": "images of one size; the file also has a table with the headers, which Import reads again",
    "mp4": "for looking at: 256 grey levels, without the headers",
    "gif": "for looking at: 256 grey levels, without the headers",
    "adv": "with the time and the header of each image, which Import reads again",
}
FILTERS = {"mp4": "Videos (*.mp4)", "gif": "GIF pictures (*.gif)", "adv": "ADV files (*.adv)"}


class ConvertForm(BaseForm):
    """Write the files as another kind of file; see the module's description."""

    title = "Convert"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_Convert()
        self.form.setupUi(self.ui.body)
        style.set_role(self.form.note, "dim")
        name_entries(self.form.kind, tuple(FILE_KINDS))
        self.form.kind.currentIndexChanged.connect(lambda row: self._show_kind())
        self._show_kind()

    @property
    def kind(self) -> str:
        """The kind of file chosen, as ``save_as`` has it."""
        return str(self.form.kind.currentData())

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {"operations.convert.kind": self.form.kind, "operations.convert.fps": self.form.fps}

    def _show_kind(self) -> None:
        """Show what the kind chosen needs: a folder or a file, and for a video its speed and grey levels."""
        kind = self.kind
        self.one_file = kind != "single"
        self.file_kind, self.file_filter = kind, FILTERS.get(kind, FITS_FILES)
        self.ui.folderLabel.setText("Save as" if self.one_file else "Save to")
        self.ui.folder.setPlaceholderText(f"e.g. night{FILE_KINDS[kind]} (next to the images)" if self.one_file
                                          else "a folder for the new files")
        for widget in (self.form.fps, self.form.low, self.form.high):
            widget.setEnabled(kind in MOVIE_KINDS)
        self.form.note.setText(NOTES[kind])

    # ----- running ------------------------------------------------------------

    def outputs(self, save_to: Path, paths: Sequence[Path]) -> list[Path]:
        if self.one_file:
            return [save_to]
        return [save_to / name for name in single_names(FitsArray.from_paths(paths))]

    def operation(self) -> Operation:
        kind = self.kind
        options: dict[str, Any] = {}
        if self.one_file:
            options["overwrite"] = self.file().exists()
        elif self.folder() is None:
            raise ValueError("choose a folder for the new files in \"Save to\"")
        if kind in MOVIE_KINDS:
            options["fps"] = self.form.fps.value()
            low, high = (line.text().strip() for line in (self.form.low, self.form.high))
            if low or high:
                options["limits"] = limits = read_number(low, "value of black"), read_number(high, "value of white")
                if not limits[0] < limits[1]:
                    raise ValueError("black must be below white")
        return lambda images, save_to: images.save(save_to, save_as=kind, **options)

    def done(self, result: Any) -> None:
        if self.save_to is not None and self.save_to.is_dir():  # another kind may have been chosen by now
            super().done(result)
        else:
            self.show_file()
