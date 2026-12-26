"""Every tool of the window, by group: the one list behind the tool panel, the menu bar and Ctrl+K."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from myrafgui.forms.align import AlignForm
from myrafgui.forms.analyze import StorageForm
from myrafgui.forms.arithmetic import ArithmeticForm
from myrafgui.forms.astrometry import AstrometryForm
from myrafgui.forms.calibration import CCDProcForm, CombineForm, CosmicCleanForm
from myrafgui.forms.converting import ConvertForm
from myrafgui.forms.detection import DetectionForm
from myrafgui.forms.geometry import BinForm, CropForm, RotateForm, ShiftForm
from myrafgui.forms.header import HeaderCalculatorForm, HeaderForm, HselectForm
from myrafgui.forms.importing import ImportForm
from myrafgui.forms.log import LogWindow
from myrafgui.forms.observatories import ObservatoriesWindow
from myrafgui.forms.photometry import PhotometryForm
from myrafgui.forms.settings import SettingsWindow
from myrafgui.forms.statistics import StatisticsForm
from myrafgui.forms.wcs import WcsForm

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow


@dataclass(frozen=True)
class Tool:
    """One tool: its name, what it does (the tooltip, also searched by Ctrl+K), and how its form is opened."""

    name: str
    about: str
    open: Callable[[MainWindow], object]
    shortcut: str = ""


GROUPS: dict[str, tuple[Tool, ...]] = {
    "Calibrate": (
        Tool("CCDProc", "Zero, dark and flat correction",
             lambda window: window.open_once(CCDProcForm, "CCDProc", 500, 330)),
        Tool("Combine", "Combine images; zero, dark and flat combine",
             lambda window: window.open_once(CombineForm, "Combine", 460, 460)),
        Tool("Cosmic clean", "Remove cosmic rays",
             lambda window: window.open_once(CosmicCleanForm, "Cosmic clean", 640, 440)),
    ),
    "Geometry": (
        Tool("Align", "Align images on their stars or WCS",
             lambda window: window.open_once(AlignForm, "Align", 500, 330)),
        Tool("Shift", "Shift images", lambda window: window.open_once(ShiftForm, "Shift", 440, 320)),
        Tool("Rotate", "Rotate images", lambda window: window.open_once(RotateForm, "Rotate", 440, 290)),
        Tool("Crop", "Cut a part of the images (trim)",
             lambda window: window.open_once(CropForm, "Crop", 420, 320)),
        Tool("Bin", "Average or sum blocks of pixels", lambda window: window.open_once(BinForm, "Bin", 420, 240)),
    ),
    "Measure": (
        Tool("Statistics", "Image statistics (imstat) and pixel values",
             lambda window: window.open_once(StatisticsForm, "Statistics", 580, 480)),
        Tool("Detection", "Background and star finding (extract, daofind)",
             lambda window: window.open_once(DetectionForm, "Detection", 440, 470)),
        Tool("Photometry", "Aperture photometry (phot), with star tracking",
             lambda window: window.open_once(PhotometryForm, "Photometry", 500, 560)),
        Tool("WCS", "Convert between pixels and sky coordinates; objects in the images (Simbad)",
             lambda window: window.open_once(WcsForm, "WCS", 500, 460)),
        Tool("Astrometry", "Plate solving with astrometry.net",
             lambda window: window.open_once(AstrometryForm, "Astrometry", 500, 330)),
    ),
    "Header": (
        Tool("Header", "Show headers and MYRaf's history",
             lambda window: window.open_once(HeaderForm, "Header", 420, 240)),
        Tool("Hedit", "Edit header keywords", lambda window: window.open_hedit(), "Ctrl+E"),
        Tool("Hselect", "List chosen header keywords",
             lambda window: window.open_once(HselectForm, "Hselect", 420, 560)),
        Tool("Header calculator", "Time shift, JD, HJD, BJD and airmass (hcalc)",
             lambda window: window.open_once(HeaderCalculatorForm, "Header calculator", 520, 480)),
    ),
    "Tools": (
        Tool("Arithmetic", "Add, subtract, multiply or divide images (imarith)",
             lambda window: window.open_once(ArithmeticForm, "Arithmetic", 500, 340)),
        Tool("Import pictures, video or cube", "Make FITS files from pictures, a video or a FITS cube",
             lambda window: window.open_once(ImportForm, "Import", 520, 340)),
        Tool("Convert", "Write images as one FITS file, a cube, a video, a GIF or ADV",
             lambda window: window.open_once(ConvertForm, "Convert", 520, 320)),
        Tool("Analyze storage", "Restore or delete leftover temporary files",
             lambda window: window.open_once(StorageForm, "Analyze storage", 760, 400).refresh()),
        Tool("Observatories", "Your observatories",
             lambda window: window.open_once(ObservatoriesWindow, "Observatories", 640, 420)),
        Tool("Settings", "Theme, workers, memory, API key",
             lambda window: window.open_once(SettingsWindow, "Settings", 560, 700), "Ctrl+,"),
        Tool("Log", "MYRaf's log", lambda window: window.open_once(LogWindow, "Log", 860, 480)),
    ),
}
