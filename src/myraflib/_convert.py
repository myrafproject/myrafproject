"""Writing images as another kind of file: one FITS file with all, a cube, an MP4 or GIF, or ADV.

A cube and an ADV file have one header for all their images. ``Headers`` finds what all images
say alike, which goes there. The rest is kept beside each image, so that ``from_cube`` and
``from_adv`` give every image its own header back: in the table ``PLANES`` of a cube (see
``_planes``), and in the notes of an ADV frame.

Everything is written to a hidden file first, image by image, so that any number of them fits in
memory and a file is there whole or not at all.
"""

from __future__ import annotations

import logging
import math
import re
import struct
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.io import fits
from astropy.time import Time

from myraflib import _adv, _extensions, _planes, _plotting, _storage, _timing, _writing
from myraflib._version import __version__
from myraflib.errors import HeaderKeyError
from myraflib.utils import FITS_ENDINGS, PACKED_ENDINGS, Checker

if TYPE_CHECKING:
    from myraflib.fits import Fits

logger = logging.getLogger(__name__)

KINDS = {"single": ".fits", "multi": ".fits", "cube": ".fits", "mp4": ".mp4", "gif": ".gif", "adv": ".adv"}
"""The kinds of files, with the usual ending of each."""
FITS_KINDS = ("single", "multi", "cube")
MOVIES = ("mp4", "gif")
FPS = 10.0
PASSES = {"cube": 2, "adv": 2}  # how often ``write`` goes through all images; once for the other kinds
_IS_FITS = re.compile(f"({'|'.join(FITS_ENDINGS)})({'|'.join(PACKED_ENDINGS)})?$".replace(".", r"\."), re.IGNORECASE)
_OTHER_ENDINGS = (".mp4", ".gif", ".adv", ".avi", ".mov", ".mkv", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".pdf")

Step = Callable[[], None]  # called for each image: it reports the progress, and raises when the user cancels


def target(path: str | Path, kind: str) -> Path:
    """Return the file to write for ``kind``: a name without an ending gets the usual one, a wrong one is refused."""
    file, usual = Path(path), KINDS[kind]
    if file.is_dir():
        raise ValueError(f"{file} is a folder: give the name of the file to write")
    is_fits = _IS_FITS.search(file.name) is not None
    if kind in FITS_KINDS and is_fits or file.suffix.lower() == usual:
        return file
    if is_fits or file.suffix.lower() in _OTHER_ENDINGS:
        raise ValueError(f"{file.name}: the name of this kind of file ends in {usual}")
    return file.with_name(file.name + usual)


def write(kind: str, file: Path, images: Sequence[Fits], names: Sequence[str], step: Step, overwrite: bool = False,
          dtype: npt.DTypeLike | None = None, limits: tuple[float, float] | None = None, fps: float = FPS) -> None:
    """Write ``images`` to one ``file`` of the ``kind``, any of :data:`KINDS` but ``single``.

    ``names`` are the names of the files with one image each. ``step`` is called for each image, and for
    some kinds twice (:data:`PASSES`).
    """
    Checker.overwrite([file], overwrite)
    if any(image.path is not None and image.path.resolve() == file.resolve() for image in images):
        raise ValueError(f"{file.name} holds one of the images: give another name")
    if kind != "multi":
        for image in images:
            Checker.shape(images[0]._shape(), image._shape(), image.label)
    file.parent.mkdir(parents=True, exist_ok=True)
    with _writing.replacing(file) as new:
        if kind == "multi":
            _write_multi(new, images, names, step, dtype)
        elif kind == "cube":
            _write_cube(new, images, names, step, dtype)
        elif kind == "adv":
            _write_adv(new, images, step)
        else:
            (_write_mp4 if kind == "mp4" else _write_gif)(new, _grey_frames(images, limits, step), fps)
        Checker.overwrite([file], overwrite)  # one that came in the meantime
    logger.debug("saved %s", file)


def pixels_once(image: Fits) -> Any:
    """Return the image, and do not keep it in memory when it was not there."""
    was_loaded = image._is_loaded()
    try:
        return image._loaded()
    finally:
        if not was_loaded:
            image._unload()


