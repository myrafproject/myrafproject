"""Combined images."""

import numpy as np
import pytest

from myraflib import FitsArray

pytestmark = pytest.mark.usefixtures("defaults")


@pytest.fixture
def images(make):
    """Three images with 1, 2 and 6 counts in a second, of 10, 10 and 40 seconds."""
    return FitsArray([
        make(np.full((4, 5), value), f"image{i}.fits", EXPTIME=exposure, FILTER="V")
        for i, (value, exposure) in enumerate([(10.0, 10), (20.0, 10), (240.0, 40)], start=1)
    ])


@pytest.mark.parametrize("method, weights, value, exposure", [
    ("average", None, 90, 20), ("average", [1, 1, 2], 127.5, 25), ("median", None, 20, 20), ("sum", None, 270, 60)
])
def test_header_of_a_combined_image(images, method, weights, value, exposure):
    result = images.combine(method=method, weights=weights)
    header = result.pure_header()
    np.testing.assert_allclose(result.data(), value)
    assert (header["EXPTIME"], header["FILTER"], header["NCOMBINE"]) == (exposure, "V", 3)
    assert [header[f"IMCMB{i:03d}"] for i in (1, 2, 3)] == ["image1.fits", "image2.fits", "image3.fits"]


def test_combining_combined_images(images):
    header = FitsArray([images.combine(), images.combine(method="median")]).combine().pure_header()
    assert header["NCOMBINE"] == 6
    assert "IMCMB003" not in header


def test_an_exposure_that_is_not_known_everywhere(images, caplog):
    images[1].hedit("EXPTIME", delete=True)
    assert images.combine().pure_header()["EXPTIME"] == 10
    assert "EXPTIME" in caplog.text


def test_a_master_dark_is_scaled_to_the_exposure(make):
    """A dark of 10 s has 5 counts, so the image of 60 s has 30 of them."""
    darks = FitsArray([make(np.full((4, 5), 5.0), f"dark{i}.fits", EXPTIME=10) for i in range(3)])
    science = make(np.full((4, 5), 130.0), "science.fits", EXPTIME=60)
    master = darks.dark_combine()
    np.testing.assert_allclose(science.dark_correction(master, exposure="EXPTIME").data(), 100)
    np.testing.assert_allclose(science.ccdproc(master_dark=master, exposure="EXPTIME").data(), 100)
    np.testing.assert_allclose(FitsArray([science]).dark_correction(master, exposure="EXPTIME")[0].data(), 100)


def test_names_that_are_not_ascii(make):
    """A header can't have them, which must not stop the work."""
    image = make(np.full((4, 5), 5.0), "görüntü.fits")
    assert FitsArray([image]).combine().pure_header()["IMCMB001"] == "g?r?nt?.fits"
    assert image.zero_correction(image).pure_header()["MY-ZERO"] == "g?r?nt?.fits"
