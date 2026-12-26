"""The window, off screen: what is done there gives what the library gives."""

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from astropy import units
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.time import Time

from myraflib import Fits, FitsArray

pytestmark = pytest.mark.usefixtures("defaults")

STARS = [(20.7, 30.6), (70.4, 12.8), (45.9, 44.3), (85.2, 38.1), (12.6, 9.4), (58.3, 25.7), (33.1, 16.2)]


@pytest.fixture(scope="session")
def application():
    """Qt ends the program when it cannot start, so another one tries it first."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    code = "from PyQt5 import QtWidgets; QtWidgets.QApplication([])"
    if subprocess.run([sys.executable, "-c", code], capture_output=True).returncode != 0:
        pytest.skip("Qt cannot start here")
    from PyQt5 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def gui(application, tmp_path, monkeypatch):
    """The module of the window, with a home folder of its own."""
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    from myraflib import myraf_gui
    assert home in myraf_gui.database_dir().parents
    return myraf_gui


@pytest.fixture
def window(gui, application, tmp_path, monkeypatch):
    """The main window. What it would ask or tell the user is in `answers` and `told`."""
    window = gui.MainWindow()
    window.told = []
    window.answers = {"get_directory": str(tmp_path / "out"), "save_file": str(tmp_path / "out/table.csv")}
    (tmp_path / "out").mkdir()
    for name in ("error", "toast", "warning"):
        monkeypatch.setattr(window.gui_functions, name, lambda message, *_, **__: window.told.append(str(message)))
    for name in ("get_directory", "save_file", "get_item", "get_file", "get_text"):
        monkeypatch.setattr(window.gui_functions, name, lambda *_, _name=name, **__: window.answers[_name])
    monkeypatch.setattr(window.gui_functions, "ask", lambda *_: True)
    yield window
    window.close()
    window.deleteLater()
    application.processEvents()


@pytest.fixture
def images(make):
    """Three images of the same stars, each 2 and 1 pixels further, on a sky of 200 counts."""
    y, x = np.mgrid[:50, :100]
    result = []
    for i in range(3):
        data = np.random.default_rng(i).normal(200, 2, (50, 100))
        for k, (a, b) in enumerate(STARS, start=3):
            data += 500 * k * np.exp(-((x - a - 2 * i) ** 2 + (y - b - i) ** 2) / 2 / 1.5 ** 2)
        result.append(make(data, f"in/image{i}.fits", EXPTIME=10 + 10 * (i // 2), FILTER="V", OBJECT="M31",
                           DATE_OBS="2024-05-01T20:00:00", SITE="mine"))
    return FitsArray(result)


def listed(window):
    """The groups of images in the window, and the names in them."""
    tree = window.treeWidget
    groups = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    return {group.text(0): [group.child(i).text(0) for i in range(group.childCount())] for group in groups}


def select_group(window, number=0):
    window.treeWidget.topLevelItem(number).setSelected(True)


@pytest.fixture
def site(gui, monkeypatch):
    """An observatory of the user, and the place of M31 without asking for it."""
    gui.ObservatoriesForm.observatory_file().write_text(json.dumps({"mine": {"lat": 39.8, "lon": 30.5, "height": 1000}}))
    monkeypatch.setattr(gui.SkyCoord, "from_name", lambda _: SkyCoord(10.6847, 41.269, unit="deg"))


def test_header_calculator(gui, window, images, site):
    form = gui.HCalcForm(window, images)
    form.groupBoxTime.setChecked(False)
    form.groupBoxJDAirmass.setChecked(True)
    form.comboBoxTimeInHeader.setCurrentText("DATE-OBS")
    form.comboBoxObjectInHeader.setCurrentText("OBJECT")
    form.comboBoxObservatoryInHeader.setCurrentText("SITE")
    form.go()
    assert window.told == []

    time = Time("2024-05-01T20:00:00")
    place, sky = EarthLocation(lat=39.8, lon=30.5, height=1000), SkyCoord(10.6847, 41.269, unit="deg")
    sun, barycentre = (time.light_travel_time(sky, kind, location=place) for kind in ("heliocentric", "barycentric"))
    assert abs(sun - barycentre) > 0.5 * units.s
    header = images[1].pure_header()
    second = 1 / 86400
    assert header["MY_HJD"] == pytest.approx((time + sun).utc.jd, abs=1e-3 * second)
    assert header["MY_BJD"] == pytest.approx((time.tdb + barycentre).jd, abs=1e-3 * second)
    # TDB is 37 + 32.184 seconds ahead of UTC
    assert (header["MY_BJD"] - time.jd) / second == pytest.approx(barycentre.to_value("s") + 69.184, abs=0.01)
    assert "UTC" in header.comments["MY_HJD"] and "TDB" in header.comments["MY_BJD"]
    assert "MY_ARMSS" in header


def test_time_of_the_middle(gui, window, images):
    form = gui.HCalcForm(window, images)
    form.groupBoxTime.setChecked(True)
    form.groupBoxJDAirmass.setChecked(False)
    form.comboBoxTimeInHeader.setCurrentText("DATE-OBS")
    form.comboBoxTimeType.setCurrentText("Minute")
    form.doubleSpinBoxTimeAmount.setValue(90)
    form.go()
    assert images[0].pure_header()["MY-DATE"].startswith("2024-05-01 21:30:00")


def test_header_calculator_without_the_keywords(gui, window, images):
    form = gui.HCalcForm(window, images)
    form.groupBoxTime.setChecked(True)
    form.comboBoxTimeInHeader.setCurrentText("FILTER")
    form.go()
    assert "3 files" in window.told[0]


@pytest.fixture
def photometry(gui, window, images):
    form = gui.PhotometryForm(window, images)
    window.gui_functions.add_to_list(form.listWidgetApertureRadii, ["4.0"])
    form.comboBoxPhotometryMethods.setCurrentIndex(1)
    form.go_and_read = lambda: (form.go(), pd.read_csv(window.answers["save_file"]))[1]
    return form


@pytest.mark.parametrize("name", ["source_extraction", "daofind"])
def test_photometry_is_that_of_the_library(photometry, images, name):
    getattr(photometry, name)()
    sources = images[0].extract(5, 5) if name == "source_extraction" else images[0].daofind(3, 3, 5)
    expected = images.photometry_sep(sources["xcentroid"], sources["ycentroid"], 4.0)
    table = photometry.go_and_read()
    assert len(sources) >= len(STARS)
    np.testing.assert_allclose(table["xcentroid"], expected["xcentroid"], atol=1e-3)
    np.testing.assert_allclose(table["flux"], expected["flux"], rtol=1e-3)


def test_selected_star_is_marked(photometry):
    photometry.source_extraction()
    photometry.tableWidgetCoordinates.selectRow(2)
    photometry.draw_aperture()
    colours = [each.color for each in photometry.canvas.canvas.objects[1:]]
    assert colours == ["blue" if i == 2 else "red" for i in range(len(colours))]


def test_shift_goes_to_the_nearest_pixel(gui, window, images):
    """The first image is the reference: 20.9 to 18.0 is 3 pixels, not 2."""
    form = gui.ShiftForm(window, images)
    window.gui_functions.clear_table(form.tableWidgetAmount)
    window.gui_functions.add_to_table(form.tableWidgetAmount, [["a", 18.0, 10.0], ["b", 20.9, 9.2], ["c", 16.4, 12.4]])
    form.tableWidgetAmount.selectRow(0)
    form.tableWidgetAmount.setCurrentCell(0, 0)
    form.go()
    out = Path(window.answers["get_directory"])
    for name, image, shift in zip(("image0", "image1", "image2"), images, [(0, 0), (3, -1), (-2, 2)]):
        np.testing.assert_allclose(Fits.from_path(str(out / f"{name}.fits")).data(), image.shift(*shift).data())


def test_daofind_uses_the_threshold(photometry, images):
    photometry.doubleSpinBoxDAOindThreshold.setValue(90)
    photometry.daofind()
    number = photometry.tableWidgetCoordinates.rowCount()
    assert number == len(images[0].daofind(3, 3, 90)) < len(images[0].daofind(3, 3, 3))


def test_photometry_uses_zmag(gui, window, photometry):
    window.gui_functions.add_to_table(photometry.tableWidgetCoordinates, [["20.7", "30.6"]])
    before = photometry.go_and_read()["mag"]
    settings = gui.SettingsForm(window)
    settings.doubleSpinBoxZMag.setValue(20.5)
    np.testing.assert_allclose(photometry.go_and_read()["mag"], before - 4.5)


@pytest.mark.parametrize("sigma", [5, 5000])
def test_align_uses_the_detection_sigma(gui, window, images, sigma):
    """No star is that bright, so there is nothing to align with."""
    form = gui.AlignForm(window, images)
    form.spinBoxMinArea.setValue(5)
    form.doubleSpinDetectionSigma.setValue(sigma)
    form.go()
    if sigma == 5:
        assert listed(window) == {"Aligned": ["image0.fits", "image1.fits", "image2.fits"]}
        assert window.told == []
    else:
        assert listed(window) == {}
        assert "3 files" in window.told[0]


@pytest.mark.parametrize("key, groups", [
    ("EXPTIME", {"Night_10": 2, "Night_20": 1}), ("FILTER", {"Night_V": 3}), ("NAXIS1", {"Night_100": 3})
])
def test_split(window, images, key, groups):
    window.gui_functions.add_to_files(images.files(), window.treeWidget, "Night")
    select_group(window)
    window.answers["get_item"] = key, True
    window.split()
    found = {name: len(files) for name, files in listed(window).items() if name != "Night"}
    assert found == groups
