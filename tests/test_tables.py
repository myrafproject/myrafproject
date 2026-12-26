"""Result tables made simple, to show, print or read them."""

from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.table import QTable
from astropy.time import Time

from myraflib import Fits
from myraflib.tables import (
    json_value, moved_positions, origin_note, plain_table, position_columns, read_table, timing_table,
)


def test_plain_table() -> None:
    table = QTable({
        "image": ["a", "b"],
        "x": [1.0, 2.0] * u.pix,
        "sky": SkyCoord([10.0, 20.0], [1.0, 2.0], unit="deg"),
        "other": SkyCoord([30.0, 40.0], [3.0, 4.0], unit="deg"),
        "datetime": Time(["2020-01-01T00:00:00", "2020-01-02T00:00:00"]),
        "same": np.array([1.5, 2.5], dtype=object),
        "mixed": np.array([30, "30s"], dtype=object),
    })
    table["missing"] = np.ma.MaskedArray(np.array(["x", None], dtype=object), mask=[False, True])
    plain = plain_table(table)
    assert plain.colnames == ["image", "x", "ra", "dec", "other_ra", "other_dec", "datetime", "same", "mixed",
                              "missing"]
    assert plain["x"].unit == u.pix and plain["x"].tolist() == [1.0, 2.0]
    assert plain["ra"].tolist() == [10.0, 20.0] and plain["other_dec"].tolist() == [3.0, 4.0]
    assert plain["datetime"][0] == "2020-01-01T00:00:00.000"
    assert plain["same"].dtype == np.float64
    assert plain["mixed"].tolist() == ["30", "30s"]
    assert plain["missing"].mask.tolist() == [False, True]


def test_plain_table_masked_quantity() -> None:
    from astropy.utils.masked import Masked

    table = QTable({"flux": Masked([1.0, 2.0] * u.adu, mask=[False, True])})
    plain = plain_table(table)
    assert plain["flux"].unit == u.adu and plain["flux"].mask.tolist() == [False, True]


def test_plain_table_leaves_out_what_a_mask_hides() -> None:
    """Also when there is still a value under the mask: it is not shown, and does not make text of the numbers."""
    table = QTable({"image": ["a", "b"]})
    table["value"] = np.ma.MaskedArray(np.array([5, "old"], dtype=object), mask=[False, True])
    plain = plain_table(table)
    assert plain["value"].dtype.kind == "i" and plain["value"].tolist() == [5, None]


def test_json_value() -> None:
    assert json_value(np.int64(3)) == 3 and type(json_value(np.int64(3))) is int
    assert json_value(np.float64("nan")) is None
    assert json_value(np.ma.masked) is None
    assert json_value(b"text") == "text"
    assert json_value("text") == "text"


def test_position_columns() -> None:
    assert position_columns(["y", "id", "x", "x_centroid"]) == ("x", "y")
    assert position_columns(["x", "y", "x_centroid", "y_centroid"]) == ("x_centroid", "y_centroid")
    assert position_columns(["x", "y_centroid", "ra", "dec"]) is None


def test_moved_positions() -> None:
    table = QTable({"x": [1.0] * u.pix, "y": [2.0] * u.pix, "x_centroid": [3.0], "y_centroid": [4.0],
                    "flux": [5.0]})
    moved = moved_positions(table, 1)
    assert moved["x"].unit == u.pix and moved["x"].value.tolist() == [2.0] and moved["y_centroid"].tolist() == [5.0]
    assert moved["flux"].tolist() == [5.0] and table["x"][0] == 1.0 * u.pix  # the original is unchanged


def test_origin_note() -> None:
    table = QTable({"image": ["a"], "xcentroid": [1.0], "ycentroid": [2.0]})
    assert origin_note(table) == "pixel positions count from 0 (add 1 for IRAF/DS9)"
    assert origin_note(table, 1) == "pixel positions count from 1 (IRAF/DS9)"
    assert origin_note(QTable({"image": ["a"], "ra": [1.0]})) == ""


@pytest.mark.parametrize(("name", "kind"), [("stars.ecsv", "ascii.ecsv"), ("stars.csv", "ascii.csv"),
                                            ("stars.fits", "fits"), ("stars.vot", "votable")])
def test_read_table_knows_the_kind_of_file(tmp_path: Path, name: str, kind: str) -> None:
    table = QTable({"x": [1.5, 3.0], "y": [2.0, 4.0]})
    table.write(tmp_path / name, format=kind)
    assert read_table(tmp_path / name)["y"].tolist() == [2, 4]


def test_read_table_falls_back_to_ascii(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "stars.dat").write_text("x y\n1 2\n3 4\n")
    assert read_table(str(tmp_path / "stars.dat"))["y"].tolist() == [2, 4]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    assert read_table("~/stars.dat")["x"].tolist() == [1, 3]
    with pytest.raises(FileNotFoundError, match="no such file: .*nothing.csv"):
        read_table(tmp_path / "nothing.csv")


def test_timing_table_has_the_keywords_that_set_timing_writes() -> None:
    values = Fits.sample().timing(target=SkyCoord(85.25, -2.45, unit="deg"),
                                  location=EarthLocation.from_geodetic(150 * u.deg, 0 * u.deg, 2500 * u.m))
    own, iraf = timing_table(["a", "b"], [values, values]), timing_table(["a"], [values], iraf_keys=True)
    assert own.colnames == ["image", "MY-JD", "MY-HJD", "MY-BJD", "MY-ARMSS", "altitude"]
    assert iraf.colnames == ["image", "JD", "HJD", "MY-BJD", "AIRMASS", "altitude"]
    for table in (own, iraf):
        assert list(table[0])[1:] == [values.jd, values.hjd, values.bjd, values.airmass, values.altitude]
    assert own["image"].tolist() == ["a", "b"]
