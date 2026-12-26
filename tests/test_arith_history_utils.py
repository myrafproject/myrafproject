"""Arithmetic, history entries and the utils helpers."""

import ast
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.io import fits
from astropy.table import MaskedColumn, QTable
from astropy.time import Time
from astropy.nddata import CCDData, StdDevUncertainty, VarianceUncertainty
from astropy.utils.masked import Masked

from myraflib import __version__, _arith, _geometry, _header
from myraflib.errors import (
    ApiKeyError, DisplayError, NotSolvedError, OperatorError, OverCorrectionError, ShapeMismatchError,
    UnitMismatchError,
)
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray
from myraflib.utils import FAST_INTERPOLANTS, Checker, Fixer

# ----- arithmetic ----------------------------------------------------------


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (lambda a: a + 2, lambda d: d + 2),
        (lambda a: 2 + a, lambda d: 2 + d),
        (lambda a: a - 2, lambda d: d - 2),
        (lambda a: 2 - a, lambda d: 2 - d),
        (lambda a: a * 2, lambda d: d * 2),
        (lambda a: 2 * a, lambda d: 2 * d),
        (lambda a: a / 2, lambda d: d / 2),
        (lambda a: 2 / (a + 1), lambda d: 2 / (d + 1)),
        (lambda a: a ** 2, lambda d: d ** 2),
    ],
)
def test_operators_with_numbers(small: Fits, result, expected) -> None:  # type: ignore[no-untyped-def]
    data = small.data().astype(np.float64)
    out = result(small)
    assert out.data().dtype == np.float32
    assert np.allclose(out.data(), expected(data))


def test_operators_with_images_and_arrays(small: Fits) -> None:
    data = small.data().astype(np.float32)
    assert np.allclose((small + small).data(), 2 * data)
    assert np.allclose((small - small).data(), 0)
    assert np.allclose((small * np.full(data.shape, 3)).data(), 3 * data)


def test_original_is_unchanged(small: Fits) -> None:
    before = small.data().copy()
    _ = small * 10
    assert np.array_equal(small.data(), before)
    assert small.history() == []


def test_integers_do_not_overflow() -> None:
    image = Fits.from_data_header(np.full((2, 2), 40000, np.uint16))
    assert (image * 2).data()[0, 0] == 80000


def test_wcs_and_header_kept(small: Fits) -> None:
    out = small + 1
    assert out.pure_header()["OBJECT"] == "test"
    assert out.pure_header()["CRVAL1"] == 10.0


def test_shape_mismatch(small: Fits) -> None:
    with pytest.raises(ShapeMismatchError):
        small + Fits.from_data_header(np.zeros((2, 2)))
    with pytest.raises(ShapeMismatchError):
        small + np.zeros((2, 2))


def test_unit_mismatch() -> None:
    a = CCDData(np.ones((2, 2)), unit="adu")
    b = CCDData(np.ones((2, 2)), unit="electron")
    with pytest.raises(UnitMismatchError):
        _arith.imarith(a, b, "+")
    with pytest.raises(UnitMismatchError):
        _arith.imarith(a, b, "-")
    assert _arith.imarith(a, b, "*").unit == u.adu * u.electron
    assert _arith.imarith(a, b, "/").unit == u.adu / u.electron
    assert _arith.imarith(a, 2, "**").unit == u.adu**2


def test_an_operand_of_another_class_on_either_side() -> None:
    image = Fits.from_data_header(np.full((2, 3), 10.0))
    images = FitsArray([image, image + 1])
    for result, expected in ((image + images, [20, 21]), (image - images, [0, -1]), (images - image, [0, 1])):
        assert isinstance(result, FitsArray) and [one.data()[0, 0] for one in result] == expected
    twos = np.full((2, 3), 2.0)
    for one in (twos * image, image * twos, np.float64(2) * image, twos[0, 0] * image):
        assert isinstance(one, Fits) and np.all(one.data() == 20)
    for many in (twos * images, np.float64(2) * images):
        assert isinstance(many, FitsArray) and [one.data()[0, 0] for one in many] == [20, 22]