def _ascii(text: str) -> str:
    """Return ``text`` as FITS can hold it."""
    return re.sub(r"[^ -~]", "_", text)


def _warn_of_extras(name: str, kind: str, count: int) -> None:
    if count:
        logger.warning("%s: %s holds no masks and uncertainties, so those of %d image(s) are left out; one FITS file "
                       "with all images (save_as='multi') keeps them", name, kind, count)


# ----- one file with all images ----------------------------------------------------------


def _write_multi(new: Path, images: Sequence[Fits], names: Sequence[str], step: Step, dtype: Any) -> None:
    """Write an extension for each image, named as it was in its file, or else after its file."""
    own = [str(image.pure_header().get("EXTNAME", "")).strip() for image in images]
    if not all(own) or len({name.upper() for name in own}) < len(own):
        own = [_ascii(_IS_FITS.sub("", name)) for name in names]
    own = [f"{name}_1" if name.upper() in _storage.OWN_EXTENSIONS else name for name in own]
    seen: set[int] = set()

    def read(number: int) -> Any:
        if number not in seen:  # an image with a mask is read twice
            seen.add(number)
            step()
        return pixels_once(images[number])

    _extensions.write_new(new, [(name, partial(read, number)) for number, name in enumerate(own)], dtype)


# ----- what the headers have in common -----------------------------------------------------


class Headers:
    """The cards of many headers: what all of them say alike, and what is each one's own.

    The cards of a keyword belong together, such as all lines of ``HISTORY``, and so do those of the
    WCS: half of a WCS would be a wrong one. Cards are kept as texts, which take little memory.
    """

    def __init__(self) -> None:
        self._common: dict[str, tuple[str, ...]] = {}
        self._own: list[dict[str, tuple[str, ...]]] = []
        self._earlier: list[tuple[int, str, tuple[str, ...]]] = []  # what was common to the first so many headers

    def add(self, header: fits.Header, whole: fits.Header | None = None) -> None:
        """Take the next header. What ``whole`` says other than ``header`` is its own, even if all say so."""
        cards = _grouped(header)
        if not self._own:
            self._common = dict(cards)
        own = {name: lines for name, lines in cards.items() if self._common.get(name) != lines}
        for name in [name for name, lines in self._common.items() if cards.get(name) != lines]:
            self._earlier.append((len(self._own), name, self._common.pop(name)))
        if whole is not None:
            there = {card.image for card in header.cards}
            for card in whole.cards:
                if card.image not in there:
                    own[f"{card.keyword} of the image"] = (card.image,)
        self._own.append(own)

    def common(self) -> fits.Header:
        """Return the header with what all have."""
        return header_of([line for lines in self._common.values() for line in lines])

    def own(self, index: int) -> list[str]:
        """Return the cards of one header that not all have, each as its text of 80 letters or more."""
        found = {name: lines for count, name, lines in self._earlier if index < count} | self._own[index]
        return [line for lines in found.values() for line in lines]


def header_of(cards: Sequence[str]) -> fits.Header:
    """Return a header from the texts of its cards."""
    return fits.Header.fromstring("".join(cards))


def _grouped(header: fits.Header) -> dict[str, tuple[str, ...]]:
    """Return the cards of a header by keyword; the WCS is one group."""
    groups: dict[str, list[str]] = {}
    for card in header.cards:
        name = card.rawkeyword
        if (_storage.is_wcs_keyword(name) or card.field_specifier) and _storage.last_axis(name) < 3:
            name = "the WCS"
        groups.setdefault(name, []).append(card.image)
    return {name: tuple(lines) for name, lines in groups.items()}


# ----- a cube --------------------------------------------------------------------------


class _Place(NamedTuple):
    """Where an image is on a third axis that it kept from a cube."""

    name: str
    unit: str
    value: float


