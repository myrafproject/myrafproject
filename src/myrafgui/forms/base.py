"""``BaseForm``: what every form shares, so a form only builds its fields and calls one library method.

A form is a window of the MDI area with its own fields (``self.ui.body``),
a "Save to" folder when it makes images, a line saying what it applies to,
and Run. A subclass gives:

- ``title`` and, when it changes or makes images, ``makes_images = True``
  (with ``writes()`` when it can also only show something);
- ``build()``: put the fields in ``self.ui.body``;
- ``fields()``: which field holds which setting (read when the form opens, stored on Run);
  a button puts them back to their defaults. Settings that are not just what a field holds
  need ``load_settings()`` and ``values()`` too. ``shared`` names those that other windows
  have as well: a change there shows in the form at once;
- ``operation()``: read the fields and return the function to run, or raise
  ``ValueError`` to refuse. It is called with the images, and when the form
  ``writes()`` also with the folder to write to (``None``: change the files);
- ``done(result)``, only to do more than usual with the result: tables open
  in a result window and images are handled here.

Run works on the files selected in the tree when it is pressed (or the
selected group's), as a background job: the window stays usable, and the
status bar shows progress and Cancel. Without a "Save to" folder the files
themselves are changed, after asking once per form (the setting
``gui.confirm_in_place``); the tree's statistics and the viewers are then
read again. With one, the new files become a new group in the tree; those that
exist there are replaced only after asking, when all the new ones are ready.
A form that makes one file from many (``one_file = True``) has "Save as"
instead: ``save_to`` is that file. A form cannot be closed while its job runs.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from astropy.table import Table
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import references, style
from myrafgui.jobs import Job, JobFunction
from myrafgui.ui.ui_base_form import Ui_BaseForm
from myrafgui.widgets import FITS_FILES
from myraflib.config import config
from myraflib.files import output_file, replace_files
from myraflib.fitsarray import FitsArray
from myraflib.protocol import CancelEvent, Progress

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow
    from myrafgui.results import ResultWindow

logger = logging.getLogger(__name__)

Operation = Callable[..., Any]  # f(images), or f(images, save_to) when the form writes images
Chosen = tuple[QtWidgets.QTreeWidgetItem, list[Path], bool]  # what ``FileTree.targets`` returns
KEPT = "the files already finished are kept"  # after Cancel


def field_value(widget: QtWidgets.QWidget) -> Any:
    """Return what ``widget`` holds, as the settings store it.

    For a list that is the data of its entry (:func:`name_entries`), else the entry's number, as in v3's settings.
    """
    if isinstance(widget, QtWidgets.QAbstractButton):
        return widget.isChecked()
    if isinstance(widget, QtWidgets.QComboBox):
        if widget.isEditable():
            return widget.currentText()
        return widget.currentIndex() if widget.currentData() is None else widget.currentData()
    if isinstance(widget, QtWidgets.QSpinBox | QtWidgets.QDoubleSpinBox):
        return widget.value()
    if isinstance(widget, QtWidgets.QLineEdit):
        return widget.text()
    raise TypeError(f"no value to read from a {type(widget).__name__}")


def set_field(widget: QtWidgets.QWidget, value: Any) -> None:
    """Show ``value`` in ``widget``; the opposite of :func:`field_value`."""
    if isinstance(widget, QtWidgets.QAbstractButton):
        widget.setChecked(bool(value))
    elif isinstance(widget, QtWidgets.QComboBox) and widget.isEditable():
        widget.setEditText(str(value))
    elif isinstance(widget, QtWidgets.QComboBox):
        row = int(value) if widget.itemData(0) is None else widget.findData(value)
        if not 0 <= row < widget.count():
            raise ValueError(f"no entry {value} in the list")
        widget.setCurrentIndex(row)
    elif isinstance(widget, QtWidgets.QSpinBox):  # Qt takes the nearest one too, but only of numbers it can hold
        widget.setValue(max(widget.minimum(), min(int(value), widget.maximum())))
    elif isinstance(widget, QtWidgets.QDoubleSpinBox):
        widget.setValue(float(value))
    elif isinstance(widget, QtWidgets.QLineEdit):
        widget.setText(str(value))
    else:
        raise TypeError(f"cannot show a value in a {type(widget).__name__}")


def name_entries(widget: QtWidgets.QComboBox, names: Sequence[Any]) -> None:
    """Give the entries of a list the names by which the settings and the library know them, in order."""
    for row, name in zip(range(widget.count()), names, strict=True):
        widget.setItemData(row, name)


def copies_in(folder: Path, paths: Sequence[Path]) -> list[Path]:
    """Return the files that copies of the images ``paths`` are written to in ``folder``: each has its file's name."""
    return [folder / file.name for file in references.files_of(paths)]  # images of one file stay in one


