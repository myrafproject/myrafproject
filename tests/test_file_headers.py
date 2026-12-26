"""Reading and editing the header of a file."""

import numpy as np
import pytest
from astropy.io import fits as fts
from astropy.io.fits import Header

from myraflib import Fits

pytestmark = pytest.mark.usefixtures("defaults")


def test_hedit_keeps_the_comment(make):
    image = make(np.eye(3), header=Header([("EXPTIME", 60.0, "[s] exposure"), ("GAIN", 1.5, "e/ADU")]))
    comments = image.hedit(["EXPTIME", "GAIN"], [30.0, 2.0], ["new"]).pure_header().comments
    assert (comments["EXPTIME"], comments["GAIN"]) == ("new", "e/ADU")
    assert image.hedit("EXPTIME", 20.0).pure_header().comments["EXPTIME"] == "new"
    assert image.hedit("EXPTIME", 20.0, "").pure_header().comments["EXPTIME"] == ""


@pytest.fixture(params=[fts.ImageHDU, fts.CompImageHDU])
def in_extension(request, tmp_path):
    """The image is in the second extension, and the primary HDU has only keywords."""
    primary = fts.PrimaryHDU(header=Header({"EXPTIME": 60.0, "OBJECT": "M31", "CTYPE1": "GLON-CAR", "CDELT1": 9.0}))
    table = fts.BinTableHDU.from_columns([fts.Column("a", "J", array=[1, 2])])
    header = Header({"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "FILTER": "V", "OBJECT": "M32"})
    image = request.param(np.arange(600, dtype="i4").reshape(20, 30), header)
    fts.HDUList([primary, table, image]).writeto(tmp_path / "mef.fits")
    return Fits.from_path(str(tmp_path / "mef.fits"))


def test_header_and_pixels_of_the_same_hdu(in_extension):
    header = in_extension.pure_header()
    assert (header["NAXIS2"], header["NAXIS1"]) == in_extension.data().shape == (20, 30)
    assert (header["CTYPE1"], header["FILTER"], header["OBJECT"]) == ("RA---TAN", "V", "M32")
    assert header["EXPTIME"] == 60, "keywords of the primary HDU count for the image"
    assert "CDELT1" not in header, "but its WCS is another one"
    assert in_extension.header()[["NAXIS1", "EXPTIME"]].values.tolist() == [[30, 60]]
    ccd = in_extension.ccd()
    np.testing.assert_array_equal(ccd.data, in_extension.data())
    assert (ccd.header["EXPTIME"], ccd.wcs.wcs.ctype[0]) == (60, "RA---TAN")


def test_hedit_of_an_image_in_an_extension(in_extension):
    in_extension.hedit(["EXPTIME", "FILTER", "NEW", "COPY"], [30.0, "R", 1, "x"])
    in_extension.hedit("COPY", "EXPTIME", value_is_key=True)
    header = in_extension.pure_header()
    assert [header[key] for key in ("EXPTIME", "FILTER", "NEW", "COPY")] == [30, "R", 1, 30]
    assert fts.getheader(in_extension.file)["EXPTIME"] == 30, "changed where it is"

    in_extension.hedit(["OBJECT", "EXPTIME"], delete=True)
    assert not {"OBJECT", "EXPTIME"} & set(in_extension.pure_header())
    assert in_extension.data()[1, 2] == 32


def test_an_operation_on_an_image_in_an_extension(in_extension):
    result = in_extension + 1
    header = fts.getheader(result.file)
    assert (header["NAXIS1"], header["FILTER"], header["EXPTIME"]) == (30, "V", 60)
    assert "XTENSION" not in header


def test_a_table_is_no_image(tmp_path):
    fts.BinTableHDU.from_columns([fts.Column("a", "J", array=[1, 2])]).writeto(tmp_path / "table.fits")
    with pytest.raises(ValueError, match="not an image"):
        Fits.from_path(str(tmp_path / "table.fits")).data()
