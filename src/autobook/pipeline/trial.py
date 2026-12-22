"""Trial tooling (scenario 1) — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md`.

This module holds the **rolling-origin backtest**, the **linkage backtest** (proposal
0002 D2) and their command lines: ``autobook trial backtest`` and
``python -m autobook.pipeline.trial backtest``, with the same options (``--corpus
<corpus.json> --coa <coa.json> --out <report.json> --max-distance <x> --min-margin <y>``,
``[--normaliser-dir <dir>] [--clearing-account <account>]... [--ambiguity-flag <WORD>]...
[--json]``), and ``python -m autobook.pipeline.trial linkage`` with the options of
``backtest`` less ``--coa``, ``--clearing-account`` and ``--ambiguity-flag``, plus
``--currency``, ``--before-days``, ``--after-days``, ``--paperless-url``, ``--bill-type``,
``--credit-note-type`` and ``--total-field``.

It also holds ``autobook trial mine``: the options of ``trial backtest``, plus
``[--rules <rules.toml>] --min-precision <p> --min-held-out <n>``. It mines rule candidates
from the whole corpus, with the cutoff :func:`autobook.pipeline.mining.default_cutoff`
gives, and writes them to ``--out`` as the candidate file of
:mod:`autobook.pipeline.rule_candidates`, leaving out those the rules file already holds,
those ``autobook rules accept`` recorded as accepted, and those it recorded as rejected at
the same held-out coverage and correct count. A stale rule of the rules file
(:mod:`autobook.pipeline.rule_staleness`) is offered again all the same, flagged, on numbers
that count the rows of staging review corrected it on, and so is a rule review corrected
that the rules file lacks and no acceptance measured; a stale rule mining no longer finds
is named on standard error by its rule ID where that is a mined rule's, which shows a hash
only, and counted where it is not, and a rule offered only flagged whose line a rejection
at the same numbers hides is named there too, by the mined rule ID mining gave it. It
writes ``--out`` alone: it reads staging and writes nothing to it, and a store it cannot
read refuses the run, since the decisions would go unseen.

For every calendar month m after the first, the rows dated before the first day of m
are the history, and month m is the test set. Nothing dated in m or later enters m's
index, its token-Bayes counts or the rules mined for it, so no row's own future votes for
it. Results are per method (``rule``, the candidates :mod:`autobook.pipeline.mining`
mines from the history; the gated kNN of the classifier; and token-Bayes as the negative
control), per confidence band and per stratum (a memo seen before in the history, or
novel). The kNN and the token-Bayes are also reported on the **residual**, the rows
``rule`` did not decide. Gate thresholds are chosen on the novel stratum: the report
carries a sweep of it. A leave-one-out number is reported under ``upper_bound`` only, and
is never used for thresholds.

The backtest's report holds counts, rates, versions, thresholds and months only: no
memo, token, merchant, creditor ID, account, amount or day (ch.8 section 8.5). It is
evidence; thresholds are set by a human, never by this module.

The linkage backtest measures how many bank rows paperless's bills could be linked to,
and how many of the rows the kNN abstains on gain a bill. The rows are matched one
calendar month at a time, in date order, as a monthly run would see them: a bill paired
in an earlier month is already linked in the later ones. No association is confirmed,
so every pair is ``weak``. The residual is split with associations derived from earlier
months only; the association block, derived from all months, is an upper bound. Its
residual is the **kNN's abstentions**, a proxy for the rows 0001's cascade would
abstain on: the rule tiers do not exist yet. It reads paperless through the read-only
client and changes nothing; its report holds counts, rates, versions, thresholds,
window days, the currency code, lag days and months only.

``run_trial`` is still the stub for the rest of the trial tooling (rule builder,
assistant detector, pack validator).

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import argparse
import bisect
import contextlib
import datetime
import json
import math
import os
import re
import sqlite3
import stat
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, TextIO, TypeVar

from autobook import staging
from autobook.contracts import (
    COA_NAME,
    CORPUS_NAME,
    CoaContract,
    ContractError,
    CorpusContract,
    coa_from_json,
    corpus_from_json,
)
from autobook.pipeline import mining, paperless, rule_candidates, rule_staleness
from autobook.pipeline import rules as rules_file
from autobook.pipeline.bill_matcher import (
    BankRow,
    BillMatchError,
    MatchConfig,
    forms_in_range,
    match_bills,
    read_and_match_bills,
)
from autobook.pipeline.classifier import (
    HALF_LIFE_DAYS,
    IndexRow,
    KnnError,
    KnnIndex,
    index_rows,
)
from autobook.pipeline.normaliser import Normaliser, NormaliserError
from autobook.pipeline.normaliser import load as load_normaliser
from autobook.pipeline.rule_pattern import compile_flags

__all__ = [
    "BANDS",
    "LINKAGE_REPORT_VERSION",
    "REPORT_VERSION",
    "SWEEP_DISTANCES",
    "SWEEP_MARGINS",
    "add_backtest_arguments",
    "add_mine_arguments",
    "backtest",
    "linkage",
    "main",
    "run",
    "run_trial",
]

REPORT_VERSION: Final = 2
LINKAGE_REPORT_VERSION: Final = 1

# Band edges over confidence: [0, 0.5), [0.5, 0.7), [0.7, 0.9), [0.9, 1].
BANDS: Final[tuple[float, ...]] = (0.5, 0.7, 0.9)

# The novel-stratum sweep grid. Distances must satisfy 0 <= d < 1 and margins
# 0 < m <= 1 (the gate ranges of `KnnIndex.build`); both cover (0, 1).
SWEEP_DISTANCES: Final[tuple[float, ...]] = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
SWEEP_MARGINS: Final[tuple[float, ...]] = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)

_STRATA: Final = ("seen", "novel", "all")
_EXIT_USAGE: Final = 2

# An ISO 4217 code. It is the one string of the caller's that the linkage report repeats.
_CURRENCY: Final = re.compile(r"[A-Z]{3}")
_MATCH_COUNTS: Final = ("paired", "ambiguous", "none")

_Account = tuple[str, ...]
_Month = tuple[int, int]
_Partition = tuple[_Account, str]
_N = TypeVar("_N", int, float)


@dataclass(frozen=True)
class _Outcome:
    """What one method did with one test row. Never leaves this module."""

    seen: bool
    accepted: bool
    correct: bool
    confidence: float | None
    # kNN only, for the threshold sweep, which re-applies the gates to these.
    nearest_distance: float | None = None
    margin: float | None = None
    candidate_correct: bool = False


class _TokenBayes:
    """Multinomial naive Bayes over the words of a token, per ``(source_account, sign)``.

    Laplace smoothing (add one) over the partition's vocabulary, class priors from row
    counts, no recency, log space. A word the partition's history never holds carries no
    evidence and is skipped, so a token made only of such words (or a blank one) is
    decided by the priors. It abstains only when the partition has no rows. Ties go to
    the smaller path tuple.
    """

    def __init__(self, rows: Iterable[IndexRow]) -> None:
        self._class_rows: dict[_Partition, Counter[_Account]] = {}
        self._words: dict[_Partition, dict[_Account, Counter[str]]] = {}
        self._vocabulary: dict[_Partition, set[str]] = {}
        for row in rows:
            key = (row.source_account, row.sign)
            self._class_rows.setdefault(key, Counter())[row.destination_account] += 1
            words = row.token.split()
            by_class = self._words.setdefault(key, {})
            by_class.setdefault(row.destination_account, Counter()).update(words)
            self._vocabulary.setdefault(key, set()).update(words)

    def classify(self, token: str, key: _Partition) -> tuple[_Account, float] | None:
        """The winning account and its normalised posterior, or ``None`` to abstain."""
        class_rows = self._class_rows.get(key)
        if not class_rows:
            return None
        total_rows = sum(class_rows.values())
        known = self._vocabulary[key]
        vocabulary = len(known)
        # Only words the history holds: then `vocabulary >= 1` wherever a denominator
        # is used, even when every history token of the partition is blank.
        words = [word for word in token.split() if word in known]
        scores: dict[_Account, float] = {}
        for account, rows in class_rows.items():
            counts = self._words[key][account]
            denominator = sum(counts.values()) + vocabulary
            score = math.log(rows / total_rows)
            for word in words:
                score += math.log((counts[word] + 1) / denominator)
            scores[account] = score
        # Highest score first; on an exact tie the smaller path tuple.
        winner, best = min(scores.items(), key=lambda item: (-item[1], item[0]))
        log_total = best + math.log(sum(math.exp(score - best) for score in scores.values()))
        return winner, math.exp(best - log_total)


def _month_of(date: datetime.date) -> _Month:
    return (date.year, date.month)


def _label(month: _Month) -> str:
    return f"{month[0]:04d}-{month[1]:02d}"


def _calendar(first: _Month, last: _Month) -> list[_Month]:
    """Every calendar month from ``first`` to ``last``, both included, in order."""
    start = first[0] * 12 + first[1] - 1
    end = last[0] * 12 + last[1] - 1
    return [(count // 12, count % 12 + 1) for count in range(start, end + 1)]


def _by_month(rows: Sequence[IndexRow]) -> dict[_Month, list[int]]:
    """The positions of each calendar month's rows, from the first month to the last.

    A month without rows is there too, with no position, in calendar order.
    """
    found: dict[_Month, list[int]] = {}
    for position, row in enumerate(rows):
        found.setdefault(_month_of(row.post_date), []).append(position)
    if not found:
        return {}
    return {month: found.get(month, []) for month in _calendar(min(found), max(found))}


def _start(month: _Month) -> datetime.date:
    return datetime.date(month[0], month[1], 1)


def _history(rows: Sequence[IndexRow], month: _Month) -> list[IndexRow]:
    """The rows dated before the month's first day: all that may speak for its rows."""
    start = _start(month)
    return [row for row in rows if row.post_date < start]


