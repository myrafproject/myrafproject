"""Picking in a viewer: what the viewer does while a form picks positions on its image.

A bar says who picks and what is picked, the region group has the picker's buttons, and the
left button is the picker's; dragging away from the marks still pans. What is picked, and how,
is the :class:`~myrafgui.picking.Picker`'s.
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING

from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import style
from myrafgui.canvas import CanvasView
from myrafgui.picking import REACH, Overlay, Picker

if TYPE_CHECKING:
    from myrafgui.viewer import Viewer

DRAG = 3  # how far the mouse moves before a mark or an edge follows it, in Qt's units
REGION_GROUP = 4  # the picker's buttons' place in Viewer.groups


class PickerHost(QtCore.QObject):
    """Lets one picker at a time pick in ``viewer``."""

    def __init__(self, viewer: Viewer) -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self.picker: Picker | None = None  # what a form picks here, if any
        self._overlays: list[tuple[CanvasView, Overlay]] = []
        self._down: QtCore.QPointF | None = None  # where the left button went down, while picking
        self._taken = self._dragging = False  # the press is the picker's; it has moved
        self._group_before = 0  # the button group shown before picking
        style.set_role(viewer.ui.pickBar, "banner")
        viewer.ui.pickBar.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground)
        self._show()

    def use(self, picker: Picker | None) -> None:
        """Let ``picker`` pick here, in place of the one before; ``None`` ends the picking (:meth:`Picker.start`)."""
        old, viewer = self.picker, self.viewer
        if old is picker:
            return
        if old is not None:
            for view, overlay in self._overlays:
                view.get_canvas().delete_object(overlay)
            self._overlays.clear()
            for action in old.actions():
                viewer.removeAction(action)
            viewer.ui.pickDone.removeAction(old.finish_action)  # with two, the button would show a menu
            old.changed.disconnect(self._changed)
            old.selection_changed.disconnect(self._changed)
            old.image_changed.disconnect(self._say)
        self.picker = picker
        self._down = None
        if picker is not None:
            viewer.player.stop()
            viewer.addActions(picker.actions())
            for view in viewer.canvases:
                overlay = Overlay(picker.draw)
                view.get_canvas().add(overlay)
                self._overlays.append((view, overlay))
            picker.changed.connect(self._changed)
            picker.selection_changed.connect(self._changed)
            picker.image_changed.connect(self._say)
        self._show()
        viewer.room.changed()
        if old is not None:
            old.bind(None)
        if picker is not None:
            picker.bind(viewer)

    def _show(self) -> None:
        """Show the bar and the picker's buttons, or hide them."""
        ui, picker = self.viewer.ui, self.picker
        for row in (ui.regionButtons, ui.moreRegionButtons):
            while (item := row.takeAt(0)) is not None:
                if (button := item.widget()) is not None:
                    button.hide()
                    button.deleteLater()
        ui.pickBar.setVisible(picker is not None)
        ui.groupRegion.setEnabled(picker is not None)
        if picker is None:
            ui.groupRegion.setToolTip("For forms that pick on the image: press their Pick on image")
            if ui.buttons.currentIndex() == REGION_GROUP:
                self.viewer.show_group(self._group_before)
            return
        ui.groupRegion.setToolTip("Show the buttons for picking")
        for action in picker.actions():
            if action is not picker.finish_action:  # it is in the bar
                made = QtWidgets.QToolButton()
                made.setDefaultAction(action)
                ui.regionButtons.addWidget(made)
        ui.pickDone.setDefaultAction(picker.finish_action)
        if ui.buttons.currentIndex() != REGION_GROUP:
            self._group_before = ui.buttons.currentIndex()
        self.viewer.show_group(REGION_GROUP)
        self._changed()

    def _changed(self) -> None:
        """Draw what is picked again, and say what it is in the bar."""
        for view, _ in self._overlays:
            view.redraw(whence=3)
        self._say()

    def _say(self) -> None:
        """Say in the bar what is picked; how much of it is outside depends on the image shown."""
        if self.picker is None:
            return
        text = f"{self.picker.title} · {self.picker.summary()} · {self.picker.message or self.picker.hint}"
        self.viewer.ui.pickLabel.setText(text)
        self.viewer.ui.pickLabel.setToolTip(text)

    def take(self, view: CanvasView, event: QtCore.QEvent) -> bool:
        """Give the left button to the picker; return whether it took the event (else the image pans)."""
        types = QtCore.QEvent.Type
        kind, left = event.type(), QtCore.Qt.MouseButton.LeftButton
        if kind not in (types.MouseButtonPress, types.MouseButtonDblClick, types.MouseMove, types.MouseButtonRelease):
            return False
        mouse = typing.cast(QtGui.QMouseEvent, event)
        if not (mouse.buttons() & left if kind == types.MouseMove else mouse.button() == left):
            return False
        position, picker = mouse.position(), self.picker
        if kind == types.MouseButtonRelease:
            start, self._down = self._down, None
            taken, self._taken = self._taken, False
        else:
            start, taken = self._down, self._taken
        if picker is None:  # it may have ended while the button was down
            return taken
        x, y = view.position_at(position)
        reach = REACH * view.ratio / view.get_scale()
        if kind == types.MouseButtonPress:
            self._down, self._dragging = position, False
            self._taken = picker.press(x, y, reach)
            return self._taken
        if kind == types.MouseButtonDblClick:  # comes in place of the second press
            self._taken = True
            picker.double_click(x, y, reach)
            return True
        if start is None:
            return taken
        far = (position - start).manhattanLength() >= (
            DRAG if taken and picker.holding else QtWidgets.QApplication.startDragDistance())
        self._dragging = self._dragging or far
        if kind == types.MouseMove:
            if taken and self._dragging:
                picker.drag(x, y)
        elif not self._dragging:
            picker.click(x, y, reach)
        elif taken:
            picker.drop()
        return taken
