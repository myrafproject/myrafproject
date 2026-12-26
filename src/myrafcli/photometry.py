"""The ``phot`` command: aperture photometry, like IRAF phot, with star tracking."""

from __future__ import annotations

import argparse
from typing import Any

from myrafcli import _common
from myrafcli._complete import attach, header_keys
from myraflib.choices import BACKENDS, CENTER_ALGORITHMS, SKY_ALGORITHMS


def register(subparsers: Any) -> None:
    """Add ``phot``."""
    parser = _common.add_command(
        subparsers, "phot", run_phot,
        "Aperture photometry, like IRAF phot. Give the stars' positions, or --track to follow the stars of a "
        "reference image through every frame.",
        covers=("photometry",))
    _common.add_files(parser)
    _common.add_positions(parser)
    parser.add_argument("--apertures", "-a", type=float, nargs="+", action="extend", metavar="R",
                        help="aperture radii in pixels (default: 3; -a 3 5 or -a 3 -a 5)")
    parser.add_argument("--annulus", type=float, default=10.0, help="sky annulus inner radius (default: 10)")
    parser.add_argument("--dannulus", type=float, default=10.0, help="sky annulus width (default: 10)")
    parser.add_argument("--zmag", type=float, default=25.0, help="magnitude zero point (default: 25)")
    attach(parser.add_argument("--itime", default="1",
                               help="exposure time, a number or a header keyword such as EXPTIME (default: 1)"),
           header_keys)
    attach(parser.add_argument("--epadu", default="1",
                               help="gain, electrons per ADU: a number or a header keyword (default: 1)"),
           header_keys)
    parser.add_argument("--readnoise", type=float, default=0.0,
                        help="read noise, recorded only: as in IRAF phot for stars it does not change the errors "
                             "(default: 0)")
    parser.add_argument("--calgorithm", choices=CENTER_ALGORITHMS,
                        help="centering (default: none, or centroid with --track)")
    parser.add_argument("--cbox", type=float, default=5.0, help="centering box width (default: 5)")
    parser.add_argument("--salgorithm", choices=SKY_ALGORITHMS, default="mode",
                        help="sky fitting (default: mode)")
    attach(parser.add_argument("--headers", nargs="+", action="extend", metavar="KEY",
                               help="header keywords to add as columns (named KEY_hea)"), header_keys)
    parser.add_argument("--fwhm-gauss", action=argparse.BooleanOptionalAction, default=False,
                        help="also fit a 2-D Gaussian FWHM per star (slow; default: no)")
    parser.add_argument("--backend", choices=BACKENDS, default="photutils",
                        help="the photometry method (default: photutils)")
    parser.add_argument("--track", action="store_true",
                        help="positions are on the reference: every frame is matched to it, so frames need not "
                             "be aligned; without positions, the reference's clean sources are tracked")
    parser.add_argument("--reference", "-r", default="0", metavar="N|FILE",
                        help="with --track, the reference: a position among FILE (from 0) or an image file "
                             "(default: 0)")
    _common.add_format(parser)


def run_phot(args: argparse.Namespace) -> int:
    from myraflib.utils import Fixer

    sources = _common.positions(args, required=not args.track)
    if not args.track and args.reference != "0":
        raise _common.UsageError("--reference needs --track")
    reference: Any = Fixer.text_value(args.reference)
    if not isinstance(reference, int) or isinstance(reference, bool):
        reference = _common.open_image(args.reference)
    images = _common.load(args)
    table = images.photometry(
        sources, apertures=args.apertures or [3.0], annulus=args.annulus, dannulus=args.dannulus, zmag=args.zmag,
        itime=Fixer.text_value(args.itime), epadu=Fixer.text_value(args.epadu), readnoise=args.readnoise,
        calgorithm=args.calgorithm, cbox=args.cbox, salgorithm=args.salgorithm, headers=args.headers,
        fwhm_gauss=args.fwhm_gauss, track=args.track, reference=reference)
    return _common.print_table(args, table)
