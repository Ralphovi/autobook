"""Disposition — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Disposition*), proposal
0005 sections 6, 7 and 8, and proposal 0004 section 4.

What is built: the disposition of pending rows, which ``autobook propose`` runs after
admission. :func:`load_inputs` reads the rules file and the normaliser profiles, before
the staging store is opened and the ledger loads; :func:`disposition_rows` decides each
row it is given and returns what to stage, without writing it
(:meth:`autobook.staging.Store.classify_row` does). In order (proposal 0005 section 7):

1. **Search.** Each row but a trade line is searched in the ledger
   (:func:`autobook.pipeline.correlator.match_existing`); an earlier match the search
   found, of any row given, is dropped first and found again or not. One candidate is
   ``match_existing``, with no proposal; a row the search queues is classified all the
   same, to show a proposal, and keeps the search's reason, unless the gate holds it. A
   row of a source account that is not configured is never matched and claims nothing: its
   search only tells whether an entry may be its line.
2. **Classify** every row that is not matched through the rules file and then kNN
   (:func:`autobook.pipeline.rules.classify`). A decided row is ``create`` or
   ``create_split``; any other is ``queue``, with the engine's code and the rule IDs as
   its reason. The **FX-leg gate** (:mod:`autobook.pipeline.fx_gate`) then looks at the
   postings the row would get, those that validation discarded included, for a currency or
   for another part of a split: a row whose excluded leg a deciding rule leads into is
   ``out_of_scope``, any other row it holds is ``queue``. So is one whose line an approved
   row books from its other side ("pending transfer"): the user has nothing to book by hand
   there. An approved row books one line, a held one only where no better one is there
   (:func:`_taken`). A held row is not eligible for step 3, so step 4 passes it by too.
3. **Pair** the transfers between the user's own accounts over every ``pending`` and
   ``approved`` row (:func:`autobook.pipeline.correlator.correlate_transfers`), which
   replaces ``transfers_pending``, the one thing this module writes. A held row's line
   counts as a counterpart wherever the row leads, for its rule or guess may be the one
   that is wrong. An approved row is the user's decision: its reservations stand whatever
   the pairing says of it, and a pending row that would book the same movement is queued.
4. **Screen** the creates that remain against the entries Autobook has booked
   (:func:`autobook.pipeline.correlator.screen_creates`).

No column of an approved row is changed.

An **early match is provisional**. A row with one candidate is classified too, and where
the gate holds the candidate's postings or the row's own, the match is dropped and the rows
that could take the entry are searched again without it, until no match is dropped. Such a
row has no ``matched_entry`` and claims nothing. Unless another row takes the entry, it is
staged ``match_held``, under which ``decide`` refuses to create beside the entry. So is a
row the search queued over one candidate that moves more than one currency, or that the
gate would have dropped, and an ``out_of_scope`` row for which the search found any entry.

**Holds** replace the disposition and the reason and keep the proposal. The first that
applies counts:

1. the source account is not configured;
2. the source account has more than one currency;
3. the source account, as the ledger opens it now, cannot take the line: it is not open on
   the line's date, or its ``open`` does not declare the line's currency. Admission checked
   both, but the ledger may have changed since;
4. a trade line stays as the engine queued it (no clearing account can be configured
   yet, #127).

The first three go before ``out_of_scope`` too: such a row stays ``queue``, and the gate's
result, which is stored all the same, bars a create in ``decide``. Only a row that was
``out_of_scope`` before its source account left the configuration stays so while the gate
excludes it. Where neither of them applies, the gate's reason goes before the search's; it
is followed by the search's where that found no one entry (several candidates), since
``match_held`` then says nothing of them, and by "pending transfer" where an approved row
books the line.

The currencies of an account are those the configuration lists for it together with every
currency staging holds for it from admitted statements, so a list narrowed later hides
none.

Not built: the LLM tail (#45), the trade screens (#127), payment providers (#233) and
pre-marking (#46).

The rules file and the profiles are personal data (ch.8 section 8.5): no reason or error
here holds a memo, a name, an account or an amount of a row.

Pipeline module: must never import `beancount`; the ledger reaches it as the ``coa``,
``corpus`` and ``existing`` contracts. It imports numpy and scikit-learn, so
``autobook.cli`` imports it only inside the command that needs it.
"""

from __future__ import annotations

import datetime
import functools
import hashlib
import json
import os
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Final

from autobook import contracts, staging
from autobook.config import Config, KnnThresholds
from autobook.contracts import (
    Candidate,
    CoaContract,
    CorpusContract,
    ExistingContract,
    ExistingRequest,
    ExistingSearch,
    ScreenWindow,
    Sign,
)
from autobook.pipeline import correlator, decide, fx_gate, normaliser, rule_staleness, rules
from autobook.pipeline.classifier import HALF_LIFE_DAYS, KnnIndex, KnnResult, index_rows
from autobook.staging import (
    ProposalColumns,
    ProposalRecord,
    Reservation,
    Store,
    UnclassifiedProposal,
)

__all__ = [
    "CLASSIFIER_VERSION",
    "Existing",
    "InputError",
    "Inputs",
    "disposition_rows",
    "load_inputs",
]

# Raise it when the code changes what is decided for a row.
CLASSIFIER_VERSION: Final = 3

# Answers one request of the `existing` contract, on the load of the ``coa`` and the
# ``corpus``.
Existing = Callable[[ExistingRequest], ExistingContract]

_DIGEST_DIGITS: Final = 12
_NO_RULES: Final = b"version = 1\n"  # a rules file that holds no rule

