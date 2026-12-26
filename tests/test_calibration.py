"""Calibration: zero, dark, flat, ccdproc, cosmic_clean and combine."""

import inspect
import threading
import tracemalloc
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest
from astropy.io import fits
from astropy.nddata import CCDData, InverseVariance, StdDevUncertainty, VarianceUncertainty
from astropy.wcs import WCS

from myraflib import _calibration, _imcombine, _storage, choices, temp
from myraflib.errors import (
    Cancelled, FileFormatError, HeaderKeyError, OverCorrectionError, ShapeMismatchError, UnitMismatchError,
)
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray


def copy(image: Fits) -> Fits:
    """Return an in-memory copy, so an in-place operation leaves ``image`` as it was."""
    return Fits(ccd=image.ccd())


def _image(value: float | np.ndarray, dtype: type = np.float64, **keys: Any) -> Fits:
    data = np.broadcast_to(np.asarray(value, dtype=dtype), (4, 6)).copy()
    return Fits.from_data_header(data, fits.Header(keys) if keys else None)


@pytest.fixture
def science(small_header: fits.Header) -> Fits:
    small_header["EXPTIME"] = 10.0
    small_header["DARKTIME"] = 12.0
    return Fits.from_data_header(np.full((10, 10), 1000, np.uint16), small_header)


# ----- zero ---------------------------------------------------------------------


def test_zero_correction(science: Fits) -> None:
    zero = Fits.from_data_header(np.full((10, 10), 100.0))
    out = copy(science).zero_correction(zero)
    assert out.data().dtype == np.float32
    assert np.all(out.data() == 900)
    assert out.pure_header()["ZEROCOR"] == f"Zero level correction image is {zero.label}"
    assert out.history()[0].startswith(f"zero_correction(zero=Fits({zero.label!r}), force=False)")
    assert out.pure_header()["OBJECT"] == "test"
    assert WCS(out.pure_header()).wcs.crval.tolist() == [10.0, 20.0]
    assert np.all(science.data() == 1000)


def test_zero_correction_twice_needs_force(science: Fits) -> None:
    zero = Fits.from_data_header(np.full((10, 10), 100.0))
    once = copy(science).zero_correction(zero)
    with pytest.raises(OverCorrectionError):
        copy(once).zero_correction(zero)
    assert np.all(copy(once).zero_correction(zero, force=True).data() == 800)


def test_iraf_calibrated_image_is_recognised(science: Fits) -> None:
    header = science.pure_header()
    header["ZEROCOR"] = "Dec  9 14:02 Zero level correction image is Zero"
    iraf = Fits.from_data_header(science.data(), header)
    with pytest.raises(OverCorrectionError):
        copy(iraf).zero_correction(Fits.from_data_header(np.zeros((10, 10))))


def test_shape_must_match(science: Fits) -> None:
    other = Fits.from_data_header(np.zeros((3, 3)))
    for method in (science.zero_correction, science.dark_correction, science.flat_correction):
        with pytest.raises(ShapeMismatchError):
            method(other)


# ----- dark ---------------------------------------------------------------------


def test_dark_scaled_by_darktime_first(science: Fits) -> None:
    dark = Fits.from_data_header(np.full((10, 10), 6.0), fits.Header({"DARKTIME": 4.0, "EXPTIME": 1.0}))
    out = copy(science).dark_correction(dark)
    assert np.allclose(out.data(), 1000 - 6 * 12 / 4)
    assert out.pure_header()["DARKCOR"] == f"Dark current image is {dark.label} scaled by 3"


def test_dark_scaled_by_exptime_when_no_darktime(science: Fits) -> None:
    dark = Fits.from_data_header(np.full((10, 10), 6.0), fits.Header({"EXPTIME": 5.0}))
    assert np.allclose(copy(science).dark_correction(dark).data(), 1000 - 6 * 2)


def test_dark_not_scaled(science: Fits, caplog: pytest.LogCaptureFixture) -> None:
    dark = Fits.from_data_header(np.full((10, 10), 6.0))
    assert np.allclose(copy(science).dark_correction(dark).data(), 994)
    assert "not scaled" in caplog.text
    assert np.allclose(copy(science).dark_correction(dark, exposure=None).data(), 994)
    assert copy(science).dark_correction(dark, exposure=None).pure_header()["DARKCOR"].endswith(dark.label)


def test_dark_with_named_keyword(science: Fits) -> None:
    dark = Fits.from_data_header(np.full((10, 10), 6.0), fits.Header({"EXPTIME": 20.0}))
    assert np.allclose(copy(science).dark_correction(dark, exposure="EXPTIME").data(), 1000 - 3)
    with pytest.raises(HeaderKeyError):
        copy(science).dark_correction(dark, exposure="NOPE")


