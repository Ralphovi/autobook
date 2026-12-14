"""Batch gate — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md`.

Stub: the entry point exists so later build steps have a symbol to change; it
has no behaviour yet.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

__all__ = ["check_batch"]


def check_batch() -> None:
    """Entry point of the batch gate block."""
    raise NotImplementedError
