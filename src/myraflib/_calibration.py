"""Calibration: zero, dark and flat correction, cosmic-ray cleaning and combining.

Corrections follow IRAF ``ccdproc``: each writes IRAF's keyword (``ZEROCOR``,
``DARKCOR``, ``FLATCOR``) and refuses to run twice unless ``force=True``, so
images calibrated by IRAF are recognised too. Darks are scaled by exposure:
``DARKTIME`` when both images have it, else ``EXPTIME``. Flats are divided by
their mean first. Results are float32 with the science image's header and WCS.

Combining follows IRAF ``imcombine`` and its ``zerocombine``/``darkcombine``/
``flatcombine`` presets. Flats are combined after their dead pixels were raised to
a lowest value, IRAF's ``minreplace``, so that nothing is divided by 0.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from numbers import Real
from pathlib import Path
from typing import Any

import ccdproc
import numpy as np
from astropy import units as u
from astropy.io import fits
from astropy.nddata import CCDData, InverseVariance, NDUncertainty, VarianceUncertainty

from myraflib import _header, _imcombine, _storage
from myraflib.errors import HeaderKeyError
from myraflib.utils import Checker

logger = logging.getLogger(__name__)

ZERO_KEY, DARK_KEY, FLAT_KEY = "ZEROCOR", "DARKCOR", "FLATCOR"
EXPOSURE_KEYS = ("DARKTIME", "EXPTIME")

Outline = tuple[Mapping[str, Any], tuple[int, ...], u.UnitBase]  # an image's header, shape and unit

COMBINE_METHODS = ("average", "median", "sum")
REJECTIONS = ("none", "minmax", "avsigclip", "sigclip")
STATISTICS = ("mode", "median", "mean")  # levels measured on the pixels
SCALINGS = ("none", *STATISTICS, "exposure")

WORK = 2 ** 18  # values that combine works on at a time; more of them take more memory, and longer

# Every option of combine with IRAF's default (imcombine), then with those of zerocombine, darkcombine and flatcombine;
# checked against IRAF's parameter files in phase 0. The rest reads them from here. Where they must be written out,
# in the signatures and in the settings, which have v3's names and numbers, tests compare them with these.
COMBINE: dict[str, Any] = {"method": "average", "reject": "none", "scale": "none", "nlow": 1, "nhigh": 1, "nkeep": 1,
                           "lsigma": 3.0, "hsigma": 3.0, "blank": 0.0, "exposure": "EXPTIME"}
PRESETS: dict[str, dict[str, Any]] = {
    "plain": COMBINE,
    "zero": {**COMBINE, "reject": "minmax", "nlow": 0, "nhigh": 1},
    "dark": {**COMBINE, "reject": "minmax", "nlow": 0, "nhigh": 1, "scale": "exposure"},
    "flat": {**COMBINE, "reject": "avsigclip", "scale": "mode", "blank": 1.0},
}
MINREPLACE = 1.0  # IRAF's ccdproc: the lowest value of a pixel of a flat
NORMAL_LEVEL = 10  # times minreplace; a flat with a lower median is left as it is: normal pixels would be raised


# ----- corrections ---------------------------------------------------------------


def _finish(result: CCDData, science: CCDData, key: str, note: str) -> CCDData:
    """Return ``result`` as float32 with the science image's header and WCS, and IRAF's keyword set."""
    header = _header.copied(science.meta)
    header[key] = note
    return CCDData(
        np.asarray(result.data, dtype=np.float32), unit=result.unit, meta=header,
        wcs=science.wcs.deepcopy() if science.wcs is not None else None,
        mask=result.mask, uncertainty=_scaled(result.uncertainty, 1.0),
    )


def _as_float(ccd: CCDData) -> CCDData:
    """Return a float64 copy, so ccdproc never works in integers."""
    return CCDData(np.asarray(ccd.data, dtype=np.float64), unit=ccd.unit, meta=ccd.meta, wcs=ccd.wcs,
                   mask=ccd.mask, uncertainty=ccd.uncertainty)


def zero_correction(ccd: CCDData, zero: CCDData, zero_name: str, force: bool = False) -> CCDData:
    """Return ``ccd - zero``."""
    Checker.not_corrected(ccd.meta, ZERO_KEY, "zero", force)
    Checker.shape(ccd.shape, zero.shape, "zero")
    Checker.unit(ccd.unit, zero.unit, "zero", convert=True)
    result = ccdproc.subtract_bias(_as_float(ccd), _as_float(zero))
    return _finish(result, ccd, ZERO_KEY, f"Zero level correction image is {zero_name}")


def exposure_of(header: Mapping[str, Any], key: str) -> float:
    """Return the exposure time in header keyword ``key``."""
    try:
        return float(header[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise HeaderKeyError(f"header keyword {key!r} is missing or not a number") from exc


def _scale_key(header: Mapping[str, Any], dark: Mapping[str, Any], exposure: str | None) -> str | None:
    """Return the keyword the dark is scaled by, or ``None`` when it is not."""
    if exposure != "auto":
        return exposure
    return next((key for key in EXPOSURE_KEYS if key in header and key in dark), None)


def dark_scale(header: Mapping[str, Any], dark: Mapping[str, Any], exposure: str | None) -> float:
    """Return the factor the dark is multiplied by before subtracting.

    ``exposure="auto"``: ``DARKTIME`` if both images have it, else ``EXPTIME``
    if both have it, else 1 (logged). A keyword name uses that keyword;
    ``None`` means no scaling. ``header`` and ``dark`` are the headers.
    """
    key = _scale_key(header, dark, exposure)
    if key is None:
        if exposure is not None:
            logger.warning("no DARKTIME or EXPTIME in both images; the dark is not scaled")
        return 1.0
    of_dark = exposure_of(dark, key)
    if not of_dark:
        raise HeaderKeyError(f"the dark's {key} is 0, so it cannot be scaled")
    return exposure_of(header, key) / of_dark


def check_masters(image: Outline, masters: Mapping[str, Outline], exposure: str | None, force: bool) -> None:
    """Raise what correcting ``image`` would raise, without the pixels.

    ``masters`` has the masters given, by name: ``zero``, ``dark`` and ``flat``.
    """
    header, shape, unit = image
    for what, (_, master_shape, master_unit) in masters.items():
        Checker.not_corrected(header, {"zero": ZERO_KEY, "dark": DARK_KEY, "flat": FLAT_KEY}[what], what, force)
        Checker.shape(shape, master_shape, what)
        if what != "flat":  # it is divided by its mean, so it has no unit
            Checker.unit(unit, master_unit, what, convert=True)
    if "dark" in masters and _scale_key(header, masters["dark"][0], exposure) is not None:
        dark_scale(header, masters["dark"][0], exposure)


def dark_correction(ccd: CCDData, dark: CCDData, dark_name: str, exposure: str | None = "auto",
                    force: bool = False) -> CCDData:
    """Return ``ccd - dark × scale`` (see :func:`dark_scale`)."""
    Checker.not_corrected(ccd.meta, DARK_KEY, "dark", force)
    Checker.shape(ccd.shape, dark.shape, "dark")
    Checker.unit(ccd.unit, dark.unit, "dark", convert=True)
    scale = dark_scale(ccd.meta, dark.meta, exposure)
    result = ccdproc.subtract_dark(_as_float(ccd), _as_float(dark), dark_exposure=1 * u.s,
                                   data_exposure=scale * u.s, scale=True)
    note = f"Dark current image is {dark_name}" + (f" scaled by {scale:g}" if scale != 1 else "")
    return _finish(result, ccd, DARK_KEY, note)


def flat_correction(ccd: CCDData, flat: CCDData, flat_name: str, force: bool = False) -> CCDData:
    """Return ``ccd / (flat / mean(flat))``.

    Pixels where the flat is 0 or below are divided too, as in IRAF; :func:`report_dead` tells of them.
    """
    Checker.not_corrected(ccd.meta, FLAT_KEY, "flat", force)
    Checker.shape(ccd.shape, flat.shape, "flat")
    with np.errstate(divide="ignore", invalid="ignore"):
        result = ccdproc.flat_correct(_as_float(ccd), _as_float(flat))
    return _finish(result, ccd, FLAT_KEY, f"Flat field image is {flat_name}")


def report_dead(flat: CCDData, flat_name: str) -> None:
    """Log a warning when unmasked pixels of a master flat are 0 or below."""
    dead = flat.data <= 0
    if flat.mask is not None:
        dead &= ~np.asarray(flat.mask, bool)
    count = np.count_nonzero(dead)
    if count:
        logger.warning("the flat %s is 0 or below in %d of %d pixels: images divided by it are infinite, undefined or "
                       "of the wrong sign there", flat_name, count, dead.size)


# ----- cosmic rays ---------------------------------------------------------------


def cosmic_clean(ccd: CCDData, **params: Any) -> CCDData:
    """Return ``ccd`` cleaned with L.A.Cosmic (astroscrappy, through ccdproc).

    ``params`` go to ``ccdproc.cosmicray_lacosmic`` unchanged. The mask stays
    as it was: ccdproc adds the repaired pixels to it, but then photometry would
    leave them out, and the stars that were hit would be too faint. A gain that
    is not above 0 and a PSF with an even side are refused: the pixels would be
    lost, or moved by half a pixel.
    With ``gain_apply`` the pixels and the uncertainty are multiplied by the
    gain and are in electrons; without it both stay as they are.
    """
    if not params.get("gain", 1.0) > 0:
        raise ValueError(f"gain={params['gain']} must be above 0")
    psfk = params.get("psfk")
    if params.get("fsmode") == "convolve":
        sides = (params.get("psfsize", 7),) if psfk is None else np.shape(psfk)
        if len(sides) != (1 if psfk is None else 2) or any(side % 2 == 0 for side in sides):
            raise ValueError(f"the PSF must be an image with odd sides, not {' x '.join(map(str, sides))}")
    result = ccdproc.cosmicray_lacosmic(_as_float(ccd), **params)
    # The unit and the uncertainty are ours: ccdproc multiplies the unit by the gain's in every case, and
    # leaves the uncertainty as it was.
    applied = params.get("gain_apply", True)
    unit = ccd.unit * u.electron / u.adu if applied and not ccd.unit.is_equivalent(u.electron) else ccd.unit
    return CCDData(
        np.asarray(result.data, dtype=np.float32), unit=unit, meta=_header.copied(ccd.meta),
        wcs=ccd.wcs.deepcopy() if ccd.wcs is not None else None,
        mask=None if ccd.mask is None else np.array(ccd.mask, dtype=bool),
        uncertainty=_scaled(ccd.uncertainty, params.get("gain", 1.0) if applied else 1.0),
    )


def _scaled(uncertainty: NDUncertainty | None, factor: float) -> NDUncertainty | None:
    """Return the uncertainty, of the same type, of pixels that are multiplied by ``factor``; float32."""
    if uncertainty is None:
        return None
    power = {VarianceUncertainty: 2, InverseVariance: -2}.get(type(uncertainty), 1)
    return type(uncertainty)(np.asarray(uncertainty.array * factor**power, dtype=np.float32))


def read_kernel(path: str | Path) -> np.ndarray:
    """Return the PSF kernel in ``path``: a ``.npy`` file, or a text file of numbers, one row a line."""
    file = Path(path).expanduser()
    try:
        return np.asarray(np.load(file) if file.suffix.lower() == ".npy" else np.loadtxt(file), dtype=np.float32)
    except (OSError, ValueError, EOFError) as exc:
        raise ValueError(f"cannot read a PSF from {file}: {exc}") from exc


# ----- combining -----------------------------------------------------------------


def scale_factors(ccds: Sequence[CCDData], scale: str, exposure: str = "EXPTIME",
                  samples: Sequence[np.ndarray] | None = None) -> np.ndarray:
    """Return IRAF's scale factors: each image's level divided by the mean level.

    Levels are the ``exposure`` keyword (at least 0.001 s, as IRAF), or
    IRAF's ``mode``, ``median`` or ``mean`` of a sample of the unmasked pixels:
    ``samples``, else taken from ``ccds``. Images are divided by their factor,
    so the result has the mean level. A level <= 0 turns scaling off with a
    warning, as in IRAF.
    """
    if scale == "none":
        return np.ones(len(ccds), dtype=np.float32)
    if scale == "exposure":
        levels = [max(0.001, exposure_of(ccd.meta, exposure)) for ccd in ccds]
    else:
        integer = _imcombine.is_short([ccd.data for ccd in ccds])
        if samples is None:
            samples = [_imcombine.sample(ccd.data, ccd.mask) for ccd in ccds]
        levels = [float(_imcombine.statistic(values, scale, integer)) for values in samples]
    if not np.all(np.isfinite(levels)):
        raise ValueError(f"cannot scale by {scale}: an image has an undefined level")
    return _imcombine.normalise(levels)[0]


def lowest_values(ccds: Sequence[CCDData], samples: Sequence[np.ndarray], minreplace: float,
                  labels: Sequence[str]) -> list[float | None]:
    """Return what the lower pixels of each flat are raised to: ``minreplace``, or ``None`` to leave the flat as it is.

    IRAF's ``ccdproc`` raises them while it corrects a flat. One that was brought to a mean of 1 has nothing left
    to correct, so IRAF leaves it alone. Here such a flat is known by its median (see ``NORMAL_LEVEL``), and a
    warning says so. Whole numbers stay whole, as IRAF combines 16-bit images in its own way. ``samples`` are the
    pixels the median is taken from, of the whole images.
    """
    if math.isnan(minreplace):
        raise ValueError("minreplace must be a number")
    lowest: list[float | None] = []
    low = []
    for ccd, values, label in zip(ccds, samples, labels, strict=True):
        level = float(_imcombine.statistic(values, "median")) if len(values) else math.nan
        if level < NORMAL_LEVEL * minreplace:
            low.append((label, level))
            lowest.append(None)
        elif np.issubdtype(ccd.data.dtype, np.integer):
            limits = np.iinfo(ccd.data.dtype)
            lowest.append(int(np.clip(np.ceil(minreplace), limits.min, limits.max)))
        else:
            lowest.append(minreplace)
    if low:
        logger.warning("minreplace=%g is not used for %d of %d flats, as it would raise normal pixels too: their "
                       "median is below %g (%s: %.4g). Give a smaller one to raise their dead pixels",
                       minreplace, len(low), len(ccds), NORMAL_LEVEL * minreplace, *low[0])
    return lowest


def _raised(values: np.ndarray, lowest: float | None) -> np.ndarray:
    """Return ``values``, of the same type, with the lower ones raised to ``lowest``."""
    return values if lowest is None else np.maximum(values, values.dtype.type(lowest))


def _output_header(ccds: Sequence[CCDData], scales: np.ndarray) -> fits.Header:
    """The first image's header with IRAF's ``NCOMBINE``, ``EXPTIME`` and ``DARKTIME`` (mean exposures)."""
    first = ccds[0]
    header = _header.copied(first.meta)
    header["NCOMBINE"] = len(ccds)
    exposures = [ccd.meta.get("EXPTIME") if ccd.meta else None for ccd in ccds]
    if all(isinstance(value, Real) for value in exposures):
        header["EXPTIME"] = float(_imcombine.mean_exposure([float(v) for v in exposures if v is not None], scales))
        darks = [ccd.meta.get("DARKTIME", value) for ccd, value in zip(ccds, exposures)]
        if any("DARKTIME" in ccd.meta for ccd in ccds) and all(isinstance(value, Real) for value in darks):
            header["DARKTIME"] = float(_imcombine.mean_exposure(darks, scales))
    return header


def block_lines(images: int, width: int) -> int:
    """Return how many lines of so many images :func:`combine` works on at a time."""
    return max(1, WORK // (images * width))


def joined(parts: Sequence[CCDData]) -> CCDData:
    """Return the parts of a combined image, each with some of its lines, as one image."""
    first = parts[0]
    mask = np.concatenate([np.zeros(part.shape, bool) if part.mask is None else part.mask for part in parts])
    return CCDData(np.concatenate([part.data for part in parts]), unit=first.unit, meta=first.meta, wcs=first.wcs,
                   mask=mask if mask.any() else None)


def _imcombined(ccds: Sequence[CCDData], scales: np.ndarray, **options: Any) -> tuple[np.ndarray, np.ndarray]:
    """Return the images combined as IRAF does (see ``_imcombine.combine``), and where no value was left."""
    _, doscale, doscale1 = _imcombine.normalise(scales)
    masks = None
    if any(ccd.mask is not None for ccd in ccds):
        masks = np.stack([np.zeros(ccd.shape, bool) if ccd.mask is None else np.asarray(ccd.mask, bool)
                          for ccd in ccds])
    data, counts = _imcombine.combine(
        np.stack([np.asarray(ccd.data, np.float32) for ccd in ccds]), masks, scales=scales, doscale=doscale,
        doscale1=doscale1, integer=_imcombine.is_short([ccd.data for ccd in ccds]), **options)
    return data, counts == 0


def _sigclipped(ccds: Sequence[CCDData], scales: np.ndarray, method: str, lsigma: float,
                hsigma: float) -> tuple[np.ndarray, np.ndarray]:
    """Return the images combined with ccdproc's sigma clipping about the median, and where no value was left."""
    combiner = ccdproc.Combiner([_as_float(ccd) for ccd in ccds], dtype=np.float64)
    if np.any(scales != 1):
        combiner.scaling = 1.0 / scales.astype(np.float64)
    combiner.sigma_clipping(low_thresh=lsigma, high_thresh=hsigma, func="median", dev_func="std")
    result = {"average": combiner.average_combine, "median": combiner.median_combine,
              "sum": combiner.sum_combine}[method]()
    return result.data, np.zeros(result.shape, bool) if result.mask is None else np.asarray(result.mask, bool)


