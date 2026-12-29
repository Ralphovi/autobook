"""Review-file parser — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Review file*), proposal
0005 sections 10.3 and 12, and the review-file specification
(``docs/design/specs/review-file/v1.md``, "the spec" below; R1 to R6 name its
requirements).

:func:`parse_review_file` is a pure function: the bytes of a saved file and the typed
facts staging, the review record and the chart of accounts hold in; one typed
:class:`Decision` per listed row out, or the first error, with its line number. It reads
and writes nothing. What a decision does to a row is
:mod:`autobook.pipeline.decide`'s (the spec, R4, stage 2).

No error quotes the file: a line number and a fixed reason, so a memo, a description or a
typed account never reaches standard error.

Pipeline module: must never import `gnucash`.
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from autobook.contracts import CoaAccount, CoaContract
from autobook.pipeline import fx_gate

# The renderer's own formatting and limits, so that what the parser compares and refuses
# cannot drift from what it writes.
from autobook.pipeline.review_file import (
    _UNSHOWABLE,
    MAX_FILE_BYTES,
    MAX_LINE_BYTES,
    _account_shown,
    _column,
    _components,
    _money,
    _shown,
    _unbookable,
)

__all__ = [
    "MAX_FILE_BYTES",
    "MAX_LINE_BYTES",
    "Account",
    "Decision",
    "ListedRow",
    "MatchChoice",
    "Refusal",
    "ReviewFacts",
    "ReviewFileError",
    "SplitPosting",
    "StagedRow",
    "StaleReviewError",
    "parse_review_file",
    "read_review_id",
]

Account = tuple[str, ...]
Kind = Literal["keep", "omitted", "create", "confirm", "match", "skip"]

_HEADER: Final = re.compile(r"# autobook-review ([0-9A-HJKMNP-TV-Z]{26}) *")
# A row's ID, then for a candidate line its kind and fingerprint, then a posting number,
# whose length is bounded so that it can always be read as one.
_ID: Final = re.compile(
    r"(?P<row>[^. ]+)(?:\.(?P<candidate>[me][0-9a-f]{12}))?(?:\.(?P<number>0|[1-9][0-9]{0,3}))?"
)
_ROW_ID: Final = re.compile(r"[0-9A-HJKMNP-TV-Z]{6,26}")
_TOKEN: Final = re.compile(r"[^ ]+")

_NONE: Final = "(none)"
_SPLIT: Final = "(split)"
_ORPHANED: Final = "(orphaned match)"

# The row statuses each offer allows (the spec, *Offer*, R4 K1, R5, R6). ``m`` is never
# one: it goes on a candidate line. No renderer writes ``evidence_only`` any more, but a
# review recorded before can hold it.
_STATUSES: Final[dict[str, str]] = {
    "full": "a?s",
    "fx_confirmation": "a?s",
    "no_chosen_match": "a?s",
    "orphan": "?",
    "evidence_only": "?",
    "no_create": "?",
    "no_create_multi": "?s",
}
# A bank line ends in the ledger (proposal 0005 section 11.2), so no mark rejects one. The
# one text for an `x`, whatever the row: not every row takes `s`, so it does not claim so.
_NO_REJECT: Final = (
    "`x` is no decision on a bank line: leave `?`, or mark `s` where the row takes it"
)
# The offers under which `a` creates, so a typed-over destination can change the searches.
_CREATING: Final = ("full", "fx_confirmation", "no_chosen_match")
# The offers under which the user may write a split: not a match, not FX-gated (proposal
# 0005 section 12, *A split the user writes*).
_WRITABLE: Final = ("full", "no_chosen_match")
# A part of a split the user writes: a whole number of cents, two decimals, as `_money`
# writes it; the parser re-renders it to refuse every other spelling.
_PART: Final = re.compile(r"(-?)([0-9]{1,15}),([0-9]{2}) (\S+)")

# Why the FX-leg gate or an unconfirmed entry refuses an `a`: fixed text.
_EXCLUDED: Final = (
    "the FX-leg gate excludes the row (FX leg or two currencies), so `a` cannot book it: "
    "mark it `s` and book it by hand, or type another account"
)
_UNCONFIRMED: Final = (
    "the entry in the ledger has to be confirmed first, so `a` cannot create beside it"
)
# Why an `a` that names no account is refused on a row that holds a match. Such a row shows
# none, and to ask for one would lead the user to book the entry a second time.
_NOT_CONFIRMED: Final = (
    "`a` does not confirm the entry this row is matched to; see the comment above the row"
)


class Refusal(ValueError):
    """The file is refused and nothing of it is recorded. ``line`` is its line number;
    a refusal of a row the file does not list names the row's ID instead."""

    def __init__(self, reason: str, line: int | None = None, row: str | None = None) -> None:
        self.reason = reason
        self.line = line
        if line is not None:
            where = f"review file line {line}"
        else:
            where = "review file" if row is None else f"review file, row {row} (not listed)"
        super().__init__(f"{where}: {reason}; nothing was recorded")


class ReviewFileError(Refusal):
    """The file did not parse (exit 5)."""


class StaleReviewError(Refusal):
    """The file's review is unknown, or a row of it is not in it or was re-proposed since
    (proposal 0005 section 10.3; exit 3)."""


# --- the facts ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SplitPosting:
    """One destination posting of a split, in integer cents with the ledger's sign."""

    account: Account
    amount: int


