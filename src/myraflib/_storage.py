"""Reading and writing images: FITS file <-> ``CCDData``.

Rules (see the v4 plan, Core design):
- The unit comes from ``BUNIT``, otherwise ADU.
- Pixels keep the file's own type in memory.
- The header is kept whole. The WCS object is the source of truth for the WCS
  keywords; :func:`full_header` writes them back so they are never lost.
- ``MASK`` and ``UNCERT`` extensions are read and written when present, and so
  are lookup-table distortions (``CPDIS``/``D2IM`` keywords with their
  ``WCSDVARR``/``D2IMARR`` table extensions).
- On save, whole-number pixels use the smallest integer type that fits;
  pixels with fractions use float32; ``dtype=`` overrides.
- A file gets its name when it is whole (see ``_writing``).
- The WCS of an image has two axes. Further ones, which say what a plane of a cube
  is (its wavelength, its time), stay in the header; see :func:`two_axes`.
- An extension with ``INHERIT = T`` has the keywords of the primary header too.
  Writing to a file with more than one image is in ``_extensions``.
"""

from __future__ import annotations

import bz2
import gzip
import io
import logging
import math
import os
import re
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from typing import IO, Any

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.io import fits
from astropy.nddata import (
    CCDData,
    InverseVariance,
    NDUncertainty,
    StdDevUncertainty,
    VarianceUncertainty,
)
from astropy.wcs import WCS, FITSFixedWarning

from myraflib import _header, _writing
from myraflib.errors import Advice, CubeError, FileFormatError, MYRafError
from myraflib.utils import Checker

logger = logging.getLogger(__name__)

DEFAULT_UNIT = u.adu
MASK_EXTENSION = "MASK"
UNCERTAINTY_EXTENSION = "UNCERT"
EXTRAS = (MASK_EXTENSION, UNCERTAINTY_EXTENSION)
TABLES = ("WCSDVARR", "D2IMARR")  # of the distortions of a WCS
OWN_EXTENSIONS = (*EXTRAS, *TABLES)  # they are images in the file, but not of the sky

_UNCERTAINTY_TYPES: dict[str, type[NDUncertainty]] = {
    "StdDevUncertainty": StdDevUncertainty,
    "VarianceUncertainty": VarianceUncertainty,
    "InverseVariance": InverseVariance,
}

# Keywords that describe the stored array or the file structure, not the image;
# astropy writes them again on save.
_STORAGE_KEYWORDS = (
    "SIMPLE", "XTENSION", "BITPIX", "NAXIS", "NAXIS1", "NAXIS2", "NAXIS3", "EXTEND",
    "PCOUNT", "GCOUNT", "EXTNAME", "EXTVER", "INHERIT", "BZERO", "BSCALE", "BLANK", "CHECKSUM", "DATASUM",
)
# What an extension never takes over from the primary header, as in IRAF (fxf_match_str); NEXTEND counts extensions.
_NOT_INHERITED = {*_STORAGE_KEYWORDS, "", "COMMENT", "HISTORY", "DATE", "ORIGIN", "IRAF-TLM", "NEXTEND"}

STORAGE_KEYWORDS = _STORAGE_KEYWORDS  # public name, for hedit's refusal

# Keywords that describe a WCS (with an optional alternate-WCS letter).
_WCS_KEYWORD = re.compile(
    r"^(WCSAXES|CTYPE\d+|CUNIT\d+|CRPIX\d+|CRVAL\d+|CDELT\d+|CROTA\d+|CD\d+_\d+|PC\d+_\d+|PV\d+_\d+|PS\d+_\d+"
    r"|CQDIS\d+|CQERR\d+|DQ\d+(\..+)?|LONPOLE|LATPOLE|RADESYS|EQUINOX|EPOCH|WCSNAME|CRDER\d+|CSYER\d+"
    r"|A_ORDER|B_ORDER|AP_ORDER|BP_ORDER|A_DMAX|B_DMAX|A_\d+_\d+|B_\d+_\d+|AP_\d+_\d+|BP_\d+_\d+)[A-Z]?$"
)

# The keywords of the single axes, with their numbers.
_AXIS_KEYWORD = re.compile(r"^(?:(?:CTYPE|CUNIT|CRPIX|CRVAL|CDELT|CROTA|CNAME|CRDER|CSYER)(\d+)|(?:PV|PS)(\d+)_\d+"
                           r"|(?:CD|PC)(\d+)_(\d+))[A-Z]?$")

_SCALE_KEYWORD = re.compile(r"^(CD\d+_\d+|PC\d+_\d+|CDELT\d+|CROTA\d+)$")  # the three forms of the matrix

# Lookup-table distortion keywords; their tables live in WCSDVARR / D2IMARR extensions.
_LOOKUP_KEYWORD = re.compile(r"^(CPDIS\d|CPERR\d|DP\d\..+|D2IMDIS\d|D2IMERR\d|D2IM\d\..+|D2IMEXT)$")
LOOKUP_TABLES = ("cpdis1", "cpdis2", "det2im1", "det2im2")  # WCS attributes; (x, y) pairs by the axis they correct

