"""FitsArray (phase 4a): the shared Protocol, per-image methods, batch methods, and Fits.hedit."""

import bz2
import inspect
import logging
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.table import MaskedColumn, QTable

import myraflib
from myraflib import _calibration, _timing, choices
from myraflib.errors import FileFormatError, HeaderKeyError, OverwriteError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray, replace_files
from myraflib.protocol import METHODS, ImageOps
from myraflib.utils import Checker

SKY = 100.0


def _star(x: float = 20.3, y: float = 18.7, flux: float = 5e4, shape: tuple[int, int] = (40, 40),
          sky: float = SKY) -> np.ndarray:
    rows, cols = np.indices(shape)
    sigma = 1.5
    return sky + flux / (2 * np.pi * sigma**2) * np.exp(-((cols - x) ** 2 + (rows - y) ** 2) / (2 * sigma**2))


def _image(value: float = 1.0, **keys: object) -> Fits:
    return Fits.from_data_header(np.full((6, 8), value, dtype=np.float32), fits.Header(keys))


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    paths = []
    for index, filt in enumerate(["V", "R", "V"], start=1):
        path = tmp_path / "raw" / f"frame{index}.fits"
        path.parent.mkdir(exist_ok=True)
        header = fits.Header({"FILTER": filt, "EXPTIME": 10.0 * index})
        fits.PrimaryHDU(np.full((6, 8), index, dtype=np.int16), header).writeto(path)
        paths.append(path)
    return paths


# ----- the Protocol --------------------------------------------------------------------


def test_protocol_methods_match_both_classes() -> None:
    assert "crop" in METHODS and "photometry" in METHODS and "save" not in METHODS
    for name in METHODS:
        shared = list(inspect.signature(getattr(ImageOps, name)).parameters)
        for cls in (Fits, FitsArray):
            own = list(inspect.signature(getattr(cls, name)).parameters)
            assert own[:len(shared)] == shared, (cls.__name__, name)


def test_fitsarray_is_exported_lazily() -> None:
    assert myraflib.FitsArray is FitsArray


# ----- building and indexing -----------------------------------------------------------


def test_from_paths_and_pattern(files: list[Path]) -> None:
    by_paths = FitsArray.from_paths(files)
    by_pattern = FitsArray.from_pattern(files[0].parent / "frame*.fits")
    assert by_pattern.files() == [path.resolve() for path in files] == by_paths.files()
    assert len(by_pattern) == 3 and repr(by_pattern) == "FitsArray(3 images)"
    with pytest.raises(FileNotFoundError, match="no file matches"):
        FitsArray.from_pattern(files[0].parent / "nothing*.fits")


def test_only_fits_images() -> None:
    with pytest.raises(TypeError, match="holds Fits images"):
        FitsArray([np.zeros((2, 2))])  # type: ignore[list-item]


def test_indexing(files: list[Path]) -> None:
    images = FitsArray.from_paths(files)
    assert isinstance(images[1], Fits) and images[1].path == files[1].resolve()
    assert images[1:].files() == images.files()[1:]
    assert images[[2, 0]].files() == [files[2].resolve(), files[0].resolve()]
    assert images[[images[2].label]].files() == [files[2].resolve()]
    assert [image.label for image in images] == images.labels()
    with pytest.raises(KeyError, match="no image labelled"):
        images[["memory_nothing"]]
    with pytest.raises(TypeError, match="list of labels"):
        images["memory_1"]  # type: ignore[call-overload]


def test_a_mask_chooses_images() -> None:
    images = FitsArray([_image(value) for value in (10, 200, 300)])
    last_two = images.labels()[1:]
    bright = images.imstat()["mean"] > 100
    assert images[bright].labels() == images[list(bright)].labels() == images[bright.tolist()].labels() == last_two
    unknown = np.ma.masked_array([True, True, False], mask=[True, False, False])  # e.g. a keyword one image lacks
    assert images[unknown].labels() == images[MaskedColumn(unknown)].labels() == last_two[:1]
    assert len(images[np.zeros(3, dtype=bool)]) == len(images[np.ma.masked_all(3, dtype=bool)]) == 0
    assert images[np.array([2, 1])].labels() == last_two[::-1]  # positions, as before
    for short in ([True, False], np.array([True])):
        with pytest.raises(ValueError, match=f"the mask has {len(short)} items, expected 3"):
            images[short]
    with pytest.raises(TypeError, match="not both"):
        images[[True, 2, 0]]
    with pytest.raises(TypeError, match="one value for each image"):
        images[True]


def _levels(images: FitsArray) -> list[float]:
    return [float(image.data()[0, 0]) for image in images]


def test_merge_and_append_add_to_the_array() -> None:
    first, second = FitsArray([_image(1)], workers=3), FitsArray([_image(2)])
    part = first[:]
    assert first.merge(second) is first and (len(first), len(second), len(part)) == (2, 1, 1)
    assert first.append(_image(3)) is first and _levels(first) == [1, 2, 3] and first.workers == 3
    for image in first:  # the loop is over the images there were
        first.append(image)
    assert _levels(first.merge(first)) == [1, 2, 3, 1, 2, 3] * 2
    with pytest.raises(TypeError, match="merge adds a FitsArray, got Fits; append adds a Fits"):
        second.merge(_image(1))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="holds Fits images, got FitsArray"):
        second.append(first)  # type: ignore[arg-type]
    assert _levels(second) == [2]


