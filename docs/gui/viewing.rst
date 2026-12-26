Looking at images
=================

Opening an image
----------------

- A double-click on a file shows it in the image window that is active, or in a new one if there is none. With :kbd:`Shift`
  it always opens a new one.
- *Display*, in the menu of a file or with :kbd:`Return`, always opens a new window. If you have selected several files, or
  a group, they all open in one window, as :ref:`frames <frames>`.

.. figure:: /images/gui-viewer.png
   :alt: An image window with its lines of information, the overview, the magnifier, the scale buttons and the colour bar
   :align: center

   The mouse is on a star: its value and its RA and Dec are at the top, and the magnifier shows it large.

The lines at the top are about the pixel under the mouse:

- *Value* is the value of the pixel, and *Image* its position. Positions count from 0; IRAF and DS9 count from 1
  (:ref:`more <positions>`).
- *WCS* has its RA and Dec (ICRS), if the image has a WCS.
- *View* has the zoom and the angle, and *Frame* says which frame this is.

Beside them are the whole image, with a frame around the part you see, and a magnifier. In a small window these parts are
left out, so that the image stays large. They come back when there is room.

:kbd:`Ctrl+C` copies the position under the mouse, with its RA and Dec. A right click on the image has *Copy position* as
well.

Moving and zooming
------------------

The wheel zooms at the mouse, and dragging moves the image. You can also drag in the small image at the top. On a touchpad,
two fingers move the image, and moving them apart or together zooms.

The button :guilabel:`zoom` shows the buttons for this: :guilabel:`fit` shows the whole image, and :guilabel:`1:1` gives
each pixel of the image one of the screen. :guilabel:`↻90`, :guilabel:`flip x` and :guilabel:`flip y` turn and mirror it.
:guilabel:`reset` puts all of this back.

These buttons, like those for the scale and the colours, change only what you see, never the file. To turn or cut the images
themselves, see :doc:`aligning`.

Brightness and colours
----------------------

- :guilabel:`scale` chooses which values are black and which are white: :guilabel:`zscale`, as in IRAF and DS9, is good for
  faint things, :guilabel:`minmax` takes the lowest and the highest value, and :guilabel:`99%` leaves out the most extreme
  ones. :guilabel:`log`, :guilabel:`sqrt`, :guilabel:`asinh` and the others change how the values between are spread.
- :guilabel:`color` has the colour maps. *invert* turns one around: dark stars on a bright sky.
- Dragging with the right button changes the contrast. :guilabel:`reset`, under :guilabel:`zoom`, undoes it.

The bar under the image shows which colour a value has.

The next image window starts with the scale, the limits and the colours you chose last. Those that are open keep theirs.

.. _frames:

Several images as frames
------------------------

An image window can hold any number of images. Under :guilabel:`frame` are the buttons to step through them and to play them
like a film. The keys are :kbd:`Left` and :kbd:`Right` for one step, and :kbd:`Space` to play and to pause. The number
beside the buttons is the speed, in frames per second.

:guilabel:`blink` (:kbd:`B`) switches between this image and the next, again and again. A thing that moves, or that changes
its brightness, is easy to see this way.

All frames have the same limits, so a brighter image looks brighter. *per frame*, under :guilabel:`scale`, works them out
for each frame instead.

Comparing two images
--------------------

Select two files and choose :menuselection:`View --> Compare`. They stand side by side, and what you do to one happens to
the other. The mouse is shown on both, and *Value* has both values and their difference.

.. figure:: /images/gui-compare.png
   :alt: Two images of the same stars side by side, and their difference
   :align: center

   Two images of one field and their difference, with one star that changed.

- :guilabel:`A − B` shows the difference as well, if the images have the same size.
- :guilabel:`swap` exchanges the two.
- Both have the limits of the first one. *per image* gives each its own.

The images are compared pixel by pixel. If the stars are not at the same place in both, :ref:`align <tool-align>` them
first.

.. _save-picture:

Saving a picture
----------------

:menuselection:`View --> Save picture…` writes what the image window shows to a PNG, JPEG or PDF file: the same part of the
image, with its colours and with the marks on it. :kbd:`Ctrl+S` and a right click on the image do the same. The picture has as
many pixels as the image has on your screen, so make the window larger for a larger picture. From two images side by side you
get one picture, with their names above them.

On the command line, :doc:`/cli/show` opens an image in a window, or draws it to a file.
