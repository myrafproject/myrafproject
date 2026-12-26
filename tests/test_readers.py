"""Phase 4d: videos (one image per frame) and FITS cubes (one image per plane)."""

import gzip
import io
import json
import os
import struct
import threading
import warnings
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.time import Time

from myraflib import _readers, temp
from myraflib.config import config
from myraflib.errors import Cancelled, CubeError, FileFormatError, OverwriteError
from myraflib.fits import Fits
from myraflib.files import file_stem, frame_names, picture_names
from myraflib.fitsarray import FitsArray

MTIME = Time("2026-03-04T05:06:07", scale="utc")


@pytest.fixture
def video(tmp_path: Path) -> Path:
    """A 3-frame, 10 fps colour video, last modified at ``MTIME``."""
    path = tmp_path / "night.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (8, 6))
    for index in range(3):
        writer.write(np.full((6, 8, 3), 40 * (index + 1), np.uint8))
    writer.release()
    os.utime(path, (MTIME.unix, MTIME.unix))
    return path


@pytest.fixture
def cube_header() -> fits.Header:
    header = fits.Header()
    header["OBJECT"] = "cube"
    header["CTYPE1"], header["CTYPE2"], header["CTYPE3"] = "RA---TAN", "DEC--TAN", "FREQ"
    header["CRPIX1"], header["CRPIX2"], header["CRPIX3"] = 3.0, 3.0, 1.0
    header["CRVAL1"], header["CRVAL2"], header["CRVAL3"] = 10.0, 20.0, 1e9
    header["CDELT1"], header["CDELT2"], header["CDELT3"] = -1e-4, 1e-4, 1e6
    return header


@pytest.fixture
def cube(tmp_path: Path, cube_header: fits.Header) -> Path:
    path = tmp_path / "stack.fits"
    data = np.arange(4 * 5 * 6, dtype=np.int16).reshape(4, 5, 6)
    fits.PrimaryHDU(data, cube_header).writeto(path)
    return path


@pytest.fixture
def temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "tmp"
    config.set("temp.folder", str(folder))
    monkeypatch.setattr(temp, "_session", None)
    monkeypatch.setattr(temp, "_leftovers_checked", False)
    return folder


# ----- video ---------------------------------------------------------------------------


def test_from_video_frames_and_headers(video: Path) -> None:
    frames = FitsArray.from_video(video)
    assert [name.file for name in frames._names] == ["night_00000.fits", "night_00001.fits", "night_00002.fits"]
    first = frames[0]
    assert first.data().shape == (6, 8) and first.data().dtype == np.uint8  # grey
    assert abs(int(frames[2].data()[3, 3]) - 120) <= 3  # JPEG frames are close, not exact
    times = [Time(image.pure_header()["DATE-OBS"], scale="utc") for image in frames]
    assert abs((times[0] - MTIME).to_value(u.s)) < 1e-3  # no stored date: the modification time
    assert (times[2] - times[0]).to_value(u.s) == pytest.approx(0.2, abs=1e-6)
    assert first.pure_header()["EXPTIME"] == pytest.approx(0.1)
    assert frames[1].history()[0].startswith("from_video(path=") and "frame=1" in frames[1].history()[0]


def test_from_video_start_time(video: Path) -> None:
    for start in ("2020-01-01T00:00:00", Time("2020-01-01T00:00:00", scale="utc"), 2458849.5):
        frames = FitsArray.from_video(video, start_time=start)
        assert frames[0].pure_header()["DATE-OBS"] == "2020-01-01T00:00:00.000"
        assert frames[1].pure_header()["DATE-OBS"] == "2020-01-01T00:00:00.100"
    noon = FitsArray.from_video(video, start_time=np.int64(2458850))[0]  # a JD from an array
    assert noon.pure_header()["DATE-OBS"] == "2020-01-01T12:00:00.000"
    with pytest.raises(ValueError, match="is not a time"):
        FitsArray.from_video(video, start_time="yesterday")


