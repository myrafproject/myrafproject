"""Tools → Analyze storage: the temporary sessions on disk, to restore or delete (``temp.analyze``).

A session is the folder where one MYRaf process kept results that did not fit
in memory. One whose process is gone (a crash, a kill) is a leftover: Restore
writes the finished frames of one of its batches to the "Save to" folder,
which must be given, as a new group (``FitsArray.restore``); Delete removes it
(``temp.clean``) after asking. Sessions of a running MYRaf are only listed.
One of another computer that uses the same folder can be restored, but not
deleted: it may be in use there.

By default MYRaf deletes leftovers when it starts, so the list is usually
empty; the box below it (the setting ``temp.auto_clean``) keeps them. The
window never opens on its own: when the disk is nearly full, the main window
offers it (``temp.disk_check``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui.forms.base import KEPT, BaseForm
from myrafgui.jobs import Job
from myrafgui.references import of_images
from myrafgui.ui.ui_storage import Ui_Storage
from myraflib import temp
from myraflib.config import config
from myraflib.fitsarray import FitsArray

ROLE = QtCore.Qt.ItemDataRole.UserRole  # an item's row of ``temp.analyze`` or ``temp.batches``, as a dict


def local_time(date: str) -> str:
    """Return a manifest's date (UTC) in the computer's time zone, to the minute; as it is when it is not one."""
    try:
        return f"{datetime.fromisoformat(date).astimezone():%Y-%m-%d %H:%M}"
    except ValueError:
        return date


def _rows(table: Any) -> list[dict[str, Any]]:
    """Return a table's rows as dicts of plain values."""
    return [dict(zip(table.colnames, row, strict=True))
            for row in zip(*(table[name].tolist() for name in table.colnames), strict=True)]


