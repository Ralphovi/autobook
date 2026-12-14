"""Smoke test: the package imports."""

from __future__ import annotations

import autobook


def test_package_imports() -> None:
    assert autobook.__version__
