"""IRAF interpolants (_interp): properties that hold before the IRAF reference set exists."""

import numpy as np
import numpy.typing as npt
import pytest

from myraflib import _interp

Array = npt.NDArray[np.float64]

ALL = ("nearest", "linear", "poly3", "poly5", "spline3", "sinc", "lsinc", "drizzle")


def _grid(rows: int = 24, cols: int = 30) -> tuple[Array, Array]:
    """1-based pixel coordinates (x = column, y = row) of a block."""
    y, x = np.mgrid[1:rows + 1, 1:cols + 1].astype(np.float64)
    return x, y


def _random_block(rows: int = 24, cols: int = 30) -> npt.NDArray[np.float32]:
    return np.random.default_rng(3).uniform(100, 1000, size=(rows, cols)).astype(np.float32)


def _corners(x: Array, y: Array, half: float = 0.5) -> tuple[Array, Array]:
    """The four corners (counter-clockwise) of squares of side ``2 half`` centred at ``(x, y)``."""
    xs = np.stack([x - half, x + half, x + half, x - half], axis=-1)
    ys = np.stack([y - half, y - half, y + half, y + half], axis=-1)
    return xs.reshape(-1, 4), ys.reshape(-1, 4)


def _at(surface: _interp.Surface, x: Array, y: Array) -> npt.NDArray[np.float32]:
    if surface.interpolant == "drizzle":
        cx, cy = _corners(x, y)
        return _interp.evaluate(surface, cx, cy).reshape(x.shape)
    return _interp.evaluate(surface, x, y)


def _lsinc(block: npt.ArrayLike) -> _interp.Surface:
    return _interp.fit(block, "lsinc")


# ----- fitting ------------------------------------------------------------------------


@pytest.mark.parametrize("interpolant", ALL)
def test_pixel_centres_return_the_data(interpolant: str) -> None:
    block = _random_block()
    surface = _interp.fit(block, interpolant)
    x, y = _grid()
    inner = (slice(3, -3), slice(3, -3))
    values = _at(surface, x[inner], y[inner])
    assert values.dtype == np.float32
    if interpolant == "spline3":  # interpolating spline: equal to float32 rounding
        assert np.allclose(values, block[inner], rtol=2e-6)
    else:
        assert np.array_equal(values, block[inner])


def test_coefficient_layout() -> None:
    block = _random_block(6, 8)
    for interpolant, first, extra in (("nearest", 0, 0), ("linear", 0, 1), ("drizzle", 0, 1), ("poly3", 1, 3),
                                      ("poly5", 2, 5), ("spline3", 1, 3), ("sinc", 0, 0), ("lsinc", 0, 0)):
        surface = _interp.fit(block, interpolant)
        assert surface.coeff.shape == (6 + extra, 8 + extra)
        assert surface.first == first and surface.data_shape == (6, 8)
        assert surface.first_point == first * (8 + extra) + first
        if interpolant != "spline3":
            assert np.array_equal(surface.coeff[first:first + 6, first:first + 8], block)


def test_boundary_projection() -> None:
    block = _random_block(6, 8)
    linear = _interp.fit(block, "linear").coeff
    assert np.array_equal(linear[:6, 8], 2 * block[:, 7] - block[:, 6])
    assert np.array_equal(linear[6], 2 * linear[5] - linear[4])
    poly3 = _interp.fit(block, "poly3").coeff
    assert np.array_equal(poly3[1:7, 0], 2 * block[:, 0] - block[:, 1])
    assert np.array_equal(poly3[1:7, 10], 2 * block[:, 7] - block[:, 5])
    assert np.array_equal(poly3[8], 2 * poly3[6] - poly3[4])
    poly5 = _interp.fit(block, "poly5").coeff
    assert np.array_equal(poly5[2:8, 0], 2 * block[:, 0] - block[:, 2])
    assert np.array_equal(poly5[2:8, 12], 2 * block[:, 7] - block[:, 4])
    assert np.array_equal(poly5[10], 2 * poly5[7] - poly5[4])


def test_fit_errors() -> None:
    with pytest.raises(ValueError, match="interpolant="):
        _interp.fit(np.zeros((5, 5)), "cubic")
    with pytest.raises(ValueError, match="2-D"):
        _interp.fit(np.zeros(5), "linear")
    with pytest.raises(ValueError, match="at least 6 x 6"):
        _interp.fit(np.zeros((5, 9)), "poly5")
    with pytest.raises(ValueError, match="shift="):
        _interp.fit(np.zeros((5, 5)), "lsinc", nincr=1)