class StorageForm(BaseForm):
    """List, restore and delete temporary sessions; see the module's description."""

    title = "Analyze storage"
    makes_images = True

    def build(self) -> None:
        self.form = Ui_Storage()
        self.form.setupUi(self.ui.body)
        ui = self.form
        self.ui.formLayout.setStretchFactor(self.ui.body, 1)  # the list takes the window's free height
        self.ui.folder.setPlaceholderText("A folder for the restored frames")
        self.ui.runButton.setText("Restore")
        header = ui.sessions.header()
        header.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        ui.autoClean.clicked.connect(self._store_auto_clean)
        self.main.settings_changed.connect(self._setting_changed)
        self.delete_action = self._action("Delete", "Del", self.delete)
        self.refresh_action = self._action("Refresh", "F5", self.refresh)
        self.refresh_action.setShortcutContext(QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.addAction(self.refresh_action)  # F5 works anywhere in the form, Del only in the list
        ui.deleteButton.clicked.connect(lambda checked=False: self.delete())
        ui.deleteAllButton.clicked.connect(lambda checked=False: self.delete_all())
        ui.refreshButton.clicked.connect(lambda checked=False: self.refresh())
        ui.sessions.itemSelectionChanged.connect(self.update_summary)

    def _action(self, text: str, keys: str, slot: Any) -> QtGui.QAction:
        """Return an entry of the list's context menu, with its key."""
        action = QtGui.QAction(text, self)
        action.setShortcut(QtGui.QKeySequence(keys))
        action.setShortcutContext(QtCore.Qt.ShortcutContext.WidgetShortcut)
        action.triggered.connect(lambda checked=False: slot())
        self.form.sessions.addAction(action)
        return action

    def _store_auto_clean(self, on: bool) -> None:
        if not self.main.store({"temp.auto_clean": on}):
            self.form.autoClean.setChecked(not on)

    # ----- the list -------------------------------------------------------------

    def refresh(self) -> StorageForm:
        """List the sessions on disk again, keeping the one selected (else the first leftover); return this form."""
        ui, chosen = self.form, self.session()
        ui.autoClean.setChecked(bool(config.get("temp.auto_clean")))
        ui.sessions.blockSignals(True)
        ui.sessions.clear()
        for row in _rows(temp.analyze()):
            item = self._add(ui.sessions, row, row["session"], temp.size_text(row["size"]), row["status"])
            held = _rows(temp.batches(row["session"])) if row["batches"] else []
            for batch in held:
                self._add(item, batch, f"batch {batch['batch']} · {batch['operation']}")
            item.setExpanded(len(held) > 1)
        items = self.items()
        names = [item.data(0, ROLE)["session"] for item in items]
        if chosen is not None and chosen["session"] in names:
            ui.sessions.setCurrentItem(items[names.index(chosen["session"])])
        elif leftovers := self.leftovers():
            ui.sessions.setCurrentItem(items[names.index(leftovers[0]["session"])])
        ui.sessions.blockSignals(False)
        self.update_summary()
        return self

    def _setting_changed(self, key: str) -> None:
        """The Settings window has the box too, and the folder."""
        if key in ("temp.auto_clean", "temp.folder"):
            self.refresh()

    @staticmethod
    def _add(parent: QtWidgets.QTreeWidget | QtWidgets.QTreeWidgetItem, row: dict[str, Any], name: str,
             size: str = "", status: str = "") -> QtWidgets.QTreeWidgetItem:
        """Add a session, or a batch below its session, and return its item."""
        frames = f"{row['finished']} of {row['frames']}" if row["frames"] else ""
        item = QtWidgets.QTreeWidgetItem(parent, [name, local_time(row["date"]), size, frames, status])
        item.setData(0, ROLE, row)
        return item

    def items(self) -> list[QtWidgets.QTreeWidgetItem]:
        """Return the sessions' items."""
        tree = self.form.sessions
        return [item for at in range(tree.topLevelItemCount()) if (item := tree.topLevelItem(at)) is not None]

    def leftovers(self) -> list[dict[str, Any]]:
        """Return the sessions listed that are left over: no running MYRaf uses them."""
        rows = [item.data(0, ROLE) for item in self.items()]
        return [row for row in rows if row["status"] == "leftover"]

    def session(self) -> dict[str, Any] | None:
        """Return the session selected (also through one of its batches), or ``None``."""
        items = self.form.sessions.selectedItems()
        return (items[0].parent() or items[0]).data(0, ROLE) if items else None

    def batch(self) -> dict[str, Any] | None:
        """Return the batch Restore takes: the one selected, else the session's last with finished frames."""
        items = self.form.sessions.selectedItems()
        if not items:
            return None
        chosen = [items[0]] if items[0].parent() is not None else [
            items[0].child(at) for at in reversed(range(items[0].childCount()))]
        return next((row for item in chosen if (row := item.data(0, ROLE))["finished"]), None)

    def update_summary(self) -> None:
        """Say what Restore would do now; enable the buttons that have something to work on."""
        ui, session, batch, leftovers = self.form, self.session(), self.batch(), self.leftovers()
        idle, status = not self.busy(), "" if session is None else session["status"]
        leftover = status == "leftover"
        self.ui.runButton.setEnabled(idle and batch is not None and status != "running")
        self.delete_action.setEnabled(idle and leftover)
        ui.deleteButton.setEnabled(idle and leftover)
        ui.deleteAllButton.setEnabled(idle and bool(leftovers))
        if self.busy():
            text = "running…"
        elif not leftovers and session is None:
            text = f"no leftover files in {temp.folder()}"
        elif session is None:
            text = "select a session"
        elif status == "running":
            text = "in use by a running MYRaf"
        elif batch is None:
            text = "no finished frames to restore"
        else:
            text = f"restores {batch['finished']} frame(s) of batch {batch['batch']} ({batch['operation']})"
        if idle and session is not None and status == "other computer":
            text += f"; may be in use on {session['computer'] or 'another computer'}"
        self.ui.summary.setText(text)

    # ----- restoring --------------------------------------------------------------

    def run(self) -> Job | None:
        """Write the finished frames of the batch chosen to the folder, as a job; return it, or ``None`` if refused."""
        session, batch, folder = self.session(), self.batch(), self.folder()
        if session is None or batch is None or not self.ui.runButton.isEnabled():
            return None
        if folder is None:
            self.main.show_message(f"{self.title}: choose a folder for the restored frames", error=True)
            return None
        name, number = session["session"], batch["batch"]
        try:
            files = [folder / temp.output_name(file) for file in temp.finished_frames(name, number)]
        except (FileNotFoundError, ValueError) as exc:  # deleted since it was listed
            self.main.show_error(self.title, exc)
            self.refresh()
            return None
        there = self._may_replace(files)
        if there is None:
            return None
        self.save_to = folder

        def restored(images: FitsArray) -> None:
            self.main.add_files(of_images(images), f"{batch['operation']} (restored)")
            self.main.show_message(f"Restore: wrote to {folder.name}: {len(images)} image(s)")

        return self.start("Restore", lambda progress, cancel: FitsArray.restore(
            name, number, progress=progress, cancel=cancel, save_to=folder, overwrite=bool(there)),
            restored, changes=there, kept=KEPT)

    # ----- deleting ---------------------------------------------------------------

    def delete(self) -> Job | None:
        """Delete the session selected, after asking; return the job, or ``None`` when refused."""
        session = self.session()
        if session is None or not self.delete_action.isEnabled():
            return None
        return self._delete([session], session["session"])

    def delete_all(self) -> Job | None:
        """Delete every leftover, after asking; return the job, or ``None`` when refused."""
        if self.busy() or not self.refresh().leftovers():  # looked at again: "all" must be what the question says
            return None
        return self._delete(self.leftovers(), "all")

    def _delete(self, sessions: list[dict[str, Any]], which: str) -> Job | None:
        size, frames = (sum(row[name] for row in sessions) for name in ("size", "finished"))
        what = f"all {len(sessions)} leftover sessions" if which == "all" else which
        lost = f"\n{frames} finished frame(s) can then no longer be restored." if frames else ""
        if not self.ask(f"Delete {what} ({temp.size_text(size)})?{lost}"):
            return None

        def deleted(freed: int) -> None:
            kept = {row["session"] for row in self.leftovers()} & {row["session"] for row in sessions}
            self.main.show_message(f"Delete: freed {temp.size_text(freed)}" + (
                f"; {len(kept)} session(s) could not be deleted completely" if kept else ""), error=bool(kept))

        return self.start("Delete", lambda progress, cancel: temp.clean(which), deleted, self.refresh)