def read_number(text: str, name: str) -> float:
    """Return the number typed in the field ``name``; raise ``ValueError`` when it is none."""
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"{name}: {text!r} is not a number" if text else f"give the {name}") from None


class ToolWindow(QtWidgets.QWidget):
    """A tool's window in the MDI area: a form, or one that works on no files (Settings, Observatories, Log)."""

    title: ClassVar[str] = ""

    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.main = window
        self.confirmed = False  # whether the user agreed to change the files themselves

    def event(self, event: QtCore.QEvent) -> bool:
        """Call :meth:`reread` when the window is shown and when MYRaf comes to the front."""
        if event.type() in (QtCore.QEvent.Type.Show, QtCore.QEvent.Type.WindowActivate):
            self.reread()
        return super().event(event)

    def reread(self) -> None:
        """Show what is stored now, for windows that show a file of the store: a command may have changed it."""

    def ask(self, question: str) -> bool:
        """Ask the user a yes or no question (tests replace this)."""
        buttons = QtWidgets.QMessageBox.StandardButton
        return QtWidgets.QMessageBox.question(self, self.title, question) == buttons.Yes

    def confirm(self, text: str) -> tuple[bool, bool]:
        """Ask the user; return whether they said yes, and whether to stop asking (tests replace this)."""
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Icon.Question, self.title, text,
                                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                                    self)
        never = QtWidgets.QCheckBox("Don't ask again", box)
        box.setCheckBox(never)
        yes = box.exec() == QtWidgets.QMessageBox.StandardButton.Yes
        return yes, yes and never.isChecked()

    def may_change(self, question: str) -> bool:
        """Ask before changing the files themselves, once per window and only while the setting is on."""
        if self.confirmed or not config.get("gui.confirm_in_place"):
            return True
        self.confirmed, never = self.confirm(question)
        if never:
            self.main.store({"gui.confirm_in_place": False})
        return self.confirmed

    def applies_to(self, chosen: Chosen | None) -> str:
        """Return in words what the window works on: the files ``chosen`` in the tree (``targets()``)."""
        if chosen is None:
            return "select files or a group"
        group, paths, whole = chosen
        return f"applies to all {len(paths)} image(s) of {self.main.files.name(group)}" if whole else (
            f"applies to {len(paths)} image(s)")

    def busy(self) -> bool:
        """Return whether a job of this window runs or waits."""
        return False

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        """Stay open while the job runs: its result needs the window."""
        if self.busy():
            self.main.show_message(f"{self.title} is running: cancel it before closing")
            event.ignore()
            return
        super().closeEvent(event)


