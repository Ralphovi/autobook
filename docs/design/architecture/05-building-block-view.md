---
created: 14.10.2026 23:50
type: architecture
status: living
tags:
  - architecture
  - building-blocks
---
# 5. Building block view

> Living document. Describes the designed decomposition and the package layout
> that implements it (below). The design is
> [proposal 0005](../proposals/draft/0005-beancount-ledger.md): Autobook is handed
> OFX statement files and books them into a Beancount v3 plain-text ledger.
> Diagram source: [`diagrams/c4-container.mermaid`](diagrams/c4-container.mermaid).

### Package layout

All under `src/autobook/`, one module per building block. Each stub module sets
`__all__` to the one name of its entry point; a block that has been built
(`normaliser`, `classifier`, `trial`, `contracts`, `paperless`, `bill_matcher`,
`statement_source`, `admission`, `review_file`, `review_parser`, `decide`, `handback`,
`rule_candidates`, `rule_accept`, `staging`, `config`) exports its real API instead.

| Path | Block |
|------|-------|
| `contracts.py` | The versioned contracts (section 5.1). Standard library only. |
| `staging.py` | The staging store (section 5.1). Its own top-level block, because both the pipeline and the ledger package use it. Standard library only. Built as far as `propose`, `review-file`, `decide`, `rules accept` and `trial mine` need it (*Staging store*, below). |
| `config.py` | The configuration file (proposal 0005 §4.5): `[ledger]` and `[[sources]]`, read with `tomllib`. Standard library only. |
| `cli.py` | The `autobook` command (section 5.5), one for the whole program, declared as a console script in `pyproject.toml`. Of its commands `export`, `propose`, `review-file`, `decide`, `rules accept`, `trial backtest` and `trial mine` are built. It reaches the ledger only through `book.reader` and the contracts; never imports `beancount`. |
| `pipeline/` | `statement_source`, `admission`, `normaliser`, `correlator`, `bill_matcher`, `paperless`, `classifier`, `model_adapter`, `disposition`, `batch_gate`, `review_file` with its parser `review_parser`, `handback` and `decide`, `trial` with the candidate file `rule_candidates` and its acceptance `rule_accept` (section 5.2). Never imports `beancount`. `pipeline/profiles/` is package data, not a block: the normaliser's shipped profiles. |
| `book/` | The **ledger package** (section 5.3): reader, writer, read-back, assertions, undo. The only package that may import `beancount`. |

Of the modules under `book/`, `reader` and `identity` are built; `applier`,
`readback`, `assertions` and `undo` are stubs. They are replaced by the
components of section 5.3 when the writer is built.

There is no launcher script: sequencing a run is the driver's job, and the
driver is a separate project (section 5.4). The `autobook` command (section 5.5)
is `cli.py`; so far it has three commands, `autobook export`, `autobook propose` and
`autobook trial backtest`, and the linkage backtest runs as
`python -m autobook.pipeline.trial linkage` (`python -m autobook.pipeline.trial backtest`
stays, with the same options). `import autobook` does not import the subpackages.

## 5.1 One process and one store

Autobook is one program and runs as one process. It has four parts and is
called by a program outside it.

| Block | Where | May import `beancount` | Purpose |
|-------|-------|------------------------|---------|
| **Input** | `pipeline/statement_source`, `pipeline/admission` | No | Parse the OFX files it is handed; admit each statement whole or not at all |
| **Pipeline** | the rest of `pipeline/` | **No — enforced by the linter** | Everything from admitted statement to approved proposal: normalise, dedup, correlate, classify, dispose, batch gate, stage, review file |
| **Staging store** | `staging.py`; SQLite in `$XDG_DATA_HOME` (default) or a PostgreSQL URI | No | Working state for open statements: the seam between classification and writing, corrections and undo while a statement is open. The ledger leads and holds the bookmarks (proposal 0005 §11) |
| **Ledger package** | `book/` | Yes, and nothing else does | Every read from and write to the ledger, in two parts: the **reader** (accounts, corpus, existing entries) and the **writer** (append, read back, assert, undo) |
| **Driver** (outside Autobook) | a separate project | — | Gets statements, converts them to OFX, decides when to run, calls Autobook's commands, opens the review file in an editor, notifies the user (section 5.4) |

Terms used throughout this chapter:

- A **statement** is one OFX file; a **line** is one transaction in it.
- The **ledger** is the user's Beancount ledger: a main file and the files it
  includes.
- The **owned file** is the one ledger file Autobook writes to. It is named in
  the configuration, created by `autobook init`, and included from the user's
  main file by a line the user adds.
- The **proposal ID** is `AB-` followed by a ULID, generated once per staged
  line. An entry Autobook creates carries it as `autobook-id` metadata.

**The import rule.** Only the ledger package imports `beancount`, per file, as
each module needs it; the linter enforces this. Nothing in Autobook imports
`ofxstatement` or `gnucash`. Everything else reaches the ledger through the
typed contracts below. This is what keeps input, pipeline and staging testable
against fixtures, with no ledger on disk (proposal 0005 §3).

There is no second process. The earlier design needed one because the GnuCash
bindings could not be installed into a virtual environment. Beancount is an
ordinary dependency with wheels, so the ledger package is tested like the rest:
in `nox -s gate`, against synthetic ledgers in temporary directories, on every
supported Python version, with no Docker image. The Docker test environment
is for paperless alone (proposal 0005 §16, *Tests*).

### The JSON contracts

The ledger package and the rest of Autobook exchange typed contract objects, in
process. Each contract serialises to JSON, for test fixtures, for `--json`
output and for `autobook export`. Each contract is versioned; widening one is a
documented change that updates this section in the same PR.

Wire shape, implemented in `autobook.contracts` for `corpus`, `coa` and
`existing`:

- Every document is a JSON object with its `contract` name (`"corpus"`,
  `"coa"`, `"existing"`) and an integer `version`, starting at `1`. A reader accepts only a
  name and version it knows, and rejects anything else with `ContractError`.
- Money is a plain integer of cents. A float or a boolean is rejected.
- An account is a **list of path components**, never a separator-joined string
  (`["Ausgaben", "Lebensmittel"]`, not `"Ausgaben:Lebensmittel"`). Nothing in
  the contracts joins or splits a path. Ledger text and the review file write
  the components joined by `:`; a contract never does.
- A missing or unknown field is rejected, as is a value outside a closed set.
- The same checks run when a contract object is built in Python, so a writer
  cannot serialise a document a reader would refuse (for example a bare string
  where a path belongs, which would otherwise come out as one component per
  character).
- `corpus` is `{"contract", "version", "rows"}`. A row has `raw_memo`,
  `amount_cents` (the magnitude, an integer greater than zero), `sign`,
  `source_account`, `destination_account`, `post_date` (`YYYY-MM-DD`) and
  `provenance`. `sign` is `"out"` when the money leaves `source_account` and
  `"in"` when it enters it; the kNN index is keyed by `(source_account, sign)`.
  `provenance` is always `"observed"`: the contract refuses `corrected`. This
  design does not change the `corpus` contract.
- `coa` is `{"contract", "version", "accounts"}`, version 2. An account has
  `path`, `root` (one of `assets`, `liabilities`, `equity`, `income`,
  `expenses`, whatever the ledger names its roots), `open` (`YYYY-MM-DD`),
  `close` (`YYYY-MM-DD` or null, not before `open`) and `currencies` (the
  currencies its `open` directive allows, in the order written, none twice;
  empty means any). No path is listed twice. Version 1 had the fields of the
  earlier GnuCash design (`type`, `placeholder`, `commodity`, `fraction`) and is
  refused.
- `existing` is `{"contract", "version", "root_names", "files", "errors", "ids",
  "candidates", "screen", "settlement", "bookmarks", "invalid_bookmarks",
  "balances"}`, version 5. It answers a typed request
  the pipeline builds: **searches** `(account, currency, amount_cents, date_from,
  date_to)`, one per searched leg, **screen windows** `(account, currency, sign,
  date_from, date_to)`, the **clearing accounts** (active and retired), the
  **settlement accounts**, the **known currencies**, **settlement windows**
  `(account, date_from, date_to)`, with inclusive dates, and **balance queries**
  `(account, currency, through)`. None of these has a
  default, since a list left out would flag fewer trades. An `amount_cents` is
  not zero and lies within ±2^63. `sign` is the direction of the searched
  account's own movement, `"debit"` out of it (negative) or `"credit"` into it
  (positive). A request's currency is a currency name as a ledger file spells it,
  and its account components contain no `:`, since the reader joins them with
  one. Version 1 had no `settlement` section and no trade-evidence flag,
  version 2 no bookmarks, version 3 neither the content hash of an entry in
  `ids`, nor the date of an occurrence, nor the `loaded_*` fields of a bookmark,
  and version 4 no balance queries and no `balances`; all are refused.
  - `ids`, `candidates`, `screen` and `settlement` list transactions only,
    whatever their flag, including those a user's plugin adds. The loader's
    padding transactions are in none: each has the file and line of a `pad`
    directive.
  - `ids` lists every transaction with a valid `autobook-id` (`autobook_id`,
    `file`, `line`, the ledger-wide `count`, its `content_hash`, `entry`). `file`
    and `line` are where the load puts the entry. One a plugin adds has the
    position the plugin gave it, such as line `-1`, or `null` where it gave none;
    it is listed all the same.
  - `candidates` has one `{"search", "candidates"}` per search. A candidate is
    any transaction whose net movement in that account and currency equals the
    amount and that is dated in the window, claims not considered. It has
    `claim_key` (the `autobook-id`, else the content hash), `content_hash`,
    `review_fingerprint` (the same value), `entry`, `net_movements` (account,
    currency and amount for every account the entry has a posting in) and
    `trade_evidence`. Parsing refuses a claim key that is an ID unless `ids`
    lists the candidate's entry under it, with the same content hash.
  - `trade_evidence` is a boolean: a cash line may not take the entry (proposal
    0005 §18.1). It is true if any of these holds: the entry moves a clearing
    account; it has three or more postings that move something, and one of them
    moves a settlement account; a posting is held at cost; a posting is in a
    commodity the ledger declares as a security (`isin:`, `ofx-secid:` or
    `security: TRUE`, read from the same load); or a posting has a price, and its
    units' and price's currencies are not both known currencies. A declared
    security is no known currency, even if the request lists it as one. In every
    case only a posting whose units are not zero counts, and `open` directives
    are not consulted.
  - `settlement` has one `{"window", "entries"}` per settlement window: every
    transaction dated in the window that moves the account, at any amount, trade
    evidence or not, claims not considered. An entry has the fields of a
    candidate. Parsing refuses one that is dated outside the window or does not
    move the account.
  - `screen` has one `{"window", "occurrences"}` per screen window: each
    transaction with a valid `autobook-id` and a non-zero net movement of that
    sign in the window, at any amount, as `autobook_id`, `review_fingerprint`,
    `count` and `date`. A copied entry appears once per copy, with that copy's
    date. Parsing refuses any list but the one that `ids` gives: each of its
    entries that the window holds, once, in the order of `ids`, with that
    entry's ID, content hash, count and date.
  - `bookmarks` and `invalid_bookmarks` come from the `custom
    "autobook-reconciled"` directives of every loaded file (proposal 0005
    §11.3), whatever the request asks. A directive is **valid** if its values
    are exactly an account and an amount; the account is a configured statement
    account, open on the directive's date (from its `open` date through its
    `close` date, both included), whose `open` allows the amount's currency (no
    listed currency means any); the amount and `autobook-ledger-balance` are
    whole cents in that currency; `autobook-statement` is 64 lowercase hex
    digits; and `autobook-in-transit`, if present, is one or more canonical
    identities (§8.2) separated by spaces.
  - `bookmarks` has at most one item per account and currency, the valid
    directive with the latest date: `account`, `currency`, `through_date` (the
    directive's date), `bank_balance_cents` and `ledger_balance_cents` (signed),
    `in_transit` (the identities as written, empty without the metadata),
    `statement_sha256`, `file` and `line` (as in `ids`), and the two `loaded_*`
    fields below. Valid directives on one
    date are the same if both balances, the set of identities and the checksum
    agree; position and other metadata are ignored. Copies are one bookmark, at
    the first `(file, line)`, with the file compared as its path string and a
    directive without one last. Two or more that differ are a tie: none of the
    directives on that date counts, and the next earlier date is judged the same
    way.
  - A bookmark's `loaded_*` fields are what the load holds, not what the
    directive says. The reconciled period is judged by them (*Correlator*,
    section 5.2).
    - `loaded_balance_cents` is the signed balance of the account and currency
      at the end of `through_date`: every transaction up to that day, the
      loader's padding included, posting to the account itself, not to one
      below it.
    - `loaded_in_transit` has one `{"identity", "count", "moved_cents"}` for
      each identity of `in_transit`, each once, in its order. `count` is how
      many transactions carry the identity, as their `autobook-id` or as their
      content hash, which an entry keeps when it gains an ID; the padding
      transactions carry none. An entry that cannot be hashed, as one with an
      unbooked cost, carries no content hash. `moved_cents` is what those
      entries move in the account and currency, summed; an entry that two of
      the identities name is summed under the first only.
    - `loaded_balance_cents` or `moved_cents` is `null` where the number cannot
      be given exactly in whole cents: a sum that needs more than 100 digits, a
      part of a cent, or a posting to the account without a finite number.
      None of these fails the request.
    - Parsing also takes an empty `loaded_in_transit`, which says nothing of
      the entries in transit, and refuses any other list that does not name
      each identity of `in_transit` once, in its order. It refuses what the
      entries listed in the document contradict: a `count` that is not the
      number of entries in `ids` with that `autobook-id`, or that is below the
      number listed with that content hash, and a `moved_cents` other than what
      the entries move, unless it is `null`. One listed entry shows that for
      every entry with its content hash. `loaded_balance_cents` cannot be
      checked, since the document does not list every entry.
  - `invalid_bookmarks` lists every invalid directive and every directive of
    such a tie as `file`, `line` and `reason`, ordered by file and line.
    `reason` is one of `not an account and an amount`, `not a statement
    account`, `account not open on this date`, `currency not allowed by the
    account's open`, `bank balance is not whole cents`,
    `autobook-ledger-balance is missing or not whole cents in the directive's
    currency`, `autobook-statement is missing or not 64 lowercase hex digits`,
    `autobook-in-transit is not canonical identities` and `tie`; a directive
    with several faults has the first of these that applies. A tie older than
    the bookmark is superseded and not listed.
  - The reader only reports bookmarks: no search, screen window or settlement
    window is narrowed by them, which is the pipeline's step (built for the
    `match_existing` search and the screen of creates: *Correlator*, section
    5.2).
  - `balances` has one `{"query", "balance_cents"}` per balance query, in the
    request's order. `query` is the `account`, `currency` and `through` date
    asked for. `balance_cents` is the signed balance of that account and currency
    at the end of `through`, summed as a bookmark's `loaded_balance_cents` is:
    every transaction up to that day, the loader's padding included, posting to
    the account itself, not to one below it; an account without postings has 0.
    It is `null` where it cannot be given exactly in whole cents, which does not
    fail the request.
  - An `entry` has every field the content hash covers: `date`, `flag`, `payee`,
    `narration`, `tags`, `links` and `postings` (`account`, `flag`, `units`,
    `cost`, `price`). The entry's `flag`, `payee` and `narration` are `null` where
    it has none, as a transaction a plugin adds may. Its numbers and the net
    movements are **exact decimal text**, since a security or a sub-cent leg is
    not a number of cents. Parsing refuses text that is not a number `Decimal`
    can hold, such as an exponent beyond its limits. The accounts and currencies
    of its postings and net movements are as the load gives them, each part any
    non-empty text: a plugin can post in a currency no ledger file could spell,
    such as `eur`. A posting **moves** its account only if its units are not
    zero. Entries have the same content hash if they are alike, and only then:
    parsing refuses a document that shows otherwise, but computes no hash again.
  - A posting a plugin adds with an unbooked cost (a `CostSpec`; Beancount books
    every cost a ledger file writes before any plugin runs) has no form in the
    contract or in the content hash. The reader refuses a request that would
    carry such an entry, in `ids`, as a candidate or in `settlement`, with a
    `TypeError`, rather than leave the entry out or guess its lot. Any other
    request is answered.
  - `root_names` are the five root-name options, `files` each loaded file's
    `path` and `sha256`, and `errors` the load's errors. The reader builds the
    contract only from a load without errors, and from that one load: it reads no
    file again. So `errors` is always empty, and parsing refuses a document whose
    `errors` is not.
  - Net movements are exact, whatever the caller's decimal context. A zero, and
    numbers that cancel out, add nothing, at any exponent; the rest are summed in
    at most 100 digits, never rounded. A sum the request needs that would take
    more fails it (`decimal.Inexact` or `decimal.Rounded`). A sum it does not
    need, such as another account's in an entry that is no candidate, is not
    taken.
- The reader (section 5.3) builds `corpus` from **confirmed** transactions only
  (flag `*`): a `!` entry and the loader's own (padding and the like) are not
  history. Exactly one of the two postings is in a source account, so a transfer
  between two source accounts is not a row; the two amounts are exact opposites
  in whole cents. `raw_memo` is the narration; the payee is not used (proposal
  0005, open question *Payee*).

| Contract | Direction | Carries | State |
|----------|-----------|---------|-------|
| `corpus` | ledger package → pipeline | One row per historical transaction with exactly two postings, one of them in a configured source account, both in the same currency, neither with a cost or a price, and none in a commodity the ledger declares as a security (proposal 0005 §4.4; the wire format is unchanged, only eligibility): `(raw memo, amount_cents, sign, source_account, destination_account, post_date)`, every one with provenance `observed`. `corrected` rows never come from the ledger; the pipeline adds them from staging. | Implemented, version 1, unchanged; read from the ledger since B0 |
| `coa` | ledger package → pipeline | The live account list. Per account: the path (a component list); the root category (`assets`, `liabilities`, `equity`, `income`, `expenses`, whatever the ledger's root names are); the date of its `open` directive; the date of its `close` directive, or null; the currencies its `open` directive allows (empty means any). | Implemented, version 2 (B0) |
| `existing` | ledger package → pipeline | Autobook IDs found in the ledger, each with its file and line and the entry as loaded (idempotency). For every searched account (a source account and each transfer destination leg), the match candidates in a date window, each with its claim key (the `autobook-id` if it has one, else the content hash), its **content hash** and its review fingerprint (what approvals bind to, proposal 0005 §18.1), claim-blind (the pipeline applies claims; proposal 0005 §4.4), for the `match_existing` search; for every settlement account also its settlement-window evidence: every entry in the window moving that account, trade evidence or ordinary, at any amount, claim-blind, independent of the exact-match filter (proposal 0005 §18.1). The ledger's root-name options. Every loaded file with its SHA-256. The errors the load reported. Per candidate, its date, payee, narration and postings, its net movement per account and currency, and a **trade-evidence** flag computed by the reader (proposal 0005 §18.1).  Also, per source account and per searched destination leg into one of the user's accounts (unimported ones included), the raw, claim-blind movements for §7's amount-independent transfer screen in each line's window, in that account's own sign and currency, as a list of occurrences (each with its `autobook-id`, fingerprint, date and the ID's ledger-wide count; proposal 0005 §4.4). Per statement account and currency, the bookmark, with what the load holds of its reconciled period, and every `autobook-reconciled` directive that does not count, with the reason (proposal 0005 §11.3). For each balance query, the account's balance at the end of the day asked for (admission's check of a first statement against the ledger, proposal 0005 §5).| Version 5 implemented: IDs, candidates with their trade-evidence flag, screen, settlement-window evidence, bookmarks and invalid bookmarks, balances, root names, files and errors |
| `apply-in` | pipeline → ledger package | Approved rows: `proposal_id`, disposition, source and destination accounts (or split specification), `amount_cents`, currency, date, narration, optional document URL, optional match hash; for a trade create its expected clearing account; for a match how it was decided and its canonical identity; and every check input apply, read-back and recovery need, all journaled: approval baselines, FX gate inputs and results, the clearing-account registry, the claims and claim fingerprints the screens rely on, the holds in force and the closing-balance inputs (proposal 0005 §4.4, which points to the `apply-in` specification for the field-by-field list). | Designed, not implemented |
| `positions` (S2) | ledger package → pipeline | Per investment account and commodity: units on a date, lots with cost and date, the booking method, each commodity's ISIN and any declared `ofx-secid:`. With S2, `apply-in` also carries units, commodity, cost or price and the lots reduced (proposal 0005 §4.4, §18). | Planned with S2 |
| `apply-out` | ledger package → pipeline | Per row `{proposal_id, entry, status}`, where `applied` is reported only after the read-back and every assertion have passed; per batch the assertion results. | Designed, not implemented |

A **content hash** identifies an entry the user wrote by hand, which has no
permanent identifier: its file and line move whenever anything above it is
edited. The hash covers date, flag, payee, narration, tags, links and postings,
and excludes metadata and position, field-delimited (not Beancount's
`hash_entry`; proposal 0005 §8.2).

The `match_existing` search runs in the pipeline, over the `existing` contract,
so that a row can be queued as a pending transfer and the review file can show
the match. Nothing is ever written to a matched entry, so apply has no write to
guard there: its filter step drops matched rows whose validated `applied_entry`
is still present in the ledger; a row with only a proposed `matched_entry` goes
on to be checked (section 5.3). `existing` is needed before the
pipeline runs, because the transfer search comes before classification.

## 5.2 Pipeline components

### Statement source

