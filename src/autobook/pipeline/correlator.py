"""Correlator — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` and proposal 0005
sections 7 (transfers and multi-currency sources), 8.2 (the search) and 11.3 (bookmarks).

What is built: the ``match_existing`` search (:func:`match_existing`), which tells for
each staged line whether the ledger already holds it and writes nothing; the reads by the
same predicate that return the entries themselves, which ``review-file`` shows
(:func:`find_shown`) and ``decide`` judges against (:func:`found_entries`,
:func:`taken`, :func:`resolved_entries`); the pairing
of the transfers that have neither side booked (:func:`correlate_transfers`), whose one
write is staging's ``transfers_pending``; and the amount-independent screen of the creates
against the entries Autobook has booked (:func:`screen_creates`, with the windows it needs
from :func:`screen_windows`), which writes nothing. ``autobook propose`` runs all three
(:mod:`autobook.pipeline.disposition`).

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final, Literal

from autobook import contracts
from autobook.contracts import (
    PROPOSAL_ID,
    BalanceQuery,
    Bookmark,
    Candidate,
    CoaContract,
    ExistingContract,
    ExistingEntry,
    ExistingRequest,
    ExistingSearch,
    Occurrence,
    ScreenWindow,
    SettlementWindow,
)
from autobook.staging import Reservation, Store

__all__ = [
    "Found",
    "Line",
    "MatchResult",
    "PairResult",
    "ScreenFinding",
    "ScreenedAccount",
    "ScreenedRow",
    "Searched",
    "Shown",
    "TransferRow",
    "correlate_transfers",
    "find_shown",
    "found_entries",
    "free_entries",
    "ledger_request",
    "match_existing",
    "resolved_entries",
    "screen_creates",
    "screen_windows",
    "search_of",
    "taken",
    "tells_of_entry",
]

_WINDOW: Final = datetime.timedelta(days=5)  # either side of a line's post date
_LINE_CENTS: Final = range(-(2**63), 2**63)  # what admission accepts and staging can store

# Queue reasons: fixed text, never a memo, name, account or amount.
_AMBIGUOUS: Final = "ambiguous match"
_NOT_CONFIGURED: Final = "the source account is not configured"
_MULTI_CURRENCY_SOURCE: Final = "the source account has more than one currency"
_DUPLICATE_ID: Final = "the entry's autobook-id is on more than one entry"
_UNVERIFIED: Final = "the entry is claimed by an unverified row"
_MULTI_CURRENCY_ENTRY: Final = "the entry moves more than one currency"
_TRADE: Final = "the entry is trade evidence"
_AMBIGUOUS_TRANSFER: Final = "ambiguous transfer"
_AMOUNTS_DISAGREE: Final = "transfer amounts disagree"
_NOT_BOOKABLE: Final = "counterpart not bookable"
_PENDING_TRANSFER: Final = "pending transfer"

# What is said of an entry that only the user can confirm, and to a row with a kept edit of an
# entry of its amount. The one entry that fits it does not move what the user typed; it does,
# and the row is not matched to it.
_UNCONFIRMED: Final = "an entry already in the ledger needs your confirmation"
_NOT_THE_TYPED: Final = (
    "the ledger already holds an entry of this amount that does not move the typed account"
)
_THE_TYPED: Final = (
    "the ledger already holds an entry of this amount that moves the typed account"
)
_AND: Final = "; "  # between the reasons of a row that is queued for more than one
# The reasons that tell of an entry that fits the row in its source account.
_OF_AN_ENTRY: Final = frozenset(
    {
        _AMBIGUOUS,
        _DUPLICATE_ID,
        _UNVERIFIED,
        _MULTI_CURRENCY_ENTRY,
        _TRADE,
        _UNCONFIRMED,
        _NOT_THE_TYPED,
        _THE_TYPED,
    }
)

_Claim = tuple[str, str, str, str]  # source account, currency, entry, proposal ID


@dataclass(frozen=True)
class Line:
    """A staged line as the search reads it. ``source_account`` is colon-form, as
    staging and :meth:`~autobook.staging.Store.claims` write it; the amount has the
    ledger's sign for that account. The row's status is not a field: no result depends on
    it (:func:`match_existing`)."""

    proposal_id: str
    source_account: str
    post_date: datetime.date
    amount_cents: int
    currency: str


@dataclass(frozen=True)
class MatchResult:
    """One line's result: ``match_existing`` with the entry's claim key, ``queue`` with
    its reason, or all None for no match, which leaves the line to classification.

    ``candidate`` is the entry where exactly one is free for the line, matched or queued:
    what the FX-leg gate looks at. It is no part of the answer, so it is not compared."""

    disposition: Literal["match_existing", "queue"] | None = None
    claim_key: str | None = None
    queue_reason: str | None = None
    candidate: Candidate | None = field(default=None, repr=False, compare=False)


def match_existing(
    lines: Iterable[Line],
    existing: ExistingContract,
    claims: Iterable[_Claim],
    unverified: Collection[str],
    multi_currency_sources: Collection[str],
    passed_over: Callable[[str, Candidate], bool] | None = None,
) -> dict[str, MatchResult]:
    """Search the ledger for each line in its source account (proposal 0005 section
    8.2); the results by proposal ID.

    ``existing`` must answer, for each line, a search of its account, currency and
    amount that covers five days either side of its post date (none for an amount of zero,
    which :class:`~autobook.contracts.ExistingSearch` refuses); ``claims`` is what
    :meth:`~autobook.staging.Store.claims` returns; ``unverified`` holds the proposal IDs
    of the ``unverified`` rows; ``multi_currency_sources`` the source accounts, colon-form,
    configured with more than one currency.

    Every line of a ``multi_currency_sources`` account is queued, needs no search and
    claims nothing. The others are searched by post date, then proposal ID, and a match
    claims its entry for the lines after it. So does that of a ``skipped`` or ``rejected``
    row, whose old claims are released: the match is proposed as the row's next revision
    (section 11.2).

    ``passed_over`` tells, of a line's proposal ID and its one candidate, whether the user has
    asked for another booking (:func:`autobook.pipeline.disposition.passed_over`). Such a line
    is queued without a reason or a candidate, and the entry stays free for the lines after it.

    :raises ValueError: ``existing`` answers no such search for a line that needs one.
    """
    held = set(claims)
    duplicated = {found.autobook_id for found in existing.ids if found.count > 1}
    results: dict[str, MatchResult] = {}
    for line in sorted(lines, key=lambda line: (line.post_date, line.proposal_id)):
        if line.source_account in multi_currency_sources:
            # Either leg of a conversion looks like an ordinary line, so the user decides
            # each one (section 7). "No match" would pass it on to be created.
            results[line.proposal_id] = MatchResult(
                "queue", queue_reason=_MULTI_CURRENCY_SOURCE
            )
            continue
        found, reason = _search(line, existing, held, unverified, duplicated)
        if found and passed_over and passed_over(line.proposal_id, found):
            results[line.proposal_id] = MatchResult("queue")
        elif reason is not None:
            results[line.proposal_id] = MatchResult(
                "queue", queue_reason=reason, candidate=found
            )
        elif found is None:
            results[line.proposal_id] = MatchResult()
        else:
            results[line.proposal_id] = MatchResult(
                "match_existing", found.claim_key, candidate=found
            )
            # An entry that gained an ID since the row claimed it by its hash is held once,
            # by the ID.
            held.discard(_claim(line, found.content_hash))
            held.add(_claim(line, found.claim_key))
    return results


def _claim(line: Line, entry: str) -> _Claim:
    return (line.source_account, line.currency, entry, line.proposal_id)


def _search(
    line: Line,
    existing: ExistingContract,
    held: set[_Claim],
    unverified: Collection[str],
    duplicated: set[str],
) -> tuple[Candidate | None, str | None]:
    """The predicate and the holds for one line, over the claims ``held``: the one entry
    that is free for it, if there is exactly one, and the reason to queue the line, if
    there is one. A row's own claim neither excludes nor holds its candidate."""
    others = [claim for claim in held if claim[3] != line.proposal_id]
    account = tuple(line.source_account.split(":"))
    found, mark = _in_window(line, existing), _bookmark(account, line.currency, existing)
    candidates = [entry for entry in found if not _evidenced(entry, mark)]
    free, unclear = _unclaimed(line, found, mark, others)
    if unclear or len(free) > 1:
        return None, _AMBIGUOUS
    only = free[0] if free else None
    # The next two holds look at claimed candidates too: "no match" would send the line on
    # to be created. A claim names an ID, so it cannot say which of the entries carrying it
    # is the claimed one; and a write that is not validated may yet turn out to be this line.
    if any(candidate.claim_key in duplicated for candidate in candidates):
        return only, _DUPLICATE_ID
    # deferred: #302, #38 - found by the claim's ID or hash only, so an edit of the entry or
    # a removed ID releases the hold. No row can be `unverified` before #38.
    waiting = {entry for _, _, entry, proposal in others if proposal in unverified}
    if any(not waiting.isdisjoint((c.claim_key, c.content_hash)) for c in candidates):
        return only, _UNVERIFIED
    if only is None:
        return None, None
    if _moves_several(only):
        return only, _MULTI_CURRENCY_ENTRY
    return only, _TRADE if only.trade_evidence else None


