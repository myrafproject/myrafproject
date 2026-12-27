"""Scaled screens: the tests about places on the image run again at 150 %; a window moves between two screens.

Qt reads the scale of a screen when it starts, so all of this runs in processes of its own.
"""

import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtWidgets  # noqa: E402

from myrafgui.compare import CompareViewer  # noqa: E402

FOLDER = Path(__file__).parent
TESTS = ("test_picking.py",
         "test_viewer.py::test_panner_and_magnifier",
         "test_viewer.py::test_the_lines_follow_the_pixel_under_the_mouse",
         "test_viewer.py::test_right_click_opens_the_menu_but_a_drag_does_not",
         "test_viewer.py::test_mouse_pans_and_sets_contrast",
         "test_viewer.py::test_a_quick_drag_keeps_up_with_the_mouse",
         "test_viewer.py::test_every_notch_of_the_wheel_zooms_the_same",
         "test_viewer.py::test_a_touchpad_pans_and_zooms",
         "test_viewer.py::test_one_to_one_gives_each_pixel_of_the_image_one_of_the_screen",
         "test_viewer.py::test_the_mouse_is_on_the_pixel_seen_there",
         "test_compare.py::test_the_cursor_follows_when_the_view_moves",
         "test_compare.py::test_images_of_different_sizes")


def _run(folder: Path, *arguments: str, **environment: str) -> None:
    """Run pytest in a new process, in ``folder``."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp=temp", *arguments]
    done = subprocess.run(command, cwd=folder, env=os.environ | environment, capture_output=True, text=True,
                          check=False)
    assert done.returncode == 0, done.stdout[-3000:]


def test_places_on_the_image_on_a_scaled_screen(tmp_path: Path) -> None:
    _run(tmp_path, *(str(FOLDER / name) for name in TESTS), QT_SCALE_FACTOR="1.5")


def test_moving_to_another_screen(tmp_path: Path) -> None:
    screens = [{"name": name, "x": x, "y": 0, "width": 1920, "height": 1500, "logicalDpi": 96, "logicalBaseDpi": 96,
                "dpr": 1} for name, x in (("one", 0), ("two", 1920))]
    (tmp_path / "screens.json").write_text(json.dumps({"screens": screens}), encoding="utf-8")
    _run(tmp_path, __file__, "-o", "python_functions=on_two_screens_*", QT_SCREEN_SCALE_FACTORS="one=1;two=1.5",
         QT_QPA_PLATFORM="offscreen:configfile=screens.json")  # not a whole path: Windows has a colon in it


def on_two_screens_the_view_shows_the_same(qtbot: Any, tmp_path: Path) -> None:
    """Fitted or not, the same part of the images is shown on the other screen, in the pixels of that screen."""
    paths = [tmp_path / name for name in ("a.fits", "b.fits")]
    for path in paths:
        fits.PrimaryHDU(np.arange(4800, dtype=np.float32).reshape(60, 80)).writeto(path)
    one, two = QtWidgets.QApplication.screens()
    shown = CompareViewer(*paths)
    qtbot.addWidget(shown)
    shown.resize(900, 800)
    shown.show()

    def move(screen: Any, ratio: float) -> None:
        shown.move(screen.geometry().topLeft() + QtCore.QPoint(20, 20))
        views = (*shown.canvases[:2], shown.panels.panner, shown.panels.magnifier, shown.colorbar)
        qtbot.waitUntil(lambda: all(view.get_widget().devicePixelRatioF() == ratio for view in views), timeout=5000)
        assert [view.get_window_size() for view in views] == [
            tuple(math.ceil(side * ratio) for side in view.get_widget().size().toTuple()) for view in views]
        qtbot.waitUntil(lambda: (shown.bar.height, shown.bar.fontsize) == (40 * ratio, 8 * ratio), timeout=5000)

    def fitted(view: Any) -> bool:
        return bool(view.get_scale() == pytest.approx(view.get_window_size()[0] / 80, rel=0.01))

    move(one, 1)
    qtbot.waitUntil(lambda: fitted(shown.canvas) and fitted(shown.panels.panner), timeout=5000)
    move(two, 1.5)
    qtbot.waitUntil(lambda: fitted(shown.canvas) and fitted(shown.panels.panner), timeout=5000)
    assert shown.auto_fit
    shown.ui.zoomIn.click()
    shown.canvas.set_pan(30, 20)
    scale, part = shown.canvas.get_scale(), np.array(shown.canvas.get_pan_rect())
    for screen, ratio in ((one, 1), (two, 1.5)):
        move(screen, ratio)
        assert shown.canvas.get_scale() == shown.second.get_scale() == pytest.approx(scale * ratio / 1.5)
        assert np.array(shown.canvas.get_pan_rect()) == pytest.approx(part, abs=0.2) and not shown.auto_fit
        qtbot.waitUntil(lambda: fitted(shown.panels.panner), timeout=5000)
