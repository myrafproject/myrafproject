.. _home:
.. MYRaf documentation master file, created by
   sphinx-quickstart on Thu Sep 26 12:03:32 2024.
   You can adapt this file completely to your liking, but it should at least
   contain the root `toctree` directive.

MYRaf documentation
===================

``MYRaf`` is software for the reduction and photometry of astronomical images. It has a window, commands for the terminal, and a Python library. MYRaf was an interface for IRAF once. MYRaf 3 needs neither IRAF nor PyRAF: it uses Astropy, Astroquery, and many other Python packages, and Qt for the window. MYRaf is free software and distributed with a GPLv3 license.

Installation
------------

The installation of MYRaf can be accomplished through the Python package manager by executing the following command:

.. code-block:: bash

    pip install myraf

For further information, including source code, please visit the project's homepage.



.. toctree::
   :numbered:
   :maxdepth: 1
   :caption: Contents:

   introduction
   motivation
   understanding
   fits/fits
   fitsarray/fitsarray
   cli/cli
   example
   gui