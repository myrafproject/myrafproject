Headers and times
=================

These tools are in the menu :guilabel:`Header`.

.. _tool-header:

Header
------

:menuselection:`Header --> Header` shows the headers of the selected files as a :doc:`table <tables>`. You can filter it,
for example with ``EXPTIME``, to compare one keyword in all files. The other choices are:

- *MYRaf’s history: what MYRaf did to the files*: each operation with its options and time, oldest first.
- *All history* has what other programs wrote as well.
- *Cards: every card as text* shows the header as it is in the file, with ``COMMENT`` and ``HISTORY``.

On the command line: :doc:`/cli/header` and :doc:`/cli/history`.

.. _tool-hselect:

Hselect
-------

:menuselection:`Header --> Hselect` lists only the keywords you choose, one row for each file and keyword. Tick them in the
list, which shows the keywords and values of the file you clicked last. You can also type one and press :kbd:`Return`.

On the command line: :doc:`/cli/hselect`.

.. _tool-hedit:

Hedit
-----

:menuselection:`Header --> Hedit` (:kbd:`Ctrl+E`) changes headers. The table has the header of the file you clicked last.

.. figure:: /images/gui-hedit.png
   :alt: The Hedit window with the header of a file and the fields for the key, the value and the comment
   :align: center

.. important::

   Hedit changes the files themselves, in all files you have selected, not only in the one shown. The line at the bottom
   says how many. It asks before the first change, unless you chose "Don't ask again" here or in another tool. A value that
   you delete or replace cannot be brought back. The question is in :menuselection:`Tools --> Settings`, too.

- To change a value, click its row, write the new one in *Value* and press :guilabel:`Add/Update`.
- To add a keyword, write its name in *Key*. A number, true or false is stored as such, and anything else as text.
- *Value from key* copies the value of another keyword. Each file gets its own, so this also moves a value to a new name.
- :guilabel:`Delete` (:kbd:`Del`) removes the selected rows from the files.

Keywords that describe the pixels, such as ``NAXIS`` and ``BITPIX``, are not shown and cannot be changed.

On the command line: :doc:`/cli/hedit`.

.. _tool-header-calculator:

Header calculator
-----------------

:menuselection:`Header --> Header calculator` does two things.

*JD, HJD, BJD, airmass and altitude* works these out for the middle of each exposure. An empty field shows in grey what is
used instead, mostly from the header:

- *Target* is where the telescope pointed: a position, a keyword, or the name of an object, which is looked up online.
- *Observatory* is a name from the list, or latitude, longitude and height. Longitudes are positive to the east. If the one
  in your headers is positive to the west, tick *SITELONG and LONG-OBS are positive to the west*.
- *Exposure* is a keyword or a number of seconds.

The values are only shown, unless you tick *Write them to the headers: MY-JD, MY-HJD, MY-BJD, MY-ARMSS*.

*Move a time* adds or subtracts some time, for a clock that was wrong or a camera that wrote local time. It leaves the old
keyword as it is, and writes the new time to the one in *Write to*.

On the command line: :doc:`/cli/hcalc`.