def test_dark_twice_needs_force(science: Fits) -> None:
    dark = Fits.from_data_header(np.full((10, 10), 1.0))
    with pytest.raises(OverCorrectionError):
        copy(science).dark_correction(dark).dark_correction(dark)


# ----- flat ---------------------------------------------------------------------


def test_flat_normalised_by_mean(science: Fits) -> None:
    flat_data = np.tile([1.0, 3.0], (10, 5))
    flat = Fits.from_data_header(flat_data)
    out = copy(science).flat_correction(flat)
    assert np.allclose(out.data()[0, :2], [1000 / 0.5, 1000 / 1.5])
    assert out.pure_header()["FLATCOR"] == f"Flat field image is {flat.label}"
    with pytest.raises(OverCorrectionError):
        copy(out).flat_correction(flat)


def _dead_flat(**keys: Any) -> Fits:
    data = np.full((4, 6), 1000.0)
    data[0, :3] = 0, -10, 0.5
    return _image(data, **keys)


@pytest.mark.filterwarnings("error")
def test_a_flat_with_dead_pixels_gives_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    flat = _dead_flat()
    out = _image(500).flat_correction(flat)
    assert np.isinf(out.data()[0, 0]) and out.data()[0, 1] < 0 < out.data()[0, 2]
    assert f"the flat {flat.label} is 0 or below in 2 of 24 pixels" in caplog.text
    _image(500).ccdproc(flat=flat)
    assert len(caplog.records) == 2


def test_no_warning_about_masked_pixels_of_a_flat(caplog: pytest.LogCaptureFixture) -> None:
    ccd = _dead_flat().ccd()
    ccd.mask = ccd.data <= 0
    out = _image(500).flat_correction(Fits(ccd=ccd))
    _image(500).flat_correction(_image(1000))
    assert not caplog.records and out.ccd().mask.sum() == 2


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("in_file", [True, False])
def test_a_batch_warns_once_about_dead_pixels(tmp_path: Path, caplog: pytest.LogCaptureFixture,
                                              capfd: pytest.CaptureFixture[str], in_file: bool, workers: int) -> None:
    flat = _dead_flat()
    if in_file:
        flat = Fits.from_path(str(flat.save(tmp_path / "flat.fits").path))
    images = FitsArray([_image(value).save(tmp_path / f"{value}.fits") for value in (100, 200, 300)], workers=workers)
    made = [images.flat_correction(flat, save_to=tmp_path / "a"), images.ccdproc(flat=flat, save_to=tmp_path / "b"),
            images.flat_correction(flat)]
    assert [record.getMessage().split(" pixels")[0] for record in caplog.records] == [
        f"the flat {flat.label} is 0 or below in 2 of 24"] * 3
    assert "0 or below" not in capfd.readouterr().err  # nor do the workers say it
    assert flat._is_loaded() is not in_file
    for batch in made:
        assert [image.data()[3, 5] * 1000 for image in batch] == pytest.approx(
            [value * flat.data().mean() for value in (100, 200, 300)])
        assert flat.label in batch[0].pure_header()["FLATCOR"]


# ----- ccdproc ------------------------------------------------------------------


def test_ccdproc_order_and_single_history_entry(science: Fits) -> None:
    zero = Fits.from_data_header(np.full((10, 10), 100.0))
    dark = Fits.from_data_header(np.full((10, 10), 10.0), fits.Header({"DARKTIME": 6.0}))
    flat = Fits.from_data_header(np.tile([1.0, 3.0], (10, 5)))
    out = copy(science).ccdproc(zero=zero, dark=dark, flat=flat)
    expected = (1000 - 100 - 10 * 2) / np.tile([0.5, 1.5], (10, 5))
    assert np.allclose(out.data(), expected)
    header = out.pure_header()
    assert {"ZEROCOR", "DARKCOR", "FLATCOR"} <= set(header)
    assert len(out.history()) == 1 and out.history()[0].startswith("ccdproc(zero=Fits(")


def test_ccdproc_needs_something(science: Fits) -> None:
    with pytest.raises(ValueError):
        copy(science).ccdproc()


def test_ccdproc_partial(science: Fits) -> None:
    out = copy(science).ccdproc(flat=Fits.from_data_header(np.full((10, 10), 2.0)))
    assert np.allclose(out.data(), 1000)
    assert "ZEROCOR" not in out.pure_header()