def test_merge_and_append_with_save_to_write_copies(files: list[Path], tmp_path: Path) -> None:
    images, other = FitsArray.from_paths(files[:1], workers=3), FitsArray.from_paths(files[1:])
    before = [path.read_bytes() for path in files]
    merged = images.merge(other, save_to=tmp_path / "all")
    assert merged.files() == [tmp_path / "all" / path.name for path in files] and merged.workers == 3
    assert _levels(merged) == _levels(FitsArray.from_paths(files))
    added = _image(9)
    appended = images.append(added, save_to=tmp_path / "two")
    assert appended.files() == [tmp_path / "two" / files[0].name, tmp_path / "two" / f"{added.label}.fits"]
    assert images.files() == files[:1] and other.files() == files[1:] and added.path is None
    with pytest.raises(OverwriteError):
        images.merge(other, save_to=tmp_path / "all")
    with pytest.raises(ValueError, match="output file names repeat"):
        images.merge(images, save_to=tmp_path / "twice")
    assert not (tmp_path / "twice").exists() and [path.read_bytes() for path in files] == before


# ----- per-image results ---------------------------------------------------------------


def test_operations_copy_with_save_to_and_change_in_place_without(files: list[Path], tmp_path: Path) -> None:
    images = FitsArray.from_paths(files)
    copies = images.crop(1, 1, 4, 3, save_to=tmp_path / "copies")
    assert isinstance(copies, FitsArray) and copies is not images and len(copies) == 3
    assert [image.data().shape for image in copies] == [(3, 4)] * 3
    assert all(image.path is not None and image.path.parent == tmp_path / "copies" for image in copies)
    assert images[0].data().shape == (6, 8) and fits.getdata(files[0], memmap=False).shape == (6, 8)
    assert images.crop(1, 1, 4, 3) is images
    assert [fits.getdata(path, memmap=False).shape for path in files] == [(3, 4)] * 3
    assert [image.data().shape for image in images] == [(3, 4)] * 3
    assert all("crop(" in image.history()[-1] for image in images)


def test_in_place_refuses_the_same_image_twice(files: list[Path]) -> None:
    with pytest.raises(ValueError, match="images changed in place repeat"):
        FitsArray.from_paths([files[0], files[0]]).bin(2)
    same = _image(1)
    with pytest.raises(ValueError, match="images changed in place repeat"):
        FitsArray([same, same]).bin(2)
    assert len(FitsArray.from_paths([files[0], files[0]]).header()) > 0  # reading is fine


def test_operators_make_new_images(files: list[Path]) -> None:
    images = FitsArray.from_paths(files)
    added = images + 1
    assert added is not images and all(image.path is None for image in added)
    assert [float(image.data()[0, 0]) for image in images] == [1.0, 2.0, 3.0]


def test_progress_bar(files: list[Path]) -> None:
    images = FitsArray.from_paths(files, progress=True)
    assert images.bin(2).progress
    assert len(images.bin(2)) == 3


def test_arithmetic(files: list[Path]) -> None:
    images = FitsArray.from_paths(files)
    assert [float(image.data()[0, 0]) for image in images + 10] == [11.0, 12.0, 13.0]
    assert [float(image.data()[0, 0]) for image in 10 - images] == [9.0, 8.0, 7.0]
    assert [float(image.data()[0, 0]) for image in images * images[0]] == [1.0, 2.0, 3.0]
    paired = images / FitsArray([_image(2), _image(4), _image(6)])
    assert [float(image.data()[0, 0]) for image in paired] == [0.5, 0.5, 0.5]
    assert [float(image.data()[0, 0]) for image in images ** 2] == [1.0, 4.0, 9.0]
    assert [float(image.data()[0, 0]) for image in 2 * images] == [2.0, 4.0, 6.0]
    assert [float(image.data()[0, 0]) for image in 6 / images] == [6.0, 3.0, 2.0]
    assert [float(image.data()[0, 0]) for image in 1 + images - images] == [1.0, 1.0, 1.0]
    with pytest.raises(ValueError, match="other has 1 items, expected 3"):
        images + FitsArray([_image(1)])


def test_lists_one_item_per_image(files: list[Path]) -> None:
    images = FitsArray.from_paths(files)
    table = images.value(0, 0)
    assert table.colnames == ["image", "x", "y", "value"]
    assert table["image"].tolist() == images.labels() and table["value"].tolist() == [1, 2, 3]
    assert table["x"].tolist() == [0, 0, 0] and table["y"].tolist() == [0, 0, 0]
    two = images.value([0, 7], 5)
    assert two["image"].tolist() == [label for label in images.labels() for _ in range(2)]
    assert two["x"].tolist() == [0, 7] * 3 and two["y"].tolist() == [5] * 6
    assert two["value"].tolist() == [1, 1, 2, 2, 3, 3]
    with pytest.raises(TypeError, match="integer pixel positions"):
        images.value(0.5, 0)
    assert [array.shape for array in images.data()] == [(6, 8)] * 3
    assert [header["FILTER"] for header in images.pure_header()] == ["V", "R", "V"]
    assert len(images.ccd()) == 3


