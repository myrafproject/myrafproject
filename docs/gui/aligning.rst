Aligning, cropping and binning
==============================

These tools are in the menu :guilabel:`Geometry`. They change the files themselves, unless you choose a folder in *Save to*.
The WCS of an image stays right: a star has the same RA and Dec before and after.

.. _tool-align:

Align
-----

:menuselection:`Geometry --> Align` moves, turns and scales the images, so that each star is on the same pixel in all of
them. You need this before you combine images of a field. To measure stars you do not: :ref:`Photometry <tool-photometry>`
can follow them.

- *Reference* is the image the others are brought to. If it is empty, that is the first of the files.
- *Match by* *stars* compares the patterns of the stars, and needs no WCS. *WCS* works for images that have one, also if
  they have few stars.
- The other options are the same for Align, Shift and Rotate, and are explained :ref:`below <resampling>`.

On the command line: :doc:`/cli/align`.

.. _tool-shift:

Shift
-----

:menuselection:`Geometry --> Shift` moves the images. *x shift* is to the right and *y shift* up, in pixels; negative
numbers go the other way. Parts of a pixel are possible.

On the command line: :doc:`/cli/shift`.

.. _tool-rotate:

Rotate
------

:menuselection:`Geometry --> Rotate` turns the images about their centre, counter-clockwise by the *Angle* in degrees. The
image keeps its size, so its corners are cut.

On the command line: :doc:`/cli/rotate`.

.. _resampling:

Values between pixels
~~~~~~~~~~~~~~~~~~~~~

Align, Shift and Rotate have to work out values between the pixels.

- *Interpolant* says how. *linear* is a good choice. *spline3* keeps stars sharper, but can leave dark rings around bright
  ones. Some, such as *sinc (as IRAF)*, exist only as IRAF has them: choosing one also ticks the next option.
- *As IRAF (exact pixels, slower)* works them out as IRAF’s ``imshift``, ``rotate`` and ``geotran`` do.
- *Boundary* says what goes where the image had no pixels: the *nearest* pixel at the edge, a *constant*, or the image
  mirrored (*reflect*) or repeated (*wrap*).

The three tools share these options: what you use in one is there in the others the next time. They are also in
:ref:`Settings <tool-settings>`. The commands do not follow them, so that a script gives the same pixels everywhere: there,
IRAF’s pixels need ``--match-iraf``.

.. _tool-crop:

Crop
----

:menuselection:`Geometry --> Crop` keeps a part of the images. Press :guilabel:`Draw on image` and drag over the part to
keep. Drag an edge or a corner to change it, or the inside to move it. You can also type the numbers: *First x* and
*First y* are the first column and row that stay, counted from 0. The same part is taken from every file you have selected.

On the command line: :doc:`/cli/crop`.

.. _tool-bin:

Bin
---

:menuselection:`Geometry --> Bin` joins blocks of pixels into one, for example 2 *Along x* and 2 *Along y*. *Method* says if
the new pixel gets the *average* of the block or its *sum*.

On the command line: :doc:`/cli/bin`.