def _band_labels() -> list[str]:
    edges = (0.0, *BANDS, 1.0)
    last = len(edges) - 2
    return [
        f"[{edges[i]:g},{edges[i + 1]:g}{']' if i == last else ')'}" for i in range(last + 1)
    ]


def _rates(rows: int, accepted: int, correct: int) -> dict[str, Any]:
    return {
        "rows": rows,
        "accepted": accepted,
        "correct": correct,
        "precision": correct / accepted if accepted else None,
        "coverage": accepted / rows if rows else None,
    }


def _strata(outcomes: Sequence[_Outcome]) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for stratum in _STRATA:
        chosen = [o for o in outcomes if stratum == "all" or o.seen == (stratum == "seen")]
        report[stratum] = _rates(
            len(chosen),
            sum(o.accepted for o in chosen),
            sum(o.correct for o in chosen),
        )
    return report


def _bands(outcomes: Sequence[_Outcome]) -> dict[str, Any]:
    """The accepted rows split by the band their confidence falls in.

    Each band carries the same fields as a stratum. ``rows`` is every row the method
    was tested on, the denominator of ``coverage``, so the bands' ``accepted`` and
    ``coverage`` add up to those of the ``all`` stratum.
    """
    labels = _band_labels()
    accepted = [0] * len(labels)
    correct = [0] * len(labels)
    for outcome in outcomes:
        if not outcome.accepted or outcome.confidence is None:
            continue
        band = bisect.bisect_right(BANDS, outcome.confidence)
        accepted[band] += 1
        correct[band] += outcome.correct
    return {
        label: _rates(len(outcomes), accepted[i], correct[i]) for i, label in enumerate(labels)
    }


def _sweep(outcomes: Sequence[_Outcome]) -> list[dict[str, Any]]:
    """The kNN novel stratum under each grid pair: the gates of #24 re-applied, no re-query."""
    novel = [o for o in outcomes if not o.seen]
    sweep: list[dict[str, Any]] = []
    for distance in SWEEP_DISTANCES:
        for margin in SWEEP_MARGINS:
            passed = [
                o
                for o in novel
                if o.nearest_distance is not None
                and o.margin is not None
                and o.nearest_distance <= distance
                and o.margin >= margin
            ]
            entry: dict[str, Any] = {"max_distance": distance, "min_margin": margin}
            entry.update(
                _rates(len(novel), len(passed), sum(o.candidate_correct for o in passed))
            )
            sweep.append(entry)
    return sweep


def _abstained(outcome: _Outcome) -> _Outcome:
    """The same row with the method's answer taken back: an abstention, for every count.

    ``nearest_distance`` and ``margin`` go too, so the threshold sweep, which re-applies
    the gates to them, cannot accept it either.
    """
    return _Outcome(seen=outcome.seen, accepted=False, correct=False, confidence=None)


def _knn_outcome(
    index: KnnIndex,
    row: IndexRow,
    normaliser: Normaliser,
    seen: bool,
    *,
    exclude: IndexRow | None = None,
    clearing: Collection[_Account] = (),
) -> _Outcome:
    result = index.query(
        row.token,
        row.source_account,
        row.sign,
        as_of=row.post_date,
        normaliser_version=normaliser.version,
        exclude=exclude,
    )
    truth = row.destination_account
    # Proposal 0005 section 18.1: a prediction of a clearing account is never credited, the
    # threshold sweep's included.
    if result.candidate in clearing:
        return _Outcome(seen=seen, accepted=False, correct=False, confidence=None)
    return _Outcome(
        seen=seen,
        accepted=result.accepted,
        correct=result.accepted and result.account == truth,
        confidence=result.share,
        nearest_distance=result.nearest_distance,
        margin=result.margin,
        candidate_correct=result.candidate == truth,
    )


