"""Writing images as other kinds of files (issue #180): ``FitsArray.save(save_as=...)``. ADV is in ``test_adv``."""

import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.nddata import StdDevUncertainty
from astropy.time import Time
from astropy.wcs import WCS

from myraflib import _convert, _planes, _readers, choices
from myraflib.errors import Cancelled, FileFormatError, ShapeMismatchError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray

SIZE = (30, 41)
SKY = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 83.0, "CRVAL2": -2.5, "CRPIX1": 20.0, "CRPIX2": 15.0,
       "CD1_1": -1e-4, "CD1_2": 2e-6, "CD2_1": 2e-6, "CD2_2": 1e-4}


def _header(number: int, **cards: Any) -> fits.Header:
    header = fits.Header()
    header["DATE-OBS"] = (f"2026-12-09T21:30:{2 * number:02d}.500", "[UT] start")
    header["EXPTIME"] = (1.5, "[s] exposure")
    header["OBJECT"], header["FILTER"] = "M 1", "V"
    header["CCD-TEMP"] = (-20 - number / 10, "[C]")
    header["LONG"] = "x" * 100
    header["HISTORY"] = "taken"
    header["HISTORY"] = f"as number {number}"
    header["COMMENT"] = "the same in all"
    header.update(cards)
    return header


def _pixels(number: int, kind: Any = np.uint16) -> Any:
    return np.random.default_rng(number).integers(0, 65000, SIZE).astype(kind)


@pytest.fixture
def images(tmp_path: Path) -> FitsArray:
    """Three images in files, with a WCS; the second has a keyword of its own."""
    for number in range(3):
        header = _header(number, **SKY, **({"ONLY": True} if number == 1 else {}))
        fits.PrimaryHDU(_pixels(number), header).writeto(tmp_path / f"im{number}.fits")
    return FitsArray.from_pattern(tmp_path / "im?.fits")


def _cards(image: Fits, *without: str) -> list[tuple[str, Any, str]]:
    """Return the cards of an image, sorted, without what a reader adds to the history."""
    return sorted((card.keyword, str(card.value), card.comment) for card in image.pure_header().cards
                  if "MYRaf: " not in str(card.value) and card.keyword not in without)


def _same(old: FitsArray, new: FitsArray, *without: str) -> None:
    for one, other in zip(old, new, strict=True):
        np.testing.assert_array_equal(one.data(), other.data())
        assert _cards(one, *without) == _cards(other, *without)


# ----- single files, and one file --------------------------------------------------------------------


@pytest.fixture
def mosaic(tmp_path: Path) -> Path:
    hdus = [fits.PrimaryHDU(header=fits.Header({"OBSERVER": "A. Reader"}))]
    hdus += [fits.ImageHDU(_pixels(number), fits.Header({"INHERIT": True}), name=f"im{number}") for number in (1, 2)]
    fits.HDUList(hdus).writeto(tmp_path / "mosaic.fits")
    return tmp_path / "mosaic.fits"


def test_single_files_are_named_as_by_mscsplit(mosaic: Path, images: FitsArray, tmp_path: Path) -> None:
    both = FitsArray([*FitsArray.from_paths([mosaic]), images[0]])
    saved = both.save(tmp_path / "out", save_as="single")
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["im0.fits", "mosaic_1.fits", "mosaic_2.fits"]
    for old, new in zip(both, saved, strict=True):
        assert new.path is not None and new.path.parent == tmp_path / "out"
        with fits.open(new.path) as hdul:
            assert len(hdul) == 1 and "EXTNAME" not in hdul[0].header
        np.testing.assert_array_equal(old.data(), new.data())
    assert saved[0].pure_header()["OBSERVER"] == "A. Reader"
    with pytest.raises(FileExistsError):
        both.save(tmp_path / "out", save_as="single")
    both.save(tmp_path / "out", save_as="single", overwrite=True)


