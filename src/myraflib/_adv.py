"""ADV, the Astronomical Digital Video format: reading and writing its files, version 2.

The format is that of the "FSTS and ADV File Formats, Version 2.1 Specification" of the ADV
Standard Working Group (4 May 2020). A file has a header with the places of its parts, what the
frames look like (``IMAGE``) and what is noted with each (``STATUS``), tags for the whole file,
the frames of two streams (``MAIN`` and ``CALIBRATION``), and an index of the frames.

MYRaf writes frames without compression, as SharpCap and DVTI do, and reads only such ones.
Numbers are little-endian. Times count nanoseconds from 1 Jan 2010, without leap seconds.
"""

from __future__ import annotations

import io
import logging
import struct
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Any, NamedTuple

import numpy as np
import numpy.typing as npt
from astropy.time import Time

from myraflib.errors import FileFormatError

logger = logging.getLogger(__name__)

MAGIC, FRAME = b"FSTF", b"\xff\x22\x01\xee"
STREAMS = ("MAIN", "CALIBRATION")
DAY = 86400 * 10 ** 9  # nanoseconds
_START = 2455197.5  # the JD of 1 Jan 2010
LONGEST = 2 ** 32 - 1  # nanoseconds: the longest exposure that a frame can state, 4.29 s
TEXT = 2 ** 16 - 1  # bytes: the longest text

INT8, INT16, INT32, INT64, REAL, STRING = range(6)  # the types of a note
_NUMBERS = {INT8: "<b", INT16: "<h", INT32: "<i", INT64: "<q", REAL: "<f"}


def nanoseconds(moment: Time) -> int:
    """Return ``moment`` as the format counts time."""
    utc = moment.utc
    return round((float(utc.jd1) - _START) * 86400) * 10 ** 9 + round(float(utc.jd2) * DAY)


def moment(count: int) -> Time:
    """Return the time that the format counts as ``count``."""
    days, rest = divmod(count, DAY)
    return Time(_START + days, rest / DAY, format="jd", scale="utc")


# ----- FITS headers ----------------------------------------------------------------------

CARDS = "FITS-CARDS"  # the name of the tags and the notes in which MYRaf keeps the cards of FITS headers
_CARDS_IN_A_TEXT = 800  # of 80 letters and a line end


def numbered(count: int) -> list[str]:
    """Return the names of ``count`` texts with cards."""
    return [CARDS if number == 1 else f"{CARDS}-{number}" for number in range(1, count + 1)]


def texts_of(cards: Sequence[str]) -> list[str]:
    """Return FITS cards as texts with a card in each line; each text is short enough for an ADV file."""
    lines = [card[at:at + 80].rstrip() for card in cards for at in range(0, len(card), 80)]
    return ["\n".join(lines[at:at + _CARDS_IN_A_TEXT]) for at in range(0, len(lines), _CARDS_IN_A_TEXT)]


def cards_in(texts: Mapping[str, Any]) -> list[str] | None:
    """Return the FITS cards in the tags or the notes of an ADV file; ``None`` if there are none of MYRaf."""
    found = [str(texts[name]) for name in numbered(len(texts)) if name in texts]
    return [line.ljust(80) for text in found for line in text.split("\n") if line] if found else None


# ----- reading -------------------------------------------------------------------------


class Layout(NamedTuple):
    """How the pixels of a frame are stored."""

    bits: int
    tags: dict[str, str]


class Frame(NamedTuple):
    """What is noted with a frame: the middle and the length of its exposure in nanoseconds (0: not known)."""

    middle: int
    exposure: int
    notes: dict[str, Any]


class _Bytes:
    """Reads the numbers and texts of an open file one after the other."""

    def __init__(self, file: IO[bytes]) -> None:
        self.file = file

    def take(self, count: int) -> bytes:
        data = self.file.read(count)
        if len(data) < count:
            raise EOFError
        return data

    def number(self, kind: str) -> Any:
        return struct.unpack(kind, self.take(struct.calcsize(kind)))[0]

    def text(self) -> str:
        return self.take(self.number("<H")).decode("utf-8", "replace")

    def tags(self, count: int) -> dict[str, str]:
        return {self.text(): self.text() for _ in range(count)}