Autobook's input is **OFX files handed over by the driver**: `autobook propose
FILE…` takes one or more. Autobook never fetches a statement, never runs a
converter and never imports or runs ofxstatement; discovering and downloading
statements from paperless or a bank, and converting them to OFX, is the driver's
job (section 5.4).

- **The parser is Autobook's own**, standard library only. From each file it
  reads the account ID, the currency, the statement period and the ledger
  balance, and per line the ID, date, amount, name and memo.
- **The memo must arrive unmodified.** Normalisation is Autobook's (the
  normaliser, below), never the converter's.
- The files follow the **OFX profile** (proposal 0005 §4.6): the OFX 1.0.2
  header with ofxstatement's body, the closing balance wherever the statement
  shows one, the period the statement prints (for a bank that prints none,
  a **periodless** source, the dates the profile fixes, chained one statement
  after another), exact amounts, a real account identity (cards as `CCSTMTRS` with the
  issuer in `<FI>`, loans as `CREDITLINE`), byte-identical re-conversion and a
  versioned memo format.
- The driver may pass a **producer string** per file: the converter plugin's
  name, version and memo-format version. It is recorded with the statement and is part of
  the version tuple (section 8.3): a changed producer string means a converter
  was updated, which can change every memo without any Autobook code changing.
  **The memo-format version comes last** (proposal 0005 §4.1): it is the string's last
  space-separated token, where that is a non-negative integer in ASCII digits. A producer
  string of any other shape has an unknown version.
- The **configuration** binds a file to the ledger. Per source it names the
  qualified OFX account identity (the account ID with its institution
  qualifier, for a credit card the configured issuer matched against the
  sign-on `ORG`/`FID`, and from S2 the investment `INVACCTFROM` identity;
  proposal 0005 §4.5 and §18.2 are authoritative), the ledger account (the *source account*), whether the line IDs
  are bank-supplied or synthesised, the statement currency or currencies,
  whether the source is periodless (proposal 0005 §4.5, §5), the
  normalisation profile, the payment-provider settings where relevant (below), and for a broker the
  clearing account, a replaced one kept as retired (proposal 0005 §4.5, §7, §18.1); and `known_currencies`, commodities the user declares to be currencies beyond the statement currencies (§18.1); from S2 the investment account, the gains account and where fees go, and from FX the account pairs that may transfer between currencies (phase-gated, proposal 0005 §4.5). Autobook cannot learn any of these from
  the file. Today the implemented normaliser reads its account-to-profile
  mapping from its own `accounts.toml` (below).

**As built (#160).** `pipeline/statement_source.py` is the parser: a pure function,
`read_statements(bytes)`, from the bytes of one file to its one `Statement`, or a
`Refused` with a fixed reason (not OFX, OFX 2.x, another header, another character set,
several statements, an investment statement). It reads the profile of proposal 0005 §4.6 and no more:
unclosed leaf elements, `<BALAMT />` as absent, `NAME` and `MEMO` byte for byte (the five
XML escapes and numeric references decoded, no length limit, nothing trimmed: an unclosed
one's text is all of it up to the next markup, a line break and an indent before the next
tag included, so the same bytes read the same closed or unclosed; normalisation is
Autobook's, never the parser's), a date as its day
(`DTUSER` unread; on `DTSTART`, `DTEND` and `DTASOF` the time is kept, a fraction of a
second included, so that `000000.001` is an intraday cutoff), an amount as integer cents or as "missing", "invalid", "not whole
cents" or "out of range" (whole cents decided on the exact decimal value, never rounded,
never through a float; the range is SQLite's signed 64-bit integer), a line's or a
balance's currency as its `CURRENCY`'s `CURSYM` over `CURDEF` (never `ORIGCURRENCY`), and
the presence of `CORRECTFITID`, `CORRECTACTION` and `REVERSALFITID`. A date and an amount
are read from ASCII digits only: a fullwidth or an Arabic-Indic digit names no number, so
such an amount is "invalid" and such a date unusable. Every stated balance
is read, its amount held to the same rules: `LEDGERBAL` (the closing balance), `AVAILBAL`
(never the closing balance) and the entries of `BALLIST` that are money. An entry whose
`BALTYPE` is `PERCENT` or `NUMBER` is a rate or a count, no balance, and is not read; one of
another type, or of none, is read as money. A balance whose amount is empty
dates nothing (§4.6 rule 2): its `DTASOF` is kept for the intraday check only. An element
the profile allows once in its aggregate (a second `BANKTRANLIST`, `LEDGERBAL`, account
aggregate or `CURDEF`; a second `TRNAMT`, `DTPOSTED`, `FITID`, `NAME`, `MEMO` or `CURRENCY`
in a record), an element the parser reads standing anywhere but directly in its profile
parent (a `BANKTRANLIST`, `LEDGERBAL` or account aggregate not directly in the statement, a
record not directly in `BANKTRANLIST`, a correction marker not directly in a record, an
`FI` outside the sign-on, and the like), a tag name not all in upper case (`<stmttrn>`), an
aggregate of the profile written as a leaf or as an empty element (`<LEDGERBAL>12.50</LEDGERBAL>`,
`<STMTTRN />`: an aggregate is always read as one, and text in it is a syntax error), and a
`CURRENCY` that names no currency (no `CURSYM`, or an empty one) refuse the file as not
OFX: the parser never picks the first of two values, never drops a record and never takes
`CURDEF` for a currency the file left unsaid. So does markup that is no tag: a `<` followed
by a letter, `/`, `!` or `?` that makes no `<NAME>`, `</NAME>`, `<NAME />` or comment
(`<NAME x>`, a `<NAME` with no `>`, `<!x>`) is a syntax error, never text, since the
profile writes a `<` in text as `&lt;`; a `<` followed by anything else is text. So text
shaped like a tag can hide neither a record nor a correction marker in a `NAME` or `MEMO`.
Only a start tag has an empty form: a closing tag written with its `/` (`</NAME/>`,
`</STMTTRN />`) refuses the file too, though it is still read as the closing tag it names.
A statement nested in another counts as a
second statement. A card's issuer is read from the sign-on's `FI` (`SONRS`) only. A
refusal still carries the **scan** admission needs for its holds: for every readable cash
statement of the file, complete, misshapen or truncated (inside a character included), all
in its encoding or not (a byte that is not is read as U+FFFD, so what follows it is
scanned as what precedes it), its identity, every intact end-of-day closing balance and
whether any intact record in it carries a correction marker, at any depth in the
statement and whatever wraps them (past the nesting limit too, in elements of any kind)
and whatever the case of the tag names. The header's `ENCODING` and `CHARSET` rows say
how the body is read (proposal 0005 §4.6 rule 1): `ENCODING:UTF-8`, or `ENCODING:USASCII`
with `CHARSET:NONE`, a row left out reading as `UTF-8` or `NONE` (the row's name in any
case, its value exactly). Any other value (a code page such as `1252`, another spelling,
an empty value) or either row given twice refuses the file as another character set: it
is never read as UTF-8 in its place, which would make its names and memos other
characters than the file says. An ASCII file is read as ASCII, so a byte above 127 in it
is a syntax error. A file refused for its header (another version, a required row
missing, a stray row, another character set) is refused with the header's reason, and
the body behind it is still read, as UTF-8, for the scan; only a file that opens with an
XML declaration (OFX 2.x) is not read, and yields no scan. The scan reads on past a
syntax error (stray text, markup that is no tag, a stray or missing closing tag, an SGML
comment, a byte not in the file's encoding, nesting deeper than 40 levels): a record that
is itself well formed — its own start and end tags read, nothing of the profile left open
in it — is intact wherever it stands, one whose closing tag is written `</STMTTRN/>`
included. Markup that is no tag is read past as if it were not there, but one that begins
with a correction marker's name (`<CORRECTACTION x>`) still marks the record it stands in.
What a comment holds is not read. The header is checked one row at a time and none of it
is kept; the body is read one tag ahead; no more than 40 levels are kept open: past that,
to open one more, the parser lets go of one open below the element the new one opens in:
the innermost one the scan reads nothing of (one of no profile, a list, a message set, a
record), or, only where every one open there is one it reads (a statement, an account
aggregate, a closing balance or its `CURRENCY`, the sign-on's path to its `FI`), the
innermost one but the statement the new element is in. An element let go of ends there
for the scan as if closed, but stays open, remembered in a few bytes, and ends where it
would below the limit: at its own closing tag or at one around it, never at a closing tag
of another name. Of what it holds until then no leaf is a value, but a record, an account
aggregate, a closing balance or a statement opened in it is read whole, and a correction
marker in it, or in what is still open in a record let go of, counts at once (but in a
record opened there, which counts it if intact). So wrappers of any depth and of any kind
(records, balances, accounts and statements included, and mixed) hide no record, closing
balance or statement from the scan, which reads them as behind fewer wrappers; a stray
closing tag after a nesting in a record ends nothing, so it hides no marker; what an
element holding a nesting holds after it is read too, unless that element is one the
scan reads let go of, which takes 38 such elements open one in another; and a closing
tag finds what it ends in a few steps, however many elements are open: the innermost
aggregate of the profile, or an element of no profile by its name, in a hash table of
the names open. Only the one statement the reader may return is kept as a tree, and only
while the file can still be well formed; the scan keeps only what it reports, statements
that yield the same sharing one entry. So a large file of junk, or a long header, is
refused in a few times its size in memory, and in time in proportion to its size.
The configuration is `config.py` (`$XDG_CONFIG_HOME/autobook/config.toml`, or `--config
PATH`): `[ledger]` `main` and `owned` (`owned` is recorded and not used yet), and per
`[[sources]]` the ledger account as a path-component list, `kind = "bank" | "card"`, for
a bank `bankid`, optional `branchid`, `acctid` and `accttype`, for a card `acctid` and an
`issuer` of `org`, `fid` or both (each one given must match), `ids = "bank" |
"synthesised"`, `currencies` and `periodless` (default false). An unknown key or a
duplicate source is a usage error (exit 2) whose message never quotes a value.

Autobook does not second-guess a well-formed statement. It cannot know how an
OFX file was produced; it checks the file for consistency and its own work for
correctness.

The driver may pass, per file, the checksum of the **original statement**
the file was converted from (proposal 0005 §4.1). It is recorded with the
statement, and a file whose original checksum is already recorded for an
admitted statement (from an earlier call, or earlier in the same call) of the same source and currency with a different OFX checksum is rejected as already
admitted ("already admitted from the same original statement"; the rejection
itself raises no hold, though the file is scanned for holds like any rejected
file). Of two conversions of one original for the same source and currency
in one call, the one admitted first (in the call's fixed order, retries
included) is kept (unless a periodless source's first call then discards
it, proposal 0005 §5) and the other is rejected against it; conversions of one
original for different sources or currencies are judged independently. So a statement
converted twice is never admitted twice. Autobook cannot verify
the value, so it only ever rejects; without it, a repeat is caught only
where the overlap rule or the balance checks catch it, on days both files
cover.

### Admission and dedup

**Admission** is the decision to accept a statement. A statement is **admitted
whole or not at all** (proposal 0005 §5). It is rejected, with the reason
recorded and no line staged, if:

- the file does not parse as OFX;
- a line lacks a date, an amount or a currency (from S2, amount and
  currency only for cash records; a valid unit-only investment record still
  needs its date, proposal 0005 §18.2), or an amount is not a whole
  number of cents;
- the account ID is not in the configuration;
- the statement's currency, a line's, or a stated balance's is not one the
  ledger account's `open` directive declares, or not one the configuration lists for that
  source (the FX-leg gate relies on that list, proposal 0005 §7); for an
  investment statement, from S2, the source's clearing accounts replace both
  checks (proposal 0005 §5, §18.2);
- it is an investment statement, which v1 cannot parse (proposal 0005 §18);
- the lines do not reconcile with the closing balance (the **balance
  check**, after dedup and the overlap rule): the opening balance is the
  latest admitted closing balance of the same source and currency before it
  that can anchor the interval (**chaining**), and the lines in between (within its period its own, before
  and after it the admitted statements', each counted once) must add up; uncovered
  days directly before the first day the statement newly covers (after the
  latest earlier covered day)
  reject it until the missing statement is admitted, while an older gap in
  the interval only makes its check not possible
  (a periodless source's statements instead chain one after another, each
  from its predecessor's closing balance) (a gap after its period end, up to a later
  closing-balance date, defers its check instead), and a failed recheck of
  another statement holds the source; any two dated closing balances of the
  source and currency with every day after the earlier one's date through
  the later one's covered in that currency
  must also agree with the lines between them, or the statement is
  rejected and the source held (not for a periodless source, whose chained
  days are inferred and which compares only same-date balances; and not the statement's own opening and
  closing balance: that is its balance check, whose failure only rejects
  it, though a rejected statement's balance is still scanned against
  admitted balances over admitted coverage alone, which can hold the
  source; proposal 0005 §5);
- it overlaps an admitted statement, on the days both cover (proposal 0005
  §5), in a way the overlap rule cannot resolve (proposal 0002 §3.4);
- no admitted statement of the source states a balance in its currency that can
  anchor a check, earlier or later, the account has no bookmark in it, and its
  opening balance, derived from its closing balance, is not the ledger's (the
  **opening against the ledger**, proposal 0005 §5; *As built*, below).

Every statement gets a `statements` row, keyed by the checksum of the OFX file,
so handing over a file that was already **admitted** changes nothing. A
statement that fails admission is recorded with status `rejected` and its
reason, and is checked again from the start when it is handed over again: a
rejection for a reason outside the file (an account ID missing from the
configuration) must not block the file for good. `propose` exits
with code 7 and reports the reason per file. Other statements in the same call
are admitted one at a time in a fixed order, each as if handed over alone
(a file rejected only as a missing statement is retried after the others; a
periodless source's first call admits all its files or none; copies of one
file not yet admitted with conflicting producer strings or original
checksums are all rejected; proposal 0005 §5). Where the batch or version gate refuses the
run, it exits 3 instead and keeps only the source holds (proposal 0005 §9.3).

Where a statement states no closing balance or has no predecessor, the
balance check is not possible, and
coverage reports show which accounts are protected by it and which are not
(proposal 0002 §3.3). The outcome is staged per statement: `passed` with
the anchor statement whose closing balance was the opening, or
`not_possible` with one reason from a fixed list (proposal 0005 §5,
*Recording the check*); the balances themselves are `NULL` when absent.
Apply records each closing-balance assertion beside it, `asserted` or
`deferred` with its reason (proposal 0005 §10.3 step 7). The coverage
report is part of `autobook status` (proposal 0005 §4.2).

**Dedup** assigns each line its key. Every key includes `source_account`. The
configuration says, per source, whether the line IDs are bank-supplied. A
bank-supplied ID is the key, and a line without one rejects the statement
(proposal 0005 §5). Otherwise the ID was synthesised by
the converter (ofxstatement hashes date, memo and amount, so two identical card
payments on one day collide) and is not trusted as an identity: the key is
`(source_account, statement checksum, line ordinal)`, and the period-overlap
rule decides whether a later statement repeats the line. The overlap rule's line
matching is **count-aware** on `(post_date, amount, currency, name, raw_memo)`
(where the IDs are bank-supplied, the both-ways match of proposal 0005 §5
matches on the bank's ID instead): two
identical lines in the overlap need two identical staged lines, and the same
number in another currency is a different line. A reused line keeps its one
proposal and is recorded for every statement it appears in
(`statement_lines`), so each statement's closing-balance assertion knows which
of its lines are not yet applied.

**As built (#160, #161, #31).** `pipeline/admission.py` judges the files of one call one at a time
in the fixed order of proposal 0005 §5 (the last day each covers, its closing date, its
checksum; a file whose order cannot be read last; a closing balance without an amount
dates nothing, so it moves no file ahead), each against staging as the files before
it left it. A file rejected as a missing statement is tried again after the others, until a
pass admits none. Every file not skipped on an admitted checksum is also **scanned**, whatever
rejects it, and the holds it raises (`cash_correction`, `balance_conflict`) are recorded;
a hold raised again by the same file is the same hold. However many statements a file
holds, its scan reads staging a bounded number of times, all while the call holds the
store: the sources of the admitted identities once, the admitted statements of each
source an identity of the file belongs to once, and each distinct hold is written once.
A rejected file, refused or not, is also compared by the pair rule over admitted coverage
alone (not for a periodless source; a balance on a date an admitted statement states one has
the same-date comparison only, as the admitted ones agree among themselves). That reads the
admitted statements and lines of each source once more, however many statements the file
holds, and compares with the nearest admitted balance.
A rejection records a fixed, value-free
reason: never a memo, name, account or institution ID, amount or path. Standard error holds no
such value either, with one exception, the opening against the ledger below. What is built, in
the order the checks run:

- the file: copies of one file with different producers or originals ("one file, two
  producers", "one file, two originals"), parse failure, OFX 2.x, another header,
  another character set ("unsupported character set"), several statements, an investment
  statement;
- the identity: "account identity is not configured", "matches several sources", and for a
  card "card issuer not established";
- "already admitted from the same original statement", a cash correction or reversal record
  (with its hold), balances in more than one currency (a balance whose amount is empty is
  no balance, §4.6 rule 2: its currency counts neither here nor for the currencies the
  ledger account and the source must declare), a line without date, amount or
  currency, "statement currency missing", an amount not in whole cents, an amount out of
  range (outside SQLite's signed 64-bit integer: an ordinary rejection of that file, the
  others of the call go on);
- the ledger and the configuration: "ledger account is not open" (the account is missing,
  opens after a line's day or the closing balance's as-of day — days of the period with
  neither may come before it — or is closed before the last day the statement uses), a
  currency the account's `open` directive does not declare (an `open` that names no
  currency declares none: Beancount then allows any, but apply needs each one declared), a
  currency the source does not list;
- the period: "period missing", "intraday cutoff not supported" (a time of day on
  `DTSTART`, `DTEND` or the `DTASOF` of any stated balance, `AVAILBAL`'s and `BALLIST`'s
  included), "period ends before it starts", a closing balance dated before the period
  starts, a line after the period end or the closing balance, a line before `DTSTART`;
- bank-supplied IDs: "bank ID missing", "duplicate bank ID in the statement";
- for a periodless source: "periodless source configured with more than one currency",
  "periodless statement without an end-of-day closing balance", "periodless statement dates
  not as the profile writes them" (`DTEND` other than `DTASOF`, or `DTSTART` other than the
  earliest line's date, without lines that same date);
- "conflicting closing balance" (the same as-of date, another amount), with its hold. It is
  judged before the chain: such a statement would mostly share a covered day with the
  admitted one, or not come after it, and that reason would otherwise always be given first;
- **dedup**, so that each line is staged once however many statements carry it. With
  bank-supplied IDs, a line whose ID is staged is that proposal if its date, amount and
  currency agree, else "conflicting line for a known bank ID"; the proposal is not changed,
  and a different name or memo is recorded on the statement's `statement_lines` row. With
  synthesised IDs the lines of one `(post_date, amount, currency, name, raw_memo)` take,
  one each, the proposals of that tuple the source's admitted statements hold, and what is
  left over is new, keyed `(checksum, ordinal)`. A new key already staged (the
  `(checksum, ordinal)` key of a source whose `ids` turned to synthesised, which a bank ID
  staged before was written as) is "line key already staged", one file's rejection and
  never a failed write;
- **the overlap rule**, for a source that is not periodless, against each admitted
  statement of the source on the days both cover, each currency on its own. In a currency
  both carry, the lines on those days match count-aware **both ways**, on the bank's ID
  where the IDs are bank-supplied and else on the tuple above, so the same number in
  another currency is another line and separate statements per currency are both admitted.
  In a currency one carries and the other only observes (a line's own `CURRENCY`), the
  carrying statement holds every line the other has in it on those days, whichever arrived
  first. In a currency neither carries, neither can show whether two lines in it are one,
  so every line in it in either statement, on a shared day or not, must be shown to be
  one line or another by something else: it is a proposal that an admitted statement
  carrying the currency holds (and so covers its day; one each, counting repeats), or it
  is keyed by a bank ID on both sides. A line an admitted statement staged under a
  synthesised `(checksum, ordinal)` key, before its source's `ids` turned to bank, is
  not found by the bank ID it now comes with, so it needs a carrier too. Any other line
  rejects the incoming statement, whichever arrived first; a statement with no line in
  the currency is not rejected for one a carrier holds. A failure is "overlap with an
  admitted statement is incomplete";
- "memo format changed from N to M" in its place (synthesised IDs only), where the overlap
  would match with names and memos left out, this statement's producer string states
  memo-format version M, and every admitted statement it fails against states another
  one, N (the first of them in coverage order names it). The two numbers are the only part
  of any reason that comes from the input. The original-checksum reason is checked first;
- "previous statement not admitted": **in each currency the statement carries**, an
  uncovered day before the first day it covers that no admitted statement already covers,
  after the latest earlier day admitted statements of the source carrying that currency
  cover, with or without movement in it. A statement with no earlier covered day (it
  arrives before the ones admitted), or whose first day is already covered, is not rejected
  for it. A statement and a staged statement carry their `CURDEF` and the currency of every balance they state with an
  amount and a usable date (section 5): an undated balance carries nothing, and neither does
  one whose amount is empty, which dates nothing (§4.6 rule 2). Staging records
  `balance_currency` only from such a balance, so both sides count alike;
- the balance check by chaining: `passed` with the anchor's checksum, or `not_possible` with
  `no_closing_balance`, `undated_balance`, `no_predecessor` or `uncovered_day` (a day of the
  interval, a day after the period end up to a later as-of date included, that no statement
  carrying the currency covers), and "lines do not reconcile with the previous statement's
  closing balance", without a hold. The lines between are summed exactly, past 64 bits,
  each proposal once however many statements hold it; on the days this statement covers the
  overlap rule has made them its own. There
  is no ledger seeding and no declared gap: a source's first statement records
  `no_predecessor`, and the ledger is only compared with (*opening against the ledger*,
  below);
- **the pair rule**, once the statement's own check has not failed: in each currency, any two
  dated closing balances with every day after the earlier one's through the later one's
  covered (this statement's days included) must differ by the lines on those days, from
  statements carrying the currency. Otherwise "does not reconcile with an admitted
  statement" (the report on standard error names the checksums), and nothing of the
  newcomer is kept. A recheck that fails is such a pair, its anchor's balance and its own.
  Every failing pair of neighbouring balances and every admitted statement whose recheck
  fails is named: each gets a `balance_conflict` hold naming the pair's two statements;
- **the rechecks**: the record of every admitted statement whose check the newcomer changes
  is overwritten, in the transaction that admits the newcomer. So a statement may arrive
  before its predecessor, and stays admitted, with `uncovered_day`, if that reveals a gap;
- **a periodless source** has none of the coverage, overlap, missing-statement, pair or
  recheck rules: each statement continues the latest admitted one. "currency differs from the
  periodless chain's", "periodless statement out of order" (a closing date not after the
  predecessor's, so also one before the source's first), "line before the previous
  statement's closing date", and a check from the predecessor's closing balance that fails
  ("previous statement not admitted, or lines do not reconcile", without a hold). Its first
  statement alone is compared with the ledger (below).
  `coverage_start` is the day after the predecessor's closing date. A source with no admitted
  statement starts its chain only from a call in which all its files are admitted, and none
  from a call holding a rejected file attributed to no single source; what is withdrawn takes
  with it the holds raised only against it.
- **opening against the ledger** (#355), after every rule above, so that a statement they
  reject keeps their reason and holds. A statement is judged if it states a dated closing
  balance, no admitted statement of the source states a balance in that currency that can
  anchor a check (whenever it is dated), the account has no bookmark in that currency, and
  every day from its `coverage_start` through the balance's date is covered in it.
  `coverage_start` is here the first day of the unbroken coverage that holds the statement,
  so a first closing balance that chains back over statements without one is checked with
  their lines too. The closing balance less every line from that day through its date must
  be the ledger's balance in the account and currency at the end of the day before (the
  `existing` contract's `balances`: pad-filled amounts count, another currency and a
  sub-account do not; before the first day of the calendar it is zero). The bookmark is
  looked for before any line is searched. One adjustment is made, for an entry the user dated
  before `coverage_start` and the bank booked on that day or later: where it is the only
  candidate of a line dated from that day on, its amount is taken out of the ledger's
  balance, once, however many lines it fits. The lines are those of the source in that
  currency, the statement's own and those staged already, also one dated after the balance.
  What the user has decided on a staged line stands, as it does for `propose`. One approved
  to be booked as an entry of its own (`Store.ids_creating`) takes nothing out. One that is
  still pending with an account or split typed on it (*A kept edit*, *Disposition*) takes out
  only an entry that moves every account typed (`disposition.passed_over`). Either leaves the
  entry to another line. The lines are searched as `match_existing` searches any, with the
  known currencies of `propose`, and for a source with several currencies too. An entry that
  an older line holds stays in the balance. What the older lines hold is what `propose`'s own
  search leaves claimed once it has gone through the older pending rows
  (`disposition.claims_before`): a row that it queues or passes over, or whose match the
  FX-leg gate drops, holds nothing here either. Nothing is matched or claimed by this. A
  failure is
  "opening balance does not match the ledger", or "the ledger's balance is not a whole number
  of cents" where the contract gives no balance; neither holds the source, nothing is staged,
  and the file is judged again when handed over again. The record of an admitted statement's
  check is unchanged (`not_possible`): the ledger is no anchor. For these two reasons alone,
  standard error also names, in brackets after the reason, the ledger account and the day
  and, for a mismatch, both balances and their difference, since the user needs them to
  correct the ledger. The recorded reason and `--json` hold none of them.

Before any file is judged, a source whose `periodless` setting differs from the one recorded
on its admitted statements refuses the run with exit code 3 (proposal 0005 §9.3), and nothing
is recorded: not yet the holds §9.3 has a refused run keep, which come with the rest of the
version gate (#46).

Each line of an admitted statement is recorded in `statement_lines`, pointing at its one
proposal: a new `pending` one keyed by its bank ID, or by `(checksum, ordinal)`, or the one
an earlier statement staged. What v1 does not resolve stays rejected (decision D3 of #160):
a changed memo format, a replaced or corrected statement, a declared gap, a ledger seed and
a restarted chain.

### Normaliser

Strips the noise from a raw memo (SEPA tags and references, dates, card fragments,
sequence numbers) until the merchant token remains. It is the only place that
normalises a memo (section 8.4). **Profiles are per source account**, loaded from
the installed package and from a user directory, so a new bank or country does not
need a release. The normaliser version is part of the version gate tuple.

Implemented in `autobook.pipeline.normaliser`:

- `load(user_dir=None)` reads the package profiles and the user directory once and
  returns a `Normaliser`; `None` means the default user directory (below). Every bad
  input raises `NormaliserError` (a `ValueError`) naming the file or directory and
  what is wrong; nothing falls back silently. Error messages never carry a memo.
- `Normaliser.normalise(raw_memo, source_account)` returns a `NormalisedMemo` with
  `raw_memo` (unchanged), `token`, `profile` (the profile used for the account) and
  `version`. `source_account` is a tuple of path components, as in the contracts.
  Neither the memo nor the token appears in the `repr`, so a logged result carries
  no memo (section 8.5).
- `Normaliser.version` is the normaliser version (below); `NORMALISER_VERSION` is
  the code's part of it.

**Profiles.** A profile is a named, ordered list of rules. Each rule is a Python
regular expression whose matches are removed (replaced by a space). The name is the
file name without `.toml`. Users write these files by hand, so the layout is a
compatibility promise:

```toml
# <name>.toml
extends = "default"     # optional

[[rules]]
pattern = '\bKARTE \d+'

