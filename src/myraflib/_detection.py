"""Detection with photutils: background map, source extraction and DAOFIND.

- ``background``: photutils ``Background2D`` with SExtractor's defaults
  (``box_size=64``, ``filter_size=3``, SExtractor's mode estimator).
- ``extract``: SExtractor-style detection (``SourceFinder`` + ``SourceCatalog``)
  with SExtractor's defaults: background-subtracted image filtered with
  SExtractor's 3x3 kernel, threshold 1.5 x background RMS, at least 5
  connected pixels, deblending with 32 levels and contrast 0.005.
- ``daofind``: IRAF ``daofind`` (photutils ``DAOStarFinder``) with IRAF's
  defaults (``fwhmpsf=2.5``, ``threshold=4`` sigma, sharpness 0.2..1,
  roundness -1..1).
- ``clean_sources``: sources not touching the edge, not saturated and not
  split off by deblending (used for plate solving and star tracking).

Pixels are read in their stored type; nothing is changed in place.
"""

from __future__ import annotations

import logging
import warnings
from typing import Any

import numpy as np
import numpy.typing as npt
from astropy.convolution import convolve
from astropy.nddata import CCDData
from astropy.table import QTable
from photutils.background import Background2D
from photutils.detection import DAOStarFinder
from photutils.segmentation import SegmentationImage, SourceCatalog, SourceFinder
from photutils.segmentation.deblend import DeblendWarning
from photutils.utils import NoDetectionsWarning

from myraflib.utils import Fixer

logger = logging.getLogger(__name__)

# SExtractor's default filter (default.conv): a 3x3 pyramid.
SEXTRACTOR_KERNEL = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]], dtype=np.float64) / 16

# photutils SourceCatalog's default columns (what extract() returns).
EXTRACT_COLUMNS = (
    "label", "x_centroid", "y_centroid", "sky_centroid", "bbox_xmin", "bbox_xmax", "bbox_ymin", "bbox_ymax",
    "area", "semimajor_axis", "semiminor_axis", "orientation", "eccentricity", "min_value", "max_value",
    "segment_flux", "segment_flux_err", "kron_flux", "kron_flux_err", "flags",
)

# Columns computed for clean_sources(); a few, so it stays fast.
_CLEAN_COLUMNS = ("label", "x_centroid", "y_centroid", "segment_flux", "max_value",
                  "bbox_xmin", "bbox_xmax", "bbox_ymin", "bbox_ymax")

_float_saturation_logged = False


def _pixels(ccd: CCDData) -> npt.NDArray[np.float64]:
    return np.asarray(ccd.data, dtype=np.float64)


def _mask(ccd: CCDData) -> npt.NDArray[np.bool_] | None:
    return None if ccd.mask is None else np.asarray(ccd.mask, dtype=bool)


def saturation_level(ccd: CCDData, saturation: float | None = None) -> float | None:
    """Return the pixel value at which a pixel counts as saturated, or ``None``.

    ``saturation`` if given; else ``SATURATE`` from the header; else, for
    integer pixels, the type's maximum; else (float pixels) ``None``, logged once.
    """
    global _float_saturation_logged
    if saturation is not None:
        return float(saturation)
    if ccd.meta and "SATURATE" in ccd.meta:
        return float(ccd.meta["SATURATE"])
    dtype = np.asarray(ccd.data).dtype
    if np.issubdtype(dtype, np.integer):
        return float(np.iinfo(dtype).max)
    if not _float_saturation_logged:
        logger.info("float image without SATURATE: no source is flagged as saturated (pass saturation= to set it)")
        _float_saturation_logged = True
    return None


def background(ccd: CCDData, box_size: int = 64, filter_size: int = 3) -> Background2D:
    """Return the 2-D background and its RMS (photutils ``Background2D``, SExtractor defaults)."""
    data = _pixels(ccd)
    box = min(box_size, *data.shape)
    return Background2D(data, box, filter_size=filter_size, mask=_mask(ccd))


def background_level(ccd: CCDData, box_size: int = 64, filter_size: int = 3) -> QTable:
    """Return the median of the background and of its RMS, one row: ``background, rms``."""
    bkg = background(ccd, box_size, filter_size)
    return QTable({"background": [float(bkg.background_median)], "rms": [float(bkg.background_rms_median)]})


def background_map(ccd: CCDData, box_size: int = 64, filter_size: int = 3, rms: bool = False) -> CCDData:
    """Return the background (or its RMS) as an image of the same size, with the header and WCS of ``ccd``."""
    bkg = background(ccd, box_size, filter_size)
    return CCDData(np.asarray(bkg.background_rms if rms else bkg.background, dtype=np.float32), unit=ccd.unit,
                   meta=ccd.meta.copy() if ccd.meta else None, wcs=ccd.wcs.deepcopy() if ccd.wcs is not None else None)


def _segment(
    ccd: CCDData, threshold: float, n_pixels: int, deblend: bool, n_levels: int, contrast: float,
    box_size: int, filter_size: int,
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64], Background2D, SegmentationImage | None]:
    """Return (background-subtracted data, filtered data, background, segmentation or None)."""
    bkg = background(ccd, box_size, filter_size)
    subtracted = _pixels(ccd) - bkg.background
    filtered = convolve(subtracted, SEXTRACTOR_KERNEL, mask=_mask(ccd), normalize_kernel=False,
                        nan_treatment="fill", fill_value=0.0)
    finder = SourceFinder(n_pixels, deblend=deblend, n_levels=n_levels, contrast=contrast)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NoDetectionsWarning)
        warnings.simplefilter("ignore", DeblendWarning)  # informational: photutils fell back to another mode
        segments = finder(filtered, threshold * bkg.background_rms, mask=_mask(ccd))
    return subtracted, filtered, bkg, segments


