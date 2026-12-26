"""Astrometry: coordinates, pixels <-> sky, Simbad and plate solving (network mocked)."""

import bz2
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest
import requests
from astropy import units as u
from astropy.coordinates import Angle, Latitude, SkyCoord
from astropy.io import fits
from astropy.table import Column, MaskedColumn, QTable, Table
from astropy.utils.masked import Masked
from astropy.wcs import WCS
from pyvo.dal.exceptions import DALFormatError, DALQueryError, DALServiceError

from myraflib import _astrometry as A
from myraflib import _worker, temp
from myraflib.config import SIMBAD_SERVER, config
from myraflib.errors import ApiKeyError, CoordinateError, NotSolvedError, ShapeMismatchError, SimbadError, SolveError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray


def copy(image: Fits) -> Fits:
    """Return an in-memory copy, so an in-place operation leaves ``image`` as it was."""
    return Fits(ccd=image.ccd())


def _solved_header() -> fits.Header:
    """An astrometry.net-like WCS answer (TAN-SIP), as astroquery returns it."""
    header = fits.Header()
    header["WCSAXES"] = 2
    header["CTYPE1"], header["CTYPE2"] = "RA---TAN-SIP", "DEC--TAN-SIP"
    header["CRPIX1"], header["CRPIX2"] = 446.0, 447.0
    header["CRVAL1"], header["CRVAL2"] = 85.27, -2.46
    header["CD1_1"], header["CD1_2"], header["CD2_1"], header["CD2_2"] = -4.7e-4, 1e-6, -1e-6, 4.7e-4
    header["A_ORDER"] = header["B_ORDER"] = 2
    header["A_2_0"], header["B_0_2"] = 1e-7, -1e-7
    header["IMAGEW"], header["IMAGEH"] = 891, 893
    return header


@pytest.fixture
def plain() -> Fits:
    """sample.fits without any WCS."""
    header = Fits.sample().pure_header()
    for key in [k for k in header if A._storage.WCS_KEYWORD.match(k) or A._storage.DSS_KEYWORD.match(k)]:
        header.remove(key, remove_all=True)
    return Fits.from_data_header(Fits.sample().data(), header)


# ----- parse_coords -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "ra", "dec"),
    [
        ({"ra": "05:41:00", "dec": "-02:27:00"}, 85.25, -2.45),
        ({"ra": "5h41m00s", "dec": "-2d27m00s"}, 85.25, -2.45),
        ({"ra": 85.25, "dec": -2.45}, 85.25, -2.45),
        ({"ra": "85.25", "dec": "-2.45"}, 85.25, -2.45),
        ({"skys": "05:41:00 -02:27:00"}, 85.25, -2.45),
        ({"skys": "85.25, -2.45"}, 85.25, -2.45),
        ({"skys": "05:41:00, -02:27:00"}, 85.25, -2.45),
        ({"skys": "05 41 00 -02 27 00"}, 85.25, -2.45),
        ({"skys": SkyCoord(85.25, -2.45, unit="deg")}, 85.25, -2.45),
        ({"skys": SkyCoord(85.25 * u.deg, -2.45 * u.deg, frame="fk5")}, None, None),
        ({"ra": 8 * u.hourangle, "dec": 10 * u.deg}, 120, 10),
        ({"ra": 8 * u.hour, "dec": 600 * u.arcmin}, 120, 10),  # hours of angle, as in astropy
        ({"ra": np.deg2rad(120) * u.rad, "dec": np.deg2rad(10) * u.rad}, 120, 10),
        ({"ra": Angle("8h"), "dec": Latitude("10d")}, 120, 10),
        ({"ra": u.Quantity(120.0), "dec": 10}, 120, 10),  # no unit
        ({"ra": "120d", "dec": "10d"}, 120, 10),
        ({"ra": "8:00:00", "dec": 10}, 120, 10),
    ],
)
def test_parse_coords_forms(kwargs: dict[str, Any], ra: float | None, dec: float | None) -> None:
    coords = A.parse_coords(**kwargs)
    assert coords.shape == (1,) and coords.frame.name == "icrs"
    if ra is not None:
        assert coords.ra.deg[0] == pytest.approx(ra) and coords.dec.deg[0] == pytest.approx(dec)


