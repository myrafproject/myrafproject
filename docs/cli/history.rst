myraf history
=============

..
   The files of the examples:

   >>> from myraflib import Fits
   >>> Fits.sample().save("horsehead.fits")
   Fits('/data/horsehead.fits')

.. command:: history

Examples
--------

Every operation of MYRaf writes what it did to the header, with the version and the time (UTC):

.. code-block:: console

   $ myraf bin horsehead.fits --factor 2
   changed 1 image(s) in place
   $ myraf arith horsehead.fits mul 2
   changed 1 image(s) in place
   $ myraf history horsehead.fits
          image                                          history
   -------------------- --------------------------------------------------------------------------
   /data/horsehead.fits               bin(factor=2, method='average') # 4.0.0 2026-12-24T19:30:02Z
   /data/horsehead.fits imarith(other=2, operator='*', reverse=False) # 4.0.0 2026-12-24T19:30:02Z

In the window: :menuselection:`Header --> Header`, with *MYRaf’s history*.
