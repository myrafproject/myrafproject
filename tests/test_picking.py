"""Phase 7b: picking on the image: marks and the rectangle in the viewer, and the form's list of positions."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.table import MaskedColumn, QTable, Table

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.compare import CompareViewer  # noqa: E402
from myrafgui.forms.statistics import StatisticsForm  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.picking import MarkPicker, RectanglePicker  # noqa: E402
from myrafgui.positions import parse_positions, table_points  # noqa: E402
from myrafgui.viewer import Viewer  # noqa: E402
from myraflib.positions import celestial_wcs, nearest_star  # noqa: E402
from myraflib.fits import Fits  # noqa: E402

LEFT, RIGHT = QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.RightButton
STARS = [(12.3, 20.6), (40.0, 15.0), (30.5, 44.25)]


def _sky(shape: tuple[int, int] = (60, 60), stars: list[tuple[float, float]] = STARS) -> Any:
    """Noise around 100 and one star of FWHM 3 at each position."""
    rows, columns = np.indices(shape)
    data = np.random.default_rng(1).normal(100, 2, shape)
    for x, y in stars:
        data += 500 * np.exp(-((columns - x) ** 2 + (rows - y) ** 2) / (2 * 1.27 ** 2))
    return data.astype(np.float32)


@pytest.fixture
def stars(tmp_path: Path) -> Path:
    """Three stars, with a WCS."""
    header = fits.Header({"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRPIX1": 30.0, "CRPIX2": 30.0, "CRVAL1": 10.0,
                          "CRVAL2": 20.0, "CDELT1": -0.001, "CDELT2": 0.001})
    path = tmp_path / "stars.fits"
    fits.PrimaryHDU(_sky(), header).writeto(path)
    return path


@pytest.fixture
def window(qtbot: Any) -> MainWindow:
    made = app.create_window()
    qtbot.addWidget(made)
    made.show()
    return made


def _viewer(qtbot: Any, *paths: Path, kind: Any = Viewer) -> Any:
    shown = kind(*paths) if kind is CompareViewer else kind(list(paths))
    qtbot.addWidget(shown)
    shown.resize(960 if kind is CompareViewer else 640, 860)
    shown.show()
    _settle(qtbot, shown)
    return shown


def _settle(qtbot: Any, shown: Viewer) -> None:
    """Wait until the image is fitted to the canvas as it is now."""
    def fitted() -> bool:
        widget = shown.canvas.get_widget()
        assert shown.frame is not None
        side = max(shown.frame.data.shape)
        return bool(shown.canvas.get_scale() == pytest.approx(widget.width() * widget.devicePixelRatioF() / side,
                                                              rel=0.01))
    qtbot.waitUntil(fitted, timeout=5000)


def _picking(qtbot: Any, path: Path, kind: Any = MarkPicker) -> tuple[Viewer, Any]:
    shown = _viewer(qtbot, path)
    picker = kind("Test", shown)
    picker.start(shown)
    _settle(qtbot, shown)
    return shown, picker


def _at(view: Any, x: float, y: float) -> QtCore.QPoint:
    """Where the image position ``(x, y)`` is on the view's widget."""
    ratio = view.get_widget().devicePixelRatioF()  # ginga counts in the pixels of the screen
    place = view.get_canvas_xy(x, y)
    return QtCore.QPoint(round(place[0] / ratio), round(place[1] / ratio))


def _click(view: Any, x: float, y: float) -> None:
    QTest.mouseClick(view.get_widget(), LEFT, pos=_at(view, x, y))


def _double_click(view: Any, x: float, y: float) -> None:
    """The four events of a real double-click."""
    widget, place = view.get_widget(), _at(view, x, y)
    QTest.mouseClick(widget, LEFT, pos=place)
    QTest.mouseDClick(widget, LEFT, pos=place)


def _drag(view: Any, start: tuple[float, float], *stops: tuple[float, float]) -> None:
    widget = view.get_widget()
    QTest.mousePress(widget, LEFT, pos=_at(view, *start))
    places = [_at(view, *stop) for stop in stops]  # before the image pans under the mouse
    for place in places:
        event = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseMove, QtCore.QPointF(place),
                                  QtCore.QPointF(widget.mapToGlobal(place)), QtCore.Qt.MouseButton.NoButton, LEFT,
                                  QtCore.Qt.KeyboardModifier.NoModifier)
        QtWidgets.QApplication.sendEvent(widget, event)
    QTest.mouseRelease(widget, LEFT, pos=places[-1])


def _send_mouse(widget: Any, places: tuple[QtCore.QPoint, QtCore.QPoint, QtCore.QPoint]) -> None:
    """Press the left button at the first place, move to the second, release it at the third."""
    types, none = QtCore.QEvent.Type, QtCore.Qt.MouseButton.NoButton
    for kind, place, button, down in ((types.MouseButtonPress, places[0], LEFT, LEFT),
                                      (types.MouseMove, places[1], none, LEFT),
                                      (types.MouseButtonRelease, places[2], LEFT, none)):
        QtWidgets.QApplication.sendEvent(widget, QtGui.QMouseEvent(
            kind, QtCore.QPointF(place), QtCore.QPointF(widget.mapToGlobal(place)), button, down,
            QtCore.Qt.KeyboardModifier.NoModifier))


