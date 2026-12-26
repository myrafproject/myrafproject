"""Opening and writing files."""

import numpy as np
import pytest

from myraflib import FitsArray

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
