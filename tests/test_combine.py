"""Combined images."""

import inspect

import numpy as np
import pytest

from myraflib import FitsArray
from myraflib.error import ImageError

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


@pytest.fixture
def struck(make):
    """Five images of 100 to 104 counts. A cosmic ray hit the third, and a pixel of the second is dead."""
    data = [np.full((4, 5), 100.0 + i) for i in range(5)]
    data[2][1, 3] = 60_000
    data[1][3, 0] = 0
    return FitsArray([make(each, f"struck{i}.fits", EXPTIME=10) for i, each in enumerate(data)])


@pytest.mark.parametrize("method", ["average", "median"])
def test_minmax_leaves_out_the_lowest_and_the_highest(struck, method):
    data = struck.combine(method=method, clipping="minmax").data()
    assert data[0, 0] == pytest.approx(102)
    # without 100 and the cosmic ray, and without the dead pixel and 104
    assert data[1, 3] == pytest.approx({"average": (101 + 103 + 104) / 3, "median": 103}[method])
    assert data[3, 0] == pytest.approx({"average": (100 + 102 + 103) / 3, "median": 102}[method])


def test_a_sum_makes_up_for_what_was_left_out(struck):
    """The header has the exposure of all images, so the counts must be those of all images, too."""
    result = struck.combine(method="sum", clipping="minmax")
    assert result.pure_header()["EXPTIME"] == 50
    np.testing.assert_allclose(result.data(), 5 * struck.combine(clipping="minmax").data())
    np.testing.assert_allclose(struck.combine(method="sum").data()[0, 0], 510)


def test_minmax_uses_the_weights_of_what_is_left(struck):
    result = struck.combine(clipping="minmax", weights=[1, 1, 2, 1, 1])
    assert result.data()[0, 0] == pytest.approx((101 + 2 * 102 + 103) / 4)


@pytest.mark.parametrize("weights", [None, [1] * 11 + [3]])
def test_sigma_leaves_no_hole_where_it_leaves_out_a_pixel(make, weights):
    data = [np.full((4, 5), 100.0) for _ in range(12)]
    data[4][1, 3] = 60_000
    images = FitsArray([make(each, f"image{i}.fits") for i, each in enumerate(data)])
    np.testing.assert_allclose(images.combine(clipping="sigma", weights=weights).data(), 100)


@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize("number", [3, 4, 5, 10, 15])
def test_sigma_leaves_out_cosmic_rays_and_little_else(make, number, whole):
    """An outlier among up to 10 images is never 3 standard deviations from the mean: it is a part of both."""
    random = np.random.default_rng(number)
    data = random.normal(1000, 3, (number, 60, 80))
    if whole:
        data = np.rint(data)
    clean = data.mean(axis=0)
    hit = random.random(clean.shape) < 0.03
    data[1][hit] += random.uniform(100, 50_000, hit.sum())

    result = FitsArray([make(each, f"image{i}.fits") for i, each in enumerate(data)]).combine(clipping="sigma").data()
    assert np.abs(result[hit] - 1000).max() < 15
    # Good pixels that are left out make the result noisier than the mean of all
    assert result[~hit].std() < 1.06 * clean[~hit].std()
    assert result.mean() == pytest.approx(1000, abs=0.1)


def test_sigma_with_two_images_says_that_it_cannot_choose(struck, caplog):
    result = struck[2:4].combine(clipping="sigma")
    assert result.data()[1, 3] == pytest.approx((60_000 + 103) / 2)
    assert "at least 3" in caplog.text


def test_pixels_without_a_value_are_left_out(make):
    data = np.full((3, 4, 5), 100.0)
    data[1, 2, 2] = np.nan
    data[:, 0, 0] = np.nan
    result = FitsArray([make(each, f"image{i}.fits") for i, each in enumerate(data)]).combine().data()
    assert result[2, 2] == 100 and np.isnan(result[0, 0])


def test_minmax_needs_three_images(struck):
    with pytest.raises(ValueError, match="at least 3"):
        struck[:2].combine(clipping="minmax")


