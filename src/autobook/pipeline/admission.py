"""Admission and dedup — building block of ch.5 section 5.2.

Design: proposal 0005 section 5 (admission) and section 4.6 (the profile). A statement
is **admitted whole or not at all**: every check below either rejects it, with a fixed
reason recorded under the file's checksum and no line staged, or the statement and all
its lines are staged together.

The files of one call are judged one at a time in the fixed order of section 5 (the
last day each covers, then its closing date, then its checksum; a file whose order
cannot be read after all others), each against staging as the files before it left
it. A file already **admitted** is skipped on its checksum; a file **rejected** is
judged again from the start. Every file that is not skipped is also scanned, whatever
else rejects it, for cash correction markers and conflicting closing balances, and the
holds they raise are recorded (section 5, "One statement per file"). A file rejected as
a missing statement is tried again after the others, until a pass admits none.

The balance chain of section 5:

* a statement may arrive before an earlier one of its source: every admitted statement
  whose balance check the newcomer changes is checked again, and its record overwritten
  in the transaction that admits the newcomer. A check that lacks a covered day is
  recorded ``not_possible``/``uncovered_day``;
* **the pair rule:** any two end-of-day closing balances of the source and currency
  with every day between them covered must agree with the lines on those days, or the
  statement that would complete them is rejected and the source held. A rejected file
  has its closing balances compared with the admitted ones the same way, over admitted
  coverage alone;
* a **periodless** source's statements chain one after another instead, each from its
  predecessor's closing balance; its first call admits all its files or none. A source's
  periodless setting cannot change once it has an admitted statement
  (:class:`GateRefused`).

What is rejected instead of resolved (decisions D1 and D3 of #160, split of #30): a
statement that shares a covered day with an admitted statement of its source ("overlaps
an admitted statement"), and one repeating a staged bank ID, or one whose ``(checksum,
ordinal)`` key a source with changed ``ids`` staged as a bank ID ("line key already
staged"). All fail closed and are checked again on the next handover. There is no
declared gap, no ledger seeding and no chain restart.

A reason is fixed text. It never holds a memo, a name, an account or institution ID,
an amount or a path, so it can be recorded and shown as it is.

Pipeline module: must never import `beancount` or `gnucash`; the ledger reaches it as
the ``coa`` contract.
"""

from __future__ import annotations

import datetime
import hashlib
import itertools
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from autobook import staging
from autobook.config import Config, Source
from autobook.contracts import CoaAccount, CoaContract
from autobook.pipeline import statement_source as ofx
from autobook.staging import AdmittedStatement, BalanceCheck, StagedLine, Store

__all__ = ["GateRefused", "Handed", "Outcome", "admit_statements"]

# The separator of an account's path in staging; the ledger's own (``reader.SEPARATOR``).
_SEPARATOR: Final = ":"

ONE_FILE_TWO_PRODUCERS: Final = "one file, two producers"
ONE_FILE_TWO_ORIGINALS: Final = "one file, two originals"
IDENTITY_UNCONFIGURED: Final = "account identity is not configured"
IDENTITY_AMBIGUOUS: Final = "account identity matches several sources"
CARD_ISSUER: Final = "card issuer not established"
SAME_ORIGINAL: Final = "already admitted from the same original statement"
CORRECTION: Final = "cash correction or reversal record"
MIXED_CURRENCIES: Final = "balances in more than one currency"
NO_CURDEF: Final = "statement currency missing"
LINE_INCOMPLETE: Final = "line without a date, an amount or a currency"
NOT_WHOLE_CENTS: Final = "amount not in whole cents"
AMOUNT_RANGE: Final = "amount out of range"
ACCOUNT_NOT_OPEN: Final = "ledger account is not open"
CURRENCY_NOT_OPENED: Final = "currency not declared by the ledger account"
CURRENCY_NOT_CONFIGURED: Final = "currency not configured for the source"
PERIOD_MISSING: Final = "period missing"
INTRADAY: Final = "intraday cutoff not supported"
PERIOD_REVERSED: Final = "period ends before it starts"
BALANCE_BEFORE_PERIOD: Final = "closing balance dated before the period starts"
LINE_AFTER_CUTOFF: Final = "line dated after the period end or the closing balance"
LINE_BEFORE_PERIOD: Final = "line dated before the period starts"
BANK_ID_MISSING: Final = "bank ID missing"
BANK_ID_DUPLICATE: Final = "duplicate bank ID in the statement"
OVERLAP: Final = "overlaps an admitted statement"
BANK_ID_STAGED: Final = "bank ID already staged"
LINE_KEY_STAGED: Final = "line key already staged"
CONFLICTING_BALANCE: Final = "conflicting closing balance"
MISSING_STATEMENT: Final = "previous statement not admitted"
NOT_RECONCILED: Final = "lines do not reconcile with the previous statement's closing balance"
DOES_NOT_RECONCILE: Final = "does not reconcile with an admitted statement"
PERIODLESS_CURRENCIES: Final = "periodless source configured with more than one currency"
PERIODLESS_NO_BALANCE: Final = "periodless statement without an end-of-day closing balance"
PERIODLESS_DATES: Final = "periodless statement dates not as the profile writes them"
PERIODLESS_OTHER_CURRENCY: Final = "currency differs from the periodless chain's"
PERIODLESS_ORDER: Final = "periodless statement out of order"
PERIODLESS_EARLY_LINE: Final = "line before the previous statement's closing date"
PERIODLESS_UNLINKED: Final = "previous statement not admitted, or lines do not reconcile"

