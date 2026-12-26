"""IRAF's 2-D image interpolants (``math/iminterp``), ported for ``match_iraf=True``.

:func:`fit` prepares a block of pixels for one interpolant, as IRAF's
``msisinit`` + ``msifit`` do (boundary projection for the polynomials, natural
B-spline coefficients for ``spline3``, look-up tables for ``lsinc``), and
:func:`evaluate` returns the interpolated values at given positions, as
``msivector`` does (``ii_bieval.x``).

Positions follow IRAF: 1-based, ``x`` the column and ``y`` the row of the
block given to :func:`fit`. ``drizzle`` takes the four corners of each output
pixel instead of one position. All arithmetic is float32 (IRAF ``real``),
operation by operation in IRAF's order, so results can agree with IRAF's to
the last bit. ``shift`` and ``rotate`` were compared with IRAF 2.18.1, with
``boundary="reflect"`` and every interpolant (``tests/golden``), except ``sinc``
and ``lsinc`` in ``shift``, where this IRAF's ``imshift`` gives wrong pixels.

:func:`imshift` calls them the way IRAF ``imshift`` does (blocks of lines,
margins, boundary extension, grid evaluation); :func:`geotran` the way IRAF
``geotran`` (and so ``rotate``) does (output blocks, point evaluation).

Vectorised over positions, in chunks to keep memory bounded; loops remain only
over the few kernel terms, where IRAF's summation order must be kept.

----------------------------------------------------------------------------
Ported from IRAF (math/iminterp: msifit.x, msisinit.x, ii_bieval.x,
ii_spline2d.x, ii_sinctable.x, ii_greval.x, ii_eval.x; pkg/images/imgeom/src/
t_imshift.x; pkg/images/immatch/src/geometry/t_geotran.x, geotran.x;
https://github.com/iraf-community/iraf).

Copyright(c) 1986 Association of Universities for Research in Astronomy Inc.

Permission to use, copy, modify, and distribute this software and its
documentation is hereby granted without fee, provided that the above copyright
notice appear in all copies and that both that copyright notice and this
permission notice appear in supporting documentation, and that references to
the Association of Universities for Research in Astronomy Inc. (AURA),
the National Optical Astronomy Observatories (NOAO), or the Image Reduction
and Analysis Facility (IRAF) not be used in advertising or publicity
pertaining to distribution of the software without specific, written prior
permission from NOAO.  NOAO makes no representations about the suitability
of this software for any purpose.  It is provided "as is" without express or
implied warranty.

NOAO DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS SOFTWARE, INCLUDING ALL
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS, IN NO EVENT SHALL NOAO
BE LIABLE FOR ANY SPECIAL, INDIRECT OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION
OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN
CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
----------------------------------------------------------------------------
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from myraflib.choices import INTERPOLANTS
from myraflib.utils import Checker

Array = npt.NDArray[np.float32]
Index = npt.NDArray[np.int64]

F32 = np.float32

# im2interpdef.h
NSINC = 15  # sinc half-width: the default kernel is 2 * NSINC + 1 = 31 pixels
NINCR = 20  # lsinc look-up table resolution
DX = DY = F32(0.001)  # sinc: closer than this to a pixel centre returns the pixel
PIXFRAC = 1.0  # drizzle pixel fraction
MIN_PIXFRAC = 0.001
BADVAL = 0.0  # drizzle value where no input pixel overlaps

_HALFPI = F32(1.5707963267948966)  # IRAF's HALFPI is a single-precision constant
_A2, _A4 = F32(-0.49670), F32(0.03705)  # sinc taper coefficients
_ONE, _TWO, _THREE, _HALF = F32(1.0), F32(2.0), F32(3.0), F32(0.5)
_SIXTH, _ONE_120TH = F32(1.0) / F32(6.0), F32(1.0) / F32(120.0)
_CHUNK = 4096  # positions evaluated at once (small enough for the CPU cache: the sinc kernels are faster)

# Per interpolant: offset of the first data point in the coefficient array (rows and
# columns), extra coefficient rows/columns, and the fewest data points per axis.
_FIRST = {"nearest": 0, "linear": 0, "drizzle": 0, "poly3": 1, "poly5": 2, "spline3": 1, "sinc": 0, "lsinc": 0}
_EXTRA = {"nearest": 0, "linear": 1, "drizzle": 1, "poly3": 3, "poly5": 5, "spline3": 3, "sinc": 0, "lsinc": 0}
_MIN_POINTS = {"nearest": 1, "linear": 2, "drizzle": 2, "poly3": 4, "poly5": 6, "spline3": 4, "sinc": 1, "lsinc": 1}


@dataclass(frozen=True)
class Surface:
    """A block of pixels fitted for one interpolant (IRAF's ``msi`` descriptor).

    ``coeff`` is IRAF's coefficient array (data plus boundary projection, or
    B-spline coefficients); the first data point is ``coeff[first, first]``.
    ``nsinc`` is the sinc half-width, ``xtable``/``ytable`` the lsinc look-up
    tables (one row per tabulated offset), ``pixfrac`` the drizzle fractions.
    """

    interpolant: str
    coeff: Array
    first: int
    nsinc: int = 0
    xtable: Array | None = None
    ytable: Array | None = None
    pixfrac: tuple[float, float] = (PIXFRAC, PIXFRAC)
    badval: float = BADVAL

    @property
    def first_point(self) -> int:
        """IRAF's ``MSI_FSTPNT``: flat offset of the first data point."""
        return self.first * self.coeff.shape[1] + self.first

    @property
    def data_shape(self) -> tuple[int, int]:
        rows, cols = self.coeff.shape
        extra = _EXTRA[self.interpolant]
        return rows - extra, cols - extra


# ----- helpers -----------------------------------------------------------------------


def _nint(values: Array) -> Index:
    """IRAF/Fortran ``nint``: round half away from zero (exact for float32 input)."""
    wide = values.astype(np.float64)
    return (np.sign(wide) * np.floor(np.abs(wide) + 0.5)).astype(np.int64)


def _int(values: Array) -> Index:
    """IRAF/Fortran ``int``: truncate toward zero."""
    return np.trunc(values).astype(np.int64)


def _take(surface: Surface, flat_index: Index) -> Array:
    """Return ``coeff`` at 0-based flat indices (IRAF addresses the array as 1-D)."""
    flat = surface.coeff.reshape(-1)
    if flat_index.size and (flat_index.min() < 0 or flat_index.max() >= flat.size):
        raise ValueError("interpolation position outside the fitted block (the block needs a wider margin)")
    return flat[flat_index]


def _f32(values: npt.ArrayLike) -> Array:
    return np.asarray(values, dtype=np.float32)


# ----- fitting (msisinit + msifit) ------------------------------------------------------


