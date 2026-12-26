"""Astrometry: reading coordinates, pixels <-> sky, Simbad objects, plate solving.

- ``parse_coords`` reads ``SkyCoord``, values with a unit, numbers in degrees
  and sexagesimal strings (RA in hours, Dec in degrees).
- ``table_positions`` takes the positions out of a table, as pixels or on the sky.
- ``pixels_to_skys`` / ``skys_to_pixels`` use the image's WCS (0-based pixels),
  whatever its axes and equinox; the sky is always RA and Dec in ICRS.
- ``map_to_sky`` lists Simbad objects inside the image; ``simbad_server``
  says which of astroquery's Simbad servers it asks.
- ``solve_field`` asks astrometry.net (API key required). It uploads only the
  brightest clean sources (1-based x/y, as astrometry.net expects) when there
  are at least :data:`MIN_SOURCES`; otherwise the image, bzip2-compressed. Only
  the WCS comes back; it is merged into the header.

Network calls go through astroquery, imported when needed.
"""

from __future__ import annotations

import bz2
import copy
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.coordinates import Angle, SkyCoord
from astropy.io import fits
from astropy.nddata import CCDData
from astropy.table import QTable
from astropy.wcs import WCS

from myraflib import _detection, _sky, _storage, temp
from myraflib.errors import CoordinateError, SimbadError, SolveError
from myraflib.tables import position_columns
from myraflib.utils import Checker, Fixer

logger = logging.getLogger(__name__)

MIN_SOURCES = 10
MAX_UPLOADED_SOURCES = 200
SIMBAD_SERVER = "edit.wcs.simbad_server"  # the setting

_simbad_services: dict[str, Any] = {}  # by server, so that a process reads its capabilities only once

type CoordInput = SkyCoord | str | float | int | Sequence[Any] | npt.NDArray[Any]


# ----- coordinates ------------------------------------------------------------------


def parse_coords(skys: CoordInput | None = None, ra: CoordInput | None = None,
                 dec: CoordInput | None = None) -> SkyCoord:
    """Return ``SkyCoord`` (ICRS) for ``skys`` or for ``ra`` and ``dec``.

    ``skys``: a ``SkyCoord`` (one or many), a list of them, or strings holding
    both values (``"05:41:00 -02:27:00"``, ``"05 41 00 -02 27 00"``, ``"85.25 -2.45"``).
    ``ra``/``dec``: quantities or a table's columns in any unit of angle; numbers in
    degrees; or strings: plain numbers are degrees, sexagesimal RA is in hours
    (``"05:41:00"``, ``"5h41m"``), Dec in degrees. Where a column has no value, the
    position is NaN.
    """
    if skys is not None and (ra is not None or dec is not None):
        raise CoordinateError("give either skys, or ra and dec, not both")
    try:
        if skys is not None:
            return _parse_skys(skys)
        if ra is None or dec is None:
            raise CoordinateError("give skys, or both ra and dec")
        ras, decs = _values(ra, "RA"), _values(dec, "Dec")
        if len(ras) != len(decs):
            raise CoordinateError(f"{len(ras)} RA values but {len(decs)} Dec values")
        rows = [row for row, pair in enumerate(zip(ras, decs, strict=True)) if None not in pair]
        coords = _parse_pairs([ras[row] for row in rows], [decs[row] for row in rows])
        if len(rows) == len(ras):
            return coords
        places = np.full((2, len(ras)), np.nan)
        places[:, rows] = coords.ra.deg, coords.dec.deg
        return SkyCoord(*places, unit=u.deg, frame="icrs")
    except CoordinateError:
        raise
    except (ValueError, TypeError, u.UnitsError) as exc:
        raise CoordinateError(f"cannot read the coordinates: {exc}") from exc


def _values(given: Any, name: str) -> list[Any]:
    """Return the RA or Dec values ``given``, one or many, as a list.

    Numbers are in degrees, whatever unit they had. Strings stay as they are.
    ``None`` stands where a column has no value: it is masked, or an empty string.
    """
    if isinstance(given, (list, tuple)) or getattr(given, "dtype", None) == object:
        plain = (str, int, float)
        return [value for item in given for value in ([item] if isinstance(item, plain) else _values(item, name))]
    array = np.asarray(given)
    if array.dtype.kind in "iuf":
        array = _degrees(array, getattr(given, "unit", None), name)
    elif array.dtype.kind == "S":  # the text columns of a FITS table
        array = np.char.decode(array, "utf-8")
    values = np.atleast_1d(array).ravel().tolist()
    masked = np.atleast_1d(np.broadcast_to(Fixer.masked(given), array.shape)).ravel().tolist()
    return [None if gone or (value == "" and array.ndim) else value for value, gone in zip(values, masked, strict=True)]


