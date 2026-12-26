"""What a FitsArray does when an operation fails for one of its images."""

import pickle

import numpy as np
import pytest
from astropy.coordinates import SkyCoord

from myraflib import Fits, FitsArray
from myraflib.error import ImageError, NumberOfElementError, Unsolvable

pytestmark = pytest.mark.usefixtures("defaults")

OPERATIONS = {
    "add": lambda images: images + 1,
    "imarith": lambda images: images.imarith(2, "*"),
    "shift": lambda images: images.shift(1, 1),
    "rotate": lambda images: images.rotate(0.1),
    "crop": lambda images: images.crop(1, 1, 5, 5),
    "bin": lambda images: images.bin(2),
    "cosmic_clean": lambda images: images.cosmic_clean(),
    "zero_correction": lambda images: images.zero_correction(images[0]),
    "ccdproc": lambda images: images.ccdproc(master_zero=images[0]),
    "header": lambda images: images.header(),
    "data": lambda images: images.data(),
    "value": lambda images: images.value(2, 3),
    "hedit": lambda images: images.hedit("KEY", 1),
    "photometry_sep": lambda images: images.photometry_sep(5, 5, 2),
    "photometry": lambda images: images.photometry([5], [5], [2]),
}


@pytest.fixture
def paths(make):
    """Three files, and the second one is broken."""
    images = [make(np.random.default_rng(i).normal(100, 5, (20, 30)), f"image{i}.fits") for i in range(3)]
    images[1].file.write_bytes(b"not a FITS file")
    return [abs(image) for image in images]


@pytest.mark.parametrize("name", OPERATIONS)
def test_the_error_names_the_file(paths, name):
    with pytest.raises(ImageError, match="image1.fits") as caught:
        OPERATIONS[name](FitsArray.from_paths(paths))
    assert caught.value.file == paths[1]
    assert caught.value.__cause__ is caught.value.error


@pytest.mark.parametrize("name", OPERATIONS)
def test_skipped_images_are_listed(paths, name, caplog):
    images = FitsArray.from_paths(paths, on_error="skip")
    result = OPERATIONS[name](images)
    assert len(result) == {"hedit": 3, "photometry": 4}.get(name, 2)
    assert [each.file for each in images.skipped] == [paths[1]]
    assert paths[1] in caplog.text
    if isinstance(result, FitsArray):
        assert result.skipped == images.skipped
        assert result.on_error == result[:1].on_error == "skip"


def test_skipped_is_about_the_last_operation(paths):
    images = FitsArray.from_paths(paths, on_error="skip")
    images.data()
    del images[1]
    images.data()
    assert images.skipped == []


def test_when_all_fail_the_reason_is_told(paths):
    images = FitsArray.from_paths(paths[1:2], on_error="skip")
    with pytest.raises(NumberOfElementError, match="bin failed for all images.*image1.fits"):
        images.bin(2)


def test_files_that_do_not_exist(paths, tmp_path):
    missing = str(tmp_path / "missing.fits")
    with pytest.raises(ImageError, match="missing.fits: FileNotFoundError"):
        FitsArray.from_paths([paths[0], missing])

    images = FitsArray.from_paths([paths[0], missing, paths[2]], on_error="skip")
    assert abs(images) == [paths[0], paths[2]]
    assert [each.file for each in images.skipped] == [missing]


def test_an_image_without_a_wcs(paths):
    images = FitsArray.from_paths(paths[::2])
    with pytest.raises(Unsolvable, match="image0.fits"):
        images.pixels_to_skys(1, 1)
    with pytest.raises(Unsolvable, match="image0.fits"):
        images.skys_to_pixels(SkyCoord(1, 1, unit="deg"))

    solved = Fits.sample()
    images = FitsArray([solved, images[0]], on_error="skip")
    assert images.pixels_to_skys(1, 1).index.to_list() == [abs(solved)]
    assert len(images.skipped) == 1


def test_on_error_is_checked(paths):
    with pytest.raises(ValueError, match="on_error"):
        FitsArray.from_paths(paths, on_error="ignore")


def test_the_error_can_be_sent_to_another_process(paths):
    error = pickle.loads(pickle.dumps(ImageError(paths[0], ValueError("wrong"))))
    assert (error.file, str(error)) == (paths[0], f"{paths[0]}: ValueError: wrong")