[[rules]]
pattern = '\bREF \d+'
```

- The top-level keys are `rules`, an array of tables, and the optional `extends`, a
  profile name. A file with no `[[rules]]` is a profile with no rules of its own.
  Each rule has exactly one key, `pattern`, a string. Any other key, a value of the
  wrong type or a pattern that does not compile is an error, so a typo never
  becomes a rule that silently does nothing.
- Patterns match regardless of case (`re.IGNORECASE`). TOML literal strings
  (`'…'`) keep backslashes as written.
- A profile's effective rules are its own rules in file order, followed by the
  effective rules of the profile it `extends`. `extends` is resolved after the
  user's overrides (below), so a user `default.toml` also changes every profile that
  extends `default`, `sepa` included. Chains are allowed; an unknown name or a cycle
  is an error.

To normalise a memo: upper-case it, apply the effective rules in order, collapse
runs of whitespace to one space and strip both ends. The token may be empty when
the memo is all noise. The raw memo is never changed or discarded: it is returned in
`NormalisedMemo.raw_memo` and stays the stored form in the corpus.

Three profiles ship in the package, in `src/autobook/pipeline/profiles/`:

- `default` strips noise in general form, in this order: the `SAGT DANKE`
  boilerplate; card fragments (`KARTE <digits>`); reference fragments
  (`REF <digits>`, `NR. <digits>`, `NR.<digits>`); ISO dates with an optional time
  (`2025-03-05T10:11:12`); clock times (`10:11`, `10:11:12`); day-month dates
  (`DD.MM.`, `DD.MM.YYYY`); month-year (`01.2025`); standalone digit runs; and
  whitespace-delimited fragments made only of punctuation. The date and time rules
  run before the digit-run rule. Digits inside a word, as in a creditor ID, and
  multi-word merchant names survive. So do digits that `&` joins into a name
  (`1&1`): the digit-run rule keeps a run that has `&` and a digit right next to it,
  on either side. Runs that stand alone or are joined by any other punctuation
  (`0815/4711`, `*4711`) are removed, because they are references and sequence
  numbers that vary from one payment to the next.
- `sepa` extends `default` with the structured-purpose tags of the German MT940
  field 86 and the CAMT export. The full tag set is `EREF+` `KREF+` `MREF+` `CRED+`
  `DEBT+` `COAM+` `OAMT+` `SVWZ+` `ABWA+` `ABWE+` `IBAN+` `BIC+` `BREF+` `RREF+`
  `PURP+`. Every tag of the set ends the value of the tag before it, and a tag is
  found with no word boundary in front, because some exports glue the fields
  (`EREF+NOTPROVIDEDSVWZ+…`). Line breaks (`\n`, `\r\n` or `\r`, one or more) may
  split a tag between any two of its characters, also right before the `+`: field 86
  wraps at a fixed width, a producer may join the lines with a break, and the OFX
  parser keeps it in the memo. A split tag counts as the whole tag, both for its own
  value and as the end of the value before it. A line break inside a value stays a
  word separator (but see the current limits below). Each tag is handled one of two
  ways:

| Tags | Handling | Why |
|------|----------|-----|
| `SVWZ+`, `CRED+`, `ABWA+`, `ABWE+` | The tag is removed and the value kept; the `default` rules then clean it | They tell merchants apart: the purpose text, the creditor ID (a registered business identifier, allowed in shareable data by section 8.5), the ultimate debtor and the ultimate creditor (the real payee when a provider pays on a merchant's behalf) |
| `EREF+`, `KREF+`, `MREF+`, `DEBT+`, `COAM+`, `OAMT+`, `IBAN+`, `BIC+`, `BREF+`, `RREF+`, `PURP+` | The tag and its value are removed, up to the next tag of the set or the end | References and amounts change from one payment to the next. An IBAN must never reach the model adapter (section 8.5) and may belong to a person, and so may the originator ID after `DEBT+`. A BIC names a bank, not a merchant |

- `sepa-separated` extends `default` and handles the same tags the same way, for an
  export that separates its fields. A tag starts only where no letter or digit stands
  right before it, so `SVWZ+ARABIC+ KAFFEE` gives `ARABIC+ KAFFEE`. A tag after a
  space, a line break or punctuation (`BEISPIELMARKT/IBAN+…`) is still found, and line
  breaks may split it as under `sepa`. One rule protects an account mapped to this
  profile by mistake, whose export glues its fields: `IBAN+` and `DEBT+` are also
  found glued to the text before them when their value starts like an IBAN (two
  letters, then two digits, with white space allowed before and between them). The
  tag and its whole value are then removed, up to the next tag of the set, glued or
  not, or the end, and that tag is handled by its own role.

Choose between `sepa` and `sepa-separated` per source account, in `accounts.toml`,
by what the account's export does. Use `sepa-separated` only if the export never puts
a tag directly after a letter or a digit. If it does (`EREF+NOTPROVIDEDSVWZ+…`), or
you do not know, use `sepa`. Autobook does not guess this from the memo.

Known limit, on purpose: a value kept from `ABWA+`/`ABWE+`, and the `SVWZ+` text,
can be a person's name, and an IBAN the sender typed into the `SVWZ+` text is not
removed (a rule for any IBAN-shaped text would also remove creditor IDs, which have
the same shape). The guard is the adapter boundary (section 8.5): a remote backend
receives a token only if it matches a pack entry or the user's allowlist.

Current limits of the package profiles:

- A tag split by a space or any other character that is not a line break (`IBA N+`)
  is not recognised. It does not end the value before it, and after a kept value its
  own value stays in the token, even an IBAN. So the producer must keep such a tag
  whole.
- `sepa` finds a tag with no word boundary in front, so a word that ends in a tag's
  letters and is followed by `+` is read as that tag: `ARABIC+` leaves `ARA`. An
  account whose export separates its fields avoids this with `sepa-separated`.
- `sepa-separated` does not split a glued field. Its merchant can be lost
  (`EREF+NOTPROVIDEDSVWZ+BEISPIELMARKT` gives an empty token), and a glued value
  stays in the token unless it follows `IBAN+` or `DEBT+` and starts like an IBAN, so
  a malformed account number can stay. A word that ends in `IBAN` or `DEBT`, followed
  by `+` and text that starts like an IBAN, is read as the tag.
- Under both, line breaks may split a tag, so a word broken across lines right before
  a tag's letters (`ARA`, line break, `BIC+`) is still read as the tag. So is a tag
  made up by the wrap itself: a line that ends in the first letters of a tag (`…IB`,
  `…SV`), followed by a line that starts with the rest of that tag and `+` (`AN+`,
  `WZ+`). `sepa-separated` reads it as the tag only where no letter or digit stands
  right before those first letters, or under its `IBAN+`/`DEBT+` rule above.
- A numeric name joined by punctuation other than `&` (`24/7`), or by `&` with
  spaces around it (`1 & 1`), is still erased. Conversely, digits joined by `&`
  cannot be told apart from a pair of references, so `BEISPIELMARKT 4711&0815`
  keeps `4711&0815` under every package profile. That is the cost of keeping `1&1`.

**User directory.** `$XDG_CONFIG_HOME/autobook/normaliser/`, or
`~/.config/autobook/normaliser/` when `XDG_CONFIG_HOME` is unset, empty or not an
absolute path (section 8.8). A directory that does not exist means package profiles
only and no mapping. `load` reads the top level only:

- An entry whose name ends in exactly `.toml` (lower case) and does not start with
  `.` is a profile file, or the mapping file `accounts.toml`. It must be a regular
  file or a symlink to one. Every other entry is ignored and does not enter the
  version: subdirectories, dotfiles, editor backups (`sepa.toml~`, `sepa.toml.bak`),
  other suffixes (`SEPA.TOML`), notes. A user directory that cannot be listed, a
  user directory path that is a dangling symlink, and one that is a file are errors.
- A `<name>.toml` replaces the package profile of the same name entirely; there is
  no merge. A new name adds a profile. Names are case-sensitive: `Default.toml` adds
  a profile `Default`. To change only the accounts mapped to `sepa`, override `sepa`.
- A user profile must be used: one that replaces no package profile, is named by no
  `accounts.toml` entry and is extended by no profile is an error. This catches
  `defualt.toml`, which would otherwise sit unused while the package `default` keeps
  applying.
- `accounts` is reserved for the mapping file. It maps source accounts to profiles,
  each account a list of path components, never a separator-joined string
  (section 5.1):

```toml
# accounts.toml
[[accounts]]
path = ["Aktiva", "Girokonto"]
profile = "sepa"
```

The only top-level key is `accounts`, an array of tables; each entry has exactly
`path` (a non-empty array of non-empty strings) and `profile`. A profile that does
not exist, or an account mapped twice, is an error. An account with no mapping uses
`default`; the package maps no account.

**Version.** `Normaliser.version` is `"<NORMALISER_VERSION>-<12 hex digits>"`.
`NORMALISER_VERSION` is the code's algorithm version, bumped when the code (not a
profile) changes what a token looks like. The hex digits start a SHA-256 digest
over the effective rules of every profile, the account mapping and the interpreter's
Unicode database version: `str.upper()` and the regex classes `\d`, `\b`, `\s`
follow the Unicode database, and CI runs Python 3.11 to 3.14, which ship different
versions. The digest is taken over a canonical form, sorted by profile name and
account path, holding no file path, other file name or timestamp. So the same files
give the same version from any directory, and one changed rule, mapping line or
Unicode version gives a new one.

The version is global on purpose: a change for one account changes it for every
account. That costs nothing extra, because the kNN index is rebuilt whole every run
(proposal 0005 §6.2); the cost is a backtest re-run, which is what the version gate
forces. This string, not `NORMALISER_VERSION` alone, is the normaliser version that
is recorded with every vector, in the version tuple (section 8.3) and in the
`normaliser_version` staging column; the integer alone would miss a user's profile
edit (section 8.8).

### Correlator

The only pipeline component with a cross-account view, which staging gives it.
Pairs the two sides of transfers between the user's own accounts and emits the
transfer from one side. When both sides are staged before either is booked, the
side whose proposed entry represents both movements (a split with the fee, not
the plain amount) is kept, and the configuration order only breaks a tie (the
account listed first, proposal 0005 §7). The other side is queued as "pending
transfer" and resolves through `match_existing` once the kept side is applied;
`transfers_pending` is recorded at proposal, and apply queues the second of two
created rows in one batch that are the same transfer. Without it every transfer
is booked twice.

Built so far: the `match_existing` search (`correlator.match_existing`, proposal
0005 §8.2), the transfer pairing pass (`correlator.correlate_transfers`, §7,
below) and the screen of creates against booked entries (`correlator.screen_creates`,
§7, below). `autobook propose` runs all three (*Disposition*). The search writes nothing.
Per line it returns
`match_existing` with the entry's claim key, `queue` with a reason, or no match,
which leaves the line to classification.

- Every line of a source account with more than one currency is queued, whatever the
  ledger holds, and claims nothing. Either leg of a conversion looks like an ordinary
  line, so the user decides each one (proposal 0005 §7).
- `propose` matches no line of a source account that is not configured, or that the
  ledger, as loaded now, does not open on the line's date or does not declare the line's
  currency for: such a line claims nothing (*Disposition*, **Holds**). It is still
  searched, to tell whether an entry may be the line.
- The candidates of any other line are the `existing` candidates of its source account
  within ±5 days, less those the account's bookmark in the line's currency rules out and
  those another row claims. The bookmark rules out every entry dated on or before it,
  except one it lists as in transit, by its `autobook-id` or its content hash (proposal
  0005 §11.3). So where the bank credits a transfer only after the bookmark, its second
  side still finds the entry, once.
- The claims are the staging store's: per source account and currency, the entry a
  row matched, or the entry it created, by its proposal ID. Lines are searched by
  post date, then proposal ID, and a match claims its entry for the lines after
  it. So does that of a skipped row, which `propose` first makes `pending` again
  (*Disposition*). `propose` does not search for a `rejected` row yet and leaves it
  as it is. Proposal 0005 §11.2 has every later `propose` search for its entry, and bars
  both a create of its line and an undo of the entry left to the user, also once the row is
  back in the review. The search, and the record of the rejection that both bars need, come
  with `autobook resolve --reject` (#38), which alone gives the status.
- Several candidates are an ambiguous match. So are identical entries where a content
  hash, in another row's claim or in the bookmark's list, leaves open which of them it
  names.
- Two holds cover the claimed candidates as well, so that the line is queued and
  not left to be created: an `autobook-id` that is on more than one entry in the
  ledger (a copied entry never hides behind the original's claim), and a claim by
  another row that is `unverified`, of any account.
- Until the steps that own them are built, a single candidate is queued too where
  it moves more than one currency or is trade evidence.

What it does not do yet, which matters where something acts on its results:

- It finds a claim only by its key, on the entries it searches. An edit that
  changes a hand-written entry's hash, a removed `autobook-id`, and a changed
  amount or date each release the hold of an `unverified` row, which should
  outlast them (proposal 0005 §8.2). No row can be `unverified` yet: the writer will
  set that status and apply the hold (#38), once the recovery specification has
  settled what the hold covers (#302).
- It relies on the bookmark's list, which nothing writes yet (#274). A transfer is
  safe across a bookmark only if the list also names a counterpart posting that no
  line has matched yet (proposal 0005 §11.3). And a listed entry that is edited, or
  loses its `autobook-id`, is no longer recognised: its line gets no match, and the
  bookmark check, which compares balances, does not report the edit.
- "No match" means that no entry is free for the line, not that the ledger holds
  none: the entry may be claimed by a row that is not validated. Apply, which screens
  created rows for such an entry again (proposal 0005 §10.3 step 3), is not built (#38).

Transfers also span batches. Every transfer row first goes through a
`match_existing` search in its **source** account, before classification: the
second side of a transfer booked in an earlier batch resolves to the entry the
first side created, which has a posting in both accounts. A transfer booked
from one side records a `transfers_pending` entry (counterpart account, amount, currency,
date window, the first side's proposal ID). An unmatched second side whose
counterpart is pending, with the same amount and currency, is queued as "pending transfer": still classified, so both proposals can be compared, but never pre-marked or booked while the reservation stands.

The pairing pass takes every `pending` and `approved` row of staging, with its
destination postings (the saved ones of an `approved` row), its eligibility and
whether it is `match_existing`. It keeps a row as create-eligible, queues it with a
reason, or does not decide it:

- Two rows of two of the user's accounts are a pair if each posts into the
  other's account, in one currency, within ±5 days, with opposite-signed amounts,
  which may differ. A row with more than one possible counterpart queues its
  whole connected group ("ambiguous transfer").
- A side whose postings in the other account add up to the other's amount
  represents both movements and is kept, and the other is queued ("pending
  transfer"). The configuration order breaks a tie. Where neither side does, both
  are queued ("transfer amounts disagree"). The row's status plays no part here;
  `propose` adds what an approved row needs (*Disposition*).
- A row that is not eligible (the FX-leg gate's result, an input), or is of an
  account the configuration no longer maps, is never kept and is not decided
  here. The other side of its pair, and any line it would have reserved, is
  queued ("counterpart not bookable"). So is a row that would reserve the line of a
  row the gate holds and has no counterpart in that account, whatever the held row
  posts: the two may be one transfer, and then one of them names the wrong account.
- A kept row holds one reservation in `transfers_pending` for each other account of
  the user's that it posts into: the net amount there, the currency and ±5 days. An
  amount that no statement line can have (outside 64-bit cents) is not reserved. A
  line that matches a reservation is queued ("pending transfer"), whatever it
  proposes, and also without a proposal.
- A queued row holds no reservation, so the rows are settled in rounds, and their
  order plays no part. A ring of rows that each reserve the next is queued as a
  whole, with any line that only its rows would reserve.
- The reservations are computed anew from the rows on each run, in the caller's
  transaction, so a re-pairing moves one and leaves none behind.
- Last, `propose` looks at the rows this leaves without a reason, with a proposal or
  without. Where a held row's own posting is an *FX leg* or *two currencies* into another
  of the user's accounts (*FX-leg gate*), every line that moves that account the same way
  as the held row does, in or out, is queued ("counterpart not bookable") within ±5 days,
  in whatever currency and at whatever amount, also where the line has its own other side
  in a third account (proposal 0005 §7). The two are no pair, and only the directions and
  dates are compared: no rate is read out of the amounts. Such a line reserves nothing
  in `transfers_pending`. But no other row's result changes by it: a line that it would
  have reserved stays "pending transfer", for the two may be one transfer all the same.
  A line that is queued already, by the pairing, the search or the gate, keeps its
  result; a row with a kept edit is told of this as well (*Disposition*).

A `match_existing` row is never paired or queued. Two staged sides of one transfer
are caught only if each is proposed into the other's account, or if a kept row's
postings there add up to the other's amount. Otherwise both can stay create-eligible,
or the second side alone where the first is queued. The second side can also be proposed
as a create where the first side matched an entry that the second side's search does not
find: one that does not move its account by the line's amount, such as a transfer the user
booked as an expense, or one dated more than five days from the line. So can the second
side of a transfer whose first side was approved to an expense account, once that row is
`applied`: `propose` holds the second side only while the row is `approved`
(*Disposition*).

The amount-independent screen (proposal 0005 §7, *A booked side whose amount differs*)
then takes every row the pairing left create-eligible and writes nothing. It looks, in
the row's source account and in each other account of the user's that the row posts into,
for entries Autobook created from another account's line that move it the same way, in the
same currency, within ±5 days, at any amount. An entry whose `autobook-id` names no
row in staging counts too, as its origin is unknown. Until #217 settles it, that includes
the account's own entries whose rows left staging with a completed statement.

Two things leave such an entry out: a validated claim of the searched account and currency
(§8.2), and the bookmark of that account and currency (the `apply-in` specification,
*Searches and screens*). A line of the account has accounted for an entry dated on or
before the bookmark, so the entry does not wait for another, unless the bookmark names it
as in transit, by its `autobook-id` or its content hash, or the reconciled period has
changed. The period is unchanged only if the ledger's balance at the end of the
bookmark's date is the one it records, each identity in transit is on exactly one entry,
that balance less what these entries move is the bank's, and staging holds no line of the
account and currency, dated up to that day, that is not `applied`. The reader reports the
ledger's facts (section 5.1) and staging the earliest line that is not applied
(`Store.first_unapplied`); the screen applies the rule. Without a valid bookmark, or where
a fact is missing, the entry counts: an entry left out wrongly books a transfer twice, one
counted wrongly only queues a row. A destination account is judged by its own bookmark,
never by the source's.

One found queues the row ("transfer amounts disagree"). An entry an `unverified` row
claims is found whatever its date and claims, and queues the row with that hard hold,
which the result marks (§8.2). Every screened row carries what was found per account,
nothing included. The pairing's decisions and reservations stay as they are. The review
file shows what the screen finds (*Review file*), and an approval is bound to what it
showed. Refusing to apply one over an entry that has come since is not built (#38).

A **payment provider** (a wallet that pays merchants and is funded from a bank
account) is configured per provider, with the memo pattern that marks a bank line
paid through it and a `mode`:

- `account` (default): the provider is a source account of its own and its
  statements are imported. Bank lines that match its pattern are transfers to
  it, resolved here.
- `pass_through`: the provider's statements are never imported. A bank line that
  matches its pattern is classified by the merchant the pattern captures from
  the memo (`PROVIDER .VENDORX` → `VENDORX`).

### Bill matcher (proposal 0002)

Links bills to bank rows **batch-wide** (`pipeline/bill_matcher`). It is built, and
the linkage backtest calls it (*Trial tooling* below); staging (build step 3) and the
review file's hint line come with later steps. It changes no amount, date or account. Its only downstream effects are to
make document conditions (correspondent, document type, tag) available to rules, and a
document URL available to the writer: a created entry with a linked bill carries it as
`autobook-doc` metadata. On a `match_existing` row nothing is written to the ledger,
and the link is recorded in staging only.

| Function | Does |
|----------|------|
| `match_bills(rows, forms, config=, already_linked=)` | Pure, no I/O. Pairs the batch's rows with its bills, each given with its kind, and returns one `BillMatch` per row, in the order of the rows: the row's key, `doc_match`, `doc_id` and `doc_candidates`, and nothing else. Also returns `duplicates_dropped`, `conflicts` and `bills` (below) |
| `read_and_match_bills(reader, rows, config=, already_linked=)` | Reads the batch's bills through a `PaperlessReader` and calls `match_bills`. Returns the same, and `skipped`: the reader's skip counts, summed over both queries, and `forms`: every bill the two queries returned, with its kind |
| `forms_in_range(rows, forms, config=)` | Pure, no I/O. Of the `forms` read for a batch, those that a read for some of its rows alone would have returned, so that parts of a batch can be matched on one read |

Its inputs:

- a `BankRow` per row: an opaque hashable key, unique in the batch, the amount in
  cents (above zero) with its sign (`out` or `in`, as in the contracts), the currency,
  the posting date and the normalised merchant token;
- a `MatchConfig`, every field required and none defaulted: `before_days` and
  `after_days` (not negative; their values come from D2's measurements, proposal 0002
  §4.2), the names of the bill and of the credit-note document types (disjoint,
  ignoring case as paperless does; at least one bill type, while the credit-note types
  may be empty), the name of the monetary custom field, and the
  **confirmed associations**: for each paperless correspondent ID, the merchant tokens
  confirmed for it. They are keyed by correspondent ID, so no correspondent name
  reaches the matcher (section 8.5). How they are derived, confirmed and stored is
  proposal 0002 §4.4's;
- the IDs of the bills that earlier batches linked.

`read_and_match_bills` asks the reader twice per batch, **bills first**: once for the
bill types, then once for the credit-note types, each for the documents created from
the earliest posting date minus `after_days` to the latest plus `before_days` (both
ends included, clamped to the calendar). With no credit-note type there is no second
query. A bill's kind (bill or credit note) is the query that returned it: a `Bill`
carries its type's ID, not its name. An empty batch asks nothing. An error from the
reader propagates unchanged and stops the batch. A document whose total is not usable,
or whose metadata is JSON without a usable checksum, is no error: the reader skips that
document and counts it (*The paperless client*). Every other failure is an error, even
where a single document causes it: a malformed row for it in the document list, which
cannot be checked against the query; a status other than 200 on its `/metadata/`, such
as a 404 for a document deleted after the list was read; or a `/metadata/` body that
does not parse as JSON.

The rules are computed for the whole batch at once, so whether a row is linked depends
only on the rows and the bills as sets, never on their order:

1. **Invoices.** Paperless keeps duplicate uploads, so the bills are first grouped into
   invoices. Two documents are one invoice when they share an `original_checksum` or a
   document ID, transitively: a document returned with two checksums joins both
   groups. An invoice is **conflicting** when one of its documents was returned in
   more than one form (by both queries, or as two different records), or when two of
   its documents disagree on the total, the currency, `created`, the correspondent or
   the kind. Copies that differ only in their tags or their document type ID, with the
   same kind, agree. Every other invoice is **consistent**, and is represented by its
   lowest document ID. An invoice with a document among the already linked IDs is
   **consumed**. A consumed consistent invoice is dropped, whichever copy carried the
   link. A consumed conflicting invoice is kept, because dropping a candidate can turn
   an ambiguous row into a linked one.
2. An invoice is a **candidate** for a row when one of its forms has the row's
   currency, exactly its amount in cents, the kind its sign takes (a bill for `out`, a
   credit note for `in`), `created − before_days ≤ post_date ≤ created + after_days`
   (both ends included), and a compatible correspondent. The fit is **strong** when the
   correspondent's confirmed associations include the row's token, and **weak** when
   the bill has no correspondent or its correspondent has no confirmed association (an
   empty set counts as none). A correspondent whose confirmed associations hold only
   other tokens is not compatible.
3. A row and an invoice **pair** when the row has exactly one candidate, strong or
   weak, that invoice is a candidate for no other row of the batch, and it is
   consistent. A strong pair is `linked`, a weak pair `weak`. A conflicting invoice
   never pairs.
4. A row with candidates but no pair is `ambiguous`; a row with no candidate is `none`.
5. `doc_candidates` counts the row's candidate invoices.
6. `doc_id` is the invoice's lowest document ID for `linked` and for `weak`, and empty
   otherwise.

So weak candidates count toward ambiguity. Among the documents the two queries return,
copies that disagree, or a document that changed between the queries and came back in
two forms, make a conflicting invoice, which can only make a row ambiguous. The matcher
compares nothing else: a copy that neither query returns cannot conflict, and a change
between the queries shows only in a document returned twice (see the residuals below).
Only `linked` is a link: the `doc_id` of a `weak` row names the document for the review
file's hint line (proposal 0002 §7) and is never input to a rule. This refines proposal
0002 §4.3, which deduplicates bill candidates by `original_checksum`: copies are grouped
by checksum or by document ID, and a conflicting invoice never pairs.

The other results: `duplicates_dropped` is the number of distinct document IDs read
minus the number of invoices, `conflicts` the number of conflicting invoices, consumed
ones included, and `bills` the lowest-ID `Bill` of every consistent, unconsumed invoice,
in order of document ID. The linkage backtest uses `duplicates_dropped`, `bills`,
`skipped` and `forms`; it does not report `conflicts`.

The matcher sees only what its two queries return, each document as it was returned.
That leaves five residuals. The first two are left to staging (build step 3). Closing
the other three needs more from the reader than #27's `PaperlessReader` gives: which
documents it skipped, or one consistent read of paperless. Where that goes is not
decided yet.

- If the copy that carries an earlier link is missing from a batch's read for any
  reason (deleted, retyped to an unconfigured type, its total no longer readable, no
  usable checksum in its metadata, or its `created` date moved out of the range), or has
  since been given a new checksum, the matcher cannot see that the invoice was used, and
  another copy can link again. Storing the linked checksums belongs to staging.
- Bills are read first, so a bill retyped to a credit note between the two queries is
  returned by both queries and becomes a conflict, unless the reader skips it in one of
  them (below). A credit note retyped to a bill between them is returned by neither, so
  the matcher never sees it.
- A copy that disagrees with its twin but is missing from the read, for any of the
  reasons above, makes no conflict: the copies that were read agree, and the invoice
  can link. Which copies are read depends on the range the batch's posting dates span,
  so a row's link can depend on the other rows of the batch, though still only on the
  batch as a set.
- A bill the reader skips (its total missing or not one the reader accepts, or no usable
  checksum in its metadata) is no candidate, so a row whose other candidate was skipped
  can link. `skipped` counts such documents but does not name them. It counts per query:
  a bill retyped to a credit note between the two queries can be skipped by one and
  returned by the other. It is then counted, but its change makes no conflict, so the
  form that was returned can link. Skipped by both, it is counted twice.
- A bill and a credit note that share a checksum are one conflicting invoice. If both
  get a new checksum between the two queries, the matcher reads the bill with the old
  one and the credit note with the new one: two consistent invoices, and each can link.

Which paperless document types count as bills and which as credit notes is
configuration, and part of the version tuple.

This is the one place where Autobook still talks to paperless. Statements no
longer come from there (they are the driver's), but bills do. Autobook keeps its
own read client; bill candidates handed over by the driver in a file were
considered and rejected (proposal 0005, *Relation to the other proposals* and
*Alternatives considered*, #103).

#### The paperless client (`pipeline/paperless`)

The read side is built, and so is the matcher, which reads bills through it; of the
pipeline, only the linkage backtest calls the matcher so far. The client uses the standard library only
([ADR-0005](../adr/0005-relicense-gpl-2-or-later.md)) and is today the only module
that opens a network connection. The matcher depends on the
`PaperlessReader` protocol, which the live `PaperlessClient` implements and the
tests' in-memory fake (`tests/fakes/paperless.py`) keeps to as well:

| Method | Returns |
|--------|---------|
| `bills(document_types=, created_from=, created_to=, total_field=)` | For document types given by name, a `created` range that includes both ends and the name of a monetary custom field: one `Bill` per document (document ID, total in integer cents, currency, `created` date, correspondent ID or none, document type ID, tag IDs, original checksum), and a count of the skipped documents by reason |
| `history(document_id)` | The history entries in paperless's order: timestamp and the actor's user name, or none |
| `count_outside_types(allowed_types)` | How many documents the token sees that have no document type or one not named: does Autobook's user see anything but bills? |

A total is read from paperless's prefixed form (`EUR42.90`) with `Decimal`. A
document whose field is missing or empty, has no currency code, does not parse,
has more than two decimals or is not above zero is skipped and counted under that
reason; nothing is rounded or defaulted. The currency is carried as it is.

The checksum is the `original_checksum` of `/api/documents/{id}/metadata/`
without `?version=`, so it is the **current version's**: one stored file, one
checksum, which is what grouping the copies of a bill into one invoice needs. It is
asked for only if the total is usable.

An HTTP 200 answer to `/metadata/` that parses as JSON but gives no usable checksum (it
is not an object, or its `original_checksum` is missing or not a non-empty string) skips
that document and counts it as `malformed_metadata`. Every other failure stops the read
with an error (below). That includes a 200 answer whose body does not parse: a proxy's
HTML page, a body that breaks off, or one with `NaN`, `Infinity` or `-Infinity`, which
JSON does not have. A proxy's page would come for every document, and a read that
skipped them all would look like a success. One such case remains: if paperless no
longer sent `original_checksum` for any document, every bill would be skipped, the read
would succeed and only the count would show it.

The client is built from the instance's URL (`http` or `https`) and the token,
which `lookup_token` reads from the Secret Service (section 8.8). Both refuse a
URL with credentials, a query or a fragment; `check_base_url` applies the same
check alone, for a caller that checks its settings before it reads the token. Names are
resolved to IDs on every call, ignoring case; there is no cache, no retry and no
configuration of its own. It sends `GET` only, with the API version pinned to 10
and a timeout on every request. It connects to the configured scheme, host and
port and nowhere else: no redirect is followed, a `next` link to another origin
is refused and proxy environment variables are not read. A list is asked for in
paperless's largest page (`page_size=100000`), so in practice it is one request.
Of a `next` link only the page number is used. Every page is requested with the
client's own query, and the walk is bounded by the list's `count`: an empty page
before the last, more or fewer rows than `count`, or an ID that comes back twice is
an error. Those checks do not catch a longer list that changes between two of its
pages: a document deleted from an earlier page while another is added moves a row
onto the page already read, and the count stays the same. The document
list is asked for the record's fields only, on every page, so no title or content
is transferred, and a row with any other field is an error. `/metadata/` and
`/history/` cannot be narrowed in 3.3.0. History entries carry the changed values,
which can include a title or the content. The client keeps only the checksum and
each entry's time and actor, and drops the rest unread. It logs nothing, and no
error quotes the token, a configured name or anything paperless sent, or chains to
an exception that does (`__cause__` and `__context__` are empty).

Errors are all `PaperlessError`, raised as such when an answer is not what the
API gives (metadata that is JSON without a usable checksum excepted: that document is
skipped, above):

| Error | Means |
|-------|-------|
| `PaperlessUnreachableError` | No HTTP answer: connection refused, timeout, name or TLS failure |
| `PaperlessRefusedError` | A status other than 200, a redirect included, even when its body then breaks off; carries the status |
| `AuditLogDisabledError` | History only: HTTP 400 `Audit log is disabled` (`PAPERLESS_AUDIT_LOG_ENABLED` is off) |
| `PaperlessConfigurationError` | An unknown or invisible name, a field that is not monetary, an unusable URL or token (a URL with a space, a control or a non-ASCII character included), or a `next` link to another origin. Never an empty result instead |
| `PaperlessSecretError` | No token could be read from the Secret Service |

Two permission rules of paperless-ngx 3.3.0 matter here (`testenv/README.md`):

- A user sees a **document type** by name only if it owns it, nobody does, or it
  is granted. Autobook's paperless user needs that for every bill and credit-note
  type, or the query fails with `PaperlessConfigurationError`.
- A document's **history** needs the `auditlog.view_logentry` permission **and**
  a document that is unowned or the user's own (or a superuser). A dedicated
  view-only user therefore cannot read the history of bills someone else owns,
  which proposal 0002 §5.2 tag provenance assumes it can. How to resolve that is
  open (#146); bill matching does not read history.

### Classifier

The cascade runs **rules → kNN → LLM** (k-nearest-neighbour, then a large
language model). Precedence is one table, which governs everywhere. It is
stated in full in proposal 0002 §5.1 (document conditions); proposal 0005 §6
points to it. In short:

| Tier | Source | Condition |
|------|--------|-----------|
| 1 | Creditor-ID rule (SEPA Gläubiger-ID) | Exact match |
| 2 | Document-keyed rule | Only with a confirmed correspondent association, `auto: true`, and passed shadow mode |
| 3 | Ambiguity flag (`AMAZON`, `PAYPAL` …) | Forces `?`: the row is never pre-marked |
| 4 | Memo-pattern rule | |
| 5 | kNN | Both gates pass |
| 6 | LLM tail | Optional; always `?` until shadow mode has measured its precision |

A rule's `priority` field orders rules **within** a tier only. Every rule has
an `auto` field: default `true`, except document-keyed rules, which default to
`false`; a rule with `auto: false` proposes but never pre-marks. The rule
builder reports conflicts between any two tiers on historical rows.

- **Rules.** A versioned, git-tracked file owned by the user, plus bundled
  packs. Rules may target a split specification; they are the only tier that
  may. Fixed split amounts are integer cents (`cents: 1250`), never a decimal
  value. Most user rules are **mined from history** and accepted by the user
  (proposal 0004): creditor-ID and memo-pattern candidates, scored on a held-out
  period, with `created-by: mined` and `mined_cutoff`. Mining never produces a
  split specification.

  In `autobook.pipeline.rules`: `load(path=None)` reads the rules file,
  `classify(row, rules, coa, *, knn=None, clearing_accounts=None,
  not_auto=frozenset())` decides one row, and
  `conflict_report(rows, rules, *, clearing_accounts=None, knn=None)` counts
  disagreements on history. `autobook rules accept` appends to the file, and `autobook
  propose` calls the engine for the pending rows (*Disposition*, *As built*).
  - *File.* TOML, `$XDG_CONFIG_HOME/autobook/rules.toml`
    (`~/.config/autobook/rules.toml` without it). It must be a regular file of
    the user with no permission for group or others; anything else is refused
    before it is parsed.

    ```toml
    version = 1
    ambiguity_flags = ["AMAZON", "PAYPAL"]  # tier 3: words of A-Z and 0-9

    [[rule]]
    id = "rewe"
    source = "Aktiva:Bank:Girokonto"
    sign = "out"
    match = { pattern = '^REWE(?!\w)' }
    target = "Ausgaben:Lebensmittel"
    priority = 0
    auto = true
    created-by = "user"

    [[rule]]
    id = "versicherung-bundle"
    match = { creditor_id = "DE98ZZZ09999999999" }
    splits = [
      { account = "Ausgaben:Versicherung:Haftpflicht", type = "fixed", cents = 1250 },
      { account = "Ausgaben:Versicherung:Hausrat", type = "remainder" },
    ]

    [[rule]]
    id = "mined-0007"
    source = "Aktiva:Bank:Girokonto"
    sign = "out"
    match = { pattern = '^ZETA\ MARKT(?!\w)' }
    target = "Ausgaben:Lebensmittel"
    created-by = "mined"
    mined_cutoff = 2025-03-31
    held_out = { coverage = 40, correct = 40 }

    [[rule]]
    id = "broker-trade"
    kind = "trade"
    source = "Aktiva:Broker:Verrechnung"
    match = { pattern = '^WERTPAPIERKAUF(?!\w)' }
    ```

  - *Keys.* At the top: `version` (required, `1`), `ambiguity_flags` and the
    `[[rule]]` tables. Per rule:

    | Key | Value |
    |-----|-------|
    | `id` | Required, unique, `[a-z0-9][a-z0-9-]*` |
    | `match` | Required. Exactly one of `pattern` (tier 4, the rule-pattern language of proposal 0005 section 6.1) and `creditor_id` (tier 1, a SEPA creditor identifier in upper case without spaces; a German ID has exactly 18 characters) |
    | `target` | An account in colon form. Exactly one of `target` and `splits`, except in a trade rule |
    | `splits` | A non-empty list of `{ account, type = "fixed", cents }` (a positive integer) and at most one `{ account, type = "remainder" }` |
    | `source` | Optional account; absent means any. Required for a mined and for a trade rule |
    | `sign` | Optional, `"out"` or `"in"`; absent means either. Required for a mined rule |
    | `priority` | Optional integer, default `0` |
    | `auto` | Optional boolean, default `true` |
    | `created-by` | Optional: `"user"` (default), `"mined"` or `"llm"` |
    | `mined_cutoff` | Optional TOML local date: where the held-out period started |
    | `held_out` | Optional `{ coverage, correct }`, integer counts, `correct <= coverage` |
    | `kind` | Absent, or `"trade"`: a trade rule has a `source`, matches by `pattern` only and has no `target` and no `splits` |

    An unknown key is refused, so a document-keyed condition (tier 2, deferred,
    #182) is too. Any fault refuses the whole file; the error names the rule's
    position (from 1), its id and the field, never a pattern or a creditor ID,
    and for a TOML syntax error the line. Accounts are not checked at load.
  - *Row.* Source account, sign, date, amount in integer cents (a magnitude),
    currency, normalised token and creditor ID. `row_from_memo` takes the last
    two from the raw memo, the creditor ID through the miner's extractor
    (`mining.read_creditor_id`).
  - *Result.* Either one `account`, or for a split the `postings` (source first,
    ledger signs, summing to zero); `method` (`rule` or `knn`), `rule_id` (the
    first in the file where several rules agree), `pre_markable`, `trade_line`.
    A queued row has none of the destination fields, only a `queue_reason`: a
    code and the ids of the rules involved.
  - *Order.* Trade recognition first (below), then tier 1, the flag, tier 4 and
    the caller's kNN result; tiers 2 and 6 are empty. Within a tier only the
    matching rules of the highest `priority` present count, and if their targets
    differ the row is queued (`rules-disagree`). A flagged token is never
    pre-marked below tier 1, though the proposal is still shown. A rule with
    `auto = false`, or whose id the caller lists in `not_auto`, never pre-marks;
    where several rules agree on a row, one such rule is enough to hold it back.
  - *Queued instead of proposed* (the next tier is not asked): a split that
    cannot sum exactly to the amount, fixed postings over it included, or whose
    remainder posting would get 0 cents (`split-mismatch`); a destination, any
    posting of a split included, that is the row's source account (`destination-is-source`), is a clearing account
    reached without a trade rule (`clearing-account`), is not open on the row's
    date (`account-not-open`) or does not allow its currency
    (`currency-not-allowed`). This holds for a kNN account too.
  - *Trade lines* (proposal 0005 sections 6 and 18.1). A line a trade rule
    matches goes to the active clearing account given for its source, never
    elsewhere. It is queued, still as a trade line, when the source has none
    (`no-clearing-account`), when the token carries a flag (`ambiguity-flag`),
    when a creditor-ID or memo-pattern rule that would otherwise decide it names
    anything else (`trade-conflict`), or when the clearing account is not open or
    does not allow the currency. kNN plays no part. The rest of section 18.1
    (matching, claims, evidence screens, retired clearing accounts) is S1's
    (#127).
  - *Conflict report.* Over the miner's `MiningRow`s: for every row two matching
    rules would book differently, whatever their priority, the count per pair of
    rule ids and per pair of tiers. With `knn` (the caller's kNN result for a
    row, usually a leave-one-out query), an accepted prediction that names
    another account than a matching rule counts per rule id and per pair of
    tiers too (`knn` is a tier there). Counts and rule ids only. The flag
    proposes no account, so it is not counted.
- **kNN.** Character n-gram TF-IDF (term frequency–inverse document frequency;
  `char_wb`, 3–5) over the user's own corpus, one index per
  `(source_account, sign)`, cosine distance, exponential recency decay
  (~18-month half-life), rebuilt every run in-process. A prediction is accepted
  only if the **nearest-neighbour distance** is within its cutoff **and** the
  **vote margin** clears its threshold. Corpus rows are tagged `observed` or
  `corrected`; nothing else can enter.

  In `autobook.pipeline.classifier`: `index_rows(corpus, normaliser)` turns a
  corpus into `IndexRow`s (one per corpus row, token and `normaliser_version`
  from `Normaliser.normalise`, `provenance` copied from the corpus row);
  `KnnIndex.build(rows, *, max_distance, min_margin, half_life_days=HALF_LIFE_DAYS)`
  fits one `TfidfVectorizer` per `(source_account, sign)`;
  `KnnIndex.query(token, source_account, sign, *, as_of, normaliser_version,
  exclude=None)` returns a `KnnResult` (`account`, `candidate`,
  `nearest_distance`, `margin`, `share`, `failed_gates`, and `accepted`). A query
  never sees another partition, and is compared with every row of its own.
  - *Distance.* Measured over every n-gram of the query, including those no row
    of the partition contains. A word repeated in a token counts once, in the
    query as in every indexed token, so repeating a known word cannot move a
    query closer to history. Each distinct n-gram, counted `c` times over the
    query's distinct words, weighs `(1 + ln c) * idf`, with scikit-learn's smooth idf on the
    partition's counts: `ln((1 + n) / (1 + df)) + 1` for `n` rows of which `df`
    contain the n-gram. The idf of one that no row contains is therefore
    `ln(1 + n) + 1`, the idf a term no row contains would get. The query is
    L2-normalised over all of its n-grams, and its distance to a row is one minus
    its dot product with the row's fitted (L2-normalised) vector. Text that
    history never contained matches no row but still counts in the query's
    length, so it moves the query away from history.
    `TfidfVectorizer.transform` alone would drop it: a known merchant followed by
    new words would score as an exact match. A query whose n-grams are all unseen
    is at distance `1` from every row. Distance is clamped to `[0, 1]`, and a
    distance under `1e-9` (rounding noise on identical vectors) is read as `0`.
    Without `exclude`, a query whose n-grams are all known gets the plain cosine
    distance, and an exact token match is at distance `0`, so it passes even
    `max_distance = 0`. With `exclude`, neither is guaranteed (see *`exclude`*).
  - *Vote.* Every row at or below the 15th smallest distance votes (every row,
    in a partition of fewer than 15). Rows tied with the 15th all vote, so a
    group of identical memos votes as a whole and recency decides among them:
    the result depends on the set of rows, not on the order they were given in.
    A voter's weight is `(1 - distance) * 0.5 ** (age_days / half_life_days)`,
    with `age_days = max(0, (as_of - post_date).days)` and
    `HALF_LIFE_DAYS = 548` (18 months). An account's *share* is its weight over
    the total weight; the candidate is the account with the largest share (on an
    exact tie, the smaller path tuple); *margin* is
    `share(candidate) - share(runner-up)`, with a runner-up of `0` when only one
    account voted and a margin of `0` when the total weight is `0`.
  - *Gates.* Distance passes iff `nearest_distance <= max_distance`; margin passes
    iff `margin >= min_margin`. Both are evaluated and every failure is listed in
    `failed_gates`; `account` is set only when the set is empty. A partition with
    no rows, or an empty token, gives `nearest_distance = None` and
    `{"distance"}`. Thresholds are required, have no default, and are validated
    (`0 <= max_distance < 1`, `0 < min_margin <= 1`), so a tie is never accepted.
    The distance gate is `<=`, not a strict "under the cutoff": distances take
    continuous values apart from exactly `0` and `1`, and `max_distance < 1`, so
    the two differ only at `max_distance = 0`, where `<=` means "exact matches
    only" and `<` would mean "nothing ever passes".
  - *`exclude`.* A leave-one-out that does not rebuild the index, for the
    backtest: the query is measured as if one row equal to `exclude` were not in
    history. That row is taken out before the voters are chosen, and out of the
    query's idf (`n` and the `df` of each of its n-grams are one lower, so an
    n-gram only that row contains weighs as unseen). The other rows are not
    refitted: their vectors keep the idf fitted with the row in, so a
    leave-one-out distance is exact on the query's side only. As a result, a
    remaining row with the query's own token is usually a little above distance
    `0`, not at it: one row fewer changes an n-gram's idf by an amount that
    depends on its `df`, so when the query's n-grams have different `df`, its
    weights are no longer proportional to that row's. With `BEISPIELMARKT` twice
    and `BEISPIEL GMBH` in one partition, `BEISPIELMARKT` with one of its rows
    excluded is at `0.000877` from the other, above the `1e-9` snap, so a
    leave-one-out of a repeated merchant can fail `max_distance = 0`. An
    `exclude` that the query's partition does not hold (no such row, or a row of
    another `(source_account, sign)`) raises `KnnError` before any result is
    returned: a leave-one-out that left nothing out would score the row against
    itself.
  - *Provenance and version.* `IndexRow` refuses any provenance but `observed` or
    `corrected` when built, and `build` checks every row again; both raise
    `KnnError`, and no partial index exists. `index_rows` copies each corpus
    row's provenance rather than setting one, so the check sees the real value.
    `build` takes only `IndexRow` itself, not a subclass, and the checks require
    exact `str` and `tuple` field types, so neither a subclass nor a field with
    its own `__eq__` can pass the check; `query` checks an `exclude` row the same
    way. One index holds one `normaliser_version` (`build` raises on a mix;
    `query` raises on a version other than the index's). The index is rebuilt
    every run and never persisted, so it has no version of its own yet; that
    arrives with the version tuple.
- **LLM tail.** Through the model adapter only. The label space is the live
  account list, generated from the ledger at run time (the `coa` contract) and
  never written into the steering document. The answer is validated against it:
  output outside it is rejected, and so are accounts not open on the line's
  date, accounts whose `open` directive does not allow the line's currency, and
  accounts under the Equity root. Temperature is pinned to 0, and the model ID
  is recorded in the version tuple. An LLM proposal is always `?` until shadow
  mode has measured per-method precision for `method=llm`; only then may a
  threshold pre-mark LLM rows. Optional: running with no language model at all
  is a first-class configuration.

A row nothing accepts goes to `queue`. kNN and the LLM return a single account,
never a split.

**Category indirection.** Bundled packs map patterns to semantic categories
(`groceries`, `insurance`), not accounts. A per-user category → account mapping
binds them, derived from history and confirmed by the user.

### Model adapter

The redaction boundary. Accepts a normalised merchant token, amount and sign;
cannot be handed a raw memo, an IBAN or document content by its type signature.
The account list is sent as **numeric indices**, mapped back to accounts
locally; account names never cross. OpenAI-compatible with a configurable
`base_url`; credentials from the Secret Service. Absent entirely in no-AI mode.
Like the paperless client, it uses the standard library or an HTTP library whose
licence is compatible with GPLv2 (ADR-0005).

The default backend is **local** (Ollama, llama.cpp …). A remote backend is
opt-in, and then receives a token only when it matches a rule-pack entry or the
user's allowlist of business names; for any other token the LLM abstains and the
row is queued.

### Disposition

Assigns each row exactly one of `create | create_split | match_existing |
out_of_scope | queue`. Out-of-scope rows (lines a phase of proposal 0005 §18
would book before its build step lands, and investment-statement events that S2
leaves to an applied cash line; S1 settlement lines are ordinary lines) are recorded and visible but excluded from the queue and
from coverage and drift metrics — except a row on a multi-currency source
account, which stays in the review (`m`, `s`; no create) while still
excluded from the metrics (proposal 0005 §7), and a row the FX-leg gate
holds back on any source, which is shown with `m` when it has a candidate
and for an evidence-only decision on its exact candidates and settlement
evidence (no create; proposal 0005 §7, §18.1).

**`queue`** means the row is shown for review as `?`, neither booked nor lost,
and counted as outstanding in the balance check. A queued row carries its
reason: confidence under threshold; no rule and a kNN distance over the cutoff;
the proposed account not open on the line's date; a currency the account does
not allow; an ambiguous match; a pending transfer; "transfer amounts disagree",
"counterpart not bookable" or "ambiguous transfer" (*Correlator*, above). A
payment whose parts change every period (a loan instalment's interest and
principal) cannot be split from the statement line and is queued. If the user
writes that entry by hand, the line resolves as `match_existing`.

**`match_existing`** means the line is already in the ledger: the user wrote it
by hand, or it is the second side of a transfer. The search looks in the row's
**source** account for a posting with the same amount and the same currency within ±5 days, among
entries not already claimed for that source account. An entry is *claimed for a
source account* when a staged row of that account created it or matched it;
another pending, approved or applied row of that account refers to the entry (a row never excludes its own candidate; a rejected or skipped row releases its claim) through `matched_entry` from proposal on, and through
`applied_entry` once validated; both count, so two pending rows cannot claim the
same entry. An `autobook-id` alone does
not exclude an entry: the first side of a transfer creates an entry that is
claimed for its own account only, so the second side's search in the other
account finds it and matches it once. Whether the user has asserted a balance since does not matter.
One candidate: nothing is created, and staging records in `matched_entry` the matched entry's
`autobook-id` if it has one, otherwise its content hash (section 5.1). More than one: the row is queued. The search
never guesses. None: the line goes on to classification, and the second side of a
pending transfer is queued (*Correlator*, above).

Nothing is written to a matched entry; it is in a file Autobook does not own.
Only entries dated after the source account's **bookmark** are candidates, and those
it lists as in transit; everything else on or before it is already evidenced
(proposal 0005 §11.3). Claims
live as long as the claiming line's statement is open. If the user edits a
matched entry while its statement is open, its hash changes and the row no
longer finds it: the row returns to `pending` with a new revision, its claim
goes, and the next `propose` searches again. A doubled or missing booking
that this leaves keeps the statement's closing balance unasserted, so the
statement cannot complete until the user corrects the ledger. After
completion, an edit is the user's, and `autobook status` reports that the
reconciled period changed (proposal 0005 §8.2).

**As built (#319, #320, #128, #317, #279).** `pipeline/disposition.py` searches, classifies,
pairs and screens the pending rows, and `autobook propose` runs it on every call, after
admission, in the same transaction and on the same ledger load: every `pending` row, of
this call's statements or an earlier one's, but a row whose `match_source` is `chosen` or
`rebound`. The step writes no other row. Of the decision columns it writes the match its
search finds, the `revision` (*Revisions*, below) and `human_correction`, the last only to
take out what a row without a kept edit no longer needs (*A kept edit*, below).

- **A skipped row returns** (proposal 0005 §7: `s` means "not now"). Before admission,
  `propose` makes every `skipped` row `pending` again, whatever its `disposition`, with a
  new revision, so a review that shows the older one is stale (exit 3). Its `matched_entry`
  and `match_source` are cleared: it claimed nothing while it was skipped. From there it is
  a pending row like any other, searched, classified, paired and screened with them, so
  that a line the user has meanwhile booked by hand finds that entry, and the order of the
  search (post date, then proposal ID) decides between it and another line. It returns with
  the account or split typed over it: where `human_correction` holds `saved`, a `kept_edit`
  beside it is taken out, and it is a row with a kept edit. `rejected` rows are left as
  they are: only `autobook resolve --reject` gives that status (proposal 0005 section
  10.4; #303), and it is not built, nor is the search section 11.2 asks for on such a
  row (#38). So are `approved`, `applied` and `unverified` ones. Every row is shown
  as `?`, since nothing is pre-marked yet (#46).

- **The order** (proposal 0005 §7). (1) *Search* (*Correlator*): the rows above, without
  trade lines, each for its account, currency and amount within ±5 days, cut to the
  calendar. A row that its source account holds (**Holds** 1 to 3, below: not
  configured, more than one currency, or not open on the line's date or for its currency)
  is never matched and claims nothing: its search only tells whether an entry may be its
  line (`match_held`, *FX-leg gate*), and what a row with a kept edit is told of it. An
  earlier `search` match of
  any row above is dropped first, and the claims of those rows are left out, so their
  matches are found again from nothing and the result does not depend on an earlier run;
  so a new line with an earlier date can take a match nobody has confirmed. One candidate
  gives `match_existing`, with `matched_entry`, `match_source = search` and no proposal.
  A row the search queues is classified all the same, to show a proposal, and keeps the
  search's reason, unless the gate holds its own postings. Only the trade rules are read
  before the search, to tell the trade lines. A match is provisional until the gate has
  seen it (*FX-leg gate*, below).
  (2) *Classify* every row that is not matched, and *gate* the postings it would get.
  (3) *Pair* every
  `pending` and `approved` row, a pending one with its proposed postings and an approved
  one with those the user saved, which replaces `transfers_pending`. A row queued with a
  proposal, a trade line, a row the gate holds or whose match it dropped, and a row whose
  source account, or a source account it posts into, has other currencies than exactly
  the line's are not eligible. A `queue` result
  replaces a pending row's disposition and reason and keeps its proposal. A row the search
  queued is not eligible either, also without a proposal, so it keeps the search's reason.
  The pairing gives a status no part, but an approved row is to be booked whatever the
  pairing says of it, and nothing is written to it. So the reservations of an approved row
  that is eligible, of a configured account, stand also where the pairing queues it. And an
  eligible pending row is "pending transfer" if an approved row reserves its line, or if
  it would itself reserve the line of an approved row, whatever account that one is
  approved to: booking both would move that account twice for one line. Such a pending row
  reserves nothing, and the other rows are paired without it. A reason of the pairing
  itself, such as "transfer amounts disagree", comes first. Last, a row that is still to be
  booked and may be the other side of one the gate holds is queued (*Correlator*). (4)
  *Screen* the pending rows left create-eligible: a finding replaces `create` with `queue`
  and the screen's reason, and keeps the proposal and the reservations. An approved row is
  not screened here; apply screens again (#38).
- **The ledger.** `cli.py` hands the step `Reading.existing` of its one load, which it asks
  for the search and again for the screen's windows. A request it cannot answer (a sum
  that cannot be added exactly, or an entry it cannot carry, such as one with an unbooked
  cost) is exit 2, with a fixed message and nothing recorded. The request names no
  clearing or settlement account before #127.

- **Inputs, read before the staging store is opened and the ledger loads.** The rules file
  at its default path (none there means no rules) and the normaliser profiles. One that is
  there and is not accepted is exit 2, with the store untouched: an older one is not
  upgraded, and a missing one is not made. A refused rules file is told in the
  engine's own words, which quote no pattern, account or amount; for a refused profile
  the normaliser's words, which can quote paths and patterns, are not passed on.
- **The rules file, read again under the staging lock** (#361). First in the transaction
  of the call, before the ledger loads, `propose` reads it again. That read decides every
  row of the call and is the one `classifier_version` names; the first read decides none.
  `rules accept` holds the lock from before its append until its records are committed or
  its block is taken back (*`autobook rules accept`*), so no such call that still holds its
  transaction is half done in what is read. A file that is there and is not accepted
  then is exit 2 in the same words, whether or not the ledger loads, with nothing
  recorded; opening the store has by then made or upgraded it. The normaliser profiles are
  not read again: no Autobook command writes them. Limits: a `rules accept` whose
  transaction SQLite itself ended (a full disk) has given the lock up with its block still
  in the file until it takes the lock again for the take-back, and a `propose` in that gap
  can read the block. A block left in the file, by a kill or by a call that could not take
  it back, is read with the rest of the file. An editor is bound by no lock.
- **The cascade.** Each row goes through `rules.classify` with its kNN result and, as
  `not_auto`, the stale rules of the store (`rule_staleness.stale_from`). The kNN index is
  built only where the configuration sets `[knn]` (ch.8 section 8.8), from the `corpus`
  and `decide.corrected_rows`, under one normaliser version; a row is queried as of its
  own post date. One destination gives `create`; a split rule gives `create_split`, with
  the destination postings, not the source posting, in `proposed_splits`. A queued result
  gives `queue`, its `queue_reason` the engine's code, followed where rules are involved
  by `: ` and their IDs (`rules-disagree: a, b`). `confidence` is the kNN's vote share,
  and NULL for a rule. `pre_markable` has no column: the stale set, a rule's `auto` and the
  ambiguity flag of a row that is proposed are not recorded, and take effect once
  pre-marking is built (#46).
- **Holds** replace the disposition and the reason and keep the proposal. No held row is
  matched: one held by (1) to (3) is matched with nothing (*The order*, above), and a trade
  line is not searched. The first that applies counts. (1) The source account is not
  configured, though staging holds admitted
  statements for it: "the source account is not configured". A proposal such a row already
  has is left as it is, since the ledger is read for the configured sources only; the gate
  looks at it all the same. An `out_of_scope` one is classified again instead, since a
  rule put it there and no review lists it: it stays so while the gate excludes it, and
  otherwise is queued with what the rules say now. (2) The
  source account has more than one currency: "the source account has more than one
  currency", a trade line included. (3) The ledger, as loaded now, does not open the source
  account on the line's date, or its `open` does not declare the line's currency: "the source
  account is not open on the line's date", "the source account does not declare the line's
  currency". Admission checked both, but it does not run again for an admitted statement.
  (4) A trade line is queued by the engine,
  `no-clearing-account`, as no clearing account can be configured before #127. The first
  three go before `out_of_scope` as well. What a row with a kept edit is told stands beside
  the hold (below).
- **A kept edit** (proposal 0005 §7, *A user's edit survives*) is a `pending` row whose
  `human_correction` holds `saved`: the user typed that account or split, and has not
  withdrawn it. That is how a later step recognises such a row. **No rule or model decided
  what it proposes**, whatever its `method` and `rule_id` name.
  - The rules are asked only whether it is a **trade line**. If it is, the row is treated
    as any trade line and `human_correction` becomes NULL: a trade line's destination is
    never the user's to choose.
  - Otherwise the saved account is `proposed_account` with `create`, or the saved parts are
    `proposed_splits` with `create_split`, in place of the classifier's result. The
    FX-leg gate, the holds, the pairing with its reservation, the screen and the revision
    apply as to any proposal. `method`, `rule_id`, `confidence`, `classifier_version` and
    `normaliser_version` are not written: they describe the proposal the user corrected,
    and a new rule written there would be charged with a correction never made against it.
    So a changed or removed rule does not end the edit.
  - The gate treats it as **only proposed**: a leg it cannot book queues the row, "possible
    FX leg", and never makes it `out_of_scope`. A leg of unknown currency queues it,
    "destination currency unknown", and the user can accept it as proposed, having seen
    that, unless an entry that moves the account waits to be confirmed (below).
  - An account that cannot be booked on the row's date or in its currency queues the row
    with the engine's code (`account-not-open`, `currency-not-allowed`). The account stays
    proposed. The code follows the gate's reason where another part of a split has one
    ("destination currency unknown; account-not-open"): the user can accept an unknown
    currency, but `decide` refuses the file for a closed account. Only
    `currency-not-allowed` is left out for an account that the gate itself holds.
  - The search runs for it too, once the lines before it are settled. Where no hold of its
    source account applies, one entry that fits and moves **every** account that the edit
    moves, **net**, is the match, as for any row, and the record stays in case the entry
    goes. (An account whose parts cancel out is not moved, so no entry has to move it.)
    This goes before `account-not-open`: where the account was closed after the entry and
    before the line's date, the booking exists and nothing is created. An entry that does
    not move them all is not taken: the row is
    `queue` with the edit proposed, no `matched_entry` and no `match_held`, and it is not
    eligible for the pairing. It claims nothing, so the entry is free for the lines after
    it. That holds also for an entry that the FX-leg gate would hold or that moves more than
    one currency, and for a typed account that the gate holds: the user can still approve
    the row. An entry that **does** move every account typed and that the gate holds is an
    early match like any other: `match_held` is set, and `a` is refused (*Review file*
    shows the entry).
  - **What the row is told.** `decide` refuses `a` on such a row only where `match_held` is
    set, or where its source or its destination cannot be booked. Everywhere else nothing
    but `queue_reason` keeps the user from booking one payment twice. So it names **every**
    one of these that holds for the line, in this order, joined by `; ` and each once. None
    hides another:

    | What is known | Text |
    | --- | --- |
    | a hold of the source account, or else what the gate holds | the hold's reason, or the gate's |
    | the typed account cannot be booked | the engine's code |
    | one entry fits and does not move what the user typed | "the ledger already holds an entry of this amount that does not move the typed account" |
    | one entry fits and moves it, but the row is not matched, as a hold of its source account applies (**Holds** 1 to 3) | "the ledger already holds an entry of this amount that moves the typed account" |
    | several entries fit | "ambiguous match" |
    | an entry has a fault: its `autobook-id` is on another one too, an `unverified` row claims it, or it is trade evidence | the search's reason, by itself where the one entry that fits has it |
    | an entry that moves what the user typed is the match of another line, and nobody has confirmed that | "an entry of this amount that moves the typed account is matched to another line" |
    | the pairing has reasons to queue the row | each of them: "ambiguous transfer", "transfer amounts disagree", "counterpart not bookable", "pending transfer" |
    | the screen finds a side that is booked | each that holds: "the entry is claimed by an unverified row", "transfer amounts disagree" |

    - An entry that does not move what the user typed counts as one that fits whichever line
      comes first, so also where this run has matched it to another line, for nobody has
      confirmed that match. Once the user has, or a decided row claims the entry, it is
      settled, and the search tells of it no more.
    - An entry that does move it goes to the first line that fits it, as for any row. Whether
      a later line with that edit is the same transfer or another one, amount and date do not
      tell. So the later line is told of the entry, but it is paired and reserves its other
      side as if it were not.
    - A row that the pairing and the screen do not decide (the search, the gate or a hold
      of its source account queued it) is told what they **would** say if it alone
      were let in, with every other row as this run has it. An account that is not configured
      then comes last in the configuration order. Where the pairing would keep the row, it
      has nothing to say: the other side carries the reason.
    - The screen finds an entry with an `autobook-id` at any amount. One of the row's own
      amount that the reason tells of already is not told of a second time, as one whose
      amount disagrees. Once the user has confirmed another line's match to such an entry,
      the screen finds it until that match is applied, as for any row.
    - Telling changes nothing else: the row gets no match and no reservation by it and loses
      none, and no other row gets another result.
    - A row without a kept edit is told what the steps above say of it, where one reason can
      hide another.
  - A `pending` row whose record holds no `saved` has no edit: it is classified like any
    row, and `proposed` and `kept_edit` are taken out of the record (NULL where nothing is
    left). Where its source is not configured and it still proposes an edit the user has
    taken back, it is classified again instead of keeping that proposal.
- **Revisions.** A change of `disposition`, `queue_reason`, `proposed_account`,
  `proposed_splits`, `method`, `rule_id`, `matched_entry` or `match_source`, NULL
  included, of the legs held in `fx_gate`, or of `match_held`, raises the row's `revision`
  (as the return of a skipped row does, whatever comes of it), so a review written before it
  cannot approve the row. For the last two, NULL is the same as `[]` and as 0, and
  `match_held` does not count on a row whose `fx_gate` was NULL, as after an upgrade: `decide`
  reads it from the row, whatever the review showed. A change of `confidence`, of a version,
  or of what `fx_gate` records of accounts that are not open (*FX-leg gate*, *Stored*) is
  written without one. A run with nothing changed changes no proposal.
- **Versions.** `normaliser_version` is `Normaliser.version`. `classifier_version` is
  `<n>-<12 hex digits>`: `n` is `CLASSIFIER_VERSION`, raised when the code changes what is
  decided, and the digits are of a SHA-256 over the rules file's bytes and the kNN
  settings, the half-life included.

Not built: the LLM tail (#45); the trade screens (#127); payment providers (#233). An
account typed over in the review is searched only by the next `propose`, and only where the
edit is kept. What the search and the screen find is not stored by `propose`: `review-file`
finds it again, and records it with the review.

#### FX-leg gate

**As built (#128).** `pipeline/fx_gate.py` is the gate of proposal 0005 §7 (*A transfer
leg in another currency is caught without its counterpart*), a pure check outside the
precedence table: a row's postings, what is known of the accounts' currencies and who
decided the row go in; the legs it holds, and what they make of the row, come out. It
imports neither `beancount` nor numpy and scikit-learn. `propose` runs it after
classification and on an early match, `review-file` on the postings proposed for each row it
lists, and `decide` on the saved ones (*Review file*).
Apply has to run it again on its own load of the ledger (#38).

A **source account**, configured or with admitted statements in staging, has the union of
its configured currencies and those staging holds for it (declared, balance and line
currencies). Any **other asset or liability account** has the currencies of its `open`
directive. Accounts of the other roots, and clearing accounts (none before #127), are
never held. What counts is a row's net movement per account and currency: postings that
add up to zero in one move nothing there.

| The account | Result |
| --- | --- |
| does not carry the row's currency | FX leg |
| is a source of more than one currency, or any of the user's where the row's own source has several | two currencies |
| is not imported, and its `open` names no currency, or several with the row's among them | destination currency unknown |
| is any other | not held |

- **The row.** With an *FX leg* or *two currencies* it is `out_of_scope` where a
  **deciding rule** leads there (`auto`, not stale and not overridden by an ambiguity
  flag, so a creditor-ID rule also on a flagged line), and `queue`, "possible FX leg",
  where only a guess does: any other rule, or kNN. With nothing but *unknown* it is
  `queue`, "destination currency unknown". The holds for a source of several currencies
  and for one that is not configured go first; the result of such a row is stored all
  the same and bars a create in `decide`.
- **A discarded destination.** Where validation queues a row because its destination does
  not allow the line's currency, the engine says what it discarded
  (`Classification.discarded`) and the gate looks at that, before the queue reason of the
  engine applies. Of a split that validation queues, for whatever part, it looks at every
  part but one that no currency would make a destination, such as an account that is not
  open. It is evidence only: a row that stays queued has no proposal from it, and the
  review file names the account only in the gate's comment.
- **An `out_of_scope` row** has no `proposed_account`: `proposed_splits` holds every
  posting it would get, also a single one, and with them it counts as a counterpart, so
  the other side of the transfer is "counterpart not bookable". It reserves nothing, is
  not screened and is in no review. It is searched and gated again on every `propose`, so
  a changed rule or chart takes it out. Every `propose` that leaves such rows says on
  standard error how many bank lines the user has to book by hand, and separately how
  many an entry in the ledger may already be; nothing lists them.
- **The other side in another currency.** An *FX leg* or *two currencies* into an imported
  account says that money arrives there or leaves it, but no amount on this statement
  tells which line of that account is the other side. So every line of that account
  within ±5 days that moves it the same way is queued, "counterpart not bookable", and
  keeps its proposal where it has one (*Correlator*, above): the entry the user writes
  by hand books both sides, and neither line is to be proposed as a create beside it.
  The way is that of the net amount the held row posts there. For a row that goes there
  whole that means a line of the opposite sign, but a split can also take money out of
  the account on a payment. Where a source that is not configured any more left the leg
  without its postings, the opposite sign counts. This goes by the held row's own
  postings, a discarded destination's among them, not by those of an entry that may be
  its line. A leg of *unknown* currency names no imported account. A held row whose line
  an approved row books holds nothing. Once no leg leads there any more, the next
  `propose` decides those lines as before. A line whose result changes gets a new
  revision, so no review written before can approve it.
- **A held line booked from its other side.** The rule or guess that leads a line into a
  held account may be wrong, and the line be the other side of a transfer that a row of
  another account books. Where that row is pending, it is queued ("counterpart not
  bookable", *Correlator*): booking it would take the held line with it. Where it is
  `approved`, no run changes it, configured source account or not. The held line is then
  one the user need not book by hand, so it is not `out_of_scope` and not counted: it is
  `queue`, "pending transfer", after the gate's own reason where there is one ("possible
  FX leg; pending transfer").
- **An approved row books one line** in each other account of the user's that it posts
  into. So it takes one held line there at most, and the others stay as the gate has them.
  Its line, within ±5 days, is the first there is of:
  1. one that leads back to the approved row's account, where one of the two moves the
     other's amount (a held one has to lead back with the row's). They are the two sides
     of one transfer, so the result is the same whichever of them is approved;
  2. one of the reserved amount that the gate does not hold and nothing else books: still
     to be decided and no trade line, or skipped or rejected;
  3. a held one of the reserved amount: first one that no entry in the ledger may be, and
     then one that no deciding rule leads elsewhere.

  A matched line leads where its entry does, whatever its rule says. A line that is
  matched or approved has an entry of its own. It is another approved row's line only
  where the two are one transfer entered twice, that is, where its entry has no other
  line in the row's account: none that claims the entry too, and none, not approved
  itself, that leads back to the approved line.

  Between equals the nearest day counts, then the earliest. Several approved rows each
  take a line of their own where there are enough.
- **An early match is provisional.** A row with one candidate is not matched where the
  gate holds the candidate's postings or the row's own. It gets no `matched_entry` and
  claims nothing, and the search runs again without it until no match is dropped, so
  another row can take the entry. Where none does, `match_held` is set, the row is
  queued, "an entry already in the ledger needs your confirmation" where nothing else
  queues it, and `decide` refuses `a` on it. The same goes for a row the search itself
  queued over one candidate, if that moves more than one currency, whatever its accounts
  (a conversion, a payment abroad), or the gate would hold it: it keeps the search's
  reason if its own postings pass. The entry of such a row stands under it (*Review file*),
  to confirm with `m` where the row's offer allows that, as long as `review-file` still
  finds it. A row with several candidates is queued as "ambiguous match", which bars no
  `a`. Nor does an entry that does not move what the user typed for the row (*A kept
  edit*).
- **The reason of a held row** is the gate's, whatever the search found. Where
  `match_held` is set, the review file says in a comment that an entry may be the line.
  Several candidates set nothing, so their reason follows the gate's: "possible FX leg;
  ambiguous match". So does all that a row with a kept edit is told (*A kept edit*).
- **On an `out_of_scope` row** `match_held` is set for whatever the search found, several
  candidates included, so that `propose` does not ask for a line that is booked already,
  also where its source account is no longer configured.
- **Stored.** `proposals.fx_gate` holds the held legs, a JSON list of account,
  currency and result: `[]` where the gate ran and held none, NULL where it never ran. After
  them stand the accounts of a kept edit that the gate **did not judge, as they are not
  open** and the row is queued `account-not-open` for them: each marked `"not_open": true`,
  with the result the gate would have there, or `null` (#370). They are no legs and hold
  nothing. Only `review-file` reads them, to tell whether that has changed since (*Review
  file*).

### Batch gate

Decides whether anything is written at all: coverage below a rolling baseline,
LLM-fallback spike, unusual share of rarely used accounts, a changed version
tuple, paperless unreachable. Any of these writes nothing (except that a
refused `propose` still records the source holds its admission would raise,
proposal 0005 §9.3); the command exits with code 3 and the reason, and notifying the user is the driver's job. The
ledger is a text file and stays usable. Proposals stay pending.

A file that does not parse is no longer a batch-gate matter: the statement is
rejected whole at admission (exit code 7).

### Review file

Generates a `git rebase -i`-style text file listing the batch's in-scope rows.
`autobook review-file` writes it to standard output; the driver decides where
it lives and opens the editor. The file holds counterparty names, so it should
be private to the user and short-lived; `decide` and `apply` refuse (exit 5)
a review file that is not a regular file owned by the user with no group, other
or ACL access, on a tmpfs, ext2/3/4, xfs or btrfs file system, that is a symbolic
link, that changes or is replaced between the check and the read, or whose check
cannot be made (proposal 0005 §12). How a user who runs the commands by hand
creates such a file is in [6.1](06-runtime-view.md#61-an-interactive-booking-run).
Each row has a status: `a` accept, `?`
needs a decision, `s` skip, and
`m` on a listed candidate line for a chosen match: a row the
trade screens queued, a §7 FX confirmation, or any line of a multi-currency
source account (proposal 0005 §7, §8.2). A row may be booked as a **split
the user writes**: posting lines under it whose parts sum exactly to the bank
amount, the bank's own `.0` line unchanged; a loan instalment queued as
`previous_split` is offered with the last such split's accounts and amounts
to correct (proposal 0005 §12). Rows
that passed the gates are pre-marked `a`; everything else is `?`. **Saving the
file is the user's approval of every row marked `a` in the saved file**, with
the account, amount, currency and date shown. Every row shows its currency.
Nothing else reaches the ledger.

The file is parsed back **by ID, never by position**, strictly: an unknown ID,
an unknown status character, an account that is not open in the ledger or an
amount or currency that differs from staging aborts the whole parse with a line number. A split row's posting lines, the source posting first, carry the row's ID and a posting number; destination accounts may be changed and are checked against the live chart of accounts, the amounts of a split a rule proposed may not: a split with other amounts or parts is one the user writes
(exit code 5) and applies nothing. A row with a weak bill match carries a hint
line, nothing more. What was proposed and what was saved are both recorded per
row; corrections are recorded as `corrected` corpus rows. `autobook decide`
records the decisions to staging and writes nothing to the ledger; until the
writer exists (build step 5) that is all saving the file can do.

**As built (#32).** `pipeline/review_file.py` holds the renderer, `write_review_file`: typed
review rows in; the file and the review record it implies out, the same bytes for the same
rows. `may_premark` is the one place that decides `a`. `autobook review-file` reads the
pending queue (`staging.pending_queue`), loads the main ledger, searches it for each row
(*Entries under a row*, below), renders the rows, records the review (`reviews`) and
writes the file to standard output; from the first staging read to the record it is one
`BEGIN IMMEDIATE` transaction, and the review record is all it writes. The file is
written after the commit, so a review whose file could not be written is one nothing refers
to. It takes `--config` and, as `decide` does, refuses a store that belongs to another owned
file. It exits 1 when no row is pending, without reading the configuration or the ledger;
and 2 on a configuration, ledger or store error, or a row, or an entry under it, that it
cannot show, with a message that quotes nothing of a row but its proposal ID, where it has
one, and nothing of an entry but that it is the cause. Neither 1 nor 2 records anything.
`version_tuple` is NULL: no version gate exists yet (#46, which must treat such a review as
stale).

`propose` writes a classification or a match to staging (*Disposition*), and the FX-leg
gate's result, but no batch, rule-`auto` or ambiguity gate, so **every row the command
shows is `?`**, with its proposed account, `(split)` with its postings, or `(none)`, and
its candidate lines, none of them pre-marked. A row whose proposal the user has typed over
(a kept edit, or one taken back that `propose` has not yet replaced) has no `rule` or `knn`
comment and is never pre-marked: it shows what the user typed or, until the next `propose`,
what the user has already corrected. A row the FX-leg gate holds has R12's `FX gate:`
comment, which names each account, currency and result, and `may_premark` refuses a row with
such a leg whatever the other gates say.

That comment, the offer and `reviews.gate_results` hold **one result of the gate, the one in
force** (#370): that of the ledger and the configuration `review-file` has just loaded, not
the one `propose` stored, which a changed `open` or source currency may have overtaken. The
gate judges every posting proposed for the row, whether its account is open or not, as
`decide` does. So `decide` finds what the review showed, and refuses an unchanged `a` into a
leg the gate excludes. A row without a proposal, whose destination validation discarded, is
judged again on the accounts and currencies of its stored legs. A row on which the gate never
ran (`fx_gate` is NULL) is judged as well. The command does not store the result, which only
`propose` does, so the `queued:` line still gives the reason of the last `propose`. A row whose
deciding rule leads into a leg that the gate would now exclude is offered what a guess is,
`full` where it has an `m` line, until the next `propose` puts it out of scope.

The one exception is **a kept edit into an account that is not open, while nothing about it
has changed**. `propose` queues the row for such an account instead of having the gate judge
it, and records what the gate would say (*FX-leg gate*, *Stored*). While the same accounts are
not open, each with the same result, and the gate holds the same legs in the others, the
review shows what `propose` stored, so that it does not change without a change. `decide`
judges these accounts too: where it finds a leg in one, an unchanged `a` leaves the row as it
was. Once any of this changes, the whole result in force is shown, these accounts included.
On a row that an earlier version queued so, nothing is recorded. Until the next `propose`,
each account of its edit that is not open now counts as not open then, with the result it has
now. So a part without a stored leg that was closed only since, or a closed one that carries
another currency since, is not noticed; an unchanged `a` approves nothing there either.

A matched row is `(none)`; a row dispositioned
`out_of_scope` is not listed, although the review-file specification shows one for `m`, since
`a` on it is no create and staging records no kind of no-create row. The renderer covers
candidate lines, no-create, orphaned, trade and split rows, and refuses a `rejected` row;
of these the command feeds it candidate lines and split rows.

**Entries under a row** (#299). `correlator.find_shown` reads, through the reader's
`existing` contract, what the ledger holds of every listed row, also of one `propose`
searched less for (a row the pairing queued, one of a multi-currency source, one with a
kept edit):

- **`exact`**: the entries that move the row's source account by its amount and currency
  within 5 days, then those that move each other asset or liability account of its proposed
  postings by the net amount of the postings there; the source account first, the others in
  the order of the postings. Claim-blind: an entry another row claims is shown too. The parts
  of a split the user saved can add up to more cents in one account than a search of the
  contract names (2**63). There the entries of the account in those days are read at any
  amount, as a settlement window, and those of the row's amount are kept.
- **`transfer`**: what the amount-independent screen finds in the same accounts
  (*Correlation pass*), which hides an entry only where a validated claim does.
- The bookmark applies to both as it does in the search and the screen.

An entry has one line under the row, whatever finds it and however often: identical entries
share one, with their number. The line is `m` where the entry passes the match predicate in
the source account, else `e`: an entry found only in another account names that account in
its comment, and the screen's entry shows its own amount. Every review record of a row
whose offer takes `a` has both screens in `shown`, empty ones included, so that an
approval is bound to what the user saw (the specification, R3). An amount is written out in
full, however many digits it has. One that has more than a line of the file holds, as only a
plugin or a product in the ledger can give, ends the command (exit 2) rather than leave the
entry out. The review record holds an amount of more than 640 digits as `units`, also where
it is whole cents, which the specification gives as an integer: Python's limit on integers as
text, which JSON shares, can be set as low as that. The file shows the same either way.

With the lines a row has its offer. A row of a source account that holds more than one
currency, by the configuration or the statements admitted, takes `m`; so does a row the
FX-leg gate holds that has an `m` line. A `search` match on a line section 7 only offers
(`fx_offered`: the entry moves more than one currency, or the gate holds its postings) is
not proposed as the match.

**What the comments say of an entry.** The lines do not tell what an entry means for the
row, so comments do. None quotes an entry; one that names a line names it by its ID, and at
most five of them. And none names a decision that `decide` would refuse as the ledger, the
configuration and staging stand. So "m on `<line>` confirms it" names only the lines where
the row's offer allows `m`, that stand for one entry, of which the ledger holds no copy on
any date and which no other row claims. But for the comment of an offered match, the
specification lists none of these:

- A matched row whose entry an `m` line shows, but which **`a` does not confirm**. Where
  section 7 only offers the entry, on every such line, the comment is the specification's of
  an offered match (R4): "an entry already in the ledger may be this line: m on `<line>`
  confirms it; a books the line again", with what holds instead in place of either part.
  Where the ledger holds a copy of an entry that it does not only offer (one identical to it,
  or one with its `autobook-id` on any date), or another row claims either, it is "the entry
  this row was matched to (`<line>`) cannot be confirmed now:", then the way out (remove the
  copy, or run `autobook propose`, and review again) and what `a` does. Without the comment
  such a row would look like one that `a` confirms, since both show `(none)`, and an account
  typed there books the entry a second time.
- A matched row that `a` does confirm, where **another `m` line** stands beside that of its
  entry, such as one of an entry booked since, has "a confirms `<line>`, the entry this row
  was matched to": both lines look the same.
- A matched row whose entry is in the ledger, though no `m` line shows it (the bookmark
  accounts for it, or it does not fit the line any more), has "already in the ledger: typing
  an account and marking it a would book it twice".
- One whose match is lost, its identity resolving to no entry, has "the entry this row was
  matched to is not in the ledger any more: run `autobook propose` and review again before
  you approve the row", also where the entry as edited stands under it.
- A row without a match that has an `m` line with an entry no other row claims, such as one
  booked by hand after `propose` ran, has "an entry already in the ledger may be this line,
  and creating the row books it again:" and the way out. That is `m`, on the lines where
  `decide` takes it, as above. Where only a copy keeps `m` from a line, it is the removal of
  the copy, and the comment names that line, since the copy need not stand under the row;
  but it is `s` or `?` where another row claims one of the two, since the entry left would be
  that row's. Else it is another `propose`, which searches again, for a source that is not
  configured after configuring it again; and for a trade line, which `propose` matches to
  nothing, `s` or `?`. Where the queue reason tells of the entry already ("ambiguous match",
  for one), the comment only says which lines take `m`, if any does: "an entry already in the
  ledger may be this line: m on `<line>` confirms it". Where another row claims every such
  entry, the line is a second payment, and nothing is said.
- A row without a match that has an `e` line has "an entry already in the ledger may be the
  other side of this line, and creating the row books it again: if it is, mark the row s, or
  leave it at ?". An entry found only in a destination account queues no row, and one the
  screen finds queues only a row that `propose` saw it for, so this comment is written
  whatever the queue reason says, and whoever claims the entry.
- A row with `match_held` whose reason does not tell of the entry (one the gate holds, or of
  a source that is not configured) has "an entry already in the ledger may be this line, so a
  is refused, whatever the account: m on `<line>` confirms it; else mark it s, or leave it at
  ?", without the `m` where `decide` would not take it. Where the gate no longer holds the
  row, and the entry is not one that section 7 only offers, no line takes `m`, for nothing is
  left to confirm. The way out is then "run `autobook propose`, which searches the ledger for
  this line again, and review again": that matches the entry. `propose` matches no line of a
  source that is not configured, so there it is "to confirm the entry, configure the source
  account again, run `autobook propose` and review again".

`may_premark` writes `a` only where every gate is recorded as passed (batch, FX-leg, no
`auto: false` rule, no ambiguity flag, not queued), the method is `rule` or `knn`, every
destination is named (not empty) and is not the source account, the source is known to
hold one currency, and the row is `pending` or `approved`. The account `a` approves is the
one the file shows, so a row is `?` where escaping (R11) would show the destination, a
split posting's account, the source account, a kNN candidate or the currency other than as
proposed, or where an account reads as one of the account column's placeholders
(`(none)`, `(split)`, `(orphaned match)`). A staged account named like one of them, which
Beancount cannot open, is shown as `(none)`, on the row and on a part of a proposed split,
so that the file saved unchanged is accepted, and a comment on what `a` needs asks for "an
account" there, not for "another account". `decide` also takes the name as an older review
shows it, as spelled, for left as written. `may_premark` never writes `a` for a split the
rules tier did not propose (kNN and the LLM name one account), a no-create, orphaned or
paused row, a §7 FX confirmation, a trade line, a row with settlement evidence, or a
create over an entry shown under the row; the only candidate line `a` stands beside is the
`search` match it confirms. A `search` match on a line §7 offers (`fx_offered`) is
provisional: it is never named in `held_match`, so the row is `?` and `a` on it is a
create, and only `m` confirms that entry.

Under R5, `u` is written again on a line the judgement in force covers wherever the
specification allows it. A line of settlement evidence is one whose entries the review
records in `shown.settlement`, whether or not the row says the evidence defers an
assertion, because `decide` takes the judgement lines from that record.

**The ledger is loaded** (proposal 0005 §4.2), as `propose` loads it, so its plugins run.
The rows' own columns are shown as staging records them, and `decide`'s strict parser checks
every saved account against the live chart.

The format is proposal 0005 §12's; every rule of its bytes and lines is the
[review-file specification](../specs/review-file/v1.md)'s: framing and encoding (R7), the
header (R8), row IDs (R9), columns and layout (R10), echoed text (R11), the comment lines
(R12) and errors (R13). The limits are `MAX_FILE_BYTES` and `MAX_LINE_BYTES` in
`pipeline/review_file.py`, which the parser reads. `review-file` also refuses the review
(exit 2) where a row or candidate line would need more than 10,000 posting lines (R9), so
it writes no line number its own parser cannot read. Where the code differs from the
specification, or does what it leaves undecided, its *Open questions* say so (41 to 43,
58, 62 to 65), but for two things. The renderer takes numbers only for the document hint,
and D3 (#41) brings it to the form that the document coming with it gives (R12). And the
comments about an entry that the specification does not list (*Entries under a row*) are
written after the `queued:` line's place, but for those of a matched entry that an `m` line
shows, which take the place of an offered match's.

- **`reviews.gate_results`** is keyed by proposal ID, one list per listed row with one
  object per FX leg the file shows: `{"account": […], "currency": "…", "result": "…"}`;
  `[]` where none is shown. `reviews.baselines` is the specification's (R3).

**As built (#194, #195).** `autobook decide --from FILE [--check] [--config PATH]` first
checks the file handed back (`pipeline/handback.py`, below), then loads the main ledger as
`propose` does, for its chart of accounts, reads the file, and records its decisions to
staging in one `BEGIN IMMEDIATE` transaction begun before the first staging read. In it, a
store that belongs to another owned file than the configuration's is refused (exit 2, *One
store per owned file*) before any row is read; `decide` never binds an unbound store. It
writes no ledger. `--check` does everything but the write. It exits 0 when the decisions
are recorded; 3 for a file with no header, with a header that names no recorded
review, or with a row that is not in that review or was proposed again since; 5 for a file
that does not parse or a decision R4 refuses, with the line number (the row ID where the
refusal is of a row the file does not list) or that the hand-back check refuses, with the
reason; 2 for a configuration, ledger or store error, or a `FILE` whose first `lstat`
fails with `ENOENT`, `ENOTDIR` or `ENAMETOOLONG`. Every refusal records nothing, and no
message quotes the file. The framing and the header are checked before staging is opened,
and `decide` opens the store as it is: it creates none and upgrades no version 1 store,
which holds no review (exit 3). So a refusal and `--check` leave the store byte-identical.

- `pipeline/handback.py` is the hand-back check of proposal 0005 section 12, in two
  steps. The first is the command's first step, before the configuration, the ledger and
  staging: `lstat` refuses anything but a regular file without opening it; the file is
  opened once (`O_NOFOLLOW | O_NONBLOCK`), and the open descriptor must be a regular
  file of the user's, with mode `& 0o077` zero, no POSIX ACL entry beyond the three base
  ones (one the mask disables included) and no NFSv4 ACL, on tmpfs, ext2/3/4, xfs or
  btrfs. The type is that of the descriptor's mount, by name (its `mnt_id` in
  `/proc/self/fdinfo`, looked up in `/proc/self/mountinfo`), not the `fstatfs` value that
  section 12 names: Python has no `os.fstatfs`, and `ctypes` would leave a library open at
  a closed standard descriptor. The second reads the file through that
  descriptor and refuses it if its owner, mode, size, modification or change time differ,
  or the path no longer names the same device and inode. A check that cannot be made
  refuses, except where the first `lstat` fails with `ENOENT`, `ENOTDIR` or
  `ENAMETOOLONG`: that counts as no file handed back, and is exit 2 for `decide` and
  `rules accept`. The writer lock that section 12 puts between the two steps is not built
  (#38): a `decide` running at the same time is not waited for before the file is read.
- `pipeline/review_parser.py` is the parser: a pure function from the file's bytes and the
  typed facts of staging, the review record and the chart of accounts to one decision for
  each listed row, or the first error. It reads every row kind of proposal 0005 section 12
  and the specification: split posting lines, candidate lines and `m`, trade lines,
  `unverified` rows and `u`.
- `pipeline/decide.py` applies the specification's decide table (R4, with `s`, `a`
  and `?` on `unverified` rows) and writes `status`, `approved_account`,
  `approved_splits`, `human_correction`, `revision`, `matched_entry`, `match_source`,
  for a rebind `applied_entry`, and `approved` in `reviews.baselines`. A row the file omits,
  or no longer marks, is withdrawn only where it is `approved`.
- An account column left as `review-file` wrote it is the staged account, never the shown
  text read back, which escaping may have changed. That holds for an untouched part of a
  split the user writes too, the one with the proposed part's number, but where two parts of
  the proposal are shown alike with different accounts: such a column is read as text (the
  specification, R11). `a` with the row's account typed over is a create
  to the typed account, never a confirm of the match the review proposed (the
  specification, C129), and that account must be open on the row's date and allow its
  currency (L1). An `a` that names no account and confirms nothing is refused; on a row that
  holds a match the message says that `a` does not confirm the entry and points to the
  comment above the row, rather than ask for an account, which would book the entry again.
- A **split the user writes** (proposal 0005 section 12) is `(split)` in a row's account
  column with posting lines that are not a proposed split's as staged: the `.0` source
  posting exactly as staged, then two parts or more numbered without gaps, each a
  non-zero amount in whole cents in the row's currency, to an account of the chart that
  is neither the source account nor under Equity, summing to exactly minus the source
  posting in integer cents. Only a row offered `full` or `no_chosen_match` that is no
  trade line may have one, and never with a match. A row the FX-leg gate only queued is no
  exception (proposal 0005 section 12): the gate checks its saved parts (below). `a`
  records the parts of an approved split in `approved_splits`.
- A create marked `a` whose source account the ledger has since closed, or whose `open`
  no longer names the row's currency, is queued, not approved: the file cannot change the
  source account, so it refuses nothing.
- The **FX-leg gate** (*Disposition*) runs on the saved postings of every row that is not
  `applied` and whose `a` is a create, the reapproval of an `unverified` create included; an
  `a` that confirms a match books nothing, and the gate does not judge it. It runs with the
  chart as loaded now, the configured currencies and those staging holds, and compares with
  `reviews.gate_results` of the named review:

  | The row | `decide` |
  | --- | --- |
  | an account typed over; an FX leg or two currencies | refuses the file (exit 5) |
  | an account typed over; destination currency unknown, not shown by the review | leaves it `pending` with no approval, keeps the edit in `human_correction`, says so, and records the rest |
  | nothing typed; the result shown, "possible FX leg" | refuses the file (exit 5) |
  | nothing typed; the result shown, destination currency unknown | approves it: the user saw the result |
  | nothing typed; another result than shown | leaves the row as it was, an approved one approved, says so and how to go on, and records the rest; the currency check of `a` comes after this. An approval of other postings than the file saves is withdrawn instead (`pending`), since the file replaces it, and that is said |
  | `match_held`, typed over or not | refuses the file (exit 5): the entry has to be confirmed first |

  `?` and `s` are accepted. The second case does not depend on the review holding
  `shown` (R3). The refusal of an unchanged "possible FX leg" follows proposal 0005 §12;
  the specification's L1 does not name it (#219). A row staged before version 6 has no
  `match_held` until the next `propose`. There `decide` takes the search's queue reason
  "the entry moves more than one currency" for it, so a review of such a row, written
  before the upgrade or after it, approves no create beside that entry.
- A `match` that re-asserts the match the review held (`held_match` `chosen` or
  `rebound`: the pre-marked `m`, or a held match) is refused (exit 5) unless the row is
  still `approved` and holds that match (G2): an older review never overrides a later
  decision that kept the row's revision.
- `human_correction` is NULL where the saved destination is the proposed one, else
  `{"proposed": …, "saved": …}`, each an account's path components, a split's posting
  list, or `null`. A rebind adds `matched_entry`, `match_source` and `applied_entry`, the
  match it replaced. `proposed` is always what the **classifier** had proposed. A `pending`
  row with `saved` has a **kept edit**, which `propose` proposes the row with
  (*Disposition*), so its `proposed_account` is then the user's own. For such a row, and
  for one that has had such an edit:
  - `proposed` is carried over from the record, never read from the proposal.
  - `saved` is the destination the file gives the row, typed over or, for `a`, shown
    unedited, and is left out where that is `proposed`: there is no correction, but
    `proposed` stays. `s` approves nothing, so where nothing is typed over, `saved`
    is the edit the row has, whatever the row shows: none where it is matched, and the
    classifier's account where `propose` has not yet proposed it with the edit. Typing the
    edit again is then no second correction.
  - **`kept_edit`**, in the form of `saved`, holds the edit the row had, once the row is
    decided and the result is not itself a kept edit. Later decisions carry it along.
    Only a row that had a kept edit has it.
  - A withdrawal leaves the row `pending`: it makes `kept_edit` the `saved` one again and
    removes the member. A row without it is cleared.
  - **An edit typed back is over.** Once the user has typed back what the classifier had
    proposed, the record has `kept_edit` and no `saved`, and `s` leaves it so. (That
    of a confirmed match has no `saved` either, but such a match ends no edit.) Only `?`
    directly on that approval brings the edit back, since it takes back that very decision.
    Another account typed over, and a match, make `kept_edit` `null`: the row has had an
    edit, and none is left for a withdrawal to bring back. Until the next `propose` the row
    still shows what the user had typed, and `a` on that, unedited, makes it the edit again,
    which is no further correction.
  - A match the user confirms or chooses, and a rebind, save no destination; they keep
    `proposed` and `kept_edit`. So does the withdrawal of a rebind that repaired an
    `applied` row, which leaves it `applied`.
- `proposals.proposed_splits` and `approved_splits` hold the destination postings of a
  split, `[{"account": […], "amount_cents": 1250}, …]`, with the ledger's sign, in the
  row's currency. `review-file` shows a split stored in this form. `propose` writes
  `proposed_splits` for a line a split rule decides.
- `decide.corrected_rows` gives the `approved` and `applied` rows whose saved destination
  is not the one the classifier proposed as kNN index rows with provenance `corrected`. Of
  a row with `kept_edit` that is one whose record has `saved`; of any other, one whose
  `approved_account` is not its `proposed_account`, or that had a split proposed. A split
  saved has no one destination and gives none. `propose` adds them to its kNN index
  (*Disposition*).

**What `decide` asks the ledger** (#299). An approval is bound to the entries the review
showed: `decide` takes them from the review record and computes none again. It judges the
entry a row matches, or holds as its match, and, where an `a` would create the row, each
entry the review showed as one section 7 only offers. It judges them against the ledger as
loaded now, and refuses the file (exit 5) otherwise:

- `m`, or an `a` that confirms, needs the entry of that identity to be there once (a held
  match: no more often than the review counted), with the review fingerprint shown, passing
  the line's match predicate, and claimed by no other row of the source account and currency
  once the whole file is recorded (G2). So an entry edited, deleted, copied or claimed since
  the review is not confirmed, and two `m` cannot take one entry; a claim the same file
  releases is free.
- While a row's match is **lost**, its identity resolving to no entry, no file approves the
  row (G4). A file that books nothing is accepted, and where it clears the match or
  releases the claim the row gets a new revision, so no older review can approve it.
- A create over a `search` match the review did not show as proposed is refused (G3),
  except where every `m` line holding the entry had `fx_offered`.
- Every `a` that would record a create is refused (G5) where an entry on an `m` line with
  `fx_offered` is still in the ledger as shown and section 7 no longer only offers it,
  whatever the row's status and match by then, and also where the account was typed over.
  An edit that changes a search is kept instead. The message says how to get a new review
  that lists the row, by the row's status. Only for such an `a` is the ledger searched for
  these entries. So over a ledger that loads but cannot be searched, that file ends with
  exit 2, while one that creates nothing for the row is not held up by G5.
- A create over candidate lines records what was shown (R3), edited or deleted since or
  not; the second search before writing is apply's (#38).

`approved` in `reviews.baselines` holds what the decision approved, in the record of the
file's review only; a decision that ends an approval makes it null in every record of the
row.

**What `decide` does not do yet.**

- It refuses (exit 5) a file that marks `u`: nothing keeps the judgement (R5) yet, which
  the trade screens need (#127). `decide.record` takes typed decisions, without a ledger,
  and records a rebind. So the specification's L4, which refuses a `u` on an `unverified`
  row only on some of its lines, decides no file yet (*Open questions*, question 62).
- It compares a `create` on an `unverified` row with the destination staging holds, the
  approved one or else the proposed one, not with the booked one that the specification
  calls the stored destination (R4): staging holds no booked postings (#38; question 63).
- No version gate (#46): `version_tuple` is NULL and nothing is compared. The place marked
  for the gate is before the parse; the specification puts it after (R4, *Order of the
  checks*; question 65).
- Some checks against the ledger are not made: no claim is found orphaned.
- No mark in a review file rejects a row. `autobook resolve --reject`, which rejects the
  rows `resolve` decides together (proposal 0005 section 10.4), is not built (#38).
- R3's *A destination typed over* applies where the review record holds `shown` for the
  row, as every review now does for a row whose offer takes `a`. So a destination typed over
  that is searched, an asset or liability account other than the source, is not approved:
  the edit is kept, the next `propose` searches the row and proposes it with the edit
  (*Disposition*), and the next review shows what is there. A review recorded by an earlier
  version has no `shown`, and `a` on it is recorded as usual, but for the FX-leg gate,
  above; proposal 0005 section 10.3 has `apply`, not built yet, search the destination
  again.
- A split the user writes leaves `disposition` and `method` as `propose` wrote them;
  `create_split` and `user_split` (proposal 0005 section 12) need a staging migration,
  since `method` allows neither.
- No writer lock is taken, and the refusal while a batch journal exists (exit 4) comes with
  the journal (#38; question 64).

### Trial tooling (scenario 1)

Never writes to a ledger; it reads one only through the reader's contracts
(`autobook export`). The linkage backtest also reads paperless, through the read-only
client, and changes nothing there.
Contains the **backtest**, which is **rolling-origin**: for each calendar month m
after the first, the index holds the rows dated before the first day of m and the
test set is month m. Nothing dated in m or later enters m's index or token-Bayes
counts (a row's own date does not bound the past; the month boundary does), so a
row's future never votes for it. The rules are mined from that same history and applied
to month m (below). Results are reported per method and per
confidence band, with token-Bayes as a negative control, and stratified by whether
the memo was seen before in the index or is novel; gate thresholds are set on the
**novel** stratum. Leave-one-out remains only as an upper bound and for the rule
builder's quick "matches N historical rows" verdict. Also the **rule miner**
(candidates from history, scored on a held-out period, accepted in a text file;
proposal 0004; `autobook trial mine`), the **rule builder** (cluster, propose,
backtest immediately, accept; `autobook rules cluster`, `test` and `accept`),
the **pack validator**, and from proposal 0002 the **linkage backtest**.
Recurring debits get no special treatment: they are mined like any other group
and mostly become creditor-ID rules.

Built so far: the backtest, with rule mining (`autobook.pipeline.mining`, build step
2g, R1), the linkage backtest, with their command lines (`autobook trial backtest`,
`python -m autobook.pipeline.trial backtest` and `… linkage`, section 6.6), and the rule
miner's candidate file with `autobook trial mine` and `autobook rules accept`, which takes
that file back, and the stale mined rules with their re-acceptance (#243; below).
`rules cluster` and `rules test` and LLM-drafted candidates (#45) are not built. `propose`
passes the stale set to the engine, where it takes effect once pre-marking is built (#46).

**Rule mining** (`mining.mine`, proposal 0004 §2 and §3 as amended by proposal 0005).
A library function: it reads rows and writes nothing, and it never imports `gnucash` or
`beancount`. It mines two tiers from the rows dated before a `cutoff` and scores each
candidate on the rows dated on or after it:

- **Tier 1, creditor ID.** Rows grouped by `(source_account, sign, creditor_id)`. The ID
  is read from the corpus row's `raw_memo`, never from the normalised token, with the
  SEPA tags found as the `sepa` profile finds them (no word boundary in front, line
  breaks anywhere inside a tag), whatever profile the account maps to. It is trusted
  only from a memo that holds exactly one `CRED+` tag, standing before any `SVWZ+`,
  `ABWA+` or `ABWE+` tag, which the counterparty or the user writes. Its value runs up to
  the next tag, or the end. The memo's own characters there must all be ASCII (checked
  before upper-casing, which would turn `ß` into `SS`), and with line breaks and spaces
  removed the value must have the SEPA creditor-identifier shape, a German one (`DE`)
  with exactly 18 characters. Any other row has no creditor ID and goes to tier 4.
  - *What the trust rule checks.* Text after an `SVWZ+`, `ABWA+` or `ABWE+` tag can at
    most remove a row's creditor ID, never supply one. Where the bank wrote no `CRED+`,
    any other text can supply one, including the value of `EREF+` and text with no tag in
    front. The rule assumes that a bank's field 86 puts the creditor ID before the
    purpose text; the backtest report counts every refusal by reason, so a real history
    can show whether it bites.
  - *Known limits of the length check.* Only German IDs have their length checked, so
    untagged text after another country's ID is still glued into it
    (`CRED+AT00ZZZ00000000001 RECHNUNG 4711`). And a German ID that is too short is still
    accepted when the text after it brings it to 18 characters
    (`CRED+DE00ZZZ0000000001 X` gives `DE00ZZZ0000000001X`).
- **Tier 4, merchant pattern.** The rows with no creditor ID, per
  `(source_account, sign)`, form a kNN index under the caller's gates. A token *t* is a
  seed when the query for *t* passes both gates, at least 6 rows have exactly *t* as their
  token, those rows all name one destination, and that destination is the query's
  candidate. The rows of longer names that the pattern also matches do not count towards
  those 6: a shop with several names and too few rows under each needs a hand-written
  rule pattern. Other merchants' rows take part in the query and its gates, but cannot
  veto a seed. The seed proposes
  the pattern `^` + *t* + `(?!\w)`: anchored at the start and at the end of a word, so it
  matches `MUSTER GMBH.` and `ZETA MARKT` but `ZETA` does not match `ZETAX`. The rows
  whose token matches the pattern are the group. The kNN gates the cluster here and does
  not classify; a pattern over several different tokens is drafted (by the LLM, #45),
  not mined.
- **Thresholds.** A group is a candidate with at least 6 rows, at least 0.98 of its
  recency-weighted votes (the kNN half-life, ages to the cutoff) on one destination, and
  its latest row agreeing (all of them, if several share the latest date).
- **Never mined:** a row whose token carries an ambiguity flag (`^FLAG(?!\w)`), a
  transfer (a destination that is an imported account, the `source_account` of some
  corpus row) and a row booked to a clearing account. A row booked to an own account no
  statement is imported for (a loan, a savings account) is mined like any other, because
  production classifies it. Flags and clearing accounts are caller-supplied until the
  rules file (#42) and S1 (#127) exist; a clearing account must be an `assets` account of
  the `coa`, or the run refuses at `clearing_accounts[<i>]`.
- **Held-out scoring is never circular.** A candidate's held-out coverage, precision and
  disagreeing rows are those of the rows dated on or after the cutoff that it would
  decide. A row several agreeing tier-4 candidates decide together counts for each of
  them. A candidate with none is *unproven*, with no precision. A group whose rows all
  lie on or after the cutoff yields no candidate. The default cutoff is twelve months
  before the newest row.
- **Applying candidates** (one order, for the held-out scoring and the backtest alike): a
  tier-1 candidate for the row's creditor ID decides; otherwise a flagged token is not
  decided; otherwise the tier-4 candidates whose pattern matches decide, if they name
  one destination. A transfer is not exempt: a rule that matches it decides it.

The backtest calls it at every origin month m with the rows dated before m and cutoff m,
and applies every candidate to month m: m is the held-out period, so the backtest applies
no inner cutoff and no unproven filter.

**`autobook trial mine`** takes every option of `trial backtest` (`--corpus`, `--coa`,
`--out`, `--max-distance`, `--min-margin`, `--normaliser-dir`, `--clearing-account`,
`--ambiguity-flag`, `--json`), then `--rules`, `--min-precision` (a decimal from 0 to 1)
and `--min-held-out` (a whole number, at least 1); the two bars have no default. It calls
`mine` with the default cutoff, with the flags of the command line **and** of the rules
file, and writes the candidate file to `--out`, mode `0600`. It opens no ledger, reads
staging for what `rules accept` and `decide` recorded and writes nothing to it, writes
nothing else and prints nothing but a note on each stale rule it does not offer (below);
a refusal exits 2 with no `--out`.

- **Rejected candidates.** A candidate `rules accept` recorded as rejected is not offered
  while its held-out coverage and correct count equal those of its latest rejection (a
  stale rule's: those its line shows, below).
- **Accepted candidates.** A candidate whose rule has an acceptance record is not
  offered, whatever its numbers and whether or not the rules file still holds the rule,
  unless the rules file holds that rule and it is stale (below).
- **The store** may be missing, empty or at version 1: it then holds no record. Version 2
  holds no acceptance or rejection record either, version 3 holds both and no correction
  count, and version 4 and later hold the counts as well. It is read as it is and never
  upgraded.
  One that cannot be read (not private, an unknown version) refuses the run with its fixed
  reason, for going on would offer rejected candidates again without saying so.
- **Stale rules** (`autobook.pipeline.rule_staleness`, proposal 0004 §4, "Rules go
  stale"). `decide` counts each correction review records against a rule, in the
  transaction that records it: on a row the rule proposed (`method = 'rule'`), an account
  or split the file types over whose `saved` record is not the one the row held before. A
  rebind, a kept edit approved as shown, a withdrawal
  and a correction saved again unchanged are none; a correction withdrawn and made again is
  one more, and withdrawing never lowers the count. A rule of the rules file is **stale**
  where its count is above the count its latest acceptance recorded (the baseline), where
  that acceptance left it suspended (a
  re-acceptance whose numbers missed a bar, or any acceptance of a rule review corrected
  before its first one), or where it is `created-by = "mined"` and has no acceptance
  record (on a store of version 2 or older, every mined rule). One correction suspends.
  No baseline takes in a correction its acceptance did not measure, one counted before
  the rule's first acceptance included: `rules accept` refuses the unflagged line of a
  rule with a counted correction, whether or not the rules file holds the rule, and no
  acceptance of its flagged line lifts its suspension (below). Two are taken in unmeasured,
  as their rows no longer show them: that of a row since matched to an entry, which names no
  rule any more, and that of a row a trade rule has taken, which keeps no record of the
  edit. They stay counted, so the rule is suspended until it is accepted again, on numbers
  that lack these misses. The library function
  `stale_rules` returns the set, for `classify(..., not_auto=…)`: the rule still decides
  the row, which is never pre-marked, and the rules file is not touched. `propose` passes
  the set (`stale_from`, over the store it has open); it changes only what may be
  pre-marked, which staging does not hold, so it takes effect once pre-marking is built
  (#46).
- **A stale rule is offered again**, its line flagged `stale:N:C` (N its acceptance
  count, C its correction count, the count that only grows), also where its rules-file
  entry no longer matches the mined candidate, so that `rules accept` refuses it rather
  than it being dropped. So is a rule the rules file does not hold that review has
  corrected and that has no acceptance record, flagged `stale:0:C`: its unflagged line
  would be refused, and this one is how it is accepted, on numbers that count the
  corrections, though no acceptance lifts its suspension (below). Its numbers are the
  corpus's held-out result plus each row of staging the rule proposed whose
  `human_correction` still saves another account than the mined target, whatever the
  row's status or date: each adds one to coverage and nothing to correct, and is listed
  as a `disagrees` comment (`-` for the account of a saved split). A correction
  withdrawn, or saved back to the target, is no miss, and another rule's correction does
  not count. A rejection of the line is keyed on these numbers. A
  row the user books into the ledger by hand and exports again is counted twice, once
  from staging and once from the corpus; that only keeps a rule suspended longer, and only
  more correct corpus rows lift it. A stale rule mining no longer finds gets no line, stays
  suspended, and is told on standard error, and the run exits 0. So is a rule offered only
  flagged whose line the user rejected (`x`), a stale rule's or the `stale:0:C` line of a
  rule the rules file does not hold, while its numbers are those of the rejection: it is
  hidden as any rejected candidate is, and offered again once they change. The note names
  a rule by its rule ID only where that is a mined rule's, `mined-` and a candidate ID,
  which shows a hash, as a rejected line's rule always is, for mining gave it; stale rules
  whose IDs are the user's own labels (a rule of theirs marked `mined`, or a mined rule
  renamed), which mining never finds, are counted, never named.

- **The rules file** is loaded as the engine loads it. A candidate whose rule ID,
  `mined-<candidate ID>`, a rule of it already has is not offered. Only the default file
  may be missing, and then holds no rule. A refusal of it names the kind of error only,
  never a rule's ID.
- **`--out`** may not be the rules file (`--rules`, and the default one) or the staging
  store, compared by device and inode, so under no other path or link either.
- **Standalone numbers.** A line's coverage, correct count, precision and disagreeing rows
  are those of its rule **alone** on the held-out rows, under the exclusions it was mined
  with: not the joint numbers of `mine` above, in which a row one candidate takes is not
  counted against another. A user accepts rules one by one, and an accepted rule decides
  every row it matches. Which candidates are mined, and their order, are `mine`'s.

**The candidate file** (`autobook.pipeline.rule_candidates`: writer, strict parser,
candidate ID and check value) is UTF-8 text in the review file's idiom. The header carries
the cutoff and the two bars; the bars filter nothing, so every candidate is written,
unproven ones included:

```text
# autobook-candidates 1 cutoff=2025-01-01 min-precision=0.9 min-held-out=3
# id status tier match target coverage precision correct source sign mined check
3f0c9a1b2d4e5f60 ? 4 "^ZETA\\ MARKT(?!\\w)" Expenses:Food 5 0.8000 4 Assets:Checking out Expenses:Food 9b1e…
#     disagrees 2025-05-09 Expenses:Fun "ZETA MARKT"
```

- `status` is `a`, `x` or `?` (undecided, as written). `match`, a JSON string, is the
  creditor ID (tier 1) or the pattern (tier 4); a character that would not show is written
  as an escape. `target` is the account the rule would book to, `mined` the one it was
  measured on. Precision is rounded down, `-` for an unproven candidate.
- The **candidate ID** is 16 hex digits of SHA-256 over tier, source account, sign, key
  and mined destination, so it is stable while only held-out numbers change, shows none of
  them, and is a valid part of a rule ID. The target is not part of it.
- The **check value** covers the header's cutoff and bars and every column but `status`,
  `target` and itself: the ID too, and a stale rule's `stale:N:C`, the one more column its
  line has before `check`. That column is read as it is written, so a flag removed, added
  or edited in any way, its prefix too, refuses the line as edited. A line with that
  column whose sign and check columns do not hold a sign and a check value has had its
  columns moved (one split in two, a word added at its end) and does not parse. It
  catches an editor's slip; it is not a signature.
- **Parsing is strict.** The framing limits are the review file's (the review-file
  specification, R7). A changed checked column, bar or cutoff, an unknown status, an ID
  twice or a line that does not parse refuses the whole file, with the line number and a
  fixed reason. A line starting with `#` and a blank line are comments. `trial mine`
  parses its own output before it replaces `--out`.

