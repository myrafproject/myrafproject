"""Phase 7b: Compare: two linked images in one viewer, A − B, Swap, and the file tree's Compare."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.compare import CompareViewer  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.viewer import Viewer  # noqa: E402
from myraflib.fits import Fits  # noqa: E402


def _write(path: Path, data: Any, **header: Any) -> Path:
    fits.PrimaryHDU(np.asarray(data), fits.Header(header)).writeto(path, overwrite=True)
    return path


@pytest.fixture
def pair(tmp_path: Path) -> list[Path]:
    """Two 20 x 30 images of whole numbers; B is A's double plus 1."""
    data = np.arange(600, dtype=np.uint16).reshape(20, 30)
    return [_write(tmp_path / "a.fits", data, OBJECT="M42"), _write(tmp_path / "b.fits", 2 * data + 1, OBJECT="M42")]


def _compare(qtbot: Any, paths: list[Path]) -> CompareViewer:
    shown = CompareViewer(*paths)
    qtbot.addWidget(shown)
    shown.resize(960, 720)
    shown.show()
    qtbot.waitUntil(lambda: shown.canvas.get_scale() > 1, timeout=5000)  # fitted: small images are enlarged
    return shown


def _captions(shown: CompareViewer) -> list[str]:
    return [caption.text() for caption in shown.captions if caption.isVisible()]


def _pixels(view: Any) -> Any:
    return view.get_image().get_data()


# ----- what is shown ------------------------------------------------------------------


def test_two_images_side_by_side(qtbot: Any, pair: list[Path]) -> None:
    shown = _compare(qtbot, pair)
    assert _captions(shown) == ["A · a.fits", "B · b.fits"] and shown.windowTitle() == "Compare · a.fits | b.fits"
    assert shown.ui.fileValue.text() == "a.fits | b.fits" and shown.ui.objectValue.text() == "M42"
    assert _pixels(shown.canvas)[0, 5] == 5 and _pixels(shown.second)[0, 5] == 11
    assert not shown.ui.groupFrame.isVisible() and shown.ui.groupCompare.isVisible()
    assert shown.ui.buttons.currentWidget() is shown.ui.comparePage
    left, right = (view.get_widget() for view in (shown.canvas, shown.second))
    assert left.size() == right.size() and left.mapToGlobal(left.pos()).x() < right.mapToGlobal(right.pos()).x()
    single = Viewer(pair[:1])
    qtbot.addWidget(single)
    single.show()
    assert single.ui.groupFrame.isVisible() and not single.ui.groupCompare.isVisible()


def test_the_views_move_together(qtbot: Any, pair: list[Path]) -> None:
    shown = _compare(qtbot, pair)
    shown.ui.difference.click()
    views = shown.canvases
    assert len(views) == 3
    for moved in views:  # whichever image the mouse is on
        moved.set_pan(3 + views.index(moved), 4)
        moved.scale_to(7 + views.index(moved), 7 + views.index(moved))
        moved.rotate(10 + views.index(moved))
        for view in views:
            assert view.get_pan() == moved.get_pan() and view.get_scale() == moved.get_scale()
            assert view.get_rotation() == moved.get_rotation()
    assert not shown.auto_fit  # zooming any of them ends the automatic fit
    shown.ui.flipX.click()
    shown.scale_buttons["log"].click()
    shown.set_color_map("heat")
    for view in views:
        assert view.get_transforms() == (True, False, False)
        assert view.get_settings().get("color_algorithm") == "log" and view.get_rgbmap().get_cmap().name == "heat"
    shown.reset_view()
    assert shown.auto_fit and shown.second.get_rotation() == 0 and shown.second.get_scale() == shown.canvas.get_scale()


