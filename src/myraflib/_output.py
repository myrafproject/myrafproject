"""Where the images that a batch makes go: their names, and the files they are written to.

- :class:`Name`: the name of the file of each image. Images of one file go into one file
  together, with its primary header.
- :class:`Output`: a folder, or temporary files when the results are too many for the memory.
- :class:`InPlace`: the images of one file are changed there together.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Self

import numpy.typing as npt

from myraflib import _extensions, _storage, _writing, temp
from myraflib.choices import PACKED_ENDINGS
from myraflib.config import config
from myraflib.fits import Fits
from myraflib.utils import Checker

if TYPE_CHECKING:
    from myraflib.fitsarray import FitsArray

logger = logging.getLogger(__name__)


def file_stem(path: Path) -> str:
    """Return a file's name without its extensions (``a.fits.gz`` gives ``a``, ``m.mp4`` gives ``m``)."""
    name = path.name
    for suffix in PACKED_ENDINGS:
        name = name.removesuffix(suffix)
    return name.rsplit(".", 1)[0] if "." in name else name


def frame_name(stem: str, index: int) -> str:
    """Return the file name of one frame or plane: ``<stem>_00000.fits``."""
    return f"{stem}_{index:05d}.fits"


def frame_names(path: str | Path, count: int) -> list[str]:
    """Return the file names of the first ``count`` frames or planes of ``path``: ``<name>_00000.fits``, ..."""
    return [frame_name(file_stem(Path(path)), index) for index in range(count)]


def picture_names(paths: Sequence[str | Path]) -> list[str]:
    """Return the file names of the FITS images made from pictures: ``<name>.fits``."""
    return [f"{file_stem(Path(path))}.fits" for path in paths]


def single_names(images: FitsArray) -> list[str]:
    """Return the file names of images that are written to a file each (``save_as="single"``)."""
    return [name.alone for name in images._names]


class Name(NamedTuple):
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


def file_name(image: Fits) -> Name:
    """Return the name an image is saved under: its file's name, or ``memory_N.fits``."""
    if image.path is None:
        return Name(f"{image.label}.fits")
    place = image._place()
    return Name(image.path.name) if place is None else Name(image.path.name, place, image.path)


class Parts:
    """The new images of files with several of them, until a file has all of its own: then it is written, once."""

    def __init__(self, wanted: Sequence[tuple[Path, int | None]]) -> None:
        self.wanted = Counter(path for path, _ in wanted)
        self.there: dict[Path, dict[int | None, Callable[[], Any]]] = {path: {} for path in self.wanted}

    def add(self, path: Path, hdu: int | None, read: Callable[[], Any]) -> dict[int | None, Callable[[], Any]] | None:
        """Take the image ``hdu`` of the file ``path``; return all of the file's when this was the last one."""
        self.there[path][hdu] = read
        return self.there.pop(path) if len(self.there[path]) == self.wanted[path] else None


class Results:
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


class InPlace(Results):
    """A batch that changes several images of one file in place: it is written once, when all of them are ready.

    Workers that wrote to one file at the same time would each undo what the others did.
    """

    def __init__(self, images: Sequence[Fits]) -> None:
        super().__init__()
        self.images = images
        self.parts = Parts([(image.path, image._number()) for image in images if image.path is not None])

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


class Output(Results):
    """Where a batch's image results are written: ``save_to`` (a folder) or a temporary-session batch."""

    def __init__(self, names: Sequence[str | Name], directory: Path | None = None, session: temp.Session | None = None,
                 batch: int = 0, overwrite: bool = False) -> None:
        super().__init__()
        self.names = [name if isinstance(name, Name) else Name(name) for name in names]
        self.session, self.batch, self.overwrite = session, batch, overwrite
        # Absolute: workers keep the folder they were started in, and this process may have changed its own since.
        self.directory = directory.absolute() if directory is not None else None
        self.parts = Parts([(Path(name.file), name.hdu) for name in self.names if name.hdu is not None])
        self.places: dict[str, dict[int, int | None]] = {}  # of the images in the new files
        for name in self.names:
            if name.hdu is not None and self.directory is not None and name.file not in self.places:
                numbers = [other.hdu for other in self.names if other.file == name.file and other.hdu is not None]
                itself = (self.directory / name.file).resolve() == name.source  # nothing moves there
                self.places[name.file] = {hdu: hdu for hdu in numbers} if itself else _extensions.places(numbers)

    @classmethod
    def in_folder(cls, folder: str | Path, names: Sequence[str | Name], overwrite: bool = False) -> Output:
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

    def collect(self, name: Name, read: Callable[[], Any], dtype: npt.DTypeLike | None = None) -> Fits:
        """Take an image of a file with several, and write the file with the last one; return it as it is there."""
        assert self.directory is not None and name.source is not None and name.hdu is not None
        target = self.directory / name.file
        if (ready := self.parts.add(Path(name.file), name.hdu, read)) is not None:
            images = {hdu: get for hdu, get in ready.items() if hdu is not None}
            _extensions.write_copy(target, name.source, images, self.overwrite, dtype)
        return Fits(path=target, hdu=self.places[name.file][name.hdu])

    def cancelled(self) -> None:
        """Keep a cancelled batch's temporary files at exit when ``temp.auto_clean`` is off."""
        if self.session is not None and not config.get("temp.auto_clean"):
            self.session.keep_on_exit()
            logger.warning("finished frames kept in %s (temp.auto_clean is off)", self.session.path)
