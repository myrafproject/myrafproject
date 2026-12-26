How MYRaf works
===============

The library, the command line and the window do the same work with the same code. This page explains the ideas they
share, with examples in Python: what an image is, what happens to your files, and how many images are handled at once.

One image
---------

A :class:`~myraflib.Fits` is one image. Most come from a file; others are made from an array, from a picture, or by
calculating with other images. :meth:`~myraflib.Fits.sample` is an image to try things on.

>>> import numpy as np
>>> from myraflib import Fits, FitsArray
>>> Fits.sample().save("horsehead.fits")
Fits('/data/horsehead.fits')
>>> image = Fits.from_path("horsehead.fits")

It holds the pixels and their unit, the header, and the WCS, which says where the pixels are on the sky. If the file has a
mask or uncertainties, in the extensions ``MASK`` and ``UNCERT``, it holds them as well.

>>> image.data().dtype, image.data().shape
(dtype('int16'), (893, 891))
>>> image.pure_header()["DATE-OBS"]
'1990-12-22T13:49:00'

- The pixels keep the type they have in the file. The unit is the header's ``BUNIT``, or ADU without it.
- :meth:`~myraflib.Fits.data` gives an array you cannot write to. Change a copy, and make an image of it with
  :meth:`~myraflib.Fits.from_data_header`.
- Crop, bin, shift, rotate and align keep the WCS right: a star has the same RA and Dec before and after, also when IRAF
  reads the file.

.. _positions:

Pixel positions
---------------

Positions count from 0, as in Python: the centre of the first pixel is column 0, row 0. ``x`` is the column and ``y`` the
row, and row 0 is at the bottom when the image is shown. An array has the row first:

>>> image.value(x=107, y=519)
np.int16(20398)
>>> image.data()[519, 107]
np.int16(20398)

IRAF, DS9, SExtractor and WCSTools count from 1: their positions are MYRaf's plus 1. On the command line, ``--one-based``
reads and prints positions their way.

.. _in-place:

In place, or a copy
-------------------

.. important::

   An operation changes the image itself, and the file it came from. To keep the file as it is, give ``save_to``, the
   folder for a changed copy.

``small`` below is a new file with the same name in the folder ``small``, and ``image`` is unchanged. The second line has
no ``save_to``, so ``horsehead.fits`` itself is binned:

>>> small = image.bin(2, save_to="small")
>>> small
Fits('/data/small/horsehead.fits')
>>> image.data().shape, small.data().shape
((893, 891), (447, 446))
>>> image = image.bin(4)
>>> Fits.from_path("horsehead.fits").data().shape
(224, 223)

Each operation returns the image it changed or made, so several can stand in one line. An image that has no file changes
only in memory, until it is saved:

>>> part = Fits.sample().crop(300, 250, 400, 400).bin(2)
>>> part.path is None
True
>>> part.save("part.fits")
Fits('/data/part.fits')

The operators ``+``, ``-``, ``*``, ``/`` and ``**`` are different: they always make a new image in memory, and never change an
image or a file.

>>> brighter = image * 2 + 100
>>> brighter.path is None, image.path.name
(True, 'horsehead.fits')

Some rules for files:

- A copy in ``save_to`` has the name of the image's file, or ``memory_N.fits`` if it has none. A file that is there already is
  never replaced: MYRaf raises an error instead, before it writes any copy. :meth:`~myraflib.Fits.save` replaces one with
  ``overwrite=True``.
- A new file is written to a hidden folder beside its place, and gets its name when it is complete. So there are no half
  files, and after an error, on a full disk or after a crash you still have the old one. For a moment the disk needs room
  for both. If MYRaf is killed while it writes, the hidden folder stays; the next time that MYRaf writes there, it
  removes it.
- When only the header changes, only the header is written, if there is room for it in the file.
- A file that is write-protected is not changed in place. This is a good way to keep your raw images safe.
- A file that holds more than one image and its mask and uncertainties is not changed in place, as the rest would be lost.
  Its header can be. A ``.bz2`` file can be replaced, but its header alone cannot be changed.
