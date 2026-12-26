"""What the options of the operations can be, and their defaults.

A program that lets its user choose, as the command line and the window do, reads the choices from
here, and so does the library itself when it checks what it was given:

>>> from myraflib import choices
>>> choices.BIN_METHODS
('average', 'sum')

It imports neither numpy nor astropy until :func:`simbad_servers` is called, so it costs no time.
"""

from __future__ import annotations

from typing import Any

# ----- arithmetic ------------------------------------------------------------------

#: The operators between images, or an image and a number; also those of ``myraf arith``.
OPERATORS = ("+", "-", "*", "/", "**")

# ----- geometry --------------------------------------------------------------------

#: How ``shift``, ``rotate`` and ``align`` find a value between pixels (``interpolant``), named as in IRAF.
INTERPOLANTS = ("nearest", "linear", "poly3", "poly5", "spline3", "sinc", "lsinc", "drizzle")
#: Those of :data:`INTERPOLANTS` that do not need ``match_iraf=True``.
FAST_INTERPOLANTS = ("nearest", "linear", "spline3")
#: What ``shift``, ``rotate`` and ``align`` take for the pixels outside the image (``boundary``), named as in IRAF.
BOUNDARIES = ("nearest", "constant", "reflect", "wrap")
#: The methods of ``bin``.
BIN_METHODS = ("average", "sum")
#: The methods of ``align``.
ALIGN_METHODS = ("stars", "wcs")

# ----- calibration -----------------------------------------------------------------

#: How ``combine`` puts the values of a pixel together (``method``).
COMBINE_METHODS = ("average", "median", "sum")
#: How ``combine`` leaves out values (``reject``).
REJECTIONS = ("none", "minmax", "avsigclip", "sigclip")
#: The levels that ``combine`` measures on the pixels, to scale images with them.
STATISTICS = ("mode", "median", "mean")
#: What ``combine`` can scale the images with (``scale``).
SCALINGS = ("none", *STATISTICS, "exposure")

# Every option of combine with IRAF's default (imcombine), then with those of zerocombine, darkcombine and flatcombine;
# checked against IRAF's parameter files in phase 0. The rest reads them from here. Where they must be written out,
# in the signatures and in the settings, which have v3's names and numbers, tests compare them with these.

#: Every option of ``combine`` with its default, which is that of IRAF's ``imcombine``.
COMBINE_OPTIONS: dict[str, Any] = {
    "method": "average", "reject": "none", "scale": "none", "nlow": 1, "nhigh": 1, "nkeep": 1,
    "lsigma": 3.0, "hsigma": 3.0, "blank": 0.0, "exposure": "EXPTIME"}
#: The same for ``combine`` (``plain``), ``zero_combine``, ``dark_combine`` and ``flat_combine``, as in IRAF.
#: Zeros and darks lose the highest value of each pixel, and darks are scaled with the exposure. Flats are
#: scaled with their mode, lose values by ``avsigclip``, and have 1 where no value is left.
COMBINE_PRESETS: dict[str, dict[str, Any]] = {
    "plain": COMBINE_OPTIONS,
    "zero": {**COMBINE_OPTIONS, "reject": "minmax", "nlow": 0, "nhigh": 1},
    "dark": {**COMBINE_OPTIONS, "reject": "minmax", "nlow": 0, "nhigh": 1, "scale": "exposure"},
    "flat": {**COMBINE_OPTIONS, "reject": "avsigclip", "scale": "mode", "blank": 1.0},
}
#: ``flat_combine`` raises the pixels of a flat below this to it (``minreplace``), as IRAF's ``ccdproc``.
MINREPLACE = 1.0
#: How ``cosmic_clean`` fills the pixels it found (``cleantype``).
CLEAN_TYPES = ("median", "medmask", "meanmask", "idw")
#: How ``cosmic_clean`` makes its image of the stars (``fsmode``).
FS_MODES = ("median", "convolve")
#: The star shapes that ``cosmic_clean`` knows (``psfmodel``).
PSF_MODELS = ("gauss", "gaussx", "gaussy", "moffat")

# ----- photometry, astrometry and times ----------------------------------------------

#: How ``photometry`` finds the centre of a star (``calgorithm``).
CENTER_ALGORITHMS = ("none", "centroid")
#: How ``photometry`` finds the sky around a star (``salgorithm``).
SKY_ALGORITHMS = ("mode", "median", "mean", "centroid")
#: What ``photometry`` measures with.
BACKENDS = ("photutils",)
#: ``solve_field`` sends the positions of the stars, but the image when it finds fewer of them than this.
MIN_SOURCES = 10
#: Which airmass of an exposure ``timing`` gives (``airmass``).
AIRMASS_TYPES = ("effective", "beginning", "middle", "end")
#: The header keywords that ``shift_time`` (``time``) and ``set_timing`` write.
TIMING_KEYS = {"time": "MY-DATE", "jd": "MY-JD", "hjd": "MY-HJD", "bjd": "MY-BJD", "airmass": "MY-ARMSS"}
#: Those that ``set_timing`` writes with ``iraf_keys=True``: of IRAF's ``setjd`` and ``setairmass``, which have no BJD.
IRAF_TIMING_KEYS = {"jd": "JD", "hjd": "HJD", "bjd": "MY-BJD", "airmass": "AIRMASS"}


def simbad_servers() -> list[str]:
    """Return the names of the Simbad servers that ``map_to_sky`` can ask.

    It is astroquery's list, which starts with CDS's own.
    """
    from astroquery.simbad import conf

    return list(conf.servers_list)


# ----- files -----------------------------------------------------------------------

#: The endings of FITS files.
FITS_ENDINGS = (".fits", ".fit", ".fts")
#: The endings of packed files, after one of :data:`FITS_ENDINGS` or alone.
PACKED_ENDINGS = (".gz", ".bz2", ".fz")
#: The kinds of files that ``save`` can write (``save_as``), with the usual ending of each.
FILE_KINDS = {"single": ".fits", "multi": ".fits", "cube": ".fits", "mp4": ".mp4", "gif": ".gif", "adv": ".adv"}
#: Those of :data:`FILE_KINDS` that are FITS files.
FITS_KINDS = ("single", "multi", "cube")
#: Those of :data:`FILE_KINDS` that are videos, with grey levels (``limits``) and a speed (``fps``).
MOVIE_KINDS = ("mp4", "gif")
