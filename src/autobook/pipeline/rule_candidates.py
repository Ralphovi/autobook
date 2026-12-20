"""The candidate file of the mined rules — building block of ch.5 section 5.2.

Design: proposal 0004 section 4 (candidate file, privacy) and R2; proposal 0005 section 4.2
(``autobook trial mine``).

``autobook trial mine`` writes what :func:`autobook.pipeline.mining.mine` found, one line
per candidate, for the user to decide on. This module is that file's contract: the writer
(:func:`render`), the strict parser (:func:`parse`), the candidate ID
(:func:`candidate_id`) and the check value of a line. It also scores each candidate on its
own (:func:`standalone`), which gives the numbers the file shows.

**The file** is UTF-8 text in the review file's idiom. Line 1 is the header with the cutoff
and the two bars; a line that starts with ``#`` is a comment; every other line that is not
blank is a candidate, its columns separated by spaces::

    id status tier match target coverage precision correct source sign mined check

``status`` is ``a`` (accept), ``x`` (reject) or ``?`` (undecided, as written). ``match`` is
the creditor ID (tier 1) or the pattern (tier 4) as a JSON string, so that nothing a
counterparty wrote can add a column or a line. ``target`` is the account the rule would
book to and ``mined`` the one it was measured on; they are written equal. Only ``status``
and ``target`` may be edited. ``check`` covers the header's cutoff and bars and every other
column, the ID included. It catches a slip of the editor; it is not a signature.

Under each candidate, every held-out row it gets wrong is a comment with the row's date,
account and token.

**A stale rule** (proposal 0004 section 4, "Rules go stale"): an accepted mined rule review
has corrected since its latest acceptance, one with no acceptance record, or one review
corrected that the rules file does not hold and no acceptance measured, is offered again on
a line with one more column before ``check``, ``stale:N:C``: N is the rule's acceptance
count and C its correction count (:mod:`autobook.pipeline.rule_staleness`). The check value
covers that column, whatever it holds, so a flag removed or edited, its prefix included,
refuses the line as an edited one. A line with that column whose sign and check columns do
not hold a sign and a check value has had its columns moved (one split in two, a word
added at its end), and does not parse. Its numbers are the corpus's held-out result plus
each row of staging the rule proposed whose saved correction still disagrees with it: one
more covered row each, none correct, each listed as a ``disagrees`` comment, ``-`` for an
account where it saved a split.

The file holds tokens, creditor IDs and accounts, which are personal data (ch.8 section
8.5): a refusal names a line number and a fixed reason, never a value.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Final, Literal

from autobook.contracts import Sign
from autobook.pipeline import mining, review_parser

# What a file may show as itself, as the review file judges it, so the two cannot drift.
from autobook.pipeline.review_file import _UNSHOWABLE, _column

__all__ = [
    "Bars",
    "CandidateError",
    "CandidateFile",
    "CandidateFileError",
    "CandidateLine",
    "Corrected",
    "Stale",
    "Status",
    "candidate_id",
    "is_rule_id",
    "parse",
    "parse_bars",
    "render",
    "rule_id",
    "standalone",
]

_Account = tuple[str, ...]
Status = Literal["a", "x", "?"]

_FORMAT: Final = "autobook-candidates"
_VERSION: Final = 1
_DIGITS: Final = 16  # of the candidate ID and of a line's check value, in hex
_UNDECIDED: Final[Status] = "?"
_STATUSES: Final[dict[str, Status]] = {"a": "a", "x": "x", "?": _UNDECIDED}
_TIERS: Final[dict[str, Literal[1, 4]]] = {"1": 1, "4": 4}
_SIGNS: Final[dict[str, Sign]] = {"out": "out", "in": "in"}
# A disagreeing row's token is cut to this in its comment, well under a line's limit.
_SHOWN_TOKEN: Final = 500
# Columns are padded to their widest value up to this, so one long match cannot push
# every line towards the line limit.
_PADDED: Final = 40
# The column a stale rule's line has before `check`.
_STALE: Final = re.compile(r"stale:([0-9]{1,9}):([0-9]{1,9})")
# A check value, and a candidate ID, as written.
_HEX: Final = re.compile(rf"[0-9a-f]{{{_DIGITS}}}")

_PRECISION: Final = re.compile(r"[0-9](\.[0-9]{1,12})?|\.[0-9]{1,12}")
_COUNT: Final = re.compile(r"[0-9]{1,9}")
_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_HEADER: Final = re.compile(
    rf"# {_FORMAT} {_VERSION} cutoff=(\S+) min-precision=(\S+) min-held-out=(\S+)"
)
# id status tier "match" target coverage precision correct source sign mined [flag] check
# The flag's column is taken as it is written, so that the check value judges an edit of it.
_LINE: Final = re.compile(
    r'(\S+) +(\S+) +(\S+) +("(?:[^"\\]|\\.)*")' + r" +(\S+)" * 7 + r"(?: +(\S+))? +(\S+) *"
)

_HELP: Final = (
    "# Status: a accepts a candidate, x rejects it, ? is undecided. Edit only the status\n"
    "# and the target: the other columns are checked. A `disagrees` line is a held-out\n"
    "# row the candidate would book wrong.\n"
    "# id status tier match target coverage precision correct source sign mined check\n"
)
# Added under `_HELP` where a line is a stale rule's.
_STALE_HELP: Final = (
    "# stale:N:C before the check marks a rule review corrected since it was accepted, or\n"
    "# that has no acceptance, N times accepted and C times corrected; its numbers count\n"
    "# each correction as a disagreeing row. Accepting it appends the rule only where the\n"
    "# rules file lacks it and N is 0, and lifts its suspension only where they meet both\n"
    "# bars; bars below those it was last accepted with refuse the file. A rule corrected\n"
    "# before its first acceptance (stale:0:C, C not 0) is appended with auto = false, and\n"
    "# no acceptance lifts its suspension.\n"
)


class CandidateError(ValueError):
    """A setting of ``trial mine`` was refused, or a candidate file cannot be written; the
    text names a field, never its value."""


class CandidateFileError(ValueError):
    """The candidate file is refused whole: a line number and a fixed reason."""

    def __init__(self, reason: str, line: int) -> None:
        self.reason = reason
        self.line = line
        super().__init__(f"candidate file line {line}: {reason}")


@dataclass(frozen=True)
class Bars:
    """The bars a rule's held-out score is held to, as the header carries them:
    ``min_precision`` as it was written, and ``min_held_out`` rows, at least 1. ``trial
    mine`` writes them and applies neither."""

    min_precision: str
    min_held_out: int


@dataclass(frozen=True)
class CandidateLine:
    """One candidate as the file holds it, at line ``number``. ``status`` and ``target``
    are the user's; everything else is what ``trial mine`` measured."""

    number: int
    candidate: str
    status: Status
    tier: Literal[1, 4]
    key: str = field(repr=False)
    target: _Account = field(repr=False)
    coverage: int
    precision: str
    correct: int
    source: _Account = field(repr=False)
    sign: Sign
    mined: _Account = field(repr=False)
    stale: tuple[int, int] | None = None  # a stale rule's acceptances and corrections


