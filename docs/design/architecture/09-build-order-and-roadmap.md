---
created: 14.10.2026 23:50
type: architecture
status: living
tags:
  - architecture
  - roadmap
  - build-order
---
# 9. Build order and roadmap

> Living document. This section is the **single governing execution order** for
> building Autobook, and tracks build status. The build-order sections of
> [proposal 0005](../proposals/draft/0005-beancount-ledger.md) (§16; the design),
> [proposal 0002](../proposals/draft/0002-document-driven-booking-via-paperless.md)
> (§8, milestones D0–D4) and
> [proposal 0004](../proposals/accepted/0004-rules-first-mined-from-history.md)
> (milestones R1–R2) describe *what* each step contains and why; the order in
> which the steps are carried out is decided here.

The strategy (section 4.2): **test the premise first, then build in the order
that lets the tool be tried on real statements earliest, safely.** Sequencing
matters more than any individual decision.

## The execution order

Milestone IDs are those of the proposals: 0005's B0, the step numbers
2–9 it keeps from the earlier order, 0002's D2–D4 and 0004's R1–R2. They are
referenced elsewhere; the table lists them in the order they are built. The
step numbers are kept, with gaps, because the tracker's issues are named after
them (for example `5a — apply-in / apply-out contracts and idempotency
filter`). Some issue titles still name things this design dropped; what a step
contains is what this table and proposal 0005 say.

Terms used in the table: the **driver** is the separate program that gets
statements, converts them to OFX and calls Autobook's commands. The **ledger
package** is the only code that imports `beancount`; its **reader** loads the
ledger and its **writer** changes it. The **owned file** is the one ledger file
Autobook writes to. `coa`, `corpus`, `existing` and `apply-in` / `apply-out`
are the contracts between the ledger package and the rest (section 5.1).