def _moves_several(candidate: Candidate) -> bool:
    """Whether the entry moves more than one currency, however it balances."""
    return len({m.currency for m in candidate.net_movements if Decimal(m.amount) != 0}) > 1


def _unclaimed(
    line: Line, found: Iterable[Candidate], mark: Bookmark | None, others: Iterable[_Claim]
) -> tuple[list[Candidate], bool]:
    """The candidates that no other row of the line's account and currency claims, and
    whether that is unclear for one of them.

    An ``autobook-id`` names its entry. A content hash names some entry with that content,
    and no field tells which: one written twice, or one that has gained an ID since. A
    claim by hash takes an entry that is alone in its content. Where several in the
    window share it, what the claims by ID and the bookmark leave of them is unclear

    * if a row claims their hash: the claim can be on any of them, also on one that
      another row claims by ID or that the bookmark leaves out;
    * if the bookmark lists their hash and names fewer of them than there are: the one
      in transit can be one that a row claims by ID, and the one left evidenced.
    """
    claimed = {
        entry
        for source, currency, entry, _ in others
        if (source, currency) == (line.source_account, line.currency)
    }
    listed = set(mark.in_transit) if mark is not None else set()
    alike: dict[str, list[Candidate]] = {}
    for candidate in found:
        alike.setdefault(candidate.content_hash, []).append(candidate)
    free: list[Candidate] = []
    for content_hash, entries in alike.items():
        left = [
            e
            for e in entries
            if not _evidenced(e, mark)
            and (e.claim_key == content_hash or e.claim_key not in claimed)
        ]
        named = listed & {content_hash, *(e.claim_key for e in entries)}
        unclear = (content_hash in claimed and len(entries) > 1) or (
            content_hash in named and len(named) < len(entries)
        )
        if left and unclear:
            return [], True
        if content_hash not in claimed:
            free.extend(left)
    return free, False


