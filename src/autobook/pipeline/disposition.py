"""Disposition — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md`.

Stub: the entry point exists so later build steps have a symbol to change; it
has no behaviour yet.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

__all__ = ["disposition_rows"]


def disposition_rows() -> None:
    """Entry point of the disposition block."""
    raise NotImplementedError
