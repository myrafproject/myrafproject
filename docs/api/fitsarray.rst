FitsArray: many images
======================

.. currentmodule:: myraflib

.. autoclass:: FitsArray

Making one
----------

.. autosummary::
   :toctree: generated

   FitsArray.from_pattern
   FitsArray.from_paths
   FitsArray.from_images
   FitsArray.from_video
   FitsArray.from_cube
   FitsArray.from_adv
   FitsArray.restore

The images in it
----------------

``len(images)`` counts them and ``for image in images`` goes through them. ``images[0]`` is a :class:`Fits`;
``images[1:4]``, ``images[[0, 5]]`` and ``images[["/data/m51.fits"]]``, a list of labels, are a :class:`FitsArray`,
and so is ``images[images.imstat()["mean"] > 9000]``, a mask with True or False for each image.

.. autosummary::
   :toctree: generated

   FitsArray.files
   FitsArray.labels
   FitsArray.append
   FitsArray.merge
   FitsArray.group_by
   FitsArray.estimate_bytes

Looking at them
---------------

.. autosummary::
   :toctree: generated

   FitsArray.data
   FitsArray.value
   FitsArray.imstat
   FitsArray.ccd
   FitsArray.show
   FitsArray.coordinate_picker

Saving
------

.. autosummary::
   :toctree: generated

   FitsArray.save

Header
------

.. autosummary::
   :toctree: generated

   FitsArray.header
   FitsArray.hselect
   FitsArray.hedit
   FitsArray.pure_header
   FitsArray.history

Arithmetic
----------

.. autosummary::
   :toctree: generated

   FitsArray.imarith

The operators ``+``, ``-``, ``*``, ``/`` and ``**`` take the same numbers, arrays and images, on either side. They
return new images and change nothing.

Moving and resizing
-------------------

.. autosummary::
   :toctree: generated

   FitsArray.crop
   FitsArray.bin
   FitsArray.shift
   FitsArray.rotate
   FitsArray.align

Combining
---------

.. autosummary::
   :toctree: generated

   FitsArray.combine
   FitsArray.zero_combine
   FitsArray.dark_combine
   FitsArray.flat_combine

Calibration
-----------

.. autosummary::
   :toctree: generated

   FitsArray.ccdproc
   FitsArray.zero_correction
   FitsArray.dark_correction
   FitsArray.flat_correction
   FitsArray.cosmic_clean

Sky background, sources and stars
---------------------------------

.. autosummary::
   :toctree: generated

   FitsArray.background
   FitsArray.background_level
   FitsArray.background_map
   FitsArray.extract
   FitsArray.daofind

Photometry
----------

.. autosummary::
   :toctree: generated

   FitsArray.photometry

Sky positions
-------------

.. autosummary::
   :toctree: generated

   FitsArray.pixels_to_skys
   FitsArray.skys_to_pixels
   FitsArray.map_to_sky
   FitsArray.solve_field

Times
-----

.. autosummary::
   :toctree: generated

   FitsArray.timing
   FitsArray.set_timing
   FitsArray.shift_time
