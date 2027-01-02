---
created: 14.10.2026 23:50
type: architecture
status: living
tags:
  - architecture
  - runtime
---
# 6. Runtime view

> Living document. The design is
> [proposal 0005](../proposals/draft/0005-beancount-ledger.md); section numbers
> written as §n refer to it. Diagram source for 6.1:
> [`diagrams/booking-run-sequence.mermaid`](diagrams/booking-run-sequence.mermaid).

Terms used throughout this chapter:

- The **driver** is a separate program, outside Autobook, that obtains bank
  statements, converts them to OFX files, calls Autobook's commands and talks to
  the user (section 5.4).
- A **statement** is one OFX file; a **line** is one entry of it. A staged line
  is also called a **row**.
- The **ledger** is the user's Beancount v3 plain-text ledger: a main file and
  the files it includes. The **owned file** is the one included file that
  Autobook writes to; it never edits any other.
- The **ledger package** is the only code that imports `beancount`. Its
  **reader** loads the ledger and its **writer** changes the owned file
  (section 5.3).
- **Staging** is Autobook's own store of statements, proposals and decisions
  (section 5.2).

## 6.1 An interactive booking run

Autobook does not drive a run. It offers commands, each of which does one thing
and exits with a code (section 5.5); none of them starts an editor or another
program. A run is those commands chained by the driver.

