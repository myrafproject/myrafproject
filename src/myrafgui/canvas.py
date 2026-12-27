"""The image areas of a viewer: ginga's, drawn in the pixels of the screen.

ginga draws an image area in Qt's units. On a scaled screen (150 %, for
example) one of these is more than a pixel, so Qt would enlarge what ginga
has drawn, and the image would not be sharp. :class:`CanvasView` lets ginga
draw as many pixels as the screen has in the area.

So everything ginga counts in its window is in pixels of the screen: the
zoom (at 1, a pixel of the image takes one of the screen), the places it
draws at, and the width of lines and the size of text it is given.
``CanvasView.ratio`` says how many of them one of Qt's units has: multiply by
it what shall have the same size in the window on every screen. For a place
of the mouse, ask :meth:`CanvasView.position_at`.

A value has the same colour in every area that shows its image, and over its
number in :class:`ColourBar`. For the scale *histeq*, :class:`Equalised` sees
to that.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import numpy.typing as npt
from ginga import ColorDist
from ginga.AstroImage import AstroImage
from ginga.canvas.CanvasObject import CanvasObjectBase
from ginga.qtw import ImageViewQt
from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui.room import SMALLEST

STEPS = 65536  # from the low limit to the high one: ginga's 256 are too few for a dark image in the scale log
SEEN = 4  # pixels of an image that stay in its area at the highest zoom
CURVE_PIXELS = 1_000_000  # about how many pixels of an image the scale histeq is made from


def format_number(value: float, digits: int = 6) -> str:
    """Return ``value`` rounded to ``digits`` digits, but with every digit it has before the decimal point."""
    whole = len(f"{abs(value):.0f}") if abs(value) < 1e15 else 0  # more than a float holds: 1e+20; also nan, inf
    return f"{value:.{max(digits, whole)}g}"


class _Widget(ImageViewQt.RenderWidgetZoom):
    """ginga's widget, painted without enlarging what ginga has drawn."""

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802 (Qt's name)
        view = self.viewer
        if view.pixmap is None:
            return
        width, height = view.get_window_size()
        painter = QtGui.QPainter(self)
        painter.drawPixmap(QtCore.QRectF(0, 0, width / view.ratio, height / view.ratio), view.pixmap,
                           QtCore.QRectF(0, 0, width, height))
        painter.end()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802 (Qt's name)
        """Leave the keys to the viewer: about 40 of ginga's change the image, and nothing in MYRaf names them."""
        event.ignore()

    def keyReleaseEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802 (Qt's name)
        event.ignore()

    def event(self, event: QtCore.QEvent) -> bool:
        if event.type() == QtCore.QEvent.Type.DevicePixelRatioChange:  # the window is on another screen now
            self.viewer.configure_window(self.width(), self.height())
        return bool(super().event(event))


class Image(AstroImage):
    """An image as ginga gets it."""

    def __init__(self, pixels: npt.NDArray[Any], logger: logging.Logger) -> None:
        super().__init__(logger=logger)
        self.pixels = pixels
        self._curve: tuple[tuple[float, float, int], npt.NDArray[np.float32]] | None = None
        # ginga draws nothing of a single row or column, so it gets that twice, and CanvasView makes them half as wide
        twice = [2 if side == 1 else 1 for side in pixels.shape]
        self.set_data(np.tile(pixels, twice) if max(twice) > 1 else pixels)

    def curve(self, low: float, high: float, steps: int) -> npt.NDArray[np.float32]:
        """Return the scale *histeq* for the limits ``low`` and ``high``: the part of the colours up to each step.

        Between the limits, every colour gets the same number of the image's pixels, as well as it can be done.
        """
        key = (low, high, steps)
        if self._curve is None or self._curve[0] != key:
            self._curve = key, _histogram_curve(self.pixels, low, high, steps)
        return self._curve[1]


def _histogram_curve(pixels: npt.NDArray[Any], low: float, high: float, steps: int) -> npt.NDArray[np.float32]:
    curve = np.linspace(0, 1, steps)
    if high > low:
        every = max(1, math.isqrt(pixels.size // CURVE_PIXELS))
        values = pixels[::every, ::every].astype(np.float64)
        places = np.clip((values[np.isfinite(values)] - low) * ((steps - 1) / (high - low)), 0, steps - 1)
        counts = np.bincount(places.astype(np.intp), minlength=steps).cumsum()
        if counts[-1] > counts[0]:
            curve = (counts - counts[0]) / (counts[-1] - counts[0])
    return curve.astype(np.float32)


class Equalised(ColorDist.ColorDistBase):
    """The scale *histeq*, from all pixels of the image (:meth:`Image.curve`); :class:`CanvasView` puts it in.

    ginga's own is made from the part of the image it draws, at each redraw: the colour of a value changes with the
    zoom, differs between the image, the panner and the magnifier, and the colour bar cannot know it.
    """

    def calc_hash(self) -> None:
        self.set_hash(np.linspace(0, 1, self.hashsize))

    def get_dist_pct(self, pct: npt.ArrayLike) -> npt.NDArray[np.float64]:
        return np.searchsorted(self.hash, pct) / (self.hashsize - 1)

    def __str__(self) -> str:
        return "histeq"


ColorDist.add_dist("histeq", Equalised)


class CanvasView(ImageViewQt.CanvasView):
    """An image area. When ``ratio`` changes, the callback ``rescaled`` says by how much, for the zoom to follow."""

    def __init__(self, logger: logging.Logger) -> None:
        self.ratio = 1.0  # pixels of the screen for one of Qt's units
        self.equalised_by: Sequence[CanvasView] = (self,)  # histeq is that of the first of them with an image
        super().__init__(logger=logger, render="widget")
        self.imgwin = _Widget()  # in place of ginga's own, in the way ginga's class does it with its parent's
        self.imgwin.viewer = self
        ImageViewQt.QtEventMixin.__init__(self)
        self.imgwin.setAcceptDrops(False)  # ginga takes what is dropped here, and nothing would come of it
        self.enable_callback("rescaled")
        self.get_settings().set(color_hashsize=STEPS)

    def set_image(self, image: Image, add_to_canvas: bool = True) -> None:
        with self.suppress_redraw:
            super().set_image(image, add_to_canvas=add_to_canvas)
            rows, columns = image.pixels.shape  # ginga may have got a single one twice
            self.set_limits(((-0.5, -0.5), (columns - 0.5, rows - 0.5)))

    def redraw_now(self, whence: float = 0) -> None:
        """Draw the image and what lies on it, or with a higher ``whence`` only what is on it (ginga calls this)."""
        self._equalise()
        self._thicken()
        super().redraw_now(whence=whence)

    def _equalise(self) -> None:
        """For the scale *histeq*, take the curve of the image shown (of another view's: ``equalised_by``)."""
        scale = self.get_rgbmap().get_dist()
        view = next((view for view in self.equalised_by if view.get_image() is not None), None)
        if view is not None and isinstance(scale, Equalised):
            scale.hash = view.get_image().curve(*view.get_cut_levels(), scale.hashsize)

    def _thicken(self) -> None:
        """Let ginga draw an image that is less than a pixel of the screen wide or high as one pixel, not as none."""
        image = self.get_image()
        if image is None:
            return
        sizes = tuple(max(side, 1.001 / zoom) / given for zoom, side, given in zip(
            self.get_scale_xy(), image.pixels.shape[::-1], image.get_size(), strict=True))
        drawn = self.get_canvas_image()
        if (drawn.scale_x, drawn.scale_y) != sizes:  # this makes ginga forget what it kept of the image
            drawn.set_scale(*sizes)

    def configure_window(self, width: int, height: int) -> None:
        """Take the size of the widget, in Qt's units (the widget calls this)."""
        before, self.ratio = self.ratio, self.imgwin.devicePixelRatioF()
        super().configure_window(math.ceil(width * self.ratio), math.ceil(height * self.ratio))
        if self.ratio != before:
            self.make_callback("rescaled", self.ratio / before)

    def position_at(self, place: QtCore.QPointF | QtCore.QPoint) -> tuple[float, float]:
        """Return the position on the image at ``place`` of the widget, as an event of the mouse gives it."""
        x, y = self.get_data_xy(place.x() * self.ratio, place.y() * self.ratio)
        return float(x), float(y)

    def zoom_at(self, scale: float, x: float, y: float) -> None:
        """Show the image at the zoom ``scale``; its position ``(x, y)`` stays where it is in the window."""
        with self.suppress_redraw:
            before, middle = self.get_scale(), self.get_pan()
            self.scale_to(scale, scale)
            part = before / self.get_scale()  # the middle of the window comes nearer to the position by this
            self.set_pan(x + (middle[0] - x) * part, y + (middle[1] - y) * part)

    def slide(self, by: QtCore.QPointF | QtCore.QPoint) -> None:
        """Move the image by this much of the widget."""
        x, y = self.get_canvas_xy(*self.get_pan())
        self.set_pan(*self.get_data_xy(x - by.x() * self.ratio, y - by.y() * self.ratio))

    def motion_notify_event(self, widget: QtWidgets.QWidget, event: QtGui.QMouseEvent) -> bool:
        """The mouse moved. ginga's own leaves out the moves while a redraw waits: what is dragged stays behind."""
        self.last_win_x, self.last_win_y = self._get_pos(event)
        kinds, pressed = QtCore.Qt.MouseButton, event.buttons()
        code = sum(number for kind, number in ((kinds.LeftButton, 1), (kinds.MiddleButton, 2), (kinds.RightButton, 4))
                   if pressed & kind)
        return bool(self.make_ui_callback_viewer(self, "motion", code, *self.check_cursor_location()))

    def _get_pos(self, event: Any) -> tuple[float, float]:
        """The place of the mouse for what ginga does itself: pan, contrast."""
        x, y = super()._get_pos(event)
        return x * self.ratio, y * self.ratio


class ColourBar(CanvasObjectBase):
    """The colours from the low limit to the high one, and under them the values that have them in the image.

    ginga's own bar gives the colours at its left more room than the others, so they are not over their values.
    """

    def __init__(self) -> None:
        super().__init__(color="black", bgcolor="white", linewidth=1, alpha=1.0)
        self.kind = "myraf-colour-bar"
        self.editable = False
        self.height, self.fontsize = 40, 8  # in the pixels of the screen
        self.empty = True  # no image is shown: no numbers

    def draw(self, viewer: CanvasView) -> None:
        self.height, self.fontsize = round(40 * viewer.ratio), round(8 * viewer.ratio)
        context = viewer.renderer.setup_cr(self)
        font = context.get_font("sans", fontsize=self.fontsize)
        width, height = viewer.get_window_size()
        tick = round(4 * viewer.ratio)
        line = height - round(context.text_extents("0", font=font)[1]) - tick - 2  # the numbers are below it
        colours = viewer.get_rgbmap().get_colors()
        across = ((np.arange(width) + 0.5) * len(colours) / width).astype(int)
        pixels = colours[across, :3].astype(np.uint8).tobytes()  # the picture made of them keeps no copy
        strip = QtGui.QImage(pixels, width, 1, 3 * width, QtGui.QImage.Format.Format_RGB888)
        context.ctx.drawImage(QtCore.QRect(0, height - self.height, width, line - height + self.height), strip)
        context.ctx.fillRect(0, line, width, height - line, QtGui.QColor(self.bgcolor))
        pen, fill = context.get_line(self.color, linewidth=viewer.ratio), context.get_fill(self.color)
        context.draw_line(0, line + 0.5, width, line + 0.5, line=pen)
        for place, text in self.numbers(viewer):
            middle = int(place) + 0.5
            context.draw_line(middle, line, middle, line + tick, line=pen)
            left = place - context.text_extents(text, font=font)[0] / 2
            context.draw_text(left, height - 2, text, font=font, fill=fill)

    def numbers(self, viewer: CanvasView) -> list[tuple[float, str]]:
        """Return the numbers under the colours: where in the window (pixels from its left), and the text."""
        if self.empty:
            return []
        context = viewer.renderer.setup_cr(self)
        font = context.get_font("sans", fontsize=self.fontsize)
        width, between = viewer.get_window_size()[0], 40 * viewer.ratio
        low, high = viewer.get_cut_levels()
        if not high > low:
            return [(width / 2, format_number(low, 4))]
        count = max(1, int(width // between))
        while True:
            places = (np.arange(count) + 0.5) * width / count
            texts = _tell_apart(self._values(viewer, places))
            room = max(context.text_extents(text, font=font)[0] for text in texts) + between
            if count == 1 or room * count <= width:
                return list(zip(places.tolist(), texts, strict=True))
            count = max(1, min(count - 1, int(width // room)))

    def _values(self, viewer: CanvasView, places: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        """Return the values that have the colours over ``places`` in the image."""
        mapper = viewer.get_rgbmap()
        low, high = viewer.get_cut_levels()
        curve, last = mapper.get_dist().hash, len(mapper.get_colors()) - 1
        colours = np.clip((places / viewer.get_window_size()[0] * (last + 1) - 0.5) / last, 0, 1)
        steps = np.minimum(np.searchsorted(curve, colours), len(curve) - 1)
        return low + steps / (len(curve) - 1) * (high - low)


def _tell_apart(values: npt.NDArray[np.float64]) -> list[str]:
    """Return the texts of increasing ``values`` with 4 digits, or as many as are needed to tell them apart."""
    for digits in range(4, 10):
        texts = [format_number(value, digits) for value in values]
        if len(set(texts)) == len(np.unique(values)):
            break
    return texts


def ginga_image(data: npt.NDArray[Any]) -> Image:
    """Return pixels as ginga shows them."""
    return Image(data, quiet_logger())


def quiet_logger() -> logging.Logger:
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
