"""The errors MYRaf raises. Each is also of the built-in kind it is closest to, such as ``ValueError``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Advice:
    """What helps against an error, for a program that says it in its own words, as the command line does.

    ``text`` is a sentence with ``{}`` in the place of the argument ``option`` with its ``value`` (``...``: any), or of
    the ``method`` to call. ``str()`` fills it in as Python has it: ``use overwrite=True to replace it``.
    """

    text: str
    option: str = ""
    value: Any = True
    method: str = ""

    def __str__(self) -> str:
        return self.text.format(self.method or f"{self.option}={'...' if self.value is ... else repr(self.value)}")


class MYRafError(Exception):
    """The kind all the others are of: ``except MYRafError`` catches every one of them.

    ``args[0]`` says what is wrong, and ``advice`` what helps, if anything does. ``str()`` gives both.
    """

    def __init__(self, *args: object, advice: Advice | None = None) -> None:
        super().__init__(*args)
        self.advice = advice

    def __str__(self) -> str:
        return super().__str__() if self.advice is None else f"{super().__str__()}; {self.advice}"


class ArgumentError(MYRafError, ValueError):
    """An argument is missing, or does not fit the others; ``advice`` says which one helps."""


class FileFormatError(MYRafError, ValueError):
    """A file does not hold an image MYRaf can read, or is of a kind that cannot be changed in place."""


class CubeError(FileFormatError):
    """The file holds a cube, not an image: ``FitsArray.from_cube`` makes an image of each plane."""


class ReadOnlyError(MYRafError, PermissionError):
    """The file is write-protected, so it is not changed in place; ``save_to`` writes a copy."""


class OverwriteError(MYRafError, FileExistsError):
    """A file is there already: only ``overwrite=True`` replaces it."""


class ShapeMismatchError(MYRafError, ValueError):
    """Two images, or an image and an array, do not have the same size."""


class UnitMismatchError(MYRafError, ValueError):
    """Two images to add, subtract or combine do not have the same unit."""


class OperatorError(MYRafError, ValueError):
    """The operator is none of ``+ - * / **``, or ``**`` got something else than a number."""


class OverCorrectionError(MYRafError, ValueError):
    """The image has this correction already; ``force=True`` applies it again."""


class HeaderKeyError(MYRafError, KeyError):
    """The header lacks a keyword that is needed, or its value cannot be used."""


class MatchError(MYRafError, RuntimeError):
    """Two images could not be matched by their stars: too few of them, or no pattern in common."""


class CoordinateError(MYRafError, ValueError):
    """A sky position cannot be read, or an object's name was not found."""


class NotSolvedError(MYRafError, ValueError):
    """The image has no WCS; ``solve_field`` finds it."""


class SolveError(MYRafError, RuntimeError):
    """astrometry.net could not solve the image, or did not do so in time."""


class SimbadError(MYRafError, RuntimeError):
    """Simbad did not answer, or refused the question."""


class ApiKeyError(MYRafError, ValueError):
    """There is no astrometry.net API key, neither given nor in the settings."""


class DisplayError(MYRafError, RuntimeError):
    """No window can be opened to show an image: there is no display, or neither Qt nor Tk."""


class ConfigError(MYRafError, ValueError):
    """A setting or an observatory does not exist, or cannot take this value."""


class Cancelled(MYRafError, RuntimeError):
    """The work was stopped through its cancel event; the images that were finished are kept."""
