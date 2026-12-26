"""``ImageOps``: the methods ``Fits`` and ``FitsArray`` share, declared once.

mypy checks that both classes satisfy it (see the end of this module), so the
two can never drift apart. The CLI's parity test reads its method list from
:data:`METHODS`. An argument that may be left out has ``...`` here: its default
stands in the classes, and ``tests/test_parameters.py`` compares them.

Operations that make images return ``Self`` (a ``Fits`` for ``Fits``, a
``FitsArray`` for ``FitsArray``); tables are ``QTable`` for both (``FitsArray``
stacks them, one block per image). Methods whose ``Fits`` result is one value
(``data``, ``ccd``, ``pure_header``, ``background``, ``timing``) are typed
``Any``: ``FitsArray`` returns one per image. ``value`` and ``history`` are
also ``Any``: ``FitsArray`` returns a ``QTable`` for them.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, Self

import numpy.typing as npt
from astropy.table import QTable

if TYPE_CHECKING:
    from myraflib.fits import Fits
    from myraflib.fitsarray import FitsArray


class ImageOps(Protocol):
    """The shared methods of ``Fits`` and ``FitsArray``."""

    # ----- reading ------------------------------------------------------

    def data(self) -> Any: ...

    def ccd(self) -> Any: ...

    def pure_header(self) -> Any: ...

    def header(self) -> QTable: ...

    def hselect(self, keys: str | Sequence[str]) -> QTable: ...

    def history(self, myraf_only: bool = ...) -> Any: ...

    def value(self, x: npt.ArrayLike, y: npt.ArrayLike) -> Any: ...

    def imstat(self) -> QTable: ...

    # ----- header and arithmetic ----------------------------------------

    def hedit(self, keys: str | Sequence[str], values: Any = ..., comments: str | Sequence[str] | None = ...,
              delete: bool = ..., value_is_key: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    def imarith(self, other: Any, operator: str, reverse: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    # ----- geometry -----------------------------------------------------

    def crop(self, x: int, y: int, width: int, height: int, save_to: str | Path | None = ...) -> Self: ...

    def bin(self, factor: int | tuple[int, int], method: str = ...,
            save_to: str | Path | None = ...) -> Self: ...

    def shift(self, x_shift: float = ..., y_shift: float = ..., interpolant: str = ..., boundary: str = ...,
              constant: float = ..., match_iraf: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    def rotate(self, angle: float, interpolant: str = ..., boundary: str = ...,
               constant: float = ..., match_iraf: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    def align(self, reference: Fits, method: str = ..., interpolant: str = ..., boundary: str = ...,
              constant: float = ..., match_iraf: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    # ----- calibration --------------------------------------------------

    def zero_correction(self, zero: Fits, force: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    def dark_correction(self, dark: Fits, exposure: str | None = ..., force: bool = ...,
                        save_to: str | Path | None = ...) -> Self: ...

    def flat_correction(self, flat: Fits, force: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    def ccdproc(self, zero: Fits | None = ..., dark: Fits | None = ..., flat: Fits | None = ...,
                exposure: str | None = ..., force: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    def cosmic_clean(
        self, sigclip: float = ..., sigfrac: float = ..., objlim: float = ..., gain: float = ...,
        readnoise: float = ..., satlevel: float = ..., niter: int = ...,
        sepmed: bool = ..., cleantype: str = ..., fsmode: str = ..., psfmodel: str = ...,
        psffwhm: float = ..., psfsize: int = ..., psfk: npt.ArrayLike | None = ..., psfbeta: float = ...,
        gain_apply: bool = ..., save_to: str | Path | None = ...,
    ) -> Self: ...

    # ----- detection and photometry -------------------------------------

    def background(self, box_size: int = ..., filter_size: int = ...) -> Any: ...

    def background_level(self, box_size: int = ..., filter_size: int = ...) -> QTable: ...

    def background_map(self, save_to: str | Path, box_size: int = ..., filter_size: int = ...,
                       rms: bool = ...) -> Self: ...

    def extract(self, threshold: float = ..., n_pixels: int = ..., deblend: bool = ..., n_levels: int = ...,
                contrast: float = ..., box_size: int = ..., filter_size: int = ...) -> QTable: ...

    def daofind(self, fwhm: float = ..., threshold: float = ..., sigma: float | None = ..., ratio: float = ...,
                theta: float = ..., sigma_radius: float = ..., sharpness: tuple[float, float] = ...,
                roundness: tuple[float, float] = ..., exclude_border: bool = ...) -> QTable: ...

    def photometry(
        self, xs: Any, ys: npt.ArrayLike | None = ..., apertures: float | Sequence[float] = ..., annulus: float = ...,
        dannulus: float = ..., zmag: float = ..., itime: float | str = ..., epadu: float | str = ...,
        readnoise: float = ..., calgorithm: str = ..., cbox: float = ..., salgorithm: str = ...,
        headers: Sequence[str] | None = ..., fwhm_gauss: bool = ...,
    ) -> QTable: ...

    # ----- astrometry ---------------------------------------------------

    def pixels_to_skys(self, xs: Any, ys: npt.ArrayLike | None = ...) -> QTable: ...

    def skys_to_pixels(self, skys: Any = ..., ra: Any = ..., dec: Any = ...) -> QTable: ...

    def map_to_sky(self, server: str | None = ...) -> QTable: ...

    def solve_field(self, api_key: str | None = ..., timeout: int = ...,
                    force_image_upload: bool = ..., save_to: str | Path | None = ...) -> Self: ...

    # ----- display ------------------------------------------------------

    def show(self, scale: bool = ..., sources: Any = ..., output: str | Path | None = ...) -> Path | None: ...

    def coordinate_picker(self, scale: bool = ...) -> QTable: ...

    # ----- timing -------------------------------------------------------

    def shift_time(self, amount: Any, unit: str | None = ..., key: str = ...,
                   output_key: str = ..., save_to: str | Path | None = ...) -> Self: ...

    def timing(self, target: Any = ..., location: Any = ..., time: str = ...,
               exposure: float | str | None = ..., west_longitude: bool = ...,
               airmass: str = ..., scale: float | None = ...) -> Any: ...

    def set_timing(self, target: Any = ..., location: Any = ..., time: str = ...,
                   exposure: float | str | None = ..., west_longitude: bool = ...,
                   airmass: str = ..., scale: float | None = ...,
                   iraf_keys: bool = ..., values: Any = ..., save_to: str | Path | None = ...) -> Self: ...


METHODS: tuple[str, ...] = tuple(
    name for name, value in vars(ImageOps).items() if callable(value) and not name.startswith("_")
)
"""The shared method names, in declaration order."""


# ----- job control ----------------------------------------------------------


class Progress(Protocol):
    """What a ``FitsArray`` takes as ``progress``, besides ``True`` and ``False``: an object with these three methods.

    They are called in the process, and on the thread, that runs the operation. MYRaf's
    window gives an object that draws the progress in its status bar.
    """

    def start(self, desc: str, sizes: Sequence[int]) -> None:
        """An operation named ``desc`` begins; ``sizes`` has the number of images for each worker, or for all."""

    def advance(self, segment: int) -> None:
        """One more image of the worker number ``segment``, from 0, is finished."""

    def close(self) -> None:
        """The operation is over: it is done, has failed or was cancelled."""


class CancelEvent(Protocol):
    """What a ``FitsArray`` takes as ``cancel``, such as a :class:`threading.Event`."""

    def is_set(self) -> bool:
        """Return whether to stop; it is asked again and again while an operation runs."""


if TYPE_CHECKING:
    def _both_satisfy_the_protocol(image: Fits, images: FitsArray) -> tuple[ImageOps, ImageOps]:
        """Not run: mypy fails here if ``Fits`` or ``FitsArray`` stops matching ``ImageOps``."""
        return image, images
