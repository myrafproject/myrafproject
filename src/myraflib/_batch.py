"""``Batch``: a list of images and one method for all of them, on which ``FitsArray`` is built.

Everything goes through ``Batch._each``, which calls the ``Fits`` method of that name on
every image, in this process or in several, and handles the progress and the cancel event.
The other helpers gather what it returns: images as a new ``FitsArray`` or in place, tables
stacked into one. What can be done with the images, and everything others may use, is in
``FitsArray``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Self

import numpy as np
import numpy.typing as npt
from astropy.table import MaskedColumn, QTable, vstack

from myraflib import _worker, _writing, temp
from myraflib._output import InPlace, Name, Output, file_name, frame_name
from myraflib.config import config
from myraflib.errors import Cancelled, FileFormatError
from myraflib.fits import Fits
from myraflib.protocol import CancelEvent, Progress
from myraflib.utils import Checker

logger = logging.getLogger(__name__)

HEADER_ONLY = {"shift_time", "set_timing", "solve_field"}  # the operations that leave the pixels as they are


class Batch:
    """Images in order, the names of their files, and how work on them is done and shown."""

    def __init__(self, images: Sequence[Fits], progress: bool | Progress = False,
                 names: Sequence[str] | None = None, workers: int | None = None,
                 cancel: CancelEvent | None = None) -> None:
        self._images = list(images)
        for image in self._images:
            if not isinstance(image, Fits):
                raise TypeError(f"a FitsArray holds Fits images, got {type(image).__name__}")
        self._names = ([file_name(image) for image in self._images] if names is None
                       else [Name(name) for name in names])
        Checker.length("names", self._names, len(self._images))
        self.progress = progress
        self.workers = workers
        self.cancel = cancel

    def _new(self, images: Sequence[Fits], names: Sequence[Name] | None = None) -> Self:
        """Return a ``FitsArray`` of ``images`` with this one's settings."""
        raise NotImplementedError

    # ----- the list -----------------------------------------------------

    def __len__(self) -> int:
        return len(self._images)

    def __iter__(self) -> Iterator[Fits]:
        return iter(self._images)

    def _chosen(self, key: Sequence[int] | Sequence[str] | npt.NDArray[Any]) -> list[int]:
        """Return the positions of the images that a list of positions or labels, or a mask, names."""
        items: list[Any] = np.ma.filled(key, False).tolist() if getattr(key, "dtype", None) == np.bool_ else list(key)
        flags = [isinstance(item, (bool, np.bool_)) for item in items]
        if any(flags):  # before the positions: Python takes True for 1 and False for 0
            if not all(flags):
                raise TypeError("give a mask, or positions or labels, not both")
            Checker.length("the mask", items, len(self))
            return [position for position, wanted in enumerate(items) if wanted]
        labels = [image.label for image in self._images]
        positions = []
        for item in items:
            if isinstance(item, str):
                if item not in labels:
                    raise KeyError(f"no image labelled {item!r}")
                positions.append(labels.index(item))
            else:
                positions.append(int(item))
        return positions

    def _subset(self, positions: Sequence[int]) -> Self:
        """Return the images at ``positions``, with the names of their files."""
        return self._new([self._images[i] for i in positions], [self._names[i] for i in positions])

    # ----- images read one by one ---------------------------------------

    @classmethod
    def _from_planes(cls, planes: Iterator[tuple[npt.NDArray[Any], Any]], stem: str, count: int, estimate: int,
                     operation: str, progress: bool | Progress, workers: int | None,
                     cancel: CancelEvent | None, save_to: str | Path | None = None,
                     overwrite: bool = False) -> Self:
        """Return a ``FitsArray`` of ``(pixels, header)`` items, about ``count`` of them (see :meth:`_read_images`)."""
        names = [frame_name(stem, index) for index in range(count)]
        return cls._read_images((Fits.from_data_header(pixels, header) for pixels, header in planes), names, estimate,
                                operation, progress, workers, cancel, save_to, overwrite, stem)

    @classmethod
    def _read_images(cls, read: Iterator[Fits], names: list[str], estimate: int, operation: str,
                     progress: bool | Progress, workers: int | None, cancel: CancelEvent | None,
                     save_to: str | Path | None, overwrite: bool, stem: str = "") -> Self:
        """Return a ``FitsArray`` of the images ``read`` gives, each written as it comes.

        They go to the folder ``save_to``, where files with the same names are
        refused before anything is read unless ``overwrite``; without it, to
        temporary files when ``estimate`` (bytes) is over the memory budget,
        else they stay in memory. Images after the last of ``names`` are
        named after ``stem``.
        """
        output = None
        if save_to is not None:
            output = Output.in_folder(save_to, names, overwrite)
        elif not temp.fits_in_memory(estimate):
            session = temp.session()
            output = Output(names, session=session, batch=session.start_batch(operation, names))
        images = []
        bar = _worker.open_progress(progress, operation, [len(names)])
        try:
            for index, image in enumerate(read):
                _worker.check_cancel(cancel)
                if index >= len(names):
                    names.append(frame_name(stem, index))
                    if output is not None:
                        output.names.append(Name(names[-1]))
                images.append(output.keep(index, image) if output is not None else image)
                if bar is not None:
                    bar.advance(0)
        except (KeyboardInterrupt, Cancelled):
            if output is not None:
                output.cancelled()
            raise
        finally:
            if bar is not None:
                bar.close()
        if not images:
            raise FileFormatError(f"{stem}: no frames could be read")  # pictures raise their own errors
        return cls(images, progress=progress, names=names[:len(images)], workers=workers, cancel=cancel)

    # ----- applying a method to every image -----------------------------

    def _each(self, method: str, *args: Any, desc: str | None = None,
              each: dict[str, Sequence[Any]] | None = None, output: Output | InPlace | None = None,
              parallel: bool = False, **kwargs: Any) -> list[Any]:
        """Return ``image.<method>(*args, **kwargs)`` for every image, in order.

        - ``each``: keyword arguments with one value per image (e.g. the other
          image when two ``FitsArray``s are combined one to one).
        - ``output``: where image results are written as soon as they are made
          (``save_to`` or temporary files), so they need not all be in memory.
        - ``parallel``: spread the images over worker processes (see
          ``_worker``) when there are at least two and :attr:`workers` allows.

        In this process, an image read from its file for this call is dropped
        from memory afterwards, so a batch over many files stays flat.
        """
        per_image = each or {}
        for name, values in per_image.items():
            Checker.length(name, values, len(self))
        extras = [{name: values[index] for name, values in per_image.items()} for index in range(len(self))]
        workers = min(config.worker_count(self.workers), len(self)) if parallel and len(self) > 1 else 1
        if workers > 1:
            return self._in_workers(method, args, kwargs, extras, output, workers, desc)
        results = []
        bar = _worker.open_progress(self.progress, desc or method, [len(self)])
        try:
            for index, image in enumerate(self._images):
                _worker.check_cancel(self.cancel)
                was_loaded = image._is_loaded()
                result = getattr(image, method)(*args, **kwargs, **extras[index])
                if not was_loaded:
                    image._unload()
                results.append(output.keep(index, result) if output is not None else result)
                if bar is not None:
                    bar.advance(0)
        except (KeyboardInterrupt, Cancelled):
            if output is not None:
                output.cancelled()
            raise
        finally:
            if bar is not None:
                bar.close()
        return results

    def _in_workers(self, method: str, args: Sequence[Any], kwargs: dict[str, Any], extras: list[dict[str, Any]],
                    output: Output | InPlace | None, workers: int, desc: str | None) -> list[Any]:
        """Run ``method`` on every image in ``workers`` worker processes (see :meth:`_each`)."""
        def answer(kind: str, index: int, payload: Any) -> Any:
            if kind == "self":  # changed in place in the worker: take over its file state or pixels
                image = self._images[index]
                image._path, image._hdu, image._ccd = payload._path, payload._hdu, payload._ccd
                return image
            if kind == "path":
                assert output is not None
                return output.adopt(index, Path(payload))
            if kind == "ccd":
                return Fits(ccd=payload)  # labelled here, so memory_N labels never clash
            return payload

        targets = [output.target(index) if output is not None else None for index in range(len(self))]
        try:
            return _worker.run(method, self._images, args, kwargs, extras, targets, workers, answer,
                               progress=self.progress, on_cancel=output.cancelled if output is not None else None,
                               desc=desc, cancel=self.cancel)
        except BaseException:  # the workers were stopped, perhaps while they wrote
            files = [*(image.path for image in self._images), *(target[0] for target in targets if target is not None)]
            for folder in {path.parent for path in files if path is not None}:
                _writing.remove_leftovers(folder, again=True)
            raise

    def _in_process(self, method: str, reason: str) -> None:
        """Log at INFO that ``method`` runs in this process although workers are allowed, and why."""
        if len(self) > 1 and config.worker_count(self.workers) > 1:
            logger.info("%s runs in this process, without workers: %s", method, reason)

    def _images_of(self, operation: str, save_to: str | Path | None, *args: Any, **kwargs: Any) -> Self:
        """Run ``operation``, a method of ``Fits``, on every image: in place without ``save_to``, else as copies.

        Without ``save_to`` every image changes in place (``Fits.<operation>``;
        in workers too) and this ``FitsArray`` is returned; the same image
        twice is refused, and so is a file that is write-protected. Several
        images of one file change together (see :class:`InPlace`). With
        ``save_to`` the copies (``Fits._made``) are written there and
        returned as a new ``FitsArray``.
        """
        if save_to is not None:
            return self._copies_of(operation, save_to, *args, **kwargs)
        Checker.unique("images changed in place", [image.path and image.label or id(image) for image in self._images])
        files = [image.path for image in self._images if image.path is not None]
        Checker.writable(files)
        if len(set(files)) == len(files):
            self._each(operation, *args, parallel=True, **kwargs)
        elif operation in HEADER_ONLY:
            self._in_process(operation, "it writes to the header of several images of one file")
            self._each(operation, *args, **kwargs)
        else:
            with InPlace(self._images) as output:
                results = self._each("_made", operation, *args, desc=operation, output=output, parallel=True, **kwargs)
            for image, result in zip(self._images, results, strict=True):
                if image.path is None:
                    image._ccd = result._loaded()
        return self

    @staticmethod
    def _identity(image: Fits) -> tuple[Path, int | str | None] | int:
        """Return what two ``Fits`` of the same image share: the file and the HDU in it, or the object."""
        return id(image) if image.path is None else (image.path.resolve(), image._hdu)

    def _unchanged(self, other: Fits, save_to: str | Path | None) -> Fits:
        """Return ``other`` for a batch to use, or a copy taken now when it is one of the images changed in place."""
        if save_to is not None or self._identity(other) not in map(self._identity, self._images):
            return other
        snapshot = Fits(ccd=other.ccd())
        snapshot._label = other.label  # the history names the image, not the copy
        return snapshot

    def _copies_of(self, operation: str, save_to: str | Path | None, *args: Any, **kwargs: Any) -> Self:
        """Return the new images ``operation`` makes from each image, keeping each one's output name.

        With ``save_to`` each result is written there under its output name; if a
        file with one of these names is there already, nothing is done. Otherwise
        results stay in memory if they fit the memory budget, and spill to
        temporary files if they do not.
        """
        output = None
        if save_to is not None:
            output = Output.in_folder(save_to, self._names)
        elif self._images and not temp.fits_in_memory(self._batch_bytes()):
            session = temp.session()
            output = Output(self._names, session=session,
                            batch=session.start_batch(operation, [image.label for image in self._images]))
        with output or nullcontext():
            made = self._each("_made", operation, *args, desc=operation, output=output, parallel=True, **kwargs)
            return self._new(made, self._names)

    def _batch_bytes(self) -> int:
        """Return :meth:`_result_bytes`, plus the images that exist only in memory when workers will copy them."""
        estimate = self._result_bytes()
        if len(self) > 1 and config.worker_count(self.workers) > 1:
            estimate += sum(image._pixel_count() * image._bytes_per_pixel() for image in self._images
                            if image.path is None)
        return estimate

    def _table_of(self, method: str, *args: Any, parallel: bool = True, **kwargs: Any) -> QTable:
        """Return the tables ``method`` gives for each image, stacked, with ``image`` first."""
        tables = []
        for image, table in zip(self._images, self._each(method, *args, parallel=parallel, **kwargs), strict=True):
            if "image" not in table.colnames:
                labels = np.array([image.label] * len(table), dtype=str)  # text also when there are no rows
                table.add_column(labels, name="image", index=0)
            tables.append(table)
        return stack(tables)

    def _result_bytes(self) -> int:
        """Return about how much memory a new image made from each of these takes; no pixels are read for it."""
        return sum(image._pixel_count() * max(image._bytes_per_pixel(), 4) for image in self._images)


