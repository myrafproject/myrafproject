"""The image viewer (ginga), laid out like DS9 (close, not exact).

From top to bottom: an info panel (the file over the whole width; under it
object, value, WCS, image position, zoom/angle and frame, with a panner and a
magnifier beside them); a row that picks a group of buttons (frame, zoom, scale,
color, region, analysis) and under it the group's buttons, in two rows for scale
and color; the image; a colour bar with the limits.

- Mouse: the wheel zooms at the cursor (also with Ctrl); left or wheel-press
  drag pans; Shift+wheel rotates; right drag sets contrast. On a touchpad,
  two fingers pan and a pinch zooms. These change only the view. A right
  click without dragging opens the menu: Fit, Reset view, Copy position
  (Ctrl+C copies the cursor's, or a text selected in the info panel), Save
  picture (Ctrl+S; :mod:`myrafgui.picture`).
- Keys: those of the viewer's shortcuts, named in the tooltips. ginga's own
  are off (:mod:`myrafgui.canvas`).
- Info: 0-based ``x``, ``y``, the pixel value, and α/δ (ICRS, whatever the
  axes and the equinox of the WCS) where the image has them. Dragging in the
  panner pans.
- The images are drawn in the pixels of the screen, and the zoom counts these
  (:mod:`myrafgui.canvas`). At 1:1, a pixel of the image takes one of them.
- A new viewer starts with the scale, the kind of limits and the colours that
  were chosen last in any viewer.
- Several files make frames: play/pause, step, slider, fps and loop. Every
  frame uses the same limits (taken when they are set) unless "Per-frame
  limits" is ticked. Frames are read when first shown and the next few are
  read ahead in the background; the last few stay in memory, fewer when they
  are large (:class:`FrameCache`). While playing, the panner and magnifier
  are not redrawn. On the last frame, Play starts again from the first.
- Blink switches between the frame shown and the next one, at its own speed.
- While a form picks positions (:mod:`myrafgui.picking`), a bar says so, the
  region group has the picker's buttons, and the left button and the context
  menu are the picker's; dragging away from the marks still pans.
- A small viewer shows fewer of these parts, so that its image stays large
  (:mod:`myrafgui.room`).
- :class:`myrafgui.compare.CompareViewer` shows two files side by side.
"""

from __future__ import annotations

import contextlib
import logging
import math
import threading
import typing
from collections import OrderedDict
from collections.abc import Collection, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.io import fits
from astropy.wcs import WCS
from ginga import ColorDist, cmap
from ginga.AutoCuts import get_autocuts
from ginga.canvas.CanvasObject import get_canvas_types
from ginga.qtw.QtHelp import get_scroll_event_source
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import picture, style
from myrafgui.canvas import CanvasView, ColourBar, Image, format_number
from myrafgui.marks import Layers
from myrafgui.messages import WORDS, error_text
from myrafgui.picking import REACH, Overlay, Picker
from myrafgui.room import LINES, SMALLEST, Room
from myrafgui.ui.ui_viewer import Ui_Viewer
from myraflib import _sky, _storage, temp
from myraflib.config import config
from myraflib.errors import CubeError
from myraflib.fits import Fits
from myraflib.fitsarray import file_stem

logger = logging.getLogger(__name__)

KEEP = 12  # frames kept in memory
KEEP_PART = 4  # and at most a fourth of the memory budget (myraflib.temp), so an eighth of the memory that is free
READ_AHEAD = 3  # frames read ahead while playing or stepping

BLINK_RATE = 2  # switches per second when Blink first starts
DRAG = 3  # how far the mouse moves before a mark or an edge follows it, in Qt's units
REGION_GROUP = 4  # the picker's buttons' place in Viewer.groups

PANEL_ZOOM = 4  # the magnifier's zoom over the image's
NOTCH = math.sqrt(2)  # how much a notch of the wheel zooms: two are a click on "in"
TURN = 5  # how much a notch of the wheel rotates with Shift, in degrees
SEEN = 4  # pixels of the image that stay in the window at the highest zoom
COLOR_BUTTONS = {"grey": "gray", "a": "ds9_a", "b": "ds9_b", "bb": "ds9_bb", "he": "ds9_he", "i8": "ds9_i8",
                 "cool": "ds9_cool", "heat": "heat", "hsv": "hsv", "rainbow": "rainbow", "viridis": "viridis"}
COLOURS = "gui.viewer"  # the settings a new viewer starts with
SHARED = ["transforms", "rotation", "cutlevels", "rgbmap"]

