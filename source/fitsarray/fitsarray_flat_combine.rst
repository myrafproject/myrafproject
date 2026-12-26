.. _fitsarray_flat_combine:

flat_combine
============

Combines ``FitsArray`` to a ``Fits`` optimized for flat combining.

------------

.. method:: FitsArray.flat_combine(method: str = "median", clipping: Optional[str] = None, weights: Optional[Union[List[str], List[Union[float, int]]]] = None, output: Optional[str] = None, override: bool = False) -> Fits

    Combines ``FitsArray`` to a ``Fits`` optimized for flat combining.

    **Parameters**

        ``method`` : ``str``
            Method of combination. Either "average", "mean", or "median".

        ``clipping`` : ``str``, optional
            Clipping method (same as rejection in IRAF). Either "sigma" or "minmax". ``sigma`` leaves out values that are more than 3 sigma from the median. ``minmax`` leaves out the lowest and the highest value of each pixel. Both need at least 3 images.

        ``weights`` : ``Union[List[str], List[Union[float, int]]]``, optional
            Weights to be applied before combining. If None, [1, ...] will be used. The median does not use them, which gives a warning.

        ``output`` : ``str``, optional
            New path to save the files.

        ``override`` : ``bool``, default=False
            If True, delete the already existing file.

    **Returns**

        ``Fits``
            The combined ``Fits``.

    **Raises**

        ``ValueError``
            When the number of weights is not equal to the number of FITS files.

        ``ValueError``
            When the method is not either "average", "mean", "median", or "sum".

        ``ValueError``
            When the clipping is not either "sigmaclip" or "minmax".

------------

Example:
________

.. code-block:: python

    from myraflib import FitsArray

    fa = FitsArray.sample()
    combined = fa.flat_combine()