def test_parse_coords_lists() -> None:
    assert A.parse_coords(ra=[1, 2], dec=[3, 4]).shape == (2,)
    assert A.parse_coords(["05:41:00 -02:27:00", "05:42:00 -02:28:00"]).shape == (2,)
    both = A.parse_coords([SkyCoord(1, 2, unit="deg"), SkyCoord(3, 4, unit="deg")])
    assert both.ra.deg.tolist() == pytest.approx([1, 3])
    assert A.parse_coords(SkyCoord([1, 2], [3, 4], unit="deg")).shape == (2,)
    assert A.parse_coords([]).shape == A.parse_coords(ra=[], dec=[]).shape == (0,)


def test_table_positions() -> None:
    sky, other = SkyCoord([1, 2], [3, 4], unit="deg"), {"ra": [5.0, 6.0], "dec": [7.0, 8.0]}
    pixels = {"x": MaskedColumn([1, 2], mask=[False, True]), "y": [3.0, 4.0]}

    def read(**columns: Any) -> list[list[float]]:
        found = A.table_positions(QTable(columns))
        return [[place.ra.deg, place.dec.deg] for place in found] if isinstance(found, SkyCoord) else found.tolist()

    assert read(**pixels, sky=sky, **other) == [[1, 3]]  # pixels first, and the masked row is left out
    for column in (sky, ["1 3", "2 4"], [b"1 3", b"2 4"], np.array(["1 3", "2 4"], dtype=object)):
        assert np.allclose(read(sky=column, **other), [[1, 3], [2, 4]])
    assert np.allclose(read(sky=["1 3", ""]), [[1, 3]]) and read(sky=["", ""]) == []
    for brightness in ([10.0, 11.0], [10, 11] * u.adu):  # photometry's sky is not a position
        assert np.allclose(read(sky=brightness, **other), [[5, 7], [6, 8]])
        with pytest.raises(KeyError, match="no x/y, .* sky or ra/dec columns"):
            read(sky=brightness)
    with pytest.raises(CoordinateError, match="cannot read"):
        read(ra=["a", "b"], dec=["c", "d"])


def test_parse_coords_mixes_ways_to_write_dec() -> None:
    coords = A.parse_coords(ra=[1, "2", 3.0], dec=[-2.1234567890123, "-2.5", "-2d30m00s"])
    assert coords.ra.deg.tolist() == [1, 2, 3] and coords.dec.deg.tolist() == [-2.1234567890123, -2.5, -2.5]


@pytest.mark.parametrize("ra", [
    [120.0, 0.0, 135.0] * u.deg,
    [8.0, 0.0, 9.0] * u.hourangle,
    [8 * u.hourangle, 0 * u.deg, 135.0],
    Column([8.0, 0.0, 9.0], unit="hourangle"),
    Column([8, 0, 9], unit="h"),
    Column([120.0, 0.0, 135.0], unit=u.UnrecognizedUnit("DEG")),
    Column([120.0, 0.0, 135.0], unit=u.UnrecognizedUnit("degrees")),
    Column([8.0, 0.0, 9.0], unit=u.UnrecognizedUnit("hrs")),
    Column(["08:00:00", "00:00:00", "09:00:00"], unit=u.UnrecognizedUnit("h:m:s")),
    Column([b"08:00:00", b"00:00:00", b"09:00:00"]),
    np.array([120, 0, 135]),
])
def test_parse_coords_reads_columns_in_their_unit(ra: Any) -> None:
    coords = A.parse_coords(ra=ra, dec=[1, 2, 3] * u.deg)
    assert coords.ra.deg.tolist() == pytest.approx([120, 0, 135])
    assert coords.dec.deg.tolist() == pytest.approx([1, 2, 3])


