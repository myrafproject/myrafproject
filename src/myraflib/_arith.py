"""Image arithmetic: ``+ - * / **`` with a number, an array, an astropy ``Quantity`` or another image.

Results are float32 so integer pixels never overflow or lose decimals.
Masks are combined with OR; uncertainties are propagated as standard
deviations (first-order error propagation, operands assumed independent).
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.nddata import CCDData

from myraflib._ccd import ccd_like, std_of
from myraflib.errors import OperatorError, UnitMismatchError
from myraflib.utils import Checker

type Operand = float | int | npt.NDArray[np.generic] | u.Quantity | CCDData
FloatArray = npt.NDArray[np.float32]


def _split(operand: Operand, shape: tuple[int, ...], unit: u.UnitBase) -> tuple[
        FloatArray, FloatArray | None, npt.NDArray[np.bool_] | None, u.UnitBase]:
    """Return the data, std, mask and unit of an operand; a plain number or array gets ``unit``."""
    if isinstance(operand, CCDData):
        Checker.shape(shape, operand.shape)
        return np.asarray(operand.data, dtype=np.float32), std_of(operand), operand.mask, operand.unit
    if isinstance(operand, u.Quantity):
        # In ``unit`` where it can be (cm for an image in m, percent as a plain number), else in its own.
        quantity = operand.to(unit) if operand.unit.is_equivalent(unit) else operand
        operand, unit = np.asarray(quantity.value), quantity.unit
    array: FloatArray = np.asarray(operand, dtype=np.float32)
    if array.ndim:
        Checker.shape(shape, array.shape)
    return array, None, None, unit


def _combine_std(
    a: FloatArray, sa: FloatArray | None, b: FloatArray, sb: FloatArray | None, result: FloatArray, operator: str
) -> FloatArray | None:
    """Propagate standard deviations through ``a <operator> b``."""
    if sa is None and sb is None:
        return None
    sa_ = np.zeros_like(result) if sa is None else sa
    sb_ = np.zeros_like(result) if sb is None else sb
    with np.errstate(divide="ignore", invalid="ignore"):
        if operator in "+-":
            out = np.hypot(sa_, sb_)
        elif operator == "*":
            out = np.hypot(b * sa_, a * sb_)
        elif operator == "/":
            out = np.hypot(sa_ / b, a * sb_ / b**2)
        else:  # "**": a ** b with b a plain number
            out = np.abs(b * a ** (b - 1) * sa_)
    return np.asarray(np.broadcast_to(out, result.shape), dtype=np.float32)


def imarith(ccd: CCDData, other: Operand, operator: str, reverse: bool = False) -> CCDData:
    """Return ``ccd <operator> other`` (or ``other <operator> ccd`` when ``reverse``)."""
    Checker.operator(operator)
    a, sa, mask_a, unit_a = _split(ccd, ccd.shape, ccd.unit)
    b, sb, mask_b, unit_b = _split(other, ccd.shape, unit_a if operator in "+-" else u.dimensionless_unscaled)
    if reverse:
        a, b, sa, sb, unit_a, unit_b = b, a, sb, sa, unit_b, unit_a

    if operator in "+-":
        if unit_a != unit_b:
            raise UnitMismatchError(f"cannot {'add' if operator == '+' else 'subtract'} {unit_b} and {unit_a}")
        unit = unit_a
    elif operator == "*":
        unit = unit_a * unit_b
    elif operator == "/":
        unit = unit_a / unit_b
    else:
        if isinstance(other, CCDData) or np.ndim(b) or reverse or unit_b != u.dimensionless_unscaled:
            raise OperatorError("'**' supports only an image raised to a plain number")
        unit = unit_a ** float(b)

    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        result = {
            "+": np.add, "-": np.subtract, "*": np.multiply, "/": np.divide, "**": np.power,
        }[operator](a, b).astype(np.float32)
    result = np.asarray(np.broadcast_to(result, ccd.shape), dtype=np.float32)

    std = _combine_std(a, sa, b, sb, result, operator)
    if mask_a is None and mask_b is None:
        mask = None
    else:
        mask = np.zeros(ccd.shape, bool) | (False if mask_a is None else mask_a) | (False if mask_b is None else mask_b)
    return ccd_like(ccd, result, std, unit=unit, mask=mask)
