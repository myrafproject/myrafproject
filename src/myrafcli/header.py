"""Header commands: ``header``, ``hedit``, ``hselect``, ``group``, ``history``, ``hcalc``."""

from __future__ import annotations

import argparse
from typing import Any

from myrafcli import _common
from myrafcli._complete import attach, header_keys, observatories
from myraflib.choices import AIRMASS_TYPES


def register(subparsers: Any) -> None:
    """Add the header commands."""
    parser = _common.add_command(subparsers, "header", run_header, "Print the headers of FITS files.",
                                 covers=("header", "pure_header"))
    _common.add_files(parser)
    _common.add_format(parser)
    parser.add_argument("--cards", action="store_true",
                        help="print each header as its FITS cards instead of a table")

    parser = _common.add_command(subparsers, "hedit", run_hedit,
                                 "Set or delete header keywords, like IRAF hedit: in the files themselves, or in "
                                 "copies with --output-dir.",
                                 covers=("hedit",))
    _common.add_files(parser)
    attach(parser.add_argument("--key", "-k", action="append", required=True, metavar="KEY",
                               help="the keyword to set or delete (repeat for more)"), header_keys)
    parser.add_argument("--value", "-v", action="append", metavar="VALUE",
                        help="its value, one per --key: numbers and true/false are stored as such, the rest as text")
    parser.add_argument("--comment", "-c", action="append", metavar="TEXT", help="its comment, one per --key")
    parser.add_argument("--delete", action="store_true", help="delete the keywords instead of setting them")
    parser.add_argument("--value-is-key", action="store_true",
                        help="each --value names a keyword whose value is copied, like IRAF's (keyword)")
    _common.add_output(parser)

    parser = _common.add_command(subparsers, "hselect", run_hselect,
                                 "Print chosen header keywords of FITS files, like IRAF hselect.",
                                 covers=("hselect",))
    _common.add_files(parser)
    attach(parser.add_argument("--keys", "-k", nargs="+", action="extend", required=True, metavar="KEY",
                               help="the keywords (-k A B or -k A -k B)"), header_keys)
    _common.add_format(parser)

    parser = _common.add_command(subparsers, "group", run_group,
                                 "Group FITS files by the values of header keywords (e.g. FILTER).",
                                 covers=("group_by",))
    _common.add_files(parser)
    attach(parser.add_argument("--keys", "-k", nargs="+", action="extend", required=True, metavar="KEY",
                               help="the keywords to group by (-k A B or -k A -k B)"), header_keys)
    _common.add_format(parser)

    parser = _common.add_command(subparsers, "history", run_history, "Print the operations recorded in headers.",
                                 covers=("history",))
    _common.add_files(parser)
    parser.add_argument("--all", action="store_true", help="every HISTORY card, not only MYRaf's entries")
    _common.add_format(parser)

    parser = _common.add_command(subparsers, "hcalc", run_hcalc,
                                 "Header calculator: shift times, or compute JD, HJD, BJD and airmass.",
                                 covers=("shift_time", "timing", "set_timing"))
    actions = parser.add_subparsers(title="calculations", metavar="CALCULATION", required=True)
    shift = actions.add_parser("shift", help="move a header time by an amount, into a new keyword",
                               description="Move a header time by an amount and write it to a keyword.")
    shift.set_defaults(calculation="shift")
    _common.add_files(shift)
    shift.add_argument("--amount", type=float, required=True, help="how much to move the time (negative: back)")
    shift.add_argument("--unit", default="s",
                       help="an astropy time unit (s, min, h, d, ...) or month/year for calendar steps (default: s)")
    attach(shift.add_argument("--key", default="DATE-OBS", help="the keyword holding the time (default: DATE-OBS)"),
           header_keys)
    shift.add_argument("--output-key", default="MY-DATE",
                       help="the keyword to write (default: MY-DATE; the same as --key replaces the time)")
    _common.add_output(shift)

    timing = actions.add_parser("timing", help="compute JD, HJD, BJD, airmass and altitude",
                                description="Compute JD (UTC), HJD (UTC), BJD (TDB), airmass (IRAF setairmass) "
                                            "and altitude, write them to the headers (of the files themselves, "
                                            "or of copies with --output-dir) and print them; --dry-run only "
                                            "prints them.")
    timing.set_defaults(calculation="timing")
    _common.add_files(timing)
    timing.add_argument("--target", help="a header keyword, 'RA DEC' or an object name looked up online "
                                         "(default: RA/DEC or OBJECT from the header)")
    place = timing.add_mutually_exclusive_group()
    attach(place.add_argument("--location", help="an observatory name, or a header keyword holding one "
                                                 "(default: OBSGEO/SITELAT keywords)"), observatories)
    place.add_argument("--site", nargs=3, type=float, metavar=("LAT", "LON", "HEIGHT"),
                       help="the observatory's latitude and east longitude in degrees, height in metres")
    attach(timing.add_argument("--time", default="mid",
                               help="'mid' for mid-exposure, or the header keyword holding the time (default: mid)"),
           header_keys)
    timing.add_argument("--exposure", default="EXPTIME",
                        help="exposure in seconds or the keyword holding it (default: EXPTIME)")
    timing.add_argument("--west-longitude", action=argparse.BooleanOptionalAction, default=False,
                        help="read SITELONG/LONG-OBS as west-positive (default: no)")
    timing.add_argument("--airmass", choices=AIRMASS_TYPES, default="effective",
                        help="which airmass over the exposure (default: effective, IRAF's)")
    timing.add_argument("--scale", type=float, default=750.0,
                        help="IRAF's atmospheric scale height (default: 750)")
    timing.add_argument("--sec-z", action="store_true", help="plain sec z instead of IRAF's formula")
    timing.add_argument("--iraf-keys", action="store_true",
                        help="write IRAF's JD, HJD and AIRMASS keywords instead of MY-*")
    timing.add_argument("--dry-run", action="store_true", help="only print the values; change no file")
    _common.add_output(timing)
    _common.add_format(timing)


