"""The WCS after an operation: exact, whatever way it is written."""

import warnings

import numpy as np
import pytest
from astropy.io.fits import Header
from astropy.wcs import WCS

from myraflib import Fits
from myraflib.headers import replace_wcs, to_save, transform_wcs

TAN = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 150.0, "CRVAL2": 40.0, "CRPIX1": 60.5, "CRPIX2": 31.0}
CD = {"CD1_1": -2.8e-4, "CD1_2": 3e-6, "CD2_1": 2.7e-6, "CD2_2": 2.79e-4}
SIP = {"CTYPE1": "RA---TAN-SIP", "CTYPE2": "DEC--TAN-SIP", "A_ORDER": 3, "B_ORDER": 2, "AP_ORDER": 2, "BP_ORDER": 2,
       "A_2_0": 2e-5, "A_1_1": -1e-5, "A_0_3": 3e-8, "B_0_2": 1e-5, "B_1_1": 4e-6,
       "AP_1_0": 1e-6, "AP_2_0": -2e-5, "AP_1_1": 1e-5, "BP_0_2": -1e-5, "BP_1_1": -4e-6}
WAYS = {
    "CD": {**TAN, **CD},
    "CDELT": {**TAN, "CDELT1": -2.8e-4, "CDELT2": 2.8e-4},
    "CROTA": {**TAN, "CDELT1": -2.8e-4, "CDELT2": 3.1e-4, "CROTA2": 25.0},
    "PC": {**TAN, "CDELT1": -2.8e-4, "CDELT2": 3.1e-4, "PC1_1": 0.9, "PC1_2": -0.3, "PC2_1": 0.3, "PC2_2": 0.9},
    "SIP": {**TAN, **CD, **SIP},
    "TPV": {**TAN, **CD, "CTYPE1": "RA---TPV", "CTYPE2": "DEC--TPV", "PV1_1": 1.0, "PV1_4": 0.02, "PV2_1": 1.0},
}
ANGLE = 0.4
OPERATIONS = {
    "shift": (np.eye(2), (12, -7)),
    "bin": (np.diag([1 / 2, 1 / 5]), (-0.25, -0.4)),
    "rotate": (np.array([[np.cos(ANGLE), np.sin(ANGLE)], [-np.sin(ANGLE), np.cos(ANGLE)]]), (3.5, 8.25)),
}


def sky(header, x, y):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return np.array(WCS(header).all_pix2world(x, y, 0))


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("way", WAYS)
def test_a_pixel_keeps_its_place_in_the_sky(way, operation):
    matrix, offset = OPERATIONS[operation]
    header = Header(WAYS[way])
    points = np.random.default_rng(1).uniform(0, 120, (2, 50))
    moved = matrix @ points + np.array(offset)[:, np.newaxis]

    new = transform_wcs(header, matrix, offset)

    np.testing.assert_allclose(sky(new, *moved), sky(header, *points), rtol=0, atol=1e-10)
    assert dict(header) == WAYS[way], "the given header was changed"


@pytest.mark.parametrize("operation", OPERATIONS)
def test_the_plate_solution_of_a_dss_image(operation):
    """The sample image has one besides its WCS, and it is the one that counts."""
    matrix, offset = OPERATIONS[operation]
    header = Fits.sample().pure_header()
    points = np.random.default_rng(1).uniform(0, 890, (2, 50))
    new = transform_wcs(header, matrix, offset)

    difference = sky(new, *(matrix @ points + np.array(offset)[:, np.newaxis])) - sky(header, *points)
    assert np.abs(difference).max() * 3600 < (1e-6 if operation == "shift" else 2e-4)
    assert new["TELESCOP"] == header["TELESCOP"]


def test_a_new_solution_replaces_the_plate_solution():
    header = replace_wcs(Fits.sample().pure_header(), Header(WAYS["CD"]))
    np.testing.assert_allclose(sky(header, 59.5, 30), [150, 40])


def test_the_inverse_of_a_distortion():
    """AP and BP lead from the sky to pixels, and move with the pixels like A and B."""

    def distortion(header, u, v):
        return np.array([sum(header.get(f"{name}_{p}_{q}", 0) * u ** p * v ** q for p in range(4) for q in range(4))
                         for name in ("AP", "BP")])

    matrix, offset = OPERATIONS["rotate"]
    header = Header(WAYS["SIP"])
    u = np.random.default_rng(1).uniform(-60, 60, (2, 50))
    new = distortion(transform_wcs(header, matrix, offset), *(matrix @ u))
    np.testing.assert_allclose(new, matrix @ distortion(header, *u), atol=1e-12)
    assert np.abs(new).max() > 0.01


def test_alternative_wcs():
    header = Header({**WAYS["CD"], "CTYPE1A": "XDET", "CTYPE2A": "YDET", "CRPIX1A": 1.0, "CRPIX2A": 1.0,
                     "CRVAL1A": 100.0, "CRVAL2A": 200.0, "CDELT1A": 1.0, "CDELT2A": 1.0})
    new = transform_wcs(header, np.diag([0.5, 0.5]), (-0.25, -0.25))
    np.testing.assert_allclose(WCS(new, key="A").wcs_pix2world([[0, 0], [1, 1]], 0), [[100.5, 200.5], [102.5, 202.5]])


def test_physical_pixels():
    """LTV and LTM as IRAF writes them: pixel = LTM * original + LTV, counted from 1."""
    new = transform_wcs(Header({"LTV1": 0.0, "LTV2": 0.0, "LTM1_1": 1.0, "LTM2_2": 1.0}), offset=(-10, -20))
    assert [new["LTV1"], new["LTV2"], new["LTM1_1"]] == [-10, -20, 1]


def test_without_wcs_nothing_changes():
    header = Header({"EXPTIME": 5.0})
    assert transform_wcs(header, np.diag([0.5, 0.5]), (3, 4)) == header


def test_replacing_leaves_nothing_of_the_old_wcs():
    old = Header({"OBJECT": "M31", **WAYS["SIP"], "RADESYS": "FK5", "CTYPE1A": "XDET"})
    new = replace_wcs(old, Header({"OBJECT": "?", **WAYS["PC"]}))
    assert dict(new) == {"OBJECT": "M31", "CTYPE1A": "XDET", **WAYS["PC"]}


def test_keywords_of_the_old_pixels():
    assert dict(to_save(Header({"BLANK": 0, "CHECKSUM": "x", "DATASUM": "1", "FILTER": "V"}))) == {"FILTER": "V"}
