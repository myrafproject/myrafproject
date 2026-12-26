"""Readers for files that hold many images: videos (one image per frame) and FITS cubes (one per plane).

Video frames are read with OpenCV and turned grey, as ``Fits.from_image``
does. Their headers are generated: ``DATE-OBS`` (and ``EXPTIME`` when the
frame rate is known), plus a ``MYRaf:`` history entry naming the reader.

Video timing: the start is the creation date stored in the file (MP4 and
QuickTime ``mvhd``), else the file's modification time, else JD 0; frame N is
at start + N / frame rate, or at start + N days when the frame rate is unknown.

Cube planes have the cube's header with their own time and place on the third
axis (see ``_planes``), and a history entry naming the plane.
"""

from __future__ import annotations

import logging
import struct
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

from myraflib import _header, _planes, _storage
from myraflib.errors import FileFormatError

logger = logging.getLogger(__name__)

_MP4_EPOCH = datetime(1904, 1, 1, tzinfo=UTC)  # MP4/QuickTime times count seconds from here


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
    for keyword in _storage.STORAGE_KEYWORDS:
        if keyword not in ("NAXIS1", "NAXIS2"):  # the size is needed to find the middle of the cube
            header.remove(keyword, ignore_missing=True)
    return header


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
        planes = _planes.Planes(_cube_header(hdul, item), int(item.header["NAXIS3"]), step, start, hdul)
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
        item = hdul[_cube_hdu(hdul, hdu)]
        return _planes.Planes(_cube_header(hdul, item), int(item.header["NAXIS3"]), hdul=hdul)


def cube_info(path: Path, hdu: int | str | None = None) -> tuple[int, int, int]:
    """Return ``(planes, pixels per plane, bytes per pixel)`` from the cube's header only."""
    with _storage.opened(path, lazy_load_hdus=True) as hdul:
        header = hdul[_cube_hdu(hdul, hdu)].header
        if header.get("NAXIS") != 3:
            raise FileFormatError(f"{path}: HDU {hdu!r} is not a 3-D image (cube)")
        planes = int(header["NAXIS3"])
        pixels = int(header["NAXIS1"]) * int(header["NAXIS2"])
        return planes, pixels, abs(int(header["BITPIX"])) // 8
