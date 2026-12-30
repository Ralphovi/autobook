"""Disposition — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Disposition*), proposal
0005 sections 6, 7 and 8, and proposal 0004 section 4.

What is built: the classification of pending rows, which ``autobook propose`` runs after
admission. :func:`load_inputs` reads the rules file and the normaliser profiles, before
the staging store is opened and the ledger loads; :func:`disposition_rows` decides each
row it is given through the rules file and then kNN
(:func:`autobook.pipeline.rules.classify`) and returns what to stage, without writing it
(:meth:`autobook.staging.Store.classify_row` does). A decided row is ``create`` or
``create_split``; any other is ``queue``, with the engine's code and the rule IDs as its
reason.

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

Not built: the ledger search, the transfer pairing and the screen (#232), the LLM tail
(#45), ``out_of_scope`` (#128), payment providers (#233) and pre-marking (#46).

The rules file and the profiles are personal data (ch.8 section 8.5): no reason or error
here holds a memo, a name, an account or an amount of a row.

Pipeline module: must never import `beancount`; the ledger reaches it as the ``coa``
and ``corpus`` contracts. It imports numpy and scikit-learn, so ``autobook.cli`` imports
it only inside the command that needs it.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from autobook import staging
from autobook.config import Config, KnnThresholds
from autobook.contracts import CoaContract, CorpusContract, Sign
from autobook.pipeline import correlator, decide, normaliser, rule_staleness, rules
from autobook.pipeline.classifier import HALF_LIFE_DAYS, KnnIndex, KnnResult, index_rows
from autobook.staging import ProposalColumns, Store, UnclassifiedProposal

__all__ = [
    "CLASSIFIER_VERSION",
    "InputError",
    "Inputs",
    "disposition_rows",
    "load_inputs",
]

# Raise it when the code changes what is decided for a row.
CLASSIFIER_VERSION: Final = 1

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
) -> dict[str, ProposalColumns]:
    """What to stage for each of ``rows``, by proposal ID. Reads staging, writes nothing;
    the caller holds the store's transaction.

    The kNN index, built only where the configuration sets its thresholds, holds the
    ``corpus`` and the rows of staging the user corrected, under one normaliser version.

    A row of a source account that is not configured keeps a proposal it already has:
    the ledger is read for the configured sources only, so their history is not there to
    propose it again.
    """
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
    configured = {":".join(source.account) for source in config.sources}
    currencies = store.held_currencies()
    for source in config.sources:
        currencies.setdefault(":".join(source.account), set()).update(source.currencies)

    results: dict[str, ProposalColumns] = {}
    for row in rows:
        unmapped = row.source_account not in configured
        if unmapped and row.stored.method is not None:
            results[row.proposal_id] = replace(
                row.stored, disposition="queue", queue_reason=_NOT_CONFIGURED
            )
            continue
        sign: Sign = "out" if row.amount < 0 else "in"
        line = rules.row_from_memo(
            row.raw_memo,
            profiles,
            source_account=tuple(row.source_account.split(":")),
            sign=sign,
            date=row.post_date,
            amount_cents=abs(row.amount),
            currency=row.currency,
        )
        knn = None
        if index is not None:
            knn = index.query(
                line.token,
                line.source_account,
                line.sign,
                as_of=line.date,
                normaliser_version=profiles.version,
            )
        # No clearing account can be configured before #127, so a trade line is queued.
        result = rules.classify(line, inputs.rules, coa, knn=knn, not_auto=not_auto)
        columns = _columns(result, knn)
        reason = _NOT_CONFIGURED if unmapped else _hold(row, result, currencies, coa)
        if reason is not None:
            columns = replace(columns, disposition="queue", queue_reason=reason)
        results[row.proposal_id] = replace(
            columns,
            classifier_version=inputs.classifier_version,
            normaliser_version=profiles.version,
        )
    return results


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
