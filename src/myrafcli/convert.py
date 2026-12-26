"""Making FITS files from other files: ``from-image``, ``from-video``, ``from-cube``."""

from __future__ import annotations

import argparse
from typing import Any

from myrafcli import _common


def register(subparsers: Any) -> None:
    """Add ``from-image``, ``from-video`` and ``from-cube``."""
    parser = _common.add_command(subparsers, "from-image", run_from_image,
                                 "Turn pictures (PNG, JPEG, TIFF...) into grey FITS images.",
                                 covers=("from_image", "from_images"))
    _common.add_files(parser, help="picture files: paths or patterns")
    _common.add_output(parser, required=True)

    parser = _common.add_command(subparsers, "from-video", run_from_video,
                                 "Turn every frame of a video into a grey FITS image, with frame times.",
                                 covers=("from_video",))
    parser.add_argument("file", help="the video file")
    _common.add_run(parser)
    parser.add_argument("--start-time", metavar="TIME",
                        help="the first frame's time, an ISO date or a JD (default: the date stored in the video, "
                             "else the file's modification time)")
    _common.add_output(parser, required=True)

    parser = _common.add_command(subparsers, "from-cube", run_from_cube,
                                 "Split a FITS cube into one image per plane, each with its own time or wavelength.",
                                 covers=("from_cube",))
    parser.add_argument("file", help="the FITS cube")
    _common.add_run(parser)
    parser.add_argument("--hdu", help="the extension holding the cube, a number or a name (default: the first cube)")
    parser.add_argument("--step", type=float, metavar="SECONDS",
                        help="the time from one plane to the next (default: what the header says)")
    parser.add_argument("--start-time", metavar="TIME",
                        help="the first plane's time, an ISO date or a JD (default: what the header says)")
    _common.add_output(parser, required=True)


def run_from_image(args: argparse.Namespace) -> int:
    import glob
    from pathlib import Path

    from myraflib.fitsarray import FitsArray

    paths = [Path(path) for pattern in args.file
             for path in sorted(glob.glob(str(Path(pattern).expanduser()), recursive=True)) if Path(path).is_file()]
    if not paths:
        raise FileNotFoundError(f"no file matches {' '.join(args.file)!r}")
    saved = FitsArray.from_images(paths, progress=_common.progress(args), workers=args.workers,
                                  save_to=args.output_dir, overwrite=args.overwrite)
    _common.note(args, f"wrote {len(saved)} image(s) to {args.output_dir}")
    return 0


def run_from_video(args: argparse.Namespace) -> int:
    from myraflib.fitsarray import FitsArray
    from myraflib.utils import Fixer

    start = None if args.start_time is None else Fixer.text_value(args.start_time)
    saved = FitsArray.from_video(args.file, start_time=start, progress=_common.progress(args), workers=args.workers,
                                 save_to=args.output_dir, overwrite=args.overwrite)
    _common.note(args, f"wrote {len(saved)} frame(s) to {args.output_dir}")
    return 0


def run_from_cube(args: argparse.Namespace) -> int:
    from myraflib.fitsarray import FitsArray
    from myraflib.utils import Fixer

    hdu = None if args.hdu is None else Fixer.text_value(args.hdu)
    start = None if args.start_time is None else Fixer.text_value(args.start_time)
    saved = FitsArray.from_cube(args.file, hdu=hdu, step=args.step, start_time=start,
                                progress=_common.progress(args), workers=args.workers, save_to=args.output_dir,
                                overwrite=args.overwrite)
    _common.note(args, f"wrote {len(saved)} plane(s) to {args.output_dir}")
    return 0
