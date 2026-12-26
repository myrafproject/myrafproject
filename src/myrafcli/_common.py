"""What every ``myraf`` command shares: the command registry, shared options, loading files, printing results.

Only the standard library is imported here at module level, so building the
parser (which tab completion does on every key press) stays fast; ``myraflib``
is imported inside the functions that run a command.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from myraflib.fits import Fits
    from myraflib.fitsarray import FitsArray

Handler = Callable[[argparse.Namespace], int]

FORMATS = ("table", "csv", "json")

COMMANDS: dict[str, tuple[str, ...]] = {}
"""Every command, with the library methods it calls (read by the parity test)."""


class UsageError(Exception):
    """The command line asks for something that cannot be done (printed as one line, exit code 2)."""


def add_command(subparsers: Any, name: str, func: Handler, help: str,
                covers: Sequence[str] = ()) -> argparse.ArgumentParser:
    """Add the command ``name`` running ``func``, and record the library methods it ``covers``."""
    parser: argparse.ArgumentParser = subparsers.add_parser(name, help=help, description=help)
    parser.set_defaults(func=func)
    COMMANDS[name] = tuple(covers)
    return parser


# ----- shared options ---------------------------------------------------------------


FILES = "FITS files: paths or patterns (*, ?, [...], **); 'mosaic.fits[2]' is only HDU 2 of a file with several images"


def add_files(parser: argparse.ArgumentParser, help: str = FILES) -> None:
    """Add the ``file`` argument: one or more paths or patterns, and the options for reading them."""
    parser.add_argument("file", nargs="+", help=help)
    add_run(parser)


def add_run(parser: argparse.ArgumentParser) -> None:
    """Add ``--quiet`` and ``--workers``."""
    parser.add_argument("--quiet", "-q", action="store_true", help="hide the progress bar and notes")
    parser.add_argument("--workers", type=int, metavar="N",
                        help="worker processes for a batch (default: the 'workers' setting, half the CPUs)")


def add_output(parser: argparse.ArgumentParser, required: bool = False) -> None:
    """Add ``--output-dir`` and ``--overwrite``.

    For commands that change images ``--output-dir`` is optional: without it
    the files themselves are changed. Commands that make new files require it.
    """
    if required:
        parser.add_argument("--output-dir", "-o", required=True, metavar="DIR",
                            help="folder for the new images; each keeps the name of the file it came from")
    else:
        parser.add_argument("--output-dir", "-o", metavar="DIR",
                            help="write changed copies to this folder, each under its file's name, instead of "
                                 "changing the files themselves")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace files that already exist there" + ("" if required else " (needs --output-dir)"))


def add_format(parser: argparse.ArgumentParser) -> None:
    """Add ``--format`` for commands that print a table."""
    parser.add_argument("--format", "-f", choices=FORMATS, default="table",
                        help="how to print the result (default: table)")


def add_origin(parser: argparse.ArgumentParser) -> None:
    """Add ``--one-based`` for commands that read or print pixel positions."""
    parser.add_argument("--one-based", action="store_true",
                        help="read and print pixel positions counted from 1, as IRAF and DS9 do (default: from 0)")


def add_positions(parser: argparse.ArgumentParser, sky: bool = True) -> None:
    """Add the ways to give positions: ``--xy``, ``--positions`` and (with ``sky``) ``--sky``."""
    parser.add_argument("--xy", nargs=2, type=float, action="append", metavar=("X", "Y"),
                        help="a pixel position (repeat for more)")
    parser.add_argument("--positions", "-p", metavar="TABLE",
                        help="a table file with x/y (or x_centroid/y_centroid) columns"
                             + (", a sky column, or ra/dec columns (in degrees unless they have a unit)" if sky else "")
                             + ", e.g. written by 'myraf extract --format csv'")
    if sky:
        parser.add_argument("--sky", action="append", metavar="'RA DEC'",
                            help="a sky position, e.g. '05:41:00 -02:27:00' or '85.25 -2.45' (repeat for more)")
    add_origin(parser)


def add_resampling(parser: argparse.ArgumentParser) -> None:
    """Add the resampling options of ``shift``, ``rotate`` and ``align``."""
    from myrafcli._complete import BOUNDARIES, INTERPOLANTS

    parser.add_argument("--interpolant", choices=INTERPOLANTS, default="linear",
                        help="interpolant (poly3, poly5, sinc, lsinc and drizzle need --match-iraf; default: linear)")
    parser.add_argument("--boundary", choices=BOUNDARIES, default="nearest",
                        help="how pixels outside the image are filled (default: nearest)")
    parser.add_argument("--constant", type=float, default=0.0, help="the value for --boundary constant (default: 0)")
    parser.add_argument("--match-iraf", action=argparse.BooleanOptionalAction, default=False,
                        help="compute the pixels exactly as IRAF does (slower; default: no)")


# ----- reading ----------------------------------------------------------------------


def load(args: argparse.Namespace) -> FitsArray:
    """Return the images named by ``args.file`` (paths or patterns), in order; all of a file with several.

    An image that is named more than once, however its path is written, is taken
    once, where it comes first: ``combine`` would count it twice.
    """
    from myraflib.fitsarray import FitsArray

    images = FitsArray([], progress=progress(args), workers=args.workers)
    for pattern in args.file:
        images.merge(FitsArray.from_pattern(pattern))
    first = {label: position for position, label in reversed(list(enumerate(images.labels())))}
    if len(first) < len(images):
        note(args, f"left out {len(images) - len(first)} image(s) that were given more than once")
    return images[sorted(first.values())]


def progress(args: argparse.Namespace) -> bool:
    """Return whether to draw progress bars: not with ``--quiet``, and only on a terminal."""
    return not getattr(args, "quiet", False) and sys.stderr.isatty()


def open_image(path: str) -> Fits:
    """Return the one image in ``path`` (a reference, a master frame...), which may name one of several."""
    from myraflib.fits import Fits

    try:
        return Fits.from_path(Path(path).expanduser())
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"no such file: {path}") from exc


def positions(args: argparse.Namespace, required: bool = True) -> Any:
    """Return the positions given with ``--xy``, ``--positions`` or ``--sky``, as MYRaf's methods take them.

    With ``--one-based`` pixel positions are moved to MYRaf's 0-based count.
    Rows of a table that have no position are left out. Returns ``None`` when
    none is given and ``required`` is False.
    """
    import numpy as np

    given = [name for name in ("xy", "positions", "sky") if getattr(args, name, None)]
    if len(given) > 1:
        raise UsageError(f"give positions one way, not with {' and '.join('--' + name for name in given)}")
    if not given:
        if required:
            raise UsageError("give positions with --xy, --positions" + (" or --sky" if hasattr(args, "sky") else ""))
        return None
    offset = -1.0 if args.one_based else 0.0
    if args.xy:
        return np.asarray(args.xy, dtype=np.float64) + offset
    from myraflib._astrometry import parse_coords, table_positions

    if getattr(args, "sky", None):
        return parse_coords(skys=args.sky)
    table = read_table(args.positions)
    try:
        found = table_positions(table)
    except KeyError as exc:
        raise UsageError(f"{args.positions}: {exc.args[0]}") from exc
    if not (isinstance(found, np.ndarray) or hasattr(args, "sky")):
        raise UsageError(f"{args.positions}: it has sky positions, and pixels are needed (x/y columns)")
    if len(found) < len(table):
        note(args, f"{args.positions}: left out {len(table) - len(found)} row(s) without a position")
    return found + offset if isinstance(found, np.ndarray) else found


def read_table(path: str) -> Any:
    """Return the table in ``path`` (ECSV, CSV, FITS, VOTable, or any ASCII table astropy reads)."""
    from myraflib.utils import Fixer

    return Fixer.read_table(path)


# ----- writing ----------------------------------------------------------------------


def note(args: argparse.Namespace, message: str) -> None:
    """Print a note for the user on stderr, unless ``--quiet``."""
    if not getattr(args, "quiet", False):
        print(message, file=sys.stderr)


def write_images(args: argparse.Namespace, images: FitsArray,
                 run: Callable[[FitsArray, str | Path | None], FitsArray]) -> int:
    """Run ``run(images, save_to)``: in place, or as copies in ``--output-dir``; return the exit code.

    - No ``--output-dir``: the files themselves change (``save_to=None``).
    - ``--output-dir``: each copy is written there as soon as it is made; if one of the
      files exists, nothing is done.
    - ``--output-dir`` with ``--overwrite``: the copies replace what is there when
      all of them are ready (see ``replace_files``).
    """
    if not args.output_dir:
        if args.overwrite:
            raise UsageError("--overwrite needs --output-dir (without it the files themselves are changed)")
        run(images, None)
        note(args, f"changed {len(images)} image(s) in place")
        return 0
    from myraflib.fitsarray import replace_files

    made = (replace_files(args.output_dir, lambda folder: run(images, folder), images) if args.overwrite
            else run(images, args.output_dir))
    note(args, f"wrote {len(made)} image(s) to {args.output_dir}")
    return 0


def print_table(args: argparse.Namespace, table: Any) -> int:
    """Print ``table`` in ``--format``; return the exit code.

    A table with pixel positions says where they count from: in a ``#`` line
    above a table or CSV, as ``pixel_origin`` in JSON.
    """
    from myraflib.utils import Fixer

    origin = 1 if getattr(args, "one_based", False) else 0
    note = Fixer.origin_note(table, origin)
    has_positions = bool(note)
    if has_positions and origin:
        table = Fixer.moved_positions(table, origin)
    plain = Fixer.plain_table(table)
    fmt = getattr(args, "format", "table")
    if fmt == "json":
        result: dict[str, Any] = {"rows": _json_rows(table)}
        if has_positions:
            result["pixel_origin"] = origin
        print(json.dumps(result, indent=2))
        return 0
    if has_positions:
        print(f"# {note}")
    if fmt == "csv":
        plain.write(sys.stdout, format="ascii.csv")
    elif len(plain):
        for text in plain.pformat(max_lines=-1, max_width=-1):
            print(text)
    else:
        print("(no rows)")
    return 0


def print_groups(args: argparse.Namespace, keys: Sequence[str], groups: dict[tuple[Any, ...], Any]) -> int:
    """Print ``group_by``'s groups in ``--format``: each group's values, then its files; return the exit code.

    A table or CSV gets a ``# group N: KEY=value, ...`` line above each
    group's ``image`` column; JSON is ``{"groups": [{"values": {...}, "images": [...]}]}``.
    """
    from astropy.table import QTable

    from myraflib.utils import Fixer

    names = [key.strip().upper() for key in keys]
    if getattr(args, "format", "table") == "json":
        result = {"groups": [
            {"values": {name: Fixer.json_value(value) for name, value in zip(names, values, strict=True)},
             "images": images.labels()}
            for values, images in groups.items()]}
        print(json.dumps(result, indent=2))
        return 0
    for number, (values, images) in enumerate(groups.items(), start=1):
        shared = ", ".join(f"{name}={value!r}" for name, value in zip(names, values, strict=True))
        print(f"# group {number}: {shared} ({len(images)} image(s))")
        print_table(args, QTable({"image": images.labels()}))
    return 0


def _json_rows(table: Any) -> list[dict[str, Any]]:
    """Return ``table``'s rows as JSON objects; header values keep their own types (``30``, ``'V'``, ``True``)."""
    import numpy as np

    from myraflib.utils import Fixer

    plain = Fixer.plain_table(table)
    objects = {name for name in plain.colnames
               if name in table.colnames and getattr(table[name], "dtype", None) == object}
    result = []
    for index, row in enumerate(plain):
        item = {}
        for name in plain.colnames:
            if name in objects:
                missing = np.ma.getmaskarray(table[name])[index]
                item[name] = None if missing else Fixer.json_value(table[name][index])
            else:
                item[name] = Fixer.json_value(row[name])
        result.append(item)
    return result


def print_json(value: Any) -> int:
    """Print a plain value (settings, lists) as JSON; return the exit code."""
    print(json.dumps(value, indent=2, default=str))
    return 0