@dataclass(frozen=True)
class Corrected:
    """A row of staging a stale rule proposed and review corrected away from it: its date,
    the account saved (None for a split, which has no one account) and its token."""

    post_date: datetime.date
    saved: _Account | None = field(repr=False)
    token: str = field(repr=False)


@dataclass(frozen=True)
class Stale:
    """What makes a candidate's line a stale rule's: the rule's acceptance count, its
    correction count, and the rows of staging that disagree with it now."""

    acceptances: int
    corrections: int
    corrected: tuple[Corrected, ...] = ()


@dataclass(frozen=True)
class CandidateFile:
    cutoff: datetime.date
    bars: Bars
    lines: tuple[CandidateLine, ...]


def parse_bars(min_precision: str, min_held_out: str) -> Bars:
    """The bars as given, or :class:`CandidateError` naming the field."""
    if _PRECISION.fullmatch(min_precision) is None or Fraction(min_precision) > 1:
        raise CandidateError("min_precision: not a decimal from 0 to 1")
    if _COUNT.fullmatch(min_held_out) is None or int(min_held_out) < 1:
        raise CandidateError("min_held_out: not a whole number of rows, at least 1")
    return Bars(min_precision, int(min_held_out))


def _digest(value: object) -> str:
    text = json.dumps(value)  # ASCII, escapes and all
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:_DIGITS]