- Combining images makes a new one, so :meth:`~myraflib.FitsArray.combine` needs the name of the file to write, and
  :meth:`~myraflib.Fits.background_map` the folder.

What is in memory
-----------------

Making an image from a file reads nothing yet. The pixels are read when they are first needed, and then kept. A question
about the header reads only the header, so it is quick for hundreds of files.

An image made by a calculation is in memory until it is saved. When it is no longer used, Python frees the memory.

The history
-----------

Every operation writes what it did to the header, with MYRaf's version and the time (UTC):

>>> for entry in part.history():
...     print(entry)
crop(x=300, y=250, width=400, height=400) # 4.0.0 2026-12-23T18:30:04Z
bin(factor=2, method='average') # 4.0.0 2026-12-23T18:30:04Z

Many images
-----------

A :class:`~myraflib.FitsArray` holds many images and has the methods of one. Here are four small ones to work on:

>>> for number, band in enumerate("VRVR", start=1):
...     image = Fits.sample().crop(60 * number, 100, 200, 150).hedit("FILTER", band)
...     image = image.save(f"night{number}.fits")
>>> images = FitsArray.from_pattern("night*.fits")
>>> images
FitsArray(4 images)

An operation does the same to all of them, in place or as copies, by the same rule as for one:

>>> smaller = images.bin(2, save_to="binned")

What a method returns depends on what it returns for one image:

- Images come as a ``FitsArray``, in the same order.
- Tables come as one table, with the column ``image`` first:

  >>> table = images.imstat()
  >>> table.round(1)
  >>> print(table)
        image        npix   mean  stddev  min     max
  ----------------- ----- ------- ------ ------ -------
  /data/night1.fits 30000  7839.0  949.0 5582.0 22907.0
  /data/night2.fits 30000  8457.4 1436.9 3759.0 22907.0
  /data/night3.fits 30000  9173.5 1505.9 3759.0 22466.0
  /data/night4.fits 30000 10481.5 1901.9 3759.0 22466.0

- Anything else comes as a list with one item for each image.

``images[0]`` is one image, a ``Fits``. ``images[1:3]`` and ``images[[0, 3]]`` are smaller groups, as are the
images for which a comparison is true, ``images[images.imstat()["mean"] > 9000]``.
:meth:`~myraflib.FitsArray.group_by` makes groups by header keywords:

>>> for (band,), group in images.group_by("FILTER").items():
...     print(band, [file.name for file in group.files()])
V ['night1.fits', 'night3.fits']
R ['night2.fits', 'night4.fits']

An image keeps the name of the file it came from through every operation, so :meth:`~myraflib.FitsArray.save` needs only the
folder:

>>> normalised = images / 10000
>>> [file.name for file in normalised.save("normalised").files()]
['night1.fits', 'night2.fits', 'night3.fits', 'night4.fits']

Files with several images
~~~~~~~~~~~~~~~~~~~~~~~~~

Some cameras write one file for several CCDs, with an image in each extension. A ``FitsArray`` has all of them, each named
by the number of its extension, as in IRAF:

>>> from astropy.io import fits
>>> chips = [fits.ImageHDU(image.data(), name=f"im{number}") for number, image in enumerate(images[:2], start=1)]
>>> fits.HDUList([fits.PrimaryHDU(), *chips]).writeto("mosaic.fits")
>>> FitsArray.from_paths(["mosaic.fits"]).labels()
['/data/mosaic.fits[1]', '/data/mosaic.fits[2]']
>>> second = Fits.from_path("mosaic.fits[2]")  # or Fits.from_path("mosaic.fits", hdu="im2")

``Fits.from_path("mosaic.fits")`` is the first one, and a warning says that there are more. An operation in place changes
only its own image in the file. Copies of the images of one file are one file again, with the primary header and without
tables.

.. _cube-planes:

The planes of a cube
~~~~~~~~~~~~~~~~~~~~

Fast cameras write one FITS cube for many exposures. It has one header for all its planes.
:meth:`~myraflib.FitsArray.from_cube` makes an image of each plane, and works out what belongs to it:

>>> cube = fits.PrimaryHDU(np.zeros((3, 40, 60), dtype=np.int16))
>>> cube.header["DATE-OBS"], cube.header["EXPTIME"], cube.header["TFRAME"] = "2026-12-01T20:00:00", 0.4, 0.5
>>> cube.writeto("fast.fits")
>>> for image in FitsArray.from_cube("fast.fits"):
...     print(image.pure_header()["DATE-OBS"])
2026-12-01T20:00:00.000
2026-12-01T20:00:00.500
2026-12-01T20:00:01.000

``DATE-OBS`` is the start of the plane. The time from plane to plane is, in this order:

- what you give with ``step``, in seconds,
- a time axis in the header (``CTYPE3 = 'TIME'``),
- ``TFRAME`` (Tomo-e Gozen, TriCCS) or ``KCT`` (Andor).

The first plane starts at ``start_time`` if you give it, else when the header says. The FITS standard says that a time axis
gives the middle of each plane, but many programs write its start. MYRaf compares the first value with the ``DATE-OBS`` of
the cube to find out which it is. If they do not fit together, it follows the standard, and a warning says so.

``EXPTIME`` becomes the exposure of one plane if the header has that, in ``EXPTIME1`` or ``EXPOSURE``. If it can only be the
exposure of the whole cube, because it is longer than the step, it stays, and a warning says so. Correct it with
:meth:`~myraflib.FitsArray.hedit` before you do photometry.

In a cube of wavelengths or frequencies, each plane has its value in a keyword with the name of the axis, such as ``WAVE``
or ``FREQ``. If the header has that keyword already, the new one is ``WAVE3``. The third axis also stays in the WCS of the
image, as in the images that IRAF's ``imslice`` makes.

.. _other-kinds:

Other kinds of files
~~~~~~~~~~~~~~~~~~~~

:meth:`~myraflib.FitsArray.save` writes FITS files as the images came in. With ``save_as`` it writes another kind of file,
and the first argument is its name:

>>> images = FitsArray.from_cube("fast.fits")
>>> images.save("again", save_as="cube")
PosixPath('again.fits')

.. list-table::
   :header-rows: 1
   :widths: 14 86

   * - ``save_as``
     - What it writes
   * - ``"single"``
     - One FITS file for each image, in the folder you name. The images of ``mosaic.fits`` are ``mosaic_1.fits``,
       ``mosaic_2.fits`` and so on.
   * - ``"multi"``
     - One FITS file with every image in an extension, with its header, its mask and its uncertainty.
   * - ``"cube"``
     - One FITS cube of images of the same size.
   * - ``"mp4"``, ``"gif"``
     - A video in 256 grey levels, to look at or to show. ``fps`` is the number of images per second.
   * - ``"adv"``
     - An Astronomical Digital Video, as programs for occultations use it, with the time of each image.

**Headers.** Neither a cube nor an ADV file has a header for each image. MYRaf keeps them nevertheless. The header of a cube
has what is the same in all images, and a table with the name ``PLANES`` in the same file has the rest: one row for each
image, and a column for each keyword. :meth:`~myraflib.FitsArray.from_cube` and :meth:`~myraflib.FitsArray.from_adv` give
every image its own header back. IRAF and other programs read the cube and pass over the table. If the images were taken at
equal steps, the third axis of the cube has their times, for these programs too.

**Grey levels.** Black and white in a video are those of the first image, as :meth:`~myraflib.FitsArray.show` finds them, for
all images alike. So you see when something gets brighter or fainter. ``limits=(100, 2500)`` sets them yourself.

A video is for the eye, not for measuring. It shows row 0 at the bottom, as MYRaf's window does, but
:meth:`~myraflib.FitsArray.from_video` makes the top row of any video row 0: the images of your own video come back upside
down. A GIF counts in hundredths of a second, so 30 images per second become 33.

**Whole numbers.** ADV holds whole numbers from 0 to 65535. The images of a camera fit as they are. Images with other
values, such as calibrated ones, are scaled, all by the same factor. The factor is in the file, and
:meth:`~myraflib.FitsArray.from_adv` gives the values back, exact to one part in 65535 of their range. Other programs show
the numbers in the file.

