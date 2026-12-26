"""MYRaf's settings and your observatories: the same for the library, the command line and the window.

``config`` is the one :class:`Config` there is:

>>> from myraflib.config import config
>>> config.set("workers", 4)
4
>>> config.get("workers")
4

They are in the files ``settings.json`` and ``observatories.json``, which are read on every
call: what a command changes, an open window sees. They are in one folder:
``~/.config/MYRaf`` on Linux, ``~/Library/Application Support/MYRaf`` on macOS, and
``~/AppData/Local/MYRaf`` on Windows. MYRaf 3 uses the same files, so its settings and
observatories are kept. Therefore two settings have an older name in ``settings.json``: ``n_pixels`` of
``extract`` is ``maximum_area`` there, and its ``threshold`` is ``sigma``. ``config`` knows both names.

A setting that you have not changed has the default of the MYRaf you use, also after an
update.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import platform
import sys
import threading
from pathlib import Path
from typing import Any

from astropy import units as u
from astropy.coordinates import EarthLocation

from myraflib import _writing
from myraflib.errors import Advice, ConfigError
from myraflib.utils import Checker, Fixer

logger = logging.getLogger(__name__)

#: The name of the file with the settings, in ``config.folder``.
SETTINGS_FILE = "settings.json"
OBSERVATORIES_FILE = "observatories.json"
RESERVED_OBSERVATORY = "NEW"  # v3 GUI placeholder, kept in the file but never listed
WRITTEN_WITH = "defaults"  # in the settings file: the defaults of the version that wrote it

DEFAULT_OBSERVATORIES: dict[str, dict[str, float]] = {RESERVED_OBSERVATORY: {"lat": 0, "lon": 0, "height": 0}}

# v3's settings (same structure and keys), then v4's additions. A default that differed from IRAF's or the
# library's is now theirs; a file written by v3 keeps its own values.
DEFAULT_SETTINGS: dict[str, Any] = {
    "ZMag": 25.0,
    "display": {"interval": 100},
    "operations": {
        "arithmetic": {"operation": 0, "default_value": 0},
        "combine": {
            # IRAF's options. method: average, mean (the same), median, sum; clipping: none, sigclip, minmax and,
            # new in v4, avsigclip; weight, what the images are scaled by: None, mode, median, mean or a keyword.
            "combine": {"method": 0, "clipping": 0, "weight": "None", "nlow": 1, "nhigh": 1, "nkeep": 1,
                        "lsigma": 3.0, "hsigma": 3.0, "blank": 0.0},
            "zerocombine": {"method": 0, "clipping": 2, "weight": "None", "nlow": 0, "nhigh": 1, "nkeep": 1,
                            "lsigma": 3.0, "hsigma": 3.0, "blank": 0.0},
            "darkcombine": {"method": 0, "clipping": 2, "weight": "EXPTIME", "nlow": 0, "nhigh": 1, "nkeep": 1,
                            "lsigma": 3.0, "hsigma": 3.0, "blank": 0.0},
            "flatcombine": {"method": 0, "clipping": 3, "weight": "mode", "nlow": 1, "nhigh": 1, "nkeep": 1,
                            "lsigma": 3.0, "hsigma": 3.0, "blank": 1.0, "minreplace": 1.0},
        },
        "transform": {
            "align": {"maximum_control_point": 50, "detection_sigma": 5.0, "minimum_area": 50, "method": "stars"},
            # New in v4, as method above. resampling: of the forms Align, Shift and Rotate, one set for all three.
            "resampling": {"interpolant": "linear", "match_iraf": False, "boundary": "nearest", "constant": 0.0},
            "bin": {"x": 2, "y": 2, "method": "average"},
        },
        "ccdproc": {"exposure": "auto", "force": False},
        "convert": {"kind": "single", "fps": 10.0},  # the form's; kind: as save_as of FitsArray.save
        "photometry": {
            # IRAF's options. kind: v3's choice of back end, which v4 does not have.
            "kind": 0,
            "exposure": "1",  # itime: seconds, or a header keyword; v3's "None" counts as 1
            "apertures": [3.0],
            "headers_to_extract": [],
            "annulus": 10.0, "dannulus": 10.0, "salgorithm": "mode", "calgorithm": "auto", "cbox": 5.0, "epadu": "1",
            "readnoise": 0.0, "fwhm_gauss": False, "track": False,
            "sextractor": {
                "find": "extract",  # what the Detection form looks for: extract, daofind or background
                "background": {"rms": False},  # its map: the background, or its RMS
                # SExtractor's and IRAF's options. sigma: extract's threshold; maximum_area: its fewest pixels (see
                # RENAMED).
                "extract": {"sigma": 1.5, "maximum_area": 5.0, "deblend": True, "n_levels": 32, "contrast": 0.005,
                            "box_size": 64, "filter_size": 3},
                # sigma: v3's clipping of the sky statistics, which v4 does not have.
                "daofind": {"sigma": 3.0, "fwhm": 2.5, "threshold": 4.0, "ratio": 1.0, "theta": 0.0,
                            "sigma_radius": 1.5, "sharpness_low": 0.2, "sharpness_high": 1.0, "roundness_low": -1.0,
                            "roundness_high": 1.0, "exclude_border": False},
            },
        },
    },
    "edit": {
        "cosmic_clean": {
            "sigclip": 4.5, "sigfrac": 0.3, "objlim": 5.0, "gain": 1.0, "readnoise": 6.5, "satlevel": 65535.0,
            "niter": 4, "sepmed": True, "cleantype": 2, "fsmode": 0, "psfmodel": 0, "psffwhm": 2.5, "psfsize": 7,
            "psfbeta": 4.765, "gain_apply": True,
        },
        # save: the Astrometry form stores the key; timeout: seconds for each image; simbad_server: the one
        # map_to_sky asks, a name of astroquery.simbad.conf.servers_list
        "wcs": {"astrometry_apikey": "", "save": False, "timeout": 120, "upload_image": False,
                "simbad_server": "simbad.cds.unistra.fr"},
        # The header calculator's. An empty text is the library's default; formula: iraf (with scale) or sec z.
        "timing": {"target": "", "location": "", "time": "", "exposure": "", "west_longitude": False,
                   "airmass": "effective", "formula": "iraf", "scale": 750.0, "write": True, "iraf_keys": False},
        "shift_time": {"unit": "s", "key": "", "output_key": ""},
    },
    "workers": 0,  # 0: half the CPUs, at least 1
    "memory": {"fraction": 0.5},  # share of the RAM available when a batch starts
    "temp": {
        "folder": "",  # empty: the system temp folder
        "auto_clean": True,
        "low_free": 0.10,  # notify when the disk has less free space than this
        "min_share": 0.05,  # ... and MYRaf leftovers use at least this share of it
    },
    "log": {"level": "INFO"},
    "gui": {
        "theme": "flat-dark",  # "flat-dark", "flat-light", "system", "myraf" or a qt-themes name
        "geometry": "",  # the main window's size and place (Qt, base64)
        "state": "",  # its docks and toolbars (Qt, base64)
        "tabs": False,  # show the windows of the MDI area as tabs
        "confirm_in_place": True,  # ask before a form changes the files themselves
        # What a new viewer starts with: a scale of ginga's, how the limits are found, and a colour map of ginga's.
        "viewer": {"scale": "linear", "limits": "zscale", "color_map": "gray", "invert": False},
    },
}

ALIASES = {"api_key": "edit.wcs.astrometry_apikey"}

# Two of v3's names say something else than what the setting is. They stay in the file, as v3 reads it too and stops
# where one is missing; here is what the settings are called everywhere else, as the options of Fits.extract.
EXTRACT = "operations.photometry.sextractor.extract"
RENAMED = {f"{EXTRACT}.n_pixels": f"{EXTRACT}.maximum_area", f"{EXTRACT}.threshold": f"{EXTRACT}.sigma"}
# Settings that only v3 uses. They stay in the file for it, and are not listed.
UNUSED = ("operations.transform.align.maximum_control_point", "operations.transform.align.detection_sigma",
          "operations.transform.align.minimum_area", "operations.photometry.kind",
          "operations.photometry.sextractor.daofind.sigma")
#: The name of the setting with the Simbad server.
SIMBAD_SERVER = "edit.wcs.simbad_server"
#: Settings not to be shown among the others, which one may copy for somebody else.
SECRETS = ("edit.wcs.astrometry_apikey",)
SHARES = ("memory.fraction", "temp.low_free", "temp.min_share")  # finite numbers; others may be inf or nan


def _default_folder() -> Path:
    """Return v3's settings folder for this system."""
    home = Path.home()
    system = platform.system()
    if system == "Windows":
        return home / "AppData" / "Local" / "MYRaf"
    if system == "Darwin":
        return home / "Library" / "Application Support" / "MYRaf"
    if system == "Linux":
        return home / ".config" / "MYRaf"
    return home / "MYRaf"