def _in_window(line: Line, existing: ExistingContract) -> list[Candidate]:
    """The entries moving the line's account by its amount and currency, within the
    window, which is applied here, whatever the request held. Claims and the bookmark are
    left to the caller."""
    if line.amount_cents == 0:
        return []  # `existing` takes no search for it, and it moves nothing
    account = tuple(line.source_account.split(":"))
    first, last = _window(line.post_date)
    if _over_a_search(line):
        wanted = contracts.decimal_cents(line.amount_cents)
        for whole in existing.settlement:
            if whole.window == _whole_window(line):
                return [
                    found
                    for found in whole.entries
                    if any(
                        (moved.account, moved.currency) == (account, line.currency)
                        and Decimal(moved.amount) == wanted
                        for moved in found.net_movements
                    )
                ]
    for result in existing.candidates:
        search = result.search
        if (
            (search.account, search.currency, search.amount_cents)
            == (account, line.currency, line.amount_cents)
            and search.date_from <= first
            and search.date_to >= last
        ):
            return [found for found in result.candidates if first <= found.entry.date <= last]
    # Answering "no match" for a search nobody made would book the line twice.
    raise ValueError("`existing` answers no search that covers a line's window")


def _bookmark(
    account: tuple[str, ...], currency: str, existing: ExistingContract
) -> Bookmark | None:
    """The bookmark of the account in the currency: the contract holds one at most."""
    for mark in existing.bookmarks:
        if (mark.account, mark.currency) == (account, currency):
            return mark
    return None


def _evidenced(candidate: Candidate, mark: Bookmark | None) -> bool:
    """Whether the bookmark says that a line has accounted for the entry, so that no other
    may match it (section 11.3): it is dated on or before the bookmark, which does not list
    it as in transit. The list holds the identity an entry had then, so one listed by its
    content hash may have gained an ID since."""
    # deferred: #274 - the list is believed: a counterpart posting the writer leaves off it
    # is taken as evidenced, and so is a listed entry that was edited or lost its ID since.
    identities = (candidate.claim_key, candidate.content_hash)
    return mark is not None and _accounted_for(candidate.entry.date, identities, mark)


def _accounted_for(day: datetime.date, identities: tuple[str, str], mark: Bookmark) -> bool:
    """Whether an entry of ``day``, known by ``identities``, is dated on or before the
    bookmark, which names it by neither as in transit."""
    return day <= mark.through_date and set(mark.in_transit).isdisjoint(identities)


def _unchanged(mark: Bookmark, unapplied: Mapping[tuple[str, str], datetime.date]) -> bool:
    """Whether the reconciled period is still as the bookmark says (``apply-in``,
    *Searches and screens*). False where a fact that would show it is missing.

    The ledger's balance at the end of the bookmark's date is the one it records; each
    identity in transit is on exactly one entry, and that balance less what these entries
    move is the bank's; and no line up to that date is other than ``applied``.
    """
    first = unapplied.get((":".join(mark.account), mark.currency))
    if first is not None and first <= mark.through_date:
        return False
    balance = mark.loaded_balance_cents
    if balance is None or balance != mark.ledger_balance_cents:
        return False
    if [held.identity for held in mark.loaded_in_transit] != list(
        dict.fromkeys(mark.in_transit)
    ):
        return False
    for held in mark.loaded_in_transit:
        if held.count != 1 or held.moved_cents is None:
            return False
        balance -= held.moved_cents
    return balance == mark.bank_balance_cents


@dataclass(frozen=True)
class TransferRow:
    """A ``pending`` or ``approved`` staged row, as the pairing reads it. ``source_account``
    is colon-form and the amount has the ledger's sign for that account, as in
    :class:`Line`.

    ``postings`` are the destination postings, the source posting left out, each an account
    path and its cents, as :func:`~autobook.staging.load_splits` returns them: for an
    ``approved`` row the ones the user saved, else the proposed ones. ``eligible`` says
    whether the row may be booked as it stands. ``gate_held`` is set on one that may not
    because the FX-leg gate holds its postings, or those of an entry that may be its line.
    ``matched`` says that the row is resolved as ``match_existing``. No result depends on
    ``status``."""

    proposal_id: str
    source_account: str
    post_date: datetime.date
    amount_cents: int
    currency: str
    status: str
    postings: tuple[tuple[tuple[str, ...], int], ...]
    eligible: bool = True
    matched: bool = False
    gate_held: bool = False