@pytest.mark.parametrize("name", ["combine", "dark_combine", "flat_combine"])
def test_the_median_says_that_it_does_not_use_weights(struck, caplog, name):
    combine = getattr(struck, name)
    combine(method="median", weights=[1, 1, 1, 1, 1])
    combine(method="average", weights=[1, 2, 3, 4, 5])
    assert "weights" not in caplog.text
    combine(method="median", weights=[1, 2, 3, 4, 5])
    assert "does not use weights" in caplog.text


@pytest.fixture
def science(make):
    return make(np.full((4, 5), 100.0), "science.fits")


@pytest.fixture
def flat(make):
    """A flat of 1000 and 3000 counts, with a dead pixel, a negative one and one without a value."""
    data = np.full((4, 5), 1000.0)
    data[:, ::2] = 3000
    data[0, 0], data[1, 1], data[2, 2] = 0, -20, np.nan
    return make(data, "flat.fits")


WAYS = {
    "flat_correction": lambda image, flat, **options: image.flat_correction(flat, **options),
    "ccdproc": lambda image, flat, **options: image.ccdproc(master_flat=flat, **options),
    "many flat_correction": lambda image, flat, **options: FitsArray([image]).flat_correction(flat, **options)[0],
    "many ccdproc": lambda image, flat, **options: FitsArray([image]).ccdproc(master_flat=flat, **options)[0],
}


@pytest.mark.parametrize("way", WAYS)
class TestFlat:
    def test_pixels_without_light_are_left_as_they_are(self, science, flat, way, caplog):
        data = WAYS[way](science, flat).data()
        good = flat.data() > 0
        mean = flat.data()[good].mean()
        np.testing.assert_allclose(data[good], 100 * mean / flat.data()[good], rtol=1e-6)
        np.testing.assert_allclose(data[~good], 100)
        assert "3 pixels" in caplog.text

    def test_lowest_value(self, science, flat, way, caplog):
        used = np.where(flat.data() >= 2000, flat.data(), 2000)
        np.testing.assert_allclose(WAYS[way](science, flat, min_value=2000).data(), 100 * used.mean() / used, rtol=1e-6)
        assert f"{np.sum(used == 2000)} pixels" in caplog.text

    def test_good_flat_gives_no_warning(self, make, science, way, caplog):
        data = WAYS[way](science, make(np.full((4, 5), 7.0), "good.fits")).data()
        np.testing.assert_allclose(data, 100)
        assert not caplog.records

    def test_a_flat_without_any_light(self, make, science, way):
        with pytest.raises((ValueError, ImageError), match="No pixel of the flat"):
            WAYS[way](science, make(np.zeros((4, 5)), "dark.fits"))

    @pytest.mark.parametrize("value", [0, -1])
    def test_lowest_value_must_be_positive(self, science, flat, way, value):
        with pytest.raises((ValueError, ImageError), match="min_value"):
            WAYS[way](science, flat, min_value=value)


def test_cosmic_clean_without_a_kernel(make):
    """The kernel of one image and of many is the same when none is given."""
    image = make(np.random.default_rng(1).normal(1000, 5, (32, 32)), "sky.fits")
    assert inspect.signature(FitsArray.cosmic_clean).parameters["psfk"].default is None
    np.testing.assert_array_equal(FitsArray([image]).cosmic_clean(fsmode="convolve")[0].data(),
                                  image.cosmic_clean(fsmode="convolve").data())


@pytest.mark.parametrize("cleantype", ["median", "Median", "medmask", "meanmask", "idw"])
def test_cosmic_rays_become_sky(make, cleantype):
    data = np.random.default_rng(1).normal(200, 5, (100, 120)).astype("float32")
    rays = [20, 50, 70], [30, 60, 90]
    data[rays] += 5000
    cleaned = make(data).cosmic_clean(cleantype=cleantype).data()
    np.testing.assert_allclose(cleaned[rays], 200, atol=10)
    data[rays] = cleaned[rays]
    np.testing.assert_array_equal(cleaned, data)