# Queue reason of a row whose one candidate the FX-leg gate kept from matching: fixed text.
_UNCONFIRMED: Final = "an entry already in the ledger needs your confirmation"

# Queue reasons of a source account the ledger changed since admission: fixed text.
_SOURCE_NOT_OPEN: Final = "the source account is not open on the line's date"
_SOURCE_CURRENCY: Final = "the source account does not declare the line's currency"

# A row's destination postings: each account path and its cents, with the ledger's sign.
_Postings = tuple[tuple[tuple[str, ...], int], ...]
# The same, or what an entry moves in each account, which need not be whole cents.
_Leads = Iterable[tuple[tuple[str, ...], int | Decimal]]


class InputError(Exception):
    """The rules file or a normaliser profile cannot be used; the text is safe to show."""


@dataclass(frozen=True)
class _Gated:
    """A row classified and gated: the engine's answer as staging stores it, no hold
    applied, the ``postings`` the row would get (a discarded destination's included), the
    legs the gate holds of them and whether a deciding rule leads there. Or, of a source
    account that is not configured, the proposal the row keeps (:func:`_kept`)."""

    columns: ProposalColumns
    postings: _Postings
    legs: tuple[fx_gate.Leg, ...]
    deciding: bool


@dataclass(frozen=True)
class _Searched:
    """What the ledger search says, by proposal ID. ``matches`` holds the rows of the
    configured sources whose match, if they have one, stands. The others are of any source:
    ``found``, the rows with any candidate; ``unconfirmed``, those of them with one that only
    the user can confirm; and ``gate_held``, those of these where the FX-leg gate is why.
    ``claims`` are those in force with the matches, as :meth:`Store.claims` gives them."""

    matches: dict[str, correlator.MatchResult]
    found: set[str]
    unconfirmed: set[str]
    gate_held: set[str]
    claims: list[correlator._Claim]


_Rank = tuple[int, bool, bool]  # of `_fits`, the best first
_SIDES: Final[_Rank] = (0, False, False)
_OPEN: Final[_Rank] = (1, False, False)
_HELD: Final = 2


@dataclass(frozen=True, order=True)
class _Fit:
    """That each of the approved rows ``by``, the nearest in time first, may book ``line`` from
    its other side. In order: the best ``rank`` first (:func:`_fits`), then the line nearest
    to one of them, then the earliest."""

    rank: _Rank
    apart: datetime.timedelta
    day: datetime.date
    line: str
    by: tuple[str, ...]


@dataclass(frozen=True)
class Inputs:
    """What classification reads besides the ledger, the configuration and staging."""

    rules: rules.Rules
    normaliser: normaliser.Normaliser
    classifier_version: str


def load_inputs(knn: KnnThresholds | None) -> Inputs:
    """Read the rules file (:func:`autobook.pipeline.rules.default_path`; none there
    means no rules) and the normaliser profiles.

    :raises InputError: either is there and is not accepted.
    """
    try:
        content = _rules_content(rules.default_path())
        loaded = rules.loads(_NO_RULES if content is None else content)
    except rules.RulesError as exc:
        raise InputError(str(exc)) from None
    try:
        profiles = normaliser.load()
    except (ValueError, RecursionError, OverflowError):
        # A `NormaliserError` can quote paths and patterns: its text is not passed on.
        raise InputError(
            "the normaliser profiles or accounts.toml in the user configuration directory "
            "are not accepted; nothing was recorded"
        ) from None
    return Inputs(loaded, profiles, _classifier_version(content, knn))


