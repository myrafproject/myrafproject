"""Header helpers: the header table, ``hedit``/``hselect``/``group_by``, and MYRaf's ``HISTORY`` entries.

A MYRaf history entry is one Python line after the ``MYRaf:`` prefix: the call
with every parameter, then a ``#`` comment with the MYRaf version and the UTC
time, e.g.::

    HISTORY MYRaf: imarith(other=2.0, operator='+', reverse=False) # 4.0.0 2026-12-09T14:02:11Z

Entries longer than one card continue on further ``MYRaf:`` cards; they are
joined again before parsing. Values are written short (see :func:`format_value`)
and an entry takes at most 8 cards, so the text is for reading; the exact
arguments are kept elsewhere for restore.
"""

from __future__ import annotations

import ast
import io
import logging
import re
import tokenize
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import numpy as np
from astropy.io import fits
from astropy.table import Column, MaskedColumn, QTable

from myraflib._version import __version__
from myraflib.errors import Advice, ArgumentError, HeaderKeyError
from myraflib.utils import Checker, Fixer

logger = logging.getLogger(__name__)

PREFIX = "MYRaf: "
CARD_TEXT_LENGTH = 72
_CHUNK = CARD_TEXT_LENGTH - len(PREFIX)
_END = re.compile(r"# \S+ \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
_MULTI_VALUE_KEYWORDS = ("HISTORY", "COMMENT")


_LIST_ITEMS = 4  # longer lists and tuples are shortened to their first three items, ``...`` and the last
_MAX_CARDS = 8  # an entry longer than this many cards has its longest values replaced by ``...``
_MAX_REPR = 200  # a repr longer than this is written as ``TypeName(...)``


def _sequence(items: list[str], kind: type) -> str:
    if len(items) > _LIST_ITEMS:
        items = [*items[:3], "...", items[-1]]
    inner = ", ".join(items)
    if kind is list:
        return f"[{inner}]"
    return f"({inner}{',' if len(items) == 1 else ''})"


def _plain_repr(value: Any) -> str:
    """``repr(value)`` if it is one short printable ASCII line of valid Python, else ``TypeName(...)``."""
    text = repr(value)
    if len(text) <= _MAX_REPR and text.isascii() and text.isprintable():
        try:
            ast.parse(text, mode="eval")
            return text
        except SyntaxError:
            pass
    return f"{type(value).__name__}(...)"


def format_value(value: Any) -> str:
    """Return the text a value is written as in a history entry: short, one line, ASCII, valid Python.

    Arrays and arrays of astropy objects are written by shape; long lists and
    tuples by their first three items, ``...`` and the last; astropy scalars as
    the call that rebuilds them.
    """
    from astropy.coordinates import EarthLocation, SkyCoord
    from astropy.table import Table
    from astropy.time import Time
    from astropy.units import Quantity

    label = getattr(value, "label", None)
    if label is not None and type(value).__name__ == "Fits":
        return f"Fits({ascii(label)})"
    if isinstance(value, str):
        return ascii(value)
    if isinstance(value, np.generic):
        return format_value(value.item())
    if isinstance(value, EarthLocation):  # before Quantity: it is one
        if value.shape:
            return f"EarthLocation(shape={value.shape})"
        lon, lat, height = value.to_geodetic()  # rounded: the x/y/z round trip adds noise below 0.1 mm
        return (f"EarthLocation.from_geodetic(lon={round(float(lon.deg), 9)!r}, lat={round(float(lat.deg), 9)!r}, "
                f"height={round(float(height.to_value('m')), 6)!r})")
    if isinstance(value, Quantity):
        unit = ascii(value.unit.to_string())
        if value.shape:
            return f"Quantity(array(shape={value.shape}, dtype={value.dtype.name!r}), {unit})"
        return f"Quantity({format_value(value.value)}, {unit})"
    if isinstance(value, SkyCoord):
        frame = ascii(value.frame.name)
        if value.shape:
            return f"SkyCoord(shape={value.shape}, frame={frame})"
        spherical = value.spherical
        return f"SkyCoord({float(spherical.lon.deg)!r}, {float(spherical.lat.deg)!r}, unit='deg', frame={frame})"
    if isinstance(value, Time):
        if value.shape:
            return f"Time(shape={value.shape}, scale={value.scale!r})"
        return f"Time({ascii(value.isot)}, scale={value.scale!r})"
    if isinstance(value, Table):
        names = _sequence([ascii(name) for name in value.colnames], list)
        return f"{type(value).__name__}(length={len(value)}, names={names})"
    if isinstance(value, np.ndarray):
        return f"array(shape={value.shape}, dtype={value.dtype.name!r})"
    if isinstance(value, (list, tuple)):
        return _sequence([format_value(item) for item in value], type(value))
    if isinstance(value, dict):
        pairs = [f"{format_value(key)}: {format_value(item)}" for key, item in value.items()]
        if len(pairs) > _LIST_ITEMS:
            pairs = [*pairs[:3], "...: ..."]
        return "{" + ", ".join(pairs) + "}"
    if value is None or isinstance(value, (bool, int, float, complex)):
        return repr(value)
    return _plain_repr(value)


def make_entry(method: str, params: dict[str, Any], now: datetime | None = None) -> str:
    """Return the history entry for a call of ``method`` with ``params``.

    Entries longer than 8 cards have their longest values replaced by ``...``
    (still valid Python) until they fit.
    """
    when = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    values = {name: format_value(value) for name, value in params.items()}

    def entry() -> str:
        args = ", ".join(f"{name}={text}" for name, text in values.items())
        return f"{method}({args}) # {__version__} {when}"

    while len(entry()) > _MAX_CARDS * _CHUNK:
        longest = max(values, key=lambda name: len(values[name]), default=None)
        if longest is None or values[longest] == "...":
            break
        values[longest] = "..."
    return entry()


def add_entry(header: fits.Header, entry: str) -> None:
    """Append ``entry`` to ``header`` as one or more ``MYRaf:`` history cards."""
    start = 0
    while start < len(entry):
        end = min(start + _CHUNK, len(entry))
        # FITS drops trailing spaces of a card, so never split next to a space.
        while start + 1 < end < len(entry) and (entry[end - 1] == " " or entry[end] == " "):
            end -= 1
        header.add_history(PREFIX + entry[start:end])
        start = end


def _is_complete(text: str) -> bool:
    """Return True if ``text`` is a whole entry: a balanced call followed by the version/time comment."""
    if not _END.search(text):
        return False
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError):
        return False
    return any(token.type == tokenize.COMMENT and _END.search(token.string) for token in tokens)


