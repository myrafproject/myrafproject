"""Files with several images: finding them, and writing some of them without touching the rest.

An image of such a file is named by the number of its HDU, as in IRAF: ``mosaic.fits[2]``.

In place, the HDUs that do not change are copied byte by byte and keep their numbers, because
other ``Fits`` of the same file know their image by its number. So a mask or an uncertainty that
is new goes to the end of the file, and one that is not needed any more leaves an extension
without pixels. They belong to the image with the same ``EXTVER``.
"""

from __future__ import annotations

import io
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
from astropy.io import fits
from astropy.nddata import CCDData
from astropy.wcs import WCS

from myraflib import _storage, _writing
from myraflib.errors import FileFormatError
from myraflib.utils import STORAGE_KEYWORDS, Checker

logger = logging.getLogger(__name__)

Images = Mapping[int, Callable[[], CCDData]]  # the HDU number of each image to write, and what reads it when needed

_NAMED = re.compile(r"(?P<file>.+)\[(?P<hdu>[^\[\]]+)\]")


# ----- finding images --------------------------------------------------------------------


class Place(NamedTuple):
    """An image in a file: the number of its HDU and its ``EXTNAME`` (empty without one)."""

    hdu: int
    name: str


class Contents(NamedTuple):
    """What a file holds: its images, its cubes, and whether it is one image and nothing to add to it.

    ``plain`` is false when the image is in an extension and the primary header has keywords of its own.
    """

    images: tuple[Place, ...]
    cubes: tuple[int, ...]
    plain: bool


def contents(path: Path) -> Contents:
    """Return what the file ``path`` holds, from its headers. It is remembered until the file changes."""
    state = path.stat()
    return _contents(path, state.st_mtime_ns, state.st_size)


@lru_cache(maxsize=8192)
def _contents(path: Path, changed: int, size: int) -> Contents:
    with _storage.opened(path, lazy_load_hdus=True) as hdul:
        first = hdul[0]
        items = [first] if _ends_after(path, first) else list(_storage.hdus(hdul))
        images, cubes = [], []
        for number, item in enumerate(items):
            if _storage.is_image(item) and item.name not in _storage.OWN_EXTENSIONS:
                axes = item.header["NAXIS"]
                if axes == 2:
                    images.append(Place(number, _storage.extension_name(item)))
                elif axes > 2:
                    cubes.append(number)
        described = any(card.keyword and card.keyword not in STORAGE_KEYWORDS for card in first.header.cards)
        return Contents(tuple(images), tuple(cubes),
                        len(images) == 1 and not cubes and (images[0].hdu == 0 or not described))


def numbers(path: Path) -> tuple[dict[int, int | None], tuple[int, ...]]:
    """Return the numbers of the HDUs of ``path`` with an image, and of those with a cube.

    Each image has the number that its ``Fits`` gets: ``None`` for the only one of a file. A file that cannot be
    read has none: the error comes when the image is read.
    """
    try:
        found = contents(path)
    except FileFormatError:
        return {}, ()
    alone = len(found.images) == 1 and not found.cubes
    return {place.hdu: None if alone else place.hdu for place in found.images}, found.cubes


def _ends_after(path: Path, first: Any) -> bool:
    """Return whether a ``.gz`` file ends after its first HDU, by the size it says it has: it is not unpacked for it."""
    if not _storage.is_gzip(path):
        return False
    with open(path, "rb") as file:
        file.seek(-4, io.SEEK_END)
        size = int.from_bytes(file.read(4), "little")  # of the content, without its multiples of 4 GB
    place = first.fileinfo()
    return bool(size == (place["datLoc"] + place["datSpan"]) % 2 ** 32)


def file_and_hdu(path: str | Path, hdu: int | str | None) -> tuple[Path, int | str | None]:
    """Return the file and the HDU that ``path`` names: ``mosaic.fits[2]`` is HDU 2 of ``mosaic.fits``."""
    file = Path(path)
    if hdu is None and not file.exists() and (match := _NAMED.fullmatch(str(path))) is not None:
        return Path(match["file"]), hdu_named(match["hdu"])
    return file, hdu


