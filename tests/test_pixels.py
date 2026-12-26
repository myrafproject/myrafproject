"""Pixels: none is changed that should not be, and x and y are not mixed up."""

import numpy as np
import pytest

from myraflib import Fits, FitsArray

pytestmark = pytest.mark.usefixtures("defaults")

# 3 rows and 4 columns, each pixel is 10 * y + x
GRID = np.arange(3)[:, np.newaxis] * 10 + np.arange(4)


@pytest.mark.parametrize("data", [[[0.9, 2.99]], [[-0.5, 1e6 + 0.25]], [[0.9, 1.1]]])
def test_decimals_are_kept(data):
    np.testing.assert_allclose(Fits.from_data_header(np.array(data)).data(), data, rtol=1e-7)


def test_whole_numbers_are_kept_in_a_small_type():
    saved = Fits.from_data_header(np.array([[0.0, 65535.0]]))
    np.testing.assert_array_equal(saved.data(), [[0, 65535]])
    assert saved.pure_header()["BITPIX"] == 16


@pytest.mark.parametrize("value", [np.nan, np.inf, 1e300, 2.0 ** 40 + 1])
def test_unusual_values_are_kept(value):
    np.testing.assert_array_equal(Fits.from_data_header(np.array([[value, 1.0]])).data(), [[value, 1.0]])


def test_high_precision_keeps_every_digit(monkeypatch):
    monkeypatch.setattr(Fits, "high_precision", True)
    assert Fits.from_data_header(np.array([[1 / 3]])).data()[0, 0] == 1 / 3


def test_an_operation_keeps_decimals(make):
    image = make(np.array([[40000, 1], [2, 65535]], dtype="uint16"))
    np.testing.assert_allclose((image / 3).data(), image.data() / 3, rtol=1e-7)
    np.testing.assert_allclose((2 / image).data(), 2 / image.data(), rtol=1e-6)


def test_a_normalised_flat_corrects(make):
    flat = make(np.array([[0.8, 1.2]]), "flat.fits")
    science = make(np.array([[800, 1200]]), "science.fits")
    np.testing.assert_allclose(science.flat_correction(flat).data(), [[1000, 1000]], rtol=1e-6)


def test_value_is_x_then_y(make):
    image = make(GRID)
    assert image.value(3, 1) == 13
    assert FitsArray([image]).value(3, 1)["value"].to_list() == [13]
    with pytest.raises(IndexError):
        image.value(1, 3)


def test_bin_is_x_then_y(make):
    binned = make(GRID).bin([2, 3])
    np.testing.assert_array_equal(binned.data(), [[10.5, 12.5]])


def test_bin_with_one_factor(make):
    np.testing.assert_array_equal(make(GRID).bin(2, func=np.sum).data(), [[22, 30]])


def test_cosmic_clean(defaults):
    """The example of issue 25."""
    image = Fits.sample()
    cleaned = image.cosmic_clean()
    assert isinstance(cleaned, Fits)
    assert cleaned.data().shape == image.data().shape