| Step | Who | What |
|------|-----|------|
| 1 | Driver | Obtains the statements and converts each to an OFX file. Hands the files to Autobook, optionally with a **producer string** per file (for example the converter plugin's name and version) |
| 2 | Autobook | `autobook propose FILE…`: the reader loads the ledger and supplies the chart of accounts, the corpus of historical transactions, the existing Autobook IDs and the match candidates. Each statement is admitted whole or not at all, its lines keyed (dedup) and matched against overlapping statements during admission (6.2). The admitted lines are normalised, recognised as trade lines or not (proposal 0005 §18.1: a trade uses the trade screens and never takes part in bill linking), searched for existing entries (`match_existing`), linked to bills, classified, passed through the FX-leg gate, paired as transfers and given a disposition — the match search and bill linking before classification, pairing, side choice and reservations after the gate (6.3, 6.4). The batch gate then decides whether the batch may go on, and the proposals are staged |
| 3 | Autobook | `autobook review-file`: loads the ledger and writes the review file to standard output, with the rows that passed the gates pre-marked `a` and the rest `?`, and under each row the ledger's entries that match it or hold it back (chapter 5, *Entries under a row*) |
| 4 | Driver and user | The driver decides where the review file lives and opens it in an editor. The user corrects it and saves |
| 5 | Autobook | `autobook apply --from FILE` (a decision on an `unverified` row is staging-only: an `a` there records a fresh approval and books nothing; `autobook resolve` then validates the existing entry, proposal 0005 §10.4, §18.1): parses the saved file strictly by ID, runs the FX-leg gate on the writer's step 1 snapshot (proposal 0005 §7), and only then records the decisions to staging. Every row marked `a` in the saved file is approved, exactly as shown, and every `m` on a listed candidate — a **chosen match** as proposal 0005 §8.2 defines it: a choice under a row the trade screens queued (§18.1), or a §7 FX confirmation (a multi-currency candidate, any row the FX-leg gate holds back, or any line of a multi-currency source account) — approves that match; nothing else is. The writer then books the approved rows into the owned file, reads the ledger back and runs the assertions (6.5) |
| 6 | Driver | Reads the exit code and the `--json` output, removes the review file, and notifies the user |

Autobook's part is steps 2, 3 and 5. Everything else — where statements come
from, when a run starts, which editor opens, how the user is told the result —
is the driver's, and a user can run the same commands by hand.

By hand, the review file must be private to the user (mode `0600`, no access
control list): it holds counterparty names, which every other user of the
machine could otherwise read, and `autobook decide` refuses a file that group or
others have access to (exit 5; proposal 0005 §12).

So the file goes in a directory of the user's own with mode `0700`, on tmpfs,
ext2/3/4, xfs or btrfs; no other user can reach a file in there, whatever its
mode. That list of file systems is closed on purpose: saving the file is the
approval, so a type is accepted only once it is established that the mode and
the ACL describe its permissions. A type that is not on the list is refused,
which does not mean that it is known to be unsafe. Keep the file in
`$XDG_RUNTIME_DIR`. Where that is unset, or on a file system `decide` refuses,
first make a fresh directory of that kind. The command below makes one in
`/dev/shm`, normally a tmpfs, and enters it:

```sh
DIR=$(mktemp -d /dev/shm/review.XXXXXX) && chmod 700 "$DIR" && cd "$DIR"
```

Where that fails, or `decide` refuses that file system too, put a directory on
one it accepts in the place of `/dev/shm`. Do not leave it out: `mktemp -d` alone
takes `$TMPDIR`, which can be on any file system. Never put the file directly in
`/tmp` or `/dev/shm`, nor in a shared or synced folder. The `chmod 700` is there
because a default access control list of a directory overrides the umask, and
the mode `mktemp` asks for.

Then create the file in that directory. Under the usual umask `022` a plain
redirection makes it `0644`. This creates it `0600`, unless a default access
control list of the directory overrides the umask; the subshell leaves the
shell's own umask as it is:

```sh
(umask 077 && autobook review-file > FILE)
```

`FILE` must be a new file, because a redirection keeps the mode of an existing
one. For a file that exists already, run `chmod 600 FILE`; if others could write
to it, delete it and create it again. Where a default access control list has
overridden the umask, `decide` may refuse the file. Check it before editing it:
`autobook decide --check --from FILE` records nothing, and
`autobook review-file --help` says what to do about a refusal. After the edit,
run `autobook decide --from FILE`, then delete the file, and the directory if one
was made.

What ends a run early, and what it leaves behind:

- A statement rejected at admission gives exit code 7 and the reason per file.
  Nothing of that statement is staged.
- A refusal by the batch gate or the version gate gives exit code 3 and writes
  nothing (6.8), except that a refused `propose` still records the source holds
  its admission would raise (correction markers, conflicting closing balances,
  failed rechecks) (proposal 0005 §9.3). Proposals stay pending.
- A review file that does not parse, or is not private, gives exit code 5
  with a line number or the reason. No decision from it is recorded and
  nothing of it is booked; for `apply`, a journal recovery that ran before
  the parse stands and is reported.
- `autobook pending` exits 1 when there is nothing to review, so the driver can
  skip steps 3 to 5.

Until the writer exists (build step 5) the run ends after the review file:
`autobook decide --from FILE` records the decisions to staging and writes
nothing to the ledger, so shadow mode is the default state.

There is no lock and no ordering between Autobook and other programs. The
ledger is text files; an editor or Fava may have them open during a run. What
protects the ledger instead is in 6.5: nothing is written if any ledger file
changed since it was read, the owned file is replaced by one checked atomic
exchange that puts back a save that got in at the last moment, and
a failed read-back puts the previous content back. Between two Autobook runs
there is a lock: `propose`, `apply`, `undo` and `decide` hold Autobook's own writer lock from
before they parse the review file or read the ledger until staging is updated, and a run that cannot take it writes
nothing (exit 4).

## 6.2 Admitting a statement

First of all, `autobook propose` checks its arguments (step 0 below; a
malformed one is exit 2, before the lock). Then, before admitting anything,
it takes the writer lock and re-hashes the kept
pre-images; a changed or missing one stops it with exit code 4, because the ledger is then
missing a displaced save and would be incomplete history to match and classify against.
Admission is then the first thing `autobook propose` does with each OFX file.

0. Before any file is read, and before the writer lock, the arguments are
   checked (proposal 0005 §4.2):
   a malformed original checksum (read from standard input, never the
   arguments, proposal 0005 §4.2), even one given for a file already
   admitted, is a usage error that refuses the whole call (exit 2, nothing
   written).
1. Compute the file's checksum. A file already recorded in `statements` as
   **admitted** changes nothing: handing over the same file twice is harmless.
   A file recorded as **rejected** goes through every step again, so that a
   rejection for a reason outside the file can be cleared.
   Copies of one file in the call are merged first; copies not yet admitted
   that disagree on producer string or original checksum are rejected
   together ("one file, two producers" or "one file, two originals",
   storing neither value) before anything below; they are still parsed,
   attributed and scanned for holds, like any rejected file. Then the original
   checksum, if the driver gave one (a malformed one is a usage error that
   refuses the whole call, exit 2): one already carried
   by an admitted statement (earlier call, or earlier in this call) of the
   same source and currency with a different OFX checksum, rejects the
   file. This check needs the file's source and `CURDEF`, so it is made
   right after the parse and the identity check of steps 2–3 and before
   their other content checks, whose reasons it takes precedence over; it
   rejects the file before any recheck
   or overlap uses its coverage; the file is still parsed and attributed
   (steps 2–3), and scanned for holds, like any rejected file (proposal
   0005 §5). The admitted statements counted include those admitted
   earlier in the same call, in its fixed order.
2. Parse the file with Autobook's own OFX parser (standard library only). It
   reads the account ID, the currency, the statement period, the ledger
   balance, and per line the ID, date, amount, name and memo. The memo is taken
   as it arrives; normalisation happens later, in Autobook.
3. Check the content. Every line has a date, an amount and a currency (from
   S2, amount and currency only for cash records; a valid unit-only
   investment record still needs its date, proposal 0005 §18.2), and
   every amount is a whole number of cents. The **qualified** account
   identity (the account ID with its institution qualifier, proposal 0005
   §4.5; for a credit card the configured issuer) maps to exactly one
   configured source; none or several rejects the statement. For a bank,
   card or settlement statement, the statement's currency, every
   line's effective currency and the currency of a stated balance are ones
   that account's `open` directive declares and the configuration lists as
   that source's statement currencies (proposal 0005 §5, which the FX-leg gate
   of §7 relies on); for an investment statement, from S2, the source's
   active and retired clearing accounts replace both checks (§18.2). An investment statement is rejected until S2 lands
   (§18). A bank, card or settlement statement holding an OFX correction
   or reversal record is rejected and, unlike an ordinary admission
   failure, **holds its source** (proposal 0005 §5: its rows and creates
   into it are held, its closing balances deferred, with no clearing path
   in v1).
