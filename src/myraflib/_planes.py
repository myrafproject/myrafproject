"""What the planes of a FITS cube are: their times, their exposure, and their places on the third axis.

A cube has one header for all its planes. ``Planes`` reads from it what each plane is, and
gives each its own header:

- ``DATE-OBS``, the start of the plane. The step from plane to plane is the one given, else that
  of a time axis (``CTYPE3 = 'TIME'``), else what cameras write: ``TFRAME`` or ``KCT``, in seconds.
- ``EXPTIME``, the exposure of one plane, when the header has it (``EXPTIME1``, ``EXPOSURE``).
- For any other axis (wavelength, frequency...) the third axis of the WCS at this plane, with
  IRAF's cards for an image cut out of a cube, and a keyword named after the axis with its value.

A cube that MYRaf wrote (see ``_convert``) has a table, ``PLANES``, with what only one image says: a
column for each keyword that all images have, and the other cards as they are in the column ``CARDS``.
There each plane gets the header its image had.
"""

from __future__ import annotations

import logging
import re
import warnings
from collections.abc import Sequence
from typing import Any, NamedTuple

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.io import fits
from astropy.io.fits.verify import VerifyError
from astropy.time import Time
from astropy.wcs import WCS, FITSFixedWarning

from myraflib import _header, _storage, _timing
from myraflib.errors import HeaderKeyError
from myraflib.utils import STORAGE_KEYWORDS

logger = logging.getLogger(__name__)

STEP_KEYS = ("TFRAME", "KCT")  # seconds from one plane to the next: Tomo-e Gozen and TriCCS, Andor
_SCALES = {"UTC": "utc", "GMT": "utc", "TAI": "tai", "IAT": "tai", "TT": "tt", "TDT": "tt", "ET": "tt", "TDB": "tdb",
           "TCB": "tcb", "TCG": "tcg", "UT1": "ut1"}  # what CTYPE3 calls a time axis, but for TIME: its time scale
_UNNAMED = ("", "LINEAR", "PIXEL")  # a CTYPE3 that says nothing
_DATES = ("DATE-OBS", "DATE-BEG", "UTC", "GEXP-STR")  # the start of a cube as a date; GEXP-STR: TriCCS, from GPS
_MJDS = ("MJD-OBS", "MJD-BEG", "MJD-STR")  # and as an MJD
_CLOCKS = ("TIME-OBS", "UT", "UTC")
_ENDS = ("DATE-AVG", "MJD-AVG", "DATE-END", "MJD-END")
_IRAF_AXES = {"WCSDIM": 3, "WAXMAP01": "1 0 2 0 0 0 "}  # the image has the axes 1 and 2; the third is at its pixel 1
TABLE, _LABEL, _CARDS = "PLANES", "IMAGE", "CARDS"  # the table of a cube that MYRaf wrote, and its own columns
FIRST_START = "start of the first image (MYRaf)"  # the comments of what only the cube says, not its images
ZERO_TIME = "the time axis counts from here (MYRaf)"
PIXELS = "pixels (MYRaf)"
_THIRD_AXIS_OF_IRAF = re.compile(r"^(LTV3|LTM3_\d|LTM\d_3|WAT3_\d+|WAXMAP\d+)$")


class Axis(NamedTuple):
    """The third axis of a cube: its name (``CTYPE3`` without the algorithm), unit, and each plane's value and step."""

    name: str
    unit: str
    values: npt.NDArray[np.float64]
    steps: npt.NDArray[np.float64]


