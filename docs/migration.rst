From MYRaf 3 to 4
=================

MYRaf 4 is written anew. It does what MYRaf 3 did, and most methods and commands kept their names, but scripts need some
changes. This page has the old and the new way side by side. :doc:`changelog` lists what is new, and the faults of
MYRaf 3 that are gone.

**MYRaf 3 is discontinued**: there will be no further releases of it. MYRaf 4 needs Python 3.14 or newer. If you cannot have
that yet, the last MYRaf 3 can still be installed, with Python 3.11:

.. code-block:: bash

   pip install "myraf<4"

What to know first
------------------

.. important::

   **An operation now changes the image itself, and its file.** In MYRaf 3 ``image.crop(...)`` made a temporary copy and left
   the file alone. In MYRaf 4 it changes the file, unless you give ``save_to``, a folder for the changed copy. Look through
   an old script for this before you run it on images you need.

- Tables are astropy tables, not pandas ones, and ``image`` is a column, not the index (:ref:`migration-tables`).
- Photometry works as IRAF's ``phot``: it subtracts the sky. Magnitudes differ from those of MYRaf 3, which did not
  (:ref:`migration-photometry`).
- Positions are as before: they count from 0. Those of IRAF, DS9 and WCSTools are MYRaf's plus 1, and the commands read and
  print them their way with ``--one-based``.
- When one image of many cannot be processed, the work stops with an error. MYRaf 3 left the image out of the result, and
  said so only in its log.
- Results keep their decimals, as float32. MYRaf 3 saved them as whole numbers.
- The window opens with ``myraf gui``. The command ``im`` is now ``myraf`` (:ref:`migration-commands`).
- Your settings and observatories are kept: MYRaf 4 reads the same files. An option of the window that you saved with
  MYRaf 3 keeps that value; :guilabel:`Defaults` in its form sets the new one. Two settings of ``extract`` have clearer
  names, those of its options: ``maximum_area`` is ``n_pixels``, and ``sigma`` is ``threshold``. The old names still work,
  and the file keeps them.

Files and copies
----------------

``output`` and ``override`` are gone. ``save_to`` is always a folder, which is made if needed, and the copy has the name of the
image's file. A file that is there already is never replaced:

>>> from myraflib import Fits, FitsArray
>>> image = Fits.sample().save("horsehead.fits")
>>> image.crop(300, 250, 400, 400, save_to="cropped")
Fits('/data/cropped/horsehead.fits')

To choose the name of the file, or to replace one, save the image first, and change what you saved:

>>> image.save("part.fits", overwrite=True).crop(300, 250, 400, 400)
Fits('/data/part.fits')

To try something without any file, as with the temporary copies of MYRaf 3, make an image in memory:

>>> trial = Fits.from_data_header(image.data(), image.pure_header())
>>> trial = trial.crop(300, 250, 400, 400)
>>> trial.path is None, image.data().shape
(True, (893, 891))

The operators, such as ``image * 2``, always make a new image in memory, as they made a temporary one before.
:ref:`in-place` says more.

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - MYRaf 3
     - MYRaf 4
   * - ``Fits(Path("a.fits"))``
     - ``Fits.from_path("a.fits")``
   * - ``Fits.from_data_header(data, header, output="new.fits")``
     - ``Fits.from_data_header(data, header).save("new.fits")``
   * - ``image.save_as("b.fits", override=True)``
     - ``image.save("b.fits", overwrite=True)``
   * - ``images.save_as("folder")``
     - ``images.save("folder")``
   * - ``image.file``
     - ``image.path``, which is ``None`` for an image in memory
   * - ``abs(image)``
     - ``image.label``
   * - ``Fits.high_precision = True``
     - not needed; ``image.save("b.fits", dtype="float64")`` keeps every digit

One image
---------

