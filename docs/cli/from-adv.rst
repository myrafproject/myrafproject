myraf from-adv
==============

..
   The files of the examples:

   >>> import numpy as np
   >>> from myraflib import Fits, FitsArray
   >>> from astropy.io.fits import Header
   >>> images = [Fits.from_data_header(np.full((40, 60), 100 + number, np.uint16), Header(
   ...     {"DATE-OBS": f"2026-12-09T21:30:00.{4 * number}", "EXPTIME": 0.4})) for number in range(3)]
   >>> path = FitsArray(images).save("occultation.adv", save_as="adv")

.. command:: from-adv

Examples
--------

.. code-block:: console

   $ myraf from-adv occultation.adv --output-dir frames
   wrote 3 frame(s) to frames
   $ myraf hselect "frames/*.fits" --keys DATE-OBS
                  image                  key             value         comment
   ----------------------------------- -------- --------------------- -------
   /data/frames/occultation_00000.fits DATE-OBS 2026-12-09T21:30:00.0
   /data/frames/occultation_00001.fits DATE-OBS 2026-12-09T21:30:00.4
   /data/frames/occultation_00002.fits DATE-OBS 2026-12-09T21:30:00.8

Programs that record occultations, such as SharpCap, write ADV files (Astronomical Digital Video). Unlike a common video
such a file has the time and the exposure of every frame, often from a GPS. They go to ``DATE-OBS`` and ``EXPTIME``. A frame
that was recorded while the GPS had no fix gets no ``DATE-OBS``, and a warning says how many there are.

Files of version 1 (their names end in ``.aav``) and files with compressed frames cannot be read. The program Tangra can
export these to FITS.

In the window an ADV file is a video: :menuselection:`Tools --> Import pictures, video or cube`.
