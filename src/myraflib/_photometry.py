"""Aperture photometry following IRAF ``phot`` (apphot), with photutils apertures.

Per star: centring (``calgorithm``), sky from an annulus (``salgorithm`` with
3-sigma clipping, up to 10 iterations), flux in each aperture (exact
partial-pixel weights) minus area x sky, and IRAF's error formula::

    error = sqrt(flux / epadu + area * sigma**2 + area**2 * sigma**2 / nsky)
    mag   = zmag - 2.5 log10(flux) + 2.5 log10(itime)
    merr  = 1.0857 * error / flux

``readnoise`` is not in it: as in IRAF ``phot`` for stars (``emission=yes``,
``apcopmags``), it is only recorded in ``table.meta`` and does not change
``flux_error`` or ``mag_err``. IRAF uses it only for absorption features
(``emission=no``), which MYRaf does not measure.

Problems are reported with IRAF's ``cier``/``sier``/``pier`` codes (see
:data:`CENTER_CODES`, :data:`SKY_CODES`, :data:`PHOT_CODES`; the numbers and
names are those of IRAF 2.18.1's source). ``flag`` holds MYRaf's own tracking
states. The result is a ``QTable`` with fixed columns, one row per star and
aperture.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.io import fits
from astropy.nddata import CCDData
from astropy.stats import sigma_clip
from astropy.table import MaskedColumn, QTable
from astropy.time import Time
from astropy.wcs import WCS
from photutils.aperture import CircularAnnulus, CircularAperture
from scipy.ndimage import maximum_filter, uniform_filter

from myraflib import _sky, _timing
from myraflib._version import __version__
from myraflib.errors import CoordinateError, HeaderKeyError
from myraflib.utils import Checker, Fixer

logger = logging.getLogger(__name__)

METHOD = "photutils"
CENTER_ALGORITHMS = ("none", "centroid")
SKY_ALGORITHMS = ("mode", "median", "mean", "centroid")

# IRAF centerpars / fitskypars values used here.
MAX_SHIFT = 1.0
CENTER_MAX_ITER = 10
SKY_SIGMA = 3.0
SKY_MAX_ITER = 10
SKY_HISTOGRAM_HALF_WIDTH = 3.0  # khist, in sigma
SKY_BIN_SIZE = 0.1  # binsize, in sigma

# The error codes of IRAF's apphot that MYRaf gives, with the names that IRAF writes to its files.
CENTER_CODES = {0: "NoError", 101: "OffImage", 102: "EdgeImage", 103: "LowSnr", 107: "BigShift"}
SKY_CODES = {0: "NoError", 201: "OffImage", 202: "EdgeImage", 205: "TooFewPts"}
PHOT_CODES = {0: "NoError", 301: "OffImage", 302: "EdgeImage", 303: "NoSky", 304: "NoFlux", 305: "BadPixels"}

FLAG_OFF_IMAGE = "off image"
FLAG_NOT_MATCHED = "frame not matched"
FLAG_LOW_SNR = "low SNR"
FLAG_CENTERING_FAILED = "centering failed"

COLUMNS = (
    "order", "file", "datetime", "method", "id", "x", "y", "x_centroid", "y_centroid", "ra", "dec", "aperture",
    "flux", "flux_error", "sky", "sky_std", "nsky", "area", "cier", "sier", "pier", "flag", "snr",
    "fwhm_gauss", "fwhm_moment", "fwhm_radial", "mag", "mag_err",
)

FloatArray = npt.NDArray[np.float64]


# ----- small pieces ----------------------------------------------------------------


def header_number(header: fits.Header | None, value: float | str, name: str) -> float:
    """Return ``value``, or the number in header keyword ``value`` when it is a string."""
    if not isinstance(value, str):
        return float(value)
    try:
        return float(header[value])  # type: ignore[index]
    except (KeyError, TypeError, ValueError) as exc:
        raise HeaderKeyError(f"{name}: header keyword {value!r} is missing or not a number") from exc


def _box(shape: tuple[int, ...], x: float, y: float, half: int) -> tuple[slice, slice, bool]:
    """Return the slices of a box of half-width ``half`` around ``(x, y)`` and whether it was cut by the edge."""
    height, width = shape
    cx, cy = int(np.floor(x + 0.5)), int(np.floor(y + 0.5))
    x0, x1, y0, y1 = cx - half, cx + half + 1, cy - half, cy + half + 1
    clipped = x0 < 0 or y0 < 0 or x1 > width or y1 > height
    return slice(max(y0, 0), min(y1, height)), slice(max(x0, 0), min(x1, width)), clipped


def _inside(shape: tuple[int, ...], x: float, y: float) -> bool:
    height, width = shape
    return -0.5 <= x < width - 0.5 and -0.5 <= y < height - 0.5


def _marginal_centre(values: FloatArray, start: int) -> float | None:
    """IRAF ``centroid``: mean of positions weighted by the marginal above its mean."""
    weights = values - values.mean()
    weights[weights < 0] = 0
    if weights.sum() <= 0:
        return None
    return float(start + np.sum(np.arange(len(values)) * weights) / weights.sum())


def centre(data: FloatArray, mask: npt.NDArray[np.bool_] | None, x: float, y: float, algorithm: str,
           cbox: float) -> tuple[float, float, int]:
    """Return the centred position and IRAF's ``cier`` code."""
    if not _inside(data.shape, x, y):
        return x, y, 101
    if algorithm == "none":
        return x, y, 0
    half = max(1, int(cbox / 2))
    cx, cy, code = x, y, 0
    for _ in range(CENTER_MAX_ITER):
        rows, cols, clipped = _box(data.shape, cx, cy, half)
        if clipped:
            code = 102
        cutout = data[rows, cols].copy()
        if mask is not None:
            cutout[mask[rows, cols]] = np.nan
        if np.isnan(cutout).all():
            return x, y, 103
        fill = np.nanmean(cutout)
        cutout = np.where(np.isnan(cutout), fill, cutout)
        new_x = _marginal_centre(cutout.sum(axis=0), cols.start)
        new_y = _marginal_centre(cutout.sum(axis=1), rows.start)
        if new_x is None or new_y is None:
            return x, y, 103
        moved = abs(new_x - cx) + abs(new_y - cy)
        cx, cy = new_x, new_y
        if moved < 1e-3:
            break
    if abs(cx - x) > MAX_SHIFT or abs(cy - y) > MAX_SHIFT:  # one by one, as IRAF
        return x, y, 107
    return cx, cy, code


