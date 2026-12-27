"""Files: their names, what they hold, and how to replace them safely.

``Fits`` and ``FitsArray`` read and write images. The functions here are for a program that shows what
is in a file before it reads it, or which files a command will write, as the forms of the window do.

>>> from myraflib.files import file_and_hdu, frame_names
>>> frame_names("night.mp4", 2)
['night_00000.fits', 'night_00001.fits']
>>> file_and_hdu("mosaic.fits[2]", None)[1]
2
"""

from myraflib._calibration import read_kernel
from myraflib._convert import output_file
from myraflib._extensions import file_and_hdu
from myraflib._output import file_stem, frame_names, picture_names, single_names
from myraflib._planes import Planes
from myraflib._readers import (
    AdvInfo, Cube, adv_info, cubes, date_obs, is_adv, parse_start, planes_of, video_info, video_start,
)
from myraflib._writing import replacing
from myraflib.fitsarray import replace_files

__all__ = [
    "file_stem", "file_and_hdu", "output_file", "frame_names", "picture_names", "single_names",
    "video_info", "video_start", "parse_start", "date_obs", "is_adv", "adv_info", "AdvInfo", "cubes", "Cube",
    "planes_of", "Planes", "read_kernel", "replacing", "replace_files",
]