@dataclass(frozen=True)
class StagedRow:
    """What staging holds of a row. ``destination`` and ``splits`` are what was proposed,
    so what the review showed; no memo and no name is here."""

    proposal_id: str
    date: datetime.date
    amount: int  # integer cents, the source posting's
    currency: str
    source_account: Account
    status: str
    revision: int
    destination: Account | None = None
    splits: tuple[SplitPosting, ...] = ()
    clearing_destination: Account | None = None  # a recognised trade line's, fixed
    approved_account: Account | None = None
    approved_splits: tuple[SplitPosting, ...] = ()
    matched_entry: str | None = None
    match_source: str | None = None
    applied_entry: str | None = None
    human_correction: str | None = None
    orphaned: bool = False  # its claim is orphaned (proposal 0005 section 8.2)
    rule_id: str | None = None  # the rule that proposed it, where its method is `rule`
    match_held: bool = False  # an entry waits for the user: `a` cannot create beside it


@dataclass(frozen=True)
class ListedRow:
    """A row as the review record holds it: the ID shown, the revision it was shown at,
    and its object in ``reviews.baselines``, where it has one (the spec, R3)."""

    row_id: str
    revision: int
    baseline: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ReviewFacts:
    """Everything the parser knows besides the file. ``listed`` and ``staged`` are keyed
    by proposal ID; ``unlisted`` are the IDs staging holds that the review does not list;
    ``claims`` are the claims in force, as (source account, currency, entry, proposal).
    ``accounts`` is what the FX-leg gate knows of the accounts now, and ``gate_results``
    the gate results the review showed, by proposal ID, as the review record holds them."""

    review_id: str
    listed: Mapping[str, ListedRow]
    staged: Mapping[str, StagedRow]
    coa: CoaContract
    accounts: fx_gate.Accounts
    gate_results: Mapping[str, Sequence[Mapping[str, Any]]]
    unlisted: frozenset[str] = frozenset()
    claims: tuple[tuple[Account, str, str, str], ...] = ()


# --- the decisions -----------------------------------------------------------------------


@dataclass(frozen=True)
class MatchChoice:
    """The entry a match or a confirm names: the candidate line (None for a held match),
    its canonical identity, review fingerprint and count."""

    line: str | None
    identity: str
    fingerprint: str
    count: int = 1


@dataclass(frozen=True)
class Decision:
    """One listed row's decoded decision (the spec, R4, stage 1).

    ``destination`` or ``splits`` is the destination as saved; ``typed_over`` says it
    differs from what was proposed, and ``searches_changed`` that the edit changes the
    searches the review ran (R3). ``unrelated`` is what the file marks ``u`` (R5), in the
    shape of one screen of ``shown``. ``approval`` and ``approved_set`` are R3's.
    ``queued`` marks a create that records no approval: a trade line's fixed destination
    that has stopped being open. Two more do, both from the FX-leg gate:
    ``unshown_currency``, a destination typed over whose currency is unknown and which the
    review did not show so, and ``gate_changed``, a row nobody typed over whose result is
    no longer the one the review showed. ``reasserts`` marks a ``match`` that re-asserts
    the match the review held (``held_match`` ``chosen`` or ``rebound``), which G2 accepts
    only while the row still holds it.
    """

    proposal_id: str
    kind: Kind
    line: int | None = None  # the row line's number; None for a row the file omits
    destination: Account | None = None
    splits: tuple[SplitPosting, ...] = ()
    typed_over: bool = False
    searches_changed: bool = False
    queued: bool = False
    unshown_currency: bool = False
    gate_changed: bool = False
    match: MatchChoice | None = None
    held_source: str | None = None  # the review's held_match, its match_source
    reasserts: bool = False
    candidate_lines: tuple[str, ...] = ()
    marked_u: bool = False  # a candidate line is marked `u`, of whatever meaning
    judgement_lines: tuple[str, ...] = ()
    unrelated: tuple[Mapping[str, Any], ...] = ()
    approval: Mapping[str, Any] | None = None
    approved_set: Mapping[str, Any] | None = None


# --- framing -----------------------------------------------------------------------------


def _decode(data: bytes) -> list[str]:
    """The lines of the file, or the first breach of the framing limits."""
    if len(data) > MAX_FILE_BYTES:
        over = data[:MAX_FILE_BYTES].count(b"\n") + 1
        raise ReviewFileError(f"the file is larger than {MAX_FILE_BYTES} bytes", over)
    if data.startswith(b"\xef\xbb\xbf"):
        raise ReviewFileError("the file starts with a byte order mark", 1)
    raw = data.split(b"\n")
    for number, line in enumerate(raw, 1):
        if len(line) > MAX_LINE_BYTES:
            raise ReviewFileError(f"the line is longer than {MAX_LINE_BYTES} bytes", number)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        line_number = data[: exc.start].count(b"\n") + 1
        raise ReviewFileError("the file is not UTF-8", line_number) from None
    lines = text.split("\n")  # not splitlines(), which also ends a line at U+2028
    for number, line_text in enumerate(lines, 1):
        if any(unicodedata.category(c) in _UNSHOWABLE for c in line_text):
            raise ReviewFileError(
                "a control or format character (a tab, CR and bidi controls included)",
                number,
            )
    if lines[-1]:
        raise ReviewFileError("the last line does not end with a line feed", len(lines))
    return lines[:-1]


