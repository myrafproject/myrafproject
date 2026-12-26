"""The Astrometry form: ``solve_field``, plate solving with astrometry.net.

The API key is the one in the settings, or typed here. As in v3 it is stored
only when asked to ("Remember the key"); taking the tick away forgets it at
the next run.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from PySide6 import QtWidgets

from myrafgui import style
from myrafgui.forms.base import BaseForm, Operation
from myrafgui.ui.ui_astrometry import Ui_Astrometry
from myraflib._astrometry import MIN_SOURCES
from myraflib.config import config
from myraflib.utils import API_KEY_HELP

KEY, REMEMBER = "edit.wcs.astrometry_apikey", "edit.wcs.save"


class AstrometryForm(BaseForm):
    """Give the images a WCS."""

    title = "Astrometry"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_Astrometry()
        self.form.setupUi(self.ui.body)
        style.set_role(self.form.note, "dim")
        self.form.keyHelp.setText(f'<a href="{API_KEY_HELP}">Get a free key</a>')
        self.form.keyHelp.setToolTip(API_KEY_HELP)
        self.form.keyHelp.setOpenExternalLinks(True)
        self.form.showKey.toggled.connect(self._show_key)
        self.form.uploadImage.toggled.connect(self._update_note)
        self.main.settings_changed.connect(self._setting_changed)
        self._update_note()

    def _show_key(self, on: bool) -> None:
        modes = QtWidgets.QLineEdit.EchoMode
        self.form.apiKey.setEchoMode(modes.Normal if on else modes.Password)

    def _update_note(self) -> None:
        """Say what leaves this computer."""
        sent = "the images" if self.form.uploadImage.isChecked() else (
            f"the positions of the brightest stars, or the image if it has fewer than {MIN_SOURCES},")
        self.form.note.setText(f"Sends {sent} to nova.astrometry.net, where others may see them.")

    # ----- settings -----------------------------------------------------------

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {"edit.wcs.timeout": self.form.timeout, "edit.wcs.upload_image": self.form.uploadImage}

    def load_settings(self, read: Callable[[str], Any] | None = None) -> None:
        """Fill the fields; "Defaults" leaves the key, as in the Settings window."""
        super().load_settings(read)
        if read is None:
            self._load_key()

    def _load_key(self) -> None:
        self.form.apiKey.setText(config.get(KEY))
        self.form.remember.setChecked(bool(config.get(KEY) or config.get(REMEMBER)))  # a key set by the CLI is kept too

    def _setting_changed(self, key: str) -> None:
        """Take a key given in the Settings window while the form is open."""
        if key == KEY:
            self._load_key()

    def values(self) -> dict[str, Any]:
        """Return the options, and the key only when it is to be remembered."""
        remember = self.form.remember.isChecked()
        return {**super().values(), REMEMBER: remember, KEY: self.form.apiKey.text().strip() if remember else ""}

    # ----- running ------------------------------------------------------------

    def operation(self) -> Operation:
        key = self.form.apiKey.text().strip()
        if not key:
            raise ValueError(f"give your astrometry.net API key; get a free one at {API_KEY_HELP}")
        timeout, upload = self.form.timeout.value(), self.form.uploadImage.isChecked()
        return lambda images, save_to: images.solve_field(key, timeout, upload, save_to=save_to)
