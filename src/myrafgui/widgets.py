"""Small widgets shared by the main window and the forms."""

from __future__ import annotations

import bisect
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import style
from myrafgui.jobs import Job, JobFunction, Jobs
from myraflib.choices import FITS_ENDINGS, PACKED_ENDINGS

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

FITS_FILES = f"FITS files ({' '.join(f'*{ending}' for ending in (*FITS_ENDINGS, *PACKED_ENDINGS))});;All files (*)"


def align_labels(*layouts: QtWidgets.QFormLayout) -> None:
    """Give the labels of several form layouts one width, so the fields of all of them line up."""
    role = QtWidgets.QFormLayout.ItemRole.LabelRole
    items = [layout.itemAt(row, role) for layout in layouts for row in range(layout.rowCount())]
    labels = [label for item in items if item is not None and (label := item.widget()) is not None]
    width = max(label.sizeHint().width() for label in labels)
    for label in labels:
        label.setMinimumWidth(width)


def ask_where(window: MainWindow, parent: QtWidgets.QWidget, heading: str, title: str,
              formats: Mapping[str, str]) -> Path | None:
    """Ask for the file to write; return ``None`` when there is none to be written.

    ``title`` is what it is suggested to be called. ``formats`` says what an extension stands for, the usual one
    first; a name without one of them gets that of the format chosen.
    """
    usual = next(iter(formats))
    extensions: dict[str, list[str]] = {}
    for extension, text in formats.items():
        extensions.setdefault(text, []).append(extension)
    filters = {f"{text} ({' '.join(f'*{name}' for name in names)})": names[0] for text, names in extensions.items()}
    suggested = re.sub(r"[^\w.-]+", "_", title).strip("_") + usual
    name, chosen = QtWidgets.QFileDialog.getSaveFileName(parent, heading, suggested, ";;".join(filters))
    if not name:
        return None
    path = Path(name)
    if path.suffix.lower() not in formats:
        path = path.with_name(path.name + filters.get(chosen, usual))
        if path.exists():  # the dialog asked about the name typed, not about this one
            window.show_message(f"Not saved: {path.name} exists; choose it to replace it", error=True)
            return None
    return path


def hide_text(line: QtWidgets.QLineEdit, show: QtWidgets.QAbstractButton) -> None:
    """Show what is in ``line`` only while ``show`` is ticked, as for a password."""
    modes = QtWidgets.QLineEdit.EchoMode
    show.toggled.connect(lambda on: line.setEchoMode(modes.Normal if on else modes.Password))


def search_list(box: QtWidgets.QComboBox) -> None:
    """While typing in an editable combo box, list its entries that contain the text."""
    completer = cast(QtWidgets.QCompleter, box.completer())  # an editable box has one
    completer.setFilterMode(QtCore.Qt.MatchFlag.MatchContains)
    completer.setCompletionMode(QtWidgets.QCompleter.CompletionMode.PopupCompletion)


def offer(box: QtWidgets.QComboBox, texts: Sequence[str]) -> None:
    """List ``texts`` in an editable combo box, keeping what is typed in it."""
    typed = box.currentText()
    box.blockSignals(True)
    box.clear()
    box.addItems(list(texts))
    box.setCurrentIndex(-1)
    box.setEditText(typed)
    box.blockSignals(False)