def test_the_values_follow_the_images(qtbot: Any, pair: list[Path]) -> None:
    shown = _compare(qtbot, pair)
    shown._motion(shown.second, None, 5.0, 0.0)
    assert shown.ui.valueValue.text() == "A 5  B 11  A − B -6"
    shown.ui.swap.click()  # the mouse has not moved over the images
    assert shown.ui.valueValue.text() == "A 11  B 5  A − B 6"
    assert shown.magnifier.get_pan() == (5.0, 0.0)
    _write(pair[0], np.full((20, 30), 7, dtype=np.uint16))  # it is B now
    shown.reload([pair[0]])
    assert shown.ui.valueValue.text() == "A 11  B 7  A − B 4"


def test_sky_positions_belong_to_the_image_the_mouse_is_on(qtbot: Any, tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    keys = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRPIX1": 6.0, "CRPIX2": 2.0, "CDELT1": -0.01, "CDELT2": 0.01}
    paths = [_write(tmp_path / f"{name}.fits", np.ones((20, 30)), CRVAL1=ra, CRVAL2=20.0, **keys)
             for name, ra in (("ten", 10.0), ("fifty", 50.0))]
    plain = _write(tmp_path / "plain.fits", np.ones((20, 30)))
    ten, fifty = "00:40:00.00 +20:00:00.0", "03:20:00.00 +20:00:00.0"

    def told(view: Any) -> tuple[str, str]:
        """The WCS line and what Copy position copies, with the mouse on the pixel (5, 1) of ``view``."""
        shown._motion(view, None, 5.0, 1.0)
        shown.copy_position()
        return shown.ui.wcsValue.text(), QtWidgets.QApplication.clipboard().text()

    def line(letter: str, position: str) -> tuple[str, str]:
        ra, dec = position.split()
        return f"{letter}  α {ra}  δ {dec}", f"5.00 1.00 {position}"

    shown = _compare(qtbot, paths)
    assert told(shown.canvas) == line("A", ten) and told(shown.second) == line("B", fifty)
    shown.ui.swap.click()  # the mouse stays where it is: on B, which is the other image now
    assert shown.ui.wcsValue.text() == line("B", ten)[0]
    shown.ui.difference.click()
    assert told(shown.difference) == line("A", fifty)  # A − B has the pixels of A
    shown.copy_position(5.0, 1.0, shown.second)  # the menu: where it was opened
    assert QtWidgets.QApplication.clipboard().text() == f"5.00 1.00 {ten}"
    only = _compare(qtbot, [plain, paths[1]])
    shown = only
    assert told(only.canvas) == ("", "5.00 1.00") and told(only.second) == line("B", fifty)


def test_large_values_have_every_digit(qtbot: Any, tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("a.fits", "b.fits")]
    for path, value in zip(paths, (3234567.0, 2000000.0), strict=True):
        fits.PrimaryHDU(np.full((4, 4), value)).writeto(path)
    assert _compare(qtbot, paths).info(1, 1)["value"] == "A 3234567  B 2000000  A − B 1234567"


def test_the_cursor_follows_when_the_view_moves(qtbot: Any, pair: list[Path]) -> None:
    def at_the_mouse(view: Any) -> bool:
        """Whether the lines, and the crosses on the other images, are where the mouse is in ``view``."""
        ratio = view.get_widget().devicePixelRatioF()  # ginga counts in the pixels of the screen
        x, y = view.get_data_xy(place.x() * ratio, place.y() * ratio)
        crosses = [(cross.x, cross.y, cross.radius) for cross in shown._crosses.values()]
        size = pytest.approx(10 * ratio / view.get_scale())  # the same in the window at every zoom
        return (shown.pointer == (x, y) and crosses == [(x, y, size)]
                and shown.ui.imageValue.text().startswith(f"x {x:.1f} "))

    def move(widget: QtWidgets.QWidget) -> None:
        none = QtCore.Qt.MouseButton.NoButton
        QtWidgets.QApplication.sendEvent(widget, QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseMove, place, widget.mapToGlobal(place), none, none,
            QtCore.Qt.KeyboardModifier.NoModifier))

    shown = _compare(qtbot, pair)
    place = shown.canvas.get_widget().rect().center() + QtCore.QPoint(40, 25)
    for view, other in ((shown.canvas, shown.second), (shown.second, shown.canvas)):
        QtWidgets.QApplication.sendEvent(other.get_widget(), QtCore.QEvent(QtCore.QEvent.Type.Leave))
        move(view.get_widget())
        qtbot.waitUntil(lambda view=view: at_the_mouse(view), timeout=5000)
        before = shown.pointer
        shown.canvas.rotate(shown.canvas.get_rotation() + 30)
        qtbot.waitUntil(lambda view=view, before=before: at_the_mouse(view) and shown.pointer != before, timeout=5000)


