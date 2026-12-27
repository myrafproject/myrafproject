"""The image viewer (ginga), laid out like DS9 (close, not exact).

From top to bottom: an info panel (the file over the whole width; under it
object, value, WCS, image position, zoom/angle and frame, with a panner and a
magnifier beside them); a row that picks a group of buttons (frame, zoom, scale,
color, region, analysis) and under it the group's buttons, in two rows for scale
and color; the image; a colour bar with the limits.

- The menu, which a right click opens: Fit, Reset view, Copy position (Ctrl+C
  copies the cursor's, or a text selected in the info panel), Save picture
  (Ctrl+S; :mod:`myrafgui.picture`).
- Keys: those of the viewer's shortcuts, named in the tooltips. ginga's own
  are off (:mod:`myrafgui.canvas`).
- Info: 0-based ``x``, ``y``, the pixel value, and α/δ (ICRS, whatever the
  axes and the equinox of the WCS) where the image has them.
- The images are drawn in the pixels of the screen, and the zoom counts these
  (:mod:`myrafgui.canvas`). At 1:1, a pixel of the image takes one of them.
- A new viewer starts with the scale, the kind of limits and the colours that
  were chosen last in any viewer.
- Several files make frames: play/pause, step, slider, fps and loop. Every
  frame uses the same limits (taken when they are set) unless "Per-frame
  limits" is ticked.

Parts of its work have modules of their own, each with a class that knows the
viewer:

- :mod:`myrafgui.mouse`: the wheel, the touchpad and the right button.
- :mod:`myrafgui.playing`: Play and Blink. The frames themselves are read and
  kept by :mod:`myrafgui.frames`.
- :mod:`myrafgui.panels`: the panner and the magnifier.
- :mod:`myrafgui.hosting`: what changes while a form picks positions.
- :mod:`myrafgui.room`: a small viewer shows fewer of its parts, so that its
  image stays large.

:class:`myrafgui.compare.CompareViewer` shows two files side by side.
"""

from __future__ import annotations

import contextlib
import logging
import math
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from ginga import ColorDist, cmap
from ginga.AutoCuts import get_autocuts
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import picture, style
from myrafgui.canvas import (
    SEEN, CanvasView, ColourBar, Image, SquareBox, format_number, ginga_image, quiet_logger,
)
from myrafgui.frames import Frame, FrameCache, format_sky, pixel_value, sky_position, unreadable
from myrafgui.hosting import PickerHost
from myrafgui.marks import Layers
from myrafgui.mouse import Mouse
from myrafgui.panels import Panels
from myrafgui.picking import Overlay, Picker
from myrafgui.playing import Player
from myrafgui.room import LINES, SMALLEST, Room
from myrafgui.ui.ui_viewer import Ui_Viewer
from myraflib.config import config
from myraflib.files import file_stem

logger = logging.getLogger(__name__)

READ_AHEAD = 3  # frames read ahead while playing or stepping
COLOR_BUTTONS = {"grey": "gray", "a": "ds9_a", "b": "ds9_b", "bb": "ds9_bb", "he": "ds9_he", "i8": "ds9_i8",
                 "cool": "ds9_cool", "heat": "heat", "hsv": "hsv", "rainbow": "rainbow", "viridis": "viridis"}
COLOURS = "gui.viewer"  # the settings a new viewer starts with

LIMITS: dict[str, tuple[str, dict[str, Any]]] = {
    "zscale": ("zscale", {}),
    "minmax": ("minmax", {}),
    "99.5%": ("histogram", {"pct": 0.995}),
    "99%": ("histogram", {"pct": 0.99}),
    "95%": ("histogram", {"pct": 0.95}),
}


