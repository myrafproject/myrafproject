myraf from-cube
===============

..
   The files of the examples:

   >>> import numpy as np
   >>> from astropy.io import fits
   >>> cube = fits.PrimaryHDU(np.zeros((3, 40, 60), dtype=np.int16))
   >>> cube.header["DATE-OBS"], cube.header["EXPTIME"], cube.header["KCT"] = "2026-12-01T20:00:00", 0.4, 0.5
   >>> cube.writeto("kinetics.fits")
   >>> fits.PrimaryHDU(np.zeros((3, 40, 60), dtype=np.int16)).writeto("bare.fits")

.. command:: from-cube

Examples
--------

.. code-block:: console

   $ myraf from-cube kinetics.fits --output-dir planes
   wrote 3 plane(s) to planes

It makes ``planes/kinetics_00000.fits`` and so on, one for each plane, with the header of the cube. Each has its own time:

.. code-block:: console

   $ myraf hselect "planes/*.fits" --keys DATE-OBS
                 image                 key             value                   comment
   -------------------------------- -------- ----------------------- --------------------------
   /data/planes/kinetics_00000.fits DATE-OBS 2026-12-01T20:00:00.000 start of the plane (MYRaf)
   /data/planes/kinetics_00001.fits DATE-OBS 2026-12-01T20:00:00.500 start of the plane (MYRaf)
   /data/planes/kinetics_00002.fits DATE-OBS 2026-12-01T20:00:01.000 start of the plane (MYRaf)

A cube without times gives a warning, because all planes have the same time then. Say how many seconds are between them,
and when the first one starts if the header does not say that either:

.. code-block:: console

   $ myraf from-cube bare.fits --step 0.5 --start-time 2026-12-01T20:00:00 --output-dir timed
   wrote 3 plane(s) to timed

A cube that :doc:`convert` made gives every image its own header back.

:ref:`cube-planes` has what MYRaf reads from the header of a cube. In the window:
:menuselection:`Tools --> Import pictures, video or cube`.
