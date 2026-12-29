"""``decide``: what a saved review file's decisions do to staging — building block of
ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Review file*), proposal
0005 sections 10.3 and 12, and the review-file specification
(``docs/design/specs/review-file/v1.md``; R4 is its decide table).

:func:`decide` reads the facts from staging, has
:func:`~autobook.pipeline.review_parser.parse_review_file` decode the file over them,
checks against the loaded ledger what only the ledger can tell, and records every
decision. The caller holds the store's one transaction from before the first read, so no
``propose`` can change a row between the check and the write, and any error leaves the
store as it was. Nothing here reads a ledger file, which the caller's ``existing`` does,
or writes one.

**What the ledger is asked.** An approval is bound to the entries the review showed, which
`decide` takes from the review record and never computes again. It does judge the entry a
row matches, or holds as its match:

* a ``match`` or ``confirm`` it records needs exactly one entry of that identity, with the
  review fingerprint shown, that passes the line's match predicate and that no other row
  claims for the account and currency once the whole file is recorded (the spec, G2). A
  held match stands for up to as many entries of its identity as the review counted;
* while a row's match is **lost**, its identity resolving to no entry, no file approves the
  row, and one that gives the match up gives the row a new revision (G4);
* a create over a match the review did not show as proposed is refused (G3), but for one
  that section 7 only offers;
* a create beside an entry the review showed as one section 7 only offers, that is still as
  shown and that section 7 no longer only offers, is refused (G5). The ledger is searched
  for such an entry only where the decision would create the row.

``approved`` in ``reviews.baselines`` is what a decision approved (R3): in the record of
the file's review only, and null in every record once a decision ends the approval.

:func:`record` is the second half, over typed decisions and without a ledger, so it makes
none of the checks above but those of staging.

**The record of an edit.** ``human_correction`` holds ``proposed``, what the classifier
had proposed, and ``saved``, the destination the file gives the row where that differs. A
``pending`` row with ``saved`` has a **kept edit**, which ``propose`` proposes the row with,
so the row's proposal is then the user's own: ``proposed`` is carried over from the record,
never read from the proposal. Once such a row is decided and the result is no kept edit,
``kept_edit`` holds the edit it had, in the form of ``saved``, and later decisions carry it
along. A withdrawal makes it the ``saved`` one again, but for that of a rebind which leaves
the row ``applied``. A match the user confirms or chooses, and a rebind, save no
destination. A row marked ``s`` with nothing typed over keeps the edit as ``saved``,
whatever it shows. A row that never had a kept edit has no ``kept_edit``.

**An edit is over** once the user has typed back what the classifier had proposed. Only
``?`` on that very approval brings it back. ``s`` leaves the record as it is, with no
``saved``; a match that was confirmed leaves none either, but ends no edit. Any other
destination typed over, and a match, make ``kept_edit`` null: no edit is left for a
withdrawal to bring back, but ``proposed`` still counts. Until ``propose`` has run, the row
shows what the user had typed, and ``a`` on that, unedited, makes it the edit again.

**Corrections against a rule** (proposal 0004 section 4, "Rules go stale"). Both count,
in the transaction that writes them, each correction a decision records on a row a rule
proposed (``method = 'rule'``): an account or split the file types over whose ``saved``
record is not the one the row held, as :func:`load_facts` read it. A rebind, an edit
approved as shown, a withdrawal and a correction saved again unchanged are none; a
correction withdrawn and made again is one more. A store older than version 4 cannot count
one, so a decision that would record one there is refused, ``check`` or not
(:class:`staging.StoreError`).

**The FX-leg gate** (:mod:`autobook.pipeline.fx_gate`) runs in the parser over the saved
postings of every row marked ``a`` that is not ``applied``, with the chart as loaded now,
the configured currencies and those staging holds, against the results the review
recorded. It refuses the file where a leg is one Autobook cannot book, or the row's one
candidate was not matched: ``match_held`` says so, or, for a row staged before the gate,
the queue reason of a search that found an entry in several currencies. A row is left
pending, its edit kept, where a destination typed over has an unknown currency the review
did not show; one nobody typed over, whose result is no longer the one shown, is left as
it is. Only an approval of other postings than the file saves is withdrawn there: the user
has replaced it. All of this is reported and the rest is recorded.

No decision rejects a row: the parser refuses ``x``, for a bank line ends in the ledger
(proposal 0005 section 11.2). ``rejected`` is ``autobook resolve --reject``'s alone (not
built; #38), and a row in it is decided like a ``skipped`` one.

Not built: the version gate (no ``version_tuple`` is recorded while there is none),
whether a claim is orphaned, and R5's judgement ``u``, which :func:`decide` refuses.

Pipeline module: must never import `gnucash`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from autobook import staging
from autobook.contracts import CoaContract, ExistingContract, ExistingRequest, Sign
from autobook.pipeline import correlator, fx_gate
from autobook.pipeline.review_parser import (
    Account,
    Decision,
    ListedRow,
    ReviewFacts,
    ReviewFileError,
    SplitPosting,
    StagedRow,
    StaleReviewError,
    parse_review_file,
    read_review_id,
)

if TYPE_CHECKING:
    from autobook.pipeline.classifier import IndexRow
    from autobook.pipeline.normaliser import Normaliser

__all__ = ["corrected_rows", "decide", "load_facts", "record"]

# The refusal of G5, and how the user goes on from it, by the row's status: `review-file`
# lists `pending` rows only.
_REGULAR_NOW = (
    "an entry the review showed as only offered is now a regular match, so `a` cannot book"
    " the line beside it"
)
_GO_ON = {
    "pending": "take a new review",
    "skipped": "run `autobook propose`, then take a new review",
    "approved": (
        "the earlier decision stands; to decide again, save the row with `?` and then take a"
        " new review"
    ),
}

# What `human_correction` keeps of the match a rebind replaced (the spec, R4).
_REBIND = ("matched_entry", "match_source", "applied_entry")

# The outcomes after which the row holds a claim that must be its alone (the spec, G2).
_CLAIMS = frozenset(
    {
        "confirm",
        "chosen",
        "reapprove",
        "reapprove_match",
        "reapprove_rebind",
        "rebind",
        "rebind_again",
        "rebind_unverified",
        "withdraw",
        "withdraw_repair",
    }
)

# The outcomes that record nothing, which G2 does not judge (the spec, G2).
_RECORDS_NOTHING = frozenset({"noop", "kept_orphan", "left_out"})

# The outcomes that record the destination the file gives the row (`_correction`).
_SAVES = frozenset({"create", "queued", "typed_over", "skip"})

# The outcomes that record an approval (R3), and those that end one.
_APPROVES = frozenset(
    {
        "create",
        "confirm",
        "chosen",
        "reapprove",
        "reapprove_match",
        "reapprove_rebind",
        "rebind",
        "rebind_again",
        "rebind_unverified",
    }
)
_ENDS_APPROVAL = frozenset(
    {
        "queued",
        "typed_over",
        "skip",
        "withdraw",
        "withdraw_repair",
    }
)


def _path(account: str | None) -> Account | None:
    return None if account is None else tuple(account.split(":"))


def _splits(text: str | None) -> tuple[SplitPosting, ...]:
    return tuple(SplitPosting(a, cents) for a, cents in staging.load_splits(text))


def _staged(record: staging.ProposalRecord, clearing: set[tuple[str, str, str]]) -> StagedRow:
    columns = record.columns
    # What `review-file` shows as proposed: no one account where a split is stored.
    proposed = None if record.proposed_splits is not None else record.proposed_account
    trade = (proposed, record.source_account, record.currency) in clearing
    # A row staged before the gate has no `match_held` until the next `propose`. That its one
    # candidate moves several currencies, the search said in the reason it queued the row with.
    held = record.match_held or record.queue_reason == correlator._MULTI_CURRENCY_ENTRY
    return StagedRow(
        proposal_id=record.proposal_id,
        date=record.post_date,
        amount=record.amount,
        currency=record.currency,
        source_account=tuple(record.source_account.split(":")),
        status=columns.status,
        revision=columns.revision,
        destination=_path(proposed),
        splits=_splits(record.proposed_splits),
        clearing_destination=_path(proposed) if trade else None,
        approved_account=_path(columns.approved_account),
        approved_splits=_splits(columns.approved_splits),
        matched_entry=columns.matched_entry,
        match_source=columns.match_source,
        applied_entry=columns.applied_entry,
        human_correction=columns.human_correction,
        rule_id=record.rule_id,
        match_held=held,
    )


def load_facts(
    store: staging.Store,
    review_id: str,
    coa: CoaContract,
    configured: Mapping[str, Collection[str]] | None = None,
) -> ReviewFacts:
    """What staging holds for the review ``review_id``, read in the caller's transaction.
    ``configured`` holds the configured source accounts, colon-form, with their currencies,
    which the FX-leg gate adds to those staging holds.

    :raises StaleReviewError: no review of that ID is recorded.
    """
    review = store.review(review_id)
    if review is None:
        raise StaleReviewError("the header names no recorded review", 1)
    listed = {
        proposal: ListedRow(shown["row_id"], shown["revision"], review.baselines.get(proposal))
        for proposal, shown in review.row_revisions.items()
    }
    clearing = store.clearing_accounts()
    currencies = store.held_currencies()
    for account, listed_currencies in (configured or {}).items():
        currencies.setdefault(account, set()).update(listed_currencies)
    return ReviewFacts(
        review_id=review_id,
        listed=listed,
        staged={p: _staged(r, clearing) for p, r in store.proposals(listed).items()},
        coa=coa,
        unlisted=frozenset(store.proposal_ids() - set(listed)),
        claims=tuple(
            (tuple(source.split(":")), currency, entry, proposal)
            for source, currency, entry, proposal in store.claims()
        ),
        accounts=fx_gate.accounts_of(currencies, coa),
        gate_results=review.gate_results,
    )


# --- what the loaded ledger holds ----------------------------------------------------------


class _Ledger:
    """What the loaded ledger holds of the listed rows that hold a match, that the file
    gives one, or that it creates beside an entry G5 judges (:func:`_offered_beside`): the
    entries of each such row's own amount in its source account, within its window, and
    those with an ``autobook-id``, on any date."""

    def __init__(
        self,
        facts: ReviewFacts,
        decisions: Sequence[Decision],
        existing: Callable[[ExistingRequest], ExistingContract],
    ) -> None:
        asked = {
            d.proposal_id
            for d in decisions
            if d.match is not None
            or _offered_beside(facts.staged[d.proposal_id], d, facts.listed[d.proposal_id])
        }
        self._lines = {
            proposal: correlator.Line(
                proposal,
                ":".join(row.source_account),
                row.date,
                row.amount,
                row.currency,
            )
            for proposal, row in facts.staged.items()
            if proposal in facts.listed and (row.matched_entry is not None or proposal in asked)
        }
        searches = map(correlator.search_of, self._lines.values())
        self._answered = existing(
            correlator.ledger_request(
                set().union(*facts.accounts.sources.values()),
                searches=tuple(dict.fromkeys(searches)),
            )
        )

    def resolved(self, proposal: str, identity: str) -> list[tuple[str, Any]]:
        """The entries of ``identity``, each with its review fingerprint."""
        return correlator.resolved_entries(self._lines[proposal], identity, self._answered)

    def fits(self, proposal: str, identity: str, fingerprint: str) -> bool:
        """Whether the entry passes the row's match predicate."""
        return any(
            (entry.claim_key, entry.review_fingerprint) == (identity, fingerprint)
            for entry in correlator.found_entries(self._lines[proposal], self._answered)
        )

    def taken(
        self,
        proposal: str,
        identity: str,
        fingerprint: str,
        claims: Mapping[str, tuple[Account, str, str]],
    ) -> bool:
        """Whether another row of ``claims`` has the entry, also by the hash it was claimed
        by before it gained an ``autobook-id``."""
        held = [
            (":".join(source), currency, entry, other)
            for other, (source, currency, entry) in claims.items()
        ]
        line = self._lines[proposal]
        return correlator.taken(line, identity, fingerprint, self._answered, held)