_END_OF_DAY: Final = (None, "000000", "235959")
_DAY: Final = datetime.timedelta(days=1)

Status = Literal["admitted", "skipped", "rejected"]


@dataclass(frozen=True)
class Handed:
    """One ``FILE`` argument: its position (from 1), its bytes, and what came with it."""

    position: int
    data: bytes
    producer: str | None = None
    original: str | None = None


@dataclass(frozen=True)
class Outcome:
    """What became of one ``FILE`` argument."""

    position: int
    checksum: str
    status: Status
    reason: str | None = None  # fixed text, for a rejection
    # Argument positions or statement checksums only, never a path or a value.
    detail: str | None = None


class GateRefused(Exception):
    """The run is refused before any file is judged, and nothing is to be recorded; the
    text is safe to show (it names a position in the configuration, no value)."""


class _Reject(Exception):
    def __init__(self, reason: str, detail: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclass
class _Group:
    """The copies of one file in the call (one checksum), judged as one."""

    checksum: str
    copies: list[Handed]
    parsed: ofx.Statement | None = None
    refused: ofx.Refused | None = None


def admit_statements(
    store: Store, config: Config, coa: CoaContract, files: Sequence[Handed]
) -> list[Outcome]:
    """Judge ``files`` against ``store`` and record every decision, in the fixed order.

    The caller holds the store's transaction (:meth:`Store.transaction`): a statement
    is staged by one write, and the call's decisions are committed once, or not at all.
    Raises :class:`GateRefused`, having written nothing, where a source's periodless
    setting is not the one its admitted statements record.
    """
    _same_modes(store, config)
    groups: dict[str, _Group] = {}
    for handed in files:
        checksum = hashlib.sha256(handed.data).hexdigest()
        groups.setdefault(checksum, _Group(checksum, [])).copies.append(handed)

    decided: dict[str, Outcome] = {}
    todo: list[_Group] = []
    for group in groups.values():
        row = store.statement(group.checksum)
        if row is not None and row.status == "admitted":
            decided[group.checksum] = Outcome(0, group.checksum, "skipped")
            continue
        try:
            group.parsed = ofx.read_statements(group.copies[0].data)
        except ofx.Refused as exc:
            group.refused = exc
        todo.append(group)

    ordered = sorted(todo, key=_order)
    # The periodless sources whose chain this call would start.
    starting = {
        _name(s) for s in config.sources if s.periodless and not store.admitted(_name(s))
    }
    for group in ordered:
        decided[group.checksum] = _judge(store, config, coa, group)
    _retry(store, config, coa, ordered, decided)
    _all_or_none(store, config, ordered, decided, starting)

    outcomes = []
    for group in groups.values():
        result = decided[group.checksum]
        for n, copy in enumerate(group.copies):
            status = result.status
            if status == "admitted" and n > 0:
                status = "skipped"  # a copy of what was admitted: nothing more to do
            outcomes.append(
                Outcome(
                    copy.position,
                    group.checksum,
                    status,
                    result.reason,
                    result.detail,
                )
            )
    return sorted(outcomes, key=lambda o: o.position)


def _order(group: _Group) -> tuple[int, datetime.date, int, datetime.date, str]:
    """The fixed order of section 5: the last day a file covers, then its closing date
    (a file without one after those with one), then its checksum; a file whose order
    cannot be read after all the others, by checksum."""
    statement = group.parsed
    if statement is None or statement.last_day is None:
        return (1, datetime.date.min, 0, datetime.date.min, group.checksum)
    closing = _closing_day(statement)
    return (
        0,
        statement.last_day,
        0 if closing is not None else 1,
        closing or datetime.date.max,
        group.checksum,
    )


def _closing_day(statement: ofx.Statement) -> datetime.date | None:
    """The closing balance's date, for the order. A closing balance whose ``BALAMT`` is
    empty is none and dates nothing (section 4.6 rule 2)."""
    balance = statement.ledger_balance
    return None if balance is None else balance.day


# --- the call -------------------------------------------------------------------------


def _same_modes(store: Store, config: Config) -> None:
    """The part of the version gate (section 9.3) that no trial revalidates: a source's
    periodless setting is the one its admitted statements record. A source the
    configuration no longer maps is not compared."""
    recorded = store.periodless_modes()
    for position, source in enumerate(config.sources, 1):
        modes = recorded.get(_name(source))
        if modes and modes != {source.periodless}:
            raise GateRefused(
                f"[[sources]] {position}: periodless differs from the setting its admitted "
                "statements were admitted with, and a chain is not restarted"
            )


def _retry(
    store: Store,
    config: Config,
    coa: CoaContract,
    ordered: list[_Group],
    decided: dict[str, Outcome],
) -> None:
    """A file rejected only as a missing statement is tried again after the others, until
    a pass admits none (section 5), so it is not rejected for coverage a later file of
    the call supplies."""
    admitted = True
    while admitted:
        admitted = False
        for group in ordered:
            if decided[group.checksum].reason == MISSING_STATEMENT:
                decided[group.checksum] = _judge(store, config, coa, group)
                admitted = admitted or decided[group.checksum].status == "admitted"


def _all_or_none(
    store: Store,
    config: Config,
    ordered: list[_Group],
    decided: dict[str, Outcome],
    starting: set[str],
) -> None:
    """A periodless source with no admitted statement starts its chain only from a call
    in which all its files are admitted (section 5). A rejected file attributed to no
    single source could be any of theirs, so it starts none. What is withdrawn takes
    with it the holds raised only against it; a rejected file keeps its own reason."""
    failed = {
        _attributed(config, group)
        for group in ordered
        if decided[group.checksum].status == "rejected"
    }
    discarded = starting if None in failed else starting & failed
    for group in ordered:
        if decided[group.checksum].status != "admitted":
            continue
        statement = _parsed(group)
        source = _source(config, statement)
        if _name(source) in discarded:
            store.withdraw(group.checksum)
            _record_rejection(store, group, _Known(source, statement), MISSING_STATEMENT)
            _scan_covered(store, config, _scanned(group), group.checksum)
            decided[group.checksum] = Outcome(0, group.checksum, "rejected", MISSING_STATEMENT)


def _attributed(config: Config, group: _Group) -> str | None:
    """The one source a file belongs to, or None: a file that does not parse, whose
    identity is not configured (or is configured twice), or that holds statements of
    several. An investment statement belongs to no source, so a file holding one is
    attributed to none, whatever cash statements it also holds."""
    if group.refused is None:
        identities: list[ofx.Identity | None] = [_parsed(group).identity]
    elif group.refused.reason == ofx.MULTIPLE and not group.refused.investment:
        identities = [item.identity for item in group.refused.scanned]
    else:
        return None
    names: set[str] = set()
    for identity in identities:
        matches = [s for s in config.sources if identity is not None and s.matches(identity)]
        if len(matches) != 1:
            return None
        names.add(_name(matches[0]))
    return names.pop() if len(names) == 1 else None


# --- one file -------------------------------------------------------------------------


def _judge(store: Store, config: Config, coa: CoaContract, group: _Group) -> Outcome:
    scanned = _scanned(group)
    conflict = _scan(store, config, scanned, group.checksum)
    known = _Known()
    try:
        _merged(group)
        if group.refused is not None:
            raise _Reject(group.refused.reason)
        admitted, lines, rechecks = _statement(store, config, coa, group, known, conflict)
    except _Reject as exc:
        _record_rejection(store, group, known, exc.reason)
        _scan_covered(store, config, scanned, group.checksum)
        detail = exc.detail or _detail(group, exc.reason)
        return Outcome(0, group.checksum, "rejected", exc.reason, detail)
    store.admit(admitted, lines)
    for checksum, recorded in rechecks:
        store.recheck(checksum, recorded)
    return Outcome(0, group.checksum, "admitted")


def _parsed(group: _Group) -> ofx.Statement:
    assert group.parsed is not None  # noqa: S101 - set unless the file was refused
    return group.parsed


def _scanned(group: _Group) -> tuple[ofx.Scanned, ...]:
    """What the file yields for the hold scan, whether or not it parses."""
    return group.refused.scanned if group.refused else (ofx.scan(_parsed(group)),)


@dataclass
class _Known:
    """What was established about the file before it was rejected; it is recorded too."""

    source: Source | None = None
    statement: ofx.Statement | None = None


def _merged(group: _Group) -> None:
    """Copies of one file that came with different producers or originals are all
    rejected: which one is right cannot be told (section 5)."""
    if len({c.producer for c in group.copies}) > 1:
        raise _Reject(ONE_FILE_TWO_PRODUCERS)
    if len({c.original for c in group.copies}) > 1:
        raise _Reject(ONE_FILE_TWO_ORIGINALS)


def _detail(group: _Group, reason: str) -> str | None:
    if reason in (ONE_FILE_TWO_PRODUCERS, ONE_FILE_TWO_ORIGINALS):
        positions = ", ".join(str(c.position) for c in group.copies)
        return f"files {positions} are one file"
    return None


def _record_rejection(store: Store, group: _Group, known: _Known, reason: str) -> None:
    first = group.copies[0]
    disagree = reason in (ONE_FILE_TWO_PRODUCERS, ONE_FILE_TWO_ORIGINALS)
    statement = known.statement
    start = statement.start.day if statement and statement.start else None
    end = statement.end.day if statement and statement.end else None
    store.reject(
        group.checksum,
        reason,
        source=None if known.source is None else _name(known.source),
        producer=None if disagree else first.producer,
        original=None if disagree else first.original,
        identity=None if statement is None else statement.identity.text(),
        currency=None if statement is None else statement.curdef,
        period=(start, end),
    )


# --- the scan -------------------------------------------------------------------------


def _scan(
    store: Store, config: Config, scanned: tuple[ofx.Scanned, ...], checksum: str
) -> bool:
    """Record the holds this file raises, whatever else rejects it; whether one of its
    closing balances conflicts with an admitted one of the same date. (A rejected file
    is compared with those of other dates too, by :func:`_scan_covered`.)

    However many statements the file holds, staging is read a bounded number of times:
    the sources of the admitted identities once, and the admitted statements of each
    source an identity of the file belongs to once; and each hold is written once. So
    what the scan costs grows with the file, never with the file times the history."""
    holds: dict[tuple[str, str | None, str | None], None] = {}  # kind, identity, other
    admitted: dict[str, set[str]] | None = None  # read at the first closing balance
    sources: dict[str, list[str]] = {}  # of each identity, by its text
    closings: dict[str, dict[tuple[datetime.date, str], list[staging.StatementRow]]] = {}
    for item in scanned:
        identity = None if item.identity is None else item.identity.text()
        if item.markers:
            holds[("cash_correction", identity, None)] = None
        if item.identity is None or identity is None or not item.closings:
            continue
        if identity not in sources:
            if admitted is None:
                admitted = store.admitted_identities()
            sources[identity] = _sources_of(config, item.identity, admitted)
        for source in sources[identity]:
            if source not in closings:
                closings[source] = _by_closing(store.admitted(source))
            for closing in item.closings:
                for row in closings[source].get((closing.day, closing.currency), ()):
                    if row.closing_balance != closing.amount:
                        holds[("balance_conflict", identity, row.checksum)] = None
    for kind, identity, other in holds:
        store.hold(kind, checksum, identity, None if other is None else (checksum, other))
    return any(kind == "balance_conflict" for kind, _, _ in holds)


def _sources_of(
    config: Config, identity: ofx.Identity, admitted: dict[str, set[str]]
) -> list[str]:
    """The sources an identity could belong to: those the configuration maps it to, and
    those statements with it were admitted for (so a source no longer configured is
    still held)."""
    found = {_name(s) for s in config.sources if s.matches(identity)}
    found.update(admitted.get(identity.text(), ()))
    return sorted(found)


def _by_closing(
    rows: list[staging.StatementRow],
) -> dict[tuple[datetime.date, str], list[staging.StatementRow]]:
    """Admitted statements by the day and the currency of their closing balance (those
    with one), for a scanned closing balance to find those dated on its day."""
    found: dict[tuple[datetime.date, str], list[staging.StatementRow]] = {}
    for row in rows:
        if row.closing_balance_date is not None and row.balance_currency is not None:
            found.setdefault((row.closing_balance_date, row.balance_currency), []).append(row)
    return found


def _scan_covered(
    store: Store, config: Config, scanned: tuple[ofx.Scanned, ...], checksum: str
) -> None:
    """The rest of the scan of a rejected file: each of its end-of-day closing balances
    against the admitted ones dated on other days, where admitted statements alone cover
    every day between them, by the pair rule (section 5, *Conflicting balances*). Not for
    a periodless source, whose chained days are inferred.

    As :func:`_scan`, it reads staging a bounded number of times however many statements
    the file holds, makes one view of a source per currency its balances are in, and
    writes each hold once."""
    holds: dict[tuple[str, str], None] = {}  # identity, the other statement
    admitted: dict[str, set[str]] | None = None
    sources: dict[str, list[str]] = {}  # of each identity, by its text
    views: dict[str, dict[str, _View]] = {}  # of each source, by currency
    for item in scanned:
        if item.identity is None or not item.closings:
            continue
        identity = item.identity.text()
        if identity not in sources:
            if admitted is None:
                admitted = store.admitted_identities()
            sources[identity] = _sources_of(config, item.identity, admitted)
        for source in sources[identity]:
            if source not in views:
                rows = store.admitted(source)
                chained = any(row.periodless for row in rows)
                parts = [] if chained else _parts(rows, store.staged_lines(source))
                views[source] = _views(parts)
            for closing in item.closings:
                view = views[source].get(closing.currency)
                if view is None:
                    continue
                other = view.contradicting(closing.day, closing.amount)
                if other is not None:
                    holds[(identity, other.checksum)] = None
    for identity, other_checksum in holds:
        store.hold("balance_conflict", checksum, identity, (checksum, other_checksum))


# --- the chain ------------------------------------------------------------------------


@dataclass(frozen=True)
class _Part:
    """A statement as the chain sees it: an admitted one, or the one being judged."""

    checksum: str
    first: datetime.date  # the first and the last day it covers
    last: datetime.date
    carries: frozenset[str]  # the currencies it covers those days in
    currency: str | None  # of its balances with a usable date
    closing: int | None  # integer cents
    day: datetime.date | None  # the closing balance's
    lines: Sequence[tuple[datetime.date, str, int]]  # day, currency, cents


def _parts(
    rows: list[staging.StatementRow],
    lines: dict[str, list[tuple[datetime.date, str, int]]],
) -> list[_Part]:
    """The admitted statements of ``rows`` as the chain sees them, in the same order."""
    parts = []
    for row in rows:
        first, last = row.coverage_start, row.coverage_end
        assert first is not None  # noqa: S101 - every admitted statement covers days
        assert last is not None  # noqa: S101
        parts.append(
            _Part(
                row.checksum,
                first,
                last,
                frozenset(c for c in (row.statement_currency, row.balance_currency) if c),
                row.balance_currency,
                row.closing_balance,
                row.closing_balance_date,
                lines.get(row.checksum, []),
            )
        )
    return parts


class _View:
    """One currency of one source: the days the statements carrying it cover, their
    lines in it (a statement that only observes it contributes neither), and the dated
    closing balances in it, in date order.

    Days are counted as ordinals, so the day after the last of the calendar is a number
    like any other. Sums are Python integers, which do not overflow."""

    def __init__(self, parts: Sequence[_Part], currency: str) -> None:
        carrying = [p for p in parts if currency in p.carries]
        runs: list[tuple[int, int]] = []  # maximal runs of covered days
        for first, last in sorted((p.first.toordinal(), p.last.toordinal()) for p in carrying):
            if runs and first <= runs[-1][1] + 1:
                runs[-1] = (runs[-1][0], max(runs[-1][1], last))
            else:
                runs.append((first, last))
        self._runs = runs
        lines = sorted(
            (day.toordinal(), amount)
            for p in carrying
            for day, in_currency, amount in p.lines
            if in_currency == currency
        )
        self._days = [day for day, _ in lines]
        self._sums = list(itertools.accumulate((a for _, a in lines), initial=0))
        # (day, closing balance, statement), for every statement that states one dated
        self.stated = sorted(
            (
                (p.day.toordinal(), p.closing, p)
                for p in carrying
                if p.currency == currency and p.closing is not None and p.day is not None
            ),
            key=lambda s: (s[0], s[2].checksum),
        )
        self._stated_days = [day for day, _, _ in self.stated]
        # Those whose statement covers the day it dates them: only these anchor a check
        # (one dated after its statement's period never does).
        self._anchors = [s for s in self.stated if s[0] <= s[2].last.toordinal()]
        self._anchor_days = [day for day, _, _ in self._anchors]

    def anchor(self, first: datetime.date) -> tuple[int, int, _Part] | None:
        """The latest balance that can open a check of a statement starting ``first``."""
        found = bisect_left(self._anchor_days, first.toordinal())
        return self._anchors[found - 1] if found else None

    def covered(self, after: int, through: int) -> bool:
        """Whether every day after ``after`` through ``through`` is covered."""
        if after >= through:
            return True
        at = bisect_right(self._runs, after + 1, key=lambda run: run[0]) - 1
        return at >= 0 and through <= self._runs[at][1]

    def total(self, after: int, through: int) -> int:
        """The sum of the lines dated after ``after`` through ``through``."""
        low = bisect_left(self._days, after + 1)
        return self._sums[bisect_right(self._days, through)] - self._sums[low]

    def agree(self, earlier: tuple[int, int], later: tuple[int, int]) -> bool:
        """Whether two balances, each (day, amount), differ by the lines between them."""
        return later[1] - earlier[1] == self.total(earlier[0], later[0])

    def disagreeing(self) -> list[tuple[_Part, _Part]]:
        """The pairs of neighbouring balances that are covered between and do not agree.

        Neighbours are enough: two balances further apart are covered between only if
        every neighbouring pair between them is, and agree if all of those do."""
        return [
            (one[2], other[2])
            for one, other in itertools.pairwise(self.stated)
            if self.covered(one[0], other[0]) and not self.agree(one[:2], other[:2])
        ]

    def contradicting(self, day: datetime.date, amount: int) -> _Part | None:
        """The statement whose balance, covered between, a balance of ``amount`` on
        ``day`` does not agree with; None if there is none.

        Only the nearest balance on either side is compared, the earlier first: the
        admitted ones agree among themselves. Balances of the same day are the same-date
        comparison's."""
        at = day.toordinal()
        found = bisect_left(self._stated_days, at)
        later = self.stated[found] if found < len(self.stated) else None
        if later is not None and later[0] == at:
            return None
        if found:
            earlier = self.stated[found - 1]
            if self.covered(earlier[0], at):
                return None if self.agree(earlier[:2], (at, amount)) else earlier[2]
        if later is not None and self.covered(at, later[0]):
            return None if self.agree((at, amount), later[:2]) else later[2]
        return None


def _views(parts: Sequence[_Part]) -> dict[str, _View]:
    """One view for each currency a balance of ``parts`` is in."""
    return {c: _View(parts, c) for c in sorted({p.currency for p in parts if p.currency})}


def _check(part: _Part, views: dict[str, _View]) -> BalanceCheck | None:
    """The balance check by chaining (section 5) as it runs now: its record, or None if
    it fails.

    The opening balance is the latest end-of-day closing balance in the statement's
    balance currency, of a statement that covers its own as-of day, dated before this
    one's period; every day after it through this balance's date must be covered, and
    the lines on those days must sum to closing minus opening."""
    if part.closing is None:
        return BalanceCheck("not_possible", "no_closing_balance")
    if part.day is None or part.currency is None:
        return BalanceCheck("not_possible", "undated_balance")
    view = views[part.currency]
    found = view.anchor(part.first)
    if found is None:
        return BalanceCheck("not_possible", "no_predecessor")
    day, opening, anchor = found
    through = part.day.toordinal()
    if not view.covered(day, through):
        return BalanceCheck("not_possible", "uncovered_day")
    if not view.agree((day, opening), (through, part.closing)):
        return None
    return BalanceCheck("passed", None, anchor.checksum, opening)


def _anchor_of(part: _Part, views: dict[str, _View]) -> _Part:
    """The statement whose balance opens the check of ``part``, one :func:`_check` ran
    to its sum (and found failing)."""
    assert part.currency is not None  # noqa: S101 - a check run to its sum has one
    found = views[part.currency].anchor(part.first)
    assert found is not None  # noqa: S101 - and an anchor
    return found[2]


# --- the statement --------------------------------------------------------------------


def _name(source: Source) -> str:
    return _SEPARATOR.join(source.account)


def _statement(
    store: Store,
    config: Config,
    coa: CoaContract,
    group: _Group,
    known: _Known,
    conflict: bool,
) -> tuple[AdmittedStatement, list[StagedLine], list[tuple[str, BalanceCheck]]]:
    """The statement to stage, its lines, and the records of the admitted statements it
    changes; or :class:`_Reject`."""
    statement = _parsed(group)
    known.statement = statement
    source = _source(config, statement)
    known.source = source
    name = _name(source)
    handed = group.copies[0]

    if (
        handed.original is not None
        and statement.curdef is not None
        and store.original_admitted(name, statement.curdef, handed.original)
    ):
        raise _Reject(SAME_ORIGINAL)
    if any(line.has_marker for line in statement.lines):
        raise _Reject(CORRECTION)
    _content(statement)
    _ledger(coa, source, statement)
    start, end, cutoff = _period(statement)
    _lines_inside(statement, start, cutoff)
    if source.ids == "bank":
        _bank_ids(statement)
    if source.periodless:
        _periodless_shape(source, statement, start, end)

    # Judged before the chain: a statement with a conflicting balance would mostly
    # share a covered day with the admitted one, or not come after it, and its reason
    # could then never be given.
    if conflict:
        raise _Reject(CONFLICTING_BALANCE)
    admitted = store.admitted(name)
    rechecks: list[tuple[str, BalanceCheck]] = []
    if source.periodless:
        covers_from, recorded = _periodless_link(
            store, group.checksum, source, statement, admitted, start
        )
    else:
        _overlap(admitted, start, cutoff)
        _new_keys(store, group.checksum, source, statement)
        _missing(statement, admitted, start)
        covers_from = start
        recorded, rechecks = _chain(
            store, group.checksum, name, statement, admitted, (start, cutoff)
        )
    balance = _closing(statement)
    row = AdmittedStatement(
        checksum=group.checksum,
        source=name,
        producer=handed.producer,
        original=handed.original,
        period_start=start,
        period_end=end,
        periodless=source.periodless,
        coverage_start=covers_from,
        closing_balance=None if balance is None else balance.amount,
        balance_currency=next(iter(_dated_currencies(statement)), None),
        closing_balance_date=_balance_day(balance),
        identity=statement.identity.text(),
        currency=statement.curdef or "",
        recorded=recorded,
    )
    return row, _staged(group.checksum, source, statement), rechecks


def _source(config: Config, statement: ofx.Statement) -> Source:
    identity = statement.identity
    if statement.kind == "card" and identity.org is None and identity.fid is None:
        raise _Reject(CARD_ISSUER)
    matches = [s for s in config.sources if s.matches(identity)]
    if not matches:
        raise _Reject(IDENTITY_UNCONFIGURED)
    if len(matches) > 1:
        raise _Reject(IDENTITY_AMBIGUOUS)
    return matches[0]


def _stated_currencies(statement: ofx.Statement) -> set[str]:
    """The currencies of the balances the statement states. A balance whose amount is
    empty or absent is no balance (section 4.6 rule 2): its currency is none of them."""
    return {
        b.currency
        for b in statement.balances
        if b.currency is not None and b.amount_state != "missing"
    }


def _dated_currencies(statement: ofx.Statement) -> set[str]:
    """The currencies of the stated balances with a usable date. Staging records this
    as the statement's ``balance_currency``: an undated balance anchors nothing, and so
    carries nothing (section 5, *Overlap is judged per currency*), and a balance whose
    amount is empty dates nothing (section 4.6 rule 2), so it carries nothing either."""
    return {
        b.currency for b in statement.balances if b.currency is not None and b.day is not None
    }


def _carried(statement: ofx.Statement) -> set[str]:
    """The currencies the statement carries: its ``CURDEF`` and the currency of every
    balance it states with a usable date (section 5); an undated balance carries
    nothing. Counted as :func:`_carries` counts an admitted statement's."""
    carried = _dated_currencies(statement)
    if statement.curdef:
        carried.add(statement.curdef)
    return carried


def _carries(row: staging.StatementRow, currency: str) -> bool:
    """Whether an admitted statement carries ``currency``: its ``CURDEF``, or the
    currency of a balance it states with a usable date (its ``balance_currency``, which
    is recorded only for one)."""
    return currency in (row.statement_currency, row.balance_currency)


def _content(statement: ofx.Statement) -> None:
    """What the statement states about itself: balances, lines, amounts, currencies."""
    if len(_stated_currencies(statement)) > 1:
        raise _Reject(MIXED_CURRENCIES)
    if any(b.amount_state == "invalid" for b in statement.balances):
        raise _Reject(ofx.NOT_OFX)
    for line in statement.lines:
        if (
            line.posted is None
            or line.amount_state in ("missing", "invalid")
            or not line.currency
        ):
            raise _Reject(LINE_INCOMPLETE)
    if statement.curdef is None:
        raise _Reject(NO_CURDEF)
    states = {line.amount_state for line in statement.lines}
    states |= {b.amount_state for b in statement.balances}
    if "fraction" in states:
        raise _Reject(NOT_WHOLE_CENTS)
    if "range" in states:
        raise _Reject(AMOUNT_RANGE)


def _used_currencies(statement: ofx.Statement) -> set[str]:
    used = {line.currency for line in statement.lines if line.currency}
    used |= _stated_currencies(statement)
    if statement.curdef:
        used.add(statement.curdef)
    return used


def _ledger(coa: CoaContract, source: Source, statement: ofx.Statement) -> None:
    """The ledger account is open and declares the currencies; so does the source.

    The account's ``open`` directive must name each currency (section 5): one that
    names none allows any currency in Beancount, but declares none, so a source account
    opened without currencies rejects every statement, as apply would refuse its lines
    (section 10.3 step 3)."""
    account = next((a for a in coa.accounts if a.path == source.account), None)
    if account is None or not _open(account, statement):
        raise _Reject(ACCOUNT_NOT_OPEN)
    used = _used_currencies(statement)
    if not account.currencies or not used <= set(account.currencies):
        raise _Reject(CURRENCY_NOT_OPENED)
    if not used <= set(source.currencies):
        raise _Reject(CURRENCY_NOT_CONFIGURED)


def _open(account: CoaAccount, statement: ofx.Statement) -> bool:
    """Open on every day the statement writes to: each line's day and its closing
    balance's as-of day (a balance assertion before the ``open`` would not load); days
    of its period with neither may precede the ``open``. Not closed before the last
    day it uses, its period end included."""
    used = [line.posted for line in statement.lines if line.posted is not None]
    closing = _balance_day(_closing(statement))
    if closing is not None:
        used.append(closing)
    if used and min(used) < account.open:
        return False
    if statement.end is not None and statement.end.day is not None:
        used.append(statement.end.day)
    return account.close is None or not used or account.close >= max(used)


def _closing(statement: ofx.Statement) -> ofx.Balance | None:
    """The closing balance, if the statement states one: ``LEDGERBAL`` with an amount."""
    balance = statement.ledger_balance
    return balance if balance is not None and balance.amount_state == "ok" else None


def _balance_day(balance: ofx.Balance | None) -> datetime.date | None:
    return None if balance is None else balance.day


def _period(statement: ofx.Statement) -> tuple[datetime.date, datetime.date, datetime.date]:
    """The period's first and last day, and the last day the statement covers (the
    earlier of its end and its closing balance's date; the balance may be dated later,
    and the days after the period are then covered by this statement no more)."""
    first, last = statement.start, statement.end
    if first is None or first.day is None or last is None or last.day is None:
        raise _Reject(PERIOD_MISSING)
    # Every stated balance's DTASOF is checked for a time of day (section 4.6 rule 9), not
    # the closing balance's only: an available balance or a BALLIST entry dated during a
    # day would otherwise carry its currency over the whole day (`_carried`). It is
    # checked even where the balance's amount is empty, though it then dates nothing
    # (section 4.6 rule 2).
    if (
        first.time not in (None, "000000")
        or last.time not in _END_OF_DAY
        or any(
            b.asof is not None and b.asof.day is not None and b.asof.time not in _END_OF_DAY
            for b in statement.balances
        )
    ):
        raise _Reject(INTRADAY)
    if last.day < first.day:
        raise _Reject(PERIOD_REVERSED)
    day = _balance_day(_closing(statement))
    if day is not None and day < first.day:
        raise _Reject(BALANCE_BEFORE_PERIOD)
    return first.day, last.day, last.day if day is None else min(day, last.day)


def _lines_inside(
    statement: ofx.Statement, start: datetime.date, cutoff: datetime.date
) -> None:
    posted = [line.posted for line in statement.lines if line.posted is not None]
    if any(day > cutoff for day in posted):
        raise _Reject(LINE_AFTER_CUTOFF)
    if any(day < start for day in posted):
        raise _Reject(LINE_BEFORE_PERIOD)


def _bank_ids(statement: ofx.Statement) -> None:
    ids = [line.fitid for line in statement.lines]
    if any(i is None for i in ids):
        raise _Reject(BANK_ID_MISSING)
    if len(set(ids)) != len(ids):
        raise _Reject(BANK_ID_DUPLICATE)


def _overlap(
    admitted: list[staging.StatementRow], start: datetime.date, cutoff: datetime.date
) -> None:
    """D1: a covered day shared with an admitted statement rejects (fail closed)."""
    for row in admitted:
        first, last = row.coverage_start, row.coverage_end
        if first is not None and last is not None and first <= cutoff and start <= last:
            raise _Reject(OVERLAP)


def _new_keys(store: Store, checksum: str, source: Source, statement: ofx.Statement) -> None:
    """D1: a line key already staged rejects (fail closed).

    Every key the statement would stage is looked for, a bank ID and a ``(checksum,
    ordinal)`` alike: both kinds share the source's keys, so a source whose ``ids``
    changed can meet a staged key of the other kind (a bank ID written as another
    file's checksum and ordinal). That is one file's rejection, never a failed write."""
    keys = [
        _key(checksum, source, ordinal, line) for ordinal, line in enumerate(statement.lines)
    ]
    if store.staged_keys(_name(source), keys):
        raise _Reject(BANK_ID_STAGED if source.ids == "bank" else LINE_KEY_STAGED)


def _missing(
    statement: ofx.Statement, admitted: list[staging.StatementRow], start: datetime.date
) -> None:
    """A missing statement (section 5): in each currency the statement carries, a day
    nothing covers between the latest earlier day admitted statements of the source
    cover in it and the first day this one covers. No admitted statement shares a day
    with this one by now (D1)."""
    for currency in _carried(statement):
        earlier = [
            r.coverage_end
            for r in admitted
            if r.coverage_end is not None and r.coverage_end < start and _carries(r, currency)
        ]
        if earlier and start - max(earlier) > _DAY:
            raise _Reject(MISSING_STATEMENT)


def _chain(
    store: Store,
    checksum: str,
    name: str,
    statement: ofx.Statement,
    admitted: list[staging.StatementRow],
    covers: tuple[datetime.date, datetime.date],
) -> tuple[BalanceCheck, list[tuple[str, BalanceCheck]]]:
    """The balance check, the pair rule and the rechecks (section 5) of a statement of a
    source that is not periodless: its record, and the changed records of the admitted
    statements. Raises :class:`_Reject`, having recorded the holds of the pair rule."""
    balance = _closing(statement)
    new = _Part(
        checksum,
        *covers,
        frozenset(_carried(statement)),
        next(iter(_dated_currencies(statement)), None),
        None if balance is None else balance.amount,
        _balance_day(balance),
        [
            (line.posted, line.currency, line.amount)
            for line in statement.lines
            if line.posted is not None and line.currency and line.amount is not None
        ],
    )
    old = _parts(admitted, store.staged_lines(name))
    views = _views([*old, new])

    # The statement's own check first: its failure is a rejection without a hold, since
    # a missing or omitted line is the likely cause, and nothing else is evaluated.
    recorded = _check(new, views)
    if recorded is None:
        raise _Reject(NOT_RECONCILED)
    # Every pair, with this statement's coverage tentatively in. A recheck that fails is
    # such a pair, its anchor's balance and its own.
    failed = {
        (one.checksum, other.checksum): None
        for view in views.values()
        for one, other in view.disagreeing()
    }
    if failed:
        # Each admitted statement whose recheck now fails is named as well, with its
        # anchor: that pair need not be a neighbouring one, since a balance dated after
        # its statement's period lies between them and anchors nothing.
        for part in old:
            if _check(part, views) is None:
                failed[(_anchor_of(part, views).checksum, part.checksum)] = None
        identity = statement.identity.text()
        for pair in failed:
            store.hold("balance_conflict", checksum, identity, pair)
        named = sorted({c for pair in failed for c in pair} - {checksum})
        noun = "statement" if len(named) == 1 else "statements"
        raise _Reject(DOES_NOT_RECONCILE, f"{noun} {', '.join(named)}")
    rechecks = []
    for row, part in zip(admitted, old, strict=True):  # in date order
        again = _check(part, views)
        assert again is not None  # noqa: S101 - its pair is among those that agree
        if again != row.recorded:
            rechecks.append((row.checksum, again))
    return recorded, rechecks


def _periodless_shape(
    source: Source, statement: ofx.Statement, start: datetime.date, end: datetime.date
) -> None:
    """What every statement of a periodless source must be (sections 4.6 rule 3 and 5):
    one currency, an end-of-day closing balance, ``DTEND`` equal to its ``DTASOF``, and
    ``DTSTART`` the earliest line's date, or without lines that same date. A time of day
    is refused before this, and so is a line in a currency the source does not list."""
    if len(source.currencies) != 1:
        raise _Reject(PERIODLESS_CURRENCIES)
    day = _balance_day(_closing(statement))
    if day is None:
        raise _Reject(PERIODLESS_NO_BALANCE)
    first = min((line.posted for line in statement.lines if line.posted), default=end)
    if day != end or start != first:
        raise _Reject(PERIODLESS_DATES)


def _periodless_link(
    store: Store,
    checksum: str,
    source: Source,
    statement: ofx.Statement,
    admitted: list[staging.StatementRow],
    start: datetime.date,
) -> tuple[datetime.date, BalanceCheck]:
    """Chain a periodless statement onto its source's latest (section 5, *A periodless
    source*): the first day it covers, and its record. The source's first statement
    covers its own period and has no predecessor. A failure raises no hold: a missing
    statement is the likely cause."""
    balance = _closing(statement)
    assert balance is not None  # noqa: S101 - checked by _periodless_shape
    closes = balance.day
    assert closes is not None  # noqa: S101
    assert balance.amount is not None  # noqa: S101
    if not admitted:
        _new_keys(store, checksum, source, statement)
        return start, BalanceCheck("not_possible", "no_predecessor")
    previous = max(admitted, key=lambda r: r.closing_balance_date or datetime.date.min)
    after, opening = previous.closing_balance_date, previous.closing_balance
    assert after is not None  # noqa: S101 - every periodless statement has a dated balance
    assert opening is not None  # noqa: S101
    if previous.balance_currency != balance.currency:
        raise _Reject(PERIODLESS_OTHER_CURRENCY)
    if closes <= after:
        raise _Reject(PERIODLESS_ORDER)
    if any(line.posted is not None and line.posted <= after for line in statement.lines):
        raise _Reject(PERIODLESS_EARLY_LINE)
    _new_keys(store, checksum, source, statement)
    if opening + sum(line.amount or 0 for line in statement.lines) != balance.amount:
        raise _Reject(PERIODLESS_UNLINKED)
    return after + _DAY, BalanceCheck("passed", None, previous.checksum, opening)


def _key(checksum: str, source: Source, ordinal: int, line: ofx.Line) -> str:
    """A line's key: its bank ID, or ``(checksum, ordinal)`` written ``checksum:ordinal``."""
    if source.ids == "bank":
        assert line.fitid is not None  # noqa: S101 - checked by _bank_ids
        return line.fitid
    return f"{checksum}:{ordinal}"


def _staged(checksum: str, source: Source, statement: ofx.Statement) -> list[StagedLine]:
    """The lines to stage, under their keys (:func:`_key`)."""
    lines = []
    for ordinal, line in enumerate(statement.lines):
        assert line.posted is not None  # noqa: S101 - checked by _content
        assert line.amount is not None  # noqa: S101
        lines.append(
            StagedLine(
                _key(checksum, source, ordinal, line),
                line.posted,
                line.amount,
                line.currency or "",
                line.name,
                line.memo,
            )
        )
    return lines
