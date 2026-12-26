"""The package as a user gets it."""

import subprocess
import sys
from importlib import metadata

import myraflib


def test_one_version():
    assert metadata.version("myraf") == myraflib.__version__


def test_import_leaves_the_warnings_alone():
    """The filters count for the whole program of the user."""
    code = "import warnings, astropy.wcs, pandas, ccdproc, photutils.aperture, astroalign, cv2, sep, tqdm; " \
           "from astroquery import simbad, astrometry_net; before = list(warnings.filters); " \
           "import myraflib; new = [each for each in warnings.filters if each not in before]; " \
           "print([each for each in new if each[:3:2] == ('ignore', Warning)])"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