def _degrees(values: npt.NDArray[Any], unit: Any, name: str) -> npt.NDArray[Any]:
    """Return ``values`` in ``unit`` as degrees; without a unit they are in degrees. Hours are hours of angle."""
    if unit is None or unit == u.dimensionless_unscaled:
        return values
    known = unit
    if isinstance(unit, u.UnrecognizedUnit):  # tables also say "degrees", "DEG" or "hrs"
        known = u.Unit(str(unit).lower().removesuffix("s"), parse_strict="silent")
    try:
        return np.asarray(Angle(values, known).to_value(u.deg))
    except (u.UnitsError, TypeError) as exc:
        raise CoordinateError(f"{name} is in {unit}, which is not a unit of angle") from exc


def _parse_pairs(ras: list[Any], decs: list[Any]) -> SkyCoord:
    """Return the sky positions of RA and Dec values: numbers in degrees, or strings."""
    ra_in_degrees = [not isinstance(value, str) or _is_number(value) for value in ras]
    if any(ra_in_degrees) and not all(ra_in_degrees):
        raise CoordinateError("RA values mix degrees and sexagesimal")
    ra_unit = u.deg if all(ra_in_degrees) else u.hourangle
    values_ra = [float(v) if ra_unit == u.deg else str(v).strip() for v in ras]
    values_dec = [float(v) if not isinstance(v, str) or _is_number(v) else str(v).strip() for v in decs]
    return SkyCoord(np.array(values_ra), np.array(values_dec), unit=(ra_unit, u.deg), frame="icrs")  # fast for numbers


def _is_number(text: str) -> bool:
    """Return True if ``text`` reads as a number (see ``Checker.number``)."""
    try:
        Checker.number(text)
    except ValueError:
        return False
    return True


def _parse_skys(skys: CoordInput) -> SkyCoord:
    if isinstance(skys, SkyCoord):
        return skys.icrs.reshape(-1) if skys.isscalar else skys.icrs.ravel()
    items: list[Any] = [skys] if isinstance(skys, str) else list(skys)  # type: ignore[arg-type]
    if not items:
        return _parse_pairs([], [])
    if all(isinstance(item, SkyCoord) for item in items):
        return SkyCoord([item.icrs for item in items]).ravel()
    if not all(isinstance(item, str) for item in items):
        raise CoordinateError("skys must be SkyCoord or strings like '05:41:00 -02:27:00'")
    texts = [" ".join(str(item).replace(",", " ").split()) for item in items]
    sexagesimal = [len(text.split()) == 6 or not all(map(_is_number, text.split())) for text in texts]
    if all(sexagesimal):
        return SkyCoord(texts, unit=(u.hourangle, u.deg), frame="icrs")
    if not any(sexagesimal):
        pairs = [[float(part) for part in text.split()] for text in texts]
        if any(len(pair) != 2 for pair in pairs):
            raise CoordinateError("each sky position needs an RA and a Dec")
        array = np.array(pairs)
        return SkyCoord(array[:, 0], array[:, 1], unit=u.deg, frame="icrs")
    raise CoordinateError("sky positions mix degrees and sexagesimal")


def table_positions(table: QTable) -> npt.NDArray[np.float64] | SkyCoord:
    """Return the positions in a table: pixels as ``(x, y)`` rows, or else sky positions.

    Pixel columns (see ``Fixer.positions``) come first, then ``sky``, then
    ``ra`` and ``dec``. Numbers in ``sky`` are not positions but the brightness
    of the sky, as in the tables of photometry. Rows without a position are
    left out, so there can be fewer positions than rows. Raises ``KeyError``
    when the table has none of these columns.
    """
    names = table.colnames
    if position_columns(names) is not None:
        pixels = np.column_stack(Fixer.positions(table))
        return pixels[np.isfinite(pixels).all(axis=1)]
    sky = table["sky"] if "sky" in names else None
    if isinstance(sky, SkyCoord):
        coords = parse_coords(sky)
    elif sky is not None and sky.dtype.kind in "OSU":
        coords = parse_coords([text for text in _values(sky, "sky") if text])
    elif "ra" in names and "dec" in names:
        coords = parse_coords(ra=table["ra"], dec=table["dec"])
    else:
        raise KeyError("no x/y, x_centroid/y_centroid, sky or ra/dec columns")
    known = np.isfinite(Fixer._floats(coords.ra)) & np.isfinite(Fixer._floats(coords.dec))
    return coords[known].unmasked


