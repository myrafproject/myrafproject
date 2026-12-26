from __future__ import annotations

import math
import shutil
from logging import getLogger, Logger
from pathlib import Path
from typing import Optional, Union, List, Any, Tuple, Callable, Dict

import astroalign
import cv2
import numpy as np
import pandas as pd
from astropy import units
from astropy.coordinates import SkyCoord
from astropy.io import fits as fts
from astropy.io.fits.header import Header
from astropy.nddata import CCDData, block_reduce
from astropy.stats import sigma_clipped_stats
from astropy.visualization import ZScaleInterval
from astropy.wcs import FITSFixedWarning
from astroquery.astrometry_net import AstrometryNet
from astroquery.simbad import Simbad
from ccdproc import cosmicray_lacosmic, subtract_bias, subtract_dark, flat_correct
from matplotlib import pyplot as plt
from mpl_point_clicker import clicker
from photutils.detection import DAOStarFinder
from scipy import ndimage
from sep import extract as sep_extract, Background
from typing_extensions import Self

from .error import NothingToDo, AlignError, OverCorrection, CardNotFound, Unsolvable
from .headers import name_of, of_image, read_wcs, replace_wcs, to_save, transform_wcs, without_wcs
from .models import Data, NUMERICS
from .photometry import measure, measure_sky, ring_of
from .utils import Fixer, Check, without_warnings

__all__ = ["Fits"]