def _rules_content(path: Path) -> bytes | None:
    """The bytes of the rules file, or None where there is none."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        pass  # something may be there: reading it says what is wrong
    return rules.read(path)


def _classifier_version(content: bytes | None, knn: KnnThresholds | None) -> str:
    """``<CLASSIFIER_VERSION>-<digest>`` over the rules file's bytes and the kNN
    settings."""
    settings = json.dumps(
        {
            "rules": None if content is None else hashlib.sha256(content).hexdigest(),
            "knn": None if knn is None else [knn.max_distance, knn.min_margin],
            "half_life_days": HALF_LIFE_DAYS,
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(settings.encode("utf-8")).hexdigest()
    return f"{CLASSIFIER_VERSION}-{digest[:_DIGEST_DIGITS]}"


def disposition_rows(
    rows: Iterable[UnclassifiedProposal],
    store: Store,
    *,
    config: Config,
    coa: CoaContract,
    corpus: CorpusContract,
    inputs: Inputs,
    existing: Existing,
) -> dict[str, ProposalColumns]:
    """What to stage for each of ``rows``, by proposal ID, in the steps of the module
    docstring. ``rows`` are :meth:`~autobook.staging.Store.open_proposals`; ``existing``
    can be asked more than once, and what it raises is passed on. Replaces
    ``transfers_pending`` and writes nothing else; the caller holds the store's
    transaction.

    The kNN index, built only where the configuration sets its thresholds, holds the
    ``corpus`` and the rows of staging the user corrected, under one normaliser version.

    A row of a source account that is not configured keeps a proposal it already has:
    the ledger is read for the configured sources only, so their history is not there to
    propose it again. The gate looks at it all the same.

    An ``out_of_scope`` row is one of the ``rows`` like any ``pending`` one: it is searched,
    classified and gated again on every run, also where its source account is no longer
    configured. A rule put it there, not that history, and no review lists it, so an
    outdated proposal would hide it for good.
    """
    rows = list(rows)
    profiles = inputs.normaliser
    not_auto = rule_staleness.stale_from(
        inputs.rules, store.rule_records(), store.rule_corrections()
    )
    index = None
    if config.knn is not None:
        index = KnnIndex.build(
            [*index_rows(corpus, profiles), *decide.corrected_rows(store, profiles)],
            max_distance=config.knn.max_distance,
            min_margin=config.knn.min_margin,
        )
    configured = [":".join(source.account) for source in config.sources]
    currencies = store.held_currencies()
    for source in config.sources:
        currencies.setdefault(":".join(source.account), set()).update(source.currencies)

    known = fx_gate.accounts_of(currencies, coa)

    lines = {row.proposal_id: _line(row, profiles) for row in rows}
    by_id = {row.proposal_id: row for row in rows}

    @functools.cache
    def gated(proposal_id: str) -> _Gated:
        row, line = by_id[proposal_id], lines[proposal_id]
        if (
            row.source_account not in configured
            and row.stored.method is not None
            and row.stored.disposition != "out_of_scope"
        ):
            return _kept(row, known)
        return _gated(row, line, inputs, coa, index, not_auto, known)

    def held_back(proposal_id: str, candidate: Candidate) -> bool:
        """Whether the gate holds the row's own postings, or would hold its line in an
        account that the candidate moves, in whatever currency."""
        row = by_id[proposal_id]
        moved = {m.account for m in candidate.net_movements if Decimal(m.amount) != 0}
        line = [(account, row.currency, 1) for account in moved]
        return bool(
            fx_gate.held_legs(row.source_account, line, known) or gated(proposal_id).legs
        )

    # Whether a trade rule matches hangs on the trade rules alone, so nothing else is
    # classified before the search.
    trades = replace(
        inputs.rules, rules=tuple(r for r in inputs.rules.rules if r.tier == "trade")
    )
    trade_lines = {
        proposal_id
        for proposal_id, line in lines.items()
        if trades.rules and rules.classify(line, trades, coa).trade_line
    }
    to_search = [row for row in rows if row.proposal_id not in trade_lines]
    searched = _search(to_search, rows, store, configured, currencies, existing, held_back)
    matched = {pid for pid, match in searched.matches.items() if match.claim_key is not None}
    # The postings of each row that the gate holds, its own or its one candidate's.
    gate_held = {
        pid: gated(pid).postings
        for pid in by_id
        if pid not in matched and (gated(pid).legs or pid in searched.gate_held)
    }
    # What speaks against its line being the other side of an approved row, the stronger
    # first: an entry that may be the line already, and a deciding rule that leads elsewhere.
    against = {
        pid: (pid in searched.found, gated(pid).deciding and fx_gate.excludes(gated(pid).legs))
        for pid in gate_held
    }
    # The pairing may not replace why the engine queued a trade line or the search a row.
    held = trade_lines | {
        pid for pid, match in searched.matches.items() if match.disposition == "queue"
    }
    records = list(store.proposals(store.ids_with_status("pending", "approved")).values())
    taken = _taken(
        records,
        {
            pid: _moved(searched.matches[pid]) if pid in matched else gated(pid).postings
            for pid in by_id
        },
        by_id.keys() - matched - trade_lines,
        against,
        searched.claims,
        currencies,
        store,
    )
    results = _results(rows, searched, gated, inputs, configured, currencies, coa, taken)

    transfers = _transfer_rows(records, results, held, gate_held, taken, currencies)
    paired = _pair(transfers, configured, currencies, store)
    for proposal_id, pair in paired.items():
        # An approved row is not in `results`: nothing of it is written.
        if pair.outcome == "queue" and proposal_id in results:
            results[proposal_id] = replace(
                results[proposal_id], disposition="queue", queue_reason=pair.queue_reason
            )

    pending = [row for row in transfers if row.status == "pending"]
    for proposal_id, reason in _screen(
        pending, paired, store, coa, currencies, existing
    ).items():
        results[proposal_id] = replace(
            results[proposal_id], disposition="queue", queue_reason=reason
        )
    return results


def _results(
    rows: Sequence[UnclassifiedProposal],
    searched: _Searched,
    gated: Callable[[str], _Gated],
    inputs: Inputs,
    configured: Sequence[str],
    currencies: Mapping[str, Set[str]],
    coa: CoaContract,
    taken: Set[str],
) -> dict[str, ProposalColumns]:
    """What to stage for each row before the pairing and the screen. ``taken`` is
    :func:`_taken`'s."""
    results: dict[str, ProposalColumns] = {}
    for row in rows:
        proposal_id = row.proposal_id
        match = searched.matches.get(proposal_id, correlator.MatchResult())
        if match.disposition == "match_existing":
            results[proposal_id] = ProposalColumns(
                disposition="match_existing",
                matched_entry=match.claim_key,
                match_source="search",
                classifier_version=inputs.classifier_version,
                normaliser_version=inputs.normaliser.version,
                fx_gate=staging.dump_fx_gate(()),
            )
            continue
        results[proposal_id] = _disposed(
            gated(proposal_id),
            hold=_hold(row, configured, currencies, coa),
            search_reason=match.queue_reason,
            unconfirmed=proposal_id in searched.unconfirmed,
            found=proposal_id in searched.found,
            was_excluded=row.stored.disposition == "out_of_scope",
            taken=proposal_id in taken,
        )
    return results


def _line(row: UnclassifiedProposal, profiles: normaliser.Normaliser) -> rules.Row:
    """The row as the engine reads it."""
    sign: Sign = "out" if row.amount < 0 else "in"
    return rules.row_from_memo(
        row.raw_memo,
        profiles,
        source_account=tuple(row.source_account.split(":")),
        sign=sign,
        date=row.post_date,
        amount_cents=abs(row.amount),
        currency=row.currency,
    )


