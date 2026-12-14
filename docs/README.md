# Autobook — documentation

This repository is the source of truth for Autobook's documentation. It is
authored in Markdown and read in Git, GitHub, or any editor. There is no
published site.

## Where things live

| Path | What it is |
|------|------------|
| [`design/`](design/README.md) | **Start here.** Decision records, proposals, and the living architecture description, in three classes with different change processes. |
| [`design/proposals/draft/0005-beancount-ledger.md`](design/proposals/draft/0005-beancount-ledger.md) | The design. Read this before anything else. |
| [`design/proposals/draft/0002-document-driven-booking-via-paperless.md`](design/proposals/draft/0002-document-driven-booking-via-paperless.md) | Bills from paperless-ngx; applies where 0005 lists it. |
| [`design/architecture/`](design/architecture/README.md) | The living description of the design. |
| [`tools/`](tools/lint_docs.py) | `lint_docs.py`, run by `nox -s docs` as part of the gate. Not documentation. |

Repository conventions — worktree discipline, PR gates, the hard rules for
anything that writes to a ledger, and the review rubric — are in
[`AGENTS.md`](../AGENTS.md), not here.
