"""Calibration with the settings of a user who changes none, of images as cameras write them."""

import numpy as np
import pytest

from myraflib import FitsArray

pytestmark = pytest.mark.usefixtures("defaults")

SHAPE = 40, 60


@pytest.fixture
def sky():
    """What the telescope saw: brighter to the right than to the top, and a star."""
    y, x = np.mgrid[:SHAPE[0], :SHAPE[1]]
    return 200 + x + 3 * y + 5000 * np.exp(-((x - 45) ** 2 + (y - 12) ** 2) / 8)


@pytest.mark.parametrize("master", ["uint8", "uint16", "int16", "float32"])
@pytest.mark.parametrize("raw", ["uint8", "uint16", "int16", "float32"])
def test_what_is_below_the_zero_becomes_negative(make, raw, master):
    """An empty sky is as often below the zero as above it, which wrapped around to 65535."""
    random = np.random.default_rng(1)
    image, zero = (random.normal(100, 5, SHAPE).round() for _ in range(2))
    expected = image - zero
    assert expected.min() < 0
    image, zero = make(image.astype(raw), "raw.fits"), make(zero.astype(master), "zero.fits")
    for corrected in (image.zero_correction(zero), image.ccdproc(master_zero=zero), image.dark_correction(zero),
                      image.ccdproc(master_dark=zero), FitsArray([image]).zero_correction(zero)[0],
                      FitsArray([image]).ccdproc(master_zero=zero)[0]):
        np.testing.assert_array_equal(corrected.data(), expected)


def test_calibration_gives_the_sky_back(make, sky):
    """Raw images are what the sky gives through the flat, with the dark of their exposure and the bias."""
    y, x = np.mgrid[:SHAPE[0], :SHAPE[1]]
    response = 1 + 0.2 * np.sin(x / 9) + 0.1 * np.cos(y / 5)
    response /= response.mean()
    zero, dark = 300 + x % 7, 2 + (y % 5) / 2
    raw = make((zero + 60 * dark + sky * response).round().astype("uint16"), "raw.fits", EXPTIME=60)
    masters = {
        "master_zero": make(zero.astype("uint16"), "zero.fits"),
        "master_dark": make((20 * dark).astype("float32"), "dark.fits", EXPTIME=20),
        "master_flat": make((20000 * response).astype("float32"), "flat.fits")
    }

    steps = raw.zero_correction(masters["master_zero"])
    steps = steps.dark_correction(masters["master_dark"], exposure="EXPTIME")
    steps = steps.flat_correction(masters["master_flat"])
    for corrected in (steps, raw.ccdproc(exposure="EXPTIME", **masters),
                      FitsArray([raw]).ccdproc(exposure="EXPTIME", **masters)[0]):
        # Cameras write whole numbers, so half a count is lost
        np.testing.assert_allclose(corrected.data(), sky, atol=0.8)


@pytest.mark.parametrize("name, arguments, expected", [
    ("shift", (7, 3), lambda data: data[:-3, :-7]),
    ("crop", (5, 11, 30, 20), lambda data: data[11:31, 5:35]),
    ("bin", ([5, 4],), lambda data: data.reshape(10, 4, 12, 5).mean(axis=(1, 3))),
])
def test_x_is_not_taken_for_y(make, sky, name, arguments, expected):
    image = make(sky.astype("float32"))
    for changed in (getattr(image, name)(*arguments), getattr(FitsArray([image]), name)(*arguments)[0]):
        data = changed.data()[3:, 7:] if name == "shift" else changed.data()
        np.testing.assert_allclose(data, expected(sky), rtol=1e-6)


def test_the_value_at_a_position(make, sky):
    image = make(sky.astype("float32"))
    assert image.value(45, 12) == pytest.approx(sky[12, 45])
    assert FitsArray([image]).value(45, 12)["value"].tolist() == pytest.approx([sky[12, 45]])


def test_align_brings_the_stars_back(make):
    y, x = np.mgrid[:100, :140]
    data = np.random.default_rng(1).normal(100, 2, (100, 140))
    for i, (a, b) in enumerate([(30, 20), (70, 35), (110, 15), (25, 70), (60, 80), (115, 60), (90, 55)], start=3):
        data += 400 * i * np.exp(-((x - a) ** 2 + (y - b) ** 2) / 5)
    image = make(data.astype("float32"))
    aligned = image.shift(9, -4).align(image).data()
    inside = slice(10, 85), slice(12, 125)
    np.testing.assert_allclose(aligned[inside], data[inside], atol=15)