LIMITS: dict[str, tuple[str, dict[str, Any]]] = {
    "zscale": ("zscale", {}),
    "minmax": ("minmax", {}),
    "99.5%": ("histogram", {"pct": 0.995}),
    "99%": ("histogram", {"pct": 0.99}),
    "95%": ("histogram", {"pct": 0.95}),
}


@dataclass
class Frame:
    """One image as shown: its pixels, its WCS (``None`` when it has no RA and Dec) and its OBJECT."""

    path: Path
    data: npt.NDArray[Any]
    wcs: WCS | None
    object: str = ""


def load_frame(path: Path) -> Frame:
    """Read a file's pixels, WCS and OBJECT for display."""
    image = Fits.from_path(path)
    data = np.asarray(image.data())
    header = image.pure_header()
    return Frame(path, data, celestial_wcs(header), str(header.get("OBJECT", "")).strip())


def celestial_wcs(header: fits.Header) -> WCS | None:
    """Return the header's WCS, or ``None`` when no RA and Dec come from it: no WCS, a broken one, a solar image."""
    try:
        wcs = WCS(_storage.two_axes(header), naxis=2)
        _sky.system(wcs)
    except Exception:
        return None
    return wcs


def unreadable(path: Path, exc: Exception) -> str:
    """Return that ``path`` cannot be read, and why: without the path; for a cube, with the form that reads it."""
    reason = error_text(exc).removeprefix(str(path)).lstrip(": ") or type(exc).__name__
    if isinstance(exc, CubeError):  # shorter: the line has room for some 70 letters
        reason = f"a cube: use {WORDS['FitsArray.from_cube']}"
    return reason if reason.startswith("cannot be read") else f"cannot be read ({reason})"