def _bayes_outcome(
    bayes: _TokenBayes, row: IndexRow, seen: bool, *, clearing: Collection[_Account] = ()
) -> _Outcome:
    verdict = bayes.classify(row.token, (row.source_account, row.sign))
    if verdict is None or verdict[0] in clearing:
        return _Outcome(seen=seen, accepted=False, correct=False, confidence=None)
    account, posterior = verdict
    return _Outcome(
        seen=seen,
        accepted=True,
        correct=account == row.destination_account,
        confidence=posterior,
    )


def _method_report(outcomes: Sequence[_Outcome]) -> dict[str, Any]:
    return {"strata": _strata(outcomes), "bands": _bands(outcomes)}


def _counts(outcomes: Sequence[_Outcome]) -> dict[str, int]:
    return {
        "rows": len(outcomes),
        "accepted": sum(o.accepted for o in outcomes),
        "correct": sum(o.correct for o in outcomes),
    }


def _rule_outcome(decision: mining.Decision | None, row: IndexRow, seen: bool) -> _Outcome:
    if decision is None:
        return _Outcome(seen=seen, accepted=False, correct=False, confidence=None)
    return _Outcome(
        seen=seen,
        accepted=True,
        correct=decision.destination == row.destination_account,
        confidence=decision.confidence,
    )


@dataclass
class _Tally:
    """The outcomes and counts of the tested rows, as `backtest` reports them.

    Never leaves this module. ``residual_*`` hold only the rows ``rule`` did not decide.
    ``transfers`` counts every tested transfer row; ``rule_transfers`` and
    ``residual_transfers`` split them by whether ``rule`` decided the row.
    """

    knn: list[_Outcome] = field(default_factory=list)
    token_bayes: list[_Outcome] = field(default_factory=list)
    rule: list[_Outcome] = field(default_factory=list)
    residual_knn: list[_Outcome] = field(default_factory=list)
    residual_bayes: list[_Outcome] = field(default_factory=list)
    flagged: int = 0
    transfers: int = 0
    rule_transfers: int = 0
    residual_transfers: int = 0
    refused: dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(mining.CREDITOR_ID_REFUSALS, 0)
    )

    def add(
        self,
        *,
        knn: _Outcome,
        token_bayes: _Outcome,
        rule: _Outcome,
        decided: bool,
        carries_flag: bool,
        transfer: bool,
        refusal: str | None,
    ) -> None:
        self.knn.append(knn)
        self.token_bayes.append(token_bayes)
        self.rule.append(rule)
        self.transfers += transfer
        if refusal is not None:
            self.refused[refusal] += 1
        if decided:
            self.rule_transfers += transfer
            return
        # A row `rule` did not decide. A flagged one is still work for the human, so it
        # stays a residual row, as an abstention. A transfer stays and is scored as usual:
        # production routes it to `match_existing`, and the count lets a reader take it
        # out.
        self.flagged += carries_flag
        self.residual_transfers += transfer
        self.residual_knn.append(knn)
        self.residual_bayes.append(token_bayes)

    def extend(self, other: _Tally) -> None:
        self.knn.extend(other.knn)
        self.token_bayes.extend(other.token_bayes)
        self.rule.extend(other.rule)
        self.residual_knn.extend(other.residual_knn)
        self.residual_bayes.extend(other.residual_bayes)
        self.flagged += other.flagged
        self.transfers += other.transfers
        self.rule_transfers += other.rule_transfers
        self.residual_transfers += other.residual_transfers
        for reason, count in other.refused.items():
            self.refused[reason] += count

    def counts(self) -> dict[str, Any]:
        """One month's entry of ``months.by_month``."""
        return {
            "knn": _counts(self.knn),
            "token_bayes": _counts(self.token_bayes),
            "rule": _counts(self.rule),
            "residual": {
                "knn": _counts(self.residual_knn),
                "token_bayes": _counts(self.residual_bayes),
            },
        }


def backtest(
    corpus: CorpusContract,
    normaliser: Normaliser,
    *,
    coa: CoaContract,
    max_distance: float,
    min_margin: float,
    clearing_accounts: Collection[_Account] = (),
    ambiguity_flags: Collection[str] = (),
) -> dict[str, Any]:
    """Run the rolling-origin backtest and return the report (the object the CLI writes).

    At every origin month the rules are mined again from the history alone
    (:func:`autobook.pipeline.mining.mine`, cutoff the month's first day) and applied to
    the month: method ``rule``. ``knn`` and ``token_bayes`` are reported over all the
    month's rows, and again over the **residual**, the rows ``rule`` did not decide. The
    origin month is the held-out period of the rules, so no inner cutoff and no unproven
    filter apply.

    A **transfer** is a row whose destination is an imported account, the
    ``source_account`` of some corpus row: taken over the whole corpus, since which
    accounts are imported is configuration. A rule decides a transfer whenever it matches
    one, and as no candidate names an imported account it is scored as an error; the
    report counts the transfers ``rule`` decided and those it left in the residual.

    ``coa`` must hold every corpus destination; ``clearing_accounts`` and
    ``ambiguity_flags`` are those of the mining library. Wherever the kNN or token-Bayes
    is scored (the methods, the residual, the months and the novel sweep), a prediction
    of a clearing account and any prediction for a row whose token carries a flag count
    as abstentions: never credit what production would refuse (proposal 0005 section
    18.1; AGENTS.md). The leave-one-out upper bound is a ceiling and is not changed.

    Raises :class:`KnnError` for thresholds the kNN index refuses, even when the corpus
    is too short to test a month, and :class:`mining.MiningError` for a setting or a
    corpus destination the ``coa`` refuses.
    """
    # Validates the thresholds up front; an empty index is fine.
    KnnIndex.build([], max_distance=max_distance, min_margin=min_margin)
    imported = {row.source_account for row in corpus.rows}
    exclusions = mining.Exclusions(coa, clearing_accounts, ambiguity_flags, imported)
    exclusions.check_destinations(
        (row.destination_account for row in corpus.rows), "corpus.rows"
    )
    clearing = exclusions.clearing
    mined_rows = mining.mining_rows(corpus, normaliser)
    rows = tuple(mined.row for mined in mined_rows)

    # Every calendar month of the range, one without rows too: it is tested, with zero
    # counts, so the per-month list has no hole.
    by_month = _by_month(rows)
    months = list(by_month)

    tally = _Tally()
    monthly: dict[str, Any] = {}
    for month in months[1:]:
        history = _history(rows, month)
        index = KnnIndex.build(history, max_distance=max_distance, min_margin=min_margin)
        bayes = _TokenBayes(history)
        # The very rows of `history`, as mining rows: nothing dated in `month` or later.
        start = _start(month)
        rules = mining.RuleSet(
            mining.mine(
                [mined for mined in mined_rows if mined.row.post_date < start],
                coa=coa,
                cutoff=start,
                max_distance=max_distance,
                min_margin=min_margin,
                clearing_accounts=clearing,
                ambiguity_flags=exclusions.flags,
                imported_accounts=imported,
            ),
            exclusions,
        )
        known = {(r.source_account, r.sign, r.token) for r in history}
        month_tally = _Tally()
        for position in by_month[month]:
            row = rows[position]
            seen = (row.source_account, row.sign, row.token) in known
            knn = _knn_outcome(index, row, normaliser, seen, clearing=clearing)
            token_bayes = _bayes_outcome(bayes, row, seen, clearing=clearing)
            # Production never pre-marks a flagged merchant by memo pattern, kNN or LLM.
            carries_flag = exclusions.carries_flag(row.token)
            if carries_flag:
                knn, token_bayes = _abstained(knn), _abstained(token_bayes)
            decision = mining.apply_candidates(rules, mined_rows[position])
            month_tally.add(
                knn=knn,
                token_bayes=token_bayes,
                rule=_rule_outcome(decision, row, seen),
                decided=decision is not None,
                carries_flag=carries_flag,
                transfer=exclusions.is_transfer(row.destination_account),
                refusal=mining.creditor_id_refusal(corpus.rows[position].raw_memo),
            )
        monthly[_label(month)] = month_tally.counts()
        tally.extend(month_tally)

    return {
        "report": "backtest",
        "report_version": REPORT_VERSION,
        "normaliser_version": normaliser.version,
        "thresholds": {
            "max_distance": max_distance,
            "min_margin": min_margin,
            "half_life_days": HALF_LIFE_DAYS,
            "rule_min_rows": mining.MIN_ROWS,
            "rule_min_agreement": mining.MIN_AGREEMENT,
        },
        "bands": _band_labels(),
        "months": {
            "first": _label(months[0]) if months else None,
            "last": _label(months[-1]) if months else None,
            "tested": len(monthly),
            "by_month": monthly,
        },
        "methods": {
            "knn": _method_report(tally.knn),
            "token_bayes": _method_report(tally.token_bayes),
            "rule": {**_method_report(tally.rule), "transfers": tally.rule_transfers},
        },
        "residual": {
            "rows": len(tally.residual_knn),
            "flagged": tally.flagged,
            "transfers": tally.residual_transfers,
            "methods": {
                "knn": _method_report(tally.residual_knn),
                "token_bayes": _method_report(tally.residual_bayes),
            },
        },
        "transfers": tally.transfers,
        "creditor_id_refused": tally.refused,
        "upper_bound": {
            "knn_leave_one_out": {
                "strata": _strata(
                    _leave_one_out(rows, normaliser, max_distance, min_margin),
                )
            },
        },
        "novel_sweep": _sweep(tally.knn),
    }


