"""Phase 7e: the WCS form (pixels, sky positions, Simbad) and the Astrometry form; the network is mocked."""

import inspect
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest import mock

import numpy as np
import pytest
from astropy.io import fits
from astropy.table import QTable, Table
from astropy.wcs import WCS

pytest.importorskip("PySide6")
from PySide6 import QtWidgets  # noqa: E402

from myrafgui import app  # noqa: E402
from myrafgui.forms.astrometry import KEY, REMEMBER, AstrometryForm  # noqa: E402
from myrafgui.forms.base import BaseForm  # noqa: E402
from myrafgui.forms.photometry import PhotometryForm  # noqa: E402
from myrafgui.forms.wcs import PIXELS, SIMBAD, SKYS, WcsForm, read_skys  # noqa: E402
from myrafgui.main_window import MainWindow  # noqa: E402
from myrafgui.results import ResultWindow  # noqa: E402
from myrafgui.widgets import Toaster  # noqa: E402
from myraflib._astrometry import SIMBAD_SERVER, simbad_servers  # noqa: E402
from myraflib.config import DEFAULT_SETTINGS, config  # noqa: E402
from myraflib.fits import Fits  # noqa: E402
from myraflib.fitsarray import FitsArray  # noqa: E402

SHAPE = (200, 240)
SECRET = "k3y-of-the-test"


def _wcs(ra: float = 85.25) -> fits.Header:
    """Return a plain TAN WCS of 1 arcsec per pixel, as astrometry.net would give it."""
    header = fits.Header({"WCSAXES": 2, "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CUNIT1": "deg", "CUNIT2": "deg"})
    header.update({"CRPIX1": 60.5, "CRPIX2": 50.5, "CRVAL1": ra, "CRVAL2": -2.45, "CD1_1": -1 / 3600, "CD1_2": 0.0,
                   "CD2_1": 0.0, "CD2_2": 1 / 3600})
    return header


def _write(path: Path, seed: int, header: fits.Header) -> Path:
    y, x = np.indices(SHAPE)
    random = np.random.default_rng(seed)
    data = random.normal(100, 2, SHAPE)
    for x0, y0 in np.stack(np.meshgrid(range(20, 230, 45), range(20, 190, 40)), axis=-1).reshape(-1, 2):  # well apart
        dx, dy = random.uniform(-6, 6, 2)
        data += 900 * np.exp(-((x - x0 - dx) ** 2 + (y - y0 - dy) ** 2) / (2 * 1.3 ** 2))
    header["OBJECT"] = path.stem
    fits.PrimaryHDU(data.astype(np.float32), header).writeto(path)
    return path


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    """Two images with a WCS, a little apart on the sky."""
    return [_write(tmp_path / f"{name}.fits", seed, _wcs(85.25 + seed * 0.005)) for seed, name in enumerate("ab")]


@pytest.fixture
def plain(tmp_path: Path) -> list[Path]:
    """Two images without a WCS."""
    return [_write(tmp_path / f"plain{seed}.fits", seed, fits.Header()) for seed in range(2)]


@pytest.fixture
def window(qtbot: Any) -> MainWindow:
    main = app.create_window()
    qtbot.addWidget(main)
    main.show()
    return cast(MainWindow, main)


class FakeAstrometry:
    """Stands in for astroquery's AstrometryNet; records what was sent."""

    answers: list[Any] = []
    calls: list[tuple[str, str, int]] = []

    def __init__(self) -> None:
        self.api_key = ""

    def solve_from_source_list(self, x: Any, y: Any, width: int, height: int, **options: Any) -> Any:
        return self._reply("sources", options)

    def solve_from_image(self, path: str, **options: Any) -> Any:
        return self._reply("image", options)

    def _reply(self, kind: str, options: dict[str, Any]) -> Any:
        self.calls.append((kind, self.api_key, options["solve_timeout"]))
        answer = self.answers.pop(0) if self.answers else _wcs()
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def astrometry_net() -> Iterator[type[FakeAstrometry]]:
    FakeAstrometry.answers, FakeAstrometry.calls = [], []
    with mock.patch("astroquery.astrometry_net.AstrometryNet", FakeAstrometry):
        yield FakeAstrometry


