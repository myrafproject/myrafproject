"""Geometry commands: ``bin``, ``crop``, ``rotate``, ``shift``, ``align``."""

from __future__ import annotations

import argparse
from typing import Any

from myrafcli import _common
from myraflib.choices import ALIGN_METHODS, BIN_METHODS


def register(subparsers: Any) -> None:
    """Add the geometry commands."""
    parser = _common.add_command(subparsers, "bin", run_bin, "Bin images, like IRAF blkavg.", covers=("bin",))
    _common.add_files(parser)
    parser.add_argument("--factor", type=int, nargs="+", required=True, metavar="N",
                        help="the bin factor, or two: along x, then along y")
    parser.add_argument("--method", choices=BIN_METHODS, default="average",
                        help="average or sum the binned pixels (default: average)")
    _common.add_output(parser)

    parser = _common.add_command(subparsers, "crop", run_crop, "Cut a rectangle out of images.", covers=("crop",))
    _common.add_files(parser)
    parser.add_argument("--x", type=int, required=True, help="column of the first pixel kept")
    parser.add_argument("--y", type=int, required=True, help="row of the first pixel kept")
    parser.add_argument("--width", type=int, required=True, help="width in pixels")
    parser.add_argument("--height", type=int, required=True, help="height in pixels")
    _common.add_origin(parser)
    _common.add_output(parser)

    parser = _common.add_command(subparsers, "rotate", run_rotate,
                                 "Rotate images counter-clockwise about their centre, like IRAF rotate.",
                                 covers=("rotate",))
    _common.add_files(parser)
    parser.add_argument("--degrees", "-d", type=float, required=True, help="the angle, counter-clockwise")
    _common.add_resampling(parser)
    _common.add_output(parser)

    parser = _common.add_command(subparsers, "shift", run_shift, "Shift images by pixels, like IRAF imshift.",
                                 covers=("shift",))
    _common.add_files(parser)
    parser.add_argument("--dx", type=float, default=0.0,
                        help="shift along x, in pixels; negative is left, e.g. --dx -200 (default: 0)")
    parser.add_argument("--dy", type=float, default=0.0,
                        help="shift along y, in pixels; negative is down (default: 0)")
    _common.add_resampling(parser)
    _common.add_output(parser)

    parser = _common.add_command(subparsers, "align", run_align,
                                 "Resample images onto a reference image's pixels, by their stars or their WCS.",
                                 covers=("align",))
    _common.add_files(parser)
    parser.add_argument("--reference", "-r", default="0", metavar="N|FILE",
                        help="the reference: a position among FILE (from 0) or an image file (default: 0, the first)")
    parser.add_argument("--method", choices=ALIGN_METHODS, default="stars",
                        help="match star patterns, or map through the WCS (both images plate solved; "
                             "default: stars)")
    _common.add_resampling(parser)
    _common.add_output(parser)


def _resampling(args: argparse.Namespace) -> dict[str, Any]:
    return {"interpolant": args.interpolant, "boundary": args.boundary, "constant": args.constant,
            "match_iraf": args.match_iraf}


def run_bin(args: argparse.Namespace) -> int:
    if len(args.factor) > 2:
        raise _common.UsageError("give one bin factor, or two (x and y)")
    factor: int | tuple[int, int] = args.factor[0] if len(args.factor) == 1 else (args.factor[0], args.factor[1])
    images = _common.load(args)
    return _common.write_images(args, images, lambda images, save_to: images.bin(
        factor, args.method, save_to=save_to))


def run_crop(args: argparse.Namespace) -> int:
    offset = 1 if args.one_based else 0
    images = _common.load(args)
    return _common.write_images(args, images, lambda images, save_to: images.crop(
         args.x - offset, args.y - offset, args.width, args.height, save_to=save_to))


def run_rotate(args: argparse.Namespace) -> int:
    images = _common.load(args)
    return _common.write_images(args, images, lambda images, save_to: images.rotate(
        args.degrees, **_resampling(args), save_to=save_to))


def run_shift(args: argparse.Namespace) -> int:
    if args.dx == 0 and args.dy == 0:
        raise _common.UsageError("give --dx or --dy (or both)")
    images = _common.load(args)
    return _common.write_images(args, images, lambda images, save_to: images.shift(
        args.dx, args.dy, **_resampling(args), save_to=save_to))


def run_align(args: argparse.Namespace) -> int:
    from myraflib.utils import Fixer

    reference: Any = Fixer.text_value(args.reference)
    if not isinstance(reference, int) or isinstance(reference, bool):
        reference = _common.open_image(args.reference)
    images = _common.load(args)
    return _common.write_images(args, images, lambda images, save_to: images.align(
        reference, args.method, **_resampling(args), save_to=save_to))