@pytest.mark.parametrize("ra", [
    Masked([120.0, 999.0, 135.0] * u.deg, mask=[False, True, False]),
    MaskedColumn([8.0, 999.0, 9.0], mask=[False, True, False], unit="hourangle"),
    MaskedColumn([120, 999, 135], mask=[False, True, False]),
    list(MaskedColumn([120.0, 999.0, 135.0], mask=[False, True, False])),
    MaskedColumn(["08:00:00", "N/A", "09:00:00"], mask=[False, True, False]),
    Column(["08:00:00", "", "09:00:00"]),  # a VOTable does not say that a text is missing
])
def test_a_column_without_a_value_gives_no_position(ra: Any) -> None:
    coords = A.parse_coords(ra=ra, dec=[1.0, 2.0, 3.0])
    assert coords.ra.deg.tolist() == pytest.approx([120, np.nan, 135], nan_ok=True)
    assert coords.dec.deg.tolist() == pytest.approx([1, np.nan, 3], nan_ok=True)
    assert np.isnan(A.parse_coords(ra=[120.0, 1.0] * u.deg, dec=Masked([1, 2] * u.deg, mask=[True, True])).ra).all()


@pytest.mark.parametrize(("ra", "dec", "message"), [
    (8 * u.m, 1, "RA is in m, which is not a unit of angle"),
    (1, [1] * u.s, "Dec is in s, which is not"),
    (Column([1.0], unit=u.UnrecognizedUnit("furlongs")), 1, "RA is in furlongs, which is not"),
    (8 * u.hourangle, 100 * u.deg, "cannot read the coordinates"),
    ("", "", "cannot read the coordinates"),  # typed, not a column
])
def test_units_that_are_no_angle_are_refused(ra: Any, dec: Any, message: str) -> None:
    with pytest.raises(CoordinateError, match=message):
        A.parse_coords(ra=ra, dec=dec)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"ra": "x", "dec": 1},
        {"skys": "1 2 3"},
        {"skys": [1, 2]},
        {"skys": ["05:41:00 -02:27:00", "85 2"]},
        {"ra": [1, "05:00:00"], "dec": [1, 2]},
        {"ra": 1},
        {},
        {"skys": "1 2", "ra": 1, "dec": 2},
        {"ra": [1, 2], "dec": [1]},
        {"ra": 1, "dec": 100},
    ],
)
def test_parse_coords_errors(kwargs: dict[str, Any]) -> None:
    with pytest.raises(CoordinateError):
        A.parse_coords(**kwargs)


# ----- pixels <-> sky ---------------------------------------------------------------


def test_round_trip_on_sample(sample: Fits) -> None:
    forward = sample.pixels_to_skys([0, 445.5, 890], [0, 446.25, 892])
    assert forward.colnames == ["image", "x", "y", "sky"]
    assert forward["image"][0] == sample.label and forward["x"].unit == u.pix
    back = sample.skys_to_pixels(forward["sky"])
    assert np.allclose(back["x"].value, [0, 445.5, 890], atol=1e-6)
    assert np.allclose(back["y"].value, [0, 446.25, 892], atol=1e-6)
    ra, dec = WCS(sample.pure_header()).pixel_to_world_values(445.5, 446.25)
    assert forward["sky"][1].ra.deg == pytest.approx(ra) and forward["sky"][1].dec.deg == pytest.approx(dec)


def test_pixels_to_skys_takes_tables(sample: Fits) -> None:
    sources = sample.extract(threshold=8)[:3]
    from_table = sample.pixels_to_skys(sources)
    assert np.allclose(from_table["x"].value, sources["x_centroid"])
    picked = QTable({"x": [10.0, 20.0] * u.pix, "y": [30.0, 40.0] * u.pix})
    assert sample.pixels_to_skys(picked)["y"].value.tolist() == [30, 40]
    assert len(sample.pixels_to_skys([(1, 2), (3, 4)])) == 2


def test_skys_to_pixels_with_units(sample: Fits) -> None:
    sky = sample.pixels_to_skys([100, 300], [200, 400])["sky"]
    table = sample.skys_to_pixels(ra=sky.ra.to(u.hourangle), dec=sky.dec.to(u.rad))
    assert np.allclose(table["x"].value, [100, 300]) and np.allclose(table["y"].value, [200, 400])
    rows = QTable({"ra": Masked(sky.ra.to(u.deg), mask=[True, False]), "dec": sky.dec.to(u.deg)})
    table = sample.skys_to_pixels(ra=rows["ra"], dec=rows["dec"])  # a row for each position, also for the missing one
    assert np.isnan(table["x"][0]) and table["x"][1].value == pytest.approx(300)