def combine(
    ccds: Sequence[CCDData],
    method: str = "average",
    reject: str = "none",
    scale: str = "none",
    nlow: int = 1,
    nhigh: int = 1,
    nkeep: int = 1,
    lsigma: float = 3.0,
    hsigma: float = 3.0,
    blank: float = 0.0,
    exposure: str = "EXPTIME",
    labels: Sequence[str] | None = None,
    samples: Sequence[np.ndarray] | None = None,
    lowest: Sequence[float | None] | None = None,
    check: Callable[[], object] = lambda: None,
) -> CCDData:
    """Return the images in ``ccds`` combined pixel by pixel, as IRAF ``combine``.

    - ``method``: ``average``, ``median`` or ``sum``.
    - ``reject``: ``none``; ``minmax`` drops the ``nlow`` lowest and ``nhigh``
      highest values of each pixel; ``avsigclip`` is IRAF's averaged sigma
      clipping about the median (``mclip=yes``), keeping at least ``nkeep``
      values; ``sigclip`` is ccdproc's sigma clipping about the median (not
      IRAF's).
    - ``scale``: ``none``, ``mode``, ``median``, ``mean`` or ``exposure``
      (the ``exposure`` keyword); see :func:`scale_factors`.
    - ``labels``: what to call the images in an error; else ``image 1``, ``image 2``, ...
    - ``samples``: needed to scale when ``ccds`` are only some lines of the images; see :func:`scale_factors`.
    - ``lowest``: for each image what its lower pixels are raised to first, before the scales are measured; see
      :func:`lowest_values`.
    - ``check``: called again and again during the work; it may raise an error to stop it.

    Masked pixels are left out; pixels with no values get ``blank`` and are
    masked. The result is float32 with the first image's header and WCS;
    ``EXPTIME`` and ``DARKTIME`` become the mean exposures, as IRAF writes them.

    As in IRAF no line depends on another one, so the work is done some lines at a time.
    """
    Checker.choice("method", method, COMBINE_METHODS)
    Checker.choice("reject", reject, REJECTIONS)
    Checker.choice("scale", scale, SCALINGS)
    if not ccds:
        raise ValueError("nothing to combine")
    first = ccds[0]
    for label, ccd in zip(labels or [f"image {index + 1}" for index in range(len(ccds))], ccds, strict=True):
        Checker.shape(first.shape, ccd.shape, label)
        Checker.unit(first.unit, ccd.unit, label)
    if reject == "minmax" and nlow + nhigh >= len(ccds):
        raise ValueError(f"minmax rejection of {nlow}+{nhigh} values leaves nothing from {len(ccds)} images")

    if nkeep < 0:  # IRAF: a negative nkeep is the number that may be rejected
        nkeep = max(0, len(ccds) + nkeep)
    if lowest is None:
        lowest = [None] * len(ccds)
    elif scale in STATISTICS:
        samples = samples or [_imcombine.sample(ccd.data, ccd.mask) for ccd in ccds]
        samples = [_raised(values, low) for values, low in zip(samples, lowest, strict=True)]
    scales = scale_factors(ccds, scale, exposure, samples)
    height, width = first.shape
    data, empty = np.empty(first.shape, np.float32), np.empty(first.shape, bool)
    step = block_lines(len(ccds), width)
    for start in range(0, height, step):
        check()
        lines = slice(start, start + step)
        block = [_storage.lines_of(ccd, lines) for ccd in ccds]
        for part, low in zip(block, lowest, strict=True):
            part.data = _raised(part.data, low)
        if reject == "sigclip":
            data[lines], empty[lines] = _sigclipped(block, scales, method, lsigma, hsigma)
        else:
            data[lines], empty[lines] = _imcombined(block, scales, method=method, reject=reject, nlow=nlow, nhigh=nhigh,
                                                    nkeep=nkeep, lsigma=lsigma, hsigma=hsigma)
    data[empty] = blank
    return CCDData(
        data, unit=first.unit, meta=_output_header(ccds, scales),
        wcs=first.wcs.deepcopy() if first.wcs is not None else None, mask=empty if empty.any() else None,
    )