def _key(qtbot: Any, shown: Viewer, key: Any, modifier: Any = QtCore.Qt.KeyboardModifier.NoModifier) -> None:
    widget = shown.canvas.get_widget()
    shown.window().activateWindow()
    widget.setFocus()
    qtbot.waitUntil(widget.hasFocus, timeout=5000)
    qtbot.keyClick(widget, key, modifier)


def _near(points: Any, expected: Any, within: float = 0.15) -> bool:
    return np.asarray(points).shape == np.asarray(expected).shape and bool(
        np.all(np.abs(np.asarray(points) - np.asarray(expected)) <= within))


def _messages(window: MainWindow) -> str:
    from myrafgui.widgets import Toaster

    return "\n".join(toaster.label.text() for toaster in window.ui.mdi.findChildren(Toaster))


# ----- marks ------------------------------------------------------------------------------


def test_picking_is_a_mode(qtbot: Any, stars: Path) -> None:
    shown = _viewer(qtbot, stars)
    _double_click(shown.canvas, 10, 10)
    assert shown.picker is None and not shown.ui.pickBar.isVisible() and not shown.ui.groupRegion.isEnabled()
    assert shown.ui.buttons.currentWidget() is shown.ui.scalePage
    picker = MarkPicker("Photometry", shown)
    picker.start(shown)
    assert shown.ui.pickBar.isVisible() and shown.ui.buttons.currentWidget() is shown.ui.regionPage
    assert shown.ui.pickLabel.text().startswith("Photometry · 0 marks · double-click adds")
    assert picker.path == stars and picker.wcs is not None
    shown.ui.pickDone.click()
    assert shown.picker is None and picker.viewer is None and not shown.ui.pickBar.isVisible()
    assert shown.ui.buttons.currentWidget() is shown.ui.scalePage and not shown.ui.groupRegion.isEnabled()
    _double_click(shown.canvas, 10, 10)
    assert picker.points == [] and picker.path == stars  # the image is remembered


def test_add_select_and_remove(qtbot: Any, stars: Path) -> None:
    shown, picker = _picking(qtbot, stars)
    view = shown.canvas
    for place in ((10, 10), (30, 20), (50, 50)):
        _double_click(view, *place)
    assert _near(picker.points, [(10, 10), (30, 20), (50, 50)]) and picker.selected == set()
    assert shown.ui.pickLabel.text().startswith("Test · 3 marks · ")
    _click(view, 30, 20)
    _click(view, 50, 50)
    assert picker.selected == {1, 2} and "3 marks, 2 selected" in shown.ui.pickLabel.text()
    _click(view, 50, 50)
    assert picker.selected == {1}  # a selected mark: no longer
    _double_click(view, 10, 10)  # on a mark: nothing is added
    assert len(picker.points) == 3 and picker.selected == {0, 1}
    _click(view, 40, 40)
    assert picker.selected == set()  # empty sky
    _click(view, 30, 20)
    _key(qtbot, shown, QtCore.Qt.Key.Key_Delete)
    assert _near(picker.points, [(10, 10), (50, 50)]) and picker.selected == set()
    _key(qtbot, shown, QtCore.Qt.Key.Key_A, QtCore.Qt.KeyboardModifier.ControlModifier)
    assert picker.selected == {0, 1}
    _key(qtbot, shown, QtCore.Qt.Key.Key_Backspace)
    assert picker.points == []
    _key(qtbot, shown, QtCore.Qt.Key.Key_Z, QtCore.Qt.KeyboardModifier.ControlModifier)
    assert _near(picker.points, [(10, 10), (50, 50)]) and picker.selected == {0, 1}
    for _ in range(4):
        picker.undo()
    assert picker.points == [] and not picker.undo_action.isEnabled()
    picker.undo()  # nothing left: nothing happens


def test_a_click_beside_a_mark_still_means_it(qtbot: Any, stars: Path) -> None:
    """Up to 10 of Qt's units away, whatever the zoom and the scale of the screen."""
    shown, picker = _picking(qtbot, stars)
    picker.add([(30, 20)])
    for zoom in (1, 3):
        shown.zoom(zoom)
        for away, meant in ((8, {0}), (13, set())):
            place = _at(shown.canvas, 30, 20) + QtCore.QPoint(away, 0)
            QTest.mouseClick(shown.canvas.get_widget(), LEFT, pos=place)
            assert picker.selected == meant
            picker.deselect()


