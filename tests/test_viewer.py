"""Phase 7a: the image viewer (ginga): colours, scales, limits, readout, frames and animation."""

import gc
import itertools
import string
import threading
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from myrafgui import app, room, settings, style, tools, viewer  # noqa: E402
from myrafgui.compare import CompareViewer  # noqa: E402
from myrafgui.frames import Frame, FrameCache, load_frame  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.panels import PANEL_ZOOM  # noqa: E402
from myrafgui.picking import MarkPicker  # noqa: E402
from myrafgui.playing import BLINK_RATE  # noqa: E402
from myrafgui.viewer import Viewer  # noqa: E402
from myrafgui.widgets import ElidedLabel  # noqa: E402
from myraflib.config import config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.positions import celestial_wcs  # noqa: E402


@pytest.fixture
def frames(tmp_path: Path) -> list[Path]:
    """Four 20x30 frames, each brighter than the one before."""
    paths = []
    for index in range(4):
        path = tmp_path / f"frame{index}.fits"
        data = np.arange(600, dtype=np.float32).reshape(20, 30) + 1000 * index
        fits.PrimaryHDU(data).writeto(path)
        paths.append(path)
    return paths


@pytest.fixture
def solved(tmp_path: Path) -> Path:
    path = tmp_path / "sample.fits"
    Fits.sample().save(path)
    return path


def _viewer(qtbot: Any, paths: list[Path]) -> Viewer:
    shown = Viewer(paths)
    qtbot.addWidget(shown)
    shown.resize(shown.sizeHint().expandedTo(QtCore.QSize(700, 700)))  # everything is shown
    shown.show()
    return shown


def _position(view: Any, place: Any) -> tuple[float, float]:
    """Return the position on the image at ``place`` of its widget; ginga counts in the pixels of the screen."""
    ratio = view.get_widget().devicePixelRatioF()
    x, y = view.get_data_xy(place.x() * ratio, place.y() * ratio)
    return x, y


# ----- one image ----------------------------------------------------------------------


def test_one_image_opens_on_the_scale_buttons(qtbot: Any, solved: Path) -> None:
    shown = _viewer(qtbot, [solved])
    assert not shown.ui.groupFrame.isEnabled() and shown.ui.buttons.currentWidget() is shown.ui.scalePage
    assert shown.ui.fileValue.text() == "sample.fits" and shown.ui.objectValue.text() == "data"
    assert shown.ui.fileValue.toolTip() == str(solved) and shown.ui.objectValue.toolTip() == "data"
    assert shown.limit_buttons["zscale"].isChecked() and shown.scale_buttons["linear"].isChecked()
    assert shown.color_buttons["grey"].isChecked() and "asinh" in shown.scale_buttons
    assert shown.ui.colorMap.count() > 100
    shown.ui.groupColor.click()
    assert shown.ui.buttons.currentWidget() is shown.ui.colorPage and shown.ui.groupColor.isChecked()
    assert not shown.ui.groupRegion.isEnabled() and not shown.ui.groupAnalysis.isEnabled()  # nothing there yet
    assert shown.ui.groupRegion.toolTip() == "For forms that pick on the image: press their Pick on image"
    assert shown.ui.viewValue.text().startswith("Zoom ") and not shown.ui.frameValue.isVisible()  # one file: no number


def test_info_panel(qtbot: Any, solved: Path, frames: list[Path]) -> None:
    shown = _viewer(qtbot, [solved])
    info = shown.info(10, 20)
    assert info["image"] == "x 10.0  y 20.0 (0-based)" and info["value"]
    assert info["wcs"].startswith("α ") and "δ " in info["wcs"]  # sample.fits is plate solved
    assert shown.info(-5, 3)["value"] == "" and shown.info(-5, 3)["wcs"] == ""  # outside the image
    shown.point_at(1.0, 2.0)
    assert shown.ui.imageValue.text().startswith("x 1.0  y 2.0") and shown.ui.wcsValue.text()
    plain = _viewer(qtbot, frames[:1])
    assert plain.info(3, 2) == {"image": "x 3.0  y 2.0 (0-based)", "value": "63", "wcs": ""}  # no WCS
    assert plain.info(3.4, 1.6)["value"] == "63"  # the nearest pixel centre
    assert plain.ui.objectValue.text() == plain.ui.objectValue.toolTip() == ""


def test_panner_and_magnifier(qtbot: Any, solved: Path) -> None:
    shown = _viewer(qtbot, [solved])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() < 1, timeout=5000)  # fitted: the whole image
    assert shown.panels._box is not None
    shown.ui.groupZoom.click()
    shown.ui.zoomIn.click()
    assert shown.ui.viewValue.text().startswith("Zoom ")
    shown.point_at(50.0, 60.0)
    assert shown.panels.magnifier.get_pan() == (50.0, 60.0)
    assert shown.panels.magnifier.get_scale() == pytest.approx(shown.canvas.get_scale() * PANEL_ZOOM)
    shown.ui.zoomOut.click()
    shown.set_color_map("heat")
    assert shown.panels.panner.get_rgbmap().get_cmap().name == "heat"  # shared with the main view
    assert shown.colorbar.get_rgbmap().get_cmap().name == "heat"
    widget = shown.panels.panner.get_widget()
    target = widget.rect().center()
    x, y = _position(shown.panels.panner, target)
    qtbot.mouseClick(widget, QtCore.Qt.MouseButton.LeftButton, pos=target)
    assert shown.canvas.get_pan() == pytest.approx((x, y))
    qtbot.mouseClick(widget, QtCore.Qt.MouseButton.RightButton, pos=QtCore.QPoint(2, 2))
    assert shown.canvas.get_pan() == pytest.approx((x, y))  # only the left button pans


def test_the_magnifier_stays_with_the_mouse(qtbot: Any, frames: list[Path]) -> None:
    """Also when another image comes, or the view is zoomed, while the mouse is held still."""
    def place() -> tuple[float, float]:
        assert shown.panels.magnifier.get_image() is shown.image
        return shown.panels.magnifier.get_pan()

    shown = _viewer(qtbot, frames)
    shown.step(1)
    assert place() == (14.5, 9.5)  # the middle: the mouse has not been here yet
    shown.point_at(5.0, 6.0, shown.canvas)
    shown.step(1)
    assert place() == (5.0, 6.0)
    for button in (shown.ui.play, shown.ui.blink):
        button.click()
        shown.player._tick()
        button.click()
        assert place() == (5.0, 6.0)
    shown.reload([shown.paths[shown.index]])
    assert place() == (5.0, 6.0)
    qtbot.wait(100)  # the first fit is over
    shown.ui.oneToOne.click()
    shown.ui.zoomIn.click()
    magnifier = shown.panels.magnifier
    qtbot.waitUntil(lambda: magnifier.get_scale() == pytest.approx(shown.canvas.get_scale() * PANEL_ZOOM),
                    timeout=5000)
    shown.point_at(-4.0, 6.0, shown.canvas)  # beside the image: nothing to stay with
    shown.step(1)
    assert place() == (14.5, 9.5)


def test_colours_scales_limits_and_view(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames[:1])
    shown.color_buttons["he"].click()
    assert shown.canvas.get_settings().get("color_map") == "ds9_he"
    shown.ui.colorMap.textActivated.emit("heat")
    assert shown.canvas.get_settings().get("color_map") == "heat" and shown.color_buttons["heat"].isChecked()
    shown.ui.invert.setChecked(True)
    assert shown.canvas.get_settings().get("color_map_invert") is True
    shown.scale_buttons["log"].click()
    assert shown.canvas.get_settings().get("color_algorithm") == "log" and shown.scale_buttons["log"].isChecked()
    shown.limit_buttons["minmax"].click()
    assert shown.levels() == (0.0, 599.0) and not shown.limit_buttons["zscale"].isChecked()
    for name in viewer.LIMITS:
        shown.set_limits(name)
    shown.ui.oneToOne.click()
    assert shown.canvas.get_scale() == pytest.approx(1.0)
    shown.ui.fit.click()


def test_turning_and_flipping_can_be_seen(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames[:1])
    qtbot.waitUntil(lambda: shown.canvas.get_scale() == pytest.approx(shown.canvas.get_window_size()[0] / 30, rel=0.01),
                    timeout=5000)

    def line() -> str:
        qtbot.wait(60)  # it is written when the image is drawn
        return shown.ui.viewValue.text().split("  ", 1)[1]

    left, top = (np.array(shown.canvas.get_canvas_xy(x, y)) - shown.canvas.get_canvas_xy(15, 10)
                 for x, y in ((5, 10), (15, 15)))
    assert left[0] < 0 and top[1] < 0  # from the middle, in the window: y goes down there
    shown.ui.rotate90.click()  # clockwise, as its arrow says: what was at the left is at the top
    x, y = np.array(shown.canvas.get_canvas_xy(5, 10)) - shown.canvas.get_canvas_xy(15, 10)
    assert y < 0 and abs(x) < 1e-6 and line() == "Angle -90°"
    for text in ("Angle 180°", "Angle 90°", "Angle 0°"):
        shown.ui.rotate90.click()
        assert line() == text
    for button, flips in ((shown.ui.flipX, "x"), (shown.ui.flipY, "xy"), (shown.ui.flipX, "y")):
        button.click()
        assert line() == f"Angle 0° flip {flips}"
        assert shown.canvas.get_transforms() == ("x" in flips, "y" in flips, False)
    assert shown.ui.flipY.isChecked() and not shown.ui.flipX.isChecked()
    shown.ui.rotate90.click()
    shown.ui.reset.click()
    assert line() == "Angle 0°" and shown.canvas.get_transforms() == (False, False, False)
    assert not shown.ui.flipY.isChecked()


def test_a_turned_image_is_fitted_again(qtbot: Any, frames: list[Path]) -> None:
    """The panner always shows the whole image; the view does until the user zooms."""
    shown = _viewer(qtbot, frames[:1])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() > 1, timeout=5000)

    def beyond(view: Any) -> float:
        """How far the image's corners are outside of the window, in its pixels: 0 or less when all is seen."""
        corners = np.array([view.get_canvas_xy(x, y) for x in (-0.5, 29.5) for y in (-0.5, 19.5)])
        return float(max(-corners.min(), corners.max() - view.get_window_size()[0]))

    for turn in (*[lambda: _turn(shown.canvas, 120, QtCore.Qt.KeyboardModifier.ShiftModifier)] * 9,
                 shown.ui.rotate90.click, shown.ui.reset.click):
        turn()
        for view in (shown.canvas, shown.panels.panner):
            assert beyond(view) == pytest.approx(0, abs=1.5)  # neither cut nor smaller than need be
    shown.ui.zoomIn.click()
    zoom = shown.canvas.get_scale()
    shown.rotate(45)
    assert shown.canvas.get_scale() == zoom and beyond(shown.canvas) > 10
    assert beyond(shown.panels.panner) == pytest.approx(0, abs=1.5)