# Digitized Sky Survey plate-solution keywords (astropy builds the WCS from them when present).
_DSS_KEYWORD = re.compile(r"^(AMDX\d+|AMDY\d+|PLTRA[HMS]|PLTDEC(SN|D|M|S)|PLTSCALE|[XY]PIXELSZ|PPO\d+|CNPIX\d)$")
_DSS_REQUIRED = (
    "PLTRAH", "PLTRAM", "PLTRAS", "PLTDECSN", "PLTDECD", "PLTDECM", "PLTDECS", "PLTSCALE",
    "XPIXELSZ", "YPIXELSZ", "CNPIX1", "CNPIX2", "PPO3", "PPO6",
    *(f"AMDX{i}" for i in range(1, 14)), *(f"AMDY{i}" for i in range(1, 14)),
)

# Integer types FITS can store, smallest first (uint16/uint32 via BZERO).
BLOCK = 2880  # bytes: FITS files are made of such blocks
PIECE = 2 ** 20  # bytes copied at a time
INTEGER_TYPES = (np.uint8, np.int16, np.uint16, np.int32, np.uint32, np.int64)


class Gzip(gzip.GzipFile):
    """A ``.gz`` file that knows whether it is damaged: astropy takes a wrong checksum for the end of the file."""

    problem: Exception | None = None  # the first one there was

    def read(self, size: int | None = -1) -> bytes:
        try:
            return super().read(size)
        except (OSError, EOFError, zlib.error) as exc:
            self.problem = self.problem or exc
            raise

    def check(self) -> None:
        """Read what is left, to the checksum at the end. If the content is not what was packed, raise the error."""
        with suppress(OSError, EOFError, zlib.error):
            while self.problem is None and self.read(2 ** 20):
                pass
        if self.problem is not None and not str(self.problem).startswith("Not a gzipped file"):  # it may follow the end
            raise self.problem


def is_gzip(path: Path) -> bool:
    with open(path, "rb") as file:
        return file.read(2) == b"\x1f\x8b"


@contextmanager
def opened(path: Path, whole: bool = False, **how: Any) -> Iterator[fits.HDUList]:
    """Open a FITS file to read it. Whatever is wrong with the file raises a ``FileFormatError`` that names it.

    astropy has no error of its own for a damaged file: each kind of damage, and of compression, raises another one.
    With ``whole``, for reading the pixels, a ``.gz`` file is read to its end and compared with its checksum.
    """
    try:
        with (Gzip(path) if whole and is_gzip(path) else nullcontext(path)) as source, \
                fits.open(source, **how) as hdul:
            yield hdul
            if isinstance(source, Gzip):
                source.check()
    except (MYRafError, MemoryError):
        raise
    except Exception as exc:
        reason = getattr(exc, "strerror", None) or str(exc).partition(". ")[0]  # the other sentences are about its use
        raise FileFormatError(f"{path}: cannot be read as FITS ({reason})") from exc


def hdus(hdul: fits.HDUList) -> Iterator[Any]:
    """Yield the HDUs of an open file, as the file itself does, but stop at a header that is not valid.

    astropy does not know the size of such an HDU. It goes on somewhere else in the file, and in a compressed one
    it begins again at the start, for ever.
    """
    for number, item in enumerate(hdul):
        if not hasattr(item, "fileinfo"):  # only astropy's classes for such HDUs are without it
            raise FileFormatError(f"{hdul.filename()}: cannot be read as FITS (HDU {number} has no valid header)")
        yield item


def hdu_index(hdul: fits.HDUList, hdu: int | str) -> int:
    """Return the index of the HDU that was asked for, by its number or its name."""
    name = re.fullmatch(r"(.+?)\s*,\s*([0-9]+)", hdu) if isinstance(hdu, str) else None  # "SCI,2": and its EXTVER
    try:
        index: int = hdul.index_of(hdu if name is None else (name[1], int(name[2])))
        hdul[index]
    except (KeyError, IndexError) as exc:
        raise FileFormatError(f"{hdul.filename()}: HDU {hdu!r} not found") from exc
    return index


def image_hdu_index(hdul: fits.HDUList, hdu: int | str | None) -> int:
    """Return the index of the HDU to read: the one asked for, or the first with an image of two or more axes.

    When none has two, the first with one axis (a spectrum) is taken.
    """
    if hdu is not None:
        return hdu_index(hdul, hdu)
    line = None
    for index, item in enumerate(hdus(hdul)):
        if is_image(item) and item.name not in OWN_EXTENSIONS:
            if item.header["NAXIS"] > 1:
                return index
            line = index if line is None else line
    if line is None:
        raise FileFormatError(f"{hdul.filename()}: the file has no image data")
    return line


def _image_hdu(hdul: fits.HDUList, hdu: int | str | None) -> Any:
    """Return the HDU to read (see :func:`image_hdu_index`); refuse one that is not an image with two axes."""
    item = hdul[image_hdu_index(hdul, hdu)]
    if not is_image(item):  # only one that was asked for
        raise FileFormatError(f"{hdul.filename()}: HDU {hdu!r} has no image data")
    if (naxis := item.header["NAXIS"]) == 3:
        raise CubeError(f"{hdul.filename()}: a cube, not an image",
                        advice=Advice("read it with {}", method="FitsArray.from_cube"))
    if naxis != 2:
        raise FileFormatError(f"{hdul.filename()}: an image needs 2-D data, got {naxis}-D")
    return item


def is_image(item: Any) -> bool:
    """Return True if an HDU is an image with pixels; it is decided from the header, so none are read."""
    return isinstance(item, (fits.PrimaryHDU, fits.ImageHDU, fits.CompImageHDU)) and _has_pixels(item.header)


