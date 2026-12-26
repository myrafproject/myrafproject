"""Readers for files that hold many images: videos and ADV files (one image per frame), FITS cubes (one per plane).

Video frames are read with OpenCV and turned grey, as ``Fits.from_image``
does. Their headers are generated: ``DATE-OBS`` (and ``EXPTIME`` when the
frame rate is known), plus a ``MYRaf:`` history entry naming the reader.

Video timing: the start is the creation date stored in the file (MP4 and
QuickTime ``mvhd``), else the file's modification time, else JD 0; frame N is
at start + N / frame rate, or at start + N days when the frame rate is unknown.

Cube planes have the cube's header with their own time and place on the third
axis (see ``_planes``), and a history entry naming the plane.

ADV files (see ``_adv``) say when each frame was taken and more. What the format defines gets the
usual FITS keywords, and what a camera adds a keyword from its name. In a file that MYRaf wrote
each frame has the header its image had.
"""

from __future__ import annotations

import logging
import re
import struct
import unicodedata
import warnings
from collections.abc import Iterator
from datetime import UTC, datetime
from numbers import Real
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.io import fits
from astropy.time import Time

from myraflib import _adv, _header, _planes, _storage
from myraflib.errors import Advice, FileFormatError
from myraflib.utils import STORAGE_KEYWORDS

logger = logging.getLogger(__name__)

_MP4_EPOCH = datetime(1904, 1, 1, tzinfo=UTC)  # MP4/QuickTime times count seconds from here

# What the ADV format calls things, and the FITS keyword for each.
_ADV_TAGS = {"OBJNAME": "OBJECT", "TELESCOPE": "TELESCOP", "INSTRUMENT": "INSTRUME", "OBSERVER": "OBSERVER",
             "CAMERA-MODEL": "CAMERA", "BINNING-X": "XBINNING", "BINNING-Y": "YBINNING",
             "EFFECTIVE-PIXEL-SIZE-X": "XPIXSZ", "EFFECTIVE-PIXEL-SIZE-Y": "YPIXSZ",
             "LATITUDE": "SITELAT", "LONGITUDE": "SITELONG", "ALTITUDE": "SITEELEV"}
_ADV_NOTES = {"Gain": "GAIN", "Gamma": "GAMMA", "Offset": "OFFSET", "Shutter": "SHUTTER", "SystemTime": "SYSTIME",
              "VideoCameraFrameId": "FRAMEID", "HardwareTimerFrameId": "TIMERID", "TrackedSatellites": "GPSSATS",
              "AlmanacStatus": "GPSALM", "AlmanacOffset": "GPSALMOF", "SatelliteFixStatus": "GPSFIX",
              "FixStatus": "GPSFIX", "Error": "ADVERROR"}
_ADV_FILE = ("FSTF-TYPE", "WIDTH", "HEIGHT", "BITPIX", "BSCALE", "BZERO")  # these describe the file, not the images
_ADV_TIMES = ("DATE-OBS", "EXPTIME")  # what a frame itself says


# ----- video -------------------------------------------------------------------------------