def _write_cube(new: Path, images: Sequence[Fits], names: Sequence[str], step: Step, dtype: Any) -> None:
    if new.name.lower().endswith(".fz"):
        raise ValueError(f"{new.name}: a cube cannot be written as .fz; use .fits or .fits.gz")
    headers, places, times, tables = Headers(), [], [], 0
    first_date: fits.Card | None = None
    for image in images:
        step()
        whole = image.pure_header()
        for key in _storage.STORAGE_KEYWORDS:
            whole.remove(key, ignore_missing=True)
        if distorted := _storage.lookup_keywords(whole):
            tables += 1
            for key in distorted:
                whole.remove(key, ignore_missing=True, remove_all=True)
        headers.add(_planes.without_cube_cards(whole), whole)
        places.append(_place(whole))
        times.append(_start(whole))
        if len(places) == 1 and "DATE-OBS" in whole:
            first_date = whole.cards["DATE-OBS"]
    chosen = _cube_type(images) if dtype is None else np.dtype(dtype)
    header = headers.common()
    scale = _timing.header_scale(header)
    if first_date is not None and "DATE-OBS" not in header:
        header["DATE-OBS"] = (first_date.value, _planes.FIRST_START)
    if any(re.match(r"LTM\d", key) for key in header):  # IRAF wants the third axis there too
        header["LTM3_3"] = 1.0
    if third := _third_axis(header, places, times, scale):
        if not any(re.match(r"(CD\d_|CDELT|CTYPE)\d$", key) for key in header):  # else IRAF warns that they are missing
            header.update({"CDELT1": (1.0, _planes.PIXELS), "CDELT2": (1.0, _planes.PIXELS)})
        header.update(third)
    height, width = images[0]._shape()
    empty = np.broadcast_to(np.zeros((), chosen), (len(images), height, width))
    hdu = fits.PrimaryHDU(empty, header)
    hdu.header.set("EXTEND", True, after="NAXIS3")
    extras = 0
    with _storage.packed_to(new) as out:
        out.write(hdu.header.tostring().encode("ascii"))
        for image, name in zip(images, names, strict=True):
            step()
            ccd = pixels_once(image)
            extras += ccd.mask is not None or ccd.uncertainty is not None
            out.write(_big_endian(_storage.in_type(np.asarray(ccd.data), chosen, Path(name))))
        out.write(b"\0" * (-empty.size * chosen.itemsize % _storage.BLOCK))
        out.write(_storage.content(_planes.table_of([headers.own(index) for index in range(len(images))],
                                                    [_ascii(name) for name in names])))
    _warn_of_extras(new.name, "a cube", extras)
    if tables:
        logger.warning("%s: a cube holds no tables of distortions, so those of the WCS of %d image(s) are left out",
                       new.name, tables)


def _cube_type(images: Sequence[Fits]) -> np.dtype[Any]:
    """Return the smallest type that holds the pixels of all images."""
    types = []
    for image in images:
        found = _type_of(image)
        if image._is_loaded() or found.kind not in "iu" and found != np.float32:
            found = _storage.smallest_dtype(np.asarray(pixels_once(image).data))
        types.append(np.dtype(np.int16) if found == np.int8 else found.newbyteorder("="))
    return np.result_type(*types)


def _type_of(image: Fits) -> np.dtype[Any]:
    """Return the type of the pixels of an image; of a file only one line is read."""
    return np.asarray((image._loaded() if image._is_loaded() else image._lines(slice(0, 1))).data).dtype


def _big_endian(pixels: npt.NDArray[Any]) -> bytes:
    """Return pixels as FITS stores them: unsigned numbers are moved to the range of the signed ones."""
    size = pixels.dtype.itemsize
    if (pixels.dtype.kind == "u") != (size == 1) and pixels.dtype.kind in "iu":  # bytes are the other way round
        pixels = pixels.view(f"u{size}") ^ np.dtype(f"u{size}").type(1 << (8 * size - 1))
    return pixels.astype(pixels.dtype.newbyteorder(">"), copy=False).tobytes()


def _start(header: fits.Header) -> Time | None:
    with suppress(HeaderKeyError):
        return _timing.header_time(header)
    return None