def test_tables_are_stacked(files: list[Path]) -> None:
    images = FitsArray.from_paths(files)
    stats = images.imstat()
    assert stats["image"].tolist() == images.labels() and stats["mean"].tolist() == [1.0, 2.0, 3.0]
    header = images.header()
    assert header.colnames == ["image", "key", "value", "comment"]
    filters = header[header["key"] == "FILTER"]
    assert filters["image"].tolist() == images.labels() and filters["value"].tolist() == ["V", "R", "V"]


def test_header_stacks_mixed_types_and_missing_keys() -> None:
    images = FitsArray([_image(EXPTIME=30, FILTER="V"), _image(EXPTIME="30s")])
    table = images.hselect(["EXPTIME", "FILTER"])
    assert table["value"][0] == 30 and table["value"][2] == "30s"
    assert table["value"].mask.tolist() == [False, False, False, True]


def test_crop_refuses_before_any_image_has_changed(tmp_path: Path) -> None:
    """The second image is too small for the part: the first one stays whole, on disk and in memory."""
    paths = [tmp_path / "large.fits", tmp_path / "small.fits"]
    for path, size in zip(paths, (8, 4), strict=True):
        fits.PrimaryHDU(np.ones((size, size + 1), dtype=np.int16)).writeto(path)
    before = [path.read_bytes() for path in paths]
    with pytest.raises(ValueError, match=r"small\.fits: crop \(2, 0, 4, 4\) is outside the image \(5 x 4\)"):
        FitsArray.from_paths(paths).crop(2, 0, 4, 4)
    assert [path.read_bytes() for path in paths] == before
    images = FitsArray([Fits(ccd=Fits.from_path(path).ccd()) for path in paths])
    with pytest.raises(ValueError, match="outside the image"):
        images.crop(2, 0, 4, 4)
    assert images[0].data().shape == (8, 9)


def test_history_table() -> None:
    images = FitsArray([_image(1), _image(2)]).crop(0, 0, 2, 2).bin(2)
    table = images.history()
    assert table.colnames == ["image", "history"] and len(table) == 4
    assert table["history"][1].startswith("bin(")
    assert len(FitsArray([_image(1)]).history()) == 0  # from_data_header with a header writes no entry...
    assert len(FitsArray([Fits.from_data_header(np.zeros((2, 2)))]).history()) == 1  # ...without one it does


def test_hselect_and_group_by(files: list[Path]) -> None:
    images = FitsArray.from_paths(files).append(_image(EXPTIME=5.0))
    table = images.hselect(["filter", "EXPTIME"])
    assert table.colnames == ["image", "key", "value", "comment"]
    assert table["key"].tolist() == ["FILTER", "EXPTIME"] * 4
    assert table["image"].tolist() == [label for label in images.labels() for _ in range(2)]
    assert table["value"].mask.tolist() == [False, False] * 3 + [True, False]
    assert table[table["key"] == "EXPTIME"]["value"].tolist() == [10.0, 20.0, 30.0, 5.0]

    groups = images.group_by("FILTER")
    assert list(groups) == [("V",), ("R",), (None,)]
    assert all(isinstance(group, FitsArray) for group in groups.values())
    assert groups[("V",)].labels() == [images[0].label, images[2].label]
    assert groups[("V",)].files() == [files[0].resolve(), files[2].resolve()]
    assert groups[(None,)].labels() == [images[3].label]

    pairs = images.group_by(["FILTER", "EXPTIME"])
    assert list(pairs) == [("V", 10.0), ("R", 20.0), ("V", 30.0), (None, 5.0)]
    assert pairs[("V", 10.0)].hselect(["FILTER", "EXPTIME"])["value"].tolist() == ["V", 10.0]
    with pytest.raises(ValueError, match="keywords repeat: FILTER"):
        images.hselect(["FILTER", "filter"])
    with pytest.raises(ValueError, match="at least one keyword"):
        images.hselect([])


def test_group_by_keeps_types_apart_and_counts_repeated_files(files: list[Path]) -> None:
    images = FitsArray([_image(EXPTIME=30), _image(EXPTIME="30"), _image(EXPTIME=30.0)])
    groups = images.group_by("EXPTIME")
    assert list(groups) == [(30,), ("30",)] and len(groups[(30,)]) == 2  # 30 and 30.0 are one value
    assert groups[(30,)].labels() == [images[0].label, images[2].label]
    twice = FitsArray.from_paths([files[0], files[0]])  # the same file given twice is two images
    assert len(twice.group_by("FILTER")[("V",)]) == 2


# ----- saving ----------------------------------------------------------------------


