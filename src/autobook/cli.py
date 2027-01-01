"""The ``autobook`` command (ch.5 section 5.5; proposal 0005 sections 4.2 and 4.3).

Built so far: ``autobook export``, which prints the reader's ``coa`` and
``corpus`` contracts and is read-only, ``autobook propose``, which returns the
skipped rows to pending, admits OFX statements into the staging store
(:mod:`autobook.pipeline.admission`), then searches the ledger for the pending rows,
classifies them, pairs their transfers and screens their creates
(:mod:`autobook.pipeline.disposition`),
``autobook review-file``, which writes the review file of the pending queue, under each row
the ledger's entries that match it or hold it back, and records the review in staging
(:mod:`autobook.pipeline.review_file`), ``autobook decide``, which checks that
a saved review file is private (:mod:`autobook.pipeline.handback`), parses it and records
its decisions to staging (:mod:`autobook.pipeline.decide`),
``autobook trial backtest``, the rolling-origin backtest of an exported corpus
(:mod:`autobook.pipeline.trial`), which reads two contract files and writes one report
file, ``autobook trial mine``, which writes the candidate file of the rules mined from
such a corpus, and ``autobook rules accept``, which takes that file back, appends the
accepted rules to the user's rules file and records the decisions in staging
(:mod:`autobook.pipeline.rule_accept`). ``export``, ``propose``, ``review-file`` and
``decide`` reach the ledger only through :mod:`autobook.book.reader` and
:mod:`autobook.contracts`, and only read it; ``trial`` and ``rules`` open no ledger.
``review-file`` loads it only where a row is pending.

Standard output carries what was asked for, ``export``'s contracts, ``propose``'s report
or the review file, or nothing: every one is built before any is written; whatever else
is written to standard output from the load on, by the ledger's plugins as it loads or
later as the process ends, goes to standard error (or nowhere, if standard error is
closed); and a failure is reported there too, without a traceback.
"""

from __future__ import annotations

import argparse
import contextlib
import decimal
import errno
import fcntl
import functools
import json
import os
import re
import signal
import sqlite3
import sys
import textwrap
import traceback
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Final, TextIO

from autobook import config as configuration
from autobook import staging
from autobook.book import reader
from autobook.contracts import (
    COA_NAME,
    CORPUS_NAME,
    CoaContract,
    ContractError,
    CorpusContract,
    ExistingContract,
    ExistingRequest,
    coa_from_json,
    coa_to_json,
    corpus_to_json,
)
from autobook.pipeline import admission, decide, handback, review_file, review_parser

if TYPE_CHECKING:
    from autobook.pipeline import disposition

__all__ = ["main"]

# "Nothing to do" (section 4.3): `review-file` with no pending row.
_EXIT_NOTHING: Final = 1

# "Usage or configuration error" (proposal 0005 section 4.3). A ledger that does not
# load, or that the reader refuses, exits with it too, provisionally until the writer
# lock of #38 lands: the reader does not yet tell apart the refusals section 4.3 gives
# code 4. The numbering of section 4.3 is fixed now that ``propose`` returns 7.
_EXIT_USAGE: Final = 2

# "The batch gate or the version gate refused" (section 4.3). Built so far: the refusal
# of a changed periodless setting (section 9.3), and `decide`'s of a review file that is
# not of a current review (section 10.3). Both record nothing.
_EXIT_GATE: Final = 3

# "The review file did not parse" (section 4.3), or is not private (section 12): the line
# number or the reason is on standard error, and nothing of the file is recorded. `rules
# accept` refuses its candidate file with it in the same way.
_EXIT_REVIEW_FILE: Final = 5

# "A statement was rejected at admission" (section 4.3): the reason is reported per
# file, and the other files of the call proceed.
_EXIT_REJECTED: Final = 7

# Interrupted (Ctrl-C): 128 and the number of SIGINT, the status a shell gives a
# command its interrupt ended.
_EXIT_INTERRUPTED: Final = 130

# `rules accept` handles SIGTERM and SIGHUP as Ctrl-C while its write is in flight: 128 and
# the number of SIGTERM, and of SIGHUP, the status a shell gives a command each ended.
_EXIT_TERMINATED: Final = 143
_EXIT_HUNG_UP: Final = 129
_EXIT_SIGNALLED: Final[dict[int, int]] = {
    signal.SIGINT: _EXIT_INTERRUPTED,
    signal.SIGTERM: _EXIT_TERMINATED,
    signal.SIGHUP: _EXIT_HUNG_UP,
}

# `Reading.existing` fails a request rather than answer it without an entry it must hold.
# The exception's words can quote an amount, a file and a line, so they are not passed on.
_UNSEARCHABLE: Final = (
    "the ledger cannot be searched: it holds a sum too large to add exactly, or a posting "
    "a plugin left incomplete (an unbooked cost, say); nothing was recorded"
)

# In the order they are printed.
_CONTRACTS: Final = (COA_NAME, CORPUS_NAME)

# The header Python's traceback module starts a traceback with, an exception group's
# included: a line of its own, after the group's margin, with a stack frame under it
# (Python prints it only above one). The first one of a plugin that fails or cannot be
# imported follows Beancount's own words on the error's first line
# (loader.run_transformations). Text that only mentions a traceback is not one.
_TRACEBACK: Final = re.compile(
    r'(?:\A.*?Error (?:applying plugin|importing) ".*": |^)'
    r"(?P<header>[ |+]*(?:Exception Group )?Traceback \(most recent call last\):)\n"
    r'(?=[ |]*File ")',
    re.MULTILINE,
)

