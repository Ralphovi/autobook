"""Disposition — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Disposition*), proposal
0005 sections 6, 7 and 8, and proposal 0004 section 4.

What is built: the disposition of pending rows, which ``autobook propose`` runs after
admission. :func:`load_inputs` reads the rules file and the normaliser profiles, before
the staging store is opened and the ledger loads; :func:`disposition_rows` decides each
row it is given and returns what to stage, without writing it
(:meth:`autobook.staging.Store.classify_row` does). In order (proposal 0005 section 7):

1. **Search.** Each row but a trade line and a row of a source account that is not
   configured is searched in the ledger
   (:func:`autobook.pipeline.correlator.match_existing`); an earlier match the search
   found, of any row given, is dropped first and found again or not. One candidate is
   ``match_existing``, with no proposal; a row the search queues is classified all the
   same, to show a proposal, and keeps the search's reason.
2. **Classify** every row that is not matched through the rules file and then kNN
   (:func:`autobook.pipeline.rules.classify`). A decided row is ``create`` or
   ``create_split``; any other is ``queue``, with the engine's code and the rule IDs as
   its reason.
3. **Pair** the transfers between the user's own accounts over every ``pending`` and
   ``approved`` row (:func:`autobook.pipeline.correlator.correlate_transfers`), which
   replaces ``transfers_pending``, the one thing this module writes. An approved row is
   the user's decision: its reservations stand whatever the pairing says of it, and a
   pending row that would book the same movement is queued.
4. **Screen** the creates that remain against the entries Autobook has booked
   (:func:`autobook.pipeline.correlator.screen_creates`).

No column of an approved row is changed.

**Holds** replace the disposition and the reason and keep the proposal. The first that
applies counts:

1. the source account is not configured;
2. the source account has more than one currency;
3. the source account, as the ledger opens it now, cannot take the line: it is not open on
   the line's date, or its ``open`` does not declare the line's currency. Admission checked
   both, but the ledger may have changed since;
4. a trade line stays as the engine queued it (no clearing account can be configured
   yet, #127);
5. a row the engine decided posts into another source account whose currencies are not
   exactly the line's.

The currencies of an account are those the configuration lists for it together with every
currency staging holds for it from admitted statements, so a list narrowed later hides
none. These holds are not the FX-leg gate, which makes such rows ``out_of_scope`` (#128).

Not built: the LLM tail (#45), ``out_of_scope`` (#128), the trade screens (#127), payment
providers (#233) and pre-marking (#46).

The rules file and the profiles are personal data (ch.8 section 8.5): no reason or error
here holds a memo, a name, an account or an amount of a row.

Pipeline module: must never import `beancount`; the ledger reaches it as the ``coa``,
``corpus`` and ``existing`` contracts. It imports numpy and scikit-learn, so
``autobook.cli`` imports it only inside the command that needs it.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from autobook import contracts, staging
from autobook.config import Config, KnnThresholds
from autobook.contracts import (
    CoaContract,
    CorpusContract,
    ExistingContract,
    ExistingRequest,
    ExistingSearch,
    ScreenWindow,
    Sign,
)
from autobook.pipeline import correlator, decide, normaliser, rule_staleness, rules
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
CLASSIFIER_VERSION: Final = 2

# Answers one request of the `existing` contract, on the load of the ``coa`` and the
# ``corpus``.
Existing = Callable[[ExistingRequest], ExistingContract]

_DIGEST_DIGITS: Final = 12
_NO_RULES: Final = b"version = 1\n"  # a rules file that holds no rule

# Queue reasons of the holds: fixed text, never a memo, name, account or amount.
_NOT_CONFIGURED: Final = "the source account is not configured"
_SEVERAL_CURRENCIES: Final = "account has more than one currency"
_OTHER_CURRENCY: Final = "account has another currency"
_SOURCE_NOT_OPEN: Final = "the source account is not open on the line's date"
_SOURCE_CURRENCY: Final = "the source account does not declare the line's currency"


class InputError(Exception):
    """The rules file or a normaliser profile cannot be used; the text is safe to show."""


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
    propose it again.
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

    lines = {row.proposal_id: _line(row, profiles) for row in rows}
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
    searched = [
        row
        for row in rows
        if row.source_account in configured and row.proposal_id not in trade_lines
    ]
    found = _search(searched, rows, store, currencies, existing)

    results: dict[str, ProposalColumns] = {}
    for row in rows:
        proposal_id = row.proposal_id
        match = found.get(proposal_id, correlator.MatchResult())
        unmapped = row.source_account not in configured
        if match.disposition == "match_existing":
            results[proposal_id] = ProposalColumns(
                disposition="match_existing",
                matched_entry=match.claim_key,
                match_source="search",
                classifier_version=inputs.classifier_version,
                normaliser_version=profiles.version,
            )
        elif unmapped and row.stored.method is not None:
            results[proposal_id] = replace(
                row.stored,
                disposition="queue",
                queue_reason=_NOT_CONFIGURED,
                matched_entry=None,
                match_source=None,
            )
        else:
            result, columns = _classify(lines[proposal_id], inputs, coa, index, not_auto)
            reason = _NOT_CONFIGURED if unmapped else match.queue_reason
            if reason is None:
                reason = _hold(row, result, currencies, coa)
            if reason is not None:
                columns = replace(columns, disposition="queue", queue_reason=reason)
            results[proposal_id] = columns

    # The pairing may not replace why the engine queued a trade line or the search a row.
    held = trade_lines | {pid for pid, match in found.items() if match.disposition == "queue"}
    transfers = _transfer_rows(results, held, store, currencies)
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


def _search(
    searched: Sequence[UnclassifiedProposal],
    open_rows: Iterable[UnclassifiedProposal],
    store: Store,
    currencies: Mapping[str, Set[str]],
    existing: Existing,
) -> dict[str, correlator.MatchResult]:
    """The ledger search for the ``searched`` rows, by proposal ID (proposal 0005 section
    8.2). The claims of all the ``open_rows`` are left out: their matches are found again
    from nothing or dropped, so that the result does not depend on an earlier run."""
    if not searched:
        return {}
    lines = [
        correlator.Line(
            row.proposal_id, row.source_account, row.post_date, row.amount, row.currency
        )
        for row in searched
    ]
    several = {account for account, held in currencies.items() if len(held) > 1}
    searches = tuple(
        dict.fromkeys(
            ExistingSearch(
                tuple(line.source_account.split(":")),
                line.currency,
                line.amount_cents,
                *correlator._window(line.post_date),
            )
            for line in lines
            if line.amount_cents != 0 and line.source_account not in several
        )
    )
    dropped = {row.proposal_id for row in open_rows}
    return correlator.match_existing(
        lines,
        existing(_request(currencies, searches=searches)),
        [claim for claim in store.claims() if claim[3] not in dropped],
        set(store.ids_with_status("unverified")),
        several,
    )


def _transfer_rows(
    results: Mapping[str, ProposalColumns],
    held: Set[str],
    store: Store,
    currencies: Mapping[str, Set[str]],
) -> list[correlator.TransferRow]:
    """Every ``pending`` and ``approved`` row as the pairing reads it: a pending one with
    what this run is about to stage for it (``results``), an approved one with what the
    user approved. A row of ``held`` is not eligible, with a proposal or without."""
    records = store.proposals(store.ids_with_status("pending", "approved"))
    return [
        _transfer_row(record, results.get(proposal_id), held, currencies)
        for proposal_id, record in records.items()
    ]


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
    if splits is not None:
        postings = staging.load_splits(splits)
    elif account is not None:
        postings = ((tuple(account.split(":")), -record.amount),)
    else:
        postings = ()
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
    result: rules.Classification,
    currencies: Mapping[str, Set[str]],
    coa: CoaContract,
) -> str | None:
    """Why a row of a configured source is queued whatever the engine decided, or None.
    ``currencies`` holds every source account, configured or known from staging."""
    if len(currencies[row.source_account]) > 1:
        # The text `match_existing` gives such a row.
        return correlator._MULTI_CURRENCY_SOURCE
    unusable = _source_unusable(row, coa)
    if unusable is not None:
        return unusable
    # Empty for a row the engine queued, a trade line among them, whose reason stays.
    accounts = [p.account for p in result.postings[1:]]
    if result.account is not None:
        accounts.append(result.account)
    others = [
        currencies[name]
        for account in accounts
        if (name := ":".join(account)) in currencies and currencies[name] != {row.currency}
    ]
    if any(len(held) > 1 for held in others):
        return _SEVERAL_CURRENCIES
    return _OTHER_CURRENCY if others else None


def _source_unusable(row: UnclassifiedProposal, coa: CoaContract) -> str | None:
    """Why the row's source account, as the ledger opens it now, cannot take its line, or
    None."""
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
