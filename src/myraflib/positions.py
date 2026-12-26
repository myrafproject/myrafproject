"""Positions in images and on the sky, for programs that show or read them.

``Fits.pixels_to_skys`` and ``Fits.skys_to_pixels`` answer with tables. The functions here are for a
program that has a header or a WCS and needs one position at once, as an image window does when the
mouse moves over it. Pixels count from 0, and sky positions are RA and Dec in ICRS, whatever system
the WCS has.

>>> from myraflib import Fits
>>> from myraflib.positions import celestial_wcs, ra_dec
>>> wcs = celestial_wcs(Fits.sample().pure_header())
>>> sky = ra_dec(wcs, 10, 20)
>>> print(f"{sky.ra.deg:.4f} {sky.dec.deg:.4f}")
85.3969 -2.5776
"""

from myraflib._astrometry import parse_coords, table_positions
from myraflib._photometry import nearest_star
from myraflib._sky import celestial_wcs, ra_dec, to_pixels, to_sky

__all__ = ["parse_coords", "table_positions", "celestial_wcs", "ra_dec", "to_sky", "to_pixels", "nearest_star"]
