---
created: 28.11.2026 23:50
type: adr
status: Proposed
tags:
  - adr
  - scope
  - ledger
---
# 0006. Securities and foreign-currency postings come into scope

## Context

Proposal 0001 declared two kinds of booking permanently out of scope, and proposal 0005 §1
carried both over: **securities transactions**, and **postings in a currency other than the
account's**. Both need postings with a cost (`{…}`) or a price (`@@`), which break the plain
two-posting, one-currency shape the pipeline is built on. The stated reason for leaving
securities out was that "buy 10 units of X" poses no classification problem: the work is
structural (lots, cost basis, embedded fees, events with no cash flow), not categorical.
ADR-0001's context cites the exclusion as an example of a decision to record rather than
re-argue, and the ADR index lists revisiting it as needing an ADR.

What is true regardless of the choice:

- **The lines arrive anyway.** A broker's settlement account (Consorsbank's
  Verrechnungskonto, Scalable's broker cash) carries a debit for every purchase, a credit
  for every sale, and the dividends, withholding tax, fees and interest. Proposal 0005 gives
  each of these the disposition `out_of_scope`. The user then books both the cash side and
  the units by hand, and Autobook's closing-balance check on that account is permanently
  weakened, because those lines are subtracted as "not yet applied".
- **Structural is not the same as unsafe.** The work is repetitive and mechanically
  checkable. A purchase's units, unit price, fees and total must add up. A clearing account
  between the cash side and the units side must net to zero. A broker's position statement
  states the units held on a date. These are the same kind of checks proposal 0005 already
  relies on: whole-statement admission, exact sums, assertions after a read-back.
- **The author's ledger already works this way.** Beancount books with securities and a
  GBP account have been kept with a clearing account per broker (cash side in EUR, units
  booked at cost against it, the clearing account ending at zero), unit assertions from
  quarterly depot statements, and cross-currency transfers that carry both observed
  amounts. The exclusion is therefore not protecting a ledger shape that does not occur;
  it is leaving the most error-prone hand work to the user.
- **Foreign currency has the same root.** A transfer between the user's EUR account and a
  GBP account appears in two statements in two currencies. Each statement can be admitted
  in its own account's currency, but proposal 0005's correlation requires both sides of a
  transfer in one currency, so the transfer itself cannot be booked without a priced
  posting.
- **The danger is a price or a lot Autobook made up.** An exchange rate or a quote that
  Autobook fetched or estimated, or a lot it chose by a rule of its own, would produce a
  ledger that balances and is wrong, which is the outcome proposal 0005's first principle
  ranks worst. Gains are taxable, so a wrong lot reduction misreports into a tax filing.

## Decision

We will bring **securities transactions** and **postings in a currency other than the
account's** into Autobook's scope, in three phases, each a build step of its own:

1. **S1, the cash side (v1).** It is built with the correlation step (build step 4, order 7
   in proposal 0005 §16), before anything is written. Trade, fee, dividend, withholding-tax
   and interest lines on a cash or settlement statement are ordinary statement lines. A trade line is booked to a
   **clearing account** that the configuration names per broker settlement source (one each,
   never shared, proposal 0005 §7). These are plain
   two-posting, one-currency entries; the entry format does not change; apply additionally checks a trade create's clearing destination and two-posting shape, the candidates of the rows the trade screens govern, and the settlement evidence of **every** row of a settlement account (proposal 0005 §18.1).
2. **S2, the units side.** Investment statements (OFX `INVSTMTRS`, produced by the driver
   like every other OFX file) are a second kind of input. A purchase or sale is booked as a
   change of units at cost in the investment account against the clearing account, which
   then nets to zero against the S1 cash line.
3. **FX, priced postings.** An entry may carry a posting in another currency with a total
   price (`@@`). The main case is a transfer between two of the user's accounts held in
   different currencies, booked once from both observed amounts.

The constraints that keep "the books must be correct at the end" true:

- Autobook MUST NOT fetch, estimate or round its way to an exchange rate or a quote. A price
  or a cost comes only from amounts that the input states. Where they are not stated, the
  line is queued. The one exception is a sale's basis, which comes from the lots the
  ledger already holds.
