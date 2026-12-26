"""The page "From MYRaf 3 to 4", the changelog and the README: what they say of MYRaf 4 is so.

The page has tables with the MYRaf 3 way on the left. Everything on the right is run here: the
Python on small images, and the commands are parsed.
"""

import re
import shlex
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import myraflib
from myraflib import _astrometry, _calibration, errors
from myraflib.choices import TIMING_KEYS
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray
from myrafcli import build_parser, completion

ROOT = Path(__file__).parents[1]
PAGE = (ROOT / "docs" / "migration.rst").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
SITE = "https://myraf.readthedocs.io/en/latest/"

# What MYRaf 3 had and MYRaf 4 has not: from the source of MYRaf 3.1.5, on the branch main.
OLD_METHODS = ("add", "sub", "mul", "div", "pow", "save_as", "reset_zmag", "flux_to_mag", "photometry_sep",
               "photometry_phu", "FitsArray.sample")
OLD_ARGUMENTS = ("output", "override", "operand", "max_control_points", "min_area", "solve_timeout", "master_zero",
                 "master_dark", "master_flat", "detection_sigma", "rs", "exposure", "binning_factor", "func", "fields",
                 "groups", "index", "clipping", "weights", "reference", "logger", "verbose")
OLD_ERRORS = ("AlignError", "CardNotFound", "NothingToDo", "NumberOfElementError", "OverCorrection", "Unsolvable")
OLD_COMMANDS = ("header", "hedit", "arith", "value", "stat", "bin", "crop", "rotate", "shift", "clean", "show", "align",
                "p2s", "s2p", "map2sky")


def tables() -> list[list[list[str]]]:
    """Return the tables of the page: their rows, each a list of cells, with the headings first."""
    found = []
    for block in re.findall(r"^\.\. list-table::\n(?:   :.+\n)+\n((?:   .+\n)+)", PAGE, re.MULTILINE):
        rows = [re.split(r"^     - ", row, flags=re.MULTILINE)
                for row in re.split(r"^   \* - ", block, flags=re.MULTILINE)[1:]]
        found.append([[" ".join(cell.split()) for cell in row] for row in rows])
    return found


def literals(text: str) -> list[str]:
    return re.findall(r"``(.+?)``", text)


PAIRS = [row for table in tables() if table[0] == ["MYRaf 3", "MYRaf 4"] for row in table[1:]]
NEW = [code for _, new in PAIRS for code in literals(new)]
PYTHON = sorted({code for code in NEW if re.match(r"images?\b|Fits|for ", code)})
COMMANDS = [code for code in NEW if code.startswith("myraf ")]


@pytest.fixture
def names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The names that the examples use, for images with stars, and files in a folder of their own."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_astrometry, "solve_field", lambda ccd, *options: (ccd, "source list"))  # no network

    def make() -> Fits:
        return Fits.sample().crop(300, 250, 200, 200).hedit(["EXPTIME", "FILTER"], [60, "V"])

    for name in ("a", "first", "second"):
        make().save(f"{name}.fits")
    image = Fits.from_path("a.fits")
    yield {
        "Fits": Fits, "FitsArray": FitsArray, "image": image, "reference": make(), "data": np.ones((9, 9)),
        "images": FitsArray([Fits.from_path("first.fits"), Fits.from_path("second.fits")], workers=1),
        "header": make().pure_header(), "zero": make() * 0, "dark": make() * 0, "flat": make() * 0 + 1,
        "paths": ["first.fits", "second.fits"], "api_key": "key", "xs": [50, 60], "ys": [70, 80],
        "x": 10, "y": 20, "width": 100, "height": 120,
    }


def test_the_tables_are_found() -> None:
    assert len(PAIRS) > 60 and len(PYTHON) > 45 and len(COMMANDS) == len(OLD_COMMANDS)


@pytest.mark.parametrize("code", PYTHON)
def test_python_of_version_4_runs(code: str, names: dict[str, Any]) -> None:
    exec(code, names)


@pytest.mark.parametrize("command", COMMANDS)
def test_commands_of_version_4_exist(command: str) -> None:
    build_parser().parse_args(shlex.split(command)[1:])


def test_commands_do_what_the_old_ones_did() -> None:
    old = [literals(cell)[0] for cell, _ in PAIRS if cell.startswith("``im ")]
    assert sorted(line.split()[1] for line in old) == sorted(OLD_COMMANDS)
    for line, new in zip(old, COMMANDS, strict=True):
        assert line.split()[1] == new.split()[1]