def history_cards(header: fits.Header) -> list[str]:
    """Return the text of every ``HISTORY`` card in ``header``."""
    return [str(value) for value in header.get("HISTORY", [])]


def myraf_entries(header: fits.Header) -> list[str]:
    """Return MYRaf's history entries, with continued cards joined."""
    entries: list[str] = []
    current = ""
    for card in history_cards(header):
        if not card.startswith(PREFIX):
            continue
        current += card[len(PREFIX):]
        if _is_complete(current):
            entries.append(current)
            current = ""
    if current:
        entries.append(current)
    return entries


def split_entry(entry: str) -> tuple[str, str]:
    """Split an entry into its command and its comment, using Python's tokenizer."""
    for token in tokenize.generate_tokens(io.StringIO(entry).readline):
        if token.type == tokenize.COMMENT:
            column = token.start[1]
            return entry[:column].rstrip(), token.string[1:].strip()
    return entry.strip(), ""


def header_table(header: fits.Header, label: str, keys: str | Sequence[str] | None = None) -> QTable:
    """Return the header as a ``QTable`` of ``image, key, value, comment``, one row per card.

    Without ``keys``: every card except ``HISTORY`` and ``COMMENT`` (see
    ``history()``). With ``keys``: those keywords, in the order given; one the
    header lacks keeps its row with ``value`` and ``comment`` masked. ``value``
    holds objects, so tables of several images stack even when a keyword's type
    differs between them (``EXPTIME = 30`` and ``'30s'``).
    """
    cards: list[tuple[str, Any, str | None]]
    if keys is None:
        cards = [(card.keyword, card.value, card.comment) for card in header.cards
                 if card.keyword and card.keyword not in _MULTI_VALUE_KEYWORDS]
    else:
        key_list = _keywords(keys)
        if not key_list:
            raise ValueError("give at least one keyword")
        Checker.unique("keywords", key_list)
        cards = [(key, header[key], header.comments[key]) if key in header else (key, None, None)
                 for key in key_list]
    values = MaskedColumn(length=len(cards), dtype=object, name="value", mask=True)
    for row, (_, value, _) in enumerate(cards):
        if value is not None and not isinstance(value, fits.card.Undefined):
            values[row] = value  # set one by one, so numpy never turns a value into an array
            values.mask[row] = False
    comments = MaskedColumn([comment or "" for _, _, comment in cards], dtype=str, name="comment",
                            mask=[comment is None for _, _, comment in cards])
    return QTable([
        Column([label] * len(cards), dtype=str, name="image"),
        Column([key for key, _, _ in cards], dtype=str, name="key"),
        values,
        comments,
    ])