class AdvFile:
    """An ADV file that is open for reading; ``tags`` are those of the file."""

    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError(f"{path} does not exist")
        self.path = path
        self._file = open(path, "rb")
        try:
            self._read_beginning(_Bytes(self._file))
        except (EOFError, struct.error) as exc:
            self.close()
            raise FileFormatError(f"{path}: the file is incomplete: it ends before the first frame") from exc
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> AdvFile:
        return self

    def __exit__(self, *error: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the file."""
        self._file.close()

    def _read_beginning(self, data: _Bytes) -> None:
        if data.file.read(4) != MAGIC:
            raise FileFormatError(f"{self.path} is not an ADV file")
        version = data.number("<B")
        if version != 2:
            raise FileFormatError(f"{self.path}: ADV version {version} (AAV) cannot be read, only version 2; "
                                  "Tangra can export it to FITS")
        data.number("<I")
        index, tags, _ = (data.number("<Q") for _ in range(3))
        self.streams = []
        for _ in range(data.number("<B")):
            self.streams.append(data.text())
            data.take(24)  # the number of frames, the clock and the place of the tags of the stream
        places = {data.text(): data.number("<Q") for _ in range(data.number("<B"))}
        if self.streams[:1] != ["MAIN"] or list(places) != ["IMAGE", "STATUS"]:
            raise FileFormatError(f"{self.path}: not the streams and sections of an ADV file")
        data.file.seek(places["IMAGE"])
        self._read_image_section(data)
        data.file.seek(places["STATUS"])
        data.take(9)  # the version and the accuracy of the times
        self.notes = [(data.text(), data.number("<B")) for _ in range(data.number("<B"))]
        data.file.seek(tags)
        self.tags = data.tags(data.number("<I"))
        first = data.file.tell()
        self.places = self._read_index(data, index) or self._find_frames(first)

    def _read_image_section(self, data: _Bytes) -> None:
        data.number("<B")
        self.width, self.height, self.bits = data.number("<I"), data.number("<I"), data.number("<B")
        self.layouts = {}
        for _ in range(data.number("<B")):
            number, _, bits = data.number("<B"), data.number("<B"), data.number("<B")
            self.layouts[number] = Layout(bits, data.tags(data.number("<B")))
        self.image_tags = data.tags(data.number("<B"))

    def _read_index(self, data: _Bytes, start: int) -> list[list[int]] | None:
        """Return where the frames of each stream are; ``None`` when the file has no index that can be used."""
        size = data.file.seek(0, io.SEEK_END)
        if not 0 < start < size:
            return None
        data.file.seek(start)
        try:
            places = []
            for offset in [data.number("<I") for _ in range(data.number("<B"))]:
                data.file.seek(start + offset)
                count = data.number("<I")
                entries = np.frombuffer(data.take(20 * count), dtype=[("t", "<u8"), ("at", "<u8"), ("size", "<u4")])
                places.append([int(place) for place in entries["at"]])
        except EOFError:
            return None
        return places if any(places) and all(place < size for stream in places for place in stream) else None

    def _find_frames(self, start: int) -> list[list[int]]:
        """Return where the frames are, by the mark each begins with: a recording that was interrupted has no index."""
        found: list[list[int]] = [[] for _ in self.streams]
        size, place = self._file.seek(0, io.SEEK_END), start
        while (at := self._next_mark(place)) is not None:
            data = _Bytes(self._file)
            self._file.seek(at + 4)
            stream = len(found)
            try:
                stream = data.number("<B")
                data.take(16)
                self._file.seek(data.number("<I"), io.SEEK_CUR)
                end = data.number("<I") + self._file.tell()
            except EOFError:
                end = size + 1
            if stream < len(found) and end <= size:
                found[stream].append(at)
                place = end
            else:  # damaged, not written to its end, or the bytes of the mark by chance
                place = at + 4
        if any(found):
            logger.warning("%s has no index, as after an interrupted recording: %d frame(s) were found without it",
                           self.path.name, sum(map(len, found)))
        return found

    def _next_mark(self, place: int) -> int | None:
        """Return where the next frame begins, from ``place`` on; ``None`` after the last one."""
        self._file.seek(place)
        rest = b""
        while piece := self._file.read(2 ** 20):
            if (at := (rest + piece).find(FRAME)) >= 0:
                return place - len(rest) + at
            place += len(piece)
            rest = (rest + piece)[-3:]
        return None

    # ----- the frames ---------------------------------------------------------------

    def count(self, stream: int = 0) -> int:
        """Return the number of frames of a stream: 0 is ``MAIN`` and 1 ``CALIBRATION``."""
        return len(self.places[stream]) if stream < len(self.places) else 0

    def _open_frame(self, stream: int, index: int) -> _Bytes:
        self._file.seek(self.places[stream][index])
        data = _Bytes(self._file)
        if data.take(4) != FRAME:
            raise FileFormatError(f"{self.path}: frame {index} is not where the index says: the file is damaged")
        data.take(17)  # the stream, and the start and the end by the clock of the computer
        return data

    def _damaged(self, index: int) -> FileFormatError:
        return FileFormatError(f"{self.path}: the file is incomplete: it ends in frame {index}")

    def frame(self, index: int, stream: int = 0) -> Frame:
        """Return what is noted with a frame, without reading its pixels."""
        try:
            data = self._open_frame(stream, index)
            data.file.seek(data.number("<I"), io.SEEK_CUR)
            data.number("<I")
            middle, exposure, notes = data.number("<Q"), data.number("<I"), {}
            for _ in range(data.number("<B")):
                name, kind = self.notes[data.number("<B")]
                notes[name] = data.text() if kind == STRING else data.number(_NUMBERS[kind])
        except EOFError as exc:
            raise self._damaged(index) from exc
        except (IndexError, KeyError) as exc:
            raise FileFormatError(f"{self.path}: the notes of frame {index} are damaged") from exc
        return Frame(middle, exposure, notes)

    def pixels(self, index: int, stream: int = 0) -> npt.NDArray[Any]:
        """Return the pixels of a frame, as uint8 or uint16; colours become grey."""
        try:
            data = self._open_frame(stream, index)
            size, number, _ = data.number("<I"), data.number("<B"), data.number("<B")
            stored = data.take(size - 2)
        except EOFError as exc:
            raise self._damaged(index) from exc
        layout = self.layouts.get(number)
        if layout is None:
            raise FileFormatError(f"{self.path}: the file does not say how frame {index} is stored")
        packing = layout.tags.get("SECTION-DATA-COMPRESSION", "UNCOMPRESSED")
        if packing != "UNCOMPRESSED":
            raise FileFormatError(f"{self.path}: its frames are compressed ({packing}), which MYRaf cannot read; "
                                  "Tangra can export the file to FITS")
        if self.image_tags.get("SECTION-DATA-REDUNDANCY-CHECK"):
            stored = stored[:-4]
        try:
            regions = _regions(layout.tags)
        except (KeyError, ValueError) as exc:
            raise FileFormatError(f"{self.path}: the file does not say where the regions of its frames are") from exc
        if regions is None:
            return self._decoded(stored, layout, self.width, self.height, index)
        parts, at = [], 0
        for left, top, width, height in regions:
            length = _length(layout, width, height)
            parts.append((left, top, self._decoded(stored[at:at + length], layout, width, height, index)))
            at += length
        whole = np.zeros((self.height, self.width), parts[0][2].dtype if parts else np.uint8)
        for left, top, part in parts:
            whole[top:top + part.shape[0], left:left + part.shape[1]] = part
        return whole

    def _decoded(self, stored: bytes, layout: Layout, width: int, height: int, index: int) -> npt.NDArray[Any]:
        """Return the pixels of a frame, or of a region of it, from its bytes."""
        kind = layout.tags.get("DATA-LAYOUT", "")
        length = _length(layout, width, height)
        if length == 0 or len(stored) != length:
            raise FileFormatError(f"{self.path}: frame {index} has {len(stored)} bytes, which is not "
                                  f"{width} × {height} pixels as {kind or 'nothing'} ({layout.bits} bits)")
        if kind == "8BIT-COLOR-IMAGE":
            import cv2

            colours = np.frombuffer(stored, np.uint8).reshape(height, width, 3)
            red_first = self.image_tags.get("IMAGE-BAYER-PATTERN", "").upper() == "RGB"
            return np.asarray(cv2.cvtColor(colours, cv2.COLOR_RGB2GRAY if red_first else cv2.COLOR_BGR2GRAY))
        if kind == "12BIT-IMAGE-PACKED":
            first, middle, last = np.frombuffer(stored, np.uint8).reshape(-1, 3).astype(np.uint16).T
            pairs = np.stack([first << 4 | middle >> 4, (middle & 15) << 8 | last], axis=1)
            return pairs.reshape(-1)[:width * height].reshape(height, width)
        if layout.bits == 8:
            return np.frombuffer(stored, np.uint8).reshape(height, width).copy()
        order = ">" if self.image_tags.get("IMAGE-BYTE-ORDER", "").upper() == "BIG-ENDIAN" else "<"
        return np.frombuffer(stored, f"{order}u2").reshape(height, width).astype(np.uint16)


def _length(layout: Layout, width: int, height: int) -> int:
    """Return how many bytes ``width × height`` pixels take; 0 for a layout that is not known."""
    pixels, kind = width * height, layout.tags.get("DATA-LAYOUT", "")
    if kind == "FULL-IMAGE-RAW":
        return pixels if layout.bits == 8 else 2 * pixels
    return {"8BIT-COLOR-IMAGE": 3 * pixels, "12BIT-IMAGE-PACKED": (pixels + 1) // 2 * 3}.get(kind, 0)


def _regions(tags: Mapping[str, str]) -> list[tuple[int, ...]] | None:
    """Return the left, top, width and height of the regions that are stored; ``None`` for whole frames."""
    count = int(tags.get("ROI-COUNT", 0))
    names = ("LEFT", "TOP", "WIDTH", "HEIGHT")
    return [tuple(int(tags[f"ROI-{name}-{n}"]) for name in names) for n in range(count)] if count > 0 else None


# ----- writing -------------------------------------------------------------------------


def _text(text: str) -> bytes:
    data = text.encode("utf-8")
    if len(data) > TEXT:
        data = data[:TEXT].decode("utf-8", "ignore").encode("utf-8")
    return struct.pack("<H", len(data)) + data


def _tags(tags: Mapping[str, str]) -> bytes:
    return b"".join(_text(key) + _text(value) for key, value in tags.items())


class AdvWriter:
    """Writes the frames of an ADV file one after the other; :meth:`finish` adds the index.

    ``notes`` are the names and types of what :meth:`add` can note with a frame, and ``accuracy`` is
    that of the times, in nanoseconds.
    """

    def __init__(self, file: IO[bytes], width: int, height: int, bits: int, tags: Mapping[str, str],
                 notes: Sequence[tuple[str, int]] = (), accuracy: int = 10 ** 6) -> None:
        self._file = file
        self._dtype = np.dtype(np.uint8 if bits == 8 else "<u2")
        self._shape = (height, width)
        self._notes = {name: (number, kind) for number, (name, kind) in enumerate(notes)}
        self._index: list[tuple[int, int, int]] = []  # of each frame: its start, its place and its size
        streams = [_text(name) + struct.pack("<IQIQ", 0, 10 ** 9, accuracy, 0) for name in STREAMS]
        image = struct.pack("<BIIBBBBBB", 2, width, height, bits, 1, 1, 2, bits, 2) + _tags(
            {"DATA-LAYOUT": "FULL-IMAGE-RAW", "SECTION-DATA-COMPRESSION": "UNCOMPRESSED"})
        image += struct.pack("<B", 3) + _tags({"IMAGE-BYTE-ORDER": "LITTLE-ENDIAN", "IMAGE-BAYER-PATTERN": "MONOCHROME",
                                               "IMAGE-MAX-PIXEL-VALUE": str(2 ** bits - 1)})
        status = struct.pack("<BQB", 2, accuracy, len(notes)) + b"".join(
            _text(name) + struct.pack("<B", kind) for name, kind in notes)
        sections = _text("IMAGE"), _text("STATUS")
        streams_at = 34
        after = streams_at + sum(map(len, streams)) + 1 + sum(len(name) + 8 for name in sections)
        places = after, after + len(image)
        self._tags_at = after + len(image) + len(status)
        self._count_at = streams_at + len(_text(STREAMS[0]))
        file.write(MAGIC + struct.pack("<BIQQQB", 2, 0, 0, self._tags_at, 0, len(streams)) + b"".join(streams))
        file.write(struct.pack("<B", len(sections)))
        for name, place in zip(sections, places, strict=True):
            file.write(name + struct.pack("<Q", place))
        file.write(image + status + struct.pack("<I", len(tags)) + _tags(tags))

    def add(self, pixels: npt.NDArray[Any], start: int | None, exposure: int, notes: Mapping[str, Any]) -> None:
        """Write a frame: ``start`` and ``exposure`` in nanoseconds; ``None`` and 0 when they are not known.

        A time before 2010 and an exposure over 4.29 s cannot be stated in the format: they are left out.
        """
        if pixels.shape != self._shape:
            raise ValueError(f"a frame of {pixels.shape} does not fit a file of {self._shape}")
        begin, end = (0, 0) if start is None else (start, start + exposure)
        middle = begin + exposure // 2
        status = struct.pack("<QIB", middle if start is not None and middle > 0 else 0,
                             exposure if exposure <= LONGEST else 0, len(notes))
        for name, value in notes.items():
            number, kind = self._notes[name]
            status += struct.pack("<B", number) + (
                _text(str(value)) if kind == STRING else struct.pack(_NUMBERS[kind], value))
        data = pixels.astype(self._dtype, copy=False).tobytes()
        place = self._file.tell()
        self._file.write(FRAME + struct.pack("<BqqIBB", 0, begin, end, len(data) + 2, 1, 0) + data
                         + struct.pack("<I", len(status)) + status)
        self._index.append((begin, place, self._file.tell() - place - 4))

    def finish(self) -> None:
        """Write the index and an empty table for the notes of other programs, and say in the header where they are."""
        place, first = self._file.tell(), self._index[0][0] if self._index else 0
        entries = b"".join(struct.pack("<QQI", max(start - first, 0), at, size) for start, at, size in self._index)
        self._file.write(struct.pack("<BIII", 2, 9, 13 + len(entries), len(self._index)) + entries
                         + struct.pack("<I", 0))
        user = self._file.tell()
        self._file.write(struct.pack("<I", 0))
        for at, value in ((9, struct.pack("<QQQ", place, self._tags_at, user)),
                          (self._count_at, struct.pack("<I", len(self._index)))):
            self._file.seek(at)
            self._file.write(value)
        self._file.seek(0, io.SEEK_END)
