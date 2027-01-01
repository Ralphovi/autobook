---
created: 20.11.2026 20:49
type: proposal
status: draft
author: Eduard Ralph
tracking-issue: 100
tags:
  - proposal
  - beancount
  - ledger
  - design
---

# Autobook: OFX statements into a Beancount ledger

> **Proposal 0005 — the whole system design.** It replaces
> [proposal 0001](0001-gnucash-auto-booking-pipeline.md) (the GnuCash design)
> and [proposal 0003](0003-windowed-interface-and-command-line.md) (windows and
> command line). This document is self-contained: nothing in it needs 0001 or
> 0003 to be read first. Both stay in `draft/` untouched until this proposal is
> accepted, and are withdrawn then.
>
> [Proposal 0002](0002-document-driven-booking-via-paperless.md) (bills from
> paperless) and [proposal 0004](../accepted/0004-rules-first-mined-from-history.md)
> (rules first, mined from history) still apply, read against this document
> where they say "0001". What changes in them is listed under *Relation to the
> other proposals*.
>
> **Three decisions shape it:**
>
> 1. Autobook books into the user's existing **Beancount v3** plain-text
>    ledger. Nothing is converted into it (§14).
> 2. Autobook is **not the pipeline driver**. It is handed OFX statements and
>    books them into the right accounts. Fetching and converting statements is
>    done by a separate project.
> 3. **The books must be correct at the end.** An import with an error is
>    rejected, not accepted.
>
> It rests on **Autobook's relicensing** as GPL-2.0-or-later, because
> Beancount is GPL-2.0-only (§13). That is
> [ADR-0005](../../adr/0005-relicense-gpl-2-or-later.md), accepted ahead of
> this proposal and on its own, which supersedes
> [ADR-0002](../../adr/0002-gpl-license-and-dco.md).
>
> **Securities and foreign-currency postings are in scope**, in three phases
> (§18): the cash side of trades in v1, the units at cost and priced postings
> in later build steps, each designed in a proposal of its own. That is
> [ADR-0006](../../adr/0006-securities-and-foreign-currency-in-scope.md),
> which ends the permanent exclusion this proposal used to carry over from
> 0001.
>
> Accepted when milestones B0 and 2 (§16) have reported.

## In plain language

You hand Autobook a bank statement as an OFX file. For each line it works out
which account the money went to or came from. It writes its proposals into a
text file, with the ones it is sure about already marked as accepted. You look
through the file, fix what is wrong, and save it. Autobook then adds the
accepted lines to your ledger as transactions.

Your ledger is a Beancount file: plain text. Autobook adds its transactions to
one file of its own that your ledger includes. It checks the result by loading
the ledger again. If anything is wrong, it puts the file back as it was. You
can see every booking Autobook made in your editor or in Fava, and undo a
whole batch with one command while its statement is still open.

Your ledger is the record; Autobook's own store only holds the statements it
is still working on. A statement is finished when every line of it is in the
ledger and the ledger's balance agrees with the bank's. Autobook then forgets
the statement and notes one thing per account: "reconciled through this
date". Nothing before that date is matched again. Every booking in a bank or
card account must be backed by a line on a statement; cash accounts are the
exception, since the money you spend from them never appears on one.

A broker's statements work the same way. The cash side of a trade is booked
like any other line, into a clearing account; later, the broker's investment
statement books the units bought or sold against it. Autobook never looks up a
price or an exchange rate: it books only the amounts the statements state.

Autobook does not fetch statements, run converter plugins, or decide when to
run. Another program does that and calls Autobook's commands.

## Goal

Book bank and broker statement lines into a Beancount ledger without writing
transactions by hand.

Target: ~90–95% of lines proposed with enough confidence to be pre-marked `a`
(accept) in the review file; the rest decided by the user in that file.
**Approval is saving the review file**: nothing reaches the ledger that was not
marked `a` in the saved file.

The residual is not a modelling failure. It is genuinely ambiguous data — was
that Amazon order household or a gift? — which a statement line does not
contain the information to resolve.

Secondary goal: usable by other people who keep a Beancount ledger.

## Design

### 1. Scope

**In scope:** taking OFX statements (bank and card statements; investment
statements from S2), assigning a destination account to each
line, getting the user's approval, and writing the approved lines into the
ledger as transactions.

**Not Autobook's job — the driver's.** Getting a statement from the bank or
from a document store, converting it to OFX with ofxstatement, deciding when
to run, opening the review file in an editor, and notifying the user. The
driver is a separate project in its own repository. Autobook never imports or
runs ofxstatement.

**Not Autobook's job — the user's.** The chart of accounts (`open` and
`close`), commodities and their booking methods, balance assertions, prices,
and every transaction that does not come from a statement line. Beancount has
no scheduled transactions and no assistants; Autobook does not add them.

**Securities and foreign currency are in scope, in phases**
([ADR-0006](../../adr/0006-securities-and-foreign-currency-in-scope.md), §18).
Proposal 0001 excluded both permanently, and earlier drafts of this proposal
carried the exclusion over; ADR-0006 ends it.

- **S1, the cash side (v1).** Trade, fee, dividend, withholding-tax and
  interest lines on a broker's settlement statement are ordinary lines. A
  trade is booked to a configured **clearing account**, as a plain
  two-posting, one-currency entry.
- **S2, the units side.** OFX investment statements book the units bought or
  sold at cost against the clearing account.
- **FX, priced postings.** A transfer between two of the user's accounts in
  different currencies is booked once, with both observed amounts.
  Foreign-currency spending that the bank already debited in the account's
  currency was always in scope; it arrives as an ordinary line.

S2 and FX need postings with a cost (`{…}`) or a price (`@@`), which the v1
writer does not produce. Until a phase's build step lands, the lines it would
book are held back as §7 and §18 say — for FX legs the FX-leg gate decides
(out of scope, queued as a possible FX leg, or matched to an entry the user
wrote); every other such line gets the disposition `out_of_scope` (an
investment statement, which v1 cannot parse, is rejected whole instead,
§18; a settlement-account line before S1's step is neither: it is staged
and reviewed as an ordinary row, §18.1): recorded, shown as skipped,
kept out of the review queue (except where §7 shows it: on a
multi-currency source for `m` or `s`, and on any source whenever it
has a match candidate, for `m`, or evidence that defers an assertion —
exact candidates or settlement evidence — for an evidence-only decision;
never for a create), and **excluded from coverage and drift metrics**.
Otherwise the drift detector sees permanently low coverage and is tuned until
it stops catching real drift. The same disposition marks the few investment
transactions that are booked from another statement (§18.2).

**Unknowable splits** are a data limitation, not a scope choice: splitting a
supermarket charge needs receipt lines the statement lacks. Determinable
splits are in scope through rule templates (§6.1), and splits whose parts the
user knows — a loan instalment's interest and principal — through the review
file, where the user types the parts (§12, *A split the user writes*).

### 2. Principles

1. **The books must be correct at the end.** A silently wrong booking is worse
   than a loud failure and worse than no booking. Whatever Autobook can check,
   it checks, and a failure rejects rather than degrades:
   - a **statement** is admitted whole or not at all (§5);
   - a **batch** is booked whole or not at all (§10.3);
   - a rejection is loud: a non-zero exit code and the reason.
2. **The ledger belongs to the user.** Autobook reads all of it and writes
   only transactions, only into its own file (§10.1). It never changes an entry
   it did not create.
3. **Approval is the saved review file.** Nothing is booked that was not
   marked `a` there, with exactly the account, amount and date shown.
4. **Abstention is a feature.** A classifier that says "never seen this" is
   worth more here than one that is right slightly more often. Thresholds move
   on backtest evidence, never to fix one annoying line.
5. **Deterministic first.** Rules, then kNN, then an optional language model,
   so that as much as possible is explainable and identical on every run.
6. **Autobook does not second-guess a well-formed statement.** It cannot know
   how an OFX file was produced; converting it correctly is the job of
   ofxstatement and the driver. Autobook checks the file for consistency and
   its own work for correctness.

The only case where a batch proceeds without a line is a line that cannot be
booked for a reason of its own: no confident account, an account not open on
its date, an ambiguous match. That line is **queued**: shown for review,
neither booked nor lost, and counted as outstanding in the balance check.

### 3. Architecture

One program, one process. Python, GPL-2.0-or-later.

```
   driver (separate project)
     │  OFX files, optional producer string        ▲ exit code, --json,
     ▼                                             │ review file
┌─ AUTOBOOK ──────────────────────────────────────────────────────┐
│                                                                  │
│  input        parse OFX → admit (whole statement or nothing)     │
│                                                                  │
│  pipeline     normalise → dedup → correlate (transfers,          │
│               match_existing) → classify (rules → kNN → LLM)     │
│               → dispose → batch gate → stage → review file       │
│                                                                  │
│  staging      SQLite: statements, proposals, decisions           │
│                                                                  │
│  ledger       reader: accounts, corpus, existing entries         │
│  package      writer: append, read back, assert, undo            │
│               (the only code that imports beancount)             │
└───────────────────────────────┬──────────────────────────────────┘
                                │ reads every file; writes one
                                ▼
        main.beancount ── include ──▶ autobook.beancount (owned)
```

**The import rule.** Only the ledger package imports `beancount`, enforced by
the linter. Everything else reaches the ledger through four typed contracts
(§4.4; S2 adds a fifth, §18.2), which serialise to JSON for fixtures and for `--json` output. This is
what keeps input, pipeline and staging testable against fixtures, with no
ledger on disk.

There is no second process. The GnuCash design needed one because the GnuCash
bindings could not be installed into a virtual environment; Beancount is an
ordinary dependency with wheels for Linux, macOS and Windows on Python
3.9–3.14.

### 4. Interface

#### 4.1 What the driver hands over