def _has_pixels(header: fits.Header) -> bool:
    """Return True if an HDU with ``header`` holds pixel data (``NAXIS`` > 0 and no axis of length 0)."""
    naxis = int(header.get("NAXIS", 0))
    return naxis > 0 and all(int(header.get(f"NAXIS{axis}", 0)) > 0 for axis in range(1, naxis + 1))


def read_header(path: Path, hdu: int | str | None = None) -> fits.Header:
    """Return the header ``full_header(load(path, hdu))`` gives, reading the header only, not the pixels."""
    with opened(path, lazy_load_hdus=True) as hdul:
        header = _described(hdul, _image_hdu(hdul, hdu))
        wcs = wcs_from_header(header, hdul if lookup_keywords(header) else None)
    return _header_with(header, wcs, _unit_from_header(header))


def extension_name(item: Any) -> str:
    """Return the name of an extension, or ``""``: the primary HDU has none, nor has one that says how it is packed."""
    return "" if isinstance(item, fits.PrimaryHDU) or item.name == "COMPRESSED_IMAGE" else str(item.name)


def _described(hdul: fits.HDUList, item: Any) -> fits.Header:
    """Return the header of the image ``item`` without what describes the file; an extension keeps its name."""
    header = item.header.copy()
    header.extend(inherited(header, hdul[0].header if item is not hdul[0] else None).cards)
    kept = {"EXTNAME", "EXTVER"} if extension_name(item) else set()
    for keyword in _STORAGE_KEYWORDS:
        if keyword not in kept:
            header.remove(keyword, ignore_missing=True)
    return header


def inherited(own: fits.Header, primary: fits.Header | None) -> fits.Header:
    """Return the cards that an extension with the header ``own`` takes over from the ``primary`` header.

    As in IRAF: with ``INHERIT = T``, from a primary HDU without pixels, and what the extension does not say itself.
    """
    return fits.Header([card for card in _offered(own, primary).cards if card.keyword not in own])


def _offered(own: fits.Header, primary: fits.Header | None) -> fits.Header:
    """Return the cards of the ``primary`` header that count for the extension if it does not have them itself."""
    if primary is None or own.get("INHERIT") is not True or primary.get("NAXIS") != 0:
        return fits.Header()
    return fits.Header([card for card in primary.cards if card.keyword not in _NOT_INHERITED])


def own_cards(header: fits.Header, own: fits.Header, primary: fits.Header | None) -> tuple[fits.Header, bool | None]:
    """Return the cards of the new ``header`` that an extension has to have itself, and its new ``INHERIT``.

    ``own`` is the header it has in the file. What it takes over from the ``primary`` header stays there. When the new
    header lacks one of those cards, the extension cannot take over anything any more, and has everything itself.
    """
    def said(cards: fits.Header, key: str) -> list[tuple[Any, str]]:
        return [(card.value, card.comment) for card in cards.cards if card.keyword == key]

    offered = _offered(own, primary)
    if any(key not in header for key in offered):
        return header, False
    result = header.copy()
    for key in dict.fromkeys(offered):
        if key not in own and said(header, key) == said(offered, key):
            result.remove(key, remove_all=True)
    return result, own.get("INHERIT")


def update_header(path: Path, hdu: int | str | None, change: Callable[[fits.Header], fits.Header]) -> None:
    """Replace the image header in ``path`` with ``change(header)``, in the file itself; the pixels are untouched.

    The image is the one :func:`load` reads. Keywords ``change`` removed are
    removed, others set; ``HISTORY`` and ``COMMENT`` cards it added are
    appended, and ``COMMENT`` cards it removed are removed.
    Plain, gzip and fpack files are updated; bzip2 files cannot be.

    A header that takes as much room as before is written over the old one. Otherwise the
    file is written anew, and takes the place of the old one when it is whole. The other
    HDUs stay as they are, byte by byte: astropy would give each of them a new checksum.
    """
    if path.suffix.lower() == ".bz2":
        raise FileFormatError(f"{path.name}: a bzip2 file cannot be edited in place",
                              advice=Advice("write a copy ({})", "save_to", ...))
    Checker.writable([path])
    with opened(path, whole=True) as hdul:  # a damaged .gz file would get a checksum that is right
        index = image_hdu_index(hdul, hdu)
        item = hdul[index]
        header, place, packed = item.header.copy(), item.fileinfo(), isinstance(item, fits.CompImageHDU)
        primary = hdul[0].header.copy() if item is not hdul[0] else None
    whole = header.copy()
    whole.extend(inherited(header, primary).cards)
    edited, inherits = own_cards(change(whole), header, primary)
    inherit = {"INHERIT": False} if inherits is False else {}
    _take_cards(header, edited)
    header.update(inherit)
    if not packed and not is_gzip(path) and len(str(header)) == place["datLoc"] - place["hdrLoc"]:
        _writing.remove_leftovers(path.parent)
        with fits.open(path) as hdul:
            item = hdul[index]
            _take_cards(item.header, edited)
            item.header.update(inherit)
            if "CHECKSUM" in item.header:
                item.add_checksum()
            text = item.header.tostring().encode("ascii")
        with open(path, "r+b") as file:
            file.seek(place["hdrLoc"])
            file.write(text)
        return
    with _writing.replacing(path) as new:
        with fits.open(path, memmap=False) as hdul:  # an error would keep a map of the file, and Windows the file
            header = hdul[index].header
            _take_cards(header, edited)
            header.update(inherit)
            edited_hdu = content(hdul[index], checksum="CHECKSUM" in header)  # it would keep the old one, wrong now
        with bytes_of(path) as stream, packed_to(new) as out:
            assert stream is not None
            copy_bytes(path, stream, out, 0, place["hdrLoc"])
            out.write(edited_hdu)
            copy_bytes(path, stream, out, place["datLoc"] + place["datSpan"], None)
        _writing.keep_access(path, new)