def test_skys_to_pixels_with_strings(sample: Fits) -> None:
    sky = sample.pixels_to_skys(100, 200)["sky"][0]
    text = sky.to_string("hmsdms", sep=":", precision=4)
    table = sample.skys_to_pixels(text)
    assert table["x"][0].value == pytest.approx(100, abs=0.01)
    table = sample.skys_to_pixels(ra=sky.ra.deg, dec=sky.dec.deg)
    assert table["y"][0].value == pytest.approx(200, abs=1e-6)


SYSTEMS = [
    (("RA---TAN", "DEC--TAN"), {}, SkyCoord(120, 10, unit="deg")),
    (("DEC--TAN", "RA---TAN"), {}, SkyCoord(120, 10, unit="deg")),  # Dec along the lines
    (("RA---TAN", "DEC--TAN"), {"RADESYS": "FK4", "EQUINOX": 1950.0},
     SkyCoord(120, 10, unit="deg", frame="fk4", equinox="B1950")),
    (("GLON-TAN", "GLAT-TAN"), {}, SkyCoord(120, 10, unit="deg", frame="galactic")),
    (("GLON-TAN", "GLAT-TAN"), {"RADESYS": "ICRS"}, SkyCoord(120, 10, unit="deg", frame="galactic")),
    (("SLON-TAN", "SLAT-TAN"), {}, SkyCoord(120, 10, unit="deg", frame="supergalactic")),
    (("ELON-TAN", "ELAT-TAN"), {}, SkyCoord(120, 10, unit="deg", frame="barycentricmeanecliptic")),
    (("ELON-TAN", "ELAT-TAN"), {"RADESYS": "FK5", "EQUINOX": 2015.5},
     SkyCoord(120, 10, unit="deg", frame="barycentricmeanecliptic", equinox="J2015.5")),
    (("ELON-TAN", "ELAT-TAN"), {"RADESYS": "FK4"},
     SkyCoord(120, 10, unit="deg", frame="barycentricmeanecliptic", equinox="B1950")),
]


@pytest.mark.parametrize(("axes", "keywords", "middle"), SYSTEMS)
def test_every_kind_of_axes_gives_icrs(sky_header: Callable[..., fits.Header], axes: tuple[str, str],
                                       keywords: dict[str, Any], middle: SkyCoord) -> None:
    image = Fits.from_data_header(np.zeros((100, 100)), sky_header(*axes, **keywords))
    table = image.pixels_to_skys([49, 10, 90], [49, 80, 20])
    assert table["sky"].frame.name == "icrs"
    assert table["sky"][0].separation(middle).arcsec < 1e-3
    back = image.skys_to_pixels(table["sky"])
    assert np.allclose(back["x"].value, [49, 10, 90], atol=1e-5)
    assert np.allclose(back["y"].value, [49, 80, 20], atol=1e-5)
    answer = Table({"main_id": ["Star"], "ra": [middle.icrs.ra.deg], "dec": [middle.icrs.dec.deg]})
    with mock.patch("astroquery.simbad.Simbad.query_tap", return_value=answer) as query:
        found = image.map_to_sky()
    assert found["x"].value == pytest.approx([49], abs=1e-5) and found["y"].value == pytest.approx([49], abs=1e-5)
    asked = query.call_args.args[0].split("POLYGON('ICRS', ")[1].rstrip(")").split(", ")
    corner = image.pixels_to_skys(-0.5, -0.5)["sky"][0]
    assert [float(number) for number in asked[:2]] == pytest.approx([corner.ra.deg, corner.dec.deg], abs=1e-6)


