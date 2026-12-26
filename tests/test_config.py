"""config: the singleton, settings (v3 files and structure) and observatories."""

import json
import logging
import math
import platform
import re
import stat
import sys
from pathlib import Path
from unittest import mock

import pytest
from astropy import units as u
from astropy.coordinates import EarthLocation
from astropy.coordinates.sites import UnknownSiteException
from astropy.io import fits

from myraflib import _timing, config as config_module
from myraflib.config import DEFAULT_SETTINGS, EXTRACT, RENAMED, UNUSED, Config, config, difference, flatten, merge
from myraflib.errors import ConfigError
from myraflib.fits import Fits
from myraflib.utils import Fixer


WORKER_COUNT = Config.worker_count  # the real one: conftest replaces it for the tests
LA_PALMA = EarthLocation.from_geodetic(-17.8792 * u.deg, 28.7583 * u.deg, 2327 * u.m)
SITES = ["Roque de los Muchachos", "lapalma", "TUG"]


@pytest.fixture(autouse=True)
def astropy_sites() -> object:
    """astropy downloads its site list; tests use a small fixed one instead."""

    def of_site(name: str) -> EarthLocation:
        if name.lower() in ("lapalma", "roque de los muchachos"):
            return LA_PALMA
        raise UnknownSiteException(name, "attribute")

    with mock.patch.object(EarthLocation, "get_site_names", return_value=SITES), \
            mock.patch.object(EarthLocation, "of_site", side_effect=of_site) as sites:
        yield sites


def test_singleton() -> None:
    assert Config() is config and Config() is Config()


