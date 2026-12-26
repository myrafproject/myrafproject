Getting started
===============

Installing MYRaf
----------------

MYRaf needs Python 3.14 or newer, and runs on Linux, Windows and macOS.

.. code-block:: bash

   pip install "myraf[gui]"

This gives you all three ways to use it: the Python library ``myraflib``, the command ``myraf``, and the window. Without
``[gui]`` you get the library and the command only, which is enough on a server.

A `virtual environment <https://docs.python.org/3/library/venv.html>`_ keeps MYRaf and the packages it needs apart from
the rest of your Python:

.. code-block:: bash

   python3.14 -m venv myraf-env
   source myraf-env/bin/activate      # on Windows: myraf-env\Scripts\activate
   pip install "myraf[gui]"

A first image in Python
-----------------------

MYRaf brings a sample image, the Horsehead Nebula, so you can try everything at once. For an image of your own, write
``Fits.from_path("m51.fits")`` instead of ``Fits.sample()``.

>>> from myraflib import Fits
>>> image = Fits.sample()
>>> table = image.imstat()
>>> table.round(1)
>>> print(table)
image   npix   mean  stddev  min     max
------ ------ ------ ------ ------ -------
sample 795663 9831.5 3032.4 3759.0 22918.0

Find the stars, measure their brightness, and look at the five brightest:

>>> stars = image.daofind(fwhm=5, threshold=10)
>>> len(stars)
162
>>> measured = image.photometry(stars, apertures=5, calgorithm="centroid")
>>> measured = measured[measured["flag"] == ""]    # leave out those with a problem
>>> measured.sort("mag")
>>> measured.round(2)
>>> print(measured["id", "x_centroid", "y_centroid", "mag", "mag_err"][:5])
 id x_centroid y_centroid  mag  mag_err
       pix        pix      mag    mag
--- ---------- ---------- ----- -------
144     170.36     739.53 10.11    0.01
 96     339.74     345.32 10.34    0.01
 48     145.66     158.16 10.49    0.01
131     726.86     606.58 10.65    0.01
 79     763.21     260.72 10.69    0.01

For images of your own, add ``itime="EXPTIME"``, the header keyword with the exposure in seconds. The magnitudes of images
with different exposures can then be compared, and the time in the table is the middle of the exposure.

Results are `astropy tables <https://docs.astropy.org/en/stable/table/>`_, which you can sort, filter and write to a file.
The image can be shown in a window, with ``image.show()``, or drawn to a file, here with a circle around every star:

>>> measured.write("stars.csv")
>>> image.show(output="stars.png", sources=measured)
PosixPath('stars.png')

.. figure:: images/stars.png
   :alt: The Horsehead Nebula, with a red circle around each star that was measured
   :width: 70%
   :align: center

   Some of the brightest stars have no circle. They are saturated, and too flat on top to be found, or to have their
   centre measured; the line with ``flag`` leaves the latter out. (Image: Digitized Sky Survey, AAO/ROE.)

Save the image to have a file to work on, here and in the next parts:

>>> image.save("horsehead.fits")
Fits('/data/horsehead.fits')

.. important::

   An operation changes the image itself, **and its file**. Give it a folder, ``save_to``, to get a changed copy there
   and leave the file as it is:

   >>> image = Fits.from_path("horsehead.fits")
   >>> small = image.bin(2, save_to="small")       # makes small/horsehead.fits
   >>> image = image.hedit("OBSERVER", "A. Reader")  # changes horsehead.fits

   :ref:`in-place` says more about this.

A first image on the command line
---------------------------------

The command ``myraf`` does the same for files, one word for each operation:

.. code-block:: console

   $ myraf stat horsehead.fits
           image           npix         mean             stddev        min     max
   --------------------- ------ ----------------- ------------------ ------ -------
   /data/horsehead.fits 795663 9831.481676287574 3032.3946597827767 3759.0 22918.0

With ``--format csv`` a table can be written to a file, and the next command can use it:

.. code-block:: console

   $ myraf daofind horsehead.fits --fwhm 5 --threshold 10 --format csv > found.csv
   $ myraf phot horsehead.fits --positions found.csv --apertures 5 --format csv > measured.csv
   $ myraf show horsehead.fits --positions found.csv --output horsehead.png
   wrote horsehead.png

As in Python, an operation changes the file itself, unless it is told where to write a copy:

.. code-block:: console

   $ myraf bin horsehead.fits --factor 2 --output-dir binned
   wrote 1 image(s) to binned
   $ myraf hedit horsehead.fits --key OBSERVER --value "A. Reader"
   changed 1 image(s) in place

``myraf --help`` lists the commands, and ``myraf bin --help`` the options of one.

A first image in the window
---------------------------

.. code-block:: bash

   myraf gui

#. Choose :menuselection:`File --> Import files…` and take ``horsehead.fits``. It is now in the list on the left. Double-click
   it there to see it.
#. Choose :menuselection:`Measure --> Detection`, and in the form that opens *stars (daofind)*, with a *FWHM* of 5 and a
   *Threshold* of 10. Press :guilabel:`Run`: a table with the stars opens. :guilabel:`Marks` shows them on the image.
#. Press :guilabel:`Use in Photometry` in that table. In the Photometry form, on *Measurement*, write 5 for *Apertures* and
   press :guilabel:`Run`. :guilabel:`Export…` in the new table saves it.

.. image:: images/window.png
   :alt: MYRaf's window with the image, the marked stars, the Photometry form and its table

The tools are also in the panel on the left, and :kbd:`Ctrl+K` finds one by its name. As in Python and on the command
line, a tool that changes images changes their files, unless its form has a folder in *Save to*.

Where to go next
----------------

- :doc:`overview` explains how MYRaf handles images, files, many images at once, tables and settings.
- :doc:`notebooks/index` do whole tasks in Python, from raw images to a light curve.
- :doc:`gui/index` is a guide to the window, task by task.
- :doc:`cli/index` describes every command, and :doc:`api/index` every method, with their options.
