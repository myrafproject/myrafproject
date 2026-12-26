"""Reading and editing the header of a file."""

import numpy as np
import pytest
from astropy.io.fits import Header

pytestmark = pytest.mark.usefixtures("defaults")


def test_hedit_keeps_the_comment(make):
    image = make(np.eye(3), header=Header([("EXPTIME", 60.0, "[s] exposure"), ("GAIN", 1.5, "e/ADU")]))
    comments = image.hedit(["EXPTIME", "GAIN"], [30.0, 2.0], ["new"]).pure_header().comments
    assert (comments["EXPTIME"], comments["GAIN"]) == ("new", "e/ADU")
    assert image.hedit("EXPTIME", 20.0).pure_header().comments["EXPTIME"] == "new"
    assert image.hedit("EXPTIME", 20.0, "").pure_header().comments["EXPTIME"] == ""