def fit(data: npt.ArrayLike, interpolant: str, nsinc: int = 2 * NSINC + 1, nincr: int = NINCR,
        shift: tuple[float, float] | None = None, pixfrac: tuple[float, float] = (PIXFRAC, PIXFRAC),
        badval: float = BADVAL) -> Surface:
    """Return the block ``data`` (rows x columns) fitted for ``interpolant``.

    ``nsinc`` is the full sinc width (odd). For ``lsinc``, ``shift=(dx, dy)``
    makes a one-entry look-up table for that fixed offset (as ``imshift``
    does); otherwise the table has ``nincr + 1`` offsets per axis. ``pixfrac``
    is the drizzle pixel fraction in x and y (clipped to 0.001..1).
    """
    Checker.choice("interpolant", interpolant, INTERPOLANTS)
    block = _f32(data)
    if block.ndim != 2:
        raise ValueError("data must be a 2-D block")
    nypix, nxpix = block.shape
    least = _MIN_POINTS[interpolant]
    if nxpix < least or nypix < least:
        raise ValueError(f"{interpolant} needs at least {least} x {least} data points, got {nxpix} x {nypix}")
    first, extra = _FIRST[interpolant], _EXTRA[interpolant]
    coeff = np.zeros((nypix + extra, nxpix + extra), dtype=np.float32)
    coeff[first:first + nypix, first:first + nxpix] = block
    half = (nsinc - 1) // 2
    if interpolant in ("linear", "drizzle"):
        _project_linear(coeff, nxpix, nypix)
    elif interpolant == "poly3":
        _project_poly3(coeff, nxpix, nypix)
    elif interpolant == "poly5":
        _project_poly5(coeff, nxpix, nypix)
    elif interpolant == "spline3":
        coeff = _spline2d(coeff, nxpix, nypix)
    if interpolant == "lsinc":
        if nincr <= 1 and shift is None:
            raise ValueError("lsinc with a one-entry table (nincr=1) needs shift=(dx, dy)")
        xincr = yincr = nincr
        xshift = yshift = None
        if nincr > 1:
            xincr = yincr = nincr + 1
        elif shift is not None:
            xshift, yshift = shift
        xtable = _sinctable(2 * half + 1, xincr, xshift)
        ytable = _sinctable(2 * half + 1, yincr, yshift)
        return Surface(interpolant, coeff, first, half, xtable, ytable, badval=badval)
    if interpolant == "drizzle":
        fractions = (max(MIN_PIXFRAC, min(pixfrac[0], 1.0)), max(MIN_PIXFRAC, min(pixfrac[1], 1.0)))
        return Surface(interpolant, coeff, first, pixfrac=fractions, badval=badval)
    return Surface(interpolant, coeff, first, half if interpolant == "sinc" else 0, badval=badval)


def _extend(row_a: Array, row_b: Array) -> Array:
    """IRAF ``awsur(a, b, c, n, 2., -1.)``: ``2 a - b``."""
    return _TWO * row_a + F32(-1.0) * row_b


def _project_linear(coeff: Array, nxpix: int, nypix: int) -> None:
    coeff[:nypix, nxpix] = _TWO * coeff[:nypix, nxpix - 1] - coeff[:nypix, nxpix - 2]
    coeff[nypix] = _extend(coeff[nypix - 1], coeff[nypix - 2])


def _project_poly3(coeff: Array, nxpix: int, nypix: int) -> None:
    rows = slice(1, nypix + 1)
    last = nxpix  # last data column
    coeff[rows, 0] = _TWO * coeff[rows, 1] - coeff[rows, 2]
    coeff[rows, last + 1] = _TWO * coeff[rows, last] - coeff[rows, last - 1]
    coeff[rows, last + 2] = _TWO * coeff[rows, last] - coeff[rows, last - 2]
    coeff[0] = _extend(coeff[1], coeff[2])
    end = nypix  # last data row
    coeff[end + 1] = _extend(coeff[end], coeff[end - 1])
    coeff[end + 2] = _extend(coeff[end], coeff[end - 2])


def _project_poly5(coeff: Array, nxpix: int, nypix: int) -> None:
    rows = slice(2, nypix + 2)
    last = nxpix + 1  # last data column
    coeff[rows, 0] = _TWO * coeff[rows, 2] - coeff[rows, 4]
    coeff[rows, 1] = _TWO * coeff[rows, 2] - coeff[rows, 3]
    coeff[rows, last + 1] = _TWO * coeff[rows, last] - coeff[rows, last - 1]
    coeff[rows, last + 2] = _TWO * coeff[rows, last] - coeff[rows, last - 2]
    coeff[rows, last + 3] = _TWO * coeff[rows, last] - coeff[rows, last - 3]
    coeff[0] = _extend(coeff[2], coeff[4])
    coeff[1] = _extend(coeff[2], coeff[3])
    end = nypix + 1  # last data row
    coeff[end + 3] = _extend(coeff[end], coeff[end - 3])
    coeff[end + 2] = _extend(coeff[end], coeff[end - 2])
    coeff[end + 1] = _extend(coeff[end], coeff[end - 1])


def _spline1d(values: Array, npix: int) -> None:
    """IRAF ``ii_spline2d`` for every column of ``values`` (rows = points), in place.

    Natural B-spline coefficients: ``values[0]`` and ``values[npix + 1]`` hold
    the (zero) end points on input.
    """
    diag = np.zeros(npix + 2, dtype=np.float32)  # 1-based: diag[i] is IRAF's Memr[diag+i-1]
    diag[1], diag[2] = F32(-2.0), F32(0.0)
    for i in range(3, npix + 2):
        diag[i] = _ONE / (F32(4.0) - diag[i - 1])
    c = values  # c[i - 1] is IRAF's coeff[j, i]
    c[0] = c[0] / F32(6.0)
    c[1] = (c[1] - c[0]) / F32(6.0)
    for i in range(3, npix + 2):
        c[i - 1] = diag[i] * (c[i - 1] - c[i - 2])
    c[npix + 1] = (((diag[npix] + _TWO) * c[npix] - c[npix - 1]) + c[npix + 1] / F32(6.0)) / (
        _ONE + diag[npix + 1] * (diag[npix] + _TWO))
    for i in range(npix + 1, 2, -1):
        c[i - 1] = c[i - 1] - diag[i] * c[i]
    c[0] = (c[0] + _TWO * c[1]) - c[2]


def _spline2d(coeff: Array, nxpix: int, nypix: int) -> Array:
    """Return the bicubic B-spline coefficients of the data in ``coeff`` (rows, then columns)."""
    rows, cols = coeff.shape
    temp = np.zeros((cols, rows), dtype=np.float32)  # IRAF's transposed work array
    temp[: nxpix + 2] = coeff[:, : nxpix + 2].T
    _spline1d(temp[: nxpix + 2], nxpix)
    out = np.zeros((rows, cols), dtype=np.float32)
    out[: nypix + 2] = temp[:, : nypix + 2].T
    _spline1d(out[: nypix + 2], nypix)
    return out


def _taper_poly(dx2: Array) -> Array:
    """``(1 + a2 dx2 + a4 dx2 dx2) ** 2``, as IRAF evaluates it."""
    poly = (_ONE + _A2 * dx2) + (_A4 * dx2) * dx2
    return poly * poly


def _sinc_const(nsinc: int) -> np.float32:
    ratio = _HALFPI / F32(nsinc)
    return F32(ratio * ratio)


def _sinctable(nconv: int, nincr: int, shift: float | None) -> Array:
    """IRAF ``ii_sinctable``: normalised tapered-sinc weights, one row per tabulated offset."""
    nsinc = (nconv - 1) // 2
    sconst = _sinc_const(nsinc)
    fsign = _ONE if nsinc % 2 == 0 else F32(-1.0)
    if shift is not None:
        offsets = [F32(shift)]
    else:
        offsets = [F32(-0.5) + F32(i) / F32(nincr - 1) for i in range(nincr)]
    table = np.zeros((len(offsets), nconv), dtype=np.float32)
    for row, dx in enumerate(offsets):
        x = (F32(-nsinc) - dx) if shift is not None else (F32(-nsinc) + dx)
        sign, total = fsign, F32(0.0)
        f: np.float32 | Array  # always one number; numpy 2.6 types the last case as an array
        for j in range(1, nconv + 1):
            if shift is not None:
                is_one, is_zero = x == 0, dx == 0
            else:
                edge = F32(0.5) / F32(nincr - 1)
                is_one = bool(-edge <= x < edge)
                is_zero = bool(-edge <= dx < edge)
            if is_one:
                f = _ONE
            elif is_zero:
                f = F32(0.0)
            else:
                dx2 = sconst * F32((j - nsinc - 1) ** 2)
                f = F32((sign / x) * _taper_poly(_f32(dx2))[()])
            table[row, j - 1] = f
            total = F32(total + f)
            x = F32(x + _ONE)
            sign = -sign
        table[row] = table[row] / total
    return table


