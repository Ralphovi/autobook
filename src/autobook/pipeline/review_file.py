"""Review file — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Review file*), proposal
0005 section 12 and the review-file specification
(`docs/design/specs/review-file/v1.md`, "the spec" below).

:func:`write_review_file` is the renderer: typed review rows in; the file and the review
record it implies out. It reads nothing and is deterministic. :func:`review_pending`
feeds it what staging holds and what the loaded ledger holds of each row, and records the
review; ``autobook review-file`` runs it. Staging records no batch, rule-``auto`` or
ambiguity gate yet, so every row the command shows is ``?``. The FX-leg gate runs again under
the loaded ledger and configuration: the file shows, offers by and records that one result,
not the one staging holds of the last ``propose``. :func:`_held_now` names the one exception.
A row whose proposal the user has typed over has no ``rule`` or ``knn`` comment.

Under each row stand the entries of the ledger that are its match or hold it back, as
:func:`autobook.pipeline.correlator.find_shown` finds them: the exact-match candidates of
its source account and of each account of the user's that it posts into, and what the
amount-independent transfer screen finds there. Where the row and its lines do not show
what an entry means for it, a comment does: the row's match is not in the ledger any more,
or is there and no line of kind ``m`` shows it, or a line does and ``a`` does not confirm it,
or several stand there and ``a`` confirms one of them; or an entry that no other row claims
may be the line, so that ``a`` is refused, or books the line again, and ``m`` confirms it where
the row takes one; or an entry may be the other side of the line's transfer, which ``a`` books
again too. No comment names a decision that ``decide`` would refuse as things stand.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import datetime
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import astuple, dataclass, field, replace
from decimal import Decimal
from typing import Final, Literal, cast

from autobook import staging
from autobook.contracts import (
    CoaAccount,
    CoaContract,
    ExistingContract,
    ExistingEntry,
    ExistingRequest,
    exact_sum,
)
from autobook.pipeline import correlator, fx_gate

__all__ = [
    "MAX_FILE_BYTES",
    "MAX_LINE_BYTES",
    "Books",
    "Candidate",
    "Confirming",
    "Entry",
    "FxLeg",
    "Gates",
    "Match",
    "Posting",
    "Review",
    "ReviewRow",
    "ReviewTooLargeError",
    "Screen",
    "UnshowableRowError",
    "may_premark",
    "review_pending",
    "write_review_file",
]

Status = Literal["pending", "approved", "skipped", "rejected", "applied", "unverified"]
Method = Literal["rule", "knn", "llm"]
MatchSource = Literal["search", "chosen", "rebound"]
Offer = Literal[
    "full",
    "fx_confirmation",
    "no_chosen_match",
    "orphan",
    "no_create",
    "no_create_multi",
]

_PROPOSAL_ID: Final = re.compile(r"AB-[0-9A-HJKMNP-TV-Z]{26}")
_REVIEW_ID: Final = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_FINGERPRINT: Final = re.compile(r"[0-9a-f]{64}")
_UNITS: Final = re.compile(r"-?[0-9]+(\.[0-9]+)?")

# The shortest row ID shown; longer where two of a review's rows would share one.
_ROW_ID_LENGTH: Final = 6

# The limits of a saved file, which the parser (`review_parser`) refuses a file over
# (ch.5, *Review file*). They are here so that the renderer writes no file its own parser
# refuses: a description that would take a line over `_WRITTEN_LINE_BYTES`, half the
# limit so that the user has room to type over an account, is cut short with
# `_ELLIPSIS`, and a review over either limit is not written.
MAX_FILE_BYTES: Final = 4 * 1024 * 1024
MAX_LINE_BYTES: Final = 8192
_WRITTEN_LINE_BYTES: Final = MAX_LINE_BYTES // 2
_ELLIPSIS: Final = "…"

# What echoed text may not carry into the file, by Unicode category: controls (LF, CR,
# tab, NUL, NEL), format characters (the bidi controls), surrogates, and the line and
# paragraph separators. Each is shown as U+FFFD.
_UNSHOWABLE: Final = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_SUBSTITUTE: Final = "\ufffd"

# What the account column shows in place of one account.
_NO_ACCOUNT: Final = "(none)"
_SPLIT: Final = "(split)"
_ORPHANED: Final = "(orphaned match)"
_PLACEHOLDERS: Final = frozenset({_NO_ACCOUNT, _SPLIT, _ORPHANED})

# The posting lines a row or candidate line can have: their numbers are 0 to 9999 (the
# spec, R9), and `review_parser` reads no longer one.
_MAX_POSTING_LINES: Final = 10_000

# The offers that take `a`, which then creates.
_TAKES_CREATE: Final = ("full", "fx_confirmation", "no_chosen_match")

# What the comments call the entry of a matched row.
_THE_MATCHED: Final = "the entry this row was matched to"
# The parts of the comment of a match that a line of kind `m` shows and `a` does not confirm:
# one section 7 only offers (the spec, R4, *An offered match*), one of which the ledger holds
# a copy, or one that another row claims, which nothing confirms. The first also begins the
# comment of a row without a match whose queue reason tells of the entry.
_OFFERED_MATCH: Final = "an entry already in the ledger may be this line: "
_CLEAR_U: Final = "clear every u under this row first; then "
_REMOVE_COPY: Final = "remove its copy from the ledger and review again"
_CLAIMED: Final = "run `autobook propose` and review again, since another row already claims it"
_COPIED_AND_CLAIMED: Final = f"remove its copy from the ledger, {_CLAIMED}"
_BOOKS_AGAIN: Final = "a books the line again"
_AT_MOST_QUEUES: Final = "at most queues this row"
_ELSEWHERE: Final = (
    f"a needs another account first, and then books the line again or {_AT_MOST_QUEUES}"
)

# The decimal places of an amount in cents.
_CENT_PLACES: Final = 2
# The digits an integer may have wherever Python runs: over this, its limit on reading and
# writing one as text, which JSON is held to as well, can refuse it. An amount of more cents
# than that is held as units.
_INTEGER_DIGITS: Final = sys.int_info.str_digits_check_threshold

# The comments of a matched row that no line of kind `m` shows the entry of: fixed texts,
# naming no entry. The entry is there, but the bookmark accounts for it, or it does not fit
# the line any more; or the match is lost, and `decide` does not approve the row (the spec,
# G4).
_IN_LEDGER: Final = (
    "already in the ledger: typing an account and marking it a would book it twice"
)
_LOST_MATCH: Final = (
    f"{_THE_MATCHED} is not in the ledger any more: run `autobook propose` and review again"
    " before you approve the row"
)
# The comment of a row without a match under which an entry stands that may be its line,
# such as one booked after `propose` ran, and the ways out of it (:func:`_booked_beside`):
# `m`, or the removal of a copy that is in its way; the search of the next `propose`, which
# matches no line of a source with several currencies, none of a source that is not
# configured, none that its source account cannot take and no trade line; or else `s`.
_BOOKED_BESIDE: Final = (
    "an entry already in the ledger may be this line, and creating the row books it again: "
)
_SEARCH_AGAIN: Final = (
    "run `autobook propose`, which searches the ledger for this line again, and review again"
)
_CONFIGURE: Final = (
    "to confirm the entry, configure the source account again, run `autobook propose` and"
    " review again"
)
_SKIP_IT: Final = "if it is, mark the row s, or leave it at ?"
# The most candidate lines a comment names: it is itself one line of the file.
_NAMED_LINES: Final = 5
# The queue reason of every trade line, before the IDs of its rules, while no clearing
# account can be configured (`rules.classify`; #127).
_TRADE_LINE: Final = "no-clearing-account"
# That of a kept edit into an account that is not open on the row's date (`rules._unusable`).
_NOT_OPEN: Final = "account-not-open"
# The comment of a row without a match under which an entry stands that is no candidate for
# its match, but moves an account of the row as the other side of a transfer would.
_OTHER_SIDE: Final = (
    "an entry already in the ledger may be the other side of this line, and creating the row"
    f" books it again: {_SKIP_IT}"
)
# The comment of a row whose one candidate only the user can confirm.
_MAY_BE_IN_LEDGER: Final = (
    "an entry already in the ledger may be this line, so a is refused, whatever the account: "
)


# --- the typed rows ----------------------------------------------------------------------


@dataclass(frozen=True)
class Posting:
    """One posting. ``amount`` is integer cents, or, for units of a commodity that are no
    whole number of cents, the exact decimal string the ledger states. Never a float."""

    account: str
    amount: int | str
    currency: str

    def __post_init__(self) -> None:
        _check_amount(self.amount)


@dataclass(frozen=True)
class Entry:
    """Ledger entries of one canonical identity and review fingerprint, and their number."""

    identity: str
    fingerprint: str
    count: int = 1


@dataclass(frozen=True)
class Candidate:
    """One candidate line (the spec, R1 and R2): the entries of one review fingerprint.

    ``kind`` is ``m`` for an entry that can be the row's match, else ``e``. ``amount`` and
    ``currency`` are None where the amount column shows ``(split)``; ``account`` is None
    where the account column does, and ``postings`` then holds every posting of the entry.
    ``destinations`` names the accounts whose search found a destination-only candidate.
    ``unrelated`` says the judgement in force covers every entry of the line (R5).
    """

    kind: Literal["m", "e"]
    date: datetime.date
    entries: tuple[Entry, ...]
    amount: int | str | None
    currency: str | None
    account: str | None
    postings: tuple[Posting, ...] = ()
    narration: str = field(default="", repr=False)
    fx_offered: bool = False
    unrelated: bool = False
    destinations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        fingerprints = {entry.fingerprint for entry in self.entries}
        if len(fingerprints) != 1 or not _FINGERPRINT.fullmatch(min(fingerprints)):
            raise ValueError("a candidate line stands for entries of one review fingerprint")
        if self.amount is not None:
            _check_amount(self.amount)
        if (self.amount is None) != (self.currency is None):
            raise ValueError("a candidate's amount and currency go together")
        if (self.account is None) != bool(self.postings):
            raise ValueError("a candidate's postings stand in place of its account")
        if self.amount is None and not self.postings:
            raise ValueError("a candidate without an amount shows its postings")
        if self.destinations and self.kind != "e":
            raise ValueError("a destination-only candidate cannot be the match")

    @property
    def id(self) -> str:
        """The part of the line's ID after the row ID and its dot."""
        return f"{self.kind}{self.entries[0].fingerprint[:12]}"


