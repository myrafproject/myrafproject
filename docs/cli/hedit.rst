myraf hedit
===========

..
   The files of the examples:

   >>> from myraflib import Fits
   >>> for number, band in enumerate("VRVR", start=1):
   ...     image = Fits.sample().crop(60 * number, 100, 200, 150).hedit("FILTER", band)
   ...     image = image.save(f"night{number}.fits")

.. command:: hedit

Examples
--------

Without ``--output-dir`` the files themselves change; only their headers are written, so it is quick.

.. code-block:: console

   $ myraf hedit "night*.fits" --key OBSERVER --value "A. Reader"
   changed 4 image(s) in place
   $ myraf hedit "night*.fits" --key GAIN --value 1.6 --comment "electrons per ADU"
   changed 4 image(s) in place

Each ``--key`` has a ``--value`` of its own. With ``--value-is-key`` the value is copied from another keyword, for each file from
its own header, for example when a telescope has its own names for the position:

.. code-block:: console

   $ myraf hedit "night*.fits" --key RA --value OBJCTRA --key DEC --value OBJCTDEC --value-is-key
   changed 4 image(s) in place
   $ myraf hedit "night*.fits" --key GAIN --delete
   changed 4 image(s) in place

``HISTORY`` cannot be deleted: it is the record of what was done to the image.

In the window: :menuselection:`Header --> Hedit`.
