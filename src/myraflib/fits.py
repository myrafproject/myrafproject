"""``Fits``: one image, read from its file when first needed.

Each method is a few lines that call a private helper module. An operation that
makes an image has two parts: the private one (``_crop``) returns the result as a
new image in memory, and the public one (``crop``) puts it in place of this image,
or writes it to ``save_to`` (see ``Fits._settle``).
"""

from __future__ import annotations

import copy
import itertools
import logging
import threading
from importlib import resources
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.nddata import CCDData
from astropy.table import QTable
from astropy.time import Time
from photutils.background import Background2D

from myraflib import (
    _arith, _astrometry, _calibration, _detection, _extensions, _geometry, _header, _imcombine, _photometry, _plotting,
    _storage, _timing,
)
from myraflib._ccd import ccd_like
from myraflib.errors import FileFormatError, HeaderKeyError, MYRafError, SolveError
from myraflib.utils import Checker, Fixer

logger = logging.getLogger(__name__)

_memory_counter = itertools.count(1)
_memory_lock = threading.Lock()


def _next_memory_label() -> str:
    """Return the next ``memory_N`` label (shared across the Python session)."""
    with _memory_lock:
        return f"memory_{next(_memory_counter)}"


class Fits:
    """One astronomical image: its pixels, header and WCS, with a mask and uncertainties if it has them.

    Make one with :meth:`from_path`, :meth:`from_data_header`, :meth:`from_image` or
    :meth:`sample`, not with ``Fits(...)`` itself. An image with a file is read when it is
    first needed; one made from an array, a picture or a calculation is only in memory
    until it is saved.
    """

    def __init__(self, path: Path | None = None, ccd: CCDData | None = None, hdu: int | str | None = None) -> None:
        if path is None and ccd is None:
            raise ValueError("a Fits needs a path or data")
        self._path = Path(path).resolve() if path is not None else None
        self._ccd = ccd
        self._hdu = hdu
        self._label = (_next_memory_label() if self._path is None
                       else str(self._path) if hdu is None else f"{self._path}[{hdu}]")
        self._dead_reported = False  # only of a master flat that a batch uses (see _flat_for_batch)

    def __getstate__(self) -> dict[str, Any]:
        """Pickle (to send to a worker) as the path when there is a file, else with the pixels."""
        return {"path": self._path, "hdu": self._hdu, "label": self._label,
                "ccd": self._ccd if self._path is None else None, "dead_reported": self._dead_reported}

    def __setstate__(self, state: dict[str, Any]) -> None:
        self._path, self._hdu, self._label, self._ccd = state["path"], state["hdu"], state["label"], state["ccd"]
        self._dead_reported = state["dead_reported"]

    # ----- constructors -------------------------------------------------

    @classmethod
    def from_path(cls, path: str | Path, hdu: int | str | None = None) -> Fits:
        """Return the image in the FITS file ``path``; it is read when first needed.

        The file may be compressed: ``.gz``, ``.bz2``, or ``.fz`` as fpack makes. When it has
        several extensions, ``hdu`` says which one, by its number or its name (``"SCI,2"`` for a name
        with its ``EXTVER``). ``mosaic.fits[2]``, as in IRAF, does the same. Without either it is the
        first one with an image; when there are more, a warning says so, and
        :meth:`FitsArray.from_paths` gives all of them. An extension with ``INHERIT = T`` has the
        keywords of the primary header too. The planes of a cube are read with
        :meth:`FitsArray.from_cube`.
        """
        file, hdu = _extensions.named(path, hdu)
        if not file.is_file():
            raise FileNotFoundError(f"{Path(path)} does not exist")
        numbers, cubes = _extensions.numbers(file)
        if hdu is not None:
            with suppress(FileFormatError):  # reading it says what is wrong
                hdu = _extensions.number(file, hdu)
            return cls(path=file, hdu=numbers.get(hdu, hdu) if isinstance(hdu, int) else hdu)
        if not numbers or cubes and min(cubes) < min(numbers):
            return cls(path=file)
        if len(numbers) > 1:
            first, second, *_ = numbers
            logger.warning("%s has %d images, and this is the first one, %s[%d]; use FitsArray.from_paths for all of "
                           "them, or say which one, as in %s[%d]", file.name, len(numbers), file.name, first, file.name,
                           second)
        return cls(path=file, hdu=next(iter(numbers.values())))

    @classmethod
    def _all_in(cls, path: str | Path) -> list[Fits]:
        """Return every image in the file ``path``. One that cannot be read gives one image, which says why."""
        file, hdu = _extensions.named(path, None)
        if hdu is not None or not file.is_file():
            return [cls.from_path(path)]
        numbers, cubes = _extensions.numbers(file)
        if numbers and cubes:
            logger.warning("%s: HDU %s is a cube and is left out; read it with FitsArray.from_cube", file.name,
                           ", ".join(map(str, cubes)))
        return [cls(path=file, hdu=hdu) for hdu in numbers.values()] or [cls(path=file)]

    @classmethod
    def from_data_header(cls, data: npt.ArrayLike, header: fits.Header | None = None) -> Fits:
        """Return an image in memory made from the array ``data`` and, if given, a ``header``.

        ``data`` has two dimensions, rows first. The header's ``BUNIT`` gives the unit (ADU
        without it), and its WCS keywords the sky positions. The image has copies of both.

        >>> image = Fits.from_data_header(np.arange(12).reshape(3, 4))  # 3 rows of 4 pixels
        >>> image.value(x=3, y=0)
        np.int64(3)
        """
        array = np.array(data)  # a copy: the caller may fill the same array again
        if array.ndim != 2:
            raise FileFormatError(f"an image needs 2-D data, got {array.ndim}-D")
        new_header = _header.copied(header)
        ccd = CCDData(array, unit=_storage._unit_from_header(new_header), meta=new_header,
                      wcs=_storage.wcs_from_header(new_header))
        if header is None:
            _header.add_entry(ccd.meta, _header.make_entry("from_data_header", {"data": array, "header": None}))
        return cls(ccd=ccd)

    @classmethod
    def from_image(cls, path: str | Path) -> Fits:
        """Return an image in memory read from a picture (PNG, JPEG, TIFF...), converted to grey.

        The picture's top row becomes row 0, which :meth:`show` draws at the bottom.
        """
        import cv2

        file = Path(path)
        if not file.is_file():
            raise FileNotFoundError(f"{file} does not exist")
        picture = cv2.imread(str(file), cv2.IMREAD_UNCHANGED)
        if picture is None:
            raise FileFormatError(f"{file} cannot be read as an image")
        if picture.ndim == 3:
            code = cv2.COLOR_BGRA2GRAY if picture.shape[2] == 4 else cv2.COLOR_BGR2GRAY
            picture = cv2.cvtColor(picture, code)
        header = fits.Header()
        _header.add_entry(header, _header.make_entry("from_image", {"path": str(file.resolve())}))
        return cls(ccd=CCDData(picture, unit=_storage.DEFAULT_UNIT, meta=header))

    @classmethod
    def sample(cls) -> Fits:
        """Return MYRaf's sample image, in memory and labelled ``sample``, to try things on.

        It is the Horsehead Nebula from the Digitized Sky Survey: 891 x 893 pixels, with a WCS.
        """
        with resources.as_file(resources.files("myraflib") / "sample.fits") as sample:
            image = cls(ccd=_storage.load(sample))
        image._label = "sample"
        return image

    # ----- identity -----------------------------------------------------

    @property
    def path(self) -> Path | None:
        """The file this image was read from or saved to; ``None`` while it is only in memory."""
        return self._path

    @property
    def hdu(self) -> int | str | None:
        """Which HDU of its file the image is, when the file has several images; ``None`` for the only one."""
        return self._hdu

    @property
    def label(self) -> str:
        """The image's name in tables and messages: the path of its file, or ``memory_N`` without one.

        One of several images in a file has the number of its HDU too, as in IRAF: ``mosaic.fits[2]``.
        :meth:`from_path` takes such a name.
        """
        return self._label

    def __repr__(self) -> str:
        return f"Fits({self._label!r})"

    # ----- reading ------------------------------------------------------

    def _loaded(self) -> CCDData:
        """Return the image, reading it from disk the first time."""
        if self._ccd is None:
            assert self._path is not None
            self._ccd = _storage.load(self._path, self._hdu)
        return self._ccd

    def _lines(self, lines: slice) -> CCDData:
        """Return some lines of the image, without its uncertainty; of an image not in memory only these are read."""
        if self._ccd is None and self._path is not None:
            return _storage.load(self._path, self._hdu, lines)
        return _storage.lines_of(self._loaded(), lines)

    def _sample(self) -> npt.NDArray[np.float32]:
        """Return the pixels that IRAF measures the level of the image from."""
        ccd = self._loaded()
        return _imcombine.sample(ccd.data, ccd.mask)

    def _is_loaded(self) -> bool:
        """Return True if the pixels are in memory (always, for an image with no file)."""
        return self._ccd is not None or self._path is None

    def _unload(self) -> None:
        """Drop the pixels of an image that has a file; they are read again when next needed."""
        if self._path is not None:
            self._ccd = None

    def _pixel_count(self) -> int:
        """Return the number of pixels, from the header if the pixels are not loaded."""
        if self._ccd is not None:
            return int(self._ccd.data.size)
        assert self._path is not None
        return _storage.stored_size(self._path, self._hdu)[0]

    def _shape(self) -> tuple[int, ...]:
        """Return the image's shape (rows, columns), from the header if the pixels are not loaded."""
        if self._ccd is not None:
            return tuple(int(size) for size in self._ccd.data.shape)
        assert self._path is not None
        return _storage.stored_shape(self._path, self._hdu)[0]

    def _outline(self) -> _calibration.Outline:
        """Return the header, shape and unit, without reading the pixels of a file."""
        header = self.pure_header()
        return header, self._shape(), self._ccd.unit if self._ccd is not None else _storage._unit_from_header(header)

    def _bytes_per_pixel(self) -> int:
        """Return the bytes per pixel as stored, from the header if the pixels are not loaded."""
        if self._ccd is not None:
            return int(self._ccd.data.itemsize)
        assert self._path is not None
        return _storage.stored_size(self._path, self._hdu)[1]

    def _pixels(self, xs: Any, ys: Any = None) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
        """Return 0-based pixel positions on this image from pixels or sky positions.

        Sky positions (a ``SkyCoord``, or a table with a ``sky`` column and no
        pixel columns) are placed with this image's WCS; anything else goes to
        ``Fixer.positions``. Pixel columns win over ``sky``: pass ``table["sky"]``
        to use the sky positions (needed for positions from another image).
        """
        sky = xs if isinstance(xs, SkyCoord) else None
        columns = getattr(xs, "colnames", None) or []
        if sky is None and "sky" in columns and Fixer.position_columns(columns) is None:
            sky = xs["sky"]
        if sky is None:
            return Fixer.positions(xs, ys)
        if ys is not None:
            raise ValueError("give sky positions alone, without ys")
        table = _astrometry.skys_to_pixels(self._loaded(), skys=sky)
        return np.asarray(table["x"].value, dtype=np.float64), np.asarray(table["y"].value, dtype=np.float64)

    def data(self) -> npt.NDArray[Any]:
        """Return the pixels as a read-only array, in the file's own type.

        ``image.data()[y, x]`` is the pixel at column ``x``, row ``y``. To change pixels, change a
        copy (``image.data().copy()``) and make an image of it with :meth:`from_data_header`.
        """
        view = np.asarray(self._loaded().data).view()
        view.flags.writeable = False
        return view

    def ccd(self) -> CCDData:
        """Return a copy of the image as an astropy :class:`~astropy.nddata.CCDData`.

        It holds the pixels with their unit, the header, the WCS, the mask and the uncertainty,
        and goes straight into other packages, such as ccdproc and photutils.
        """
        return self._loaded().copy()

    def pure_header(self) -> fits.Header:
        """Return a copy of the header as an astropy :class:`~astropy.io.fits.Header`, with the current WCS and unit.

        When the pixels are not in memory yet, only the file's header is read, which is quick
        for large files too. To change keywords, use :meth:`hedit`.
        """
        if self._ccd is None and self._path is not None:
            return _storage.read_header(self._path, self._hdu)
        return _storage.full_header(self._loaded())

    def header(self) -> QTable:
        """Return the header as a table of ``image``, ``key``, ``value`` and ``comment``, one row per card.

        ``HISTORY`` and ``COMMENT`` cards are left out (see :meth:`history`).
        """
        return _header.header_table(self.pure_header(), self._label)

    def hselect(self, keys: str | Sequence[str]) -> QTable:
        """Return the header keywords ``keys`` as a table, like IRAF ``hselect``.

        The columns are ``image``, ``key``, ``value`` and ``comment``, with one row per keyword, in
        the order given. A keyword the header lacks keeps its row, with the value and the
        comment masked.

        >>> table = Fits.sample().hselect(["DATE-OBS", "AIRMASS", "GAIN"])
        >>> print(table["key", "value"])
          key           value
        -------- -------------------
        DATE-OBS 1990-12-22T13:49:00
         AIRMASS             1.11587
            GAIN                  --
        """
        return _header.header_table(self.pure_header(), self._label, keys)

    def history(self, myraf_only: bool = True) -> list[str]:
        """Return MYRaf's entries in the header's history, the oldest first.

        Each one is the call that changed the image, with MYRaf's version and the time (UTC).
        ``myraf_only=False`` returns every ``HISTORY`` card instead.

        >>> image = Fits.sample().bin(2)
        >>> image.history()
        ["bin(factor=2, method='average') # ..."]
        """
        header = self.pure_header()
        if myraf_only:
            return _header.myraf_entries(header)
        return _header.history_cards(header)

    def value(self, x: npt.ArrayLike, y: npt.ArrayLike) -> Any:
        """Return the pixel value at column ``x``, row ``y``, both counted from 0.

        ``x`` and ``y`` are whole numbers, or two lists of them for an array of values.

        >>> image = Fits.sample()
        >>> image.value(107, 519)
        np.int16(20398)
        >>> image.value([107, 108], [519, 519])
        array([20398, 19000], dtype=int16)
        """
        xs, ys = np.asarray(x), np.asarray(y)
        if not (np.issubdtype(xs.dtype, np.integer) and np.issubdtype(ys.dtype, np.integer)):
            raise TypeError("x and y must be integer pixel positions")
        height, width = self._loaded().shape
        if np.any((xs < 0) | (xs >= width) | (ys < 0) | (ys >= height)):
            raise IndexError(f"pixel outside the image ({width} x {height})")
        return self._loaded().data[ys, xs]

    def imstat(self) -> QTable:
        """Return the image's statistics as a one-row table, like IRAF ``imstatistics``.

        The columns are ``image``, ``npix``, ``mean``, ``stddev``, ``min`` and ``max``. Masked pixels
        are left out.
        """
        ccd = self._loaded()
        pixels = np.asarray(ccd.data, dtype=np.float64)
        if ccd.mask is not None:
            pixels = pixels[~np.asarray(ccd.mask, bool)]
        pixels = pixels.ravel()
        row = {
            "image": self._label,
            "npix": pixels.size,
            "mean": float(pixels.mean()) if pixels.size else np.nan,
            "stddev": float(pixels.std(ddof=1)) if pixels.size > 1 else np.nan,
            "min": float(pixels.min()) if pixels.size else np.nan,
            "max": float(pixels.max()) if pixels.size else np.nan,
        }
        return QTable(rows=[row])

    # ----- writing ------------------------------------------------------

    def save(self, path: str | Path, overwrite: bool = False, dtype: npt.DTypeLike | None = None) -> Fits:
        """Write the image to the file ``path`` and return the image of that file.

        The folder is made if needed, and a file that is there already is refused unless
        ``overwrite``. The name says whether to compress: ``.gz``, ``.bz2``, or ``.fz`` as fpack does,
        without loss.

        Pixels that are whole numbers are written in the smallest integer type that holds them,
        others as float32; ``dtype`` names another type. An integer type cuts decimals off, and a
        value that does not fit becomes the nearest limit of the type, with a warning; NaN is refused.

        A mask and uncertainties are written as the extensions ``MASK`` and ``UNCERT``, which
        :meth:`from_path` reads again. Uncertainties are float32, or ``dtype`` if it is not an
        integer type.

        This image keeps its own file, if it has one: work on with the image returned to change
        the new file.
        """
        file = Path(path)
        _storage.save(self._loaded(), file, overwrite=overwrite, dtype=dtype)
        return Fits(path=file)

    # ----- operations ---------------------------------------------------

    def hedit(self, keys: str | Sequence[str], values: Any = None, comments: str | Sequence[str] | None = None,
              delete: bool = False, value_is_key: bool = False, save_to: str | Path | None = None) -> Fits:
        """Set header keywords, or remove them with ``delete=True``, like IRAF ``hedit``.

        ``values`` and ``comments`` are one item for all the ``keys``, or lists with one for each.
        ``value_is_key=True`` copies the value of the keyword that ``values`` names. A WCS
        keyword changes the image's WCS and ``BUNIT`` its unit. Keywords that describe how the
        pixels are stored (``BITPIX``, ``NAXIS``...) are refused. A new ``COMMENT`` or ``HISTORY``
        is added to those that are there; ``HISTORY`` cannot be deleted.

        >>> image = Fits.sample().hedit(["OBSERVER", "FILTER"], ["A. Reader", "R"])
        >>> print(image.hselect(["OBSERVER", "FILTER"])["key", "value"])
          key      value
        -------- ---------
        OBSERVER A. Reader
          FILTER         R

        Without ``save_to`` this image changes in place and is returned; in its file only the
        header is written. With ``save_to`` (a folder) a changed copy is written there and
        returned instead, and this image is unchanged.
        """
        params = {"keys": keys, "values": values, "comments": comments, "delete": delete,
                  "value_is_key": value_is_key}
        if save_to is not None or self._path is None:
            return self._settle(self._hedit(**params), save_to)

        def change(header: fits.Header) -> fits.Header:
            edited = _header.hedit(header, keys, values, comments, delete, value_is_key, _storage.STORAGE_KEYWORDS)
            _header.add_entry(edited, _header.make_entry("hedit", params))
            return edited

        _storage.update_header(self._path, self._hdu, change)
        self._unload()  # read again, with the new header and WCS, when next needed
        return self

    def _hedit(self, keys: str | Sequence[str], values: Any = None, comments: str | Sequence[str] | None = None,
               delete: bool = False, value_is_key: bool = False) -> Fits:
        """Return a new unsaved ``Fits`` with the header edited (see :meth:`hedit`); this image is unchanged."""
        ccd = self._loaded()
        old = _storage.full_header(ccd)
        new = _header.hedit(old, keys, values, comments, delete, value_is_key, _storage.STORAGE_KEYWORDS)
        edited = {key for key in set(old) | set(new)
                  if (key in old) != (key in new) or (key in new and new[key] != old[key])}
        changed: dict[str, Any] = {"unit": _storage._unit_from_header(new), "meta": new}
        if any(_storage.is_wcs_keyword(key) for key in edited):
            changed["wcs"] = _storage.wcs_from_header(new)
        if ccd.mask is not None:
            changed["mask"] = ccd.mask.copy()
        if ccd.uncertainty is not None:  # a copy, in the unit of the new header
            changed["uncertainty"] = type(ccd.uncertainty)(ccd.uncertainty.array)
        result = ccd_like(ccd, ccd.data.copy(), **changed)
        return self._derived(result, "hedit", {"keys": keys, "values": values, "comments": comments,
                                               "delete": delete, "value_is_key": value_is_key})

    @contextmanager
    def _named(self, *kinds: type[Exception]) -> Iterator[None]:
        """Put this image's label in front of an error of these ``kinds``, so that a batch says which image it was."""
        try:
            yield
        except kinds as exc:  # its text is args[0]: str() puts that of a KeyError in quotes
            text = f"{self._label}: {exc.args[0]}"
            raise (type(exc)(text, advice=exc.advice) if isinstance(exc, MYRafError) else type(exc)(text)) from (
                exc.__cause__)

    def _settle(self, result: Fits, save_to: str | Path | None) -> Fits:
        """Finish an operation whose new image is ``result``: in place without ``save_to``, else a copy.

        - ``save_to`` (a folder): ``result`` is written there under this image's
          file name (``memory_N.fits`` if it has none; an existing file is
          refused) and returned read from there; this image is unchanged. An image
          in an extension stays in one, after the primary header of its file.
        - An image only in memory takes ``result``'s data and header.
        - An image from a file is changed there: only the header when the pixels,
          mask and uncertainty are unchanged, else the image too (see
          ``_extensions.rewrite``). It is read again when next needed.
        """
        if save_to is not None:
            if self._path is None:
                return result.save(Path(save_to) / f"{self._label}.fits")
            target, place = Path(save_to) / self._path.name, self._place()
            if place is None:
                return result.save(target)
            _extensions.write_copy(target, self._path, {place: result._loaded})
            return Fits(path=target)
        new = result._loaded()
        if self._path is None:
            self._ccd = new
            return self
        if _storage.same_pixels(self._loaded(), new):
            header = _storage.full_header(new)
            _storage.update_header(self._path, self._hdu, lambda _: header)
        else:
            _extensions.rewrite(self._path, {self._number(): lambda: new})
        self._ccd = None
        return self

    def _number(self) -> int | None:
        """Return the number of the image's HDU; ``None`` for the first one of its file."""
        assert self._path is not None
        return _extensions.number(self._path, self._hdu) if isinstance(self._hdu, str) else self._hdu

    def _place(self) -> int | None:
        """Return the number of the image's HDU when a copy has to be written as its file is, with a primary header.

        ``None``: the file is this image, and so is a copy.
        """
        assert self._path is not None
        with suppress(FileFormatError, OSError):
            found = _extensions.contents(self._path)
            if not found.plain and found.images:
                return found.images[0].hdu if self._hdu is None else self._number()
        return None

    def _derived(self, ccd: CCDData, method: str, params: dict[str, Any]) -> Fits:
        """Return a new unsaved ``Fits`` for ``ccd`` with a history entry for ``method``."""
        ccd.meta = _header.copied(ccd.meta)
        _header.add_entry(ccd.meta, _header.make_entry(method, params))
        return Fits(ccd=ccd)

    def imarith(self, other: float | int | npt.ArrayLike | Fits, operator: str, reverse: bool = False,
                save_to: str | Path | None = None) -> Fits:
        """Calculate ``image <operator> other`` for every pixel, like IRAF ``imarith``.

        ``operator`` is ``"+"``, ``"-"``, ``"*"``, ``"/"`` or ``"**"``. ``other`` is a number, or an array or a
        ``Fits`` of the same size; for ``"**"`` only a number. ``reverse=True`` calculates
        ``other <operator> image``. An image to add or subtract must have the same unit. A plain
        number or array has no unit; an astropy ``Quantity`` is used with its own. The result is
        float32, masks are joined, and uncertainties are carried through.

        The operators do the same (``image * 2``, ``100 - image``), but always return a new image
        in memory: they never change this one or its file.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._imarith(other=other, operator=operator, reverse=reverse), save_to)

    def _imarith(self, other: float | int | npt.ArrayLike | Fits, operator: str, reverse: bool = False) -> Fits:
        """Return the result of :meth:`imarith` as a new image in memory; this image is unchanged."""
        operand = (other._loaded() if isinstance(other, Fits)
                   else other if isinstance(other, u.Quantity) else np.asarray(other))
        result = _arith.imarith(self._loaded(), operand, operator, reverse=reverse)
        return self._derived(result, "imarith", {"other": other, "operator": operator, "reverse": reverse})

    def _operator(self, other: Any, operator: str, reverse: bool = False) -> Any:
        """Return ``image <operator> other`` as a new image; a ``FitsArray`` is left to its own operator."""
        from myraflib.fitsarray import FitsArray

        if isinstance(other, FitsArray):
            return NotImplemented
        return self._imarith(other, operator, reverse)

    # numpy leaves ``array * image`` to this class, instead of making an array of images.
    __array_ufunc__ = None

    def __add__(self, other: Any) -> Fits:
        return self._operator(other, "+")

    def __radd__(self, other: Any) -> Fits:
        return self._operator(other, "+", reverse=True)

    def __sub__(self, other: Any) -> Fits:
        return self._operator(other, "-")

    def __rsub__(self, other: Any) -> Fits:
        return self._operator(other, "-", reverse=True)

    def __mul__(self, other: Any) -> Fits:
        return self._operator(other, "*")

    def __rmul__(self, other: Any) -> Fits:
        return self._operator(other, "*", reverse=True)

    def __truediv__(self, other: Any) -> Fits:
        return self._operator(other, "/")

    def __rtruediv__(self, other: Any) -> Fits:
        return self._operator(other, "/", reverse=True)

    def __pow__(self, other: Any) -> Fits:
        return self._operator(other, "**")

    # ----- geometry -----------------------------------------------------

    def crop(self, x: int, y: int, width: int, height: int, save_to: str | Path | None = None) -> Fits:
        """Cut out the ``width`` x ``height`` pixels from column ``x``, row ``y``, both counted from 0.

        The pixels are copied exactly, and the WCS stays right. A part that does not fit on the
        image is refused.

        >>> image = Fits.sample().crop(400, 300, width=300, height=350)
        >>> image.data().shape
        (350, 300)

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._crop(x=x, y=y, width=width, height=height), save_to)

    def _crop(self, x: int, y: int, width: int, height: int) -> Fits:
        """Return the result of :meth:`crop` as a new image in memory; this image is unchanged."""
        result = _geometry.crop(self._loaded(), x, y, width, height)
        return self._derived(result, "crop", {"x": x, "y": y, "width": width, "height": height})

    def bin(self, factor: int | tuple[int, int], method: str = "average", save_to: str | Path | None = None) -> Fits:
        """Make one pixel of every ``factor`` x ``factor`` pixels, like IRAF ``blkavg``.

        ``factor`` is one number, or two for ``(x, y)``. ``method`` is ``"average"`` or ``"sum"``. At the
        right and upper edges, pixels that do not fill a block make one of their own. The result
        is float32, and the WCS stays right.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._bin(factor=factor, method=method), save_to)

    def _bin(self, factor: int | tuple[int, int], method: str = "average") -> Fits:
        """Return the result of :meth:`bin` as a new image in memory; this image is unchanged."""
        factors = Fixer.to_list(factor)
        for number in factors:
            Checker.whole(number, "factor")
        if len(factors) != 1:
            Checker.length("factor", factors, 2)
        factor_x, factor_y = int(factors[0]), int(factors[-1])
        result = _geometry.bin_image(self._loaded(), factor_x, factor_y, method)
        return self._derived(result, "bin", {"factor": factor_x if len(factors) == 1 else (factor_x, factor_y),
                                             "method": method})

    def shift(self, x_shift: float = 0.0, y_shift: float = 0.0, interpolant: str = "linear", boundary: str = "nearest",
              constant: float = 0.0, match_iraf: bool = False, save_to: str | Path | None = None) -> Fits:
        """Move the image by ``x_shift`` columns and ``y_shift`` rows, like IRAF ``imshift``.

        The size stays the same, and the WCS stays right. A shift by whole pixels copies them
        exactly; any other calculates new ones, in float32.

        - ``interpolant``: how pixels between pixels are calculated: ``nearest``, ``linear`` or
          ``spline3``; with ``match_iraf`` also ``poly3``, ``poly5``, ``sinc``, ``lsinc`` or ``drizzle``.
        - ``boundary``: what comes in at the edges: ``nearest`` (the edge again), ``constant`` (the
          value ``constant``), ``reflect`` or ``wrap``.
        - ``match_iraf``: calculate every pixel exactly as IRAF does.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._shift(x_shift=x_shift, y_shift=y_shift, interpolant=interpolant, boundary=boundary,
                                        constant=constant, match_iraf=match_iraf), save_to)

    def _shift(self, x_shift: float = 0.0, y_shift: float = 0.0, interpolant: str = "linear", boundary: str = "nearest",
               constant: float = 0.0, match_iraf: bool = False) -> Fits:
        """Return the result of :meth:`shift` as a new image in memory; this image is unchanged."""
        result = _geometry.shift(self._loaded(), x_shift, y_shift, interpolant, boundary, constant, match_iraf)
        return self._derived(result, "shift", {
            "x_shift": x_shift, "y_shift": y_shift, "interpolant": interpolant, "boundary": boundary,
            "constant": constant, "match_iraf": match_iraf,
        })

    def rotate(self, angle: float, interpolant: str = "linear", boundary: str = "nearest",
               constant: float = 0.0, match_iraf: bool = False, save_to: str | Path | None = None) -> Fits:
        """Turn the image ``angle`` degrees counter-clockwise about its centre, like IRAF ``rotate``.

        The size stays the same, so the corners may be cut off, and the WCS stays right. When
        every pixel lands on a pixel, as in a half turn, they are copied exactly; otherwise new
        ones are calculated, in float32. ``interpolant``, ``boundary``, ``constant`` and ``match_iraf``
        are as for :meth:`shift`.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._rotate(angle=angle, interpolant=interpolant, boundary=boundary, constant=constant,
                                         match_iraf=match_iraf), save_to)

    def _rotate(self, angle: float, interpolant: str = "linear", boundary: str = "nearest",
                constant: float = 0.0, match_iraf: bool = False) -> Fits:
        """Return the result of :meth:`rotate` as a new image in memory; this image is unchanged."""
        result = _geometry.rotate(self._loaded(), angle, interpolant, boundary, constant, match_iraf)
        return self._derived(result, "rotate", {
            "angle": angle, "interpolant": interpolant, "boundary": boundary,
            "constant": constant, "match_iraf": match_iraf,
        })

    def align(self, reference: Fits, method: str = "stars", interpolant: str = "linear", boundary: str = "nearest",
              constant: float = 0.0, match_iraf: bool = False, save_to: str | Path | None = None) -> Fits:
        """Put the image on the pixels of ``reference``, so that every star is at the same place on both.

        ``reference`` is another ``Fits``. ``method`` says how the two are brought together:

        - ``stars``: by the pattern of their stars, which finds the shift, the turn and the scale;
          no WCS is needed.
        - ``wcs``: through RA and Dec, pixel by pixel; both images need a WCS.

        The result has the size and the WCS of the reference. ``interpolant``, ``boundary``,
        ``constant`` and ``match_iraf`` are as for :meth:`shift`.

        >>> reference = Fits.sample()
        >>> moved = reference.rotate(3, save_to="turned")
        >>> aligned = moved.align(reference)

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._align(reference=reference, method=method, interpolant=interpolant,
                                        boundary=boundary, constant=constant, match_iraf=match_iraf), save_to)

    def _align(self, reference: Fits, method: str = "stars", interpolant: str = "linear", boundary: str = "nearest",
               constant: float = 0.0, match_iraf: bool = False) -> Fits:
        """Return the result of :meth:`align` as a new image in memory; this image is unchanged."""
        result = _geometry.align(self._loaded(), reference._loaded(), method, interpolant, boundary, constant,
                                 match_iraf)
        return self._derived(result, "align", {
            "reference": reference, "method": method, "interpolant": interpolant, "boundary": boundary,
            "constant": constant, "match_iraf": match_iraf,
        })

    # ----- calibration --------------------------------------------------

    def zero_correction(self, zero: Fits, force: bool = False, save_to: str | Path | None = None) -> Fits:
        """Subtract the master zero (bias), like IRAF ``ccdproc``.

        The result is float32 and has ``ZEROCOR`` in its header. An image that has it already is
        refused unless ``force=True``.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._zero_correction(zero=zero, force=force), save_to)

    def _zero_correction(self, zero: Fits, force: bool = False) -> Fits:
        """Return the result of :meth:`zero_correction` as a new image in memory; this image is unchanged."""
        result = _calibration.zero_correction(self._loaded(), zero._loaded(), zero.label, force)
        return self._derived(result, "zero_correction", {"zero": zero, "force": force})

    def dark_correction(self, dark: Fits, exposure: str | None = "auto", force: bool = False,
                        save_to: str | Path | None = None) -> Fits:
        """Subtract the master dark, scaled to this image's exposure, like IRAF ``ccdproc``.

        ``exposure`` is the header keyword to scale by; ``"auto"`` uses ``DARKTIME`` when both images
        have it, else ``EXPTIME``, and ``None`` subtracts the dark as it is. The result is float32
        and has ``DARKCOR`` in its header. An image that has it already is refused unless
        ``force=True``.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._dark_correction(dark=dark, exposure=exposure, force=force), save_to)

    def _dark_correction(self, dark: Fits, exposure: str | None = "auto", force: bool = False) -> Fits:
        """Return the result of :meth:`dark_correction` as a new image in memory; this image is unchanged."""
        result = _calibration.dark_correction(self._loaded(), dark._loaded(), dark.label, exposure, force)
        return self._derived(result, "dark_correction", {"dark": dark, "exposure": exposure, "force": force})

    def flat_correction(self, flat: Fits, force: bool = False, save_to: str | Path | None = None) -> Fits:
        """Divide by the master flat, brought to a mean of 1, like IRAF ``ccdproc``.

        The result is float32 and has ``FLATCOR`` in its header. An image that has it already is
        refused unless ``force=True``. Where the flat is 0 or below, the result is infinite or has
        the wrong sign, and a warning says for how many pixels. A master flat made by
        :meth:`FitsArray.flat_combine` has no such pixels.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._flat_correction(flat=flat, force=force), save_to)

    def _as_flat(self) -> CCDData:
        """Return this master flat to divide by, with a warning about dead pixels if there was none yet."""
        ccd = self._loaded()
        if not self._dead_reported:
            _calibration.report_dead(ccd, self._label)
        return ccd

    def _flat_for_batch(self) -> Fits:
        """Return this master flat for a batch: the warning about dead pixels comes now, not with every image."""
        was_loaded, ccd = self._is_loaded(), self._as_flat()
        flat = copy.copy(self)
        flat._ccd, flat._dead_reported = ccd, True
        if not was_loaded:
            self._unload()
        return flat

    def _flat_correction(self, flat: Fits, force: bool = False) -> Fits:
        """Return the result of :meth:`flat_correction` as a new image in memory; this image is unchanged."""
        result = _calibration.flat_correction(self._loaded(), flat._as_flat(), flat.label, force)
        return self._derived(result, "flat_correction", {"flat": flat, "force": force})

    def ccdproc(self, zero: Fits | None = None, dark: Fits | None = None, flat: Fits | None = None,
                exposure: str | None = "auto", force: bool = False, save_to: str | Path | None = None) -> Fits:
        """Apply the zero, dark and flat corrections given, in this order, like IRAF ``ccdproc``.

        Give at least one of the three masters. ``exposure`` is as for :meth:`dark_correction`; an
        image that has one of the corrections already is refused unless ``force=True``. A flat with
        pixels at or below 0 gives a warning, as for :meth:`flat_correction`.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._ccdproc(zero=zero, dark=dark, flat=flat, exposure=exposure, force=force), save_to)

    def _ccdproc(self, zero: Fits | None = None, dark: Fits | None = None, flat: Fits | None = None,
                 exposure: str | None = "auto", force: bool = False) -> Fits:
        """Return the result of :meth:`ccdproc` as a new image in memory; this image is unchanged."""
        if zero is None and dark is None and flat is None:
            raise ValueError("give at least one of zero, dark or flat")
        ccd = self._loaded()
        if zero is not None:
            ccd = _calibration.zero_correction(ccd, zero._loaded(), zero.label, force)
        if dark is not None:
            ccd = _calibration.dark_correction(ccd, dark._loaded(), dark.label, exposure, force)
        if flat is not None:
            ccd = _calibration.flat_correction(ccd, flat._as_flat(), flat.label, force)
        return self._derived(ccd, "ccdproc", {
            "zero": zero, "dark": dark, "flat": flat, "exposure": exposure, "force": force,
        })

    def cosmic_clean(
        self, sigclip: float = 4.5, sigfrac: float = 0.3, objlim: float = 5.0, gain: float = 1.0,
        readnoise: float = 6.5, satlevel: float = 65535.0, niter: int = 4,
        sepmed: bool = True, cleantype: str = "meanmask", fsmode: str = "median", psfmodel: str = "gauss",
        psffwhm: float = 2.5, psfsize: int = 7, psfk: npt.ArrayLike | None = None, psfbeta: float = 4.765,
        gain_apply: bool = True, save_to: str | Path | None = None,
    ) -> Fits:
        """Remove cosmic rays with L.A.Cosmic (van Dokkum 2001), as astroscrappy and ccdproc do it.

        The pixels that were hit get a value from their neighbours, and are measured like all others.
        Pixels that are masked already stay as they are.
        The options are those of :func:`ccdproc.cosmicray_lacosmic`, where all are described.
        Those that matter most:

        - ``sigclip``: how far above the noise a pixel must be; a lower number finds more.
        - ``objlim``: raise it if the centres of bright stars are taken for cosmic rays.
        - ``gain`` (electrons per ADU) and ``readnoise`` (electrons): the camera's, for the noise.
        - ``satlevel``: from this level (electrons) a pixel counts as saturated.
        - ``niter``: how many times to search.

        The result is in electrons: ``gain_apply=False`` keeps ADU.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._cosmic_clean(sigclip=sigclip, sigfrac=sigfrac, objlim=objlim, gain=gain,
                                               readnoise=readnoise, satlevel=satlevel, niter=niter, sepmed=sepmed,
                                               cleantype=cleantype, fsmode=fsmode, psfmodel=psfmodel, psffwhm=psffwhm,
                                               psfsize=psfsize, psfk=psfk, psfbeta=psfbeta, gain_apply=gain_apply),
                            save_to)

    def _cosmic_clean(
        self, sigclip: float = 4.5, sigfrac: float = 0.3, objlim: float = 5.0, gain: float = 1.0,
        readnoise: float = 6.5, satlevel: float = 65535.0, niter: int = 4,
        sepmed: bool = True, cleantype: str = "meanmask", fsmode: str = "median", psfmodel: str = "gauss",
        psffwhm: float = 2.5, psfsize: int = 7, psfk: npt.ArrayLike | None = None, psfbeta: float = 4.765,
        gain_apply: bool = True,
    ) -> Fits:
        """Return the result of :meth:`cosmic_clean` as a new image in memory; this image is unchanged."""
        params: dict[str, Any] = {
            "sigclip": sigclip, "sigfrac": sigfrac, "objlim": objlim, "gain": gain, "readnoise": readnoise,
            "satlevel": satlevel, "niter": niter, "sepmed": sepmed, "cleantype": cleantype,
            "fsmode": fsmode, "psfmodel": psfmodel, "psffwhm": psffwhm, "psfsize": psfsize,
            "psfk": None if psfk is None else np.asarray(psfk, dtype=np.float32), "psfbeta": psfbeta,
            "gain_apply": gain_apply,
        }
        result = _calibration.cosmic_clean(self._loaded(), **params)
        return self._derived(result, "cosmic_clean", params)

    # ----- detection ----------------------------------------------------

    def background(self, box_size: int = 64, filter_size: int = 3) -> Background2D:
        """Return the sky background as a map, with its noise: a photutils :class:`~photutils.background.Background2D`.

        Its ``background`` and ``background_rms`` are arrays of the image's size. The sky is measured
        in boxes of ``box_size`` pixels and smoothed over ``filter_size`` boxes, with SExtractor's
        method and defaults.
        """
        return _detection.background(self._loaded(), box_size, filter_size)

    def background_level(self, box_size: int = 64, filter_size: int = 3) -> QTable:
        """Return the level and the noise of the sky as a one-row table of ``image``, ``background`` and ``rms``.

        They are the medians of the maps that :meth:`background` makes with the same options.
        """
        table = _detection.background_level(self._loaded(), box_size, filter_size)
        table.add_column([self._label], name="image", index=0)
        return table

    def background_map(self, save_to: str | Path, box_size: int = 64, filter_size: int = 3, rms: bool = False) -> Fits:
        """Write the sky background as an image to the folder ``save_to``, and return it.

        ``rms=True`` writes the noise of the background instead; ``box_size`` and ``filter_size`` are
        as for :meth:`background`. The map has this image's size, header, WCS and file name. This
        image is unchanged.
        """
        return self._settle(self._background_map(box_size, filter_size, rms), save_to)

    def _background_map(self, box_size: int = 64, filter_size: int = 3, rms: bool = False) -> Fits:
        """Return the result of :meth:`background_map` as a new image in memory."""
        return self._derived(_detection.background_map(self._loaded(), box_size, filter_size, rms), "background_map",
                             {"box_size": box_size, "filter_size": filter_size, "rms": rms})

    def extract(self, threshold: float = 1.5, n_pixels: int = 5, deblend: bool = True, n_levels: int = 32,
                contrast: float = 0.005, box_size: int = 64, filter_size: int = 3) -> QTable:
        """Return the sources in the image, found as SExtractor does, as a table.

        There is one row per source, with photutils' columns: ``label``, ``x_centroid`` and
        ``y_centroid`` (pixels from 0), ``sky_centroid``, the box around it, ``area``, its shape, and
        ``segment_flux`` and ``kron_flux`` with their errors. The defaults are SExtractor's.

        - ``threshold``: how far above the background a pixel must be, in units of its noise.
        - ``n_pixels``: how many such pixels must touch to make a source.
        - ``deblend``: separate sources that touch, looking at ``n_levels`` levels; a part with more
          than ``contrast`` of the flux becomes a source of its own.
        - ``box_size``, ``filter_size``: as for :meth:`background`.
        """
        return _detection.extract(self._loaded(), threshold, n_pixels, deblend, n_levels, contrast,
                                  box_size, filter_size)

    def daofind(self, fwhm: float = 2.5, threshold: float = 4.0, sigma: float | None = None, ratio: float = 1.0,
                theta: float = 0.0, sigma_radius: float = 1.5, sharpness: tuple[float, float] = (0.2, 1.0),
                roundness: tuple[float, float] = (-1.0, 1.0), exclude_border: bool = False) -> QTable:
        """Return the stars in the image, found as IRAF ``daofind`` does, as a table.

        There is one row per star, with photutils' columns: ``id``, ``x_centroid`` and ``y_centroid``
        (pixels from 0), ``sharpness``, ``roundness1``, ``roundness2``, ``n_pixels``, ``peak``, ``flux``, ``mag`` and
        ``daofind_mag``. The defaults are IRAF's.

        - ``fwhm``: the width of the stars in pixels; the option that matters most.
        - ``threshold``: how far above the background a star must be, in units of ``sigma``, the noise,
          which is measured when not given.
        - ``ratio``, ``theta``: for stars that are not round, the short width divided by the long one,
          and the direction of the long one in degrees; ``sigma_radius``: how far from the centre to
          look, in widths (sigma) of the star.
        - ``sharpness``, ``roundness``: the lowest and highest values to accept.
        - ``exclude_border``: leave out stars at the image's edge.

        >>> stars = Fits.sample().daofind(fwhm=5, threshold=10)
        >>> len(stars)
        162
        """
        return _detection.daofind(self._loaded(), fwhm, threshold, sigma, ratio, theta, sigma_radius,
                                  sharpness, roundness, exclude_border)

    # ----- photometry ---------------------------------------------------

    def photometry(
        self, xs: Any, ys: npt.ArrayLike | None = None, apertures: float | Sequence[float] = 3.0, annulus: float = 10.0,
        dannulus: float = 10.0, zmag: float = 25.0, itime: float | str = 1.0, epadu: float | str = 1.0,
        readnoise: float = 0.0, calgorithm: str = "none", cbox: float = 5.0, salgorithm: str = "mode",
        headers: Sequence[str] | None = None, fwhm_gauss: bool = False,
    ) -> QTable:
        """Measure the brightness of stars in round apertures, like IRAF ``phot``; return a table.

        The stars are at the pixels ``xs`` and ``ys``, counted from 0. ``xs`` alone may be a table
        (from :meth:`extract`, :meth:`daofind` or :meth:`coordinate_picker`), pairs of ``(x, y)``, or sky
        positions: a ``SkyCoord``, or a table with a ``sky`` column. The defaults are IRAF's.

        - ``apertures``: the radius in pixels, or a list of radii.
        - ``annulus``, ``dannulus``: the inner radius and the width of the ring where the sky is measured.
        - ``zmag``: the magnitude of a flux of 1 per second.
        - ``itime``, ``epadu``: the exposure in seconds and the gain in electrons per ADU: a number, or
          the header keyword that holds it, such as ``"EXPTIME"``. The magnitudes and the time in the
          table are only right with the true exposure.
        - ``salgorithm``: the sky's level in the ring: its ``mode``, ``median``, ``mean`` or ``centroid``.
        - ``calgorithm``: ``none`` measures at the positions given, ``centroid`` first finds each star's
          centre in a box of ``cbox`` pixels.
        - ``headers``: header keywords to add as columns, named ``<KEYWORD>_hea``.
        - ``fwhm_gauss``: also fit a 2-D Gaussian to every star, which is slow.
        - ``readnoise``: only noted in the table; as in IRAF, it does not change the errors.

        There is one row per star and aperture, with these columns:

        - ``order``, ``file``, ``method``: the image's number in a batch, its label, and how it was
          measured; ``datetime``: the middle of its exposure, which is ``DATE-AVG`` or, without it,
          ``DATE-OBS`` plus half of ``itime``.
        - ``id``, ``x``, ``y``: the star's number and the position given; ``x_centroid``, ``y_centroid``, ``ra``,
          ``dec``: where it was measured, in pixels and on the sky.
        - ``aperture``, ``area``: the radius, and the pixels inside it; ``flux``, ``flux_error``: their sum
          without the sky; ``snr``, ``mag``, ``mag_err``: the same as signal to noise and as a magnitude.
          An aperture that reaches over the edge of the image has none of these. One with a masked or
          NaN pixel has no magnitude: its ``area`` and ``flux`` are those of the other pixels.
        - ``sky``, ``sky_std``, ``nsky``: the sky's level for one pixel, its scatter, and the pixels used.
        - ``fwhm_gauss``, ``fwhm_moment``, ``fwhm_radial``: the star's width, measured in three ways.
        - ``flag``: what went wrong, in words: ``off image``, ``centering failed``, ``low SNR`` (below 3) or
          ``frame not matched``; ``cier``, ``sier``, ``pier``: IRAF's error codes for the centre, the sky and
          the flux, 0 without an error.

        The options are kept in the table's ``meta``.

        >>> table = Fits.sample().photometry([(107, 519), (325, 590)], apertures=[4, 6])
        >>> table.round(2)
        >>> print(table["id", "aperture", "flux", "mag", "mag_err"])
         id aperture    flux    mag  mag_err
              pix       adu     mag    mag
        --- -------- --------- ----- -------
          1      4.0 300015.87 11.31    0.01
          1      6.0 331517.51  11.2    0.02
          2      4.0 430186.81 10.92    0.01
          2      6.0 516657.76 10.72    0.01
        """
        x_values, y_values = self._pixels(xs, ys)
        return _photometry.photometry(
            self._loaded(), x_values, y_values, apertures=apertures, annulus=annulus, dannulus=dannulus, zmag=zmag,
            itime=itime, epadu=epadu, readnoise=readnoise, calgorithm=calgorithm, cbox=cbox,
            salgorithm=salgorithm, headers=headers, fwhm_gauss=fwhm_gauss, file=self._label,
        )

    def _tracked_photometry(self, reference_xy: Any, reference_sources: Any, reference_wcs: Any,
                            **options: Any) -> tuple[QTable | None, str]:
        """Return this frame's photometry of the tracked stars, and how they were placed (for ``FitsArray``)."""
        return _photometry.track_frame(self._loaded(), reference_xy, reference_sources, reference_wcs,
                                       file=self._label, **options)

    # ----- astrometry ---------------------------------------------------

    def pixels_to_skys(self, xs: Any, ys: npt.ArrayLike | None = None) -> QTable:
        """Return where pixels are on the sky, as a table of ``image``, ``x``, ``y`` and ``sky``.

        The positions are the pixels ``xs`` and ``ys``, counted from 0. ``xs`` alone may be a table
        (from :meth:`extract`, :meth:`daofind` or :meth:`coordinate_picker`) or pairs of ``(x, y)``. ``sky``
        is a ``SkyCoord`` column. The image needs a WCS: :meth:`solve_field` finds it.

        >>> table = Fits.sample().pixels_to_skys(107, 519)
        >>> print(table["sky"][0].to_string("hmsdms", precision=1))
        05h41m28.8s -02d26m16.7s
        """
        x_values, y_values = Fixer.positions(xs, ys)
        return _astrometry.pixels_to_skys(self._loaded(), x_values, y_values, self._label)

    def skys_to_pixels(self, skys: Any = None, ra: Any = None, dec: Any = None) -> QTable:
        """Return the pixels of sky positions, as a table of ``image``, ``x``, ``y`` and ``sky``.

        Give ``skys``, a ``SkyCoord`` or text such as ``"05:41:00 -02:27:00"``, one or many; or ``ra`` and
        ``dec``, as numbers in degrees, with a unit (a table's columns too), or as text with the RA in
        hours. The pixels count from 0 and may be outside the image. The image needs a WCS:
        :meth:`solve_field` finds it.

        >>> table = Fits.sample().skys_to_pixels("05:41:00 -02:27:00")
        >>> table.round(1)
        >>> print(table["x", "y"])
          x     y
         pix   pix
        ----- -----
        534.1 475.6
        """
        return _astrometry.skys_to_pixels(self._loaded(), skys, ra, dec, self._label)

    def map_to_sky(self, server: str | None = None) -> QTable:
        """Return the objects Simbad knows inside the image, as a table.

        The columns are ``image``, ``name``, ``x``, ``y`` (pixels from 0) and ``sky``. The image needs a WCS,
        and the computer a network. ``server`` is the Simbad server to ask, a name in
        ``astroquery.simbad.conf.servers_list``; without it, the one in the settings
        (``edit.wcs.simbad_server``), at first the CDS's own.
        """
        return _astrometry.map_to_sky(self._loaded(), self._label, server)

    def solve_field(self, api_key: str | None = None, timeout: int = 120, force_image_upload: bool = False,
                    save_to: str | Path | None = None) -> Fits:
        """Find the image's WCS with astrometry.net (plate solving).

        It needs a network and an API key, free from https://nova.astrometry.net: give it as
        ``api_key``, or store it once in the settings with ``config.set("api_key", "...")``. It is
        never written to the history.

        Only the positions of the stars MYRaf finds are sent. The image itself is sent when there
        are fewer than 10, or with ``force_image_upload=True``. After ``timeout`` seconds without an
        answer the image counts as not solved.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._solve_field(api_key=api_key, timeout=timeout,
                                              force_image_upload=force_image_upload), save_to)

    def _solve_field(self, api_key: str | None = None, timeout: int = 120, force_image_upload: bool = False) -> Fits:
        """Return the result of :meth:`solve_field` as a new image in memory; this image is unchanged."""
        from myraflib.config import config

        key = api_key or config.get("api_key")
        ccd = self._loaded()
        with self._named(SolveError):
            result, uploaded = _astrometry.solve_field(ccd, key, timeout, force_image_upload)
        logger.info("%s solved from the uploaded %s", self._label, uploaded)
        return self._derived(result, "solve_field", {"timeout": timeout, "force_image_upload": force_image_upload})

    # ----- display ------------------------------------------------------

    def show(self, scale: bool = True, sources: Any = None, output: str | Path | None = None) -> Path | None:
        """Show the image in a window, or draw it to the file ``output`` and return its path.

        Row 0 is at the bottom. ``scale=True`` chooses the grey levels as IRAF's zscale does, and
        ``False`` from the lowest to the highest pixel. ``sources`` are positions to circle, in any
        form :meth:`photometry` takes.

        The file is a PNG, a PDF or any other kind Matplotlib writes, by its name, and needs no
        display. A window needs Qt (``pip install "myraf[gui]"``) or Tk. In a Jupyter notebook the
        image is drawn below the cell, and needs neither.

        >>> image = Fits.sample()
        >>> image.show(output="stars.png", sources=image.daofind(fwhm=5, threshold=10))
        PosixPath('stars.png')
        """
        xs, ys = self._pixels(sources) if sources is not None else (None, None)
        return _plotting.show(self.data(), scale=scale, xs=xs, ys=ys, title=self._label, output=output)

    def coordinate_picker(self, scale: bool = True) -> QTable:
        """Show the image, and return the points clicked on it as a table of ``x`` and ``y``, pixels from 0.

        Close the window when done. The table can be given to :meth:`photometry` as it is. ``scale``
        is as for :meth:`show`.
        """
        return _plotting.coordinate_picker(self.data(), scale=scale, title=self._label)

    # ----- timing -------------------------------------------------------

    def shift_time(self, amount: Any, unit: str | None = None, key: str = "DATE-OBS",
                   output_key: str = _timing.KEYS["time"], save_to: str | Path | None = None) -> Fits:
        """Write the header's time, moved by ``amount``, to the header.

        ``amount`` is a number in ``unit``, or a quantity such as ``30 * u.min``. ``unit`` is ``"second"``
        (when not given), ``"minute"``, ``"hour"``, ``"day"`` or any other time unit of astropy's, or
        ``"month"`` or ``"year"`` for steps on the calendar. The time comes from the keyword ``key``
        and goes to ``output_key``: name the same one twice to replace it.

        >>> image = Fits.sample().shift_time(1, "hour")
        >>> print(image.hselect(["DATE-OBS", "MY-DATE"])["key", "value"])
          key             value
        -------- -----------------------
        DATE-OBS     1990-12-22T13:49:00
         MY-DATE 1990-12-22T14:49:00.000

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._shift_time(amount=amount, unit=unit, key=key, output_key=output_key), save_to)

    def _shift_time(self, amount: Any, unit: str | None = None, key: str = "DATE-OBS",
                    output_key: str = _timing.KEYS["time"]) -> Fits:
        """Return the result of :meth:`shift_time` as a new image in memory; this image is unchanged."""
        moment = self._shifted_time(amount, unit, key)
        ccd = self.ccd()
        ccd.meta = _header.copied(ccd.meta)
        ccd.meta[output_key] = (moment.isot, _timing.COMMENTS["time"])
        return self._derived(ccd, "shift_time", {"amount": amount, "unit": unit, "key": key,
                                                 "output_key": output_key})

    def _shifted_time(self, amount: Any, unit: str | None, key: str) -> Time:
        """Return the time that :meth:`shift_time` writes; only the header is read for it."""
        with self._named(MYRafError):
            return _timing.shift_time(_timing.header_time(self.pure_header(), key), amount, unit)

    def timing(self, target: Any = None, location: Any = None, time: str = "mid",
               exposure: float | str | None = "EXPTIME", west_longitude: bool = False,
               airmass: str = "effective", scale: float | None = _timing.IRAF_SCALE) -> _timing.Timing:
        """Return the JD, HJD, BJD, airmass and altitude of the observation.

        The result has them as ``jd`` and ``hjd`` (UTC), ``bjd`` (TDB), ``airmass`` and ``altitude`` (degrees).

        - ``target``: a ``SkyCoord``, a position such as ``"05:41:00 -02:27:00"``, an object's name, which
          is looked up online, or the header keyword that holds one of these. Without it, the
          header's position (``RA`` and ``DEC``, and others like them) or ``OBJECT`` is used.
        - ``location``: an observatory's name, your own or one astropy knows; ``(latitude,
          longitude, height)`` in degrees and metres, east positive; an ``EarthLocation``; or the
          header keyword that holds a name. Without it, the header's ``OBSGEO-X``, ``SITELAT`` or
          ``LAT-OBS`` and those that go with them are used, with ``west_longitude=True`` if they count
          the longitude to the west, as DSS and IRAF headers do.
        - ``time``: ``"mid"`` for the middle of the exposure, or the header keyword to use.
        - ``exposure``: seconds, or the header keyword that holds them.
        - ``airmass``: ``"effective"``, over the whole exposure as IRAF ``setairmass`` does, or at its
          ``"beginning"``, ``"middle"`` or ``"end"``. It is NaN if the target is below the horizon.
        - ``scale``: the scale height of the atmosphere in IRAF's formula; ``None`` for a plain sec z.

        >>> image = Fits.sample()
        >>> times = image.timing("05:41:00 -02:27:00", west_longitude=True, exposure=3900)
        >>> print(f"JD {times.jd:.5f}, BJD {times.bjd:.5f}, airmass {times.airmass:.3f}")
        JD 2448248.09826, BJD 2448248.10402, airmass 1.163
        """
        header = self.pure_header()
        with self._named(MYRafError):
            moment = _timing.observation_time(header, time, exposure)
            seconds = _timing.exposure_seconds(header, exposure)
            try:
                middle = moment if time == "mid" else _timing.observation_time(header, "mid", seconds)
            except HeaderKeyError:
                middle = moment
            return _timing.timing(moment, _timing.resolve_target(target, header),
                                  _timing.resolve_location(location, header, west_longitude), exposure=seconds,
                                  airmass=airmass, scale=scale, middle=middle)

    def set_timing(self, target: Any = None, location: Any = None, time: str = "mid",
                   exposure: float | str | None = "EXPTIME", west_longitude: bool = False,
                   airmass: str = "effective", scale: float | None = _timing.IRAF_SCALE,
                   iraf_keys: bool = False, values: _timing.Timing | None = None,
                   save_to: str | Path | None = None) -> Fits:
        """Write the JD, HJD, BJD and airmass of the observation to the header.

        The options are as for :meth:`timing`. The keywords are ``MY-JD``, ``MY-HJD``, ``MY-BJD`` and
        ``MY-ARMSS``, which never clash with the telescope's own. ``iraf_keys=True`` writes IRAF's
        ``JD``, ``HJD`` and ``AIRMASS`` instead, in place of any that are there; the BJD stays in
        ``MY-BJD``. An airmass that is NaN, of a target below the horizon, is left out with a
        warning. ``values`` are those :meth:`timing` returned for the same options: with them nothing
        is calculated again.

        Without ``save_to`` this image changes in place, in its file too, and is returned.
        With ``save_to`` (a folder) the result is written there and returned instead, and
        this image is unchanged.
        """
        return self._settle(self._set_timing(target=target, location=location, time=time, exposure=exposure,
                                             west_longitude=west_longitude, airmass=airmass, scale=scale,
                                             iraf_keys=iraf_keys, values=values), save_to)

    def _set_timing(self, target: Any = None, location: Any = None, time: str = "mid",
                    exposure: float | str | None = "EXPTIME", west_longitude: bool = False,
                    airmass: str = "effective", scale: float | None = _timing.IRAF_SCALE,
                    iraf_keys: bool = False, values: _timing.Timing | None = None) -> Fits:
        """Return the result of :meth:`set_timing` as a new image in memory; this image is unchanged."""
        if values is None:
            values = self.timing(target, location, time, exposure, west_longitude, airmass, scale)
        ccd = self.ccd()
        ccd.meta = _header.copied(ccd.meta)
        keys = _timing.IRAF_KEYS if iraf_keys else _timing.KEYS
        comments = dict(_timing.COMMENTS, airmass=_timing.airmass_comment(airmass, scale))
        for name in ("jd", "hjd", "bjd", "airmass"):
            key = keys[name]
            if not np.isfinite(getattr(values, name)):  # FITS cannot hold NaN: a target below the horizon
                logger.warning("%s not written: the %s is not defined", key, name)
                continue
            if iraf_keys and key in ccd.meta:
                logger.info("replacing %s = %r with the computed value", key, ccd.meta[key])
            ccd.meta[key] = (getattr(values, name), comments[name])
        return self._derived(ccd, "set_timing", {"target": target, "location": location, "time": time,
                                                 "exposure": exposure, "west_longitude": west_longitude,
                                                 "airmass": airmass, "scale": scale, "iraf_keys": iraf_keys})