@dataclass(frozen=True)
class Screen:
    """What one screen found in one account (the spec, R3, ``shown``). No entries means it
    ran and found nothing."""

    name: Literal["exact", "settlement", "transfer"]
    account: str
    entries: tuple[Entry, ...] = ()


@dataclass(frozen=True)
class Match:
    """The row's recorded or proposed match: ``matched_entry`` and ``match_source``."""

    entry: str
    source: MatchSource


@dataclass(frozen=True)
class FxLeg:
    """One FX leg the file shows, with the FX-leg gate's result (proposal 0005 section 7)."""

    account: str
    currency: str
    result: str


@dataclass(frozen=True)
class Gates:
    """What the row's gates recorded. True means passed; None means nothing recorded."""

    batch: bool | None = None  # the batch gate
    fx_leg: bool | None = None  # the FX-leg gate
    auto: bool | None = None  # no ``auto: false`` rule decides the row
    unambiguous: bool | None = None  # no ambiguity flag
    unqueued: bool | None = None  # the disposition step did not queue the row


@dataclass(frozen=True)
class Confirming:
    """What `a` would do on a row whose match it does not confirm (:func:`_creates`), beyond
    what the row and its candidate lines hold."""

    creatable: bool = True  # False: `a` at most queues the row, whatever account it shows
    change: bool = False  # `a` first needs another account, or one at all
    change_parts: tuple[int, ...] = ()  # on these posting lines of a proposed split
    own: bool = False  # an account that has to change is one of the user's own
    multi: bool = False  # so a line of a multi-currency source takes none of the user's


@dataclass(frozen=True, kw_only=True)
class ReviewRow:
    """One row to review. ``repr`` holds neither the memo nor the name: the memo is not
    here at all, and ``description`` (the staged ``name``) is left out."""

    proposal_id: str
    date: datetime.date
    amount: int  # integer cents, with the sign the source posting gets
    currency: str
    source_account: str
    description: str = field(repr=False)
    status: Status = "pending"
    destination: str | None = None
    splits: tuple[Posting, ...] = ()  # the destination postings of a split
    method: Method | None = None
    rule_id: str | None = None
    knn: tuple[tuple[str, float], ...] = ()  # the top candidates and their scores
    queue_reason: str | None = None
    gates: Gates = Gates()
    multi_currency: bool | None = None  # the source account's statements (section 7)
    out_of_scope: bool = False  # a no-create row
    orphaned: bool = False  # its claim is orphaned
    paused: bool = False  # matching is paused in its source account
    trade_queued: bool = False  # the trade screens of section 18.1 queued it
    trade_match: bool = False  # its proposal is an automatic trade match
    clearing_destination: str | None = None  # a recognised trade line's, fixed
    fx_ground: bool = False  # a section 7 FX confirmation on the row's own ground
    fx_legs: tuple[FxLeg, ...] = ()  # what the FX-leg gate holds of the row
    match: Match | None = None
    candidates: tuple[Candidate, ...] = ()
    screens: tuple[Screen, ...] = ()
    deferring_evidence: bool = False  # settlement evidence defers a balance assertion
    doc_id: int | None = None  # the document-hint line: an ID or a count, never content
    doc_count: int | None = None
    confirming: Confirming = Confirming()
    # A match is recorded in staging, its entry is in the ledger, and no line of kind `m`
    # shows it.
    in_ledger: bool = False
    # A match is recorded in staging, and its identity resolves to no entry (the spec, G4).
    lost_match: bool = False
    # Of the entries that fit the row, each by its identity and fingerprint: those that can
    # be its line, for no row claims them (`correlator.free_entries`); and those that `decide`
    # does not take as things stand, for the ledger holds the identity more than once or
    # another row claims them.
    unclaimed: frozenset[tuple[str, str]] = frozenset()
    copied: frozenset[tuple[str, str]] = frozenset()
    claimed: frozenset[tuple[str, str]] = frozenset()
    configured: bool = True  # the source account is in the configuration
    # An entry may be the row's line (``match_held``), and the queue reason does not say so.
    may_be_in_ledger: bool = False

    def __post_init__(self) -> None:
        if not _PROPOSAL_ID.fullmatch(self.proposal_id):
            raise ValueError("a row's ID is a proposal ID")
        if type(self.amount) is not int:
            raise TypeError("a row's amount is integer cents")
        texts = (self.description, self.source_account, self.currency)
        optional = (self.destination, self.rule_id, self.queue_reason)
        if any(type(t) is not str for t in texts) or any(
            t is not None and type(t) is not str for t in optional
        ):
            raise TypeError("a row's text is a string")
        for hint in (self.doc_id, self.doc_count):
            if hint is not None and type(hint) is not int:
                raise TypeError("the document hint is a number")
        if self.splits:
            total = 0
            for posting in self.splits:
                if type(posting.amount) is not int or posting.currency != self.currency:
                    raise ValueError("a split's postings are cents in the row's currency")
                total += posting.amount
            if total != -self.amount:
                raise ValueError("a split's postings balance the row's amount exactly")
        if self.orphaned and self.match is None:
            raise ValueError("an orphaned row has a matched entry")


