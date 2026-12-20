"""``autobook rules accept`` — building block of ch.5 section 5.2.

Design: proposal 0004 section 4 and R2; proposal 0005 section 4.2. The only route of a
mined rule into the user's rules file: each line marked ``a`` in the candidate file
(:mod:`autobook.pipeline.rule_candidates`) becomes one ``[[rule]]``, each line marked ``x``
is recorded as rejected. The whole file is taken or none of it: one append of the rules
that are not in the file yet, in the order of their lines, and one commit of every record.

**Order.** The rules file is checked through its path, then opened, checked again and read
first, then the store as it is, and every refusal that needs no lock is made; ``--check``
stops there. The rest runs in one staging transaction, the scoped exception ``decide``
writes under (AGENTS.md): the acceptance records and correction counts are read again
under the lock and each ``a`` line is decided from them, refused if its rule has a record
or a correction (an unflagged line), recorded only if the file holds its rule equal,
appended otherwise; then a check that the rules path still names the file read and that
it holds the bytes read, one ``O_APPEND`` write, the records, the final check and
``COMMIT``. The file is never re-serialised, renamed or replaced, and is
reached through the one descriptor it was read through (a symbolic link is followed, as
:func:`rules.load` follows it). Nothing but the write moves that descriptor's offset: every
read of it is a ``pread``.

**The saves that are caught.** The final check asks the path first and then reads the
content, in one ``pread`` that asks for one byte more than expected; nothing reads or
checks the file after that read and before ``COMMIT``. A save in place before that read,
or by rename before the path is asked, fails the call (exit 2) and nothing is recorded.

**The take-back.** A call that fails, or is interrupted, after the write and before
``COMMIT`` cuts the file back to the bytes read only where the path still names the
descriptor's file and that file holds exactly the bytes read and the part of the block
the write got in, which the descriptor's offset tells (the kernel sets it in the write, so
an interrupt cannot lose it). Anything else is left as it is: a save made after the write
is never cut, and where the bytes are ambiguous the save wins. The take-back runs under the
staging lock, so that no other run can have recorded a rule of the block: in the
transaction while that is open, or in one taken again where SQLite ended it (on a full
disk, say), and then only while no rule of the block has a record. A rule left at the end
of the file is recorded by the same candidate file run again, which appends nothing for it;
the message of a failing call says whether one may have been left. Where another run has
recorded a rule of the block meanwhile, the same file would be refused as accepted: the
message says to mark ``a`` only the lines whose rules are not accepted yet.

**Signals.** From just before the write until ``COMMIT`` has returned or the take-back has
finished, SIGTERM and SIGHUP are handled as Ctrl-C is: the same take-back, the reason
``interrupted``, and exit 128 and the signal's number. Once a take-back has begun, a
further SIGINT, SIGTERM or SIGHUP is dropped, so the first cause stands. One handled once
the records and the final check are done, with ``COMMIT`` next, is held, never raised: it
changes nothing where ``COMMIT`` returns, as one handled after it, and where ``COMMIT``
fails, the call is interrupted once the take-back is done. The handlers in place before are
put back after, and a signal they ignore stays ignored.

**Windows that stay open.** No planned mechanism closes them: the writer lock of #38 binds
Autobook only, and editors do not know it (ch.14 section 14.4).

- W1: a save after the final check (by rename, after the path was asked; in place, after
  the content was read) and before ``COMMIT`` is a later edit of a rule already accepted.
- W2: a save in place after the take-back's last read and before its cut loses its bytes
  beyond the bytes read.
- W3: a kill no handler sees after the write and before ``COMMIT`` or the take-back
  (SIGKILL, power loss, or any signal the command does not catch) leaves the block, or the
  start of it after a short write, at the end of the file.
- W4: a save between the check before the write and the write puts the block, or the start
  of it, behind the save, where it is left.

Where W3 or W4 leaves a file that does not load, the user fixes or removes its end and runs
the same command again; where the process lives to say so, its message says that. The rules
are written so that no start of the block loads as a rule with a field missing:
``created-by = "mined"`` comes first, after the ID, and ``target`` last.

**Accepting a stale rule again** (proposal 0004 section 4, "Rules go stale"). A line
``trial mine`` flagged ``stale:N:C`` (:mod:`autobook.pipeline.rule_staleness`) is the
offer of a mined rule review has corrected since its latest acceptance, or that has no
acceptance record: an ``a`` on it records an acceptance, with the line's numbers, which
count each correction that stands as a miss, and C as the correction count it saw. It
appends nothing where the file holds the rule; where the file lacks it and it was never
accepted (N is 0), it appends it as an unflagged line would, on those numbers. It lifts
the rule's suspension only where those numbers meet both bars; where they miss, the
acceptance is recorded and the rule stays suspended. It never raises a rule the file says
is ``auto = false``: where the numbers meet both bars it says so on standard error, naming
the rule's ID only, and leaves the file as it is. The whole file is refused (exit 5) for a
flagged ``a`` line whose rule has been accepted since the offer was written, was accepted
and is no longer in the file, has been corrected since, or is in the file changed in any
field but ``auto``, ``held_out`` and ``mined_cutoff``, for one whose target was edited,
and for one whose file has a bar below the one the rule's latest acceptance was held to:
the bars are the user's to choose when mining, and lowered once a miss was seen they
would lift a suspension on less than the rule was accepted on. An unflagged ``a`` line is
refused for a rule review has corrected, whether the file holds it or not: its numbers do
not count the corrections, so such a rule is accepted only from its flagged line.

**A rule review corrected before any acceptance measured it.** The flagged line of a rule
review corrected while it had no acceptance record (one never accepted, or one a killed
run left in the file without its record) is flagged ``stale:0:C``, C above 0. Accepting it
records the rule's first acceptance, on numbers that count each correction, and lifts
nothing, nor does any later acceptance of the rule: a rule appended for it says ``auto =
false``, and where the numbers meet both bars standard error says that the rule stays
suspended, naming its ID only. Each acceptance is held to the bars of the one before, and
those of this one were chosen with the corrections in view, the rule's own bars lost with
its record or never set.

Candidate lines, rules and accounts are personal data (ch.8 section 8.5): a refusal is a
fixed reason, for the candidate file with its line number. A rule's ID is the user's own
label, so no :class:`rules.RulesError` text is passed on. The only messages that name a
rule are the two notes above, of a mined rule's ID, which shows a hash only.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import signal
import sqlite3
import stat
import threading
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from autobook import staging
from autobook.contracts import CoaContract
from autobook.pipeline import mining, rules
from autobook.pipeline.review_file import _UNSHOWABLE
from autobook.pipeline.rule_candidates import (
    Bars,
    CandidateFile,
    CandidateFileError,
    CandidateLine,
    candidate_id,
    rule_id,
)

if TYPE_CHECKING:
    from types import FrameType

__all__ = ["Interrupted", "RulesFileError", "accept"]

_STDERR: Final = 2  # the highest standard descriptor

# Handled as Ctrl-C while the write is in flight.
_CAUGHT: Final = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

# The header of each table the block holds (`_rule_text`).
_HEADER: Final = b"[[rule]]"

# The rules file is refused before anything is written (exit 2).
MISSING: Final = (
    'the rules file does not exist: create it with the line "version = 1" and mode 0600;'
    " nothing was changed"
)
NOT_PRIVATE: Final = (
    "the rules file is not a private file of yours (it needs mode 0600); nothing was changed"
)
UNREADABLE: Final = "cannot read or write the rules file; nothing was changed"
INVALID: Final = "the rules file is not valid (RulesError); nothing was changed"
NO_ROOM: Final = "the rules file would not load with the rule added; nothing was changed"
# The call failed after it began to write, or found the file changed. Which one is said is
# chosen from the file the rules path names once the take-back is done.
CHANGED_LEFT: Final = (
    "the rules file changed while the rule was being added; the rule may have been left at"
    " the end of the rules file and nothing was recorded: run the same command again to"
    " record it"
)
CHANGED_UNLOADABLE: Final = (
    "the rules file changed while the rule was being added and does not load with it left"
    " at its end; nothing was recorded: fix or remove the end of the rules file, then run"
    " the same command again"
)
CHANGED: Final = (
    "the rules file changed while the rule was being added; nothing was changed or"
    " recorded: run the same command again"
)
STAGING_LEFT: Final = (
    "the staging store failed; the rule may have been left at the end of the rules file and"
    " nothing was recorded: run the same command again to record it"
)
STAGING: Final = (
    "the staging store failed; nothing was changed or recorded: run the same command again"
)
# Staging failed after the write and gave its lock up, and another run then recorded some
# of the rules of the block: the same file run again is refused as already accepted.
STAGING_OVERTAKEN: Final = (
    "the staging store failed, and another run has since recorded some of the rules being"
    " added; the others may have been left at the end of the rules file and nothing was"
    " recorded for them: mark `a` only the lines whose rules are not accepted yet, then run"
    " the command again"
)


# A flagged line is refused (exit 5, with its line number) where it is not the offer of
# the rule as it stands.
ACCEPTED_SINCE: Final = "the rule has been accepted again since this line was written"
DELETED: Final = "the rule this line offers again is not in the rules file"
CORRECTED_AGAIN: Final = "review has corrected the rule again since this line was written"
TARGET_CHANGED: Final = "the target of a rule offered again cannot be changed"
RULE_CHANGED: Final = "the rules file holds this rule changed since it was mined"
# A bar of the file below the one the rule's latest acceptance was held to: lowered once
# the miss was seen, it would lift a suspension on numbers that missed the rule's own bar.
BARS_LOWERED: Final = (
    "a bar of this file is below the one the rule was last accepted with: mine again with"
    " bars at least as strict"
)
# An unflagged line of a rule review has corrected, whether the rules file holds it or not.
CORRECTED_SINCE: Final = (
    "review has corrected this rule, and an unflagged line does not count that: mine again"
    " for its flagged line"
)


class RulesFileError(Exception):
    """The rules file cannot be added to, or the call failed part way; the text is fixed
    and holds nothing of the file."""


class Interrupted(KeyboardInterrupt):
    """SIGINT, SIGTERM or SIGHUP, the signal numbered ``signum``, stopped the call while
    its write was in flight; the take-back has run."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


