"""Calibration commands: ``clean``, ``ccdproc``, ``combine``."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from myrafcli import _common
from myrafcli._complete import CLEAN_TYPES, COMBINE_KINDS, COMBINE_METHODS, FS_MODES, PSF_MODELS, REJECTIONS, SCALINGS


def register(subparsers: Any) -> None:
    """Add ``clean``, ``ccdproc`` and ``combine``."""
    parser = _common.add_command(subparsers, "clean", run_clean,
                                 "Remove cosmic rays with L.A.Cosmic (ccdproc cosmicray_lacosmic).",
                                 covers=("cosmic_clean",))
    _common.add_files(parser)
    parser.add_argument("--sigclip", type=float, default=4.5, help="detection limit, in sigma (default: 4.5)")
    parser.add_argument("--sigfrac", type=float, default=0.3,
                        help="detection limit for neighbouring pixels, as a fraction of --sigclip (default: 0.3)")
    parser.add_argument("--objlim", type=float, default=5.0,
                        help="contrast limit between a cosmic ray and a star (default: 5)")
    parser.add_argument("--gain", type=float, default=1.0, help="gain, electrons per ADU (default: 1)")
    parser.add_argument("--readnoise", type=float, default=6.5, help="read noise, electrons (default: 6.5)")
    parser.add_argument("--satlevel", type=float, default=65535.0, help="saturation level, electrons (default: 65535)")
    parser.add_argument("--niter", type=int, default=4, help="iterations (default: 4)")
    parser.add_argument("--sepmed", action=argparse.BooleanOptionalAction, default=True,
                        help="use the separable median filter (faster; default: yes)")
    parser.add_argument("--cleantype", choices=CLEAN_TYPES, default="meanmask",
                        help="how cleaned pixels are filled (default: meanmask)")
    parser.add_argument("--fsmode", choices=FS_MODES, default="median",
                        help="how the fine structure image is made (default: median)")
    parser.add_argument("--psfmodel", choices=PSF_MODELS, default="gauss",
                        help="PSF model for --fsmode convolve (default: gauss)")
    parser.add_argument("--psffwhm", type=float, default=2.5, help="PSF FWHM in pixels (default: 2.5)")
    parser.add_argument("--psfsize", type=int, default=7, help="PSF kernel size in pixels, odd (default: 7)")
    parser.add_argument("--psfk", metavar="FILE",
                        help="a PSF kernel for --fsmode convolve: a .npy file or a text file of numbers "
                             "(replaces --psfmodel)")
    parser.add_argument("--psfbeta", type=float, default=4.765, help="Moffat beta (default: 4.765)")
    parser.add_argument("--gain-apply", action=argparse.BooleanOptionalAction, default=True,
                        help="return the image in electrons, multiplied by --gain (default: yes)")
    _common.add_output(parser)

    parser = _common.add_command(subparsers, "ccdproc", run_ccdproc,
                                 "Apply zero (bias), dark and flat corrections, like IRAF ccdproc.",
                                 covers=("ccdproc", "zero_correction", "dark_correction", "flat_correction"))
    _common.add_files(parser)
    parser.add_argument("--zero", metavar="FILE", help="the master zero (bias)")
    parser.add_argument("--dark", metavar="FILE", help="the master dark")
    parser.add_argument("--flat", metavar="FILE", help="the master flat")
    parser.add_argument("--exposure", default="auto",
                        help="how the dark is scaled: auto (DARKTIME, else EXPTIME), a keyword, or none "
                             "(default: auto)")
    parser.add_argument("--force", action="store_true", help="apply a correction the images already had")
    _common.add_output(parser)

    parser = _common.add_command(
        subparsers, "combine", run_combine,
        "Combine images into one, like IRAF imcombine, zerocombine, darkcombine and flatcombine.",
        covers=("combine", "zero_combine", "dark_combine", "flat_combine"))
    _common.add_files(parser)
    parser.add_argument("--kind", choices=COMBINE_KINDS, default="plain",
                        help="IRAF's presets: zero, dark, flat, or plain imcombine (default: plain); "
                             "the options below change the preset")
    parser.add_argument("--method", choices=COMBINE_METHODS, help="how pixels are combined")
    parser.add_argument("--reject", choices=REJECTIONS, help="which pixels are rejected first")
    parser.add_argument("--scale", choices=SCALINGS, help="how images are scaled first")
    parser.add_argument("--nlow", type=int, help="minmax: lowest values rejected")
    parser.add_argument("--nhigh", type=int, help="minmax: highest values rejected")
    parser.add_argument("--nkeep", type=int, help="the fewest values kept")
    parser.add_argument("--lsigma", type=float, help="lower clipping limit, in sigma")
    parser.add_argument("--hsigma", type=float, help="upper clipping limit, in sigma")
    parser.add_argument("--blank", type=float, help="the value of pixels with nothing left")
    parser.add_argument("--minreplace", type=float, metavar="VALUE",
                        help="--kind flat: raise lower pixels to this value first, so that no image is divided by 0 "
                             "(default: 1); flats with a median below 10 times this are left as they are")
    parser.add_argument("--exposure-key", dest="exposure", metavar="KEY",
                        help="the exposure keyword for --scale exposure (default: EXPTIME)")
    parser.add_argument("--output", required=True, metavar="FILE", help="the combined image")
    parser.add_argument("--overwrite", action="store_true", help="replace the file if it exists")


def run_clean(args: argparse.Namespace) -> int:
    from myraflib._calibration import read_kernel

    psfk = read_kernel(args.psfk) if args.psfk else None
    images = _common.load(args)
    options = {name: getattr(args, name) for name in (
        "sigclip", "sigfrac", "objlim", "gain", "readnoise", "satlevel", "niter", "sepmed", "cleantype", "fsmode",
        "psfmodel", "psffwhm", "psfsize", "psfbeta", "gain_apply")}
    return _common.write_images(args, images, lambda images, save_to: images.cosmic_clean(
        **options, psfk=psfk, save_to=save_to))


def run_ccdproc(args: argparse.Namespace) -> int:
    if not (args.zero or args.dark or args.flat):
        raise _common.UsageError("give at least one of --zero, --dark or --flat")
    zero = _common.open_image(args.zero) if args.zero else None
    dark = _common.open_image(args.dark) if args.dark else None
    flat = _common.open_image(args.flat) if args.flat else None
    exposure = None if args.exposure.lower() == "none" else args.exposure
    images = _common.load(args)
    return _common.write_images(args, images, lambda images, save_to: images.ccdproc(
        zero, dark, flat, exposure=exposure, force=args.force, save_to=save_to))


def run_combine(args: argparse.Namespace) -> int:
    from myraflib._calibration import COMBINE

    options = {name: getattr(args, name) for name in COMBINE if getattr(args, name) is not None}
    if args.minreplace is not None:
        if args.kind != "flat":
            raise _common.UsageError("--minreplace is for --kind flat only")
        options["minreplace"] = args.minreplace
    images = _common.load(args)
    output = Path(args.output).expanduser()
    combine = images.combine if args.kind == "plain" else getattr(images, f"{args.kind}_combine")
    combine(output, overwrite=args.overwrite, **options)
    _common.note(args, f"wrote {output}")
    return 0
