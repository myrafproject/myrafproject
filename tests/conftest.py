"""What the tests share."""

import numpy as np
import pytest
from astropy.io import fits as fts
from astropy.io.fits import Header

from myraflib import Fits, FitsArray


@pytest.fixture
def defaults(monkeypatch):
    """The settings a user has who changes none; the older tests turn high precision on for good."""
    monkeypatch.setattr(Fits, "high_precision", False)
    monkeypatch.setattr(FitsArray, "high_precision", False)


@pytest.fixture
def make(tmp_path):
    """Write an image and return its Fits: make(data, name="a.fits", KEY=value)."""

    def _make(data, name="image.fits", header=None, **cards):
        head = Header() if header is None else header.copy()
        for key, value in cards.items():
            head[key.replace("_", "-")] = value
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        fts.writeto(path, np.asarray(data), header=head)
        return Fits.from_path(str(path))

    return _make