def _take_cards(header: fits.Header, edited: fits.Header) -> None:
    """Give ``header`` the cards of ``edited``, except those that describe the stored array (see `update_header`)."""
    fixed = set(_STORAGE_KEYWORDS) | {"HISTORY", "COMMENT", "XTENSION", "PCOUNT", "GCOUNT", "EXTNAME"}
    wanted: dict[str, list[fits.Card]] = {}
    for card in edited.cards:
        if card.keyword and card.keyword not in fixed:
            wanted.setdefault(card.keyword, []).append(card)
    for key in [key for key in dict.fromkeys(header) if key and key not in wanted and key not in fixed]:
        header.remove(key, remove_all=True)
    # A keyword may appear more than once: the n-th card replaces the n-th card, never the first one again.
    for key, cards in wanted.items():
        count = header.count(key) if key in header else 0
        for number, card in enumerate(cards):
            if number < count:
                header[(key, number)] = (card.value, card.comment)
            else:
                header.append((key, card.value, card.comment), end=True)
        for number in range(count - 1, len(cards) - 1, -1):  # extra copies the edit dropped
            del header[(key, number)]
    for value in list(edited.get("HISTORY", []))[len(header.get("HISTORY", [])):]:
        header.add_history(str(value))
    old, new = ([str(value) for value in cards.get("COMMENT", [])] for cards in (header, edited))
    if new[:len(old)] != old:  # not only added at the end: write them all again
        header.remove("COMMENT", remove_all=True)
        old = []
    for value in new[len(old):]:
        header.add_comment(value)


def same_pixels(old: CCDData, new: CCDData) -> bool:
    """Return True if ``new`` has the same pixels, mask and uncertainty as ``old`` (so only the header changed)."""
    def same(a: Any, b: Any) -> bool:
        if a is None or b is None:
            return a is None and b is None
        a, b = np.asarray(a), np.asarray(b)
        return bool(a.shape == b.shape and a.dtype == b.dtype and np.array_equal(a, b, equal_nan=a.dtype.kind == "f"))

    return (same(old.data, new.data) and same(old.mask, new.mask)
            and same(None if old.uncertainty is None else old.uncertainty.array,
                     None if new.uncertainty is None else new.uncertainty.array))


def stored_shape(path: Path, hdu: int | str | None = None) -> tuple[tuple[int, ...], int]:
    """Return ``(shape, bytes per pixel)`` of the image :func:`load` reads from ``path`` (rows first).

    Only headers are read, no pixels.
    """
    with opened(path, lazy_load_hdus=True) as hdul:
        header = _image_hdu(hdul, hdu).header
        return (int(header["NAXIS2"]), int(header["NAXIS1"])), abs(int(header["BITPIX"])) // 8


def stored_size(path: Path, hdu: int | str | None = None) -> tuple[int, int]:
    """Return ``(pixels, bytes per pixel)`` of the image in ``path`` (see :func:`stored_shape`)."""
    shape, size = stored_shape(path, hdu)
    return math.prod(shape), size


def _safe_wcs_header(header: fits.Header) -> fits.Header:
    """Return ``header`` without DSS plate keywords unless the full set is there.

    An incomplete DSS plate solution (e.g. a lone ``AMDX1``) makes astropy's
    wcslib corrupt memory and crash the process, so it is never passed on.
    """
    if all(keyword in header for keyword in _DSS_REQUIRED):
        return header
    present = [key for key in header if _DSS_KEYWORD.match(key)]
    if not present:
        return header
    logger.warning("incomplete DSS plate solution in header; ignoring its keywords for the WCS")
    safe = header.copy()
    for keyword in present:
        safe.remove(keyword, ignore_missing=True, remove_all=True)
    return safe


def last_axis(key: str) -> int:
    """Return the number of the WCS axis that the keyword ``key`` describes, the higher one of two; 0 for none."""
    found = _AXIS_KEYWORD.match(key)
    return max(int(number) for number in found.groups() if number) if found else 0


def two_axes(header: fits.Header, plane: float = 1.0) -> fits.Header:
    """Return ``header`` with the first two axes of its WCS only, as they are at ``plane`` (from 1) of the third axis.

    Pixels of an image without a third axis are at 1 there. If the position on the sky depends on
    the plane, ``CRPIX1`` and ``CRPIX2`` are moved. An image that has other axes than these gets no WCS.
    """
    if not any(last_axis(key) > 2 for key in header):
        return header
    flat = header.copy()
    if not _on_first_axes(header):
        for key in [key for key in dict.fromkeys(flat) if last_axis(key) or key == "WCSAXES"]:
            flat.remove(key, remove_all=True)
        return flat
    matrix = axis_matrix(header)
    centres = [_number(header, f"CRPIX{axis}", 0.0) for axis in range(3, len(matrix) + 1)]
    places = np.array([plane] + [1.0] * (len(matrix) - 3)) - centres
    moved = matrix[:2, 2:] @ places
    if moved.any() and np.linalg.det(matrix[:2, :2]):
        for axis, shift in enumerate(np.linalg.solve(matrix[:2, :2], moved), start=1):
            flat[f"CRPIX{axis}"] = _number(header, f"CRPIX{axis}", 0.0) - float(shift)
    for key in [key for key in dict.fromkeys(flat) if last_axis(key) > 2]:
        flat.remove(key, remove_all=True)
    for key in [key for key in flat if re.fullmatch(r"WCSAXES[A-Z]?", key)]:
        flat[key] = 2
    return flat