def test_save_keeps_file_names(files: list[Path], tmp_path: Path) -> None:
    images = FitsArray.from_paths(files).shift(1, 0).append(_image(7))
    saved = images.save(tmp_path / "out")
    names = [path.name for path in saved.files() if path is not None]
    assert names == ["frame1.fits", "frame2.fits", "frame3.fits", f"{images[3].label}.fits"]
    assert float(saved[3].data()[0, 0]) == 7.0
    with pytest.raises(ValueError, match="output file names repeat: frame1.fits"):
        FitsArray.from_paths([files[0], files[0]]).save(tmp_path / "twice")


# ----- combine -------------------------------------------------------------------------


def test_combine_and_presets(files: list[Path], tmp_path: Path) -> None:
    images = FitsArray.from_paths(files)
    plain = images.combine(tmp_path / "plain.fits")
    assert plain.path == tmp_path / "plain.fits"
    expected = _calibration.combine([image.ccd() for image in images])
    np.testing.assert_array_equal(plain.data(), expected.data)
    assert plain.history()[-1].startswith("combine(images=") and "method='average'" in plain.history()[-1]
    zero = images.zero_combine(tmp_path / "zero.fits")
    np.testing.assert_array_equal(zero.data(), _calibration.combine(
        [image.ccd() for image in images], **choices.COMBINE_PRESETS["zero"]).data)
    assert zero.history()[-1].startswith("zero_combine(")
    dark = images.dark_combine(tmp_path / "dark.fits", reject="none")
    assert "reject='none'" in dark.history()[-1] and "scale='exposure'" in dark.history()[-1]
    flat = images.flat_combine(tmp_path / "flat.fits", nkeep=2)
    assert "nkeep=2" in flat.history()[-1]
    with pytest.raises(TypeError, match="unknown combine option"):
        images.zero_combine(tmp_path / "other.fits", sigma=3)
    with pytest.raises(ValueError, match="nothing to combine"):
        FitsArray([]).combine(tmp_path / "none.fits")
    with pytest.raises(OverwriteError):
        images.combine(tmp_path / "plain.fits")
    assert images.combine(tmp_path / "plain.fits", method="median", overwrite=True).history()[-1].count("median")


# ----- detection, photometry, astrometry -------------------------------------------------


def test_photometry_order_and_files() -> None:
    images = FitsArray([Fits.from_data_header(_star()), Fits.from_data_header(_star(flux=1e5))])
    table = images.photometry(20.3, 18.7, apertures=4.0, annulus=8.0, dannulus=4.0)
    assert table["order"].tolist() == [1, 2]
    assert table["file"].tolist() == images.labels()
    assert table["flux"][1] > table["flux"][0]


def test_photometry_with_header_values_that_differ() -> None:
    """The images are measured before their tables are joined, so this must not fail."""
    def image(**keys: object) -> Fits:
        return Fits.from_data_header(_star(), fits.Header(keys))

    images = FitsArray([image(RA=10.5, GAIN=2, SITE="A", DOME=True), image(GAIN="high", DOME=1.5), image(RA=11)])
    table = images.photometry(20.3, 18.7, headers=["RA", "GAIN", "SITE", "DOME", "NONE"])
    assert table["RA_hea"].tolist() == [10.5, None, 11] and table["RA_hea"].dtype.kind == "f"
    assert table["GAIN_hea"].tolist() == ["2", "high", None]  # a number and a text: both are text
    assert table["SITE_hea"].tolist() == ["A", None, None]
    assert table["DOME_hea"].tolist() == ["True", "1.5", None]
    assert table["NONE_hea"].tolist() == [None] * 3
    assert table.colnames[-5:] == ["RA_hea", "GAIN_hea", "SITE_hea", "DOME_hea", "NONE_hea"]
    assert images.photometry([[20.3, 18.7]], headers=["RA"], track=True, calgorithm="none")["RA_hea"].tolist() == [
        10.5, None, 11]


def test_detection_tables_get_an_image_column() -> None:
    images = FitsArray([Fits.from_data_header(_star(shape=(80, 80))),
                        Fits.from_data_header(_star(x=50.0, y=40.0, shape=(80, 80)))])
    table = images.daofind(fwhm=3.0, threshold=5.0, sigma=1.0)
    assert table.colnames[0] == "image" and table["image"].tolist() == images.labels()


def test_positions_on_every_image(small_header: fits.Header) -> None:
    first = Fits.from_data_header(np.zeros((10, 10)), small_header)
    moved = Fits(ccd=first.ccd()).shift(1, 0)
    images = FitsArray([first, moved])
    skys = images.pixels_to_skys([4.0], [4.0])
    assert skys["image"].tolist() == images.labels()
    pixels = images.skys_to_pixels(skys["sky"][0])
    assert pixels["x"].value.tolist() == pytest.approx([4.0, 5.0])


def test_background_and_timing_lists(small_header: fits.Header) -> None:
    small_header["DATE-OBS"] = "2026-01-01T00:00:00"
    small_header["EXPTIME"] = 10.0
    images = FitsArray([Fits.from_data_header(np.ones((32, 32)), small_header) for _ in range(2)])
    assert len(images.background(box_size=16)) == 2
    target = SkyCoord(130.0, 40.0, unit="deg")  # high in the sky at 00:00 UTC from (40 N, 30 E)
    values = images.timing(target=target, location=(40.0, 30.0, 100.0))
    assert len(values) == 2 and values[0].jd == values[1].jd
    written = images.set_timing(target=target, location=(40.0, 30.0, 100.0)).shift_time(30 * u.s)
    assert written[0].pure_header()[choices.TIMING_KEYS["jd"]] == values[0].jd
    assert choices.TIMING_KEYS["time"] in written.header()["key"].tolist()