@dataclass(frozen=True)
class PairResult:
    """One row's result: ``create`` (it stays create-eligible), ``queue`` with its reason,
    or both None for a row the pairing does not decide."""

    outcome: Literal["create", "queue"] | None = None
    queue_reason: str | None = None


_Lines = Mapping[tuple[str, str], Sequence[TransferRow]]  # by source account and currency


def correlate_transfers(
    rows: Iterable[TransferRow],
    sources: Sequence[str],
    unmapped: Collection[str],
    store: Store,
) -> dict[str, PairResult]:
    """Pair the sides of the transfers between the user's own accounts that have neither
    side booked, so that each is booked once (proposal 0005 section 7); the results by
    proposal ID.

    ``rows`` are all the ``pending`` and ``approved`` rows, of this batch and earlier ones,
    and no others; ``sources`` the source accounts, colon-form, in configuration order;
    ``unmapped`` the accounts staging holds admitted statements for but the configuration no
    longer maps.

    * Two rows of two accounts are a pair if each posts into the other's account, in one
      currency, within five days, with opposite-signed amounts, which may differ. A row
      with more than one possible counterpart queues its whole connected group.
    * A side whose postings in the other account add up to the other's amount represents
      both movements and is kept; configuration order breaks a tie. Where neither does,
      both are queued.
    * A row that is not eligible, or is of an ``unmapped`` account, is not decided here.
      The other side of its pair, and any line it would have reserved, is queued. The line
      of a ``gate_held`` row counts as the other side of a transfer whatever the row posts:
      a row that would reserve it, with no counterpart in that account, is queued too.
    * A kept row reserves the line it expects in every other account it posts into, and
      a row that matches is queued, whatever it posts.

    ``transfers_pending`` is replaced by the kept rows' reservations, computed anew from
    ``rows``. The caller holds the transaction (:meth:`~autobook.staging.Store.transaction`).

    Where several reasons apply, the pairing's comes first, then "counterpart not
    bookable", then "pending transfer". A ``match_existing`` row is never paired or queued.
    It is not decided here, and neither is a row without postings that nothing queues.

    :raises ValueError: a row's account is in neither ``sources`` nor ``unmapped``.
    """
    rows = list(rows)
    accounts = {*sources, *unmapped}
    if any(row.source_account not in accounts for row in rows):
        raise ValueError("a row's account is neither a source nor an unmapped one")
    unresolved = {row.proposal_id: row for row in rows if not row.matched}
    decidable = {
        pid
        for pid, row in unresolved.items()
        if row.eligible and row.source_account not in unmapped
    }
    lines: dict[tuple[str, str], list[TransferRow]] = {}
    for row in unresolved.values():
        lines.setdefault((row.source_account, row.currency), []).append(row)
    moves = {pid: _movements(row, accounts) for pid, row in unresolved.items()}
    # What each row's create would reserve, whether or not it is kept in the end. An amount
    # that no line can have, as the other side of a line of -2**63 cents is, reserves nothing:
    # staging could not store it, and the failure would stop the pass.
    wanted = {
        pid: [
            Reservation(account, cents, row.currency, *_window(row.post_date), pid)
            for account, cents in moves[pid].items()
            if cents in _LINE_CENTS
        ]
        for pid, row in unresolved.items()
    }
    expects = {pid: _expected(wanted[pid], lines) for pid in unresolved}

    reasons = _pair_reasons(unresolved, lines, moves, expects, decidable, sources)
    # A row that is never kept may not represent both movements, so the lines it expects are
    # not booked alone either. The pairing's own reason stands.
    for pid in unresolved.keys() - decidable:
        for line in expects[pid] & decidable:
            reasons.setdefault(line, _NOT_BOOKABLE)

    kept = _settle(decidable - reasons.keys(), expects)
    reasons.update(dict.fromkeys(decidable - reasons.keys() - kept, _PENDING_TRANSFER))
    store.replace_reservations(
        reservation for pid in sorted(kept) for reservation in wanted[pid]
    )

    results: dict[str, PairResult] = {}
    for row in rows:
        if row.proposal_id in reasons:
            results[row.proposal_id] = PairResult("queue", reasons[row.proposal_id])
        elif row.proposal_id in kept and row.postings:
            results[row.proposal_id] = PairResult("create")
        else:
            results[row.proposal_id] = PairResult()
    return results


def _window(day: datetime.date) -> tuple[datetime.date, datetime.date]:
    """The first and last day of the window around ``day``, cut to the calendar: admission
    accepts a line on any day of it, and one near an end must not stop the pass."""
    first = max(day.toordinal() - _WINDOW.days, datetime.date.min.toordinal())
    last = min(day.toordinal() + _WINDOW.days, datetime.date.max.toordinal())
    return datetime.date.fromordinal(first), datetime.date.fromordinal(last)