def test_a_quantity_keeps_its_unit() -> None:
    image = Fits.from_data_header(np.full((2, 3), 10.0))
    for result, value, unit in (
            (image * (2 * u.s), 20, u.adu * u.s), ((2 * u.s) * image, 20, u.adu * u.s),
            (image / (2 * u.s), 5, u.adu / u.s),
            (image + 5 * u.adu, 15, u.adu), (50 * u.adu - image, 40, u.adu), (image * (50 * u.percent), 5, u.adu),
            (image + np.full((2, 3), 5) * u.adu, 15, u.adu), (image**(2 * u.one), 100, u.adu**2),
            (FitsArray([image])[0] / (4 * u.adu), 2.5, u.one)):
        assert isinstance(result, Fits) and np.all(result.data() == value) and result.ccd().unit == unit
    scaled = Fits(ccd=CCDData(np.ones((2, 3)), unit="m")) + 50 * u.cm
    assert np.all(scaled.data() == 1.5) and scaled.ccd().unit == u.m
    for bad in (lambda: image + 5 * u.min, lambda: 5 * u.min - image, lambda: FitsArray([image]) + 5 * u.min):
        with pytest.raises(UnitMismatchError, match="min"):
            bad()
    with pytest.raises(OperatorError, match="plain number"):
        image**(2 * u.s)


def test_power_restrictions(small: Fits) -> None:
    with pytest.raises(OperatorError):
        small ** small
    with pytest.raises(OperatorError):
        small.imarith(2, "**", reverse=True)
    with pytest.raises(TypeError):
        2 ** small  # type: ignore[operator]


def test_bad_operator(small: Fits) -> None:
    with pytest.raises(OperatorError):
        small.imarith(2, "%")


def test_uncertainty_propagation() -> None:
    a = CCDData(np.full((2, 2), 4.0), unit="adu", uncertainty=StdDevUncertainty(np.full((2, 2), 0.3)))
    b = CCDData(np.full((2, 2), 2.0), unit="adu", uncertainty=VarianceUncertainty(np.full((2, 2), 0.16)))
    assert np.allclose(_arith.imarith(a, b, "+").uncertainty.array, 0.5)
    assert np.allclose(_arith.imarith(a, b, "*").uncertainty.array, np.hypot(2 * 0.3, 4 * 0.4))
    assert np.allclose(_arith.imarith(a, b, "/").uncertainty.array, np.hypot(0.3 / 2, 4 * 0.4 / 4))
    assert np.allclose(_arith.imarith(a, 2, "**").uncertainty.array, 2 * 4 * 0.3)
    assert np.allclose(_arith.imarith(a, 5, "+").uncertainty.array, 0.3)
    assert _arith.imarith(CCDData(np.ones((2, 2)), unit="adu"), 1, "+").uncertainty is None


def test_masks_are_combined() -> None:
    a = CCDData(np.ones((2, 2)), unit="adu", mask=np.array([[True, False], [False, False]]))
    b = CCDData(np.ones((2, 2)), unit="adu", mask=np.array([[False, False], [False, True]]))
    assert _arith.imarith(a, b, "+").mask.tolist() == [[True, False], [False, True]]
    assert _arith.imarith(a, 1, "+").mask.tolist() == [[True, False], [False, False]]
    assert _arith.imarith(CCDData(np.ones((2, 2)), unit="adu"), 1, "+").mask is None


# ----- history ----------------------------------------------------------------


def test_make_entry_format() -> None:
    when = datetime(2026, 12, 9, 14, 2, 11, tzinfo=UTC)
    entry = _header.make_entry("shift", {"xs": 1.5, "ys": [1, 2], "pair": (3,), "name": "a#b"}, now=when)
    assert entry.endswith(f"# {__version__} 2026-12-09T14:02:11Z")
    assert entry.startswith("shift(xs=1.5, ys=[1, 2], pair=(3,), name='a#b')")