The methods that are not here have the same name and the same arguments, apart from ``output`` and ``override``. Write the names
of the arguments, as in ``daofind(fwhm=3, threshold=5)``: some are in another order now.

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - MYRaf 3
     - MYRaf 4
   * - ``image.add(5)``, ``image.sub(5)``, ``image.mul(5)``, ``image.div(5)``, ``image.pow(2)``
     - ``image + 5``, ``image - 5``, ``image * 5``, ``image / 5``, ``image ** 2`` for a new image in memory;
       ``image.imarith(5, "+")`` changes the image itself
   * - ``image.imarith(5, operand="^")``
     - ``image.imarith(5, operator="**")``; only a number can be the power
   * - ``image.value(y, x)``
     - ``image.value(x, y)``: MYRaf 3 took them the wrong way round
   * - ``image.bin(binning_factor=[2, 4], func=np.sum)``
     - ``image.bin(factor=(4, 2), method="sum")``: the first is now ``x``, the columns. Pixels that do not fill a block at the
       edge are kept
   * - ``image.rotate(math.radians(30))``
     - ``image.rotate(-30)``: in degrees, and counter-clockwise with row 0 at the bottom, as :meth:`~myraflib.Fits.show`
       draws it now. MYRaf 3 had row 0 at the top
   * - ``image.shift(x=3, y=5)``
     - ``image.shift(x_shift=3, y_shift=5)``: also by parts of a pixel. The edge is filled with the nearest pixels, not
       with the median
   * - ``image.crop(x, y, width, height)``
     - ``image.crop(x, y, width, height)``: a part that is not all on the image is refused
   * - ``image.align(reference, max_control_points=50, min_area=5)``
     - ``image.align(reference)``
   * - ``image.zero_correction(master_zero=zero)``
     - ``image.zero_correction(zero=zero)``
   * - ``image.dark_correction(master_dark=dark)``
     - ``image.dark_correction(dark=dark, exposure=None)``; without ``exposure=None`` the dark is scaled to the exposure of
       the image
   * - ``image.flat_correction(master_flat=flat)``
     - ``image.flat_correction(flat=flat)``
   * - ``image.ccdproc(master_zero=zero, master_dark=dark, master_flat=flat, exposure="EXPTIME")``
     - ``image.ccdproc(zero=zero, dark=dark, flat=flat, exposure="EXPTIME")``; an image that has one of the corrections is
       refused, where MYRaf 3 left out that correction
   * - ``image.background().back()``, ``image.background().rms()``
     - ``image.background().background``, ``image.background().background_rms``
   * - ``image.background().globalback``, ``image.background().globalrms``
     - ``image.background_level()``
   * - ``image.extract(detection_sigma=5, min_area=5)``
     - ``image.extract(threshold=5, n_pixels=5)``; without them, SExtractor's 1.5 and 5
   * - ``image.daofind(sigma=3, fwhm=3, threshold=5)``
     - ``image.daofind(fwhm=3, threshold=5)``; without them, IRAF's 2.5 and 4. ``sigma`` is now the noise
   * - ``image.photometry(xs, ys, rs=5, exposure="EXPTIME")``, ``image.photometry_sep(...)``, ``image.photometry_phu(...)``
     - ``image.photometry(xs, ys, apertures=5, itime="EXPTIME")``
   * - ``image.ZMag = 23``, ``image.reset_zmag()``
     - ``image.photometry(xs, ys, zmag=23)``
   * - ``image.flux_to_mag(flux, flux_error, exptime)``
     - the columns ``mag`` and ``mag_err`` of the photometry
   * - ``image.solve_field(api_key, solve_timeout=60)``
     - ``image.solve_field(api_key, timeout=60)``; the key can also be stored in the :doc:`settings </api/config>`
   * - ``Fits.from_path("a.fits", logger=logger)``
     - ``Fits.from_path("a.fits")``; messages go to Python's :mod:`logging`, under the name ``myraflib``

Many images
-----------

What is said above holds for a ``FitsArray``, too. These are only for many images:

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - MYRaf 3
     - MYRaf 4
   * - ``FitsArray.from_pattern("*.fits", verbose=True)``
     - ``FitsArray.from_pattern("*.fits", progress=True)``; the files are now sorted by name
   * - ``FitsArray.from_paths(paths)``
     - ``FitsArray.from_paths(paths)``: a file that does not exist is an error, and no longer left out
   * - ``FitsArray.sample(5)``
     - ``FitsArray([Fits.sample(), Fits.sample()])``
   * - ``del images[0]``
     - ``images = images[1:]``
   * - ``images.add([1, 2])``, ``images.shift([1, 2], [3, 4])``, and other lists with a value for each image
     - a loop: ``for image, x, y in zip(images, xs, ys): image.shift(x, y)``
   * - ``images.hselect(fields="FILTER")``
     - ``images.hselect(keys="FILTER")``
   * - ``images.group_by(groups="FILTER")``
     - ``images.group_by(keys="FILTER")``: a keyword that is missing is ``None``, not ``"N/A"``
   * - ``images.daofind(index=0)``, ``images.extract(index=0)``
     - ``images[0].daofind()``, ``images[0].extract()``; ``images.daofind()`` searches all of them
   * - ``images.combine(method="median", clipping="sigma", output="m.fits")``
     - ``images.combine("m.fits", method="median", reject="sigclip")``: the file comes first, and is needed
   * - ``images.combine(weights=weights)``
     - ``images.combine("m.fits", scale="median")``: there are no weights, but the images can be brought to the same level
   * - ``images.zero_combine()``, ``images.dark_combine()``, ``images.flat_combine()``
     - ``images.zero_combine("zero.fits")``, ``images.dark_combine("dark.fits")``, ``images.flat_combine("flat.fits")``:
       an average that rejects outliers, with IRAF's defaults. The plain median of before is
       ``images.zero_combine("zero.fits", method="median", reject="none", scale="none")``
   * - ``images.solve_field(api_key, reference=0)``
     - ``images.solve_field(api_key)`` solves each image. MYRaf 3 solved one, and matched the others to it by their stars