def _import(window: MainWindow, qtbot: Any, paths: list[Path]) -> None:
    """Import ``paths`` as a group and select it."""
    dialog = window.import_files(paths)
    assert dialog is not None
    qtbot.waitUntil(lambda: dialog.result_ is not None, timeout=10000)
    window.files.tree.setCurrentItem(window.files.groups()[-1])


def _wcs_form(window: MainWindow, find: int = PIXELS) -> WcsForm:
    window.tools["WCS"].trigger()
    (form,) = window.ui.mdi.findChildren(WcsForm)
    form.form.convert.setCurrentIndex(find)
    return cast(WcsForm, form)


def _astrometry_form(window: MainWindow) -> AstrometryForm:
    window.tools["Astrometry"].trigger()
    (form,) = window.ui.mdi.findChildren(AstrometryForm)
    form.confirm = lambda text: (True, False)
    return cast(AstrometryForm, form)


def _run(form: BaseForm, qtbot: Any) -> None:
    form.ui.runButton.click()
    qtbot.waitUntil(lambda: not form.main.jobs.busy() and not form.busy(), timeout=20000)


def _tables(window: MainWindow) -> list[ResultWindow]:
    return cast(list[ResultWindow], window.ui.mdi.findChildren(ResultWindow))


def _messages(window: MainWindow) -> str:
    return " | ".join(toast.label.text() for toast in window.ui.mdi.findChildren(Toaster))


def _same(found: Any, expected: QTable) -> None:
    assert found.colnames == expected.colnames and found["image"].tolist() == expected["image"].tolist()
    for name in ("x", "y"):
        np.testing.assert_allclose(found[name].value, expected[name].value)
    np.testing.assert_allclose(found["sky"].ra.deg, expected["sky"].ra.deg)
    np.testing.assert_allclose(found["sky"].dec.deg, expected["sky"].dec.deg)


# ----- the WCS form --------------------------------------------------------------------------------


