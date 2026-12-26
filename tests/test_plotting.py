"""Plotting: files with no display, windows and the picker with matplotlib mocked."""

from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest
from PIL import Image

from myraflib import _plotting as P
from myraflib.errors import DisplayError
from myraflib.fits import Fits


def _draw_current() -> None:
    """Draw the current figure once, as an opened window would."""
    import matplotlib.pyplot as plt

    plt.gcf().canvas.draw()


@pytest.fixture
def window() -> Any:
    """Pretend a window can open; record plt.show instead of blocking."""
    with mock.patch("matplotlib.get_backend", return_value="TkAgg"), \
            mock.patch("matplotlib.pyplot.show", side_effect=_draw_current) as shown:
        yield shown


def test_limits() -> None:
    data = np.arange(100, dtype=float).reshape(10, 10)
    assert P.limits(data, scale=False) == (0.0, 99.0)
    low, high = P.limits(data)
    assert 0 <= low < high <= 99
    assert P.limits(np.full((3, 3), np.nan)) == (0.0, 1.0)
    assert P.limits(np.ones((3, 3)), scale=False) == (1.0, 2.0)  # flat image still gets a range


def test_show_to_file(sample: Fits, tmp_path: Path) -> None:
    sources = sample.extract(threshold=8)
    path = sample.show(sources=sources, output=tmp_path / "deep" / "preview.png")
    assert path == tmp_path / "deep" / "preview.png"
    with Image.open(path) as image:
        assert image.size == (800, 800)
    assert sample.show(scale=False, output=tmp_path / "plain.pdf").stat().st_size > 0
    assert sample.show(sources=[(1.0, 2.0), (3.0, 4.0)], output=tmp_path / "pairs.png").exists()
    sky = sample.pixels_to_skys([10.0], [20.0])
    with mock.patch.object(P, "show", return_value=None) as drawn:
        sample.show(sources=sky["sky"])
    assert drawn.call_args.kwargs["xs"] == pytest.approx([10.0])


def test_draw_origin_lower_and_marks(sample: Fits) -> None:
    from matplotlib.figure import Figure

    ax = Figure().add_subplot()
    artist = P.draw(ax, sample.data(), xs=[10.0], ys=[20.0], title="t")
    assert artist.origin == "lower" and ax.get_title() == "t"
    assert ax.collections[0].get_offsets().tolist() == [[10.0, 20.0]]


def test_no_window_message(sample: Fits) -> None:
    with pytest.raises(DisplayError, match=r"save to a file instead \(output=\.\.\.\)"):
        sample.show()
    with pytest.raises(DisplayError):
        sample.coordinate_picker()
    with pytest.raises(DisplayError):
        P.animate([sample.data()])


def test_show_window(sample: Fits, window: Any) -> None:
    assert sample.show() is None
    window.assert_called_once()


@pytest.mark.parametrize("backend", ["inline", "module://matplotlib_inline.backend_inline"])
def test_show_in_a_notebook(sample: Fits, backend: str) -> None:
    """A notebook has no windows: an image is drawn below the cell, but nobody can click on it or see it move."""
    with mock.patch("matplotlib.get_backend", return_value=backend), \
            mock.patch("matplotlib.pyplot.show", side_effect=_draw_current) as shown:
        assert sample.show() is None
        shown.assert_called_once()
        with pytest.raises(DisplayError):
            sample.coordinate_picker()
        with pytest.raises(DisplayError):
            P.animate([sample.data()])


def test_coordinate_picker(sample: Fits, window: Any) -> None:
    fake = mock.Mock()
    fake.get_positions.return_value = {"star": np.array([[10.5, 20.25], [30.0, 40.0]])}
    with mock.patch("mpl_point_clicker.clicker", return_value=fake) as clicker:
        table = sample.coordinate_picker()
    assert clicker.call_args.args[1] == ["star"]
    assert table.colnames == ["x", "y"] and table["x"].value.tolist() == [10.5, 30.0]
    fake.get_positions.return_value = {"star": np.empty((0, 2))}
    with mock.patch("mpl_point_clicker.clicker", return_value=fake):
        assert len(sample.coordinate_picker()) == 0


def test_animate_to_gif(tmp_path: Path) -> None:
    frames = [np.full((16, 16), value, dtype=float) + np.eye(16) for value in range(3)]
    path = P.animate(frames, titles=["a", "b", "c"], interval=100, output=tmp_path / "movie.gif", dpi=20)
    with Image.open(path) as image:
        assert image.n_frames == 3


def test_animate_window(window: Any) -> None:
    assert P.animate([np.zeros((4, 4)), np.ones((4, 4))]) is None
    window.assert_called_once()


def test_animate_errors() -> None:
    with pytest.raises(ValueError, match="no frames"):
        P.animate([])
    with pytest.raises(ValueError, match="one title"):
        P.animate([np.zeros((2, 2))], titles=["a", "b"])