def test_single_files_with_one_name_are_refused(mosaic: Path, tmp_path: Path) -> None:
    Fits.from_data_header(_pixels(1)).save(tmp_path / "mosaic_2.fits")
    with pytest.raises(ValueError, match="mosaic_2.fits"):
        FitsArray.from_paths([mosaic, tmp_path / "mosaic_2.fits"]).save(tmp_path / "out", save_as="single")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("ending", ["", ".fits.gz", ".fits.fz"])
def test_one_file(images: FitsArray, tmp_path: Path, ending: str) -> None:
    images[1]._loaded().mask = images[1].data() > 60000
    images[2]._loaded().uncertainty = StdDevUncertainty(np.sqrt(images[2].data()), unit=u.adu)
    saved = images.save(tmp_path / f"all{ending}", save_as="multi")
    path = tmp_path / (f"all{ending}" if ending else "all.fits")
    assert [image.label for image in saved] == [f"{path}[{number}]" for number in (1, 2, 3)]
    _same(images, saved, "EXTNAME", "EXTVER")
    assert saved.hselect("EXTNAME")["value"].tolist() == ["im0", "im1", "im2"]
    assert saved[0].ccd().mask is None and saved[0].ccd().uncertainty is None
    np.testing.assert_array_equal(saved[1].ccd().mask, images[1].ccd().mask)
    np.testing.assert_allclose(saved[2].ccd().uncertainty.array, images[2].ccd().uncertainty.array, rtol=1e-6)


def test_one_file_keeps_the_names_of_extensions(mosaic: Path, images: FitsArray, tmp_path: Path) -> None:
    parts = FitsArray.from_paths([mosaic])
    assert parts.save(tmp_path / "a", save_as="multi").hselect("EXTNAME")["value"].tolist() == ["IM1", "IM2"]
    mixed = FitsArray([*parts, images[0]]).save(tmp_path / "b", save_as="multi")
    assert mixed.hselect("EXTNAME")["value"].tolist() == ["mosaic_1", "mosaic_2", "im0"]


def test_an_image_called_mask(tmp_path: Path) -> None:
    """MASK is the name of MYRaf's masks: an image with it would be one of the image before."""
    Fits.from_data_header(_pixels(1)).save(tmp_path / "MASK.fits")
    saved = FitsArray.from_paths([tmp_path / "MASK.fits"]).save(tmp_path / "all", save_as="multi")
    assert len(FitsArray.from_paths([tmp_path / "all.fits"])) == 1
    np.testing.assert_array_equal(saved[0].data(), _pixels(1))
    Fits.from_data_header(_pixels(2)).save(tmp_path / "first.fits")
    FitsArray.from_paths([tmp_path / "first.fits", tmp_path / "MASK.fits"]).save(tmp_path / "two", save_as="multi")
    first, second = FitsArray.from_paths([tmp_path / "two.fits"])
    assert first.ccd().mask is None
    np.testing.assert_array_equal(second.data(), _pixels(1))


# ----- cubes ------------------------------------------------------------------------------------------


def test_cube(images: FitsArray, tmp_path: Path) -> None:
    path = images.save(tmp_path / "cube", save_as="cube")
    assert path == tmp_path / "cube.fits"
    with fits.open(path) as hdul:
        hdul.verify("exception")
        header, table = hdul[0].header, hdul["PLANES"]
        assert hdul[0].data.shape == (3, *SIZE) and hdul[0].data.dtype == np.uint16
        np.testing.assert_array_equal(hdul[0].data, [_pixels(number) for number in range(3)])
        assert table.data["IMAGE"].tolist() == ["im0.fits", "im1.fits", "im2.fits"]
        assert table.data["CCD-TEMP"].tolist() == [-20.0, -20.1, -20.2] and table.header["TCOMM3"] == "[C]"
        assert table.data["DATE-OBS"][2] == "2026-12-09T21:30:04.500"
        assert "ONLY" in str(table.data["CARDS"][1]) and "ONLY" not in str(table.data["CARDS"][0])
    assert {"OBJECT", "FILTER", "EXPTIME", "LONG", "CRVAL1"} <= set(header)  # what all images say alike
    assert not {"CCD-TEMP", "ONLY", "HISTORY"} & set(header) and header["COMMENT"][0] == "the same in all"
    assert path.stat().st_size % 2880 == 0


