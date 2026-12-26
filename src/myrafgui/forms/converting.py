"""The convert form: the files chosen as another kind of file (``FitsArray.save(save_as=...)``).

For one FITS file for each image the form asks for a folder ("Save to"), for every other kind for
the file to write ("Save as"). New FITS images become a new group in the tree; a cube, a video and an
ADV file cannot be shown there.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from PySide6 import QtWidgets

from myrafgui import style
from myrafgui.forms.base import IMAGES, BaseForm, Operation, name_entries, read_number
from myrafgui.references import file_of, files_of
from myrafgui.ui.ui_convert import Ui_Convert
from myraflib import _convert
from myraflib.fitsarray import FitsArray, single_names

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
        name_entries(self.form.kind, tuple(_convert.KINDS))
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
        self.kinds = FILTERS.get(kind, IMAGES)
        self.ui.folderLabel.setText("Save as" if self.one_file else "Save to")
        self.ui.folder.setPlaceholderText(f"e.g. night{_convert.KINDS[kind]} (next to the images)" if self.one_file
                                          else "a folder for the new files")
        for widget in (self.form.fps, self.form.low, self.form.high):
            widget.setEnabled(kind in _convert.MOVIES)
        self.form.note.setText(NOTES[kind])

    # ----- running ------------------------------------------------------------

    def folder(self) -> Path | None:
        """Return the folder, or the file to write: a name alone goes next to the images, with the usual ending."""
        path, chosen = super().folder(), self.main.files.targets()
        if path is None or not self.one_file:
            return path
        if chosen is not None:
            path = file_of(chosen[1][0]).parent / path  # that is ``path`` itself when it is a whole path
        with suppress(ValueError):  # ``operation`` says what is wrong with it
            return _convert.target(path, self.kind)
        return path

    def outputs(self, save_to: Path, paths: Sequence[Path]) -> list[Path]:
        if self.one_file:
            return [save_to]
        return [save_to / name for name in single_names(FitsArray.from_paths(paths))]

    def operation(self) -> Operation:
        kind, target, chosen = self.kind, self.folder(), self.main.files.targets()
        if target is None:
            raise ValueError("give the file to write in \"Save as\"" if self.one_file
                             else "choose a folder for the new files in \"Save to\"")
        options: dict[str, Any] = {}
        if self.one_file:
            _convert.target(target, kind)  # refuses a folder, and the ending of another kind
            if chosen is not None and target.resolve() in files_of(chosen[1]):
                raise ValueError(f"{target.name} is one of the files chosen: give another name")
            options["overwrite"] = target.exists()
        if kind in _convert.MOVIES:
            options["fps"] = self.form.fps.value()
            low, high = (line.text().strip() for line in (self.form.low, self.form.high))
            if low or high:
                options["limits"] = limits = read_number(low, "value of black"), read_number(high, "value of white")
                if not limits[0] < limits[1]:
                    raise ValueError("black must be below white")
        return lambda images, save_to: images.save(save_to, save_as=kind, **options)

    def done(self, result: Any) -> None:
        """Say what was written, and show again what the tree has of a file that was replaced."""
        assert self.save_to is not None
        if self.save_to.is_dir():
            super().done(result)
            return
        self.main.show_message(f"Convert: wrote {self.save_to.name}")
        files = self.main.files
        if any(file_of(path) == self.save_to for group in files.groups() for path in files.paths(group)):
            self.main.refresh_files([self.save_to])
