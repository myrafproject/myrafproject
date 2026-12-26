"""Files with several images (issue #177): finding them, changing them in place, and writing copies."""

import bz2
import gzip
import hashlib
import json
import os
import shutil
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest
from astropy.io import fits
from astropy.nddata import CCDData, StdDevUncertainty
from astropy.table import Table

import myrafcli
from myraflib import _extensions, _storage
from myraflib.errors import FileFormatError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray, replace_files

SHAPE = (12, 16)


def _chip(value: float, name: str = "", inherit: bool | None = True, **cards: Any) -> fits.ImageHDU:
    hdu = fits.ImageHDU(np.full(SHAPE, value, np.int16) + np.arange(16, dtype=np.int16))
    if name:
        hdu.header["EXTNAME"] = (name, "the CCD")
    if inherit is not None:
        hdu.header["INHERIT"] = inherit
    hdu.header.update({"CCDSUM": "1 1", **cards})
    return hdu


def _primary(**cards: Any) -> fits.PrimaryHDU:
    primary = fits.PrimaryHDU()
    for key, value in {"OBJECT": "M42", "EXPTIME": 30.0, "FILTER": "V", "DATE-OBS": "2026-12-01T20:00:00",
                       **cards}.items():
        primary.header[key.replace("_", "-")] = (value, "of the exposure")
    primary.header.add_history("made by the camera")
    return primary


def _table() -> fits.BinTableHDU:
    return fits.BinTableHDU(Table({"time": [1.0, 2.0], "seeing": [1.1, 1.2]}), name="LOG")


@pytest.fixture
def mosaic(tmp_path: Path) -> Path:
    """Three images, a table between them, and a primary header that belongs to all."""
    path = tmp_path / "mosaic.fits"
    # Checksums say when they were made: an old time shows when an HDU was written again.
    with mock.patch("astropy.io.fits.hdu.base._ValidHDU._get_timestamp", return_value="2000-01-01T00:00:00"):
        fits.HDUList([_primary(), _chip(100, "im1", GAIN=1.5), _table(), _chip(200, "im2", GAIN=2.0),
                      _chip(300, "im3", GAIN=2.5)]).writeto(path, checksum=True)
    assert b"updated 2000-01-01T00:00:00" in path.read_bytes()
    return path


def _parts(path: Path) -> list[bytes]:
    """Return the bytes of every HDU of a file."""
    content = path.read_bytes()
    with fits.open(path) as hdul:
        places = [item.fileinfo() for item in hdul]
    return [content[place["hdrLoc"]:place["datLoc"] + place["datSpan"]] for place in places]


def _value(path: Path, hdu: int) -> float:
    return float(fits.getdata(path, hdu, memmap=False)[0, 0])


# ----- finding them -------------------------------------------------------------------------------


def test_an_array_has_all_images_of_a_file(mosaic: Path, tmp_path: Path) -> None:
    plain = Fits.from_data_header(np.ones(SHAPE)).save(tmp_path / "plain.fits")
    images = FitsArray.from_paths([mosaic, tmp_path / "plain.fits"])
    assert images.labels() == [f"{mosaic}[1]", f"{mosaic}[3]", f"{mosaic}[4]", plain.label]
    assert images.files() == [mosaic] * 3 + [plain.path]
    assert images.imstat()["min"].tolist() == [100, 200, 300, 1]
    assert images.hselect("EXTNAME")["value"].tolist() == ["im1", "im2", "im3", None]
    assert FitsArray.from_pattern(tmp_path / "*.fits").labels() == images.labels()
    assert FitsArray.from_paths([mosaic], hdu="im2").labels() == [f"{mosaic}[3]"]
    assert [key for key, in images.group_by("EXTNAME")] == ["im1", "im2", "im3", None]


@pytest.mark.parametrize("named", ["[3]", "[im2]", "[IM2]", "[im2,1]", "[ 3 ]"])
def test_names_as_in_iraf(mosaic: Path, named: str) -> None:
    image = Fits.from_path(f"{mosaic}{named}")
    assert image.label == f"{mosaic}[3]" and image.path == mosaic and image.data()[0, 0] == 200
    assert FitsArray.from_paths([f"{mosaic}{named}"]).labels() == [image.label]
    assert FitsArray.from_pattern(f"{mosaic.parent}/mos*.fits{named}").labels() == [image.label]
    assert Fits.from_path(image.label).label == image.label


