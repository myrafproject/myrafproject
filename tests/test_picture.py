"""What a viewer keeps for the next one, and Save picture (issue #175)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from myrafgui import app, picture  # noqa: E402
from myrafgui.compare import CompareViewer  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.viewer import COLOURS, Viewer  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib.config import config  # noqa: E402


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """Two images of 20 rows and 40 columns: black left, white right; and one that cannot be read."""
    data = np.zeros((20, 40), dtype=np.float32)
    data[:, 20:] = 100
    paths = [tmp_path / "a.fits", tmp_path / "b.fits.gz", tmp_path / "broken.fits"]
    for path in paths[:2]:
        fits.PrimaryHDU(data).writeto(path)
    paths[2].write_bytes(paths[0].read_bytes()[:3000])
    return paths


@pytest.fixture
def window(qtbot: Any) -> Iterator[MainWindow]:
    main = app.create_window()
    qtbot.addWidget(main)
    main.resize(1200, 900)
    main.show()
    yield main


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _choose(monkeypatch: pytest.MonkeyPatch, path: Path | str, chosen: str = "") -> list[tuple[str, str]]:
    """Answer the file dialog with ``path``; return the names suggested and the formats offered."""
    asked: list[tuple[str, str]] = []

    def dialog(parent: Any, title: str, suggested: str, filters: str) -> tuple[str, str]:
        assert title == "Save picture"
        asked.append((suggested, filters))
        return str(path), chosen or filters.split(";;")[0]

    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", dialog)
    return asked


def _shown(window: MainWindow, qtbot: Any, path: Path) -> Viewer:
    viewer = window.display([path], path.name)
    qtbot.waitUntil(lambda: viewer.canvas.get_scale() > 1, timeout=5000)  # fitted
    return viewer


# ----- colours ---------------------------------------------------------------------------------


def _colours(viewer: Viewer) -> tuple[str, str, str, bool]:
    (scale,) = [name for name, button in viewer.scale_buttons.items() if button.isChecked()]
    assert viewer.canvas.get_rgbmap().get_hash_algorithm() == scale
    assert viewer.canvas.get_rgbmap().get_cmap().name == viewer.ui.colorMap.currentText()
    assert viewer.canvas.get_settings().get("color_map_invert") is viewer.ui.invert.isChecked()
    assert viewer.limit_buttons[viewer.limits].isChecked()
    return scale, viewer.limits, viewer.ui.colorMap.currentText(), viewer.ui.invert.isChecked()


def test_a_new_viewer_starts_with_the_colours_chosen_last(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    first = _shown(window, qtbot, files[0])
    assert _colours(first) == ("linear", "zscale", "gray", False)
    first.scale_buttons["asinh"].click()
    first.limit_buttons["minmax"].click()
    first.color_buttons["b"].click()
    first.ui.invert.click()
    other, both = _shown(window, qtbot, files[1]), window.compare(*files[:2])
    assert _colours(first) == _colours(other) == _colours(both) == ("asinh", "minmax", "ds9_b", True)
    assert other.levels() == both.levels() == (0, 100) and both.second.get_cut_levels() == (0, 100)
    assert both.second.get_rgbmap().get_cmap().name == "ds9_b" and other.color_buttons["b"].isChecked()
    other.ui.colorMap.setCurrentText("viridis")
    other.ui.colorMap.textActivated.emit("viridis")
    assert config.get(f"{COLOURS}.color_map") == "viridis" and _colours(first)[2] == "ds9_b"  # each keeps its own
    first.reset_view()  # the zoom, the angle and the contrast only
    assert _colours(first) == ("asinh", "minmax", "ds9_b", True)


def test_what_only_the_program_sets_is_not_kept(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    viewer = _shown(window, qtbot, files[0])
    viewer.set_scale("log")
    viewer.set_limits("99%")
    viewer.set_color_map("heat")
    assert [config.get(f"{COLOURS}.{name}") for name in ("scale", "limits", "color_map")] == [
        "linear", "zscale", "gray"]


def test_colours_that_are_not_known(window: MainWindow, qtbot: Any, files: list[Path],
                                    caplog: pytest.LogCaptureFixture) -> None:
    for name in ("scale", "limits", "color_map"):
        config.set(f"{COLOURS}.{name}", "mine")  # with myraf config, or by a later version
    assert _colours(_shown(window, qtbot, files[0])) == ("linear", "zscale", "gray", False)
    assert caplog.text.count("'mine' is not known") == 3 and config.get(f"{COLOURS}.scale") == "mine"


# ----- Save picture ------------------------------------------------------------------------------


@pytest.mark.parametrize("extension", [".png", ".jpg", ".JPEG"])
def test_save_what_is_shown(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path,
                            monkeypatch: pytest.MonkeyPatch, extension: str) -> None:
    viewer = _shown(window, qtbot, files[1])
    path = tmp_path / f"out{extension}"
    path.write_text("old")  # the dialog asked before replacing it
    asked = _choose(monkeypatch, path)
    assert window.save_picture() == path and "Saved out" in _messages(window)
    assert asked == [("b.png", "PNG, keeps every pixel (*.png);;JPEG (*.jpg *.jpeg);;PDF (*.pdf)")]
    saved = QtGui.QImage(str(path))
    side = viewer.canvas.get_window_size()[0]
    assert abs(saved.width() - side) <= 2 and saved.width() == pytest.approx(2 * saved.height(), abs=2)  # no edges
    left, right = (saved.pixelColor(saved.width() * part // 4, saved.height() // 2) for part in (1, 3))
    assert left.value() < 5 and right.value() > 250
    assert all(saved.pixelColor(x, y).value() < 5 for x in (2, 20) for y in (2, saved.height() - 3))


def test_the_part_shown_the_colours_and_the_marks(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    from astropy.table import QTable

    viewer = _shown(window, qtbot, files[0])
    before = viewer.picture().toImage()
    window.show_table(QTable({"image": [str(files[0])], "x": [10.0], "y": [10.0]}), "Stars").show_marks()
    marked = viewer.picture().toImage()
    assert marked.size() == before.size() and marked != before
    viewer.set_color_map("heat")
    viewer.ui.invert.setChecked(True)
    assert viewer.picture().toImage() != marked  # at once, though a redraw waits
    viewer.rotate(90)
    turned = viewer.picture()
    assert turned.height() == pytest.approx(2 * turned.width(), abs=2)
    viewer.canvas.scale_to(200.0, 200.0)
    assert viewer.picture().size() == viewer.canvas.get_widget().grab().size()  # a part of the image fills it


def test_pdf(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path,
             monkeypatch: pytest.MonkeyPatch) -> None:
    viewer = _shown(window, qtbot, files[0])
    _choose(monkeypatch, tmp_path / "out", "PDF (*.pdf)")  # the extension is that of the format chosen
    viewer.save_requested.emit()
    content = (tmp_path / "out.pdf").read_bytes()
    assert content.startswith(b"%PDF-") and content.count(b"/Type /Page\n") == 1
    shown = viewer.picture()
    box = content.split(b"/MediaBox [", 1)[1].split(b"]", 1)[0].split()
    ratio = 72 / 96 / shown.devicePixelRatio()
    assert [float(part) for part in box] == pytest.approx([0, 0, shown.width() * ratio, shown.height() * ratio], abs=1)


def test_compare_is_saved_with_the_names(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    both = window.compare(*files[:2])
    qtbot.waitUntil(lambda: both.canvas.get_scale() > 1, timeout=5000)
    asked = _choose(monkeypatch, tmp_path / "both.png")
    clean = both.picture().toImage()
    both._motion(both.canvas, None, 5.0, 5.0)  # the cursor's cross on the other image is no part of it
    window.save_picture(both)
    assert asked[0][0] == "a_b.png" and QtGui.QImage(str(tmp_path / "both.png")) == clean.convertToFormat(
        QtGui.QImage(str(tmp_path / "both.png")).format())
    one = picture.grab(both.canvas)
    assert clean.width() == pytest.approx(2 * one.width() + picture.GAP * one.devicePixelRatio(), abs=2)
    assert clean.height() > one.height()  # the names are above
    left, right = (clean.pixelColor(int(clean.width() * part), clean.height() // 2).value() for part in (0.1, 0.45))
    assert left < 5 and right > 250
    both.ui.difference.setChecked(True)
    assert both.picture().width() == pytest.approx(3 * picture.grab(both.canvas).width(), abs=30)
    broken = window.compare(files[0], files[2])
    qtbot.waitUntil(lambda: broken.canvas.get_scale() > 1, timeout=5000)
    assert broken.picture().width() == picture.grab(broken.canvas).width()  # the one there is


def test_nothing_is_saved(window: MainWindow, qtbot: Any, files: list[Path], tmp_path: Path,
                          monkeypatch: pytest.MonkeyPatch) -> None:
    window.ui.actionSavePicture.trigger()
    assert "Save picture: open an image first" in _messages(window)
    window.display([files[2]], "broken")
    assert window.save_picture() is None and "Save picture: broken.fits cannot be read" in _messages(window)
    window.compare(files[2], files[2])
    assert window.save_picture() is None and "neither image can be read" in _messages(window)
    viewer = _shown(window, qtbot, files[0])
    _choose(monkeypatch, "")  # cancelled
    assert window.save_picture(viewer) is None
    (tmp_path / "there.png").write_text("old")
    _choose(monkeypatch, tmp_path / "there")  # the dialog asked about another name
    assert window.save_picture(viewer) is None and "there.png exists; choose it to replace it" in _messages(window)
    _choose(monkeypatch, tmp_path / "nowhere" / "a.png")
    assert window.save_picture(viewer) is None and "The picture cannot be saved" in _messages(window)
    _choose(monkeypatch, tmp_path / "there.png")
    monkeypatch.setattr(picture, "FORMATS", {".png": "PNG"})
    monkeypatch.setattr(QtGui.QPixmap, "save", lambda *args: False)  # a full disk
    assert window.save_picture(viewer) is None and (tmp_path / "there.png").read_text() == "old"


def test_the_key_and_the_menu(window: MainWindow, qtbot: Any, files: list[Path],
                              monkeypatch: pytest.MonkeyPatch) -> None:
    viewer = _shown(window, qtbot, files[0])
    saved: list[Any] = []
    monkeypatch.setattr(window, "save_picture", lambda viewer=None: saved.append(viewer))
    window.activateWindow()
    viewer.canvas.get_widget().setFocus()
    qtbot.waitUntil(viewer.canvas.get_widget().hasFocus, timeout=5000)
    qtbot.keyClick(viewer.canvas.get_widget(), QtCore.Qt.Key.Key_S, QtCore.Qt.KeyboardModifier.ControlModifier)
    menus: list[Any] = []
    monkeypatch.setattr(viewer, "show_menu", lambda menu, position: menus.append(menu.actions()))
    viewer.open_menu(viewer.canvas, QtCore.QPointF(5, 5))
    next(action for action in menus[0] if action.text() == "Save picture…").trigger()
    window.ui.actionSavePicture.trigger()
    assert saved == [viewer, viewer, None]
    assert [action.text() for action in window.ui.menuView.actions()][:3] == ["Display", "Compare", "Save &picture…"]
    assert not isinstance(viewer, CompareViewer)