# ----- evaluation (msivector) ---------------------------------------------------------------


def evaluate(surface: Surface, x: npt.ArrayLike, y: npt.ArrayLike) -> Array:
    """Return the interpolated values at 1-based positions ``(x, y)`` of the fitted block.

    For ``drizzle``, ``x`` and ``y`` have shape ``(n, 4)``: the corners of
    each output pixel, in order around it.
    """
    xs, ys = _f32(x), _f32(y)
    if surface.interpolant == "drizzle":
        if xs.ndim != 2 or xs.shape[1:] != (4,) or ys.shape != xs.shape:
            raise ValueError("drizzle needs the four corners of each pixel: x and y of shape (n, 4)")
    elif xs.shape != ys.shape:
        raise ValueError("x and y must have the same shape")
    shape = xs.shape[:1] if surface.interpolant == "drizzle" else xs.shape
    flat_x = xs.reshape(-1, 4) if surface.interpolant == "drizzle" else xs.reshape(-1)
    flat_y = ys.reshape(-1, 4) if surface.interpolant == "drizzle" else ys.reshape(-1)
    function = _EVALUATORS[surface.interpolant]
    out = np.empty(len(flat_x), dtype=np.float32)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        for start in range(0, len(flat_x), _CHUNK):
            part = slice(start, start + _CHUNK)
            out[part] = function(surface, flat_x[part], flat_y[part])
    return out.reshape(shape)


def _base_index(surface: Surface, nx: Index, ny: Index) -> Index:
    """0-based flat index of IRAF's ``first_point + (ny - 1) * len_coeff + nx``."""
    return surface.first_point + (ny - 1) * surface.coeff.shape[1] + nx - 1


def _nearest(surface: Surface, x: Array, y: Array) -> Array:
    nx, ny = _int(x + _HALF), _int(y + _HALF)
    return _take(surface, _base_index(surface, nx, ny))


def _linear(surface: Surface, x: Array, y: Array) -> Array:
    nx, ny = _int(x), _int(y)
    sx = x - nx.astype(np.float32)
    tx = _ONE - sx
    sy = y - ny.astype(np.float32)
    ty = _ONE - sy
    index = _base_index(surface, nx, ny)
    width = surface.coeff.shape[1]
    # Already float32: _f32 only tells mypy so (numpy's stubs lose the precision).
    return _f32((((tx * ty) * _take(surface, index) + (sx * ty) * _take(surface, index + 1))
                 + (sy * tx) * _take(surface, index + width)) + (sx * sy) * _take(surface, index + width + 1))


def _second_differences(surface: Surface, index: Index) -> tuple[Array, Array, Array, Array]:
    """``c[i]``, ``c[i+1]`` and IRAF's ``cd20``, ``cd21`` for the row starting at ``index``."""
    c_m1, c_0 = _take(surface, index - 1), _take(surface, index)
    c_1, c_2 = _take(surface, index + 1), _take(surface, index + 2)
    cd20 = _SIXTH * ((c_1 - _TWO * c_0) + c_m1)
    cd21 = _SIXTH * ((c_2 - _TWO * c_1) + c_0)
    return c_0, c_1, cd20, cd21


def _poly3(surface: Surface, x: Array, y: Array) -> Array:
    nx, ny = _int(x), _int(y)
    sx = x - nx.astype(np.float32)
    tx = _ONE - sx
    sx2m1, tx2m1 = sx * sx - _ONE, tx * tx - _ONE
    sy = y - ny.astype(np.float32)
    ty = _ONE - sy
    width = surface.coeff.shape[1]
    first_row = _base_index(surface, nx, ny - 1)
    ztemp = []
    for j in range(4):
        c_0, c_1, cd20, cd21 = _second_differences(surface, first_row + j * width)
        ztemp.append(sx * (c_1 + sx2m1 * cd21) + tx * (c_0 + tx2m1 * cd20))
    cd20y = _SIXTH * ((ztemp[2] - _TWO * ztemp[1]) + ztemp[0])
    cd21y = _SIXTH * ((ztemp[3] - _TWO * ztemp[2]) + ztemp[1])
    return sy * (ztemp[2] + (sy * sy - _ONE) * cd21y) + ty * (ztemp[1] + (ty * ty - _ONE) * cd20y)


def _fourth(a: Array, b: Array, c: Array, d: Array, e: Array) -> Array:
    """``1/120 (a - 4 b + 6 c - 4 d + e)`` in IRAF's order."""
    return _ONE_120TH * ((((a - F32(4.0) * b) + F32(6.0) * c) - F32(4.0) * d) + e)


def _poly5(surface: Surface, x: Array, y: Array) -> Array:
    nx, ny = _int(x), _int(y)
    sx = x - nx.astype(np.float32)
    sx2 = sx * sx
    sx2m1, sx2m4 = sx2 - _ONE, sx2 - F32(4.0)
    tx = _ONE - sx
    tx2 = tx * tx
    tx2m1, tx2m4 = tx2 - _ONE, tx2 - F32(4.0)
    sy = y - ny.astype(np.float32)
    sy2 = sy * sy
    ty = _ONE - sy
    ty2 = ty * ty
    width = surface.coeff.shape[1]
    first_row = _base_index(surface, nx, ny - 2)
    ztemp = []
    for j in range(6):
        index = first_row + j * width
        c_m2, c_3 = _take(surface, index - 2), _take(surface, index + 3)
        c_0, c_1, cd20, cd21 = _second_differences(surface, index)
        c_m1, c_2 = _take(surface, index - 1), _take(surface, index + 2)
        cd40 = _fourth(c_m2, c_m1, c_0, c_1, c_2)
        cd41 = _fourth(c_m1, c_0, c_1, c_2, c_3)
        # Already float32: _f32 only tells mypy so, as in _linear.
        ztemp.append(_f32(sx * (c_1 + sx2m1 * (cd21 + sx2m4 * cd41)) + tx * (c_0 + tx2m1 * (cd20 + tx2m4 * cd40))))
    cd20y = _SIXTH * ((ztemp[3] - _TWO * ztemp[2]) + ztemp[1])
    cd21y = _SIXTH * ((ztemp[4] - _TWO * ztemp[3]) + ztemp[2])
    cd40y = _fourth(ztemp[0], ztemp[1], ztemp[2], ztemp[3], ztemp[4])
    cd41y = _fourth(ztemp[1], ztemp[2], ztemp[3], ztemp[4], ztemp[5])
    return (sy * (ztemp[3] + (sy2 - _ONE) * (cd21y + (sy2 - F32(4.0)) * cd41y))
            + ty * (ztemp[2] + (ty2 - _ONE) * (cd20y + (ty2 - F32(4.0)) * cd40y)))


def _bspline_weights(s: Array, t: Array) -> list[Array]:
    return [
        (t * t) * t,
        _ONE + t * (_THREE + t * (_THREE - _THREE * t)),
        _ONE + s * (_THREE + s * (_THREE - _THREE * s)),
        (s * s) * s,
    ]