def test_escape_clears_the_selection_then_ends(qtbot: Any, stars: Path) -> None:
    shown, picker = _picking(qtbot, stars)
    picker.add([(10, 10)])
    picker.select_all()
    _key(qtbot, shown, QtCore.Qt.Key.Key_Escape)
    assert picker.selected == set() and shown.picker is picker
    _key(qtbot, shown, QtCore.Qt.Key.Key_Escape)
    assert shown.picker is None and picker.points == [(10, 10)]


def test_drag_moves_the_selected_marks_and_else_pans(qtbot: Any, stars: Path) -> None:
    shown, picker = _picking(qtbot, stars)
    view = shown.canvas
    picker.add([(10, 10), (30, 20), (50, 50)])
    centre = view.get_pan()[:2]
    picker.select([0, 1])
    _drag(view, (30, 20), (32, 24), (35, 26), (36, 23))
    assert _near(picker.points, [(16, 13), (36, 23), (50, 50)]) and picker.selected == {0, 1}
    assert view.get_pan()[:2] == centre  # the image stayed
    assert shown.ui.imageValue.text().startswith(("x 36.", "x 35.9"))  # the readout follows the drag
    picker.undo()  # the whole drag at once
    assert picker.points == [(10, 10), (30, 20), (50, 50)] and picker.selected == {0, 1}
    _drag(view, (50, 50), (46, 46), (43, 43), (40, 40))  # not selected
    assert picker.points[2] == (50, 50) and view.get_pan()[:2] != centre and picker.selected == {0, 1}


def test_a_dragged_mark_stops_at_the_edge(qtbot: Any, stars: Path) -> None:
    """The one held; the others keep their places around it, also outside, so that a list fits another image."""
    shown, picker = _picking(qtbot, stars)
    view, said = shown.canvas, shown.ui.pickLabel.text
    view.scale_to(4 * view.ratio, 4 * view.ratio)  # there is room around the image
    picker.add([(50, 30), (55, 10), (3.7, 57)])
    picker.select([0])
    for way, end in (((70, 33), (59, 33)), ((-10, 75), (0, 59)), ((20, -8), (20, 0)), ((64, -9), (59, 0))):
        _drag(view, picker.points[0], (30, 30), way)
        assert _near(picker.points, [end, (55, 10), (3.7, 57)], 0.3) and picker.points[0] == pytest.approx(end, abs=0.3)
        assert picker.on_image(*picker.points[0]) and "outside" not in said()
    picker.set_point(0, 50, 30)
    picker.select([0, 1])
    _drag(view, (50, 30), (55, 32), (70, 32))  # by 9 only
    assert _near(picker.points, [(59, 32), (64, 12), (3.7, 57)], 0.3)
    assert "· 3 marks (1 outside the image), 2 selected ·" in said()
    picker.undo()
    assert picker.points[:2] == [(50, 30), (55, 10)] and "· 3 marks, 2 selected ·" in said()


def test_marks_outside_the_image_are_counted(qtbot: Any, stars: Path, tmp_path: Path) -> None:
    """They stay in the list, which may be meant for several images."""
    wide = tmp_path / "wide.fits"
    fits.PrimaryHDU(np.zeros((60, 90), np.float32)).writeto(wide)
    shown = _viewer(qtbot, stars, wide)
    picker, said = MarkPicker("Test", shown), shown.ui.pickLabel.text
    picker.add([(-0.4, 59.4), (70, 10), (-20, 30)])
    assert picker.summary() == "3 marks"  # of no image yet
    picker.start(shown)
    assert "· 3 marks (2 outside the image) ·" in said()
    shown.show_frame(1)
    assert "· 3 marks (1 outside the image) ·" in said()
    shown.canvas.scale_to(3 * shown.canvas.ratio, 3 * shown.canvas.ratio)
    picker.select([2])
    _drag(shown.canvas, (-20, 30), (-15, 30), (-26, 33))
    assert _near(picker.points[2:], [(-20, 33)], 0.4)  # no farther out than it was
    _drag(shown.canvas, picker.points[2], (-10, 30), (6, 31))
    assert _near(picker.points[2:], [(6, 31)], 0.4) and "· 3 marks, 1 selected ·" in said()
    picker.undo()
    picker.finish()
    assert picker.summary() == "3 marks (1 outside the image), 1 selected"  # known also when the picking has ended


def test_marks_stay_on_the_image(qtbot: Any, stars: Path) -> None:
    """The marks are drawn where the image shows their pixels, whatever the view."""
    shown, picker = _picking(qtbot, stars)
    view, widget = shown.canvas, shown.canvas.get_widget()

    def green(x: float, y: float) -> bool:
        """Whether a mark's circle is drawn around ``(x, y)``."""
        for v in shown.canvases:
            v.redraw_now(whence=3)
        ratio = widget.devicePixelRatioF()  # the picture has the pixels of the screen
        picture, place = widget.grab().toImage(), _at(view, x, y)
        found = 0
        for angle in np.linspace(0, 2 * np.pi, 24, endpoint=False):
            colour = picture.pixelColor(round((place.x() + 8 * np.cos(angle)) * ratio),
                                        round((place.y() + 8 * np.sin(angle)) * ratio))
            found += colour.green() > colour.red() + 40
        return found >= 12

    assert not green(20, 20)
    picker.add([(20, 20)])
    assert green(20, 20) and not green(40, 30)
    view.scale_to(20, 20)
    view.set_pan(22, 24)
    shown.ui.flipX.click()
    view.rotate(30)
    assert green(20, 20)
    picker.remove_all()
    assert not green(20, 20)
    picker.add([(20, 20)])
    picker.finish()
    assert not green(20, 20)  # drawn while picking only


