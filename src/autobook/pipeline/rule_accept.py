"""``autobook rules accept`` — building block of ch.5 section 5.2.

Design: proposal 0004 section 4 and R2; proposal 0005 section 4.2. The only route of a
mined rule into the user's rules file: each line marked ``a`` in the candidate file
(:mod:`autobook.pipeline.rule_candidates`) becomes one ``[[rule]]``, each line marked ``x``
is recorded as rejected. The whole file is taken or none of it: one append of the rules
that are not in the file yet, in the order of their lines, and one commit of every record.

**Order.** The rules file is checked through its path, then opened, checked again and read
first, then the store as it is, and every refusal that needs no lock is made; ``--check``
stops there. The rest runs in one staging transaction, the scoped exception ``decide``
writes under (AGENTS.md): the acceptance records are read again under the lock and each
``a`` line is decided from them, refused if its rule has a record, recorded only if the
file holds its rule equal, appended otherwise; then a check that the rules path still names
the file read and that it holds the bytes read, one ``O_APPEND`` write, the records, the
final check and ``COMMIT``. The file is never re-serialised, renamed or replaced, and is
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

Candidate lines, rules and accounts are personal data (ch.8 section 8.5): a refusal is a
fixed reason, for the candidate file with its line number. A rule's ID is the user's own
label, so no :class:`rules.RulesError` text is passed on.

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
from dataclasses import dataclass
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
    lines, and ``appended``, their IDs."""

    added: bytes = b""
    appended: frozenset[str] = frozenset()


def accept(saved: CandidateFile, *, coa: CoaContract, rules_path: Path, check: bool) -> None:
    """Record the decisions of the candidate file ``saved``: append each ``a`` candidate
    to the rules file at ``rules_path`` and record it, and each ``x`` one, in the staging
    store at its default path. With ``check``, make every refusal only: nothing is made,
    written or locked.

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
            return
        # Every refusal that needs no lock, from the store as it is (`decide --check` reads
        # it so). It may refuse a line; one it lets through is decided again under the lock.
        _plan(saved, accepted, target, _recorded_as_is())
        if not check:
            _commit(saved, accepted, rejected, target)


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


def _recorded_as_is() -> set[str]:
    """The rule IDs with an acceptance record, the store read as it is, with no
    transaction, and nothing made or upgraded."""
    store = staging.open_current()
    if store is None:
        return set()  # none, empty or version 1: it holds no record
    with contextlib.closing(store):
        return store.accepted_rules()


def _plan(
    saved: CandidateFile,
    accepted: Sequence[CandidateLine],
    target: _RulesFile,
    recorded: set[str],
) -> _Plan:
    """Decide each of the ``accepted`` lines from the rule IDs ``recorded`` and the rules
    file as read: refuse the file for a rule that has a record (a saved offer is not
    replayed), or for one the file holds that differs in any field as :func:`rules.load`
    reads it; record only a rule the file holds equal (an earlier call added it and did not
    get as far as its record); append the others.

    The records are looked at first, so that a rule accepted before and edited since is
    refused as accepted, not as another rule with its ID.
    """
    for line in accepted:
        if rule_id(line.candidate) in recorded:
            raise CandidateFileError("the rule is already accepted", line.number)
    existing = {rule.id: rule for rule in target.rules.rules}
    new: list[str] = []
    ids: set[str] = set()
    for line in accepted:
        text = _rule_text(line, saved.cutoff, saved.bars)
        try:
            (rule,) = rules.loads(f"version = {rules.FILE_VERSION}\n{text}".encode()).rules
        except rules.RulesError:
            raise CandidateFileError(
                "the line does not make a valid rule", line.number
            ) from None
        found = existing.get(rule.id)
        if found is None:
            new.append(text)
            ids.add(rule.id)
        elif found != rule:
            raise CandidateFileError(
                "the rules file holds another rule with this candidate's ID", line.number
            )
    if not new:
        return _Plan()
    before = target.before
    start = "\n" if before and not before.endswith(b"\n") else ""
    added = (start + "".join(new)).encode("utf-8")
    try:
        rules.loads(before + added)
    except rules.RulesError:
        raise RulesFileError(NO_ROOM) from None
    return _Plan(added, frozenset(ids))


def _toml(text: str) -> str:
    """``text`` as a TOML basic string, a character that would not show written as an
    escape. JSON's quoting is TOML's for the rest."""
    return "".join(
        f"\\U{ord(c):08X}" if unicodedata.category(c) in _UNSHOWABLE else c
        for c in json.dumps(text, ensure_ascii=False)
    )


def _rule_text(line: CandidateLine, cutoff: datetime.date, bars: Bars) -> str:
    """The ``[[rule]]`` table of an accepted line.

    ``auto`` is true where the line's held-out numbers meet both bars. They measured the
    mined destination: a rule with another target has none, so it carries none and is
    never pre-marked.

    The order of the keys is chosen for a write cut short: ``created-by = "mined"`` right
    after the ID makes ``source`` and ``sign`` required, and ``target``, required too,
    comes last. So no start of the table loads as a rule until all of it is there, and
    none loads as one whose ``auto`` fell back to its default.
    """
    as_mined = line.target == line.mined
    auto = (
        as_mined
        and line.coverage >= bars.min_held_out
        and line.correct >= Fraction(bars.min_precision) * line.coverage
    )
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
) -> None:
    """Decide the lines again under the lock, then the write and the records, in one
    staging transaction."""
    store = staging.open_as_is()
    signals = _Signals(store)
    plan = _Plan()
    with contextlib.closing(store):
        try:
            try:
                with store.transaction():
                    plan = _plan(saved, accepted, target, store.accepted_rules())
                    store.upgrade()
                    if accepted:
                        target.check(b"")  # still the bytes that were read
                    if plan.added:
                        signals.catch()  # just before the write
                    try:
                        target.append(plan.added)
                        _record(store, saved, accepted, rejected)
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


def _record(
    store: staging.Store,
    saved: CandidateFile,
    accepted: Sequence[CandidateLine],
    rejected: Sequence[CandidateLine],
) -> None:
    for line in rejected:
        store.record_rejection(line.candidate, line.coverage, line.correct)
    for line in accepted:
        store.record_acceptance(
            rule_id(line.candidate),
            line.candidate,
            held_out=(line.coverage, line.correct),
            bars=(saved.bars.min_precision, saved.bars.min_held_out),
            mined_cutoff=saved.cutoff,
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