class Planes:
    """The ``count`` planes of a cube with the header ``header``.

    ``step`` (seconds) and ``start`` are what the user gives; they count more than the header.
    ``hdul`` is the open file, needed only for an axis whose values are in a table of it (``-TAB``).
    ``own`` are the cards of each plane, from the table of a cube that MYRaf wrote.
    """

    def __init__(self, header: fits.Header, count: int, step: float | None = None, start: Time | None = None,
                 hdul: fits.HDUList | None = None, own: Sequence[Sequence[str]] | None = None) -> None:
        self._cube = header
        self._count = count
        self._own, self._given = own, step is not None or start is not None
        self._shared = _shared(header) if own is not None else header
        self._moments = self._own_moments()
        self.notes: list[str] = []  # what a user should know, each a warning
        self.starts: Time | None = None
        self.source = ""  # where the times come from
        self.axis = self._read_axis(hdul)
        self._seconds: npt.NDArray[np.float64] | None = None  # of each plane, from any zero point
        self._find_times(step, start)
        self.exposure, self._exposure_key = self._find_exposure()
        self._sky_moves = bool(_storage.axis_matrix(header)[:2, 2:].any())
        self._common = self._flat(0)  # the same for all planes, unless the sky moves from plane to plane
        if own is not None and not self._given:  # the planes know it all themselves
            self.notes.clear()

    def __str__(self) -> str:
        """Say what the planes are, in a line for the import form."""
        said = []
        if self.starts is not None and self.step:
            said.append(f"{self.step:.6g} s apart from {self.begin}")
        if self.axis is not None:
            first, last = self.axis.values[0], self.axis.values[-1]
            said.append(f"{self.axis.name} {first:.6g} to {last:.6g} {self.axis.unit}".rstrip())
        return ", ".join(said)

    @property
    def step(self) -> float | None:
        """The seconds from plane to plane, ``None`` when not known."""
        return None if self._seconds is None or self._count < 2 else float(np.median(np.abs(np.diff(self._seconds))))

    @property
    def begin(self) -> str:
        """The start of the first plane, or of the cube, as in ``DATE-OBS``; empty when not known."""
        start = self.starts[0] if self.starts is not None else cube_start(self._cube) or _bare_date(self._cube)
        return "" if start is None else text(start, self._scale)

    # ----- the times ------------------------------------------------------------

    def _find_times(self, step: float | None, given: Time | None) -> None:
        """Set ``starts`` and ``source``; a time axis is taken off ``axis``, unless nothing says when it starts."""
        axis = self.axis if self.axis is not None and _is_time(self.axis) else None
        if axis is not None and _seconds_in(axis.unit) is None:
            self.notes.append(f"CUNIT3 = {axis.unit!r} is no unit of time, so the time axis is left out")
            self.axis = axis = None
        self._seconds, self.source = self._offsets(step, axis)
        first = cube_start(self._cube) if self._moments is None else self._moments[0]
        start = given if given is not None else first
        only_date = start is None and (start := _bare_date(self._cube)) is not None
        if axis is not None and self.source == axis.name and given is None:
            if self._count > 1 or start is None:  # a single plane is the cube itself
                self.starts, counted = self._from_axis(axis, start, only_date)
                only_date = only_date and counted
        elif start is not None and (self._seconds is not None or given is not None):
            seconds = np.zeros(self._count) if self._seconds is None else self._seconds - self._seconds[0]
            self.starts = start + seconds * u.s
        lost = self._seconds is not None and self.starts is None and start is None
        if axis is not None and not (lost and self.source == axis.name):
            self.axis = None
        if self._count < 2:
            return
        if lost:
            self.notes.append("the cube does not say when it starts, so its planes have no DATE-OBS; "
                              "give the start time")
        elif self._seconds is None and self.axis is None:
            self.notes.append("the cube does not say when its planes were taken, so all have the same time; "
                              "give the step from plane to plane")
        elif only_date and self.starts is not None:
            self.notes.append("DATE-OBS has no time of day, so the times of the planes begin at midnight; "
                              "give the start time")

    def _offsets(self, step: float | None, axis: Axis | None) -> tuple[npt.NDArray[np.float64] | None, str]:
        """Return the seconds of each plane, from any zero point, and where they come from; ``None`` without them."""
        planes = np.arange(self._count, dtype=np.float64)
        if step is not None:
            return planes * step, "the step given"
        if self._moments is not None:
            seconds = np.asarray((self._moments - self._moments[0]).to_value(u.s), dtype=np.float64)
            return (seconds, "the table of its images") if seconds.any() else (None, "")
        if axis is not None and (self._count == 1 or axis.values[0] != axis.values[-1]):
            return axis.values * (_seconds_in(axis.unit) or 1.0), axis.name
        for key in STEP_KEYS:
            value = _positive(self._cube, key)
            if value is not None:
                return planes * value, key
        return None, ""

    def _from_axis(self, axis: Axis, start: Time | None, only_date: bool) -> tuple[Time | None, bool]:
        """Return the starts of the planes from a time axis, and whether it counts from the ``start`` of the cube.

        Its values are the starts or, as in FITS, the middles. The start of the cube decides which:
        it is the first value, or the first edge. ``only_date``: the start has no time of day.
        """
        assert self._seconds is not None
        times, counted = _axis_times(self._cube, axis, self._seconds, start)
        if times is None or self._count < 2:
            return times, counted
        steps = np.abs(np.gradient(self._seconds))
        early = None if start is None or (only_date and not counted) else float((times[0] - start).to_value(u.s))
        if early is not None and abs(early) <= steps[0] / 4:
            return times, counted
        if early is None or abs(early - steps[0] / 2) > steps[0] / 4:
            told = "has no start time" if early is None else f"starts at {text(start, self._scale)}"
            self.notes.append(f"the first value of the time axis is {text(times[0], self._scale)} and the cube {told}: "
                              "the values are taken as the middles of the planes, as in the FITS standard")
        return times - steps / 2 * u.s, counted

    # ----- the exposure -----------------------------------------------------------

    def _find_exposure(self) -> tuple[float | None, str]:
        """Return the exposure of one plane and its keyword; ``None`` when the header has none for one plane."""
        if self._own is not None:  # each has its own
            return None, ""
        own = _positive(self._cube, "EXPTIME1")
        if own is not None:
            return own, "EXPTIME1"
        step = self.step
        if step is None:
            total = _positive(self._cube, "EXPTIME")
            return (total, "EXPTIME") if self._count < 2 else (None, "")
        for key in ("EXPOSURE", "EXPTIME"):
            value = _positive(self._cube, key)
            if value is not None and value <= step * 1.001:  # the two may be rounded differently
                return value, key
        if (total := _positive(self._cube, "EXPTIME")) is not None:
            self.notes.append(f"EXPTIME = {total:g} s is longer than the {step:g} s from plane to plane, so it is not "
                              "the exposure of one plane; correct it before the photometry")
        return None, ""

    # ----- the headers --------------------------------------------------------------

    @property
    def _scale(self) -> str:
        return _timing.header_scale(self._cube)

    def header(self, plane: int) -> fits.Header:
        """Return the header of the plane number ``plane``, from 0."""
        if self._own is not None:
            header = self._own_header(plane)
            if self._given and self.starts is not None:
                self._put_times(header, self.starts[plane], _positive(header, "EXPTIME"))
            return header
        header = self._flat(plane) if self._sky_moves else self._common.copy()
        if self.axis is not None:
            self._put_axis(header, plane, self.axis)
        if self.starts is not None:
            self._put_times(header, self.starts[plane], self.exposure)
        if self.exposure is not None and self._exposure_key != "EXPTIME":
            header["EXPTIME"] = (self.exposure, f"[s] one plane, from {self._exposure_key} (MYRaf)")
        return header

    def _flat(self, plane: int) -> fits.Header:
        """Return the header of the cube with the two axes of the plane number ``plane``, before its own cards."""
        header = _without_third_axis(self._cube, plane + 1)
        if header.get("WCSDIM") == 3:
            header["WCSDIM"] = 2
        return header

    def _own_header(self, plane: int) -> fits.Header:
        """Return the header of an image that MYRaf wrote to the cube: what all share, and its own cards."""
        assert self._own is not None
        header = self._shared.copy()
        for card in fits.Header.fromstring("".join(self._own[plane])).cards:
            if card.keyword in header and card.keyword not in ("COMMENT", "HISTORY", ""):
                header[card.keyword] = (card.value, card.comment)
            else:
                header.append(card)
        return header

    def _own_moments(self) -> Time | None:
        """Return ``DATE-OBS`` of the images that MYRaf wrote to the cube; ``None`` when one has none."""
        if self._own is None:
            return None
        times = []
        for plane in range(self._count):
            try:
                times.append(_timing.header_time(self._own_header(plane)))
            except HeaderKeyError:
                return None
        return Time([getattr(time, times[0].scale) for time in times])

    def _put_axis(self, header: fits.Header, plane: int, axis: Axis) -> None:
        """Write the place on the third axis: as a WCS axis, and as a keyword, which gives way to one already there."""
        value, unit = float(axis.values[plane]), f"[{axis.unit}] " if axis.unit else ""
        taken = {*header, *STORAGE_KEYWORDS}
        key = next(key for key in (axis.name, *(f"{axis.name[:7]}{number}" for number in range(3, 10)))
                   if key not in taken)
        header[key] = (value, f"{unit}plane {plane + 1} of {self._count} of the cube")
        third = {"CTYPE3": axis.name, "CUNIT3": axis.unit, "CRPIX3": 1.0, "CRVAL3": value,
                 "CD3_3" if any(re.match(r"CD\d_\d$", key) for key in header) else "CDELT3": float(axis.steps[plane])}
        if "WCSAXES" in header:
            header["WCSAXES"] = 3
        header.update({key: item for key, item in third.items() if item != ""} | _IRAF_AXES)

    def _put_times(self, header: fits.Header, start: Time, exposure: float | None) -> None:
        """Write the start of a plane, and correct what else the header says about the time of the cube."""
        header["DATE-OBS"] = (text(start, self._scale), "start of the plane (MYRaf)")
        own = getattr(start, self._scale)
        moments = {"DATE-BEG": start, "MJD-OBS": start, "MJD-BEG": start}
        if exposure is not None:
            middle, end = start + exposure / 2 * u.s, start + exposure * u.s
            moments |= {"DATE-AVG": middle, "MJD-AVG": middle, "DATE-END": end, "MJD-END": end}
        for key, moment in moments.items():
            if key in header:
                header[key] = (text(moment, self._scale) if key.startswith("DATE")
                               else float(getattr(moment, self._scale).mjd))
        for key in _CLOCKS:
            if isinstance(old := header.get(key), str) and ":" in old:
                header[key] = text(own, self._scale) if "T" in old else text(own, self._scale).split("T")[1]
        if exposure is None:
            for key in _ENDS:
                header.remove(key, ignore_missing=True)

    # ----- the third axis -------------------------------------------------------------

    def _read_axis(self, hdul: fits.HDUList | None) -> Axis | None:
        """Return the third axis of the cube, or ``None`` when the header says nothing about it."""
        header, planes = self._cube, np.arange(1.0, self._count + 1)
        kind, unit = (str(header.get(key, "")).strip() for key in ("CTYPE3", "CUNIT3"))
        code = kind[5:] if len(kind) == 8 and kind[4] == "-" else ""
        found = re.match(r"[A-Z0-9_]*", (kind[:4] if code else kind).upper())
        name = found[0][:8] if found is not None else ""
        if name in _UNNAMED:
            if not unit:
                return None
            name = "AXIS3"
        if not unit and _time_name(name):
            unit = str(header.get("TIMEUNIT", "d" if name in ("JD", "MJD") else "s")).strip()
        matrix = _storage.axis_matrix(header)
        if not code:
            middles = [(_number(header, f"NAXIS{axis}") + 1) / 2 - _number(header, f"CRPIX{axis}") for axis in (1, 2)]
            values = (_number(header, "CRVAL3") + float(matrix[2, :2] @ middles)  # if the value depends on the pixel
                      + matrix[2, 2] * (planes - _number(header, "CRPIX3")))
            return Axis(name, unit, values, np.full(self._count, matrix[2, 2]))
        curved = _curved_values(header, planes, hdul, kind.upper(), unit)
        if curved is None:
            self.notes.append(f"the values of the third axis ({kind}) cannot be read; the planes go without them")
            return None
        return Axis(name, unit, curved, np.gradient(curved) if self._count > 1 else np.full(1, matrix[2, 2]))