def _review_id(lines: Sequence[str]) -> str:
    header = _HEADER.fullmatch(lines[0]) if lines else None
    if header is None:
        raise StaleReviewError("no `# autobook-review <ULID>` header", 1)
    return header[1]


def read_review_id(data: bytes) -> str:
    """The review the file's header names; raises for a file without one, or whose
    framing is refused."""
    return _review_id(_decode(data))


# --- the lines ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Text:
    """The columns of one line. ``money`` is the amount and its currency."""

    number: int
    status: str
    money: str
    account: str
    date: str = ""


@dataclass
class _Block:
    """The lines of one row, by ID, so their order in the file says nothing."""

    row: _Text | None = None
    postings: dict[int, _Text] = field(default_factory=dict)
    candidates: dict[str, _Text] = field(default_factory=dict)
    candidate_postings: dict[str, dict[int, _Text]] = field(default_factory=dict)


# The columns a posting line has, and those a row or candidate line has before its
# description: with `(split)` in place of the amount and currency, one fewer.
_POSTING_COLUMNS: Final = 5
_COLUMNS: Final = 6


def _posting_columns(number: int, tokens: Sequence[str]) -> _Text:
    if len(tokens) != _POSTING_COLUMNS:
        raise ReviewFileError("a posting line has an ID, `>`, amount and account", number)
    if tokens[1] != ">":
        raise ReviewFileError("unknown status on a posting line", number)
    return _Text(number, ">", f"{tokens[2]} {tokens[3]}", tokens[4])


def _check_status(number: int, status: str, *, candidate: bool) -> None:
    if candidate:
        if status not in ("-", "m", "u"):
            raise ReviewFileError("unknown mark on a candidate line", number)
    elif status == "m":
        raise ReviewFileError("`m` goes on a candidate line, not a row line", number)
    elif status == "x":
        raise ReviewFileError(_NO_REJECT, number)
    elif status not in ("a", "?", "s"):
        raise ReviewFileError("unknown status", number)


def _columns(number: int, tokens: Sequence[str], *, candidate: bool) -> _Text:
    """The columns of a row or candidate line; the description is not read."""
    if len(tokens) < _COLUMNS - 1:
        raise ReviewFileError("a column is missing", number)
    status, day = tokens[1], tokens[2]
    _check_status(number, status, candidate=candidate)
    if candidate and tokens[3] == _SPLIT:
        return _Text(number, status, _SPLIT, tokens[4], day)
    if len(tokens) < _COLUMNS:
        raise ReviewFileError("a column is missing", number)
    account = tokens[5]
    if account == "(orphaned" and tokens[6:7] == ["match)"]:
        account = _ORPHANED
    return _Text(number, status, f"{tokens[3]} {tokens[4]}", account, day)


def _proposal(row_id: str, rows: Mapping[str, str], facts: ReviewFacts, number: int) -> str:
    """The listed proposal a line's row ID names, at the revision the review showed."""
    proposal = rows.get(row_id)
    if proposal is None:
        if not _ROW_ID.fullmatch(row_id):
            raise ReviewFileError("malformed ID", number)
        # Staged, but not in this review: a line pasted from another one.
        if any(other.endswith(row_id) for other in facts.unlisted):
            raise StaleReviewError("a row that is not in this review", number)
        raise ReviewFileError("unknown ID", number)
    staged = facts.staged.get(proposal)
    if staged is None or staged.revision != facts.listed[proposal].revision:
        raise StaleReviewError("the row was proposed again since this review", number)
    return proposal


def _blocks(lines: Sequence[str], facts: ReviewFacts) -> dict[str, _Block]:
    """Every line under its row, by proposal ID, or the first line that has no place."""
    rows = {listed.row_id: proposal for proposal, listed in facts.listed.items()}
    blocks: dict[str, _Block] = {}
    seen: set[tuple[str, str | None, str | None]] = set()
    for number, line in enumerate(lines[1:], 2):
        if line.startswith("#"):
            continue
        tokens = _TOKEN.findall(line)
        if not tokens:
            continue
        parts = _ID.fullmatch(tokens[0])
        if parts is None:
            raise ReviewFileError("malformed ID", number)
        candidate, posting = parts["candidate"], parts["number"]
        proposal = _proposal(parts["row"], rows, facts, number)
        if (proposal, candidate, posting) in seen:
            raise ReviewFileError("the ID occurs twice", number)
        seen.add((proposal, candidate, posting))
        text = (
            _columns(number, tokens, candidate=candidate is not None)
            if posting is None
            else _posting_columns(number, tokens)
        )
        block = blocks.setdefault(proposal, _Block())
        if candidate is None and posting is None:
            block.row = text
        elif candidate is None:
            block.postings[int(posting)] = text
        elif posting is None:
            block.candidates[candidate] = text
        else:
            block.candidate_postings.setdefault(candidate, {})[int(posting)] = text
    _check_parents(blocks)
    return blocks


def _check_parents(blocks: Mapping[str, _Block]) -> None:
    parentless: list[int] = []
    for block in blocks.values():
        if block.row is None:
            parentless += [line.number for line in block.postings.values()]
            parentless += [line.number for line in block.candidates.values()]
        for candidate, postings in block.candidate_postings.items():
            if block.row is None or candidate not in block.candidates:
                parentless += [line.number for line in postings.values()]
    if parentless:
        raise ReviewFileError("a line with no parent line", min(parentless))