def _spline3(surface: Surface, x: Array, y: Array) -> Array:
    nx, ny = _int(x), _int(y)
    sx = x - nx.astype(np.float32)
    sy = y - ny.astype(np.float32)
    bx = _bspline_weights(sx, _ONE - sx)
    by = _bspline_weights(sy, _ONE - sy)
    width = surface.coeff.shape[1]
    first_row = _base_index(surface, nx, ny - 1)
    accum = np.zeros(len(x), dtype=np.float32)
    for j in range(4):
        index = first_row + j * width
        total = (((_take(surface, index - 1) * bx[0] + _take(surface, index) * bx[1])
                  + _take(surface, index + 1) * bx[2]) + _take(surface, index + 2) * bx[3])
        accum = accum + total * by[j]
    return accum


def _sinc_window(surface: Surface, nx: Index, ny: Index) -> tuple[list[Index], list[Index]]:
    """Row and column numbers of the kernel, clamped to the block as IRAF's three loops do."""
    rows, cols = surface.data_shape
    nsinc = surface.nsinc
    col_numbers = [np.clip(nx - nsinc + k, 1, cols) for k in range(2 * nsinc + 1)]
    row_numbers = [np.clip(ny - nsinc + j, 1, rows) for j in range(2 * nsinc + 1)]
    return col_numbers, row_numbers


def _sinc_sum(surface: Surface, nx: Index, ny: Index, col_weights: list[Array],
              row_weights: list[Array], table: bool = False) -> Array:
    """``sum_j w_j sum_k w_k coeff[j, k]`` in IRAF's order.

    With ``table=True`` each pixel is multiplied by ``w_k w_j``, as IRAF does
    with its 2-D look-up table; the float32 rounding differs.
    """
    col_numbers, row_numbers = _sinc_window(surface, nx, ny)
    width = surface.coeff.shape[1]
    zfit = np.zeros(len(nx), dtype=np.float32)
    for row_weight, row in zip(row_weights, row_numbers):
        start = surface.first_point + (row - 1) * width - 1
        total = np.zeros(len(nx), dtype=np.float32)
        for col_weight, col in zip(col_weights, col_numbers):
            weight = col_weight * row_weight if table else col_weight
            total = total + weight * _take(surface, start + col)
        zfit = zfit + (total if table else row_weight * total)
    return zfit


def _inside(surface: Surface, nx: Index, ny: Index) -> npt.NDArray[np.bool_]:
    rows, cols = surface.data_shape
    return (nx >= 1) & (nx <= cols) & (ny >= 1) & (ny <= rows)


def _sinc(surface: Surface, x: Array, y: Array) -> Array:
    nsinc = surface.nsinc
    nconv = 2 * nsinc + 1
    sconst = _sinc_const(nsinc)
    sign = _ONE if nsinc % 2 == 0 else F32(-1.0)
    taper = np.zeros(nconv, dtype=np.float32)
    for j in range(-nsinc, nsinc + 1):
        dx2 = (sconst * F32(j)) * F32(j)
        taper[j + nsinc] = sign * _taper_poly(_f32(dx2))[()]
        sign = -sign
    nx, ny = _nint(x), _nint(y)
    inside = _inside(surface, nx, ny)
    nx, ny = np.where(inside, nx, 1), np.where(inside, ny, 1)
    dx = x - nx.astype(np.float32)
    dy = y - ny.astype(np.float32)
    dxn = F32(1 + nsinc) + dx
    dyn = F32(1 + nsinc) + dy
    col_weights, row_weights = [], []
    sumx = np.zeros(len(x), dtype=np.float32)
    sumy = np.zeros(len(x), dtype=np.float32)
    for j in range(1, nconv + 1):
        ax, ay = dxn - F32(j), dyn - F32(j)
        px = np.where(ax == 0, _ONE, np.where(dx == 0, F32(0.0), taper[j - 1] / ax)).astype(np.float32)
        py = np.where(ay == 0, _ONE, np.where(dy == 0, F32(0.0), taper[j - 1] / ay)).astype(np.float32)
        col_weights.append(px)
        row_weights.append(py)
        sumx = sumx + px
        sumy = sumy + py
    zfit = (_sinc_sum(surface, nx, ny, col_weights, row_weights) / sumx) / sumy
    exact = (np.abs(dx) < DX) & (np.abs(dy) < DY)
    zfit = np.where(exact, _take(surface, _base_index(surface, nx, ny)), zfit)
    return np.where(inside, zfit, F32(0.0)).astype(np.float32)


def _lsinc(surface: Surface, x: Array, y: Array) -> Array:
    assert surface.xtable is not None and surface.ytable is not None
    # IRAF's ii_bilsinc also sets the pixel value for positions within DX/DY of a
    # pixel centre, but then overwrites it with the table sum; so does this port.
    xc, yc = _nint(x), _nint(y)
    inside = _inside(surface, xc, yc)
    xc, yc = np.where(inside, xc, 1), np.where(inside, yc, 1)
    dx = np.where(inside, x - xc.astype(np.float32), F32(0.0)).astype(np.float32)  # outside: any valid entry
    dy = np.where(inside, y - yc.astype(np.float32), F32(0.0)).astype(np.float32)
    nxincr, nyincr = len(surface.xtable), len(surface.ytable)
    lutx = np.zeros(len(x), np.int64) if nxincr == 1 else _nint((-dx + _HALF) * F32(nxincr - 1))
    luty = np.zeros(len(x), np.int64) if nyincr == 1 else _nint((-dy + _HALF) * F32(nyincr - 1))
    # IRAF's 2-D table holds fx[k] * fy[j]; multiplying here gives the same float32 values.
    fx = [surface.xtable[lutx, k] for k in range(surface.xtable.shape[1])]
    fy = [surface.ytable[luty, j] for j in range(surface.ytable.shape[1])]
    zfit = _sinc_sum(surface, xc, yc, fx, fy, table=True)
    return np.where(inside, zfit, F32(0.0)).astype(np.float32)


def _drizzle(surface: Surface, x: Array, y: Array) -> Array:
    xfrac, yfrac = F32(surface.pixfrac[0]), F32(surface.pixfrac[1])
    zero = F32(0.0)
    dxfrac = max(zero, min(_ONE, _ONE - xfrac))
    hxfrac = max(zero, min(_HALF, dxfrac / _TWO))
    dhxfrac = max(_HALF, min(_ONE, _ONE - hxfrac))
    dyfrac = max(zero, min(_ONE, _ONE - yfrac))
    hyfrac = max(zero, min(_HALF, dyfrac / _TWO))
    dhyfrac = max(_HALF, min(_ONE, _ONE - hyfrac))
    nearax, nearbx = _nint(x.min(axis=1)), _nint(x.max(axis=1))
    nearay, nearby = _nint(y.min(axis=1)), _nint(y.max(axis=1))
    width = surface.coeff.shape[1]
    accum = np.zeros(len(x), dtype=np.float32)
    waccum = np.zeros(len(x), dtype=np.float32)
    for dj in range(int((nearby - nearay).max(initial=0)) + 1):
        jj = nearay + dj
        py = (y - jj[:, None].astype(np.float32)) + _HALF
        for di in range(int((nearbx - nearax).max(initial=0)) + 1):
            ii = nearax + di
            valid = (jj <= nearby) & (ii <= nearbx)
            px = (x - ii[:, None].astype(np.float32)) + _HALF
            ovlap = np.zeros(len(x), dtype=np.float32)
            for kk in range(4):
                term, skip = _drizzle_edge(px[:, kk], px[:, (kk + 1) % 4], py[:, kk], py[:, (kk + 1) % 4],
                                           hxfrac, dhxfrac, yfrac, dyfrac, hyfrac, dhyfrac)
                ovlap = np.where(skip, ovlap, ovlap + term).astype(np.float32)
            index = np.where(valid, surface.first_point + (jj - 1) * width + ii - 1, surface.first_point)
            accum = np.where(valid, accum + _take(surface, index) * ovlap, accum).astype(np.float32)
            waccum = np.where(valid, waccum + ovlap, waccum).astype(np.float32)
    return np.where(waccum == 0, F32(surface.badval), accum / waccum).astype(np.float32)