def _movements(row: TransferRow, accounts: Collection[str]) -> dict[str, int]:
    """The row's net movement, in cents, in each other account of the user's that it posts
    into."""
    moved: dict[str, int] = {}
    for path, cents in row.postings:
        account = ":".join(path)
        if account in accounts and account != row.source_account:
            moved[account] = moved.get(account, 0) + cents
    return moved


def _pair_reasons(
    rows: Mapping[str, TransferRow],
    lines: _Lines,
    moves: Mapping[str, Mapping[str, int]],
    expects: Mapping[str, set[str]],
    decidable: set[str],
    sources: Sequence[str],
) -> dict[str, str]:
    """Why the pairing queues each ``decidable`` row that it queues. ``expects`` holds the
    rows whose lines each row would reserve."""
    partners = {
        pid: [
            other
            for account in moves[pid]
            for other in lines.get((account, row.currency), ())
            if row.source_account in moves[other.proposal_id]
            and abs(row.post_date - other.post_date) <= _WINDOW
            # Opposite signs: one account's money leaves and the other's arrives.
            and row.amount_cents * other.amount_cents < 0
        ]
        for pid, row in rows.items()
    }
    reasons: dict[str, str] = {}
    for pid, row in rows.items():
        if pid not in decidable or not partners[pid]:
            continue
        other = partners[pid][0]
        # Only two rows with no other possible counterpart are a pair.
        if len(partners[pid]) > 1 or len(partners[other.proposal_id]) > 1:
            reasons[pid] = _AMBIGUOUS_TRANSFER
        elif other.proposal_id not in decidable:
            reasons[pid] = _NOT_BOOKABLE
        else:
            mine = moves[pid][other.source_account] == other.amount_cents
            theirs = moves[other.proposal_id][row.source_account] == row.amount_cents
            first = sources.index(row.source_account) < sources.index(other.source_account)
            if not (mine or theirs):
                reasons[pid] = _AMOUNTS_DISAGREE
            elif not mine or (theirs and not first):
                reasons[pid] = _PENDING_TRANSFER
    # A line the gate holds may be a row's other side all the same: where its own rule or
    # guess leads elsewhere, one of the two is wrong, and the user has to say which. Not where
    # the row has its other side in that account.
    for pid in decidable - reasons.keys():
        there = {other.source_account for other in partners[pid]}
        held = {rows[line].source_account for line in expects[pid] if rows[line].gate_held}
        if held - there:
            reasons[pid] = _NOT_BOOKABLE
    return reasons


def _expected(reservations: Iterable[Reservation], lines: _Lines) -> set[str]:
    """The proposal IDs of the lines that ``reservations`` are for."""
    return {
        line.proposal_id
        for reservation in reservations
        for line in lines.get((reservation.counterpart_account, reservation.currency), ())
        if line.amount_cents == reservation.amount
        and reservation.window_start <= line.post_date <= reservation.window_end
    }


def _settle(waiting: set[str], expects: Mapping[str, set[str]]) -> set[str]:
    """Those of the ``waiting`` rows that are kept, where ``expects`` holds the rows that
    each one's reservations are for. Only a kept row's reservations queue a row, so they are
    settled in rounds: the rows that no waiting row expects are kept, and the rows that
    those expect are queued and wait no more. The order of the rows plays no part. What is
    then still waiting, a ring of reservations and any row that only such rows expect, is
    not kept."""
    kept: set[str] = set()
    while free := waiting.difference(*(expects[pid] for pid in waiting)):
        kept |= free
        waiting = waiting.difference(free, *(expects[pid] for pid in free))
    return kept


@dataclass(frozen=True)
class ScreenFinding:
    """An entry that may be the first side of a transfer. ``held``: an ``unverified`` row
    claims it, which no approval over it may override (proposal 0005 section 8.2)."""

    occurrence: Occurrence
    held: bool


@dataclass(frozen=True)
class ScreenedAccount:
    """What the screen found in one account and currency, those of ``window``: one finding
    for each copy of an entry."""

    window: ScreenWindow
    findings: tuple[ScreenFinding, ...]


@dataclass(frozen=True)
class ScreenedRow:
    """One create's result: every account searched, also where nothing was found there,
    which a review binds as its baseline too (proposal 0005 section 7)."""

    accounts: tuple[ScreenedAccount, ...]

    @property
    def queue_reason(self) -> str | None:
        """Why the screen queues the row, or None where it stays create-eligible."""
        findings = [found for searched in self.accounts for found in searched.findings]
        if any(found.held for found in findings):
            return _UNVERIFIED
        return _AMOUNTS_DISAGREE if findings else None


def screen_windows(
    rows: Iterable[TransferRow],
    paired: Mapping[str, PairResult],
    own_accounts: Collection[tuple[str, ...]],
) -> tuple[ScreenWindow, ...]:
    """The screen windows that :func:`screen_creates` needs ``existing`` to answer for
    these arguments, each once."""
    own = {":".join(account) for account in own_accounts}
    return tuple(
        dict.fromkeys(
            window for row in _creates(rows, paired) for window in _screened(row, own)
        )
    )