| In | Notes |
|---|---|
| One or more OFX files | Bank and credit-card statements; from S2 also investment statements (`INVSTMTRS`, §18.2). Parsed by Autobook's own parser (standard library only). It reads the account ID, the currency, the statement period, the ledger balance, and per line the ID, date, amount, name and memo. The memo must arrive unmodified: normalisation is Autobook's. |
| Optionally, a producer string per file | The converter plugin's name, version and memo-format version (§4.6). Recorded with the statement and part of the version tuple (§9.3). Whatever comes before it, the driver writes the **memo-format version last**: Autobook reads it as the string's last space-separated token, where that is a non-negative integer in ASCII digits. A string of any other shape has an unknown version (§4.6 rule 7). |
| Optionally, an original checksum per file | The checksum of the original statement the file was converted from (the PDF or CSV the converter read), as the driver states it: an opaque string of 1 to 128 printable ASCII characters without spaces, compared only for equality. The driver must compute it the same way on every run (one algorithm, one encoding, for example the lower-case hex SHA-256 of the original file's bytes); a value in another form is simply a different value, and only the overlap rule then catches a repeat. Recorded with the statement. It lets admission recognise a statement **converted twice** (§5): a new converter version or different whitespace changes the OFX file's checksum but not the original's. Autobook never sees the original and cannot verify the value, so it is used only to reject a file, never to admit or skip one. |
| The saved review file | To `autobook decide` or `autobook apply`, only after the editor that saved it has exited; checked when it is parsed (§12). |

#### 4.2 Commands

Every command accepts `--json` for machine-readable output. None of them
starts an editor or another program.

| Command | Does | Touches the ledger |
|---|---|---|
| `autobook init` | Create the owned file with its header; print the `include` line for the user to add | creates the owned file |
| `autobook propose [--producer FILE STRING]… [--originals-from -] FILE…` | Each `--producer` names one of the `FILE` arguments by the same path string and attaches its value to that file. Original checksums are not passed as arguments, which other users of the machine can see: with `--originals-from -`, `propose` reads them from standard input as records ended by a NUL byte (a path cannot contain one), at most one per file: the checksum, a tab, then the path exactly as given as a `FILE` argument, as raw bytes compared byte for byte with the argument as the system passed it (no encoding is assumed); a file without a record has no original checksum. A checksum that is not 1 to 128 printable ASCII characters without spaces, a record without a tab or not ended by a NUL byte (bytes after the last NUL included), a record or `--producer` naming no `FILE` argument, a second record (or second `--producer`) for the same file, a `--producer` string that is not UTF-8 (it is stored as text), or the same path string given twice as a `FILE` argument, is a usage error (exit 2); the message names the record's position and what is wrong with it, never the checksum or the producer string. Admit the statements, dedup, correlate, classify, dispose, run the batch gate, stage | read |
| `autobook pending` | Count and list pending proposals; exit 1 when there are none | none |
| `autobook review-file` | Write the review file to standard output | read (account list) |
| `autobook decide --from FILE` | Parse a saved review file and record its decisions to staging; `--check` parses only | read (account list) |
| `autobook apply --from FILE` | `decide`, then book the approved rows: write, read back, assert | **write** |
| `autobook undo BATCH` | Remove what a batch created; asks for confirmation unless `--yes` — except a batch holding an S1 trade create, whose confirmation `--yes` cannot bypass (§18.1): non-interactively it refuses without writing | **write** |
| `autobook resolve BATCH --keep-current` | Clear an interrupted batch's journal while keeping the user's version of the owned file; check each row against the ledger as it stands (§10.4); `--dry-run` lists only | writes staging and the journal directory, never the ledger |
| `autobook forget PATH` | Remove the staging record of a pre-image the user has deleted; refuses while the file exists | writes staging (under the writer lock) |
| `autobook status` | Last run, pending counts, the version tuple in force, entries that differ from staging, kept pre-images whose content changed, the **coverage** of every source account (below), every account's **bookmark** and the ledger's (§11.3) with the account holding it back, a reconciled period that changed, and every open statement that cannot complete, with its reason. | read |
| `autobook export` | Print the reader's contracts (`coa`, `corpus`, `existing`), for inspection and for the trial | read |
| `autobook trial backtest …` | Rolling-origin backtest (§9.1) | read |
| `autobook trial mine` | Mine rule candidates from history (proposal 0004) and score each on its own on the held-out rows. Takes `trial backtest`'s options, `--rules`, `--min-precision` and `--min-held-out`; `--out` is the private candidate file and may not be the rules file or staging | writes only its candidate file |
| `autobook trial accept` | Record this trial's version tuple for production | none |
| `autobook rules cluster` · `test RULE` | Cluster unresolved rows; score a candidate rule against history | read |
| `autobook rules accept --from FILE` | Take back a saved candidate file of `trial mine`: append each rule marked `a` to the user rules file and record it, and each candidate marked `x`, in staging, all or nothing. Takes `--coa` (the targets are checked against it), `--rules` and `--check` | writes staging and appends to the user rules file |

**Coverage** (proposal 0002 §3.3) is the part of `autobook status` that
shows which accounts the balance check protects. It reads the configured
sources and their statement currencies (§4.5), `statements`,
`proposals` and `correction_holds` (§11), and lists, per source account and per currency
the source's statements carry (§5, *Overlap is judged per currency*), the
admitted statements carrying it in coverage order, each with its covered
days. Under one currency only, its `balance_currency` where it carries
it, else its `CURDEF`, a statement also shows its
balance check (`passed` and its anchor, or `not_possible` and the reason,
§5) and its last recorded assertion (`asserted`, or `deferred` with its
reason and batch, §10.3 step 7, or none yet); under any other currency it
carries it is shown as unchecked. Every day not covered from the
earlier of the earliest covered day of a currency and the account's
earliest staged line in it (as step 7 counts coverage) through the latest of its covered days
and of the dates of its statements' closing balances in that currency is
shown as a **gap**,
read from the stored coverage, whatever the recorded reasons say. A
configured source or currency with no admitted statement that states a
dated closing balance in it is listed as **unprotected**, and every hold
in force is shown against each source it covers. It reruns no check.

#### 4.3 Exit codes

| Code | Meaning | Written |
|---|---|---|
| 0 | Done | as the command says |
| 1 | Nothing to do | nothing |
| 2 | Usage or configuration error | nothing |
| 3 | The batch gate or the version gate refused (§9.2, §9.3) | nothing, except the source holds a refused `propose` records (§9.3) |
| 4 | The ledger is not writable as expected: the owned file is not included, its root-name options differ from the main file's, a ledger file changed during the run, another Autobook run holds the writer lock — or a **conflict**: the owned file was saved, or its permissions changed, during the write | nothing, in a refusal. In a conflict, staging records nothing as applied, but the entries may still be in the ledger (a save that kept them, such as an edited narration, stays at the owned path): the user's saved version is at the owned path, every displaced version is kept as a file beside the journal, and `autobook status` names them; the driver reports a conflict for the user to resolve, not a clean refusal, and must not retry until `autobook status` shows it resolved |
| 5 | The review file, or the candidate file of `rules accept`, did not parse, or is not private (§12); the line number or the reason is on standard error | nothing from the review file; for `apply`, a journal recovery that ran before the parse (§10.3) stands and is reported |
| 6 | The read-back or an assertion failed; no row of the batch was committed | nothing of Autobook's remains: the owned file holds its previous content again. A change to another included file that caused the failure is someone else's edit and is left as it is. If the batch was exchanged in, the previous file was restored and the rejected batch is kept as a pre-image beside the owned file and recorded in staging; a matched-only batch wrote nothing, so there is nothing to restore and no pre-image |
| 7 | A statement was rejected at admission; the reason is reported per file | no line staged from that statement; its rejection and any source hold it raises are recorded (§5); the other statements of the call proceed (a periodless source's first call: all or none, its holds against a discarded statement discarded too, §5) |

The numbering is fixed when the first command that returns 3–7 lands.

#### 4.4 Contracts between the ledger package and the rest

Account paths are lists of components.

| Contract | Content |
|---|---|
| `corpus` | One row per historical transaction with exactly two postings, one in a configured source account, both in the same currency, neither with a cost or price: raw memo, amount in integer cents, sign, source account, destination account, date, provenance. Unchanged from the implemented version, and unchanged by S2 and FX (§18): a booking to a clearing account is an ordinary row; an entry with a cost or a price is not a row, and neither is one whose postings are in a commodity the ledger declares as a security (a transfer of units has no cents and is no cash classification). |
| `coa` | Per account: path; root category (`assets`, `liabilities`, `equity`, `income`, `expenses`, independent of renamed root names); `open` date; `close` date or null; the currencies its `open` directive allows (empty means any). |
| `existing` | Autobook IDs found in the ledger, with file and line and the entry as loaded. Match candidates in a date window for every searched account (a source account and, for a transfer, each destination leg), each with its **claim key** (§8.2: the entry's `autobook-id` if it has one, else its content hash), its content hash and its review fingerprint (§18.1, what approvals bind to), **claim-blind**: the pipeline applies claims for ordinary matching, and the trade screens of §18.1 see claimed entries too. For every source account **and every searched destination leg into one of the user's accounts** (an unimported one included), also the raw material of §7's **amount-independent transfer screen** in each line's window: every movement **in each searched account's own sign and currency** (the row's net movement in that account: a credit in the destination of a debit line) at any amount, in an entry carrying an `autobook-id`, as a **list of occurrences** (each
with its `autobook-id`, review fingerprint and the ID's ledger-wide count,
so a copied entry is never collapsed into one) — raw and claim-blind; the reader does not decide an entry's origin: the pipeline joins the IDs to staging (which source line's row created it) and applies the account-and-currency claims, "not yet matched there", before it captures the review baseline and when it rebuilds it, so the review shows and binds the same set apply checks. For every settlement account, also its **settlement-window evidence**: every entry in the window that moves the settlement account — trade evidence or ordinary — at any amount, claim-blind, independent of the exact-match filter (§18.1's settlement screen). The root-name options. Every loaded file with its SHA-256. The load's errors. Per candidate, its date, payee, narration and postings (account, units, cost, price), its net movement per account and currency (what the trade predicate of §18.1 compares) and a reader-computed **trade-evidence** flag, exactly as §18.1 defines it ("What other lines may not take"), evaluated on typed inputs the pipeline passes in (the clearing accounts recorded for each source, active and retired, and the known currencies), never by reading staging itself, so the pipeline needs no commodity directives. |
| `apply-in` / `apply-out` | In: per row the proposal ID, disposition, accounts or split specification, amount in cents, currency, date, narration, optional document URL, optional match hash; for a match how it was decided and its canonical identity; for a trade create its expected clearing account; and **every check input** apply, read-back and recovery need, so the writer never reads staging: the approval baselines the review showed (§18.1, an empty set distinct from none), the per-leg FX gate results and the gate's inputs (§7), the clearing-account registry (§7), the claims and claim fingerprints the screens rely on (§8.2), the holds in force (§5, §8.2) and the closing-balance inputs of step 7 (§10.3), with each account's bookmark (§11.3). All of them are journaled. The field-by-field list is fixed by the `apply-in` specification before the writer is built (§16). From S2 and FX also units, commodity with its original typed identifier, cost or price, and the lots reduced (§18). Out: per row `{proposal_id, entry, status}`; per batch the assertion results, for each closing balance step 7 reached, keyed by its statement's checksum (which `apply-in` passes with every closing balance), `asserted`, `failed` or `deferred` with its reason (§10.3 step 7); every statement the batch completed, and each account's new bookmark (§11.2, §11.3). |
| `positions` (S2; specified by its proposal, §18.2) | Per investment account and commodity: the units held on a date, the lots with their cost and date, the account's booking method, and the ISIN and any declared `ofx-secid:` of every declared commodity. |

#### 4.5 Configuration

TOML under `$XDG_CONFIG_HOME/autobook/`; data under `$XDG_DATA_HOME/autobook/`.
It names the main ledger file and the owned file, and per source: the OFX
account identity — the account ID **qualified by the institution** (`BANKID`
and, where the configuration names one, `BRANCHID` for a bank account — an
optional OFX field: a source configured without it matches a statement
without it, one configured with it requires it — and the account type; the
remaining fields must still match exactly one source, else the statement is
rejected whole; for a credit card the
issuer the configuration names, matched against the statement's signon
institution (`ORG`/`FID`), a card statement whose issuer cannot be
established or matches several sources being rejected whole), since an
`ACCTID` alone is not unique across banks — the ledger account, whether the line IDs are bank-supplied or
synthesised, the statement currency or currencies, the normalisation profile,
whether the bank prints no statement period (a **periodless** source,
§4.6 rule 3, §5), and for a payment provider its memo pattern and `mode` where relevant; for a
broker, the clearing account, and from S2 the investment account, the gains
account and where fees go; from FX, the account pairs that may transfer
between currencies (§18); and `known_currencies`, the commodities the user
declares to be currencies beyond the statement currencies (§18.1); and
`cash_accounts`, the ledger accounts that have no statements (§11.2), which
Autobook never matches, reconciles or bookmarks.
Autobook cannot learn any of these from the file. Credentials are never in the
configuration; they go in the Secret Service.

#### 4.6 The OFX profile

The **profile** is what a converter must emit for its statements to be
admitted. It is what ofxstatement (0.9.4 or later) writes when its plugin
follows the rules below. Each rule says what the converter guarantees and
what Autobook does with it; where a rule can be checked in the file, a file
breaking it is rejected at admission (§5).

1. **Syntax.** The OFX 1.0.2 header (`OFXHEADER:100`, `DATA:OFXSGML`,
   `VERSION:102`) with ofxstatement's body: closed tags and XML escapes. The
   body is UTF-8 (`ENCODING:UTF-8`) or ASCII (`ENCODING:USASCII` with
   `CHARSET:NONE`); a header that leaves either row out reads as `UTF-8`
   and `NONE`. A file declaring any other character set (a code page such
   as `CHARSET:1252`, another spelling, an empty value, a row given twice)
   is rejected as unsupported, never decoded as UTF-8 in its place, and a
   byte above 127 in an ASCII file does not parse. The parser also accepts
   leaf elements without a closing tag (OFX 1.x SGML), treats an empty
   element (`<BALAMT />`) as absent, and keeps line breaks and other
   characters inside `NAME` and `MEMO` verbatim (an unclosed one's text is
   everything up to the next tag, a line break and an indent before it
   included): normalisation is Autobook's. OFX field lengths (32 characters
   for `NAME`) are not enforced. OFX 2.x is outside the v1 profile and
   rejected as unsupported.
2. **Balances.** A converter writes the **closing balance** (`LEDGERBAL`:
   `BALAMT` and `DTASOF`) wherever the statement shows one. No opening
   balance is required in the file: OFX 1.x has no field for one in a bank
   statement, so Autobook derives it by **chaining** statements (§5). A
   `LEDGERBAL` whose `BALAMT` is empty is no closing balance at all (its
   `DTASOF` is still checked for a time of day, rule 9, but dates
   nothing); one without a usable `DTASOF` counts as no closing balance for
   chaining (its `BALAMT` is still checked for whole cents). A
   statement without a closing balance is within the profile; its own
   balance check is recorded as not possible, and it is admitted unless
   another admission rule rejects it (§5, including the recheck of the
   statements whose check it makes possible).
3. **Period.** `DTSTART` and `DTEND` are the period the statement itself
   prints, not its first and last line; no line is dated after the closing
   balance's as-of date (`DTASOF`) or after `DTEND`; and a converter never moves a line's
   date, since the date is part of what the overlap rule compares.
   In v1 a line dated before `DTSTART` rejects the statement (§5), like
   one after the cutoff; whether such lines may be admitted is settled
   for v1 (milestone 3a, D3 of #160): they stay rejected, *Open questions*.
   A converter that cannot read the
   period fails, unless the driver supplies it (some statements of a period
   without transactions print none). Where the bank prints **no period at
   all**, only its balances (an old one and a dated new one), the converter
   checks that the old balance plus the lines equals the new one and fails
   otherwise, writes the earliest line date as `DTSTART` and the new
   balance's date as `DTEND` and `DTASOF` (that date for all three in a
   statement without lines), and never infers an earlier start; the source
   is configured **periodless** (§4.5) and its statements are chained one
   after another (§5). A statement **without lines** is valid
   and is written when it has a closing balance and an end date: it carries
   the account, its balance and the period, and continues the chain.
4. **Amounts.** Exact: the driver runs the converter with ofxstatement's
   `exact_amounts` setting, so a sub-cent value is written as it is instead
   of rounded, and Autobook rejects it (§5). Converters refuse sub-cent
   values they read themselves.
5. **Identity.** Never a placeholder (`UNKNOWN`, an empty `ACCTID`, a bank's
   name as `BANKID`); a converter that cannot read the identity fails.
   - A bank account: `STMTRS` with `BANKACCTFROM` — `BANKID` (the BIC where
     the bank has one), `ACCTID`, `BRANCHID` where it has one, and
     `ACCTTYPE`. **One identity per account**: a sub-account (a pocket, a
     savings or deposit account under the same customer) has its own
     `ACCTID`.
   - A loan account: `STMTRS` with `ACCTTYPE` `CREDITLINE` and the loan
     number as `ACCTID`; the debt is a negative balance.
   - A credit card: `CCSTMTRS` with `CCACCTFROM`, and the issuer in the
     sign-on's `<FI>` (`ORG`, `FID`), stable across changes of the issuer's
     legal entity, so one card account stays one source (§4.5).
6. **Byte-identical re-conversion.** The driver sets `SOURCE_DATE_EPOCH` for
   every conversion, so `DTSERVER` is that time rather than the time of the
   run, and converting the same input twice gives the same file and the same
   checksum. Every converter is deterministic otherwise (line IDs, order,
   memo).
7. **Memo format.** Every converter plugin declares `MEMO_FORMAT_VERSION`
   (an integer), documents its `NAME`/`MEMO` format under that number, and
   pins it with a golden test, so a change to the format is always a new
   version. The driver passes it in the producer string (§4.1); `propose`
   records it with the statement. Because the overlap rule compares memos
   (§5), a statement whose overlap with an admitted one would fail only
   because the memo-format version differs is rejected with that reason
   ("memo format changed from N to M", unless an original-checksum match
   is recorded instead, §5), not as an unresolved overlap; how
   such a statement is then admitted is settled for v1 (milestone 3a, D3 of
   #160): it stays rejected, *Open questions*. Without a
   producer string, or with one that does not end in the version (§4.1), the
   version is unknown, and such a statement fails as an
   ordinary unresolved overlap.
8. **Line IDs.** Every current converter synthesises its `FITID` (a hash of
   the line), so every current source is configured with synthesised IDs
   (§4.5) and goes through the count-aware overlap rule.
9. **Dates.** `DTPOSTED` and `DTUSER` are dates; a time or time zone, where
   present, is ignored. The line's date is `DTPOSTED` (the **booking
   date**) everywhere Autobook uses one: a created entry is dated by it, and
   the bank's balances count by it. Where the bank states a **value date**
   (Valuta), the converter writes it as `DTUSER`; Autobook stages it
   (`value_date`, §11) and writes it on the created entry (§10.2), and uses
   it for nothing else — not for matching, overlap, coverage or a balance.
   A line without `DTUSER` has no value date. Against a closing cutoff only the line's date
   counts: a line dated after the cutoff's date is rejected (§5).
   ofxstatement writes a date as that day at
   `000000`, so the profile reads `000000` in any field as a date without
   a time: a converter never writes a real midnight closing cutoff in
   `DTEND` or `DTASOF`; it writes the day whose lines the balance includes,
   as a date (a balance at midnight that includes no line of the new day is
   the previous day's), and a `DTSTART` of `000000` is simply the start of
   that day, and `235959` on `DTEND` or `DTASOF` is the end of the day.
   Any other time on `DTSTART`, `DTEND` or `DTASOF` (a cutoff during the
   day) is outside the v1 profile and rejects the statement (§5); no
   current converter writes one, and admitting such statements is settled
   for v1 (milestone 3a, D3 of #160): an intraday cutoff stays rejected,
   *Open questions*.

### 5. Statement input and admission

**What admission compares against.** Staging keeps only open statements
(§11). Wherever this section speaks of an **admitted statement** of a source,
it means an open one or the account's **bookmark** (§11.3), which counts as an
admitted statement that covers and carries every day up to its date in its
currency and states that day's end-of-day closing balance, with no lines.
Before any check below, a statement of an account with a bookmark is placed
against it: one that covers no day after the bookmark is **already
reconciled** — reported, its end-of-day balances compared with the ledger, and
nothing staged — and one that straddles it is judged on its days after the
bookmark only (§11.3). Its lines dated on or before the bookmark are neither
staged nor compared, so the overlap and dedup rules below see none of them.

A statement is **admitted whole or not at all**. It is rejected, with the
reason recorded and no line staged, if:

- the file does not parse as OFX;
- the driver passed an original checksum (§4.1) that is already recorded
  for an **admitted** statement (one admitted in an earlier call, or
  already admitted in this call when this file is judged, including on a
  retry after the others) of the same source and `CURDEF` with a different OFX checksum
  ("already admitted from the same original statement"). One original can
  hold several statements (several accounts, a settlement and an
  investment statement, or one account's sections in several currencies),
  so a match across sources or currencies means nothing and is not made;
  a re-conversion that changes a statement's `CURDEF` is therefore not
  recognised by this guard, only by the checks below. A re-conversion
  never doubles or replaces an admitted statement, whatever the overlap
  rule would say (replacing an admitted statement with a corrected
  conversion is settled for v1, milestone 3a, D3 of #160: an admitted
  statement is never replaced, *Open questions*). The rejection itself raises
  no source hold (for an investment statement, from S2, it still counts
  as a lot-history gap, §18.2, like any rejected investment statement;
  whether a correction record it carries is also queued with its target
  is settled with S2);
  like any rejected file, the file is still scanned for correction
  markers and conflicting balances, which can (below). Where another
  reason also applies, this one is recorded (it is checked first, after
  only the merging of copies, whose "one file, two producers" or "one
  file, two originals" comes before it; the guard applies only to a file
  that holds one statement attributed to one source, so a file that does
  not parse, holds several statements or is not attributable is rejected
  for that reason instead) and the hold the scan raises is
  recorded with it. An OFX checksum
  already admitted is skipped before this check, as always, whatever
  original checksum comes with it. A file without an original checksum is
  admitted or rejected exactly as before, and a repeat is caught only
  where the overlap rule or the balance checks catch it (on days both
  files cover), not by its identity. Of two different conversions of one
  original in one call, whichever is admitted first (in the call's fixed
  order, retries included) is kept and the other is then rejected against
  it; where neither is admitted, both are rejected for their own reasons.
  One rejected so stays rejected, with this reason, even where a
  periodless source's first call then discards the statement it was
  rejected against (it is handed over again later, and judged then);
- a cash statement holds a correction or reversal record (below);
- the statement states balances in more than one currency (§11 keeps one
  balance currency per statement; the S2 proposal may widen this);
- a line lacks a date, an amount or a currency (from S2, a valid unit-only
  investment record needs no cash amount or currency, §18.2), or an amount
  (a line's or a stated balance's) is not a whole number of cents;
- the qualified account identity is not in the configuration, or matches more
  than one configured source;
- the statement's currency, or **any line's** effective currency (a line may
  carry its own), or the currency of a stated balance, is not one the ledger
  account's `open` directive declares (for an investment statement, from S2,
  §18.2's check against the source's clearing accounts replaces this
  `open`-directive check and the configured-currency check; the balance
  reconciliation below still applies to an investment statement as §18.2
  scopes it — one stated cash balance per currency),
  or not one the configuration lists as that source's statement currencies
  (§4.5), so an admitted statement never contradicts the list the FX-leg gate
  relies on (§7);
- its `DTSTART` is after its `DTEND` ("period ends before it starts"), or
  a bank, card or settlement statement's closing balance is dated before
  its period starts, or one of its lines is dated after that date or after
  its period end (such a statement lists the lines booked up to the earlier
  of the two) or, in v1, before its period starts (§4.6 rule 3);
- an overlap does not match **both ways**. A statement **covers** the whole
  days of its printed period up to its closing balance's as-of date where
  that is earlier (it lists the lines booked up to that cutoff, in each
  currency it carries; overlap is judged per currency, below); without a closing balance, its whole period;
  a statement of a periodless source covers instead the days since its
  predecessor's closing balance (*A periodless source*, below). Coverage
  is in whole days: a statement without a usable `DTSTART` or `DTEND` is
  rejected ("period missing"), and one whose `DTSTART`, `DTEND` or
  `DTASOF` carries a time other than `000000` (or `235959` on a cutoff) is rejected
  ("intraday cutoff not supported", §4.6 rule 9). Where this statement and an admitted statement of the same
  source both cover a day, the lines of that day in a currency both carry
  (as `CURDEF` or as the currency of a balance with a usable date, *Overlap
  is judged per currency*) must match count-aware in both
  directions (on the bank's line ID where the source's IDs are
  bank-supplied, else on the overlap rule's tuple),
  whether or not either states a balance, so an incomplete re-export is
  rejected even when its closing balance agrees ("overlap with an admitted
  statement is incomplete");
- the lines do not reconcile with the closing balance (the **balance
  check**). The opening balance is derived by **chaining**: it is the latest
  end-of-day closing balance (`LEDGERBAL`) of the same source and balance
  currency, from an admitted statement that covers its as-of day, dated
  before this statement's period starts, so every line of this statement
  is inside the interval (one dated after its statement's period never
  anchors). The **interval** is the days
  after that date up to this statement's as-of date. Every day of it must
  be covered wholly by this statement or an admitted statement of the
  source that **carries** that currency (its `CURDEF`, or a balance with a
  usable date in it, *Overlap is judged per currency*). The lines in the
  balance currency over the interval must sum exactly to closing minus
  opening: on the days this statement covers, its own lines; on the other
  days, the admitted statements' lines, each counted once as the overlap
  rule matched it, so a line this statement omits is never supplied by
  another export of the same days. The check runs after dedup and the
  overlap rule.
  - **A missing statement:** in each currency this statement carries, a
    day that is not covered before the first day it covers that no
    admitted statement already covers, after the latest earlier day
    admitted statements of the source cover in that currency, rejects it
    ("previous statement not admitted"), whether or not it states a
    balance or a balance can anchor its check, so a gap is caught even
    when nothing moved in it. An uncovered day of the interval before that
    latest covered day (a gap further back in the chain) makes this
    statement's check not possible instead, as for a recheck, and the
    statement is admitted with it so recorded. A
    statement admitted before its predecessor (it had none then) stays
    admitted when the predecessor reveals a gap: its recheck is recorded as
    not possible and step 7 defers its assertion until the gap is covered.
    Either order stages each line once and loses none; only when the
    later statement's lines are staged differs. A rejected file is checked again from the start,
    so it is admitted on a later run once the missing statement is. A day
    after its period end (up to a later as-of date) that is not covered
    makes its check not possible, and its closing-balance assertion
    (§10.3 step 7) is deferred until the day is covered. A skipped
    statement whose lines are missing fails the sum ("lines do not
    reconcile with the previous statement's closing balance").
  - **Out of order:** the check also runs for the other statements. Every
    admitted statement of the source and currency, earlier or later, whose
    check this statement changes (one that was not possible and becomes
    possible, by this statement's closing balance or by days it covers, and
    one whose opening balance or interval now includes this statement's
    closing balance or lines) is checked again in date order (a recheck
    that lacks coverage is recorded as not possible, as for any statement,
    and is not a failure: the statement stays admitted, like a source's
    first statement, and is checked once the missing days are covered).
    When all pass, their checks are recorded as run. When one fails, either
    statement may be the wrong one: this statement is rejected ("does not
    reconcile with an admitted statement", naming it) and the source is
    **held** (a `balance_conflict` hold, §11) as for a cash-statement correction (below), so nothing more is
    booked into it until the user resolves which file is wrong; how that
    hold is cleared is settled for v1 (milestone 3a, D3 of #160): no
    hold is cleared, like the correction holds, *Open questions*. A `balance_conflict` hold has every effect a correction hold
    has, wherever holds are read (the review, apply's holds in force, §8.2,
    step 7), also on rows approved before it was raised.
  - **Conflicting balances:** where an admitted statement of the source and
    currency states an end-of-day closing balance for the same date as this
    statement's end-of-day closing balance (one with a valid amount in
    whole cents, a usable date, and a currency the admitted statement's
    balance is in, so a source found only in staging is checked too), the two must be
    equal, or the statement is rejected ("conflicting closing
    balance"), whether or not an older balance exists, and the source is
    held as for a failed recheck, since either file may be the wrong one.
    Like the correction markers, this is checked for every statement that
    parses, even one rejected for another reason first (an unresolved
    overlap, say); the same scan also compares such a statement's valid
    end-of-day closing balance (as above), by the pair rule below, with
    the nearest admitted end-of-day closing balance on either side where
    admitted statements alone cover every day between them in that
    currency (not for a periodless source, whose chained days are
    inferred: there only the same-date comparison applies): the nearest
    earlier one if those days are covered, else the nearest later one if
    they are, and if the two disagree the hold names that one statement.
    Where an admitted balance is dated on the statement's own day, the
    same-date comparison above alone judges it, and neither side is
    compared. That suffices, since the admitted balances covered between
    agree among themselves: a balance that agrees with the nearest one (or
    with the one of its own day) agrees with every admitted one covered
    from there, and one that contradicts a further one contradicts the
    nearest too. For a statement the call rejects, the holds of both
    comparisons, and those of the pair rule below, are those of comparing
    it with the statements the call finally admits, once the retry and the
    all-or-none first call (below) have fixed them, so they do not depend
    on where the statement sorts in the call; it keeps the reason it was
    rejected for. The scan resolves the
    file's identity against the identities staged with admitted statements
    as well as against the configuration, so a source the configuration no
    longer maps is still held. More generally, **any two end-of-day
    closing balances** of the source and currency, this statement's or
    admitted ones, must agree wherever every day strictly after the earlier
    one's date through the later one's date is covered in that currency
    (by statements carrying it) once this statement
    is admitted, including a pair of two admitted balances whose days this
    statement's coverage completes: the later minus the earlier equals the sum of the lines on
    those days, counted as the balance check counts them, from statements
    that carry the pair's currency (a statement that only observes it
    contributes no lines). The pair the
    balance check itself compares (this statement's opening and closing
    balance) is that check, whose failure is the ordinary rejection
    without a hold. The pairs use the coverage of the admitted statements
    and, tentatively, this statement's. The statement's own check runs
    first: if it fails, the statement is rejected without a hold and no
    pair and no recheck of another statement is evaluated (the scan above,
    same-date and over admitted coverage alone, still runs and holds). Otherwise every pair is evaluated, and if any fails, this statement is rejected and none of its coverage is
    kept. This runs with the balance check, for a statement no earlier
    rule rejected, and a failing pair holds the source in the same way. For
    a statement the call rejects, the pairs held are those that judging it
    again against the statements the call finally admits finds failing:
    none where a rule before the pair rule would then reject it, or where
    no pair would then fail. The rejection names their statements, and
    none where there are none. A pair with an uncovered day between them is compared once
    a later admission covers it, so two exports are never both admitted
    with balances their lines contradict. The rechecks and the pairs run in
    every currency this statement carries or whose days it covers, not
    only in its own balance currency.
  - **A periodless source** (§4.5) prints no period that would cover its
    days without bookings, so its statements are chained one after
    another instead of by coverage, and the rules above that compare
    periods (missing statement, out of order) do not apply to it;
    *Conflicting balances* does. A periodless source has one statement
    currency (§4.5); every statement must state an end-of-day closing
    balance, with every line in that currency, and have the date shape of
    §4.6 rule 3 (`DTEND` equal to `DTASOF`, `DTSTART` the earliest line
    date or, without lines, that same date), else it is rejected. Within
    one call its files are admitted one at a time in the fixed order of all
    files (below), which for a valid periodless file is its closing date, so once one with a given closing date is
    admitted, a second with that date is rejected as out of order, and
    where its balance differs it is reported as a conflicting closing
    balance (unless an earlier reason, such as an original-checksum match,
    §5 above, is recorded instead) and holds the source (*Conflicting balances* applies). A source with no admitted statement starts its
    chain only from a call in which all its files are admitted: if any of
    them is rejected, for any reason, all are ("previous statement not
    admitted", for those not already rejected for a reason of their own,
    which they keep), and a call holding a file that is rejected without being
    attributed to exactly one source (it does not parse, its identity is
    not configured, it holds statements of several, or it holds several
    and would not parse if it held one, whichever of them is misshapen)
    starts no periodless chain; a hold raised only against a
    statement this discards is discarded with it, as on a gate refusal
    (§9.3). Its
    **predecessor** is the source's admitted statement in that currency
    with the latest closing date; a source's periodless setting and
    currency cannot change once it has an admitted statement (a changed
    configuration is refused, §9.3; changing it is settled for v1 with
    milestone 3a, D3 of #160: a periodless chain is never restarted,
    *Open questions*); a statement whose closing date is not after that one's is
    rejected ("periodless statement out of order"), and one whose closing
    date is after it but with a line dated on or before it is rejected
    ("line before the previous statement's closing date"). The check runs from the predecessor's
    closing balance over this statement's own lines and must pass, else
    the statement is rejected ("previous statement not admitted, or lines
    do not reconcile") without a hold, since a missing statement is the
    likely cause; a rejected file is checked again from the start, so the
    chain resumes once the missing statement is admitted. An admitted
    statement covers every day after its predecessor's closing date up to
    its own (recorded as `coverage_start`, §11), so step 7 sees no gap.
    A failed check against the predecessor is this rejection, never a hold;
    the pair rule above adds nothing for a periodless source, whose links
    are each checked, and does not apply to it. A statement is admitted
    only onto the chain's latest statement: a later one that reconciles to
    it skips missing or rejected statements only where their lines
    together net to zero, the risk below. The source's first
    statement covers its own period and its check is not possible (*No
    predecessor*); a statement arriving later that would
    come before it is rejected as out of order, and starting a chain from
    an earlier statement is settled for v1 (milestone 3a, D3 of #160): it
    is rejected, there is no seeding, *Open questions*. A
    run of missing or rejected statements whose lines together sum to zero
    is skipped without notice (*Risks*).
  - **No predecessor:** where no admitted end-of-day closing balance can
    anchor the statement (a source's first statement in a currency, one
    that ends before the earliest admitted one starts, one whose earlier
    admitted statements state no dated balance), where its own closing
    balance has no date, or across a gap the user declares, the check is
    recorded as not possible rather than failed. Whether the ledger's
    balance on the start date may seed a source's first statement, and how
    a gap is declared, are settled for v1 (milestone 3a, D3 of #160): the
    ledger seeds nothing at admission, a first statement records
    `not_possible`/`no_predecessor`, and no gap can be declared, *Open
    questions*. The **ledger** checks an account's first statement instead,
    at admission (*Opening against the ledger*, below), and step 7 (§10.3)
    checks it again before it completes (§11.3);
  - **Recording the check.** Every admitted statement records how its
    balance check ended, in `statements` (§11); a rejected statement
    records none. `passed` names the **anchor**: the admitted statement
    whose closing balance was the opening (for a periodless source, the
    predecessor). `not_possible` gives exactly one reason, the first
    that applies in this order: `no_closing_balance` (the statement
    states none), `undated_balance` (its closing balance has no usable
    date), `no_predecessor` (no admitted end-of-day closing balance can
    anchor it, *No predecessor*), `uncovered_day` (a day of the interval,
    or after the period end up to the as-of date, is not covered). A
    recheck (*Out of order*, *A missing statement*) overwrites the record
    in the same transaction that admits the statement causing it, so the
    record always describes the check as it would run now. Milestone 3a
    adds the reasons for a declared gap and for a ledger-seeded first
    statement when it settles them; until then no other value is
    written. One record per statement suffices because a v1 statement
    states balances in one currency (above); S2, if it allows an
    investment statement one cash balance per currency (§18.2), records
    one outcome per currency;
- it overlaps an admitted statement in a way the overlap rule cannot
  resolve (proposal 0002 §3.4); two statements overlap on the days both
  **cover** (above), not on their printed periods, per currency as
  *Overlap is judged per currency* (below) defines it: both ways in a
  currency both carry, and for a currency only one carries, its lines must
  include every line the other only observes;
- for an account whose IDs the configuration declares **bank-supplied**: a
  line repeats a known bank ID with a different date, amount or currency, or
  a bank ID occurs twice in the statement (see *Dedup*). Synthesised IDs can
  collide legitimately (two identical payments) and go to the count-aware
  overlap rule instead.

**One statement per file.** A file holding more than one statement (a
`STMTRS` and an `INVSTMTRS` together, or two accounts) is rejected whole,
so a checksum's admission always covers exactly one statement. Every
rejection, this one included, still scans **every** readable statement of
the file — and every intact transaction record of a statement that is
itself incomplete or truncated — for cash correction markers and for
end-of-day closing balances that conflict with an admitted one (above),
and records their holds (§5, below) before stopping; no line is staged.
The files of one call are admitted **one at a time**, in a fixed order: by
the last day each covers (for any file that parses, valid or not, the
earlier of the dates of `DTEND` and of a stated balance's `DTASOF`, else
`DTEND`'s date; for sorting, a date is read without its time, even a time
admission rejects), then by
usable closing date (a file without one after
those with one), then by checksum, files already admitted skipped; a file
whose order cannot be read (it does not parse, or holds several
statements, or has no usable `DTEND`) comes after all others, by
checksum, and its scan for holds runs there. Copies of one file (one
checksum) in a call are one file; if they come with different producer
strings, or different original checksums (one with and one without counts
as different), and the checksum is not yet admitted, all are rejected
("one file, two producers", or "one file, two originals" where only the
original checksums differ; the rejection
records neither conflicting value in its row, and the recorded reason is
only that phrase; the per-file report on standard error names the
argument positions that disagree, never paths or values); an admitted
checksum is skipped as always, whatever producer string or original
checksum comes with it, and its admission stands. Each file of a call is read once, into memory, after the writer lock and
the pre-image check and before any admission step, and every step of the
call uses that copy. Each is
checked against staging as the files before it left it, as if each were
handed over in its own call in that order, and a statement admitted
earlier in the call counts as admitted like any other. Three exceptions,
all deliberate: copies of one unadmitted file with different producer strings or
original checksums are all rejected (below); a file rejected only as a missing statement is tried
again after the others, until a pass admits none, so a valid file is never
rejected for coverage a later file of the same call supplies; and a
periodless source's first call admits all its files or none (*A
periodless source*). Where files disagree, the order decides which
one is admitted first, and the later one is then rejected (with a hold
where the rules above raise one), as if they had been handed over in two
calls.
Every decision is recorded in `statements` with the file's checksum. Handing
over a file that was already **admitted** and is still open changes nothing;
one whose days the bookmark has passed is already reconciled (above). A file that was
**rejected** is checked again from the start, so a statement rejected for a
reason outside the file (an account ID missing from the configuration, an
account not yet opened in the ledger) is admitted once that is fixed.

**Dedup.** A line is identified within its source account by the bank's ID
when the configuration says the IDs are bank-supplied; there, a line
without a `FITID` rejects the statement ("bank ID missing"), so no line
falls back to another key. A bank ID that occurs
twice **within one statement** rejects the statement whole ("duplicate bank ID
in the statement"): the two lines would collide on one staging key. A later statement that
repeats a bank ID reuses its proposal only if the date, amount and currency
agree (an investment record must agree on every booking fact, its
correction marker included, §18.2); a different memo is recorded but is not
a conflict. If any differs, the bank changed a fact, and the whole statement
is rejected ("conflicting line for a known bank ID") for the user to
resolve; a correction is never silently dropped. A line's **currency** is
the statement's `CURDEF` unless the line's own `CURRENCY` aggregate
overrides it; `ORIGCURRENCY` describes the original charge and never
changes it. Otherwise the ID is synthesised by the converter (a hash of
date, memo and amount, so two identical card payments on one day collide)
and is not trusted as an identity: the line takes the key `(statement
checksum, ordinal)` and the overlap rule decides whether a later statement
repeats it. The overlap rule compares lines count-aware on `(post_date,
amount, currency, name, raw_memo)`: proposal 0002 §3.4's tuple plus the
**currency**, since an account may hold several and the same number in
another currency is a different line, and the OFX `NAME`, since a
converter may carry the counterparty there and leave the memo empty.

**Overlap is judged per currency.** For the lines of a currency both
**carry** — a statement's `CURDEF` and every currency it states a
balance with a usable date in (an undated balance carries nothing, as it
anchors nothing, §4.6 rule 2) — two statements are compared as above, so separate EUR and GBP
statements for one month are both admitted. A currency merely **observed**
on a line is not carried, and fails closed: in either arrival order, a
statement that carries it over the same days must contain each observed
line on the days it covers (§5; by bank ID where the IDs are
bank-supplied, count-aware by the tuple otherwise). Where two
overlapping statements only observe a currency, neither can show whether
two lines in it are one, so each line in it, in either statement, must be
a staged line that an admitted statement carrying the currency holds (one
each, counting repeats), or be keyed by a bank ID on both sides; any other
observed line rejects the incoming statement, in either arrival order. A
line staged under a synthesised key before the source's IDs turned to
bank-supplied is not found by its bank ID, so it needs such a carrier
too. Investment records are
compared across every overlapping statement of the account, whatever their
cash currency, on every booking fact (§18.2).

**Opening against the ledger.** An account without a bookmark (§11.3) has
no admitted statement to chain from, so its first statement is checked
against the ledger, which leads. The statement's **derived opening
balance** — its closing balance minus its lines in the balance currency —
must equal the ledger's balance in the account and currency at the end of
the day before `coverage_start`, or the statement is rejected whole
("opening balance does not match the ledger") with nothing staged. The reason
is that fixed sentence; the account, the day, both amounts and the difference
stand on standard error, not in the recorded reason. It is checked again when
handed over again, once the user has corrected the ledger. One adjustment is made,
for an entry the user dated before the period that the bank booked inside
it or later: a line dated from `coverage_start` on, of the statement or staged
from another, whose only `match_existing` candidate (§8.2) is dated before
`coverage_start` has that candidate's amount taken out of the ledger's balance
for the comparison. A line with several such candidates adjusts nothing, and
neither does one whose saved decision asks for another booking than the
candidate: a line approved to be booked as an entry of its own, or a pending
one on which the user typed an account that the candidate does not move (§7,
*A user's edit survives*). A first statement without a closing balance, or
with one dated after a day that is not covered yet, cannot be checked so; the
check runs, with the same rule over both statements' lines, when an admitted
statement's closing balance first chains back over it, and that statement is
rejected if it fails. This supersedes D3 of #160's "the ledger seeds
nothing" for the comparison: the ledger is not an anchor of the chain, but a
statement that disagrees with it is never admitted.

**Cash-statement corrections are rejected.** A bank, card or settlement
statement holding a line the OFX marks as correcting or reversing another
(`CORRECTFITID` or `CORRECTACTION`, either alone, or `REVERSALFITID`;
checked before deduplication, and in every intact record of a file
rejected for another reason) is **rejected whole** and checked again when
handed over again: how a `DELETE` or `REPLACE` changes the staged lines
and the balances is undesigned, so it is refused, not guessed, and the
user books the correction by hand. The rejection also **holds the
source** in staging: its lines, and creates from other sources into its
account, are held out of booking and its closing-balance assertions are
deferred, with **no clearing path in v1 and S1**. A correction whose
source cannot be fully identified holds every source it could belong to.
How such holds are recorded, attributed and cleared is an open question
(below). For S2, such a rejected settlement statement is a lot-history gap
for the investment account its clearing account serves (§18.2);
investment statements follow §18.2 instead.

**Membership.** A line repeated by a later statement keeps its one proposal,
but belongs to both statements. `statement_lines` records every admitted
statement's lines, the reused ones included, so the closing-balance assertion
(§10.3 step 7) can find each statement's lines not yet applied from staging
alone.

### 6. Classification

The cascade is **rules → kNN → LLM**, in that order, for determinism and
auditability rather than cost. One precedence table governs everywhere; it is
stated in full in proposal 0002 §5.1:

1. creditor-ID rule (SEPA Gläubiger-ID);
2. document-keyed rule — only with a confirmed correspondent association,
   `auto: true`, and passed shadow mode;
3. ambiguity flag (`AMAZON`, `PAYPAL` …) — forces `?`;
4. memo-pattern rule;
5. kNN, both gates;
6. LLM, the tail.

Two structural checks sit outside the table, like the currency and open-date
checks: **trade recognition** (§18.1) — a line a trade rule matches is
decided by that rule; a creditor-ID rule, another memo-pattern rule or an
ambiguity flag that would decide it otherwise queues it; kNN and the LLM
never override it; and document-keyed rules do not apply to it — and the **FX-leg gate**
(§7), whose `out_of_scope` decides over the ordinary "currency not allowed"
queue when both apply.

A rule's `priority` orders rules within a tier only.

#### 6.1 Rules

A versioned TOML file, owned by the user and private to them
(`$XDG_CONFIG_HOME/autobook/rules.toml`). Rules are data: id, match, target,
priority, `created-by` (`user`, `mined`, `llm`), `auto`, and the held-out
score at acceptance. They are built first and mostly **mined from the user's
own history**; a human accepts each one against a measurement on a held-out
period (proposal 0004). The full schema is in architecture chapter 5,
*Classifier*.

- **Creditor ID**: exact, stable across memo reformatting, unique per company.
  Covers most recurring debits — insurance, utilities, telephone,
  subscriptions, rent by direct debit — with certainty. Creditor IDs are
  registered business identifiers and may be shared.
- **Memo pattern**: a pattern in the rule-pattern language below, matched
  against the normalised memo.
- Counterparty IBANs may belong to individuals: local only, never shared.
- **Ambiguity flags** force `?` for merchants whose lines cannot be told apart
  from the memo. Only a tier above the flag may decide such a line.

**Rule-pattern language.** One language for every memo pattern, whoever wrote
it (mined, hand-written or drafted by the LLM; only `created-by` differs), and
for the ambiguity flags. `autobook.pipeline.rule_pattern` implements it: the
miner, the rules file's parser and the rule engine compile every pattern
through it.

- **Dialect.** Python `re` syntax on `str`, with Unicode semantics and no
  flags, restricted to the safe subset below.
- **Subject.** A pattern matches the normalised token (§6.4): upper-cased with
  `str.upper()`, the profile's noise removed, whitespace runs as one space.
  Matching is case-sensitive, so patterns are written in upper case; there are
  no inline flags, so `(?i)` cannot change that. Memos come in any script and
  language: the language restricts a pattern's structure, never which
  characters a literal or a class may hold.
- **Meaning.** That of `re.search`: the pattern's own anchors decide where it
  may match. Every accepted pattern starts with `^` and no flag is allowed (so
  no `MULTILINE`), so `search` and `match` agree; the implementation calls
  `Pattern.match`.
- **Literal form and token boundary.** The literal form of a token `T` is `^` +
  `re.escape(T)` + `(?!\w)`: it matches a token that starts with `T` where no
  word character follows. It replaces 0004 §2's `^TOKEN\b`, because `\b` after
  a non-word character needs a word character next: `^MUSTER\ GMBH\.\b` never
  matches the token `MUSTER GMBH.`. The miner proposes exactly this form. A
  hand-written pattern may use `\b`, but after a non-word character `\b` does
  not mean "end of the token"; write `(?!\w)`.
- **Ambiguity flags.** A flag is a word of `A-Z` and `0-9`. A token carries the
  flag `W` when the literal form of `W` matches it. The flags are combined into
  one anchored `^(?:W1|…|Wn)(?!\w)`, which has no quantifier, so a match costs
  at most the flags' total length and a long flag list keeps loading. No flag
  at all matches no token, in constant time.
- **Safe subset.** Checked when a pattern is compiled, never by a timeout, so a
  rule's result never depends on the machine's load. The check is a whitelist.
  It accepts literal characters and escaped literals (`\.`, `\*`, …); the
  classes `\w \W \d \D \s \S`; bracket classes `[…]` and `[^…]` without an
  unescaped `[` inside and without the set operators `--`, `&&`, `~~` and
  `||`; `.`; `\b`; a leading `^` (required) and a trailing `$`; plain groups
  `(…)` and non-capturing groups `(?:…)`; the lookaheads `(?=…)` and `(?!…)`;
  `|` inside a group; and the quantifiers `?`, `*`, `+`, `{n}`, `{m,n}` and
  `{m,}`, greedy or lazy. A count `m` or `n` is written in the digits `0`–`9`
  and read as a decimal number, as `re` reads it, so `{02}` is `{2}`.
  Everything else is refused: `{,n}` and `{,}` (write `{0,n}` and `*`),
  backreferences, lookbehinds, inline and scoped flags, named groups,
  comments, conditionals, and Python 3.11's atomic groups and possessive
  quantifiers, which a portable subset leaves out. Where `re` reads a
  character two ways, the pattern must escape it: a `{` that starts no
  quantifier is written `\{`, and a `]` first in a class `\]`. A pattern is
  refused when:
  - it does not compile, or uses anything outside the whitelist. Groups nested
    more than 100 deep count as not compiling: CPython's compiler recurses for
    every group, and a fixed limit keeps the refusal independent of the
    caller's stack;
  - it does not start with `^`, or has a `|` outside every group (the branch
    after it would lack the anchor), a `^` after the start or a `$` before the
    end;
  - it holds more than one **variable quantifier** (`?`, `*`, `+`, `{m,n}`
    with `m < n`, `{m,}`; a fixed `{n}` or `{n,n}` does not count, and counts
    compare as numbers, so `{2,02}` is fixed);
  - a quantifier applies to `\b`, `^`, `$` or a lookahead, or stands inside a
    lookahead;
  - a quantified group holds a quantifier or an alternation (`(A+)+`,
    `(A|AA)+`);
  - its step bound is over the limits (below);
  - it is longer than 4,096 characters, unless it is an exact literal form;
  - it matches the empty string (`^`, `^.*`, `^(?!\w)`): it would decide a row
    with no token text behind it. A pattern that matches every non-empty token
    (`^.`) is accepted on purpose: how broad a rule is shows in its held-out
    numbers and the conflict report (0004 *Risks*, "A pattern too broad"), not
    in the language.
- **Step bound.** An upper bound `a + b·n` on the backtracking steps of one
  match on a token of `n` characters, read from the pattern's structure:
  - a literal, an escaped literal, `.`, a `\w`-style class and `\b` cost 1
    step. A bracket class costs 1 plus its number of members: a member is a
    character, a range `X-Y` or an escape such as `\w` or `\.`, and the
    negating `^` is not one. `re` checks a class it cannot fold into a bitmap
    one member at a time, so a large class under a repeat is slow. The leading
    `^` and the trailing `$` cost 1 step each;
  - a fixed `{n}` on an item of `s` steps costs `1 + n·s`. The one variable
    quantifier, with least count `m`, on an item of `s` steps costs
    `1 + (m+1)·s` steps plus `s` per character, in `1 + n` ways;
  - a group costs the sum over its branches of 1 plus the branch's steps, and
    its ways are the sum of theirs. A lookahead has one way;
  - in a row of items, `steps(x, rest) = steps(x) + ways(x)·steps(rest)`, and
    the ways multiply. With one variable quantifier, two terms that grow with
    `n` never multiply.

  A pattern is refused when `a` is over **65,536** or `b` is over **1,024 per
  character**. So `^.*A{k}Z` has `b = k + 3` and loads up to `k = 1,021`;
  `^.*A{k}Z$` has `b = k + 4`, since `$` counts; `^.*(){k}!` has
  `b = k + 3` and `^.*(A){k}Z` has `b = 2k + 3`; and `.*` before a class of
  `k` members has `b = k + 3`, since the class counts its members. At 1,024
  the slowest accepted shape costs about 4 µs per token character on CPython
  3.14, and `^.*(?:M1|…|M100)` with about a hundred eight-character
  alternatives still fits. The limits are deliberately tight; raising one is
  additive (no accepted pattern becomes refused) and needs a worst-case
  argument. The fixed adversarial lists in `tests/test_rule_pattern.py` pin
  them: the shapes refused at compile, among them `^(A|AA)+$`, `^(A+)+B`,
  `^\w*\w*Z` and the smallest of each worked shape over the bound, and the
  worst accepted shapes, among them the largest of each worked shape that
  loads, which the test times on failing tokens of 4,000 and 16,000
  characters.
- **Exact literal forms.** A pattern that equals the literal form of some token
  is accepted whatever its length, and the step bound does not apply to it: it
  has no quantifier and no alternation, so it cannot backtrack, and a match
  costs at most the shorter of the pattern and the token. Whether a pattern is
  one is decided exactly: strip the anchors, undo the escaping, escape again
  and compare. The literal form of the empty token is refused, as it matches
  the empty string. So a key mined from any token can be written to the rules
  file and loaded back unchanged. Should a later Python escape differently, an
  old literal form is simply checked as a hand-written pattern.
- **Refusal.** A refused pattern raises one error, `<rule id>: <reason>`. It
  never holds the pattern, which may hold a private name (0004 §4,
  *Privacy*), or a memo, and chains no other error. The rules file's parser
  reports it at the rule's position, id and field.

**Split templates.** A rule may target a split specification for fixed-ratio
cases:

```toml
[[rule]]
id = "versicherung-bundle"
match = { creditor_id = "DE98ZZZ09999999999" }
splits = [
  { account = "Ausgaben:Versicherung:Haftpflicht", type = "fixed", cents = 1250 },
  { account = "Ausgaben:Versicherung:Hausrat", type = "remainder" },
]
```

Amounts are **integer cents**; a float or a string is refused when the file is
loaded. A computed split must sum exactly to the line's amount; a mismatch
fails the row. **Splits are rules-tier only**: kNN and the LLM return a single
account. A split the user types in the review file (§12) is a decision, not a
proposal, and is no exception: no model proposes it, and it never enters the
corpus.

#### 6.2 kNN

An index built from the user's own ledger at run time: in-process, CPU only,
no network, no model download.

- **Corpus:** the `corpus` contract — two-posting transactions with one
  posting in a source account. Every row is `observed` (from the ledger) or
  `corrected` (from review decisions of rows still in staging, §11);
  synthetic rows cannot enter. Once a statement completes, its booked
  entries are ordinary `observed` rows: the ledger leads, so an account the
  user corrected in the ledger is what the index learns. Shadow mode's
  precision survives completion as aggregate counts (`measurements`, §11).
- **Representation:** character n-gram TF-IDF (`char_wb`, 3–5) over the
  normalised memo. Bank memos are merchant tokens with noise, truncation and
  German compounds; character n-grams absorb that.
- **Partitioning:** a separate index per `(source account, sign)`. Amount
  stays out of the distance; it is a tie-breaker only.
- **Two gates**, both required: nearest-neighbour **distance** under a cutoff,
  and **vote margin** between the winner and the runner-up. A unanimous vote
  among distant neighbours is a sparse region, not confidence. Failing either
  falls through; it never lowers a threshold.
- **Recency weighting:** exponential decay, half-life about 18 months.
- Rebuilt on every run. No vector database.

A token-Bayes classifier over the same corpus runs in the backtest as a
negative control. If kNN does not clearly beat it on the lines the rules leave
over, that is a result.

**Cold start.** History comes from the ledger (§14). A new ledger starts with
rules and packs only.

#### 6.3 LLM (the tail, optional)

Running with no language model at all is a first-class configuration.

- The label space is constrained: the account list is generated from the live
  ledger at run time, the answer is validated against it, and anything else is
  rejected. Rejected too: accounts not open on the line's date, accounts whose
  `open` directive does not allow the line's currency, and accounts under the
  Equity root.
- The steering document is versioned and never contains the account list.
  Temperature is 0. The model ID is in the version tuple.
- **An LLM proposal is always `?`** until shadow mode has measured precision
  for `method=llm`.
- It also drafts rule candidates, which are scored against history before a
  human sees them.

#### 6.4 Normalisation

Quality depends more on memo preprocessing than on k or the metric. Remove the
SEPA tags and drop the values of the reference, amount, IBAN and BIC tags;
keep the purpose text, the creditor ID and the ultimate debtor and creditor
names; strip embedded dates, card fragments and trailing sequence numbers.
What survives is the merchant token.

It **lives in Autobook**, never in a converter plugin: it is the thing tuned
most, and it must be changeable and re-backtestable in one place. Profiles are
per source account and load from a user directory as well as the package. The
normaliser version is part of the version tuple.

### 7. Correlation

With several accounts feeding in, every transfer between the user's own
accounts appears in two statements. Booking both sides double-books.

- Runs **before** classification. Every transfer line first goes through a
  `match_existing` search in its own source account.
- **Both sides staged before either is booked.** When both statements arrive
  before either side is in the ledger, neither search finds anything. So the
  correlator also pairs unbooked staged lines: two lines in two of the user's
  accounts, with opposite-signed amounts in the same currency, within the
  window, each pointing at the other's account (the amounts may differ by a
  fee). **Both sides are classified first**, so each has its proposed
  postings (a −105 line's +100 transfer and 5 fee split). Then the side whose
  proposed entry represents both movements goes on; the other is queued as
  "pending transfer" and resolves through `match_existing` once the first is
  applied. The configuration order (the **canonical side**, the account listed
  first) decides only when both sides represent both movements; when neither
  does, both are queued ("transfer amounts disagree"). An ambiguous pairing
  (two possible counterparts) queues both.
  Two lines in two currencies are never paired here; the FX-leg gate below
  decides their disposition (FX pairing itself is §18.3).
- **A transfer leg in another currency is caught without its counterpart.**
  The configuration names each source's statement currency or currencies.
  For a ledger account, the gate uses the **union** of its source's list and
  of every currency staging holds for it from admitted statements — their
  declared currencies (`statement_currency`, §11), balance currencies and
  lines' currencies, a statement without lines or balances included — so a configuration that later narrows the list cannot hide a currency an
  admitted statement has shown for the account. An account staging holds
  admitted statements for counts as a source account here even after its
  mapping is removed from the configuration; a staged line of such an
  account is never the canonical side of a transfer, it only queues its
  counterpart ("counterpart not bookable"). A ledger account is the target
  of at most one configured source (a second mapping is a configuration
  error, exit 2), because dedup keys bank IDs by source account (§5); for the
  same reason a ledger account whose staging holds statements of one
  qualified OFX identity — or a correction hold for it (§5), which is keyed
  by the qualified identity and the ledger account both — is never
  remapped to another, nor that identity
  to another ledger account (exit 2), so an account's currency history
  stays with it. A clearing
  account is never also a source, nor the clearing account of two sources
  (exit 2). A clearing account that is
  replaced is kept in the configuration as **retired**: never the
  destination of a new cash-side trade line again, but still trade evidence
  (§18.1), and still the account the units side of its own trades is booked
  against (S2, or the user by hand), so a trade whose cash side it holds
  can always be reconciled there. A retired clearing account stays retired:
  staging records every clearing account ever configured, its settlement
  source and its currency (both fixed once recorded: a currency change
  needs a new clearing account) and its state (active or retired), each run compares the configuration with that
  record, and a configuration that removes a recorded clearing account,
  makes a retired one active again, assigns one to another source or
  declares it in another currency is
  refused (exit 2), so its trade
  evidence is never lost. Dropping an active clearing account without a
  replacement, also by removing its settlement source, is a retirement and
  passes the same checks. Retiring one is refused (exit 2) while anything still depends
  on it: a non-zero balance, a row still `pending`, `approved` or
  `unverified` that names it, and from S2 on a trade on it that is not yet reconciled (§18.2).
  Applied rows that name it are history and do not block. A row that names
  a retired account and becomes pending again (an undo) is proposed afresh;
  the retired account is never its destination, so it is queued for the user.
  It stays a trade line: without an active clearing account for its source
  it cannot be created at all (only matched, also to an entry the user writes
  by hand), and it never falls back to ordinary classification.
  Configured **clearing accounts** (§18.1) are not transfer destinations: the
  gate does not apply to them, and each must have an `open` directive that
  declares exactly one currency, **the currency recorded for it in staging**
  (checked at every run: a missing directive, another currency list, or a
  singleton that is not the recorded currency is exit 2). One that is open but not on a line's
  date queues that line (§18.1). Every posting of a row into another of the user's source
  accounts counts — the destination and every split posting, as proposed and
  as saved, by net movement per account and currency — and is checked at
  proposal and again at apply:
  - a posting in a currency that account's statements do not carry makes the
    row `out_of_scope` (an FX leg), whether or not the other side is staged;
  - a transfer that touches an account whose statements carry **more than
    one** currency, on either side, is `out_of_scope` in v1: the currencies
    alone do not say which one this transfer settled in, two conversions can
    look like two same-currency pairs, and the review file cannot express a
    conversion, so approving it with `a` cannot make it right. The gate
    restricts new bookings and pairing only: such a row still resolves by
    matching an entry that exists (one the user wrote, below, or the entry
    Autobook created for its first side, §8.2), or as the FX proposal
    decides (it must settle these too, §18.3), never by ordinary pairing;
  - a posting into an asset or liability account that is **not** a
    configured source and has no admitted statements in staging (where the row also touches a multi-currency account,
    the rule above decides: `out_of_scope`) — one of the user's accounts whose statements are not
    imported — has no statement currency to check against. Its `open`
    directive decides: exactly one currency, the line's, and it is booked;
    one or more currencies, none of them the line's, and the row is
    `out_of_scope` (an FX leg); no currency (any allowed) or several
    including the line's, and the row is queued and never pre-marked
    ("destination currency unknown"). The review shows the account and the
    currency; the user's `a` on it, account unchanged, books it (the account
    allows the currency, so §12 and apply step 3 accept it), and from then on
    the row is eligible like any other (it may be the canonical side). A
    change in the gate's result for a row re-proposes it with a new revision,
    so only a review that showed this reason can approve it; at `decide`
    and `apply` the gate is run again on the **proposed** postings, and a
    result that differs from the one the review showed leaves the row out,
    reported, until a new review shows it; the **saved** postings (with the
    user's edits) are checked for eligibility as above, and a result the
    review did not show that only the saved postings produce ("destination
    currency unknown" from an edit) queues the row with the edit preserved,
    so only a new review that shows it can approve it. The comparison is per
    leg and names the account and currency, not only the reason: a warning
    the review showed for one account does not cover an edit to another.
  **A user's edit survives.** A row left out or queued, in a file that
  parsed, because of a destination the user typed over keeps that edit (a
  parse that aborts records nothing, so the user corrects that file): the next review is
  proposed with the edited destination, and shows its gate result and, for
  a row the trade screens govern, its candidates, for the user to approve.
  These checks decide **eligibility**: a row they put out of scope or queue is
  never chosen as the canonical side and holds no reservation, at proposal or
  at apply. It still counts as a possible counterpart for a **same-currency**
  line (in v1 only same-currency lines are counterparts; the other side of an
  FX leg is caught by the gate only through its own postings): the other side of the
  transfer is queued ("counterpart not bookable") rather than booked alone,
  since it may not represent both movements. A held-back FX leg that
  identifies another imported account — by its postings, or by a proposed
  destination that currency validation discarded (a classifier's GBP-only
  account for a EUR debit is kept as screening evidence, never as a booking
  destination) — also holds every opposite-signed line
  of that account in its match window, in any currency, out of pre-marking:
  they are queued for the user, never paired and never given a rate. Such
  newly found counterpart evidence gives each held line a new revision, so
  an approval saved before it was staged fails at apply and the next review
  shows the reason.
  The gate runs once the row's postings are known, after classification and
  again on the saved review, under the configuration in force when the file
  is parsed, and once more at apply on the step 1 snapshot (§10.3), the
  ledger the batch is written against — before any decision of the file is
  recorded, so a refusal there (exit 5) changes nothing in staging. An account the user typed over that the gate would put out of
  scope aborts the parse (exit 5), like an account whose currency is not
  allowed — also when `apply` parses a file that an earlier `decide`
  accepted. A change of the source configuration changes the version tuple,
  so a review written before it is refused whole (exit 3, §10.3). Under a
  still-valid tuple, a row none of whose postings was typed over and that the
  gate now excludes (for example, the `open` directive of an unimported
  destination changed) is left out and reported, and the rest of the batch goes on:
  for such a row the gate is decided before §12's currency check, so it does
  not abort the file. A row with any typed-over posting that the gate
  excludes — whichever posting causes it — aborts the parse; this rule takes
  precedence over leaving the row out for a changed gate result (above), so
  a file with such a row records no decision.
  Only a **rule that decides the row** — `auto: true` and not overridden by
  an ambiguity flag (§6) — can put a row out of scope through its postings;
  a rule that only proposes is treated like a model guess below. A user who
  sees that a row queued as a possible FX leg is really one marks it `s` and
  books it by hand; a skipped row returns as `?` on the next run, whose
  `match_existing` search then offers that entry as its match.
  A row a deciding rule put `out_of_scope` is not in the
  review — except when it has a match candidate, shown with `m` available
  to confirm the user's own booking, or **any** evidence that defers an
  assertion (exact candidates, or settlement evidence at any amount,
  §18.1), shown for an evidence-only decision; create always barred; the user books
  it by hand and the next `propose` finds the entry (below). A kNN or LLM proposal that its own validation
  keeps (an account whose `open` allows the line's currency, §6.3) and that
  the gate would exclude is queued instead ("possible FX leg"), never pre-marked, so a wrong guess at
  the destination stays in review for the user to correct; `a` on it with the
  account unchanged aborts the parse (exit 5).
  A leg the user has already booked by hand is offered as a match to that
  entry — and so is **any** candidate with movements in more than one
  currency, however it balances (with a price, or through currency trading
  accounts with no price at all), matched at the line's search or found
  for any other line — but **never matched automatically**: one account's
  movement does not show which conversion it is (two crossed transfers each
  look valid), so the review shows **every** movement of the entry (each
  account, amount and currency, not only two) and the user
  confirms it with `m` (a chosen match, held to §18.1's chosen-match rules:
  bound to the review fingerprint of the entry, whose movements the
  review shows, and rechecked at apply, in the read-back and in recovery).
  The user may instead decline it: `a` on the line is then a create bound
  to exactly the candidates shown (§18.1's create-over-shown-candidates,
  for a create the FX gate passes), so an unrelated transfer of the same
  amount does not block the line for good.
  An early `match_existing` result is **provisional** until this gate has
  run: the gate is applied both to the matched entry's postings and to the
  postings the row's rule or classifier proposes — a proposed destination
  that currency validation discarded included, as screening evidence — and
  if either would hold the row back, the match becomes a chosen match that
  needs `m`.
  The same holds for **any row the FX-leg gate holds back** that resolves
  against an existing entry, also one that moves a single currency (a EUR
  transfer into a multi-currency account the user booked by hand): it is
  confirmed with `m` as a chosen match, never matched automatically. The
  restriction is checked again for every **ordinary** match too, at apply,
  in the read-back and in recovery, by running the full gate again on the
  candidate's postings and on the row's proposed postings: a match the gate
  would now hold back (its entry gained a currency, or its counterpart was
  moved into a multi-currency account, by an edit that keeps its
  `autobook-id` and source movement) queues the row. Where a candidate both passes the
  trade predicate (§18.1) and moves more than one currency, this rule
  governs: it is a chosen match, confirmed with `m`. Nothing is written, so this is not
  booking FX before its step lands.
  **Multi-currency source accounts in v1.** On a source account whose
  statements carry more than one currency, no line is pre-marked and none
  is matched automatically: a conversion between the account's own
  currencies (a EUR debit and a GBP credit on one statement) looks like two
  ordinary lines, and an entry one leg matches already holds the other. Each
  line's candidates are shown **claim-blind** (an entry another line of the
  account claimed included), the user decides every line (`m`, `a`, `s`),
  and a create is bound to exactly the candidates shown, as in §18.1,
  so the entry that holds both legs is in front of the user for each. A
  user's `m` on such a line is a chosen match (§8.2), also where §18.1 would
  otherwise propose an automatic trade match: this rule takes precedence.
  This rule controls review visibility: a line on a multi-currency source is
  always in the review, even where a deciding rule would put it
  `out_of_scope` (that disposition only bars a create, as the FX gate does;
  `m` and `s` stay available).
  On such an account a **claim is per account and currency**: the EUR leg
  claims the entry's EUR movement and the GBP leg its GBP movement, so both
  legs of a conversion booked as one entry can match it, no movement is
  claimed twice, and the closing-balance candidate check of each currency
  sees the entry its own leg has not claimed. The FX proposal settles these conversions (§18.3).
  The create checks of §10.3 step 3
  (the other account's currency, the raw sum) do not apply to a matched row,
  which writes nothing; it is validated, like every matched row, by running
  its match predicate again. Every `propose` run repeats the
  search for staged `out_of_scope` transfer legs, so a leg the user books by
  hand later is offered as a match in the next review; and every `propose`
  run classifies again, and runs the gate again on, every row the gate
  excluded through a rule's postings, so a corrected rule or a corrected
  `open` directive returns a false exclusion to review.
- The reservation belongs to the **side the pairing keeps**. Whenever the
  correlator pairs two sides (a later statement brings the other side, or
  classification shows which side represents both movements), it moves the
  `transfers_pending` entry under the writer lock, so it blocks only the side
  that waits, never the one chosen to be booked.
- The first side of a transfer records a `transfers_pending` entry **at
  proposal**, not only once booked, so the reservation exists before either
  side reaches a batch: counterpart account, amount, currency, date window, its proposal ID.
  A pending-transfer lookup requires the currency to be equal too; the same
  number in another currency is not the counterpart.
- The second side resolves to the entry the first side created — it has a
  posting in both accounts — and is never booked again. An unmatched second
  side whose counterpart is pending is queued as "pending transfer": it is
  still **classified**, so the side choice above can compare both proposals
  (and honour the configuration order), but it is never pre-marked and never
  booked while the reservation stands.
- **A booked side whose amount differs.** The exact search misses a first side
  that was booked with another amount (A's −105 booked as +105 to B, B's later
  line +98). So a line, and at apply **every** created row whatever its
  destination (a credit classified as income may be a transfer's second
  side) — in its source account, and also in every destination or split leg
  (summed per account and currency) that is one of the user's own accounts —
  is also checked **amount-independently**, against its baseline, an empty
  one included,
  against booked entries: an entry Autobook created from another account's
  line, with a posting in this line's account **in the line's currency** of
  the same sign, within the window, not yet matched by a **validated**
  match of any line of this account in that currency (claims per account
  and currency, §8.2; a provisional claim does not hide it, and neither
  does a validated one when the entry's canonical identity resolves to more
  than one ledger entry: a copy with its `autobook-id` intact stays
  visible). Such an entry is a
  possible first side, and the line is queued ("transfer amounts disagree")
  for the user to resolve, never booked as a new transfer. A create the
  user approved over exactly that shown entry (§18.1's
  create-over-shown-candidates, an explicit "unrelated" decision) passes
  this screen for that entry, bound to the screen's full result as shown —
  each entry's canonical identity and review fingerprint, with their counts
  — so a new entry, even one with the same fingerprint, or a changed one
  queues the line again. Every row subject to this screen carries its
  result as a baseline, an **empty** result included, so the pre-write
  projection (§18.1) catches a row into whose account another selected row
  would write a first candidate; **which** of the two is queued is decided
  by §18.1's fixed selection order (date, then proposal ID), the
  authoritative rule for every projected conflict.
- **Payment providers** follow their configured `mode` (§4.5). `account`
  (default): the provider is its own ledger account and its statement is
  imported; bank lines that match its memo pattern are transfers, not
  expenses. `pass_through`: its statements are never imported and the bank
  line is classified by the merchant its memo pattern captures.

### 8. Dispositions

Every staged line gets exactly one:

```
create | create_split | match_existing | out_of_scope | queue
```

#### 8.1 `queue`

Confidence under threshold; no rule and kNN distance over the cutoff; the
proposed account not open on the line's date; a currency the account does not
allow; an ambiguous or pending match. A queued row carries its reason and
appears in the review file as `?`. Where it has no usable destination (none
proposed, or one not open on the line's date), its account column shows the
placeholder `(none)`; the parser accepts `(none)` on a row left at `?` or
`s`, and aborts only when a row marked `a` has `(none)` or an account that is
not open. A queued row saved unchanged therefore never blocks the rest of the
file.

A payment whose parts change every period — a loan instalment's interest and
principal — cannot be split from the statement line. It is queued, and the
user writes the parts in the review file (§12, *A split the user writes*).
Where an earlier line of the same source account was booked as such a split,
the row is offered with that split's accounts and amounts as a starting point
(`method = previous_split`), always `?`, never pre-marked; the user corrects
the amounts and saves. A user who books the entry by hand instead is matched
as `match_existing`.

#### 8.2 `match_existing`

The statement line is already in the ledger: the user wrote it by hand —
before Autobook, when it catches up with older statements (§11.3), or because
Autobook did not book the line — or it is the second side of a transfer.

- **Search** the line's **source** account for an entry whose **net movement
  in that account and currency** equals the line's amount — the sum of all
  its postings there, so an entry with −100 and +20 in the account (net −80)
  does not match a −100 line — within ±5 days of the line's booking date,
  dated after the source account's **bookmark** in that currency (§11.3),
  that is not already claimed for that source account. An entry on or before
  the bookmark is evidenced already and is never a new candidate. Whether
  the user has asserted a balance since is not a filter.
- **Unambiguous** → nothing is created. Staging records the candidate in
  `matched_entry`; `applied_entry` is set only once the batch has been
  validated.
  **Ambiguous or absent** → queue. Never guess.
- **Nothing is written to a matched entry.** It is in a file Autobook does not
  own.

A hand-written entry has no permanent identifier; its file and line move
whenever anything above it is edited. A matched entry is therefore identified
by a **content hash** over date, flag, payee, narration, tags, links and
postings, excluding metadata and position — a **field-delimited** encoding
(the same fields as the review fingerprint, §18.1), not Beancount's
`hash_entry`, which joins fields without boundaries, so two entries a user
can tell apart in review never share an identity; stable across processes
and when the entry moves (verified in B0, `tests/ledger/test_identity.py`). An entry Autobook created is identified by its `autobook-id` instead.

**Claims serve match selection; only validated claims hide evidence.** A
claim makes an entry exclusive for **match selection**: no second row may
match it. In every **duplicate or evidence screen** — a create's candidate
screen, §7's amount-independent transfer screen, the closing-balance
candidate check — an entry counts as accounted for only when its claim is
**validated** (the claiming row `applied`, the entry unchanged); a
`pending`, `approved` or `unverified` claim does not hide it. An entry
claimed by an `unverified` row is a **hard hold**: it queues every create
whose screen it enters, **and every match to it** (a transfer's second side
matching an `unverified` first-side write waits), and no approval over shown
candidates — however exactly the baseline matches — overrides it, until its
conflict is resolved. The hold follows the write or the matched entry, not
just its ID: an edit, a removed `autobook-id` or a lost identity never
releases it — while it cannot be located, every possible counterpart waits
for an attended resolution (the footprints it covers: the recovery
specification, §10.4).

**Claims are per source account** — and, on a source account whose
statements carry more than one currency, per account **and currency** of the
movement (§7), in candidate selection, chosen-match validation and the
closing-balance candidate check alike. An entry is claimed for a source account
when **another** staged row of that account that is still `pending`,
`approved`, `unverified` or `applied` refers to it (an `unverified` create
reserves its written entry, by its proposal ID, until it is resolved or
explicitly released) — a row's own `matched_entry` never
excludes its own candidate, and a `rejected` or `skipped` row releases its claim: the row that created
it, through its proposal ID (the entry's `autobook-id`) once it is `applied`,
or a row that matched it, through `matched_entry` from proposal on, not
only through a validated `applied_entry`, so two pending rows cannot select
the same entry. The claim lookup covers both: `matched_entry` alone would
leave a created entry unclaimed in its own account, and a second payment of
the same amount there would match it. This is what lets a transfer resolve. The first
side, booked from account A, creates an entry with a posting in A and one in
B. That entry is claimed for A and not for B, so the second side's search in B
finds it, matches it once, and claims it for B. An `autobook-id` alone does
not make an entry unavailable.

**Claims live as long as the statement.** Claims are staging rows, so they
exist only while the claiming line's statement is open. When it completes
(§11.2) its rows go, and so do their claims: an entry they claimed is then
dated on or before the account's bookmark, and is no new candidate there
(above). An entry Autobook created in account A with a posting in account B
stays a candidate in B until a line of B matches it, whatever has become of
A's statement.

**A matched entry that changes.** If the user edits a matched entry, its
content hash changes and the row's `matched_entry` no longer resolves.
Autobook cannot tell which entry the edited one is, and it does not try:

- A row not yet `applied` is not booked. Apply (§10.3 step 3) drops it from the
  batch and returns it to `pending` with a new revision, and the next
  `propose` searches for its line again. The edited entry, if it still passes
  the predicate, is shown as an ordinary candidate for the user to approve.
- A row already `applied`, in a statement still open, returns to `pending`
  the same way: `applied_entry` is cleared, its claim with it, and the next
  `propose` searches again. `autobook status` lists it ("a matched entry
  changed").
- If an edit makes two lines resolve to one entry, or leaves a line with no
  entry, the ledger is short one movement that the bank shows. Step 7 (§10.3)
  then cannot assert the statement's closing balance, and the statement
  cannot complete until the user corrects the ledger (§11.2). A statement
  never completes over a doubled or a missing booking.
- Once the statement has completed, an edit in its days is the user's: the
  bookmark check (§11.3) reports that the reconciled period changed, and
  nothing else follows.

**Choosing between candidates.** Where the user, not the search, picks the
entry, the row is shown with one line per entry that passes the row's match
predicate (source account, amount, currency, date window, after the bookmark,
not claimed for that account by another row). Entries with the same review
fingerprint (§18.1) share one line, whatever their identity, and `m` on that
line aborts the parse (exit 5). Each line shows the entry's
date, amount, other account and narration, and its ID is the row's ID, `.m`
and the first 12 hex digits of the entry's content hash
(`9de441.m3fa9c2e1b7d0`), so it is parsed by ID, never by position:

```
9de441          ?   2026-07-16   -18,50 EUR   (choose a match)       PAYPAL .VENDORX
9de441.m3fa9c2e1b7d0  -   2026-07-16   -18,50 EUR   Ausgaben:Freizeit   PayPal Vendor X
```

This applies to a row the trade screens of §18.1 queued, to a row §7 offers
a candidate as its match because the candidate moves more than one currency,
because the FX-leg gate would hold back the candidate's own postings, or
because that gate holds the row back, and to a line of a multi-currency
source account (§7). `m` on exactly one candidate line is that row's match
decision, a **chosen match** (`match_source = chosen`). Where §7 offers a
candidate only because of the candidate itself, `m` is accepted on that
candidate's line alone. There are two such grounds: the candidate moves more
than one currency, or the FX-leg gate would hold back the candidate's own
postings, even where it moves a single currency. The row's candidates without
such a ground keep the ordinary rules, so a new choice by `m` on one of their
lines aborts the parse (exit 5), like an `m` on any other row. The same choice
seen again is not a new one, on whichever line it stands, and is treated as
said below. Where the FX-leg gate holds the row back, `m` is accepted on any
of the row's candidate lines, as on a row the trade screens queued and on a
line of a multi-currency source account, also where a candidate has a ground
of its own. "Holds the row back" means here the gate's verdict on the
postings proposed for the row, not on a candidate's own. `decide`, under the
writer lock, runs the predicate again on the loaded ledger: the chosen entry
must still pass it, and its hash prefix must name exactly one candidate;
otherwise the parse aborts (exit 5) and nothing is recorded. On success
`matched_entry` becomes that entry's canonical identity, as for an ordinary
match: its `autobook-id` if it has one, otherwise its content hash. The hash
prefix only selects the line. A chosen match's recorded identity must resolve
to exactly one entry that passes the match predicate, is unclaimed by another
row and still has the review fingerprint the review showed, at `decide`, at
apply, in the read-back, in recovery and in `autobook resolve`; other
candidates may remain. One exception to that count, at `decide` only, is a
chosen match the review recorded as **held** (*A held match*, below). The
same choice seen again is a no-op on an applied
row, or that row's approval on one not yet applied; a different one on an
applied row needs `autobook undo`. An `m` on a candidate line of any other
row aborts the parse (exit 5). No mark on the row line rejects the line: one
the user will not book as proposed is marked `s` and booked by hand
(§11.2).

**A held match.** A review records an `approved` row's chosen match as held
where exactly one line of a match candidate shows an entry of the match's
identity, and that line also stands for another entry, such as an identical
copy: no line can then carry the row's `m`. While the row keeps the revision
the review recorded (§10.3), a file that leaves the row as written, or leaves
it out, keeps the match without an `m`, as the same choice seen again; `a`,
`s` or an `m` on another line decides the row as usual. On a row not yet
applied, `decide` refuses (exit 5, nothing recorded) a file that keeps the
match, unless the row is still `approved` with that match and the match's
identity resolves to the entry and the identical copies of it that the review
showed: at least one and no more than shown, each with the review fingerprint
shown. An entry of another identity on that line does not count. So a further
copy, an edit that changes the fingerprint but keeps the `autobook-id`, or an
edit or deletion that leaves no entry of the match's identity refuses such a
file, and so does a later decision that changed the row's status or match: a
held match is kept, never chosen again. Apply, the read-back, recovery and
`autobook resolve` still require exactly one entry.

### 9. Trial and production

#### 9.1 Trial

Read-only, replayable at any time. **The method is backtesting.** Ground truth
is the user's own booked history. Calibration is **rolling-origin**: for each
month *m* the index holds only rows before *m* and the test set is month *m*.
Results are reported per method and per confidence band, in two strata — memo
seen before, and novel — and thresholds are set on the **novel** stratum,
because that is where confident errors happen.

The rule builder is the same machinery with one question: "this candidate
matches 47 historical transactions — 45 went to one account, 2 to another;
here are the 2." It turns accepting a rule from judgement into measurement and
makes a language model safe to use for drafting: it can only propose things
already scored against reality.

#### 9.2 Production

Two tiers of failure.

**Per row → queue it; the batch proceeds.** Do not hold 58 confident bookings
hostage to 2 ambiguous ones.

**Per batch → write nothing** (a refused `propose` records only the source
holds its admission would raise, §9.3). Checked before anything is written:

- coverage drop: the share decided by rules and kNN falls below its rolling
  baseline;
- a spike in LLM fallback, usually a changed memo format;
- an unusual share of proposals pointing at rarely used accounts.

The first two are drift detection: they catch the failure where everything
still works and precision quietly degrades.

A failed read-back or assertion after writing restores the previous file
(§10.3), so no failure leaves a partial batch.

#### 9.3 Version gate

Recorded per successful trial: rule-file hash, steering-document version,
model ID and configuration, kNN index version, normaliser version, the
producer strings of the statements used, the Beancount version, and the items
proposal 0002 adds — among them the statement-source configuration of §4.5,
with its statement currencies and clearing accounts, and `known_currencies`. Production refuses (exit 3) when the current tuple differs
from the last validated one — at `propose`, and again at `decide` and `apply`
before any decision is recorded (§10.3). A changed producer string means a converter
plugin was updated; that can change every memo without any Autobook code
changing. Whether a source is periodless is never revalidated by a
trial, nor a periodless source's statement currency: for every source
with an admitted statement, whatever its current setting, the setting is
compared with the `periodless` mode recorded on its admitted statements
(and, where that mode is periodless, the currency with their balance
currency, §11), not with the tuple, and a configuration that differs is
refused (exit 3) until milestone 3a settles how a chain is restarted
(§5; for v1, D3 of #160: it is never restarted, *Open questions*); a source the configuration no longer maps at all is not compared
(removing it is allowed, §7), and is compared again if it returns.

A refusal writes nothing, with one exception: a `propose` refused by
this gate or the batch gate (exit 3) still runs admission far enough to
record the source holds it would raise (§5: cash correction markers,
conflicting closing balances, failed rechecks), with the last validated
configuration (before any trial is accepted, the current one), except that a source's periodless mode and currency are
taken from its admitted statements as above (a cash correction, a closing
balance compared over admitted coverage alone, and a closing balance on a date an
admitted statement already states, are matched against staged identities
too, so a source removed from it is still held), and records only those,
recording a balance-conflict hold only where at least one of the two
balances is from a statement admitted by an earlier run (a conflict
between two files of the refused run alone raises no hold, since neither
is admitted; it is found again when they are handed over again),
so a refusal never leaves a disputed source bookable. The ledger is a text file and stays
usable.

### 10. The ledger

#### 10.1 What Autobook may write

One file, the **owned file**, named in the configuration. `autobook init`
creates it and prints the `include` line; the user adds that line. Autobook
never edits any other file.

- It writes **transactions only**: never `open`, `close`, `balance`, `pad`,
  `price`, `commodity`, `plugin` or `include`. Accounts encode how someone
  thinks about their money and may map to tax categories. Balance assertions
  are the user's independent check on everything Autobook does.
- One more exception, the **bookmark** (§11.3): when a statement completes,
  Autobook appends one `custom "autobook-reconciled"` directive per account and
  currency it reconciled. A `custom` directive is Beancount's place for a
  tool's own records: it moves no balance and asserts nothing, so it is not a
  `balance` assertion in disguise. Autobook writes no other `custom`
  directive.
- One exception, required by Beancount: an included file does not inherit the
  main file's `name_assets` … `name_expenses` options (verified: the parser
  rejects renamed roots in an include that does not repeat them). `autobook
  init` copies those five options into the owned file's header, and every run
  compares them with the main file's.
- The owned file is not private. The user may correct an entry in it, and Fava
  can edit or delete entries in any included file. So the writer never
  regenerates the file: it appends, and on undo removes exact spans.

#### 10.2 A created entry

```beancount
2026-07-14 * "REWE SAGT DANKE"
  autobook-id: "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKD"
  autobook-value-date: 2026-07-12
  Aktiva:Bank:Girokonto   -42.90 EUR
  Ausgaben:Lebensmittel    42.90 EUR
```

- The entry's date is the line's **booking date**, so the ledger's balances
  agree with the bank's day by day. Where the line has a **value date**
  (§4.6 rule 9), it is written as `autobook-value-date`, a Beancount date;
  without one the key is absent. Both dates are the bank's. An entry the
  user wrote keeps whatever date they gave it; where that date and the bank's
  booking date fall on either side of a statement's closing date, step 7
  counts the posting as in transit (§10.3), and it never blocks a match
  within the window (§8.2).

- The flag is `*`: the row was approved in the saved review file.
- **The proposal ID** is `AB-` and a ULID, generated once per staged line and
  stored in staging. Only a value matching `^AB-[0-9A-HJKMNP-TV-Z]{26}$` in
  `autobook-id` counts as Autobook's. It is written on entries Autobook
  creates and on nothing else.
- Every posting carries an explicit amount. Autobook never leaves one for
  Beancount to fill in.
- Money is `Decimal` built from integer cents and printed with exactly two
  decimals. A float never reaches `Decimal`.
- A linked bill (proposal 0002) adds `autobook-doc: "<URL>"`.
- In v1 every created entry has this shape: postings in one currency, no cost
  and no price. S2 adds entries with units at cost and FX entries with a total
  price (§18).

The exact bytes — key names, ordering, quoting, the header — are a contract
with other tools and with Autobook's own undo. They get a specification under
`docs/design/specs/` when the writer is built.

#### 10.3 Apply

**Phase scope.** The row checks below (step 3) and the read-back (step 6)
describe the v1 **cash row**: one source posting carrying the statement
amount and one or more destination postings (a split included), one
currency; an S1 trade create is the two-posting case of it. Wherever they assume that shape — the
statement currency declared on the source account, the source posting
carrying the statement amount, raw amounts summing to zero — an S2 or FX
entry is checked instead by §18's rules (units at cost in the investment
account against the clearing posting, per-posting currencies, exact
weights); an S2 **match** is checked by §18.2's whole-trade predicate and
an S2 **create** by its conflicting-evidence screen (each only for its
own kind: a hand-booked purchase that passes the whole-trade predicate is
never queued as its own conflicting evidence), which replace the
cash-amount match and duplicate searches at apply, read-back and recovery; every other check
of these steps applies to it unchanged.

`apply` first opens and checks the review file (§12), then takes the writer lock (§10.6), then recovers any journal and
checks the kept pre-images (§10.4, §10.6), and only then parses the review file
and records decisions. Before it records any decision it checks the
**version gate** (§9.3) again: the current version tuple must equal the last
validated one, and the classifier and normaliser versions every row in the
file was proposed under must be current; otherwise exit 3, nothing recorded —
a review generated before a rule or model change is re-proposed, not booked.
**The file must be the current review.** `review-file` writes a header line
`# autobook-review <ULID>` and records that review in staging (`reviews`)
with the version tuple and each row's revision; a re-proposal of a row
increments its `revision`. `decide` and `apply` refuse (exit 3, nothing
recorded) a file whose header is missing or names no recorded review, whose
review's tuple is no longer the validated one, or that lists a row whose
revision has changed since the review was written, **or a row that is not in
that review at all** (a line pasted from a newer review has no saved
revision to check). Rows may be deleted or reordered; none may be added. An older review of a
re-proposed row can therefore never pass as an account edit.
**The batch is exactly the rows marked `a` in this file** — except an `a`
— or any decision (`a`, `m`; an `s` there is a no-op that keeps the
row's state and claim) — on an `unverified` row, which is
staging-only (an `a` is a reapproval, §18.1), recorded before batch
selection and never part of the write batch (after an `a` or `m` the row
stays `unverified` until `resolve` passes; no file rejects it, which is
`autobook resolve --reject`'s alone, §10.4) — plus every **chosen match**
(§8.2) marked `m` in it, or kept by it as a held match, also by leaving the
row out (§8.2, *A held match*) — a trade-screen choice (§18.1), a §7 FX
confirmation or the match of a line of a multi-currency source account,
whatever the candidate's currencies: an `m` on a candidate is that row's
approval of the match, so `apply --from FILE` validates a choice from the
same file. A held match in the batch is queued at apply while an identical copy
exists; once none does, it is checked like any other chosen match, §18.1's
screens included, and accepted if it passes. A row that an
earlier `decide` left `approved` but that this file omits or no longer marks
`a` is not booked, and returns to `pending` — the same for a match an
earlier `decide` recorded from an `m` that this file no longer carries: the
recorded match is cleared and the row is decided by this file alone. Neither
rule withdraws a held match the file keeps (§8.2): the file names the review
that recorded the match as held, so it decides that row too. This
implicit withdrawal applies only to provisional approvals (`approved`
rows); an `unverified` row omitted from the file keeps its match, its
claim and its state until `resolve` validates or rejects it, also where the
file's review held that match: the row has had a new revision since (§10.4),
so the file does not decide it. A stored
approval is never a substitute for the file being applied. It holds the lock until staging is
updated after step 7 or 8. A run that cannot take the lock, or refuses in recovery or the pre-image
check, changes nothing, staging included.
`decide` takes the same lock, and refuses while a batch journal exists
(§10.4).

1. **Read.** Load the ledger: errors, accounts, existing Autobook IDs, and the
   SHA-256 of every file. The hashes must describe the bytes Beancount
   parsed, so the load is taken from a **snapshot**: every ledger file is read
   once into memory, hashed, and written into a private directory (mode
   `0700`) that **mirrors each file's absolute path** (`/books/ledger/main.bean`
   becomes `<snapshot>/books/ledger/main.bean`), so every relative include,
   `../` included, resolves inside the copy exactly as it does live; an
   include that would resolve outside the mirrored files is refused (exit 4)
   before Beancount runs, and Beancount loads that copy, never
   the live files. The live files and the include set are then compared with
   the snapshot; if any differs, a save got in, and the snapshot is taken
   again (up to three times, then exit 4). A save that is undone during the
   load cannot slip through, because the parse never reads the live file.
   An **absolute** `include` would bypass the copy, since Beancount resolves it
   directly; v1 therefore refuses (exit 4) a ledger with an absolute include
   path anywhere in the include tree, and the user writes it relative. Every later load (the read-back, the fresh
   load of a matched-only batch, recovery) is taken the same way. The
   **include set** is part of the snapshot: the list of files the load
   resolved (globs expanded) is recorded, compared before and after each
   load, and compared again with every re-hash before the exchange, so a new
   file that starts matching an `include` glob counts as a change. The owned file must be among them, with matching
   root-name options, and every kept pre-image must still have its recorded
   hash: a changed pre-image is a save the owned file does not contain.
   Otherwise exit 4, until the user has resolved it.
2. **Filter.** Drop rows whose proposal ID is already in the ledger, and
   matched rows that already have an `applied_entry` still present. A matched
   row approved for the first time has only a `matched_entry`, and goes on.
   **A row staging already records as `applied` whose entry is missing from
   the ledger** (the user deleted or edited it, in a statement still open)
   is excluded and reported, never booked again from this file: its staged
   status is read before the file's decisions are recorded, and a saved
   review file does not turn it back into a create. It returns to `pending`
   with a new revision and the next `propose` searches for its line again
   (§8.2, *A matched entry that changes*); the user sees it in the next
   review, and the statement cannot complete meanwhile (§11.2). Rows of a
   completed statement are no longer in staging; the ledger leads for them.
3. **Check each row.** For every row: its source not held, and for a
   created row no posting of it, on any leg, in the account of a held
   source (a
   correction or `balance_conflict` hold, §5; a held row is queued with the
   hold as its reason, not booked, even when a saved review approved it);
   the source account open on the line's date and the line's currency declared on it (a bank or card cash
   row; for an S2 investment row the cash currency is declared on its
   clearing account instead, §18.2, and the investment account holds the
   security). For a **created** row
   also: the other account open on that date and allowing the currency, and
   postings in whole cents summing to exactly zero (the v1 shape; S2 and FX
   entries are checked instead by §18's per-posting currency and
   exact-weight rules, since a priced or cost posting balances by weight,
   not by raw amount); a matched row
   writes nothing and is checked by its search below (§7). **No posting of a v1 cash row is to the source
   account except the source posting** (an S2 sale's several costed lot
   postings in the investment account are checked instead by §18.2: they
   must sum to the approved unit reduction): a destination equal to the source
   account, or a split posting other than `.0` in it, would net the account
   to zero and hide the bank movement. For a matched row, the **search is run again**
   against the ledger as loaded in step 1: exactly one candidate must remain,
   and it must be the row's `matched_entry`; to **accept** the match, its
   canonical identity must also resolve to exactly one entry in the whole
   ledger (not just the window), at proposal, apply, read-back and recovery
   alike. This is a condition on accepting a match, **not** part of the
   candidate predicate: entries sharing an identity stay candidates, so
   they still queue a create as duplicate evidence and can never let it
   through. For a **chosen match** (§8.2), the recorded entry must
   pass the match predicate and be unclaimed by another row; it need not be
   the only candidate. **Every created row**
   is searched again in its source account, against the ledger as loaded in
   step 1, with the full match predicate: an entry the user booked by hand
   after the proposal is a candidate, and the row is queued ("needs a match
   decision") rather than duplicating it. The create of a trade line, a
   create the user approved over the candidates its review showed (§18.1),
   and every create on a multi-currency source account (§7, on any account,
   settlement or not; likewise at read-back and recovery),
   is checked against exactly the claim-blind set its review showed (an
   empty set included) instead, and any difference queues it. Every other
   create is also screened **claim-blind** for candidates that are trade
   evidence (§18.1), with **the same filter the review used** — the same
   exemption of unchanged S1 trade entries (§18.1's settlement screen) — so
   anything that can block the create was either shown for a decision or is
   consistently exempted: one its review did not show queues the row. And before
   claims filter any create's search, an entry whose canonical identity
   resolves to more than one ledger entry (a copy with its `autobook-id`
   intact) is a candidate whatever its claim, so a copied applied entry
   queues an equal-amount create instead of hiding behind the original's
   claim. A create's screen uses the **evidence claim filter** of §8.2, not
   the match predicate's: only a validated claim hides an entry (a
   hand-written entry provisionally claimed by another `pending` or
   `approved` row still queues the create), and an `unverified` claim is a
   hard hold. **A created row
   whose destination is another of the user's own accounts** (a transfer,
   also one the user made so by editing the account) is searched again too,
   in its source account and in its destination account, against the ledger
   as loaded in step 1: if either search finds a candidate, the transfer may
   already be booked, and the row is queued ("needs a match decision"), never
   created — for a create approved over shown candidates (§18.1), any
   candidate it was not approved over; the other transfer checks still run. This duplicate screen **ignores claims**: an entry already
   claimed for the searched account (a transfer whose other side booked it)
   still counts as a candidate here, because it may be this very transfer; it
   only queues the row and never becomes the row's match. The same holds for **every split posting** to another of the
   user's own accounts (a transfer with a fee, for example): the row's split
   postings are **summed per account and currency** first (+60 and +40 to B
   are one +100 movement), that net movement is searched for in its account,
   and a candidate queues the whole row — for a create approved over shown
   candidates (§18.1), a candidate of any leg's search that it was not
   approved over. A counterpart the FX-leg gate
   excludes queues the other side ("counterpart not bookable", §7) before
   any side is chosen. **Ambiguity first:** before any
   side is chosen, every created row's eligible transfer counterparts are
   counted (a row the FX-leg gate excludes still counts here, §7), in the batch and among staged rows, with the review's edits
   applied. A row with more than one — two equal debits from A to B and one
   credit from B to A — queues the whole group ("ambiguous transfer"); only
   one-to-one pairs go on to the choice below. **Batch-level:** every
   created row's **net movement in each other account of the user's** — its
   destination or its split postings, summed per account and currency, so
   +60 and +40 to B count as +100 — is compared with the source posting of
   every other created row in the batch. **Pairing does not depend on the
   amounts agreeing:** two rows in two of the user's accounts, same currency,
   within the window, each with a posting to the other's source account,
   **with opposite-signed statement amounts** (one leaves an account, the other
   arrives in the other: two independent payments A→B and B→A are both debits
   and are not paired), are treated as the two sides of one transfer whatever their amounts (−105 in A
   and +98 in B, each with its own bank's fee, are a pair). An exact pair is
   one where — the posting is in the other row's source account with the
   **same signed amount** as that row's source posting (A's entry posts
   +100 to B; B's statement line is +100 in B), the other row posts back to
   this row's source account, same currency, within the window; a fee in a
   split does not hide it — only one side stays and the other is queued as "pending
   transfer" — the balance-movement assertion would otherwise expect both
   writes and not see the duplicate. The side that stays is the one whose
   entry **represents both statement movements**: once written, the other
   side's match predicate (exact amount and currency in its own account)
   finds it. A split of A's −105 into +100 to B and a 5 fee does; B's plain
   +100 entry would put only −100 in A, which A's −105 line never matches.
   If both sides qualify, the configuration order decides (the canonical
   side); if neither does — as for −105 and +98 — both are queued ("transfer
   amounts disagree") and the user books the transfer by hand.
   **The same comparison runs against every staged row not in the batch**
   that is not yet applied (pending, approved or queued), in any of the
   user's accounts, so it does not depend on both sides being approved
   together. Pairing is the same **amount-independent** rule as within the
   batch (reciprocal accounts, opposite signs, same currency, within the
   window), using the staged row's proposed or approved postings. If a
   created row has such a staged counterpart and the row is not the side that
   represents both movements (B's plain +100 while A's −105 fee split is
   still pending), the row is queued as "pending transfer" until the
   counterpart is decided; if neither side represents both (−105 and +98),
   the row is queued as "transfer amounts disagree".
   A row that fails is queued.
   **A batch with no created rows** (only matched rows) writes nothing: steps
   4 and 5 are skipped, no journal or pre-image is made, and the ledger is
   loaded again and steps 6 and 7 run against that fresh load, immediately
   before staging is updated — the search must still find each row's
   `matched_entry`, and no ledger file and no kept pre-image may have changed
   since step 1. A failure marks nothing applied; there is nothing to restore.
4. **Render** the entries; the new content is the current owned file plus the
   entries.
5. **Compare, then replace.** Re-hash every file, the kept pre-images
   included. If any differs from step 1,
   stop: exit 4, nothing written. Otherwise write the batch journal and make
   it durable (§10.4), then write a temporary file in the same directory,
   `fsync` it, **re-hash every file and kept pre-image once more** — a save
   during that preparation would otherwise be published. If something
   changed, nothing is exchanged: the file at the pre-image path is checked
   to hold exactly the rendered content and recorded in staging (`kind =
   rejected`), the journal is removed and its directory `fsync`ed, and the
   run exits with code 4 — a later run is not blocked by a journal for a
   write that never happened. If nothing changed, **exchange** it with the owned file in one atomic step (§10.6),
   check that what was swapped out is exactly the content the batch was
   rendered from (otherwise exchange back and exit 4), and `fsync` the
   directory. The journal keeps the previous content
   until step 7 has passed and staging is updated.
6. **Read back.** Load the ledger again.
   - Every **created** row's proposal ID appears exactly once, with the
     approved date, accounts, and amounts with their currencies (each posting's
     amount and currency compared together), and — in v1 — with exactly one
     posting in its source account: the source posting, carrying the
     statement amount (an S2 sale reducing several lots is checked by §18.2's
     rules instead). In v1 no created posting may load with a cost or a price (a plugin that
     adds one, even an equal one on both sides, rolls the batch back).
   - A **matched** row wrote nothing, so its ID is not looked for. Its
     search, run again on the reloaded ledger, must still find exactly one
     candidate, and it must be the row's `matched_entry` (for a chosen
     match, §8.2: the chosen-match conditions instead; other candidates may
     remain). For a row the trade screens of §18.1
     govern, the counts of §18.1 apply: the ledger as it stands, leaving
     out only the entries this batch created that still have their review
     fingerprint as rendered (a changed one counts), and only **in the
     account where they are claimed** — the same account-scoped exclusion
     in projection, read-back and recovery.
     In this search, and in recovery's, **every entry the batch just
     created counts as claimed for its own source account**, by its proposal
     ID, although its row is not yet `applied`: a new debit of the same
     amount is the created row's, not a second candidate for the matched row.
7. **Assert.**
   - The load reports no error that step 1 did not report. Errors are
     compared with their file names **mapped from the snapshot copy back to
     the live paths**, here, in the baseline and in recovery, since each load
     parses a different temporary copy; otherwise an old error in an unchanged
     include would look new.
   - The owned file's **metadata** (mode, owner, group, ACL and extended
     attributes) is still what the scratch file was given. A change after the
     exchange is the user's, like a save: it is a conflict (exit 4), the file
     is left as it is, nothing is marked applied. Recovery checks the same.
   - The owned file's SHA-256 is exactly the rendered content's, and no other
     file changed. Checking only the bytes before the appended entries would
     miss an edit inside them (a changed narration keeps IDs, amounts and
     balances). The two cases are handled differently:
     - **The owned file differs** from the rendered content: a save got in
       after the exchange. It is not exchanged away. Autobook keeps that
       version at the owned path and the previous content as the pre-image,
       marks nothing applied and exits with code 4 for the user to resolve,
       as for any conflict (§10.6).
     - **Only another file changed**, and the owned file still holds exactly
       the rendered content: the batch cannot be validated, so it is rolled
       back by the checked exchange back of step 8 (exit 6). The other file's
       edit is untouched, since the restore changes only the owned file.
   - The balance of every account the batch wrote postings to moved by exactly
     the sum of those postings, and no other account's balance moved. A
     matched row writes no posting and moves nothing.
   - First, if a correction hold (§5, passed in `apply-in`) covers the
     account, its closing-balance assertions are **deferred** and reported,
     in apply and in recovery alike, before any calculation below.
   - **Which balances.** Every admitted statement's stated closing balance
     for the source account of every validated row, matched rows included
     (an investment statement's cash balance excepted: the settlement
     statement supplies that assertion, §18.2),
     and for every account a posting of a create moves (a statement without
     lines included) is passed in `apply-in` and asserted as below.
   - Where the statement states a closing balance: the ledger's balance in
     `balance_currency` at the end of `closing_balance_date` (as staged; the
     OFX file is not needed at apply) equals it, minus the lines not yet applied
     (queued, out of scope, pending transfer, skipped). The check is made
     against the state after this batch: the batch's own rows, just verified
     by the read-back, count as applied here although they are marked only
     after step 7 passes, and are left out of the candidate check below.
     Only lines in
     `balance_currency` dated on or before `closing_balance_date` are
     **subtracted**: a later line, or one in another currency, is not part of
     that balance. The **candidate check** below is wider: it also covers
     unapplied lines dated after the closing date (a July 1 line may already
     be booked on June 30), because a candidate dated on or before the
     closing date is in the ledger's balance either way. A line not yet applied
     can still be in the ledger already, for example a skipped line whose
     hand-written entry exists. (An entry a recorded "unrelated" judgement
     for the line covers, §18.1, is no candidate for that line in this check
     or in the settlement deferral below, for exactly the (canonical
     identity, review fingerprint) multiset the user saw, **with its
     occurrence counts**: a current count above the reviewed one — an
     identical copy added later — defers again.) So before subtracting, the writer runs each
     such line's match predicate — ignoring only a claim by the line itself,
     but **excluding entries already accounted for** by another line of this
     account (by a validated claim of it, §8.2 — not a `pending`, `approved`
     or `unverified` one — or created **or matched** and just verified in
     this read-back;
     but an entry whose canonical identity resolves to more than one ledger
     entry — a copy with its `autobook-id` intact — is a candidate whatever
     its claim, as in step 3, so the copy defers the assertion),
     since such an entry cannot also represent this line — only for lines in
     `balance_currency`, since a posting in another currency cannot affect
     this balance — counting only candidates
     dated on or before `closing_balance_date`, since a later posting cannot
     be in the balance on that date: a line with no such candidate is
     subtracted — unless, on a settlement account, it faces settlement
     evidence in `balance_currency` dated on or before the closing date
     (§18.1: a combined trade-and-fee entry no exact candidate represents),
     which defers the assertion like a candidate — an S1 trade entry
     Autobook created and that is still exactly as written, and whose
     `autobook-id` resolves to exactly one ledger entry (a verbatim copy
     counts), does not count here, since its cash movement is its own line's, and neither does
     evidence a recorded "unrelated" judgement for this line covers (§18.1,
     exactly the (canonical identity, review fingerprint) multiset the user
     saw — an identical copy, or a replacement with another `autobook-id`,
     added later is new evidence; in this candidate check
     too) — new or changed evidence defers again; a line with one makes the statement's
     representation ambiguous, and the closing-balance assertion is
     **deferred** for that statement — reported in `apply-out` and by
     `autobook status`, never failed and never satisfied by marking the line
     applied. A closing balance without a usable as-of date is never
     asserted: its assertion is deferred and reported. The assertion is
     likewise **deferred** while the account's
     history in `balance_currency` is not **covered** (§5) by admitted
     statements of the source: every day from the earlier of the earliest
     `coverage_start` of those carrying `balance_currency` and the
     account's earliest staged line in that currency up to
     the day before `closing_balance_date` must be covered, and so must the
     closing date itself; in particular a statement whose `DTEND` ends
     before its closing balance's date defers until the days in between are
     covered, since the
     balance on that date may include lines Autobook has not seen. Every other assertion still runs.
     A matched line counts as
     applied only when its matched posting is dated on or before
     `closing_balance_date`; a line matched to a posting dated later (the
     match window reaches five days past the line) is counted with the lines
     not yet applied, since its posting is not in the balance on that date.
     The opposite crossing counts too: a line dated after the closing date
     whose matched posting is dated on or before it has that posting in the
     balance, so the posting's amount is added to the expected balance. A
     line dated after the closing date that is not yet applied but has a
     candidate dated on or before it defers the assertion, as above.
     **Counterpart postings.** A transfer Autobook created from another
     account's line (A's June 30 debit) puts a posting in this account dated
     on A's date, while this account's bank may credit it later (B's July 1).
     A posting in this account **in `balance_currency`** dated on or before
     the closing date, created from another account's line and not yet
     matched by any staged line of this account in that currency — a staged
     line whose recorded "unrelated" judgement covers that posting (§18.1,
     by identity and fingerprint) does **not** account for it: that line is
     subtracted as unapplied and the posting added as ledger-only (postings
     in other currencies never enter this balance), is added to the expected balance **only when admitted
     statements of this account in the posting's currency cover every date
     the bank could have booked it on** (a EUR-only statement proves nothing
     about a GBP posting; and a statement **covers** a currency for this
     only if it is its `CURDEF` or it states a balance with a usable date
     in it — a currency
     merely seen on a line is observed, for the gate and overlap, not
     covered; and a periodless statement covers no day for this, since a
     skipped statement whose lines cancel can share any of its days, §5) — from the posting's date minus the match window through the
     closing date — and none has a line for it: then the bank provably
     had not booked it by then. Where that span is not covered (this
     account's first statement starts June 1 and the posting is June 2, so
     the bank may have booked it on May 31 and the opening balance already
     include it), the assertion is deferred and reported. If this account's own staged line for it is dated on
     or before the closing date, it would have matched; if it exists but is
     still unapplied, the candidate rule above defers. Both arrival orders of
     the two statements give the same result.
     **Unevidenced postings.** Every posting in a statement account is
     evidenced by a line (§11.2), but the user may have written one whose
     line has not arrived: a card payment entered on its value date that
     the bank books in the next statement, or an entry from before Autobook
     whose statement is still to be handed over. A posting in this account
     in `balance_currency`, dated after the account's bookmark and on or
     before the closing date, that no staged line of this account accounts
     for — created by none, matched by none, and not a counterpart posting
     Autobook created from another statement account's line — is
     **unevidenced**. An entry whose postings in the account net to zero is
     unevidenced too, since no line can account for it. While any
     unevidenced posting exists, the assertion is **deferred** and each
     posting is reported, **whether or not the balance agrees**: the balance
     is a sum, and two invented entries that cancel leave it unchanged. It is
     never satisfied while one exists. Either its line arrives and matches
     it, or it is an error in the ledger that the user corrects. Where the
     ledger's balance differs from the expected balance by more than the
     unevidenced postings explain, the assertion fails as before.
     A closing balance is cumulative, so "the lines" are **every staged line
     of that source account** up to the closing date, from every open
     statement and none before the bookmark, earlier or later (a later one may cover days up to a closing
     date past this statement's period end): a January line still pending is in
     February's closing balance but not in the ledger. They are read from
     `statement_lines` and **deduplicated on `(source_account, line_key)`**
     before summing, so a line two overlapping statements share is counted
     once — never deduplicated by date, amount and memo, which would collapse
     two legitimate identical payments.
   - **Recording the assertion.** `apply-out` gives, for every closing
     balance passed in `apply-in` that step 7 reached, keyed by its
     statement's checksum, `asserted`,
     `failed` (the batch rolls back, step 8; the balances after it are not
     evaluated and are absent) or `deferred` with **one**
     reason: the first that applies in this order, which is the order the
     writer evaluates them in: `hold` (the first rule of this step, a
     correction or `balance_conflict` hold covers the account),
     `undated_balance` (the closing balance has
     no usable as-of date), `uncovered_history` (the account's history in
     `balance_currency` is not covered), `candidate` (an unapplied line has
     a candidate, a copy of an entry included, also where a counterpart
     posting's own line is still unapplied), `settlement_evidence` (a line
     without a candidate faces settlement evidence, §18.1),
     `counterpart_span` (a counterpart posting's span is not covered),
     `unevidenced` (an unevidenced posting exists). The
     other conditions may hold as well; the record names the first, and
     the assertion runs once none does. The coverage report shows holds in
     force from `correction_holds`, not from this record, which changes
     only when a batch passes the statement.
     Staging records them per statement (`assertion`,
     `assertion_reason`, `assertion_batch`, §11) in the same transaction
     that marks the rows applied, in apply and in recovery alike. A
     statement whose closing balance is `asserted` and every line of which
     is applied **completes** in that same transaction — but only if every
     earlier open statement of the account and currency has every line
     applied too, and those complete with it, since the asserted balance is
     cumulative and covers their days: the bookmark directive is written and
     their rows are removed (§11.2, §11.3), recording the in-transit
     postings — those dated on or before the closing date that lines dated
     after it matched. `apply-out` reports every completed statement and the
     account's new bookmark; a batch
     rolled back or refused records nothing, and a statement no batch
     passed keeps its last record. A `failed` result is therefore never
     staged; it is reported with the rolled-back batch.
   - Every kept pre-image, this batch's included, still has its recorded hash.
     Checked **last**, after every other assertion and immediately before
     the staging commit, so a displaced save during the other checks is
     caught. This is the last check before the rows are marked applied; a mismatch is
     a save that got into an old file and rolls the batch back.
   - In the same final step, the **live ledger files and the include set** are
     re-hashed against the read-back snapshot: a save while the assertions
     ran is handled as in the hash check above (the owned file changed: a
     conflict, exit 4; only another file changed: rolled back, exit 6). A save
     that lands after this final check and before the staging commit is an
     ordinary later edit, no different from one made a minute after `apply`
     returns; `autobook status` reports any applied entry that no longer
     matches staging. No re-check can close that last instant without a
     ledger lock, which Beancount does not have.
8. **On any failure in 6 or 7 other than a conflict** (the owned file's
   bytes or metadata changed after the exchange: step 7 leaves it in place and
   exits 4, and this step does not run), restore the previous content — only if the
   file still holds exactly what step 5 wrote, with the metadata it was given — exit 6, and mark nothing
   applied. A row is `applied` only after step 7 passes.
   The restore is the checked exchange back, followed by an `fsync` of the
   owned file's directory before the pre-image is recorded or the journal
   removed, so a power loss cannot bring the rejected entries back without a
   journal to recover them. Afterwards the pre-image path
   holds the rejected batch, and staging records it as such (`preimages.kind
   = rejected`, with that content's hash), so it is kept like any other
   displaced version but is not mistaken for a displaced save.

Autobook checks the sum itself because Beancount's check is tolerant: it
infers a tolerance of half the last printed digit, so two-decimal postings off
by half a cent load without error (verified: `10.00` against `-9.995` passes).
S2 and FX will extend step 3 and the read-back to units, costs and prices,
under the rules of §18.

A ledger that already has errors can still be booked into; only a *new* error
rolls a batch back.

#### 10.4 Idempotency

Two stores, ledger and staging, with no shared transaction. A crash between
"file replaced" and "marked applied" leaves them disagreeing. Two things settle
it.

**The proposal ID** in the ledger: before each batch the reader finds created
rows by ID and drops them, so nothing is created twice.

**The batch journal.** Finding a batch's IDs in the ledger proves the entries are present, not that
the batch passed its checks. So the writer keeps a **batch journal** beside the
staging store. It holds everything steps 6 and 7 compare against: the
operation (`apply` or `undo`, §10.5), the batch and its proposal IDs, the SHA-256 of every loaded file from step 1, the SHA-256 of
the owned file after the replace, the owned file's previous content, the path
of the temporary file (which holds the swapped-out content after the exchange),
the errors the first load reported, the first load's balance of every
account, and the owned file's mode, owner and group as last checked before
the exchange, and a copy of **every check input `apply-in` carries** (§4.4:
approval baselines, claims, holds, gate and trade-screen inputs), so
recovery checks against what apply checked, not against a configuration
changed since. It is removed only after staging is
updated.

**Durability.** A journal that can be lost while the exchange survives is no
journal, and a half-written journal blocks every command without telling
recovery anything. The order is: write the journal to a scratch name
(`.journal-tmp-<ULID>`) and `fsync` it, rename it to its final name and
`fsync` its directory, so the final name only ever holds a complete journal
(a scratch journal left by a crash is removed: no exchange follows before the
rename);
write the rendered content to a scratch file (`.autobook-tmp-<ULID>`) and
`fsync` it; rename it to its final pre-image name, which the journal records,
and `fsync` the owned file's directory — so the final name only ever holds the
complete rendered content; then mark the journal **published** (rewritten
under a scratch name and renamed, like the journal itself), so recovery knows
the pre-image must exist from here on; exchange; `fsync` the owned file's directory again.
An exchange back is made durable the same way — the directory is `fsync`ed
before the pre-image is recorded or the journal removed.

**File modes.** The exchange puts the scratch file's inode at the owned path,
so its metadata becomes the ledger's. The scratch file is created with
`O_CREAT | O_EXCL | O_NOFOLLOW` and mode `0600`, then `fchmod`ed to the owned
file's current mode, so the process umask never decides who can read the
ledger. It is also given the owned file's group with `fchown` (the user must
be a member of it; otherwise the writer refuses, exit 4), since a setgid
directory or the user's primary group could otherwise hand a `0640` ledger to
the wrong group. Before the exchange the writer checks, with `fstat` on both
open files, that the scratch file has the owned file's mode, owner and group;
the owned file must belong to the running user. An owned file with a POSIX ACL or other
extended attributes is refused (exit 4) rather than silently stripped of them.
The scratch file is checked too, before its mode is widened: a default ACL on
the ledger's directory is inherited by new files, and `fchmod` would then make
its named-user and named-group entries effective while `fstat` still shows the
expected mode. If the scratch file carries any ACL or extended attribute, the
writer removes it and refuses (exit 4); it never exchanges such a file in.
The journal, which holds the previous content, and the staging store are
created `0600` in a directory of mode `0700`. A pre-image keeps the mode of
the inode it is, the owned file's old one. `autobook init` creates the owned
file `0600`.
A scratch file left by a crash holds only content Autobook rendered and never
reached the ledger, so recovery removes it. The journal's removal is likewise followed by an `fsync` of its
directory, after staging has committed.

Every `propose`, `apply` and `undo` first looks for a journal, under the
writer lock (for `apply`, after only the review file's first check, §12,
which opens and inspects the file and nothing else; a refusal there leaves
any journal for the next run that takes the lock) — `propose` too, so that it never classifies against a batch that
was written but not yet validated. `propose` does not recover a journal
itself: it refuses with exit code 4 until `apply` or `undo` has. So does a
`decide` that would record a decision, before it parses the review file: the
journal's batch is re-checked against `approved_account`, `approved_splits` and `matched_entry` in
staging, and a decision recorded in between would change what that batch is
checked against. `apply` and `undo` recover as follows:

- **Staging already records the batch as committed.** The staging transaction
  that marks the rows `applied` (or, for an undo, `pending`) also records the
  journal's **operation ID** as committed (`operations.committed_ts`). Each
  apply or undo attempt has its own ID, written in its journal, so an earlier
  undo of the same batch is never mistaken for this one. A crash
  after that commit and before the journal is removed leaves a journal for a
  finished operation. Recovery checks staging first: if the operation is
  committed, it only finishes the cleanup — removes the journal and `fsync`s
  its directory — and never validates or rolls back again. The pre-image is
  recorded (`preimages`, with the hash the swap check saw) **in that same
  commit transaction**, never after it, so a save through an editor's handle
  to the displaced file after the commit is caught by the next pre-image
  check rather than recorded as the baseline. The cases below apply only to a batch staging
  does not record as committed.

- The owned file has the journal's *before* hash: either the exchange never
  happened, or the batch was exchanged back after a failed check. The owned
  file's directory is `fsync`ed first, since an exchange back may not yet be
  durable if the crash came right after it. Before the
  journal is discarded, the file at the journal's pre-image path is checked.
  If it is missing and the journal is not yet marked *published*, the crash
  came while the scratch file was being prepared and there is nothing to
  keep. If it is missing although the journal is *published*, a version
  Autobook was keeping is gone: the journal is kept and the run exits with
  code 4, as for any missing pre-image. If it exists, it is checked: if it holds exactly the content the batch rendered (the
  journal's *after* hash) **and** still has the mode, owner, group and ACL
  state the writer gave it, it is recorded in staging (`kind = rejected`). If
  it holds anything else, or its metadata changed, an editor saved into it or
  the user changed its permissions: Autobook records nothing,
  keeps the journal and the file, and exits with code 4 for the user to
  resolve. It is never deleted. Then the batch is applied from the start.
- It has the *after* hash: the batch was written and never validated. First
  the swapped-out file at the journal's temporary path is checked. If it is
  **missing**, recovery can neither hash it nor exchange back: Autobook keeps
  the journal, marks nothing applied and exits with code 4, naming the missing
  path, as for any missing pre-image (§10.6). If it is
  not the owned file's previous content, or its mode, owner, group or ACL
  differs from what the journal recorded at the last check (the journal holds
  that metadata), a save or a permission change got in just before the
  exchange: Autobook exchanges back, so the saved edit is at the owned path
  again, marks nothing applied and exits with code 4. Before that exchange
  back, the **live file's** metadata is checked too: if the file now at the
  owned path no longer has the metadata the writer gave it (the user changed
  its permissions after the crash), Autobook does not exchange, keeps every
  file and the journal, and exits with code 4 for the user to resolve; the
  exchange back is itself checked as always (§10.6). Only if it is the
  previous content do steps 6 and 7 run — for an undo, its own checks
  (§10.5) —, against the journal's baseline and not against the ledger as
  it stands: the other files' hashes, the errors and the balances are the
  journal's. If they pass, the owned file's directory is `fsync`ed first —
  the exchange may not yet be durable if the crash came right after it — and
  only then are the rows marked applied (or, for an undo, returned to
  `pending`). If the owned file's metadata changed since the exchange (a
  permission edit), that is a conflict as in step 7: the file is left as it
  is, the journal kept, exit 4. Otherwise, if they fail — also
  because another ledger file changed in the meantime, so that the batch can
  no longer be validated — the previous content is restored (exit 6) and the
  batch can be applied again; the restore is the checked exchange back, which
  only runs while the owned file still has the rendered bytes and metadata.
- It has neither: someone changed the file since. Autobook touches nothing,
  marks nothing applied and exits with code 4; `autobook status` shows the
  interrupted batch for the user to resolve.

**Resolving a conflict by hand.** `autobook resolve BATCH --keep-current`,
attended and under the writer lock, is the one way to clear a journal while
keeping the user's version of the owned file. It records every version it
holds as a pre-image (`kind = conflict`), leaves the owned file as it is, and
treats nothing as validated because its proposal ID is present. It branches
on the journal's operation. **For an apply**, each of the batch's rows is
checked against the ledger as it stands as the read-back would, with the
approval evidence and check inputs the journal held, which staging keeps
with the row until it is applied or rejected, and under the current rules
(a changed trade recognition, a correction hold or a changed gate result
invalidates the approval). Rows are marked `applied` only if, in addition,
the batch assertions hold against the ledger as it stands: no load error
that the journal's first load did not report, every kept pre-image
unchanged, and, from S2, the position assertions. If they fail, every row of
the batch becomes `unverified`. A row that does not pass becomes
**`unverified`**: its entry is present but not validated, the difference is
listed, and its revision is incremented so no old review can book it. Step 2
of apply never drops an `unverified` row on its ID's presence. It keeps its
claim and is a hard hold (§8.2) until a later `resolve` validates it, or
`--reject ID` records it `rejected` (a new revision; its entry, where there
is one, is left as the user's and never removed by a later undo), never
creating a second entry (§11.2, *A rejected row*). `--reject ID` is the one
way to give up an `unverified` row's claim: no review file rejects a row.
`--reject ID` rejects every unresolved row that
`resolve` decides together with ID, never one alone, each with a new revision,
so a staging-only `a` saved for one of them in a review can never become a
write approval (for an S2 trade group, §18.2, the group's unresolved rows);
the rows become `rejected`, their claims released, any entries left as the
user's. Rows that hold each other, and a trade with its settlement rows, are
resolved together, never one alone: the holds between them are lifted for
that check (their position assertions run on the proposed result), and none
is committed unless all pass. **For an undo**, only **created** rows
are checked: one whose removal is verified (its ID and its rendered
fingerprint both absent; where an edited copy cannot be ruled out, the user
confirms) returns to `pending` as a successful undo would, one still present
keeps its pre-undo status and claim, and is listed; an S1 trade create's
undo repeats its attended dependency check (§18.1) on the current ledger. A
**matched** row's entry was never Autobook's to remove: it goes through the
staging-only undo path whenever the created part of the undo is accepted. A
result that would split rows that must move together leaves the operation
uncommitted, with its journal intact.

**What the recovery specification must settle** (with the writer, §16): the
field list of the journal and of the evidence kept on `unverified` rows; how
retries leave out the batch's own and sibling writes (unique resolution,
the fingerprint after a reapproval, rejected siblings counting again); the
commit set of a joint resolution; how a staging-only reapproval of an
`unverified` row (§18.1) replaces its evidence and which destination then
governs; the footprints a hard hold covers when a write or a match is
edited or can no longer be located; and the graduation tests for each.

`resolve` is crash-safe like a write: its row updates, the pre-image records
and the journal's operation marked committed (`operations.committed_ts`) are
one staging transaction, and only after it commits is the journal removed. A
crash in between leaves a journal whose operation is committed, which the next
run only cleans up. Then the journal is removed and its
directory `fsync`ed. `--dry-run` lists what it would do.

A row is therefore never `applied` without having passed the read-back and the
assertions, also after a crash.

Because the ID is in the ledger, an entry the user later corrected is still
recognisably Autobook's. For open statements, `autobook status` lists
Autobook entries that differ from what staging recorded, and proposal IDs
that staging holds as applied but the ledger no longer contains; for
completed ones, staging holds nothing to compare, and the bookmark check
(§11.3) reports any change in the reconciled period. All are reports, never
writes: a missing entry is not silently created again.

#### 10.5 Undo

Undo removes an entry only if its `autobook-id` is the proposal ID of a staged
row with disposition `create` or `create_split` in that batch, `resolve
--reject` has not left it to the user (such an entry is relinquished: never
removed by undo, recovery or undo resolution, also once its row is `pending`
again, §11.2), **and**
the entry is in the owned file; all are asserted first. It removes exactly that
entry's lines, under the writer lock, through the same journal, compare-and-replace and restore-on-failure as apply. An
entry the user edited is still removed, with its differences listed before
confirmation. Undo of a matched row changes staging only. On success the
batch's rows **actually undone** return to `pending` and their
`applied_entry` is cleared (a relinquished `rejected` row keeps its status
and revision, live and in recovery), and
each row's `revision` is incremented in the same transaction (also when
recovery completes an undo), so the saved review file the batch was applied
from no longer passes the review check and cannot book the rows again. A
matched row also releases its claim: its `matched_entry` is cleared, so the
row is searched again on the next `propose` and no longer blocks undo of the
batch that created the entry.

**Only open statements can be undone.** Undo works from staging, and a
completed statement's rows are gone (§11.2): undo refuses (exit 4) a batch
any of whose rows is no longer staged, and names the statements that
completed. Once a statement is reconciled, the user corrects the ledger by
hand; the bookmark check reports the change (§11.3).

**Undo has its own read-back.** The journal records the operation (`apply` or
`undo`), and for an undo the entries it removes. After the exchange, and in
recovery when the owned file has the journal's *after* hash, an undo is
validated by its own checks, never apply's:

- none of the removed proposal IDs appears in the ledger any more;
- the load reports no error the first load did not report;
- the owned file is the previous content with exactly the removed spans taken
  out, and no other file changed;
- the balance of every account the removed entries posted to moved by exactly
  minus those postings, and no other account's balance moved;
- every kept pre-image still has its recorded hash;
- last, immediately before staging is updated, the live ledger files and the
  include set are re-hashed against the read-back snapshot, as for apply
  (§10.3 step 7), in a live undo and in a recovered one alike.

If they pass, the rows return to `pending`; otherwise the previous content is
restored (exit 6) and each row keeps its **pre-undo** status and claim
(`applied`, or `unverified` for a write never validated), in a live undo
and in recovery alike. Recovery of an undo never marks
a row applied.

**A dependent match blocks undo.** The second side of a transfer may match the
entry a first side created in an earlier batch (§8.2). Removing that entry
would leave the matching row recorded as `applied` with no entry behind it. So
undo refuses (exit 4) while any row outside the batch that is `pending`,
`approved`, `unverified` or `applied` has a `matched_entry` equal to the proposal ID of an
entry the undo would remove, and names those rows. The user first makes each
of them give up the entry:

- an `applied` one is undone; undoing a matched row changes staging only;
- a `pending` or `approved` one is marked `s` (§11.2), and an `m` that the review
  shows under it is cleared, since no row takes both;
- a no-create row of a single-currency source takes no `s` (§7). Only the user's
  `m` matches such a row, so a `pending` one holds no entry. An `approved` one
  gives its entry up when its `m` is cleared, which withdraws the approval.
  Where the ledger holds an identical entry, a review shows no `m` to clear: it
  keeps the match, says so in a comment, and approves it again when it is saved
  as written. The user first removes that copy from the ledger, not the entry
  Autobook wrote, and takes a new review, which marks the `m`. A review that
  shows the row with neither an `m` nor that comment withdraws the match when it
  is saved as written;
- an `unverified` one is rejected with `resolve --reject` (§10.4).

The undo then runs before the next `propose`, which searches for the `pending`,
`skipped` and `rejected` rows again (§11.2) and would find the same entry.

#### 10.6 No ledger lock; one writer lock

Beancount has no lock, so nothing stops an editor or Fava from changing a
file. The guards are compare-before-write on every ledger
file (the same check Fava's editor makes before saving), a single checked
atomic exchange (below) so no reader sees a half-written file, and the read-back with the
previous content kept. Fava does not always notice the change (measured in B0,
`tests/ledger/test_fava.py`): it reloads only when a watched path's mtime exceeds
the highest it has seen, and its default watcher is a background thread. Until it
reloads, a Fava write to the owned file (an entry inserted before a marker, a
document attached by metadata) uses line numbers from the old content, and a
Fava write that read the file before the exchange (a source save, an append)
can rewrite it afterwards with the old content plus its change. Only the
read-back after the exchange can catch the latter; the writer dates the
replacement after every ledger file, as a best effort for the former. An editor
holding unsaved changes to the owned file is not covered; see *Risks*.

Two Autobook runs are a different matter: both could pass the compare before
either exchanges, and the second would overwrite the first. So `propose`,
`apply`, `undo` and `decide` take Autobook's own **writer lock** — `propose`
because its match search and staging of claims must not interleave with
another run's — (an advisory lock on a
file in the store's state directory, §11, never in the ledger's directory) before they
parse the review file, record any decision or read the ledger, and hold it until staging is updated. A run that cannot take it writes
nothing and exits with code 4. The lock binds Autobook only; editors and
Fava do not know it.

**The swap.** A re-hash followed by a plain rename leaves a window: a save by
an editor or Fava between the last hash and the rename would be overwritten by
content rendered from the older snapshot, and the read-back could not tell.
So the owned file is not renamed over; it is **exchanged** with the temporary
file in one atomic step (`renameat2` with `RENAME_EXCHANGE`, Linux). After the
exchange the temporary path holds exactly what was at the owned path an
instant before. Autobook hashes it, and `fstat`s it: its mode, owner and
group, and the absence of an ACL or extended attribute, must still be what
the scratch file was given. If the user changed the owned file's permissions
after the last check, the exchange would publish the older ones, so a
metadata mismatch is handled like a content mismatch. If it is not the content the batch was
rendered from, or its metadata differs, a save or a permission change got in: Autobook exchanges back, so the saved edit is at
the owned path again, writes nothing and exits with code 4. Nothing is lost in
either order.

An editor may still hold the old file open and write to it after the exchange;
that write lands in the swapped-out file. So the swapped-out file is **never
deleted** and never renamed after the exchange. The temporary file gets its
final name before the exchange, once its content is complete (see
*Durability*): `.autobook-preimage-<batch>-<ULID>` beside the owned file, unique
to that apply or undo, and named in the journal. After the exchange that file is
the pre-image, at the path the journal already records, so a crash at any
point leaves recovery a path that exists. Before the journal is removed, the
pre-image's path, batch and the hash it had when swapped out are recorded in
staging (`preimages`); recovery repeats that step if it was interrupted. It never
leaves the owned file's file system: a move across file systems would be a
copy, which detaches an editor's open file and makes its later saves
invisible. `autobook status` re-hashes every kept pre-image and reports one whose
content changed since, because that is a save the owned file does not contain.
Every `propose`, `apply` and `undo` re-hashes the kept pre-images before it
reads the ledger — `propose` too, because a ledger missing a displaced save is
incomplete history to classify against — again in step 5's compare and again as step 7's last check, and refuses (exit 4) while one has changed, so no batch is booked
against an owned file that is missing a displaced save. Autobook never deletes
a pre-image and has no command that does. The user deletes them by hand, once
no program still has the old file open; `autobook status` lists them with their
size and age. A recorded pre-image that is missing blocks writing like a changed
one, because a deleted file and a lost file look the same. After deleting one,
the user runs `autobook forget PATH`: it takes the writer lock, refuses while
the file still exists, and removes only the staging record.

**A displaced version is never deleted.** Exchanging back is itself checked:
what the second exchange swaps out must be exactly the content the batch
rendered, with the mode, owner, group and ACL state the first exchange left
(a permission change in between is not silently undone). If it is not, the
file was saved or its permissions changed in between, and Autobook stops
resolving: it keeps every version it holds as a file beside the journal, writes
nothing further, marks nothing applied, and exits with code 4, naming the
files. `autobook status` shows the conflict until the user resolves it. The
same holds for recovery. This ends the chain of "what if it was saved again"
cases: Autobook may refuse, but it never discards a saved version.

Editing the owned file while `apply` or `undo` runs is therefore not supported
but is safe: the worst outcome is a refusal and a conflict to resolve by hand.

**Autobook's own files never match an include.** Scratch files
(`.autobook-tmp-…`) and pre-images (`.autobook-preimage-…`) sit beside the
owned file, and Beancount's glob expansion can match dotfiles, so an
`include "owned/*"` would pick them up: the include set would change under
Autobook's own write, and a kept pre-image would be loaded as a second copy of
the ledger. The preflight tests every include pattern against those two name
patterns in the owned file's directory and refuses (exit 4) a ledger where
either could match; `autobook init` says so when it prints the `include`
line.

**The owned path must be a regular file, not a symbolic link.** The reader
would follow a link and hash its target, while the exchange swaps the link
itself, so the file compared would not be the file exchanged. `init` and the
preflight of every write refuse (exit 4) an owned path that is a symlink or
not a regular file (checked with `lstat`), and it is checked again with the
re-hash immediately before the exchange; the exchange is made relative to a
directory descriptor opened on the owned file's real directory.

The writer requires a file system that supports the exchange. Where it is not
available, `apply` refuses with exit code 4 instead of falling back to a plain
rename.

### 11. Staging

**The ledger leads; staging is working state.** The ledger is the record of
what happened to the user's money. Staging holds only what is still being
worked on: statements that are **open**, their lines and proposals, the
decisions made on them, and the bookkeeping of writes in flight. When a
statement **completes** (§11.2), Autobook writes the account's **bookmark** into the
ledger (§11.3) and removes the statement's rows from staging. No log of them
is kept. Anything Autobook needs to know about a completed statement it reads
from the ledger, the bookmark included.

Two kinds of state outlast a statement in staging, and nothing else does:

- the **source holds** (`correction_holds`) and the **clearing-account
  registry** (`clearing_accounts`), which describe sources, not statements;
- **aggregate measurements** (`measurements`): counts per method and version
  that shadow mode and the thresholds need (§9). They carry no line, amount,
  memo or account name.

The batch journal and kept pre-images (§10.4) are files, and live until
their own rules clear them.

#### 11.1 The store

SQLite under `$XDG_DATA_HOME` by default; a PostgreSQL URI as an option. The
writer lock and the batch journal live in a local directory **keyed by the
staging store's identity**, not by the configuration: a UUID that `init`
writes into the store, together with the **absolute path of the one state
directory** for that store (`init` creates it under its own
`$XDG_STATE_HOME/autobook/<store-UUID>/`, mode `0700`). Every client reads
that path from the store, never from its own environment, so a scheduled run
and an interactive run with different state homes take the same lock and see
the same journal; a client that cannot use the directory, or does not own it,
is refused (exit 2). They are files, not rows, so they bind only the clients
of one machine. A PostgreSQL store is therefore supported for **one machine only**:
Autobook records the host that created the store and refuses (exit 2) a run
from another host. Sharing one ledger and one store between machines would
need a lock and a journal every client sees; it is not designed here (see
*Open questions*).

**One store per owned file.** `autobook init` writes the store's UUID into the
owned file's header as a comment (`; autobook-store: <UUID>`). Every run
checks it against the store it opened and refuses (exit 2) a mismatch, so a
second configuration that points another store at the same owned file cannot
take a different lock on it.

**Losing the store.** The ledger leads and holds the bookmarks, so a lost store
loses only work in progress, the source holds and the measurements, never a
booking or a bookmark. `autobook init --rebuild` creates a new store for the
same owned file:

- it refuses while a batch journal of the old store exists, until `apply`,
  `undo` or `resolve` has recovered it from the journal alone (the journal
  holds every check input, §10.4); a batch that passes stays in the ledger,
  one that fails is restored;
- it records every `.autobook-preimage-*` file beside the owned file as a kept
  pre-image, so `status` keeps watching them;
- it rewrites the owned file's `; autobook-store:` header line, the only
  change it makes to the ledger;
- it reports that source holds cannot be restored. A hold is a precaution the
  checks also cover: a bank correction the ledger does not reflect leaves the
  next statement's closing balance unasserted, so the statement cannot
  complete.

Statements that were open are handed over again. Their lines find the entries
Autobook already created as their matches, so nothing is booked twice; the
bookmarks are read from the ledger as before. Shadow mode measures again from
the start. Backing up the store is the owner's choice and is not needed for
the ledger to stay correct.

```
statements(                                    -- open statements, and rejected files (below)
  checksum,                                    -- PK; of the OFX file
  source_account, producer,                    -- producer string from the driver, or NULL
  original_checksum,                           -- of the original statement, from the driver, or NULL
                                               -- (§4.1, §5); indexed, not unique: a rejected
                                               -- re-conversion records it too. Like the producer,
                                               -- set by the handover that last decided the row:
                                               -- a rejected file admitted on a later handover
                                               -- keeps only what came with that handover
  period_start, period_end,                    -- DTSTART, DTEND as dates
  periodless,                                  -- whether the source was periodless when it was
                                               -- admitted (§4.5, §5; the version gate, §9.3)
  coverage_start,                              -- the first day it covers: period_start, or the
                                               -- day after the bookmark where the statement
                                               -- straddles it (§11.3), or for a later periodless
                                               -- one the day after its predecessor's closing date (§5)
  opening_balance, closing_balance,            -- integer cents; the opening is derived by
                                               -- chaining (§5): from the previous open statement
                                               -- or the bookmark, NULL without either;
                                               -- the closing NULL if the file states none
  balance_currency,                            -- the stated balances' currency
  closing_balance_date,                        -- the closing balance's as-of date (OFX
                                               -- LEDGERBAL DTASOF), which may differ from period_end
  ofx_identity,                                -- the qualified OFX account identity admitted
                                               -- (§4.5); a remap to another one is refused (§7)
  statement_currency,                          -- the statement's declared currency (CURDEF),
                                               -- kept also for a statement with no lines or
                                               -- balances; the FX-leg gate reads it (§7)
  status, reason, admitted_ts,                 -- admitted|completing|rejected; an admitted statement
                                               -- is open until it completes; completing while its
                                               -- bookmark is written; then removed (§11.2)
  balance_check,                               -- admitted only: passed | not_possible (§5,
                                               -- *Recording the check*); updated by every recheck
  balance_check_reason,                        -- not_possible: no_closing_balance |
                                               -- undated_balance | no_predecessor | uncovered_day
  balance_anchor,                              -- passed: the checksum of the open statement whose
                                               -- closing balance was the opening, or 'bookmark';
                                               -- else NULL
  assertion,                                   -- the last committed apply or recovery that reached
                                               -- this statement's closing balance (§10.3 step 7):
                                               -- deferred, with its reason; asserted is never
                                               -- stored, since the statement then completes
  assertion_reason,                            -- deferred: the first reason in step 7's order
                                               -- (§10.3 step 7, *Recording the assertion*)
  assertion_batch                              -- the batch that recorded the assertion
)

proposals(                                     -- lines of open statements only
  source_account, line_key,                    -- PK; bank ID, or (checksum, ordinal)
  statement_checksum,
  proposal_id,                                 -- AB- + ULID
  post_date,                                   -- the booking date (DTPOSTED): the entry's date
  value_date,                                  -- the value date (§4.6 rule 9), or NULL
  amount, currency,                            -- amount in integer cents
  name, raw_memo, normalised_memo,             -- name: the OFX NAME, kept for the overlap
                                               -- tuple (§5)
  disposition, queue_reason,
  proposed_account, confidence, method,        -- rule | knn | llm | previous_split (an offer,
                                               -- §12) | user_split (typed in the review file)
  approved_account,                            -- create only: the destination as saved by `decide`
                                               -- (possibly edited); what apply books and recovery re-checks
  proposed_splits,                             -- every proposed posting, account and cents, for a split and for
                                               -- any row the FX-leg gate excluded (§7 counts it as a counterpart)
  approved_splits,                             -- create_split only: the postings as saved by `decide`
                                               -- (accounts possibly edited); what apply books
  rule_id,
  matched_entry,                               -- match_existing: the candidate found at proposal, its
                                               -- autobook-id if it has one, else its content hash
  match_source,                                -- search | chosen (a trade-screen choice, §18.1,
                                               -- a §7 FX confirmation or a multi-currency match)
  revision,                                    -- incremented on every re-proposal of the row
  status,                                      -- pending|approved|skipped|rejected|applied|unverified
                                               -- unverified: its entry is present but failed `resolve`
                                               -- skipped: `s` in the review file; releases the
                                               -- row's claim, and the row returns as `?` next time
  applied_entry,                               -- set only after read-back and assertions pass:
                                               -- created: the row's proposal ID; matched: = matched_entry
  applied_hash,                                -- the entry's review fingerprint as validated; later checks
                                               -- tell an unchanged entry from an edited one (§8.2, §18.1)
  batch, human_correction,
  classifier_version, normaliser_version, ts
)

correction_holds(
  hold_id,                                     -- PK; a source hold (§5)
  kind,                                        -- cash_correction | balance_conflict (a failed
                                               -- recheck or a conflicting closing balance)
  balance_checksums,                           -- balance_conflict: the statements whose two
                                               -- balances disagree (the raising file's own where
                                               -- it is one of them); else NULL
  ofx_identity, checksum, ts                   -- the identity as carried and the file that raised it;
                                               -- no clearing path in v1 and S1. The full shape
                                               -- (bindings, attribution, re-exports) is the
                                               -- corrections specification's (open question)
)

clearing_accounts(
  account,                                     -- PK; every clearing account ever configured (§7)
  source_account, currency, state              -- its settlement source and currency (both fixed); active | retired
)

measurements(                                  -- aggregate only; outlast statements (§9)
  method, band, version_tuple,                 -- PK
  proposed, approved_unchanged, corrected      -- counts
)

transfers_pending(
  counterpart_account, amount, currency,
  window_start, window_end,
  proposal_id
)

statement_lines(
  statement_checksum, ordinal,                 -- PK; every line of every open statement
  source_account, line_key,                    -- the proposal it is, also when an earlier
                                               -- statement staged it (overlap)
  name, raw_memo                               -- what this statement says where it differs from
                                               -- the proposal's (a bank-supplied ID repeated
                                               -- with another memo, §5); else NULL
)

reviews(
  review_id,                                   -- PK; ULID in the review file's header
  version_tuple, row_revisions, ts,            -- the tuple and each listed row's revision when written
  gate_results,                                -- per row and leg: account, currency and the FX-leg gate
                                               -- result shown (§7), so a warning shown for one
                                               -- destination never authorises another
  baselines                                    -- per row, every approval baseline the review showed
                                               -- (§18.1: exact-match, settlement evidence,
                                               -- amount-independent transfer screen); kept on the
                                               -- row while it is unverified, for resolve retries
)

operations(
  operation_id,                                -- PK; a ULID per apply or undo attempt, also in its journal
  batch, operation,                            -- apply | undo; a batch applied, undone and applied
                                               -- again has three operations
  committed_ts                                 -- set in the same transaction that marks the rows;
                                               -- a journal whose operation is committed is only cleaned up
)

preimages(
  path,                                        -- PK; unique per apply or undo
  batch, operation,                            -- apply | undo
  kind,                                        -- before (the previous content) | rejected (a
                                               -- batch that failed and was exchanged back)
  sha256, kept_ts                              -- hash of the content now at the path
)
```

Proposal 0002 adds the document columns, on `proposals`; a document link of a
completed statement survives only as the `autobook-doc` metadata on the entry
Autobook created. Staging is the seam between classification and writing, and
the only component with a view across accounts while statements are open,
which is why correlation lives there. It is not the audit trail: the ledger
is, together with the user's own version control of it.

**Rejected files.** A rejected statement's row is kept so that the driver and
`autobook status` can report it and so that §5's original-checksum guard and
holds can name it. It is removed when the account's bookmark passes the last
day it covers, or when the same checksum is admitted. Rejection is never
remembered as a reason to skip a file: a rejected file is checked again from
the start whenever it is handed over (§5).

#### 11.2 A statement's life cycle

A statement account is one whose bookings are evidenced by bank statements: a
bank account, a card, a settlement account. **Every posting in a statement
account is evidenced by a line of a bank statement.** The user may write an
entry into a statement account by hand, but it is a booking the bank will
show: it waits for the line that evidences it, and until it has one the
account cannot be reconciled past it (step 7's `unevidenced` deferral,
§10.3). **Cash accounts** (configured as such, §4.5) have no statements.
Money reaches them from a bank line — a cash withdrawal, booked from the bank
side as a transfer — and leaves them through entries the user writes. Autobook
never matches, reconciles or bookmarks a cash account; it only books into one
as the other side of a statement line.

A statement is:

1. **admitted** (§5) and **open**: its lines are staged, proposed, reviewed
   and booked or matched across as many runs as it takes;
2. **completed** when, after a committed apply or recovery,
   - every line of it is **accounted for**: `applied`, created or matched.
     Any other line keeps the statement open — queued, `skipped`, `rejected`
     and `out_of_scope` alike — because the bank shows a movement the ledger
     does not yet account for. So no mark in the review file rejects a line
     (§12): a line the user will not book as proposed is marked `s`, the user
     books it by hand, and the next `propose` returns the row to the review
     and finds that entry. An `out_of_scope` line (an FX leg, say) the user
     books by hand too. For such a line, and for a `rejected` one (*A rejected
     row*, below), every later `propose` searches again for its
     `match_existing` candidate (§8.2) and, on finding exactly one, proposes
     the row again with a new revision. That entry is then the row's match,
     unless §7 or §18.1 leaves the match to the user, as on a row that is
     `out_of_scope` or that the FX-leg gate holds back and on a line of a
     multi-currency source: there the entry is only **offered**, and the row
     holds no match until the user marks the entry `m`; and
   - every posting in the account and currency dated after the bookmark and
     on or before its closing date is **evidenced** (step 7, §10.3): its entry
     was created or matched by a line of this account, or it is a counterpart
     posting that Autobook created from another statement account's line. The
     balance alone is never enough: two invented entries that cancel leave it
     unchanged, and each is reported as unevidenced; and
   - its closing balance is **asserted** by step 7 (§10.3), not deferred.
     A statement without a closing balance, or whose closing balance cannot be
     asserted on its own, completes together with the next open statement of
     the account whose closing balance is asserted over its days: that balance
     is cumulative, so it confirms where the earlier statement ended;
3. **bookmarked and removed**: Autobook appends the bookmark directive
   (§11.3) to the owned file, through the same journal, compare, exchange and
   read-back as a batch (§10.3, §10.4); once the read-back finds it, the
   statement's row, its `statement_lines`, and every proposal of the account
   and currency dated on or before the new bookmark are deleted in one
   staging transaction. Until then the statement is recorded as
   `completing`, and every later run that takes the writer lock finishes the
   step first. The directive carries the completing statement's checksum, so
   a run that finds it already in the ledger (a crash after the exchange)
   only removes the rows; it never writes a second one. A line that a later open statement shares with
   it (overlap, §5) is dated on or before the bookmark and goes with it; the
   later statement now straddles the bookmark (§11.3).

**A rejected row.** Only `autobook resolve --reject` makes a row `rejected`
(§10.4). It gives up the row's claim and leaves the line to the user, and
**Autobook never creates that line again**, whatever has become of its entry.
The entry may still be in the ledger, with its `autobook-id` or without; it may
have been deleted, or never have reached the file the user kept; and a row
that had only matched an entry, now lost or not, never wrote one. Autobook
cannot always tell these cases apart, and a create beside an entry that is
still there would book the line twice. Where no entry is left, the user books
the line by hand.

While a row is `rejected` it is in no review, whatever its candidates and its
source account. The search above brings it back. Where `propose` finds exactly
one candidate, the entry that was left or one the user has booked by hand
since, the row is `pending` again with a new revision, that entry its match or
only offered to it (above), and the next review shows it for the user to
confirm, as on any other row of its account. Where `propose` finds none or
several, the row stays `rejected` until the user has booked the line, or
changed the ledger so that one candidate is left.

Two bars outlast the return. Autobook still never creates the line: where the
row holds no match, or loses it again, the line is the user's to book. And undo
still never removes an entry that `resolve --reject` left to the user, although
its row is no longer `rejected` (§10.5). How staging, the review file and undo
hold these bars is specified with `resolve --reject` itself (#38; the
review-file and the recovery specification, *Open questions*). (A review file
could once reject a row; the rows it rejected become `skipped` once, when the
store is upgraded.)

Statements of one account complete **in date order**: a statement completes
only once every earlier one has, since the bookmark it would set is only
meaningful if every day before it is reconciled. Later statements may be
admitted, reviewed and booked while an earlier one is open.

A statement that cannot complete is reported by `autobook status` with the
reason step 7 recorded, and the driver notifies. It does not stop other
accounts, and it does not stop later statements of the same account from
being booked; it stops the account's bookmark, and with it the ledger's.

#### 11.3 Bookmarks

**An account's bookmark** says: this statement account, in this currency, is
reconciled with the bank through the end of `through_date`. The ledger's
balance on that day, less the in-transit postings recorded with it, equals the
bank's, and every posting in the account up to that day is evidenced by a
statement line.

**It is in the ledger.** Autobook appends it to the owned file when a
statement completes (§11.2), one directive per account and currency:

```beancount
2026-03-31 custom "autobook-reconciled" Aktiva:Bank:Girokonto 1234.56 EUR
  autobook-ledger-balance: 1284.56 EUR
  autobook-in-transit: "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKD"
  autobook-statement: "<sha256 of the completing OFX file>"
```

The date is `through_date`; the values are the account and the bank's
end-of-day balance (`bank_balance`); `autobook-ledger-balance` is the ledger's
balance then (`ledger_balance`), which differs from the bank's by the
in-transit postings; `autobook-in-transit` lists their canonical identities
(§8.2), separated by spaces, and is absent when there are none. Amounts are
printed with exactly two decimals from integer cents.

- **The newest valid directive is the bookmark.** The reader collects every
  `autobook-reconciled` directive, in any ledger file, and for each account
  and currency takes the one with the latest date. Beancount checks nothing
  about the account in a `custom` directive — not that it exists, is open or
  allows the currency (verified in B0, `tests/ledger/test_custom_bookmark.py`)
  — so the reader validates each one: the account is a configured statement
  account open on that date whose `open` allows the currency, both amounts
  are whole cents in that currency, and the metadata is present and well
  formed. An invalid directive, or two different ones for the same account,
  currency and latest date, is reported by `status` and **does not count**;
  the account falls back to its previous valid bookmark, which only means
  more is checked, never less.
- **The user may edit or delete it**: it is the user's ledger. A deleted one
  moves the bookmark back to the previous directive; one moved forward by hand
  is believed, and the check below reports a balance that disagrees. Undo
  never removes one.

- **It stands in for the removed statements.** Wherever §5 and §10.3 step 7
  look for admitted statements, the bookmark counts as one that **covers and
  carries** every day up to `through_date` in its currency and states the
  end-of-day closing balance `bank_balance` on that day, with no lines. So it
  anchors the balance check of the next statement (*chaining*, §5), closes
  every gap before it, and needs no lines to be compared, since none of its
  days is staged any more.
- **Nothing on or before it is matched again.** An entry dated on or before
  an account's bookmark is never a new `match_existing` candidate in that
  account (§8.2): every posting there is already evidenced. A claim a line of
  a still-open statement made before the bookmark moved (an in-transit
  posting, recorded in `autobook-in-transit`) stands until that line's
  statement completes. A counterpart posting recorded there that no line of
  this account has matched yet stays a candidate for this account's lines
  after the bookmark until one does; `autobook status` reports one still
  unmatched once the match window after its date has passed.
- **A statement before the bookmark** — one that covers no day after it — is
  not admitted again. It is reported as **already reconciled** and nothing of
  it is staged. Where it states an end-of-day closing balance, Autobook
  compares it with the ledger's balance on that date and reports a
  difference; this is a report, not a hold, since the ledger leads.
- **A statement that straddles the bookmark** is admitted with
  `coverage_start` the day after `through_date`. Its lines dated on or before
  the bookmark are not staged and not compared line by line; they are
  accounted for by the bookmark's balance, and the balance check (§5) chains
  from `bank_balance` over its lines after the bookmark. Its end-of-day
  balances on or before the bookmark are compared with the ledger as for a
  statement before the bookmark.
- **The first statement of an account** — no bookmark yet — is admitted only
  if its opening balance agrees with the ledger's balance the day before it
  starts (§5, *Opening against the ledger*): a disagreement rejects it, the
  difference shown on standard error, before any line is staged. Its days are then checked
  against the ledger as it stands when it completes: step 7 compares the
  ledger's balance on its closing date, including every entry the user
  wrote before Autobook, with the bank's. This is how **catching up** works. When the user
  hands over older statements for a period the ledger already holds, oldest
  first, each line matches the existing entry or is proposed as new, and the
  account's bookmark advances one completed statement at a time.
- **It is checked on every run.** Each `propose`, `apply` and `status`
  compares the ledger's balance in the account and currency at the end of
  `through_date` with the directive's `autobook-ledger-balance`. A difference means an entry in the
  reconciled period was changed, removed or added. It is reported ("the
  period reconciled through 31 March has changed by 12.00 EUR"), never
  repaired, and does not block writing: the ledger leads, and the user may
  have meant it.

**The ledger's bookmark** is the earliest bookmark of all statement accounts
that count towards it. Up to it, everything that went through a bank, card or
settlement account is booked and agrees with the bank. It does not say that
cash expenses, or entries the user writes outside statement accounts, are
complete; `autobook status` says so beside it.

- **Cash accounts** do not count: they have no bookmark.
- **An account closed in the ledger** (a `close` directive) whose bookmark has
  reached its close date stops counting.
- **An open account without new statements** keeps counting, and holds the
  ledger's bookmark back; `autobook status` names it.
- **An account without a bookmark** yet counts as reconciled through nothing:
  the ledger's bookmark does not exist until every counting account has one.

**Expense, income and other accounts** have no statements and no bookmark.
Every posting Autobook books to them has its other side in a statement
account, so they are complete — for bank, card and settlement bookings — up to
the ledger's bookmark.

### 12. Review file

Plain text, in the idiom of `git rebase -i`:

```
# id      st  date        amount        account                    description
#   knn: Lebensmittel .81 | Haushalt .07
a1f3e9    a   2026-07-14   -42,90 EUR   Ausgaben:Lebensmittel      REWE SAGT DANKE
9de441    ?   2026-07-16   -18,50 EUR   Ausgaben:Freizeit          PAYPAL .VENDORX
c27b10    a   2026-07-18   -89,00 EUR   (split)                    HUK-COBURG
c27b10.0  >                   -89,00 EUR   Aktiva:Bank:Girokonto
c27b10.1  >                    12,50 EUR   Ausgaben:Versicherung:Haftpflicht
c27b10.2  >                    76,50 EUR   Ausgaben:Versicherung:Hausrat
```

A `create_split` row shows every posting on its own line, the source posting
first (`.0`), each carrying the row's ID and a posting number, so the lines are
parsed by ID like every other line. Amounts are shown with the sign they get in the ledger: the source
posting is the row's amount, and the destination postings balance it. The
postings are stored in staging (`proposed_splits`); `decide` stores them as
saved in `approved_splits`, which apply books and recovery re-checks, while
`proposed_splits` stays as the audit of what was proposed. So what is shown is what is
booked. A destination posting's **account** may be changed by typing over it; the
source posting's account comes from the configuration and may not. No
posting's **amount** may be changed on a split a rule proposed; a split with
other amounts is written by the user instead (below). The strict parser
compares every posting line's ID, amount and currency with staging on every
rule split, and, on a
row marked `a`, checks each account against the live chart of accounts: open
on the row's date, currency allowed. A split left at `?` or `s` whose
destination was closed since does not block the file.
A posting line with no parent row, or a parent row missing a posting, aborts
the parse.

**A split the user writes.** On a row that is not a match, a trade line or an
FX-gated row, the user may book the line as a split by writing its posting
lines under it, or by changing the destination amounts of a split shown with
`(split)`, a `previous_split` offer included:

```
d81a07    a   2026-07-30  -1000,00 EUR   (split)                    DARLEHEN 4711
d81a07.0  >                 -1000,00 EUR   Aktiva:Bank:Girokonto
d81a07.1  >                   212,40 EUR   Ausgaben:Zinsen
d81a07.2  >                   787,60 EUR   Passiva:Darlehen:Haus
```

An FX-gated row is here one of two: a row that is `out_of_scope`, with create
barred (§7); or a row that takes `m` only because of a candidate's own ground
(§8.2, "Where §7 offers a candidate only because of the candidate itself").
Any other row the FX-leg gate only queued, as a "possible FX leg" or with
"destination currency unknown", is not one, and the user may write a split on
it: the proposed account may be wrong, §7 already lets the user type over it,
and the gate runs on the parts as saved. A row with "destination currency
unknown" that takes `m` only because of a candidate's own ground is the second
kind, so it is FX-gated. Where it takes `m` on another ground too, as a row the
trade screens queued does (§8.2), it is not. A "possible FX leg" is never the
second kind, since it is a ground of the row itself. What follows from the
saved parts, §7 says.

- **The source posting is the bank's.** `.0` must be present and equal staging
  exactly: account, amount, currency. Date, amount and currency of the row
  stay as staged. Any difference aborts the parse (exit 5).
- **The parts sum exactly.** At least two destination postings, numbered
  `.1` upwards without gaps; each a non-zero whole number of cents with two
  decimals, in the row's currency; their sum is exactly minus the source
  posting, computed by Autobook in integer cents, never left to Beancount's
  tolerance. Otherwise the parse aborts with the line number (exit 5) and
  nothing from the file is recorded.
- **The accounts are checked** as for any created row: open on the row's
  date, currency allowed, none the source account, none under the Equity
  root, all in the live chart of accounts.
- `decide` stores the postings in `approved_splits`, the disposition becomes
  `create_split` and `method` records `user_split`; apply books exactly those
  postings, and recovery re-checks them. The row's review revision binds
  them like any approval.
- **No model learns from it.** The corpus stays two-posting only (§6.2), so
  a user's split trains nothing; the amounts are the user's, typically from
  the lender's schedule. Autobook never computes interest from a rate (§18).

**The previous split as a starting point.** For a queued line whose source
account and narration (as Autobook would write it) equal those of the most
recent entry Autobook created with three or more postings and an `autobook-id`,
the reader offers that entry's destination accounts and amounts unchanged —
never scaled or recomputed — with this line's own source posting. The row is `?`; if the user saves it unchanged and the parts do not
sum to this line's amount, the parse aborts as above, so a stale offer is
never booked. The entry is read from the ledger, which leads: a statement
completed long ago still supplies it.
Status: `a` accept, `?` needs a decision, `s` skip, and `m` on a candidate
line under a row the trade
screens queued, a §7 FX confirmation (there only on the lines §8.2 names) or
any line of a multi-currency source account (§7), which matches it
(§18.1; the review-file specification fixes the details); a row takes one
decision. No mark rejects a bank line, since every line ends in the ledger
(§11.2). Nor is a refusal needed as a negative example: what Autobook learns
from is an account the user typed over. Change an account by typing over it —
except a recognised trade
line's clearing destination, which an edit aborts the parse for (§18.1). Rows that passed the
gates are pre-marked `a`; everything else is `?`.

- **Saving is approving** every row marked `a`, with the account, amount,
  currency and date shown. `decide` stores the saved destination in
  `approved_account` (a split's postings in `approved_splits`); apply books
  that, never `proposed_account`. Every row shows its currency: an account may hold
  several, and a bare number would hide which one is being approved.
- **Parse by ID, never by position.** Reordering or deleting rows must not
  misalign anything. An unknown ID is an error, and so is an ID that occurs
  twice — a copied row or posting line — since staging holds one decision per
  row; the parse aborts (exit 5) before any decision is recorded.
- **Strict parser.** An unknown status, an account that is not open in the
  ledger on a created row marked `a` (a row decided as a match is checked by
  its match predicate, §7, §8.2; a trade row's fixed clearing destination the
  user left untouched that has stopped being open only queues that row,
  §18.1) (a `?` or `s` row may keep `(none)`, §8.1), or a date, amount or currency that differs from staging aborts the whole file with a
  line number (exit 5) and applies nothing. The date is a statement fact, like
  the amount: it is shown, never edited. So does a destination account, or
  a split's destination posting, equal to the row's source account. A
  classifier (a rule, kNN or the LLM) that proposes the source account as the
  destination has its row queued, never pre-marked.
- The difference between what was proposed and what was saved is the training
  signal; both are recorded per row.

The file holds counterparty names. `review-file` writes it to standard output
and the driver decides where it lives; it must be private to the user and
short-lived: mode `0600`, under `$XDG_RUNTIME_DIR` (a driver run without
one, or whose `$XDG_RUNTIME_DIR` is on a file system the check below
refuses, uses a fresh directory of mode `0700` it creates, and removes,
for the run, on a file system the check accepts), removed when the run ends, never directly in `/tmp` or in a shared,
synced or world-readable location. Autobook cannot see where its standard output goes,
but it checks the file it is handed back, in two steps.

- **Before the writer lock**, as the command's first step (so a file that
  hangs or is refused never holds the lock, and a refusal recovers and
  records nothing), `decide` and `apply` first inspect `--from FILE` with
  `lstat` and refuse anything but a regular file without opening it (so a
  device found there is never opened; a path replaced between the `lstat`
  and the open is in the driver's directory, its duty), then open it once,
  with
  `O_NOFOLLOW | O_NONBLOCK` (a symbolic link as the last path component is
  refused, and a FIFO cannot block; the directories on the path are the
  driver's), and check the open descriptor with `fstat` and `fstatfs`. A
  file that is not a regular file, is not owned by the user running
  Autobook, grants any permission to group or others (mode `& 0o077` not
  zero), carries any access ACL entry beyond the mode bits (a POSIX ACL,
  even one the mask disables, or an NFSv4-style ACL; other extended
  attributes, such as a security label, are allowed), or lies on a file
  system not on a fixed list of local types whose permissions the mode and
  ACL describe (by `fstatfs` type value: `tmpfs`, which `$XDG_RUNTIME_DIR`
  is, the ext2/3/4 family, which shares one value, `xfs` and `btrfs`; any
  other type, a network, FUSE or overlay mount included, is refused) is
  refused like one
  that does not parse (exit 5), naming the reason.
- **Under the lock**, and for `apply` after any journal recovery (§10.3),
  the command reads the whole file through that same descriptor, never
  reopening it by its path, `fstat`s it again and parses only that copy;
  if owner, mode, size, modification time or change time differ from the
  first check, or the path `--from FILE` now names (looked up again without
  following a final symbolic link) is not the same file (device and inode)
  as the descriptor, the file changed or was replaced in between and is
  refused (exit 5, no
  decision recorded; a recovery that ran stands). The comparison is a
  defence in depth, not a proof: an edit of the same length within the
  file system's timestamp granularity can pass it, so that nothing writes
  the file once it is handed back stays the driver's duty. The content parsed is
  therefore read after any `decide` that ran before this command. The
  comparison does not catch an editor paused in the middle of an in-place
  save, so the driver hands the file back only after the editor that saved
  it has exited, a duty of the driver contract (§4.1).

Only Linux is supported (architecture chapter 7); where the check cannot be
made, the file is refused, never parsed unchecked. Where the file lives, and that it is removed, stay
the driver's duty, stated in the driver contract; Autobook does not check
them.

Whether anything richer than this file is built is an open question.

### 13. Licence

Verified on Beancount 3.2.3: `pyproject.toml` declares `GPL-2.0-only`, the
README says "GNU GPLv2 only", and no source file grants "any later version".
beangulp and beanquery are the same. Fava is MIT.

Autobook was GPL-3.0-or-later by ADR-0002. The FSF's position is that
GPLv2-only and GPLv3 code cannot be combined into one program. **Autobook is
relicensed as GPL-2.0-or-later** and imports `beancount` in-process. This is
not legal advice.

- **Who must agree:** every contributor. Today that is the maintainer alone,
  and nothing has been released.
- **Why "or later":** distributed with Beancount the result is under GPLv2
  either way; "or later" keeps Autobook's own code usable under GPLv3 should
  Beancount ever relicense.
- **What it costs:** no Apache-2.0 library may be imported; the FSF reads
  Apache-2.0 as incompatible with GPLv2. Today the only runtime dependency is
  scikit-learn (BSD). The model adapter and the paperless client use an HTTP
  library under a compatible licence or the standard library. The gate gets a
  check on dependency licences.
- **ofxstatement** and the author's plugins are GPLv3. Autobook never imports
  them (§1), and a driver that runs both as separate commands combines
  nothing.
- **The record:** ADR-0005, which supersedes ADR-0002. It was accepted on its
  own, ahead of this proposal: `LICENSE`, `NOTICE`, `pyproject.toml`,
  `CONTRIBUTING.md` and the DCO's inbound licence changed in the pull request
  that accepted it. The licence is therefore no part of milestone B0.

### 14. The existing ledger

Autobook starts from a Beancount ledger the user already keeps without it.
Nothing is converted, imported or rewritten. `autobook init` creates the owned
file and the user adds its `include` line (§10.1). The entries already there
carry no `autobook-id`; Autobook matches them by content (§8.2) and never
changes them.

What the ledger gives, and what it has to hold:

- **History.** Rule mining, kNN and the backtest learn from its entries through
  the `corpus` contract (§4.4). The narration is read as the raw memo, so an
  entry whose narration is not the bank's text teaches little about the lines
  to come.
- **Accounts.** Every account the configuration names, and every account a row
  is booked to, is opened by the user (§1).
- **Balances.** An account's first statement is admitted only if its derived
  opening balance agrees with the ledger's (§5, *Opening against the ledger*).
  Lines the ledger already books are matched, not created again (§11.3).
- **Securities.** Every security commodity is declared with `isin:` or
  `ofx-secid:` metadata or, where it has neither, `security: TRUE`; S1's trade
  screen relies on this (§18.1). An account whose units S2 is to book is held
  at cost, each commodity identified by `isin:` or `ofx-secid:` (§18.2).

### 15. Model backend, privacy and sharing

**Model backend.** OpenAI-compatible chat completions with a configurable base
URL. The default backend is **local**; a remote one is opt-in.

- **Redaction at the adapter boundary:** a backend receives the normalised
  merchant token, the amount and the sign — never the raw memo, never document
  content. The user can see exactly what leaves the machine.
- A **remote** backend receives a token only if it matches a rule-pack entry
  or the user's allowlist of business names; any other token makes the LLM
  abstain and the row queue. It receives the account list as numeric indices,
  never names. Novel counterparties are disproportionately doctors and
  lawyers, and an account name can itself be sensitive.

**Privacy.** Transactions are never collected or committed. Normalised memos
still carry names, IBANs, employer names and special-category data. Shared
artefacts carry patterns and categories only. User rules are personal data, in
a file separate from anything shippable.

**Sharing rules: category indirection.** A rule that targets one person's
account name is useless to anyone else. Three layers:

1. **Packs** map memo patterns to a semantic category (`groceries`,
   `insurance`). Read-only, versioned, locale-scoped, no account names. In
   their own repository; signed or pinned, because a pack influences what is
   written to a ledger.
2. The user's **category → account mapping**, derived from their own history:
   run the pack's patterns over the ledger and see where those transactions
   were booked. Thirty confirmations instead of thirty searches.
3. **User rules** target accounts directly and are never merged into a pack.

A pack is validated against the user's history before it is enabled, with the
rule builder's panel. Packs feed proposals; they never bypass review. They are
a cold-start aid, not a research programme.

### 16. Build order

Architecture chapter 9 governs the order and already follows this table. Step numbers of the earlier proposals are kept where a step
survives, because issues refer to them.

| Order | # | Milestone | Proves |
|---|---|---|---|
| 1 | **B0** | Spikes, recorded as tests (the licence was changed beforehand, §13): a reader that emits `coa` and `corpus` from a synthetic ledger; content-hash stability; the root-name options check; what Fava and common editors do when the owned file is replaced under them; cost and price postings (exact weights, stable hashes, lots named through the ledger's booking, §18.4). | The facts the write path rests on. |
| 3 | 2 + R1 | Corpus, rule mining, kNN, rolling-origin backtest. No writes, no LLM. The corpus is exported from the existing ledger (§14). Rules and kNN are reported in proposal 0004, *R1 result*. | **The premise**: mined rules decide the head at measured precision, and history is dense and consistent enough for kNN to abstain reliably on the rest. **Decision point.** |
| 4 | D0 + D2 | The paperless spikes of proposal 0002's D0 that concern bills, then the linkage backtest. | Whether linked bills resolve a meaningful share of the residual. **Decision point for 0002.** |
| 5 | 3 | OFX input, admission, staging, dedup. | Statements become staged lines with stable keys; a bad statement is rejected whole. |
| 6 | 6 + R2 | Review file with its strict parser; rules file, rule engine, candidate file for mined rules. S1 waits for step 4 (order 7), whose `match_existing` search and claims it needs. | **The loop closes**: statements in, proposals shown, decisions recorded. Nothing is written yet, so shadow mode is the default state. |
| 7 | 4 | Correlation: transfers within and across batches, `match_existing`. S1: broker settlement lines to the clearing account (§18.1). | No transfer booked twice. |
| 8 | 5 | Ledger writer: `init`, apply, read-back, assertions, undo; the entry-format, `apply-in` and recovery specifications written first (§4.4, §10.4). | Writes are exact, whole or nothing, idempotent and reversible. |
| 9 | D3 | Bill linking; `autobook-doc` on created entries. | Links are right and change nothing else. |
| 10 | S2 | Its own proposal first (§18.2), then investment statements: `INVSTMTRS` input and admission, the `positions` contract, purchases and sales at cost, lots named through the ledger's booking, the positions assertion (§18.2). | Units are booked exactly, lots are reduced as the ledger's booking method reduces them, and a wrong statement is rejected whole. |
| 11 | FX | Its own proposal first (§18.3), then priced postings and FX pairing in correlation. | A cross-currency transfer is booked once, at the two stated amounts, never at a rate Autobook did not read. |
| 12 | 7 + D4 | Shadow evidence, continuous from step 6. | Per-method, per-band precision that justifies every threshold. |
| 13 | 8 | LLM tail, LLM rule drafting, thresholds on evidence. | More rows pre-marked at measured precision. |
| 14 | 9 | Category indirection, packs, packaging. | Usable by others. |

Step 4 comes before step 5 for a reason that is not preference: a writer
without the correlation pass double-books every transfer. S2 and FX come after
the writer for the same kind of reason: both widen what it writes, and the
widening is checked against a writer that is already proven.

Order 2 was B1, the conversion of a GnuCash book, which is dropped (§14). The
other numbers stay, because issues and other documents cite them.

Dropped from the earlier order: step 0's GnuCash spikes, D0's spikes on
statement files and on setting a document link, step 1 (Scheduled
Transactions), D1 (statements from paperless — the driver's now), and the
windows of step 9.

**Tests.** Everything runs in `nox -s gate` against synthetic ledgers in
temporary directories, on every supported Python version. The Docker test
environment is for paperless alone. A real ledger, or a copy of one, is opened
only by a human, attended. Test fixtures never contain a real transaction.

### 17. Rules for anyone writing code

These replace the GnuCash-specific hard rules; `AGENTS.md` states them in
full. The classification, privacy and review-file rules there are unchanged.

- **Only the ledger package imports `beancount`.** Nothing imports
  `ofxstatement` or `gnucash`.
- **Write only to the owned file, and only transactions.** Never `open`,
  `close`, `balance`, `pad`, `price`, `commodity`, `plugin` or `include`.
- **Never change an entry Autobook did not create.** Nothing is written to a
  matched entry.
- **`autobook-id` only on entries Autobook creates.** Only a value matching the
  proposal-ID pattern counts as Autobook's.
- **Money is exact.** `Decimal` from integer cents, two decimals when printed.
  Never a float, in any code path, including tests and fixtures. Rules files
  use `cents:`. Units are `Decimal` exactly as stated; a cost or a price is the
  stated total (§18).
- **No price or cost Autobook did not read.** Never a fetched quote or rate,
  never a rate applied to another amount, never rounding to make a sum work.
  The one cost not taken from the statement is a sale's basis, which comes
  from the lots the ledger holds.
- **The ledger's booking reduces lots.** Autobook names the lots it reduces as
  the ledger's own booking method selects them, and queues an ambiguous
  reduction; it never chooses a booking method.
- **The currency is read, never assumed.** From the statement, checked against
  the source account's `open` directive and, for a created row, the other
  account's; a matched row writes nothing and is checked by its match
  predicate (§7). From S2 and FX, per posting (§18).
- **Every posting has an explicit amount, and postings sum to exactly zero.**
  Autobook's own check; Beancount's is tolerant. In v1 the raw amounts sum to
  zero; from S2 and FX the weights, per currency (§18).
- **Compare before replacing.** Nothing is written if any ledger file changed
  since it was read. The replace is one atomic **exchange**, and what it
  swapped out is checked: a save that got in between the last hash and the
  exchange is put back, never overwritten.
- **Read back, then report.** A row is `applied` only after the read-back and
  every assertion have passed.
- **A failed read-back or assertion restores the previous file.** No partial
  batch, ever.
- **Assertions go through the reader.** Nothing outside the ledger package
  parses ledger text.
- **A statement is admitted whole or not at all.**
- **A transfer is booked once.** Every transfer line goes through a
  source-account `match_existing` search before classification.
- **`match_existing` searches the source account** and never guesses between
  candidates. The search is run at proposal, again at apply and again in the
  read-back; exactly one candidate must remain each time, except for an
  entry the user chose — a **chosen match** as §8.2 defines it (a
  trade-screen choice, a §7 FX confirmation, the match of a line of a
  multi-currency source) — which must meet the chosen-match conditions
  there. An entry dated on or before the account's bookmark is never a new
  candidate (§11.3). Claims are per source account (per account and currency on a multi-currency source, §7, §8.2), so the second side of a transfer
  can match the entry the first side created.
- **One Autobook writer at a time.** `propose`, `apply`, `undo` and `decide` hold the writer lock
  from before they parse the review file or read the ledger until staging is
  updated.
- **An interrupted batch is validated before it counts.** The batch journal
  is written and made durable (file and directory `fsync`) before the
  replace, and holds the complete baseline: every file's hash, the first
  load's errors and every account's balance. A later run that finds it runs the read-back
  and the assertions against the journal's baseline, or restores the previous
  content. IDs found in the ledger prove presence, not validation.
- **Idempotency on re-run.** Created rows are found by ID before each batch.
  A proposal ID that staging holds as applied and the ledger lacks is
  reported, never re-created silently.
- **The ledger leads.** Staging holds only open statements; a completed
  statement's bookmark is written to the ledger as a `custom
  "autobook-reconciled"` directive and read back, then its rows are removed,
  and nothing reads them afterwards. The bookmark is read from the ledger and
  validated by Autobook, since Beancount checks nothing in a `custom`
  directive. A statement completes only when every
  line is applied and its closing balance is asserted. An entry on or before
  an account's bookmark is never a new match candidate.
- **Undo is narrow.** It removes an entry only if its ID belongs to a created
  row of that batch and the entry is in the owned file; both are asserted.
- **A created row never posts back to its source account.** Its destination,
  and every split posting but the source posting, is another account (a v1
  cash row; an S2 sale's costed lot postings in the investment account sum
  to the approved unit reduction instead, §18.2).
- **The exchange keeps the ledger's mode.** The scratch file is created `0600`
  and given the owned file's mode before the exchange, checked with `fstat`;
  the journal and staging are `0600` in a `0700` directory.
- **A refusal writes nothing** of its own (a refused `propose` records only
  the source holds its admission would raise, §9.3; a journal recovery
  that `apply` completed before refusing its review file, §12, stands, as
  the recovery of an earlier batch, and is reported).

### 18. Securities and foreign currency

[ADR-0006](../../adr/0006-securities-and-foreign-currency-in-scope.md) brings
both into scope in three phases. **S1** is v1 and fully specified here. **S2**
and **FX** each get a proposal of their own before their build step (§16): this
section fixes what they must guarantee and what they must settle, not how.
Until S2's or FX's proposal is accepted and its step lands, the lines it
would book are held back as §7 and §18.1 say (S1 has no proposal of its
own: before its step, settlement lines are ordinary rows, §18.1) — for FX, the FX-leg gate decides which
are `out_of_scope` and which are queued for review (a model's guess); every
other such line keeps the disposition `out_of_scope` (§1): the scope grows only with the
code that books it, and an undesigned case is refused, not guessed.

**S1 lands before anything is written** (order 7, before the writer at order
8). Settlement lines staged before it are ordinary rows; adding the trade
rules changes the rule-file hash in the version tuple, so they are proposed
again under S1 like after any classifier change.

**When a phase lands**, the staged `out_of_scope` rows of the kinds it books
that are still `pending` or `skipped` are proposed again (a row `resolve
--reject` rejected keeps its rejection; Autobook never creates its line, also
once it is back, §11.2): same proposal ID, a new revision (§10.3), so a review
written before cannot approve them. This covers lines v1 stages, from bank
and card statements (an FX transfer leg). An investment statement handed
over before S2 is **rejected** at admission ("investment statements not
supported"), so it stages nothing and is checked again from the start when
it is handed over after S2 lands (§5).

These rules bind every phase:

- **No price or cost that the input does not state.** Autobook never fetches
  a quote or an exchange rate, never applies a rate taken from one amount to
  another, and never rounds to make a sum work. Where the amounts needed are
  not stated, the line is queued. An acquisition cost, proceeds and both
  amounts of a conversion come from the statements; a sale's basis comes from
  the lots it reduces, as the ledger holds them.
- **Commodities and booking methods are the user's.** Autobook writes no
  `price` and no `commodity` directive and chooses no booking method. A
  security is identified by its ISIN, which the user's `commodity` directive
  carries as `isin:` metadata, or, where the input names it otherwise (a
  CUSIP or a ticker), by the identifier the user declares there as
  `ofx-secid:`; a security named by neither, or by an identifier that
  resolves to no commodity or to more than one (two instruments sharing a
  ticker), rejects its statement whole.
- **Exact.** Cash amounts stated by the input (totals, balances, line
  amounts), and every amount of a v1 entry, are integer cents; a quoted unit
  price is kept as the exact `Decimal` the input states, never rounded, as everywhere (an amount derived from the
  ledger's lots, such as an S2 gain, is for the S2 proposal, §18.2); units are
  `Decimal` exactly as stated, never a float; weights sum to **exactly zero
  per currency**, checked by Autobook for the reason given in §10.3.
- **What loads is what was stated.** An entry is written only in a form that
  loads exactly as stated: each posting's units as stated (`100.00 GBP`), each
  weight equal to the stated total it stands for (`115.20 EUR`), and the
  weights summing to exactly zero per currency. Beancount turns a
  total price (`@@`) or a total cost into a per-unit figure when it parses,
  and a per-unit figure that does not terminate loads slightly off with no
  error (a synthetic load of `3.00 GBP @@ 100.00 EUR` weighed
  `99.99999999999999999999999999 EUR`). A row with no exact form is queued
  ("not exactly representable"), never written approximately.
- **Everything chosen at proposal is chosen again at apply.** Lots, FX
  pairings and matches that S2 and FX introduce are derived from the ledger and staging as they stood at
  proposal; like the `match_existing` search (§8.2) they are derived again at
  apply, on the step 1 snapshot, over every staged line and taking the
  batch's earlier rows into account; a different result returns the row to
  review. In the read-back, a match is checked over its whole window as in
  §10.3; a **lot selection**, which depends on the ledger before the row, is
  replayed against the ledger as it stood immediately before that row, in
  ledger order (a sale that used up a lot no longer finds it afterwards). A
  mismatch in the read-back rolls the batch back.
- **The `corpus` contract does not change.** It stays two-posting and
  one-currency (§4.4). Entries with a cost or a price are not training rows.

#### 18.1 S1: the cash side (v1)

The configuration names, per broker settlement account (a source like any
other), a **clearing account**, for example `Aktiva:Broker:Clearing`. On the
settlement statement:

- a purchase or sale is booked to the clearing account, at the amount the
  line states;
- a dividend or distribution, withholding tax, a fee and interest are booked
  to the accounts the rules give them, like any other line.

A purchase or sale is recognised by a **trade rule**: a memo-pattern rule in
the rules file (§6.1) marked `kind: trade` and scoped to one settlement
source. It names no destination: its destination is resolved at proposal to
that source's **active** clearing account (§7) and nothing else, so the rule
outlives any clearing account it has booked to. A trade rule belongs to its
settlement source, not to the clearing account: when the source has no
active clearing account (its clearing account was retired without a
replacement), a line its trade rules match is still a trade line, queued for
the user to match, or to book by hand, never created and never classified as
an ordinary line. Recognition is decided before
correlation, together with conflict detection over the rule tiers known from
the line (creditor-ID, memo patterns, ambiguity flags). Document-keyed rules
(proposal 0002) do not apply to trade lines, and a trade line takes no part
in bill linking (D3): it gets no bill candidates and no bill is linked to it,
nor counted against another row because of it; a bill plays no part in a
trade. So the `match_existing` search of a trade
line already uses the trade predicate below, and a conflicting trade line is
queued without taking a match. A line a trade rule matches is a
**trade line**, and the binding goes both ways:

- a trade line is a two-posting `create` to the clearing account, never a
  split, when the trade rule is the rule that decides it. A trade rule with
  `auto: false` still recognises the line and fixes its destination, but the
  row is never pre-marked, a found match included. If any other rule
  or flag would decide the line otherwise — a higher tier (§6), an ambiguity
  flag, or another memo-pattern rule — the line is queued ("trade rule
  conflicts") and never pre-marked. It takes no match on its own and claims
  nothing; the user decides it like any queued trade line (below), and the
  clearing account is the only destination it may have. The review file
  shows the clearing account as fixed, like a split's source posting (§12),
  and the parser refuses another account on it (exit 5); apply checks it
  again in step 3;
- the clearing account is reached only through a trade rule. kNN and the LLM
  never propose it, and a row any of whose postings — destination or split
  posting, proposed or saved — is to a clearing account without a trade rule
  is refused like a destination equal to the source account: a rule that
  proposes it is queued with `(none)` shown (§8.1), and only an account the
  user typed in aborts the parse.

Recognition is part of the row's proposal. A later statement that repeats a
bank ID with a changed memo (§5) re-runs it: if the result changes — whether
the line is a trade line, a conflict, or whether it may be pre-marked — or
the row's approval is bound to review evidence at all — a trade-screen row,
a chosen match, a §7 FX confirmation, a row of a multi-currency source (the
memo is what tells the user which trade or transfer it is) — a row still `pending`, `approved` or `skipped` is proposed again with a
new revision; a row
`resolve --reject` rejected keeps its status but gets a new revision — and in
**every** state, any "unrelated" judgement recorded on the row
(§18.1, bound to the memo it was made under) is invalidated and offered
for review again, since the memo may now identify that entry (a `rejected` row
is in no review, §11.2, so there it is only invalidated);
an applied row is reported by `autobook status`, never rebooked; an
`unverified` row keeps its entry, but its old approval is invalidated and it
gets a new revision: it needs a fresh, **staging-only** reapproval that
writes no entry, after which `resolve` validates the existing entry against
the new approval (§10.4; the details are the recovery specification's). A
row is never both matched and created: an `m` on an `unverified` create
waits until its write is verifiably gone.

A trade line whose **active** clearing account (the create destination) is
not open on the line's date is queued ("clearing account not open") and
shows `(none)`, like any row without a usable destination (§8.1): it may be
saved unchanged, and `a` on it aborts the parse. A saved `a` on a trade row
whose fixed clearing destination the user did **not** edit, but whose
account stopped being open on the line's date since the review (its `open`
or `close` changed), is a stale proposal: that row alone is queued, never
the whole file aborted (an edit of the destination still aborts it). That concerns the create
only. An automatic match is judged by the clearing account the candidate
itself moves (below), which must be open on the line's date; the user may
also choose a candidate as the match, since a match writes no clearing
posting.

Rule mining (proposal 0004) never proposes an ordinary rule whose
destination is a clearing account, and the backtest does not score clearing
destinations as ordinary rules: such history is mined as `kind: trade`
candidates for the source, or not at all, so the backtest never credits a
rule production would refuse. Likewise, a kNN or LLM prediction of a
clearing account counts as an abstention in the backtest, never as a
correct prediction, since production refuses it.

A settlement line no trade rule matches is an ordinary line, decided by the
user like any other. The other settlement lines (dividends, tax, fees,
interest) are classified like every line, mostly by memo rules mined from
history (proposal 0004), in the line's effective currency, and may be splits
like any other line; only a trade line is fixed to two postings. Nothing
else in §10 changes for them. The clearing
account then holds the cash of trades whose units are not booked yet; before
S2 the user books the units by hand against it.

**A trade line matches only a trade.** These rules bind at proposal, at
apply, in the read-back and in recovery; how they are represented is left
to the review-file specification (below).

- **What resolves it automatically.** Its ordinary candidates (§8.2),
  counted **ignoring claims**, are exactly one; that entry is not claimed by
  another row; and besides the net movement in the settlement account it has
  an equal and opposite net movement in the same currency in one of the
  clearing accounts recorded for that settlement source, active or retired
  (§7) (the **trade predicate**), and that clearing account is open on the
  line's date; and its canonical identity resolves to exactly one ledger
  entry (a copy at another amount, outside the exact search, still fails
  it; this holds for every match, confirmed with `a` or `m`) — all
  rechecked at apply, in the
  read-back and in recovery. Such a match is proposed but **never
  pre-marked**: the cash amount does not say which trade it is (a BUY of one
  security can match a hand-written BUY of another for the same amount), so
  the user confirms it in the review file. The confirmation is bound to the
  **review fingerprint** of the entry the review showed — a canonical,
  field-delimited encoding of its date, flag, payee, narration, tags, links
  and postings, not Beancount's `hash_entry`, which joins fields without
  boundaries (payee "Broker", narration " BUY ACME" and payee
  "Broker BUY ACME" hash alike); every binding to "what the review showed"
  in this section, candidate and evidence sets included, uses it — also for an entry Autobook
  created (whose `autobook-id` stays its claim identity): an entry edited
  since does not pass. An entry with the
  right cash amount and no such movement — a trade written in full from the
  settlement account included — is not evidence of this trade.
- **With no candidate**, claimed or not, an unconflicted trade line is the
  clearing-account create (pre-marked only when its trade rule has
  `auto: true` and no entry in that settlement account within the match
  window is settlement evidence at another amount (below) — a trade and its fee booked
  by hand as one entry is such evidence, so the row is queued with that
  entry shown instead of being created twice; and queued instead when the clearing account does not allow
  the line's currency; a match the user chooses stays possible, and a row
  reopened by an undo whose clearing account has been retired since is
  queued for fresh approval, never pre-marked, §7).
- **What queues it.** Any other situation with candidates: a candidate
  without a clearing movement, a second candidate (claimed or not); and a
  conflict (above), with or without candidates. Such a row is never pre-marked and never booked automatically.
- **What other lines may not take.** An entry is **trade evidence** if any
  of these holds: it moves a clearing account (§7, active or retired, a
  suspense account the user booked trades through by hand before S1
  included: the configuration lists it as retired); on a settlement
  account, it has three or more postings (a combined trade-and-fee entry,
  whatever its other accounts; a regression case covers a €105 debit split
  €100 to a legacy suspense account and €5 to fees); it
  has a posting held at cost (`{…}`); it has a posting, of any kind and with
  or without cost or price, in a commodity the ledger declares as a security
  (`isin:`, `ofx-secid:` or `security: TRUE` metadata, §14) — so a trade
  booked through trading accounts, with no cost or price, still counts; or
  it has a priced posting that is not between two **known currencies**. The
  security declaration always wins over currency inference. A known currency
  is one the configuration lists as a statement currency (§4.5), one staging
  holds admitted statements in (§7), or one the user lists in the
  configuration as a known currency (`known_currencies`, §4.5) — never one
  inferred from an `open` directive, which a security can satisfy too. A
  hand-written transfer to an account in a currency known in none of these
  ways is queued as "candidate is a trade" and resolved by the user's
  choice (`m`). A line that is not a trade line and finds such a candidate is queued
  ("candidate is a trade"), so a fee of the same amount cannot take a
  trade's entry.
- **Undoing an S1 trade create respects a hand-booked units leg.** Before
  S2, the user books the units by hand against the clearing account, on
  any date. Undo of an S1 trade create is therefore always **attended**:
  it lists the clearing account's movements that offset the create's and
  that no reconciled trade explains — those in the match window first, as
  likely, but a window is no proof none exists elsewhere — and removes the
  cash leg only after the user confirms that no hand-booked units leg
  depends on it (or removes that leg too); so a trade is never left half
  undone.
- **The settlement screen.** For **every** row of a settlement account,
  trade line or not, its **settlement evidence** is the set of entries in
  that account within the match window — **every** entry there, trade
  evidence or an ordinary one alike, claim-blind and regardless of any
  claim's state (a hand-booked net settlement — a €95 credit for a €100
  sale and a €5 fee, booked as an ordinary two-posting entry — is evidence
  for both lines though it is neither's exact match; a later validated
  claim on it changes nothing in the set) — together
  with every **trade-evidence** entry found **directly** in the match window of another staged
  line of that account dated within this row's match window (one hop only:
  a neighbour's inherited entries are not passed on; a fee a day after the
  trade still sees the combined entry the trade sees) — at any
  amount, leaving out only S1 trade entries Autobook created that still
  have their `applied_hash` — or, for the batch being written, their
  rendered fingerprint: in the pre-write projection (a projected S1 trade
  entry that is unique and as rendered is exempt there too, while a
  projected split stays visible to other rows), at read-back and in
  recovery — and whose
  `autobook-id` resolves to exactly one ledger entry (a verbatim copy
  counts as evidence; two postings, the whole cash movement already
  validated against their own line, so they cannot contain another one) —
  **claim-blind**: a claim makes an entry exclusive for matching,
  but it stays evidence for every other line (a fee or rebate may be inside
  a trade entry another line matched), and no decision, in the same review,
  the same batch or a later one, removes it from a set. This set is part of what its review showed and what its
  approval is bound to, for a match as for a create. While there are any, the row is
  never pre-marked (a fee may be inside a trade booked by hand as one entry);
  a trade line's sole exact candidate is still proposed as its match for
  confirmation (above), and no other evidence entry is ever selected
  automatically.
  The screen runs at proposal and again at apply, in the read-back and in
  recovery, comparing the whole set with what the review showed, counts per
  review fingerprint included: an entry added or removed, or a changed count,
  queues the row (at apply) or fails the batch (after the write), for a
  match as for a create, like any change in a bound candidate set below. A combined entry that no line can match (one €105
  debit in the ledger for a €100 trade and a €5 fee on the statement) is
  resolved by the user, never by Autobook, which does not edit the entry.
  Both rows stay queued, and the closing-balance check deferred, until the
  user decides: if the entry does represent both lines, the user splits it
  by hand into entries the lines match and the next run offers those as
  matches; if the user judges it unrelated, `a` over the shown evidence
  books the line like any create over shown candidates (below). The reader computes this per candidate (§4.4), and it is
  checked afresh for every ordinary automatic match at apply, in the
  read-back and in recovery (a commodity given `isin:` since the review makes
  its entries trade evidence).
- **How a queued row is decided.** By the user in the review file, which
  shows the row's candidates. The same holds for an automatic trade match
  the user has not confirmed: declining it, the user may create the trade
  over that shown candidate instead, bound to it like any create over
  candidates, so a coincidental match never leaves the real trade stuck;
  switching to the create clears the proposed `matched_entry` and releases
  its claim in the same staging transaction. The user can match the row to one candidate
  (also a trade written without a clearing posting), create it over the
  candidates shown (to the clearing account for a trade line, to its own
  destination otherwise) or skip it. A match the user **chose** is
  recorded as `match_source = chosen` and validated as §8.2 says, at apply,
  in the read-back and in recovery: the chosen entry must pass the ordinary predicate, be unclaimed
  by another row, still have the review fingerprint the review showed, and be the
  only entry with that identity (an identical second entry makes the choice
  ambiguous: at apply it queues the row while the copy exists, and the row
  stays `approved`). The candidate's review fingerprint as shown
  must still match when `decide` records it; the hash prefix only selects
  the line. `decide` runs the same check, with §8.2's exception for a held
  match, under the writer lock before it records the choice, so a candidate
  edited since the review aborts the parse; and it checks the
  file's choices **together**, with every release and replacement they
  make, before recording any of them: two `m` on one entry in one account
  and currency abort the parse. Uniqueness among
  candidates and the trade predicate apply only to automatic matches; a
  chosen identity must still resolve to exactly one entry, except a held
  match's at `decide` (§8.2). On a row
  whose proposal is an automatic trade match, `a` confirms that match (a
  candidate with movements in more than one currency, or any candidate of
  a line on a multi-currency source account, is never one: §7
  makes it a chosen match);
  creating instead is the separate create-over-the-shown-candidate decision
  above, so a saved review always says which one the user approved.
- **One rule for every approval baseline.** Every screen whose shown
  result an approval is bound to — the exact-match candidates, the
  settlement evidence, §7's amount-independent transfer screen, the FX gate
  — is kept as a baseline of (canonical identity, review fingerprint)
  multisets per searched account (the gate: its per-leg results), carried
  in `apply-in`, journaled, retained on `unverified` rows, and compared
  again at apply, in the read-back, in recovery and in every `resolve`.
  Before the write, the projected writes of the other selected rows are
  also run through every **ordinary match predicate** of the batch (an
  ordinary match needs no saved baseline, but must stay unique: a projected
  write that would add a second candidate is a conflict, and **which** row
  is queued is decided by the fixed order below — under
  the read-back's claim rules, so a projected write claimed in its own
  source account and currency is no second candidate there, while it
  counts in every other searched account), and
  compared with every saved baseline, rows being **selected in the fixed
  order** used for settlement splits (date, then proposal ID): a row is
  selected only if no already selected row's projected write changes its
  baselines or breaks its ordinary match predicate, and its own write does
  neither to an already selected row (an ordinary match has no baseline but
  must stay unique) — so of
  two conflicting rows (two A→B transfers in each other's transfer screen)
  the first is written and the second queued, to be reviewed against the
  resulting ledger; a
  difference before the write queues the row; after it, in the automatic
  read-back and in recovery, it fails the batch, while in an attended
  `resolve` it is a **row** failure (the row stays `unverified`, §10.4).
- **Every trade-screen create is bound to what the review showed.** The
  create of a trade line, and a create the user approved over shown
  candidates, is bound to the claim-blind candidates its review showed, per
  searched account (source and, for a transfer, each destination leg), as a
  multiset of (canonical identity, review fingerprint) — so a replacement
  with identical content but another `autobook-id` is a new candidate —
  **and** to its settlement evidence (the settlement screen below) —
  an empty set included, for a trade line proposed with no candidate. If the
  set is not exactly the same at apply, the row is queued again and the rest
  of the batch goes on; a mismatch in the read-back or in recovery, after the
  write, fails the batch, which is rolled back whole (exit 6, §10.3 step 8). Every count of this section in the
  read-back and in recovery, for an automatic match too, leaves out of the
  **exact-match candidate counts** the entries this batch created that are
  still exactly as written, whose `autobook-id` resolves to exactly one
  entry (a verbatim copy counts, on the first `resolve` as on a retry),
  **for the account they are claimed in**, and a row's own uniquely verified
  **created**
  entry is left out of every account and **every screen** searched for
  that row (a transfer's destination leg, the settlement screen and §7's
  amount-independent transfer screen included), while staying visible to
  other rows' screens; a matched row writes nothing, and its matched entry
  stays in its own baselines as the review showed it — an entry another row writes
  into a searched account (a transfer leg landing in the broker account) is
  detected at apply, before the write, and **which** of the two rows is
  queued is decided by the fixed selection order below (for the **settlement evidence**, only the
  narrower S1 exemption above applies, and a row's own verified write is
  never evidence for that row: a three-posting split the batch created on
  a settlement account is evidence for every **other** row whose window
  holds it — so at apply, before the write, every other row of the batch
  whose settlement window would hold such a split is queued again, never
  rolled back after it; rows are selected in a fixed order — date, then
  proposal ID — and a row is selected only if no already selected row's
  write enters its settlement evidence **and** its own write enters no
  already selected row's — with the screen's own filter: in a direct
  window every write except the exempt S1 trade entry (an ordinary fee
  included), in a one-hop window only trade evidence, exactly as the
  read-back counts them; otherwise it is queued. So a conflict
  between two rows, in either order, writes the first and queues the
  second, and the written set never changes a selected row's evidence): an entry
  the batch created for another row never becomes a second candidate **in
  the account where it is claimed** (in any other searched account it
  counts, and is caught before the write as above), but
  one edited since (same `autobook-id`, other postings) counts like any
  entry. Every other entry counts, also one the
  user added after the batch (`autobook resolve` checks the ledger as it
  stands).
- **One decision per row.** A row takes one decision; an applied row's decision changes only
  through `autobook undo`, or when its matched entry changes (§8.2). A
  destination the user typed over
  that changes the row's candidates queues it, and the next review is
  proposed with that destination and its candidates (§7, "a user's edit
  survives"); the approval is not carried forward.

These screens decide only whether a row may be created or matched. The
**closing-balance candidate check** (§10.3 step 7) uses the ordinary
predicate with its claim and cutoff filters, as for every line, and in
addition is **deferred** for a settlement account while one of its lines not
yet applied, in that statement's `balance_currency`, faces settlement
evidence with a movement in that currency, dated on or before the closing
date (a combined trade-and-fee entry that no exact candidate represents;
not an S1 trade entry Autobook created that is still as written):
reported, never failed and never satisfied by marking a line applied. Only
an explicit judgement that the shown evidence is **unrelated** ends that
deferral for a line — a create over it, or an "unrelated" decision the
review-file specification defines — bound to the evidence the user saw, so
evidence that appears later defers again; `s` keeps its meaning (skip) and
does not end it. An evidence-only decision, bound to the shown candidates'
fingerprints, records the entries judged unrelated and leaves the row as it
is; it is offered for the **exact candidates** of a row that cannot be
created — an FX leg the gate holds back — so an unrelated same-amount entry
there does not keep deferring a closing balance. Nothing offers it for a
`rejected` row, which is in no review (§11.2), nor for an ordinary skipped
row, which returns with the offer it would have had. So an unrelated entry
of the same amount, beside the line's own, keeps a rejected row out of the
review and the closing balance deferred, and it keeps the match of a line the
user skipped and booked by hand ambiguous on every run; the review can settle
neither, only a change to the ledger. v1 accepts that: the decision only ever
ended a deferral, never completed a statement (§11.2). The entry stays
evidence for duplicate screening either way.

**What the review-file specification must settle** for these rows. Its
review-file part — the syntax and the decision semantics below — is written
with the review file and its parser (step 6), since `decide` records these
decisions; its writer part — what `apply-in` and the batch journal carry —
with the writer (step 5, order 8, §10.2): how candidate lines are shown and
identified, and which fields the parser checks as read-only; how
indistinguishable candidates (equal review fingerprints) and candidates found
only in a transfer's destination account are shown and decided; how the
candidate set the user approved is stored with the review and referenced by
the batch journal for recovery; how `apply-in` carries a match's mode and a
create's approved set; and how a decision recorded by an earlier `decide`
is replaced or withdrawn by the file being applied; and how a line records
that shown settlement evidence is unrelated (ending a closing-balance
deferral).

#### 18.2 S2: the units side

**What it is.** OFX investment statements (`INVSTMTRS`), produced by the
driver and parsed by Autobook's own parser, book purchases and sales as units
at cost in the investment account against the clearing account, and assert
the units the broker states as positions.

```beancount
2026-07-20 * "BUY ACME WORLD ETF"
  autobook-id: "AB-01JZA1B2C3D4E5F6G7H8J9K0MN"
  Aktiva:Depot:Broker       10 ACMEWLD {100.00 EUR}
  Aktiva:Broker:Clearing   -1000.00 EUR

2026-09-02 * "SELL ACME WORLD ETF"
  autobook-id: "AB-01K0Q1R2S3T4V5W6X7Y8Z9A0BC"
  Aktiva:Depot:Broker              -4 ACMEWLD {100.00 EUR, 2026-07-20}
  Aktiva:Broker:Clearing          452.00 EUR
  Einnahmen:Kapital:Kursgewinne   -52.00 EUR
```

**What it must guarantee**, beyond the rules above:

- **Units only against a validated cash side, one to one.** A trade is
  booked only against the cash rows the review showed for it, each with a
  validated entry that is still unchanged and resolves to exactly one
  ledger entry; every fee, tax and charge is booked exactly once, on the
  cash side or in the trade. A clearing account that nets to zero in
  aggregate is no evidence; an unpaired or disagreeing trade is queued and
  reported. A trade counts as reconciled only while both its cash side and
  its units entry are unchanged.
- **Lots are the ledger's.** A sale names every lot it reduces, as the
  ledger's own booking method selects them in ledger order; an ambiguous
  reduction is queued, and the gain is an explicit posting. Nothing is
  booked while the account's lot history is incomplete: any earlier event
  that could change lot selection or cost basis and is not booked and
  verified — a corporate action whose effect is unknown, a return of
  capital, an unresolved reversal or correction, a rejected investment
  statement of the account (or one that cannot be attributed; one rejected
  as already admitted from the same original statement, §5, included), an
  unreconciled settlement trade line, a trade from a producer that does
  not mark reversals — holds the account's trades and position assertions
  until the user resolves it. A create that would fall before an existing
  reduction in ledger order is queued. A booking that a later change would
  make select differently is detected, not trusted.
- **A match is on the whole trade.** A hand-written entry resolves a trade
  only if its units and its money agree; units alone never identify one.
  Before a create, existing entries that may already book the trade —
  through its clearing account or in its security, in the window, at any
  amount — are shown and the create waits for the user.
- **A security is identified by its ISIN** or by a typed identifier the
  user declares on the commodity (`ofx-secid:`, type and value together),
  resolving to exactly one commodity, rechecked at apply; a security named
  by neither, or resolving to none or several, rejects the statement
  whole.
- **Reversals and corrections are never fresh trades.** Trades are booked
  only from a producer the configuration declares to mark reversals. A
  record marked as reversing or correcting another is held with its target
  and queued; the user's decision on it is durable, so a target that
  arrives later is never booked as a new trade. Dedup and the overlap rule
  compare every fact that affects booking, so a correction is never dropped
  as a repeat.
- **The investment statement is bound to its source.** The configuration
  names its qualified investment identity; two sources never share an
  investment ledger account, and it is never the settlement account. Its
  cash currency is checked against the source's clearing accounts, active
  or retired; its stated cash balances serve admission only, and the cash
  balance is asserted from the settlement statement.
- **Unit-only events are admitted** (a transfer of units, a split) with
  their date and units, and queued for review.
- **Nothing disappears from review.** Only an income event with no effect
  on units or cost basis is left to the cash statement, and only while one
  unchanged settlement entry represents it exclusively; never a reversal,
  a correction or the target of one. Every unsupported transaction type is
  queued.
- **The reconciliation survives undo and recovery.** An undo, a repair or
  a `resolve` that would leave a trade without its cash side, or change the
  lots a surviving reduction selects, is refused; a trade and its
  settlement rows are resolved together, never one alone.
- **Positions are asserted** after the read-back, like the closing balance
  with units in place of cents, and deferred while the account's lot
  history is incomplete or an unverified event precedes them.

**What its proposal must settle:** what evidence pairs a cash row with an
investment record (a unique amount and date is not enough), and how a known
pairing orders reconciliation; the full set of lot-history gaps, how each
is recorded and cleared, and which hold only later trades; the correction
outcome — its key (source, target's bank ID, the correction itself), what
synthesised IDs and targetless corrections allow, and what a cancelled or
superseded original no longer blocks; the conflicting-evidence screen
before a create, and how an approval over it is bound and rechecked; the
undo, repair and `resolve` rules for trade groups (staging-only cases,
entries the user removed or edited, conflicted undos and their journal);
position cutoffs, and how a match across a cutoff adjusts the expected
position; which stated cash balance an investment statement reconciles to
when it states several; how a verified hand booking of a queued event
clears a hold; when lot selections of applied sales are checked again
after later ledger edits; the signed equation for each supported trade
shape; trade date versus settlement date; where fees go; the
source-posting rule for a sale that reduces several lots; a gain that is a
fraction of a cent; sales whose lot cost and proceeds are in different
currencies; the review-file rows; the staging columns; the `positions`
contract; and its graduation tests.

#### 18.3 FX: priced postings

**What it is.** A transfer between two of the user's accounts in different
currencies appears in two statements, each in its own account's currency.
Each statement is admitted as usual (§5); what waits for FX is the transfer
row. FX books it once, from the canonical side, with both observed amounts:

```beancount
2026-07-22 * "Transfer to GBP account"
  autobook-id: "AB-01K0B2C3D4E5F6G7H8J9K0MNPQ"
  Aktiva:Bank:Girokonto   -115.20 EUR
  Aktiva:Bank:GBP          100.00 GBP @@ 115.20 EUR
```

**What it must guarantee**, beyond the rules above:

- **Only a unique pairing** between accounts the configuration declares as an
  FX pair is proposed. Equal amounts cannot confirm it, so a second possible
  counterpart queues both, and an FX row is never pre-marked `a` without a
  confirming rule. The review file shows both amounts and the rate they
  imply.
- **One amount is never enough.** A line whose counterpart statement is never
  imported is queued.
- **The second side resolves to that entry** and checks both of its
  movements, not only its own account's amount.
- **Each account's closing balance stays in its own currency**, unchanged.
- **Card lines the bank already converted** stay ordinary lines; an OFX
  `ORIGCURRENCY` is not turned into a priced posting.

**What its proposal must settle:** the pairing predicate and how the approval
is bound to both lines; conversions within one account (two legs, one
entry, held to user decisions in v1, §7); whether spending from a foreign-currency balance to
an account in another currency, with both amounts observed, is in scope (it
stays held back until then); whether same-currency transfers touching a
multi-currency account (out of scope in v1, §7) can be paired, and how; the currency checks per posting (a posting's own
currency on its account; a price's currency on the cash posting that balances
it); fees inside a conversion; the review-file rows; and its graduation tests.

#### 18.4 What B0 establishes first

A B0 test also pins the review fingerprint of §18.1: entries that differ
only in where a field boundary falls get different fingerprints.

As tests, before any S2 or FX design is accepted: how a cost and a total price
are written so that the loaded weight equals the stated total exactly —
compared as exact rationals, never under a `Decimal` context that rounds
(`6.00 GBP @@ 100.00 EUR` loads a per-unit price that, multiplied back at
context precision, compares equal to 100.00 although it is not) — and
which amounts have no exact form; that content hashes stay stable for entries
with cost and price postings; and that the reader can run the ledger's booking
to name the lots a reduction takes, also for lots added by earlier rows of the
same batch.

Verified in B0 (`tests/ledger/test_cost_price.py`). A total price or total cost
loads exactly only when the total divided by the units is a terminating decimal
of at most 28 significant digits (Beancount's precision). A longer terminating
quotient loads exactly when the per-unit number is written out (`@`, `{...}`);
a non-terminating one has no exact form. The writer checks the loaded weight
exactly in every case. Hashes are stable once the reader loads
under a fixed `Decimal` context. A `{}` reduction's hash covers the lot booking
chose, so it changes when an earlier lot does.

## Relation to the other proposals

**0001 and 0003 are replaced.** What is deliberately not carried over:

| From | Dropped | Why |
|---|---|---|
| 0001 | The book process, sessions, lock handling, per-backend persistence, the launcher that always reaches `exec gnucash` | They guarded GnuCash's engine. §10 replaces them. |
| 0001 | *Defer to GnuCash*; assistant detection and handoff; scheduled-transaction occurrences and the queue reason "awaiting scheduled transaction" | Beancount has no assistants and no scheduled transactions. Recurring debits are ordinary rule candidates; loans are queued (§8.1). |
| 0001 | Running ofxstatement inside the pipeline; plugin versions in the version tuple; the plugin declaring its IDs bank-supplied | Autobook is handed OFX (§1). The producer string and the configuration take their place. |
| 0001 | The Imbalance assertion | Beancount has no Imbalance account. "No new load error" and the exact-sum check replace it. |
| 0001 | Platform limits from the bindings; the upstream GnuCash track; the rejected alternatives about GnuCash (CSV import, piecash, Bayes seeding, in-app plugin, raw SQL, C++ applier) | Moot. |
| 0001 | Backups by file copy or `pg_dump` | The writer keeps every previous version of the owned file as a pre-image, which only the user deletes (§10.6). Keeping the ledger in git is recommended, never required. |
| 0003 | GTK4 windows that look like GnuCash; `autobook run`, `gui`, `backup`, `assistants` | The windows were justified by GnuCash's users. The journey belongs to the driver. The remaining verbs, `--json` and the exit codes are §4. |

**0002 still applies, with these changes:**

| 0002 says | Now |
|---|---|
| §3.1 Discovery: Autobook finds and downloads statements from paperless | The driver's. Milestone D1 leaves Autobook. |
| §2: statement lines come from the original file parsed by its plugin, never from OCR text | Outside Autobook, which sees only the OFX (principle 6). |
| §3.2–3.4 Admission, balance check, dedup, overlap rule | Stay, applied to the OFX file, except where §5 replaces them: the balance check chains statements instead of reading an opening balance from the file, and the overlap must match both ways, not only the incoming lines (§5); and a second conversion whose original checksum an admitted statement of the same source and `CURDEF` already carries is rejected, not skipped (§5): only the same OFX file is skipped. |
| §3.5 Changed documents: an admitted statement whose original checksum changes is a batch-level failure | The driver's: Autobook does not read the archive. It compares original checksums only as §5 says, and an admitted OFX file handed over again is skipped whatever original checksum comes with it. |
| §6.1: a document link on `create` and on `match_existing` | `autobook-doc` on created entries. On a match nothing is written; the link is in staging only. |
| §6.2: the optional paperless stamp holds the transaction GUID | It holds the proposal ID. |
| §4.3: recurring fixed-amount charges go to Scheduled Transactions | Ordinary rule candidates. |
| Header: securities stay out of scope | In scope in phases (§18, ADR-0006). Bills play no part in them. |
| §4: Autobook reads bills from paperless over its REST API, with a token from the Secret Service | Unchanged. Autobook keeps its read client; bill candidates handed over by the driver were considered and rejected (*Alternatives considered*, #103). |

**0004 still applies, with two changes:**

1. Its exclusion of schedulable recurring debits from mining (§2, *Never
   mined*) is removed. They are mined like any other group and mostly become
   creditor-ID rules.
2. Its anchored pattern `^TOKEN\b` (§2, and *Risks*) is replaced by the
   anchored form defined in §6.1, the literal form `^TOKEN(?!\w)`: `\b` never
   matches at the end of a token that ends in a non-word character.

## Alternatives considered

| Option | Why not |
|---|---|
| **Stay on GnuCash** | The author's ledger is already a Beancount one. Most of that design's hard rules guard the engine, not the bookkeeping, and the classification design does not depend on it. |
| **Support both ledgers** | Doubles the write path, the part where a mistake is silent, for a tool with one maintainer. The contracts keep it possible. |
| **Convert the GnuCash book into a new ledger** | A Beancount ledger with the booking history already exists. A conversion would add a tool, and a verification of it, for nothing Autobook needs. |
| **Autobook as the driver** | Ties Autobook to how one person gets statements, and would put GPLv3 ofxstatement in one process with GPLv2-only Beancount. |
| **Keep GPL-3.0-or-later with a separate GPL-2.0-only reader program** | Keeps the licence and costs a second package released in step with Autobook, a subprocess on every read, and no direct use of Beancount's loader or content hash. |
| **Keep GPL-3.0-or-later, using only `bean-check` and `bean-query`** | Everything Autobook reads would come through beanquery's text output. |
| **Build on beangulp** | A framework for extracting entries from files, with duplicate detection but no staging, no correlation across accounts, and no review step with recorded decisions. A beangulp front end can be added later. |
| **smart_importer for classification** | Trains a linear classifier on the ledger and applies every prediction, with no threshold and no abstention. A useful extra baseline in the backtest. |
| **beancount-import** | The closest existing tool: it proposes the unknown posting, marks what it cannot predict, and a human confirms each transaction in a web UI. Per-transaction confirmation is what Autobook exists to remove, and it has no rule tier with measured precision. |
| **Insert entries into the user's own files** | Rewriting files Autobook does not own. "Never change what the user wrote" is cheapest to keep when it is structural. |
| **Let Beancount fill in the second posting** | An elided amount hides exactly the error §10.3 checks for. |
| **Sentence embeddings for kNN** | A model download, results that differ across versions, and help only for merchants that are lexically new but semantically familiar, which fall through to the LLM anyway. |
| **Keep securities and foreign currency out of scope** | The cash side of every trade, and both sides of every cross-currency transfer, would stay hand work, and the settlement account's closing-balance check would be weakened by every subtracted line. The work is structural, but it is also checkable (ADR-0006). |
| **Only the cash side of securities** | The units would stay hand work, and nothing would ever check that a clearing account nets to zero or that the units match the broker's positions. |
| **Bill candidates handed over by the driver** | Autobook would make no call to paperless, but the driver would need a new file contract, defined and versioned, that carries every input bill matching checks: total and currency, date, correspondent, document type, tags with the actor who set each one, and the original checksum. Bill linking would then wait for the driver to support it. Paperless is the user's own service and is already in the threat model (ch.14), so Autobook keeps its read client (#103). |
| **Book units from broker documents parsed by Autobook** | Autobook reads only OFX; converting a document into a statement is the driver's job, for brokers as for banks (§1). |
| **Pooled kNN indices or a shared transaction corpus** | The label space is per ledger, and transactions are special-category personal data. Sharing happens at the category level, through packs. |

## Graduation criteria

1. **B0.** A reader emits `coa` and `corpus` for a synthetic ledger, with
   `beancount` imported only inside the ledger package. The spikes are tests.
2. **Step 2.** The backtest reports per method and per band, on the novel
   stratum, with token-Bayes as the control (the premise test, and proposal
   0004's R1).
3. **Step 3, admission** — by test: each rejection reason in §5 rejects the
   whole statement and stages nothing; an admitted file handed over again
   changes nothing; a file rejected for an unconfigured account is admitted
   after the configuration is fixed; a second conversion of an admitted
   statement, handed over with the same original checksum and a different
   OFX checksum, is rejected as already admitted even where its lines would
   pass the overlap rule, and without an original checksum it is judged by
   the other admission rules alone (the overlap rule, or for a periodless
   source the chain).
   **Step 6, the review file** — by test: `decide` and `apply` refuse with
   exit 5, recording no decision, a review file of mode `0640`, one owned by
   another user, a `0600` file carrying a named-user POSIX ACL entry (even
   one the mask disables), and a symbolic link to a `0600` file, and accept
   a `0600` regular file owned by the user without an ACL.
4. **Step 5, the writer** — by test, on synthetic ledgers:
   - a batch with one row that fails the reload leaves every ledger file
     byte-identical, and keeps the rejected batch only as a recorded
     pre-image;
   - a re-run after a crash at each point between rendering and "marked
     applied" creates nothing twice;
   - a crash after the replace of a batch that introduces a load error: the
     next run restores the previous content and marks nothing applied;
   - a crash after the replace, then a foreign edit to the owned file: the
     next run touches nothing and reports the interrupted batch;
   - a crash after the replace, then an edit to another ledger file: the next
     run restores the previous content and marks nothing applied;
   - a matched entry moved outside the date window between proposal and apply:
     the row is queued, not marked applied;
   - a matched hand-written entry is edited while its statement is open: the
     row returns to `pending` with a new revision and is searched again, and
     the statement does not complete until it is applied again;
   - an edit that makes two lines resolve to one entry leaves the closing
     balance unasserted, and the statement open;
   - an account's first statement whose derived opening balance differs from
     the ledger's balance the day before it starts is rejected with the
     difference and stages nothing; one entry dated before the period whose
     line is inside it, as that line's only candidate, is allowed for;
   - a split the user writes in the review file is booked exactly, and a
     changed `.0`, a part of zero, a part in another currency, a part in the
     source account or parts that miss the line's amount by one cent abort
     the parse and record nothing;
   - a `previous_split` offer is never pre-marked, and saved unchanged with
     parts that do not sum to the new amount aborts the parse;
   - two invented entries in a statement account that cancel each other keep
     the statement open and are each reported as unevidenced, though the
     balance agrees;
   - a statement completes only when every line is applied, every posting in
     its period is evidenced and its closing balance is asserted, and then its rows leave staging and the bookmark
     moves in the same transaction; a statement without a closing balance
     completes with the next one whose balance is asserted;
   - a statement wholly before the bookmark is reported as already
     reconciled and stages nothing; one that straddles it stages only its
     lines after the bookmark, and its balance check chains from the
     bookmark;
   - an entry dated on or before the bookmark is never a new candidate;
   - an edit in a reconciled period is reported by `status` as a changed
     bookmark, and blocks nothing;
   - a completed statement's bookmark is appended as one `custom
     "autobook-reconciled"` directive and read back before its rows leave
     staging; a crash after the exchange writes no second directive; an
     invalid or conflicting directive does not count and is reported; a
     deleted one moves the bookmark back;
   - `init --rebuild` refuses while a journal exists, re-registers kept
     pre-images, and the bookmarks survive it;
   - the ledger's bookmark is the earliest of the counting accounts'; a cash
     account does not count, and an account closed at or before its bookmark
     stops counting;
   - a row whose destination, or a split posting other than the source
     posting, is the source account is refused by the parser and queued at
     apply;
   - with a umask of `022` and an owned file of mode `0600`, the owned file
     is still `0600` after a batch; an owned file with an ACL is refused;
   - a second candidate appears between proposal and apply: the row is queued;
   - a change to any ledger file between read and replace stops the write;
   - a save to the owned file between the last re-hash and the exchange is
     put back at the owned path, and nothing is written — also when Autobook
     crashes right after the exchange and the next run recovers;
   - a batch holding one created row and one matched row applies: the matched
     row's ID is not required in the ledger and its amount is not counted as
     balance movement;
   - of two `apply` runs started together, one books and the other writes
     nothing;
   - the second side of a transfer matches the entry the first side created,
     once, and a third line with the same amount does not;
   - a line does not match a posting with the same number in another
     currency, neither in the search nor in the read-back;
   - postings off by one cent, and off by half a cent, are both refused;
   - undo removes exactly the batch's created entries, including when
     unrelated entries were added to the owned file afterwards;
   - a crash after an undo's exchange: the next run validates it with the
     undo checks and returns the rows to `pending`, without restoring the
     removed entries;
   - undo of a batch whose created transfer entry another batch matched is
     refused until that matched row is undone;
   - a ledger with existing errors can be booked into, and a new error rolls
     the batch back;
   - a mismatch in the root-name options refuses the run;
   - a proposal ID missing from the ledger is reported and not re-created.
5. **S1** — by test, on synthetic statements and ledgers: a purchase line on a
   settlement statement is proposed to the clearing account by its trade rule
   and booked as a two-posting entry; another account typed over the clearing
   account aborts the parse; the clearing account saved on a line no trade
   rule matches is refused, also as one posting of a split; a trade line that
   an ambiguity flag also matches is queued; a hand-written entry with the right cash amount
   but no clearing movement (with or without a cost posting) does not match a
   trade line automatically and queues it; a transfer leg
   in a currency its destination's statements do not carry is `out_of_scope`
   with or without its counterpart, also as one posting of a split; a
   transfer touching a multi-currency account is `out_of_scope` even with a
   staged same-currency counterpart; it is never canonical and holds no
   reservation, but still queues its counterpart instead of letting it book
   alone; a
   transfer into an unimported account whose `open` allows any currency is
   queued and not pre-marked; a fee claiming a hand-written trade does not
   hide it from the trade line's screen; `m` on a listed candidate matches a
   trade booked without a clearing posting; `a` over the listed candidates
   creates, and a candidate added after the review queues it again; a kNN
   guess that would make a row an FX leg is queued, not put out of scope; both legs of a hand-written priced
   EUR-to-GBP transfer resolve to that one entry; a second source mapped to
   the same ledger account is refused; a trade line whose only candidate has no
   clearing movement is queued, not created; a fee line whose candidate has a
   clearing movement is queued; an FX leg the gate puts `out_of_scope` is kept
   out of the metrics and is proposed again with a new revision when FX
   lands; an investment statement handed over before S2 is rejected whole,
   stages nothing, and is admitted when handed over again after S2 lands. S2 and FX bring their own criteria in their proposals.
6. **Reversal.** Any batch is reversed by `autobook undo`.

## Risks

What misreports silently if this is subtly wrong:

- **An OFX file that is wrong but consistent.** A conversion that drops a line
  and still states a closing balance that adds up (a line the file's own
  balance already omits, or a debit dropped with an equal refund), or
  states none, passes admission unless an admitted statement covers the
  same day (the both-ways overlap match) or a later admitted closing
  balance spans its days (that statement's recheck, or its assertion after
  writing; §5, §10.3 step 7); elsewhere only the user's own `balance`
  assertions catch it.
- **A missing statement that nets to zero.** A periodless source (§4.5)
  prints no period, so its statements are chained by balance alone (§5).
  Statements missing from that chain, or rejected, whose lines together
  sum to zero in the currency (a payment and its refund) are skipped
  without notice when the next statement reconciles; if it arrives later it is
  rejected as out of order.
- **A driver that changes memos.** Classification degrades quietly. The drift
  gates and the producer string are the only defence.
- **An edit lost under an open editor.** If the owned file is open with
  unsaved changes when Autobook replaces it, the editor decides what happens
  on save. One that does not warn would overwrite the batch. `status` and the
  next run report the missing IDs; nothing is re-created silently.
- **A matched entry edited afterwards.** While its statement is open, the row
  returns to `pending` and is searched again (§8.2); two payments resolving
  to one entry leave the account short by one, and the statement cannot
  complete, because completion needs the closing balance asserted — a
  statement without one completes only with a later statement whose balance
  covers it (§11.2). After completion, the edit is the user's, and the
  bookmark check reports it (§11.3).
- **A lost store.** The ledger leads, so a lost staging store loses work in
  progress and the bookmarks, never a booking. Re-handed statements are
  checked against the ledger as first statements are (§11.1).
- **Tolerance.** If the exact-sum check were skipped on some path, Beancount
  would accept a half-cent error.
- **A coincidental match.** Any line, an FX leg included, can match an
  unrelated hand-written entry of the same amount and currency in the
  window; the matched row is shown in the review file with the entry it
  found, and only its approval there resolves it. This is §8.2's risk,
  unchanged by §18, which narrows it for trades.
- **A plugin that rewrites entries.** A user's Beancount plugin can change
  transactions at load time, so an entry may not read back as written. The
  batch rolls back: loud, but it blocks booking until resolved.
- **A lot reduced differently from what the user intends** (S2). Gains are
  taxable, so the error reaches a tax filing. Autobook uses only the ledger's
  own booking, names every lot explicitly, queues an ambiguous reduction, and
  the read-back requires the same lots; a booking method the user set wrongly
  is still the user's.
- **A price taken from the wrong pair of lines** (FX). Equal amounts cannot
  confirm a cross-currency pairing. Only a unique pairing between configured
  accounts is proposed, never pre-marked without a confirming rule, and the
  review file shows the rate the two amounts imply.
- **An investment statement that is wrong but consistent** (S2). Like a bank
  statement: admission checks each trade's sum, and the positions assertion
  catches a missing trade only where positions are stated.
- **Licence.** A later Apache-2.0 dependency would be a violation, not a
  ledger error. It needs the gate's check, not a habit.

## Backward compatibility

- **Staging.** No production staging data exists; the schema in §11 is the
  first released one.
- **Code.** The implemented modules — normaliser, kNN, backtest, `corpus`
  parsing — have no GnuCash dependency and stay. The `coa` contract and its
  tests and the stubs under `autobook.book` change. The linter bans `gnucash`
  and `ofxstatement`, and a test confines `beancount` to the ledger package.
- **Rules and the index.** Rules name accounts of the existing ledger. The kNN
  index is rebuilt on every run.
- **Documents.** Proposals 0001–0003 are drafts, so none is frozen; proposal
  0004 is accepted. ADR-0002 is accepted and is superseded by ADR-0005.
  ADR-0006 ends the permanent exclusion of securities and foreign-currency
  postings that 0001 recorded. ADR-0001 and ADR-0003 mention GnuCash in
  examples only. `AGENTS.md`, the README, the architecture chapters and the
  threat model already describe this design.
- **The interim tool** (`autobook-2025`) books into the GnuCash book, which is
  no input to this design.

## Open questions

- **Milestone 3a: what v1 answers conservatively (D3 of #160).** Each is
  settled for v1 as below, and stays open as a question; the PR that built
  admission lists them for the human to file as issues.
  - A line dated before `DTSTART` rejects the statement (§4.6 rule 3, §5).
  - An intraday cutoff (a time on `DTSTART`, `DTEND` or `DTASOF` other than
    `000000` or, for the cutoffs, `235959`) rejects the statement (§4.6 rule 9).
  - A memo-format change stays rejected (§4.6 item 7), with the reason
    "memo format changed from N to M" where the producer strings say so.
  - An admitted statement is never replaced by a corrected conversion (§5).
  - No hold is cleared: a `balance_conflict` or `cash_correction` hold has no
    clearing path (§5).
  - A periodless source's chain is never restarted, and its setting and
    currency cannot change once it has an admitted statement (§5, §9.3).
    As built (#161), a changed `periodless` setting refuses the run (exit 3)
    and records nothing, not yet the holds of §9.3; a periodless statement in
    another currency than its chain's is rejected at admission; both until
    the version gate is built (#46).
  - There is no ledger seeding: a source's first statement records
    `not_possible`/`no_predecessor` (§5, *No predecessor*; the ledger is only
    compared with, *Opening against the ledger*), and a periodless
    chain cannot start from an earlier statement than the first admitted one
    ("periodless statement out of order").
  - No gap can be declared (§5, *No predecessor*).
  - For the missing-statement rule, a statement
    carries its `CURDEF` and the currency of a balance it states with a
    usable date (§5, *Overlap is judged per currency*); an undated balance
    carries nothing, and neither does one whose amount is empty, which
    dates nothing (§4.6 rule 2). Admission as built (#160) records
    `balance_currency` (§11) only from a dated balance with an amount, so
    an admitted statement whose one such balance is in `BALLIST` carries
    that currency, and one with none carries only its `CURDEF`.
  - Every balance a statement states is read as one: `LEDGERBAL` (the
    closing balance), `AVAILBAL` and the entries of `BALLIST` that are money.
    Each is held to the amount rules (whole cents, in range), its `DTASOF` to
    the intraday rule (§4.6 rule 9), and counts for
    the one-currency rule, for the currencies the ledger account and the
    source must declare and, dated, for the currencies the statement
    carries; `AVAILBAL` is never the closing balance and anchors no check. A
    balance whose amount is empty is none (§4.6 rule 2): its currency counts
    for none of these, and its `DTASOF` is read for the intraday check only.
    A `BALLIST` entry whose `BALTYPE` is `PERCENT` or `NUMBER` is a rate or a
    count, no balance, and is not read; one of another type, or of none, is
    read as money.
  - A fraction of a second is part of a cutoff's time: `DTSTART`, `DTEND`
    or `DTASOF` at `000000.001` (or `235959.5`) is an intraday cutoff and
    rejects the statement (§4.6 rule 9); a fraction of zeros only is none.
- **`balance` directives from statements.** A statement's closing balance is
  the bank's figure. Writing it as a `balance` directive once every line is
  applied would make the check permanent, and would put a standing error into
  the ledger whenever the user and the bank disagree. Not in v1.
- **Cash-statement corrections.** OFX `CORRECTFITID`/`CORRECTACTION` and
  `REVERSALFITID` on bank, card and settlement statements are rejected and
  hold their source with no clearing path (§5). A later specification must
  define how a `DELETE` or `REPLACE` changes the staged lines and the
  balance calculation; how a hold is recorded (by qualified identity, also
  before a source is mapped, and per corrective statement and correction);
  how a correction whose identity is incomplete — no `BRANCHID`, no card
  issuer, no readable account ID — is attributed to one source and the
  others released, including for sources only known from admitted history;
  how a re-export of the same correction is recognised; how a target that
  arrives after its correction is handled; and how the hold is cleared.
  Until then such a source is booked by hand.
- **Corrections made in the ledger.** Settled by §11: the ledger leads, so an
  Autobook entry whose account the user changed is read as an `observed`
  row with the user's account; `corrected` rows exist only while their
  statement is open.
- **Payee.** Whether the payee field carries the normalised merchant token,
  with the raw memo as narration.
- **File layout.** One owned file, or one per year behind a glob `include`. A
  glob that matches nothing is a load error, so the first file must exist.
- **A richer review surface.** None, a Fava extension, or a terminal UI.
  Decide at step 9 (order 14), on what the review file has turned out to lack.
- **Expected transactions.** Third-party tools (beanahead, beanschedule) add
  expected future entries to a ledger. Whether `match_existing` should treat
  them specially is deferred until someone uses one with Autobook.
- **Synthetic corpus rows.** Deferred, as before: they would make a novel
  merchant look familiar and invalidate the backtest.
- **More than one machine.** A PostgreSQL staging store shared by several
  hosts would need a writer lock and a batch journal every client sees (for
  example an advisory lock and a journal table in the database, with the
  ledger on a shared file system). v1 refuses a run from another host.
