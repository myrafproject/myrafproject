"""Picking on the image: a mode a form turns on, to place marks or draw a rectangle with the mouse.

A form makes a picker and gives it a viewer (:meth:`Picker.start`). The
viewer then hands it the left mouse button, shows a bar saying who picks,
and offers the picker's actions as buttons, keys and in its context menu.
Everything else (zoom, pan, colours, frames) keeps working. A viewer has one
picker at a time, and a picker one viewer; closing either ends the picking.

- :class:`MarkPicker`: a list of positions. Double-click adds a mark, click
  selects it (click more to select more), Delete removes the selected ones,
  dragging a selected mark moves all of them; the one held stays on the image.
- :class:`RectanglePicker`: one rectangle of whole pixels (for Crop). Drag
  draws it, drag an edge or a corner to adjust it, drag inside to move it.

The picker holds what is picked, so the form and the image always show the
same thing: both change it through its methods and follow its signals. Every
change can be undone (Ctrl+Z). :class:`PickButton` is the form's button. Positions are 0-based pixels, on the image
the viewer shows.
"""

from __future__ import annotations

from collections.abc import Callable, Container, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import numpy.typing as npt
from astropy.wcs import WCS
from ginga.canvas.CanvasObject import CanvasObjectBase
from PySide6 import QtCore, QtGui, QtWidgets

from myraflib.positions import nearest_star, to_sky

if TYPE_CHECKING:
    from myrafgui.forms.base import BaseForm
    from myrafgui.frames import Frame
    from myrafgui.viewer import Viewer

Point = tuple[float, float]

REACH = 10  # how near the mouse must be to a mark or an edge, in Qt's units (at 100 %, pixels of the screen)
MARK_SIZE = 8  # a mark's radius, in Qt's units
NUMBERED = 300  # with more marks in view, their numbers and dark rims are not drawn
HISTORY = 100  # changes that can be undone
ASK_ABOVE = 10  # "Remove all" asks first when there are more marks than this
SNAP_REACH = 6  # how far a star may be when snapping, in image pixels (or REACH on the screen, if larger)
COLOUR, SELECTED, SHADOW = "lightgreen", "orange", "black"


class Overlay(CanvasObjectBase):
    """Draws something of ours on one image view with ``paint(view, context)``, whenever the view is drawn."""

    def __init__(self, paint: Callable[[Any, Any], None]) -> None:
        super().__init__(color=COLOUR, linewidth=1, alpha=1.0)
        self.kind = "myraf-overlay"
        self.editable = False
        self.paint = paint

    def draw(self, viewer: Any) -> None:
        self.paint(viewer, viewer.renderer.setup_cr(self))