def _lost(row: StagedRow, ledger: _Ledger) -> bool:
    """G4: whether the row holds a match whose identity resolves to no entry."""
    return (
        row.status in ("pending", "approved")
        and row.matched_entry is not None
        and _source(row) in ("search", "chosen")
        and not ledger.resolved(row.proposal_id, row.matched_entry)
    )


def _match_lines(listed: ListedRow) -> list[Mapping[str, Any]]:
    """The lines of kind ``m`` the review showed under the row."""
    lines = (listed.baseline or {}).get("lines", [])
    return [line for line in lines if line["id"].startswith("m")]


def _offered_beside(
    row: StagedRow, decision: Decision, listed: ListedRow
) -> set[tuple[str, str]]:
    """The entries G5 judges, each by identity and review fingerprint: those the review
    showed as ones section 7 only offers (``fx_offered``), where the decision would create
    the row beside them, queued or not. None where it creates nothing: the ledger is then
    not searched for any, so that a search that fails ends no save it is not needed for."""
    edit_kept = decision.searches_changed or decision.unshown_currency
    creates = decision.kind == "create" and not (edit_kept or decision.gate_changed)
    if not creates or row.status in ("unverified", "applied"):
        return set()
    return {
        (entry["identity"], entry["fingerprint"])
        for line in _match_lines(listed)
        if line["fx_offered"]
        for entry in line["entries"]
    }


