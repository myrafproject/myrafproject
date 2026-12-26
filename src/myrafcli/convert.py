"""Making FITS files from other files (``from-image``, ``from-video``, ``from-cube``, ``from-adv``), and ``convert``."""

from __future__ import annotations

import argparse
from typing import Any

from myrafcli import _common
from myraflib.choices import FILE_KINDS


def register(subparsers: Any) -> None:
    """Add ``from-image``, ``from-video``, ``from-cube``, ``from-adv`` and ``convert``."""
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

    parser = _common.add_command(subparsers, "from-adv", run_from_adv,
                                 "Turn every frame of an ADV file (Astronomical Digital Video) into a FITS image.",
                                 covers=("from_adv",))
    parser.add_argument("file", help="the ADV file")
    _common.add_run(parser)
    parser.add_argument("--calibration", action="store_true",
                        help="the frames that the file has for the calibration, instead of the main ones")
    _common.add_output(parser, required=True)

    parser = _common.add_command(subparsers, "convert", run_convert,
                                 "Write images as another kind of file: one FITS file, a cube, a video or ADV.",
                                 covers=("save",))
    _common.add_files(parser)
    parser.add_argument("--to", required=True, choices=tuple(FILE_KINDS),
                        help="single: one FITS file for each image; multi: one FITS file with all images; cube: a FITS "
                             "cube; mp4, gif: a video; adv: Astronomical Digital Video")
    parser.add_argument("--output", required=True, metavar="PATH",
                        help="the file to write; for --to single the folder for the files")
    parser.add_argument("--overwrite", action="store_true", help="replace files that exist")
    parser.add_argument("--limits", nargs=2, type=float, metavar=("LOW", "HIGH"),
                        help="the values that are black and white in mp4 and gif (default: from the first image)")
    parser.add_argument("--fps", type=float, metavar="N", help="frames per second of mp4 and gif (default: 10)")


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


def run_from_adv(args: argparse.Namespace) -> int:
    from myraflib.fitsarray import FitsArray

    saved = FitsArray.from_adv(args.file, calibration=args.calibration, progress=_common.progress(args),
                               workers=args.workers, save_to=args.output_dir, overwrite=args.overwrite)
    _common.note(args, f"wrote {len(saved)} frame(s) to {args.output_dir}")
    return 0


def run_convert(args: argparse.Namespace) -> int:
    from pathlib import Path

    options: dict[str, Any] = {}
    for name in ("limits", "fps"):
        if (value := getattr(args, name)) is not None:
            if args.to not in ("mp4", "gif"):
                raise _common.UsageError(f"--{name} is for --to mp4 and --to gif only")
            options[name] = tuple(value) if name == "limits" else value
    images = _common.load(args)
    written = images.save(Path(args.output).expanduser(), overwrite=args.overwrite, save_as=args.to, **options)
    file = written if isinstance(written, Path) else written[0].path  # it may have got its ending only now
    _common.note(args, f"wrote {len(images)} image(s) to {args.output if args.to == 'single' else file}")
    return 0
