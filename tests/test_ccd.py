"""What the operations do alike: a new image like another one, its uncertainty, and numbers from the header."""

from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.nddata import CCDData, InverseVariance, StdDevUncertainty, VarianceUncertainty
from astropy.wcs import WCS

from myraflib import _arith, _calibration, _detection, _geometry, _header, _storage
from myraflib._ccd import ccd_like, std_of
from myraflib.errors import HeaderKeyError
from myraflib.fits import Fits


@pytest.fixture
def ccd() -> CCDData:
    """Return an image with everything: a header, a WCS, a mask and an uncertainty."""
    wcs = WCS(naxis=2)
    wcs.wcs.ctype, wcs.wcs.crval, wcs.wcs.crpix = ("RA---TAN", "DEC--TAN"), (85, -2), (20, 20)
    wcs.wcs.cdelt = -1e-4, 1e-4
    data = np.random.default_rng(1).normal(100, 3, (40, 50)).astype(np.float32)
    header = fits.Header({"OBJECT": "field", "EXPTIME": 30.0})
    return CCDData(data, unit="adu", meta=header, wcs=wcs, mask=data > 105, uncertainty=StdDevUncertainty(data / 10))


def test_ccd_like(ccd: CCDData) -> None:
    data = np.ones((3, 4))
    new = ccd_like(ccd, data)
    assert new.data is data and new.unit == u.adu and new.meta["OBJECT"] == "field"
    assert new.wcs.wcs.crval.tolist() == [85, -2]
    assert new.mask is None and new.uncertainty is None  # they belong to the old pixels
    new = ccd_like(ccd, data, 2 * data, unit="electron", meta=fits.Header({"A": 1}), wcs=None, mask=data > 0)
    assert new.unit == u.electron and list(new.meta) == ["A"] and new.wcs is None and new.mask.all()
    assert isinstance(new.uncertainty, StdDevUncertainty) and new.uncertainty.array[0, 0] == 2
    bare = ccd_like(CCDData(data, unit="adu"), data)
    assert bare.wcs is None and isinstance(bare.meta, fits.Header) and not bare.meta


@pytest.mark.parametrize("operation", [
    lambda ccd: ccd_like(ccd, ccd.data.copy()),
    lambda ccd: _arith.imarith(ccd, 2, "+"),
    lambda ccd: _geometry.crop(ccd, 0, 0, 50, 40),
    lambda ccd: _geometry.shift(ccd, 0, 0),
    lambda ccd: _geometry.shift(ccd, 0.5, 0, match_iraf=True),
    lambda ccd: _geometry.rotate(ccd, 5, match_iraf=True),
    lambda ccd: _detection.background_map(ccd, 16),
    lambda ccd: _calibration.zero_correction(ccd, ccd, "zero.fits"),
    lambda ccd: _calibration.cosmic_clean(ccd),
    lambda ccd: _calibration.combine([ccd, ccd]),
], ids=["ccd_like", "imarith", "crop", "shift", "shift like IRAF", "rotate like IRAF", "background", "zero", "cosmic",
        "combine"])
def test_a_new_image_shares_nothing_with_the_old_one(ccd: CCDData, operation: Callable[[CCDData], CCDData]) -> None:
    new = operation(ccd)
    assert new.meta["OBJECT"] == "field" and new.wcs is not None
    assert not np.shares_memory(new.data, ccd.data)
    new.meta["OBJECT"] = "other"
    new.wcs.wcs.crval = 1, 2
    assert ccd.meta["OBJECT"] == "field" and ccd.wcs.wcs.crval.tolist() == [85, -2]


def test_std_of(ccd: CCDData) -> None:
    for uncertainty in (StdDevUncertainty([[2.0]]), VarianceUncertainty([[4.0]]), InverseVariance([[0.25]])):
        std = std_of(CCDData([[1.0]], unit="adu", uncertainty=uncertainty))
        assert std is not None and std.dtype == np.float32 and std.tolist() == [[2]]
    assert std_of(CCDData([[1.0]], unit="adu")) is None


def test_header_number() -> None:
    header = fits.Header({"EXPTIME": 30, "TEXT": "4.5", "OBJECT": "field"})
    assert _header.number(header, "EXPTIME") == 30 and _header.number(header, "TEXT") == 4.5
    for wrong, key in ((header, "OBJECT"), (header, "NOPE"), (None, "EXPTIME")):
        with pytest.raises(HeaderKeyError, match=f"^\"header keyword '{key}' is missing or not a number"):
            _header.number(wrong, key)
    with pytest.raises(HeaderKeyError, match="itime: header keyword 'NOPE' is missing"):
        _header.number(header, "NOPE", "itime")


@pytest.mark.parametrize("kind", [StdDevUncertainty, VarianceUncertainty, InverseVariance])
def test_hedit_keeps_the_mask_and_the_uncertainty(ccd: CCDData, tmp_path: Path, kind: type) -> None:
    ccd.uncertainty = kind(np.full(ccd.shape, 4, np.float32))
    _storage.save(ccd, tmp_path / "image.fits")
    image = Fits.from_path(tmp_path / "image.fits")
    copy = image.hedit("BUNIT", "electron", save_to=tmp_path / "copy")
    in_memory = Fits(ccd=ccd).hedit("BUNIT", "electron")
    image.hedit("BUNIT", "electron")
    for edited in (image, copy, in_memory):
        new = edited.ccd()
        assert new.unit == u.electron and new.mask.tolist() == ccd.mask.tolist()
        assert type(new.uncertainty) is kind and np.all(new.uncertainty.array == 4)
        assert new.uncertainty.unit == {StdDevUncertainty: u.electron, VarianceUncertainty: u.electron**2,
                                        InverseVariance: u.electron**-2}[kind]
