"""The mouse on the images of a viewer.

- The wheel zooms at the cursor (also with Ctrl), and with Shift it rotates; left or
  wheel-press drag pans; right drag sets the contrast. On a touchpad, two fingers pan and
  a pinch zooms. These change only the view.
- A right click without dragging opens the viewer's menu.
- The info lines and the magnifier follow the mouse.
- While a form picks, the left button is the picker's (:mod:`myrafgui.hosting`).

ginga does the drags, and :class:`Mouse` the rest.
"""

from __future__ import annotations

import math
import typing
from typing import TYPE_CHECKING, Any

from ginga.qtw.QtHelp import get_scroll_event_source
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui.canvas import CanvasView

if TYPE_CHECKING:
    from myrafgui.viewer import Viewer

NOTCH = math.sqrt(2)  # how much a notch of the wheel zooms: two are a click on "in"
TURN = 5  # how much a notch of the wheel rotates with Shift, in degrees


class Mouse(QtCore.QObject):
    """What the mouse does on the images of ``viewer``."""

    def __init__(self, viewer: Viewer) -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self._on: tuple[CanvasView, QtCore.QPointF] | None = None  # the view the mouse is on, and where in it
        self._pressed: QtCore.QPointF | None = None  # where the right button went down
        self._turned = 0.0  # notches of the wheel with Shift that are not a whole one yet

    def watch(self, view: CanvasView) -> None:
        """Act on the mouse in ``view`` from now on."""
        bindings = view.get_bindings()
        bindings.enable(pan=True, cmap=True)  # all start off; these are for the drags that pan and set the contrast
        bindings.settings.set(
            ms_pan=["left", "middle"], ms_cursor=[], ms_panset=[], ms_draw=["draw+left"],
            ms_contrast=["right"], ms_contrast_restore=[], ms_rotate=[], ms_rotate_reset=[],
            sc_zoom=[], sc_zoom_origin=[], sc_pan=[], pa_pan=[], pi_zoom=[], pi_zoom_origin=[])  # the wheel: _wheel
        bindmap = view.get_bindmap()
        bindings.setup_settings_events(view, bindmap)
        bindmap.map_event(None, (), "pi_pinch", "myraf_zoom")
        view.set_callback("myraf_zoom-pinch", self._pinch)
        view.add_callback("redraw", self._follow)
        view.get_widget().installEventFilter(self)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802 (Qt's name)
        """The wheel zooms; the lines follow the mouse; a right click opens the menu; a picker gets the left button."""
        view = next((view for view in self.viewer.canvases if watched is view.get_widget()), None)
        if view is None:
            return super().eventFilter(watched, event)
        if event.type() == QtCore.QEvent.Type.Wheel:
            self._wheel(view, typing.cast(QtGui.QWheelEvent, event))
            return True
        self._moved(view, event)
        self._right_click(view, event)
        return self.viewer.picking.take(view, event)

    def _moved(self, view: CanvasView, event: QtCore.QEvent) -> None:
        """The mouse came to the view, moved on it or left it (from Qt: ginga drops moves while a redraw waits)."""
        if event.type() in (QtCore.QEvent.Type.Enter, QtCore.QEvent.Type.MouseMove):
            self._on = view, typing.cast(QtGui.QSinglePointEvent, event).position()
            self.viewer.point_at(*view.position_at(self._on[1]), view)
        elif event.type() == QtCore.QEvent.Type.Leave:
            self._on = None

    def _wheel(self, view: CanvasView, event: QtGui.QWheelEvent) -> None:
        """Zoom at the mouse, or with Shift rotate. Two fingers on a touchpad pan, unless Shift or Ctrl is pressed.

        The keys are those of the event: ginga knows only the ones pressed while the image has the focus.
        """
        angle, keys = event.angleDelta(), event.modifiers()
        notches = (angle.y() or angle.x()) / 120  # with Shift, macOS turns the wheel sideways
        if keys & QtCore.Qt.KeyboardModifier.ShiftModifier:
            self._turned += notches
            whole = int(self._turned)
            self._turned -= whole
            if whole:
                self.viewer.rotate(TURN * whole)
        elif keys & QtCore.Qt.KeyboardModifier.ControlModifier or get_scroll_event_source(event) == "wheel":
            self.viewer.zoom(NOTCH ** notches, view, view.position_at(event.position()))
        else:
            view.slide(event.pixelDelta())

    def _pinch(self, view: CanvasView, event: Any) -> bool:
        """Two fingers on a touchpad or a touch screen move apart or together: zoom at the mouse."""
        if event.state == "move":
            self.viewer.zoom(event.scale, view, view.get_data_xy(*view.get_last_win_xy()))
        return True

    def _follow(self, view: Any, whence: Any) -> None:
        """The view was redrawn: when it moved under the mouse, do as if the mouse had moved."""
        if self._on is None or self._on[0] is not view:
            return
        position = view.position_at(self._on[1])
        if position != self.viewer.pointer:
            self.viewer.point_at(*position, view)

    def _right_click(self, view: CanvasView, event: QtCore.QEvent) -> None:
        """Open the menu when the right button comes up where it went down (a drag sets the contrast)."""
        kinds = (QtCore.QEvent.Type.MouseButtonPress, QtCore.QEvent.Type.MouseButtonRelease)
        if event.type() not in kinds:
            return
        mouse = typing.cast(QtGui.QMouseEvent, event)
        if mouse.button() != QtCore.Qt.MouseButton.RightButton:
            return
        position = mouse.position()
        if event.type() == kinds[0]:
            self._pressed = position
            return
        pressed, self._pressed = self._pressed, None
        if pressed is None or (position - pressed).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
            return
        QtCore.QTimer.singleShot(0, lambda: self.viewer.open_menu(view, position))  # once ginga has seen the release