def _drizzle_edge(x1: Array, x2: Array, y1: Array, y2: Array, hxfrac: np.float32, dhxfrac: np.float32,
                  yfrac: np.float32, dyfrac: np.float32, hyfrac: np.float32,
                  dhyfrac: np.float32) -> tuple[Array, npt.NDArray[np.bool_]]:
    """One edge of IRAF's ``ii_bidriz`` overlap sum: its signed area term, and where IRAF skips it."""
    dx = x2 - x1
    skip = dx == 0
    xmin = np.where(x1 < x2, x1, x2)
    xmax = np.where(x1 < x2, x2, x1)
    skip |= (xmin >= dhxfrac) | (xmax <= hxfrac)
    xmin = np.maximum(xmin, hxfrac)
    xmax = np.minimum(xmax, dhxfrac)
    negdx = dx < 0
    m = (y2 - y1) / dx
    c = y1 - m * x1
    ymin = m * xmin + c
    ymax = m * xmax + c
    skip |= (ymin <= hyfrac) & (ymax <= hyfrac)
    low_min, low_max = ymin < hyfrac, ymax < hyfrac
    xmin = np.where(low_min, (hyfrac - c) / m, xmin)
    ymin = np.where(low_min, hyfrac, ymin)
    xmax = np.where(low_max, (hyfrac - c) / m, xmax)
    ymax = np.where(low_max, hyfrac, ymax)
    top = (ymin >= dhyfrac) & (ymax >= dhyfrac)
    middle = ~top & (ymin <= dhyfrac) & (ymax <= dhyfrac)
    top_term = np.where(negdx, (xmin - xmax) * yfrac, (xmax - xmin) * yfrac)
    middle_term = np.where(negdx, (_HALF * (xmin - xmax)) * ((ymax + ymin) - dyfrac),
                           (_HALF * (xmax - xmin)) * ((ymax + ymin) - dyfrac))
    xtop = (dhyfrac - c) / m
    rising = ((_HALF * (xtop - xmin)) * ((ymin + _ONE) - _THREE * hyfrac)) + (xmax - xtop) * yfrac
    falling = ((_HALF * (xmax - xtop)) * ((ymax + _ONE) - _THREE * hyfrac)) + (xtop - xmin) * yfrac
    mixed = np.where(ymin < dhyfrac, rising, falling)
    mixed_term = np.where(negdx, -mixed, mixed)
    term = np.where(top, top_term, np.where(middle, middle_term, mixed_term)).astype(np.float32)
    return term, skip


_EVALUATORS = {
    "nearest": _nearest, "linear": _linear, "poly3": _poly3, "poly5": _poly5, "spline3": _spline3,
    "sinc": _sinc, "lsinc": _lsinc, "drizzle": _drizzle,
}


# ----- grid evaluation (msigrid, ii_greval.x) -------------------------------------------------
#
# imshift evaluates on a grid: every output row has the same x positions. IRAF's grid
# routines interpolate along x for each input row needed, then combine rows along y,
# with their own arithmetic (e.g. "/ 6." where the point routines use "* (1./6.)").


def _grid_index(surface: Surface, rows: Index, nx: Index) -> Index:
    """0-based flat indices of ``coeff`` at 1-based data ``rows`` x columns ``nx``."""
    return surface.first_point + (rows[:, None] - 1) * surface.coeff.shape[1] + nx[None, :] - 1


def _grid_linear(surface: Surface, x: Array, y: Array) -> Array:
    nx = _int(x)
    sx = x - nx.astype(np.float32)
    tx = _ONE - sx
    nymin = int(_int(y[:1])[0])
    rows = np.arange(nymin, int(_int(y[-1:])[0]) + 2)
    index = _grid_index(surface, rows, nx)
    work = tx * _take(surface, index) + sx * _take(surface, index + 1)
    ny = _int(y)
    sy = (y - ny.astype(np.float32))[:, None]
    ty = _ONE - sy
    line = ny - nymin
    return ty * work[line] + sy * work[line + 1]


def _grid_poly3(surface: Surface, x: Array, y: Array) -> Array:
    nx = _int(x)
    sx = x - nx.astype(np.float32)
    sx2m1 = sx * sx - _ONE
    tx = _ONE - sx
    tx2m1 = tx * tx - _ONE
    nymin = int(_int(y[:1])[0]) - 1
    rows = np.arange(nymin, int(_int(y[-1:])[0]) + 3)
    index = _grid_index(surface, rows, nx)
    c_m1, c_0 = _take(surface, index - 1), _take(surface, index)
    c_1, c_2 = _take(surface, index + 1), _take(surface, index + 2)
    cd20x = ((c_1 - _TWO * c_0) + c_m1) / F32(6.0)
    cd21x = ((c_2 - _TWO * c_1) + c_0) / F32(6.0)
    work = sx * (c_1 + sx2m1 * cd21x) + tx * (c_0 + tx2m1 * cd20x)
    ny = _int(y)
    sy = (y - ny.astype(np.float32))[:, None]
    ty = _ONE - sy
    sy2m1, ty2m1 = sy * sy - _ONE, ty * ty - _ONE
    line = ny - nymin
    w_m1, w_0, w_1, w_2 = work[line - 1], work[line], work[line + 1], work[line + 2]
    cd20y = ((w_1 - _TWO * w_0) + w_m1) / F32(6.0)
    cd21y = ((w_2 - _TWO * w_1) + w_0) / F32(6.0)
    return sy * (w_1 + sy2m1 * cd21y) + ty * (w_0 + ty2m1 * cd20y)


def _fourth_grid(a: Array, b: Array, c: Array, d: Array, e: Array) -> Array:
    """``(a - 4 b + 6 c - 4 d + e) / 120.`` in IRAF's grid order."""
    return ((((a - F32(4.0) * b) + F32(6.0) * c) - F32(4.0) * d) + e) / F32(120.0)


def _grid_poly5(surface: Surface, x: Array, y: Array) -> Array:
    nx = _int(x)
    sx = x - nx.astype(np.float32)
    sx2m1 = sx * sx - _ONE
    sx2m4 = sx2m1 - _THREE
    tx = _ONE - sx
    tx2m1 = tx * tx - _ONE
    tx2m4 = tx2m1 - _THREE
    nymin = int(_int(y[:1])[0]) - 2
    rows = np.arange(nymin, int(_int(y[-1:])[0]) + 4)
    index = _grid_index(surface, rows, nx)
    c = {k: _take(surface, index + k) for k in range(-2, 4)}
    cd20x = ((c[1] - _TWO * c[0]) + c[-1]) / F32(6.0)
    cd21x = ((c[2] - _TWO * c[1]) + c[0]) / F32(6.0)
    cd40x = _fourth_grid(c[-2], c[-1], c[0], c[1], c[2])
    cd41x = _fourth_grid(c[-1], c[0], c[1], c[2], c[3])
    work = (sx * (c[1] + sx2m1 * (cd21x + sx2m4 * cd41x))
            + tx * (c[0] + tx2m1 * (cd20x + tx2m4 * cd40x)))
    ny = _int(y)
    sy = (y - ny.astype(np.float32))[:, None]
    sy2m1 = sy * sy - _ONE
    sy2m4 = sy2m1 - _THREE
    ty = _ONE - sy
    ty2m1 = ty * ty - _ONE
    ty2m4 = ty2m1 - _THREE
    line = ny - nymin
    w = {k: work[line + k] for k in range(-2, 4)}
    cd20y = ((w[1] - _TWO * w[0]) + w[-1]) / F32(6.0)
    cd21y = ((w[2] - _TWO * w[1]) + w[0]) / F32(6.0)
    cd40y = _fourth_grid(w[-2], w[-1], w[0], w[1], w[2])
    cd41y = _fourth_grid(w[-1], w[0], w[1], w[2], w[3])
    return (sy * (w[1] + sy2m1 * (cd21y + sy2m4 * cd41y))
            + ty * (w[0] + ty2m1 * (cd20y + ty2m4 * cd40y)))


