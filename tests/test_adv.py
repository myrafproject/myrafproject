"""ADV files (issue #180): reading what the format allows, and what MYRaf writes.

The files are put together here byte by byte, from the specification 2.1 of the format, so that a mistake
in ``_adv`` cannot hide in both the writer and the reader.
"""

import logging
import struct
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits
from astropy.time import Time

from myraflib import _adv
from myraflib.errors import FileFormatError, ShapeMismatchError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray

START = 533_338_200_500_000_000  # 2026-11-25T21:30:00.5 in nanoseconds from 1 Jan 2010
EXPOSURE = 40_000_000
RAW, BYTES, PACKED, COLOUR, REGIONS, SQUEEZED = 1, 2, 3, 4, 5, 6
LAYOUTS = {
    RAW: (16, {"DATA-LAYOUT": "FULL-IMAGE-RAW", "SECTION-DATA-COMPRESSION": "UNCOMPRESSED"}),
    BYTES: (8, {"DATA-LAYOUT": "FULL-IMAGE-RAW", "SECTION-DATA-COMPRESSION": "UNCOMPRESSED"}),
    PACKED: (12, {"DATA-LAYOUT": "12BIT-IMAGE-PACKED", "SECTION-DATA-COMPRESSION": "UNCOMPRESSED"}),
    COLOUR: (8, {"DATA-LAYOUT": "8BIT-COLOR-IMAGE", "SECTION-DATA-COMPRESSION": "UNCOMPRESSED"}),
    REGIONS: (16, {"DATA-LAYOUT": "FULL-IMAGE-RAW", "SECTION-DATA-COMPRESSION": "UNCOMPRESSED", "ROI-COUNT": "2",
                   "ROI-LEFT-0": "1", "ROI-TOP-0": "0", "ROI-WIDTH-0": "2", "ROI-HEIGHT-0": "1",
                   "ROI-LEFT-1": "0", "ROI-TOP-1": "2", "ROI-WIDTH-1": "3", "ROI-HEIGHT-1": "2"}),
    SQUEEZED: (16, {"DATA-LAYOUT": "FULL-IMAGE-RAW", "SECTION-DATA-COMPRESSION": "QUICKLZ"}),
}
NOTES = (("SystemTime", 3), ("Gain", 4), ("Shutter", 4), ("VideoCameraFrameId", 2), ("SatelliteFixStatus", 0),
         ("GPS_Seq# (Sequence Number)", 1), ("Error", 5))
TAGS = {"FSTF-TYPE": "ADV", "ADV-VERSION": "2", "BITPIX": "16", "WIDTH": "6", "HEIGHT": "4", "RECORDER-SOFTWARE": "Rec",
        "RECORDER-SOFTWARE-VERSION": "1.2", "CAMERA-MODEL": "QHY174M", "TELESCOPE": "Türkeli 60 cm", "OBJNAME": "(319)",
        "LATITUDE": "36.8245", "LONGITUDE": "-30.3355", "ALTITUDE": "2500.5", "BINNING-X": "2", "BINNING-Y": "1",
        "RA": "5.5", "DEC": "-2.25", "FILTER": "V", "COMMENT": "first light", "CAMERA-DRIVER-NAME": "UVC", "AUTHOR": ""}
PIXELS = np.arange(24, dtype=np.uint16).reshape(4, 6) * 100

Frame = tuple[bytes, int, int, dict[str, Any]]  # the pixels, the middle, the exposure and the notes


def _text(text: str) -> bytes:
    return struct.pack("<H", len(text.encode())) + text.encode()


def _tags(tags: dict[str, str]) -> bytes:
    return b"".join(_text(key) + _text(value) for key, value in tags.items())