def nearest_star(data: npt.NDArray[Any], x: float, y: float, reach: float, threshold: float = 4.0,
                 cbox: float = 7.0) -> tuple[float, float] | None:
    """Return the centre of the star nearest to ``(x, y)`` (0-based), or ``None`` without one within ``reach`` pixels.

    A star is a peak of the image, smoothed over 3 x 3 pixels, that stands
    ``threshold`` robust standard deviations above its surroundings. Its
    centre is found as ``photometry`` does with ``calgorithm="centroid"``.
    """
    if not _inside(data.shape, x, y):
        return None
    rows, cols, _ = _box(data.shape, x, y, int(max(2 * reach, 10)))
    cutout = np.asarray(data[rows, cols], dtype=np.float64)
    good = np.isfinite(cutout)
    if not good.any():
        return None
    smooth = uniform_filter(np.where(good, cutout, np.median(cutout[good])), 3, mode="nearest")
    level = np.median(smooth)
    noise = 1.4826 * np.median(np.abs(smooth - level))
    row, col = np.mgrid[rows, cols]
    distance = np.hypot(col - x, row - y)
    peaks = (distance <= reach) & (smooth == maximum_filter(smooth, 7, mode="nearest")) & (
        smooth - level > threshold * noise)
    if not peaks.any():
        return None
    best = np.unravel_index(np.argmin(np.where(peaks, distance, np.inf)), distance.shape)
    cx, cy, code = centre(np.where(good, cutout, np.nan), None, float(best[1]), float(best[0]), "centroid", cbox)
    return (cx + cols.start, cy + rows.start) if code in (0, 102) else None  # 102: cut by the image's edge


@dataclass
class Sky:
    value: float
    std: float
    count: int
    code: int


