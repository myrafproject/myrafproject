"""Settings and observatories: ``config`` and ``observatory`` (the same store as the GUI's)."""

from __future__ import annotations

import argparse
from typing import Any

from myrafcli import _common
from myrafcli._complete import attach, observatories, own_observatories, settings_keys


def register(subparsers: Any) -> None:
    """Add ``config`` and ``observatory``."""
    parser = _common.add_command(subparsers, "config", run_config,
                                 "Show or change MYRaf's settings (shared with the GUI).")
    actions = parser.add_subparsers(title="actions", metavar="ACTION", dest="action", required=True)
    show = actions.add_parser("show", help="print every setting, but of your API key only that it is set")
    _common.add_format(show)
    attach(actions.add_parser("get", help="print one setting").add_argument("key", help="a setting key"),
           settings_keys)
    change = actions.add_parser("set", help="change one setting")
    attach(change.add_argument("key", help="a setting key"), settings_keys)
    change.add_argument("value", help="the new value (true/false, numbers and text are converted)")
    reset = actions.add_parser("reset", help="put one setting, or all of them, back to the default")
    attach(reset.add_argument("key", nargs="?", help="a setting key (default: every setting)"), settings_keys)
    actions.add_parser("path", help="print the folder the settings are stored in")

    parser = _common.add_command(subparsers, "observatory", run_observatory,
                                 "List, add or remove observatories (used by 'myraf hcalc timing --location').")
    actions = parser.add_subparsers(title="actions", metavar="ACTION", dest="action", required=True)
    listing = actions.add_parser("list", help="list your observatories, then astropy's sites")
    listing.add_argument("--own", action="store_true", help="only your own observatories")
    show = actions.add_parser("show", help="print an observatory's place")
    attach(show.add_argument("name", help="the observatory"), observatories)
    _common.add_format(show)
    add = actions.add_parser("add", help="add or update one of your observatories")
    add.add_argument("name", help="its name")
    add.add_argument("--lat", type=float, required=True, help="latitude in degrees")
    add.add_argument("--lon", type=float, required=True, help="longitude in degrees, east-positive")
    add.add_argument("--height", type=float, default=0.0, help="height in metres (default: 0)")
    remove = actions.add_parser("remove", help="remove one of your observatories")
    attach(remove.add_argument("name", help="the observatory"), own_observatories)


def run_config(args: argparse.Namespace) -> int:
    from myraflib.config import SECRETS, config

    if args.action == "show":
        settings = {key: "(set)" if key in SECRETS and value else value for key, value in config.values().items()}
        if args.format == "json":
            return _common.print_json(settings)
        from astropy.table import QTable

        table = QTable(rows=[(key, str(value)) for key, value in settings.items()], names=("key", "value"),
                       dtype=(str, str))
        return _common.print_table(args, table)
    if args.action == "get":
        return _common.print_json(config.get(args.key))
    if args.action == "set":
        return _common.print_json(config.set(args.key, args.value))
    if args.action == "reset":
        config.reset(args.key)
        return 0
    print(config.folder)
    return 0


def run_observatory(args: argparse.Namespace) -> int:
    from myraflib.config import config

    if args.action == "list":
        for name in config.own_observatories() if args.own else config.observatories():
            print(name)
        return 0
    if args.action == "show":
        from astropy.table import QTable

        place = config.observatory(args.name).geodetic
        table = QTable({"name": [args.name], "lat": [place.lat.deg], "lon": [place.lon.deg],
                        "height": [place.height.to_value("m")]})
        return _common.print_table(args, table)
    if args.action == "add":
        config.add_observatory(args.name, args.lat, args.lon, args.height)
        return 0
    config.remove_observatory(args.name)
    return 0