@pytest.fixture
def dated(tmp_path: Path) -> list[Path]:
    """Three files with all that ``timing`` needs, but for the date of the second one."""
    paths = [tmp_path / "dated" / f"{name}.fits" for name in "abc"]
    paths[0].parent.mkdir()
    for path in paths:
        header = fits.Header({"EXPTIME": 60.0, "RA": 85.25, "DEC": -2.45, "SITELAT": 36.8, "SITELONG": 30.3})
        if path != paths[1]:
            header["DATE-OBS"] = "2020-01-01T21:00:00"
        fits.PrimaryHDU(np.ones((4, 5), dtype=np.int16), header).writeto(path)
    return paths


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("write", [FitsArray.set_timing, lambda images, **options: images.shift_time(1, **options)],
                         ids=["set_timing", "shift_time"])
def test_times_are_written_to_all_the_images_or_to_none(dated: list[Path], tmp_path: Path, write: Any,
                                                        workers: int) -> None:
    before = [path.read_bytes() for path in dated]
    for options in ({}, {"save_to": tmp_path / "out"}):
        with pytest.raises(HeaderKeyError, match=f"{dated[1].name}: .*DATE-OBS"):
            write(FitsArray.from_paths(dated, workers=workers), **options)
    assert [path.read_bytes() for path in dated] == before and not (tmp_path / "out").exists()


def test_set_timing_writes_the_values_it_is_given(dated: list[Path], monkeypatch: pytest.MonkeyPatch) -> None:
    images = FitsArray.from_paths(dated, workers=1)[[0, 2]]
    values = images.timing()
    monkeypatch.setattr(_timing, "timing", lambda *args, **options: pytest.fail("calculated again"))
    with pytest.raises(ValueError, match="values has 1 items, expected 2"):
        images.set_timing(values=values[:1])
    written = images.set_timing(values=values)
    assert [header["MY-BJD"] for header in written.pure_header()] == [value.bjd for value in values]
    assert "values" not in written[0].history()[0]


def test_show_writes_a_gif(tmp_path: Path, small_header: fits.Header) -> None:
    images = FitsArray([Fits.from_data_header(_star()), Fits.from_data_header(_star(x=10.0))])
    output = images.show(sources=[(20.3, 18.7)], output=tmp_path / "movie.gif", interval=100)
    assert output == tmp_path / "movie.gif" and output.stat().st_size > 0


