"""The panels of a viewer: the panner with the whole image, and the magnifier with the place under the mouse.

Both have the colours, the limits, the rotation and the flips of the image. A box in the
panner is the part that the view shows; a press or a drag with the left button moves it.
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Any

from ginga.canvas.CanvasObject import get_canvas_types
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui.canvas import SEEN, CanvasView, quiet_logger
from myrafgui.frames import pixel_value

if TYPE_CHECKING:
    from myrafgui.viewer import Viewer

PANEL_ZOOM = 4  # the magnifier's zoom over the image's
SHARED = ["transforms", "rotation", "cutlevels", "rgbmap"]


class Panels(QtCore.QObject):
    """The panner and the magnifier of ``viewer``."""

    def __init__(self, viewer: Viewer) -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self.panner = self._make(viewer.ui.pannerHostLayout)
        self.magnifier = self._make(viewer.ui.magnifierHostLayout)
        self._box: Any = None  # in the panner
        self.panner.get_widget().installEventFilter(self)

    def _make(self, layout: QtWidgets.QLayout) -> CanvasView:
        """A small view sharing the main view's colours, limits, rotation and flips; the mouse does nothing."""
        view = CanvasView(logger=quiet_logger())
        view.enable_autozoom("off")
        view.enable_autocuts("off")
        view.set_bg(0.1, 0.1, 0.1)
        view.get_bindmap().clear_event_map()
        self.viewer.canvas.copy_attributes(view, SHARED, share=True)
        layout.addWidget(view.get_widget())
        return view

    def refresh(self) -> None:
        """Give the panner (whole image) and magnifier the image shown, or empty them."""
        for panel in (self.panner, self.magnifier):
            if self.viewer.image is None:
                panel.clear()
            else:
                panel.set_image(self.viewer.image)
        self.fit()

    def fit(self) -> None:
        """Show the whole image in the panner, and where the view is on it."""
        if self.viewer.image is not None:
            self.panner.zoom_fit()
        self.follow()

    def follow(self) -> None:
        """The main view moved or has another image: redraw the panner's box and the magnifier."""
        viewer = self.viewer
        if viewer.player.active:
            return
        canvas = self.panner.get_canvas()
        if self._box is not None:
            canvas.delete_object(self._box, redraw=viewer.image is None)
            self._box = None
        if viewer.image is None or viewer.frame is None:
            return
        points = [tuple(point) for point in viewer.canvas.get_pan_rect()]
        self._box = get_canvas_types().Polygon(points, color="lightgreen", linewidth=2 * self.panner.ratio)
        canvas.add(self._box)
        if viewer.pointer is not None and pixel_value(viewer.frame.data, *viewer.pointer) is not None:
            self.magnify(*viewer.pointer)  # ginga shows the middle of a new image there

    def magnify(self, x: float, y: float) -> None:
        """Show the place ``(x, y)`` of the image in the magnifier."""
        if self.viewer.player.active or self.viewer.image is None:
            return
        scale = min(self.viewer.canvas.get_scale() * PANEL_ZOOM, min(self.magnifier.get_window_size()) / SEEN)
        self.magnifier.scale_to(scale, scale)
        self.magnifier.set_pan(x, y)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802 (Qt's name)
        """The panner: a press or drag with the left button pans the main view there; a resize refits it."""
        if event.type() in (QtCore.QEvent.Type.Resize, QtCore.QEvent.Type.DevicePixelRatioChange):
            QtCore.QTimer.singleShot(0, self.fit)
        elif event.type() in (QtCore.QEvent.Type.MouseButtonPress, QtCore.QEvent.Type.MouseMove):
            mouse = typing.cast(QtGui.QMouseEvent, event)
            if mouse.buttons() & QtCore.Qt.MouseButton.LeftButton:
                self.viewer.canvas.set_pan(*self.panner.position_at(mouse.position()))
                return True
        return super().eventFilter(watched, event)
