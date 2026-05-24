"""Compatibility shim for tooling that still expects setup.py.

The canonical build metadata lives in ``pyproject.toml`` (PEP 621).
This file exists solely so ``pip install -e .`` continues to work on
older clients. ``setuptools.setup()`` with no arguments picks up all
the config from pyproject.
"""

from setuptools import setup

setup()
