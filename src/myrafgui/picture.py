"""Save picture: what a viewer shows, with its colours and marks, in the pixels of the screen."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

from PySide6 import QtCore, QtGui

from myrafgui import style
from myrafgui.canvas import CanvasView
from myraflib import _writing

FORMATS = {".png": "PNG, keeps every pixel", ".jpg": "JPEG", ".jpeg": "JPEG", ".pdf": "PDF"}  # what the dialog says
QUALITY = 95  # of a JPEG, in percent
GAP = 8  # between two images, in Qt's units


def grab(view: CanvasView) -> QtGui.QPixmap:
    """Return what ``view`` shows, without the empty parts beside its image."""
    view.redraw_now(whence=0)  # a change may still wait to be drawn
    shown = view.get_widget().grab()
    rows, columns = view.get_image().pixels.shape
    corners = [view.get_canvas_xy(x, y) for x in (-0.5, columns - 0.5) for y in (-0.5, rows - 0.5)]
    xs, ys = zip(*corners, strict=True)
    left, top = math.floor(min(xs)), math.floor(min(ys))
    image = QtCore.QRect(left, top, math.ceil(max(xs)) - left, math.ceil(max(ys)) - top) & shown.rect()
    return shown.copy(image) if not image.isEmpty() else shown


def side_by_side(pictures: Sequence[tuple[str, QtGui.QPixmap]]) -> QtGui.QPixmap:
    """Return pictures of one view beside each other, each under its caption, on the colours of the theme."""
    colours, metrics = style.colours(), QtGui.QFontMetricsF(QtGui.QGuiApplication.font())
    ratio, top = pictures[0][1].devicePixelRatio(), math.ceil(1.5 * metrics.height())
    sizes = [picture.deviceIndependentSize() for _, picture in pictures]
    width = sum(size.width() for size in sizes) + GAP * (len(sizes) - 1)
    joined = QtGui.QPixmap(round(width * ratio), round((max(size.height() for size in sizes) + top) * ratio))
    joined.setDevicePixelRatio(ratio)
    joined.fill(QtGui.QColor(colours.window))
    painter, left = QtGui.QPainter(joined), 0.0
    painter.setPen(QtGui.QColor(colours.text))
    for (caption, picture), size in zip(pictures, sizes, strict=True):
        text = metrics.elidedText(caption, QtCore.Qt.TextElideMode.ElideMiddle, size.width())
        painter.drawText(QtCore.QRectF(left, 0, size.width(), top), QtCore.Qt.AlignmentFlag.AlignCenter, text)
        painter.drawPixmap(QtCore.QPointF(left, top), picture)
        left += size.width() + GAP
    painter.end()
    return joined


def write(picture: QtGui.QPixmap, path: Path, title: str) -> None:
    """Write ``picture`` to ``path``, in the format its extension names; raise ``OSError`` when that fails."""
    with _writing.replacing(path) as new:
        if path.suffix.lower() == ".pdf":
            _write_pdf(picture, new, title)
        elif not picture.save(str(new), "PNG" if path.suffix.lower() == ".png" else "JPEG",
                              -1 if path.suffix.lower() == ".png" else QUALITY):
            raise OSError(f"{path} cannot be written")


def _write_pdf(picture: QtGui.QPixmap, path: Path, title: str) -> None:
    """Write a PDF of one page, as large as the picture is on a screen with 96 pixels per inch."""
    points = QtCore.QSizeF(picture.width(), picture.height()) * (72 / 96 / picture.devicePixelRatio())
    writer = QtGui.QPdfWriter(str(path))
    writer.setTitle(title)
    writer.setCreator("MYRaf")
    writer.setPageSize(QtGui.QPageSize(points, QtGui.QPageSize.Unit.Point, "",
                                       QtGui.QPageSize.SizeMatchPolicy.ExactMatch))
    writer.setPageMargins(QtCore.QMarginsF(0, 0, 0, 0))
    painter = QtGui.QPainter()
    if not painter.begin(writer):
        raise OSError(f"{path.name} cannot be written")
    painter.setRenderHint(QtGui.QPainter.RenderHint.LosslessImageRendering)
    painter.drawPixmap(QtCore.QRect(0, 0, writer.width(), writer.height()), picture)
    if not painter.end():
        raise OSError(f"{path.name} cannot be written")