def _on_first_axes(header: fits.Header) -> bool:
    """Return whether the pixels of an image are along the first two axes of its WCS.

    IRAF can cut an image out of a cube along x or y. The WCS still has the axes of the cube then, and
    ``WAXMAP01`` has two numbers for each: the axis of the image, from 1 (0: cut away), and a place.
    """
    places = str(header.get("WAXMAP01", "")).split()
    return len(places) < 4 or (places[0], places[2]) == ("1", "2")


def axis_matrix(header: fits.Header) -> npt.NDArray[np.float64]:
    """Return the matrix from pixels to the units of the axes of a WCS: ``CDi_j``, or ``CDELTi`` times ``PCi_j``.

    Each axis has the one or the other: a cube can have ``CD`` for the sky and ``CDELT3`` for its planes.
    """
    axes = range(1, max([2, *(last_axis(key) for key in header if not key[-1:].isalpha())]) + 1)

    def row(axis: int) -> list[float]:
        if any(f"CD{axis}_{j}" in header for j in axes):
            return [_number(header, f"CD{axis}_{j}", 0.0) for j in axes]
        step = _number(header, f"CDELT{axis}", 1.0)
        return [step * _number(header, f"PC{axis}_{j}", float(axis == j)) for j in axes]

    return np.array([row(axis) for axis in axes])


def _number(header: fits.Header, key: str, default: float) -> float:
    """Return the number in the keyword ``key``, or ``default`` when there is none."""
    value = header.get(key, default)
    return float(value) if isinstance(value, (int, float)) else default


def is_wcs_keyword(key: str) -> bool:
    """Return True if ``key`` belongs to a WCS: standard, SIP, DSS plate solution or lookup-table distortion."""
    return bool(_WCS_KEYWORD.match(key) or _DSS_KEYWORD.match(key) or _LOOKUP_KEYWORD.match(key))


def has_lookup_tables(wcs: WCS | None) -> bool:
    """Return True if ``wcs`` has lookup-table distortions (``CPDIS`` / ``D2IM``)."""
    return wcs is not None and any(getattr(wcs, name) is not None for name in LOOKUP_TABLES)


def lookup_keywords(header: fits.Header) -> list[str]:
    return [key for key in header if _LOOKUP_KEYWORD.match(key)]


def _without_lookup(header: fits.Header) -> fits.Header:
    stripped = header.copy()
    for keyword in lookup_keywords(header):
        stripped.remove(keyword, ignore_missing=True, remove_all=True)
    return stripped


def wcs_from_header(header: fits.Header, hdul: fits.HDUList | None = None, warn: bool = True) -> WCS | None:
    """Return the celestial WCS described by ``header``, or ``None``.

    Lookup-table distortions are read from ``hdul``, the open file the header
    came from. Without it (a header on its own) the WCS is built without them,
    with a warning unless ``warn`` is False.
    """
    import warnings

    safe = two_axes(_safe_wcs_header(header))
    if lookup_keywords(safe) and hdul is None:
        if warn:
            logger.warning("header names lookup-table distortions (CPDIS/D2IM) but not their tables; "
                           "using the WCS without them")
        safe = _without_lookup(safe)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FITSFixedWarning)
        try:
            wcs = WCS(safe, hdul) if hdul is not None else WCS(safe)
        except (ValueError, MemoryError, KeyError) as exc:  # wcslib errors subclass ValueError
            logger.warning("WCS in header cannot be used (%s); continuing without WCS", exc)
            return None
    return wcs if wcs.has_celestial else None


def read_pixels(path: Path, hdu: Any, lines: slice | None = None) -> npt.NDArray[Any]:
    """Return the pixels of ``hdu``, or only its ``lines``; it belongs to the file ``path``, open with :func:`opened`.

    A file that ends too early (a broken download, a full disk) opens with a
    warning only, and fails here. The error says so, and how many bytes there are.
    """
    try:
        return np.asarray(hdu.data if lines is None else hdu.section[lines])
    except Exception as exc:
        place = hdu.fileinfo()
        place["file"].seek(0, os.SEEK_END)
        size, needed = place["file"].tell(), place["datLoc"] + place["datSpan"]
        if size < needed:
            raise FileFormatError(f"{path}: the file is incomplete: {size} of {needed} bytes") from exc
        raise


def load(path: Path, hdu: int | str | None = None, lines: slice | None = None) -> CCDData:
    """Read an image from ``path`` (plain, ``.gz``, ``.bz2`` or fpack ``.fz``).

    With ``lines`` only these of the pixels and the mask are read, and no uncertainty. The header and the
    WCS are those of the whole image.
    """
    with opened(path, whole=True, memmap=False) as hdul:
        image = _image_hdu(hdul, hdu)
        # Keep the file's pixel type, in the machine's byte order (FITS stores big-endian).
        data = read_pixels(path, image, lines)
        data = data.astype(data.dtype.newbyteorder("="), copy=False)
        header = _described(hdul, image)
        wcs = wcs_from_header(header, hdul if lookup_keywords(header) else None)
        mask = None
        if (mask_hdu := extension_of(hdul, image, MASK_EXTENSION)) is not None:
            mask = read_pixels(path, mask_hdu, lines).astype(bool)
        uncertainty = None
        if lines is None and (unc_hdu := extension_of(hdul, image, UNCERTAINTY_EXTENSION)) is not None:
            kind = _UNCERTAINTY_TYPES.get(unc_hdu.header.get("UTYPE", ""), StdDevUncertainty)
            uncertainty = kind(read_pixels(path, unc_hdu))
        unit = _unit_from_header(header)
        logger.debug("loaded %s (HDU %d, dtype %s, unit %s)", path, hdul.index(image), data.dtype, unit)
        return CCDData(data, unit=unit, meta=header, wcs=wcs, mask=mask, uncertainty=uncertainty)