def _leave_one_out(
    rows: Sequence[IndexRow],
    normaliser: Normaliser,
    max_distance: float,
    min_margin: float,
) -> list[_Outcome]:
    """Every row against all the others, the future included: an upper bound only."""
    index = KnnIndex.build(rows, max_distance=max_distance, min_margin=min_margin)
    tokens = Counter((r.source_account, r.sign, r.token) for r in rows)
    return [
        _knn_outcome(
            index,
            row,
            normaliser,
            tokens[(row.source_account, row.sign, row.token)] > 1,
            exclude=row,
        )
        for row in rows
    ]


# --- linkage backtest (proposal 0002 D2) ------------------------------------------


def _linkage_config(
    *,
    currency: str,
    before_days: int,
    after_days: int,
    bill_types: tuple[str, ...],
    credit_note_types: tuple[str, ...],
    total_field: str,
    max_distance: float,
    min_margin: float,
) -> MatchConfig:
    """Check every parameter of the linkage backtest, before anything is read.

    Returns the matcher's configuration, with no confirmed association: historical links
    use amount and date alone (proposal 0002 section 4.4).
    """
    if _CURRENCY.fullmatch(currency) is None:
        raise BillMatchError("currency: expected a three-letter ISO 4217 code in capitals")
    config = MatchConfig(
        before_days=before_days,
        after_days=after_days,
        bill_types=bill_types,
        credit_note_types=credit_note_types,
        total_field=total_field,
        associations={},
    )
    # Validates the thresholds, as `backtest` does.
    KnnIndex.build([], max_distance=max_distance, min_margin=min_margin)
    return config


def _dominant(tokens: Counter[str]) -> tuple[str, int]:
    """A correspondent's most frequent paired token and how many pairs have it.

    A tie goes to the smallest token in code-point order.
    """
    return min(tokens.items(), key=lambda item: (-item[1], item[0]))


def _residual_split(
    correspondent: int | None, token: str, earlier: dict[int, Counter[str]]
) -> str:
    """What an abstained row's bill offers, judged on the pairs of earlier months only."""
    if correspondent is None:
        return "no_correspondent"
    tokens = earlier.get(correspondent)
    if tokens is None:
        return "no_earlier_pair"
    return "agrees" if _dominant(tokens)[0] == token else "disagrees"


def _agreement_bands(associations: dict[int, Counter[str]]) -> dict[str, dict[str, int]]:
    """Correspondents and their pairs by the band the share of their dominant token is in."""
    bands = {label: {"correspondents": 0, "pairs": 0} for label in _band_labels()}
    labels = list(bands)
    for tokens in associations.values():
        pairs = sum(tokens.values())
        band = bands[labels[bisect.bisect_right(BANDS, _dominant(tokens)[1] / pairs)]]
        band["correspondents"] += 1
        band["pairs"] += pairs
    return bands