# Where Python says a syntax error is, above the source line and its caret. A stack
# frame's line goes on: `File "…", line N, in <function>`.
_LOCATION: Final = re.compile(r'File ".*", line \d+')

# What `review-file --help` says above its options. It is printed as written
# (RawDescriptionHelpFormatter), so that each command on a line of its own can be copied.
_REVIEW_FILE_HELP: Final = """\
Write the review file of the pending rows to standard output.

Under each row stand the entries of your ledger that may be its line. The
ledger is loaded for that, and its plugins run. `a` confirms an entry only
where Autobook has matched the row to it: the row then shows `(none)` for an
account, and no comment above it says otherwise. On a row that shows an
account, or where you type one, `a` creates a new entry beside those shown.
`m` on the line of an entry chooses that entry, where the comment above the
row offers it.

The file holds counterparty names and entries of your ledger, so it must be
private to you: mode 0600 and no access control list (ACL). `autobook decide
--from FILE` refuses one that group or others have access to.

Create FILE in a directory of your own with mode 0700 on tmpfs, ext2/3/4, xfs
or btrfs, such as $XDG_RUNTIME_DIR if that is set, never in a shared or synced
folder. No other user can reach a file in there, whatever its mode.

Under the usual umask 022 a plain `> FILE` makes it 0644. This command makes it
0600, unless a default ACL of the directory overrides the umask:

  (umask 077 && autobook review-file > FILE)

FILE must be a new file, as a redirection keeps the mode of an existing one.
For a file that exists already, run `chmod 600 FILE`; if others could write to
it, delete it and create it again.

Check the file before you edit it. This records nothing:

  autobook decide --check --from FILE

`decide` names the reason when it refuses the file. For its mode, or if you
cannot open or write the file, run `chmod 600 FILE`. For an ACL, run
`setfacl -b FILE && chmod 600 FILE`, as `chmod` alone does not remove one. For
its file system, or where these do not help, copy the file to another directory
as described above, and delete the original.

When you have edited the file, hand it back with `autobook decide --from FILE`
and then delete it.
"""