@dataclass(frozen=True)
class Review:
    """The file, and the review record it implies, each mapping keyed by proposal ID.

    ``row_ids`` is the ID each row is shown under. ``offers`` holds every row's offer;
    ``baselines`` only the rows R3 keys, and ``gate_results`` every row.
    """

    review_id: str
    text: str = field(repr=False)
    row_ids: dict[str, str]
    offers: dict[str, Offer]
    gate_results: dict[str, list[dict[str, object]]]
    baselines: dict[str, dict[str, object]] = field(repr=False)


# --- the rules of a row ------------------------------------------------------------------


def may_premark(row: ReviewRow) -> bool:
    """Whether the row is written ``a``: the one place that decides it.

    Every gate recorded and passed, a tier allowed to pre-mark, not queued, and a
    destination that is named, is not the source account and is shown as proposed, as
    are the source account and the currency.
    Anything not recorded means no. Nor is a row pre-marked that the design never
    pre-marks: a split the rules tier did not propose, a no-create, orphaned or paused
    row, a line of a multi-currency source, a trade line, a row with settlement
    evidence, or a create over an entry the file shows under it. Nor is one whose match
    `decide` would refuse, for a copy of its entry or another row's claim.
    """
    passed = (
        all(gate is True for gate in astuple(row.gates))
        and row.method in ("rule", "knn")  # the LLM waits for shadow mode to measure it
        and row.queue_reason is None
    )
    barred = (
        row.status not in ("pending", "approved")
        or row.multi_currency is not False
        or row.out_of_scope
        # Also caught below, as an unconfirmed match: an orphaned claim names no line.
        or row.orphaned
        or row.paused
        or row.fx_ground
        # A row with a leg the FX-leg gate holds, whatever a boolean gate says.
        or bool(row.fx_legs)
        or row.trade_match
        or row.trade_queued
        or row.clearing_destination is not None
        or _has_evidence(row)
        or (bool(row.splits) and row.method != "rule")  # splits are rules-tier only
    )
    destinations: list[str | None] = [p.account for p in row.splits] or [row.destination]
    # `a` approves what the file shows, so that must be what was proposed: no account or
    # currency that escaping would change, and no account that is empty or reads as one
    # of the account column's placeholders.
    elsewhere = (
        all(_shown_as_proposed(d) and d != row.source_account for d in destinations)
        and _shown_as_proposed(row.source_account)
        and all(_column(a) == a for a, _ in row.knn)
        and _column(row.currency) == row.currency
    )
    # The one candidate line `a` may stand beside is the `search` match it confirms.
    confirmed = None
    if row.match is not None and row.match.source == "search":
        confirmed = _held_match(row)[1]
    unconfirmed = row.match is not None and (
        confirmed is None or _has_copy(row, confirmed) or _is_claimed(row, confirmed)
    )
    return (
        passed
        and not barred
        and elsewhere
        and not unconfirmed
        and all(line is confirmed for line in row.candidates)
    )


def _has_copy(row: ReviewRow, line: Candidate) -> bool:
    """Whether the ledger holds a copy of an entry of ``line``, so that `decide` takes none of
    them: one on the line itself (the spec, R2), or one of its identity anywhere (G2)."""
    return sum(entry.count for entry in line.entries) > 1 or any(
        (entry.identity, entry.fingerprint) in row.copied for entry in line.entries
    )


def _is_claimed(row: ReviewRow, line: Candidate) -> bool:
    """Whether another row claims an entry of ``line`` (G2)."""
    return any((entry.identity, entry.fingerprint) in row.claimed for entry in line.entries)


def _shown_as_proposed(account: str | None) -> bool:
    """Whether the file shows ``account`` as itself: named, not a placeholder of the
    account column, and unchanged by escaping."""
    if not account or account in _PLACEHOLDERS:
        return False
    return _column(account) == account


def _has_evidence(row: ReviewRow) -> bool:
    return row.deferring_evidence or any(
        screen.name == "settlement" and screen.entries for screen in row.screens
    )


def _offer(row: ReviewRow) -> Offer:
    """The first of the spec's offers that applies (*Conventions*, *Offer*).

    :raises ValueError: a ``rejected`` row, which is in no review: ``autobook resolve
        --reject`` left its line to the user, and no offer of this file is for it.
    """
    if row.status == "rejected":
        raise ValueError("a rejected row is in no review")
    if row.orphaned:
        return "orphan"
    if row.out_of_scope:
        return "no_create_multi" if row.multi_currency else "no_create"
    if (
        row.trade_queued
        or row.trade_match
        or row.multi_currency
        or row.fx_ground
        or _has_evidence(row)
    ):
        return "full"
    if any(line.kind == "m" and line.fx_offered for line in row.candidates):
        return "fx_confirmation"
    return "no_chosen_match"


def _held_match(row: ReviewRow) -> tuple[dict[str, object] | None, Candidate | None]:
    """``held_match`` (the spec, R3), and the candidate line it names, if it names one."""
    match = row.match
    if match is None or row.orphaned:
        return None, None
    # A `chosen` or `rebound` match is written again only on a re-review of an
    # `approved` or `unverified` row (R4).
    if match.source != "search" and row.status not in ("approved", "unverified"):
        return None, None
    holding = [
        (line, entry)
        for line in row.candidates
        if line.kind == "m"
        for entry in line.entries
        if entry.identity == match.entry
    ]
    if len(holding) != 1:
        return None, None
    line, entry = holding[0]
    # Section 7 offers an `fx_offered` line's entry for `m` only and never matches it
    # automatically, so a `search` match there is named on no line.
    provisional = match.source == "search" and line.fx_offered
    if sum(e.count for e in line.entries) == 1 and not provisional:
        return {"line": line.id, "match_source": match.source}, line
    if match.source == "search":
        # Provisional, or shown with an identical entry: `a` is a create (R1).
        return None, None
    held: dict[str, object] = {
        "line": None,
        "match_source": match.source,
        "entry": entry.identity,
        "fingerprint": entry.fingerprint,
        "count": entry.count,
    }
    return held, None


def _allows_u(row: ReviewRow, line: Candidate, offer: Offer, named: Candidate | None) -> bool:
    """Whether R5 allows ``u`` on the line as a judgement under the row's offer."""
    if offer in ("orphan", "no_chosen_match", "fx_confirmation"):
        return False
    if offer == "full" and row.trade_match and line is named:
        return False  # there `u` means only the create over the proposed match
    # A line of the settlement evidence the review records in `shown`, whether or not the
    # row says it defers an assertion: `decide` reads the record, so a `-` there would
    # end a judgement in force.
    evidence = {
        (e.identity, e.fingerprint)
        for screen in row.screens
        if screen.name == "settlement"
        for e in screen.entries
    }
    if any((e.identity, e.fingerprint) in evidence for e in line.entries):
        return True
    return line.kind == "m" and offer in ("no_create", "no_create_multi")


def _check_shown(row: ReviewRow) -> None:
    """One line per entry (R2), and every entry a screen found on a line (R3)."""
    fingerprints = [line.entries[0].fingerprint for line in row.candidates]
    ids = [line.id for line in row.candidates]
    if len(set(fingerprints)) != len(fingerprints) or len(set(ids)) != len(ids):
        raise ValueError("a row shows one line for one review fingerprint")
    on_lines: Counter[tuple[str, str]] = Counter()
    for line in row.candidates:
        for entry in line.entries:
            on_lines[entry.identity, entry.fingerprint] += entry.count
    for screen in row.screens:
        found: Counter[tuple[str, str]] = Counter()
        for entry in screen.entries:
            found[entry.identity, entry.fingerprint] += entry.count
        if found - on_lines:
            raise ValueError("an approval binds only to entries the file shows")


