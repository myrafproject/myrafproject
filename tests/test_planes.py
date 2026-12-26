"""What the planes of a FITS cube are: their times, their exposure, and their places on the third axis (issue #179)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS

from myraflib import Fits, FitsArray, _astrometry, _readers, _storage, _timing
from myraflib.errors import NotSolvedError

SKY = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRPIX1": 3.0, "CRPIX2": 3.0, "CRVAL1": 10.0, "CRVAL2": 20.0,
       "CD1_1": -1e-4, "CD2_2": 1e-4}
NIGHT = {"DATE-OBS": "2026-12-01T20:00:00", "EXPTIME": 0.4}
MJD = 61375  # of 2026-12-01
WAVE = {"CTYPE3": "WAVE", "CUNIT3": "Angstrom", "CRPIX3": 1.0, "CRVAL3": 5000.0, "CD3_3": 1.25}


def third(kind: str, unit: str, pixel: float, value: float, step: float) -> dict[str, Any]:
    return {"CTYPE3": kind, "CUNIT3": unit, "CRPIX3": pixel, "CRVAL3": value, "CD3_3": step}


def make(path: Path, *cards: dict[str, Any], planes: int = 4) -> Path:
    """Write a cube of 5 rows and 6 columns with these cards."""
    header = fits.Header()
    for some in cards:
        for key, value in some.items():
            header[key] = value
    fits.PrimaryHDU(np.arange(planes * 30, dtype=np.int16).reshape(planes, 5, 6), header).writeto(path)
    return path


def headers(path: Path, **options: Any) -> list[fits.Header]:
    return [image.pure_header() for image in FitsArray.from_cube(path, **options)]


def clocks(found: list[fits.Header]) -> list[str]:
    """Return the times of day in ``DATE-OBS``, all on the same date."""
    days, times = zip(*(header["DATE-OBS"].split("T") for header in found), strict=True)
    assert len(set(days)) == 1
    return list(times)


def warned(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


# ----- times ------------------------------------------------------------------------------


def test_tomoe_gozen(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The keywords of its sample header (https://tomoe.mtk.ioa.s.u-tokyo.ac.jp/docs/header/sample/cube/)."""
    path = make(tmp_path / "tomoe.fits", SKY, {
        "DATE-OBS": "2022-01-04", "TIME-OBS": "11:51:21.738679", "UTC": "2022-01-04T11:51:21.738679",
        "TIMESYS": "UTC", "EXPTIME": 5.998848, "TELAPSE": 6.50002, "EXPTIME1": 0.499904, "TFRAME": 0.5},
        third("TIME", "s", 1.0, 0.0, 0.5))
    found = headers(path)
    assert [header["DATE-OBS"] for header in found[:3]] == [
        "2022-01-04T11:51:21.738679", "2022-01-04T11:51:22.238679", "2022-01-04T11:51:22.738679"]
    assert found[2]["TIME-OBS"] == "11:51:22.738679" and found[2]["UTC"] == "2022-01-04T11:51:22.738679"
    assert {header["EXPTIME"] for header in found} == {0.499904}
    assert not any(key in found[0] for key in ("CTYPE3", "CUNIT3", "CRPIX3", "CRVAL3", "CD3_3", "TIME"))
    assert not warned(caplog)