class _ChangedError(Exception):
    """The file is not the one that was read, or does not hold what was written."""


class _UnwritableError(Exception):
    """The write did not get in whole."""


@dataclass(frozen=True)
class _Plan:
    """What a call appends: ``added``, the rules the file lacks in the order of their
    lines, and ``appended``, their IDs; ``suspended``, the rules a stale rule's line
    accepts that stay suspended whatever its numbers (:func:`_lifts`); and what to tell
    the user once it is recorded."""

    added: bytes = b""
    appended: frozenset[str] = frozenset()
    notes: tuple[str, ...] = ()
    suspended: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Records:
    """What staging holds of the mined rules: each accepted rule's acceptance count and
    the bars its latest acceptance was held to, each corrected rule's correction count,
    and the rules review corrected before their first acceptance."""

    acceptances: dict[str, int] = field(default_factory=dict)
    corrections: dict[str, int] = field(default_factory=dict)
    bars: dict[str, tuple[str, int]] = field(default_factory=dict)
    corrected_first: frozenset[str] = frozenset()

    @classmethod
    def read(cls, store: staging.Store) -> _Records:
        records = store.rule_records()
        acceptances = {rule: record.acceptances for rule, record in records.items()}
        bars = {rule: record.bars for rule, record in records.items()}
        first = frozenset(rule for rule, record in records.items() if record.first_baseline)
        return cls(acceptances, store.rule_corrections(), bars, first)


