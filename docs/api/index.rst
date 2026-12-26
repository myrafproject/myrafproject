The Python library
==================

``from myraflib import Fits, FitsArray`` is all that most scripts need.

.. toctree::
   :maxdepth: 1

   fits
   fitsarray
   config
   temp
   errors
   protocol

The rest is for programs that are written on the library, as the window and the command line of MYRaf are. They use
nothing else of it. Modules whose names begin with ``_`` can change in any version.

.. toctree::
   :maxdepth: 1

   choices
   positions
   files
   tables
   utils

.. currentmodule:: myraflib

.. autofunction:: version_string