# --- one row -----------------------------------------------------------------------------


class _Chart:
    def __init__(self, coa: CoaContract) -> None:
        self.accounts: dict[Account, CoaAccount] = {a.path: a for a in coa.accounts}
        # The user's own accounts, whose postings are searched as transfers.
        self.own = {a.path for a in coa.accounts if a.root in ("assets", "liabilities")}

    def bookable(
        self, account: Account, row: StagedRow, *, declared: bool = False
    ) -> str | None:
        """Why the row cannot book a posting to ``account``, or None; ``declared`` as for
        :func:`~autobook.pipeline.review_file._unbookable`."""
        entry = self.accounts.get(account)
        return _unbookable(entry, row.date, row.currency, declared=declared)

    def searches(
        self, row: StagedRow, destination: Account | None, splits: Sequence[SplitPosting]
    ) -> set[tuple[Account, int]]:
        """The destination searches the postings give (the spec, R3): none for those that
        add up to nothing."""
        legs: Counter[Account] = Counter()
        for account, amount in _postings(row, destination, splits):
            if account in self.own:
                legs[account] += amount
        return {(account, amount) for account, amount in legs.items() if amount}


def _parsed(column: str) -> Account:
    return tuple(column.split(":"))


def _shown_account(account: Account | None) -> str:
    return _account_shown(None if account is None else ":".join(account))


def _left_as_shown(column: str, account: Account | None) -> bool:
    """Whether the column is as a review showed the staged account. A review written before
    a name that reads as a placeholder was shown as ``(none)`` shows the name itself, and it
    can still be saved (the spec, R11)."""
    if column == _shown_account(account):
        return True
    return account is not None and column == _column(":".join(account))


def _typed(
    chart: _Chart, column: str, proposed: Account | None, number: int
) -> tuple[Account | None, bool]:
    """The account a destination column holds, and whether it was typed over. A column
    left as the renderer showed it is the staged account, never the shown text read back,
    which escaping may have changed. An account typed in must be one the ledger has, byte
    for byte."""
    if _left_as_shown(column, proposed):
        return proposed, False
    if column == _NONE:
        return None, True
    account = _parsed(column)
    if account not in chart.accounts:
        raise ReviewFileError("no such account in the ledger", number)
    return account, True


def _source_as_destination(
    account: Account | None, row: StagedRow, *, approving: bool, number: int
) -> None:
    """A typed or approved destination is never the source account (proposal 0005
    section 12). One proposed so and left unapproved refuses no file."""
    if approving and account == row.source_account:
        raise ReviewFileError("the destination is the source account", number)


def _destinations(
    chart: _Chart, row: StagedRow, block: _Block, offer: str
) -> tuple[Account | None, tuple[SplitPosting, ...], bool, bool]:
    """The row line and its split posting lines against staging: the saved destination,
    or split, whether it was typed over, and whether the split is one the user wrote."""
    line = block.row
    assert line is not None  # noqa: S101 - `_check_parents` and the caller see to it
    if line.date != row.date.isoformat():
        raise ReviewFileError("the date differs from staging", line.number)
    if line.money != _money(row.amount, row.currency):
        raise ReviewFileError("the amount or currency differs from staging", line.number)
    orphan = offer == "orphan"
    proposed = row.clearing_destination or row.destination
    # An older review shows `(split)` for a staged account of that name, with no posting line.
    named = not block.postings and _left_as_shown(line.account, proposed)
    split = (bool(row.splits) or (line.account == _SPLIT and not named)) and not orphan
    if block.postings and not split:
        first = min(posting.number for posting in block.postings.values())
        raise ReviewFileError("a posting line on a row that has none", first)
    if orphan or split:
        if line.account != (_ORPHANED if orphan else _SPLIT):
            raise ReviewFileError("this account column cannot be edited", line.number)
        if not split:
            return None, (), False, False
        if row.splits and _as_proposed(row, block):
            saved, edited = _split_postings(chart, row, block, line)
            return None, saved, edited, False
        return None, _written_split(chart, row, block, line, offer), True, True

    if row.clearing_destination is not None and line.account != _shown_account(proposed):
        raise ReviewFileError("a trade line's clearing account is fixed", line.number)
    account, typed_over = _typed(chart, line.account, proposed, line.number)
    approving = typed_over or line.status == "a"
    _source_as_destination(account, row, approving=approving, number=line.number)
    return account, (), typed_over, False


def _as_proposed(row: StagedRow, block: _Block) -> bool:
    """Whether the posting lines are the proposed split's, every amount as staged. A split
    whose amounts or parts differ is one the user writes (proposal 0005 section 12)."""
    if set(block.postings) != set(range(len(row.splits) + 1)):
        return False
    return all(
        block.postings[number].money == _money(proposal.amount, row.currency)
        for number, proposal in enumerate(row.splits, 1)
    )


def _source_posting(row: StagedRow, block: _Block, line: _Text) -> None:
    """The source posting `.0`: present, and the bank's, exactly as staged."""
    source = block.postings.get(0)
    if source is None:
        raise ReviewFileError("a split row is missing a posting line", line.number)
    if source.money != _money(row.amount, row.currency):
        raise ReviewFileError("the amount or currency differs from staging", source.number)
    if source.account != _shown_account(row.source_account):
        raise ReviewFileError("the source account cannot be edited", source.number)


