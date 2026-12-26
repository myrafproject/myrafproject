.. _fits_photometry:

photometry
==========

Performs photometry using both ``sep`` and ``photutils``.

------------

.. method:: Fits.photometry(xs: NUMERICS, ys: NUMERICS, rs: NUMERICS, headers: Optional[Union[str, list[str]]] = None, exposure: Optional[Union[str, float, int]] = None, annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None, gain: Union[str, float, int] = 1.0) -> pd.DataFrame

    Performs photometry using both ``sep`` and ``photutils``.

    **Parameters**

        - **xs** (``Union[float, int, List[Union[float, int]]]``):
            x coordinate(s) of the sources.

        - **ys** (``Union[float, int, List[Union[float, int]]]``):
            y coordinate(s) of the sources.

        - **rs** (``Union[float, int, List[Union[float, int]]]``):
            aperture radius(es) for the photometry.

        - **headers** (``Union[str, list[str]], optional``):
            Header keys to be extracted after photometry.

        - **exposure** (``Union[str, float, int], optional``):
            Header key that contains or a numeric value of exposure time.

        - **annulus** (``Tuple[float, float], optional``):
            Inner and outer radius of the ring around each star where the sky is measured. The ring begins 5 pixels outside the largest aperture and is 10 pixels wide if it is not given.

        - **gain** (``Union[str, float, int], default=1.0``):
            Header key that contains or a numeric value of the gain, in electrons per count. The noise of the light of the star depends on it.

    **Returns**

        ``pd.DataFrame``
            A DataFrame containing the photometric data.

            The sky is subtracted from ``flux``. ``flux_error`` has the noise of the star and of the sky, and ``snr`` is ``flux`` divided by ``flux_error``. ``sky`` and ``sky_rms`` are the level and the scatter of a pixel of the sky. ``mag`` and ``merr`` are empty for a star without light.

    **Raises**

        - **NumberOfElementError**
            Raised when the ``x`` and ``y`` coordinates do not have the same length.

        - **ValueError**
            Raised when ``annulus`` is not a ring, or ``gain`` is not above 0.



------------

Example:
________

.. code-block:: python

    from myraflib import Fits

    fits = Fits.sample()

    phot = fits.photometry([10, 10], [20 , 20], [10, 15, 16], annulus=(20, 30), gain="GAIN")
