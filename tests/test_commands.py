"""The command `im`, as it is typed."""

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
from astropy.io.fits import Header

from myraflib import Fits, commands

pytestmark = pytest.mark.usefixtures("defaults")

WCS = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 85.18969, "CRVAL2": -2.5, "CRPIX1": 31.0, "CRPIX2": 21.0,
       "CD1_1": -2.8e-4, "CD1_2": 0.0, "CD2_1": 0.0, "CD2_2": 2.8e-4}


@pytest.fixture
def files(make, tmp_path):
    """Two images of 60 x 40 pixels with the same 12 stars, 3 and 2 pixels apart, and a folder for the results."""
    places = np.random.default_rng(4).uniform((8, 8), (52, 32), (12, 2))
    y, x = np.mgrid[:40, :60]
    for i, name in enumerate(["a.fits", "b.fits"]):
        data = np.random.default_rng(i).normal(100, 1, (40, 60))
        for peak, (a, b) in enumerate(places, start=4):
            data += 200 * peak * np.exp(-((x - a - 3 * i) ** 2 + (y - b - 2 * i) ** 2) / 4)
        make(data, f"in/{name}", header=Header({**WCS, "FILTER": "V"}))
    (tmp_path / "out").mkdir()
    return tmp_path


@pytest.fixture
def im(monkeypatch, capsys):
    """Run `im` with arguments and give what it prints."""

    def _im(*arguments):
        monkeypatch.setattr(sys, "argv", ["im", *map(str, arguments)])
        commands.main()
        return capsys.readouterr().out

    return _im


def image(path):
    return Fits.from_path(str(path))


@pytest.mark.parametrize("typed, value", [
    ("10", 10), ("-3", -3), ("2.50", 2.5), ("-1e-3", -0.001), (".5", 0.5), ("T", True), ("F", False),
    ("V", "V"), ("2024-05-01", "2024-05-01"), ("1_000", "1_000"), ("nan", "nan"), ("1e999", "1e999"), ("12:30", "12:30"),
])
def test_hedit_writes_numbers_as_numbers(im, files, typed, value):
    # argparse takes -1e-3 for an option unless it is written with =
    value_as_typed = [f"--value={typed}"] if "e-" in typed else ["--value", typed]
    im("hedit", files / "in/*.fits", "MYKEY", *value_as_typed, "--comment", "mine")
    for name in ("a.fits", "b.fits"):
        header = image(files / "in" / name).pure_header()
        assert header["MYKEY"] == value and type(header["MYKEY"]) is type(value)
        assert header.comments["MYKEY"] == "mine"


def test_hedit_can_be_told_to_write_text(im, files):
    im("hedit", files / "in/a.fits", "MYKEY", "--value", "0012", "--text")
    assert image(files / "in/a.fits").pure_header()["MYKEY"] == "0012"


def test_hedit_copies_and_deletes(im, files):
    im("hedit", files / "in/a.fits", "MYKEY", "--value", "CRPIX1", "--value-is-key")
    assert image(files / "in/a.fits").pure_header()["MYKEY"] == 31
    im("hedit", files / "in/a.fits", "MYKEY", "--delete")
    assert "MYKEY" not in image(files / "in/a.fits").pure_header()


@pytest.mark.parametrize("arguments, radians", [(["0.5"], 0.5), (["-0.5"], -0.5), (["30.5", "--degrees"], math.radians(30.5))])
def test_rotate(im, files, arguments, radians):
    angle, *options = arguments
    im("rotate", files / "in/*.fits", angle, files / "out", *options)
    for name in ("a.fits", "b.fits"):
        np.testing.assert_allclose(image(files / "out" / name).data(), image(files / "in" / name).rotate(radians).data())


@pytest.mark.parametrize("reference", ["1", "in/b.fits"])
def test_align(im, files, reference):
    """The reference is the number of an image, or a file."""
    im("align", files / "in/*.fits", files / reference if "/" in reference else reference, files / "out")
    before, after, target = (image(files / each).data()[6:-6, 6:-6] for each in ("in/a.fits", "out/a.fits", "in/b.fits"))
    assert np.abs(after - target).max() < 0.2 * np.abs(before - target).max()


def test_align_with_neither(im, files):
    with pytest.raises(ValueError, match="path or a number"):
        im("align", files / "in/*.fits", "nosuch.fits", files / "out")


