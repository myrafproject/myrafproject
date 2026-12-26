"""Speed of the IRAF interpolants on ``sample.fits``. Runs only on request: ``pytest -m speed``.

The target is for the maintainer's Linux PC with nothing else running (plan
question 44); a slower or busy machine may miss it.
"""

import time
from collections.abc import Callable

import pytest

from myraflib.fits import Fits
from myraflib.choices import INTERPOLANTS

TARGET = 10.0  # seconds, for any one operation

pytestmark = pytest.mark.speed


def _check(operation: Callable[[], object]) -> None:
    start = time.perf_counter()
    operation()
    seconds = time.perf_counter() - start
    print(f"{seconds:.2f} s")  # shown with -s or -rP
    assert seconds < TARGET


@pytest.mark.parametrize("interpolant", INTERPOLANTS)
def test_shift(sample: Fits, interpolant: str) -> None:
    sample.data()  # reading the file is not timed
    _check(lambda: sample.shift(3.3, -2.7, interpolant=interpolant, match_iraf=True))


@pytest.mark.parametrize("interpolant", INTERPOLANTS)
def test_rotate(sample: Fits, interpolant: str) -> None:
    sample.data()
    _check(lambda: sample.rotate(10, interpolant=interpolant, match_iraf=True))


@pytest.mark.parametrize("method", ["wcs", "stars"])
@pytest.mark.parametrize("interpolant", ["linear", "sinc", "lsinc"])
def test_align(sample: Fits, method: str, interpolant: str) -> None:
    reference = Fits(ccd=sample.ccd()).shift(6, -4)
    _check(lambda: sample.align(reference, method=method, interpolant=interpolant, match_iraf=True))