def lines_of(ccd: CCDData, lines: slice) -> CCDData:
    """Return some lines of an image as :func:`load` gives them: with the header and the WCS of the whole image."""
    return CCDData(ccd.data[lines], unit=ccd.unit, meta=ccd.meta, wcs=ccd.wcs,
                   mask=None if ccd.mask is None else ccd.mask[lines])


def extension_of(hdul: fits.HDUList, image: Any, name: str, warn: bool = True) -> Any:
    """Return the extension ``name`` (a mask or an uncertainty) of the HDU ``image``, or ``None``.

    The only image of a file takes the first one. Where there are several images, it is the one with the
    ``EXTVER`` of ``image``. When these numbers do not tell them apart, none is taken: a mask of another
    image would leave out the wrong pixels without a word.
    """
    items = list(hdus(hdul))
    found = [item for item in items if item.name == name and is_image(item)]
    if not found or image.name in EXTRAS:
        return None
    others = [item for item in items if item is not image and is_image(item) and item.name not in OWN_EXTENSIONS]
    if not others:
        return found[0]
    mine = [item for item in found if item.ver == image.ver]
    if len(mine) > 1 or mine and image.ver in [item.ver for item in others]:
        if warn:
            logger.warning("%s: which image each %s extension belongs to is not clear from EXTVER; it is left out",
                           hdul.filename(), name)
        return None
    return mine[0] if mine else None


def _unit_from_header(header: fits.Header) -> u.UnitBase:
    """Return the unit in ``BUNIT``, or ADU when it is missing or unreadable."""
    bunit = header.get("BUNIT")
    if not bunit:
        return DEFAULT_UNIT
    try:
        return u.Unit(str(bunit).strip(), parse_strict="raise")
    except ValueError:
        logger.warning("unreadable BUNIT %r, using ADU", bunit)
        return DEFAULT_UNIT


def full_header(ccd: CCDData) -> fits.Header:
    """Return the image header with the current WCS and unit written back into it."""
    return _header_with(_header.copied(ccd.meta), ccd.wcs, ccd.unit)


def _header_with(header: fits.Header, wcs: WCS | None, unit: u.UnitBase) -> fits.Header:
    """Write ``wcs`` and ``unit`` into ``header`` (changed in place) and return it (see :func:`full_header`)."""
    if wcs is not None and not _same_wcs(wcs, wcs_from_header(header, warn=False)):
        # The WCS was changed by a transform: replace every old WCS keyword
        # (CD and PC forms, SIP terms, DSS plate solution, ...). Leaving old
        # keywords next to new ones crashes astropy's wcslib on reading.
        cards = _wcs_cards(wcs)
        further = further_axes(header, "CDELT{0}" if "CDELT1" in cards else "CD{0}_{0}")
        for keyword in [key for key in header if _WCS_KEYWORD.match(key) or _DSS_KEYWORD.match(key)]:
            header.remove(keyword, ignore_missing=True, remove_all=True)
        header.update(cards)
        header.update(further)
    # Lookup-table keywords always follow the WCS object (to_header leaves them out).
    for keyword in lookup_keywords(header):
        header.remove(keyword, ignore_missing=True, remove_all=True)
    if wcs is not None and has_lookup_tables(wcs):
        for card in wcs.to_fits(relax=True)[0].header.cards:
            if _LOOKUP_KEYWORD.match(card.keyword):
                header.append(card)
    try:
        header["BUNIT"] = unit.to_string("fits")
    except ValueError:  # not a FITS standard unit (e.g. electron, from cosmic_clean): astropy's own name
        header["BUNIT"] = unit.to_string()
    return header


def _wcs_cards(wcs: WCS) -> fits.Header:
    """Return the cards of ``wcs`` with its matrix as ``CDi_j``, as IRAF writes it.

    astropy writes ``PCi_j`` and ``CDELTi``. IRAF does not know ``PCi_j``, and would take 1 degree per pixel.
    A polynomial between the two (that of a survey plate) is written for degrees. One that cannot be,
    ``TPV`` with a ``CDELT``, keeps astropy's form, because ``CDi_j`` would change the positions.
    """
    cards = wcs.to_header(relax=True)
    if any(cards.get(f"CDELT{axis}", 1.0) != 1.0 for axis in (1, 2)) and _has_polynomial(cards):
        if not _polynomial_in_degrees(cards):
            return cards
    matrix = axis_matrix(cards)
    written = fits.Header([card for card in cards.cards if not _SCALE_KEYWORD.match(card.keyword)])
    for (row, column), value in np.ndenumerate(matrix):
        if value:
            written[f"CD{row + 1}_{column + 1}"] = (float(value), "Coordinate transformation matrix element")
    return written


def _has_polynomial(cards: fits.Header) -> bool:
    """Return whether a WCS has a distortion after its matrix, which works in the units before ``CDELTi``."""
    projection = str(cards.get("CTYPE1", ""))[5:8]
    return "CQDIS1" in cards or "CQDIS2" in cards or projection in ("TPV", "TPD", "TPU", "TNX", "ZPX")