def _place(header: fits.Header) -> _Place | None:
    """Return where an image is on the third axis it has, if any."""
    name, unit = (str(header.get(key, "")).strip() for key in ("CTYPE3", "CUNIT3"))
    matrix = _storage.axis_matrix(header)
    if not (name or unit) or len(matrix) != 3:
        return None
    value = _storage._number(header, "CRVAL3", 0.0)
    return _Place(name, unit, value + float(matrix[2, 2]) * (1 - _storage._number(header, "CRPIX3", 0.0)))


def _third_axis(header: fits.Header, places: Sequence[_Place | None], times: Sequence[Time | None],
                scale: str) -> dict[str, Any]:
    """Return the cards of the third axis: the wavelengths or the like, else the times, if their steps are equal."""
    count = len(places)
    key = "CD3_3" if any(re.match(r"CD\d_\d$", name) for name in header) else "CDELT3"
    axes: dict[str, Any] = {"WCSAXES": 3} if "WCSAXES" in header else {}
    there = [place for place in places if place is not None]
    if count > 1 and len(there) == count and len({place[:2] for place in there}) == 1:
        values = np.array([place.value for place in there])
        size = _equal_step(values, abs(values[-1] - values[0]) / (count - 1) * 1e-4)
        if size is not None:
            named = {"CTYPE3": there[0].name, "CUNIT3": there[0].unit}
            return axes | {name: text for name, text in named.items() if text} | {
                "CRPIX3": 1.0, "CRVAL3": float(values[0]), key: size}
    known = [time for time in times if time is not None]
    if count > 1 and len(known) == count:
        seconds = np.array([float((time - known[0]).to_value(u.s)) for time in known])
        usual = seconds[-1] / (count - 1)
        size = _equal_step(seconds, min(max(1e-3, 1e-3 * usual), usual / 10))
        if size is not None and size > 0:  # plane 1 is from 0 to one step: in FITS its middle is at pixel 1
            axes |= {"CTYPE3": "TIME", "CUNIT3": "s", "CRPIX3": 0.5, key: size}
            zero = _planes.reference_time(header, scale)  # it may count from another time already
            if zero is None:
                zero, axes["DATEREF"] = known[0], (_planes.text(known[0], scale), _planes.ZERO_TIME)
            offset = _storage._number(header, "TIMEOFFS", 0.0)
            return axes | {"CRVAL3": float((known[0] - zero).to_value(u.s)) - offset}
    return {}


def _equal_step(values: npt.NDArray[np.float64], tolerance: float) -> float | None:
    """Return the step between ``values``, or ``None`` when one of them is not at its place within ``tolerance``."""
    size = float(f"{(values[-1] - values[0]) / (len(values) - 1):.12g}")
    if not size or not math.isfinite(size):
        return None
    away = np.abs(values - values[0] - size * np.arange(len(values)))
    return size if bool(away.max() <= tolerance) else None


# ----- videos --------------------------------------------------------------------------


def _grey_frames(images: Sequence[Fits], limits: tuple[float, float] | None,
                 step: Step) -> Iterator[npt.NDArray[np.uint8]]:
    """Yield the images as 256 grey levels, the first row at the bottom as on the screen.

    Without ``limits`` black and white are those of the first image, so changes in brightness stay visible.
    """
    for image in images:
        step()
        data = np.asarray(pixels_once(image).data, dtype=np.float64)
        if limits is None:
            limits = _plotting.limits(data)
            logger.info("black is %g and white %g, as in the first image", *limits)
        low, high = limits
        grey = np.nan_to_num((data - low) * (255 / (high - low)), nan=0.0, posinf=255.0, neginf=0.0)
        yield np.round(np.clip(grey, 0, 255)).astype(np.uint8)[::-1]