def _grid_spline3(surface: Surface, x: Array, y: Array) -> Array:
    nx = _int(x)
    sx = x - nx.astype(np.float32)
    tx = _ONE - sx
    sx3, tx3 = (sx * sx) * sx, (tx * tx) * tx
    bsx = _ONE + sx * (_THREE + sx * (_THREE - _THREE * sx))
    btx = _ONE + tx * (_THREE + tx * (_THREE - _THREE * tx))
    nymin = int(_int(y[:1])[0]) - 1
    rows = np.arange(nymin, int(_int(y[-1:])[0]) + 3)
    index = _grid_index(surface, rows, nx)
    work = (((tx3 * _take(surface, index - 1) + btx * _take(surface, index))
             + bsx * _take(surface, index + 1)) + sx3 * _take(surface, index + 2))
    ny = _int(y)
    sy = (y - ny.astype(np.float32))[:, None]
    ty = _ONE - sy
    sy3, ty3 = (sy * sy) * sy, (ty * ty) * ty
    bsy = _ONE + sy * (_THREE + sy * (_THREE - _THREE * sy))
    bty = _ONE + ty * (_THREE + ty * (_THREE - _THREE * ty))
    line = ny - nymin
    return ((ty3 * work[line - 1] + bty * work[line]) + bsy * work[line + 1]) + sy3 * work[line + 2]


def _grid_lsinc(surface: Surface, x: Array, y: Array) -> Array:
    """IRAF ``ii_grlsinc``: the point routine, row by row (each position is independent)."""
    grid_y, grid_x = np.meshgrid(y, x, indexing="ij")
    return _lsinc(surface, grid_x.ravel(), grid_y.ravel()).reshape(len(y), len(x))


def _segments(lo: Array, hi: Array) -> tuple[Array, Array, Index, Index]:
    """``(a, b, neara, nearb)`` of IRAF's 1-D drizzle intervals: ends sorted, nearest pixels by ``int(v + 0.5)``."""
    a, b = np.minimum(lo, hi), np.maximum(lo, hi)
    return a, b, _int(a + _HALF), _int(b + _HALF)


def _drizzle_x(values: Array, lo: Array, hi: Array, pixfrac: np.float32, badval: np.float32) -> Array:
    """IRAF ``ii_driz1`` / ``ii_driz`` on each row of ``values`` (columns are 1-based pixels)."""
    xa, xb, neara, nearb = _segments(lo, hi)
    span = int((nearb - neara).max(initial=0))

    def at(k: Index) -> Array:
        return values[:, np.clip(k, 1, values.shape[1]) - 1]

    same = neara == nearb
    accum: Array
    waccum: Array
    if pixfrac >= _ONE:
        deltaxa = xa - neara.astype(np.float32)
        deltaxb = xb - nearb.astype(np.float32)
        first = np.where(same, deltaxb - deltaxa, _HALF - deltaxa).astype(np.float32)
        accum = first * at(neara)
        waccum = np.broadcast_to(first, (values.shape[0], len(xa))).astype(np.float32)
        for m in range(1, span):
            inner = ~same & (neara + m <= nearb - 1)
            accum = np.where(inner, accum + at(neara + m), accum)
            waccum = np.where(inner, waccum + _ONE, waccum)
        last = deltaxb + _HALF
        accum = np.where(same, accum, accum + last * at(nearb))
        waccum = np.where(same, waccum, waccum + last)
    else:
        half = pixfrac / _TWO
        lo_edge = np.maximum(xa, neara.astype(np.float32) - half)
        first = np.where(same, np.minimum(xb, nearb.astype(np.float32) + half) - lo_edge,
                         (neara.astype(np.float32) + half) - lo_edge).astype(np.float32)
        use = first > 0
        accum = np.where(use, first * at(neara), F32(0.0)).astype(np.float32)
        waccum = np.broadcast_to(np.where(use, first, F32(0.0)), accum.shape).astype(np.float32)
        for m in range(1, span):
            inner = ~same & (neara + m <= nearb - 1)
            accum = np.where(inner, accum + pixfrac * at(neara + m), accum)
            waccum = np.where(inner, waccum + pixfrac, waccum)
        last = np.minimum(xb, nearb.astype(np.float32) + half) - (nearb.astype(np.float32) - half)
        add = ~same & (last > 0)
        accum = np.where(add, accum + last * at(nearb), accum)
        waccum = np.where(add, waccum + last, waccum)
    with np.errstate(divide="ignore", invalid="ignore"):  # empty intervals take badval
        return np.where(waccum == 0, badval, accum / waccum).astype(np.float32)


def _grid_drizzle(surface: Surface, x: Array, y: Array) -> Array:
    """IRAF ``ii_grdriz``: ``x`` and ``y`` are (start, stop) pairs, shape (n, 2)."""
    xfrac, yfrac = F32(surface.pixfrac[0]), F32(surface.pixfrac[1])
    badval = F32(surface.badval)
    nylmin = int(_int(np.minimum(y[:1, 0], y[:1, 1]) + _HALF)[0])
    nylmax = int(_int(np.maximum(y[-1:, 0], y[-1:, 1]) + _HALF)[0])
    rows = np.arange(nylmin, nylmax + 1)
    columns = np.arange(1, surface.coeff.shape[1] + 1)
    data = _take(surface, _grid_index(surface, rows, columns))
    work = _drizzle_x(data, x[:, 0], x[:, 1], xfrac, badval)  # (rows, output columns)
    ya, yb, neara, nearb = _segments(y[:, 0], y[:, 1])
    half = yfrac / _TWO

    def at(k: Index) -> Array:
        return work[np.clip(k - nylmin, 0, len(rows) - 1)]

    same = (neara == nearb)[:, None]
    near_a, near_b = neara.astype(np.float32)[:, None], nearb.astype(np.float32)[:, None]
    ya, yb = ya[:, None], yb[:, None]
    first = np.where(same, np.minimum(yb, near_b + half) - np.maximum(ya, near_a - half),
                     (near_a + half) - np.maximum(ya, near_a - half)).astype(np.float32)
    use = first > 0
    accum = np.where(use, first * at(neara), F32(0.0)).astype(np.float32)
    waccum = np.broadcast_to(np.where(use, first, F32(0.0)), accum.shape).astype(np.float32)
    for m in range(1, int((nearb - neara).max(initial=0))):
        inner = ~same & (neara + m <= nearb - 1)[:, None]
        accum = np.where(inner, accum + yfrac * at(neara + m), accum)
        waccum = np.where(inner, waccum + yfrac, waccum)
    last = np.minimum(yb, near_b + half) - (near_b - half)
    add = ~same & (last > 0)
    accum = np.where(add, accum + last * at(nearb), accum)
    waccum = np.where(add, waccum + last, waccum)
    with np.errstate(divide="ignore", invalid="ignore"):  # empty intervals give 0
        return np.where(waccum <= 0, F32(0.0), accum / waccum).astype(np.float32)