def test_one_of_several_warns(mosaic: Path, caplog: pytest.LogCaptureFixture) -> None:
    image = Fits.from_path(mosaic)
    assert image.label == f"{mosaic}[1]" and image.data()[0, 0] == 100
    assert "mosaic.fits has 3 images, and this is the first one, mosaic.fits[1]; use FitsArray.from_paths for all " \
           "of them, or say which one, as in mosaic.fits[3]" in caplog.text
    caplog.clear()
    assert Fits.from_path(mosaic, hdu=1).label == image.label and FitsArray.from_paths([mosaic]) is not None
    assert Fits.from_path(mosaic, hdu="im2").save(mosaic.parent / "one.fits").label.endswith("one.fits")
    assert not caplog.text


def test_names_that_are_not_there(mosaic: Path, tmp_path: Path) -> None:
    for name in ("im9", 9, "im1,2"):
        with pytest.raises(FileFormatError, match=r"mosaic.fits: HDU .* not found"):
            Fits.from_path(mosaic, hdu=name).data()
    with pytest.raises(FileFormatError, match="has no image data"):
        Fits.from_path(f"{mosaic}[2]").data()
    with pytest.raises(FileNotFoundError, match=r"no.fits\[1\] does not exist"):
        Fits.from_path(tmp_path / "no.fits[1]")
    with pytest.raises(FileNotFoundError, match=r"no file matches"):
        FitsArray.from_pattern(tmp_path / "no*.fits[1]")
    odd = tmp_path / "mosaic.fits[1]"  # IRAF makes such names; a file that is there goes first
    Fits.from_data_header(np.zeros(SHAPE)).save(tmp_path / "zero.fits")
    shutil.copy(tmp_path / "zero.fits", odd)
    assert Fits.from_path(odd).data().max() == 0