def _part(posting: _Text, row: StagedRow) -> int:
    """A part's amount in integer cents: non-zero, whole cents, in the row's currency."""
    shape = _PART.fullmatch(posting.money)
    if shape is not None:
        sign, units, cents, _ = shape.groups()
        amount = (int(units) * 100 + int(cents)) * (-1 if sign else 1)
        if amount != 0 and _money(amount, row.currency) == posting.money:
            return amount
    raise ReviewFileError(
        "a part is not a non-zero amount in whole cents in the row's currency",
        posting.number,
    )


def _untouched_parts(row: StagedRow) -> dict[tuple[int, str], Account]:
    """The staged account of each part of the proposed split, by its posting number and the
    account column the review showed for it. A part shown as another part of the proposal
    with another account is left out: the file does not say which of them such a column
    means."""
    parts = [(_shown_account(p.account), p.account) for p in row.splits]
    accounts = Counter(column for column, _ in set(parts))
    return {
        (number, column): account
        for number, (column, account) in enumerate(parts, 1)
        if accounts[column] == 1
    }


def _written_split(
    chart: _Chart, row: StagedRow, block: _Block, line: _Text, offer: str
) -> tuple[SplitPosting, ...]:
    """A split the user writes (proposal 0005 section 12): the source posting as staged,
    then two parts or more, numbered without gaps, summing exactly to minus the source
    posting in integer cents, each to an account of the chart that is neither the source
    account nor under the Equity root. A part of the proposed split whose account column is
    left as shown is to its staged account; any other account is read as typed."""
    if row.clearing_destination is not None:
        raise ReviewFileError("a trade line's clearing account is fixed", line.number)
    if offer not in _WRITABLE:
        raise ReviewFileError("the review did not offer a split on this row", line.number)
    count = len(block.postings)
    for number, posting in sorted(block.postings.items()):
        if number >= count:
            raise ReviewFileError("posting number out of range", posting.number)
    _source_posting(row, block, line)
    if count < 3:  # noqa: PLR2004 - the source posting and two parts
        raise ReviewFileError("a split needs two parts or more", line.number)
    untouched = _untouched_parts(row)
    saved: list[SplitPosting] = []
    for number in range(1, count):
        posting = block.postings[number]
        amount = _part(posting, row)
        account = untouched.get((number, posting.account)) or _parsed(posting.account)
        entry = chart.accounts.get(account)
        if entry is None:
            raise ReviewFileError("no such account in the ledger", posting.number)
        if entry.root == "equity":
            raise ReviewFileError("a part of a split cannot book to equity", posting.number)
        _source_as_destination(account, row, approving=True, number=posting.number)
        saved.append(SplitPosting(account, amount))
    if row.amount + sum(p.amount for p in saved) != 0:
        raise ReviewFileError("the split does not sum to zero", line.number)
    return tuple(saved)


def _split_postings(
    chart: _Chart, row: StagedRow, block: _Block, line: _Text
) -> tuple[tuple[SplitPosting, ...], bool]:
    """A split's posting lines, the source posting first: the saved destination postings,
    and whether an account was typed over. Every amount and the source account are
    staging's, and all of them sum to exactly zero."""
    for number, posting in sorted(block.postings.items()):
        if number > len(row.splits):
            raise ReviewFileError("posting number out of range", posting.number)
    if len(block.postings) != len(row.splits) + 1:
        raise ReviewFileError("a split row is missing a posting line", line.number)
    _source_posting(row, block, line)
    saved: list[SplitPosting] = []
    edited = False
    for number, proposal in enumerate(row.splits, 1):
        posting = block.postings[number]
        if posting.money != _money(proposal.amount, row.currency):
            raise ReviewFileError("the amount or currency differs from staging", posting.number)
        account, typed_over = _typed(chart, posting.account, proposal.account, posting.number)
        if account is None:
            raise ReviewFileError("a posting needs an account", posting.number)
        approving = typed_over or line.status == "a"
        _source_as_destination(account, row, approving=approving, number=posting.number)
        edited = edited or typed_over
        saved.append(SplitPosting(account, proposal.amount))
    if row.amount + sum(p.amount for p in saved) != 0:
        raise ReviewFileError("the split does not sum to zero", line.number)
    return tuple(saved), edited


def _recorded_money(record: Mapping[str, Any]) -> str:
    """An amount of the review record (R3) as the file shows it."""
    if record.get("currency") is None:
        return _SPLIT
    amount = record["units"] if "units" in record else record["amount_cents"]
    return _money(amount, record["currency"])


def _recorded_account(path: Sequence[str] | None) -> str:
    return _SPLIT if path is None else ":".join(path)


