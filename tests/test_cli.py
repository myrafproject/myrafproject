"""The ``myraf`` command line interface, run through ``main(argv)``."""

import json
import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.table import QTable

import myrafcli
from myraflib import _calibration, _convert, _detection, _geometry, _photometry, _timing, protocol, utils
from myraflib.errors import Advice, DisplayError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray
from myrafcli import _common, _complete

SAMPLE = str(Path(utils.__file__).parent / "sample.fits")


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    """Run ``myraf argv`` and return its exit code, stdout and stderr."""
    try:
        code = myrafcli.main(list(argv))
    except SystemExit as exc:
        code = int(exc.code or 0)
    out, err = capsys.readouterr()
    return code, out, err


def rows(out: str) -> list[dict[str, Any]]:
    """Return the rows of ``--format json`` output."""
    result: list[dict[str, Any]] = json.loads(out)["rows"]
    return result


@pytest.fixture
def star_file(tmp_path: Path) -> Path:
    """A 120 x 100 image with three Gaussian stars on a noisy sky, and a header with times and a WCS."""
    yy, xx = np.mgrid[0:100, 0:120]
    data = 100.0 + np.random.default_rng(3).normal(0.0, 1.0, (100, 120))  # sky with noise
    for x, y, flux in ((15, 12, 5000.0), (40, 30, 3000.0), (25, 38, 4000.0)):
        data += flux / (2 * np.pi * 2.0**2) * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 2.0**2))
    header = fits.Header()
    header["CTYPE1"], header["CTYPE2"] = "RA---TAN", "DEC--TAN"
    header["CRPIX1"], header["CRPIX2"] = 30.0, 25.0
    header["CRVAL1"], header["CRVAL2"] = 85.25, -2.45
    header["CD1_1"], header["CD1_2"], header["CD2_1"], header["CD2_2"] = -2e-4, 0.0, 0.0, 2e-4
    header["DATE-OBS"] = "2020-01-01T20:00:00"
    header["EXPTIME"] = 30.0
    header["FILTER"] = "V"
    header["OBJECT"] = "field"
    path = tmp_path / "stars.fits"
    fits.PrimaryHDU(data.astype(np.float32), header).writeto(path)
    return path


@pytest.fixture
def two_files(tmp_path: Path, star_file: Path) -> list[Path]:
    """Two copies of the star image in their own folder, the second in filter R."""
    folder = tmp_path / "frames"
    folder.mkdir()
    first, second = folder / "a.fits", folder / "b.fits"
    with fits.open(star_file) as hdul:
        hdul.writeto(first)
        hdul[0].header["FILTER"] = "R"
        hdul.writeto(second)
    return [first, second]


# ----- the parser ---------------------------------------------------------------------


def test_every_shared_method_and_batch_method_has_a_command() -> None:
    myrafcli.build_parser()
    covered = {method for methods in _common.COMMANDS.values() for method in methods}
    batch = {"from_video", "from_cube", "from_adv", "from_image", "from_images", "hselect", "group_by", "combine",
             "zero_combine", "dark_combine", "flat_combine", "restore", "save"}
    excluded = {"data", "ccd", "coordinate_picker"}  # Python objects, or clicks in a window
    missing = (set(protocol.METHODS) | batch) - excluded - covered
    assert not missing, f"no command for: {', '.join(sorted(missing))}"


def test_choices_match_the_library() -> None:
    assert _complete.OPERATORS == utils.OPERATORS
    assert _complete.INTERPOLANTS == utils.INTERPOLANTS
    assert _complete.BOUNDARIES == utils.BOUNDARIES
    assert _complete.BIN_METHODS == _geometry.BIN_METHODS
    assert _complete.ALIGN_METHODS == _geometry.ALIGN_METHODS
    assert _complete.COMBINE_METHODS == _calibration.COMBINE_METHODS
    assert _complete.REJECTIONS == _calibration.REJECTIONS
    assert _complete.SCALINGS == _calibration.SCALINGS
    assert set(_complete.COMBINE_KINDS) == set(_calibration.PRESETS)
    assert _complete.CENTER_ALGORITHMS == _photometry.CENTER_ALGORITHMS
    assert _complete.SKY_ALGORITHMS == _photometry.SKY_ALGORITHMS
    assert _complete.BACKENDS == (_photometry.METHOD,)
    assert _complete.AIRMASS_TYPES == _timing.AIRMASS_TYPES
    assert _complete.FILE_KINDS == tuple(_convert.KINDS)


def test_help_of_combine_gives_the_library_s_defaults(capsys: pytest.CaptureFixture[str]) -> None:
    text = " ".join(run(capsys, "combine", "--help")[1].split())
    for option, default in (("--exposure-key KEY", _calibration.COMBINE["exposure"]),
                            ("--minreplace VALUE", f"{_calibration.MINREPLACE:g}")):
        assert re.search(rf"{option} [^()]*\(default: {default}\)", text), option


def test_entry_point_allows_global_completion() -> None:
    assert Path(myrafcli.__file__).read_text().startswith("# PYTHON_ARGCOMPLETE_OK")


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys)
    assert code == 0 and "commands:" in out and "phot" in out


def test_unknown_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "nope")
    assert code == 2 and "invalid choice" in err


# ----- errors -------------------------------------------------------------------------


def test_missing_file_is_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "stat", "no_such_file.fits")
    assert code == 1 and out == ""
    assert err.strip() == "myraf: error: no file matches 'no_such_file.fits'"


def test_a_file_that_was_cut_off_is_named(capsys: pytest.CaptureFixture[str], two_files: list[Path]) -> None:
    whole = two_files[1].read_bytes()
    two_files[1].write_bytes(whole[:9000])
    code, _, err = run(capsys, "stat", *map(str, two_files))
    assert code == 1 and err.splitlines()[-1].endswith(
        f"{two_files[1]}: the file is incomplete: 9000 of {len(whole)} bytes")


def test_debug_shows_the_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "--debug", "stat", "no_such_file.fits")
    assert code == 1 and "Traceback" in err and "FileNotFoundError" in err


