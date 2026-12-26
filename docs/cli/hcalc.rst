myraf hcalc
===========

..
   The files of the examples:

   >>> from myraflib import Fits
   >>> Fits.sample().save("horsehead.fits")
   Fits('/data/horsehead.fits')

.. command:: hcalc

Examples
--------

The clock of the camera was three hours ahead. This writes the right time to ``DATE-UT`` and leaves ``DATE-OBS`` as it is:

.. code-block:: console

   $ myraf hcalc shift horsehead.fits --amount -3 --unit h --output-key DATE-UT
   changed 1 image(s) in place

``timing`` needs three things: where the telescope pointed, where it stands, and when the exposure was. It finds them in the
header, or you give them. The exposure of this photographic plate is in minutes in its header, so it is given in seconds
here. ``SITELONG`` has no standard sign; this header counts it to the west:

.. code-block:: console

   $ myraf hcalc timing horsehead.fits --target "05:41:00 -02:27:00" --exposure 3900 --west-longitude --dry-run
          image              MY-JD          MY-HJD         MY-BJD      MY-ARMSS   altitude
   -------------------- -------------- -------------- -------------- ---------- ----------
   /data/horsehead.fits 2448248.098... 2448248.103... 2448248.104... 1.16299... 59.6182...

Without ``--dry-run`` the values are also written to the header, as ``MY-JD``, ``MY-HJD``, ``MY-BJD`` and ``MY-ARMSS``. For an
observatory by its name, see :doc:`observatory`. In the window: :menuselection:`Header --> Header calculator`.