**`autobook rules accept --from FILE --coa FILE [--rules FILE] [--check]`**
(`autobook.pipeline.rule_accept`) is the only route of a mined rule into the rules file.
`--rules` defaults to the file the engine loads. It opens no ledger and prints nothing on
success but the notes on a stale rule's line that meets both bars and leaves the rule as
it was: written `auto = false`, or kept suspended (below).

- **The candidate file** is taken back as `decide` takes the review file
  (`pipeline/handback`, proposal 0005 §12) and read by the parser above.
- **Targets.** An edited target, and the target of every `a` line, must be an account of
  `--coa` that is open today and is not the line's source account.
- **The rules file** must exist (a mistyped `--rules` makes no file; a new one holds
  `version = 1`) and load as the engine loads it.
- **What is appended** for the `a` lines is one block, the rules in the order of their
  lines: per line one `[[rule]]` with `id = "mined-<candidate ID>"`, `created-by =
  "mined"`, `auto`, `mined_cutoff`, `held_out`, the creditor ID or pattern, `sign`,
  `source` and, last, the target. The user's bytes are never re-serialised, renamed or
  replaced; a rules path that is a symbolic link is followed, as the engine follows it,
  and stays a link.
- **`auto`** is true where the line's held-out numbers, those of its rule alone, meet both
  bars of the header. No other line affects it. A rule with an edited target carries no
  `held_out`, since the numbers measured another target, and has `auto = false`, and so
  does a rule appended from the `stale:0:C` line of a rule review corrected before any
  acceptance measured it (below). Nothing raises a written `auto = false`.