def _only_offered(row: StagedRow, listed: ListedRow) -> bool:
    """G3's exception: the review showed the row's match as one section 7 only offers, on
    every line that can confirm it. That it still only offers it is G5's to check
    (:func:`_regular_now`)."""
    holding = [
        line
        for line in _match_lines(listed)
        if any(e["identity"] == row.matched_entry for e in line["entries"])
    ]
    return bool(holding) and all(line["fx_offered"] for line in holding)


def _regular_now(
    facts: ReviewFacts, row: StagedRow, offered: Collection[tuple[str, str]], ledger: _Ledger
) -> bool:
    """G5: whether one of the ``offered`` entries (:func:`_offered_beside`) is still in the
    ledger as shown, and section 7 no longer only offers it, so that it is a match like any
    other. Whatever the row's match is by now."""
    source = ":".join(row.source_account)
    return any(
        not fx_gate.only_offered(source, row.currency, entry, facts.accounts)
        for identity, shown in offered
        for fingerprint, entry in ledger.resolved(row.proposal_id, identity)
        if fingerprint == shown
    )


def _check_entry(decision: Decision, listed: ListedRow, ledger: _Ledger) -> None:
    """G2, over the ledger: the entry a row takes or keeps is there once, as shown."""
    match = decision.match
    assert match is not None  # noqa: S101 - the caller sees to it
    # A held match stands for the identical copies the review counted, and no more. A line
    # that takes `m`, or that `a` confirms, stands for one entry.
    found = ledger.resolved(decision.proposal_id, match.identity)
    if not 1 <= len(found) <= match.count:
        reason = (
            "the ledger no longer holds the matched entry as the review showed it: it was"
            " edited, deleted or copied"
        )
    elif any(fingerprint != match.fingerprint for fingerprint, _ in found):
        reason = "the matched entry has changed since the review"
    elif not ledger.fits(decision.proposal_id, match.identity, match.fingerprint):
        reason = "the matched entry no longer fits the line"
    else:
        return
    raise ReviewFileError(reason, decision.line, listed.row_id)


# --- the decide table ---------------------------------------------------------------------


