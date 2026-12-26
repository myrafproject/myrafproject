"""``FitsArray``: many images, with the same methods as ``Fits`` applied to each.

Every method goes through one helper, ``FitsArray._each``, which calls the ``Fits``
method of that name on every image, in this process or in several, and handles the
progress and the cancel event. The results are gathered by kind: images make a
``FitsArray``, tables are stacked into one with ``image`` first, and anything else is a
list with one item per image.
"""

from __future__ import annotations

import glob
import logging
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, nullcontext
from functools import partial
from pathlib import Path
from typing import Any, Literal, NamedTuple, Self, overload

import numpy as np
import numpy.typing as npt
from astropy.table import MaskedColumn, QTable, vstack

from myraflib import (
    _astrometry, _calibration, _convert, _extensions, _geometry, _header, _imcombine, _photometry, _plotting, _readers,
    _storage, _timing, _worker, _writing, temp,
)
from myraflib.errors import (
    Advice, ArgumentError, Cancelled, FileFormatError, HeaderKeyError, OverCorrectionError, ShapeMismatchError,
    UnitMismatchError,
)
from myraflib.fits import Fits
from myraflib.protocol import CancelEvent, Progress
from myraflib.utils import PACKED_ENDINGS, Checker

logger = logging.getLogger(__name__)

HEADER_ONLY = {"shift_time", "set_timing", "solve_field"}  # the operations that leave the pixels as they are


def file_stem(path: Path) -> str:
    """Return a file's name without its extensions (``a.fits.gz`` gives ``a``, ``m.mp4`` gives ``m``)."""
    name = path.name
    for suffix in PACKED_ENDINGS:
        name = name.removesuffix(suffix)
    return name.rsplit(".", 1)[0] if "." in name else name


def _frame_name(stem: str, index: int) -> str:
    return f"{stem}_{index:05d}.fits"


def frame_names(path: str | Path, count: int) -> list[str]:
    """Return the file names of the first ``count`` frames or planes of ``path``: ``<name>_00000.fits``, ..."""
    return [_frame_name(file_stem(Path(path)), index) for index in range(count)]


def picture_names(paths: Sequence[str | Path]) -> list[str]:
    """Return the file names of the FITS images made from pictures: ``<name>.fits``."""
    return [f"{file_stem(Path(path))}.fits" for path in paths]


def single_names(images: FitsArray) -> list[str]:
    """Return the file names of images that are written to a file each (``save_as="single"``)."""
    return [name.alone for name in images._names]


class _Name(NamedTuple):
    """The name of the file an image is written to, and which image of the file ``source`` it is, if of one of several.

    Images with the same ``source`` go into one file together (see ``_extensions``).
    """

    file: str
    hdu: int | None = None
    source: Path | None = None

    def __str__(self) -> str:
        return self.file if self.hdu is None else f"{self.file}[{self.hdu}]"

    @property
    def alone(self) -> str:
        """The name of a file with this image only, as IRAF's mscsplit gives it: ``mosaic_2.fits``."""
        stem = file_stem(Path(self.file))
        return self.file if self.hdu is None else f"{stem}_{self.hdu}{self.file[len(stem):]}"


def _file_name(image: Fits) -> _Name:
    """Return the name an image is saved under: its file's name, or ``memory_N.fits``."""
    if image.path is None:
        return _Name(f"{image.label}.fits")
    place = image._place()
    return _Name(image.path.name) if place is None else _Name(image.path.name, place, image.path)


