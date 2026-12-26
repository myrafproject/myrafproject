"""Reading and writing images (_storage)."""

import bz2
import gzip
import itertools
import os
import stat
import sys
import warnings
from importlib import resources
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.nddata import CCDData, InverseVariance, StdDevUncertainty, VarianceUncertainty
from astropy.table import QTable
from astropy.wcs import WCS

from myraflib import _extensions, _readers, _storage, _writing
from myraflib.errors import FileFormatError, OverwriteError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray


@pytest.fixture(autouse=True)
def _no_endless_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a test fail where astropy would read a file again and again, as it does with some damaged ones."""
    count, read = itertools.count(), fits.HDUList._read_next_hdu

    def limited(self: fits.HDUList) -> Any:
        if next(count) > 2000:
            pytest.fail("astropy reads the file again and again")  # no error that anything else catches
        return read(self)

    monkeypatch.setattr(fits.HDUList, "_read_next_hdu", limited)


def test_load_keeps_type_unit_and_header(small_file: Path) -> None:
    ccd = _storage.load(small_file)
    assert ccd.data.dtype == np.int16
    assert ccd.unit == u.adu
    assert ccd.meta["OBJECT"] == "test"
    assert ccd.wcs is not None
    assert "BITPIX" not in ccd.meta and "NAXIS1" not in ccd.meta


def test_load_uses_bunit(tmp_path: Path) -> None:
    path = tmp_path / "e.fits"
    fits.PrimaryHDU(np.zeros((3, 3)), fits.Header({"BUNIT": "electron"})).writeto(path)
    assert _storage.load(path).unit == u.electron


def test_load_unreadable_bunit_falls_back_to_adu(tmp_path: Path) -> None:
    path = tmp_path / "e.fits"
    fits.PrimaryHDU(np.zeros((3, 3)), fits.Header({"BUNIT": "not a unit"})).writeto(path)
    assert _storage.load(path).unit == u.adu


def test_load_uint16_via_bzero(tmp_path: Path) -> None:
    path = tmp_path / "u16.fits"
    fits.PrimaryHDU(np.array([[0, 65535]], dtype=np.uint16)).writeto(path)
    ccd = _storage.load(path)
    assert ccd.data.dtype == np.uint16
    assert ccd.data.max() == 65535
    assert "BZERO" not in ccd.meta


@pytest.mark.parametrize("suffix", [".fits.gz", ".fit"])
def test_load_gzip_and_fit(tmp_path: Path, small_file: Path, suffix: str) -> None:
    path = tmp_path / f"x{suffix}"
    fits.open(small_file).writeto(path)
    assert np.array_equal(_storage.load(path).data, _storage.load(small_file).data)


def test_load_bzip2(tmp_path: Path, small_file: Path) -> None:
    path = tmp_path / "x.fits.bz2"
    path.write_bytes(bz2.compress(small_file.read_bytes()))
    assert np.array_equal(_storage.load(path).data, _storage.load(small_file).data)


def test_load_fpack(tmp_path: Path) -> None:
    path = tmp_path / "x.fits.fz"
    data = np.arange(64, dtype=np.int32).reshape(8, 8)
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(data, compression_type="RICE_1")]).writeto(path)
    assert np.array_equal(_storage.load(path).data, data)


def test_load_multi_extension_first_image_or_chosen(tmp_path: Path) -> None:
    path = tmp_path / "mef.fits"
    first, second = np.zeros((2, 2)), np.ones((2, 2))
    fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(first, name="A"), fits.ImageHDU(second, name="B")]).writeto(path)
    assert np.array_equal(_storage.load(path).data, first)
    assert np.array_equal(_storage.load(path, hdu="B").data, second)
    assert np.array_equal(_storage.load(path, hdu=2).data, second)
    with pytest.raises(FileFormatError):
        _storage.load(path, hdu="C")


@pytest.mark.parametrize("first", [
    fits.BinTableHDU.from_columns([fits.Column("time", "D", array=np.arange(4.0))], name="LOG"),
    fits.ImageHDU(np.arange(7.0), name="SPECTRUM"),
], ids=["table", "1-D image"])
def test_every_reader_finds_the_image_behind_something_else(tmp_path: Path, first: Any) -> None:
    """The size that an operation checks beforehand is the size of the image that is read afterwards."""
    path, data = tmp_path / "behind.fits", np.arange(600, dtype=np.int16).reshape(20, 30)
    fits.HDUList([fits.PrimaryHDU(), first, fits.ImageHDU(data, fits.Header({"OBJECT": "M42"}))]).writeto(path)
    assert np.array_equal(_storage.load(path).data, data)
    assert _storage.stored_shape(path) == ((20, 30), 2) and _storage.read_header(path)["OBJECT"] == "M42"
    batch = FitsArray.from_paths([path])
    assert np.array_equal(batch.crop(0, 0, 10, 12, save_to=tmp_path / "crop")[0].data(), data[:12, :10])
    batch.zero_correction(Fits.from_data_header(data), save_to=tmp_path / "zero")
    batch.hedit("OBJECT", "M43")
    assert fits.getheader(path, 2)["OBJECT"] == "M43" and "OBJECT" not in fits.getheader(path, 1)


@pytest.mark.parametrize("suffix", [".fits", ".fits.gz", ".fits.bz2", ".fits.fz"])
@pytest.mark.parametrize(("dtype", "cards"), [
    ("u1", {}), ("i2", {}), ("u2", {}), ("i4", {}), ("u4", {}), ("f4", {}), ("f8", {}),
    ("i2", {"BSCALE": 0.5, "BZERO": 100.0}), ("i2", {"BLANK": 7}), ("i4", {"BSCALE": 2.0, "BLANK": 7})])
def test_some_lines_are_as_in_the_whole(tmp_path: Path, small_header: fits.Header, suffix: str, dtype: str,
                                        cards: dict[str, float]) -> None:
    data = np.arange(12 * 9).reshape(12, 9).astype(dtype)
    kind = fits.CompImageHDU if suffix == ".fits.fz" else fits.ImageHDU
    image, mask = kind(data, small_header), fits.ImageHDU((data % 5 == 0).astype(np.uint8), name="MASK")
    path = tmp_path / f"a{suffix}"
    fits.HDUList([fits.PrimaryHDU(), image, mask]).writeto(path)
    if cards and suffix != ".fits.fz":  # how the pixels are stored: added afterwards, so that they stay as they are
        with fits.open(path, do_not_scale_image_data=True) as hdul:
            hdul[1].header.update(cards)
            path = tmp_path / f"b{suffix}"  # another file: Windows does not replace one that is open
            hdul.writeto(path)
    whole = _storage.load(path)
    assert whole.data.dtype.kind == ("f" if cards and suffix != ".fits.fz" else np.dtype(dtype).kind)
    header = [card for card in _storage.full_header(whole).items() if card[0]]  # astropy may leave an empty one
    for lines in (slice(0, 1), slice(3, 7), slice(10, 40), slice(0, 12)):
        for some in (_storage.load(path, None, lines), _storage.lines_of(whole, lines)):
            np.testing.assert_array_equal(some.data, whole.data[lines])
            np.testing.assert_array_equal(some.mask, whole.mask[lines])
            assert some.data.dtype == whole.data.dtype and some.unit == whole.unit
            assert some.wcs.wcs.crpix.tolist() == whole.wcs.wcs.crpix.tolist()
            assert [card for card in _storage.full_header(some).items() if card[0]] == header


def test_an_extension_that_is_no_image_is_refused(tmp_path: Path) -> None:
    """The extension that was asked for is never replaced by another one."""
    path = tmp_path / "table.fits"
    table = fits.BinTableHDU.from_columns([fits.Column("time", "D", array=np.arange(4.0))])
    fits.HDUList([fits.PrimaryHDU(), table, fits.ImageHDU(np.arange(7.0)), fits.ImageHDU(np.ones((3, 4)))]
                 ).writeto(path)
    for read in (_storage.load, _storage.read_header, _storage.stored_shape):
        assert read(path) is not None
        for hdu in (0, 1):
            with pytest.raises(FileFormatError, match=f"HDU {hdu} has no image data"):
                read(path, hdu=hdu)
        with pytest.raises(FileFormatError, match="an image needs 2-D data, got 1-D"):
            read(path, hdu=2)


def test_load_without_image_data(tmp_path: Path) -> None:
    path = tmp_path / "empty.fits"
    fits.PrimaryHDU().writeto(path)
    with pytest.raises(FileFormatError):
        _storage.load(path)


def test_load_not_a_fits_file(tmp_path: Path) -> None:
    path = tmp_path / "text.fits"
    path.write_text("hello")
    with pytest.raises(FileFormatError):
        _storage.load(path)


def _write(path: Path, *hdus: Any) -> bytes:
    """Write a FITS file with an image of 100 x 100 pixels in 23040 bytes, and ``hdus``. Return its bytes."""
    fits.HDUList([fits.PrimaryHDU(np.arange(10000, dtype=np.int16).reshape(100, 100)), *hdus]).writeto(path)
    return path.read_bytes()


@pytest.mark.parametrize("size", [4410, 2880, 22879])  # in the pixels, right after the header, one byte short
def test_a_file_that_was_cut_off_says_so(tmp_path: Path, size: int) -> None:
    path = tmp_path / "cut.fits"
    path.write_bytes(_write(path)[:size])
    with pytest.raises(FileFormatError) as caught:
        Fits.from_path(path).data()
    assert str(caught.value) == f"{path}: the file is incomplete: {size} of 23040 bytes"
    packed = tmp_path / "cut.fits.gz"  # the file was cut off before it was compressed
    packed.write_bytes(gzip.compress(path.read_bytes()))
    with pytest.raises(FileFormatError, match=f"incomplete: {size} of 23040 bytes"):
        _storage.load(packed)


@pytest.mark.parametrize("name", ["MASK", "UNCERT"])
def test_a_cut_off_mask_or_uncertainty_says_so(tmp_path: Path, name: str) -> None:
    path = tmp_path / "cut.fits"
    raw = _write(path, fits.ImageHDU(np.zeros((100, 100), np.uint8), name=name))
    path.write_bytes(raw[:-9000])
    with pytest.raises(FileFormatError, match=f"incomplete: {len(raw) - 9000} of {len(raw)} bytes"):
        _storage.load(path)


@pytest.mark.parametrize("kind", ["RICE_1", "GZIP_1", "GZIP_2", "HCOMPRESS_1"])
def test_a_cut_off_or_damaged_fpack_file_says_so(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "x.fits.fz"
    data = np.random.default_rng(1).integers(0, 1000, (100, 100)).astype(np.int16)
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(data, compression_type=kind)]).writeto(path)
    raw = path.read_bytes()
    path.write_bytes(raw[:-2880])
    with pytest.raises(FileFormatError, match=f"incomplete: {len(raw) - 2880} of {len(raw)} bytes"):
        _storage.load(path)
    path.write_bytes(raw[:-9000] + bytes(range(100)) + raw[-8900:])  # complete, but not what was written
    with pytest.raises(FileFormatError, match=rf"{path.name}: cannot be read as FITS \(.+\)"):
        _storage.load(path)


@pytest.mark.parametrize("pack", [gzip.compress, bz2.compress])
def test_a_damaged_compressed_file_is_never_read_wrong(tmp_path: Path, pack: Any) -> None:
    path = tmp_path / "x.fits.gz"  # astropy looks at the content, not at the name
    whole = pack(_write(tmp_path / "x.fits", fits.ImageHDU(np.zeros((100, 100), np.uint8), name="MASK")))
    named = 0
    for place in range(30, len(whole) - 10, len(whole) // 50):
        path.write_bytes(whole[:place] + bytes([whole[place] ^ 16]) + whole[place + 1:])
        try:
            assert np.array_equal(_storage.load(path).data, np.arange(10000).reshape(100, 100))
        except FileFormatError as exc:
            named += str(exc).startswith(f"{path}: ")
    assert named > 40  # a few bytes have bits that nothing uses


def test_a_wrong_checksum_is_noticed(tmp_path: Path) -> None:
    path = tmp_path / "x.fits.gz"
    whole = gzip.compress(_write(tmp_path / "x.fits"))
    path.write_bytes(whole + b"other data after the end")
    assert _storage.load(path).data[99, 99] == 9999
    path.write_bytes(whole[:-8] + bytes([whole[-8] ^ 1]) + whole[-7:])  # the checksum itself
    damaged = path.read_bytes()
    with pytest.raises(FileFormatError) as caught:
        _storage.load(path)
    assert str(caught.value).startswith(f"{path}: cannot be read as FITS (CRC check failed")
    with pytest.raises(FileFormatError, match="CRC check failed"):  # an edit would write a right checksum
        Fits.from_path(path).hedit("OBJECT", "M 51")
    assert path.read_bytes() == damaged


@pytest.mark.parametrize("number", [0, 1])
def test_reading_ends_at_a_header_that_is_not_valid(tmp_path: Path, number: int) -> None:
    path, plain = tmp_path / "x.fits.gz", tmp_path / "x.fits"
    raw = _write(plain, fits.ImageHDU(np.zeros((9, 9), np.uint8)))
    place = 23040 * number  # the first card: astropy cannot say then what kind of HDU it is
    raw = raw[:place] + (raw[place:place + 10] + b"T p").ljust(80) + raw[place + 80:]
    path.write_bytes(gzip.compress(raw))
    plain.write_bytes(raw)
    for file in (path, plain):
        with pytest.raises(FileFormatError) as caught:
            _storage.load(file)
        assert str(caught.value) == f"{file}: cannot be read as FITS (HDU {number} has no valid header)"
        if number == 0:
            for first in (_storage.read_header, _storage.stored_shape, _readers.cubes, _readers.cube_info):
                with pytest.raises(FileFormatError, match="HDU 0 has no valid header"):
                    first(file)


def test_errors_of_the_content_name_the_file(tmp_path: Path) -> None:
    path = tmp_path / "x.fits"
    _write(path, fits.ImageHDU(np.zeros((9, 9), np.uint8), name="MASK"))
    for read in (_storage.load, _storage.read_header, _storage.stored_shape):
        for hdu in (7, "NOPE"):
            with pytest.raises(FileFormatError) as caught:
                read(path, hdu)
            assert str(caught.value) == f"{path}: HDU {hdu!r} not found"
    with pytest.raises(FileFormatError, match=rf"{path.name}: cannot be read as FITS \(.*mask"):
        _storage.load(path)  # the mask has another size than the image


def test_a_file_is_read_when_no_pixel_is_missing(tmp_path: Path) -> None:
    path = tmp_path / "x.fits"
    raw = _write(path, fits.BinTableHDU(QTable({"a": np.arange(3000)})))
    pixels = np.arange(10000, dtype=np.int16).reshape(100, 100)
    for size in (22880, len(raw) - 9000):  # only the zeros that fill the block are missing; a table after the image
        path.write_bytes(raw[:size])
        assert np.array_equal(_storage.load(path).data, pixels)


def test_too_little_memory_is_not_a_bad_file(small_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(self: Any) -> None:
        raise MemoryError("no memory")

    monkeypatch.setattr(fits.PrimaryHDU, "data", property(full))
    with pytest.raises(MemoryError, match="no memory"):
        _storage.load(small_file)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([0, 255], np.uint8),
        ([-1, 100], np.int16),
        ([0, 65535], np.uint16),
        ([-1, 70000], np.int32),
        ([0, 4_000_000_000], np.uint32),
        ([-1, 4_000_000_000], np.int64),
        ([1.0, 2.0], np.uint8),
        ([1.5, 2.0], np.float32),
        ([np.nan, 1.0], np.float32),
    ],
)
def test_smallest_dtype(values: list[float], expected: type) -> None:
    assert _storage.smallest_dtype(np.array(values)) == np.dtype(expected)


def test_smallest_dtype_special_cases() -> None:
    assert _storage.smallest_dtype(np.array([True, False])) == np.uint8
    assert _storage.smallest_dtype(np.array([], dtype=np.float64)) == np.float32
    assert _storage.smallest_dtype(np.array([], dtype=np.int16)) == np.int16
    assert _storage.smallest_dtype(np.array([2.0**70])) == np.float64


def test_save_refuses_overwrite(tmp_path: Path, small_file: Path) -> None:
    ccd = _storage.load(small_file)
    with pytest.raises(OverwriteError):
        _storage.save(ccd, small_file)
    _storage.save(ccd, small_file, overwrite=True)


def test_save_dtype_override(tmp_path: Path, small_file: Path) -> None:
    path = tmp_path / "f64.fits"
    _storage.save(_storage.load(small_file), path, dtype=np.float64)
    assert fits.getdata(path, memmap=False).dtype == np.dtype(">f8")


@pytest.mark.parametrize("kind", [StdDevUncertainty, VarianceUncertainty, InverseVariance])
def test_mask_and_uncertainty_round_trip(tmp_path: Path, kind: type) -> None:
    data = np.arange(9, dtype=np.float32).reshape(3, 3) + 0.5
    mask = data > 5
    ccd = CCDData(data, unit="adu", mask=mask, uncertainty=kind(np.full((3, 3), 2.0)))
    path = tmp_path / "mu.fits"
    _storage.save(ccd, path)
    back = _storage.load(path)
    assert np.array_equal(back.mask, mask)
    assert isinstance(back.uncertainty, kind)
    assert np.allclose(back.uncertainty.array, 2.0)
    assert back.uncertainty.array.dtype == np.dtype(">f4")


def _chips(path: Path, *extensions: tuple[str, int, float]) -> Path:
    """Write an image extension of 2 x 2 equal pixels for each ``(name, version, value)``."""
    fits.HDUList([fits.PrimaryHDU(), *(fits.ImageHDU(np.full((2, 2), value, np.float32), name=name, ver=version)
                                       for name, version, value in extensions)]).writeto(path)
    return path


def test_each_image_of_a_file_has_its_own_mask_and_uncertainty(tmp_path: Path) -> None:
    path = _chips(tmp_path / "chips.fits", ("SCI", 1, 10), ("MASK", 1, 1), ("UNCERT", 1, 3), ("SCI", 2, 20),
                  ("MASK", 2, 0), ("UNCERT", 2, 5), ("SCI", 3, 30))
    first, second, third = (_storage.load(path, hdu=hdu) for hdu in (1, 4, 7))
    assert first.mask is not None and first.mask.all() and second.mask is not None and not second.mask.any()
    assert first.uncertainty is not None and second.uncertainty is not None
    assert (first.uncertainty.array[0, 0], second.uncertainty.array[0, 0]) == (3, 5)
    assert third.mask is None and third.uncertainty is None
    assert _storage.load(path, hdu="MASK").mask is None  # a mask that is looked at itself has none
    copy = Fits.from_path(path, hdu=4).imarith(1, "+", save_to=tmp_path / "out")
    ccd = copy.ccd()
    assert ccd.mask is not None and not ccd.mask.any() and ccd.uncertainty.array[0, 0] == 5


@pytest.mark.parametrize("extensions", [
    (("A", 1, 10), ("B", 1, 20), ("MASK", 1, 1)),
    (("SCI", 1, 10), ("MASK", 1, 1), ("SCI", 2, 20), ("MASK", 1, 0)),
])
def test_a_mask_that_may_be_of_another_image_is_left_out(
        tmp_path: Path, extensions: tuple[tuple[str, int, float], ...], caplog: pytest.LogCaptureFixture) -> None:
    path = _chips(tmp_path / "chips.fits", *extensions)
    with caplog.at_level("WARNING", logger="myraflib._storage"):
        assert _storage.load(path).mask is None
    assert "chips.fits: which image each MASK extension belongs to is not clear" in caplog.text


def test_the_only_image_of_a_file_takes_the_mask_whatever_its_version(tmp_path: Path) -> None:
    ccd = _storage.load(_chips(tmp_path / "one.fits", ("SCI", 1, 10), ("MASK", 2, 1)))
    assert ccd.mask is not None and ccd.mask.all()


@pytest.mark.parametrize(("dtype", "values", "expected", "cut"), [
    ("int16", [70000.0, -40000.0, 3.7, -3.7], [32767, -32768, 3, -3], 2),
    ("int16", [32767.9, -32768.9, np.inf, -np.inf], [32767, -32768, 32767, -32768], 2),
    ("uint8", [-0.5, 255.5, 256.0, -1.0], [0, 255, 255, 0], 2),
    ("uint16", [65535.0, 65536.0, 0.0, 1.0], [65535, 65535, 0, 1], 1),
    ("int32", [3e9, -3e9, 2147483520.0, -2147483648.0], [2147483647, -2147483648, 2147483520, -2147483648], 2),
])
@pytest.mark.parametrize("source", [np.float32, np.float64])
def test_values_that_do_not_fit_an_integer_type_are_cut(
        tmp_path: Path, dtype: str, values: list[float], expected: list[int], cut: int, source: type,
        caplog: pytest.LogCaptureFixture) -> None:
    image = Fits.from_data_header(np.array([values], dtype=source))
    with caplog.at_level("WARNING", logger="myraflib._storage"):
        saved = image.save(tmp_path / "cut.fits", dtype=dtype)
    assert saved.data().tolist() == [expected]
    assert f"cut.fits: {cut} of 4 pixels do not fit {dtype}" in caplog.text


def test_integers_that_do_not_fit_and_nan(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    large = Fits.from_data_header(np.array([[70000, -70000, 5]], dtype=np.int32))
    assert large.save(tmp_path / "a.fits", dtype="int16").data().tolist() == [[32767, -32768, 5]]
    assert "2 of 3 pixels do not fit int16 (-32768 to 32767)" in caplog.text
    caplog.clear()
    assert large.save(tmp_path / "b.fits", dtype="int32").data().tolist() == [[70000, -70000, 5]]
    assert large.save(tmp_path / "c.fits", dtype="float64").data().dtype.kind == "f" and not caplog.text
    with pytest.raises(ValueError, match="1 of 2 pixels are NaN, which int16 cannot hold"):
        Fits.from_data_header(np.array([[np.nan, 1.0]])).save(tmp_path / "nan.fits", dtype="int16")
    assert not (tmp_path / "nan.fits").exists()


def test_an_integer_type_is_only_for_the_pixels(tmp_path: Path) -> None:
    image = Fits(ccd=CCDData(np.full((2, 2), 7.0), unit="adu", uncertainty=StdDevUncertainty(np.full((2, 2), 0.5))))
    for dtype, kind in (("int16", "float32"), ("float64", "float64")):
        ccd = image.save(tmp_path / f"{dtype}.fits", dtype=dtype).ccd()
        assert ccd.data.dtype.name == dtype and np.all(ccd.uncertainty.array == 0.5)
        assert ccd.uncertainty.array.dtype.name == kind


def test_save_without_mask_or_uncertainty_writes_one_hdu(tmp_path: Path, small_file: Path) -> None:
    path = tmp_path / "plain.fits"
    _storage.save(_storage.load(small_file), path)
    assert len(fits.open(path)) == 1


def test_full_header_keeps_unchanged_wcs_as_written(small_file: Path) -> None:
    ccd = _storage.load(small_file)
    header = _storage.full_header(ccd)
    assert header["CD1_1"] == -1e-4
    assert "PC1_1" not in header
    assert header["BUNIT"] == "adu"


def test_full_header_rewrites_changed_wcs_and_drops_old_keywords(small_file: Path) -> None:
    ccd = _storage.load(small_file)
    ccd.meta["AMDX1"] = 1.0  # a stale DSS plate keyword
    ccd.wcs.wcs.crpix = [6.0, 7.0]
    header = _storage.full_header(ccd)
    assert header["CD1_1"] == -1e-4 and "PC1_1" not in header and "CDELT1" not in header and "AMDX1" not in header
    assert WCS(header).wcs.crpix.tolist() == [6.0, 7.0]


def test_full_header_without_meta() -> None:
    header = _storage.full_header(CCDData(np.zeros((2, 2)), unit="adu"))
    assert header["BUNIT"] == "adu"


def test_unit_outside_the_fits_standard_is_saved(tmp_path: Path) -> None:
    image = Fits.from_data_header(np.ones((2, 2)), fits.Header({"BUNIT": "electron"}))
    assert image.ccd().unit == u.electron
    saved = image.save(tmp_path / "electrons.fits")
    assert saved.pure_header()["BUNIT"] == "electron" and saved.ccd().unit == u.electron


def test_sample_wcs_survives_save_and_reload(tmp_path: Path, sample: Fits) -> None:
    saved = sample.save(tmp_path / "s.fits")
    xs, ys = [0, 100, 445, 890], [0, 50, 446, 892]
    before = WCS(sample.pure_header()).pixel_to_world_values(xs, ys)
    after = WCS(saved.pure_header()).pixel_to_world_values(xs, ys)
    assert np.allclose(before, after, rtol=0, atol=1e-12)


def test_broken_wcs_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "bad_wcs.fits"
    header = fits.Header({"AMDX1": 1.0})  # a lone DSS plate keyword: wcslib finds the matrix singular
    fits.PrimaryHDU(np.zeros((3, 3)), header).writeto(path)
    assert _storage.load(path).wcs is None


def _same_tables(a: WCS, b: WCS) -> bool:
    return all(
        (getattr(a, name) is None and getattr(b, name) is None)
        or (np.array_equal(getattr(a, name).data, getattr(b, name).data)
            and np.allclose(getattr(a, name).crval, getattr(b, name).crval)
            and np.allclose(getattr(a, name).cdelt, getattr(b, name).cdelt))
        for name in _storage.LOOKUP_TABLES
    )


def test_lookup_tables_are_loaded_with_the_file(lookup_file: Path) -> None:
    ccd = _storage.load(lookup_file)
    assert ccd.wcs is not None and _storage.has_lookup_tables(ccd.wcs)
    with fits.open(lookup_file) as hdul:
        reference = WCS(hdul[0].header, hdul)
    xs, ys = np.meshgrid(np.linspace(0, 59, 9), np.linspace(0, 39, 7))
    assert np.allclose(ccd.wcs.all_pix2world(xs, ys, 0), reference.all_pix2world(xs, ys, 0), rtol=0, atol=1e-12)
    assert ccd.wcs.cpdis2 is not None and ccd.wcs.det2im1 is not None and ccd.wcs.det2im2 is None


def test_lookup_tables_survive_save_and_reload(tmp_path: Path, lookup_file: Path) -> None:
    image = Fits.from_path(lookup_file)
    saved = image.save(tmp_path / "again.fits")
    assert _same_tables(saved.ccd().wcs, image.ccd().wcs)
    header = saved.pure_header()
    assert header["CPDIS1"] == "LOOKUP" and header["D2IMDIS1"] == "LOOKUP" and header["OBJECT"] == "lookup"
    with fits.open(tmp_path / "again.fits") as hdul:
        assert sorted(hdu.name for hdu in hdul[1:]) == ["D2IMARR", "WCSDVARR", "WCSDVARR"]


def test_lookup_tables_next_to_mask_and_uncertainty(tmp_path: Path, lookup_file: Path) -> None:
    ccd = _storage.load(lookup_file)
    ccd.mask = np.zeros(ccd.shape, bool)
    ccd.uncertainty = StdDevUncertainty(np.ones(ccd.shape))
    _storage.save(ccd, tmp_path / "all.fits")
    again = _storage.load(tmp_path / "all.fits")
    assert again.mask is not None and again.uncertainty is not None
    assert _same_tables(again.wcs, ccd.wcs)


def test_header_alone_keeps_the_wcs_without_its_tables(lookup_file: Path, caplog: pytest.LogCaptureFixture) -> None:
    header = fits.getheader(lookup_file)
    with caplog.at_level("WARNING", logger="myraflib._storage"):
        image = Fits.from_data_header(np.zeros((40, 60)), header)
    assert "lookup-table distortions" in caplog.text
    wcs = image.ccd().wcs
    assert wcs is not None and wcs.has_celestial and not _storage.has_lookup_tables(wcs)
    assert not any(key.startswith(("CPDIS", "DP1", "D2IM")) for key in image.pure_header())


def _same_cards(left: fits.Header, right: fits.Header) -> bool:
    def cards(header: fits.Header) -> list[tuple[str, object, str]]:
        return [(card.keyword, card.value, card.comment) for card in header.cards]

    return cards(left) == cards(right)


def test_read_header_matches_a_full_read(tmp_path: Path, small_file: Path, lookup_file: Path) -> None:
    assert _same_cards(_storage.read_header(small_file), _storage.full_header(_storage.load(small_file)))
    assert _same_cards(_storage.read_header(lookup_file), _storage.full_header(_storage.load(lookup_file)))
    packed = tmp_path / "small.fits.fz"
    data = np.arange(12, dtype=np.int16).reshape(3, 4)
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(data, fits.Header({"OBJECT": "fz", "BUNIT": "electron"}))]
                 ).writeto(packed)
    assert _same_cards(_storage.read_header(packed), _storage.full_header(_storage.load(packed)))


def test_read_header_refusals(tmp_path: Path) -> None:
    cube = tmp_path / "cube.fits"
    fits.PrimaryHDU(np.zeros((2, 3, 4))).writeto(cube)
    with pytest.raises(FileFormatError, match="FitsArray.from_cube"):
        _storage.read_header(cube)
    empty = tmp_path / "empty.fits"
    fits.PrimaryHDU().writeto(empty)
    with pytest.raises(FileFormatError, match="no image data"):
        _storage.read_header(empty)
    text = tmp_path / "notes.fits"
    text.write_text("not FITS")
    with pytest.raises(FileFormatError, match="cannot be read as FITS"):
        _storage.read_header(text)


@pytest.mark.parametrize("name", ["a.fits", "a.fits.gz"])
@pytest.mark.parametrize("number", [1, 60], ids=["fits in", "needs more room"])
def test_a_header_change_keeps_the_rest_and_the_checksums(tmp_path: Path, name: str, number: int) -> None:
    path, data = tmp_path / name, np.arange(12, dtype=np.uint16).reshape(3, 4)
    table = fits.BinTableHDU.from_columns([fits.Column("n", "J", array=np.arange(5))], name="NOTES")
    fits.HDUList([fits.PrimaryHDU(data), fits.ImageHDU(data * 2, name="SECOND"), table]).writeto(path, checksum=True)
    Fits.from_path(path).hedit([f"KEY{n}" for n in range(number)], 1)
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # astropy warns about a wrong checksum
        with fits.open(path, checksum=True) as hdul:
            assert [hdu.name for hdu in hdul] == ["PRIMARY", "SECOND", "NOTES"]
            assert (hdul[0].data == data).all() and (hdul[1].data == data * 2).all() and len(hdul[2].data) == 5
            assert all("CHECKSUM" in hdu.header for hdu in hdul) and hdul[0].header[f"KEY{number - 1}"] == 1


def test_header_tables_do_not_read_pixels(small_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_pixels(*args: object, **kwargs: object) -> None:
        raise AssertionError("pixels were read")

    images = FitsArray.from_paths([small_file, small_file])
    monkeypatch.setattr(_storage, "load", no_pixels)
    assert len(images.header()) > 0 and len(images.hselect("OBJECT")) == 2
    assert images.history() is not None and list(images.group_by("OBJECT")) == [("test",)]
    assert Fits.from_path(small_file).pure_header()["OBJECT"] == "test"


# ----- in place unless save_to ----------------------------------------------------------


@pytest.mark.parametrize("suffix", [".fits", ".fits.gz", ".fits.bz2", ".fits.fz"])
def test_in_place_rewrites_the_file(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"frame{suffix}"
    data = np.arange(48, dtype=np.float32).reshape(6, 8) / 3
    _storage.save(CCDData(data, unit="adu", meta=fits.Header({"OBJECT": "x"})), path)
    image = Fits.from_path(path)
    assert image.crop(1, 2, 4, 3) is image and image.path == path
    np.testing.assert_array_equal(Fits.from_path(path).data(), data[2:5, 1:5])  # lossless, also in fpack
    assert Fits.from_path(path).history()[-1].startswith("crop(")
    assert os.listdir(tmp_path) == [path.name]  # nothing else is left
    if suffix == ".fits.gz":  # it holds the name that it was packed with: gunzip -N uses it
        assert path.read_bytes()[10:].startswith(b"frame.fits\0")
        assert Fits.from_path(path).hedit("OBJECT", "y").path == path
        assert path.read_bytes()[10:].startswith(b"frame.fits\0")
    with fits.open(path) as hdul:
        assert (suffix == ".fits.fz") == isinstance(hdul[-1], fits.CompImageHDU)


@pytest.mark.skipif(sys.platform == "win32", reason="a file has the rights of its folder there")
@pytest.mark.parametrize("name", ["a.fits", "a.fits.gz", "a.fits.fz"])
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o666])
def test_in_place_keeps_the_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int,
                                        name: str) -> None:
    path, move, meanwhile = tmp_path / name, _writing.move, []
    _storage.save(CCDData(np.ones((4, 4), dtype=np.float32), unit="adu"), path)
    path.chmod(mode)

    def moved(new: Path, file: Path) -> None:
        meanwhile.append((stat.S_IMODE(new.parent.stat().st_mode), stat.S_IMODE(new.stat().st_mode)))
        move(new, file)

    monkeypatch.setattr(_writing, "move", moved)
    Fits.from_path(path).imarith(1, "+")
    assert stat.S_IMODE(path.stat().st_mode) == mode and Fits.from_path(path).data()[0, 0] == 2
    Fits.from_path(path).hedit([f"KEY{number}" for number in range(40)], 1)  # needs more room
    assert stat.S_IMODE(path.stat().st_mode) == mode and Fits.from_path(path).pure_header()["KEY39"] == 1
    assert meanwhile == [(0o700, mode)] * 2  # nobody else could reach the new file before it was in its place


@pytest.mark.skipif(sys.platform == "win32", reason="files have no group there")
def test_in_place_keeps_the_group(tmp_path: Path) -> None:
    path = tmp_path / "a.fits"
    fits.PrimaryHDU(np.ones((4, 4), dtype=np.float32)).writeto(path)
    others = [group for group in os.getgroups() if group != path.stat().st_gid]
    if not others:
        pytest.skip("this user is in one group only")
    os.chown(path, -1, others[0])
    path.chmod(0o660)
    Fits.from_path(path).imarith(1, "+")
    assert (path.stat().st_gid, stat.S_IMODE(path.stat().st_mode)) == (others[0], 0o660)


@pytest.mark.skipif(sys.platform == "win32", reason="files have no group there")
@pytest.mark.parametrize(("before", "after"), [(0o660, 0o600), (0o664, 0o644), (0o777, 0o777)])
def test_another_group_does_not_get_the_rights_of_the_old_one(monkeypatch: pytest.MonkeyPatch, before: int,
                                                              after: int) -> None:
    """A user may give a file only to a group of their own; the system refuses the others."""
    class File:
        def __init__(self, group: int, mode: int) -> None:
            self.st_uid, self.st_gid, self.st_mode = 1000, group, mode

        def stat(self) -> "File":
            return self

        def chmod(self, mode: int) -> None:
            self.st_mode = mode

    def refuse(file: Any, user: int, group: int) -> None:
        raise PermissionError("not your group")

    monkeypatch.setattr(os, "chown", refuse)
    new = File(1000, 0o600)
    _writing.keep_access(File(20, before), new)  # type: ignore[arg-type]
    assert (new.st_gid, new.st_mode) == (1000, after)


def test_in_place_header_only_keeps_the_pixels_on_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "frame.fits"
    data = np.arange(12, dtype=np.int32).reshape(3, 4)  # a type save would not choose: kept as it is
    fits.PrimaryHDU(data, fits.Header({"DATE-OBS": "2026-01-01T00:00:00"})).writeto(path)
    monkeypatch.setattr(_extensions, "rewrite", lambda *args: pytest.fail("the whole file was rewritten"))
    image = Fits.from_path(path)
    image.shift_time(30, "s", output_key="MY-DATE")
    assert fits.getheader(path)["MY-DATE"] == "2026-01-01T00:00:30.000"
    assert fits.getdata(path, memmap=False).dtype == np.dtype(">i4") and "BITPIX" in fits.getheader(path)
    assert image.history()[-1].startswith("shift_time(")


def test_in_place_keeps_the_other_extensions(tmp_path: Path) -> None:
    path = tmp_path / "multi.fits"
    fits.HDUList([fits.PrimaryHDU(np.zeros((4, 4))), fits.ImageHDU(np.ones((2, 2)), name="EXTRA")]).writeto(path)
    assert Fits.from_path(path).bin(2, save_to=tmp_path / "out").data().shape == (2, 2)
    assert fits.getdata(path, memmap=False).shape == (4, 4)
    assert Fits.from_path(path).bin(2).data().shape == (2, 2)
    assert np.array_equal(fits.getdata(path, "EXTRA", memmap=False), np.ones((2, 2)))


@pytest.mark.parametrize("name", ["a.fits", "a.fits.gz", "a.fits.fz"])
def test_comments_are_edited_in_the_file_as_in_a_copy(tmp_path: Path, name: str) -> None:
    def make(folder: str) -> Fits:
        image = Fits.from_data_header(np.arange(400.0).reshape(20, 20), fits.Header({"OBJECT": "M42"}))
        for text in ("first", "second"):
            image.hedit("COMMENT", text)
        return image.save(tmp_path / folder / name)

    edits: list[dict[str, Any]] = [
        {"keys": "COMMENT", "values": "good night"}, {"keys": "COMMENT", "values": "long " * 30},
        {"keys": ["COMMENT", "OBJECT"], "values": ["M1", "M1"]}, {"keys": "HISTORY", "values": "by hand"},
        {"keys": "COMMENT", "delete": True}]

    def cards(image: Fits) -> tuple[list[str], list[str], bool]:
        """The comments, MYRaf's entries without the time they were written at, and if the added card is there."""
        header, entries = image.pure_header(), [entry.partition(" # ")[0] for entry in image.history()]
        return list(header.get("COMMENT", [])), entries, "by hand" in list(header["HISTORY"])

    for number, edit in enumerate(edits):
        in_file, in_memory = make(f"{number}"), Fits(ccd=make(f"{number}m").ccd())
        copied = cards(in_file.hedit(**edit, save_to=tmp_path / f"{number}copy"))
        assert cards(in_file.hedit(**edit)) == cards(in_memory.hedit(**edit)) == copied
        assert bool(copied[0]) != ("delete" in edit) and copied[2] == (edit["keys"] == "HISTORY")