def _histogram_centroid(values: FloatArray, std: float) -> float:
    """IRAF's ``centroid`` sky (``apcentroid.x``): the centre of the histogram's bins above their mean.

    The histogram reaches ``khist`` sigma to both sides of the median, or to the
    nearer end of the values. Each bin counts by its height above the mean.
    """
    middle = (len(values) - 1) // 2  # of an even number IRAF takes the lower one of the two
    median = float(np.partition(values, middle)[middle])
    cut = min(median - values.min(), values.max() - median, SKY_HISTOGRAM_HALF_WIDTH * std)
    if cut <= 0:
        return median
    bins = 2 * round(SKY_HISTOGRAM_HALF_WIDTH / SKY_BIN_SIZE) + 1
    low, step = median - cut, 2 * cut / (bins - 1)
    inside = values[np.abs(values - median) <= cut]
    counts = np.bincount(np.minimum(((inside - low) / step).astype(int), bins - 1), minlength=bins)
    weights = np.clip(counts - counts.mean(), 0, None)
    if weights.sum() == 0:
        return median
    level = low + np.sum((np.arange(bins) + 0.5) * weights) / weights.sum() * step
    return float(np.clip(level, values.min(), values.max()))


def fit_sky(data: FloatArray, mask: npt.NDArray[np.bool_] | None, x: float, y: float, inner: float,
            width: float, algorithm: str) -> Sky:
    """Return the sky in the annulus ``inner .. inner + width`` around ``(x, y)`` (pixel centres)."""
    annulus = CircularAnnulus((x, y), inner, inner + width).to_mask(method="center")
    full = annulus.data > 0
    cut = annulus.cutout(data, fill_value=np.nan)
    if cut is None:
        return Sky(np.nan, np.nan, 0, 201)
    inside = full & ~np.isnan(cut)
    code = 202 if inside.sum() < full.sum() else 0
    if mask is not None:
        mask_cut = annulus.cutout(mask.astype(np.float64), fill_value=1.0)
        inside &= mask_cut == 0
    values = cut[inside]
    if values.size == 0:
        return Sky(np.nan, np.nan, 0, 201)
    clipped = sigma_clip(values, sigma=SKY_SIGMA, maxiters=SKY_MAX_ITER, cenfunc="median", stdfunc="std")
    kept = np.asarray(clipped.compressed(), dtype=np.float64)
    if kept.size < 2:
        return Sky(np.nan, np.nan, int(kept.size), 205)
    mean, median, std = float(kept.mean()), float(np.median(kept)), float(kept.std())
    if algorithm == "mean":
        value = mean
    elif algorithm == "median":
        value = median
    elif algorithm == "centroid":
        value = _histogram_centroid(kept, std)
    else:  # IRAF mode
        value = mean if mean < median else 3 * median - 2 * mean
    return Sky(value, std, int(kept.size), code)


@dataclass
class ApertureSum:
    total: float
    area: float
    code: int


def aperture_sum(data: FloatArray, mask: npt.NDArray[np.bool_] | None, x: float, y: float,
                 radius: float) -> ApertureSum:
    """Return the pixel sum and area of a circular aperture (exact partial-pixel weights).

    An aperture that reaches over the edge of the image is not measured, as in
    IRAF: the part inside would make the star fainter than it is. Masked and
    NaN pixels are left out of the sum and the area.
    """
    weights = CircularAperture((x, y), radius).to_mask(method="exact")
    cut = weights.cutout(data, fill_value=np.nan)
    if cut is None:
        return ApertureSum(np.nan, 0.0, 301)
    bad = np.isnan(cut)
    if mask is not None:
        bad |= weights.cutout(mask) > 0
    usable = ~bad & (weights.data > 0)
    if not usable.any():
        return ApertureSum(np.nan, 0.0, 301)
    height, width = data.shape
    if min(x, y) - radius < -0.5 or x + radius > width - 0.5 or y + radius > height - 0.5:
        return ApertureSum(np.nan, 0.0, 302)
    code = 305 if np.any(bad & (weights.data > 0)) else 0
    return ApertureSum(float(np.sum(weights.data[usable] * cut[usable])), float(np.sum(weights.data[usable])), code)


# ----- FWHM -----------------------------------------------------------------------


def fwhm_moment(data: FloatArray, x: float, y: float, sky: float, radius: float) -> float:
    """Return the FWHM from second moments of the sky-subtracted light within ``radius``."""
    weights = CircularAperture((x, y), radius).to_mask(method="center")
    cut = weights.cutout(data, fill_value=np.nan)
    if cut is None or not np.isfinite(sky):
        return np.nan
    light = np.where((weights.data > 0) & np.isfinite(cut), cut - sky, 0.0)
    light[light < 0] = 0
    total = light.sum()
    if total <= 0:
        return np.nan
    rows, cols = np.indices(light.shape)
    bbox = weights.bbox
    dx, dy = cols + bbox.ixmin - x, rows + bbox.iymin - y
    variance = float(np.sum(light * (dx**2 + dy**2)) / total / 2)
    return float(2 * np.sqrt(2 * np.log(2) * variance)) if variance > 0 else np.nan


