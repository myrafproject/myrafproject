"""The WCS that an operation writes: IRAF reads it like astropy does (issue #182)."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS

from myraflib import Fits, FitsArray, _astrometry, _storage

PLACE = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRPIX1": 12.0, "CRPIX2": 9.0, "CRVAL1": 10.0, "CRVAL2": 20.0}
SCALES: dict[str, dict[str, Any]] = {
    "cd": {"CD1_1": -1e-4, "CD2_2": 1e-4},
    "skewed cd": {"CD1_1": -1e-4, "CD1_2": 2e-5, "CD2_1": 3e-5, "CD2_2": 1.2e-4},
    "cdelt": {"CDELT1": -1e-4, "CDELT2": 1.1e-4},
    "crota": {"CDELT1": -1e-4, "CDELT2": 1e-4, "CROTA2": 25.0},
    "pc": {"PC1_1": 0.9, "PC1_2": 0.3, "PC2_1": -0.2, "PC2_2": 1.0, "CDELT1": -1e-4, "CDELT2": 1.1e-4},
}
SIP = {"CTYPE1": "RA---TAN-SIP", "CTYPE2": "DEC--TAN-SIP", "A_ORDER": 2, "B_ORDER": 2, "A_2_0": 1e-5, "B_1_1": 2e-5}
TPV = {"CTYPE1": "RA---TPV", "CTYPE2": "DEC--TPV", "PV1_1": 1.0, "PV1_2": 1e-3, "PV2_1": 1.0, "PV2_5": 2e-3}
CHANGES: dict[str, Callable[[Fits, Path | None], Fits]] = {
    "crop": lambda image, folder: image.crop(3, 2, 20, 15, save_to=folder),
    "bin": lambda image, folder: image.bin(2, save_to=folder),
    "shift": lambda image, folder: image.shift(1.5, -2, save_to=folder),
    "rotate": lambda image, folder: image.rotate(30, save_to=folder),
}
PLACES = np.array([[0.0, 0.0], [7.0, 3.0], [13.0, 9.0]])


def make(path: Path, *cards: dict[str, Any]) -> Fits:
    header = fits.Header()
    for some in cards:
        header.update(some)
    fits.PrimaryHDU(np.arange(600, dtype=np.float32).reshape(20, 30), header).writeto(path)
    return Fits.from_path(path)


def as_iraf(header: fits.Header) -> WCS:
    """Return the WCS from what IRAF 2.18.1 reads (``sys/mwcs/iwctype.x``); CDELT does not count next to a CD."""
    known = re.compile(r"(CTYPE|CRPIX|CRVAL|CDELT)[12]$|CD[12]_[12]$|CROTA2$")
    read = fits.Header([card for card in header.cards if known.match(card.keyword)])
    if any(key.startswith("CD") and "_" in key for key in read):
        for key in ("CDELT1", "CDELT2", "CROTA2"):
            read.remove(key, ignore_missing=True)
    for axis, name in ((1, "RA"), (2, "DEC")):
        read[f"CTYPE{axis}"] = f"{name:-<5}TAN"
    return WCS(read)


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("scale", SCALES)
def test_iraf_reads_the_same_positions(tmp_path: Path, scale: str, change: str) -> None:
    image = make(tmp_path / "a.fits", PLACE, SCALES[scale])
    header = fits.getheader(CHANGES[change](image, tmp_path / "out").path)
    assert header["CD1_1"] and not any(re.match(r"PC\d|CDELT|CROTA", key) for key in header)
    wanted = WCS(header).all_pix2world(PLACES, 0)
    np.testing.assert_allclose(as_iraf(header).all_pix2world(PLACES, 0), wanted, rtol=0, atol=1e-11)
    if change == "crop":  # and they are those of the same pixels before
        before = WCS(fits.getheader(tmp_path / "a.fits")).all_pix2world(PLACES + [3, 2], 0)
        np.testing.assert_allclose(wanted, before, rtol=0, atol=1e-11)


def test_an_aligned_image_too(tmp_path: Path) -> None:
    reference = make(tmp_path / "a.fits", PLACE, SCALES["cd"])
    moved = make(tmp_path / "b.fits", PLACE, SCALES["pc"], {"CRPIX1": 13.0})
    (first, second) = FitsArray([reference, moved]).align(0, method="wcs", save_to=tmp_path / "out")
    header = fits.getheader(second.path)
    assert header["CD1_1"] == -1e-4 and "CDELT1" not in header and "PC1_1" not in header
    assert first.path is not None


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("scale", [*SCALES, "survey"])
def test_a_changed_wcs_is_written_once(tmp_path: Path, scale: str, change: str) -> None:
    """The header of the result says the same as its WCS, so a second operation leaves its cards alone."""
    image = Fits.sample() if scale == "survey" else make(tmp_path / "a.fits", PLACE, SCALES[scale])
    ccd = CHANGES[change](Fits(ccd=image.ccd()), None).ccd()  # in memory: its WCS has the form it had before
    header = _storage.full_header(ccd)
    assert _storage._same_wcs(ccd.wcs, _storage.wcs_from_header(header))
    ccd.wcs.wcs.crpix = np.asarray(ccd.wcs.wcs.crpix) + [1e-6, 0]
    assert not _storage._same_wcs(ccd.wcs, _storage.wcs_from_header(header))


def test_the_same_numbers_at_other_places_are_another_wcs() -> None:
    first, second = (WCS(fits.Header(PLACE | SCALES["cd"] | {name: 2e-5})) for name in ("CD1_2", "CD2_1"))
    assert _storage._same_wcs(first, first) and not _storage._same_wcs(first, second)


@pytest.mark.parametrize("scale", ["skewed cd", "pc"])
def test_sip_terms_stay(tmp_path: Path, scale: str) -> None:
    image = make(tmp_path / "a.fits", PLACE, SCALES[scale], SIP)
    header = fits.getheader(image.crop(3, 2, 20, 15, save_to=tmp_path / "out").path)
    assert header["CTYPE1"] == "RA---TAN-SIP" and header["A_2_0"] == 1e-5 and "CDELT1" not in header
    before = WCS(fits.getheader(tmp_path / "a.fits"))
    np.testing.assert_allclose(WCS(header).all_pix2world(PLACES, 0), before.all_pix2world(PLACES + [3, 2], 0),
                               rtol=0, atol=1e-11)
    np.testing.assert_allclose(as_iraf(header).all_pix2world(PLACES, 0), WCS(header).wcs_pix2world(PLACES, 0),
                               rtol=0, atol=1e-11)


def test_the_polynomial_of_a_survey_plate(tmp_path: Path) -> None:
    """The sample has the plate solution of the Digitized Sky Survey, which astropy puts before CDELT."""
    whole = Fits.sample().ccd().wcs
    cut = Fits.sample().crop(100, 50, 400, 300).save(tmp_path / "cut.fits")
    header = fits.getheader(tmp_path / "cut.fits")
    assert "CQDIS1" in header and header["CD1_1"] and not any(re.match(r"PC\d|CDELT", key) for key in header)
    places = np.array([[0.0, 0.0], [399.0, 299.0], [200.0, 10.0]])
    wanted = whole.all_pix2world(places + [100, 50], 0)
    np.testing.assert_allclose(cut.ccd().wcs.all_pix2world(places, 0), wanted, rtol=0, atol=1e-11)
    away = np.abs(as_iraf(header).all_pix2world(places, 0) - wanted).max() * 3600
    assert away < 10  # arcsec: IRAF does not know the polynomial; before it was off by degrees


def test_a_survey_plate_that_is_solved_anew(tmp_path: Path) -> None:
    """Nothing of the old polynomial stays, which would distort the new solution."""
    cut = Fits.sample().crop(100, 50, 400, 300).save(tmp_path / "cut.fits")
    solution = fits.Header(PLACE | SCALES["cd"])
    header = _storage.full_header(_astrometry._with_wcs(cut.ccd(), solution))
    assert not any(key.startswith(("CQDIS", "DQ")) for key in header)
    np.testing.assert_allclose(WCS(header).all_pix2world(PLACES, 0), WCS(solution).all_pix2world(PLACES, 0),
                               rtol=0, atol=1e-12)


@pytest.mark.parametrize(("scale", "form"), [("skewed cd", "CD1_1"), ("cdelt", "CDELT1"), ("pc", "CDELT1")])
def test_the_polynomial_of_tpv(tmp_path: Path, scale: str, form: str) -> None:
    """It works in the units before CDELT, so with one the header keeps astropy's form, and the positions."""
    third = {"CTYPE3": "WAVE", "CUNIT3": "nm", "CRPIX3": 1.0, "CRVAL3": 500.0, "CDELT3": 2.0}
    image = make(tmp_path / "a.fits", PLACE, SCALES[scale], TPV, third)
    before = image.ccd().wcs.all_pix2world(PLACES + [3, 2], 0)
    cut = image.crop(3, 2, 20, 15, save_to=tmp_path / "out")
    header = fits.getheader(cut.path)
    np.testing.assert_allclose(cut.ccd().wcs.all_pix2world(PLACES, 0), before, rtol=0, atol=1e-11)
    assert form in header and header["CTYPE1"] == "RA---TPV"
    # The step of the third axis has the same form: the two cannot stand next to each other.
    assert (header["CDELT3"] if form == "CDELT1" else header["CD3_3"]) == 2.0
    assert ("CD3_3" in header) != ("CDELT3" in header) and WCS(header).naxis == 3


def test_a_polynomial_with_unknown_terms_stays_as_it_is() -> None:
    cards = Fits.sample().shift(1, 0).ccd().wcs.to_header(relax=True)
    cards["DQ1"] = "TPD.REV.0: 1.0"
    before = dict(cards)
    assert not _storage._polynomial_in_degrees(cards) and dict(cards) == before
