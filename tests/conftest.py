"""What the tests share."""

import numpy as np
import pytest
from astropy.io import fits as fts
from astropy.io.fits import Header
from astropy.table import Table
from astroquery.simbad import Simbad

from myraflib import Fits, FitsArray


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    """The settings a user has who changes none. The older tests turn high precision on, for themselves only."""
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


@pytest.fixture(autouse=True)
def simbad(monkeypatch):
    """No test asks SIMBAD, which is not always there. The answer is Alnitak and a star outside the image."""
    queries = []

    def query_tap(query, **_):
        queries.append(query)
        return Table({"main_id": ["* zet Ori", "far away"], "ra": [85.18969, 95.0], "dec": [-2.5, 10.0]})

    monkeypatch.setattr(Simbad, "query_tap", query_tap)
    return queries