def test_bad_videos(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        FitsArray.from_video(tmp_path / "missing.avi")
    junk = tmp_path / "junk.avi"
    junk.write_bytes(b"not a video")
    with pytest.raises(FileFormatError, match="cannot be read as a video"):
        FitsArray.from_video(junk)


@pytest.mark.filterwarnings("ignore::erfa.ErfaWarning")  # reading a JD 0 date back
def test_frame_times_without_a_frame_rate() -> None:
    start = Time("2026-01-01T00:00:00", scale="utc")
    assert (_readers.frame_time(start, 3, None) - start).to_value(u.day) == pytest.approx(3.0)
    assert (_readers.frame_time(start, 3, 4.0) - start).to_value(u.s) == pytest.approx(0.75)
    header = _readers.video_header(Path("v.avi"), 2, Time(0.0, format="jd", scale="utc"), None, None)
    assert "EXPTIME" not in header and Time(header["DATE-OBS"], scale="utc").jd == pytest.approx(2.0)


def test_jd_zero_is_written_quietly() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert _readers.date_obs(Time(0.0, format="jd", scale="utc")).startswith("-04713-11-24T12:00:00")


def _mp4(path: Path, seconds: int, version: int = 0, large: bool = False) -> Path:
    if version == 1:
        mvhd = bytes([1, 0, 0, 0]) + struct.pack(">QQ", seconds, seconds) + bytes(8)
    else:
        mvhd = bytes([0, 0, 0, 0]) + struct.pack(">II", seconds, seconds) + bytes(8)
    inner = struct.pack(">I4s", 8 + len(mvhd), b"mvhd") + mvhd
    if large:  # size 1: a 64-bit size follows the type
        moov = struct.pack(">I4sQ", 1, b"moov", 16 + len(inner))
    else:
        moov = struct.pack(">I4s", 8 + len(inner), b"moov")
    ftyp = struct.pack(">I4s4s", 12, b"ftyp", b"isom")
    path.write_bytes(ftyp + moov + inner)
    return path


def test_mp4_creation_time(tmp_path: Path) -> None:
    seconds = 3_900_000_000  # 2027-08-03, counted from 1904
    expected = Time(_readers._MP4_EPOCH.timestamp() + seconds, format="unix", scale="utc")  # clock seconds
    for version, large in ((0, False), (1, False), (0, True)):
        found = _readers.mp4_creation_time(_mp4(tmp_path / f"v{version}{large}.mp4", seconds, version, large))
        assert found is not None and abs((found - expected).to_value(u.s)) < 1e-3
    assert _readers.mp4_creation_time(_mp4(tmp_path / "unset.mp4", 0)) is None
    (tmp_path / "junk.mp4").write_bytes(b"\x00\x00\x00\x02xx")
    assert _readers.mp4_creation_time(tmp_path / "junk.mp4") is None
    assert _readers.mp4_creation_time(tmp_path / "missing.mp4") is None
    stored, source = _readers.video_start(tmp_path / "v0False.mp4")
    assert source == "file date" and abs((stored - expected).to_value(u.s)) < 1e-3


def test_only_the_boxes_of_a_video_are_read(tmp_path: Path) -> None:
    """The pictures, often gigabytes in front of the date, are skipped."""
    movie = _mp4(tmp_path / "v.mp4", 3_900_000_000).read_bytes()
    pictures = struct.pack(">I4s", 8 + 1_000_000, b"mdat") + bytes(1_000_000)
    read: list[int] = []

    class Counted(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            data = super().read(size)
            read.append(len(data))
            return data

    assert _readers._movie_date(Counted(movie[:12] + pictures + movie[12:])) == 3_900_000_000
    assert sum(read) < 100


def test_video_start_falls_back_to_the_modification_time(video: Path) -> None:
    start, source = _readers.video_start(video)
    assert source == "modification time" and abs((start - MTIME).to_value(u.s)) < 1e-3


# ----- cubes ---------------------------------------------------------------------------


def test_from_cube(cube: Path) -> None:
    planes = FitsArray.from_cube(cube)
    assert len(planes) == 4 and planes._names[3].file == "stack_00003.fits"
    np.testing.assert_array_equal(planes[2].data(), np.arange(120, dtype=np.int16).reshape(4, 5, 6)[2])
    header = planes[2].pure_header()
    assert header["OBJECT"] == "cube" and "NAXIS3" not in header and header["CTYPE3"] == "FREQ"
    assert planes[2].history()[0].startswith("from_cube(path=") and "plane=2" in planes[2].history()[0]
    sky = planes[0].pixels_to_skys([2.0], [2.0])["sky"][0]
    assert sky.ra.deg == pytest.approx(10.0) and sky.dec.deg == pytest.approx(20.0)


def test_cube_in_an_extension(tmp_path: Path, cube_header: fits.Header) -> None:
    path = tmp_path / "ext.fits.gz"
    fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(np.zeros((2, 3, 3), np.float32), cube_header, name="SCI")]
                 ).writeto(path)
    assert len(FitsArray.from_cube(path)) == 2
    assert [name.file for name in FitsArray.from_cube(path, hdu="SCI")._names] == ["ext_00000.fits", "ext_00001.fits"]
    assert _readers.cube_info(path) == (2, 9, 4)
    with pytest.raises(FileFormatError, match="HDU 'NOPE' not found"):
        FitsArray.from_cube(path, hdu="NOPE")