def test_format_value_of_fits(small: Fits) -> None:
    assert _header.format_value(small) == f"Fits({small.label!r})"
    assert _header.format_value((1, 2)) == "(1, 2)"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (list(np.linspace(1, 800, 2000)), "[1.0, 1.3996998499249624, 1.7993996998499249, ..., 800.0]"),
        (tuple(range(10)), "(0, 1, 2, ..., 9)"),
        ([1, 2, 3, 4], "[1, 2, 3, 4]"),
        (np.float64(2.5), "2.5"),
        (np.int16(3), "3"),
        (np.zeros((20, 30), np.float32), "array(shape=(20, 30), dtype='float32')"),
        (30 * u.min, "Quantity(30.0, 'min')"),
        (np.arange(3.0) * u.s, "Quantity(array(shape=(3,), dtype='float64'), 's')"),
        (SkyCoord(85.25 * u.deg, -2.45 * u.deg), "SkyCoord(85.25, -2.45, unit='deg', frame='icrs')"),
        (SkyCoord([1, 2] * u.deg, [3, 4] * u.deg), "SkyCoord(shape=(2,), frame='icrs')"),
        (Time("2020-01-01T22:00:00", scale="utc"), "Time('2020-01-01T22:00:00.000', scale='utc')"),
        (Time(["2020-01-01", "2020-01-02"]), "Time(shape=(2,), scale='utc')"),
        (QTable({"x": [1.0, 2.0], "y": [3.0, 4.0]}), "QTable(length=2, names=['x', 'y'])"),
        ({"a": 1, "b": [1, 2, 3, 4, 5]}, "{'a': 1, 'b': [1, 2, 3, ..., 5]}"),
        ({str(i): i for i in range(6)}, "{'0': 0, '1': 1, '2': 2, ...: ...}"),
        ("/data/Gökçe/a.fits", r"'/data/G\xf6k\xe7e/a.fits'"),
        (None, "None"),
        (object, "type(...)"),
    ],
)
def test_format_value_is_short_valid_ascii_python(value: Any, expected: str) -> None:
    text = _header.format_value(value)
    assert text == expected
    assert text.isascii() and text.isprintable()
    ast.parse(text)  # valid Python


def test_format_value_of_earth_location() -> None:
    place = EarthLocation.from_geodetic(-17.88 * u.deg, 28.76 * u.deg, 2396 * u.m)
    text = _header.format_value(place)
    assert text.startswith("EarthLocation.from_geodetic(lon=-17.88")
    rebuilt = eval(text, {"EarthLocation": EarthLocation})  # the summary rebuilds the place
    assert rebuilt.lat.deg == pytest.approx(28.76) and rebuilt.height.to_value(u.m) == pytest.approx(2396)
    many = EarthLocation.from_geodetic([1, 2] * u.deg, [3, 4] * u.deg)
    assert _header.format_value(many) == "EarthLocation(shape=(2,))"


def test_long_entries_are_capped() -> None:
    many = [f"/data/night/frame_{index:05d}_with_a_long_name.fits" for index in range(4)]
    entry = _header.make_entry("combine", {"files": many, "path": "x" * 900, "method": "average"})
    assert len(entry) <= 8 * _header._CHUNK
    assert "path=..." in entry and "files=['/data/night/frame_00000" in entry and "method='average'" in entry
    ast.parse(_header.split_entry(entry)[0])
    header = fits.Header()
    _header.add_entry(header, entry)
    assert len(_header.history_cards(header)) <= 9  # 8 cards, plus one if a split had to avoid a space
    assert _header.myraf_entries(header) == [entry]
    hopeless = _header.make_entry("f", {f"argument_{i}": "y" * 100 for i in range(20)})
    assert hopeless.startswith("f(argument_0=..., argument_1=...")  # longest (then first) values go; names stay
    assert len(hopeless) <= 8 * _header._CHUNK


def test_history_of_astropy_arguments(tmp_path: Path) -> None:
    header = fits.Header({"DATE-OBS": "2020-01-01T21:59:30", "EXPTIME": 60.0})
    image = Fits.from_data_header(np.zeros((8, 8), np.float32), header)
    place = EarthLocation.from_geodetic(-17.88 * u.deg, 28.76 * u.deg, 2396 * u.m)
    timed = image.set_timing(target=SkyCoord(85.25 * u.deg, -2.45 * u.deg), location=place)  # raised before
    saved = timed.save(tmp_path / "t.fits")
    assert saved.history()[-1].startswith("set_timing(target=SkyCoord(85.25, -2.45, unit='deg', frame='icrs'), "
                                          "location=EarthLocation.from_geodetic(lon=-17.88")
    assert image.shift_time(30 * u.min).history()[-1].startswith("shift_time(amount=Quantity(30.0, 'min')")