class BaseForm(ToolWindow):
    """A form of the MDI area; see the module's description."""

    closed = QtCore.Signal()

    makes_images: ClassVar[bool] = False
    one_file: bool = False  # Run writes one file, whose name is in "Save as"
    file_kind: str = "multi"  # what that file is, as ``save_as`` of ``FitsArray.save`` has it
    file_filter: str = FITS_FILES  # the files that Browse… shows then
    shared: ClassVar[Sequence[str]] = ()  # the keys of settings that other windows show too

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.ui = Ui_BaseForm()
        self.ui.setupUi(self)
        self.job: Job | None = None
        self.subject = ""  # what the last run worked on, for titles
        self.save_to: Path | None = None  # where the last run wrote; None: the files themselves
        self.paths: list[Path] = []  # the files the last run worked on
        self.ui.outputRow.setVisible(self.makes_images)
        if self.one_file:
            self.ui.folderLabel.setText("Save as")
            self.ui.folder.setPlaceholderText("e.g. master.fits (next to the images)")
        style.set_role(self.ui.summary, "dim")
        self.build()
        self.ui.defaultsButton.setVisible(bool(self.fields()))
        self.load_settings()
        self.ui.browseButton.clicked.connect(self._browse)
        self.ui.defaultsButton.clicked.connect(lambda checked=False: self.load_settings(config.default))
        self.ui.runButton.clicked.connect(lambda checked=False: self.run())
        window.files.selection_changed.connect(self.update_summary)
        window.settings_changed.connect(self._follow_setting)
        self.update_summary()

    # ----- for the subclasses -------------------------------------------------

    def build(self) -> None:
        """Put the form's fields in ``self.ui.body``."""

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        """Return the fields kept in the settings, by setting key."""
        return {}

    def operation(self) -> Operation:
        """Read the fields and return what to run on the files; raise ``ValueError`` to refuse.

        Called on the main thread; the function returned runs on the job's
        thread, so it must not touch any widget. When the form writes images,
        it writes them to the folder it is given, not to :meth:`folder`: files
        that are replaced are written next to the old ones first.
        """
        raise NotImplementedError

    def writes(self) -> bool:
        """Return whether Run would change or make images, as the fields are now."""
        return self.makes_images

    def outputs(self, save_to: Path, paths: Sequence[Path]) -> list[Path]:
        """Return the files that Run writes to ``save_to``, so that it can ask before it replaces any."""
        return [save_to] if self.one_file else copies_in(save_to, paths)

    def done(self, result: Any) -> None:
        """Show ``result`` (on the main thread): a table in a result window, images as a message how many."""
        if isinstance(result, Table):
            self.main.show_table(result, f"{self.title} · {self.subject}")
        elif isinstance(result, FitsArray):
            did = "changed" if self.save_to is None else f"wrote to {self.save_to.name}:"
            self.main.show_message(f"{self.title}: {did} {len(result)} image(s)")

    def show_file(self) -> bool:
        """Say which file Run wrote. If the tree has it already, show it again and return true."""
        assert self.save_to is not None
        self.main.show_message(f"{self.title}: wrote {self.save_to.name}")
        files = self.main.files
        there = any(references.file_of(path) == self.save_to for group in files.groups() for path in files.paths(group))
        if there:
            self.main.refresh_files([self.save_to])
        return there

    def show_marked(self, table: Any) -> ResultWindow:
        """Show ``table`` with its positions marked on the images; open a viewer if none has one of the files."""
        window = self.main.show_table(table, f"{self.title} · {self.subject}")
        window.show_marks()
        if not any(self.main.viewer_of(path) for path in self.paths):
            self.main.display(self.paths, self.subject)
            self.main.activate(window)
        return window

    # ----- settings -----------------------------------------------------------

    def load_settings(self, read: Callable[[str], Any] | None = None) -> None:
        """Fill the fields from the settings, or from what ``read`` gives; one that does not fit is left as it is."""
        for key in self.fields():
            self._load_setting(key, read or config.get)

    def _load_setting(self, key: str, read: Callable[[str], Any]) -> None:
        try:
            set_field(self.fields()[key], read(key))
        except (OverflowError, TypeError, ValueError) as exc:
            logger.warning("setting %s not used: %s", key, exc)

    def _follow_setting(self, key: str) -> None:
        """Show a setting of :attr:`shared` that another window changed."""
        if key in self.shared:
            self._load_setting(key, config.get)

    def values(self) -> dict[str, Any]:
        """Return what Run stores, by setting key: what the fields hold."""
        return {key: field_value(widget) for key, widget in self.fields().items()}

    # ----- running ------------------------------------------------------------

    def busy(self) -> bool:
        return self.job is not None

    def folder(self) -> Path | None:
        """Return the "Save to" folder, or the file of "Save as"; ``None`` when empty or not used.

        The name of a file alone goes next to the images, and without an ending it gets the usual one.
        """
        text = self.ui.folder.text().strip()
        if not self.writes() or not text:
            return None
        path, chosen = Path(text).expanduser(), self.main.files.targets()
        if not self.one_file:
            return path
        if chosen is not None:
            path = references.file_of(chosen[1][0]).parent / path  # that is ``path`` itself when it is a whole path
        with suppress(ValueError):  # :meth:`file` says what is wrong with it
            return output_file(path, self.file_kind)
        return path

    def file(self) -> Path:
        """Return the file of "Save as"; raise ``ValueError`` when it cannot be written."""
        path, chosen = self.folder(), self.main.files.targets()
        if path is None:
            raise ValueError("give the file to write in \"Save as\"")
        output_file(path, self.file_kind)  # refuses a folder, and the ending of another kind
        if chosen is not None and path.resolve() in references.files_of(chosen[1]):
            raise ValueError(f"{path.name} is one of the files chosen: give another name")
        return path

    def update_summary(self) -> None:
        """Say which files Run would work on now; without any, Run is disabled."""
        chosen = self.main.files.targets()
        self.ui.runButton.setEnabled(chosen is not None and not self.busy())
        self.ui.summary.setText("running…" if self.busy() else self.applies_to(chosen))

    def _may_replace(self, files: Sequence[Path]) -> list[Path] | None:
        """Ask before replacing ``files``, all of one folder; return those that exist, or ``None`` for no."""
        there = [path for path in dict.fromkeys(files) if path.exists()]
        if not there:
            return []
        folder = there[0].parent
        question = (f"{there[0].name} exists in {folder}. Replace it?" if len(files) == 1
                    else f"{len(there)} of the files exist in {folder}. Replace them?")
        return there if self.ask(question) else None

    def run(self) -> Job | None:
        """Run the operation on the files chosen in the tree, as a job; return it, or ``None`` when refused."""
        if self.busy():
            return None
        chosen = self.main.files.targets()
        if chosen is None:
            self.main.show_message(f"{self.title}: select files or a group in the tree", error=True)
            return None
        group, paths, whole = chosen  # fixed now: a later selection does not change what this run works on
        name = self.main.files.name(group)
        writes, save_to = self.writes(), self.folder()
        in_place = writes and save_to is None
        try:
            operation = self.operation()
        except ValueError as exc:
            self.main.show_error(self.title, exc)
            return None
        if in_place:
            question = (f"{self.title}: change {len(references.files_of(paths))} file(s) themselves?\n"
                        "To keep them, choose a folder in \"Save to\".")
            if not self.may_change(question):
                return None
        outputs = [] if save_to is None else self.outputs(save_to, paths)
        there = self._may_replace(outputs)
        if there is None:
            return None
        self.main.store(self.values())
        self.save_to, self.paths = save_to, paths
        self.subject = name if whole else paths[0].name if len(paths) == 1 else f"{len(paths)} images of {name}"

        one_file = self.one_file
        copies = save_to is not None and set(outputs) == set(copies_in(save_to, paths))  # they keep the files' names

        def work(progress: Progress, cancel: CancelEvent) -> Any:
            images = FitsArray.from_paths(paths, progress=progress, cancel=cancel)
            if save_to is not None and there and not one_file:
                return replace_files(save_to, lambda folder: operation(images, folder), images if copies else None)
            return operation(images, save_to) if writes else operation(images)

        def result(value: Any) -> None:
            if save_to is not None and isinstance(value, FitsArray):
                self.main.add_files(references.of_images(value), f"{self.title} · {save_to.name}")
            self.done(value)

        if not writes or self.one_file:  # one file is written at the very end, and ``done`` shows it
            return self.start(self.title, work, result)
        return self.start(self.title, work, result, changes=paths if in_place else there,
                          kept="no file was replaced" if there else KEPT)

    def start(self, name: str, function: JobFunction, result: Callable[[Any], object],
              ended: Callable[[], object] | None = None, changes: Sequence[Path] = (), kept: str = "") -> Job | None:
        """Run ``function`` as this form's job ``name`` and give its result to ``result``; ``None`` when one runs.

        ``changes`` are the files the job may change: they are read again in the
        tree and the viewers. That and ``ended`` come first, also after an error
        or Cancel. ``kept`` is what the message about Cancel says about the files.
        """
        if self.busy():
            self.main.show_message(f"{self.title}: wait until its job is done")
            return None

        def end() -> None:
            self.job = None
            self.update_summary()
            if changes:
                self.main.refresh_files(changes)
            if ended is not None:
                ended()

        def finished(value: Any) -> None:
            end()
            result(value)

        def failed(exc: BaseException) -> None:
            end()
            self.main.show_error(f"{name} failed", exc)

        def cancelled() -> None:
            end()
            self.main.show_message(f"{name}: cancelled" + (f"; {kept}" if kept else ""))

        self.job = self.main.jobs.submit(name, function, on_result=finished, on_error=failed, on_cancelled=cancelled)
        self.update_summary()
        return self.job

    def _browse(self) -> None:
        if self.one_file:  # Run asks before replacing a file, so the dialog does not
            name, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save as", str(self.folder() or ""), self.file_filter,
                options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)
            if name:
                self.ui.folder.setText(name)
            return
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Save to", self.ui.folder.text())
        if folder:
            self.ui.folder.setText(folder)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        super().closeEvent(event)
        if event.isAccepted():
            self.closed.emit()
