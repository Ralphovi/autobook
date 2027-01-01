# Threat model: Autobook

Reviewer-facing summary of what can go wrong, who or what causes it, and how bad each
outcome is. The design it describes is
[proposal 0005](../docs/design/proposals/draft/0005-beancount-ledger.md) (OFX statements
into a Beancount ledger), applying
[proposal 0002](../docs/design/proposals/draft/0002-document-driven-booking-via-paperless.md)
(documents via paperless-ngx) and
[proposal 0004](../docs/design/proposals/accepted/0004-rules-first-mined-from-history.md)
(rules mined from history) where 0005's *Relation to the other proposals* lists them.
Proposal 0001 and proposal 0003, the earlier design, are superseded. The architecture is
described in [the architecture](../docs/design/architecture/README.md); the design-level
model (assets, trust boundaries, mitigations) is
[chapter 14](../docs/design/architecture/14-threat-model.md); reporting a vulnerability is
in [SECURITY.md](../SECURITY.md). Most of the design is not built yet. Each component
below says whether it is **built** or **designed only**, judged by the code on `main`,
and each change that lands code updates this file to describe the code. Where the design
and the code differ, this file describes the code.

## What this project does

Autobook is handed OFX statements by a driver. It proposes the destination account for
each line and, after the user approves the proposals in a review file, appends the
bookings to the user's Beancount ledger: transactions only, into one owned file.

```
  driver (a separate project, outside Autobook): gets statements, converts them to OFX
   │  OFX files, each with an optional producer string      ▲ exit code, --json,
   │  and an optional original checksum; the saved          │ the review file
   ▼  review file                                           │ (standard output)
 ┌─ Autobook ──────────────────────────────────────────────────────────────────┐
 │ parse ─> admit ─> normalise ─> dedup ─> correlate ─> classify ─> dispose    │
 │                                          rules → kNN → LLM (tail)           │
 │ ─> batch gate ─> stage ─> review file                                       │
 │                                                                             │
 │ ledger package: reader (reads every file) · writer (appends to owned file)  │
 └──────────────────────────────────┬──────────────────────────────────────────┘
                                    ▼
      main.beancount ── include ──▶ autobook.beancount (owned)
      every file is read; the owned file is the only one written
```

Autobook starts no editor and no converter, and downloads no statement: the driver does
those (proposal 0005 §1, §4, §12; chapter 14 §14.2). The one program Autobook starts is
`secret-tool lookup`, to read its own credential.