def screen_creates(
    rows: Iterable[TransferRow],
    paired: Mapping[str, PairResult],
    existing: ExistingContract,
    validated: Iterable[tuple[str, str, str, str]],
    unapplied: Mapping[tuple[str, str], datetime.date],
    origins: Mapping[str, str],
    claims: Iterable[_Claim],
    unverified: Collection[str],
    own_accounts: Collection[tuple[str, ...]],
) -> dict[str, ScreenedRow]:
    """Screen every create for a transfer that Autobook has already booked at another
    amount (proposal 0005 section 7, *A booked side whose amount differs*); the results by
    proposal ID, one for each row that ``paired`` leaves create-eligible. No other row is
    screened, and nothing is written.

    A create is searched in its source account, and in each other account of
    ``own_accounts`` (the ledger's asset and liability accounts, unimported ones included)
    that it posts into: for entries with an ``autobook-id`` that move the account the way
    the row does, within five days, at any amount. An entry found there is a finding,
    which queues the row, unless

    * it was created from a line of the searched account itself, which cannot be the first
      side of this one;
    * a validated claim of that account and currency accounts for it: an ``applied`` row's
      claim on the entry as it is now, whose ID no other entry carries; or
    * the bookmark of that account and currency accounts for it: it is dated on or before
      the bookmark, which does not name it as in transit, and the reconciled period is
      unchanged (:func:`_unchanged`).

    An entry that an ``unverified`` row claims is a finding all the same, with the hard
    hold (proposal 0005 section 8.2).

    ``existing`` must answer each window of :func:`screen_windows`; ``validated`` is what
    :meth:`~autobook.staging.Store.validated_claims` returns; ``unapplied`` is what
    :meth:`~autobook.staging.Store.first_unapplied` returns; ``origins`` gives the source
    account, colon-form, of each of the contract's IDs that staging holds
    (:meth:`~autobook.staging.Store.proposals`); ``claims`` and ``unverified`` are as for
    :func:`match_existing`.

    :raises ValueError: ``existing`` answers no window that a create needs.
    """
    own = {":".join(account) for account in own_accounts}
    answered = {result.window: result.occurrences for result in existing.screen}
    accounted = set(validated)
    # deferred: #302, #38 - the hold is on what the screen finds: an edit that takes the
    # entry out of the window, or a removed ID, releases it. No row can be `unverified`
    # before #38.
    waiting = {entry for _, _, entry, proposal in claims if proposal in unverified}
    results: dict[str, ScreenedRow] = {}
    for row in _creates(rows, paired):
        searched: list[ScreenedAccount] = []
        for window in _screened(row, own):
            if window not in answered:
                # An empty result for a search nobody made would let the row be booked.
                raise ValueError("`existing` answers no screen window that a create needs")
            mark = _bookmark(window.account, window.currency, existing)
            if mark is not None and not _unchanged(mark, unapplied):
                mark = None  # it says nothing of the entries any more
            findings = _findings(window, answered[window], origins, accounted, waiting, mark)
            searched.append(ScreenedAccount(window, tuple(findings)))
        results[row.proposal_id] = ScreenedRow(tuple(searched))
    return results


def _creates(
    rows: Iterable[TransferRow], paired: Mapping[str, PairResult]
) -> list[TransferRow]:
    return [row for row in rows if paired[row.proposal_id].outcome == "create"]


def _screened(row: TransferRow, own: Collection[str]) -> list[ScreenWindow]:
    """The windows of one create: its source account, and each other account of ``own``
    that it posts into, with the sign of the row's net movement there. An account that the
    row does not move has no sign and needs none."""
    moved = {row.source_account: row.amount_cents, **_movements(row, own)}
    first, last = _window(row.post_date)
    return [
        ScreenWindow(
            tuple(account.split(":")),
            row.currency,
            "debit" if cents < 0 else "credit",
            first,
            last,
        )
        for account, cents in moved.items()
        if cents != 0
    ]


def _findings(
    window: ScreenWindow,
    occurrences: Iterable[Occurrence],
    origins: Mapping[str, str],
    accounted: Collection[tuple[str, str, str, str]],
    waiting: set[str],
    mark: Bookmark | None,
) -> Iterator[ScreenFinding]:
    """Those of the window's ``occurrences`` that may be a first side. ``mark`` is the
    searched account's bookmark, if its reconciled period is unchanged."""
    account = ":".join(window.account)
    for found in occurrences:
        # Compared with the searched account, not the create's source. An ID that staging
        # does not hold has an unknown origin, which may be any account.
        if origins.get(found.autobook_id) == account:
            continue
        identities = (found.autobook_id, found.review_fingerprint)  # the latter its hash
        held = not waiting.isdisjoint(identities)
        claim = (account, window.currency, *identities)
        claimed = found.count == 1 and claim in accounted
        marked = mark is not None and _accounted_for(found.date, identities, mark)
        if held or not (claimed or marked):
            yield ScreenFinding(found, held)


