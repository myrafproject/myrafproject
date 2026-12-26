"""Photometry of made-up stars, whose light is known."""

import numpy as np
import pandas as pd
import pytest

from myraflib import FitsArray

KINDS = ["photometry_sep", "photometry_phu"]
X, Y, FLUX = 60.3, 25.6, 50_000.0


def star(shape, x, y, flux, sigma=2.0):
    ys, xs = np.mgrid[:shape[0], :shape[1]]
    return flux / (2 * np.pi * sigma ** 2) * np.exp(-((xs - x) ** 2 + (ys - y) ** 2) / (2 * sigma ** 2))


@pytest.fixture
def field(make):
    """An image that is wider than high, with one star."""

    def _field(sky=0.0, flux=FLUX, name="star.fits", **cards):
        return make(star((50, 100), X, Y, flux) + sky, name, **cards)

    return _field


@pytest.fixture
def crowd(make):
    """144 times the same star, with the noise of its light, of the sky and of the camera."""

    def _crowd(gain, sky, flux, noise=5.0):
        random = np.random.default_rng(3)
        side, step = 12, 60
        electrons = np.tile(star((step, step), 30.2, 29.7, flux * gain), (side, side)) + sky * gain
        counts = (random.poisson(electrons) + random.normal(0, noise, electrons.shape)) / gain
        places = np.arange(side) * step
        xs, ys = np.meshgrid(places + 30.2, places + 29.7)
        return make(counts, "crowd.fits"), xs.ravel().tolist(), ys.ravel().tolist()

    return _crowd


@pytest.mark.parametrize("kind", KINDS)
class TestSky:
    @pytest.mark.parametrize("sky", [0, 200, 1000])
    def test_does_not_change_the_flux(self, field, kind, sky):
        table = getattr(field(sky), kind)(X, Y, 10)
        assert table["flux"].iloc[0] == pytest.approx(FLUX, rel=2e-3)
        assert table["sky"].iloc[0] == pytest.approx(sky, abs=0.01)
        assert table["sky_rms"].iloc[0] == pytest.approx(0, abs=0.01)

    def test_does_not_change_the_magnitude(self, field, kind):
        mags = [getattr(field(sky, name=f"{sky}.fits"), kind)(X, Y, 10)["mag"].iloc[0] for sky in (0, 1000)]
        assert mags[0] == pytest.approx(mags[1], abs=1e-3)

    def test_ring_is_an_option(self, make, kind):
        data = np.full((80, 80), 100.0)
        ys, xs = np.mgrid[:80, :80]
        far = np.hypot(xs - 40, ys - 40)
        data[(far >= 20) & (far < 30)] = 300
        fits = make(data)
        assert getattr(fits, kind)(40, 40, 5)["sky"].iloc[0] == pytest.approx(100)
        assert getattr(fits, kind)(40, 40, 5, annulus=(21, 29))["sky"].iloc[0] == pytest.approx(300)

    @pytest.mark.parametrize("annulus", [(10, 10), (20, 10), (-1, 5), (5,), 7])
    def test_ring_must_be_a_ring(self, field, kind, annulus):
        with pytest.raises(ValueError, match="annulus"):
            getattr(field(), kind)(X, Y, 10, annulus=annulus)

    def test_another_star_in_the_ring_is_left_out(self, make, kind):
        random = np.random.default_rng(1)
        data = 500 + random.normal(0, 5, (80, 80)) + star((80, 80), 40, 40, FLUX) + star((80, 80), 60, 40, 1e6)
        assert getattr(make(data), kind)(40, 40, 8)["flux"].iloc[0] == pytest.approx(FLUX, rel=0.01)

    def test_at_the_edge_only_the_pixels_of_the_image_count(self, make, kind):
        table = getattr(make(np.full((50, 60), 100.0)), kind)([0, 59], [0, 49], 10)
        assert table["flux"].to_numpy() == pytest.approx([0, 0], abs=1e-6)

    def test_star_outside_the_image_has_no_flux(self, field, kind):
        row = getattr(field(100), kind)(500, 500, 10).iloc[0]
        assert np.isnan([row["flux"], row["flux_error"], row["snr"], row["mag"], row["merr"], row["sky"]]).all()

    def test_every_star_and_aperture_has_its_row(self, field, kind):
        table = getattr(field(100), kind)([X, 20], [Y, 20], [5, 10])
        assert table[["xcentroid", "ycentroid", "aperture"]].to_numpy().tolist() == [
            [X, Y, 5], [20, 20, 5], [X, Y, 10], [20, 20, 10]]
        assert table["sky"].nunique() <= 2

    def test_no_star_gives_an_empty_table(self, field, kind):
        table = getattr(field(), kind)([], [], 10)
        assert len(table) == 0 and "flux" in table