def _celestial(ccd: CCDData, label: str = "") -> WCS:
    """Return the celestial WCS of the image ``label`` (raises :class:`NotSolvedError` if there is none)."""
    Checker.solved(ccd, f"image {label}".strip())
    return ccd.wcs


def pixels_to_skys(ccd: CCDData, xs: npt.ArrayLike, ys: npt.ArrayLike, label: str = "") -> QTable:
    """Return a table of ``image, x, y, sky`` for 0-based pixel positions.

    Raises :class:`CoordinateError` when the WCS has no RA and Dec (a solar image).
    """
    wcs = _celestial(ccd, label)
    x_values = np.atleast_1d(np.asarray(xs, dtype=np.float64))
    y_values = np.atleast_1d(np.asarray(ys, dtype=np.float64))
    Checker.shape(x_values.shape, y_values.shape, "ys")
    return _position_table(label, x_values, y_values, _sky.to_sky(wcs, x_values, y_values))


def skys_to_pixels(ccd: CCDData, skys: CoordInput | None = None, ra: CoordInput | None = None,
                   dec: CoordInput | None = None, label: str = "") -> QTable:
    """Return a table of ``image, x, y, sky`` (0-based pixels) for sky positions."""
    wcs = _celestial(ccd, label)
    coords = parse_coords(skys, ra, dec)
    xs, ys = _sky.to_pixels(wcs, coords)
    return _position_table(label, np.atleast_1d(xs), np.atleast_1d(ys), coords)


def _position_table(label: str, xs: npt.NDArray[np.float64], ys: npt.NDArray[np.float64],
                    sky: SkyCoord) -> QTable:
    table = QTable()
    table["image"] = np.full(len(xs), label)
    table["x"] = np.asarray(xs, dtype=np.float64) * u.pix
    table["y"] = np.asarray(ys, dtype=np.float64) * u.pix
    table["sky"] = sky
    return table


# ----- Simbad -----------------------------------------------------------------------


def simbad_servers() -> list[str]:
    """Return the names of the Simbad servers that can be asked: astroquery's list, which starts with CDS's own."""
    from astroquery.simbad import conf

    return list(conf.servers_list)


def simbad_server(name: str | None = None) -> str:
    """Return the Simbad server to ask: ``name``, or the one in the settings; ``ValueError`` if it is not known."""
    from myraflib.config import config

    server = config.get(SIMBAD_SERVER) if name is None else name
    Checker.choice(SIMBAD_SERVER if name is None else "server", server, simbad_servers())
    return server


def _simbad(server: str) -> Any:
    """Return a Simbad client that asks ``server``: a copy, so astroquery's own ``Simbad`` keeps its server."""
    from astroquery.simbad import Simbad

    client = copy.copy(Simbad)
    client.server = server
    client._tap = _simbad_services.get(server)  # with ``None``, ``client.tap`` makes a new one
    _simbad_services[server] = client.tap
    return client


def map_to_sky(ccd: CCDData, label: str = "", server: str | None = None) -> QTable:
    """Return the Simbad objects inside the image: ``image, name, x, y, sky``.

    ``server`` is the Simbad server to ask (see :func:`simbad_server`). Raises
    :class:`SimbadError` when it does not answer; no other one is asked instead.
    """
    from pyvo.dal.exceptions import DALAccessError, DALQueryError

    server = simbad_server(server)
    wcs = _celestial(ccd, label)
    height, width = ccd.shape
    corners = _sky.to_sky(wcs, [-0.5, -0.5, width - 0.5, width - 0.5], [-0.5, height - 0.5, height - 0.5, -0.5])
    polygon = ", ".join(f"{corner.ra.deg:.6f}, {corner.dec.deg:.6f}" for corner in corners)
    query = ("SELECT main_id, ra, dec FROM basic "
             f"WHERE 1 = CONTAINS(POINT('ICRS', ra, dec), POLYGON('ICRS', {polygon}))")
    try:
        result = _simbad(server).query_tap(query)
    except DALQueryError as exc:
        raise SimbadError(f"Simbad ({server}) refused the query: {exc}") from exc
    except (OSError, DALAccessError) as exc:  # their texts are long, and name neither Simbad nor what to do
        logger.info("Simbad: %s", exc)
        others = ", ".join(name for name in simbad_servers() if name != server)
        raise SimbadError(f"Simbad ({server}) does not answer; check the network, try again later, "
                          f"or choose another server: {others}") from exc
    names = [str(name) for name in result["main_id"]] if len(result) else []
    sky = SkyCoord(np.asarray(result["ra"], dtype=np.float64), np.asarray(result["dec"], dtype=np.float64),
                   unit=u.deg, frame="icrs") if len(result) else SkyCoord([], [], unit=u.deg, frame="icrs")
    xs, ys = _sky.to_pixels(wcs, sky) if len(result) else (np.array([]), np.array([]))
    inside = (xs >= -0.5) & (xs < width - 0.5) & (ys >= -0.5) & (ys < height - 0.5)
    table = _position_table(label, xs[inside], ys[inside], sky[inside])
    table.add_column(np.asarray(names, dtype=str)[inside] if names else np.array([], dtype=str),
                     name="name", index=1)
    return table