def test_other_header_changes_keep_the_comments(tmp_path: Path) -> None:
    header = fits.Header({"DATE-OBS": "2020-01-01T00:00:00"})
    for text in ("first", "second", "first"):
        header["COMMENT"] = text
    path = tmp_path / "a.fits"
    fits.PrimaryHDU(np.zeros((4, 4), np.int16), header).writeto(path)
    before = fits.getheader(path)["COMMENT"]
    Fits.from_path(path).shift_time(5, "min").hedit("OBJECT", "M42")
    assert list(fits.getheader(path)["COMMENT"]) == list(before)


def test_the_history_cannot_be_deleted(tmp_path: Path) -> None:
    memory = Fits.from_data_header(np.zeros((4, 4))).imarith(1, "+")
    file = memory.save(tmp_path / "a.fits")
    for image, save_to in ((memory, None), (file, None), (file, tmp_path / "out")):
        with pytest.raises(ValueError, match="HISTORY cannot be deleted: it is the record"):
            image.hedit(["OBJECT", "history"], delete=True, save_to=save_to)
        assert len(image.history()) == 2


def test_in_place_keeps_mask_and_uncertainty(tmp_path: Path) -> None:
    path = tmp_path / "masked.fits"
    mask = np.zeros((4, 4), bool)
    mask[1, 1] = True
    _storage.save(CCDData(np.ones((4, 4)), unit="adu", mask=mask, uncertainty=StdDevUncertainty(np.ones((4, 4)))),
                  path)
    Fits.from_path(path).crop(0, 0, 2, 2)
    ccd = _storage.load(path)
    assert ccd.mask is not None and ccd.mask[1, 1] and ccd.uncertainty is not None and ccd.data.shape == (2, 2)