def _without_third_axis(header: fits.Header, plane: float = 1.0) -> fits.Header:
    """Return a copy of ``header`` with the two axes of a plane, and without IRAF's cards for the third one."""
    flat = _storage.two_axes(header, plane).copy()
    for key in [key for key in flat if _THIRD_AXIS_OF_IRAF.match(key)]:
        flat.remove(key, ignore_missing=True, remove_all=True)
    return flat


# ----- the table of a cube that MYRaf wrote -----------------------------------------------


def without_cube_cards(header: fits.Header) -> fits.Header:
    """Return a copy of ``header`` without what belongs to a third axis, such as an image has that was in a cube."""
    flat = _without_third_axis(header)
    flat.remove("WCSDIM", ignore_missing=True)
    return flat


def _shared(header: fits.Header) -> fits.Header:
    """Return what the images of a cube that MYRaf wrote share: its header without what only the cube says."""
    shared = without_cube_cards(header)
    for key, comment in (("DATE-OBS", FIRST_START), ("DATEREF", ZERO_TIME), ("CDELT1", PIXELS), ("CDELT2", PIXELS)):
        if key in shared and shared.comments[key] == comment:
            shared.remove(key)
    return shared


def table_of(own: Sequence[Sequence[str]], labels: Sequence[str]) -> fits.BinTableHDU:
    """Return the table with what each image says for itself: ``own`` are its cards, as their texts."""
    cards = [fits.Header.fromstring("".join(texts)).cards for texts in own]
    columns = [fits.Column(_LABEL, f"{max(1, *map(len, labels))}A", array=np.array(labels))]
    comments = {}
    for key in dict.fromkeys(card.keyword for card in cards[0]):
        found = [[card for card in one if card.keyword == key] for one in cards]
        column = _column(key, [some[0] for some in found]) if all(len(some) == 1 for some in found) else None
        if column is not None:
            columns.append(column)
            comments[key] = found[0][0].comment
    lines = [[card.image[at:at + 80] for card in one if card.keyword not in comments
              for at in range(0, len(card.image), 80)] for one in cards]
    if longest := max(map(len, lines)):
        texts = np.array([[*some, *[""] * (longest - len(some))] for some in lines])
        columns.append(fits.Column(_CARDS, f"{80 * longest}A", dim=f"(80,{longest})", array=texts))
    table = fits.BinTableHDU.from_columns(columns, name=TABLE)
    for number, column in enumerate(columns, start=1):
        if comments.get(column.name):
            table.header.set(f"TCOMM{number}", comments[column.name], after=f"TFORM{number}")
    table.header["COMMENT"] = "One row for each plane of the cube: what only its image says, and not all."
    table.header["COMMENT"] = "MYRaf (from_cube) gives each image its header back with it."
    return table