# ----- plate solving ----------------------------------------------------------------


def _client(api_key: str | None) -> Any:
    Checker.api_key(api_key)
    from astroquery.astrometry_net import AstrometryNet

    client = AstrometryNet()
    client.api_key = api_key
    return client


def solve_field(ccd: CCDData, api_key: str | None, timeout: int = 120,
                force_image_upload: bool = False) -> tuple[CCDData, str]:
    """Return ``ccd`` with the WCS from astrometry.net, and what was uploaded (``"sources"`` or ``"image"``)."""
    client = _client(api_key)
    height, width = ccd.shape
    sources = None if force_image_upload else _detection.clean_sources(ccd)
    try:
        if sources is not None and len(sources) >= MIN_SOURCES:
            used = sources[:MAX_UPLOADED_SOURCES]
            uploaded = "sources"
            logger.info("solving from %d sources", len(used))
            wcs_header = client.solve_from_source_list(
                np.asarray(used["x_centroid"]) + 1, np.asarray(used["y_centroid"]) + 1, width, height,
                solve_timeout=timeout, verbose=False)
        else:
            uploaded = "image"
            logger.info("uploading the image (bzip2): %s", "forced" if force_image_upload else "too few sources")
            with temp.working_folder("solve") as folder:
                path = Path(folder) / "image.fits.bz2"
                path.write_bytes(_compressed_fits(ccd))
                wcs_header = client.solve_from_image(str(path), force_image_upload=True,
                                                     solve_timeout=timeout, verbose=False)
    except TimeoutError as exc:
        raise SolveError(f"astrometry.net did not solve the image within {timeout} s") from exc
    except (RuntimeError, OSError) as exc:
        raise SolveError(f"astrometry.net failed: {exc}") from exc
    if not wcs_header:
        raise SolveError("astrometry.net could not solve the image")
    return _with_wcs(ccd, fits.Header(wcs_header)), uploaded


def _compressed_fits(ccd: CCDData) -> bytes:
    """Return the image as a bzip2-compressed FITS file (lossless)."""
    with temp.working_folder("solve") as folder:
        path = Path(folder) / "image.fits"
        _storage.save(CCDData(np.asarray(ccd.data), unit=ccd.unit, meta=_storage.full_header(ccd)), path)
        return bz2.compress(path.read_bytes(), compresslevel=9)


def _with_wcs(ccd: CCDData, wcs_header: fits.Header) -> CCDData:
    """Return a copy of ``ccd`` whose WCS comes from ``wcs_header``."""
    wcs = _storage.wcs_from_header(wcs_header)
    if wcs is None:
        raise SolveError("astrometry.net returned a header without a usable WCS")
    wcs.pixel_shape = (ccd.shape[1], ccd.shape[0])
    meta = fits.Header(ccd.meta) if ccd.meta else fits.Header()
    further = _storage.further_axes(meta)  # the wavelength of a plane of a cube is not on the sky
    for keyword in [key for key in meta if _storage._WCS_KEYWORD.match(key) or _storage._DSS_KEYWORD.match(key)]:
        meta.remove(keyword, ignore_missing=True, remove_all=True)
    meta.update(further)
    return CCDData(np.asarray(ccd.data), unit=ccd.unit, meta=meta, wcs=wcs, mask=ccd.mask,
                   uncertainty=ccd.uncertainty)