def fwhm_radial(data: FloatArray, x: float, y: float, sky: float, radius: float) -> float:
    """Return twice the radius where the radial profile falls to half its centre value (like ``imexam``)."""
    weights = CircularAperture((x, y), radius).to_mask(method="center")
    cut = weights.cutout(data, fill_value=np.nan)
    if cut is None or not np.isfinite(sky):
        return np.nan
    rows, cols = np.indices(cut.shape)
    bbox = weights.bbox
    distance = np.hypot(cols + bbox.ixmin - x, rows + bbox.iymin - y).ravel()
    light = (cut - sky).ravel()
    good = np.isfinite(light) & (distance <= radius)
    distance, light = distance[good], light[good]
    if light.size < 3:
        return np.nan
    edges = np.arange(0, radius + 0.5, 0.5)
    which = np.digitize(distance, edges) - 1
    profile = np.array([light[which == k].mean() if np.any(which == k) else np.nan for k in range(len(edges) - 1)])
    radii = (edges[:-1] + edges[1:]) / 2
    valid = np.isfinite(profile)
    profile, radii = profile[valid], radii[valid]
    if profile.size < 2 or profile[0] <= 0:
        return np.nan
    half = profile[0] / 2
    below = np.nonzero(profile <= half)[0]
    if below.size == 0:
        return np.nan
    k = int(below[0])
    r0, r1, p0, p1 = radii[k - 1], radii[k], profile[k - 1], profile[k]
    return float(2 * (r0 + (p0 - half) * (r1 - r0) / (p0 - p1)))


def fwhm_gaussian(data: FloatArray, x: float, y: float, sky: float, size: int) -> float:
    """Return the FWHM of a 2-D Gaussian fitted around ``(x, y)`` (photutils ``fit_fwhm``); slow."""
    from photutils.psf import fit_fwhm

    shape = size if size % 2 else size + 1
    half = shape // 2
    rows, cols, _ = _box(data.shape, x, y, half)
    if not _inside(data.shape, x, y) or not np.nanmax(data[rows, cols] - sky) > 0:
        return np.nan
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            value = fit_fwhm(data - sky, xypos=[(x, y)], fit_shape=shape)
    except (ValueError, RuntimeError):
        return np.nan
    result = float(np.atleast_1d(value)[0])
    return result if np.isfinite(result) and result > 0 else np.nan


# ----- photometry ---------------------------------------------------------------------


@dataclass
class Settings:
    apertures: list[float]
    annulus: float
    dannulus: float
    zmag: float
    itime: float | str
    epadu: float | str
    readnoise: float
    calgorithm: str
    cbox: float
    salgorithm: str
    headers: list[str]
    fwhm_gauss: bool

    def meta(self) -> dict[str, Any]:
        return {"myraf_version": __version__, "method": METHOD, **self.__dict__}