def _catalog(
    ccd: CCDData, threshold: float, n_pixels: int, deblend: bool, n_levels: int, contrast: float,
    box_size: int, filter_size: int,
) -> tuple[SourceCatalog | None, SegmentationImage | None]:
    subtracted, filtered, bkg, segments = _segment(
        ccd, threshold, n_pixels, deblend, n_levels, contrast, box_size, filter_size)
    if segments is None:
        return None, None
    catalog = SourceCatalog(subtracted, segments, convolved_data=filtered, background=bkg.background,
                            error=bkg.background_rms, mask=_mask(ccd), wcs=ccd.wcs)
    return catalog, segments


def extract(
    ccd: CCDData, threshold: float = 1.5, n_pixels: int = 5, deblend: bool = True, n_levels: int = 32,
    contrast: float = 0.005, box_size: int = 64, filter_size: int = 3,
) -> QTable:
    """Return the sources found in ``ccd`` with photutils ``SourceCatalog``'s default columns.

    ``threshold`` is in units of the background RMS. The table is empty
    (with the same columns) when nothing is found.
    """
    catalog, _ = _catalog(ccd, threshold, n_pixels, deblend, n_levels, contrast, box_size, filter_size)
    if catalog is None:
        return _empty_extract_table()
    return QTable(catalog.to_table())  # photutils gives a kind of its own, for the old names of its columns


def _empty_extract_table() -> QTable:
    return QTable(names=EXTRACT_COLUMNS, meta={"note": "no sources found"})


def clean_sources(
    ccd: CCDData, saturation: float | None = None, threshold: float = 1.5, n_pixels: int = 5,
    n_levels: int = 32, contrast: float = 0.005, box_size: int = 64, filter_size: int = 3,
) -> QTable:
    """Return the clean sources, brightest first: not touching the edge, not saturated, not deblended.

    Columns: ``label, x_centroid, y_centroid, segment_flux, max_value`` and the
    bounding box. Used for plate solving and to build the master star list.
    """
    catalog, segments = _catalog(ccd, threshold, n_pixels, True, n_levels, contrast, box_size, filter_size)
    if catalog is None or segments is None:
        return QTable(names=_CLEAN_COLUMNS)
    table = catalog.to_table(columns=list(_CLEAN_COLUMNS))
    height, width = ccd.shape
    keep = (
        (table["bbox_xmin"] > 0) & (table["bbox_ymin"] > 0)
        & (table["bbox_xmax"] < width - 1) & (table["bbox_ymax"] < height - 1)
    )
    deblended = getattr(segments, "deblended_labels", np.array([], dtype=int))
    keep &= ~np.isin(np.asarray(table["label"]), deblended)
    level = saturation_level(ccd, saturation)
    if level is not None:
        raw = np.asarray(ccd.data)
        peaks = np.array([raw[slc].max() for slc in segments.slices], dtype=np.float64)
        peak_by_label = dict(zip(segments.labels, peaks, strict=True))
        keep &= np.array([peak_by_label[label] < level for label in table["label"]], dtype=bool)
    clean = table[keep]
    clean.sort("segment_flux", reverse=True)
    return clean


def clean_positions(ccd: CCDData) -> npt.NDArray[np.float64]:
    """Return the :func:`clean_sources` of ``ccd`` as ``(x, y)`` rows, brightest first (to match images)."""
    return np.column_stack(Fixer.positions(clean_sources(ccd)))


def daofind(
    ccd: CCDData, fwhm: float = 2.5, threshold: float = 4.0, sigma: float | None = None, ratio: float = 1.0,
    theta: float = 0.0, sigma_radius: float = 1.5, sharpness: tuple[float, float] = (0.2, 1.0),
    roundness: tuple[float, float] = (-1.0, 1.0), exclude_border: bool = False, box_size: int = 64,
    filter_size: int = 3,
) -> QTable:
    """Return the stars found by DAOFIND (photutils ``DAOStarFinder``), with IRAF's defaults.

    ``threshold`` is in units of ``sigma``, the background noise. The local
    background (``Background2D``, as :func:`background`) is subtracted first,
    and when ``sigma`` is not given its median RMS is used: a global standard
    deviation would be dominated by nebulae and gradients.
    """
    bkg = background(ccd, box_size, filter_size)
    data = _pixels(ccd) - bkg.background
    noise = float(bkg.background_rms_median) if sigma is None else float(sigma)
    finder = DAOStarFinder(threshold * noise, fwhm, ratio=ratio, theta=theta, sigma_radius=sigma_radius,
                           sharpness_range=sharpness, roundness_range=roundness, exclude_border=exclude_border)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NoDetectionsWarning)
        found: Any = finder(data, mask=_mask(ccd))
    if found is None:
        return QTable(names=("id", "x_centroid", "y_centroid", "sharpness", "roundness1", "roundness2",
                             "n_pixels", "peak", "flux", "mag", "daofind_mag"), meta={"note": "no stars found"})
    table = QTable(found)
    table.meta.update({"sigma": noise, "background": float(bkg.background_median)})
    return table