# ----- reproducing polynomials ----------------------------------------------------------


@pytest.mark.parametrize(("interpolant", "degree"), [
    ("linear", 1), ("poly3", 3), ("poly5", 5), ("spline3", 1), ("sinc", 0), ("lsinc", 0), ("drizzle", 0),
])
def test_polynomials_are_reproduced(interpolant: str, degree: int) -> None:
    """Each interpolant reproduces polynomials of its degree (in x and in y) between pixels."""
    def surface_function(x: Array, y: Array) -> Array:
        u, v = (x - 15) / 10, (y - 12) / 10
        return 500 + sum(30 / (p + 1) * (u ** p - 0.5 * v ** p) for p in range(1, degree + 1)) + 0 * x

    x, y = _grid()
    surface = _interp.fit(surface_function(x, y), interpolant)
    rng = np.random.default_rng(5)
    px, py = rng.uniform(8, 22, 200), rng.uniform(8, 16, 200)
    expected = surface_function(px, py)
    # float32 throughout: agreement to a few float32 roundings (kernel sums of up to 31 x 31 terms).
    assert np.allclose(_at(surface, px, py), expected, rtol=1e-5, atol=0)


def test_nearest_rounds_half_up() -> None:
    surface = _interp.fit(_random_block(), "nearest")
    block = surface.coeff
    assert _interp.evaluate(surface, [2.49, 2.5], [3.0, 3.0]).tolist() == [block[2, 1], block[2, 2]]


def test_sinc_follows_a_band_limited_signal() -> None:
    x, y = _grid(80, 80)
    signal = np.cos(2 * np.pi * 0.08 * x) * np.cos(2 * np.pi * 0.05 * y)
    surface = _interp.fit(signal, "sinc")
    px, py = np.random.default_rng(7).uniform(25, 55, (2, 300))
    expected = np.cos(2 * np.pi * 0.08 * px) * np.cos(2 * np.pi * 0.05 * py)
    assert np.allclose(_interp.evaluate(surface, px, py), expected, rtol=0, atol=2e-3)


def test_one_entry_lsinc_table_equals_sinc() -> None:
    block = _random_block(40, 40)
    dx, dy = 0.3, -0.45
    lsinc = _interp.fit(block, "lsinc", nincr=1, shift=(dx, dy))
    sinc = _interp.fit(block, "sinc")
    x, y = _grid(40, 40)
    px, py = x[15:25, 15:25] + dx, y[15:25, 15:25] + dy
    # Same weights, normalised in a different order: equal to float32 rounding of the data scale.
    scale = float(np.abs(block).max())
    assert np.allclose(_interp.evaluate(lsinc, px, py), _interp.evaluate(sinc, px, py), rtol=0, atol=1e-5 * scale)
    # The opposite offset gives different values, so the sign convention is checked too.
    opposite = _interp.fit(block, "lsinc", nincr=1, shift=(-dx, -dy))
    assert not np.allclose(_interp.evaluate(opposite, px, py), _interp.evaluate(sinc, px, py), rtol=1e-2)


def test_sinc_outside_the_block_is_zero() -> None:
    surface = _interp.fit(_random_block(), "sinc")
    assert _interp.evaluate(surface, [0.2, 40.0, 5.0], [5.0, 5.0, -1.0]).tolist() == [0.0, 0.0, 0.0]
    lsinc = _lsinc(_random_block())
    assert _interp.evaluate(lsinc, [0.2], [5.0]).tolist() == [0.0]


def test_sinctable_rows_are_normalised() -> None:
    table = _interp._sinctable(31, 21, None)
    assert table.shape == (21, 31)
    assert np.allclose(table.sum(axis=1), 1, atol=1e-6)
    assert table[10].tolist() == [0.0] * 15 + [1.0] + [0.0] * 15  # zero offset: the pixel itself


# ----- drizzle ---------------------------------------------------------------------------


def test_drizzle_area_weighted_average() -> None:
    block = _random_block()
    surface = _interp.fit(block, "drizzle")
    cx, cy = _corners(np.array([2.3]), np.array([2.0]))  # covers 0.7 of column 2 and 0.3 of column 3
    expected = 0.7 * block[1, 1] + 0.3 * block[1, 2]
    assert np.isclose(_interp.evaluate(surface, cx, cy)[0], expected, rtol=1e-6)
    # Orientation of the corners does not matter.
    assert np.isclose(_interp.evaluate(surface, cx[:, ::-1], cy[:, ::-1])[0], expected, rtol=1e-6)