.. _migration-tables:

Tables
------

``header()``, ``imstat()`` and all other methods that gave a pandas ``DataFrame`` now give an astropy
:class:`~astropy.table.QTable`. The name of the image is in the column ``image``; MYRaf 3 had it in the index. Rows are chosen
the same way:

>>> stars = image.daofind(fwhm=5, threshold=10)
>>> bright = stars[stars["peak"] > 10000]
>>> len(bright)
42

``stars.to_pandas()`` makes a ``DataFrame``. That needs pandas, which MYRaf no longer installs: ``pip install pandas``.

``header()`` and ``hselect()`` have a new shape: one row for each keyword, where MYRaf 3 had one column.

>>> table = image.hselect(["DATE-OBS", "SURVEY"])
>>> print(table["key", "value"])
  key           value
-------- -------------------
DATE-OBS 1990-12-22T13:49:00
  SURVEY             SERC-ER

This gives the old shape, with a column for each keyword:

.. code-block:: python

   table.to_pandas().pivot(index="image", columns="key", values="value")

For a single value, ``image.pure_header()["DATE-OBS"]`` is shorter.

Some columns have another name:

.. list-table::
   :header-rows: 1
   :widths: 34 33 33

   * - Table
     - MYRaf 3
     - MYRaf 4
   * - ``extract``, ``daofind``, ``photometry``
     - ``xcentroid``, ``ycentroid``
     - ``x_centroid``, ``y_centroid``
   * - ``pixels_to_skys``, ``skys_to_pixels``, ``map_to_sky``, ``coordinate_picker``
     - ``xcentroid``, ``ycentroid``
     - ``x``, ``y``
   * - ``extract``
     - ``flux``
     - ``segment_flux``
   * - ``daofind``
     - ``npix``
     - ``n_pixels``
   * - ``photometry``
     - ``merr``
     - ``mag_err``
   * - ``photometry``
     - the index ``image``
     - ``file``
   * - ``photometry``
     - ``FILTER``, and others of ``headers``
     - ``FILTER_hea``

A table of positions that MYRaf 3 made can still be used: ``xcentroid`` and ``ycentroid`` are understood. The standard deviation
of ``imstat()`` is now IRAF's, which divides by the number of pixels less one.

.. _migration-photometry:

Photometry
----------

There is one method, :meth:`~myraflib.Fits.photometry`, which works as IRAF's ``phot`` and has its names for the options:

- The sky is measured in a ring around each star, and subtracted. ``annulus`` and ``dannulus`` are the ring's inner radius and
  its width, both 10 pixels unless you change them. MYRaf 3 left the sky in the flux, so its magnitudes are too bright, and
  the more so the fainter the star.
- ``rs`` is now ``apertures``, ``exposure`` is ``itime``, and ``ZMag`` is ``zmag``.
- The errors are those of IRAF. They need the gain, ``epadu``, in electrons per ADU.
- Each star has one row for each aperture. MYRaf 3 had two, as it measured with two packages.

Do not mix magnitudes of the two versions in one light curve: measure the old images again.

Calibrated images and times
---------------------------

The keywords that MYRaf writes to the header have changed. Those of the corrections are IRAF's:

.. list-table::
   :header-rows: 1
   :widths: 30 30 40

   * - MYRaf 3
     - MYRaf 4
     - What it says
   * - ``MY-ZERO``, ``MY-DARK``, ``MY-FLAT``
     - ``ZEROCOR``, ``DARKCOR``, ``FLATCOR``
     - the image has this correction
   * - ``MY_BJD``
     - ``MY-HJD``
     - the heliocentric date: MYRaf 3 exchanged the two
   * - ``MY_HJD``
     - ``MY-BJD``
     - the barycentric date, now in TDB
   * - ``MY_ARMSS``
     - ``MY-ARMSS``
     - the airmass
   * - ``MY-RELJD``, ``MY-EXPTM``
     - ``DATE-OBS``, ``EXPTIME``
     - the time and the exposure of a frame of a video