def _write_mp4(new: Path, frames: Iterator[npt.NDArray[np.uint8]], fps: float) -> None:
    """Write an MP4 with MPEG-4 pictures, the only kind OpenCV can write everywhere in a short time."""
    import cv2

    from myraflib import _readers

    video, count = None, 0
    try:
        for grey in frames:
            height, width = grey.shape
            even = np.pad(grey, ((0, height % 2), (0, width % 2)), mode="edge")  # a video has even sizes
            if video is None:
                video = cv2.VideoWriter(str(new), cv2.CAP_FFMPEG, cv2.VideoWriter.fourcc(*"mp4v"), fps,
                                        (even.shape[1], even.shape[0]), False)
                if not video.isOpened():
                    raise ValueError(f"{new.name}: OpenCV cannot write an MP4 of {width} × {height} pixels with "
                                     f"{fps:g} frames per second; bin the images, or write a GIF")
            video.write(np.ascontiguousarray(even))
            count += 1
    finally:
        if video is not None:
            video.release()
    if _readers.video_info(new)[0] != count:
        raise OSError(f"{new.name}: OpenCV did not write all of the {count} frames; the disk may be full")


def _write_gif(new: Path, frames: Iterator[npt.NDArray[np.uint8]], fps: float) -> None:
    """Write a GIF that repeats for ever, frame by frame: Pillow's own ``save`` keeps all of them in memory."""
    from PIL import GifImagePlugin, Image

    hundredths = max(round(100 / fps), 1)
    palette = np.repeat(np.arange(256, dtype=np.uint8), 3).tobytes()
    with open(new, "wb") as out:
        for number, grey in enumerate(frames):
            if number == 0:
                height, width = grey.shape
                if max(height, width) > 65535:
                    raise ValueError(f"{new.name}: a GIF has at most 65535 pixels on a side; bin the images")
                out.write(b"GIF89a" + struct.pack("<HHBBB", width, height, 0xF7, 0, 0) + palette)
                out.write(b"!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00")
            out.write(b"!\xf9\x04\x04" + struct.pack("<H", hundredths) + b"\0\0")
            for piece in GifImagePlugin.getdata(Image.fromarray(grey)):
                out.write(piece)
        out.write(b";")


# ----- ADV -----------------------------------------------------------------------------


class _Range:
    """The values of images, to find out how they fit into the whole numbers of an ADV file."""

    def __init__(self) -> None:
        self.low, self.high = math.inf, -math.inf
        self.whole = True  # no value has decimals
        self.bits = 8
        self.missing = 0  # images with NaN

    def add(self, image: Fits) -> None:
        """Take an image; raw ones of 8 or 16 bits need not be read."""
        kind = _type_of(image)
        if kind == np.uint8:
            return
        self.bits = 16
        if kind == np.uint16:
            self.low, self.high = min(self.low, 0.0), max(self.high, 65535.0)
            return
        data = np.asarray(pixels_once(image).data)
        good = data[np.isfinite(data)] if data.dtype.kind == "f" else data
        self.missing += good.size < data.size
        if good.size:
            low, high = float(good.min()), float(good.max())
            self.low, self.high = min(self.low, low), max(self.high, high)
            self.whole = self.whole and (good.dtype.kind != "f" or bool(np.array_equal(good, np.round(good))))

    def scale(self) -> tuple[float, float]:
        """Return the factor and the offset: a value is the factor times the number stored, plus the offset."""
        if self.high < self.low or self.whole and self.low >= 0 and self.high <= 65535:
            return 1.0, 0.0
        steps = self.high - self.low
        return 1.0 if self.whole and steps <= 65535 else steps / 65535 or 1.0, self.low