def test_drizzle_pixfrac_and_bad_value() -> None:
    flat = np.full((10, 10), 42.0)
    small = _interp.fit(flat, "drizzle", pixfrac=(0.5, 0.5))
    assert small.pixfrac == (0.5, 0.5)
    assert _interp.fit(flat, "drizzle", pixfrac=(0.0, 3.0)).pixfrac == (0.001, 1.0)
    cx, cy = _corners(np.array([4.3, 6.0]), np.array([5.2, 6.0]))
    assert np.allclose(_interp.evaluate(small, cx, cy), 42.0)
    # A tiny output pixel between shrunken input pixels overlaps nothing: the bad value.
    tiny_x, tiny_y = _corners(np.array([4.5]), np.array([4.5]), half=0.01)
    bad = _interp.fit(flat, "drizzle", pixfrac=(0.5, 0.5), badval=-1.0)
    assert _interp.evaluate(bad, tiny_x, tiny_y).tolist() == [-1.0]


def test_drizzle_needs_corners() -> None:
    surface = _interp.fit(_random_block(), "drizzle")
    with pytest.raises(ValueError, match="four corners"):
        _interp.evaluate(surface, [3.0], [3.0])


# ----- evaluation ------------------------------------------------------------------------


def test_positions_outside_the_block_are_refused() -> None:
    surface = _interp.fit(_random_block(), "poly5")
    with pytest.raises(ValueError, match="wider margin"):
        _interp.evaluate(surface, [1.0], [-10.0])
    with pytest.raises(ValueError, match="same shape"):
        _interp.evaluate(surface, [1.0, 2.0], [1.0])


def test_chunks_give_the_same_result(monkeypatch: pytest.MonkeyPatch) -> None:
    surface = _interp.fit(_random_block(), "poly3")
    px, py = np.random.default_rng(9).uniform(4, 20, (2, 50))
    whole = _interp.evaluate(surface, px, py)
    monkeypatch.setattr(_interp, "_CHUNK", 7)
    assert np.array_equal(_interp.evaluate(surface, px, py), whole)


def test_evaluate_keeps_the_shape() -> None:
    surface = _interp.fit(_random_block(), "linear")
    x, y = _grid()
    assert _interp.evaluate(surface, x[2:5, 2:6] + 0.25, y[2:5, 2:6]).shape == (3, 4)


def test_nint_rounds_half_away_from_zero() -> None:
    values = np.array([-2.5, -1.5, -0.4, 0.5, 1.5, 2.49], dtype=np.float32)
    assert _interp._nint(values).tolist() == [-3, -2, 0, 1, 2, 2]
    assert _interp._int(np.array([-1.7, 1.7], dtype=np.float32)).tolist() == [-1, 1]


# ----- grid evaluation -------------------------------------------------------------------


@pytest.mark.parametrize("interpolant", ["linear", "poly3", "poly5", "spline3", "lsinc"])
def test_grid_matches_point_evaluation(interpolant: str) -> None:
    """IRAF's grid routines compute the same values as the point routines (in their own float32 order)."""
    block = _random_block(30, 40)
    surface = _interp.fit(block, interpolant)
    x = np.linspace(6.2, 33.7, 25, dtype=np.float32)
    y = np.linspace(7.4, 22.9, 9, dtype=np.float32)
    grid = _interp._GRID_EVALUATORS[interpolant](surface, x, y)
    gy, gx = np.meshgrid(y, x, indexing="ij")
    points = _interp.evaluate(surface, gx, gy)
    assert grid.shape == (9, 25) and grid.dtype == np.float32
    if interpolant == "lsinc":
        assert np.array_equal(grid, points)
    else:
        assert np.allclose(grid, points, rtol=0, atol=1e-5 * float(block.max()))


def test_grid_drizzle_matches_point_drizzle() -> None:
    block = _random_block(20, 20)
    surface = _interp.fit(block, "drizzle")
    centres_x = np.arange(4, 15, dtype=np.float64) + 0.3
    centres_y = np.arange(5, 12, dtype=np.float64) - 0.2
    x_pairs = np.stack([centres_x - 0.5, centres_x + 0.5], axis=1).astype(np.float32)
    y_pairs = np.stack([centres_y - 0.5, centres_y + 0.5], axis=1).astype(np.float32)
    grid = _interp._grid_drizzle(surface, x_pairs, y_pairs)
    gy, gx = np.meshgrid(centres_y, centres_x, indexing="ij")
    points = _at(surface, gx, gy)
    assert np.allclose(grid, points, rtol=1e-5)