def test_long_entries_continue_and_join() -> None:
    header = fits.Header()
    long_path = "/data/" + "very_long_directory_name_" * 8 + "file #1.fits"
    entry = _header.make_entry("zero_correction", {"zero": long_path, "method": "median"})
    _header.add_entry(header, entry)
    _header.add_entry(header, _header.make_entry("bin", {"factor": 2}))
    cards = _header.history_cards(header)
    assert len(cards) > 3
    assert all(card.startswith(_header.PREFIX) and len(card) <= 72 for card in cards)
    entries = _header.myraf_entries(header)
    assert entries[0] == entry
    assert entries[1].startswith("bin(factor=2)")


def test_split_entry_ignores_hash_inside_strings() -> None:
    command, comment = _header.split_entry("f(path='/a/#b.fits') # 4.0.0 2026-12-09T14:02:11Z")
    assert command == "f(path='/a/#b.fits')"
    assert comment == "4.0.0 2026-12-09T14:02:11Z"
    assert _header.split_entry("f(x=1)") == ("f(x=1)", "")


def test_incomplete_entry_is_still_returned() -> None:
    header = fits.Header()
    header.add_history("MYRaf: broken(entry")
    header.add_history("not MYRaf")
    assert _header.myraf_entries(header) == ["broken(entry"]


def test_entry_with_unbalanced_quote_is_not_complete() -> None:
    assert not _header._is_complete("f(x='oops) # 4.0.0 2026-12-09T14:02:11Z")


def test_history_written_through_save(tmp_path: Path, small: Fits) -> None:
    result = ((small + 1) * 2).save(tmp_path / "h.fits")
    assert [entry.split("(")[0] for entry in result.history()] == ["imarith", "imarith"]


# ----- utils ------------------------------------------------------------------


def test_checker() -> None:
    Checker.operator("+")
    with pytest.raises(OperatorError):
        Checker.operator("//")
    Checker.shape((2, 3), (2, 3))
    with pytest.raises(ShapeMismatchError):
        Checker.shape((2, 3), (3, 2))
    Checker.number("1.5e3")
    Checker.number(7)
    for bad in ("05:41:00", None, "abc"):
        with pytest.raises(ValueError):
            Checker.number(bad)
    with pytest.raises(DisplayError, match="save to a file instead"):
        Checker.display()  # tests run on Agg
    with mock.patch("matplotlib.get_backend", return_value="QtAgg"):
        Checker.display()
    Checker.positive(0.5)
    for bad in (0, -1.0, float("nan"), float("inf"), "2"):
        with pytest.raises(ValueError, match="above zero"):
            Checker.positive(bad)  # type: ignore[arg-type]
    for good in (0, -1.5, np.float32(2)):
        Checker.finite(good)
    for bad in (float("nan"), float("inf"), "2", None, np.ma.masked):
        with pytest.raises(ValueError, match="gain=.* must be a finite number"):
            Checker.finite(bad, "gain")  # type: ignore[arg-type]
    Checker.choice("mode", "a", ["a", "b"])
    with pytest.raises(ValueError):
        Checker.choice("mode", "c", ["a", "b"])


def test_checker_resampling() -> None:
    for interpolant in ("nearest", "linear", "spline3"):
        Checker.resampling(interpolant, "constant", False)
    with pytest.raises(ValueError, match="no fast equivalent"):
        Checker.resampling("poly5", "nearest", False)
    with pytest.raises(ValueError, match="interpolant="):
        Checker.resampling("cubic", "nearest", False)
    with pytest.raises(ValueError, match="boundary="):
        Checker.resampling("linear", "edge", False)
    for interpolant in ("poly3", "poly5", "sinc", "lsinc", "drizzle"):  # IRAF's own interpolants
        Checker.resampling(interpolant, "reflect", True)
    with pytest.raises(ValueError, match="interpolant="):
        Checker.resampling("cubic", "nearest", True)
    # The fast names are exactly the ones _geometry can resample.
    assert tuple(_geometry._SPLINE_ORDER) == FAST_INTERPOLANTS


def test_checker_not_corrected() -> None:
    header = fits.Header({"ZEROCOR": "done"})
    Checker.not_corrected(header, "DARKCOR", "dark", False)
    Checker.not_corrected(None, "ZEROCOR", "zero", False)
    Checker.not_corrected(header, "ZEROCOR", "zero", True)
    with pytest.raises(OverCorrectionError, match="already zero corrected .*force=True"):
        Checker.not_corrected(header, "ZEROCOR", "zero", False)