def test_what_is_no_image_of_the_sky(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ccd = CCDData(np.ones(SHAPE), unit="adu", mask=np.zeros(SHAPE, bool), uncertainty=StdDevUncertainty(np.ones(SHAPE)))
    _storage.save(ccd, tmp_path / "own.fits")
    fits.HDUList([_primary(), _table(), _chip(5, "only"), fits.ImageHDU(name="EMPTY")]).writeto(tmp_path / "one.fits")
    images = FitsArray.from_paths([tmp_path / "own.fits", tmp_path / "one.fits"])
    assert images.labels() == [str(tmp_path / "own.fits"), str(tmp_path / "one.fits")]
    assert Fits.from_path(tmp_path / "one.fits", hdu="only").label == str(tmp_path / "one.fits")
    assert Fits.from_path(tmp_path / "own.fits", hdu="MASK").label == f"{tmp_path / 'own.fits'}[1]"
    assert not caplog.text


def test_cubes_are_for_from_cube(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    cube = fits.ImageHDU(np.zeros((3, *SHAPE), np.int16))
    fits.HDUList([_primary(), cube]).writeto(tmp_path / "cube.fits")
    fits.HDUList([_primary(), cube, _chip(5)]).writeto(tmp_path / "both.fits")
    (image,) = FitsArray.from_paths([tmp_path / "cube.fits"])
    with pytest.raises(FileFormatError, match="FitsArray.from_cube"):
        image.data()
    assert not caplog.text
    assert FitsArray.from_paths([tmp_path / "both.fits"]).labels() == [f"{tmp_path / 'both.fits'}[2]"]
    assert "both.fits: HDU 1 is a cube and is left out; read it with FitsArray.from_cube" in caplog.text
    with pytest.raises(FileFormatError, match="FitsArray.from_cube"):  # the first image is the cube
        Fits.from_path(tmp_path / "both.fits").data()


def test_files_that_cannot_be_read_fail_when_they_are_read(mosaic: Path, tmp_path: Path) -> None:
    (tmp_path / "text.fits").write_text("no FITS file")
    broken = tmp_path / "broken.fits.gz"
    broken.write_bytes(gzip.compress(mosaic.read_bytes())[:-200])
    for path in (tmp_path / "text.fits", broken):
        (image,) = FitsArray.from_paths([path])
        with pytest.raises(FileFormatError, match=path.name):
            image.data()


@pytest.mark.parametrize("pack", [gzip.compress, bz2.compress])
def test_compressed_files(mosaic: Path, tmp_path: Path, pack: Callable[[bytes], bytes],
                          monkeypatch: pytest.MonkeyPatch) -> None:
    suffix = ".gz" if pack is gzip.compress else ".bz2"
    packed, plain = tmp_path / f"p.fits{suffix}", tmp_path / f"q.fits{suffix}"
    packed.write_bytes(pack(mosaic.read_bytes()))
    Fits.from_data_header(np.ones(SHAPE)).save(plain)
    assert len(FitsArray.from_paths([packed])) == 3
    if suffix == ".gz":  # its size tells that there is one HDU: the rest is not unpacked
        monkeypatch.setattr(_storage, "hdus", lambda hdul: pytest.fail("the whole file was read"))
        assert FitsArray.from_paths([plain]).labels() == [str(plain)]


def test_a_file_that_changes_is_looked_at_again(tmp_path: Path) -> None:
    path = tmp_path / "a.fits"
    fits.HDUList([_primary(), _chip(1)]).writeto(path)
    assert len(FitsArray.from_paths([path])) == 1
    fits.HDUList([_primary(), _chip(1), _chip(2)]).writeto(path, overwrite=True)
    assert len(FitsArray.from_paths([path])) == 2


# ----- the primary header -------------------------------------------------------------------------


def test_keywords_of_the_primary_header(tmp_path: Path) -> None:
    """As in IRAF 2.18.1: with INHERIT = T, what the extension does not say itself, and no history."""
    path = tmp_path / "a.fits"
    fits.HDUList([_primary(GAIN=9.0), _chip(1, "im1", GAIN=1.5), _chip(2, "im2", inherit=False),
                  _chip(3, "im3", inherit=None)]).writeto(path)
    images = FitsArray.from_paths([path])
    table = images.hselect(["EXPTIME", "GAIN"])
    assert table["value"].tolist() == [30.0, 1.5, None, None, None, None]
    for header in (images[0].pure_header(), images[0].ccd().meta):
        assert (header["OBJECT"], header["EXTNAME"], header.comments["OBJECT"]) == ("M42", "im1", "of the exposure")
        assert "INHERIT" not in header and "HISTORY" not in header and "NAXIS" not in header
    assert "OBJECT" not in images[1].pure_header()
    fits.HDUList([fits.PrimaryHDU(np.ones(SHAPE), _primary().header), _chip(1)]).writeto(path, overwrite=True)
    assert "OBJECT" not in FitsArray.from_paths([path])[1].pure_header()  # that header is of the first image


@pytest.mark.parametrize("operation", ["hedit", "bin"])
def test_the_primary_header_belongs_to_all_images(mosaic: Path, operation: str) -> None:
    before = _parts(mosaic)
    image = Fits.from_path(mosaic, hdu=3)
    if operation == "hedit":
        image.hedit(["OBSERVER", "FILTER"], ["A. Reader", "R"])
    else:
        image.bin(2)
    header = fits.getheader(mosaic, 3)
    assert header["INHERIT"] is True and "OBJECT" not in header and "EXPTIME" not in header
    assert header["EXTNAME"] == "im2" and header.comments["EXTNAME"] == "the CCD"
    assert ("FILTER" in header) is (operation == "hedit")
    assert image.pure_header()["OBJECT"] == "M42" and image.history()[-1].startswith(operation)
    after = _parts(mosaic)
    assert [one == other for one, other in zip(before, after, strict=True)] == [True, True, True, False, True]
    # Without a keyword that the others have, it has to have all of them itself.
    image.hedit("FILTER", delete=True)
    header, kept = fits.getheader(mosaic, 3), image.pure_header()
    assert header["INHERIT"] is False and header["OBJECT"] == "M42" and header["EXPTIME"] == 30
    assert "FILTER" not in header and "FILTER" not in kept and kept["DATE-OBS"] == "2026-12-01T20:00:00"
    assert _parts(mosaic)[:3] == before[:3] and Fits.from_path(mosaic, hdu=1).pure_header()["FILTER"] == "V"


# ----- in place -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["m.fits", "m.fits.gz", "m.fits.bz2"])
def test_only_this_image_changes(mosaic: Path, tmp_path: Path, name: str) -> None:
    pack: Callable[[bytes], bytes] = {"gz": gzip.compress, "bz2": bz2.compress}.get(name[-3:].strip("."), bytes)
    path = tmp_path / name
    path.write_bytes(pack(mosaic.read_bytes()))
    path.chmod(0o640)
    image = Fits.from_path(path, hdu="im2").imarith(2, "*")
    assert image.data()[0, 0] == 400 and image.label == f"{path}[3]"
    plain = tmp_path / "plain.fits"
    content = path.read_bytes()
    plain.write_bytes(gzip.decompress(content) if name.endswith("gz") else bz2.decompress(content)
                      if name.endswith("bz2") else content)
    before, after = _parts(mosaic), _parts(plain)
    assert [one == other for one, other in zip(before, after, strict=True)] == [True, True, True, False, True]
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o640
    with fits.open(plain, checksum=True) as hdul:
        assert [item.name for item in hdul] == ["PRIMARY", "im1", "LOG", "im2", "im3"]
        hdul.verify("exception")


def test_an_image_in_the_primary_hdu(tmp_path: Path) -> None:
    path = tmp_path / "a.fits"
    fits.HDUList([fits.PrimaryHDU(np.full(SHAPE, 7, np.int16), _primary().header), _chip(1, "im1"),
                  _table()]).writeto(path)
    before = _parts(path)
    first, second = FitsArray.from_paths([path])
    assert (first.label, second.label) == (f"{path}[0]", f"{path}[1]")
    first.crop(0, 0, 5, 4)
    assert first.data().shape == (4, 5) and first.pure_header()["OBJECT"] == "M42"
    assert _parts(path)[1:] == before[1:] and fits.getheader(path)["EXTEND"] is True
    second.crop(0, 0, 3, 2)
    assert second.data().shape == (2, 3) and first.data().shape == (4, 5) and _parts(path)[2] == before[2]


def test_the_only_image_stays_where_it_is(tmp_path: Path) -> None:
    """A table or a primary header beside the image was lost before, or the operation refused."""
    path = tmp_path / "one.fits"
    fits.HDUList([_primary(), _chip(100, "im1"), _table()]).writeto(path)
    before = _parts(path)
    image = Fits.from_path(path).bin(2)
    after = _parts(path)
    assert image.data().shape == (6, 8) and image.label == str(path)
    assert (after[0], after[2]) == (before[0], before[2]) and fits.getheader(path, 1)["EXTNAME"] == "im1"


def test_images_compressed_as_by_fpack(tmp_path: Path) -> None:
    path, chips = tmp_path / "m.fits.fz", [_chip(100, "im1"), _chip(200, "im2")]
    packed = [fits.CompImageHDU(chip.data, chip.header, compression_type="RICE_1") for chip in chips]
    fits.HDUList([_primary(), *packed]).writeto(path)
    before = _parts(path)
    first, second = FitsArray.from_paths([path])
    second.imarith(0.3, "*")
    assert second.data()[0, 1] == np.float32(np.float32(201) * np.float32(0.3))  # without loss
    assert _parts(path)[:2] == before[:2] and first.data()[0, 0] == 100
    with fits.open(path) as hdul:
        assert all(isinstance(item, fits.CompImageHDU) for item in hdul[1:])
        assert [item.header["EXTNAME"] for item in hdul[1:]] == ["im1", "im2"]
    second.hedit("OBSERVER", "me")
    assert second.pure_header()["OBSERVER"] == "me" and second.pure_header()["OBJECT"] == "M42"
    copies = FitsArray.from_paths([path]).imarith(1, "+", save_to=tmp_path / "out")
    assert [round(float(image.data()[0, 0]), 3) for image in copies] == [101, 61] and "m.fits.fz[2]" in copies[1].label


def _masked(image: Fits, value: float) -> Fits:
    """Change ``image`` with one that has a mask and an uncertainty."""
    other = Fits(ccd=CCDData(np.full(SHAPE, value, np.float32), unit="adu", mask=np.eye(*SHAPE, dtype=bool),
                             uncertainty=StdDevUncertainty(np.full(SHAPE, 2.0, np.float32))))
    return image.imarith(other, "+")


def test_a_new_mask_goes_to_the_end(mosaic: Path) -> None:
    images = FitsArray.from_paths([mosaic])
    _masked(images[1], 1)
    assert images.labels() == [f"{mosaic}[{hdu}]" for hdu in (1, 3, 4)] == FitsArray.from_paths([mosaic]).labels()
    with fits.open(mosaic) as hdul:
        assert [(item.name, item.ver) for item in hdul] == [
            ("PRIMARY", 1), ("im1", 1), ("LOG", 1), ("im2", 2), ("im3", 1), ("MASK", 2), ("UNCERT", 2)]
    ccds = FitsArray.from_paths([mosaic]).ccd()
    assert [ccd.mask is None for ccd in ccds] == [ccd.uncertainty is None for ccd in ccds] == [True, False, True]
    assert ccds[1].mask.sum() == 12 and ccds[1].uncertainty.array[0, 0] == 2
    _masked(images[0], 1)
    _masked(images[1], 1)  # the one it has is replaced
    with fits.open(mosaic) as hdul:
        assert [(item.name, item.ver) for item in hdul][-4:] == [("MASK", 2), ("UNCERT", 2), ("MASK", 3), ("UNCERT", 3)]
    ccds = FitsArray.from_paths([mosaic]).ccd()
    assert [None if ccd.uncertainty is None else round(float(ccd.uncertainty.array[0, 0]), 3) for ccd in ccds] == [
        2, round(8 ** 0.5, 3), None]


def test_a_mask_that_goes_leaves_the_numbers(mosaic: Path) -> None:
    images = FitsArray.from_paths([mosaic])
    _masked(images[0], 1)
    _masked(images[2], 1)
    without = CCDData(np.zeros((3, 4), np.int16), unit="adu")
    _extensions.rewrite(mosaic, {1: lambda: without})
    with fits.open(mosaic) as hdul:
        assert [item.name for item in hdul[5:]] == ["MASK", "UNCERT"] * 2
        assert [item.header["NAXIS"] for item in hdul[5:]] == [0, 0, 2, 2]
    ccds = FitsArray.from_paths([mosaic]).ccd()
    assert ccds[0].mask is None and ccds[0].uncertainty is None and ccds[2].mask.sum() == 12
    assert ccds[1].mask is None


def test_a_mask_whose_image_is_not_known(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "a.fits"
    mask = fits.ImageHDU(np.ones(SHAPE, np.uint8), name="MASK")
    fits.HDUList([_primary(), _chip(1, "im1"), _chip(2, "im2"), mask]).writeto(path)
    _masked(Fits.from_path(path, hdu=2), 1)
    assert "which image each MASK extension belongs to is not clear" in caplog.text
    caplog.clear()
    ccd = Fits.from_path(path, hdu=2).ccd()
    assert ccd.mask is not None and ccd.mask.sum() == 12 and not caplog.text
    assert np.all(fits.getdata(path, 3))  # not touched


@pytest.mark.parametrize("workers", [1, 3])
def test_several_images_of_a_file_together(mosaic: Path, workers: int, monkeypatch: pytest.MonkeyPatch) -> None:
    before, written = _parts(mosaic), []
    rewrite = _extensions.rewrite
    monkeypatch.setattr(_extensions, "rewrite", lambda path, *rest: (written.append(path), rewrite(path, *rest)))
    plain = Fits.from_data_header(np.full(SHAPE, 50.0)).save(mosaic.parent / "plain.fits")
    memory = Fits.from_data_header(np.full(SHAPE, 60.0))
    images = FitsArray([*FitsArray.from_paths([mosaic]), plain, memory], workers=workers)
    assert images.imarith(2, "*") is images
    assert [image.data()[0, 0] for image in images] == [200, 400, 600, 100, 120]
    assert sorted(written) == sorted([mosaic, plain.path])  # once each
    after = _parts(mosaic)
    assert [one == other for one, other in zip(before, after, strict=True)] == [True, False, True, False, False]
    assert not [path for path in mosaic.parent.iterdir() if path.name.startswith(".")]
    images[:3].shift_time(30, "s")
    assert images[:3].hselect("MY-DATE")["value"].tolist() == ["2026-12-01T20:00:30.000"] * 3


@pytest.mark.parametrize("workers", [1, 2])
def test_headers_of_several_images_of_a_file(mosaic: Path, workers: int) -> None:
    before = _parts(mosaic)
    images = FitsArray.from_paths([mosaic], workers=workers)
    images.hedit(["OBSERVER", "FILTER"], ["me", "R"])
    assert images.hselect(["OBSERVER", "FILTER"])["value"].tolist() == ["me", "R"] * 3
    after = _parts(mosaic)
    assert [one == other for one, other in zip(before, after, strict=True)] == [True, False, True, False, False]
    assert [image.data()[0, 0] for image in images] == [100, 200, 300]
    images.hedit([f"KEY{number}" for number in range(80)], 1)  # more than there is room for
    long = _parts(mosaic)
    assert (long[0], long[2]) == (before[0], before[2]) and len(long[1]) > len(before[1])
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # astropy warns about a wrong checksum
        with fits.open(mosaic, checksum=True) as hdul:
            assert ["KEY79" in item.header for item in hdul] == [False, True, False, True, True]
    assert [image.data()[0, 0] for image in images] == [100, 200, 300]
    copies = images.hedit("FILTER", delete=True, save_to=mosaic.parent / "out")
    assert copies.hselect(["FILTER", "OBJECT"])["value"].tolist() == [None, "M42"] * 3
    assert images.hselect("FILTER")["value"].tolist() == ["R"] * 3


def test_an_error_changes_no_image_of_the_file(mosaic: Path) -> None:
    before = hashlib.sha256(mosaic.read_bytes()).digest()
    images = FitsArray.from_paths([mosaic], workers=1)
    others = FitsArray([Fits.from_data_header(np.ones(shape)) for shape in (SHAPE, SHAPE, (3, 3))])
    with pytest.raises(Exception, match="shape|size"):
        images.imarith(others, "+")
    assert hashlib.sha256(mosaic.read_bytes()).digest() == before
    assert [path.name for path in mosaic.parent.iterdir()] == ["mosaic.fits"]
    with pytest.raises(ValueError, match=r"images changed in place repeat: .*mosaic.fits\[1\]"):
        FitsArray([images[0], Fits.from_path(mosaic, hdu="im1")]).bin(2)


def test_one_image_of_a_file_corrects_another(mosaic: Path) -> None:
    images = FitsArray.from_paths([mosaic], workers=1)
    images[1:].zero_correction(images[0])
    assert [image.data()[0, 0] for image in images] == [100, 100, 200]
    with pytest.raises(ValueError, match="is one of the images"):
        images.zero_correction(Fits.from_path(mosaic, hdu=1), force=True)


# ----- copies -------------------------------------------------------------------------------------


@pytest.mark.parametrize("workers", [1, 2])
def test_copies_are_as_given(mosaic: Path, tmp_path: Path, workers: int) -> None:
    before = _parts(mosaic)
    images = FitsArray.from_paths([mosaic], workers=workers)
    copies = images.imarith(2, "*", save_to=tmp_path / "out")
    path = tmp_path / "out" / "mosaic.fits"
    assert copies.labels() == [f"{path}[{hdu}]" for hdu in (1, 2, 3)] and copies.files() == [path] * 3
    assert [image.data()[0, 0] for image in copies] == [200, 400, 600] and _parts(mosaic) == before
    with fits.open(path, checksum=True) as hdul:
        assert [item.name for item in hdul] == ["PRIMARY", "im1", "im2", "im3"]  # the images only
        assert all(item.header["INHERIT"] and "OBJECT" not in item.header for item in hdul[1:])
    assert _parts(path)[0] == before[0] and copies[2].pure_header()["OBJECT"] == "M42"
    assert [entry.name for entry in (tmp_path / "out").iterdir()] == ["mosaic.fits"]
    with pytest.raises(FileExistsError, match="mosaic.fits"):
        images.bin(2, save_to=tmp_path / "out")


def test_copies_of_some_images(mosaic: Path, tmp_path: Path) -> None:
    images = FitsArray.from_paths([mosaic], workers=1)
    copies = images[[2, 0]].bin(2, save_to=tmp_path / "two")
    path = tmp_path / "two" / "mosaic.fits"
    assert copies.labels() == [f"{path}[2]", f"{path}[1]"]  # in the order of the file there
    assert copies.hselect("EXTNAME")["value"].tolist() == ["im3", "im1"]
    one = images[1].bin(2, save_to=tmp_path / "one")
    many = images[1:2].bin(2, save_to=tmp_path / "many")[0]
    for copy in (one, many):
        assert copy.label == str(copy.path) and copy.path is not None and copy.path.name == "mosaic.fits"
        assert copy.pure_header()["EXTNAME"] == "im2" and copy.pure_header()["OBJECT"] == "M42"
        assert _value(copy.path, 1) == 200.5  # the mean of four pixels


def test_a_copy_of_the_only_image_keeps_the_primary_header(tmp_path: Path) -> None:
    path = tmp_path / "one.fits"
    fits.HDUList([_primary(), _chip(100, "im1"), _table()]).writeto(path)
    many = FitsArray.from_paths([path]).imarith(1, "+", save_to=tmp_path / "many")
    one = Fits.from_path(path).imarith(1, "+", save_to=tmp_path / "one")
    for copy in (many[0], one):
        assert copy.path is not None and copy.label == str(copy.path) and copy.data()[0, 0] == 101
        assert _parts(copy.path)[0] == _parts(path)[0] and len(_parts(copy.path)) == 2


def test_results_in_memory_are_saved_as_given(mosaic: Path, tmp_path: Path) -> None:
    images = FitsArray.from_paths([mosaic], workers=1) * 2
    assert images.files() == [None] * 3
    saved = images.save(tmp_path / "out")
    assert saved.hselect("EXTNAME")["value"].tolist() == ["im1", "im2", "im3"]
    assert [image.data()[0, 0] for image in saved] == [200, 400, 600]
    mosaic.unlink()  # the images know enough
    again = images.save(tmp_path / "again")
    assert again.hselect(["EXTNAME", "OBJECT"])["value"].tolist() == ["im1", "M42", "im2", "M42", "im3", "M42"]
    assert images[1].save(tmp_path / "plain.fits").label == str(tmp_path / "plain.fits")
    header = fits.getheader(tmp_path / "plain.fits")
    assert "EXTNAME" not in header and header["OBJECT"] == "M42"


def test_results_too_large_for_the_memory(mosaic: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("myraflib.temp.fits_in_memory", lambda estimate: False)
    images = FitsArray.from_paths([mosaic], workers=1) + 1
    assert [path.name for path in images.files() if path] == [f"0000{n + 1}_mosaic_{hdu}.fits"
                                                              for n, hdu in enumerate((1, 3, 4))]
    assert images.save(tmp_path / "out").hselect("EXTNAME")["value"].tolist() == ["im1", "im2", "im3"]


def test_files_with_the_same_name(mosaic: Path, tmp_path: Path) -> None:
    (tmp_path / "b").mkdir()
    shutil.copy(mosaic, tmp_path / "b")
    first, second = FitsArray.from_paths([mosaic]), FitsArray.from_paths([tmp_path / "b" / "mosaic.fits"])
    for images in (FitsArray([first[0], second[1]]), FitsArray([first[0], first[0]])):
        with pytest.raises(ValueError, match="output file names repeat: mosaic.fits"):
            images.bin(2, save_to=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_copy_does_not_replace_the_file_it_is_made_from(mosaic: Path, tmp_path: Path) -> None:
    before = mosaic.read_bytes()
    some = FitsArray.from_paths([mosaic], workers=1)[:1]
    with pytest.raises(ValueError, match="mosaic.fits: a copy would replace the file itself"):
        replace_files(mosaic.parent, lambda folder: some.bin(2, save_to=folder), some)
    assert mosaic.read_bytes() == before
    saved = (some * 2).save(mosaic.parent, overwrite=True)  # into its own file: the others stay
    assert saved.labels() == [f"{mosaic}[1]"] and [_value(mosaic, hdu) for hdu in (1, 3, 4)] == [200, 200, 300]
    out = tmp_path / "out"
    some.bin(2, save_to=out)
    made = replace_files(out, lambda folder: FitsArray.from_paths([mosaic]).bin(4, save_to=folder))
    assert made.labels() == [f"{out / 'mosaic.fits'}[{hdu}]" for hdu in (1, 2, 3)] and made[2].data().shape == (3, 4)


def test_masks_in_copies(mosaic: Path, tmp_path: Path) -> None:
    images = FitsArray.from_paths([mosaic], workers=1)
    _masked(images[0], 1)
    _masked(images[2], 2)
    copies = images.imarith(1, "+", save_to=tmp_path / "out")
    assert [ccd.mask is None for ccd in copies.ccd()] == [False, True, False]
    assert [ccd.mask.sum() for ccd in copies.ccd() if ccd.mask is not None] == [12, 12]
    one = images[2].bin(2, save_to=tmp_path / "one")
    assert one.ccd().mask is not None and one.ccd().uncertainty is not None


# ----- tables of distortions ----------------------------------------------------------------------


def _distorted(count: int, folder: Path) -> Path:
    """A file with ``count`` images, each with its own lookup tables for the distortion."""
    items: list[Any] = [_primary()]
    tables = []
    for number in range(1, count + 1):
        chip = _chip(100 * number, "SCI", EXTVER=number)
        chip.header.update({"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 10.0, "CRVAL2": 20.0, "CRPIX1": 8.0,
                            "CRPIX2": 6.0, "CD1_1": -1e-3, "CD1_2": 0.0, "CD2_1": 0.0, "CD2_2": 1e-3,
                            "CPDIS1": "LOOKUP", "CPDIS2": "LOOKUP"})
        for axis in (1, 2):
            for record in (f"EXTVER: {2 * number - 2 + axis}", "NAXES: 2", "AXIS.1: 1", "AXIS.2: 2"):
                chip.header.append((f"DP{axis}", record), end=True)
            ramp = number / 2 + np.tile(np.arange(4, dtype=np.float32), (3, 1)) / 10
            table = fits.ImageHDU(ramp.astype(np.float32), name="WCSDVARR", ver=2 * number - 2 + axis)
            table.header.update({"CRPIX1": 0.0, "CRPIX2": 0.0, "CRVAL1": 0.0, "CRVAL2": 0.0, "CDELT1": 5.0,
                                 "CDELT2": 5.0})
            tables.append(table)
        items.append(chip)
    path = folder / "distorted.fits"
    fits.HDUList([*items, *tables]).writeto(path)
    return path


def _shift(image: Fits, x: float, y: float) -> float:
    """Return by how much the table of an image moves a position in x."""
    return round(float(image.ccd().wcs.p4_pix2foc([[x, y]], 0)[0, 0]) - x, 4)


def test_each_image_keeps_its_table_of_distortions(tmp_path: Path) -> None:
    def shifts(images: FitsArray) -> list[float]:
        return [_shift(image, 6, 6) for image in images]

    path = _distorted(3, tmp_path)
    images, before = FitsArray.from_paths([path], workers=1), _parts(path)
    first = shifts(images)
    assert len(images) == 3 and np.allclose(np.diff(first), 0.5)
    images[1].imarith(2, "*")
    assert shifts(FitsArray.from_paths([path])) == first and len(_parts(path)) == 10
    assert [one == other for one, other in zip(before, _parts(path), strict=True)] == [True, True, False] + [True] * 7
    copies = images[1:].imarith(1, "+", save_to=tmp_path / "out")
    assert shifts(copies) == first[1:] == shifts(FitsArray.from_paths([tmp_path / "out" / path.name]))
    images[2].crop(2, 2, 10, 9)  # its tables change with it, so the file gets new ones; the others keep theirs
    assert images[2].data().shape == (9, 10) and _shift(images[2], 4, 4) == first[2] != _shift(images[2], 6, 6)
    assert shifts(FitsArray.from_paths([path]))[:2] == first[:2] and _parts(path)[4:10] == before[4:10]


# ----- commands -----------------------------------------------------------------------------------


def _run(capsys: pytest.CaptureFixture[str], *argv: object) -> tuple[int, str, str]:
    code = myrafcli.main([str(argument) for argument in argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_commands_take_every_image(mosaic: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(capsys, "stat", mosaic, "--format", "json")
    rows = json.loads(out)["rows"]
    assert code == 0 and [(row["image"], row["min"]) for row in rows] == [
        (f"{mosaic}[1]", 100), (f"{mosaic}[3]", 200), (f"{mosaic}[4]", 300)]
    code, out, err = _run(capsys, "stat", f"{mosaic}[3]", mosaic, f"{mosaic}[im1]", "--format", "json")
    assert code == 0 and [row["min"] for row in json.loads(out)["rows"]] == [200, 100, 300]
    assert "left out 2 image(s) that were given more than once" in err


def test_commands_change_and_copy(mosaic: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = _run(capsys, "arith", f"{mosaic}[im2]", "add", "5")
    assert code == 0 and "changed 1 image(s) in place" in err
    assert [_value(mosaic, hdu) for hdu in (1, 3, 4)] == [100, 205, 300]
    code, _, err = _run(capsys, "arith", mosaic, "sub", f"{mosaic}[1]", "-o", tmp_path / "out")
    assert code == 0 and "wrote 3 image(s) to" in err
    assert [_value(tmp_path / "out" / "mosaic.fits", hdu) for hdu in (1, 2, 3)] == [0, 105, 200]
    code, _, err = _run(capsys, "arith", f"{mosaic}[1]", "sub", "1", "-o", mosaic.parent, "--overwrite")
    assert code == 1 and "a copy would replace the file itself" in err
    code, _, err = _run(capsys, "ccdproc", f"{mosaic}[3]", "--zero", f"{mosaic}[1]", "-o", tmp_path / "zero")
    assert code == 0 and "3 images" not in err and _value(tmp_path / "zero" / "mosaic.fits", 1) == 105
    code, _, err = _run(capsys, "ccdproc", f"{mosaic}[3]", "--zero", f"{mosaic.parent}/no.fits[1]")
    assert code == 1 and "no such file: " in err and "no.fits[1]" in err