def _rebind(row: StagedRow) -> dict[str, Any]:
    """The match a rebind replaced, where ``human_correction`` holds one."""
    kept = {} if row.human_correction is None else json.loads(row.human_correction)
    if "matched_entry" not in kept:
        return {}
    return {key: kept.get(key) for key in _REBIND}


def _source(row: StagedRow) -> str:
    """The spec's *Match* column."""
    if row.matched_entry is None:
        return "none"
    repaired = (
        row.match_source == "rebound"
        and row.status == "approved"
        and row.applied_entry is None
        and _rebind(row).get("applied_entry") is not None
    )
    return "repaired" if repaired else str(row.match_source)


def _entry(decision: Decision) -> str | None:
    return None if decision.match is None else decision.match.identity


def _recorded(row: StagedRow) -> object:
    """The destination a created row holds."""
    return (
        row.approved_splits
        or row.approved_account
        or row.splits
        or row.clearing_destination
        or row.destination
    )


def _as_recorded(row: StagedRow, decision: Decision) -> bool:
    """Whether the decision is the one an ``unverified`` or ``applied`` row holds."""
    source = _source(row)
    if decision.kind == "create":
        return source == "none" and (decision.splits or decision.destination) == _recorded(row)
    if decision.kind == "confirm" and source != "search":
        return False
    return _entry(decision) == row.matched_entry


class _Table:
    """One row's state and decoded decision, and the outcome R4 gives the pair."""

    def __init__(
        self,
        row: StagedRow,
        decision: Decision,
        listed: ListedRow,
        *,
        only_offered: bool,
        regular_now: bool,
    ) -> None:
        self.only_offered = only_offered
        self.regular_now = regular_now
        self.row = row
        self.decision = decision
        self.listed = listed
        baseline = listed.baseline or {}
        self.orphan_offer = baseline.get("offer") == "orphan"
        self.orphaned_claim = baseline.get("orphaned_claim")
        self.source = _source(row)

    def refuse(self, reason: str) -> ReviewFileError:
        return ReviewFileError(reason, self.decision.line, self.listed.row_id)

    def shown_orphan(self) -> None:
        """L3: on an applied or repaired row, only the orphan the review showed."""
        if self.row.orphaned and self.orphaned_claim != self.row.matched_entry:
            raise self.refuse("the review showed another orphaned match of the row")

    def only_orphan_decisions(self) -> None:
        """K1."""
        if self.orphan_offer and self.decision.kind in ("create", "confirm", "skip"):
            raise self.refuse("an orphaned row takes only `m`")

    def outcome(self) -> str:
        if self.decision.gate_changed:
            return "withdraw" if self.replaces_approval() else "left_out"
        if self.row.status == "unverified":
            return self.unverified()
        if self.row.status == "applied":
            return self.applied()
        if self.source == "repaired":
            return self.repaired()
        return self.unapplied()

    def replaces_approval(self) -> bool:
        """Whether the row is approved with other postings than the file saves."""
        row, decision = self.row, self.decision
        approved = row.approved_splits or row.approved_account
        saved = decision.splits or decision.destination
        return row.status == "approved" and approved not in (None, saved)

    def unapplied(self) -> str:  # noqa: PLR0911, PLR0912 - one per cell of R4's table
        """``pending``, ``approved``, ``skipped`` and ``rejected``."""
        row, decision, kind = self.row, self.decision, self.decision.kind
        chosen = self.source in ("chosen", "rebound")
        if kind in ("keep", "omitted"):
            if row.status != "approved":
                return "noop"
            return "kept_orphan" if row.orphaned and chosen else "withdraw"
        same = row.status != "pending" and _entry(decision) == row.matched_entry
        if row.orphaned:
            if not self.orphan_offer:
                raise self.refuse("the row's match was orphaned after the review was written")
            self.only_orphan_decisions()
            if self.source in ("search", "chosen") and not same:
                return "rebind"
            raise self.refuse("this candidate cannot rebind the orphaned row")
        if self.orphan_offer:
            self.only_orphan_decisions()
            if self.source == "chosen":
                return "chosen"
            if self.source == "rebound" and same:
                return "reapprove_rebind"
            raise self.refuse("the orphaned match the review showed has gone")
        if kind == "match":
            if self.source != "rebound":
                return "chosen"
            if same:
                return "reapprove_rebind"
            raise self.refuse("a different candidate under a rebound row")
        if self.source == "rebound" and row.status in ("pending", "approved"):
            raise self.refuse("this would clear a rebind and restore an orphaned claim")
        if kind == "skip":
            return "noop" if row.status == "skipped" else "skip"
        if decision.searches_changed or decision.unshown_currency:
            return "typed_over"
        if kind == "confirm":
            return "confirm"
        if self.regular_now:  # G5: what is left is a create, queued or not
            again = _GO_ON.get(row.status, _GO_ON["pending"])
            raise self.refuse(f"{_REGULAR_NOW}: {again}")
        unshown = decision.held_source != "search" and not decision.typed_over
        unshown = unshown and not self.only_offered  # G3's exception
        if row.status in ("pending", "approved") and self.source == "search" and unshown:
            raise self.refuse("a create over a match the review did not show as proposed")
        return "queued" if decision.queued else "create"

    def unverified(self) -> str:
        row, decision, kind = self.row, self.decision, self.decision.kind
        if decision.typed_over:
            raise self.refuse("an unverified row takes no edit")
        if kind in ("keep", "omitted"):
            return "noop"
        self.only_orphan_decisions()
        if kind == "skip":
            return "noop"
        if kind == "match":
            if self.source == "none":
                raise self.refuse("a row is never both matched and created")
            if row.orphaned:
                new = _entry(decision) != row.matched_entry
                if self.orphan_offer and self.source in ("search", "chosen") and new:
                    return "rebind_unverified"
                raise self.refuse("this candidate cannot rebind the orphaned row")
        elif row.orphaned and self.source != "none":
            raise self.refuse("the row's match was orphaned after the review was written")
        if not _as_recorded(row, decision):
            raise self.refuse("an unverified row is reapproved only as it stands")
        if kind == "match":
            return "reapprove_match"
        return "noop" if decision.queued else "reapprove"

    def applied(self) -> str:
        kind = self.decision.kind
        if kind in ("keep", "omitted"):
            return "noop"
        needs_undo = "another decision on an applied row needs `autobook undo`"
        if self.orphan_offer:
            self.only_orphan_decisions()
            if kind == "match" and _entry(self.decision) == self.row.matched_entry:
                return "noop"
            if not self.row.orphaned:
                raise self.refuse(needs_undo)
            self.shown_orphan()
            return "rebind"
        if kind in ("create", "confirm", "match") and _as_recorded(self.row, self.decision):
            return "noop"
        raise self.refuse(needs_undo)

    def repaired(self) -> str:
        """An ``approved`` row whose rebind repaired an applied row and is not applied."""
        row, decision, kind = self.row, self.decision, self.decision.kind
        unseen = "the row's match was orphaned after the review was written"
        if kind in ("keep", "omitted"):
            if row.orphaned:
                if self.orphan_offer:
                    return "kept_orphan"
                raise self.refuse(unseen)
            if decision.held_source != "rebound":
                raise self.refuse("the review did not show the repair it would withdraw")
            return "withdraw_repair"
        self.only_orphan_decisions()
        if row.orphaned and not self.orphan_offer:
            raise self.refuse(unseen)
        if kind != "match":
            raise self.refuse("this would clear a rebind and restore an orphaned claim")
        same = _entry(decision) == row.matched_entry
        if row.orphaned:
            if same:
                raise self.refuse("this candidate cannot rebind the orphaned row")
            self.shown_orphan()
            return "rebind_again"
        if same:
            return "reapprove_rebind"
        raise self.refuse("a different candidate under a rebound row")