def _column(key: str, cards: Sequence[fits.Card]) -> fits.Column | None:
    """Return a column with the values of a keyword; ``None`` if they are not of one kind, or have several comments."""
    if key in (_LABEL, _CARDS) or not re.fullmatch(r"[A-Z0-9_-]{1,8}", key) or cards[0].field_specifier:
        return None
    try:
        values, comments = [card.value for card in cards], {card.comment for card in cards}
    except VerifyError:
        return None
    kinds = {type(value) for value in values}
    if len(kinds) > 1 or len(comments) > 1:
        return None
    kind = kinds.pop()
    if kind is str:
        return fits.Column(key, f"{max(1, *map(len, values))}A", array=np.array(values))
    if kind is int and any(abs(value) >= 2 ** 63 for value in values):
        return None
    form = {bool: "L", int: "K", float: "D"}.get(kind)
    return None if form is None else fits.Column(key, form, array=np.array(values))


def read_table(hdul: fits.HDUList, count: int) -> tuple[list[list[str]] | None, str]:
    """Return the own cards of each of the ``count`` planes of a cube that MYRaf wrote, and what a user should know.

    ``None`` without a table; one with another number of rows belongs to other planes, and is not used.
    """
    for item in _storage.hdus(hdul):
        if not isinstance(item, fits.BinTableHDU) or item.name != TABLE or _LABEL not in item.columns.names:
            continue
        if item.header["NAXIS2"] != count:
            return None, (f"the table {TABLE} has {item.header['NAXIS2']} rows for {count} planes, so it is left out: "
                          "the planes have only what the header of the cube says")
        names = [name for name in item.columns.names if name != _LABEL]
        columns = {name: np.array(item.data[name]) for name in names}
        comments = {name: str(item.header.get(f"TCOMM{number}", ""))
                    for number, name in enumerate(item.columns.names, start=1)}
        return [_own_cards(row, columns, comments) for row in range(count)], ""
    return None, ""