def accept(
    saved: CandidateFile, *, coa: CoaContract, rules_path: Path, check: bool
) -> list[str]:
    """Record the decisions of the candidate file ``saved``: append each ``a`` candidate
    to the rules file at ``rules_path`` and record it, record each ``a`` on a stale rule's
    line as its acceptance again (appending the rule only where the file lacks it and it
    was never accepted), and each ``x`` one, in the staging store at its default path.
    With ``check``, make every refusal only: nothing is made, written or locked. What to
    tell the user once the records are committed.

    Raises :class:`CandidateFileError` for the file, :class:`RulesFileError` for the rules
    file and for a failure after the write, :class:`Interrupted` for a signal while the
    write is in flight, and :class:`staging.StoreError` or ``sqlite3.Error`` for the store
    before it.
    """
    _check_lines(saved, coa, datetime.date.today())
    accepted = [line for line in saved.lines if line.status == "a"]
    rejected = [line for line in saved.lines if line.status == "x"]
    # Opened before the store: a rules file that cannot be added to creates no store.
    with _RulesFile.opened(rules_path, writable=bool(accepted)) as target:
        if not (accepted or rejected):
            return []
        # Every refusal that needs no lock, from the store as it is (`decide --check` reads
        # it so). It may refuse a line; one it lets through is decided again under the lock.
        _plan(saved, accepted, target, _recorded_as_is())
        if check:
            return []
        return list(_commit(saved, accepted, rejected, target))


def _check_lines(saved: CandidateFile, coa: CoaContract, today: datetime.date) -> None:
    """Each line's ID is the one its rule has, and a target the user changed, and that of
    every accepted line, is an account of ``coa`` that is open today and is not the source
    account (a rule that books a line back to its source would hide the movement).

    The check value does not show the first: anyone can compute it again for a line whose
    ID was changed.
    """
    still_open = {
        account.path
        for account in coa.accounts
        if account.open <= today and (account.close is None or today <= account.close)
    }
    for line in saved.lines:
        if _own_id(line) != line.candidate:
            raise CandidateFileError("the ID does not match the line's rule", line.number)
        # A stale rule's line is accepted as it was mined, never with another target: its
        # numbers measured the mined one, and a rule of the file is never edited.
        if line.stale is not None and line.status == "a" and line.target != line.mined:
            raise CandidateFileError(TARGET_CHANGED, line.number)
        if line.target == line.mined and line.status != "a":
            continue
        if line.target == line.source:
            raise CandidateFileError("the target is the source account", line.number)
        if line.target not in still_open:
            raise CandidateFileError("the target is not an open account", line.number)


def _own_id(line: CandidateLine) -> str:
    """The ID ``trial mine`` gives the rule the line holds: of its tier, source, sign,
    match and **mined** target."""
    measured = mining.Candidate(
        tier=line.tier,
        source_account=line.source,
        sign=line.sign,
        key=line.key,
        destination=line.mined,
        agreement=0.0,
        rows=0,
    )
    return candidate_id(measured)


def _recorded_as_is() -> _Records:
    """The acceptance and correction counts, the store read as it is, with no
    transaction, and nothing made or upgraded."""
    store = staging.open_current()
    if store is None:
        return _Records()  # none, empty or version 1: it holds no record
    with contextlib.closing(store):
        return _Records.read(store)


