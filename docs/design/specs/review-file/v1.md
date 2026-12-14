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

It builds on the following and does **not** define them:

| Not defined here | Defined in |
|---|---|
| The row format and its columns | [0005 §12][s12] |
| Split posting lines | [0005 §12][s12] |
| The statuses `a`, `?`, `s`, `x` in general | [0005 §12][s12] |
| Pre-marking with `a` (the `m` written again on a recorded match is R4's) | [0005 §12][s12] |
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
     offers, and on the line `held_match` names with `chosen` or `rebound`
     (R3); `m` on any other line under the row aborts (R1; C97, C103,
     C104). The review record says which lines §7 offers (`fx_offered`, R3);
     the parser never takes them from the file. Reading [§7][s7] per
     candidate here is this specification's decision, not something 0005
     states (*Open questions*, question 23);
  6. `no_chosen_match`, for every other row. It offers what `full` offers,
     except `m`, which is legal there only on a pre-marked line (R1).

  So a rejected FX-held row is `evidence_only`, not `no_create`. The parser
  judges a file against the offer the review record holds, not against the
  row's state when the file is parsed. It never derives the offer from the
  file: not from a comment, and not from the account column.
- **Abort**: the parse fails as any parse error does under [0005 §12][s12]:
  exit 5, with the line number, and nothing from the file is recorded.
- **Stage 1 and stage 2**: stage 1, reading the file, judges it by the file
  and its review record only, and a rule that needs a row's live state or the
  ledger is `decide`'s, under the writer lock (stage 2, R4); either aborts.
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
`m` is decided by the row's offer, and under `fx_confirmation` and
`no_chosen_match` also by the review record (`m`, below).

[§8.2][s82] forms the ID of an orphaned row's candidate line from the entry's
**content hash**; this specification uses the **review fingerprint**. The two
are built from the same fields ([§8.2][s82]). Should the two ever differ, the
ID uses the review fingerprint (see *Open questions*).

**Fields.** The candidate line's columns MUST show:

| Column | Content |
|---|---|
| status | `-` as written by `review-file`, `u` for an entry already judged unrelated (R5), or `m` for a match `review-file` pre-marks (R4) |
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
`no_chosen_match`, which *Conventions* gives every other row. Under
`fx_confirmation` and `no_chosen_match` it is legal as well on the line the
review record names in `held_match` with `chosen` or `rebound`, which
`review-file` pre-marks (R4): the same choice seen again ([§8.2][s82]), which
`decide` accepts only while the row still holds that match (R4, G2; C207). The
parser MUST abort on:

- `m` on a row line;
- `m` on a line of kind `e`;
- `m` under a row whose review record holds the offer `no_chosen_match`, on
  any line but that pre-marked one: for example under an ordinary row queued
  because
  two entries pass its match predicate ([§8.2][s82]: "Ambiguous or absent →
  queue. Never guess") (C88);
- `m` under a row whose review record holds the offer `fx_confirmation`, on
  a line other than that pre-marked one whose `fx_offered` is `false` in that
  record: for example on a candidate that moves a single currency beside one
  that moves two (C104);
- two `m` under one row, or `m` together with `a`, `s`, `x` or `u` on the same
  row;
- two `m`, under different rows of one source account and currency, on entries
  with the same canonical identity ([#33][i33], "two `m` on one entry in one
  account and currency abort"; [§18.1][s181], which also takes into account the
  releases and replacements the same file makes);
- an `m` that `decide` refuses under the writer lock, for the row's state or
  its entry's (R4, stage 2).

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
`u` is part of the create and records nothing under `unrelated` (R5). The
proposed match's line is the one the review record names in `held_match` with
`search` (R3), never one found from the row's live `matched_entry`, so a saved
file is
read the same way every time (R4, stage 1). `review-file` MUST record
`held_match` for every `search` match that a line of kind `m` stands for
alone, not only an automatic trade match: for the match of an ordinary line
to its one candidate ([§8.2][s82]) too, so the `a` pre-marked on such a row is
decoded as a confirm (C116, C117). Where no line stands for that entry alone,
or where that line's `fx_offered` is `true`, `held_match` is `null` (R3), and
`a` on the row is decoded as a create, which R4 decides (G3; C127, C128). A
`search` match on a line [§7][s7] offers is provisional: §7 never matches that
entry automatically, so only `m` confirms it, and `a` is §7's create over the
candidates shown.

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
    "held_match": null,
    "orphaned_claim": null,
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
| `held_match` | `null`, or `{"line": …, "match_source": …}` with `search`, `chosen` or `rebound`: the `id` of the line that stands for the row's match when the review is written, which is its `search` match (R1, *An automatic trade match*), or a `chosen` or `rebound` match that `review-file` pre-marks (R4); or, for a `chosen` or `rebound` match that R2 shows on one line with an identical entry, the **held** form, `{"line": null, "match_source": …, "entry": …, "fingerprint": …, "count": …}` (below). Only `search` names a proposed match. `null` where the row has none of these, where its claim is orphaned, where R2 shows its `search` match on one line with an identical entry, or where its `search` match's line has `fx_offered` `true` (R1) |
| `orphaned_claim` | `null`, or, under the offer `orphan`, the row's `matched_entry` when the review is written: the identity of the claim the review shows orphaned (below) |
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
on a line where it is `true`, and on the line `held_match` names with `chosen`
or `rebound` (R1). The parser takes it from the review record, never from the
file (C103).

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

**A held match and a shown orphan.** The held form of `held_match` records a
`chosen` or `rebound` match that `review-file` keeps on a re-review without
marking it, because R2 shows its entry on one line with an identical entry
(R4, *A match held, not marked*). It is exactly
`{"line": null, "match_source": …, "entry": …, "fingerprint": …, "count": …}`:
`match_source` is the row's, `rebound` for a `repaired` row (R4); `entry` is
the row's `matched_entry`; `fingerprint` and `count` are those of the element
of that line's `entries` whose `identity` is `entry`: its review fingerprint,
and the number of entries of that identity the line stands for. That `count`
is not the line's number, which also counts entries of other identities with
the same fingerprint (C18, C209). It names no line, so no rule keyed on the
line `held_match` names applies to it: none of the row's lines takes `m` as
the pre-marked line (R1), no `u` on them is the `u` of a create (R4, stage 1),
and none carries a pre-marked `m` (R5). Stage 1 takes the entry, the
fingerprint and the count from the record alone, never from a line, and G2
checks the entry against them (R4). `orphaned_claim` is written under the
offer `orphan` only, and is `null` under every other offer; L3 compares it
with the row's claim at `decide` (R4). For example, for F10's `c9e2d5`, whose
hand-written Q and its copy share one identity, so its `count` is 2, and for
F2's `b8d1c4` (E6), their other members left out:

```json
{
  "AB-01K09C9E2D5M7N8P9QRSTVWXYZ": {
    "offer": "full",
    "held_match": {
      "line": null,
      "match_source": "chosen",
      "entry": "2c8f4a6e1b97d3a5c0e8f2b4a6d1c9e7f3b5a8d0c2e4f6a1b3d5c7e9f0a2b4c6",
      "fingerprint": "2c8f4a6e1b97d3a5c0e8f2b4a6d1c9e7f3b5a8d0c2e4f6a1b3d5c7e9f0a2b4c6",
      "count": 2
    },
    "orphaned_claim": null
  },
  "AB-01K09B8D1C4M7N8P9QRSTVWXYZ": {
    "offer": "orphan",
    "held_match": null,
    "orphaned_claim": "5e2a7c9f0d14b6e8a1c3f5d7b9e0a2c4f6d8b1e3a5c7f9d0b2e4a6c8f1d3b5e7"
  }
}
```

`review-file` MUST write `offer`, `held_match`, `orphaned_claim`, `lines` and
`shown` when it records the review, with `approved` and `unrelated` `null`.
None of `offer`, `held_match`, `orphaned_claim`, `lines` and `shown` changes
afterwards.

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
This rule does not apply to an `unverified` or `applied` row, nor to a
`pending` or `approved` row whose match is a rebind or whose claim is
orphaned when `decide` runs: R4 decides those rows.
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

A row can be decided again by a later file: the same review saved again, or
another current review that lists the row. R4 says how a file's decisions are
read (stage 1, *Conventions*), what each of them does to the row as `decide`
finds it under the writer lock (stage 2, the decide table), and which checks
of the loaded ledger and of the whole file can still refuse the file. It also
says what `review-file` writes for a recorded match on a re-review, and for a
paused account.

**Order of the checks.** `decide` checks the file it is handed back
([§12][s12], exit 5), and only then takes the writer lock. Under the lock,
before it records anything, it makes the second check of that file
([§12][s12], exit 5), refuses while a batch journal exists ([§10.3][s103],
exit 4), and applies the version gate ([§9.3][s93], exit 3), the
current-review refusal ([§10.3][s103], exit 3) and stage 1 (exit 5). Any of
them ends `decide` with nothing recorded. 0005 fixes no order among them for
`decide`, and R4 fixes none (*Open questions*). Then stage 2 judges every
row the review lists, the rows the file omits included: the decide table,
the live checks L1, L2 and L3, and the file-level rules G1, G2 and G3. Each of
these that fails makes the file exit 5 with nothing recorded, and L1's results
that refuse no file are part of the table's outcomes, so their order changes
no outcome. G1 also extends a rejection to rows the file does not mark `x`,
and is the one rule here that overrides an outcome of the decide table. Then
one staging transaction records the whole file.
`apply --from` records a file's decisions through the same two stages
([§10.3][s103]).

**Stage 1: the decoded decision.** Stage 1 reads the file and the review
record its header names, and nothing else. It gives each row the review lists
exactly one decoded decision, or aborts:

| Decoded decision | What the file shows for the row |
|---|---|
| `keep` | the row line `?`, and no `m` on its candidate lines (a `u` there is R5's), unless the row's `held_match` is a held match (R3) |
| `omitted` | nothing: the file does not list the row, unless its `held_match` is a held match |
| `create` | `a` on the row line where the row's `held_match` is `null`, `chosen` or `rebound`, a held match included (R3); or `a` and `u` on the line `held_match` names with `search`, the one `u` of R1's create over an automatic trade match |
| `confirm` | `a` on the row line where the row's `held_match` is `search`, without that `u`. Its entry is the one that line stands for, never the row's live `matched_entry` |
| `match` | `m` on one candidate line, whose entry is the line's; or, where the row's `held_match` is a held match (R3), the row line `?` with no `m`, or nothing, the file not listing the row, whose entry is the held one (below) |
| `skip`, `reject` | `s`, `x` on the row line |

R1, R2, R3, R5 and R6 still abort the parse where they say. **K1:** under a
row whose review record holds the offer `orphan`, stage 1 also aborts `a`,
`s` and `u` ([§8.2][s82]: "nothing else is accepted for an orphaned row"); a
row orphaned only after the review was written is stage 2's (the decide
table, L2). So a saved file decodes the same way every time it is read.

**A held match.** Under a row whose `held_match` is a held match (R3; *A
match held, not marked*, below), the row line `?` with no `m`, and a file
that does not list the row, decode to `match` on the held entry, with the
fingerprint and count the record gives: the decision the unchanged file
would carry had a line stood for that entry alone and been pre-marked, the
same choice seen again ([§8.2][s82]), with Same `yes` where the row still
holds that match; where the table records that `match`, G2 accepts it only
on an `approved` row that still holds it (C205).
Stage 1 also aborts `u` on any line of such a row, as it aborts `u` beside
`m` (R1). `a`, `s`, `x` and `m` are decoded as under any other row; `a` on
the row line is a `create`, since a held match names no `search` line.

**Stage 2: the decide table.** Stage 2 judges every row the review lists,
which is every row whose revision the review recorded ([§10.3][s103]), and
not only the rows the file still shows: a row the file omits is judged with
its decoded decision, `omitted` unless its match is held (stage 1), like any
other row (C123, C134). `decide`
gives each of them the outcome of the one table row that matches the row's
state under the writer lock and its decoded decision. The columns:

- **Status**: the row's `status`.
- **Match**: its `match_source`, `none` where `matched_entry` is `NULL`.
  `repaired` is an `approved` `rebound` row whose rebind was [§8.2][s82]'s
  repair of an applied row's orphan and that `apply` has not validated yet:
  `applied_entry` `NULL`, `human_correction` holding the former
  `matched_entry`, `match_source` and `applied_entry`.
- **Orphaned**: whether the row's claim is orphaned ([§8.2][s82]). A
  `skipped` or `rejected` row claims nothing ([§8.2][s82]).
- **Offer**: the offer the review record holds for the row: `orphan`, or
  `other` for any other offer.
- **Decision**: the decoded decision.
- **Same**: `yes` where the decoded decision is the one the row has recorded:
  a `create` with the stored destination on a row recorded as a create, a
  `confirm` of the row's `search` match, a `match` on its `matched_entry`,
  `skip` on a `skipped` row, `reject` on a `rejected` row. A `pending` row has
  recorded no decision, so it is `no` there: a table row that names `pending`
  with `any` meets `pending` only with `no`. It is `any` for `keep` and
  `omitted`.
- **Edited**: `yes` where the file types over the row's account, or a
  destination posting of its split, so that the row's searches change (R3,
  *A destination typed over*), and on an `unverified` row wherever the file
  types over either, whether or not a search changes. On any other row an edit
  that changes no search, such as one between two accounts that are not the
  user's own, is `no`: `decide` records that `a` "as usual" (R3), and G3 does
  not refuse it (C129).
- **Outcome**: `record` names what the staging transaction changes for the
  row, `no-op` changes nothing, `exit 5` refuses the file with nothing
  recorded, and `unreachable` says why stage 2 never meets the cell. A
  judgement a `keep` carries is recorded as R5 says, beside the outcome.
- **Cases**: the cases that show it (*Conformance*).

In the outcomes, **the approval** is R3's `approved` for the row in the
review record the file's header names, and `null` in every other review
record (R3, *What `decide` stores*); **no approval** is `approved` `null` in
every review record.

The pause of matching in an account that holds an orphaned claim
([§8.2][s82]) is not a column: it changes no outcome of `decide` and nothing
stage 1 accepts, and `apply`
queues what it bars ([§18.1][s181], *One decision per row*; the writer part,
[#129][i129]).

| Status | Match | Orphaned | Offer | Decision | Same | Edited | Outcome | Cases |
|---|---|---|---|---|---|---|---|---|
| `pending`, `skipped`, `rejected` | `none`, `search`, `chosen`, `rebound` | `no` | any | `keep`, `omitted` | any | any | no-op: [§10.3][s103] withdraws only an `approved` row, and a `rejected` row stays rejected (R5) | C23, C147 |
| `pending` | `search`, `chosen`, `rebound` | `yes` | any | `keep`, `omitted` | any | any | no-op: leaving the row at `?` keeps the orphan, and matching in the account stays paused ([§8.2][s82]) | C118 |
| `approved` | `none`, `search`, `chosen`, `rebound` | `no` | any | `keep`, `omitted` | any | any | record the withdrawal ([§10.3][s103]): `pending`, no approval; a `chosen` match cleared and released, restoring no orphan; a `rebound` match replaced by the `matched_entry` that `human_correction` keeps, which restores the orphaned claim (G2 counts it); a `search` match and its claim kept | C125, C126, C134, C139, C149 |
| `approved` | `search` | `yes` | any | `keep`, `omitted` | any | any | record the withdrawal ([§10.3][s103]): `pending`, no approval; the `search` match and its orphaned claim kept ([§8.2][s82]: the claim is not dropped) | C134 |
| `approved` | `chosen`, `rebound` | `yes` | any | `keep`, `omitted` | any | any | no-op: clearing the match would drop an orphaned claim, and the claim is not dropped ([§8.2][s82]); the row stays `approved`, and `decide` reports that the `?`, or leaving the row out, did not clear its match. [§10.3][s103] would withdraw the row (*Open questions*) | C123, C140 |
| `pending`, `approved` | `none`, `search`, `chosen` | `no` | `other` | `create` | any | `no` | record the create: `approved`, the saved destination ([§12][s12]), the approval; a match the row holds cleared and released ([§18.1][s181], [§10.3][s103]). Where L1 queues the row or leaves it out, the same but `pending`, with no approval and no saved destination | C7, C22, C126, C129, C142, C146 |
| `skipped`, `rejected` | `none`, `search`, `chosen`, `rebound` | `no` | `other` | `create` | any | `no` | record the create: `approved`, the saved destination, the approval; a match the row still records cleared. Where L1 queues the row or leaves it out, the same but `pending`, with no approval and no saved destination | C128 |
| `pending`, `approved` | `none`, `search`, `chosen` | `no` | `other` | `create`, `confirm` | any | `yes` | record R3's *A destination typed over*: `pending`, no approval, the edit kept for the next review; a `chosen` match cleared and released ([§10.3][s103]); a `search` match and its claim kept | C91, C96, C129, C144 |
| `skipped`, `rejected` | `none`, `search`, `chosen`, `rebound` | `no` | `other` | `create`, `confirm` | any | `yes` | record R3's *A destination typed over*: `pending`, no approval, the edit kept for the next review; a match the row still records cleared (*Open questions*) | C144 |
| `pending`, `approved` | `none`, `search`, `chosen` | `no` | `other` | `confirm` | any | `no` | record the confirm ([§18.1][s181]): `approved`, `matched_entry` the entry of the line `held_match` names, `match_source` `search`, the approval; a `chosen` match it replaces released | C117, C143 |
| `skipped`, `rejected` | `none`, `search`, `chosen`, `rebound` | `no` | `other` | `confirm` | any | `no` | record the confirm: `approved`, `matched_entry` the entry of the line `held_match` names, `match_source` `search`, the approval; the claim taken again (K2) | C143, C147 |
| `pending`, `approved`, `skipped`, `rejected` | `none`, `search`, `chosen` | `no` | `other` | `match` | any | any | record the chosen match (R1): `approved`, `matched_entry` the line's entry, `match_source` `chosen`, the approval; a match it replaces released. On the row's own `matched_entry` this is the same choice seen again, that row's approval ([§8.2][s82]), its entry checked again (G2) | C119, C125, C126, C132, C136 |
| `pending`, `approved`, `skipped`, `rejected` | `chosen` | `no` | `orphan` | `match` | any | any | record the chosen match: `approved`, `matched_entry` the line's entry, `match_source` `chosen`, the approval; a match it replaces released. The orphan the review showed has gone, and a `chosen` match exists only under one of [§8.2][s82]'s exemptions, where the user's choice of a candidate is that row's match decision | C130 |
| `pending`, `approved`, `skipped`, `rejected` | `none`, `search` | `no` | `orphan` | `match` | any | any | exit 5: the orphan the review showed has gone, and the offer `orphan` does not record whether an exemption of [§8.2][s82] lets `m` choose the row's match (*Open questions*) | C131 |
| `approved`, `skipped`, `rejected` | `rebound` | `no` | any | `match` | `yes` | any | record the approval: the same rebind seen again ([§8.2][s82]); `approved`; `matched_entry`, `match_source`, `human_correction` and the pause untouched; a released claim taken again (K2); the entry checked again (G2) | C136, C147 |
| `pending`, `approved`, `skipped`, `rejected` | `rebound` | `no` | any | `match` | `no` | any | exit 5: a different candidate under a rebound row ([§8.2][s82]); on a `pending` row no `m` is the recorded choice (Same) | C137 |
| `pending` | `rebound` | `no` | any | `match` | `yes` | any | unreachable — Same is `no` on a `pending` row | |
| `pending`, `approved` | `rebound` | `no` | `other` | `create`, `confirm`, `skip` | any | any | exit 5: clearing the rebind would restore the orphaned claim ([§10.3][s103]), and an orphaned row takes only `x`, or `m` under a review that showed the orphan ([§8.2][s82]; *Open questions*) | C138 |
| `pending`, `approved` | `search`, `chosen`, `rebound` | `yes` | `other` | `create`, `confirm`, `match`, `skip` | any | any | exit 5: the claim was orphaned after the review was written, and an orphaned row takes only `x`, or `m` under a review that showed the orphan ([§8.2][s82]) | C121, C133, C140 |
| `pending`, `approved` | `search`, `chosen` | `yes` | `orphan` | `match` | `no` | any | record the rebind ([§8.2][s82]): `approved`, `matched_entry` the line's entry, `match_source` `rebound`, `applied_entry` cleared, `human_correction` the former `matched_entry`, the approval | C135, C147 |
| `pending`, `approved` | `rebound` | `yes` | `orphan` | `match` | `no` | any | exit 5: a different candidate under a rebound row ([§8.2][s82]), also where its claim is orphaned again, since the offer `orphan` does not record which orphaned claim the review showed (*Open questions*) | C140 |
| `approved` | `search`, `chosen`, `rebound` | `yes` | `orphan` | `match` | `yes` | any | exit 5: the marked entry is the row's own orphaned entry, edited since the review ([§8.2][s82]) | C140 |
| `pending` | `search`, `chosen`, `rebound` | `yes` | `orphan` | `match` | `yes` | any | unreachable — Same is `no` on a `pending` row | |
| `pending`, `approved` | `none`, `search`, `chosen` | `no` | `other` | `skip` | any | any | record `skipped`: no approval, the claim released ([§8.2][s82]); on an `approved` row a `chosen` match cleared ([§10.3][s103]) | C59, C141 |
| `skipped` | `none`, `search`, `chosen`, `rebound` | `no` | `other` | `skip` | any | any | no-op: the row is `skipped` already | C141 |
| `rejected` | `none`, `search`, `chosen`, `rebound` | `no` | `other` | `skip` | any | any | record `skipped`; the claim stays released | C141 |
| `pending`, `approved`, `skipped` | `none`, `search`, `chosen`, `rebound` | `no` | any | `reject` | any | any | record `rejected`: no approval, the claim released ([§8.2][s82]) | C58, C119, C137, C141, C147, C149 |
| `pending`, `approved` | `search`, `chosen`, `rebound` | `yes` | any | `reject` | any | any | record `rejected`: no approval, the orphaned claim released ([§8.2][s82]) | C122, C131, C140 |
| `rejected` | `none`, `search`, `chosen`, `rebound` | `no` | any | `reject` | any | any | no-op: the row is `rejected` already | C141 |
| `skipped`, `rejected` | `none`, `search`, `chosen`, `rebound` | `yes` | any | any | any | any | unreachable — a `skipped` or `rejected` row claims nothing ([§8.2][s82]) | |
| `pending`, `approved` | `none` | `yes` | any | any | any | any | unreachable — a row with no `matched_entry` holds no claim that could be orphaned | |
| `pending`, `approved`, `skipped`, `rejected` | `none`, `search`, `chosen`, `rebound` | `no` | `orphan` | `create`, `confirm`, `skip` | any | any | exit 5: stage 1 aborts `a` and `s` under the offer `orphan` (K1; [§8.2][s82]) | C118 |
| `pending`, `approved` | `search`, `chosen`, `rebound` | `yes` | `orphan` | `create`, `confirm`, `skip` | any | any | exit 5: stage 1 aborts `a` and `s` under the offer `orphan` (K1; [§8.2][s82]) | C118 |
| `unverified` | `none`, `search`, `chosen`, `rebound` | any | any | `keep`, `omitted` | any | `no` | no-op: the row keeps its match, its claim and its state until `resolve` ([§10.3][s103]) | C13, C44, C46, C180 |
| `unverified` | `none`, `search`, `chosen`, `rebound` | any | any | `omitted` | any | `yes` | unreachable — a file that does not list the row types over nothing on it | |
| `unverified` | `none`, `search`, `chosen`, `rebound` | any | `other` | `skip` | any | `no` | no-op: `s` keeps the row's state and claim ([§10.3][s103]) | C13, C46, C180 |
| `unverified` | `none`, `search`, `chosen`, `rebound` | any | `orphan` | `create`, `confirm`, `skip` | any | `no` | exit 5: stage 1 aborts `a` and `s` under the offer `orphan` (K1; [§8.2][s82]) | C186 |
| `unverified` | `none`, `search`, `chosen`, `rebound` | any | any | `create`, `confirm`, `match`, `skip`, `keep` | any | `yes` | exit 5: of the decisions on an `unverified` row only `x` goes with an edit; it rejects the row and the edit is not applied | C171, C174, C175 |
| `unverified` | `none`, `search`, `chosen`, `rebound` | any | any | `reject` | any | any | record `rejected`: a new revision, no approval, every claim of the row released: the claim it held when `resolve` left it `unverified`, which staging keeps with the row among the batch journal's check inputs ([§10.4][s104]), and the claim on its `matched_entry` where a rebind recorded since has moved it (C181); the entry left as the user's; nothing is written to the ledger ([§10.3][s103]; G1) | C13, C47, C173, C176, C184 |
| `unverified` | `none`, `search`, `chosen`, `rebound` | `no` | `other` | `create`, `confirm` | `yes` | `no` | record a reapproval ([§18.1][s181]): the approval, the row staying `unverified` until `resolve`, nothing written to the ledger; G2 checks the claim of a `confirm`. Where L1 queues the row or leaves it out, nothing is recorded for it | C13, C45, C46, C179 |
| `unverified` | `search` | `no` | any | `match` | `yes` | `no` | record a reapproval of the match as a chosen one (R1): the approval, `match_source` `chosen`, the row staying `unverified`; G2 checks the claim | C179 |
| `unverified` | `chosen`, `rebound` | `no` | any | `match` | `yes` | `no` | record a reapproval, the same choice or rebind seen again, which [§8.2][s82] counts as that row's approval: the approval, the row staying `unverified`; its `matched_entry`, `match_source` and `human_correction`, its claims and the pause untouched; G2 checks the claim on its `matched_entry` | C45, C178, C182 |
| `unverified` | `search`, `chosen`, `rebound` | `no` | any | `match` | `no` | `no` | exit 5: a different candidate under a row that holds a match; an `unverified` row is reapproved only as it stands ([§8.2][s82], [§18.1][s181]) | C177, C185 |
| `unverified` | `none`, `search`, `chosen`, `rebound` | `no` | `other` | `create`, `confirm` | `no` | `no` | exit 5: not the decision the row holds; an `unverified` row is reapproved only as it stands, never created or matched anew ([§18.1][s181]) | C177, C179 |
| `unverified` | `none` | any | any | `match` | any | `no` | exit 5: a row is never both matched and created. [§18.1][s181] makes an `m` on an `unverified` create wait until its write is verifiably gone, and v1 reads that over [§10.3][s103]'s staging-only recording: the `m` is not recorded to wait. Once an undo has removed the write and verified it gone, the row is `pending` again and the `m` is decided there ([§10.4][s104]; *Open questions*, question 34) | C13 |
| `unverified` | `search`, `chosen`, `rebound` | `yes` | `other` | `create`, `confirm`, `match` | any | `no` | exit 5: the claim was orphaned after the review was written, and an orphaned row takes only `x`, or `m` under a review that showed the orphan ([§8.2][s82]) | C179, C180 |
| `unverified` | `none` | `yes` | `other` | `create`, `confirm` | any | `no` | unreachable — a row with no `matched_entry` holds no claim that could be orphaned | |
| `unverified` | `search`, `chosen` | `yes` | `orphan` | `match` | `no` | `no` | record the rebind ([§8.2][s82]) as the repair of an `applied` row records it, but the row stays `unverified`: `matched_entry` the line's entry, `match_source` `rebound`, `applied_entry` cleared, `human_correction` the former `matched_entry`, `match_source` and `applied_entry`, the approval; nothing is written to the ledger. The claim the row held when `resolve` left it `unverified`, which staging keeps with the row among the batch journal's check inputs ([§10.4][s104]), is kept beside the claim on the line's entry, not released: it is a hard hold, which no approval overrides and an edit never releases ([§8.2][s82]). That hold, and the pause of matching in the account, last until `resolve` validates the row or it is `rejected` ([§10.4][s104]). `human_correction` holds no claim: an ordinary rebind records there too the entry whose claim it released (C178; *Open questions*, question 35). G2 checks the claim on the line's entry and counts the one kept | C181 |
| `unverified` | `search`, `chosen`, `rebound` | `yes` | `orphan` | `match` | `yes` | `no` | exit 5: the marked entry is the row's own orphaned entry, edited since the review ([§8.2][s82]) | C183 |
| `unverified` | `rebound` | `yes` | `orphan` | `match` | `no` | `no` | exit 5: a different candidate under a rebound row, also where its claim is orphaned again ([§8.2][s82]; *Open questions*, question 26) | C184 |
| `applied` | `none`, `search`, `chosen`, `rebound` | any | any | `keep`, `omitted` | any | any | no-op: an `applied` row is not withdrawn; its decision changes only through `autobook undo` or [§8.2][s82]'s orphan repair ([§10.3][s103], [§18.1][s181]) | C14, C152, C155 |
| `applied` | `none`, `search`, `chosen`, `rebound` | any | `other` | `create`, `confirm`, `match` | `yes` | any | no-op: the decision the row was applied with, seen again: a retry, also while its claim is orphaned ([§8.2][s82], [§10.3][s103] step 2) | C14, C151 |
| `applied` | `none`, `search`, `chosen`, `rebound` | any | `orphan` | `match` | `yes` | any | no-op: the same choice or rebind seen again on an applied row, a retry, also while its claim is orphaned ([§8.2][s82]). Unlike the same cell for an `approved` row (exit 5, above), whose `m` would record an approval of an entry edited since the review, it records nothing and checks no claim, and the orphan stays, as for a row left at `?` ([§8.2][s82]) | C162, C163 |
| `applied` | `none`, `search`, `chosen`, `rebound` | any | `orphan` | `create`, `confirm`, `skip` | any | any | exit 5: stage 1 aborts `a` and `s` under the offer `orphan` (K1; [§8.2][s82]) | C155 |
| `applied` | `none`, `search`, `chosen`, `rebound` | any | `other` | `create`, `confirm`, `match` | `no` | any | exit 5: another decision on an `applied` row needs `autobook undo` ([§8.2][s82], [§18.1][s181]) | C14, C150, C151 |
| `applied` | `none`, `search`, `chosen`, `rebound` | any | `other` | `skip`, `reject` | any | any | exit 5: another decision on an `applied` row needs `autobook undo`; only the orphan repair, under a review that showed the orphan, rejects such a row ([§8.2][s82], [§18.1][s181]) | C14, C152 |
| `applied` | `search`, `chosen`, `rebound` | `yes` | `orphan` | `match` | `no` | any | record the repair, [§8.2][s82]'s rebind, where the review showed this orphan (L3; G2): `approved`, `matched_entry` the line's entry, `match_source` `rebound`, `applied_entry` cleared, `human_correction` the former `matched_entry`, `match_source` and `applied_entry`, the approval; nothing is written to the ledger | C153, C169, C202 |
| `applied` | `search`, `chosen`, `rebound` | `yes` | `orphan` | `reject` | any | any | record `rejected`, the repair's other decision ([§8.2][s82]), where the review showed this orphan (L3): no approval, the orphaned claim released; the ledger stays byte-identical | C154, C202 |
| `applied` | `none`, `search`, `chosen`, `rebound` | `no` | `orphan` | `match` | `no` | any | exit 5: the orphan the review showed has gone, and another decision on an `applied` row needs `autobook undo` ([§8.2][s82]) | C162 |
| `applied` | `none`, `search`, `chosen`, `rebound` | `no` | `orphan` | `reject` | any | any | exit 5: the orphan the review showed has gone, and only the repair of an orphan rejects an `applied` row ([§18.1][s181]) | C162 |
| `applied` | `none` | `yes` | `orphan` | `match` | `no` | any | unreachable — a row with no `matched_entry` holds no claim that could be orphaned | |
| `applied` | `none` | `yes` | `orphan` | `reject` | any | any | unreachable — a row with no `matched_entry` holds no claim that could be orphaned | |
| `pending`, `skipped`, `rejected`, `unverified`, `applied` | `repaired` | any | any | any | any | any | unreachable — `repaired` names an `approved` row only (*Match*, above): the repair leaves its row `approved`, `apply`'s validation sets `applied_entry` again, and a row with the same columns under another status is `rebound` | |
| `approved` | `repaired` | `no` | any | `keep`, `omitted` | any | any | record the withdrawal of the repair, which G2 refuses where the review did not show the repair (C208): `applied` again, `matched_entry`, `match_source` and `applied_entry` back from `human_correction`, no approval; the claim on the repair's entry released, and the claim on the former entry restored in the state the loaded ledger gives it under the writer lock: live where that entry resolves and passes again, orphaned otherwise (G2 counts both); nothing is written to the ledger (*Open questions*, question 30) | C158, C160, C208 |
| `approved` | `repaired` | `yes` | `orphan` | `keep`, `omitted` | any | any | no-op: a review with the offer `orphan`, whichever orphan of the row it showed, recorded `held_match` `null` and pre-marked nothing (R4), so its `?`, or leaving the row out, leaves the row as it is and withdraws nothing; a row left at `?` keeps the orphan, and matching in the account stays paused ([§8.2][s82]). The no-op records nothing, so L3 does not judge it. The row stays `approved` with the repair, and `decide` reports that the `?`, or leaving the row out, did not withdraw it, as for an `approved` `chosen` or `rebound` row whose claim is orphaned (above; *Open questions*, question 30) | C159, C160 |
| `approved` | `repaired` | `yes` | `other` | `keep`, `omitted` | any | any | exit 5: the claim on the repair's entry was orphaned after the review was written. The review may have pre-marked the repair, so that its `?` is a cleared `m`, or it may have been written before the repair and pre-marked nothing; either way its `?`, or leaving the row out, would withdraw the repair and drop the orphaned claim, and the claim is not dropped ([§8.2][s82]); a review that shows the orphan decides the row (*Open questions*, question 30) | C159 |
| `approved` | `repaired` | `no` | any | `match` | `yes` | any | record the approval: the same rebind seen again ([§8.2][s82]), also where the review holds the match (R4); `approved`; `matched_entry`, `match_source`, `human_correction` and the pause untouched; the entry checked again (G2) | C156, C201 |
| `approved` | `repaired` | `no` | any | `match` | `no` | any | exit 5: a different candidate under a rebound row ([§8.2][s82]) | C157 |
| `approved` | `repaired` | `no` | `other` | `create`, `confirm`, `skip` | any | any | exit 5: clearing the rebind would restore the orphaned claim, and an orphaned row takes only `x`, or `m` under a review that showed the orphan ([§8.2][s82]) | C157 |
| `approved` | `repaired` | `yes` | `other` | `create`, `confirm`, `match`, `skip` | any | any | exit 5: the claim on the repair's entry was orphaned after the review was written, so the review did not show this orphan, and on a `repaired` row a review decides an orphan only where it showed it (L3); a review that shows the orphan decides the row ([§8.2][s82]) | C159, C201 |
| `approved` | `repaired` | any | `orphan` | `create`, `confirm`, `skip` | any | any | exit 5: stage 1 aborts `a` and `s` under the offer `orphan` (K1; [§8.2][s82]) | C157 |
| `approved` | `repaired` | `yes` | `orphan` | `match` | `yes` | any | exit 5: the marked entry is the row's own orphaned entry, edited since the review ([§8.2][s82]) | C159 |
| `approved` | `repaired` | `yes` | `orphan` | `match` | `no` | any | record the repair rebound again before apply ([§8.2][s82]), where the review showed this orphan (L3; G2): `matched_entry` the line's entry, `match_source` `rebound`, the approval; `human_correction` kept whole | C160, C203 |
| `approved` | `repaired` | `no` | any | `reject` | any | any | record `rejected` ([§8.2][s82]): no approval, the claim on the repair's entry released; the ledger stays byte-identical | C161 |
| `approved` | `repaired` | `yes` | `orphan` | `reject` | any | any | record `rejected` ([§8.2][s82]), where the review showed this orphan (L3): no approval, the orphaned claim released; the ledger stays byte-identical | C203 |
| `approved` | `repaired` | `yes` | `other` | `reject` | any | any | exit 5: the claim on the repair's entry was orphaned after the review was written, so the review did not show this orphan, and on a `repaired` row a review decides an orphan only where it showed it (L3), with `x` as with `m`; a review that shows the orphan decides the row ([§8.2][s82]) | C203 |

**Live checks.** These need the loaded ledger, so they are stage 2's
(*Conventions*). Where one fails, the file exits 5 with nothing recorded,
except for the two results L1 names as the row's alone.

- **L1, a created row's accounts.** [§12][s12]'s check that the account of a
  created row marked `a` is open in the ledger, and the checks [§7][s7] and
  [§12][s12] make on an account typed over (R3, *A destination typed over*;
  C142). Two of their results refuse no file, as 0005 states: a trade line's
  fixed clearing destination that the user left untouched and that has
  stopped being open queues that row ([§12][s12], [§18.1][s181]), and a row
  none of whose postings was typed over whose gate result has changed is left
  out and reported ([§7][s7]). The table's `create` rows say what such a row
  records (C142).
- **L2, `u` on an orphaned row.** R5's refusal of `u` on an orphaned row,
  judged on the claim's state under the writer lock, for every status,
  `unverified` and `applied` included (C145, C148). Under the offer
  `orphan`, stage 1 has refused it already (K1).
- **L3, an orphan the review did not show.** On an `applied` row, and on an
  `approved` row whose match is `repaired`, a review decides an orphan only
  where it showed that orphan; a no-op decides nothing. Where the claim of an
  `applied` row, or of an `approved` row whose match is `repaired`, is
  orphaned under the writer lock, a `match` or `reject` whose table cell
  records it is accepted only where the review record holds the offer
  `orphan` and its `orphaned_claim` (R3) is the row's `matched_entry`: the
  claim the review showed orphaned is the one orphaned now. Otherwise the
  file exits 5 (C202, C203). Under any other offer the review of such a row
  was written before the orphan, and the decide table's cells for it already
  refuse every decision that would record, `x` included (C152, C203), so the
  comparison runs under the offer `orphan` only, where it refuses a review
  of an earlier orphan of the same row. L3 judges only the cells that record
  (the repair, the repair rebound again before apply, and `reject`), not the
  same choice seen again on an `applied` row, nor a `repaired` row left at
  `?` or omitted under the offer `orphan` (C159), which record nothing. L3
  is a rule for these two kinds of row, not for the whole decide table: on a
  `pending` or `approved` row whose match is `search`, `chosen` or
  `rebound`, the table's `x` releases an orphaned claim under any offer
  (*Open questions*, question 32), and L3 does not reach such a row whose
  match is `rebound` (question 26).

**File-level rules.** These judge the file's rows together:

- **G1, a group rejection.** `reject` on an `unverified` row takes with it
  every unresolved row that `resolve` would decide together with it, and no
  other row. An unresolved row is one still `unverified`. [§10.4][s104]
  decides together "rows that hold each other, and a trade with its
  settlement rows", and for an S2 trade group ([§18.2][s182]) [§10.3][s103]
  says that "it rejects the group's unresolved rows together, never one
  alone". Two `unverified` rows of one batch **hold each other** where each
  claims an entry that is a hard hold on the other ([§8.2][s82]): an entry
  that enters a screen of the other's create, or that the other matches.
  Only an entry unedited since its row wrote or matched it counts here. G1
  follows such pairs from row to row: a row that holds each other with a row
  G1 takes is taken too. `decide` finds these rows under the writer lock, in
  the loaded ledger, as G2 judges claims: as they stand then, not as they
  stood when the review was written (C172). A row the file omits is one of
  them, and so is a row its review does not list (C47).

  0005 settles no more than that, and G1 does not guess the rest
  (*Open questions*, question 36). The file exits 5 where a row G1 takes is
  linked to an `unverified` row it does not take (C172, C184):
  - by a hard hold in one direction only;
  - through an entry either row claims that was edited since its row wrote
    or matched it, or that can no longer be located (below);
  - or by holding each other from another batch.

  In each of these, 0005 does not say whether `resolve` decides the two rows
  together, nor whether rejecting the row G1 takes releases the link while
  the other row stays `unverified`: a hard hold lasts "until its conflict is
  resolved", and while its entry cannot be located "every possible
  counterpart waits for an attended resolution" ([§8.2][s82]). So G1
  refuses the file rather than guess ([§8.2][s82]: "Ambiguous or absent →
  queue. Never guess."): it neither takes the other row nor rejects the
  first alone. An entry that was edited, or can no longer be located, never
  pairs two rows into a group; where it links a row G1 takes to an
  `unverified` row G1 does not take, it only makes G1 refuse the file
  (exit 5). [§8.2][s82] leaves the footprint of a hold through such an entry
  to the recovery specification ([§10.4][s104]), and G1 reads it so
  (*Open questions*, question 36):
  - An entry is **edited** where Autobook wrote it, its `autobook-id` still
    finds it, and it differs from what staging recorded ([§10.4][s104]). It
    holds what it held when its row wrote or matched it, and also what it
    holds as it stands: an edit never releases a hard hold ([§8.2][s82]).
  - An entry **can no longer be located** where its identity no longer
    resolves in the loaded ledger: a hand-written matched entry whose claim
    is orphaned, since an edit changed its content hash and "Autobook cannot
    tell which entry the edited one is" ([§8.2][s82]); an entry Autobook
    wrote whose `autobook-id` was removed or changed; or a deleted entry. It
    holds every `unverified` row whose source account is an account the
    entry posted to when its row wrote or matched it, and only those rows,
    not every `unverified` row of the book. Claims are per source account; a
    transfer's first side posts in A and in B, and the second side's match
    in B waits on it, so B is in that reach; and an orphaned claim pauses
    matching in its own source account ([§8.2][s82]). Staging recorded those
    accounts then: the approval evidence and check inputs that it keeps with
    the row record them ([§10.4][s104]), and for an entry a rebind recorded
    since `resolve` left the row `unverified`, which no batch journal held,
    the review record that holds the rebind's approval records them: the
    account under which its `shown` lists the entry, and the `account` of the
    entry's line, or for a `(split)` line the accounts of its `postings`
    (R1, R3; C181; *Open questions*, question 35).

  G1 overrides the decide table: for each row it takes that the file leaves
  at `?`, omits or marks `s`, it records, in place of the table's `no-op`,
  what the table records for `reject` on an `unverified` row (C47, C172), and
  `decide` reports each row it rejects that the file does not mark `x`
  (C47). A `create`, `confirm` or `match` on one of these rows contradicts
  the `x`, and the file exits 5, whatever outcome the table gives that row
  (C170). G1 never lifts an `exit 5` (C171). The claims it releases are free
  for G2, like any the file releases.
- **G2, the claims.** For every row whose outcome records a `match` or a
  `confirm`, `decide` checks under the writer lock that the entry's identity
  resolves to exactly one entry in the loaded ledger, that the entry passes
  the row's match predicate and still has the review fingerprint the review
  showed, and that no other row claims it for the row's source account (and
  currency; [§8.2][s82], [§18.1][s181]). That holds also where the row keeps
  a claim it already holds: the same choice or rebind seen again, which
  [§8.2][s82] counts as that row's approval, is checked like a new one. It
  refuses the file where an identical copy has joined the entry, and where
  the user has edited an entry Autobook created, which its `autobook-id`
  still names, so that the claim is not orphaned (C136). Where the outcome
  records a `match` that the review re-asserts, G2 accepts it only where the
  row is still `approved` and holds the match the review held: that entry as
  its `matched_entry`, with the `match_source` that `held_match` records.
  Such a `match` is one decoded from a held match (R4, stage 1), whose entry
  is the held one, or one decoded from `m` on the line `held_match` names
  with `chosen` or `rebound`, the line `review-file` pre-marked, whose entry
  is that line's, whether the `m` was left as written or typed again. Where
  the row no longer holds that match, for example because another file, or
  this one saved with another mark, has decided the row since the review was
  written, the file exits 5 (C205, C206, C207): a review re-asserts only the
  match the row still holds and never chooses it again over a later
  decision, and a review written then shows the row as it is. This refuses
  some files whose rows the table's cells for `match` would record, and
  changes no cell; that refusal is intended, as is the refusal of a held
  match whose claim was orphaned after the review was written (R4, *A match
  held, not marked*). It does not judge an `m` on any other line, and, like
  the rest of G2, it judges only an outcome that records: the same choice
  seen again on an `applied` row is the table's no-op (C206). On an
  `approved` row whose match is `repaired` and whose claim is not orphaned,
  where the outcome records the withdrawal of the repair, G2 accepts it only
  where the review showed the decision the row holds: where the review's
  record holds the row's approval (R3, *What `decide` stores*), as the
  record of the file that recorded the repair, or last saw it again, does
  (C158, C160); or where its `held_match` names, with `rebound`, the line
  whose entry is the row's `matched_entry`, as the record of a later review
  that pre-marked the repair does, saved with the `m` cleared or without the
  row (C158). Otherwise the file exits 5: the review was written before the
  repair, or before a later file saw it again, and a review written now
  shows the repair (C208). For a `match` decoded from a held match, the held
  identity may resolve to at most the held `count` entries, the entry and
  the identical copies of that identity the review showed, and no more, and
  each must still have the held `fingerprint`, which G2 takes from the held
  record, since it names no line; that no other row claims the entry is
  checked as for any `match`. A further copy of that identity, or an edit,
  refuses the file as above (C32, C200, C209). This departs from
  [§8.2][s82] at `decide` only: `apply`, the read-back, recovery and
  `autobook resolve` still require exactly one entry, so [§18.1][s181]
  queues such a row at apply while a copy exists (*Open questions*,
  question 31). For the entry a
  withdrawn rebind restores, which is normally orphaned, it checks only that
  no other row claims it. It checks the rows together: a claim the file
  releases is free, and one it takes, keeps or restores is taken. Where any
  row fails, the file exits 5 (C120, C124, C125, C136, C139). **K2:** a row
  whose claim was released, by `x`, `s` or a create over its match,
  therefore takes a claim again only through this check (C119, C143). G2
  does not check [§10.3][s103] step 3's condition that a `search` match is
  its row's only candidate: `apply` does (C124).
- **G3, a create over a match the review did not show as proposed.** Where
  the table's outcome for a `pending` or `approved` row whose match is
  `search` is `record the create`, with Edited `no`, the row's `held_match`
  is not `search`, and the file types over neither the row's account nor a
  destination posting of its split, the file exits 5, whether or not L1
  queues the row: the create would clear a match the review did not show as
  the row's proposal (C127, C168), also where R2 lets `a` create over identical
  entries. G3 does not reach a `skipped` or `rejected` row (C128), nor an
  `a` whose destination the file types over, whether or not the edit
  changes the row's searches: the table decides that `a` as R3 does, with
  Edited `yes` where the edit changes them and `no` where it changes none,
  as between two accounts that are not the user's own (C129). `apply`
  checks every create again before it books it ([§10.3][s103] step 3).

**Pre-marking on a re-review.** Where a review lists an `approved` row whose
`match_source` is `chosen` or `rebound`, a `repaired` row included,
`review-file` MUST write `m` on the line of that match and `?` on the row line,
and MUST record the line in the row's `held_match` with that `match_source`
(R3). The line of the match is the line of kind `m` that stands for the
recorded entry alone. Where R2 shows the entry on one line with an identical
one, there is none, and `review-file` holds the match instead (below). Where
the row's claim is orphaned, the row is shown orphaned (offer `orphan`), and
`review-file` writes no `m` and records `held_match` `null`. It pre-marks no
`search` match, which `a` on the row line confirms (R1), and no `applied` row
(*Open questions*, question 29); whether it pre-marks an `unverified` row
comes with [#211][i211]. It writes no `u` under a pre-marked row (R5). Saved
unchanged, such a row is decoded `match` on the recorded entry, so Same is
`yes`; with the `m` cleared it is decoded `keep`. That `m`, left as written
or typed again, re-asserts the match the review showed: G2 accepts it only
while the row is still `approved` and holds that match, so where a later
decision has changed the row since the review was written, the file exits
5, and a review written then shows the row as it is (C206, C207). Saved
unchanged, an orphaned row is decoded `keep`, and the table's rows for an
orphaned claim decide it, which drop no claim (*Open questions*, questions
28 and 30). The decide table says what each does (C24 to C34, C123, C159,
C160).

**A match held, not marked.** Where R2 shows the recorded entry of such a
row on one line with an identical entry, `m` on that line would abort (R2),
so no line can carry the match. `review-file` MUST then keep the match
without marking it: it MUST record `held_match` as a held match (R3), with
the row's `match_source`, `rebound` for a `repaired` row; MUST write `?` on
the row line, and no `m` and no `u` on any line of the row (R5); and MUST
write a `#` comment line above the row line. The comment says that the
recorded match is kept, that it is not marked because an identical entry
shares its line, and how the user ends it: by removing the copy and taking a
new review, which marks the match (above), so that clearing its `m`
withdraws it; and, where the row's offer allows `x`, which `no_create` does
not (R6), by `x` on the row, which rejects the row and releases the match
(C32, C204, C209). Where R1 puts a comment directly above that row line, the
comment of a held match goes above that one. Its wording is free, and the
parser takes nothing from it. Saved unchanged, or without the row, such a
row is decoded `match` on the held entry (stage 1), the decision the
unchanged file of a pre-marked row gives, so the decide table's cells for
the same choice or rebind seen again decide it, and G2 accepts the identical
copies of the held identity that the review showed, as many as the held
`count`, each with the held `fingerprint` (C32, C201, C209). An entry of
another identity that shares the line counts for nothing there, so a copy of
the held entry that the review did not show refuses the file even where the
line's number is larger (C209). The row is decoded so also where the claim
is orphaned after the review was written: the decoded `match` then meets the
table's cells for a claim orphaned since the review, as the unchanged file of a
pre-marked row does, which refuse the file where a `keep` would have left
the row as it is. That refusal is intended: the row's claim changed after
the review was written, and a review written then shows the orphan (offer
`orphan`) and decides it (C200, C201). A held match keeps the recorded match
and never chooses it again: where the row no longer holds it, for example
because another file, or this review saved with another mark, has decided
the row since the review was written, G2 refuses the file, and a review
written then shows the row as it is (C205).

**The pause in a review.** Matching in a source account is paused while the
account holds an orphaned claim ([§8.2][s82]), and while it holds a rebind
that `apply` has not validated ([§10.3][s103]). The pause covers the whole
source account ([§8.2][s82]): on a multi-currency source, every currency its
statements carry, not only the currency of the claim that causes it.
`review-file` MUST then write a `#` comment line naming the pause above the
row line of each listed row of that account, in any currency, except a row
whose own claim or rebind causes it; where R1 puts a comment directly above
that row line, the pause comment goes above that one, and above the comment
of a held match too.
Its wording is free, and the parser takes nothing from it (C164 to C167).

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
`rejected` where it is still `rejected` when `decide` runs (R4 decides a row
that another file has decided since the review was written); its candidate
lines may be `-` or `u`. `a` or `s` on its row line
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
otherwise. Under a row it pre-marks (R4) it writes no `u`, since `u` beside
`m` aborts (R1): the pre-marked line carries `m`, and every other line `-`.
Under a row whose match it holds (R4) it writes `-` on every line, since `u`
aborts there too (R4, stage 1).
So on the proposed match's line of an automatic trade match, under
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
where its line is marked `u` in this file. Where the review record's
`held_match` is `chosen` or `rebound`, on a row `review-file` pre-marked or
whose match it holds (R4), a `-` ends no coverage, and only a `u` the user
marks adds to the judgement; under a held match no `u` is accepted (R4,
stage 1). That holds whether or not the saved file still carries the
pre-marked `m`: `review-file` wrote that `-` whatever the judgement covered, so
it says nothing about the judgement. The user ends such coverage through a
review that neither pre-marks the row nor holds its match (C34). The
coverage of every entry on no judgement line is kept unchanged, for example
that of the proposed match of an automatic trade match, whose line allows
only the `u` of R1's create and on which `review-file` always writes `-`
(C108, C109). Where the row has at least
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

**`unverified` rows.** R4 decides an `unverified` row ([§10.4][s104]): the
decide table's rows with Status `unverified`, and the file-level rule G1,
which takes a rejection of one on to the rows `resolve` would decide with it.
Every decision on such a row is staging-only and never part of the write batch
([§10.3][s103]). E4 shows such rows.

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
under that row. R4's cases are C13, C14, C24 to C33, C116 to C169 and C200
to C209, with the example E6 (C209 uses E2). The cases of `unverified` rows,
those of R6 and of G1, are C13, C44 to C48 and C170 to C186, with the example
E4 (C13 and C178 use E6).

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

### E4. `unverified` rows

`apply` replaced the owned file and was interrupted before it marked the batch
applied. The user then added to the owned file a hand-written entry that does
not balance, so no later run could finish or restore the batch, and ran
`autobook resolve BATCH --keep-current`. That entry is a load error the
journal's first load did not report, so the batch assertions fail: "If they
fail, every row of the batch becomes `unverified`" ([§10.4][s104]). Each gets a
new revision and keeps the claim it held; staging keeps that claim with the
row, among the batch journal's check inputs ([§10.4][s104]). The user then
removes the entry that does not balance. The rows of the batch:

- `0b1c2d` and `2d4f6a`, two lines of `Aktiva:Bank:Haushaltskonto`, a
  single-currency account that is not a settlement account, each of
  −64,30 EUR, dated 2026-09-01 and 2026-09-02, approved as creates to
  `Ausgaben:Lebensmittel`. Their offer is `no_chosen_match`. The entry each row
  wrote is a candidate of the other, at its amount and in its window, so the two
  rows hold each other ([§8.2][s82]) and `resolve` decides them together
  ([§10.4][s104]);
- `1c3e5a`, a line of the multi-currency source `Aktiva:Bank:Waehrungskonto`
  of −30,00 EUR dated 2026-09-05, matched with `m` to a hand-written entry, X
  (`chosen`). A second hand-written entry, Y, passes its match predicate. Its
  offer is `full`. X's other posting is to `Ausgaben:Freizeit` and Y's to
  `Ausgaben:Lebensmittel`, as their lines show: expense accounts, neither of
  them the source account of a row of E4;
- `3b5d7f`, a trade line of the settlement account
  `Aktiva:Zweitbroker:Verrechnung` of −120,00 EUR dated 2026-09-08, confirmed
  as the match of a hand-written purchase, T, booked to its clearing account
  `Aktiva:Zweitbroker:Clearing` (`search`). Its offer is `full`.

U1 is the first review written after that. Every row line is `?` and every
candidate line `-`; no judgement is recorded, so no line carries `u` (R5).
Under each of `0b1c2d` and `2d4f6a` the block shows the entry the other row
wrote, which is its candidate, as *Conformance* requires; under `1c3e5a` and
`3b5d7f` it shows X and Y, and T, which the cases mark. What else a review
shows under an `unverified` row is [#211][i211]'s.

```
# autobook-review 01K1A2B3C4D5E6F7G8H9J0KMNP
0b1c2d                    ?   2026-09-01    -64,30 EUR   Ausgaben:Lebensmittel        MUSTERMARKT
0b1c2d.m6e8a0c2e4b57      -   2026-09-02    -64,30 EUR   Ausgaben:Lebensmittel        Mustermarkt
2d4f6a                    ?   2026-09-02    -64,30 EUR   Ausgaben:Lebensmittel        MUSTERMARKT
2d4f6a.m7f9b1d3f5c68      -   2026-09-01    -64,30 EUR   Ausgaben:Lebensmittel        Mustermarkt
1c3e5a                    ?   2026-09-05    -30,00 EUR   Ausgaben:Freizeit            ZETA MARKT
1c3e5a.m2a4c6e8b0d13      -   2026-09-04    -30,00 EUR   Ausgaben:Freizeit            Zeta Markt
1c3e5a.m3b5d7f9c1e24      -   2026-09-06    -30,00 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
3b5d7f                    ?   2026-09-08   -120,00 EUR   Aktiva:Zweitbroker:Clearing  KAUF MUSTER ETF
3b5d7f.m4c6e8a0d2f35      -   2026-09-08   -120,00 EUR   Aktiva:Zweitbroker:Clearing  Kauf Muster ETF
```

Each case of E4 starts from the state in which U1 is written, unless it says
otherwise. In a file a case saves, a row the case does not change stays as
written.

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

### E6. Decisions over time

`b8d1c4` is a line of `Aktiva:Bank:Girokonto`, a single-currency account that
is not a settlement account, of −23,40 EUR dated 2026-10-05, classified to
`Ausgaben:Lebensmittel`. Its one match candidate is P, a hand-written entry of
−23,40 EUR to `Ausgaben:Lebensmittel` dated 2026-10-04, so `match_existing`
has matched it to P, with `match_source` `search` ([§8.2][s82]), and it is
pre-marked `a`. It is no trade line, so its offer is `no_chosen_match` (R1),
and its `held_match` names P's line. `c9e2d5` and `d3f1a8` are lines of the
multi-currency source `Aktiva:Bank:Waehrungskonto`, whose statements carry
EUR and GBP, of −75,00 EUR each, dated 2026-10-07 and 2026-10-08 and
classified to `Ausgaben:Freizeit` and `Ausgaben:Lebensmittel`. Each sees two
hand-written entries in its match window: Q, −75,00 EUR to
`Ausgaben:Freizeit` dated 2026-10-06, and R, −75,00 EUR to
`Ausgaben:Lebensmittel` dated 2026-10-08. No line of such an account is
matched automatically or pre-marked `a` ([§7][s7]), so both are `?`, with the
offer `full` and `held_match` `null`. The first review, F1:

```
# autobook-review 01K0A1B2C3D4E5F6G7H8J9KMNP
b8d1c4                    a   2026-10-05    -23,40 EUR   Ausgaben:Lebensmittel        MUSTERMARKT
b8d1c4.m5e2a7c9f0d14      -   2026-10-04    -23,40 EUR   Ausgaben:Lebensmittel        Mustermarkt
c9e2d5                    ?   2026-10-07    -75,00 EUR   Ausgaben:Freizeit            ZETA MARKT
c9e2d5.m2c8f4a6e1b97      -   2026-10-06    -75,00 EUR   Ausgaben:Freizeit            Zeta Markt
c9e2d5.m8a1d6c3f5e20      -   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
d3f1a8                    ?   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        ZETA MARKT
d3f1a8.m2c8f4a6e1b97      -   2026-10-06    -75,00 EUR   Ausgaben:Freizeit            Zeta Markt
d3f1a8.m8a1d6c3f5e20      -   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
```

F2 is written while every row is still `pending`, after the user has edited
P's account to `Ausgaben:Freizeit` (the entry P'). `b8d1c4`'s claim is
orphaned, so matching in `Aktiva:Bank:Girokonto` is paused ([§8.2][s82]) and
the row's offer is `orphan`. F2 lists `c9e2d5` and `d3f1a8` as F1 does, and
`b8d1c4` as:

```
# autobook-review 01K0B2C3D4E5F6G7H8J9KMNPQR
b8d1c4                    ?   2026-10-05    -23,40 EUR   (orphaned match)             MUSTERMARKT
b8d1c4.m6f0c2e8a4b71      -   2026-10-04    -23,40 EUR   Ausgaben:Freizeit            Mustermarkt
```

F3 is written once F1, saved with `m` on `c9e2d5.m2c8f4a6e1b97`, has
recorded a chosen match on Q for `c9e2d5`, and the user has then edited Q's
account to `Ausgaben:Haushalt` (the entry Q'). `c9e2d5`'s claim is orphaned,
so matching in `Aktiva:Bank:Waehrungskonto` is paused, in GBP as in EUR,
since [§8.2][s82] pauses the whole source account, and the row's
offer is `orphan`. F3 lists `b8d1c4` as F1 does, and the other two rows as:

```
# autobook-review 01K0C3D4E5F6G7H8J9KMNPQRST
c9e2d5                    ?   2026-10-07    -75,00 EUR   (orphaned match)             ZETA MARKT
c9e2d5.m4d9b1f7c3a86      -   2026-10-06    -75,00 EUR   Ausgaben:Haushalt            Zeta Markt
c9e2d5.m8a1d6c3f5e20      -   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
#   matching is paused in this account: a matched entry changed
d3f1a8                    ?   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        ZETA MARKT
d3f1a8.m4d9b1f7c3a86      -   2026-10-06    -75,00 EUR   Ausgaben:Haushalt            Zeta Markt
d3f1a8.m8a1d6c3f5e20      -   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
```

F7 is written once F1, saved with `m` on `c9e2d5.m2c8f4a6e1b97`, has recorded
that chosen match on Q, with Q unchanged. F7 lists `b8d1c4` and `d3f1a8` as F1
does, and `c9e2d5` with that match pre-marked (R4):

```
# autobook-review 01K0D4E5F6G7H8J9KMNPQRSTVW
c9e2d5                    ?   2026-10-07    -75,00 EUR   Ausgaben:Freizeit            ZETA MARKT
c9e2d5.m2c8f4a6e1b97      m   2026-10-06    -75,00 EUR   Ausgaben:Freizeit            Zeta Markt
c9e2d5.m8a1d6c3f5e20      -   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
```

F8 is written once C14's first file has been recorded and applied and the user
has then edited Q (the entry Q'). `c9e2d5` is `applied` and its claim
orphaned, so F8 lists `c9e2d5` and `d3f1a8` as F3 does.

F9 is written once C153 has recorded the repair and the user has then edited
Q' (the entry Q''). The claim of `c9e2d5`, `approved` with the repair, is
orphaned, so F9 lists it with the offer `orphan`, the lines of Q'' and R and
no `m` (R4), and lists `d3f1a8` with those two lines as well. F8's review
record names Q as the orphaned claim it shows (`orphaned_claim`, R3), and
F9's names Q'.

F10 is written once F1, saved with `m` on `c9e2d5.m2c8f4a6e1b97`, has
recorded that chosen match on Q, and the user has then added an identical
copy of Q. R2 shows Q and its copy on one line, so no line stands for Q
alone, and `review-file` holds the match (R4, *A match held, not marked*).
F10 lists `b8d1c4` as F1 does, `d3f1a8` with Q and its copy on one line as
well, and `c9e2d5` as:

```
# autobook-review 01K0E5F6G7H8J9KMNPQRSTVWXY
#   match kept, not marked: an identical entry shares its line; x rejects the row; to withdraw the match, remove the copy and review again
c9e2d5                    ?   2026-10-07    -75,00 EUR   Ausgaben:Freizeit            ZETA MARKT
#   2 identical entries
c9e2d5.m2c8f4a6e1b97      -   2026-10-06    -75,00 EUR   Ausgaben:Freizeit            Zeta Markt
c9e2d5.m8a1d6c3f5e20      -   2026-10-08    -75,00 EUR   Ausgaben:Lebensmittel        Zeta Markt Imbiss
```

No statement re-proposes a row in E6, so each of its files stays the current
review of the rows it lists, unless a case gives a row a new revision (C13).
Each case of E6 starts from the state in which
F1 was written, unless it says otherwise. In a file a case saves, a row the
case does not mark is `?`, except in a file saved as written.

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
| C13 | R4 | E6: F1 saved with `a` on `d3f1a8` (a create) was recorded; `apply --from` that file was interrupted after it had replaced the owned file, the user then edited the entry it wrote, and `autobook resolve --keep-current` left `d3f1a8` `unverified`, with a new revision ([§10.4][s104]). F1 saved again with `?` on `d3f1a8`. F6, a review written after that, lists `d3f1a8` with the offer `full` and `held_match` `null`, and under it the candidate line `d3f1a8.m8a1d6c3f5e20` (R) as F1 shows it, R being still unclaimed (what else it shows for an `unverified` row is [#211][i211]'s); F6 saved with `?` on `d3f1a8`; without the row; with `s` on it; with `a` on it, its destination as recorded; with `m` on `d3f1a8.m8a1d6c3f5e20` (R); with `x` on it | F1: exit 3, `d3f1a8`'s revision has changed since F1 was written ([§10.3][s103]). F6: the first three accepted, `d3f1a8` unchanged; with `a`: accepted, a reapproval of the create, `d3f1a8` still `unverified`; with `m`: exit 5, a row is never both matched and created; with `x`: accepted, `rejected`, with a new revision, its claim released and its entry left as the user's. The ledger is byte-identical throughout |
| C14 | R4 | E6: F1 saved with `a` on `b8d1c4` (a confirm) and `m` on `c9e2d5.m2c8f4a6e1b97` (Q) was recorded and applied, and then F1 saved with `a` on `d3f1a8` (a create) was recorded and applied too. Then: each of those two files again (retries); the second with `d3f1a8`'s account typed over to `Ausgaben:Haushalt`; F1 with `x` on `c9e2d5`; with `s` on it; with `m` on `c9e2d5.m8a1d6c3f5e20` (R); and the first file again after the user has edited P | the retries: accepted, nothing changes (the same confirm, match and create seen again); the next four: exit 5, another decision on an `applied` row; after the edit of P: accepted, nothing changes, and `b8d1c4`'s claim stays orphaned |
| C15 | R5 | E1, first file, with `x` on `4b7a10`, `4b7a10.m3fa9c2e1b7d0` `-` and `4b7a10.m71d2e05c9a4b` `u` | exit 5: no `u` on an orphaned row |
| C16 | R2 | two entries with one review fingerprint under a row | `review-file` writes one candidate line, with the number 2 |
| C17 | R2 | E2 with `m` on `a07c31.mb44d0e91f2a6` | exit 5 |
| C18 | R2 | E2: what `review-file` writes and records for `c5d6e7` | offer `no_create_multi`, with the no-create comment directly above its row line; one candidate line, with the number 2; its `entries` holds two elements, each with `count` 1, with one fingerprint and two different identities |
| C19 | R2 | E2 with `m` on `c5d6e7.m6a3f9e2d8c14` (equal fingerprints, different canonical identities, each identity resolving to exactly one entry, neither claimed for the source account and currency). The offer `no_create_multi` allows `m` on a line of kind `m` (R6), so only R2 can make it abort | exit 5: the line does not name exactly one entry (R2) |
| C20 | R2 | E2 with `m` on the destination-only `6f2e88.e17c3a9d05b28` | exit 5 |
| C21 | R2 | E2 with `a` on `6f2e88`, its candidate lines `-` | approved create; the destination-only entry is in `shown.exact` under `Aktiva:Bank:Girokonto` |
| C22 | R3 | `a` on a trade line proposed with no candidate | empty set: `approved.decision` `create`, `shown.exact` present with `"entries": []` |
| C23 | R3 | the same row saved `?` | none: `approved` is `null` |
| C24 | R4 | E6: what `review-file` writes and records for F7 | `c9e2d5`'s row line `?`, `m` on `c9e2d5.m2c8f4a6e1b97` (Q) and `-` on `c9e2d5.m8a1d6c3f5e20`; offer `full`; `held_match` `{"line": "m2c8f4a6e1b97", "match_source": "chosen"}`. `d3f1a8`, which is `pending`: both lines `-`, `held_match` `null` |
| C25 | R4 | F7 saved as written | accepted: `c9e2d5` stays `approved` with its chosen match on Q; its approval is now in F7's review record, and `null` in F1's |
| C26 | R4 | F7 with the `m` on `c9e2d5.m2c8f4a6e1b97` cleared | accepted: `c9e2d5` `pending`, no approval, its match cleared and Q released |
| C27 | R4 | after C1: what the next `review-file` writes and records for E1's three rows | each row line `?`; `m` on `4b7a10.m3fa9c2e1b7d0`, `8c01d2.m5e0b77c4a912` and `e93f05.m5e0b77c4a912`, every other candidate line `-`; `held_match` names those lines, with `rebound`, `chosen` and `chosen`; `4b7a10`'s offer is `no_chosen_match`, and no pause comment stands above it, since its own rebind pauses the account |
| C28 | R4 | C27's file saved as written | accepted: every row keeps its match and stays `approved`, with its approval in C27's review record; `4b7a10` stays `rebound`, its `human_correction` as C1 left it, no orphaned claim restored; the pause is unchanged |
| C29 | R4 | C27's file with the `m` on `4b7a10.m3fa9c2e1b7d0` cleared | accepted: `4b7a10` `pending`, no approval, its former `matched_entry` back from `human_correction` and that claim orphaned again, so `Aktiva:Bank:Girokonto` stays paused |
| C30 | R4 | C27's file with the `m` under `4b7a10` moved to `4b7a10.m71d2e05c9a4b` | exit 5: under `no_chosen_match`, `m` is legal only on the pre-marked line (R1) |
| C31 | R4 | E1, first file, in a variant whose ledger also holds a third hand-written entry in `4b7a10`'s window, `Aktiva:Bank:Girokonto  -18,50 EUR` and `Aktiva:Bank:Pfundkonto  15,80 GBP @@ 18,50 EUR`, recorded as in C1; what the next `review-file` writes for `4b7a10`, and that file saved as written | offer `fx_confirmation`; `m` on `4b7a10.m3fa9c2e1b7d0`, whose `fx_offered` is `false`, and `held_match` names it with `rebound`; saved as written: accepted, the rebind's approval (R1: the pre-marked line takes `m`) |
| C32 | R4 | E6: what `review-file` writes and records for `c9e2d5` in F10. Then F10 saved as written; F10 without `c9e2d5`; F10 with `x` on `c9e2d5`; and F10 with `u` on `c9e2d5.m2c8f4a6e1b97` | Q and its copy on one line with the number 2 (R2), marked `-`; no `m`; the row line `?`, with the comment of a held match above it, which names the removal of the copy and `x`, since the offer `full` allows `x`; offer `full`; `held_match` `{"line": null, "match_source": "chosen", "entry": …, "fingerprint": …, "count": 2}`, with Q's identity and fingerprint, and the `count` 2 since Q and its copy share one identity: no line stands for Q alone. Saved as written, and without the row: accepted each time, `c9e2d5` stays `approved` with its chosen match on Q and its claim, its approval now in F10's review record (the same choice seen again; G2 accepts the copy F10 showed), and `apply` queues it while the copy exists ([§18.1][s181]). With `x`: accepted, `rejected`, no approval, Q released. With `u`: exit 5, at stage 1 |
| C33 | R4 | after C117: what the next `review-file` writes and records for `b8d1c4`, whose match is a `search` one. And, after C14's first file was recorded and applied: what a review that lists `c9e2d5`, now `applied`, writes and records | the first: no `m`: P's line `-`; `held_match` `{"line": "m5e2a7c9f0d14", "match_source": "search"}`. The second: both candidate lines `-`, `held_match` `null`: an `applied` row is not pre-marked (*Open questions*, question 29) |
| C34 | R5 | E3, second file, the first review of `6d7e8f`, whose offer `no_create` allows `m` and `u` on all its lines (R6, R5). After it was written, the user books N, a third hand-written entry of −40,00 EUR to `Ausgaben:Haushalt` dated 2026-08-22, in `6d7e8f`'s match window: every later review of the row shows N on a line of its own, and the first review shows none. The first review saved with `m` on `6d7e8f.m9c1e3a5b7d28`. G, a review written then, again with the offer `no_create`, pre-marks that line and writes `-` on the other two: G saved with the `m` cleared and `u` on N's line; then G saved as written; then the first review saved again with `m` on `6d7e8f.m9c1e3a5b7d28`. H, a review written after that, pre-marks the same line and writes `-` on the other two, N's line included, whose entry the judgement covers: H saved as written; then H with its `m` cleared. J, a review written after that, pre-marks nothing, since `6d7e8f` is `pending`, and writes `u` on N's line: J saved with that `u` cleared | in turn: accepted, `6d7e8f` `approved` with its chosen match; accepted, the match withdrawn and the judgement covering N; exit 5 (G2): the row no longer holds the match G pre-marked, so G's `m` does not choose it again, and nothing is recorded; accepted, the chosen match recorded again and N still covered: the first review has no line for N, so it leaves N's coverage as it is (R5). For H: accepted, the approval and the judgement unchanged: H pre-marked the row, so its `-` ends no coverage; then accepted, the match withdrawn and the judgement kept, although H no longer carries the `m`. For J: accepted, the judgement ended, `unrelated` `null` in every review record: J pre-marks nothing, so its `-` on a judgement line ends the coverage |
| C35 | R5 | E3, `u` on the evidence-only row `d41e90` | stays `rejected`; the entry recorded under `unrelated` |
| C36 | R5 | E3, `u` on the FX-held row `77b3c5` | status unchanged, nothing created; the entry recorded under `unrelated` |
| C37 | R5 | E3 with `a` on `d41e90` and its candidate line `-` | exit 5 |
| C38 | R5 | E3 with `s` on `d41e90` and its candidate line `-` | exit 5 |
| C39 | R5 | after C35, an identical second copy of the judged entry appears | the next review shows one line for both, marked `-`: the judgement covers a count of 1 |
| C40 | R5 | E3: what `review-file` records for `3e4f5a`, rejected and FX-held | offer `evidence_only`, not `no_create`; the evidence-only comment above it |
| C41 | R5 | E3 with `m` on `3e4f5a.m0f5c8b3e6a27` | exit 5: a rejected row never becomes a match |
| C42 | R5 | E3 with `s` on `3e4f5a` | exit 5 |
| C43 | R5 | E3 with `u` on `3e4f5a.m0f5c8b3e6a27` | stays `rejected`, nothing created; the entry recorded under `unrelated` |
| C44 | R6 | U1 saved as written | accepted: nothing is recorded for any row. Each stays `unverified`, with its claim and any match; the ledger is byte-identical |
| C45 | R6 | U1 with `m` on `1c3e5a.m2a4c6e8b0d13` (X); and, instead, U1 with `a` on `0b1c2d` | accepted each time. The first: a reapproval of `1c3e5a`'s chosen match on X. The second: a reapproval of the create of `0b1c2d`. Each comes with the approval of R3 in U1's record; every row stays `unverified`, and the ledger is byte-identical |
| C46 | R6 | U1 with `s` on `0b1c2d` and `1c3e5a` deleted with its lines. And, in a variant in which `0b1c2d` was approved as a create into `Aktiva:Bank:Tagesgeld`, an asset account of the user's with no admitted statements, opened for EUR: after U1 is written the user removes the currency from that `open` directive, and U1 is saved with `a` on `0b1c2d` | accepted each time: nothing is recorded for these rows, which stay `unverified`, with their claim and any match. In the variant the gate's result is not the one U1 showed, so the row is left out and reported (L1; [§7][s7]) |
| C47 | R4 | U1 with `x` on `0b1c2d` and `2d4f6a` deleted with its line. And, instead, W, a review written with U1 that lists `0b1c2d` alone, saved with `x` on it | exit 0 each time: `0b1c2d` and `2d4f6a` are both `rejected`, each with a new revision and no approval, its claim released and its entry left as the user's (G1), also where W does not list `2d4f6a`; `decide` reports that the `x` on `0b1c2d` rejected `2d4f6a` too. The ledger is byte-identical |
| C48 | R4 | a second review of E4's rows, V, is written with U1; after C47, V saved with `a` on `2d4f6a` and `0b1c2d` deleted with its line | exit 3: `2d4f6a`'s revision has changed since V was written ([§10.3][s103]); nothing is recorded and the ledger is byte-identical |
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
| C116 | R3 | E6: what `review-file` records for the rows of F1 | `b8d1c4`: offer `no_chosen_match` and `held_match` `{"line": "m5e2a7c9f0d14", "match_source": "search"}`, although it is no trade match; `c9e2d5` and `d3f1a8`: offer `full` and `held_match` `null` |
| C117 | R4 | F1 saved as written; then `apply --from` that file | `b8d1c4`: a confirm, `approved`, `matched_entry` P, `match_source` `search`, with the approval; `c9e2d5` and `d3f1a8` stay `pending`. `apply --from` reads `b8d1c4` as the same confirm |
| C118 | R4 | F2 with `a` on `b8d1c4`; again with `s` on it; again with `u` on `b8d1c4.m6f0c2e8a4b71`, the row line `?`; and F2 as written | the first three: exit 5, at stage 1 (K1); the last: accepted, `b8d1c4` stays `pending`, its claim orphaned |
| C119 | R4 | F1 with `x` on `c9e2d5`, recorded; then F1 with `m` on `c9e2d5.m2c8f4a6e1b97` (Q) | accepted both times: `rejected`, no approval; then `approved`, a chosen match on Q, its claim taken again (K2) |
| C120 | R4 | as C119, but between the two files `e4a2b6`, a line of `Aktiva:Bank:Waehrungskonto` of −75,00 EUR dated 2026-10-09 that was staged after F1 was written, has been matched to Q with `m` in a later review | the second file: exit 5 (G2): Q is claimed by `e4a2b6` |
| C121 | R4 | F1 with `m` on `c9e2d5.m2c8f4a6e1b97` (Q), recorded; the user then edits Q. Then that file again; F1 with `m` on `c9e2d5.m8a1d6c3f5e20` (R); with `a` on `c9e2d5`; with `s` on it | exit 5 each time: the claim was orphaned after F1 was written |
| C122 | R4 | as C121 up to the edit; then F1 with `x` on `c9e2d5` | accepted: `rejected`, no approval, the orphaned claim released |
| C123 | R4 | as C121 up to the edit; then F1 with `?` on `c9e2d5`; again without the row | accepted, and `c9e2d5` unchanged both times: `approved`, with its approval, its claim orphaned. `decide` reports that the `?`, and then leaving the row out, did not clear `c9e2d5`'s match (*Open questions*) |
| C124 | R4 | F1 is written; the user then adds an identical second copy of Q, and F1 is saved with `a` on `b8d1c4` and `m` on `c9e2d5.m2c8f4a6e1b97` (Q). In another variant, the user books P2 after F1 was written, a second entry of −23,40 EUR from `Aktiva:Bank:Girokonto` to `Ausgaben:Lebensmittel` dated 2026-10-06 with another narration, and F1 is saved as written | the first: exit 5 (G2): Q's identity resolves to two entries, and `b8d1c4`'s confirm is not recorded either. The second: accepted, a confirm of P; `apply` later queues `b8d1c4`, whose search finds P and P2 ([§10.3][s103] step 3) |
| C125 | R4 | F1 with `m` on `c9e2d5.m2c8f4a6e1b97` (Q), recorded; then F1 with `?` on `c9e2d5` and `m` on `d3f1a8.m2c8f4a6e1b97` (Q) | accepted: `c9e2d5` `pending`, no approval, its match cleared and Q released; `d3f1a8` `approved`, a chosen match on Q: G2 counts the release |
| C126 | R4 | F1 saved in turn with: `a` on `c9e2d5`; `m` on `c9e2d5.m2c8f4a6e1b97` (Q); the same again; `m` on `c9e2d5.m8a1d6c3f5e20` (R); `a` on `c9e2d5`; `?` on it | in turn: an approved create, bound to the candidates shown; a chosen match on Q, the create replaced; the same choice seen again, that row's approval; a chosen match on R, Q released; an approved create, R released; `pending`, no approval |
| C127 | R4 | the user adds an identical copy of P; F4, a review written then, shows P and the copy on one line under `b8d1c4` (R2), so its `held_match` is `null`. F4 saved with `a` on `b8d1c4` while the row is `pending`; and again after F1, saved as written before the copy was added, has left the row `approved` | exit 5 both times (G3) |
| C128 | R4 | F4 saved with `s` on `b8d1c4`, then with `a` on it; and with `x`, then with `a` | accepted each time: `skipped`, then an approved create, the `search` match cleared; `rejected`, then the same |
| C129 | R4 | F4 with `a` on `b8d1c4` and its account typed over to `Aktiva:Bank:Tagesgeld`, an EUR account of the user's that the review did not search for that row, while the row is `pending`. And the same with the account typed over to `Ausgaben:Haushalt` instead, an expense account open on the row's date: an edit between two accounts that are not the user's own changes no search (R3) | the first: accepted, with Edited `yes`: no approval; `b8d1c4` stays `pending`, queued with the edit (R3); its `search` match stays; nothing created. The second: accepted, with Edited `no`: `decide` records the `a` as usual (R3), so `b8d1c4` is an approved create to `Ausgaben:Haushalt`, with the approval, its `search` match cleared and released. G3 refuses neither: the file types over the row's account, which C127's `a` does not |
| C130 | R4 | F1 with `m` on `c9e2d5.m2c8f4a6e1b97` (Q), recorded: a chosen match, under [§8.2][s82]'s exemption for a line of a multi-currency source account. The user edits Q, F3 is written, and the user then reverts the edit, so the claim is no longer orphaned. F3 with `m` on `c9e2d5.m8a1d6c3f5e20` (R); and F3 with `m` on `c9e2d5.m4d9b1f7c3a86` (Q') | the first: accepted, a chosen match on R, with the approval, Q released. The second: exit 5 (G2): Q' no longer exists |
| C131 | R4 | F2 with `x` on `b8d1c4`, recorded; then F2 with `m` on `b8d1c4.m6f0c2e8a4b71` (P') | `rejected`, the orphaned claim released; then exit 5: the orphan F2 showed has gone, and `b8d1c4`'s match is not `chosen` |
| C132 | R4 | C6's file, recorded; then that file with `m` on the proposed match's line, the row line `?` | accepted: a chosen match on the same entry, `match_source` `chosen`, with the approval |
| C133 | R4 | F1 saved as written and recorded (C117); the user then edits P. F1 saved as written again; and again with `b8d1c4`'s account typed over to `Aktiva:Bank:Tagesgeld`. And C6's file, recorded, after the user has edited its proposed match: saved again; and with `m` on the proposed match's line, the row line `?` | exit 5 each time: the claim was orphaned after the review was written |
| C134 | R4 | after C117: F1 with `?` on `b8d1c4`; again without the row; and, after C117 and an edit of P, F1 with `?` on `b8d1c4` | accepted each time: `pending`, no approval; the `search` match and its claim stay, orphaned in the last |
| C135 | R4 | F3 with `m` on `c9e2d5.m8a1d6c3f5e20` (R) | accepted, a rebind: `approved`, `matched_entry` R, `match_source` `rebound`, `applied_entry` cleared, with the approval; `human_correction` keeps Q's identity |
| C136 | R4 | after C135: F3 again; and a later review of `c9e2d5` (offer `full`) with `m` on R. After C135 and an identical second copy of R that the user adds: F3 again. And E2, in a variant whose ledger lacks the hand-written copy under `c5d6e7`, so that `c5d6e7.m6a3f9e2d8c14` stands for the entry Autobook created alone: saved with `m` on that line, the other rows `?`, and recorded; the user then edits that entry's narration, and the same file is saved again | the first two: accepted, that row's approval; `matched_entry`, `match_source`, `human_correction` and the pause unchanged. With R copied: exit 5 (G2): the rebind is held already, but R's identity now resolves to two entries. In E2's variant: a chosen match whose `matched_entry` is that entry's `autobook-id`; then exit 5 (G2): the `autobook-id` still names that one entry, so the claim is not orphaned ([§8.2][s82]) and the `m` is the same choice seen again, but the entry no longer has the review fingerprint the review showed |
| C137 | R4 | after C135: F3 with `m` on `c9e2d5.m4d9b1f7c3a86` (Q'); and F3 with `x` on `c9e2d5`, recorded, then F3 with that `m` | exit 5; then `rejected`, then exit 5: a different candidate under a rebound row |
| C138 | R4 | after C135, a later review of `c9e2d5` (offer `full`, its `m` on R pre-marked) saved with that `m` cleared and `a` on it; again with `s` on it in place of `a`. And F2 with `m` on `b8d1c4.m6f0c2e8a4b71` (P'), recorded, then F1 saved as written, whose `a` on `b8d1c4` is a confirm of P | exit 5 each time (*Open questions*) |
| C139 | R4 | after C135: F3 with `?` on `c9e2d5`; again without the row. And, from C135's state, the user reverts the edit of Q; then F1 with `?` on `c9e2d5` and `m` on `d3f1a8.m2c8f4a6e1b97` (Q) | accepted: `pending`, no approval; `matched_entry` Q's identity again, from `human_correction`, its claim orphaned again, R released. Then exit 5 (G2): the withdrawal restores Q, which the same file takes for `d3f1a8` |
| C140 | R4 | after C135, the user edits R. Then, each from that state: F3 with `?` on `c9e2d5`; F3 with `x` on it; F3 with `m` on `c9e2d5.m8a1d6c3f5e20` (R); F1 with `m` on `c9e2d5.m8a1d6c3f5e20` (R); F3 with `m` on `c9e2d5.m4d9b1f7c3a86` (Q') | in turn: accepted, `c9e2d5` unchanged, and `decide` reports that the `?` did not clear its match; `rejected`, the orphaned claim released; exit 5; exit 5; exit 5: a different candidate under a rebound row, although F3 shows `c9e2d5` orphaned: the claim F3 showed orphaned was the one on Q, not the one on R (*Open questions*) |
| C141 | R4 | F1 with `s` on `b8d1c4`, and again; then with `x` on it. F1 with `x` on `c9e2d5`, and again; then with `s` on it. And after C117, F1 with `s` on `b8d1c4` | in turn: `skipped`, no approval, the claim released; nothing changes; `rejected`. `rejected`, no approval; nothing changes; `skipped`. `skipped`, no approval, the claim released |
| C142 | R4 | F1 with `a` on `c9e2d5` and its account typed over from `Ausgaben:Freizeit` to `Ausgaben:Vereine`, an expense account closed on 2026-09-30. And C22's file after the trade line's clearing account has been closed, its fixed destination left untouched | the first: exit 5 (L1): the account is not open on the row's date; the second: accepted, and that row alone is queued (L1; [§12][s12], [§18.1][s181]): `pending`, with no approval, the rest of the file recorded |
| C143 | R4 | after C141 has left `b8d1c4` `skipped`, F1 saved as written; and after C7, C7's file with that `u` cleared | accepted each time: a confirm: `approved`, `matched_entry` the proposed match, `match_source` `search`, its claim taken again (K2) |
| C144 | R4 | after C117, F1 with `a` on `b8d1c4` and its account typed over to `Aktiva:Bank:Tagesgeld`; and the same file after C141 has left `b8d1c4` `skipped` | accepted: `pending`, no approval, queued with the edit; the `search` match stays. Then: `pending`, no approval, queued with the edit; the match cleared |
| C145 | R4 | C108's row, after C9's file saved with `a` on it (a confirm) was recorded and applied, and the user has then edited C108's entry P; C108's file saved as written | exit 5 (L2): the claim is orphaned, so R5 refuses the `u` on F |
| C146 | R4 | a variant of F2 that also lists `f5a3c7`, a line of `Aktiva:Bank:Girokonto` of −12,00 EUR dated 2026-10-20, queued "a matched entry changed" ([§8.2][s82]) with its one match candidate S, a hand-written entry of −12,00 EUR to `Ausgaben:Lebensmittel` dated 2026-10-19 (offer `no_chosen_match`, `held_match` `null`); saved with `a` on `f5a3c7` | accepted: `f5a3c7` an approved create, bound to S as shown; `b8d1c4` stays `pending`, its claim orphaned: the pause changes no outcome of `decide` |
| C147 | R4 | F2 with `m` on `b8d1c4.m6f0c2e8a4b71` (P'), recorded; then F2 with `x` on `b8d1c4`. From that state: F2 as written; F2 with that `m` again; and, after the user reverts the edit of P, F1 saved as written | a rebind to P', then `rejected`. Then, in turn: nothing changes; `approved` again, still `rebound`, its claim taken again (K2); a confirm of P: `approved`, `matched_entry` P, `match_source` `search` |
| C148 | R4 | C108's file saved again after the user has edited C108's entry P, the row still `pending` | exit 5 (L2): the claim is orphaned, so R5 refuses the `u` on F |
| C149 | R4 | F1 with `x` on `c9e2d5`, recorded. F5, a review written then, lists `c9e2d5` with the offer `evidence_only`, shown again because its same-amount exact candidates defer a closing balance, like E3's `3e4f5a`. F1 with `m` on `c9e2d5.m2c8f4a6e1b97` (Q), recorded; then F5 with `?` on `c9e2d5`; or F5 with `x` on it | `rejected`; then `approved`, a chosen match on Q; then, in turn: `pending`, no approval, the match cleared and Q released; `rejected`, no approval, Q released |
| C150 | R4 | F1 and F4 are written as in C127, F4 while the ledger held an identical copy of P, so its `held_match` for `b8d1c4` is `null`; the copy is removed, and F1 saved as written is recorded and applied. Then F4 saved with `a` on `b8d1c4` | exit 5: F4 reads that `a` as a create, not as the confirm the row was applied with |
| C151 | R4 | C7's file (`a` with `u` on the proposed match's line, a create) recorded and applied. Then C7's file again; and C6's file (the same `a` without the `u`, a confirm) | the first: accepted, nothing changes (the create seen again); the second: exit 5 |
| C152 | R4 | after C14's first file was recorded and applied, the user edits P. Then F1 with `?` on `b8d1c4`; again without the row; with `x` on it | accepted twice, `b8d1c4` stays `applied` with its claim orphaned; then exit 5: F1 did not show the orphan |
| C153 | R4 | from the state in which F8 is written, F8 with `m` on `c9e2d5.m4d9b1f7c3a86` (Q') | accepted, the repair: `c9e2d5` `approved`, `matched_entry` Q', `match_source` `rebound`, `applied_entry` cleared, with the approval; `human_correction` keeps Q's identity, `chosen` and the former `applied_entry`; the ledger is byte-identical |
| C154 | R4 | from the state in which F8 is written, F8 with `x` on `c9e2d5` | accepted: `rejected`, no approval, the orphaned claim released; the ledger is byte-identical |
| C155 | R4 | from the state in which F8 is written, F8 as written; again with `a` on `c9e2d5`; with `s` on it | accepted, `c9e2d5` stays `applied` with its claim orphaned; then exit 5 twice, at stage 1 (K1) |
| C156 | R4 | after C153: F8 again with `m` on Q'; and a later review of `c9e2d5` (offer `full`, `m` pre-marked on Q', `held_match` `rebound`) saved as written | accepted both times, that row's approval; `matched_entry`, `match_source` and `human_correction` unchanged |
| C157 | R4 | after C153: F8 with `m` on `c9e2d5.m8a1d6c3f5e20` (R); with `a` on `c9e2d5`; and C156's later review with its `m` cleared and `a` on the row, or `s` | exit 5 each time: a different candidate under a rebound row; `a` under the offer `orphan`; a decision that would clear the rebind |
| C158 | R4 | after C153: C156's later review with its `m` cleared; or, instead, F8 with `?` on `c9e2d5`; or F8 without the row. And, after C153, the user adds back an entry identical to Q as it was applied, so that Q resolves again while Q' stays eligible; then C156's later review with its `m` cleared | accepted each time, the repair withdrawn: `applied` again, `matched_entry` Q's identity, `match_source` `chosen` and `applied_entry` back from `human_correction`, no approval; Q' released; the ledger is byte-identical. G2 accepts each withdrawal: C156's later review pre-marked the repair, its `held_match` naming the line of Q' with `rebound`, and F8's record holds the row's approval, F8 having recorded the repair. The claim on Q is orphaned again in the first three, where Q is missing, and live in the last, where Q resolves and passes again under the writer lock |
| C159 | R4 | after C153, the user edits Q' (the entry Q''). F8 with `?` on `c9e2d5`; again without the row; with `m` on Q'. And C156's later review, written before that edit: saved as written; with its `m` cleared; without the row. And F1 with `?` on `c9e2d5` | the first two: accepted, `c9e2d5` unchanged, `approved` with the repair and its claim on Q' orphaned, and `decide` reports that the file did not withdraw the repair: F8 has the offer `orphan`, so it pre-marked nothing and its `?`, or leaving the row out, withdraws nothing, although the orphan F8 showed was the claim on Q, not the one on Q'; the no-op records nothing, so L3 does not judge it. Then exit 5: Q' was edited since F8 was written. C156's later review: exit 5 each time: the claim on the repair's entry was orphaned after it was written, and with its pre-marked `m` cleared, or without the row, it would withdraw the repair and drop that claim. F1: exit 5: F1 was written before the repair and pre-marked nothing, and its `?` would withdraw a repair it never showed and drop the orphaned claim |
| C160 | R4 | from the state in which F9 is written: F9 saved as written; F9 with `c9e2d5` as written and `m` on `d3f1a8.m8a1d6c3f5e20` (R); F9 with `m` on Q'' under `c9e2d5`, then F9 with `?` on `c9e2d5` | the first: accepted, `c9e2d5` unchanged, `approved` with the repair and its claim on Q' orphaned, and `decide` reports that the `?` did not withdraw the repair: F9 shows the orphan, which a row left at `?` keeps ([§8.2][s82]; *Open questions*, question 30). The second: accepted the same way, and the rest of the file is processed: `d3f1a8` `approved`, a chosen match on R. The third: accepted, the repair rebound again, `matched_entry` Q'', `approved`, `human_correction` as C153 left it; then the repair withdrawn, which G2 accepts because F9's record holds the row's approval, F9 having recorded the repair rebound again: `applied`, with Q's identity, `chosen` and `applied_entry` back, Q'' released and the claim on Q orphaned again |
| C161 | R4 | after C153: F8 with `x` on `c9e2d5` | accepted: `rejected`, no approval, the claim on Q' released; the ledger is byte-identical |
| C162 | R4 | after C153, `apply --from` that file validates the rebind (`c9e2d5` `applied`, `rebound`). Then F8 with `m` on Q' again; with `x` on `c9e2d5`; with `m` on R | the first: accepted, nothing changes (the rebind seen again); the other two: exit 5: the orphan F8 showed has gone |
| C163 | R4 | after C162's apply, the user edits Q'. F8 with `m` on Q' | accepted, nothing changes (the rebind seen again); the claim stays orphaned |
| C164 | R4 | the pause: from the state in which F3 is written, F3 with `m` on `c9e2d5.m4d9b1f7c3a86` (Q') and `m` on `d3f1a8.m8a1d6c3f5e20` (R). `d3f1a8` is a line of a multi-currency source account, where [§8.2][s82] allows its `m` without an orphan | exit 0: `c9e2d5` rebound to Q' and `d3f1a8` a chosen match on R, both `approved` |
| C165 | R4 | F3 with `m` on Q' under `c9e2d5` and `a` on `d3f1a8`, a line of the same multi-currency source account | exit 0: `c9e2d5` rebound to Q' and `d3f1a8` an approved create |
| C166 | R4 | two orphans of one account: F1 with `m` on Q under `c9e2d5` and on R under `d3f1a8` was recorded, and the user edits both (Q', R'). A review written then shows both rows orphaned; saved with `m` on Q' under `c9e2d5` and on R' under `d3f1a8`, each the repair of its own row's orphan | exit 0: both rows rebound |
| C167 | R4 | what `review-file` writes for F3; and for a variant of F3 that also lists `f6b4d8`, a line of `Aktiva:Bank:Waehrungskonto` of −20,00 GBP dated 2026-10-09, classified to `Ausgaben:Freizeit`, with no match candidate | a `#` comment line naming the pause above `d3f1a8`'s row line; none above `c9e2d5`, whose own claim causes the pause, nor above `b8d1c4`, a row of another account. In the variant, one above `f6b4d8`'s row line too: `c9e2d5`'s orphaned claim is in EUR, but the pause covers the whole account ([§8.2][s82]) |
| C168 | R4 | C132's row, `approved` with its `chosen` match; a review written then pre-marks `m` on that line. C6's file is saved again (a confirm: the match is `search` again), and then that later review with its `m` cleared and `a` on the row | the first: accepted, the confirm; the second: exit 5 (G3): the later review did not show the match as the row's proposal |
| C169 | R4 | after C162's apply and an edit of Q' (Q''), a review written then shows `c9e2d5` orphaned with Q'' and R; saved with `m` on Q'' | accepted, the repair of a `rebound` applied row: `approved`, `matched_entry` Q'', `applied_entry` cleared, `human_correction` keeping Q' identity, `rebound` and the former `applied_entry` |
| C170 | R4 | U1 with `x` on `0b1c2d` and `a` on `2d4f6a` | exit 5 (G1): a reapproval of a row that the same file's `x` rejects |
| C171 | R4 | U1 with `x` on `0b1c2d`, and `2d4f6a` left at `?` with its account typed over to `Aktiva:Bank:Tagesgeld`, an EUR account of the user's | exit 5: `2d4f6a`'s own outcome refuses the edit, which G1 does not lift; neither row is rejected, and staging is unchanged |
| C172 | R4 | U1 with `x` on `0b1c2d` and `s` on `2d4f6a`; and, instead, U1 with `x` on `0b1c2d` and `2d4f6a` left at `?`. And, instead, after U1 is written the user changes the amount of the entry `2d4f6a` wrote to −64,50 EUR, so that it is no longer a candidate of `0b1c2d`, while `0b1c2d`'s entry, unchanged, is still a candidate of `2d4f6a`: then U1 with `x` on `0b1c2d`; and U1 with `x` on `2d4f6a`. And, instead, the user changes the amount of each entry the two rows wrote, `0b1c2d`'s to −64,40 EUR and `2d4f6a`'s to −64,50 EUR, so that neither is a candidate of the other row, and U1 is saved with `x` on `0b1c2d`. And C172, chain: in a variant of E4, three rows replace `0b1c2d` and `2d4f6a`: `7c9e1a`, `8d0f2b` and `9a1c3e`, lines of `Aktiva:Bank:Haushaltskonto` of −64,30 EUR each, dated 2026-09-01, 2026-09-05 and 2026-09-09, approved as creates to `Ausgaben:Lebensmittel`, their entries unchanged. A review of the batch, written as U1 is, with every row line `?` and every candidate line `-`, shows under `7c9e1a` a candidate line for the entry `8d0f2b` wrote, under `8d0f2b` one each for the entries `7c9e1a` and `9a1c3e` wrote, and under `9a1c3e` one for the entry `8d0f2b` wrote; it is saved with `x` on `7c9e1a` only | the first two: exit 0, both rows `rejected`, G1 replacing `2d4f6a`'s `no-op`. After the edit of `2d4f6a`'s entry: exit 5 (G1) each time, with `x` on either row: `0b1c2d`'s entry holds `2d4f6a` in one direction, and `2d4f6a`'s entry was edited since `2d4f6a` wrote it, so 0005 does not say whether `resolve` decides the two together (*Open questions*, question 36). After the edits of both entries: exit 5 (G1) as well: an edit never releases a hard hold ([§8.2][s82]), so G1 does not split the rows because their entries, as they stand, no longer hold each other. Nothing is recorded: both rows stay `unverified` with their claims, and the ledger is as the user left it. C172, chain: exit 0: `7c9e1a`, `8d0f2b` and `9a1c3e` are all `rejected`, each with a new revision and no approval, its claim released and its entry left as the user's, in one staging transaction, and `decide` reports that the `x` on `7c9e1a` rejected `8d0f2b` and `9a1c3e` too; `1c3e5a` and `3b5d7f` stay `unverified`, and the ledger is byte-identical. A create's screen searches its source account at its amount within ±5 days, and an `unverified` claim hides no entry there but is a hard hold ([§8.2][s82], [§10.3][s103]), so the entry each row wrote enters the screen of every other row within five days of it: `7c9e1a` and `8d0f2b` hold each other, and so do `8d0f2b` and `9a1c3e`, four days apart, while `7c9e1a` and `9a1c3e`, eight days apart, do not. G1 follows the pairs from row to row |
| C173 | R6 | U1 with `x` on `1c3e5a` and on `3b5d7f` | accepted: both `rejected`, each with a new revision, its claim released and its entry left as the user's; nothing is removed from the ledger |
| C174 | R6 | U1 with `0b1c2d`'s account typed over to `Aktiva:Bank:Tagesgeld`, an EUR account of the user's, and its row line `a`; again `s`; again `?` | exit 5 each time |
| C175 | R6 | U1 with `0b1c2d`'s account typed over to `Ausgaben:Haushalt`, an open expense account, and `s` on it; again `?`; again `a`. And U1 with `m` on X's line and `1c3e5a`'s account typed over in the same way | exit 5 each time: on an `unverified` row every typed-over account is an edit, also where no search changes |
| C176 | R6 | U1 with `0b1c2d`'s account typed over to `Ausgaben:Haushalt` and `x` on it | accepted: `0b1c2d` and `2d4f6a` are `rejected`, as in C47; the edit is not applied |
| C177 | R6 | U1 with `m` on `1c3e5a.m3b5d7f9c1e24` (Y); and, instead, U1 with `a` on `1c3e5a` | exit 5 each time: a different candidate under a row that holds a match; a create is another decision than the match the row holds |
| C178 | R6 | E6: a variant of F3 that also lists `e1a3c5`, a line of `Aktiva:Bank:Girokonto` of −18,00 EUR dated 2026-10-12, classified to `Ausgaben:Lebensmittel`, with no match candidate, saved with `m` on `c9e2d5.m8a1d6c3f5e20` (R), C135's rebind, and `a` on `e1a3c5` (a create), was recorded; `apply --from` that file was interrupted after it had replaced the owned file, and `autobook resolve --keep-current` left both rows `unverified`, with new revisions, as in E4. A review written then lists `c9e2d5` with the offer `full` and R's line; saved with `m` on R. Then the user reverts the edit of Q, `e4a2b6` (C120's line of `Aktiva:Bank:Waehrungskonto`) is staged, and a review written then lists it with Q's line; saved with `m` on that line | accepted: the same rebind seen again, that row's approval, R checked again (G2); `c9e2d5` stays `unverified` and `rebound`, `human_correction` keeping Q's identity as C135 left it. Its one claim is on R, the claim it held when `resolve` left it `unverified`: it regains none on Q, whose claim C135's rebind released, although `human_correction` names Q. Only a rebind recorded while a row is `unverified` keeps a second claim (C181). Then accepted: `e4a2b6` a chosen match on Q, since no row claims Q (G2); the pause that `c9e2d5`'s rebind, not validated, keeps in the account changes no outcome of `decide` (C146). Each `decide` leaves the ledger byte-identical |
| C179 | R6 | U1 with `m` on `3b5d7f.m4c6e8a0d2f35` (T). And a review of E4's rows written with U1, whose review record, this case's data, holds for `3b5d7f` the `held_match` `{"line": "m4c6e8a0d2f35", "match_source": "search"}`, and which lists `3b5d7f` as U1 does: saved with `a` on `3b5d7f`; and saved so again after the user edits T's narration (the entry T'). And C179, stale confirm: W1, such a review, is written with U1, while T is still `3b5d7f`'s `search` match; U1 is then saved with `m` on T, and that is recorded; then W1 is saved with `a` on `3b5d7f`, T unchanged | accepted: a reapproval, `match_source` `chosen`, the row still `unverified`. With that record, `a` on the row is decoded `confirm` of T (R4, stage 1): accepted, a reapproval of the confirm: the approval, `matched_entry` T and `match_source` `search` unchanged, T checked again (G2), `3b5d7f` still `unverified`, and the ledger byte-identical. After the edit: exit 5: the claim was orphaned after the review was written. C179, stale confirm: U1's `m` is accepted, as above, and `match_source` is now `chosen`; the reapproval gives `3b5d7f` no new revision, so W1 is still current. W1's `a` is decoded `confirm` of T (R4, stage 1), but the row no longer holds T as a `search` match, so the confirm is not the decision it holds (Same `no`): exit 5, staging unchanged, and the ledger byte-identical |
| C180 | R6 | after U1 is written, the user edits X's narration (the entry X'). U1 with `m` on X's line; U1 saved as written; with `s` on `1c3e5a`; with `a` on it. And, instead, the user edits T's narration, and U1 is saved with `a` on `3b5d7f` | in turn: exit 5, the claim was orphaned after the review was written; accepted, nothing is recorded for `1c3e5a`, whose claim stays orphaned; the same; exit 5. After the edit of T: exit 5 |
| C181 | R6 | after C180's edit of X, a review G is written. It lists `1c3e5a` with the offer `orphan` and a line of Y. G saved with `m` on Y's line | accepted: a rebind: `matched_entry` Y, `match_source` `rebound`, `human_correction` keeping the identity of X and `chosen`, with the approval; `1c3e5a` stays `unverified`, and the ledger is byte-identical. Its claim on X', the one it held when `resolve` left it `unverified` (E4), is kept beside the one on Y: X' stays held, and matching in `Aktiva:Bank:Waehrungskonto` stays paused, until `resolve` validates `1c3e5a` or it is `rejected` |
| C182 | R6 | after C181, G saved again. And, instead, after C181 the user adds an identical second copy of Y, and G is saved again | accepted: the same rebind seen again, that row's approval, Y checked again (G2); `1c3e5a` stays `unverified`, its `matched_entry`, `match_source`, `human_correction`, its claim on X' and the pause unchanged, and the ledger is byte-identical. With Y copied: exit 5 (G2): Y's identity now resolves to two entries. The copy leaves Y's hash as it was, so the claim is not orphaned and the `m` meets the cell of the same rebind seen again, which G2 checks like a new one ([§8.2][s82]). Nothing is recorded: staging is unchanged, and the ledger is byte-identical |
| C183 | R6 | after C181, the user edits Y's narration (the entry Y'), and G is saved again | exit 5: the marked entry is `1c3e5a`'s own rebound entry, edited since the review |
| C184 | R6 | from the state of C183, a review H lists `1c3e5a` with the offer `orphan` and lines of X' and Y'. H saved with `m` on X'; H saved as written; H with `x` on `1c3e5a`. And C184, with a second row: in a variant of E4 whose batch also holds `5e7a9c`, a line of `Aktiva:Bank:Waehrungskonto` of −12,00 EUR dated 2026-09-20 approved as a create to `Ausgaben:Haushalt`, with no match: from the state of C183, H, which also lists `5e7a9c` at `?`, saved with `x` on `1c3e5a` | in turn: exit 5, a different candidate under a rebound row (*Open questions*, question 26); accepted, nothing changes for `1c3e5a`; accepted, `rejected`, its claims on Y' and X' released, so matching in `Aktiva:Bank:Waehrungskonto` resumes. G1 takes `1c3e5a` alone: X' and Y' can no longer be located, so X' holds the `unverified` rows whose source account is an account X posted to when `1c3e5a` matched it, and Y' those of an account Y posted to then: `Aktiva:Bank:Waehrungskonto` for both, `Ausgaben:Freizeit` for X, as the evidence staging keeps with `1c3e5a` records it, and `Ausgaben:Lebensmittel` for Y, as Y's line in G's review record, which holds the approval of C181's rebind, records it (E4; G1; *Open questions*, question 35). No other `unverified` row of E4 has one of these as its source account. This exit 0 rests on question 36's reading of that footprint, which the recovery specification owns ([§10.4][s104]): should it widen the footprint, this outcome is revised with it (*Open questions*, question 36). C184, with a second row: exit 5 (G1), staging unchanged, and the ledger byte-identical. `5e7a9c` is not in `1c3e5a`'s group, since the two do not hold each other ([§10.4][s104]): X' and Y', which `1c3e5a` claims, hold `5e7a9c`, a row of `Aktiva:Bank:Waehrungskonto`, but the entry `5e7a9c` wrote is no hard hold on `1c3e5a`, which is no create and does not match it. The link runs in one direction only, and 0005 does not say whether rejecting `1c3e5a` releases it while `5e7a9c` stays `unverified`, so G1 neither takes `5e7a9c` nor rejects `1c3e5a` alone |
| C185 | R6 | after G is written, the user instead reverts the edit of X. G saved with `m` on Y's line | exit 5: the claim is not orphaned, and `1c3e5a` holds its match on X |
| C186 | R6 | G with `a` on `1c3e5a`; with `s` on it | exit 5 each time, at stage 1 (K1) |
| C200 | R4 | from the state in which F10 is written: the user adds a second copy of Q, and F10 is saved as written. Or, instead, the user removes the copy and edits Q (the entry Q'): F10 saved as written; F10 without `c9e2d5`; and a review written then, which lists `c9e2d5` as F3 does, saved with `m` on `c9e2d5.m8a1d6c3f5e20` (R) | the first: exit 5 (G2): Q's identity resolves to three entries, more than F10 showed. Then exit 5 twice: the claim was orphaned after F10 was written, and the decoded `match` meets the table's cell for that, as the unchanged file of a pre-marked row does; then accepted, a rebind, as in C135 |
| C201 | R4 | after C153, the user adds an identical copy of Q': what `review-file` writes and records for `c9e2d5` in a review written then, and that review saved as written. Then the user removes the copy and edits Q' (the entry Q''), and that review is saved as written again | the row line `?`, no `m`, the comment of a held match above the row line and no pause comment, since the row's own rebind pauses the account; offer `full`; `held_match` held, with `rebound`, the identity and fingerprint of Q' and the `count` 2, since Q' and its copy share one identity. Saved as written: accepted, the repair kept: `c9e2d5` stays `approved`, Match `repaired`, with its claim on Q', its approval now in that review's record and `human_correction` as C153 left it; no claim on Q is restored, and `apply` queues the row while the copy exists ([§18.1][s181]). After the edit: exit 5: the claim on the repair's entry was orphaned after that review was written |
| C202 | R4 | after C162's apply, the user edits Q' (the entry Q''). F8 with `m` on `c9e2d5.m8a1d6c3f5e20` (R); F8 with `x` on `c9e2d5`; then C169's review with `m` on R; and, instead, C169's review with `x` on `c9e2d5` | exit 5 twice (L3): F8 showed the orphaned claim on Q, and the claim orphaned now is the one on Q'. Then accepted, the repair: `approved`, `matched_entry` R, `match_source` `rebound`, `applied_entry` cleared, `human_correction` keeping the identity of Q', `rebound` and the former `applied_entry`; and accepted, `rejected`, no approval, the orphaned claim on Q' released. The ledger is byte-identical throughout |
| C203 | R4 | from the state in which F9 is written: F8 with `m` on `c9e2d5.m8a1d6c3f5e20` (R); F8 with `x` on `c9e2d5`; then F9 with `m` on R; and, instead, F9 with `x` on `c9e2d5`. And, from that state, two reviews with the offer `full`: F1 with `x` on `c9e2d5`; and C156's later review with its `m` cleared and `x` on `c9e2d5` | exit 5 twice (L3): F8 showed the orphaned claim on Q, and the claim orphaned now is the one on Q'. Then accepted, the repair rebound again before apply: `approved`, `matched_entry` R, `match_source` `rebound`, the approval, `human_correction` as C153 left it; and accepted, `rejected`, no approval, the orphaned claim on Q' released. F1 and C156's later review: exit 5 each time, at the decide table: F1 was written before the repair, and C156's later review before the claim on Q' was orphaned, so neither showed this orphan, and on a `repaired` row a review decides an orphan only where it showed it (L3), with `x` as with `m`. The ledger is byte-identical throughout |
| C204 | R4 | E3: after C34's first file has been recorded, `6d7e8f` `approved` with its chosen match on the entry of `6d7e8f.m9c1e3a5b7d28`, the user adds an identical copy of that entry. What a review written then writes for `6d7e8f`; that review saved with `u` on `6d7e8f.m6e8a0c2d4f17`; and saved with `x` on `6d7e8f`. Then the user removes the copy, and a review written then is saved with the `m` it pre-marks on `6d7e8f.m9c1e3a5b7d28` cleared | offer `no_create`; the entry and its copy on one line with the number 2; every line `-`; `held_match` held, with `chosen`; the comment of a held match, above the no-create comment (R1), which names the removal of the copy and not `x`, since the offer `no_create` takes no `x` (R6). With that `u`: exit 5, at stage 1, although the offer `no_create` allows `u` on that line (R5): no `u` under a held match (R4). With `x`: exit 5, at stage 1 (R6). The later review, again with the offer `no_create`, pre-marks the match (R4); with its `m` cleared: accepted, the match withdrawn: `6d7e8f` `pending`, no approval, its match cleared and released |
| C205 | R4 | from the state in which F10 is written: F10 with `m` on `c9e2d5.m8a1d6c3f5e20` (R), recorded; then F10 saved as written; and F10 without `c9e2d5`. And, instead, F1 with `x` on `c9e2d5`, recorded, or F1 with `?` on it, recorded; then F10 without `c9e2d5` | a chosen match on R, Q released; then exit 5 twice (G2): `c9e2d5` no longer holds the match F10 held, and a held match keeps a match but never chooses one, so neither the `?` nor leaving the row out chooses Q again. `rejected`, no approval, Q released; or the match withdrawn: `pending`, no approval, Q released; then exit 5 each time (G2). A review written then shows `c9e2d5` as it is |
| C206 | R4 | from the state in which F7 is written: F7 with its `m` moved to `c9e2d5.m8a1d6c3f5e20` (R), recorded; then F7 saved as written. And, instead: F7 saved as written; again; then `apply --from` F7 as written, which books `c9e2d5`'s match; and F7 saved as written once more | a chosen match on R, with the approval, Q released; then exit 5 (G2): F7's `m` on Q stands on the line its `held_match` names, and `c9e2d5` no longer holds that match, so F7 would choose Q again over the later choice of R. Instead: accepted both times, that row's approval, its match on Q unchanged; after the apply, `c9e2d5` `applied`: accepted, nothing changes: on an `applied` row the same choice seen again is the table's no-op, which G2 does not judge (C14, C151) |
| C207 | R4 | after C1: C27's file with the `m` under `4b7a10` cleared and `x` on `4b7a10`, recorded; then C27's file saved as written. And, instead, in C31's variant: C31's file with the `m` under `4b7a10` cleared and `x` on it, recorded; then C31's file saved as written | `4b7a10` `rejected`, no approval, its claim released; then exit 5 (G2): the row no longer holds the rebind the file pre-marked, and that `m`, legal under the offer `no_chosen_match` only on the pre-marked line (R1), does not choose the match again. Without that refusal, the table's cell for the same rebind seen again would record the approval and take the claim again (K2). The same in C31's variant, under the offer `fx_confirmation`, where the pre-marked line's `fx_offered` is `false` |
| C208 | R4 | G, C33's second review: it lists `c9e2d5` while `c9e2d5` is `applied` and before Q is edited, with both of its lines `-` and `held_match` `null`, and `d3f1a8` as F1 does. The user then edits Q, and C153 is recorded. Then G saved as written; G without `c9e2d5`; and F8 with `?` on `c9e2d5`. And, after C153 again: C156's later review saved as written, recorded; then F8 with `?` on `c9e2d5` | G: exit 5 each time (G2): G was written before the repair and showed neither the repair nor the orphan it repairs; its record does not hold the row's approval, and its `held_match` names no line of the repair. F8 with `?`: accepted, the repair withdrawn, as in C158, since F8's record holds the approval. After C156's later review, that row's approval, now in that review's record and `null` in F8's; then F8 with `?`: exit 5 (G2): a later review has seen the repair again since F8 was written |
| C209 | R4 | E2, in C136's variant whose ledger lacks the hand-written copy under `c5d6e7`: saved with `m` on `c5d6e7.m6a3f9e2d8c14`, the other rows `?`, and recorded, a chosen match on the entry Autobook created (A), whose `autobook-id` is its `matched_entry`. The user then books B, E2's hand-written entry, again: A's fingerprint, its own identity. What a review written then writes and records for `c5d6e7`, and that review saved as written. Then the user adds an identical copy of A, with its `autobook-id`, and that review is saved as written again | offer `no_create_multi`; A and B on one line, marked `-`, with the number 2, and its `entries` holds two elements, one per identity, each with `count` 1, as in C18; the row line `?`, the no-create comment directly above it, and above that the comment of a held match, which names the removal of the copy and `x`, since the offer `no_create_multi` takes `x` (R6); `held_match` `{"line": null, "match_source": "chosen", "entry": …, "fingerprint": …, "count": 1}`, with A's identity and fingerprint: the `count` of A's element, not the line's number 2. Saved as written: accepted, `c5d6e7` keeps its chosen match on A, its approval now in that review's record. After the copy: exit 5 (G2): A's identity resolves to two entries, more than its `count` 1, although the line the review showed stands for two entries |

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
12. R4: on a re-review, `review-file` writes `m` again on the recorded
    `chosen` or `rebound` match of an `approved` row, so a file saved unchanged
    marks it again (R4, *Pre-marking on a re-review*; C24 to C31). This reads
    [§8.2][s82]'s "the candidate line stays in the review file regenerated from
    it" to mean that the recorded `m` is written again. [§7][s7]'s "no line
    is pre-marked" on a multi-currency source is read, as [§12][s12]'s
    pre-marking is (*Scope*), as pre-marking `a`: writing again the `m` of a
    match the user chose or rebound is not pre-marking in §7's sense, since
    Autobook proposes nothing there that the user did not decide, so the
    `m` is written on such an account too (F7, C24). v1 writes no `m` for a
    `search` match, which `a` confirms, and adds no `a` on a re-review: `a` is
    pre-marked as [§12][s12] says, so an `approved` create or confirm whose row
    §12 does not pre-mark is written `?`, which [§10.3][s103] reads as a
    withdrawal (*confirm*). A match whose `m` the user cleared is withdrawn
    too, except where its claim is orphaned: `review-file` writes no `m` for
    such a match, and question 28 keeps its claim, which no withdrawal drops
    (C123, C140). Where R2 shows the recorded entry on one line with an
    identical entry, no line can carry its `m` (R2), and `review-file` holds
    the match instead of marking it, with a comment that says so: the file
    saved unchanged, or without the row, decodes as the same choice seen
    again, so R2 never makes a file saved unchanged withdraw a recorded match
    (R4, *A match held, not marked*; C32, C201; question 31). A pre-marked
    `m`, like a held match, re-asserts only the match the row still holds:
    where a later decision has changed the row since the review was written,
    G2 refuses the file rather than choose that match again (C205, C206,
    C207). For an orphan
    rebind that was never applied (Match `rebound`), the withdrawal restores
    the orphaned claim and pauses matching in the account again (C29). For
    Match `repaired`, the rebind that repaired an `applied` row's orphan, v1
    deliberately narrows this, by decision 7 of the maintainer's fifth review
    round of this specification: the withdrawal restores the `applied` state
    from before the repair, with the claim on the former entry in the state
    the loaded ledger gives it, and where the claim on the repair's entry is
    orphaned no withdrawal drops it ([§8.2][s82]: "The claim is **not**
    dropped"; question 30).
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
24. R4: `m` under a review that showed the row orphaned aborts where the
    orphan has gone since (the edit was reverted, or `x` released the claim)
    and the row's match is not `chosen` (C131). The offer `orphan` does not
    record whether one of [§8.2][s82]'s exemptions would make the user's
    choice of a candidate that row's match decision, so R4 does not assume
    one. A `chosen` match exists only under such an exemption, so on a row
    that holds one the `m` is recorded (C130).
25. R4: `a` and `s` abort on a `pending` or `approved` row whose match is
    `rebound` and whose claim is not orphaned (C138). Recording them would
    clear the rebind, which restores the orphaned claim ([§10.3][s103]), and
    an orphaned row takes only `x`, or `m` under a review that showed the
    orphan ([§8.2][s82]). R4 does not look at whether the restored entry has
    come back since; the user decides such a row with `m` or `x` first.
26. R4: [§8.2][s82]'s "A different candidate under a rebound row aborts the
    parse" is read as written, for every rebound row, whether or not its
    claim is orphaned (C137, C140). A rebound row's claim is orphaned again
    where the user edits the rebound entry too, or where a withdrawal has
    restored the orphaned claim and staging still records `rebound` (left
    open below: the `match_source` a withdrawn rebind leaves). The offer
    `orphan` does not say which claim the review showed orphaned, and R4
    reads the record's `orphaned_claim` (R3) only in L3, for an `applied` or
    `repaired` row (question 30). A review that showed the claim the rebind
    resolved could otherwise rebind a row whose claim on the rebound entry is
    orphaned now,
    an orphan that review never showed (C140). The consequence: of the
    decisions, only `x` resolves such a row ([§8.2][s82]), even under a
    later review that shows the edited rebound entry, and after the `x` no
    `m` on another candidate is accepted (C137). [§8.2][s82] can also be
    read as giving the abort only within its rule that "An `m` under a row
    that is not orphaned aborts the parse", as the limit of that rule's
    exception for "the same rebind seen again". Under that reading, a new
    rebind of a rebound row orphaned again would need R4 to read
    `orphaned_claim` for it too, as L3 does. A 0005 amendment can say which
    reading holds.
27. R4: where R3 queues a `skipped` or `rejected` row for a destination
    typed over, the match the row still records is cleared, so the row,
    `pending` again, takes no claim back without G2 (C144). [§7][s7] and R3
    say only that the row is queued with the edit. Likewise, a row that L1
    queues or leaves out is recorded as its create would be, the match the
    create clears included, but `pending` and with no approval (C142):
    [§18.1][s181] says only that "that row alone is queued", and [§7][s7]
    that the row is left out, reported, until a new review shows it.
28. R4: an `approved` row whose claim on its `chosen` or `rebound` match is
    orphaned, and that the file leaves at `?` or omits, stays `approved`,
    with its match, its claim and its approval; `decide` reports that the
    file did not clear the match (C123, C140). 0005 conflicts here.
    [§10.3][s103] withdraws such a row: it "is not booked, and returns to
    `pending`", and a match an earlier `decide` recorded from an `m` the
    file no longer carries "is cleared". [§8.2][s82] keeps the orphaned
    claim: "The claim is **not** dropped". Clearing the match, or replacing
    a rebind by the entry `human_correction` keeps, would drop it, so R4
    keeps the row as it is. The consequence: the row stays `approved`, with
    the approval the user meant to withdraw, and `decide` reports it. That
    approval alone books nothing: `apply` books only the rows the file it
    applies marks ([§10.3][s103]: "a stored approval is never a substitute
    for the file being applied"). Once the orphan has cleared, for example
    because the user reverts the edit, `apply --from` a later file that
    marks `m` on the row's entry again books the match, as it would book a
    `chosen` match had `decide` returned the row to `pending`. The candidate
    0005 amendment is the outcome R4 gives an orphaned `search` match
    (C134): `pending`, no approval, the match and its orphaned claim kept.
    It withdraws the approval, as [§10.3][s103] does, and drops no claim, as
    [§8.2][s82] requires.
29. R4: `review-file` pre-marks no `applied` row (C33). [§8.2][s82]'s "the
    candidate line stays in the review file regenerated from it" names no
    status, but an applied row's decision changes only through `autobook undo`
    or §8.2's orphan repair ([§18.1][s181]), so a pre-mark would decide
    nothing.
30. R4: withdrawing the repair of an applied row's orphan restores `applied`,
    from `human_correction`, which for a repair keeps the old `matched_entry`,
    `match_source` and `applied_entry`: more than the old value of
    `matched_entry`, which is all [§8.2][s82] keeps there (C158). The claim
    it restores takes its state from the loaded ledger under the writer lock
    (the decide table; C158). [§10.3][s103] says a withdrawn row "returns to
    `pending`"; v1 reads that as covering provisional approvals of rows never
    applied, since a `pending` row could be created again beside the user's
    entry, and [§18.1][s181] changes an applied row's decision only through
    `autobook undo` or the repair. On an `approved` row whose match is
    `repaired`, G2 refuses the withdrawal of the repair from a review that
    did not show it (C208). Where the claim on the repair's entry is
    orphaned, no withdrawal drops it, and the decide table decides by the
    offer the review recorded. Under the offer `orphan`, a row
    left at `?` or omitted stays as it is, and the orphan is kept, as
    [§8.2][s82] wants of a row left at `?`, while the file's other decisions
    are recorded, as for the rows of question 28 (C159, C160). That holds
    whichever orphan of the row the review showed, this one or an earlier
    one: such a review recorded `held_match` `null` and pre-marked nothing,
    so its `?` means leaving the row as it is, never a withdrawal, and the
    no-op records nothing for L3 to judge. Under any other offer the review
    was written before the orphan: it may have pre-marked the repair, so
    that its `?` is a cleared `m`, or have been written before the repair
    and pre-marked nothing, so that its `?` would withdraw a repair it never
    showed. Either way it would drop the orphaned claim, and the file is
    refused (C159). Also, an applied row, or a repair not yet applied, whose
    claim is orphaned takes `m` on another candidate under the offer
    `orphan` even where it is already `rebound` (C160, C169): question 26's
    refusal stays for the other rebound rows. On an `applied` row, and on an
    `approved` row whose match is `repaired`, a review decides an orphan only
    where it showed that orphan (L3). On such a row, a review with the offer
    `other` was written before the orphan, and the decide table refuses each
    of its decisions there that would record, `x` included (C152, C203). A
    review with the offer `orphan` that showed an earlier orphan of the same
    row cannot rebind or reject it either: the review record keeps the
    orphaned claim the review showed (`orphaned_claim`, R3), and L3 refuses
    the file where that is not the row's claim now (C202, C203). Question 32
    names the rows the rule does not cover. And `repaired` assumes that
    `apply`, where it queues such a row, leaves it `approved`; the writer
    part ([#129][i129]) settles that (*confirm*).
31. R4, G2: a match held, not marked, is decoded as the same choice seen
    again, and G2 lets its identity resolve to the entry and the identical
    copies of that identity the review showed, as many as the held `count`,
    and no more (C32, C200, C201, C209). That `count` is the held identity's
    own, from its element of the line's `entries`, not the line's number,
    which also counts entries of other identities with the same fingerprint;
    and the held record keeps the fingerprint G2 checks, since it names no
    line (R3). G2 accepts it only while the row is `approved` with that
    match, so a held match never chooses a match again once a later decision
    has changed the row (C205). [§8.2][s82] requires a chosen match's
    identity to "resolve to exactly one entry" at `decide`, at apply, in the
    read-back, in recovery and in `autobook resolve`, and [§18.1][s181] says
    that an identical second entry "makes the choice ambiguous and queues
    the row". v1 departs from §8.2 at `decide` only, on purpose: a recorded
    match is never withdrawn because R2 keeps it from being marked, and a
    file is never refused for a copy the review showed. At apply, in the
    read-back, in recovery and in `autobook resolve`, §8.2's rule holds as
    written, so [§18.1][s181] queues such a row at apply while a copy
    exists, and the row stays `approved`. [#208][i208] is the issue that
    amends [§8.2][s82] and [§18.1][s181] to add this exception at `decide`,
    or reverses it.
32. R4: on an `applied` row, and on an `approved` row whose match is
    `repaired`, a review decides an orphan only where it showed that orphan
    (L3), and withdraws a repair only where it showed that repair (G2). That
    is not a rule of the whole decide table: two of its cells for other rows
    are known exceptions, which v1 keeps as they are. The table's `x` on a
    `pending` or `approved` row whose match is `search`, `chosen` or
    `rebound` and whose claim is orphaned records `rejected` and releases
    the orphaned claim under any offer, so a review written before the
    orphan, which did not show it, decides it (C122). And the table's
    withdrawal of an `approved` row whose match is `none`, `search`, `chosen`
    or `rebound` and whose claim is not orphaned, decided `keep` or
    `omitted`, holds under any review, so a review written before a later
    file approved the row, saved with `?` or without the row, withdraws an
    approval it never showed (C149). Extending the rule to these cells is a
    follow-up.

For `unverified` rows, also chosen for v1, to confirm:

34. R4: an `m` on an `unverified` create refuses the file (C13). [§18.1][s181]
    says that a row is never both matched and created, and that such an `m`
    "waits until its write is verifiably gone". [§10.3][s103] says in general
    that a decision on an `unverified` row, `m` included, is staging-only and
    that the row stays `unverified` until `resolve` passes. v1 reads §18.1,
    which speaks of the create, as the narrower rule, and records nothing. The
    alternative, "record and wait", was rejected for v1: record the `m`
    staging-only and let it take effect once the write is gone. It would set
    `matched_entry` on a row whose own entry is written, and no member of the
    review record holds a waiting `m`. A 0005 amendment can choose it.
35. R4: the claim an `unverified` row keeps ([§10.4][s104]: "It keeps its
    claim and is a hard hold") is read from the check inputs of its batch's
    journal, which include the claims the screens rely on and the holds in
    force ([§4.4][s44]), and which staging keeps with the row until it is
    applied or rejected ([§10.4][s104]). It is never read from
    `human_correction`, which also names the entry whose claim an ordinary
    rebind released (C178). The decide table's cells for a rebind and a
    rejection of an `unverified` row rest on this reading (C181, C184). G1's
    reach rests on a second one: the accounts an entry posted to when the row
    wrote or matched it are read from that same evidence, and, for an entry
    a rebind recorded while the row is `unverified`, which no journal held,
    from the entry's line in the review record that holds the rebind's
    approval (R3; C181, C184). The recovery specification fixes the field
    list of the evidence kept on `unverified` rows and how a staging-only
    reapproval of one replaces it ([§10.4][s104]); v1 assumes that the
    evidence records those accounts, and that neither drops that claim or
    those accounts before `resolve` validates the row or it is `rejected`.
    Should that specification decide otherwise, G1's reach and C184's exit 0
    are revised with it (question 36).
36. G1: [§10.3][s103] makes `x` on an `unverified` row group-aware, and
    [§10.4][s104] decides "rows that hold each other, and a trade with its
    settlement rows" together, "never one alone". v1 reads "hold each other"
    as two `unverified` rows of one batch each of which claims an entry,
    unedited since its row wrote or matched it, that is a hard hold on the
    other ([§8.2][s82]), and follows such pairs from row to row (C47, C172).
    0005 settles no more. It does not say whether `resolve` decides two rows
    together where only one holds the other, or where they hold each other
    from different batches, while `resolve` takes one batch's journal. Nor
    does it say what a hard hold through an edited entry, or one that can no
    longer be located, covers: an edit "never releases it", and the
    footprints it covers are the recovery specification's ([§8.2][s82],
    [§10.4][s104]). v1 reads these by one principle: an entry that was
    edited, or can no longer be located, never pairs two rows into a group;
    where it links a row G1 takes to an `unverified` row G1 does not take, it
    only makes G1 refuse the file (exit 5). So where the user has edited the
    entry of one of two rows that held each other, leaving a hold in one
    direction only, and also where the user has edited the entries of both,
    so that, as they stand, neither holds the other, `x` on either row
    refuses the file: an edit never releases a hard hold (C172). And v1
    reads [§8.2][s82]'s "every possible counterpart waits" as reaching, from
    an entry that can no longer be located, every `unverified` row whose
    source account is an account the entry posted to when its row wrote or
    matched it, as staging recorded them then (question 35), and not every
    `unverified` row of the book: claims are per source account, a
    transfer's second side waits on the write of its first side, which posts
    in both accounts, and an orphaned claim pauses matching in its own
    source account ([§8.2][s82]). On that reading `x` rejects `1c3e5a` alone
    in C184, and refuses the file where the batch holds another row of its
    account (C184, with a second row). Rejecting the row alone where 0005 is
    silent could leave unresolved a row that `resolve` decides with it,
    which [§10.3][s103] forbids, and rejecting more could reject rows the
    user did not mark that `resolve` decides alone. The user decides such
    rows through `autobook resolve` ([§10.4][s104]). The recovery
    specification, which settles the commit set of a joint resolution and
    the footprints a hard hold covers, can widen G1 to them; should it widen
    the reach, C184's exit 0 is revised with it.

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
- **The order of `decide`'s checks under the writer lock.** For `decide`,
  0005 fixes no order among the second check of the handed-back file, the
  batch journal, the version gate, the current-review refusal and stage 1
  (R4, *Order of the checks*): [§12][s12] orders its second check "for
  `apply` after any journal recovery", [§10.3][s103] says only that `decide`
  "takes the same lock, and refuses while a batch journal exists", and the
  refusal of a row "not in that review at all" cannot be judged without the
  file's row IDs. For `apply`, [§10.3][s103] fixes the order: the file's
  first check, the lock, recovery, then the parse and the version gate
  before any decision is recorded. So a file that fails more than one of
  these checks may end `decide` with exit 3, 4 or 5, always with nothing
  recorded, until 0005 fixes an order.
- **The `match_source` a withdrawn rebind leaves.** A withdrawal restores a
  rebind's orphaned claim from `human_correction` ([§10.3][s103]), which
  keeps only the old `matched_entry` ([§11][s11]). 0005 does not say what
  `match_source` the row has then, so it is open whether the row is decided
  as a `search`, `chosen` or `rebound` row. R4 decides a row by the
  `match_source` staging records: while that is `rebound`, a `pending` row
  whose restored entry has come back takes no `m` (Same is `no` on a
  `pending` row). A 0005 amendment, with the writer part ([#129][i129]),
  can settle it.

[s1]: ../../proposals/draft/0005-beancount-ledger.md#1-scope
[s43]: ../../proposals/draft/0005-beancount-ledger.md#43-exit-codes
[s44]: ../../proposals/draft/0005-beancount-ledger.md#44-contracts-between-the-ledger-package-and-the-rest
[s7]: ../../proposals/draft/0005-beancount-ledger.md#7-correlation
[s81]: ../../proposals/draft/0005-beancount-ledger.md#81-queue
[s82]: ../../proposals/draft/0005-beancount-ledger.md#82-match_existing
[s93]: ../../proposals/draft/0005-beancount-ledger.md#93-version-gate
[s103]: ../../proposals/draft/0005-beancount-ledger.md#103-apply
[s104]: ../../proposals/draft/0005-beancount-ledger.md#104-idempotency
[s11]: ../../proposals/draft/0005-beancount-ledger.md#11-staging
[s12]: ../../proposals/draft/0005-beancount-ledger.md#12-review-file
[s16]: ../../proposals/draft/0005-beancount-ledger.md#16-build-order
[s181]: ../../proposals/draft/0005-beancount-ledger.md#181-s1-the-cash-side-v1
[s182]: ../../proposals/draft/0005-beancount-ledger.md#182-s2-the-units-side
[ag-review]: ../../../../AGENTS.md#review-interface-rules-must
[ag-hard]: ../../../../AGENTS.md#hard-rules-for-anything-touching-a-ledger-must
[adr4]: ../../adr/0004-proposal-and-spec-process.md
[i32]: https://github.com/Ralphovi/autobook/issues/32
[i33]: https://github.com/Ralphovi/autobook/issues/33
[i129]: https://github.com/Ralphovi/autobook/issues/129
[i194]: https://github.com/Ralphovi/autobook/issues/194
[i196]: https://github.com/Ralphovi/autobook/issues/196
[i197]: https://github.com/Ralphovi/autobook/issues/197
[i208]: https://github.com/Ralphovi/autobook/issues/208
[i211]: https://github.com/Ralphovi/autobook/issues/211