def _frame(layout: int, frame: Frame, stream: int) -> bytes:
    pixels, middle, exposure, notes = frame
    kinds = {name: (number, kind) for number, (name, kind) in enumerate(NOTES)}
    status = struct.pack("<QIB", middle, exposure, len(notes))
    for name, value in notes.items():
        number, kind = kinds[name]
        status += bytes([number]) + (_text(value) if kind == 5 else struct.pack("<" + "bhiqf"[kind], value))
    return (b"\xff\x22\x01\xee" + struct.pack("<Bqq", stream, 5, 6) + struct.pack("<IBB", len(pixels) + 2, layout, 0)
            + pixels + struct.pack("<I", len(status)) + status)


def _write(path: Path, layout: int, frames: Sequence[Frame], calibration: Sequence[Frame] = (), index: bool = True,
           image_tags: dict[str, str] | None = None, tags: dict[str, str] | None = None, version: int = 2) -> Path:
    """Write an ADV file of 6 × 4 pixels."""
    tags = TAGS if tags is None else tags
    streams = [_text(name) + struct.pack("<IQIQ", len(some), 1000, 1, 0)
               for name, some in (("MAIN", frames), ("CALIBRATION", calibration))]
    image = struct.pack("<BIIBB", 2, 6, 4, 16, len(LAYOUTS))
    for number, (bits, said) in LAYOUTS.items():
        image += struct.pack("<BBBB", number, 2, bits, len(said)) + _tags(said)
    image += bytes([len(image_tags or {})]) + _tags(image_tags or {})
    status = struct.pack("<BQB", 2, 1000, len(NOTES)) + b"".join(_text(name) + bytes([kind]) for name, kind in NOTES)
    middle = b"".join(streams) + b"\x02"
    first = 0x22 + len(middle) + 7 + 8 + 8 + 8
    middle += _text("IMAGE") + struct.pack("<Q", first) + _text("STATUS") + struct.pack("<Q", first + len(image))
    start = first + len(image) + len(status)
    body = struct.pack("<I", len(tags)) + _tags(tags)
    places: list[list[bytes]] = [[], []]
    for stream, some in enumerate((frames, calibration)):
        for number, frame in enumerate(some):
            data = _frame(layout, frame, stream)
            places[stream].append(struct.pack("<QQI", number, start + len(body), len(data) - 4))
            body += data
    table = b""
    if index:
        blocks = [struct.pack("<I", len(some)) + b"".join(some) for some in places]
        table = struct.pack("<BII", 2, 9, 9 + len(blocks[0])) + b"".join(blocks)
    where = start + len(body) if index else 0
    head = b"FSTF" + struct.pack("<BIQQQB", version, 0, where, start, where + len(table) if index else 0, 2)
    path.write_bytes(head + middle + image + status + body + table + (struct.pack("<I", 0) if index else b""))
    return path


def _raw(number: int = 0, pixels: bytes | None = None, **notes: Any) -> Frame:
    return pixels or (PIXELS + number).astype("<u2").tobytes(), START + number * 10 ** 8, EXPOSURE, notes


# ----- pixels ----------------------------------------------------------------------------------------


