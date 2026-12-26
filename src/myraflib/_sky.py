"""Pixels <-> sky positions for every celestial WCS, whatever its axes and its equinox.

astropy gives a position in the system of the WCS: galactic for ``GLON``/``GLAT``,
FK4 for an image of B1950. Ecliptic and supergalactic axes it takes for RA and
Dec, without a word; so :func:`system` says which system the axes belong to.
What users see is always RA and Dec in ICRS.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.coordinates import (
    ICRS,
    BarycentricMeanEcliptic,
    BaseCoordinateFrame,
    Galactic,
    SkyCoord,
    Supergalactic,
    UnitSphericalRepresentation,
)
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from astropy.wcs.utils import wcs_to_celestial_frame

from myraflib import _storage
from myraflib.errors import CoordinateError

FloatArray = npt.NDArray[np.float64]


def celestial_wcs(header: fits.Header) -> WCS | None:
    """Return the WCS of ``header``, or ``None`` when no RA and Dec come from it.

    That is so without a WCS, with a broken one, and for an image of the Sun.
    """
    try:
        wcs = WCS(_storage.two_axes(header), naxis=2)
        system(wcs)
    except Exception:
        return None
    return wcs


def system(wcs: WCS) -> BaseCoordinateFrame:
    """Return the celestial system of the axes of ``wcs``.

    Raises :class:`CoordinateError` when they have no RA and Dec, as those of a solar image.
    """
    longitude, latitude = _axes(wcs)
    kind = longitude[:4]
    if kind == "RA--":
        try:
            return wcs_to_celestial_frame(wcs)
        except ValueError as exc:
            raise CoordinateError(f"cannot tell RA and Dec: the WCS has RADESYS {wcs.wcs.radesys!r}") from exc
    if kind == "GLON":
        return Galactic()
    if kind == "SLON":
        return Supergalactic()
    if kind == "ELON":
        return BarycentricMeanEcliptic(equinox=_equinox(wcs))
    raise CoordinateError(f"the axes {longitude} and {latitude} have no RA and Dec")


def _axes(wcs: WCS) -> tuple[str, str]:
    """Return the types (``CTYPE``) of the axes of longitude and latitude."""
    if not wcs.has_celestial:
        raise CoordinateError("the WCS has no celestial axes")
    return str(wcs.wcs.ctype[wcs.wcs.lng]), str(wcs.wcs.ctype[wcs.wcs.lat])


def _equinox(wcs: WCS) -> Time:
    """Return the equinox the header gives, or the usual one of its RADESYS."""
    old, year = str(wcs.wcs.radesys).startswith("FK4"), float(wcs.wcs.equinox)
    if not np.isfinite(year):
        year = 1950.0 if old else 2000.0
    return Time(year, format="byear" if old or year < 1984 else "jyear")


def _world(wcs: WCS, xs: npt.ArrayLike, ys: npt.ArrayLike) -> tuple[FloatArray, FloatArray]:
    """Return longitude and latitude in degrees, in the system of ``wcs``; NaN where the projection has no sky."""
    world = wcs.pixel_to_world_values(xs, ys)
    longitude, latitude = (np.asarray(world[axis], dtype=np.float64) for axis in (wcs.wcs.lng, wcs.wcs.lat))
    return longitude, latitude


def _pixels(wcs: WCS, longitude: FloatArray, latitude: FloatArray, quiet: bool) -> tuple[FloatArray, FloatArray]:
    """Return the 0-based pixels of a longitude and latitude in the system of ``wcs``."""
    world = [longitude, latitude] if wcs.wcs.lng < wcs.wcs.lat else [latitude, longitude]
    xs, ys = wcs.all_world2pix(*world, 0, quiet=quiet)
    return np.asarray(xs, dtype=np.float64), np.asarray(ys, dtype=np.float64)


def _positions(wcs: WCS, xs: npt.ArrayLike, ys: npt.ArrayLike) -> BaseCoordinateFrame:
    longitude, latitude = _world(wcs, xs, ys)
    return system(wcs).realize_frame(UnitSphericalRepresentation(longitude * u.deg, latitude * u.deg))


def _in_system(wcs: WCS, sky: SkyCoord | BaseCoordinateFrame) -> tuple[FloatArray, FloatArray]:
    there = sky.transform_to(system(wcs)).represent_as(UnitSphericalRepresentation)
    return np.asarray(there.lon.deg, dtype=np.float64), np.asarray(there.lat.deg, dtype=np.float64)


def ra_dec(wcs: WCS, x: float, y: float) -> ICRS | None:
    """Return RA and Dec (ICRS) of one 0-based pixel, or ``None`` where the projection has no sky."""
    there = _positions(wcs, x, y).transform_to(ICRS())
    return there if np.isfinite(there.ra.deg) and np.isfinite(there.dec.deg) else None


def to_sky(wcs: WCS, xs: npt.ArrayLike, ys: npt.ArrayLike) -> SkyCoord:
    """Return the sky positions (ICRS) of 0-based pixels; NaN where the projection has no sky."""
    return SkyCoord(_positions(wcs, xs, ys).transform_to(ICRS()))


def to_pixels(wcs: WCS, sky: SkyCoord) -> tuple[FloatArray, FloatArray]:
    """Return the 0-based pixels ``(xs, ys)`` of sky positions in any system."""
    return _pixels(wcs, *_in_system(wcs, sky), quiet=False)


def carry(wcs: WCS, other: WCS, xs: npt.ArrayLike, ys: npt.ArrayLike,
          quiet: bool = False) -> tuple[FloatArray, FloatArray]:
    """Return the 0-based pixels of an image with ``other`` that see the sky of the pixels of one with ``wcs``.

    The two may have different systems; axes of the same kind need no RA and
    Dec (two solar images). ``quiet`` takes the nearest place found where a
    distorted ``other`` gives no exact one, instead of raising an error.
    """
    if _same_system(wcs, other):
        return _pixels(other, *_world(wcs, xs, ys), quiet=quiet)
    return _pixels(other, *_in_system(other, _positions(wcs, xs, ys)), quiet=quiet)


def _same_system(wcs: WCS, other: WCS) -> bool:
    return bool([axis[:4] for axis in _axes(wcs)] == [axis[:4] for axis in _axes(other)]
                and wcs.wcs.radesys == other.wcs.radesys
                and np.array_equal(wcs.wcs.equinox, other.wcs.equinox, equal_nan=True))