def _write_adv(new: Path, images: Sequence[Fits], step: Step) -> None:
    headers, times, values = Headers(), [], _Range()
    for image in images:
        step()
        header = image.pure_header()
        for key in _storage.STORAGE_KEYWORDS:
            header.remove(key, ignore_missing=True)
        headers.add(header)
        times.append(_exposure_of(header))
        values.add(image)
    factor, offset = values.scale()
    scaled = (factor, offset) != (1.0, 0.0)
    if scaled:
        logger.warning("%s: ADV holds whole numbers from 0 to 65535, so the values from %g to %g are stored in steps "
                       "of %g; MYRaf reads the values again, other programs show the numbers stored",
                       new.name, values.low, values.high, factor)
    if values.missing:
        logger.warning("%s: ADV holds no NaN: in %d image(s) these pixels get the lowest value", new.name,
                       values.missing)
    _warn_of_times(new.name, times)
    own = [_adv.texts_of(headers.own(index)) for index in range(len(images))]
    notes = [("Shutter", _adv.REAL)] + [(name, _adv.STRING) for name in _adv.numbered(max(map(len, own)))]
    height, width = images[0]._shape()
    tags = _adv_tags(headers.common(), width, height, values.bits)
    if scaled:
        tags |= {"BSCALE": repr(factor), "BZERO": repr(offset)}
    extras = 0
    with open(new, "wb") as out:
        file = _adv.AdvWriter(out, width, height, values.bits, tags, notes)
        for image, (start, exposure), texts in zip(images, times, own, strict=True):
            step()
            ccd = pixels_once(image)
            extras += ccd.mask is not None or ccd.uncertainty is not None
            data = np.asarray(ccd.data)
            if scaled:
                data = (data.astype(np.float64) - offset) / factor
            if data.dtype.kind == "f":
                data = np.clip(np.nan_to_num(np.round(data), nan=0.0, posinf=65535.0, neginf=0.0), 0, 65535)
            said = dict(zip(_adv.numbered(len(texts)), texts, strict=True))
            file.add(data, start, exposure, ({"Shutter": exposure / 1e6} if exposure else {}) | said)
        file.finish()
    _warn_of_extras(new.name, "ADV", extras)


def _exposure_of(header: fits.Header) -> tuple[int | None, int]:
    """Return the start and the length of an exposure as ADV counts them; ``None`` and 0 when not known."""
    start, seconds = _start(header), header.get("EXPTIME")
    known = isinstance(seconds, (int, float)) and math.isfinite(seconds) and seconds > 0
    return None if start is None else _adv.nanoseconds(start), round(seconds * 1e9) if known else 0


def _warn_of_times(name: str, times: Sequence[tuple[int | None, int]]) -> None:
    unknown = sum(start is None or start + exposure // 2 <= 0 for start, exposure in times)
    if unknown:
        logger.warning("%s: %d image(s) have no DATE-OBS, or one before 2010, which ADV cannot hold: other programs "
                       "show no time for them", name, unknown)
    if longer := sum(exposure > _adv.LONGEST for _, exposure in times):
        logger.warning("%s: ADV holds exposures up to 4.29 s: for %d image(s) other programs show the middle of the "
                       "exposure, but not how long it is", name, longer)


def _adv_tags(common: fits.Header, width: int, height: int, bits: int) -> dict[str, str]:
    """Return the tags of the file: those the format defines, and the header that all images share."""
    tags = {"FSTF-TYPE": "ADV", "ADV-VERSION": "2", "RECORDER-SOFTWARE": "MYRaf",
            "RECORDER-SOFTWARE-VERSION": __version__, "WIDTH": str(width), "HEIGHT": str(height), "BITPIX": str(bits),
            "CAMERA-MODEL": str(common.get("CAMERA", common.get("INSTRUME", "unknown")))}
    for key, tag in (("TELESCOP", "TELESCOPE"), ("INSTRUME", "INSTRUMENT"), ("OBSERVER", "OBSERVER"),
                     ("OBJECT", "OBJNAME"), ("XBINNING", "BINNING-X"), ("YBINNING", "BINNING-Y")):
        if common.get(key, "") != "":
            tags[tag] = str(common[key])
    with suppress(ValueError, TypeError):
        if (place := _timing.location_from_header(common)) is not None:
            tags |= {"LATITUDE": f"{place.lat.deg:.7f}", "LONGITUDE": f"{place.lon.deg:.7f}",
                     "ALTITUDE": f"{place.height.to_value(u.m):.2f}"}
    texts = _adv.texts_of([card.image for card in common.cards]) or [""]  # its name says that MYRaf wrote the file
    return tags | dict(zip(_adv.numbered(len(texts)), texts, strict=True))
