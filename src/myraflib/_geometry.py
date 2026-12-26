"""Geometry: crop, bin, shift, rotate and align, with the WCS carried along exactly.

Pixel positions are 0-based ``(x, y)`` = (column, row). Every operation is an
affine map of pixel coordinates, ``p' = M p + t``. The image is resampled by
looking up, for each output pixel, the input position ``M⁻¹ (p' - t)``; the
WCS is updated with the same map (see :func:`transform_wcs`), so a sky
position keeps its RA/Dec through any transform.

``align`` resamples an image onto another image's pixel grid, found by
matching star patterns (an affine map, as above) or through the two WCSs
(any map, looked up pixel by pixel through RA/Dec).

When every looked-up position is a whole pixel (crop, integer shift, 90°
rotation) pixels are copied exactly and keep their type; otherwise they are
interpolated and the result is float32.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any, Literal

import numpy as np
import numpy.typing as npt
from astropy.nddata import CCDData, StdDevUncertainty
from astropy.wcs import WCS, DistortionLookupTable, Sip
from scipy import ndimage
from scipy.signal import convolve2d

from myraflib import _detection, _interp, _matching, _sky
from myraflib._storage import INTEGER_TYPES, LOOKUP_TABLES
from myraflib.errors import MatchError, MYRafError
from myraflib.utils import Checker, Fixer

logger = logging.getLogger(__name__)

BIN_METHODS = ("average", "sum")
ALIGN_METHODS = ("stars", "wcs")

# Fast path: scipy spline order for each interpolant it can do.
_SPLINE_ORDER: dict[str, Literal[0, 1, 3]] = {"nearest": 0, "linear": 1, "spline3": 3}
# Boundary names (IRAF) -> scipy modes. IRAF's "reflect" mirrors about the edge pixel.
_ScipyMode = Literal["nearest", "grid-constant", "mirror", "grid-wrap"]
_SCIPY_MODE: dict[str, _ScipyMode] = {
    "nearest": "nearest", "constant": "grid-constant", "reflect": "mirror", "wrap": "grid-wrap",
}
# Positions closer than this to a whole pixel count as whole (exact copy).
_WHOLE_PIXEL = 1e-9

Matrix = npt.NDArray[np.float64]


# ----- WCS -------------------------------------------------------------------


def _compose(coefficients: Matrix, linear: Matrix) -> Matrix:
    """Return the coefficients of ``P(L · u')`` for a 2-D polynomial ``P`` (``c[p, q]`` of ``u^p v^q``)."""
    size = coefficients.shape[0]
    u_form = np.zeros((2, 2))
    u_form[1, 0], u_form[0, 1] = linear[0, 0], linear[0, 1]
    v_form = np.zeros((2, 2))
    v_form[1, 0], v_form[0, 1] = linear[1, 0], linear[1, 1]
    u_powers, v_powers = [np.ones((1, 1))], [np.ones((1, 1))]
    for _ in range(1, size):
        u_powers.append(convolve2d(u_powers[-1], u_form))
        v_powers.append(convolve2d(v_powers[-1], v_form))
    out = np.zeros((size, size))
    for p, q in zip(*np.nonzero(coefficients), strict=True):
        term = convolve2d(u_powers[p], v_powers[q])
        out[: term.shape[0], : term.shape[1]] += coefficients[p, q] * term
    return out


def _transform_distortion(a: Matrix, b: Matrix, matrix: Matrix, inverse: Matrix) -> tuple[Matrix, Matrix]:
    """Return ``(A', B')`` with ``f'(u') = M · f(M⁻¹ u')`` for the distortion ``f = (A, B)``."""
    a_in, b_in = _compose(a, inverse), _compose(b, inverse)
    return matrix[0, 0] * a_in + matrix[0, 1] * b_in, matrix[1, 0] * a_in + matrix[1, 1] * b_in


def _move_table(table: DistortionLookupTable, scale: Matrix, shift: Matrix, axis: int) -> DistortionLookupTable:
    """Return ``table`` for an image whose 1-based pixels moved by ``P' = scale P + shift`` (per axis).

    A table pixel is ``(P - CRVAL) / CDELT + CRPIX`` of the image pixel ``P``,
    so ``CRVAL' = scale CRVAL + shift`` and ``CDELT' = scale CDELT``; its values
    are offsets along ``axis`` and scale with that axis.
    """
    crval = np.asarray(table.crval, dtype=np.float64)
    cdelt = np.asarray(table.cdelt, dtype=np.float64)
    data = (np.asarray(table.data, dtype=np.float64) * scale[axis]).astype(np.float32)
    return DistortionLookupTable(data, tuple(map(float, table.crpix)), tuple(map(float, scale * crval + shift)),
                                 tuple(map(float, scale * cdelt)))


def transform_wcs(wcs: WCS, matrix: Matrix, offset: npt.ArrayLike, shape: tuple[int, int]) -> WCS:
    """Return the WCS of an image whose pixels moved by ``p' = M p + t``.

    The linear part becomes ``CD' = CD · M⁻¹`` and ``CRPIX`` moves with the map.
    SIP terms are recomputed exactly: ``f'(u') = M · f(M⁻¹ u')`` for both the
    forward (``A``, ``B``) and inverse (``AP``, ``BP``) polynomials. TPV-style
    distortion (``PV`` keywords) acts after ``CD`` and needs no change.
    Lookup-table distortions (``CPDIS`` / ``D2IM``) move exactly with crop,
    shift and bin (a positive scale per axis, see :func:`_move_table`); any
    other map would mix and resample the tables, and raises ``MYRafError``.
    """
    inverse = np.linalg.inv(matrix)
    shift = np.asarray(offset, dtype=np.float64)
    tables = {name: getattr(wcs, name) for name in LOOKUP_TABLES if getattr(wcs, name) is not None}
    scale = np.diag(matrix).astype(np.float64)
    if tables and (matrix[0, 1] != 0 or matrix[1, 0] != 0 or np.any(scale <= 0)):
        raise MYRafError("lookup-table distortions (CPDIS/D2IM) move with crop, shift and bin, not with rotation; "
                         "align by WCS onto a reference instead, or remove the tables from the WCS first")
    new = wcs.deepcopy()
    for name, table in tables.items():
        # 0-based p' = M p + t is 1-based P' = M P + (t + 1 - M) on the diagonal.
        setattr(new, name, _move_table(table, scale, shift + 1 - scale, 0 if name.endswith("1") else 1))
    crpix = matrix @ (np.asarray(wcs.wcs.crpix, dtype=np.float64) - 1) + shift + 1
    new.wcs.crpix = crpix
    if wcs.wcs.has_cd():
        new.wcs.cd = wcs.wcs.cd @ inverse
    else:
        new.wcs.pc = wcs.wcs.get_pc() @ inverse
    if wcs.sip is not None:
        sip = wcs.sip
        a, b = _transform_distortion(sip.a, sip.b, matrix, inverse)
        ap = bp = None
        if sip.ap is not None and sip.bp is not None:
            ap, bp = _transform_distortion(sip.ap, sip.bp, matrix, inverse)
        new.sip = Sip(a, b, ap, bp, crpix)
    new.pixel_shape = (shape[1], shape[0])
    new.wcs.set()
    return new


# ----- resampling --------------------------------------------------------------


def _gather(
    array: npt.NDArray[np.generic], rows: npt.NDArray[np.int64], cols: npt.NDArray[np.int64],
    boundary: str, constant: float,
) -> npt.NDArray[np.generic]:
    """Copy pixels at whole positions, applying the boundary mode."""
    height, width = array.shape
    out = array[Fixer.boundary_index(rows, height, boundary), Fixer.boundary_index(cols, width, boundary)]
    if boundary == "constant":
        outside = (rows < 0) | (rows >= height) | (cols < 0) | (cols >= width)
        if np.any(outside):
            out = _with_room_for(constant, out)
            out[outside] = constant
    return out


def _with_room_for(constant: float, pixels: npt.NDArray[Any]) -> npt.NDArray[Any]:
    """Return ``pixels`` in a type that holds ``constant`` too: whole numbers stay whole where there is one for both."""
    if pixels.dtype.kind not in "iu":
        return pixels
    if float(constant).is_integer():  # not NaN, nor infinite
        value = int(constant)
        for kind in (pixels.dtype, *INTEGER_TYPES):
            if np.can_cast(pixels.dtype, kind) and np.iinfo(kind).min <= value <= np.iinfo(kind).max:
                return pixels.astype(kind, copy=False)
    return pixels.astype(np.float32)


def _affine_lookup(matrix: Matrix, offset: npt.ArrayLike,
                   shape: tuple[int, int]) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Return the input ``(x, y)`` that each output pixel of ``shape`` comes from, for ``p' = M p + t``."""
    inverse = np.linalg.inv(matrix)
    shift = np.asarray(offset, dtype=np.float64)
    out_rows, out_cols = np.indices(shape, dtype=np.float64)
    out_xy = np.stack([out_cols.ravel(), out_rows.ravel()]) - shift[:, None]
    in_x, in_y = inverse @ out_xy
    return in_x.reshape(shape), in_y.reshape(shape)


def _resample(ccd: CCDData, matrix: Matrix, offset: npt.ArrayLike, shape: tuple[int, int],
              interpolant: str, boundary: str, constant: float) -> CCDData:
    """Return ``ccd`` moved by ``p' = M p + t`` onto an output grid of ``shape``."""
    in_x, in_y = _affine_lookup(matrix, offset, shape)
    wcs = transform_wcs(ccd.wcs, matrix, offset, shape) if ccd.wcs is not None else None
    return _sample(ccd, in_x, in_y, wcs, interpolant, boundary, constant)


def _sample(ccd: CCDData, in_x: npt.NDArray[np.float64], in_y: npt.NDArray[np.float64], wcs: WCS | None,
            interpolant: str, boundary: str, constant: float) -> CCDData:
    """Return a new image whose pixel ``(row, col)`` is ``ccd`` at ``(in_x[row, col], in_y[row, col])``."""
    near_x, near_y = np.rint(in_x), np.rint(in_y)
    whole = np.all(np.abs(in_x - near_x) < _WHOLE_PIXEL) and np.all(np.abs(in_y - near_y) < _WHOLE_PIXEL)
    rows, cols = near_y.astype(np.int64), near_x.astype(np.int64)

    if whole:
        data = _gather(np.asarray(ccd.data), rows, cols, boundary, constant)
        std = None
        if ccd.uncertainty is not None:
            std = _gather(_std_array(ccd), rows, cols, boundary, 0.0).astype(np.float32)
    else:
        order = _SPLINE_ORDER[interpolant]
        mode = _SCIPY_MODE[boundary]
        coordinates = np.stack([in_y, in_x])
        data = ndimage.map_coordinates(np.asarray(ccd.data, dtype=np.float64), coordinates, order=order,
                                       mode=mode, cval=constant).astype(np.float32)
        std = None
        if ccd.uncertainty is not None:
            std = ndimage.map_coordinates(_std_array(ccd).astype(np.float64), coordinates, order=order,
                                          mode=mode, cval=0.0).astype(np.float32)
    mask = None
    if ccd.mask is not None:
        mask = np.asarray(_gather(np.asarray(ccd.mask, bool), rows, cols, boundary, False), dtype=bool)
    return _new_ccd(ccd, data, wcs, mask, std)


def _std_array(ccd: CCDData) -> npt.NDArray[np.float32]:
    unc = ccd.uncertainty
    if not isinstance(unc, StdDevUncertainty):
        unc = unc.represent_as(StdDevUncertainty)
    return np.asarray(unc.array, dtype=np.float32)


def _new_ccd(ccd: CCDData, data: npt.NDArray[np.generic], wcs: WCS | None,
             mask: npt.NDArray[np.bool_] | None, std: npt.NDArray[np.float32] | None) -> CCDData:
    return CCDData(
        data, unit=ccd.unit, meta=ccd.meta.copy() if ccd.meta else None, wcs=wcs, mask=mask,
        uncertainty=StdDevUncertainty(std) if std is not None else None,
    )


# ----- operations --------------------------------------------------------------


def check_crop(shape: Sequence[int], x: int, y: int, width: int, height: int) -> None:
    """Raise ``ValueError`` when the part asked for is empty or not inside an image of ``shape`` (rows, columns)."""
    full_height, full_width = shape
    if width < 1 or height < 1:
        raise ValueError("width and height must be at least 1")
    if x < 0 or y < 0 or x + width > full_width or y + height > full_height:
        raise ValueError(f"crop ({x}, {y}, {width}, {height}) is outside the image ({full_width} x {full_height})")


def crop(ccd: CCDData, x: int, y: int, width: int, height: int) -> CCDData:
    """Return the ``width`` x ``height`` part of ``ccd`` whose first pixel is ``(x, y)``."""
    check_crop(ccd.shape, x, y, width, height)
    rows, cols = slice(y, y + height), slice(x, x + width)
    data = np.asarray(ccd.data)[rows, cols].copy()
    mask = np.asarray(ccd.mask)[rows, cols].copy() if ccd.mask is not None else None
    std = _std_array(ccd)[rows, cols].copy() if ccd.uncertainty is not None else None
    wcs = transform_wcs(ccd.wcs, np.eye(2), (-x, -y), data.shape) if ccd.wcs is not None else None
    return _new_ccd(ccd, data, wcs, mask, std)


def bin_image(ccd: CCDData, factor_x: int, factor_y: int, method: str = "average") -> CCDData:
    """Return ``ccd`` binned by ``factor_x`` x ``factor_y`` pixels (like IRAF ``blkavg``).

    Edge blocks that are not full use the pixels they have. Masked pixels are
    still included; a block is masked if any of its pixels is.
    """
    Checker.choice("method", method, BIN_METHODS)
    if factor_x < 1 or factor_y < 1:
        raise ValueError("bin factors must be at least 1")
    height, width = ccd.shape
    out_shape = (-(-height // factor_y), -(-width // factor_x))
    row_index = np.arange(height) // factor_y
    col_index = np.arange(width) // factor_x
    labels = (row_index[:, None] * out_shape[1] + col_index[None, :]).ravel()
    count = np.bincount(labels, minlength=out_shape[0] * out_shape[1])

    def block_sum(values: npt.NDArray[np.generic]) -> npt.NDArray[np.float64]:
        return np.bincount(labels, weights=np.asarray(values, np.float64).ravel(), minlength=count.size)

    total = block_sum(np.asarray(ccd.data))
    data = (total / count if method == "average" else total).reshape(out_shape).astype(np.float32)
    std = None
    if ccd.uncertainty is not None:
        root = np.sqrt(block_sum(_std_array(ccd).astype(np.float64) ** 2))
        std = (root / count if method == "average" else root).reshape(out_shape).astype(np.float32)
    mask = None
    if ccd.mask is not None:
        mask = (block_sum(np.asarray(ccd.mask, bool)) > 0).reshape(out_shape)
    matrix = np.diag([1 / factor_x, 1 / factor_y])
    offset = (-(factor_x - 1) / (2 * factor_x), -(factor_y - 1) / (2 * factor_y))
    wcs = transform_wcs(ccd.wcs, matrix, offset, out_shape) if ccd.wcs is not None else None
    return _new_ccd(ccd, data, wcs, mask, std)


def shift(ccd: CCDData, x_shift: float, y_shift: float, interpolant: str = "linear",
          boundary: str = "nearest", constant: float = 0.0, match_iraf: bool = False) -> CCDData:
    """Return ``ccd`` moved by ``(x_shift, y_shift)`` pixels; the size stays the same.

    With ``match_iraf=True`` the pixels are computed as IRAF ``imshift`` does
    (see :func:`_interp.imshift`): ``nearest`` and whole-pixel shifts copy
    pixels, other shifts interpolate in float32 with IRAF's interpolants.
    """
    Checker.resampling(interpolant, boundary, match_iraf)
    if match_iraf:
        return _iraf_shift(ccd, x_shift, y_shift, interpolant, boundary, constant)
    return _resample(ccd, np.eye(2), (x_shift, y_shift), ccd.shape, interpolant, boundary, constant)


def _iraf_shift(ccd: CCDData, x_shift: float, y_shift: float, interpolant: str, boundary: str,
                constant: float) -> CCDData:
    """``shift`` with IRAF ``imshift``'s pixel values; the mask follows the nearest pixels, the WCS moves."""
    shape = (int(ccd.shape[0]), int(ccd.shape[1]))
    whole = _interp.whole_shift(x_shift, y_shift, interpolant, shape)
    if whole is not None:
        return _resample(ccd, np.eye(2), whole, shape, "nearest", boundary, constant)
    data = _interp.imshift(np.asarray(ccd.data), x_shift, y_shift, interpolant, boundary, constant)
    std = None
    if ccd.uncertainty is not None:
        std = _interp.imshift(_std_array(ccd), x_shift, y_shift, interpolant, boundary, 0.0)
    mask = None
    if ccd.mask is not None:
        in_x, in_y = _affine_lookup(np.eye(2), (x_shift, y_shift), shape)
        rows, cols = np.rint(in_y).astype(np.int64), np.rint(in_x).astype(np.int64)
        mask = np.asarray(_gather(np.asarray(ccd.mask, bool), rows, cols, boundary, False), dtype=bool)
    wcs = transform_wcs(ccd.wcs, np.eye(2), (x_shift, y_shift), shape) if ccd.wcs is not None else None
    return _new_ccd(ccd, data, wcs, mask, std)


def rotation_matrix(angle: float) -> Matrix:
    """Return the matrix that turns pixel positions ``angle`` degrees counter-clockwise (y up)."""
    angle = float(angle)  # the sine of a small numpy type, such as uint8, has only three digits
    turns = angle / 90
    cos: float
    sin: float
    if turns.is_integer():  # exact for multiples of 90°
        cos, sin = [(1, 0), (0, 1), (-1, 0), (0, -1)][int(turns) % 4]
    else:
        radians = np.deg2rad(angle)
        cos, sin = np.cos(radians), np.sin(radians)
    return np.array([[cos, -sin], [sin, cos]], dtype=np.float64)


def rotate(ccd: CCDData, angle: float, interpolant: str = "linear", boundary: str = "nearest",
           constant: float = 0.0, match_iraf: bool = False) -> CCDData:
    """Return ``ccd`` turned ``angle`` degrees counter-clockwise about its centre (like IRAF ``rotate``).

    The output has the same size as the input. With ``match_iraf=True`` the
    pixels are computed as IRAF ``rotate`` (``geotran``) does, in float32 with
    IRAF's interpolants (see :func:`_interp.geotran`).
    """
    Checker.resampling(interpolant, boundary, match_iraf)
    matrix = rotation_matrix(angle)
    height, width = ccd.shape
    centre = np.array([(width - 1) / 2, (height - 1) / 2])
    offset = centre - matrix @ centre
    if match_iraf:
        shape = (int(height), int(width))
        wcs = transform_wcs(ccd.wcs, matrix, offset, shape) if ccd.wcs is not None else None
        return _iraf_sample(ccd, _interp.rotation_mapping(shape, angle), shape, wcs, interpolant, boundary,
                            constant)
    return _resample(ccd, matrix, offset, ccd.shape, interpolant, boundary, constant)


def _iraf_sample(ccd: CCDData, mapping: _interp.Mapping, shape: tuple[int, int], wcs: WCS | None,
                 interpolant: str, boundary: str, constant: float) -> CCDData:
    """``_sample`` with IRAF ``geotran``'s pixel values; the mask follows the nearest pixels."""
    data = _interp.geotran(np.asarray(ccd.data), mapping, shape, interpolant, boundary, constant)
    std = None
    if ccd.uncertainty is not None:
        std = _interp.geotran(_std_array(ccd), mapping, shape, interpolant, boundary, 0.0)
    mask = None
    if ccd.mask is not None:
        rows, cols = np.indices(shape)
        in_x, in_y = mapping((cols + 1).astype(np.float32), (rows + 1).astype(np.float32))
        near_rows = np.rint(in_y.astype(np.float64) - 1).astype(np.int64)
        near_cols = np.rint(in_x.astype(np.float64) - 1).astype(np.int64)
        mask = np.asarray(_gather(np.asarray(ccd.mask, bool), near_rows, near_cols, boundary, False), dtype=bool)
    return _new_ccd(ccd, data, wcs, mask, std)


Lookup = Callable[[npt.NDArray[np.float64], npt.NDArray[np.float64]],
                  tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]]
"""Takes 0-based output pixel positions and returns the 0-based input positions (float64)."""

Pixels32 = npt.NDArray[np.float32]


def _zero_based(lookup: Lookup) -> _interp.Mapping:
    """Wrap a 0-based float64 output-to-input lookup as a 1-based float32 IRAF mapping."""
    def mapping(x: Pixels32, y: Pixels32) -> tuple[Pixels32, Pixels32]:
        in_x, in_y = lookup(x.astype(np.float64) - 1, y.astype(np.float64) - 1)
        return (in_x + 1).astype(np.float32), (in_y + 1).astype(np.float32)
    return mapping


# ----- alignment ---------------------------------------------------------------


def star_transform(ccd: CCDData, reference: CCDData) -> tuple[Matrix, Matrix]:
    """Return ``(M, t)`` taking pixel positions on ``ccd`` to the same stars on ``reference``.

    Stars are the clean sources of each image (brightest first), matched by
    their pattern (``_matching``); shift, rotation and scale are found.
    Raises :class:`MatchError` when the patterns cannot be matched.
    """
    source, target = _detection.clean_positions(ccd), _detection.clean_positions(reference)
    try:
        found, (matched, _) = _matching.find_transform(source, target, kind="similarity")
    except MatchError as exc:
        raise MatchError(f"cannot align by stars ({exc}; source = image, target = reference); "
                         "try method='wcs' if both images are plate solved") from exc
    matrix, offset = _matching.affine_parts(found)
    logger.info("aligned by %d stars: rotation %.4f deg, scale %.6f, shift (%.3f, %.3f)", len(matched),
                np.rad2deg(found.rotation), found.scale, offset[0], offset[1])
    return matrix, offset


def _same_table(a: DistortionLookupTable | None, b: DistortionLookupTable | None) -> bool:
    if a is None or b is None:
        return a is b
    return bool(np.array_equal(a.data, b.data) and np.array_equal(a.crpix, b.crpix)
                and np.array_equal(a.crval, b.crval) and np.array_equal(a.cdelt, b.cdelt))


def _same_celestial(wcs: WCS, reference_wcs: WCS) -> bool:
    return bool(wcs.to_header_string(relax=True) == reference_wcs.to_header_string(relax=True)
                and all(_same_table(getattr(wcs, name), getattr(reference_wcs, name)) for name in LOOKUP_TABLES))


def _wcs_lookup(wcs: WCS, reference_wcs: WCS,
                shape: tuple[int, int]) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Return the ``(x, y)`` on the image (``wcs``) of every pixel of the reference grid, through RA/Dec.

    Exact for any WCS, distortions included; the two may use different
    celestial frames (the sky positions are converted).
    """
    rows, cols = np.indices(shape, dtype=np.float64)
    return _wcs_points(wcs, reference_wcs, cols, rows)


def _wcs_points(wcs: WCS, reference_wcs: WCS, x: npt.NDArray[np.float64],
                y: npt.NDArray[np.float64]) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Return the ``(x, y)`` on the image (``wcs``) of the 0-based reference pixels ``(x, y)``, through RA/Dec."""
    if _same_celestial(wcs, reference_wcs):
        return x, y
    in_x, in_y = _sky.carry(reference_wcs, wcs, x.ravel(), y.ravel(), quiet=True)
    return in_x.reshape(x.shape), in_y.reshape(y.shape)


def align(ccd: CCDData, reference: CCDData, method: str = "stars", interpolant: str = "linear",
          boundary: str = "nearest", constant: float = 0.0, match_iraf: bool = False) -> CCDData:
    """Return ``ccd`` resampled onto the pixel grid of ``reference`` (same size, same stars at the same pixels).

    ``method="stars"`` matches the star patterns of the two images (shift,
    rotation and scale); ``method="wcs"`` maps every pixel through RA/Dec and
    needs both images plate solved. The result takes the reference's WCS
    (or, by stars with an unsolved reference, the image's own WCS moved).

    With ``match_iraf=True`` the pixels are interpolated as IRAF ``geotran``
    does (see :func:`_interp.geotran`); the transformation itself is still
    found here (IRAF would take it from ``geomap``).
    """
    Checker.resampling(interpolant, boundary, match_iraf)
    Checker.choice("method", method, ALIGN_METHODS)
    shape = (int(reference.shape[0]), int(reference.shape[1]))
    own: WCS | None = None
    if method == "stars":
        matrix, offset = star_transform(ccd, reference)
        inverse, shift = np.linalg.inv(matrix), np.asarray(offset, dtype=np.float64)

        def lookup(x: npt.NDArray[np.float64],
                   y: npt.NDArray[np.float64]) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
            dx, dy = x - shift[0], y - shift[1]
            return inverse[0, 0] * dx + inverse[0, 1] * dy, inverse[1, 0] * dx + inverse[1, 1] * dy

        if reference.wcs is None and ccd.wcs is not None:
            own = transform_wcs(ccd.wcs, matrix, offset, shape)
    else:
        Checker.solved(ccd, "image")
        Checker.solved(reference, "reference")
        image_wcs, reference_wcs = ccd.wcs, reference.wcs

        def lookup(x: npt.NDArray[np.float64],
                   y: npt.NDArray[np.float64]) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
            return _wcs_points(image_wcs, reference_wcs, x, y)

    wcs = own
    if reference.wcs is not None:
        wcs = reference.wcs.deepcopy()
        wcs.pixel_shape = (shape[1], shape[0])
    if match_iraf:
        return _iraf_sample(ccd, _zero_based(lookup), shape, wcs, interpolant, boundary, constant)
    rows, cols = np.indices(shape, dtype=np.float64)
    in_x, in_y = lookup(cols, rows)
    return _sample(ccd, in_x, in_y, wcs, interpolant, boundary, constant)