def _check_candidates(block: _Block, records: Mapping[str, Mapping[str, Any]]) -> None:
    """The candidate lines against the review record: all of them, read-only but for the
    mark (R1)."""
    line = block.row
    assert line is not None  # noqa: S101 - `_check_parents` and the caller see to it
    for name, candidate in block.candidates.items():
        if name not in records:
            raise ReviewFileError("a candidate the review did not show", candidate.number)
    for name, record in records.items():
        shown = block.candidates.get(name)
        if shown is None:
            raise ReviewFileError("a candidate line of the row is missing", line.number)
        if shown.date != record["date"]:
            raise ReviewFileError("the date differs from the review", shown.number)
        if shown.money != _recorded_money(record):
            raise ReviewFileError(
                "the amount or currency differs from the review", shown.number
            )
        if shown.account != _recorded_account(record["account"]):
            raise ReviewFileError("the account differs from the review", shown.number)
        _check_candidate_postings(
            shown, block.candidate_postings.get(name, {}), record.get("postings") or []
        )


def _check_candidate_postings(
    shown: _Text, postings: Mapping[int, _Text], records: Sequence[Mapping[str, Any]]
) -> None:
    for number, posting in sorted(postings.items()):
        if number >= len(records):
            raise ReviewFileError("posting number out of range", posting.number)
    if len(postings) != len(records):
        raise ReviewFileError("a candidate is missing a posting line", shown.number)
    for number, record in enumerate(records):
        posting = postings[number]
        if posting.money != _recorded_money(record):
            raise ReviewFileError(
                "the amount or currency differs from the review", posting.number
            )
        if posting.account != _recorded_account(record["account"]):
            raise ReviewFileError("the account differs from the review", posting.number)


def _pairs(entries: Sequence[Mapping[str, Any]]) -> Counter[tuple[str, str]]:
    found: Counter[tuple[str, str]] = Counter()
    for entry in entries:
        found[entry["identity"], entry["fingerprint"]] += entry["count"]
    return found


def _check_shown(baseline: Mapping[str, Any], number: int) -> None:
    """R3, *Every shown entry is on a line*: an approval binds only to what was shown."""
    on_lines = [_pairs(line["entries"]) for line in baseline.get("lines", [])]
    for screen in baseline.get("shown", {}).values():
        for searched in screen:
            for pair, count in _pairs(searched["entries"]).items():
                holding = [line[pair] for line in on_lines if pair in line]
                if len(holding) != 1 or holding[0] < count:
                    raise ReviewFileError(
                        "the review records an entry that no line shows", number
                    )


def _allows_u(offer: str, name: str, record: Mapping[str, Any], evidence: set[Any]) -> bool:
    """Whether R5 allows ``u`` on the candidate line as a judgement."""
    if offer in ("orphan", "no_chosen_match", "fx_confirmation"):
        return False
    if evidence & set(_pairs(record["entries"])):
        return True
    return name[0] == "m" and offer in ("no_create", "no_create_multi", "evidence_only")


def _choice(name: str, record: Mapping[str, Any]) -> MatchChoice:
    entry = record["entries"][0]
    return MatchChoice(name, entry["identity"], entry["fingerprint"], entry["count"])


def _held_choice(held: Mapping[str, Any]) -> MatchChoice:
    return MatchChoice(None, held["entry"], held["fingerprint"], held["count"])


@dataclass(frozen=True)
class _Marks:
    """One row's candidate lines as the file marks them, over what the review record
    holds of the row."""

    offer: str
    records: Mapping[str, Mapping[str, Any]]
    held: Mapping[str, Any] | None
    matched: str | None  # the line marked `m`
    unrelated: tuple[str, ...]  # the lines marked `u`
    judgement: tuple[str, ...]  # the lines R5 allows `u` on as a judgement
    create_u: bool  # the `u` of R1's create over an automatic trade match

    @property
    def held_line(self) -> str | None:
        return None if self.held is None else self.held["line"]

    @property
    def held_source(self) -> str | None:
        return None if self.held is None else self.held["match_source"]


def _marks(baseline: Mapping[str, Any], block: _Block) -> _Marks:
    """The marks of the row's candidate lines, or why the review does not allow them."""
    line = block.row
    assert line is not None  # noqa: S101 - `_check_parents` and the caller see to it
    offer: str = baseline.get("offer", "no_chosen_match")
    records = {record["id"]: record for record in baseline.get("lines", [])}
    held = baseline.get("held_match")
    marked = [name for name, text in block.candidates.items() if text.status == "m"]
    unrelated = tuple(n for n, text in block.candidates.items() if text.status == "u")
    # Under `full`, `u` on the proposed match's line has one meaning: with `a`, the
    # create over an automatic trade match (R1).
    proposed_line = None
    if offer == "full" and held is not None and held["match_source"] == "search":
        proposed_line = held["line"]
    create_u = line.status == "a" and proposed_line is not None
    create_u = create_u and unrelated == (proposed_line,)
    evidence = {
        pair
        for screen in baseline.get("shown", {}).get("settlement", [])
        for pair in _pairs(screen["entries"])
    }
    judgement = tuple(
        name
        for name, record in records.items()
        if name != proposed_line and _allows_u(offer, name, record, evidence)
    )
    if len(marked) > 1:
        raise ReviewFileError("two `m` under one row", block.candidates[marked[1]].number)
    marks = _Marks(
        offer,
        records,
        held,
        marked[0] if marked else None,
        unrelated,
        judgement,
        create_u,
    )
    _check_m(marks, block, line)
    _check_u(marks, block, line)
    return marks


