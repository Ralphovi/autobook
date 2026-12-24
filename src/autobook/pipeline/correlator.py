"""Correlator — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` and proposal 0005
sections 7 (multi-currency sources), 8.2 (the search) and 11.3 (bookmarks).

What is built: the ``match_existing`` search (:func:`match_existing`), which tells for
each staged line whether the ledger already holds it. It writes nothing, and nothing
calls it yet. Transfer pairing (:func:`correlate_transfers`) is a stub that raises
:class:`NotImplementedError`.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import datetime
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from autobook.contracts import Bookmark, Candidate, ExistingContract

__all__ = ["Line", "MatchResult", "correlate_transfers", "match_existing"]

_WINDOW: Final = datetime.timedelta(days=5)  # either side of a line's post date

# Queue reasons: fixed text, never a memo, name, account or amount.
_AMBIGUOUS: Final = "ambiguous match"
_MULTI_CURRENCY_SOURCE: Final = "the source account has more than one currency"
_DUPLICATE_ID: Final = "the entry's autobook-id is on more than one entry"
_UNVERIFIED: Final = "the entry is claimed by an unverified row"
_MULTI_CURRENCY_ENTRY: Final = "the entry moves more than one currency"
_TRADE: Final = "the entry is trade evidence"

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
    its reason, or all None for no match, which leaves the line to classification."""

    disposition: Literal["match_existing", "queue"] | None = None
    claim_key: str | None = None
    queue_reason: str | None = None


def match_existing(
    lines: Iterable[Line],
    existing: ExistingContract,
    claims: Iterable[_Claim],
    unverified: Collection[str],
    multi_currency_sources: Collection[str],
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
        found = _search(line, existing, held, unverified, duplicated)
        if found is None:
            results[line.proposal_id] = MatchResult()
        elif isinstance(found, str):
            results[line.proposal_id] = MatchResult("queue", queue_reason=found)
        else:
            results[line.proposal_id] = MatchResult("match_existing", found.claim_key)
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
) -> Candidate | str | None:
    """The predicate and the holds for one line, over the claims ``held``: the entry to
    match, the reason to queue the line, or None for no match. A row's own claim neither
    excludes nor holds its candidate."""
    others = [claim for claim in held if claim[3] != line.proposal_id]
    found, mark = _in_window(line, existing), _bookmark(line, existing)
    candidates = [entry for entry in found if not _evidenced(entry, mark)]
    free, unclear = _unclaimed(line, found, mark, others)
    if unclear or len(free) > 1:
        return _AMBIGUOUS
    # The next two holds look at claimed candidates too: "no match" would send the line on
    # to be created. A claim names an ID, so it cannot say which of the entries carrying it
    # is the claimed one; and a write that is not validated may yet turn out to be this line.
    if any(candidate.claim_key in duplicated for candidate in candidates):
        return _DUPLICATE_ID
    # deferred: #302, #38 - found by the claim's ID or hash only, so an edit of the entry or
    # a removed ID releases the hold. No row can be `unverified` before #38.
    waiting = {entry for _, _, entry, proposal in others if proposal in unverified}
    if any(not waiting.isdisjoint((c.claim_key, c.content_hash)) for c in candidates):
        return _UNVERIFIED
    if not free:
        return None
    (only,) = free
    moved = {m.currency for m in only.net_movements if Decimal(m.amount) != 0}
    if len(moved) > 1:
        return _MULTI_CURRENCY_ENTRY
    return _TRADE if only.trade_evidence else only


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
    first, last = line.post_date - _WINDOW, line.post_date + _WINDOW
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


def _bookmark(line: Line, existing: ExistingContract) -> Bookmark | None:
    """The bookmark of the line's account in its currency: the contract holds one at most."""
    account = tuple(line.source_account.split(":"))
    for mark in existing.bookmarks:
        if (mark.account, mark.currency) == (account, line.currency):
            return mark
    return None


def _evidenced(candidate: Candidate, mark: Bookmark | None) -> bool:
    """Whether the bookmark says that a line has accounted for the entry, so that no other
    may match it (section 11.3): it is dated on or before the bookmark, which does not list
    it as in transit. The list holds the identity an entry had then, so one listed by its
    content hash may have gained an ID since."""
    # deferred: #274 - the list is believed: a counterpart posting the writer leaves off it
    # is taken as evidenced, and so is a listed entry that was edited or lost its ID since.
    return (
        mark is not None
        and candidate.entry.date <= mark.through_date
        and candidate.claim_key not in mark.in_transit
        and candidate.content_hash not in mark.in_transit
    )


def correlate_transfers() -> None:
    """Entry point of the correlator block."""
    raise NotImplementedError
