"""The parameters of an operation stand in a few places: these tests compare them, and what ``save_to`` does."""

import argparse
import importlib
import inspect
import pkgutil
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import myrafcli
import myraflib
from myrafcli import _common
from myraflib import Fits, FitsArray, _operation, _timing
from myraflib._batch import Batch
from myraflib._image import StoredImage
from myraflib._operation import Operators, makes_image, makes_images
from myraflib.protocol import METHODS, ImageOps
from myraflib.utils import Fixer

NONE = inspect.Parameter.empty
SOURCE = Path(myraflib.__file__).parent
MANY_DIFFER = {("align", "reference"), ("photometry", "xs"), ("photometry", "calgorithm")}
"""Where ``FitsArray`` has another default: the first image, and what suits tracking."""

HELPERS = {"bin_image": Fits.bin, "clean_sources": Fits.extract, "animate": FitsArray.show, "write": FitsArray.save,
           "airmass_of": Fits.timing, "airmass_comment": Fits.timing}
"""Functions of the private modules that have the arguments of a method with another name."""

OPTIONS = {"dx": "x_shift", "dy": "y_shift", "degrees": "angle", "key": "keys", "value": "values",
           "comment": "comments", "to": "save_as", "restore": "session"}
"""Options of the command line with another name than the argument they are for."""

NOT_OFFERED = {
    "history": {"myraf_only"},  # --all, the other way round
    "hcalc": {"values"},  # the command calculates them itself
    "combine": {"options"},  # each is an option of its own
    "convert": {"dtype", "path"},  # the file is --output, and has the pixel type of the images
    "show": {"sources"}, "value": {"x", "y"}, "phot": {"xs", "ys"}, "p2s": {"xs", "ys"}, "s2p": {"skys"},  # positions
}
"""Arguments of the methods that a command has no option for, or gives in another way."""


def defaults(function: Callable[..., Any]) -> dict[str, Any]:
    return {name: each.default for name, each in inspect.signature(function).parameters.items()
            if each.default is not NONE}


def options(command: str) -> Iterator[argparse.Action]:
    """Yield the options and arguments of a command, and of its parts, such as ``hcalc shift``."""
    parsers = [PARSERS[command]]
    while parsers:
        parser = parsers.pop()
        parsers += _subparsers(parser).values()
        yield from (action for action in parser._actions if not isinstance(action, argparse._SubParsersAction))


def argument(option: argparse.Action, library: dict[str, Any]) -> str:
    """Return the name that the methods in ``library`` have for what ``option`` gives."""
    return option.dest if option.dest in library else OPTIONS.get(option.dest, option.dest)


def spelled(text: str, example: Any) -> Any:
    """Return what the help means by ``text``, a value like ``example``."""
    if isinstance(example, bool):
        return {"yes": True, "no": False}[text]
    if isinstance(example, tuple):
        return tuple(map(Fixer.text_value, text.split()))
    return Fixer.text_value(text)