class FitsArray:
    """Many astronomical images, with the methods of :class:`Fits` for all of them at once.

    Make one with :meth:`from_pattern` or :meth:`from_paths`; from pictures, a video or a cube;
    or from a list of ``Fits``: ``FitsArray([first, second])``. A method that returns an image
    for one ``Fits`` returns a ``FitsArray`` here, tables become one table with the column
    ``image`` first, and anything else comes as a list.

    Every way to make one takes these options, and what is made from it keeps them:

    - ``progress``: ``True`` shows a progress bar for every operation; an object of your own is
      told about the progress instead (see :class:`~myraflib.protocol.Progress`).
    - ``workers``: how many processes may share the work: ``1`` is this one only, and ``None`` the
      setting ``workers``, at first half the CPUs.
    - ``cancel``: an event, such as a :class:`threading.Event`. Setting it stops the work, as
      Ctrl+C does: the images that are finished are kept, and
      :class:`~myraflib.errors.Cancelled` is raised.

    ``names`` are the file names that :meth:`save` gives the images, when not their own.
    """

    def __init__(self, images: Sequence[Fits], progress: bool | Progress = False,
                 names: Sequence[str] | None = None, workers: int | None = None,
                 cancel: CancelEvent | None = None) -> None:
        self._images = list(images)
        for image in self._images:
            if not isinstance(image, Fits):
                raise TypeError(f"a FitsArray holds Fits images, got {type(image).__name__}")
        self._names = ([_file_name(image) for image in self._images] if names is None
                       else [_Name(name) for name in names])
        Checker.length("names", self._names, len(self._images))
        self.progress = progress
        self.workers = workers
        self.cancel = cancel

    def _new(self, images: Sequence[Fits], names: Sequence[_Name] | None = None) -> FitsArray:
        """Return a ``FitsArray`` of ``images`` with this one's settings."""
        made = FitsArray(images, self.progress, None if names is None else [name.file for name in names], self.workers,
                         self.cancel)
        if names is not None:
            made._names = list(names)  # they know which image of its file each is
        return made

    # ----- constructors -------------------------------------------------

    @classmethod
    def from_paths(cls, paths: Sequence[str | Path], hdu: int | str | None = None,
                   progress: bool | Progress = False, workers: int | None = None,
                   cancel: CancelEvent | None = None) -> FitsArray:
        """Return the images in the files ``paths``, each read when first needed (see :meth:`Fits.from_path`).

        A file with several images, such as one for each CCD, gives all of them. ``hdu``, a number
        or a name, takes one from every file, and so does a path like ``mosaic.fits[2]``. Copies of
        images of one file are written to one file again. A cube is read with :meth:`from_cube`.
        """
        images = [image for path in paths
                  for image in (Fits._all_in(path) if hdu is None else [Fits.from_path(path, hdu=hdu)])]
        return cls(images, progress=progress, workers=workers, cancel=cancel)

    @classmethod
    def restore(cls, session: str, batch: int | None = None, progress: bool | Progress = False,
                workers: int | None = None, cancel: CancelEvent | None = None, save_to: str | Path | None = None,
                overwrite: bool = False) -> FitsArray:
        """Return the finished images of a batch that is still in the temporary files, after a crash say.

        ``session`` is a name from :func:`myraflib.temp.analyze`, and ``batch`` one from
        :func:`myraflib.temp.batches`, or the last without it. Images that were not finished are not
        calculated again. With ``save_to`` (a folder) they are written there; files that are there
        already are refused unless ``overwrite``. Without it they stay where they are: save them
        before :func:`myraflib.temp.clean` deletes them.
        """
        files = temp.finished_frames(session, batch)
        if not files:
            raise ValueError(f"session {session!r} has no finished frames in "
                             + ("its last batch" if batch is None else f"batch {batch}"))
        names = [temp.output_name(file) for file in files]
        if save_to is not None:
            return cls._read_images((Fits(path=file) for file in files), names, 0, "restore", progress, workers,
                                    cancel, save_to, overwrite)
        return cls([Fits(path=file) for file in files], progress=progress, names=names, workers=workers,
                   cancel=cancel)

    @classmethod
    def from_images(cls, paths: Sequence[str | Path], progress: bool | Progress = False, workers: int | None = None,
                    cancel: CancelEvent | None = None, save_to: str | Path | None = None,
                    overwrite: bool = False) -> FitsArray:
        """Return one grey image for each picture (PNG, JPEG, TIFF...; see :meth:`Fits.from_image`).

        An image is named after its picture: ``<name>.fits``.

        With ``save_to`` (a folder) each image is written there as soon as it is read, and files
        that are there already are refused unless ``overwrite``. Without it the images are in
        memory, or in temporary files when they are too many for it.
        """
        files = [Path(path) for path in paths]
        if not files:
            raise ValueError("give at least one picture")
        estimate = 0
        if save_to is None:  # guessed from the first picture
            first = Fits.from_image(files[0])
            estimate = first._pixel_count() * first._bytes_per_pixel() * len(files)
        return cls._read_images((Fits.from_image(file) for file in files), picture_names(files), estimate,
                                "from_images", progress, workers, cancel, save_to, overwrite)

    @classmethod
    def from_video(cls, path: str | Path, start_time: Any = None, progress: bool | Progress = False,
                   workers: int | None = None, cancel: CancelEvent | None = None,
                   save_to: str | Path | None = None, overwrite: bool = False) -> FitsArray:
        """Return one grey image for each frame of a video, with the time of the frame in its header.

        ``DATE-OBS`` is the start of the video plus the time of the frame, and ``EXPTIME`` is
        1 / frame rate. The start is ``start_time`` (a ``Time``, a date such as
        ``"2026-12-09T21:30:00"``, or a JD) if given, else the date stored in an MP4 or QuickTime
        file, else the time the file was last changed. Without a frame rate the frames are one
        day apart, and have no ``EXPTIME``. They are named ``<video name>_00000.fits`` and so on.

        With ``save_to`` (a folder) each image is written there as soon as it is read, and files
        that are there already are refused unless ``overwrite``. Without it the images are in
        memory, or in temporary files when they are too many for it.
        """
        file = Path(path)
        count, fps, width, height = _readers.video_info(file)
        start = _readers.parse_start(start_time)
        if start is None:
            start, source = _readers.video_start(file)
            logger.info("%s: frame times start at %s (%s)", file.name, _readers.date_obs(start), source)
        if fps is None:
            logger.warning("%s states no frame rate: frames are one day apart", file.name)
        frames = ((frame, _readers.video_header(file, index, start, fps, start_time))
                  for index, frame in enumerate(_readers.video_frames(file)))
        return cls._from_planes(frames, file_stem(file), count, count * width * height, "from_video", progress, workers,
                                cancel, save_to, overwrite)

    @classmethod
    def from_cube(cls, path: str | Path, hdu: int | str | None = None, step: float | None = None,
                  start_time: Any = None, progress: bool | Progress = False, workers: int | None = None,
                  cancel: CancelEvent | None = None, save_to: str | Path | None = None,
                  overwrite: bool = False) -> FitsArray:
        """Return one image for each plane of a FITS cube: the first 3-D image, or the extension ``hdu``.

        Each has the header of the cube, but what belongs to its plane only, and an entry in its
        history that says which plane it is:

        - ``DATE-OBS`` is the start of the plane. The time from plane to plane is ``step`` (seconds)
          if given, else that of a time axis (``CTYPE3 = 'TIME'``), else ``TFRAME`` or ``KCT``, which
          some cameras write. The first plane starts at ``start_time`` (a ``Time``, a date such as
          ``"2026-12-09T21:30:00"``, or a JD) if given, else when the header says. A warning says so
          when the header has no times: then all planes have the same.
        - ``EXPTIME`` is the exposure of the plane if the header has it (``EXPTIME1``, or
          ``EXPOSURE``). A warning says so when it can only be that of the whole cube.
        - For a cube with wavelengths, frequencies or the like, the value of the plane is in a keyword
          with the name of the axis, such as ``WAVE`` or ``FREQ``, and the third axis stays in the
          WCS, as in the images of IRAF's ``imslice``.

        They are named ``<cube name>_00000.fits`` and so on.

        With ``save_to`` (a folder) each image is written there as soon as it is read, and files
        that are there already are refused unless ``overwrite``. Without it the images are in
        memory, or in temporary files when they are too many for it.
        """
        if step is not None and not (np.isfinite(step) and step > 0):
            raise ValueError(f"step={step!r} is not a positive number of seconds")
        file, start = Path(path), _readers.parse_start(start_time)
        planes, pixels, size = _readers.cube_info(file, hdu) if file.is_file() else (0, 0, 0)
        images = _readers.cube_planes(file, hdu, step, start, start_time)
        return cls._from_planes(images, file_stem(file), planes, planes * pixels * size, "from_cube", progress, workers,
                                cancel, save_to, overwrite)

    @classmethod
    def from_adv(cls, path: str | Path, calibration: bool = False, progress: bool | Progress = False,
                 workers: int | None = None, cancel: CancelEvent | None = None, save_to: str | Path | None = None,
                 overwrite: bool = False) -> FitsArray:
        """Return one image for each frame of an ADV file (Astronomical Digital Video, version 2).

        Programs that record occultations, such as SharpCap, write such files. They have two kinds of
        frames, and ``calibration=True`` gives those for the calibration instead of the main ones.

        - ``DATE-OBS`` is the start of the exposure and ``EXPTIME`` its length, as the file says. A
          time that is more than a day from those of the other frames is left out, with a warning:
          it was written while the GPS had no fix.
        - What the file says about the telescope, the camera and the place is in the usual keywords
          (``TELESCOP``, ``CAMERA``, ``SITELAT``...), and so is what it says for each frame, such as
          ``GAIN``. Anything else is a comment, or has a keyword made from its name.
        - Frames in colour become grey. The top row of a frame becomes row 0, as in :meth:`from_video`.
        - A file that :meth:`save` wrote gives the images back with their own headers.

        Files of version 1 (AAV) and frames that are compressed are refused. The images are named
        ``<file name>_00000.fits`` and so on.

        With ``save_to`` (a folder) each image is written there as soon as it is read, and files
        that are there already are refused unless ``overwrite``. Without it the images are in
        memory, or in temporary files when they are too many for it.
        """
        file = Path(path)
        info = _readers.adv_info(file)
        count = info.calibration if calibration else info.frames
        return cls._from_planes(_readers.adv_frames(file, calibration), file_stem(file), count,
                                count * info.width * info.height * info.size, "from_adv", progress, workers, cancel,
                                save_to, overwrite)

    @classmethod
    def _from_planes(cls, planes: Iterator[tuple[npt.NDArray[Any], Any]], stem: str, count: int, estimate: int,
                     operation: str, progress: bool | Progress, workers: int | None,
                     cancel: CancelEvent | None, save_to: str | Path | None = None,
                     overwrite: bool = False) -> FitsArray:
        """Return a ``FitsArray`` of ``(pixels, header)`` items, about ``count`` of them (see :meth:`_read_images`)."""
        names = [_frame_name(stem, index) for index in range(count)]
        return cls._read_images((Fits.from_data_header(pixels, header) for pixels, header in planes), names, estimate,
                                operation, progress, workers, cancel, save_to, overwrite, stem)

    @classmethod
    def _read_images(cls, read: Iterator[Fits], names: list[str], estimate: int, operation: str,
                     progress: bool | Progress, workers: int | None, cancel: CancelEvent | None,
                     save_to: str | Path | None, overwrite: bool, stem: str = "") -> FitsArray:
        """Return a ``FitsArray`` of the images ``read`` gives, each written as it comes.

        They go to the folder ``save_to``, where files with the same names are
        refused before anything is read unless ``overwrite``; without it, to
        temporary files when ``estimate`` (bytes) is over the memory budget,
        else they stay in memory. Images after the last of ``names`` are
        named after ``stem``.
        """
        output = None
        if save_to is not None:
            output = _Output.in_folder(save_to, names, overwrite)
        elif not temp.fits_in_memory(estimate):
            session = temp.session()
            output = _Output(names, session=session, batch=session.start_batch(operation, names))
        images = []
        bar = _worker.open_progress(progress, operation, [len(names)])
        try:
            for index, image in enumerate(read):
                _worker.check_cancel(cancel)
                if index >= len(names):
                    names.append(_frame_name(stem, index))
                    if output is not None:
                        output.names.append(_Name(names[-1]))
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

    @classmethod
    def from_pattern(cls, pattern: str | Path, hdu: int | str | None = None, progress: bool | Progress = False,
                     workers: int | None = None, cancel: CancelEvent | None = None) -> FitsArray:
        """Return the images in the files that match ``pattern``, sorted by path.

        ``*``, ``?`` and ``[...]`` match as in a shell, and ``**`` any number of folders. Each file is
        read when first needed, and gives all of its images (see :meth:`from_paths`);
        ``night*.fits[2]`` takes HDU 2 of every file.
        """
        def matching(pattern: str | Path) -> list[Path]:
            return sorted(Path(path) for path in glob.glob(str(Path(pattern).expanduser()), recursive=True)
                          if Path(path).is_file())

        paths = matching(pattern)
        if not paths and hdu is None:
            files, hdu = _extensions.named(pattern, None)
            paths = matching(files) if hdu is not None else []
        if not paths:
            raise FileNotFoundError(f"no file matches {str(pattern)!r}")
        return cls.from_paths(paths, hdu=hdu, progress=progress, workers=workers, cancel=cancel)

    # ----- the list -----------------------------------------------------

    def __len__(self) -> int:
        return len(self._images)

    def __iter__(self) -> Iterator[Fits]:
        return iter(self._images)

    @overload
    def __getitem__(self, key: int) -> Fits: ...

    @overload
    def __getitem__(self, key: slice | Sequence[int] | Sequence[str] | npt.NDArray[Any]) -> FitsArray: ...

    def __getitem__(self, key: int | slice | Sequence[int] | Sequence[str] | npt.NDArray[Any]) -> Fits | FitsArray:
        """``array[2]`` is a ``Fits``; a slice, or a list of positions or labels, or a mask, is a ``FitsArray``.

        A mask has True or False for each image, as in ``array[array.imstat()["mean"] > 100]``; where
        a value is missing (masked), the image is not taken.
        """
        if isinstance(key, (bool, np.bool_)):
            raise TypeError("a mask needs one value for each image")
        if isinstance(key, (int, np.integer)):
            return self._images[key]
        if isinstance(key, slice):
            positions = list(range(len(self)))[key]
        elif isinstance(key, str):
            raise TypeError("use a list of labels, e.g. array[['memory_1']]")
        else:
            positions = self._chosen(key)
        return self._subset(positions)

    def _chosen(self, key: Sequence[int] | Sequence[str] | npt.NDArray[Any]) -> list[int]:
        """Return the positions of the images that a list of positions or labels, or a mask, names."""
        items: list[Any] = np.ma.filled(key, False).tolist() if getattr(key, "dtype", None) == np.bool_ else list(key)
        flags = [isinstance(item, (bool, np.bool_)) for item in items]
        if any(flags):  # before the positions: Python takes True for 1 and False for 0
            if not all(flags):
                raise TypeError("give a mask, or positions or labels, not both")
            Checker.length("the mask", items, len(self))
            return [position for position, wanted in enumerate(items) if wanted]
        labels = self.labels()
        positions = []
        for item in items:
            if isinstance(item, str):
                if item not in labels:
                    raise KeyError(f"no image labelled {item!r}")
                positions.append(labels.index(item))
            else:
                positions.append(int(item))
        return positions

    def __repr__(self) -> str:
        return f"FitsArray({len(self)} images)"

    def _subset(self, positions: Sequence[int]) -> FitsArray:
        return self._new([self._images[i] for i in positions], [self._names[i] for i in positions])

    def files(self) -> list[Path | None]:
        """Return the file of each image, as a list; ``None`` for one that is only in memory.

        A file with several images is there once for each of them: :meth:`labels` tells them apart.
        """
        return [image.path for image in self._images]

    def labels(self) -> list[str]:
        """Return the label of each image, as a list: its name in the ``image`` column of tables."""
        return [image.label for image in self._images]

    def merge(self, other: FitsArray, save_to: str | Path | None = None) -> FitsArray:
        """Add the images of ``other``, another ``FitsArray``, at the end; ``other`` does not change.

        Without ``save_to`` this ``FitsArray`` gets them and is returned; no file is read or
        written. With ``save_to`` (a folder) copies of all the images, its own and those added, are
        written there and returned instead, and this ``FitsArray`` is unchanged.
        """
        if not isinstance(other, FitsArray):
            raise TypeError(f"merge adds a FitsArray, got {type(other).__name__}; append adds a Fits")
        merged = self._new([*self._images, *other._images], [*self._names, *other._names])
        if save_to is not None:
            return merged.save(save_to)
        self._images, self._names = merged._images, merged._names  # new lists: a loop over the images goes on as it was
        return self

    def append(self, image: Fits, save_to: str | Path | None = None) -> FitsArray:
        """Add ``image``, a ``Fits``, at the end.

        Without ``save_to`` this ``FitsArray`` gets it and is returned; no file is read or written.
        With ``save_to`` (a folder) copies of all the images, with the one added, are written there
        and returned instead, and this ``FitsArray`` is unchanged.
        """
        return self.merge(self._new([image]), save_to)

    # ----- applying a method to every image -----------------------------

    def _each(self, method: str, *args: Any, desc: str | None = None,
              each: dict[str, Sequence[Any]] | None = None, output: _Output | _InPlace | None = None,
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
        workers = min(_worker.worker_count(self.workers), len(self)) if parallel and len(self) > 1 else 1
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
                    output: _Output | _InPlace | None, workers: int, desc: str | None) -> list[Any]:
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
            files = [*self.files(), *(target[0] for target in targets if target is not None)]
            for folder in {path.parent for path in files if path is not None}:
                _writing.remove_leftovers(folder, again=True)
            raise

    def _in_process(self, method: str, reason: str) -> None:
        """Log at INFO that ``method`` runs in this process although workers are allowed, and why."""
        if len(self) > 1 and _worker.worker_count(self.workers) > 1:
            logger.info("%s runs in this process, without workers: %s", method, reason)

    def _images_of(self, method: str, save_to: str | Path | None, *args: Any, **kwargs: Any) -> FitsArray:
        """Run the image operation ``method`` on every image: in place without ``save_to``, else as copies.

        Without ``save_to`` every image changes in place (``Fits.<method>``;
        in workers too) and this ``FitsArray`` is returned; the same image
        twice is refused, and so is a file that is write-protected. Several
        images of one file change together (see :class:`_InPlace`). With
        ``save_to`` the copies (``Fits._<method>``) are written there and
        returned as a new ``FitsArray``.
        """
        if save_to is not None:
            return self._copies_of(f"_{method}", save_to, *args, **kwargs)
        Checker.unique("images changed in place", [image.path and image.label or id(image) for image in self._images])
        files = [path for path in self.files() if path is not None]
        Checker.writable(files)
        if len(set(files)) == len(files):
            self._each(method, *args, parallel=True, **kwargs)
        elif method in HEADER_ONLY:
            self._in_process(method, "it writes to the header of several images of one file")
            self._each(method, *args, **kwargs)
        else:
            with _InPlace(self._images) as output:
                results = self._each(f"_{method}", *args, desc=method, output=output, parallel=True, **kwargs)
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

    def _copies_of(self, method: str, save_to: str | Path | None, *args: Any, **kwargs: Any) -> FitsArray:
        """Return the new images ``method`` makes from each image, keeping each one's output name.

        With ``save_to`` each result is written there under its output name; if a
        file with one of these names is there already, nothing is done. Otherwise
        results stay in memory if they fit the memory budget, and spill to
        temporary files if they do not.
        """
        output = None
        if save_to is not None:
            output = _Output.in_folder(save_to, self._names)
        elif self._images and not temp.fits_in_memory(self._batch_bytes()):
            session = temp.session()
            output = _Output(self._names, session=session,
                             batch=session.start_batch(method.lstrip("_"), self.labels()))
        with output or nullcontext():
            return self._new(self._each(method, *args, output=output, parallel=True, **kwargs), self._names)

    def _batch_bytes(self) -> int:
        """Return :meth:`estimate_bytes`, plus the images that exist only in memory when workers will copy them."""
        estimate = self.estimate_bytes()
        if len(self) > 1 and _worker.worker_count(self.workers) > 1:
            estimate += sum(image._pixel_count() * image._bytes_per_pixel() for image in self._images
                            if image.path is None)
        return estimate

    def estimate_bytes(self) -> int:
        """Return about how much memory a new image made from each of these takes, in bytes.

        It is what decides whether the results of an operator stay in memory or go to temporary
        files (see :func:`myraflib.temp.budget_bytes`). No pixels are read for it.
        """
        return sum(image._pixel_count() * max(image._bytes_per_pixel(), 4) for image in self._images)

    def _table_of(self, method: str, *args: Any, parallel: bool = True, **kwargs: Any) -> QTable:
        """Return the tables ``method`` gives for each image, stacked, with ``image`` first."""
        tables = []
        for image, table in zip(self._images, self._each(method, *args, parallel=parallel, **kwargs), strict=True):
            if "image" not in table.colnames:
                labels = np.array([image.label] * len(table), dtype=str)  # text also when there are no rows
                table.add_column(labels, name="image", index=0)
            tables.append(table)
        return _stack(tables)

    # ----- reading ------------------------------------------------------

    def data(self) -> list[npt.NDArray[Any]]:
        """Return the pixels of every image, as a list of read-only arrays (see :meth:`Fits.data`).

        All of them are in memory at once: for many large images go through them one by one
        (``for image in images``).
        """
        self._in_process("data", "it hands back the pixels themselves")
        return self._each("data")

    def ccd(self) -> list[Any]:
        """Return a copy of every image as an astropy ``CCDData``, as a list (see :meth:`Fits.ccd`)."""
        self._in_process("ccd", "it hands back the images themselves")
        return self._each("ccd")

    def pure_header(self) -> list[Any]:
        """Return the header of every image as an astropy ``Header``, as a list (see :meth:`Fits.pure_header`)."""
        return self._each("pure_header", parallel=True)

    def header(self) -> QTable:
        """Return the headers of all the images as one table, one row per card (see :meth:`Fits.header`)."""
        return self._table_of("header")

    def history(self, myraf_only: bool = True) -> QTable:
        """Return the history of all the images as a table of ``image`` and ``history``, one row per entry.

        ``myraf_only`` is as for :meth:`Fits.history`.
        """
        histories = self._each("history", myraf_only, parallel=True)
        rows = [(image.label, entry) for image, entries in zip(self._images, histories) for entry in entries]
        return QTable(rows=rows, names=("image", "history"), dtype=(str, str))

    def value(self, x: npt.ArrayLike, y: npt.ArrayLike) -> QTable:
        """Return the pixel values at column ``x``, row ``y`` as a table of ``image``, ``x``, ``y`` and ``value``.

        ``x`` and ``y`` are counted from 0: one position, or two lists of them. There is one row for
        every image and position.
        """
        xs, ys = np.broadcast_arrays(np.atleast_1d(x), np.atleast_1d(y))
        self._in_process("value", "it reads a few pixels, so workers would cost more than they save")
        values = self._each("value", xs, ys)
        count = xs.size
        return QTable({
            "image": [label for label in self.labels() for _ in range(count)],
            "x": np.tile(xs.ravel(), len(self)),
            "y": np.tile(ys.ravel(), len(self)),
            "value": np.concatenate([np.ravel(value) for value in values]) if values else np.array([]),
        })

    def imstat(self) -> QTable:
        """Return the statistics of the images as a table, one row for each (see :meth:`Fits.imstat`)."""
        return self._table_of("imstat")

    def hselect(self, keys: str | Sequence[str]) -> QTable:
        """Return the header keywords ``keys`` of all the images as one table, one row per image and keyword.

        A keyword an image lacks keeps its row, with the value masked (see :meth:`Fits.hselect`).
        """
        return self._table_of("hselect", keys)

    def group_by(self, keys: str | Sequence[str]) -> dict[tuple[Any, ...], FitsArray]:
        """Return the images in groups that have the same values of the header keywords ``keys``.

        It is a dictionary: each key is a tuple of the values, in the order of ``keys`` (``None`` for a
        keyword that is missing), and each value a ``FitsArray``. A master flat for each filter
        is made with::

            for (band,), flats in images.group_by("FILTER").items():
                flats.flat_combine(f"flat_{band}.fits")
        """
        count = 1 if isinstance(keys, str) else len(keys)
        return {values: self._subset(positions)
                for values, positions in _header.group_by(self.hselect(keys), count).items()}

    # ----- writing ------------------------------------------------------

    @overload
    def save(self, path: str | Path, overwrite: bool = False, dtype: npt.DTypeLike | None = None,
             save_as: Literal["single", "multi"] | None = None) -> FitsArray: ...

    @overload
    def save(self, path: str | Path, overwrite: bool = False, dtype: npt.DTypeLike | None = None, *,
             save_as: Literal["cube", "mp4", "gif", "adv"], limits: tuple[float, float] | None = None,
             fps: float = _convert.FPS) -> Path: ...

    @overload
    def save(self, path: str | Path, overwrite: bool = False, dtype: npt.DTypeLike | None = None, *, save_as: str,
             limits: tuple[float, float] | None = None, fps: float = _convert.FPS) -> FitsArray | Path: ...

    def save(self, path: str | Path, overwrite: bool = False, dtype: npt.DTypeLike | None = None,
             save_as: str | None = None, limits: tuple[float, float] | None = None,
             fps: float = _convert.FPS) -> FitsArray | Path:
        """Write every image into the folder ``path`` and return a ``FitsArray`` of the new files.

        An image keeps the name of the file it came from, whatever was done to it; one that never
        had a file is ``memory_N.fits``. Images of one file are written to one file again, with its
        primary header, and without the images of it that are not in this ``FitsArray``. Two files
        with the same name are refused, and so are files that are there already, unless
        ``overwrite``; then nothing is written. ``dtype`` is as for :meth:`Fits.save`.

        ``save_as`` writes another kind of file. Then ``path`` is the file to write, but for
        ``"single"``; without an ending it gets the usual one. A ``FitsArray`` of the new images is
        returned for the first two, and the path of the file for the others:

        - ``"single"``: one FITS file for each image in the folder ``path``. The images of
          ``mosaic.fits`` are ``mosaic_1.fits``, ``mosaic_2.fits`` and so on.
        - ``"multi"``: one FITS file with all images, each in an extension with its header, its mask
          and its uncertainty.
        - ``"cube"``: a FITS cube of images of the same size. Its header has what the headers of the
          images have in common, and the table ``PLANES`` in the same file has the rest, one row for
          each image; :meth:`from_cube` gives every image its header back. If the images were taken
          at equal steps, or have wavelengths or the like at equal steps, the third axis says so.
        - ``"mp4"`` or ``"gif"``: a video of ``fps`` frames per second in 256 grey levels, the first
          row at the bottom as in :meth:`show`. ``limits`` are the values that are black and white in
          every frame; without them they come from the first image, as in :meth:`show`.
        - ``"adv"``: an Astronomical Digital Video, with the time and the exposure of each image and
          its header, which :meth:`from_adv` reads. The format holds whole numbers from 0 to 65535;
          images with other values are scaled, all alike, and :meth:`from_adv` undoes it.

        A cube, a video and an ADV file hold no masks and no uncertainties; a warning says so.
        """
        if save_as is not None:
            return self._convert(path, save_as, overwrite, dtype, limits, fps)
        output = _Output.in_folder(path, self._names, overwrite)
        saved = []
        for index, (image, name) in enumerate(zip(self._images, self._names, strict=True)):
            if name.hdu is None:
                saved.append(image.save(output.target(index)[0], overwrite=overwrite, dtype=dtype))
            else:
                saved.append(output.collect(name, partial(_convert.pixels_once, image), dtype))
        return self._new(saved)

    def _convert(self, path: str | Path, kind: str, overwrite: bool, dtype: npt.DTypeLike | None,
                 limits: tuple[float, float] | None, fps: float) -> FitsArray | Path:
        """Write the images as another kind of file (see :meth:`save`)."""
        Checker.choice("save_as", kind, tuple(_convert.KINDS))
        if not self._images:
            raise ValueError("there are no images to write")
        if kind not in _convert.MOVIES and limits is not None:
            raise ValueError(f"limits are for a video or a GIF, not for save_as={kind!r}")
        if kind not in _convert.FITS_KINDS and dtype is not None:
            raise ValueError(f"dtype is for FITS files, not for save_as={kind!r}")
        if limits is not None:
            for limit in limits:
                Checker.finite(limit, "limits")
            if not limits[0] < limits[1]:
                raise ValueError(f"limits={limits!r}: the first is black and must be below the second, which is white")
        Checker.positive(fps, "fps")
        names = single_names(self)
        output = _Output.in_folder(path, names, overwrite) if kind == "single" else None
        bar = _worker.open_progress(self.progress, "save", [len(self._images) * _convert.PASSES.get(kind, 1)])

        def step() -> None:
            _worker.check_cancel(self.cancel)
            if bar is not None:
                bar.advance(0)

        try:
            if output is not None:
                saved = []
                for index, image in enumerate(self._images):
                    step()
                    target = output.target(index)[0]
                    _storage.save(_convert.pixels_once(image), target, overwrite, dtype)
                    saved.append(Fits(path=target))
                return self._new(saved)
            file = _convert.target(path, kind)
            _convert.write(kind, file, self._images, names, step, overwrite, dtype, limits, fps)
        finally:
            if bar is not None:
                bar.close()
        return self._new([Fits(path=file, hdu=number) for number in range(1, len(self._images) + 1)]
                         ) if kind == "multi" else file

    # ----- header and arithmetic ----------------------------------------

    def hedit(self, keys: str | Sequence[str], values: Any = None, comments: str | Sequence[str] | None = None,
              delete: bool = False, value_is_key: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Set or remove header keywords in every image (see :meth:`Fits.hedit`).

        Without ``save_to`` the images change in place and this ``FitsArray`` is returned; in their
        files only the headers are written. With ``save_to`` (a folder) changed copies are written
        there and returned instead, and these images are unchanged.
        """
        if save_to is None:
            Checker.writable(path for path in self.files() if path is not None)
            self._in_process("hedit", "without save_to the edits must reach these images")
            self._each("hedit", keys, values, comments, delete, value_is_key)
            return self
        return self._copies_of("_hedit", save_to, keys, values, comments, delete, value_is_key)

    def imarith(self, other: Any, operator: str, reverse: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Calculate ``image <operator> other`` for every image (see :meth:`Fits.imarith`).

        ``other`` is a number, an array or a ``Fits``, used for every image; or a ``FitsArray`` of the
        same length, whose images are used one for each. A ``Fits`` that is one of these images is
        used as it was before any of them changed.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        if isinstance(other, FitsArray):
            mine = [self._identity(image) for image in self._images]
            theirs = [self._identity(image) for image in other._images]
            if save_to is None and any(image in mine and mine.index(image) != row for row, image in enumerate(theirs)):
                raise ArgumentError("an image cannot be changed in place and be the other image of another one",
                                    advice=Advice("write copies ({})", "save_to", ...))
            return self._images_of("imarith", save_to, operator=operator, reverse=reverse,
                                   each={"other": other._images})
        if isinstance(other, Fits):
            other = self._unchanged(other, save_to)
        return self._images_of("imarith", save_to, other, operator, reverse)

    # numpy leaves ``array * images`` to this class, instead of making an array of images.
    __array_ufunc__ = None

    def _operator(self, other: Any, operator: str, reverse: bool = False) -> FitsArray:
        """Return ``image <operator> other`` for every image as new images (operators never work in place)."""
        if isinstance(other, FitsArray):
            return self._copies_of("_imarith", None, operator=operator, reverse=reverse,
                                   each={"other": other._images})
        return self._copies_of("_imarith", None, other, operator, reverse)

    def __add__(self, other: Any) -> FitsArray:
        return self._operator(other, "+")

    def __radd__(self, other: Any) -> FitsArray:
        return self._operator(other, "+", reverse=True)

    def __sub__(self, other: Any) -> FitsArray:
        return self._operator(other, "-")

    def __rsub__(self, other: Any) -> FitsArray:
        return self._operator(other, "-", reverse=True)

    def __mul__(self, other: Any) -> FitsArray:
        return self._operator(other, "*")

    def __rmul__(self, other: Any) -> FitsArray:
        return self._operator(other, "*", reverse=True)

    def __truediv__(self, other: Any) -> FitsArray:
        return self._operator(other, "/")

    def __rtruediv__(self, other: Any) -> FitsArray:
        return self._operator(other, "/", reverse=True)

    def __pow__(self, other: Any) -> FitsArray:
        return self._operator(other, "**")

    # ----- geometry -----------------------------------------------------

    def crop(self, x: int, y: int, width: int, height: int, save_to: str | Path | None = None) -> FitsArray:
        """Cut the same part out of every image (see :meth:`Fits.crop`).

        An image the part does not fit on is refused before any image has changed.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        for image in self._images:
            with image._named(ValueError):
                _geometry.check_crop(image._shape(), x, y, width, height)
        return self._images_of("crop", save_to, x, y, width, height)

    def bin(self, factor: int | tuple[int, int], method: str = "average",
            save_to: str | Path | None = None) -> FitsArray:
        """Make one pixel of every ``factor`` x ``factor`` pixels in every image (see :meth:`Fits.bin`).

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        return self._images_of("bin", save_to, factor, method)

    def shift(self, x_shift: float = 0.0, y_shift: float = 0.0, interpolant: str = "linear", boundary: str = "nearest",
              constant: float = 0.0, match_iraf: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Move every image by the same ``x_shift`` columns and ``y_shift`` rows (see :meth:`Fits.shift`).

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        return self._images_of("shift", save_to, x_shift, y_shift, interpolant, boundary, constant, match_iraf)

    def rotate(self, angle: float, interpolant: str = "linear", boundary: str = "nearest",
               constant: float = 0.0, match_iraf: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Turn every image ``angle`` degrees counter-clockwise about its centre (see :meth:`Fits.rotate`).

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        return self._images_of("rotate", save_to, angle, interpolant, boundary, constant, match_iraf)

    def align(self, reference: int | Fits = 0, method: str = "stars", interpolant: str = "linear",
              boundary: str = "nearest", constant: float = 0.0, match_iraf: bool = False,
              save_to: str | Path | None = None) -> FitsArray:
        """Put every image on the pixels of ``reference``, so that every star is at the same place on all.

        ``reference`` is the position of one of these images, at first 0, or any ``Fits``. When it is one
        of these images, all are aligned to it as it was before any of them changed. The options
        are as for :meth:`Fits.align`.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        if isinstance(reference, Fits):
            chosen = reference
        else:
            Checker.index("reference", reference, len(self))
            chosen = self._images[int(reference)]
        return self._images_of("align", save_to, self._unchanged(chosen, save_to), method, interpolant, boundary,
                               constant, match_iraf)

    # ----- calibration --------------------------------------------------

    def _check_masters(self, save_to: str | Path | None, zero: Fits | None = None, dark: Fits | None = None,
                       flat: Fits | None = None, exposure: str | None = None, force: bool = False) -> None:
        """Refuse before any image has changed when a correction would fail on one of them.

        In place, a master that is one of the images is refused too: corrected
        with itself, it would be lost.
        """
        masters = {name: master for name, master in (("zero", zero), ("dark", dark), ("flat", flat))
                   if master is not None}
        if save_to is None:
            images = {self._identity(image) for image in self._images}
            for master in masters.values():
                if self._identity(master) in images:
                    raise ArgumentError(
                        f"{master.label} is one of the images: in place it would be corrected with itself and lost",
                        advice=Advice("leave it out, or write copies ({})", "save_to", ...))
        outlines = {name: master._outline() for name, master in masters.items()}
        for image in self._images:
            outline = image._outline()
            with image._named(OverCorrectionError, ShapeMismatchError, UnitMismatchError, HeaderKeyError):
                _calibration.check_masters(outline, outlines, exposure, force)

    def zero_correction(self, zero: Fits, force: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Subtract the master zero (bias) from every image (see :meth:`Fits.zero_correction`).

        Every image is checked before any has changed, as for :meth:`ccdproc`.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        self._check_masters(save_to, zero=zero, force=force)
        return self._images_of("zero_correction", save_to, zero, force)

    def dark_correction(self, dark: Fits, exposure: str | None = "auto", force: bool = False,
                        save_to: str | Path | None = None) -> FitsArray:
        """Subtract the master dark, scaled to its exposure, from every image (see :meth:`Fits.dark_correction`).

        Every image is checked before any has changed, as for :meth:`ccdproc`.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        self._check_masters(save_to, dark=dark, exposure=exposure, force=force)
        return self._images_of("dark_correction", save_to, dark, exposure, force)

    def flat_correction(self, flat: Fits, force: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Divide every image by the master flat, brought to a mean of 1 (see :meth:`Fits.flat_correction`).

        Every image is checked before any has changed, as for :meth:`ccdproc`.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        self._check_masters(save_to, flat=flat, force=force)
        return self._images_of("flat_correction", save_to, flat._flat_for_batch(), force)

    def ccdproc(self, zero: Fits | None = None, dark: Fits | None = None, flat: Fits | None = None,
                exposure: str | None = "auto", force: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Apply the zero, dark and flat corrections given to every image (see :meth:`Fits.ccdproc`).

        Every image is checked first, from its header. If one has another size than a master, has
        the correction already, or lacks the exposure keyword, none of them changes. In place, a
        master that is one of the images is refused too: it would be corrected with itself.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        self._check_masters(save_to, zero, dark, flat, exposure, force)
        if flat is not None:
            flat = flat._flat_for_batch()
        return self._images_of("ccdproc", save_to, zero, dark, flat, exposure, force)

    def cosmic_clean(
        self, sigclip: float = 4.5, sigfrac: float = 0.3, objlim: float = 5.0, gain: float = 1.0,
        readnoise: float = 6.5, satlevel: float = 65535.0, niter: int = 4,
        sepmed: bool = True, cleantype: str = "meanmask", fsmode: str = "median", psfmodel: str = "gauss",
        psffwhm: float = 2.5, psfsize: int = 7, psfk: npt.ArrayLike | None = None, psfbeta: float = 4.765,
        gain_apply: bool = True,
        save_to: str | Path | None = None,
    ) -> FitsArray:
        """Remove cosmic rays from every image (see :meth:`Fits.cosmic_clean` for the options).

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        return self._images_of(
            "cosmic_clean", save_to, sigclip=sigclip, sigfrac=sigfrac, objlim=objlim, gain=gain,
            readnoise=readnoise, satlevel=satlevel, niter=niter, sepmed=sepmed, cleantype=cleantype, fsmode=fsmode,
            psfmodel=psfmodel, psffwhm=psffwhm, psfsize=psfsize, psfk=psfk, psfbeta=psfbeta, gain_apply=gain_apply,
        )

    def combine(self, save_to: str | Path, method: str = "average", reject: str = "none", scale: str = "none",
                nlow: int = 1, nhigh: int = 1, nkeep: int = 1, lsigma: float = 3.0, hsigma: float = 3.0,
                blank: float = 0.0, exposure: str = "EXPTIME", overwrite: bool = False) -> Fits:
        """Combine the images pixel by pixel into one, like IRAF ``imcombine``, and return it.

        It is written to the file ``save_to``; one that is there already is refused unless
        ``overwrite``. The images must have the same size and unit, and they do not change.

        - ``method``: the ``average``, ``median`` or ``sum`` of the values of each pixel.
        - ``reject``: which values to leave out: ``none``; ``minmax``, the ``nlow`` lowest and the ``nhigh``
          highest; ``avsigclip``, IRAF's averaged sigma clipping, the values more than ``lsigma``
          below or ``hsigma`` above the median; or ``sigclip``, ccdproc's sigma clipping, which gives
          other results than IRAF's.
        - ``nkeep``: how many values ``avsigclip`` keeps at least; a negative number is how many it
          may leave out at most.
        - ``scale``: bring the images to the same level first, by their ``mode``, ``median`` or ``mean``,
          or by the ``exposure`` keyword (``scale="exposure"``); ``none`` takes them as they are.
        - ``blank``: the value of a pixel with nothing to combine, which is masked as well.

        The result is float32, with the header and the WCS of the first image, the number of
        images in ``NCOMBINE``, and the mean ``EXPTIME`` and ``DARKTIME``. Masked pixels are left out.

        The images need not fit in the memory together: of files that are too large for the budget
        (:func:`myraflib.temp.budget_bytes`) some lines are read at a time.
        """
        return self._combine("combine", save_to, overwrite, {
            "method": method, "reject": reject, "scale": scale, "nlow": nlow, "nhigh": nhigh, "nkeep": nkeep,
            "lsigma": lsigma, "hsigma": hsigma, "blank": blank, "exposure": exposure,
        })

    def zero_combine(self, save_to: str | Path, overwrite: bool = False, **options: Any) -> Fits:
        """Combine zero (bias) images into a master zero, like IRAF ``zerocombine``, and return it.

        It is the average of each pixel without its highest value. ``options`` are options of
        :meth:`combine` that change this; ``save_to`` and ``overwrite`` are as there.
        """
        return self._combine("zero_combine", save_to, overwrite, self._preset("zero", options))

    def dark_combine(self, save_to: str | Path, overwrite: bool = False, **options: Any) -> Fits:
        """Combine dark images into a master dark, like IRAF ``darkcombine``, and return it.

        It is the average of each pixel without its highest value, after the images are scaled to
        the same exposure. ``options`` are options of :meth:`combine` that change this; ``save_to`` and
        ``overwrite`` are as there.
        """
        return self._combine("dark_combine", save_to, overwrite, self._preset("dark", options))

    def flat_combine(self, save_to: str | Path, overwrite: bool = False,
                     minreplace: float = _calibration.MINREPLACE, **options: Any) -> Fits:
        """Combine flat images into a master flat, like IRAF ``flatcombine``, and return it.

        It is the average of each pixel with ``avsigclip`` rejection, after the images are scaled to
        the same mode; ``blank`` is 1. ``options`` are options of :meth:`combine` that change this;
        ``save_to`` and ``overwrite`` are as there.

        First, pixels below ``minreplace`` are raised to it, as in IRAF's ``ccdproc``, so that no image
        is divided by 0 where the camera has dead pixels. So correct the flats with the zero and the
        dark before. Flats with a median below 10 times ``minreplace``, for example ones brought to a mean of
        1, are left as they are, with a warning: normal pixels would be raised too. Give a smaller
        ``minreplace`` for them, such as 0.001.
        """
        return self._combine("flat_combine", save_to, overwrite, self._preset("flat", options), minreplace)

    @staticmethod
    def _preset(kind: str, options: dict[str, Any]) -> dict[str, Any]:
        """Return the options of the preset ``kind``, changed by ``options``."""
        preset = _calibration.PRESETS[kind]
        unknown = sorted(set(options) - set(preset))
        if unknown:
            raise TypeError(f"unknown combine option(s): {', '.join(unknown)}")
        return {**preset, **options}

    def _combine(self, name: str, save_to: str | Path, overwrite: bool, params: dict[str, Any],
                 minreplace: float | None = None) -> Fits:
        """Combine the images and write the result; ``minreplace`` is for flats (see :meth:`flat_combine`)."""
        if not self._images:
            raise ValueError("nothing to combine")
        target = Path(save_to)
        Checker.overwrite([target], overwrite)  # before the work, not after it
        labels, parts, samples, lowest = self.labels(), self._parts(), None, None
        if len(parts) > 1 and (minreplace is not None or params["scale"] in _calibration.STATISTICS):
            samples = self._each("_sample", desc=name, parallel=True)  # a level is that of a whole image
        made = []
        for lines in parts:
            ccds = self._each("_lines", lines, desc=name)
            if minreplace is not None and lowest is None:
                samples = samples or [_imcombine.sample(ccd.data, ccd.mask) for ccd in ccds]
                lowest = _calibration.lowest_values(ccds, samples, minreplace, labels)
            made.append(_calibration.combine(ccds, **params, labels=labels, samples=samples, lowest=lowest,
                                             check=lambda: _worker.check_cancel(self.cancel)))
            del ccds  # before the next lines are read
        if minreplace is not None:
            params = {**params, "minreplace": minreplace}
        result = self._images[0]._derived(_calibration.joined(made), name, {"images": labels, **params})
        return result.save(target, overwrite)

    def _parts(self) -> list[slice]:
        """Return the lines of these images, which must be of one size, in parts to read one after the other.

        Each part is as many lines as the memory budget allows, counting those of all the images together.
        """
        shape = self._images[0]._shape()
        for image in self._images:
            Checker.shape(shape, image._shape(), image.label)
        height, width = shape
        needed = height * width * sum(image._bytes_per_pixel() + 1 for image in self._images  # 1: there may be a mask
                                      if not image._is_loaded())
        budget, lines = temp.budget_bytes(), height
        if needed > budget:
            lines = min(height, max(_calibration.block_lines(len(self), width), height * budget // needed))
            logger.info("the images need about %s, over the memory budget of %s: %d of %d lines are read at a time",
                        temp.size_text(needed), temp.size_text(budget), lines, height)
        return [slice(start, start + lines) for start in range(0, height, lines)]

    # ----- detection and photometry -------------------------------------

    def background(self, box_size: int = 64, filter_size: int = 3) -> list[Any]:
        """Return the sky background of every image as a map, as a list (see :meth:`Fits.background`)."""
        self._in_process("background", "it hands back the background maps themselves")
        return self._each("background", box_size, filter_size)

    def background_level(self, box_size: int = 64, filter_size: int = 3) -> QTable:
        """Return the level and the noise of the sky, one row per image (see :meth:`Fits.background_level`)."""
        return self._table_of("background_level", box_size, filter_size)

    def background_map(self, save_to: str | Path, box_size: int = 64, filter_size: int = 3, rms: bool = False,
                       overwrite: bool = False) -> FitsArray:
        """Write the sky background of every image to the folder ``save_to`` (see :meth:`Fits.background_map`).

        Files that are there already are refused unless ``overwrite``: then they are replaced when all
        the maps are ready. The files of these images are never replaced.
        """
        targets = {(Path(save_to) / name.file).resolve() for name in self._names}
        if targets & {path.resolve() for path in self.files() if path is not None}:
            raise ValueError(f"the maps would replace the images themselves: choose another folder than {save_to}")

        def write(folder: str | Path) -> FitsArray:
            return self._copies_of("_background_map", folder, box_size, filter_size, rms)

        return replace_files(save_to, write, self) if overwrite else write(save_to)

    def extract(self, threshold: float = 1.5, n_pixels: int = 5, deblend: bool = True, n_levels: int = 32,
                contrast: float = 0.005, box_size: int = 64, filter_size: int = 3) -> QTable:
        """Return the sources in all the images as one table, found as SExtractor does (see :meth:`Fits.extract`)."""
        return self._table_of("extract", threshold, n_pixels, deblend, n_levels, contrast, box_size, filter_size)

    def daofind(self, fwhm: float = 2.5, threshold: float = 4.0, sigma: float | None = None, ratio: float = 1.0,
                theta: float = 0.0, sigma_radius: float = 1.5, sharpness: tuple[float, float] = (0.2, 1.0),
                roundness: tuple[float, float] = (-1.0, 1.0), exclude_border: bool = False) -> QTable:
        """Return the stars in all the images as one table, found as DAOFIND does (see :meth:`Fits.daofind`)."""
        return self._table_of("daofind", fwhm, threshold, sigma, ratio, theta, sigma_radius, sharpness, roundness,
                              exclude_border)

    def photometry(
        self, xs: Any = None, ys: npt.ArrayLike | None = None, apertures: float | Sequence[float] = 3.0,
        annulus: float = 10.0, dannulus: float = 10.0, zmag: float = 25.0, itime: float | str = 1.0,
        epadu: float | str = 1.0, readnoise: float = 0.0, calgorithm: str | None = None, cbox: float = 5.0,
        salgorithm: str = "mode", headers: Sequence[str] | None = None, fwhm_gauss: bool = False,
        track: bool = False, reference: int | Fits = 0,
    ) -> QTable:
        """Measure the brightness of stars in every image; return one table (see :meth:`Fits.photometry`).

        The options and the columns are as there; ``order`` is the number of the image, from 1.

        Without ``track``, the same positions are measured on every image. Sky positions are placed
        with the WCS of each.

        With ``track=True`` the stars are followed from image to image, so the images need not be
        aligned. The positions are those on ``reference``, the number of one of these images (from
        0) or any ``Fits``; without ``xs``, all the reference's clean sources are measured, the
        brightest first. Each image is matched to the reference by the pattern of its stars, and
        each star is then centred (``calgorithm`` is ``centroid`` unless given). An image that cannot be
        matched is placed by its WCS; without one, the positions are measured as given, with no
        ``id`` and with the flag ``frame not matched``. An image on which no star can be measured is
        left out. ``table.meta["tracking"]`` says how each image was placed: ``match``, ``wcs``, ``none`` or
        ``skipped``.
        """
        options: dict[str, Any] = {
            "apertures": apertures, "annulus": annulus, "dannulus": dannulus, "zmag": zmag, "itime": itime,
            "epadu": epadu, "readnoise": readnoise, "cbox": cbox, "salgorithm": salgorithm, "headers": headers,
            "fwhm_gauss": fwhm_gauss,
        }
        if not track:
            if xs is None:
                raise ArgumentError("there are no positions to measure", advice=Advice(
                    "give them, or use {} to follow the reference's stars", "track"))
            tables = self._each("photometry", xs, ys, calgorithm=calgorithm or "none", parallel=True, **options)
            for order, table in enumerate(tables, start=1):
                table["order"] = order
            return _stack(tables)
        return self._tracked(xs, ys, reference, calgorithm or "centroid", options)

    def _tracked(self, xs: Any, ys: Any, reference: int | Fits, calgorithm: str,
                 options: dict[str, Any]) -> QTable:
        """Return the tracked photometry (see :meth:`photometry`)."""
        if isinstance(reference, Fits):
            chosen = reference
        else:
            Checker.index("reference", reference, len(self))
            chosen = self._images[int(reference)]
        was_loaded = chosen._is_loaded()
        try:
            ccd = chosen._loaded()
            sources = _photometry.source_positions(ccd)
            if xs is None:
                if not len(sources):
                    raise ArgumentError("the reference has no clean sources to track",
                                        advice=Advice("give the positions ({})", "xs", ...))
                points = sources
            else:
                points = np.column_stack(chosen._pixels(xs, ys))
            wcs = ccd.wcs
        finally:
            if not was_loaded:
                chosen._unload()
        results = self._each("_tracked_photometry", points, sources, wcs, calgorithm=calgorithm,
                             desc="photometry", parallel=True, **options)
        tables, tracking = [], {}
        for order, (image, (table, how)) in enumerate(zip(self._images, results, strict=True), start=1):
            tracking[image.label] = how
            if table is not None:
                table["order"] = order
                tables.append(table)
        if not tables:
            raise ValueError("no frame could be measured: every star was off the image or not centred")
        stacked = _stack(tables)
        stacked.meta["tracking"] = tracking
        return stacked

    # ----- astrometry ---------------------------------------------------

    def pixels_to_skys(self, xs: Any, ys: npt.ArrayLike | None = None) -> QTable:
        """Return where the same pixels of every image are on the sky (see :meth:`Fits.pixels_to_skys`)."""
        return self._table_of("pixels_to_skys", xs, ys)

    def skys_to_pixels(self, skys: Any = None, ra: Any = None, dec: Any = None) -> QTable:
        """Return the pixels of the same sky positions on every image (see :meth:`Fits.skys_to_pixels`)."""
        return self._table_of("skys_to_pixels", skys, ra, dec)

    def map_to_sky(self, server: str | None = None) -> QTable:
        """Return the objects Simbad knows inside every image, as one table (see :meth:`Fits.map_to_sky`)."""
        return self._table_of("map_to_sky", _astrometry.simbad_server(server))

    def solve_field(self, api_key: str | None = None, timeout: int = 120,
                    force_image_upload: bool = False, save_to: str | Path | None = None) -> FitsArray:
        """Find the WCS of every image with astrometry.net (see :meth:`Fits.solve_field`).

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        return self._images_of("solve_field", save_to, api_key, timeout, force_image_upload)

    # ----- display ------------------------------------------------------

    def show(self, scale: bool = True, sources: Any = None, output: str | Path | None = None,
             interval: int = 200) -> Path | None:
        """Play the images one after another, or draw them to the GIF ``output`` and return its path.

        ``interval`` is the time for each image in milliseconds. The grey levels are chosen on the
        first image. ``scale`` and ``sources`` are as for :meth:`Fits.show`; sky positions are placed
        with the WCS of each image.
        """
        positions = None if sources is None else [image._pixels(sources) for image in self._images]
        return _plotting.animate(self.data(), titles=self.labels(), scale=scale, interval=interval, output=output,
                                 positions=positions)

    def coordinate_picker(self, scale: bool = True) -> QTable:
        """Show the images in turn, and return the points clicked as a table of ``image``, ``x`` and ``y``.

        The next image comes when the window is closed (see :meth:`Fits.coordinate_picker`).
        """
        self._in_process("coordinate_picker", "the clicks happen in this window")
        return self._table_of("coordinate_picker", scale, parallel=False)

    # ----- timing -------------------------------------------------------

    def shift_time(self, amount: Any, unit: str | None = None, key: str = "DATE-OBS",
                   output_key: str = _timing.KEYS["time"], save_to: str | Path | None = None) -> FitsArray:
        """Write the header's time, moved by ``amount``, to the header of every image (see :meth:`Fits.shift_time`).

        If one of the images does not have this time, none of them changes.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        self._each("_shifted_time", amount, unit, key, desc="shift_time", parallel=True)
        return self._images_of("shift_time", save_to, amount, unit, key, output_key)

    def timing(self, target: Any = None, location: Any = None, time: str = "mid",
               exposure: float | str | None = "EXPTIME", west_longitude: bool = False,
               airmass: str = "effective", scale: float | None = _timing.IRAF_SCALE) -> list[_timing.Timing]:
        """Return the JD, HJD, BJD, airmass and altitude of every image, as a list (see :meth:`Fits.timing`)."""
        return self._each("timing", target, location, time, exposure, west_longitude, airmass, scale, parallel=True)

    def set_timing(self, target: Any = None, location: Any = None, time: str = "mid",
                   exposure: float | str | None = "EXPTIME", west_longitude: bool = False,
                   airmass: str = "effective", scale: float | None = _timing.IRAF_SCALE,
                   iraf_keys: bool = False, values: Sequence[_timing.Timing] | None = None,
                   save_to: str | Path | None = None) -> FitsArray:
        """Write the JD, HJD, BJD and airmass to the header of every image (see :meth:`Fits.set_timing`).

        The values of all the images are calculated first. If that fails for one, none of them changes.

        Without ``save_to`` the images change in place, in their files too, and this
        ``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
        and returned instead, and these images are unchanged.
        """
        options = (target, location, time, exposure, west_longitude, airmass, scale)
        if values is None:
            values = self.timing(*options)
        return self._images_of("set_timing", save_to, *options, iraf_keys, each={"values": values})


def replace_files(folder: str | Path, write: Callable[[Path], FitsArray], images: FitsArray | None = None) -> FitsArray:
    """Return the images that ``write`` makes, in ``folder``, where they replace the files with their names.

    ``write`` gets a hidden folder there to write them to, and they are moved when all of them are
    ready. After an error, a cancel or Ctrl+C the files in ``folder`` are as they were. ``images`` are
    those the copies are made from: a file of theirs with several images is not replaced, because a
    copy has only the images that were chosen, and no tables.
    """
    target = Path(folder)
    for name in images._names if images is not None else ():
        if name.source is not None and name.source == (target / name.file).resolve():
            raise ValueError(f"{name.file}: a copy would replace the file itself, which can hold more than these "
                             "images: choose another folder, or change it in place")
    target.mkdir(parents=True, exist_ok=True)
    with _writing.hidden_folder(target) as ready:
        made = write(ready)
        for path in dict.fromkeys(path for path in made.files() if path is not None):
            _writing.move(path, target / path.name)
    return made._new([Fits(path=target / image.path.name, hdu=image._hdu) for image in made if image.path is not None])


class _Parts:
    """The new images of files with several of them, until a file has all of its own: then it is written, once."""

    def __init__(self, wanted: Sequence[tuple[Path, int | None]]) -> None:
        self.wanted = Counter(path for path, _ in wanted)
        self.there: dict[Path, dict[int | None, Callable[[], Any]]] = {path: {} for path in self.wanted}

    def add(self, path: Path, hdu: int | None, read: Callable[[], Any]) -> dict[int | None, Callable[[], Any]] | None:
        """Take the image ``hdu`` of the file ``path``; return all of the file's when this was the last one."""
        self.there[path][hdu] = read
        return self.there.pop(path) if len(self.there[path]) == self.wanted[path] else None


class _Batch:
    """Where the results of a batch go; those of one file wait for each other in a hidden folder beside it."""

    def __init__(self) -> None:
        self._open = ExitStack()
        self._folders: dict[Path, Path] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *error: object) -> None:
        self._open.close()
        self._folders.clear()

    def waiting(self, folder: Path, index: int) -> Path:
        """Return where image ``index`` waits in ``folder``."""
        if folder not in self._folders:
            self._folders[folder] = self._open.enter_context(_writing.hidden_folder(folder))
        return self._folders[folder] / f"{index}.fits"


class _InPlace(_Batch):
    """A batch that changes several images of one file in place: it is written once, when all of them are ready.

    Workers that wrote to one file at the same time would each undo what the others did.
    """

    def __init__(self, images: Sequence[Fits]) -> None:
        super().__init__()
        self.images = images
        self.parts = _Parts([(image.path, image._number()) for image in images if image.path is not None])

    def target(self, index: int) -> tuple[Path, bool] | None:
        """Return where the result for image ``index`` waits; ``None`` for one that is only in memory."""
        path = self.images[index].path
        return None if path is None else (self.waiting(path.parent, index), True)

    def keep(self, index: int, image: Fits) -> Fits:
        """Take a result made in this process."""
        if (target := self.target(index)) is None:
            return image
        image.save(target[0])
        return self.adopt(index, target[0])

    def adopt(self, index: int, path: Path) -> Fits:
        """Take a result that waits in ``path``; when it is the last one of its file, change the file."""
        changed = self.images[index]
        assert changed.path is not None
        if (ready := self.parts.add(changed.path, changed._number(), partial(_storage.load, path))) is not None:
            _extensions.rewrite(changed.path, ready)
        changed._ccd = None  # read again when next needed
        return changed

    def cancelled(self) -> None:
        """Files with all of their images ready were changed; the others are as they were."""


class _Output(_Batch):
    """Where a batch's image results are written: ``save_to`` (a folder) or a temporary-session batch."""

    def __init__(self, names: Sequence[str | _Name], directory: Path | None = None, session: temp.Session | None = None,
                 batch: int = 0, overwrite: bool = False) -> None:
        super().__init__()
        self.names = [name if isinstance(name, _Name) else _Name(name) for name in names]
        self.session, self.batch, self.overwrite = session, batch, overwrite
        # Absolute: workers keep the folder they were started in, and this process may have changed its own since.
        self.directory = directory.absolute() if directory is not None else None
        self.parts = _Parts([(Path(name.file), name.hdu) for name in self.names if name.hdu is not None])
        self.places: dict[str, dict[int, int | None]] = {}  # of the images in the new files
        for name in self.names:
            if name.hdu is not None and self.directory is not None and name.file not in self.places:
                numbers = [other.hdu for other in self.names if other.file == name.file and other.hdu is not None]
                itself = (self.directory / name.file).resolve() == name.source  # nothing moves there
                self.places[name.file] = {hdu: hdu for hdu in numbers} if itself else _extensions.places(numbers)

    @classmethod
    def in_folder(cls, folder: str | Path, names: Sequence[str | _Name], overwrite: bool = False) -> _Output:
        """Return one that writes files called ``names`` to ``folder``, which is made if needed.

        A name that is there twice is refused, and so is a file that exists, unless ``overwrite``: all
        of them now, before anything is written. Images of one file have its name together.
        """
        output = cls(names, directory=Path(folder), overwrite=overwrite)
        assert output.directory is not None
        Checker.unique("output file names", [str(name) for name in output.names])
        files = [file for file, _ in dict.fromkeys((name.file, name.source) for name in output.names)]
        Checker.unique("output file names", files)
        Checker.overwrite((output.directory / file for file in files), overwrite)
        output.directory.mkdir(parents=True, exist_ok=True)
        return output

    def target(self, index: int) -> tuple[Path, bool]:
        """Return where frame ``index`` goes, and whether an existing file there may be replaced."""
        name = self.names[index]
        if self.directory is not None:
            if name.hdu is not None:
                return self.waiting(self.directory, index), True
            return self.directory / name.file, self.overwrite  # the user's files: only when asked to
        assert self.session is not None
        return self.session.frame_path(self.batch, index, name.alone), True

    def keep(self, index: int, image: Fits) -> Fits:
        """Write ``image`` (made in this process) and return it as a lazily loaded ``Fits``."""
        path, overwrite = self.target(index)
        image.save(path, overwrite=overwrite)
        return self.adopt(index, path)

    def adopt(self, index: int, path: Path) -> Fits:
        """Return the frame written to ``path`` (by this process or a worker) as a lazily loaded ``Fits``."""
        if self.session is not None:
            return self.session.finished(self.batch, index, path)
        if self.names[index].hdu is not None:
            return self.collect(self.names[index], partial(_storage.load, path))
        return Fits(path=path)

    def collect(self, name: _Name, read: Callable[[], Any], dtype: npt.DTypeLike | None = None) -> Fits:
        """Take an image of a file with several, and write the file with the last one; return it as it is there."""
        assert self.directory is not None and name.source is not None and name.hdu is not None
        target = self.directory / name.file
        if (ready := self.parts.add(Path(name.file), name.hdu, read)) is not None:
            images = {hdu: get for hdu, get in ready.items() if hdu is not None}
            _extensions.write_copy(target, name.source, images, self.overwrite, dtype)
        return Fits(path=target, hdu=self.places[name.file][name.hdu])

    def cancelled(self) -> None:
        """Keep a cancelled batch's temporary files at exit when ``temp.auto_clean`` is off."""
        from myraflib.config import config

        if self.session is not None and not config.get("temp.auto_clean"):
            self.session.keep_on_exit()
            logger.warning("finished frames kept in %s (temp.auto_clean is off)", self.session.path)


def _stack(tables: Sequence[QTable]) -> QTable:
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