def test_drizzle_x_with_pixfrac() -> None:
    row = np.array([[10.0, 20.0, 30.0, 40.0]], dtype=np.float32)
    lo = np.array([1.5, 1.2], dtype=np.float32)
    hi = np.array([2.5, 3.4], dtype=np.float32)
    full = _interp._drizzle_x(row, lo, hi, np.float32(1.0), np.float32(-1.0))
    assert np.allclose(full, [20.0, (0.3 * 10 + 20 + 0.9 * 30) / 2.2], rtol=1e-6)
    half = _interp._drizzle_x(row, lo, hi, np.float32(0.5), np.float32(-1.0))
    # Shrunken pixels cover [k - 0.25, k + 0.25]: the first interval holds all of pixel 2; the second
    # 0.05 of pixel 1, all of 2 and 3. An interval between shrunken pixels gets badval.
    assert half[0, 0] == 20.0
    assert np.isclose(half[0, 1], (0.05 * 10 + 0.5 * 20 + 0.5 * 30) / 1.05, rtol=1e-5)
    gap = _interp._drizzle_x(row, np.array([2.3], np.float32), np.array([2.7], np.float32),
                             np.float32(0.5), np.float32(-1.0))
    assert gap[0, 0] == -1.0


# ----- imshift ---------------------------------------------------------------------------


def test_whole_shift() -> None:
    shape = (20, 30)
    assert _interp.whole_shift(2.5, -2.5, "nearest", shape) == (3, -3)  # nint: half away from zero
    assert _interp.whole_shift(1.49, 0.0, "nearest", shape) == (1, 0)
    assert _interp.whole_shift(3.0, -4.0, "poly5", shape) == (3, -4)
    assert _interp.whole_shift(3.0, -4.25, "poly5", shape) is None
    for x_shift, y_shift in ((31.0, 0.0), (0.0, -21.0)):
        with pytest.raises(ValueError, match="out of bounds"):
            _interp.whole_shift(x_shift, y_shift, "linear", shape)
    with pytest.raises(ValueError, match="whole_shift"):
        _interp.imshift(np.zeros(shape), 0.5, 0.5, "nearest", "nearest")


def test_fp_equal() -> None:
    assert _interp._fp_equal(2.0, 2.0) and _interp._fp_equal(3.0, 3.0 + 1e-15)
    assert not _interp._fp_equal(3.0, 3.0 + 1e-12) and not _interp._fp_equal(0.0, 1e-300)
    assert not _interp._fp_equal(9.999999999999998, 10.0)  # different decimal exponents


def test_imshift_moves_a_point_the_right_way() -> None:
    data = np.zeros((40, 37), dtype=np.float32)  # 40 lines: blocks of 16, 16 and 8
    data[20, 10] = 1.0
    out = _interp.imshift(data, 2.25, -1.0 + 0.5, "linear", "constant", 0.0)
    assert out.shape == data.shape and out.dtype == np.float32
    assert np.isclose(out.sum(), 1.0)
    # x: 10 + 2.25 splits 0.75 / 0.25 over columns 12 and 13; y: 20 - 0.5 splits 0.5 / 0.5 over lines 19 and 20.
    expected = np.zeros_like(data)
    expected[19:21, 12] = 0.75 * 0.5
    expected[19:21, 13] = 0.25 * 0.5
    assert np.allclose(out, expected, atol=1e-7)


@pytest.mark.parametrize(("interpolant", "degree"), [
    ("linear", 1), ("poly3", 3), ("poly5", 5), ("spline3", 1), ("sinc", 0), ("lsinc", 0), ("drizzle", 0),
])
@pytest.mark.parametrize("boundary", ["nearest", "reflect"])
def test_imshift_reproduces_shifted_polynomials(interpolant: str, degree: int, boundary: str) -> None:
    def surface(x: Array, y: Array) -> Array:
        u, v = (x - 25) / 15, (y - 20) / 15
        return 400 + sum(20 / (p + 1) * (u ** p + 0.7 * v ** p) for p in range(1, degree + 1)) + 0 * x

    x, y = _grid(41, 50)
    x_shift, y_shift = 1.3, -2.6
    out = _interp.imshift(surface(x, y), x_shift, y_shift, interpolant, boundary)
    inner = (slice(8, -8), slice(8, -8))  # away from the boundary extension
    expected = surface(x - x_shift, y - y_shift)
    assert np.allclose(out[inner], expected[inner], rtol=1e-5, atol=0)