def photometry(
    ccd: CCDData,
    xs: npt.ArrayLike,
    ys: npt.ArrayLike,
    apertures: float | Sequence[float] = 3.0,
    annulus: float = 10.0,
    dannulus: float = 10.0,
    zmag: float = 25.0,
    itime: float | str = 1.0,
    epadu: float | str = 1.0,
    readnoise: float = 0.0,
    calgorithm: str = "none",
    cbox: float = 5.0,
    salgorithm: str = "mode",
    headers: Sequence[str] | None = None,
    fwhm_gauss: bool = False,
    file: str = "",
    order: int = 1,
    ids: Sequence[int | None] | None = None,
    flags: Sequence[str] | None = None,
) -> QTable:
    """Return IRAF ``phot``-style photometry of the stars at ``(xs, ys)`` (0-based pixels).

    ``ids`` (default 1, 2, ...; ``None`` leaves an id empty) and ``flags`` come
    from tracking. ``itime`` and ``epadu`` accept a number or a header keyword.
    ``readnoise`` is recorded in ``table.meta`` only; it does not change the
    errors (as in IRAF ``phot`` for stars).
    """
    Checker.choice("calgorithm", calgorithm, CENTER_ALGORITHMS)
    Checker.choice("salgorithm", salgorithm, SKY_ALGORITHMS)
    x_list = np.atleast_1d(np.asarray(xs, dtype=np.float64))
    y_list = np.atleast_1d(np.asarray(ys, dtype=np.float64))
    Checker.shape(x_list.shape, y_list.shape, "ys")
    radii = [float(r) for r in Fixer.to_list(apertures)]
    for name, number in (*(("apertures", radius) for radius in radii),
                         ("annulus", annulus), ("dannulus", dannulus), ("cbox", cbox)):
        Checker.positive(number, name)
    for name, number in (("zmag", zmag), ("readnoise", readnoise)):
        Checker.finite(number, name)
    settings = Settings(radii, annulus, dannulus, zmag, itime, epadu, readnoise, calgorithm, cbox, salgorithm,
                        list(headers or []), fwhm_gauss)
    header = fits.Header(ccd.meta) if ccd.meta else fits.Header()
    exposure = header_number(header, itime, "itime")
    gain = header_number(header, epadu, "epadu")
    for name, given, number in (("itime", itime, exposure), ("epadu", epadu, gain)):
        Checker.positive(number, f"{name} ({given})" if isinstance(given, str) else name)
    star_ids = list(ids) if ids is not None else list(range(1, len(x_list) + 1))
    star_flags = list(flags) if flags is not None else [""] * len(x_list)
    Checker.shape((len(x_list),), (len(star_ids),), "ids")
    Checker.shape((len(x_list),), (len(star_flags),), "flags")

    data = np.asarray(ccd.data, dtype=np.float64)
    mask = None if ccd.mask is None else np.asarray(ccd.mask, dtype=bool)
    moment = _timing.mid_time(header, exposure)
    rows: list[dict[str, Any]] = []
    for index, (x, y) in enumerate(zip(x_list, y_list, strict=True)):
        cx, cy, cier = centre(data, mask, x, y, calgorithm, cbox)
        flag = star_flags[index]
        if cier == 101 and not flag:
            flag = FLAG_OFF_IMAGE
        elif cier in (103, 107) and not flag and calgorithm != "none":
            flag = FLAG_CENTERING_FAILED
        sky = fit_sky(data, mask, cx, cy, annulus, dannulus, salgorithm)
        largest = max(radii)
        moment_fwhm = fwhm_moment(data, cx, cy, sky.value, largest)
        radial_fwhm = fwhm_radial(data, cx, cy, sky.value, max(largest, annulus))
        gauss_fwhm = fwhm_gaussian(data, cx, cy, sky.value, 2 * int(np.ceil(largest)) + 1) if fwhm_gauss else None
        for radius in radii:
            total = aperture_sum(data, mask, cx, cy, radius)
            row = _measure(total, sky, radius, zmag, exposure, gain)
            if row["pier"] == 0 and np.isfinite(row["snr"]) and row["snr"] < 3 and not flag:
                row["flag"] = FLAG_LOW_SNR
            else:
                row["flag"] = flag
            row.update({
                "order": order, "file": file, "id": star_ids[index], "x": x, "y": y,
                "x_centroid": cx, "y_centroid": cy, "cier": cier, "sier": sky.code,
                "fwhm_moment": moment_fwhm, "fwhm_radial": radial_fwhm, "fwhm_gauss": gauss_fwhm,
            })
            rows.append(row)
    return _table(rows, ccd, header, moment, settings)


def _measure(total: ApertureSum, sky: Sky, radius: float, zmag: float, exposure: float, gain: float) -> dict[str, Any]:
    """Return flux, error, magnitude and ``pier`` for one aperture (IRAF's formulas).

    With a bad pixel in the aperture (305) there is no magnitude, as in IRAF:
    the flux is that of the other pixels.
    """
    pier = total.code
    if pier != 301 and not np.isfinite(sky.value):
        pier = 303
    flux = total.total - total.area * sky.value
    error = np.nan
    if np.isfinite(flux):
        error = float(np.sqrt(max(flux, 0.0) / gain + total.area * sky.std**2
                              + total.area**2 * sky.std**2 / max(sky.count, 1)))
    mag = mag_err = np.nan
    if np.isfinite(flux) and flux > 0 and pier != 305:
        mag = zmag - 2.5 * np.log10(flux) + 2.5 * np.log10(exposure)
        mag_err = 1.0857 * error / flux
    elif np.isfinite(flux) and pier == 0:
        pier = 304
    snr = flux / error if np.isfinite(flux) and error and np.isfinite(error) else np.nan
    return {
        "aperture": radius, "flux": flux, "flux_error": error, "sky": sky.value, "sky_std": sky.std,
        "nsky": sky.count, "area": total.area, "pier": pier, "snr": snr, "mag": mag, "mag_err": mag_err,
    }