def _check_m(marks: _Marks, block: _Block, line: _Text) -> None:
    """Where ``m`` is legal (R1, R2)."""
    name = marks.matched
    if name is None:
        return
    number = block.candidates[name].number
    if line.status != "?" or marks.unrelated:
        raise ReviewFileError("`m` goes with no other decision", number)
    if name[0] != "m":
        raise ReviewFileError("this candidate cannot be the match", number)
    record = marks.records[name]
    seen_again = marks.held_line == name and marks.held_source != "search"
    offered = (
        marks.offer in ("full", "orphan", "no_create", "no_create_multi")
        or (marks.offer == "fx_confirmation" and record["fx_offered"])
        or (marks.offer != "evidence_only" and seen_again)
    )
    if not offered:
        raise ReviewFileError("`m` is not offered on this line", number)
    if sum(entry["count"] for entry in record["entries"]) != 1:
        raise ReviewFileError("identical entries share this line: no one entry", number)


def _check_u(marks: _Marks, block: _Block, line: _Text) -> None:
    """Where ``u`` is legal (R1, R5)."""
    if not marks.unrelated or marks.create_u:
        return
    first = block.candidates[marks.unrelated[0]].number
    if line.status == "a":
        raise ReviewFileError("`a` with `u`", first)
    if marks.held is not None and marks.held_line is None:
        raise ReviewFileError("`u` beside a held match", first)
    for name in marks.unrelated:
        if name not in marks.judgement:
            raise ReviewFileError(
                "`u` is not offered on this line", block.candidates[name].number
            )


def _decoded(
    status: str, marks: _Marks, *, typed_over: bool
) -> tuple[Kind, MatchChoice | None]:
    """R4, stage 1: the one decision the file shows for a row it lists. ``a`` over an
    account typed over is a create to that account, never a confirm of the proposed
    match, which the edit replaced (the spec, C129)."""
    held, held_line = marks.held, marks.held_line
    if marks.matched is not None:
        return "match", _choice(marks.matched, marks.records[marks.matched])
    if status == "a":
        confirm = marks.held_source == "search" and not marks.create_u and not typed_over
        if confirm and held_line:
            return "confirm", _choice(held_line, marks.records[held_line])
        return "create", None
    if status == "?":
        if held is not None and held_line is None:
            return "match", _held_choice(held)
        return "keep", None
    return "skip", None


def _checked_create(
    chart: _Chart,
    row: StagedRow,
    destination: Account | None,
    splits: Sequence[SplitPosting],
    number: int,
) -> bool:
    """Every account a create books is open on the row's date and allows its currency;
    the source account's `open` names it. True where only an account the file cannot
    change is not: a trade line's untouched clearing account, or the source account the
    ledger closed or changed since staging. That queues the row and refuses nothing
    (proposal 0005 sections 12 and 18.1; AGENTS.md, *Accounts must be open*)."""
    accounts = [p.account for p in splits]
    if not splits:
        if destination is None:
            needed = "a row marked `a` needs an account"
            raise ReviewFileError(_NOT_CONFIRMED if row.matched_entry else needed, number)
        accounts = [destination]
    queued = chart.bookable(row.source_account, row, declared=True) is not None
    for account in accounts:
        reason = chart.bookable(account, row)
        if reason is None:
            continue
        if account != row.clearing_destination:
            raise ReviewFileError(reason, number)
        queued = True
    return queued


def _approval(kind: Kind, match: MatchChoice | None) -> dict[str, Any] | None:
    """What R3 has `decide` record as ``approved`` for the decision."""
    if kind == "create":
        return {"decision": "create", "match": None}
    if match is None:
        return None
    return {
        "decision": "match",
        "match": {"identity": match.identity, "fingerprint": match.fingerprint},
    }


def _postings(
    row: StagedRow, destination: Account | None, splits: Sequence[SplitPosting]
) -> list[tuple[Account, int]]:
    """The destination postings of the row as saved, each an account and its cents."""
    if destination is not None:
        return [(destination, -row.amount)]
    return [(p.account, p.amount) for p in splits]


def _gate(
    facts: ReviewFacts,
    row: StagedRow,
    postings: Sequence[tuple[Account, int]],
    *,
    typed_over: bool,
    number: int,
) -> tuple[bool, bool]:
    """The FX-leg gate over the saved postings of a row marked ``a``: ``unshown_currency``
    and ``gate_changed`` as :class:`Decision` holds them. It refuses the file for a leg
    Autobook cannot book. A row nobody typed over is compared with what the review showed
    first, and one that differs is left as it is, nothing about it refused."""
    source = ":".join(row.source_account)
    moved = [(account, row.currency, cents) for account, cents in postings]
    legs = fx_gate.held_legs(source, moved, facts.accounts)
    # As the review record writes a leg.
    found = {
        (tuple(_components(":".join(leg.account))), _column(leg.currency), _shown(leg.result))
        for leg in legs
    }
    shown = {
        (tuple(leg["account"]), leg["currency"], leg["result"])
        for leg in facts.gate_results.get(row.proposal_id, ())
    }
    if not typed_over and found != shown:
        return False, True
    if fx_gate.excludes(legs):
        raise ReviewFileError(_EXCLUDED, number)
    # The legs left are of unknown currency, and only an edit brings one the review did not
    # show.
    return not found <= shown, False