.. warning::

   MYRaf 4 does not look at ``MY-ZERO``, ``MY-DARK`` and ``MY-FLAT``. It would correct an image a second time that MYRaf 3 has
   corrected. To prevent that, copy the keyword:

   >>> image = image.hedit("MY-ZERO", "zero.fits")     # as MYRaf 3 left it
   >>> image = image.hedit("ZEROCOR", "MY-ZERO", value_is_key=True)
   >>> image.pure_header()["ZEROCOR"]
   'zero.fits'

The dates are for the middle of the exposure, not for its start. Work them out again with
:meth:`~myraflib.Fits.set_timing`, rather than using those of MYRaf 3.

Errors
------

They are in ``myraflib.errors``, which was ``myraflib.error``. :doc:`api/errors` describes them.

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - MYRaf 3
     - MYRaf 4
   * - ``AlignError``
     - :exc:`~myraflib.errors.MatchError`
   * - ``CardNotFound``
     - :exc:`~myraflib.errors.HeaderKeyError`
   * - ``NothingToDo``
     - :exc:`ValueError`
   * - ``NumberOfElementError``
     - :exc:`ValueError`
   * - ``OverCorrection``
     - :exc:`~myraflib.errors.OverCorrectionError`
   * - ``Unsolvable``
     - :exc:`~myraflib.errors.NotSolvedError` when the image has no WCS, :exc:`~myraflib.errors.SolveError` when
       astrometry.net found none

.. _migration-commands:

The command line
----------------

``im`` is now ``myraf``, and its commands have kept their names. Three things are the same for all of them:

- They print a table. MYRaf 3 printed JSON, which now needs ``--format json``. Its form is new, too: the rows are in ``rows``.
- They change the files themselves, unless ``--output-dir`` names a folder for the copies. It was the last argument before.
- Numbers are given with an option that says what they are.

.. list-table::
   :header-rows: 1
   :widths: 42 58

   * - MYRaf 3
     - MYRaf 4
   * - ``im header a.fits``
     - ``myraf header a.fits --format json``
   * - ``im hedit a.fits OBSERVER --value Reader``
     - ``myraf hedit a.fits --key OBSERVER --value Reader``
   * - ``im stat a.fits``
     - ``myraf stat a.fits --format json``
   * - ``im value a.fits 519 107``
     - ``myraf value a.fits --xy 107 519 --format json``; now the column comes first
   * - ``im arith a.fits + 5 out``
     - ``myraf arith a.fits + 5 --output-dir out``
   * - ``im bin a.fits 2 4 out``
     - ``myraf bin a.fits --factor 4 2 --output-dir out``; now the columns come first
   * - ``im crop a.fits 10 20 300 200 out``
     - ``myraf crop a.fits --x 10 --y 20 --width 300 --height 200 --output-dir out``
   * - ``im rotate a.fits 90 out --degrees``
     - ``myraf rotate a.fits --degrees 90 --output-dir out``; the old one never worked
   * - ``im shift a.fits 3 5 out``
     - ``myraf shift a.fits --dx 3 --dy 5 --output-dir out``
   * - ``im align "*.fits" first.fits out``
     - ``myraf align "*.fits" --reference first.fits --output-dir out``
   * - ``im clean a.fits out --gain 1.6``
     - ``myraf clean a.fits --gain 1.6 --output-dir out``
   * - ``im show a.fits``
     - ``myraf show a.fits``
   * - ``im p2s a.fits 107 519``
     - ``myraf p2s a.fits --xy 107 519 --format json``
   * - ``im s2p a.fits 85.25 -2.45``
     - ``myraf s2p a.fits --ra 85.25 --dec -2.45 --format json``
   * - ``im map2sky a.fits``
     - ``myraf map2sky a.fits --format json``

There are commands for the rest of the work now, from combining to photometry: :doc:`cli/index`.

The window
----------

.. code-block:: bash

   pip install "myraf[gui]"
   myraf gui

``pip install myraf`` alone no longer brings the window, so that it can be left out on a server. The tools are in the menus at
the top and in the panel on the left, not in a menu under the right mouse button. As in Python, a tool changes the files
themselves, unless its form has a folder in *Save to*; it asks before the first time. :doc:`gui/index` goes through all of it.
