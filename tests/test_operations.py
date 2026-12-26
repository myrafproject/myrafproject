"""Operations that move pixels: the header stays and the stars keep their place in the sky."""

import math
import re

import numpy as np
import pytest
from astropy import units
from astropy.coordinates import SkyCoord
from astropy.io.fits import Header
from astropy.table import Table
from astropy.wcs import WCS

from myraflib import Fits, FitsArray, fits as fits_module
from myraflib.error import Unsolvable

pytestmark = pytest.mark.usefixtures("defaults")

WIDTH, HEIGHT = 240, 160
CARDS = {"OBJECT": "M31", "EXPTIME": 60.0, "FILTER": "V", "DATE-OBS": "2024-05-01T20:00:00"}
SOLUTION = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 150.0, "CRVAL2": 40.0, "CRPIX1": 100.0,
            "CRPIX2": 70.0, "CD1_1": -2.8e-4, "CD1_2": 3e-6, "CD2_1": 2.7e-6, "CD2_2": 2.79e-4, "RADESYS": "ICRS"}
STARS = np.random.default_rng(3).uniform((30, 30), (WIDTH - 30, HEIGHT - 30), (25, 2))


def picture(stars, peaks=None, sigma=1.6, noise=2):
    y, x = np.mgrid[:HEIGHT, :WIDTH]
    peaks = np.linspace(500, 4000, len(stars)) if peaks is None else peaks
    light = sum(p * np.exp(-((x - a) ** 2 + (y - b) ** 2) / 2 / sigma ** 2) for (a, b), p in zip(stars, peaks))
    return light + np.random.default_rng(5).normal(100 if noise else 0, noise, (HEIGHT, WIDTH))


@pytest.fixture
def one_star(make):
    """
    Only a star at (150, 60) on an image that is not square, without noise.

    It is wide, so that its centre is still exact when 4 pixels are binned to one.
    """
    return make(picture([(150, 60)], [20000], sigma=4, noise=0).astype("f4"), header=Header({**CARDS, **SOLUTION}))


def star(image):
    """Where the star is, in pixels and in the sky."""
    data = image.data()
    y, x = np.indices(data.shape)
    x, y = (x * data).sum() / data.sum(), (y * data).sum() / data.sum()
    return (x, y), WCS(image.pure_header()).pixel_to_world(x, y)


@pytest.mark.parametrize("name, arguments", [
    ("shift", (17, -9)), ("rotate", (0.3,)), ("rotate", (math.pi / 2,)), ("crop", (100, 20, 90, 80)), ("bin", ([2, 4],))
])
def test_moving_pixels(one_star, name, arguments):
    before, place = star(one_star)
    changed = getattr(one_star, name)(*arguments)
    after, new_place = star(changed)

    assert np.hypot(*np.subtract(before, after)) > 5
    # The scale is 1 arc second in a pixel
    assert place.separation(new_place) < 1e-3 * units.arcsec

    header = changed.pure_header()
    assert {key: header[key] for key in CARDS} == CARDS
    assert (header["NAXIS2"], header["NAXIS1"]) == changed.data().shape

    again = getattr(one_star, name)(*arguments).pure_header()
    assert WCS(again).wcs.compare(WCS(header).wcs), "not the same twice"


def test_without_a_wcs_none_is_made(make):
    changed = make(np.eye(20), **{"FILTER": "V"}).bin(2)
    assert changed.pure_header()["FILTER"] == "V"
    assert not WCS(changed.pure_header()).has_celestial


@pytest.fixture
def field(make):
    """The same field twice, the second time turned and moved. Only the first is solved."""
    cos, sin = math.cos(0.2), math.sin(0.2)
    moved = (STARS - (120, 80)) @ np.array([[cos, sin], [-sin, cos]]) + (124, 77)
    solved = make(picture(STARS).astype("f4"), "solved.fits", Header({**CARDS, **SOLUTION}))
    other = make(picture(moved).astype("f4"), "other.fits", Header({**CARDS, "FILTER": "R"}))
    return solved, other, moved


def separations(image, stars):
    """How far the known sky positions of the stars are from the ones the image gives, in arc seconds."""
    true = WCS(Header(SOLUTION)).pixel_to_world(*STARS.T)
    return WCS(image.pure_header()).pixel_to_world(*np.transpose(stars)).separation(true).arcsec


def test_solve_from_another_image(field):
    solved, other, moved = field
    result = other.solve_from(solved)
    np.testing.assert_array_equal(result.data(), other.data())
    assert result.pure_header()["FILTER"] == "R"
    assert separations(result, moved).max() < 0.2

    with pytest.raises(Unsolvable):
        solved.solve_from(other)


def test_align(field):
    solved, other, moved = field
    source = other.solve_from(solved)
    aligned = source.align(solved)
    header = aligned.pure_header()
    assert (header["FILTER"], header["EXPTIME"]) == ("R", 60)
    assert separations(aligned, STARS).max() < 0.2


def test_solve_field(field, monkeypatch):
    """astrometry.net gives a header of its own; only the WCS of it is taken."""

    class Nova:
        def solve_from_image(self, *_, **__):
            return Header({"SIMPLE": True, "NAXIS": 0, "DATE": "2026-01-01", "IMAGEW": 1, **SOLUTION})

    monkeypatch.setattr(fits_module, "AstrometryNet", Nova)
    solved, other, moved = field
    result = FitsArray([other, solved]).solve_field("key", reference=solved)
    assert [each.pure_header()["FILTER"] for each in result] == ["R", "V"]
    assert separations(result[0], moved).max() < 0.2
    assert separations(result[1], STARS).max() < 0.2
    assert "IMAGEW" not in solved.solve_field("key").pure_header()


def test_photometry_after_an_operation(one_star):
    table = one_star.shift(5, 5).photometry_sep(155, 65, 6, headers="FILTER", exposure="EXPTIME")
    assert len(table) == 1
    assert isinstance(Fits.from_path(abs(one_star)).pixels_to_skys(1, 1).sky.iloc[0], SkyCoord)


def test_map_to_sky_searches_the_whole_image(one_star, simbad):
    """The image is 4 arc minutes wide: corners that are rounded to 0.1 degrees are beside it."""
    one_star.map_to_sky()
    query, = simbad
    numbers = re.search(r"POLYGON\('ICRS', ([^)]*)\)", query).group(1).split(",")
    searched = SkyCoord(np.reshape([float(each) for each in numbers], (-1, 2)), unit="deg")
    corners = WCS(one_star.pure_header()).pixel_to_world(
        [-0.5, -0.5, WIDTH - 0.5, WIDTH - 0.5], [-0.5, HEIGHT - 0.5, HEIGHT - 0.5, -0.5])
    assert searched.separation(corners).max() < 1e-3 * units.arcsec


def test_map_to_sky_keeps_what_is_on_the_image(one_star, monkeypatch):
    places = {"first pixel": (-0.4, -0.4), "last pixel": (WIDTH - 0.6, HEIGHT - 0.6), "star": (150, 60),
              "left": (-0.6, 10), "above": (10, HEIGHT - 0.4)}
    skies = WCS(one_star.pure_header()).pixel_to_world(*np.transpose(list(places.values())))
    answer = Table({"main_id": list(places), "ra": skies.ra.deg, "dec": skies.dec.deg})
    monkeypatch.setattr(fits_module.Simbad, "query_tap", lambda *_, **__: answer)
    found = one_star.map_to_sky()
    assert found["name"].tolist() == ["first pixel", "last pixel", "star"]
    np.testing.assert_allclose(found[["xcentroid", "ycentroid"]].iloc[2].tolist(), (150, 60), atol=1e-4)