def _colour(view: Any, x: float, y: float) -> int:
    """How bright the window is at the position ``(x, y)`` of the image, 0 to 255."""
    view.redraw_now(whence=0)
    place = view.get_canvas_xy(x, y)
    return int(view.get_widget().grab().toImage().pixelColor(round(place[0]), round(place[1])).red())


def _drawn(view: Any, again: bool = True) -> tuple[int, int]:
    """How many columns and rows of the window's pixels show something else than the background."""
    if again:
        view.redraw_now(whence=0)
    picture = view.get_widget().grab().toImage().convertToFormat(QtGui.QImage.Format.Format_Grayscale8)
    grey = np.frombuffer(picture.constBits(), np.uint8).reshape(picture.height(), picture.bytesPerLine())
    other = np.abs(grey[:, :picture.width()].astype(int) - 26) > 2
    return int(other.any(axis=0).sum()), int(other.any(axis=1).sum())


def test_a_number_is_under_the_colour_of_its_value(qtbot: Any, tmp_path: Path) -> None:
    """In every scale and at several widths, the colour over a number is that of a pixel with this value."""
    values = 100 + 12170 * np.linspace(0, 1, 90000) ** 3
    path = tmp_path / "curve.fits"
    fits.PrimaryHDU(values.reshape(300, 300)).writeto(path)
    shown = _viewer(qtbot, [path])
    shown.set_limits("minmax")
    widget = shown.colorbar.get_widget()
    for width in (420, 641):
        widget.setFixedWidth(width)
        qtbot.waitUntil(lambda width=width: widget.width() == width, timeout=5000)
        for scale in shown.scale_buttons:
            shown.set_scale(scale)
            shown.colorbar.redraw_now(whence=0)
            picture, numbers = widget.grab().toImage(), shown.bar.numbers(shown.colorbar)
            assert len(numbers) > 4 and not any("e" in text for _, text in numbers)  # 12270, not 1.227e+04
            for place, text in numbers[::2]:
                row, column = divmod(int(np.abs(values - float(text)).argmin()), 300)
                shown.canvas.scale_to(9, 9)
                shown.canvas.set_pan(column, row)
                assert _colour(shown.canvas, column, row) == pytest.approx(
                    picture.pixelColor(int(place), 5).red(), abs=2), (width, scale, text)


def test_a_value_has_one_colour_in_every_view(qtbot: Any, tmp_path: Path) -> None:
    """Also in the scale histeq, which ginga makes from the part of the image in view."""
    data = np.random.default_rng(1).normal(100, 5, (100, 100))
    data[40:60, 40:60] += np.linspace(0, 900, 400).reshape(20, 20)
    path = tmp_path / "sky.fits"
    fits.PrimaryHDU(data).writeto(path)
    shown = _viewer(qtbot, [path])
    shown.set_limits("minmax")
    for scale in ("histeq", "log"):
        shown.set_scale(scale)
        colours = []
        for zoom, centre in ((4.0, (40, 40)), (20.0, (30, 30)), (20.0, (29, 31))):
            shown.canvas.scale_to(zoom, zoom)
            shown.canvas.set_pan(*centre)
            shown.panels.magnify(30, 30)
            colours += [_colour(view, 30, 30) for view in (shown.canvas, shown.panels.magnifier)]
        assert len(set(colours)) == 1 and 0 < colours[0] < 255


def test_the_bars_numbers(qtbot: Any, tmp_path: Path) -> None:
    def texts() -> list[str]:
        return [text for _, text in shown.bar.numbers(shown.colorbar)]

    paths = [tmp_path / name for name in ("same.fits", "close.fits", "broken.fits")]
    fits.PrimaryHDU(np.full((20, 30), 1000.0)).writeto(paths[0])
    fits.PrimaryHDU(np.linspace(30000.01, 30000.02, 600).reshape(20, 30)).writeto(paths[1])
    paths[2].write_bytes(b"no image")
    shown = _viewer(qtbot, paths)
    assert shown.levels() == (1000.0, 1000.0) and texts() == ["1000"]  # not the same number over and over
    shown.ui.perFrame.click()
    shown.step(1)
    assert len(texts()) > 2 and len(set(texts())) == len(texts())  # as many digits as it takes
    shown.colorbar.redraw_now(whence=0)
    shown.step(1)
    assert texts() == []  # nothing is shown: no numbers
    shown.step(-1)
    assert len(texts()) > 2


@pytest.mark.parametrize("shape", [(1, 40), (40, 1), (1, 1), (1, 3000), (3000, 1), (3, 4000)])
def test_thin_images_are_drawn(qtbot: Any, tmp_path: Path, shape: tuple[int, int]) -> None:
    data = np.linspace(500, 600, shape[0] * shape[1]).reshape(shape)
    path = tmp_path / "thin.fits"
    fits.PrimaryHDU(data).writeto(path)
    shown = _viewer(qtbot, [path])
    side = max(shape)
    qtbot.waitUntil(lambda: shown.canvas.get_scale() == pytest.approx(shown.canvas.get_window_size()[0] / side,
                                                                      rel=0.01), timeout=5000)
    for limits in viewer.LIMITS:
        shown.set_limits(limits)
        low, high = shown.levels()
        assert data.min() <= low <= high <= data.max() and (low < high or shape == (1, 1))
    shown.canvas.cut_levels(0, 550)  # white from the middle on, and no pixel as dark as the background
    panner = shown.panels.panner
    for view in (shown.canvas, panner):
        window, zoom = view.get_window_size()[0], view.get_scale()
        columns, rows = _drawn(view)
        assert columns == pytest.approx(max(1, zoom * shape[1]), abs=2) or view is panner  # with its green box
        assert rows == pytest.approx(max(1, zoom * shape[0]), abs=2) or view is panner
        assert zoom == pytest.approx(window / side, rel=0.01)
    shown.canvas.scale_to(8, 8)
    shown.canvas.set_pan(0, 0)
    assert _colour(shown.canvas, 0, 0) == pytest.approx(232, abs=2) or shape == (1, 1)
    shown.canvas.rotate(90)
    assert _colour(shown.canvas, 0, 0) == pytest.approx(232, abs=2) or shape == (1, 1)


@pytest.mark.parametrize("shape", [(20, 30), (1, 3000)])
def test_the_image_stays_when_its_colours_change(qtbot: Any, tmp_path: Path, shape: tuple[int, int]) -> None:
    """ginga draws a change of colours, scale or limits with what it kept of the image."""
    path = tmp_path / "image.fits"
    fits.PrimaryHDU(np.linspace(500, 600, shape[0] * shape[1]).reshape(shape)).writeto(path)
    shown = _viewer(qtbot, [path])
    qtbot.waitUntil(lambda: _drawn(shown.canvas, again=False)[0] > 100, timeout=5000)
    settings = shown.canvas.get_settings()
    for change in (lambda: shown.set_color_map("cool"), lambda: shown.set_scale("sqrt"),
                   lambda: shown.set_limits("95%"), lambda: settings.set(contrast=0.6)):
        change()
        qtbot.wait(60)  # longer than ginga waits before it draws
        assert _drawn(shown.canvas, again=False)[0] > 100


@pytest.mark.filterwarnings("ignore::RuntimeWarning")  # ginga's, about pixels without a value
def test_infinite_pixels_do_not_count_for_the_limits(qtbot: Any, tmp_path: Path) -> None:
    data = np.linspace(100, 200, 600).reshape(20, 30)
    data[5, 5], data[6, 6], data[7, 7] = np.inf, -np.inf, np.nan
    path = tmp_path / "infinite.fits"
    fits.PrimaryHDU(data).writeto(path)
    shown = _viewer(qtbot, [path])
    shown.set_limits("minmax")
    assert shown.levels() == (100.0, 200.0)
    shown.set_scale("histeq")
    assert 0 < _colour(shown.canvas, 15, 10) < 255
    fits.PrimaryHDU(np.full((20, 30), np.nan)).writeto(path, overwrite=True)
    shown.reload([path])
    assert shown.levels() == (0.0, 0.0)


def test_a_colour_map_without_a_button(qtbot: Any, solved: Path) -> None:
    shown = _viewer(qtbot, [solved])

    def pressed() -> list[str]:
        return [name for name, button in shown.color_buttons.items() if button.isChecked()]

    shown.color_buttons["rainbow"].click()
    assert pressed() == ["rainbow"]
    shown.set_color_map("jet")  # chosen in the list
    assert pressed() == [] and shown.ui.colorMap.currentText() == "jet"
    shown.color_buttons["heat"].click()
    shown.color_buttons["grey"].click()
    assert pressed() == ["grey"] and shown.ui.colorMap.currentText() == "gray"


def test_unreadable_and_empty(qtbot: Any, tmp_path: Path) -> None:
    missing = tmp_path / "gone.fits"
    shown = _viewer(qtbot, [missing])
    assert "cannot be read" in shown.ui.fileValue.text() and shown.frame is None
    assert shown.info(1, 1) == {"image": "x 1.0  y 1.0 (0-based)", "value": "", "wcs": ""}
    shown.panels.refresh()  # no image: nothing to do
    shown.panels.magnify(1, 1)
    with pytest.raises(ValueError):
        shown.set_frames([])


def test_celestial_wcs() -> None:
    assert celestial_wcs(fits.Header({"NAXIS": 2})) is None
    assert celestial_wcs(Fits.sample().pure_header()) is not None
    assert celestial_wcs(fits.Header({"CTYPE1": "nonsense", "NAXIS": "x"})) is None