def test_axes_without_ra_and_dec(sky_header: Callable[..., fits.Header]) -> None:
    solar = Fits.from_data_header(np.zeros((100, 100)), sky_header("HPLN-TAN", "HPLT-TAN"))
    for ask in (lambda: solar.pixels_to_skys(1, 1), lambda: solar.skys_to_pixels(ra=1, dec=1), solar.map_to_sky):
        with pytest.raises(CoordinateError, match="the axes HPLN-TAN and HPLT-TAN have no RA and Dec"):
            ask()
    unknown = Fits.from_data_header(np.zeros((100, 100)), sky_header("RA---TAN", "DEC--TAN", RADESYS="GAPPT"))
    with pytest.raises(CoordinateError, match="GAPPT"):
        unknown.pixels_to_skys(1, 1)


def test_not_solved(plain: Fits) -> None:
    with pytest.raises(NotSolvedError, match=plain.label):  # which image of a batch
        plain.pixels_to_skys(1, 1)
    with pytest.raises(NotSolvedError):
        plain.skys_to_pixels(ra=1, dec=1)
    with pytest.raises(NotSolvedError):
        plain.map_to_sky()


def test_pixel_lengths_must_match(sample: Fits) -> None:
    with pytest.raises(ShapeMismatchError):
        sample.pixels_to_skys([1, 2], [1])


# ----- Simbad ---------------------------------------------------------------------


def test_map_to_sky_keeps_objects_inside(sample: Fits) -> None:
    inside = sample.pixels_to_skys([100, 700], [200, 800])["sky"]
    outside = sample.pixels_to_skys([-200], [-200])["sky"]
    answer = Table({
        "main_id": ["Star A", "Star B", "Far away"],
        "ra": [inside[0].ra.deg, inside[1].ra.deg, outside[0].ra.deg],
        "dec": [inside[0].dec.deg, inside[1].dec.deg, outside[0].dec.deg],
    })
    with mock.patch("astroquery.simbad.Simbad.query_tap", return_value=answer) as query:
        table = sample.map_to_sky()
    sql = query.call_args.args[0]
    assert "SELECT main_id, ra, dec FROM basic" in sql and "POLYGON('ICRS'" in sql
    assert table.colnames == ["image", "name", "x", "y", "sky"]
    assert table["name"].tolist() == ["Star A", "Star B"]
    assert np.allclose(table["x"].value, [100, 700], atol=1e-6)


def test_map_to_sky_nothing_found(sample: Fits) -> None:
    with mock.patch("astroquery.simbad.Simbad.query_tap", return_value=Table(names=("main_id", "ra", "dec"))):
        assert len(sample.map_to_sky()) == 0


MIRROR = "simbad.idia.ac.za"
NO_ANSWER = (r"Simbad \(simbad\.idia\.ac\.za\) does not answer; .* choose another server: "
             r"simbad\.cds\.unistra\.fr, simbad\.harvard\.edu$")


@pytest.mark.parametrize(("error", "message"), [
    (requests.ConnectionError("Max retries exceeded"), NO_ANSWER),
    (DALServiceError("Unable to access the capabilities endpoint at:\n- https..."), NO_ANSWER),
    (DALFormatError(requests.ConnectionError("Connection aborted")), NO_ANSWER),  # dropped while it answered
    (DALQueryError("bad polygon"), r"Simbad \(simbad\.idia\.ac\.za\) refused the query: bad polygon"),
])
def test_map_to_sky_failures(sample: Fits, error: Exception, message: str) -> None:
    with mock.patch("astroquery.simbad.Simbad.query_tap", side_effect=error) as query, \
            pytest.raises(SimbadError, match=message) as raised:
        sample.map_to_sky(MIRROR)
    assert "\n" not in str(raised.value)
    assert query.call_count == 1  # no other server is asked instead


# ----- the Simbad server ------------------------------------------------------------


@pytest.fixture
def asked() -> Iterator[list[str]]:
    """The servers asked, in order; every one of them finds nothing."""
    servers: list[str] = []
    client = A._simbad

    def recorded(server: str) -> Any:
        servers.append(server)
        return client(server)

    nothing = Table(names=("main_id", "ra", "dec"))
    with mock.patch.object(A, "_simbad", recorded), \
            mock.patch("astroquery.simbad.Simbad.query_tap", return_value=nothing):
        yield servers