def test_not_a_cube(tmp_path: Path, cube: Path) -> None:
    flat = tmp_path / "flat.fits"
    fits.PrimaryHDU(np.zeros((3, 3))).writeto(flat)
    with pytest.raises(FileFormatError, match="no 3-D image"):
        FitsArray.from_cube(flat)
    with pytest.raises(FileFormatError, match="is not a 3-D image"):
        FitsArray.from_cube(flat, hdu=0)
    with pytest.raises(FileNotFoundError):
        FitsArray.from_cube(tmp_path / "missing.fits")
    with pytest.raises(CubeError, match="a cube, not an image; read it with FitsArray.from_cube"):
        Fits.from_path(cube).data()


def test_a_cut_off_cube_says_so(cube: Path) -> None:
    raw = cube.read_bytes()
    cube.write_bytes(raw[:2900])
    with pytest.raises(FileFormatError, match=f"{cube.name}: the file is incomplete: 2900 of {len(raw)} bytes"):
        FitsArray.from_cube(cube)


def test_a_damaged_cube_gives_no_planes(tmp_path: Path, cube: Path) -> None:
    whole = gzip.compress(cube.read_bytes())
    path, folder = tmp_path / "damaged.fits.gz", tmp_path / "planes"
    path.write_bytes(whole[:-8] + bytes([whole[-8] ^ 1]) + whole[-7:])
    with pytest.raises(FileFormatError, match=rf"{path.name}: cannot be read as FITS \(CRC check failed"):
        FitsArray.from_cube(path, save_to=folder)
    assert not list(folder.iterdir())


def test_cubes_lists_the_3d_images(tmp_path: Path, cube: Path) -> None:
    assert _readers.cubes(cube) == [_readers.Cube(0, "PRIMARY", 4, 6, 5, 2)]
    path = tmp_path / "many.fits"
    fits.HDUList([fits.PrimaryHDU(np.zeros((3, 3))), fits.ImageHDU(np.zeros((2, 3, 4), np.float32), name="SCI"),
                  fits.CompImageHDU(np.zeros((5, 30, 40), np.int16), name="RAW")]).writeto(path)
    assert _readers.cubes(path) == [_readers.Cube(1, "SCI", 2, 4, 3, 4), _readers.Cube(2, "RAW", 5, 40, 30, 2)]
    flat = tmp_path / "flat.fits"
    fits.PrimaryHDU(np.zeros((3, 3))).writeto(flat)
    assert _readers.cubes(flat) == []
    (tmp_path / "junk.fits").write_bytes(b"junk")
    with pytest.raises(FileFormatError, match="cannot be read as FITS"):
        _readers.cubes(tmp_path / "junk.fits")


# ----- pictures, and writing into a folder ------------------------------------------------


@pytest.fixture
def pictures(tmp_path: Path) -> list[Path]:
    paths = [tmp_path / name for name in ("one.png", "two.my.png")]
    for value, path in enumerate(paths, start=1):
        cv2.imwrite(str(path), np.full((6, 8, 3), 50 * value, np.uint8))
    return paths


def test_from_images(pictures: list[Path]) -> None:
    images = FitsArray.from_images(pictures)
    assert [name.file for name in images._names] == ["one.fits", "two.my.fits"] and images.files() == [None, None]
    assert images[1].data()[0, 0] == 100 and images[0].history()[0].startswith("from_image(path=")
    with pytest.raises(ValueError, match="at least one picture"):
        FitsArray.from_images([])


