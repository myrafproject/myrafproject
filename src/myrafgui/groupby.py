"""Group by: split a group by one or more header keywords.

The group's headers are read once, as a job behind a progress dialog with
Cancel. The Group by dialog then lists every keyword with how many values it
has across the group (keywords with one value only last), lets the user tick
several, order them, and shows how many groups the choice makes.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PySide6 import QtWidgets

from myrafgui.cards import SKIPPED
from myrafgui.jobs import Reporter, for_each
from myrafgui.keywords import KeywordPicker
from myrafgui.ui.ui_group_by import Ui_GroupByDialog
from myraflib.errors import Cancelled
from myraflib.fits import Fits

Headers = list[dict[str, Any]]


def read_header(path: Path) -> dict[str, Any]:
    """Return a file's header as ``{keyword: value}`` (no COMMENT, HISTORY or blank cards)."""
    header = Fits.from_path(path).pure_header()
    return {key: header[key] for key in header.keys() if key not in SKIPPED}


def read_headers(paths: Sequence[Path], progress: Reporter, cancel: threading.Event) -> Headers:
    """Read every file's header, in order; raise ``Cancelled`` when ``cancel`` is set."""
    headers: Headers = []
    if for_each("Reading headers", paths, lambda path: headers.append(read_header(path)), progress, cancel):
        raise Cancelled("group by cancelled")
    return headers


def value_counts(headers: Headers) -> dict[str, int]:
    """Return each keyword (in order of first appearance) with how many values it has; missing counts as one."""
    keys = list(dict.fromkeys(key for header in headers for key in header))
    return {key: len({_hashable(header.get(key)) for header in headers}) for key in keys}


def split(headers: Headers, keys: Sequence[str]) -> dict[tuple[Any, ...], list[int]]:
    """Return ``{values: positions}``: the files sharing each combination of values, in order of first appearance."""
    groups: dict[tuple[Any, ...], list[int]] = {}
    for position, header in enumerate(headers):
        groups.setdefault(tuple(_hashable(header.get(key)) for key in keys), []).append(position)
    return groups


def _hashable(value: Any) -> Any:
    try:
        hash(value)
    except TypeError:
        return repr(value)
    return value


class GroupByDialog(QtWidgets.QDialog):
    """Choose the keywords to group by: tick several, order them, and see how many groups they make."""

    def __init__(self, parent: QtWidgets.QWidget, headers: Headers) -> None:
        super().__init__(parent)
        self.ui = Ui_GroupByDialog()
        self.ui.setupUi(self)
        self.headers = headers
        self.ok = self.ui.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Group")
        self.picker = KeywordPicker("Tick the keywords to group by. Keywords with one value only are at the end.",
                                    "Order (names the new groups)")
        self.ui.pickerLayout.addWidget(self.picker)
        counts = value_counts(headers)
        ordered = [key for key in counts if counts[key] > 1] + [key for key in counts if counts[key] <= 1]
        self.picker.set_keywords({key: f"{counts[key]} value" + ("" if counts[key] == 1 else "s") for key in ordered})
        self.picker.changed.connect(self._update)
        self.ui.buttons.accepted.connect(self.accept)
        self.ui.buttons.rejected.connect(self.reject)
        self._update()

    def chosen(self) -> list[str]:
        """Return the ticked keywords in the chosen order."""
        return self.picker.chosen()

    def _update(self) -> None:
        keys = self.chosen()
        if keys:
            count = len(split(self.headers, keys))
            self.ui.summary.setText(f"Makes {count} group" + ("" if count == 1 else "s"))
        else:
            self.ui.summary.setText("Tick one or more keywords")
        self.ok.setEnabled(bool(keys))