def test_the_cursor_shows_on_the_other_images(qtbot: Any, pair: list[Path]) -> None:
    shown = _compare(qtbot, pair)
    told: list[tuple[str, str]] = []
    shown.cursor_moved.connect(lambda position, value: told.append((position, value)))
    shown._motion(shown.second, None, 5.0, 1.0)
    assert shown.ui.valueValue.text() == "A 35  B 71  A − B -36"  # uint16: the difference does not wrap
    assert told == [("x 5.0  y 1.0 (0-based)", "A 35  B 71  A − B -36")]
    assert list(shown._crosses) == [0]  # on A only: A − B is not shown
    assert shown._crosses[0] in shown.canvas.get_canvas().get_objects()
    shown.ui.difference.click()
    shown._motion(shown.canvas, None, 6.0, 1.0)
    assert list(shown._crosses) == [1, 2]
    crosses = dict(shown._crosses)
    shown.canvas.make_callback("leave")
    assert shown._crosses == {}
    assert all(cross not in shown.canvases[place].get_canvas().get_objects() for place, cross in crosses.items())
    assert shown.info(-3, 0)["value"] == ""


# ----- A − B, swap and limits -----------------------------------------------------------


def test_difference_and_swap(qtbot: Any, pair: list[Path]) -> None:
    shown = _compare(qtbot, pair)
    shown.ui.difference.click()
    assert _captions(shown)[-1] == "A − B"
    expected = (Fits.from_path(pair[0]) - Fits.from_path(pair[1])).data()
    np.testing.assert_array_equal(shown.difference_data, expected)
    assert _pixels(shown.difference)[0, 5] == -6
    shown.canvas.scale_to(4, 4)
    shown.canvas.set_pan(5, 6)
    limits = shown.levels()
    shown.ui.swap.click()
    assert _captions(shown) == ["A · b.fits", "B · a.fits", "A − B"]
    assert shown.windowTitle() == "Compare · b.fits | a.fits"
    assert _pixels(shown.canvas)[0, 5] == 11 and _pixels(shown.second)[0, 5] == 5
    np.testing.assert_array_equal(shown.difference_data, -expected)
    assert shown.canvas.get_pan() == pytest.approx((5, 6)) and shown.canvas.get_scale() == 4  # the same place
    assert shown.levels() == limits
    shown.ui.difference.click()
    assert len(_captions(shown)) == 2 and shown.difference_data is None


def test_limits_are_shared_unless_per_image(qtbot: Any, pair: list[Path]) -> None:
    shown = _compare(qtbot, pair)

    def levels(view: Any) -> tuple[float, float]:
        low, high = view.get_cut_levels()
        return float(low), float(high)

    shown.ui.difference.click()
    shown.set_limits("minmax")
    assert levels(shown.canvas) == levels(shown.second) == (0, 599)  # B looks as bright as it is
    assert levels(shown.difference) == (-600, -1)
    shown.canvas.cut_levels(10, 20)
    assert levels(shown.second) == (10, 20)
    shown.ui.perFrame.setChecked(True)
    assert levels(shown.canvas) == (0, 599) and levels(shown.second) == (1, 1199)
    shown.ui.perFrame.setChecked(False)
    assert levels(shown.second) == levels(shown.canvas)