@pytest.mark.parametrize("interpolant", ["linear", "spline3"])
def test_imshift_agrees_with_the_fast_path(interpolant: str) -> None:
    """IRAF's linear and the scipy one are the same interpolant; spline3 differs only by its end conditions."""
    from scipy import ndimage

    data = _random_block(60, 50).astype(np.float64)
    out = _interp.imshift(data, 1.75, -0.4, interpolant, "nearest")
    fast = ndimage.shift(data, (-0.4, 1.75), order=1 if interpolant == "linear" else 3, mode="nearest")
    inner = (slice(20, -20), slice(20, -20))
    tolerance = 1e-4 if interpolant == "linear" else 1e-3
    assert np.allclose(out[inner], fast[inner], rtol=0, atol=tolerance * float(data.max()))


def test_imshift_sinc_follows_a_band_limited_signal() -> None:
    x, y = _grid(70, 70)
    signal = np.cos(2 * np.pi * 0.07 * x) * np.cos(2 * np.pi * 0.04 * y)
    out = _interp.imshift(signal, 0.5, -0.25, "sinc", "reflect")
    expected = np.cos(2 * np.pi * 0.07 * (x - 0.5)) * np.cos(2 * np.pi * 0.04 * (y + 0.25))
    inner = (slice(20, -20), slice(20, -20))
    assert np.allclose(out[inner], expected[inner], rtol=0, atol=2e-3)
    assert np.array_equal(out, _interp.imshift(signal, 0.5, -0.25, "lsinc", "reflect"))  # imshift: same table


def test_imshift_boundaries() -> None:
    data = _random_block(20, 24)
    constant = _interp.imshift(data, 3.5, 0.0, "linear", "constant", 7.0)
    assert np.all(constant[:, :3] == 7.0)  # filled entirely from outside the image
    wrapped = _interp.imshift(data, 12.5, -7.5, "linear", "wrap")
    assert np.isclose(wrapped.sum(), data.sum(), rtol=1e-5)  # nothing leaves a wrapped image
    beyond = _interp.imshift(data, 24.0 + 0.5 - 24.0, 0.0, "linear", "wrap")
    assert np.allclose(beyond, _interp.imshift(data, 0.5, 0.0, "linear", "wrap"))


def test_imshift_drizzle_keeps_flux() -> None:
    data = _random_block(40, 40)
    out = _interp.imshift(data, 0.3, 0.6, "drizzle", "nearest")
    inner = (slice(5, -5), slice(5, -5))
    assert np.isclose(out[inner].sum(), _interp.imshift(data, 0.3, 0.6, "linear", "nearest")[inner].sum(),
                      rtol=1e-3)


def test_imshift_integer_input() -> None:
    data = (_random_block(20, 20)).astype(np.uint16)
    out = _interp.imshift(data, 0.5, 0.5, "poly3", "nearest")
    assert out.dtype == np.float32
    assert np.allclose(out, _interp.imshift(data.astype(np.float32), 0.5, 0.5, "poly3", "nearest"))


# ----- geotran ---------------------------------------------------------------------------


Pixels32 = npt.NDArray[np.float32]


def _identity(x: Pixels32, y: Pixels32) -> tuple[Pixels32, Pixels32]:
    return x, y


def test_rotation_mapping() -> None:
    shape = (30, 41)
    x, y = (a.astype(np.float32) for a in _grid(*shape))  # 1-based
    in_x, in_y = _interp.rotation_mapping(shape, 0.0)(x, y)
    assert in_x.dtype == np.float32 and np.array_equal(in_x, x) and np.array_equal(in_y, y)
    # Output pixels sample the input turned back by the angle about the centre (21, 15.5), 1-based.
    angle = 30.0
    in_x, in_y = _interp.rotation_mapping(shape, angle)(x, y)
    theta = np.deg2rad(angle)
    dx, dy = x - 21.0, y - 15.5
    assert np.allclose(in_x, 21.0 + np.cos(theta) * dx + np.sin(theta) * dy, atol=2e-5)
    assert np.allclose(in_y, 15.5 - np.sin(theta) * dx + np.cos(theta) * dy, atol=2e-5)