_GRID_EVALUATORS = {
    "linear": _grid_linear, "poly3": _grid_poly3, "poly5": _grid_poly5, "spline3": _grid_spline3,
    "lsinc": _grid_lsinc, "drizzle": _grid_drizzle,
}


# ----- imshift (pkg/images/imgeom/src/t_imshift.x) -------------------------------------------------

_NYOUT = 16  # output lines computed per block
_NMARGIN = 3  # input margin around a block
_NMARGIN_SPLINE3 = 16


def _fp_equal(a: float, b: float) -> bool:
    """IRAF ``fp_equald``: equal, or equal to 32 epsilons after normalising to 1 <= |v| < 10."""
    if a == b:
        return True
    if a == 0 or b == 0:
        return False
    ea, eb = math.floor(math.log10(abs(a))), math.floor(math.log10(abs(b)))
    if ea != eb:
        return False
    return 1.0 + abs(a / 10.0 ** ea - b / 10.0 ** eb) <= 1.0 + 32 * sys.float_info.epsilon


def _nint_double(value: float) -> int:
    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def whole_shift(x_shift: float, y_shift: float, interpolant: str, shape: tuple[int, ...]) -> tuple[int, int] | None:
    """Return the whole-pixel shift IRAF ``imshift`` copies pixels with, or None if it interpolates.

    ``nearest`` always copies, shifted by the nearest whole pixels; other
    interpolants copy when both shifts are whole numbers.
    """
    Checker.shift_bounds(x_shift, y_shift, shape)
    if interpolant == "nearest":
        return _nint_double(x_shift), _nint_double(y_shift)
    if _fp_equal(x_shift, float(int(x_shift))) and _fp_equal(y_shift, float(int(y_shift))):
        return int(x_shift), int(y_shift)
    return None


def boundary_index(index: npt.NDArray[np.int64], size: int, boundary: str) -> npt.NDArray[np.int64]:
    """Return whole-pixel indices outside ``0..size-1`` moved back inside, as the boundary mode says.

    ``wrap`` wraps around, ``reflect`` mirrors about the edge pixel, and
    ``nearest`` (also used for ``constant``, whose pixels are filled
    afterwards) takes the closest edge pixel.
    """
    if boundary == "wrap":
        return np.mod(index, size)
    if boundary == "reflect":
        if size == 1:
            return np.zeros_like(index)
        period = 2 * (size - 1)
        folded = np.mod(index, period)
        return np.where(folded < size, folded, period - folded)
    return np.clip(index, 0, size - 1)


def _subraster(data: Array, col1: int, col2: int, line1: int, line2: int, boundary: str,
               constant: float) -> Array:
    """IRAF ``imgs2r`` with boundary extension: 1-based inclusive columns and lines, float32."""
    nlines, ncols = data.shape
    rows = np.arange(line1 - 1, line2)
    cols = np.arange(col1 - 1, col2)
    block = data[boundary_index(rows, nlines, boundary)[:, None],
                 boundary_index(cols, ncols, boundary)[None, :]].astype(np.float32)
    if boundary == "constant":
        outside = ((rows < 0) | (rows >= nlines))[:, None] | ((cols < 0) | (cols >= ncols))[None, :]
        block[outside] = F32(constant)
    return block


def imshift(data: npt.ArrayLike, x_shift: float, y_shift: float, interpolant: str, boundary: str,
            constant: float = 0.0) -> Array:
    """Return ``data`` moved by a fractional shift exactly as IRAF ``imshift`` does (``ish_gshiftxy``).

    Output lines are made in blocks of 16; each block's input lines and
    columns, with a margin and the boundary extension, are fitted and then
    evaluated on the shifted grid. ``sinc`` and ``lsinc`` use a one-entry
    sinc table for the shift's fraction; IRAF 2.18.1 makes that table for a
    wrong fraction (a double passed as a real), which is not copied here.
    Whole-pixel shifts (see :func:`whole_shift`) are copies and do not come
    here. Returns float32.
    """
    image = np.asarray(data)
    nlines, ncols = image.shape
    Checker.shift_bounds(x_shift, y_shift, image.shape)
    if interpolant == "nearest":
        raise ValueError("imshift copies pixels for nearest; use whole_shift")
    if boundary == "wrap":
        xshft, yshft = math.fmod(x_shift, float(ncols)), math.fmod(y_shift, float(nlines))
    else:
        xshft, yshft = float(x_shift), float(y_shift)
    dx = abs(xshft - int(xshft))
    deltax = 0.0 if _fp_equal(dx, 0.0) else (1.0 - dx if xshft > 0 else dx)
    dy = abs(yshft - int(yshft))
    deltay = 0.0 if _fp_equal(dy, 0.0) else (1.0 - dy if yshft > 0 else dy)

    if interpolant in ("sinc", "lsinc"):
        kind, margin = "lsinc", NSINC
        table_shift = (float(F32(deltax - _nint_double(deltax))), float(F32(deltay - _nint_double(deltay))))
    else:
        kind, margin = interpolant, _NMARGIN_SPLINE3 if interpolant == "spline3" else _NMARGIN
        table_shift = None
    deltax += margin
    deltay += margin
    columns = np.arange(1, ncols + 1, dtype=np.float64)
    lines = np.arange(1, _NYOUT + 1, dtype=np.float64)
    x: Array
    y: Array
    if kind == "drizzle":
        x = np.stack([columns + deltax - 0.5, columns + deltax + 0.5], axis=1).astype(np.float32)
        y = np.stack([lines + deltay - 0.5, lines + deltay + 0.5], axis=1).astype(np.float32)
    else:
        x = (columns + deltax).astype(np.float32)
        y = (lines + deltay).astype(np.float32)

    cx = 1.0 - margin - xshft
    cin1 = int(cx) - 1 if cx <= 0 and dx != 0 else int(cx)
    cin2 = int(ncols - xshft + margin + 1)
    out = np.empty((nlines, ncols), dtype=np.float32)
    grid = _GRID_EVALUATORS[kind]
    for lout1 in range(1, nlines + 1, _NYOUT):
        lout2 = min(lout1 + _NYOUT - 1, nlines)
        nyout = lout2 - lout1 + 1
        ly = lout1 - margin - yshft
        lin1 = int(ly) - 1 if ly <= 0 and dy != 0 else int(ly)
        lin2 = int(lout2 - yshft + margin + 1)
        block = _subraster(image, cin1, cin2, lin1, lin2, boundary, constant)
        if kind == "lsinc":
            surface = fit(block, "lsinc", nincr=1, shift=table_shift)
        else:
            surface = fit(block, kind)
        with np.errstate(divide="ignore", invalid="ignore"):
            out[lout1 - 1:lout2] = grid(surface, x, y[:nyout])
    return out


# ----- geotran (pkg/images/immatch/src/geometry: t_geotran.x, geotran.x) ------------------------
#
# IRAF ``rotate`` is ``geotran`` with a linear surface and no database. geotran
# works per output block (512 x 512): it maps the block's pixel centres to the
# input image, fits the input subraster they fall in (plus a margin) and
# evaluates the interpolant point by point (msivector, not msigrid).

Mapping = Callable[[Array, Array], tuple[Array, Array]]
"""Takes 1-based output pixel positions (float32) and returns the 1-based input positions (float32)."""

_RADIAN = 57.295779513082320877  # hlib/math.h
_GEO_BLOCK = 512  # rotate's nxblock, nyblock