def test_raw_pixels_of_16_and_8_bits(tmp_path: Path) -> None:
    images = FitsArray.from_adv(_write(tmp_path / "a.adv", RAW, [_raw(0), _raw(1), _raw(2)]))
    assert [image.data().dtype for image in images] == [np.uint16] * 3
    for number, image in enumerate(images):
        np.testing.assert_array_equal(image.data(), PIXELS + number)  # the first row of the file is row 0
    assert [name.file for name in images._names] == ["a_00000.fits", "a_00001.fits", "a_00002.fits"]
    small = (PIXELS // 10).astype(np.uint8)
    image = FitsArray.from_adv(_write(tmp_path / "b.adv", BYTES, [_raw(pixels=small.tobytes())]))[0]
    assert image.data().dtype == np.uint8
    np.testing.assert_array_equal(image.data(), small)


def test_big_endian_pixels(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.adv", RAW, [_raw(pixels=PIXELS.astype(">u2").tobytes())],
                  image_tags={"IMAGE-BYTE-ORDER": "BIG-ENDIAN"})
    np.testing.assert_array_equal(FitsArray.from_adv(path)[0].data(), PIXELS)


def test_packed_pixels(tmp_path: Path) -> None:
    """The specification has the pair 0x123, 0xABC as the bytes 12 3A BC."""
    values = np.zeros((4, 6), np.uint16)
    values[0, :2], values[3, 5] = (0x123, 0xABC), 0xFED
    packed = bytes([0x12, 0x3A, 0xBC]) + bytes(30) + bytes([0x00, 0x0F, 0xED])
    np.testing.assert_array_equal(
        FitsArray.from_adv(_write(tmp_path / "a.adv", PACKED, [_raw(pixels=packed)]))[0].data(), values)


@pytest.mark.parametrize(("order", "grey"), [("BGR", 29), ("RGB", 76)])
def test_colours_become_grey(tmp_path: Path, order: str, grey: int) -> None:
    """The first of the three bytes is blue, unless the file says red: 255 of blue is a grey of 29, of red 76."""
    pixels = np.zeros((4, 6, 3), np.uint8)
    pixels[1, 2, 0] = 255
    image = FitsArray.from_adv(_write(tmp_path / "a.adv", COLOUR, [_raw(pixels=pixels.tobytes())],
                                      image_tags={"IMAGE-BAYER-PATTERN": order}))[0].data()
    assert image[1, 2] == grey and image.sum() == grey


def test_regions(tmp_path: Path) -> None:
    pixels = np.array([7, 8, 1, 2, 3, 4, 5, 6], "<u2").tobytes()
    image = FitsArray.from_adv(_write(tmp_path / "a.adv", REGIONS, [_raw(pixels=pixels)]))[0].data()
    np.testing.assert_array_equal(image, [[0, 7, 8, 0, 0, 0], [0] * 6, [1, 2, 3, 0, 0, 0], [4, 5, 6, 0, 0, 0]])


def test_checksum_after_the_pixels(tmp_path: Path) -> None:
    pixels = PIXELS.astype("<u2").tobytes()
    path = _write(tmp_path / "a.adv", RAW, [_raw(pixels=pixels + struct.pack("<I", zlib.crc32(pixels)))],
                  image_tags={"SECTION-DATA-REDUNDANCY-CHECK": "CRC32"})
    np.testing.assert_array_equal(FitsArray.from_adv(path)[0].data(), PIXELS)


def test_calibration_frames(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.adv", RAW, [_raw(0)], [_raw(50), _raw(51)])
    assert len(FitsArray.from_adv(path)) == 1
    images = FitsArray.from_adv(path, calibration=True)
    assert [int(image.data()[0, 0]) for image in images] == [50, 51]
    sizes: list[int] = []

    class Bar:
        def start(self, desc: str, segments: Sequence[int]) -> None:
            sizes.extend(segments)

        def advance(self, segment: int) -> None: ...

        def close(self) -> None: ...

    FitsArray.from_adv(path, calibration=True, progress=Bar())
    assert sizes == [2]
    lines = [str(line).removeprefix("MYRaf: ") for line in images[0].pure_header()["HISTORY"]]
    assert "calibration=True" in "".join(lines)
    with pytest.raises(FileFormatError, match="no calibration frames"):
        FitsArray.from_adv(_write(tmp_path / "b.adv", RAW, [_raw(0)]), calibration=True)


# ----- the header --------------------------------------------------------------------------------------


def test_header(tmp_path: Path) -> None:
    clock = START - 3 * 10 ** 9
    frame = _raw(SystemTime=clock, Gain=0.1, Shutter=0.04, VideoCameraFrameId=77, SatelliteFixStatus=2,
                 Error="", **{"GPS_Seq# (Sequence Number)": 12})
    header = FitsArray.from_adv(_write(tmp_path / "a.adv", RAW, [frame]))[0].pure_header()
    begin = Time("2010-01-01T00:00:00", scale="utc").mjd + (START - EXPOSURE // 2) / 86400e9
    assert Time(header["DATE-OBS"]).mjd == pytest.approx(begin, abs=1e-10)
    assert header["DATE-OBS"] == "2026-11-25T21:30:00.480" and header["EXPTIME"] == 0.04
    expected = {"OBJECT": "(319)", "TELESCOP": "Turkeli 60 cm", "CAMERA": "QHY174M", "INSTRUME": "QHY174M",
                "SITELAT": 36.8245, "SITELONG": -30.3355, "SITEELEV": 2500.5, "XBINNING": 2, "YBINNING": 1, "RA": 82.5,
                "DEC": -2.25, "FILTER": "V", "SWCREATE": "Rec 1.2", "GAIN": 0.1, "SHUTTER": 0.04, "FRAMEID": 77,
                "GPSFIX": 2, "GPS_SEQ": 12, "SYSTIME": "2026-11-25T21:29:57.500"}
    assert {key: header.get(key) for key in expected} == expected
    assert header.comments["GPS_SEQ"] == "GPS_Seq# (Sequence Number)"
    assert "first light" in header["COMMENT"] and "CAMERA-DRIVER-NAME = UVC" in header["COMMENT"]
    assert not {"AUTHOR", "ADVERROR", "WIDTH", "HEIGHT"} & set(header)


def test_target_in_hours_and_degrees(tmp_path: Path) -> None:
    header = FitsArray.from_adv(_write(tmp_path / "a.adv", RAW, [_raw()], tags={
        "RA": "05 41 00", "DEC": "-02 27 00"}))[0].pure_header()
    assert (header["OBJCTRA"], header["OBJCTDEC"]) == ("05 41 00", "-02 27 00") and "RA" not in header


def test_tags_that_would_break_the_header(tmp_path: Path) -> None:
    """A tag cannot say how the pixels are stored, where the image is on the sky or when it was taken."""
    tags = {"NAXIS1": "7", "CRVAL1": "3", "DATE-OBS": "1999-01-01", "EXPTIME": "9", "SIMPLE": "F"}
    header = FitsArray.from_adv(_write(tmp_path / "a.adv", RAW, [_raw()], tags=tags))[0].pure_header()
    assert header["DATE-OBS"].startswith("2026") and header["EXPTIME"] == 0.04 and "CRVAL1" not in header
    assert "NAXIS1 = 7" in header["COMMENT"]


def test_a_time_without_a_gps_fix_is_left_out(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """SharpCap writes a time centuries away and any exposure; the exposure is known from the same shutter."""
    pixels, _, _, _ = _raw()
    wrong = pixels, 10389075496058355712, 2440298496, {"Shutter": 0.04}
    other = pixels, 10389075496058355712, 2440298496, {"Shutter": 0.08}
    good = [_raw(number, Shutter=0.04) for number in range(4)]
    path = _write(tmp_path / "a.adv", RAW, [good[0], wrong, other, *good[1:]])
    headers = FitsArray.from_adv(path).pure_header()
    assert ["DATE-OBS" in header for header in headers] == [True, False, False, True, True, True]
    assert [header.get("EXPTIME") for header in headers] == [0.04, 0.04, None, 0.04, 0.04, 0.04]
    assert "the times of 2 frame(s) are far from the others" in caplog.text


def test_unknown_times_and_exposures(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    pixels, _, _, _ = _raw()
    headers = FitsArray.from_adv(_write(tmp_path / "a.adv", RAW, [
        (pixels, 0, EXPOSURE, {}), (pixels, START, 0, {}), (pixels, START, 0, {})])).pure_header()
    assert ["DATE-OBS" in header for header in headers] == [False, True, True]
    assert headers[1]["DATE-OBS"] == "2026-11-25T21:30:00.500" and "EXPTIME" not in headers[1]
    assert headers[1].comments["DATE-OBS"] == "middle of the exposure"
    assert "1 frame(s) have no time" in caplog.text and "2 frame(s) do not say how long" in caplog.text


# ----- files that are not whole, or not to be read --------------------------------------------------------


def test_a_file_without_an_index(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The frames are found by the mark each begins with, also if its bytes are among the pixels."""
    tricky = PIXELS.astype("<u2").tobytes()[:-8] + b"\xff\x22\x01\xee\x00\x00\x00\x00"
    frames = [_raw(0), _raw(1, pixels=tricky), _raw(2)]
    path = _write(tmp_path / "a.adv", RAW, frames, [_raw(9)], index=False)
    images = FitsArray.from_adv(path)
    assert [image.data().tobytes() for image in images] == [frame[0] for frame in frames]
    assert len(FitsArray.from_adv(path, calibration=True)) == 1
    assert "no index" in caplog.text
    path.write_bytes(path.read_bytes()[:-150])  # the last frame is cut off, and part of the one before
    assert len(FitsArray.from_adv(path)) == 2


@pytest.mark.parametrize(("place", "damage"), [(4, b"\x09"), (21, b"\xf0\xff\xff\xff")])
def test_a_damaged_frame_does_not_hide_the_next(tmp_path: Path, place: int, damage: bytes) -> None:
    """Without an index: a stream that is not there, or a length beyond the end of the file."""
    size = 2 ** 20 + 2 - 44  # the next mark lies on both sides of the end of a piece that is read at once
    path = _write(tmp_path / "a.adv", RAW, [_raw(pixels=bytes(size)), _raw(1), _raw(2)], index=False)
    data = bytearray(path.read_bytes())
    at = data.index(b"\xff\x22\x01\xee")
    assert data.index(b"\xff\x22\x01\xee", at + 4) == at + 4 + 2 ** 20 - 2
    data[at + place:at + place + len(damage)] = damage
    path.write_bytes(data)
    assert [int(image.data()[0, 0]) for image in FitsArray.from_adv(path)] == [1, 2]


@pytest.mark.parametrize("size", [3, 40, 700])
def test_a_file_cut_off_in_its_beginning(tmp_path: Path, size: int) -> None:
    path = _write(tmp_path / "a.adv", RAW, [_raw()])
    path.write_bytes(path.read_bytes()[:size])
    with pytest.raises(FileFormatError, match="incomplete|not an ADV file"):
        FitsArray.from_adv(path)


def test_refused_files(tmp_path: Path) -> None:
    with pytest.raises(FileFormatError, match=r"compressed \(QUICKLZ\).*Tangra"):
        FitsArray.from_adv(_write(tmp_path / "a.adv", SQUEEZED, [_raw()]))
    with pytest.raises(FileFormatError, match=r"version 1 \(AAV\)"):
        FitsArray.from_adv(_write(tmp_path / "b.adv", RAW, [_raw()], version=1))
    with pytest.raises(FileFormatError, match="has 10 bytes"):
        FitsArray.from_adv(_write(tmp_path / "c.adv", RAW, [_raw(pixels=bytes(10))]))
    with pytest.raises(FileFormatError, match="no frames"):
        FitsArray.from_adv(_write(tmp_path / "d.adv", RAW, []))
    LAYOUTS[7] = (16, {**LAYOUTS[REGIONS][1], "ROI-LEFT-1": "left"})
    try:
        with pytest.raises(FileFormatError, match="where the regions of its frames are"):
            FitsArray.from_adv(_write(tmp_path / "f.adv", 7, [_raw()]))
    finally:
        del LAYOUTS[7]
    (tmp_path / "e.adv").write_bytes(b"SIMPLE  =                    T")
    with pytest.raises(FileFormatError, match="not an ADV file"):
        FitsArray.from_adv(tmp_path / "e.adv")
    with pytest.raises(FileNotFoundError):
        FitsArray.from_adv(tmp_path / "none.adv")
    with pytest.raises(FileFormatError, match="read it with FitsArray.from_adv"):
        FitsArray.from_video(_write(tmp_path / "f.adv", RAW, [_raw()]))


# ----- writing -----------------------------------------------------------------------------------------


def _image(number: int, pixels: Any, **cards: Any) -> Fits:
    header = fits.Header({"DATE-OBS": f"2026-12-09T21:30:0{number}.123456", "EXPTIME": 0.75, "OBJECT": "M 1",
                          "SITELAT": 36.8, "SITELONG": 30.3, "SITEELEV": 2500.0, "NUMBER": number} | cards)
    header["HISTORY"] = f"made as number {number}"
    return Fits.from_data_header(np.asarray(pixels), header)


def _own(header: fits.Header) -> list[str]:
    """Return the cards of a header but for the entry that ``from_adv`` adds."""
    return sorted(card.image for card in header.cards if "MYRaf" not in card.image)


def test_what_is_written_follows_the_format(tmp_path: Path) -> None:
    """Every part of the file, read here without ``_adv``."""
    data = [(PIXELS + number).astype(np.uint16) for number in range(2)]
    path = FitsArray([_image(n, pixels) for n, pixels in enumerate(data)]).save(tmp_path / "a", save_as="adv")
    raw = path.read_bytes()
    assert path.name == "a.adv" and raw[:5] == b"FSTF\x02"
    index, tags, user = struct.unpack_from("<QQQ", raw, 9)
    assert raw[33] == 2 and raw[34:40] == b"\x04\x00MAIN" and struct.unpack_from("<IQ", raw, 40) == (2, 10 ** 9)
    assert struct.unpack_from("<BII", raw, index) == (2, 9, 13 + 2 * 20)
    assert struct.unpack_from("<I", raw, index + 9) == (2,) and struct.unpack_from("<I", raw, index + 53) == (0,)
    ticks, place, size = struct.unpack_from("<QQI", raw, index + 13 + 20)
    assert ticks == 10 ** 9 and raw[place:place + 5] == b"\xff\x22\x01\xee\x00"
    assert place + 4 + size == index and struct.unpack_from("<I", raw, user) == (0,) and len(raw) == user + 4
    begin, end, length, layout = struct.unpack_from("<qqIB", raw, place + 5)
    assert end - begin == 750_000_000 and length == 2 + 48 and layout == 1
    assert raw[place + 27:place + 27 + 48] == data[1].astype("<u2").tobytes()
    middle, exposure = struct.unpack_from("<QI", raw, place + 27 + 48 + 4)
    assert (middle, exposure) == (begin + 375_000_000, 750_000_000)
    since = (Time("2026-12-09T21:30:01.123456").mjd - Time("2010-01-01").mjd) * 86400e9
    assert begin == pytest.approx(since, abs=2000)  # nanoseconds
    assert struct.unpack_from("<I", raw, tags)[0] > 10 and b"LATITUDE\x0a\x0036.8000000" in raw


def test_images_come_back_with_their_headers(tmp_path: Path) -> None:
    images = FitsArray([_image(n, (PIXELS + n).astype(np.uint16), **({"ONLY": 5} if n == 1 else {})) for n in range(3)])
    back = FitsArray.from_adv(images.save(tmp_path / "a.adv", save_as="adv"))
    for old, new in zip(images, back, strict=True):
        assert new.data().dtype == np.uint16
        np.testing.assert_array_equal(new.data(), old.data())
        assert _own(new.pure_header()) == _own(old.pure_header())


def test_long_headers(tmp_path: Path) -> None:
    """A text of the format has 65535 bytes, so many cards are in several."""
    images = FitsArray([_image(n, PIXELS) for n in range(2)])
    for number, image in enumerate(images):
        for line in range(900):
            image._loaded().meta["HISTORY"] = f"{number}: {line} " + "x" * 60
    back = FitsArray.from_adv(images.save(tmp_path / "a", save_as="adv"))
    assert [_own(image.pure_header()) for image in back] == [_own(image.pure_header()) for image in images]
    assert len(back[1].pure_header()["HISTORY"]) > 901


@pytest.mark.parametrize(("low", "high", "kind"), [(0, 65535, np.uint16), (-300, 5000, np.int32)])
def test_whole_numbers_are_exact(tmp_path: Path, low: int, high: int, kind: Any) -> None:
    pixels = [np.random.default_rng(seed).integers(low, high, (4, 6), endpoint=True) for seed in range(3)]
    pixels[0][0, 0], pixels[2][1, 1] = low, high
    path = FitsArray([_image(n, p) for n, p in enumerate(pixels)]).save(tmp_path / "a", save_as="adv")
    back = FitsArray.from_adv(path)
    for image, wanted in zip(back, pixels, strict=True):
        assert image.data().dtype == kind
        np.testing.assert_array_equal(image.data(), wanted)


def test_other_values_are_scaled_alike(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    pixels = [np.linspace(-1, 1, 24).reshape(4, 6), np.linspace(0, 99, 24).reshape(4, 6)]
    pixels[1][2, 2] = np.nan
    path = FitsArray([_image(n, p) for n, p in enumerate(pixels)]).save(tmp_path / "a", save_as="adv")
    assert "from -1 to 99 are stored in steps of" in caplog.text
    assert "in 1 image(s) these pixels get the lowest" in caplog.text
    first, second = FitsArray.from_adv(path).data()
    assert first.dtype == np.float32
    np.testing.assert_allclose(first, pixels[0], atol=0.51 * 100 / 65535)
    assert second[2, 2] == pytest.approx(-1, abs=1e-3)
    pixels[1][2, 2] = -1
    np.testing.assert_allclose(second, pixels[1], atol=0.51 * 100 / 65535)


def test_bytes_stay_bytes(tmp_path: Path) -> None:
    path = FitsArray([_image(0, (PIXELS // 10).astype(np.uint8))]).save(tmp_path / "a", save_as="adv")
    with _adv.AdvFile(path) as file:
        assert file.bits == 8 and file.pixels(0).dtype == np.uint8


def test_times_the_format_cannot_hold(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The headers have them nevertheless."""
    images = FitsArray([_image(0, PIXELS, EXPTIME=30.0), _image(1, PIXELS, **{"DATE-OBS": "1999-05-05T01:02:03"}),
                        _image(2, PIXELS)])
    images[2]._loaded().meta.remove("DATE-OBS")
    path = images.save(tmp_path / "a", save_as="adv")
    assert "2 image(s) have no DATE-OBS, or one before 2010" in caplog.text
    assert "exposures up to 4.29 s: for 1 image(s)" in caplog.text
    with _adv.AdvFile(path) as file:
        frames = [file.frame(number) for number in range(3)]
    assert frames[0].exposure == 0 and frames[0].notes["Shutter"] == 30000  # milliseconds
    assert _adv.moment(frames[0].middle).isot == "2026-12-09T21:30:15.123"
    assert frames[1].middle == frames[2].middle == 0
    headers = FitsArray.from_adv(path).pure_header()
    assert [header.get("EXPTIME") for header in headers] == [30.0, 0.75, 0.75]
    assert [header.get("DATE-OBS") for header in headers] == ["2026-12-09T21:30:00.123456", "1999-05-05T01:02:03", None]


def test_masks_are_left_out_with_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    image = _image(0, PIXELS)
    image._loaded().mask = PIXELS > 5
    with caplog.at_level(logging.WARNING):
        FitsArray([image]).save(tmp_path / "a", save_as="adv")
    assert "ADV holds no masks and uncertainties, so those of 1 image(s) are left out" in caplog.text


def test_images_of_different_sizes_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ShapeMismatchError):
        FitsArray([_image(0, PIXELS), _image(1, PIXELS[:3])]).save(tmp_path / "a", save_as="adv")
    assert not list(tmp_path.iterdir())