# --- what an outcome records ---------------------------------------------------------------


def _plain(destination: Account | None, splits: Sequence[SplitPosting]) -> object:
    """A destination as ``human_correction`` holds it."""
    if splits:
        return [{"account": list(p.account), "amount_cents": p.amount} for p in splits]
    return None if destination is None else list(destination)


def _correction(row: StagedRow, decision: Decision) -> dict[str, Any] | None:
    """What was proposed and what was saved, None where they are the same."""
    if not decision.typed_over:
        return None
    proposed = _plain(row.clearing_destination or row.destination, row.splits)
    return {"proposed": proposed, "saved": _plain(decision.destination, decision.splits)}


def _edit_history(row: StagedRow) -> tuple[object, object, bool] | None:
    """Of a row with a kept edit, or with the record of one (``kept_edit``): what the
    classifier had proposed; the edit, None where none is left to bring back; and whether the
    edit is over. None for any other row."""
    record = staging.load_correction(row.human_correction)
    proposed, saved = record.get("proposed"), record.get("saved")
    if row.status == "pending" and saved is not None:
        return proposed, saved, False
    if "kept_edit" not in record:
        return None
    edit = record["kept_edit"]
    # Neither a match the user confirmed or chose nor the account typed back saves anything.
    matched = row.status in ("approved", "unverified", "applied") and row.matched_entry
    return proposed, edit, edit is None or ("saved" not in record and not matched)


def _carried(
    outcome: str, row: StagedRow, decision: Decision, changes: dict[str, Any]
) -> dict[str, Any]:
    """``changes`` with the ``human_correction`` that a row with a kept edit, or with the
    record of one, gets; those of any other row are what ``outcome`` sets."""
    history = _edit_history(row)
    if history is None:
        return changes
    proposed, edit, over = history
    if outcome == "withdraw":
        member = "kept_edit" if edit is None else "saved"
        return {**changes, "human_correction": {"proposed": proposed, member: edit}}
    if outcome in _SAVES:
        saved = _plain(decision.destination, decision.splits)
        if outcome == "skip" and not decision.typed_over:
            # It approves nothing, so whatever the row shows, nobody has taken the edit back.
            saved = proposed if over else edit
        record = {"proposed": proposed}
        if saved != proposed:
            record["saved"] = saved
            if over:  # what the row shows is the user's own, and nobody typed over it
                edit = None if decision.typed_over else saved
    elif "human_correction" in changes:  # a match or a rebind saves no destination
        record = {**(changes["human_correction"] or {}), "proposed": proposed}
        edit = None if over else edit
    else:
        return changes  # the record stands, or nothing is recorded at all
    if changes.get("status", row.status) != "pending" or "saved" not in record:
        record["kept_edit"] = edit
    return {**changes, "human_correction": record}