def _polynomial_in_degrees(cards: fits.Header) -> bool:
    """Scale the polynomial of a survey plate (``DQi``, changed in place) to work after ``CDELTi``.

    Return False, with ``cards`` as they were, when it has other terms than astropy writes for such a plate.
    """
    steps, scaled = {str(axis): _number(cards, f"CDELT{axis}", 1.0) for axis in (1, 2)}, {}
    for key in [key for key in cards if re.match(r"DQ\d", key)]:
        value = cards[key]
        if term := re.fullmatch(r"DQ[12]\.AUX\.[12]\.COEFF\.([12])", key):  # what goes into the polynomial
            scaled[key] = value / steps[term[1]]
        elif term := re.fullmatch(r"DQ([12])\.TPD\.FWD\.\d+", key):  # what comes out
            scaled[key] = value * steps[term[1]]
        elif not (re.fullmatch(r"DQ[12]\.AUX\.[12]\.COEFF\.0", key) or
                  (key[4:], value) in (("NAXES", 2), ("AXIS.1", 1), ("AXIS.2", 2), ("DOCORR", 0))):
            return False
    for key, value in scaled.items():
        cards[key] = value
    return bool(scaled)


def further_axes(header: fits.Header, step: str = "CD{0}_{0}") -> fits.Header:
    """Return the cards of the WCS axes after the second, to stand next to :func:`_wcs_cards`.

    ``step`` is the keyword for the step from pixel to pixel: ``CDELTi`` does not count next to ``CDi_j``.
    """
    kept = fits.Header([card for card in header.cards
                        if last_axis(card.keyword) > 2 and not _SCALE_KEYWORD.match(card.keyword)])
    if kept:
        matrix = axis_matrix(header)
        for axis in range(3, len(matrix) + 1):
            kept[step.format(axis)] = float(matrix[axis - 1, axis - 1])
        kept["WCSAXES"] = len(matrix)
    return kept


def _same_wcs(new: WCS, old: WCS | None) -> bool:
    """Return True if ``new`` describes the same WCS as ``old`` (so the header can stay as it is)."""
    if old is None:
        return False
    first, second = _wcs_cards(new), _wcs_cards(old)
    if list(first) != list(second):
        return False
    for one, two in zip(first.values(), second.values(), strict=True):
        numbers = isinstance(one, float) and isinstance(two, float)  # whose last digits are rounded in a header
        if one != two and not (numbers and math.isclose(one, two, rel_tol=1e-12)):
            return False
    return True


def smallest_dtype(data: npt.NDArray[np.generic]) -> np.dtype[np.generic]:
    """Return the smallest type that stores ``data`` without loss.

    Whole numbers get the smallest FITS integer type that fits; anything with
    fractions, NaN or infinity gets float32.
    """
    if data.dtype == np.bool_:
        return np.dtype(np.uint8)
    if data.size == 0:
        return np.dtype(np.float32) if data.dtype.kind == "f" else data.dtype
    if data.dtype.kind == "f":
        if not np.all(np.isfinite(data)) or not np.array_equal(data, np.round(data)):
            return np.dtype(np.float32)
    lo, hi = int(data.min()), int(data.max())
    for candidate in INTEGER_TYPES:
        info = np.iinfo(candidate)
        if lo >= info.min and hi <= info.max:
            return np.dtype(candidate)
    return np.dtype(np.float64)


def _whole_numbers(data: npt.NDArray[Any], target: np.dtype[Any], path: Path) -> npt.NDArray[Any]:
    """Return ``data`` in the integer type ``target``, for the file ``path``.

    Decimals are cut off, as IRAF does. A value that does not fit becomes the
    nearest limit of the type, and the log says how many did: a plain
    ``astype`` (and IRAF) would make 4464 of 70000. NaN is refused.
    """
    name = path.name
    if data.dtype.kind == "f" and (missing := int(np.count_nonzero(np.isnan(data)))):
        raise ValueError(f"{name}: {missing} of {data.size} pixels are NaN, which {target} cannot hold: "
                         "choose a type like float32")
    limits = np.iinfo(target)
    whole = np.trunc(data) if data.dtype.kind == "f" else data
    # The highest number is 2**n - 1, which a float may not hold exactly; 2**n it always does.
    high = whole >= float(limits.max + 1) if data.dtype.kind == "f" else whole > limits.max
    low = whole < limits.min
    with np.errstate(invalid="ignore"):
        result = data.astype(target)
    result[high], result[low] = limits.max, limits.min
    if count := int(np.count_nonzero(high) + np.count_nonzero(low)):
        logger.warning("%s: %d of %d pixels do not fit %s (%d to %d) and were cut to these limits",
                       name, count, data.size, target, limits.min, limits.max)
    return result


def in_type(data: npt.NDArray[Any], target: np.dtype[Any], path: Path) -> npt.NDArray[Any]:
    """Return ``data`` in the type ``target``, for the file ``path`` (see :func:`_whole_numbers`)."""
    return _whole_numbers(data, target, path) if target.kind in "iu" else data.astype(target)


