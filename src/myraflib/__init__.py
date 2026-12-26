from .fits import Fits
from .fitsarray import FitsArray

# The only place with the version: pyproject.toml and source/conf.py read it here.
__version__ = "3.2.0.dev0"
__author__ = "Mohammad Niaei, Yücel Kılıç"
__all__ = ["Fits", "FitsArray"]
__license__ = "GNU/GPL V3"