def test_geo_margin_and_first_pixel() -> None:
    shape = (20, 30)
    assert _interp._geo_margin(_identity, "linear", shape) == 3
    assert _interp._geo_margin(_identity, "spline3", shape) == 16
    assert _interp._geo_margin(_identity, "sinc", shape) == 31 == _interp._geo_margin(_identity, "lsinc", shape)
    assert _interp._geo_margin(_identity, "drizzle", shape) == 3

    def magnify(x: Pixels32, y: Pixels32) -> tuple[Pixels32, Pixels32]:
        return x * np.float32(10), y * np.float32(10)

    assert _interp._geo_margin(magnify, "drizzle", shape) == 9  # 10 (n - 1) / n, truncated
    assert _interp._first_pixel(5.7, 3) == 2
    assert _interp._first_pixel(2.5, 3) == -2  # int(2.5) - 3 = -1, one more below 1
    assert _interp._first_pixel(-0.5, 3) == -4  # int truncates towards 0


@pytest.mark.parametrize("interpolant", ["nearest", "linear", "poly3", "poly5", "spline3", "sinc", "lsinc",
                                         "drizzle"])
def test_geotran_identity_returns_the_data(interpolant: str) -> None:
    data = _random_block(23, 29)
    out = _interp.geotran(data, _identity, data.shape, interpolant, "nearest")
    assert out.shape == data.shape and out.dtype == np.float32
    assert np.allclose(out, data, rtol=1e-6, atol=0)


@pytest.mark.parametrize("interpolant", ["nearest", "linear", "poly3", "poly5", "lsinc", "drizzle"])
def test_geotran_blocks_do_not_change_local_interpolants(interpolant: str) -> None:
    data = _random_block(37, 41)
    mapping = _interp.rotation_mapping(data.shape, 17.0)
    whole = _interp.geotran(data, mapping, data.shape, interpolant, "reflect")
    blocked = _interp.geotran(data, mapping, data.shape, interpolant, "reflect", block=9)
    # Positions are moved to each block's subraster in float32: their last bit (~4e-6 pixel here) may differ,
    # which this noise (slopes up to ~900 per pixel) turns into a few 1e-3.
    assert np.allclose(whole, blocked, rtol=0, atol=1e-5 * float(data.max()))


@pytest.mark.parametrize(("interpolant", "degree"), [
    ("linear", 1), ("poly3", 3), ("poly5", 5), ("spline3", 1), ("sinc", 0), ("lsinc", 0), ("drizzle", 0),
])
def test_geotran_rotates_polynomials(interpolant: str, degree: int) -> None:
    def surface(x: Array, y: Array) -> Array:
        u, v = (x - 25) / 15, (y - 20) / 15
        return 400 + sum(20 / (p + 1) * (u ** p + 0.7 * v ** p) for p in range(1, degree + 1)) + 0 * x

    shape = (41, 50)
    mapping = _interp.rotation_mapping(shape, 25.0)
    out = _interp.geotran(surface(*_grid(*shape)), mapping, shape, interpolant, "nearest")
    x, y = (a.astype(np.float32) for a in _grid(*shape))
    in_x, in_y = mapping(x, y)  # 1-based, like the data's coordinates
    expected = surface(in_x.astype(np.float64), in_y.astype(np.float64))
    inner = (slice(12, -12), slice(12, -12))  # away from where the rotation reaches outside the image
    assert np.allclose(out[inner], expected[inner], rtol=1e-5, atol=0)


def test_geotran_constant_boundary_and_other_shape() -> None:
    data = _random_block(20, 20)

    def outside(x: Pixels32, y: Pixels32) -> tuple[Pixels32, Pixels32]:
        return x + np.float32(100.5), y

    out = _interp.geotran(data, outside, (12, 15), "linear", "constant", 7.0)
    assert out.shape == (12, 15) and np.all(out == 7.0)


@pytest.mark.parametrize(("boundary", "expected"), [
    ("nearest", [0, 0, 0, 1, 2, 3, 3, 3]),
    ("constant", [0, 0, 0, 1, 2, 3, 3, 3]),  # filled with the constant afterwards
    ("wrap", [2, 3, 0, 1, 2, 3, 0, 1]),
    ("reflect", [2, 1, 0, 1, 2, 3, 2, 1]),  # mirrored about the edge pixel
])
def test_boundary_index(boundary: str, expected: list[int]) -> None:
    index = np.arange(-2, 6, dtype=np.int64)
    assert _interp.boundary_index(index, 4, boundary).tolist() == expected


def test_boundary_index_single_pixel_axis() -> None:
    index = np.array([-3, 0, 4], dtype=np.int64)
    with np.errstate(all="raise"):  # no division by 0
        for boundary in ("nearest", "wrap", "reflect"):
            assert _interp.boundary_index(index, 1, boundary).tolist() == [0, 0, 0]