def _subparsers(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    return {name: part for action in parser._actions if isinstance(action, argparse._SubParsersAction)
            for name, part in action.choices.items()}


def methods(command: str) -> dict[str, Any]:
    """Return the arguments of the methods that a command calls, with their defaults."""
    found: dict[str, Any] = {}
    for name in _common.COMMANDS[command]:
        method = getattr(FitsArray, name, None) or getattr(Fits, name)
        found |= {name: each.default for name, each in inspect.signature(method).parameters.items()}
    return found


PARSERS = _subparsers(myrafcli.build_parser())
COMMANDS = [name for name, covers in _common.COMMANDS.items() if covers]


# ----- what both classes can do ------------------------------------------------------------------------


OPERATORS = {f"__{side}{name}__" for name in ("add", "sub", "mul", "truediv") for side in ("", "r")} | {"__pow__"}
ONE_IMAGE = {"path": "files", "hdu": "labels", "label": "labels", "from_path": "from_paths",
             "from_image": "from_images", "from_data_header": "__init__", "sample": "__init__"}
"""What only ``Fits`` has, and what a ``FitsArray`` has for it."""


def public(kind: type) -> set[str]:
    """Return the names a class has for others, those of the classes it is built on too."""
    return {name for name in dir(kind) if not name.startswith("_")}


def test_many_images_can_do_what_one_can() -> None:
    assert public(Fits) - public(FitsArray) == set(ONE_IMAGE)
    assert all(hasattr(FitsArray, name) for name in ONE_IMAGE.values())
    for kind in (Fits, FitsArray):
        assert {name for name in dir(kind) if name in OPERATORS} == OPERATORS
        for name in OPERATORS:
            assert inspect.signature(getattr(kind, name)) == inspect.signature(getattr(Operators, name))


@pytest.mark.parametrize("kind, base", [(Fits, StoredImage), (Fits, Operators), (FitsArray, Batch),
                                        (FitsArray, Operators)])
def test_what_others_may_use_stands_in_the_class_itself(kind: type, base: type) -> None:
    """Whoever wants to know what images can do reads one class; those it is built on are only how."""
    assert issubclass(kind, base) and not public(base)
    assert public(kind) == {name for name in vars(kind) if not name.startswith("_")}


# ----- the defaults ------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", METHODS)
def test_one_and_many_images_have_the_same_defaults(name: str) -> None:
    one, many = defaults(getattr(Fits, name)), defaults(getattr(FitsArray, name))
    differ = {(name, key) for key in one.keys() | many.keys() if one.get(key, NONE) != many.get(key, NONE)}
    only_many = {(name, key) for key in many if key not in inspect.signature(getattr(Fits, name)).parameters}
    assert differ - only_many <= MANY_DIFFER


@pytest.mark.parametrize("name", METHODS)
def test_the_protocol_says_which_arguments_may_be_left_out_and_no_value(name: str) -> None:
    shared, one = defaults(getattr(ImageOps, name)), defaults(getattr(Fits, name))
    assert set(shared) == set(one) and all(value is ... for value in shared.values())


def test_the_private_helpers_have_the_same_defaults() -> None:
    compared = set()
    for module in (importlib.import_module(f"myraflib.{info.name}") for info in pkgutil.iter_modules([str(SOURCE)])
                   if info.name.startswith("_") and info.name not in ("__main__", "_version")):
        for name, function in inspect.getmembers(module, inspect.isfunction):
            if function.__module__ != module.__name__ or name not in HELPERS and name not in METHODS:
                continue
            library = defaults(HELPERS.get(name) or getattr(Fits, name))
            for key, value in defaults(function).items():
                if key in library and (function, key) != (_timing.timing, "exposure"):  # there in seconds
                    assert value == library[key], (module.__name__, name, key)
                    compared.add(name)
    assert compared >= {*HELPERS, "shift", "rotate", "align", "extract", "daofind", "photometry", "solve_field"}


@pytest.mark.parametrize("command", COMMANDS)
def test_the_command_line_has_the_defaults_of_the_library_and_says_them(command: str) -> None:
    library = methods(command)
    for option in options(command):
        name = argument(option, library)
        value = library.get(name, NONE)
        if value is NONE or name == "save_to":
            continue
        own = option.default
        own = Fixer.text_value(own) if isinstance(own, str) else own
        said = re.search(r"default: ([^,;)]+)", option.help or "")
        if own is None and value is not None:  # the library's own is used
            assert said or command == "combine", name  # there it depends on --kind
        elif (command, name) != ("hcalc", "unit"):  # without one the library takes a quantity, else seconds
            assert own == value, name
        if said and value is not None:
            assert spelled(said[1], value) == value, name


@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_has_an_option_for_every_argument(command: str) -> None:
    has = {argument(option, methods(command)) for option in options(command)}
    given = {"self", "cls", "path", "paths", "save_to", "progress", "workers", "cancel"}  # FILE and shared options
    if command == "convert":
        given -= {"path"}
    assert set(methods(command)) - has - given == NOT_OFFERED.get(command, set())


# ----- save_to -----------------------------------------------------------------------------------------


OWN_TEXT = {"hedit", "merge", "append", "restore", "from_images", "from_video", "from_cube", "from_adv"}


@pytest.mark.parametrize("kind, text", [(Fits, _operation.IMAGE), (FitsArray, _operation.IMAGES)])
def test_every_method_says_what_save_to_does(kind: type, text: str) -> None:
    marked = 0
    for name, method in inspect.getmembers(kind, callable):
        if name.startswith("_") or defaults(method).get("save_to", NONE) is NONE:
            continue
        said = inspect.getdoc(method) or ""
        assert "save_to``" in said
        assert name in OWN_TEXT or said.endswith(f"\n\n{text}"), name
        marked += said.count(text)
    assert marked == 14


def test_the_text_stands_in_one_place() -> None:
    for path in SOURCE.glob("*.py"):
        words = " ".join(path.read_text(encoding="utf-8").split())
        for text in (_operation.IMAGE, _operation.IMAGES):
            assert words.count(" ".join(text.split())) == (path.name == "_operation.py"), path.name


def test_save_to_is_found_by_place_and_by_name(tmp_path: Path) -> None:
    image = Fits.from_data_header(np.arange(16.0).reshape(4, 4))
    by_place, by_name = image.crop(0, 0, 2, 3, tmp_path / "a"), image.crop(0, 0, 2, height=3, save_to=tmp_path / "b")
    for copy, folder in ((by_place, "a"), (by_name, "b")):
        assert copy is not image and copy.path == (tmp_path / folder / f"{image.label}.fits").resolve()
        assert copy.data().shape == (3, 2)
    assert image.data().shape == (4, 4)
    assert image._made("crop", 0, 0, 2, 3).path is None and image.data().shape == (4, 4)
    assert image.crop(0, 0, 2, 3) is image and image.data().shape == (3, 2)


def test_a_marked_method_is_as_it_was_written() -> None:
    assert Fits.crop.__name__ == "crop" and Fits.crop.__qualname__ == "Fits.crop"
    assert list(inspect.signature(Fits.crop).parameters) == ["self", "x", "y", "width", "height", "save_to"]
    with pytest.raises(TypeError, match=r"crop\(\) missing 1 required positional argument: 'height'"):
        Fits.from_data_header(np.zeros((4, 4))).crop(0, 0, 2)  # type: ignore[call-arg]


@pytest.mark.parametrize("mark", [makes_image, makes_images])
def test_a_mark_needs_save_to_as_the_last_argument(mark: Callable[..., Any]) -> None:
    def first(self: Any, save_to: Any = None, factor: int = 2) -> Any: ...

    def needed(self: Any, save_to: Any) -> Any: ...

    for method in (first, needed):
        with pytest.raises(TypeError, match="must be the last argument, and optional"):
            mark(method)

    def silent(self: Any, save_to: Any = None) -> Any: ...

    assert mark(silent).__doc__ is None  # as with python -OO