def test_the_scale_histeq_is_shared_unless_per_image(qtbot: Any, tmp_path: Path) -> None:
    values = np.random.default_rng(1).normal(100, 10, (20, 30))
    paths = [_write(tmp_path / "a.fits", values), _write(tmp_path / "b.fits", np.sort(values * 1.1, axis=None).reshape(
        20, 30))]
    shown = _compare(qtbot, paths)
    shown.set_scale("histeq")

    def curves() -> list[Any]:
        for view in (shown.canvas, shown.second, shown.colorbar):
            view.redraw_now(whence=0)
        return [view.get_rgbmap().get_dist().hash for view in (shown.canvas, shown.second, shown.colorbar)]

    first, second, bar = curves()
    assert second is first and bar is first  # a value has the same colour on both, and in the bar
    shown.ui.perFrame.click()
    first, second, bar = curves()
    assert bar is first and not np.array_equal(first, second)
    shown.ui.perFrame.click()
    first, second, bar = curves()
    assert second is first
    gone = _compare(qtbot, [tmp_path / "gone.fits", paths[1]])
    gone.set_scale("histeq")
    shown = gone
    _, second, bar = curves()
    assert bar is second and len(gone.bar.numbers(gone.colorbar)) > 2  # B's own, when A cannot be read


def test_zooming_shows_no_other_place_on_the_way(qtbot: Any, tmp_path: Path) -> None:
    """Zoom and place are set one after the other. B, which shares them, would jump for a moment at every notch."""
    shown = _compare(qtbot, [_write(tmp_path / name, np.arange(600).reshape(20, 30)) for name in ("a.fits", "b.fits")])
    drawn: list[tuple[Any, ...]] = []
    for view in (shown.canvas, shown.second):
        view.add_callback("redraw", lambda view, whence: drawn.append((view.get_scale(), *view.get_pan()[:2])))
    widget = shown.canvas.get_widget()
    for change in (lambda: _notch(widget), shown.ui.zoomIn.click, shown.fit, shown.ui.rotate90.click,
                   shown.reset_view):
        qtbot.wait(100)  # after a while without a redraw, ginga draws at once
        drawn.clear()
        change()
        qtbot.wait(100)
        assert {tuple(np.round(state, 6)) for state in drawn} == {
            tuple(np.round((shown.canvas.get_scale(), *shown.canvas.get_pan()[:2]), 6))}


def _notch(widget: QtWidgets.QWidget) -> None:
    """Turn the wheel by one notch, away from the middle of the image."""
    place = QtCore.QPointF(20, 30)
    QtWidgets.QApplication.sendEvent(widget, QtGui.QWheelEvent(
        place, QtCore.QPointF(widget.mapToGlobal(place)), QtCore.QPoint(), QtCore.QPoint(0, 120),
        QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.NoScrollPhase, False))


def test_images_of_different_sizes(qtbot: Any, pair: list[Path], tmp_path: Path) -> None:
    large = _write(tmp_path / "large.fits", np.ones((60, 90), dtype=np.float32))
    shown = _compare(qtbot, [pair[0], large])
    assert not shown.ui.difference.isEnabled()
    assert "30 x 20 and 90 x 60" in shown.ui.difference.toolTip()
    window = shown.second.get_widget().width() * shown.second.get_widget().devicePixelRatioF()
    qtbot.waitUntil(lambda: shown.canvas.get_scale() == pytest.approx(window / 90, rel=0.02), timeout=5000)
    assert shown.info(50, 40)["value"] == "B 1" and shown.info(5, 0)["value"] == "A 5  B 1  A − B 4"
    shown._motion(shown.second, None, 50.0, 40.0)
    assert list(shown._crosses) == [0]