def flatten(tree: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Return a nested dict as one level with dotted keys: ``{"a": {"b": 1}}`` -> ``{"a.b": 1}``."""
    flat: dict[str, Any] = {}
    for key, value in tree.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten(value, f"{name}."))
        else:
            flat[name] = value
    return flat


def merge(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``base`` updated with ``update``, nested dicts merged; keys only in ``update`` kept."""
    merged = copy.deepcopy(base)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def difference(tree: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Return what of ``tree`` is not in ``base``, or has another value there; groups with nothing left are out."""
    left: dict[str, Any] = {}
    for key, value in tree.items():
        other = base.get(key)
        if isinstance(value, dict) and isinstance(other, dict):
            value = difference(value, other)
            if value:
                left[key] = value
        elif key not in base or value != other:
            left[key] = value
    return left


class Config:
    """The settings and the observatories. Use ``config``, the one there is."""

    _instance: Config | None = None
    _lock = threading.Lock()
    _told: set[str]  # what was logged: the files are read on every call, and one of each warning is enough

    def __new__(cls) -> Config:
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._told = set()
            return cls._instance

    def _tell(self, warning: str) -> None:
        if warning not in self._told:
            self._told.add(warning)
            logger.warning("%s", warning)

    # ----- files ----------------------------------------------------------

    @property
    def folder(self) -> Path:
        """The folder of the two files; it is made when something is stored."""
        return _default_folder()

    def _read(self, name: str, default: dict[str, Any]) -> dict[str, Any]:
        path = self.folder / name
        if not path.exists():
            return copy.deepcopy(default)
        try:
            return self._load(path)
        except (OSError, ValueError) as exc:
            self._tell(f"cannot read {path} ({exc}): using the defaults")
            return copy.deepcopy(default)

    @staticmethod
    def _load(path: Path) -> dict[str, Any]:
        """Return what the file holds; raise ``ValueError`` when that is not a JSON object."""
        content = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(content, dict):
            raise ValueError("it does not hold a JSON object")
        return content

    def _keep_broken(self, path: Path) -> None:
        """Rename a file that cannot be read, so that a slip made in it by hand does not cost all it held."""
        if not path.exists():
            return
        try:
            self._load(path)
        except (OSError, ValueError):
            kept = path.with_name(f"{path.name}.broken")
            os.replace(path, kept)
            logger.warning("%s could not be read: it is kept as %s", path, kept.name)

    def _write(self, name: str, content: dict[str, Any]) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with _writing.replacing(path) as new:
            new.touch(mode=0o600)  # for nobody else: the settings hold the API key
            new.write_text(json.dumps(content, indent=2), encoding="utf-8")
            self._keep_broken(path)

    # ----- settings -------------------------------------------------------

    def settings(self) -> dict[str, Any]:
        """Return every setting as a nested dictionary: those that were changed, and the defaults of the others.

        The names are those in the file; :meth:`values` has the names to use.
        """
        return merge(DEFAULT_SETTINGS, self._fitting(self._changed(), DEFAULT_SETTINGS))

    def _changed(self) -> dict[str, Any]:
        """Return the settings in the file that somebody has changed.

        The file holds them all, because MYRaf 3 reads it too and stops where one is missing. It also holds the
        defaults of the version that wrote it: a setting that is the same as there was not changed, and gets
        the default of this version. MYRaf 3 writes no defaults: all that is in its file counts.
        """
        stored = self._read(SETTINGS_FILE, {})
        defaults = stored.pop(WRITTEN_WITH, None)
        return difference(stored, defaults if isinstance(defaults, dict) else {})

    def _store(self, changed: dict[str, Any]) -> None:
        """Write the settings file: see :meth:`_changed`."""
        self._write(SETTINGS_FILE, {**merge(DEFAULT_SETTINGS, changed), WRITTEN_WITH: DEFAULT_SETTINGS})

    def _fitting(self, stored: dict[str, Any], defaults: dict[str, Any], prefix: str = "") -> dict[str, Any]:
        """Return what is ``stored`` without the values that their settings cannot have; the log names those.

        They are slips made by hand. A key that MYRaf does not know is left alone.
        """
        fitting = {}
        for name, value in stored.items():
            key, default = f"{prefix}{name}", defaults.get(name)
            try:
                if key in RENAMED:
                    raise ConfigError(f"{key}: in the file it is called {RENAMED[key].split('.')[-1]}")
                if not isinstance(default, dict):
                    fitting[name] = value if default is None else self._converted(key, value, default)
                elif isinstance(value, dict):
                    fitting[name] = self._fitting(value, default, f"{key}.")
                else:
                    raise ConfigError(f"{key}: it is a group of settings, not one value")
            except ConfigError as exc:
                self._tell(f"setting not used: {exc}, in {self.folder / SETTINGS_FILE}")
        return fitting

    @staticmethod
    def _converted(key: str, value: Any, default: Any) -> Any:
        """Return ``value`` as the type that ``default`` has; raise ``ConfigError`` when the setting cannot have it."""
        try:
            converted = Fixer.like(value, default)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{key}: {exc} (expected {type(default).__name__})") from exc
        if key in SHARES and not math.isfinite(converted):
            raise ConfigError(f"{key}: {value} is not a finite number")
        return converted

    def keys(self) -> list[str]:
        """Return the names of all the settings, then the short names some have (``api_key``)."""
        return sorted(self._named(flatten(DEFAULT_SETTINGS))) + sorted(ALIASES)

    def values(self) -> dict[str, Any]:
        """Return every setting by its name: those that were changed, and the defaults of the others."""
        return self._named(flatten(self.settings()))

    @staticmethod
    def _named(stored: dict[str, Any]) -> dict[str, Any]:
        """Return the settings of the file by the names to use, without those that only v3 uses."""
        names = {old: new for new, old in RENAMED.items()}
        return {names.get(key, key): value for key, value in stored.items() if key not in UNUSED}

    def _key(self, key: str) -> str:
        """Return the name in the file of the setting ``key``, which may also be that name."""
        stored = {**ALIASES, **RENAMED}.get(key, key)
        if stored not in flatten(DEFAULT_SETTINGS):
            Checker.choice("key", key, self.keys())
        return stored

    def get(self, key: str) -> Any:
        """Return the setting ``key``, such as ``"memory.fraction"``."""
        node: Any = self.settings()
        for part in self._key(key).split("."):
            node = node[part]
        return node

    def default(self, key: str) -> Any:
        """Return the default of the setting ``key``, whatever is stored."""
        return copy.deepcopy(flatten(DEFAULT_SETTINGS)[self._key(key)])

    def set(self, key: str, value: Any) -> Any:
        """Store the setting ``key`` and return what was stored: ``value`` as the type its default has.

        Text is therefore fine for any setting: ``config.set("temp.auto_clean", "false")``.
        """
        stored = self._key(key)
        converted = self._converted(key, value, self.default(key))
        changed = self._changed()
        node = changed
        *groups, name = stored.split(".")
        for group in groups:
            if not isinstance(node.get(group), dict):  # not there, or a slip made by hand
                node[group] = {}
            node = node[group]
        node[name] = converted
        self._store(changed)
        return converted

    def reset(self, key: str | None = None) -> None:
        """Put the setting ``key`` back to its default, or all settings without it."""
        if key is None:
            self._store({})
        else:
            self.set(key, self.default(key))

    def worker_count(self, requested: int | None = None) -> int:
        """Return how many processes share a batch: ``requested``, or else the setting ``workers``.

        0 is half as many as the computer has CPUs. MYRaf as a frozen app (``sys.frozen``) always
        uses 1: a new process would be another copy of the app.
        """
        if getattr(sys, "frozen", False):
            note = "running as a frozen app: batches run in this process, without workers"
            if note not in self._told:
                self._told.add(note)
                logger.info(note)
            return 1
        count = int(self.get("workers") if requested is None else requested)
        return count if count > 0 else max(1, (os.cpu_count() or 2) // 2)

    # ----- observatories --------------------------------------------------

    def _own(self) -> dict[str, dict[str, float]]:
        return self._read(OBSERVATORIES_FILE, DEFAULT_OBSERVATORIES)

    @staticmethod
    def _astropy_sites() -> list[str]:
        try:
            return list(EarthLocation.get_site_names())
        except Exception as exc:  # astropy downloads its site list; offline it fails
            logger.warning("cannot read astropy's observatory list: %s", exc)
            return []

    def own_observatories(self) -> list[str]:
        """Return the names of your own observatories."""
        return sorted(name for name in self._own() if name != RESERVED_OBSERVATORY)

    def observatories(self) -> list[str]:
        """Return the names of your own observatories, then of all that astropy knows."""
        return self.own_observatories() + [name for name in self._astropy_sites() if name]

    def observatory(self, name: str) -> EarthLocation:
        """Return the place of an observatory, your own or one astropy knows, as an astropy ``EarthLocation``."""
        own = self._own()
        if name in own and name != RESERVED_OBSERVATORY:
            values = own[name]
            try:
                place = EarthLocation.from_geodetic(float(values["lon"]) * u.deg, float(values["lat"]) * u.deg,
                                                    float(values.get("height", 0.0)) * u.m)
            except (KeyError, TypeError, ValueError) as exc:
                raise ConfigError(f"observatory {name!r} in {OBSERVATORIES_FILE} is broken: {exc}") from exc
            place.info.name = name
            return place
        try:
            return EarthLocation.of_site(name)
        except Exception as exc:  # UnknownSiteException, or no network for the site list
            raise ConfigError(f"unknown observatory {name!r}",
                              advice=Advice("add it with {}", method="config.add_observatory")) from exc

    def add_observatory(self, name: str, lat: float, lon: float, height: float = 0.0) -> None:
        """Store an observatory of your own, or change one: ``lat`` and ``lon`` in degrees, ``height`` in metres.

        ``lon`` counts to the east, from -180 to 180 or from 0 to 360. The names astropy knows are
        refused.
        """
        name = name.strip()
        if not name:
            raise ConfigError("an observatory needs a name")
        if name == RESERVED_OBSERVATORY:
            raise ConfigError(f"{RESERVED_OBSERVATORY!r} is reserved")
        if name.lower() in {site.lower() for site in self._astropy_sites()}:
            raise ConfigError(f"{name!r} is an astropy site and cannot be changed")
        if not -90 <= lat <= 90:
            raise ConfigError(f"latitude {lat} is outside -90..90")
        if not -180 <= lon <= 360:
            raise ConfigError(f"longitude {lon} is outside -180..360")
        if not math.isfinite(height):
            raise ConfigError(f"height {height} is not a number of metres")
        own = self._own()
        east = float(lon) if -180 <= lon <= 180 else float((lon + 180) % 360 - 180)
        own[name] = {"lat": float(lat), "lon": east, "height": float(height)}
        self._write(OBSERVATORIES_FILE, own)

    def remove_observatory(self, name: str) -> None:
        """Delete one of your own observatories."""
        own = self._own()
        if name not in own or name == RESERVED_OBSERVATORY:
            raise ConfigError(f"{name!r} is not one of your observatories")
        del own[name]
        self._write(OBSERVATORIES_FILE, own)


#: The settings and the observatories: the one :class:`Config` there is.
config = Config()