def test_the_server_is_the_argument_or_the_setting(sample: Fits, asked: list[str]) -> None:
    images = FitsArray([sample, sample])
    sample.map_to_sky()
    config.set(SIMBAD_SERVER, MIRROR)
    sample.map_to_sky()
    sample.map_to_sky("simbad.harvard.edu")
    assert asked == ["simbad.cds.unistra.fr", MIRROR, "simbad.harvard.edu"]
    asked.clear()
    images.map_to_sky()
    images.map_to_sky(server="simbad.harvard.edu")
    assert asked == [MIRROR] * 2 + ["simbad.harvard.edu"] * 2
    assert config.get(SIMBAD_SERVER) == MIRROR  # an argument is not stored


def test_the_default_server_is_the_first_of_astroquery_s() -> None:
    assert A.simbad_servers()[0] == config.default(SIMBAD_SERVER) == "simbad.cds.unistra.fr"
    assert MIRROR in A.simbad_servers()


def test_an_unknown_server_is_refused(sample: Fits, asked: list[str]) -> None:
    for images in (sample, FitsArray([sample])):
        with pytest.raises(ValueError, match="server='simbad.example.org' is not valid; use one of 'simbad.cds"):
            images.map_to_sky("simbad.example.org")
    config.set(SIMBAD_SERVER, "simbad.example.org")
    with pytest.raises(ValueError, match="edit.wcs.simbad_server='simbad.example.org' is not valid"):
        sample.map_to_sky()
    assert not asked


def test_astroquery_s_own_client_keeps_its_server() -> None:
    from astroquery.simbad import Simbad, conf

    before = Simbad.server, conf.server
    client = A._simbad(MIRROR)
    assert client.server == MIRROR and client.tap.baseurl == f"https://{MIRROR}/simbad/sim-tap"
    assert (Simbad.server, conf.server) == before and client is not Simbad
    assert A._simbad(MIRROR).tap is client.tap  # so its capabilities are read once
    assert A._simbad("simbad.harvard.edu").tap is not client.tap


# Stands in for astroquery in the worker processes, which a mock does not reach: names the server asked.
FAKE_ASTROQUERY = """
from types import SimpleNamespace
from astropy.table import Table

conf = SimpleNamespace(servers_list=["simbad.cds.unistra.fr", "simbad.harvard.edu", "simbad.idia.ac.za"])

class Client:
    server, tap = conf.servers_list[0], None

    def query_tap(self, query):
        ra, dec = query.split("POLYGON('ICRS', ")[1].split(", ")[:2]
        return Table({"main_id": [self.server], "ra": [float(ra) - 0.01], "dec": [float(dec) + 0.01]})

Simbad = Client()
"""


def test_the_server_reaches_the_workers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "fake" / "astroquery"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "simbad.py").write_text(FAKE_ASTROQUERY)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(package.parent), os.environ.get("PYTHONPATH", "")]))
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9")  # nothing answers there: no way to the network
    monkeypatch.setattr(_worker, "pool", _worker.Pool())  # workers of its own, with this environment
    images = FitsArray.from_paths([Fits.sample().save(tmp_path / f"{name}.fits").path for name in "ab"], workers=2)
    try:
        assert images.map_to_sky("simbad.harvard.edu")["name"].tolist() == ["simbad.harvard.edu"] * 2
        config.set(SIMBAD_SERVER, MIRROR)  # read here: the workers do not see the settings of the tests
        assert images.map_to_sky()["name"].tolist() == [MIRROR] * 2
    finally:
        _worker.pool.stop()


# ----- plate solving ----------------------------------------------------------------


class FakeAstrometry:
    """Stands in for astroquery's AstrometryNet; records what was sent."""

    answer: Any = None
    error: Exception | None = None
    calls: list[tuple[str, Any]] = []

    def __init__(self) -> None:
        self.api_key = ""

    def solve_from_source_list(self, x: Any, y: Any, width: int, height: int, **options: Any) -> Any:
        FakeAstrometry.calls.append(("sources", (np.asarray(x), np.asarray(y), width, height, options,
                                                 self.api_key)))
        return self._reply()

    def solve_from_image(self, path: str, **options: Any) -> Any:
        with open(path, "rb") as handle:
            FakeAstrometry.calls.append(("image", (path, handle.read(), options, self.api_key)))
        return self._reply()

    def _reply(self) -> Any:
        if FakeAstrometry.error is not None:
            raise FakeAstrometry.error
        return FakeAstrometry.answer