def test_snap_to_star(qtbot: Any, stars: Path) -> None:
    shown, picker = _picking(qtbot, stars)
    picker.snap_action.setChecked(True)
    for (x, y), shift in zip(STARS, (-2, 1.5, 2.5), strict=True):
        _double_click(shown.canvas, x + shift, y - shift)
    assert _near(picker.points, STARS, 0.1)
    _double_click(shown.canvas, 52, 55)
    assert _near(picker.points[3], (52, 55)) and "no star there" in shown.ui.pickLabel.text()
    _double_click(shown.canvas, 5, 50)
    assert len(picker.points) == 5
    picker.snap_action.setChecked(False)
    _double_click(shown.canvas, 34, 48)
    assert _near(picker.points[5], (34, 48)) and "no star" not in shown.ui.pickLabel.text()


def test_nearest_star() -> None:
    data = _sky()
    assert nearest_star(data, 14, 19, 6) == pytest.approx(STARS[0], abs=0.1)
    assert nearest_star(data, 52, 55, 6) is None and nearest_star(data, 20, 20, 6) is None  # none, or too far
    assert nearest_star(data, 200, 5, 6) is None and nearest_star(np.full((30, 30), np.nan), 5, 5, 6) is None
    assert nearest_star(np.full((30, 30), 7), 5, 5, 6) is None  # flat
    pair = _sky(stars=[(20, 20), (30, 20)])
    assert nearest_star(pair, 23.5, 20, 9) == pytest.approx((20, 20), abs=0.1)  # the nearer one
    data[20, 16] = np.nan
    assert nearest_star(data, 14, 19, 6) == pytest.approx(STARS[0], abs=0.1)
    edge = _sky(stars=[(1.0, 30.0)])
    found = nearest_star(edge, 2, 31, 6)
    assert found is not None and found == pytest.approx((1, 30), abs=0.5)
    whole = np.rint(_sky()).astype(np.uint16)
    assert nearest_star(whole, 14, 19, 6) == pytest.approx(STARS[0], abs=0.1)


