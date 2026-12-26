The command line
================

.. code-block:: text

   myraf COMMAND FILES --options

Each command does one thing to one file or to many. ``myraf --help`` lists the commands, and ``myraf bin --help`` says the same
about one as its page here. :doc:`common` explains what they share, above all when a command changes your files, and
:doc:`completion` how the :kbd:`Tab` key can finish what you type.

The examples use images like the sample that comes with MYRaf. This makes it:

.. code-block:: bash

   python -c "from myraflib import Fits; Fits.sample().save('horsehead.fits')"

.. toctree::
   :hidden:

   common
   header
   hselect
   hedit
   group
   history
   hcalc
   show
   value
   stat
   arith
   bin
   crop
   rotate
   shift
   align
   combine
   ccdproc
   clean
   background
   extract
   daofind
   phot
   p2s
   s2p
   map2sky
   solve
   from-image
   from-video
   from-cube
   from-adv
   convert
   config
   observatory
   analyze
   completion
   gui

Headers
-------

.. commands:: header hselect hedit group history hcalc

Looking at images
-----------------

.. commands:: show value stat

Changing images
---------------

.. commands:: arith bin crop rotate shift align

Calibrating
-----------

.. commands:: combine ccdproc clean

Measuring
---------

.. commands:: background extract daofind phot

Sky positions
-------------

.. commands:: p2s s2p map2sky solve

Making FITS files
-----------------

.. commands:: from-image from-video from-cube from-adv

Making other files
------------------

.. commands:: convert

MYRaf itself
------------

.. commands:: config observatory analyze completion gui
