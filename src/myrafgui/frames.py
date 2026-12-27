"""The frames of a viewer: reading them, ahead too, keeping the last ones, and what is at a place of one.

Frames are read when first shown and the next few are read ahead in the background; the last
few stay in memory, fewer when they are large (:class:`FrameCache`).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from astropy import units as u
from astropy.wcs import WCS

from myrafgui.messages import WORDS, error_text
from myraflib import temp
from myraflib.errors import CubeError
from myraflib.fits import Fits
from myraflib.positions import celestial_wcs, ra_dec

KEEP = 12  # frames kept in memory
KEEP_PART = 4  # and at most a fourth of the memory budget (myraflib.temp), so an eighth of the memory that is free


@dataclass
class Frame:
    """One image as shown: its pixels, its WCS (``None`` when it has no RA and Dec) and its OBJECT."""

    path: Path
    data: npt.NDArray[Any]
    wcs: WCS | None
    object: str = ""


def load_frame(path: Path) -> Frame:
    """Read a file's pixels, WCS and OBJECT for display."""
    image = Fits.from_path(path)
    data = np.asarray(image.data())
    header = image.pure_header()
    return Frame(path, data, celestial_wcs(header), str(header.get("OBJECT", "")).strip())


def unreadable(path: Path, exc: Exception) -> str:
    """Return that ``path`` cannot be read, and why: without the path; for a cube, with the form that reads it."""
    reason = error_text(exc).removeprefix(str(path)).lstrip(": ") or type(exc).__name__
    if isinstance(exc, CubeError):  # shorter: the line has room for some 70 letters
        reason = f"a cube: use {WORDS['FitsArray.from_cube']}"
    return reason if reason.startswith("cannot be read") else f"cannot be read ({reason})"


class FrameCache:
    """Frames by path: read on demand, or ahead on a background thread; the last ones are kept.

    These are at most ``keep`` frames, and at most ``size`` bytes with those read ahead (``None``: a part of the
    memory that is free now). But the last two and the next one are always there, whatever their size: a viewer blinks
    between two frames, and plays from one to the next.
    """

    def __init__(self, keep: int = KEEP, size: int | None = None) -> None:
        self.keep = keep
        self.size = temp.budget_bytes() // KEEP_PART if size is None else size
        self._frames: OrderedDict[Path, Frame] = OrderedDict()
        self._pending: dict[Path, Future[Frame]] = {}
        self._lock = threading.Lock()
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="myraf-frames")

    def get(self, path: Path) -> Frame:
        """Return the frame of ``path``, waiting for a read already under way, or reading it now."""
        with self._lock:
            if path in self._frames:
                self._frames.move_to_end(path)
                return self._frames[path]
            future = self._pending.pop(path, None)
        frame = future.result() if future is not None else load_frame(path)
        self._store(frame)
        return frame

    def read_ahead(self, paths: Sequence[Path]) -> None:
        """Start reading ``paths``, the frames that come next, and forget others that were read ahead and never shown.

        Of large images, only the first of them are read.
        """
        with self._lock:
            if self._frames:
                paths = paths[:max(1, self.size // self._latest_size() - 2)]
            for path in [path for path in self._pending if path not in paths]:
                self._pending.pop(path).cancel()  # when its turn has not come yet, it is not read
            for path in paths:
                if path not in self._frames and path not in self._pending:
                    self._pending[path] = self._reader.submit(load_frame, path)
            self._trim()

    def cached(self, path: Path) -> bool:
        """Return whether ``path`` is kept in memory."""
        with self._lock:
            return path in self._frames

    def _store(self, frame: Frame) -> None:
        with self._lock:
            self._frames[frame.path] = frame
            self._frames.move_to_end(frame.path)
            self._trim()

    def _latest_size(self) -> int:
        return next(reversed(self._frames.values())).data.nbytes

    def _trim(self) -> None:
        """Drop the frames that were not shown for longest, until the others are few and small enough."""
        size = sum(frame.data.nbytes for frame in self._frames.values())
        if self._frames:
            size += len(self._pending) * self._latest_size()  # those read ahead: as large as the one shown
        while len(self._frames) > self.keep or (len(self._frames) > 2 and size > self.size):
            _, frame = self._frames.popitem(last=False)
            size -= frame.data.nbytes

    def forget(self, paths: Sequence[Path]) -> None:
        """Drop ``paths``, kept or being read (their files changed)."""
        with self._lock:
            for path in paths:
                self._frames.pop(path, None)
                self._pending.pop(path, None)

    def close(self) -> None:
        """Stop reading ahead and forget every frame."""
        self._reader.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            self._frames.clear()
            self._pending.clear()


def sky_position(wcs: WCS, x: float, y: float) -> tuple[str, str]:
    """Return RA and Dec (ICRS) of the 0-based pixel ``(x, y)`` as ``hh:mm:ss.ss`` and ``±dd:mm:ss.s``.

    Both are empty where the projection has no sky (the corners of an all-sky map).
    """
    sky = ra_dec(wcs, x, y)
    if sky is None:
        return "", ""
    return (sky.ra.to_string(unit=u.hourangle, sep=":", precision=2, pad=True),
            sky.dec.to_string(unit=u.deg, sep=":", precision=1, pad=True, alwayssign=True))


def format_sky(wcs: WCS, x: float, y: float) -> str:
    """Return ``α hh:mm:ss.ss  δ ±dd:mm:ss.s`` for the 0-based pixel ``(x, y)``, or ``""`` where there is no sky."""
    ra, dec = sky_position(wcs, x, y)
    return f"α {ra}  δ {dec}" if ra else ""


def pixel_value(data: npt.NDArray[Any] | None, x: float, y: float) -> float | None:
    """Return the value of the pixel nearest to the 0-based ``(x, y)``, or ``None`` outside the image."""
    if data is None:
        return None
    column, row = int(round(x)), int(round(y))
    height, width = data.shape[-2:]
    return float(data[row, column]) if 0 <= column < width and 0 <= row < height else None