def test_ccdproc_saves_and_keeps_keywords(tmp_path: Path, science: Fits) -> None:
    saved = copy(science).zero_correction(Fits.from_data_header(np.full((10, 10), 1.5))).save(tmp_path / "z.fits")
    assert saved.data().dtype.kind == "f"
    with pytest.raises(OverCorrectionError):
        copy(saved).zero_correction(Fits.from_data_header(np.zeros((10, 10))))


def test_uncertainty_is_propagated_as_float32() -> None:
    sci = CCDData(np.full((2, 2), 10.0), unit="adu", uncertainty=StdDevUncertainty(np.full((2, 2), 3.0)))
    zero = CCDData(np.full((2, 2), 1.0), unit="adu", uncertainty=StdDevUncertainty(np.full((2, 2), 4.0)))
    out = _calibration.zero_correction(sci, zero, "zero")
    assert out.uncertainty.array.dtype == np.float32
    assert np.allclose(out.uncertainty.array, 5.0)


# ----- cosmic_clean -------------------------------------------------------------


def test_cosmic_clean_passes_every_parameter(science: Fits) -> None:
    fake = CCDData(np.full((10, 10), 7.0), unit="adu", mask=np.eye(10, dtype=bool))
    kernel = np.ones((3, 3))
    with mock.patch("ccdproc.cosmicray_lacosmic", return_value=fake) as call:
        out = copy(science).cosmic_clean(sigclip=5.0, objlim=4.0, gain=2.0, readnoise=3.0, psfk=kernel,
                                         gain_apply=False)
    kwargs = call.call_args.kwargs
    assert kwargs["sigclip"] == 5.0 and kwargs["objlim"] == 4.0 and kwargs["gain"] == 2.0
    assert kwargs["readnoise"] == 3.0 and kwargs["gain_apply"] is False
    assert np.array_equal(kwargs["psfk"], kernel)
    assert set(kwargs) == {
        "sigclip", "sigfrac", "objlim", "gain", "readnoise", "satlevel", "niter", "sepmed",
        "cleantype", "fsmode", "psfmodel", "psffwhm", "psfsize", "psfk", "psfbeta", "gain_apply",
    }
    assert out.data().dtype == np.float32 and np.all(out.data() == 7)
    assert out.ccd().mask is None  # not the one of ccdproc (issue #167)
    assert out.pure_header()["OBJECT"] == "test"
    assert WCS(out.pure_header()).wcs.crval.tolist() == [10.0, 20.0]
    assert out.history()[0].startswith("cosmic_clean(sigclip=5.0, ")
    assert "psfk=array(shape=(3, 3), dtype='float32')" in out.history()[0]  # astroscrappy needs float32
    assert np.all(science.data() == 1000)


def test_cosmic_clean_really_runs() -> None:
    data = np.random.default_rng(3).normal(100, 5, (40, 40))
    data[20, 20] = 5000.0
    out = Fits.from_data_header(data).cosmic_clean(gain_apply=False)
    assert out.data()[20, 20] < 200
    assert out.ccd().mask is None


def test_cosmic_clean_keeps_the_mask_it_was_given() -> None:
    data, mask = np.random.default_rng(3).normal(100, 5, (40, 40)), np.zeros((40, 40), bool)
    data[20, 20] = data[10, 10] = 5000.0
    mask[10, 10] = True
    image = Fits(ccd=CCDData(data, unit="adu", mask=mask))
    cleaned = image.cosmic_clean(gain_apply=False).ccd()
    assert cleaned.data[20, 20] < 200 and np.array_equal(cleaned.mask, mask)
    assert not np.shares_memory(cleaned.mask, mask)


def test_stars_keep_their_light_after_cosmic_clean() -> None:
    """The repaired pixels count: without them the stars would be 0.1 mag too faint (issue #167)."""
    random = np.random.default_rng(7)
    rows, columns = np.mgrid[:200, :200]
    places = np.array([(x, y) for x in (30.2, 77.6, 123.9, 170.4) for y in (29.7, 76.1, 124.4, 169.8)])
    light = np.full((200, 200), 200.0)
    for x, y in places:
        light += 60000 / (2 * np.pi * 1.7**2) * np.exp(-((columns - x) ** 2 + (rows - y) ** 2) / (2 * 1.7**2))
    clean = (random.poisson(light) + random.normal(0, 5, light.shape)).astype(np.float32)
    hit = clean.copy()
    for number, (x, y) in enumerate(places):  # two pixels each, 3 from the centre, to all sides
        angle = number * np.pi / 8
        hit[round(y + 3 * np.sin(angle)), round(x + 3 * np.cos(angle)):][:2] += 5000

    def magnitudes(image: Fits) -> tuple[np.ndarray, np.ndarray]:
        table, sources = image.photometry(places, apertures=6), image.extract()
        assert not table["pier"].any() and len(sources) == len(places)
        found = np.column_stack([sources["x_centroid"], sources["y_centroid"]])
        nearest = np.hypot(*(found[:, None] - places).T).argmin(axis=1)
        return table["mag"].value, -2.5 * np.log10(np.asarray(sources["segment_flux"], dtype=float)[nearest])

    truth = magnitudes(Fits.from_data_header(clean))
    cleaned = magnitudes(Fits.from_data_header(hit).cosmic_clean(gain=1.0, readnoise=5.0))
    for before, after in zip(truth, cleaned):
        assert abs(np.median(after - before)) < 0.03