# --- what is written ---------------------------------------------------------------------


def _check_amount(amount: object) -> None:
    if type(amount) is int or (isinstance(amount, str) and _UNITS.fullmatch(amount)):
        return
    raise TypeError("an amount is integer cents, or exact units as a decimal string")


def _shown(text: str) -> str:
    """Echoed text as the file shows it: one line, nothing invisible that acts on it."""
    return "".join(_SUBSTITUTE if unicodedata.category(c) in _UNSHOWABLE else c for c in text)


def _column(text: str) -> str:
    """:func:`_shown` for a column before the description, which holds no white space."""
    return "".join(_SUBSTITUTE if c.isspace() else c for c in _shown(text))


def _account_shown(account: str | None) -> str:
    """The account column of a staged account, of a row or of a part of its split: ``(none)``
    where there is none, or where its name reads as a placeholder of the column, which no
    Beancount ledger opens (proposal 0005 section 8.1). `review_parser` compares a column
    with this."""
    if not account or account in _PLACEHOLDERS:
        return _NO_ACCOUNT
    return _column(account)


def _components(account: str) -> list[str]:
    return _column(account).split(":")


def _money(amount: int | str, currency: str) -> str:
    if isinstance(amount, str):
        number = amount.replace(".", ",")
    else:
        sign = "-" if amount < 0 else ""
        number = f"{sign}{abs(amount) // 100},{abs(amount) % 100:02d}"
    return f"{number} {_column(currency)}"


@dataclass(frozen=True)
class _Line:
    """The columns of one line of the file that is not a comment."""

    id: str
    status: str
    date: str
    amount: str
    account: str
    text: str = ""


def _of_the_match(row: ReviewRow, row_id: str, offer: Offer) -> str | None:
    """The comment of a row whose `search` match a line of kind `m` shows. Where `a` confirms
    the match, that is which line it confirms, if another of the kind stands under the row,
    such as an entry booked since. Else it is how the user confirms the entry instead, and
    what `a` does.

    `a` confirms no match that section 7 only offers (the spec, R4, *An offered match*), one
    whose every such line is offered, by the two conditions of G3's exception: `m` does.
    And neither confirms an entry that `decide` would not take as things stand (G2): one that
    another row claims, or of which the ledger holds a copy, on the same line (R2), on another
    or on none."""
    match = row.match
    if (
        match is None
        or match.source != "search"
        or row.status not in ("pending", "approved")
        or offer not in _TAKES_CREATE
    ):
        return None
    holding = [
        line
        for line in row.candidates
        if line.kind == "m" and any(e.identity == match.entry for e in line.entries)
    ]
    if not holding:
        return None
    facts = row.confirming
    named = _named(row_id, holding)
    offered = all(line.fx_offered for line in holding)
    copied = _has_copy(row, holding[0])  # so have the others, if it is on several lines
    # Of the line's entries only the match counts: another row can claim its copy.
    claimed = any(
        (entry.identity, entry.fingerprint) in row.claimed
        for line in holding
        for entry in line.entries
        if entry.identity == match.entry
    )
    first = _CLEAR_U if any(line.unrelated for line in row.candidates) else ""
    does = _creates(row, row_id)
    if not offered and facts.creatable and _NO_ACCOUNT not in _accounts_shown(row):
        does = _ELSEWHERE  # over the account shown, `a` is refused (G2, G3)
    if offered and not claimed:
        way = _to_confirm(named) if copied else _m_on(named)
        return f"{_OFFERED_MATCH}{first}{way}; {does}"
    if not (copied or claimed):
        several = sum(line.kind == "m" for line in row.candidates) > 1
        return f"{first}a confirms {named}, {_THE_MATCHED}" if several else None
    way = _REMOVE_COPY
    if claimed:
        way = _COPIED_AND_CLAIMED if copied else _CLAIMED
    return f"{_THE_MATCHED} ({named}) cannot be confirmed now: {first}{way}; {does}"


def _accounts_shown(row: ReviewRow) -> list[str]:
    """The account columns of what is proposed: of each part of a split, else of the row."""
    if row.splits:
        return [_account_shown(part.account) for part in row.splits]
    return [_account_shown(row.destination)]


def _needed(row: ReviewRow, row_id: str) -> str:
    """The accounts `a` needs first, and on which parts of a split: one at all where the
    column shows ``(none)``, whatever is staged, and another where it shows an account."""
    needed = [
        "an account" if shown == _NO_ACCOUNT else "another account"
        for shown in _accounts_shown(row)
    ]
    if not row.confirming.change_parts:  # no split: the row's own account
        return needed[0]
    where: dict[str, list[str]] = {}
    for part in row.confirming.change_parts:
        where.setdefault(needed[part - 1], []).append(f"on {row_id}.{part}")
    return " and ".join(f"{what} {' and '.join(on)}" for what, on in where.items())


def _creates(row: ReviewRow, row_id: str) -> str:
    """What `a` does on a row whose match it does not confirm."""
    facts = row.confirming
    if not facts.creatable:
        return "this row cannot be created as shown"
    if not facts.change:
        return _BOOKS_AGAIN
    text = f"a needs {_needed(row, row_id)} first"
    if facts.own:
        return f"{text} and then {_AT_MOST_QUEUES}"
    if facts.multi:
        return f"{text}, not one of your own, and then books the line again"
    return (
        f"{text}: with an asset or liability account it then {_AT_MOST_QUEUES}, with any"
        " other it books the line again"
    )


def _offers_m(line: Candidate, offer: Offer) -> bool:
    """Whether the offer allows `m` on the line (the spec, R1)."""
    offered = offer == "full" or (offer == "fx_confirmation" and line.fx_offered)
    return line.kind == "m" and offered


def _named(row_id: str, lines: Sequence[Candidate]) -> str:
    """``lines`` as a comment names them, by their IDs; no more than a few of them."""
    named = [
        f"{row_id}.{line.id}" for line in sorted(lines, key=lambda line: (line.date, line.id))
    ]
    if len(named) > _NAMED_LINES:
        named = [*named[:_NAMED_LINES], _ELLIPSIS]
    return " or ".join(named)


def _m_on(named: str) -> str:
    return f"m on {named} confirms it"


def _to_confirm(named: str) -> str:
    """What stands in place of :func:`_m_on` where the ledger holds a copy of the entry."""
    return f"to confirm the entry of {named}, {_REMOVE_COPY}"


def _takes_m(row: ReviewRow, line: Candidate, offer: Offer) -> bool:
    """Whether `decide` takes `m` on the line as things stand: the offer allows it there, and
    the line stands for one entry (R2), of which the ledger holds no copy and which no other
    row claims (G2)."""
    return _offers_m(line, offer) and not _has_copy(row, line) and not _is_claimed(row, line)


def _may_be(row: ReviewRow, row_id: str, offer: Offer) -> str | None:
    """The comment of a row that an entry waits to be confirmed for, where its queue reason
    does not tell of the entry. Where the FX-leg gate no longer holds the row or the entry,
    nothing is left to confirm and no line takes `m`: the next `propose` matches the entry by
    itself, once the source account is configured."""
    if not row.may_be_in_ledger:
        return None
    if not row.fx_legs and not any(_offers_m(line, offer) for line in row.candidates):
        return _MAY_BE_IN_LEDGER + (_SEARCH_AGAIN if row.configured else _CONFIGURE)
    taking = [line for line in row.candidates if _takes_m(row, line, offer)]
    way = f"{_m_on(_named(row_id, taking))}; else " if taking else ""
    return f"{_MAY_BE_IN_LEDGER}{way}mark it s, or leave it at ?"