class ElidedLabel(QtWidgets.QLabel):
    """One line of text. Where it is too long, "…" stands for its middle: its start and its end can be read.

    Names joined by " | " are shortened each on its own. :meth:`text` is always the whole text, and so is what is
    selected and copied: there, "…" is what it stands for.
    """

    BETWEEN = " | "

    _whole = ""
    _places: Sequence[int] = (0,)  # for each letter shown, where it is in the whole text; and the end

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTextFormat(QtCore.Qt.TextFormat.PlainText)  # a name may hold "<b>"

    def text(self) -> str:
        return self._whole

    def setText(self, text: str) -> None:  # noqa: N802 (Qt's name)
        self._whole = text
        self._shorten()
        self.updateGeometry()

    def clear(self) -> None:
        self.setText("")

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802 (Qt's name)
        margins = self.contentsMargins()
        width = self.fontMetrics().horizontalAdvance(self._whole) + margins.left() + margins.right()
        return QtCore.QSize(width, super().sizeHint().height())

    def minimumSizeHint(self) -> QtCore.QSize:  # noqa: N802 (Qt's name)
        return QtCore.QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802 (Qt's name)
        super().resizeEvent(event)
        self._shorten()

    def changeEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802 (Qt's name)
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.Type.FontChange, QtCore.QEvent.Type.StyleChange):
            self._shorten()

    def _shorten(self) -> None:
        """Show as much of the text as there is room for."""
        measure, parts = self.fontMetrics().horizontalAdvance, self._whole.split(self.BETWEEN)
        widths = [measure(part) for part in parts]
        room = self.contentsRect().width() - (len(parts) - 1) * measure(self.BETWEEN)
        for done, index in enumerate(sorted(range(len(parts)), key=widths.__getitem__)):
            widths[index] = min(widths[index], room // (len(parts) - done))  # what a short one leaves, the others get
            room -= widths[index]
        shown, places, start = [], [], 0
        for part, width in zip(parts, widths, strict=True):
            left, right = self._middle(part, width)
            shown.append(part[:left] + "…" * (left < right) + part[right:])
            places += [*range(start, start + left + (left < right)), *range(start + right, start + len(part))]
            start += len(part) + len(self.BETWEEN)
            places += range(start - len(self.BETWEEN), start)
        self._places = places[:len(places) - len(self.BETWEEN) + 1]
        if super().text() != (text := self.BETWEEN.join(shown)):
            super().setText(text)

    def _middle(self, text: str, room: int) -> tuple[int, int]:
        """Return from where to where ``text`` is left out, for the rest and "…" to fit in ``room``."""
        measure = self.fontMetrics().horizontalAdvance

        def ends(count: int) -> tuple[int, int]:
            return (count + 1) // 2, len(text) - count // 2  # of ``count`` letters, half are at the start

        def width(count: int) -> int:
            left, right = ends(count)
            return measure(f"{text[:left]}…{text[right:]}")

        if measure(text) <= room:
            return len(text), len(text)
        return ends(max(0, bisect.bisect_right(range(len(text)), room, key=width) - 1))

    def selectedText(self) -> str:  # noqa: N802 (Qt's name)
        start, last = max(0, self.selectionStart()), len(self._places) - 1
        end = start + len(super().selectedText())
        return self._whole[self._places[min(start, last)]:self._places[min(end, last)]]

    def copy(self) -> None:
        """Copy the text selected."""
        QtWidgets.QApplication.clipboard().setText(self.selectedText())

    def select_all(self) -> None:
        """Select the whole text."""
        self.setSelection(0, len(super().text()))

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:  # noqa: N802 (Qt's name)
        """The menu of a text that can be selected: Qt's own would copy the "…"."""
        if not self.textInteractionFlags() & QtCore.Qt.TextInteractionFlag.TextSelectableByMouse:
            event.ignore()
            return
        menu = QtWidgets.QMenu(self)
        menu.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction("Copy", self.copy).setEnabled(self.hasSelectedText())
        menu.addAction("Select all", self.select_all)
        menu.popup(event.globalPos())

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802 (Qt's name)
        """On Linux, a selected text can be pasted with the wheel: with what the "…" stands for."""
        super().mouseReleaseEvent(event)
        clipboard = QtWidgets.QApplication.clipboard()
        if clipboard.supportsSelection() and self.hasSelectedText():
            clipboard.setText(self.selectedText(), QtGui.QClipboard.Mode.Selection)


class NoWheel(QtCore.QObject):
    """Stop the mouse wheel from changing fields it only passes over: it turns those with the focus.

    For fields whose changes are stored at once.
    """

    def __init__(self, parent: QtCore.QObject, fields: Sequence[QtWidgets.QWidget]) -> None:
        super().__init__(parent)
        for field in fields:
            field.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)  # the wheel alone gives no focus
            field.installEventFilter(self)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802 (Qt's name)
        if event.type() != QtCore.QEvent.Type.Wheel or not isinstance(watched, QtWidgets.QWidget) or watched.hasFocus():
            return False
        event.ignore()
        return True


class Toaster(QtWidgets.QFrame):
    """A short message over the bottom right corner of its parent, gone after a few seconds or a click.

    With ``buttons`` (a text and what it does) it stays until one is pressed.
    Several messages stand above each other, the oldest at the bottom.
    """

    def __init__(self, parent: QtWidgets.QWidget, message: str, error: bool = False, timeout: int = 6000,
                 buttons: Sequence[tuple[str, Callable[[], object]]] = ()) -> None:
        super().__init__(parent)
        self.setObjectName("toaster")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.setAutoFillBackground(True)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        self.label = QtWidgets.QLabel(message, self)
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(420)
        if error:
            self.label.setStyleSheet("color: palette(bright-text);")
            palette = self.palette()
            palette.setColor(QtGui.QPalette.ColorRole.Window, QtGui.QColor("#a33"))
            self.setPalette(palette)  # for the themes without a style sheet
            style.set_role(self, "error")
        layout.addWidget(self.label)
        self.buttons = [self._button(text, slot) for text, slot in buttons]
        if self.buttons:
            row = QtWidgets.QHBoxLayout()
            row.addStretch(1)
            for button in self.buttons:
                row.addWidget(button)
            layout.addLayout(row)
        self.timer = QtCore.QTimer(self, singleShot=True, interval=timeout)
        self.timer.timeout.connect(self.close)
        parent.installEventFilter(self)

    def _button(self, text: str, slot: Callable[[], object]) -> QtWidgets.QPushButton:
        """Return a button that closes the message and calls ``slot``."""
        button = QtWidgets.QPushButton(text, self)
        button.clicked.connect(lambda checked=False: (self.close(), slot()))
        return button

    @classmethod
    def show_message(cls, parent: QtWidgets.QWidget, message: str, error: bool = False, timeout: int = 6000,
                     buttons: Sequence[tuple[str, Callable[[], object]]] = ()) -> Toaster:
        """Show ``message`` on ``parent`` and return the toaster."""
        toaster = cls(parent, message, error, timeout, buttons)
        toaster.adjustSize()
        toaster.show()
        toaster.raise_()
        cls.arrange(parent)
        if not buttons:
            toaster.timer.start()
        return toaster

    @staticmethod
    def arrange(parent: QtWidgets.QWidget) -> None:
        """Put the messages of ``parent`` above each other in its bottom right corner, the oldest at the bottom."""
        bottom = parent.height() - 12
        for toaster in parent.findChildren(Toaster, options=QtCore.Qt.FindChildOption.FindDirectChildrenOnly):
            if not toaster.isHidden():
                toaster.move(max(0, parent.width() - toaster.width() - 12), max(0, bottom - toaster.height()))
                bottom = toaster.y() - 6

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802 (Qt's name)
        if event.type() == QtCore.QEvent.Type.Resize and isinstance(watched, QtWidgets.QWidget):
            self.arrange(watched)
        return False

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        """Let the messages above move down."""
        super().closeEvent(event)
        self.hide()
        if (parent := self.parentWidget()) is not None:
            self.arrange(parent)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802 (Qt's name)
        if not self.buttons:
            self.close()


class JobDialog(QtWidgets.QProgressDialog):
    """The progress dialog of one job: the window is disabled until the job ends; Cancel stops it.

    When another job runs, this one has to wait for it. The dialog then says so and
    leaves the window usable, so what the job was started for may have changed at its end.

    The job's progress (``Reporter.advance``) moves the bar one step per item.
    Cancel ends a job that waits at once. One that runs is asked to stop, and the
    dialog stays up ("Cancelling…") until it has.
    """

    def __init__(self, parent: QtWidgets.QWidget, jobs: Jobs, title: str, label: str, total: int) -> None:
        super().__init__(label, "Cancel", 0, total, parent)
        self.setWindowTitle(title)
        self.setMinimumDuration(0)
        self.setAutoClose(False)
        self.setAutoReset(False)
        self.jobs = jobs
        self.label = label
        self.job: Job | None = None
        self.ended = False
        self.canceled.connect(self._cancel)

    def run(self, desc: str, fn: JobFunction, on_result: Callable[[Any], object],
            on_error: Callable[[BaseException], object],
            on_cancelled: Callable[[], object] | None = None) -> Job:
        """Show the dialog and run ``fn`` as a job; each callback runs after the dialog closed."""
        if (ahead := self.jobs.ahead()) is None:
            self.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        else:
            self._begun(ahead)
        self.jobs.job_started.connect(self._begun)
        self.setValue(0)
        self.show()

        def prepare(job: Job) -> None:
            job.reporter.advanced.connect(lambda segment: self.setValue(self.value() + 1))

        def ended(callback: Callable[..., object]) -> Callable[..., None]:
            def call(*args: Any) -> None:
                self._end()
                callback(*args)
            return call

        self.job = self.jobs.submit(desc, fn, on_result=ended(on_result), on_error=ended(on_error),
                                    on_cancelled=ended(on_cancelled or (lambda: None)), prepare=prepare)
        return self.job

    def _begun(self, job: Job) -> None:
        """Say which job this one waits for, until it is its turn."""
        self.setLabelText(self.label if job is self.job else f"{self.label}\nWaiting until “{job.desc}” is done.")

    def _cancel(self) -> None:
        if self.job is not None:
            self.jobs.cancel(self.job)
        if not self.ended:
            self.setLabelText("Cancelling…")
            self.show()  # QProgressDialog hides itself on Cancel: stay up until the job stops

    def _end(self) -> None:
        """Close without counting as a Cancel (QProgressDialog emits ``canceled`` when closed)."""
        self.ended = True
        self.canceled.disconnect(self._cancel)
        self.jobs.job_started.disconnect(self._begun)
        self.hide()