class Fits(Data):
    def __init__(self, file: Path, logger: Optional[Logger] = None) -> None:

        self.logger = getLogger(f"{self.__class__.__name__}") if logger is None else logger

        self.is_temp = False
        self.file = file

        if not file.exists():
            self.logger.error(f"The File ({self.file}) does not exist.")
            raise FileNotFoundError("File does not exist")

        self.ZMag = 25

    def __str__(self) -> str:
        return f"{self.__class__.__name__}(@: '{id(self)}', path:'{self.file}')"

    def __repr__(self) -> str:
        return self.__str__()
        # return f"{self.__class__.__name__}.from_path('{self.file}')"

    def __del__(self) -> None:
        if self.is_temp:
            self.logger.info("Deleting the temporary file")
            self.file.unlink()

    def __abs__(self) -> str:
        return str(self.file.absolute())

    def __add__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.add(other)

    def __radd__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.add(other)

    def __sub__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.sub(other)

    def __rsub__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.mul(-1).add(other)

    def __mul__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.mul(other)

    def __rmul__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.mul(other)

    def __truediv__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.div(other)

    def __rtruediv__(self, other: Union[Self, float, int]) -> Self:
        if not isinstance(other, (self.__class__, float, int)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, float or int")
            raise NotImplementedError

        return self.div(other).pow(-1)

    def flux_to_mag(self, flux: Union[int, float],
                    flux_error: Union[int, float],
                    exptime: Union[int, float]
                    ) -> Tuple[Union[int, float], Union[int, float]]:
        r"""
        Converts flux and flux error to magnitude and magnitude error

        Notes
        -----
        We use an approximation to calculate mag and merr
        see: https://github.com/spacetelescope/wfc3_photometry/blob/71a40892d665118d161da27465474778b4cf9f1f/photometry_tools/photometry_with_errors.py#L127

        .. math::
            mag = -2.5 * log(f) + 2.5 * log(t_e)

            m_{err} = 1.0857 \times \frac{f_e}{f}

        Where :math:`f` is flux, :math:`t_e` is exposure time, and :math:`f_e` is flux error.

        Parameters
        ----------
        flux : Union[int, float]
            measured flux
        flux_error : Union[int, float]
            measured flux error
        exptime : Union[int, float]
            exposure time

        Returns
        -------
        Tuple[Union[int, float], Union[int, float]]
            calculated magnitude and magnitude error. Both are `nan` when there is no light, which is a
            `flux` of `0` or below.
        """
        self.logger.info("Calculating Flux to Magnitude")

        if not flux > 0:
            return np.nan, np.nan

        mag = -2.5 * np.log10(flux)
        if exptime != 0:
            mag += 2.5 * np.log10(exptime)

        return mag + self.ZMag, 1.0857 * flux_error / flux

    @classmethod
    def from_image(cls, path: str) -> Self:
        """
        Creates a `Fits` object from the given image file

        Parameters
        ----------
        path : str
            path of the file as string

        Returns
        -------
        Fits
            a `Fits` object.

        Raises
        ------
        FileNotFoundError
            when the file does not exist
        ValueError
            when the file is not an image
        """
        if not Path(path).exists():
            raise FileNotFoundError(f"File {path} does not exist")

        # OpenCV cannot open every path on Windows, but it can read the bytes.
        # Without the flags it would reduce the image to 8 bits.
        content = np.fromfile(path, dtype=np.uint8)
        image = cv2.imdecode(content, cv2.IMREAD_ANYDEPTH | cv2.IMREAD_ANYCOLOR) if content.size else None
        if image is None:
            raise ValueError(f"{path} is not an image that can be read")

        if image.ndim == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        return cls.from_data_header(image)

    @classmethod
    def from_path(cls, path: str) -> Self:
        """
        Creates a `Fits` object from the given file `path` as string

        Parameters
        ----------
        path : str
            path of the file as string

        Returns
        -------
        Fits
            a `Fits` object.

        Raises
        ------
        FileNotFoundError
            when the file does not exist
        """
        return cls(Path(path))

    @classmethod
    def from_data_header(cls, data: Any,
                         header: Optional[Header] = None,
                         output: Optional[str] = None,
                         override: bool = False) -> Self:
        """
        Creates a `Fits` object th give `data` and `header`

        Parameters
        ----------
        data : Any
            the data as `np.ndarray`
        header : Header
            the header as `Header`
        output : str, optional
            the wanted file path.
            a temporary file will be created if it's `None`
        override : bool, default=False
            delete already existing file if `true`

        Returns
        -------
        Fits
            a `Fits` object.

        Raises
        ------
        FileExistsError
            when the file does exist and `override` is `False`
        """
        new_output = Fixer.output(output=output, override=override)

        if not cls.high_precision:
            data_type = Fixer.smallest_data_type(data)
            data = data.astype(data_type)

        if header is not None:
            header = to_save(header)

        fts.writeto(new_output, data, header=header, output_verify="silentfix")
        fits = cls.from_path(new_output)

        fits.is_temp = output is None
        return fits

    @classmethod
    def sample(cls) -> Self:
        """
        Creates a sample `Fits` object
        see: https://www.astropy.org/astropy-data/tutorials/FITS-images/HorseHead.fits


        Returns
        -------
        Fits
            a `Fits` object.
        """
        file = str(Path(__file__).parent / "sample.fits")
        data = fts.getdata(file)
        header = fts.getheader(file)
        return cls.from_data_header(data, header=header)

    def reset_zmag(self) -> None:
        """
        Resets Zmag value to 25

        Notes
        -----
        ZMag is the value added to calculated magnitude from flux.

        .. math::
            mag = ZMag + mag_c

        Where :math:`ZMag` is Zero Magnitude, :math:`mag_c` is calculated magnitude
        """
        self.logger.info("Resetting ZMag to 25")
        self.ZMag = 25

    @staticmethod
    def __image_index(hdus: fts.HDUList) -> int:
        """Where the image of the file is: in the first HDU that has one."""
        for index, hdu in enumerate(hdus):
            if hdu.is_image and hdu.shape:
                return index
        return 0

    def __image_header(self) -> Header:
        with fts.open(abs(self)) as hdus:
            index = self.__image_index(hdus)
            if index == 0:
                return hdus[0].header
            return of_image(hdus[0].header, hdus[index].header)

    def header(self) -> pd.DataFrame:
        """
        Returns headers of the fits file

        Returns
        -------
        pd.DataFrame
            the headers as dataframe
        """
        self.logger.info("Getting header")

        header = self.__image_header()

        return pd.DataFrame(
            {i: header[i] for i in header if isinstance(header[i], (bool, int, float, str))}, index=[0]).assign(
            image=[abs(self)]
        ).set_index("image")

    def data(self) -> Any:
        """
        returns the data of fits file

        Returns
        -------
        Any
            the data as `np.ndarray`

        Raises
        ------
        ValueError
            if the fits file is not an image
        """
        self.logger.info("Getting data")

        # A file that is mapped to memory can't be deleted on Windows
        with fts.open(abs(self), memmap=False) as hdus:
            image = hdus[self.__image_index(hdus)]
            if not image.is_image or image.data is None:
                self.logger.error("Unknown Fits type")
                raise ValueError("Unknown Fits type.  Maybe its a fits table and not an image.")

            return image.data.astype(float)

    def value(self, x: int, y: int) -> float:
        """
        Returns a value of asked coordinate

        Parameters
        ----------
        x : int
            x coordinate of asked pixel
        y: int
            y coordinate of asked pixel
        Returns
        -------
        float
            value of the x and y

        Raises
        ------
        IndexError
            when the x, y coordinate is out of boundaries
        """
        data = self.data()
        if not (0 <= x < data.shape[1] and 0 <= y < data.shape[0]):
            raise IndexError(f"({x}, {y}) is out of the image, which is {data.shape[1]} x {data.shape[0]} pixels")

        return float(data[y, x])

    def pure_header(self) -> Header:
        """
        Returns the `Header` of the file

        Returns
        -------
        Header
            the Header object of the file
        """
        self.logger.info("Getting header (as an astropy header object)")

        return self.__image_header()

    def ccd(self) -> CCDData:
        """
        Returns the CCDData of the given file

        Returns
        -------
        CDDData
            the CCDData of the file
        """
        self.logger.info("Getting CCDData")

        with fts.open(abs(self)) as hdus:
            index = self.__image_index(hdus)

        with without_warnings(FITSFixedWarning):
            ccd = CCDData.read(self.file, unit="adu", hdu=index)
        if index > 0:
            ccd.header.extend(without_wcs(self.__image_header()), unique=True)
        return ccd

    def __float_ccd(self) -> CCDData:
        """The data to calculate with. Types without a sign wrap around where a difference is below 0."""
        ccd = self.ccd()
        ccd.data = ccd.data.astype(float)
        return ccd

    def imstat(self) -> pd.DataFrame:
        """
        Returns statistics of the data

        Notes
        -----
        Stats are calculated using numpy and are:

        - number of pixels
        - mean
        - standard deviation
        - min
        - max

        Returns
        -------
        pd.DataFrame
            the statistics as dataframe
        """
        self.logger.info("Calculating image statistics")

        data = self.data()
        return pd.DataFrame(
            [
                [
                    abs(self), data.size, np.mean(data), np.std(data),
                    np.min(data), np.max(data)
                ]
            ],
            columns=["image", "npix", "mean", "stddev", "min", "max"]
        ).set_index("image")

    def cosmic_clean(self, output: Optional[str] = None,
                     override: bool = False, sigclip: float = 4.5,
                     sigfrac: float = 0.3, objlim: int = 5, gain: float = 1.0,
                     readnoise: float = 6.5, satlevel: float = 65535.0,
                     niter: int = 4, sepmed: bool = True,
                     cleantype: str = 'meanmask', fsmode: str = 'median',
                     psfmodel: str = 'gauss', psffwhm: float = 2.5,
                     psfsize: int = 7, psfk: Optional[Any] = None,
                     psfbeta: float = 4.765, gain_apply: bool = True) -> Self:
        """
        Clears cosmic rays from the fits file

        [1]: https://ccdproc.readthedocs.io/en/latest/api/ccdproc.cosmicray_lacosmic.html

        Parameters
        ----------
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.
        sigclip: float, default=4.5
            Laplacian-to-noise limit for cosmic ray detection.
            Lower values will flag more pixels as cosmic rays.
            Default: 4.5. see [1]
        sigfrac: float, default=0.3
            Fractional detection limit for neighboring pixels.
            For cosmic ray neighbor pixels, a Laplacian-to-noise
            detection limit of sigfrac * sigclip will be used.
            Default: 0.3. see [1]
        objlim: int, default=5
            Minimum contrast between Laplacian image
            and the fine structure image.
            Increase this value if cores of bright stars are
            flagged as cosmic rays.
            Default: 5.0. see [1]
        gain: float, default=1.5
            Gain of the image (electrons / ADU).
            We always need to work in electrons for cosmic ray detection.
            Default: 1.0 see [1]
        readnoise: float, default=6.5
            Read noise of the image (electrons).
            Used to generate the noise model of the image.
            Default: 6.5. see [1]
        satlevel: float, default=65535.0
            Saturation level of the image (electrons).
            This value is used to detect saturated stars and pixels at or
            above this level are added to the mask.
            Default: 65535.0. see [1]
        niter: int, default=4
            Number of iterations of the LA Cosmic algorithm to perform.
            Default: 4. see [1]
        sepmed: bool, default=True
            Use the separable median filter instead of the full median filter.
            The separable median is not identical to the full median filter,
            but they are approximately the same,
            the separable median filter is significantly faster,
            and still detects cosmic rays well.
            Note, this is a performance feature,
            and not part of the original L.A. Cosmic.
            Default: True. see [1]
        cleantype: str, default='meanmask'
            Set which clean algorithm is used:
            1) "median": The same as "medmask".
            2) "medmask": A masked 5x5 median filter.
            3) "meanmask": A masked 5x5 mean filter.
            4) "idw": A masked 5x5 inverse distance weighted interpolation.
            Default: "meanmask". see [1]
        fsmode: float, default='median'
            Method to build the fine structure image:
            1) "median": Use the median filter in the standard LA
            Cosmic algorithm.
            2) "convolve": Convolve the image with the psf kernel to
            calculate the fine structure image.
            Default: "median". see [1]
        psfmodel: str, default='gauss'
            Model to use to generate the psf kernel if fsmode == ‘convolve’
            and psfk is None.
            The current choices are Gaussian and Moffat profiles:
            - "gauss" and "moffat" produce circular PSF kernels.
            - The "gaussx" and "gaussy" produce Gaussian kernels in the x
            and y directions respectively.
            Default: "gauss". see [1]
        psffwhm: float, default=2.5
            Full Width Half Maximum of the PSF to use to generate the kernel.
            Default: 2.5. see [1]
        psfsize: int, default=7
            Size of the kernel to calculate.
            Returned kernel will have size psfsize x psfsize.
            psfsize should be odd.
            Default: 7. see [1]
        psfk: Any, optional
            PSF kernel array to use for the fine structure image
            if fsmode == 'convolve'. If None and fsmode == 'convolve',
            we calculate the psf kernel using psfmodel.
            Default: None. see [1]
        psfbeta: float, default=4.765
            Moffat beta parameter. Only used if fsmode=='convolve' and
            psfmodel=='moffat'.
            Default: 4.765.
        gain_apply: bool, default=True
            If True, return gain-corrected data, with correct units,
            otherwise do not gain-correct the data.
            Default is True to preserve backwards compatibility. see [1]

        Returns
        -------
        Fits
            Cleaned fits
        """
        self.logger.info("Cleaning the data")

        # The "median" of astroscrappy up to 1.3.0 reads memory that was never filled, and writes values near 0
        cleantype = cleantype.lower()
        if cleantype == "median":
            cleantype = "medmask"

        cleaned_data, _ = cosmicray_lacosmic(
            self.data(), sigclip=sigclip,
            sigfrac=sigfrac, objlim=objlim,
            gain=gain, readnoise=readnoise, satlevel=satlevel,
            niter=niter, sepmed=sepmed, cleantype=cleantype, fsmode=fsmode.lower(),
            psfmodel=psfmodel.lower(), psffwhm=psffwhm, psfsize=psfsize, psfk=psfk,
            psfbeta=psfbeta, gain_apply=gain_apply
        )

        return self.from_data_header(cleaned_data, header=self.pure_header(), output=output, override=override)

    def hedit(self, keys: Union[str, List[str]],
              values: Optional[Union[str, int, float, bool, List[Union[str, int, float, bool]]]] = None,
              comments: Optional[Union[str, List[str]]] = None, delete: bool = False, value_is_key: bool = False
              ) -> Self:
        """
        Edits header of the given file.

        Parameters
        ----------
        keys: str or List[str]
            Keys to be altered.
        values: Optional[Union[str, int, float, bool, List[Union[str, int, float, bool]]]], optional
            Values to be added.
            Would be ignored if delete is True.
        comments: Optional[ste, List[str]], optional
            Comments to be added. A keyword keeps its comment if none is given.
            Would be ignored if delete is True.
        delete: bool, optional
            Deletes the key from header if True.
        value_is_key: bool, optional
            Adds value of the key given in values if True. Would be ignored if
            delete is True.

        Returns
        -------
        Fits
            The same `Fits` object
        """
        self.logger.info("Editing header")
        if delete:
            if isinstance(keys, str):
                keys = [keys]

            with fts.open(abs(self), "update") as hdus:
                # An image in an extension has the keywords of the primary HDU, too
                headers = [hdus[index].header for index in {0, self.__image_index(hdus)}]
                for key in keys:
                    if not any(key in header for header in headers):
                        self.logger.info("Key does not exist")

                    for header in headers:
                        header.remove(key, ignore_missing=True)

        else:
            if values is None:
                self.logger.error("Delete is False and Value is not given")
                raise NothingToDo("Delete is False and Value is not given")

            keys_to_use, values_to_use, comments_to_use = Fixer.key_value_pair(keys, values, comments)

            if len(keys_to_use) != len(values_to_use):
                self.logger.error("List of keys and values must be equal in length")
                raise ValueError("List of keys and values must be equal in length")

            with fts.open(abs(self), "update") as hdus:
                primary, image = hdus[0].header, hdus[self.__image_index(hdus)].header
                for key, value, comment in zip(keys_to_use, values_to_use, comments_to_use):
                    if value_is_key:
                        value = image[value] if value in image else primary[value]

                    header = primary if key in primary and key not in image else image
                    header[key] = value
                    if comment is not None:
                        header.comments[key] = comment

        return self

    def save_as(self, output: str, override: bool = False) -> Self:
        """
        Saves the `Fits` file as output.

        Parameters
        ----------
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            New `Fits` object of saved fits file.

        Raises
        ------
        FileExistsError
            when the file does exist and `override` is `False`
        """
        self.logger.info("Saving the fits to as")

        # Replacing would delete the image before it is copied
        if output is not None and override and Path(output).exists() and Path(output).samefile(self.file):
            return self.__class__.from_path(output)

        new_output = Fixer.output(output=output, override=override)
        shutil.copy(self.file, new_output)
        return self.__class__.from_path(new_output)

    def add(self, other: Union[Self, float, int], output: Optional[str] = None, override: bool = False) -> Self:
        r"""
        Does Addition operation on the `Fits` object

        Notes
        -----
        It is able to add numeric values as other `Fits`

        - If other is numeric each element of the matrix will be added to the number.
        - If other is another `Fits` elementwise summation will be done.

        Parameters
        ----------
        other: Union[Self, float, int]
            Either a `Fits` object, float, or integer
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            New `Fits` object of saved fits file.

        Raises
        ------
        FileExistsError
            when the file does exist and `override` is `False`
        """
        self.logger.info("Making addition operation")

        if not isinstance(other, (float, int, self.__class__)):
            self.logger.error(f"Please provide either a {self.__class__} Object or a numeric value")
            raise ValueError(f"Please provide either a {self.__class__} Object or a numeric value")

        if isinstance(other, (float, int)):
            new_data = self.data() + other
        else:
            new_data = self.data() + other.data()

        return self.__class__.from_data_header(
            new_data, header=self.pure_header(),
            output=output, override=override
        )

    def sub(self, other: Union[Self, float, int], output: Optional[str] = None, override: bool = False) -> Self:
        """
        Does Subtraction operation on the `Fits` object

        Notes
        -----
        It is able to subtract numeric values as other `Fits`

        - If other is numeric each element of the matrix will be subtracted by the number.
        - If other is another `Fits` elementwise subtraction will be done.


        Parameters
        ----------
        other: Union[Self, float, int]
            Either a `Fits` object, float, or integer
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            New `Fits` object of saved fits file.

        Raises
        ------
        FileExistsError
            when the file does exist and `override` is `False`
        """
        self.logger.info("Making subtraction operation")

        if not isinstance(other, (float, int, self.__class__)):
            self.logger.error(f"Please provide either a {self.__class__} Object or a numeric value")
            raise ValueError(f"Please provide either a {self.__class__} Object or a numeric value")

        if isinstance(other, (float, int)):
            new_data = self.data() - other
        else:
            new_data = self.data() - other.data()

        return self.__class__.from_data_header(
            new_data, header=self.pure_header(),
            output=output, override=override
        )

    def mul(self, other: Union[Self, float, int], output: Optional[str] = None, override: bool = False) -> Self:
        """
        Does Multiplication operation on the `Fits` object

        Notes
        -----
        It is able to multiply numeric values as other `Fits`

        - If other is numeric each element of the matrix will be multiplied by the number.
        - If other is another `Fits` elementwise multiplication will be done.


        Parameters
        ----------
        other: Union[Self, float, int]
            Either a `Fits` object, float, or integer
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            New `Fits` object of saved fits file.

        Raises
        ------
        FileExistsError
            when the file does exist and `override` is `False`
        """
        self.logger.info("Making multiplication operation")

        if not isinstance(other, (float, int, self.__class__)):
            self.logger.error(f"Please provide either a {self.__class__} Object or a numeric value")
            raise ValueError(f"Please provide either a {self.__class__} Object or a numeric value")

        if isinstance(other, (float, int)):
            new_data = self.data() * other
        else:
            new_data = self.data() * other.data()

        return self.__class__.from_data_header(
            new_data, header=self.pure_header(),
            output=output, override=override
        )

    def div(self, other: Union[Self, float, int], output: Optional[str] = None, override: bool = False) -> Self:
        """
        Does Division operation on the `Fits` object

        Notes
        -----
        It is able to divide numeric values as other `Fits`

        - If other is numeric each element of the matrix will be divided by the number.
        - If other is another `Fits` elementwise division will be done.


        Parameters
        ----------
        other: Union[Self, float, int]
            Either a `Fits` object, float, or integer
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            New `Fits` object of saved fits file.

        Raises
        ------
        FileExistsError
            when the file does exist and `override` is `False`
        """
        self.logger.info("Making division operation")

        if not isinstance(other, (float, int, self.__class__)):
            self.logger.error(f"Please provide either a {self.__class__} Object or a numeric value")
            raise ValueError(f"Please provide either a {self.__class__} Object or a numeric value")

        if isinstance(other, (float, int)):
            new_data = self.data() / other
        else:
            new_data = self.data() / other.data()

        return self.__class__.from_data_header(
            new_data, header=self.pure_header(),
            output=output, override=override
        )

    def pow(self, other: Union[Self, float, int], output: Optional[str] = None, override: bool = False) -> Self:
        """
        Does Power operation on the `Fits` object

        Notes
        -----
        It is able to power to numeric values as other `Fits`

        - If other is numeric each element of the matrix will be raised by the number.
        - If other is another `Fits` elementwise power will be done.


        Parameters
        ----------
        other: Union[Self, float, int]
            Either a `Fits` object, float, or integer
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            New `Fits` object of saved fits file.

        Raises
        ------
        FileExistsError
            when the file does exist and `override` is `False`
        """
        self.logger.info("Making power operation")

        if not isinstance(other, (float, int, self.__class__)):
            self.logger.error(f"Please provide either a {self.__class__} Object or a numeric value")
            raise ValueError(f"Please provide either a {self.__class__} Object or a numeric value")

        if isinstance(other, (float, int)):
            new_data = self.data() ** other
        else:
            new_data = self.data() ** other.data()

        return self.__class__.from_data_header(
            new_data, header=self.pure_header(),
            output=output, override=override
        )

    def imarith(self, other: Union[Self, float, int], operand: str,
                output: Optional[str] = None, override: bool = False) -> Self:
        """
        Does Arithmetic operation on the `Fits` object

        Notes
        -----
        It is able to do operation with numeric values as other `Fits`

        - If other is numeric each element of the matrix will be processed by the number.
        - If other is another `Fits` elementwise operation will be done.


        Parameters
        ----------
        other: Union[Self, float, int]
            Either a `Fits`, `float`, or `int`
        operand: str
            operation as string. One of `["+", "-", "*", "/"]`
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            New `Fits` object of saved fits file.

        Raises
        ------
        ValueError
            when the given value is not `Fits`, `float`, or `int`
        ValueError
            when operand is not one of `["+", "-", "*", "/", "**", "^"]`
        """
        self.logger.info("Making an arithmetic operation")

        if not isinstance(other, (float, int, self.__class__)):
            self.logger.error(f"Please provide either a {self.__class__} Object or a numeric value")
            raise ValueError(f"Please provide either a {self.__class__} Object or a numeric value")

        Check.operand(operand)

        if operand == "+":
            return self.add(other, output=output, override=override)
        elif operand == "-":
            return self.sub(other, output=output, override=override)
        elif operand == "*":
            return self.mul(other, output=output, override=override)
        elif operand in ("**", "^"):
            return self.pow(other, output=output, override=override)
        else:
            return self.div(other, output=output, override=override)

    def align(self, reference: Self, output: Optional[str] = None,
              max_control_points: int = 50, min_area: int = 5,
              override: bool = False, detection_sigma: float = 5) -> Self:
        """
        Aligns the fits file with the given reference

        [1]: https://astroalign.quatrope.org/en/latest/api.html#astroalign.register

        Parameters
        ----------
        reference: Self
            The reference Image to be aligned as a Fits object.
        output: str, optional
            Path of the new fits file.
        max_control_points: int, default=50
            The maximum number of control point-sources to
            find the transformation. [1]
        min_area: int, default=5
            Minimum number of connected pixels to be considered a source. [1]
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.
        detection_sigma: float, default=5
            How many times the noise of the sky a source must be above it. [1]

        Returns
        -------
        Fits
            `Fits` object of aligned image.
        """
        self.logger.info("Aligning the image")

        if not isinstance(reference, self.__class__):
            self.logger.error(f"Other must be a {self.__class__}")
            raise ValueError(f"Other must be a {self.__class__}")

        try:
            data = self.data()
            reference_data = reference.data()

            t, _ = astroalign.find_transform(
                source=data,
                target=reference_data,
                max_control_points=max_control_points,
                min_area=min_area,
                detection_sigma=detection_sigma,
            )

            registered_image, _ = astroalign.apply_transform(
                t, data, reference_data, 0, False
            )

            header = transform_wcs(self.pure_header(), t.params[:2, :2], t.params[:2, 2])
            return self.__class__.from_data_header(
                registered_image, header=header,
                output=output, override=override
            )
        except Exception as e:
            self.logger.error(e)
            raise AlignError(e)

    def show(self, scale: bool = True, sources: Optional[pd.DataFrame] = None) -> None:
        """
        Shows the Image using matplotlib.

        Parameters
        ----------
        scale: bool, optional
            Scales the Image if True.
        sources: pd.DataFrame, optional
            Draws points on image if a list is given.
        """
        self.logger.info("Showing the image")

        zscale = ZScaleInterval() if scale else lambda x: x

        plt.imshow(zscale(self.data()), cmap="Greys_r")

        if sources is not None:
            plt.scatter(sources["xcentroid"], sources["ycentroid"])

        plt.xticks([])
        plt.yticks([])
        plt.show()

    def coordinate_picker(self, scale: bool = True) -> pd.DataFrame:
        """
        Shows the Image using matplotlib and returns a list of
        coordinates picked by user.

        Parameters
        ----------
        scale: bool, optional
            Scales the Image if True.

        Returns
        -------
        pd.DataFrame
            List of coordinates selected.
        """
        self.logger.info("Showing the image to pick some coordinates")

        zscale = ZScaleInterval() if scale else lambda x: x

        fig, ax = plt.subplots(constrained_layout=True)
        ax.imshow(zscale(self.data()), cmap="Greys_r")
        klkr = clicker(ax, ["source"], markers=["o"])
        plt.show()
        if len(klkr.get_positions()["source"]) == 0:
            return pd.DataFrame([], columns=["xcentroid", "ycentroid"])

        return pd.DataFrame(
            klkr.get_positions()["source"], columns=[
                "xcentroid", "ycentroid"])

    def solve_field(self, api_key: str, solve_timeout: int = 120,
                    force_image_upload: bool = False,
                    output: Optional[str] = None, override: bool = False
                    ) -> Self:
        """
        Solves filed for the given file.

        [1]: https://astroquery.readthedocs.io/en/latest/api/astroquery.astrometry_net.AstrometryNetClass.html
            #astroquery.astrometry_net.AstrometryNetClass.solve_from_image

        Parameters
        ----------
        api_key: str
            api_key of astrometry.net (https://nova.astrometry.net/api_help)
        solve_timeout: int, default=120
            solve timeout as seconds
        force_image_upload: bool, default=False
            If True, upload the image to astrometry.net even if it is possible to detect sources in the image locally.
            This option will almost always take longer than finding sources locally.
            It will even take longer than installing photutils and then rerunning this.
            Even if this is False the image will be uploaded unless photutils is installed.
            see: [1]
        output: str
            New path to save the file.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            `Fits` object of field solved image.

        Raises
        ------
        Unsolvable
            when the data is unsolvable or timeout. The message has the reason, such as a wrong API key
            or a lost connection
        """
        self.logger.info("Solving field")

        try:
            ast = AstrometryNet()
            ast.api_key = api_key
            wcs_header = ast.solve_from_image(
                abs(self), force_image_upload=force_image_upload, solve_timeout=solve_timeout
            )
        except TimeoutError as error:
            self.logger.error(error)
            raise Unsolvable(f"Cannot solve: astrometry.net gave no answer in {solve_timeout} seconds") from error
        except Exception as error:
            self.logger.error(error)
            raise Unsolvable(f"Cannot solve: {error}") from error

        if not wcs_header:
            self.logger.error("astrometry.net found no solution")
            raise Unsolvable("Cannot solve: astrometry.net found no solution for the image")

        header = replace_wcs(self.pure_header(), wcs_header)
        return self.__class__.from_data_header(self.data(), header=header, output=output, override=override)

    def solve_from(self, solved: Self, output: Optional[str] = None,
                   max_control_points: int = 50, min_area: int = 5,
                   override: bool = False) -> Self:
        """
        Solves the field with a solved image of the same field.

        The stars of the two images are matched, and the WCS of `solved` is moved to where
        they are on this image.

        Parameters
        ----------
        solved: Fits
            An image with a WCS.
        output: str, optional
            New path to save the file.
        max_control_points: int, default=50
            The maximum number of control point-sources to find the transformation.
        min_area: int, default=5
            Minimum number of connected pixels to be considered a source.
        override: bool, default=False
            If True will overwrite the new_path if a file is already exists.

        Returns
        -------
        Fits
            `Fits` object of field solved image.

        Raises
        ------
        Unsolvable
            when `solved` has no WCS, or not the same stars
        """
        self.logger.info("Solving field with another image")

        solution = solved.pure_header()
        if not read_wcs(solution).has_celestial:
            raise Unsolvable(f"{solved.file.name} has no WCS")

        try:
            t, _ = astroalign.find_transform(
                source=solved.data(), target=self.data(), max_control_points=max_control_points, min_area=min_area
            )
        except Exception as error:
            self.logger.error(error)
            raise Unsolvable(f"The stars of {self.file.name} are not found on {solved.file.name}") from error

        header = replace_wcs(self.pure_header(), transform_wcs(solution, t.params[:2, :2], t.params[:2, 2]))
        return self.__class__.from_data_header(self.data(), header=header, output=output, override=override)

    def zero_correction(self, master_zero: Self, output: Optional[str] = None,
                        override: bool = False, force: bool = False) -> Self:
        """
        Does zero correction of the data

        Parameters
        ----------
        master_zero : Self
            Zero file to be used for correction
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.
        force: bool, default=False
            Overcorrection flag

        Returns
        -------
        Fits
            Zero corrected `Fits` object

        Raises
        ------
        OverCorrection
            when the `Fits` object is already
            zero corrected and `force` is `False`
        """
        self.logger.info("Making zero correction on the image")

        if "MY-ZERO" not in self.header() or force:
            zero_corrected = subtract_bias(self.__float_ccd(), master_zero.__float_ccd())
            header = self.pure_header()
            header["MY-ZERO"] = name_of(master_zero.file)

            return self.__class__.from_data_header(
                zero_corrected.data, header=header,
                output=output, override=override
            )

        self.logger.error("This Data is already zero corrected")
        raise OverCorrection("This Data is already zero corrected")

    def dark_correction(self, master_dark: Self, exposure: Optional[str] = None, output: Optional[str] = None,
                        override: bool = False, force: bool = False) -> Self:
        """
        Does dark correction of the data

        Parameters
        ----------
        master_dark : Self
            Dark file to be used for correction
        exposure : str, optional
            header card containing exptime
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.
        force: bool, default=False
            Overcorrection flag

        Returns
        -------
        Fits
            Dark corrected `Fits` object

        Raises
        ------
        OverCorrection
            when the `Fits` object is already
            dark corrected and `force` is `False`
        """
        self.logger.info("Making dark correction on the image")

        if "MY-DARK" not in self.header() or force:
            if exposure is None:
                options = {"dark_exposure": 1 * units.s,
                           "data_exposure": 1 * units.s}
            else:
                if exposure not in self.header() or \
                        exposure not in master_dark.header():
                    self.logger.error(f"Key {exposure} not found in file, master_dark or both")
                    raise CardNotFound(f"Key {exposure} not found in file, master_dark or both")

                options = {
                    "dark_exposure": float(
                        master_dark.header()[exposure].values[0]) * units.s,
                    "data_exposure": float(
                        self.header()[exposure].values[0]) * units.s
                }

            dark_corrected = subtract_dark(
                self.__float_ccd(), master_dark.__float_ccd(),
                **options, scale=True
            )
            header = self.pure_header()
            header["MY-DARK"] = name_of(master_dark.file)

            return self.__class__.from_data_header(
                dark_corrected.data, header=header,
                output=output, override=override
            )

        self.logger.error("This Data is already dark corrected")
        raise OverCorrection("This Data is already dark corrected")

    def __flat(self, master_flat: Self, min_value: Optional[float]) -> CCDData:
        """The flat without values that the data can't be divided by."""
        flat = master_flat.__float_ccd()

        if min_value is None:
            bad = ~(flat.data > 0)
            if bad.all():
                self.logger.error("The flat has no light")
                raise ValueError("No pixel of the flat is above 0")
            # As ccdproc does with masked pixels: the mean of the others is a division by 1
            value, what = flat.data[~bad].mean(), "are 0 or below. The data stays as it is there"
        else:
            if not min_value > 0:
                self.logger.error("min_value must be above 0")
                raise ValueError(f"min_value must be above 0, it is {min_value}")
            bad = ~(flat.data >= min_value)
            value, what = min_value, f"are below {min_value}, which is used for them"

        if bad.any():
            self.logger.warning(f"{np.count_nonzero(bad)} pixels of the flat {name_of(master_flat.file)} {what}")
            flat.data = np.where(bad, value, flat.data)

        return flat

    def flat_correction(self, master_flat: Self, output: Optional[str] = None,
                        override: bool = False, force: bool = False,
                        min_value: Optional[float] = None) -> Self:
        """
        Does flat correction of the data

        Parameters
        ----------
        master_flat : Self
            Flat file to be used for correction
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.
        force: bool, default=False
            Overcorrection flag
        min_value: float, optional
            Lowest value of the flat; what is below it is set to it. If it is not given, pixels where the flat
            is 0 or below are left as they are. In both cases a warning tells how many pixels there are

        Returns
        -------
        Fits
            Flat corrected `Fits` object

        Raises
        ------
        OverCorrection
            when the `Fits` object is already
            flat corrected and `force` is `False`
        """
        self.logger.info("Making flat correction on the image")

        if "MY-FLAT" not in self.header() or force:
            flat_corrected = flat_correct(self.__float_ccd(), self.__flat(master_flat, min_value))
            header = self.pure_header()
            header["MY-FLAT"] = name_of(master_flat.file)

            return self.__class__.from_data_header(
                flat_corrected.data, header=header,
                output=output, override=override
            )

        self.logger.error("This Data is already flat corrected")
        raise OverCorrection("This Data is already flat corrected")

    def ccdproc(self, master_zero: Optional[Self] = None, master_dark: Optional[Self] = None,
                master_flat: Optional[Self] = None, exposure: Optional[str] = None, output: Optional[str] = None,
                override: bool = False, force: bool = False,
                min_value: Optional[float] = None) -> Self:
        """
        Does ccdproc correction of the data. can be zero, dark, or flat in any combination

        Parameters
        ----------
        master_zero : Optional[Self]
            Zero file to be used for correction
        master_dark : Optional[Self]
            Dark file to be used for correction
        master_flat : Optional[Self]
            Flat file to be used for correction
        exposure : str, optional
            header card containing exptime
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.
        force: bool, default=False
            Overcorrection flag
        min_value: float, optional
            Lowest value of the flat; what is below it is set to it. If it is not given, pixels where the flat
            is 0 or below are left as they are. In both cases a warning tells how many pixels there are

        Returns
        -------
        Fits
            ccd corrected `Fits` object
        """
        self.logger.info("Making ccd correction on the image")

        if all(each is None for each in [master_zero, master_dark, master_flat]):
            raise NothingToDo("None of master Zero, Dark, or Flat is not provided")

        corrected = self.__float_ccd()
        header = self.pure_header()
        if master_zero:
            if "MY-ZERO" not in self.header() or force:
                corrected = subtract_bias(corrected, master_zero.__float_ccd())
                header["MY-ZERO"] = name_of(master_zero.file)

        if master_dark:
            if "MY-DARK" not in self.header() or force:
                if exposure is None:
                    options = {"dark_exposure": 1 * units.s,
                               "data_exposure": 1 * units.s}
                else:
                    if exposure not in self.header() or \
                            exposure not in master_dark.header():
                        self.logger.error(f"Key {exposure} not found in file, master_dark or both")
                        raise CardNotFound(f"Key {exposure} not found in file, master_dark or both")

                    options = {
                        "dark_exposure": float(
                            master_dark.header()[exposure].values[0]) * units.s,
                        "data_exposure": float(
                            self.header()[exposure].values[0]) * units.s
                    }
                corrected = subtract_dark(
                    corrected, master_dark.__float_ccd(),
                    **options, scale=True
                )
                header["MY-DARK"] = name_of(master_dark.file)

        if master_flat:
            if "MY-FLAT" not in self.header() or force:
                corrected = flat_correct(corrected, self.__flat(master_flat, min_value))
                header["MY-FLAT"] = name_of(master_flat.file)

        return self.__class__.from_data_header(
            corrected.data, header=header,
            output=output, override=override
        )

    def background(self) -> Background:
        """
        Returns a `Background` object of the fits file.

        Returns
        -------
        Background
            background object of `Fits`
        """
        self.logger.info("Getting background")

        return Background(self.data())

    def daofind(self, sigma: float = 3.0, fwhm: float = 3.0, threshold: float = 5.0) -> pd.DataFrame:
        """
        Runs daofind to detect sources on the image.

        [1]: https://docs.astropy.org/en/stable/api/astropy.stats.sigma_clipped_stats.html

        [2]: https://photutils.readthedocs.io/en/stable/api/photutils.detection.DAOStarFinder.html

        Parameters
        ----------
        sigma: float, default=3
            The number of standard deviations to use for both the lower and
            upper clipping limit. These limits are overridden by sigma_lower
            and sigma_upper, if input.
            The default is 3. [1]
        fwhm: float, default=3
            The full-width half-maximum (FWHM) of the major axis of the
            Gaussian kernel in units of pixels. [2]
        threshold: float, default=5
            The absolute image value above which to select sources. [2]

        Returns
        -------
        pd.DataFrame
            List of sources found on the image.
        """
        self.logger.info("Extracting sources (daofind) from images")

        mean, median, std = sigma_clipped_stats(self.data(), sigma=sigma)
        daofind = DAOStarFinder(fwhm=fwhm, threshold=threshold * std)
        sources = daofind(self.data() - median)

        if sources is not None:
            return sources.to_pandas()

        return pd.DataFrame(
            [],
            columns=[
                "id", "xcentroid", "ycentroid", "sharpness", "roundness1",
                "roundness2", "npix", "sky", "peak", "flux", "mag"
            ]
        )

    def extract(self, detection_sigma: float = 5.0, min_area: float = 5.0) -> pd.DataFrame:
        """
        Runs astroalign._find_sources to detect sources on the image.

        Parameters
        ----------
        detection_sigma: float, default=5
            `thresh = detection_sigma * bkg.globalrms`
        min_area: float, default=5
            Minimum area

        Returns
        -------
        pd.DataFrame
            List of sources found on the image. It is empty when there is none.
        """
        self.logger.info("Extracting sources (sep_extract) from images")

        bkg = self.background()
        thresh = detection_sigma * bkg.globalrms
        sources = sep_extract(self.data() - bkg.back(), thresh,
                              minarea=min_area)
        sources.sort(order="flux")
        if len(sources) == 0:
            self.logger.warning("No source was found")

        return pd.DataFrame(
            sources,
        ).rename(columns={"x": "xcentroid", "y": "ycentroid"})

    def __photometry(self, packages: List[str], xs: NUMERICS, ys: NUMERICS, rs: NUMERICS,
                     headers: Optional[Union[str, list[str]]],
                     exposure: Optional[Union[str, float, int]],
                     annulus: Optional[Tuple[Union[float, int], Union[float, int]]],
                     gain: Union[str, float, int]) -> pd.DataFrame:
        """The photometry of `packages`, one after the other. The sky and the coordinates are the same for all."""
        the_header = self.header()

        def number(value: Union[str, float, int]) -> float:
            return float(the_header[value].iloc[0] if isinstance(value, str) else value)

        exposure_to_use = 0.0 if exposure is None else number(exposure)
        gain_to_use = number(gain)
        if not gain_to_use > 0:
            self.logger.error("The gain must be above 0")
            raise ValueError(f"The gain must be above 0, it is {gain_to_use}")

        new_xs, new_ys = Fixer.coordinate(xs, ys)
        new_rs = list(Fixer.aperture(rs))
        keys = list(Fixer.header(headers))
        cards = [the_header[key].iloc[0] if key in the_header else None for key in keys]

        data = self.data()
        sky = measure_sky(data, new_xs, new_ys, ring_of(annulus, new_rs))

        try:
            places = [(each.ra.degree, each.dec.degree) for each in self.pixels_to_skys(new_xs, new_ys)["sky"]]
        except Exception as e:
            self.logger.info(f"Could not get ra, dec. {e}")
            places = [(None, None)] * len(new_xs)

        tables = []
        for package in packages:
            table = []
            for new_r in new_rs:
                fluxes, errors, flags = measure(package, data, new_xs, new_ys, new_r, sky, gain_to_use)
                for x, y, (ra, dec), flux, error, flag, level, scatter in zip(
                        new_xs, new_ys, places, fluxes, errors, flags, sky[0], sky[1]):
                    snr = flux / error if error > 0 else np.nan
                    mag, mag_err = self.flux_to_mag(flux, error, exposure_to_use)
                    table.append([
                        abs(self), package, x, y, ra, dec, new_r, flux, error, flag, snr, mag, mag_err,
                        level, scatter, *cards
                    ])
            tables.append(pd.DataFrame(
                table,
                columns=[
                    "image", "package", "xcentroid", "ycentroid", "ra", "dec", "aperture",
                    "flux", "flux_error", "flag", "snr", "mag", "merr", "sky", "sky_rms", *keys
                ]
            ).set_index("image"))

        # pandas will treat columns without any value in another way, which makes no difference here
        with without_warnings(FutureWarning):
            return pd.concat(tables)

    def photometry_sep(self, xs: NUMERICS, ys: NUMERICS, rs: NUMERICS,
                       headers: Optional[Union[str, list[str]]] = None,
                       exposure: Optional[Union[str, float, int]] = None,
                       annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None,
                       gain: Union[str, float, int] = 1.0
                       ) -> pd.DataFrame:
        """
        Does a photometry using sep

        The sky is subtracted. `flux_error` has the noise of the star and of the sky, and `snr` is the
        flux divided by it. `sky` and `sky_rms` are the level and the scatter of a pixel of the sky.

        Parameters
        ----------
        xs: Union[float, int, List[Union[float, int]]]
            x coordinate(s)
        ys: Union[float, int, List[Union[float, int]]]
            y coordinate(s)
        rs: Union[float, int, List[Union[float, int]]]
            aperture(s)
        headers: Union[str, list[str]], optional
            Header keys to be extracted after photometry
        exposure: Union[str, float, int], optional
            Header key that contains or a numeric value of exposure time
        annulus: Tuple[float, float], optional
            Inner and outer radius of the ring around each star where the sky is measured. The ring begins
            5 pixels outside the largest aperture and is 10 pixels wide if it is not given
        gain: Union[str, float, int], default=1.0
            Header key that contains or a numeric value of the gain, in electrons per count. The noise of
            the light of the star depends on it

        Returns
        -------
        pd.DataFrame
            photometric data as dataframe

        Raises
        ------
        NumberOfElementError
            when `x` and `y` coordinates does not have the same length
        ValueError
            when `annulus` is not a ring, or `gain` is not above 0
        """
        self.logger.info("Doing photometry (sep) on the image")

        return self.__photometry(["sep"], xs, ys, rs, headers, exposure, annulus, gain)

    def photometry_phu(self, xs: NUMERICS, ys: NUMERICS, rs: NUMERICS,
                       headers: Optional[Union[str, list[str]]] = None,
                       exposure: Optional[Union[str, float, int]] = None,
                       annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None,
                       gain: Union[str, float, int] = 1.0
                       ) -> pd.DataFrame:
        """
        Does a photometry using photutils

        The sky is subtracted. `flux_error` has the noise of the star and of the sky, and `snr` is the
        flux divided by it. `sky` and `sky_rms` are the level and the scatter of a pixel of the sky.

        Parameters
        ----------
        xs: Union[float, int, List[Union[float, int]]]
            x coordinate(s)
        ys: Union[float, int, List[Union[float, int]]]
            y coordinate(s)
        rs: Union[float, int, List[Union[float, int]]]
            aperture(s)
        headers: Union[str, list[str]], optional
            Header keys to be extracted after photometry
        exposure: Union[str, float, int], optional
            Header key that contains or a numeric value of exposure time
        annulus: Tuple[float, float], optional
            Inner and outer radius of the ring around each star where the sky is measured. The ring begins
            5 pixels outside the largest aperture and is 10 pixels wide if it is not given
        gain: Union[str, float, int], default=1.0
            Header key that contains or a numeric value of the gain, in electrons per count. The noise of
            the light of the star depends on it

        Returns
        -------
        pd.DataFrame
            photometric data as dataframe

        Raises
        ------
        NumberOfElementError
            when `x` and `y` coordinates does not have the same length
        ValueError
            when `annulus` is not a ring, or `gain` is not above 0
        """
        self.logger.info("Doing photometry (photutils) on the image")

        return self.__photometry(["phu"], xs, ys, rs, headers, exposure, annulus, gain)

    def photometry(self, xs: NUMERICS, ys: NUMERICS, rs: NUMERICS,
                   headers: Optional[Union[str, list[str]]] = None,
                   exposure: Optional[Union[str, float, int]] = None,
                   annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None,
                   gain: Union[str, float, int] = 1.0
                   ) -> pd.DataFrame:
        """
        Does a photometry using both sep and photutils

        The sky is subtracted. `flux_error` has the noise of the star and of the sky, and `snr` is the
        flux divided by it. `sky` and `sky_rms` are the level and the scatter of a pixel of the sky.

        Parameters
        ----------
        xs: Union[float, int, List[Union[float, int]]]
            x coordinate(s)
        ys: Union[float, int, List[Union[float, int]]]
            y coordinate(s)
        rs: Union[float, int, List[Union[float, int]]]
            aperture(s)
        headers: Union[str, list[str]], optional
            Header keys to be extracted after photometry
        exposure: Union[str, float, int], optional
            Header key that contains or a numeric value of exposure time
        annulus: Tuple[float, float], optional
            Inner and outer radius of the ring around each star where the sky is measured. The ring begins
            5 pixels outside the largest aperture and is 10 pixels wide if it is not given
        gain: Union[str, float, int], default=1.0
            Header key that contains or a numeric value of the gain, in electrons per count. The noise of
            the light of the star depends on it

        Returns
        -------
        pd.DataFrame
            photometric data as dataframe

        Raises
        ------
        NumberOfElementError
            when `x` and `y` coordinates does not have the same length
        ValueError
            when `annulus` is not a ring, or `gain` is not above 0
        """
        self.logger.info("Doing photometry (sep and photutils) on the image")

        return self.__photometry(["sep", "phu"], xs, ys, rs, headers, exposure, annulus, gain)

    def shift(self, x: int, y: int, output: Optional[str] = None, override: bool = False) -> Self:
        """
        Shifts the data of `Fits` object

        Parameters
        ----------
        x: int
            x coordinate
        y: int
            y coordinate
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.

        Returns
        -------
        Fits
            shifted `Fits` object
        """
        self.logger.info("Shifting the image")
        set_value = np.median(self.data())
        shifted_data = np.roll(self.data(), x, axis=1)
        if x < 0:
            shifted_data[:, x:] = set_value
        elif x > 0:
            shifted_data[:, 0:x] = set_value

        shifted_data = np.roll(shifted_data, y, axis=0)
        if y < 0:
            shifted_data[y:, :] = set_value
        elif y > 0:
            shifted_data[0:y, :] = set_value

        header = transform_wcs(self.pure_header(), offset=(x, y))
        return self.from_data_header(shifted_data, header=header,
                                     output=output, override=override)

    def rotate(self, angle: Union[float, int],
               output: Optional[str] = None, override: bool = False) -> Self:
        """
        Rotates the data of `Fits` object

        Parameters
        ----------
        angle: float, int
            rotation angle (radians)
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.

        Returns
        -------
        Fits
            rotated `Fits` object
        """
        self.logger.info("Rotating the image")
        set_value = np.median(self.data())

        angle_degree = math.degrees(angle)
        data = ndimage.rotate(self.data(), angle_degree, reshape=False, cval=set_value)

        # ndimage turns the image around the centre of its middle pixel
        cos, sin = math.cos(angle), math.sin(angle)
        matrix = np.array([[cos, sin], [-sin, cos]])
        centre = (np.array(data.shape[::-1]) - 1) / 2
        header = transform_wcs(self.pure_header(), matrix, centre - matrix @ centre)
        return self.__class__.from_data_header(data, header=header, output=output, override=override)

    def crop(self, x: int, y: int, width: int, height: int,
             output: Optional[str] = None, override: bool = False) -> Self:
        """
        Crop the data of `Fits` object

        Parameters
        ----------
        x: int
            x coordinate of top left
        y: int
            y coordinate of top left
        width: int
            Width of the cropped image
        height: int
            Height of the cropped image
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.

        Returns
        -------
        Fits
            cropped `Fits` object

        Raises
        ------
        IndexError
            when the data is empty after cropping
        """
        self.logger.info("Cropping the image")

        data = self.data()[y:y + height, x:x + width]

        if data.size == 0:
            raise IndexError("Out of boundaries")

        header = transform_wcs(self.pure_header(), offset=(-x, -y))
        return self.__class__.from_data_header(data, header=header, output=output, override=override)

    def bin(self, binning_factor: Union[int, List[int]], func: Callable[[Any], float] = np.mean,
            output: Optional[str] = None, override: bool = False) -> Self:
        """
        Bin the data of `Fits` object

        Parameters
        ----------
        binning_factor: Union[int, List[int]]
            binning factor; one for both axes, or [x, y]
        func: Callable[[Any], float], default `np.mean`
            the function to be used on merge
        output: str, optional
            Path of the new fits file.
        override: bool, default=False
            If True will overwrite the output if a file is already exists.

        Returns
        -------
        Fits
            binned `Fits` object

        Raises
        ------
        ValueError
            when the `binning_factor` is wrong
        ValueError
            when the `binning_factor` is big
        """
        self.logger.info("Binning the image")
        if isinstance(binning_factor, int):
            binning_factor_to_use = [binning_factor] * 2
        else:
            if len(binning_factor) != 2:
                raise ValueError("Binning Factor must be a list of 2 integers")
            binning_factor_to_use = binning_factor
        try:
            binned_data = block_reduce(self.data(), tuple(binning_factor_to_use)[::-1], func=func)
        except ValueError:
            raise ValueError("Big value")

        # A new pixel is at the mean of the ones it is made of
        scale = 1 / np.array(binning_factor_to_use)
        header = transform_wcs(self.pure_header(), np.diag(scale), (scale - 1) / 2)
        return self.__class__.from_data_header(binned_data, header=header, output=output, override=override)

    def pixels_to_skys(self, xs: Union[List[Union[int, float]], int, float],
                       ys: Union[List[Union[int, float]], int, float]) -> pd.DataFrame:
        """
        Calculate Sky Coordinate of given Pixel

        Parameters
        ----------
        xs: Union[List[Union[int, float]], int, float]
            x coordinate(s) of pixel
        ys: Union[List[Union[int, float]], int, float]
            y coordinate(s) of pixel

        Returns
        -------
        pd.DataFrame
            Dataa frame of pixel and sky coordinates

        Raises
        ------
        ValueError
            when the length of xs and ys is not equal
        Unsolvable
            when header does not contain WCS solution

        """
        self.logger.info("Calculating pixels to skys")

        xs_to_use = xs if isinstance(xs, list) else [xs]
        ys_to_use = ys if isinstance(ys, list) else [ys]

        if len(xs_to_use) != len(ys_to_use):
            raise ValueError("xs and ys must be equal in length")

        data = []

        w = read_wcs(self.pure_header())

        for x, y in zip(xs_to_use, ys_to_use):
            sky = w.pixel_to_world(x, y)
            if not isinstance(sky, SkyCoord):
                raise Unsolvable("Plate is not solved")

            data.append([abs(self), x, y, sky])

        return pd.DataFrame(
            data,
            columns=["image", "xcentroid", "ycentroid", "sky"]
        ).set_index("image")

    def skys_to_pixels(self, skys: Union[List[SkyCoord], SkyCoord]) -> pd.DataFrame:
        """
        Calculate Pixel Coordinate of given Sky

        Parameters
        ----------
        skys: Union[List[SkyCoord], SkyCoord]
            x coordinate(s) of pixel

        Returns
        -------
        pd.DataFrame
            Dataa frame of pixel and sky coordinates

        Raises
        ------
        Unsolvable
            when header does not contain WCS solution

        """
        self.logger.info("Calculating skys to pixels")

        skys_to_use = skys if isinstance(skys, list) else [skys]

        data = []

        w = read_wcs(self.pure_header())

        for sky in skys_to_use:
            try:
                pixels = w.world_to_pixel(sky)
            except ValueError:
                raise Unsolvable("Plate is not solved")
            if np.isnan(pixels).any():
                raise Unsolvable("Plate is not solved")

            data.append([abs(self), sky, float(pixels[0]), float(pixels[1])])

        return pd.DataFrame(
            data,
            columns=["image", "sky", "xcentroid", "ycentroid"]
        ).set_index("image")

    def map_to_sky(self):
        """
        Returns sources on the image from Simbad

        Returns
        -------
        pd.DataFrame
            Dataa frame of names, pixel, and sky coordinates

        Raises
        ------
        Unsolvable
            when header does not contain WCS solution

        """
        header = self.pure_header()
        nx = header["NAXIS1"]
        ny = header["NAXIS2"]
        # the centre of the first pixel is 0, so its edge is at -0.5
        left, right, bottom, top = -0.5, nx - 0.5, -0.5, ny - 0.5
        polygon = self.pixels_to_skys([left, left, right, right], [bottom, top, top, bottom])
        polygon_sstr = ", ".join(f"{each.ra.deg:.8f}, {each.dec.deg:.8f}" for each in polygon.sky.to_list())

        query = f"SELECT main_id, ra, dec FROM basic WHERE 1 = CONTAINS(POINT('ICRS', ra, dec), POLYGON('ICRS', {polygon_sstr}))"
        results = Simbad.query_tap(query)
        data: Dict[str, List[Any]] = {
            "name": [],
            "sky": [],
            "xcentroid": [],
            "ycentroid": [],
        }
        for each in results.to_pandas().to_numpy():
            sky = SkyCoord(each[1], each[2], unit="deg")
            x, y = self.skys_to_pixels(sky)[["xcentroid", "ycentroid"]].iloc[0].to_list()
            if not (left <= x <= right and bottom <= y <= top):
                continue
            data["name"].append(each[0])
            data["sky"].append(sky)
            data["xcentroid"].append(x)
            data["ycentroid"].append(y)

        return pd.DataFrame(data)