def linkage(
    corpus: CorpusContract,
    normaliser: Normaliser,
    reader: paperless.PaperlessReader,
    *,
    currency: str,
    before_days: int,
    after_days: int,
    bill_types: tuple[str, ...],
    credit_note_types: tuple[str, ...],
    total_field: str,
    max_distance: float,
    min_margin: float,
) -> dict[str, Any]:
    """Run the linkage backtest and return the report (the object the CLI writes).

    Every row of the corpus is taken to be in ``currency``: the ``corpus`` contract
    carries none. Rows are matched one calendar month at a time, in date order, and the
    bills paired in earlier months are already linked. The kNN is tested as
    :func:`backtest` tests it, on every month after the first.

    The bills are read once, for the range of all rows, and every month is matched on
    what that read returned. The skip counts come from the same read, so a document that a
    month lacks because it was skipped is always counted, and not once per month. A
    counted document can still be matched: one retyped between the read's two queries can
    be skipped by one and returned by the other.

    Raises :class:`BillMatchError` or :class:`KnnError` for a parameter it refuses, before
    ``reader`` is asked anything. Errors of the reader propagate unchanged.
    """
    config = _linkage_config(
        currency=currency,
        before_days=before_days,
        after_days=after_days,
        bill_types=bill_types,
        credit_note_types=credit_note_types,
        total_field=total_field,
        max_distance=max_distance,
        min_margin=min_margin,
    )
    rows = index_rows(corpus, normaliser)
    # One bank row per corpus row, keyed by its position.
    bank_rows = [
        BankRow(
            key=position,
            amount_cents=source.amount_cents,
            sign=row.sign,
            currency=currency,
            post_date=row.post_date,
            token=row.token,
        )
        for position, (source, row) in enumerate(zip(corpus.rows, rows, strict=True))
    ]
    survey = read_and_match_bills(reader, bank_rows, config=config, already_linked=())
    outside_types = reader.count_outside_types(bill_types + credit_note_types)

    by_month = _by_month(rows)
    months = list(by_month)
    linked: set[int] = set()
    # Paired tokens by correspondent ID, of the months already done. Never in the report.
    associations: dict[int, Counter[str]] = {}
    lags: Counter[int] = Counter()
    totals: Counter[str] = Counter()
    monthly: dict[str, dict[str, int]] = {}
    abstained = 0
    split = dict.fromkeys(("no_correspondent", "no_earlier_pair", "agrees", "disagrees"), 0)
    for month, positions in by_month.items():
        month_rows = [bank_rows[position] for position in positions]
        batch = match_bills(
            month_rows,
            forms_in_range(month_rows, survey.forms, config=config),
            config=config,
            already_linked=linked,
        )
        bills = {bill.document_id: bill for bill in batch.bills}
        counts: Counter[str] = Counter()
        pairs: dict[int, paperless.Bill] = {}  # by row position
        for position, match in zip(positions, batch.matches, strict=True):
            if match.doc_id is None:
                counts[match.doc_match] += 1  # "ambiguous" or "none"
                continue
            counts["paired"] += 1  # "linked" or "weak"
            pairs[position] = bills[match.doc_id]
            linked.add(match.doc_id)
        totals.update(counts)
        monthly[_label(month)] = {
            "rows": len(positions),
            **{name: counts[name] for name in _MATCH_COUNTS},
        }

        if month != months[0]:
            index = KnnIndex.build(
                _history(rows, month), max_distance=max_distance, min_margin=min_margin
            )
            for position in positions:
                row = rows[position]
                # Whether the memo was seen before plays no part here.
                if _knn_outcome(index, row, normaliser, seen=False).accepted:
                    continue
                abstained += 1
                if position in pairs:
                    correspondent = pairs[position].correspondent_id
                    split[_residual_split(correspondent, row.token, associations)] += 1

        # Only now do this month's pairs join the history the next months are judged on.
        for position, bill in pairs.items():
            lags[(rows[position].post_date - bill.created).days] += 1
            if bill.correspondent_id is not None:
                tokens = associations.setdefault(bill.correspondent_id, Counter())
                tokens[rows[position].token] += 1

    return {
        "report": "linkage",
        "report_version": LINKAGE_REPORT_VERSION,
        "normaliser_version": normaliser.version,
        "thresholds": {
            "max_distance": max_distance,
            "min_margin": min_margin,
            "half_life_days": HALF_LIFE_DAYS,
        },
        "window": {"before_days": before_days, "after_days": after_days},
        "currency": currency,
        "matching": {
            "rows": len(rows),
            **{name: totals[name] for name in _MATCH_COUNTS},
            "rates": {
                name: totals[name] / len(rows) if rows else None for name in _MATCH_COUNTS
            },
        },
        "months": {
            "first": _label(months[0]) if months else None,
            "last": _label(months[-1]) if months else None,
            "by_month": monthly,
        },
        # post_date minus the bill's `created`; keys as JSON writes them.
        "lag_days": {str(lag): lags[lag] for lag in sorted(lags)},
        "documents": {
            "skipped": {
                reason.value: survey.skipped.get(reason, 0) for reason in paperless.SkipReason
            },
            "duplicates_dropped": survey.duplicates_dropped,
            "outside_types": outside_types,
        },
        "residual": {
            "residual_basis": "knn_abstentions",
            "note": (
                "a proxy for proposal 0002 D2's rows that 0001's cascade would abstain on:"
                " the rule tiers do not exist yet"
            ),
            "abstained": abstained,
            "paired": sum(split.values()),
            "split": split,
        },
        "upper_bound": {
            "associations": {
                "derived_from": "the pairs of all months, the future included",
                "agreement_bands": _agreement_bands(associations),
            }
        },
    }


def run_trial() -> None:
    """Entry point of the rest of the trial tooling (scenario 1) block."""
    raise NotImplementedError


# --- command line -----------------------------------------------------------------


def add_backtest_arguments(
    parser: argparse.ArgumentParser,
    *,
    out_help: str = "where to write the report",
    json_help: str = "accepted; the report is JSON either way",
) -> None:
    """The options of the backtest command, for ``python -m autobook.pipeline.trial`` and
    for ``autobook trial backtest`` alike: both build their run from :func:`_run_backtest`."""
    parser.add_argument("--corpus", required=True, type=Path, help="a `corpus` contract file")
    parser.add_argument("--coa", required=True, type=Path, help="a `coa` contract file")
    parser.add_argument("--out", required=True, type=Path, help=out_help)
    # No `type=` on the numbers: argparse's refusal would quote the value.
    parser.add_argument("--max-distance", required=True, help="distance gate")
    parser.add_argument("--min-margin", required=True, help="margin gate")
    parser.add_argument(
        "--normaliser-dir",
        type=Path,
        default=None,
        help="user normaliser directory (default: the user config directory)",
    )
    parser.add_argument(
        "--clearing-account",
        action="append",
        default=[],
        metavar="ACCOUNT",
        help="a clearing account of the coa's assets, as the ledger writes it; repeatable",
    )
    parser.add_argument(
        "--ambiguity-flag",
        action="append",
        default=[],
        metavar="WORD",
        help="an upper-case word that marks an ambiguous merchant; repeatable",
    )
    parser.add_argument("--json", action="store_true", help=json_help)


def add_mine_arguments(parser: argparse.ArgumentParser) -> None:
    """The options of ``autobook trial mine``: those of the backtest, and its own."""
    add_backtest_arguments(
        parser,
        out_help="where to write the candidate file",
        json_help="accepted; the candidate file is text either way",
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help="the rules file (default: rules.toml in the user config directory)",
    )
    # No default: the bars are the user's to set. Text, as the gates above.
    parser.add_argument(
        "--min-precision",
        required=True,
        help="the precision bar the candidate file carries, from 0 to 1",
    )
    parser.add_argument(
        "--min-held-out",
        required=True,
        help="the bar on held-out rows the candidate file carries, at least 1",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m autobook.pipeline.trial", description="Trial tooling (scenario 1)."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    backtest_command = commands.add_parser(
        "backtest",
        help="rolling-origin backtest of a corpus export; writes a counts-only JSON report",
    )
    add_backtest_arguments(backtest_command)
    link = commands.add_parser(
        "linkage",
        help="linkage backtest against paperless's bills; writes a counts-only JSON report",
    )
    link.add_argument("--corpus", required=True, type=Path, help="a `corpus` contract file")
    link.add_argument("--out", required=True, type=Path, help="where to write the report")
    # No `type=` on the numbers: argparse's refusal would quote the value.
    link.add_argument("--max-distance", required=True, help="distance gate")
    link.add_argument("--min-margin", required=True, help="margin gate")
    link.add_argument(
        "--normaliser-dir",
        type=Path,
        default=None,
        help="user normaliser directory (default: the user config directory)",
    )
    link.add_argument("--currency", required=True, help="the currency of every corpus row")
    link.add_argument("--before-days", required=True, help="window: days before `created`")
    link.add_argument("--after-days", required=True, help="window: days after `created`")
    link.add_argument("--paperless-url", required=True, help="the paperless instance's URL")
    link.add_argument(
        "--bill-type", required=True, action="append", help="a bill document type; repeatable"
    )
    link.add_argument(
        "--credit-note-type",
        action="append",
        default=[],
        help="a credit-note document type; repeatable",
    )
    link.add_argument("--total-field", required=True, help="the monetary custom field")
    return parser