def _booked_beside(row: ReviewRow, row_id: str, offer: Offer) -> str | None:
    """The comment of a row without a match that `a` would create beside an entry that may
    be its line, where nothing else on the row says so. The entry can have been booked
    after `propose` searched for it, or `propose` matches no such row. One that another row
    claims is that row's line, so this one is a second payment. Where the queue reason tells
    of the entry, what is left to say is on which lines `decide` takes `m`."""
    lines = [
        line
        for line in row.candidates
        if any((e.identity, e.fingerprint) in row.unclaimed for e in line.entries)
    ]
    if row.match is not None or offer not in _TAKES_CREATE or row.may_be_in_ledger:
        return None
    offered = [line for line in lines if _offers_m(line, offer)]
    taking = [line for line in offered if _takes_m(row, line, offer)]
    if not lines or correlator.tells_of_entry(row.queue_reason):
        return f"{_OFFERED_MATCH}{_m_on(_named(row_id, taking))}" if taking else None
    # Of these only a copy keeps `m`. Of a line another row claims, the entry left without
    # the copy would be that row's.
    copied = [line for line in offered if not _is_claimed(row, line)]
    if taking:
        way = _m_on(_named(row_id, taking))
    elif copied:
        way = _to_confirm(_named(row_id, copied))
    elif offered or (row.queue_reason or "").startswith(_TRADE_LINE):
        way = _SKIP_IT
    else:
        way = _SEARCH_AGAIN if row.configured else _CONFIGURE
    return _BOOKED_BESIDE + way


def _other_side(row: ReviewRow, offer: Offer) -> str | None:
    """The comment of a row without a match that `a` would create beside an entry that may
    be the other side of its transfer: one found only in a destination account, which queues
    no row, or one of the amount-independent screen, which queues a row only where it was
    there when `propose` ran. The screens ignore the claims of other rows, and so does
    this: a side that another line has booked is what it warns of."""
    screened = {
        (entry.identity, entry.fingerprint)
        for screen in row.screens
        if screen.name in ("exact", "transfer")
        for entry in screen.entries
    }
    found = any(
        line.kind == "e" and any((e.identity, e.fingerprint) in screened for e in line.entries)
        for line in row.candidates
    )
    # Where an entry waits to be confirmed, `a` is refused, whatever the account.
    refused = row.may_be_in_ledger or offer not in _TAKES_CREATE
    return _OTHER_SIDE if found and row.match is None and not refused else None


def _comments(
    row: ReviewRow, row_id: str, offer: Offer, held: dict[str, object] | None
) -> list[str]:
    """The ``#`` lines above a row line. The one R1 wants directly above it comes last,
    above that the one of a held match or of a `search` match, and the pause above those."""
    notes: list[str] = []
    if row.method == "rule":
        notes.append("rule" if row.rule_id is None else f"rule {_shown(row.rule_id)}")
    elif row.method == "knn":
        top = " | ".join(
            f"{_column(account)} {f'{score:.2f}'.removeprefix('0')}"
            for account, score in row.knn
        )
        notes.append(f"knn: {top}" if top else "knn")
    elif row.method == "llm":
        notes.append("llm")
    hints = [] if row.doc_id is None else [f"doc {row.doc_id}"]
    if row.doc_count is not None:
        hints.append(f"doc candidates: {row.doc_count}")
    if hints:
        notes.append("; ".join(hints))
    if row.queue_reason is not None:
        notes.append(f"queued: {_shown(row.queue_reason)}")
    notes.extend([_IN_LEDGER] if row.in_ledger else [])
    notes.extend([_LOST_MATCH] if row.lost_match else [])
    beside = (
        _may_be(row, row_id, offer),
        _booked_beside(row, row_id, offer),
        _other_side(row, offer),
    )
    notes.extend(filter(None, beside))
    if row.clearing_destination is not None:
        notes.append("trade line: the clearing account is fixed")
    gate = "; ".join(
        f"{_column(leg.account)} {_column(leg.currency)}: {_shown(leg.result)}"
        for leg in row.fx_legs
    )
    no_create = offer in ("no_create", "no_create_multi")
    if gate and not no_create:
        notes.append(f"FX gate: {gate}")
    # A row whose own claim or unvalidated rebind causes the pause is not told of it.
    own_rebind = (
        row.match is not None and row.match.source == "rebound" and row.status != "applied"
    )
    if row.paused and not row.orphaned and not own_rebind:
        notes.append("matching is paused in this account: a matched entry changed")
    if held is not None and held["line"] is None:
        # A review withdraws the match of an `approved` row, never an `unverified` one's (R4).
        way = (
            "no mark in a review gives the match up, only `autobook resolve --reject` does"
            if row.status == "unverified"
            else "to withdraw the match, remove the copy and review again"
        )
        notes.append(f"match kept, not marked: an identical entry shares its line; {way}")
    notes.extend(filter(None, [_of_the_match(row, row_id, offer)]))
    if no_create:
        notes.append(f"out of scope ({gate}): no create" if gate else "out of scope: no create")
    return [f"#   {note}" for note in notes]


def _account_column(row: ReviewRow) -> str:
    if row.orphaned:
        return _ORPHANED
    if row.splits:
        return _SPLIT
    return _account_shown(row.clearing_destination or row.destination)


def _row_lines(row: ReviewRow, row_id: str, offer: Offer) -> list[str | _Line]:
    held, named = _held_match(row)
    lines: list[str | _Line] = [*_comments(row, row_id, offer, held)]
    lines.append(
        _Line(
            row_id,
            "a" if may_premark(row) else "?",
            row.date.isoformat(),
            _money(row.amount, row.currency),
            _account_column(row),
            _shown(row.description),
        )
    )
    if row.splits and not row.orphaned:
        source = Posting(row.source_account, row.amount, row.currency)
        lines.extend(_posting_lines(row, row_id, (source, *row.splits)))

    marked = None
    if row.match is not None and row.match.source != "search":
        marked = named
    for line in sorted(row.candidates, key=lambda c: (c.date, c.id)):
        count = sum(entry.count for entry in line.entries)
        notes = [f"{count} identical entries"] if count > 1 else []
        if line.destinations:
            notes.append("only in " + " and ".join(map(_column, line.destinations)))
        if notes:
            lines.append("#   " + "; ".join(notes))
        mark = "-"
        if line is marked:
            mark = "m"
        elif (
            line.unrelated
            # No `u` beside a pre-marked `m`, nor under a held match (R4, R5).
            and marked is None
            and (held is None or held["line"] is not None)
            and _allows_u(row, line, offer, named)
        ):
            mark = "u"
        line_id = f"{row_id}.{line.id}"
        lines.append(
            _Line(
                line_id,
                mark,
                line.date.isoformat(),
                _SPLIT
                if line.amount is None or line.currency is None
                else _money(line.amount, line.currency),
                _SPLIT if line.account is None else _column(line.account),
                _shown(line.narration),
            )
        )
        lines.extend(_posting_lines(row, line_id, line.postings, entry=True))
    return lines


def _posting_lines(
    row: ReviewRow, line_id: str, postings: Sequence[Posting], *, entry: bool = False
) -> list[_Line]:
    """The posting lines of the split proposed for ``row`` or, with ``entry``, of a candidate
    line under it. A candidate's accounts are the loaded ledger's, which opens none that
    reads as a placeholder.

    :raises UnshowableRowError: they are more than R9 can number.
    """
    if len(postings) > _MAX_POSTING_LINES:
        raise UnshowableRowError(row.proposal_id, entry=entry)
    return [
        _Line(
            f"{line_id}.{n}", ">", "", _money(p.amount, p.currency), _account_shown(p.account)
        )
        for n, p in enumerate(postings)
    ]