| Order | # | Milestone | Proves / retires | Status |
|-------|---|-----------|------------------|--------|
| 1 | B0 | Spikes, recorded as tests (the licence was changed beforehand, [ADR-0005](../adr/0005-relicense-gpl-2-or-later.md)): a reader that emits `coa` and `corpus` from a synthetic ledger; content-hash stability; the root-name options check; what Fava and common editors do when the owned file is replaced under them; cost and price postings (exact weights, stable hashes, lots named through the ledger's booking) | The facts the write path rests on | done, apart from VS Code, which is checked by hand: the reader emits `coa` (version 2) and `corpus`; the content hash; the root-name options check; what Fava, vim and nano do when the owned file is replaced (ch.10); cost and price postings (`tests/ledger/test_cost_price.py`) |
| 3 | 2 + R1 | Corpus, rule mining, kNN, rolling-origin backtest harness. The corpus is exported from the existing ledger (proposal 0005 §14) | **The premise**: mined rules decide the head at measured held-out precision, and history is dense and consistent enough for kNN (k-nearest-neighbour) to abstain reliably on the **residual** the rules leave, measured on novel memos. No writes, no LLM (large language model). **Decision point; proposal 0004 is accepted or reworked on this result.** | partly built. Implemented, with tests: the `corpus` contract (parse and serialise), the normaliser with its profiles, the kNN index with both gates, rule mining (R1: creditor-ID and merchant-pattern candidates, held-out scoring), and the rolling-origin backtest with method `rule`, the kNN and token-Bayes results on the residual the rules leave, the token-Bayes control and the novel-stratum sweep, run as `autobook trial backtest` (or `python -m autobook.pipeline.trial backtest`); the reader that produces a corpus from a ledger (B0); and `autobook export`, which prints it (section 5.5). Not yet built: `autobook trial mine` and the candidate file (R2, #179). The tests use synthetic corpora and ledgers. The report on real history is recorded in [proposal 0004, *R1 result*](../proposals/accepted/0004-rules-first-mined-from-history.md#r1-result) (#181): mined rules decide 28.0 % of 21,310 held-out rows at 99.4 % precision, and kNN abstains reliably on the residual (97.3 % precision on 20.0 % of its novel rows, gates 0.4/0.9). **Decision: proceed**; proposal 0004 is accepted. |
| 4 | D0 + D2 | Paperless spikes for bills, then the linkage backtest | **The second premise**: linked bills resolve a meaningful share of the residual. Read-only. **Decision point** for D3 and D4; **proposal 0002 is accepted or revised on this report.** | done. Built, with tests on synthetic data: the read-only paperless client, the bill matcher and the linkage report (`python -m autobook.pipeline.trial linkage`), whose residual is the kNN's abstentions, not yet the full cascade's. The D0 checks and the report on real data are recorded in [proposal 0002, *D2 result*](../proposals/draft/0002-document-driven-booking-via-paperless.md#d2-result) (#182): 163 of the 13,438 rows the kNN abstains on gain a linked bill (1.2 %; 3.2 % from 2024, where bills are densest), a share bounded by how many payments in a private book have a bill. The share is small, so proposal 0002 is revised on it: **Decision: keep D3; defer D4** until there is meaningful demand for document-keyed rules. Accepting proposal 0002 is a separate step |
| 5 | 3 | OFX input, admission, staging, dedup | Statements become staged lines with stable keys; a bad statement is rejected whole | built, with tests on synthetic statements: the OFX parser and admission with the full balance chain (#30: #160, #161), and the staging store with dedup and the overlap rule (#31), run as `autobook propose`. Not yet built: the check of an account's first statement against the ledger's balance (proposal 0005 §5), so a first statement that disagrees with the ledger is not rejected for it; completing a statement, and admission against the bookmark that completion leaves in the ledger. The last two come with the writer (#274). Open follow-up: #173 (a changed memo format can be refused with the wrong reason) |
| 6 | 6 + R2 | Review file with its strict parser; rules file, rule engine and the candidate file for accepting mined rules. S1 waits for step 4 (order 7) | **The loop closes here**: real statements in, accepted rules first, proposals shown, decisions recorded. Until the writer exists, `autobook decide` records the saved review file's decisions to staging and nothing is written, so shadow mode is the default state | partly built. Built, with tests on synthetic data: the renderer and `autobook review-file` (#32); the strict parser and `autobook decide`, which refuses a file that is not private and records its decisions to staging (#33: #194, #195); the rules file, its engine and the precedence order (#42); and R2: `autobook trial mine` with the candidate file, `autobook rules accept`, and the count `decide` keeps of the corrections to rows a rule proposed, from which `trial mine` offers a corrected mined rule again (#179). `propose` classifies the pending rows through the rules file and kNN and records the result in staging, so the review shows the proposed account. Not yet built: pre-marking (#46), so every row is shown as `?`; a corrected mined rule's loss of its `auto` changes only what may be pre-marked, so it takes effect only then. The review-file specification is still a draft (#126, made stable by #197) |
| 7 | 4 | Correlation pass: transfers within and across batches, `match_existing`. S1: broker settlement lines to the clearing account (proposal 0005 §18.1) | No transfer booked twice, within a batch or across batches | partly built. Built, with tests on synthetic data: the `match_existing` search and its claims (#36), the transfer pairing pass with its `transfers_pending` reservations (#297), and the amount-independent screen of creates against booked entries (#298). `propose` runs all three in the transaction of its admission (#320). The FX-leg gate keeps a transfer into another currency from being booked, on proposals, early matches and in `decide` (#128). An account the user typed that `decide` could not approve is proposed by the next `propose`, after the same search, pairing and screen, with everything known that could make it a second booking in its queue reason (#317). A skipped row is `pending` again at the next `propose` and is searched like the others, so a line the user has booked by hand meanwhile is proposed as that entry's match (#279). The review file shows under each row the entries that match it or hold it back, where the user confirms a match, chooses one with `m` or books over them, and `decide` records the choice with what was shown (#299). Not yet built: S1 (#127) |
| 8 | 5 | Ledger writer: `init`, apply, read-back, assertions, undo; the entry-format, `apply-in` and recovery specifications | Writes are exact, whole or nothing, confirmed by read-back, idempotent and reversible | planned |
| 9 | D3 | Bill linking; `autobook-doc` on created entries | Links are right and change nothing else; on a match nothing is written and the link is in staging only; order-independent matching | planned |
| 10 | S2 | Its own proposal first, bound by proposal 0005 §18; then investment statements: OFX `INVSTMTRS` input and admission, the `positions` contract, purchases and sales at cost, lots named through the ledger's booking, the positions assertion | Units are booked exactly, lots are reduced as the ledger's booking method reduces them, and a wrong investment statement is rejected whole | planned ([ADR-0006](../adr/0006-securities-and-foreign-currency-in-scope.md) is Proposed) |
| 11 | FX | Its own proposal first, bound by proposal 0005 §18; then priced postings and FX pairing in correlation | A cross-currency transfer is booked once, at the two stated amounts, never at a rate Autobook did not read | planned |
| 12 | 7 + D4 | Shadow evidence | Per-method, per-band precision (document-keyed rules and `method=llm` included) that justifies every threshold. Continuous from step 6 on; closes when there is enough evidence | planned; D4 is deferred until there is meaningful demand ([proposal 0002, *D2 result*](../proposals/draft/0002-document-driven-booking-via-paperless.md#d2-result), #182) |
| 13 | 8 | LLM tail, LLM rule drafting, thresholds on evidence | Thresholds lowered on evidence: more rows pre-marked `a` at measured precision | planned |
| 14 | 9 | Category indirection, packs, packaging | Usable by other people who keep a Beancount ledger | planned |

Step 2 and D2 are the **decision points**: if either premise fails, the design
changes before more is built on it. Proposal 0005 is accepted when B0 and step 2
have reported.

Order 2 was B1, the conversion of a GnuCash book, which is dropped: Autobook
books into an existing ledger (proposal 0005 §14). The other numbers stay.

Dropped from the earlier order: step 0's GnuCash spikes, step 1 (Scheduled
Transactions; Beancount has none, and recurring debits are ordinary rule
candidates), D1 (statements from paperless, which is the driver's job now), and
the windows of step 9. The paperless spikes of proposal 0002's D0 that concern
bills (document history and its actor, custom-field queries, whether every
other document has an owner) are done with D2, before it reports. D0's spikes on
statement files and on setting a document link no longer apply.

**Tests.** Everything runs in `nox -s gate` against synthetic ledgers in
temporary directories, on every supported Python version. The Docker test
environment is for paperless alone. A real ledger, or a copy of one, is opened
only by a human, attended.

## Why this order

The proposals order their steps by information gained per hour. This order
optimises a related but different goal: **how soon the tool can be tried on
real statements**. The smallest loop that lets a user judge the tool is admit →
classify → show the proposals: steps 2, 3 and 6. It needs no writer, no
correlation and no LLM, so the review file moves ahead of the write path. It
does include the rules file (R2): its rules are mined from history and accepted
in a text file, and they make the first loop deterministic for the head of the
volume (proposal 0004).

Some things keep their place for reasons that are not preference:

- **B0 comes first.** The licence under which code that imports `beancount` can
  be distributed is already settled (ADR-0005, accepted on its own). B0 records
  as tests the facts the write path rests on.
- **Step 2 follows at once.** It is the only step that can invalidate the
  classification design rather than delay it: if history is too sparse or
  inconsistent for kNN to abstain reliably, the answer is a different design, not
  a lower threshold. It produces a backtest report over the existing ledger's
  history with no review file and no writes, so it costs the "try it early" goal
  nothing. D2 follows for the same reason.
- **Step 4 comes before step 5.** A writer without the correlation pass
  double-books every transfer between the user's own accounts.
- **S2 and FX come after the writer.** Both widen what it writes (costs, lots,
  prices); the widening is checked against a writer that is already proven.
  The cash side of trades (S1) needs no widening of the writer; it comes
  with step 4, whose match search and claims its trade screens use.
- **Step 9 stays last.** A pack is validated against the user's history with
  the same machinery that scores a candidate rule (proposal 0005 §15), and
  category mappings are derived from booked history. Built earlier, both would
  rest on fake data.

Two consequences follow:

- **Shadow mode is structural.** With the review file landing before the
  writer, there is no write path during early use, so shadow mode is the
  default state by construction rather than a month to schedule. Step 7/D4 now
  tracks the *evidence*, continuously, and closes when there is enough of it to
  justify step 8's thresholds. The decisions saved meanwhile are the correction
  corpus, so none of that work is thrown away.
- **Nothing in this order waits for the driver.** No Autobook command starts an
  editor or another program (section 5.5), so each step can be exercised by
  running the commands by hand on OFX files. The driver is built to its own
  plan (section 5.4).

This order folds in the reasoning of tracker issue #13 and the build order of
proposal 0005 (tracking issue #100).

## Stopping points

- After **6**: proposals for real statements, reviewed in the editor, decisions
  recorded; nothing written to the ledger.
- After **5** (with D3 for documents): a working personal tool — `autobook
  apply` with the saved review file books the batch.
- After **7/D4**: measured precision, enough to justify pre-marking more rows.
- After **9**: a tool other people can use.

## Where to start contributing

The spikes of B0 and fixtures: synthetic OFX statements and synthetic ledgers
that tests build in temporary directories. Normalisation profiles for banks
other than the reference ones are the most independent contribution; the
normaliser and the backtest exist, so every profile comes with its own backtest
numbers.

## Deferred, with seats reserved

Not built early, but the design leaves room for them:

- **Line-item splits from invoices** (proposal 0002 §9) — the split-specification
  format and the exact-sum rule already accommodate them. They would also
  require amending the "splits are rules-tier only" MUST (AGENTS.md, proposal
  0005 §6.1) through a **new ADR**, not just a proposal; the candidate is listed
  in the [ADR index](../adr/README.md).
- **Unattended runs** **[DEFERRED]** beyond v1 — approval is a save of the
  review file, so a run with nobody to save one would need a different approval
  model (section 7.1).
- **`balance` directives from statements** — a statement's closing balance is
  the bank's figure. Writing it as a `balance` directive once every line is
  applied would make the check permanent, and would put a standing error into
  the ledger whenever the user and the bank disagree. Not in v1 (proposal 0005,
  *Open questions*); it would also widen "transactions only".
- **A richer review surface** — none, a Fava extension, or a terminal UI.
  Decided at step 9 (order 14), on what the review file has turned out to lack
  (proposal 0005, *Open questions*).

Outside this order altogether:

- **The driver.** Getting statements, converting them to OFX with ofxstatement,
  deciding when to run, opening the review file in an editor and notifying the
  user belong to a separate project in its own repository, with its own plan
  (section 5.4). Besides OFX files, the driver may pass a producer string and
  the original statement's checksum per file (proposal 0005 §4.1).

**Securities and foreign currency.** Proposals 0001 and 0005 once excluded
both permanently. [ADR-0006](../adr/0006-securities-and-foreign-currency-in-scope.md)
brings them into scope in phases: S1 (the cash side) with step 4, S2 (units at
cost) and FX (priced postings) as their own steps after the writer. Until a
phase lands, its lines are held back as proposal 0005 §1 and §7 say; an
investment statement is rejected whole until S2.