def _classify(
    line: rules.Row,
    inputs: Inputs,
    coa: CoaContract,
    index: KnnIndex | None,
    not_auto: Set[str],
) -> tuple[rules.Classification, ProposalColumns]:
    """The engine's answer for the line, and that answer as staging stores it, no hold
    applied."""
    version = inputs.normaliser.version
    knn = None
    if index is not None:
        knn = index.query(
            line.token,
            line.source_account,
            line.sign,
            as_of=line.date,
            normaliser_version=version,
        )
    # No clearing account can be configured before #127, so a trade line is queued.
    result = rules.classify(line, inputs.rules, coa, knn=knn, not_auto=not_auto)
    columns = replace(
        _columns(result, knn),
        classifier_version=inputs.classifier_version,
        normaliser_version=version,
    )
    return result, columns


def _gated(
    row: UnclassifiedProposal,
    line: rules.Row,
    inputs: Inputs,
    coa: CoaContract,
    index: KnnIndex | None,
    not_auto: Set[str],
    known: fx_gate.Accounts,
) -> _Gated:
    """The row classified, and what the gate holds of the postings it would get."""
    result, columns = _classify(line, inputs, coa, index, not_auto)
    proposed = result if result.discarded is None else result.discarded
    postings: _Postings = ()
    if proposed.postings:
        postings = tuple((p.account, p.amount_cents) for p in proposed.postings[1:])
    elif proposed.account is not None:
        postings = ((proposed.account, -row.amount),)
    barred = frozenset() if result.discarded is None else result.discarded.barred
    legs = _held_legs(row, [part for part in postings if part[0] not in barred], known)
    deciding = proposed.method == "rule" and proposed.pre_markable
    if deciding and fx_gate.excludes(legs):
        # The rule that decided, though validation discarded its destination.
        columns = replace(columns, method="rule", rule_id=proposed.rule_id)
    return _Gated(columns, postings, legs, deciding)


def _disposed(
    gated: _Gated,
    *,
    hold: str | None,
    search_reason: str | None,
    unconfirmed: bool,
    found: bool,
    was_excluded: bool,
    taken: bool,
) -> ProposalColumns:
    """The row as staged: the engine's answer under the holds, the gate's verdict and the
    search, in that order. ``unconfirmed``: only the user can say whether the row's one
    candidate is its line. ``found``: the search found some entry. ``was_excluded``: the
    row was ``out_of_scope`` before this run. ``taken``: an approved row books its line, so
    it is not one the user has to book by hand, and is never ``out_of_scope``."""
    legs = _stored_legs(gated.legs)
    verdict = fx_gate.verdict(gated.legs, deciding=gated.deciding)
    left_out = hold is None or (hold == correlator._NOT_CONFIGURED and was_excluded)
    if verdict is not None and verdict.disposition == "out_of_scope" and left_out and not taken:
        return replace(
            gated.columns,
            disposition="out_of_scope",
            queue_reason=None,
            proposed_account=None,
            proposed_splits=staging.dump_splits(gated.postings),
            fx_gate=legs,
            # Whatever was found may be this line, booked by hand: several candidates too,
            # which name no one entry.
            match_held=found or None,
        )
    reason: str | None
    if hold is not None:
        reason = hold
    elif verdict is not None:
        reasons = [
            verdict.reason,
            # `match_held` tells of one candidate; nothing else would tell of several.
            None if unconfirmed else search_reason,
            correlator._PENDING_TRANSFER if taken else None,
        ]
        reason = "; ".join(text for text in reasons if text is not None)
    else:
        reason = search_reason or (_UNCONFIRMED if unconfirmed else None)
    columns = replace(gated.columns, fx_gate=legs, match_held=unconfirmed or None)
    if reason is None:
        return columns
    return replace(columns, disposition="queue", queue_reason=reason)


def _kept(row: UnclassifiedProposal, known: fx_gate.Accounts) -> _Gated:
    """The proposal that a row of a source account that is not configured keeps, gated."""
    stored = row.stored
    postings = _postings(stored.proposed_account, stored.proposed_splits, row.amount)
    if postings:
        legs = _held_legs(row, postings, known)
    else:
        # A queued row does not keep the destination that validation discarded, so there
        # is nothing to gate again and the last result stands.
        legs = tuple(fx_gate.Leg(*leg) for leg in staging.load_fx_gate(stored.fx_gate))
    columns = replace(stored, matched_entry=None, match_source=None)
    return _Gated(columns, postings, legs, deciding=False)


def _postings(account: str | None, splits: str | None, amount: int) -> _Postings:
    """The destination postings of a line of ``amount`` cents, from the two columns that
    staging holds them in."""
    if splits is not None:
        return staging.load_splits(splits)
    return () if account is None else ((tuple(account.split(":")), -amount),)


def _held_legs(
    row: UnclassifiedProposal,
    postings: Iterable[tuple[tuple[str, ...], int]],
    known: fx_gate.Accounts,
) -> tuple[fx_gate.Leg, ...]:
    return fx_gate.held_legs(
        row.source_account,
        [(account, row.currency, cents) for account, cents in postings],
        known,
    )


def _stored_legs(legs: Iterable[fx_gate.Leg]) -> str:
    return staging.dump_fx_gate((leg.account, leg.currency, leg.result) for leg in legs)