- **All or nothing.** A line refused refuses the whole file with exit 5, its line number
  and a fixed reason: the parser's reasons; an ID that is not the one its tier, source,
  sign, match and mined target give (the check value does not show this: anyone can
  compute it again); a target; a rule of the file with the same ID that differs in any
  field; a rule that already has an acceptance record, or, on an unflagged line, a counted
  correction (below). The records are looked at before the rules are compared, so a rule
  accepted before and edited by the user since is refused as accepted. A candidate file
  that is not private is refused with exit 5 and the reason. A rules file that is missing,
  not a private file of the user, unreadable or unwritable, not valid, or that would not
  load with the block added, exits 2 with a fixed reason. No refusal quotes a token, a
  memo, a creditor ID, an account or a rule ID, so no `RulesError` text is passed on; the
  only messages that name a rule are the two notes on a stale rule's line (below), by a
  mined rule's ID, a hash.
- **`--check`** makes every refusal the call makes before it writes, with the same exit
  code and message, and takes no staging transaction: it reads the store as `decide
  --check` does, and makes, locks and writes nothing.
- **A stale rule accepted again.** An `a` on a line flagged `stale:N:C` records an
  acceptance with the line's numbers and C as its baseline. It appends nothing where the
  rules file holds the rule; where the file lacks it and it was never accepted (N is 0),
  it appends it as an unflagged line would, `auto` where those numbers meet both bars and
  the acceptance may lift (below). It lifts the suspension where those numbers meet both
  bars of the header, and keeps it where they miss. It never raises a rule the rules file
  says is `auto = false`: where its numbers meet both bars, standard error says that
  `auto` may now be set by hand, naming the rule's ID only. The whole file is refused
  (exit 5) for a flagged `a` line whose rule has been accepted since the line was written
  (N is not its acceptance count), was accepted and is no longer in the rules file, has
  been corrected since (C is not its count; a withdrawal is no correction), or is in the
  file changed in any field but `auto`, `held_out` and `mined_cutoff`, for one whose
  target was edited, and for one whose file has a bar below the one the rule's latest
  acceptance recorded (the minimum precision compared as a number, so `0.90` is `0.9`).
  The bars are the user's to choose when mining: lowered once the miss showed, they would
  lift the suspension on less than the rule was accepted on. So each acceptance of a rule
  is held to bars at least as strict as the one before it. A rule with no acceptance
  record that review has not corrected (`stale:0:0`: a store of version 2 or older, or a
  rule a kill left) has none to be held to, as a candidate never offered before.