def run_header(args: argparse.Namespace) -> int:
    images = _common.load(args)
    if args.cards:
        for label, card_header in zip(images.labels(), images.pure_header(), strict=True):
            print(f"# {label}")
            print(card_header.tostring(sep="\n", endcard=False, padding=False).rstrip())
        return 0
    return _common.print_table(args, images.header())


def run_hedit(args: argparse.Namespace) -> int:
    from myraflib.utils import Fixer

    keys = args.key
    if args.delete:
        if args.value:
            raise _common.UsageError("--delete takes no --value")
        values = None
    else:
        if not args.value or len(args.value) != len(keys):
            raise _common.UsageError("give one --value for each --key (or --delete)")
        values = args.value if args.value_is_key else [Fixer.text_value(value) for value in args.value]
    comments = args.comment
    if comments is not None and len(comments) != len(keys):
        raise _common.UsageError("give one --comment for each --key")
    images = _common.load(args)
    return _common.write_images(args, images, lambda images, save_to: images.hedit(
        keys, values, comments, delete=args.delete, value_is_key=args.value_is_key, save_to=save_to))


def run_hselect(args: argparse.Namespace) -> int:
    return _common.print_table(args, _common.load(args).hselect(args.keys))


def run_group(args: argparse.Namespace) -> int:
    return _common.print_groups(args, args.keys, _common.load(args).group_by(args.keys))


def run_history(args: argparse.Namespace) -> int:
    return _common.print_table(args, _common.load(args).history(myraf_only=not args.all))


def run_hcalc(args: argparse.Namespace) -> int:
    images = _common.load(args)
    if args.calculation == "shift":
        return _common.write_images(args, images, lambda images, save_to: images.shift_time(
            args.amount, args.unit, key=args.key, output_key=args.output_key, save_to=save_to))
    from myraflib.utils import Fixer

    location = tuple(args.site) if args.site else args.location
    exposure = Fixer.text_value(args.exposure)
    scale = None if args.sec_z else args.scale
    options = {"target": args.target, "location": location, "time": args.time, "exposure": exposure,
               "west_longitude": args.west_longitude, "airmass": args.airmass, "scale": scale}
    if args.dry_run and (args.output_dir or args.overwrite or args.iraf_keys):
        raise _common.UsageError("--dry-run changes no file: it takes no --output-dir, --overwrite or --iraf-keys")
    from myraflib.tables import timing_table

    values = images.timing(**options)
    if not args.dry_run:
        _common.write_images(args, images, lambda images, save_to: images.set_timing(
            **options, iraf_keys=args.iraf_keys, values=values, save_to=save_to))
    return _common.print_table(args, timing_table(images.labels(), values, args.iraf_keys))
