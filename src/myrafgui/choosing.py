"""Choosing a second image, or a group, for a form that works on the files selected in the tree.

:class:`ImageBox` takes one image: a file of the tree, listed with its group,
or the path of any other file, typed or browsed for. :class:`GroupList` lists
the tree's groups. Both follow the tree, and keep what was chosen when groups
are renamed, merged or removed.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from PySide6 import QtCore, QtWidgets

from myrafgui import references
from myrafgui.forms.base import BaseForm
from myrafgui.ui.ui_image_box import Ui_ImageBox
from myrafgui.widgets import FITS_FILES, offer, search_list


def _follow_tree(form: BaseForm, owner: QtCore.QObject) -> QtCore.QTimer:
    """Return a timer that times out once whenever the tree has changed and settled."""
    timer = QtCore.QTimer(owner)
    timer.setSingleShot(True)
    timer.setInterval(0)
    form.main.files.selection_changed.connect(timer.start)
    return timer


class ImageBox(QtWidgets.QWidget):
    """A field for one image; see the module's description. Empty means what ``placeholder`` says."""

    changed = QtCore.Signal()

    def __init__(self, form: BaseForm, placeholder: str) -> None:
        super().__init__(form)
        self.form, self.files = form, form.main.files
        self.ui = Ui_ImageBox()
        self.ui.setupUi(self)
        self.listed: dict[str, Path] = {}
        cast(QtWidgets.QLineEdit, self.ui.image.lineEdit()).setPlaceholderText(placeholder)
        search_list(self.ui.image)
        self.ui.browseButton.clicked.connect(lambda checked=False: self.browse())
        self.ui.image.editTextChanged.connect(self.changed)
        _follow_tree(form, self).timeout.connect(self._list)
        self._list()

    def _list(self) -> None:
        """List the tree's files; the image chosen stays chosen, also when its group has another name or is gone."""
        listed: dict[str, Path] = {}
        for group in self.files.groups():
            for path in self.files.paths(group):
                text = f"{path.name} · {self.files.name(group)}"
                listed[text if listed.get(text, path) == path else str(path)] = path
        if listed == self.listed:
            return
        chosen = self.listed.get(self.ui.image.currentText())
        self.listed = listed
        offer(self.ui.image, list(listed))
        if chosen is not None:
            self.set_path(chosen)

    def set_path(self, path: Path) -> None:
        """Choose ``path``, from the list when it is in the tree."""
        texts = [text for text, listed in self.listed.items() if listed == path]
        self.ui.image.setEditText(texts[0] if texts else str(path))

    def path(self) -> Path | None:
        """Return the image chosen, or ``None`` when the field is empty; raise ``ValueError`` when there is no file."""
        text = self.ui.image.currentText().strip()
        if not text:
            return None
        path = self.listed.get(text, Path(text).expanduser())
        if not references.file_of(path).is_file():
            raise ValueError(f"no file {text}")
        return path

    def browse(self) -> None:
        """Ask for a file, and for one of its images when it has several, and choose it."""
        title = f"{self.form.title}: choose an image"
        name, _ = QtWidgets.QFileDialog.getOpenFileName(self, title, "", FITS_FILES)
        if not name:
            return
        images = references.in_file(Path(name))
        path = images[0]
        if len(images) > 1:
            names = [image.name for image in images]
            chosen, ok = QtWidgets.QInputDialog.getItem(
                self, title, f"{Path(name).name} has {len(images)} images:", names, editable=False)
            if not ok:
                return
            path = images[names.index(chosen)]
        self.set_path(path)


class GroupList(QtCore.QObject):
    """Lists the tree's groups in a combo box of ``form``."""

    def __init__(self, box: QtWidgets.QComboBox, form: BaseForm) -> None:
        super().__init__(box)
        self.box, self.files = box, form.main.files
        self.groups: list[QtWidgets.QTreeWidgetItem] = []
        _follow_tree(form, self).timeout.connect(self._list)
        self._list()

    def _list(self) -> None:
        groups = self.files.groups()
        names = [self.files.name(group) for group in groups]
        if groups == self.groups and names == [self.box.itemText(row) for row in range(self.box.count())]:
            return
        row = self.box.currentIndex()
        chosen = self.groups[row] if row >= 0 else None
        self.groups = groups
        self.box.clear()
        self.box.addItems(names)
        if chosen in groups:
            self.box.setCurrentIndex(groups.index(chosen))

    def paths(self) -> list[Path]:
        """Return the files of the group chosen; raise ``ValueError`` when there is none."""
        row = self.box.currentIndex()
        paths = self.files.paths(self.groups[row]) if row >= 0 else []
        if not paths:
            raise ValueError("choose a group with images")
        return paths
