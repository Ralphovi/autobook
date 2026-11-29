"""Autobook — books OFX bank statements into a Beancount ledger.

The design is proposal 0005 (`docs/design/proposals/draft/0005-beancount-ledger.md`),
described in `docs/design/architecture/`. Parts of the tree still date from the
earlier GnuCash design (AGENTS.md).

**Only the ledger package (`autobook.book`) imports `beancount`; nothing imports
`gnucash` or `ofxstatement`.** Input, the pipeline and staging reach the ledger
through the contracts. `ruff`'s banned-api rule and `tests/test_import_boundary.py`
enforce this. See AGENTS.md.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.0.0"