def _plan(
    saved: CandidateFile,
    accepted: Sequence[CandidateLine],
    target: _RulesFile,
    recorded: _Records,
) -> _Plan:
    """Decide each of the ``accepted`` lines from the ``recorded`` counts and the rules
    file as read: refuse the file for an unflagged line whose rule has a record (a saved
    offer is not replayed) or a counted correction (its numbers do not count it), whether
    the file holds the rule or not, or for one the file holds that differs in any field as
    :func:`rules.load` reads it; record only a rule the file holds equal (an earlier call
    added it and did not get as far as its record); append the others. A stale rule's line
    is recorded where it is the offer of the rule as it stands (:func:`_check_offer`), and
    appends the rule only where the file lacks it and it was never accepted; where its
    acceptance cannot lift the suspension (:func:`_lifts`), with ``auto = false``.

    The records are looked at first, so that a rule accepted before and edited since is
    refused as accepted, not as another rule with its ID.
    """
    for line in accepted:
        if line.stale is not None:
            continue
        if rule_id(line.candidate) in recorded.acceptances:
            raise CandidateFileError("the rule is already accepted", line.number)
        if recorded.corrections.get(rule_id(line.candidate), 0):
            raise CandidateFileError(CORRECTED_SINCE, line.number)
    existing = {rule.id: rule for rule in target.rules.rules}
    new: list[str] = []
    ids: set[str] = set()
    notes: list[str] = []
    lifting: dict[str, bool] = {}  # whether each rule's acceptance may lift (`_lifts`)
    for line in accepted:
        lifts = line.stale is None or _lifts(rule_id(line.candidate), line.stale, recorded)
        text = _rule_text(line, saved.cutoff, saved.bars, lifts=lifts)
        try:
            (rule,) = rules.loads(f"version = {rules.FILE_VERSION}\n{text}".encode()).rules
        except rules.RulesError:
            raise CandidateFileError(
                "the line does not make a valid rule", line.number
            ) from None
        found = existing.get(rule.id)
        lifting[rule.id] = lifts
        if line.stale is not None:
            _check_offer(line, line.stale, found, rule, recorded, saved.bars)
            notes.extend(_notes(line, found, rule.id, saved.bars, lifts=lifts))
        elif found is not None and found != rule:
            raise CandidateFileError(
                "the rules file holds another rule with this candidate's ID", line.number
            )
        if found is None:
            new.append(text)
            ids.add(rule.id)
    held = frozenset(rule for rule, lifts in lifting.items() if not lifts)
    if not new:
        return _Plan(notes=tuple(notes), suspended=held)
    before = target.before
    start = "\n" if before and not before.endswith(b"\n") else ""
    added = (start + "".join(new)).encode("utf-8")
    try:
        rules.loads(before + added)
    except rules.RulesError:
        raise RulesFileError(NO_ROOM) from None
    return _Plan(added, frozenset(ids), tuple(notes), held)


def _notes(
    line: CandidateLine, found: rules.Rule | None, rule: str, bars: Bars, *, lifts: bool
) -> list[str]:
    """What to tell the user of the acceptance of a stale rule's ``line`` whose numbers
    meet both ``bars`` and that leaves the rule as it was: still suspended, where its
    acceptance cannot lift that (``lifts``, :func:`_lifts`), or ``auto = false`` in the
    rules file (``found``), which no acceptance raises. Each names the rule by its ID,
    ``rule``, a mined rule's, which shows a hash only."""
    if not _meets(line, bars):
        return []
    if not lifts:
        return [
            f"the rule {rule} meets both bars but stays suspended: review corrected it"
            " before any acceptance measured it"
        ]
    if found is not None and not found.auto:
        return [
            f"the rule {rule} meets both bars again; its `auto = false` in the rules file"
            " is left as it is, and may be set to true by hand"
        ]
    return []


def _check_offer(
    line: CandidateLine,
    stale: tuple[int, int],
    found: rules.Rule | None,
    rule: rules.Rule,
    recorded: _Records,
    bars: Bars,
) -> None:
    """Refuse ``line``, flagged ``stale``, where it is not the offer of its rule as the
    rule stands, ``found`` being the rule of the file with its ID (None where there is
    none) and ``rule`` the one the line makes: where the rule was accepted and is no
    longer in the file, has been accepted or corrected since the line was written, or
    differs in the file from the mined one in any field but ``auto``, ``held_out`` and
    ``mined_cutoff``, which an acceptance sets; and where one of the file's ``bars`` is
    below the one the rule's latest acceptance was held to, so that a suspension is never
    lifted on bars lowered once its miss was seen. Each acceptance is so held to bars at
    least as strict as the one before it.

    A line flagged ``stale:0:C`` has no acceptance whose bars it could be held to. Where C
    is above 0, review corrected its rule before any acceptance measured it, and the bars
    of the file were chosen with those corrections in view: its acceptance is recorded but
    lifts no suspension, nor does any later one, held to its bars, and a rule the file
    lacks is appended with ``auto = false`` (:func:`_lifts`). Where C is 0 no correction
    was seen, and the file's bars are the rule's as a candidate's never offered before."""
    acceptances, corrections = stale
    if found is None and (acceptances or recorded.acceptances.get(rule.id, 0)):
        raise CandidateFileError(DELETED, line.number)
    if acceptances != recorded.acceptances.get(rule.id, 0):
        raise CandidateFileError(ACCEPTED_SINCE, line.number)
    if corrections != recorded.corrections.get(rule.id, 0):
        raise CandidateFileError(CORRECTED_AGAIN, line.number)
    if found is not None and _unmeasured(found) != _unmeasured(rule):
        raise CandidateFileError(RULE_CHANGED, line.number)
    latest = recorded.bars.get(rule.id)
    if latest is not None and not _as_strict(bars, latest):
        raise CandidateFileError(BARS_LOWERED, line.number)


