"""Shared fixtures."""

import gc
import sys
import tempfile
import threading
import warnings
from collections.abc import Callable, Iterator
from functools import wraps
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.table import MaskedColumn, QTable
from astropy.utils.masked import Masked
from astropy.wcs import WCS, DistortionLookupTable, FITSFixedWarning

from myraflib.fits import Fits


@pytest.fixture(autouse=True)
def _quiet_wcs_warnings() -> None:
    warnings.simplefilter("ignore", FITSFixedWarning)


@pytest.fixture(autouse=True)
def config_folder(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep every test away from the user's real settings: config uses a fresh empty folder."""
    folder = tmp_path_factory.mktemp("config") / "MYRaf"
    monkeypatch.setattr("myraflib.config._default_folder", lambda: folder)
    return folder


@pytest.fixture
def cannot_store(config_folder: Path) -> None:
    """Nothing can be written to the settings folder: a file has its name. (A read-only one does not stop root.)"""
    config_folder.write_text("")


@pytest.fixture(autouse=True)
def system_temp(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give every test its own system temp folder, and no MYRaf session yet.

    The CLI and the GUI delete MYRaf's leftovers when they start, so tests that
    share a temp folder with another run could delete each other's files.
    """
    from myraflib import temp

    folder = tmp_path_factory.mktemp("system_temp")
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    monkeypatch.setenv("TMPDIR", str(folder))  # for the processes a test starts
    monkeypatch.setattr(temp, "_session", None)
    monkeypatch.setattr(temp, "_leftovers_checked", False)
    return folder


@pytest.fixture(autouse=True)
def no_screen() -> None:
    """Draw with Agg, which has no windows; where there is a screen, matplotlib would choose one that has."""
    matplotlib.use("agg")


@pytest.fixture(autouse=True)
def garbage_on_the_main_thread(request: pytest.FixtureRequest) -> Iterator[None]:
    """Collect garbage as the window does, also in tests that open only a part of it: else one may hang (issue #166).

    The automatic collection stays off for the tests that follow, as threads of the window may still be there.
    """
    if "qapp" in request.fixturenames:
        from myrafgui import garbage

        garbage.keep_on_main_thread(request.getfixturevalue("qapp"))
    yield
    if not gc.isenabled():
        sys.modules["myrafgui.garbage"].collect()


@pytest.fixture(autouse=True)
def keys_released() -> Iterator[None]:
    """Let go of what a test has pressed: Ctrl counts as held after ``keyClick(..., ControlModifier)``."""
    yield
    widgets = sys.modules.get("PySide6.QtWidgets")
    if widgets is not None and widgets.QApplication.instance() and widgets.QApplication.keyboardModifiers():
        from PySide6 import QtCore, QtTest

        QtTest.QTest.keyRelease(widgets.QWidget(), QtCore.Qt.Key.Key_Control)


@pytest.fixture
def long_job(qtbot: Any) -> Iterator[Callable[[Any], threading.Event]]:
    """Start a job in a window that runs until the event returned is set."""
    ends = []

    def start(window: Any) -> threading.Event:
        ends.append(threading.Event())
        with qtbot.waitSignal(window.jobs.job_started, timeout=10000):
            window.jobs.submit("A long job", lambda progress, cancel: ends[-1].wait(10))
        return ends[-1]

    yield start
    for end in ends:
        end.set()


@pytest.fixture(autouse=True)
def one_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Batches run in the test process unless a test asks for workers (``FitsArray(..., workers=2)``)."""
    from myraflib.config import Config

    original = Config.worker_count

    @wraps(original)
    def worker_count(self: Config, requested: int | None = None) -> int:
        return original(self, 1 if requested is None else requested)

    monkeypatch.setattr(Config, "worker_count", worker_count)


@pytest.fixture
def sample() -> Fits:
    return Fits.sample()


@pytest.fixture
def small_header() -> fits.Header:
    """A small header with a plain TAN WCS."""
    header = fits.Header()
    header["CTYPE1"], header["CTYPE2"] = "RA---TAN", "DEC--TAN"
    header["CRPIX1"], header["CRPIX2"] = 5.0, 5.0
    header["CRVAL1"], header["CRVAL2"] = 10.0, 20.0
    header["CD1_1"], header["CD1_2"], header["CD2_1"], header["CD2_2"] = -1e-4, 0.0, 0.0, 1e-4
    header["OBJECT"] = "test"
    return header


@pytest.fixture
def sky_header() -> Callable[..., fits.Header]:
    """Make a header with any axes, for example ``sky_header("GLON-TAN", "GLAT-TAN")``, and more keywords.

    The 0-based pixel (49, 49) is at longitude 120°, latitude 10°.
    """
    def make(first: str, second: str, step: float = 0.001, **keywords: object) -> fits.Header:
        header = fits.Header()
        for axis, kind, sign in ((1, first, -1), (2, second, 1)):
            header[f"CTYPE{axis}"], header[f"CRPIX{axis}"] = kind, 50.0
            header[f"CRVAL{axis}"] = 10.0 if kind.startswith(("DEC", "GLAT", "SLAT", "ELAT", "HPLT")) else 120.0
            header[f"CDELT{axis}"] = sign * step
        header.update(keywords)
        return header

    return make


@pytest.fixture
def sky_tables(tmp_path: Path) -> Callable[[SkyCoord], list[Path]]:
    """Write tables with these sky positions in ``ra`` and ``dec``, or in ``sky``, and return the files.

    There is one for each unit and format, and one for each format with the positions as text. The second row has
    no position: the values that are written there, 0, are masked.
    """
    def write(sky: SkyCoord) -> list[Path]:
        missing, paths = np.arange(len(sky) + 1) == 1, []
        for name in ("deg.ecsv", "hourangle.ecsv", "rad.ecsv", "deg.fits", "rad.fits", "deg.vot", "hourangle.vot"):
            unit = u.Unit(name.partition(".")[0])
            columns = np.insert(sky.ra.to_value(unit), 1, 0.0) * unit, np.insert(sky.dec.rad, 1, 0.0) * u.rad
            paths.append((name, QTable([Masked(values, missing) for values in columns], names=["ra", "dec"])))
        text = (sky.ra.to_string(u.hour, sep=":", precision=8), sky.dec.to_string(u.deg, sep=":", precision=8))
        words = QTable([MaskedColumn(np.insert(values, 1, "0"), mask=missing) for values in text], names=["ra", "dec"])
        numbers = QTable([MaskedColumn(np.insert(values, 1, 0.0), mask=missing)
                          for values in (sky.ra.deg, sky.dec.deg)], names=["ra", "dec"])
        paths += [(f"text.{suffix}", words) for suffix in ("ecsv", "csv", "fits", "vot")] + [("numbers.csv", numbers)]
        both = QTable([MaskedColumn(np.insert(np.char.add(np.char.add(text[0], " "), text[1]), 1, "0"), mask=missing)],
                      names=["sky"])
        place = SkyCoord(*(Masked(np.insert(values, 1, 0.0), missing) for values in (sky.ra.deg, sky.dec.deg)),
                         unit="deg")
        paths += [(f"sky.{suffix}", QTable({"sky": place})) for suffix in ("ecsv", "fits")]
        paths += [(f"skytext.{suffix}", both) for suffix in ("ecsv", "csv", "fits", "vot")]
        for name, table in paths:
            table.write(tmp_path / name, **({"format": "votable"} if name.endswith("vot") else {}))
        return [tmp_path / name for name, _ in paths]

    return write


@pytest.fixture
def small(small_header: fits.Header) -> Fits:
    data = np.arange(100, dtype=np.uint16).reshape(10, 10)
    return Fits.from_data_header(data, small_header)


@pytest.fixture
def small_file(tmp_path: Path, small_header: fits.Header) -> Path:
    path = tmp_path / "small.fits"
    fits.PrimaryHDU(np.arange(100, dtype=np.int16).reshape(10, 10), small_header).writeto(path)
    return path


def _lookup_wcs() -> WCS:
    """A 60 x 40 image WCS with all three lookup-table distortions (CPDIS1, CPDIS2, D2IM1), on ramps."""
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crpix = [30.5, 20.5]
    wcs.wcs.crval = [150.0, 2.0]
    wcs.wcs.cd = [[-2.8e-4, 1.1e-5], [9.0e-6, 2.8e-4]]
    rows, cols = np.mgrid[0:9, 0:12].astype(np.float32)
    # Table pixels every 6 x 5 image pixels, starting at image pixel (1, 1).
    wcs.cpdis1 = DistortionLookupTable(0.02 * cols - 0.01 * rows, (1.0, 1.0), (1.0, 1.0), (6.0, 5.0))
    wcs.cpdis2 = DistortionLookupTable(0.015 * rows + 0.005 * cols * rows / 8, (1.0, 1.0), (1.0, 1.0), (6.0, 5.0))
    wcs.det2im1 = DistortionLookupTable(0.03 * np.sin(cols), (1.0, 1.0), (1.0, 1.0), (6.0, 5.0))
    wcs.wcs.set()
    return wcs


@pytest.fixture
def lookup_wcs() -> WCS:
    return _lookup_wcs()


@pytest.fixture
def lookup_file(tmp_path: Path) -> Path:
    """A FITS file whose WCS has lookup-table distortions, with their WCSDVARR / D2IMARR extensions."""
    hdul = _lookup_wcs().to_fits()
    hdul[0].data = np.random.default_rng(5).integers(0, 1000, size=(40, 60)).astype(np.uint16)
    hdul[0].header["OBJECT"] = "lookup"
    path = tmp_path / "lookup.fits"
    hdul.writeto(path)
    return path
