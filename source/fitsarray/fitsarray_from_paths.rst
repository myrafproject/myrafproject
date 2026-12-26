.. _fitsarray_from_paths:

from_paths
==========

Create a ``FitsArray`` from paths as a list of strings.

------------

.. method:: FitsArray.from_paths(cls, paths: List[str], logger: Optional[Logger] = None, verbose: bool = False, on_error: str = "raise") -> Self

    Create a ``FitsArray`` from paths as a list of strings.

    **Notes**

    This method combines multiple FITS files into a single ``FitsArray`` object.

    **Parameters**

        ``paths`` : ``List[str]``
            A list of paths to the FITS files as strings.

        ``logger`` : ``Optional[Logger]``
            An optional logger for logging messages during the operation.

        ``verbose`` : ``bool``, optional, default=False
            If set to ``True``, additional information will be displayed during processing.

        ``on_error`` : ``str``, optional, default="raise"
            What to do with a file that does not exist, and when an operation fails for an image: ``"raise"`` an ``ImageError``, or ``"skip"`` the image.

    **Returns**

        ``FitsArray``
            The ``FitsArray`` created from the list of FITS files.

    **Raises**

        ``NumberOfElementError``
            Raised when the number of FITS files is 0.

        ``ImageError``
            Raised when a file does not exist and ``on_error`` is ``"raise"``.


------------

Example:
________

.. code-block:: python

    from myraflib import FitsArray

    fa = FitsArray.from_paths(["PATH/TO/FILE_1", "PATH/TO/FILE_2"])