def _lifts(rule: str, stale: tuple[int, int], recorded: _Records) -> bool:
    """Whether accepting a line flagged ``stale`` may lift the suspension of ``rule``:
    never where review corrected the rule before its first acceptance, the line being that
    acceptance (``stale:0:C``, C above 0) or a later one. Each acceptance is held to the
    bars of the one before it (:func:`_check_offer`), and the first one's were chosen with
    the corrections in view, the bars the rule was first measured on being lost with its
    record (a killed run) or never set: lowered once the miss was seen, they would lift a
    suspension on numbers that missed the rule's own."""
    acceptances, corrections = stale
    first = acceptances == 0 and corrections > 0
    return not first and rule not in recorded.corrected_first


def _as_strict(bars: Bars, latest: tuple[str, int]) -> bool:
    """Whether ``bars`` are each at least as strict as ``latest``, the minimum precision
    (as written) and held-out rows an acceptance recorded: compared as numbers, so that
    ``0.90`` is ``0.9``.

    Raises ``ValueError`` or ``TypeError`` for a recorded bar that is not one."""
    precision, held_out = latest
    return Fraction(bars.min_precision) >= Fraction(precision) and (
        bars.min_held_out >= held_out
    )


def _unmeasured(rule: rules.Rule) -> rules.Rule:
    """``rule`` without what an acceptance sets."""
    return replace(rule, auto=True, held_out=None, mined_cutoff=None)


def _meets(line: CandidateLine, bars: Bars) -> bool:
    """Whether the line's held-out numbers meet both bars."""
    return (
        line.coverage >= bars.min_held_out
        and line.correct >= Fraction(bars.min_precision) * line.coverage
    )


def _toml(text: str) -> str:
    """``text`` as a TOML basic string, a character that would not show written as an
    escape. JSON's quoting is TOML's for the rest."""
    return "".join(
        f"\\U{ord(c):08X}" if unicodedata.category(c) in _UNSHOWABLE else c
        for c in json.dumps(text, ensure_ascii=False)
    )


def _rule_text(
    line: CandidateLine, cutoff: datetime.date, bars: Bars, *, lifts: bool = True
) -> str:
    """The ``[[rule]]`` table of an accepted line.

    ``auto`` is true where the line's held-out numbers meet both bars and its acceptance
    may make the rule pre-mark rows (``lifts``, :func:`_lifts`). They measured the mined
    destination: a rule with another target has none, so it carries none and is never
    pre-marked.

    The order of the keys is chosen for a write cut short: ``created-by = "mined"`` right
    after the ID makes ``source`` and ``sign`` required, and ``target``, required too,
    comes last. So no start of the table loads as a rule until all of it is there, and
    none loads as one whose ``auto`` fell back to its default.
    """
    as_mined = line.target == line.mined
    auto = lifts and as_mined and _meets(line, bars)
    match = "creditor_id" if line.tier == 1 else "pattern"
    text = [
        "",
        "[[rule]]",
        f"id = {_toml(rule_id(line.candidate))}",
        'created-by = "mined"',
        f"auto = {'true' if auto else 'false'}",
        f"mined_cutoff = {cutoff.isoformat()}",
    ]
    if as_mined:
        text.append(f"held_out = {{ coverage = {line.coverage}, correct = {line.correct} }}")
    text += [
        f"match = {{ {match} = {_toml(line.key)} }}",
        f"sign = {_toml(line.sign)}",
        f"source = {_toml(':'.join(line.source))}",
        f"target = {_toml(':'.join(line.target))}",
    ]
    return "\n".join(text) + "\n"


def _commit(
    saved: CandidateFile,
    accepted: Sequence[CandidateLine],
    rejected: Sequence[CandidateLine],
    target: _RulesFile,
) -> tuple[str, ...]:
    """Decide the lines again under the lock, then the write and the records, in one
    staging transaction; what to tell the user once it is committed."""
    store = staging.open_as_is()
    signals = _Signals(store)
    plan = _Plan()
    with contextlib.closing(store):
        try:
            try:
                with store.transaction():
                    plan = _plan(saved, accepted, target, _Records.read(store))
                    store.upgrade()
                    if accepted:
                        target.check(b"")  # still the bytes that were read
                    if plan.added:
                        signals.catch()  # just before the write
                    try:
                        target.append(plan.added)
                        _record(store, saved, accepted, rejected, plan.suspended)
                        if accepted:
                            target.check(plan.added)  # the last call before COMMIT
                    except BaseException:
                        # First, and with no call: a signal from here on is dropped.
                        signals.settling = True
                        # Only under the lock, so that no other run has recorded a rule of
                        # it. An error that ended the transaction (a full disk) gave the
                        # lock up: then `_settle` takes it again and looks at the records.
                        if store.in_transaction:
                            target.take_back(plan.added)
                        raise
                    # The last step of the body: from here a signal is held, never raised,
                    # so that none can cut short the handling of a failed COMMIT below.
                    signals.committing = True
            except Exception as failure:
                signals.settling = True  # a failed COMMIT's take-back is not stopped either
                overtaken = _settle(store, target, plan)
                if signals.held is not None:  # it came before the take-back began
                    raise Interrupted(signals.held) from None
                told = _told(failure, target, plan, overtaken=overtaken)
                if told is None:
                    raise
                raise told from None
            except BaseException:  # interrupted
                signals.settling = True
                _settle(store, target, plan)
                raise
        finally:
            signals.restore()
    return plan.notes