def candidate_id(candidate: mining.Candidate) -> str:
    """The same in every run for the same mined rule: a hash of its tier, source account,
    sign, key and **mined** destination, so it shows none of them."""
    return _digest(
        [
            candidate.tier,
            list(candidate.source_account),
            candidate.sign,
            candidate.key,
            list(candidate.destination),
        ]
    )


def rule_id(candidate: str) -> str:
    """The ID the rule of the candidate with ID ``candidate`` has in the rules file."""
    return f"mined-{candidate}"


def is_rule_id(text: str) -> bool:
    """Whether ``text`` has the form of an ID :func:`rule_id` gives, ``mined-`` and a
    candidate ID: then it shows a hash only. Any other rule ID is the user's own label."""
    prefix = rule_id("")
    return text.startswith(prefix) and _HEX.fullmatch(text[len(prefix) :]) is not None


# --- scoring ------------------------------------------------------------------------------


def standalone(
    candidates: Sequence[mining.Candidate],
    rows: Sequence[mining.MiningRow],
    *,
    cutoff: datetime.date,
    exclusions: mining.Exclusions,
) -> tuple[mining.Candidate, ...]:
    """Each candidate with its result on the rows dated on or after ``cutoff`` **on its
    own**: what the one rule decides when no other candidate is there.

    :func:`autobook.pipeline.mining.mine` scores all candidates together, so a row another
    one takes is not counted against a rule. The user accepts rules one by one, and an
    accepted rule decides every row it matches, so these are the numbers of the rule
    accepted. ``exclusions`` are the ones the candidates were mined under.
    """
    held_out = [row for row in rows if row.row.post_date >= cutoff]
    return tuple(_alone(candidate, held_out, exclusions) for candidate in candidates)


def _alone(
    candidate: mining.Candidate,
    held_out: Sequence[mining.MiningRow],
    exclusions: mining.Exclusions,
) -> mining.Candidate:
    rules = mining.RuleSet((candidate,), exclusions)
    correct = 0
    disagreeing = []
    for row in held_out:
        decision = mining.apply_candidates(rules, row)
        if decision is None:
            continue
        if decision.destination == row.row.destination_account:
            correct += 1
        else:
            disagreeing.append(row.row)
    coverage = correct + len(disagreeing)
    return replace(
        candidate,
        held_out_coverage=coverage,
        held_out_correct=correct,
        held_out_precision=correct / coverage if coverage else None,
        held_out_disagreeing=tuple(disagreeing),
    )


# --- writing the file ---------------------------------------------------------------------


def _quoted(text: str) -> str:
    """``text`` as a JSON string, a character that would not show written as an escape."""
    return "".join(
        json.dumps(c)[1:-1] if unicodedata.category(c) in _UNSHOWABLE else c
        for c in json.dumps(text, ensure_ascii=False)
    )


def _account_column(account: _Account) -> str:
    text = ":".join(account)
    if _column(text) != text or any(not part or ":" in part for part in account):
        raise CandidateError("an account cannot be written as a column of the candidate file")
    return text


