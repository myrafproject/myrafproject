"""Tools → Settings: the settings that belong to no form, each stored as soon as it is changed.

They are the ones ``myraf config`` shows: the same file. It is read again
when MYRaf comes to the front, so a change made by a command shows here too.
Windows that show the same setting tell each other when it changes
(``MainWindow.settings_changed``). A theme and the log's level apply at once,
the others when they are next used.

The options of a form (its apertures, its clipping...) are set in that form. How Align,
Shift and Rotate resample is here too, as they share it.
The themes themselves are :mod:`myrafgui.settings`.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6 import QtWidgets

from myrafgui import settings, style
from myrafgui.forms.base import ToolWindow, field_value, set_field
from myrafgui.forms.geometry import INTERPOLANT, MATCH_IRAF, ResamplingBox
from myrafgui.ui.ui_settings import Ui_Settings
from myrafgui.widgets import NoWheel, align_labels
from myraflib import _worker, temp
from myraflib._astrometry import SIMBAD_SERVER, simbad_servers
from myraflib.config import SETTINGS_FILE, config
from myraflib.utils import API_KEY_HELP

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

logger = logging.getLogger(__name__)

API_KEY, FOLDER = "edit.wcs.astrometry_apikey", "temp.folder"
LEVELS = {"DEBUG": "Everything (DEBUG)", "INFO": "What it does (INFO)", "WARNING": "Warnings and errors (WARNING)",
          "ERROR": "Errors only (ERROR)", "CRITICAL": "Almost nothing (CRITICAL)"}


def _same(value: Any) -> Any:
    return value


@dataclass(frozen=True)
class Field:
    """A setting and the widget it is changed in; the two functions turn its value into what is shown, and back."""

    key: str
    widget: QtWidgets.QWidget
    shown: Callable[[Any], Any] = _same
    stored: Callable[[Any], Any] = _same


def usable_folder(text: str) -> str:
    """Return the folder typed as a full path (``""``: the system's own); raise ``ValueError`` if it cannot be used."""
    if not text:
        return ""
    try:
        path = Path(text).expanduser().absolute()
    except RuntimeError as exc:  # the home of a user that does not exist
        raise ValueError(f"{text}: {exc}") from exc
    if not path.is_dir():
        raise ValueError(f"there is no folder {path}")
    if not os.access(path, os.W_OK):
        raise ValueError(f"nothing can be written to {path}")
    return str(path)


class SettingsWindow(ToolWindow):
    """Show and change the settings; see the module's description."""

    title = "Settings"

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.ui = Ui_Settings()
        self.ui.setupUi(self)
        ui, cpus = self.ui, os.cpu_count() or 1
        for box, choices in ((ui.theme, {name: settings.theme_title(name) for name in settings.themes()}),
                             (ui.level, LEVELS), (ui.server, {name: name for name in simbad_servers()})):
            for value, text in choices.items():
                box.addItem(text, value)
        ui.workers.setMaximum(cpus)
        ui.workers.setSpecialValueText(f"automatic ({_worker.worker_count(0)} of {cpus} CPUs)")
        self.resampling = ResamplingBox(self)
        ui.resamplingRow.addWidget(self.resampling)
        align_labels(ui.fieldsLayout, self.resampling.ui.resamplingLayout)
        ui.folder.setPlaceholderText(tempfile.gettempdir())
        ui.keyHelp.setText(f'<a href="{API_KEY_HELP}">Get a free key</a>')
        ui.keyHelp.setToolTip(API_KEY_HELP)
        ui.keyHelp.setOpenExternalLinks(True)
        ui.note.setText(f"Kept in {config.folder / SETTINGS_FILE}")
        ui.note.setToolTip(str(config.folder / SETTINGS_FILE))  # the text is cut where the window is narrow
        for label in (ui.note, ui.memoryNote):
            style.set_role(label, "dim")

        def percent(key: str, widget: QtWidgets.QWidget) -> Field:
            return Field(key, widget, lambda share: round(100 * share), lambda number: number / 100)

        self.fields = (
            Field("gui.theme", ui.theme), Field("display.interval", ui.speed), Field("log.level", ui.level, str.upper),
            Field("gui.confirm_in_place", ui.confirm), Field("workers", ui.workers, lambda count: max(0, count)),
            percent("memory.fraction", ui.memory),
            *(Field(key, widget) for key, widget in self.resampling.fields().items()),
            Field(FOLDER, ui.folder, stored=usable_folder), Field("temp.auto_clean", ui.autoClean),
            percent("temp.low_free", ui.lowFree), percent("temp.min_share", ui.minShare),
            Field(API_KEY, ui.apiKey), Field(SIMBAD_SERVER, ui.server))
        for field in self.fields:
            self._connect(field)
        NoWheel(self, [field.widget for field in self.fields
                       if isinstance(field.widget, QtWidgets.QComboBox | QtWidgets.QSpinBox)])
        ui.showKey.toggled.connect(self._show_key)
        ui.browseButton.clicked.connect(lambda checked=False: self._browse())
        ui.defaultsButton.clicked.connect(lambda checked=False: self.reset())
        window.settings_changed.connect(self._setting_changed)
        self.reread()

    def _connect(self, field: Field) -> None:
        """Store the field when the user changes it."""
        widget = field.widget
        if isinstance(widget, QtWidgets.QComboBox):
            widget.activated.connect(lambda row: self.store(field))
        elif isinstance(widget, QtWidgets.QSpinBox):
            widget.valueChanged.connect(lambda number: self.store(field))
        elif isinstance(widget, QtWidgets.QAbstractButton):
            widget.clicked.connect(lambda checked=False: self.store(field))
        elif isinstance(widget, QtWidgets.QLineEdit):
            widget.editingFinished.connect(lambda: self.store(field))

    # ----- showing ----------------------------------------------------------------

    def _setting_changed(self, key: str) -> None:
        """Show a change made in another window (its own are shown already)."""
        self.reread()

    def reread(self) -> None:
        """Show the settings as they are stored now; a text being typed is left alone."""
        stored = config.values()
        for field in self.fields:
            if isinstance(field.widget, QtWidgets.QLineEdit) and field.widget.isModified():
                continue
            field.widget.blockSignals(True)
            try:
                self._show(field.widget, field.shown(stored[field.key]))
            except OverflowError as exc:
                logger.warning("setting %s not shown: %s (%s)", field.key, stored[field.key], exc)
            field.widget.blockSignals(False)
        self.resampling.update_fields()
        try:
            self.ui.memoryNote.setText(f"of the free memory: {temp.size_text(temp.budget_bytes())} now")
        except OverflowError:
            self.ui.memoryNote.clear()

    @staticmethod
    def _show(widget: QtWidgets.QWidget, value: Any) -> None:
        """Show a value, also one a list or a range does not have: ``myraf config`` takes any."""
        if isinstance(widget, QtWidgets.QComboBox):
            widget.setPlaceholderText(f"{value} (not known)")
            widget.setCurrentIndex(widget.findData(value))
            return
        if isinstance(widget, QtWidgets.QSpinBox):
            if not -2 ** 31 <= value < 2 ** 31:
                raise OverflowError("no field can hold this number")
            widget.setRange(min(widget.minimum(), value), max(widget.maximum(), value))
        set_field(widget, value)

    def _show_key(self, on: bool) -> None:
        modes = QtWidgets.QLineEdit.EchoMode
        self.ui.apiKey.setEchoMode(modes.Normal if on else modes.Password)

    # ----- changing ---------------------------------------------------------------

    def store(self, field: Field) -> None:
        """Store what the user chose in a field; one that is refused goes back to what is stored."""
        widget = field.widget
        if field.key in (INTERPOLANT, MATCH_IRAF):  # choosing one may have changed the other
            self.main.store({MATCH_IRAF: self.resampling.ui.matchIraf.isChecked(),
                             INTERPOLANT: self.resampling.ui.interpolant.currentData()})
            self.reread()
            return
        value = widget.currentData() if isinstance(widget, QtWidgets.QComboBox) else field_value(widget)
        if isinstance(widget, QtWidgets.QLineEdit):
            if not widget.isModified():  # only passed through
                return
            value = value.strip()
            widget.setModified(False)
        try:
            self.main.change_setting(field.key, field.stored(value))
        except (OSError, ValueError) as exc:
            self.main.show_error(self.title, exc)
            self.reread()

    def reset(self) -> None:
        """Put this window's settings back to their defaults, after asking; the astrometry.net key is kept."""
        if not self.ask("Put these settings back to their defaults? Your astrometry.net key is kept."):
            return
        self.main.store({field.key: config.default(field.key) for field in self.fields if field.key != API_KEY})
        self.reread()

    def _browse(self) -> None:
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Folder for temporary files", str(temp.folder()))
        if folder:
            self.ui.folder.setText(folder)
            self.ui.folder.setModified(True)
            self.store(next(field for field in self.fields if field.key == FOLDER))