def _search(
    rows: Sequence[UnclassifiedProposal],
    open_rows: Iterable[UnclassifiedProposal],
    store: Store,
    configured: Sequence[str],
    currencies: Mapping[str, Set[str]],
    existing: Existing,
    held_back: Callable[[str, Candidate], bool],
) -> _Searched:
    """The ledger search for ``rows`` (proposal 0005 section 8.2). The claims of all the
    ``open_rows`` are left out: their matches are found again from nothing or dropped, so
    that the result does not depend on an earlier run.

    A match that ``held_back`` refuses is dropped, and the rows that could take the entry
    are searched again without that one, so that it claims nothing. Such a row is
    ``unconfirmed`` where the others leave an entry that fits. So is one the search queued
    over one candidate that ``held_back`` refuses or that moves several currencies. A row of
    a source account that is not configured is searched too, but matched with nothing."""
    if not rows:
        return _Searched({}, set(), set(), set(), [])
    lines = {
        row.proposal_id: correlator.Line(
            row.proposal_id, row.source_account, row.post_date, row.amount, row.currency
        )
        for row in rows
    }
    several = {account for account, held in currencies.items() if len(held) > 1}
    searches = tuple(
        dict.fromkeys(
            ExistingSearch(
                tuple(line.source_account.split(":")),
                line.currency,
                line.amount_cents,
                *correlator._window(line.post_date),
            )
            for line in lines.values()
            if line.amount_cents != 0 and line.source_account not in several
        )
    )
    answered = existing(_request(currencies, searches=searches))
    rechosen = {row.proposal_id for row in open_rows}
    claims = [claim for claim in store.claims() if claim[3] not in rechosen]
    unverified = set(store.ids_with_status("unverified"))
    matches: dict[str, correlator.MatchResult] = {}
    dropped: set[str] = set()
    to_match = [line for line in lines.values() if line.source_account in configured]
    while to_match:
        matches |= correlator.match_existing(to_match, answered, claims, unverified, several)
        refused = {
            line.proposal_id
            for line in to_match
            if (hit := matches[line.proposal_id]).claim_key is not None
            and hit.candidate is not None
            and held_back(line.proposal_id, hit.candidate)
        }
        dropped |= refused
        # An entry moves the account by one amount, so only lines of that amount want it.
        freed = {_wanted(lines[pid]) for pid in refused}
        to_match = [
            line
            for line in to_match
            if line.proposal_id not in dropped and _wanted(line) in freed
        ]
    matches = {pid: match for pid, match in matches.items() if pid not in dropped}
    claims += [
        (lines[pid].source_account, lines[pid].currency, match.claim_key, pid)
        for pid, match in matches.items()
        if match.claim_key is not None
    ]
    found: set[str] = set()
    unconfirmed: set[str] = set()
    gate_held: set[str] = set()
    for pid, line in lines.items():
        match = matches.get(pid)
        if match is None:
            # Dropped, or of a source that is not configured. Each by itself: two of them can
            # wait for one entry, and neither claims it.
            alone = correlator.match_existing([line], answered, claims, unverified, several)
            match = alone[pid]
        if match.disposition is None:
            continue
        found.add(pid)
        only = match.candidate
        if pid in dropped or (only is not None and held_back(pid, only)):
            gate_held.add(pid)
            unconfirmed.add(pid)
        elif only is not None and correlator._moves_several(only):
            unconfirmed.add(pid)
    return _Searched(matches, found, unconfirmed, gate_held, claims)


def _wanted(line: correlator.Line) -> tuple[str, str, int]:
    """What the entry of a line moves: the account, the currency and the amount."""
    return line.source_account, line.currency, line.amount_cents


def _moved(match: correlator.MatchResult) -> _Leads:
    """What the entry of a match moves, by account. It moves one currency only: the search
    queues any other."""
    assert match.candidate is not None  # noqa: S101 - a match has one
    return [(m.account, Decimal(m.amount) * 100) for m in match.candidate.net_movements]


def _taken(
    records: Collection[ProposalRecord],
    leads: Mapping[str, _Leads],
    waiting: Set[str],
    against: Mapping[str, tuple[bool, bool]],
    claims: Collection[correlator._Claim],
    currencies: Mapping[str, Set[str]],
    store: Store,
) -> set[str]:
    """The rows that the gate holds and whose line an approved one of the ``records`` books
    from its other side, whatever the pairing makes of that row: it is the user's decision,
    and is to be booked. An approved row books one line in each other account of the user's
    that it posts into, so every line that could be it is looked at, and one is assigned.

    ``leads`` holds the postings each row of this run would get, or those of the entry it
    matched; ``waiting`` the rows that may still be decided; ``claims`` those in force after
    the search. The keys of ``against`` are the rows the gate holds, and its values sort them
    by what speaks against their being the other side."""
    approved = {
        record.proposal_id: _transfer_row(record, None, set(), currencies)
        for record in records
        if record.columns.status == "approved"
    }
    expected: dict[tuple[str, str], list[Reservation]] = {}
    for row in approved.values():
        for each in _reservations(row, currencies.keys()):
            expected.setdefault((each.counterpart_account, each.currency), []).append(each)
    held_in = {(r.source_account, r.currency) for r in records if r.proposal_id in against}
    if held_in.isdisjoint(expected):
        return set()

    lines: dict[str, ProposalRecord] = {}
    fits: dict[tuple[str, str], list[_Fit]] = {}
    for (account, currency), reserved in expected.items():
        first = min(each.window_start for each in reserved)
        last = max(each.window_end for each in reserved)
        found = store.proposals(store.ids_between(account, first, last))
        lines |= found
        fits[account, currency] = [
            fit
            for pid, line in found.items()
            if line.currency == currency
            for fit in _fits(
                line,
                leads[pid] if pid in leads else _own_postings(line),
                _rank(line, waiting, against),
                reserved,
                approved,
            )
        ]

    # An approved row's entry is still to be written, so no claim tells its line in another
    # account. It is one that leads back to the row and is not approved itself. Only where
    # there is none can the row and an approved one of that account be one transfer.
    settled = _settled(claims)
    settled |= {
        (row, account)
        for (account, _), of_account in fits.items()
        for row in _assigned(
            fit
            for fit in _unsettled(of_account, settled, approved)
            if fit.rank == _SIDES and fit.line not in approved
        ).values()
    }
    taken: set[str] = set()
    for key in held_in & expected.keys():
        amounts = {each.proposal_id: each.amount for each in expected[key]}
        books = _assigned(_unsettled(fits[key], settled, approved))
        taken |= {
            pid
            for pid, row_id in books.items()
            if pid in against and lines[pid].amount == amounts[row_id]
        }
    return taken


