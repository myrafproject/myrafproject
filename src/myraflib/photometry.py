"""The light of stars: what lies in an aperture, less the sky that a ring around it shows."""

from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import numpy as np
from astropy.stats import sigma_clip
from photutils.aperture import CircularAnnulus, CircularAperture, aperture_photometry
from sep import sum_circle

NUMBER = Union[int, float]

# How far outside the largest aperture the ring of the sky begins, and how wide it is, in pixels
RING_GAP = 5
RING_WIDTH = 10


def ring_of(annulus: Optional[Tuple[NUMBER, NUMBER]], radii: List[NUMBER]) -> Tuple[float, float]:
    """The radii of the ring: those given, or a ring outside the largest aperture."""
    if annulus is None:
        inner = max(radii, default=0) + RING_GAP
        return float(inner), float(inner + RING_WIDTH)

    try:
        inner, outer = (float(radius) for radius in annulus)
    except (TypeError, ValueError):
        raise ValueError("annulus must be the inner and the outer radius of a ring") from None
    if not 0 < inner < outer:
        raise ValueError("annulus must have an inner radius above 0 and an outer radius above that")
    return inner, outer


def measure_sky(data: Any, xs: List[NUMBER], ys: List[NUMBER], ring: Tuple[float, float]) -> Tuple[Any, Any, Any]:
    """
    The level of the sky around each star, its scatter, and the number of pixels they come from.

    Pixels more than 3 sigma away, such as those of other stars, are left out. The level is the mean of
    the others: the median of whole numbers is a whole number, and half a count too much in each pixel is
    more than the noise of a large aperture.
    """
    levels, scatters, counts = [], [], []
    for x, y in zip(xs, ys):
        pixels = CircularAnnulus((x, y), *ring).to_mask(method="center").get_values(data)
        pixels = pixels[np.isfinite(pixels)]
        if len(pixels) > 0:
            pixels = sigma_clip(pixels, sigma=3, maxiters=10, masked=False)
        levels.append(np.mean(pixels) if len(pixels) else np.nan)
        scatters.append(np.std(pixels) if len(pixels) else np.nan)
        counts.append(len(pixels))
    return np.array(levels, float), np.array(scatters, float), np.array(counts, float)


def _sum_sep(data: Any, xs: List[NUMBER], ys: List[NUMBER], radius: NUMBER) -> Tuple[Any, List[Any]]:
    sums, _, flags = sum_circle(data, np.array(xs, float), np.array(ys, float), float(radius))
    return sums, list(flags)


def _sum_phu(data: Any, xs: List[NUMBER], ys: List[NUMBER], radius: NUMBER) -> Tuple[Any, List[Any]]:
    if len(xs) == 0:
        return np.array([], float), []
    table = aperture_photometry(data, CircularAperture(list(zip(xs, ys)), r=radius))
    return np.array(table["aperture_sum"], float), [None] * len(xs)


SUMS: Dict[str, Callable[..., Tuple[Any, List[Any]]]] = {"sep": _sum_sep, "phu": _sum_phu}


def measure(package: str, data: Any, xs: List[NUMBER], ys: List[NUMBER], radius: NUMBER,
            sky: Tuple[Any, Any, Any], gain: float) -> Tuple[Any, Any, List[Any]]:
    """
    The flux of each star without the sky, its error, and the flags of the package.

    The error has the noise of the light of the star, the noise of the sky in the aperture, and that of
    the level of the sky, which is known only as well as the pixels of the ring allow.
    """
    level, scatter, count = sky
    total, flags = SUMS[package](data, xs, ys, radius)
    # an aperture at the edge has fewer pixels, and as much less sky
    area, _ = SUMS[package](np.ones(data.shape), xs, ys, radius)

    flux = total - area * level
    with np.errstate(divide="ignore", invalid="ignore"):
        variance = np.maximum(flux, 0) / gain + area * scatter ** 2 + (area * scatter) ** 2 / count
    return flux, np.sqrt(variance), flags