class FrameCache:
    """Frames by path: read on demand, or ahead on a background thread; the last ones are kept.

    These are at most ``keep`` frames, and at most ``size`` bytes with those read ahead (``None``: a part of the
    memory that is free now). But the last two and the next one are always there, whatever their size: a viewer blinks
    between two frames, and plays from one to the next.
    """

    def __init__(self, keep: int = KEEP, size: int | None = None) -> None:
        self.keep = keep
        self.size = temp.budget_bytes() // KEEP_PART if size is None else size
        self._frames: OrderedDict[Path, Frame] = OrderedDict()
        self._pending: dict[Path, Future[Frame]] = {}
        self._lock = threading.Lock()
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="myraf-frames")

    def get(self, path: Path) -> Frame:
        """Return the frame of ``path``, waiting for a read already under way, or reading it now."""
        with self._lock:
            if path in self._frames:
                self._frames.move_to_end(path)
                return self._frames[path]
            future = self._pending.pop(path, None)
        frame = future.result() if future is not None else load_frame(path)
        self._store(frame)
        return frame

    def read_ahead(self, paths: Sequence[Path]) -> None:
        """Start reading ``paths``, the frames that come next, and forget others that were read ahead and never shown.

        Of large images, only the first of them are read.
        """
        with self._lock:
            if self._frames:
                paths = paths[:max(1, self.size // self._latest_size() - 2)]
            for path in [path for path in self._pending if path not in paths]:
                self._pending.pop(path).cancel()  # when its turn has not come yet, it is not read
            for path in paths:
                if path not in self._frames and path not in self._pending:
                    self._pending[path] = self._reader.submit(load_frame, path)
            self._trim()

    def cached(self, path: Path) -> bool:
        """Return whether ``path`` is kept in memory."""
        with self._lock:
            return path in self._frames

    def _store(self, frame: Frame) -> None:
        with self._lock:
            self._frames[frame.path] = frame
            self._frames.move_to_end(frame.path)
            self._trim()

    def _latest_size(self) -> int:
        return next(reversed(self._frames.values())).data.nbytes

    def _trim(self) -> None:
        """Drop the frames that were not shown for longest, until the others are few and small enough."""
        size = sum(frame.data.nbytes for frame in self._frames.values())
        if self._frames:
            size += len(self._pending) * self._latest_size()  # those read ahead: as large as the one shown
        while len(self._frames) > self.keep or (len(self._frames) > 2 and size > self.size):
            _, frame = self._frames.popitem(last=False)
            size -= frame.data.nbytes

    def forget(self, paths: Sequence[Path]) -> None:
        """Drop ``paths``, kept or being read (their files changed)."""
        with self._lock:
            for path in paths:
                self._frames.pop(path, None)
                self._pending.pop(path, None)

    def close(self) -> None:
        """Stop reading ahead and forget every frame."""
        self._reader.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            self._frames.clear()
            self._pending.clear()


def sky_position(wcs: WCS, x: float, y: float) -> tuple[str, str]:
    """Return RA and Dec (ICRS) of the 0-based pixel ``(x, y)`` as ``hh:mm:ss.ss`` and ``±dd:mm:ss.s``.

    Both are empty where the projection has no sky (the corners of an all-sky map).
    """
    sky = _sky.ra_dec(wcs, x, y)
    if sky is None:
        return "", ""
    return (sky.ra.to_string(unit=u.hourangle, sep=":", precision=2, pad=True),
            sky.dec.to_string(unit=u.deg, sep=":", precision=1, pad=True, alwayssign=True))


def format_sky(wcs: WCS, x: float, y: float) -> str:
    """Return ``α hh:mm:ss.ss  δ ±dd:mm:ss.s`` for the 0-based pixel ``(x, y)``, or ``""`` where there is no sky."""
    ra, dec = sky_position(wcs, x, y)
    return f"α {ra}  δ {dec}" if ra else ""


def pixel_value(data: npt.NDArray[Any] | None, x: float, y: float) -> float | None:
    """Return the value of the pixel nearest to the 0-based ``(x, y)``, or ``None`` outside the image."""
    if data is None:
        return None
    column, row = int(round(x)), int(round(y))
    height, width = data.shape[-2:]
    return float(data[row, column]) if 0 <= column < width and 0 <= row < height else None


def find_limits(name: str, data: npt.NDArray[Any]) -> tuple[float, float]:
    """Return the display limits (low, high) that ``name`` of :data:`LIMITS` finds in the finite pixels of an image."""
    method, params = LIMITS[name]
    if 1 in data.shape:  # ginga leaves the last row and column out of what it looks at
        data = np.pad(data, ((0, 1), (0, 1)), mode="edge")
    low, high = get_autocuts(method)(_quiet_logger(), **params).calc_cut_levels_data(data)
    return float(low), float(high)


def ginga_image(data: npt.NDArray[Any]) -> Image:
    """Return pixels as ginga shows them."""
    return Image(data, _quiet_logger())


def _quiet_logger() -> logging.Logger:
    """Ginga's logger: it reports harmless layout noise (e.g. before the window has a size) as errors."""
    quiet = logging.getLogger("myrafgui.ginga")
    quiet.setLevel(logging.CRITICAL)
    return quiet


class SquareBox(QtWidgets.QWidget):
    """Holds one widget as the largest square that fits, centred (most FITS images are square)."""

    resized = QtCore.Signal()

    def __init__(self, child: QtWidgets.QWidget, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.child = child
        child.setParent(self)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        self.setMinimumSize(SMALLEST, SMALLEST)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802 (Qt's name)
        side = min(self.width(), self.height())
        self.child.setGeometry((self.width() - side) // 2, (self.height() - side) // 2, side, side)
        super().resizeEvent(event)
        self.resized.emit()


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
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.limits = "zscale"  # how the display limits are found: one of LIMITS
        self.auto_fit = True  # fit the image until the user zooms
        self._fitting = False
        self.running = ""  # "play" or "blink" while the timer runs
        self.rates = {"play": 1, "blink": BLINK_RATE}  # frames per second
        self._pair = (0, 0)  # the frames Blink switches between
        self.pointer: tuple[float, float] | None = None  # where the mouse last was, in pixels of the image
        self._mouse: tuple[CanvasView, QtCore.QPointF] | None = None  # the view the mouse is on, and where in it
        self._pressed: QtCore.QPointF | None = None  # where the right button went down
        self.picker: Picker | None = None  # what a form picks here, if any
        self._overlays: list[tuple[CanvasView, Overlay]] = []
        self.layers: Layers | None = None  # the marks of result tables
        self._turned = 0.0  # notches of the wheel with Shift that are not a whole one yet
        self._down: QtCore.QPointF | None = None  # where the left button went down, while picking
        self._taken = self._dragging = False  # the press is the picker's; it has moved
        self._group_before = 0  # the button group shown before picking
        self.canvases: list[CanvasView] = []
        self.canvas, square = self._make_canvas()
        self.pointed = self.canvas  # the view the mouse was last on
        self.ui.canvasHostLayout.addWidget(square)
        self.canvas.add_callback("redraw", self._redrawn)
        self.canvas.add_callback("rescaled", self._rescaled)
        self.canvas.get_settings().get_setting("scale").add_callback("set", self._scale_set)
        self.panner = self._make_panel(self.ui.pannerHostLayout)
        self.magnifier = self._make_panel(self.ui.magnifierHostLayout)
        self.colorbar = self._make_colorbar()
        self.retheme()
        self._pan_box: Any = None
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
        view = CanvasView(logger=_quiet_logger())
        view.enable_autozoom("off")  # fitted by _fit (ginga's "once" runs before the window has a size)
        view.enable_autocenter("off")  # ginga would centre every new frame, losing the user's view
        view.enable_autocuts("off")  # found by find_limits
        view.set_bg(0.1, 0.1, 0.1)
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
        view.add_callback("redraw", self._follow_mouse)
        widget = view.get_widget()
        widget.setMinimumSize(SMALLEST, SMALLEST)
        self.canvases.append(view)
        widget.installEventFilter(self)
        square = SquareBox(widget)
        square.resized.connect(self._square_resized)
        return view, square

    def _make_panel(self, layout: QtWidgets.QLayout) -> CanvasView:
        """A small view sharing the main view's colours, limits, rotation and flips; the mouse does nothing."""
        view = CanvasView(logger=_quiet_logger())
        view.enable_autozoom("off")
        view.enable_autocuts("off")
        view.set_bg(0.1, 0.1, 0.1)
        view.get_bindmap().clear_event_map()
        self.canvas.copy_attributes(view, SHARED, share=True)
        layout.addWidget(view.get_widget())
        return view

    def _make_colorbar(self) -> CanvasView:
        view = CanvasView(logger=_quiet_logger())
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
        interval = max(1, int(config.get("display.interval")))
        self.rates["play"] = max(1, min(60, round(1000 / interval)))
        ui.fps.setValue(self.rates["play"])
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
        style.set_role(ui.pickBar, "banner")
        ui.pickBar.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground)
        self._show_picking()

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
        ui.zoomIn.clicked.connect(lambda: self._zoom(2.0))
        ui.zoomOut.clicked.connect(lambda: self._zoom(0.5))
        ui.rotate90.clicked.connect(lambda: self.rotate(-90))
        ui.flipX.toggled.connect(self._flip)
        ui.flipY.toggled.connect(self._flip)
        ui.reset.clicked.connect(self.reset_view)
        ui.first.clicked.connect(lambda: self.show_frame(0))
        ui.previous.clicked.connect(lambda: self.step(-1))
        ui.next.clicked.connect(lambda: self.step(1))
        ui.last.clicked.connect(lambda: self.show_frame(len(self.paths) - 1))
        ui.play.toggled.connect(self.set_playing)
        ui.blink.toggled.connect(self.set_blinking)
        ui.frame.valueChanged.connect(self.show_frame)
        ui.fps.valueChanged.connect(self._fps_changed)
        self.panner.get_widget().installEventFilter(self)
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
        self.set_playing(False)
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
        if not self.timer.isActive():
            self._update_panels()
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
        if not self.timer.isActive():
            self._update_panels()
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

    def set_playing(self, playing: bool) -> None:
        """Start or stop the animation (the panner and magnifier catch up when it stops).

        On the last frame, it starts again from the first, also without Loop.
        """
        if playing and not self.ui.loop.isChecked() and self.index == len(self.paths) - 1:
            self.show_frame(0)
        self._run("play" if playing else "")

    def set_blinking(self, blinking: bool) -> None:
        """Start or stop switching between the frame shown and the next one (the last: the first)."""
        self._run("blink" if blinking else "")

    def _run(self, what: str) -> None:
        """Run ``"play"`` or ``"blink"``, each at its own speed, or stop (``""``)."""
        was = self.timer.isActive()
        self.running = what if len(self.paths) > 1 else ""
        self.ui.fps.blockSignals(True)
        self.ui.fps.setValue(self.rates[self.running or "play"])
        self.ui.fps.blockSignals(False)
        if self.running:
            self._pair = (self.index, (self.index + 1) % len(self.paths))
            self.timer.start(round(1000 / self.rates[self.running]))
        else:
            self.timer.stop()
            if was:
                self._update_panels()
        for button, name in ((self.ui.play, "play"), (self.ui.blink, "blink")):
            button.blockSignals(True)
            button.setChecked(self.running == name)
            button.blockSignals(False)
        self.ui.play.setText("⏸" if self.running == "play" else "▶")

    def _tick(self) -> None:
        if self.running == "blink":
            first, second = self._pair
            if self.index not in self._pair:  # the user went to another frame
                self.set_blinking(False)
            else:
                self.show_frame(second if self.index == first else first)
            return
        if self.index >= len(self.paths) - 1 and not self.ui.loop.isChecked():
            self.set_playing(False)
            return
        self.step(1)

    def _fps_changed(self, fps: int) -> None:
        self.rates[self.running or "play"] = fps
        if self.timer.isActive():
            self.timer.setInterval(round(1000 / fps))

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

    # ----- panner, magnifier and info ---------------------------------------

    def _update_panels(self) -> None:
        """Give the panner (whole image) and magnifier the image shown, or empty them."""
        for panel in (self.panner, self.magnifier):
            if self.image is None:
                panel.clear()
            else:
                panel.set_image(self.image)
        self._fit_panner()

    def _fit_panner(self) -> None:
        if self.image is not None:
            self.panner.zoom_fit()
        self._redrawn(self.canvas, 0)

    def _redrawn(self, view: Any, whence: Any) -> None:
        """The main view moved or has another image: redraw the panner's box, the View line and the magnifier."""
        self._show_view()
        if self.timer.isActive():
            return
        canvas = self.panner.get_canvas()
        if self._pan_box is not None:
            canvas.delete_object(self._pan_box, redraw=self.image is None)
            self._pan_box = None
        if self.image is None or self.frame is None:
            return
        points = [tuple(point) for point in self.canvas.get_pan_rect()]
        self._pan_box = get_canvas_types().Polygon(points, color="lightgreen", linewidth=2 * self.panner.ratio)
        canvas.add(self._pan_box)
        if self.pointer is not None and pixel_value(self.frame.data, *self.pointer) is not None:
            self._magnify(*self.pointer)  # ginga shows the middle of a new image there

    def _show_view(self) -> None:
        angle = 180 - (180 - self.canvas.get_rotation()) % 360  # from -180 (not included) to 180
        flips = "".join(name for name, button in (("x", self.ui.flipX), ("y", self.ui.flipY)) if button.isChecked())
        self.ui.viewValue.setText(f"Zoom {self.canvas.get_scale():.3g}  Angle {angle:.0f}°"
                                  + (f" flip {flips}" if flips else ""))

    def pan_from_panner(self, x: float, y: float) -> None:
        """Centre the main view on the image position ``(x, y)`` picked in the panner."""
        self.canvas.set_pan(x, y)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802 (Qt's name)
        """The panner: a press or drag with the left button pans the main view there; a resize refits it.

        An image: the wheel zooms; the lines follow the mouse; a right click that does not drag opens the menu; a
        picker gets the left button.
        """
        view = next((view for view in self.canvases if watched is view.get_widget()), None)
        if view is not None:
            if event.type() == QtCore.QEvent.Type.Wheel:
                self._wheel(view, typing.cast(QtGui.QWheelEvent, event))
                return True
            self._mouse_event(view, event)
            self._right_click(view, event)
            return self._pick(view, event)
        if watched is self.panner.get_widget() and event.type() in (
                QtCore.QEvent.Type.Resize, QtCore.QEvent.Type.DevicePixelRatioChange):
            QtCore.QTimer.singleShot(0, self._fit_panner)
        elif watched is self.panner.get_widget() and event.type() in (
                QtCore.QEvent.Type.MouseButtonPress, QtCore.QEvent.Type.MouseMove):
            mouse = typing.cast(QtGui.QMouseEvent, event)
            if mouse.buttons() & QtCore.Qt.MouseButton.LeftButton:
                self.pan_from_panner(*self.panner.position_at(mouse.position()))
                return True
        return super().eventFilter(watched, event)

    def _mouse_event(self, view: CanvasView, event: QtCore.QEvent) -> None:
        """The mouse came to the view, moved on it or left it (from Qt: ginga drops moves while a redraw waits)."""
        if event.type() in (QtCore.QEvent.Type.Enter, QtCore.QEvent.Type.MouseMove):
            self._mouse = view, typing.cast(QtGui.QSinglePointEvent, event).position()
            self._motion(view, None, *view.position_at(self._mouse[1]))
        elif event.type() == QtCore.QEvent.Type.Leave:
            self._mouse = None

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
                self.rotate(TURN * whole)
        elif keys & QtCore.Qt.KeyboardModifier.ControlModifier or get_scroll_event_source(event) == "wheel":
            self._zoom(NOTCH ** notches, view, view.position_at(event.position()))
        else:
            view.slide(event.pixelDelta())

    def _pinch(self, view: CanvasView, event: Any) -> bool:
        """Two fingers on a touchpad or a touch screen move apart or together: zoom at the mouse."""
        if event.state == "move":
            self._zoom(event.scale, view, view.get_data_xy(*view.get_last_win_xy()))
        return True

    def _follow_mouse(self, view: Any, whence: Any) -> None:
        """The view was redrawn: when it moved under the mouse, do as if the mouse had moved."""
        if self._mouse is None or self._mouse[0] is not view:
            return
        position = view.position_at(self._mouse[1])
        if position != self.pointer:
            self._motion(view, None, *position)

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
        QtCore.QTimer.singleShot(0, lambda: self.open_menu(view, position))  # once ginga has seen the release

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
        self.set_playing(False)
        self.show_frame(self.paths.index(path))
        if not self.auto_fit:
            self.canvas.set_pan(x, y)

    # ----- picking ----------------------------------------------------------

    def set_picker(self, picker: Picker | None) -> None:
        """Let ``picker`` pick here, in place of the one before; ``None`` ends the picking (:meth:`Picker.start`)."""
        old = self.picker
        if old is picker:
            return
        if old is not None:
            for view, overlay in self._overlays:
                view.get_canvas().delete_object(overlay)
            self._overlays.clear()
            for action in old.actions():
                self.removeAction(action)
            self.ui.pickDone.removeAction(old.finish_action)  # with two, the button would show a menu
            old.changed.disconnect(self._picks_changed)
            old.selection_changed.disconnect(self._picks_changed)
            old.image_changed.disconnect(self._say_picks)
        self.picker = picker
        self._down = None
        if picker is not None:
            self.set_playing(False)
            self.addActions(picker.actions())
            for view in self.canvases:
                overlay = Overlay(picker.draw)
                view.get_canvas().add(overlay)
                self._overlays.append((view, overlay))
            picker.changed.connect(self._picks_changed)
            picker.selection_changed.connect(self._picks_changed)
            picker.image_changed.connect(self._say_picks)
        self._show_picking()
        self.room.changed()
        if old is not None:
            old.bind(None)
        if picker is not None:
            picker.bind(self)

    def _show_picking(self) -> None:
        """Show the bar and the picker's buttons, or hide them."""
        ui, picker = self.ui, self.picker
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
                self.show_group(self._group_before)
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
        self.show_group(REGION_GROUP)
        self._picks_changed()

    def _picks_changed(self) -> None:
        """Draw what is picked again, and say what it is in the bar."""
        for view, _ in self._overlays:
            view.redraw(whence=3)
        self._say_picks()

    def _say_picks(self) -> None:
        """Say in the bar what is picked; how much of it is outside depends on the image shown."""
        if self.picker is None:
            return
        text = f"{self.picker.title} · {self.picker.summary()} · {self.picker.message or self.picker.hint}"
        self.ui.pickLabel.setText(text)
        self.ui.pickLabel.setToolTip(text)

    def _pick(self, view: CanvasView, event: QtCore.QEvent) -> bool:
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

    def _magnify(self, x: float, y: float) -> None:
        if self.timer.isActive() or self.image is None:
            return
        scale = min(self.canvas.get_scale() * PANEL_ZOOM, min(self.magnifier.get_window_size()) / SEEN)
        self.magnifier.scale_to(scale, scale)
        self.magnifier.set_pan(x, y)

    def _zoom(self, factor: float, view: CanvasView | None = None, at: tuple[float, float] | None = None) -> None:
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

    # ----- view -------------------------------------------------------------

    def rotate(self, degrees: float) -> None:
        """Turn the view by ``degrees`` counter-clockwise, as the Rotate form turns images."""
        with self._drawn_once(), self.panner.suppress_redraw:
            self.canvas.rotate((self.canvas.get_rotation() + degrees) % 360)
            if self.auto_fit:
                self._fit()
            self._fit_panner()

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

    def _motion(self, view: Any, button: Any, data_x: float, data_y: float) -> bool:
        self.pointer = (data_x, data_y)
        self.pointed = self.canvas if view is None else view
        self.cursor_moved.emit(*self._show_info(data_x, data_y))
        self._magnify(data_x, data_y)
        return False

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
        self.set_picker(None)
        self.set_playing(False)
        self.cache.close()
        super().closeEvent(event)