# ----- hedit, hselect, group_by ---------------------------------------------------------


def _keywords(keys: str | Sequence[str]) -> list[str]:
    """Return ``keys`` (one keyword or a list) as a list of upper-case keywords."""
    return [str(key).strip().upper() for key in ([keys] if isinstance(keys, str) else keys)]


def copied(header: Mapping[str, Any] | None) -> fits.Header:
    """Return a copy of ``header`` (an empty header for ``None``) that shares nothing with it.

    ``fits.Header(header)`` alone keeps the same cards: a new value for a keyword would be in both.
    """
    return fits.Header(header).copy() if header else fits.Header()


def number(header: Mapping[str, Any] | None, key: str, name: str = "") -> float:
    """Return the number in the header keyword ``key``.

    :class:`HeaderKeyError` when there is none; it starts with ``name``, the option that the keyword was given for.
    """
    try:
        return float(header[key])  # type: ignore[index]
    except (KeyError, TypeError, ValueError) as exc:
        option = f"{name}: " if name else ""
        raise HeaderKeyError(f"{option}header keyword {key!r} is missing or not a number") from exc


def hedit(
    header: fits.Header,
    keys: str | Sequence[str],
    values: Any = None,
    comments: str | Sequence[str] | None = None,
    delete: bool = False,
    value_is_key: bool = False,
    storage_keywords: Sequence[str] = (),
) -> fits.Header:
    """Return a copy of ``header`` with ``keys`` set to ``values`` (or removed with ``delete``), like IRAF ``hedit``.

    ``keys``, ``values`` and ``comments`` are one item or lists of the same
    length. ``value_is_key=True`` copies the value of the keyword named in
    ``values``. A keyword to delete that is missing is logged and skipped.
    Keywords in ``storage_keywords`` are refused, and so is deleting ``HISTORY``,
    which IRAF does not do either.
    """
    key_list = _keywords(keys)
    if not key_list:
        raise ValueError("give at least one keyword")
    for key in key_list:
        Checker.editable_keyword(key, storage_keywords)
    if delete and "HISTORY" in key_list:
        raise ValueError("HISTORY cannot be deleted: it is the record of what was done to the image")
    result = header.copy()
    if delete:
        for key in key_list:
            if key in result:
                result.remove(key, remove_all=True)
            else:
                logger.info("%s is not in the header; nothing to delete", key)
        return result
    if values is None:
        raise ArgumentError("there are no values to write", advice=Advice(
            "give them, or use {} to remove the keywords", "delete"))
    value_list = Fixer.to_list(values) if isinstance(values, (list, tuple)) else [values] * len(key_list)
    Checker.length("values", value_list, len(key_list))
    comment_list: list[str | None] = [None] * len(key_list)
    if isinstance(comments, (list, tuple)):
        comment_list = list(comments)
        Checker.length("comments", comment_list, len(key_list))
    elif comments is not None:
        comment_list = [str(comments)] * len(key_list)
    for key, value, comment in zip(key_list, value_list, comment_list, strict=True):
        if value_is_key:
            source = str(value).strip().upper()
            if source not in header:
                raise HeaderKeyError(f"{source} is not in the header, so {key} cannot copy it")
            value = header[source]
        if comment is None:
            result[key] = value
        else:
            result[key] = (value, comment)
    return result


def group_by(table: QTable, count: int) -> dict[tuple[Any, ...], list[int]]:
    """Return the positions of the images in ``hselect``'s ``table`` of ``count`` keywords, by their values.

    The table holds ``count`` rows per image, in key order (as ``hselect``
    makes it), so the same file given twice still counts as two images.
    Each key is the tuple of an image's values, ``None`` where a keyword is
    missing; groups keep the order they first appear in. Values of different
    types (``30`` and ``'30'``) are different groups; equal numbers (``30`` and
    ``30.0``) are one.
    """
    missing = np.ma.getmaskarray(table["value"])
    groups: dict[tuple[Any, ...], list[int]] = {}
    for position, start in enumerate(range(0, len(table), count)):
        values = tuple(None if missing[row] else table["value"][row] for row in range(start, start + count))
        groups.setdefault(values, []).append(position)
    return groups
