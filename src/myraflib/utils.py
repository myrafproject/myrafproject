"""Shared helpers for the operation modules.

``Checker`` methods only check: they return nothing and raise an error when a
check fails. ``Fixer`` methods return a corrected value. All methods are
static.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from numbers import Integral, Real
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np
import numpy.typing as npt

from myraflib.errors import (
    Advice, ApiKeyError, ArgumentError, DisplayError, MYRafError, NotSolvedError, OperatorError, OverCorrectionError,
    OverwriteError, ReadOnlyError, ShapeMismatchError, UnitMismatchError,
)

if TYPE_CHECKING:
    from astropy import units as u
    from astropy.table import QTable

T = TypeVar("T")

OPERATORS = ("+", "-", "*", "/", "**")
FITS_ENDINGS = (".fits", ".fit", ".fts")
PACKED_ENDINGS = (".gz", ".bz2", ".fz")  # after one of those, or alone
# Resampling (shift, rotate, align): IRAF's interpolant and boundary names, and those the fast
# (scipy) path can do; the rest need match_iraf=True.
INTERPOLANTS = ("nearest", "linear", "poly3", "poly5", "spline3", "sinc", "lsinc", "drizzle")
FAST_INTERPOLANTS = ("nearest", "linear", "spline3")
BOUNDARIES = ("nearest", "constant", "reflect", "wrap")
API_KEY_HELP = "https://nova.astrometry.net/api_help"
POSITION_COLUMNS = (("x_centroid", "y_centroid"), ("x", "y"), ("xcentroid", "ycentroid"))


class Checker:
    """Checks that raise an error when they fail."""

    @staticmethod
    def operator(operator: str) -> None:
        """Raise :class:`OperatorError` unless ``operator`` is one of ``+ - * / **``."""
        if operator not in OPERATORS:
            raise OperatorError(f"operator {operator!r} is not supported; use one of {', '.join(OPERATORS)}")

    @staticmethod
    def shape(expected: tuple[int, ...], actual: tuple[int, ...], what: str = "operand") -> None:
        """Raise :class:`ShapeMismatchError` if the two shapes differ."""
        if tuple(expected) != tuple(actual):
            raise ShapeMismatchError(f"{what} has shape {tuple(actual)}, expected {tuple(expected)}")

    @staticmethod
    def unit(expected: u.UnitBase, actual: u.UnitBase, what: str = "operand", convert: bool = False) -> None:
        """Raise :class:`UnitMismatchError` if the two units differ; with ``convert``, one of the same kind will do."""
        if actual != expected and not (convert and actual.is_equivalent(expected)):
            raise UnitMismatchError(f"{what} is in {str(actual) or 'no unit'}, expected {str(expected) or 'no unit'}")

    @staticmethod
    def number(value: object, name: str = "value") -> None:
        """Raise ``ValueError`` unless ``value`` is a number or a string that reads as one."""
        try:
            float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name}={value!r} is not a number") from exc

    @staticmethod
    def finite(value: float, name: str = "value") -> None:
        """Raise ``ValueError`` unless ``value`` is a number, and not NaN or infinite."""
        if not (isinstance(value, Real) and math.isfinite(value)):
            raise ValueError(f"{name}={value!r} must be a finite number")

    @staticmethod
    def positive(value: float, name: str = "value") -> None:
        """Raise ``ValueError`` unless ``value`` is a finite number above zero."""
        if not (isinstance(value, Real) and math.isfinite(value) and value > 0):
            raise ValueError(f"{name}={value!r} must be a number above zero")

    @staticmethod
    def whole(value: object, name: str = "value") -> None:
        """Raise ``TypeError`` unless ``value`` is a whole number: an int, or one of numpy's."""
        if isinstance(value, bool) or not isinstance(value, Integral):
            raise TypeError(f"{name}={value!r} must be a whole number")

    @staticmethod
    def length(name: str, items: Sequence[Any], expected: int) -> None:
        """Raise ``ValueError`` unless ``items`` has ``expected`` items."""
        if len(items) != expected:
            raise ValueError(f"{name} has {len(items)} items, expected {expected}")

    @staticmethod
    def index(name: str, value: object, size: int) -> None:
        """Raise ``TypeError`` unless ``value`` is an int, ``IndexError`` unless it is a position in ``size`` items."""
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
            raise TypeError(f"{name} must be a position (int), not {type(value).__name__}")
        if not -size <= int(value) < size:
            raise IndexError(f"{name}={value} is outside the {size} items")

    @staticmethod
    def editable_keyword(key: str, storage_keywords: Sequence[str]) -> None:
        """Raise ``ValueError`` if ``key`` is empty or describes the stored array (``BITPIX``, ``NAXIS``, ...)."""
        if not key or not key.strip():
            raise ValueError("a header keyword cannot be empty")
        if key.strip().upper() in storage_keywords:
            raise ValueError(f"{key} describes the stored array and is written by save(); it cannot be edited")

    @staticmethod
    def unique(name: str, items: Sequence[Any]) -> None:
        """Raise ``ValueError`` if ``items`` has repeats, naming them."""
        seen: set[Any] = set()
        repeated: set[str] = set()
        for item in items:
            if item in seen:
                repeated.add(str(item))
            seen.add(item)
        repeats = sorted(repeated)
        if repeats:
            raise ValueError(f"{name} repeat: {', '.join(repeats)}")

    @staticmethod
    def overwrite(files: Iterable[Path], allowed: bool) -> None:
        """Raise :class:`OverwriteError` if one of ``files`` is there already, unless replacing it is ``allowed``."""
        taken = None if allowed else next((path for path in files if path.exists()), None)
        if taken is not None:
            raise OverwriteError(f"{taken} exists", advice=Advice("use {} to replace it", "overwrite"))

    @staticmethod
    def writable(files: Iterable[Path]) -> None:
        """Raise :class:`ReadOnlyError` if one of ``files`` is write-protected: the system would let it be replaced."""
        for path in files:
            if path.exists() and not os.access(path, os.W_OK):
                raise ReadOnlyError(f"{path}: the file is write-protected",
                                    advice=Advice("write a copy ({})", "save_to", ...))

    @staticmethod
    def display(notebook: bool = False) -> None:
        """Raise ``DisplayError`` unless matplotlib can open a window (an interactive backend is in use).

        ``notebook=True`` also accepts a Jupyter notebook, which has no windows but puts a
        picture under the cell that draws it.
        """
        import matplotlib
        from matplotlib.backends import BackendFilter, backend_registry

        backend = matplotlib.get_backend().lower()
        if notebook and backend.endswith("inline"):  # "inline", or "module://matplotlib_inline.backend_inline"
            return
        if backend not in backend_registry.list_builtin(BackendFilter.INTERACTIVE):
            raise DisplayError("no window can be opened here", advice=Advice(
                "save to a file instead ({}), or install Tk (e.g. the python3-tk package) or the GUI extra "
                "(pip install \"myraf[gui]\")", "output", ...))

    @staticmethod
    def choice(name: str, value: str, choices: Sequence[str]) -> None:
        """Raise ``ValueError`` unless ``value`` is one of ``choices``."""
        if value not in choices:
            raise ValueError(f"{name}={value!r} is not valid; use one of {', '.join(map(repr, choices))}")

    @staticmethod
    def resampling(interpolant: str, boundary: str, match_iraf: bool) -> None:
        """Raise an error, a ``ValueError``, unless ``interpolant`` and ``boundary`` can be used.

        Every IRAF interpolant works with ``match_iraf=True``; without it, only
        those with a fast (scipy) equivalent.
        """
        Checker.choice("interpolant", interpolant, INTERPOLANTS)
        Checker.choice("boundary", boundary, BOUNDARIES)
        if not match_iraf and interpolant not in FAST_INTERPOLANTS:
            raise ArgumentError(f"interpolant={interpolant!r} has no fast equivalent", advice=Advice(
                f"use one of {', '.join(map(repr, FAST_INTERPOLANTS))}, or {{}}", "match_iraf"))

    @staticmethod
    def not_corrected(header: Mapping[str, Any] | None, key: str, what: str, force: bool) -> None:
        """Raise :class:`OverCorrectionError` if ``header`` has ``key`` (e.g. ``ZEROCOR``) and ``force`` is False."""
        if header and key in header and not force:
            raise OverCorrectionError(f"the image is already {what} corrected ({key} = {header[key]!r})",
                                      advice=Advice("use {} to correct it again", "force"))

    @staticmethod
    def solved(ccd: Any, name: str = "image") -> None:
        """Raise :class:`NotSolvedError` unless ``ccd`` has a celestial WCS; ``name`` says which image."""
        wcs = getattr(ccd, "wcs", None)
        if wcs is None or not wcs.has_celestial:
            raise NotSolvedError(f"the {name} has no celestial WCS",
                                 advice=Advice("plate solve it first ({})", method="solve_field"))

    @staticmethod
    def shift_bounds(x_shift: float, y_shift: float, shape: tuple[int, ...]) -> None:
        """Raise ``ValueError`` if a shift is larger than the image, as IRAF ``imshift`` does.

        ``shape`` is (lines, columns).
        """
        nlines, ncols = shape
        if not -ncols <= x_shift <= ncols:
            raise ValueError(f"x shift {x_shift} is out of bounds (the image is {ncols} columns wide)")
        if not -nlines <= y_shift <= nlines:
            raise ValueError(f"y shift {y_shift} is out of bounds (the image is {nlines} lines high)")

    @staticmethod
    def api_key(key: str | None) -> None:
        """Raise :class:`ApiKeyError` if no astrometry.net API key is given."""
        if not key:
            raise ApiKeyError(f"an astrometry.net API key is needed, a free one is at {API_KEY_HELP}",
                              advice=Advice("give it with {}, or set it in the settings", "api_key", ...))