@pytest.fixture
def fake_astrometry() -> Any:
    FakeAstrometry.answer, FakeAstrometry.error, FakeAstrometry.calls = _solved_header(), None, []
    with mock.patch("astroquery.astrometry_net.AstrometryNet", FakeAstrometry):
        yield FakeAstrometry


def test_solve_from_sources(plain: Fits, fake_astrometry: Any) -> None:
    solved = copy(plain).solve_field(api_key="secret", timeout=30)
    kind, (xs, ys, width, height, options, key) = fake_astrometry.calls[0]
    assert kind == "sources" and key == "secret"
    assert (width, height) == (891, 893)
    assert options["solve_timeout"] == 30
    assert 10 <= len(xs) <= A.MAX_UPLOADED_SOURCES
    assert xs.min() >= 1 and ys.min() >= 1  # 1-based, as astrometry.net expects
    header = solved.pure_header()
    assert header["CTYPE1"] == "RA---TAN-SIP" and header["A_2_0"] == pytest.approx(1e-7)
    assert "IMAGEW" not in header  # only the WCS is merged in
    assert solved.history()[0].startswith("solve_field(timeout=30, force_image_upload=False)")
    assert "secret" not in "".join(solved.history(myraf_only=False))
    assert plain.ccd().wcs is None


def test_solve_replaces_old_wcs(sample: Fits, fake_astrometry: Any) -> None:
    solved = copy(sample).solve_field(api_key="k", force_image_upload=True)
    header = solved.pure_header()
    assert header["CRVAL1"] == 85.27 and "AMDX1" not in header and "PLTSCALE" not in header
    kind, (path, content, options, _) = fake_astrometry.calls[0]
    assert kind == "image" and path.endswith(".fits.bz2") and options["force_image_upload"]
    assert np.array_equal(fits.HDUList.fromstring(bz2.decompress(content))[0].data, sample.data())


def test_solve_uploads_image_when_few_sources(fake_astrometry: Any) -> None:
    blank = Fits.from_data_header(np.random.default_rng(0).normal(100, 1, (64, 64)))
    copy(blank).solve_field(api_key="k")
    assert fake_astrometry.calls[0][0] == "image"


def test_solve_survives_another_myraf_starting(plain: Fits, fake_astrometry: Any,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """A MYRaf process that starts cleans leftovers: never the folders of a solve that is running."""
    save, upload = A._storage.save, FakeAstrometry.solve_from_image

    def save_then_clean(*args: Any, **options: Any) -> None:
        save(*args, **options)
        temp.auto_clean()

    def clean_then_upload(self: FakeAstrometry, path: str, **options: Any) -> Any:
        temp.auto_clean()
        return upload(self, path, **options)

    monkeypatch.setattr(A._storage, "save", save_then_clean)
    monkeypatch.setattr(FakeAstrometry, "solve_from_image", clean_then_upload)
    copy(plain).solve_field(api_key="k", force_image_upload=True)
    assert fake_astrometry.calls[0][0] == "image"
    assert len(temp.analyze()) == 0  # both folders are gone when the solve ends


def test_solve_needs_key(plain: Fits) -> None:
    with pytest.raises(ApiKeyError, match="nova.astrometry.net"):
        copy(plain).solve_field()


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        ({}, None, "could not solve"),
        (None, TimeoutError("slow"), "within 120 s"),
        (None, RuntimeError("Post of job failed"), "Post of job failed"),
        (fits.Header({"OBJECT": "no wcs"}), None, "without a usable WCS"),
    ],
)
def test_solve_failures(plain: Fits, fake_astrometry: Any, answer: Any, error: Exception | None,
                        message: str) -> None:
    fake_astrometry.answer, fake_astrometry.error = answer, error
    with pytest.raises(SolveError, match=message):
        copy(plain).solve_field(api_key="k", force_image_upload=True)
