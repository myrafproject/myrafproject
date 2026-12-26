"""What the operations do alike with an image: make a new one from it, and take its uncertainty."""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt
from astropy.nddata import CCDData, StdDevUncertainty

from myraflib import _header


def ccd_like(ccd: CCDData, data: npt.NDArray[Any], std: npt.NDArray[Any] | None = None, **changed: Any) -> CCDData:
    """Return a new image of the pixels ``data``, with the unit and copies of the header and the WCS of ``ccd``.

    ``changed`` has what is to be different (``unit``, ``meta``, ``wcs``), and what the new image has besides
    (``mask``, ``uncertainty``): those of ``ccd`` are not taken over, because they belong to its pixels.
    ``std`` is an uncertainty given as standard deviations.
    """
    if "meta" not in changed:
        changed["meta"] = _header.copied(ccd.meta)
    if "wcs" not in changed:
        changed["wcs"] = None if ccd.wcs is None else ccd.wcs.deepcopy()
    if std is not None:
        changed["uncertainty"] = StdDevUncertainty(std)
    return CCDData(data, **{"unit": ccd.unit, **changed})


def std_of(ccd: CCDData) -> npt.NDArray[np.float32] | None:
    """Return the uncertainty of ``ccd`` as standard deviations, or ``None`` when it has none."""
    uncertainty = ccd.uncertainty
    if uncertainty is None:
        return None
    if not isinstance(uncertainty, StdDevUncertainty):
        uncertainty = uncertainty.represent_as(StdDevUncertainty)
    return np.asarray(uncertainty.array, dtype=np.float32)