def _precision(coverage: int, correct: int) -> str:
    """Four decimals, rounded down, so that only a flawless score reads 1.0000; ``-`` for
    an unproven candidate."""
    if not coverage:
        return "-"
    units, fraction = divmod(correct * 10_000 // coverage, 10_000)
    return f"{units}.{fraction:04d}"


def _check(header: Sequence[str], columns: Sequence[str]) -> str:
    """The check value of a line: over the header's cutoff and bars and the line's ID,
    tier, match, coverage, precision, correct count, source, sign and mined destination,
    and a stale rule's flag, each as written."""
    return _digest([_FORMAT, _VERSION, *header, *columns])


def _flag(stale: Stale | None) -> str:
    return "" if stale is None else f"stale:{stale.acceptances}:{stale.corrections}"


def _row(candidate: mining.Candidate, header: Sequence[str], stale: Stale | None) -> list[str]:
    """The columns of a candidate's line, the flag empty where it is not a stale rule's."""
    cid, tier = candidate_id(candidate), str(candidate.tier)
    match = _quoted(candidate.key)
    misses = 0 if stale is None else len(stale.corrected)
    covered = candidate.held_out_coverage + misses
    coverage, correct = str(covered), str(candidate.held_out_correct)
    precision = _precision(covered, candidate.held_out_correct)
    source = _account_column(candidate.source_account)
    mined = _account_column(candidate.destination)
    sign = candidate.sign
    flag = _flag(stale)
    measured = (cid, tier, match, coverage, precision, correct, source, sign, mined)
    check = _check(header, (*measured, flag) if flag else measured)
    return [
        *(cid, _UNDECIDED, tier, match, mined),
        *(coverage, precision, correct, source, sign, mined, flag, check),
    ]


def _disagrees(day: datetime.date, account: _Account | None, token: str) -> str:
    shown = "-" if account is None else _column(":".join(account))
    return f"#     disagrees {day.isoformat()} {shown} {_quoted(token[:_SHOWN_TOKEN])}\n"


def render(
    candidates: Sequence[mining.Candidate],
    *,
    cutoff: datetime.date,
    bars: Bars,
    stale: Mapping[str, Stale] | None = None,
) -> bytes:
    """The candidate file of ``candidates``, in their order, every status ``?``.

    ``stale`` maps the candidate ID of each stale rule offered again to what flags it
    (:class:`Stale`): its line carries the flag, and its numbers and ``disagrees`` rows
    count the rows of staging that disagree with it as well as the corpus's.

    Each candidate is written whatever its numbers: the bars are only carried in the
    header. The result has been read back by :func:`parse`; raises
    :class:`CandidateError` if that refuses it.
    """
    offers = {} if stale is None else stale
    header = (cutoff.isoformat(), bars.min_precision, str(bars.min_held_out))
    found = [offers.get(candidate_id(candidate)) for candidate in candidates]
    table = [_row(c, header, s) for c, s in zip(candidates, found, strict=True)]
    flagged = any(s is not None for s in found)
    if not flagged:  # the column of the flag is written only where a line has one
        table = [[*columns[:-2], columns[-1]] for columns in table]
    widths = [min(max(map(len, column)), _PADDED) for column in zip(*table, strict=True)]
    lines = [
        f"# {_FORMAT} {_VERSION} cutoff={header[0]} min-precision={header[1]}"
        f" min-held-out={header[2]}\n",
        _HELP,
        *([_STALE_HELP] if flagged else []),
    ]
    for candidate, offer, columns in zip(candidates, found, table, strict=True):
        padded = (value.ljust(width) for value, width in zip(columns, widths, strict=True))
        lines.append(" ".join(padded) + "\n")
        lines.extend(
            _disagrees(row.post_date, row.destination_account, row.token)
            for row in candidate.held_out_disagreeing
        )
        if offer is not None:
            lines.extend(
                _disagrees(row.post_date, row.saved, row.token) for row in offer.corrected
            )
    data = "".join(lines).encode("utf-8")
    try:
        parse(data)  # what is written can be read back: size and line limits included
    except CandidateFileError as exc:
        raise CandidateError(
            f"the candidate file would not be read back ({exc.reason})"
        ) from None
    return data


# --- reading it back ----------------------------------------------------------------------


def parse(data: bytes) -> CandidateFile:
    """The file ``data``, or :class:`CandidateFileError` at its first bad line.

    Strict: the framing limits are the review file's; a candidate is taken by its ID,
    never by its position; an ID twice, an unknown status, or a changed measured column,
    ID, bar or cutoff refuses the file.
    """
    try:
        text = review_parser._decode(data)  # the framing limits, the review file's
    except review_parser.ReviewFileError as exc:
        raise CandidateFileError(exc.reason, exc.line or 1) from None
    header = _HEADER.fullmatch(text[0]) if text else None
    if header is None:
        raise CandidateFileError("not the header of a candidate file", 1)
    cutoff_text, precision_text, held_out_text = header.groups()
    try:
        if _DATE.fullmatch(cutoff_text) is None:
            raise ValueError
        cutoff = datetime.date.fromisoformat(cutoff_text)
        bars = parse_bars(precision_text, held_out_text)
    except ValueError:
        raise CandidateFileError("the header's cutoff or bars are malformed", 1) from None
    lines: list[CandidateLine] = []
    seen: set[str] = set()
    for number, line in enumerate(text[1:], 2):
        if line.startswith("#") or not line.strip():
            continue
        found = _parse_line(line, number, header.groups())
        if found.candidate in seen:
            raise CandidateFileError("the ID occurs twice", number)
        seen.add(found.candidate)
        lines.append(found)
    return CandidateFile(cutoff, bars, tuple(lines))


def _parse_line(line: str, number: int, header: Sequence[str]) -> CandidateLine:
    columns = _LINE.fullmatch(line)
    if columns is None or not _aligned(columns):
        raise CandidateFileError("not a candidate line: its columns do not parse", number)
    (
        cid,
        status,
        tier,
        match,
        target,
        coverage,
        precision,
        correct,
        source,
        sign,
        mined,
        flag,
        check,
    ) = columns.groups()
    if status not in _STATUSES:
        raise CandidateFileError("unknown status", number)
    measured = (cid, tier, match, coverage, precision, correct, source, sign, mined)
    if check != _check(header, measured if flag is None else (*measured, flag)):
        raise CandidateFileError(
            "a measured column, the ID, a bar or the cutoff was changed (only the status"
            " and the target may be edited)",
            number,
        )
    accounts = [tuple(text.split(":")) for text in (target, source, mined)]
    stale = None if flag is None else _STALE.fullmatch(flag)
    try:
        if not all(part for account in accounts for part in account):
            raise ValueError
        if flag is not None and stale is None:
            raise ValueError
        key = json.loads(match)
        key.encode("utf-8")  # no lone surrogate
        return CandidateLine(
            number=number,
            candidate=cid,
            status=_STATUSES[status],
            tier=_TIERS[tier],
            key=key,
            target=accounts[0],
            coverage=int(coverage),
            precision=precision,
            correct=int(correct),
            source=accounts[1],
            sign=_SIGNS[sign],
            mined=accounts[2],
            stale=None if stale is None else (int(stale[1]), int(stale[2])),
        )
    except (ValueError, KeyError):
        raise CandidateFileError("a malformed column", number) from None


def _aligned(columns: re.Match[str]) -> bool:
    """Whether a line's columns stand where :func:`render` wrote them. A line with the
    flag's column, one more, is a stale rule's only where its sign and check columns hold
    a sign and a check value: a column split in two moves the source onto the sign, and a
    word added at the end of a line moves the check value onto the flag's column. Any
    other edit is left to the check value, an edit of the flag's included."""
    if columns[12] is None:
        return True
    return columns[10] in _SIGNS and _HEX.fullmatch(columns[13]) is not None