@pytest.mark.parametrize(("kind", "power"), [(StdDevUncertainty, 1), (VarianceUncertainty, 2), (InverseVariance, -2)])
@pytest.mark.parametrize(("unit", "gain_apply"), [("adu", True), ("adu", False), ("electron", True)])
def test_cosmic_clean_units_and_uncertainty(kind: type, power: int, unit: str, gain_apply: bool) -> None:
    data = np.random.default_rng(3).normal(100, 5, (40, 40))
    data[20, 20] = 5000.0
    gain = 2.0 if unit == "adu" else 1.0  # an image in electrons has its gain applied already
    image = Fits(ccd=CCDData(data, unit=unit, uncertainty=kind(np.full((40, 40), 4.0))))
    ccd = image.cosmic_clean(gain=gain, gain_apply=gain_apply).ccd()
    factor = gain if gain_apply else 1.0
    assert ccd.unit == ("electron" if gain_apply else unit)
    assert ccd.data.mean() == pytest.approx(100 * factor, rel=0.01) and ccd.data[20, 20] < 200 * factor
    assert isinstance(ccd.uncertainty, kind) and ccd.uncertainty.array.dtype == np.float32
    np.testing.assert_allclose(ccd.uncertainty.array, 4 * factor**power)


# ----- combine ------------------------------------------------------------------


def _ccds(*values: float, **keys: list[float]) -> list[CCDData]:
    out = []
    for index, value in enumerate(values):
        header = fits.Header({key: vals[index] for key, vals in keys.items()})
        out.append(CCDData(np.full((3, 4), value, np.uint16), unit="adu", meta=header))
    return out


@pytest.mark.parametrize(("method", "expected"), [("average", 20.0), ("median", 20.0), ("sum", 60.0)])
def test_combine_methods(method: str, expected: float) -> None:
    out = _calibration.combine(_ccds(10, 20, 30), method=method)
    assert out.data.dtype == np.float32
    assert np.allclose(out.data, expected)
    assert out.meta["NCOMBINE"] == 3


def test_combine_minmax_rejection() -> None:
    images = _ccds(10, 20, 30, 1000)
    assert np.allclose(_calibration.combine(images, reject="minmax", nlow=0, nhigh=1).data, 20)
    assert np.allclose(_calibration.combine(images, reject="minmax", nlow=1, nhigh=1).data, 25)
    with pytest.raises(ValueError):
        _calibration.combine(images, reject="minmax", nlow=2, nhigh=2)


def test_combine_sigclip_rejection() -> None:
    images = _ccds(*([100.0] * 9 + [101.0] * 9 + [5000.0]))
    assert np.allclose(_calibration.combine(images, reject="sigclip").data, 100.5)


@pytest.mark.parametrize("scale", ["mode", "median", "mean"])
def test_combine_scaling_to_the_mean_level(scale: str) -> None:
    # IRAF divides the factors by their mean: the result has the mean level, not the first image's.
    out = _calibration.combine(_ccds(10, 20, 40), scale=scale)
    assert np.allclose(out.data, 70 / 3)


def test_combine_exposure_scaling_and_header() -> None:
    out = _calibration.combine(_ccds(10, 20, 40, EXPTIME=[1.0, 2.0, 4.0], DARKTIME=[2.0, 3.0, 5.0]),
                               scale="exposure")
    assert np.allclose(out.data, 70 / 3)
    assert out.meta["EXPTIME"] == pytest.approx(7 / 3)  # the mean exposure
    assert out.meta["DARKTIME"] == pytest.approx((2 / 1 + 3 / 2 + 5 / 4) / 3 * 7 / 3)
    unscaled = _calibration.combine(_ccds(10, 20, EXPTIME=[1.0, 3.0]))
    assert unscaled.meta["EXPTIME"] == 2.0 and "DARKTIME" not in unscaled.meta
    numpys = _calibration.combine(_ccds(10, 20, EXPTIME=[np.int64(1), np.float32(3)], DARKTIME=[np.uint8(2), 3]))
    assert numpys.meta["EXPTIME"] == 2.0 and numpys.meta["DARKTIME"] == 2.5
    assert "EXPTIME" not in _calibration.combine(_ccds(10, 20)).meta
    with pytest.raises(HeaderKeyError):
        _calibration.combine(_ccds(10, 20), scale="exposure")