@pytest.mark.parametrize("options, sepmed, gain_apply", [
    ([], True, True), (["--no-sepmed"], False, True), (["--no-gain_apply"], True, False), (["--sepmed", "--gain_apply"], True, True)
])
def test_clean(im, files, options, sepmed, gain_apply):
    im("clean", files / "in/a.fits", files / "out", "--gain", "2", *options)
    expected = image(files / "in/a.fits").cosmic_clean(gain=2, sepmed=sepmed, gain_apply=gain_apply).data()
    result = image(files / "out/a.fits").data()
    np.testing.assert_allclose(result, expected)
    assert (np.median(result) > 150) == gain_apply


def test_header(im, files):
    answer = json.loads(im("header", files / "in/*.fits"))
    assert {Path(path).name: cards["FILTER"] for path, cards in answer.items()} == {"a.fits": "V", "b.fits": "V"}


def test_value(im, files):
    (value,), = [list(each.values()) for each in json.loads(im("value", files / "in/a.fits", 50, 30)).values()]
    assert value == pytest.approx(image(files / "in/a.fits").data()[30, 50])


def test_stat(im, files):
    (answer,) = json.loads(im("stat", files / "in/a.fits")).values()
    assert answer["mean"] == pytest.approx(image(files / "in/a.fits").data().mean())


@pytest.mark.parametrize("operator, function", [
    ("+", np.add), ("-", np.subtract), ("*", np.multiply), ("/", np.divide), ("**", np.power), ("^", np.power)
])
def test_arith_with_a_number(im, files, operator, function):
    im("arith", files / "in/a.fits", operator, "1.5", files / "out")
    np.testing.assert_allclose(image(files / "out/a.fits").data(), function(image(files / "in/a.fits").data(), 1.5), rtol=1e-5)


def test_arith_with_a_file(im, files):
    im("arith", files / "in/*.fits", "-", files / "in/a.fits", files / "out")
    np.testing.assert_allclose(image(files / "out/a.fits").data(), 0)
    assert np.abs(image(files / "out/b.fits").data()).max() > 10


@pytest.mark.parametrize("command, arguments, shape", [
    ("bin", (3, 2), (20, 20)), ("crop", (5, 10, 30, 20), (20, 30)), ("shift", (4, -2), (40, 60))
])
def test_moving_pixels(im, files, command, arguments, shape):
    im(command, files / "in/*.fits", *arguments, files / "out")
    original = image(files / "in/a.fits")
    expected = {"bin": lambda: original.bin([3, 2]), "crop": lambda: original.crop(5, 10, 30, 20),
                "shift": lambda: original.shift(4, -2)}[command]().data()
    result = image(files / "out/a.fits").data()
    assert result.shape == shape
    np.testing.assert_allclose(result, expected)


def test_pixels_and_skys(im, files):
    (sky,) = json.loads(im("p2s", files / "in/a.fits", 30, 20)).values()
    assert (sky["ra"], sky["dec"]) == pytest.approx((85.18969, -2.5))
    (pixel,) = json.loads(im("s2p", files / "in/a.fits", 85.18969, -2.5)).values()
    assert (pixel["xcentroid"], pixel["ycentroid"]) == pytest.approx((30, 20), abs=1e-5)


def test_map2sky(im, files):
    answer = json.loads(im("map2sky", files / "in/a.fits"))
    assert list(answer) == ["* zet Ori"]
    assert (answer["* zet Ori"]["x"], answer["* zet Ori"]["y"]) == pytest.approx((30, 20), abs=1e-5)


def test_show(im, files, monkeypatch):
    shown = []
    monkeypatch.setattr("matplotlib.pyplot.show", lambda *_, **__: shown.append(True))
    im("show", files / "in/*.fits")
    assert shown


OUTPUTS = {
    "arith": ["+", "2"], "bin": ["2", "2"], "crop": ["5", "5", "20", "10"], "rotate": ["90"], "shift": ["2", "1"],
    "clean": [], "align": ["0"]
}


@pytest.mark.parametrize("command", OUTPUTS)
def test_the_output_folder_is_made(im, files, command):
    im(command, files / "in/*.fits", *OUTPUTS[command], files / "new/folder")
    assert sorted(each.name for each in (files / "new/folder").iterdir()) == ["a.fits", "b.fits"]


def test_a_file_is_no_output_folder(im, files):
    with pytest.raises(NotADirectoryError, match="not a folder"):
        im("shift", files / "in/*.fits", 2, 1, files / "in/a.fits")


def test_without_a_command_the_help_is_shown(im):
    assert "map2sky" in im()