- Autobook MUST NOT write `price` or `commodity` directives, and MUST NOT choose a booking
  method. Commodities, their ISINs and the booking method are the user's, declared in the
  ledger. A security the statement names neither by an ISIN nor by an identifier the user
  declares on a commodity (proposal 0005 §18.2), or by one that resolves to no commodity or
  to more than one, is an admission failure for the investment statement, re-checked when the statement is handed over again.
  Cash statements are admitted as proposal 0005 §5 says; their currencies need no
  `commodity` directive.
- A sale MUST name the lots it reduces explicitly, as the ledger's own booking method would
  reduce them, and MUST write the gain as an explicit posting. A reduction the booking method
  leaves ambiguous is queued, never guessed.
- Units and costs are exact: units as stated, prices as total prices, so every entry's
  weights sum to exactly zero per currency. How a cost is written so that its weight equals
  the stated total exactly is a fact to establish in milestone B0, before any writer code.
- Corporate actions (splits, mergers, spin-offs, transfers of units between brokers) and
  any investment transaction S2 does not book are queued for the user. The one exception
  is an event the cash booking fully represents (income with no effect on units or cost
  basis, and not
  an explicit reversal or correction or the target of one, resolved or not, which stay in
  review): it is
  left to the settlement statement only while a settlement line it is reconciled with
  exclusively is applied and its entry is still in the ledger unchanged, and returns to
  the queue as soon as that stops holding (an undo, a rebind, a rejection, an edit or a
  deletion; proposal 0005 §18.2).
- Until S2's or FX's build step lands, the lines it would book are held back: they keep
  the disposition `out_of_scope`, except as proposal 0005 §7 decides for FX legs (queued
  as a possible FX leg when a model guessed the destination, or matched to an entry the
  user wrote by hand). The scope grows only with the
  code that books it. S1 is
  different: settlement lines are ordinary lines in every step, so before S1 lands they
  are staged and reviewed as ordinary rows, and adding the trade rules proposes them
  again through the version tuple (proposal 0005 §18). An investment
  statement, which the parser cannot read before S2, is rejected whole at admission
  instead, so it is checked again from the start when handed over after S2 lands.

S1 is specified in proposal 0005 §18. S2 and FX each get a proposal of their own before
their build step, bound by the constraints above and by the guarantees proposal 0005 §18
lists for them (one-to-one reconciliation of each trade with its cash side, matches on the
whole trade, no dropped correction, nothing left out of review); until such a proposal is
accepted, its lines are held back as the phase rule above says. The alternatives weighed were to keep both
exclusions (rejected for the reasons in Context), to take only the cash side (rejected: the
units would stay hand work and the clearing account would never be checked), and to book
units from broker PDF documents parsed by Autobook (rejected: Autobook reads only OFX, and
converting documents is the driver's job, as for bank statements).

## Consequences

- The exclusion recorded in proposals 0001 and 0005 §1 no longer stands. Proposal 0001 is
  replaced by 0005 and stays untouched; proposal 0005 §1, the README and the architecture
  chapters change in the same pull request as this ADR.
- S1 costs almost nothing: the clearing account is a configured destination, reached by
  rules like any other. The largest group of `out_of_scope` lines becomes ordinary lines,
  counted in the coverage and drift metrics like every other line.
- S2 and FX widen the writer's contract: postings with a cost or a price, units that are not
  cents, entries in two currencies. Each widening is a change to the entry-format
  specification and to the read-back and assertions, with its own graduation tests. The
  `corpus` contract does not change: it stays two-posting and one-currency, because it is
  what classification learns from.
- A new input format: the OFX parser must read `INVSTMTRS` (transactions, positions,
  securities). ofxstatement does not write investment statements today, so the driver needs
  a converter that does; Autobook still never runs one.
- Two new risks with tax consequences, recorded in proposal 0005's *Risks*: a lot reduced
  differently from what the user's booking method intends, and a price taken from the wrong
  pair of lines. Both are mitigated by refusing to guess and by checks that fail loudly.
- Reversing this decision later means returning those lines to `out_of_scope`. Entries
  already written stay in the owned file and can be undone per batch.
