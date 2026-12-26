Settings and observatories
==========================

.. automodule:: myraflib.config
   :no-members:

Settings
--------

.. list-table::
   :header-rows: 1
   :widths: 32 24 44

   * - Name
     - Default
     - What it is
   * - ``workers``
     - ``0``
     - How many processes share a batch; 0 is half as many as the computer has CPUs.
   * - ``memory.fraction``
     - ``0.5``
     - The share of the free memory that a batch may fill. Beyond it, images go to :doc:`temporary files <temp>`.
   * - ``temp.folder``
     - empty
     - The folder for temporary files; empty is the system's own. Several computers may use the same one.
   * - ``temp.auto_clean``
     - ``True``
     - Whether to delete what a crash left there.
   * - ``temp.low_free``
     - ``0.1``
     - MYRaf warns about such leftovers when less than this share of the disk is free.
   * - ``temp.min_share``
     - ``0.05``
     - It does so only if they take at least this share of the disk.
   * - ``api_key``
     - empty
     - Your key for `nova.astrometry.net <https://nova.astrometry.net>`_, which ``solve_field`` needs.
   * - ``edit.wcs.simbad_server``
     - ``simbad.cds.unistra.fr``
     - The Simbad server that ``map_to_sky`` asks. ``simbad.harvard.edu`` is a copy of it, for when it does not answer.
   * - ``log.level``
     - ``INFO``
     - The least important messages that the window keeps in its log.

The rest are the window's: how it looks, and what its forms start with. ``config.keys()`` and ``myraf config show`` list
them all.

The methods
-----------

.. autoclass:: Config()
   :members:

.. autodata:: config
   :no-value:

Names
-----

.. autodata:: SETTINGS_FILE
.. autodata:: SIMBAD_SERVER
.. autodata:: SECRETS
