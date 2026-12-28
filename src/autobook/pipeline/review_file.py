"""Review file — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Review file*), proposal
0005 section 12 and the review-file specification
(`docs/design/specs/review-file/v1.md`, "the spec" below).

:func:`write_review_file` is the renderer: typed review rows in; the file and the review
record it implies out. It reads nothing and is deterministic. :func:`review_pending`
feeds it what staging holds today and records the review; ``autobook review-file`` runs
it. Staging records no batch, rule-``auto`` or ambiguity gate yet, so every row the command
shows is ``?``. It does record the FX-leg gate's result, and the file shows it.
A row whose proposal the user has typed over has no ``rule`` or ``knn`` comment.
A row the ledger search matched has a comment that says so, and so has one that an entry
waits to be confirmed for, where its queue reason does not say it; no candidate line is
shown yet (#299).

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import astuple, dataclass, field
from typing import Final, Literal, cast

from autobook import staging
from autobook.pipeline import correlator

__all__ = [
    "MAX_FILE_BYTES",
    "MAX_LINE_BYTES",
    "Candidate",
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
    "evidence_only",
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

# The comment of a matched row: fixed text, naming no entry.
_IN_LEDGER: Final = (
    "already in the ledger: typing an account and marking it a would book it twice"
)
# The comment of a row whose one candidate only the user can confirm.
_MAY_BE_IN_LEDGER: Final = (
    "an entry already in the ledger may be this line, so a is refused, whatever the"
    " account: mark it s, or leave it at ?"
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
    out_of_scope: bool = False  # a no-create row, or a rejected one that was
    orphaned: bool = False  # its claim is orphaned
    paused: bool = False  # matching is paused in its source account
    trade_queued: bool = False  # the trade screens of section 18.1 queued it
    trade_match: bool = False  # its proposal is an automatic trade match
    clearing_destination: str | None = None  # a recognised trade line's, fixed
    fx_ground: bool = False  # a section 7 FX confirmation on the row's own ground
    fx_legs: tuple[FxLeg, ...] = ()
    match: Match | None = None
    candidates: tuple[Candidate, ...] = ()
    screens: tuple[Screen, ...] = ()
    deferring_evidence: bool = False  # settlement evidence defers a balance assertion
    doc_id: int | None = None  # the document-hint line: an ID or a count, never content
    doc_count: int | None = None
    # A match is recorded in staging, and no candidate line shows it (#299).
    in_ledger: bool = False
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
    evidence, or a create over an entry the file shows under it.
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
    unconfirmed = row.match is not None and confirmed is None
    return (
        passed
        and not barred
        and elsewhere
        and not unconfirmed
        and all(line is confirmed for line in row.candidates)
    )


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
    """The first of the spec's offers that applies (*Conventions*, *Offer*)."""
    if row.status == "rejected":
        return "evidence_only"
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
    if match is None or row.orphaned or row.status == "rejected":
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
    return line.kind == "m" and offer in ("no_create", "no_create_multi", "evidence_only")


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


def _comments(row: ReviewRow, offer: Offer, held: dict[str, object] | None) -> list[str]:
    """The ``#`` lines above a row line. The one R1 wants directly above it comes last,
    the one of a held match above that, and the pause above both."""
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
    # deferred: #299 - interim, until the candidate line shows the entry.
    notes.extend([_IN_LEDGER] if row.in_ledger else [])
    notes.extend([_MAY_BE_IN_LEDGER] if row.may_be_in_ledger else [])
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
        reject = "" if offer == "no_create" else "x rejects the row; "
        notes.append(
            "match kept, not marked: an identical entry shares its line; "
            f"{reject}to withdraw the match, remove the copy and review again"
        )
    if no_create:
        notes.append(f"out of scope ({gate}): no create" if gate else "out of scope: no create")
    elif offer == "evidence_only":
        notes.append("rejected; shown for its evidence only")
    return [f"#   {note}" for note in notes]


def _account_column(row: ReviewRow) -> str:
    if row.orphaned:
        return _ORPHANED
    if row.splits:
        return _SPLIT
    destination = row.clearing_destination or row.destination
    return _column(destination) if destination else _NO_ACCOUNT


def _row_lines(row: ReviewRow, row_id: str, offer: Offer) -> list[str | _Line]:
    held, named = _held_match(row)
    lines: list[str | _Line] = [*_comments(row, offer, held)]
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
        lines.extend(_posting_lines(row_id, (source, *row.splits)))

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
        lines.extend(_posting_lines(line_id, line.postings))
    return lines


def _posting_lines(line_id: str, postings: Sequence[Posting]) -> list[_Line]:
    return [
        _Line(f"{line_id}.{n}", ">", "", _money(p.amount, p.currency), _column(p.account))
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


def _from_staging(pending: staging.PendingProposal) -> ReviewRow:
    """What staging holds of the row. It records no batch gate, no candidates and no
    number of currencies; what is not recorded stays unset, so the row is ``?``.

    ``method`` describes what the classifier proposed. Where the user has typed over that
    (:func:`autobook.staging.holds_typed`), it is left out, so the row has no comment that
    names a rule or a model, and :func:`may_premark` never writes it ``a``."""
    legs = tuple(
        FxLeg(":".join(account), currency, result)
        for account, currency, result in staging.load_fx_gate(pending.fx_gate)
    )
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
        in_ledger=pending.matched_entry is not None,
        # Any other reason of such a row is the search's or the gate's own, about the entry.
        # That of a row with a kept edit can go on, with what is known of a transfer.
        may_be_in_ledger=bool(pending.match_held)
        and (bool(legs) or (pending.queue_reason or "").startswith(correlator._NOT_CONFIGURED)),
    )


class UnshowableRowError(ValueError):
    """A staged row the file cannot show. The message names its proposal ID, where that
    is one, and nothing else of the row."""

    def __init__(self, proposal_id: object) -> None:
        shown = isinstance(proposal_id, str) and _PROPOSAL_ID.fullmatch(proposal_id)
        self.proposal_id = proposal_id if shown else None
        what = f"the staged row {proposal_id}" if shown else "a staged row"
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


def review_pending(store: staging.Store) -> str | None:
    """The review file of the pending queue, its review recorded; None, with nothing
    recorded, if the queue is empty. The caller holds the store's transaction, so the
    review is recorded in the one that read the rows.

    :raises UnshowableRowError: a staged row is not one the file can show.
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
    review = write_review_file(staging.new_ulid(), rows)
    revisions = {
        p.proposal_id: {"row_id": review.row_ids[p.proposal_id], "revision": p.revision}
        for p in pending
    }
    store.record_review(review.review_id, revisions, review.gate_results, review.baselines)
    return review.text