@pytest.mark.parametrize(
    ("system", "tail"),
    [("Linux", ".config/MYRaf"), ("Darwin", "Library/Application Support/MYRaf"),
     ("Windows", "AppData/Local/MYRaf"), ("Plan9", "MYRaf")],
)
def test_v3_folders(system: str, tail: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the real _default_folder, not the test one
    with mock.patch.object(platform, "system", return_value=system):
        assert config_module._default_folder() == Path.home() / tail


# ----- settings ---------------------------------------------------------------------


def test_defaults_without_files(config_folder: Path) -> None:
    assert config.settings() == DEFAULT_SETTINGS
    assert config.get("ZMag") == 25 and config.get("api_key") == "" and config.get("temp.auto_clean") is True
    assert not config_folder.exists()  # reading never creates the folder


def test_set_converts_and_writes_v3_structure(config_folder: Path) -> None:
    assert config.set("api_key", "abc123") == "abc123"
    assert config.set("temp.auto_clean", "false") is False
    assert config.set("workers", "4") == 4
    assert config.set("ZMag", "22") == 22
    assert config.set("operations.photometry.apertures", "3, 5.5") == [3, 5.5]
    stored = json.loads((config_folder / "settings.json").read_text())
    assert stored["edit"]["wcs"]["astrometry_apikey"] == "abc123"  # v3's place for the key
    assert stored["temp"]["auto_clean"] is False and stored["workers"] == 4
    assert config.get("edit.wcs.astrometry_apikey") == "abc123"
    assert not list(config_folder.glob(".settings.json.*"))  # no leftover temporary files


def test_set_errors() -> None:
    with pytest.raises(ValueError, match="key='nope'"):
        config.set("nope", 1)
    with pytest.raises(ValueError, match="key="):
        config.get("display")  # a group, not a setting
    with pytest.raises(ConfigError, match="workers.*whole number.*int"):
        config.set("workers", "2.5")
    with pytest.raises(ConfigError, match="temp.auto_clean.*true or false"):
        config.set("temp.auto_clean", "maybe")
    for value in ("inf", float("nan")):
        with pytest.raises(ConfigError, match=f"memory.fraction: {value} is not a finite number"):
            config.set("memory.fraction", value)
        with pytest.raises(ConfigError, match=f"workers: .*{value}.* is not a whole number"):
            config.set("workers", value)
    assert config.get("memory.fraction") == 0.5
    config.set("operations.combine.combine.blank", "nan")  # pixels without data: here it makes sense
    assert math.isnan(config.get("operations.combine.combine.blank"))


def test_reset() -> None:
    config.set("display.interval", 250)
    config.set("log.level", "DEBUG")
    config.reset("display.interval")
    assert config.get("display.interval") == 100 and config.get("log.level") == "DEBUG"
    config.reset()
    assert config.settings() == DEFAULT_SETTINGS


def test_v3_file_is_kept(config_folder: Path) -> None:
    config_folder.mkdir(parents=True)
    v3 = {"ZMag": 21, "display": {"interval": 50}, "edit": {"wcs": {"astrometry_apikey": "old", "save": True}},
          "custom": {"kept": 1}}
    (config_folder / "settings.json").write_text(json.dumps(v3))
    assert config.get("ZMag") == 21 and config.get("api_key") == "old"
    assert config.get("edit.cosmic_clean.niter") == 4  # missing keys come from the defaults
    config.set("display.interval", 75)
    stored = json.loads((config_folder / "settings.json").read_text())
    assert stored["custom"] == {"kept": 1} and stored["ZMag"] == 21 and stored["display"]["interval"] == 75


def test_the_defaults_of_a_later_version_arrive(config_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config.set("workers", 3)
    config.set("temp.low_free", 0.2)
    config.reset("temp.low_free")
    path = config_folder / "settings.json"
    stored = json.loads(path.read_text())
    assert {**DEFAULT_SETTINGS, "workers": 3, "defaults": DEFAULT_SETTINGS} == stored  # MYRaf 3 needs them all

    later = merge(DEFAULT_SETTINGS, {"workers": 8, "display": {"interval": 200}, "temp": {"low_free": 0.3}})
    monkeypatch.setattr(config_module, "DEFAULT_SETTINGS", later)
    assert config.settings() == {**later, "workers": 3}  # only what was changed stays
    stored["ZMag"] = 21  # MYRaf 3 changes a setting: it writes back all that it has read
    path.write_text(json.dumps(stored))
    assert config.settings() == {**later, "workers": 3, "ZMag": 21}
    config.set("display.interval", 100)  # the default there was, now chosen
    assert config.settings() == {**later, "workers": 3, "ZMag": 21, "display": {"interval": 100}}
    config.reset("workers")
    assert config.settings() == {**later, "ZMag": 21, "display": {"interval": 100}}
    config.reset()
    assert config.settings() == later


def test_a_file_of_version_3_counts_as_a_whole(config_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_folder.mkdir(parents=True)
    (config_folder / "settings.json").write_text(json.dumps({"ZMag": 25, "display": {"interval": 100}}))
    later = merge(DEFAULT_SETTINGS, {"display": {"interval": 200}, "workers": 8})
    monkeypatch.setattr(config_module, "DEFAULT_SETTINGS", later)
    assert (config.get("display.interval"), config.get("workers")) == (100, 8)
    config.set("ZMag", 21)
    assert (config.get("display.interval"), config.get("workers"), config.get("ZMag")) == (100, 8, 21)


@pytest.mark.skipif(sys.platform == "win32", reason="a file has the rights of its folder there")
def test_the_settings_are_for_nobody_else(config_folder: Path) -> None:
    config.set("api_key", "secret")
    config.set("ZMag", 20)
    assert [path.name for path in config_folder.iterdir()] == ["settings.json"]
    assert stat.S_IMODE((config_folder / "settings.json").stat().st_mode) == 0o600


@pytest.mark.parametrize("content", ["{not json", "[1, 2]"])
def test_broken_file_falls_back(config_folder: Path, content: str, caplog: pytest.LogCaptureFixture) -> None:
    config_folder.mkdir(parents=True)
    (config_folder / "settings.json").write_text(content)
    assert config.get("ZMag") == 25
    assert "using the defaults" in caplog.text
    kept = config_folder / "settings.json.broken"
    assert not kept.exists()  # reading changes nothing
    config.set("workers", 1)
    assert kept.read_text() == content and "it is kept as settings.json.broken" in caplog.text
    config.set("ZMag", 20)
    assert kept.read_text() == content and (config.get("workers"), config.get("ZMag")) == (1, 20)


@pytest.mark.parametrize(("slip", "key", "problem"), [
    ({"memory": 5}, "memory.fraction", "memory: it is a group of settings, not one value"),
    ({"memory": {"fraction": "half"}}, "memory.fraction", "memory.fraction: could not convert .*'half'"),
    ({"memory": {"fraction": float("inf")}}, "memory.fraction", "memory.fraction: inf is not a finite number"),
    ({"workers": "two"}, "workers", r"workers: could not convert .*'two' \(expected int\)"),
    ({"workers": 2.5}, "workers", "workers: 2.5 is not a whole number"),
    ({"workers": None}, "workers", "workers: nothing is not one value"),
    ({"temp": {"auto_clean": "perhaps"}}, "temp.auto_clean", "temp.auto_clean: 'perhaps' is not true or false"),
    ({"operations": {"combine": []}}, "operations.combine.combine.method", "operations.combine: it is a group"),
    ({"operations": {"photometry": {"apertures": [3, "wide"]}}}, "operations.photometry.apertures",
     "operations.photometry.apertures: could not convert .*'wide'"),
    ({"edit": {"wcs": {"astrometry_apikey": {"mine": "a secret"}}}}, "api_key",
     "edit.wcs.astrometry_apikey: a dict is not one value")])
def test_a_value_of_the_wrong_kind_counts_as_not_stored(config_folder: Path, caplog: pytest.LogCaptureFixture,
                                                        slip: dict[str, object], key: str, problem: str) -> None:
    config_folder.mkdir(parents=True)
    path = config_folder / "settings.json"
    path.write_text(json.dumps({"ZMag": 21, **slip}))
    for _ in range(3):
        assert config.get(key) == config.default(key) and config.get("ZMag") == 21
    (said,) = caplog.messages  # once, though the file is read on every call
    assert re.search(problem, said) and str(path) in said and "secret" not in said
    config.set("display.interval", 250)
    assert config.get(key) == config.default(key)  # setting another one is no repair...
    value = config.set(key, config.default(key))
    stored = json.loads(path.read_text())
    assert stored.pop("defaults") == DEFAULT_SETTINGS
    assert flatten(stored) == {**flatten(DEFAULT_SETTINGS), "ZMag": 21, "display.interval": 250}
    assert config.get(key) == value and len(caplog.messages) == 1  # ...and setting this one is


def test_a_value_that_is_understood_gets_its_type(config_folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    config_folder.mkdir(parents=True)
    (config_folder / "settings.json").write_text(json.dumps({
        "ZMag": 21, "workers": "3", "temp": {"auto_clean": 0}, "log": {"level": "DEBUG"},
        "operations": {"photometry": {"exposure": 30, "apertures": "3, 5.5"}}}))
    got = [config.get(key) for key in ("ZMag", "workers", "temp.auto_clean", "log.level",
                                       "operations.photometry.exposure", "operations.photometry.apertures")]
    assert got == [21.0, 3, False, "DEBUG", "30", [3.0, 5.5]] and caplog.messages == []
    assert [type(value) for value in got] == [float, int, bool, str, str, list]


def test_broken_observatories_are_not_lost(config_folder: Path) -> None:
    config.add_observatory("MyHill", 1, 2)
    path = config_folder / "observatories.json"
    path.write_text(path.read_text().replace(":", "", 1))  # a slip made by hand
    config.add_observatory("Other", 3, 4)
    kept = config_folder / "observatories.json.broken"
    assert config.own_observatories() == ["Other"] and "MyHill" in kept.read_text()
    config.add_observatory("Third", 5, 6)
    assert "MyHill" in kept.read_text() and sorted(config.own_observatories()) == ["Other", "Third"]


def test_keys() -> None:
    keys = config.keys()
    assert "edit.wcs.astrometry_apikey" in keys and "api_key" in keys and "display" not in keys
    assert set(config.values()) == set(keys) - {"api_key"} and len(set(keys)) == len(keys)
    stored = flatten(DEFAULT_SETTINGS)
    assert set(RENAMED.values()) | set(UNUSED) == set(stored) - set(keys)  # of the names in the file
    assert set(RENAMED) == set(config.values()) - set(stored)


@pytest.mark.parametrize(("name", "old", "value"), [("n_pixels", "maximum_area", 9.0), ("threshold", "sigma", 2.5)])
def test_a_setting_with_a_clearer_name_than_in_the_file(config_folder: Path, name: str, old: str,
                                                        value: float) -> None:
    new, old = f"{EXTRACT}.{name}", f"{EXTRACT}.{old}"
    default = config.default(new)
    assert config.default(old) == default == config.get(new) and value != default
    config.set(new, str(value))
    assert config.get(new) == config.get(old) == config.values()[new] == value and old not in config.values()
    stored = flatten(json.loads((config_folder / "settings.json").read_text()))
    assert stored[old] == value and new not in stored  # MYRaf 3 finds its own name
    config.set(old, value + 1)
    assert config.get(new) == value + 1
    config.reset(new)
    assert config.get(old) == default
    with pytest.raises(ConfigError, match=f"{name}: .*expected float"):
        config.set(new, "many")


def test_the_clearer_name_in_the_file_is_not_used(config_folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    config_folder.mkdir(parents=True)
    by_hand = {"operations": {"photometry": {"sextractor": {"extract": {"n_pixels": 9, "sigma": 4}}}}}
    (config_folder / "settings.json").write_text(json.dumps(by_hand))
    for _ in range(3):
        assert config.get(f"{EXTRACT}.n_pixels") == 5 and config.get(f"{EXTRACT}.threshold") == 4
    (said,) = caplog.messages  # once, though the file is read on every call
    assert "extract.n_pixels: in the file it is called maximum_area" in said


def test_settings_that_only_v3_uses_stay_in_the_file(config_folder: Path) -> None:
    config.set("workers", 3)
    stored = flatten(json.loads((config_folder / "settings.json").read_text()))
    assert set(UNUSED) <= set(stored) and not set(UNUSED) & set(config.keys())
    with pytest.raises(ValueError, match="is not valid") as error:
        config.get("nope")
    assert "n_pixels" in str(error.value) and "maximum_area" not in str(error.value)


def test_flatten_and_merge() -> None:
    assert flatten({"a": {"b": 1, "c": {"d": [2]}}, "e": 3}) == {"a.b": 1, "a.c.d": [2], "e": 3}
    assert flatten({}) == {}
    base = {"a": {"b": 1, "c": 2}, "d": [1]}
    merged = merge(base, {"a": {"b": 9, "x": 0}, "y": {"z": 1}, "d": [5]})
    assert merged == {"a": {"b": 9, "c": 2, "x": 0}, "d": [5], "y": {"z": 1}}
    assert base == {"a": {"b": 1, "c": 2}, "d": [1]}  # the base is not changed
    assert merge({"a": {"b": 1}}, {"a": 5}) == {"a": 5}


def test_difference() -> None:
    base = {"a": 1, "group": {"b": 2, "c": [3.0]}, "other": {"d": 4}}
    tree = {"a": 1.0, "group": {"b": 5, "c": [3]}, "other": {"d": 4}, "new": {"e": {}}}
    left = difference(tree, base)
    assert left == {"group": {"b": 5}, "new": {"e": {}}} and merge(base, left) == tree
    assert difference(tree, {}) == tree and difference(tree, tree) == {}
    assert difference({"group": 5, "a": {}}, base) == {"group": 5, "a": {}}  # a value for a group, and back


def test_fixer_like() -> None:
    assert Fixer.like("yes", True) is True and Fixer.like("0", True) is False
    assert Fixer.like(3.0, 1) == 3
    with pytest.raises(ValueError):
        Fixer.like(True, 1)
    assert Fixer.like("[1, \"a\"]", []) == [1, "a"] and Fixer.like((1, 2), []) == [1, 2]
    assert Fixer.like("1, x, 2.5", []) == [1, "x", 2.5]
    assert Fixer.like("[3, \"5\"]", [1.0]) == Fixer.like([3, "5"], [1.0]) == [3.0, 5.0]
    assert Fixer.like(5, "text") == "5"
    for value in (None, {}, [1]):
        with pytest.raises(ValueError, match="is not one value"):
            Fixer.like(value, "text")
    with pytest.raises(ValueError):
        Fixer.like("abc", 1.0)


def test_write_failure_leaves_no_temporary(config_folder: Path) -> None:
    with mock.patch.object(Path, "write_text", side_effect=OSError("disk full")), pytest.raises(OSError):
        config.set("ZMag", 20)
    assert list(config_folder.iterdir()) == []


# ----- observatories ----------------------------------------------------------------


def test_add_get_remove(config_folder: Path) -> None:
    config.add_observatory("MyHill", lat=36.824, lon=30.335, height=2500)
    config.add_observatory("West", lat=10, lon=350)  # stored as -10, east-positive
    stored = json.loads((config_folder / "observatories.json").read_text())
    assert stored["MyHill"] == {"lat": 36.824, "lon": 30.335, "height": 2500.0}  # v3's structure
    assert stored["West"]["lon"] == -10
    assert config.own_observatories() == ["MyHill", "West"]
    place = config.observatory("MyHill")
    assert place.lat.deg == pytest.approx(36.824) and place.lon.deg == pytest.approx(30.335)
    assert place.height.to_value(u.m) == pytest.approx(2500) and place.info.name == "MyHill"
    config.add_observatory("MyHill", lat=36.8, lon=30.3)  # update
    assert config.observatory("MyHill").lat.deg == pytest.approx(36.8)
    config.remove_observatory("MyHill")
    assert config.own_observatories() == ["West"]


def test_astropy_sites() -> None:
    names = config.observatories()
    assert "Roque de los Muchachos" in names
    config.add_observatory("Mine", 1, 2)
    assert config.observatories()[0] == "Mine"
    assert config.observatory("lapalma").lat.deg == pytest.approx(28.7583, abs=1e-3)


@pytest.mark.parametrize(("lat", "lon", "height", "message"), [
    (91, 0, 0, "latitude 91 is outside"), (float("nan"), 0, 0, "latitude nan is outside"),
    (0, 30335, 0, "longitude 30335 is outside -180..360"), (0, -181, 0, "longitude -181 is outside"),
    (0, float("nan"), 0, "longitude nan is outside"), (0, 0, float("inf"), "height inf is not"),
    (0, 0, float("nan"), "height nan is not")])
def test_a_place_that_is_none_is_refused(lat: float, lon: float, height: float, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        config.add_observatory("Mine", lat, lon, height)
    assert config.own_observatories() == []


def test_v3_observatories_file(config_folder: Path) -> None:
    config_folder.mkdir(parents=True)
    (config_folder / "observatories.json").write_text(json.dumps({"NEW": {"lat": 0, "lon": 0, "height": 0},
                                                                  "Old": {"lat": 40, "lon": 30, "height": 9},
                                                                  "Bad": {"lat": "x"}}))
    assert config.own_observatories() == ["Bad", "Old"]  # the GUI's "NEW" placeholder is hidden
    assert config.observatory("Old").height.to_value(u.m) == pytest.approx(9)
    with pytest.raises(ConfigError, match="broken"):
        config.observatory("Bad")
    config.add_observatory("Another", 1, 1)
    assert "NEW" in json.loads((config_folder / "observatories.json").read_text())


@pytest.mark.parametrize(
    ("name", "lat", "message"),
    [("", 0, "needs a name"), ("NEW", 0, "reserved"), ("lapalma", 0, "astropy site"),
     ("Roque de los Muchachos", 0, "astropy site"), ("Pole", 91, "outside")],
)
def test_add_errors(name: str, lat: float, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        config.add_observatory(name, lat, 0)


def test_offline_site_list(caplog: pytest.LogCaptureFixture) -> None:
    with mock.patch.object(EarthLocation, "get_site_names", side_effect=OSError("offline")):
        config.add_observatory("Mine", 1, 2)
        assert config.observatories() == ["Mine"]
    assert "cannot read astropy's observatory list" in caplog.text


def test_unknown_and_remove_errors() -> None:
    with pytest.raises(ConfigError, match="unknown observatory 'Atlantis'"):
        config.observatory("Atlantis")
    with pytest.raises(ConfigError, match="not one of your"):
        config.remove_observatory("lapalma")
    with pytest.raises(ConfigError, match="not one of your"):
        config.remove_observatory("NEW")


# ----- used by timing and solving ---------------------------------------------------


def test_timing_uses_own_observatories() -> None:
    config.add_observatory("MyHill", lat=36.824, lon=30.335, height=2500)
    place = _timing.resolve_location("OBSERVAT", fits.Header({"OBSERVAT": "MyHill"}))
    assert place.lat.deg == pytest.approx(36.824)
    assert isinstance(_timing.resolve_location("lapalma"), EarthLocation)


def test_solve_field_reads_the_key_from_settings() -> None:
    config.set("api_key", "from-settings")
    with mock.patch("myraflib._astrometry.solve_field", side_effect=RuntimeError("stop")) as solve:
        with pytest.raises(RuntimeError):
            Fits.sample().solve_field()
        with pytest.raises(RuntimeError):
            Fits.sample().solve_field(api_key="given")
    assert [call.args[1] for call in solve.call_args_list] == ["from-settings", "given"]


def test_default_is_not_the_stored_value() -> None:
    key = "operations.ccdproc.exposure"
    config.set(key, "None")
    assert config.get(key) == "None" and config.default(key) == "auto"
    config.default("operations.photometry.apertures").append(3)
    assert config.default("operations.photometry.apertures") == [3.0]  # a copy
    with pytest.raises(ValueError, match="key"):
        config.default("operations.nothing")


# ----- workers -------------------------------------------------------------------------


def test_worker_count(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(Config, "worker_count", WORKER_COUNT)
    assert config.worker_count(3) == 3
    monkeypatch.setattr(config_module.os, "cpu_count", lambda: 8)
    assert config.worker_count(0) == 4 and config.worker_count() == 4  # the setting's default is 0: half the CPUs
    config.set("workers", 2)
    assert config.worker_count() == 2 and config.worker_count(0) == 4
    monkeypatch.setattr(config_module.os, "cpu_count", lambda: None)
    assert config.worker_count(0) == 1
    monkeypatch.setattr(config, "_told", set())
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with caplog.at_level(logging.INFO, logger="myraflib.config"):
        assert config.worker_count(6) == 1 and config.worker_count(6) == 1
    assert caplog.text.count("running as a frozen app") == 1
