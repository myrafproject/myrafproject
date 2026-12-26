.. _fitsarray_photometry:

photometry
==========

Performs photometry using both ``sep`` and ``photutils``.

------------

.. method:: FitsArray.photometry(xs: NUMERICS, ys: NUMERICS, rs: NUMERICS, headers: Optional[Union[str, list[str]]] = None, exposure: Optional[Union[str, float, int]] = None, annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None, gain: Union[str, float, int] = 1.0) -> pd.DataFrame

    Performs photometry using both ``sep`` and ``photutils``.

    **Parameters**

        ``xs`` : ``Union[float, int, List[Union[float, int]]]``
            x coordinate(s) for the photometry.

        ``ys`` : ``Union[float, int, List[Union[float, int]]]``
            y coordinate(s) for the photometry.

        ``rs`` : ``Union[float, int, List[Union[float, int]]]``
            Aperture size(s) for the photometry.

        ``headers`` : ``Union[str, list[str]]``, optional
            Header keys to be extracted after performing photometry.

        ``exposure`` : ``Union[str, float, int]``, optional
            Header key that contains the exposure time or a numeric value of exposure time.

        ``annulus`` : ``Tuple[float, float]``, optional
            Inner and outer radius of the ring around each star where the sky is measured. The ring begins 5 pixels outside the largest aperture and is 10 pixels wide if it is not given.

        ``gain`` : ``Union[str, float, int]``, default ``1.0``
            Header key that contains or a numeric value of the gain, in electrons per count. The noise of the light of the star depends on it.

    **Returns**

        ``pd.DataFrame``
            A DataFrame containing the photometric data.

            The sky is subtracted from ``flux``. ``flux_error`` has the noise of the star and of the sky, and ``snr`` is ``flux`` divided by ``flux_error``. ``sky`` and ``sky_rms`` are the level and the scatter of a pixel of the sky. ``mag`` and ``merr`` are empty for a star without light.

    **Raises**

        ``NumberOfElementError``
            When ``xs`` and ``ys`` coordinates do not have the same length.

        ``ValueError``
            Raised when ``annulus`` is not a ring, or ``gain`` is not above 0.

------------

Example:
________

.. code-block:: python

    from myraflib import FitsArray

    fa = FitsArray.sample()
    phot = fits.photometry([10, 10], [20 , 20], [10, 15, 16], annulus=(20, 30), gain="GAIN")