def _decision(
    facts: ReviewFacts, chart: _Chart, row: StagedRow, listed: ListedRow, block: _Block
) -> Decision:
    """The one decision the file gives a row it lists, or why it gives none."""
    line = block.row
    assert line is not None  # noqa: S101 - `_check_parents` and the caller see to it
    baseline = listed.baseline or {}
    offer: str = baseline.get("offer", "no_chosen_match")
    destination, splits, typed_over, written = _destinations(chart, row, block, offer)
    _check_candidates(block, {r["id"]: r for r in baseline.get("lines", [])})
    if line.status not in _STATUSES[offer]:
        raise ReviewFileError("the review did not offer this status for the row", line.number)
    marks = _marks(baseline, block)
    if line.status == "a" or marks.matched is not None:
        _check_shown(baseline, line.number)
    kind, match = _decoded(line.status, marks, typed_over=typed_over)
    if written and kind in ("match", "confirm"):
        raise ReviewFileError("a split the user writes is not a match", line.number)
    # A match the review held, or the line it pre-marked, re-asserts that match (G2).
    reasserts = kind == "match" and (
        marks.matched is None
        or (marks.matched == marks.held_line and marks.held_source in ("chosen", "rebound"))
    )

    # R3, *A destination typed over*: it applies where the review ran searches.
    searches_changed = (
        kind in ("create", "confirm")
        and offer in _CREATING
        and bool(baseline.get("shown"))
        and chart.searches(row, destination, splits)
        != chart.searches(row, row.clearing_destination or row.destination, row.splits)
    )
    queued = unshown_currency = gate_changed = False
    if kind == "create" and row.status != "applied":
        if row.match_held:
            raise ReviewFileError(_UNCONFIRMED, line.number)
        postings = _postings(row, destination, splits)
        if postings:
            unshown_currency, gate_changed = _gate(
                facts, row, postings, typed_over=typed_over, number=line.number
            )
        if not gate_changed:
            queued = _checked_create(chart, row, destination, splits, line.number)
    unapproved = searches_changed or queued or unshown_currency or gate_changed
    approval = None if unapproved else _approval(kind, match)
    judged = [] if marks.create_u else [marks.records[name] for name in marks.unrelated]
    return Decision(
        row.proposal_id,
        kind,
        line.number,
        destination=destination,
        splits=splits,
        typed_over=typed_over,
        searches_changed=searches_changed,
        queued=queued,
        unshown_currency=unshown_currency,
        gate_changed=gate_changed,
        match=match,
        held_source=marks.held_source,
        reasserts=reasserts,
        candidate_lines=tuple(block.candidates),
        marked_u=bool(marks.unrelated),
        judgement_lines=marks.judgement,
        unrelated=_judgement(row, judged),
        approval=approval,
        approved_set=None if approval is None else baseline.get("shown"),
    )


def _judgement(
    row: StagedRow, records: Sequence[Mapping[str, Any]]
) -> tuple[Mapping[str, Any], ...]:
    """The entries of the lines marked ``u``. Every line R5 allows it on was searched in
    the row's source account."""
    entries = [entry for record in records for entry in record["entries"]]
    if not entries:
        return ()
    return ({"account": list(row.source_account), "entries": entries},)


def _omitted(row: StagedRow, listed: ListedRow) -> Decision:
    baseline = listed.baseline or {}
    held = baseline.get("held_match")
    held_source = None if held is None else held["match_source"]
    if held is not None and held["line"] is None:
        # The row left out approves the held match, as the row saved as written does (C32).
        match = _held_choice(held)
        return Decision(
            row.proposal_id,
            "match",
            match=match,
            held_source=held_source,
            reasserts=True,
            approval=_approval("match", match),
            approved_set=baseline.get("shown"),
        )
    return Decision(row.proposal_id, "omitted", held_source=held_source)


def parse_review_file(data: bytes, facts: ReviewFacts) -> tuple[Decision, ...]:
    """The decisions of the saved file ``data``: one for each row it lists, in the order
    of their row lines, then one for each row of the review it omits. A row re-proposed
    since the review and not listed is not decided.

    :raises ReviewFileError: the file does not parse (the first such line).
    :raises StaleReviewError: the file is not of a current review.
    """
    lines = _decode(data)
    if _review_id(lines) != facts.review_id:
        raise StaleReviewError("the header names another review", 1)
    blocks = _blocks(lines, facts)
    chart = _Chart(facts.coa)
    listed_blocks = sorted(
        blocks.items(), key=lambda item: item[1].row.number if item[1].row else 0
    )
    decisions = [
        _decision(facts, chart, facts.staged[proposal], facts.listed[proposal], block)
        for proposal, block in listed_blocks
    ]
    for proposal, listed in facts.listed.items():
        row = facts.staged.get(proposal)
        if proposal not in blocks and row is not None and row.revision == listed.revision:
            decisions.append(_omitted(row, listed))
    _check_matches(decisions, facts)
    return tuple(decisions)


def _check_matches(decisions: Sequence[Decision], facts: ReviewFacts) -> None:
    """No two matches of one file on one entry in one source account and currency."""
    taken: set[tuple[Account, str, str]] = set()
    for decision in decisions:
        if decision.kind != "match" or decision.match is None:
            continue
        row = facts.staged[decision.proposal_id]
        key = (row.source_account, row.currency, decision.match.identity)
        if key in taken:
            raise ReviewFileError(
                "two `m` on one entry in one account and currency",
                decision.line,
                facts.listed[decision.proposal_id].row_id,
            )
        taken.add(key)
