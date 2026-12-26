"""Detection: background, extract, clean_sources, daofind, saturation."""

import logging

import numpy as np
import pytest
from astropy.io import fits
from astropy.nddata import CCDData
from astropy.table import QTable
from astropy.wcs import WCS
from photutils.background import Background2D

from myraflib import _detection
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray
from myraflib.tables import plain_table

SIGMA_PSF = 1.5  # FWHM ~3.5 px
STARS = [  # x, y, total flux
    (40.3, 50.7, 20000.0),
    (120.6, 60.2, 50000.0),
    (80.1, 140.9, 30000.0),
    (150.4, 150.5, 80000.0),
    (60.8, 100.3, 15000.0),
]


def _star(shape: tuple[int, int], x: float, y: float, flux: float) -> np.ndarray:
    rows, cols = np.indices(shape)
    return flux / (2 * np.pi * SIGMA_PSF**2) * np.exp(-((cols - x) ** 2 + (rows - y) ** 2) / (2 * SIGMA_PSF**2))


def _field(stars: list[tuple[float, float, float]] = STARS, shape: tuple[int, int] = (256, 256),
           noise: float = 10.0, seed: int = 0) -> np.ndarray:
    rows, cols = np.indices(shape)
    data = 1000.0 + 0.05 * cols + 0.02 * rows  # a gentle gradient
    for x, y, flux in stars:
        data = data + _star(shape, x, y, flux)
    return data + np.random.default_rng(seed).normal(0, noise, shape)


def _nearest(table: object, x: float, y: float) -> tuple[int, float]:
    xs, ys = np.asarray(table["x_centroid"]), np.asarray(table["y_centroid"])  # type: ignore[index]
    distance = np.hypot(xs - x, ys - y)
    return int(np.argmin(distance)), float(distance.min())


# ----- background ---------------------------------------------------------------


def test_background_follows_gradient() -> None:
    image = Fits.from_data_header(_field(stars=[]))
    bkg = image.background(box_size=32)
    assert isinstance(bkg, Background2D)
    rows, cols = np.indices((256, 256))
    truth = 1000.0 + 0.05 * cols + 0.02 * rows
    assert np.abs(bkg.background - truth).max() < 3
    assert bkg.background_rms_median == pytest.approx(10, rel=0.15)


def test_background_box_larger_than_image() -> None:
    bkg = Fits.from_data_header(np.full((20, 30), 5.0)).background()
    assert np.allclose(bkg.background, 5.0)


# ----- extract ------------------------------------------------------------------


def test_extract_finds_injected_stars() -> None:
    table = Fits.from_data_header(_field()).extract()
    assert len(table) == len(STARS)
    assert "segment_flux" in table.colnames and "kron_flux" in table.colnames
    for x, y, flux in STARS:
        index, distance = _nearest(table, x, y)
        assert distance < 0.05
        assert table["kron_flux"][index] == pytest.approx(flux, rel=0.05)


def test_extract_on_integer_pixels_and_mask() -> None:
    data = np.round(_field()).astype(np.uint16)
    mask = np.zeros(data.shape, bool)
    mask[30:70, 20:60] = True  # hides the first star
    ccd = CCDData(data, unit="adu", mask=mask)
    table = _detection.extract(ccd)
    assert len(table) == len(STARS) - 1
    assert _nearest(table, 40.3, 50.7)[1] > 5


def test_extract_nothing_found() -> None:
    table = Fits.from_data_header(np.random.default_rng(1).normal(100, 1, (64, 64))).extract(threshold=50)
    assert len(table) == 0
    assert table.colnames == list(_detection.EXTRACT_COLUMNS)


def test_extract_without_deblending_merges_pair() -> None:
    pair = [(100.0, 100.0, 50000.0), (106.0, 100.0, 40000.0)]
    image = Fits.from_data_header(_field(stars=pair))
    assert len(image.extract()) == 2
    assert len(image.extract(deblend=False)) == 1


def test_extract_on_sample(sample: Fits) -> None:
    table = sample.extract(threshold=5)
    assert len(table) > 100
    assert table["sky_centroid"][0] is not None  # the WCS is used
    assert type(table) is QTable  # not photutils' own kind


# ----- clean sources ------------------------------------------------------------


def test_clean_sources_drop_edge_saturated_and_deblended() -> None:
    stars = [
        (60.0, 60.0, 10000.0),  # clean
        (140.0, 60.0, 25000.0),  # clean, brightest (peak ~2800 + 1000 sky, below 4000)
        (1.0, 100.0, 30000.0),  # touches the edge
        (100.0, 150.0, 900000.0),  # saturated after clipping
        (60.0, 140.0, 40000.0), (66.0, 140.0, 40000.0),  # a deblended pair
    ]
    data = np.clip(_field(stars=stars), 0, 4000).astype(np.uint16)
    header = fits.Header({"SATURATE": 4000})
    clean = _detection.clean_sources(CCDData(data, unit="adu", meta=header))
    assert len(clean) == 2
    assert _nearest(clean[:1], 140.0, 60.0)[1] < 0.1  # brightest first
    assert _nearest(clean, 60.0, 60.0)[1] < 0.1


def test_clean_sources_without_saturation_level() -> None:
    stars = [(60.0, 60.0, 30000.0), (140.0, 60.0, 9e6)]
    clean = _detection.clean_sources(CCDData(_field(stars=stars), unit="adu"))
    assert len(clean) == 2


