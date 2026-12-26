"""The header of a file as the window shows it: its keywords, and which file the tree's last click chose."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from astropy.io import fits
from PySide6 import QtCore

from myrafgui.messages import error_text
from myraflib.fits import Fits

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

logger = logging.getLogger(__name__)

SKIPPED = ("", "COMMENT", "HISTORY")

Cards = dict[str, tuple[Any, str]]  # keyword: (value, comment), in header order


def read_cards(path: Path) -> Cards:
    """Return a file's header cards (COMMENT, HISTORY, blank cards and the pixel array's keywords left out)."""
    header = Fits.from_path(path).pure_header()
    return {key: (header[key], header.comments[key]) for key in header if key not in SKIPPED}


def show_value(value: Any) -> str:
    """Return a header value as the window shows it (an undefined value as nothing)."""
    if value is None or isinstance(value, fits.card.Undefined):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class CurrentHeader(QtCore.QObject):
    """The header of the file last clicked in the tree (of a group its first), read again when MYRaf changes it."""

    changed = QtCore.Signal()

    def __init__(self, window: MainWindow, parent: QtCore.QObject) -> None:
        super().__init__(parent)
        self.main = window
        self.path: Path | None = None
        self.cards: Cards = {}
        self.error = ""  # why the file cannot be read
        self._pending = False
        window.files.selection_changed.connect(self._tree_changed)
        window.files_changed.connect(self._files_changed)
        self.read()

    def read(self) -> None:
        """Read the header of the file last clicked (without one, of the file read before)."""
        self.path = self.main.files.current_file() or self.path
        self.cards, self.error = {}, ""
        if self.path is not None:
            try:
                self.cards = read_cards(self.path)
            except Exception as exc:
                logger.warning("cannot read the header of %s: %s", self.path, exc)
                self.error = error_text(exc)
        self.changed.emit()

    def _tree_changed(self) -> None:
        """Follow the tree once it has settled."""
        if not self._pending:
            self._pending = True
            QtCore.QTimer.singleShot(0, self, self._follow)

    def _follow(self) -> None:
        self._pending = False
        path = self.main.files.current_file()
        if path is not None and path != self.path:
            self.read()

    def _files_changed(self, paths: Sequence[Path]) -> None:
        if self.path in paths:
            self.read()