def _layout(review_id: str, lines: Sequence[str | _Line]) -> str:
    """Columns two spaces apart, each as wide as its widest value; amounts to the right."""
    columns = [line for line in lines if isinstance(line, _Line)]
    ids = max([len(c.id) for c in columns], default=_ROW_ID_LENGTH)
    amounts = max([len("amount"), *(len(c.amount) for c in columns)])
    accounts = max([len("account"), *(len(c.account) for c in columns)])
    written = [
        f"# autobook-review {review_id}",
        f"# {'id':<{ids - 2}}  st  {'date':<10}  {'amount':<{amounts}}  "
        f"{'account':<{accounts}}  description",
    ]
    for line in lines:
        if isinstance(line, str):
            written.append(line)
            continue
        written.append(
            _fitted(
                f"{line.id:<{ids}}  {line.status:<2}  {line.date:<10}  "
                f"{line.amount:>{amounts}}  {line.account:<{accounts}}  ",
                line.text,
            )
        )
    return "".join(f"{line}\n" for line in written)


def _fitted(columns: str, text: str) -> str:
    """The line of ``columns`` and the description ``text``, the description cut short
    with an ellipsis where the line would be longer than ``_WRITTEN_LINE_BYTES``. The
    description is echoed text, which the parser never reads; ``columns`` ends with the
    two spaces that keep the ellipsis out of the account column. Where there is no
    description, or one of white space only, as on every posting line, nothing is cut
    and there is no ellipsis: the parser would read it as a column. Columns too long by
    themselves are :func:`write_review_file`'s to refuse."""
    line = f"{columns}{text}".rstrip()
    if not text.strip() or len(line.encode()) <= _WRITTEN_LINE_BYTES:
        return line
    room = max(_WRITTEN_LINE_BYTES - len(columns.encode()) - len(_ELLIPSIS.encode()), 0)
    kept = text.encode()[:room].decode("utf-8", "ignore").rstrip()
    return f"{columns}{kept}{_ELLIPSIS}"


# --- the review record -------------------------------------------------------------------


def _recorded_amount(amount: int | str | None) -> dict[str, object]:
    return {"units": amount} if isinstance(amount, str) else {"amount_cents": amount}


def _recorded_entries(entries: Sequence[Entry]) -> list[dict[str, object]]:
    return [
        {"identity": e.identity, "fingerprint": e.fingerprint, "count": e.count}
        for e in entries
    ]


def _recorded_line(line: Candidate) -> dict[str, object]:
    postings = [
        {
            "account": _components(p.account),
            "currency": _column(p.currency),
            **_recorded_amount(p.amount),
        }
        for p in line.postings
    ]
    return {
        "id": line.id,
        "date": line.date.isoformat(),
        **_recorded_amount(line.amount),
        "currency": None if line.currency is None else _column(line.currency),
        "account": None if line.account is None else _components(line.account),
        "postings": postings or None,
        "fx_offered": line.fx_offered,
        "entries": _recorded_entries(line.entries),
    }


def _baseline(row: ReviewRow, offer: Offer) -> dict[str, object]:
    shown: dict[str, list[dict[str, object]]] = {}
    for screen in row.screens:
        shown.setdefault(screen.name, []).append(
            {
                "account": _components(screen.account),
                "entries": _recorded_entries(screen.entries),
            }
        )
    return {
        "offer": offer,
        "held_match": _held_match(row)[0],
        "orphaned_claim": row.match.entry if offer == "orphan" and row.match else None,
        "lines": [
            _recorded_line(c) for c in sorted(row.candidates, key=lambda c: (c.date, c.id))
        ],
        "shown": shown,
        "approved": None,
        "unrelated": None,
    }


def _row_ids(proposal_ids: Sequence[str]) -> dict[str, str]:
    """The ID each row is shown under: the last characters of its proposal ID, as many as
    tell the review's rows apart. Not the first ones: a ULID starts with its time."""
    if len(set(proposal_ids)) != len(proposal_ids):
        raise ValueError("a proposal is listed twice")
    length = _ROW_ID_LENGTH
    while len({p[-length:] for p in proposal_ids}) != len(proposal_ids):
        length += 1
    return {p: p[-length:] for p in proposal_ids}


def write_review_file(review_id: str, rows: Sequence[ReviewRow]) -> Review:
    """The review file of ``rows``, oldest line first, under the header of ``review_id``,
    and the review record that goes with it.

    :raises UnshowableRowError: a row or candidate line would need more posting lines than
        the parser reads.
    :raises ReviewTooLargeError: the file would be over a limit the parser refuses.
    """
    if not _REVIEW_ID.fullmatch(review_id):
        raise ValueError("a review ID is a bare ULID")
    ordered = sorted(rows, key=lambda row: (row.date, row.proposal_id))
    row_ids = _row_ids([row.proposal_id for row in ordered])
    offers: dict[str, Offer] = {}
    gate_results: dict[str, list[dict[str, object]]] = {}
    baselines: dict[str, dict[str, object]] = {}
    lines: list[str | _Line] = []
    for row in ordered:
        _check_shown(row)
        offer = offers[row.proposal_id] = _offer(row)
        lines.extend(_row_lines(row, row_ids[row.proposal_id], offer))
        # One object per FX leg the file shows, so a result is bound to its destination.
        gate_results[row.proposal_id] = [
            {
                "account": _components(leg.account),
                "currency": _column(leg.currency),
                "result": _shown(leg.result),
            }
            for leg in row.fx_legs
        ]
        # R3: the rows that show candidate lines, have a screen baseline, or have an
        # offer other than `full` and `no_chosen_match`.
        if row.candidates or row.screens or offer not in ("full", "no_chosen_match"):
            baselines[row.proposal_id] = _baseline(row, offer)
    text = _layout(review_id, lines)
    encoded = text.encode()
    if len(encoded) > MAX_FILE_BYTES or any(
        len(line) > MAX_LINE_BYTES for line in encoded.split(b"\n")
    ):
        raise ReviewTooLargeError
    return Review(review_id, text, row_ids, offers, gate_results, baselines)


# --- the pending queue -------------------------------------------------------------------


@dataclass(frozen=True)
class Books:
    """What ``review-file`` reads besides staging: the loaded ledger's chart of accounts
    and its ``existing`` contract, and the configured source accounts, colon-form, with
    their currencies."""

    coa: CoaContract
    existing: Callable[[ExistingRequest], ExistingContract] = field(repr=False)
    sources: Mapping[str, Collection[str]]


def _from_staging(pending: staging.PendingProposal) -> ReviewRow:
    """What staging holds of the row. It records no batch gate; what is not recorded
    stays unset, so the row is ``?``. What the ledger holds of the row is added by
    :func:`_with_entries`, which also puts the FX-leg gate's result in force in place of the
    one of the last ``propose``, held here.

    ``method`` describes what the classifier proposed. Where the user has typed over that
    (:func:`autobook.staging.holds_typed`), it is left out, so the row has no comment that
    names a rule or a model, and :func:`may_premark` never writes it ``a``."""
    legs = tuple(_leg(*leg) for leg in staging.load_fx_gate(pending.fx_gate))
    method = None if pending.typed else cast("Method | None", pending.method)
    knn: tuple[tuple[str, float], ...] = ()
    if (
        method == "knn"
        and pending.proposed_account is not None
        and pending.confidence is not None
    ):
        knn = ((pending.proposed_account, pending.confidence),)
    queued = None if pending.disposition is None else pending.disposition == "queue"
    return ReviewRow(
        proposal_id=pending.proposal_id,
        date=pending.post_date,
        amount=pending.amount,
        currency=pending.currency,
        source_account=pending.source_account,
        description=pending.name,
        # Where a split is proposed, one account would not be what is booked, so none is
        # shown; a stored value that is not the split form shows nothing.
        destination=None if pending.proposed_splits is not None else pending.proposed_account,
        splits=tuple(
            Posting(":".join(account), amount, pending.currency)
            for account, amount in staging.load_splits(pending.proposed_splits)
        ),
        method=method,
        rule_id=pending.rule_id,
        knn=knn,
        queue_reason=pending.queue_reason,
        gates=Gates(
            fx_leg=None if pending.fx_gate is None else not legs,
            unqueued=None if queued is None else not queued,
        ),
        fx_legs=legs,
        match=None
        if pending.matched_entry is None
        else Match(pending.matched_entry, cast("MatchSource", pending.match_source)),
        # By the legs the last `propose` stored, whose reason this is. Any other reason of such
        # a row is the search's or the gate's own, about the entry. That of a row with a kept
        # edit can go on, with what is known of a transfer.
        may_be_in_ledger=bool(pending.match_held)
        and (bool(legs) or (pending.queue_reason or "").startswith(correlator._NOT_CONFIGURED)),
    )


