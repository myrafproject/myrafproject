"""The calibration forms: CCDProc, Combine and Cosmic clean.

- CCDProc (``ccdproc``) corrects the files with a master zero, dark and flat,
  each chosen as in the other forms that take a second image.
- Combine (``combine`` and its zero, dark and flat kinds) makes one file from
  many. Each kind has its own options in the settings, IRAF's to begin with.
- Cosmic clean (``cosmic_clean``) removes cosmic rays with L.A.Cosmic.

The options are kept under v3's setting keys, with v3's numbers for the
entries of its lists.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from PySide6 import QtWidgets

from myrafgui import style
from myrafgui.choosing import ImageBox
from myrafgui.forms.base import BaseForm, Operation, read_number
from myrafgui.ui.ui_ccdproc import Ui_CCDProc
from myrafgui.ui.ui_combine import Ui_Combine
from myrafgui.ui.ui_cosmic_clean import Ui_CosmicClean
from myrafgui.widgets import align_labels
from myraflib._calibration import MINREPLACE, PRESETS, SCALINGS, read_kernel
from myraflib.config import config
from myraflib.fits import Fits

KINDS = ("plain", "zero", "dark", "flat")  # PRESETS, as the form lists them
SETTINGS = {"plain": "combine", "zero": "zerocombine", "dark": "darkcombine", "flat": "flatcombine"}  # and IRAF's tasks
METHODS = ("average", "average", "median", "sum")  # by v3's number: it listed average and mean, which are the same
CLIPPINGS = ("none", "sigclip", "minmax", "avsigclip")  # by v3's number; the last one is new in v4


class CCDProcForm(BaseForm):
    """Correct the files with a master zero, dark and flat."""

    title = "CCDProc"
    makes_images = True
    has_defaults = True

    def build(self) -> None:
        self.form = Ui_CCDProc()
        self.form.setupUi(self.ui.body)
        self.zero, self.dark, self.flat = (ImageBox(self, "none") for _ in range(3))
        self.form.zeroLayout.addWidget(self.zero)
        self.form.darkLayout.addWidget(self.dark)
        self.form.flatLayout.addWidget(self.flat)
        self.dark.changed.connect(self._update_fields)
        self._update_fields()

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        return {"operations.ccdproc.exposure": self.form.exposure, "operations.ccdproc.force": self.form.force}

    def _update_fields(self) -> None:
        self.form.exposure.setEnabled(bool(self.dark.ui.image.currentText().strip()))

    def operation(self) -> Operation:
        zero, dark, flat = self.zero.path(), self.dark.path(), self.flat.path()
        if zero is None and dark is None and flat is None:
            raise ValueError("choose a zero, a dark or a flat")
        typed = self.form.exposure.currentText().strip()
        if dark is not None and not typed:
            raise ValueError("say what the dark is scaled by: auto, None or a keyword")
        exposure = {"none": None, "auto": "auto"}.get(typed.lower(), typed)
        force = self.form.force.isChecked()

        def correct(images: Any, save_to: Path | None) -> Any:
            masters = [None if path is None else Fits.from_path(path) for path in (zero, dark, flat)]
            return images.ccdproc(*masters, exposure=exposure, force=force, save_to=save_to)

        return correct


class CombineForm(BaseForm):
    """Combine the files into one."""

    title = "Combine"
    makes_images = True
    one_file = True
    has_defaults = True

    def build(self) -> None:
        self.form = Ui_Combine()
        self.form.setupUi(self.ui.body)
        style.set_role(self.form.note, "dim")
        self.form.kind.currentIndexChanged.connect(lambda row: self.load_settings())
        for box in (self.form.method, self.form.reject, self.form.scale):
            box.currentIndexChanged.connect(self._update_fields)
        for spin in (self.form.nlow, self.form.nhigh, self.form.nkeep):
            spin.valueChanged.connect(self._update_fields)
        for line in (self.form.lsigma, self.form.hsigma, self.form.exposure, self.form.blank, self.form.minreplace):
            line.textChanged.connect(self._update_fields)

    @property
    def kind(self) -> str:
        """The kind chosen: ``plain``, ``zero``, ``dark`` or ``flat``."""
        return KINDS[self.form.kind.currentIndex()]

    # ----- settings -----------------------------------------------------------

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        """Return the fields of the kind chosen whose setting is what they hold; the lists have v3's numbers."""
        names = ("nlow", "nhigh", "nkeep", "lsigma", "hsigma", "blank")
        return {f"operations.combine.{SETTINGS[self.kind]}.{name}": getattr(self.form, name)
                for name in (*names, "minreplace") if name in names or self.kind == "flat"}

    def load_settings(self, read: Callable[[str], Any] | None = None) -> None:
        """Fill the fields with the options of the kind chosen."""
        read = read or config.get
        super().load_settings(read)
        prefix, preset = f"operations.combine.{SETTINGS[self.kind]}", PRESETS[self.kind]
        for box, name, names, own in ((self.form.method, "method", METHODS, preset["method"]),
                                      (self.form.reject, "clipping", CLIPPINGS, preset["reject"])):
            number = read(f"{prefix}.{name}")
            box.setCurrentText(names[number] if 0 <= number < len(names) else own)
        weight = read(f"{prefix}.weight").strip()
        scaling = "none" if weight.lower() in ("", "none", "custom") else weight if weight in SCALINGS else "exposure"
        self.form.scale.setCurrentText(scaling)
        self.form.exposure.setText(weight if scaling == "exposure" and weight != "exposure" else preset["exposure"])
        self._update_fields()

    def values(self) -> dict[str, Any]:
        """Return the options of the kind chosen."""
        prefix, scaling = f"operations.combine.{SETTINGS[self.kind]}", self.form.scale.currentText()
        weight = {"none": "None", "exposure": self.form.exposure.text().strip()}.get(scaling, scaling)
        return {**super().values(), f"{prefix}.method": METHODS.index(self.form.method.currentText()),
                f"{prefix}.clipping": CLIPPINGS.index(self.form.reject.currentText()), f"{prefix}.weight": weight}

    # ----- fields -------------------------------------------------------------

    def _update_fields(self) -> None:
        """Enable the fields in use, and say which options are not IRAF's."""
        reject, scaling = self.form.reject.currentText(), self.form.scale.currentText()
        for widget in (self.form.nlow, self.form.nhigh):
            widget.setEnabled(reject == "minmax")
        for widget in (self.form.lsigma, self.form.hsigma):
            widget.setEnabled(reject in ("avsigclip", "sigclip"))
        self.form.nkeep.setEnabled(reject == "avsigclip")
        self.form.exposure.setEnabled(scaling == "exposure")
        self.form.minreplace.setEnabled(self.kind == "flat")
        task = SETTINGS[self.kind]
        try:
            changed = self._changed()
        except ValueError:
            changed = []  # half typed; Run says what is wrong
        self.form.note.setText(f"not as IRAF's {task}: {', '.join(changed)}" if changed else f"as IRAF's {task}")

    def options(self) -> dict[str, Any]:
        """Return the options in use, as ``combine`` takes them; raise ``ValueError`` to refuse."""
        reject, scaling = self.form.reject.currentText(), self.form.scale.currentText()
        options: dict[str, Any] = {"method": self.form.method.currentText(), "reject": reject, "scale": scaling,
                                   "blank": read_number(self.form.blank.text().strip(), "blank")}
        if reject == "minmax":
            options |= {"nlow": self.form.nlow.value(), "nhigh": self.form.nhigh.value()}
        if reject in ("avsigclip", "sigclip"):
            options |= {"lsigma": read_number(self.form.lsigma.text().strip(), "sigma below"),
                        "hsigma": read_number(self.form.hsigma.text().strip(), "sigma above")}
        if reject == "avsigclip":
            options["nkeep"] = self.form.nkeep.value()
        if scaling == "exposure":
            options["exposure"] = self.form.exposure.text().strip()
            if not options["exposure"]:
                raise ValueError("give the keyword of the exposure time")
        if self.kind == "flat":
            options["minreplace"] = read_number(self.form.minreplace.text().strip(), "lowest value")
        return options

    def _changed(self) -> list[str]:
        """Return the options in use that are not IRAF's for the kind chosen."""
        own = {**PRESETS[self.kind], "minreplace": MINREPLACE}
        return [name for name, value in self.options().items() if value != own[name]]

    # ----- running ------------------------------------------------------------

    def folder(self) -> Path | None:
        """Return the file to write: a name alone goes next to the images, and gets ``.fits`` if it has no ending."""
        path, chosen = super().folder(), self.main.files.targets()
        if path is None:
            return None
        if not path.suffix:
            path = path.with_name(f"{path.name}.fits")
        return path if path.is_absolute() or chosen is None else chosen[1][0].parent / path

    def operation(self) -> Operation:
        options, kind, chosen, file = self.options(), self.kind, self.main.files.targets(), self.folder()
        if file is None:
            raise ValueError("give the file to write in \"Save as\"")
        if file.is_dir():
            raise ValueError(f"{file} is a folder: give a file name")
        if chosen is not None and file.resolve() in [path.resolve() for path in chosen[1]]:
            raise ValueError(f"{file.name} is one of the files combined: give another name")
        name, replace = "combine" if kind == "plain" else f"{kind}_combine", file.exists()
        return lambda images, save_to: getattr(images, name)(save_to, overwrite=replace, **options)

    def done(self, result: Any) -> None:
        """Put the combined image in the tree, or show it again where it is already."""
        assert self.save_to is not None
        self.main.show_message(f"Combine: wrote {self.save_to.name}")
        files = self.main.files
        if any(path == self.save_to for group in files.groups() for path in files.paths(group)):
            self.main.refresh_files([self.save_to])
        else:
            self.main.add_files([self.save_to], f"Combine · {self.save_to.name}")


