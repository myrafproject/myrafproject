"""The paths by which the window knows images.

An image is known by the path of its file. One of several in a file is known as in IRAF, by the number of its HDU too:
``mosaic.fits[2]``. The library takes both, and ``path.name`` is what the user sees.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

from myraflib.files import file_and_hdu
from myraflib.fitsarray import FitsArray


def file_of(path: Path) -> Path:
    """Return the file that the image ``path`` is in."""
    return file_and_hdu(path, None)[0] if path.name.endswith("]") else path


def files_of(paths: Iterable[Path]) -> list[Path]:
    """Return the files that images are in, each once, as the library writes them: without links."""
    return list(dict.fromkeys(file_of(path).resolve() for path in paths))


def in_file(path: Path) -> list[Path]:
    """Return every image of a file; an image is returned as it is, and so is the only one of a file."""
    images = FitsArray.from_paths([path])
    if file_of(path) != path or len(images) == 1 and images[0].hdu is None:
        return [path]
    return [path.with_name(f"{path.name}[{image.hdu}]") for image in images]


def of_images(images: FitsArray) -> list[Path]:
    """Return the images of the library that are in files."""
    return [Path(image.label) for image in images if image.path is not None]


def in_files(files: Sequence[Path], known: Iterable[Path]) -> list[Path]:
    """Return ``files`` with, for each of them, the images that are ``known`` in it."""
    wanted = dict.fromkeys(files)
    return list(wanted | dict.fromkeys(path for path in known if path not in wanted and file_of(path) in wanted))