def test_every_operation_reaches_the_images(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each FitsArray method calls the Fits method of the same name with the same arguments."""
    calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def recorder(name: str):  # type: ignore[no-untyped-def]
        def method(self: Fits, *args: object, **kwargs: object) -> object:
            calls.append((name, args, kwargs))
            return self if name not in ("map_to_sky", "coordinate_picker") else QTable({"x": [1.0]})
        return method

    names = ("align", "zero_correction", "dark_correction", "flat_correction", "ccdproc", "cosmic_clean",
             "solve_field", "rotate", "map_to_sky", "coordinate_picker", "hedit")
    for name in names:
        monkeypatch.setattr(Fits, name, recorder(name))
    image, master = _image(1), _image(3)
    images = FitsArray([image, _image(2)])
    images.align(image)
    images.zero_correction(master, True)
    images.dark_correction(master, None)
    images.flat_correction(master)
    images.ccdproc(flat=master)
    images.cosmic_clean(niter=2)
    images.solve_field("key", 30)
    images.rotate(90)
    images.hedit("OBJECT", "M42")
    assert images.map_to_sky()["image"].tolist() == images.labels()
    assert images.coordinate_picker(scale=False)["image"].tolist() == images.labels()
    assert [call[0] for call in calls][::2] == ["align", "zero_correction", "dark_correction", "flat_correction",
                                                "ccdproc", "cosmic_clean", "solve_field", "rotate", "hedit",
                                                "map_to_sky", "coordinate_picker"]
    snapshot = calls[0][1][0]  # the reference is one of the images changed in place: a copy taken first
    assert isinstance(snapshot, Fits) and snapshot is not image and snapshot.label == image.label
    assert calls[2][1][0] is master and calls[10][2]["niter"] == 2


# ----- files that exist ----------------------------------------------------------------


@pytest.mark.parametrize("write", [
    lambda images, folder: images.save(folder), lambda images, folder: images.bin(2, save_to=folder),
    lambda images, folder: images.hedit("A", 1, save_to=folder),
    lambda images, folder: images.background_map(folder, 2, 1)], ids=["save", "bin", "hedit", "background_map"])
def test_files_that_exist_are_seen_before_any_is_written(files: list[Path], tmp_path: Path, write: Any) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / files[2].name).write_bytes(b"mine")
    for workers in (1, 2):
        with pytest.raises(OverwriteError, match=f"{files[2].name} exists; use overwrite=True to replace it"):
            write(FitsArray.from_paths(files, workers=workers), out)
    assert [(path.name, path.read_bytes()) for path in out.iterdir()] == [(files[2].name, b"mine")]
    with pytest.raises(ValueError, match=f"output file names repeat: {files[0].name}"):
        write(FitsArray.from_paths([files[0], files[1], files[0]]), tmp_path / "new")
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("change", [
    lambda images: images.bin(2), lambda images: images.imarith(2, "*"), lambda images: images.hedit("A", 1),
    lambda images: images[1].bin(2), lambda images: images[1].hedit("A", 1)],
    ids=["bin", "imarith", "hedit", "bin of one", "hedit of one"])
def test_a_file_that_is_write_protected_is_not_changed(files: list[Path], tmp_path: Path, change: Any) -> None:
    before = [path.read_bytes() for path in files]
    files[1].chmod(0o444)
    if os.access(files[1], os.W_OK):
        pytest.skip("the administrator may write to every file")
    try:
        for workers in (1, 2):
            with pytest.raises(PermissionError, match=files[1].name):
                change(FitsArray.from_paths(files, workers=workers))
        assert [path.read_bytes() for path in files] == before  # not even the one that comes first
        assert len(FitsArray.from_paths(files).bin(2, save_to=tmp_path / "out")) == 3
    finally:
        files[1].chmod(0o644)


def test_replace_files(files: list[Path], tmp_path: Path) -> None:
    out, images = tmp_path / "out", FitsArray.from_paths(files, workers=1)
    out.mkdir()
    for name in (files[0].name, "other.fits"):
        (out / name).write_bytes(b"old")

    def fail(folder: Path) -> FitsArray:
        images.bin(2, save_to=folder)
        raise RuntimeError("half-way")

    with pytest.raises(RuntimeError, match="half-way"):
        replace_files(out, fail)
    assert {path.name: path.read_bytes() for path in out.iterdir()} == {files[0].name: b"old", "other.fits": b"old"}
    made = replace_files(out, lambda folder: images.bin(2, save_to=folder))
    assert made.files() == [out / path.name for path in files] and made.workers == 1
    assert [image.data()[0, 0] for image in made] == [1, 2, 3]
    assert sorted(path.name for path in out.iterdir()) == sorted([path.name for path in files] + ["other.fits"])


# ----- Fits.hedit ----------------------------------------------------------------------


def test_hedit_in_memory_changes_the_image_itself(small: Fits) -> None:
    edited = small.hedit("observer", "Ada", comments="who observed")
    assert edited is small and small.pure_header()["OBSERVER"] == "Ada"
    assert small.pure_header().comments["OBSERVER"] == "who observed"
    assert small.history()[-1].startswith("hedit(keys='observer', values='Ada'")
    small.hedit(["A", "B"], [1, 2.5], ["first", "second"])
    assert (small.pure_header()["A"], small.pure_header()["B"]) == (1, 2.5)
    small.hedit(["C", "D"], 0)
    assert small.pure_header()["C"] == small.pure_header()["D"] == 0


def test_hedit_delete_and_copy(small: Fits, caplog: pytest.LogCaptureFixture) -> None:
    small.hedit("TARGET", "OBJECT", value_is_key=True)
    assert small.pure_header()["TARGET"] == "test"
    with caplog.at_level(logging.INFO, logger="myraflib._header"):
        small.hedit(["OBJECT", "NOTHERE"], delete=True)
    assert "OBJECT" not in small.pure_header()
    assert "NOTHERE is not in the header" in caplog.text
    with pytest.raises(HeaderKeyError, match="MISSING is not in the header"):
        small.hedit("TARGET", "MISSING", value_is_key=True)


@pytest.mark.parametrize("suffix", [".fits", ".fits.gz", ".fits.fz"])
def test_hedit_file_in_place(tmp_path: Path, small_header: fits.Header, suffix: str) -> None:
    path = tmp_path / f"frame{suffix}"
    data = np.arange(100, dtype=np.int16).reshape(10, 10)
    if suffix == ".fits.fz":
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(data, small_header)]).writeto(path)
    else:
        fits.PrimaryHDU(data, small_header).writeto(path)
    image = Fits.from_path(path)
    image.data()  # loaded before the edit: it must be read again after it
    assert image.hedit(["OBSERVER", "CRVAL1"], ["Ada", 11.0], comments="edited") is image
    assert image.path == path and image.pure_header()["OBSERVER"] == "Ada"
    assert image.pixels_to_skys([4.0], [4.0])["sky"][0].ra.deg == pytest.approx(11.0)  # the WCS follows
    reopened = Fits.from_path(path)
    assert reopened.pure_header()["OBSERVER"] == "Ada" and reopened.pure_header().comments["OBSERVER"] == "edited"
    assert reopened.history()[-1].startswith("hedit(keys=['OBSERVER', 'CRVAL1']")
    np.testing.assert_array_equal(reopened.data(), data)
    image.hedit("OBSERVER", delete=True)
    assert "OBSERVER" not in Fits.from_path(path).pure_header()


def test_hedit_save_to_writes_a_copy(tmp_path: Path, small_file: Path, small: Fits) -> None:
    original = Fits.from_path(small_file)
    copy = original.hedit("OBSERVER", "Ada", save_to=tmp_path / "out")
    assert copy.path == tmp_path / "out" / "small.fits" and copy.pure_header()["OBSERVER"] == "Ada"
    assert "OBSERVER" not in Fits.from_path(small_file).pure_header()
    with pytest.raises(OverwriteError):
        original.hedit("OBSERVER", "Bob", save_to=tmp_path / "out")
    memory_copy = small.hedit("A", 1, save_to=tmp_path / "out")
    assert memory_copy.path == tmp_path / "out" / f"{small.label}.fits" and "A" not in small.pure_header()


def test_hedit_refuses_bzip2_in_place(tmp_path: Path, small_file: Path) -> None:
    path = tmp_path / "small.fits.bz2"
    path.write_bytes(bz2.compress(small_file.read_bytes()))
    with pytest.raises(FileFormatError, match="bzip2 file cannot be edited in place"):
        Fits.from_path(path).hedit("A", 1)
    assert Fits.from_path(path).hedit("A", 1, save_to=tmp_path / "out").pure_header()["A"] == 1


def test_fitsarray_hedit_in_place_and_copies(tmp_path: Path, files: list[Path]) -> None:
    images = FitsArray.from_paths(files).append(_image(1))
    assert images.hedit("OBSERVER", "Ada") is images
    assert [fits.getheader(path)["OBSERVER"] for path in files] == ["Ada"] * 3
    assert images[3].pure_header()["OBSERVER"] == "Ada"  # the image with no file changed itself
    copies = images.hedit("OBSERVER", "Bob", save_to=tmp_path / "copies")
    assert copies is not images and len(copies.files()) == 4
    assert [image.pure_header()["OBSERVER"] for image in copies] == ["Bob"] * 4
    assert fits.getheader(files[0])["OBSERVER"] == "Ada"


def test_hedit_refusals(small: Fits) -> None:
    with pytest.raises(ValueError, match="written by save"):
        small.hedit("NAXIS1", 4)
    with pytest.raises(ValueError, match="cannot be empty"):
        small.hedit(" ", 4)
    with pytest.raises(ValueError, match="no values to write; give them, or use delete=True"):
        small.hedit("A")
    with pytest.raises(ValueError, match="values has 3 items, expected 2"):
        small.hedit(["A", "B"], [1, 2, 3])
    with pytest.raises(ValueError, match="comments has 1 items, expected 2"):
        small.hedit(["A", "B"], [1, 2], ["one"])
    with pytest.raises(ValueError, match="at least one keyword"):
        small.hedit([], 1)


def test_hedit_rebuilds_wcs_and_unit(small: Fits) -> None:
    before = small.data().copy()
    small.hedit("CRVAL1", 11.0)
    assert small.pixels_to_skys([4.0], [4.0])["sky"][0].ra.deg == pytest.approx(11.0)
    assert small.pure_header()["CRVAL1"] == 11.0
    small.hedit("BUNIT", "electron")
    assert small.ccd().unit == u.electron
    np.testing.assert_array_equal(small.data(), before)
    small.hedit(["CTYPE1", "CTYPE2"], delete=True)
    assert small.ccd().wcs is None


def test_checker_length_unique_and_keywords() -> None:
    Checker.length("x", [1, 2], 2)
    with pytest.raises(ValueError, match="x has 1 items, expected 2"):
        Checker.length("x", [1], 2)
    Checker.unique("names", ["a", "b"])
    with pytest.raises(ValueError, match="names repeat: a, b"):
        Checker.unique("names", ["b", "a", "b", "a", "c"])
    Checker.editable_keyword("OBJECT")
    with pytest.raises(ValueError, match="written by save"):
        Checker.editable_keyword("naxis")


def _frames(folder: Path, **headers: dict[str, object]) -> dict[str, Path]:
    """Write one small image per name, its pixels ``value`` and its size ``size``; return the paths."""
    paths = {}
    for name, keys in headers.items():
        size, value = int(str(keys.pop("size", 6))), float(str(keys.pop("value", 100)))
        paths[name] = folder / f"{name}.fits"
        fits.PrimaryHDU(np.full((size, 8), value, dtype=np.float32), fits.Header(keys)).writeto(paths[name])
    return paths


@pytest.mark.parametrize(("bad", "message"), [
    ({"ZEROCOR": "done", "EXPTIME": 10}, "the image is already zero corrected"),
    ({"size": 5, "EXPTIME": 10}, r"zero has shape \(6, 8\), expected \(5, 8\)"),
    ({"BUNIT": "electron", "EXPTIME": 10}, "zero is in adu, expected electron"),
    ({}, "header keyword 'EXPTIME' is missing"),
])
def test_ccdproc_checks_every_image_first(tmp_path: Path, bad: dict[str, object], message: str) -> None:
    """One image that cannot be corrected: none of the others has changed."""
    paths = _frames(tmp_path, good={"EXPTIME": 10}, bad=bad, zero={"value": 5}, dark={"value": 10, "EXPTIME": 20})
    images = [paths["good"], paths["bad"]]
    before = [path.read_bytes() for path in images]
    zero, dark = Fits.from_path(paths["zero"]), Fits.from_path(paths["dark"])
    with pytest.raises((ValueError, KeyError), match=f"bad.fits: {message}"):
        FitsArray.from_paths(images).ccdproc(zero, dark, exposure="EXPTIME")
    with pytest.raises((ValueError, KeyError), match="bad.fits"):
        FitsArray.from_paths(images).ccdproc(zero, dark, exposure="EXPTIME", save_to=tmp_path / "out")
    assert [path.read_bytes() for path in images] == before and not (tmp_path / "out").exists()


def test_a_master_among_the_images(tmp_path: Path) -> None:
    """In place it would be corrected with itself and lost; copies leave it as it is."""
    paths = _frames(tmp_path, science={"value": 100}, zero={"value": 5})
    images, zero = FitsArray.from_paths(paths.values()), Fits.from_path(paths["zero"])
    for correct in (images.zero_correction, images.dark_correction, images.flat_correction, images.ccdproc):
        with pytest.raises(ValueError, match=r"zero\.fits is one of the images: in place"):
            correct(zero)
    made = images.zero_correction(zero, save_to=tmp_path / "out")
    assert [float(image.data()[0, 0]) for image in made] == [95.0, 0.0]
    assert float(Fits.from_path(paths["zero"]).data()[0, 0]) == 5.0


def test_a_dark_without_an_exposure_of_its_own(tmp_path: Path) -> None:
    paths = _frames(tmp_path, science={"EXPTIME": 10}, dark={"value": 5, "EXPTIME": 0})
    with pytest.raises(KeyError, match="the dark's EXPTIME is 0"):
        FitsArray.from_paths([paths["science"]]).dark_correction(Fits.from_path(paths["dark"]))


@pytest.mark.parametrize("workers", [1, 2])
def test_imarith_with_one_of_the_images(tmp_path: Path, workers: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every image minus the first one: the first is used as it was, though it becomes 0 in the same batch."""
    paths = [tmp_path / f"{i}.fits" for i in range(4)]
    for i, path in enumerate(paths):
        fits.PrimaryHDU(np.full((20, 20), 10 * (i + 1), dtype=np.int16)).writeto(path)
    monkeypatch.chdir(tmp_path)
    FitsArray.from_paths(paths, workers=workers).imarith(Fits.from_path("0.fits"), "-")  # the same file, relative
    assert [int(Fits.from_path(path).data()[0, 0]) for path in paths] == [0, 10, 20, 30]
    assert "0.fits" in Fits.from_path(paths[1]).history()[-1]
    memory = FitsArray([_image(5), _image(7)])
    memory.imarith(memory[0], "-")
    assert [float(image.data()[0, 0]) for image in memory] == [0.0, 2.0]


def test_imarith_refuses_partners_that_change(tmp_path: Path) -> None:
    """In place, a pair's other image must not be another image of the batch; copies and itself are fine."""
    paths = [tmp_path / "a.fits", tmp_path / "b.fits"]
    for value, path in enumerate(paths, 1):
        fits.PrimaryHDU(np.full((4, 4), value, dtype=np.int16)).writeto(path)
    before = [path.read_bytes() for path in paths]
    crossed = FitsArray.from_paths(paths[::-1])
    with pytest.raises(ValueError, match="cannot be changed in place and be the other image"):
        FitsArray.from_paths(paths).imarith(crossed, "-")
    assert [path.read_bytes() for path in paths] == before
    made = FitsArray.from_paths(paths).imarith(crossed, "-", save_to=tmp_path / "out")
    assert [float(image.data()[0, 0]) for image in made] == [-1.0, 1.0]
    FitsArray.from_paths(paths).imarith(FitsArray.from_paths(paths), "+")
    assert [float(Fits.from_path(path).data()[0, 0]) for path in paths] == [2.0, 4.0]


def test_align_reference_by_position_or_image(small_header: fits.Header) -> None:
    data = np.random.default_rng(3).normal(100, 5, (10, 10))
    reference = Fits.from_data_header(data, small_header)
    moved = Fits.from_data_header(data, small_header).shift(2, 0)
    images = FitsArray([reference, moved])
    assert images.align(method="wcs") is images  # reference 0, onto a copy taken first
    np.testing.assert_allclose(images[1].data()[:, :-2], data[:, :-2], rtol=1e-6)
    assert "align(reference=Fits('memory_" in images[1].history()[-1]
    other = FitsArray([Fits.from_data_header(data, small_header).shift(0, 1)])
    other.align(Fits.from_data_header(data, small_header), method="wcs")
    np.testing.assert_allclose(other[0].data()[:-1], data[:-1], rtol=1e-6)
    with pytest.raises(IndexError, match="reference=5 is outside"):
        images.align(5)
    with pytest.raises(TypeError, match="reference must be a position"):
        images.align("first")  # type: ignore[arg-type]