def hdu_named(text: str) -> int | str:
    """Return the HDU a text means: a number, or a name (see :func:`_storage.hdu_index`)."""
    return int(text) if text.strip().isdecimal() else text.strip()


def number(path: Path, hdu: int | str) -> int:
    """Return the number of the HDU ``hdu``, a number or a name, of the file ``path``."""
    with _storage.opened(path, lazy_load_hdus=True) as hdul:
        index = _storage.hdu_index(hdul, hdu)
        return index if index >= 0 else len(hdul) + index


# ----- writing images --------------------------------------------------------------------


@dataclass
class _Hdu:
    """An HDU as it is in the file: its bytes are those from ``start`` to ``end``."""

    number: int
    header: fits.Header
    kind: type[Any]
    version: int = 1
    name: str = ""
    start: int = 0
    end: int = 0
    is_image: bool = True
    own: dict[str, int] = field(default_factory=dict)  # of an image: the numbers of its mask and its uncertainty
    wcs: WCS | None = None  # with the tables of its distortions, if it has any


def rewrite(path: Path, images: Mapping[int | None, Callable[[], CCDData]], dtype: Any = None) -> None:
    """Put new ``images`` in the place of those in the file ``path``; everything else in it stays as it is.

    ``None`` stands for the image that a ``Fits`` without a number has. The file keeps its
    permissions, and is replaced in one step; one that is write-protected is refused. ``.gz`` and
    ``.bz2`` stay compressed, and an image compressed as by fpack stays so, without loss.
    """
    Checker.writable([path])
    old, chosen = _read(path, images)
    alone = list(chosen) == [0] and all(item.name in _storage.OWN_EXTENSIONS for item in old[1:])
    whole = _storage.new_file(chosen[0](), path, dtype) if alone else None
    with _writing.replacing(path) as new:
        if whole is not None:
            whole.writeto(new)
        else:
            _write(new, path, old, chosen, everything=True, dtype=dtype)
        _writing.keep_access(path, new)
    logger.debug("rewrote %s", path)