- **A corrected rule is accepted only from its flagged line.** An unflagged `a` on an
  accepted rule is still refused as accepted. One on a rule review has corrected, which
  has no acceptance record, is refused (exit 5) whether or not the rules file holds the
  rule: the replay that would record a rule a kill left without its record, and the one
  that would append it again once the user took it out of the file, would put it in force
  on numbers that never saw the correction. Mined again, the rule is offered flagged
  `stale:0:C` on numbers that count it (above). Where review has not corrected it, the
  replay records a rule a kill left, and appends nothing for it.
- **A rule review corrected before any acceptance measured it is never lifted.** Its
  `stale:0:C` line (C above 0) has no acceptance whose bars it could be held to: the
  rule's own were lost with the record a kill did not make, or never set, and the file's
  were chosen with the corrections in view. So its acceptance is recorded, with its
  numbers and C as its baseline, but keeps the rule suspended whatever the numbers, and a
  rule the file lacks is appended with `auto = false`. No later acceptance lifts it
  either: each is held to the bars of the one before, back to these. Where the numbers
  meet both bars, standard error says that the rule stays suspended, naming its ID only.
- **Staging** (version 4 and later) records, in one transaction, each accepted rule (rule
  ID, candidate ID, held-out numbers, bars, `mined_cutoff`, the rule's correction count it
  saw,
  whether it keeps a suspension, sequence and time) and each rejected candidate (candidate
  ID, coverage, correct count). Accepting a candidate drops its rejection. A store that is
  missing, empty or at version 1 or 2 holds no record; one at version 3 holds the records
  and no correction count. It is made, privately, or upgraded only by a call that records,
  in the transaction of its records.