def test_combine_ignores_scaling_with_a_zero_level() -> None:
    assert np.allclose(_calibration.combine(_ccds(0, 20), scale="median").data, 10)  # IRAF warns and goes on


def test_scale_factors() -> None:
    assert _calibration.scale_factors(_ccds(1, 2), "none").tolist() == [1.0, 1.0]
    assert np.allclose(_calibration.scale_factors(_ccds(1, 3), "median"), [0.5, 1.5])
    with pytest.raises(ValueError):
        _calibration.scale_factors([CCDData(np.full((2, 2), np.nan), unit="adu")] * 2, "mean")


def test_combine_avsigclip_and_masks() -> None:
    # One hot pixel: avsigclip's sigma is per line, so an outlier in every pixel would not stand out.
    images = _ccds(100, 101, 102, 103, 104)
    images[4].data[0, 0] = 10000
    out = _calibration.combine(images, reject="avsigclip")
    assert out.data[0, 0] == 101.5 and np.all(out.data.ravel()[1:] == 102) and out.mask is None
    masked = [CCDData(np.full((2, 2), value, np.float32), unit="adu", mask=np.ones((2, 2), bool))
              for value in (1, 2)]
    blank = _calibration.combine(masked, blank=7.0)
    assert np.all(blank.data == 7) and np.all(blank.mask)
    assert _calibration.combine(images, reject="avsigclip", nkeep=-1).data[0, 0] == 101.5


def test_combine_sigclip_with_scaling() -> None:
    out = _calibration.combine(_ccds(10, 20, 40), reject="sigclip", scale="median")
    assert np.allclose(out.data, 70 / 3)


def test_combine_signed_short_truncates_scaled_values() -> None:
    images = [CCDData(np.full((3, 4), value, np.int16), unit="adu") for value in (10, 21)]
    out = _calibration.combine(images, scale="median")
    # Factors 10/15.5 and 21/15.5: both images scale to 15.5, which IRAF's int16 code stores as 15.
    assert np.all(out.data == 15)


def test_combine_keeps_first_header_and_wcs(small_header: fits.Header) -> None:
    first = CCDData(np.ones((10, 10)), unit="adu", meta=small_header,
                    wcs=WCS(small_header))
    second = CCDData(np.ones((10, 10)) * 3, unit="adu")
    out = _calibration.combine([first, second])
    assert out.meta["OBJECT"] == "test"
    assert out.wcs is not None and out.wcs.wcs.crval.tolist() == [10.0, 20.0]
    assert out.mask is None


def test_images_with_other_units_are_refused(science: Fits, tmp_path: Path) -> None:
    images = [_image(10, BUNIT="adu"), _image(20), _image(1000, BUNIT="electron")]
    with pytest.raises(UnitMismatchError, match=f"{images[2].label} is in electron, expected adu"):
        FitsArray(images).combine(tmp_path / "mixed.fits")
    assert not (tmp_path / "mixed.fits").exists()
    assert FitsArray(images[:2]).combine(tmp_path / "same.fits").ccd().unit == "adu"
    master = Fits.from_data_header(np.ones((10, 10)), fits.Header({"BUNIT": "electron", "EXPTIME": 10.0}))
    for correct in (copy(science).zero_correction, copy(science).dark_correction):
        with pytest.raises(UnitMismatchError, match="(zero|dark) is in electron, expected adu"):
            correct(master)
    assert copy(science).flat_correction(master).ccd().unit == "adu"  # a flat has a mean of 1 and no unit
    ratio = copy(science).imarith(science, "/")
    with pytest.raises(UnitMismatchError, match="zero is in adu, expected no unit"):
        FitsArray([copy(science), ratio]).zero_correction(science)
    kilo = Fits.from_data_header(np.ones((10, 10)), fits.Header({"BUNIT": "10**3 adu"}))
    assert copy(science).zero_correction(kilo).data()[0, 0] == 0  # 1000 - 1 x 1000: another scale of the same unit