def _changes(  # noqa: PLR0912 - one case per outcome
    outcome: str, row: StagedRow, decision: Decision
) -> dict[str, Any]:
    """The columns ``outcome`` sets, as typed values."""
    source = _source(row)
    kept = _rebind(row)
    unmatched = {"matched_entry": None, "match_source": None}
    unapproved: dict[str, Any] = {"approved_account": None, "approved_splits": ()}
    saved = {"approved_account": decision.destination, "approved_splits": decision.splits}
    rebound = {
        "matched_entry": _entry(decision),
        "match_source": "rebound",
        "applied_entry": None,
    }
    replaced = {
        "matched_entry": row.matched_entry,
        "match_source": row.match_source,
        "applied_entry": row.applied_entry,
    }
    changes: dict[str, Any]
    match outcome:
        case "noop" | "kept_orphan" | "left_out":
            return {}
        case "withdraw":
            changes = {"status": "pending", **unapproved, "human_correction": None}
            if source == "rebound":
                if not kept.get("matched_entry"):
                    raise ValueError("a rebound row holds no record of its former match")
                changes["matched_entry"] = kept["matched_entry"]
                changes["match_source"] = kept["match_source"] or "search"
            elif source == "chosen":
                changes.update(unmatched)
        case "withdraw_repair":
            changes = {"status": "applied", **unapproved, "human_correction": None, **kept}
        case "create" | "queued":
            changes = {
                "status": "approved",
                **saved,
                "human_correction": _correction(row, decision),
                **unmatched,
            }
            if outcome == "queued":
                changes.update(status="pending", **unapproved)
        case "typed_over":
            changes = {
                "status": "pending",
                **unapproved,
                "human_correction": _correction(row, decision),
            }
            if source != "search" or row.status in ("skipped", "rejected"):
                changes.update(unmatched)
        case "confirm" | "chosen":
            changes = {
                "status": "approved",
                **unapproved,
                "human_correction": None,
                "matched_entry": _entry(decision),
                "match_source": "search" if outcome == "confirm" else "chosen",
            }
        case "reapprove_rebind":
            changes = {"status": "approved", **unapproved}
        case "rebind":
            changes = {
                "status": "approved",
                **unapproved,
                **rebound,
                "human_correction": replaced,
            }
        case "rebind_again":
            changes = {"status": "approved", **unapproved, **rebound}
        case "skip":
            changes = {
                "status": "skipped",
                **unapproved,
                "human_correction": _correction(row, decision),
            }
            if row.status == "approved" and source == "chosen":
                changes.update(unmatched)
        case "reapprove":
            changes = dict(saved) if decision.kind == "create" else {}
        case "reapprove_match":
            changes = {"match_source": "chosen"} if source == "search" else {}
        case "rebind_unverified":
            changes = {**rebound, "human_correction": replaced}
        case _:
            raise AssertionError(outcome)
    return changes


def _current(row: StagedRow, column: str) -> object:
    if column == "human_correction":
        return None if row.human_correction is None else json.loads(row.human_correction)
    return getattr(row, column)


def _stored(column: str, value: Any) -> Any:
    """A typed value as the column holds it."""
    if column == "approved_account":
        return None if value is None else ":".join(value)
    if column == "approved_splits":
        return staging.dump_splits((p.account, p.amount) for p in value) if value else None
    if column == "human_correction":
        return None if value is None else json.dumps(value)
    return value


def _check_claims(
    facts: ReviewFacts,
    planned: Mapping[str, Mapping[str, Any]],
    taking: Sequence[Decision],
) -> dict[str, tuple[Account, str, str]]:
    """G2, over staging: once the whole file is recorded, an entry a row takes, keeps or
    restores is claimed by no other row of its source account and currency."""
    claims = {
        proposal: (source, currency, entry)
        for source, currency, entry, proposal in facts.claims
    }
    for proposal, changes in planned.items():
        row = facts.staged[proposal]
        status = changes.get("status", row.status)
        entry = changes.get("matched_entry", row.matched_entry)
        claims.pop(proposal, None)
        if entry is not None and status not in ("skipped", "rejected"):
            claims[proposal] = (row.source_account, row.currency, entry)
    for decision in taking:
        claim = claims.get(decision.proposal_id)
        if claim is not None and list(claims.values()).count(claim) > 1:
            raise ReviewFileError(
                "another row already claims the matched entry",
                decision.line,
                facts.listed[decision.proposal_id].row_id,
            )
    return claims


def _check_reasserted(row: StagedRow, decision: Decision, listed: ListedRow) -> None:
    """G2: a ``match`` that re-asserts the match the review held is accepted only where
    the row is still ``approved`` and holds that match, as its ``matched_entry`` with the
    ``match_source`` the review held. A later decision, of another file or of this review
    saved before with another mark, is never overridden by an older review (C205 to
    C207)."""
    holds = (
        row.status == "approved"
        and row.matched_entry == _entry(decision)
        and row.match_source == decision.held_source
    )
    if not holds:
        raise ReviewFileError(
            "the row no longer holds the match the review showed", decision.line, listed.row_id
        )


