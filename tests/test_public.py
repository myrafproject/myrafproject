"""What of the library others may use: the window and the command line take only what is public, and in the docs."""

import ast
import importlib
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SOURCES = ROOT / "src"
PAGES = {page.stem: page.read_text(encoding="utf-8") for page in (ROOT / "docs" / "api").glob("*.rst")}
FRONT_ENDS = sorted(path for name in ("myrafgui", "myrafcli") for path in (SOURCES / name).rglob("*.py"))
LIBRARY = sorted((SOURCES / "myraflib").glob("*.py"))


def is_private(name: str) -> bool:
    return any(part.startswith("_") and not part.startswith("__") for part in name.split("."))


def taken(text: str) -> Iterator[tuple[int, str]]:
    """Yield the line and the full name of everything that a module takes from other modules of the library."""
    tree = ast.parse(text)
    modules = {}  # what a module of the library is called here
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "myraflib":
            for item in node.names:
                yield node.lineno, f"{node.module}.{item.name}"
                if node.module == "myraflib" and (SOURCES / "myraflib" / f"{item.name}.py").exists():
                    modules[item.asname or item.name] = f"myraflib.{item.name}"
                elif item.name[0].isupper() and not item.name.isupper():  # a class
                    modules[item.asname or item.name] = f"{node.module}.{item.name}"
        elif isinstance(node, ast.Import):
            for item in node.names:
                if item.name.split(".")[0] == "myraflib":
                    yield node.lineno, item.name
                    modules[item.asname or "myraflib"] = item.name if item.asname else "myraflib"
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            base, names = node.value, [node.attr]
            while isinstance(base, ast.Attribute):
                names.append(base.attr)
                base = base.value
            if isinstance(base, ast.Name) and base.id in modules:
                yield node.lineno, ".".join([modules[base.id], *reversed(names)])


def test_taken_sees_every_way_to_a_private_name() -> None:
    text = """
from myraflib import _sky, temp, _storage as storage
from myraflib._sky import to_sky
from myraflib.utils import Fixer
import myraflib
import myraflib._adv as adv
def later():
    from myraflib.config import _default_folder
    return Fixer._scalar("1"), temp._sessions(), myraflib._readers.cubes, storage.load
"""
    assert {name for _, name in taken(text) if is_private(name)} == {
        "myraflib._sky", "myraflib._storage", "myraflib._sky.to_sky", "myraflib._adv",
        "myraflib.config._default_folder", "myraflib.utils.Fixer._scalar", "myraflib.temp._sessions",
        "myraflib._readers", "myraflib._readers.cubes", "myraflib._storage.load"}


@pytest.mark.parametrize("path", FRONT_ENDS, ids=lambda path: str(path.relative_to(SOURCES)))
def test_the_window_and_the_command_line_use_nothing_private(path: Path) -> None:
    private = [f"{path.name}:{line}: {name}" for line, name in taken(path.read_text(encoding="utf-8"))
               if is_private(name)]
    assert not private, "give it a public place in myraflib, and in docs/api: " + ", ".join(private)


@pytest.mark.parametrize("path", LIBRARY, ids=lambda path: path.stem)
def test_a_module_of_the_library_uses_no_private_name_of_another(path: Path) -> None:
    """Private modules are for all of the library, but not what they keep for themselves."""
    private = [f"{path.name}:{line}: {name}" for line, name in taken(path.read_text(encoding="utf-8"))
               if any(map(is_private, name.split(".")[2:3]))]
    assert not private, ", ".join(private)


def _names_in_docs(page: str) -> set[str]:
    """Return what a page of docs/api describes, from its directives."""
    directive = r"^\.\. auto(?:function|data|class|exception):: (?:myraflib\.\w+\.)?(\w+)"
    return set(re.findall(directive, PAGES.get(page, ""), re.MULTILINE))


def test_what_they_use_is_in_the_docs() -> None:
    used = {name for path in FRONT_ENDS for _, name in taken(path.read_text(encoding="utf-8"))}
    lacking, top = set(), _names_in_docs("index") | {"Fits", "FitsArray", "__version__"}
    for name in used:
        parts = name.split(".")
        if len(parts) == 2:
            there = parts[1] in PAGES or parts[1] in top
        else:
            page = PAGES.get(parts[1], "")
            there = re.search(rf"automodule:: myraflib\.{parts[1]}\n   :members:", page) or (
                parts[2] in _names_in_docs(parts[1]))
            if len(parts) > 3 and there:  # a method of a class: the page names those of ``Fixer`` that are for all
                chosen = re.search(rf"autoclass:: {parts[2]}\(\)\n   :members: (.+)", page)
                there = chosen is None or parts[3] in re.split(r",\s*", chosen[1])
        if not there:
            lacking.add(name)
    assert not lacking, "not in docs/api: " + ", ".join(sorted(lacking))


@pytest.mark.parametrize("name", ["choices", "positions", "files", "tables"])
def test_the_docs_have_all_of_a_public_module(name: str) -> None:
    module = importlib.import_module(f"myraflib.{name}")
    tree = ast.parse((SOURCES / "myraflib" / f"{name}.py").read_text(encoding="utf-8"))
    own = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            own |= {target.id for target in targets if isinstance(target, ast.Name)}
    public = set(getattr(module, "__all__", {item for item in own if not is_private(item)}))
    assert public == _names_in_docs(name) and public
    assert all(getattr(module, item).__doc__ for item in public)


def test_nothing_in_the_library_imports_the_public_lists() -> None:
    """``positions`` and ``files`` import the library, so it must not import them; the choices import nothing."""
    used = {name for path in LIBRARY for _, name in taken(path.read_text(encoding="utf-8"))}
    assert not {name for name in used if name.split(".")[1] in ("positions", "files")}
    code = "import sys, myraflib.choices; print(*sorted(name for name in sys.modules if name in ('numpy', 'astropy')))"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split() == []