@pytest.mark.usefixtures("temp_folder")
def test_from_images_spills_over_budget(pictures: list[Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)
    files = FitsArray.from_images(pictures).files()
    assert [path.name for path in files if path is not None] == ["00001_one.fits", "00002_two.my.fits"]


@pytest.mark.usefixtures("temp_folder")
def test_readers_write_into_a_folder(video: Path, cube: Path, pictures: list[Path], tmp_path: Path,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)  # yet nothing goes through temporary files
    folder = tmp_path / "new" / "fits"
    made = [FitsArray.from_video(video, save_to=folder), FitsArray.from_cube(cube, save_to=folder),
            FitsArray.from_images(pictures, save_to=folder)]
    names = [frame_names(video, 3), frame_names(cube, 4), picture_names(pictures)]
    assert [images.files() for images in made] == [[folder / name for name in part] for part in names]
    assert not list((tmp_path / "tmp").glob("*"))
    np.testing.assert_array_equal(made[1][1].data(), np.arange(120, dtype=np.int16).reshape(4, 5, 6)[1])


def test_readers_refuse_existing_files_before_writing(cube: Path, tmp_path: Path) -> None:
    folder = tmp_path / "out"
    folder.mkdir()
    taken = folder / "stack_00002.fits"
    taken.write_bytes(b"mine")
    with pytest.raises(OverwriteError, match="stack_00002.fits exists"):
        FitsArray.from_cube(cube, save_to=folder)
    assert list(folder.iterdir()) == [taken] and taken.read_bytes() == b"mine"
    assert len(FitsArray.from_cube(cube, save_to=folder, overwrite=True)) == 4 and taken.stat().st_size > 4


def test_pictures_with_the_same_name_are_refused(pictures: list[Path], tmp_path: Path) -> None:
    cv2.imwrite(str(tmp_path / "one.jpg"), np.zeros((6, 8), np.uint8))
    with pytest.raises(ValueError, match="one.fits"):
        FitsArray.from_images([*pictures, tmp_path / "one.jpg"], save_to=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_cancel_keeps_the_files_written(cube: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cancel, save = threading.Event(), Fits.save

    def save_then_cancel(self: Fits, path: Path, **options: Any) -> Fits:
        cancel.set()
        return save(self, path, **options)

    monkeypatch.setattr(Fits, "save", save_then_cancel)
    with pytest.raises(Cancelled):
        FitsArray.from_cube(cube, save_to=tmp_path / "out", cancel=cancel)
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["stack_00000.fits"]


# ----- over the memory budget -------------------------------------------------------------


@pytest.mark.usefixtures("temp_folder")
def test_readers_spill_over_budget(video: Path, cube: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)
    frames = FitsArray.from_video(video)
    session = temp.session()
    assert all(path is not None and path.parent == session.path / "batch1" for path in frames.files())
    assert frames.files()[0] is not None and frames.files()[0].name == "00001_night_00000.fits"
    planes = FitsArray.from_cube(cube)
    np.testing.assert_array_equal(planes[1].data(), np.arange(120, dtype=np.int16).reshape(4, 5, 6)[1])
    manifest = json.loads((session.path / temp.MANIFEST).read_text(encoding="utf-8"))
    assert [batch["operation"] for batch in manifest["batches"]] == ["from_video", "from_cube"]


@pytest.mark.usefixtures("temp_folder")
def test_more_frames_than_the_video_states(video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)
    monkeypatch.setattr(_readers, "video_info", lambda path: (1, 10.0, 8, 6))
    frames = FitsArray.from_video(video)
    assert len(frames) == 3 and frames._names[2].file == "night_00002.fits"
    manifest = json.loads((temp.session().path / temp.MANIFEST).read_text(encoding="utf-8"))
    assert [frame["finished"] for frame in manifest["batches"][0]["frames"]] == [True] * 3


def test_no_frames(video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_readers, "video_frames", lambda path: iter(()))
    with pytest.raises(FileFormatError, match="no frames"):
        FitsArray.from_video(video)


def test_stem() -> None:
    assert file_stem(Path("a.fits.gz")) == "a" and file_stem(Path("m.mp4")) == "m"
    assert file_stem(Path("my.data.fits")) == "my.data" and file_stem(Path("plain")) == "plain"