@pytest.mark.parametrize(("axes", "keywords", "wcs"), [
    (("RA---TAN", "DEC--TAN"), {}, "α 08:00:00.00  δ +10:00:00.0"),
    (("RA---TAN", "DEC--TAN"), {"RADESYS": "FK4", "EQUINOX": 1950.0}, "α 08:02:43.83  δ +09:51:33.8"),
    (("GLON-TAN", "GLAT-TAN"), {}, "α 00:12:32.32  δ +72:38:59.8"),
    (("ELON-TAN", "ELAT-TAN"), {}, "α 08:18:27.26  δ +29:54:19.7"),
    (("HPLN-TAN", "HPLT-TAN"), {}, ""),  # the sun: no RA and Dec
    (("RA---AIT", "DEC--AIT"), {"step": 4.0}, "α 08:00:00.00  δ +10:00:00.0"),
])
def test_ra_and_dec_are_icrs_for_every_kind_of_axes(qtbot: Any, tmp_path: Path, axes: tuple[str, str],
                                                    keywords: dict[str, Any], wcs: str,
                                                    sky_header: Callable[..., fits.Header]) -> None:
    path = tmp_path / "sky.fits"
    fits.PrimaryHDU(np.full((100, 100), 7.0), sky_header(*axes, **keywords)).writeto(path)
    shown = _viewer(qtbot, [path])
    assert shown.info(49, 49) == {"image": "x 49.0  y 49.0 (0-based)", "value": "7", "wcs": wcs}
    shown.copy_position(49, 49)
    assert QtWidgets.QApplication.clipboard().text() == " ".join(["49.00", "49.00", *wcs.split()[1::2]])
    with qtbot.waitSignal(shown.cursor_moved) as moved:  # the other lines and the status bar in every case
        shown.point_at(0.0, 0.0, shown.canvas)
    assert moved.args == ["x 0.0  y 0.0 (0-based)", "7"] and shown.ui.valueValue.text() == "7"
    corner = shown.ui.wcsValue.text()
    assert "nan" not in corner and (corner == "") == (wcs == "" or "step" in keywords)  # no sky beside an all-sky map
    shown.copy_position(0, 0)
    assert len(QtWidgets.QApplication.clipboard().text().split()) == (4 if corner else 2)


def test_large_values_have_every_digit(qtbot: Any, tmp_path: Path) -> None:
    values = {1234567.0: "1234567", -1234567.25: "-1234567", 98765432109.0: "98765432109", 63.0: "63",
              0.123456789: "0.123457", 12345.678: "12345.7", 1e20: "1e+20", np.nan: "nan", np.inf: "inf"}
    path = tmp_path / "large.fits"
    fits.PrimaryHDU(np.array([list(values)] * 2)).writeto(path)
    shown = _viewer(qtbot, [path])
    assert [shown.info(column, 1)["value"] for column in range(len(values))] == list(values.values())


# ----- frames and animation -----------------------------------------------------------


def test_frames_step_and_loop(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    assert shown.ui.buttons.currentWidget() is shown.ui.framePage and shown.ui.frameLabel.text() == "1 / 4"
    shown.ui.next.click()
    assert shown.index == 1 and shown.ui.fileValue.text() == "frame1.fits" and shown.ui.frame.value() == 1
    assert shown.ui.frameValue.isVisible() and shown.ui.frameValue.text() == "2/4"
    shown.ui.last.click()
    assert shown.ui.frameLabel.text() == "4 / 4"
    shown.ui.next.click()  # Loop is on: back to the first
    assert shown.index == 0
    shown.ui.previous.click()
    assert shown.index == 3
    shown.ui.loop.setChecked(False)
    shown.ui.next.click()
    assert shown.index == 3
    shown.ui.first.click()
    shown.ui.frame.setValue(2)
    assert shown.index == 2


def _is_empty(shown: Viewer) -> bool:
    """Return whether nothing of an image is left: in the view, the panner (and its box), the magnifier, the lines."""
    views = (shown.canvas, shown.panels.panner, shown.panels.magnifier)
    lines = (shown.ui.objectValue, shown.ui.valueValue, shown.ui.wcsValue)
    return (shown.frame is None and all(view.get_image() is None for view in views) and shown.panels._box is None
            and not any(line.text() for line in lines))


def test_an_image_that_cannot_be_read_leaves_the_view_empty(qtbot: Any, frames: list[Path]) -> None:
    def state() -> tuple[Any, ...]:
        view = shown.canvas
        return view.get_scale(), view.get_pan(), view.get_rotation(), view.get_transforms(), shown.levels()

    frames[2].write_bytes(b"not an image")
    shown = _viewer(qtbot, frames)
    shown.step(1)
    shown.canvas.scale_to(3, 3)
    shown.canvas.set_pan(12, 8)
    shown.canvas.rotate(30)
    shown.ui.flipX.click()
    shown.point_at(5.0, 5.0)
    before = state()
    assert shown.ui.valueValue.text() == "1155" and not _is_empty(shown)
    shown.ui.next.click()
    assert shown.index == 2 and shown.ui.frame.value() == 2
    assert shown.ui.frameLabel.text() == "3 / 4" and shown.ui.frameValue.text() == "3/4"
    path, _, reason = shown.ui.fileValue.toolTip().partition("\n")
    assert path == str(frames[2]) and reason.startswith("cannot be read as FITS (")
    assert shown.ui.fileValue.text() == f"frame2.fits: {reason}"
    assert shown.canvas.get_widget().toolTip() == shown.ui.fileValue.toolTip()  # for a viewer too small for the lines
    assert _is_empty(shown)
    shown.point_at(5.0, 5.0)
    assert _is_empty(shown) and shown.ui.imageValue.text() == "x 5.0  y 5.0 (0-based)"
    shown.ui.next.click()
    assert shown.ui.frameLabel.text() == "4 / 4" and shown.ui.fileValue.toolTip() == str(frames[3])
    assert shown.canvas.get_widget().toolTip() == ""
    assert state() == before and shown.image is not None
    assert shown.panels.panner.get_image() is shown.panels.magnifier.get_image() is shown.image
    shown.ui.frame.setValue(2)
    assert shown.ui.frameLabel.text() == "3 / 4" and _is_empty(shown)
    fits.PrimaryHDU(np.ones((20, 30), dtype=np.float32)).writeto(frames[2], overwrite=True)
    shown.reload([frames[2]])  # repaired
    assert shown.ui.fileValue.text() == "frame2.fits" and not _is_empty(shown)
    frames[2].write_bytes(b"broken again")
    shown.reload([frames[2]])
    assert _is_empty(shown)
    shown.show_frame(0)
    shown.set_frames([frames[2], frames[0]])  # other files, the first unreadable
    assert shown.ui.frameLabel.text() == "1 / 2" and _is_empty(shown)


def test_value_and_wcs_belong_to_the_image_shown(qtbot: Any, tmp_path: Path) -> None:
    """Also when another image comes while the mouse is held still."""
    def lines() -> tuple[str, str]:
        return shown.ui.valueValue.text(), shown.ui.wcsValue.text()

    paths = [tmp_path / f"frame{hour}.fits" for hour in range(3)]
    for hour, path in enumerate(paths):
        header = fits.Header({"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRPIX1": 6.0, "CRPIX2": 6.0,
                              "CRVAL1": 15.0 * hour, "CRVAL2": 20.0, "CDELT1": -0.001, "CDELT2": 0.001})
        fits.PrimaryHDU(np.full((20, 30), hour, dtype=np.float32), header).writeto(path)
    shown = _viewer(qtbot, paths)
    moved: list[tuple[str, str]] = []
    changed: list[tuple[str, str]] = []
    shown.cursor_moved.connect(lambda position, value: moved.append((position, value)))
    shown.value_changed.connect(lambda position, value: changed.append((position, value)))
    shown.step(1)
    assert lines() == ("", "") and changed == []  # the mouse has not been here yet
    shown.point_at(5.0, 5.0, shown.canvas)
    assert lines() == ("1", "α 01:00:00.00  δ +20:00:00.0")
    shown.step(1)
    assert lines() == ("2", "α 02:00:00.00  δ +20:00:00.0")
    shown.ui.play.click()
    shown.player._tick()
    assert shown.index == 0 and lines() == ("0", "α 00:00:00.00  δ +20:00:00.0")
    shown.ui.play.click()
    fits.PrimaryHDU(np.full((20, 30), 7, dtype=np.float32)).writeto(paths[0], overwrite=True)
    shown.reload([paths[0]])
    assert lines() == ("7", "") and shown.ui.imageValue.text() == "x 5.0  y 5.0 (0-based)"
    paths[1].write_bytes(b"not an image")
    shown.reload([paths[1]])  # not the one shown: only read again when it is
    shown.step(1)
    assert lines() == ("", "")
    position = "x 5.0  y 5.0 (0-based)"
    assert moved == [(position, "1")] and changed == [(position, value) for value in ("2", "0", "7", "")]


def test_the_lines_follow_the_pixel_under_the_mouse(qtbot: Any, tmp_path: Path) -> None:
    """Also when the view moves, not the mouse; but not once the mouse has left the image."""
    def line() -> str:
        x, y = _position(shown.canvas, place)
        return f"x {x:.1f}  y {y:.1f} (0-based)"

    def move() -> None:
        none = QtCore.Qt.MouseButton.NoButton
        QtWidgets.QApplication.sendEvent(widget, QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseMove, place, widget.mapToGlobal(place), none, none,
            QtCore.Qt.KeyboardModifier.NoModifier))

    def follows(change: Callable[[], Any]) -> None:
        before = shown.ui.imageValue.text()
        change()
        qtbot.waitUntil(lambda: before != shown.ui.imageValue.text() == line(), timeout=5000)
        assert shown.ui.valueValue.text() == shown.info(*shown.pointer)["value"] != ""

    paths = [tmp_path / name for name in ("small.fits", "large.fits")]
    for path, size in zip(paths, ((20, 30), (60, 50)), strict=True):
        fits.PrimaryHDU(np.arange(size[0] * size[1], dtype=np.float32).reshape(size)).writeto(path)
    shown = _viewer(qtbot, paths)
    qtbot.waitUntil(lambda: shown.canvas.get_scale() > 1, timeout=5000)  # fitted
    widget = shown.canvas.get_widget()
    place = widget.rect().center() + QtCore.QPoint(40, 25)
    follows(move)
    follows(lambda: shown.canvas.rotate(30))
    follows(shown.reset_view)
    follows(lambda: shown.zoom(2))
    follows(shown.fit)
    follows(lambda: shown.step(1))  # an image of another size
    place += QtCore.QPoint(-30, 10)
    shown.canvas.redraw()
    shown.canvas.redraw()
    assert shown.canvas.is_redraw_pending()  # ginga drops a move now
    follows(move)
    before = shown.ui.imageValue.text()
    QtWidgets.QApplication.sendEvent(widget, QtCore.QEvent(QtCore.QEvent.Type.Leave))  # for a button
    shown.zoom(2)
    qtbot.waitUntil(lambda: not shown.canvas.is_redraw_pending(), timeout=5000)
    assert shown.ui.imageValue.text() == before != line()
    follows(lambda: QtWidgets.QApplication.sendEvent(widget, QtGui.QEnterEvent(
        place, place, widget.mapToGlobal(place))))  # back without a move, as when a menu closes


