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
holds they raise are recorded (section 5, "One statement per file").

What this milestone builds, and what it deliberately rejects instead (decisions D1 and
D3 of #160, split of #30):

* every reason of section 5 that needs one statement, the configuration and the ledger;
* the balance check by chaining, with its record (``passed`` and its anchor, or
  ``not_possible`` and the first reason that applies);
* **D1:** a statement that shares a covered day with an admitted statement of its source
  is rejected ("overlaps an admitted statement"), and so is one repeating a staged
  bank ID, or one whose ``(checksum, ordinal)`` key a source with changed ``ids``
  staged as a bank ID ("line key already staged") — all fail closed and are checked
  again on the next handover;
* a statement whose covered days end before the latest an admitted statement of its
  source covers in a currency it carries, a statement whose closing balance is dated
  after its period end, and a statement of a ``periodless`` source, are rejected; there
  is no retry within a call. Later work lifts these. So no statement is admitted with
  a balance check recorded ``not_possible``/``uncovered_day``: an uncovered day fails
  closed ("previous statement not admitted").

A reason is fixed text. It never holds a memo, a name, an account or institution ID,
an amount or a path, so it can be recorded and shown as it is.

Pipeline module: must never import `beancount` or `gnucash`; the ledger reaches it as
the ``coa`` contract.
"""

from __future__ import annotations

import datetime
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from autobook import staging
from autobook.config import Config, Source
from autobook.contracts import CoaAccount, CoaContract
from autobook.pipeline import statement_source as ofx
from autobook.staging import AdmittedStatement, StagedLine, Store

__all__ = ["Handed", "Outcome", "admit_statements"]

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
BALANCE_AFTER_PERIOD: Final = "closing balance after period end not supported yet"
LINE_AFTER_CUTOFF: Final = "line dated after the period end or the closing balance"
LINE_BEFORE_PERIOD: Final = "line dated before the period starts"
BANK_ID_MISSING: Final = "bank ID missing"
BANK_ID_DUPLICATE: Final = "duplicate bank ID in the statement"
PERIODLESS: Final = "periodless sources not supported yet"
OVERLAP: Final = "overlaps an admitted statement"
BANK_ID_STAGED: Final = "bank ID already staged"
LINE_KEY_STAGED: Final = "line key already staged"
EARLIER: Final = "earlier than an admitted statement"
CONFLICTING_BALANCE: Final = "conflicting closing balance"
MISSING_STATEMENT: Final = "previous statement not admitted"
NOT_RECONCILED: Final = "lines do not reconcile with the previous statement's closing balance"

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
    detail: str | None = None  # positions only, never a path or a value


class _Reject(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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
    """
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

    for group in sorted(todo, key=_order):
        decided[group.checksum] = _judge(store, config, coa, group)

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


# --- one file -------------------------------------------------------------------------


def _judge(store: Store, config: Config, coa: CoaContract, group: _Group) -> Outcome:
    scanned = group.refused.scanned if group.refused else (ofx.scan(_parsed(group)),)
    conflict = _scan(store, config, scanned, group.checksum)
    known = _Known()
    try:
        _merged(group)
        if group.refused is not None:
            raise _Reject(group.refused.reason)
        admitted, lines = _statement(store, config, coa, group, known, conflict)
    except _Reject as exc:
        _record_rejection(store, group, known, exc.reason)
        return Outcome(0, group.checksum, "rejected", exc.reason, _detail(group, exc.reason))
    store.admit(admitted, lines)
    return Outcome(0, group.checksum, "admitted")


def _parsed(group: _Group) -> ofx.Statement:
    assert group.parsed is not None  # noqa: S101 - set unless the file was refused
    return group.parsed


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
    closing balances conflicts with an admitted one.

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
) -> tuple[AdmittedStatement, list[StagedLine]]:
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
        raise _Reject(PERIODLESS)

    # A conflicting closing balance is dated on a day the admitted statement covers,
    # and so always shares a covered day with it: judged before the overlap, or its
    # reason could never be given.
    if conflict:
        raise _Reject(CONFLICTING_BALANCE)
    admitted = store.admitted(name)
    _overlap(store, group.checksum, source, statement, admitted, start, cutoff)
    latest = _latest_covered(statement, admitted)
    if any(cutoff < day for day in latest.values()):
        raise _Reject(EARLIER)
    if any(start - day > _DAY for day in latest.values()):
        raise _Reject(MISSING_STATEMENT)

    check, reason, anchor, opening = _balance_check(store, name, statement, start, admitted)
    currency = statement.curdef or ""
    balance = _closing(statement)
    row = AdmittedStatement(
        checksum=group.checksum,
        source=name,
        producer=handed.producer,
        original=handed.original,
        period_start=start,
        period_end=end,
        opening_balance=opening,
        closing_balance=None if balance is None else balance.amount,
        balance_currency=next(iter(_dated_currencies(statement)), None),
        closing_balance_date=_balance_day(balance),
        identity=statement.identity.text(),
        currency=currency,
        check=check,
        check_reason=reason,
        anchor=anchor,
    )
    return row, _staged(group.checksum, source, statement)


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