def test_save_to_writes_a_copy_under_the_file_name(tmp_path: Path, small_file: Path) -> None:
    image = Fits.from_path(small_file)
    copy = image.bin(2, save_to=tmp_path / "out")
    assert copy.path == tmp_path / "out" / small_file.name and copy is not image
    assert image.data().shape == fits.getdata(small_file, memmap=False).shape != copy.data().shape
    with pytest.raises(OverwriteError):
        image.bin(2, save_to=tmp_path / "out")
    memory = Fits.from_data_header(np.ones((4, 4)))
    assert memory.bin(2, save_to=tmp_path / "out").path == tmp_path / "out" / f"{memory.label}.fits"
    assert memory.bin(2) is memory and memory.data().shape == (2, 2)
    assert (memory + 1) is not memory and memory.data().shape == (2, 2)  # operators make new images


def test_the_sample_is_in_memory() -> None:
    sample = Fits.sample()
    assert sample.path is None and sample.label == "sample"
    before = (resources.files("myraflib") / "sample.fits").read_bytes()
    sample.hedit("OBSERVER", "Ada").bin(2)
    assert (resources.files("myraflib") / "sample.fits").read_bytes() == before


def test_in_place_hedit_with_a_repeated_keyword(tmp_path: Path) -> None:
    path = tmp_path / "twice.fits"
    header = fits.Header()
    header.append(("OBSERVAT", "TUBITAK National Observatory"))
    header.append(("OBSERVAT", "TUBITAK National Observatory"))
    fits.PrimaryHDU(np.zeros((4, 4)), header).writeto(path)
    image = Fits.from_path(path)
    image.hedit("OBSERVAT", "TUG", comments="via myraf cli")
    cards = [(card.value, card.comment) for card in fits.getheader(path).cards if card.keyword == "OBSERVAT"]
    assert cards == [("TUG", "via myraf cli"), ("TUBITAK National Observatory", "")]
    assert image.hselect("OBSERVAT")["value"][0] == "TUG"
    image.hedit("OBSERVAT", delete=True)
    assert "OBSERVAT" not in image.pure_header() and "OBSERVAT" not in fits.getheader(path)