def _record(
    store: staging.Store,
    saved: CandidateFile,
    accepted: Sequence[CandidateLine],
    rejected: Sequence[CandidateLine],
    held: frozenset[str],
) -> None:
    """The records, each acceptance with the correction count it saw: a stale rule's
    line's C, which :func:`_check_offer` found current, and none for any other, whose rule
    :func:`_plan` refused where review had corrected it. A stale rule's suspension stands
    where the rule is one of ``held``, which no acceptance lifts (:func:`_lifts`), or its
    line's numbers miss a bar of the file, bars :func:`_check_offer` found at least as
    strict as those of the rule's latest acceptance."""
    for line in rejected:
        store.record_rejection(line.candidate, line.coverage, line.correct)
    for line in accepted:
        rule = rule_id(line.candidate)
        if line.stale is None:
            baseline, suspended = 0, False
        else:
            baseline = line.stale[1]
            suspended = rule in held or not _meets(line, saved.bars)
        store.record_acceptance(
            rule,
            line.candidate,
            held_out=(line.coverage, line.correct),
            bars=(saved.bars.min_precision, saved.bars.min_held_out),
            mined_cutoff=saved.cutoff,
            baseline=baseline,
            suspended=suspended,
        )


def _settle(store: staging.Store, target: _RulesFile, plan: _Plan) -> bool:
    """After a call that failed and did not take its append back in the transaction: end
    the transaction, and take the append back while no rule of it has a record. Whether
    it left the append because another run has recorded a rule of it."""
    if not target.wrote or target.settled:
        return False
    if store.in_transaction:
        # The COMMIT failed and left the transaction open, the lock still held. It is
        # ended here, so that nothing of it is committed later.
        try:
            target.take_back(plan.added)
        finally:
            with contextlib.suppress(sqlite3.Error):
                store.rollback()
        return False
    # Ended without this call's COMMIT: an error SQLite rolls back itself, such as a full
    # disk, or the rollback ran. With the lock given up, another run may have found one of
    # these rules in the file and recorded it. Then the append stays, and since the same
    # candidate file would now be refused as accepted, the message says to mark `a` only
    # the lines of the others (`STAGING_OVERTAKEN`). Read under the lock again, so that no
    # run records one meanwhile. A store that cannot be had leaves the rules, too.
    overtaken = False
    with contextlib.suppress(staging.StoreError, sqlite3.Error), store.transaction():
        overtaken = not plan.appended.isdisjoint(store.accepted_rules())
        if not overtaken:
            target.take_back(plan.added)
    return overtaken


def _told(
    failure: Exception, target: _RulesFile, plan: _Plan, *, overtaken: bool
) -> RulesFileError | None:
    """The fixed reason for a failure once the call began on the rules file, chosen from
    what the rules path names once the take-back is done, or, where ``overtaken``, from
    another run having recorded a rule of the block meanwhile (:func:`_settle`); None to
    pass the failure on as it is."""
    changed = isinstance(failure, (_ChangedError, _UnwritableError))
    if not changed and not (
        target.wrote and isinstance(failure, (sqlite3.Error, staging.StoreError))
    ):
        return None
    if overtaken and not changed:
        return RulesFileError(STAGING_OVERTAKEN)
    found, held, loads = target.named_now(plan)
    if not changed:
        return RulesFileError(STAGING_LEFT if held else STAGING)
    if isinstance(failure, _UnwritableError) and found == target.before:
        return RulesFileError(UNREADABLE)  # what got in was cut off, or nothing did
    if not held:
        return RulesFileError(CHANGED)
    return RulesFileError(CHANGED_LEFT if loads else CHANGED_UNLOADABLE)


