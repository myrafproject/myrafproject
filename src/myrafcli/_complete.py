"""Tab completion: the fixed choices of options, and completers that look values up.

The choice lists are copies of the library's (``myraflib.utils``,
``_calibration``, ``_photometry``...), so that building the parser imports
no astropy or numpy; a test checks they still match. The completers run only
when the user presses Tab on their option, so they may import ``myraflib``.
"""

from __future__ import annotations

import glob
from typing import Any

OPERATORS = ("+", "-", "*", "/", "**")
INTERPOLANTS = ("nearest", "linear", "poly3", "poly5", "spline3", "sinc", "lsinc", "drizzle")
BOUNDARIES = ("nearest", "constant", "reflect", "wrap")
BIN_METHODS = ("average", "sum")
ALIGN_METHODS = ("stars", "wcs")
COMBINE_KINDS = ("plain", "zero", "dark", "flat")
COMBINE_METHODS = ("average", "median", "sum")
REJECTIONS = ("none", "minmax", "avsigclip", "sigclip")
SCALINGS = ("none", "mode", "median", "mean", "exposure")
CENTER_ALGORITHMS = ("none", "centroid")
SKY_ALGORITHMS = ("mode", "median", "mean", "centroid")
BACKENDS = ("photutils",)
AIRMASS_TYPES = ("effective", "beginning", "middle", "end")
CLEAN_TYPES = ("median", "medmask", "meanmask", "idw")
FS_MODES = ("median", "convolve")
PSF_MODELS = ("gauss", "gaussx", "gaussy", "moffat")
FILE_KINDS = ("single", "multi", "cube", "mp4", "gif", "adv")
SHELLS = ("bash", "zsh", "fish")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def observatories(**_: Any) -> list[str]:
    """Complete observatory names: the user's own, then astropy's sites."""
    from myraflib.config import config

    return config.observatories()


def own_observatories(**_: Any) -> list[str]:
    """Complete the names of the user's own observatories (the ones that can be removed)."""
    from myraflib.config import config

    return config.own_observatories()


def settings_keys(**_: Any) -> list[str]:
    """Complete setting keys (dotted keys and aliases)."""
    from myraflib.config import config

    return config.keys()


def simbad_servers(**_: Any) -> list[str]:
    """Complete the names of the Simbad servers."""
    from myraflib import _astrometry

    return _astrometry.simbad_servers()


def header_keys(parsed_args: Any = None, **_: Any) -> list[str]:
    """Complete header keywords, read from the first file the command line names."""
    patterns = list(getattr(parsed_args, "file", None) or [])
    for pattern in patterns:
        for path in sorted(glob.glob(pattern, recursive=True)):
            try:
                from astropy.io import fits

                keys = fits.getheader(path).keys()
                return list(dict.fromkeys(key for key in keys if key not in ("", "HISTORY", "COMMENT")))
            except Exception:  # not a FITS file: try the next one
                continue
    return []


def sessions(**_: Any) -> list[str]:
    """Complete the names of leftover temporary sessions."""
    from myraflib import temp

    return [str(name) for name in temp.analyze()["session"]]


def attach(action: Any, completer: Any) -> Any:
    """Give an argparse ``action`` an argcomplete ``completer``; return the action."""
    action.completer = completer
    return action
