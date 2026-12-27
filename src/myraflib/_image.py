"""``StoredImage``: one image and its file, on which ``Fits`` is built.

The image is read from its file when first needed. An operation puts its result in place of
the image, in the file too, or writes it as a copy under the same name. Everything here is
about pixels, a header and files: what can be done with an image, and everything others may
use, is in ``Fits``.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from astropy.io import fits
from astropy.nddata import CCDData

from myraflib import _calibration, _extensions, _imcombine, _storage
from myraflib.errors import FileFormatError, MYRafError

_memory_counter = itertools.count(1)
_memory_lock = threading.Lock()


def _next_memory_label() -> str:
    """Return the next ``memory_N`` label (shared across the Python session)."""
    with _memory_lock:
        return f"memory_{next(_memory_counter)}"


class StoredImage:
    """An image that is in a file, in memory or both. Without a file it is only in memory."""

    def __init__(self, path: Path | None = None, ccd: CCDData | None = None, hdu: int | str | None = None) -> None:
        if path is None and ccd is None:
            raise ValueError("a Fits needs a path or data")
        self._path = Path(path).resolve() if path is not None else None
        self._ccd = ccd
        self._hdu = hdu
        self._label = (_next_memory_label() if self._path is None
                       else str(self._path) if hdu is None else f"{self._path}[{hdu}]")
        self._dead_reported = False  # only of a master flat that a batch uses (see Fits._flat_for_batch)

    def __getstate__(self) -> dict[str, Any]:
        """Pickle (to send to a worker) as the path when there is a file, else with the pixels."""
        return {"path": self._path, "hdu": self._hdu, "label": self._label,
                "ccd": self._ccd if self._path is None else None, "dead_reported": self._dead_reported}

    def __setstate__(self, state: dict[str, Any]) -> None:
        self._path, self._hdu, self._label, self._ccd = state["path"], state["hdu"], state["label"], state["ccd"]
        self._dead_reported = state["dead_reported"]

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
        header = self._full_header()
        return header, self._shape(), self._ccd.unit if self._ccd is not None else _storage.unit_from_header(header)

    def _bytes_per_pixel(self) -> int:
        """Return the bytes per pixel as stored, from the header if the pixels are not loaded."""
        if self._ccd is not None:
            return int(self._ccd.data.itemsize)
        assert self._path is not None
        return _storage.stored_size(self._path, self._hdu)[1]

    def _full_header(self) -> fits.Header:
        """Return a copy of the header, with the WCS and the unit; of an image not in memory only the header is read."""
        if self._ccd is None and self._path is not None:
            return _storage.read_header(self._path, self._hdu)
        return _storage.full_header(self._loaded())

    # ----- changing -----------------------------------------------------

    def _replace(self, new: CCDData) -> None:
        """Put ``new`` in place of this image.

        One that is only in memory takes its data and header. One from a file is changed
        there: only the header when the pixels, mask and uncertainty are unchanged, else the
        image too (see ``_extensions.rewrite``). It is read again when next needed.
        """
        if self._path is None:
            self._ccd = new
        elif _storage.same_pixels(self._loaded(), new):
            header = _storage.full_header(new)
            self._change_header(lambda _: header)
        else:
            _extensions.rewrite(self._path, {self._number(): lambda: new})
            self._unload()

    def _change_header(self, change: Callable[[fits.Header], fits.Header]) -> None:
        """Change only the header in the image's file; it is read again, with its WCS, when next needed."""
        assert self._path is not None
        _storage.update_header(self._path, self._hdu, change)
        self._unload()

    def _write_copy(self, new: CCDData, folder: Path) -> Path:
        """Write ``new`` to ``folder`` under this image's file name and return its path; this image is unchanged.

        The name is ``memory_N.fits`` if it has no file; an existing file is refused. An image in
        an extension stays in one, after the primary header of its file.
        """
        if self._path is None:
            _storage.save(new, target := folder / f"{self._label}.fits")
        elif (place := self._place()) is None:
            _storage.save(new, target := folder / self._path.name)
        else:
            _extensions.write_copy(target := folder / self._path.name, self._path, {place: lambda: new})
        return target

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

    # ----- messages -----------------------------------------------------

    @contextmanager
    def _named(self, *kinds: type[Exception]) -> Iterator[None]:
        """Put this image's label in front of an error of these ``kinds``, so that a batch says which image it was."""
        try:
            yield
        except kinds as exc:  # its text is args[0]: str() puts that of a KeyError in quotes
            text = f"{self._label}: {exc.args[0]}"
            raise (type(exc)(text, advice=exc.advice) if isinstance(exc, MYRafError) else type(exc)(text)) from (
                exc.__cause__)