- **Order.** The rules file is read first, then the store as it is, and every refusal
  that needs no lock is made from those reads; `--check` stops there, and no refusal up
  to there makes anything. Then, in one `BEGIN IMMEDIATE` transaction: the acceptance
  records and correction counts again, under the lock, and each `a` line decided from
  them, an unflagged one refused where its rule has a record or a correction, recorded
  only where the file holds its rule equal field for field, appended otherwise (the read
  before the lock may refuse a line, never let one through);
  a check that the path still names the file read and that it holds the bytes read; one
  `O_APPEND` write and `fsync`; the records; the final check; `COMMIT`. The write is one
  call: one that gets only part of the block in fails, and no second write follows for
  the rest. After it the file's descriptor is read with `pread` alone, so nothing but the
  write moves its offset.
- **The saves that are caught.** The final check asks the path first and reads the
  content last, in one `pread` that asks for one byte more than expected, and nothing
  reads or checks the file between that read and `COMMIT`. A save in place before that
  read, and a save by rename before the path is asked, are seen: such a call exits 2 and
  records nothing.
- **The take-back.** A call that fails, is interrupted or finds the file changed after its
  write and before `COMMIT` cuts the file back to the bytes read only where the path still
  names the file it wrote to and that file holds exactly the bytes read and the part of
  the block the write got in, which the descriptor's offset tells (the kernel sets it in
  the write, so an interrupt cannot lose it). Anything else is left as it is: **a save
  made after the write is never cut**, and where the bytes are ambiguous the save wins. (A
  save whose bytes are exactly the bytes read and those written cannot be told from no
  save, and is taken as none: it holds no byte of its own.) The take-back runs only under
  the staging lock, so that no other run can have recorded a rule of the block: in the
  transaction while that is open, or, where SQLite ended the transaction itself (on a
  full disk, say) or the rollback ran, in a transaction taken again, and then only while
  none of the block's rules has a record.
- **Signals.** From just before the write until `COMMIT` has returned or the take-back has
  finished, SIGTERM and SIGHUP are handled as Ctrl-C is: the same take-back, the message
  `interrupted`, and exit 128 and the signal's number (143 and 129; 130 for Ctrl-C). Once
  a take-back has begun, a further SIGINT, SIGTERM or SIGHUP is dropped: the first cause
  decides the file, the records, the exit code and the message. A signal handled after
  `COMMIT` returned changes nothing (exit 0): the store tells it was committed. One handled
  once the records and the final check are done, with `COMMIT` next, is held and never
  raised, so that it cannot cut short the take-back of a `COMMIT` that fails: where
  `COMMIT` returns it changes nothing (exit 0), and where it fails the call ends
  `interrupted` once the take-back is done. The handlers in place before are put back
  after; a signal they ignore stays ignored.
- **What the user is told.** A call that fails after it began on the rules file says
  whether the rules file changed or staging failed, and whether rules of the block may
  still be at the end of the rules file, which it tells from what the path names once the
  take-back is done, so that a save by rename that kept them counts. Where they may, it
  says to run the same command again to record them, and where the file they are left in
  does not load, to fix or remove its end first.