def test_outside_the_image_and_many_marks(qtbot: Any, stars: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shown, picker = _picking(qtbot, stars)
    shown.canvas.scale_to(2, 2)
    _double_click(shown.canvas, -20, 10)
    assert picker.points == [] and "outside the image" in shown.ui.pickLabel.text()
    picker.add([(n % 60, n // 60) for n in range(400)])  # too many for numbers: drawn without
    shown.canvas.redraw_now(whence=3)
    asked: list[str] = []
    monkeypatch.setattr(picker, "confirm", lambda text: bool(asked.append(text)))
    picker.remove_all_action.trigger()
    assert asked == ["Remove all 400 marks?"] and len(picker.points) == 400
    monkeypatch.setattr(picker, "confirm", lambda text: True)
    picker.remove_all_action.trigger()
    assert picker.points == []
    picker.undo()
    assert len(picker.points) == 400
    for n in range(150):
        picker.set_point(0, n, 1)
    assert len(picker._history) == 100


def test_menu_while_picking(qtbot: Any, stars: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shown, picker = _picking(qtbot, stars)
    menus: list[list[Any]] = []
    monkeypatch.setattr(shown, "show_menu", lambda menu, position: menus.append(menu.actions()))
    QTest.mouseClick(shown.canvas.get_widget(), RIGHT, pos=_at(shown.canvas, 25, 35))
    qtbot.waitUntil(lambda: len(menus) == 1, timeout=5000)
    assert [action.text() for action in menus[0]] == [
        "Select all", "Deselect all", "Remove selected", "Remove all", "Snap to star", "Add mark here", "Undo",
        "Finish picking"]
    assert [action.isEnabled() for action in menus[0]] == [False, False, False, False, True, True, False, True]
    menus[0][5].trigger()
    assert _near(picker.points, [(25, 35)])
    menus[0][7].trigger()
    assert shown.picker is None
    QTest.mouseClick(shown.canvas.get_widget(), RIGHT, pos=_at(shown.canvas, 25, 35))
    qtbot.waitUntil(lambda: len(menus) == 2, timeout=5000)
    assert menus[1][0].text() == "Fit"


def test_one_picker_at_a_time_and_closing_ends_it(qtbot: Any, stars: Path, tmp_path: Path) -> None:
    shown, first = _picking(qtbot, stars)
    second = MarkPicker("Second", shown)
    second.start(shown)
    assert shown.ui.pickDone.actions() == [second.finish_action] and shown.ui.pickDone.text() == "Finish"
    assert first.viewer is None and shown.picker is second and shown.ui.pickLabel.text().startswith("Second")
    second.start(shown)  # again: nothing changes
    other = _viewer(qtbot, stars)
    second.start(other)  # from one viewer to another
    assert shown.picker is None and other.picker is second
    _double_click(other.canvas, 20, 20)
    assert len(second.points) == 1 and first.points == []
    QTest.mousePress(other.canvas.get_widget(), LEFT, pos=_at(other.canvas, 20, 20))
    other.close()
    assert second.viewer is None and second.points
    second.finish()  # nothing to end


def test_frames_and_picking(qtbot: Any, stars: Path, tmp_path: Path) -> None:
    plain = tmp_path / "plain.fits"
    fits.PrimaryHDU(_sky()).writeto(plain)
    shown = _viewer(qtbot, stars, plain)
    shown.player.play()
    picker = MarkPicker("Test", shown)
    picker.start(shown)
    assert not shown.player.timer.isActive()  # playing would move the image under the marks
    picker.add([(5, 5)])
    shown.step(1)
    assert picker.path == plain and picker.wcs is None and picker.points == [(5, 5)]


def test_picking_on_a_comparison(qtbot: Any, stars: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.fits"
    fits.PrimaryHDU(_sky(stars=[])).writeto(other)
    shown = _viewer(qtbot, stars, other, kind=CompareViewer)
    picker = MarkPicker("Test", shown)
    picker.start(shown)
    _settle(qtbot, shown)
    _double_click(shown.second, 12, 20)
    assert _near(picker.points, [(12, 20)], 0.3)  # on either image; drawn on both
    assert [view for view, _ in shown.picking._overlays] == shown.canvases
    picker.finish()
    assert shown.ui.buttons.currentWidget() is shown.ui.comparePage


# ----- the rectangle ------------------------------------------------------------------------


def test_draw_and_adjust_a_rectangle(qtbot: Any, stars: Path) -> None:
    shown, picker = _picking(qtbot, stars, RectanglePicker)
    view = shown.canvas
    centre = view.get_pan()[:2]
    _click(view, 30, 30)
    assert picker.rectangle is None and "nothing drawn" in shown.ui.pickLabel.text()
    _drag(view, (40, 35), (30, 30), (10, 15))  # from any corner
    assert picker.rectangle == (10, 15, 31, 21) and "31 x 21 from x 10, y 15" in shown.ui.pickLabel.text()
    _drag(view, (9.5, 25), (4.5, 25))  # the left edge
    assert picker.rectangle == (5, 15, 36, 21)
    _drag(view, (40.5, 35.5), (45.4, 40.4))  # the top right corner
    assert picker.rectangle == (5, 15, 41, 26)
    _drag(view, (25, 28), (28, 26))  # inside: moves it
    assert picker.rectangle == (8, 13, 41, 26)
    _drag(view, (25, 25), (70, -30))  # no farther than the image
    assert picker.rectangle == (19, 0, 41, 26)
    _drag(view, (5, 50), (-9, 70))  # outside: a new one, inside the image
    assert picker.rectangle == (0, 50, 6, 10)
    assert view.get_pan()[:2] == centre
    picker.undo()
    picker.undo()
    assert picker.rectangle == (8, 13, 41, 26)
    view.redraw_now(whence=3)
    _key(qtbot, shown, QtCore.Qt.Key.Key_Delete)
    assert picker.rectangle is None and not picker.remove_action.isEnabled()
    picker.undo()
    picker.set((1, 2, 3, 4))  # typed in the form
    assert picker.rectangle == (1, 2, 3, 4) and Fits.from_path(stars).crop(*picker.rectangle).data().shape == (4, 3)
    _key(qtbot, shown, QtCore.Qt.Key.Key_Escape)
    assert shown.picker is None and picker.rectangle == (1, 2, 3, 4)


def test_a_slip_of_the_mouse_draws_no_rectangle(qtbot: Any, stars: Path) -> None:
    shown, picker = _picking(qtbot, stars, RectanglePicker)
    view = shown.canvas

    def slip(x: float, y: float, by: int) -> None:
        """Move the mouse by so many pixels between pressing and releasing the button."""
        place = view.get_widget(), _at(view, x, y)
        far = place[1] + QtCore.QPoint(by, 0)
        _send_mouse(place[0], (place[1], far, far))

    least = QtWidgets.QApplication.startDragDistance()
    for made in (None, (20, 20, 30, 30)):
        picker.set(made)
        for by in (1, 3, least - 1):
            slip(5, 5, by)
            assert picker.rectangle == made
        slip(5, 5, 4 * least)
        assert picker.rectangle is not None and picker.rectangle[:2] == (5, 5)
    picker.set((20, 20, 30, 30))
    view.scale_to(4 * view.ratio, 4 * view.ratio)
    slip(49.5, 35, 4)  # what is there follows sooner
    assert picker.rectangle == (20, 20, 31, 30)


# ----- the form's list -----------------------------------------------------------------------


def _form(window: MainWindow, qtbot: Any, *paths: Path) -> StatisticsForm:
    dialog = window.import_files(list(paths))
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    window.tools["Statistics"].trigger()
    (form,) = window.ui.mdi.findChildren(StatisticsForm)
    form.form.values.setChecked(True)
    return form


def _cells(form: StatisticsForm) -> list[list[str]]:
    model = form.positions.model
    return [[model.data(model.index(row, column)) for column in range(4)] for row in range(model.rowCount())]


def test_pick_from_the_form(window: MainWindow, qtbot: Any, stars: Path) -> None:
    form = _form(window, qtbot, stars)
    box, mdi = form.positions, window.ui.mdi
    window.files.tree.clearSelection()
    window.files.tree.setCurrentItem(None)
    box.ui.pickButton.click()
    assert "open an image, or select files" in _messages(window) and not box.ui.pickButton.isChecked()
    window.files.tree.setCurrentItem(window.files.groups()[0])
    box.ui.pickButton.click()  # no viewer is open: it opens the files chosen
    (viewer,) = window.viewers()
    assert viewer.picker is box.picker and box.ui.pickButton.isChecked()
    assert mdi.activeSubWindow().widget() is viewer and "Statistics" in viewer.ui.pickLabel.text()
    _settle(qtbot, viewer)
    _double_click(viewer.canvas, 29, 29)
    (row, empty) = _cells(form)
    assert empty == [""] * 4 and float(row[0]) == pytest.approx(29, abs=0.15)
    assert row[2].startswith(("00:40:00", "00:39:59")) and row[3].startswith(("+20:00:0", "+19:59:5"))
    assert box.ui.summary.text() == "1 mark on stars.fits"
    box.ui.pickButton.click()
    assert viewer.picker is None and mdi.activeSubWindow().widget() is form  # back to the form
    box.ui.pickButton.click()
    assert window.viewers() == [viewer] and viewer.picker is box.picker  # the viewer used last
    form.form.statistics.setChecked(True)
    assert viewer.picker is None and not box.isEnabled()
    form.form.values.setChecked(True)
    box.ui.pickButton.click()
    form.window()
    for sub in mdi.subWindowList():
        if sub.widget() is form:
            sub.close()
    assert viewer.picker is None
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)


def test_list_and_image_are_in_step(window: MainWindow, qtbot: Any, stars: Path) -> None:
    form = _form(window, qtbot, stars)
    window.display([stars], "stars")
    box = form.positions
    picker, model, table = box.picker, box.model, box.ui.table
    box.pick()
    end = model.index(0, 0)
    assert not model.setData(end, "abc") and not model.setData(end, "nan")
    assert model.setData(model.index(0, 1), "7.5") and picker.points == []  # half of it
    assert _cells(form) == [["", "7.50", "", ""]]
    assert model.setData(model.index(0, 0), " 3 ") and picker.points == [(3, 7.5)]
    assert _cells(form)[1] == [""] * 4 and model.headerData(1, QtCore.Qt.Orientation.Vertical) == "+"
    picker.add([(10, 20), (30, 40)])
    assert model.setData(model.index(1, 1), "21.25") and picker.points[1] == (10, 21.25)
    assert not model.setData(model.index(1, 2), "5") and not model.flags(model.index(1, 2)) & (
        QtCore.Qt.ItemFlag.ItemIsEditable)
    assert model.data(model.index(1, 1), QtCore.Qt.ItemDataRole.EditRole) == "21.25"
    picker.select([0, 2])
    assert {index.row() for index in table.selectionModel().selectedRows()} == {0, 2}
    table.selectRow(1)
    assert picker.selected == {1}
    table.selectAll()  # the empty row is not a mark
    assert picker.selected == {0, 1, 2}
    box.ui.removeButton.click()
    assert picker.points == [] and model.rowCount() == 1
    box.ui.undoButton.click()
    assert len(picker.points) == 3 and {i.row() for i in table.selectionModel().selectedRows()} == {0, 1, 2}
    QtWidgets.QApplication.clipboard().setText("1 2\n\n3.5,4\n")
    box.paste_action.trigger()
    assert picker.points[3:] == [(1, 2), (3.5, 4)]
    QtWidgets.QApplication.clipboard().setText("1 2\nx y")
    box.paste_action.trigger()
    assert "line 2" in _messages(window) and len(picker.points) == 5


def test_typing_in_the_table(window: MainWindow, qtbot: Any, stars: Path) -> None:
    form = _form(window, qtbot, stars)
    table = form.positions.ui.table
    window.activateWindow()
    window.activate(form)
    table.setFocus()
    qtbot.waitUntil(table.hasFocus, timeout=5000)
    table.setCurrentIndex(form.positions.model.index(0, 0))
    qtbot.keyClicks(table, "4")
    editor = table.focusWidget()
    assert isinstance(editor, QtWidgets.QLineEdit)
    qtbot.keyClicks(editor, "2x")
    qtbot.keyClick(editor, QtCore.Qt.Key.Key_Backspace)  # the editor's key, not "Remove selected"
    qtbot.keyClick(editor, QtCore.Qt.Key.Key_Tab)
    qtbot.keyClicks(QtWidgets.QApplication.focusWidget(), "17")
    qtbot.keyClick(QtWidgets.QApplication.focusWidget(), QtCore.Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: form.positions.points() == [(42, 17)], timeout=5000)  # Qt commits a little later
    table.selectRow(0)
    qtbot.keyClick(table, QtCore.Qt.Key.Key_Delete)
    assert form.positions.points() == []


def test_detect(window: MainWindow, qtbot: Any, stars: Path, tmp_path: Path) -> None:
    form = _form(window, qtbot, stars)
    box = form.positions
    window.files.tree.setCurrentItem(window.files.groups()[0])
    box.picker.add([(1, 1)])
    box.ui.detectButton.click()  # no viewer: on the file chosen
    assert form.busy() and not form.ui.runButton.isEnabled()
    box.detect()
    assert "wait until its job is done" in _messages(window)
    qtbot.waitUntil(lambda: not window.jobs.busy() and not form.busy(), timeout=10000)
    assert _near(sorted(box.points()), sorted(STARS), 0.2) and box.picker.wcs is not None
    assert "Detect: 3 star(s) on stars.fits" in _messages(window)
    box.picker.undo()
    assert box.points() == [(1, 1)]
    empty = tmp_path / "empty.fits"
    fits.PrimaryHDU(np.full((40, 40), 5, dtype=np.float32)).writeto(empty)
    window.display([empty], "empty")
    box.ui.detectButton.click()
    qtbot.waitUntil(lambda: not window.jobs.busy() and not form.busy(), timeout=10000)
    assert "Detect: no star(s) on empty.fits" in _messages(window) and box.points() == [(1, 1)]
    broken = tmp_path / "broken.fits"
    broken.write_bytes(b"not an image")
    window.display([broken], "broken")
    box.ui.detectButton.click()  # it says so, and does not take the file chosen in the tree
    qtbot.waitUntil(lambda: not window.jobs.busy() and not form.busy(), timeout=10000)
    assert "Detect · broken.fits failed" in _messages(window) and box.points() == [(1, 1)]


def test_save_and_load(window: MainWindow, qtbot: Any, stars: Path, tmp_path: Path,
                       monkeypatch: pytest.MonkeyPatch) -> None:
    form = _form(window, qtbot, stars)
    box = form.positions
    dialogs = QtWidgets.QFileDialog
    monkeypatch.setattr(dialogs, "getOpenFileName", lambda *args: ("", ""))
    box.ui.loadButton.click()  # Cancel
    assert not box.ui.saveButton.isEnabled()
    window.display([stars], "stars")
    box.pick()
    box.picker.add(STARS)
    for name in ("list.csv", "list.ecsv", "list.fits", "list.vot"):
        monkeypatch.setattr(dialogs, "getSaveFileName", lambda *args, name=name: (str(tmp_path / name), ""))
        box.ui.saveButton.click()
        monkeypatch.setattr(dialogs, "getOpenFileName", lambda *args, name=name: (str(tmp_path / name), ""))
        box.picker.replace([])
        box.ui.loadButton.click()
        assert _near(box.points(), STARS, 1e-9), name
    saved = QTable.read(tmp_path / "list.ecsv")
    assert saved.colnames == ["id", "x", "y", "ra", "dec"] and saved["id"].tolist() == [1, 2, 3]
    expected = Fits.from_path(stars).pixels_to_skys(*np.transpose(STARS))["sky"]
    np.testing.assert_allclose(saved["ra"].value, expected.ra.deg)
    sky = tmp_path / "sky.csv"
    sky.write_text("ra,dec\n" + "\n".join(f"{ra},{dec}" for ra, dec in zip(expected.ra.deg, expected.dec.deg,
                                                                           strict=True)), encoding="utf-8")
    monkeypatch.setattr(dialogs, "getOpenFileName", lambda *args: (str(sky), ""))
    box.ui.loadButton.click()
    assert _near(box.points(), STARS, 1e-3)
    other = tmp_path / "other.csv"
    other.write_text("a,b\n1,2\n", encoding="utf-8")
    monkeypatch.setattr(dialogs, "getOpenFileName", lambda *args: (str(other), ""))
    box.ui.loadButton.click()
    assert "other.csv not loaded: no x/y" in _messages(window) and len(box.points()) == 3


def test_load_reads_tables_with_units(window: MainWindow, qtbot: Any, stars: Path, tmp_path: Path,
                                      sky_tables: Callable[[SkyCoord], list[Path]],
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    box = _form(window, qtbot, stars).positions
    window.display([stars], "stars")
    box.pick()
    metres = tmp_path / "metres.ecsv"
    QTable({"ra": [1.0] * u.m, "dec": [1.0] * u.deg}).write(metres)
    for path in (*sky_tables(Fits.from_path(stars).pixels_to_skys(*np.transpose(STARS))["sky"]), metres):
        monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *args, path=path: (str(path), ""))
        box.picker.replace([])
        box.ui.loadButton.click()
        if path is metres:
            assert "metres.ecsv not loaded: RA is in m, which is not a unit of angle" in _messages(window)
        else:
            assert _near(box.points(), STARS, 1e-3), path.name
            assert f"Loaded 3 position(s) from {path.name}; 1 row(s) have none" in _messages(window)


@pytest.mark.parametrize(("axes", "cells"), [
    (("GLON-TAN", "GLAT-TAN"), ["00:12:32.32", "+72:38:59.8"]),
    (("HPLN-TAN", "HPLT-TAN"), ["", ""]),  # the sun: no RA and Dec
])
def test_marks_on_images_with_other_axes(window: MainWindow, qtbot: Any, tmp_path: Path, axes: tuple[str, str],
                                         cells: list[str], sky_header: Callable[..., fits.Header]) -> None:
    path = tmp_path / "other.fits"
    fits.PrimaryHDU(_sky((100, 100)), sky_header(*axes)).writeto(path)
    box = _form(window, qtbot, path).positions
    window.display([path], "other")
    shown = window.last_viewer()
    assert shown is not None
    box.pick()
    _settle(qtbot, shown)
    box.picker.add([(30, 30)])
    box.picker.select([0])
    _drag(shown.canvas, (30, 30), (40, 40), (49, 49))
    assert _near(box.points(), [(49, 49)], 0.5)
    box.picker.set_point(0, 49.0, 49.0)
    assert [box.model.index(0, column).data() for column in (2, 3)] == cells
    table = box.table()
    if cells[0]:
        right = SkyCoord(120, 10, unit="deg", frame="galactic").icrs
        assert (table["ra"][0].value, table["dec"][0].value) == pytest.approx((right.ra.deg, right.dec.deg))
        assert _near(table_points(Table(table)["ra", "dec"], box.picker.wcs), [(49, 49)], 1e-5)
    else:
        assert table.colnames == ["id", "x", "y"]


def test_the_cli_reads_a_saved_list(window: MainWindow, qtbot: Any, stars: Path, tmp_path: Path,
                                    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from myrafcli import main

    form = _form(window, qtbot, stars)
    form.positions.picker.add([(12, 21), (40, 15)])
    path = tmp_path / "list.csv"
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    form.positions.save()
    capsys.readouterr()
    assert main(["phot", str(stars), "--positions", str(path), "--format", "csv", "--quiet"]) == 0
    assert len([line for line in capsys.readouterr().out.splitlines() if "stars.fits" in line]) == 2


def test_parse_and_table_points(stars: Path) -> None:
    assert parse_positions(" 1 2\n3.5,4\n\n5 ; -6\n7\t8e1") == [(1, 2), (3.5, 4), (5, -6), (7, 80)]
    for text in ("1", "1 2 3", "a b", "12"):
        with pytest.raises(ValueError, match="line 2"):
            parse_positions(f"\n{text}")
    masked = QTable({"x": MaskedColumn([1.0, 2.0, 3.0], mask=[False, True, False]), "y": [4.0, 5.0, np.nan]})
    assert table_points(masked, None) == [(1, 4)]
    image = Fits.from_path(stars)
    skys = image.pixels_to_skys([5.0], [6.0])["sky"]
    with pytest.raises(ValueError, match="need an image with a WCS"):
        table_points(QTable({"sky": skys}), None)
    wcs = celestial_wcs(image.pure_header())
    assert _near(table_points(QTable({"sky": skys}), wcs), [(5, 6)], 1e-6)
    measured = QTable({"ra": skys.ra, "dec": skys.dec, "sky": [100.0]})  # the sky's brightness, as photometry gives it
    assert _near(table_points(measured, wcs), [(5, 6)], 1e-6)


def test_picking_buttons_follow_the_picker(qtbot: Any, stars: Path) -> None:
    shown, picker = _picking(qtbot, stars)
    buttons = [shown.ui.regionButtons.itemAt(i).widget() for i in range(shown.ui.regionButtons.count())]
    assert [button.text() for button in buttons] == ["Select all", "Deselect all", "Remove", "Remove all",
                                                     "Snap to star", "Undo"]
    assert not buttons[0].isEnabled()
    picker.add([(5, 5), (9, 9)])
    buttons[0].click()
    assert picker.selected == {0, 1} and buttons[2].isEnabled()
    buttons[2].click()
    assert picker.points == []
    buttons[4].click()
    assert picker.snap_action.isChecked()
    picker.finish()
    assert shown.ui.regionButtons.count() == 0
