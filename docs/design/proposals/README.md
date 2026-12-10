---
created: 26.07.2026 19:00
type: index
tags:
  - index
  - proposal
---
# Proposals

How design change flows. A proposal carries motivation, design, alternatives
considered, and graduation criteria, and moves from `draft/` to `accepted/`.
An accepted proposal is frozen — supersede it rather than editing it.

Start one from [`../templates/proposal.md`](../templates/proposal.md).

## Draft

| # | Title | Tracking |
|---|-------|----------|
| [0001](draft/0001-gnucash-auto-booking-pipeline.md) | GnuCash auto-booking pipeline | — |
| [0002](draft/0002-document-driven-booking-via-paperless.md) | Document-driven booking — statements and bills from paperless-ngx | — |
| [0003](draft/0003-windowed-interface-and-command-line.md) | Windowed interface, user journey and command line | [#73](https://github.com/Ralphovi/autobook/issues/73) |
| [0005](draft/0005-beancount-ledger.md) | Autobook: OFX statements into a Beancount ledger — the whole system design; replaces 0001 and 0003 | [#100](https://github.com/Ralphovi/autobook/issues/100) |

## Accepted

| # | Title | Tracking |
|---|-------|----------|
| [0004](accepted/0004-rules-first-mined-from-history.md) | Rules first — mined from history | [#92](https://github.com/Ralphovi/autobook/issues/92) |

---

Proposal 0001 was the whole system design for GnuCash. It is replaced by
proposal 0005 (below) and kept as a draft until 0005 is accepted. Its own
acceptance was tied to build order step 2 — corpus export, kNN, and the backtest
harness — reporting. That step still exists in 0005 and still tests the central
premise: that the user's own booking history is dense and consistent enough for
nearest-neighbour classification to abstain reliably. If it is not, the design
changes rather than the threshold, and accepting the proposal beforehand would
freeze a decision the evidence has not yet supported.

Proposal 0002 amends 0001: for the rows in its *Changes to proposal 0001* table,
0002 governs. It is accepted separately, when its own premise test — milestone
D2, the linkage backtest — has reported.

Proposal 0003 (replaced by 0005, like 0001) adds the command-line verbs and
their contract, and GTK4 windows as a client of them; it amends 0001 in the rows of its *Changes to proposal
0001* table. It is accepted when the Trial window and the Review window have
met its graduation criteria at step 9; until then the text review file is the
only review interface.

Proposal 0004 amends 0001 the way 0002 does: the rules tier is built first and
mined from the user's history, and kNN is judged on the residual. Its milestones
R1 and R2 ride on 0001's steps 2 and 6, so the execution order keeps its
sequence. It was accepted when R1 had reported: the result and the decision are
its *R1 result* section (#181).

Proposal 0005 is a new whole-system design and is self-contained. Autobook is
handed OFX statements and books them into a Beancount v3 plain-text ledger; the
GnuCash book is converted once and retired; an outside driver fetches and
converts statements. It replaces 0001 and 0003, which stay in `draft/` untouched
and are withdrawn when 0005 is accepted. 0002 and 0004 still apply, read against
0005, with the changes its *Relation to the other proposals* section lists. It
is accepted when its milestones B0 (the relicensing ADR and the spikes) and B1
(the conversion, verified against the book) have reported. The architecture
chapters and `AGENTS.md` already describe this design.

The proposals describe *what* each build step contains. The order in which the
steps are carried out is decided in one place:
[architecture section 9](../architecture/09-build-order-and-roadmap.md).