@pytest.mark.parametrize(("make", "reason"), [
    (lambda path: None, "cannot be read (does not exist)"),
    (lambda path: path.write_bytes(b""), "cannot be read as FITS (Empty or corrupt FITS file)"),
    (lambda path: path.write_text("text " * 900),
     "cannot be read as FITS (No SIMPLE card found, this file does not appear to be a valid FITS file)"),
    (lambda path: fits.PrimaryHDU(np.zeros((3, 4, 5))).writeto(path),
     "cannot be read (a cube: use Import pictures, video or cube)"),
    (lambda path: fits.PrimaryHDU(np.zeros(5)).writeto(path), "cannot be read (an image needs 2-D data, got 1-D)"),
    (lambda path: (fits.PrimaryHDU(np.zeros((9, 9))).writeto(path), path.write_bytes(path.read_bytes()[:3000])),
     "cannot be read (the file is incomplete: 3000 of 5760 bytes)"),
    (lambda path: fits.PrimaryHDU().writeto(path), "cannot be read (the file has no image data)")])
def test_the_reason_why_a_file_cannot_be_read(qtbot: Any, tmp_path: Path, make: Callable[[Path], Any],
                                              reason: str) -> None:
    """Without the path: the line has room for some 70 letters."""
    path = tmp_path / "image.fits"
    make(path)
    shown = _viewer(qtbot, [path])
    assert shown.ui.fileValue.text() == f"image.fits: {reason}" and shown.ui.fileValue.toolTip() == f"{path}\n{reason}"
    if "Import" in reason:
        assert "Import pictures, video or cube" in {tool.name for group in tools.GROUPS.values() for tool in group}


def test_the_image_areas_refuse_files(qtbot: Any, frames: list[Path]) -> None:
    """As the rest of the window does. ginga would take them, and nothing would come of it."""
    shown = _viewer(qtbot, frames[:1])
    for view in (shown.canvas, shown.panels.panner, shown.panels.magnifier, shown.colorbar):
        assert not view.get_widget().acceptDrops()


def test_playing_and_limits_at_an_unreadable_image(qtbot: Any, frames: list[Path]) -> None:
    frames[2].write_bytes(b"not an image")
    shown = _viewer(qtbot, frames)
    shown.step(1)
    shown.ui.blink.click()
    shown.player._tick()
    assert shown.index == 2 and shown.canvas.get_image() is None
    shown.ui.blink.click()  # stopped on it: the panner and the magnifier catch up
    assert _is_empty(shown)
    shown.limit_buttons["minmax"].click()
    shown.step(1)
    assert shown.levels() == (3000.0, 3599.0)  # there was no image to take them from
    shown.step(-1)
    shown.ui.perFrame.click()
    shown.ui.perFrame.click()
    shown.show_frame(0)
    assert shown.levels() == (0.0, 599.0)