def test_checker_solved(small: Fits) -> None:
    Checker.solved(small.ccd())
    unsolved = Fits.from_data_header(np.zeros((3, 3))).ccd()
    with pytest.raises(NotSolvedError, match="the image has no celestial WCS"):
        Checker.solved(unsolved)
    with pytest.raises(NotSolvedError, match="the reference has no celestial WCS"):
        Checker.solved(unsolved, "reference")


def test_checker_api_key() -> None:
    Checker.api_key("abc123")
    for missing in (None, ""):
        with pytest.raises(ApiKeyError, match="nova.astrometry.net"):
            Checker.api_key(missing)


def test_checker_shift_bounds() -> None:
    Checker.shift_bounds(30.0, -20.0, (20, 30))  # the whole width and height are allowed
    with pytest.raises(ValueError, match="x shift 30.5 is out of bounds"):
        Checker.shift_bounds(30.5, 0.0, (20, 30))
    with pytest.raises(ValueError, match="y shift -21 is out of bounds"):
        Checker.shift_bounds(0.0, -21, (20, 30))


def test_fixer_to_list() -> None:
    assert Fixer.to_list(3) == [3]
    assert Fixer.to_list("abc") == ["abc"]
    assert Fixer.to_list((1, 2)) == [1, 2]


class _PandasLike(dict):  # type: ignore[type-arg]
    """A table found by its ``columns`` attribute, as a pandas DataFrame is (pandas is not a dependency)."""

    @property
    def columns(self) -> list[str]:
        return list(self)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"xs": QTable({"x_centroid": [1.0, 2.0], "y_centroid": [3.0, 4.0]})},
        {"xs": QTable({"x": [1.0, 2.0] * u.pix, "y": [3.0, 4.0] * u.pix})},
        {"xs": _PandasLike({"xcentroid": [1.0, 2.0], "ycentroid": [3.0, 4.0]})},
        {"xs": [(1.0, 3.0), (2.0, 4.0)]},
        {"xs": [1, 2], "ys": [3, 4]},
        {"xs": np.array([1.0, 2.0]), "ys": np.array([3.0, 4.0])},
    ],
)
def test_fixer_positions(kwargs: dict[str, Any]) -> None:
    xs, ys = Fixer.positions(**kwargs)
    assert xs.tolist() == [1, 2] and ys.tolist() == [3, 4] and xs.dtype == np.float64


def test_fixer_positions_are_nan_where_they_are_masked() -> None:
    for column in (MaskedColumn([1.0, 0.0], mask=[False, True]), MaskedColumn([1, 0], mask=[False, True], unit="pix"),
                   Masked([1.0, 0.0] * u.pix, mask=[False, True])):
        xs, ys = Fixer.positions(QTable({"x": column, "y": [3.0, 4.0]}))
        assert xs.tolist() == pytest.approx([1, np.nan], nan_ok=True) and ys.tolist() == [3, 4]


def test_fixer_positions_single_and_errors() -> None:
    assert [a.tolist() for a in Fixer.positions(5, 6)] == [[5], [6]]
    assert [a.tolist() for a in Fixer.positions((5, 6))] == [[5], [6]]
    table = QTable({"x": [1.0], "y": [2.0]})
    with pytest.raises(ValueError, match="not both"):
        Fixer.positions(table, [1])
    with pytest.raises(ValueError, match="no position columns"):
        Fixer.positions(QTable({"a": [1.0]}))
    with pytest.raises(ValueError, match="pairs"):
        Fixer.positions([1, 2, 3])
    with pytest.raises(ShapeMismatchError):
        Fixer.positions([1, 2], [1])


def test_fixer_flatten_and_merge() -> None:
    assert Fixer.flatten({"a": {"b": 1, "c": {"d": [2]}}, "e": 3}) == {"a.b": 1, "a.c.d": [2], "e": 3}
    assert Fixer.flatten({}) == {}
    base = {"a": {"b": 1, "c": 2}, "d": [1]}
    merged = Fixer.merge(base, {"a": {"b": 9, "x": 0}, "y": {"z": 1}, "d": [5]})
    assert merged == {"a": {"b": 9, "c": 2, "x": 0}, "d": [5], "y": {"z": 1}}
    assert base == {"a": {"b": 1, "c": 2}, "d": [1]}  # the base is not changed
    assert Fixer.merge({"a": {"b": 1}}, {"a": 5}) == {"a": 5}


