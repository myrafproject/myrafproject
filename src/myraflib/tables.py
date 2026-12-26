"""Result tables for programs that show, print or read them, as the command line and the window do.

MYRaf's results are astropy tables with columns of quantities, sky positions and times,
and header values of any type. The functions here return what is simpler to write:
:func:`plain_table` columns of numbers and text, and :func:`json_value` one cell for JSON.
The others are about the columns that hold pixel positions.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from myraflib.choices import IRAF_TIMING_KEYS, TIMING_KEYS

if TYPE_CHECKING:
    from astropy.table import QTable

    from myraflib._timing import Timing

POSITION_COLUMNS = (("x_centroid", "y_centroid"), ("x", "y"), ("xcentroid", "ycentroid"))


def read_table(path: str | Path) -> QTable:
    """Return the table in ``path`` (ECSV, CSV, FITS, VOTable, or any ASCII table astropy reads)."""
    from astropy.table import QTable

    file = Path(path).expanduser()
    if not file.is_file():
        raise FileNotFoundError(f"no such file: {path}")
    try:
        return QTable.read(file)
    except Exception:  # astropy cannot tell the format from the name: try ASCII
        return QTable.read(file, format="ascii")


def plain_table(table: Any) -> Any:
    """Return a copy of ``table`` with plain columns only, ready to print or write as CSV or JSON.

    A ``SkyCoord`` column ``sky`` becomes ``ra`` and ``dec`` in degrees
    (``<name>_ra``/``<name>_dec`` for other names), a ``Time`` column its
    ISO text, and object columns text; units are kept as column units.
    """
    from astropy.coordinates import SkyCoord
    from astropy.table import Column, MaskedColumn, Table
    from astropy.time import Time

    plain = Table(masked=False)
    plain.meta.update(table.meta)
    for name in table.colnames:
        column = table[name]
        if isinstance(column, SkyCoord):
            icrs = column.icrs
            prefix = "" if name == "sky" else f"{name}_"
            for part, angle in (("ra", icrs.ra.deg), ("dec", icrs.dec.deg)):
                mask = getattr(angle, "mask", None)  # positions missing: images without a WCS in a batch
                plain[f"{prefix}{part}"] = Column(angle, unit="deg") if mask is None or not np.any(mask) else (
                    MaskedColumn(np.asarray(angle.unmasked), mask=np.asarray(mask), unit="deg"))
        elif isinstance(column, Time):
            mask = np.ma.getmaskarray(column.mask) if column.masked else None
            values = np.asarray(column.isot, dtype=object)
            plain[name] = MaskedColumn(values.astype(str), mask=mask) if mask is not None else Column(
                values.astype(str))
        else:
            unit = getattr(column, "unit", None)
            values = getattr(column, "value", column)  # a Quantity's numbers
            mask = getattr(values, "mask", None)
            if hasattr(values, "unmasked"):  # astropy Masked array (MaskedQuantity)
                data = np.asarray(values.unmasked)
            else:
                data = np.ma.getdata(np.asarray(values) if mask is None else values)
            if data.dtype == object:  # header values: one type if they share one, else text
                items = data.ravel()
                missing = np.array([item is None for item in items], dtype=bool)
                if mask is not None:
                    missing |= np.asarray(mask, dtype=bool).ravel()
                kinds = {type(item) for item, gone in zip(items, missing, strict=True) if not gone}
                kind = kinds.pop() if len(kinds) == 1 and kinds <= {int, float, bool, str} else str
                filler = kind()
                data = np.array([filler if gone else kind(item) for item, gone in zip(items, missing, strict=True)]
                                ).reshape(data.shape)
                mask = missing.reshape(data.shape)
            if mask is not None and np.any(mask):
                plain[name] = MaskedColumn(data, mask=mask, unit=unit)
            else:
                plain[name] = Column(data, unit=unit)
    return plain


def json_value(value: Any) -> Any:
    """Return one table cell as a JSON value: numpy numbers as Python ones, masked and NaN as ``None``."""
    if value is np.ma.masked or np.ma.is_masked(value):
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, bytes):
        return value.decode()
    return value


def position_columns(names: Sequence[str]) -> tuple[str, str] | None:
    """Return which of a table's columns ``names`` have its pixel positions, or ``None`` if there are none."""
    return next(((x, y) for x, y in POSITION_COLUMNS if x in names and y in names), None)


def origin_note(table: Any, origin: int = 0) -> str:
    """Return where the pixel positions of ``table`` count from, in words; ``""`` when it has none."""
    if not any(name in table.colnames for pair in POSITION_COLUMNS for name in pair):
        return ""
    return f"pixel positions count from {origin}" + (" (IRAF/DS9)" if origin else " (add 1 for IRAF/DS9)")


def moved_positions(table: Any, offset: float) -> Any:
    """Return a copy of ``table`` with ``offset`` added to its pixel position columns.

    Columns moved: each pair in ``POSITION_COLUMNS`` present in the table,
    e.g. ``offset=1`` turns MYRaf's 0-based positions into IRAF/DS9's 1-based ones.
    """
    moved = table.copy()
    for pair in POSITION_COLUMNS:
        for name in pair:
            if name in moved.colnames:
                unit = getattr(moved[name], "unit", None)
                moved[name] = moved[name] + (offset * unit if unit is not None else offset)
    return moved


def timing_table(labels: Sequence[str], values: Sequence[Timing], iraf_keys: bool = False) -> QTable:
    """Return ``values`` as a table: ``image``, a column per header key ``set_timing`` writes, and ``altitude``."""
    from astropy.table import QTable

    keys = IRAF_TIMING_KEYS if iraf_keys else TIMING_KEYS
    table = QTable({"image": list(labels)})
    for name in ("jd", "hjd", "bjd", "airmass"):
        table[keys[name]] = [getattr(value, name) for value in values]
    table["altitude"] = [value.altitude for value in values]  # not written to the header
    return table
