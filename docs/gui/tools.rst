Other tools
===========

:menuselection:`Help --> Find a tool…` (:kbd:`Ctrl+K`) finds everything that is in the menus. Type a part of its name, or of
what it does, such as "dark" or "airmass", and press :kbd:`Return`.

These are in the menu :guilabel:`Tools`. It also has :ref:`Import pictures, video or cube <tool-import>`
and :ref:`Convert <tool-convert>`.

.. _tool-arithmetic:

Arithmetic
----------

:menuselection:`Tools --> Arithmetic` adds, subtracts, multiplies, divides, or raises to a power, as IRAF's ``imarith``. The
other side is one of these:

- *Number*: the same for all images.
- *Image*: one image for all of them.
- *Group*: the first image with the first of the group, the second with the second, and so on. This needs as many images as
  you have selected.

*The other way round* puts the other side first. A line in the form says what will be done, for example "each image − 100".

On the command line: :doc:`/cli/arith`.

.. _tool-observatories:

Observatories
-------------

:menuselection:`Tools --> Observatories` keeps your observatories, for the :ref:`tool-header-calculator` and the command
line. Write its name, latitude, longitude and height, and press :guilabel:`Add`. Astropy already knows many large ones: look
for yours in the list first.

On the command line: :doc:`/cli/observatory`.

.. _tool-analyze-storage:

Analyze storage
---------------

Results that are too large for the memory go to temporary files, which are deleted when they are no longer needed. After a
crash they can be left behind. MYRaf deletes them when it starts the next time.

If you would rather look at them first, take the tick from *Delete leftovers when MYRaf starts*. After a crash,
:menuselection:`Tools --> Analyze storage` then lists them: :guilabel:`Restore` saves the finished images to a folder, and
:guilabel:`Delete` removes them.

The status "other computer" means that another computer uses the same folder, for example on a network drive. Its images can
be restored too. Only that computer deletes them, because they may still be in use there.

On the command line: :doc:`/cli/analyze`.

.. _tool-settings:

Settings
--------

:menuselection:`Tools --> Settings` (:kbd:`Ctrl+,`) has what belongs to no tool, or to several. A change is kept at once;
there is nothing to press.

- *Theme* changes the colours.
- *Ask before the files themselves are changed* is worth keeping on: it holds for every tool, and for Hedit too.
- *Workers* is how many files are worked on at the same time. *Memory* is how much of the free memory a result may use
  before it goes to temporary files, and *Folder* is where these are. :ref:`Combine <tool-combine>` reads as much of its files
  at a time as *Memory* allows.
- *Align, Shift and Rotate* has how these three work out :ref:`values between pixels <resampling>`. Tick
  *As IRAF (exact pixels, slower)* here once, and all three give IRAF’s pixels from then on.
- *astrometry.net key* and *Simbad server* are for :ref:`tool-astrometry` and :ref:`tool-wcs`.

The library and the command line use the same settings (:doc:`/api/config`, :doc:`/cli/config`), but not the options of the
tools: a command starts with its own defaults, whatever was used last in the window.

.. _tool-log:

Log
---

:menuselection:`Tools --> Log` shows what MYRaf did, with the time, and every message and error. Filter it by words, or see
only the errors. If something goes wrong, :guilabel:`Copy` takes it to your
`problem report <https://github.com/myrafproject/myrafproject/issues>`_. *Log* in the settings says how much is written.
