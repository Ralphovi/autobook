---
created: 10.12.2026 22:54
type: spec
status: draft
version: v1
stability: unstable
tracking-issue: 126
supersedes:
tags:
  - spec
---
# Spec: Review file, review part -- v1

> Normative specification. **Status: DRAFT (unstable -- will change).** This
> document uses [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119) keywords:
> MUST, SHOULD, MAY.

## Motivation

[Proposal 0005 §12][s12] fixes the review file's format and principles, and
[§18.1][s181] lists what it leaves to "the review-file specification": how
candidate entries are shown and decided, how the candidate set the user
approved is stored, how a decision is replaced or withdrawn, and how the user
records that shown evidence is unrelated. The renderer ([#32][i32]) writes
these lines and the parser ([#194][i194], a child of [#33][i33]) reads them
back and records them, so both need one definition.

## Scope

v1 is the **review part** of the review-file specification. It covers six
topics:

- candidate lines (R1);
- indistinguishable candidates and candidates found only in a transfer's
  destination account (R2);
- the approved candidate set (R3);
- replacement and withdrawal of a decision (R4);
- the evidence-only "unrelated" decision (R5);
- `m`, `s`, `x` and `a` on `unverified`, FX-held and multi-currency rows (R6).

This revision does not yet specify R4, nor R6's part on `unverified` rows.
Both come with the next revision ([#199][i199]).

It builds on the following and does **not** define them:

| Not defined here | Defined in |
|---|---|
| The row format and its columns | [0005 §12][s12] |
| Split posting lines | [0005 §12][s12] |
| The statuses `a`, `?`, `s`, `x` in general | [0005 §12][s12] |
| Pre-marking | [0005 §12][s12] |
| Parse by ID, including unknown and duplicate IDs | [0005 §12][s12], [AGENTS.md, *Review interface rules*][ag-review] |
| The strict parser and its exit code 5 | [0005 §12][s12], [0005 §4.3][s43] |
| The header line (`# autobook-review <ULID>`) | [0005 §10.3][s103], [AGENTS.md, *Review interface rules*][ag-review] |
| The stale-review refusal (exit 3) | [0005 §10.3][s103], [AGENTS.md, *Hard rules*][ag-hard] |
| The privacy check on the file handed back | [0005 §12][s12] |
| The **writer part**: what `apply-in` and the batch journal carry, how recovery refers to the approved candidate set, and how apply queues a row | [#129][i129], written with the writer step, order 8 ([0005 §16][s16], [§18.1][s181]) |
| The `(none)` account placeholder | [0005 §8.1][s81] |
| A recognised trade line's fixed clearing destination | [0005 §12][s12], [§18.1][s181] |
| The hints about a row's proposal: its method, the top kNN candidates and the reserved document-hint line | [#32][i32] |
| File framing and encoding limits, the displayed form of a row ID, layout, and the escaping of echoed text | [#32][i32] (renderer: row-ID form, layout, escaping), [#194][i194] (parser: framing, encoding) and [#196][i196] (writes them into this specification) |

Which entries are candidates or evidence for a row, and which disposition a
row has (queued, `out_of_scope`, matched), is decided by [0005 §1][s1],
[§7][s7], [§8.2][s82], [§10.3][s103] and [§18.1][s181]. This specification
says how the result is shown, decided and recorded.

## Conventions

- **Row** and **row line**: a staged line and the line of the review file that
  shows it, in the row format of [0005 §12][s12].
- **Candidate**: a ledger entry the review shows under a row, as a possible
  match or as evidence. **Candidate line**: the line that shows it (R1).
- **Mark**: the character in the status column of a candidate line: `-` (none),
  `m` (this is the row's match, R1) or `u` (unrelated, R5).
- **Review fingerprint** and **canonical identity**: as defined in
  [0005 §18.1][s181] and [§8.2][s82]. The fingerprint is written as 64
  lowercase hex digits.
- **Review record**: the row of the staging table `reviews`
  ([0005 §11][s11]) that the file's header names.
- **No-create row**: a row the review shows whose disposition is
  `out_of_scope`, whatever put it there ([0005 §1][s1], [§7][s7]): the FX-leg
  gate holding back the row's own postings (an **FX-held** row), the FX-leg
  gate holding back the postings of a rule that decides the row (a
  **rule-excluded** row), or a line held back until its phase's build step.
  [§7][s7] shows such a row only for `m` (on a multi-currency source also for
  `s` and `x`) or for an evidence-only decision: "create always barred". A
  rule-excluded row is held back by the same gate as an FX-held row, so it is
  a no-create row like it, and everything this specification says of
  no-create rows applies to both. A row the gate only queues as "possible FX
  leg" is not a no-create row; [§7][s7] says when `a` is legal on it.
- **Evidence-only row**: a row already `rejected` that the review shows again
  for its evidence alone ([§18.1][s181]: "A row already rejected (`x`) is
  offered again in review for this evidence alone"), whatever its
  disposition: a rejected no-create row is an evidence-only row too.
- **Orphaned row**: a row whose claim is orphaned ([§8.2][s82]), shown with
  `(orphaned match)` in its account column.
- **Multi-currency source account**: a source account whose statements carry
  more than one currency ([§7][s7]). Every other source account is
  **single-currency**.
- **Offer**: which decisions the review offered for a row, recorded with the
  review (R3). `review-file` MUST give a row the first of these that applies:
  1. `evidence_only`, for an evidence-only row (R5);
  2. `orphan`, for an orphaned row (its decision rules: R4);
  3. for a no-create row (R6), one of the two **no-create offers**:
     `no_create_multi` where the row's source account is multi-currency, and
     `no_create` where it is single-currency;
  4. `full`, for a row on which [0005 §8.2][s82] and [§12][s12] allow `m`
     on any line of kind `m` (R1): a row the trade screens of [§18.1][s181]
     queued (the settlement screen among them, and an automatic trade match
     not yet confirmed included), a line of a multi-currency source account,
     or a §7 FX confirmation on the row's own ground (item 5);
  5. `fx_confirmation`, for a row whose only ground for `m` is a **§7 FX
     confirmation** on a candidate's ground (below). A §7 FX confirmation is
     a row to which [§7][s7] offers a candidate as its match only for the
     user to confirm with `m` ([§8.2][s82]). [§7][s7] applies the FX-leg
     gate to the candidate's postings and to the postings proposed for the
     row, so there are two grounds:
     - the **candidate's**: a match candidate (kind `m`, R1) that moves more
       than one currency, however it balances, or whose own postings the
       gate would hold back, even where it moves a single currency (a EUR
       transfer into a multi-currency account the user booked by hand);
     - the **row's own**: the gate would hold back the postings proposed for
       the row, and the row resolves against an existing entry. Where the
       gate holds the row back, it is a no-create row, and item 3 gives it
       its offer, with `m` on any line of kind `m` (R6). Where those
       postings are a model's guess or come from a rule that only proposes,
       the gate cannot put the row out of scope and only queues it
       ("possible FX leg", [§7][s7]); item 4 gives it `full` (C107).

     `fx_confirmation` offers what `full` offers (`a`, `s`, `x` and `?`;
     [§7][s7]: "The user may instead decline it"), except that `m` is legal
     only on the line of a candidate on that ground, the match [§7][s7]
     offers; `m` on any other line under the row aborts (R1; C97, C103,
     C104). The review record says which lines those are (`fx_offered`, R3);
     the parser never takes them from the file. Reading [§7][s7] per
     candidate here is this specification's decision, not something 0005
     states (*Open questions*, question 23);
  6. `no_chosen_match`, for every other row. It offers what `full` offers,
     except `m` (R1).

  So a rejected FX-held row is `evidence_only`, not `no_create`. The parser
  judges a file against the offer the review record holds, not against the
  row's state when the file is parsed. It never derives the offer from the
  file: not from a comment, and not from the account column.
- **Abort**: the parse fails as any parse error does under [0005 §12][s12]:
  exit 5, with the line number, and nothing from the file is recorded.
- Examples use synthetic names only. The six-character row IDs in them are
  illustrative (see *Scope*).

## Requirements

### R1. Candidate lines

**Which rows show them.** `review-file` MUST write candidate lines under each
of these rows, where the row has candidates
([0005 §12][s12]; [#32][i32], "a row the FX-leg gate holds back shows its gate
result. On a multi-currency source, and wherever a rule-excluded row has a
candidate, the row is shown for `m`"):

A row can fall under several of these cases. Its offer is always the first
that applies in *Conventions*, *Offer*, and the offer column gives it only
where no earlier offer applies. So an evidence-only row has `evidence_only`
and an orphaned row `orphan`, whichever case shows them. A no-create row has
a no-create offer (R6) also where a case whose column says `full` shows it:
a rule-excluded row with deferring settlement evidence is recorded with a
no-create offer, never with `full` (C77).

| Row | Offer | Source |
|---|---|---|
| An orphaned row | `orphan` | [§8.2][s82] |
| A row the trade screens queued, an automatic trade match not yet confirmed included | `full`; a no-create offer where it is a no-create row (R6) | [§18.1][s181] |
| A §7 FX confirmation (*Conventions*) | a no-create offer where it is a no-create row (R6): `no_create_multi` on a multi-currency source account, `no_create` on a single-currency one; else `full` on the row's own ground (C107), and `fx_confirmation` where its only ground is a candidate's (C97, C103) | [§7][s7], [§8.2][s82] |
| Any line of a multi-currency source account | `no_create_multi` where its disposition is `out_of_scope`, else `full` | [§7][s7] |
| A rule-excluded row of a single-currency source account with a match candidate or deferring evidence | `no_create` | [§7][s7] |
| Any other no-create row of a single-currency source account with a match candidate or deferring evidence | `no_create` | [§1][s1], [§7][s7] |
| A row with settlement evidence that defers a closing-balance assertion (R5) | `full`; a no-create offer where it is a no-create row (R6) | [§18.1][s181] |
| An evidence-only row (R5) | `evidence_only` | [§18.1][s181] |
| Any other row, not a no-create row, whose screens found an entry: an exact candidate, a candidate of a transfer's destination search, or an entry of §7's amount-independent transfer screen (C84, C87, C89) | `no_chosen_match` | [§7][s7], [§8.2][s82], [§10.3][s103], [§18.1][s181] |

The last row of the table makes it exhaustive: every entry a row's `shown`
holds is on a candidate line of that row (R3, *Every shown entry is on a
line*). A no-create row never falls under it: [§1][s1] shows one only where
a row above does (a line of a multi-currency source, a match candidate, or
evidence that defers an assertion).

`review-file` MUST write a `#` comment line directly above the row line of a
row with a no-create offer, which says no create is offered and gives the
gate result ([#32][i32]), and of a row with the offer `evidence_only`, which
says the row is rejected and shown for its evidence only. Its wording is free.
The comment informs the user; the parser takes the offer from the review
record (R3), never from the comment.

**Orphaned rows.** The decisions on a row whose review record holds the offer
`orphan` are R4's.

**One line per entry.** An entry MUST be shown at most once under a row,
whichever screens found it: the exact-match search of the source account, the
search of a transfer's destination account (R2), the settlement screen, or
§7's amount-independent transfer screen. Its kind is decided once, below,
and so is its searched account: the row's source account wherever a screen
found it there (the exact-match search, the settlement screen or §7's
amount-independent transfer screen), else the destination account a screen
found it in, and where the searches of several destination legs found it,
the first of those legs in the row's postings (R2, *An entry two
destination searches find*). Entries with equal review fingerprints share
one line (R2).

**Identity.** A candidate line is a line in the row format whose ID is the
row's ID, a dot, a kind letter and the first 12 hex digits of the candidate's
review fingerprint: `9de441.m3fa9c2e1b7d0`. Its ID and its posting lines'
IDs are parsed like every ID in the file, a copied line included
([§12][s12], *Parse by ID, never by position*; C94, C95). The kind letter
is:

- `m` for an entry that can be the row's match: it passes the row's match
  predicate in the row's source account, in the row's currency (claims are
  checked when the file is parsed). An entry of kind `m` is shown as kind `m`
  also where another screen found it as well;
- `e` for every other entry: one shown as evidence only (settlement evidence
  at another amount, an entry of the amount-independent transfer screen), or
  found only in a transfer's destination account (R2).

The kind describes the entry. Whether `m` may be marked on a line of kind
`m` is decided by the row's offer, and under `fx_confirmation` also by the
line's record (`m`, below).

[§8.2][s82] forms the ID of an orphaned row's candidate line from the entry's
**content hash**; this specification uses the **review fingerprint**. The two
are built from the same fields ([§8.2][s82]). Should the two ever differ, the
ID uses the review fingerprint (see *Open questions*).

**Fields.** The candidate line's columns MUST show:

| Column | Content |
|---|---|
| status | `-` as written by `review-file`, or `u` for an entry already judged unrelated (R5) |
| date | the entry's date |
| amount | the entry's net movement in the **searched account and currency**, with that currency; for settlement evidence with no movement in that currency, as below |
| account | the other account of the entry, or `(split)` (below) |
| description | the entry's narration |

The searched account is the one *One line per entry* gives: the row's source
account, or for R2's destination-only candidate a destination account. The
searched currency is the row's currency in the source account, and in a
destination account the currency its leg is searched in. The net movement is
the sum of the entry's postings in that account in that currency: an entry
that moves −115,20 EUR and +100,00 GBP in the account of a GBP row shows
`100,00 GBP` under it.

**Settlement evidence in another currency.** The exact-match search, the
destination search and §7's amount-independent transfer screen find an entry
through a movement in the searched account and currency ([0005 §4.4][s44],
[§7][s7]). The settlement screen does not: it holds every entry that moves the
settlement account in the window, at any amount and in any currency
([§18.1][s181], *The settlement screen*, which also says which entries it
leaves out). The amount column of an entry the settlement screen holds MUST
show:

- its net movement in the searched account **in the row's currency**, where it
  has one;
- otherwise, its net movement in the one other currency it moves that account
  in, with that currency;
- otherwise (it moves that account in several currencies, none of them the
  row's), `(split)`, with the posting lines below.

In the third case `(split)` stands in the amount column in place of the
amount **and** its currency: the line has no currency. Its postings are in
more than one currency, so its account column shows `(split)` too, and its
posting lines follow (below). For a EUR row on the multi-currency settlement
account `Aktiva:Broker:Devisenkonto`, with an entry in its window that moves
that account in GBP and in USD but not in EUR (C73):

```
7a8b9c                    ?   2026-08-10     -2,00 EUR   Ausgaben:Gebuehren           MUSTER ENTGELT
7a8b9c.e5d4c3b2a1f09      -   2026-08-09       (split)   (split)                      Umtausch Pfund Dollar
7a8b9c.e5d4c3b2a1f09.0    >                 -50,00 GBP   Aktiva:Broker:Devisenkonto
7a8b9c.e5d4c3b2a1f09.1    >                  63,00 USD   Aktiva:Broker:Devisenkonto
```

The read-only compare (below) treats `(split)` in the amount column as the
value of a stored `null` amount and currency (R3): the parser MUST abort where
a line whose record holds `null` shows anything else there, and where a line
whose record holds an amount shows `(split)` (C81). Its movements are
compared on its posting lines.

An entry with no movement in the searched account and currency is not a match
candidate. Where the settlement screen holds it, `review-file` MUST write it
as a line of kind `e`, never of kind `m`, and record it in `shown.settlement`
(R3). Where the settlement screen does not hold it, it is not a candidate of
the row, and `review-file` MUST NOT write a line for it.

Where the entry does not have exactly two postings, or its postings are in
more than one currency, the account column MUST show `(split)`, and every
posting of the entry MUST follow, in the entry's order, on a line in the form
of [§12][s12]'s split posting lines, with the ID `<candidate ID>.<n>` and `n`
counting from 0. The user so sees every movement ([§7][s7]).

**Read-only fields.** The status column is the only one the user edits on a
candidate line. The ID, date, amount, currency and account column, and each
posting line's ID, amount, currency and account, are read-only: the parser
MUST compare them with what the review record holds (R3), and MUST abort on a
difference. The description is not compared. The parser MUST also abort on:

- a candidate ID that the review record does not hold for that row;
- a mark other than `-`, `m` or `u`;
- a row line in the file without all of its candidate lines and their posting
  lines, or a candidate line without its row line.

**`m`.** `m` is legal only as the mark of a candidate line of kind `m`, on
exactly one line under a row whose offer allows it, and only when the row
carries no other decision: its row line is `?` and no candidate line under it
is marked `u`. [0005 §8.2][s82] and [§12][s12] allow `m` only under an
orphaned row, a row the trade screens of [§18.1][s181] queued, a [§7][s7] FX
confirmation and a line of a multi-currency source account. So `m` is
offered under `full`, under `orphan` (R4) and under the two no-create offers
(R6), and under `fx_confirmation` only on a line whose record holds
`fx_offered` `true` (*Conventions*, R3). It is not offered under
`evidence_only` (R5), nor under
`no_chosen_match`, which *Conventions* gives every other row. The parser MUST
abort on:

- `m` on a row line;
- `m` on a line of kind `e`;
- `m` under a row whose review record holds the offer `no_chosen_match`,
  whichever line it is on: for example under an ordinary row queued because
  two entries pass its match predicate ([§8.2][s82]: "Ambiguous or absent →
  queue. Never guess") (C88);
- `m` under a row whose review record holds the offer `fx_confirmation`, on
  a line whose `fx_offered` is `false` in that record: for example on a
  candidate that moves a single currency beside one that moves two (C104);
- two `m` under one row, or `m` together with `a`, `s`, `x` or `u` on the same
  row;
- two `m`, under different rows of one source account and currency, on entries
  with the same canonical identity ([#33][i33], "two `m` on one entry in one
  account and currency abort"; [§18.1][s181], which also takes into account the
  releases and replacements the same file makes);
- an `m` whose entry fails the chosen-match conditions of [§8.2][s82] and
  [§18.1][s181] when `decide` checks them under the writer lock (for example,
  the entry was edited since the review);
- an `m` that R4 does not allow on the row: another candidate under a rebound
  row, or a decision other than the recorded one on an `applied` row.

An accepted `m` is recorded on the row as `matched_entry` (the entry's
canonical identity), `match_source` (`rebound` for an orphaned row, with the
rest of [§8.2][s82]'s rebind; otherwise `chosen`) and status `approved` (for
an `unverified` row see R6), with the approval of R3. On a row whose match is
already recorded, R4 says what the same `m` seen again does.

**An automatic trade match.** On a row whose proposal is an automatic trade
match, `a` on the row line confirms that match ([§18.1][s181]), and
`match_source` stays `search`. The **create over the shown candidate** instead
is written as `a` on the row line **and** `u` on the proposed match's
candidate line. `decide` MUST then record a create, and clear `matched_entry`
and release its claim in the same staging transaction ([§18.1][s181]). That
`u` is part of the create and records nothing under `unrelated` (R5). Which
line was the proposed match is not yet in the review record, and recording
the create clears `matched_entry`, so what `a`, with or without that `u`,
means when the same saved file is read again (`decide`, then `apply --from`)
is R4's ([#199][i199]; *Open questions*).

The create takes **exactly one** `u`, the one on the proposed match's line.
The parser MUST abort on `a` with any other `u` on that row, beside that one
or instead of it. The create needs no further `u`: it is bound to every entry
shown, which ends the deferral ([§18.1][s181]).

On such a row with the offer `full`, `u` on the proposed match's line has this
one meaning. The proposed match can also be in the row's settlement evidence,
because the settlement screen holds every entry in the window at any amount
([§18.1][s181], *The settlement screen*). R5's judgement still does not apply
to that line:

- the parser MUST abort on `u` on the proposed match's line when the row line
  is `?`, `s` or `x`;
- `review-file` MUST write `-` on that line, whatever judgement (R5) is in
  force for its entries.

So a `u` the user sees on that line is always one the user typed, and `a`
next to it always means the create.

These rules about the proposed match's line apply under the offer `full`
only. A rejected row shown again has the offer `evidence_only`; there the line
of the formerly proposed match is a line like any other: `u` on it is R5's
judgement, with the row line `?` or `x`, and `review-file` writes `u` or `-`
there as R5 says for every line.

*Observable:* a row line `?` with `m` on one of its candidate lines records
`matched_entry` and `match_source`; the same `m` typed on the row line instead
exits 5 and records nothing.

### R2. Indistinguishable and destination-only candidates

**Indistinguishable candidates.** Entries under one row with equal review
fingerprints MUST be shown as **one** candidate line, never as several, with
their number on a `#` comment line directly above it. The wording of the
comment is free. The review record holds the number (R3).

An `m` on such a line MUST abort, also when the entries have different
canonical identities (for example an entry Autobook created from another
account's statement, which carries an `autobook-id`, and a hand-written copy
of it): the line does not name exactly one entry ([§8.2][s82],
[§18.1][s181]). The parser MUST NOT accept such an `m` because each identity
on its own resolves to exactly one entry. To match one of them, the user
first makes them differ, or removes the surplus one, in the ledger and takes
a new review. The decisions the row's offer allows otherwise stay available
and cover all of them: `a` creates over all where the offer is `full`,
`fx_confirmation` or `no_chosen_match`, and `u` judges all where R5 allows
it. Under an orphaned
row only `x` and `?` remain (R4).

**Destination-only candidates.** A candidate found by searching a transfer's
destination account, and by no screen of the row's source account (its
exact-match search, its settlement screen or §7's amount-independent transfer
screen there; [§10.3][s103], [§18.1][s181]), MUST be shown as a candidate
line of kind `e`, with a `#` comment line directly above it that names the
destination account (each one whose search found it, below). It cannot be
the row's match, because the match predicate searches the source account
([§8.2][s82]); `m` on it MUST abort. It is decided through the row: `a`,
where the offer is `full`, `fx_confirmation` or `no_chosen_match`, creates
over it (unless an
account the user typed over changes the row's searches: R3, *A destination
typed over*), and it is part of the approved set under the destination
account (each one, below; R3); `s` and `x` keep their meanings. `u` on it
MUST abort, because it is not a candidate of this line in the closing-balance
check ([§10.3][s103] step 7).

An entry that both searches find is shown once, under R1's rule: as kind `m`
where it passes the match predicate in the source account, else as kind `e`.
Its amount column shows its movement in the source account.

**An entry two destination searches find.** A row whose split has legs into
several of the user's own accounts searches the account of each leg
([0005 §4.4][s44]; [§10.3][s103] sums the postings to one account in one
currency into one leg). An entry that more than one of these searches finds,
and no screen of the source account, is still one destination-only line (R1):

- its searched account, and so its amount column, is the account of the first
  of those legs in the row's postings (the lowest posting number), with that
  leg's currency;
- its comment names every destination account whose search found it;
- `review-file` MUST record it in `shown.exact` under each of those accounts
  (R3), so `a`, where the offer allows it, creates over it in each.

Its posting lines show every movement of the entry, and its amount column is
compared like any other (R1; C89, C90).

**An entry that is also settlement evidence.** An entry that the destination
search finds and the settlement screen holds moves the row's settlement
account in the window, so it is a candidate of the row in the source account
and is **not** destination-only. The source account wins everywhere:

- `review-file` MUST show it once, as settlement evidence: as kind `m` where
  it passes the match predicate in the source account, else as kind `e`, and
  without the destination comment;
- its amount column shows its movement in the source account, by R1's rule
  for an entry the settlement screen holds, not its movement in the
  destination account;
- `review-file` MUST record it in `shown.settlement` under the source account
  and in `shown.exact` under each destination account whose search found it
  (R3), so `a`, where the offer is `full`, creates over it in all of them;
- `u` on it is R5's judgement on the row's settlement evidence, legal where R5
  allows it, and is recorded under `unrelated` under the source account
  (C83).

*Observable:* `m` on a line shown with "2 identical entries" exits 5; `a` on a
row with a destination-only candidate records that entry in the row's approved
set under the destination account; `u` on a line that is both the
destination search's candidate and settlement evidence is accepted and
recorded under `unrelated` under the settlement account.

### R3. The approved candidate set

The approved set is stored with the review, in the column
**`reviews.baselines`** ([0005 §11][s11]). `reviews.gate_results` keeps the
FX-gate results and is not changed by this requirement.

**Shape.** `baselines` MUST hold one JSON object, keyed by the proposal ID of
each listed row that shows candidate lines, has a screen baseline
([§18.1][s181], "One rule for every approval baseline"), or has an offer other
than `full` and `no_chosen_match` (the two differ only in `m`, which needs a
candidate line). An account is a list of its path components. An amount of
money is `amount_cents`, an integer. A posting amount that is not a whole
number of cents (units of a commodity in a hand-written entry) is held instead
as `units`, a decimal string exactly as the ledger states it. No amount is
ever a float.

```json
{
  "AB-01JZA1B2C3D4E5F6G7H8J9K0MN": {
    "offer": "full",
    "lines": [
      {
        "id": "m3fa9c2e1b7d0",
        "date": "2026-07-16",
        "amount_cents": -1850,
        "currency": "EUR",
        "account": ["Ausgaben", "Freizeit"],
        "postings": null,
        "fx_offered": false,
        "entries": [
          {
            "identity": "3fa9c2e1b7d04a6c8f12d5b9e07a3c41f6b8029d7e5a1c3f4b6d8e0a2c4f6b81",
            "fingerprint": "3fa9c2e1b7d04a6c8f12d5b9e07a3c41f6b8029d7e5a1c3f4b6d8e0a2c4f6b81",
            "count": 1
          }
        ]
      }
    ],
    "shown": {
      "exact": [
        {
          "account": ["Aktiva", "Bank", "Girokonto"],
          "entries": [
            {
              "identity": "3fa9c2e1b7d04a6c8f12d5b9e07a3c41f6b8029d7e5a1c3f4b6d8e0a2c4f6b81",
              "fingerprint": "3fa9c2e1b7d04a6c8f12d5b9e07a3c41f6b8029d7e5a1c3f4b6d8e0a2c4f6b81",
              "count": 1
            }
          ]
        }
      ],
      "transfer": [
        { "account": ["Aktiva", "Bank", "Girokonto"], "entries": [] }
      ]
    },
    "approved": null,
    "unrelated": null
  }
}
```

| Member | Content |
|---|---|
| `offer` | `full`, `fx_confirmation`, `no_chosen_match`, `orphan`, `no_create`, `no_create_multi` or `evidence_only` (*Conventions*), as `review-file` showed the row |
| `lines` | one object per candidate line: `id` (the part after the row ID and its dot), the read-only fields as shown (`amount_cents` and `currency` are the amount and currency the amount column shows, below), `postings` (for a `(split)` line a list of `account`, `currency` and `amount_cents` or `units`, and `account` on the line itself is `null`; otherwise `null`), `fx_offered` (a boolean, below) and `entries`, the entries the line stands for. An entry is in one line only (R1) |
| `shown` | the baselines the review showed, one member per screen that applies to the row: `exact` (exact-match candidates), `settlement` (settlement evidence), `transfer` (the amount-independent transfer screen). Each is a list with one object per searched account, whose `entries` is a multiset. An entry two screens found is in both |
| `approved` | `null`, or the approval `decide` recorded |
| `unrelated` | `null`, or the judgement of R5 |

**The amount of a line.** A line's `amount_cents` and `currency` are the
amount and currency its amount column shows (R1): the movement in the searched
currency, which in the source account is the row's currency, else the movement
in the one other currency. Where the amount column shows `(split)`, both are
`null`, and the movements per currency are in `postings`, as for any
`(split)` line. A shown amount that is not a whole number of cents is held,
like such a posting amount, as `units` in place of `amount_cents`. A line's
amount is a sum of postings, which the ledger does not state as one string,
so its `units` is the exact decimal sum of those postings' amounts, written
with as many decimal places as the summed amount that states the most, and
never in exponent form: postings of `0.125` and `0.0010` give `"0.1260"`
(C86). It is never computed through a float. R5's judgement binds to these
same stored lines.

**The match §7 offers.** A line's `fx_offered` is `true` where its entry is a
candidate [§7][s7] offers as the row's match on the candidate's ground
(*Conventions*, item 5): a line of kind `m` whose entry moves more than one
currency, or whose own postings the FX-leg gate would hold back. It is
`false` on every other line. `review-file` MUST write it on every line of
every row, whatever the offer, so the shape does not vary by offer. Only
under the offer `fx_confirmation` does it decide anything: `m` is legal there
only on a line where it is `true` (R1). The parser takes it from the review
record, never from the file (C103).

Each element of an `entries` list is a distinct pair of canonical `identity`
and review `fingerprint` with its `count`.

**Every shown entry is on a line.** Every pair of canonical identity and
review fingerprint in any list of a row's `shown` MUST be in the `entries` of
exactly one of the row's `lines`, with a `count` no smaller than that list
gives it, so the file shows every occurrence on a candidate line. Counts are
compared per list, never summed across lists: an occurrence two screens found
counts once in each list and once on its line. `review-file` MUST NOT record
in `shown` an entry, or an occurrence of one, that it writes no line for
(C84). `decide` MUST abort on `a` or `m` on a row whose review record breaks
this: a pair in `shown` that none of its `lines` holds (C85), or that its line
holds with a smaller `count` (C92; with the counts equal, C93 is accepted). An
approval binds only to the occurrences the file showed.

`review-file` MUST write `offer`, `lines` and `shown` when it records the
review, with `approved` and `unrelated` `null`. None of `offer`, `lines` and
`shown` changes afterwards.

**What `decide` stores.** When it records `a` or `m` for a row in this object,
`decide` MUST set the row's `approved` to
`{"decision": "create", "match": null}` for a create, or to
`{"decision": "match", "match": {"identity": …, "fingerprint": …}}` for a
match, with the identity and fingerprint the review showed. The **approved
candidate set** of the row is then this record's `shown`: what the user saw,
never recomputed from the ledger at `decide` time. It is the set `apply` later
checks against ([§18.1][s181]). At most one review record holds a non-null
`approved` for a row: `decide` MUST set it to `null` in every other record
when it records a new one, and wherever R4 or R6 ends an approval.

**A destination typed over.** This rule applies to a row whose review record
holds the offer `full`, `fx_confirmation` or `no_chosen_match`, the offers
under which `a`
creates. Under every other offer `a` aborts whatever the account column says,
typed over or not (R4, R5, R6; C51, C52).

The approved set is what the review searched and showed. Each search the
review ran in a destination account (R2) is fixed by that account, a currency
and the net movement it looks for: the row's postings to one of the user's
own accounts, summed per account and currency ([§10.3][s103]), so the
postings the review showed give the searches it ran. §7's
amount-independent transfer screen of a leg looks in the same account and
currency, so it can change only where these searches do. Where the user typed
over the row's account, or a destination posting of its split, so that the
saved postings give another set of these searches (a search in another
account or for another movement, one more, or one fewer), the row's
candidates change. `a` is then not an approval over that set, and the
approval is not carried forward ([0005 §18.1][s181], *One decision per row*).
The searches are compared, not the names of the accounts: exchanging the
accounts of two legs with different amounts names the same accounts but
changes both searches (C96). `decide` MUST leave the row's `approved` `null`
and keep the row queued with the edit, and the next review is proposed with
that destination and its candidates ([§7][s7], *A user's edit survives*).
This rule refuses no file: the file's other decisions are recorded (C91,
C96). The checks [§7][s7] and [§12][s12] make on an account typed over still
abort the parse where they fail. An edit between two accounts that are not
the user's own changes no search, and `a` is recorded as usual. What the file
does to an approval an earlier `decide` recorded for the row is R4's.

**Empty is not none.**

- A screen that ran and found nothing is present with `"entries": []`. It is
  an **empty set**: the approval is bound to there being nothing, so an entry
  that appears before apply is a difference.
- A screen that does not apply to the row has no member in `shown`. There is
  **no set** for it.
- A row without an approval has `"approved": null`. Nothing of its `shown` is
  approved.

*Observable:* `a` on a trade line proposed with no candidate records
`approved.decision` `create` beside `shown.exact` with `"entries": []`; the
same row saved as `?` leaves `approved` `null`.

### R4. Replacement and withdrawal

Specified in the next revision (#199).

### R5. The evidence-only "unrelated" decision

**Syntax.** The user marks `u` on each candidate line whose entry is unrelated
to the row. `u` is legal only:

- on a row that carries settlement evidence deferring a closing-balance
  assertion: on the lines whose entries are in its settlement evidence
  ([§18.1][s181]);
- on a row that cannot be created, a no-create row or an evidence-only row: on
  the lines of its exact candidates (kind `m`) ([§18.1][s181]);

and as part of R1's create over an automatic trade match. Anywhere else, it
MUST abort: always on an orphaned row ([§8.2][s82], R4), and, under the offer
`full`, on the proposed match's line of an automatic trade match unless the
row line is `a` (R1), even where that entry is also settlement evidence.

The row line of a row carrying `u` may be `?`, or `s` or `x` where the row's
offer allows them: both under `full` and `no_create_multi`, `x` only under
`evidence_only` (*Evidence-only rows*, below), and neither under `no_create`
(R6). A row with the offer `no_chosen_match` carries no `u`: it can be
created, and a row with settlement evidence is `full` (*Conventions*). `s`
and `x` keep their meanings and do not by themselves end a deferral
([§18.1][s181]). So on a row with the offer `full`, `x` or `s` together with
`u` on a line of its settlement evidence is accepted (C80); R1 bars it only on
the proposed match's line of an automatic trade match. `a` with `u` MUST
abort, except in R1's case.

**Evidence-only rows.** On a row the review record holds with the offer
`evidence_only`, the row line may be `?` or `x`, and both leave the row
`rejected`; its candidate lines may be `-` or `u`. `a` or `s` on its row line
and `m` on any of its lines MUST abort. This applies to a rejected no-create
row as well: its offer is `evidence_only`, not `no_create` (*Conventions*), so
the `m` that R6 allows on a no-create row aborts on it, and a rejected row is
never turned into a match. It applies only to a row recorded with that offer:
a row the review listed with the offer `full` or `no_chosen_match`, which an
earlier `decide` of the same file rejected, is decided under R4.

**Effect.** The decision records the entries judged unrelated, bound to the
fingerprints shown. It MUST NOT create anything, and by itself changes neither
the row's status, nor its `matched_entry` or claim: a rejected row stays
rejected. The judged entry stays evidence for duplicate screening
([§18.1][s181]).

**Where it is recorded.** In the member `unrelated` of the row's object in
**`reviews.baselines`** (R3): a list with one object per searched account, in
the shape of one screen of `shown`, holding the entries the judgement covers,
each with identity, fingerprint and count: those of the lines marked `u`, and
those it keeps from the judgement it replaces (*Keeping and replacing it*).

The judgement covers exactly that multiset: an entry added later, a changed
entry or a higher count is not covered, and defers the assertion again
([§10.3][s103] step 7).

**Keeping and replacing it.** `review-file` MUST write `u` on a candidate line
whose entries the judgement in force covers entirely and on which *Syntax*
allows `u` under the row's offer, with the row line `?`; it writes `-`
otherwise. So on the proposed match's line of an automatic trade match, under
the offer `full`, it always writes `-` (R1), and no `u` that `review-file`
writes makes the unedited file abort. Edited, it can: `a` on the row line
beside a `u` that `review-file` wrote aborts, as `a` with `u` does outside
R1's case (*Syntax*; C111), and the user's way out is to clear that `u`, or to
decide the row with `s` or `x` where its offer allows them; a create ends the
deferral anyway ([§18.1][s181]). Which lines allow `u` does not depend on the
judgement: evidence it covers still counts as evidence that defers an
assertion (E3 shows such lines with `u`). For a listed row, `decide` MUST
replace the judgement only for the entries on the row's **judgement lines**,
the candidate lines on which *Syntax* allows `u` as a judgement under the
row's offer: the judgement then covers an entry on a judgement line exactly
where its line is marked `u` in this file. The coverage of every entry on no
judgement line is kept unchanged, for example that of the proposed match of an
automatic trade match, whose line allows only the `u` of R1's create and on
which `review-file` always writes `-` (C108, C109). Where the row has at least
one judgement line, `decide` MUST record the resulting judgement as the row's
`unrelated` in the review record the file's header names (`null` where it
covers no entry: no judgement), and MUST set the row's `unrelated` to `null`
in every other review record (C99, C108). Where the row has no judgement line,
`decide` changes no review record's `unrelated` (C101).
A row the file omits keeps its judgement: R4's implicit withdrawal does not
apply to it. At most one review record holds a non-null `unrelated` for a
row. `propose` MUST set it to `null` when a later statement repeats the line
with a changed memo ([§18.1][s181]).

**A judgement the offer no longer shows.** A row's offer can change between
reviews while its line and the judged entries stay as they were: a corrected
rule returns a rule-excluded row to review as an ordinary row ([§7][s7]),
whose offer may be `no_chosen_match`. A change of offer alone never ends a
judgement:

- the judgement stays recorded, unchanged, and in force for the
  closing-balance check ([§10.3][s103] step 7);
- `review-file` does not show it on a line where the offer does not allow `u`
  (above), so it writes no mark the parser refuses, and the review saved
  unedited is accepted (C101);
- a listed row whose offer allows `u` on none of its candidate lines keeps its
  judgement, as a row the file omits does: the replacement (above) has no
  line to act on;
- a later review whose offer allows `u` on that line shows it again as `u`.

The cases C99 to C102 follow one judgement through such a change (E3).

*Observable:* a rejected row saved with `u` on its candidate line stays
`rejected`, and `reviews.baselines` holds that entry's identity, fingerprint
and count under `unrelated`.

### R6. `m`, `s`, `x`, `a` on `unverified`, FX-held and multi-currency rows

**`unverified` rows.** Specified in the next revision (#199).

**FX-held and other no-create rows.** A no-create row (*Conventions*: an
FX-held row, a rule-excluded row, or any other `out_of_scope` row the review
shows) offers **no create** ([§7][s7]: "create always barred").
Unless it is rejected or orphaned (then *Conventions* gives it the offer
`evidence_only` or `orphan`, and R5 or R4 decides it), `review-file` MUST
record it with a no-create offer (R3), whichever case of R1 shows it
(deferring settlement evidence included), `no_create_multi` where its source
account is multi-currency and `no_create` where it is single-currency, MUST
mark it as R1 says, and MUST NOT write `a` on it. The parser MUST abort on `a`
on a row whose review record holds a no-create offer, whatever the account
column says, typed over or not. Legal under both offers are `?` on the row
line, `m` on a candidate line of kind `m` (R1; it is always a chosen match,
[§7][s7]) and `u` as in R5.

**`s` and `x` on a no-create row** are legal **only if the row's source
account is multi-currency**. Under the offer `no_create_multi` the row line
may be `s` or `x`; under the offer `no_create` the parser MUST abort on both.
The parser takes the difference from the offer in the review record and never
derives it from the file. [0005 §1][s1] ("on a multi-currency source for `m`,
`s` or `x`") says where `s` and `x` are legal, and [§18.1][s181] ("`s` and `x`
keep their meanings (skip, reject) and do not end it") only what they do to a
deferral wherever they are legal, so the two do not contradict each other.

**Rows of a multi-currency source account.** Every line of such an account is
shown, and the user decides it with `m`, `a`, `s` or `x` ([§7][s7]). A line
whose disposition is `out_of_scope`, by the FX-leg gate or by a rule that
decides it, is a no-create row and has no `a` ([§7][s7]: "that disposition
only bars a create, as the FX gate does; `m`, `s` and `x` stay available").
Its candidates are shown claim-blind. The currency of a candidate is
**compared, never assumed**: a candidate is of kind `m` only if its movement
in the source account is in the row's currency with the row's amount, and an
equal number in another currency is not a match. Claims there are per account
**and** currency ([§8.2][s82]), so the `m` of a EUR row and the `m` of a GBP
row on one conversion entry are both accepted, while two `m` in the same
currency abort (R1). `a`, where the offer is `full`, is a create bound to
exactly the candidates shown, an empty set included (R3).

*Observable:* `a` on a no-create row exits 5 and records nothing; `x` on a row
with the offer `no_create` exits 5 and records nothing, while `x` on a row
with the offer `no_create_multi` records the rejection.

## Versioning and compatibility

While v1 is a draft it may change in place, and promises no compatibility
([ADR-0004][adr4]). Once it is stable, any change to the candidate-line
syntax, to the marks, to what a decision records, to the shape of
`reviews.baselines` or to when a parse aborts needs a new version.

A review file is short-lived and bound to the review record its header names,
so there is no old file to migrate: after a change, the user takes a new
review.

## Conformance

An implementation conforms when its tests cover every case below with the
stated outcome: [#32][i32]'s for what `review-file` writes and records,
[#194][i194]'s (a child of [#33][i33]) for what `decide` accepts and records.
All data is synthetic. Each example is its own ledger and staging: no entry
of one example is in another's. The match window is ±5 days
([§8.2][s82]); within an example, every entry a row's screens find is shown
under that row. The cases of R4 and of R6's `unverified` part, with
their example E4, come with the next revision ([#199][i199]); the gaps in the
numbering are theirs.

### E1. Candidate lines and `m`

An orphaned row on `Aktiva:Bank:Girokonto` with two candidates, and the two
legs of a conversion on the multi-currency source
`Aktiva:Bank:Waehrungskonto`, which the user booked by hand as one entry.

```
# autobook-review 01JZA1B2C3D4E5F6G7H8J9K0MN
4b7a10                    ?   2026-07-16    -18,50 EUR   (orphaned match)             ZETA MARKT
4b7a10.m3fa9c2e1b7d0      m   2026-07-16    -18,50 EUR   Ausgaben:Freizeit            Zeta Markt
4b7a10.m71d2e05c9a4b      -   2026-07-17    -18,50 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
8c01d2                    ?   2026-07-20   -115,20 EUR   (none)                       UMTAUSCH
8c01d2.m5e0b77c4a912      m   2026-07-20   -115,20 EUR   (split)                      Umtausch
8c01d2.m5e0b77c4a912.0    >                -115,20 EUR   Aktiva:Bank:Waehrungskonto
8c01d2.m5e0b77c4a912.1    >                 100,00 GBP   Aktiva:Bank:Waehrungskonto
e93f05                    ?   2026-07-20    100,00 GBP   (none)                       UMTAUSCH
e93f05.m5e0b77c4a912      m   2026-07-20    100,00 GBP   (split)                      Umtausch
e93f05.m5e0b77c4a912.0    >                -115,20 EUR   Aktiva:Bank:Waehrungskonto
e93f05.m5e0b77c4a912.1    >                 100,00 GBP   Aktiva:Bank:Waehrungskonto
```

Two rows of one account and currency that see the same entry, both marked:

```
# autobook-review 01JZB2C3D4E5F6G7H8J9K0MNPQ
1a2b3c                    ?   2026-07-21    -42,90 EUR   (orphaned match)             MUSTERMARKT
1a2b3c.m9a1c04e8b2f7      m   2026-07-21    -42,90 EUR   Ausgaben:Lebensmittel        Mustermarkt
4d5e6f                    ?   2026-07-22    -42,90 EUR   (orphaned match)             MUSTERMARKT
4d5e6f.m9a1c04e8b2f7      m   2026-07-21    -42,90 EUR   Ausgaben:Lebensmittel        Mustermarkt
```

An ordinary row on `Aktiva:Bank:Haushaltskonto`, a single-currency account
that is not a settlement account and holds no orphaned claim. Two
hand-written entries of −12,00 EUR lie in its match window, so it is queued
([§8.2][s82]: "Ambiguous or absent → queue. Never guess"). It is none of the
rows on which `m` is legal (R1), so the review record holds the offer
`no_chosen_match`:

```
# autobook-review 01JZB3C4D5E6F7G8H9J0K1MNPQ
6a7b8c                    ?   2026-07-23    -12,00 EUR   Ausgaben:Lebensmittel        MUSTERMARKT
6a7b8c.m2d4f6a8c0e13      -   2026-07-22    -12,00 EUR   Ausgaben:Lebensmittel        Mustermarkt
6a7b8c.m8b0d2f4a6c35      -   2026-07-24    -12,00 EUR   Ausgaben:Freizeit            Zeta Markt
```

### E2. Indistinguishable and destination-only candidates

The first two rows are on the settlement account `Aktiva:Broker:Verrechnung`:
a trade line with two identical hand-written entries (equal review
fingerprints and, having no `autobook-id`, equal canonical identities), and a
transfer to `Aktiva:Bank:Girokonto`, queued for a fee entry in its window
(settlement evidence), whose only exact candidate is in the destination
account. The third row, `b1c2d3`, is another transfer from
`Aktiva:Broker:Verrechnung` to `Aktiva:Bank:Girokonto`. The user booked it by
hand as one entry together with a fee: −203,00 EUR from the settlement
account, +200,00 EUR to `Aktiva:Bank:Girokonto` and +3,00 EUR to
`Ausgaben:Gebuehren`. The exact search of the source misses that entry
(−203,00 is not −200,00), the destination search finds it, and the
settlement screen holds it, so it is both (R2, *An entry that is also
settlement evidence*). The fourth row, `c5d6e7`, is a transfer from the
multi-currency source `Aktiva:Bank:Waehrungskonto` to
`Aktiva:Bank:Girokonto`, three weeks after `6f2e88`, so neither row's
destination search reaches the other's entries. A deciding rule books it into
`Aktiva:Bank:Girokonto`, and a transfer that touches a multi-currency
account is `out_of_scope` in v1 ([§7][s7]), so the FX-leg gate holds the
rule's postings back: `c5d6e7` is rule-excluded, a no-create row, with the
offer `no_create_multi` (R6). It faces two
entries with the same content, so equal review fingerprints, but
**different canonical identities**. Autobook created the first one from the
matching line of the `Aktiva:Bank:Girokonto` statement, so it carries an
`autobook-id` and is claimed for `Aktiva:Bank:Girokonto` only. It was
created and applied before any statement of `Aktiva:Bank:Waehrungskonto`
carrying a second currency was admitted to staging, when the gate did not
yet hold the transfer back; an applied row is history, and [§7][s7] lets
`c5d6e7` still resolve "by matching an entry that exists", the entry
Autobook created for its first side included. The user
booked the second one by hand, so its identity is its content hash. Neither
is claimed for `Aktiva:Bank:Waehrungskonto` in EUR. The last row, `e7f8a9`,
three weeks after `c5d6e7`, is a line of `Aktiva:Bank:Girokonto`, a
single-currency account that is not a settlement account, which a rule
splits into two transfers to the user's own accounts: +60,00 EUR to
`Aktiva:Bank:Tagesgeld` and +40,00 EUR to `Aktiva:Bank:Bausparkonto`. The
user booked both from cash by hand, as one entry: −100,00 EUR from
`Aktiva:Bargeld`, +60,00 and +40,00 EUR to the two accounts. Both
destination searches find that entry, and no screen of
`Aktiva:Bank:Girokonto` does (R2, *An entry two destination searches
find*). It is none of the rows on which `m` is legal, so its offer is
`no_chosen_match` (R1).

```
# autobook-review 01JZC3D4E5F6G7H8J9K0MNPQRS
a07c31                    ?   2026-07-22   -250,00 EUR   Aktiva:Broker:Clearing       KAUF MUSTER ETF
#   2 identical entries
a07c31.mb44d0e91f2a6      -   2026-07-22   -250,00 EUR   Aktiva:Broker:Clearing       Kauf Muster ETF
6f2e88                    ?   2026-07-30   -200,00 EUR   Aktiva:Bank:Girokonto        UEBERTRAG
6f2e88.e40d6b1f8c357      -   2026-07-29     -3,00 EUR   Ausgaben:Gebuehren           Entgelt
#   only in Aktiva:Bank:Girokonto
6f2e88.e17c3a9d05b28      -   2026-07-30    200,00 EUR   Aktiva:Bargeld               Einzahlung
b1c2d3                    ?   2026-08-12   -200,00 EUR   Aktiva:Bank:Girokonto        UEBERTRAG
b1c2d3.e6c1d8a4f2b97      -   2026-08-12   -203,00 EUR   (split)                      Uebertrag mit Entgelt
b1c2d3.e6c1d8a4f2b97.0    >                -203,00 EUR   Aktiva:Broker:Verrechnung
b1c2d3.e6c1d8a4f2b97.1    >                 200,00 EUR   Aktiva:Bank:Girokonto
b1c2d3.e6c1d8a4f2b97.2    >                   3,00 EUR   Ausgaben:Gebuehren
#   transfer touches a multi-currency account: no create
c5d6e7                    ?   2026-08-20   -200,00 EUR   Aktiva:Bank:Girokonto        UEBERTRAG
#   2 identical entries
c5d6e7.m6a3f9e2d8c14      -   2026-08-20   -200,00 EUR   Aktiva:Bank:Girokonto        Uebertrag
e7f8a9                    ?   2026-09-10   -100,00 EUR   (split)                      SPARPLAN
e7f8a9.0                  >                -100,00 EUR   Aktiva:Bank:Girokonto
e7f8a9.1                  >                  60,00 EUR   Aktiva:Bank:Tagesgeld
e7f8a9.2                  >                  40,00 EUR   Aktiva:Bank:Bausparkonto
#   only in Aktiva:Bank:Tagesgeld and Aktiva:Bank:Bausparkonto
e7f8a9.e1f3a5c7e9b02      -   2026-09-09     60,00 EUR   (split)                      Einzahlung Sparen
e7f8a9.e1f3a5c7e9b02.0    >                -100,00 EUR   Aktiva:Bargeld
e7f8a9.e1f3a5c7e9b02.1    >                  60,00 EUR   Aktiva:Bank:Tagesgeld
e7f8a9.e1f3a5c7e9b02.2    >                  40,00 EUR   Aktiva:Bank:Bausparkonto
```

### E3. "Unrelated"

A rejected fee line, shown again for its evidence alone (offer
`evidence_only`), facing a hand-booked combined entry on its settlement
account; an FX-held row, `77b3c5`, a line of `Aktiva:Bank:Girokonto`, a
single-currency source account, so its offer is `no_create`, not
`no_create_multi` (an FX leg into a GBP account), with an unrelated
same-amount entry; and `3e4f5a`, an FX-held row on
`Aktiva:Zweitbroker:Verrechnung`, the single-currency settlement account of a
second broker. The user rejected it with `x` in an earlier review while it
was shown with the offer `full` (the settlement screen had queued it, R1),
before the FX-leg gate held it back. It is shown again because a same-amount
exact candidate defers a closing balance. It is both FX-held and rejected,
and *Conventions* gives it the offer `evidence_only`. Its settlement account
is not `d41e90`'s, so neither row's settlement screen holds the other's
entry.

```
# autobook-review 01JZD4E5F6G7H8J9K0MNPQRSTV
#   rejected; shown for its evidence only
d41e90                    ?   2026-07-25     -5,00 EUR   Ausgaben:Gebuehren           MUSTER ENTGELT
d41e90.e2b9f4c6a1d83      u   2026-07-24   -105,00 EUR   (split)                      Kauf mit Entgelt
d41e90.e2b9f4c6a1d83.0    >                -105,00 EUR   Aktiva:Broker:Verrechnung
d41e90.e2b9f4c6a1d83.1    >                 100,00 EUR   Aktiva:Broker:Clearing
d41e90.e2b9f4c6a1d83.2    >                   5,00 EUR   Ausgaben:Gebuehren
#   FX leg held back by the FX-leg gate: no create
77b3c5                    ?   2026-07-26    -50,00 EUR   Aktiva:Bank:Pfundkonto       UEBERWEISUNG
77b3c5.mc8d21a6f40e9      u   2026-07-27    -50,00 EUR   Ausgaben:Freizeit            Zeta Markt
#   rejected; shown for its evidence only
3e4f5a                    ?   2026-07-28    -70,00 EUR   Aktiva:Bank:Pfundkonto       UEBERWEISUNG
3e4f5a.m0f5c8b3e6a27      -   2026-07-28    -70,00 EUR   Ausgaben:Lebensmittel        Mustermarkt
```

Two later reviews of the same ledger show a fourth row, `6d7e8f`, a line of
−40,00 EUR on `Aktiva:Bank:Girokonto` dated 2026-08-20, outside the match
windows of the first file's rows. A deciding rule books it into
`Aktiva:Bank:Pfundkonto`, so the FX-leg gate holds the rule's postings back:
it is rule-excluded, and its offer is `no_create`. Two hand-written entries
of −40,00 EUR lie in its match window, both exact candidates and neither
settlement evidence. As `review-file` writes the first of these reviews:

```
# autobook-review 01JZD5E6F7G8H9J0K1M2N3PQRS
#   out of scope (rule's postings: FX leg): no create
6d7e8f                    ?   2026-08-20    -40,00 EUR   Aktiva:Bank:Pfundkonto       UEBERWEISUNG
6d7e8f.m6e8a0c2d4f17      -   2026-08-19    -40,00 EUR   Ausgaben:Lebensmittel        Mustermarkt
6d7e8f.m9c1e3a5b7d28      -   2026-08-21    -40,00 EUR   Ausgaben:Freizeit            Zeta Markt
```

The user saves it with `u` on `6d7e8f.m6e8a0c2d4f17` (C99). Then the user
corrects the rule, which now books the line into `Ausgaben:Haushalt`; the
memo and both entries stay as they were. The next `propose` classifies the
row again, the gate no longer holds it back ([§7][s7]), and its two exact
candidates queue it ([§8.2][s82]). It is none of the rows on which `m` is
legal, so its offer is `no_chosen_match`, which allows no `u` (R5). The
judgement stays in force, and the next review does not show it (R5, *A
judgement the offer no longer shows*):

```
# autobook-review 01JZD6F7G8H9J0K1M2N3P4QRST
6d7e8f                    ?   2026-08-20    -40,00 EUR   Ausgaben:Haushalt            UEBERWEISUNG
6d7e8f.m6e8a0c2d4f17      -   2026-08-19    -40,00 EUR   Ausgaben:Lebensmittel        Mustermarkt
6d7e8f.m9c1e3a5b7d28      -   2026-08-21    -40,00 EUR   Ausgaben:Freizeit            Zeta Markt
```

### E5. Rows that offer no create

A row on `Aktiva:Bank:Girokonto`, a single-currency source, that a deciding
rule put `out_of_scope` (the rule books it into `Aktiva:Bank:Pfundkonto`, a
GBP account, so the FX-leg gate holds the rule's postings back), shown because
the user's own booking of the transfer is a match candidate; and two lines of
the multi-currency source
`Aktiva:Bank:Waehrungskonto`, the first put `out_of_scope` by a deciding rule,
the second an ordinary line with no candidate. The last row, `9d0e1f`, is on
the settlement account `Aktiva:Broker:Verrechnung`, also a single-currency
source, and is rule-excluded the same way. It is shown because a fee entry in
its match window is settlement evidence that defers the account's EUR closing
balance; it has no match candidate. The review record holds the offer
`no_create` for `2c3d4e` and `9d0e1f`, `no_create_multi` for `5f6a7b` and
`full` for `8b9c0d`. As `review-file` writes it:

```
# autobook-review 01JZF6G7H8J9K0MNPQRSTVWXYZ
#   out of scope (rule's postings: FX leg): no create
2c3d4e                    ?   2026-08-03    -80,00 EUR   Aktiva:Bank:Pfundkonto       UEBERWEISUNG
2c3d4e.md07e2b5a1c96      -   2026-08-03    -80,00 EUR   (split)                      Uebertrag Pfund
2c3d4e.md07e2b5a1c96.0    >                 -80,00 EUR   Aktiva:Bank:Girokonto
2c3d4e.md07e2b5a1c96.1    >                  68,40 GBP   Aktiva:Bank:Pfundkonto
#   out of scope (rule's postings: FX leg): no create
5f6a7b                    ?   2026-08-04    -60,00 EUR   Aktiva:Bank:Pfundkonto       UMTAUSCH
8b9c0d                    ?   2026-08-05    -25,00 EUR   Ausgaben:Lebensmittel        MUSTERMARKT
#   out of scope (rule's postings: FX leg): no create
9d0e1f                    ?   2026-08-06    -30,00 EUR   Aktiva:Bank:Pfundkonto       UEBERTRAG PFUND
9d0e1f.e3c7a1f9b5d20      -   2026-08-05     -1,50 EUR   Ausgaben:Gebuehren           Entgelt
```

For contrast, a row that offers a create. A later review of the same ledger
shows `3a4b5c`, a line of −80,00 EUR on `Aktiva:Bank:Girokonto` like
`2c3d4e`, dated 2026-08-24, outside the match windows of the first file's
rows. No rule decides it, and no destination is proposed for it, so it shows
`(none)` ([§8.1][s81]); it is not `out_of_scope`. Its sole exact candidate is
the user's own booking of a conversion, with exactly two postings, −80,00 EUR
from `Aktiva:Bank:Girokonto` and `68,40 GBP @@ 80,00 EUR` to
`Aktiva:Bank:Pfundkonto`, balanced by that total price. That
candidate moves two currencies, so the row is a §7 FX confirmation
on the candidate's ground alone (*Conventions*), and its offer is
`fx_confirmation`, where `2c3d4e`'s is `no_create`:

```
# autobook-review 01JZF7G8H9J0K1M2N3P4QRSTVW
3a4b5c                    ?   2026-08-24    -80,00 EUR   (none)                       UEBERWEISUNG
3a4b5c.m4e6a8c0b2d57      -   2026-08-24    -80,00 EUR   (split)                      Uebertrag Pfund
3a4b5c.m4e6a8c0b2d57.0    >                 -80,00 EUR   Aktiva:Bank:Girokonto
3a4b5c.m4e6a8c0b2d57.1    >                  68,40 GBP   Aktiva:Bank:Pfundkonto
```

### Cases

"Exit 5" always means that nothing from the file is recorded.

| Case | Req. | Input | Outcome |
|---|---|---|---|
| C1 | R1 | E1, first file | `4b7a10`: `match_source` `rebound`, `approved`. `8c01d2`, `e93f05`: `match_source` `chosen`, `approved`, each with the entry's identity as `matched_entry` |
| C2 | R1 | E1, second file: two `m` on one entry in one account and currency | exit 5 |
| C3 | R1 | `m` typed on the row line `4b7a10`, its candidate lines left `-` | exit 5 |
| C4 | R1 | E1, first file, with the line `4b7a10.m000000000000  -  2026-07-16  -18,50 EUR  Ausgaben:Freizeit  Zeta Markt` added under `4b7a10`, every original line kept (an unknown candidate ID) | exit 5 |
| C5 | R1 | the amount, date, currency or account of a candidate line edited, for example `e93f05.m5e0b77c4a912` showing `-115,20 EUR` | exit 5 |
| C6 | R1 | an automatic trade match saved `a`, candidate line `-` | a match, `match_source` `search` |
| C7 | R1 | the same with `u` on the proposed candidate line | a create; `matched_entry` cleared |
| C8 | R1 | an automatic trade match whose proposed match is also in the row's settlement evidence, saved `s` (and again saved `x`) with `u` on the proposed match's line | exit 5 both times: that `u` means only the create |
| C9 | R1 | a row proposed as an automatic trade match whose proposed match's entry a judgement in force (R5) covers | `review-file` writes `-` on the proposed match's line; that file saved with `a` on the row records a match, `match_source` `search`, not a create |
| C10 | R1 | an entry of a row's source account at the row's amount that both the exact-match search and §7's amount-independent transfer screen find | `review-file` writes one line, of kind `m`; `lines` holds the entry once, `shown` in both screens |
| C11 | R1 | E1: what `review-file` writes for `e93f05.m5e0b77c4a912` | the amount column shows `100,00 GBP`, the movement in the row's currency |
| C12 | R1 | E1: what `review-file` records for `4b7a10` | offer `orphan` |
| C15 | R5 | E1, first file, with `x` on `4b7a10`, `4b7a10.m3fa9c2e1b7d0` `-` and `4b7a10.m71d2e05c9a4b` `u` | exit 5: no `u` on an orphaned row |
| C16 | R2 | two entries with one review fingerprint under a row | `review-file` writes one candidate line, with the number 2 |
| C17 | R2 | E2 with `m` on `a07c31.mb44d0e91f2a6` | exit 5 |
| C18 | R2 | E2: what `review-file` writes and records for `c5d6e7` | offer `no_create_multi`, with the no-create comment directly above its row line; one candidate line, with the number 2; its `entries` holds two elements, each with `count` 1, with one fingerprint and two different identities |
| C19 | R2 | E2 with `m` on `c5d6e7.m6a3f9e2d8c14` (equal fingerprints, different canonical identities, each identity resolving to exactly one entry, neither claimed for the source account and currency). The offer `no_create_multi` allows `m` on a line of kind `m` (R6), so only R2 can make it abort | exit 5: the line does not name exactly one entry (R2) |
| C20 | R2 | E2 with `m` on the destination-only `6f2e88.e17c3a9d05b28` | exit 5 |
| C21 | R2 | E2 with `a` on `6f2e88`, its candidate lines `-` | approved create; the destination-only entry is in `shown.exact` under `Aktiva:Bank:Girokonto` |
| C22 | R3 | `a` on a trade line proposed with no candidate | empty set: `approved.decision` `create`, `shown.exact` present with `"entries": []` |
| C23 | R3 | the same row saved `?` | none: `approved` is `null` |
| C35 | R5 | E3, `u` on the evidence-only row `d41e90` | stays `rejected`; the entry recorded under `unrelated` |
| C36 | R5 | E3, `u` on the FX-held row `77b3c5` | status unchanged, nothing created; the entry recorded under `unrelated` |
| C37 | R5 | E3 with `a` on `d41e90` and its candidate line `-` | exit 5 |
| C38 | R5 | E3 with `s` on `d41e90` and its candidate line `-` | exit 5 |
| C39 | R5 | after C35, an identical second copy of the judged entry appears | the next review shows one line for both, marked `-`: the judgement covers a count of 1 |
| C40 | R5 | E3: what `review-file` records for `3e4f5a`, rejected and FX-held | offer `evidence_only`, not `no_create`; the evidence-only comment above it |
| C41 | R5 | E3 with `m` on `3e4f5a.m0f5c8b3e6a27` | exit 5: a rejected row never becomes a match |
| C42 | R5 | E3 with `s` on `3e4f5a` | exit 5 |
| C43 | R5 | E3 with `u` on `3e4f5a.m0f5c8b3e6a27` | stays `rejected`, nothing created; the entry recorded under `unrelated` |
| C49 | R6 | what `review-file` writes for `77b3c5`, `2c3d4e` (rule-excluded) and `5f6a7b` | never `a`, a no-create comment above each; offer `no_create` for `77b3c5` and `2c3d4e`, `no_create_multi` for `5f6a7b` |
| C50 | R6 | E3 with `a` on `77b3c5` and its candidate line `-` | exit 5 |
| C51 | R6 | E5 with `a` on `2c3d4e` (rule-excluded) and its account typed over to `Ausgaben:Freizeit`, the other rows `?` | exit 5 |
| C52 | R6 | E5 with `a` on `5f6a7b` (multi-currency, `out_of_scope`) and its account typed over to `Ausgaben:Lebensmittel`, the other rows `?` | exit 5 |
| C53 | R6 | E5 with `a` on `8b9c0d` (multi-currency, ordinary), the other rows `?` | approved create bound to the candidates shown, here the empty set |
| C54 | R6 | E5 with `m` on `2c3d4e.md07e2b5a1c96` | a chosen match: `matched_entry` that entry, `match_source` `chosen`, `approved`; nothing created |
| C55 | R6 | E1, first file: the EUR and the GBP row both `m` on one entry | both recorded |
| C56 | R6 | E5 with `x` on `2c3d4e`, the other rows `?` | exit 5: a no-create row of a single-currency source takes no `x` |
| C57 | R6 | E5 with `s` on `2c3d4e`, the other rows `?` | exit 5 |
| C58 | R6 | E5 with `x` on `5f6a7b`, a no-create line of `Aktiva:Bank:Waehrungskonto`, the other rows `?` | accepted: `5f6a7b` `rejected`; nothing created |
| C59 | R6 | E5 with `s` on `5f6a7b`, the other rows `?` | accepted: `5f6a7b` `skipped`; nothing created |
| C60 | R6 | E5 with the comment line above `2c3d4e` deleted and `x` on `2c3d4e`, the other rows `?` | exit 5: the offer comes from the review record, not from the comment |
| C61 | R1 | what `review-file` records for a row with an orphaned claim that the FX-leg gate also holds back | offer `orphan`, not a no-create offer |
| C62 | R1 | E5: what `review-file` records for `8b9c0d` | offer `full` |
| C63 | R1 | E1 and E2: the IDs `review-file` writes for the entry under `4b7a10` whose review fingerprint begins `3fa9c2e1b7d0`, and for the destination-only entry under `6f2e88` whose fingerprint begins `17c3a9d05b28` | `4b7a10.m3fa9c2e1b7d0` and `6f2e88.e17c3a9d05b28`: row ID, dot, kind letter, first 12 hex digits of the review fingerprint |
| C64 | R1 | E1: what `review-file` writes for `8c01d2.m5e0b77c4a912` | `(split)` in the account column, then every posting of the entry in its order, as `.0` and `.1` |
| C65 | R1 | E1, first file, with the description of `4b7a10.m3fa9c2e1b7d0` edited | accepted, recorded as in C1: the description is not compared |
| C66 | R1 | E1, first file, with the amount of the posting line `8c01d2.m5e0b77c4a912.1` edited | exit 5 |
| C67 | R1 | an automatic trade match whose proposed match and one other entry are both in the row's settlement evidence, saved `a` with `u` on the proposed match's line and `u` on the other entry's line | exit 5: the create takes exactly one `u` |
| C68 | R1 | the same row saved `a` with `u` on the other entry's line only | exit 5 |
| C69 | R5 | a row proposed as an automatic trade match and then rejected (`x`), shown again with the offer `evidence_only`, saved `?` with `u` on the formerly proposed match's line | exit 0: the judgement is recorded under `unrelated`; the row stays `rejected`; nothing is created and no match is restored |
| C70 | R1 | a EUR row on a multi-currency settlement account, with an entry in its window that moves that account only in GBP: what `review-file` writes and records | a line of kind `e` with its amount in GBP; the entry is in `shown.settlement` |
| C71 | R1 | that file with `m` on the GBP line | exit 5 |
| C72 | R3 | the same review: the line of the GBP entry in the record `review-file` writes | `lines` holds it with `currency` `GBP` and its GBP movement as `amount_cents` |
| C73 | R3 | R1's example: the EUR row `7a8b9c` on a multi-currency settlement account, with an entry in its window that moves that account in GBP and in USD but not in EUR | `review-file` writes `7a8b9c.e5d4c3b2a1f09` as in R1's example: `(split)` in the amount column with no currency, `(split)` in the account column, posting lines `.0` and `.1`; in `lines`, `amount_cents` and `currency` are `null` and `postings` holds every posting |
| C74 | R3 | E2: what `review-file` records for `a07c31` | one object with `offer`, `lines` and `shown`, and with `approved` and `unrelated` `null` |
| C75 | R3 | E5: what `review-file` records for `8b9c0d`, which has no candidate and whose account is not a settlement account | `shown.exact` is present with `"entries": []`; `shown` has no `settlement` member |
| C76 | R3 | what `review-file` records for a candidate with a posting of `0.125` units of a commodity | that posting holds `units` `"0.125"`, a string; no amount in the record is a float |
| C77 | R1 | E5: what `review-file` records for `9d0e1f`, rule-excluded on a single-currency source and shown for deferring settlement evidence | offer `no_create`, not `full`; the no-create comment above it; its fee entry in `shown.settlement` |
| C78 | R6 | E5 with `a` on `9d0e1f`, the other rows `?` | exit 5 |
| C79 | R5 | E5 with `u` on `9d0e1f.e3c7a1f9b5d20`, the row line `?`, the other rows `?` | accepted: the entry recorded under `unrelated`; the row's status unchanged; nothing created |
| C80 | R5 | E2 with `x` on `6f2e88` (offer `full`) and `u` on its settlement-evidence line `6f2e88.e40d6b1f8c357`, the other lines `-` (and again with `s` in place of `x`) | accepted both times: `6f2e88` `rejected` (`skipped`), the entry recorded under `unrelated`; nothing created |
| C81 | R1 | R1's example with `-50,00 GBP` typed into the amount column of `7a8b9c.e5d4c3b2a1f09` in place of `(split)` | exit 5: `(split)` stands for the stored `null` amount and currency |
| C82 | R2 | E2: what `review-file` writes and records for `b1c2d3`, whose entry the destination search finds and the settlement screen holds | one line, `b1c2d3.e6c1d8a4f2b97`, of kind `e`, with no destination comment; its amount column shows `-203,00 EUR`, the movement in `Aktiva:Broker:Verrechnung`, then `(split)` and the three posting lines; offer `full`; the entry is in `shown.settlement` under `Aktiva:Broker:Verrechnung` and in `shown.exact` under `Aktiva:Bank:Girokonto` |
| C83 | R2 | E2 with `u` on `b1c2d3.e6c1d8a4f2b97`, the row line `?`, the other rows `?` | accepted: the entry is recorded under `unrelated` under `Aktiva:Broker:Verrechnung`; the row's status is unchanged; nothing is created |
| C84 | R1 | a row `f1a2b3` on `Aktiva:Bank:Girokonto`, +98,00 EUR, memo `UEBERTRAG`, queued "transfer amounts disagree" because an entry Autobook created from a line of `Aktiva:Bank:Tagesgeld` posts +105,00 EUR to `Aktiva:Bank:Girokonto` in its window, and no other case of R1's table applies: what `review-file` writes and records | offer `no_chosen_match`; a candidate line `f1a2b3.e` plus 12 hex digits of kind `e`, showing `105,00 EUR` and `Aktiva:Bank:Tagesgeld`; `lines` holds the entry, and `shown.transfer` holds it under `Aktiva:Bank:Girokonto` |
| C85 | R3 | a nonconforming review record for that row whose `shown.transfer` holds the entry while its `lines` is empty, and a file with the row line `a` and no candidate line | exit 5: an approval binds only to entries the file showed |
| C86 | R3 | what `review-file` records for an evidence line whose entry moves the searched account by `0.125` and `0.0010` units | the line holds `units` `"0.1260"`, a string, in place of `amount_cents` |
| C87 | R1 | E1, third file: what `review-file` writes and records for `6a7b8c`, an ordinary row with two exact candidates | two candidate lines of kind `m`; offer `no_chosen_match` |
| C88 | R1 | E1, third file, with `m` on `6a7b8c.m2d4f6a8c0e13`, the row line `?` | exit 5: `m` is not offered on the row |
| C89 | R2 | E2: what `review-file` writes and records for `e7f8a9`, whose entry the searches of both its destination legs find | one candidate line, `e7f8a9.e1f3a5c7e9b02`, of kind `e`, under one comment that names both destination accounts; its amount column shows `60,00 EUR`, the movement in `Aktiva:Bank:Tagesgeld`, whose leg is posting `.1`; then `(split)` and the entry's three posting lines; offer `no_chosen_match`; `lines` holds the entry once, with `amount_cents` 6000, `currency` `EUR`, `account` `null` and its three postings; `shown.exact` holds it under `Aktiva:Bank:Tagesgeld` and under `Aktiva:Bank:Bausparkonto`, and holds `Aktiva:Bank:Girokonto` with `"entries": []` |
| C90 | R2 | E2 with `a` on `e7f8a9`, the other rows `?`; then that file with `40,00 EUR` in the amount column of `e7f8a9.e1f3a5c7e9b02` | the first: approved create, bound to `shown`, which holds the entry under both destination accounts; the second: exit 5 |
| C91 | R3 | E2 with `a` on `6f2e88` and its account typed over from `Aktiva:Bank:Girokonto` to `Aktiva:Bank:Tagesgeld`, an EUR account of the user's, open on the row's date, that the review did not search for that row, its candidate lines `-`, the other rows `?` | accepted: `6f2e88`'s `approved` stays `null`, and the row stays queued with `Aktiva:Bank:Tagesgeld` kept for the next review; nothing created (C21 is the same file without the edit) |
| C92 | R3 | a nonconforming review record for C84's row `f1a2b3` whose `shown.transfer` holds the entry with `count` 2 while its line holds it with `count` 1, and the file `review-file` wrote for C84 (one candidate line, no count comment) saved with `a`, the candidate line kept | exit 5: the approval would bind to an occurrence the file did not show |
| C93 | R3 | the same with the `count` in `shown.transfer` reduced to 1, as `review-file` records it in C84 | accepted: `approved.decision` `create`, bound to that record's `shown` |
| C94 | R1 | E3 with a second copy of the line `77b3c5.mc8d21a6f40e9` added under `77b3c5`, one copy marked `u` and the other `-` | exit 5: the candidate ID occurs twice |
| C95 | R1 | E1, first file, with the posting line `8c01d2.m5e0b77c4a912.1` twice | exit 5 |
| C96 | R3 | E2 with `a` on `e7f8a9` and the accounts of its posting lines exchanged, `e7f8a9.1` now +60,00 EUR to `Aktiva:Bank:Bausparkonto` and `e7f8a9.2` +40,00 EUR to `Aktiva:Bank:Tagesgeld`, amounts and candidate line unchanged, the other rows `?` | accepted: `e7f8a9`'s `approved` stays `null`, and the row stays queued with both edits kept for the next review; nothing created. The same two accounts are named, but the searches for +60,00 EUR in `Aktiva:Bank:Tagesgeld` and +40,00 EUR in `Aktiva:Bank:Bausparkonto`, which found the entry, become searches for +40,00 and +60,00 EUR, which find nothing (C90 is the same file without the edit) |
| C97 | R1 | E5, second file: what `review-file` writes and records for `3a4b5c` | one candidate line of kind `m`, `(split)` in its account column and both posting lines, and no no-create comment; offer `fx_confirmation`, not `full`, `no_chosen_match` or `no_create`: the candidate moves two currencies, so the row is a §7 FX confirmation on the candidate's ground alone, and it is not `out_of_scope`; `fx_offered` `true` on its one line |
| C98 | R1 | E5, second file, with `m` on `3a4b5c.m4e6a8c0b2d57` | a chosen match: `matched_entry` that entry, `match_source` `chosen`, `approved`; nothing created |
| C99 | R5 | E3, second file, saved with `u` on `6d7e8f.m6e8a0c2d4f17`, the row line `?` | accepted: the entry recorded under `unrelated` under `Aktiva:Bank:Girokonto`; the row's status unchanged; nothing created |
| C100 | R5 | after C99, the rule corrected as E3 describes, memo and entries unchanged: what the next `review-file` writes and records for `6d7e8f` | E3, third file: offer `no_chosen_match`; both candidate lines `-`, since that offer allows no `u`; C99's judgement stays in its review record, unchanged, and the new record's `unrelated` is `null` |
| C101 | R5 | E3, third file, saved as `review-file` wrote it | accepted (exit 0): `6d7e8f` stays queued; C99's judgement is unchanged and stays in force |
| C102 | R5 | E3, third file, with `u` typed on `6d7e8f.m6e8a0c2d4f17` | exit 5: the offer `no_chosen_match` allows no `u`; C99's judgement is unchanged |
| C103 | R1 | E1, third file, in a variant whose ledger also holds a third hand-written entry in `6a7b8c`'s window, dated 2026-07-23, with exactly two postings, `Aktiva:Bank:Haushaltskonto  -12,00 EUR` and `Aktiva:Bank:Pfundkonto  10,20 GBP @@ 12,00 EUR`, balanced by that total price: what `review-file` writes and records for `6a7b8c` | three candidate lines of kind `m`; the new one, `6a7b8c.m4c6e8a0b2d39`, shows `-12,00 EUR`, its movement in `Aktiva:Bank:Haushaltskonto` in EUR, and `(split)` in its account column, then exactly two posting lines, `.0` (`-12,00 EUR`, `Aktiva:Bank:Haushaltskonto`) and `.1` (`10,20 GBP`, `Aktiva:Bank:Pfundkonto`): a price is not a movement; offer `fx_confirmation`; `fx_offered` `true` on that line and `false` on the other two; its `postings` holds exactly those two postings |
| C104 | R1 | that variant with `m` on `6a7b8c.m2d4f6a8c0e13`, the row line `?` | exit 5: under `fx_confirmation`, `m` is legal only on a line whose `fx_offered` is `true` |
| C105 | R1 | that variant with `m` on `6a7b8c.m4c6e8a0b2d39`, the row line `?` | accepted: a chosen match, `matched_entry` that entry, `match_source` `chosen`, `approved`; nothing created |
| C106 | R3 | that variant with `a` on `6a7b8c`, every candidate line `-` | accepted: an approved create, bound to the candidates shown: `approved.decision` `create`, with all three entries in `shown.exact` |
| C107 | R1 | a row on `Aktiva:Bank:Haushaltskonto`, a single-currency account that is not a settlement account and holds no orphaned claim, whose one match candidate is a hand-written entry of −12,00 EUR to `Ausgaben:Lebensmittel`, and for which a model proposes `Aktiva:Bank:Waehrungskonto`, so that the FX-leg gate only queues it as a possible FX leg ([§7][s7]): what `review-file` records | offer `full`, not `fx_confirmation`: the gate would hold back the postings proposed for the row, the row's own ground (*Conventions*), so `m` is legal on its line; `fx_offered` `false` on that line. The offer does not lift [§7][s7]'s rule for a possible FX leg: `a` on the row with its account unchanged aborts |
| C108 | R5 | C9's row, with a second entry F in its settlement evidence and a judgement in force covering the proposed match's entry P and F, in the file as `review-file` wrote it: P's line `-`, F's line `u`, the row line `?` | accepted: the judgement still covers P and F; the review record the file's header names holds it as the row's `unrelated`, and the earlier record that held it now holds `null` there |
| C109 | R5 | the same file with F's `u` cleared | accepted: the judgement covers P only |
| C110 | R6 | E2 with `a` on `c5d6e7`, its candidate line `-`, the other rows `?` | exit 5: a no-create row takes no `a` |
| C111 | R5 | E2, written for a ledger in which a judgement in force covers the entry of `6f2e88.e40d6b1f8c357`, so `review-file` writes `u` on that line; saved with `a` on `6f2e88` and that `u` kept, the other rows `?` | exit 5: `a` with `u` outside R1's case |
| C112 | R5 | the same file with that `u` cleared | accepted: an approved create, as in C21; the judgement no longer covers that entry; `unrelated` is `null` in both records, the one the file's header names and the earlier one that held the judgement |
| C113 | R1 | E1, third file, in a second variant whose ledger also holds a third hand-written entry in `6a7b8c`'s window, dated 2026-07-23, with exactly two postings in one currency, `Aktiva:Bank:Haushaltskonto  -12,00 EUR` and `Aktiva:Bank:Waehrungskonto  12,00 EUR`: a transfer into E1's multi-currency source account, whose statements admitted to staging carry EUR and GBP. The postings proposed for the row, to `Ausgaben:Lebensmittel`, are unchanged. What `review-file` writes and records for `6a7b8c` | three candidate lines of kind `m`; the new one, `6a7b8c.m1b3d5f7a9c26`, shows `-12,00 EUR` and, in its account column, `Aktiva:Bank:Waehrungskonto`, with no posting lines; offer `fx_confirmation`: the entry moves one currency, but the FX-leg gate would hold its own postings back ([§7][s7]), the candidate's ground (*Conventions*); `fx_offered` `true` on that line and `false` on the other two; its `postings` is `null` |
| C114 | R1 | that second variant with `m` on `6a7b8c.m1b3d5f7a9c26`, the row line `?` | accepted: a chosen match, `matched_entry` that entry, `match_source` `chosen`, `approved`; nothing created |
| C115 | R1 | C107's row, in the file as `review-file` wrote it, saved with `m` on its candidate line, the row line `?` | accepted: a chosen match, `matched_entry` that entry, `match_source` `chosen`, `approved`; nothing created. The line's `fx_offered` is `false`, which decides nothing under the offer `full` (R3) |

## Open questions

Choices no source fixes, **chosen for v1, to confirm**:

1. R1: all candidate lines use the ID form [§8.2][s82] gives an orphaned row's
   (row ID, kind letter, 12 hex digits), not a per-review index. `e` is added
   for lines that cannot be the match.
2. R1: the ID's 12 hex digits come from the review fingerprint. Whether that
   and §8.2's content hash are one value is not settled here; should the two
   differ, the fingerprint is kept, because it is what approvals bind to
   ([§18.1][s181]).
3. R1: an entry two screens find is shown once, as kind `m` where it can be the
   match; the amount column shows the movement in the searched account and
   currency, where it has one (question 13).
4. R1: an entry with other than two postings in one currency is shown as
   `(split)` with posting lines.
5. R1: the description of a candidate line is not compared, since the escaping
   of echoed text is not defined by v1.
6. R1: deleting only some candidate lines of a listed row aborts, as a missing
   split posting does.
7. R1: the create over an automatic trade match is `a` on the row plus exactly
   one `u`, on the proposed candidate line. Under the offer `full` that `u` has
   no other meaning: with `?`, `s` or `x` it aborts, even where the entry is
   also settlement evidence, and `review-file` never writes `u` there. So the
   user cannot record the proposed match as unrelated and leave the row
   undecided; a create over it already ends the deferral ([§18.1][s181]), and
   a rejected row can record it in a later review (offer `evidence_only`).
8. R1, R6: the no-create comment above a row; the parser binds to the offer in
   the review record, not to the comment.
9. R2: indistinguishable candidates are one line with a count, and `m` on it
   aborts even where the entries have different canonical identities.
10. R3: the shape of `reviews.baselines`, its `offer` member included; the
    approval refers to the record's `shown` rather than copying it; one record
    per row holds it.
11. R5: the mark `u`; `a` with `u` aborts; `s` and `x` with `u` are accepted
    where the row's offer allows them; on an evidence-only row `a`, `s` and
    `m` abort; a listed row's marks replace its judgement only on the lines
    where its offer allows `u` as a judgement, and an omitted row keeps it
    (question 22).
12. R1: `review-file` never writes `m`, also under a row whose match an earlier
    `decide` recorded, so a saved file keeps that match only if the user marks
    it again; otherwise R4 withdraws it, and for a rebound orphan restores the
    orphaned claim and pauses matching in the account again. [§8.2][s82]'s
    "the candidate line stays in the review file regenerated from it" may
    instead mean the recorded `m` is written again. This needs an explicit
    decision before #32 is built; the next revision ([#199][i199]) takes it,
    with R4.
13. R1, R3: settlement evidence with no movement in the row's currency is
    shown in the one other currency it moves the account in, or as `(split)`
    where there are several; that `(split)` stands in the amount column in
    place of the amount and its currency. The record holds the amount and
    currency shown, `null` for such a `(split)`, and `units` for a shown
    amount that is not a whole number of cents.
14. *Conventions*: the order of the offers (`evidence_only`, then `orphan`,
    then the no-create offers, then `full`, then `fx_confirmation`, then
    `no_chosen_match`). A
    rejected no-create row is evidence-only, so the `m` that a no-create row
    allows aborts on it ([§18.1][s181]: the evidence-only decision "leaves
    the rejection as it is").
15. R6: the record tells the two kinds of no-create row apart by a second
    offer value, `no_create_multi`, rather than by a further member.
16. R1, R3: every entry a row's `shown` holds, with every occurrence of it,
    is on a candidate line of the row. A row queued only because a transfer's
    destination search or §7's amount-independent transfer screen found an
    entry therefore shows candidate lines too, with the offer *Conventions*
    gives it. No source says whether it must; without it an approval could
    bind to an entry the file never showed.
17. R2: an entry that a transfer's destination search finds and the
    settlement screen holds is settlement evidence of the source account, not
    a destination-only candidate: its amount column, its legality for `u` and
    where `unrelated` records it all follow the source account.
18. R3: the `units` of a line amount is the exact decimal sum of its
    postings, with as many decimal places as the summed amount that states
    the most.
19. *Conventions*, R1: the record tells the rows on which `m` is legal from
    the others by the offer, as in question 15: `full` where [§8.2][s82] and
    [§12][s12] allow `m` on any line of kind `m`, `fx_confirmation` where
    only a §7 FX confirmation on a candidate's ground allows it, on that
    candidate's line (question 23), and `no_chosen_match` for every other row
    that is not evidence-only, orphaned or no-create. The settlement screen
    counts
    among the trade screens of [§18.1][s181], so a row with settlement
    evidence is `full`. A no-create row keeps `m` (R6): [§1][s1] shows it
    "whenever it has a match candidate, for `m`".
20. R2: an entry that the searches of several destination legs find shows
    its movement in the first of those legs in the row's postings, and is
    recorded under each of their accounts.
21. R3: "a destination the user typed over that changes the row's
    candidates" ([§18.1][s181], *One decision per row*) is read as one that
    changes the searches the review ran in the user's own accounts: their
    account, currency or net movement ([§10.3][s103] sums the postings per
    account and currency). So exchanging the accounts of two legs with
    different amounts changes them (C96). An edit between two accounts that
    are not the user's own changes no search.
22. R5: a judgement on a line whose row's offer no longer allows `u` is kept,
    in force and not shown, rather than ended. 0005 invalidates a judgement
    only on a changed memo ([§18.1][s181]), and evidence it does not cover is
    simply not covered ([§10.3][s103] step 7); a corrected rule changes
    neither the memo nor the evidence. Ending it instead would defer the
    closing balance again until the user decides the row. Either way, no `u`
    that `review-file` writes makes the unedited file abort (C101). For the
    same reason a saved file replaces a judgement only on the lines where
    its row's offer allows `u` as a judgement: on any other line
    `review-file` writes `-` whatever the judgement covers, so a `-` there
    decides nothing, and the coverage of its entries is kept (R5; C108,
    C109).
23. *Conventions*, R1, R3: `m` on a §7 FX confirmation whose only ground is
    a candidate's is decided **per candidate**. 0005 can be read two ways
    here, and this is v1's own decision, not what 0005 states. [§7][s7]
    speaks of the candidate: "any candidate with movements in more than one
    currency … the user confirms it with `m`". [§8.2][s82] and [§12][s12]
    grant `m` for the row: "An `m` under a row that is not orphaned aborts the
    parse — except under … a row §7 offers a candidate as its match …,
    where the user's choice of a candidate is that row's match decision",
    and "`m` on a candidate line under … a §7 FX confirmation". Read per
    row, every line of kind `m` under such a row takes `m`; read per
    candidate, only the line of a candidate §7 offers. v1 reads it per
    candidate, so that a single-currency candidate does not become a chosen
    match by standing beside one that moves more than one currency; the
    record says which lines §7 offers (`fx_offered`), and the offer
    `fx_confirmation` keeps `a` offered beside `m` ([§7][s7]: "The user may
    instead decline it"). The gate's verdict on the postings proposed for
    the row stays a ground of the row, as [§8.2][s82]'s "the FX-leg gate
    holds the row back" reads: such a row takes `m` on any line of kind
    `m`, under its no-create offer where the gate holds it back (R6), and
    under `full` where those postings are a model's guess or a rule's that
    only proposes, which the gate only queues ([§7][s7]; C107). An amendment
    of 0005, or a maintainer's decision, can reverse this before v1 is made
    `stable` ([#197][i197]).

Left open:

- **A conflict between sources.** [#32][i32]'s amendment shows a row for `m`
  "on a multi-currency source, and wherever a rule-excluded row has a
  candidate", and a row for an "unrelated" decision, and then says "Neither
  ever offers a create". [§7][s7] lets the user create a line of a
  multi-currency source account whose disposition is not `out_of_scope`
  (`a`, bound to the candidates shown), and [§18.1][s181] lets a row with
  deferring settlement evidence be created over it. The proposal wins: v1
  bars a create on every no-create row, whatever made it `out_of_scope` (R6),
  on every evidence-only row (R5) and on every orphaned row
  ([§8.2][s82], R4), and nowhere else.
- An orphaned row accepts only `m` or `x` ([§8.2][s82]: "nothing else is
  accepted for an orphaned row"), while [§18.1][s181] offers the "unrelated"
  decision for rows with deferring settlement evidence. v1 follows §8.2 (R4,
  R5): no `a`, `s` or `u` on an orphaned row.
- Two different fingerprints under one row that share their first 12 hex
  digits give a duplicate ID, which aborts under [§12][s12]. v1 defines no
  longer form.
- **The proposed automatic trade match is not in the review record.** On a
  row whose proposal is an automatic trade match, `a` confirms that match,
  and `a` with `u` on the proposed match's line creates over it (R1). Which
  of the two the user meant depends on which line was the proposed match.
  `reviews.baselines` does not record it, and recording the create clears
  `matched_entry` ([§18.1][s181]). So when the same saved file is read again
  (`decide`, then `apply --from`), the parser can refuse the create, or read
  a create where the user meant the match. Both halves go to the next
  revision ([#199][i199]), with R4: the record must say which line was the
  proposed match, and the revision must say what a changed answer means when
  the file is read again. v1 does not change the shape of
  `reviews.baselines` for it.

[s1]: ../../proposals/draft/0005-beancount-ledger.md#1-scope
[s43]: ../../proposals/draft/0005-beancount-ledger.md#43-exit-codes
[s44]: ../../proposals/draft/0005-beancount-ledger.md#44-contracts-between-the-ledger-package-and-the-rest
[s7]: ../../proposals/draft/0005-beancount-ledger.md#7-correlation
[s81]: ../../proposals/draft/0005-beancount-ledger.md#81-queue
[s82]: ../../proposals/draft/0005-beancount-ledger.md#82-match_existing
[s103]: ../../proposals/draft/0005-beancount-ledger.md#103-apply
[s11]: ../../proposals/draft/0005-beancount-ledger.md#11-staging
[s12]: ../../proposals/draft/0005-beancount-ledger.md#12-review-file
[s16]: ../../proposals/draft/0005-beancount-ledger.md#16-build-order
[s181]: ../../proposals/draft/0005-beancount-ledger.md#181-s1-the-cash-side-v1
[ag-review]: ../../../../AGENTS.md#review-interface-rules-must
[ag-hard]: ../../../../AGENTS.md#hard-rules-for-anything-touching-a-ledger-must
[adr4]: ../../adr/0004-proposal-and-spec-process.md
[i32]: https://github.com/Ralphovi/autobook/issues/32
[i33]: https://github.com/Ralphovi/autobook/issues/33
[i129]: https://github.com/Ralphovi/autobook/issues/129
[i194]: https://github.com/Ralphovi/autobook/issues/194
[i196]: https://github.com/Ralphovi/autobook/issues/196
[i197]: https://github.com/Ralphovi/autobook/issues/197
[i199]: https://github.com/Ralphovi/autobook/issues/199
