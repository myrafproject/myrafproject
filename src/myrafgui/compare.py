"""Compare: two images side by side in one viewer, and A − B on request.

- One set of buttons works on both images: zoom, pan, rotation, flips,
  colours and scale are the same settings, so moving one moves the other.
  The images are matched pixel by pixel, not by their WCS.
- The cursor is shown on the other images too, and the Value line has both
  values and their difference. α/δ are of the image the mouse is on.
- Limits: both images use A's, so differences in brightness are real; "per
  image" gives each its own. A − B always has its own.
- Swap exchanges the two. A − B needs images of the same size; it is made
  as ``Fits`` subtracts, and only for display.
- The panner, the magnifier and the colour bar are A's.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy.typing as npt
from ginga.canvas.CanvasObject import get_canvas_types
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import picture, style
from myrafgui.canvas import CanvasView, format_number
from myrafgui.room import LINES, Line
from myrafgui.viewer import Frame, Viewer, ginga_image, pixel_value, unreadable
from myrafgui.widgets import ElidedLabel
from myraflib.fits import Fits
from myraflib.fitsarray import file_stem

logger = logging.getLogger(__name__)

LINKED = ["pan", "zoom", "transforms", "rotation", "rgbmap"]
CURSOR_SIZE = 10  # half the size of the cursor's cross on the other images, in Qt's units
COMPARE_GROUP = 6  # the compare buttons' place in Viewer.groups


class CompareViewer(Viewer):
    """Two linked images, A and B; see the module's description."""

    lines = {**LINES, "value": Line("A 1234.57  B 1234.57  A − B -0.00123457", 1, 0, across=True),
             "image": LINES["image"]._replace(row=2), "wcs": Line("A  " + LINES["wcs"].longest, 3, 0),
             "view": LINES["view"]._replace(row=4)}
    second_frame: Frame | None = None  # a default here: the viewer shows and fits A before there is a B
    second_problem = ""  # why there is none

    def __init__(self, first: str | Path, second: str | Path, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__([first], parent)
        self.second_path = Path(second)
        self.difference_data: npt.NDArray[Any] | None = None
        self.captions: list[ElidedLabel] = []
        self._crosses: dict[int, Any] = {}  # by place in canvases
        box = self.ui.canvasHostLayout.takeAt(0)
        self.row = QtWidgets.QHBoxLayout()
        self.ui.canvasHostLayout.addLayout(self.row)
        assert box is not None and box.widget() is not None
        self._add_column(box.widget())
        self.second = self._add_linked()
        self.difference = self._add_linked()
        self.canvas.add_callback("leave", self._left)
        self.canvas.get_settings().get_setting("cuts").add_callback("set", self._follow_limits)
        self.ui.perFrame.setText("per image")
        self.ui.perFrame.setToolTip("Compute the limits on each image; off: B uses A's limits")
        self.ui.swap.clicked.connect(self.swap)
        self.ui.difference.toggled.connect(self.show_difference)
        self._show_groups(compare=True)
        self.show_group(COMPARE_GROUP)
        self.show_difference(False)
        self._show_second()

    # ----- building ---------------------------------------------------------

    def _add_column(self, square: QtWidgets.QWidget) -> None:
        """Add an image's box to the row, under a caption."""
        caption = ElidedLabel()  # so that the letter is always seen
        caption.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        caption.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        style.set_role(caption, "dim")
        column = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(caption)
        layout.addWidget(square, 1)
        self.row.addWidget(column, 1)
        self.captions.append(caption)

    def _add_linked(self) -> CanvasView:
        """Add an image view that shares the view and colours of A."""
        view, square = self._make_canvas()
        self._fitting = True  # sharing announces the zoom as if the user had changed it
        self.canvas.copy_attributes(view, LINKED, share=True)
        self._fitting = False
        view.add_callback("leave", self._left)
        self._add_column(square)
        return view

    # ----- the two images -----------------------------------------------------

    def frame_on(self, view: CanvasView) -> Frame | None:
        """Return the frame ``view`` shows (A for A − B, which has A's pixel positions)."""
        return self.second_frame if view is self.second else self.frame

    def _show_second(self) -> None:
        """Show B, and what depends on both images."""
        try:
            self.second_frame = self.cache.get(self.second_path)
        except Exception as exc:
            self.second_problem = unreadable(self.second_path, exc)
            logger.warning("cannot display %s: %s", self.second_path, self.second_problem)
            self.second_frame = None
            self.second.clear()
        else:
            self.second_problem = ""
            self.second.set_image(ginga_image(self.second_frame.data))
        if self.auto_fit:
            self._fit()
        if not self._levels_set:
            self._auto_levels()
        self._follow_limits()
        self._update_bar()
        self._describe()
        same = self._sizes()
        self.ui.difference.setEnabled(same == "")
        self.ui.difference.setToolTip(same or "Show A − B beside them")
        if self.ui.difference.isChecked():
            if same:
                self.ui.difference.setChecked(False)
            else:
                self.show_difference(True)
        self._update_info()

    def _sizes(self) -> str:
        """Return why A − B cannot be made, or ``""``."""
        if self.frame is None or self.second_frame is None:
            return "A − B needs two readable images"
        sizes = [f"{frame.data.shape[-1]} x {frame.data.shape[-2]}" for frame in (self.frame, self.second_frame)]
        return "" if sizes[0] == sizes[1] else f"A − B needs images of the same size, not {sizes[0]} and {sizes[1]}"

    def _describe(self) -> None:
        """Write the names over the images, in the File line and in the window's title."""
        paths = (self.paths[0], self.second_path)
        frames = (self.frame, self.second_frame)
        for letter, caption, path, problem in zip("AB", self.captions, paths, (self.problem, self.second_problem),
                                                  strict=False):
            caption.setText(f"{letter} · {path.name}" + (" (cannot be read)" if problem else ""))
            caption.setToolTip("\n".join(filter(None, (str(path), problem))))
        self.captions[2].setText("A − B")
        names = " | ".join(path.name for path in paths)
        self.ui.fileValue.setText(names)
        self.ui.fileValue.setToolTip("\n".join(caption.toolTip() for caption in self.captions[:2]))
        objects = [frame.object for frame in frames if frame is not None and frame.object]
        self.ui.objectValue.setText(" | ".join(dict.fromkeys(objects)))
        self.ui.objectValue.setToolTip(self.ui.objectValue.text())
        self.setWindowTitle(f"Compare · {names}")

    def swap(self) -> None:
        """Exchange A and B, keeping the view and the limits."""
        self.paths[0], self.second_path = self.second_path, self.paths[0]
        self.frame = None
        self.show_frame(0)
        self._show_second()

    def reload(self, paths: Sequence[str | Path]) -> None:
        """Read A or B again when they are among ``paths`` (their files changed)."""
        super().reload(paths)
        if {self.paths[0], self.second_path} & {Path(path) for path in paths}:
            self._show_second()

    def show_difference(self, on: bool) -> None:
        """Show or hide A − B, with limits of its own."""
        self.difference_data = None
        if on and self.frame is not None and self.second_frame is not None:
            first, second = (Fits.from_data_header(frame.data) for frame in (self.frame, self.second_frame))
            self.difference_data = (first - second).data()
            with self.difference.suppress_redraw:
                self.difference.set_image(ginga_image(self.difference_data))
                self._take_limits(self.difference)
        column = self.captions[2].parentWidget()
        if column is not None:
            column.setVisible(on)
        self.room.images = 3 if on else 2
        self.room.changed()

    # ----- limits and view ----------------------------------------------------

    def _follow_limits(self, setting: Any = None, value: Any = None) -> None:
        """Give B the limits of A, and its colours in the scale histeq; or its own with "per image"."""
        own = self.ui.perFrame.isChecked()
        self.second.equalised_by = (self.second,) if own else (self.canvas, self.second)
        if self.second_frame is None:
            return
        if own:
            self._take_limits(self.second)
        else:
            self.second.cut_levels(*self.levels())
        self.second.redraw(whence=1)

    def _auto_levels(self) -> None:
        """Take the limits from A, or from B when A cannot be read."""
        super()._auto_levels()
        if not self._levels_set and self.second_frame is not None:
            self._take_limits(self.second)
            self.canvas.cut_levels(*self.second.get_cut_levels())  # the colour bar shows A's
            self._levels_set = True

    def set_limits(self, name: str) -> None:
        """Set the display limits by ``name`` (zscale, minmax, ...) on every image shown."""
        super().set_limits(name)
        self._follow_limits()
        if self.difference_data is not None:
            self._take_limits(self.difference)

    def _per_frame(self, on: bool) -> None:
        super()._per_frame(on)
        self._follow_limits()

    def _extent(self) -> tuple[int, int] | None:
        """Show both images whole, whatever their shapes."""
        return self._sides(self.frame, self.second_frame)

    # ----- saving what is shown -------------------------------------------------

    def picture(self) -> QtGui.QPixmap:
        """Return the images beside each other, under their names; one that cannot be read is left out."""
        self._clear_crosses()
        shown = [(caption.text(), picture.grab(view))
                 for caption, view in zip(self.captions, self.canvases, strict=True)
                 if view.get_image() is not None and (view is not self.difference or self.ui.difference.isChecked())]
        if not shown:
            raise ValueError("neither image can be read")
        return picture.side_by_side(shown)

    def picture_name(self) -> str:
        return f"{file_stem(self.paths[0])}_{file_stem(self.second_path)}"

    # ----- the cursor -----------------------------------------------------------

    def info(self, x: float, y: float) -> dict[str, str]:
        """Return the info panel's lines: both values and their difference, α/δ of the image the mouse is on."""
        info = super().info(x, y)
        first = pixel_value(self.frame.data if self.frame is not None else None, x, y)
        second = pixel_value(self.second_frame.data if self.second_frame is not None else None, x, y)
        values = [f"{letter} {format_number(value)}" for letter, value in (("A", first), ("B", second))
                  if value is not None]
        if first is not None and second is not None:
            values.append(f"A − B {format_number(first - second)}")
        info["value"] = "  ".join(values)
        if info["wcs"]:
            info["wcs"] = f"{'B' if self.pointed is self.second else 'A'}  {info['wcs']}"
        return info

    def _motion(self, view: Any, button: Any, data_x: float, data_y: float) -> bool:
        super()._motion(view, button, data_x, data_y)
        radius = CURSOR_SIZE * self.canvas.ratio / self.canvas.get_scale()
        self._clear_crosses()
        for place, other in enumerate(self.canvases):
            if other is not view and other.get_image() is not None:
                self._crosses[place] = get_canvas_types().Point(data_x, data_y, radius, style="cross",
                                                                color="lightgreen", linewidth=other.ratio)
                other.get_canvas().add(self._crosses[place])
        return False

    def _left(self, view: Any, *args: Any) -> bool:
        """The mouse left an image: no cursor on the others."""
        self._clear_crosses()
        return False

    def _clear_crosses(self) -> None:
        for place, cross in self._crosses.items():
            self.canvases[place].get_canvas().delete_object(cross)
        self._crosses.clear()
