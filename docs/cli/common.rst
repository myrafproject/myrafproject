What all commands share
=======================

..
   The files of the examples:

   >>> from myraflib import Fits
   >>> for number, band in enumerate("VRVR", start=1):
   ...     image = Fits.sample().crop(60 * number, 100, 200, 150).hedit("FILTER", band)
   ...     image = image.save(f"night{number}.fits")
   >>> from astropy.io import fits
   >>> chips = [fits.ImageHDU(image.crop(75 * n, 0, 70, 150, save_to=f"chip{n}").data(), name=f"im{n + 1}") for n in (0, 1)]
   >>> fits.HDUList([fits.PrimaryHDU(), *chips]).writeto("mosaic.fits")

Choosing files
--------------

Give one file, several, or a pattern: ``*`` is any text, ``?`` one character, ``[12]`` one of these, and ``**`` any number of
folders. Put a pattern in quotes, so that MYRaf reads it and not the shell. That works the same in every shell.

.. code-block:: console

   $ myraf stat night1.fits "night[23].fits" --format csv > some.csv

The files of a pattern are taken in the order of their names.

Changing files, or writing copies
---------------------------------

.. important::

   A command that changes images changes **the files themselves**, without asking. To keep them, give ``--output-dir`` (``-o``),
   a folder for the changed copies. A file that is write-protected is never changed.

.. code-block:: console

   $ myraf bin "night*.fits" --factor 2 --output-dir binned
   wrote 4 image(s) to binned
   $ myraf bin night4.fits --factor 2
   changed 1 image(s) in place

A copy has the name of its file. The folder is made if needed. If one of the files is there already, the command stops and
writes nothing, unless you add ``--overwrite``. Then the old files are replaced when all the copies are ready; if the command
fails, they stay as they were.
An image that you name twice, for example with two patterns, is taken once.

Files with several images
-------------------------

Some cameras write one file for several CCDs, with an image in each extension. A command takes all of them. In tables and
messages each has the number of its extension, as in IRAF; the primary HDU is 0. Use that name to take only one. The name of
the extension works, too: ``mosaic.fits[im2]``, or ``mosaic.fits[sci,2]`` with its ``EXTVER``. Put it in quotes, because
brackets mean something else to the shell.

.. code-block:: console

   $ myraf stat mosaic.fits --format csv > chips.csv
   $ myraf arith "mosaic.fits[2]" add 100
   changed 1 image(s) in place
   $ myraf arith mosaic.fits sub "mosaic.fits[1]" --output-dir difference
   wrote 2 image(s) to difference

If the file itself changes, only that image does: the other extensions, tables too, stay as they are. Copies are written as
the file was given, ``difference/mosaic.fits`` with both images. A copy has only the images you chose, and no tables.

Tables
------

Commands that measure print a table. ``--format`` (``-f``) chooses how:

- ``table``, for reading;
- ``csv``, for a spreadsheet or for another command;
- ``json``, for a program: the rows are in ``rows``.

Only the table goes to the output; notes, errors and the progress bar do not. So ``>`` writes a clean file:

.. code-block:: console

   $ myraf daofind night1.fits --fwhm 5 --threshold 10 --format csv > stars.csv

Positions
---------

Commands that need positions take them in one of three ways:

- ``--xy 107 519``, a pixel;
- ``--sky "05:41:00 -02:27:00"``, RA in hours and Dec in degrees, or both in degrees;
- ``--positions stars.csv``, a table with the columns ``x`` and ``y``, ``x_centroid`` and ``y_centroid``, ``sky``, or ``ra`` and
  ``dec``.

``--xy`` and ``--sky`` can be repeated.

Pixels count from 0, so the centre of the first one is 0, 0. IRAF, DS9 and SExtractor count from 1. With ``--one-based`` a command
reads and prints positions their way. The first line of a table says which it is, but that line is not read again: if you made
a table with ``--one-based``, use it with ``--one-based``.

Many files
----------

Several processes share the work, half as many as the computer has CPUs. ``--workers 4`` changes that for one command, and
``myraf config set workers 4`` for all. ``--quiet`` (``-q``) hides the progress bar and the notes. :kbd:`Ctrl+C` stops a command;
the files that are finished are kept.

Settings
--------

The library, the commands and the window share their settings, such as the key for astrometry.net. :doc:`config` shows and
changes them.

Errors and exit codes
---------------------

An error is one line that says what is wrong. A script can look at the exit code:

.. list-table::
   :widths: 10 90

   * - 0
     - Done.
   * - 1
     - The command failed, for example because a file cannot be read.
   * - 2
     - The command was not written correctly.
   * - 130
     - Stopped with :kbd:`Ctrl+C`.

Two options stand before the command. ``--log-level INFO`` shows more of what MYRaf does, and ``--debug`` shows where in the
program an error happened, which helps in a problem report:

.. code-block:: bash

   myraf --log-level INFO stat night1.fits
   myraf --debug stat night1.fits
