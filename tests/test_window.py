"""The window, off screen: what is done there gives what the library gives."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import pytest
from astropy import units
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.io.fits import Header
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

    start = Time("2024-05-01T20:00:00")
    place, sky = EarthLocation(lat=39.8, lon=30.5, height=1000), SkyCoord(10.6847, 41.269, unit="deg")
    sun, barycentre = (start.light_travel_time(sky, kind, location=place) for kind in ("heliocentric", "barycentric"))
    assert abs(sun - barycentre) > 0.5 * units.s
    header = images[1].pure_header()
    second = 1 / 86400
    assert header["MY_HJD"] == pytest.approx((start + sun).utc.jd, abs=1e-3 * second)
    assert header["MY_BJD"] == pytest.approx((start.tdb + barycentre).jd, abs=1e-3 * second)
    # TDB is 37 + 32.184 seconds ahead of UTC
    assert (header["MY_BJD"] - start.jd) / second == pytest.approx(barycentre.to_value("s") + 69.184, abs=0.01)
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


@pytest.fixture
def slow(window):
    """Work in jobs that take a while, and what the window did meanwhile."""
    from PyQt5 import QtCore, QtWidgets
    from myrafgui.worker import work

    class Slow:
        ticks = 0
        threads = set()

        def __call__(self, jobs, duration=0.3, abort_after=None, **options):
            def tick():
                self.ticks += 1
                if self.ticks == abort_after:
                    dialog = QtWidgets.QApplication.activeModalWidget()
                    dialog.findChild(QtWidgets.QPushButton).click()

            def job(number):
                self.threads.add(threading.get_ident())
                time.sleep(duration)
                if number == 1:
                    raise ValueError("one is wrong")
                return number

            timer = QtCore.QTimer(interval=20, timeout=tick)
            timer.start()
            start = time.monotonic()
            done = work(window, "Working ...", job, [(number,) for number in range(jobs)], **options)
            self.seconds = time.monotonic() - start
            timer.stop()
            return done

    return Slow()


def test_the_window_reacts_while_it_works(slow):
    done = slow(3)
    assert done.results == [0, 2] and not done.aborted
    assert [(number, str(error)) for number, error in done.errors] == [(1, "one is wrong")]
    assert slow.threads and threading.get_ident() not in slow.threads
    assert slow.ticks > 15


def test_abort_ends_the_work_after_the_job(slow):
    done = slow(20, abort_after=3)
    assert done.aborted
    # What was begun is finished, and nothing else is begun
    assert 0 in done.results and len(done.results + done.errors) < 10
    assert slow.seconds > 0.25


def test_abort_does_not_wait_when_nothing_is_written(slow, application):
    done = slow(1, duration=2, abort_after=3, can_leave=True)
    assert done.aborted and done.results == []
    assert slow.seconds < 1.5
    # The thread is kept until it has ended
    from myrafgui import worker
    assert len(worker._abandoned) == 1
    end = time.monotonic() + 20
    while worker._abandoned and time.monotonic() < end:
        time.sleep(0.05)
        application.processEvents()
    assert not worker._abandoned


def out(window, name):
    return Fits.from_path(str(Path(window.answers["get_directory"]) / name))


NAMES = ["image0.fits", "image1.fits", "image2.fits"]


@pytest.fixture
def forms(gui, window, images):
    """Each window that makes images: its group, how to fill it in, and what the library does."""

    def arithmetic():
        form = gui.ArithmeticForm(window, images)
        form.doubleSpinBoxValue.setValue(3)
        form.comboOperation.setCurrentIndex(form.comboOperation.findText("* Multiply"))
        return form, "Operated", lambda image: image.mul(3)

    def correction():
        master = images[0].file
        form = gui.CCDProcForm(window, images)
        form.labelZeroFile.setText(str(master))
        return form, "Calibrated", lambda image: image.zero_correction(Fits.from_path(str(master)))

    def cosmic():
        return gui.CosmicCleanerForm(window, images), "Cleaned", lambda image: image.cosmic_clean(cleantype="median")

    def crop():
        form = gui.CropForm(window, images)
        for name, value in (("X", 10), ("Y", 5), ("W", 40), ("H", 30)):
            getattr(form, f"spinBox{name}Amount").setValue(value)
        return form, "Cropped", lambda image: image.crop(10, 5, 40, 30)

    def binned():
        form = gui.BinForm(window, images)
        form.spinBoxXAmount.setValue(2)
        form.spinBoxYAmount.setValue(5)
        return form, "Binned", lambda image: image.bin([2, 5])

    def rotate():
        form = gui.RotateForm(window, images)
        window.gui_functions.clear_table(form.tableWidgetAmount)
        window.gui_functions.add_to_table(form.tableWidgetAmount, [[name, 30] for name in NAMES])
        return form, "Rotated", lambda image: image.rotate(-np.pi / 6)

    def align():
        form = gui.AlignForm(window, images)
        form.spinBoxMinArea.setValue(5)
        return form, "Aligned", lambda image: image.align(images[0])

    return {each.__name__: each for each in (arithmetic, correction, cosmic, crop, binned, rotate, align)}


@pytest.mark.parametrize("name", ["arithmetic", "correction", "cosmic", "crop", "binned", "rotate", "align"])
def test_images_made_in_the_window(forms, window, images, name):
    form, group, function = forms[name]()
    form.go()
    assert window.told == []
    assert listed(window) == {group: NAMES}
    for image in images:
        np.testing.assert_allclose(out(window, image.file.name).data(), function(image).data(), rtol=1e-5)
    # The list shows the statistics of the new image, not those of the old one
    row = window.treeWidget.topLevelItem(0).child(2)
    shown = {row.child(i).text(0): row.child(i).text(1) for i in range(row.childCount())}
    assert shown["Mean"] == f"{out(window, NAMES[2]).data().mean():.2f}"


def test_an_image_that_fails_is_told(gui, window, images):
    form = gui.CropForm(window, images)
    form.spinBoxXAmount.setValue(5000)
    form.go()
    assert listed(window) == {}
    assert "3 files" in window.told[0]


def test_save_as(window, images):
    window.gui_functions.add_to_files(images.files(), window.treeWidget, "Night")
    assert listed(window) == {"Night": NAMES}
    select_group(window)
    window.save_as()
    assert listed(window) == {"Night": NAMES, "Copy": NAMES}
    np.testing.assert_array_equal(out(window, NAMES[1]).data(), images[1].data())


def test_a_file_that_cannot_be_opened_does_not_keep_the_others_out(window, images, tmp_path):
    (tmp_path / "text.fits").write_text("no image")
    window.gui_functions.add_to_files([str(tmp_path / "text.fits"), *images.files()], window.treeWidget, "Night")
    assert listed(window) == {"Night": NAMES}
    assert "1 files" in window.told[0]


def test_save_as_in_the_same_folder_keeps_the_images(window, images):
    before = [image.data() for image in images]
    window.gui_functions.add_to_files(images.files(), window.treeWidget, "Night")
    select_group(window)
    window.answers["get_directory"] = str(images[0].file.parent)
    window.save_as()
    for image, data in zip(images, before):
        np.testing.assert_array_equal(Fits.from_path(str(image.file)).data(), data)


def test_files_are_replaced_only_when_the_user_says_so(gui, window, images, monkeypatch):
    form = gui.BinForm(window, images)
    form.spinBoxXAmount.setValue(5)
    form.spinBoxYAmount.setValue(5)
    old = Path(window.answers["get_directory"]) / NAMES[1]
    old.write_text("mine")
    asked = []
    monkeypatch.setattr(window.gui_functions, "ask", lambda *question: asked.append(question[1]))
    form.go()
    assert old.read_text() == "mine" and listed(window) == {}
    assert "1 of these files" in asked[0]
    monkeypatch.setattr(window.gui_functions, "ask", lambda *_: True)
    form.go()
    assert out(window, NAMES[1]).data().shape == (10, 20)


def test_combine(gui, window, images):
    window.answers["save_file"] = str(Path(window.answers["get_directory"]) / "master.fits")
    form = gui.CombineForm(window, images, "zerocombine")
    form.go()
    assert listed(window) == {"master": ["master.fits"]}
    np.testing.assert_allclose(out(window, "master.fits").data(), images.zero_combine(clipping="minmax").data())


def test_header_editor(gui, window, images):
    form = gui.HeditForm(window, images)
    form.lineEditKey.setText("NIGHT")
    form.lineEditValue.setText("12")
    form.lineEditComment.setText("mine")
    form.save_update()
    assert [header["NIGHT"] for header in images.pure_header()] == [12] * 3
    form.delete_header()
    assert all("NIGHT" not in header for header in images.pure_header())
    assert window.told == []


def test_header_editor_leaves_text_as_text(gui, window, images):
    images.hedit("NIGHT", "0012")
    form = gui.HeditForm(window, images)
    form.lineEditKey.setText("NIGHT")
    form.lineEditValue.setText("0013")
    form.save_update()
    assert images[0].pure_header()["NIGHT"] == "0013"


def test_header_editor_needs_a_key(gui, window, images):
    form = gui.HeditForm(window, images)
    form.lineEditKey.setText(" ")
    form.save_update()
    assert window.told == ["No key was given"]


@pytest.fixture
def solver(gui, window, images, monkeypatch):
    """The window for solving, with an answer in place of astrometry.net."""
    settings = window.settings.settings
    settings["edit"]["wcs"]["astrometry_apikey"] = "key"
    window.settings.settings = settings
    answer = Header({"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 10.0, "CRVAL2": 41.0, "CRPIX1": 50.0,
                     "CRPIX2": 25.0, "CD1_1": -2.8e-4, "CD1_2": 0.0, "CD2_1": 0.0, "CD2_2": 2.8e-4})
    threads = []

    class Nova:
        def solve_from_image(self, *_, **__):
            threads.append(threading.get_ident())
            if window.answers.get("unsolvable"):
                raise RuntimeError("Unable to log in")
            return answer

    monkeypatch.setattr("myraflib.fits.AstrometryNet", Nova)
    form = gui.WCSForm(window, images)
    form.threads = threads
    return form


def test_solving(solver, window, images):
    solver.go()
    assert solver.threads and threading.get_ident() not in solver.threads
    assert listed(window) == {"Solved": NAMES}
    places = [out(window, name).pixels_to_skys(20 + 2 * i, 30 + i).sky.iloc[0] for i, name in enumerate(NAMES)]
    assert max(each.separation(places[0]).arcsec for each in places) < 0.2


def test_solving_tells_the_reason(solver, window):
    window.answers["unsolvable"] = True
    solver.go()
    assert listed(window) == {}
    assert "Unable to log in" in window.told[0]


def test_video(window, tmp_path):
    path = str(tmp_path / "video.avi")
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 4, (64, 48))
    for value in (0, 50):
        writer.write(np.full((48, 64, 3), value, "uint8"))
    writer.release()
    window.answers["get_file"] = path
    window.import_video()
    assert [len(files) for files in listed(window).values()] == [2]
    (tmp_path / "text.avi").write_text("no video")
    window.answers["get_file"] = str(tmp_path / "text.avi")
    window.import_video()
    assert "video" in window.told[0]


@pytest.mark.parametrize("name, form", [
    ("display", "DisplayForm"), ("arithmetic", "ArithmeticForm"), ("combine", "CombineForm"), ("align", "AlignForm"),
    ("binning", "BinForm"), ("crop", "CropForm"), ("rotate", "RotateForm"), ("shift", "ShiftForm"),
    ("header_show", "HeaderForm"), ("hselect", "HSelectForm"), ("statics", "StatisticsForm"),
    ("cosmic_clean", "CosmicCleanerForm"), ("hedit", "HeditForm"), ("ccdproc", "CCDProcForm"), ("hcalc", "HCalcForm"),
    ("photometry", "PhotometryForm"), ("wcs", "WCSForm")
])
def test_each_window_opens(window, images, name, form):
    window.gui_functions.add_to_files(images.files(), window.treeWidget, "Night")
    select_group(window)
    getattr(window, name)()
    opened = [type(each.widget()).__name__ for each in window.playGround.subWindowList()]
    assert opened == [form]
    assert window.told == []