- **Replay.** A rule may be left at the end of the file without a record: by a kill, or
  because the take-back left a save it sat behind. The same candidate file run again
  records each rule the file holds equal, field for field as the engine reads it, appends
  the rules it lacks in one block, and commits all the records at once. A run again after
  a successful one is refused with exit 5: a saved offer of an accepted rule is not
  replayed (re-acceptance takes a stale rule's flagged line, above). A record is never
  committed for a rule the final check did not find in the file.
- **Windows that stay open**, the same four chapter 14 §14.4 names. No planned mechanism
  closes them: the writer lock of #38 binds Autobook only, and editors do not know it.
  - W1: a save after the final check (by rename, after the path was asked; in place, after
    the content was read) and before `COMMIT` is a later edit of a rule already accepted;
    if it drops the rule, staging still records it.
  - W2: a save in place after the take-back's last read and before its cut loses its bytes
    beyond the bytes read.
  - W3: a kill no handler sees after the write and before `COMMIT` or the take-back
    (SIGKILL, power loss, or any signal the command does not catch, SIGQUIT say) leaves
    the block, or the start of it after a short write, at the end of the file.
  - W4: a save in place between the check before the write and the write puts the block,
    or the start of it a short write got in, behind the save, where it is left.
- **Repair by hand.** Where W3 or W4 leaves a file that does not load (the start of a rule
  after a short write, or the block behind a save that does not load with it, one whose
  last line is `rule = []` say), the user fixes or removes the end of the rules file and
  runs the same command again, which then records or adds the rules; where the process
  lives to tell it, its message says so. This is the standing repair, not a stopgap. The
  key order makes a start of the block fail to load rather than load as a rule with a
  field missing, `auto` fallen back to `true` above all.

The backtest's method:

- **Methods.** `rule` is what the mined candidates decide (confidence is the
  deciding candidate's agreement on its mining rows, the lowest of several tier-4
  matches); it has the same strata and bands as `knn`. `knn` is the gated kNN of the
  classifier (confidence is the vote
  share of the winner); `token_bayes`, the negative control, is multinomial naive
  Bayes over the words of the token per `(source_account, sign)`, Laplace
  smoothing over the partition's vocabulary, class priors from counts, no
  recency, and abstains only on an empty partition (confidence is the winner's
  normalised posterior). A word the partition's history does not hold is
  skipped, so a token with no known word (or a blank one) goes by the priors.
- **Production refusals are abstentions.** Wherever `knn` or `token_bayes` is scored (the
  methods, the residual, the months and the sweep), a prediction of a clearing account
  (proposal 0005 §18.1) and any prediction for a row whose token carries an ambiguity
  flag count as abstentions: production never pre-marks a flagged merchant by memo
  pattern, kNN or LLM. With no flag and no clearing account given, the numbers are those
  of a run without them.
- **Strata.** A test row is `seen` if the index holds a row of the same
  `(source_account, sign)` with the same token, `novel` otherwise; every result
  is also given for `all`. Each carries `rows`, `accepted`, `correct`,
  `precision` (correct / accepted) and `coverage` (accepted / rows).
- **Bands.** Confidence bands `[0,0.5)`, `[0.5,0.7)`, `[0.7,0.9)`, `[0.9,1]`
  (`trial.BANDS`) split the accepted rows by confidence, with the same fields.
  A band's `rows` is every tested row of the method, the denominator of its
  coverage, so the bands' `accepted` add up to the method's.
- **Sweep.** For the kNN novel stratum, the gates re-applied over a grid of
  `max_distance` and `min_margin` (`trial.SWEEP_DISTANCES`, `SWEEP_MARGINS`) to
  the stored results; no re-query, and it never feeds back into the run. A row
  that passes a cell's gates counts as correct when the vote's candidate is the
  truth.
- **Residual.** `residual` holds `rows`, `flagged`, `transfers` and the `knn` and
  `token_bayes` results (strata and bands) over only the rows `rule` did not decide;
  their index and counts still hold the whole history, as in production. A flagged row
  stays in `rows`, because it is work for the human, and `flagged` counts it.
- **Transfers.** `transfers` counts the test rows whose destination is an imported
  account; `methods.rule.transfers` those a rule decided, each also scored in `rule` and
  necessarily an error, since no candidate names an imported account; and
  `residual.transfers` those left in the residual, scored as usual. Production routes
  them to `match_existing`, so a reader can take them out. The two parts add up to
  `transfers`.
- **Refused creditor IDs.** `creditor_id_refused` counts the test rows with a `CRED+` tag
  but no accepted creditor ID, by reason: `multiple`, `after_purpose` and `malformed`.
  `malformed` includes a value with a non-ASCII character, and a German ID that is not 18
  characters long, for instance with untagged text glued to it.
- **Upper bound.** `upper_bound.knn_leave_one_out`: one index over all rows,
  every row queried with `exclude=row`. Never under `methods`, never in the sweep. It is
  a ceiling, not an estimate of production, so no refusal above applies to it.
- **Report** (JSON): `report`, `report_version`, `normaliser_version`,
  `thresholds` (the gates, the half-life and the miner's 6 rows and 0.98), `bands`,
  `months` (`first`, `last`, `tested`, `by_month`: `knn`, `token_bayes`, `rule` and
  `residual` counts; every calendar month after the first is tested and listed, one with
  no rows with zero counts), `methods`, `residual`, `transfers`, `creditor_id_refused`,
  `upper_bound`, `novel_sweep`. `report_version` is 2. **Privacy:** counts, rates,
  versions, thresholds and months only; no memo, token, merchant, creditor ID, account,
  amount or day, and no per-account breakdown (ch.8 section 8.5).
- **Not yet:** per-cluster results (they come with the rule builder), the rule file and
  `trial mine` (#179).

The linkage backtest's method (`trial.linkage`, proposal 0002 §8 *D2*):

- **Inputs.** A `corpus`, the normaliser, a `PaperlessReader`, the currency, the
  window (`before_days`, `after_days`), the bill and credit-note type names, the
  monetary field's name and the kNN thresholds. None has a default.
- **One currency.** The `corpus` contract carries no currency, so every row is taken
  to be in the one given, and a bill in another currency matches no row. Multi-currency
  corpora are out of scope (the FX milestone).
- **Rows to the matcher.** One bank row per corpus row: its position as the key, the
  amount, sign and posting date, the token as `index_rows` normalises it, and the
  currency. No association is confirmed (proposal 0002 §4.4: historical links use
  amount and date alone), so every pair is `weak`.
- **One read.** The bills are read once, for the range of all rows, and every month is
  matched on what that read returned (`forms_in_range`). The skip counts come from the
  same read, so a document that a month lacks because it was skipped is always counted.
  The reverse does not hold: a document retyped between the read's two queries can be
  skipped by one and returned by the other, so it is counted and can still be matched
  (*Bill matcher*).
- **Batches.** Rows are matched one calendar month at a time, in date order, as a
  monthly run would see them: each month sees the bills its own read would ask for, and
  a bill paired in an earlier month is passed to the matcher as already linked. A bill
  two months' rows could take is paired once, in the earlier month.
- **Counts.** `matching`: `rows`, `paired` (linked or weak), `ambiguous`, `none`, and
  `rates`, each of the three over `rows`. `months`: the same four counts for every
  calendar month from the first to the last.
- **Lag.** `lag_days`: for every paired row, `post_date − created` in whole days,
  signed, as `{lag: count}`.
- **Documents.** `skipped` (the reader's skip counts by reason, summed over both
  queries) and `duplicates_dropped` come from that read, so a document that two months'
  ranges both hold is not counted once per month; a document outside the range of all
  rows is not counted. `outside_types` is the visibility probe: the visible documents of
  neither a bill nor a credit-note type.
- **Residual** (`residual`, `residual_basis: knn_abstentions`). The rows the gated kNN
  abstains on, over the backtest's test months (every month after the first, with the
  rows dated before the month's first day as history). Rule tiers (creditor IDs, the
  ambiguity flag, memo rules) do not exist yet, so this is a proxy for proposal 0002
  D2's "rows that 0001's cascade would abstain on": it is the **kNN's abstentions, not
  the full cascade's**. It gives `abstained`, how many of those gained a pair
  (`paired`), and `split`, those pairs four ways: the bill has no correspondent
  (`no_correspondent`); the correspondent has no pair in an earlier month
  (`no_earlier_pair`); its dominant token, derived **only from the pairs of months
  before the row's month**, is the row's token (`agrees`) or is not (`disagrees`). No
  future pair speaks for a row.
- **Associations** (`upper_bound.associations`). For every correspondent with a pair in
  the whole corpus, its *dominant* token is its most frequent paired token (a tie goes
  to the smallest in code-point order) and its *agreement* is dominant pairs over
  pairs. The report gives the correspondents and pairs per agreement band (the edges of
  `trial.BANDS`). It is derived from all months, the future included: an upper bound,
  like the backtest's `upper_bound`. The token of a memo the normaliser strips
  entirely is blank, and counts here like any other.
- **Report** (JSON): `report` (`linkage`), `report_version`, `normaliser_version`,
  `thresholds` (with `half_life_days`), `window`, `currency`, `matching`, `months`
  (`first`, `last`, `by_month`), `lag_days`, `documents`, `residual`, `upper_bound`.
  **Privacy:** counts, rates, versions, thresholds, window days, the currency code, lag
  days and months only; no memo, token, account, amount, date, document or
  correspondent ID, or type name (ch.8 section 8.5).
- **Limits.** The one read is two queries, a request for each bill's checksum and the
  visibility probe, one after another, so a change in paperless between them can show in
  some figures and not in others. The matcher's residuals (*Bill matcher*) apply.
- **Not yet:** the split by whether a document-keyed rule could resolve a row needs
  confirmed associations and those rules; the agreement split above is what can be
  measured without them. Tag provenance and document history are not read.

### Staging store

This is the single staging schema: proposal 0005 §11, plus the document columns
of proposal 0002 §7.

```
statements(checksum PK,                   -- of the OFX file; open statements and rejected files only
           source_account, producer,      -- producer string from the driver, or NULL
           original_checksum,             -- of the original statement, from the driver, or NULL
           period_start, period_end,
           periodless,                          -- the source's periodless mode at admission (proposal 0005 §5, §9.3)
           coverage_start,                      -- the first day it covers: period_start, the day after the bookmark for a statement that straddles it (proposal 0005 §11.3), or for a later periodless one the day after its predecessor's closing date (proposal 0005 §5)
           opening_balance, closing_balance,  -- integer cents; opening chained from the previous open statement or the bookmark (proposal 0005 §5), NULL without either
           balance_currency, closing_balance_date,  -- the dated balances' currency (NULL if none states an amount with a usable date); the closing balance's as-of date (LEDGERBAL DTASOF)
           statement_currency,            -- the declared currency (CURDEF), for the FX-leg gate (proposal 0005 §7)
           ofx_identity,                  -- the qualified OFX identity admitted; a remap is refused (proposal 0005 §7)
           status, reason,                -- admitted | rejected; why rejected
           balance_check, balance_check_reason,  -- passed | not_possible, and the reason (proposal 0005 §5)
           balance_anchor,                -- passed: the open statement whose closing balance was the opening, or 'bookmark'
           assertion, assertion_reason,   -- deferred, and why, from the last committed apply (an asserted statement completes)
           assertion_batch,               -- or recovery that passed it (proposal 0005 §10.3 step 7)
           admitted_ts)                   -- time of the admission decision

proposals(source_account, line_key,       -- PK (source_account, line_key)
          statement_checksum,
          proposal_id,                    -- AB- + ULID; autobook-id on created entries only
          post_date,                      -- the booking date (DTPOSTED), the entry's date
          value_date,                     -- the value date (DTUSER), written as autobook-value-date; or NULL
          amount, currency,
          name, raw_memo, normalised_memo,  -- name: the OFX NAME, for the overlap tuple (proposal 0005 §5)
          disposition, queue_reason,
          proposed_account, confidence, method, rule_id,  -- method: rule | knn | llm | previous_split | user_split (proposal 0005 §12)
          approved_account,               -- create only: the destination as saved; what apply books
          proposed_splits,                -- every proposed posting, account and cents: for a split, and for a row
                                          -- the FX-leg gate excluded (it still counts as a counterpart, proposal 0005 §7)
          fx_gate,                        -- version 6: the legs the FX-leg gate holds (account, currency, result);
                                          -- [] it ran and held none, NULL it never ran; then, marked not_open,
                                          -- the accounts of a kept edit that it did not judge, as they are not open
          match_held,                     -- version 6: 1 where an entry may be the row's line and only the user can say so
          approved_splits,                -- create_split only: the postings as saved; what apply books
          matched_entry,                  -- match_existing: the candidate found at proposal
          match_source,                   -- search | chosen (trade-screen choice, FX confirmation, multi-currency match, proposal 0005 §8.2)
          revision,                       -- incremented on every re-proposal of the row
          status,                         -- pending|approved|skipped|rejected|applied|unverified
                                          -- skipped releases the row's claim; it returns as `?` next time;
                                          -- unverified keeps its claim and approval evidence until resolved (proposal 0005 §10.4)
          applied_entry,                  -- set only after validation: created: the proposal ID;
                                          -- matched: = matched_entry
          applied_hash,                   -- the validated entry's review fingerprint (proposal 0005 §18.1)
          batch, human_correction,
          doc_id, doc_match, doc_candidates,  -- proposal 0002: linked bill, linked|weak|ambiguous|none, count
          classifier_version, normaliser_version, ts)

correction_holds(hold_id PK, kind,       -- a source hold: cash_correction | balance_conflict (proposal 0005 §5)
                 ofx_identity, checksum, balance_checksums, ts)  -- balance_checksums: the statements whose two balances disagree; no clearing path in v1/S1; full shape: proposal 0005, open question

clearing_accounts(account PK, source_account, currency, state)  -- every clearing account ever configured; active | retired (proposal 0005 §7)

measurements(method, band, version_tuple,  -- PK; aggregate counts that outlast statements (proposal 0005 §9, §11)
             proposed, approved_unchanged, corrected)

reviews(review_id PK, version_tuple, row_revisions, ts,
        gate_results,                     -- per row and leg: account, currency, FX-leg gate result shown (proposal 0005 §7)
        baselines)                        -- per row, every approval baseline shown (§18.1); kept on unverified rows for resolve

transfers_pending(counterpart_account, amount, currency, window_start, window_end,
                  proposal_id)            -- the line a kept side expects in another of the user's accounts

statement_lines(statement_checksum, ordinal,  -- PK; every line of every open statement
                source_account, line_key, -- its proposal, also when an earlier statement staged it
                name, raw_memo)           -- what this statement says where it differs from
                                          -- the proposal's (bank-supplied IDs); else NULL

operations(operation_id PK,              -- a ULID per apply or undo attempt, also in its journal
           batch, operation,              -- apply | undo
           committed_ts)                  -- set with the row updates; recovery then only cleans up

preimages(path PK,                        -- .autobook-preimage-<batch>-<ULID>: the exchange's temporary file, never renamed
          batch, operation,               -- apply | undo
          kind,                           -- before | rejected (a failed batch exchanged back)
          sha256, kept_ts)                -- hash of the content at the path, so later saves to it are detected

rule_acceptances(sequence PK,            -- the order of the acceptances
          rule_id,                        -- mined-<candidate ID>
          candidate_id,
          held_out_coverage, held_out_correct,  -- the line's numbers at acceptance
          min_precision, min_held_out,    -- the bars of the candidate file's header
          mined_cutoff, accepted_ts)

rule_rejections(candidate_id PK,         -- not offered again while these numbers hold
          held_out_coverage, held_out_correct, rejected_ts)

rule_corrections(rule_id PK,             -- version 4: the corrections review recorded
          corrections)                    -- against the rule; never lowered
                                          -- rule_acceptances gains corrections_baseline
                                          -- (the count it saw) and suspended (0 | 1)

owned_file(id PK,                        -- version 5: 1; at most one row, none while unbound
          path)                           -- BLOB: the owned file the store belongs to
                                          -- (*One store per owned file*, below)
```

`line_key` is the bank-supplied line ID, or for sources whose IDs are
synthesised the `(statement checksum, line ordinal)` pair. The **proposal ID**
is something else: `AB-` followed by a ULID (a 26-character sortable unique
ID), generated once per staged row. Only an `autobook-id` value matching
`^AB-[0-9A-HJKMNP-TV-Z]{26}$` counts as Autobook's; it is written on entries
Autobook creates and on nothing else. `matched_entry` holds the candidate a matched row found at proposal: its
`autobook-id` if it has one (the first side of a transfer), otherwise its
content hash. `applied_entry` is set only after the read-back and every
assertion have passed: the row's own proposal ID for a created row, the
`matched_entry` for a matched row. `approved_splits` holds them as saved by `decide`, with any edited accounts; apply books those, and `proposed_splits` stays as the audit. `proposed_splits` holds every posting of a
`create_split` row, so the review file shows and the writer books the same
postings, and every posting of an `out_of_scope` row, which no review shows and nothing
books. `batch` names the batch
a row was applied in; it is what `autobook undo BATCH` works from, while the
row's statement is open. When a statement **completes** (every line applied,
every posting in its period evidenced, its closing balance asserted), the
account's bookmark is appended to the owned file as a `custom
"autobook-reconciled"` directive and read back, and then its rows are removed;
staging keeps no log of them (proposal 0005 §11.2, §11.3). A row is
`applied` only after the ledger package's read-back and every assertion have
passed.

Amounts are integer cents. Document fields are IDs and counts, never content.

**As built (#160, #31, #128).** `staging.py` creates or opens SQLite at
`$XDG_DATA_HOME/autobook/staging.sqlite3` (`~/.local/share/…` without it) with `PRAGMA
user_version = 7`, and holds every table and column of the block above except the three
document columns (`doc_id`, `doc_match`, `doc_candidates`), which come with proposal 0002's
linking. `proposals` has the primary key `(source_account, line_key)`, so a line cannot be
staged twice. `propose` writes `statements`, `statement_lines`, `proposals` (the line facts,
`name`, `raw_memo`, `status = pending`, `proposal_id` = `AB-` and a ULID made from the
standard library, `revision` 0 and `ts`; then the classification of the pending rows and
the `revision` it raises, *Disposition*) and `correction_holds` (its
`hold_id` is derived from the kind, the file and the identity, so a hold raised again is the
same row). `review-file` writes one `reviews` row per run, and `decide` writes the decision
columns of the listed `proposals` (*Review file*, above), and counts in `rule_corrections`
each correction against a rule in the same transaction (version 4). Of those columns
`propose` writes the match its search finds, the `revision`, and `human_correction`: it
takes `proposed` and `kept_edit` out of the record of a `pending` row without a kept edit,
and clears that of a trade line. A kept edit is a
`pending` row whose record holds `saved` (`load_saved`); no column of its own marks it.
It also makes every `skipped` row `pending` again, with a higher `revision`, no
`matched_entry` and no `match_source`, and no `kept_edit` beside `saved` (`return_skipped`),
so a skipped row returns with the account typed over it (*Disposition*).
`rules accept` writes
`rule_acceptances` and `rule_rejections` (version 3, with version 4's two columns). The
first `propose` that commits writes `owned_file` (version 5). `propose` writes the two
columns of version 6, `fx_gate` and `match_held` (*FX-leg gate*).
The correlator's pairing pass, which `propose` runs, rewrites `transfers_pending` whole;
`propose` writes `matched_entry` and `match_source` for the matches its search finds.
`clearing_accounts`, `operations` and `preimages` are created empty and nothing writes
them yet, and no assertion is recorded.

*Not yet built (#214):* the ledger-leads model — `value_date`, `measurements`,
completion, the bookmark directive and the removal of completed statements — and the
dropping of `released_entry` and of `match_source = rebound`, which the built store
still has.

**Upgrade.** An older store (version 1, the four tables `propose` wrote first, or version 2
to 6) is upgraded in place, in one transaction: columns and tables are added, and no row is
dropped or changed, but by one step. Version 7 adds nothing and makes every `rejected`
proposal `skipped`, once, with `matched_entry` and `match_source` cleared where the match
was a `chosen` one and every other column as it was: only `decide`, on an `x` in a review
file, had written `rejected`, and no bank line is rejected there (#303). `propose` and
`review-file` upgrade it as they open it, and that upgrade is committed before the call
judges any file, so it stands even if the call then fails. `rules accept` upgrades it in the
transaction that records, so a call that records nothing leaves its version as it was.
`decide` and `trial mine` read a version 2 to 6 store as it is, where `decide` treats a
`rejected` row like a `skipped` one and refuses `x`; `decide` refuses on a version 2 or 3
one, with exit 2 and the store unchanged (`--check` too), a decision that would record a
correction against a rule, which it could not count, and decides any other as before. A new
store has the same schema as an upgraded one. An upgrade adds `owned_file` empty: the store
stays unbound until a `propose` commits. It adds `fx_gate` and `match_held` NULL; the first
`propose` fills them, and a row the gate holds nothing of keeps its revision. Until then
`decide` tells an entry that waits to be confirmed by the row's queue reason (*Review
file*).

**One store per owned file** (proposal 0005 §11.1; interim until `autobook init` (#38)
binds the two by the store's UUID). The default store is one per user, whatever ledger the
configuration names, so it records which owned file it belongs to:

- Every `propose` that commits binds an unbound store to its configuration's `[ledger]
  owned`, in the call's one transaction: exit 0, also when every file is `skipped`, and
  exit 7, also when every file is rejected, since rejections are that ledger's rows too. A
  call that ends in exit 2 or 3 leaves an unbound store unbound.
- `propose` and `decide` (`--check` too) refuse a configuration naming another owned file
  with exit 2, before any row is read or written. The message names both ways out and no
  path: for another ledger, an `XDG_DATA_HOME` of its own, as an absolute path (a relative
  value is ignored, which leads back to the same store); for an owned file that was moved or
  renamed, its old path again, since a new store would leave the pending rows and decisions
  behind.
- The owned file is known by its directory entry: the parent directory resolved, plus the
  file name as given, never following a link at the name itself (the reader's rule). So a
  relative and an absolute spelling, `..` and a symlinked directory are one file; the file
  need not exist, and `[ledger] main` is not compared. The path is stored as bytes, since a
  directory's name need not be UTF-8. Where the path must be recorded or compared and the
  file system's encoding cannot write it (`Łedger/` in an ASCII locale), the call is refused
  with exit 2 and a message that names no path.
- The record is a property of the store, not data about a statement: removing completed
  statements (*The ledger leads*) must not remove it.

Its limits:

- The first `propose` decides which ledger an existing store belongs to. A store that
  already mixes two ledgers is not detected.
- Moving the owned file changes its path, so the store refuses it until `autobook init`
  exists. Pointing the configuration back at the old path works.
- Only one direction is checked: one store, two owned files. Two stores used for one owned
  file, which proposal 0005 §11.1 also wants refused, need the UUID in the owned file (#38).
- An owned path that is itself a symbolic link is known by the link's own path. The link and
  its target count as two owned files, and pointing the link at another file is not noticed
  (#110).
- `decide` on a store that no `propose` has bound yet cannot check anything.
- `review-file` with no pending row reads no configuration and checks nothing. `rules
  accept` and `trial mine` name no owned file.

**Queries.** `pending_queue(store)` is the pending review queue and `status_counts(store)`
the number of proposals per status. Both leave out rows dispositioned `out_of_scope`
(proposal 0005 §8). `review-file` reads the queue; no command counts by status yet.
`propose` writes that disposition (*FX-leg gate*) and reports `out_of_scope_count(store)`.
The coverage and drift metrics do not exist yet; whatever builds them **must** leave
`out_of_scope` rows out too.

The directory is mode 0700 and the file 0600; a store that is another user's, or that group
or others can reach, or whose schema version is unknown, is refused (exit 2). The
PostgreSQL URI below is not built yet.

**One transaction per call (D4).** The writer lock, the journal and the pre-image checks are
#38's. Until then a `propose`, `review-file`, `decide` or `rules accept` call holds SQLite's `BEGIN IMMEDIATE` from before its first
staging read to one commit at the end, so a call that fails anywhere (a seam in staging that
raises after the first file was written, a ledger that does not load) leaves every table as it
was, and a second run waits, then is refused, instead of interleaving.

Staging is SQLite under `$XDG_DATA_HOME` by default, with a PostgreSQL URI as
an option, for one machine only: the writer lock and the batch journal are
local files, so a run from another host is refused (exit 2; proposal 0005
§11). No production staging data exists; this schema is the first released
one.

## 5.3 Ledger package components

The ledger package has two parts: the **reader**, which only reads, and the
**writer**, which writes and exists from build step 5. The reader starts with
milestone B0, as a spike that emits `coa` and `corpus` from a synthetic ledger
(chapter 9): `autobook.book.reader`, with the content hash in
`autobook.book.identity`. It loads through Beancount's uncached loader, because
`load_file` reads and writes a pickle cache beside the main file. It reads each
file once and has Beancount parse those bytes, and it refuses a ledger that
includes an encrypted file (which would run `gpg`), a file that is not a regular
file, or `insert_pythonpath` outside the main file. Nothing
outside the ledger package parses ledger text.

| Component | Responsibility |
|-----------|----------------|
| **Reader** | Loads the whole ledger through Beancount's loader and produces `corpus`, `coa` and `existing`: accounts with their `open` and `close` dates and currencies, existing Autobook IDs, match candidates with content hashes, the accounts' bookmarks and the `autobook-reconciled` directives that do not count, the root-name options, the SHA-256 of every loaded file, and the load's errors. Every assertion goes through it. |
| **Writer** | `autobook init` creates the owned file with its header and prints the `include` line for the user to add. **Apply**, for a batch of approved rows: (1) *read* — re-hash every kept pre-image (a changed one is a displaced save), then load the ledger; the owned file must be among the loaded files, with root-name options matching the main file's, otherwise exit code 4; (2) *filter* — drop rows whose proposal ID is already in the ledger, and matched rows that already have an `applied_entry` still present (a matched row approved for the first time has only a `matched_entry` and goes on); (3) *check each row* — no source hold in force (a cash correction or `balance_conflict` hold) on its source account or, for a create, on any account a posting of it moves, also for a row approved before the hold was raised (proposal 0005 §5, §10.3 step 3), both accounts open on its date, its currency declared on the source account and allowed on the other, postings in whole cents summing to exactly zero, and no posting but the source posting in the source account (matched rows, trade-screen rows and FX-gated rows: proposal 0005 §7, §10.3 step 3, §18.1); for a matched row the search again, which must find exactly one candidate, the recorded entry, dated after the account's bookmark (a **chosen match**, proposal 0005 §8.2 — trade-screen choice, §7 FX confirmation or multi-currency match — is held to the chosen-match conditions instead); a row that fails is queued; a batch with only matched rows skips (4) and (5), makes no journal or pre-image, and is validated against a fresh load taken immediately before staging is updated: the search must still find each recorded entry, and no ledger file and no kept pre-image may have changed since step 1; (4) *render* the entries; the new content is the current owned file plus the entries; (5) *compare, then replace* — re-hash every ledger file and every kept pre-image; if any differs from step 1, stop with exit code 4 and write nothing; otherwise write the batch journal and make it durable, write a temporary file in the same directory (created `0600`, then given the owned file's mode, checked with `fstat` along with the owner; an owned file with an ACL or extended attributes is refused) and `fsync` it, **compare again** — every ledger file, the resolved include set and every kept pre-image, immediately before the exchange; any change is exit code 4 — then **exchange** it with the owned file in one atomic step (`renameat2` with `RENAME_EXCHANGE`) and `fsync` the directory. Never a plain rename: after the exchange the swapped-out content is hashed, and if it is not the content the batch was rendered from, a save got in, so the writer exchanges back, writes nothing and exits with code 4. The exchange back is checked the same way; if the file was saved again in between, every version is kept as a file beside the journal and the conflict is reported. A displaced version is never deleted. Where the exchange is unavailable, the writer refuses (exit 4). Then read-back and assertions, below. `match_existing`: nothing is created and nothing is written. |
| **Read-back** | Loads the ledger again after the replace. Every created row's proposal ID must appear exactly once, with the approved date, accounts and amounts, and — for a v1 cash row — exactly one posting in its source account (an S2 sale's lot postings: proposal 0005 §18.2). A matched row wrote nothing, so its ID is not looked for: its recorded entry must still be present, and the search, run again, must still find exactly one candidate: the recorded entry (a chosen match, proposal 0005 §8.2, is held to the chosen-match conditions instead and need not be the only candidate). A row is reported `applied` (in `apply-out`, and in staging) only after the read-back and every assertion have passed. |
| **Assertions** | After the read-back: (a) the load reports no error that the first load did not report; (b) the owned file's hash is exactly the rendered content's (an edit inside the appended entries is a conflict, kept, exit code 4), and no other ledger file changed; (c) the balance of every account the batch wrote postings to moved by exactly the sum of those postings, and no other account's balance moved (a matched row writes none and moves nothing); (d) for every admitted statement's stated closing balance on the source account of a validated row (matched rows included) or on an account a create's posting moves (an investment statement's cash balance excepted, proposal 0005 §18.2), the account's balance in the staged `balance_currency` at the end of the staged `closing_balance_date` equals that closing balance minus the account's staged lines up to that date not yet applied, from every admitted statement, with the cutoff, candidate and deferral rules of proposal 0005 §10.3 step 7. **On any failure of the read-back or an assertion**, the writer restores the previous content of the owned file (only if the file still holds exactly what the replace wrote), exits with code 6 and marks nothing applied. |
| **Undo** | Removes an entry only if its `autobook-id` is the proposal ID of a staged row with disposition `create` or `create_split` in that batch **and** the entry is in the owned file, asserting both before each removal. It removes exactly that entry's lines, through the same compare-then-replace and read-back as apply. An entry the user edited is still removed, with its differences listed before confirmation. Undo of a matched row changes staging only. |

**A created entry** looks like this (proposal 0005 §10.2):

```beancount
2026-07-14 * "REWE SAGT DANKE"
  autobook-id: "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKD"
  Aktiva:Bank:Girokonto   -42.90 EUR
  Ausgaben:Lebensmittel    42.90 EUR
```

The flag is `*`, because the row was approved in the saved review file. Every
posting carries an explicit amount; the writer never leaves one for Beancount to
fill in. Money is `Decimal` built from integer cents and printed with exactly
two decimals; a float never reaches `Decimal`. The currency is read from the
statement and checked against both accounts' `open` directives; none is
hard-coded. A linked bill adds `autobook-doc: "<URL>"`. The exact bytes (key
names, ordering, quoting, the header of the owned file) are a contract with
other tools and with undo; the draft
[entry-format specification](../specs/entry-format/v1.md) fixes them.

**Why the writer checks the sum itself.** Beancount's own balance check is
tolerant: it infers a tolerance of half the last printed digit, so two-decimal
postings that are off by half a cent load without error.

**A ledger that already has errors can still be booked into.** Only a *new*
load error rolls a batch back.

**The owned file's header.** An included file does not inherit the main file's
`name_assets` … `name_expenses` options. `autobook init` copies those five
options into the owned file's header, and every run compares them with the main
file's. This is the one thing other than transactions that Autobook writes.

**The owned file is not private.** The user may correct an entry in it, and
Fava (a web interface for Beancount ledgers) can edit or delete entries in any
included file. So the writer never regenerates the file: it appends, and on
undo it removes exact spans.

**Idempotency.** Ledger and staging are two stores with no shared transaction.
A crash between "file replaced" and "marked applied" leaves them disagreeing.
Two things settle it. The proposal ID in the ledger: before each batch the
reader finds created rows by ID and the filter step drops them, so nothing is
created twice. And the **batch journal**, which the writer writes beside the
staging store before the replace and removes after staging is updated. It
holds the complete baseline: proposal IDs, the hash of every loaded file, the
owned file's hash after the replace and its previous content, the path of the
temporary file (which holds the swapped-out content after the exchange), the
first load's errors and every account's balance. It is made durable before the
exchange (`fsync` of the file and its directory; the owned file's directory is
synced after the exchange). A run that finds a journal first checks the
swapped-out file: if it is not the previous content, a save got in just before
the exchange, so the writer exchanges back and marks nothing applied (exit 4).
Otherwise it validates that batch against the journal's baseline: read-back and assertions pass and
the rows are marked applied, or the previous content is restored — also when
another ledger file changed in the meantime. If the owned
file matches neither hash, Autobook touches nothing and reports (exit 4). IDs
found in the ledger prove presence, not validation (section 6.5). `autobook status` lists Autobook entries that differ from
what staging recorded, and proposal IDs that staging holds as applied but the
ledger no longer contains. Both are reports, never writes: a missing entry is
not silently created again.

**No ledger lock; one writer lock.** Two Autobook runs are a different matter: both could pass the compare before either exchanges, and the second would overwrite the first. So `propose`, `apply`, `undo` and `decide` take Autobook's own **writer lock** (an advisory lock on a file in the staging store's state directory (keyed by the store's UUID, proposal 0005 §11), never in the ledger's directory) before the first read and hold it until staging is updated. A run that cannot take it writes nothing and exits with code 4. The lock binds Autobook only; editors and Fava do not know it.

Against editors and Fava: Beancount has no lock. The guards are the compare before the
replace on every ledger file, the single atomic exchange (`renameat2` with
`RENAME_EXCHANGE`) whose swapped-out content is checked, so that a save that got
in after the last hash is put back instead of overwritten and no reader sees a
half-written file, and the read-back with the previous content kept. An editor
holding unsaved changes to the owned file is not covered (proposal 0005,
*Risks*).

The ledger package writes transactions only, and only into the owned file. It
never writes `open`, `close`, `balance`, `pad`, `price`, `commodity`, `plugin`
or `include`, so it never creates accounts and never asserts a balance: balance
assertions are the user's independent check on everything Autobook does. It
never changes an entry Autobook did not create, and never edits any other file.

## 5.4 The driver (outside Autobook)

Autobook has no launcher and is not the driver of a run. The **driver** is a
separate project in its own repository. It is described here only so that the
hand-over is clear; none of it is Autobook code.

The driver does what Autobook does not (proposal 0005 §1):

1. gets a statement from the bank or from a document store;
2. converts it to OFX with ofxstatement, so that the file meets the OFX profile
   (proposal 0005 §4.6): it sets `SOURCE_DATE_EPOCH` and ofxstatement's
   `exact_amounts` for every conversion, and supplies the period where a
   statement of a period without transactions prints none (a bank that
   prints no period at all is configured as a periodless source, and the
   converter writes the dates the profile fixes, proposal 0005 §4.6 rule 3,
   §5);
3. decides when to run;
4. calls Autobook's commands (section 5.5) and reads their exit codes and
   `--json` output;
5. puts the review file somewhere private (a per-user directory such as
   `$XDG_RUNTIME_DIR`, mode `0600`, never a shared or synced folder), opens
   it in an editor, hands the saved file back only after the editor has
   exited, and removes it when the run ends; Autobook refuses a file it can tell is not private;
6. notifies the user, for example when a gate refuses or a statement is
   rejected.

What the driver hands over (proposal 0005 §4.1):

| In | Notes |
|----|-------|
| One or more OFX files | To `autobook propose`. Parsed by Autobook's own parser. The memo must arrive unmodified. |
| Optionally, a producer string per file | The plugin's name, version and memo-format version (`MEMO_FORMAT_VERSION`). Recorded with the statement and part of the version tuple. |
| Optionally, an original checksum per file | The checksum of the statement the file was converted from, opaque to Autobook. A file whose original checksum is already recorded for an admitted statement of the same source and currency with a different OFX checksum is rejected as already admitted. |
| The saved review file | To `autobook decide` or `autobook apply`, which refuse one that is not a private regular file of the user, or whose privacy they cannot check. |

What it gets back: an exit code, `--json` output on standard output, and the
review file from `autobook review-file`.

No Autobook command starts an editor or another program. A driver that runs
ofxstatement and Autobook as separate commands combines nothing, which matters
for the licence: ofxstatement is GPLv3 and Beancount is GPL-2.0-only
([ADR-0005](../adr/0005-relicense-gpl-2-or-later.md)).

Unattended runs (homelab, no editor) are **[DEFERRED]** beyond v1: approval is a
save of the review file, which needs a human (section 7).

## 5.5 Command line

The command line is Autobook's whole interface; there are no windows. Every
command accepts `--json` for machine-readable output. None of them starts an
editor or another program (proposal 0005 §4.2).

| Command | Does | Touches the ledger |
|---------|------|--------------------|
| `autobook init` | Create the owned file with its header; print the `include` line for the user to add | creates the owned file |
| `autobook propose [--config PATH] [--producer FILE STRING]… [--originals-from -] [--json] FILE…` | Attach a producer string to the named `FILE`; original checksums are read from standard input, never from the arguments, which other users can see (proposal 0005 §4.2). Admit the statements, dedup, correlate, classify, dispose, run the batch gate, stage | read |
| `autobook pending` | Count and list pending proposals; exit 1 when there are none | none |
| `autobook review-file [--config PATH]` | Write the review file of the pending queue, with the ledger's entries under its rows, to standard output and record the review in staging | read (*Review file*, *Entries under a row*) |
| `autobook decide --from FILE [--check] [--config PATH]` | Parse a saved review file and record its decisions to staging; `--check` validates and records nothing | read (accounts, and the entries the rows match) |
| `autobook apply --from FILE` | `decide`, then book the approved rows: write, read back, assert | **write** |
| `autobook undo BATCH` | Remove what a batch created; asks for confirmation unless `--yes` — except a batch holding an S1 trade create, whose confirmation `--yes` cannot bypass (proposal 0005 §18.1): non-interactively it refuses without writing | **write** |
| `autobook forget PATH` | Remove the staging record of a pre-image the user has deleted; refuses while the file exists | writes staging (under the writer lock) |
| `autobook status` | Last run, pending counts, the version tuple in force, entries that differ from staging, kept pre-images whose content changed. | read |
| `autobook export` | Print the reader's contracts (`coa`, `corpus`, `existing`), for inspection and for the trial | read |
| `autobook trial backtest …` | Rolling-origin backtest | none |
| `autobook trial linkage …` | Linkage backtest, proposal 0002 D2; reads paperless | none |
| `autobook trial mine` | Mine rule candidates from history (proposal 0004) | read |
| `autobook trial accept` | Record this trial's version tuple for production | none |
| `autobook rules cluster` · `test RULE` | Cluster unresolved rows; score a candidate rule against history | read |
| `autobook rules accept --from FILE --coa FILE [--rules FILE] [--check]` | Take back a saved candidate file of `trial mine`: append the accepted rules to the user rules file and record them and the rejected candidates, all or nothing (section 5.2) | none: reads a `coa` contract; writes staging and appends to the user rules file |

Exit codes (proposal 0005 §4.3):

| Code | Meaning | Written |
|------|---------|---------|
| 0 | Done | as the command says |
| 1 | Nothing to do | nothing |
| 2 | Usage or configuration error, a staging store that belongs to another owned file included | nothing |
| 3 | The batch gate or the version gate refused | nothing, except the source holds a refused `propose` records (proposal 0005 §9.3) |
| 4 | The ledger is not writable as expected: the owned file is not included, its root-name options differ from the main file's, a ledger file changed during the run, another Autobook run holds the writer lock — or a **conflict**: the owned file was saved, or its permissions changed, during the write | nothing, in a refusal. In a conflict, staging records nothing as applied, but the entries may still be in the ledger (a save that kept them, such as an edited narration, stays at the owned path): the user's saved version is at the owned path, every displaced version is kept as a file beside the journal, and `autobook status` names them; the driver reports a conflict for the user to resolve, not a clean refusal, and must not retry until `autobook status` shows it resolved |
| 5 | The review file, or the candidate file of `rules accept`, did not parse, or is not private (proposal 0005 §12); the line number or the reason is on standard error | nothing from the review file; for `apply`, a journal recovery that ran before the parse stands and is reported |
| 6 | The read-back or an assertion failed; no row of the batch was committed | nothing of Autobook's remains: the owned file holds its previous content again. A change to another included file that caused the failure is someone else's edit and is left as it is. If the batch was exchanged in, the previous file was restored and the rejected batch is kept as a pre-image beside the owned file and recorded in staging; a matched-only batch wrote nothing, so there is nothing to restore and no pre-image |
| 7 | A statement was rejected at admission; the reason is reported per file | no line staged from that statement; its rejection and any source hold it raises are recorded (proposal 0005 §5); the other statements of the call proceed (a periodless source's first call: all or none, its holds against a discarded statement discarded too, proposal 0005 §5) |

The numbering is fixed: `propose` returns 7, so the first command that returns 3–7 has
landed. The ledger-load errors of `export` and `propose` stay at 2, provisionally, until
the writer lock of #38 lands and the reader separates the refusals that are code 4.

Of these commands, four exist today: `autobook export` and `autobook propose` (below),
`autobook trial backtest` (section 6.6), and the linkage backtest, which for now runs as
`python -m autobook.pipeline.trial linkage`.

### `autobook propose`

```
autobook propose [--config PATH] [--producer FILE STRING]… [--originals-from -]
    [--json] FILE…
```

It reads the configuration (`$XDG_CONFIG_HOME/autobook/config.toml`, or `--config`), the
rules file and the normaliser profiles, opens the staging store
(`$XDG_DATA_HOME/autobook/staging.sqlite3`), begins the transaction of the call and reads
the rules file again under its lock (*Disposition*, *As built*), checks that the store
belongs to the configuration's owned file, binding one that is unbound (*One store per
owned file*),
loads the ledger the configuration names through the reader as `export` does (for the
`coa`, the `corpus` and `existing`), admits each `FILE` as *Admission and dedup* describes,
makes the `skipped` rows `pending` again, and then, for the pending rows, searches the
ledger, classifies them through the rules file and then kNN, pairs their transfers and
screens their creates (*Disposition*), all in one transaction. It writes staging only:
never the ledger. It starts no editor or other program.

- `--producer FILE STRING` attaches a producer string to the `FILE` argument of the same path
  string, and `--originals-from -` reads the original checksums from standard input as
  NUL-ended `checksum<TAB>path` records, the path compared as raw bytes with the `FILE`
  argument as the system passed it (proposal 0005 §4.2). The value is stored in
  `statements.producer` and `statements.original_checksum`. Standard input is read as bytes
  only, never as text encoded again, which could not say which bytes a path was.
- A checksum that is not 1 to 128 printable ASCII characters without spaces, a record
  without a tab or not ended by a NUL byte, a record or `--producer` naming no `FILE`, a second
  one for the same file, a `--producer` string that is not UTF-8 (staging stores it as text;
  "--producer N is not UTF-8"), the same path given twice, and, with `--originals-from -`, a
  standard input that is closed or offers no stream of bytes are usage errors (exit 2) whose
  message names the record's or argument's position and never the checksum or the producer
  string.
- Standard error carries one line per rejected file: `file N: rejected: REASON`, with the
  argument position and the fixed reason, followed in brackets at most by argument positions
  or statement checksums. The one exception is the two reasons of the opening against the
  ledger (*Admission and dedup*, above), whose brackets name the ledger account and the day,
  and for a mismatch the ledger's balance, the statement's opening balance and their
  difference; never a memo, name, institution ID or path. Standard output carries `file N:
  admitted` or `skipped` for the rest, or with `--json` one document, a list of `{position,
  checksum, status, reason}`.
- While pending rows are `out_of_scope` (*FX-leg gate*), standard error also says how many
  bank lines Autobook cannot book and the user has to book by hand, and in a second note
  how many of them may be in the ledger already: the numbers only.
- Standard output is kept for that report as `export` keeps it for the contracts (below):
  what the ledger's plugins write to it, while the ledger loads or as the process ends,
  goes to standard error. A report that cannot be written (a full disk, a closed pipe, a
  standard output closed from the start) is said on standard error; the decisions were
  committed before it, so the exit code still tells what admission did.
- **Exit codes:** 0 when nothing is rejected (a call whose files are all skipped included); 7
  when any statement is rejected, the others of the call proceeding and every decision
  committed once; 3 for a gate that refuses the run (a source's `periodless` setting that is
  not the one its admitted statements record); 2 for a usage, configuration or store error
  (a rules file or normaliser profile that is not accepted included), a store that belongs
  to another owned file, for a ledger that does not load (provisional, above), and for one
  the search or the screen cannot be answered from (*Disposition*). In
  exit 2 the store's rows are left as they were (an older store may already have been
  upgraded, *Staging store*, but not where the configuration, or the rules file or a
  profile at its first read, is refused; a rules file refused only when it is read again
  under the lock leaves the store made or upgraded). On a refused store nothing is printed
  on standard output, with `--json` too.

### `autobook export`

```
autobook export --ledger <main file> --source-account <account>
    [--source-account <account> …] [--contract coa|corpus] [--json]
```

It loads the ledger once through the reader (section 5.3) and writes nothing but
standard output. The configuration file (proposal 0005 §4.5) does not exist yet,
so its inputs are flags:

- `--ledger` names the ledger's main file.
- `--source-account`, at least one, is a source account as the ledger writes it
  (`Aktiva:Girokonto`). It decides which transactions are `corpus` rows, and the
  ledger must open it.
- `--contract coa` or `--contract corpus` prints that contract only, so
  `--contract corpus > corpus.json` is a `--corpus` input of the backtest.
- `--json` is accepted, as by every command. The output is JSON either way.

**Output.** One document per line, `coa` then `corpus`, each exactly the text
`autobook.contracts` serialises (section 5.1), in UTF-8. `export` does not print
`existing`: the reader builds it only for a request of searches and screen windows
(section 5.1), which `export` has no flags to give. Every contract is built
before any is written. Standard output is kept for them: before the ledger loads,
`export` takes a copy of standard output to write them to, and points standard
output at standard error for the rest of the process, or at the null device if
standard error is closed (`2>&-`, as cron or a supervisor can start a command).
Whatever else is written to standard output, by the ledger's plugins while it loads
or as the process ends (through `sys.stdout`, to the file descriptor, through C's
stdio, from an exit handler), goes there. A failure prints no contract and says why
on standard error, without a traceback; with standard error closed, the exit code
is all it gives. Load errors are listed as the reader reports them,
`file:line: message`. A Python traceback, which Beancount puts in a load error
for a plugin that fails or cannot be imported, is shown without its stack frames:
every exception in it stays, with its chained causes, an exception group's
sub-exceptions and a syntax error's file and line. Text that only mentions a
traceback is shown as it is. Ctrl-C ends the run with a one-line message, also
when a plugin passes it on inside an exception group. Only a failure or an
interrupt while the output is being written (a full disk, a closed pipe, Ctrl-C)
can leave part of it behind. With standard output closed from the start (`>&-`) the
contracts cannot be written, which is a failure like any other; what the ledger's
plugins write still goes to standard error.

**Exit codes.**

| Code | When |
|------|------|
| 0 | The contracts were printed |
| 2 | Usage or configuration error: arguments missing or refused, `--ledger` is not a file, a `--source-account` the ledger does not open |
| 2, **provisional** | The ledger loaded with errors, or the reader refused it; also any other failure to read it or to write the output |
| 130 | Interrupted (Ctrl-C), the status a shell gives a command its interrupt ended |

The provisional 2 does not say these are usage errors. Proposal 0005 §4.3 gives
some of the reader's refusals code 4 (a ledger file changed during the run), but
the reader does not yet separate those refusals from the others. They move to 4
when the numbering is fixed.

**Saving the review file stays the only approval.** `decide` and `apply` take
the saved file; there is no other path from a command to staging decisions or
to the ledger. Whether anything richer than the review file is built (a Fava
extension, a terminal UI) is **[OPEN]** and decided at the last build step (packs and packaging), on
what the review file has turned out to lack (proposal 0005, *Open questions*).