class _Signals:
    """SIGINT, SIGTERM and SIGHUP from just before the write until ``COMMIT`` has returned
    or the take-back has finished. Each stops the call as Ctrl-C does while the transaction
    of ``store`` is open, until ``settling`` is set, by the first of them or by a failure:
    after that each is dropped, so that a take-back is not stopped and the first cause
    stands. Once ``COMMIT`` has returned the transaction is closed and the accept done, so
    a signal handled then is dropped too. A signal ignored before stays ignored.

    Once ``committing`` is set, the last step of the transaction's body, with ``COMMIT``
    next, the first signal is ``held`` and none is raised: one raised in the handling of a
    failed ``COMMIT`` would skip its take-back. The caller drops a held signal where
    ``COMMIT`` returns, and raises it once the take-back is done where it fails.

    Python runs a handler between two steps of the interpreter, never inside a call to C,
    such as the one that commits: so a signal that comes while ``COMMIT`` runs is handled
    after it, and the store tells whether it was committed."""

    def __init__(self, store: staging.Store) -> None:
        self.settling = False
        self.committing = False
        self.held: int | None = None  # the signal held once `committing` was set
        self._store = store
        self._before: dict[int, Callable[[int, FrameType | None], Any] | int] = {}

    def catch(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return  # only the main thread may set a handler
        for number in _CAUGHT:
            before = signal.getsignal(number)
            if before is None or before is signal.SIG_IGN:
                continue  # set outside Python, or ignored: left as it is
            self._before[number] = before
            signal.signal(number, self._handle)

    def restore(self) -> None:
        """Put back the handlers that were in place before."""
        self.settling = True
        while self._before:
            number, before = self._before.popitem()
            signal.signal(number, before)

    def _handle(self, number: int, frame: FrameType | None) -> None:
        if self.settling or not self._store.in_transaction:
            return  # a take-back has begun, or COMMIT has returned: dropped
        if self.committing:
            if self.held is None:
                self.held = number  # until COMMIT is known: the caller decides
            return
        self.settling = True
        raise Interrupted(number)


class _RulesFile:
    """The rules file, open through one descriptor; ``before`` its bytes as read, and
    ``rules`` their rules.

    ``wrote`` is set before the write is made, and ``settled`` once a take-back looked at
    the file.
    """

    def __init__(
        self, path: Path, descriptor: int, info: os.stat_result, before: bytes
    ) -> None:
        self._path = path
        self._descriptor = descriptor
        self._info = info
        self.before = before
        try:
            self.rules = rules.loads(before)
        except rules.RulesError:
            raise RulesFileError(INVALID) from None
        self.wrote = False
        self.settled = False
        self._written: int | None = None  # the count the write returned, if it did
        self._end: int | None = None  # the offset the take-back found

    @classmethod
    @contextlib.contextmanager
    def opened(cls, path: Path, *, writable: bool) -> Iterator[_RulesFile]:
        """The rules file at ``path``, checked and read, open for appending if
        ``writable``. It is never made here: a mistyped ``--rules`` would make a file
        that nothing loads.

        It is checked through its path first, a symbolic link followed, so that a
        directory or another user's file is refused as not a private file of the user's,
        and not as one that cannot be opened to write; and again through the descriptor
        it is read through (:func:`_read`), the file that is read."""
        _check_named(path)
        flags = os.O_RDWR | os.O_APPEND if writable else os.O_RDONLY
        try:
            # O_NONBLOCK: a FIFO put there cannot block.
            descriptor = os.open(path, flags | os.O_NONBLOCK)
            if descriptor <= _STDERR:  # started with a standard descriptor closed
                lowest = descriptor
                try:
                    descriptor = fcntl.fcntl(lowest, fcntl.F_DUPFD_CLOEXEC, _STDERR + 1)
                finally:
                    os.close(lowest)
        except FileNotFoundError:
            raise RulesFileError(MISSING) from None
        except OSError:
            raise RulesFileError(UNREADABLE) from None
        try:
            info, before = _read(descriptor)
            yield cls(path, descriptor, info, before)
        finally:
            os.close(descriptor)

    def append(self, added: bytes) -> None:
        """Append ``added`` in one write, never followed by another: a short count is a
        failure. On any failure the caller takes back what got in (:meth:`take_back`)."""
        if not added:
            return
        self.wrote = True
        try:
            # An interrupt between the system call and this assignment loses the count;
            # the offset keeps it.
            self._written = os.write(self._descriptor, added)
        except OSError:
            raise _UnwritableError from None  # what got in, the offset tells
        if self._written != len(added):
            raise _UnwritableError
        try:
            os.fsync(self._descriptor)
        except OSError:
            raise _UnwritableError from None

    def check(self, added: bytes) -> None:
        """Raise :class:`_ChangedError` unless the path names the open file and it holds
        exactly the bytes read and ``added``.

        The path is asked first and the content read last, in one call that asks for one
        byte more, so that a longer file shows. Nothing reads or checks the file after
        it.
        """
        expected = self.before + added
        if not self._is_named():
            raise _ChangedError
        try:
            found = os.pread(self._descriptor, len(expected) + 1, 0)
        except OSError:
            raise _ChangedError from None
        if found != expected:
            raise _ChangedError

    def take_back(self, added: bytes) -> None:
        """Cut the file back to the bytes read, only where the path still names the open
        file and that holds exactly the bytes read and the part of ``added`` the write got
        in. Anything else, an editor's save after the write included, is left as it is.

        The part is the offset the write left less the bytes read: with ``O_APPEND`` only a
        write moves it, to where the write ended, and the kernel moves it in the system
        call, so an interrupt after that cannot lose it. A save before the write moved the
        end of the file, so the part is not found then either. The content is read last,
        in one call, after the path is asked, and only the cut follows it.

        The caller holds the staging lock, so that no other run has recorded a rule the
        cut would take out of the file.
        """
        if not self.wrote or self.settled:
            return
        self.settled = True
        try:
            self._end = os.lseek(self._descriptor, 0, os.SEEK_CUR)
            written = self._end - len(self.before)
            if not (0 < written <= len(added) and self._written in (None, written)):
                return  # nothing got in, or the file is not as the write left it
            if not self._is_named():
                return  # replaced, or the link retargeted: the path names another file
            expected = self.before + added[:written]
            found = os.pread(self._descriptor, len(expected) + 1, 0)  # the last read
            if found != expected:
                return  # a save: it wins
            os.ftruncate(self._descriptor, len(self.before))
            os.fsync(self._descriptor)
        except OSError:
            pass  # what is there cannot be told: it is left as it is

    def named_now(self, plan: _Plan) -> tuple[bytes | None, bool, bool]:
        """The bytes of the file the path names, once the take-back is done (None where
        there is none, or it is not a regular file), whether they hold what this call
        wrote, and whether they load.

        They hold it where a rule of theirs has an ID of the block, or, where they do not
        load, where they end with the part of the block the write got in
        (:meth:`_got_in`) or hold an ID of the block. Where they cannot be read they may
        hold it.
        """
        if not self.wrote:
            return None, False, False
        try:
            found = _read_named(self._path)
        except OSError:
            return None, True, True  # cannot be told: it may
        if found is None:
            return None, False, False
        try:
            loaded = rules.loads(found)
        except rules.RulesError:
            written = self._got_in(found, plan.added)
            ends = 0 < written <= len(plan.added) and found.endswith(plan.added[:written])
            named = any(wanted.encode() in found for wanted in plan.appended)
            return found, ends or named, False
        return found, not plan.appended.isdisjoint(rule.id for rule in loaded.rules), True

    def _got_in(self, found: bytes, added: bytes) -> int:
        """How much of ``added`` the write got in: the count it returned, or, where it
        returned none, the longest start of ``added`` that ``found`` ends with, of no more
        bytes than the offset the write left, and long enough to hold the first table's
        header (``[[rule]]`` and the line feed the block begins with).

        Not the offset less the bytes read: the write began at the end of the file as it
        was at the write, which a save in place just before it (W4) may have moved, and
        nothing tells where that was. Only a write moves the offset, so an offset still at
        the start says that nothing got in. A shorter start is not taken as the write's: a
        file the user saved ends with a line feed as well, the byte the block begins with,
        and would be told as holding what was written. So, where the count is unknown, a
        write that got only part of that header in behind a save (W4) is told as having
        got nothing in."""
        if self._written is not None:
            return self._written
        end = self._offset()
        header = added.find(_HEADER)
        if not end or not found or header < 0:
            return 0
        least = header + len(_HEADER)
        limit = min(len(added), end)
        # The starts of `added` of `least` bytes or more that end in the file's last byte,
        # longest first.
        while (last := added.rfind(found[-1:], least - 1, limit)) >= 0:
            if found.endswith(added[: last + 1]):
                return last + 1
            limit = last
        return 0

    def _offset(self) -> int | None:
        """The descriptor's offset, which only the write moves: the one the take-back
        found, or asked now. None where it cannot be asked."""
        if self._end is not None:
            return self._end
        try:
            return os.lseek(self._descriptor, 0, os.SEEK_CUR)
        except OSError:
            return None

    def _is_named(self) -> bool:
        """Whether the path still names the open file."""
        try:
            return os.path.samestat(os.stat(self._path), self._info)
        except OSError:
            return False


def _check_named(path: Path) -> None:
    """Refuse the file ``path`` names, a symbolic link followed, unless it is a private
    regular file of the user's. Looked at before the file is opened: opening a directory or
    another user's file to write fails, and would be told as a file that cannot be read or
    written."""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        raise RulesFileError(MISSING) from None
    except OSError:
        raise RulesFileError(UNREADABLE) from None
    try:
        rules.check_private(info)
    except rules.RulesError:
        raise RulesFileError(NOT_PRIVATE) from None


def _read(descriptor: int) -> tuple[os.stat_result, bytes]:
    """The file's identity and its bytes, read through ``descriptor`` if it is a private
    regular file of the user's (the target of a symbolic link)."""
    try:
        info = os.fstat(descriptor)
    except OSError:
        raise RulesFileError(UNREADABLE) from None
    try:
        rules.check_private(info)
    except rules.RulesError:
        raise RulesFileError(NOT_PRIVATE) from None
    try:
        return info, _content(descriptor)
    except OSError:
        raise RulesFileError(UNREADABLE) from None


def _content(descriptor: int) -> bytes:
    """All the bytes of the file open as ``descriptor``, read with ``pread``, so that the
    offset stays where it was (at 0 until a write moves it)."""
    content = bytearray()
    while chunk := os.pread(descriptor, 1 << 16, len(content)):
        content += chunk
    return bytes(content)


def _read_named(path: Path) -> bytes | None:
    """The bytes of the file ``path`` names now, a symbolic link followed; None where
    there is none, or it is not a regular file."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        return _content(descriptor)
    finally:
        os.close(descriptor)