class Picker(QtCore.QObject):
    """What :class:`MarkPicker` and :class:`RectanglePicker` share: the viewer, the undo history, the actions."""

    changed = QtCore.Signal()  # what is picked, or what the bar says
    selection_changed = QtCore.Signal()
    image_changed = QtCore.Signal()  # picking started or ended, or the viewer shows another image

    hint: ClassVar[str] = ""
    holding = True  # whether the last press took hold of something there is: that follows the mouse sooner

    def __init__(self, title: str, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.title = title
        self.viewer: Viewer | None = None
        self.path: Path | None = None  # the image the positions are on, also after picking ended
        self.wcs: WCS | None = None
        self.size: tuple[int, int] | None = None  # its columns and rows, if known
        self.message = ""  # shown in the bar instead of the hint, until the next change
        self._history: list[Any] = []
        self.undo_action = self.action("Undo", self.undo, "Ctrl+Z")
        self.finish_action = self.action("Finish picking", self.finish, "Esc")
        self.finish_action.setIconText("Finish")  # on buttons

    def action(self, text: str, slot: Callable[[], object], *keys: str) -> QtGui.QAction:
        """Return an action of this picker, shared by the viewer, its context menu and the form."""
        action = QtGui.QAction(text, self)
        action.setShortcuts([QtGui.QKeySequence(key) for key in keys])
        action.setShortcutContext(QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        action.setToolTip(f"{text} ({keys[0]})" if keys else text)
        action.triggered.connect(lambda checked=False: slot())
        return action

    # ----- the viewer -----------------------------------------------------------

    def start(self, viewer: Viewer) -> None:
        """Pick on ``viewer``, ending the picking under way there."""
        if self.viewer is not viewer:
            self.finish()
            viewer.picking.use(self)

    def finish(self) -> None:
        """End the picking; what was picked stays."""
        if self.viewer is not None:
            self.viewer.picking.use(None)

    def bind(self, viewer: Viewer | None) -> None:
        """Called by the viewer when the picking starts, or (``None``) ends."""
        self.viewer = viewer
        self.message = ""
        if viewer is not None and viewer.frame is not None:
            self.look_at(viewer.frame)
        else:
            self.image_changed.emit()
        self._update_actions()

    def look_at(self, frame: Frame) -> None:
        """The positions are now on ``frame``."""
        rows, columns = frame.data.shape[-2:]
        self.set_image(frame.path, frame.wcs, (columns, rows))

    def set_image(self, path: Path, wcs: WCS | None, size: tuple[int, int] | None = None) -> None:
        """Say which image the positions are on; its WCS gives their RA and Dec, ``size`` its columns and rows."""
        self.path, self.wcs, self.size = path, wcs, size
        self.image_changed.emit()

    def data(self) -> npt.NDArray[Any] | None:
        """Return the pixels of the image picked on, while picking."""
        return self.viewer.frame.data if self.viewer is not None and self.viewer.frame is not None else None

    def on_image(self, x: float, y: float) -> bool:
        """Return whether ``(x, y)`` is on the image picked on."""
        return self.data() is not None and not self.outside([(x, y)])

    def outside(self, points: Sequence[Point]) -> int:
        """Return how many of these positions are not on the image; none, when its size is not known."""
        if self.size is None or not points:
            return 0
        places = np.asarray(points, dtype=np.float64)
        return len(points) - int(np.all((places >= -0.5) & (places < np.array(self.size) - 0.5), axis=1).sum())

    def say(self, message: str) -> None:
        """Show ``message`` in the bar until the next change."""
        self.message = message
        self.changed.emit()

    # ----- changes and undo -------------------------------------------------------

    def state(self) -> Any:
        """Return what undo goes back to; :meth:`restore` takes it."""
        raise NotImplementedError

    def restore(self, state: Any) -> None:
        raise NotImplementedError

    def remember(self) -> None:
        """Keep the present state for undo; call it before each change."""
        self._history = [*self._history[1 - HISTORY:], self.state()]

    def undo(self) -> None:
        """Undo the last change."""
        if self._history:
            self.restore(self._history.pop())
            self._changed()

    def _changed(self) -> None:
        self.message = ""
        self._update_actions()
        self.changed.emit()

    def _update_actions(self) -> None:
        self.undo_action.setEnabled(bool(self._history))

    # ----- for the viewer ---------------------------------------------------------

    def summary(self) -> str:
        """Return what is picked, in a few words."""
        raise NotImplementedError

    def actions(self) -> list[QtGui.QAction]:
        """Return the actions shown as buttons and used as keys while picking."""
        raise NotImplementedError

    def menu(self, x: float, y: float) -> list[QtGui.QAction]:
        """Return the context menu's items, for a right click at ``(x, y)``."""
        return self.actions()

    def draw(self, view: Any, context: Any) -> None:
        """Draw what is picked on ``view``."""
        raise NotImplementedError

    def press(self, x: float, y: float, reach: float) -> bool:
        """The left button went down at ``(x, y)``; return whether a drag from here is the picker's (not a pan).

        ``reach`` is how near something must be to be meant, in image pixels.
        """
        return False

    def drag(self, x: float, y: float) -> None:
        """The mouse moved to ``(x, y)``, after a press the picker took."""

    def drop(self) -> None:
        """The button came up after a drag."""

    def click(self, x: float, y: float, reach: float) -> None:
        """The button went down and up at ``(x, y)`` without a drag."""

    def double_click(self, x: float, y: float, reach: float) -> None:
        """A double-click at ``(x, y)``."""


def _place(view: Any, points: npt.ArrayLike) -> npt.NDArray[np.float64]:
    """Return image positions as drawing coordinates of ``view``, in pixels of the screen."""
    canvas = np.asarray(view.get_coordmap("native").data_to(np.asarray(points, dtype=np.float64)), dtype=np.float64)
    return canvas[:, :2]


def draw_marks(view: Any, context: Any, points: npt.ArrayLike, names: Sequence[str],
               selected: Container[int], colour: str) -> None:
    """Draw a circle and a name at each position, those ``selected`` in orange, all at one size in the window."""
    if not len(names):
        return
    places, ratio = _place(view, points), view.ratio
    width, height = view.get_window_size()
    radius = MARK_SIZE * ratio
    margin = 2 * radius
    seen = np.flatnonzero(np.all((places > -margin) & (places < np.array([width, height]) + margin), axis=1))
    shadow = context.get_line(SHADOW, alpha=0.6, linewidth=3.5 * ratio)
    lines = {False: context.get_line(colour, linewidth=1.5 * ratio),
             True: context.get_line(SELECTED, linewidth=2.5 * ratio)}
    fills = {False: context.get_fill(colour), True: context.get_fill(SELECTED)}
    font = context.get_font("sans", fontsize=round(9 * ratio))
    for index in seen.tolist():
        x, y = places[index].tolist()
        chosen = index in selected
        if len(seen) <= NUMBERED:
            context.draw_circle(x, y, radius, line=shadow)
        context.draw_circle(x, y, radius, line=lines[chosen])
        if len(seen) <= NUMBERED:
            context.draw_text(x + 1.2 * radius, y - 0.8 * radius, names[index], font=font, fill=fills[chosen])


class MarkPicker(Picker):
    """A list of positions, numbered from 1 in the order of the list."""

    hint = "double-click adds, click selects, drag moves"

    def __init__(self, title: str, parent: QtCore.QObject | None = None) -> None:
        super().__init__(title, parent)
        self.points: list[Point] = []
        self.selected: set[int] = set()
        self.marked_on: Path | None = None  # the image shown at the last change: the viewer may have moved on
        self._drag: tuple[Point, int, list[Point]] | None = None  # where it started, the mark held, all marks then
        self._dragging = False
        self.select_all_action = self.action("Select all", self.select_all, "Ctrl+A")
        self.deselect_action = self.action("Deselect all", self.deselect, "Esc")
        self.remove_action = self.action("Remove selected", self.remove_selected, "Delete", "Backspace")
        self.remove_action.setIconText("Remove")  # on buttons
        self.remove_all_action = self.action("Remove all", self.remove_all)
        self.snap_action = self.action("Snap to star", lambda: None)
        self.snap_action.setCheckable(True)
        self.snap_action.setToolTip("Put new marks on the centre of the star next to the double-click")
        self._update_actions()

    # ----- the list ---------------------------------------------------------------

    def state(self) -> Any:
        return list(self.points), set(self.selected), self.marked_on

    def restore(self, state: Any) -> None:
        self.points, self.selected, self.marked_on = list(state[0]), set(state[1]), state[2]

    def add(self, points: Iterable[Point]) -> None:
        """Add marks at the end of the list."""
        self._set([*self.points, *points], self.selected)

    def replace(self, points: Iterable[Point], on: Path | None = None) -> None:
        """Put ``points`` in place of the whole list; they are ``on`` this image, or on the one shown."""
        self._set(list(points), set(), on)

    def set_point(self, index: int, x: float, y: float) -> None:
        """Move one mark, e.g. as typed in the form."""
        points = list(self.points)
        points[index] = (x, y)
        self._set(points, self.selected)

    def remove(self, indexes: Iterable[int]) -> None:
        """Remove the marks at ``indexes``."""
        gone = set(indexes)
        kept = [index for index in range(len(self.points)) if index not in gone]
        self._set([self.points[index] for index in kept],
                  {new for new, old in enumerate(kept) if old in self.selected})

    def remove_selected(self) -> None:
        """Remove the selected marks."""
        self.remove(self.selected)

    def remove_all(self) -> None:
        """Remove every mark, asking first when there are many."""
        if len(self.points) <= ASK_ABOVE or self.confirm(f"Remove all {len(self.points)} marks?"):
            self.replace([])

    def confirm(self, text: str) -> bool:
        """Ask the user (tests replace this)."""
        buttons = QtWidgets.QMessageBox.StandardButton
        return QtWidgets.QMessageBox.question(QtWidgets.QApplication.activeWindow(), self.title, text) == buttons.Yes

    def _set(self, points: list[Point], selected: set[int], on: Path | None = None) -> None:
        """Change the list, keeping the old one for undo (nothing happens when it is the same)."""
        if points == self.points and on in (None, self.marked_on):
            return
        self.remember()
        self.points, self.selected, self.marked_on = points, set(selected), on or self.path
        self._changed()

    # ----- the selection ------------------------------------------------------------

    def select(self, indexes: Iterable[int]) -> None:
        """Select these marks and no others; selecting changes nothing by itself."""
        chosen = {index for index in indexes if 0 <= index < len(self.points)}
        if chosen != self.selected:
            self.selected = chosen
            self._update_actions()
            self.selection_changed.emit()

    def select_all(self) -> None:
        """Select every mark."""
        self.select(range(len(self.points)))

    def deselect(self) -> None:
        """Select nothing."""
        self.select(())

    def _update_actions(self) -> None:
        super()._update_actions()
        some, any_selected = bool(self.points), bool(self.selected)
        self.select_all_action.setEnabled(some)
        self.remove_all_action.setEnabled(some)
        self.remove_action.setEnabled(any_selected)
        self.deselect_action.setEnabled(any_selected)
        # Esc first clears the selection, then ends the picking
        self.finish_action.setShortcut(QtGui.QKeySequence("" if any_selected else "Esc"))

    # ----- for the viewer -----------------------------------------------------------

    def summary(self) -> str:
        count = f"{len(self.points)} mark" + ("" if len(self.points) == 1 else "s")
        if outside := self.outside(self.points):
            count += f" ({outside} outside the image)"
        return count + (f", {len(self.selected)} selected" if self.selected else "")

    def actions(self) -> list[QtGui.QAction]:
        return [self.select_all_action, self.deselect_action, self.remove_action, self.remove_all_action,
                self.snap_action, self.undo_action, self.finish_action]

    def menu(self, x: float, y: float) -> list[QtGui.QAction]:
        add = self.action("Add mark here", lambda: self.place(x, y, 0.0))
        add.setEnabled(self.on_image(x, y))
        items = self.actions()
        items.insert(items.index(self.undo_action), add)
        return items

    def nearest(self, x: float, y: float, reach: float) -> int | None:
        """Return the mark nearest to ``(x, y)`` within ``reach``, or ``None``."""
        if not self.points:
            return None
        distances = np.hypot(*(np.asarray(self.points) - (x, y)).T)
        index = int(np.argmin(distances))
        return index if distances[index] <= reach else None

    def place(self, x: float, y: float, reach: float) -> None:
        """Add a mark at ``(x, y)`` of the image, or on the star next to it with "Snap to star"."""
        if not self.on_image(x, y):
            self.say("that is outside the image")
            return
        data = self.data()
        star = None
        if self.snap_action.isChecked() and data is not None:
            star = nearest_star(data, x, y, max(SNAP_REACH, reach))
        self.add([star or (x, y)])
        if self.snap_action.isChecked() and star is None:
            self.say("no star there, placed as clicked")

    def press(self, x: float, y: float, reach: float) -> bool:
        self._drag, held = None, self.nearest(x, y, reach)
        if held is None or held not in self.selected:
            return False
        self._drag, self._dragging = ((x, y), held, list(self.points)), False
        return True

    def drag(self, x: float, y: float) -> None:
        """Move the selected marks: the one held no farther than the image, the others by the same, also beyond it.

        So a list can be moved onto the stars of another image, which need not show all of them.
        """
        if self._drag is None or self.size is None:
            return
        start, held, points = self._drag
        shift_x, shift_y = (float(np.clip(to - pressed, min(0, mark) - mark, max(count - 1, mark) - mark))
                            for to, pressed, mark, count in zip((x, y), start, points[held], self.size, strict=True))
        if not self._dragging:  # one undo takes the whole drag back
            self.remember()
            self._dragging = True
        for index in self.selected:
            old_x, old_y = points[index]
            self.points[index] = (old_x + shift_x, old_y + shift_y)
        self.marked_on = self.path
        self._changed()

    def drop(self) -> None:
        self._drag = None

    def click(self, x: float, y: float, reach: float) -> None:
        index = self.nearest(x, y, reach)
        self.select(self.selected ^ {index} if index is not None else ())

    def double_click(self, x: float, y: float, reach: float) -> None:
        if self.nearest(x, y, reach) is None:
            self.place(x, y, reach)

    def draw(self, view: Any, context: Any) -> None:
        names = [str(number) for number in range(1, len(self.points) + 1)]
        draw_marks(view, context, self.points, names, self.selected, COLOUR)


class RectanglePicker(Picker):
    """One rectangle of whole pixels: its first column and row, width and height, as ``crop`` takes them."""

    hint = "drag draws, edges and inside adjust"

    def __init__(self, title: str, parent: QtCore.QObject | None = None) -> None:
        super().__init__(title, parent)
        self.rectangle: tuple[int, int, int, int] | None = None
        self._drag: tuple[str, Point, tuple[int, int, int, int] | None] | None = None  # what, from where, the old one
        self._dragging = False
        self.remove_action = self.action("Remove the rectangle", lambda: self.set(None), "Delete", "Backspace")
        self._update_actions()

    def state(self) -> Any:
        return self.rectangle

    def restore(self, state: Any) -> None:
        self.rectangle = state

    def set(self, rectangle: tuple[int, int, int, int] | None) -> None:
        """Set the rectangle (first column, first row, width, height), e.g. as typed in the form."""
        if rectangle != self.rectangle:
            self.remember()
            self.rectangle = rectangle
            self._changed()

    def _update_actions(self) -> None:
        super()._update_actions()
        self.remove_action.setEnabled(self.rectangle is not None)

    def summary(self) -> str:
        if self.rectangle is None:
            return "nothing drawn"
        x, y, width, height = self.rectangle
        return f"{width} x {height} from x {x}, y {y}"

    def actions(self) -> list[QtGui.QAction]:
        return [self.remove_action, self.undo_action, self.finish_action]

    def grip(self, x: float, y: float, reach: float) -> str:
        """Return what a press at ``(x, y)`` holds: edges (``l``, ``r``, ``b``, ``t``), ``inside``, or ``""``."""
        if self.rectangle is None:
            return ""
        first_x, first_y, width, height = self.rectangle
        held = ""
        near = first_x - 0.5 - reach <= x <= first_x + width - 0.5 + reach and (
            first_y - 0.5 - reach <= y <= first_y + height - 0.5 + reach)
        if not near:
            return ""
        for names, value, first, size in (("lr", x, first_x, width), ("bt", y, first_y, height)):
            distances = abs(value - (first - 0.5)), abs(value - (first + size - 0.5))
            if min(distances) <= reach:
                held += names[distances.index(min(distances))]
        return held or "inside"

    def press(self, x: float, y: float, reach: float) -> bool:
        held = self.grip(x, y, reach)
        self._drag, self._dragging = (held, (x, y), self.rectangle), False
        self.holding = bool(held)  # else a new one is drawn, but not by a slip of the mouse
        return True  # every left drag is the rectangle's

    def drag(self, x: float, y: float) -> None:
        data = self.data()
        if self._drag is None or data is None:
            return
        held, (from_x, from_y), old = self._drag
        rows, columns = data.shape[-2:]
        if old is None or not held:
            made = (*_span(from_x, x, columns), *_span(from_y, y, rows))
        else:
            left, bottom, right, top = old[0], old[1], old[0] + old[2] - 1, old[1] + old[3] - 1
            shift_x, shift_y = round(x - from_x), round(y - from_y)
            if held == "inside":
                shift_x = int(np.clip(shift_x, -left, max(columns - 1 - right, -left)))
                shift_y = int(np.clip(shift_y, -bottom, max(rows - 1 - top, -bottom)))
                made = (left + shift_x, right + shift_x, bottom + shift_y, top + shift_y)
            else:
                made = (*_span(left + shift_x * ("l" in held), right + shift_x * ("r" in held), columns),
                        *_span(bottom + shift_y * ("b" in held), top + shift_y * ("t" in held), rows))
        rectangle = (made[0], made[2], made[1] - made[0] + 1, made[3] - made[2] + 1)
        if rectangle == self.rectangle:
            return
        if not self._dragging:  # one undo takes the whole drag back
            self.remember()
            self._dragging = True
        self.rectangle = rectangle
        self._changed()

    def drop(self) -> None:
        self._drag = None

    def draw(self, view: Any, context: Any) -> None:
        if self.rectangle is None:
            return
        x, y, width, height = self.rectangle
        left, bottom, right, top = x - 0.5, y - 0.5, x + width - 0.5, y + height - 0.5  # the pixels' outer edges
        corners = _place(view, [(left, bottom), (right, bottom), (right, top), (left, top)])
        context.draw_polygon(corners, line=context.get_line(SHADOW, alpha=0.6, linewidth=3.5 * view.ratio))
        context.draw_polygon(corners, line=context.get_line(COLOUR, linewidth=1.5 * view.ratio))


def _span(one: float, other: float, size: int) -> tuple[int, int]:
    """Return the first and last whole pixel between two positions, inside ``0..size-1``."""
    first, last = np.clip([round(min(one, other)), round(max(one, other))], 0, size - 1).tolist()
    return first, last


class PickButton(QtCore.QObject):
    """A form's button that starts and ends its picker; when the picking ends, the form comes back to the front."""

    def __init__(self, button: QtWidgets.QAbstractButton, picker: Picker, form: BaseForm) -> None:
        super().__init__(button)
        self.button, self.picker, self.form = button, picker, form
        self._picking = False
        button.toggled.connect(self.pick)
        picker.image_changed.connect(self._image_changed)
        form.closed.connect(self._form_closed)

    def pick(self, on: bool = True) -> None:
        """Start picking on the viewer used last (without one, on the files chosen in the tree), or stop."""
        if not on:
            self.picker.finish()
            return
        main = self.form.main
        viewer, chosen = main.last_viewer(), main.files.targets()
        if viewer is None and chosen is not None:
            group, paths, whole = chosen
            viewer = main.display(paths, main.files.name(group) if whole else paths[0].name)
        if viewer is None or viewer.frame is None:
            main.show_message(f"{self.form.title}: open an image, or select files, to pick on", error=True)
            self._image_changed()
            return
        self.picker.start(viewer)
        main.activate(viewer)
        viewer.canvas.get_widget().setFocus()

    def _image_changed(self) -> None:
        """Picking started or ended, or moved to another image."""
        picking = self.picker.viewer is not None
        self.button.blockSignals(True)
        self.button.setChecked(picking)
        self.button.blockSignals(False)
        if self._picking and not picking:
            self.form.main.activate(self.form)
        self._picking = picking

    def _form_closed(self) -> None:
        self._picking = False  # nothing to go back to
        self.picker.finish()


def sky_columns(wcs: WCS | None, points: Sequence[Point]) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Return RA and Dec (ICRS) of ``points`` in degrees, NaN where there are none."""
    if wcs is None or not points:
        empty = np.full(len(points), np.nan)
        return empty, empty.copy()
    sky = to_sky(wcs, *np.asarray(points, dtype=np.float64).T)
    return np.atleast_1d(sky.ra.deg), np.atleast_1d(sky.dec.deg)