def _transfer_row(pending: staging.PendingProposal) -> correlator.TransferRow:
    """The row as the searches read it, with its proposed postings."""
    if pending.proposed_splits is not None:
        postings = tuple(staging.load_splits(pending.proposed_splits))
    elif pending.proposed_account:
        postings = ((tuple(pending.proposed_account.split(":")), -pending.amount),)
    else:
        postings = ()
    return correlator.TransferRow(
        pending.proposal_id,
        pending.source_account,
        pending.post_date,
        pending.amount,
        pending.currency,
        "pending",
        postings,
    )


def _places(number: Decimal) -> int:
    """The decimal places ``number`` states."""
    # The contract's numbers are finite, so the exponent is an integer.
    return max(-cast("int", number.as_tuple().exponent), 0)


def _units(numbers: Sequence[Decimal]) -> int | str:
    """The exact sum of ``numbers`` as the file holds an amount: integer cents, or, where
    it is no whole number of them, a decimal string with as many places as the number that
    states the most. So is one of more cents than ``_INTEGER_DIGITS`` holds, with the two
    places that the file shows either way.

    :raises ValueError: written out, it is longer than a line of the file can be. A plugin
        can post 1E+999999999.
    """
    total = exact_sum(numbers)
    sign, figures, _ = total.as_tuple()
    digits = "".join(map(str, figures)).rstrip("0")
    exponent = total.adjusted() - len(digits) + 1  # of the last digit that is not zero
    whole = exponent >= -_CENT_PLACES
    places = _CENT_PLACES if whole else max(map(_places, numbers))
    if max(places, total.adjusted()) > MAX_LINE_BYTES:
        raise ValueError("an amount the file cannot show")
    digits += "0" * (exponent + places)
    minus = "-" if sign else ""
    if whole and len(digits) <= _INTEGER_DIGITS:
        return int(f"{minus}{digits}")
    digits = digits.zfill(places + 1)
    return f"{minus}{digits[:-places]}.{digits[-places:]}"


def _other_account(
    entry: ExistingEntry, searched: tuple[str, ...]
) -> tuple[str | None, tuple[Posting, ...]]:
    """The account column of a candidate line: the other account of an entry of two
    postings in one currency, else ``(split)`` and every posting (the spec, R1)."""
    others = [p.account for p in entry.postings if p.account != searched]
    currencies = {p.units.currency for p in entry.postings}
    if len(entry.postings) == 2 and len(currencies) == 1 and len(others) == 1:  # noqa: PLR2004
        return ":".join(others[0]), ()
    return None, tuple(
        Posting(":".join(p.account), _units([Decimal(p.units.number)]), p.units.currency)
        for p in entry.postings
    )


def _lines(
    row: ReviewRow, searched: Sequence[correlator.Searched], known: fx_gate.Accounts
) -> tuple[tuple[Candidate, ...], tuple[Screen, ...]]:
    """The candidate lines of what the screens found, one for each review fingerprint,
    and what each screen found (the spec, R1 to R3)."""
    source = tuple(row.source_account.split(":"))
    screens: list[Screen] = []
    copies: dict[str, Counter[str]] = {}  # by fingerprint, then by identity
    entries: dict[str, ExistingEntry] = {}
    matching: set[str] = set()  # what passes the match predicate in the source account
    in_source: set[str] = set()
    elsewhere: dict[str, set[tuple[str, ...]]] = {}
    for found in searched:
        counted = Counter((f.identity, f.fingerprint) for f in found.entries)
        shown = tuple(Entry(*key, count) for key, count in counted.items())
        screens.append(Screen(found.screen, ":".join(found.account), shown))
        for each in found.entries:
            entries[each.fingerprint] = each.entry
            of_line = copies.setdefault(each.fingerprint, Counter())
            # Each screen finds every copy it finds at all, so the copies are never summed.
            of_line[each.identity] = max(
                of_line[each.identity], counted[each.identity, each.fingerprint]
            )
            if found.account == source:
                in_source.add(each.fingerprint)
                if found.screen == "exact":
                    matching.add(each.fingerprint)
            else:
                elsewhere.setdefault(each.fingerprint, set()).add(found.account)
    # Each screen runs in every account of the row, in the order of its postings.
    legs = [found.account for found in searched]
    lines: list[Candidate] = []
    for fingerprint, identities in copies.items():
        entry = entries[fingerprint]
        only = () if fingerprint in in_source else elsewhere[fingerprint]
        destinations = sorted(only, key=legs.index)
        account = destinations[0] if destinations else source
        kind: Literal["m", "e"] = "m" if fingerprint in matching else "e"
        other, postings = _other_account(entry, account)
        lines.append(
            Candidate(
                kind=kind,
                date=entry.date,
                entries=tuple(Entry(i, fingerprint, n) for i, n in identities.items()),
                amount=_units(entry.posted(account, row.currency)),
                currency=row.currency,
                account=other,
                postings=postings,
                narration=entry.narration or "",
                fx_offered=kind == "m"
                and fx_gate.only_offered(row.source_account, row.currency, entry, known),
                destinations=tuple(":".join(a) for a in destinations),
            )
        )
    return tuple(lines), tuple(screens)


def _is_open(account: CoaAccount | None, date: datetime.date) -> bool:
    """Whether the ledger has the account and it takes postings on ``date``, its first and its
    last day included."""
    return (
        account is not None
        and account.open <= date
        and (account.close is None or date <= account.close)
    )


def _unbookable(
    account: CoaAccount | None,
    date: datetime.date,
    currency: str,
    *,
    declared: bool = False,
) -> str | None:
    """Why a row of ``date`` and ``currency`` cannot book a posting to ``account``, or
    None. ``declared``: the account's `open` must name the currency; one that names none
    allows it only where ``declared`` is false (AGENTS.md, *The currency is read*)."""
    if account is None:
        return "no such account in the ledger"
    if not _is_open(account, date):
        return "the account is not open on the row's date"
    if (account.currencies or declared) and currency not in account.currencies:
        return "the account does not allow the row's currency"
    return None


def _proposed(row: ReviewRow) -> list[tuple[str, int]]:
    """The postings proposed for the row, each an account and its cents."""
    if row.splits:
        return [(part.account, cast("int", part.amount)) for part in row.splits]
    return [(row.destination, -row.amount)] if row.destination else []


def _leg(account: Sequence[str], currency: str, result: str) -> FxLeg:
    return FxLeg(":".join(account), currency, result)