def _table(rows: list[dict[str, Any]], ccd: CCDData, header: fits.Header, moment: Time | None,
           settings: Settings) -> QTable:
    """Build the result table with fixed columns, units and metadata."""
    count = len(rows)
    unit = ccd.unit
    column = {name: [row[name] for row in rows] for name in rows[0]} if rows else {}

    def floats(name: str) -> FloatArray:
        return np.asarray(column.get(name, []), dtype=np.float64)

    table = QTable(meta=settings.meta())
    table["order"] = np.asarray(column.get("order", []), dtype=np.int64)
    table["file"] = np.asarray(column.get("file", []), dtype=str)
    if moment is None:
        table["datetime"] = Time(np.ma.masked_array(np.zeros(count), mask=np.ones(count, bool)), format="jd")
    else:
        table["datetime"] = Time(np.full(count, moment.jd), format="jd", scale=moment.scale)
    table["method"] = np.full(count, METHOD)
    ids = column.get("id", [])
    table["id"] = MaskedColumn([0 if value is None else value for value in ids], dtype=np.int64,
                               mask=[value is None for value in ids])
    for name in ("x", "y", "x_centroid", "y_centroid"):
        table[name] = floats(name) * u.pix
    ra, dec = _sky_positions(ccd.wcs, floats("x_centroid"), floats("y_centroid"))
    table["ra"], table["dec"] = ra, dec
    table["aperture"] = floats("aperture") * u.pix
    table["flux"] = floats("flux") * unit
    table["flux_error"] = floats("flux_error") * unit
    table["sky"] = floats("sky") * unit
    table["sky_std"] = floats("sky_std") * unit
    table["nsky"] = np.asarray(column.get("nsky", []), dtype=np.int64)
    table["area"] = floats("area") * u.pix**2
    for name in ("cier", "sier", "pier"):
        table[name] = np.asarray(column.get(name, []), dtype=np.int64)
    table["flag"] = np.asarray(column.get("flag", []), dtype=str)
    table["snr"] = floats("snr")
    gauss = column.get("fwhm_gauss", [])
    table["fwhm_gauss"] = MaskedColumn([np.nan if g is None else g for g in gauss], dtype=np.float64,
                                       mask=[g is None for g in gauss], unit=u.pix)
    table["fwhm_moment"] = floats("fwhm_moment") * u.pix
    table["fwhm_radial"] = floats("fwhm_radial") * u.pix
    table["mag"] = floats("mag") * u.mag
    table["mag_err"] = floats("mag_err") * u.mag
    for key in settings.headers:
        value = header.get(key)
        table[f"{key}_hea"] = MaskedColumn([value if value is not None else ""] * count,
                                           mask=[value is None] * count)
    return table


def _sky_positions(wcs: WCS | None, xs: FloatArray, ys: FloatArray) -> tuple[MaskedColumn, MaskedColumn]:
    """Return RA and Dec (ICRS), empty where there are none: no WCS, a solar image, or no sky at a place."""
    ra = dec = np.full(len(xs), np.nan)
    if wcs is not None and len(xs):
        try:
            sky = _sky.to_sky(wcs, xs, ys)
            ra, dec = sky.ra.deg, sky.dec.deg
        except CoordinateError as exc:
            logger.info("the table has no RA and Dec: %s", exc)
    empty = ~(np.isfinite(ra) & np.isfinite(dec))
    return (MaskedColumn(np.where(empty, 0.0, ra), mask=empty, unit=u.deg),
            MaskedColumn(np.where(empty, 0.0, dec), mask=empty, unit=u.deg))


# ----- tracking ---------------------------------------------------------------------


@dataclass
class Prediction:
    """Where the reference stars are on one frame, and how that was found.

    ``how`` is ``"match"`` (star-pattern match), ``"wcs"`` (placed by RA/Dec;
    ids are kept only where centring finds the star) or ``"none"`` (frame not
    matched: positions as given, ids empty, rows flagged).
    """

    xs: FloatArray
    ys: FloatArray
    how: str
    flags: list[str]