def _left_out(row_id: str, status: str, *, withdrawn: bool) -> str:
    """What to tell the user of a row that is not decided because the gate's result changed:
    it is left as it was, unless its approval is ``withdrawn``. A review lists ``pending``
    rows only, so for any other a new one is no way out."""
    changed = "the FX-leg gate's result is not the one the review showed"
    again = "review it again after `autobook propose`"
    if withdrawn:
        return (
            f"row {row_id}: no longer approved, since the file books it elsewhere and"
            f" {changed}; {again}"
        )
    if status == "pending":
        return f"row {row_id}: left as it was, {changed}; {again}"
    if status == "approved":
        return (
            f"row {row_id}: left as it was, still approved, though {changed}; to withdraw"
            " the approval, mark it `?` in this file and run `autobook decide` again"
        )
    return f"row {row_id}: left as it was, still {status}, since {changed}"


def _check_lost(decision: Decision, listed: ListedRow) -> None:
    """G4: no file approves a row whose match is lost. It overrides the table: every
    ``match`` and ``confirm``, and every create with Edited ``no``, also one that would
    only be queued or left out."""
    edited = decision.searches_changed or decision.unshown_currency
    if decision.kind in ("confirm", "match") or (decision.kind == "create" and not edited):
        raise ReviewFileError(
            "the row's recorded match is no longer in the ledger, so the row cannot be"
            " approved: mark it `?` or `s`, then run `autobook propose`",
            decision.line,
            listed.row_id,
        )


def _notices(outcome: str, row: StagedRow, decision: Decision, row_id: str) -> list[str]:
    """What to tell the user of one row."""
    notices: list[str] = []
    if outcome == "kept_orphan":
        notices.append(f"row {row_id}: its orphaned match was not cleared")
    if outcome == "queued":
        notices.append(f"row {row_id}: queued, its source or clearing account cannot book it")
    if decision.gate_changed:
        withdrawn = outcome == "withdraw"
        notices.append(_left_out(row_id, row.status, withdrawn=withdrawn))
    if outcome == "typed_over":
        why = "the edit changes what is searched for the row, so"
        if decision.unshown_currency:
            why = (
                "the `open` directive of the account it books to should name the row's"
                " currency; then"
            )
        notices.append(
            f"row {row_id}: not approved, its edit is kept; {why} run `autobook propose` and"
            " review it again"
        )
    return notices


def _check_matched(
    facts: ReviewFacts,
    planned: Mapping[str, Mapping[str, Any]],
    taking: Sequence[Decision],
    ledger: _Ledger | None,
) -> None:
    """G2 for the rows that take or keep an entry: the claims of staging once the whole
    file is recorded, and, with ``ledger``, the entry each one matches."""
    matching = [d for d in taking if d.match is not None] if ledger is not None else []
    for decision in matching:
        assert ledger is not None  # noqa: S101 - `matching` is empty without one
        _check_entry(decision, facts.listed[decision.proposal_id], ledger)
    claims = _check_claims(facts, planned, taking)
    for decision in matching:
        match = decision.match
        assert ledger is not None  # noqa: S101 - as above
        assert match is not None  # noqa: S101 - `matching` holds no other
        if ledger.taken(decision.proposal_id, match.identity, match.fingerprint, claims):
            raise ReviewFileError(
                "another row already claims the matched entry",
                decision.line,
                facts.listed[decision.proposal_id].row_id,
            )


def _plan(
    facts: ReviewFacts, decisions: Sequence[Decision], ledger: _Ledger | None
) -> tuple[dict[str, dict[str, Any]], dict[str, Mapping[str, Any] | None], list[str]]:
    """For each row the decisions change, the columns that change; for each whose approval
    they set or end, the approval; and what to tell the user. Raises where the decide
    table, a claim or the loaded ledger refuses the file. Without ``ledger`` nothing is
    asked of one."""
    planned: dict[str, dict[str, Any]] = {}
    approvals: dict[str, Mapping[str, Any] | None] = {}
    taking: list[Decision] = []
    notices: list[str] = []
    for decision in decisions:
        row = facts.staged[decision.proposal_id]
        listed = facts.listed[decision.proposal_id]
        lost = ledger is not None and _lost(row, ledger)
        if lost:
            _check_lost(decision, listed)
        offered = _offered_beside(row, decision, listed)
        table = _Table(
            row,
            decision,
            listed,
            only_offered=ledger is not None and _only_offered(row, listed),
            regular_now=ledger is not None and _regular_now(facts, row, offered, ledger),
        )
        outcome = table.outcome()
        if decision.reasserts and outcome not in _RECORDS_NOTHING:
            _check_reasserted(row, decision, listed)
        recorded = _carried(outcome, row, decision, _changes(outcome, row, decision))
        changes = {
            column: value
            for column, value in recorded.items()
            if value != _current(row, column)
        }
        given_up = "matched_entry" in changes and changes["matched_entry"] is None
        if lost and (decision.kind == "skip" or given_up):
            # No review written before can approve the row over what was given up (G4).
            changes["revision"] = row.revision + 1
        if changes:
            planned[decision.proposal_id] = changes
        if outcome in _APPROVES:
            approvals[decision.proposal_id] = decision.approval
        elif outcome in _ENDS_APPROVAL:
            approvals[decision.proposal_id] = None
        # A withdrawal takes a claim only where it restores the entry a rebind replaced.
        if outcome in _CLAIMS and (outcome != "withdraw" or changes.get("matched_entry")):
            taking.append(decision)
        notices += _notices(outcome, row, decision, listed.row_id)
    _check_matched(facts, planned, taking, ledger)
    return planned, approvals, notices