class CosmicCleanForm(BaseForm):
    """Remove cosmic rays with L.A.Cosmic."""

    title = "Cosmic clean"
    makes_images = True
    has_defaults = True

    NUMBERS = {"sigclip": "sigma limit", "sigfrac": "neighbours", "objlim": "contrast", "gain": "gain",
               "readnoise": "read noise", "satlevel": "saturation", "psffwhm": "PSF FWHM", "psfbeta": "Moffat beta"}

    def build(self) -> None:
        self.form = Ui_CosmicClean()
        self.form.setupUi(self.ui.body)
        align_labels(self.form.detectionLayout, self.form.cleaningLayout)
        self.form.fsmode.currentIndexChanged.connect(self._update_fields)
        self.form.psfmodel.currentIndexChanged.connect(self._update_fields)
        self.form.kernel.textChanged.connect(self._update_fields)
        self.form.kernelButton.clicked.connect(lambda checked=False: self._browse_kernel())
        self._update_fields()

    def fields(self) -> Mapping[str, QtWidgets.QWidget]:
        names = (*self.NUMBERS, "niter", "sepmed", "cleantype", "fsmode", "psfmodel", "psfsize")
        return {**{f"edit.cosmic_clean.{name}": getattr(self.form, name) for name in names},
                "edit.cosmic_clean.gain_apply": self.form.gainApply}

    def _update_fields(self) -> None:
        """Enable the PSF's fields only while they are used."""
        convolve = self.form.fsmode.currentText() == "convolve"
        model = convolve and not self.form.kernel.text().strip()
        for widget in (self.form.kernel, self.form.kernelButton):
            widget.setEnabled(convolve)
        for widget in (self.form.psfmodel, self.form.psffwhm, self.form.psfsize):
            widget.setEnabled(model)
        self.form.psfbeta.setEnabled(model and self.form.psfmodel.currentText() == "moffat")

    def _browse_kernel(self) -> None:
        name, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Cosmic clean: choose a PSF", "",
                                                        "PSF (*.npy *.txt *.dat);;All files (*)")
        if name:
            self.form.kernel.setText(name)

    def operation(self) -> Operation:
        options: dict[str, Any] = {}
        for name, called in self.NUMBERS.items():
            field = getattr(self.form, name)
            if field.isEnabled():  # one not in use keeps the library's default
                options[name] = read_number(field.text().strip(), called)
        for name in ("cleantype", "fsmode", "psfmodel"):
            options[name] = getattr(self.form, name).currentText()
        options |= {"niter": self.form.niter.value(), "psfsize": self.form.psfsize.value(),
                    "sepmed": self.form.sepmed.isChecked(), "gain_apply": self.form.gainApply.isChecked()}
        kernel = self.form.kernel.text().strip() if self.form.kernel.isEnabled() else ""
        psfk = read_kernel(kernel) if kernel else None
        return lambda images, save_to: images.cosmic_clean(**options, psfk=psfk, save_to=save_to)