def test_clean_sources_empty() -> None:
    ccd = CCDData(np.random.default_rng(2).normal(0, 1, (64, 64)), unit="adu")
    assert len(_detection.clean_sources(ccd, threshold=50)) == 0


def test_clean_positions() -> None:
    ccd = CCDData(_field(stars=[(60.0, 61.0, 10000.0), (140.0, 60.0, 25000.0)]), unit="adu")
    np.testing.assert_allclose(_detection.clean_positions(ccd), [(140, 60), (60, 61)], atol=0.1)  # brightest first
    assert _detection.clean_positions(CCDData(np.ones((64, 64)), unit="adu")).shape == (0, 2)


# ----- saturation level ---------------------------------------------------------


def test_saturation_level(caplog: pytest.LogCaptureFixture) -> None:
    assert _detection.saturation_level(CCDData(np.zeros((2, 2), np.uint16), unit="adu")) == 65535
    assert _detection.saturation_level(CCDData(np.zeros((2, 2), np.int16), unit="adu")) == 32767
    header = fits.Header({"SATURATE": 50000})
    assert _detection.saturation_level(CCDData(np.zeros((2, 2)), unit="adu", meta=header)) == 50000
    assert _detection.saturation_level(CCDData(np.zeros((2, 2), np.uint16), unit="adu"), 1234) == 1234
    _detection._float_saturation_logged = False
    with caplog.at_level(logging.INFO, logger="myraflib._detection"):
        assert _detection.saturation_level(CCDData(np.zeros((2, 2)), unit="adu")) is None
        assert _detection.saturation_level(CCDData(np.zeros((2, 2)), unit="adu")) is None
    assert caplog.text.count("without SATURATE") == 1


# ----- daofind ------------------------------------------------------------------


def test_daofind_finds_injected_stars() -> None:
    table = Fits.from_data_header(_field()).daofind(fwhm=2.355 * SIGMA_PSF)
    found = set()
    for x, y, _ in STARS:
        index, distance = _nearest(table, x, y)
        assert distance < 0.1
        found.add(index)
    extras = [index for index in range(len(table)) if index not in found]
    assert len(extras) <= 2  # 4-sigma noise peaks are possible, but faint
    assert all(table["peak"][index] < 5 * 10 for index in extras)
    assert table.meta["sigma"] == pytest.approx(10, rel=0.15)


def test_daofind_given_sigma_and_ranges() -> None:
    image = Fits.from_data_header(_field())
    assert len(image.daofind(fwhm=3.5, sigma=1e6)) == 0
    assert len(image.daofind(fwhm=3.5, sharpness=(0.99, 1.0))) == 0


def test_daofind_without_stars_has_the_same_columns() -> None:
    image = Fits.from_data_header(_field())
    assert image.daofind(fwhm=3.5, sigma=1e6).colnames == image.daofind(fwhm=3.5).colnames


def test_daofind_on_sample(sample: Fits) -> None:
    assert len(sample.daofind()) > 50


def test_detection_leaves_image_unchanged(small: Fits) -> None:
    before = small.data().copy()
    small.extract()
    small.daofind()
    small.background()
    assert np.array_equal(small.data(), before)
    assert small.history() == []


# ----- batches ----------------------------------------------------------------


def _one_star(sky: bool = False, height: float = 500.0) -> Fits:
    y, x = np.indices((60, 70))
    data = np.random.default_rng(1).uniform(97, 103, (60, 70))
    data += height * np.exp(-((x - 40) ** 2 + (y - 30) ** 2) / 2.2)
    header = fits.Header()
    if sky:
        wcs = WCS(naxis=2)
        wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        wcs.wcs.crval, wcs.wcs.crpix, wcs.wcs.cdelt = [10, 20], [41, 31], [-1e-4, 1e-4]
        header = wcs.to_header()
    return Fits.from_data_header(data.astype(np.float32), header)


@pytest.mark.parametrize("sky", [False, True])
def test_a_batch_may_have_images_without_sources(sky: bool) -> None:
    star, empty = _one_star(sky), _one_star(sky, height=0)
    for images, places in (([star, empty], [0]), ([empty, star, empty, star], [1, 3]), ([empty, empty], [])):
        labels = [images[place].label for place in places]
        for table in (FitsArray(images).extract(threshold=8), FitsArray(images).daofind(threshold=8)):
            assert list(table["image"]) == labels and {"x_centroid", "y_centroid"} <= set(table.colnames)
            assert np.allclose(np.asarray(table["x_centroid"], dtype=float), 40, atol=0.1)


def test_a_batch_may_mix_images_with_and_without_a_wcs() -> None:
    images = FitsArray([_one_star(), _one_star(sky=True)])
    table = images.extract(threshold=8)
    assert table.colnames[1:] == images[1].extract(threshold=8).colnames
    plain = plain_table(table)
    assert plain["sky_centroid_ra"].mask.tolist() == [True, False]  # missing, not 0
    assert plain["sky_centroid_ra"][1] == pytest.approx(10) and plain["sky_centroid_dec"][1] == pytest.approx(20)
    without = FitsArray([_one_star(), _one_star()]).extract(threshold=8)
    assert "sky_centroid" in without.colnames and len(without) == 2