def _held_now(
    row: ReviewRow,
    recorded: Mapping[str, str | None],
    chart: Mapping[str, CoaAccount],
    known: fx_gate.Accounts,
) -> tuple[FxLeg, ...]:
    """The legs the FX-leg gate holds of ``row`` (proposal 0005 section 7), on which the
    comments, the offer and the review record rest. ``row`` has those of the last ``propose``.

    The gate judges every posting proposed for the row, whether its account is open or not,
    under the ledger and the configuration in force, as `decide` does. So `decide` finds the
    same legs, and refuses an unchanged `a` into one that Autobook cannot book. Of a row
    without a proposal, whose destination validation discarded, only the stored legs are left,
    so their accounts and currencies are judged again.

    The one exception is a kept edit into an account that is not open. `propose` queues the
    row for that instead of having the gate judge the account. ``recorded`` holds each such
    account of the last ``propose``, with the result the gate would have had there. While the
    same accounts are not open, each with the same result, and the gate holds the same legs in
    the others, the stored legs stand, so that the review does not change without a change.
    Once any of this has changed, the whole result is shown, for these accounts too."""
    proposed = _proposed(row)
    postings = [(account, row.currency, cents) for account, cents in proposed] or [
        # The amount does not matter, as long as it is not zero.
        (leg.account, leg.currency, 1)
        for leg in row.fx_legs
    ]
    found = fx_gate.held_legs(
        row.source_account,
        [(tuple(account.split(":")), currency, cents) for account, currency, cents in postings],
        known,
    )
    legs = tuple(_leg(leg.account, leg.currency, leg.result) for leg in found)
    results = {leg.account: leg.result for leg in legs}
    shut = {
        account: results.get(account)
        for account, _ in proposed
        if not _is_open(chart.get(account), row.date)
    }
    others = tuple(leg for leg in legs if leg.account not in shut)
    # An earlier version told of such an account in the reason, but did not record which one.
    # Nothing tells it from one closed since, so until the next `propose` each account that is
    # not open now is taken for one that was not open then.
    reasons = (row.queue_reason or "").split(correlator._AND)
    unrecorded = not recorded and _NOT_OPEN in reasons
    unchanged = others == row.fx_legs and (unrecorded or shut == recorded)
    return row.fx_legs if unchanged else legs


def _confirming(row: ReviewRow, chart: Mapping[str, CoaAccount]) -> Confirming:
    """What `a` on ``row`` would do, as `decide` judges it now. ``row`` has the FX-leg gate's
    result in force."""
    parts = _proposed(row)
    excluded = {leg.account for leg in row.fx_legs if leg.result != fx_gate.UNKNOWN_CURRENCY}
    change = [
        number
        for number, (account, _) in enumerate(parts, 1)
        if account in excluded
        or _unbookable(chart.get(account), row.date, row.currency) is not None
    ]
    changed = [parts[number - 1][0] for number in change]
    source = chart.get(row.source_account)
    return Confirming(
        creatable=_unbookable(source, row.date, row.currency, declared=True) is None,
        change=bool(change) or not parts,
        change_parts=tuple(change) if row.splits else (),
        own=any(a in chart and chart[a].root in ("assets", "liabilities") for a in changed),
        multi=bool(row.multi_currency),
    )


def _with_entries(
    store: staging.Store,
    books: Books,
    pending: Sequence[staging.PendingProposal],
    rows: Sequence[ReviewRow],
) -> list[ReviewRow]:
    """``rows`` with what the loaded ledger holds of each, and with the FX-leg gate's result
    under that ledger and the configuration.

    :raises UnshowableRowError: the file cannot show an entry under a row.
    """
    currencies = store.held_currencies()
    for account, configured in books.sources.items():
        currencies.setdefault(account, set()).update(configured)
    known = fx_gate.accounts_of(currencies, books.coa)
    chart = {":".join(account.path): account for account in books.coa.accounts}
    matched = {p.proposal_id: p.matched_entry for p in pending if p.matched_entry}
    not_open = {
        p.proposal_id: {
            ":".join(account): result for account, _, result in staging.load_not_open(p.fx_gate)
        }
        for p in pending
    }
    found = correlator.find_shown(
        [_transfer_row(p) for p in pending],
        matched,
        store,
        books.coa,
        set().union(*currencies.values()),
        books.existing,
    )
    shown: list[ReviewRow] = []
    for row in rows:
        ledger = found[row.proposal_id]
        try:
            candidates, screens = _lines(row, ledger.searched, known)
        except (TypeError, ValueError):
            # The exception's words may quote the entry, so they are dropped.
            raise UnshowableRowError(row.proposal_id, entry=True) from None
        matching = [line for line in candidates if line.kind == "m"]
        held = {entry.identity for line in matching for entry in line.entries}
        legs = _held_now(row, not_open[row.proposal_id], chart, known)
        # Where staging records no result, the gate has not run on the row.
        passed = None if row.gates.fx_leg is None else not legs
        row = replace(  # noqa: PLW2901 - the row, completed
            row,
            multi_currency=len(currencies.get(row.source_account, ())) > 1,
            # A section 7 confirmation on the row's own ground: the gate holds its postings,
            # and an entry can be its match (the spec, *Offer*).
            fx_ground=bool(legs and matching),
            fx_legs=legs,
            gates=replace(row.gates, fx_leg=passed),
            candidates=candidates,
            screens=screens,
            in_ledger=row.match is not None and row.match.entry not in held and not ledger.lost,
            lost_match=ledger.lost,
            unclaimed=ledger.free,
            copied=ledger.copied,
            claimed=ledger.claimed,
            configured=row.source_account in books.sources,
        )
        shown.append(replace(row, confirming=_confirming(row, chart)))
    return shown


class UnshowableRowError(ValueError):
    """A staged row the file cannot show, or with ``entry`` one that has such an entry of
    the ledger under it. The message names its proposal ID, where that is one, and nothing
    else of the row or of the entry."""

    def __init__(self, proposal_id: object, *, entry: bool = False) -> None:
        shown = isinstance(proposal_id, str) and _PROPOSAL_ID.fullmatch(proposal_id)
        self.proposal_id = proposal_id if shown else None
        what = f"the staged row {proposal_id}" if shown else "a staged row"
        if entry:
            what = f"an entry of the ledger that may belong to {what}"
        super().__init__(f"{what} cannot be shown; nothing was recorded")


class ReviewTooLargeError(ValueError):
    """The file would be over a limit the parser refuses it for: :data:`MAX_FILE_BYTES`,
    or :data:`MAX_LINE_BYTES` for a line whose columns before the description are that
    long. Nothing of a row is quoted."""

    def __init__(self) -> None:
        super().__init__(
            f"the review file would be larger than `decide` reads ({MAX_FILE_BYTES} bytes,"
            f" {MAX_LINE_BYTES} bytes a line); nothing was recorded"
        )


def review_pending(store: staging.Store, books: Books) -> str | None:
    """The review file of the pending queue, its review recorded; None, with nothing
    recorded, if the queue is empty. The caller holds the store's transaction, so the
    review is recorded in the one that read the rows.

    :raises UnshowableRowError: a staged row, or an entry under it, is not one the file
        can show.
    """
    pending = staging.pending_queue(store)
    if not pending:
        return None
    rows: list[ReviewRow] = []
    for proposal in pending:
        try:
            rows.append(_from_staging(proposal))
        except (TypeError, ValueError):
            # The exception's words may quote the row, so they are dropped.
            raise UnshowableRowError(proposal.proposal_id) from None
    review = write_review_file(staging.new_ulid(), _with_entries(store, books, pending, rows))
    revisions = {
        p.proposal_id: {"row_id": review.row_ids[p.proposal_id], "revision": p.revision}
        for p in pending
    }
    store.record_review(review.review_id, revisions, review.gate_results, review.baselines)
    return review.text