4. Assign row keys, each including `source_account`. Where the configuration
   says the line IDs are bank-supplied, the key is the bank's ID. Otherwise the
   ID was synthesised by the converter and is not trusted as an identity: the
   line takes the key `(statement checksum, ordinal)`, and the period-overlap
   rule (proposal 0002 §3.4), matching lines count-aware, decides whether a
   later statement repeats it. For every source, whatever its line IDs, over
   whole days an admitted statement also covers, the lines must match both
   ways in a currency both carry; in a currency only one carries, its lines
   must include every line the other only observes; in a currency both
   only observe, any line in it in either statement rejects the incoming
   one unless an admitted statement carrying the currency holds it, or a
   bank ID keys it on both sides (proposal 0005 §5).
5. Missing statement, then the balance check. For a source that is not
   periodless (a periodless source chains instead, below), whether or not
   the statement states a balance, in each currency it carries, an uncovered day between
   the latest earlier day admitted statements cover and the first day it
   newly covers rejects
   it as a missing statement. Then, where it states a closing balance, the
   balance check on the matched lines (a day after its period end not
   covered makes the check not possible; a periodless source's statements instead chain one after
   another, each from its predecessor's closing balance, proposal 0005 §5): the opening balance is the latest admitted closing balance of the
   same source **and balance currency** before it that can anchor the
   interval (chaining);
   the lines in that currency within the interval (within its period its
   own, before and after it the admitted statements', each counted once) sum exactly
   to closing minus opening, in cents. If that fails, the statement is
   rejected without a hold and nothing below runs but the hold scan (same
   date, and pairs over admitted coverage alone).
   Otherwise, whether or not this statement states
   a closing balance, in every currency it carries or whose days it covers
   (each checked on its own), every admitted statement of the
   source and currency whose check this statement changes (one that becomes
   possible, or whose opening balance or interval now includes this
   statement) is checked again, in date order; a failing sum rejects this
   statement and holds the source. So does an end-of-day closing balance
   for the same date as an admitted one's but different, with or without a
   predecessor; that conflict is checked, like the correction markers, for
   every readable statement of the file, even in a file an earlier step
   rejects. For a source that is not periodless, any two dated closing balances of the source and currency with
   every day after the earlier one's date through the later one's covered
   must agree with the lines between them,
   or the same happens, except this statement's own opening-to-closing
   check, whose failure only rejects it. A **periodless** source instead
   chains each statement to its predecessor's closing balance: each must
   state a dated end-of-day closing balance in the source's one currency,
   with `DTEND` equal to it and `DTSTART` its earliest line date (its
   closing date without lines), close after its predecessor and have no line
   dated on or before its predecessor's close, and a failed link only
   rejects the statement, without a hold. A call's files are admitted one at a time in a fixed order, each as if
   handed over alone, except that a file rejected only as a missing
   statement is retried after the others, and copies of one file not yet
   admitted with conflicting producer strings or original checksums are all rejected
   (proposal 0005 §5). Before this, a bank, card or settlement statement whose
   closing balance is dated before its period starts, with a line dated
   after that as-of date or its period end or before its period start, or
   with a time of day on `DTSTART` other than `000000`, or on `DTEND` or
   `DTASOF` other than `000000` or `235959`, or without a usable `DTSTART`
   or `DTEND`, is rejected (proposal 0005 §5). Last, where the statement states
   a closing balance, no admitted statement states one in that currency that
   can anchor a check and the account has no bookmark in it, the statement is
   compared with the ledger instead (**opening against the ledger**, proposal
   0005 §5): the closing balance less the lines back to the first day of the
   unbroken coverage must be the ledger's balance the day before, or the
   statement is rejected. A payment that the user dated before that first day
   and the bank booked on it or later is first taken out of the ledger's
   balance: an entry that is the only `match_existing` candidate of a line
   dated from that day on, unless the user has decided in review that the line
   is another booking. While a day up to the balance's date is not covered (the
   balance is dated after the period), nothing is compared and the statement is
   admitted; the next statement whose balance can be compared is judged over the
   whole run.
6. Record the statement with status `admitted`, together with its producer
   string and original checksum if the driver gave them (a file whose
   original checksum an admitted statement of the same source and currency already carries
   with a different OFX checksum was rejected before this step, proposal
   0005 §5); stage its rows. These writes are committed
   only once the batch and version gates pass; a refusal (exit 3) keeps only
   the source holds (6.8).

Any failure in 1–5 — including an original-checksum rejection and an overlap the rule cannot resolve — rejects
that statement only (a periodless source's first call admits all its files
or none, and none at all where a file of the call cannot be attributed to
a source; proposal 0005 §5): it is recorded with status `rejected` and the reason, no
line of it is staged, and the command reports exit code 7 with the reason per
file — unless the batch or version gate refuses the run, which then exits 3 and
keeps only the source holds (6.8), or the call is a usage error (a malformed original
checksum, exit 2, nothing written).

Autobook does not second-guess a well-formed statement. Fetching the original
document, verifying it against its source, running the converter and removing
temporary copies are the driver's work and happen before step 1; Autobook sees
only the OFX file. It checks that file for consistency and its own work for
correctness.

## 6.3 Deciding one row

The cascade for one row — rules, then k-nearest-neighbour (kNN) search, then the
large language model (LLM) tail — after the structural checks:

```
out_of_scope?             → disposition out_of_scope, stop (a staged FX leg is
                            searched and gated again on every run, §7);
                            on a multi-currency source it stays in review
                            for m or s; on any source it is shown for m
                            when it has a candidate, or for an evidence-only
                            decision when evidence defers an assertion; never
                            a create (§7)
trade rule matches?       → trade line: decided by the trade screens of
                            proposal 0005 §18.1, not by this cascade; stop
transfer?                 → match_existing in the source account (side booked
                            in an earlier batch), **provisional** until the
                            FX-leg gate has run on the candidate's and the
                            proposed postings (§7: if it holds the row back,
                            the match needs `m`); else pairing, side choice and
                            reservation after classification and the FX-leg
                            gate, as proposal 0005 §7 defines them (match or
                            not, the row goes through classification below,
                            then the gate decides whether a match needs `m`,
                            then pairing)
creditor-ID rule fires?   → account or split spec, method=rule
document-keyed rule fires? → account or split spec, method=rule
ambiguity flag?           → the row stays `?` whatever proposes below
memo-pattern rule fires?  → account or split spec, method=rule
kNN: distance ok AND margin ok?
                          → account, method=knn
LLM enabled?              → constrained call, validated against the live
                            account list, method=llm, always `?`
otherwise                 → queue
then                      → the FX-leg gate (proposal 0005 §7) on the postings
```

Where this summary and proposal 0005 §7 or §18.1 differ, the proposal
governs; those sections are not restated here.

Tiers follow the precedence table in section 5.2 (proposal 0002 §5.1).

Then: a target account that is not open in the ledger on the line's date, a
currency that the account's `open` directive does not allow, or confidence below
threshold → `queue`. Before any `create`, the row's **source** account is
searched within ±5 days for a posting of the same amount and currency in an entry that
is not already claimed for that source account: unique → `match_existing`;
ambiguous → `queue` (with the trade screens of proposal 0005 §18.1 on top). An entry is **claimed for a source account** when
another staged row of that account (on a multi-currency source: of that
account and currency, proposal 0005 §8.2), still pending, approved,
unverified or applied, created it or matched it; a row's own `matched_entry` never excludes its own candidate,
and a rejected or skipped row releases its claim. An `autobook-id` (the metadata
key under which a created entry holds its proposal ID) does not by itself
exclude an entry: the second side of a transfer matches the entry the first
side created. A hand-written entry is identified by its **content hash**. The content hash covers the entry's date, flag, payee,
narration, tags, links and postings, not its metadata or position, and is how
Autobook identifies an entry it did not write (§8.2). Whether the user has
asserted a balance since is not a filter. Finally the row is pre-marked `a` only
if it passed every gate, came from a tier allowed to pre-mark (not an
ambiguity-flagged row, not a rule with `auto: false`, not the LLM before its
precision is measured), and is not queued.

A payment whose parts change every period — a loan instalment's interest and
principal — cannot be split from the statement line and is queued. If the user
writes that entry by hand, a later run resolves the line as `match_existing`
(§8.1).

## 6.4 Linking bills (proposal 0002)

Once per batch, after the initial `match_existing` search and before
classification (trade lines take no part, proposal 0005 §18.1):

1. Query paperless twice, **bills first**: once for the bill document types, then
   once for the credit-note types (both from configuration), each for the documents
   whose created date falls in the batch's date range widened by the window. A
   document's kind is the query that returned it. Paperless's `created` is the first
   date found in the text from optical character recognition (OCR), so the window
   must allow for it.
2. Group the bills into invoices: documents that share an `original_checksum` or a
   document ID are one invoice, because paperless accepts duplicates by default. An
   invoice whose copies disagree on total, currency, `created`, correspondent or kind,
   or one of whose documents was returned in two forms (by both queries, or as two
   different records, because it changed while it was read), is conflicting. An
   invoice with a document already linked in staging is used up: dropped if it is
   consistent, kept if it is conflicting. Only what the two queries return is grouped;
   ch.5 *Bill matcher* names the residuals that leaves.
3. For every row, collect candidate invoices: exact amount, currency and sign, date in
   window, and a compatible correspondent. That is one whose confirmed associations
   include the row's merchant token (a strong fit), or no correspondent, or one with
   no confirmed association (a weak fit). A correspondent associated only with other
   tokens is not compatible.
4. Keep only one-to-one pairs with a consistent invoice: the row has exactly one
   candidate, weak ones included, and that invoice is a candidate for no other row.
   Everything else is unlinked: `ambiguous` with candidates, `none` without.
5. A strong pair is linked. A weak pair, with a bill that has no correspondent or
   whose correspondent has no confirmed association, is recorded as
   `doc_match = weak`: a hint line in the review file, never input to a rule.
6. Record `doc_id` (the invoice's lowest document ID, for `linked` and `weak` only),
   `doc_match` and `doc_candidates` on the row.

Unlinked rows continue exactly as if documents did not exist.

A link changes no amount, date or account. When a linked row is applied as a
`create`, the entry carries the document's URL as `autobook-doc` metadata
(§10.2). On a `match_existing` row nothing is written to the ledger; the link
stays in staging only.

## 6.5 Applying a batch, and recovering from a crash

`autobook apply --from FILE` first opens and checks the review file (proposal
0005 §12: a refusal there is exit 5 and touches nothing; the file is read
later, under the lock, and refused if it changed since), then takes the writer lock (step 0), recovers any
journal and checks the kept pre-images (see *Recovery*), and only then does what
`decide` does (6.1, step 5), in this order: it parses the saved file strictly,
makes the version gate and current-review checks (§10.3), reads the ledger
(step 1), runs the FX-leg gate once more on that snapshot (§7), checks the saved
decisions against it (§8.2, §12) and, last, records them to staging. The
remaining steps book the approved rows (§10.3). A run that
cannot take the lock, or refuses in recovery or the pre-image check, changes
nothing, staging included. A batch is booked
whole or not at all.

0. **Lock.** Take the writer lock, an advisory lock on a file in the staging
   store's one state directory (its path is recorded in the store itself, so
   every configuration of the store uses the same lock). It is held until staging is updated at the end. If another Autobook
   run holds it: exit 4, nothing written.
1. **Read.** Load the ledger: its errors, the accounts, the existing Autobook
   IDs, and the SHA-256 of every loaded file. The owned file must be among
   them, and its root-name options (`name_assets` … `name_expenses`) must match
   the main file's, and every kept pre-image must still have its recorded hash
   (a changed one is a displaced save). Otherwise: exit code 4, nothing
   written.
   If the read passes, the ledger package returns the `coa` and `existing`
   contracts to the `apply` command (proposal 0005 §4.4), `existing` with every
   loaded file's SHA-256; the ledger's text stays in the ledger package. With
   them, and **before any decision of the file is recorded**, the command runs
   the FX-leg gate once more on this step 1 snapshot (§7) and checks the saved
   decisions against it, such as a created row's accounts (§12) and a chosen
   match (§8.2, §18.1). Only then are the decisions recorded, and the writer
   gets the approved rows, the gate's per-leg results and every other check
   input in `apply-in` (§4.4), and goes on with step 2. Proposal 0005 (§7, §8.2,
   §12, §18.1) says what a failed check or a changed gate result does:
   - Some refuse the whole file (exit code 5, no decision recorded), for example
     a chosen match whose entry was edited since the review, or an ordinary
     created row whose destination is no longer open on the row's date.
   - Others leave out or queue single rows, and the rest of the batch goes on.
     For example, a created row with no account typed over is left out, and
     reported, if its gate result is not the one the review showed.
2. **Filter.** Drop `create` rows whose proposal ID is already in the ledger.
   Only a value in `autobook-id` that matches the proposal-ID pattern counts.
   Drop `match_existing` rows that already have an `applied_entry` still
   present in the ledger. A matched row approved for the first time has only a
   `matched_entry` and goes on to step 3.
3. **Check each row.** Neither its source nor, for a create, any account
   it posts to belongs to a held source (a correction or balance-conflict hold, proposal 0005 §5);
   a held row is queued with the hold as its reason, even when approved.
   Both accounts are open on its date; its currency is
   declared on the source account and allowed on the other; its postings are in
   whole cents and sum to exactly zero; no posting but the source posting is in
   the source account. For a matched row, the search is run
   again: exactly one candidate must remain, the row's `matched_entry`, dated
   after the account's bookmark. Matched rows, rows the trade screens govern and
   rows the FX-leg gate touches are checked as proposal 0005 §7, §10.3 step 3
   and §18.1 say instead. A **chosen match** (proposal 0005 §8.2: a
   trade-screen choice, a §7 FX confirmation or a multi-currency match) is held to the
   chosen-match conditions there instead. A row that fails is queued, and the batch goes on without it.
   **A batch with no created rows** (only matched rows) writes nothing: steps
   4 and 5 are skipped, no journal or pre-image is made, and the ledger is
   loaded again and steps 6 and 7 run against that fresh load, immediately
   before staging is updated — the search must still find each row's
   `matched_entry`, and no ledger file and no kept pre-image may have changed
   since step 1. A failure marks nothing applied; there is nothing to restore.
4. **Render** the entries. Every posting carries an explicit amount, built from
   integer cents and printed with two decimals. The new content is the current
   owned file plus the entries.
5. **Compare, then replace.** Hash every file again, the kept pre-images
   included. If any differs from step
   1, stop: exit code 4, nothing written. Otherwise write the batch journal and
   make it durable (see *Recovery*), then write a temporary file in the same
   directory and `fsync` it; then **compare again**, immediately before the
   exchange — every file's hash, the resolved include set and every kept
   pre-image — and stop with exit code 4 if anything moved during that
   preparation; only then **exchange** it with the owned file in one atomic
   step (`renameat2` with `RENAME_EXCHANGE`), check that what was swapped out
   is exactly the content the batch was rendered from (otherwise exchange back,
   so the saved edit is in place again, and exit 4), and `fsync` the
   directory. The journal keeps the
   previous content until step 7 has passed and staging is updated.
6. **Read back.** Load the ledger again.
   - Every **created** row's proposal ID appears exactly once, with the
     approved date, accounts and amounts.
   - A **matched** row wrote nothing, so its ID is not looked for. Its recorded
     entry must still be present, and the search, run again, must still find
     exactly one candidate: that entry. A **chosen match** (proposal 0005 §8.2,
     every `m`) is held to the chosen-match conditions instead; other
     candidates may remain, since the user chose among them.
     Rows the trade screens govern are read back as proposal 0005 §18.1 says.
7. **Assert.**
   - The load reports no error that step 1 did not report.
   - The owned file's hash is exactly the rendered content's (an edit inside
     the appended entries is caught, and kept as a conflict, exit code 4, never
     exchanged away), and no other file changed.
   - The balance of every account the batch wrote postings to moved by exactly
     the sum of those postings, and no other account's balance moved. A matched
     row writes no posting and moves nothing.
   - For every admitted statement's stated closing balance on the source
     account of a validated row, matched rows included, or on an account a
     create's posting moves (a statement without lines included; an
     investment statement's cash balance excepted, proposal 0005 §18.2),
     where it has a usable as-of date
     (one without is never asserted, proposal 0005 §10.3 step 7): the ledger's balance in the
     staged balance currency at the end of the staged closing-balance date (the
     OFX `LEDGERBAL` as-of date, not necessarily the period end) equals it, minus the account's staged lines in that currency up to that date not yet
     applied (queued, skipped, out of scope, pending transfer), from every admitted
     statement, each counted once, with the counterpart and date-crossing
     adjustments of proposal 0005 §10.3 step 7 (a counterpart posting is
     added only where statements carrying its currency cover, by their own
     periods, every day the bank could have booked it; a periodless
     statement counts for none, and
     otherwise the assertion is deferred). A matched line counts as applied
     only if its matched posting is dated on or before that date; a later line
     matched to a posting dated by that date adds that posting to the expected
     balance. A line not yet
     applied that has a match candidate in the balance currency dated on or
     before that date, not accounted for by another validated row, may
     already be in the ledger (proposal 0005 §10.3 step 7), or
     any day from the earliest `coverage_start` of the account's admitted
     statements carrying the balance currency, or its earliest staged line
     in that currency if earlier, up to that date is not yet
     covered by admitted statements in that currency, or the source is held
     (proposal 0005 §5); then the assertion is deferred for that
     statement and reported, not failed.
   - Every kept pre-image, this batch's included, still has its recorded hash.
     Checked **last**, after every other assertion and immediately before
     the staging commit, so a displaced save during the other checks is
     caught. This is the last check before the rows are marked applied; a mismatch is
     a save that got into an old file and rolls the batch back.
8. **On any failure in 6 or 7,** restore the previous content — only if the
   owned file still holds exactly what step 5 wrote — exit with code 6, and
   mark nothing applied.
   The restore is the checked exchange back; afterwards the pre-image path
   holds the rejected batch, and staging records it as such (`preimages.kind
   = rejected`, with that content's hash), so it is kept like any other
   displaced version but is not mistaken for a displaced save.

The writer reports `{proposal_id, entry, status}` per row and the assertion
results per batch (the `apply-out` contract, section 5.1). A row is `applied`
in staging only after step 7 has passed. Only then is `applied_entry` set: for a created row
the proposal ID, for a matched row the `matched_entry` found at proposal. Nothing is
written to a matched entry.

Two details of the checks:

- Autobook checks the zero sum itself because Beancount's own check is
  tolerant: it accepts a difference of half the last printed digit.
- A ledger that already has errors can still be booked into. Only a *new* error
  rolls a batch back.

**Recovery (§10.4).** The ledger and staging are two stores with no shared
transaction. A crash before the exchange in step 5 leaves the ledger untouched,
and the whole batch is re-run. A crash between "file replaced" and "marked
applied in staging" leaves the created entries in the owned file, each with its
proposal ID in `autobook-id`; a later run finds them by ID and drops them at
step 2, so nothing is created twice. Matched rows are found by their staged
entry, verified in the ledger.

Finding a batch's IDs in the ledger proves the entries are present, not that
the batch passed its checks. So the writer keeps a **batch journal** beside the
staging store. It holds everything steps 6 and 7 compare against: the batch and
its proposal IDs, the SHA-256 of every loaded file from step 1, the SHA-256 of
the owned file after the replace, the owned file's previous content, the path
of the temporary file (which holds the swapped-out content after the exchange),
the errors the first load reported, and the first load's balance of every
account. It is removed only after staging is updated. The staging
transaction that marks the rows also records the batch as committed
(`operations`, keyed by an ID per apply or undo attempt that the journal also holds); a journal whose operation is committed is only cleaned up, never
validated or rolled back again. `propose`, and a `decide` that would record a
decision, refuse while a journal exists.

**Durability.** A journal that can be lost while the exchange survives is no
journal. The order is: write the journal and `fsync` it and its directory;
write the rendered content to a scratch file (`.autobook-tmp-<ULID>`) and
`fsync` it; rename it to its final pre-image name, which the journal records,
and `fsync` the owned file's directory — so the final name only ever holds the
complete rendered content; exchange; `fsync` the owned file's directory again.
A scratch file left by a crash holds only content Autobook rendered and never
reached the ledger, so recovery removes it. The journal's removal is likewise followed by an `fsync` of its
directory, after staging has committed.

Every `propose`, `apply` and `undo` first looks for a journal, under the writer lock (for `apply`, after only the review file's first check, which opens and inspects it; a refusal there leaves any journal for the next run). `propose` refuses (exit 4) while one exists, so it never classifies against an unvalidated batch; `apply` and `undo` recover it. Every `apply` and `undo` first looks for a journal, under the writer lock:

- The owned file has the journal's *before* hash: either the exchange never
  happened, or the batch was exchanged back after a failed check. Before the
  journal is discarded, the file at the journal's pre-image path, if it
  exists, is checked: if it holds exactly the content the batch rendered (the
  journal's *after* hash), it is recorded in staging (`kind = rejected`). If it
  holds anything else, an editor saved into it: Autobook records nothing,
  keeps the journal and the file, and exits with code 4 for the user to
  resolve. It is never deleted. Then the batch is applied from the start.
- It has the *after* hash: the batch was written and never validated. First
  the swapped-out file at the journal's temporary path is checked. If it is
  missing, the journal is kept and the run exits with code 4. If it is
  not the owned file's previous content, or its metadata differs from what
  the journal recorded, a save or a permission change got in just before the
  exchange: Autobook exchanges back, so the saved edit is at the owned path
  again, marks nothing applied and exits with code 4. Only if it is the
  previous content do steps 6 and 7 run, against the journal's baseline and not against the ledger as
  it stands: the other files' hashes, the errors and the balances are the
  journal's. If they pass, the owned file's directory is `fsync`ed — the
  exchange may not yet be durable if the crash came right after it — and only
  then are the rows marked applied (for an undo, returned to `pending`). If they fail — also
  because another ledger file changed in the meantime, so that the batch can
  no longer be validated — the previous content is restored (exit 6) and the
  batch can be applied again.
- It has neither: someone changed the file since. Autobook touches nothing,
  marks nothing applied and exits with code 4; `autobook status` shows the
  interrupted batch for the user to resolve.

A row is therefore never `applied` without having passed the read-back and the
assertions, also after a crash.

`autobook status` reports where the two stores disagree in ways a re-run does
not settle: Autobook entries that differ from what staging recorded (the user
corrected one), and proposal IDs that staging holds as applied but the ledger
no longer contains. Both are reports, never writes. A missing entry is not
silently created again.

## 6.6 A trial run (scenario 1)

Read-only towards the ledger, and may run at any time, also while the ledger is
open in an editor or in Fava (the reader then sees the files as last saved).
Export the corpus with `autobook export` (or use a cached export) and run the
**rolling-origin** backtest: for each month m, build the indices from the rows
before m and test on month m. Report precision and coverage per method and per
confidence band, stratified by memo seen before versus novel, with token-Bayes
as the negative control; gate thresholds are set on the novel stratum.
At every month m the rules are also mined again, from the rows before m alone
(proposal 0004; section 5.2, *Trial tooling*), and applied to m: method `rule`, with the
same strata and bands as `knn`. The kNN and the token-Bayes are also reported on the
**residual**, the rows `rule` did not decide.
Leave-one-out is computed only as an upper bound. The command is

```
autobook trial backtest --corpus <corpus.json> --coa <coa.json> --out <report.json> \
    --max-distance <x> --min-margin <y> [--normaliser-dir <dir>] \
    [--clearing-account <account>]… [--ambiguity-flag <WORD>]… [--json]
```

`python -m autobook.pipeline.trial backtest` stays, with the same options and the same
report. `--coa` is the `coa` contract of the same ledger (`autobook export --contract
coa`): every corpus destination must be one of its accounts, and clearing accounts are
checked against it. A **transfer** is a row booked to an imported account, the
`source_account` of some corpus row: it is never mined, and the report counts the
transfers a rule decided (scored as errors) and those left in the residual.
`--clearing-account` names a clearing account as the ledger writes it
(`Assets:Clearing`); it must be an `assets` account of the `coa`. `--ambiguity-flag` is an
upper-case word (`[A-Z0-9]+`); a token that starts with it, as a whole word, is never
mined, and the kNN and token-Bayes are credited nothing for it. Both are caller-supplied
until the rules file and S1 exist, and empty by default. `--json` is accepted: the report
is JSON either way. The creditor IDs of tier 1 are read from the memos under the trust
rule of section 5.2, and the report counts the memos whose `CRED+` tag was refused.

`--max-distance` and `--min-margin` have no default: thresholds are a human
decision on the report, never a default of the tool. They are read as numbers by the
command itself, so a value that is not one is refused by field, not quoted by the
argument parser. `--normaliser-dir` is passed
to `normaliser.load`; omitted, the default user directory applies. A corpus file
that is not a valid `corpus` contract, a coa file that is not a valid `coa` contract,
an unreadable file, a refused normaliser
profile, thresholds or a row that the kNN index refuses, a corpus destination the `coa`
does not hold, a clearing account or an ambiguity flag that is refused, or a report that cannot
be written gives a one-line message on stderr, exit code 2 and no report; success
writes the JSON report and exits 0. The report is written to a new file in
`--out`'s directory and then moved over `--out`, so a write that fails part way
leaves what `--out` held before. The message names the kind of error and, at
most, the corpus field or the threshold it was raised at
(`corpus.rows[3].amount_cents`, `max_distance`, `clearing_accounts[0]`,
`ambiguity_flags[0]`, `coa`), never the error's own text: that
quotes the refused value (an amount, a date) or a profile path. A refused
normaliser profile gets no location at all: its location is a path the user
chose.

The **linkage backtest** (proposal 0002 D2) also reads paperless, and writes
nothing there. It matches the corpus's rows against paperless's bills month by month,
and counts how many of the rows the kNN abstains on gain a bill (section 5.2, *Trial
tooling*). The command is

```
python -m autobook.pipeline.trial linkage --corpus <corpus.json> --out <report.json> \
    --max-distance <x> --min-margin <y> [--normaliser-dir <dir>] \
    --currency <code> --before-days <n> --after-days <n> --paperless-url <url> \
    --bill-type <name> [--bill-type <name> …] [--credit-note-type <name> …] \
    --total-field <name>
```

This too is the implemented entry point; the design lists it as `autobook trial
linkage` (section 5.5).

For `linkage`, every input is checked first, including the form of the paperless URL
(`http` or `https`, no credentials, query or fragment) and that the report can be
moved to `--out`: its name resolves (not too long, every directory on the way exists),
it is not a directory, and in a sticky directory such as `/tmp` it is not someone
else's file. The new file the report is written to is made in `--out`'s directory at
this point, so a directory that does not take it is refused too, and the file is
removed however the run ends. Only then is the token read from
the Secret Service (section 8.8) and paperless asked. The window, the currency, the type
names and the field name have no default either. A refused input, a secret error, a
paperless error (unreachable, refused, audit log disabled, a name it does not show, an
answer not understood) gives a one-line message on stderr, exit code 2 and no report.
A `/metadata/` answer that is not JSON, such as a proxy's page with status 200, is such an
error. One that is JSON without a usable checksum is not: that document is skipped and
counted in the report's `documents.skipped`.
The message names the kind of error and at most the setting it was raised at, never a
value, the token or the URL. Exit code 2 is provisional for these, as for every refusal
of this module; the codes of proposal 0005 §4.3 are not implemented here. A missing
flag is refused by the argument parser itself, also with code 2. A corpus or a
normaliser profile is refused as for the backtest.

The rule builder, `autobook trial mine` (proposal 0004; its mining function exists, the
candidate file and the command do not), pack
validator and linkage backtest are the same machinery applied to a candidate
rule, the user's history, a pack, or bill links. A successful trial records, with
`autobook trial accept`, the version tuple that production will require.

## 6.7 Undoing a batch

Every entry a batch created carries its proposal ID in `autobook-id`.
`autobook undo BATCH` removes an entry only if its `autobook-id` is the proposal
ID of a staged row of that batch with disposition `create` or `create_split`
**and** the entry is in the owned file — both asserted before each removal
(§10.5). It removes exactly that entry's lines and regenerates nothing, so
entries added to the owned file afterwards stay as they are.

The command asks for confirmation unless `--yes` is given. An entry the user
edited after the batch is still removed; its differences are listed before the
confirmation.

For a `match_existing` row undo changes staging only: nothing was ever written
to the matched entry. Undo goes through the same journal, compare-then-replace
and restore-on-failure as 6.5, with its own read-back: the removed proposal IDs
are absent, no new load error, the owned file is the previous content minus
exactly the removed spans, no other file changed, and balances moved by exactly
minus the removed postings. The journal records the operation, so recovery of
an interrupted undo runs these checks, never apply's, and never marks a row
applied. On success it removes any paperless stamps the batch wrote and
returns the rows to `pending`.

Undo refuses (exit code 4) while a row outside the batch that is `pending`,
`approved` or `applied` has a `matched_entry` equal to the proposal ID of an
entry it would remove — the second side of a transfer matched to the entry this
batch created — and names those rows. An `applied` one is undone first. A
`pending` or `approved` one is marked `s`; where the review offers no `s` (a
no-create row of a single-currency source), its `m` is cleared instead. An
identical entry in the ledger hides that `m`, so the user first removes the copy
and takes a new review (proposal 0005 §10.5). It never touches any other entry
or any other file.

## 6.8 Refusal

A refusal writes nothing of its own — not to the ledger, and no row is
marked applied by it; the one write is that a `propose` refused with exit
code 3 still records the source holds its admission would raise (proposal
0005 §9.3), and a journal recovery that `apply` completed before refusing
its review file stands and is reported (proposal 0005 §12) — and gives the specific reason on standard error and in the `--json` output.
There are two kinds:

| Exit code | Refused by | Example reasons |
|-----------|------------|-----------------|
| 3 | The batch gate or the version gate (section 5.2) | "coverage fell from 92% to 61%", "paperless unreachable", "rule file changed since last trial" |
| 4 | The writer's preconditions (6.5, steps 1 and 5) | the owned file is not included by the main file; its root-name options differ from the main file's; a ledger file changed during the run |

Proposals stay pending. Notifying the user is the driver's job; Autobook only
exits with the code and the reason.

There is no application to open afterwards and nothing to unblock: the ledger
is text files and stays usable throughout. The user can write entries by hand,
run a trial to re-validate (6.6), or fix the cause and rerun. The ledger is
never hostage to the classifier.