def test_the_images_used_keep_their_headers(tmp_path: Path) -> None:
    images = FitsArray([_image(1, EXPTIME=10.0, DARKTIME=11.0), _image(2, EXPTIME=30.0, DARKTIME=31.0)])
    assert images.combine(tmp_path / "master.fits").pure_header()["EXPTIME"] == 20
    assert [image.pure_header()["EXPTIME"] for image in images] == [10, 30]
    assert images[0].pure_header()["DARKTIME"] == 11
    corrected = _image(9, ZEROCOR="yesterday")
    out = FitsArray([corrected]).zero_correction(_image(1), force=True, save_to=tmp_path)
    assert "memory" in out[0].pure_header()["ZEROCOR"] and corrected.pure_header()["ZEROCOR"] == "yesterday"


def _large(folder: Path, count: int = 7, shape: tuple[int, int] = (61, 43)) -> list[Path]:
    """Write int16 images with some very high values, plain and compressed, two of them with a mask."""
    folder.mkdir()
    rng, files = np.random.default_rng(8), []
    for index in range(count):
        data = rng.normal(900 + 60 * index, 25, shape)
        data[rng.integers(0, shape[0], 9), rng.integers(0, shape[1], 9)] = 30000
        hdus = fits.HDUList(fits.PrimaryHDU(data.astype(np.int16), fits.Header({"EXPTIME": 10.0 + index})))
        if index in (1, 2):
            mask = rng.random(shape) < 0.05
            mask[4, 5] = True
            hdus.append(fits.ImageHDU(mask.astype(np.uint8), name="MASK"))
        if index == 3:
            hdus = fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(hdus[0].data, hdus[0].header)])
        files.append(folder / f"a{index}{('.fits', '.fits.gz', '.fits', '.fits.fz', '.fits.bz2')[index % 5]}")
        hdus.writeto(files[-1])
    return files


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("reject", choices.REJECTIONS)
def test_combine_in_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reject: str, workers: int) -> None:
    """As many lines are read at a time as the memory budget allows, and the result stays the same."""
    images = FitsArray.from_paths(_large(tmp_path / "raw"), workers=workers)
    options = {"reject": reject, "nkeep": 3, "lsigma": 1.5, "hsigma": 1.5, "blank": -5.0}
    scales = choices.SCALINGS if workers == 1 else ["mode"]
    whole = [images.combine(tmp_path / f"{scale}.fits", scale=scale, **options).ccd() for scale in scales]
    assert images._parts() == [slice(0, 61)]
    load, read = _storage.load, []
    monkeypatch.setattr(temp, "budget_bytes", lambda: 9000)  # 10 lines of the 7 images, each with a mask
    monkeypatch.setattr(_calibration, "WORK", 1000)  # 3 lines
    monkeypatch.setattr(_storage, "load", lambda path, hdu, lines=None: read.append(lines) or load(path, hdu, lines))
    parts = [slice(start, start + 9) for start in range(0, 61, 9)]
    for scale, expected in zip(scales, whole, strict=True):
        read.clear()
        made = images.combine(tmp_path / "parts.fits", scale=scale, overwrite=True, **options).ccd()
        assert [lines for lines in read if lines is not None] == [part for part in parts for _ in images]
        # all the lines of an image are read only for its level, one image after the other, and of the result
        assert read.count(None) == (8 if scale in choices.STATISTICS and workers == 1 else 1)
        np.testing.assert_array_equal(made.data, expected.data)
        np.testing.assert_array_equal(made.mask, expected.mask)
        assert made.meta["EXPTIME"] == expected.meta["EXPTIME"]