def _latest_covered(
    statement: ofx.Statement, admitted: list[staging.StatementRow]
) -> dict[str, datetime.date]:
    """For each currency the statement carries, the latest day admitted statements of
    the source carrying it cover (a currency none of them carries is left out)."""
    latest: dict[str, datetime.date] = {}
    for currency in sorted(_carried(statement)):
        days = [
            r.coverage_end
            for r in admitted
            if r.coverage_end is not None and _carries(r, currency)
        ]
        if days:
            latest[currency] = max(days)
    return latest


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
    earlier of its end and its closing balance's date)."""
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
    if day is not None and day > last.day:
        # Its days after the period would be covered by no statement (section 5's
        # `uncovered_day`); until that is built, fail closed, checked on every handover.
        raise _Reject(BALANCE_AFTER_PERIOD)
    return first.day, last.day, last.day if day is None else day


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
    store: Store,
    checksum: str,
    source: Source,
    statement: ofx.Statement,
    admitted: list[staging.StatementRow],
    start: datetime.date,
    cutoff: datetime.date,
) -> None:
    """D1: a shared covered day, or a line key already staged, rejects (fail closed).

    Every key the statement would stage is looked for, a bank ID and a ``(checksum,
    ordinal)`` alike: both kinds share the source's keys, so a source whose ``ids``
    changed can meet a staged key of the other kind (a bank ID written as another
    file's checksum and ordinal). That is one file's rejection, never a failed write."""
    for row in admitted:
        first, last = row.coverage_start, row.coverage_end
        if first is not None and last is not None and first <= cutoff and start <= last:
            raise _Reject(OVERLAP)
    keys = [
        _key(checksum, source, ordinal, line) for ordinal, line in enumerate(statement.lines)
    ]
    if store.staged_keys(_name(source), keys):
        raise _Reject(BANK_ID_STAGED if source.ids == "bank" else LINE_KEY_STAGED)


def _covered(
    first: datetime.date, last: datetime.date, rows: list[staging.StatementRow]
) -> bool:
    """Whether every day from ``first`` to ``last`` is covered by one of ``rows``."""
    reached = first
    spans = sorted(
        (r.coverage_start, r.coverage_end)
        for r in rows
        if r.coverage_start is not None and r.coverage_end is not None
    )
    for begin, finish in spans:
        if begin > reached:
            break
        reached = max(reached, finish + _DAY)
    return reached > last


def _balance_check(
    store: Store,
    name: str,
    statement: ofx.Statement,
    start: datetime.date,
    admitted: list[staging.StatementRow],
) -> tuple[str, str | None, str | None, int | None]:
    """The balance check by chaining (section 5): ``(check, reason, anchor, opening)``.

    The opening balance is the latest end-of-day closing balance of an admitted
    statement of the source and balance currency that covers its own day and is dated
    before this statement's period; every day between must be covered; the lines over
    the interval must sum to closing minus opening, or the statement is rejected. An
    uncovered day of the interval rejects it too ("previous statement not admitted"):
    this milestone never admits a statement with the check ``uncovered_day``.
    """
    balance = _closing(statement)
    if balance is None:
        return "not_possible", "no_closing_balance", None, None
    day = _balance_day(balance)
    if day is None or balance.amount is None:
        return "not_possible", "undated_balance", None, None
    currency = balance.currency or ""
    anchors = [
        r
        for r in admitted
        if r.balance_currency == currency
        and r.closing_balance is not None
        and r.closing_balance_date is not None
        and r.coverage_end is not None
        and r.closing_balance_date <= r.coverage_end
        and r.closing_balance_date < start
    ]
    if not anchors:
        return "not_possible", "no_predecessor", None, None
    anchor = max(anchors, key=lambda r: r.closing_balance_date or datetime.date.min)
    assert anchor.closing_balance_date is not None  # noqa: S101 - filtered above
    assert anchor.closing_balance is not None  # noqa: S101
    carrying = [r for r in admitted if _carries(r, currency)]
    first = anchor.closing_balance_date + _DAY
    if not _covered(first, start - _DAY, carrying):
        # The gap rule above leaves no such day in a currency this statement carries;
        # should one remain, it fails closed rather than admit an unchecked statement.
        raise _Reject(MISSING_STATEMENT)
    own = sum(line.amount or 0 for line in statement.lines if line.currency == currency)
    between = store.staged_sum(name, currency, first, start - _DAY) if first < start else 0
    if anchor.closing_balance + between + own != balance.amount:
        raise _Reject(NOT_RECONCILED)
    return "passed", None, anchor.checksum, anchor.closing_balance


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
