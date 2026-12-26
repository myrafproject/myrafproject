import tempfile
import warnings
from contextlib import contextmanager
from pathlib import Path, PurePath
from typing import Optional, Union, List, Tuple, Any, Iterator, Type

import numpy as np
from scipy.stats import chi2

from .error import NumberOfElementError
from .models import NUMERICS


@contextmanager
def without_warnings(category: Type[Warning]) -> Iterator[None]:
    """For a single call whose warnings are known, and say nothing to the user."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category)
        yield


def outliers(data: Any, limit: float = 3) -> Any:
    """
    Find the values that are far from those of the other images at the same pixel.

    The mean and the standard deviation can't tell them: with n values none is further from the mean than
    (n - 1) / sqrt(n) deviations, which is below 3 up to 10 images, because an outlier is a part of both.
    So the distance is to the median, and the scatter comes from the median of the distances.

    A few values can be close together by chance, and whole numbers are often equal. Therefore the scatter
    of a pixel is not taken to be below the one that is typical for the image.

    Parameters
    ----------
    data : Any
        the images, one after the other along the first axis
    limit : float, default=3
        how many sigma a value may be away

    Returns
    -------
    Any
        an array as `data`, `True` for outliers. Values that are `nan` are none
    """
    number = len(data)
    if number < 3:
        return np.zeros(data.shape, bool)

    has_nan = np.isnan(data).any()
    median, std = (np.nanmedian, np.nanstd) if has_nan else (np.median, np.std)
    with without_warnings(RuntimeWarning):
        # A pixel without any value has no median, and no outlier either
        distance = np.abs(data - median(data, axis=0))
        scatter = 1.4826 * median(distance, axis=0)
        # The median of the standard deviations of a few values is below sigma, by a factor that is known
        typical = np.nanmedian(std(data, axis=0, ddof=1)) / np.sqrt(chi2.median(number - 1) / (number - 1))
        return distance > limit * np.fmax(scatter, typical)


class Fixer:
    @staticmethod
    def smallest_data_type(data: Any) -> Any:
        """
        Returns the smallest data type that holds the given array.

        Whole numbers get the smallest type of integers they fit in. As soon as one
        value has decimals, or is NaN or infinite, it is 32-bit float, the usual type of
        reduced images (about 7 digits), or 64-bit float if the values don't fit in that.

        Parameters
        ----------
        data : Any
            the data

        Returns
        -------
        Any
            the smallest data type for the given array
        """
        data = np.asarray(data)
        if data.size == 0:
            return data.dtype

        if data.dtype.kind == "f" and not (np.isfinite(data).all() and (data == np.trunc(data)).all()):
            sizes = np.abs(data[np.isfinite(data) & (data != 0)])
            limits = np.finfo("f4")
            if sizes.size and (sizes.max() > limits.max or sizes.min() < limits.tiny):
                return np.dtype("f8")
            return np.dtype("f4")

        # As int, because the limits of the 64-bit types are rounded when compared with a float
        arr_min, arr_max = int(data.min()), int(data.max())
        for data_type in ["u1", "i1", "u2", "i2", "u4", "i4", "u8", "i8"]:
            iinfo = np.iinfo(np.dtype(data_type))
            if arr_min >= int(iinfo.min) and arr_max <= int(iinfo.max):
                return np.dtype(data_type)

        return np.dtype("f8")

    @staticmethod
    def key_value_pair(keys: Union[str, List[str]],
                       values: Union[str, int, float, bool, List[Union[str, int, float, bool]]],
                       comments: Optional[Union[str, List[str]]] = None,
                       ) -> Tuple[List[str], List[Union[str, float, int, bool]], List[Optional[str]]]:
        """
        Corrects keys, values pair for hedit.

        Parameters
        ----------
        keys : Union[str, List[str]]
            keys to be edited
        values : Union[str, int, float, bool, List[Union[str, int, float, bool]]]
            values to added ot/updated on keys
        comments: Optional[Union[str, List[str]]]
            comments to be added or updated on keys

        Returns
        -------
        Tuple[List[str], List[Union[str, float, int, bool]], List[Optional[str]]]
            tuple of keys, values and comments. A comment is `None` if it is not given.

        Raises
        ------
        ValueError
            when keys is and values is not a list and vice versa
        """

        if isinstance(keys, str) and not isinstance(values, (str, int, float, bool)):
            raise ValueError("Keys is str so values must be either str, int float, or bool")

        if isinstance(keys, list) and not isinstance(values, list):
            raise ValueError("Keys is list so values must be list")

        keys_to_use = keys if isinstance(keys, list) else [keys]
        values_to_use = values if isinstance(values, list) else [values]

        given = comments if isinstance(comments, list) else [comments]
        comments_to_use: List[Optional[str]] = [*given, *[None] * (len(values_to_use) - len(given))]

        return keys_to_use, values_to_use, comments_to_use

    @staticmethod
    def fitsify(path: str) -> str:
        """
        adds fits if the given path does not end with either `fit` ot `fits`

        Parameters
        ----------
        path : str
            the path to check

        Returns
        -------
        string
            the same path if it ends with either `fit` of `fits` otherwise
            adds `fits` to the end of the path
        """
        if not (path.endswith("fit") or path.endswith("fits")):
            return f"{path}.fits"

        return path

    @staticmethod
    def outputs(output: Optional[str], fits_array) -> Union[List[None], List[str]]:
        """
        Replaces parent directory of the given `fits_array` with the given
        directory `output`, which is made if it does not exist. If output is None
        it will create a temporary one in the temp directory

        Parameters
        ----------
        output : str, optional
            directory to replace the parent directory of each file in
            `fits_array`
        fits_array : FitsArray
            `FitsArray` object to change parent directory of each file with
            the given output

        Returns
        -------
        list
            `list` of file paths

        Raises
        ------
        NotADirectoryError
            when `output` is a file
        """
        if output is None:
            return [None] * len(fits_array)

        if Path(output).exists() and not Path(output).is_dir():
            raise NotADirectoryError(f"{output} is a file, not a folder")
        Path(output).mkdir(parents=True, exist_ok=True)

        to_write = []
        for fits in fits_array:
            f = fits.file
            to_write.append(str(PurePath(output, f.name)))

        return to_write

    @staticmethod
    def output(output: Optional[str] = None, override: bool = False,
               prefix: str = "myraf_", suffix: str = ".fits",
               fitsify: bool = True) -> str:
        """
        Checks for the `output`. If it's `None` creates a temporary file.

        Parameters
        ----------
        output : str, optional
            output file path
        override : bool
            deletes the existing file if `override` is `True`, otherwise it
            raises an error
        prefix : str
            `prefix` value for created temporary file
        suffix : str
            `suffix` value for created temporary file
        fitsify : bool
            makes sure the file ends with either `fit` or `fits`

        Returns
        -------
        Path
            `path` new file

        Raises
        ------
        FileExistsError
            when file already exists and `override` is `False`
        """
        if output is None:
            with tempfile.NamedTemporaryFile(delete=True, prefix=prefix,
                                             suffix=suffix) as f:
                output = f.name

        if fitsify:
            output = Fixer.fitsify(output)

        if Path(output).exists():
            if override:
                Path(output).unlink()
            else:
                raise FileExistsError("File already exist")

        return output

    @classmethod
    def aperture(cls, rs: NUMERICS) -> List[Union[float, int]]:
        """
        Makes sure the given aperture(s) are a list of numbers

        Parameters
        ----------
        rs : NUMERICS
            aperture(s)

        Returns
        -------
        list
            Apertures as `list` of numbers. Even if it is just one aperture
        """
        if isinstance(rs, (float, int)):
            rs = [rs]
        return rs

    @staticmethod
    def header(headers: Optional[Union[str, List[str]]] = None) -> Any:
        """
        Makes sure the given header(s) are a list of headers

        Parameters
        ----------
        headers : Union[str, List[str]], optional
            header(s)

        Returns
        -------
        list
            Headers as `list` of strings. Even if it is just one header
        """

        if headers is None:
            return []

        if isinstance(headers, str):
            headers = [headers]

        return headers

    @staticmethod
    def coordinate(xs: NUMERICS, ys: NUMERICS) -> Tuple[List[Union[float, int]], List[Union[float, int]]]:
        """
        Makes sure the given `x` and `y` coordinate(s) are list of numbers and
        have the same length

        Parameters
        ----------
        xs : NUMERICS
            x coordinate(s)
        ys : NUMERICS
            y coordinate(s)

        Returns
        -------
        Tuple[List[Union[float, int]], List[Union[float, int]]]
            tuple of `xs` and `ys` coordinates

        Raises
        ------
        NumberOfElementError
            when `x` and `y` coordinates does not have the same length
        """
        if isinstance(xs, (float, int)):
            xs = [xs]

        if isinstance(ys, (float, int)):
            ys = [ys]

        if len(xs) != len(ys):
            raise NumberOfElementError("The length of Xs and Ys must be equal")

        return [x for x in xs], [y for y in ys]


class Check:
    @staticmethod
    def on_error(on_error: str) -> None:
        """
        Checks if on_error is one of `["raise", "skip"]`

        Raises
        ------
        ValueError
            when it is not
        """
        if on_error not in ("raise", "skip"):
            raise ValueError('on_error can only be "raise" or "skip"')

    @staticmethod
    def operand(operand: str) -> None:
        """
        Checks if the operand is both string and one of `["+", "-", "*", "/", "**", "^"]`

        Parameters
        ----------
        operand : str
            the operand
        Returns
        -------
         None


        Raises
        ------
        ValueError
            when operand is not one of `["+", "-", "*", "/", "**", "^"]`
        """
        if operand not in ["+", "-", "*", "/", "**", "^"]:
            raise ValueError("Operand can only be one of these: +, -, *, /, **, ^")

    @staticmethod
    def method(method: str) -> None:
        """
        Checks if the method is both string and one of `["average", "mean", "median", "sum"]`

        Parameters
        ----------
        method : str
            the method
        Returns
        -------
         None


        Raises
        ------
        ValueError
            when method is not one of `["average", "mean", "median", "sum"]`
        """
        if method not in ["average", "mean", "median", "sum"]:
            raise ValueError("Method can only be one of these: average, mean, median, sum")

    @staticmethod
    def clipping(method: Optional[str] = None) -> None:
        """
        Checks if the clipping is both string and one of `["sigma", "minmax"]`

        Parameters
        ----------
        method : str
            the method
        Returns
        -------
         None


        Raises
        ------
        ValueError
            when method is not one of `["sigma", "minmax"]`
        """
        if method is not None:
            if method not in ["sigma", "minmax"]:
                raise ValueError("Method can only be one of these: sigma, minmax")