@pytest.mark.parametrize(("boundary", "expected"), [
    ("nearest", [0, 0, 0, 1, 2, 3, 3, 3]),
    ("constant", [0, 0, 0, 1, 2, 3, 3, 3]),  # filled with the constant afterwards
    ("wrap", [2, 3, 0, 1, 2, 3, 0, 1]),
    ("reflect", [2, 1, 0, 1, 2, 3, 2, 1]),  # mirrored about the edge pixel
])
def test_fixer_boundary_index(boundary: str, expected: list[int]) -> None:
    index = np.arange(-2, 6, dtype=np.int64)
    assert Fixer.boundary_index(index, 4, boundary).tolist() == expected


def test_fixer_boundary_index_single_pixel_axis() -> None:
    index = np.array([-3, 0, 4], dtype=np.int64)
    for boundary in ("nearest", "wrap", "reflect"):
        assert Fixer.boundary_index(index, 1, boundary).tolist() == [0, 0, 0]


@pytest.mark.parametrize(("text", "expected"), [
    ("3", 3), (" -2.5 ", -2.5), ("1e3", 1000.0), ("True", True), ("false", False), ("EXPTIME", "EXPTIME"),
    ("30s", "30s"),
])
def test_fixer_text_value(text: str, expected: Any) -> None:
    value = Fixer.text_value(text)
    assert value == expected and type(value) is type(expected)


def test_fixer_plain_table() -> None:
    table = QTable({
        "image": ["a", "b"],
        "x": [1.0, 2.0] * u.pix,
        "sky": SkyCoord([10.0, 20.0], [1.0, 2.0], unit="deg"),
        "other": SkyCoord([30.0, 40.0], [3.0, 4.0], unit="deg"),
        "datetime": Time(["2020-01-01T00:00:00", "2020-01-02T00:00:00"]),
        "same": np.array([1.5, 2.5], dtype=object),
        "mixed": np.array([30, "30s"], dtype=object),
    })
    table["missing"] = np.ma.MaskedArray(np.array(["x", None], dtype=object), mask=[False, True])
    plain = Fixer.plain_table(table)
    assert plain.colnames == ["image", "x", "ra", "dec", "other_ra", "other_dec", "datetime", "same", "mixed",
                              "missing"]
    assert plain["x"].unit == u.pix and plain["x"].tolist() == [1.0, 2.0]
    assert plain["ra"].tolist() == [10.0, 20.0] and plain["other_dec"].tolist() == [3.0, 4.0]
    assert plain["datetime"][0] == "2020-01-01T00:00:00.000"
    assert plain["same"].dtype == np.float64
    assert plain["mixed"].tolist() == ["30", "30s"]
    assert plain["missing"].mask.tolist() == [False, True]


def test_fixer_plain_table_masked_quantity() -> None:
    from astropy.utils.masked import Masked

    table = QTable({"flux": Masked([1.0, 2.0] * u.adu, mask=[False, True])})
    plain = Fixer.plain_table(table)
    assert plain["flux"].unit == u.adu and plain["flux"].mask.tolist() == [False, True]


def test_fixer_json_value() -> None:
    assert Fixer.json_value(np.int64(3)) == 3 and type(Fixer.json_value(np.int64(3))) is int
    assert Fixer.json_value(np.float64("nan")) is None
    assert Fixer.json_value(np.ma.masked) is None
    assert Fixer.json_value(b"text") == "text"
    assert Fixer.json_value("text") == "text"


def test_fixer_position_columns() -> None:
    assert Fixer.position_columns(["y", "id", "x", "x_centroid"]) == ("x", "y")
    assert Fixer.position_columns(["x", "y", "x_centroid", "y_centroid"]) == ("x_centroid", "y_centroid")
    assert Fixer.position_columns(["x", "y_centroid", "ra", "dec"]) is None


def test_fixer_moved_positions() -> None:
    table = QTable({"x": [1.0] * u.pix, "y": [2.0] * u.pix, "x_centroid": [3.0], "y_centroid": [4.0],
                    "flux": [5.0]})
    moved = Fixer.moved_positions(table, 1)
    assert moved["x"].unit == u.pix and moved["x"].value.tolist() == [2.0] and moved["y_centroid"].tolist() == [5.0]
    assert moved["flux"].tolist() == [5.0] and table["x"][0] == 1.0 * u.pix  # the original is unchanged