def _fail(message: str) -> int:
    # As `autobook.cli._fail`. AttributeError: started with standard error closed,
    # sys.stderr is None. OSError, ValueError: its file is gone, or it was closed. The
    # exit code is still returned, and no report is written.
    with contextlib.suppress(AttributeError, OSError, ValueError):
        sys.stderr.write(f"error: {message}\n")
    return _EXIT_USAGE


# A field path such as `corpus.rows[3].post_date`: names and indices only.
_FIELD: Final = re.compile(r"(?P<root>[A-Za-z_]+)(?:\[\d+\])*(?:\.[A-Za-z_]+(?:\[\d+\])*)*")

# Where a kNN error the command line can cause is located: the threshold it refused.
_THRESHOLDS: Final = frozenset({"max_distance", "min_margin"})

# Where the mining library's refusal of a `backtest` or `mine` setting can be located.
_MINING: Final = frozenset({"clearing_accounts", "ambiguity_flags", "rows", CORPUS_NAME})

# An account path as the ledger writes it (`Assets:Bank`), and as `autobook export` does.
_SEPARATOR: Final = ":"

# Where the matcher's or paperless's refusal of a `linkage` setting can be located.
_SETTINGS: Final = frozenset(
    {
        "currency",
        "before_days",
        "after_days",
        "bill_types",
        "credit_note_types",
        "document_types",
        "allowed_types",
        "total_field",
    }
)

# The kind of each paperless or secret error; any other `PaperlessError` is an answer
# the client could not understand.
_PAPERLESS_KINDS: Final[dict[type[paperless.PaperlessError], str]] = {
    paperless.PaperlessUnreachableError: "paperless is unreachable",
    paperless.PaperlessRefusedError: "paperless refused the request",
    paperless.AuditLogDisabledError: "paperless's audit log is disabled",
    paperless.PaperlessConfigurationError: "the paperless settings were refused",
    paperless.PaperlessSecretError: "no token could be read from the Secret Service",
}


def _refused(what: str, exc: Exception, roots: Collection[str]) -> int:
    """Say what was refused and where, never with the error's own text.

    Contract and index errors quote the value they refuse (an amount, a date, a field
    name read from the file), and normaliser errors quote file paths and patterns, so
    the message is never passed on. Only its leading field path is, and only when it is
    made of names and indices and starts at one of ``roots``, the names the caller
    knows this kind of error is located at (ch.8 section 8.5: logs carry IDs, counts
    and versions). A path the user chose can read like a name (``PRIVATE_PROFILE``), so
    the shape alone is not enough.
    """
    location = str(exc).split(": ", 1)[0]
    field = _FIELD.fullmatch(location)
    if field is not None and field["root"] in roots:
        return _fail(f"{what} ({type(exc).__name__} at {location})")
    return _fail(f"{what} ({type(exc).__name__})")


def _number(kind: Callable[[str], _N], text: str, error: type[ValueError], where: str) -> _N:
    try:
        return kind(text)
    except ValueError:
        raise error(f"{where}: not a number") from None


class _UnwritableReportError(Exception):
    """``--out`` cannot take the report: found before the token is read."""


class _ReportFile:
    """Where the report is written: a new file in ``--out``'s directory, moved over ``--out``.

    The report is written whole, or ``--out`` is left as it was: a failure part way
    (a full disk, a size limit) removes the new file, so a report already at ``--out``
    is never replaced by a truncated one. ``discard`` removes a new file that was never
    moved; `main` calls it however the run ends.
    """

    def __init__(self, out: Path) -> None:
        self._out = out
        self._new: tuple[TextIO, str] | None = None

    def reserve(self) -> tuple[TextIO, str]:
        """Make the new file now (once), so a directory that cannot take it fails here."""
        if self._new is None:
            descriptor, name = tempfile.mkstemp(
                dir=self._out.parent, prefix=".report-", suffix=".tmp"
            )
            self._new = (open(descriptor, "w", encoding="utf-8"), name)  # noqa: SIM115
        return self._new

    def write(self, report: dict[str, Any] | bytes) -> None:
        """Write a report as JSON, or a candidate file's bytes as they are, mode 0600."""
        if isinstance(report, bytes):
            os.fchmod(self.reserve()[0].fileno(), 0o600)  # whatever the umask is
            text = report.decode("utf-8")
        else:
            text = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        stream, name = self.reserve()
        with stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, self._out)
        self._new = None

    def discard(self) -> None:
        if self._new is not None:
            stream, name = self._new
            self._new = None
            stream.close()
            with contextlib.suppress(OSError):
                os.unlink(name)


def _check_out(out: Path, report_file: _ReportFile) -> None:
    """Refuse an ``--out`` the report cannot be moved to; called before the token.

    ``lstat`` resolves the very name the report is moved to, so the kernel itself
    refuses a name that is too long, a missing or looping directory, or a file used as
    one. A directory cannot be replaced by a file, and in a sticky directory (``/tmp``)
    only the owner of the file or of the directory may replace it. The new file is
    then made in the directory, which shows that the directory takes it. What can still
    fail later cannot be known now (the disk filling up), and fails as a write does.
    """
    try:
        found, directory = out.lstat(), out.parent.stat()
    except FileNotFoundError:
        pass  # Nothing at `out` yet, or no directory: `reserve` tells which.
    except OSError:
        raise _UnwritableReportError from None
    else:
        sticky = directory.st_mode & stat.S_ISVTX
        if stat.S_ISDIR(found.st_mode) or (
            sticky and os.geteuid() not in {0, found.st_uid, directory.st_uid}
        ):
            raise _UnwritableReportError
    try:
        report_file.reserve()
    except OSError:
        raise _UnwritableReportError from None


class _CoaFileError(Exception):
    """The ``--coa`` file could not be read or is not a ``coa`` contract."""

    def __init__(self, cause: Exception) -> None:
        super().__init__()
        self.cause = cause


def _read_coa(path: Path) -> CoaContract:
    try:
        return coa_from_json(path.read_text(encoding="utf-8"))
    except (ContractError, OSError, UnicodeDecodeError) as exc:
        raise _CoaFileError(exc) from None


def _clearing_accounts(args: argparse.Namespace) -> tuple[_Account, ...]:
    return tuple(tuple(name.split(_SEPARATOR)) for name in args.clearing_account)