def test_pixels_to_sky(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    _import(window, qtbot, files)
    form = _wcs_form(window)
    _run(form, qtbot)
    assert "WCS: give the positions" in _messages(window) and not _tables(window)
    points = [(10.0, 20.0), (59.5, 49.5)]
    form.positions.picker.add(points)
    _run(form, qtbot)
    (table,) = _tables(window)
    _same(table.model.table, FitsArray.from_paths(files).pixels_to_skys(points))
    assert table.model.table["sky"][1].ra.deg == pytest.approx(85.25)  # the reference pixel, counted from 0
    assert not table.marks_action.isChecked() and not window.viewers()  # the positions are the user's own


@pytest.mark.parametrize("text", ["05:41:00 -02:27:00\n\n05:41:01 -02:27:10", "85.25, -2.45\n85.254 -2.4527",
                                  "05 41 00 -02 27 00", "5h41m00s, -2d27m00s"])
def test_sky_to_pixels(window: MainWindow, qtbot: Any, files: list[Path], text: str) -> None:
    _import(window, qtbot, files)
    form = _wcs_form(window, SKYS)
    form.form.skys.setPlainText(text)
    _run(form, qtbot)
    (table,) = _tables(window)
    skys = [line for line in text.splitlines() if line]
    _same(table.model.table, FitsArray.from_paths(files).skys_to_pixels(skys))
    assert table.model.table["x"][0].value == pytest.approx(59.5, abs=1e-6)
    assert table.marks_action.isChecked() and table.marks is not None and table.marks.names[0] == "1"
    (viewer,) = window.viewers()  # opened to show where the positions are
    assert viewer.paths == files


@pytest.mark.parametrize(("text", "message"), [
    ("", "give the RA and Dec"), ("85.25 -2.45\n85.25", "line 2: '85.25' is not a position"),
    ("85.25 95", "line 1"), ("05:41:00 -02:27:00\n85.25 -2.45", "mix degrees and sexagesimal"),
])
def test_wrong_sky_positions_are_refused(window: MainWindow, qtbot: Any, files: list[Path], text: str,
                                         message: str) -> None:
    with pytest.raises(ValueError, match=message):
        read_skys(text)
    _import(window, qtbot, files)
    form = _wcs_form(window, SKYS)
    form.form.skys.setPlainText(text)
    _run(form, qtbot)
    assert message in _messages(window) and not _tables(window)


def test_simbad_objects_are_named_on_the_images(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    _import(window, qtbot, files)
    sky = Fits.from_path(files[0]).pixels_to_skys([30, 80], [40, 70])["sky"]
    answer = Table({"main_id": ["Star A", "NGC 1"], "ra": sky.ra.deg, "dec": sky.dec.deg})
    form = _wcs_form(window, SIMBAD)
    assert form.form.pages.currentWidget() is form.form.simbadPage
    with mock.patch("astroquery.simbad.Simbad.query_tap", return_value=answer):
        _run(form, qtbot)
    (table,) = _tables(window)
    assert table.marks is not None and table.marks_action.isChecked()
    assert table.model.table.colnames == ["image", "name", "x", "y", "sky"]
    assert [table.marks.names[row] for row in table.marks.on(files[0])] == ["Star A", "NGC 1"]
    table.ui.photometryButton.click()  # the objects can be measured
    qtbot.waitUntil(lambda: not window.jobs.busy(), timeout=10000)
    (photometry,) = window.ui.mdi.findChildren(PhotometryForm)
    qtbot.waitUntil(lambda: len(photometry.positions.points()) == 2, timeout=5000)
    np.testing.assert_allclose(photometry.positions.points(), [(30, 40), (80, 70)], atol=1e-6)


def test_simbad_finds_nothing_or_cannot_be_reached(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    _import(window, qtbot, files)
    form = _wcs_form(window, SIMBAD)
    with mock.patch("astroquery.simbad.Simbad.query_tap", return_value=Table(names=("main_id", "ra", "dec"))):
        _run(form, qtbot)
    assert "WCS: Simbad has no object in" in _messages(window)
    with mock.patch("astroquery.simbad.Simbad.query_tap", side_effect=ConnectionError("no network")):
        _run(form, qtbot)
    assert "WCS failed: Simbad (simbad.cds.unistra.fr) does not answer" in _messages(window) and not _tables(window)


def test_the_simbad_server_is_chosen_and_kept(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    _import(window, qtbot, files)
    form = _wcs_form(window, SIMBAD)
    servers = form.form.server
    assert [servers.itemText(row) for row in range(servers.count())] == simbad_servers()
    assert servers.currentText() == "simbad.cds.unistra.fr"
    with mock.patch("astroquery.simbad.Simbad.query_tap", side_effect=ConnectionError("no network")):
        _run(form, qtbot)
        assert "does not answer" in _messages(window) and "or choose another server: simbad." in _messages(window)
        servers.setCurrentText("simbad.idia.ac.za")
        _run(form, qtbot)
    assert "WCS failed: Simbad (simbad.idia.ac.za) does not answer" in _messages(window)
    assert config.get(SIMBAD_SERVER) == "simbad.idia.ac.za"
    form.close()
    again = WcsForm(window)
    qtbot.addWidget(again)
    assert again.form.server.currentText() == "simbad.idia.ac.za"
    config.set(SIMBAD_SERVER, "simbad.example.org")  # by hand; not one of the list
    again.load_settings()
    assert again.form.server.currentText() == "simbad.idia.ac.za"


def test_an_image_without_a_wcs_is_named(window: MainWindow, qtbot: Any, files: list[Path],
                                         plain: list[Path]) -> None:
    _import(window, qtbot, [files[0], plain[1]])
    form = _wcs_form(window)
    form.positions.picker.add([(1.0, 2.0)])
    _run(form, qtbot)
    assert "plain1.fits has no celestial WCS; plate solve it first" in _messages(window)


def test_leaving_the_pixels_page_ends_the_picking(window: MainWindow, qtbot: Any, files: list[Path]) -> None:
    _import(window, qtbot, files)
    window.display(files, "night")
    form = _wcs_form(window)
    form.positions.pick()
    assert form.positions.picker.viewer is not None
    form.form.convert.setCurrentIndex(SKYS)
    assert form.positions.picker.viewer is None


# ----- the Astrometry form -------------------------------------------------------------------------


def test_defaults_are_the_library_s() -> None:
    defaults = DEFAULT_SETTINGS["edit"]["wcs"]
    arguments = inspect.signature(Fits.solve_field).parameters
    assert defaults["timeout"] == arguments["timeout"].default
    assert defaults["upload_image"] == arguments["force_image_upload"].default


def test_solves_the_files_themselves(window: MainWindow, qtbot: Any, plain: list[Path],
                                     astrometry_net: type[FakeAstrometry]) -> None:
    _import(window, qtbot, plain)
    form = _astrometry_form(window)
    form.form.apiKey.setText(f" {SECRET} ")
    _run(form, qtbot)
    assert astrometry_net.calls == [("sources", SECRET, 120)] * 2
    assert "Astrometry: changed 2 image(s)" in _messages(window)
    for path in plain:
        header = fits.getheader(path)
        assert WCS(header).has_celestial and header["CRVAL1"] == 85.25 and header["OBJECT"] == path.stem
        assert SECRET not in repr(header)


def test_solves_copies_with_every_option(window: MainWindow, qtbot: Any, plain: list[Path], tmp_path: Path,
                                         astrometry_net: type[FakeAstrometry]) -> None:
    _import(window, qtbot, plain)
    form = _astrometry_form(window)
    form.form.apiKey.setText(SECRET)
    form.form.timeout.setValue(30)
    assert "the positions of the brightest stars" in form.form.note.text()
    form.form.uploadImage.setChecked(True)
    assert "Sends the images to nova.astrometry.net" in form.form.note.text()
    form.ui.folder.setText(str(tmp_path / "solved"))
    _run(form, qtbot)
    assert astrometry_net.calls == [("image", SECRET, 30)] * 2
    assert not WCS(fits.getheader(plain[0])).has_celestial
    assert WCS(fits.getheader(tmp_path / "solved" / "plain0.fits")).has_celestial
    assert window.files.name(window.files.groups()[-1]) == "Astrometry · solved"
    assert config.get("edit.wcs.timeout") == 30 and config.get("edit.wcs.upload_image") is True


def test_the_key_is_kept_only_when_asked(window: MainWindow, qtbot: Any, plain: list[Path],
                                         astrometry_net: type[FakeAstrometry]) -> None:
    _import(window, qtbot, plain)
    form = _astrometry_form(window)
    modes = QtWidgets.QLineEdit.EchoMode
    assert form.form.apiKey.echoMode() == modes.Password and not form.form.remember.isChecked()
    form.form.showKey.click()
    assert form.form.apiKey.echoMode() == modes.Normal
    _run(form, qtbot)
    assert "give your astrometry.net API key" in _messages(window) and not astrometry_net.calls
    form.form.apiKey.setText(SECRET)
    _run(form, qtbot)
    assert len(astrometry_net.calls) == 2 and config.get(KEY) == ""  # used, not kept
    form.form.remember.setChecked(True)
    _run(form, qtbot)
    assert config.get(KEY) == config.get("api_key") == SECRET and config.get(REMEMBER) is True
    form.form.remember.setChecked(False)
    _run(form, qtbot)
    assert config.get(KEY) == "" and config.get(REMEMBER) is False


def test_a_key_set_by_the_command_line_is_used_and_kept(window: MainWindow, qtbot: Any, plain: list[Path],
                                                        astrometry_net: type[FakeAstrometry]) -> None:
    config.set("api_key", SECRET)
    _import(window, qtbot, plain)
    form = _astrometry_form(window)
    assert form.form.apiKey.text() == SECRET and form.form.remember.isChecked()
    _run(form, qtbot)
    assert astrometry_net.calls[0][1] == SECRET and config.get("api_key") == SECRET


def test_a_failure_names_the_image_and_keeps_the_solved_ones(window: MainWindow, qtbot: Any, plain: list[Path],
                                                             astrometry_net: type[FakeAstrometry]) -> None:
    astrometry_net.answers = [_wcs(), RuntimeError("Unable to log in to astrometry.net")]
    _import(window, qtbot, plain)
    form = _astrometry_form(window)
    form.form.apiKey.setText(SECRET)
    _run(form, qtbot)
    message = _messages(window)
    assert "Astrometry failed" in message and "plain1.fits: astrometry.net failed: Unable to log in" in message
    assert SECRET not in message
    assert WCS(fits.getheader(plain[0])).has_celestial and not WCS(fits.getheader(plain[1])).has_celestial