def write_copy(target: Path, source: Path, images: Images, overwrite: bool = False, dtype: Any = None) -> None:
    """Write ``images``, which come from the file ``source``, to one file ``target``, as they were given there.

    It has the primary header of ``source`` and the names of its extensions, but no other image or
    table. When ``source`` is not there any more, the images bring what they know of it. If it is
    ``target`` itself, its other images stay.
    """
    Checker.overwrite([target], overwrite)
    if source.exists() and target.exists() and source.samefile(target):
        rewrite(source, dict[int | None, Callable[[], CCDData]](images.items()), dtype)
        return
    try:
        old, _ = _read(source, images)
    except (FileFormatError, OSError):
        old = _made_up(images, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _writing.replacing(target) as new:
        _write(new, source, old, images, everything=False, dtype=dtype)
        Checker.overwrite([target], overwrite)  # one that came in the meantime
    logger.debug("saved %s", target)


def write_new(new: Path, images: Sequence[tuple[str, Callable[[], CCDData]]], dtype: Any = None) -> None:
    """Write a file with an extension for each of ``images``, which are a name and a way to read the image.

    The extensions are numbered (``EXTVER``), so that masks and uncertainties belong to one image each.
    """
    kind = fits.CompImageHDU if new.name.lower().endswith(".fz") else fits.ImageHDU
    made = [_Hdu(0, fits.Header(), fits.PrimaryHDU, is_image=False)]
    for number, (name, _) in enumerate(images, start=1):
        made.append(_Hdu(number, fits.Header([("EXTNAME", name), ("EXTVER", number)]), kind, number, name))
    _write(new, new, made, {number: read for number, (_, read) in enumerate(images, start=1)}, False, dtype)


def places(numbers: Iterable[int]) -> dict[int, int | None]:
    """Return where :func:`write_copy` puts the images with these numbers: ``None`` for the only one."""
    ordered = sorted(numbers)
    if len(ordered) == 1:
        return {ordered[0]: None}
    first = 0 if ordered[0] == 0 else 1
    return {old: first + position for position, old in enumerate(ordered)}


def _read(path: Path, wanted: Mapping[Any, Callable[[], CCDData]]) -> tuple[list[_Hdu], Images]:
    """Return the HDUs of a file, and the images ``wanted`` by their numbers (``None``: the first one)."""
    with _storage.opened(path, lazy_load_hdus=True) as hdul:
        chosen = {_storage.image_hdu_index(hdul, hdu) if hdu is None else hdu: get for hdu, get in wanted.items()}
        items = list(_storage.hdus(hdul))
        found = []
        for index, item in enumerate(items):
            place, is_image = item.fileinfo(), _storage.is_image(item) and item.name not in _storage.OWN_EXTENSIONS
            hdu = _Hdu(index, item.header.copy(), type(item), item.ver, item.name, place["hdrLoc"],
                       place["datLoc"] + place["datSpan"], is_image)
            if is_image:
                for name in _storage.EXTRAS:
                    extra = _storage.extension_of(hdul, item, name, warn=index in chosen)
                    if extra is not None:
                        hdu.own[name] = next(place for place, other in enumerate(items) if other is extra)
            if index in chosen and _storage.lookup_keywords(hdu.header):
                hdu.wcs = _storage.wcs_from_header(hdu.header, hdul)
            found.append(hdu)
    if missing := [index for index in chosen if index >= len(found) or not found[index].is_image]:
        raise FileFormatError(f"{path}: HDU {missing[0]} has no image any more: the file has changed")
    return found, dict(sorted(chosen.items()))


def _made_up(images: Images, target: Path) -> list[_Hdu]:
    """Return HDUs for images whose file is gone, from the names and numbers in their own headers."""
    kind = fits.CompImageHDU if target.name.lower().endswith(".fz") else fits.ImageHDU
    made = [] if 0 in images else [_Hdu(0, fits.Header(), fits.PrimaryHDU, is_image=False)]
    for index, get in images.items():
        meta, header = get().meta, fits.Header()
        for key in ("EXTNAME", "EXTVER"):
            if key in meta:
                header[key] = meta[key]
        made.append(_Hdu(index, header, kind if index else fits.PrimaryHDU, int(header.get("EXTVER", 1)),
                         str(header.get("EXTNAME", ""))))
    return made


def _write(new: Path, source: Path, old: list[_Hdu], images: Images, everything: bool, dtype: Any = None) -> None:
    """Write ``images`` to the file ``new`` in the place of the ``old`` HDUs with their numbers.

    ``everything``: with the other HDUs of ``source``, as they are; else only with its primary header.
    """
    staying = [item for item in old if everything or item.number in images]
    versions = Counter(item.version for item in staying if item.is_image)
    matched = {place for item in staying for place in item.own.values()}
    taken = {item.version for item in staying if item.name in _storage.EXTRAS and item.number not in matched}
    tables = max([0, *(item.version for item in staying if item.name in _storage.TABLES)])
    primary = old[0].header if old[0].kind is fits.PrimaryHDU and old[0].header.get("NAXIS") == 0 else None
    owners = {place: (item, name) for item in old if item.number in images
              for name, place in item.own.items()} if everything else {}
    later: list[tuple[_Hdu, str]] = []  # the masks and uncertainties for the end of the file
    more: list[Any] = []  # the new tables of distortions, which are small
    last: tuple[int, CCDData] | None = None

    def image(index: int) -> CCDData:
        nonlocal last
        if last is None or last[0] != index:
            last = None  # before the next one is read
            last = index, images[index]()
        return last[1]

    needed = source if everything or primary is not None and old[0].end else None
    with _storage.bytes_of(needed) as stream, _storage.packed_to(new) as out:
        for item in old:
            if item.number in images:
                ccd = image(item.number)
                extras = [name for name, there in zip(_storage.EXTRAS, (ccd.mask, ccd.uncertainty), strict=True)
                          if there is not None]
                if extras and (versions[item.version] > 1 or item.version in taken):
                    versions[item.version] -= 1
                    item.version = next(free for free in range(1, len(old) + len(images) + 2)
                                        if not versions[free] and free not in taken)
                    versions[item.version] += 1
                hdu, made = _image_hdu(ccd, item, primary, tables, everything, new, dtype)
                out.write(_storage.content(hdu))
                later += [(item, name) for name in extras if not (everything and name in item.own)]
                more += made
                tables += len(made)
            elif item.number in owners:
                owner, name = owners[item.number]
                extra = _storage.extra_hdu(image(owner.number), name, dtype)
                out.write(_storage.content(_extra(extra or fits.ImageHDU(name=name), owner.version)))
            elif everything or (item.number == 0 and primary is not None and item.end):
                assert stream is not None
                _storage.copy_bytes(source, stream, out, item.start, item.end)
            elif item.number == 0:
                out.write(_storage.content(fits.PrimaryHDU()))
        if everything and not later and not more:  # what is after the last HDU, if anything, is not FITS
            assert stream is not None
            _storage.copy_bytes(source, stream, out, old[-1].end, None)
        for owner, name in later:
            out.write(_storage.content(_extra(_storage.extra_hdu(image(owner.number), name, dtype), owner.version)))
        for table in more:
            out.write(_storage.content(table))


def _image_hdu(ccd: CCDData, item: _Hdu, primary: fits.Header | None, tables: int, everything: bool, path: Path,
               dtype: Any) -> tuple[Any, list[Any]]:
    """Return the HDU for ``ccd`` in the place of ``item``, and the tables of its WCS that the file does not have yet.

    ``tables`` is the highest number that such a table has in the file.
    """
    pixels, header = _storage.stored(ccd, path, dtype)
    made: list[Any] = []
    if _storage.has_lookup_tables(ccd.wcs):
        if everything and _same_tables(item.wcs, ccd.wcs):  # they stay in the file, under the numbers they have
            numbers = {card.keyword: card.value for card in item.header.cards if card.keyword.endswith(".EXTVER")}
        else:
            made = _storage.table_hdus(ccd)
            numbers = {key: header[key] + tables for key in header if key.endswith(".EXTVER")}
            for table in made:
                table.ver += tables
        for key, value in numbers.items():
            if key in header:
                header[key] = value
    if item.kind is fits.PrimaryHDU:
        hdu = fits.PrimaryHDU(pixels, header)
        hdu.header.set("EXTEND", True, after=f"NAXIS{hdu.header['NAXIS']}")
        return hdu, made
    header, inherits = _storage.own_cards(header, item.header, primary)
    if item.kind is fits.CompImageHDU:
        hdu = _storage.compressed(pixels, header)
    else:
        hdu = fits.ImageHDU(pixels, header)
    for key, value in (("EXTNAME", item.header.get("EXTNAME")), ("INHERIT", inherits),
                       ("EXTVER", item.version if item.version != 1 or "EXTVER" in item.header else None)):
        if value is not None and value != "COMPRESSED_IMAGE":
            hdu.header[key] = (value, item.header.comments[key] if key in item.header else "")
    return hdu, made


def _same_tables(old: WCS | None, new: WCS) -> bool:
    """Return whether two WCS have the same lookup tables for their distortions."""
    def same(one: Any, other: Any) -> bool:
        if one is None or other is None:
            return one is other
        return bool(np.array_equal(one.data, other.data) and all(
            tuple(getattr(one, name)) == tuple(getattr(other, name)) for name in ("cdelt", "crpix", "crval")))

    return old is not None and all(same(getattr(old, name), getattr(new, name)) for name in _storage.LOOKUP_TABLES)


def _extra(hdu: Any, version: int) -> Any:
    """Give a mask or an uncertainty the number of its image."""
    hdu.ver = version
    return hdu
