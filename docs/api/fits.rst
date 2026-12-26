Fits: one image
===============

.. currentmodule:: myraflib

.. autoclass:: Fits()

Making one
----------

.. autosummary::
   :toctree: generated

   Fits.from_path
   Fits.from_data_header
   Fits.from_image
   Fits.sample

Looking at it
-------------

.. autosummary::
   :toctree: generated

   Fits.path
   Fits.label
   Fits.hdu
   Fits.data
   Fits.value
   Fits.imstat
   Fits.ccd
   Fits.show
   Fits.coordinate_picker

Saving
------

.. autosummary::
   :toctree: generated

   Fits.save

Header
------

.. autosummary::
   :toctree: generated

   Fits.header
   Fits.hselect
   Fits.hedit
   Fits.pure_header
   Fits.history

Arithmetic
----------

.. autosummary::
   :toctree: generated

   Fits.imarith

The operators ``+``, ``-``, ``*``, ``/`` and ``**`` take the same numbers, arrays and images, on either side. They
return a new image in memory and change nothing.

Moving and resizing
-------------------

.. autosummary::
   :toctree: generated

   Fits.crop
   Fits.bin
   Fits.shift
   Fits.rotate
   Fits.align

Calibration
-----------

.. autosummary::
   :toctree: generated

   Fits.ccdproc
   Fits.zero_correction
   Fits.dark_correction
   Fits.flat_correction
   Fits.cosmic_clean

The master frames are made by :meth:`FitsArray.zero_combine`, :meth:`FitsArray.dark_combine` and
:meth:`FitsArray.flat_combine`.

Sky background, sources and stars
---------------------------------

.. autosummary::
   :toctree: generated

   Fits.background
   Fits.background_level
   Fits.background_map
   Fits.extract
   Fits.daofind

Photometry
----------

.. autosummary::
   :toctree: generated

   Fits.photometry

Sky positions
-------------

.. autosummary::
   :toctree: generated

   Fits.pixels_to_skys
   Fits.skys_to_pixels
   Fits.map_to_sky
   Fits.solve_field

Times
-----

.. autosummary::
   :toctree: generated

   Fits.timing
   Fits.set_timing
   Fits.shift_time