def _rank(
    line: ProposalRecord, waiting: Set[str], against: Mapping[str, tuple[bool, bool]]
) -> _Rank | None:
    """How a line of the reserved amount fits, but for where it leads (:func:`_fits`), or
    None where something else books it. A row that the user took out of the review books
    nothing."""
    if line.proposal_id in against:
        return (_HELD, *against[line.proposal_id])
    decided = line.columns
    out = decided.status in ("skipped", "rejected") and decided.matched_entry is None
    return _OPEN if out or line.proposal_id in waiting else None


def _settled(claims: Collection[correlator._Claim]) -> set[tuple[str, str]]:
    """Each row that claims an entry, with every account that has a row claiming it."""
    accounts: dict[str, set[str]] = {}
    for account, _, entry, _ in claims:
        accounts.setdefault(entry, set()).add(account)
    return {(pid, account) for _, _, entry, pid in claims for account in accounts[entry]}


def _unsettled(
    fits: Iterable[_Fit],
    settled: Set[tuple[str, str]],
    approved: Mapping[str, correlator.TransferRow],
) -> Iterator[_Fit]:
    """The ``fits`` without the approved rows of an account in which the line's own entry has
    another line: ``settled`` holds such lines and accounts."""
    for fit in fits:
        by = (r for r in fit.by if (fit.line, approved[r].source_account) not in settled)
        yield replace(fit, by=tuple(by))


def _own_postings(line: ProposalRecord) -> _Postings:
    """What a row that this run does not classify books: the postings the user approved, or
    else those proposed."""
    decided = line.columns
    approved = _postings(decided.approved_account, decided.approved_splits, line.amount)
    return approved or _postings(line.proposed_account, line.proposed_splits, line.amount)


def _fits(
    line: ProposalRecord,
    leads: _Leads,
    rank: _Rank | None,
    reserved: Iterable[Reservation],
    approved: Mapping[str, correlator.TransferRow],
) -> Iterator[_Fit]:
    """The ``approved`` rows whose reservation, one of ``reserved``, may be for ``line``, those
    that fit it equally well together. From the best:

    0. the line leads back to the approved row's account, and one of the two moves the
       other's amount, with opposite signs: they are the two sides of one transfer, also
       where a fee is taken out on the way. A line that the gate holds has to lead back with
       the row's whole amount;
    1. the line has the reserved amount, and nothing else books it;
    2. the same of a line that the gate holds.

    ``leads`` are the line's postings, or those of its entry. ``rank`` is its own, 1 or 2,
    with what speaks against a held one, or None where something else books it."""
    back: dict[str, int | Decimal] = {}
    for path, cents in leads:
        account = ":".join(path)
        back[account] = back.get(account, 0) + cents
    held = rank is not None and rank[0] == _HELD
    found: dict[_Rank, dict[str, datetime.timedelta]] = {}
    for each in reserved:
        if not each.window_start <= line.post_date <= each.window_end:
            continue
        row = approved[each.proposal_id]
        sent, whole = back.get(row.source_account), each.amount == line.amount
        # Opposite signs: one account's money leaves and the other's arrives.
        opposite = line.amount * row.amount_cents < 0
        if opposite and (sent == row.amount_cents or (sent and whole and not held)):
            fit = _SIDES
        elif whole and rank is not None:
            fit = rank
        else:
            continue
        found.setdefault(fit, {})[each.proposal_id] = abs(row.post_date - line.post_date)
    for fit, by in found.items():
        nearest = sorted(by, key=lambda row: (by[row], approved[row].post_date, row))
        yield _Fit(fit, by[nearest[0]], line.post_date, line.proposal_id, tuple(nearest))


def _assigned(fits: Iterable[_Fit]) -> dict[str, str]:
    """Which approved row books which line, by line: no row books two, and no line is booked
    twice. The better fits come first, and a line is left out only where these leave none of
    the rows that fit it."""
    books: dict[str, str] = {}
    wants: dict[str, tuple[str, ...]] = {}
    for fit in sorted(fits):
        if fit.line not in books:
            wants[fit.line] = fit.by
            _place(fit.line, wants, books)
    return books


