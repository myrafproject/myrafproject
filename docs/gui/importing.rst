Files and groups
================

Importing
---------

Choose :menuselection:`File --> Import files…` and take one file or several. Each time you import, the files become a new
group in the list on the left. MYRaf reads them once for their statistics: open the row of a file to see *npix*, *mean*,
*stddev*, *min* and *max*.

The list only points to your files. Nothing is copied, and if you remove a file from the list, it stays on the disk. The
list is empty again the next time you start MYRaf.

If you press :guilabel:`Cancel` while files are being imported, those already read still make a group. A file that cannot be
read is left out, and a message names it.

A file can have several images, for example one for each CCD of a camera. Then each image has a row of its own, with the
number of its extension, as in IRAF, and its name, such as ``mosaic.fits[2]  im2``. You can use each like any other image. A tool
that changes one leaves the rest of the file as it is, and copies of the images of one file go into one file again.

Selecting
---------

A click selects a file or a group. :kbd:`Ctrl` and :kbd:`Shift` with a click select several: either groups, or files of one
group.

Groups
------

A right click on a group, or the menu :guilabel:`Edit`, has these:

- *Rename group*, also with :kbd:`F2`.
- *Merge groups* puts the files of all selected groups into the first one.
- *Group by…* splits a group by its headers. This is the quickest way to sort a night by filter, by exposure or by kind of
  image. The window that opens lists every keyword, with the number of different values it has in the group. Tick
  ``FILTER``, and each filter gets a group of its own. Tick two keywords, and each combination of their values does.
- *Remove group* takes the group off the list. *Remove from group*, in the menu of a file, does the same for files.

.. figure:: /images/gui-groups.png
   :alt: The Group by window with two keywords ticked, and the list of files with the groups they make
   :align: center

   *Group by…* with ``IMAGETYP`` and ``FILTER``, and the groups it makes.

.. _tool-import:

Import pictures, video or cube
------------------------------

:menuselection:`Tools --> Import pictures, video or cube` makes FITS files from something else. Choose in *From* what you
have:

- *pictures*, such as PNG, JPEG and TIFF: each makes one image, in grey. :guilabel:`Add…` chooses them.
- *a video*: each frame makes one image, with its own time in the header. *Starts at* is the time of the first frame, in
  UTC. If it is empty, MYRaf takes the time it shows there in grey: the date in the video or, without one, when the file was
  last changed.
- *a FITS cube*: each plane makes one image, with the header of the cube and its own time or wavelength. MYRaf shows in grey
  what the cube says about it. If the times are not in the cube, or are wrong, give the time of the first plane in
  *Starts at*, and the seconds from one plane to the next in *Step (s)*. :ref:`cube-planes` has the details.

*Save to* is the folder for the new files, and is always needed. They appear in the list as a new group.

On the command line these are :doc:`/cli/from-image`, :doc:`/cli/from-video` and :doc:`/cli/from-cube`.