def _own_cards(row: int, columns: dict[str, npt.NDArray[Any]], comments: dict[str, str]) -> list[str]:
    cards = [fits.Card(name, values[row].item(), comments[name]).image
             for name, values in columns.items() if name != _CARDS]
    return cards + [str(line).ljust(80) for line in columns.get(_CARDS, np.empty((row + 1, 0)))[row] if line]


def _curved_values(header: fits.Header, planes: npt.NDArray[np.float64], hdul: fits.HDUList | None, kind: str,
                   unit: str) -> npt.NDArray[np.float64] | None:
    """Return the values of an axis that is not linear (``WAVE-LOG``), or whose values are in a table (``-TAB``).

    ``None`` when they cannot be read, as those of one axis of the sky without the other.
    """
    alone = fits.Header()
    for key, value in header.items():
        found = re.fullmatch(r"(CRPIX|CRVAL|PV|PS)3(_\d+)?", key)
        if found:
            alone[f"{found[1]}1{found[2] or ''}"] = value
        elif key in ("RESTFRQ", "RESTWAV", "SPECSYS", "VELOSYS"):
            alone[key] = value
    alone["CTYPE1"], alone["CUNIT1"] = kind, unit
    alone["CDELT1"] = float(_storage.axis_matrix(header)[2, 2])
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FITSFixedWarning)
            wcs = WCS(alone, hdul, naxis=1)
        values = np.asarray(wcs.wcs_pix2world(planes[:, None], 1)[:, 0], dtype=np.float64)
        if unit:  # astropy gives metres and hertz; the last digits are lost on the way
            values = (values * wcs.wcs.cunit[0]).to_value(u.Unit(unit, format="fits"))
            values = np.array([float(f"{value:.13g}") for value in values])
    except (ValueError, KeyError, AssertionError, MemoryError) as exc:
        logger.debug("the third axis cannot be read: %s", exc)
        return None
    return values if np.isfinite(values).all() else None


