"""The errors of the library, and their advice in Python, on the command line and in the window.

The advice is found in the source, so that a new one without words for the command line or the window is noticed.
"""

import argparse
import ast
import inspect
import pickle
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

import myrafcli
from myrafcli import _common
from myrafgui import messages, tools
from myraflib import Fits, FitsArray, _header, _readers, errors
from myraflib.config import Config, config
from myraflib.errors import Advice, CubeError, MYRafError
from myraflib.utils import Checker, Fixer

SOURCE = Path(errors.__file__).parent
KINDS = [kind for kind in vars(errors).values() if isinstance(kind, type) and issubclass(kind, MYRafError)]


def text_of(node: ast.expr) -> str:
    """Return a text in the source, with ``{…}`` for each value that is put in it."""
    if isinstance(node, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "{…}" for part in node.values)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def calls(name: str = "") -> Iterator[tuple[str, ast.Call]]:
    """Yield the calls in an error that is raised: those of ``name``, or the errors themselves; with their place."""
    for path in sorted(SOURCE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                for call in ast.walk(node.exc) if name else [node.exc]:
                    if isinstance(call, ast.Call) and (not name or ast.unparse(call.func) == name):
                        yield f"{path.name}:{node.lineno}", call


def advice_of(call: ast.Call) -> Advice:
    return Advice(text_of(call.args[0]).replace("{…}", "…"), *(ast.literal_eval(value) for value in call.args[1:]),
                  **{str(word.arg): ast.literal_eval(word.value) for word in call.keywords})


ADVICE = {place: advice_of(call) for place, call in calls("Advice")}


def public(kind: type) -> dict[str, Any]:
    return {name: member for name, member in inspect.getmembers(kind, callable) if not name.startswith("_")}


def arguments() -> set[str]:
    """Return every argument of the methods for one image and for many."""
    return {name for kind in (Fits, FitsArray) for method in public(kind).values()
            for name in inspect.signature(method).parameters}


def on_the_command_line(exc: MYRafError) -> str:
    myrafcli.build_parser()  # it records which command has which method
    return myrafcli._message(exc)


def parsers(parser: argparse.ArgumentParser, name: str) -> Iterator[tuple[str, argparse.ArgumentParser]]:
    """Yield ``parser`` and those of its commands, each with what is typed for it."""
    yield name, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for word, part in action.choices.items():
                yield from parsers(part, f"{name} {word}")


@pytest.mark.parametrize("kind", KINDS)
def test_an_error_keeps_its_advice(kind: type[MYRafError]) -> None:
    """In another process, too: errors come from the workers as pickles."""
    raised = kind("a.fits: no", advice=Advice("use {} instead", "force"))
    for exc in (raised, pickle.loads(pickle.dumps(raised))):
        assert type(exc) is kind and exc.args == ("a.fits: no",) and exc.advice == Advice("use {} instead", "force")
        assert Fixer.error_text(exc) == "a.fits: no; use force=True instead"
    plain = pickle.loads(pickle.dumps(kind("a.fits: no")))
    assert plain.advice is None and Fixer.error_text(plain) == "a.fits: no" and str(plain).strip("'") == "a.fits: no"


def test_the_built_in_kinds() -> None:
    for kind, built_in in ((errors.ArgumentError, ValueError), (errors.CubeError, errors.FileFormatError),
                           (errors.ReadOnlyError, PermissionError), (errors.OverwriteError, FileExistsError)):
        assert issubclass(kind, built_in) and issubclass(kind, MYRafError)


def test_python_has_what_an_advice_names() -> None:
    places = {"": public(Fits) | public(FitsArray), "FitsArray": public(FitsArray), "config": public(Config)}
    assert len(ADVICE) > 12
    for place, advice in ADVICE.items():
        assert advice.text.count("{}") == 1 and bool(advice.option) != bool(advice.method), place
        if advice.method:
            owner, _, method = advice.method.rpartition(".")
            assert method in places[owner], place
        else:
            assert advice.option in arguments(), place


def test_the_command_line_has_words_for_every_advice() -> None:
    known = dict(parsers(myrafcli.build_parser(), "myraf"))
    options = {option for parser in known.values() for option in parser._option_string_actions}
    for place, advice in ADVICE.items():
        said = myrafcli._advice(advice)
        if advice.method:
            assert [name for name in known if name != "myraf" and re.search(rf"\b{name}\b", said)], (place, said)
        else:
            (option,) = re.findall(r"--[\w-]+", said)
            assert option in options and "=" not in said, (place, said)


def test_the_window_has_words_for_every_advice() -> None:
    assert {advice.method or advice.option for advice in ADVICE.values()} == set(messages.WORDS)
    folder = Path(messages.__file__).parent
    names = {tool.name for group in tools.GROUPS.values() for tool in group}
    names |= {name for path in (folder / "ui").glob("*.ui")
              for name in re.findall(r"<string>([^<]+)</string>", path.read_text(encoding="utf-8"))}
    names |= {text_of(node) for node in ast.walk(ast.parse((folder / "viewer.py").read_text(encoding="utf-8")))
              if isinstance(node, ast.Constant)}
    assert not {words for words in messages.WORDS.values() if words} - names


def test_only_an_advice_names_python() -> None:
    """What is wrong may name a value (``step=0``); an argument to use or a method to call belongs in the advice."""
    python = {name for name in arguments() | set(public(Fits)) | set(public(FitsArray)) if "_" in name}
    for place, call in calls():
        said = re.sub(r"\w+=\{…\}", "", " ".join(map(text_of, call.args)))
        assert not re.search(r"\w=(True|False|None|\.\.\.)", said), (place, said)
        assert not python & set(re.findall(r"\w+", said)), (place, said)


def _cube(folder: Path) -> None:
    fits.writeto(folder / "a.fits", np.ones((2, 4, 4), np.int16))
    Fits.from_path(folder / "a.fits").data()


def _adv(folder: Path) -> None:
    (folder / "a.adv").write_bytes(b"FSTF" + bytes(100))
    _readers._open_video(folder / "a.adv")


def _read_only(folder: Path) -> None:
    fits.writeto(folder / "a.fits", np.ones((4, 4), np.int16))
    (folder / "a.fits").chmod(0o444)
    try:
        Fits.from_path(folder / "a.fits").hedit("A", 1)
    finally:
        (folder / "a.fits").chmod(0o644)


@pytest.mark.parametrize(("fail", "python", "command_line", "window"), [
    (lambda folder: Checker.overwrite([folder], False), "exists; use overwrite=True to replace it",
     "exists; use --overwrite to replace it", "exists"),
    (lambda folder: Checker.not_corrected({"ZEROCOR": "z"}, "ZEROCOR", "zero", False),
     "(ZEROCOR = 'z'); use force=True to correct it again", "(ZEROCOR = 'z'); use --force to correct it again",
     "(ZEROCOR = 'z'); use “Correct again” to correct it again"),
    (lambda folder: Checker.resampling("sinc", "wrap", False), "'spline3', or match_iraf=True",
     "'spline3', or --match-iraf", "'spline3', or “As IRAF (exact pixels, slower)”"),
    (lambda folder: Checker.solved(None), "no celestial WCS; plate solve it first (solve_field)",
     "no celestial WCS; plate solve it first (myraf solve)", "no celestial WCS; plate solve it first (“Astrometry”)"),
    (lambda folder: Checker.api_key(""), "; give it with api_key=..., or set it in the settings",
     "; give it with --api-key, or set it in the settings", "; give it with “API key”, or set it in the settings"),
    (_cube, "a.fits: a cube, not an image; read it with FitsArray.from_cube",
     "a.fits: a cube, not an image; read it with myraf from-cube",
     "a.fits: a cube, not an image; read it with “Import pictures, video or cube”"),
    (_adv, "a.adv is an ADV file, not a common video; read it with FitsArray.from_adv",
     "a.adv is an ADV file, not a common video; read it with myraf from-adv",
     "a.adv is an ADV file, not a common video; read it with “Import pictures, video or cube”"),
    (_read_only, "a.fits: the file is write-protected; write a copy (save_to=...)",
     "a.fits: the file is write-protected; write a copy (--output-dir)",
     "a.fits: the file is write-protected; write a copy (“Save to”)"),
    (lambda folder: _header.hedit(fits.Header(), "A"),
     "no values to write; give them, or use delete=True to remove the keywords",
     "no values to write; give them, or use --delete to remove the keywords",
     "no values to write; give them, or use “Delete” to remove the keywords"),
    (lambda folder: FitsArray([]).photometry(),
     "to measure; give them, or use track=True to follow the reference's stars",
     "to measure; give them, or use --track to follow the reference's stars",
     "to measure; give them, or use “Track the stars through the images” to follow the reference's stars"),
])
def test_what_python_the_command_line_and_the_window_say(tmp_path: Path, fail: Any, python: str, command_line: str,
                                                         window: str) -> None:
    with pytest.raises(MYRafError) as raised:
        fail(tmp_path)
    exc = raised.value
    assert str(exc).endswith(python) and Fixer.error_text(exc) == str(exc)
    assert on_the_command_line(exc).endswith(command_line)
    assert messages.error_text(exc).endswith(window)


def test_a_value_and_an_unknown_observatory(monkeypatch: pytest.MonkeyPatch) -> None:
    exc = errors.MatchError("cannot align", advice=Advice("try {} if both are solved", "method", "wcs"))
    assert str(exc) == "cannot align; try method='wcs' if both are solved"
    assert on_the_command_line(exc) == "cannot align; try --method wcs if both are solved"
    assert messages.error_text(exc) == "cannot align; try “WCS” if both are solved"

    def unknown(name: str) -> None:
        raise KeyError(name)

    monkeypatch.setattr("astropy.coordinates.EarthLocation.of_site", unknown)
    with pytest.raises(errors.ConfigError) as raised:
        config.observatory("Nowhere")
    assert str(raised.value) == "unknown observatory 'Nowhere'; add it with config.add_observatory"
    assert on_the_command_line(raised.value) == "unknown observatory 'Nowhere'; add it with myraf observatory add"
    assert messages.error_text(raised.value) == "unknown observatory 'Nowhere'; add it with “Observatories”"


def test_words_that_are_missing_do_no_harm() -> None:
    """An error must be shown even so: the command line has the name of Python, the window no advice."""
    for advice in (Advice("use {}", "new_one"), Advice("use {}", method="FitsArray.new_one")):
        exc = MYRafError("no", advice=advice)
        assert on_the_command_line(exc) in ("no; use --new-one", "no; use myraf new_one")
        assert messages.error_text(exc) == "no"


def test_other_errors_are_said_as_they_are() -> None:
    """Also when their words look like those of an advice, which were searched for once."""
    exc = ValueError("pass overwrite=True, save_to and from_cube")
    assert myrafcli._message(exc) == messages.error_text(exc) == str(exc)
    assert Fixer.error_text(KeyError("no 'A'")) == "no 'A'" and Fixer.error_text(OSError()) == "OSError"


def test_the_label_of_an_image_is_put_in_front_and_the_advice_stays() -> None:
    images = FitsArray([Fits.from_data_header(np.ones((4, 4)), fits.Header({"ZEROCOR": "z"}))])
    with pytest.raises(errors.OverCorrectionError) as raised:
        images.zero_correction(Fits.from_data_header(np.zeros((4, 4))))
    assert raised.value.advice is not None and raised.value.advice.option == "force"
    label = images.labels()[0]
    assert str(raised.value) == (f"{label}: the image is already zero corrected (ZEROCOR = 'z'); "
                                 "use force=True to correct it again")


def test_a_cube_on_the_command_line(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    cube = tmp_path / "cube.fits"
    fits.writeto(cube, np.ones((2, 4, 4), np.int16))
    assert myrafcli.main(["stat", str(cube), "--quiet"]) == 1
    assert capsys.readouterr().err.endswith("cube.fits: a cube, not an image; read it with myraf from-cube\n")
    with pytest.raises(CubeError):
        FitsArray.from_paths([cube]).imstat()
    assert "from-cube" in _common.COMMANDS