def _boxes(file: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Yield ``(type, content start, content end)`` of the MP4 boxes between ``start`` and ``end``.

    Only the few bytes in front of each box are read: the one with the pictures can be many gigabytes.
    """
    position = start
    while position + 8 <= end:
        file.seek(position)
        size, kind = struct.unpack(">I4s", file.read(8))
        header = 8
        if size == 1:
            if position + 16 > end:
                return
            size = struct.unpack(">Q", file.read(8))[0]
            header = 16
        elif size == 0:
            size = end - position
        if size < header:
            return
        yield kind, position + header, min(position + size, end)
        position += size


def mp4_creation_time(path: Path) -> Time | None:
    """Return the creation date in an MP4 or QuickTime file's ``mvhd`` box, or ``None``.

    Only the top-level ``moov`` box is read; a zero date means "not set". The
    date counts plain clock seconds from 1904 (no leap seconds), as Unix time does.
    """
    try:
        with open(path, "rb") as file:
            seconds = _movie_date(file)
    except OSError:
        return None
    return Time(_MP4_EPOCH.timestamp() + seconds, format="unix", scale="utc") if seconds else None


def _movie_date(file: BinaryIO) -> int:
    """Return the creation date in the ``mvhd`` box of an open MP4 file, in seconds from 1904; 0 without one."""
    for kind, start, end in _boxes(file, 0, file.seek(0, 2)):
        if kind != b"moov":
            continue
        for inner, content, inner_end in _boxes(file, start, end):
            if inner == b"mvhd" and content + 12 <= inner_end:
                file.seek(content)
                data = file.read(12)  # version, flags, date: 8 bytes in version 1, else 4
                return int.from_bytes(data[4:12] if data[0] == 1 else data[4:8], "big")
    return 0


def video_start(path: Path) -> tuple[Time, str]:
    """Return the start time of a video and where it came from (``file date``, ``modification time``, ``JD 0``)."""
    stored = mp4_creation_time(path)
    if stored is not None:
        return stored, "file date"
    try:
        return Time(path.stat().st_mtime, format="unix", scale="utc"), "modification time"
    except OSError:  # pragma: no cover - the file was just opened
        return Time(0.0, format="jd", scale="utc"), "JD 0"


def _open_video(path: Path) -> Any:
    import cv2

    if not path.is_file():
        raise FileNotFoundError(f"{path} does not exist")
    if is_adv(path):
        raise FileFormatError(f"{path} is an ADV file, not a common video",
                              advice=Advice("read it with {}", method="FitsArray.from_adv"))
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise FileFormatError(f"{path} cannot be read as a video")
    return capture


def video_info(path: Path) -> tuple[int, float | None, int, int]:
    """Return ``(frame count, frame rate or None, width, height)`` as the video file states them."""
    import cv2

    capture = _open_video(path)
    try:
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        return (int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), fps if fps > 0 else None,
                int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    finally:
        capture.release()


def video_frames(path: Path) -> Iterator[npt.NDArray[Any]]:
    """Yield the frames of a video, in order, as grey 2-D arrays."""
    import cv2

    capture = _open_video(path)
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                return
            if frame.ndim == 3:
                code = cv2.COLOR_BGRA2GRAY if frame.shape[2] == 4 else cv2.COLOR_BGR2GRAY
                frame = cv2.cvtColor(frame, code)
            yield frame
    finally:
        capture.release()


def frame_time(start: Time, index: int, fps: float | None) -> Time:
    """Return the time of frame ``index``: start + index / fps, or start + index days without a frame rate."""
    step = (1.0 / fps) * u.s if fps else 1.0 * u.day
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # ERFA calls years before 1 AD (a JD 0 start) "dubious"
        return start + index * step


def date_obs(moment: Time) -> str:
    """Return ``moment`` as a FITS ``DATE-OBS`` value (quietly, even for JD 0)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # ERFA calls years before 1 AD "dubious"
        return str(moment.utc.fits)


def video_header(path: Path, index: int, start: Time, fps: float | None, start_time: Any) -> fits.Header:
    """Return the generated header of video frame ``index``."""
    header = fits.Header()
    header["DATE-OBS"] = (date_obs(frame_time(start, index, fps)), "frame time (MYRaf, from the video)")
    if fps:
        header["EXPTIME"] = (1.0 / fps, "[s] one frame at the video frame rate (MYRaf)")
    _header.add_entry(header, _header.make_entry("from_video", {
        "path": str(path.resolve()), "frame": index, "start_time": start_time}))
    return header


def parse_start(start_time: Any) -> Time | None:
    """Return ``start_time`` (a ``Time``, an ISO/FITS string or a JD number) as a ``Time``; ``None`` stays."""
    if start_time is None or isinstance(start_time, Time):
        return start_time
    if isinstance(start_time, Real) and not isinstance(start_time, bool):
        return Time(float(start_time), format="jd", scale="utc")
    try:
        return Time(str(start_time), scale="utc")
    except ValueError as exc:
        raise ValueError(f"start_time={start_time!r} is not a time (give a Time, an ISO date or a JD)") from exc


# ----- cubes -------------------------------------------------------------------------------


class Cube(NamedTuple):
    """One 3-D image of a FITS file: its HDU, and the number and size of its planes (``size``: bytes per pixel)."""

    hdu: int
    name: str
    planes: int
    width: int
    height: int
    size: int


def cubes(path: Path) -> list[Cube]:
    """Return the 3-D images of a FITS file, from its headers only; none is an empty list."""
    with _storage.opened(path, lazy_load_hdus=True) as hdul:
        found = [(index, item.name, item.header) for index, item in enumerate(_storage.hdus(hdul)) if _is_cube(item)]
        return [Cube(index, name, int(header["NAXIS3"]), int(header["NAXIS1"]), int(header["NAXIS2"]),
                     abs(int(header["BITPIX"])) // 8) for index, name, header in found]


def _is_cube(item: Any) -> bool:
    """Return whether an HDU holds a 3-D image."""
    return isinstance(item, (fits.PrimaryHDU, fits.ImageHDU, fits.CompImageHDU)) and item.header.get("NAXIS") == 3


def _cube_hdu(hdul: fits.HDUList, hdu: int | str | None) -> int:
    if hdu is not None:
        return _storage.hdu_index(hdul, hdu)
    for index, item in enumerate(_storage.hdus(hdul)):
        if _is_cube(item):
            return index
    raise FileFormatError(f"{hdul.filename()}: the file has no 3-D image (cube)")


def _cube_header(hdul: fits.HDUList, item: Any) -> fits.Header:
    """Return the header of a cube, with what it takes over from the primary header, without what describes the file."""
    header = item.header.copy()
    header.extend(_storage.inherited(header, hdul[0].header if item is not hdul[0] else None).cards)
    for keyword in STORAGE_KEYWORDS:
        if keyword not in ("NAXIS1", "NAXIS2"):  # the size is needed to find the middle of the cube
            header.remove(keyword, ignore_missing=True)
    return header


def _planes_in(hdul: fits.HDUList, item: Any, step: float | None = None, start: Time | None = None) -> _planes.Planes:
    """Return the planes of the cube ``item`` of an open file; a table of MYRaf belongs to the first HDU."""
    count = int(item.header["NAXIS3"])
    own, note = _planes.read_table(hdul, count) if item is hdul[0] else (None, "")
    planes = _planes.Planes(_cube_header(hdul, item), count, step, start, hdul, own)
    if note:
        planes.notes.insert(0, note)
    return planes


def cube_planes(path: Path, hdu: int | str | None = None, step: float | None = None, start: Time | None = None,
                start_time: Any = None) -> Iterator[tuple[npt.NDArray[Any], fits.Header]]:
    """Yield ``(pixels, header)`` for each plane of a FITS cube, in order (read one at a time where possible).

    ``step`` and ``start`` are the seconds between planes and the start of the first (see
    ``_planes.Planes``); ``start_time`` is the start as the user gave it, for the history.
    """
    if not path.is_file():
        raise FileNotFoundError(f"{path} does not exist")
    with _storage.opened(path, whole=True) as hdul:
        item = hdul[_cube_hdu(hdul, hdu)]
        if item.header.get("NAXIS") != 3:
            raise FileFormatError(f"{path}: HDU {hdu!r} is not a 3-D image (cube)")
        planes = _planes_in(hdul, item, step, start)
        data = _storage.read_pixels(path, item)
    if planes.starts is not None and planes.source:
        logger.info("%s: %s (%s)", path.name, planes, planes.source)
    for note in planes.notes:
        logger.warning("%s: %s", path.name, note)
    given = {key: value for key, value in (("step", step), ("start_time", start_time)) if value is not None}
    for plane in range(data.shape[0]):  # after the end of the reading, so that a damaged file gives no planes at all
        pixels = np.array(data[plane])  # a copy, so that nothing holds the file in the end
        header = planes.header(plane)
        for keyword in ("NAXIS1", "NAXIS2"):
            header.remove(keyword, ignore_missing=True)
        entry = {"path": str(path.resolve()), "plane": plane} | given
        _header.add_entry(header, _header.make_entry("from_cube", entry))
        yield pixels.astype(pixels.dtype.newbyteorder("="), copy=False), header


def planes_of(path: Path, hdu: int | str | None = None) -> _planes.Planes:
    """Return what the header of a cube says about its planes."""
    with _storage.opened(path, lazy_load_hdus=True) as hdul:
        return _planes_in(hdul, hdul[_cube_hdu(hdul, hdu)])


def cube_info(path: Path, hdu: int | str | None = None) -> tuple[int, int, int]:
    """Return ``(planes, pixels per plane, bytes per pixel)`` from the cube's header only."""
    with _storage.opened(path, lazy_load_hdus=True) as hdul:
        header = hdul[_cube_hdu(hdul, hdu)].header
        if header.get("NAXIS") != 3:
            raise FileFormatError(f"{path}: HDU {hdu!r} is not a 3-D image (cube)")
        planes = int(header["NAXIS3"])
        pixels = int(header["NAXIS1"]) * int(header["NAXIS2"])
        return planes, pixels, abs(int(header["BITPIX"])) // 8


# ----- ADV -----------------------------------------------------------------------------------


class AdvInfo(NamedTuple):
    """What an ADV file holds: how many main frames and calibration frames, and of which size."""

    frames: int
    calibration: int
    width: int
    height: int
    size: int  # bytes per pixel
    start: str  # when the first frame starts, as far as it is known


def is_adv(path: Path) -> bool:
    """Return whether the file ``path`` is an ADV file, from its first bytes."""
    with open(path, "rb") as file:
        return file.read(4) == _adv.MAGIC


def adv_info(path: Path) -> AdvInfo:
    """Return what the ADV file ``path`` holds, without reading its pixels."""
    with _adv.AdvFile(path) as file:
        size = 4 if "BSCALE" in file.tags else 1 if file.bits <= 8 else 2
        start = next((str(header["DATE-OBS"]) for header in _AdvTimes(file, 0).headers() if "DATE-OBS" in header), "")
        return AdvInfo(file.count(0), file.count(1), file.width, file.height, size, start)


def adv_frames(path: Path, calibration: bool = False) -> Iterator[tuple[npt.NDArray[Any], fits.Header]]:
    """Yield ``(pixels, header)`` for each frame of an ADV file, in order: the main frames, or those for calibration."""
    stream = int(calibration)
    with _adv.AdvFile(path) as file:
        count = file.count(stream)
        if not count:
            raise FileFormatError(f"{path} has no {'calibration ' if calibration else ''}frames")
        factor, offset = float(file.tags.get("BSCALE", 1)), float(file.tags.get("BZERO", 0))
        written = _adv.cards_in(file.tags)  # in a file of MYRaf
        times = _AdvTimes(file, stream) if written is None else None
        if times is not None:
            times.warn(path.name)
        common = _tag_header(file.tags) if written is None else fits.Header.fromstring("".join(written))
        for index in range(count):
            frame, header = file.frame(index, stream), common.copy()
            if times is None:
                header.extend(fits.Header.fromstring("".join(_adv.cards_in(frame.notes) or [])).cards)
            else:
                times.put(header, frame)
                _put_notes(header, frame.notes)
            entry = {"path": str(path.resolve()), "frame": index} | ({"calibration": True} if calibration else {})
            _header.add_entry(header, _header.make_entry("from_adv", entry))
            pixels = file.pixels(index, stream)
            if (factor, offset) != (1.0, 0.0):
                whole = factor == 1 and offset.is_integer() and abs(offset) < 2 ** 30
                pixels = (pixels.astype(np.int32) + int(offset) if whole
                          else (pixels * factor + offset).astype(np.float32))
            yield pixels, header


class _AdvTimes:
    """When the frames of an ADV file were taken, without the times that cannot be true.

    A recorder writes any time while its GPS has no fix; SharpCap's are far from those of the other
    frames. The exposure of such a frame is wrong too: it gets that of a frame with the same shutter.
    """

    def __init__(self, file: _adv.AdvFile, stream: int) -> None:
        self._frames = [file.frame(index, stream) for index in range(file.count(stream))]
        known = [frame.middle for frame in self._frames if frame.middle]
        self._usual = float(np.median(known)) if known else 0.0
        good = [frame for frame in self._frames if self._is_good(frame)]
        self._exposures = {frame.notes.get("Shutter"): frame.exposure for frame in good if frame.exposure}
        self._wrong, self._missing = len(known) - len(good), len(self._frames) - len(known)
        self._unknown = sum(not frame.exposure for frame in good)

    def warn(self, name: str) -> None:
        """Say which times of the file ``name`` are not known."""
        if self._wrong:
            logger.warning("%s: the times of %d frame(s) are far from the others, as without a GPS fix: these have no "
                           "DATE-OBS", name, self._wrong)
        if self._missing:
            logger.warning("%s: %d frame(s) have no time, and so no DATE-OBS", name, self._missing)
        if self._unknown:
            logger.warning("%s: %d frame(s) do not say how long the exposure was, as over 4.29 s: DATE-OBS is its "
                           "middle", name, self._unknown)

    def headers(self) -> Iterator[fits.Header]:
        """Yield for each frame a header with nothing but its time."""
        for frame in self._frames:
            header = fits.Header()
            self.put(header, frame)
            yield header

    def _is_good(self, frame: _adv.Frame) -> bool:
        return frame.middle > 0 and abs(frame.middle - self._usual) < _adv.DAY

    def put(self, header: fits.Header, frame: _adv.Frame) -> None:
        """Write the start and the length of the exposure of ``frame``."""
        good = self._is_good(frame)
        exposure = frame.exposure if good else self._exposures.get(frame.notes.get("Shutter"), 0)
        if good:
            start = _adv.moment(frame.middle - exposure // 2)
            header["DATE-OBS"] = (_planes.text(start, "utc"),
                                  "start of the exposure" if exposure else "middle of the exposure")
        if exposure:
            header["EXPTIME"] = (exposure / 1e9, "[s]")


def _tag_header(tags: dict[str, str]) -> fits.Header:
    """Return the header that all frames of an ADV file have, from the ``tags`` of the file."""
    header, others = fits.Header(), []
    for tag, value in tags.items():
        if tag in _ADV_FILE or tag.startswith("RECORDER-SOFTWARE") or not value.strip():
            continue
        if tag in _ADV_TAGS:
            _put(header, _ADV_TAGS[tag], value)
        elif tag not in ("RA", "DEC", "COMMENT") and _is_keyword(tag):  # the format allows keywords of FITS as tags
            _put(header, tag, value)
        elif tag not in ("RA", "DEC"):
            others.append(_ascii(value if tag == "COMMENT" else f"{tag} = {value}"))
    if "CAMERA" in header:
        header.setdefault("INSTRUME", header["CAMERA"])
    recorder = " ".join(tags[tag] for tag in ("RECORDER-SOFTWARE", "RECORDER-SOFTWARE-VERSION") if tag in tags)
    if recorder:
        _put(header, "SWCREATE", recorder)
    _put_target(header, tags)
    for line in others:
        header["COMMENT"] = line
    return header


def _put_target(header: fits.Header, tags: dict[str, str]) -> None:
    """Write where the telescope pointed: ``RA`` is in hours in ADV, and in degrees in FITS."""
    ra, dec = tags.get("RA", "").strip(), tags.get("DEC", "").strip()
    if not (ra and dec):
        return
    try:
        header["RA"], header["DEC"] = (float(ra) * 15, "[deg]"), (float(dec), "[deg]")
    except ValueError:  # hours, minutes and seconds
        header["OBJCTRA"], header["OBJCTDEC"] = _ascii(ra), _ascii(dec)


def _put_notes(header: fits.Header, notes: dict[str, Any]) -> None:
    """Write what is noted with a frame, each with a keyword from its name."""
    for name, value in notes.items():
        if isinstance(value, str) and not value.strip():
            continue
        if name == "SystemTime":
            if value > 0:
                _put(header, "SYSTIME", _planes.text(_adv.moment(value), "utc"), "clock of the computer")
            continue
        short = name.split("(")[0].strip()
        wanted = _ADV_NOTES.get(name) or re.sub(r"[^A-Z0-9_-]", "", short.upper())[:8] or "NOTE"
        if isinstance(value, float):
            value = float(str(np.float32(value)))  # 0.02, and not 0.0199999996
        _put(header, wanted, value, "" if name == wanted else name)


def _is_keyword(name: str) -> bool:
    """Return whether an ADV tag can be a keyword of the header as it is."""
    return (re.fullmatch(r"[A-Z0-9_-]{1,8}", name) is not None and name not in (*STORAGE_KEYWORDS, *_ADV_TIMES)
            and not _storage.is_wcs_keyword(name))


def _put(header: fits.Header, wanted: str, value: Any, comment: str = "") -> None:
    """Write a value under the keyword ``wanted``, or with a number after it when the header has that one already."""
    from myraflib.utils import Fixer

    key = next(key for key in (wanted, *(f"{wanted[:8 - len(str(n))]}{n}" for n in range(2, 1000)))
               if key not in header and _is_keyword(key))
    if isinstance(value, str):
        value = _ascii(value)
        number = Fixer.text_value(value)
        value = number if isinstance(number, (int, float)) and np.isfinite(number) else value
    room = 80 - 10 - 3 - max(20, len(str(value)) + 2)
    header[key] = (value, _ascii(comment)[:max(room, 0)].strip())


def _ascii(text: str) -> str:
    """Return ``text`` in the letters that a FITS header has: without accents, and ``?`` for what it has not."""
    plain = "".join(letter for letter in unicodedata.normalize("NFKD", text) if not unicodedata.combining(letter))
    return re.sub(r"[^ -~]", "?", plain).strip()