def test_both_images_are_fitted_whole(qtbot: Any, tmp_path: Path) -> None:
    wide = _write(tmp_path / "wide.fits", np.ones((10, 42), dtype=np.float32))
    high = _write(tmp_path / "high.fits", np.ones((40, 10), dtype=np.float32))
    for first, second in ((wide, high), (high, wide)):
        shown = _compare(qtbot, [first, second])

        def fitted(shown: CompareViewer = shown) -> bool:
            window = shown.canvas.get_window_size()[0]
            return bool(shown.canvas.get_scale() == pytest.approx(window / 42, rel=0.01))  # no smaller than it must be

        qtbot.waitUntil(fitted, timeout=5000)
        shown.canvas.set_pan(3, 3)
        shown.ui.zoomIn.click()
        shown.ui.fit.click()
        assert fitted()
        for view in (shown.canvas, shown.second):
            columns, rows = _pixels(view).shape[::-1]
            side = view.get_window_size()[0]
            for corner in ((-0.5, -0.5), (columns - 0.5, rows - 0.5)):
                assert all(-1 <= place <= side + 1 for place in view.get_canvas_xy(*corner))


def test_long_names_keep_their_letter_and_their_end(qtbot: Any, tmp_path: Path) -> None:
    names = [f"{'a_name_that_is_much_too_long_' * 6}{index:04d}.fits" for index in range(2)]
    shown = _compare(qtbot, [_write(tmp_path / name, np.zeros((20, 30)), OBJECT=name[-9:-5] + "x" * 50)
                             for name in names])
    assert _captions(shown) == [f"A · {names[0]}", f"B · {names[1]}"]
    for index, caption in enumerate(shown.captions[:2]):
        seen = QtWidgets.QLabel.text(caption)  # what there is room for
        assert seen.startswith(f"{'AB'[index]} · a_name") and seen.endswith(f"{index:04d}.fits") and "…" in seen
    first, second = QtWidgets.QLabel.text(shown.ui.fileValue).split(" | ")
    assert first.startswith("a_name") and first.endswith("0000.fits") and second.endswith("0001.fits")
    assert shown.ui.objectValue.toolTip() == shown.ui.objectValue.text() == f"0000{'x' * 50} | 0001{'x' * 50}"


def test_an_image_that_cannot_be_read(qtbot: Any, pair: list[Path], tmp_path: Path) -> None:
    shown = _compare(qtbot, [pair[0], tmp_path / "gone.fits"])
    assert _captions(shown) == ["A · a.fits", "B · gone.fits (cannot be read)"]
    why = f"{tmp_path / 'gone.fits'}\ncannot be read (does not exist)"
    assert shown.captions[0].toolTip() == str(pair[0]) and shown.captions[1].toolTip() == why
    assert shown.ui.fileValue.toolTip() == f"{pair[0]}\n{why}"
    assert not shown.ui.difference.isEnabled() and shown.info(5, 0)["value"] == "A 5"
    shown.set_limits("minmax")
    shown._motion(shown.canvas, None, 5.0, 0.0)
    assert shown._crosses == {}  # nothing to show it on
    shown.ui.swap.click()
    assert _captions(shown) == ["A · gone.fits (cannot be read)", "B · a.fits"] and shown.info(5, 0)["value"] == "B 5"
    assert shown.captions[0].toolTip() == why and shown.captions[1].toolTip() == str(pair[0])
    assert shown.canvas.get_image() is None and _pixels(shown.second)[0, 5] == 5
    before = shown.second.get_scale()
    shown.resize(1200, 960)
    qtbot.waitUntil(lambda: shown.second.get_scale() > before, timeout=5000)  # B is fitted again
    shown.ui.swap.click()
    assert _pixels(shown.canvas)[0, 5] == 5 and shown.second.get_image() is None


def test_b_when_a_cannot_be_read(qtbot: Any, pair: list[Path], tmp_path: Path) -> None:
    shown = _compare(qtbot, [tmp_path / "gone.fits", pair[1]])  # waits until B is fitted
    assert shown.canvas.get_image() is None and _pixels(shown.second)[0, 5] == 11
    low, high = shown.second.get_cut_levels()
    assert low < high and shown.levels() == (low, high)  # B's own, also in the colour bar
    shown.set_limits("minmax")
    assert shown.second.get_cut_levels() == shown.levels() == (1.0, 1199.0)