def test_everything_that_is_gone_is_on_the_page() -> None:
    text = " ".join(literals(PAGE))
    for name in (*OLD_METHODS, *OLD_ARGUMENTS, *OLD_ERRORS):
        assert re.search(rf"\b{re.escape(name)}\b", text), name
    for name in OLD_METHODS:
        kind, _, method = name.rpartition(".")
        assert not hasattr(FitsArray, method) and (kind or not hasattr(Fits, method)), name
    assert not [name for name in OLD_ERRORS if hasattr(errors, name)]


def test_names_that_are_links_exist() -> None:
    found = re.findall(r":(?:meth|class|exc|func):`~?(myraflib[\w.]*)`", PAGE)
    assert len(found) > 5
    for name in found:
        module, _, rest = name.removeprefix("myraflib.").partition(".")
        item = import_module(f"myraflib.{module}") if module.islower() else getattr(myraflib, module)
        assert not rest or hasattr(item, rest), name


def test_columns_of_the_tables(names: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The new columns are in the results, and the old ones are not."""
    image = names["image"]
    given: dict[str, Any] = {"daofind": {"fwhm": 5}, "photometry": {"xs": [50], "ys": [70], "headers": ["FILTER"]},
                             "pixels_to_skys": {"xs": 5, "ys": 7}, "skys_to_pixels": {"ra": 85.3, "dec": -2.5},
                             "extract": {}}
    table = next(table for table in tables() if table[0] == ["Table", "MYRaf 3", "MYRaf 4"])
    checked = set()
    for methods, old, new in table[1:]:
        for method in literals(methods):
            if method in given:  # the others need a network or a window
                columns = getattr(image, method)(**given[method]).colnames
                assert set(literals(new)) <= set(columns), method
                assert not set(literals(old)) - {"headers"} & set(columns), method
                checked.add(method)
    assert checked == set(given)


def test_header_keywords() -> None:
    table = next(table for table in tables() if table[0][-1] == "What it says")
    new = [key for row in table[1:] for key in literals(row[1])]
    assert new == [_calibration.ZERO_KEY, _calibration.DARK_KEY, _calibration.FLAT_KEY,
                   TIMING_KEYS["hjd"], TIMING_KEYS["bjd"], TIMING_KEYS["airmass"], "DATE-OBS", "EXPTIME"]


def test_a_correction_of_version_3_is_seen_after_copying_its_keyword(names: dict[str, Any]) -> None:
    image = names["reference"].hedit("MY-ZERO", "zero.fits")
    image.zero_correction(names["zero"])  # not seen
    copied = names["image"].hedit("MY-ZERO", "zero.fits").hedit("ZEROCOR", "MY-ZERO", value_is_key=True)
    with pytest.raises(errors.OverCorrectionError):
        copied.zero_correction(names["zero"])


def test_turns_of_version_3_are_the_other_way_round() -> None:
    """MYRaf 3 turned with ``scipy.ndimage.rotate``: 90 degrees there are -90 here."""
    from scipy import ndimage

    pixels = np.arange(81.0).reshape(9, 9)
    old = ndimage.rotate(pixels, 90, reshape=False)
    np.testing.assert_allclose(Fits.from_data_header(pixels).rotate(-90).data(), old, atol=1e-4)


def test_all_three_say_that_version_3_is_discontinued() -> None:
    for text in (PAGE, README, CHANGELOG):
        assert "MYRaf 3 is discontinued" in text and 'pip install "myraf<4"' in text


def test_changelog_begins_with_this_version() -> None:
    first = re.findall(r"^## (.+)$", CHANGELOG, re.MULTILINE)[0]
    number = re.match(r"\d+\.\d+\.\d+", myraflib.__version__)
    assert number and first.startswith(f'{number[0]} "{myraflib.RELEASE_NAME}"')


def test_links_to_the_docs_lead_to_a_page() -> None:
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pages = re.findall(rf"{re.escape(SITE)}([\w/-]+)\.html", README + CHANGELOG + project)
    assert {"start", "migration", "changelog"} <= set(pages)
    for page in pages:
        assert any((ROOT / "docs" / f"{page}{suffix}").is_file() for suffix in (".rst", ".md")), page


def test_readme_has_the_completion_line_of_every_shell() -> None:
    for shell, line in completion.SETUP.items():
        command, _, file = line.partition("#")
        found = re.search(rf"^{re.escape(command.strip())} +# {shell}, (.+)$", README, re.MULTILINE)
        assert found and found[1].startswith(file.strip()), shell