def _parser(*, trial_options: bool = False) -> argparse.ArgumentParser:
    """The command line. ``trial_options`` adds the options of ``trial backtest`` and
    ``trial mine``, which :func:`main` asks for only when the call is a ``trial`` one: see
    there."""
    parser = argparse.ArgumentParser(
        prog="autobook",
        description="Books OFX bank statements into a Beancount ledger.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser(
        "export",
        help="print the reader's contracts as JSON, one document per line; read-only",
    )
    export.add_argument("--ledger", required=True, type=Path, help="the main ledger file")
    export.add_argument(
        "--source-account",
        required=True,
        action="append",
        metavar="ACCOUNT",
        help="a source account, as the ledger writes it; repeat for each one",
    )
    export.add_argument(
        "--contract", choices=_CONTRACTS, help="print this contract only (default: all)"
    )
    export.add_argument(
        "--json", action="store_true", help="accepted; the output is JSON either way"
    )
    propose = commands.add_parser(
        "propose",
        help=(
            "admit OFX statements and classify the pending rows; writes staging, never the"
            " ledger"
        ),
    )
    propose.add_argument(
        "--config",
        type=Path,
        help="the configuration file (default: $XDG_CONFIG_HOME/autobook)",
    )
    propose.add_argument(
        "--producer",
        nargs=2,
        action="append",
        default=[],
        metavar=("FILE", "STRING"),
        help="the converter's producer string for one of the FILE arguments; repeatable",
    )
    propose.add_argument(
        "--originals-from",
        choices=("-",),
        help="read NUL-ended `checksum<TAB>path` records of original statements from stdin",
    )
    propose.add_argument(
        "--json", action="store_true", help="print one JSON document: each file's result"
    )
    propose.add_argument("files", nargs="+", metavar="FILE", help="an OFX statement")
    review_command = commands.add_parser(
        "review-file",
        help=(
            "write the review file of the pending rows (keep it private: see its --help);"
            " writes staging, never the ledger"
        ),
        description=_REVIEW_FILE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    review_command.add_argument(
        "--config",
        type=Path,
        help="the configuration file (default: $XDG_CONFIG_HOME/autobook)",
    )
    decide_command = commands.add_parser(
        "decide",
        help="record a saved review file's decisions; writes staging, never the ledger",
    )
    decide_command.add_argument(
        "--from",
        dest="review_file",
        required=True,
        type=Path,
        metavar="FILE",
        help=(
            "the saved review file; it must be private to you (mode 0600, no ACL):"
            " see `autobook review-file --help`"
        ),
    )
    decide_command.add_argument(
        "--check", action="store_true", help="parse and validate only; record nothing"
    )
    decide_command.add_argument(
        "--config",
        type=Path,
        help="the configuration file (default: $XDG_CONFIG_HOME/autobook)",
    )
    rules_command = commands.add_parser("rules", help="tooling over the rules file")
    rules_commands = rules_command.add_subparsers(dest="rules_command", required=True)
    accept = rules_commands.add_parser(
        "accept",
        help=(
            "record the decisions of a candidate file: appends to the rules file and writes"
            " staging, never the ledger"
        ),
    )
    accept.add_argument(
        "--from",
        dest="candidate_file",
        required=True,
        type=Path,
        metavar="FILE",
        help="the saved candidate file of `trial mine`",
    )
    accept.add_argument(
        "--coa", required=True, type=Path, metavar="FILE", help="a `coa` contract file"
    )
    accept.add_argument(
        "--rules",
        type=Path,
        metavar="FILE",
        help="the rules file (default: rules.toml in the user config directory)",
    )
    accept.add_argument(
        "--check", action="store_true", help="validate only; write and record nothing"
    )
    trial_command = commands.add_parser(
        "trial", help="trial tooling over an exported corpus; writes only its --out file"
    )
    trial_commands = trial_command.add_subparsers(dest="trial_command", required=True)
    backtest = trial_commands.add_parser(
        "backtest",
        help="rolling-origin backtest with rule mining; writes a counts-only JSON report",
    )
    mine = trial_commands.add_parser(
        "mine",
        help="mine rule candidates from an exported corpus; writes a private candidate file",
    )
    if trial_options:
        from autobook.pipeline import trial  # noqa: PLC0415 - see `main`

        trial.add_backtest_arguments(backtest)
        trial.add_mine_arguments(mine)
    return parser


def _fail(message: str, code: int = _EXIT_USAGE) -> int:
    # AttributeError: started with standard error closed, sys.stderr is None. OSError,
    # ValueError: its file is gone, or it was closed. The exit code is still returned.
    with contextlib.suppress(AttributeError, OSError, ValueError):
        sys.stderr.write(f"error: {message}\n")
    return code


class _Refused(Exception):
    """The ledger cannot be read; the text is what to tell the user."""


def _read_ledger(
    ledger: Path, source_paths: Sequence[tuple[str, ...]]
) -> tuple[CoaContract, CorpusContract, reader.Reading]:
    """Load the ledger and build its contracts; raises :class:`_Refused`. The load itself
    is returned too, for ``existing``.

    Loading runs the ledger's plugins; what they write to ``sys.stdout`` goes to standard
    error. Unlike a log, this is output to the user who ran the command, so the reader's
    own words, with their paths and line numbers, are passed on; only the stack frames of
    a traceback are left out.
    """
    try:
        with _sys_stdout_aside():
            reading = reader.read(ledger, source_paths)
        if reading.errors:
            raise _Refused(_load_errors(reading.errors))
        return reading.coa(), reading.corpus(), reading
    except _Refused:
        raise
    except (reader.RefusedLedgerError, reader.LedgerLoadError) as exc:
        raise _Refused(str(exc)) from None
    except BaseException as exc:
        if _interrupted(exc):
            raise  # Ctrl-C, alone or in an exception group: main reports it
        if _not_a_file(exc):
            raise _Refused(str(exc)) from None  # "<path> is not a file", the reader's words
        # A plugin that raises while it is imported (an OSError too), or exits (even
        # with 0), or raises what is no Exception (an exception group with an exit in
        # it, a cancelled task), comes through Beancount's loader; so would a ledger
        # value a contract refuses.
        described = _without_frames("".join(traceback.format_exception(exc)))
        raise _Refused(f"cannot read the ledger: {described}") from None


def _existing(reading: reader.Reading, request: ExistingRequest) -> ExistingContract:
    """``reading.existing``; raises :class:`_Refused` where the load holds what it cannot
    answer with."""
    try:
        return reading.existing(request)
    except (decimal.Inexact, decimal.Rounded, TypeError):
        raise _Refused(_UNSEARCHABLE) from None


def _export(ledger: Path, source_accounts: Sequence[str], contract: str | None) -> int:
    sources = {name: tuple(name.split(reader.SEPARATOR)) for name in source_accounts}
    # Loading runs the ledger's plugins; standard output is for the contracts.
    with _stdout_kept() as stdout:
        try:
            coa, corpus, _ = _read_ledger(ledger, tuple(sources.values()))
        except _Refused as exc:
            return _fail(str(exc))
        opened = {account.path for account in coa.accounts}
        unknown = [name for name, path in sources.items() if path not in opened]
        if unknown:
            return _fail(
                "; ".join(
                    f"--source-account: the ledger opens no account {n!r}" for n in unknown
                )
            )
        documents = {COA_NAME: coa_to_json(coa), CORPUS_NAME: corpus_to_json(corpus)}
        wanted = _CONTRACTS if contract is None else (contract,)
        return _write("".join(f"{documents[name]}\n" for name in wanted), stdout)


# --- propose --------------------------------------------------------------------------

_CHECKSUM: Final = re.compile(rb"[\x21-\x7e]{1,128}")


class _Usage(Exception):
    """A usage error of section 4.2; the text names a position, never a value."""


def _handover(args: argparse.Namespace) -> list[admission.Handed]:
    """The ``FILE`` arguments with their producers and original checksums, unread.

    Raises :class:`_Usage`. Paths are compared as the raw bytes the system passed. A
    producer string is stored as text, so one that is not UTF-8 is a usage error, named
    by its position, never by its value.
    """
    raw = [os.fsencode(name) for name in args.files]
    position: dict[bytes, int] = {}
    for n, key in enumerate(raw, 1):
        if key in position:
            raise _Usage(f"FILE {n} repeats FILE {position[key]}")
        position[key] = n
    producers: dict[int, str] = {}
    for n, (name, value) in enumerate(args.producer, 1):
        target = position.get(os.fsencode(name))
        if target is None:
            raise _Usage(f"--producer {n} names no FILE argument")
        if target in producers:
            raise _Usage(f"--producer {n} repeats the file of an earlier --producer")
        if not _utf8(value):
            raise _Usage(f"--producer {n} is not UTF-8")
        producers[target] = value
    originals = _originals(position) if args.originals_from == "-" else {}
    return [
        admission.Handed(
            n, Path(os.fsdecode(key)).read_bytes(), producers.get(n), originals.get(n)
        )
        for n, key in enumerate(raw, 1)
    ]


def _utf8(text: str) -> bool:
    """Whether ``text`` is valid Unicode, so it can be stored as UTF-8. An argument that
    was not UTF-8 reaches Python as text with lone surrogates (``os.fsdecode``)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _originals(position: dict[bytes, int]) -> dict[int, str]:
    """The records of ``--originals-from -``: ``checksum``, a tab, the path, a NUL.

    Standard input is read as bytes, never as text encoded again: a path is compared
    byte for byte with the ``FILE`` argument (proposal 0005 section 4.2), and text
    cannot say which bytes it was read from. Standard input that is closed, or that
    offers no stream of bytes, is a usage error."""
    buffer = getattr(sys.stdin, "buffer", None)  # sys.stdin is None if it is closed
    try:
        data = None if buffer is None else buffer.read()
    except (OSError, ValueError):  # ValueError: the stream is closed
        data = None
    if not isinstance(data, bytes):
        raise _Usage("--originals-from -: standard input cannot be read as bytes")
    records = data.split(b"\0")
    trailing = records.pop()  # what follows the last NUL byte
    if trailing:
        raise _Usage(f"record {len(records) + 1} is not ended by a NUL byte")
    found: dict[int, str] = {}
    for n, record in enumerate(records, 1):
        checksum, tab, path = record.partition(b"\t")
        if not tab:
            raise _Usage(f"record {n} has no tab")
        if _CHECKSUM.fullmatch(checksum) is None:
            raise _Usage(
                f"record {n}: the checksum is not 1 to 128 printable ASCII characters "
                "without spaces"
            )
        target = position.get(path)
        if target is None:
            raise _Usage(f"record {n} names no FILE argument")
        if target in found:
            raise _Usage(f"record {n} repeats the file of an earlier record")
        found[target] = checksum.decode("ascii")
    return found


def _propose(args: argparse.Namespace) -> int:
    try:
        handed = _handover(args)
    except _Usage as exc:
        return _fail(str(exc))
    except OSError as exc:
        return _fail(f"a FILE cannot be read: {exc.strerror or 'an I/O error'}")
    # Loading runs the ledger's plugins; standard output is for the report, kept as
    # `export` keeps it for the contracts.
    with _stdout_kept() as stdout:
        # It loads numpy and scikit-learn: see `main`.
        from autobook.pipeline import disposition  # noqa: PLC0415

        try:
            config = configuration.load(args.config)
            # Before the store is opened, which makes or upgrades it, and before the ledger
            # loads: a rules file or a profile that is refused here leaves the store as it
            # was. `_admit` reads the rules file again, and decides by that read.
            inputs = disposition.load_inputs(config.knn)
            store = staging.open_store()
        except (
            configuration.ConfigError,
            disposition.InputError,
            staging.StoreError,
        ) as exc:
            return _fail(str(exc))
        try:
            outcomes, unbookable = _admit(store, config, inputs, handed)
        except (
            configuration.ConfigError,
            disposition.InputError,
            staging.StoreError,
            _Refused,
            admission.GateRefused,  # raised in the transaction, which rolls back
        ) as exc:
            gate = isinstance(exc, admission.GateRefused)
            return _fail(str(exc), _EXIT_GATE if gate else _EXIT_USAGE)
        except sqlite3.Error:
            return _fail("the staging store failed; nothing was recorded")
        finally:
            store.close()
        code = _report(outcomes, stdout, as_json=args.json)
        # The numbers only: nothing else lists these lines.
        missing, may_be_booked = unbookable
        if missing:
            _say(
                f"note: {missing} bank line(s) Autobook cannot book; book them by hand\n",
                sys.stderr,
            )
        if may_be_booked:
            # No review lists such a line to confirm the entry: it may be another line's.
            _say(
                f"note: {may_be_booked} bank line(s) Autobook cannot book may be in the"
                " ledger already; check before you book them by hand\n",
                sys.stderr,
            )
        return code


def _admit(
    store: staging.Store,
    config: configuration.Config,
    inputs: disposition.Inputs,
    handed: list[admission.Handed],
) -> tuple[list[admission.Outcome], tuple[int, int]]:
    """Make the skipped rows pending again, admit the files and propose for the pending
    rows, in the one transaction of the call (decision D4, until the writer lock of #38):
    begun before the first staging read, committed once at the end. Whatever raises inside,
    the ledger that does not load included, leaves the store as it was. Returns what
    admission decided and :func:`~autobook.staging.out_of_scope_count`."""
    from autobook.pipeline import disposition  # noqa: PLC0415 - see `main`

    with store.transaction():
        # Under the lock, which `rules accept` holds from before its append until its
        # records are committed or the block is taken back: what was read before the lock
        # may hold a rule that was never accepted, or lack one accepted since (#361). First,
        # so that a refused rules file is told before the ledger's plugins run.
        inputs = disposition.reload_rules(inputs, config.knn)
        # Before the ledger is loaded and any row is read: a store of another owned
        # file is refused, and an unbound one is bound if the call commits.
        store.bind_owned_file(config.owned)
        coa, corpus, reading = _read_ledger(
            config.main, [source.account for source in config.sources]
        )
        existing = functools.partial(_existing, reading)
        # `s` means "not now". Before admission, which asks what these rows match too.
        store.return_skipped()
        claims_before = functools.partial(
            disposition.claims_before,
            store=store,
            config=config,
            coa=coa,
            corpus=corpus,
            inputs=inputs,
            existing=existing,
        )
        passed_over = functools.partial(
            disposition.passed_over, store=store, coa=coa, inputs=inputs
        )
        books = admission.Books(coa, existing, claims_before, passed_over)
        outcomes = admission.admit_statements(store, config, books, handed)
        # Every pending row, this call's or an earlier one's, on the same load.
        classified = disposition.disposition_rows(
            store.open_proposals(),
            store,
            config=config,
            coa=coa,
            corpus=corpus,
            inputs=inputs,
            existing=existing,
        )
        for proposal_id, columns in classified.items():
            store.classify_row(proposal_id, columns)
        unbookable = staging.out_of_scope_count(store)
    return outcomes, unbookable


def _report(
    outcomes: list[admission.Outcome], stdout: BinaryIO | None, *, as_json: bool
) -> int:
    """Say what admission decided for each file, and return the exit code."""
    for outcome in outcomes:
        if outcome.status == "rejected":
            shown = f"{outcome.reason} ({outcome.detail})" if outcome.detail else outcome.reason
            _say(f"error: file {outcome.position}: rejected: {shown}\n", sys.stderr)
    if as_json:
        report = json.dumps([_describe(o) for o in outcomes], ensure_ascii=True) + "\n"
    else:
        report = "".join(
            f"file {o.position}: {o.status}\n" for o in outcomes if o.status != "rejected"
        )
    if report:
        # The decisions are committed: a report that cannot be written is said on
        # standard error, and the exit code still tells what admission did.
        _write(report, stdout)
    return _EXIT_REJECTED if any(o.status == "rejected" for o in outcomes) else 0


# --- review-file ----------------------------------------------------------------------


def _review_file(args: argparse.Namespace) -> int:
    try:
        store = staging.open_store()
    except staging.StoreError as exc:
        return _fail(str(exc))
    # Written as `export` writes its contracts, so a closed or redirected standard
    # output behaves the same.
    with _stdout_kept() as stdout:
        try:
            text = _reviewed(store, args.config)
        except (configuration.ConfigError, _Refused, staging.StoreError) as exc:
            return _fail(str(exc))
        except sqlite3.Error:
            return _fail("the staging store failed; nothing was recorded")
        except (TypeError, ValueError) as exc:
            # The exception's words may quote the row, so they are not passed on; the
            # renderer's refusal of a staged row names its proposal ID only, and that of a
            # file too large to read back names no row.
            shown = (review_file.UnshowableRowError, review_file.ReviewTooLargeError)
            refusal = exc if isinstance(exc, shown) else review_file.UnshowableRowError(None)
            return _fail(str(refusal))
        finally:
            store.close()
        if text is None:
            _say("nothing to review: no pending rows\n", sys.stderr)
            return _EXIT_NOTHING
        # The review is committed. One whose file cannot be written is never used.
        return _write(text, stdout)


def _reviewed(store: staging.Store, config_path: Path | None) -> str | None:
    """The review file of the pending queue, its review recorded, or None where no row is
    pending. Writes nothing but the review record."""
    # `propose`'s stopgap until the writer lock of #38: BEGIN IMMEDIATE before the first
    # staging read, one commit at the end.
    with store.transaction():
        # With no pending row there is nothing to read the configuration or ledger for.
        if not staging.pending_queue(store):
            return None
        config = configuration.load(config_path)
        store.check_owned_file(config.owned)  # never binds: only `propose` does
        sources = [source.account for source in config.sources]
        coa, _, reading = _read_ledger(config.main, sources)
        books = review_file.Books(
            coa,
            functools.partial(_existing, reading),
            {":".join(s.account): s.currencies for s in config.sources},
        )
        return review_file.review_pending(store, books)


# --- decide ---------------------------------------------------------------------------


def _decide(args: argparse.Namespace) -> int:
    # The first step, before the configuration, the ledger and staging (proposal 0005
    # section 12): for a file that is refused, none of them is opened.
    try:
        handed = handback.check(args.review_file)
    except handback.RefusedError as exc:
        return _fail(str(exc), _EXIT_REVIEW_FILE)
    except handback.NothingHandedBackError as exc:  # a usage error
        return _fail(f"cannot read the review file: {exc.strerror or 'an I/O error'}")
    with handed:
        return _decide_handed(args, handed)


def _decide_handed(  # noqa: PLR0911 - one per refusal
    args: argparse.Namespace, handed: handback.HandedBack
) -> int:
    try:
        config = configuration.load(args.config)
    except configuration.ConfigError as exc:
        return _fail(str(exc))
    # Loading runs the ledger's plugins; `decide` writes nothing to standard output.
    with _stdout_kept():
        try:
            coa, _, reading = _read_ledger(
                config.main, [source.account for source in config.sources]
            )
        except _Refused as exc:
            return _fail(str(exc))
        try:
            # The second step, no longer than the parser needs to refuse the file.
            data = handback.read(handed, review_parser.MAX_FILE_BYTES + 1)
        except handback.RefusedError as exc:
            return _fail(str(exc), _EXIT_REVIEW_FILE)
        try:
            existing = functools.partial(_existing, reading)
            notices = _decided(data, coa, config, existing, check=args.check)
        except _Refused as exc:
            return _fail(str(exc))
        except review_parser.StaleReviewError as exc:
            return _fail(str(exc), _EXIT_GATE)
        except review_parser.ReviewFileError as exc:
            return _fail(str(exc), _EXIT_REVIEW_FILE)
        except staging.StoreError as exc:
            return _fail(str(exc))
        except sqlite3.Error:
            return _fail("the staging store failed; nothing was recorded")
        except (TypeError, ValueError, KeyError):
            # The exception's words may quote a row, so they are not passed on.
            return _fail(
                "staging holds a row or a review that cannot be read; nothing was recorded"
            )
    for notice in notices:
        _say(f"note: {notice}\n", sys.stderr)
    return 0


def _decided(
    data: bytes,
    coa: CoaContract,
    config: configuration.Config,
    existing: Callable[[ExistingRequest], ExistingContract],
    *,
    check: bool,
) -> list[str]:
    """Record the decisions of the saved file ``data``, in the store of the configured
    owned file; what to tell the user."""
    # The file's framing and header first, so that staging is not even opened for a file
    # refused on them.
    review_parser.read_review_id(data)
    # Staging as it is, never created or upgraded: a refusal and `--check` leave it
    # byte-identical. A store with no review (none, empty, or version 1) has none to name.
    store = staging.open_current()
    if store is None:
        raise review_parser.StaleReviewError("the header names no recorded review", 1)
    try:
        # `propose`'s stopgap until the writer lock of #38: BEGIN IMMEDIATE before the
        # first staging read, one commit at the end.
        with store.transaction():
            store.check_owned_file(config.owned)  # never binds: only `propose` does
            configured = {":".join(s.account): s.currencies for s in config.sources}
            return decide.decide(store, data, coa, configured, existing, check=check)
    finally:
        store.close()


# --- rules accept ---------------------------------------------------------------------


def _rules_accept(args: argparse.Namespace) -> int:  # noqa: PLR0911 - one per refusal
    # The first step, as `decide`'s: a file that is refused opens nothing else.
    try:
        with handback.check(args.candidate_file) as handed:
            data = handback.read(handed, review_parser.MAX_FILE_BYTES + 1)
    except handback.RefusedError as exc:
        return _fail(
            f"the candidate file is refused: {exc.reason}; nothing was recorded",
            _EXIT_REVIEW_FILE,
        )
    except handback.NothingHandedBackError as exc:  # a usage error
        return _fail(f"cannot read the candidate file: {exc.strerror or 'an I/O error'}")
    # They load numpy and scikit-learn: see `main`.
    from autobook.pipeline import rule_accept, rule_candidates, rules  # noqa: PLC0415

    try:
        saved = rule_candidates.parse(data)
        try:
            text = args.coa.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _fail(f"cannot read the coa: {type(exc).__name__}")
        path = rules.default_path() if args.rules is None else args.rules
        notes = rule_accept.accept(
            saved, coa=coa_from_json(text), rules_path=path, check=args.check
        )
    except rule_accept.Interrupted as exc:  # what got in was taken back, as for Ctrl-C
        return _fail("interrupted", _EXIT_SIGNALLED[exc.signum])
    except rule_candidates.CandidateFileError as exc:
        return _fail(str(exc), _EXIT_REVIEW_FILE)  # a line number and a fixed reason
    except ContractError:  # its words quote the value it refuses
        return _fail("the coa file is not a valid `coa` contract")
    except (rule_accept.RulesFileError, staging.StoreError) as exc:
        return _fail(str(exc))
    except sqlite3.Error:
        return _fail("the staging store failed; nothing was recorded")
    except (TypeError, ValueError, KeyError):
        # As `decide`'s: the exception's words may quote a token, an account or a rule ID,
        # so they are not passed on.
        return _fail("a record or a rule cannot be read; nothing was recorded")
    for note in notes:  # each names a mined rule's ID, which shows a hash only
        _say(f"note: {note}\n", sys.stderr)
    return 0


# --- shared ---------------------------------------------------------------------------


def _describe(outcome: admission.Outcome) -> dict[str, object]:
    return {
        "position": outcome.position,
        "checksum": outcome.checksum,
        "status": outcome.status,
        "reason": outcome.reason,
    }


def _say(text: str, stream: TextIO | None) -> None:
    with contextlib.suppress(AttributeError, OSError, ValueError):
        if stream is not None:
            stream.write(text)
            stream.flush()


@contextlib.contextmanager
def _sys_stdout_aside() -> Iterator[None]:
    """Point ``sys.stdout`` at ``sys.stderr``, or at os.devnull if there is none.

    For what a plugin writes through ``sys.stdout`` while the ledger loads. Python
    starts with ``sys.stderr`` None if standard error is closed (``2>&-``): a None
    ``sys.stdout`` would fail a plugin's ``sys.stdout.write``, and with it the load of
    a ledger that loads with standard error open. The stream on os.devnull is closed
    after the load.
    """
    if sys.stderr is not None:
        with contextlib.redirect_stdout(sys.stderr):
            yield
    else:
        # Encodes whatever it is given, as Python's sys.stderr does.
        with (
            open(os.devnull, "w", encoding="utf-8", errors="backslashreplace") as devnull,
            contextlib.redirect_stdout(devnull),
        ):
            yield


def _interrupted(exc: BaseException) -> bool:
    """Whether ``exc`` is Ctrl-C: a KeyboardInterrupt, or a group with one in it.

    A plugin that runs tasks in a group can pass Ctrl-C on in an exception group, which
    can be in another; Beancount passes on a group with more than Exceptions in it, as
    it does SystemExit.
    """
    if isinstance(exc, BaseExceptionGroup):
        return exc.subgroup(KeyboardInterrupt) is not None
    return isinstance(exc, KeyboardInterrupt)


def _not_a_file(exc: BaseException) -> bool:
    """Whether ``exc`` is the reader's refusal of a ``--ledger`` that is not a file.

    The reader checks the path before it loads anything, and raises
    ``FileNotFoundError`` from the check (``reader._absolute``). A plugin, which runs
    while the ledger loads, can raise one too, with any words; so it is told apart by
    where it was raised, not by its class or its message.
    """
    raised = exc.__traceback__
    if not isinstance(exc, FileNotFoundError) or raised is None:
        return False
    while raised.tb_next is not None:
        raised = raised.tb_next
    return raised.tb_frame.f_code is reader._absolute.__code__


def _load_errors(errors: Sequence[str]) -> str:
    shown = "\n".join(_without_frames(error) for error in errors)
    return f"the ledger has {len(errors)} load error(s):\n{shown}"


def _without_frames(error: str) -> str:
    """``error``, with the stack frames of a Python traceback in it left out.

    Beancount reports a plugin that raises while it runs, or that cannot be imported,
    as a load error whose message is the whole traceback (its ``run_transformations``).
    Kept are the words before the traceback (the reader's ``file:line:`` and
    Beancount's) and every exception in it, as Python prints them: each line of a
    message and its notes, a syntax error's location (``File "…", line N``, the
    source line and the caret), the lines that chain one exception to the next, and
    an exception group's sub-exceptions with the lines that set them apart. Left out
    are the traceback headers and the frames under each: from the line after a
    header, the lines indented at least as far as that one (``File "…", line …, in
    …``, its source and markers, ``[Previous line repeated …]``), an exception
    group's ``|`` margin counted as indent, up to a syntax error's location.
    """
    headers = list(_TRACEBACK.finditer(error))
    if not headers:
        return error
    nested = {header.start() for header in headers[1:]}  # where their lines start
    kept: list[str] = []
    frames: int | None = None  # the indent of the frames being left out
    after_header = True
    start = headers[0].end()
    for line in error[start:].split("\n"):
        at, start = start, start + len(line) + 1
        text = line.lstrip(" |")
        indent = len(line) - len(text)
        if after_header:
            frames, after_header = indent, False
        # A syntax error's location is as deep as the frames above it, and ends them.
        location = indent == frames and _LOCATION.fullmatch(text.rstrip())
        if frames is not None and indent >= frames and not location:
            continue
        frames = None
        if at in nested:
            after_header = True
        elif text.strip():
            kept.append(line.rstrip())
    first, *rest = kept or [""]
    before = error[: headers[0].start("header")].rstrip()
    shown = " ".join(part for part in (before, first.lstrip(" |")) if part)
    if rest:
        shown += "\n" + textwrap.indent(textwrap.dedent("\n".join(rest)), "  ")
    return shown


@contextlib.contextmanager
def _stdout_kept() -> Iterator[BinaryIO | None]:
    """Keep standard output for the output asked for (the contracts, ``propose``'s report
    or the review file); what else is written to it goes to stderr.

    Descriptor 1 is pointed at standard error, and left there for the rest of the
    process: whatever reaches it from now on, written while the ledger loads or as
    the process ends (through ``sys.__stdout__``, a writer a plugin keeps on the
    descriptor, an exit handler, C's stdio), goes to standard error. Putting it back
    would let through what is written out after that. If standard error is closed
    (``2>&-``, as cron or a supervisor can start a command), descriptor 1 is pointed
    at :data:`os.devnull` instead. If descriptor 1 itself is closed (``>&-``), it is opened
    first (:func:`_open_descriptor_1`) and then pointed there like any other.

    Yields where that output goes instead. If ``sys.stdout`` writes to descriptor 1, as
    in the installed command, it is a copy of the descriptor taken before, at 3 or
    above. If the caller has pointed ``sys.stdout`` elsewhere (a test does), it is
    ``None``, and the output goes to ``sys.stdout``. A caller that goes on after the
    command has returned puts descriptor 1 back itself.
    """
    _flush(sys.stdout, sys.__stdout__)  # what was written before still goes out
    kept: BinaryIO | None
    try:
        _open_descriptor_1()
        # Not at the lowest free descriptor, as os.dup takes it: with standard error
        # closed that is 2, which descriptor 1 would then be pointed at. Like os.dup's,
        # the copy is not inherited by a program a plugin starts.
        copy = fcntl.fcntl(1, fcntl.F_DUPFD_CLOEXEC, 3)
        kept = open(copy, "wb", buffering=0)  # noqa: SIM115 - closed below
    except OSError:
        kept = None  # no free descriptor, or 1 is a directory: it stays where it is
    try:
        if kept is not None:
            _descriptor_1_aside()
        yield kept if _on_descriptor_1(sys.stdout) else None
    finally:
        _flush(sys.__stdout__)  # what a plugin left in its buffer, aside with the rest
        if kept is not None:
            kept.close()


def _open_descriptor_1() -> None:
    """Open descriptor 1 if it is closed, so that no file opened later takes its place: a
    library an import leaves open, or a plugin's own file, which would get what the plugin
    writes to standard output, or refuse it and so fail the load.

    It is opened on :data:`os.devnull` for reading only: the output asked for still cannot
    be written, and that is still reported.
    """
    try:
        fcntl.fcntl(1, fcntl.F_GETFD)
    except OSError:  # EBADF: closed
        # At the lowest free descriptor: 1 itself, or 0 if standard input is closed too.
        devnull = os.open(os.devnull, os.O_RDONLY)
        if devnull != 1:
            os.dup2(devnull, 1)
            os.close(devnull)


def _descriptor_1_aside() -> None:
    """Point descriptor 1 at standard error, or at os.devnull if that is closed."""
    try:
        fcntl.fcntl(2, fcntl.F_GETFD)
    except OSError:  # EBADF: closed
        # Opened at the lowest free descriptor, often 2 itself, and closed again after.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 1)
        os.close(devnull)
    else:
        os.dup2(2, 1)


def _on_descriptor_1(stream: TextIO | None) -> bool:
    if stream is None:  # Python started with standard output closed
        return False
    try:
        return stream.fileno() == 1
    except (OSError, ValueError):  # in memory (io.UnsupportedOperation), or closed
        return False


def _flush(*streams: TextIO | None) -> None:
    for stream in streams:
        if stream is not None:
            # OSError: the stream's file is gone; ValueError: the stream is closed.
            with contextlib.suppress(OSError, ValueError):
                stream.flush()


def _write(text: str, kept: BinaryIO | None) -> int:
    """Write ``text`` to ``kept`` (:func:`_stdout_kept`), or else to ``sys.stdout``."""
    try:
        # JSON is UTF-8 whatever the locale says, and the contracts keep non-ASCII
        # text. The bytes go under the stream's text layer, which stays as its owner
        # set it up (its encoding, its error handler).
        data = text.encode("utf-8")
        if kept is not None:
            _write_all(kept, data)
            return 0
        sys.stdout.flush()  # what was written to it before goes first
        binary = getattr(sys.stdout, "buffer", None)
        if binary is None:  # a stream of text only, such as io.StringIO
            sys.stdout.write(text)
            sys.stdout.flush()
        else:
            _write_all(binary, data)
            binary.flush()
    except (AttributeError, OSError, ValueError) as exc:
        # AttributeError: started with standard output closed, sys.stdout is None.
        # ValueError: the stream is closed, or the text does not encode (UnicodeError).
        # Close the stream, or Python tries the buffered rest again as it exits
        # and reports that over the exit code.
        if kept is None:
            with contextlib.suppress(AttributeError, OSError, ValueError):
                sys.stdout.close()
        return _fail(f"cannot write to standard output: {exc}")
    return 0


def _write_all(stream: BinaryIO, data: bytes) -> None:
    """Write all of ``data``, which a raw stream may take a part at a time.

    The copy of descriptor 1 is one, and ``sys.stdout.buffer`` is one under
    ``python -u`` or ``PYTHONUNBUFFERED``.
    """
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if not written:  # None: the stream would block
            raise BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))
        view = view[written:]


def main(argv: Sequence[str] | None = None) -> int:  # noqa: PLR0911 - one per command
    """Run the command line and return the exit code.

    0 on success, 1 when ``review-file`` finds no pending row, 2 on a usage,
    configuration, staging or ledger-load failure (for ``trial backtest`` and ``trial
    mine``, a refusal, with no ``--out`` written; for ``rules accept``, also a rules file
    that cannot be added to or that changed, and a store another run holds), 3 when
    ``propose`` is refused for a changed periodless setting or ``decide`` for a review
    file that is not of a current review, 5 when ``decide`` or ``rules accept`` cannot
    take its file (it does not parse, is not private, or a line of it is refused), 7 when
    ``propose`` rejected a statement, 130 when interrupted (Ctrl-C, :func:`_interrupted`),
    and 143 and 129 when SIGTERM or SIGHUP stops ``rules accept`` while its write is in
    flight. ``decide`` exits 2, too, where it would record a correction against a rule in a
    store older than version 4, which cannot count it.
    Arguments argparse refuses raise ``SystemExit(2)``. For ``export``, ``propose``,
    ``review-file`` and ``decide``, descriptor 1 is left pointing at standard error, or at
    os.devnull if that is closed (:func:`_stdout_kept`); ``trial`` and ``rules`` write no
    standard output.
    """
    try:
        # The trial tooling, the rule engine and the classification of `propose` load numpy
        # and scikit-learn. With standard error closed (`2>&-`) that import leaves a
        # library open at descriptor 2, which `_stdout_kept` would take for standard
        # error: so none of them is imported here. `propose` imports its own once
        # `_stdout_kept` has been entered.
        words = sys.argv[1:] if argv is None else list(argv)
        args = _parser(trial_options=words[:1] == ["trial"]).parse_args(argv)
        if args.command == "propose":
            return _propose(args)
        if args.command == "review-file":
            return _review_file(args)
        if args.command == "decide":
            return _decide(args)
        if args.command == "rules":
            return _rules_accept(args)
        if args.command == "trial":
            from autobook.pipeline import trial  # noqa: PLC0415 - see above

            return trial.run(args)
        return _export(args.ledger, args.source_account, args.contract)
    except (KeyboardInterrupt, BaseExceptionGroup) as exc:
        if not _interrupted(exc):
            raise
        return _fail("interrupted", _EXIT_INTERRUPTED)