def stack(tables: Sequence[QTable]) -> QTable:
    """Return ``tables`` stacked into one (columns missing from some tables are masked).

    Tables without rows do not count when others have some, and neither do
    columns without any value (a header keyword that an image lacks): their
    types would not fit the others'. A column of numbers in one table and of
    text in another becomes text.
    """
    tables = [table for table in tables if len(table)] or list(tables)
    if not tables:
        return QTable()
    if len(tables) == 1:
        return tables[0]
    blank = [{name for name in table.colnames if _blank(table[name])} for table in tables]
    everywhere = set.intersection(*blank)
    parts = [table[[name for name in table.colnames if name not in none or name in everywhere]]
             for table, none in zip(tables, blank, strict=True)]
    names = list(dict.fromkeys(name for table in tables for name in table.colnames))
    for name in names:
        with_it = [part for part in parts if name in part.colnames]
        if len({_kind(part[name]) for part in with_it}) > 1:
            for part in with_it:
                part[name] = part[name].astype(str)
    return vstack(parts, join_type="outer", metadata_conflicts="silent")[names]


def _blank(column: Any) -> bool:
    """Return whether a table column has rows but no value: all of them are masked or ``None``."""
    if isinstance(column, MaskedColumn):
        return len(column) > 0 and bool(np.all(column.mask))
    return getattr(column, "dtype", None) == object and len(column) > 0 and all(value is None for value in column)


def _kind(column: Any) -> str:
    """Return what a table column holds, as far as it matters to join it with another: numbers of any type are one."""
    kind = getattr(getattr(column, "dtype", None), "kind", "")
    return "number" if kind in ("i", "u", "f", "c") else kind
