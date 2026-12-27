"""What the operations of ``Fits`` and ``FitsArray`` that make images have in common: ``save_to``.

- A method of ``Fits`` marked with :func:`makes_image` only returns the result as a new
  image in memory. The mark puts that in place of the image, or writes it to ``save_to``
  (``Fits._settle``). ``Fits._made`` gives the result alone, for the operators and for batches.
- A method of ``FitsArray`` marked with :func:`makes_images` does this itself, with
  ``FitsArray._images_of``.

Both marks write what ``save_to`` does into the method's docstring, so that it stands here only.

Both classes have their operators, ``+ - * / **``, from :class:`Operators`.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from functools import wraps
from typing import Any, Self, cast

IMAGE = """\
Without ``save_to`` this image changes in place, in its file too, and is returned.
With ``save_to`` (a folder) the result is written there and returned instead, and
this image is unchanged."""

IMAGES = """\
Without ``save_to`` the images change in place, in their files too, and this
``FitsArray`` is returned. With ``save_to`` (a folder) the results are written there
and returned instead, and these images are unchanged."""


def makes_image[Method: Callable[..., Any]](method: Method) -> Method:
    """Mark a method of ``Fits`` that returns a new image, and takes ``save_to`` as its last argument.

    The method itself leaves ``save_to`` alone. It is there for its signature, which
    help, editors and mypy show.
    """
    place = _place_of_save_to(method)

    @wraps(method)
    def operation(self: Any, *args: Any, **kwargs: Any) -> Any:
        made = method(self, *args, **kwargs)
        return self._settle(made, args[place] if len(args) > place else kwargs.get("save_to"))

    _add_text(operation, IMAGE)
    return cast(Method, operation)


def makes_images[Method: Callable[..., Any]](method: Method) -> Method:
    """Mark a method of ``FitsArray`` that changes its images, or writes copies to ``save_to``, its last argument."""
    _place_of_save_to(method)
    _add_text(method, IMAGES)
    return method


def _place_of_save_to(method: Callable[..., Any]) -> int:
    """Return the number of ``save_to`` among the arguments after ``self``; it must be the last, and optional."""
    names = list(inspect.signature(method).parameters.values())
    if names[-1].name != "save_to" or names[-1].default is not None:
        raise TypeError(f"{method.__qualname__}: the folder for the copies must be the last argument, and optional")
    return len(names) - 2


def _add_text(method: Callable[..., Any], text: str) -> None:
    if method.__doc__:  # Python leaves them out with -OO
        method.__doc__ = f"{inspect.cleandoc(method.__doc__)}\n\n{text}\n"


class Operators:
    """``+ - * / **`` with a number, an array or images on either side; ``_operator`` says what they return.

    They always make new images: an image that stands in a calculation does not change.
    """

    # numpy leaves ``array * image`` to these classes, instead of making an array of images.
    __array_ufunc__ = None

    def _operator(self, other: Any, operator: str, reverse: bool = False) -> Any:
        """Return ``self <operator> other``, or with ``reverse`` ``other <operator> self``."""
        raise NotImplementedError

    def __add__(self, other: Any) -> Self:
        return self._operator(other, "+")

    def __radd__(self, other: Any) -> Self:
        return self._operator(other, "+", reverse=True)

    def __sub__(self, other: Any) -> Self:
        return self._operator(other, "-")

    def __rsub__(self, other: Any) -> Self:
        return self._operator(other, "-", reverse=True)

    def __mul__(self, other: Any) -> Self:
        return self._operator(other, "*")

    def __rmul__(self, other: Any) -> Self:
        return self._operator(other, "*", reverse=True)

    def __truediv__(self, other: Any) -> Self:
        return self._operator(other, "/")

    def __rtruediv__(self, other: Any) -> Self:
        return self._operator(other, "/", reverse=True)

    def __pow__(self, other: Any) -> Self:
        return self._operator(other, "**")
