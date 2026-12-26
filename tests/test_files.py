"""Opening and writing files."""

import gc

import cv2
import numpy as np
import pytest

from myraflib import Fits, FitsArray

pytestmark = pytest.mark.usefixtures("defaults")


@pytest.fixture
def images(make):
    return FitsArray([make(np.full((3, 4), i), f"image{i}.fits", FILTER="RV"[i % 2]) for i in range(3)])


def test_the_output_folder_is_made(images, tmp_path):
    output = tmp_path / "new" / "results"
    result = images.add(1, output=str(output))
    assert abs(result) == [str(output / f"image{i}.fits") for i in range(3)]
    assert len(images.save_as(str(tmp_path / "copies"))) == 3


def test_a_file_is_no_output_folder(images):
    with pytest.raises(NotADirectoryError, match="image0.fits"):
        images.add(1, output=abs(images[0]))


@pytest.mark.parametrize("keys", ["FILTER", ["FILTER"]])
def test_groups_keep_their_images(images, keys):
    """The results of an operation are temporary files that go with their Fits objects."""
    groups = list((images + 1).group_by(keys).values())
    gc.collect()
    assert [[image.data()[0, 0] for image in group] for group in groups] == [[1, 3], [2]]


def test_groups_have_the_same_objects(images):
    assert images.group_by("FILTER")[("R",)][1] is images[2]


def test_a_pattern_gives_sorted_files(images, tmp_path, monkeypatch):
    names = [str(tmp_path / f"image{i}.fits") for i in (2, 0, 1)]
    monkeypatch.setattr("myraflib.fitsarray.glob", lambda pattern: names)
    assert abs(FitsArray.from_pattern(str(tmp_path / "*.fits"))) == sorted(names)


@pytest.mark.parametrize("extension", ["png", "tiff"])
@pytest.mark.parametrize("dtype", ["uint8", "uint16"])
def test_an_image_keeps_its_depth(tmp_path, dtype, extension):
    data = np.linspace(0, np.iinfo(dtype).max, 12).astype(dtype).reshape(3, 4)
    for name, image in (("gray", data), ("colour", np.dstack([data] * 3)), ("görüntü", np.dstack([data] * 4))):
        path = tmp_path / f"{name}.{extension}"
        path.write_bytes(cv2.imencode(path.suffix, image)[1].tobytes())
        np.testing.assert_array_equal(Fits.from_image(str(path)).data(), data)


def test_a_file_that_is_no_image(tmp_path):
    for name, content in (("notes.png", b"text"), ("empty.png", b"")):
        (tmp_path / name).write_bytes(content)
        with pytest.raises(ValueError, match=name):
            Fits.from_image(str(tmp_path / name))


def test_save_as_onto_itself_keeps_the_image(make):
    image = make(np.arange(12.0).reshape(3, 4))
    before = image.file.read_bytes()
    assert image.save_as(str(image.file), override=True).file.read_bytes() == before
    with pytest.raises(FileExistsError):
        image.save_as(str(image.file))
