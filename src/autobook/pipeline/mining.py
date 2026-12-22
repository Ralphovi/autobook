"""Rule mining from history — building block of ch.5 section 5.2 (*Trial tooling*).

Design: proposal 0004 sections 2, 3 and 5 (R1), as amended by proposal 0005 sections 6.1
and 18.1; `docs/design/architecture/05-building-block-view.md`.

A library, with no command line: :func:`mine` turns the rows of a history into rule
**candidates**, and :func:`apply_candidates` says what a set of candidates decides for one
row. The rolling-origin backtest (:func:`autobook.pipeline.trial.backtest`) mines at every
origin month and applies the candidates to that month; ``trial mine`` (#179) will call
:func:`mine` for a candidate file. Nothing here writes anything or reads a file.

Two tiers are mined, with no model:

* **tier 1, creditor ID** — rows grouped by ``(source_account, sign, creditor_id)``. The
  creditor ID is read from the row's ``raw_memo`` under a trust rule
  (:func:`creditor_id_refusal`): only a single ``CRED+`` tag that stands before any
  ``SVWZ+``, ``ABWA+`` or ``ABWE+`` tag counts;
* **tier 4, merchant pattern** — rows with no creditor ID, per ``(source_account,
  sign)``. A token is a *seed* when the kNN query for it passes both gates, at least
  :data:`MIN_ROWS` rows have exactly it as their token, those rows all name one
  destination, and that destination is the query's candidate. The seed proposes its
  literal form ``^TOKEN(?!\\w)``, compiled by
  :mod:`autobook.pipeline.rule_pattern` like any rule's pattern, and the rows whose token
  matches it are the group. The kNN gates the cluster here; it does not classify.
  Other merchants' rows take part in the query and its gates, but cannot veto a seed.

A group is a candidate when it has at least :data:`MIN_ROWS` rows, at least
:data:`MIN_AGREEMENT` of its recency-weighted votes (the kNN half-life, ages measured to
the cutoff) are for one destination, and its most recent row agrees: all of them, if
several share the latest date. These are the design values of proposal 0004 section 2; a
different value is a threshold change and needs a human.

**Never mined**: a row whose token carries an ambiguity flag; a transfer (a destination
that is an imported account, the ``source_account`` of some row); a row whose destination
is a clearing account. So a candidate never names an imported account; it may name an
account of the ``assets`` or ``liabilities`` root that is not imported, such as a loan,
because production classifies those rows like any other. The other exclusions of proposal
0004 hold without a code path here: the corpus contract carries only ``observed`` rows,
and a two-split, ledger-exported corpus has no ``out_of_scope`` row and no split template.
Schedulable recurring debits **are** mined (proposal 0005 removes 0004's exclusion).

**Held-out scoring is never circular** (proposal 0004 section 3): only rows dated before
the ``cutoff`` are mined, and each candidate is scored on the rows dated on or after it
that it would decide. A candidate no such row reaches is *unproven*: it has no precision,
never 1.0. A group whose rows all lie on or after the cutoff yields no candidate.

Candidates and mining rows hold tokens, creditor IDs and accounts, which are personal data
(ch.8 section 8.5): those fields stay out of ``repr`` and out of every message.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import bisect
import calendar
import datetime
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Final, Literal

from autobook.contracts import CoaContract, CorpusContract, Sign
from autobook.pipeline.classifier import HALF_LIFE_DAYS, IndexRow, KnnIndex, index_rows
from autobook.pipeline.normaliser import Normaliser
from autobook.pipeline.rule_pattern import (
    RulePattern,
    compile_flags,
    compile_pattern,
    is_flag_word,
    literal_pattern,
)

__all__ = [
    "CREDITOR_ID_REFUSALS",
    "MIN_AGREEMENT",
    "MIN_ROWS",
    "Candidate",
    "CreditorIdRefusal",
    "Decision",
    "Exclusions",
    "MiningError",
    "MiningRow",
    "RuleSet",
    "apply_candidates",
    "creditor_id_refusal",
    "default_cutoff",
    "is_creditor_id",
    "mine",
    "mining_rows",
    "read_creditor_id",
]

# Proposal 0004 section 2: at least this many rows, and this share of the recency-weighted
# votes on one destination. A tier-4 seed needs that many rows of its own token too.
MIN_ROWS: Final = 6
MIN_AGREEMENT: Final = 0.98

_HELD_OUT_YEARS: Final = 1  # twelve months

_Account = tuple[str, ...]


class MiningError(ValueError):
    """A setting or a row was not accepted by the mining library.

    Messages name the field (``clearing_accounts[1]``), never its value: accounts, tokens
    and creditor IDs are personal data (ch.8 section 8.5).
    """


# --- the creditor ID ------------------------------------------------------------------

# The full SEPA tag set, as `profiles/sepa.toml` lists it. A tag may be split by line
# breaks between any two of its characters, also right before the `+` (field 86 wraps at
# a fixed width), and is found with no word boundary in front of it, because some exports
# glue the fields.
_TAGS: Final = (
    "EREF",
    "KREF",
    "MREF",
    "CRED",
    "DEBT",
    "COAM",
    "OAMT",
    "SVWZ",
    "ABWA",
    "ABWE",
    "IBAN",
    "BIC",
    "BREF",
    "RREF",
    "PURP",
)
# Written by the counterparty or the user: the purpose text, the ultimate debtor and the
# ultimate creditor.
_PURPOSE_TAGS: Final = ("SVWZ", "ABWA", "ABWE")
_BREAKS: Final = r"[\r\n]*"


def _tags(words: Iterable[str]) -> re.Pattern[str]:
    """Any one of ``words`` as a tag: line breaks between any two characters, then ``+``."""
    return re.compile(
        "(?:" + "|".join(_BREAKS.join(word) for word in words) + ")" + _BREAKS + r"\+"
    )


_ANY_TAG: Final = _tags(_TAGS)
_CRED_TAG: Final = _tags(["CRED"])
_PURPOSE_TAG: Final = _tags(_PURPOSE_TAGS)
# A SEPA creditor identifier: two letters, two digits, three alphanumerics, then 1-28
# alphanumerics. A German one has exactly 18 characters.
_CREDITOR_ID: Final = re.compile(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{3}[A-Z0-9]{1,28}")
_GERMAN_ID_LENGTH: Final = 18
_LAYOUT: Final = re.compile(r"[\r\n ]")

CreditorIdRefusal = Literal["multiple", "after_purpose", "malformed"]
# Every reason a memo with a `CRED+` tag can have no creditor ID, in report order.
CREDITOR_ID_REFUSALS: Final[tuple[CreditorIdRefusal, ...]] = (
    "multiple",
    "after_purpose",
    "malformed",
)


def _read_creditor_id(raw_memo: str) -> tuple[str | None, CreditorIdRefusal | None]:
    """The memo's creditor ID, or why a memo with a ``CRED+`` tag has none.

    The trust rule: exactly one ``CRED+`` tag, standing before any ``SVWZ+``, ``ABWA+``
    or ``ABWE+`` tag. Its value runs up to the next tag of the full set, or the end. It is
    accepted only if the memo's own characters there are all ASCII and, with line breaks
    and spaces removed, it passes :func:`is_creditor_id`.

    Text after an ``SVWZ+``, ``ABWA+`` or ``ABWE+`` tag can at most *remove* a row's
    creditor ID this way, by adding a ``CRED+`` of its own; it can never supply one.
    Where the bank wrote no ``CRED+``, any other text can supply one, the value of
    ``EREF+`` and text with no tag in front included.
    """
    memo = raw_memo.upper()
    found = list(_CRED_TAG.finditer(memo))
    if not found:
        return None, None
    if len(found) > 1:
        return None, "multiple"
    (cred,) = found
    purpose = _PURPOSE_TAG.search(memo)
    if purpose is not None and purpose.start() < cred.start():
        return None, "after_purpose"
    following = _ANY_TAG.search(memo, cred.end())
    span = slice(cred.end(), len(memo) if following is None else following.start())
    # `upper()` turns some non-ASCII characters into ASCII, and some into two or more
    # (`ß` into `SS`), so a position in `memo` is not one in `raw_memo`. One flag per
    # character of `memo` says whether it came from a non-ASCII character.
    foreign = [not char.isascii() for char in raw_memo for _ in char.upper()]
    value = _LAYOUT.sub("", memo[span])
    if any(foreign[span]) or not is_creditor_id(value):
        return None, "malformed"
    return value, None


def read_creditor_id(raw_memo: str) -> str | None:
    """The creditor ID the memo is trusted to carry, else ``None``.

    The one extractor, for mining and for the rule engine: exactly one ``CRED+`` tag
    before any ``SVWZ+``, ``ABWA+`` or ``ABWE+`` tag, its value in ASCII and accepted by
    :func:`is_creditor_id`.
    :func:`creditor_id_refusal` says why a memo with a ``CRED+`` tag has none.
    """
    return _read_creditor_id(raw_memo)[0]


def is_creditor_id(value: str) -> bool:
    """Whether ``value`` is a creditor identifier as :func:`read_creditor_id` yields it.

    The SEPA shape in upper-case ASCII, without spaces; a German one (``DE``) has exactly
    18 characters. The lengths of other countries and the check digits are not checked.
    """
    if _CREDITOR_ID.fullmatch(value) is None:
        return False
    return not value.startswith("DE") or len(value) == _GERMAN_ID_LENGTH


def creditor_id_refusal(raw_memo: str) -> CreditorIdRefusal | None:
    """Why a memo that has a ``CRED+`` tag yields no creditor ID, else ``None``.

    ``None`` for a memo with an accepted creditor ID and for one with no ``CRED+`` tag
    at all. ``multiple``: two or more ``CRED+`` tags. ``after_purpose``: the single tag
    stands after an ``SVWZ+``, ``ABWA+`` or ``ABWE+`` tag. ``malformed``: its value holds
    a non-ASCII character or does not pass :func:`is_creditor_id`. The reason holds no
    part of the memo.
    """
    return _read_creditor_id(raw_memo)[1]


@dataclass(frozen=True)
class MiningRow:
    """A history row with the creditor ID its memo carried (``None`` when it carried none).

    :class:`IndexRow` has no raw memo, and the normalised token still holds the ``CRED+``
    value mixed with other words, so the ID travels next to the row. Neither field is in
    ``repr``: both are personal data.
    """

    row: IndexRow = field(repr=False)
    creditor_id: str | None = field(default=None, repr=False)


def mining_rows(corpus: CorpusContract, normaliser: Normaliser) -> tuple[MiningRow, ...]:
    """One :class:`MiningRow` per corpus row, in order.

    The index row is :func:`autobook.pipeline.classifier.index_rows`'s. The creditor ID is
    extracted from the **same corpus row's** ``raw_memo``, never from the normalised token,
    whatever normaliser profile the row's source account maps to.
    """
    rows = index_rows(corpus, normaliser)
    return tuple(
        MiningRow(row, read_creditor_id(source.raw_memo))
        for source, row in zip(corpus.rows, rows, strict=True)
    )


# --- what is never mined --------------------------------------------------------------


class Exclusions:
    """The ``coa`` and the caller's settings that say which rows are never mined.

    ``imported_accounts`` are the accounts statements are imported for: a row booked to
    one of them is a transfer, which the structural checks own. ``clearing_accounts`` are
    account paths; each must be an account the ``coa`` holds under the ``assets`` root.
    ``ambiguity_flags`` are non-empty upper-case words (``[A-Z0-9]+``); a normalised token
    *carries* a flag when it matches ``^FLAG(?!\\w)``, the flag's literal form
    (:func:`autobook.pipeline.rule_pattern.compile_flags`).
    Anything else raises :class:`MiningError` located at ``clearing_accounts[<i>]`` or
    ``ambiguity_flags[<i>]``, so a typo fails loudly and does not quietly switch the
    abstention rule off (proposal 0005 section 18.1).
    """

    def __init__(
        self,
        coa: CoaContract,
        clearing_accounts: Collection[_Account] = (),
        ambiguity_flags: Collection[str] = (),
        imported_accounts: Collection[_Account] = (),
    ) -> None:
        self._known = frozenset(account.path for account in coa.accounts)
        assets = frozenset(account.path for account in coa.accounts if account.root == "assets")
        for i, account in enumerate(clearing_accounts):
            if type(account) is not tuple or not _held(account, assets):
                raise MiningError(f"clearing_accounts[{i}]: not an account of the coa's assets")
        self._clearing = frozenset(clearing_accounts)
        for i, flag in enumerate(ambiguity_flags):
            if not is_flag_word(flag):
                raise MiningError(f"ambiguity_flags[{i}]: expected an upper-case word")
        self._flags = tuple(sorted(set(ambiguity_flags)))
        self._flagged = compile_flags(self._flags)
        for i, account in enumerate(imported_accounts):
            if type(account) is not tuple or not all(type(part) is str for part in account):
                raise MiningError(f"imported_accounts[{i}]: expected an account path")
        self._imported = frozenset(imported_accounts)

    @property
    def clearing(self) -> frozenset[_Account]:
        return self._clearing

    @property
    def flags(self) -> tuple[str, ...]:
        return self._flags

    def carries_flag(self, token: str) -> bool:
        return self._flagged.matches(token)

    def is_transfer(self, destination: _Account) -> bool:
        """Whether ``destination`` is an imported account."""
        return destination in self._imported

    def is_clearing(self, destination: _Account) -> bool:
        return destination in self._clearing

    def never_mined(self, row: IndexRow) -> bool:
        return (
            self.carries_flag(row.token)
            or self.is_transfer(row.destination_account)
            or self.is_clearing(row.destination_account)
        )

    def check_destinations(self, destinations: Iterable[_Account], where: str) -> None:
        """Refuse a destination the ``coa`` does not hold, located at ``where[<i>]``."""
        for i, destination in enumerate(destinations):
            if destination not in self._known:
                raise MiningError(
                    f"{where}[{i}].destination_account: not an account of the coa"
                )


def _held(account: _Account, accounts: frozenset[_Account]) -> bool:
    try:
        return account in accounts
    except TypeError:  # a component that cannot be hashed
        return False


# --- candidates -----------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """One mined rule candidate and how it did on the rows held out from mining.

    ``key`` is the creditor ID (tier 1) or the anchored pattern ``^TOKEN(?!\\w)`` (tier
    4). ``agreement`` is the recency-weighted share of the mining rows on ``destination``,
    and ``rows`` how many there were. ``held_out_coverage`` counts the rows dated on or
    after the cutoff that the candidate decides, ``held_out_correct`` those it books right,
    and ``held_out_disagreeing`` the rest. With no such row it is :attr:`unproven` and
    ``held_out_precision`` is ``None``, never 1.0.
    """

    tier: Literal[1, 4]
    source_account: _Account = field(repr=False)
    sign: Sign
    key: str = field(repr=False)
    destination: _Account = field(repr=False)
    agreement: float
    rows: int
    held_out_coverage: int = 0
    held_out_correct: int = 0
    held_out_precision: float | None = None
    held_out_disagreeing: tuple[IndexRow, ...] = field(default=(), repr=False)

    @property
    def unproven(self) -> bool:
        return self.held_out_coverage == 0


@dataclass(frozen=True)
class Decision:
    """What the candidates decide for one row.

    ``deciding`` holds the positions, in the sequence given to :class:`RuleSet`, of the
    candidates that decided it (one for tier 1; every agreeing match for tier 4).
    ``confidence`` is the deciding candidate's agreement, the lowest of them for tier 4.
    """

    destination: _Account = field(repr=False)
    confidence: float
    deciding: tuple[int, ...]


class RuleSet:
    """Candidates indexed for :func:`apply_candidates`, with the exclusions they run under."""

    def __init__(self, candidates: Sequence[Candidate], exclusions: Exclusions) -> None:
        self.candidates: Final = tuple(candidates)
        self.exclusions: Final = exclusions
        self._by_creditor: Final[dict[tuple[_Account, Sign, str], int]] = {}
        self._by_pattern: Final[dict[tuple[_Account, Sign], list[tuple[RulePattern, int]]]] = {}
        for position, candidate in enumerate(self.candidates):
            if candidate.tier == 1:
                key = (candidate.source_account, candidate.sign, candidate.key)
                self._by_creditor[key] = position
            else:
                group = (candidate.source_account, candidate.sign)
                pattern = compile_pattern(f"candidates[{position}].key", candidate.key)
                self._by_pattern.setdefault(group, []).append((pattern, position))


def apply_candidates(rules: RuleSet, row: MiningRow) -> Decision | None:
    """What ``rules`` decide for ``row``, or ``None`` when they do not decide it.

    One deterministic order (proposal 0005 section 6), used by the held-out scoring of
    :func:`mine` and by the backtest alike:

    1. a tier-1 candidate for the row's ``(source_account, sign, creditor_id)`` decides;
    2. otherwise a row whose token carries an ambiguity flag is not decided (tier 3 forces
       a human);
    3. otherwise the tier-4 candidates of its ``(source_account, sign)`` whose pattern
       matches the token decide, if all of them name one destination; if they disagree, or
       none matches, the row is not decided.

    A transfer is not exempt: a rule decides it whenever it matches, as the rule engine
    would.
    """
    index = row.row
    if row.creditor_id is not None:
        found = rules._by_creditor.get((index.source_account, index.sign, row.creditor_id))
        if found is not None:
            candidate = rules.candidates[found]
            return Decision(candidate.destination, candidate.agreement, (found,))
    if rules.exclusions.carries_flag(index.token):
        return None
    matches = [
        position
        for pattern, position in rules._by_pattern.get((index.source_account, index.sign), ())
        if pattern.matches(index.token)
    ]
    if not matches:
        return None
    destinations = {rules.candidates[position].destination for position in matches}
    if len(destinations) != 1:
        return None
    return Decision(
        destinations.pop(),
        min(rules.candidates[position].agreement for position in matches),
        tuple(matches),
    )


# --- mining ---------------------------------------------------------------------------


def _verdict(rows: Sequence[IndexRow], cutoff: datetime.date) -> tuple[_Account, float] | None:
    """The winning destination and its agreement if ``rows`` meet the thresholds."""
    if len(rows) < MIN_ROWS:
        return None
    weights: dict[_Account, float] = {}
    for row in rows:
        age_days = max(0, (cutoff - row.post_date).days)
        weight = 0.5 ** (age_days / HALF_LIFE_DAYS)  # as KnnIndex._vote weighs a row's age
        weights[row.destination_account] = weights.get(row.destination_account, 0.0) + weight
    # Largest weight first; on an exact tie the smaller path tuple.
    winner, top = min(weights.items(), key=lambda item: (-item[1], item[0]))
    agreement = top / sum(weights.values())
    if agreement < MIN_AGREEMENT:
        return None
    latest = max(row.post_date for row in rows)
    if any(row.post_date == latest and row.destination_account != winner for row in rows):
        return None
    return winner, agreement


def _tier1(eligible: Sequence[MiningRow], cutoff: datetime.date) -> list[Candidate]:
    groups: dict[tuple[_Account, Sign, str], list[IndexRow]] = {}
    for mining in eligible:
        if mining.creditor_id is not None:
            row = mining.row
            groups.setdefault((row.source_account, row.sign, mining.creditor_id), []).append(
                row
            )
    found: list[Candidate] = []
    for (source, sign, creditor_id), members in groups.items():
        verdict = _verdict(members, cutoff)
        if verdict is not None:
            destination, agreement = verdict
            found.append(
                Candidate(1, source, sign, creditor_id, destination, agreement, len(members))
            )
    return found


def _matching(
    pattern: RulePattern,
    prefix: str,
    names: Sequence[str],
    by_token: dict[str, list[IndexRow]],
) -> list[IndexRow]:
    """The rows whose token matches ``pattern``, the literal form of ``prefix``.

    Every such token starts with ``prefix``, so only the run of sorted ``names`` that
    does is tried.
    """
    rows: list[IndexRow] = []
    for position in range(bisect.bisect_left(names, prefix), len(names)):
        name = names[position]
        if not name.startswith(prefix):
            break
        if pattern.matches(name):
            rows.extend(by_token[name])
    return rows


def _tier4(
    eligible: Sequence[MiningRow],
    cutoff: datetime.date,
    *,
    max_distance: float,
    min_margin: float,
) -> list[Candidate]:
    partitions: dict[tuple[_Account, Sign], list[IndexRow]] = {}
    for mining in eligible:
        if mining.creditor_id is None:
            row = mining.row
            partitions.setdefault((row.source_account, row.sign), []).append(row)
    found: list[Candidate] = []
    for (source, sign), members in partitions.items():
        index = KnnIndex.build(members, max_distance=max_distance, min_margin=min_margin)
        version = members[0].normaliser_version
        by_token: dict[str, list[IndexRow]] = {}
        for row in members:
            by_token.setdefault(row.token, []).append(row)
        names = sorted(by_token)
        for token in names:
            if not token.strip():
                continue
            # (ii) The token's own rows, by exact equality (not the query's distance-0
            # voters: a reordered token is at distance 0 too), are MIN_ROWS or more and
            # name one destination. Longer names the pattern matches do not add to them.
            if len(by_token[token]) < MIN_ROWS:
                continue
            own = {row.destination_account for row in by_token[token]}
            if len(own) != 1:
                continue
            key = literal_pattern(token)
            pattern = compile_pattern("mined key", key)
            group = _matching(pattern, token, names, by_token)
            result = index.query(token, source, sign, as_of=cutoff, normaliser_version=version)
            # (i) both gates pass, and (iii) the query's candidate is that destination.
            # Other merchants' rows count only through the gates, never as a veto.
            if not result.accepted or result.candidate not in own:
                continue
            verdict = _verdict(group, cutoff)
            if verdict is not None:
                destination, agreement = verdict
                found.append(
                    Candidate(4, source, sign, key, destination, agreement, len(group))
                )
    return found


def default_cutoff(rows: Sequence[MiningRow]) -> datetime.date:
    """Twelve months before the newest row: the same day of the month, clamped to its last."""
    if not rows:
        raise MiningError("rows: there are no rows to take a cutoff from")
    newest = max(mining.row.post_date for mining in rows)
    year = newest.year - _HELD_OUT_YEARS
    last_day = calendar.monthrange(year, newest.month)[1]
    return datetime.date(year, newest.month, min(newest.day, last_day))


def mine(
    rows: Sequence[MiningRow],
    *,
    coa: CoaContract,
    cutoff: datetime.date,
    max_distance: float,
    min_margin: float,
    clearing_accounts: Collection[_Account] = (),
    ambiguity_flags: Collection[str] = (),
    imported_accounts: Collection[_Account] | None = None,
) -> tuple[Candidate, ...]:
    """Mine rule candidates from the rows dated before ``cutoff`` and score them on the rest.

    ``max_distance`` and ``min_margin`` are the kNN gates tier 4 clusters under (no
    default: they come from backtest evidence). ``imported_accounts`` defaults to the
    ``source_account`` of every row given; a caller that passes only part of a corpus
    (the backtest passes each origin's history) passes the whole corpus's, because which
    accounts are imported is configuration, not an observation of the past.

    Raises :class:`MiningError` for a ``cutoff`` that is not a date, a destination the
    ``coa`` does not hold, a clearing account that is not one of its ``assets`` accounts
    and an ambiguity flag that is not an upper-case word, and
    :class:`autobook.pipeline.classifier.KnnError` for gates the index refuses.

    The result is in a fixed order (tier, source account, sign, key).
    """
    if type(cutoff) is not datetime.date:
        raise MiningError(f"cutoff: expected a date, got {type(cutoff).__name__}")
    # Validates the gates up front, even when no row is eligible.
    KnnIndex.build([], max_distance=max_distance, min_margin=min_margin)
    if imported_accounts is None:
        imported_accounts = {mining.row.source_account for mining in rows}
    exclusions = Exclusions(coa, clearing_accounts, ambiguity_flags, imported_accounts)
    exclusions.check_destinations((mining.row.destination_account for mining in rows), "rows")

    eligible = [
        mining
        for mining in rows
        if mining.row.post_date < cutoff and not exclusions.never_mined(mining.row)
    ]
    mined = _tier1(eligible, cutoff) + _tier4(
        eligible, cutoff, max_distance=max_distance, min_margin=min_margin
    )
    mined.sort(key=lambda c: (c.tier, c.source_account, c.sign, c.key))
    return _scored(mined, rows, cutoff, exclusions)


def _scored(
    mined: Sequence[Candidate],
    rows: Sequence[MiningRow],
    cutoff: datetime.date,
    exclusions: Exclusions,
) -> tuple[Candidate, ...]:
    """Each candidate with its result on the rows dated on or after ``cutoff``.

    A row that several agreeing tier-4 candidates decide together counts for each of
    them; a row tier 1 decides counts for the tier-1 candidate only; a row whose matching
    tier-4 candidates disagree is decided by none and counts for none.
    """
    rules = RuleSet(mined, exclusions)
    correct = [0] * len(mined)
    disagreeing: list[list[IndexRow]] = [[] for _ in mined]
    for mining in rows:
        if mining.row.post_date < cutoff:
            continue
        decision = apply_candidates(rules, mining)
        if decision is None:
            continue
        for position in decision.deciding:
            if decision.destination == mining.row.destination_account:
                correct[position] += 1
            else:
                disagreeing[position].append(mining.row)
    scored: list[Candidate] = []
    for position, candidate in enumerate(mined):
        coverage = correct[position] + len(disagreeing[position])
        scored.append(
            replace(
                candidate,
                held_out_coverage=coverage,
                held_out_correct=correct[position],
                held_out_precision=correct[position] / coverage if coverage else None,
                held_out_disagreeing=tuple(disagreeing[position]),
            )
        )
    return tuple(scored)