def rotation_mapping(shape: tuple[int, ...], angle: float) -> Mapping:
    """Return IRAF ``rotate``'s output-to-input mapping for an image of ``shape``, in its float32 arithmetic.

    ``geo_format`` / ``geo_rotmagr`` / ``geo_shift``: the rotation is about the
    image centre ``((n + 1) / 2)`` with unit scale, and the surfaces are
    evaluated as ``c1 + x c2 + y c3`` (``gsvector``). ``cos`` and ``sin`` are
    single precision in IRAF; here they are the correctly rounded values.
    """
    nlines, ncols = shape
    rotation = F32(float(F32(angle)) / _RADIAN)  # DEGTORAD on a real, stored as real
    cos, sin = F32(math.cos(float(rotation))), F32(math.sin(float(rotation)))
    x_coeff = [F32(0.0), cos, sin]  # x_in = c1 + c2 x + c3 y
    y_coeff = [F32(0.0), -sin, cos]
    x_out = (F32(ncols) + _ONE) / _TWO  # (xmax + xmin) / 2
    y_out = (F32(nlines) + _ONE) / _TWO
    x_in = (F32(ncols) + _ONE) / _TWO  # (real (IM_LEN) + 1.) / 2.
    y_in = (F32(nlines) + _ONE) / _TWO
    x_coeff[0] = x_coeff[0] + (x_in - ((x_coeff[0] + x_coeff[1] * x_out) + x_coeff[2] * y_out))
    y_coeff[0] = y_coeff[0] + (y_in - ((y_coeff[0] + y_coeff[1] * x_out) + y_coeff[2] * y_out))

    def mapping(x: Array, y: Array) -> tuple[Array, Array]:
        return ((x_coeff[0] + x * x_coeff[1]) + y * x_coeff[2],
                (y_coeff[0] + x * y_coeff[1]) + y * y_coeff[2])

    return mapping


def _geo_margin(mapping: Mapping, interpolant: str, shape: tuple[int, int]) -> int:
    """IRAF ``geo_margset``: the input margin around each block's subraster."""
    if interpolant == "spline3":
        return _NMARGIN_SPLINE3
    if interpolant in ("sinc", "lsinc"):
        return 2 * NSINC + 1
    if interpolant != "drizzle":
        return _NMARGIN
    nlines, ncols = shape
    x_lo, x_hi, y_lo, y_hi = _ONE, F32(ncols), _ONE, F32(nlines)
    x_mid, y_mid = (x_lo + x_hi) / _TWO, (y_lo + y_hi) / _TWO

    def distance(a: tuple[np.float32, np.float32], b: tuple[np.float32, np.float32], n: int) -> int:
        ax, ay = mapping(_f32([a[0]]), _f32([a[1]]))
        bx, by = mapping(_f32([b[0]]), _f32([b[1]]))
        return int(np.sqrt((ax - bx) ** 2 + (ay - by) ** 2)[0] / F32(n))

    return max(_NMARGIN,
               distance((x_lo, y_lo), (x_hi, y_lo), ncols), distance((x_hi, y_hi), (x_hi, y_lo), nlines),
               distance((x_hi, y_hi), (x_lo, y_hi), ncols), distance((x_lo, y_lo), (x_lo, y_hi), nlines),
               distance((x_lo, y_mid), (x_hi, y_mid), ncols), distance((x_mid, y_lo), (x_mid, y_hi), nlines))


def _geo_limits(mapping: Mapping, x_ref: Array, y_ref: Array) -> tuple[float, float, float, float]:
    """IRAF ``geo_minmax``: input limits from the block's first and last lines and its end columns."""
    xs, ys = [], []
    for row in sorted({0, len(y_ref) - 1}):
        x_in, y_in = mapping(x_ref, np.full_like(x_ref, y_ref[row]))
        xs.append(x_in)
        ys.append(y_in)
    ends = x_ref[[0, -1]]
    for row in range(1, len(y_ref) - 1):
        x_in, y_in = mapping(ends, np.full_like(ends, y_ref[row]))
        xs.append(x_in)
        ys.append(y_in)
    all_x, all_y = np.concatenate(xs), np.concatenate(ys)
    return float(all_x.min()), float(all_x.max()), float(all_y.min()), float(all_y.max())


def _first_pixel(low: float, margin: int) -> int:
    first = int(low) - margin  # int() truncates, as SPP's int
    return first - 1 if first <= 0 else first


def _corners(start: int, stop: int, size: int) -> tuple[Array, Array]:
    """IRAF ``geo_ref`` (GT_FOUR, unit scale): pixel edges ``i - 0.5`` and ``i + 0.5``, kept inside 1..size."""
    i = np.arange(start, stop + 1).astype(np.float32)
    low = np.clip(_ONE + (i - F32(1.5)), _ONE, F32(size))
    high = np.clip(_ONE + (i - _HALF), _ONE, F32(size))
    return low.astype(np.float32), high.astype(np.float32)


def geotran(data: npt.ArrayLike, mapping: Mapping, shape: tuple[int, int], interpolant: str, boundary: str,
            constant: float = 0.0, block: int = _GEO_BLOCK) -> Array:
    """Return an image of ``shape`` whose pixels are ``data`` sampled at ``mapping`` exactly as IRAF ``geotran`` does.

    ``mapping`` takes 1-based output positions and gives 1-based input
    positions (see :func:`rotation_mapping`). Output blocks of ``block``
    pixels square each fit their own input subraster with the boundary
    extension; ``drizzle`` maps each output pixel's four corners. Uses
    IRAF's default sinc widths and ``pixfrac``. Returns float32.
    """
    image = np.asarray(data)
    nlines, ncols = shape
    x_ref = np.arange(1, ncols + 1).astype(np.float32)  # geo_ref (GT_ONE, unit scale)
    y_ref = np.arange(1, nlines + 1).astype(np.float32)
    margin = _geo_margin(mapping, interpolant, shape)
    out = np.empty(shape, dtype=np.float32)
    for l1 in range(1, nlines + 1, block):
        l2 = min(l1 + block - 1, nlines)
        for c1 in range(1, ncols + 1, block):
            c2 = min(c1 + block - 1, ncols)
            x_lo, x_hi, y_lo, y_hi = _geo_limits(mapping, x_ref[c1 - 1:c2], y_ref[l1 - 1:l2])
            imc1, iml1 = _first_pixel(x_lo, margin), _first_pixel(y_lo, margin)
            imc2 = int(_nint(_f32([x_hi]))[0]) + margin + 1
            iml2 = int(_nint(_f32([y_hi]))[0]) + margin + 1
            surface = fit(_subraster(image, imc1, imc2, iml1, iml2, boundary, constant), interpolant)
            if interpolant == "drizzle":
                xa, xb = _corners(c1, c2, ncols)
                ya, yb = _corners(l1, l2, nlines)
                corner_x = np.broadcast_to(np.stack([xa, xb, xb, xa], axis=1), (l2 - l1 + 1, c2 - c1 + 1, 4))
                corner_y = np.broadcast_to(np.stack([ya, ya, yb, yb], axis=1)[:, None, :], corner_x.shape)
                x_in, y_in = mapping(corner_x, corner_y)
            else:
                grid_y, grid_x = np.meshgrid(y_ref[l1 - 1:l2], x_ref[c1 - 1:c2], indexing="ij")
                x_in, y_in = mapping(grid_x, grid_y)
            if imc1 != 1:
                x_in = x_in + F32(1 - imc1)
            if iml1 != 1:
                y_in = y_in + F32(1 - iml1)
            if interpolant == "drizzle":
                values = evaluate(surface, x_in.reshape(-1, 4), y_in.reshape(-1, 4))
            else:
                values = evaluate(surface, x_in, y_in)
            out[l1 - 1:l2, c1 - 1:c2] = values.reshape(l2 - l1 + 1, c2 - c1 + 1)
    return out