def predict_positions(
    reference_xy: npt.ArrayLike,
    reference_sources: npt.ArrayLike,
    frame_sources: npt.ArrayLike,
    shape: tuple[int, ...],
    reference_wcs: WCS | None = None,
    frame_wcs: WCS | None = None,
) -> Prediction:
    """Return the positions of the reference stars on a frame, with the fallback chain.

    1. Star-pattern match of ``reference_sources`` with ``frame_sources``
       (both brightest first), carrying ``reference_xy`` through the transform.
    2. If that fails and both frames have a WCS: through RA/Dec.
    3. Otherwise: the given positions, flagged "frame not matched".

    Stars that land off the frame are flagged "off image".
    """
    from myraflib import _matching
    from myraflib.errors import MatchError

    points = np.atleast_2d(np.asarray(reference_xy, dtype=np.float64))
    try:
        found, _ = _matching.find_transform(reference_sources, frame_sources, kind="similarity")
        matrix, offset = _matching.affine_parts(found)
        moved = points @ matrix.T + offset
        xs, ys, how = moved[:, 0], moved[:, 1], "match"
    except MatchError as exc:
        if reference_wcs is not None and frame_wcs is not None:
            xs, ys = _sky.carry(reference_wcs, frame_wcs, points[:, 0], points[:, 1])
            how = "wcs"
            logger.info("star match failed (%s); stars placed by WCS", exc)
        else:
            xs, ys, how = points[:, 0].copy(), points[:, 1].copy(), "none"
            logger.info("star match failed (%s) and no WCS; frame not matched", exc)
    flags = [FLAG_NOT_MATCHED if how == "none" else "" for _ in range(len(xs))]
    for index, (x, y) in enumerate(zip(xs, ys, strict=True)):
        if not _inside(shape, x, y):
            flags[index] = FLAG_OFF_IMAGE
    return Prediction(np.asarray(xs), np.asarray(ys), how, flags)


def source_positions(ccd: CCDData) -> FloatArray:
    """Return the clean sources of ``ccd`` as ``(x, y)`` rows; none when the image is too small to look for them."""
    from myraflib import _detection

    try:
        return _detection.clean_positions(ccd)
    except ValueError as exc:  # e.g. an image smaller than the background box
        logger.info("no sources for matching: %s", exc)
        return np.empty((0, 2))


def track_frame(
    ccd: CCDData,
    reference_xy: npt.ArrayLike,
    reference_sources: npt.ArrayLike,
    reference_wcs: WCS | None,
    file: str = "",
    **options: Any,
) -> tuple[QTable | None, str]:
    """Return the photometry of the tracked stars on one frame, and how they were placed.

    The fallback chain: star match, else WCS (a star keeps its ``id`` only if
    centring finds it; if centring finds none, the WCS is taken as wrong),
    else an unmatched measurement at the reference positions (``id`` empty,
    flagged "frame not matched"). ``how`` is ``"match"``, ``"wcs"``, ``"none"``,
    or ``"skipped"`` (with no table) when centring fails for every star or
    every star is off the image. ``options`` go to :func:`photometry`.
    """
    points = np.atleast_2d(np.asarray(reference_xy, dtype=np.float64))
    count = len(points)
    prediction = predict_positions(points, reference_sources, source_positions(ccd), ccd.shape, reference_wcs,
                                   ccd.wcs)
    how = prediction.how
    ids: list[int | None] = list(range(1, count + 1)) if how != "none" else [None] * count
    table = photometry(ccd, prediction.xs, prediction.ys, file=file, ids=ids, flags=prediction.flags, **options)
    found = _found(table, count)
    if how == "wcs" and not found.any():
        logger.info("%s: centring found no star at the WCS positions; frame not matched", file or "frame")
        how = "none"
        flags = [FLAG_OFF_IMAGE if not _inside(ccd.shape, x, y) else FLAG_NOT_MATCHED for x, y in points]
        table = photometry(ccd, points[:, 0], points[:, 1], file=file, ids=[None] * count, flags=flags, **options)
        found = _found(table, count)
    elif how == "wcs":
        rows = np.repeat(~found, len(table) // count)
        table["id"].mask = np.asarray(table["id"].mask) | rows
    if not found.any():
        logger.info("%s skipped: no star could be measured (all off the image or not centred)", file or "frame")
        return None, "skipped"
    return table, how


def _found(table: QTable, count: int) -> npt.NDArray[np.bool_]:
    """Return, per star, whether centring found it on the image (``cier`` 0 or 102, an edge box)."""
    codes = np.asarray(table["cier"]).reshape(count, -1)[:, 0]
    return np.isin(codes, (0, 102))
