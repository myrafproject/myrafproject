myraf convert
=============

..
   The files of the examples:

   >>> import numpy as np
   >>> from myraflib import Fits
   >>> from astropy.io.fits import Header
   >>> noise = np.random.default_rng(1)
   >>> for number in range(3):
   ...     header = Header({"DATE-OBS": f"2026-12-09T21:30:0{2 * number}", "EXPTIME": 1.5, "CCD-TEMP": -20 - number})
   ...     image = Fits.from_data_header(noise.normal(1500, 5, (100, 120)).astype(np.uint16), header)
   ...     image = image.save(f"m51-{number}.fits")

.. command:: convert

Examples
--------

``--to`` says what kind of file to write, and ``--output`` where. A name without an ending gets the usual one:

.. code-block:: console

   $ myraf convert "m51-*.fits" --to cube --output m51
   wrote 3 image(s) to m51.fits
   $ myraf convert "m51-*.fits" --to mp4 --output m51 --fps 5
   wrote 3 image(s) to m51.mp4

Every frame of a video has the same black and white, those of the first image, so that you see what gets brighter or
fainter. ``--limits`` sets them yourself:

.. code-block:: console

   $ myraf convert "m51-*.fits" --to gif --output m51 --limits 1480 1520
   wrote 3 image(s) to m51.gif

A cube and an ADV file keep the headers of all images, so that :doc:`from-cube` and :doc:`from-adv` give them back:

.. code-block:: console

   $ myraf from-cube m51.fits --output-dir back
   wrote 3 plane(s) to back
   $ myraf hselect "back/*.fits" --keys CCD-TEMP
              image              key    value comment
   -------------------------- -------- ----- -------
   /data/back/m51_00000.fits CCD-TEMP   -20
   /data/back/m51_00001.fits CCD-TEMP   -21
   /data/back/m51_00002.fits CCD-TEMP   -22

``single`` writes the images of ``mosaic.fits`` to files of their own, ``mosaic_1.fits``, ``mosaic_2.fits`` and so on, as
IRAF's ``mscsplit``. For it ``--output`` is a folder.

:ref:`other-kinds` has more about each kind. In the window: :menuselection:`Tools --> Convert`.