def _saved(correction: object) -> tuple[bool, object]:
    """Whether a ``human_correction`` holds a saved destination, and which."""
    if isinstance(correction, dict) and "saved" in correction:
        return True, correction["saved"]
    return False, None


def _counted(
    store: staging.Store,
    facts: ReviewFacts,
    decisions: Sequence[Decision],
    planned: Mapping[str, Mapping[str, Any]],
) -> dict[str, int]:
    """For each rule, how many corrections against it the ``planned`` changes record: a
    row it proposed that the ``decisions`` type over and whose new ``human_correction``
    saves a destination other than the one the row held as ``facts`` read it (none held
    counts as other).

    :raises staging.StoreError: there is one, and the store cannot count it.
    """
    typed = {decision.proposal_id for decision in decisions if decision.typed_over}
    counted: dict[str, int] = {}
    for proposal, changes in planned.items():
        row = facts.staged[proposal]
        if proposal not in typed or row.rule_id is None or "human_correction" not in changes:
            continue
        saves, saved = _saved(changes["human_correction"])
        held, before = _saved(_current(row, "human_correction"))
        if saves and not (held and before == saved):
            counted[row.rule_id] = counted.get(row.rule_id, 0) + 1
    if counted and not store.counts_corrections:
        raise staging.StoreError(
            "a correction against a rule needs the staging store at version 4, which"
            " `autobook review-file` upgrades it to; nothing was recorded"
        )
    return counted


def _write(
    store: staging.Store,
    planned: Mapping[str, Mapping[str, Any]],
    counted: Mapping[str, int],
) -> None:
    records = store.proposals(planned)
    for proposal, changes in planned.items():
        columns = replace(
            records[proposal].columns,
            **{column: _stored(column, value) for column, value in changes.items()},
        )
        store.decide_row(proposal, columns)
    store.count_corrections(counted)


def record(
    store: staging.Store, facts: ReviewFacts, decisions: Sequence[Decision]
) -> list[str]:
    """Record the typed ``decisions`` over ``facts`` (:func:`load_facts`), all of them or,
    where one is refused, none; what to tell the user. The caller holds the store's
    transaction, the one the facts were read in.

    :raises ReviewFileError: the decide table (R4) or a claim refuses a decision.
    :raises staging.StoreError: a correction against a rule, on a store older than
        version 4.
    """
    planned, approvals, notices = _plan(facts, decisions, None)
    _write(store, planned, _counted(store, facts, decisions, planned))
    store.record_approvals(facts.review_id, approvals)
    return notices


def decide(
    store: staging.Store,
    data: bytes,
    coa: CoaContract,
    configured: Mapping[str, Collection[str]],
    existing: Callable[[ExistingRequest], ExistingContract],
    *,
    check: bool = False,
) -> list[str]:
    """Parse the saved review file ``data`` and record its decisions; with ``check``,
    validate them and record nothing. ``configured`` is :func:`load_facts`'s, and
    ``existing`` answers for the loaded ledger. The caller holds the store's transaction.

    :raises ReviewFileError: the file does not parse, or a decision is refused (exit 5).
    :raises StaleReviewError: the file is not of a current review (exit 3).
    :raises staging.StoreError: a correction against a rule, on a store older than
        version 4 (exit 2), with ``check`` too.
    """
    # deferred: #46 - the version gate compares `reviews.version_tuple` here
    facts = load_facts(store, read_review_id(data), coa, configured)
    decisions = parse_review_file(data, facts)
    for decision in decisions:
        # deferred: #127 - nothing keeps a judgement yet, and no create over a trade
        # match (`u`) has one to replace.
        if decision.marked_u:
            raise ReviewFileError(
                "`u` cannot be recorded yet",
                decision.line,
                facts.listed[decision.proposal_id].row_id,
            )
    planned, approvals, notices = _plan(facts, decisions, _Ledger(facts, decisions, existing))
    counted = _counted(store, facts, decisions, planned)
    if not check:
        _write(store, planned, counted)
        store.record_approvals(facts.review_id, approvals)
    return notices


# --- what the index learns -----------------------------------------------------------------


def corrected_rows(store: staging.Store, normaliser: Normaliser) -> list[IndexRow]:
    """The rows the user corrected, as ``corrected`` rows of the kNN index (ch.5,
    *Staging store*): approved or applied, with a saved destination that is not the one the
    classifier proposed (:meth:`autobook.staging.Store.corrected`). They are never rows of
    the ``corpus`` contract."""
    # numpy and scikit-learn are imported only where an index is fed.
    from autobook.pipeline.classifier import IndexRow  # noqa: PLC0415

    rows: list[IndexRow] = []
    for memo, source, amount, destination, day in store.corrected():
        account = tuple(source.split(":"))
        normalised = normaliser.normalise(memo, account)
        sign: Sign = "out" if amount < 0 else "in"
        rows.append(
            IndexRow(
                token=normalised.token,
                source_account=account,
                sign=sign,
                destination_account=tuple(destination.split(":")),
                post_date=day,
                provenance="corrected",
                normaliser_version=normalised.version,
            )
        )
    return rows