def test_combine_needs_little_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It needed about 30 times the size of the images, more than most computers have for some large ones."""
    data = np.random.default_rng(3).normal(1000, 30, (400, 500)).astype(np.int16)
    files = [tmp_path / f"a{index}.fits" for index in range(20)]
    for file in files:
        fits.writeto(file, data)
    images, size = FitsArray.from_paths(files, workers=1), 20 * data.nbytes
    monkeypatch.setattr(_calibration, "WORK", 2 ** 15)

    def peak(name: str) -> int:
        tracemalloc.start()
        try:
            images.combine(tmp_path / name, reject="avsigclip", scale="mode")
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    whole = peak("whole.fits")
    monkeypatch.setattr(temp, "budget_bytes", lambda: size // 4)
    parts = peak("parts.fits")
    assert whole < 2 * size and parts < 0.7 * whole and len(images._parts()) == 7


def test_combine_checks_the_sizes_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = FitsArray([_image(1), Fits.from_data_header(np.ones((9, 6)))])  # the lines both have would fit
    monkeypatch.setattr(Fits, "_lines", lambda image, lines: pytest.fail("pixels were read"))
    with pytest.raises(ShapeMismatchError, match=images[1].label):
        images.combine(tmp_path / "out.fits")


def test_combine_in_parts_finds_a_damaged_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = _large(tmp_path / "raw", 3)
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)
    monkeypatch.setattr(_calibration, "WORK", 1000)
    for file, cut, message in ((files[2], 8000, "the file is incomplete"), (files[1], 9, "cannot be read as FITS")):
        whole = file.read_bytes()
        file.write_bytes(whole[:-cut])
        with pytest.raises(FileFormatError, match=f"{file.name}: {message}"):
            FitsArray.from_paths(files).combine(tmp_path / "out.fits")
        file.write_bytes(whole)
        assert not (tmp_path / "out.fits").exists()


@pytest.mark.parametrize("dtype", [np.int16, np.uint16, np.float32])
@pytest.mark.parametrize("scale", ["mode", "none"])
def test_flat_combine_raises_low_pixels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dtype: type,
                                        scale: str) -> None:
    """It is as if the pixels had been raised in the files, also when only some lines are read at a time."""
    rng, paths, raised = np.random.default_rng(4), [], []
    for index in range(4):
        data = rng.normal(900 + 60 * index, 25, (30, 20)).astype(dtype)
        data[:9] = rng.integers(0, 4, (9, 20)) - (dtype is not np.uint16)
        if dtype is np.uint16:
            data[20, index] = 40000  # else it is saved as int16, which IRAF combines in another way
        paths.append(Fits.from_data_header(data).save(tmp_path / f"{index}.fits").path)
        raised.append(Fits.from_data_header(np.maximum(data, dtype(2))).save(tmp_path / f"r{index}.fits"))
    assert Fits.from_path(str(paths[0])).data().dtype == raised[0].data().dtype == dtype
    options = {**choices.COMBINE_PRESETS["flat"], "scale": scale}
    expected = FitsArray(raised).combine(tmp_path / "raised.fits", **options)
    images = FitsArray.from_paths(paths, workers=1)
    whole = images.flat_combine(tmp_path / "whole.fits", minreplace=1.5 if dtype is not np.float32 else 2, scale=scale)
    np.testing.assert_array_equal(whole.data(), expected.data())
    assert "minreplace=" in whole.history()[-1]
    monkeypatch.setattr(temp, "budget_bytes", lambda: 3000)
    monkeypatch.setattr(_calibration, "WORK", 200)
    assert len(images._parts()) > 2
    parts = images.flat_combine(tmp_path / "parts.fits", minreplace=2, scale=scale)
    np.testing.assert_array_equal(parts.data(), expected.data())


def test_flats_with_a_low_level_are_left_as_they_are(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     caplog: pytest.LogCaptureFixture) -> None:
    data = np.random.default_rng(5).normal(1, 0.02, (30, 20)).astype(np.float32)
    data[:, 3] = 0
    images = FitsArray([Fits.from_data_header(data * level).save(tmp_path / f"n{index}.fits")
                        for index, level in enumerate((1, 1, 5000))])
    images.combine(tmp_path / "plain.fits")
    assert not caplog.records
    monkeypatch.setattr(temp, "budget_bytes", lambda: 3000)
    monkeypatch.setattr(_calibration, "WORK", 200)
    assert len(images._parts()) > 2
    out = images.flat_combine(tmp_path / "flat.fits", reject="none", scale="none")
    assert [record.getMessage()[:42] for record in caplog.records] == ["minreplace=1 is not used for 2 of 3 flats,"]
    assert images[0].label in caplog.text
    np.testing.assert_allclose(out.data()[:, 3], 1 / 3)  # raised in the third only
    np.testing.assert_allclose(out.data()[:, 5], data[:, 5] * 5002 / 3, rtol=1e-6)
    caplog.clear()
    low = images.flat_combine(tmp_path / "low.fits", reject="none", scale="none", minreplace=0.001)
    assert not caplog.records and low.data()[0, 3] == pytest.approx(0.001)


def test_lowest_values(caplog: pytest.LogCaptureFixture) -> None:
    ccds = [CCDData(np.full((4, 4), 90, dtype), unit="adu") for dtype in (np.int16, np.uint8, np.float32)]
    samples = [_imcombine.sample(ccd.data) for ccd in ccds]
    labels = ["a", "b", "c"]
    assert _calibration.lowest_values(ccds, samples, 1.0, labels) == [1, 1, 1.0]
    assert _calibration.lowest_values(ccds, samples, 0.2, labels) == [1, 1, 0.2]
    assert _calibration.lowest_values(ccds, samples, -1e9, labels) == [-32768, 0, -1e9]  # leaves all as they are
    assert _calibration.lowest_values(ccds, [samples[0][:0]] * 3, 1.0, labels) == [1, 1, 1.0]  # masked everywhere
    assert not caplog.records
    assert _calibration.lowest_values(ccds, samples, np.inf, labels) == [None] * 3 and len(caplog.records) == 1
    with pytest.raises(ValueError, match="minreplace must be a number"):
        _calibration.lowest_values(ccds, samples, np.nan, labels)


def test_only_flats_have_a_lowest_value(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="unknown combine option"):
        FitsArray([_image(1), _image(2)]).zero_combine(tmp_path / "zero.fits", minreplace=1.0)


def test_combine_can_be_cancelled_during_the_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cancel, images = threading.Event(), FitsArray([_image(value) for value in (1, 2, 3)])
    images.cancel = cancel
    monkeypatch.setattr(_calibration, "WORK", 1)  # one line at a time
    combine, calls = _imcombine.combine, []

    def slow(*args: Any, **options: Any) -> Any:
        calls.append(args)
        cancel.set()
        return combine(*args, **options)

    monkeypatch.setattr(_imcombine, "combine", slow)
    with pytest.raises(Cancelled):
        images.combine(tmp_path / "out.fits")
    assert len(calls) == 1 and not (tmp_path / "out.fits").exists()


@pytest.mark.parametrize("method", choices.COMBINE_METHODS)
@pytest.mark.parametrize("reject", choices.REJECTIONS)
@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_a_pixel_without_values_gets_blank(reject: str, method: str) -> None:
    images = _ccds(10, 20, 30, 40)
    for image in images:
        image.mask = np.zeros(image.shape, bool)
        image.mask[0, 1] = True
    out = _calibration.combine(images, method=method, reject=reject, blank=7.0)
    assert out.data[0, 1] == 7 and np.argwhere(out.mask).tolist() == [[0, 1]] and out.data[0, 0] in (25, 50, 100)


def test_combine_errors() -> None:
    with pytest.raises(ValueError):
        _calibration.combine([])
    with pytest.raises(ShapeMismatchError):
        _calibration.combine([CCDData(np.ones((2, 2)), unit="adu"), CCDData(np.ones((3, 3)), unit="adu")])
    for option in ({"method": "mode"}, {"reject": "ccdclip"}, {"scale": "exptime"}):
        with pytest.raises(ValueError):
            _calibration.combine(_ccds(1, 2), **option)


@pytest.mark.parametrize("function", [_calibration.combine, FitsArray.combine, _imcombine.combine,
                                      _calibration.scale_factors])
def test_the_defaults_written_in_signatures_are_iraf_s(function: Any) -> None:
    empty = inspect.Parameter.empty
    written = {name: each.default for name, each in inspect.signature(function).parameters.items()
               if name in choices.COMBINE_OPTIONS and each.default is not empty}
    assert written and written == {name: choices.COMBINE_OPTIONS[name] for name in written}
    if function in (_calibration.combine, FitsArray.combine):  # the others have only some of the options
        assert set(written) == set(choices.COMBINE_OPTIONS)


def test_presets_use_known_options() -> None:
    assert choices.COMBINE_PRESETS["plain"] == choices.COMBINE_OPTIONS
    assert {frozenset(preset) for preset in choices.COMBINE_PRESETS.values()} == {frozenset(choices.COMBINE_OPTIONS)}
    for name, preset in choices.COMBINE_PRESETS.items():
        out = _calibration.combine(_ccds(10, 20, 30, 40, EXPTIME=[1.0, 1.0, 1.0, 1.0]), **preset)
        assert out.data.shape == (3, 4), name


def test_cosmic_clean_refuses_what_loses_the_pixels(science: Fits) -> None:
    before = science.data().copy()
    with pytest.raises(ValueError, match="gain=0 must be above 0"):
        science.cosmic_clean(gain=0)
    with pytest.raises(ValueError, match="odd sides, not 6"):
        science.cosmic_clean(fsmode="convolve", psfsize=6)
    with pytest.raises(ValueError, match="odd sides, not 5 x 4"):
        science.cosmic_clean(fsmode="convolve", psfk=np.ones((5, 4)))
    assert np.array_equal(science.data(), before)


def test_read_kernel(tmp_path: Path) -> None:
    kernel = np.arange(9.0).reshape(3, 3)
    np.save(tmp_path / "psf.npy", kernel)
    np.savetxt(tmp_path / "psf.txt", kernel)
    for name in ("psf.npy", "psf.txt"):
        read = _calibration.read_kernel(tmp_path / name)
        assert read.dtype == np.float32 and np.array_equal(read, kernel)
    (tmp_path / "bad.txt").write_text("a star")
    for name in ("bad.txt", "none.npy"):
        with pytest.raises(ValueError, match=f"cannot read a PSF from .*{name}"):
            _calibration.read_kernel(tmp_path / name)