def _place(line: str, wants: Mapping[str, Sequence[str]], books: dict[str, str]) -> None:
    """Add ``line`` to ``books`` with one of the rows it ``wants``, if there is a way: a line
    that has one can move to another that it wants, and none of them is left without."""
    has = {row: held for held, row in books.items()}
    reached: dict[str, str] = {}  # each row looked at, with the line that would take it
    looking = [line]
    for each in looking:
        for row in wants[each]:
            if row in reached:
                continue
            reached[row] = each
            if row in has:
                looking.append(has[row])
                continue
            # A free one: the line that reached it takes it, and leaves the row it had to the
            # line that reached that one, and so on back to ``line``.
            free: str | None = row
            while free is not None:
                mover = reached[free]
                books[mover], free = free, books.get(mover)
            return


def _transfer_rows(
    records: Iterable[ProposalRecord],
    results: Mapping[str, ProposalColumns],
    held: Set[str],
    gate_held: Mapping[str, _Postings],
    taken: Set[str],
    currencies: Mapping[str, Set[str]],
) -> list[correlator.TransferRow]:
    """The ``records``, every ``pending`` and ``approved`` row, as the pairing reads them: a
    pending one with what this run is about to stage for it (``results``), an approved one
    with what the user approved. A row of ``held`` is not eligible, with a proposal or
    without. Nor is a row of ``gate_held``, which counts as a counterpart with the postings
    given there, a discarded destination's among them. One of ``taken`` besides is nobody's
    counterpart any more: the approved row is its."""
    rows = []
    for record in records:
        proposal_id = record.proposal_id
        row = _transfer_row(record, results.get(proposal_id), held, currencies)
        if proposal_id in gate_held:
            row = replace(
                row,
                postings=gate_held[proposal_id],
                eligible=False,
                matched=proposal_id in taken,
                gate_held=True,
            )
        rows.append(row)
    return rows


def _transfer_row(
    record: ProposalRecord,
    staged: ProposalColumns | None,
    held: Set[str],
    currencies: Mapping[str, Set[str]],
) -> correlator.TransferRow:
    """``staged`` is None for an approved row, and for a pending one whose match the user
    chose or rebound."""
    decided = record.columns
    account: str | None = None
    splits: str | None = None
    queued = False
    if decided.status == "approved":
        account, splits = decided.approved_account, decided.approved_splits
        matched = decided.matched_entry is not None
    elif staged is not None:
        account, splits = staged.proposed_account, staged.proposed_splits
        matched = staged.matched_entry is not None
        queued = staged.disposition == "queue" and (account, splits) != (None, None)
    else:
        matched = True
    postings = _postings(account, splits, record.amount)
    touched = (record.source_account, *(":".join(path) for path, _ in postings))
    one_currency = all(
        currencies[name] == {record.currency} for name in touched if name in currencies
    )
    return correlator.TransferRow(
        record.proposal_id,
        record.source_account,
        record.post_date,
        record.amount,
        record.currency,
        decided.status,
        postings,
        eligible=not queued and one_currency and record.proposal_id not in held,
        matched=matched,
    )


def _pair(
    rows: Sequence[correlator.TransferRow],
    configured: Sequence[str],
    currencies: Mapping[str, Set[str]],
    store: Store,
) -> dict[str, correlator.PairResult]:
    """The pairing of ``rows``, which replaces ``transfers_pending``.

    The pairing gives a row's status no part, but an approved row is to be booked whatever
    it says: no queue result can be written to it. So its reservations stand, and a
    pending row that would book one movement with it, because either expects the other's
    line, is queued. That row reserves nothing, so the others are paired without it."""
    unmapped = currencies.keys() - set(configured)
    paired = correlator.correlate_transfers(rows, configured, unmapped, store)
    reserves = {row.proposal_id: _reservations(row, currencies.keys()) for row in rows}
    decidable = {
        row.proposal_id
        for row in rows
        if row.eligible and not row.matched and row.source_account not in unmapped
    }
    approved = {row.proposal_id for row in rows if row.status == "approved"}
    standing = approved & decidable
    behind = {
        proposal_id
        for proposal_id in _behind_approved(rows, reserves, standing, decidable - approved)
        # A reason of the pairing itself, such as "ambiguous transfer", comes first.
        if paired[proposal_id].queue_reason in (None, correlator._PENDING_TRANSFER)
    }
    # Without its other side, a side that moves less than the whole transfer would be kept.
    behind |= {
        row.proposal_id
        for row in rows
        if row.proposal_id in decidable - approved
        and paired[row.proposal_id].queue_reason == correlator._PENDING_TRANSFER
        and any(
            _moves_less(row, other, reserves) for other in rows if other.proposal_id in behind
        )
    }
    if behind:
        rows = [replace(r, matched=True) if r.proposal_id in behind else r for r in rows]
        paired = correlator.correlate_transfers(rows, configured, unmapped, store)
    for proposal_id in behind:
        paired[proposal_id] = correlator.PairResult("queue", correlator._PENDING_TRANSFER)
    store.replace_reservations(
        reservation
        for proposal_id, reserved in sorted(reserves.items())
        if proposal_id in standing or paired[proposal_id].outcome == "create"
        for reservation in reserved
    )
    return paired


def _moves_less(
    row: correlator.TransferRow,
    other: correlator.TransferRow,
    reserves: Mapping[str, Sequence[Reservation]],
) -> bool:
    """Whether the two rows are the sides of one transfer, by the pairing's own rule, and
    ``row`` does not move the other's account by the other's amount, so that only the other
    can represent both movements."""

    def moved(one: correlator.TransferRow, into: correlator.TransferRow) -> int | None:
        """What ``one`` moves in the account of ``into``, if that is in its window."""
        for each in reserves[one.proposal_id]:
            if (each.counterpart_account, each.currency) == (
                into.source_account,
                into.currency,
            ) and each.window_start <= into.post_date <= each.window_end:
                return each.amount
        return None

    amount = moved(row, other)
    return (
        amount is not None
        and amount != other.amount_cents
        and moved(other, row) is not None
        and row.amount_cents * other.amount_cents < 0
    )