class Fixer:
    """Helpers that return a corrected value."""

    @staticmethod
    def to_list(value: T | Sequence[T]) -> list[T]:
        """Return ``value`` as a list: a single value becomes a one-item list."""
        if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
            return [value]
        return list(value)

    @staticmethod
    def positions(xs: Any, ys: Any = None) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
        """Return pixel positions as two float arrays.

        Accepts ``xs`` and ``ys`` (numbers or lists), or ``xs`` alone as a table
        with ``x_centroid``/``y_centroid``, ``x``/``y`` or ``xcentroid``/``ycentroid``
        columns (``extract``, ``daofind``, ``coordinate_picker``, ``photometry``),
        or as (x, y) pairs.
        """
        columns = getattr(xs, "colnames", None) or list(getattr(xs, "columns", []))
        if columns:
            if ys is not None:
                raise ValueError("give a table of positions, or xs and ys, not both")
            pair = Fixer.position_columns(columns)
            if pair is None:
                names = ", ".join(f"{x}/{y}" for x, y in POSITION_COLUMNS)
                raise ValueError(f"the table has no position columns ({names})")
            return Fixer._floats(xs[pair[0]]), Fixer._floats(xs[pair[1]])
        if ys is not None:
            x_values, y_values = Fixer._floats(xs), Fixer._floats(ys)
            Checker.shape(x_values.shape, y_values.shape, "ys")
            return x_values, y_values
        pairs = np.asarray(xs, dtype=np.float64)
        if pairs.ndim == 1 and pairs.size == 2:
            pairs = pairs.reshape(1, 2)
        if pairs.ndim != 2 or pairs.shape[1] != 2:
            raise ValueError("give xs and ys, a table with x/y columns, or (x, y) pairs")
        return pairs[:, 0].copy(), pairs[:, 1].copy()

    @staticmethod
    def position_columns(names: Sequence[str]) -> tuple[str, str] | None:
        """Return which of a table's columns ``names`` have its pixel positions, or ``None`` if there are none."""
        return next(((x, y) for x, y in POSITION_COLUMNS if x in names and y in names), None)

    @staticmethod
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

    @staticmethod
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

    @staticmethod
    def _floats(values: Any) -> npt.NDArray[np.float64]:
        """Return ``values`` as numbers without their unit, and NaN where they are masked."""
        numbers = np.asarray(getattr(values, "value", values), dtype=np.float64)
        return np.atleast_1d(np.where(Fixer.masked(values), np.nan, numbers)).ravel()

    @staticmethod
    def masked(values: Any) -> Any:
        """Return where ``values``, an array or a table's column, are masked (False: they cannot be)."""
        return values.mask if isinstance(values, np.ma.MaskedArray) or hasattr(values, "unmasked") else False

    @staticmethod
    def like(value: Any, example: Any) -> Any:
        """Return ``value`` converted to the type of ``example`` (text from the CLI included).

        bool accepts true/false, yes/no, on/off, 1/0; int accepts whole floats;
        list accepts JSON (``"[3, 5]"``) or comma-separated text (``"3, 5"``), and its
        items become like the first one of ``example``.
        Raises ``ValueError`` when the value does not fit.
        """
        import json

        kind = type(example)
        if value is None or isinstance(value, dict) or isinstance(value, (list, tuple)) and kind is not list:
            raise ValueError(f"{'nothing' if value is None else f'a {type(value).__name__}'} is not one value")
        if isinstance(value, kind) and kind is not list and not (kind is int and isinstance(value, bool)):
            return value
        text = str(value).strip()
        if kind is bool:
            words = {"true": True, "yes": True, "on": True, "1": True,
                     "false": False, "no": False, "off": False, "0": False}
            if text.lower() not in words:
                raise ValueError(f"{value!r} is not true or false")
            return words[text.lower()]
        if kind is int:
            number = float(text)
            if not number.is_integer():  # nor are inf and nan
                raise ValueError(f"{value!r} is not a whole number")
            return int(number)
        if kind is float:
            return float(text)
        if kind is list:
            if isinstance(value, (tuple, list)):
                items = list(value)
            elif text.startswith("["):
                items = json.loads(text)
            else:
                items = [Fixer._scalar(part.strip()) for part in text.split(",") if part.strip()]
            return [Fixer.like(item, example[0]) for item in items] if example else items
        return text

    @staticmethod
    def error_text(exc: BaseException, say: Callable[[Advice], str] = str) -> str:
        """Return what an error says: without the quotes that a ``KeyError`` adds, and its name when it says nothing.

        ``say`` gives the words for the advice of an error of MYRaf; empty ones leave it out.
        """
        own = isinstance(exc, (KeyError, MYRafError)) and exc.args
        text = (str(exc.args[0]) if own else str(exc).strip()) or type(exc).__name__
        advice = say(exc.advice) if isinstance(exc, MYRafError) and exc.advice is not None else ""
        return f"{text}; {advice}" if advice else text

    @staticmethod
    def text_value(text: str) -> Any:
        """Return command-line text as the value it spells: an int, a float, a bool, or the text itself.

        ``true``/``false`` (any case) are bools; anything that is not a number
        or a bool stays text (e.g. a header keyword name such as ``EXPTIME``).
        """
        words = {"true": True, "false": False}
        if text.strip().lower() in words:
            return words[text.strip().lower()]
        return Fixer._scalar(text.strip())

    @staticmethod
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

    @staticmethod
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

    @staticmethod
    def origin_note(table: Any, origin: int = 0) -> str:
        """Return where the pixel positions of ``table`` count from, in words; ``""`` when it has none."""
        if not any(name in table.colnames for pair in POSITION_COLUMNS for name in pair):
            return ""
        return f"pixel positions count from {origin}" + (" (IRAF/DS9)" if origin else " (add 1 for IRAF/DS9)")

    @staticmethod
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

    @staticmethod
    def _scalar(text: str) -> Any:
        for kind in (int, float):
            try:
                return kind(text)
            except ValueError:
                pass
        return text

    @staticmethod
    def flatten(tree: dict[str, Any], prefix: str = "") -> dict[str, Any]:
        """Return a nested dict as one level with dotted keys: ``{"a": {"b": 1}}`` -> ``{"a.b": 1}``."""
        flat: dict[str, Any] = {}
        for key, value in tree.items():
            name = f"{prefix}{key}"
            if isinstance(value, dict):
                flat.update(Fixer.flatten(value, f"{name}."))
            else:
                flat[name] = value
        return flat

    @staticmethod
    def difference(tree: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
        """Return what of ``tree`` is not in ``base``, or has another value there; groups with nothing left are out."""
        left: dict[str, Any] = {}
        for key, value in tree.items():
            other = base.get(key)
            if isinstance(value, dict) and isinstance(other, dict):
                value = Fixer.difference(value, other)
                if value:
                    left[key] = value
            elif key not in base or value != other:
                left[key] = value
        return left

    @staticmethod
    def merge(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
        """Return a copy of ``base`` updated with ``update``, nested dicts merged; keys only in ``update`` kept."""
        import copy

        merged = copy.deepcopy(base)
        for key, value in update.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = Fixer.merge(merged[key], value)
            else:
                merged[key] = value
        return merged