# --- the reads that return the entries ------------------------------------------------------


def tells_of_entry(reason: str | None) -> bool:
    """Whether a row's queue reason tells the user of an entry that fits its line."""
    return reason is not None and not _OF_AN_ENTRY.isdisjoint(reason.split(_AND))


def ledger_request(
    currencies: Iterable[str],
    *,
    searches: tuple[ExistingSearch, ...] = (),
    windows: tuple[ScreenWindow, ...] = (),
    whole_windows: tuple[SettlementWindow, ...] = (),
    balances: tuple[BalanceQuery, ...] = (),
) -> ExistingRequest:
    """The request for ``existing``. ``currencies`` are those configured or held."""
    # The configuration takes spellings that are no currency name, such as "X.": no posting
    # carries one, and the request refuses it.
    known = sorted(c for c in set(currencies) if contracts._CURRENCY.fullmatch(c))
    # No clearing or settlement account can be configured before #127.
    return ExistingRequest(
        searches=searches,
        screen_windows=windows,
        clearing_accounts=(),
        settlement_accounts=(),
        known_currencies=tuple(known),
        settlement_windows=whole_windows,
        balance_queries=balances,
    )


def search_of(line: Line) -> ExistingSearch:
    """The search that covers the line's window."""
    account = tuple(line.source_account.split(":"))
    first, last = _window(line.post_date)
    return ExistingSearch(account, line.currency, line.amount_cents, first, last)


def _over_a_search(line: Line) -> bool:
    """Whether the line moves more than a search of ``existing`` can name. No staged line
    does, but the parts of a split can add up to it in one account: its search is
    :func:`_whole_window`'s."""
    return abs(line.amount_cents) > contracts._SEARCH_LIMIT


def _whole_window(line: Line) -> SettlementWindow:
    """What asks for every entry that moves the line's account within its window, at any
    amount; :func:`_in_window` keeps those of the line's own."""
    account = tuple(line.source_account.split(":"))
    return SettlementWindow(account, *_window(line.post_date))


def found_entries(line: Line, existing: ExistingContract) -> list[Candidate]:
    """Every entry that the line's match predicate passes: it moves the line's account by
    its amount and currency within the window, and the bookmark does not account for it.
    Claim-blind. ``existing`` answers a search that covers the window."""
    mark = _bookmark(tuple(line.source_account.split(":")), line.currency, existing)
    return [entry for entry in _in_window(line, existing) if not _evidenced(entry, mark)]


def free_entries(
    line: Line, existing: ExistingContract, claims: Iterable[_Claim]
) -> list[Candidate]:
    """Those of :func:`found_entries` that no row claims, by the claim rule of the search;
    all of them where that is unclear, for any can then be the line."""
    mark = _bookmark(tuple(line.source_account.split(":")), line.currency, existing)
    free, unclear = _unclaimed(line, _in_window(line, existing), mark, claims)
    return found_entries(line, existing) if unclear else free


def taken(
    line: Line,
    identity: str,
    fingerprint: str,
    existing: ExistingContract,
    claims: Iterable[_Claim],
) -> bool:
    """Whether another row of the line's account and currency claims the entry of
    ``identity`` and ``fingerprint``, which fits the line. Only this entry is judged: that
    the claims on others are unclear is nothing to the user, who has named this one.

    A claim names the entry's identity, or its content hash where the entry has gained an
    ``autobook-id`` since: such a claim is on this entry unless one without an ID still has
    that hash as its identity. The hash covers the date, so that one is in the window too,
    which a search of ``existing`` covers."""
    others = {
        entry
        for source, currency, entry, proposal_id in claims
        if (source, currency) == (line.source_account, line.currency)
        and proposal_id != line.proposal_id
    }
    if identity in others:
        return True
    return fingerprint in others and not _copies(line, fingerprint, existing)


def _copies(line: Line, identity: str, existing: ExistingContract) -> int:
    """How many entries carry ``identity``, that of an entry in the line's window: an
    ``autobook-id`` anywhere in the ledger, a content hash in the window, since entries of
    one content are of one date."""
    if PROPOSAL_ID.fullmatch(identity):
        return sum(found.autobook_id == identity for found in existing.ids)
    return sum(entry.claim_key == identity for entry in _in_window(line, existing))


def resolved_entries(
    line: Line, identity: str, existing: ExistingContract
) -> list[tuple[str, ExistingEntry]]:
    """The entries of the whole ledger whose canonical identity is ``identity``, the match
    or a candidate of ``line``, each with its review fingerprint. An ``autobook-id`` is
    looked up in ``ids``; a content hash in the line's window, for it covers the date and
    the amount: no entry elsewhere can have that of one that fits the line."""
    if PROPOSAL_ID.fullmatch(identity):
        return [(i.content_hash, i.entry) for i in existing.ids if i.autobook_id == identity]
    return [
        (found.review_fingerprint, found.entry)
        for found in _in_window(line, existing)
        if found.claim_key == identity
    ]