**Masks.** A cube, a video and an ADV file hold no masks and no uncertainties. A warning says so when images have them.

When something fails
~~~~~~~~~~~~~~~~~~~~

When one image cannot be processed, the error names it where it can, and the work stops there: the images before it are
done. The corrections and :meth:`~myraflib.FitsArray.crop` check every image first, so a wrong size is found before any of
them changes.

Large batches
~~~~~~~~~~~~~

An operation on files reads one image, changes or writes it, and lets it go, so any number of files can be processed. What
an operator makes (``images * 2``) stays in memory if it fits in half of the memory that is free. Otherwise the images go to
temporary files, which work the same and are deleted when they are no longer used. :doc:`api/temp` says where they
are, and how to get them back after a crash.

Several processes share the work: half as many as the computer has CPUs, unless the setting ``workers`` or
``FitsArray.from_pattern(..., workers=4)`` says otherwise. They start with the first batch, which takes a moment, and stay for the
next ones. ``workers=1`` uses no other processes.

Progress and cancelling
~~~~~~~~~~~~~~~~~~~~~~~

``FitsArray.from_pattern("night*.fits", progress=True)`` shows a bar for every operation. :kbd:`Ctrl+C` stops a batch; the
images that are finished are kept. A program can do the same from another thread with an event:

>>> import threading
>>> from myraflib.errors import Cancelled
>>> stop = threading.Event()
>>> images = FitsArray.from_pattern("night*.fits", cancel=stop)
>>> stop.set()                      # usually from a button or a timer
>>> try:
...     images.imstat()
... except Cancelled as message:
...     print(message)
cancelled: the frames that finished were kept

:doc:`api/protocol` tells how a program can show the progress in its own way.

Tables
------

Everything that is measured comes as an astropy :class:`~astropy.table.QTable`. Its columns can have units: photometry gives
pixels, ADU and magnitudes. Rows are chosen by a condition:

>>> stars = Fits.sample().daofind(fwhm=5, threshold=10)
>>> bright = stars[stars["peak"] > 10000]
>>> len(stars), len(bright)
(162, 42)

- ``table.write("stars.csv")`` writes a file; as ``stars.ecsv`` it keeps the units, and
  ``QTable.read("stars.ecsv")`` gets it back.
- ``table.to_pandas()`` makes a pandas ``DataFrame``, if pandas is installed.
- A value that is missing is masked, and printed as ``--``: a keyword that an image does not have, for example.
- The stars for ``photometry``, and those that ``show`` marks, can be such a table, a list of ``(x, y)``, or sky positions.

Settings
--------

A few things are the same everywhere, such as the number of processes and the key for astrometry.net. They are stored
once, for the library, the command line and the window:

>>> from myraflib.config import config
>>> config.get("workers")
0
>>> config.set("workers", 4)
4

It is ``myraf config set workers 4`` on the command line, and :menuselection:`Tools --> Settings` in the window.
:doc:`api/config` lists them.

Errors and messages
-------------------

An error that MYRaf raises says what is wrong and, where it can, what to do. All of them are a
:class:`~myraflib.errors.MYRafError`, and :doc:`api/errors` lists them:

>>> from myraflib.errors import MYRafError
>>> try:
...     part.save("part.fits")
... except MYRafError as message:
...     print(message)
part.fits exists; use overwrite=True to replace it

A program that shows errors in its own words need not read the text. ``args[0]`` is what is wrong, and ``advice`` names the
argument or the method that helps (:class:`~myraflib.errors.Advice`), or is ``None``:

>>> try:
...     part.save("part.fits")
... except MYRafError as message:
...     print(message.advice.option, message.advice.value)
overwrite True

Things worth knowing that are not errors go to Python's :mod:`logging`, under the name ``myraflib``. A script shows them with
``logging.basicConfig(level="INFO")``, the command line with ``myraf --log-level INFO``, and the window in
:menuselection:`Tools --> Log`.
