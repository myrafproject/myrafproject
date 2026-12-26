from __future__ import annotations

import re
from functools import partial

from tqdm import tqdm

from glob import glob
from logging import getLogger, Logger
from pathlib import Path
from typing import List, Union, Any, Optional, Iterable, Iterator, Dict, Callable, Tuple

import cv2
import numpy as np
import pandas as pd
from astropy.coordinates import SkyCoord
from astropy.io.fits.header import Header
from astropy.nddata import CCDData
from astropy.time import Time
from astropy.visualization import ZScaleInterval
from ccdproc import Combiner
from matplotlib import pyplot as plt, animation
from sep import Background
from typing_extensions import Self

from .error import ImageError, NumberOfElementError, OverCorrection, Unsolvable, NothingToDo
from .fits import Fits
from .headers import EXPOSURES, name_of
from .models import DataArray, NUMERICS
from .utils import Fixer, Check, outliers

__all__ = ["FitsArray"]


class FitsArray(DataArray):
    """
    Many images, for the same operation on all of them.

    Parameters
    ----------
    fits_list : List[Fits]
        the images
    logger : Logger, optional
        The logger
    verbose : bool, default=False
        Show more
    on_error : str, default="raise"
        what to do when an operation fails for an image: "raise" stops with an `ImageError` that
        names the file, and "skip" goes on without the image.

    Attributes
    ----------
    skipped : List[ImageError]
        the images that the last operation left out, with the reason. An array that is the
        result of an operation has them, too.
    """

    def __init__(self, fits_list: List[Fits], logger: Optional[Logger] = None, verbose: bool = False,
                 on_error: str = "raise") -> None:

        Check.on_error(on_error)
        self.on_error = on_error
        self.skipped: List[ImageError] = []

        self.logger = getLogger(f"{self.__class__.__name__}") if logger is None else logger

        fits_list = [
            each
            for each in fits_list
            if isinstance(each, Fits)
        ]

        if len(fits_list) < 1:
            self.logger.error("No image was provided")
            raise NumberOfElementError("No image was provided")

        self.fits_list = fits_list

        self.verbose = verbose

    def __str__(self) -> str:
        return f"{self.__class__.__name__}(@: '{id(self)}', nof:'{len(self)}')"

    def __repr__(self) -> str:
        return self.__str__()

    def __iter__(self) -> Iterator[Fits]:
        for x in self.fits_list:
            yield x

    def __getitem__(self, key: Union[int, slice]) -> Union[Fits, Self]:

        if isinstance(key, int):
            return self.fits_list[key]
        elif isinstance(key, slice):
            return self.__class__(self.fits_list[key], **self.__options())

        self.logger.error("Wrong slice")
        raise ValueError("Wrong slice")

    def __delitem__(self, key) -> None:
        del self.fits_list[key]

    def __len__(self) -> int:
        return len(self.fits_list)

    def __abs__(self) -> List[str]:
        return [str(fits.file.absolute()) for fits in self]

    def __add__(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]) -> Self:
        if not isinstance(other, (self.__class__, Fits, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.add(other)

    def __radd__(self, other: Union[Self, float, int, List[Union[Fits, float, int]]]) -> Self:

        if not isinstance(other, (self.__class__, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.add(other)

    def __sub__(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]) -> Self:
        if not isinstance(other, (self.__class__, Fits, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.sub(other)

    def __rsub__(self, other: Union[Self, float, int, List[Union[Fits, float, int]]]) -> Self:
        if not isinstance(other, (self.__class__, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.mul(-1).add(other)

    def __mul__(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]) -> Self:
        if not isinstance(other, (self.__class__, Fits, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.mul(other)

    def __rmul__(self, other: Union[Self, float, int, List[Union[Fits, float, int]]]) -> Self:
        if not isinstance(other, (self.__class__, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.mul(other)

    def __truediv__(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]) -> Self:
        if not isinstance(other, (self.__class__, Fits, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.div(other)

    def __rtruediv__(self, other: Union[Self, float, int, List[Union[Fits, float, int]]]) -> Self:
        if not isinstance(other, (self.__class__, float, int, List)):
            self.logger.error(f"Other must be either {self.__class__.__name__}, Fits, float or int")
            raise NotImplementedError

        return self.div(other).pow(-1)

    def __options(self) -> Dict[str, Any]:
        """What an array hands on to the ones that are made of it."""
        return {"logger": self.logger, "verbose": self.verbose, "on_error": self.on_error}

    def __verbosify(self, name: str) -> Any:
        """The images, with a progress bar if the user wants to see more."""
        return tqdm(self, desc=f"{name} - Processing files") if self.verbose else self

    def __each(self, name: str, function: Callable[..., Any], *lists: Iterable[Any]) -> List[Any]:
        """
        Call `function` with each image and the items of `lists` that belong to it.

        All operations go through here, so that an image for which one fails is never left out
        without the user knowing: see `on_error`.
        """
        self.skipped = []
        results = []
        for fits, *values in zip(self.__verbosify(name), *lists):
            try:
                results.append(function(fits, *values))
            except NumberOfElementError:
                # Coordinates of different lengths are wrong for every image
                raise
            except Exception as error:
                failed = ImageError(abs(fits), error)
                self.logger.error(failed)
                if self.on_error == "raise":
                    raise failed from error
                self.skipped.append(failed)

        return results

    def __map(self, name: str, function: Callable[..., Fits], output: Optional[str], *lists: Iterable[Any]) -> Self:
        """The array of the images that `function` makes of each image, its output file and `lists`."""
        results = self.__each(name, function, Fixer.outputs(output, self), *lists)
        if not results:
            raise NumberOfElementError(f"{name} failed for all images. The first one is {self.skipped[0]}")

        fits_array = self.__class__(results, **self.__options())
        fits_array.skipped = list(self.skipped)
        return fits_array

    def __correct(self, name: str, function: Callable[..., Fits], output: Optional[str]) -> Self:
        """As `__map`, but an image that is corrected already stays as it is."""

        def corrected(fits: Fits, out: Optional[str]) -> Fits:
            try:
                return function(fits, out)
            except OverCorrection:
                return fits

        return self.__map(name, corrected, output)

    def __table(self, name: str, function: Callable[[Fits], pd.DataFrame]) -> pd.DataFrame:
        """The tables that `function` makes of each image as a single one."""
        tables = self.__each(name, function)
        return pd.concat(tables) if tables else pd.DataFrame()

    def __solved_table(self, name: str, function: Callable[[Fits], pd.DataFrame]) -> pd.DataFrame:
        """As `__table`, for what needs a WCS."""
        try:
            table = self.__table(name, function)
        except ImageError as failed:
            if isinstance(failed.error, Unsolvable):
                raise Unsolvable(str(failed)) from failed
            raise

        if len(self.skipped) == len(self):
            raise Unsolvable("None of images were solvable")
        return table

    @classmethod
    def from_video(cls, path: str, start_time: Optional[Union[Time, float]] = None,
                   logger: Optional[Logger] = None, verbose: bool = False,
                   on_error: str = "raise") -> Self:
        """
        Creates a `FitsArray` from frames of a video.

        Parameters
        ----------
        path : str
            path of the file as string
        start_time: Time or float, optional
            time of the first frame, a number is a Julian date. `MY-RELJD` of each frame is counted from
            it, or from 0 if it is not given
        logger: Logger, optional
            The logger
        verbose: bool, default=False
            Show more
        on_error: str, default="raise"
            what to do when an operation fails
            for an image: "raise" an `ImageError`, or "skip" the image

        Returns
        -------
        FitsArray
            a `FitsArray` object.

        Raises
        ------
        FileNotFoundError
            when the file does not exist
        ValueError
            when the file is not a video, does not have a frame rate, or `start_time` is not a time
        """
        Fits.high_precision = cls.high_precision

        if not Path(path).exists():
            raise FileNotFoundError(f"{path} does not exist")

        try:
            start = 0.0 if start_time is None else float(getattr(start_time, "jd", start_time))
        except (TypeError, ValueError):
            raise ValueError(f"start_time must be a Time or a Julian date, not {start_time!r}") from None

        cap = cv2.VideoCapture(path)
        frames: List[Fits] = []
        try:
            success, frame = cap.read()
            if not success:
                raise ValueError(f"{path} cannot be read as a video")

            fps = cap.get(cv2.CAP_PROP_FPS)
            if not fps > 0:
                raise ValueError(f"{path} does not have a frame rate, so the time of its frames is not known")

            while success:
                gray_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                fits_frame = Fits.from_data_header(np.array(gray_frame))
                fits_frame.hedit(["MY-RELJD", "MY-EXPTM"], [start + len(frames) / (fps * 86400), 1 / fps])
                frames.append(fits_frame)
                success, frame = cap.read()
        finally:
            cap.release()

        return cls(frames, logger=logger, verbose=verbose, on_error=on_error)

    @classmethod
    def from_paths(cls, paths: List[str], logger: Optional[Logger] = None, verbose: bool = False,
                   on_error: str = "raise") -> Self:
        """
        Create a `FitsArray` from paths as list of strings

        Parameters
        ----------
        paths : List[str]
            list of fits file paths
        logger: Logger, optional
            The logger
        verbose: bool, default=False
            Show more
        on_error: str, default="raise"
            what to do with a file that does not exist, and when an operation fails
            for an image: "raise" an `ImageError`, or "skip" the image

        Returns
        -------
        FitsArray
            the `FitsArray` created from list of fits files

        Raises
        ------
        NumberOfElementError
            when the number of fits files is 0
        ImageError
            when a file does not exist and `on_error` is "raise"
        """
        Check.on_error(on_error)
        Fits.high_precision = cls.high_precision

        files = []
        skipped = []
        for path in map(Path, paths):
            try:
                files.append(Fits(path))
            except FileNotFoundError as error:
                failed = ImageError(str(path), error)
                if on_error == "raise":
                    raise failed from error
                skipped.append(failed)

        fits_array = cls(files, logger=logger, verbose=verbose, on_error=on_error)
        fits_array.skipped = skipped
        return fits_array

    @classmethod
    def from_pattern(cls, pattern: str, logger: Optional[Logger] = None, verbose: bool = False,
                     on_error: str = "raise") -> Self:
        """
        Create a `FitsArray` from patterns. The files are sorted by name.

        Parameters
        ----------
        pattern : str
            the pattern that can be interpreted by glob
        logger: Logger, optional
            The logger
        verbose: bool, default=False
            Show more
        on_error: str, default="raise"
            what to do with a file that does not exist, and when an operation fails
            for an image: "raise" an `ImageError`, or "skip" the image

        Returns
        -------
        FitsArray
            the `FitsArray` created from pattern

        Raises
        ------
        NumberOfElementError
            when the number of fits files is 0
        """
        return cls.from_paths(sorted(glob(pattern)), logger=logger, verbose=verbose, on_error=on_error)

    @classmethod
    def sample(cls, numer_of_samples: int = 10, logger: Optional[Logger] = None, verbose: bool = False,
               on_error: str = "raise") -> Self:
        """
        Creates a sample `FitsArray` object
        see: https://www.astropy.org/astropy-data/tutorials/FITS-images/HorseHead.fits

        Parameters
        ----------
        numer_of_samples : int, default=10
            number of `Fits` in `FitsArray`
        logger: Logger, optional
            The logger
        verbose: bool, default=False
            Show more
        on_error: str, default="raise"
            what to do when an operation fails
            for an image: "raise" an `ImageError`, or "skip" the image

        Returns
        -------
        FitsArray
            a `FitsArray` object.
        """
        Fits.high_precision = cls.high_precision
        fits_objects = [Fits.sample().shift(i * 10, i * 10) for i in range(numer_of_samples)]
        return cls(fits_objects, logger=logger, verbose=verbose, on_error=on_error)

    def files(self):
        return [fits.file.absolute().__str__() for fits in self.__verbosify("files")]

    def merge(self, other: Self) -> None:
        """
        Merges two `FitsArray`s to create another `FitsArray`

        Parameters
        ----------
        other : FitsArray
            the other `FitsArray` to append to this one
        """
        self.logger.info("Merging")

        if not isinstance(other, self.__class__):
            self.logger.error(f"Other must be a {self.__class__.__name__}")
            raise ValueError(f"Other must be a {self.__class__.__name__}")

        self.fits_list.extend(other.fits_list)

    def append(self, other: Fits) -> None:
        """
        Appends a `Fits` to a `FitsArray`

        Parameters
        ----------
        other : Fits
            the other `Fits` to append to `FitsArray`
        """
        self.logger.info("Appending")

        if not isinstance(other, Fits):
            self.logger.error(f"Other must be a {self.__class__.__name__}")
            raise ValueError(f"Other must be a {self.__class__.__name__}")

        self.fits_list.append(other)

    def header(self) -> pd.DataFrame:
        """
        Returns headers of the fits files

        Returns
        -------
        pd.DataFrame
            the headers as dataframe
        """
        self.logger.info("Getting header")

        return self.__table("header", lambda fits: fits.header())

    def data(self) -> List[Any]:
        """
        returns the data of fits files

        Returns
        -------
        List[Any]
            the list of data as `np.ndarray`
        """
        self.logger.info("Getting data")

        return self.__each("data", lambda fits: fits.data())

    def value(self, x: int, y: int) -> pd.DataFrame:
        """
        Returns a table of values of asked coordinate

        Parameters
        ----------
        x : int
            x coordinate of asked pixel
        y: int
            y coordinate of asked pixel
        Returns
        -------
        pd.DataFrame
            table of values of asked coordinate
        """

        data = self.__each("value", lambda fits: [abs(fits), fits.value(x, y)])

        return pd.DataFrame(
            data, columns=["image", "value"]
        ).set_index("image")

    def pure_header(self) -> List[Header]:
        """
        Returns the `Header` of the files

        Returns
        -------
        Header
            the list of Header object of the files
        """
        self.logger.info("Getting header (as an astropy header object)")

        data = []

        for fits in self.__verbosify("pure_header"):
            data.append(fits.pure_header())

        return data

    def ccd(self) -> List[CCDData]:
        """
        Returns the CCDData of the given files

        Returns
        -------
        List[CDDData]
            the list of CCDData of the files
        """
        self.logger.info("Getting CCDData")

        data = []

        for each in self:
            data.append(each.ccd())

        return data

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

        stats = []
        for fits in self.__verbosify("imstat"):
            stats.append(fits.imstat())

        return pd.concat(stats)

    def hedit(self, keys: Union[str, List[str]],
              values: Optional[Union[str, int, float, bool, List[Union[str, int, float, bool]]]] = None,
              comments: Optional[Union[str, List[str]]] = None, delete: bool = False, value_is_key: bool = False
              ) -> Self:
        """
        Edits header of the given files.

        Parameters
        ----------
        keys: str or List[str]
            Keys to be altered.
        values: Optional[Union[str, int, float, bool, List[Union[str, int, float, bool]]]], optional
            Values to be added to set be set.
            Would be ignored if delete is True.
        comments: Optional[ste, List[str]], optional
            Comments to be added.
            Would be ignored if delete is True.
        delete: bool, optional
            Deletes the key from header if True.
        value_is_key: bool, optional
            Adds value of the key given in values if True. Would be ignored if
            delete is True.

        Returns
        -------
        FitsArray
            the same `FitsArray` object.
        """
        self.logger.info("Editing header")

        self.__each("hedit", lambda fits: fits.hedit(
            keys, values=values, comments=comments, delete=delete, value_is_key=value_is_key
        ))

        return self

    def hselect(self, fields: Union[str, List[str]]) -> pd.DataFrame:
        """
        returns data frame containing wanted keys

        Parameters
        ----------
        fields: Union[str, List[str]]
            wanted fields

        Returns
        -------
        pd.DataFrame
            header values of give keys as data frame
        """
        self.logger.info("Returning selected headers")

        if isinstance(fields, str):
            fields = [fields]

        headers = self.header()
        fields_to_use = [field for field in fields if field in headers.columns]

        if len(fields_to_use) < 1:
            return pd.DataFrame()

        return self.header()[fields_to_use]

    def save_as(self, output: str) -> Self:
        """
        Saves the `FitsArray` to output.

        Parameters
        ----------
        output: str
            New path to save the file.

        Returns
        -------
        FitsArray
            New `FitsArray` object of saved `FitsArray`.

        Raises
        ------
        NumberOfElementError
            when the number of fits files is 0
        """
        self.logger.info("Saving all fits to as")

        return self.__map("save_as", lambda fits, out: fits.save_as(out), output)

    def __prepare_weights(self,
                          weights: Optional[Union[List[str], List[Union[float, int]]]] = None
                          ) -> Optional[List[Union[int, float]]]:
        if weights is None:
            return None

        if len(weights) != len(self):
            self.logger.error("Number of Fits must be equal to number of weights")
            raise NumberOfElementError("Number of Fits must be equal to number of weights")

        weights_to_use = []
        for fits, weight in zip(self, weights):
            if isinstance(weight, str):
                header = fits.header()
                if weight in header:
                    weights_to_use.append(header[weight].iloc[0])
                else:
                    self.logger.error("Header not available")
                    raise ValueError("Header not available")

            elif isinstance(weight, (float, int)):
                weights_to_use.append(weight)
            else:
                self.logger.error("Weight must be either a header key or numeric value")
                raise ValueError("Weight must be either a header key or numeric value")

        return weights_to_use

    def __prepare_arith(self,
                        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
                        ) -> Union[Self, list[Union[Fits, float, int]]]:
        """
        Prepare the other for arithmetic operations

        Parameters
        ----------
        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
            The other value of arithmetic operation

        Returns
        -------
        Union[FitsArray, list[Union[Fits, float, int]]]
            the other value

        Raises
        ------
        ValueError
            when other is not correct
        NumberOfElementError
            when the length of other is wrong
        """
        self.logger.info("Preparing for arithmetic operations")

        other_to_use: Union[Self, list[Union[Fits, float, int]]]

        if isinstance(other, (Fits, float, int)):
            other_to_use = [other] * len(self)
        elif isinstance(other, (self.__class__, List)):
            if len(other) != len(self):
                self.logger.error("Other must have the same length with the FitsArray")
                raise NumberOfElementError("Other must have the same length with the FitsArray")
            other_to_use = other
        else:
            self.logger.error("Other must be either a value or list of values")
            raise ValueError("Other must be either a value or list of values")

        return other_to_use

    def add(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]],
            output: Optional[str] = None) -> Self:
        """
        Does Addition operation on the `FitsArray` object

        Notes
        -----
        It is able to add numeric values, other `Fits`, list of numeric value or `FitsArray`

        - If other is numeric each element of the matrix will be added to the number.
        - If other is another `Fits` elementwise summation will be done.
        - If other is list of numeric the first would be applied to each matrix. Number of elements in list of numerics
            and `FitsArray` must be equal
        - If other is another `FitsArray` the second would be applied to each matrix. Number of elements in the both
            `FitsArray`s must be equal

        Parameters
        ----------
        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
            Either a `FitsArray` object, list of floats, list of integers,
            `Fits` object, float, or integer
        output: str
            New path to save the files.

        Returns
        -------
        FitsArray
            New `FitsArray` object of saved fits files.

        Raises
        ------
        NumberOfElementError
            when the length of other is wrong
        """
        self.logger.info("Making addition operation")

        other_to_use = self.__prepare_arith(other)

        return self.__map("add", lambda fits, out, value: fits.add(value, out), output, other_to_use)

    def sub(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]],
            output: Optional[str] = None) -> Self:
        """
        Does Subtraction operation on the `FitsArray` object


        Notes
        -----
        It is able to add numeric values, other `Fits`, list of numeric value or `FitsArray`

        - If other is numeric each element of the matrix will be subtracted from the number.
        - If other is another `Fits` elementwise subtraction will be done.
        - If other is list of numeric the first would be applied to each matrix. Number of elements in list of numerics
            and `FitsArray` must be equal
        - If other is another `FitsArray` the second would be applied to each matrix. Number of elements in the both
            `FitsArray`s must be equal


        Parameters
        ----------
        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
            Either a `FitsArray` object, list of floats, list of integers,
            `Fits` object, float, or integer
        output: str
            New path to save the files.

        Returns
        -------
        FitsArray
            New `FitsArray` object of saved fits files.

        Raises
        ------
        NumberOfElementError
            when the length of other is wrong
        """
        self.logger.info("Making subtraction operation")

        other_to_use = self.__prepare_arith(other)

        return self.__map("sub", lambda fits, out, value: fits.sub(value, out), output, other_to_use)

    def mul(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]],
            output: Optional[str] = None) -> Self:
        """
        Does Multiplication operation on the `FitsArray` object


        Notes
        -----
        It is able to add numeric values, other `Fits`, list of numeric value or `FitsArray`

        - If other is numeric each element of the matrix will be multiplied by the number.
        - If other is another `Fits` elementwise multiplication will be done.
        - If other is list of numeric the first would be applied to each matrix. Number of elements in list of numerics
            and `FitsArray` must be equal
        - If other is another `FitsArray` the second would be applied to each matrix. Number of elements in the both
            `FitsArray`s must be equal


        Parameters
        ----------
        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
            Either a `FitsArray` object, list of floats, list of integers,
            `Fits` object, float, or integer
        output: str
            New path to save the files.

        Returns
        -------
        FitsArray
            New `FitsArray` object of saved fits files.

        Raises
        ------
        NumberOfElementError
            when the length of other is wrong
        """
        self.logger.info("Making multiplication operation")

        other_to_use = self.__prepare_arith(other)

        return self.__map("mul", lambda fits, out, value: fits.mul(value, out), output, other_to_use)

    def div(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]],
            output: Optional[str] = None) -> Self:
        """
        Does Division operation on the `FitsArray` object


        Notes
        -----
        It is able to add numeric values, other `Fits`, list of numeric value or `FitsArray`

        - If other is numeric each element of the matrix will be divided by the number.
        - If other is another `Fits` elementwise division will be done.
        - If other is list of numeric the first would be applied to each matrix. Number of elements in list of numerics
            and `FitsArray` must be equal
        - If other is another `FitsArray` the second would be applied to each matrix. Number of elements in the both
            `FitsArray`s must be equal


        Parameters
        ----------
        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
            Either a `FitsArray` object, list of floats, list of integers,
            `Fits` object, float, or integer
        output: str
            New path to save the files.

        Returns
        -------
        FitsArray
            New `FitsArray` object of saved fits files.

        Raises
        ------
        NumberOfElementError
            when the length of other is wrong
        """
        self.logger.info("Making division operation")

        other_to_use = self.__prepare_arith(other)

        return self.__map("div", lambda fits, out, value: fits.div(value, out), output, other_to_use)

    def pow(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]],
            output: Optional[str] = None) -> Self:
        """
        Does Power operation on the `FitsArray` object


        Notes
        -----
        It is able to raise numeric values, other `Fits`, list of numeric value or `FitsArray`

        - If other is numeric each element of the matrix will be raised by the number.
        - If other is another `Fits` elementwise power will be done.
        - If other is list of numeric the first would be applied to each matrix. Number of elements in list of numerics
            and `FitsArray` must be equal
        - If other is another `FitsArray` the second would be applied to each matrix. Number of elements in the both
            `FitsArray`s must be equal


        Parameters
        ----------
        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
            Either a `FitsArray` object, list of floats, list of integers,
            `Fits` object, float, or integer
        output: str
            New path to save the files.

        Returns
        -------
        FitsArray
            New `FitsArray` object of saved fits files.

        Raises
        ------
        NumberOfElementError
            when the length of other is wrong
        """
        self.logger.info("Making power operation")

        other_to_use = self.__prepare_arith(other)

        return self.__map("pow", lambda fits, out, value: fits.pow(value, out), output, other_to_use)

    def imarith(self, other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]],
                operand: str, output: Optional[str] = None) -> Self:
        """
        Does Arithmetic operation on the `FitsArray` object


        Notes
        -----
        It is able to add numeric values, other `Fits`, list of numeric value or `FitsArray`

        - If other is numeric each element of the matrix will be processed by the number.
        - If other is another `Fits` elementwise operation will be done.
        - If other is list of numeric the first would be applied to each matrix. Number of elements in list of numerics
            and `FitsArray` must be equal
        - If other is another `FitsArray` the second would be applied to each matrix. Number of elements in the both
            `FitsArray`s must be equal


        Parameters
        ----------
        other: Union[Self, Fits, float, int, List[Union[Fits, float, int]]]
            Either a `FitsArray` object, list of floats, list of integers,
            `Fits` object, float, or integer
        operand: str
            operation as string. One of `["+", "-", "*", "/", "**", "^"]`
        output: str
            New path to save the files.

        Returns
        -------
        FitsArray
            New `FitsArray` object of saved fits files.

        Raises
        ------
        NumberOfElementError
            when the length of other is wrong
        """
        self.logger.info("Making an arithmetic operation")

        other_to_use = self.__prepare_arith(other)

        return self.__map(
            "imarith", lambda fits, out, value: fits.imarith(value, operand, out), output, other_to_use
        )

    def shift(self, xs: Union[List[int], int], ys: Union[List[int], int],
              output: Optional[str] = None) -> Self:
        """
        Shifts the data of `FitsArray` object

        Parameters
        ----------
        xs: Union[List[int], int]
            x coordinate(s)
        ys: Union[List[int], int]
            y coordinate(s)
        output: str, optional
            New path to save the files.

        Returns
        -------
        FitsArray
            shifted `FitsArray` object
        """
        self.logger.info("Shifting all images")

        if isinstance(xs, int):
            to_x_shift = [xs] * len(self)
        elif isinstance(xs, list):
            to_x_shift = xs
        else:
            self.logger.error("xs must be either int or a list of int")
            raise ValueError("xs must be either int or a list of int")

        if isinstance(ys, int):
            to_y_shift = [ys] * len(self)
        elif isinstance(ys, list):
            to_y_shift = ys
        else:
            self.logger.error("ys must be either int or a list of int")
            raise ValueError("ys must be either int or a list of int")

        if not len(to_x_shift) == len(to_y_shift) == len(self):
            self.logger.error("Number of xs, ys, and Fits in FitsArray must be equal")
            raise NumberOfElementError("Number of xs, ys, and Fits in FitsArray must be equal")

        return self.__map("shift", lambda fits, out, x, y: fits.shift(x, y, out), output, to_x_shift, to_y_shift)

    def rotate(self, angle: Union[List[Union[float, int]], float, int],
               output: Optional[str] = None) -> Self:
        """
        Rotates the data of `FitsArray` object

        Parameters
        ----------
        angle: Union[List[Union[float, int]], float, int]
            Rotation angle(s) (radians)
        output: str, optional
            New path to save the files.

        Returns
        -------
        FitsArray
            rotated `FitsArray` object
        """
        self.logger.info("Rotating all images")

        if isinstance(angle, (float, int)):
            to_rotate = [angle] * len(self)
        elif isinstance(angle, list):
            to_rotate = angle
        else:
            self.logger.error("Rotate must be either float or a list of float")
            raise ValueError("Rotate must be either float or a list of float")

        if len(to_rotate) != len(self):
            self.logger.error("Number of rotate and Fits in FitsArray must be equal")
            raise NumberOfElementError("Number of rotate and Fits in FitsArray must be equal")

        return self.__map("rotate", lambda fits, out, turn: fits.rotate(turn, out), output, to_rotate)

    def crop(self, xs: Union[List[int], int], ys: Union[List[int], int],
             widths: Union[List[int], int], heights: Union[List[int], int],
             output: Optional[str] = None) -> Self:
        """
        Crops the data of `FitsArray` object

        Parameters
        ----------
        xs: Union[List[int], int]
            x coordinate(s)
        ys: Union[List[int], int]
            y coordinate(s)
        widths: Union[List[int], int]
            width(s)
        heights: Union[List[int], int]
            height(s)
        output: str, optional
            New path to save the files.

        Returns
        -------
        FitsArray
            shifted `FitsArray` object
        """

        self.logger.info("Cropping all images")

        if isinstance(xs, int):
            to_x_crop = [xs] * len(self)
        elif isinstance(xs, list):
            to_x_crop = xs
        else:
            self.logger.error("xs must be either int or a list of int")
            raise ValueError("xs must be either int or a list of int")

        if isinstance(ys, int):
            to_y_crop = [ys] * len(self)
        elif isinstance(ys, list):
            to_y_crop = ys
        else:
            self.logger.error("ys must be either int or a list of int")
            raise ValueError("ys must be either int or a list of int")

        if isinstance(widths, int):
            to_w_crop = [widths] * len(self)
        elif isinstance(widths, list):
            to_w_crop = widths
        else:
            self.logger.error("widths must be either int or a list of int")
            raise ValueError("widths must be either int or a list of int")

        if isinstance(heights, int):
            to_h_crop = [heights] * len(self)
        elif isinstance(heights, list):
            to_h_crop = heights
        else:
            self.logger.error("heights must be either int or a list of int")
            raise ValueError("heights must be either int or a list of int")

        if not len(to_x_crop) == len(to_y_crop) == len(to_w_crop) == len(to_h_crop) == len(self):
            self.logger.error("Number of xs, ys, widths, heights, and Fits in FitsArray must be equal")
            raise NumberOfElementError("Number of xs, ys, widths, heights, and Fits in FitsArray must be equal")

        return self.__map(
            "crop", lambda fits, out, x, y, width, height: fits.crop(x, y, width, height, out), output,
            to_x_crop, to_y_crop, to_w_crop, to_h_crop
        )

    def bin(self, binning_factor: Union[int, List[int]], func: Callable[[Any], float] = np.mean,
            output: Optional[str] = None) -> Self:
        """
        Bins the data of `FitsArray` object

        Parameters
        ----------
        binning_factor: Union[int, List[int]]
            Binning factor; one for both axes, or [x, y]
        func: Callable[[Any], float], default `np.mean`
            the function to be used on merge
        output: str, optional
            New path to save the files.

        Returns
        -------
        FitsArray
            binned `FitsArray` object

        Raises
        ------
        ValueError
            when the `binning_factor` is wrong
        ValueError
            when the `binning_factor` is huge
        """

        self.logger.info("Cropping all images")

        return self.__map("bin", lambda fits, out: fits.bin(binning_factor, func=func, output=out), output)

    def align(self, reference: Union[Fits, int] = 0, output: Optional[str] = None,
              max_control_points: int = 50, min_area: int = 5,
              detection_sigma: float = 5) -> Self:
        """
        Aligns the fits files with the given reference

        [1]: https://astroalign.quatrope.org/en/latest/api.html#astroalign.register

        Parameters
        ----------
        reference: Union[Fits, int], default=0
            The reference Image or the index of `Fits` object in the `FitsArray`
             to be aligned as a Fits object.
        output: str, optional
            New path to save the files.
        max_control_points: int, default=50
            The maximum number of control point-sources to
            find the transformation. [1]
        min_area: int, default=5
            Minimum number of connected pixels to be considered a source. [1]
        detection_sigma: float, default=5
            How many times the noise of the sky a source must be above it. [1]

        Returns
        -------
        FitsArray
            `FitsArray` object of aligned images.
        """
        self.logger.info("Aligning all images")

        if isinstance(reference, int):
            the_reference = self[int(reference)]
        elif isinstance(reference, Fits):
            the_reference = reference
        else:
            self.logger.error("other must be either an integer or a Fits")
            raise ValueError("other must be either an integer or a Fits")

        # todo This FitsArray must be self.__class__ but mypy complains
        if isinstance(the_reference, FitsArray):
            self.logger.error("reference cannot be FitsArray")
            raise ValueError(" reference cannot be FitsArray")

        return self.__map(
            "align", lambda fits, out: fits.align(
                the_reference, out, max_control_points=max_control_points, min_area=min_area, detection_sigma=detection_sigma
            ), output
        )

    def solve_field(self, api_key: str, reference: Union[Fits, int] = 0,
                    solve_timeout: int = 120, force_image_upload: bool = False,
                    max_control_points: int = 50, min_area: int = 5,
                    output: Optional[str] = None) -> Self:
        """
        Solves filed for the given file files

        [1]: https://astroquery.readthedocs.io/en/latest/api/astroquery.astrometry_net.AstrometryNetClass.html
            #astroquery.astrometry_net.AstrometryNetClass.solve_from_image
        [2]: [1]: https://astroalign.quatrope.org/en/latest/api.html#astroalign.register

        Parameters
        ----------
        api_key: str
            api_key of astrometry.net (https://nova.astrometry.net/api_help)
        reference: Union[Fits, int], default=0
            The reference Image or the index of `Fits` object in the `FitsArray`
             to be solved.
        solve_timeout: int, default=120
            solve timeout as seconds
        force_image_upload: bool, default=False
            If True, upload the image to astrometry.net even if it is possible to detect sources in the image locally.
            This option will almost always take longer than finding sources locally.
            It will even take longer than installing photutils and then rerunning this.
            Even if this is False the image will be uploaded unless photutils is installed.
            see: [1]
        max_control_points: int, default=50
            The maximum number of control point-sources to
            find the transformation. [2]
        min_area: int, default=5
            Minimum number of connected pixels to be considered a source. [1]
        output: str
            New path to save the file.

        Returns
        -------
        FitsArray
            `Fits` object of plate solved image.

        Raises
        ------
        Unsolvable
            when the reference data is unsolvable or timeout
        ImageError
            when the stars of an image cannot be matched with the reference, unless `on_error` is "skip":
            then the image is in `skipped`, and the others are solved
        """
        self.logger.info("Solving field")

        if isinstance(reference, int):
            the_reference = self[int(reference)]
        elif isinstance(reference, Fits):
            the_reference = reference
        else:
            self.logger.error("other must be either an integer or a Fits")
            raise ValueError("other must be either an integer or a Fits")

        # todo This FitsArray must be self.__class__ but mypy complains
        if isinstance(the_reference, FitsArray):
            self.logger.error("reference cannot be FitsArray")
            raise ValueError("reference cannot be FitsArray")

        solved_fits = the_reference.solve_field(
            api_key, solve_timeout=solve_timeout, force_image_upload=force_image_upload
        )

        return self.__map(
            "solve_field", lambda fits, out: fits.solve_from(
                solved_fits, out, max_control_points=max_control_points, min_area=min_area
            ), output
        )

    def zero_correction(self, master_zero: Fits, output: Optional[str] = None,
                        force: bool = False) -> Self:
        """
        Does zero correction of the data

        Parameters
        ----------
        master_zero : Fits
            Zero file to be used for correction
        output: str, optional
            New path to save the files.
        force: bool, default=False
            Overcorrection flag

        Returns
        -------
        FitsArray
            Zero corrected `FitsArray` object
        """
        self.logger.info("Making zero correction on the image")

        return self.__correct(
            "zero_correction", lambda fits, out: fits.zero_correction(master_zero, output=out, force=force), output
        )

    def dark_correction(self, master_dark: Fits, exposure: Optional[str] = None,
                        output: Optional[str] = None, force: bool = False) -> Self:
        """
        Does dark correction of the data

        Parameters
        ----------
        master_dark : Fits
            Dark file to be used for correction
        exposure : str, optional
            header card containing exptime
        output: str, optional
            New path to save the files.
        force: bool, default=False
            Overcorrection flag

        Returns
        -------
        FitsArray
            Dark corrected `FitsArray` object

        """
        self.logger.info("Making dark correction on the image")

        return self.__correct(
            "dark_correction", lambda fits, out: fits.dark_correction(
                master_dark, exposure=exposure, output=out, force=force
            ), output
        )

    def flat_correction(self, master_flat: Fits, output: Optional[str] = None,
                        force: bool = False, min_value: Optional[float] = None) -> Self:
        """
        Does flat correction of the data

        Parameters
        ----------
        master_flat : Fits
            Flat file to be used for correction
        output: str, optional
            New path to save the files.
        force: bool, default=False
            Overcorrection flag
        min_value: float, optional
            Lowest value of the flat; what is below it is set to it. If it is not given, pixels where the flat
            is 0 or below are left as they are. In both cases a warning tells how many pixels there are

        Returns
        -------
        FitsArray
            Flat corrected `FitsArray` object
        """
        self.logger.info("Making flat correction on the image")

        return self.__correct(
            "flat_correction", lambda fits, out: fits.flat_correction(
                master_flat, output=out, force=force, min_value=min_value
            ), output
        )

    def ccdproc(self, master_zero: Optional[Fits] = None, master_dark: Optional[Fits] = None,
                master_flat: Optional[Fits] = None, exposure: Optional[str] = None, output: Optional[str] = None,
                force: bool = False, min_value: Optional[float] = None) -> Self:
        """
        Does ccd correction of the data

        Parameters
        ----------
        master_zero : Optional[Fits]
            Zero file to be used for correction
        master_dark : Optional[Fits]
            Dark file to be used for correction
        master_flat : Optional[Fits]
            Flat file to be used for correction
        exposure : str, optional
            header card containing exptime
        output: Optional[str]
            New path to save the files.
        force: bool, default=False
            Overcorrection flag
        min_value: float, optional
            Lowest value of the flat; what is below it is set to it. If it is not given, pixels where the flat
            is 0 or below are left as they are. In both cases a warning tells how many pixels there are

        Returns
        -------
        FitsArray
            ccd corrected `FitsArray` object
        """
        self.logger.info("Making ccd correction on the image")

        if all(each is None for each in [master_zero, master_dark, master_flat]):
            raise NothingToDo("None of master Zero, Dark, or Flat is not provided")

        return self.__correct(
            "ccdproc", lambda fits, out: fits.ccdproc(
                master_zero=master_zero, master_dark=master_dark, master_flat=master_flat,
                exposure=exposure, output=out, force=force, min_value=min_value
            ), output
        )

    def background(self) -> List[Background]:
        """
        Returns a list of `Background` objects of the fits files.

        Returns
        -------
        List[Background]
            Lis of Background objects
        """
        self.logger.info("Getting background")

        bkg = []

        for fits in self.__verbosify("background"):
            bkg.append(fits.background())

        return bkg

    def daofind(self, index: int = 0, sigma: float = 3.0, fwhm: float = 3.0,
                threshold: float = 5.0) -> pd.DataFrame:
        """
        Runs daofind to detect sources on the image.

        [1]: https://docs.astropy.org/en/stable/api/astropy.stats.sigma_clipped_stats.html

        [2]: https://photutils.readthedocs.io/en/stable/api/photutils.detection.DAOStarFinder.html

        Parameters
        ----------
        index: int, default=0
            The index of `Fits` in `FitsArray` to run daofind on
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

        return self[index].daofind(sigma=sigma, fwhm=fwhm, threshold=threshold)

    def extract(self, index: int = 0, detection_sigma: float = 5.0,
                min_area: float = 5.0) -> pd.DataFrame:
        """
        Runs astroalign._find_sources to detect sources on the image.

        Parameters
        ----------
        index: int, default=0
            The index of `Fits` in `FitsArray` to run extract on
        detection_sigma: float, default=5
            `thresh = detection_sigma * bkg.globalrms`
        min_area: float, default=5
            Minimum area

        Returns
        -------
        pd.DataFrame
            List of sources found on the image.
        """
        self.logger.info("Extracting sources (sep_extract) from images")

        return self[index].extract(detection_sigma=detection_sigma, min_area=min_area)

    def photometry_sep(self, xs: NUMERICS, ys: NUMERICS, rs: NUMERICS,
                       headers: Optional[Union[str, list[str]]] = None,
                       exposure: Optional[Union[str, float, int]] = None,
                       annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None,
                       gain: Union[str, float, int] = 1.0
                       ) -> pd.DataFrame:
        """
        Does a photometry using sep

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
        """
        self.logger.info("Doing photometry (sep) on the image")

        return self.__table("photometry_sep", lambda fits: fits.photometry_sep(xs, ys, rs, headers=headers, exposure=exposure, annulus=annulus, gain=gain))

    def photometry_phu(self, xs: NUMERICS, ys: NUMERICS, rs: NUMERICS,
                       headers: Optional[Union[str, list[str]]] = None,
                       exposure: Optional[Union[str, float, int]] = None,
                       annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None,
                       gain: Union[str, float, int] = 1.0
                       ) -> pd.DataFrame:
        """
        Does a photometry using photutils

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
        """
        self.logger.info("Doing photometry (photutils) on the image")

        return self.__table("photometry_phu", lambda fits: fits.photometry_phu(xs, ys, rs, headers=headers, exposure=exposure, annulus=annulus, gain=gain))

    def photometry(self, xs: NUMERICS, ys: NUMERICS, rs: NUMERICS,
                   headers: Optional[Union[str, list[str]]] = None,
                   exposure: Optional[Union[str, float, int]] = None,
                   annulus: Optional[Tuple[Union[float, int], Union[float, int]]] = None,
                   gain: Union[str, float, int] = 1.0
                   ) -> pd.DataFrame:
        """
        Does a photometry using both sep and photutils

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
        """
        return self.__table("photometry", lambda fits: fits.photometry(xs, ys, rs, headers=headers, exposure=exposure, annulus=annulus, gain=gain))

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
        Clears cosmic rays from the fits files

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
            1) "median": An unmasked 5x5 median filter.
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
        FitsArray
            Cleaned `FitsArray`
        """
        self.logger.info("Cleaning the data")

        return self.__map(
            "cosmic_clean", lambda fits, out: fits.cosmic_clean(
                out,
                override=override, sigclip=sigclip, sigfrac=sigfrac,
                objlim=objlim, gain=gain, readnoise=readnoise,
                satlevel=satlevel, niter=niter, sepmed=sepmed,
                cleantype=cleantype, fsmode=fsmode, psfmodel=psfmodel,
                psffwhm=psffwhm, psfsize=psfsize, psfk=psfk,
                psfbeta=psfbeta,
                gain_apply=gain_apply
            ), output
        )

    def show(self, scale: bool = True, interval: float = 1.0) -> None:
        """
        Shows the Images using matplotlib.

        Parameters
        ----------
        scale: bool, optional
            Scales the Image if True.
        interval: float, default=1
            The interval of the animation
        """
        self.logger.info("Showing all images")

        plt.rcParams["animation.html"] = "jshtml"
        plt.rcParams['figure.dpi'] = 150
        plt.ioff()

        fig = plt.figure()

        if scale:
            zscale = ZScaleInterval()
        else:
            def zscale(x):
                return x

        im = plt.imshow(zscale(self[0].data()), cmap="Greys_r", animated=True)
        plt.xticks([])
        plt.yticks([])

        def updatefig(args):
            im.set_array(zscale(self[args % len(self)].data()))
            return im,

        _ = animation.FuncAnimation(
            fig, updatefig, interval=interval, blit=True,
            cache_frame_data=False
        )
        plt.show()

    def group_by(self, groups: Union[str, List[str]]) -> Dict[Any, Self]:
        """
        Groups the `FitsArray` by given header

        Parameters
        ----------
        groups: Union[str, List[str]]
            header keys

        Returns
        -------
        Dict[Any, FitsArray]
            header keys and `FitsArray` pairs
        """
        self.logger.info("Group images by headers")

        if isinstance(groups, str):
            groups = [groups]

        if len(groups) < 1:
            return dict()

        headers = self.header()

        for group in groups:
            if group not in headers.columns:
                headers[group] = "N/A"

        # The same objects, because a temporary file is deleted when its object goes
        by_path = {abs(fits): fits for fits in self}
        grouped = {}
        for keys, df in headers.fillna("N/A").groupby(groups, dropna=False):
            grouped[keys] = self.__class__(
                [by_path[path] for path in df.index], logger=self.logger, verbose=self.verbose
            )

        return grouped

    def combine(self, method: str = "average", clipping: Optional[str] = None,
                weights: Optional[List[Union[float, int]]] = None,
                output: Optional[str] = None, override: bool = False) -> Fits:
        """
        Combines FitsArray to a Fits

        Parameters
        ----------
        method : str
            method of combine. Either average, mean, or median
        clipping: str, optional
            clipping method (same as rejection in IRAF). Either sigma or minmax. sigma leaves out values
            that are more than 3 sigma from the median. minmax leaves out the lowest and the highest value of
            each pixel. Both need at least 3 images
        weights: float or int, optional
            weights to be applied before combining. If None [1, ...] will be used.
            The median does not use them, which gives a warning
        output: str, optional
            New path to save the files.
        override : bool, default=False
            delete already existing file if `true`

        Returns
        -------
        Fits
            the combined `Fits`

        Raises
        ------
        ValueError
            when the number weight is not equal to number of fits files
        ValueError
            when the method is not either of average, mean, median, or sum
        ValueError
            when the clipping is not either of sigma, or minmax
        """
        Check.method(method)
        Check.clipping(clipping)

        combiner = Combiner(self.ccd())

        if weights is None:
            weights = [1] * len(self)

        if len(weights) != len(self):
            self.logger.error("Length of weights must be equal to number of Fits")
            raise ValueError("Length of weights must be equal to number of Fits")

        if clipping is not None:
            if "sigma".startswith(clipping):
                if len(self) < 3:
                    self.logger.warning("sigma needs at least 3 images to tell which one is wrong. All are used")
                combiner.data_arr.mask |= outliers(np.ma.masked_invalid(combiner.data_arr).filled(np.nan))
            else:
                if len(self) < 3:
                    self.logger.error("minmax needs at least 3 images")
                    raise ValueError("minmax leaves out the lowest and the highest value, so it needs at least 3 images")
                combiner.clip_extrema(nlow=1, nhigh=1)

        combiner.weights = np.array(weights)

        def average() -> Any:
            # With weights, average_combine divides by those of all images, also where some were left out
            return np.ma.average(np.ma.masked_invalid(combiner.data_arr), axis=0, weights=weights).filled(np.nan)

        exposure: Callable[[List[float]], Any]
        if "median".startswith(method.lower()):
            if len(set(weights)) > 1:
                self.logger.warning("The median does not use weights. Use the method average or sum for them")
            combined, exposure = combiner.median_combine().data, np.mean
        elif "sum".startswith(method.lower()):
            exposure = partial(np.dot, weights)
            # What is left stands for all images, as the exposure does. A sum of fewer would leave holes
            combined = combiner.sum_combine().data if clipping is None else average() * np.sum(weights)
        else:
            combined, exposure = average(), partial(np.average, weights=weights)

        return Fits.from_data_header(
            data=combined, header=self.__combined_header(exposure), output=output, override=override
        )

    def __combined_header(self, exposure: Callable[[List[float]], Any]) -> Header:
        """
        The header of a combined image: the one of the first image, with the exposure of the result
        and, as IRAF does it, NCOMBINE and the names of the images in IMCMBnnn.

        Parameters
        ----------
        exposure : Callable[[List[float]], Any]
            gives the exposure of the result from the ones of the images
        """
        headers = self.pure_header()
        header = headers[0].copy()

        for key in EXPOSURES:
            if key not in header:
                continue
            try:
                exposures = [float(each[key]) for each in headers]
            except (KeyError, TypeError, ValueError):
                self.logger.warning(f"Not all images have {key}. The result has the one of the first image")
                continue
            result = float(exposure(exposures))
            if not np.isclose(result, exposures[0]):
                header[key] = result

        for key in [key for key in header if re.fullmatch(r"IMCMB\d{3}", key)]:
            del header[key]

        header["NCOMBINE"] = (sum(int(each.get("NCOMBINE", 1)) for each in headers), "number of combined images")
        for number, fits in enumerate(self.fits_list[:999], start=1):
            header[f"IMCMB{number:03d}"] = name_of(fits.file)

        return header

    def zero_combine(self, method: str = "median", clipping: Optional[str] = None,
                     output: Optional[str] = None, override: bool = False) -> Fits:
        """
        Combines FitsArray to a Fits optimized for zero combining

        Parameters
        ----------
        method : str
            method of combine. Either average, mean, or median
        clipping: str, optional
            clipping method (same as rejection in IRAF). Either sigma or minmax. sigma leaves out values
            that are more than 3 sigma from the median. minmax leaves out the lowest and the highest value of
            each pixel. Both need at least 3 images
        output: str, optional
            New path to save the files.
        override : bool, default=False
            delete already existing file if `true`

        Returns
        -------
        Fits
            the combined `Fits`

        Raises
        ------
        ValueError
            when the method is not either of average, mean, median, or sum
        ValueError
            when the clipping is not either of sigma, or minmax
        """
        return self.combine(method=method, clipping=clipping, output=output, override=override)

    def dark_combine(self, method: str = "median", clipping: Optional[str] = None,
                     weights: Optional[Union[List[str], List[Union[float, int]]]] = None,
                     output: Optional[str] = None, override: bool = False) -> Fits:
        """
        Combines FitsArray to a Fits optimized for dark combining

        Parameters
        ----------
        method : str
            method of combine. Either average, mean, or median
        clipping: str, optional
            clipping method (same as rejection in IRAF). Either sigma or minmax. sigma leaves out values
            that are more than 3 sigma from the median. minmax leaves out the lowest and the highest value of
            each pixel. Both need at least 3 images
        weights: str, float, or int, optional
            weights to be applied before combining. If None [1, ...] will be used.
            The median does not use them, which gives a warning
        output: str, optional
            New path to save the files.
        override : bool, default=False
            delete already existing file if `true`

        Returns
        -------
        Fits
            the combined `Fits`

        Raises
        ------
        ValueError
            when the number weight is not equal to number of fits files
        ValueError
            when the method is not either of average, mean, median, or sum
        ValueError
            when the clipping is not either of sigma, or minmax
        """

        fixed_weights = self.__prepare_weights(weights)
        return self.combine(method=method, clipping=clipping, weights=fixed_weights, output=output, override=override)

    def flat_combine(self, method: str = "median", clipping: Optional[str] = None,
                     weights: Optional[Union[List[str], List[Union[float, int]]]] = None,
                     output: Optional[str] = None, override: bool = False) -> Fits:
        """
        Combines FitsArray to a Fits optimized for flat combining

        Parameters
        ----------
        method : str
            method of combine. Either average, mean, or median
        clipping: str, optional
            clipping method (same as rejection in IRAF). Either sigma or minmax. sigma leaves out values
            that are more than 3 sigma from the median. minmax leaves out the lowest and the highest value of
            each pixel. Both need at least 3 images
        weights: str, float, or int, optional
            weights to be applied before combining. If None [1, ...] will be used.
            The median does not use them, which gives a warning
        output: str, optional
            New path to save the files.
        override : bool, default=False
            delete already existing file if `true`

        Returns
        -------
        Fits
            the combined `Fits`

        Raises
        ------
        ValueError
            when the number weight is not equal to number of fits files
        ValueError
            when the method is not either of average, mean, median, or sum
        ValueError
            when the clipping is not either of sigma, or minmax
        """
        fixed_weights = self.__prepare_weights(weights)
        return self.combine(method=method, clipping=clipping, weights=fixed_weights, output=output, override=override)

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

        return self.__solved_table("pixels_to_skys", lambda fits: fits.pixels_to_skys(xs_to_use, ys_to_use))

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

        return self.__solved_table("skys_to_pixels", lambda fits: fits.skys_to_pixels(skys))

    def map_to_sky(self) -> pd.DataFrame:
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
        def sources(fits: Fits) -> List[List[Any]]:
            found = fits.map_to_sky()[["name", "sky", "xcentroid", "ycentroid"]]
            return [[abs(fits)] + each for each in found.values.tolist()]

        data = [source for image in self.__each("map_to_sky", sources) for source in image]
        return pd.DataFrame(data, columns=["image", "name", "sky", "xcentroid", "ycentroid"]).set_index("image")
