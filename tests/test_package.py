"""The package as a user gets it."""

from importlib import metadata

import myraflib


def test_one_version():
    assert metadata.version("myraf") == myraflib.__version__