def test_usage_error_exits_2(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    code, _, err = run(capsys, "ccdproc", str(star_file), "-o", str(tmp_path / "out"))
    assert code == 2 and "give at least one of --zero, --dark or --flat" in err


def test_key_error_message_has_no_quotes(capsys: pytest.CaptureFixture[str], star_file: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise KeyError("no such keyword")

    monkeypatch.setattr(FitsArray, "imstat", fail)
    code, _, err = run(capsys, "stat", str(star_file))
    assert code == 1 and err.strip() == "myraf: error: no such keyword"


def test_ctrl_c_exits_130(capsys: pytest.CaptureFixture[str], star_file: Path,
                          monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(FitsArray, "imstat", interrupt)
    code, _, err = run(capsys, "stat", str(star_file))
    assert code == 130 and "cancelled" in err


def test_broken_pipe_is_not_an_error(capsys: pytest.CaptureFixture[str], star_file: Path,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(_common, "print_table", broken)
    dup2 = []
    monkeypatch.setattr(myrafcli.os, "dup2", lambda *args: dup2.append(args))
    monkeypatch.setattr(myrafcli.sys.stdout, "fileno", lambda: 1, raising=False)
    code, _, _ = run(capsys, "stat", str(star_file))
    assert code == 0 and dup2


def test_log_level(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, _, _ = run(capsys, "--log-level", "debug", "stat", str(star_file))
    assert code == 0


# ----- printing tables ----------------------------------------------------------------


def test_stat_formats(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, out, _ = run(capsys, "stat", str(star_file))
    assert code == 0 and "npix" in out and "12000" in out and "#" not in out  # no positions, no origin line
    code, out, _ = run(capsys, "stat", str(star_file), "--format", "csv")
    assert out.splitlines()[0] == "image,npix,mean,stddev,min,max"
    code, out, _ = run(capsys, "stat", str(star_file), "-f", "json")
    data = json.loads(out)
    assert data["rows"][0]["npix"] == 12000 and "pixel_origin" not in data


def test_empty_table(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, out, _ = run(capsys, "history", str(star_file))
    assert code == 0 and "(no rows)" in out


def test_value_one_based(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, out, _ = run(capsys, "value", str(star_file), "--xy", "15", "12", "-f", "json")
    zero = json.loads(out)
    assert zero["pixel_origin"] == 0 and zero["rows"][0]["x"] == 15
    code, out, _ = run(capsys, "value", str(star_file), "--xy", "16", "13", "--one-based", "-f", "json")
    one = json.loads(out)
    assert one["pixel_origin"] == 1 and one["rows"][0]["x"] == 16
    assert one["rows"][0]["value"] == pytest.approx(zero["rows"][0]["value"])


def test_origin_line_in_table_and_csv(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    _, out, _ = run(capsys, "value", str(star_file), "--xy", "1", "1")
    assert out.startswith("# pixel positions count from 0 (add 1 for IRAF/DS9)")
    _, out, _ = run(capsys, "value", str(star_file), "--xy", "1", "1", "--one-based", "-f", "csv")
    assert out.startswith("# pixel positions count from 1 (IRAF/DS9)")


# ----- header commands ----------------------------------------------------------------


def test_header(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, out, _ = run(capsys, "header", str(star_file), "-f", "json")
    assert list(rows(out)[0]) == ["image", "key", "value", "comment"]
    found = {row["key"]: row["value"] for row in rows(out)}
    assert code == 0 and found["FILTER"] == "V" and found["EXPTIME"] == 30.0  # values keep their types
    code, out, _ = run(capsys, "header", str(star_file), "--cards")
    assert out.startswith(f"# {star_file}") and "FILTER  = 'V       '" in out


def test_hedit_set_delete_and_history(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "edited"
    code, _, err = run(capsys, "hedit", str(star_file), "-k", "OBSERVER", "-v", "Ali", "-k", "GAIN", "-v", "1.5",
                       "-c", "who", "-c", "e/ADU", "-o", str(out_dir))
    assert code == 0 and "wrote 1 image(s)" in err
    header = fits.getheader(out_dir / "stars.fits")
    assert header["OBSERVER"] == "Ali" and header["GAIN"] == 1.5 and header.comments["GAIN"] == "e/ADU"

    code, _, _ = run(capsys, "hedit", str(out_dir / "stars.fits"), "-k", "GAIN", "--delete", "-o", str(out_dir),
                     "--overwrite", "-q")
    assert code == 0 and "GAIN" not in fits.getheader(out_dir / "stars.fits")

    code, out, _ = run(capsys, "hedit", str(star_file), "-k", "COPY", "-v", "FILTER", "--value-is-key", "-o",
                       str(tmp_path / "copy"), "-q")
    assert code == 0 and fits.getheader(tmp_path / "copy" / "stars.fits")["COPY"] == "V"

    code, out, _ = run(capsys, "history", str(out_dir / "stars.fits"), "-f", "json")
    entries = [row["history"] for row in rows(out)]
    assert len(entries) == 2 and entries[1].startswith("hedit(keys=['GAIN']")


def test_hedit_in_place(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, _, err = run(capsys, "hedit", str(star_file), "-k", "OBSERVER", "-v", "Ali", "-c", "MYRaf adds it")
    assert code == 0 and "changed 1 image(s) in place" in err
    header = fits.getheader(star_file)
    assert header["OBSERVER"] == "Ali" and header.comments["OBSERVER"] == "MYRaf adds it"
    code, _, err = run(capsys, "hedit", str(star_file), "-k", "A", "-v", "1", "--overwrite")
    assert code == 2 and "--overwrite needs --output-dir" in err


def test_hedit_refuses_existing_files_without_overwrite(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, _, err = run(capsys, "hedit", str(star_file), "-k", "A", "-v", "1", "-o", str(star_file.parent))
    assert code == 1 and "use --overwrite" in err and "overwrite=True" not in err


def test_a_copy_is_advised_with_the_option_for_it(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    path = tmp_path / "a.fits.bz2"
    fits.writeto(path, np.ones((4, 4), np.int16))
    code, _, err = run(capsys, "hedit", str(path), "-k", "A", "-v", "1")
    assert code == 1 and err.endswith("a bzip2 file cannot be edited in place; write a copy (--output-dir)\n")


@pytest.mark.parametrize(("argv", "message"), [
    (["-k", "A"], "one --value for each --key"),
    (["-k", "A", "-v", "1", "--delete"], "--delete takes no --value"),
    (["-k", "A", "-v", "1", "-c", "x", "-c", "y"], "one --comment for each --key"),
])
def test_hedit_usage_errors(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path, argv: list[str],
                            message: str) -> None:
    code, _, err = run(capsys, "hedit", str(star_file), *argv, "-o", str(tmp_path / "out"))
    assert code == 2 and message in err


def test_hselect_and_group(capsys: pytest.CaptureFixture[str], two_files: list[Path]) -> None:
    pattern = str(two_files[0].parent / "*.fits")
    code, out, _ = run(capsys, "hselect", pattern, "-k", "FILTER", "EXPTIME", "NOPE", "-f", "json")
    found = rows(out)
    assert code == 0 and [row["key"] for row in found] == ["FILTER", "EXPTIME", "NOPE"] * 2
    assert [row["value"] for row in found] == ["V", 30.0, None, "R", 30.0, None]
    code, out, _ = run(capsys, "hselect", pattern, "-k", "FILTER", "-k", "EXPTIME", "NOPE", "-f", "json")
    assert code == 0 and [row["key"] for row in rows(out)] == ["FILTER", "EXPTIME", "NOPE"] * 2  # -k repeated

    code, out, _ = run(capsys, "group", pattern, "-k", "FILTER", "-k", "EXPTIME", "-f", "json")
    assert [group["values"] for group in json.loads(out)["groups"]] == [
        {"FILTER": "V", "EXPTIME": 30.0}, {"FILTER": "R", "EXPTIME": 30.0}]

    code, out, _ = run(capsys, "group", pattern, "-k", "filter", "-f", "json")
    groups = json.loads(out)["groups"]
    assert code == 0 and [group["values"] for group in groups] == [{"FILTER": "V"}, {"FILTER": "R"}]
    assert [group["images"] for group in groups] == [[str(two_files[0])], [str(two_files[1])]]

    code, out, _ = run(capsys, "group", pattern, "-k", "FILTER")
    assert out.startswith("# group 1: FILTER='V' (1 image(s))") and "# group 2: FILTER='R'" in out
    assert "comment" not in out and str(two_files[1]) in out
    code, out, _ = run(capsys, "group", pattern, "-k", "FILTER", "-f", "csv")
    assert out.splitlines()[:3] == ["# group 1: FILTER='V' (1 image(s))", "image", str(two_files[0])]


def test_several_patterns(capsys: pytest.CaptureFixture[str], two_files: list[Path], star_file: Path) -> None:
    code, out, _ = run(capsys, "stat", str(two_files[0]), str(star_file), "-f", "json")
    assert code == 0 and len(rows(out)) == 2


def test_hcalc_shift(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    code, _, _ = run(capsys, "hcalc", "shift", str(star_file), "--amount", "30", "--unit", "min", "-o",
                     str(tmp_path / "out"))
    assert code == 0
    assert fits.getheader(tmp_path / "out" / "stars.fits")["MY-DATE"] == "2020-01-01T20:30:00.000"


def test_hcalc_timing_print_and_write(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    site = ["--site", "40", "30", "1000", "--target", "05:41:00 -02:27:00"]
    code, out, _ = run(capsys, "hcalc", "timing", str(star_file), *site, "-f", "json")
    row = rows(out)[0]
    assert list(row) == ["image", "MY-JD", "MY-HJD", "MY-BJD", "MY-ARMSS", "altitude"]  # named as the header keys
    assert code == 0 and row["MY-JD"] == pytest.approx(2458850.333506944, abs=1e-6)
    assert row["MY-ARMSS"] > 1 and row["MY-HJD"] != row["MY-JD"]
    header = fits.getheader(star_file)
    assert all(header[key] == pytest.approx(row[key]) for key in ("MY-JD", "MY-HJD", "MY-BJD", "MY-ARMSS"))

    code, _, _ = run(capsys, "hcalc", "timing", str(star_file), *site, "--iraf-keys", "-o", str(tmp_path / "w"))
    header = fits.getheader(tmp_path / "w" / "stars.fits")
    assert code == 0 and header["JD"] == pytest.approx(row["MY-JD"]) and "AIRMASS" in header

    code, out, _ = run(capsys, "hcalc", "timing", str(star_file), *site, "--sec-z", "--airmass", "middle",
                       "-f", "json")
    assert rows(out)[0]["MY-ARMSS"] != row["MY-ARMSS"]


def test_hcalc_timing_named_observatory(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    run(capsys, "observatory", "add", "Home", "--lat", "40", "--lon", "30", "--height", "1000")
    code, out, _ = run(capsys, "hcalc", "timing", str(star_file), "--location", "Home", "--target",
                       "05:41:00 -02:27:00", "-f", "json")
    assert code == 0 and rows(out)[0]["altitude"] > 0


def test_hcalc_timing_writes_in_place_unless_dry_run(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    site = ("--site", "40", "30", "0", "--target", "05:41:00 -02:27:00")
    code, out, _ = run(capsys, "hcalc", "timing", str(star_file), *site, "--dry-run", "-f", "json")
    assert code == 0 and rows(out)[0]["MY-JD"] > 0 and "MY-JD" not in fits.getheader(star_file)
    code, _, err = run(capsys, "hcalc", "timing", str(star_file), *site, "--dry-run", "--iraf-keys")
    assert code == 2 and "--dry-run changes no file" in err
    code, out, err = run(capsys, "hcalc", "timing", str(star_file), *site, "--iraf-keys", "-f", "json")
    header = fits.getheader(star_file)
    assert list(rows(out)[0]) == ["image", "JD", "HJD", "MY-BJD", "AIRMASS", "altitude"]
    assert code == 0 and "changed 1 image(s) in place" in err and header["JD"] == pytest.approx(rows(out)[0]["JD"])


@pytest.mark.parametrize("command", [("timing", "--site", "40", "30", "0", "--target", "05:41:00 -02:27:00"),
                                     ("shift", "--amount", "1")])
def test_hcalc_changes_no_file_when_one_has_no_date(capsys: pytest.CaptureFixture[str], two_files: list[Path],
                                                    command: tuple[str, ...]) -> None:
    fits.delval(two_files[1], "DATE-OBS")
    before = [path.read_bytes() for path in two_files]
    code, out, err = run(capsys, "hcalc", command[0], *map(str, two_files), *command[1:], "--workers", "1")
    assert code == 1 and out == "" and f"error: {two_files[1]}: the header has no " in err and "DATE-OBS" in err
    assert [path.read_bytes() for path in two_files] == before


def test_hcalc_timing_calculates_once(capsys: pytest.CaptureFixture[str], two_files: list[Path],
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    calculated: list[Any] = []
    timing = _timing.timing
    monkeypatch.setattr(_timing, "timing", lambda *args, **options: calculated.append(args) or timing(*args, **options))
    code, out, _ = run(capsys, "hcalc", "timing", *map(str, two_files), "--site", "40", "30", "0", "--target",
                       "05:41:00 -02:27:00", "--workers", "1", "-f", "json")
    assert code == 0 and len(calculated) == 2
    assert [fits.getval(path, "MY-JD") for path in two_files] == [row["MY-JD"] for row in rows(out)]


# ----- arithmetic and geometry --------------------------------------------------------


@pytest.mark.parametrize(("operator", "factor"), [("*", 2.0), ("mul", 2.0), ("+", None), ("pow", None)])
def test_arith_with_a_number(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path, operator: str,
                             factor: float | None) -> None:
    code, _, _ = run(capsys, "arith", str(star_file), operator, "2", "-o", str(tmp_path / "out"))
    assert code == 0
    result = fits.getdata(tmp_path / "out" / "stars.fits", memmap=False)
    original = fits.getdata(star_file, memmap=False)
    expected = {"*": original * 2, "mul": original * 2, "+": original + 2, "pow": original**2}[operator]
    np.testing.assert_allclose(result, expected, rtol=1e-6)


def test_arith_with_images(capsys: pytest.CaptureFixture[str], two_files: list[Path], star_file: Path,
                           tmp_path: Path) -> None:
    pattern = str(two_files[0].parent / "*.fits")
    code, _, _ = run(capsys, "arith", pattern, "-", str(star_file), "-o", str(tmp_path / "one"))
    assert code == 0 and np.all(fits.getdata(tmp_path / "one" / "b.fits", memmap=False) == 0)
    code, _, _ = run(capsys, "arith", pattern, "/", pattern, "--reverse", "-o", str(tmp_path / "pairs"))
    assert code == 0 and np.all(fits.getdata(tmp_path / "pairs" / "a.fits", memmap=False) == 1)


@pytest.mark.parametrize("argv", [
    ["bin", "--factor", "2"],
    ["bin", "--factor", "2", "1", "--method", "sum"],
    ["crop", "--x", "1", "--y", "2", "--width", "10", "--height", "8"],
    ["rotate", "-d", "90"],
    ["shift", "--dx", "1.5", "--dy", "-2", "--boundary", "constant", "--constant", "7"],
    ["shift", "--dx", "0.5", "--dy", "0.5", "--interpolant", "poly3", "--match-iraf"],
])
def test_geometry(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path, argv: list[str]) -> None:
    command, *options = argv
    code, _, err = run(capsys, command, str(star_file), *options, "-o", str(tmp_path / "out"))
    assert code == 0, err
    assert (tmp_path / "out" / "stars.fits").is_file()


def test_bin_shape_and_too_many_factors(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    run(capsys, "bin", str(star_file), "--factor", "2", "5", "-o", str(tmp_path / "out"))
    assert fits.getdata(tmp_path / "out" / "stars.fits", memmap=False).shape == (20, 60)
    code, _, err = run(capsys, "bin", str(star_file), "--factor", "1", "2", "3", "-o", str(tmp_path / "bad"))
    assert code == 2 and "one bin factor, or two" in err


def test_crop_one_based(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    run(capsys, "crop", str(star_file), "--x", "11", "--y", "6", "--width", "4", "--height", "3", "--one-based",
        "-o", str(tmp_path / "one"))
    run(capsys, "crop", str(star_file), "--x", "10", "--y", "5", "--width", "4", "--height", "3",
        "-o", str(tmp_path / "zero"))
    np.testing.assert_array_equal(fits.getdata(tmp_path / "one" / "stars.fits", memmap=False),
                                  fits.getdata(tmp_path / "zero" / "stars.fits", memmap=False))


def test_fast_path_refuses_iraf_only_interpolant(capsys: pytest.CaptureFixture[str], star_file: Path,
                                                 tmp_path: Path) -> None:
    code, _, err = run(capsys, "shift", str(star_file), "--dx", "1", "--dy", "1", "--interpolant", "sinc",
                       "-o", str(tmp_path / "out"))
    assert code == 1 and "or --match-iraf" in err


def test_align(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    run(capsys, "shift", str(star_file), "--dx", "2", "--dy", "1", "-o", str(tmp_path / "moved"))
    code, _, err = run(capsys, "align", str(tmp_path / "moved" / "stars.fits"), "-r", str(star_file), "--method",
                       "wcs", "-o", str(tmp_path / "aligned"))
    assert code == 0, err
    aligned = fits.getdata(tmp_path / "aligned" / "stars.fits", memmap=False)
    np.testing.assert_allclose(aligned[5:-5, 5:-5], fits.getdata(star_file, memmap=False)[5:-5, 5:-5], rtol=1e-4)


def test_align_reference_must_exist(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    code, _, err = run(capsys, "align", str(star_file), "-r", str(tmp_path / "none.fits"), "-o", str(tmp_path))
    assert code == 1 and "no such file" in err


# ----- calibration --------------------------------------------------------------------


@pytest.fixture
def frames(tmp_path: Path) -> Path:
    """A folder of three 20 x 20 frames: bias 100, dark 10/s over 10 s, flat 1000, with EXPTIME."""
    folder = tmp_path / "raw"
    folder.mkdir()
    rng = np.random.default_rng(1)
    for name, level, exptime in (("bias", 100.0, 0.0), ("dark", 200.0, 10.0), ("flat", 1100.0, 1.0),
                                 ("science", 1300.0, 10.0)):
        for index in range(3):
            data = (level + rng.normal(0, 1, (20, 20))).astype(np.float32)
            fits.PrimaryHDU(data, fits.Header({"EXPTIME": exptime})).writeto(folder / f"{name}{index}.fits")
    return folder


def test_combine_presets_and_ccdproc(capsys: pytest.CaptureFixture[str], frames: Path, tmp_path: Path) -> None:
    zero, dark, flat = (str(tmp_path / f"master_{kind}.fits") for kind in ("zero", "dark", "flat"))
    assert run(capsys, "combine", str(frames / "bias*.fits"), "--kind", "zero", "--output", zero)[0] == 0
    assert run(capsys, "combine", str(frames / "dark*.fits"), "--kind", "dark", "--output", dark)[0] == 0
    assert run(capsys, "combine", str(frames / "flat*.fits"), "--kind", "flat", "--reject", "none",
               "--output", flat)[0] == 0
    assert np.median(fits.getdata(zero, memmap=False)) == pytest.approx(100, abs=1)

    code, _, err = run(capsys, "ccdproc", str(frames / "science*.fits"), "--zero", zero, "--dark", dark,
                       "--flat", flat, "--exposure", "EXPTIME", "-o", str(tmp_path / "reduced"))
    assert code == 0, err
    header = fits.getheader(tmp_path / "reduced" / "science0.fits")
    assert {"ZEROCOR", "DARKCOR", "FLATCOR"} <= set(header)

    code, _, err = run(capsys, "ccdproc", str(tmp_path / "reduced" / "science0.fits"), "--zero", zero, "-o",
                       str(tmp_path / "again"))
    assert code == 1 and "already zero corrected" in err
    code, _, _ = run(capsys, "ccdproc", str(tmp_path / "reduced" / "science0.fits"), "--zero", zero, "--force",
                     "--exposure", "none", "-o", str(tmp_path / "again"))
    assert code == 0


def test_combine_flats_with_dead_pixels(capsys: pytest.CaptureFixture[str], frames: Path, tmp_path: Path) -> None:
    for path in frames.glob("flat*.fits"):
        with fits.open(path, mode="update") as hdul:
            hdul[0].data[4, 5] = -3
    given, out = [str(frames / "flat*.fits"), "--kind", "flat", "--reject", "none"], tmp_path / "flat.fits"
    assert run(capsys, "combine", *given, "--output", str(out))[0] == 0
    assert fits.getdata(out, memmap=False)[4, 5] == pytest.approx(1, abs=0.01)
    assert run(capsys, "combine", *given, "--minreplace", "50", "--output", str(out), "--overwrite")[0] == 0
    assert fits.getdata(out, memmap=False)[4, 5] == pytest.approx(50, abs=0.5)
    code, _, err = run(capsys, "combine", str(frames / "bias*.fits"), "--minreplace", "50", "--output",
                       str(tmp_path / "zero.fits"))
    assert code == 2 and "--minreplace is for --kind flat only" in err and not (tmp_path / "zero.fits").exists()


def test_combine_plain_with_options(capsys: pytest.CaptureFixture[str], frames: Path, tmp_path: Path) -> None:
    out = tmp_path / "median.fits"
    code, _, err = run(capsys, "combine", str(frames / "bias*.fits"), "--method", "median", "--reject", "minmax",
                       "--nlow", "1", "--nhigh", "1", "--output", str(out))
    assert code == 0, err
    history = Fits.from_path(out).history()
    assert "method='median'" in history[-1] and "nlow=1" in history[-1]
    code, _, err = run(capsys, "combine", str(frames / "bias*.fits"), "--output", str(out))
    assert code == 1 and "myraf: error:" in err
    code, _, _ = run(capsys, "combine", str(frames / "bias*.fits"), "--output", str(out), "--overwrite")
    assert code == 0


def test_clean(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    kernel = tmp_path / "kernel.txt"
    np.savetxt(kernel, np.ones((3, 3)) / 9)
    npy = tmp_path / "kernel.npy"
    np.save(npy, np.ones((3, 3)) / 9)
    code, _, err = run(capsys, "clean", str(star_file), "--no-sepmed", "--no-gain-apply", "--niter", "1",
                       "--fsmode", "convolve", "--psfk", str(kernel), "-o", str(tmp_path / "out"))
    assert code == 0, err
    entry = Fits.from_path(tmp_path / "out" / "stars.fits").history()[-1]
    assert "sepmed=False" in entry and "gain_apply=False" in entry and "psfk=array(shape=(3, 3)" in entry
    code, _, err = run(capsys, "clean", str(star_file), "--niter", "1", "--psfk", str(npy), "-o",
                       str(tmp_path / "npy"))
    assert code == 0, err


# ----- detection and photometry -------------------------------------------------------


def test_extract_daofind_and_phot_from_a_table(capsys: pytest.CaptureFixture[str], star_file: Path,
                                               tmp_path: Path) -> None:
    code, out, _ = run(capsys, "extract", str(star_file), "--box-size", "16", "-f", "csv")
    assert code == 0 and out.startswith("# pixel positions count from 0")
    sources = tmp_path / "sources.csv"
    sources.write_text(out)
    table = QTable.read(sources, format="ascii.csv", comment="#")
    assert len(table) == 3 and {"sky_centroid_ra", "sky_centroid_dec"} <= set(table.colnames)

    code, out, _ = run(capsys, "daofind", str(star_file), "--fwhm", "4.7", "--sigma", "1", "--threshold", "50",
                       "--sharpness", "0", "2", "--roundness", "-2", "2", "-f", "json")
    assert code == 0 and len(rows(out)) == 3

    code, out, _ = run(capsys, "phot", str(star_file), "-p", str(sources), "-a", "3", "5", "--itime", "EXPTIME",
                       "--headers", "FILTER", "-f", "json")
    measured = rows(out)
    assert code == 0 and len(measured) == 6 and measured[0]["FILTER_hea"] == "V"
    code, out, _ = run(capsys, "phot", str(star_file), "-p", str(sources), "-a", "3", "-a", "5", "--itime", "EXPTIME",
                       "--headers", "FILTER", "--headers", "EXPTIME", "-f", "json")
    measured = rows(out)  # repeated -a and --headers add up
    assert code == 0 and len(measured) == 6 and {"FILTER_hea", "EXPTIME_hea"} <= set(measured[0])
    code, out, _ = run(capsys, "phot", str(star_file), "-p", str(sources), "-a", "5", "-f", "json")
    assert code == 0 and len(rows(out)) == 3  # -a replaces the default 3, not adds to it


def test_extract_one_based(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    _, zero, _ = run(capsys, "extract", str(star_file), "--box-size", "16", "-f", "json")
    _, one, _ = run(capsys, "extract", str(star_file), "--box-size", "16", "--one-based", "-f", "json")
    assert rows(one)[0]["x_centroid"] == pytest.approx(rows(zero)[0]["x_centroid"] + 1)


def test_phot_xy_sky_and_one_based(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    _, out, _ = run(capsys, "phot", str(star_file), "--xy", "15", "12", "--calgorithm", "centroid", "-f", "json")
    zero = rows(out)[0]
    _, out, _ = run(capsys, "phot", str(star_file), "--xy", "16", "13", "--one-based", "--calgorithm", "centroid",
                    "-f", "json")
    one = rows(out)[0]
    assert one["x"] == 16 and one["flux"] == pytest.approx(zero["flux"])
    sky = f"{zero['ra']} {zero['dec']}"
    code, out, err = run(capsys, "phot", str(star_file), "--sky", sky, "-f", "json")
    assert code == 0, err
    assert rows(out)[0]["x"] == pytest.approx(zero["x_centroid"], abs=1e-6)  # ra/dec are the centroid's


def test_phot_positions_from_ra_dec_table(capsys: pytest.CaptureFixture[str], star_file: Path,
                                          tmp_path: Path) -> None:
    _, out, _ = run(capsys, "p2s", str(star_file), "--xy", "15", "12", "-f", "csv")
    table = tmp_path / "sky.csv"
    table.write_text("\n".join(line for line in out.splitlines() if not line.startswith("#")).replace(
        "image,x,y,", "image,px,py,"))
    code, out, err = run(capsys, "phot", str(star_file), "-p", str(table), "-f", "json")
    assert code == 0, err
    assert rows(out)[0]["x"] == pytest.approx(15, abs=1e-6)


def test_phot_reads_tables_with_units(capsys: pytest.CaptureFixture[str], star_file: Path,
                                      sky_tables: Callable[[SkyCoord], list[Path]]) -> None:
    for table in sky_tables(Fits.from_path(star_file).pixels_to_skys([15.0, 40.0], [12.0, 30.0])["sky"]):
        code, out, err = run(capsys, "phot", str(star_file), "-p", str(table), "-f", "json")
        assert code == 0, (table.name, err)
        assert [round(row[name], 3) for row in rows(out) for name in ("x", "y")] == [15, 12, 40, 30], table.name
        assert err == f"{table}: left out 1 row(s) without a position\n"


def test_the_sky_of_photometry_is_not_a_position(capsys: pytest.CaptureFixture[str], star_file: Path,
                                                 tmp_path: Path) -> None:
    measured = Fits.from_path(star_file).photometry([15.0], [12.0])
    assert {"ra", "dec", "sky"} <= set(measured.colnames)
    table = tmp_path / "measured.csv"
    measured["id", "ra", "dec", "sky"].write(table)
    code, out, err = run(capsys, "phot", str(star_file), "-p", str(table), "-f", "json")
    assert code == 0, err
    assert (rows(out)[0]["x"], rows(out)[0]["y"]) == pytest.approx((15, 12), abs=1e-6)
    code, _, err = run(capsys, "p2s", str(star_file), "-p", str(table))
    assert code == 2 and f"{table}: it has sky positions, and pixels are needed" in err


@pytest.mark.parametrize(("origin", "first"), [([], 15), (["--one-based"], 14)])
def test_rows_without_a_pixel_are_left_out(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path,
                                           origin: list[str], first: int) -> None:
    table = tmp_path / "xy.csv"
    table.write_text("x,y\n15,12\n40,\n,30\n25,38\n", encoding="utf-8")  # y is missing, x is missing
    code, out, err = run(capsys, "phot", str(star_file), "-p", str(table), "-f", "csv", *origin)
    assert code == 0 and "left out 2 row(s) without a position" in err
    code, out, err = run(capsys, "p2s", str(star_file), "-p", str(table), "-f", "json", "--quiet", *origin)
    assert code == 0 and err == "" and len(rows(out)) == 2
    sky = Fits.from_path(star_file).pixels_to_skys(first, first - 3)["sky"][0]
    assert rows(out)[0]["ra"] == pytest.approx(sky.ra.deg)


def test_phot_positions_errors(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    code, _, err = run(capsys, "phot", str(star_file))
    assert code == 2 and "give positions with --xy, --positions or --sky" in err
    code, _, err = run(capsys, "phot", str(star_file), "--xy", "1", "1", "--sky", "1 1")
    assert code == 2 and "not with --xy and --sky" in err
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    code, _, err = run(capsys, "phot", str(star_file), "-p", str(bad))
    assert code == 2 and f"{bad}: no x/y" in err
    bad.write_text("ra,dec\na,b\n")
    code, _, err = run(capsys, "phot", str(star_file), "-p", str(bad))
    assert code == 1 and "cannot read the coordinates" in err
    code, _, err = run(capsys, "phot", str(star_file), "-p", str(tmp_path / "missing.csv"))
    assert code == 1 and "no such file" in err
    code, _, err = run(capsys, "phot", str(star_file), "--xy", "1", "1", "--reference", "1")
    assert code == 2 and "--reference needs --track" in err


def test_phot_tracking(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    run(capsys, "shift", str(star_file), "--dx", "2", "--dy", "1", "-o", str(tmp_path / "moved"))
    frames = [str(star_file), str(tmp_path / "moved" / "stars.fits")]
    code, out, err = run(capsys, "phot", *frames, "--track", "--xy", "15", "12", "--xy", "40", "30", "-f", "json")
    assert code == 0, err
    measured = rows(out)
    assert [(row["order"], row["id"]) for row in measured] == [(1, 1), (1, 2), (2, 1), (2, 2)]
    assert measured[2]["x"] == pytest.approx(17, abs=0.1)  # the star moved with the frame
    code, out, err = run(capsys, "phot", *frames, "--track", "--reference", str(star_file), "--xy", "15", "12",
                         "-f", "json")
    assert code == 0, err
    assert [row["id"] for row in rows(out)] == [1, 1]


def test_background(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    code, out, _ = run(capsys, "background", str(star_file), "--box-size", "10", "-f", "json")
    assert code == 0 and rows(out)[0]["background"] == pytest.approx(100, abs=5)
    code, _, _ = run(capsys, "background", str(star_file), "--box-size", "10", "-o", str(tmp_path / "bg"))
    assert code == 0 and fits.getdata(tmp_path / "bg" / "stars.fits", memmap=False).shape == (100, 120)
    code, _, _ = run(capsys, "background", str(star_file), "--box-size", "10", "--rms", "-o", str(tmp_path / "bg"),
                     "--overwrite")
    assert code == 0 and np.median(fits.getdata(tmp_path / "bg" / "stars.fits", memmap=False)) < 5


# ----- astrometry ---------------------------------------------------------------------


def test_p2s_and_s2p_round_trip(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, out, _ = run(capsys, "p2s", str(star_file), "--xy", "10", "20", "-f", "json")
    sky = rows(out)[0]
    assert code == 0 and {"ra", "dec"} <= set(sky)
    code, out, _ = run(capsys, "s2p", str(star_file), "--ra", str(sky["ra"]), "--dec", str(sky["dec"]), "-f", "json")
    back = rows(out)[0]
    assert back["x"] == pytest.approx(10) and back["y"] == pytest.approx(20)
    code, out, _ = run(capsys, "s2p", str(star_file), "--ra", str(sky["ra"]), "--ra", str(sky["ra"]),
                       "--dec", str(sky["dec"]), "--dec", str(sky["dec"]), "-f", "json")
    assert code == 0 and len(rows(out)) == 2  # repeated --ra and --dec add up
    code, out, _ = run(capsys, "s2p", str(star_file), "--sky", f"{sky['ra']} {sky['dec']}", "--one-based",
                       "-f", "json")
    assert rows(out)[0]["x"] == pytest.approx(11)


def test_s2p_usage_errors(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    assert run(capsys, "s2p", str(star_file))[0] == 2
    code, _, err = run(capsys, "s2p", str(star_file), "--sky", "1 1", "--ra", "1", "--dec", "1")
    assert code == 2 and "not both" in err


def test_map2sky_and_solve_call_the_library(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, Any] = {}

    def map_to_sky(self: FitsArray, server: str | None) -> QTable:
        calls["server"] = server
        return QTable({"image": self.labels(), "name": ["M42"], "x": [1.0], "y": [2.0]})

    def solve_field(self: FitsArray, api_key: str | None, timeout: int, force: bool,
                    save_to: str | None = None) -> FitsArray:
        calls.update(api_key=api_key, timeout=timeout, force=force)
        return self.hedit("SOLVED", True, save_to=save_to)

    monkeypatch.setattr(FitsArray, "map_to_sky", map_to_sky)
    monkeypatch.setattr(FitsArray, "solve_field", solve_field)
    code, out, _ = run(capsys, "map2sky", str(star_file), "-f", "json")
    assert code == 0 and rows(out)[0]["name"] == "M42" and calls.pop("server") is None
    code, _, _ = run(capsys, "map2sky", str(star_file), "--server", "simbad.idia.ac.za")
    assert code == 0 and calls.pop("server") == "simbad.idia.ac.za"
    code, _, _ = run(capsys, "solve", str(star_file), "--api-key", "abc", "--timeout", "5", "--force-image-upload",
                     "-o", str(tmp_path / "solved"))
    assert code == 0 and calls == {"api_key": "abc", "timeout": 5, "force": True}
    assert fits.getheader(tmp_path / "solved" / "stars.fits")["SOLVED"] is True


def test_map2sky_refuses_an_unknown_server(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, out, err = run(capsys, "map2sky", str(star_file), "--server", "simbad.example.org")
    assert code == 1 and out == "" and "use one of 'simbad.cds.unistra.fr'" in err
    assert len(err.strip().splitlines()) == 1
    assert "simbad.idia.ac.za" in _complete.simbad_servers()


# ----- show ---------------------------------------------------------------------------


def test_show_to_files(capsys: pytest.CaptureFixture[str], two_files: list[Path], tmp_path: Path) -> None:
    png = tmp_path / "one.png"
    code, _, err = run(capsys, "show", str(two_files[0]), "--output", str(png), "--xy", "15", "12", "--no-scale")
    assert code == 0 and png.read_bytes()[:4] == b"\x89PNG" and "wrote" in err
    gif = tmp_path / "all.gif"
    code, _, _ = run(capsys, "show", str(two_files[0].parent / "*.fits"), "--output", str(gif), "--interval", "50")
    assert code == 0 and gif.read_bytes()[:3] == b"GIF"


def test_show_without_a_display(capsys: pytest.CaptureFixture[str], star_file: Path,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    def no_window(notebook: bool = False) -> None:
        raise DisplayError("no window can be opened here", advice=Advice("save to a file instead ({})", "output", ...))

    monkeypatch.setattr(utils.Checker, "display", staticmethod(no_window))
    code, out, err = run(capsys, "show", str(star_file))
    assert code == 1 and out == "" and "save to a file instead (--output)" in err and len(err.strip().splitlines()) == 1


# ----- converting ---------------------------------------------------------------------


def test_from_image(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    import cv2

    for name in ("one", "two"):
        cv2.imwrite(str(tmp_path / f"{name}.png"), np.full((6, 8, 3), 50, np.uint8))
    code, _, err = run(capsys, "from-image", str(tmp_path / "*.png"), "-o", str(tmp_path / "fits"))
    assert code == 0 and "wrote 2 image(s)" in err
    assert fits.getdata(tmp_path / "fits" / "one.fits", memmap=False).shape == (6, 8)
    code, _, err = run(capsys, "from-image", str(tmp_path / "*.jpg"), "-o", str(tmp_path / "fits"))
    assert code == 1 and "no file matches" in err


def test_from_video_and_cube(capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
                             tmp_path: Path) -> None:
    import cv2

    video = tmp_path / "night.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (8, 6))
    for index in range(3):
        writer.write(np.full((6, 8, 3), 40 * (index + 1), np.uint8))
    writer.release()
    code, _, err = run(capsys, "from-video", str(video), "--start-time", "2459000.5", "-o", str(tmp_path / "v"))
    assert code == 0 and "wrote 3 frame(s)" in err
    assert fits.getheader(tmp_path / "v" / "night_00001.fits")["DATE-OBS"].startswith("2020-05-31T00:00:00.1")

    cube = tmp_path / "stack.fits"
    fits.PrimaryHDU(np.arange(2 * 3 * 4, dtype=np.int16).reshape(2, 3, 4)).writeto(cube)
    code, _, err = run(capsys, "from-cube", str(cube), "--hdu", "0", "-o", str(tmp_path / "c"))
    assert code == 0 and "wrote 2 plane(s)" in err
    assert fits.getdata(tmp_path / "c" / "stack_00001.fits", memmap=False).shape == (3, 4)
    assert "all have the same time" in caplog.text
    caplog.clear()
    code, _, err = run(capsys, "from-cube", str(cube), "--step", "0.5", "--start-time", "2459000.5", "-o",
                       str(tmp_path / "t"))
    assert code == 0 and "wrote 2 plane(s)" in err and not caplog.text
    assert fits.getheader(tmp_path / "t" / "stack_00001.fits")["DATE-OBS"] == "2020-05-31T00:00:00.500"


@pytest.mark.parametrize(("kind", "ending"), _convert.KINDS.items())
def test_convert(capsys: pytest.CaptureFixture[str], two_files: list[Path], tmp_path: Path, kind: str,
                 ending: str) -> None:
    output = tmp_path / "new" / "all"
    command = ["convert", *map(str, two_files), "--to", kind, "--output", str(output)]
    code, out, err = run(capsys, *command)
    written = output if kind == "single" else output.with_name(f"all{ending}")
    assert (code, out, err.strip()) == (0, "", f"wrote 2 image(s) to {written}")
    if kind == "single":
        assert sorted(path.name for path in output.iterdir()) == ["a.fits", "b.fits"]
    else:
        assert written.is_file()
    code, _, err = run(capsys, *command)
    assert code == 1 and "--overwrite" in err
    assert run(capsys, *command, "--overwrite", "--quiet") == (0, "", "")


def test_convert_there_and_back(capsys: pytest.CaptureFixture[str], two_files: list[Path], tmp_path: Path) -> None:
    pattern = str(two_files[0].parent / "*.fits")
    for kind, reader in (("cube", "from-cube"), ("adv", "from-adv")):
        assert run(capsys, "convert", pattern, "--to", kind, "--output", str(tmp_path / "all"))[0] == 0
        written = tmp_path / f"all{_convert.KINDS[kind]}"
        code, _, err = run(capsys, reader, str(written), "--output-dir", str(tmp_path / kind))
        assert code == 0 and "wrote 2" in err
        for old, new in zip(two_files, sorted((tmp_path / kind).iterdir()), strict=True):
            assert fits.getheader(new)["FILTER"] == fits.getheader(old)["FILTER"]
            np.testing.assert_allclose(fits.getdata(new, memmap=False), fits.getdata(old, memmap=False), rtol=1e-3)
    code, _, err = run(capsys, "from-adv", str(tmp_path / "all.adv"), "--calibration", "-o", str(tmp_path / "none"))
    assert code == 1 and "no calibration frames" in err


def test_convert_to_a_video(capsys: pytest.CaptureFixture[str], two_files: list[Path], tmp_path: Path) -> None:
    from myraflib import _readers

    files, output = [str(path) for path in two_files], str(tmp_path / "all.mp4")
    code, _, err = run(capsys, "convert", *files, "--to", "mp4", "--output", output, "--fps", "2", "--limits", "0", "9")
    assert code == 0 and _readers.video_info(tmp_path / "all.mp4")[:2] == (2, 2.0)
    for option in (["--fps", "2"], ["--limits", "0", "9"]):
        code, _, err = run(capsys, "convert", *files, "--to", "cube", "--output", str(tmp_path / "all"), *option)
        assert code == 2 and f"{option[0]} is for --to mp4 and --to gif only" in err


# ----- settings, observatories, temporary sessions, completion --------------------------


def test_config(capsys: pytest.CaptureFixture[str], config_folder: Path) -> None:
    assert run(capsys, "config", "set", "temp.auto_clean", "false")[1].strip() == "false"
    assert run(capsys, "config", "get", "temp.auto_clean")[1].strip() == "false"
    code, out, _ = run(capsys, "config", "show", "-f", "json")
    assert code == 0 and json.loads(out)["temp.auto_clean"] is False
    code, out, _ = run(capsys, "config", "show")
    assert "temp.auto_clean" in out
    assert "extract.n_pixels" in out and "maximum_area" not in out and "daofind.sigma " not in out
    assert run(capsys, "config", "reset", "temp.auto_clean")[0] == 0
    assert run(capsys, "config", "get", "temp.auto_clean")[1].strip() == "true"
    run(capsys, "config", "set", "workers", "3")
    assert run(capsys, "config", "reset")[0] == 0
    assert run(capsys, "config", "get", "workers")[1].strip() == "0"
    assert run(capsys, "config", "path")[1].strip() == str(config_folder)
    run(capsys, "config", "set", "api_key", "my-own-key")
    for form in ("table", "csv", "json"):  # this is what one copies when asking for help
        out = run(capsys, "config", "show", "-f", form)[1]
        assert "my-own-key" not in out and re.search(r"astrometry_apikey\W+\(set\)", out)
    assert run(capsys, "config", "get", "api_key")[1].strip() == '"my-own-key"'
    run(capsys, "config", "reset", "api_key")
    assert "(set)" not in run(capsys, "config", "show")[1]
    code, _, err = run(capsys, "config", "set", "workers", "many")
    assert code == 1 and "workers" in err


def test_observatory(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from myraflib.config import Config

    monkeypatch.setattr(Config, "_astropy_sites", staticmethod(lambda: ["Roque de los Muchachos"]))
    assert run(capsys, "observatory", "add", "Home", "--lat", "40", "--lon", "30")[0] == 0
    assert run(capsys, "observatory", "list", "--own")[1].split("\n")[0] == "Home"
    assert "Roque de los Muchachos" in run(capsys, "observatory", "list")[1]
    code, out, _ = run(capsys, "observatory", "show", "Home", "-f", "json")
    assert code == 0 and rows(out)[0]["lat"] == pytest.approx(40)
    assert run(capsys, "observatory", "remove", "Home")[0] == 0
    code, _, err = run(capsys, "observatory", "remove", "Home")
    assert code == 1 and "not one of your observatories" in err


def test_analyze(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path,
                 monkeypatch: pytest.MonkeyPatch) -> None:
    from myraflib import temp
    from myraflib.config import config

    config.set("temp.folder", str(tmp_path / "tmp"))
    config.set("temp.auto_clean", False)
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)
    spilled = FitsArray.from_paths([star_file]) + 0  # an operator, over budget: spilled to a session folder
    session = temp.session()
    session.keep_on_exit()
    monkeypatch.setattr(temp, "_status", lambda path, manifest: "leftover")  # as if this process had died

    code, out, _ = run(capsys, "analyze", "-f", "json")
    found = rows(out)
    assert code == 0 and found[0]["session"] == session.name and found[0]["finished"] == 1
    assert found[0]["computer"] == socket.gethostname()
    code, out, _ = run(capsys, "analyze", "--batches", session.name, "-f", "json")
    assert code == 0 and rows(out)[0]["batch"] == 1 and rows(out)[0]["finished"] == 1
    code, _, err = run(capsys, "analyze", "--restore", session.name)
    assert code == 2 and "--restore needs --output-dir" in err
    code, _, err = run(capsys, "analyze", "--restore", session.name, "-o", str(tmp_path / "restored"))
    assert code == 0 and (tmp_path / "restored" / "stars.fits").is_file()
    code, _, err = run(capsys, "analyze", "--restore", session.name, "-o", str(tmp_path / "restored"))
    assert code == 1 and "stars.fits exists" in err
    assert run(capsys, "analyze", "--restore", session.name, "-o", str(tmp_path / "restored"), "--overwrite")[0] == 0
    assert len(spilled) == 1  # kept alive until here: its file is the finished frame
    code, _, err = run(capsys, "analyze", "--delete", session.name)
    assert code == 0 and "freed" in err
    run(capsys, "analyze", "--all")
    assert rows(run(capsys, "analyze", "-f", "json")[1]) == []


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completion_script(capsys: pytest.CaptureFixture[str], shell: str) -> None:
    code, out, _ = run(capsys, "completion", shell)
    assert code == 0 and "myraf" in out and len(out.splitlines()) > 5


def test_completers(star_file: Path, config_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from argparse import Namespace

    from myraflib.config import Config, config

    monkeypatch.setattr(Config, "_astropy_sites", staticmethod(lambda: ["Roque de los Muchachos"]))
    config.add_observatory("Home", 40, 30)
    assert _complete.observatories() == ["Home", "Roque de los Muchachos"]
    assert _complete.own_observatories() == ["Home"]
    names = _complete.settings_keys()
    assert "api_key" in names and not [name for name in names if name.endswith(("maximum_area", "extract.sigma"))]
    keys = _complete.header_keys(parsed_args=Namespace(file=[str(star_file.parent / "*.fits")]))
    assert "FILTER" in keys and "HISTORY" not in keys
    assert _complete.header_keys(parsed_args=Namespace(file=None)) == []
    not_fits = star_file.parent / "notes.txt"
    not_fits.write_text("hello")
    assert _complete.header_keys(parsed_args=Namespace(file=[str(not_fits)])) == []
    assert _complete.sessions() == []


def test_tab_completion_through_argcomplete(tmp_path: Path) -> None:
    """``myraf ph<Tab>`` gives ``phot`` and ``myraf phot --back<Tab>`` gives ``--backend``, as the shell would see.

    Run in a new process, as the shell does: argcomplete writes to file
    descriptors 8 and 9 and ends the process.
    """
    import os
    import subprocess
    import sys

    out = tmp_path / "completions"

    def complete(line: str) -> list[str]:
        env = dict(os.environ, _ARGCOMPLETE="1", _ARGCOMPLETE_IFS="\n", COMP_LINE=line, COMP_POINT=str(len(line)),
                   _ARGCOMPLETE_STDOUT_FILENAME=str(out))
        subprocess.run([sys.executable, "-c", "import myrafcli; myrafcli.main()"], env=env, check=True,
                       stdin=subprocess.DEVNULL, capture_output=True)
        return [word.strip() for word in out.read_text().split("\n")]

    assert complete("myraf ph") == ["phot"]
    assert complete("myraf phot --back") == ["--backend"]
    assert set(complete("myraf combine --kind ")) == {"plain", "zero", "dark", "flat"}


def test_progress_only_on_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    from argparse import Namespace

    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    assert _common.progress(Namespace(quiet=False)) is True
    assert _common.progress(Namespace(quiet=True)) is False
    monkeypatch.setattr("sys.stderr.isatty", lambda: False, raising=False)
    assert _common.progress(Namespace(quiet=False)) is False


def test_read_table_falls_back_to_ascii(tmp_path: Path) -> None:
    path = tmp_path / "stars.dat"
    path.write_text("x y\n1 2\n3 4\n")
    assert _common.read_table(str(path))["y"].tolist() == [2, 4]


def test_detection_columns_are_printable(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    """Every column ``extract`` makes survives CSV printing (SkyCoord columns become ra/dec)."""
    code, out, _ = run(capsys, "extract", str(star_file), "--box-size", "16", "-f", "csv")
    header = out.splitlines()[1].split(",")
    assert code == 0 and "sky_centroid_ra" in header
    assert set(_detection.EXTRACT_COLUMNS) - {"sky_centroid"} <= set(header)


def test_image_commands_change_files_in_place(capsys: pytest.CaptureFixture[str], star_file: Path,
                                              tmp_path: Path) -> None:
    shape = fits.getdata(star_file, memmap=False).shape
    code, _, err = run(capsys, "bin", str(star_file), "--factor", "2", "-o", str(tmp_path / "copies"))
    assert code == 0 and fits.getdata(star_file, memmap=False).shape == shape  # a copy: the file is unchanged
    (tmp_path / "copies" / star_file.name).write_bytes(b"old")
    code, _, err = run(capsys, "bin", str(star_file), "--factor", "2", "-o", str(tmp_path / "copies"), "--overwrite")
    copied = fits.getdata(tmp_path / "copies" / star_file.name, memmap=False)
    assert code == 0 and copied.shape == (shape[0] // 2, shape[1] // 2)
    assert fits.getdata(star_file, memmap=False).shape == shape
    code, _, err = run(capsys, "bin", str(star_file), "--factor", "2")
    assert code == 0 and "changed 1 image(s) in place" in err
    assert fits.getdata(star_file, memmap=False).shape == (shape[0] // 2, shape[1] // 2)
    code, _, err = run(capsys, "crop", str(star_file), "--x", "0", "--y", "0", "--width", "2", "--height", "2",
                       "--overwrite")
    assert code == 2 and "--overwrite needs --output-dir" in err


def test_shift_one_direction_and_negative_values(capsys: pytest.CaptureFixture[str], star_file: Path,
                                                 tmp_path: Path) -> None:
    original = fits.getdata(star_file, memmap=False).astype(float)
    for options in (["--dx", "-3"], ["--dx=-3"], ["--dx", "-3", "--dy", "0"]):
        code, _, err = run(capsys, "shift", str(star_file), *options, "-o", str(tmp_path / "out"), "--overwrite")
        assert code == 0, err
        moved = fits.getdata(tmp_path / "out" / star_file.name, memmap=False)
        np.testing.assert_array_equal(moved[:, :-3], original[:, 3:])  # moved 3 pixels left, none up or down
    code, _, err = run(capsys, "shift", str(star_file), "--dy", "-2.5", "-o", str(tmp_path / "y"))
    assert code == 0, err
    code, _, err = run(capsys, "shift", str(star_file))
    assert code == 2 and "give --dx or --dy (or both)" in err


def test_align_reference_by_position(capsys: pytest.CaptureFixture[str], star_file: Path, tmp_path: Path) -> None:
    original = fits.getdata(star_file, memmap=False).astype(np.float32)
    first, second = tmp_path / "a.fits", tmp_path / "b.fits"
    first.write_bytes(star_file.read_bytes())
    run(capsys, "shift", str(star_file), "--dx", "2", "--dy", "1", "-o", str(tmp_path / "moved"))
    (tmp_path / "moved" / "stars.fits").rename(second)
    code, _, err = run(capsys, "align", str(first), str(second), "--method", "wcs")  # default: -r 0, in place
    assert code == 0, err
    np.testing.assert_allclose(fits.getdata(second, memmap=False)[5:-5, 5:-5], original[5:-5, 5:-5], rtol=1e-4)
    np.testing.assert_allclose(fits.getdata(first, memmap=False), original, rtol=1e-6)  # the reference onto itself
    code, _, err = run(capsys, "align", str(first), "-r", "3", "--method", "wcs")
    assert code == 1 and "reference=3 is outside the 1 items" in err


def test_overwrite_replaces_nothing_when_an_image_fails(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    raw, out = tmp_path / "raw", tmp_path / "out"
    raw.mkdir()
    out.mkdir()
    for name, size in (("x1", 60), ("x2", 20), ("x3", 60)):
        fits.writeto(raw / f"{name}.fits", np.ones((size, size), np.int16))
        fits.writeto(out / f"{name}.fits", np.full((5, 5), 7, np.int16))
    before = {path.name: path.read_bytes() for path in out.iterdir()}
    crop = ("--x", "0", "--y", "0", "--width", "50", "--height", "50", "-o", str(out), "--overwrite")
    code, _, err = run(capsys, "crop", str(raw / "x*.fits"), *crop)
    assert code == 1 and "outside the image" in err
    # these are found only when the image is reached: x1 is ready by then
    replacing = ("--workers", "1", "-o", str(out), "--overwrite")
    code, _, err = run(capsys, "shift", str(raw / "x*.fits"), "--dx", "30", "--dy", "0", "--match-iraf", *replacing)
    assert code == 1 and "x shift 30.0 is out of bounds" in err
    damaged = (raw / "x3.fits").read_bytes()[:-2880]
    (raw / "x2.fits").write_bytes(damaged)
    code, _, err = run(capsys, "background", str(raw / "x*.fits"), *replacing)
    assert code == 1 and "x2.fits" in err
    assert {path.name: path.read_bytes() for path in out.iterdir()} == before  # no hidden files either
    (raw / "x2.fits").unlink()
    code, _, err = run(capsys, "crop", str(raw / "x*.fits"), *crop)
    assert code == 0 and "wrote 2 image(s)" in err
    assert sorted(path.name for path in out.iterdir()) == ["x1.fits", "x2.fits", "x3.fits"]
    assert [fits.getdata(out / f"x{number}.fits").shape for number in (1, 2, 3)] == [(50, 50), (5, 5), (50, 50)]


def test_overwrite_the_files_that_are_read(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    fits.writeto(tmp_path / "a.fits", np.ones((8, 8), np.int16))
    code, _, _ = run(capsys, "bin", str(tmp_path / "*.fits"), "--factor", "2", "-o", str(tmp_path), "--overwrite")
    assert code == 0 and fits.getdata(tmp_path / "a.fits").shape == (4, 4) and len(list(tmp_path.iterdir())) == 1


def test_a_file_is_taken_once(capsys: pytest.CaptureFixture[str], tmp_path: Path,
                              monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (("x1", 0), ("x2", 30)):
        fits.writeto(tmp_path / f"{name}.fits", np.full((4, 4), value, np.float32))
    monkeypatch.chdir(tmp_path)
    given = ("x2.fits", str(tmp_path / "x*.fits"), "./x1.fits")
    code, out, err = run(capsys, "stat", *given, "--format", "json")
    assert code == 0 and [Path(row["image"]).name for row in rows(out)] == ["x2.fits", "x1.fits"]
    assert "left out 2 image(s) that were given more than once" in err
    code, _, err = run(capsys, "combine", *given, "--output", "mean.fits", "-q")
    assert code == 0 and np.all(fits.getdata("mean.fits") == 15) and not err


def test_hedit_history_and_comment(capsys: pytest.CaptureFixture[str], star_file: Path) -> None:
    code, _, err = run(capsys, "hedit", str(star_file), "-k", "HISTORY", "--delete")
    assert code == 1 and "HISTORY cannot be deleted" in err
    assert run(capsys, "hedit", str(star_file), "-k", "COMMENT", "-v", "good night")[0] == 0
    assert "good night" in list(fits.getheader(star_file)["COMMENT"])