def test_triccs(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Only a date in DATE-OBS; the start from GPS is in GEXP-STR."""
    path = make(tmp_path / "triccs.fits", SKY, {
        "DATE-OBS": "2023-05-18", "UT-STR": "06:24:20.60", "MJD-STR": 60082.2669051, "TIMESYS": "UTC",
        "GEXP-STR": "2023-05-18T06:24:21.515272", "EXPTIME": 3.985856, "EXPTIME1": 0.996464, "TFRAME": 0.996464},
        third("TIME", "s", 1, 0, 0.996464))
    found = headers(path)
    assert clocks(found) == ["06:24:21.515272", "06:24:22.511736", "06:24:23.508200", "06:24:24.504664"]
    assert found[0]["EXPTIME"] == 0.996464 and not warned(caplog)


@pytest.mark.parametrize(("pixel", "value", "first", "said"), [
    (1.0, 0.0, "20:00:00.000", False),  # the first value is DATE-OBS: starts
    (0.5, 0.0, "20:00:00.000", False),  # the first edge is DATE-OBS: middles, as in the standard
    (1.0, 0.25, "20:00:00.000", False),
    (1.0, 0.05, "20:00:00.050", False),  # nearer to a start
    (1.0, 60.0, "20:00:59.750", True),  # neither: as in the standard, and a warning
])
def test_the_start_of_the_cube_decides_what_the_values_are(tmp_path: Path, caplog: pytest.LogCaptureFixture,
                                                           pixel: float, value: float, first: str,
                                                           said: bool) -> None:
    found = headers(make(tmp_path / "c.fits", NIGHT, SKY, third("TIME", "s", pixel, value, 0.5)))
    moments = Time([header["DATE-OBS"] for header in found])
    assert clocks(found)[0] == first
    np.testing.assert_allclose((moments - moments[0]).sec, [0, 0.5, 1, 1.5], atol=1e-6)
    assert bool(warned(caplog)) == said
    if said:
        assert "2026-12-01T20:01:00.000 and the cube starts at 2026-12-01T20:00:00.000" in warned(caplog)[0]
        assert "middles of the planes, as in the FITS standard" in warned(caplog)[0]


@pytest.mark.parametrize("cards", [
    {"MJDREF": float(MJD)} | third("TIME", "s", 1.0, 72000.0, 0.5),
    {"MJDREFI": MJD, "MJDREFF": 0.5} | third("UTC", "s", 1.0, 28800.0, 0.5),
    {"MJDREF": float(MJD), "JDREF": 5.0, "DATEREF": "2000-01-01"} | third("TIME", "s", 1.0, 72000.0, 0.5),
    {"JDREF": MJD + 2400000.5} | third("TIME", "s", 1.0, 72000.0, 0.5),
    {"DATEREF": "2026-12-01T19:00:00"} | third("TIME", "min", 1.0, 60.0, 0.5 / 60),
    {"DATEREF": "2026-12-01T19:00:00", "TIMEOFFS": 3600.0} | third("TIME", "s", 1.0, 0.0, 0.5),
    {"MJDREF": float(MJD)} | third("TAI", "s", 1.0, 72037.0, 0.5),  # TAI is 37 s ahead of UTC
    {"MJDREF": 0.0} | third("TIME", "s", 1.0, 0.0, 0.5),  # 0 as astropy writes it: from DATE-OBS
    third("TIME", "d", 1.0, MJD + 20 / 24, 0.5 / 86400),  # the values are an MJD
    third("MJD", "", 1.0, MJD + 20 / 24, 0.5 / 86400),
    {"TIMEUNIT": "s"} | third("TIME", "", 1.0, 0.0, 0.5),
    third("", "s", 1.0, 0.0, 0.5),  # no name, but a unit of time
    third("Time (s)", "s", 1.0, 0.0, 0.5),
    {"TFRAME": 0.5}, {"KCT": 0.5}, {"TFRAME": 0.5} | third("TIME", "s", 1.0, 0.0, 0.0),  # an axis without steps
])
def test_where_the_times_come_from(tmp_path: Path, caplog: pytest.LogCaptureFixture, cards: dict[str, Any]) -> None:
    found = headers(make(tmp_path / "c.fits", NIGHT, SKY, cards))
    assert clocks(found) == ["20:00:00.000", "20:00:00.500", "20:00:01.000", "20:00:01.500"]
    assert not any(_storage.last_axis(key) > 2 for key in found[0]) and not warned(caplog)


@pytest.mark.parametrize(("unit", "seconds"), [("sec", 1), ("S", 1), ("seconds", 1), ("SECOND", 1), ("msec", 1e-3),
                                               ("ms", 1e-3), ("minutes", 60), ("hr", 3600), ("days", 86400)])
def test_units_of_time_as_programs_write_them(tmp_path: Path, caplog: pytest.LogCaptureFixture, unit: str,
                                              seconds: float) -> None:
    found = headers(make(tmp_path / "c.fits", NIGHT, SKY, third("TIME", unit, 1.0, 0.0, 0.5 / seconds)))
    assert clocks(found)[:2] == ["20:00:00.000", "20:00:00.500"] and not warned(caplog)


def test_a_time_axis_with_another_unit(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = make(tmp_path / "c.fits", NIGHT, SKY, third("TIME", "frames", 1.0, 0.0, 1.0))
    assert set(clocks(headers(path))) == {"20:00:00"}
    assert "CUNIT3 = 'frames' is no unit of time" in warned(caplog)[0] and "the same time" in warned(caplog)[1]


def test_a_jd_is_as_exact_as_its_number(tmp_path: Path) -> None:
    found = headers(make(tmp_path / "c.fits", NIGHT, SKY, third("JD", "", 1.0, 2461375.5 + 20 / 24, 1 / 86400)))
    away = (Time([header["DATE-OBS"] for header in found]) - Time("2026-12-01T20:00:00")).sec
    np.testing.assert_allclose(away, [0, 1, 2, 3], atol=1e-4)


def test_the_time_scale_of_the_header(tmp_path: Path) -> None:
    """DATE-OBS stays in the scale that TIMESYS names."""
    found = headers(make(tmp_path / "c.fits", NIGHT, {"TIMESYS": "TT", "MJDREF": float(MJD)}, SKY,
                         third("TIME", "s", 1.0, 72000.0, 0.5)))
    assert clocks(found)[1] == "20:00:00.500"
    other = headers(make(tmp_path / "d.fits", NIGHT, {"TIMESYS": "TT", "MJDREF": float(MJD)}, SKY,
                         third("UTC", "s", 1.0, 72000.0 - 69.184, 0.5)))  # UTC is 69.184 s behind TT
    assert clocks(other)[1] == "20:00:00.500"
    third_one = headers(make(tmp_path / "e.fits", NIGHT, {"TIMESYS": "TT", "MJD-OBS": MJD + 20 / 24, "TFRAME": 0.5}),
                        start_time="2026-12-01T20:00:00")[2]  # what is given is in UTC
    assert third_one["DATE-OBS"] == "2026-12-01T20:01:10.184"
    assert third_one["MJD-OBS"] == pytest.approx(MJD + 20 / 24 + 70.184 / 86400, abs=1e-9)


def test_step_and_start_time_win(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = make(tmp_path / "c.fits", NIGHT, SKY, {"TFRAME": 9.0}, third("TIME", "s", 1.0, 0.0, 0.5))
    assert clocks(headers(path, step=2)) == ["20:00:00.000", "20:00:02.000", "20:00:04.000", "20:00:06.000"]
    assert clocks(headers(path, start_time="2026-12-01T21:00:00"))[:2] == ["21:00:00.000", "21:00:00.500"]
    for start in (Time("2026-12-01T21:00:00"), 2461376.375):
        found = headers(path, step=0.75, start_time=start)
        assert clocks(found)[:2] == ["21:00:00.000", "21:00:00.750"]
    assert not warned(caplog)
    counted = make(tmp_path / "d.fits", NIGHT, SKY, {"MJDREF": float(MJD)}, third("TIME", "s", 1.0, 72000.0, 0.5))
    assert clocks(headers(counted, start_time="2026-12-01T21:00:00"))[:2] == ["21:00:00.000", "21:00:00.500"]
    assert not warned(caplog)
    entry = FitsArray.from_cube(path, step=0.75, start_time="2026-12-01T21:00:00")[1].history()[0]
    assert "plane=1, step=0.75, start_time='2026-12-01T21:00:00')" in entry
    assert "step=" not in FitsArray.from_cube(path)[1].history()[0]


@pytest.mark.parametrize("step", [0, -1.0, float("nan"), float("inf")])
def test_a_wrong_step(tmp_path: Path, step: float) -> None:
    path = make(tmp_path / "c.fits", NIGHT)
    with pytest.raises(ValueError, match="is not a positive number of seconds"):
        FitsArray.from_cube(path, step=step)
    with pytest.raises(ValueError, match="is not a time"):
        FitsArray.from_cube(path, start_time="yesterday")


@pytest.mark.parametrize("cards", [{}, third("LINEAR", "", 1.0, 1.0, 1.0), third("TIME", "s", 1.0, 0.0, 0.0),
                                   {"TFRAME": "Off"}, {"KCT": 0.0}])
def test_a_cube_without_times_says_so(tmp_path: Path, caplog: pytest.LogCaptureFixture, cards: dict[str, Any]) -> None:
    found = headers(make(tmp_path / "c.fits", NIGHT, SKY, cards))
    assert {header["DATE-OBS"] for header in found} == {"2026-12-01T20:00:00"}
    assert warned(caplog) == ["c.fits: the cube does not say when its planes were taken, so all have the same time; "
                              "give the step from plane to plane"]
    assert not any(_storage.last_axis(key) > 2 for key in found[0])


def test_a_start_without_a_step_is_that_of_all_planes(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    found = headers(make(tmp_path / "c.fits", {"EXPTIME": 1.0}), start_time="2026-12-01T21:00:00")
    assert clocks(found) == ["21:00:00.000"] * 4 and "all have the same time" in warned(caplog)[0]


def test_a_cube_without_a_start(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """How far the planes are apart is kept, as for any other axis."""
    path = make(tmp_path / "c.fits", {"EXPTIME": 0.4}, SKY, third("TIME", "s", 1.0, 0.0, 0.5))
    found = headers(path)
    assert "DATE-OBS" not in found[0] and [header["TIME"] for header in found] == [0.0, 0.5, 1.0, 1.5]
    assert "does not say when it starts" in warned(caplog)[0]
    caplog.clear()
    assert clocks(headers(path, start_time="2026-12-01T20:00:00"))[1] == "20:00:00.500" and not warned(caplog)


def test_only_the_date_of_a_cube(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    cards = {"DATE-OBS": "2026-12-01", "EXPTIME": 0.4}
    found = headers(make(tmp_path / "c.fits", cards, {"TFRAME": 0.5}))
    axis = headers(make(tmp_path / "d.fits", cards, SKY, third("TIME", "s", 1.0, 0.0, 0.5)))
    assert clocks(found) == clocks(axis) == ["00:00:00.000", "00:00:00.500", "00:00:01.000", "00:00:01.500"]
    assert [message.split(": ")[1][:8] for message in warned(caplog)] == ["DATE-OBS"] * 2
    caplog.clear()
    exact = headers(make(tmp_path / "e.fits", cards, SKY, {"MJDREF": float(MJD)}, third("TIME", "s", 0.5, 72000., 0.5)))
    assert clocks(exact)[0] == "20:00:00.000" and "no time of day" not in caplog.text


@pytest.mark.parametrize(("cards", "first"), [
    ({"DATE-OBS": "2026-12-01", "UT": "20:00:00"}, "20:00:00.000"),
    ({"DATE-BEG": "2026-12-01T20:00:00"}, "20:00:00.000"),
    ({"DATE-OBS": "2026-12-01", "MJD-OBS": MJD + 0.75}, "18:00:00.000"),
    ({"DATE-OBS": "broken", "MJD-BEG": MJD + 0.75}, "18:00:00.000"),
])
def test_other_keywords_for_the_start(tmp_path: Path, cards: dict[str, Any], first: str) -> None:
    assert clocks(headers(make(tmp_path / "c.fits", cards, {"TFRAME": 0.5})))[0] == first


def test_the_other_times_of_the_header_follow(tmp_path: Path) -> None:
    times = {"DATE-BEG": "2026-12-01T20:00:00", "MJD-OBS": MJD + 20 / 24, "MJD-BEG": MJD + 20 / 24, "UT": "20:00:00",
             "TIME-OBS": "20:00:00", "DATE-AVG": "2026-12-01T20:00:09", "DATE-END": "2026-12-01T20:00:18",
             "MJD-AVG": MJD + 0.9, "MJD-END": MJD + 0.9}
    path = make(tmp_path / "c.fits", NIGHT, times, {"TFRAME": 6.0})
    header = headers(path)[2]
    assert header["DATE-OBS"] == header["DATE-BEG"] == "2026-12-01T20:00:12.000"
    assert header["UT"] == header["TIME-OBS"] == "20:00:12.000"
    assert header["DATE-AVG"] == "2026-12-01T20:00:12.200" and header["DATE-END"] == "2026-12-01T20:00:12.400"
    second = 1 / 86400
    start = MJD + 20 / 24 + 12 * second
    found = [header[key] for key in ("MJD-OBS", "MJD-BEG", "MJD-AVG", "MJD-END")]
    np.testing.assert_allclose(found, [start, start, start + 0.2 * second, start + 0.4 * second], rtol=0, atol=1e-9)
    assert _timing.observation_time(header).isot == "2026-12-01T20:00:12.200"  # the time in a light curve
    # When the exposure of a plane is not known, its middle and end are not known either.
    unknown = headers(make(tmp_path / "d.fits", NIGHT, times, {"TFRAME": 6.0, "EXPTIME": 24.0}))[2]
    assert not any(key in unknown for key in ("DATE-AVG", "MJD-AVG", "DATE-END", "MJD-END"))


def test_a_single_plane_is_the_cube_itself(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    for name, cards in (("a", {}), ("b", third("TIME", "s", 1.0, 5.0, 0.5)), ("c", {"TFRAME": 0.1})):
        (header,) = headers(make(tmp_path / f"{name}.fits", NIGHT, SKY, cards, planes=1))
        assert Time(header["DATE-OBS"]) == Time(NIGHT["DATE-OBS"]) and header["EXPTIME"] == 0.4
    (header,) = headers(make(tmp_path / "d.fits", SKY, WAVE, planes=1))
    assert header["WAVE"] == 5000.0 and header["CD3_3"] == 1.25 and not warned(caplog)


def test_the_primary_header_is_taken_over(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """With INHERIT = T, as for any image in an extension."""
    primary = fits.PrimaryHDU(header=fits.Header(NIGHT | {"TFRAME": 0.5, "OBJECT": "field"}))
    own = fits.Header({"INHERIT": True, "OBJECT": "star"})
    cube = fits.ImageHDU(np.zeros((3, 5, 6), np.int16), own, name="SCI")
    fits.HDUList([primary, cube]).writeto(tmp_path / "c.fits")
    found = headers(tmp_path / "c.fits")
    assert clocks(found) == ["20:00:00.000", "20:00:00.500", "20:00:01.000"] and found[1]["OBJECT"] == "star"
    assert "EXTNAME" not in found[0] and "INHERIT" not in found[0] and not warned(caplog)


# ----- the exposure ------------------------------------------------------------------------


@pytest.mark.parametrize(("cards", "exposure", "said"), [
    ({"EXPTIME": 0.4}, 0.4, False),
    ({"EXPTIME": 0.5}, 0.5, False),
    ({"EXPTIME": 2.0, "EXPTIME1": 0.45}, 0.45, False),
    ({"EXPTIME": 2.0, "EXPOSURE": 0.3}, 0.3, False),
    ({"EXPOSURE": 0.3}, 0.3, False),
    ({"EXPTIME": 0.4, "EXPOSURE": 2.0}, 0.4, False),  # EXPOSURE is that of the whole cube
    ({"EXPTIME": 2.0, "EXPTIME1": "Off"}, 2.0, True),
    ({"EXPTIME": 2.0, "EXPOSURE": 2.0}, 2.0, True),
    ({"EXPTIME": 2.0}, 2.0, True),
])
def test_the_exposure_of_a_plane(tmp_path: Path, caplog: pytest.LogCaptureFixture, cards: dict[str, Any],
                                 exposure: float, said: bool) -> None:
    path = make(tmp_path / "c.fits", {"DATE-OBS": NIGHT["DATE-OBS"], "KCT": 0.5}, cards)
    assert {header["EXPTIME"] for header in headers(path)} == {exposure}
    assert [message[:36] for message in warned(caplog)] == ["c.fits: EXPTIME = 2 s is longer than "[:36]] * said


# ----- wavelengths and other axes -------------------------------------------------------------


def test_a_wavelength(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The third axis stays as in IRAF's imslice, and the value is in a keyword."""
    found = headers(make(tmp_path / "c.fits", NIGHT, SKY, {"WCSAXES": 3}, WAVE))
    assert [header["WAVE"] for header in found] == [5000.0, 5001.25, 5002.5, 5003.75]
    header = found[2]
    assert header.comments["WAVE"] == "[Angstrom] plane 3 of 4 of the cube"
    assert {key: header[key] for key in WAVE} == WAVE | {"CRVAL3": 5002.5}
    assert header["WCSAXES"] == 3 and header["WCSDIM"] == 3 and header["WAXMAP01"].split() == list("102000")
    assert "NAXIS3" not in header and {header["DATE-OBS"] for header in found} == {NIGHT["DATE-OBS"]}
    assert not warned(caplog)


def test_cdelt3_next_to_a_cd_matrix(tmp_path: Path) -> None:
    axis = {key: value for key, value in WAVE.items() if key != "CD3_3"} | {"CDELT3": 1.25}
    assert headers(make(tmp_path / "c.fits", SKY, axis))[2]["WAVE"] == 5002.5
    header = headers(make(tmp_path / "d.fits", axis))[2]  # no CD at all: CDELT3 stays CDELT3
    assert header["WAVE"] == 5002.5 and header["CDELT3"] == 1.25 and "CD3_3" not in header


def test_a_keyword_already_there_stays(tmp_path: Path) -> None:
    header = headers(make(tmp_path / "c.fits", SKY, WAVE, {"WAVE": "red"}))[2]
    assert header["WAVE"] == "red" and header["WAVE3"] == 5002.5
    header = headers(make(tmp_path / "d.fits", SKY, WAVE, {"WAVE": "red", "WAVE3": 1}))[2]
    assert header["WAVE3"] == 1 and header["WAVE4"] == 5002.5


@pytest.mark.parametrize(("kind", "unit", "key"), [
    ("FREQ", "Hz", "FREQ"), ("VRAD", "km/s", "VRAD"), ("STOKES", "", "STOKES"), ("Wavelength (nm)", "nm", "WAVELENG"),
    ("", "nm", "AXIS3"), ("LAG", "s", "LAG"), ("filter", "", "FILTER"), ("wave", "not a unit", "WAVE")])
def test_other_axes(tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: str, unit: str, key: str) -> None:
    found = headers(make(tmp_path / "c.fits", NIGHT, SKY, third(kind, unit, 2.0, 5.0, 1.0)))
    assert [header[key] for header in found] == [4.0, 5.0, 6.0, 7.0] and found[0]["CTYPE3"] == key
    assert found[0].get("CUNIT3", "") == unit and not warned(caplog)


def test_a_wavelength_and_a_time(tmp_path: Path) -> None:
    """Planes taken one after the other through a filter that is tuned."""
    header = headers(make(tmp_path / "c.fits", NIGHT, SKY, WAVE), step=30)[2]
    assert header["WAVE"] == 5002.5 and header["DATE-OBS"] == "2026-12-01T20:01:00.000"


def test_axes_that_are_not_linear(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = make(tmp_path / "c.fits", NIGHT, SKY, third("WAVE-LOG", "Angstrom", 1.0, 5000.0, 50.0))
    found = headers(path)
    np.testing.assert_allclose([header["WAVE"] for header in found], 5000 * np.exp(0.01 * np.arange(4)), rtol=1e-12)
    assert found[0]["WAVE"] == 5000.0 and found[2]["CTYPE3"] == "WAVE" and found[2]["CRVAL3"] == found[2]["WAVE"]
    assert not warned(caplog)


def _with_table(path: Path, kind: str, unit: str, values: list[float]) -> Path:
    """Write a cube whose third axis is in a table of the file (``-TAB``)."""
    header = fits.Header(NIGHT | SKY | third(kind, unit, 1.0, 1.0, 1.0) | {"PS3_0": "PLACES", "PS3_1": "VALUE"})
    column = fits.Column("VALUE", f"{len(values)}D", unit=unit, dim=f"(1,{len(values)})",
                         array=np.array([values]).reshape(1, -1, 1))
    table = fits.BinTableHDU.from_columns([column], name="PLACES")
    fits.HDUList([fits.PrimaryHDU(np.zeros((len(values), 5, 6), np.int16), header), table]).writeto(path)
    return path


def test_values_in_a_table(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    found = headers(_with_table(tmp_path / "w.fits", "WAVE-TAB", "Angstrom", [5000.0, 5010.0, 5030.0]))
    assert [header["WAVE"] for header in found] == [5000.0, 5010.0, 5030.0]
    assert found[1]["CTYPE3"] == "WAVE" and "PS3_0" not in found[1] and not warned(caplog)
    times = headers(_with_table(tmp_path / "t.fits", "TIME-TAB", "s", [0.0, 1.0, 5.0]))
    assert clocks(times) == ["20:00:00.000", "20:00:01.000", "20:00:05.000"] and not warned(caplog)


@pytest.mark.parametrize("kind", ["WAVE-TAB", "GLAT-TAN", "DEC--TAN"])
def test_values_that_cannot_be_read(tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: str) -> None:
    found = headers(make(tmp_path / "c.fits", NIGHT, third(kind, "", 1.0, 5000.0, 1.0)))
    assert f"the values of the third axis ({kind}) cannot be read" in warned(caplog)[0]
    assert not any(_storage.last_axis(key) > 2 for key in found[0])


def test_the_sky_moves_with_the_planes(tmp_path: Path) -> None:
    """Axes that depend on each other: each plane has the positions and the value that the whole WCS gives."""
    cards = SKY | {"CD1_3": 2e-5, "CD2_3": -3e-5, "CD3_1": 0.5, "CD3_2": 0.25}
    path = make(tmp_path / "c.fits", cards, WAVE)
    whole = WCS(fits.getheader(path))
    for plane, image in enumerate(FitsArray.from_cube(path)):
        wanted = whole.wcs_pix2world([[3.5, 3.0, plane + 1], [1.0, 5.0, plane + 1]], 1)
        sky = image.pixels_to_skys([2.5, 0.0], [2.0, 4.0])["sky"]
        np.testing.assert_allclose(np.column_stack([sky.ra.deg, sky.dec.deg]), wanted[:, :2], rtol=0, atol=1e-9)
        assert image.pure_header()["WAVE"] == pytest.approx(wanted[0, 2] * 1e10, abs=1e-6)  # at the middle


# ----- images whose WCS has a third axis ---------------------------------------------------------


@pytest.fixture
def plane(tmp_path: Path) -> Fits:
    return FitsArray.from_cube(make(tmp_path / "c.fits", NIGHT, SKY, WAVE), save_to=tmp_path / "planes")[2]


def test_operations_keep_the_third_axis(plane: Fits, tmp_path: Path) -> None:
    ra = plane.pixels_to_skys([3.0], [3.0])["sky"][0].ra.deg

    def places(name: str) -> dict[str, Path]:
        return {"save_to": tmp_path / name}

    cut = plane.crop(1, 1, 4, 4, **places("crop"))
    for name, made in (("crop", cut), ("shift", plane.shift(1, 0, **places("shift"))), ("sum", plane + 1),
                       ("bin", plane.bin(2, **places("bin")))):
        path = made.path if made.path is not None else made.save(tmp_path / f"{name}.fits").path
        header = fits.getheader(path)
        assert header["CTYPE3"] == "WAVE" and header["CRVAL3"] == header["WAVE"] == 5002.5, name
        assert header["CRPIX3"] == 1.0 and header["CD3_3"] == 1.25 and "CDELT3" not in header, name
        assert header["WCSDIM"] == 3 and header.get("WCSAXES", 3) == 3, name
        assert WCS(header).naxis == 3 and Fits.from_path(path).ccd().wcs.naxis == 2, name
    assert cut.pixels_to_skys([2.0], [2.0])["sky"][0].ra.deg == pytest.approx(ra, abs=1e-9)


def test_a_solved_plate_keeps_the_third_axis(plane: Fits) -> None:
    solution = fits.Header(SKY | {"CRVAL1": 50.0})
    header = _storage.full_header(_astrometry._with_wcs(plane.ccd(), solution))
    assert header["CRVAL1"] == 50.0 and header["CRVAL3"] == 5002.5 and header["CTYPE3"] == "WAVE"
    assert header["CD3_3"] == 1.25 and "CDELT3" not in header and WCS(header).naxis == 3


@pytest.mark.parametrize(("places", "sky"), [("1 0 2 0 0 2 ", True), ("0 1 1 0 2 0 ", False), ("1 0 0 1 2 0 ", False)])
def test_images_of_imslice(tmp_path: Path, places: str, sky: bool) -> None:
    """IRAF cuts along any axis. Only a cut along the third leaves an image of the sky."""
    header = fits.Header(NIGHT | SKY | WAVE | {"CRPIX3": -1.0, "WCSDIM": 3, "LTV3": -2.0, "WAXMAP01": places})
    fits.PrimaryHDU(np.zeros((5, 6), np.int16), header).writeto(tmp_path / "s.fits")
    image = Fits.from_path(tmp_path / "s.fits")
    if sky:
        assert image.pixels_to_skys([2.0], [2.0])["sky"][0].ra.deg == pytest.approx(10.0)
    else:
        assert image.ccd().wcs is None
        with pytest.raises(NotSolvedError):
            image.pixels_to_skys([2.0], [2.0])
    assert image.pure_header()["CTYPE3"] == "WAVE"


def test_a_cube_that_iraf_stacked(tmp_path: Path) -> None:
    """The cards that only IRAF writes describe three axes, and the plane has two."""
    cards = {"WCSDIM": 3, "LTM1_1": 1.0, "LTM2_2": 1.0, "LTM3_3": 1.0, "LTV3": 0.0, "WAT0_001": "system=physical",
             "WAT3_001": "wtype=linear"}
    header = headers(make(tmp_path / "c.fits", NIGHT, SKY, cards, third("LINEAR", "", 1.0, 1.0, 1.0)), step=1)[1]
    assert header["WCSDIM"] == 2 and "LTM1_1" in header and "WAT0_001" in header
    assert not any(key in header for key in ("LTM3_3", "LTV3", "WAT3_001", "WAXMAP01", "CTYPE3"))


# ----- in a few words -----------------------------------------------------------------------------


def test_what_the_form_says(tmp_path: Path) -> None:
    said = _readers.planes_of(make(tmp_path / "a.fits", NIGHT, SKY, third("TIME", "s", 1.0, 0.0, 0.5)))
    assert str(said) == "0.5 s apart from 2026-12-01T20:00:00.000" and said.step == 0.5
    said = _readers.planes_of(make(tmp_path / "b.fits", NIGHT, SKY, WAVE))
    assert str(said) == "WAVE 5000 to 5003.75 Angstrom" and said.step is None
    said = _readers.planes_of(make(tmp_path / "c.fits", {"DATE-OBS": "2026-12-01"}))
    assert str(said) == "" and said.begin == "2026-12-01T00:00:00.000" and len(said.notes) == 1
    assert _readers.planes_of(make(tmp_path / "d.fits", {})).begin == ""