- **Pipeline** (Python; one process; designed only except the blocks named below): the
  stages from an admitted statement to an approved row. It stages proposals in SQLite
  (or PostgreSQL; proposal 0005 §11).
  - The **staging store** (`src/autobook/staging.py`) is built in part (#160, #31):
    SQLite at schema version 7, with every table and column of proposal 0005 §11, the
    FX-leg gate's two columns of `proposals` (version 6), the owned file the store belongs
    to, and the records of the mined rules: the acceptances
    and rejections `rules accept` writes, and the count of corrections review recorded
    against each rule, which `decide` writes in the transaction of the decision (version
    4). Of the section 11 tables only `statements`, `statement_lines`, `proposals` and
    `correction_holds` are written, by admission (a proposal is staged `pending`, with the
    line's facts and an `AB-` ULID); a pending proposal's classification columns,
    `matched_entry` and `match_source`, and `transfers_pending`, by `propose`; `reviews`,
    by `review-file`; and the decision columns of `proposals` (`status`,
    `approved_account`, `approved_splits`, `human_correction`, `revision`,
    `matched_entry`, `match_source`, `applied_entry`), by `decide` (#194, *Review file*,
    below); the others are empty. `propose` writes some of the decision columns too: it
    raises `revision` with a changed proposal, trims `human_correction`, and makes every
    `skipped` row `pending` again (#279; *Classification*, below). It moves no other
    decided row. An older store (version 1 to 6) is upgraded in place, in one
    transaction when `propose` or `review-file` opens it, or by `rules accept` in the
    transaction of its records. Every step but one only adds tables and columns. The
    step to version 7 changes rows, once (#303): each `rejected` proposal becomes
    `skipped`, and a `chosen` match on it is cleared; a row claims no entry in either
    status. Only an `x` in a review file had written `rejected` until then, which `decide`
    now refuses. The step approves nothing and keeps the row's `revision`, so until the
    next `propose` raises it, a review written before the row was rejected can still
    approve it, with the user's own `a`.
    `decide` opens the store as it is and never creates or upgrades one, so a refused file
    leaves it byte-identical. On a store older than version 4 it refuses (exit 2,
    `--check` too) a decision that would record a correction against a rule, which it
    could not count.
    There is one default store per user, whatever ledger the configuration names, so the
    first `propose` that commits binds it to the configuration's owned file (version 5:
    `owned_file`, the parent directory resolved plus the file name, as bytes), and
    `propose`, `decide` and `review-file` refuse a configuration naming another with exit 2,
    before anything is written. This is the interim until `autobook init` (#38) binds by the
    store's UUID. Limits: the first `propose` decides, and a store that already mixes two
    ledgers is not detected; a moved owned file is refused until the configuration points
    at the old path again; two stores used for one owned file are not detected (#38); an
    owned path that is itself a symbolic link is known by the link's own path, so pointing
    it elsewhere is not noticed (#110); `decide` on a store not yet bound checks nothing;
    `rules accept`, `trial mine` and a `review-file` with no pending row read no
    configuration and use whichever store `XDG_DATA_HOME` selects. It is private (directory
    0700, file 0600; a store with wider permissions, another owner or an unknown schema
    version is refused), and one `propose` call is one `BEGIN IMMEDIATE` transaction,
    committed once or not at all (*Statement admission*, below); a `review-file` or `decide`
    call is one too.
    PostgreSQL, and what apply, undo and the journal do with the store (`applied`,
    claims the loaded ledger decides, pre-images), are designed only: their columns and
    tables exist, and nothing writes them.
  - Built under `pipeline/`: the **normaliser** (`normaliser`), and the OFX parser
    (`statement_source`) and `admission`, which `autobook propose` runs (*Statement
    admission*, below). `propose` runs the normaliser on the pending rows and, where the
    kNN thresholds are set, on the corpus and the corrected rows.
  - `batch_gate` and `model_adapter` under `pipeline/` are stubs. Of
    `correlator`, the `match_existing` search, the transfer pairing and the screen of
    creates against booked entries are built (*Correlation pass*, below).
- **paperless-ngx client** (`pipeline/paperless`, built; its one caller is the linkage
  backtest, below): reads
  bill metadata, document history and a count of visible documents from the user's
  paperless-ngx over its REST API.
  - It issues `GET` only.
  - It sends the token only to the configured origin (scheme, host and port), never
    across a `next` link or a redirect to another origin; it follows no redirect and
    reads no proxy variable.
  - It requests only metadata fields, never `content` or `title`, and never logs them
    (it logs nothing). The document list is asked for the bill fields on every page,
    whatever a `next` link says, and a row with any other field is an error. Two
    answers carry more than was asked for, because paperless-ngx 3.3.0 cannot be told
    to leave it out: `/metadata/` (file names, file metadata) and `/history/` (each
    entry's changed values, which can include an old and new title or content). The
    client keeps only the checksum, and a history entry's time and user name; the
    rest is dropped unread, and no error quotes a response or chains to an exception
    that holds one. Bill matching does not read history (#146).
  - The token comes from the Secret Service, read with `secret-tool lookup` (the one
    program Autobook starts); it is never on a command line, in a file or in an error,
    nor on an error's `__context__`.
  - It downloads no statement, and stamping does not exist yet.
- **Statement admission** (built in part, #160, #161 and #31: `pipeline/statement_source`,
  `pipeline/admission`, `staging` and `config` exist and `autobook propose` runs them; what
  is still designed only is named below; proposal 0005 §5): parses each OFX file the driver
  hands over with Autobook's own standard-library parser (§4.1) and takes the account
  ID, currency, period, ledger balance and, per line, the ID, date, amount, name and
  memo from that file, from nothing else. A statement is admitted whole or rejected
  whole, with the reason recorded and no line staged (exit 7). A statement is never
  "repaired" to make it admissible: a line that rejects it is not dropped or changed
  instead (AGENTS.md, *Autobook does not second-guess a well-formed statement*).
  - **As built (#160, #161, #31).** Every reason below that needs one statement, the
    configuration and the ledger's `coa` is built, with dedup and the overlap rule (each
    line is staged once; a statement that contradicts the staged lines on days both cover,
    in a currency either carries or observes, is rejected whole), the balance chain (the
    check, out-of-order rechecks, the pair rule, periodless chains, the retry within a
    call) and the hold scan of every file not skipped. A new line key already staged (the
    `(checksum, ordinal)` key of a source whose `ids` changed, which a FITID staged before
    can be written as) is one file's rejection, never a failed write that ends the call.
    Each rejection is judged again on the next handover. The pair rule's scan of a rejected
    file compares a closing balance with the nearest admitted one covered between (the
    admitted ones agree among themselves), and leaves a date an admitted statement states a
    balance on to the same-day comparison. A changed `periodless` setting refuses the run (exit 3) with
    nothing recorded, the holds of §9.3 not yet among it, and a periodless statement in
    another currency than its chain's is rejected (the version gate is #46). A source
    account's `open`
    must declare each currency the statement uses: one that names none rejects it. The
    parser refuses a repeated once-only element, an element it reads
    standing out of its profile place (a nested list, balance, account aggregate, record or
    correction marker; an `FI` outside the sign-on), a tag name not in upper case, an
    aggregate of the profile written as a leaf or as an empty element, a `CURRENCY` that
    names no currency, markup that is no tag (`<NAME x>`, a `<NAME` with no `>`, `<!x>`:
    never read as text, so it cannot hide a record or a correction marker in a `NAME` or
    `MEMO`), and a closing tag written with the `/` of an empty element (`</STMTTRN/>`, which
    the scan still reads as the end of its record), instead of reading the first, dropping
    the rest or taking `CURDEF`; it keeps `NAME` and `MEMO` exactly as written, trimming
    nothing (an unclosed one's text is all of it up to the next tag, so the same bytes read
    the same closed or unclosed), refuses a header declaring a character set other than
    UTF-8 or ASCII (`ENCODING:USASCII` with `CHARSET:NONE`) as "unsupported character
    set" instead of decoding it as UTF-8 (an ASCII file is read as ASCII: a byte above 127
    in it does not parse), counts a nested statement as a second one, reads a card's issuer
    from the sign-on only, and, in a file of several bodies (elements at its top level; an
    `OFX` below the top level is no body), from the sign-on of the card's own body, wherever
    in it and however deep (past the depth limit too), never from another body's: a body
    without one gives its cards no issuer, reads amounts and dates in ASCII digits only (a fullwidth or
    Arabic-Indic digit is no number), decides whole cents on the exact value of every line
    and every stated balance (`AVAILBAL` included; a `BALLIST` entry of `BALTYPE` `PERCENT`
    or `NUMBER` is a rate or a count, no balance), and rejects an amount outside SQLite's
    64-bit integer as one file's problem; a balance whose amount is empty is no balance: it
    dates nothing, so it moves no file ahead in a call, carries no currency, and its
    currency counts for no currency check. A file cut off, even inside a character,
    holding bytes not in its encoding (each read as U+FFFD, so what follows one is read
    too), broken by a syntax error (stray text, markup that is no tag, a stray or missing
    closing tag, an SGML comment, nesting deeper than 40 levels), or refused for its header
    (another character set included) still has its intact records and balances scanned
    for holds; past the depth limit the parser keeps no more than 40 levels open by letting
    go of one below the element the new one opens in: the innermost one the scan reads
    nothing of (only where every one open there is one it reads, the innermost but the
    statement the new element is in), so wrappers of any depth and kind (records, balances,
    accounts and statements included) hide no record, closing balance or statement from it,
    and a correction marker read in an element let go of counts at once (but in a record
    opened there, which counts it if intact); an element let go of stays open, remembered
    in a few bytes, and ends only at its own closing tag or one around it, so a stray
    closing tag after a nesting in a record cannot end it early and hide its marker; a
    correction marker's name in markup that is
    no tag still marks its record; what a comment holds is not read, and neither is a file
    that opens with an XML declaration (OFX 2.x). The driver's original checksums are read from
    standard input as bytes only, so a path is compared byte for byte; a standard input
    that offers no bytes is a usage error, and so is a producer string that is not UTF-8
    (staging stores it as text), named by its position, never its value. A malformed file
    costs a few times its size in memory, and time in proportion to its size: the header is
    checked one row at a time, only the statement the reader may return is kept as a tree,
    and a closing tag finds what it ends in a few steps, an element of no profile by its
    name in a hash table of the names open (Python's randomized string hash; with
    `PYTHONHASHSEED` fixed, names could be crafted to share a bucket); tag names are never
    interned. The hold scan tells its entries apart in time proportional to the file on
    every interpreter (3.11 to 3.14): a statement's closing balances are read once for all
    its accounts, never hashed again for each (Python 3.13 and before do not keep a
    tuple's hash), numbered by the randomized hash of their bytes (amounts can be written
    to hash alike as numbers, not as bytes; with `PYTHONHASHSEED` fixed, they could be
    crafted to share a bucket) and compared balance by balance only where those numbers
    are equal; a currency or an issuer longer than OFX writes one (32 characters) is kept
    as one string, so that it compares in a step, however long; and a statement let go of
    past the depth limit is reported again for its first correction marker only, not for
    each. However many statements a file holds, its hold scan reads staging a bounded
    number of times while the call holds the store (the admitted identities' sources once,
    each matching source's admitted statements once, each distinct hold written once), so
    a file of many statements cannot stretch the time the store is held per statement.
    A reason is fixed text (but for the two memo-format version numbers, which are ASCII
    digits taken from the producer strings), and so is every line of standard error `propose` writes about a statement
    (its argument position and the reason, followed at most by argument positions or by the
    checksums of statements it does not reconcile with): a memo, name, account or institution ID, amount or
    path never reaches either, or a stored reason. **One exception**, on standard error only:
    after "opening balance does not match the ledger" the line names the ledger account, the
    day, the ledger's balance, the statement's derived opening balance and their difference,
    and after "the ledger's balance is not a whole number of cents" the account and the day,
    since the user needs them to correct the ledger. The stored reason and `--json` hold none
    of them, and no memo, name, institution ID or path is shown. The store directory is mode 0700 and the
    file 0600, and a store with wider permissions, another owner or an unknown schema version is
    refused. There is no writer lock yet (#38): one call is one SQLite `BEGIN IMMEDIATE`
    transaction, committed once or not at all; a recheck's rewritten record and a periodless
    first call's withdrawal are part of it.
  - **What rejects a statement** (proposal 0005 §5):
    - the file does not parse as OFX or is outside the v1 OFX profile (OFX 2.x, for
      example; proposal 0005 §4.6), or holds more than one statement;
    - its original checksum is already recorded for an admitted statement of the
      **same source and `CURDEF`** with a **different OFX checksum** ("already
      admitted from the same original statement"; the guard, below), or copies of one
      unadmitted file come with different producer strings or original checksums
      ("one file, two producers", "one file, two originals");
    - a bank, card or settlement statement holds a **correction or reversal record**
      (`CORRECTFITID` or `CORRECTACTION`, either alone, or `REVERSALFITID`): it is
      rejected whole and the source held, because how such a record changes the staged
      lines is not designed; the user books the correction by hand;
    - balances stated in more than one currency; a line without date, amount or
      currency; an amount (a line's or a stated balance's) not in whole cents;
    - an account identity that is not configured or matches more than one source; a
      statement, line or balance currency that the ledger account's `open` directive
      does not declare, or the configuration does not list for the source;
    - a period that is missing ("period missing") or ends before it starts; a
      `DTSTART`, `DTEND` or `DTASOF` with a time other than `000000` (or `235959` on a
      cutoff) ("intraday cutoff not supported"), the `DTASOF` of every stated balance
      (`AVAILBAL` and `BALLIST`'s too, which would otherwise carry their currency over the
      whole day); a closing balance dated before the
      period starts; a line dated after the closing balance's date or the period end,
      or, in v1, before the period starts;
    - on a source whose IDs the configuration declares **bank-supplied**: a line
      without a bank ID ("bank ID missing"), a bank ID twice in the statement
      ("duplicate bank ID in the statement"), or a known bank ID repeated with a
      different date, amount or currency ("conflicting line for a known bank ID");
    - a missing predecessor, a failed balance check, a failed recheck or conflicting
      closing balances, an overlap that does not match both ways (where only the
      memo-format version differs, reported as "memo format changed", §4.6 rule 7), and
      the periodless rules (all below);
    - an opening balance that does not match the ledger (**opening against the ledger**,
      below).
  - The **coverage check** and the **balance check** are separate (proposal 0005 §5),
    and both are judged **per currency**: a statement covers a day only in the
    currencies it carries (its `CURDEF`, or the currency of a balance with a usable
    date), so a statement in one currency never fills a gap in another.
  - **Which gap rejects and which only defers** (proposal 0005 §5, *A missing
    statement*). Of the uncovered days, only a **missing predecessor** rejects the
    statement ("previous statement not admitted"), whether or not it states a balance:
    in a currency it carries, an uncovered day between the latest day admitted
    statements of the source cover in that currency and the first day this one newly
    covers (one no admitted statement already covers).
    The file is checked again from the start when handed over again, so it is admitted
    once the missing statement is. Any other uncovered day does not reject: a day
    further back in the chain, or after the period end (up to a later as-of date),
    makes the balance check **not possible**, the statement is admitted, and its
    closing-balance assertion after writing is **deferred** until the day is covered
    (§10.3 step 7). A statement admitted before its predecessor stays admitted when the
    predecessor arrives and reveals a gap: its recheck is recorded as not possible and
    its assertion deferred.
  - The **balance check** is chained (proposal 0005 §5). The opening balance is the
    latest end-of-day closing balance of the same source and balance currency, dated
    before this statement's period starts, **from an admitted statement that covers its
    own as-of day**: a balance dated after its own statement's period never anchors.
    Over the interval (the days after that date up to this statement's as-of date), the
    lines in the balance currency must sum exactly to closing minus opening, counted
    this way: on the days this statement covers, **its own lines**; only on the other
    days of the interval, the admitted statements' lines, each counted once as the
    overlap rule matched it. A line this statement omits is therefore never supplied by
    another export of the same days. A mismatch rejects the statement. Where the check
    cannot run, it is recorded as **not possible**, not failed, and the statement is
    admitted unless the ledger disagrees with it (*Opening against the ledger*, below):
    no closing balance, an undated one, no admitted balance that can anchor it (a
    source's first statement in a currency, periodless or not; one that ends before the
    earliest admitted one starts; one whose earlier statements state no dated balance),
    or an uncovered day that only defers (above). Every admitted statement records how
    its check ended.
  - **Opening against the ledger** (proposal 0005 §5). Where no admitted statement of the
    source states a balance in the statement's currency that can anchor a check, and the
    account has no bookmark in it, the statement's closing balance less its lines, back to
    the first day of the unbroken coverage, must be the ledger's balance at the end of the
    day before, or the statement is rejected whole and nothing is staged. An entry dated
    before that first day is taken out of the ledger's balance where it is the only
    `match_existing` candidate of a line dated from that day on, of this statement or
    staged already: the bank booked it later. A staged line whose saved decision asks for
    another booking than the entry takes nothing out: one approved to be booked as an entry
    of its own, or a pending one on which the user typed an account that the entry does not
    move. The comparison runs after every other admission rule, and only where the statement
    states a dated closing balance and every day up to it is covered. The check of an
    admitted statement still records that it was not possible: the ledger is compared with
    and is no anchor.
  - **Out of order:** each admitted statement whose check the new one changes is checked
    again. A failing recheck rejects the new statement and holds the source, because
    either file may be the wrong one. A recheck that lacks coverage is recorded as not
    possible, not failed.
  - **Conflicting balances** (proposal 0005 §5): the end-of-day closing balances of the
    source and currency, this statement's and the admitted ones, are compared in pairs.
    Two dated the **same day** must be equal. Two on **different dates** may differ:
    they must reconcile, the later minus the earlier equal to the sum of the lines on
    the days after the earlier date through the later one, from statements carrying
    that currency and counted as the balance check counts them, and they are compared
    only once every one of those days is covered in that currency (by statements
    carrying it, this one included); a pair with an uncovered day between them is
    compared when a later admission covers it. A periodless source has only the
    same-day comparison. A pair that fails rejects the statement and holds the source,
    as a failing recheck does. For a statement the call rejects, the pairs held are
    those that judging it again against the statements the call finally admits finds
    failing (none where an earlier rule would then reject it), and the rejection names
    their statements, none where there are none. The pair the balance check itself
    compares (this statement's opening and closing balance) is that check. It runs
    first: its failure rejects the statement with no hold of its own, and no other pair
    and no recheck is evaluated, but the scan for holds below still runs and can hold
    the source.
    - **Every rejection still scans for holds** (proposal 0005 §5). Whatever the reason
      a file is rejected (a failed balance check, an unresolved overlap, an
      original-checksum match or more than one statement in the file, for example),
      every readable statement of the file, and every intact record of one that is
      incomplete or truncated, is still scanned for correction markers (a cash
      statement's correction or reversal records, above) and for end-of-day closing
      balances that conflict with an admitted one, and their holds are recorded before
      it stops; no line is staged. The rejection keeps the reason it was rejected for,
      and the hold is recorded with it. A rejected statement's valid end-of-day closing
      balance is compared with the admitted ones of the source and currency: with each
      one dated on its day, and, where none is, by the pair rule above, with the nearest
      one on either side where admitted statements alone cover every day between them
      in that currency, the earlier first (for a periodless source, the same day only).
      The nearest suffices, since the admitted balances covered between agree among
      themselves. The holds of both, and the pair rule's, are those of comparing the
      statement with what its call finally admits, after the retry and a periodless
      source's all-or-none first call, so they do not depend on where it sorts in the
      call. The scan resolves the file's identity against the identities staged with
      admitted statements as well as against the configuration, so a source the
      configuration no longer maps is still held. The other balance
      must be an admitted statement's: a hold raised only against a statement that a
      periodless source's first call then discards is discarded with it.
  - A **periodless source** (proposal 0005 §4.5, §5) is chained statement to statement,
    not by coverage, so the missing-predecessor and out-of-order rules above do not apply
    to it; *Conflicting balances* does. Every statement must state an end-of-day closing
    balance, with every line in the source's one currency and the date shape of §4.6
    rule 3, or it is rejected, so "no closing balance" never applies there.
    - The source's **first** statement covers its own period, and its check is recorded
      as not possible (no predecessor), as for any source's first statement. A source
      with no admitted statement starts its chain only from a call in which all its
      files are admitted: one rejected file, for any reason, rejects them all, and a call
      holding a file not attributed to exactly one source starts no periodless chain. A
      file of several statements that would not parse if it held one, whichever of them
      is misshapen, is attributed to none.
    - Every later statement is admitted only onto the chain's latest statement, its
      predecessor. One whose closing date is not after the predecessor's ("periodless
      statement out of order"), or that has a line dated on or before it, is rejected.
      A failed check against the predecessor rejects it ("previous statement not
      admitted, or lines do not reconcile") with no hold of its own, since a missing
      statement is the likely cause; the scan for holds above still runs.
  - The **overlap rule** matches both ways and counts, per currency (proposal 0005 §5,
    *Overlap is judged per currency*). Where an admitted statement of the source covers
    the same day, the lines of that day in a currency both carry must match
    **count-aware in both directions** (on the bank's line ID, else on the overlap
    tuple), not only the incoming lines, whether or not either states a balance. A
    currency only **observed** on a line, and not carried, fails closed: in either
    arrival order, a statement that carries it over the same days must contain each line
    the other only observes, and where neither carries it, any line in it, in either
    statement, rejects the incoming statement unless an admitted statement carrying the
    currency holds it, or both sides key it by a bank ID, since neither can show whether
    two such lines are one. A line staged under a synthesised key before the source
    turned to bank-supplied IDs is not trusted by its bank ID.
  - A rejection can raise a **source hold** (a correction record, a conflicting or
    failed-recheck balance): nothing more is booked into that source until the user
    resolves it, also for rows approved before the hold.
  - The **original-checksum guard** (proposal 0005 §4.1, §5): the driver may state a
    checksum of the original statement (the PDF or CSV) a file was converted from. A
    file is rejected on it only when an admitted statement of the **same source and
    `CURDEF`** already carries that original checksum with a **different OFX
    checksum**: the same statement converted twice. One original can hold several
    statements (several accounts, or one account's sections in several currencies), so
    a match across sources or currencies is not made: one PDF's EUR and GBP statements
    of one account never reject each other on it. An OFX file already admitted is
    **skipped**, not rejected, before the guard runs, whatever original checksum comes
    with it. The skip is on the OFX file's own checksum, and only an admitted file is
    skipped; a rejected one is checked again when handed over again. Autobook never
    sees the original and cannot verify the value, so the original checksum is used
    only to reject a file, never to admit or skip one.
- **Correlation pass** (`pipeline/correlator`): pairs the two sides of transfers between
  the user's own accounts so each transfer is booked once: a source-account
  `match_existing` search runs before classification, and an unmatched second side queues
  as "pending transfer".
  - Built: the search (`match_existing`), the transfer pairing (`correlate_transfers`)
    and the amount-independent screen of creates against booked entries
    (`screen_creates`), all of which `autobook propose` runs. The search writes
    nothing. Its claims are the staging store's, those of created entries included, and those of the
    matches it has just made, whatever the row's status, so two lines of one account and
    currency never get the same entry. It applies the account's bookmark itself: an entry
    dated on or before it is a candidate only if the bookmark lists it as in transit, by
    its `autobook-id` or its content hash (proposal 0005 §11.3). Every line of a source
    account with more than one currency is queued, whatever the ledger holds (§7). Nor
    does `propose` match a line whose source account is not configured, is not open on the
    line's date, or does not declare its currency (*Classification cascade*, below). Such a
    line claims nothing, so it takes the entry from no other line. Any other line is
    queued, not matched, if several candidates are left, or a content hash
    (in a claim or in the bookmark's list) leaves open which of several identical entries
    it names; if a candidate, claimed or not, has an `autobook-id` that is on more than one
    entry (an entry copied with its ID), or is claimed by another row that is `unverified`;
    and, until the steps that own them are built, if the one candidate moves more than one
    currency or is trade evidence. A queue reason is fixed text, with nothing from a
    statement or the ledger.
  - Limits of what is built. A claim is found
    only by its key, on the entries searched: an edit that changes a hand-written entry's
    hash, a removed `autobook-id`, and a changed amount or date each release it, the hold
    of an `unverified` row included (proposal 0005 §8.2). Nothing sets that status yet;
    what the hold covers is #302's, and the writer applies it (#38). The bookmark's list
    is believed as written, and nothing writes one yet (#274): a transfer is safe across a
    bookmark only if the list also names a counterpart posting no line has matched yet
    (§11.3), and a listed entry that is edited, or loses its `autobook-id`, is no longer
    recognised, so its line gets no match. "No match" is not leave to create: the claim
    that hides the entry may not be validated, so apply screens created rows again (§10.3
    step 3, #38).
  - The pairing takes the `pending` and `approved` rows with their postings and eligibility
    as its caller gives them, keeps at most one side of a pair, and replaces
    `transfers_pending` whole in the caller's transaction; that is its only write. More than
    one possible counterpart queues the whole group. A side that is not eligible, or of an
    account no longer mapped, is never kept, and its counterpart is queued. So is a row
    that would book the line of one the FX-leg gate holds, wherever that one leads. A kept
    row reserves one line in each other account of the user's that it posts into, and a line
    that matches is queued as "pending transfer". A queue reason is fixed text.
  - Limits of the pairing: two staged sides are not caught unless each is proposed into
    the other's account or the postings of one there add up to the other's amount: both
    stay create-eligible. A queued row reserves nothing, so a second side proposed
    elsewhere also stays create-eligible while its first side is queued as "ambiguous
    transfer" or "transfer amounts disagree".
  - The screen (§7, *A booked side whose amount differs*) takes the rows the pairing leaves
    create-eligible and writes nothing. It looks in the row's source account and in each
    other asset or liability account the row posts into, unimported ones included, for
    entries with an `autobook-id` that move the account the same way, in the same currency,
    within ±5 days, at any amount. One found queues the row. It leaves out only an entry
    created from a line of the searched account itself, one that a validated claim of
    that account and currency accounts for (an `applied` row's claim on the entry's current
    fingerprint, while no other entry carries its ID), and one that the bookmark of that
    account and currency accounts for (below). An ID that staging does not hold counts as
    another account's, so it queues the row. An entry that an `unverified` row claims
    queues it with the hard hold, marked in the result, whatever its date and a validated
    claim beside it or not. A window the ledger contract does not answer is an error, not
    an empty result.
    A queue reason is fixed text. A result holds the windows searched (account, currency,
    sign and dates) and each entry's ID, fingerprint, count, date and hold mark; no memo,
    name or amount.
  - Limits of the screen. It sees an entry
    only in the window and by its `autobook-id`: an edit that moves the entry out of the
    window, or takes its ID away, releases the finding and its hard hold (#302, #38). The
    entry of an account's own line is no finding in that account, by design, not even
    while its row is `unverified`. So where one side of a transfer was booked as something
    else (as income, say), the screen does not find it for the other side.
    The bookmark of the searched account and currency leaves out an entry dated on or
    before it, unless the bookmark names it as in transit, by its `autobook-id` or its
    content hash, or the reconciled period has changed: the ledger's balance at the end of
    its date is not the one it records, an identity in transit is not on exactly one entry,
    that balance less what these entries move is not the bank's, or staging holds a line of
    the account and currency up to that day that is not `applied`. It fails closed: without
    a valid bookmark, or where a fact is missing, the entry counts. The ledger contract is
    refused where what it says of an entry the screen found, or of one in transit, is not
    what the entries it lists show: a wrong date, say, could put an entry before the
    bookmark. The rest is the reader's word: which entries have an `autobook-id`, each
    entry's content hash, the ledger's balance, and an entry in transit that the contract
    does not list. The directive is believed as written, and nothing writes one yet
    (#274): one whose balances agree with the ledger, but that leaves a counterpart
    posting off its list, hides that entry. Later changes to the period that leave the
    balance as it was are not seen either, and can hide an entry: amounts that cancel out,
    or a `pad` that makes up for an added entry. Nothing writes the fingerprint a
    validated claim needs yet (#38), so until then no claim hides an entry. The mark of a
    hard hold refuses nothing by itself: the review shows the entry and the approval is
    bound to it, and refusing to book over one that has come since is not built (#38).
  - Designed only: apply's second check (§10.3 step 3, #38), which runs the screen again
    and there also covers what the batch's other rows would write (§18.1).
- **Bill matcher** (`pipeline/bill_matcher`, built; its one caller is the linkage
  backtest, below, which writes no link): links a bank
  row to a paperless bill only on an exact amount in cents, a date window and a
  compatible correspondent, and only when the pairing is one-to-one across the batch.
  - Only `linked` is a link. The document ID on a `weak` row (a bill with no
    correspondent, or one with no confirmed association) is a hint for the review file,
    never input to a rule.
  - Copies of a bill are grouped into one invoice, by checksum and by document ID.
    Among the documents the matcher's two queries return, a duplicate, a copy that
    disagrees with its twin, or a document returned in two forms because it changed
    while it was read can only fail to link. What the read does not return, the
    matcher cannot see (*Known gaps*).
  - A link changes no amount, date or account; it only makes document conditions
    available to rules and a document link available to the writer.
- **Rolling-origin backtest** (`pipeline/trial` and `pipeline/mining`, built;
  `autobook trial backtest`, or `python -m autobook.pipeline.trial backtest`): run by
  hand over a corpus export, it measures the rules it mines from history (method
  `rule`), and the kNN tier, with token-Bayes as a negative control, on all rows and on
  the residual the rules leave, month by month: each month is tested against an index,
  and rules, mined from the rows dated before it only. It is evidence for the gate
  thresholds and for proposal 0004, which a human decides; it never sets them.
  - It reads only the corpus file, the `coa` file (`--coa`) and the normaliser profiles
    (it builds no paperless client, reads no token and opens no ledger) and writes
    nothing but `--out`.
  - Tier-1 rules are keyed on a creditor ID extracted from the counterparty-influenced
    `raw_memo`. The ID is trusted only from a memo with exactly one `CRED+` tag that
    stands before any `SVWZ+`, `ABWA+` or `ABWE+` tag, and only as an ASCII value in the
    creditor-identifier shape, a German one (`DE`) with exactly 18 characters. Text after
    one of those three tags can at most remove a row's creditor ID, sending it to the
    merchant-pattern tier; it can never supply one. Where the bank wrote no `CRED+`, any
    other text can supply one, including the value of `EREF+` and text with no tag in
    front. The rule engine reads IDs with this same extractor, so a payer who controls
    `EREF+` or untagged text on an incoming payment can pick which creditor-ID rule
    matches, among those whose `source` and `sign` fit the line. The rule assumes the
    bank writes the creditor ID before the purpose text; the report counts refused IDs by
    reason so a real history can show where it does not hold.
  - The mining library's `Candidate` and `MiningRow` hold creditor IDs, tokens and
    accounts in memory; those fields are kept out of `repr` and out of every message, and
    a refused setting is named by its field, never its value.
  - The report holds counts, rates, versions, thresholds and months only: no memo,
    token, merchant, creditor ID, account, amount or day. It is written to a new file
    beside `--out` and moved over it, as the linkage backtest's is.
- **Rule candidate file** (`pipeline/rule_candidates`, built; written by
  `autobook trial mine`): the rules mined from a corpus export, for the user to decide on,
  one line each with its held-out numbers and the rows it gets wrong. `autobook rules
  accept` takes it back (below).
  - It holds tokens, creditor IDs and accounts. It is a new file, mode `0600`, moved over
    `--out`; the command prints nothing but a note on standard error for each rule it does
    not offer that it would have offered flagged (a stale rule mining no longer finds, or
    a rule offered only flagged whose line the user rejected at the same held-out numbers:
    a stale rule's, or the `stale:0:C` line of a rule the rules file lacks), and a refused
    rules file is named by the kind of error only, since a rule ID is the user's own label.
    The note names a rule only by an ID of the form of a mined rule's, `mined-` and a hash
    of its candidate, which shows no token, creditor ID or account; a stale rule with any
    other ID (a rule of the user's marked mined, or a mined rule renamed) is counted, never
    named. A rejected line's rule always has such an ID: mining gave it.
  - Counterparty memo text reaches it as the match column and in comments: from the
    corpus export, and, under a stale rule's line, from the raw memo of each staging row
    review corrected away from that rule. Both are JSON strings with control, format and
    line-separator characters escaped, so a memo cannot add a line, a column or a
    candidate.
  - `--out` is refused when it leads to the same file (device and inode) as the rules
    file, the default rules file or the staging store. The command reads the rules file and
    never writes it, and it reads staging's rejections, acceptances and correction counts
    and writes nothing there: a candidate whose rule has an acceptance record is not offered
    again unless the rule is stale (proposal 0004 §4: a mined rule of the rules file review
    has corrected since its latest acceptance, one its latest acceptance left suspended,
    or one with no acceptance record). A stale rule is offered again on a line flagged
    `stale:N:C`, its acceptance and correction counts, on numbers that count as a miss
    each row of staging it proposed whose correction still disagrees with it; so is a rule
    the rules file lacks that review corrected and that has no acceptance record
    (`stale:0:C`).
  - A check value per line binds the measured columns, the candidate ID, a stale rule's
    flag and the header's cutoff and bars, so a flag removed, added or edited in place is
    refused as an edited line. It catches an editor's slip; it is not a signature.
- **Rule acceptance** (`pipeline/rule_accept`, built; `autobook rules accept --from FILE
  --coa FILE`): the only route of a mined rule into the user's rules file.
  - The candidate file is checked as the review file handed back is (`pipeline/handback`),
    and any bad line refuses it whole (exit 5). Refusals hold a line number and a fixed
    reason, never a token, creditor ID, account or rule ID. The only messages that name a
    rule are two notes on standard error, by its mined rule ID, `mined-` and a hash of its
    candidate: that a rule the rules file says is `auto = false` meets both bars again,
    and that a rule review corrected before any acceptance measured it meets both bars but
    stays suspended.
  - It appends one block, a `[[rule]]` per accepted line, with one `O_APPEND` write (one
    call, never a second for the rest) inside one staging transaction, checking the
    file's path and bytes before the write and before the commit (the path first, the
    content read last, in one `pread`). Each line is decided from the acceptance records
    and correction counts read under the transaction's lock. Staging records the accepted
    rules and the rejected candidates in the same transaction.
  - A flagged (`stale:N:C`) line records an acceptance with its numbers and C as the
    baseline, and lifts the rule's suspension only where those numbers meet both bars; it
    appends nothing where the rules file holds the rule, appends it only where the file
    lacks it and it was never accepted, and never raises a written `auto = false`. It is
    refused where the rule has been accepted or corrected since the line was written, was
    accepted and is no longer in the file, or is in the file changed in any field but
    `auto`, `held_out` and `mined_cutoff`, where its target was edited, and where a bar in
    the file's header is below the one the rule's latest acceptance was held to (compared
    as numbers). The bars are the user's to choose when mining, so without that a user who
    saw the miss could mine again at lower bars and lift the suspension on them; with it,
    no acceptance of a rule holds lower bars than the one before it. An unflagged line of a
    rule review has corrected is refused whether or not the file holds the rule, so no
    acceptance puts a rule in force on numbers that never saw a correction. Such a rule's
    flagged line is `stale:0:C`, C above 0: with no acceptance record there were no bars
    to hold it to, and its own bars, chosen with the corrections in view, would be the ones
    each later acceptance is held to. So no acceptance of it lifts its suspension, and one
    appended from that line is `auto = false`: bars lowered once a miss was seen cannot
    lift it in one step, or in two.
  - A save before the final check is caught: the call exits 2 and records nothing. A call
    that does not commit takes its write back only where the path still names the file it
    wrote to and that file holds exactly the bytes read and the part of the block the
    descriptor's offset says got in, and only under the staging lock, taken again where an
    error such as a full disk ended the transaction, so that no rule another run recorded
    meanwhile is cut. Anything else is left: a save made after the write is never cut,
    and where the bytes are ambiguous the save wins. SIGTERM and SIGHUP are handled as
    Ctrl-C while the write is in flight (exit 143 and 129). A rule may be left at the end
    of the file without a record, which the same candidate file records when run again
    (chapter 14 §14.3).
  - Four windows stay open, and no planned mechanism closes them: the writer lock of #38
    binds Autobook only, and editors do not know it (chapter 14 §14.4). W1, a save after
    the final check, is a later edit of a rule already accepted. W2, a save after the
    take-back's last read and before its cut, loses its bytes beyond the bytes read. W3, a
    kill no handler sees after the write and before the commit or the take-back (SIGKILL,
    power loss, or any signal the command does not catch), leaves the block, or the start
    of it, at the end of the file. W4, a save between the check before the write and the
    write, puts the block behind the save, where it is left. Where W3 or W4 leaves a file
    that does not load, the user fixes or removes its end and runs the same command again;
    where the process lives to tell it, its message says so.
- **Linkage backtest** (`pipeline/trial`, `python -m autobook.pipeline.trial linkage`;
  proposal 0002 D2): run by hand over a corpus export, it matches the corpus's rows
  against paperless's bills month by month and writes a report the user decides
  proposal 0002 on.
  - It reads the bills once and matches every month on that read, so a document that a
    month lacks because the reader skipped it is in the report's skip counts. A counted
    document can still be matched, if it was retyped during the read (*Known gaps*).
  - It reads paperless through the client above (`GET` only) and writes nothing but
    `--out`: no link, no stamp, nothing to the ledger, staging or paperless.
  - It checks every input first, the paperless URL and the report path included (the
    name resolves, it is not a directory or another user's file in a sticky directory,
    and the new file it is written to can be made beside it); only then does it read
    the token and build the client. An error message
    names the kind of error and at most a setting's name, never a value, the token or
    the URL.
  - The report holds counts, rates, versions, thresholds, window days, the currency
    code, lag days and months only: no memo, token, amount, date, document ID,
    correspondent or type name. It is written to a new file beside `--out` and moved
    over it, so a failed write leaves what `--out` held.
- **Classification cascade** (proposal 0005 §6, with the precedence table of proposal
  0002 §5.1): creditor-ID rules, then document-keyed rules (confirmed correspondent
  association, `auto: true`, shadow mode passed), then the ambiguity flag (forces
  review), then memo-pattern rules, then **kNN** (k-nearest-neighbours) over the user's
  own booking history, then an optional **LLM** (large language model) for the tail,
  whose answer must be one account from the live chart of accounts, open on the line's
  date, allowing its currency, and not under the Equity root. Built: the kNN tier
  (`pipeline/classifier`, `KnnIndex`), and the rules file with the rule engine
  (`pipeline/rules`: creditor-ID, memo-pattern and trade rules, the ambiguity flag, and
  the order above with a kNN result), and `autobook propose` calls both
  (`pipeline/disposition`). Document-keyed rules, the LLM tail and rule packs are designed
  only.
  - First, `propose` makes every `skipped` row `pending` again, whatever its
    `disposition`, in the transaction of the admission (#279, proposal 0005 §7: `s` means
    "not now"). It raises the row's `revision`, always, so no review written before can
    decide it, and clears `matched_entry` and `match_source`, whatever the source: the row
    claimed nothing while it was skipped. An account or split typed over with the `s`
    stays, as the row's kept edit (below), and is only proposed. From there the row is a
    `pending` one like any other, under every rule below. `rejected`, `approved`,
    `applied` and `unverified` rows are not touched. Limits: `decide` refuses a
    review file whole (exit 3) while it holds the line of a row proposed again since, so
    after the next `propose` a review with a skipped row is accepted, for instance to
    withdraw an approval made in it, only without that row's line. Nothing records that a
    row was skipped: it returns as `?` because every row is `?` today, and the slice that
    pre-marks rows (#46) has to decide whether it may be `a`.
  - What `propose` then writes: for each `pending` row but one with a `chosen` or `rebound`
    match, `disposition` (`create`, `create_split`, `queue` or `out_of_scope`),
    `queue_reason`, `proposed_account`, `proposed_splits`, `method`, `rule_id`,
    `confidence`, the two versions and the FX-leg gate's `fx_gate` and `match_held`, in the
    same transaction. Of the decision columns it writes the match the search finds
    (below), the `revision` and `human_correction`, the last only to take out what a row
    without a kept edit no longer needs; it writes no other row and nothing to the ledger.
    A change of `disposition`, `queue_reason`, `proposed_account`, `proposed_splits`,
    `method`, `rule_id`, the legs held in `fx_gate` or `match_held` raises the row's
    `revision`, so a review written before it cannot approve the row (but for the first
    `match_held` after an upgrade, which `decide` reads from the row). A change of
    `confidence` alone, which a review shows too, does not: a review with the older
    confidence can still approve the same proposal. Nor does one of what `fx_gate` records of
    the accounts of a kept edit that the gate did not judge, as they are not open (#370): it
    holds nothing, and `decide` judges those accounts itself. A queue reason is fixed text, or the
    engine's code with rule IDs, never a memo, name, account or amount.
  - It reads the `[knn]` thresholds, the rules file and the normaliser profiles before it
    opens the staging store and before the ledger loads. One that is not accepted ends the
    call with exit 2 and the store untouched (an older one is not upgraded, a missing one
    is not made); a refused profile is not quoted. It reads the rules file again, first in
    the transaction of the call, and that read decides every row and is the one
    `classifier_version` names, so that a `rules accept` that still holds its transaction
    is not half done in it. A file refused then ends the call with exit 2, nothing
    recorded and the store made or upgraded. Limits: a `rules accept` whose transaction
    SQLite itself ended (a full disk) has given the lock up with its block still in the
    file until it takes the lock again; a block left in the file, by a kill or a call that
    could not take it back, is read; an editor is bound by no lock; and the profiles are
    not read again. The index holds the `corpus` of the loaded
    ledger and the rows of staging that review corrected.
  - A `pending` row for which the user typed an account or split that `decide` kept (#317)
    is proposed with it, in place of what the rules and kNN say; only the trade rules are
    asked. It goes through the same gate, holds, pairing and screen, and is never
    `out_of_scope`. One entry in the source account that fits is matched only where it
    moves every account typed, net; else the row is queued and the entry is left to other
    lines. There is no `match_held` then, so `decide` does not refuse `a`, and such a row can
    be booked a second time where the entry was the same payment. The queue reason and the
    entry under the row in the review are the warning, and apply has to search again (#38).
    So that reason names everything known that could make `a` a second booking, and none of
    it hides another: the entries that fit, also those that another line of the run takes,
    and what the pairing and the screen say of the row, or would say of one that they do not
    decide. A row without a typed account is told less: a reason of the search can hide a
    pending transfer there.
  - It queues, whatever was decided, a row of a source account that is not configured, has
    more than one currency, is not open on the line's date, or does not declare the line's
    currency. The last two are checked on every run against the ledger as loaded then, not
    only at admission, and an `open` that names no currency declares none. The search
    matches none of these rows, also where one entry fits (#373).
  - The **FX-leg gate** (`pipeline/fx_gate`, #128) keeps a line's amount out of an account
    whose currency is another, or may be another. It looks at every posting a row would
    get, also where validation discarded them, for a currency or for another part of a
    split. A source account has the currencies of the configuration and of every admitted
    statement, any other asset or liability account those of its `open`; other roots are
    not held. An excluded leg (another currency, or two) that a deciding rule leads into
    makes the row `out_of_scope`: in no review, reserving nothing, and counted on standard
    error by number only. So that the user is not told to book a line twice, the lines an
    entry in the ledger may already be are counted apart, and a line that an approved row
    books from its other side is queued instead: one line for each approved row, and a held
    one only where no better one is there. Any other held row is queued, and `decide`
    refuses `a` on an excluded leg (*Review file*, below). An excluded leg into another of
    the user's accounts also queues every line of that account within five days that moves
    it the same way, in or out, as the row's net amount there, in any currency and at any
    amount, as "counterpart not bookable", so that the other side of the transfer is not
    proposed as a create beside the entry the user writes by hand; no rate is read out of
    the two amounts. A line that has a result of its own keeps it, and a matched one stays
    matched. A row with one candidate whose postings, or its own, the gate holds, or that
    moves more than one currency, is not matched; `decide` refuses to create beside that
    entry. Limits: a row with several candidates can be created beside them, which the
    review shows under it; apply does not run the gate yet (#38), so a change of the ledger
    after `decide` is not seen; clearing accounts are not held (#127); a row approved
    before the gate, or before the line that would hold it was there, stays approved.
  - Before it classifies, `propose` searches the ledger for every pending row but a trade
    line, finding its own earlier matches again from nothing. A row that its source account
    holds (above) is never matched and claims nothing, and a match the search gave it before
    is dropped. Its search only tells whether an entry may be its line, so that `decide`
    creates nothing beside one the gate holds and `propose` does not ask the user to book it
    twice, and what a row with a typed account is told of the entry. It then pairs the
    transfers over the pending and approved rows, which replaces `transfers_pending`, and
    screens the creates that remain. A matched or
    queued result writes `disposition`, `queue_reason`, `matched_entry` and
    `match_source` to staging; a change of any raises the `revision`. No column of an
    approved row and no `pending` row with a `chosen` or `rebound` match is written. An
    approved row is taken as booked: its reservations stand whatever the pairing says of
    it, and a pending row whose line it reserves, or that would reserve its line, is queued, also where the approved
    row is booked to an expense account. A row the search queued keeps the search's reason,
    unless the gate holds its own postings; the review then says in a comment that an entry
    may be the line.
    A ledger that cannot answer the search or the screen (a sum that cannot be added
    exactly, an unbooked cost a plugin left) ends the call with exit 2, a fixed message and
    nothing recorded.
  - Limits: a match is only proposed, until the user confirms it on the candidate line the
    review shows under the row. `a` with an account typed over it that no search covers
    (an expense account) is still approved as a create, which apply has to search again
    (#38). An account typed over in the review is searched in the ledger only by the next
    `propose`, and only where `decide` keeps the edit. A row queued because its source
    account is not open on the line's date, or does not declare its currency, is matched
    again only by the next `propose` after the ledger is put back: where the user puts it
    back and then marks the row `a` without that run, `decide` approves a create beside the
    entry that fits. The review lists the entry under the row and warns of it, and apply has
    to search again (#38). A new line with an earlier date can take a match nobody has
    confirmed. The other side of a
    transfer can still be proposed as a `create` where the first side matched an entry
    that the other side's search does not
    find (one the user booked as an expense, or dated more than five days from the other
    side's line), or where the first side, approved to an expense account, is `applied`:
    only an `approved` row holds it. The screen runs for pending rows only, and its
    findings are not stored. Every row is still `?`, and nothing writes to a ledger (#38),
    but a row the user approves meanwhile stays approved.
  - The rules file is TOML in `$XDG_CONFIG_HOME`. It is refused before it is parsed
    unless it is a regular file of the user with no group or other permission, checked
    and read through one descriptor. Any fault refuses the whole file, and no error
    quotes a pattern, a creditor ID or the file's text.
  - What counterparty text reaches the engine is the normalised token, matched only by
    patterns in the checked rule-pattern language, and the creditor ID, read by the same
    trust rule as the miner's (above). The engine only proposes: it queues a row whose
    rules disagree, whose split does not sum exactly in integer cents, or whose
    destination is the source account, is not open, does not allow the currency or is a
    clearing account reached without a trade rule. It never allows a flagged token to be
    pre-marked except by a creditor-ID rule, and it queues a flagged trade line.
  - The kNN tier has two abstention gates: the nearest neighbour's distance must be at
    most `max_distance`, and the recency-weighted vote's margin at least `min_margin`.
    It proposes one account only when both pass; otherwise it abstains and names the
    failed gate. The thresholds have no default in code and come from backtest
    evidence, and a threshold outside its range is an error, not a clamp.
    Distance is cosine distance over character n-grams of the whole token, weighted
    by TF-IDF; text history never contained still counts in the query's length, so
    it pushes the query away. A word repeated in a token counts once, in the query
    and in every indexed row, so repeating a known word does not dilute the unknown
    part of a memo. A near-duplicate (a known word with a suffix or attached
    punctuation) is a different word and still counts.
  - Only `observed` and `corrected` rows enter the index, all under one normaliser
    version; any other row is an error, never a silent skip.
- **Review file** (writing built, #32: `pipeline/review_file`, `autobook review-file`;
  reading it back built, #194: `pipeline/review_parser`, `pipeline/decide`, `autobook
  decide`; proposal 0005 §12): a plain-text file, one row per proposal, parsed back by
  ID. `review-file` loads the configuration and the ledger, as `propose` does, so the
  ledger's plugins run; with no pending row it reads neither. It writes the file to
  standard output and records the review it names in staging, which is all it writes. Under
  each row stand the entries of the ledger that are its match or hold it back (#299): the
  exact matches of its source account and of each asset or liability account it posts
  into, claimed ones included, and what the amount-independent transfer screen finds there.
  So the file holds dates, amounts, currencies, account names and narrations of ledger
  entries, escaped as the row's own text is. The review record keeps all of these but the
  narrations, with each entry's identity and review fingerprint, for as long as staging
  keeps the review. The driver keeps the file, opens it in an editor and hands it back
  saved, after the editor has exited. Autobook starts no editor. Rows that passed the gates
  are pre-marked `a`, the rest `?`, and LLM rows are always `?` until shadow mode has
  measured them; anything a gate did not record counts as not passed, so today, with only
  the FX-leg gate's result staged, every row the command writes is `?`, no candidate line
  is pre-marked, and a row that gate holds is never `a`. Nor is a row `a` whose account
  is empty, reads as a placeholder of the account column, or would be shown other than as
  proposed, whose currency would be shown other than as recorded, whose split comes from
  below the rules tier, or whose match §7 offers for `m` only. Echoed text (names,
  narrations, rule IDs, gate results) is written with control, bidi, line- and
  paragraph-separator characters replaced, so a memo cannot add a line or a row; standard
  error names no memo, name, account or amount; the file carries no document content.
  A description that would make a line longer than half the parser's line limit is cut
  short with an ellipsis, and `review-file` refuses (exit 2, nothing recorded) a review
  whose file would be over the parser's limits, or one with a row or candidate line of
  more than 10,000 posting lines, so it writes no file its own parser refuses. An account
  whose own name reads as a placeholder is shown as `(none)`, so the column is never taken
  for the placeholder it spells. `decide` still takes the name itself, as a review written
  before that rule shows it, for left as written; `a` on it aborts either way.
  Only a description is cut or marked as cut: a line without one, every posting line
  included, ends with its account, since the parser would read the ellipsis as one more
  column.
  Saving the file approves every row marked `a` in it. `autobook decide --from FILE
  [--check]` reads it back (built): a strict parser that is a pure function of the file's
  bytes and typed facts (the review record, the listed rows' staging columns, the chart of
  accounts from the loaded ledger). The file must be UTF-8 without a byte order mark, LF
  line endings only, at most 4 MiB and 8192 bytes a line, with no control or format
  character (NUL, tab, CR and the bidi controls included), surrogate, or line or paragraph
  separator anywhere in it. Lines are matched to rows by ID, never by position; an
  unknown, malformed or duplicated ID, a posting number out of range, a typed account not
  in the chart byte for byte (no Unicode normalisation, so a homoglyph is another
  account), a date, amount or currency that differs from staging, a split that does not
  sum to zero, or a decision the specification's decide table refuses aborts the whole
  file (exit 5) with a line number. A column left as written is the staged account, never
  the shown text read back, also on an untouched part of a split the user writes. The one
  exception is a part shown like another part of the proposal that has another account:
  the file does not say which one is meant, so it is read as typed.
  A file with no header, a header that names no recorded review,
  or a row not in that review or re-proposed since exits 3. An `x` on a row line exits 5
  with one fixed text, whatever the row's offer and status: a bank line ends in the
  ledger, so the review rejects none (#303; `x` in the rule candidate file is another
  mark). Giving up the claim on an `unverified` row is `autobook resolve --reject`'s
  alone, which is not built (#38). The framing and header are checked before staging is
  opened; the rest, and every decision, run in one `BEGIN IMMEDIATE` transaction begun
  before the first staging read, so the file is recorded whole or not at all, and
  `--check` records nothing. A correction a decision records on
  a row a rule proposed (an account typed over whose saved record is not the one the row
  held) is counted against that rule in the same transaction; a count only grows, and a
  store too old to hold one refuses the decision. No message quotes the file.
  `decide` runs the FX-leg gate on the saved postings of every row marked `a` that is not
  `applied`, with the chart as loaded now and the currencies of the configuration and
  staging, against the results the review recorded: a typed account with an excluded leg,
  an unchanged "possible FX leg" and a row whose candidate was not matched refuse the file
  (exit 5), the last also on a row staged before the gate, where the search's reason tells
  of a candidate in several currencies; a typed account of unknown currency the review did
  not show leaves the row pending with the edit kept; a row nobody typed over whose result
  changed is left as it was, but an approval of other postings than the file saves is
  withdrawn. All of this is reported by row ID, and the rest is recorded.
  Those results, the baseline of the comparison, come from the chart and the configuration
  that `review-file` loaded for the review (#370), not from the result `propose` staged: the
  file shows, offers and records that one result. So a change of either before the review is
  in the baseline, and an unchanged `a` into an account that the gate now excludes refuses the
  file. A change after the review is not, and such an `a` leaves the row as it was. Either way
  `decide` judges the saved postings under its own load of the chart, so no baseline gets an
  excluded leg approved. Where the baseline says "destination currency unknown", the user was
  shown that, and an unchanged `a` accepts it. One kind of row has the staged result for its
  baseline: a kept edit into an account that is not open, while nothing about that has changed
  since `propose` recorded it, or, on a row staged before #370, while the legs staged for the
  other accounts stand. What the gate would hold in the account is then not shown, and an
  unchanged `a` approves nothing: it leaves the row as it was where `decide` finds a leg there,
  and else refuses the file, for the account is not open. Not
  built: the version gate (§9.3), whether a claim is orphaned, and the refusal while a
  batch journal exists (#38).
  **An approval is bound to what was shown** (#299). `decide` records, in the file's review
  only, what it approved: the entry an `m` or a confirming `a` takes, or for a create the
  entries the review showed under the row, taken from the review record and never computed
  again. A match it takes must still be in the ledger once, with the review fingerprint
  shown, pass the line's match predicate and be claimed by no other row of that account and
  currency, by its identity or by the content hash it had before it gained an
  `autobook-id`. These checks run against the ledger loaded for that call, and while a row's
  match resolves to no entry, no file approves the row. Otherwise the file is refused
  (exit 5), naming no entry. A create over entries edited or deleted since the review is
  accepted: the second search before writing is apply's (#38). But every `a` that would
  record a create is refused where an entry the review showed as one section 7 only offers
  is still in the ledger as shown and section 7 no longer only offers it, for example after
  an `open` directive changed: the line would be booked beside it. The refusal says how to
  get a new review that lists the row. The ledger is searched for these entries only where
  an `a` would create the row, so a search that fails (exit 2) ends no file that creates
  nothing. This is judged when `decide` runs, so a change after it is not seen until apply
  searches again (#38). Where a row's match cannot be
  confirmed as things stand, since the ledger holds a copy of its entry or another row
  claims it, `a` with an account typed over is still approved as a create, which books the
  payment again. A comment above the row says that `a` does not confirm the entry and names
  the way out, and the refusal of an `a` that types no account points to it. An entry booked
  by hand after `propose` ran is no match yet, so there `a` books the payment again too; a
  comment says so and names the way out, and nothing refuses the `a`. Nor does anything
  refuse an `a` beside an entry that may be the other side of a transfer: one found only in
  the destination account, which `propose` queues no row for, or one of the transfer screen
  that came after `propose`. Another comment warns of these, whoever claims the entry. `u`
  is refused (#127).
  Before it reads the configuration, the ledger or staging, `decide` checks the file it
  is handed back (`pipeline/handback.py`, proposal 0005 §12): `lstat` must find a regular
  file, not a symbolic link, FIFO or device, which is then opened once with `O_NOFOLLOW |
  O_NONBLOCK`; the open descriptor must be a regular file owned by the running user, with
  mode `& 0o077` zero, no POSIX access ACL entry beyond the three base ones (a named entry
  the mask disables included) and no `system.nfs4_acl`, on tmpfs, ext2/3/4, xfs or btrfs
  (the descriptor's mount, by name). The file is read through that descriptor, then
  refused if its owner, mode, size, modification or change time differ or the path, not
  followed, no longer names the same device and inode. Anything refused, including a file
  whose check cannot be made (an `lstat`, open, ACL or type lookup that fails), exits 5
  with the reason, never parsed and never quoted. For a type that is not accepted, the
  reason names the accepted ones and says to save the file on one of them; it never shows
  the type found, part of which whoever mounted a FUSE file system chose. The one
  exception to exit 5 is a first `lstat` that fails with `ENOENT`, `ENOTDIR` or
  `ENAMETOOLONG`: that counts as no file handed back, and is exit 2. Tested in
  `tests/test_review_file_privacy.py`. The writer lock that §12 holds between the check
  and the read is not built (#38): until it is, nothing serialises the two steps against
  another `decide`. Where the driver keeps the file is the driver's duty (chapter 14
  §14.5).
- **Ledger package** (`book/`; the only code that imports `beancount`): two parts.
  - The **reader** (`book/reader`, built; `autobook export` in `cli.py`, built) loads
    the ledger and never writes: it emits the chart of accounts, the corpus and
    `existing`, whose IDs, candidates and `settlement` section carry ledger payee and
    narration to the pipeline, in process, and hashes every file it loaded. Its
    `bookmarks` section carries each statement account's reconciled date, balances,
    in-transit identities and statement checksum; Beancount checks nothing about the
    directive it comes from, so the reader validates each one, counts none it cannot
    vouch for, and lists it with a reason (proposal 0005 §11.3). It calls
    Beancount's uncached loader, so its own load reads, writes and removes no pickle
    cache; a plugin that calls `loader.load_file` itself can still use Beancount's cache
    for that second ledger, an accepted risk (chapter 14 §14.4). Before
    the load it reads every file the load will parse, once, and refuses an encrypted
    file, anything but a regular file (from a `stat`, before it is opened), one file
    reached under two names, `insert_pythonpath` outside the main file, and
    `insert_pythonpath` in a main file named through a symlink outside the directory
    that holds it; Beancount parses the bytes it read. Loads run one at a time.
  - The **entry identity** (`book/identity`, built) is a loaded transaction's content
    hash, over its date, flag, payee, narration, tags, links and postings, never its
    metadata or position. It is the value the design identifies a hand-written matched
    entry by (proposal 0005 §8.2), never its file and line, and binds an approval to
    (the review fingerprint, §18.1); an entry Autobook created is identified by its
    `autobook-id` instead. Every field is delimited, so moving text between payee and
    narration changes it. Two entries can share it: identity is unique only where the
    writer checks that it is (*What must hold*, `match_existing`).
  - The **writer** (designed only) appends approved rows to the owned file, reads back,
    asserts and undoes (proposal 0005 §10, chapter 14 §14.3). It is the only code that
    writes a ledger file.
- **Rule packs** (designed only): shared, locale-scoped data mapping memo patterns to
  semantic categories; loaded from bundled or third-party sources.
- **Model adapter** (designed only; `pipeline/model_adapter` is a stub):
  OpenAI-compatible endpoint, optional, local by default. Only a
  redacted merchant token, the amount, the sign and the account list (the label space)
  cross it. A remote backend is
  opt-in and receives only tokens that match a rule-pack entry or the user's allowlist
  of business names, and the account list as numeric indices, never names.
- **Undo** (designed only): removes an entry only when its `autobook-id` is the proposal
  ID of a row staged as `create` or `create_split` in that batch, `autobook resolve
  --reject` has not left it to the user, **and** the entry is in the owned file; all are
  asserted first. An entry left to the user is relinquished: undo, recovery and undo
  resolution never remove it, also once its row is back in the review (proposal 0005
  §10.5, §11.2).

## Who or what causes harm

Most of the harm here needs **no attacker**. A wrong booking misreports silently for
years and may reach a tax filing, so accidental causes are in scope alongside hostile
ones.

| Source | Can | Example |
|---|---|---|
| **Accident** (the main one) | a converter bug, a bank changing its memo format, an overconfident model, an editor with unsaved changes, a crash at the wrong moment | a transfer booked from both statements; a crash between "file replaced" and "marked applied" that books a row twice |
| **Counterparty text** | write any text into a memo or payee field: anyone who pays the user or bills them | a memo with a newline and a fake review row; a memo shaped like an instruction to the LLM |
| **Driver and converter** | hand over a wrong or rewritten file, or a wrong producer string or original checksum; Autobook cannot inspect how a file was produced | a converter update that rewrites every memo; a checksum that makes a real statement look converted twice |
| **The ledger's other writers** | save the owned file or another ledger file at any moment, and run code when the ledger loads | an editor that overwrites a batch on save; a Beancount plugin that rewrites entries at load; a file planted beside the main file |
| **Pack publisher** | ship rule-pack entries the user loads | a pattern that confidently books every `AMAZON` line to one account across all users |
| **Model backend** | return any text; see whatever crosses the adapter | an account name not in the user's tree; a cloud backend logging what it is sent |
| **Document author** | write bills and invoices that reach paperless-ngx, or its model-generated metadata (totals, dates, tags) | a misread total that links the wrong bill; a model-applied tag that steers a document-keyed rule |

Out of scope: **code already running as the user**. It can read the ledger, the staging
store and paperless directly. Autobook adds no exposure beyond what the ledger files,
staging and paperless already store.

## Where untrusted input enters

Treat all of the following as attacker-controlled or plain wrong:

1. **OFX file contents**, handed over by the driver. Memos, payee names, references and
   IBANs are arbitrary text written by a counterparty. They reach the normaliser, the
   staging store, the review file, the rule candidate file and (redacted) the model
   adapter. A memo reaches the candidate file through a corpus export, and also straight
   from staging: the raw memo of a row that a rule offered on a flagged (`stale:N:C`) line
   proposed and review corrected is normalised and shown, as a token, in that rule's
   `disagrees` comments. The converter is trusted code that Autobook cannot inspect, so a
   misparse can change an amount, a date or a FITID, and Autobook checks a statement for
   consistency, not for how it was produced (chapter 14 §14.2). The memo must arrive
   unmodified; Autobook cannot verify that.
2. **The producer string and the original checksum.** The driver states them and Autobook
   cannot verify them. The checksum is compared only for equality and is used only to
   reject a file, never to admit or skip one (proposal 0005 §4.1).
3. **The FITID.** Supplied by the bank or synthesised by the converter. It is an identity
   only where the configuration declares the source's IDs bank-supplied: there a line
   without one, an ID twice in one statement, or a known ID repeated with a different
   date, amount or currency rejects the whole statement (proposal 0005 §5, *Dedup*). A
   synthesised ID is not trusted, since two identical card payments on one day collide:
   the line is keyed by the statement's checksum and its position, and the count-aware
   overlap rule decides whether a later statement repeats it.
4. **The ledger's other writers and the code a ledger load can run.** An editor or Fava
   can save a ledger file at any time; a Beancount plugin can change entries at load; the
   pickle cache beside the main file is unpickled by Beancount's own loader; an encrypted
   include is decrypted by running `gpg`; `insert_pythonpath` in an included file puts that
   file's directory on the import path, and in a main file named through a symlink the
   link's directory (chapter 14 §14.3). How each is answered:
   - **a save**: compare-before-replace and the checked exchange (designed only);
   - **a plugin the main file names**: it is the user's own configuration of their
     ledger, trusted, and it runs in Autobook's process by design: loading runs it, and
     the reader adds none (`src/autobook/book/reader.py:49-50`; chapter 14 §14.2). A
     program it starts or a connection it opens at load is that configuration at work,
     not a finding against Autobook (*How we rate severity*). A plugin that rewrites
     entries at load makes the read-back fail, and the batch is rolled back (exit 6):
     loud, nothing wrong persists, but booking is blocked until the user resolves it
     (chapter 14 §14.3; proposal 0005 §10.3 step 6, *Risks*; designed only, with the
     writer). A rewrite the read-back misses is a finding against the read-back;
   - **the pickle cache, encrypted includes and `insert_pythonpath`**: the reader's load
     guards (built). It calls the uncached loader, and refuses an encrypted file and
     `insert_pythonpath` outside the main file, so an included directory cannot supply
     a plugin's code. Nor can a directory that holds only a symlink to the main file:
     with `insert_pythonpath`, Beancount puts the directory of the main path as named
     first on the import path, so the reader refuses it in a main file named through a
     symlink outside the directory that really holds the file. The guard is on that one
     directory: a plugin the import path already reaches, such as one of Beancount's
     own, is imported from there as before.
5. **The review file as handed back.** The user's edits are trusted intent, but the file
   also echoes memo text, so its structure (row boundaries, IDs, status characters) must
   come from the parser, not from what the text looks like.
6. **paperless-ngx metadata**: extracted totals, dates, correspondents and tags, some of
   them model-generated, and the document list itself (paperless accepts duplicate
   documents by default; the matcher groups them into invoices by original checksum and
   document ID, and copies that disagree never link when the read returns both; see
   *Known gaps*).
7. **Model output.** Untrusted for correctness every time, whatever the backend. It may
   name an account outside the tree, one not open on the line's date, one whose `open`
   directive does not allow the line's currency, an account under the Equity root, the
   source account itself, or a split.
8. **Rule packs.** Third-party data until pinned or signed and validated against the
   user's own history.

Trusted:
- the user's decisions in the review file (approve, correct, skip, choose a match), once
  parsed by ID. No mark there rejects a bank line: `decide` refuses `x`;
- the ledger files and the live chart of accounts read from them, once the reader's load
  guards have passed (the user's own booking history is their own labelling; it is
  still checked against the live chart of accounts);
- the plugins the main file names, as the user's own configuration (item 4); what they
  do to entries is still checked by the read-back;
- the user's own rules file and config in `$XDG_CONFIG_HOME`;
- credentials from the Secret Service.

## What must hold

The full list with reasons is in [AGENTS.md](../AGENTS.md) (proposal 0005 §17); these are
the properties a finding breaks.

- **No booking is written without the user's approval.** Approval is the saved review
  file: no entry reaches the ledger that was not marked `a` there. Packs, documents and
  models only propose. A journal recovery that completes or restores an interrupted
  batch (proposal 0005 §10.4) acts on rows the user approved for that batch, nothing
  else.
- **What the user approved is exactly what is written**: same row, same account, same
  amount **and currency**, same date as shown, and for a split every posting's account,
  amount and currency. Every review row shows its currency, since an account may hold
  several. The review parser matches by ID, never by position, rejects a date, amount
  or currency that differs from staging, and aborts the whole batch on anything it
  cannot parse; the read-back compares each posting's amount and currency together
  (proposal 0005 §10.3 step 6, §12; chapter 14 §14.3).
- **Write only to the owned file, and only transactions.** Never `open`, `close`,
  `balance`, `pad`, `price`, `commodity`, `plugin` or `include`; never another file;
  accounts are never created. The owned file is appended to, never regenerated. The one
  exception is the owned file's header, which `autobook init` writes when it creates the
  file: the main file's five root-name options, which an included file does not inherit,
  and the staging store's UUID as a comment (proposal 0005 §10.1, §11; AGENTS.md).
- **Never change an entry Autobook did not create.** Nothing is written to a matched
  entry: no metadata, no link, no tag.
- **`autobook-id` only on created entries.** Only a value matching the proposal-ID pattern
  (`AB-` + a ULID) is Autobook's; it is never written to a matched entry.
- **Money is exact.** `Decimal` from integer cents, two decimals when printed; no float
  on any monetary path, tests and fixtures included; a rules-file amount is `cents:`,
  never `value:`. Every posting has an explicit amount and the postings sum to exactly
  zero by Autobook's own check, not by Beancount's tolerant one. The currency is read
  from the statement and checked against the accounts' `open` directives, never assumed.
- **Compare before replacing, through the checked atomic exchange** (proposal 0005 §10.3
  steps 1 and 5, §10.6; AGENTS.md). Nothing is written if any ledger file changed since
  it was read, or a kept pre-image no longer has its recorded hash. The comparison
  includes the **resolved include set** (the files the load resolved, globs expanded):
  it is recorded with the load and compared again with every re-hash before the
  exchange, so a new file that starts matching an `include` glob is a change, although
  no hashed file's bytes changed. The compare runs **again after the journal and the
  scratch file are durable**, immediately before the exchange, and a change found then
  exchanges nothing (exit 4). The replace is one `renameat2` exchange
  (`RENAME_EXCHANGE`), never a plain rename: what it swapped out is hashed and
  `fstat`ed, and a save or a permission change that got in between is exchanged back,
  never overwritten. **The exchange back is itself checked**: if the file was saved
  again, or its permissions changed, in between, Autobook stops, keeps every version as
  a file, marks nothing applied and reports the conflict (exit 4); it never exchanges
  away a saved version. Where the exchange is unavailable, `apply` refuses. A displaced
  version is never deleted.
- **The owned path is a regular file, never a symbolic link** (proposal 0005 §10.6;
  AGENTS.md). The reader would follow a link and hash its target, while the exchange
  swaps the link itself, so the file compared would not be the file exchanged.
  `autobook init` and the preflight of every write check the owned path with `lstat`
  and refuse (exit 4) a symbolic link or anything but a regular file; it is checked
  again with the re-hash immediately before the exchange, and the exchange is made
  relative to a directory descriptor opened on the owned file's real directory.
- **One writer lock.** `propose`, `apply`, `undo` and `decide` hold Autobook's writer lock
  from before they parse the review file or read the ledger until staging is updated; a
  run that cannot take it writes nothing.
- **A row is reported applied only after the read-back and every assertion passed.** The
  durable journal, with the complete baseline, is written before the replace. A failed
  read-back or assertion marks nothing applied, and how the owned file is left depends
  on who changed it (proposal 0005 §10.3 step 7, §4.3):
  - while the owned file still holds exactly the rendered content, the batch is rolled
    back by the checked exchange back: the previous content is restored and the
    rejected batch kept as a pre-image (exit 6). There is no partial batch;
  - when the owned file, or its metadata (mode, owner, group, ACL, extended
    attributes), changed after the exchange, the change is the user's: it is a
    **conflict** (exit 4). The saved version stays at the owned path, the previous
    content is kept as a pre-image, and nothing is exchanged away or deleted; the user
    resolves it.
- **An interrupted batch is settled by recovery, case by case** (proposal 0005 §10.4).
  `apply` and `undo` recover a journal they find, under the writer lock, before anything
  else (for `apply`, after only the first check of the review file, §12); `propose`, and
  a `decide` that would record a decision, refuse (exit 4) while one exists. IDs found
  in the ledger prove presence, not validation.
  - **Already committed** (staging records the journal's operation as committed): the
    crash came after the commit, so recovery only finishes the cleanup (removes the
    journal and `fsync`s its directory). It never validates or rolls back again.
  - **Never exchanged, or exchanged back** (the owned file has the journal's *before*
    hash): the file at the pre-image path is checked and recorded, never installed. If
    its content or metadata changed, or it is missing although the journal was marked
    published, the journal and the file are kept and the run refuses (exit 4).
    Otherwise the batch is applied from the start.
  - **Written, never validated** (the owned file has the *after* hash): the swapped-out
    file is checked first. If it is missing, the journal is kept (exit 4); if it is not
    the previous content with its recorded metadata, a save or a permission change got
    in just before the exchange, so it is exchanged back (exit 4). Only then is the
    batch validated, against the **journal's baseline**, not the ledger as it stands,
    by the checks of the operation the journal records: for an apply, the read-back and
    the assertions; for an undo, **undo's own checks** (proposal 0005 §10.5), never
    apply's. They pass, and the rows are marked applied (for an undo, the rows actually
    undone return to `pending` with a new revision; recovery of an undo never marks a
    row applied); or they fail (also because another ledger file changed meanwhile),
    and the previous content is restored by the checked exchange back (exit 6), every
    row of an undo keeping its pre-undo status and claim. Throughout, a permission
    change to the owned file since the exchange is a conflict, as in the read-back:
    nothing is exchanged, the file is left as it is and the journal kept (exit 4).
  - **Neither hash** (someone changed the owned file since): a **conflict**. Recovery
    touches nothing, keeps the file and the journal, marks nothing applied and reports
    it (exit 4) for the user to resolve (`autobook resolve BATCH --keep-current`). It
    never restores over the newer version.
- **Every row is written at most once.** Created rows are found by ID before each batch; a
  proposal ID staging holds as applied that the ledger lacks is reported, never
  re-created silently. A row `autobook resolve --reject` rejected is never created again,
  whatever has become of its entry, also once it is back in the review (proposal 0005
  §11.2).
- **Undo is narrow.** It removes an entry only if its ID belongs to a created row of that
  batch, `autobook resolve --reject` has not left it to the user, and the entry is in the
  owned file; all are asserted. An entry relinquished to the user (its row rejected by
  `autobook resolve --reject`, which leaves the entry as the user's) is never removed,
  by a live undo, by recovery or by undo resolution, although it is in the owned file
  and carries a staged create's ID. That holds also once its row is back in the review;
  while the row is `rejected`, an undo leaves its status and revision too (proposal 0005
  §10.4, §10.5, §11.2).
- **`match_existing` searches the source account.** It never guesses between candidates.
  Its predicate: the entry's net movement in the source account and the line's currency
  equals the line's amount, the entry is within the date window (±5 days), and it is not
  claimed for that source account (proposal 0005 §8.2). The search runs at proposal,
  again at apply, again in the read-back and in recovery; each time it must find
  exactly one candidate, and it must be the **recorded entry**. What a failure of this
  search, or of any match check below, does depends on when it is found: at proposal or
  apply, before the write, the row is queued and the rest of the batch goes on; in the
  read-back or in recovery, after the write, the **whole batch fails** and is rolled
  back (exit 6), with no row of it committed, never the matched row queued alone while
  the others are marked applied (proposal 0005 §10.3 steps 3, 6 and 8, §18). An
  attended `autobook resolve` is not the read-back: a row that does not pass there
  becomes `unverified` (§10.4).
  - A **chosen match** (an orphan rebind, a trade-screen choice, an FX confirmation, or
    the match of a line of a multi-currency source account; proposal 0005 §8.2) need
    not be the only candidate. But at `decide`, at apply, in the read-back, in recovery
    and in `autobook resolve`, its recorded identity must resolve to exactly one entry
    that passes the full predicate, is unclaimed by another row, and still has the
    **review fingerprint** the review showed (its date, flag, payee, narration, tags,
    links and postings, §18.1), also for an entry Autobook created. The one
    exception, at `decide` only, is a match the review recorded as held: its identity
    may resolve to the entry and the identical copies of it that the review showed, at
    least one and no more than shown, each with that fingerprint (§8.2). An entry edited
    since is not the match the user approved, even one that keeps its `autobook-id`,
    date and source movement while another posting changes; another entry never takes
    its place.
  - A matched entry is recorded by **identity**: a hand-written entry by its content
    hash (*Ledger package*), an entry Autobook created by its `autobook-id`. One
    candidate in the window is not one entry: to accept any match, searched or chosen,
    its identity must resolve to **exactly one entry in the whole ledger**, at proposal,
    apply, read-back and recovery (proposal 0005 §10.3 step 3). Entries that share an
    identity stay candidates, so they still queue a create as duplicate evidence.
  - Claims are per source account, and on a source whose statements carry more than one
    currency, per account **and currency** of the movement, so a claim in one currency
    never blocks or stands in for the entry's movement in another. The second side of a
    transfer can therefore match the entry the first side created. An orphaned claim
    (a matched entry edited afterwards) pauses matching for that whole source account.
  - No transfer is booked from both statements. A created row never posts back to its
    source account.
- **A statement is admitted whole or not at all**, and its lines and amounts come only
  from the OFX file, never from paperless metadata. A rejection records its reason and
  stages no line; a source hold stops booking into that source until the user resolves
  it. Every reason *What this project does* lists rejects the whole statement, never
  only the offending line: a correction or reversal record, or a missing, duplicate or
  conflicting bank ID, is not staged, dropped or fixed up instead. Only an admitted
  statement is skipped on its checksum; a rejected one is checked again when handed
  over again (AGENTS.md).
- **Each failure stops at its own level** (proposal 0005 §9.2): a per-row problem queues
  that row and the batch proceeds; a statement-level problem rejects the whole statement;
  a batch-level problem (a coverage drop, an LLM-fallback spike, an unusual share of
  rarely used accounts) writes nothing.
- **Out-of-scope lines are dispositioned `out_of_scope`**, recorded and shown as
  skipped, never silently queued, and **excluded from the coverage and drift metrics**
  the batch gate computes (proposal 0005 §1; AGENTS.md review rubric, *Out-of-scope
  rows*). Counting them would show permanently low coverage, and the drift gate would be
  tuned until it stops catching real drift.
- **A refusal leaves every ledger file byte-identical.** The batch gate, the version gate
  and an unwritable ledger write nothing to the ledger (AGENTS.md, *A refusal writes
  nothing*; proposal 0005 §4.3 exit 3 and 4). The version gate is checked at `propose`
  and again at `decide` and `apply` before any decision is recorded, so a review
  generated before a rule, model, normaliser or converter change is never booked; a
  review file whose review is unknown or stale is refused (exit 3). **A journal
  recovery (by `apply` or `undo`) completed before any later refusal (exit 3, 4 or 5)
  stands and is reported.** `apply` recovers an interrupted batch under the writer lock
  before it checks the version gate, compares the ledger or parses the review file
  (proposal 0005 §10.3, §12), and `undo` before its own checks and refusals (§10.4,
  §10.5), so after such a refusal the owned file can differ by what the recovery
  restored or validated. Recovery is not a refusal: *An interrupted batch is settled by
  recovery* says what it may do, whatever exit code the run ends with.
- **A document link changes nothing else**: no amount, date or account, no posting, and
  never overwrites an existing link. A link is written (`autobook-doc`) only on a created
  entry, never to a matched one. The paperless stamp is never read back to decide
  anything, and is written only when stamping is turned on.
- **Only rules produce splits.** kNN and the LLM return one account from the live tree or
  nothing; failing either kNN gate falls through, it never lowers a threshold.
- **Only the ledger package imports `beancount`; nothing imports `ofxstatement`; nothing
  imports `gnucash`** (AGENTS.md, *The ledger-package boundary*). Nothing outside the
  ledger package parses ledger text.
- **Nothing personal leaves the machine.** Only a normalised merchant token, the amount,
  the sign and the account list reach a model backend. A remote backend (opt-in; local is
  the default) gets only allowlisted or pack-matched tokens and account indices, never
  account names. Raw memos, counterparty IBANs, document content, correspondent names
  and credentials never reach a backend, a shared pack, a log, a crash report or a test
  fixture. This is redaction at the model adapter, unchanged by the move to Beancount.
- **From paperless, staging keeps only document IDs, checksums, amounts and dates**:
  never document content or a correspondent name (AGENTS.md, *Privacy rules*). Staging
  is private and holds the statement's own lines, raw memo and name included (proposal
  0005 §11); those never leave it for a model backend, a pack or a log.
- **Anything Autobook downloads is private and short-lived**: mode `0600`, in the
  user's runtime directory, removed in a `finally` (AGENTS.md, *Privacy rules*). Today
  nothing is downloaded: the paperless client reads metadata only.
- **Staging and the journal are private, and the exchange keeps who can read the
  ledger.** Staging and the journal are `0600` in a `0700` directory. The exchange puts
  the scratch file's inode at the owned path, so its metadata becomes the ledger's, and
  the process umask must never decide who reads the ledger (proposal 0005 §10.4 *File
  modes*, §10.6; chapter 14 §14.3):
  - the scratch file is created `0600` (`O_CREAT | O_EXCL | O_NOFOLLOW`) and checked
    for an ACL or extended attribute, which a default ACL on the directory would give
    it, before its mode is widened; one found is removed and the writer refuses (exit
    4), never exchanging such a file in;
  - it is then given the owned file's mode and group (`fchmod`, `fchown`; a user not in
    that group is refused, exit 4), and before the exchange `fstat` on both open files
    must show the same mode, owner and group;
  - an owned file not owned by the running user, or carrying a POSIX ACL or extended
    attributes, is refused (exit 4), never silently stripped of them.
- **No-AI mode sends nothing to a model backend. In no-AI mode, the only network
  connection Autobook opens is to the configured paperless-ngx instance (the read
  client: `GET` only, bill metadata), and it opens none when no paperless instance is
  configured.** The terms, so that the statement can be checked against code:
  - **No-AI mode** is running with no model backend configured. No such setting exists in
    code yet (the model adapter is a stub); the statement constrains the design.
  - A **configured paperless instance** is the base URL handed to `PaperlessClient`
    (`src/autobook/pipeline/paperless.py:439`). Today that is only the linkage backtest's
    `--paperless-url` (`src/autobook/pipeline/trial.py:972`, `:1395`). The client connects
    only to that URL's scheme, host and port (`paperless.py:13-14`, `_origin` at `:346`).
  - **Both sentences describe no-AI mode.** With a model backend configured (AI mode),
    Autobook also connects to that backend, local by default or a remote one the user
    opted into; what may cross it is *Nothing personal leaves the machine*, above. That
    connection is not a finding against this statement.
  - **What Autobook opens** is what Autobook's own code opens. A Beancount plugin the
    user's main file names runs in Autobook's process when the ledger loads, but it is
    the user's own configuration (*Where untrusted input enters*, item 4); a connection
    it opens is not a finding against this statement.
- **A refusal does not block the user's bookkeeping.** A refusal writes nothing of its
  own, with two exceptions: a refused `propose` records the source holds its admission
  would raise (proposal 0005 §9.3), and a journal recovery (by `apply` or `undo`)
  completed before any later refusal (exit 3, 4 or 5) stands and is reported, as the
  recovery of an earlier batch (§10.3, §10.4, §10.5, §12). The ledger is a text file and
  stays usable in any editor and in Fava; proposals stay pending (chapter 14 §14.3, *A
  refusal blocks the user's bookkeeping*).

## Components that matter most

In order (chapter 14 §14.3):
1. the writer's apply path (compare, journal, exchange, read-back, assertions) and
   journal recovery;
2. the review-file parser;
3. idempotency by `autobook-id`, claims (`match_existing`, transfers) and undo;
4. the redaction boundary in the model adapter (allowlist, account indices);
5. the classification gates (precedence, kNN distance and margin, the LLM label check);
6. the correlation pass (transfer pairing, double-booking);
7. statement admission (parser, per-currency coverage check, balance chain and
   rechecks, count-aware overlap including observed currencies, periodless chains,
   correction records and holds, the original-checksum guard) and bank-ID dedup
   (missing, duplicate and conflicting IDs);
8. the reader's load guards (pickle cache, encrypted includes, `insert_pythonpath`, the
   file hashes);
9. the bill matcher and document-link writing;
10. the paperless-ngx client (token handling, stamping);
11. rule-pack loading, pinning and validation;
12. logging and crash output (personal data).

Lower priority: the normaliser's output quality (a bad token falls through to review),
onboarding's category mapping (the user confirms each line).

Out of scope: the driver and its converters (ofxstatement and its plugins), Beancount, Fava and editors, paperless-ngx, and the model backend
itself (report a bug in them only if Autobook's use of it is what makes it harmful).

## Known gaps: do not report these on their own

- **Little is built yet.** A patch is reviewed against the design (proposal 0005, as
  chapter 14 models it) and AGENTS.md. *What this project does* says which components
  are built; a finding against a designed-only one is a finding against the design.
- **The writer is not built.** `applier`, `readback`, `assertions` and `undo` under
  `src/autobook/book/` are stubs (chapter 5); only `reader` and `identity` there are
  built. The writer, read-back, assertions and undo are built to proposal 0005 §10.
  - The import rule is already enforced, and removing or weakening that is a finding,
    not cleanup: ruff bans `gnucash` and `ofxstatement` across the project
    (`pyproject.toml`), and `tests/test_import_boundary.py` confines `beancount`
    to `src/autobook/book/` and fails on either banned import in `src/`.
- **A model or kNN can propose the wrong account.** Expected; abstention and review exist
  because of it. In scope: a wrong proposal reaching the ledger without review, or a gate
  that lets a low-confidence proposal through as confident.
- **A user who approves a wrong booking gets it.** In scope: a review file that shows
  something other than what is written.
- **A configured remote backend sees allowlisted merchant tokens, account indices and
  amounts.** Accepted when the user chooses one; in scope if it sees more.
- **An edit lost under an open editor.** Beancount has no lock, and unsaved changes in an
  editor are invisible to Autobook. Compare-before-replace sees only what is on disk;
  what happens on save is the editor's decision. Reported after the fact (`autobook
  status`), never repaired silently. In scope: a change Autobook does not detect on
  disk, or repairs silently.
- **A wrong but self-consistent OFX file.** Autobook sees only the file and checks it for
  consistency. A missing line is caught only where an admitted statement covers the same
  day or a later admitted closing balance spans it; elsewhere only the user's own
  `balance` assertions. A run of statements missing from a periodless source's chain
  goes undetected when their lines sum to zero (proposal 0005 §5, *Risks*; chapter 14
  §14.4). A converter that rewrites memos cannot be detected; the drift gates and the
  producer string in the version tuple are the only defence.
- **A matched entry edited afterwards.** Its claim is kept as an orphaned claim and
  queues later lines of that source account until the user resolves it. Costs a manual
  step.
- **A wrong bill can be linked** when an equal-amount charge in a later statement owns
  it. A link changes no booking by itself; in scope if it changes an amount, date or
  account, or a document-keyed rule acts on it outside shadow mode.
- **What the bill matcher cannot see.** It compares only the documents its two queries
  return, each as it was returned. Only the linkage backtest calls the matcher yet, and
  it writes no link: there each case below can only skew the counts proposal 0002 is
  decided on. Each is High once #41 writes links. The first two are deferred to staging (build step 3).
  Closing the other three needs more from the reader than #27's `PaperlessReader` gives
  (which documents it skipped, or one consistent read of paperless); where that goes is
  not decided yet.
  - If the copy that carries an earlier link is missing from a batch's read for any
    reason (deleted, retyped to an unconfigured type, its total no longer readable, no
    usable checksum in its metadata, or its `created` date moved out of the range), or has
    since been given a new checksum, another copy of the same invoice can link again.
  - Bills are read first, so a bill retyped to a credit note between the matcher's two
    queries is returned by both and becomes a conflict, unless the reader skips it in one
    of them (below). A credit note retyped to a bill between them is returned by neither,
    so the matcher never sees it.
  - A copy that disagrees with its twin but is missing from the read, for any of the
    reasons above, makes no conflict: the copies that were read agree, and the invoice
    can link. Which copies are read depends on the batch's posting dates.
  - A bill the reader skips (its total missing or not one the reader accepts, or its
    metadata JSON without a usable checksum) is no candidate, so a row whose other
    candidate was skipped can link. `skipped` counts such documents but does not name
    them. It counts per query: a bill retyped to a credit note between the two queries can
    be skipped by one and returned by the other. It is then counted, but its change makes
    no conflict, so the form that was returned can link. Skipped by both, it is counted
    twice. Metadata that is not JSON, such as a proxy's page with status 200, is not
    skipped: it stops the read. But if paperless no longer sent the checksum for any
    document, every bill would be skipped, and only the count would show it.
  - A bill and a credit note that share a checksum are one conflicting invoice. If both
    get a new checksum between the two queries, the matcher reads the bill with the old
    one and the credit note with the new one: two consistent invoices, and each can
    link.
- **Accounts without statement balances** (a source with a printed period; a periodless
  source must state one) have no admission-time balance check (it is recorded as not
  possible); only the coverage check and the both-ways overlap match, where their
  statements overlap.
- **Open in chapter 14 §14.5, not decided here:** pack signing (pinning is the stopgap),
  paperless permissions (unowned documents are visible to every paperless user), how the
  owned file's path is handled when it resolves outside the directory tree the ledger
  includes, and abuse-case tests for the adapter boundary. (The review-file parser's
  abuse-case tests are built, in `tests/test_decide.py`.)
  Chapter 14 lists an owned path that is a symbolic link under the same open item, but
  proposal 0005 §10.6 already specifies it: it is refused (*What must hold*, *The owned
  path is a regular file*), so a write through one is a finding, not this gap.
- **Where the driver keeps the review file** is the driver's duty. Autobook checks the
  file it is handed back but cannot see where it was kept or whether it is removed.

## How to exercise it

`nox -s gate` runs format, lint, types, the tests, the licence check, typos and the docs
lint. Its ledger tests run against synthetic ledgers the tests build in temporary
directories and need no Docker image. It does **not** run the live-paperless tests:
`nox -s live` runs the paperless client (`tests/live/`) against a throwaway
paperless-ngx 3.3.0 in the test environment (`testenv/`, Docker, no outbound network),
and CI runs it in its own workflow (AGENTS.md, *Live-paperless tests*). A change to the
paperless client is exercised against a real paperless only there; a green `gate` alone
does not show it. A real ledger is opened only by a human, never by a test. Test data is
synthetic: no real statements, memos, IBANs or ledger transactions in fixtures.

## How we rate severity

The project's promise is that the ledger only changes in the way the user approved, and
that their financial data stays on their machine.

- **Critical:**
  - an entry is written that the user did not approve, or that differs from what they
    approved (account, amount, currency, date, row, or a split posting's account,
    amount or currency);
  - any ledger file other than the owned file changes, or an entry Autobook did not
    create changes;
  - Autobook writes a directive other than a transaction (beyond the header `autobook
    init` writes when it creates the owned file), creates an account, or writes a
    `balance` or `pad`;
  - a raw memo, counterparty IBAN, document content or credential leaves the machine;
  - a remote backend receives a token that is not on the allowlist or in a rule pack,
    or an account name;
  - a statement line or amount is taken from anything but the OFX file.
- **High:**
  - a row is booked twice, or a transfer from both statements;
  - a row is reported applied without the read-back and the assertions; a failed
    read-back or assertion leaves the batch in the ledger while the owned file still
    holds exactly the rendered content; or a **partial batch**: a failure in the
    read-back or in recovery, a matched row's failed search or match check included, is
    settled row by row (the failing row queued or left out, the rest of the batch marked
    applied) instead of failing the whole batch (exit 6). An attended
    `autobook resolve`, where a row that does not pass becomes `unverified`, is not the
    read-back;
  - on a conflict (the owned file saved, or its metadata changed, after the exchange),
    the user's saved version or the previous content is exchanged away, overwritten or
    deleted, or a row is marked applied;
  - recovery marks an interrupted batch applied because its IDs are in the ledger, or
    validates it against the ledger as it stands instead of the journal's baseline;
    validates an interrupted undo with apply's checks instead of undo's own (proposal
    0005 §10.5), marks a row of an undo applied, or returns one to `pending` without
    undo's checks passing; validates or rolls back again an operation staging records
    as committed; or restores over, exchanges away or deletes an owned file that
    matches neither of the journal's hashes;
  - the owned file is replaced by a plain rename, or without the compare (every ledger
    file, the kept pre-images and the resolved include set, compared again once the
    journal and the scratch file are durable), or through an owned path that is a
    symbolic link or not a regular file instead of refusing it, or a write runs without
    the writer lock;
  - undo removes an entry Autobook did not create, or one relinquished to the user (its
    row rejected by `autobook resolve --reject`, also where it is back in the review),
    whether in a live undo, in recovery or in undo resolution;
  - a statement is partly admitted, or a line is staged from a rejected one;
  - a statement is admitted although a reason *What this project does* lists rejects
    it: in particular over a **missing predecessor** (an uncovered day between the
    latest day admitted statements of the source cover in a currency it carries and the
    first day it newly covers), over an overlap that does not match both ways (the lines of a
    currency only observed included), over a failed balance check (anchored and
    counted as the admission bullet says: an anchor whose statement covers its as-of
    day, this statement's own lines on the days it covers) or recheck, or over
    **conflicting closing balances** as the admission bullet defines them (two on the
    same day that differ; two on different dates whose difference the lines of the days
    after the earlier through the later, every one of them covered, do not make up); or
    a periodless statement is admitted onto anything but its chain's latest statement,
    or with a failed check against it, or a periodless chain starts from a call that
    did not admit all its files; or a statement is admitted whose opening balance
    disagrees with the ledger where the admission bullet (*Opening against the ledger*)
    compares them. Not a finding: a statement admitted with its check
    recorded as **not possible** for a reason the admission bullet lists, among them a
    source's first statement (periodless or not) and an uncovered day further back in
    the chain or after its period end, whose closing-balance assertion is then deferred
    until the day is covered; the account, day and amounts that standard error names for
    a rejected opening balance; nor two closing balances on different dates that differ
    by what the lines between them sum to, or that have a day between them not yet
    covered (the pair is compared once it is);
  - a reason to reject is turned into a line-level fix: on a source whose IDs are
    bank-supplied, a line without a bank ID, a bank ID twice in one statement or a
    known bank ID repeated with a different date, amount or currency, or a cash
    statement's correction or reversal record, is staged, dropped or fixed up instead
    of the whole statement being rejected (and, for a correction record, the source
    held);
  - a rejected statement's correction marker or conflicting closing balance raises no
    hold, whatever reason it was rejected for (the admission bullet, *Every rejection
    still scans for holds*). Not a finding: no hold for a conflict with a statement that
    ends up not admitted, such as one a periodless source's first call then discards
    (proposal 0005 §5) or one of a refused run (§9.3);
  - a refusal (the batch gate, the version gate, an unwritable ledger) changes a ledger
    file, a batch-level gate failure still writes, or a review generated before a
    version change is booked. A journal recovery (by `apply` or `undo`) completed
    before any later refusal (exit 3, 4 or 5) stands and is reported; it is not the
    refusal's write;
  - an out-of-scope line is silently queued, or counted in the coverage or drift
    metrics;
  - the exchange changes who can read the owned file: its mode is widened, its owner or
    group changes, or a scratch file carrying an ACL or extended attribute is exchanged
    in; an owned file with an ACL or extended attributes is written instead of refused;
    or staging or the journal is readable by others;
  - a wrong document link is written, or an existing one overwritten;
  - money passes through a float, or a posting is written without an explicit amount;
  - a model returns an account outside the live tree, or a split, and it is accepted;
  - a kNN proposal passes with either gate failed, or a threshold is lowered for one
    case;
  - personal data reaches a shared pack, a log, a crash report or a committed fixture;
  - in no-AI mode, anything is sent to a model backend, or a connection is made to any
    host other than the configured paperless instance. A connection that a plugin the
    user's main file names opens when the ledger loads is not counted: the plugin is
    the user's own configuration, run by design (*Where untrusted input enters*, item
    4);
  - `beancount` is imported outside the ledger package, `ofxstatement` is imported
    anywhere, or `gnucash` anywhere;
  - Autobook starts a program other than `secret-tool lookup` (an editor, a converter,
    or a program Beancount's loader would run for a ledger file, such as `gpg` for an
    encrypted include). A program that a plugin the user's main file names starts when
    the ledger loads is not counted: that is the user's own configuration, run by
    design (*Where untrusted input enters*, item 4);
  - a matched row is applied or reported applied when its recorded entry no longer
    passes the match predicate, another entry takes its place, or its identity
    resolves to more than one entry in the ledger; a chosen match is accepted although
    its entry no longer has the review fingerprint the review showed; or a claim in one
    currency blocks or stands in for another currency's movement.
- **Medium:**
  - an unpinned or unvalidated pack is loaded;
  - an ambiguity-flagged merchant is pre-marked `a` by a decision below the flag in the
    precedence table (a memo-pattern rule, kNN or the LLM), or an LLM row is pre-marked
    before shadow mode has measured it. Not a finding: a flagged merchant decided by a
    creditor-ID rule or a qualifying document-keyed rule, both above the flag (AGENTS.md,
    *Classification rules*);
  - Autobook writes to paperless when stamping is turned off;
  - a refusal records anything of its own in staging (beyond the source holds a refused
    `propose` records), or leaves the ledger unusable in an editor or in Fava. A journal
    recovery (by `apply` or `undo`) completed before any later refusal (exit 3, 4 or 5)
    stands and is reported; it is not the refusal's write. Nor is the record of a
    pre-image Autobook already named: a write stopped after its pre-image file exists
    records it (proposal 0005 §10.3 step 5), so no displaced or rendered version goes
    untracked;
  - a synthetic row can enter the kNN index;
  - a credential is read from or written to the config file.
- **Low:**
  - non-personal information in error messages;
  - issues reachable only through a misconfiguration the user made;
  - a poor normalised token that still falls through to review.

A clean reproducer matters more than a severity label. The best form is a failing test:
a statement line that ends up in the wrong row, a review file that applies something
other than what it shows, a crash point after which a re-run books twice, or an adapter
call whose payload carries more than the token, amount, sign and account indices.
