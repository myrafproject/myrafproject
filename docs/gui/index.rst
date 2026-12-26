The window
==========

.. code-block:: bash

   myraf gui

This needs the packages that come with ``myraf[gui]``. :doc:`/start` shows how to install them, and takes you through a
first image.

.. image:: /images/window.png
   :alt: MYRaf's window: the list of files on the left, an image with marked stars, the Photometry form and a table

- The list on the left has your files, in groups. **What you select there is what the tools work on.**
- The large area holds the images, the tools and the tables, each in a window of its own.
- The tools are in the menus :guilabel:`Calibrate`, :guilabel:`Geometry`, :guilabel:`Measure`, :guilabel:`Header` and
  :guilabel:`Tools`. The five buttons at the left edge open the same menus.
- The bar at the bottom shows what is being done, and the position and value under the mouse.

This guide goes by task:

- :doc:`importing`: open files, sort them into groups, and make FITS files from pictures or a video
- :doc:`viewing`: zoom, colours, several images as frames, two images side by side
- :doc:`calibrating`: combine zeros, darks and flats, correct the images, remove cosmic rays
- :doc:`aligning`: align, shift, rotate, crop and bin
- :doc:`measuring`: statistics, finding stars, photometry, light curves, sky positions
- :doc:`tables`: sort, filter, export and plot what was measured
- :doc:`headers`: see and edit headers, and work out JD, HJD, BJD and airmass
- :doc:`tools`: arithmetic, settings, observatories, the log
- :doc:`keys`: every key, and what the mouse does

.. toctree::
   :hidden:

   importing
   viewing
   calibrating
   aligning
   measuring
   tables
   headers
   tools
   keys

.. _using-a-tool:

Using a tool
------------

#. Select the files in the list, or a group for all of its files.
#. Open the tool from its menu. The line at the bottom of its window says what it will work on, for example "applies to 4
   image(s)". It follows the list, so you can still change the selection.
#. Set the options. Keep the mouse on one for a moment to read what it does. Tools that remember their options have
   :guilabel:`Defaults`, which puts them back.
#. Press :guilabel:`Run`.

.. important::

   A tool that changes images has the field *Save to*. If it is empty, the tool changes **the files themselves**. It asks
   before the first time. If you choose a folder there, your files stay as they are: the changed copies go to that folder,
   and appear in the list as a new group. If some of them are in the folder already, it asks whether to replace them. The
   old ones are replaced when all the new ones are ready.

What a tool measures opens as a table, which :doc:`tables` describes.

You can go on working while a tool runs. The bar at the bottom shows how far it is, and :guilabel:`Cancel` there stops it;
the files that are finished are kept. Tools run one after the other: if you start a second one, it waits.

Tools remember their options for the next time, once you have pressed :guilabel:`Run`. They do not remember what belongs to
one set of images: a shift, an angle, the part to crop, the master images, the positions.

While files are imported or grouped, or their headers are changed, a small window with :guilabel:`Cancel` stays in front
until that is done. If it has to wait for a tool that is running, it says so, and you can go on working.

Short messages appear at the bottom right, errors in red. A click closes one, and :ref:`the log <tool-log>` keeps them all.

Arranging the windows
---------------------

:menuselection:`Window --> Tile` puts the windows side by side, :menuselection:`Window --> Cascade` one over the other, and
:menuselection:`Window --> Tabs` shows them as tabs. A right click on the empty area has these three as well.
:menuselection:`Window --> Close all` closes all windows, but no file: the list stays.

:menuselection:`View --> Tool panel` hides the buttons at the left edge, or shows them again, and
:menuselection:`View --> Full screen` uses the whole screen. The size of the window is kept for the next time. The colours
are a setting: *Theme* in :ref:`Settings <tool-settings>`.