@dataclass(frozen=True)
class Found:
    """One copy of an entry that a screen found."""

    identity: str
    fingerprint: str
    entry: ExistingEntry = field(repr=False)


@dataclass(frozen=True)
class Searched:
    """What one screen found in one account, also where that is nothing."""

    screen: Literal["exact", "transfer"]
    account: tuple[str, ...]
    entries: tuple[Found, ...]


@dataclass(frozen=True)
class Shown:
    """What the ledger holds of one row that a review lists."""

    searched: tuple[Searched, ...]
    free: frozenset[tuple[str, str]]
    """The identity and fingerprint of each entry that fits the row in its source account
    and that no row claims (:func:`free_entries`)."""
    copied: frozenset[tuple[str, str]]
    """The same of each entry that fits the row and whose identity the ledger holds more than
    once: ``decide`` takes neither it nor one of the next set as the row's match."""
    claimed: frozenset[tuple[str, str]]
    """The same of each entry that fits the row and that another row claims (:func:`taken`)."""
    lost: bool
    """Whether the row has a match whose identity no entry of the whole ledger carries."""


def find_shown(
    rows: Sequence[TransferRow],
    matched: Mapping[str, str],
    store: Store,
    coa: CoaContract,
    currencies: Iterable[str],
    existing: Callable[[ExistingRequest], ExistingContract],
) -> dict[str, Shown]:
    """What the ledger holds of each of ``rows``, which are the rows a review lists, by
    proposal ID. ``matched`` holds the identity of the match of each row that has one.

    ``postings`` are each row's proposed ones. Every row is searched, whatever the search of
    :func:`match_existing` and the screen of :func:`screen_creates` leave out so as to
    dispose it:

    * ``exact`` in its source account, claim-blind, a line of a multi-currency source
      included; then in each other account of the user's that it posts into, for the net
      amount of the postings there, claim-blind too, also where that is more than a search
      of ``existing`` names (:func:`_over_a_search`);
    * ``transfer``, the amount-independent screen, in the same accounts, as
      :func:`screen_creates` has it: a validated claim hides an entry.

    The bookmark applies as in those. In each screen the source account comes first, then
    the others in the order of the postings. Nothing is written."""
    own = {a.path for a in coa.accounts if a.root in ("assets", "liabilities")}
    names = {":".join(account) for account in own}
    lines: dict[str, list[Line]] = {}  # the row's own first
    for row in rows:
        moved = [(account, cents) for account, cents in _movements(row, names).items() if cents]
        lines[row.proposal_id] = [
            Line(row.proposal_id, account, row.post_date, cents, row.currency)
            for account, cents in [(row.source_account, row.amount_cents), *moved]
        ]
    # A line of zero has no search: nothing moves an account by that.
    wanted = [line for of_row in lines.values() for line in of_row if line.amount_cents]
    searches = [search_of(line) for line in wanted if not _over_a_search(line)]
    paired = {row.proposal_id: PairResult("create") for row in rows}
    answered = existing(
        ledger_request(
            currencies,
            searches=tuple(dict.fromkeys(searches)),
            windows=screen_windows(rows, paired, own),
            whole_windows=tuple(
                dict.fromkeys(_whole_window(line) for line in wanted if _over_a_search(line))
            ),
        )
    )
    claims = store.claims()
    origins = store.proposals([found.autobook_id for found in answered.ids])
    screened = screen_creates(
        rows,
        paired,
        answered,
        store.validated_claims(),
        store.first_unapplied(),
        {pid: record.source_account for pid, record in origins.items()},
        claims,
        set(store.ids_with_status("unverified")),
        own,
    )
    # By both: two entries can carry one `autobook-id`.
    entries = {(i.autobook_id, i.content_hash): i.entry for i in answered.ids}
    shown: dict[str, Shown] = {}
    for row in rows:
        of_row = lines[row.proposal_id]
        booked = of_row[0]
        identity = matched.get(row.proposal_id)
        exact = {line.source_account: found_entries(line, answered) for line in of_row}
        found = [
            Searched(
                "exact",
                tuple(account.split(":")),
                tuple(Found(e.claim_key, e.content_hash, e.entry) for e in there),
            )
            for account, there in exact.items()
        ]
        findings = {s.window.account: s.findings for s in screened[row.proposal_id].accounts}
        for account in [searched.account for searched in found]:
            occurrences = [finding.occurrence for finding in findings.get(account, ())]
            keys = [(o.autobook_id, o.review_fingerprint) for o in occurrences]
            hits = tuple(Found(*key, entries[key]) for key in keys)
            found.append(Searched("transfer", account, hits))
        fitting = {(e.claim_key, e.content_hash) for e in exact[row.source_account]}
        free = free_entries(booked, answered, claims)
        shown[row.proposal_id] = Shown(
            tuple(found),
            frozenset((entry.claim_key, entry.content_hash) for entry in free),
            frozenset(key for key in fitting if _copies(booked, key[0], answered) > 1),
            frozenset(key for key in fitting if taken(booked, *key, answered, claims)),
            identity is not None and not resolved_entries(booked, identity, answered),
        )
    return shown