def _run_backtest(
    args: argparse.Namespace, corpus: CorpusContract, normaliser: Normaliser
) -> dict[str, Any]:
    """The `backtest` report, for either command line. The numbers are parsed here."""
    max_distance = _number(float, args.max_distance, KnnError, "max_distance")
    min_margin = _number(float, args.min_margin, KnnError, "min_margin")
    return backtest(
        corpus,
        normaliser,
        coa=_read_coa(args.coa),
        max_distance=max_distance,
        min_margin=min_margin,
        clearing_accounts=_clearing_accounts(args),
        ambiguity_flags=tuple(args.ambiguity_flag),
    )


class _GuardedOutError(Exception):
    """``--out`` names a file ``trial mine`` must not replace."""


def _check_not_guarded(out: Path, rules_path: Path | None) -> None:
    """Refuse an ``--out`` that is the rules file or the staging store, by the file it
    leads to (``st_dev``, ``st_ino``), so under any path, a symbolic or a hard link too.

    The default rules file is kept even when ``--rules`` names another.
    """
    try:
        target = out.stat()
    except OSError:
        return  # no file there to keep; anything else wrong is `_check_out`'s to say
    guarded = [rules_file.default_path(), staging.default_path()]
    if rules_path is not None:
        guarded.append(rules_path)
    for path in guarded:
        with contextlib.suppress(OSError):
            if os.path.samestat(target, path.stat()):
                raise _GuardedOutError


def _held_by_rules(path: Path | None) -> rules_file.Rules:
    """The rules file. The default file may be missing, and then holds no rule and no
    flag; a file named with ``--rules`` must load."""
    if path is None:
        try:
            os.lstat(rules_file.default_path())
        except FileNotFoundError:
            return rules_file.Rules((), compile_flags(()))
        except OSError:
            pass  # there, or it cannot be told: `load` refuses it
    return rules_file.load(path)


@dataclass(frozen=True)
class _Decisions:
    """What ``rules accept`` and ``decide`` recorded in the staging store: the rejected
    candidates, the accepted rules, the stale rules of the rules file, and for each rule
    offered only flagged (:func:`rule_staleness.flagged`) its acceptance and correction
    counts and the rows it proposed that hold a correction."""

    rejected: dict[str, tuple[int, int]]
    accepted: frozenset[str]
    stale: frozenset[str]
    flagged: dict[str, tuple[int, int]]
    corrected: dict[str, list[tuple[str, str, int, str, datetime.date]]]


def _decisions(held: rules_file.Rules) -> _Decisions:
    """:class:`_Decisions`, from the staging store read as it is: nothing is created or
    upgraded. A store older than version 3 holds no acceptance and no rejection, so each
    mined rule of ``held`` is stale; one older than version 4 counts no correction."""
    store = staging.open_current()
    if store is None:
        stale = rule_staleness.stale_from(held, {}, {})
        return _Decisions({}, frozenset(), stale, dict.fromkeys(stale, (0, 0)), {})
    with contextlib.closing(store):
        records, corrections = store.rule_records(), store.rule_corrections()
        flagged = rule_staleness.flagged(held, records, corrections)
        return _Decisions(
            store.rule_rejections(),
            frozenset(store.accepted_rules()),
            rule_staleness.stale_from(held, records, corrections),
            flagged,
            {rule_id: store.rule_corrected(rule_id) for rule_id in flagged},
        )


def _run_mine(
    args: argparse.Namespace,
    corpus: CorpusContract,
    normaliser: Normaliser,
    report_file: _ReportFile,
    notes: list[str],
) -> bytes:
    """The candidate file of ``trial mine``. The settings and ``--out`` are checked before
    anything is mined. What to say of the stale rules it does not offer, those mining no
    longer finds, and of the rules offered only flagged whose lines a rejection hides, is
    added to ``notes`` (:func:`_not_offered`, :func:`_rejected`)."""
    bars = rule_candidates.parse_bars(args.min_precision, args.min_held_out)
    max_distance = _number(float, args.max_distance, KnnError, "max_distance")
    min_margin = _number(float, args.min_margin, KnnError, "min_margin")
    coa = _read_coa(args.coa)
    _check_not_guarded(args.out, args.rules)
    _check_out(args.out, report_file)
    held = _held_by_rules(args.rules)
    held_ids, held_flags = frozenset(rule.id for rule in held.rules), held.flag_words
    decisions = _decisions(held)

    rows = mining.mining_rows(corpus, normaliser)
    cutoff = mining.default_cutoff(rows)
    clearing = _clearing_accounts(args)
    flags = (*args.ambiguity_flag, *held_flags)
    imported = {row.row.source_account for row in rows}
    mined = mining.mine(
        rows,
        coa=coa,
        cutoff=cutoff,
        max_distance=max_distance,
        min_margin=min_margin,
        clearing_accounts=clearing,
        ambiguity_flags=flags,
        imported_accounts=imported,
    )
    # An accepted rule is not offered again, whatever its numbers, also where the rules
    # file no longer holds it; a stale rule of the rules file is, flagged, to be accepted
    # again (proposal 0004 section 4).
    known = (held_ids | decisions.accepted) - decisions.stale
    found = {_rule_of(candidate) for candidate in mined}
    offered = [candidate for candidate in mined if _rule_of(candidate) not in known]
    scored = rule_candidates.standalone(
        offered,
        rows,
        cutoff=cutoff,
        exclusions=mining.Exclusions(coa, clearing, flags, imported),
    )
    # A flagged rule's numbers count the rows of staging review corrected it on, too: a
    # stale rule's, and those of a rule the rules file lacks that review corrected and no
    # acceptance measured, whose unflagged line `rules accept` refuses.
    offers: dict[str, rule_candidates.Stale] = {}
    for candidate in scored:
        rule_id = _rule_of(candidate)
        if rule_id in decisions.flagged:
            disagreeing = rule_staleness.corrected(
                decisions.corrected.get(rule_id, []), candidate.destination, normaliser
            )
            offers[rule_candidates.candidate_id(candidate)] = rule_candidates.Stale(
                *decisions.flagged[rule_id], disagreeing
            )
    # A rejection stands while the numbers it was made on do: a stale rule's, those its
    # line shows.
    kept = [
        candidate
        for candidate in scored
        if decisions.rejected.get(cid := rule_candidates.candidate_id(candidate))
        != _shown(candidate, offers.get(cid))
    ]
    # Never dropped silently: a stale rule mining no longer finds stays suspended, and
    # standard error says so; so it does of a rule offered only flagged whose line a
    # rejection hides, the recovery offer of a rule the rules file lacks included.
    hidden = {_rule_of(candidate) for candidate in scored} - {_rule_of(c) for c in kept}
    notes.extend(_not_offered(decisions.stale - found))
    notes.extend(_rejected(decisions.flagged.keys() & hidden))
    return rule_candidates.render(kept, cutoff=cutoff, bars=bars, stale=offers)