def test_images_come_back_from_a_cube(images: FitsArray, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = images.save(tmp_path / "cube.fits.gz", save_as="cube")
    _same(images, FitsArray.from_cube(path))
    assert not [record for record in caplog.records if record.levelname == "WARNING"]


def test_the_time_axis(images: FitsArray, tmp_path: Path) -> None:
    """Other programs can tell the time from the axis: the middle of pixel 1 is one second after the start."""
    header = fits.getheader(images.save(tmp_path / "cube", save_as="cube"))
    assert (header["CTYPE3"], header["CUNIT3"], header["CD3_3"], header["CRPIX3"]) == ("TIME", "s", 2.0, 0.5)
    assert header["DATEREF"] == header["DATE-OBS"] == "2026-12-09T21:30:00.500"
    assert WCS(header).wcs_pix2world([[0, 0, 0]], 0)[0][2] == 1.0
    planes = _planes.Planes(header, 3)  # without the table
    assert planes.starts is not None and not planes.notes
    assert [_planes.text(time, "utc")[-6:] for time in planes.starts] == ["00.500", "02.500", "04.500"]


def test_a_time_axis_from_another_zero(tmp_path: Path) -> None:
    """Images that count from ``MJDREF`` still do in a cube: a second reference would give wrong times."""
    zero = 60000.0
    images = FitsArray([Fits.from_data_header(_pixels(n), _header(n, MJDREF=zero)) for n in range(3)])
    path = images.save(tmp_path / "cube", save_as="cube")
    header = fits.getheader(path)
    assert header["CRVAL3"] == pytest.approx((Time("2026-12-09T21:30:00.500").mjd - zero) * 86400, abs=1e-4)
    assert "DATEREF" not in header and FitsArray.from_cube(path)[0].pure_header()["MJDREF"] == zero
    starts = _planes.Planes(header, 3).starts
    assert starts is not None and abs(starts[2] - Time("2026-12-09T21:30:04.500")).to_value(u.s) < 1e-3


def test_unequal_times_are_only_in_the_table(tmp_path: Path) -> None:
    dates = ["2026-12-09T21:30:00", "2026-12-09T21:30:01", "2026-12-09T21:33:00"]
    images = FitsArray([Fits.from_data_header(_pixels(n), _header(n, **{"DATE-OBS": date}))
                        for n, date in enumerate(dates)])
    path = images.save(tmp_path / "cube", save_as="cube")
    assert not {"CTYPE3", "DATEREF", "CDELT3", "CDELT1"} & set(fits.getheader(path))
    assert [header["DATE-OBS"] for header in FitsArray.from_cube(path).pure_header()] == dates


def test_images_without_a_wcs_and_without_a_time(tmp_path: Path) -> None:
    images = FitsArray([Fits.from_data_header(_pixels(n), _header(n)) for n in range(3)])
    images[1]._loaded().meta.remove("DATE-OBS")
    path = images.save(tmp_path / "cube", save_as="cube")
    header = fits.getheader(path)
    assert header["DATE-OBS"] == "2026-12-09T21:30:00.500" and "CTYPE3" not in header
    back = FitsArray.from_cube(path)
    _same(images, back)
    assert "DATE-OBS" not in back[1].pure_header()  # that of the cube is not this image's


def test_an_axis_without_a_sky(tmp_path: Path) -> None:
    """IRAF warns of a third axis when the first two have no steps, so they get one; the images do not."""
    images = FitsArray([Fits.from_data_header(_pixels(n), _header(n)) for n in range(3)])
    path = images.save(tmp_path / "cube", save_as="cube")
    header = fits.getheader(path)
    assert (header["CDELT1"], header["CDELT2"], header["CDELT3"]) == (1.0, 1.0, 2.0)
    _same(images, FitsArray.from_cube(path))


def test_different_places_on_the_sky(tmp_path: Path) -> None:
    """A WCS goes into the table as a whole: a part of it in the header would be a wrong one."""
    images = FitsArray([Fits.from_data_header(_pixels(n), _header(n, **SKY | {"CRPIX1": 20.0 + n})) for n in range(3)])
    path = images.save(tmp_path / "cube", save_as="cube")
    assert not {"CTYPE1", "CRVAL1", "CD1_1", "CRPIX1"} & set(fits.getheader(path))
    assert [header["CRPIX1"] for header in FitsArray.from_cube(path).pure_header()] == [20.0, 21.0, 22.0]


def test_wavelengths_go_out_and_in(tmp_path: Path) -> None:
    cube = fits.PrimaryHDU(np.stack([_pixels(n, np.float32) / 7 for n in range(4)]), fits.Header(SKY | {
        "CTYPE3": "WAVE", "CUNIT3": "Angstrom", "CRVAL3": 5000.0, "CRPIX3": 1.0, "CD3_3": 2.5,
        "DATE-OBS": "2026-12-09T21:30:00", "WCSDIM": 3}))
    cube.writeto(tmp_path / "wave.fits")
    planes = FitsArray.from_cube(tmp_path / "wave.fits")
    path = planes.save(tmp_path / "again", save_as="cube")
    header = fits.getheader(path)
    assert {key: header[key] for key in ("CTYPE3", "CUNIT3", "CRVAL3", "CRPIX3", "CD3_3")} == {
        "CTYPE3": "WAVE", "CUNIT3": "Angstrom", "CRVAL3": 5000.0, "CRPIX3": 1.0, "CD3_3": 2.5}
    assert not {"WAVE", "WAXMAP01", "WCSDIM"} & set(header) and header["BITPIX"] == -32
    _same(planes, FitsArray.from_cube(path))
    some = planes[[0, 1, 3]].save(tmp_path / "some", save_as="cube")  # not at equal steps any more
    assert "CTYPE3" not in fits.getheader(some)
    assert FitsArray.from_cube(some).hselect("WAVE")["value"].tolist() == [5000.0, 5002.5, 5007.5]


def test_the_time_given_counts_more_than_the_table(images: FitsArray, tmp_path: Path) -> None:
    path = images.save(tmp_path / "cube", save_as="cube")
    later = FitsArray.from_cube(path, start_time="2026-12-10T00:00:00").pure_header()
    assert [header["DATE-OBS"][-12:] for header in later] == ["00:00:00.000", "00:00:02.000", "00:00:04.000"]
    assert later[1]["CCD-TEMP"] == -20.1 and later[1]["ONLY"] is True
    slower = FitsArray.from_cube(path, step=60.0).pure_header()
    assert [header["DATE-OBS"][-12:] for header in slower] == ["21:30:00.500", "21:31:00.500", "21:32:00.500"]


def test_images_of_one_moment(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The table knows the exposure of each, but not the time from one to the next."""
    header = fits.Header({"DATE-OBS": "2026-12-09T21:30:00", "EXPTIME": 5.0})
    images = FitsArray([Fits.from_data_header(_pixels(number), header) for number in range(3)])
    path = images.save(tmp_path / "cube", save_as="cube")
    caplog.clear()
    assert [image["DATE-OBS"] for image in FitsArray.from_cube(path).pure_header()] == ["2026-12-09T21:30:00"] * 3
    assert not caplog.text
    FitsArray.from_cube(path, start_time="2026-12-10T00:00:00")
    assert "all have the same time" in caplog.text
    caplog.clear()
    got = FitsArray.from_cube(path, step=1.0).pure_header()
    assert [image["DATE-OBS"][-6:] for image in got] == ["00.000", "01.000", "02.000"]
    assert [image["EXPTIME"] for image in got] == [5.0] * 3 and not caplog.text


def test_a_changed_cube(images: FitsArray, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What is edited in the header of the cube is for all images; a table for other planes is left out."""
    path = images.save(tmp_path / "cube", save_as="cube")
    fits.setval(path, "OBJECT", value="Crab")
    assert FitsArray.from_cube(path).hselect("OBJECT")["value"].tolist() == ["Crab"] * 3
    with fits.open(path) as hdul:
        hdul[0].data = hdul[0].data[:2]
        hdul.writeto(tmp_path / "less.fits")
    headers = FitsArray.from_cube(tmp_path / "less.fits").pure_header()
    assert "PLANES has 3 rows for 2 planes" in caplog.text and "CCD-TEMP" not in headers[0]
    assert headers[1]["DATE-OBS"] == "2026-12-09T21:30:02.500"  # from the axis


@pytest.mark.parametrize(("kinds", "wanted"), [
    (("u1", "u1"), "u1"), (("i2", "u1"), "i2"), (("i2", "u2"), "i4"), (("u2", "f4"), "f4"), (("i4", "f4"), "f8")])
def test_the_type_holds_all_images(tmp_path: Path, kinds: tuple[str, str], wanted: str) -> None:
    pixels = []
    for number, kind in enumerate(kinds):
        limits = np.iinfo(kind) if kind[0] in "iu" else np.iinfo("i2")
        data = np.random.default_rng(number).integers(limits.min, limits.max, SIZE, endpoint=True).astype(kind)
        pixels.append(data / 8 if kind == "f4" else data)
        fits.PrimaryHDU(pixels[-1]).writeto(tmp_path / f"{number}.fits")
    path = FitsArray.from_pattern(tmp_path / "?.fits").save(tmp_path / "cube", save_as="cube")
    data = fits.getdata(path)
    assert data.dtype.newbyteorder("=") == np.dtype(wanted)
    np.testing.assert_array_equal(data, np.stack(pixels))


@pytest.mark.parametrize("kind", ["i1", "u1", "i2", "u2", "i4", "u4", "i8", "f4", "f8"])
def test_every_type_that_is_asked_for(tmp_path: Path, kind: str) -> None:
    """The bytes are those astropy writes for the same cube."""
    pixels = np.arange(100).reshape(2, 5, 10)
    images = FitsArray([Fits.from_data_header(plane) for plane in pixels])
    path = images.save(tmp_path / "cube", save_as="cube", dtype=kind)
    fits.PrimaryHDU(pixels.astype(kind)).writeto(tmp_path / "own.fits")
    np.testing.assert_array_equal(fits.getdata(path), pixels)
    with fits.open(path) as ours, fits.open(tmp_path / "own.fits") as own:
        assert ours[0].header["BITPIX"] == own[0].header["BITPIX"]
        assert ours[0].header.get("BZERO") == own[0].header.get("BZERO")
        start = [hdul[0].fileinfo()["datLoc"] for hdul in (ours, own)]
    assert path.read_bytes()[start[0]:start[0] + 2880] == (tmp_path / "own.fits").read_bytes()[start[1]:][:2880]


def test_masks_and_tables_of_distortions(images: FitsArray, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    images[1]._loaded().mask = images[1].data() > 60000
    images.save(tmp_path / "cube", save_as="cube")
    assert "a cube holds no masks and uncertainties, so those of 1 image(s) are left out" in caplog.text


def test_common_and_own_cards() -> None:
    """A keyword is common only if every header has it alike, however late one differs."""
    headers = _convert.Headers()
    for given in ({"A": 1, "B": 2, "C": 3}, {"A": 1, "B": 2, "D": 4}, {"A": 1, "B": 5}):
        headers.add(fits.Header(given))
    assert dict(headers.common()) == {"A": 1}
    assert [dict(_convert.header_of(headers.own(index))) for index in range(3)] == [
        {"B": 2, "C": 3}, {"B": 2, "D": 4}, {"B": 5}]


# ----- videos -----------------------------------------------------------------------------------------


@pytest.fixture
def ramp() -> FitsArray:
    """Four images of 31 × 45 pixels that get darker; row 0 is black."""
    pixels = np.tile(np.linspace(0, 1000, 45), (31, 1))
    pixels[0] = 0
    return FitsArray([Fits.from_data_header(pixels * (1 - number / 8)) for number in range(4)])


def test_gif_has_the_exact_grey_levels(ramp: FitsArray, tmp_path: Path) -> None:
    from PIL import Image

    path = ramp.save(tmp_path / "ramp", save_as="gif", limits=(0, 500), fps=4)
    with Image.open(path) as picture:
        assert picture.size == (45, 31) and picture.info["loop"] == 0
        assert getattr(picture, "n_frames") == 4  # noqa: B009 (mypy does not know it)
        for number, image in enumerate(ramp):
            picture.seek(number)
            assert picture.info["duration"] == 250
            wanted = np.round(np.clip(image.data() * 255 / 500, 0, 255))[::-1]  # the first row at the bottom
            np.testing.assert_array_equal(np.asarray(picture.convert("L")), wanted)


def test_mp4(ramp: FitsArray, tmp_path: Path) -> None:
    path = ramp.save(tmp_path / "ramp", save_as="mp4", limits=(0, 1000), fps=12.5)
    assert _readers.video_info(path) == (4, 12.5, 46, 32)  # even sizes: the last column and row are there twice
    for number, frame in enumerate(_readers.video_frames(path)):
        wanted = np.round(ramp[number].data() * 255 / 1000)[::-1]
        assert np.abs(frame[:31, :45].astype(float) - wanted).mean() < 3


def test_the_first_image_sets_the_grey_levels(ramp: FitsArray, tmp_path: Path) -> None:
    """As in ``show``: an image that gets darker must look darker."""
    from PIL import Image

    from myraflib._plotting import limits

    low, high = limits(ramp[0].data())
    with Image.open(ramp.save(tmp_path / "ramp", save_as="gif")) as picture:
        picture.seek(3)
        got = np.asarray(picture.convert("L"))
    np.testing.assert_array_equal(got, np.round(np.clip((ramp[3].data() - low) / (high - low) * 255, 0, 255))[::-1])


def test_nan_is_black(tmp_path: Path) -> None:
    from PIL import Image

    pixels = np.full(SIZE, 5.0)
    pixels[3, 4], pixels[5, 6] = np.nan, np.inf
    path = FitsArray([Fits.from_data_header(pixels)]).save(tmp_path / "a", save_as="gif", limits=(0, 10))
    with Image.open(path) as picture:
        got = np.asarray(picture.convert("L"))[::-1]
    assert (got[3, 4], got[5, 6], got[0, 0]) == (0, 255, 128)


# ----- what all kinds have in common ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["multi", "cube", "mp4", "gif", "adv"])
def test_the_file_is_whole_or_not_there(images: FitsArray, tmp_path: Path, kind: str) -> None:
    """After a cancel the old file is as it was, and nothing else is left."""
    path = tmp_path / f"out{choices.FILE_KINDS[kind]}"
    path.write_text("old")
    there = sorted(tmp_path.iterdir())
    images.cancel = event = threading.Event()

    class Bar:
        def start(self, desc: str, sizes: Sequence[int]) -> None:
            assert desc == "save" and sum(sizes) in (3, 6)

        def advance(self, segment: int) -> None:
            event.set()  # while the first image is worked on

        def close(self) -> None: ...

    images.progress = Bar()
    with pytest.raises(Cancelled):
        images.save(path, save_as=kind, overwrite=True)
    assert path.read_text() == "old" and sorted(tmp_path.iterdir()) == there
    images.cancel, images.progress = None, False
    with pytest.raises(FileExistsError):
        images.save(path, save_as=kind)
    assert path.read_text() == "old"
    images.save(path, save_as=kind, overwrite=True)
    assert path.stat().st_size > 1000


@pytest.mark.parametrize("kind", ["multi", "cube", "mp4", "gif", "adv", "single"])
def test_images_of_files_do_not_stay_in_memory(images: FitsArray, tmp_path: Path, kind: str) -> None:
    images.save(tmp_path / "out", save_as=kind)
    assert not any(image._is_loaded() for image in images)


@pytest.mark.parametrize(("kind", "name", "message"), [
    ("cube", "a.mp4", "ends in .fits"), ("mp4", "a.fits", "ends in .mp4"), ("gif", "a.mp4", "ends in .gif"),
    ("adv", "a.fits.gz", "ends in .adv"), ("cube", "a.fits.fz", "cannot be written as .fz"),
    ("multi", ".", "is a folder"), ("cube", "im1.fits", "holds one of the images"), ("zip", "a", "zip")])
def test_names_that_are_refused(images: FitsArray, tmp_path: Path, kind: str, name: str, message: str) -> None:
    before = sorted(tmp_path.iterdir())
    with pytest.raises(ValueError, match=message):
        images.save(tmp_path / name, save_as=kind, overwrite=True)
    assert sorted(tmp_path.iterdir()) == before


@pytest.mark.parametrize(("name", "wanted"), [("night 2026.12.09", "night 2026.12.09.gif"), ("A.GIF", "A.GIF")])
def test_the_usual_ending(ramp: FitsArray, tmp_path: Path, name: str, wanted: str) -> None:
    """A name with other points in it has no ending."""
    assert ramp.save(tmp_path / "new" / name, save_as="gif") == tmp_path / "new" / wanted


@pytest.mark.parametrize(("kind", "options"), [
    ("cube", {"limits": (0, 1)}), ("gif", {"dtype": "i2"}), ("gif", {"limits": (5, 5)}),
    ("gif", {"limits": (0, np.nan)}), ("mp4", {"fps": 0}), ("mp4", {"fps": np.inf})])
def test_options_that_are_refused(ramp: FitsArray, tmp_path: Path, kind: str, options: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ramp.save(tmp_path / "a", save_as=kind, **options)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("kind", ["cube", "mp4", "gif"])
def test_images_of_different_sizes(tmp_path: Path, kind: str) -> None:
    images = FitsArray([Fits.from_data_header(np.zeros(size)) for size in ((5, 6), (6, 5))])
    with pytest.raises(ShapeMismatchError):
        images.save(tmp_path / "a", save_as=kind)
    assert not list(tmp_path.iterdir())


def test_no_images(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no images"):
        FitsArray([]).save(tmp_path / "a", save_as="cube")


def test_other_programs_read_the_mp4(ramp: FitsArray, tmp_path: Path) -> None:
    """What MYRaf reads back is upside down, because a picture's top row becomes row 0."""
    path = ramp.save(tmp_path / "ramp", save_as="mp4", limits=(0, 1000))
    capture = cv2.VideoCapture(str(path))
    found, frame = capture.read()
    capture.release()
    assert found and frame.shape == (32, 46, 3) and frame[30].mean() < 5 < frame[0].mean()
    assert FitsArray.from_video(path)[0].data()[30].mean() < 5


def test_a_cube_is_still_no_image(images: FitsArray, tmp_path: Path) -> None:
    with pytest.raises(FileFormatError, match="from_cube"):
        Fits.from_path(images.save(tmp_path / "cube", save_as="cube")).data()
