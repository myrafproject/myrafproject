"""The import form: FITS files from pictures (``from_images``), a video (``from_video``) or a cube (``from_cube``).

An ADV file is a video that knows the time of each frame (``from_adv``).

Unlike the other forms it does not work on the files of the tree: it takes
its own, and writes the FITS files to the "Save to" folder, which must be
given. They become a new group. Files with the same names in the folder are
replaced only after asking.

A video or a cube is looked into as soon as it is chosen, as a job, so the
form can say how many files it would make and how large, and list the cubes
of a file. Importing FITS images themselves is :mod:`myrafgui.importing`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import style
from myrafgui.forms.base import KEPT, BaseForm, read_number
from myrafgui.jobs import Job
from myrafgui.ui.ui_import_form import Ui_ImportForm
from myrafgui.widgets import align_labels
from myraflib import _readers
from myraflib._planes import Planes
from myraflib.fitsarray import FitsArray, frame_names, picture_names
from myraflib.temp import size_text
from myraflib.utils import Fixer

PICTURES, VIDEO, CUBE = range(3)  # the entries of the list, and their pages
NOTHING = ("add the pictures", "choose a video", "choose a FITS cube")
FILTERS = {
    PICTURES: "Pictures (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp);;All files (*)",
    VIDEO: "Videos (*.mp4 *.mov *.avi *.mkv *.m4v *.wmv *.webm *.adv);;All files (*)",
    CUBE: "FITS files (*.fits *.fit *.fts *.fits.gz *.fit.gz *.fits.bz2 *.fits.fz);;All files (*)",
}
SOURCES = {"file date": "the date in the video", "modification time": "when the file was last changed"}
READ_DELAY = 400  # milliseconds after the last key typed in a path

Reader = Callable[..., FitsArray]


@dataclass
class Found:
    """What a video or a cube file holds."""

    path: Path
    count: int = 0  # frames
    size: int = 0  # bytes of their pixels
    note: str = ""
    start: str = ""
    adv: _readers.AdvInfo | None = None  # of a video that is an ADV file
    cubes: list[_readers.Cube] = field(default_factory=list)
    planes: list[Planes] = field(default_factory=list)  # of each cube: their times, or wavelengths


def look_into_video(path: Path) -> Found:
    """Return the number, size and time of a video's frames, as the file states them."""
    if _readers.is_adv(path):
        adv = _readers.adv_info(path)
        more = f", and {adv.calibration} for the calibration" if adv.calibration else ""
        return Found(path, adv.frames, adv.frames * adv.width * adv.height * adv.size,
                     f"{adv.frames} frames of {adv.width} × {adv.height}{more}; the file has the time of each",
                     adv.start or "the file does not say when", adv)
    count, rate, width, height = _readers.video_info(path)
    start, source = _readers.video_start(path)
    speed = f"{rate:.4g} per second" if rate else "no frame rate in the file: they will be one day apart"
    return Found(path, max(count, 0), max(count, 0) * width * height, f"{count} frames of {width} × {height}, {speed}",
                 f"{_readers.date_obs(start)} ({SOURCES.get(source, source)})")


def look_into_cube(path: Path) -> Found:
    """Return the 3-D images of a FITS file."""
    cubes = _readers.cubes(path)
    if not cubes:
        raise ValueError("it has no 3-D image")
    return Found(path, cubes=cubes, planes=[_readers.planes_of(path, cube.hdu) for cube in cubes])