def _reservations(row: correlator.TransferRow, accounts: Set[str]) -> list[Reservation]:
    """What the row reserves where it is booked, as the pairing computes it."""
    window = correlator._window(row.post_date)
    return [
        Reservation(account, cents, row.currency, *window, row.proposal_id)
        for account, cents in correlator._movements(row, accounts).items()
        if cents in correlator._LINE_CENTS
    ]


def _behind_approved(
    rows: Iterable[correlator.TransferRow],
    reserves: Mapping[str, Sequence[Reservation]],
    standing: Set[str],
    pending: Set[str],
) -> set[str]:
    """The ``pending`` rows whose line a ``standing`` approved row reserves, or that would
    reserve the line of an approved row, standing or not and booked to any account: that
    line is to be booked already."""
    waiting: dict[tuple[str, str], list[correlator.TransferRow]] = {}
    approved: dict[tuple[str, str], list[correlator.TransferRow]] = {}
    for row in rows:
        if row.proposal_id in pending:
            waiting.setdefault((row.source_account, row.currency), []).append(row)
        elif row.status == "approved" and not row.matched:
            approved.setdefault((row.source_account, row.currency), []).append(row)
    behind = {pid for pid in pending if correlator._expected(reserves[pid], approved)}
    return behind.union(*(correlator._expected(reserves[pid], waiting) for pid in standing))


def _screen(
    rows: Sequence[correlator.TransferRow],
    paired: Mapping[str, correlator.PairResult],
    store: Store,
    coa: CoaContract,
    currencies: Mapping[str, Set[str]],
    existing: Existing,
) -> dict[str, str]:
    """Why the screen queues each of the ``rows`` that it queues (proposal 0005 section 7,
    *A booked side whose amount differs*). Only the rows ``paired`` leaves create-eligible
    are screened."""
    if not any(paired[row.proposal_id].outcome == "create" for row in rows):
        return {}
    own = {a.path for a in coa.accounts if a.root in ("assets", "liabilities")}
    windows = correlator.screen_windows(rows, paired, own)
    answered = existing(_request(currencies, windows=windows))
    origins = {
        proposal_id: record.source_account
        for proposal_id, record in store.proposals(
            [found.autobook_id for found in answered.ids]
        ).items()
    }
    screened = correlator.screen_creates(
        rows,
        paired,
        answered,
        store.validated_claims(),
        store.first_unapplied(),
        origins,
        store.claims(),
        set(store.ids_with_status("unverified")),
        own,
    )
    return {
        proposal_id: result.queue_reason
        for proposal_id, result in screened.items()
        if result.queue_reason is not None
    }


def _request(
    currencies: Mapping[str, Set[str]],
    *,
    searches: tuple[ExistingSearch, ...] = (),
    windows: tuple[ScreenWindow, ...] = (),
) -> ExistingRequest:
    # The configuration takes spellings that are no currency name, such as "X.": no posting
    # carries one, and the request refuses it.
    known = sorted(
        currency
        for currency in set().union(*currencies.values())
        if contracts._CURRENCY.fullmatch(currency)
    )
    # No clearing or settlement account can be configured before #127.
    return ExistingRequest(
        searches=searches,
        screen_windows=windows,
        clearing_accounts=(),
        settlement_accounts=(),
        known_currencies=tuple(known),
        settlement_windows=(),
    )


def _columns(result: rules.Classification, knn: KnnResult | None) -> ProposalColumns:
    """The engine's answer as staging stores it, the versions not yet set."""
    queued = result.queue_reason
    if queued is not None:
        reason: str = queued.code
        if queued.rule_ids:
            reason = f"{reason}: {', '.join(queued.rule_ids)}"
        return ProposalColumns(disposition="queue", queue_reason=reason)
    if result.postings:
        # The source posting, the first, is the statement line itself.
        splits = staging.dump_splits((p.account, p.amount_cents) for p in result.postings[1:])
        return ProposalColumns(
            disposition="create_split",
            proposed_splits=splits,
            method=result.method,
            rule_id=result.rule_id,
        )
    assert result.account is not None  # noqa: S101 - not queued, and no split
    return ProposalColumns(
        disposition="create",
        proposed_account=":".join(result.account),
        method=result.method,
        rule_id=result.rule_id,
        confidence=knn.share if knn is not None and result.method == "knn" else None,
    )


def _hold(
    row: UnclassifiedProposal,
    configured: Sequence[str],
    currencies: Mapping[str, Set[str]],
    coa: CoaContract,
) -> str | None:
    """Why the row is queued whatever the engine decided, or None. ``currencies`` holds
    every source account, configured or known from staging."""
    if row.source_account not in configured:
        return correlator._NOT_CONFIGURED
    if len(currencies[row.source_account]) > 1:
        # The text `match_existing` gives such a row.
        return correlator._MULTI_CURRENCY_SOURCE
    path = tuple(row.source_account.split(":"))
    held = next((account for account in coa.accounts if account.path == path), None)
    # Beancount takes postings on both the open and the close date.
    if (
        held is None
        or row.post_date < held.open
        or (held.close is not None and row.post_date > held.close)
    ):
        return _SOURCE_NOT_OPEN
    # As at admission: an `open` that names no currency does not declare the line's.
    if row.currency not in held.currencies:
        return _SOURCE_CURRENCY
    return None