def test_changed_files_are_read_again(qtbot: Any, pair: list[Path], tmp_path: Path) -> None:
    shown = _compare(qtbot, pair)
    shown.ui.difference.click()
    _write(pair[1], np.full((20, 30), 7, dtype=np.uint16))
    shown.reload([tmp_path / "other.fits"])
    assert _pixels(shown.second)[0, 5] == 11  # not among the changed files
    shown.reload([pair[1]])
    assert _pixels(shown.second)[0, 5] == 7 and _pixels(shown.difference)[0, 5] == -2
    _write(pair[0], np.full((20, 30), 9, dtype=np.uint16))
    shown.reload([pair[0]])
    assert _pixels(shown.canvas)[0, 5] == 9 and _pixels(shown.difference)[0, 5] == 2
    _write(pair[1], np.ones((5, 5), dtype=np.uint16))  # no longer the same size
    shown.reload([pair[1]])
    assert not shown.ui.difference.isChecked() and not shown.ui.difference.isEnabled() and len(_captions(shown)) == 2


# ----- from the file tree -----------------------------------------------------------------


def test_compare_from_the_file_tree(qtbot: Any, pair: list[Path], tmp_path: Path) -> None:
    window: MainWindow = app.create_window()
    qtbot.addWidget(window)
    window.show()
    third = _write(tmp_path / "c.fits", np.ones((20, 30), dtype=np.float32))
    dialog = window.import_files([*pair, third])
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    group, action = window.files.groups()[0], window.files.compare_action
    assert action in window.ui.menuView.actions() and not action.isEnabled()
    window.files.tree.setCurrentItem(group)
    assert not action.isEnabled() and window.files.compare() is None
    window.files.tree.setCurrentItem(group.child(0))
    group.child(1).setSelected(True)
    assert action.isEnabled()
    action.trigger()
    (sub,) = window.ui.mdi.subWindowList()
    shown = sub.widget()
    assert isinstance(shown, CompareViewer) and sub.windowTitle() == "Compare · a.fits | b.fits"
    shown.swap()
    assert sub.windowTitle() == "Compare · b.fits | a.fits"
    shown._motion(shown.canvas, None, 5.0, 0.0)
    assert "B 5" in window.status.cursor.text()
    group.child(2).setSelected(True)
    assert not action.isEnabled()  # three
    window.ui.mdi.setActiveSubWindow(sub)
    window.files.tree.itemDoubleClicked.emit(group.child(2), 0)  # not into the comparison: a viewer of its own
    assert len(window.ui.mdi.subWindowList()) == 2 and len(window.viewers()) == 2
    _write(pair[0], np.full((20, 30), 3, dtype=np.uint16))
    window.refresh_files([pair[0]])
    assert shown.info(5, 0)["value"] == "A 11  B 3  A − B 8"
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)


def test_right_click_menu_on_either_image(qtbot: Any, pair: list[Path], monkeypatch: pytest.MonkeyPatch) -> None:
    shown = _compare(qtbot, pair)
    menus: list[list[str]] = []
    monkeypatch.setattr(shown, "show_menu",
                        lambda menu, position: menus.append([action.text() for action in menu.actions()]))
    for view in (shown.canvas, shown.second):
        widget = view.get_widget()
        qtbot.mouseClick(widget, QtCore.Qt.MouseButton.RightButton, pos=widget.rect().center())
    qtbot.waitUntil(lambda: len(menus) == 2, timeout=5000)
    assert menus == [["Fit", "Reset view", "Copy position", "Save picture…"]] * 2
    shown.pointer = (1.0, 2.0)
    shown.copy_position()
    assert QtWidgets.QApplication.clipboard().text() == "1.00 2.00"