class ImportForm(BaseForm):
    """Make FITS files from pictures, a video or a cube; see the module's description."""

    title = "Import"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_ImportForm()
        self.form.setupUi(self.ui.body)
        ui = self.form
        self.ui.formLayout.setStretchFactor(self.ui.body, 1)  # the list takes the window's free height
        self.ui.folder.setPlaceholderText("A folder for the FITS files")
        style.set_role(ui.videoNote, "dim")
        style.set_role(ui.cubeNote, "dim")
        align_labels(ui.kindLayout, ui.videoLayout, ui.cubeLayout)
        self.found: dict[int, Found] = {}  # what the video and the cube hold, once looked into
        self.unread: set[int] = set()  # those with a new path, not looked into yet
        self.lines = {VIDEO: ui.video, CUBE: ui.cube}
        self.timer = QtCore.QTimer(self, singleShot=True, interval=READ_DELAY)
        self.timer.timeout.connect(self.look)
        ui.kind.currentIndexChanged.connect(self._show_page)
        for kind, line in self.lines.items():
            line.textChanged.connect(lambda text, kind=kind: self._path_changed(kind))
        ui.hdu.currentIndexChanged.connect(lambda row: self._show_cube())
        ui.calibration.toggled.connect(lambda checked: self.update_summary())
        for line in (ui.cubeStart, ui.cubeStep):
            line.textChanged.connect(lambda text: self._show_cube())
        ui.addButton.clicked.connect(lambda checked=False: self.choose())
        ui.videoButton.clicked.connect(lambda checked=False: self.choose())
        ui.cubeButton.clicked.connect(lambda checked=False: self.choose())
        ui.removeButton.clicked.connect(lambda checked=False: self.remove())
        ui.pictures.itemSelectionChanged.connect(self._selection_changed)
        QtGui.QShortcut(QtGui.QKeySequence.StandardKey.Delete, ui.pictures, self.remove,
                        context=QtCore.Qt.ShortcutContext.WidgetShortcut)
        self._selection_changed()

    # ----- choosing the files ---------------------------------------------------

    def kind(self) -> int:
        """Return what the FITS files are made from: ``PICTURES``, ``VIDEO`` or ``CUBE``."""
        return self.form.kind.currentIndex()

    def choose(self) -> None:
        """Ask for pictures to add, or for the video or cube."""
        kind = self.kind()
        if kind == PICTURES:
            names, _ = QtWidgets.QFileDialog.getOpenFileNames(self, "Add pictures", "", FILTERS[kind])
            self.add([Path(name) for name in names])
            return
        name, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Choose a video" if kind == VIDEO else "Choose a cube",
                                                        self.lines[kind].text(), FILTERS[kind])
        if name:
            self.lines[kind].setText(name)

    def pictures(self) -> list[Path]:
        """Return the pictures of the list."""
        items = [self.form.pictures.item(row) for row in range(self.form.pictures.count())]
        return [Path(item.data(QtCore.Qt.ItemDataRole.UserRole)) for item in items]

    def add(self, paths: list[Path]) -> None:
        """Add ``paths`` to the list of pictures; one already there is not added again."""
        listed = set(self.pictures())
        for path in dict.fromkeys(paths):
            if path not in listed:
                item = QtWidgets.QListWidgetItem(path.name, self.form.pictures)
                item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
                item.setToolTip(str(path))
        self.update_summary()

    def remove(self) -> None:
        """Take the selected pictures off the list."""
        for item in self.form.pictures.selectedItems():
            self.form.pictures.takeItem(self.form.pictures.row(item))
        self.update_summary()

    def _selection_changed(self) -> None:
        self.form.removeButton.setEnabled(bool(self.form.pictures.selectedItems()))

    def _show_page(self, kind: int) -> None:
        self.form.pages.setCurrentIndex(kind)
        self.update_summary()

    # ----- looking into a video or a cube -----------------------------------------

    def _path_changed(self, kind: int) -> None:
        """Another file: forget what was found, and look into it once the typing stops."""
        self.found.pop(kind, None)
        self.unread.add(kind)
        self._show_found(kind)
        self.timer.start()

    def look(self) -> None:
        """Look into the video or the cube whose path is new, once this form has no other job running."""
        for kind in sorted(self.unread):
            if self.busy():
                self.timer.start()
                return
            self.unread.remove(kind)
            path = Path(self.lines[kind].text().strip()).expanduser()
            if path.is_file():
                self._look_into(kind, path)

    def _look_into(self, kind: int, path: Path) -> None:
        def look(progress: Any, cancel: Any) -> Found:
            return look_into_video(path) if kind == VIDEO else look_into_cube(path)

        def found(result: Found) -> None:
            if Path(self.lines[kind].text().strip()).expanduser() == path:  # not changed meanwhile
                self.found[kind] = result
                self._show_found(kind)

        self.start(f"Read {path.name}", look, found)

    def _show_found(self, kind: int) -> None:
        found = self.found.get(kind)
        if kind == VIDEO:
            self.form.videoNote.setText(found.note if found is not None else "")
            self.form.start.setPlaceholderText(found.start if found is not None else "the date of the video")
            adv = found.adv if found is not None else None
            self.form.start.setEnabled(adv is None)  # the times in an ADV file are measured
            self.form.calibration.setEnabled(adv is not None and adv.calibration > 0)
            if not self.form.calibration.isEnabled():
                self.form.calibration.setChecked(False)
        else:
            self.form.hdu.clear()
            self.form.hdu.addItems([f"{cube.hdu} · {cube.name}: {cube.planes} planes of {cube.width} × {cube.height}"
                                    for cube in (found.cubes if found is not None else [])])
        self.update_summary()

    def _show_cube(self) -> None:
        """Show what the header says about the planes of the cube chosen, and what it lacks unless that is given."""
        ui, found, row = self.form, self.found.get(CUBE), self.form.hdu.currentIndex()
        planes = found.planes[row] if found is not None and 0 <= row < len(found.planes) else None
        begin, step = ("", None) if planes is None else (planes.begin, planes.step)
        nothing = "as the cube says" if planes is None else "not in the cube"
        ui.cubeStart.setPlaceholderText(begin or nothing)
        ui.cubeStep.setPlaceholderText(nothing if step is None else f"{step:.6g}")
        given = ui.cubeStart.text().strip() or ui.cubeStep.text().strip()
        said = [] if planes is None else [str(planes), *([] if given else planes.notes)]
        ui.cubeNote.setText("\n".join(line for line in said if line))
        self.update_summary()

    def _cube(self) -> _readers.Cube | None:
        found, row = self.found.get(CUBE), self.form.hdu.currentIndex()
        return found.cubes[row] if found is not None and 0 <= row < len(found.cubes) else None

    def files(self) -> tuple[list[str], int]:
        """Return the names of the files Run would make, and about how many bytes they take (0: not known)."""
        kind = self.kind()
        if kind == PICTURES:
            return picture_names(self.pictures()), 0
        found = self.found.get(kind)
        if found is None:
            return [], 0
        if kind == VIDEO:
            if found.adv is not None and self.form.calibration.isChecked():
                adv = found.adv
                return frame_names(found.path, adv.calibration), adv.calibration * adv.width * adv.height * adv.size
            return frame_names(found.path, found.count), found.size
        cube = self._cube()
        if cube is None:
            return [], 0
        return frame_names(found.path, cube.planes), cube.planes * cube.width * cube.height * cube.size

    def update_summary(self) -> None:
        """Say what Run would make; without a file to read, Run is disabled."""
        names, size = self.files()
        ready = bool(names) or (self.kind() == VIDEO and VIDEO in self.found)  # some videos do not state their frames
        self.ui.runButton.setEnabled(ready and not self.busy())
        if self.busy():
            self.ui.summary.setText("running…")
        elif not ready:
            self.ui.summary.setText(NOTHING[self.kind()])
        else:
            made = f"makes {len(names)} FITS file(s)" if names else "makes one FITS file for each frame"
            self.ui.summary.setText(made + (f", about {size_text(size)}" if size else ""))

    # ----- running ------------------------------------------------------------

    def _reader(self) -> tuple[Reader, str]:
        """Return the library method for the fields as they are now, but for the folder, and the new group's name."""
        kind = self.kind()
        if kind == PICTURES:
            pictures = self.pictures()
            return lambda **options: FitsArray.from_images(pictures, **options), f"Pictures · {pictures[0].parent.name}"
        path = self.found[kind].path
        if kind == VIDEO and self.found[kind].adv is not None:
            calibration = self.form.calibration.isChecked()
            return lambda **options: FitsArray.from_adv(path, calibration, **options), path.name
        if kind == VIDEO:
            text = self.form.start.text().strip()
            start = _readers.parse_start(Fixer.text_value(text)) if text else None
            return lambda **options: FitsArray.from_video(path, start, **options), path.name
        cube = self._cube()
        assert cube is not None  # Run is disabled without one
        text = self.form.cubeStart.text().strip()
        start = _readers.parse_start(Fixer.text_value(text)) if text else None
        text = self.form.cubeStep.text().strip()
        step = read_number(text, "Step") if text else None
        return lambda **options: FitsArray.from_cube(path, cube.hdu, step, start, **options), path.name

    def run(self) -> Job | None:
        """Make the FITS files, as a job; return it, or ``None`` when refused."""
        if not self.ui.runButton.isEnabled():
            return None
        folder = self.folder()
        try:
            if folder is None:
                raise ValueError("choose a folder for the FITS files")
            read, name = self._reader()
        except ValueError as exc:
            self.main.show_error(self.title, exc)
            return None
        there = self._may_replace([folder / file for file in self.files()[0]])
        if there is None:
            return None
        self.save_to = folder

        def made(images: FitsArray) -> None:
            self.main.add_files([path for path in images.files() if path is not None], name)
            self.done(images)

        return self.start(self.title, lambda progress, cancel: read(progress=progress, cancel=cancel, save_to=folder,
                                                                    overwrite=bool(there)),
                          made, changes=there, kept=KEPT)