@pytest.mark.parametrize("kind", KINDS)
class TestError:
    @pytest.mark.parametrize("gain, sky, flux", [(1.0, 1000, 20_000), (4.0, 1000, 20_000), (0.5, 20, 200_000)])
    def test_is_the_scatter_of_equal_stars(self, crowd, kind, gain, sky, flux):
        fits, xs, ys = crowd(gain, sky, flux)
        table = getattr(fits, kind)(xs, ys, 8, gain=gain)
        assert table["flux_error"].mean() == pytest.approx(table["flux"].std(), rel=0.15)
        assert table["flux"].mean() == pytest.approx(flux, rel=0.005)

    def test_gain_can_be_a_keyword(self, field, kind):
        fits = field(100, EGAIN=2.5)
        by_name = getattr(fits, kind)(X, Y, 10, gain="EGAIN")
        pd.testing.assert_frame_equal(by_name, getattr(fits, kind)(X, Y, 10, gain=2.5))
        with pytest.raises(KeyError):
            getattr(fits, kind)(X, Y, 10, gain="NOSUCH")

    @pytest.mark.parametrize("gain", [0, -1, float("nan")])
    def test_gain_must_be_positive(self, field, kind, gain):
        with pytest.raises(ValueError, match="gain"):
            getattr(field(), kind)(X, Y, 10, gain=gain)

    def test_exposure_only_changes_the_magnitude(self, field, kind):
        fits = field(100)
        without, with_it = (getattr(fits, kind)(X, Y, 10, exposure=each).iloc[0] for each in (None, 100))
        assert without["flux_error"] == with_it["flux_error"] > 0
        assert with_it["mag"] - without["mag"] == pytest.approx(5)

    def test_no_light_has_no_magnitude(self, make, kind):
        data = np.full((60, 60), 100.0)
        data[30, 30] = 50
        row = getattr(make(data), kind)(30, 30, 5).iloc[0]
        assert row["flux"] == pytest.approx(-50)
        assert np.isnan(row["mag"]) and np.isnan(row["merr"])

    def test_snr_is_flux_over_its_error(self, field, kind):
        row = getattr(field(100), kind)(X, Y, 10).iloc[0]
        assert row["snr"] == pytest.approx(row["flux"] / row["flux_error"])

    def test_snr_grows_with_the_light(self, crowd, kind):
        fits, xs, ys = crowd(1.0, 1000, 20_000)
        table = getattr(fits, kind)(xs, ys, 8)
        assert table["snr"].mean() == pytest.approx(table["flux"].mean() / table["flux"].std(), rel=0.15)


class TestMagnitude:
    @pytest.mark.parametrize("flux", [0, 0.0, -5, np.float64(0)])
    def test_needs_light(self, field, flux):
        assert np.isnan(field().flux_to_mag(flux, 1.0, 10)).all()

    def test_of_light(self, field):
        mag, error = field().flux_to_mag(1000, 10, 10)
        assert mag == pytest.approx(-5 + 25)
        assert error == pytest.approx(0.010857)

    def test_unknown_error_stays_unknown(self, field):
        mag, error = field().flux_to_mag(1000, float("nan"), 10)
        assert mag == pytest.approx(-5 + 25) and np.isnan(error)


def test_both_packages_agree(field):
    table = field(300).photometry(X, Y, 10)
    assert table["package"].tolist() == ["sep", "phu"]
    assert table["flux"].iloc[0] == pytest.approx(table["flux"].iloc[1], rel=1e-3)


def test_of_many_images(field):
    images = FitsArray([field(sky, name=f"{sky}.fits") for sky in (0, 1000)])
    for kind in [*KINDS, "photometry"]:
        table = getattr(images, kind)(X, Y, 10, annulus=(15, 20), gain=2.0)
        assert table["flux"].to_numpy() == pytest.approx(FLUX, rel=2e-3)


def test_extract_of_an_empty_sky_gives_an_empty_table(make):
    empty = make(np.random.default_rng(0).normal(100, 5, (64, 64)))
    table = empty.extract()
    assert len(table) == 0
    assert {"xcentroid", "ycentroid", "flux"} <= set(table.columns)