def test_limits_stay_unless_per_frame(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    shown.set_limits("minmax")
    first = shown.levels()
    shown.step(1)
    assert shown.levels() == first  # the same limits: frame 2 looks brighter
    shown.ui.perFrame.setChecked(True)
    shown.step(1)
    assert shown.levels() == (2000.0, 2599.0)
    shown.ui.perFrame.setChecked(False)


def test_playing_starts_at_the_speed_of_the_settings(qtbot: Any, frames: list[Path]) -> None:
    config.set("display.interval", 250)
    shown = _viewer(qtbot, frames)
    assert shown.ui.fps.value() == 4
    shown.player.play()
    assert shown.player.timer.interval() == 250


def test_the_panels_wait_while_frames_play(qtbot: Any, frames: list[Path]) -> None:
    config.set("display.interval", 1000)
    shown = _viewer(qtbot, frames)
    qtbot.wait(100)  # the first fit is over
    shown.player.play()
    box, scale = shown.panels._box, shown.panels.magnifier.get_scale()
    shown.zoom(4)
    shown.point_at(5, 5)
    shown.canvas.redraw_now()
    assert shown.panels._box is box and shown.panels.magnifier.get_scale() == scale
    shown.player.stop()
    assert shown.panels._box is not box and shown.panels.magnifier.get_scale() > scale


def test_the_view_line_has_the_angle_at_once(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    qtbot.wait(100)  # the first fit is over
    shown.rotate(30)
    assert "Angle 30°" in shown.ui.viewValue.text()
    shown.ui.oneToOne.click()
    shown.rotate(-50)  # not fitted
    assert shown.ui.viewValue.text() == "Zoom 1  Angle -20°"


def test_play_and_pause(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    shown.ui.fps.setValue(50)
    shown.ui.play.click()
    assert shown.player.timer.isActive() and shown.player.timer.interval() == 20 and shown.ui.play.text() == "⏸"
    shown.ui.fps.setValue(25)
    assert shown.player.timer.interval() == 40
    qtbot.waitUntil(lambda: shown.index == 3, timeout=5000)
    assert shown.panels.panner.get_image() is not shown.image  # not redrawn while playing
    shown.point_at(1.0, 1.0)
    shown.ui.play.click()
    assert shown.panels.panner.get_image() is shown.image  # caught up on stop
    assert not shown.player.timer.isActive() and shown.ui.play.text() == "▶"
    shown.ui.loop.setChecked(False)
    shown.show_frame(3)
    for _ in range(2):  # from the last frame, it starts again from the first
        seen: list[int] = []
        shown.frame_changed.connect(seen.append)
        shown.ui.play.click()
        qtbot.waitUntil(lambda: not shown.player.timer.isActive(), timeout=5000)  # stops at the last frame
        shown.frame_changed.disconnect(seen.append)
        assert seen == [0, 1, 2, 3] and shown.index == 3 and not shown.ui.play.isChecked()
    one = _viewer(qtbot, frames[:1])
    one.player.play()
    assert not one.player.timer.isActive()


def test_keys(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    shown.activateWindow()
    shown.ui.frame.setFocus()
    shortcuts = {item.key().toString(): item for item in shown.findChildren(type(_shortcut(shown)))}
    shortcuts["Right"].activated.emit()
    assert shown.index == 1
    shortcuts["Ctrl+Right"].activated.emit()
    assert shown.index == 3
    shortcuts["Ctrl+Left"].activated.emit()
    shortcuts["Left"].activated.emit()
    assert shown.index == 3
    shortcuts["Space"].activated.emit()
    assert shown.player.timer.isActive()
    shortcuts["Space"].activated.emit()
    shortcuts["Home"].activated.emit()


def _shortcut(widget: QtWidgets.QWidget) -> Any:
    from PySide6 import QtGui

    return QtGui.QShortcut(widget)


def test_frame_cache(frames: list[Path]) -> None:
    cache = FrameCache(keep=2)
    cache.read_ahead(frames[:3])
    assert cache.get(frames[0]).data[0, 1] == 1.0
    cache.get(frames[1])
    cache.get(frames[2])
    assert not cache.cached(frames[0]) and cache.cached(frames[2])  # only the last two are kept
    assert cache.get(frames[2]) is cache.get(frames[2])
    cache.close()


@pytest.mark.parametrize(("size", "most"), [(10 ** 9, 15), (2400 * 7, 7), (2400 * 4 + 100, 4), (1, 3)])
def test_the_frames_in_memory_are_limited(qtbot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int,
                                          most: int) -> None:
    """By their number and their size, with the ones read ahead; these are never more than the next few."""
    data, paths = np.zeros((20, 30), np.float32), [tmp_path / f"frame{index:02d}.fits" for index in range(40)]
    for path in paths:
        fits.PrimaryHDU(data).writeto(path)
    read, load = [], load_frame

    def spy(path: Path) -> Frame:
        frame = load(path)
        read.append(weakref.ref(frame))
        return frame

    monkeypatch.setattr("myrafgui.frames.load_frame", spy)
    shown = _viewer(qtbot, paths)
    shown.cache.size = size
    for steps in (range(40), range(39, -1, -7), range(0, 40, 9), range(30)):
        for index in steps:
            shown.show_frame(index)
            assert shown.cache.cached(paths[index])
        qtbot.waitUntil(lambda: all(future.done() for future in shown.cache._pending.values()), timeout=5000)
        gc.collect()
        assert sum(frame() is not None for frame in read) <= most
    before = len(read)
    for index in (28, 29, 28, 29):  # blinking reads nothing again
        shown.show_frame(index)
    qtbot.waitUntil(lambda: all(future.done() for future in shown.cache._pending.values()), timeout=5000)
    assert len(read) - before <= 4  # only what comes after them


def test_frames_passed_quickly_are_not_read_ahead(qtbot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = [tmp_path / f"{index:02d}.fits" for index in range(40)]
    for path in paths:
        fits.PrimaryHDU(np.zeros((20, 30), np.float32)).writeto(path)
    ahead, go_on, load = [], threading.Event(), load_frame

    def slow(path: Path) -> Frame:
        if threading.current_thread() is not threading.main_thread():
            ahead.append(path.stem)
            go_on.wait(10)
        return load(path)

    monkeypatch.setattr("myrafgui.frames.load_frame", slow)
    shown = _viewer(qtbot, paths)
    for index in range(0, 40, 5):
        shown.ui.frame.setValue(index)
    go_on.set()
    qtbot.waitUntil(lambda: all(future.done() for future in shown.cache._pending.values()), timeout=5000)
    assert ahead == ["01", "36", "37", "38"]  # the one whose reading had begun, and what comes after the last one
    shown.show_frame(39)
    qtbot.waitUntil(lambda: all(future.done() for future in shown.cache._pending.values()), timeout=5000)
    assert set(shown.cache._pending) <= {paths[0], paths[1], paths[2]}  # after the last comes the first


def test_frames_keep_the_place_and_zoom(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    shown.ui.zoomIn.click()
    shown.canvas.set_pan(5, 6)
    scale = shown.canvas.get_scale()
    shown.step(1)
    assert shown.canvas.get_pan() == pytest.approx((5, 6)) and shown.canvas.get_scale() == scale
    shown.set_frames(frames[2:])  # other files: centred
    assert shown.canvas.get_pan() != pytest.approx((5, 6)) and shown.canvas.get_scale() == scale


def test_blink_two_frames(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    shown.ui.fps.setValue(20)
    shown.show_frame(3)
    shown.ui.blink.click()
    assert shown.player.running == "blink" and shown.player.timer.interval() == 500
    assert shown.ui.fps.value() == BLINK_RATE
    shown.ui.fps.setValue(50)
    seen = []
    shown.frame_changed.connect(seen.append)
    qtbot.waitUntil(lambda: len(seen) >= 4, timeout=5000)
    assert seen[:4] == [0, 3, 0, 3]  # the last frame and, wrapping, the first
    shown.ui.play.click()  # one or the other
    assert shown.player.running == "play" and not shown.ui.blink.isChecked() and shown.ui.fps.value() == 20
    shown.ui.blink.click()
    assert shown.player.running == "blink" and not shown.ui.play.isChecked() and shown.ui.play.text() == "▶"
    assert shown.ui.fps.value() == 50  # each keeps its own speed
    shown.ui.blink.click()
    assert not shown.player.timer.isActive() and shown.ui.fps.value() == 20
    shown.show_frame(0)
    shown.player.blink()
    shown.show_frame(2)  # the user goes elsewhere
    qtbot.waitUntil(lambda: not shown.player.timer.isActive(), timeout=5000)
    assert shown.index == 2 and not shown.ui.blink.isChecked()
    one = _viewer(qtbot, frames[:1])
    one.player.blink()
    assert not one.player.timer.isActive() and not one.ui.blink.isChecked()


# ----- the menu -------------------------------------------------------------------------


def test_right_click_opens_the_menu_but_a_drag_does_not(qtbot: Any, solved: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    shown = _viewer(qtbot, [solved])
    qtbot.waitUntil(lambda: shown.canvas.get_scale() < 1, timeout=5000)
    menus: list[Any] = []
    monkeypatch.setattr(shown, "show_menu", lambda menu, position: menus.append(menu.actions()))
    widget = shown.canvas.get_widget()
    centre, right = widget.rect().center(), QtCore.Qt.MouseButton.RightButton
    settings = shown.canvas.get_settings()
    QTest.mouseClick(widget, right, pos=centre)
    qtbot.waitUntil(lambda: len(menus) == 1, timeout=5000)
    assert [action.text() for action in menus[0]] == ["Fit", "Reset view", "Copy position", "Save picture…"]
    assert (settings.get("contrast"), settings.get("brightness")) == (0.5, 0.5)
    menus[0][2].trigger()
    x, y, ra, dec = QtWidgets.QApplication.clipboard().text().split()
    expected = _position(shown.canvas, centre)
    assert (float(x), float(y)) == pytest.approx(expected, abs=0.01) and ra.count(":") == dec.count(":") == 2
    shown.ui.rotate90.click()
    menus[0][1].trigger()
    assert shown.canvas.get_rotation() == 0
    QTest.mousePress(widget, right, pos=centre)
    QTest.mouseMove(widget, centre + QtCore.QPoint(60, 0))
    QTest.mouseRelease(widget, right, pos=centre + QtCore.QPoint(60, 0))
    QTest.mouseRelease(widget, right, pos=centre)  # a release without its press
    QTest.mouseClick(widget, QtCore.Qt.MouseButton.LeftButton, pos=centre)
    qtbot.wait(100)
    assert len(menus) == 1


def test_copy_the_cursors_position(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames[:1])
    clipboard = QtWidgets.QApplication.clipboard()
    clipboard.setText("before")
    shown.copy_position()  # the mouse was never on the image
    assert clipboard.text() == "before"
    shown.point_at(3.25, 4.0)
    shown.activateWindow()
    shown.canvas.get_widget().setFocus()
    qtbot.waitUntil(shown.canvas.get_widget().hasFocus, timeout=5000)
    qtbot.keyClick(shown.canvas.get_widget(), QtCore.Qt.Key.Key_C, QtCore.Qt.KeyboardModifier.ControlModifier)
    assert clipboard.text() == "3.25 4.00"  # no WCS: the pixel only
    name, ctrl_c = shown.ui.fileValue, (QtCore.Qt.Key.Key_C, QtCore.Qt.KeyboardModifier.ControlModifier)
    name.setFocus()
    name.setSelection(0, 6)  # with the mouse
    qtbot.keyClick(name, *ctrl_c)
    assert clipboard.text() == "frame0"  # the text selected
    shown.canvas.get_widget().setFocus()
    qtbot.keyClick(shown.canvas.get_widget(), *ctrl_c)
    assert clipboard.text() == "3.25 4.00" and not name.hasSelectedText()


def test_closing_stops_playing(qtbot: Any, frames: list[Path]) -> None:
    shown = _viewer(qtbot, frames)
    shown.player.play()
    shown.close()
    assert not shown.player.timer.isActive()


# ----- from the file tree ---------------------------------------------------------------


@pytest.fixture
def window(qtbot: Any) -> Iterator[MainWindow]:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    yield main
    if config.get("gui.theme") != settings.DEFAULT_THEME:
        settings.apply_theme(settings.DEFAULT_THEME)  # the application outlives the test


def _imported(window: MainWindow, qtbot: Any, paths: list[Path]) -> Any:
    dialog = window.import_files(paths)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    return window.files.groups()[-1]


def _viewers(window: MainWindow) -> list[Viewer]:
    return [sub.widget() for sub in window.ui.mdi.subWindowList() if isinstance(sub.widget(), Viewer)]


def test_display_selected_files_as_frames(window: MainWindow, qtbot: Any, frames: list[Path]) -> None:
    group = _imported(window, qtbot, frames)
    assert not window.files.display()  # nothing selected
    group.child(1).setSelected(True)
    group.child(3).setSelected(True)
    window.files.display_action.trigger()
    (shown,) = _viewers(window)
    assert shown.paths == [frames[1], frames[3]]
    assert window.ui.mdi.subWindowList()[0].windowTitle() == "Group 1 (2 frames)"
    window.ui.fileTree.clearSelection()
    group.setSelected(True)
    window.files.display()
    assert len(_viewers(window)) == 2 and _viewers(window)[1].paths == frames
    window.ui.fileTree.clearSelection()
    group.child(0).setSelected(True)
    window.files.display()
    assert window.ui.mdi.subWindowList()[2].windowTitle() == "frame0.fits"


def test_double_click_reuses_the_active_viewer(window: MainWindow, qtbot: Any, frames: list[Path],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    group = _imported(window, qtbot, frames)
    window.ui.fileTree.itemDoubleClicked.emit(group, 0)  # a group: nothing to show
    assert _viewers(window) == []
    window.ui.fileTree.itemDoubleClicked.emit(group.child(0), 0)
    window.ui.mdi.setActiveSubWindow(window.ui.mdi.subWindowList()[0])
    window.ui.fileTree.itemDoubleClicked.emit(group.child(2), 0)
    (shown,) = _viewers(window)
    assert shown.paths == [frames[2]] and window.ui.mdi.subWindowList()[0].windowTitle() == "frame2.fits"
    monkeypatch.setattr(QtWidgets.QApplication, "keyboardModifiers",
                        staticmethod(lambda: QtCore.Qt.KeyboardModifier.ShiftModifier))
    window.ui.fileTree.itemDoubleClicked.emit(group.child(3), 0)
    assert len(_viewers(window)) == 2


def test_mouse_pans_and_sets_contrast(qtbot: Any, solved: Path) -> None:
    """Through ginga's own event handling, as a real mouse would (its features start switched off)."""
    shown = _viewer(qtbot, [solved])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() < 1, timeout=5000)  # ginga has laid out its views
    widget = shown.canvas.get_widget()
    centre = widget.rect().center()
    settings = shown.canvas.get_settings()
    QTest.mousePress(widget, QtCore.Qt.MouseButton.RightButton, pos=centre)
    QTest.mouseMove(widget, centre + QtCore.QPoint(80, -50))
    QTest.mouseRelease(widget, QtCore.Qt.MouseButton.RightButton, pos=centre + QtCore.QPoint(80, -50))
    assert (settings.get("contrast"), settings.get("brightness")) != (0.5, 0.5)  # DS9-like: not the limits
    shown.reset_view()
    assert (settings.get("contrast"), settings.get("brightness")) == (0.5, 0.5)


@pytest.mark.parametrize("button", [QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.MiddleButton])
def test_a_quick_drag_keeps_up_with_the_mouse(qtbot: Any, solved: Path, button: Any) -> None:
    """ginga would leave out the moves that come while a redraw waits."""
    shown = _viewer(qtbot, [solved])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() < 1, timeout=5000)
    view, widget, types = shown.canvas, shown.canvas.get_widget(), QtCore.QEvent.Type
    start = QtCore.QPointF(40, 90)
    pixel = pytest.approx(_position(view, start), abs=1e-6)
    _send(widget, types.MouseButtonPress, start, button)
    for step in range(1, 21):  # no time for a redraw in between
        _send(widget, types.MouseMove, start + step * QtCore.QPointF(4, -3), QtCore.Qt.MouseButton.NoButton, button)
        assert _position(view, start + step * QtCore.QPointF(4, -3)) == pixel
    _send(widget, types.MouseButtonRelease, start + QtCore.QPointF(80, -60), button, QtCore.Qt.MouseButton.NoButton)
    qtbot.wait(60)
    assert _position(view, start + QtCore.QPointF(80, -60)) == pixel
    _send(widget, types.MouseMove, start)  # the button is up: the image stays
    assert _position(view, start + QtCore.QPointF(80, -60)) == pixel


def _turn(view: Any, units: int, keys: Any = QtCore.Qt.KeyboardModifier.NoModifier, place: Any = None,
          sideways: bool = False, fingers: tuple[int, int] | None = None) -> None:
    """Turn the wheel by ``units`` (120 are a notch), or move two ``fingers`` by so much on a touchpad."""
    widget, phases = view.get_widget(), QtCore.Qt.ScrollPhase
    place = QtCore.QPointF(widget.rect().center()) if place is None else place
    QtWidgets.QApplication.sendEvent(widget, QtGui.QWheelEvent(
        place, QtCore.QPointF(widget.mapToGlobal(place)), QtCore.QPoint(*(fingers or (0, 0))),
        QtCore.QPoint(units, 0) if sideways else QtCore.QPoint(0, units), QtCore.Qt.MouseButton.NoButton, keys,
        phases.ScrollUpdate if fingers else phases.NoScrollPhase, False))


@pytest.mark.parametrize("sideways", [False, True])  # macOS turns the wheel sideways with Shift
def test_the_wheel_with_shift_rotates(qtbot: Any, frames: list[Path], sideways: bool) -> None:
    """The key is the one of the wheel's event: the image need not have been clicked before."""
    shown = _viewer(qtbot, frames[:1])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() > 1, timeout=5000)
    scale = shown.canvas.get_scale()
    for units, angle in ((120, 5), (120, 10), (-120, 5), (-240, 355), (120, 0), (30, 0), (90, 5), (-120, 0)):
        _turn(shown.canvas, units, QtCore.Qt.KeyboardModifier.ShiftModifier, sideways=sideways)
        assert shown.canvas.get_rotation() == angle
    assert shown.canvas.get_scale() == pytest.approx(scale)  # fitted as before


@pytest.mark.parametrize("keys", [QtCore.Qt.KeyboardModifier.NoModifier, QtCore.Qt.KeyboardModifier.ControlModifier])
def test_every_notch_of_the_wheel_zooms_the_same(qtbot: Any, solved: Path, keys: Any) -> None:
    """The pixel under the mouse stays under it. At both ends, some of the image is left to see."""
    shown = _viewer(qtbot, [solved])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() < 1, timeout=5000)
    view = shown.canvas
    place = QtCore.QPointF(40.5, 90.25)  # between the pixels, as it can be on a scaled screen
    fitted, pixel = view.get_scale(), _position(view, place)
    for units, factor in ((120, 2 ** 0.5), (120, 2), (240, 4), (-480, 1), (-120, 2 ** -0.5), (30, 2 ** -0.375)):
        _turn(view, units, keys, place)
        assert view.get_scale() == pytest.approx(fitted * factor)
        assert _position(view, place) == pytest.approx(pixel, abs=1e-6)
    assert not shown.auto_fit
    lowest, highest = fitted / 10, view.get_window_size()[0] / 4  # four pixels of the image
    for units, end in ((120, highest), (-120, lowest)):
        for _ in range(50):
            _turn(view, units, keys, place)
        assert view.get_scale() == pytest.approx(end)
    for button, end in ((shown.ui.zoomIn, highest), (shown.ui.zoomOut, lowest)):
        for _ in range(20):
            button.click()
        assert view.get_scale() == pytest.approx(end)


def test_a_touchpad_pans_and_zooms(qtbot: Any, solved: Path) -> None:
    shown = _viewer(qtbot, [solved])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() < 1, timeout=5000)
    view, place, by = shown.canvas, QtCore.QPointF(40, 90), QtCore.QPointF(-12, 30)
    shown.canvas.rotate(30)
    scale, pixel = view.get_scale(), _position(view, place)
    _turn(view, 60, place=place, fingers=(-12, 30))  # the image goes with the fingers
    assert view.get_scale() == scale and _position(view, place + by) == pytest.approx(pixel, abs=1e-6)
    pixel = _position(view, place)
    _turn(view, 60, QtCore.Qt.KeyboardModifier.ControlModifier, place, fingers=(0, 30))
    assert view.get_scale() == pytest.approx(scale * 2 ** 0.25)
    assert _position(view, place) == pytest.approx(pixel, abs=1e-6)
    _send(view.get_widget(), QtCore.QEvent.Type.MouseMove, place)
    for state, factor in (("start", 1.0), ("move", 1.25), ("move", 1.6), ("stop", 1.0)):  # as ginga tells of a pinch
        view.make_ui_callback_viewer(view, "pinch", state, 0.0, factor)
    assert view.get_scale() == pytest.approx(scale * 2 ** 0.25 * 2)
    assert _position(view, place) == pytest.approx(pixel, abs=1e-6)


def test_nothing_to_zoom_in_an_empty_view(qtbot: Any, tmp_path: Path) -> None:
    shown = _viewer(qtbot, [tmp_path / "gone.fits"])
    scale = shown.canvas.get_scale()
    shown.ui.zoomIn.click()
    _turn(shown.canvas, 120)
    assert shown.canvas.get_scale() == scale and shown.auto_fit


def test_only_the_viewers_own_keys_work(qtbot: Any, frames: list[Path]) -> None:
    """ginga has more than 40 that change the image: a colon takes new limits for every frame from then on."""
    shown = _viewer(qtbot, frames[:1])
    qtbot.waitUntil(lambda: shown.panels.panner.get_scale() > 1, timeout=5000)
    widget = shown.canvas.get_widget()
    shown.activateWindow()
    QTest.mouseClick(widget, QtCore.Qt.MouseButton.LeftButton, pos=widget.rect().center())
    qtbot.waitUntil(widget.hasFocus, timeout=5000)

    def state() -> str:
        return str((shown.canvas.get_settings().get_dict(), shown.canvas.get_bindmap().current_mode()))

    before, keys = state(), QtCore.Qt.Key
    for key in sorted(set(string.printable) - set(string.whitespace) - set("bB+=-")):
        qtbot.keyClick(widget, key)
    for name in ("Up", "Down", "PageUp", "PageDown", "End", "Insert", "Delete", "Escape", "Return", "F1", "F5"):
        qtbot.keyClick(widget, getattr(keys, f"Key_{name}"))
    assert state() == before
    scale = shown.canvas.get_scale()
    for key, factor in (("+", 2), ("=", 4), ("-", 2), ("-", 1)):  # as "in" and "out"
        qtbot.keyClick(widget, key)
        assert shown.canvas.get_scale() == pytest.approx(scale * factor)


def test_square_view_fits_until_the_user_zooms(qtbot: Any, solved: Path) -> None:
    shown = _viewer(qtbot, [solved])
    shown.resize(640, 860)
    widget = shown.canvas.get_widget()
    side = max(shown.frame.data.shape)
    qtbot.waitUntil(lambda: shown.canvas.get_scale() == pytest.approx(  # fitted, not 1:1
        widget.width() * widget.devicePixelRatioF() / side, rel=0.01), timeout=5000)
    assert widget.width() == widget.height() > 0  # square
    fitted = shown.canvas.get_scale()
    shown.resize(640, 700)  # shorter: a smaller square, refitted
    qtbot.waitUntil(lambda: shown.canvas.get_scale() < fitted, timeout=5000)
    assert shown.auto_fit
    shown.ui.zoomIn.click()  # the user zooms: no more automatic fit
    assert not shown.auto_fit
    zoomed = shown.canvas.get_scale()
    shown.resize(640, 860)
    qtbot.wait(100)
    assert shown.canvas.get_scale() == pytest.approx(zoomed)
    shown.ui.fit.click()
    assert shown.auto_fit and shown.canvas.get_scale() < zoomed
    shown.ui.oneToOne.click()
    shown.reset_view()
    assert shown.auto_fit


# ----- the buttons and the values at the normal size ----------------------------------------


# ----- the pixels of the screen (these run at 150 % too, see test_scaled_screen.py) -----


def _picture(view: Any) -> Any:
    """Return what the view shows, as grey values: one for each pixel of the screen."""
    view.redraw_now(whence=0)
    image = view.get_widget().grab().toImage().convertToFormat(QtGui.QImage.Format.Format_Grayscale8)
    return np.array(image.constBits()).reshape(image.height(), image.bytesPerLine())[:, :image.width()].astype(int)


def _seen_at(view: Any) -> QtCore.QPointF:
    """Return where the view shows the one white pixel of its image, as the mouse would point at it."""
    rows, columns = np.nonzero(_picture(view) > 250)
    ratio = view.get_widget().devicePixelRatioF()
    return QtCore.QPointF((columns.min() + columns.max() + 1) / 2 / ratio, (rows.min() + rows.max() + 1) / 2 / ratio)


def _send(widget: QtWidgets.QWidget, kind: Any, place: QtCore.QPointF, button: Any = None, down: Any = None) -> None:
    """Send a mouse event to ``place``, which may be between two whole numbers, as on a scaled screen.

    ``down`` are the buttons down after it: ``button`` when it is not given.
    """
    button = button or QtCore.Qt.MouseButton.NoButton
    QtWidgets.QApplication.sendEvent(widget, QtGui.QMouseEvent(
        kind, place, QtCore.QPointF(widget.mapToGlobal(place)), button, button if down is None else down,
        QtCore.Qt.KeyboardModifier.NoModifier))


def test_one_to_one_gives_each_pixel_of_the_image_one_of_the_screen(qtbot: Any, tmp_path: Path) -> None:
    path = tmp_path / "board.fits"
    rows, columns = np.indices((900, 900))
    fits.PrimaryHDU(((rows + columns) % 2 * 1000).astype(np.float32)).writeto(path)  # no two neighbours are the same
    shown = _viewer(qtbot, [path])
    shown.limit_buttons["minmax"].click()
    shown.ui.oneToOne.click()
    widget = shown.canvas.get_widget()
    picture = _picture(shown.canvas)
    assert min(picture.shape) >= int(widget.width() * widget.devicePixelRatioF()) > 100
    assert np.all(np.abs(np.diff(picture, axis=0)) > 200) and np.all(np.abs(np.diff(picture, axis=1)) > 200)
    assert shown.ui.viewValue.text().startswith("Zoom 1 ")


def test_the_mouse_is_on_the_pixel_seen_there(qtbot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every place of the mouse, checked against a picture of the window and not against ginga's own numbers."""
    path, types, left = tmp_path / "one.fits", QtCore.QEvent.Type, QtCore.Qt.MouseButton.LeftButton
    data = np.zeros((60, 60), dtype=np.float32)
    data[17, 41] = 1000
    fits.PrimaryHDU(data).writeto(path)
    shown = _viewer(qtbot, [path])
    shown.resize(640, 860)
    shown.limit_buttons["minmax"].click()
    panner = shown.panels.panner
    qtbot.waitUntil(lambda: shown.canvas.get_scale() > 6 and panner.get_scale() > 1, timeout=5000)  # fitted
    view, widget = shown.canvas, shown.canvas.get_widget()
    there = pytest.approx((41, 17), abs=2 / view.get_scale())  # ginga draws a pixel up to 2 of the screen off
    place = _seen_at(view)
    _send(widget, types.MouseMove, place)
    assert shown.pointer == there and shown.ui.valueValue.text() == "1000"
    menus: list[Any] = []
    monkeypatch.setattr(shown, "show_menu", lambda menu, position: menus.append(menu.actions()))
    for kind in (types.MouseButtonPress, types.MouseButtonRelease):
        _send(widget, kind, place, QtCore.Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: len(menus) == 1, timeout=5000)
    menus[0][2].trigger()  # Copy position
    assert tuple(float(number) for number in QtWidgets.QApplication.clipboard().text().split()) == there
    _turn(view, 120, place=place)  # zooms at the mouse: the pixel stays there
    assert not shown.auto_fit and (_seen_at(view) - place).manhattanLength() < 4
    small = _seen_at(shown.panels.panner)
    _send(shown.panels.panner.get_widget(), types.MouseButtonPress, small, left)
    assert view.get_pan()[:2] == pytest.approx((41, 17), abs=2 / shown.panels.panner.get_scale())
    picker = MarkPicker("Test", shown)
    picker.start(shown)
    qtbot.wait(100)  # the bar over the image has moved it
    place = _seen_at(view)
    for kind in (types.MouseButtonPress, types.MouseButtonRelease, types.MouseButtonDblClick, types.MouseButtonRelease):
        _send(widget, kind, place, left)
    assert len(picker.points) == 1 and picker.points[0] == there


@pytest.fixture
def wide_font(qapp: QtWidgets.QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """DejaVu Sans, from matplotlib: wider than most, and the same on every system (a CI machine may have no fonts).

    The values get DejaVu Sans Mono by its name: "monospace" is another font on some systems, and none on others.
    With full hinting, each letter is as wide as on Windows: a whole number of pixels.
    """
    usual, folder = qapp.font(), Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    added = [QtGui.QFontDatabase.addApplicationFont(str(folder / name))
             for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSansMono.ttf")]
    assert -1 not in added
    font = QtGui.QFont("DejaVu Sans")
    font.setHintingPreference(QtGui.QFont.HintingPreference.PreferFullHinting)
    qapp.setFont(font)
    monkeypatch.setattr(style, "STYLE_SHEET", style.STYLE_SHEET.replace("monospace", "DejaVu Sans Mono"))
    yield
    qapp.setFont(usual)
    for number in added:
        QtGui.QFontDatabase.removeApplicationFont(number)


@pytest.fixture(params=[1000, 800])
def normal(request: pytest.FixtureRequest, window: MainWindow, qtbot: Any) -> tuple[MainWindow, QtCore.QSize]:
    """The main window, and the size of a new viewer in it: 640 x 860, or less in the window as MYRaf opens it."""
    window.resize(1280, request.param)
    qtbot.waitUntil(lambda: window.height() == request.param and window.ui.mdi.height() > 600, timeout=5000)
    return window, QtCore.QSize(640, min(860, window.ui.mdi.viewport().height()))


def _go_through_groups(shown: Viewer) -> tuple[dict[str, list[str]], set[tuple[int, ...]]]:
    """Open each group on offer; return its buttons that are too narrow for their text, and where the image was."""
    cut, places, image = {}, set(), shown.canvas.get_widget()
    for tab in shown.groups:
        if tab.isVisible() and tab.isEnabled():
            tab.click()
            QtWidgets.QApplication.processEvents()  # lays the group's page out
            buttons = [button for button in shown.findChildren(QtWidgets.QAbstractButton) if button.isVisible()]
            cut[tab.text()] = [f"{button.text()}: {button.width()} of {button.sizeHint().width()}"
                               for button in buttons if button.width() < button.sizeHint().width()]
            places.add((*image.mapTo(shown, QtCore.QPoint()).toTuple(), *image.size().toTuple()))
    return cut, places


def test_every_button_can_be_read_at_the_normal_size(wide_font: None, normal: tuple[MainWindow, QtCore.QSize],
                                                     qtbot: Any, frames: list[Path]) -> None:
    window, size = normal
    shown = window.display(frames, "frames")
    (sub,) = window.ui.mdi.subWindowList()
    assert sub.size() == size
    cut, places = _go_through_groups(shown)
    assert cut == {"frame": [], "zoom": [], "scale": [], "color": []}
    ((_, _, width, height),) = places  # the image does not move when another group is chosen
    assert width == height
    fitted = width * shown.devicePixelRatioF() / 30  # the frames are 30 pixels wide
    qtbot.waitUntil(lambda: shown.canvas.get_scale() == pytest.approx(fitted, rel=0.01), timeout=5000)
    MarkPicker("Photometry", shown).start(shown)  # the region group is there while picking
    cut, places = _go_through_groups(shown)
    assert cut == {"frame": [], "zoom": [], "scale": [], "color": [], "region": []} and len(places) == 1
    cut, places = _go_through_groups(window.compare(*frames[:2]))
    assert cut == {"compare": [], "zoom": [], "scale": [], "color": []} and len(places) == 1


def _seen(label: ElidedLabel) -> str:
    """Return the text as it is seen, with "…" for what there is no room for."""
    return QtWidgets.QLabel.text(label)


def test_a_long_text_loses_its_middle(qtbot: Any) -> None:
    label = ElidedLabel()
    qtbot.addWidget(label)
    label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    label.show()
    name = "".join(chr(ord("a") + index % 26) for index in range(100)) + "0123.fits"

    def give(letters: int, text: str) -> str:
        label.setText(text)
        label.resize(label.fontMetrics().horizontalAdvance("m") * letters, 20)
        assert label.text() == text and label.fontMetrics().horizontalAdvance(_seen(label)) <= label.width()
        return _seen(label)

    assert give(300, name) == name and give(300, "") == ""
    start, end = give(20, name).split("…")
    assert name.startswith(start) and name.endswith(end) and len(end) > 9 and abs(len(start) - len(end)) <= 1
    assert give(300, name) == name  # there is room again
    assert give(300, "<b>name</b>") == "<b>name</b>" and label.textFormat() == QtCore.Qt.TextFormat.PlainText
    for names in ((name, name[::-1]), ("dark.fits", name), (name, "dark.fits")):  # each on its own
        seen = give(30, " | ".join(names)).split(" | ")
        assert [one == whole for one, whole in zip(seen, names, strict=True)] == [len(whole) < 30 for whole in names]
        assert all(one[0] == whole[0] and one[-1] == whole[-1] for one, whole in zip(seen, names, strict=True))
        assert sum(len(one) for one in seen) > 25
    label.setText(name)
    label.resize(1, 20)
    assert _seen(label) == "…"  # as short as it gets


def test_a_text_without_its_middle_is_copied_whole(qtbot: Any) -> None:
    label, clipboard = ElidedLabel(), QtWidgets.QApplication.clipboard()
    qtbot.addWidget(label)
    label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    label.show()
    text = "first_" + "a" * 90 + "_0123.fits | second_" + "b" * 90 + "_0456.fits"
    label.setText(text)
    label.resize(300, 20)
    seen = _seen(label)
    assert seen.count("…") == 2
    label.select_all()
    label.copy()
    assert clipboard.text() == text
    for start, end in ((0, 5), (seen.index("…") + 1, seen.index(" |")), (seen.index("|") + 2, len(seen))):
        label.setSelection(start, end - start)
        whole = seen[start:end] if "…" not in seen[start:end] else text[text.index("|") + 2:]
        assert label.selectedText() == whole and whole in text
    label.setSelection(seen.index("…"), 1)  # what it stands for
    assert set(label.selectedText()) == {"a"} and len(label.selectedText()) > 50
    label.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Mouse, QtCore.QPoint(3, 3),
                                                   label.mapToGlobal(QtCore.QPoint(3, 3))))
    (menu,) = label.findChildren(QtWidgets.QMenu)
    assert [action.text() for action in menu.actions()] == ["Copy", "Select all"]
    menu.actions()[1].trigger()
    menu.actions()[0].trigger()
    menu.close()
    assert clipboard.text() == text


def _cut_values(shown: Viewer) -> list[str]:
    """Return the values at the top that are too narrow for their text."""
    QtWidgets.QApplication.processEvents()  # lays them out
    names = ("file", "object", "value", "wcs", "image", "view", "frame")
    values = [value for name in names if (value := getattr(shown.ui, f"{name}Value")).isVisible()]
    assert {QtGui.QFontInfo(value.font()).family() for value in values} == {"DejaVu Sans Mono"}
    return [f"{value.text()}: {value.width()} of {value.sizeHint().width()}" for value in values
            if value.width() < value.sizeHint().width()]


def _fill_lines(shown: Viewer, qtbot: Any) -> None:
    """Give the lines at the top long texts."""
    shown.rotate(-175)
    shown.ui.flipX.click()
    shown.ui.flipY.click()

    def zoomed() -> bool:
        shown.canvas.scale_to(0.0536, 0.0536)  # once more, if the new window was fitted since
        return shown.ui.viewValue.text() == "Zoom 0.0536  Angle -175° flip xy"

    qtbot.waitUntil(zoomed, timeout=5000)


def test_every_value_can_be_read_at_the_normal_size(wide_font: None, normal: tuple[MainWindow, QtCore.QSize],
                                                    qtbot: Any, small_header: fits.Header, tmp_path: Path) -> None:
    window, size = normal
    paths = [tmp_path / f"a_file_name_of_35_letters_{index:04d}.fits" for index in range(12)]
    for path in paths:
        fits.PrimaryHDU(np.zeros((20, 30)), small_header).writeto(path)
    shown = window.display(paths, "frames")
    (sub,) = window.ui.mdi.subWindowList()
    assert sub.size() == size
    shown.ui.last.click()
    _fill_lines(shown, qtbot)
    shown.point_at(3.0, 4.0)
    assert shown.ui.frameValue.text() == "12/12" and shown.ui.wcsValue.text() == "α 00:40:00.03  δ +20:00:00.0"
    assert _cut_values(shown) == []
    shown.point_at(4095.5, 4095.5)  # as in a large image
    assert _cut_values(shown) == []
    top, panner = shown.ui.info.geometry(), shown.ui.pannerHost.geometry()
    assert top.bottom() == panner.bottom()  # the lines fit beside the panner, so they take no height from the image
    least = shown.minimumSizeHint().width()
    for value in (shown.ui.fileValue, shown.ui.objectValue):  # too long for any viewer, which gets no wider
        value.setText("start" + "a" * 200 + "0001.fits")
        QtWidgets.QApplication.processEvents()
        text = _seen(value)
        assert text.startswith("starta") and text.endswith("a0001.fits") and text.count("…") == 1 and len(text) > 30
        assert value.width() - 10 < value.fontMetrics().horizontalAdvance(text) <= value.width()
    assert len(_cut_values(shown)) == 2 and shown.minimumSizeHint().width() == least <= shown.width()
    both = window.compare(*paths[:2])
    both.point_at(3.0, 4.0)
    assert both.ui.fileValue.text() == f"{paths[0].name} | {paths[1].name}" and _cut_values(both) == []


# ----- small viewers ------------------------------------------------------------------

EVERYTHING = ["panner", "magnifier", "lines", "buttons"]


def _parts(shown: Viewer) -> list[str]:
    """Return which parts are seen besides the image and the colour bar, which always are."""
    ui = shown.ui
    assert all(view.get_widget().isVisible() for view in shown.canvases[:2]) and ui.colorbarHost.isVisible()
    parts = (ui.pannerHost, ui.magnifierHost, ui.infoHost, ui.buttonsHost)
    return [name for name, part in zip(EVERYTHING, parts, strict=True) if part.isVisible()]


def _shown(qtbot: Any, frames: list[Path], kind: str) -> Viewer:
    """Return a viewer that shows everything: with several ``"frames"``, while ``"picking"``, or a ``"compare"``.

    It has MYRaf's look when the test has made MYRaf's window, too.
    """
    shown = CompareViewer(*frames[:2]) if kind == "compare" else Viewer(frames)
    qtbot.addWidget(shown)
    shown.resize(900, 860)
    shown.show()
    if kind == "picking":
        MarkPicker("Photometry", shown).start(shown)
    assert _parts(shown) == EVERYTHING
    return shown


@pytest.mark.parametrize("kind", ["frames", "picking", "compare"])
def test_a_smaller_viewer_leaves_parts_out_step_by_step(wide_font: None, window: MainWindow, qtbot: Any,
                                                        frames: list[Path], kind: str) -> None:
    """First the panner and the magnifier, then the lines, then the buttons. They come back at the same sizes."""
    shown = _shown(qtbot, frames, kind)
    image, images = shown.canvas.get_widget(), 2 if kind == "compare" else 1
    for sizes in [(700, height) for height in range(860, 280, -10)], [(width, 860) for width in range(700, 320, -10)]:
        seen = {}
        for size in sizes:
            shown.resize(*size)
            assert shown.size().toTuple() == size
            seen[size] = _parts(shown)
            assert image.width() == image.height()
            assert not seen[size] or image.width() >= min(room.IMAGE, size[0] // images - 20)
        steps = [parts for parts, _ in itertools.groupby(seen.values())]
        assert steps[:2] == [EVERYTHING, ["lines", "buttons"]] and steps[-1] == []
        assert all(set(after) < set(before) for before, after in itertools.pairwise(steps))
        assert sizes[0][1] == sizes[1][1] or steps == [EVERYTHING, ["lines", "buttons"], ["buttons"], []]
        for size in reversed(sizes):
            shown.resize(*size)
            assert _parts(shown) == seen[size]


@pytest.mark.parametrize("kind", ["frames", "picking", "compare"])
def test_every_text_can_be_read_in_every_step(wide_font: None, window: MainWindow, qtbot: Any,
                                              small_header: fits.Header, tmp_path: Path, kind: str) -> None:
    paths = [tmp_path / f"{index}.fits" for index in range(12)]
    for path in paths:
        fits.PrimaryHDU(np.zeros((20, 30)), small_header).writeto(path)
    shown = _shown(qtbot, paths, kind)
    _fill_lines(shown, qtbot)
    shown.ui.last.click()
    seen, images = [], 2 if kind == "compare" else 1
    for step in room.STEPS:
        least = shown.room.size_for(step, room.IMAGE)
        side = min(room.IMAGE, least.shrunkBy(shown.ui.layout.contentsMargins()).width() // images)
        shown.resize(shown.room.size_for(step, side - 1))
        assert shown.room.parts != step  # one pixel less than it needs
        shown.resize(shown.room.size_for(step, side))
        assert shown.room.parts != step or shown.canvas.get_widget().parentWidget().height() == side
        for place in ((3.0, 4.0), (4095.5, 4095.5)):
            shown.point_at(*place)
            assert not shown.ui.infoHost.isVisible() or _cut_values(shown) == []
        cut, places = _go_through_groups(shown)
        assert len(cut) > 2 and not any(cut.values()) and len(places) == 1  # the image does not move
        seen.append(shown.room.parts)
    assert {parts.narrow for parts in seen} == {0, 1, 2} and {parts.columns for parts in seen} == {0, 1, 2}


def test_two_columns_of_values_stay_in_their_places(wide_font: None, window: MainWindow, qtbot: Any,
                                                    frames: list[Path]) -> None:
    shown = _shown(qtbot, frames, "frames")
    shown.resize(700, 520)
    assert _parts(shown) == ["lines", "buttons"]
    places = set()
    for position in ((0.0, 0.0), (4095.5, 4095.5), (12.0, 7.0)):
        shown.point_at(*position)
        QtWidgets.QApplication.processEvents()
        places.add((shown.ui.imageValue.pos().toTuple(), shown.ui.valueValue.pos().toTuple()))
    assert len(places) == 1


@pytest.mark.parametrize("opened", ["large", "small"])
def test_what_was_left_out_is_up_to_date_when_it_comes_back(qtbot: Any, frames: list[Path], opened: str) -> None:
    always_large = _viewer(qtbot, frames)
    shown = Viewer(frames)
    qtbot.addWidget(shown)
    if opened == "large":
        shown.resize(always_large.size())
        shown.show()
        qtbot.waitUntil(lambda: shown.panels.panner.get_scale() > 1, timeout=5000)
    shown.resize(300, 300)
    shown.show()
    assert _parts(shown) == []
    for one in (shown, always_large):
        one.step(2)
        one.set_color_map("heat")
        one.rotate(90)
        one.ui.flipX.click()
        one.show_group(3)
        one.point_at(5.0, 6.0, one.canvas)
    qtbot.wait(100)  # it is drawn small, too
    shown.resize(always_large.size())
    assert _parts(shown) == EVERYTHING and shown.ui.buttons.currentWidget() is shown.ui.colorPage
    for part in ("infoHost", "buttonsHost", "canvasHost", "colorbarHost"):  # the first has the panner and magnifier
        qtbot.waitUntil(lambda: getattr(shown.ui, part).grab().toImage() == getattr(
            always_large.ui, part).grab().toImage(), timeout=5000)


def test_the_keys_work_in_a_small_viewer(qtbot: Any, frames: list[Path]) -> None:
    """Also when the field that has the focus is left out."""
    shown = _viewer(qtbot, frames)
    shown.activateWindow()
    shown.ui.fps.setFocus()
    qtbot.waitUntil(shown.ui.fps.hasFocus, timeout=5000)
    shown.resize(300, 300)
    focus, keys = QtWidgets.QApplication.focusWidget(), QtCore.Qt.Key
    assert _parts(shown) == [] and focus.isVisible() and shown.isAncestorOf(focus)
    for key, index in ((keys.Key_Right, 1), (keys.Key_Right, 2), (keys.Key_Left, 1)):
        qtbot.keyClick(focus, key)
        assert shown.index == index
    for key, what in ((keys.Key_Space, "play"), (keys.Key_B, "blink")):
        qtbot.keyClick(focus, key)
        assert shown.player.running == what
        qtbot.keyClick(focus, key)
        assert shown.player.running == ""
    qtbot.wait(100)  # the first fit is over
    scale = shown.canvas.get_scale()
    qtbot.keyClick(focus, "+")
    assert shown.canvas.get_scale() == pytest.approx(2 * scale)
    qtbot.keyClick(focus, keys.Key_Home)
    assert shown.canvas.get_scale() == pytest.approx(scale)


@pytest.mark.parametrize(("count", "parts", "side"), [(2, ["lines", "buttons"], 430), (4, [], 250), (6, [], 250)])
def test_tiled_viewers_show_large_images(wide_font: None, window: MainWindow, qtbot: Any, frames: list[Path],
                                         count: int, parts: list[str], side: int) -> None:
    """In the window as MYRaf opens it."""
    window.resize(1280, 800)
    qtbot.waitUntil(lambda: window.ui.mdi.viewport().width() > 900, timeout=5000)
    shown = [window.display(frames, str(number)) for number in range(count)]
    window.tile()
    assert window.size().toTuple() == (1280, 800)
    assert not window.ui.mdi.horizontalScrollBar().isVisible() and not window.ui.mdi.verticalScrollBar().isVisible()
    for one in shown:
        assert _parts(one) == parts and one.canvas.get_widget().width() >= side
        MarkPicker("Photometry", one).start(one)
        assert _parts(one) == parts


@pytest.mark.parametrize("kind", ["frames", "compare"])
def test_the_smallest_viewer_has_room_for_picking(window: MainWindow, qtbot: Any, frames: list[Path],
                                                  kind: str) -> None:
    shown = _shown(qtbot, frames, kind)
    if kind == "compare":
        two = shown.minimumSizeHint()
        shown.ui.difference.click()
        assert shown.minimumSizeHint().width() > two.width() + room.SMALLEST  # a third image
    least = shown.minimumSizeHint()
    shown.resize(least)
    MarkPicker("Photometry", shown).start(shown)
    assert _parts(shown) == [] and shown.minimumSizeHint() == least
    above, *below = (part.geometry() for part in (shown.ui.pickBar, shown.ui.canvasHost, shown.ui.colorbarHost))
    for part in below:
        assert above.bottom() < part.top()
        above = part
    assert above.bottom() < shown.height()
    assert all(view.get_widget().width() >= room.SMALLEST for view in shown.canvases)
    shown.ui.pickDone.click()
    assert shown.picker is None and not shown.ui.pickBar.isVisible()


def test_another_theme_gives_the_parts_other_sizes(wide_font: None, window: MainWindow, qtbot: Any,
                                                   frames: list[Path]) -> None:
    window.resize(1280, 1000)
    seen, hidden = [], [window.display(frames, "hidden") for _ in range(5)]
    for theme in ("flat-dark", "nord", "flat-light"):
        for width, one in zip((640, 600, 560, 520, 480), hidden, strict=True):
            one.parentWidget().resize(width, 700)
            one.parentWidget().hide()  # as in another tab
        config.set("gui.theme", theme)
        window.apply_theme()
        for one in hidden:
            one.parentWidget().show()
            new = window.display(frames, "new")
            new.parentWidget().resize(one.parentWidget().size())
            assert one.room.parts == new.room.parts and one.sizeHint() == new.sizeHint()
            new.parentWidget().close()
        seen.append([one.room.parts for one in hidden])
    assert seen[0] == seen[2] != seen[1]


def test_a_new_viewer_shows_everything_also_with_a_large_font(wide_font: None, window: MainWindow, qtbot: Any,
                                                              frames: list[Path]) -> None:
    config.set("gui.theme", "nord")  # it has the font of the system, and the flat ones have a size of their own
    font = QtWidgets.QApplication.font()
    font.setPointSize(14)
    QtWidgets.QApplication.setFont(font)
    window.apply_theme()
    window.resize(1280, 1000)
    qtbot.waitUntil(lambda: window.ui.mdi.viewport().height() > 860, timeout=5000)
    shown = window.display(frames, "frames")
    assert _parts(shown) == EVERYTHING and shown.parentWidget().width() > 640