def _rejected(stale: Iterable[str]) -> list[str]:
    """What to say of the rules ``stale``, offered only flagged, whose lines a rejection
    at the numbers they show hides, which stay suspended: each by its ID, which mining gave
    it, so a mined rule's, which shows a hash only."""
    return [
        f"the stale rule {rule_id} is not offered: its line was rejected at the same"
        " held-out numbers; it stays suspended, and is offered again once they change"
        for rule_id in sorted(stale)
    ]


def _not_offered(stale: Iterable[str]) -> list[str]:
    """What to say of the stale rules ``stale`` that mining no longer finds, which stay
    suspended: each one with a mined rule's ID, which shows a hash only, by that ID, and
    the others, whose IDs are the user's own labels (a mined rule renamed, or a rule of
    the user's marked mined), by their count alone. Mining never finds those."""
    rule_ids = sorted(stale)
    named = [rule_id for rule_id in rule_ids if rule_candidates.is_rule_id(rule_id)]
    notes = [
        f"the stale rule {rule_id} is not offered: mining no longer finds its candidate,"
        " so it cannot be measured again, and it stays suspended"
        for rule_id in named
    ]
    unnamed = len(rule_ids) - len(named)
    if unnamed == 1:
        notes.append(
            "1 stale rule whose ID is not a mined rule's is not offered: mining cannot"
            " measure it again, and it stays suspended"
        )
    elif unnamed:
        notes.append(
            f"{unnamed} stale rules whose IDs are not mined rules' are not offered: mining"
            " cannot measure them again, and they stay suspended"
        )
    return notes


def _rule_of(candidate: mining.Candidate) -> str:
    return rule_candidates.rule_id(rule_candidates.candidate_id(candidate))


def _shown(candidate: mining.Candidate, offer: rule_candidates.Stale | None) -> tuple[int, int]:
    """The coverage and correct count the candidate's line shows."""
    misses = 0 if offer is None else len(offer.corrected)
    return candidate.held_out_coverage + misses, candidate.held_out_correct


def _run_linkage(
    args: argparse.Namespace,
    corpus: CorpusContract,
    normaliser: Normaliser,
    report_file: _ReportFile,
) -> dict[str, Any]:
    """The `linkage` report. Every input is checked before the token is read."""
    before_days = _number(int, args.before_days, BillMatchError, "before_days")
    after_days = _number(int, args.after_days, BillMatchError, "after_days")
    max_distance = _number(float, args.max_distance, KnnError, "max_distance")
    min_margin = _number(float, args.min_margin, KnnError, "min_margin")
    bill_types = tuple(args.bill_type)
    credit_note_types = tuple(args.credit_note_type)
    _linkage_config(
        currency=args.currency,
        before_days=before_days,
        after_days=after_days,
        bill_types=bill_types,
        credit_note_types=credit_note_types,
        total_field=args.total_field,
        max_distance=max_distance,
        min_margin=min_margin,
    )
    paperless.check_base_url(args.paperless_url)
    _check_out(args.out, report_file)
    token = paperless.lookup_token(args.paperless_url)
    return linkage(
        corpus,
        normaliser,
        paperless.PaperlessClient(args.paperless_url, token),
        currency=args.currency,
        before_days=before_days,
        after_days=after_days,
        bill_types=bill_types,
        credit_note_types=credit_note_types,
        total_field=args.total_field,
        max_distance=max_distance,
        min_margin=min_margin,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line; 0 on success, 2 on a failure (no report is written)."""
    return run(_parser().parse_args(argv))


def run(args: argparse.Namespace) -> int:
    """Run parsed arguments: this module's own command line, ``autobook trial backtest``
    or ``autobook trial mine``."""
    report_file = _ReportFile(args.out)
    try:
        return _run(args, report_file)
    finally:
        report_file.discard()


def _run(args: argparse.Namespace, report_file: _ReportFile) -> int:  # noqa: PLR0911, PLR0912 - one per refusal
    report: dict[str, Any] | bytes
    notes: list[str] = []  # of `trial mine`: the stale rules it does not offer
    try:
        corpus = corpus_from_json(args.corpus.read_text(encoding="utf-8"))
        normaliser = load_normaliser(args.normaliser_dir)
        if args.command == "linkage":
            report = _run_linkage(args, corpus, normaliser, report_file)
        elif getattr(args, "trial_command", None) == "mine":  # `autobook trial mine`
            report = _run_mine(args, corpus, normaliser, report_file, notes)
        else:
            report = _run_backtest(args, corpus, normaliser)
    except _CoaFileError as exc:
        if isinstance(exc.cause, ContractError):
            return _refused("the coa file is not a valid `coa` contract", exc.cause, {COA_NAME})
        return _fail(f"cannot read the coa: {type(exc.cause).__name__}")
    except rule_candidates.CandidateError as exc:
        return _fail(str(exc))  # names a field or a fixed reason, never a value
    except rules_file.RulesError:
        # Its text names a rule by its ID, which is the user's own private label.
        return _fail(
            "the rules file is missing, unreadable, not private (mode 0600) or not valid"
            " (RulesError)"
        )
    except staging.StoreError as exc:
        return _fail(str(exc))  # holds no path or value
    except sqlite3.Error:
        # A decision that cannot be read is not taken as none: the candidates the user
        # accepted or rejected would be offered again without a word.
        return _fail("the staging store failed; nothing was written")
    except _GuardedOutError:
        return _fail("--out is the rules file or the staging store: nothing was written")
    except mining.MiningError as exc:
        return _refused("the mining settings were refused", exc, _MINING)
    except ContractError as exc:
        return _refused("the corpus file is not a valid `corpus` contract", exc, {CORPUS_NAME})
    except NormaliserError as exc:
        # Located at a profile file or directory, a path the user chose: never named.
        return _refused("the normaliser profiles were refused", exc, ())
    except KnnError as exc:
        return _refused("the kNN index refused the thresholds or a row", exc, _THRESHOLDS)
    except BillMatchError as exc:
        return _refused("the bill matching settings were refused", exc, _SETTINGS)
    except paperless.PaperlessError as exc:
        what = _PAPERLESS_KINDS.get(type(exc), "paperless's answer was not understood")
        return _refused(what, exc, _SETTINGS)
    except _UnwritableReportError:
        return _fail(
            "cannot write the report there (a directory, or a name or directory that"
            " cannot be used)"
        )
    except (OSError, UnicodeDecodeError) as exc:
        return _fail(f"cannot read the corpus: {type(exc).__name__}")
    try:
        report_file.write(report)
    except OSError as exc:
        return _fail(f"cannot write the report: {type(exc).__name__}")
    for note in notes:  # a rule ID only where it is a mined rule's, a hash
        _note(note)
    return 0


def _note(message: str) -> None:
    with contextlib.suppress(AttributeError, OSError, ValueError):  # as `_fail`
        sys.stderr.write(f"note: {message}\n")


if __name__ == "__main__":
    raise SystemExit(main())