def _time_name(word: str) -> bool:
    return word.startswith("TIME") or word in _SCALES or word in ("JD", "MJD")


def _is_time(axis: Axis) -> bool:
    """Return whether the axis is a time: by its name, or without one by its unit."""
    return _time_name(axis.name) or (axis.name == "AXIS3" and _seconds_in(axis.unit) is not None)


def _seconds_in(unit: str) -> float | None:
    """Return the seconds in a unit of time, also as programs write it (``sec``, ``S``, ``days``), else ``None``."""
    small = unit.lower()
    for name in (unit, small, small.removesuffix("s"), small.removesuffix("s").removesuffix("ec")):
        try:
            return float(u.Unit(name).to(u.s))
        except (ValueError, TypeError):  # no unit, or none of time
            continue
    return None


def _axis_times(header: fits.Header, axis: Axis, seconds: npt.NDArray[np.float64],
                start: Time | None) -> tuple[Time | None, bool]:
    """Return the moments of a time axis (``None``: nothing says when it begins), and whether they count from ``start``.

    They count from the reference time of the header. Without one the standard has MJD 0, but cameras
    mean the ``start`` of the cube, unless the values are a JD or an MJD themselves.
    """
    scale = _SCALES.get(axis.name, _timing.header_scale(header))
    seconds = seconds + _number(header, "TIMEOFFS")
    reference = reference_time(header, scale)
    if reference is not None:
        return reference + seconds * u.s, False
    days = seconds / 86400.0
    for form in ("mjd", "jd"):
        if axis.name == form.upper() or (start is not None and abs(days[0] - getattr(start, form)) < 1.5):
            return Time(days, format=form, scale=scale), False
    return (None, False) if start is None else (start + seconds * u.s, True)


def reference_time(header: fits.Header, scale: str) -> Time | None:
    """Return ``MJDREF``, ``JDREF`` or ``DATEREF``, in this order as in the standard; each can be in two parts."""
    for key, form in (("MJDREF", "mjd"), ("JDREF", "jd")):
        if key in header or f"{key}I" in header:
            whole, part = (key, "") if key in header else (f"{key}I", f"{key}F")
            days, rest = _number(header, whole), _number(header, part)
            if days or rest:  # 0: written by programs that fill in every keyword, and no time of a camera
                return Time(days, rest, format=form, scale=scale)
    try:
        return Time(str(header["DATEREF"]).strip(), scale=scale)
    except (KeyError, ValueError):
        return None


# ----- what the header says ------------------------------------------------------------


def cube_start(header: fits.Header) -> Time | None:
    """Return when a cube starts: the first date with a time of day, or MJD; ``None`` without one."""
    for key in _DATES:
        if "T" in str(header.get(key, "")) or (key == "DATE-OBS" and header.get("TIME-OBS", header.get("UT"))):
            try:
                return _timing.header_time(header, key)
            except HeaderKeyError:
                continue
    for key in _MJDS:
        if (value := _positive(header, key)) is not None:
            return Time(value, format="mjd", scale=_timing.header_scale(header))
    return None


def _bare_date(header: fits.Header) -> Time | None:
    """Return the midnight at which the day of ``DATE-OBS`` begins, or ``None`` without a date."""
    try:
        return _timing.header_time(header)
    except HeaderKeyError:
        return None


def _number(header: fits.Header, key: str) -> float:
    value = header.get(key)
    return float(value) if isinstance(value, (int, float)) else 0.0


def _positive(header: fits.Header, key: str) -> float | None:
    """Return the positive number in the keyword ``key``, else ``None``."""
    try:
        value = _header.number(header, key)
    except (HeaderKeyError, ValueError):
        return None
    return value if value is not None and np.isfinite(value) and value > 0 else None


def text(moment: Time, scale: str) -> str:
    """Return ``moment`` as in ``DATE-OBS``, with milliseconds, or microseconds if it has them."""
    own = getattr(moment, scale)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # ERFA calls years far from now "dubious"
        fine = str(Time(own, precision=6).isot)
    return fine.removesuffix("000")