def save(ccd: CCDData, path: Path, overwrite: bool = False, dtype: npt.DTypeLike | None = None) -> None:
    """Write ``ccd`` to ``path`` with its header, WCS, mask and uncertainty.

    ``dtype`` is the type of the pixels, and of the uncertainty too unless it is
    an integer type: like the sigma images of IRAF, an uncertainty is never
    stored as whole numbers.
    """
    Checker.overwrite([path], overwrite)
    image = new_file(ccd, path, dtype)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _writing.replacing(path) as new:
        image.writeto(new)
        Checker.overwrite([path], overwrite)  # one that came in the meantime
    logger.debug("saved %s", path)


def new_file(ccd: CCDData, path: Path, dtype: npt.DTypeLike | None = None) -> fits.HDUList:
    """Return what :func:`save` writes to ``path``; the name tells how the image is compressed."""
    pixels, header = stored(ccd, path, dtype)
    if path.name.lower().endswith(".fz"):
        hdus = [fits.PrimaryHDU(), compressed(pixels, header)]
    else:
        hdus = [fits.PrimaryHDU(data=pixels, header=header)]
    for keyword in ("EXTNAME", "EXTVER"):  # the names an image had in another file
        hdus[-1].header.remove(keyword, ignore_missing=True)
    hdus += [hdu for name in EXTRAS if (hdu := extra_hdu(ccd, name, dtype)) is not None]
    return fits.HDUList([*hdus, *table_hdus(ccd)])


def stored(ccd: CCDData, path: Path, dtype: npt.DTypeLike | None = None) -> tuple[npt.NDArray[Any], fits.Header]:
    """Return the pixels of ``ccd`` in the type they have in the file ``path``, and the header without its storage."""
    data = np.asarray(ccd.data)
    target = np.dtype(dtype) if dtype is not None else smallest_dtype(data)
    # The smallest type is chosen so that everything fits.
    pixels = data.astype(target) if dtype is None else in_type(data, target, path)
    header = full_header(ccd)
    for keyword in _STORAGE_KEYWORDS:
        header.remove(keyword, ignore_missing=True)
    logger.debug("%s: the pixels are written as %s", path, target)
    return pixels, header


def compressed(pixels: npt.NDArray[Any], header: fits.Header) -> fits.CompImageHDU:
    """Return an image as fpack makes it, without loss (floats are never quantised)."""
    return fits.CompImageHDU(data=pixels, header=header, compression_type="GZIP_2", quantize_level=0.0)


def extra_hdu(ccd: CCDData, name: str, dtype: npt.DTypeLike | None = None) -> fits.ImageHDU | None:
    """Return the extension with the mask or the uncertainty of ``ccd``, or ``None`` when it has none."""
    if name == MASK_EXTENSION:
        return None if ccd.mask is None else fits.ImageHDU(data=np.asarray(ccd.mask).astype(np.uint8), name=name)
    if ccd.uncertainty is None:
        return None
    target = np.dtype(dtype) if dtype is not None else None
    values = np.asarray(ccd.uncertainty.array).astype(target if target is not None and target.kind == "f"
                                                      else np.float32)
    hdu = fits.ImageHDU(data=values, name=name)
    hdu.header["UTYPE"] = type(ccd.uncertainty).__name__
    return hdu


def table_hdus(ccd: CCDData) -> list[fits.ImageHDU]:
    """Return the tables of the distortions of the WCS, numbered from 1 as its keywords say."""
    if not has_lookup_tables(ccd.wcs):
        return []
    return [hdu for hdu in ccd.wcs.to_fits(relax=True)[1:] if isinstance(hdu, fits.ImageHDU)]


# ----- bytes -----------------------------------------------------------------------------


def content(hdu: Any, checksum: bool = False) -> memoryview:
    """Return an HDU as it is written to a file."""
    stream = io.BytesIO()
    if isinstance(hdu, fits.PrimaryHDU):
        fits.HDUList([hdu]).writeto(stream, checksum=checksum)
        return stream.getbuffer()
    # astropy writes no extension without a primary HDU
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(stream, checksum=checksum)
    return stream.getbuffer()[BLOCK:]


@contextmanager
def bytes_of(path: Path | None) -> Iterator[IO[bytes] | None]:
    """Open a file to read what it holds, unpacked if it is compressed; ``None`` gives nothing."""
    if path is None:
        yield None
        return
    with open(path, "rb") as file:
        packed = file.read(3) == b"BZh"
    stream: Any = Gzip(path) if is_gzip(path) else bz2.open(path) if packed else open(path, "rb")
    with stream:
        yield stream


def packed_to(path: Path) -> Any:
    """Open a file to write; its name says how it is compressed, as in astropy."""
    suffix = path.suffix.lower()
    return gzip.open(path, "wb") if suffix == ".gz" else bz2.open(path, "wb") if suffix == ".bz2" else open(path, "wb")


def copy_bytes(path: Path, stream: IO[bytes], out: IO[bytes], start: int, end: int | None) -> None:
    """Copy the bytes from ``start`` to ``end`` (``None``: all that are left) of the file ``path``."""
    left = None if end is None else end - start
    while True:
        try:  # an error of the other file is about the disk
            if not (stream.tell() == start or stream.seek(start) == start):
                break
            piece = stream.read(PIECE if left is None else min(PIECE, left))
            if not piece and left is None and isinstance(stream, Gzip):
                stream.check()
        except (OSError, EOFError, zlib.error) as exc:
            raise FileFormatError(f"{path}: cannot be read as FITS ({exc})") from exc
        if not piece:
            if left:
                raise FileFormatError(f"{path}: the file ends too early, {left} bytes are missing")
            break
        out.write(piece)
        start += len(piece)
        left = None if left is None else left - len(piece)
