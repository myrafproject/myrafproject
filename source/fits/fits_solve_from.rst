.. _fits_solve_from:

solve_from
==========

Solves the field with a solved image of the same field, without Astrometry.net.

------------

.. method:: Fits.solve_from(solved: Fits, output=None, max_control_points=50, min_area=5, override=False) -> Self

    Matches the stars of the two images and moves the WCS of ``solved`` to where they are on this image.

    **Parameters**

        ``solved`` : ``Fits``
            An image with a WCS.

        ``output`` : ``str``, optional
            New path to save the solved FITS file.

        ``max_control_points`` : ``int``, optional, default=50
            The maximum number of stars to find the transformation with.

        ``min_area`` : ``int``, optional, default=5
            Minimum number of connected pixels to be considered a star.

        ``override`` : ``bool``, optional, default=False
            If ``True``, will overwrite the output path if a file already exists.

    **Returns**

        ``Fits``
            A ``Fits`` object of the solved field image.

    **Raises**

        ``Unsolvable``
            If ``solved`` has no WCS, or not the same stars.


------------

Example:
________

.. code-block:: python

    from myraflib import Fits

    solved = Fits.from_path("first.fits").solve_field("MY-API-KEY")
    second = Fits.from_path("second.fits").solve_from(solved)