def find_limits(name: str, data: npt.NDArray[Any]) -> tuple[float, float]:
    """Return the display limits (low, high) that ``name`` of :data:`LIMITS` finds in the finite pixels of an image."""
    method, params = LIMITS[name]
    if 1 in data.shape:  # ginga leaves the last row and column out of what it looks at
        data = np.pad(data, ((0, 1), (0, 1)), mode="edge")
    low, high = get_autocuts(method)(quiet_logger(), **params).calc_cut_levels_data(data)
    return float(low), float(high)


class Viewer(QtWidgets.QWidget):
    """An image window: one file, or several as frames to step through and play."""

    frame_changed = QtCore.Signal(int)
    cursor_moved = QtCore.Signal(str, str)  # the 0-based position and the pixel value, as shown
    value_changed = QtCore.Signal(str, str)  # the same, when another image comes and the mouse has not moved
    chosen = QtCore.Signal(str, object)  # a setting and its value: the user chose a scale, limits or colours
    save_requested = QtCore.Signal()  # as a picture
    lines = LINES  # those at the top

    def __init__(self, paths: Sequence[str | Path], parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.ui = Ui_Viewer()
        self.ui.setupUi(self)
        self.room = Room(self)  # shows what there is room for
        self.paths: list[Path] = []
        self.index = 0
        self.frame: Frame | None = None
        self.problem = ""  # why there is none: its file cannot be read
        self.image: Image | None = None
        self.cache = FrameCache()
        self.player = Player(self)
        self.picking = PickerHost(self)
        self.mouse = Mouse(self)
        self.limits = "zscale"  # how the display limits are found: one of LIMITS
        self.auto_fit = True  # fit the image until the user zooms
        self._fitting = False
        self.pointer: tuple[float, float] | None = None  # where the mouse last was, in pixels of the image
        self.layers: Layers | None = None  # the marks of result tables
        self.canvases: list[CanvasView] = []
        self.canvas, square = self._make_canvas()
        self.pointed = self.canvas  # the view the mouse was last on
        self.ui.canvasHostLayout.addWidget(square)
        self.panels = Panels(self)
        self.canvas.add_callback("redraw", self._redrawn)
        self.canvas.add_callback("rescaled", self._rescaled)
        self.canvas.get_settings().get_setting("scale").add_callback("set", self._scale_set)
        self.colorbar = self._make_colorbar()
        self.retheme()
        self.groups = [self.ui.groupFrame, self.ui.groupZoom, self.ui.groupScale, self.ui.groupColor,
                       self.ui.groupRegion, self.ui.groupAnalysis, self.ui.groupCompare]
        self.scale_buttons = self._buttons(self.ui.scaleButtons, ColorDist.get_dist_names(),
                                           lambda name: self.choose("scale", name), "Scale: {}")
        self.limit_buttons = self._buttons(self.ui.limitButtons, list(LIMITS),
                                           lambda name: self.choose("limits", name), "Limits: {}")
        self.color_buttons = self._buttons(self.ui.colorButtons, list(COLOR_BUTTONS),
                                           lambda name: self.choose("color_map", COLOR_BUTTONS[name]),
                                           "Colour map: {}")
        self._fill_controls()
        self._style()
        self._connect()
        self._load_colours()
        self.set_frames(paths)

    # ----- building ---------------------------------------------------------

    def _make_canvas(self) -> tuple[CanvasView, SquareBox]:
        """An image view with the viewer's mouse actions, in a square box; it joins ``canvases``."""
        view = CanvasView(logger=quiet_logger())
        view.enable_autozoom("off")  # fitted by _fit (ginga's "once" runs before the window has a size)
        view.enable_autocenter("off")  # ginga would centre every new frame, losing the user's view
        view.enable_autocuts("off")  # found by find_limits
        view.set_bg(0.1, 0.1, 0.1)
        widget = view.get_widget()
        widget.setMinimumSize(SMALLEST, SMALLEST)
        self.canvases.append(view)
        self.mouse.watch(view)
        square = SquareBox(widget)
        square.resized.connect(self._square_resized)
        return view, square

    def _make_colorbar(self) -> CanvasView:
        view = CanvasView(logger=quiet_logger())
        view.get_bindmap().clear_event_map()
        self.canvas.copy_attributes(view, ["cutlevels", "rgbmap"], share=True)
        view.equalised_by = self.canvases  # the list itself: Compare adds B to it, for when A cannot be read
        self.bar = ColourBar()
        view.get_canvas().add(self.bar)
        self.ui.colorbarHostLayout.addWidget(view.get_widget())
        return view

    def retheme(self) -> None:
        """Draw the colour bar in the colours of the theme in use (the rest follows a theme by itself).

        Another theme may give the buttons another size.
        """
        theme = style.colours()
        background = QtGui.QColor(theme.window)
        self.bar.color, self.bar.bgcolor = theme.text, theme.window
        self.colorbar.set_bg(background.redF(), background.greenF(), background.blueF())
        self.colorbar.redraw()
        self.room.changed()

    def _buttons(self, layout: QtWidgets.QHBoxLayout, names: Sequence[str], slot: Any,
                 tip: str) -> dict[str, QtWidgets.QToolButton]:
        """Checkable buttons, one checked at a time, that call ``slot(name)`` when clicked."""
        group = QtWidgets.QButtonGroup(self)
        buttons = {}
        for name in names:
            button = QtWidgets.QToolButton()
            button.setText(name)
            button.setToolTip(tip.format(name))
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, name=name: slot(name))
            group.addButton(button)
            layout.addWidget(button)
            buttons[name] = button
        return buttons

    def _fill_controls(self) -> None:
        ui = self.ui
        names = cmap.get_names()
        ui.colorMap.addItems(["gray", *[name for name in names if name != "gray"]])
        group = QtWidgets.QButtonGroup(self)
        for button in self.groups:
            group.addButton(button)

    def _load_colours(self) -> None:
        """Start with the scale, the limits and the colours chosen last, or with the default of one not known."""
        def stored(name: str, known: Collection[str]) -> str:
            value: str = config.get(f"{COLOURS}.{name}")
            if value in known:
                return value
            logger.warning("setting %s.%s not used: %r is not known", COLOURS, name, value)
            return str(config.default(f"{COLOURS}.{name}"))

        self.set_scale(stored("scale", self.scale_buttons))
        self.set_color_map(stored("color_map", cmap.get_names()))
        self.ui.invert.setChecked(config.get(f"{COLOURS}.invert"))
        self.limits = stored("limits", LIMITS)  # found when there is an image
        self.limit_buttons[self.limits].setChecked(True)

    def _style(self) -> None:
        """Mark widgets for the flat themes: joined button rows, group tabs, quiet labels, monospace values."""
        ui = self.ui
        for button in self.groups:
            style.set_role(button, "switcher")
        self._show_groups(compare=False)
        style.link([ui.first, ui.previous, ui.next, ui.last], ui.frameNav)
        style.link([ui.fit, ui.oneToOne, ui.zoomIn, ui.zoomOut], ui.zoomNav)
        style.link([ui.rotate90, ui.flipX, ui.flipY], ui.turnNav)
        style.link(list(self.scale_buttons.values()), ui.scaleButtons)
        style.link(list(self.limit_buttons.values()), ui.limitButtons)
        style.link(list(self.color_buttons.values()), ui.colorButtons)
        for name in ("file", "object", "value", "wcs", "image", "view", "frame"):
            label = getattr(ui, f"{name}ValueLabel")
            label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
            style.set_role(label, "dim")
            style.set_role(getattr(ui, f"{name}Value"), "value")
        style.set_role(ui.analysisNote, "dim")
        for name in ("frame", "zoom", "scale", "color", "region", "analysis", "compare"):
            # every group gets the height of two rows, so choosing one never moves the image; a single row is the upper
            getattr(ui, f"{name}PageLayout").setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        ui.groupAnalysis.setEnabled(False)  # nothing there yet
        ui.groupAnalysis.setToolTip("Not available yet")

    def _show_groups(self, compare: bool) -> None:
        """Show the frame group, or the compare group in its place."""
        first, hidden = (self.ui.groupCompare, self.ui.groupFrame) if compare else (
            self.ui.groupFrame, self.ui.groupCompare)
        hidden.hide()
        first.show()
        style.link([first, *(group for group in self.groups if group not in (first, hidden))], self.ui.groupLayout)

    def _connect(self) -> None:
        ui = self.ui
        for index, button in enumerate(self.groups):
            button.clicked.connect(lambda checked=False, index=index: self.show_group(index))
        ui.colorMap.textActivated.connect(lambda name: self.choose("color_map", name))
        ui.invert.toggled.connect(self._apply_invert)
        ui.invert.clicked.connect(lambda on: self.chosen.emit(f"{COLOURS}.invert", on))
        ui.perFrame.toggled.connect(self._per_frame)
        ui.fit.clicked.connect(self.fit)
        ui.oneToOne.clicked.connect(lambda: self.canvas.scale_to(1.0, 1.0))
        ui.zoomIn.clicked.connect(lambda: self.zoom(2.0))
        ui.zoomOut.clicked.connect(lambda: self.zoom(0.5))
        ui.rotate90.clicked.connect(lambda: self.rotate(-90))
        ui.flipX.toggled.connect(self._flip)
        ui.flipY.toggled.connect(self._flip)
        ui.reset.clicked.connect(self.reset_view)
        ui.first.clicked.connect(lambda: self.show_frame(0))
        ui.previous.clicked.connect(lambda: self.step(-1))
        ui.next.clicked.connect(lambda: self.step(1))
        ui.last.clicked.connect(lambda: self.show_frame(len(self.paths) - 1))
        ui.frame.valueChanged.connect(self.show_frame)
        shortcuts = {"Home": self.fit, "Left": lambda: self.step(-1), "Right": lambda: self.step(1),
                     "Space": self.ui.play.toggle, "B": self.ui.blink.toggle,
                     "+": self.ui.zoomIn.click, "=": self.ui.zoomIn.click, "-": self.ui.zoomOut.click,
                     "Ctrl+C": self._copy, "Ctrl+S": self.save_requested.emit, "Ctrl+Left": lambda: self.show_frame(0),
                     "Ctrl+Right": lambda: self.show_frame(len(self.paths) - 1)}
        for key, slot in shortcuts.items():
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(key), self)
            shortcut.setContext(QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(slot)

    def show_group(self, index: int) -> None:
        """Show the buttons of group ``index``: frame, zoom, scale, color, region, analysis, compare."""
        self.groups[index].setChecked(True)
        self.ui.buttons.setCurrentIndex(index)

    # ----- frames -----------------------------------------------------------

    def set_frames(self, paths: Sequence[str | Path], index: int = 0) -> None:
        """Show ``paths`` (one file, or several as frames), starting at ``index``."""
        self.player.stop()
        self.paths = [Path(path) for path in paths]
        if not self.paths:
            raise ValueError("nothing to display")
        several = len(self.paths) > 1
        self.ui.groupFrame.setEnabled(several)
        self.ui.frameValueLabel.setVisible(several)
        self.ui.frameValue.setVisible(several)
        self.show_group(0 if several else 2)
        self.room.changed()
        self.ui.frame.blockSignals(True)
        self.ui.frame.setRange(0, len(self.paths) - 1)
        self.ui.frame.blockSignals(False)
        self.index = -1
        self._levels_set = False
        self.show_frame(index)
        if self.image is not None and not self.auto_fit:
            self.canvas.center_image()  # other files: the place the user looked at means nothing there

    def show_frame(self, index: int) -> None:
        """Show frame ``index`` (0-based), keeping the view, colours and (unless per-frame) the limits.

        The view is empty when the image cannot be read.
        """
        index = max(0, min(index, len(self.paths) - 1))
        if index == self.index and self.frame is not None:
            return
        path = self.paths[index]
        self.index = index
        self.ui.frame.blockSignals(True)
        self.ui.frame.setValue(index)
        self.ui.frame.blockSignals(False)
        self.ui.frameLabel.setText(f"{index + 1} / {len(self.paths)}")
        self.ui.frameValue.setText(f"{index + 1}/{len(self.paths)}")
        try:
            frame = self.cache.get(path)
        except Exception as exc:
            self.problem = unreadable(path, exc)
            logger.warning("cannot display %s: %s", path, self.problem)
            self.ui.fileValue.setText(f"{path.name}: {self.problem}")
            self.ui.fileValue.setToolTip(f"{path}\n{self.problem}")
            self.canvas.get_widget().setToolTip(self.ui.fileValue.toolTip())  # a small viewer has no File line
            self._show_nothing()
            return
        self.frame, self.problem = frame, ""
        self.image = ginga_image(frame.data)
        with self._drawn_once():
            self.canvas.set_image(self.image)
            if self.auto_fit:
                self._fit()
            if self.ui.perFrame.isChecked() or not self._levels_set:
                self._auto_levels()
        if not self.player.active:
            self.panels.refresh()
        self._update_bar()
        self.ui.fileValue.setText(path.name)
        self.ui.fileValue.setToolTip(str(path))
        self.canvas.get_widget().setToolTip("")
        self.ui.objectValue.setText(frame.object)
        self.ui.objectValue.setToolTip(frame.object)
        self._update_info()
        self._show_view()
        if self.picker is not None:
            self.picker.look_at(frame)
        self.cache.read_ahead([self.paths[(index + ahead) % len(self.paths)] for ahead in range(1, READ_AHEAD + 1)])
        self.frame_changed.emit(index)

    def _show_nothing(self) -> None:
        """Empty the view, so that the image before is not taken for the one that cannot be read."""
        self.frame = self.image = None
        self.canvas.clear()
        if not self.player.active:
            self.panels.refresh()
        self._update_bar()
        self.ui.objectValue.clear()
        self.ui.objectValue.setToolTip("")
        self._update_info()

    def reload(self, paths: Sequence[str | Path]) -> None:
        """Read the frames among ``paths`` again (their files changed), taking new limits when the shown one did."""
        changed = [Path(path) for path in paths]
        self.cache.forget(changed)
        if self.paths[self.index] in changed:
            self.frame = None
            self._levels_set = False
            self.show_frame(self.index)

    def step(self, delta: int) -> None:
        """Show the frame ``delta`` away, wrapping around when Loop is ticked."""
        target = self.index + delta
        if self.ui.loop.isChecked():
            target %= len(self.paths)
        self.show_frame(target)

    # ----- colours, scale and limits ---------------------------------------

    def choose(self, what: str, name: str) -> None:
        """Use a ``scale``, ``limits`` or a ``color_map`` that the user chose, also in the viewers opened later."""
        {"scale": self.set_scale, "limits": self.set_limits, "color_map": self.set_color_map}[what](name)
        self.chosen.emit(f"{COLOURS}.{what}", name)

    def set_color_map(self, name: str) -> None:
        """Use the colour map ``name`` (any of ginga's; the buttons hold the DS9-like ones)."""
        self.canvas.set_color_map(name)
        group = self.color_buttons["grey"].group()
        group.setExclusive(False)  # a map without a button: none is pressed
        for label, button in self.color_buttons.items():
            button.setChecked(COLOR_BUTTONS[label] == name)
        group.setExclusive(True)
        self.ui.colorMap.setCurrentText(name)

    def _apply_invert(self, inverted: bool) -> None:
        self.canvas.get_settings().set(color_map_invert=inverted)

    def set_scale(self, name: str) -> None:
        """Use the scale (colour distribution) ``name``: linear, log, sqrt, asinh, histeq..."""
        self.canvas.set_color_algorithm(name)
        self.scale_buttons[name].setChecked(True)

    def set_limits(self, name: str) -> None:
        """Set the display limits by ``name`` (zscale, minmax, 99.5%, ...) from the frame shown."""
        self.limits = name
        self._auto_levels()
        self.limit_buttons[name].setChecked(True)

    def _auto_levels(self) -> None:
        """Take the limits from the image shown; in an empty view, the next image gives them."""
        self._levels_set = self.image is not None
        if self._levels_set:
            self._take_limits(self.canvas)

    def _take_limits(self, view: CanvasView) -> None:
        """Give ``view`` the limits found in its image."""
        view.cut_levels(*find_limits(self.limits, view.get_image().pixels))

    def _per_frame(self, on: bool) -> None:
        if on:
            self._auto_levels()

    def levels(self) -> tuple[float, float]:
        """Return the display limits in use (low, high)."""
        low, high = self.canvas.get_cut_levels()
        return float(low), float(high)

    def _update_bar(self) -> None:
        """Another image is shown, or none: the colour bar has no numbers then, and other ones in the scale histeq."""
        empty = self._extent() is None
        if empty != self.bar.empty or self.scale_buttons["histeq"].isChecked():
            self.bar.empty = empty
            self.colorbar.redraw(whence=3)

    # ----- size ---------------------------------------------------------------

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802 (Qt's name)
        super().resizeEvent(event)
        self.room.arrange()

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802 (Qt's name)
        super().showEvent(event)
        self.room.arrange()

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802 (Qt's name)
        return self.room.whole()

    def minimumSizeHint(self) -> QtCore.QSize:  # noqa: N802 (Qt's name)
        return self.room.smallest()

    # ----- the menu -----------------------------------------------------------

    def open_menu(self, view: CanvasView, position: QtCore.QPointF) -> None:
        """Open the image's menu at ``position`` of the view's widget; Copy position copies that place."""
        x, y = view.position_at(position)
        place = view.get_widget().mapToGlobal(position).toPoint()
        menu = QtWidgets.QMenu(self)
        if self.picker is not None:
            menu.addActions(self.picker.menu(x, y))
            self.show_menu(menu, place)
            return
        for text, keys, slot in (("Fit", "Home", self.fit), ("Reset view", "", self.reset_view),
                                 ("Copy position", "Ctrl+C", lambda: self.copy_position(x, y, view)),
                                 ("Save picture…", "Ctrl+S", self.save_requested.emit)):
            action = menu.addAction(text)
            action.setShortcut(QtGui.QKeySequence(keys))  # shown only: the key itself is the viewer's
            action.triggered.connect(lambda checked=False, slot=slot: slot())
        self.show_menu(menu, place)

    def show_menu(self, menu: QtWidgets.QMenu, position: QtCore.QPoint) -> None:
        """Open a context menu and wait for the choice (tests replace this)."""
        menu.exec(position)

    # ----- marks of result tables ---------------------------------------------

    def show_layers(self, layers: Layers) -> None:
        """Draw the marks of result tables on the images from now on, under what is picked."""
        self.layers = layers
        for view in self.canvases:
            view.get_canvas().add(Overlay(self._draw_layers))
        layers.changed.connect(self._redraw_layers)

    def _draw_layers(self, view: CanvasView, context: Any) -> None:
        frame = self.frame_on(view)
        if frame is not None and self.layers is not None:
            self.layers.draw(frame.path, view, context)

    def _redraw_layers(self) -> None:
        for view in self.canvases:
            view.redraw(whence=3)

    def frame_on(self, view: CanvasView) -> Frame | None:
        """Return the frame ``view`` shows."""
        return self.frame

    def look_at(self, path: Path, x: float, y: float) -> None:
        """Show the frame of ``path`` with ``(x, y)`` in the middle; a view that shows the whole image stays."""
        self.player.stop()
        self.show_frame(self.paths.index(path))
        if not self.auto_fit:
            self.canvas.set_pan(x, y)

    # ----- picking ----------------------------------------------------------

    @property
    def picker(self) -> Picker | None:
        """What a form picks here, if any."""
        return self.picking.picker

    # ----- view -------------------------------------------------------------

    def zoom(self, factor: float, view: CanvasView | None = None, at: tuple[float, float] | None = None) -> None:
        """Zoom by ``factor``, as far as something of the image is left to see.

        The position ``at`` of the image stays where it is in ``view``, or else what is in the middle.
        """
        extent = self._extent()
        if extent is None:
            return
        view = view or self.canvas
        now, window = view.get_scale(), view.get_window_size()
        fitted = min(side / count for side, count in zip(window, extent, strict=True))
        scale = min(max(now * factor, min(1, fitted / 10)), max(fitted, min(window) / SEEN))
        if not math.isclose(scale, now, rel_tol=1e-6):
            with self._drawn_once():
                view.zoom_at(scale, *(view.get_pan() if at is None else at))

    @contextlib.contextmanager
    def _drawn_once(self) -> Iterator[None]:
        """Draw the images only when all is set. On the way, those of Compare would jump to another place."""
        with contextlib.ExitStack() as later:
            for view in self.canvases:
                later.enter_context(view.suppress_redraw)
            yield

    def rotate(self, degrees: float) -> None:
        """Turn the view by ``degrees`` counter-clockwise, as the Rotate form turns images."""
        with self._drawn_once(), self.panels.panner.suppress_redraw:
            self.canvas.rotate((self.canvas.get_rotation() + degrees) % 360)
            if self.auto_fit:
                self._fit()
            self.panels.fit()
            self._show_view()

    def _flip(self) -> None:
        """Flip the view as the two buttons say, which stay pressed meanwhile."""
        self.canvas.transform(self.ui.flipX.isChecked(), self.ui.flipY.isChecked(), False)

    def fit(self) -> None:
        """Fit the whole image in the view, and keep fitting it when the window resizes (until the user zooms)."""
        self.auto_fit = True
        self._fit()

    def _fit(self) -> None:
        extent = self._extent()
        if extent is None:
            return
        self._fitting = True
        try:
            with self._drawn_once():
                self.canvas.set_limits(((-0.5, -0.5), (extent[0] - 0.5, extent[1] - 0.5)))
                self.canvas.zoom_fit()
        finally:
            self._fitting = False

    def _extent(self) -> tuple[int, int] | None:
        """Return the columns and rows that *fit* shows, or ``None`` when there is no image."""
        return self._sides(self.frame)

    @staticmethod
    def _sides(*frames: Frame | None) -> tuple[int, int] | None:
        """Return the columns and rows that hold every one of ``frames`` (laid on each other at pixel (0, 0))."""
        shapes = [frame.data.shape[-2:] for frame in frames if frame is not None]
        return (max(columns for _, columns in shapes), max(rows for rows, _ in shapes)) if shapes else None

    def _scale_set(self, setting: Any, value: Any) -> None:
        """A zoom not made by fitting (wheel, buttons) stops the automatic fit."""
        if not self._fitting:
            self.auto_fit = False

    def _square_resized(self) -> None:
        if self.auto_fit:
            QtCore.QTimer.singleShot(0, self._fit)

    def _rescaled(self, view: CanvasView, factor: float) -> None:
        """The window is on a screen with another scale now: go on showing the same part of the image."""
        if self.auto_fit:
            QtCore.QTimer.singleShot(0, self._fit)  # once every view has its new size
        else:
            scale = self.canvas.get_scale() * factor
            self.canvas.scale_to(scale, scale)

    def reset_view(self) -> None:
        """Undo rotation, flips and the contrast drag, and fit the image to the window."""
        with self._drawn_once():
            self.canvas.get_settings().set(contrast=0.5, brightness=0.5)
            self.ui.flipX.setChecked(False)
            self.ui.flipY.setChecked(False)
            self.rotate(-self.canvas.get_rotation())
            self.fit()

    # ----- saving what is shown ---------------------------------------------

    def picture(self) -> QtGui.QPixmap:
        """Return what the image area shows; raise ``ValueError`` when that is no image."""
        if self.frame is None:
            raise ValueError(f"{self.paths[self.index].name} {self.problem}")
        return picture.grab(self.canvas)

    def picture_name(self) -> str:
        """Return a file name for :meth:`picture`, without the extension."""
        return file_stem(self.paths[self.index])

    # ----- info -------------------------------------------------------------

    def _redrawn(self, view: Any, whence: Any) -> None:
        """The main view moved or has another image: write the View line, and show it in the panels."""
        self._show_view()
        self.panels.follow()

    def _show_view(self) -> None:
        angle = 180 - (180 - self.canvas.get_rotation()) % 360  # from -180 (not included) to 180
        flips = "".join(name for name, button in (("x", self.ui.flipX), ("y", self.ui.flipY)) if button.isChecked())
        self.ui.viewValue.setText(f"Zoom {self.canvas.get_scale():.3g}  Angle {angle:.0f}°"
                                  + (f" flip {flips}" if flips else ""))

    def info(self, x: float, y: float) -> dict[str, str]:
        """Return the info panel's ``image``, ``value`` and ``wcs`` lines for the 0-based position ``(x, y)``."""
        info = {"image": f"x {x:.1f}  y {y:.1f} (0-based)", "value": "", "wcs": ""}
        frame = self.frame_on(self.pointed)
        value = pixel_value(frame.data, x, y) if frame is not None else None
        if frame is not None and value is not None:
            info["value"] = format_number(value)
            if frame.wcs is not None:
                info["wcs"] = format_sky(frame.wcs, x, y)
        return info

    def copy_position(self, x: float | None = None, y: float | None = None, view: CanvasView | None = None) -> None:
        """Copy a position (default: the cursor's last) as ``x y``, with ``ra dec`` (ICRS) when it has them."""
        if x is None or y is None:
            if self.pointer is None:
                return
            x, y = self.pointer
        parts = [f"{x:.2f}", f"{y:.2f}"]
        frame = self.frame_on(self.pointed if view is None else view)
        if frame is not None and frame.wcs is not None:
            parts += sky_position(frame.wcs, x, y)
        QtWidgets.QApplication.clipboard().setText(" ".join(filter(None, parts)))

    def _copy(self) -> None:
        """Ctrl+C: copy the text selected in a label (which has the focus then), or else the cursor's position."""
        label = QtWidgets.QApplication.focusWidget()
        if isinstance(label, QtWidgets.QLabel) and label.hasSelectedText():
            QtWidgets.QApplication.clipboard().setText(label.selectedText())
        else:
            self.copy_position()

    def point_at(self, x: float, y: float, view: CanvasView | None = None) -> None:
        """The mouse is at ``(x, y)`` of the image in ``view`` (default: the main one): say what is there."""
        self.pointer = (x, y)
        self.pointed = view or self.canvas
        self.cursor_moved.emit(*self._show_info(x, y))
        self.panels.magnify(x, y)

    def _show_info(self, x: float, y: float) -> tuple[str, str]:
        """Write the lines about the position ``(x, y)``; return the first two, position and value."""
        info = self.info(x, y)
        self.ui.imageValue.setText(info["image"])
        self.ui.valueValue.setText(info["value"])
        self.ui.wcsValue.setText(info["wcs"])
        return info["image"], info["value"]

    def _update_info(self) -> None:
        """Another image is shown: write its value and WCS where the mouse last was."""
        if self.pointer is not None:
            self.value_changed.emit(*self._show_info(*self.pointer))

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        self.picking.use(None)
        self.player.stop()
        self.cache.close()
        super().closeEvent(event)
