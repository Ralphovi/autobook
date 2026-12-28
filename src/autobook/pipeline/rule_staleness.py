"""Stale mined rules — building block of ch.5 section 5.2.

Design: proposal 0004 section 4 ("Rules go stale"), R2 ("per-rule correction counts are
recorded") and graduation criterion 4.

A mined rule is **stale** while review has corrected it since its latest acceptance, so
that its ``auto`` no longer stands, without anyone editing the rules file:

* a rule with ``created-by = "mined"`` and no acceptance record (one a store older than
  version 3 cannot show, or one a killed ``rules accept`` left in the file) is stale;
* a rule whose correction count (``decide`` counts each correction against it, in the
  transaction that records it, and a withdrawal never lowers it) is above the count its
  latest acceptance recorded is stale: one correction suspends it;
* so is one whose latest acceptance left it suspended: a re-acceptance on numbers that
  missed a bar, or any acceptance of a rule review corrected before its first one, which
  ``rules accept`` records so whatever the numbers.

:func:`stale_rules` returns that set, for ``rules.classify(..., not_auto=…)``: passed there,
a stale rule decides a row as before, and the row is never pre-marked. ``propose`` passes
it, from :func:`stale_from` over the store it has open
(:mod:`autobook.pipeline.disposition`). It changes only what may be pre-marked, which no
column of staging holds, so it takes effect once pre-marking is built (#46).
``trial mine`` offers each stale rule again (``stale:N:C``,
:mod:`autobook.pipeline.rule_candidates`) on numbers that count the rows of staging it
proposed whose saved correction still disagrees with it (:func:`corrected`), and ``rules
accept`` lifts the suspension only where those meet both bars, bars no lower than those
the rule's latest acceptance was held to. A stale rule ``trial mine`` does not offer, as
mining no longer finds it or a rejection hides its line, is told on standard error.

A correction is never taken in without being measured, also one counted before any
acceptance: ``rules accept`` refuses an unflagged line of a rule with a counted correction,
whether or not the rules file holds it, and ``trial mine`` offers such a rule flagged
instead (:func:`flagged`), ``stale:0:C`` where it has no acceptance record. Accepting that
line records the rule's first acceptance, on numbers that count each correction, but lifts
nothing, as no later acceptance does: the bars of each acceptance are held to those of the
one before, and the bars of this one were chosen with the corrections in view, after the
rule's own were lost (a killed ``rules accept``) or never set.

Two corrections are the exception, as their rows no longer show them: that of a row matched
to a ledger entry since, which names no rule any more, and that of a row a trade rule has
taken, which keeps no record of the edit (:mod:`autobook.pipeline.disposition`). Both stay
counted, so the rule is suspended until it is accepted again, but the numbers it is accepted
on lack these misses.

Nothing here writes: the store is read as it is (:func:`autobook.staging.open_current`).

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import contextlib
import datetime
import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from autobook import staging
from autobook.pipeline.rule_candidates import Corrected, is_rule_id

if TYPE_CHECKING:
    from autobook.pipeline.normaliser import Normaliser
    from autobook.pipeline.rules import Rules

__all__ = ["corrected", "flagged", "stale_from", "stale_rules"]

_Account = tuple[str, ...]


def stale_from(
    rules: Rules,
    records: Mapping[str, staging.RuleRecord],
    corrections: Mapping[str, int],
) -> frozenset[str]:
    """The IDs of the rules of ``rules`` that are stale by the acceptance ``records`` and
    correction counts ``corrections`` of the staging store (:meth:`staging.Store.
    rule_records`, :meth:`staging.Store.rule_corrections`)."""
    stale: set[str] = set()
    for rule in rules.rules:
        record = records.get(rule.id)
        if record is None:
            if rule.created_by == "mined":
                stale.add(rule.id)
        elif record.suspended or corrections.get(rule.id, 0) > record.baseline:
            stale.add(rule.id)
    return frozenset(stale)


def flagged(
    rules: Rules,
    records: Mapping[str, staging.RuleRecord],
    corrections: Mapping[str, int],
) -> dict[str, tuple[int, int]]:
    """The rules ``trial mine`` offers only on a line flagged ``stale:N:C``, by ID, each
    with N, its acceptance count, and C, its correction count: the stale rules of
    ``rules`` (:func:`stale_from`), and each mined rule ``rules`` does not hold that review
    has corrected and that has no acceptance record, whose unflagged line ``rules accept``
    refuses. A rule ``rules`` does not hold that has an acceptance record is not offered
    again at all."""
    offered = {
        rule: (records[rule].acceptances if rule in records else 0, corrections.get(rule, 0))
        for rule in stale_from(rules, records, corrections)
    }
    held = {rule.id for rule in rules.rules}
    for rule, count in corrections.items():
        if count and is_rule_id(rule) and rule not in held and rule not in records:
            offered[rule] = (0, count)
    return offered


def stale_rules(rules: Rules, path: Path | None = None) -> frozenset[str]:
    """The IDs of the stale rules of ``rules``, from the staging store at ``path`` (the
    default location if None) read as it is: nothing is made, upgraded or written. A
    store that is missing, empty or at version 1 or 2 holds no acceptance record, so each
    mined rule is stale; at version 3 none is counted as corrected.

    Raises :class:`staging.StoreError` for a store that cannot be read.
    """
    store = staging.open_current(path)
    if store is None:
        return stale_from(rules, {}, {})
    with contextlib.closing(store):
        return stale_from(rules, store.rule_records(), store.rule_corrections())


def _saved(text: str) -> tuple[bool, object]:
    """Whether a stored ``human_correction`` saves a destination, and which."""
    try:
        correction = json.loads(text)
    except ValueError:
        return False, None
    if isinstance(correction, dict) and "saved" in correction:
        return True, correction["saved"]
    return False, None


def _account(saved: object) -> _Account | None:
    """The one account saved, or None for a split or for none."""
    if isinstance(saved, list) and saved and all(isinstance(p, str) and p for p in saved):
        return tuple(saved)
    return None


def corrected(
    rows: list[tuple[str, str, int, str, datetime.date]],
    target: _Account,
    normaliser: Normaliser,
) -> tuple[Corrected, ...]:
    """Of the rows a rule proposed (:meth:`staging.Store.rule_corrected`), those whose
    saved correction disagrees with ``target`` now, as a stale rule's line lists them: a
    correction withdrawn, or saved back to ``target``, is not one. A saved split has no
    one account and disagrees. Each memo is normalised as
    :func:`autobook.pipeline.decide.corrected_rows` normalises those it gives the index.
    """
    found: list[Corrected] = []
    for memo, source, _amount, correction, day in rows:
        saves, saved = _saved(correction)
        if not saves or saved == list(target):
            continue
        token = normaliser.normalise(memo, tuple(source.split(":"))).token
        found.append(Corrected(day, _account(saved), token))
    return tuple(found)
