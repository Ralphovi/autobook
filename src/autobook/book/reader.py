"""The reader: loads the ledger and emits the ``coa``, ``corpus`` and ``existing`` contracts.

Building block: the reader of ch.5 section 5.3. Design: proposal 0005 sections 4.4
(the contracts), 8.2 (what an existing entry is), 10.1 (the root-name options) and 16
(build order B0, where the reader starts as a spike).

It only reads. Two properties of Beancount's loader matter for that:

* ``beancount.loader.load_file`` keeps a **pickle cache** beside the main file: it
  unpickles ``.<name>.picklecache`` if one is there and writes one after a slow
  load (or, with ``BEANCOUNT_DISABLE_LOAD_CACHE`` set, deletes it). The reader would
  then write into the user's ledger directory and execute whatever a pickle there
  holds. It calls the uncached loader, ``beancount.loader._load``, instead; that is
  a private name, so the dependency is held below Beancount 4 and a test checks that
  no cache is read, written or removed.
* Before the load, the reader reads every file the load will parse, once,
  resolving includes as Beancount does, and the load then parses those bytes, not
  the files again: the checks below and the hashes in :class:`Reading` cover
  exactly what was loaded. A file that appears or changes in between refuses the
  load. The reader refuses (:class:`RefusedLedgerError`) a ledger that names:

  - an encrypted file (``.gpg``, or ``.asc`` holding a PGP message), as the main
    file or an include. Beancount decrypts it by running ``gpg``, and Autobook
    starts no other program (AGENTS.md). Decryption during the load is refused
    too (:class:`EncryptedLedgerError`);
  - something other than a regular file, such as a FIFO an include pattern
    matches, which would block the load, or a device node. It is refused from a
    ``stat`` before it is opened (opening a device can itself have effects); the
    check on the opened descriptor stays the authoritative one;
  - a file reached under two names, such as a symlink or hard link to an included
    file that an include pattern also matches, whose entries would be counted
    twice. The refusal names both paths. When either name no longer holds that
    file by the time the two are compared, a save moved the tree, and the load is
    retaken as for any other save;
  - ``insert_pythonpath`` in an included file. Beancount puts that file's
    directory first on the import path before it imports the ledger's plugins, so
    an included directory could supply the code of a plugin the main file names;
  - ``insert_pythonpath`` in a main file named through a symlink, when the
    directory it is named in is not the directory that really holds it (a symlinked
    *directory* that resolves to the real one is fine). Beancount puts the main
    path's directory as named first on the import path, so a plugin could be
    supplied from a shared directory that only holds the link.

  To do this the reader swaps Beancount's functions, and ``glob.glob``, for
  the length of a load or of its parse, so loads run one at a time.
* The load runs under a fixed ``Decimal`` context (28 digits, round half even,
  as Beancount expects), not the caller's: Beancount divides a total price or
  cost into a per-unit number while loading.
* Loading runs the plugins the main file names. They are the user's own
  configuration of their ledger, in this process; the reader adds none.
* The main file is loaded by its absolute path, not with symlinks resolved, as
  Beancount's own loader does: relative includes are found from the directory the
  user named, not from wherever a symlink points. (Hence the refusal of
  ``insert_pythonpath`` above.)
* A reading's ``repr`` shows no contract: the chart of accounts and the corpus
  memos stay out of log lines and tracebacks.

Diagnostics are Beancount's own, with paths and amounts: they are for the user,
and a caller decides where they go.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import decimal
import errno
import glob
import hashlib
import io
import os
import stat
import threading
from collections import Counter
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from beancount import loader
from beancount.core import account, data
from beancount.core.amount import Amount
from beancount.core.position import Cost
from beancount.parser import parser
from beancount.utils import encryption

from autobook.book import identity
from autobook.contracts import (
    _SHA256,
    _SUM_CONTEXT,
    PROPOSAL_ID,
    BalanceQuery,
    BalanceResult,
    Bookmark,
    BookmarkFault,
    Candidate,
    CoaAccount,
    CoaContract,
    CorpusContract,
    CorpusRow,
    ExistingAmount,
    ExistingContract,
    ExistingCost,
    ExistingEntry,
    ExistingFile,
    ExistingId,
    ExistingPosting,
    ExistingRequest,
    ExistingRootNames,
    ExistingSearch,
    InTransit,
    InvalidBookmark,
    NetMovement,
    Root,
    ScreenResult,
    SearchResult,
    SettlementResult,
    SettlementWindow,
    decimal_cents,
    exact_sum,
    is_identity,
    occurrences,
)

__all__ = [
    "EncryptedLedgerError",
    "LedgerLoadError",
    "LoadedFile",
    "Reading",
    "RefusedLedgerError",
    "RootNames",
    "load",
    "owned_file_problems",
    "read",
    "root_names_of",
]

# Beancount's account separator. It is fixed by the language, not a preference.
SEPARATOR: Final = ":"

# The option that names each root category, in the order of ``contracts.ROOTS``.
_ROOT_OPTIONS: Final[tuple[tuple[Root, str], ...]] = (
    ("assets", "name_assets"),
    ("liabilities", "name_liabilities"),
    ("equity", "name_equity"),
    ("income", "name_income"),
    ("expenses", "name_expenses"),
)

# The type of the custom directive that is a bookmark (proposal 0005 section 11.3).
_BOOKMARK: Final = "autobook-reconciled"

# Only a confirmed transaction is history to learn from: "!" marks one the user has
# not confirmed, and the loader's own transactions (padding "P", summarisation "S",
# transfers "T", conversions "C", unrealised gains "U") were never booked by anyone.
_CONFIRMED: Final = "*"


class LedgerLoadError(Exception):
    """The ledger loaded with errors, so the contracts would be incomplete.

    Beancount drops an entry it cannot load and carries on, so a ``coa``,
    ``corpus`` or ``existing`` built from a load with errors silently lacks whatever
    was dropped.
    """


class RefusedLedgerError(Exception):
    """The reader will not load this ledger at all (module docstring)."""


class _SnapshotMoved(Exception):
    """The ledger's files changed under the snapshot or the load; retake it.

    The load asked for a file the snapshot does not hold, or the snapshot found two
    names for one file number when one of them no longer holds that file.
    """


class EncryptedLedgerError(RefusedLedgerError):
    """The ledger names an encrypted file, which only ``gpg`` could read."""


@dataclass(frozen=True)
class RootNames:
    """What a file names the five root categories (its ``name_*`` options)."""

    assets: str
    liabilities: str
    equity: str
    income: str
    expenses: str

    @classmethod
    def from_options(cls, options: dict[str, Any]) -> RootNames:
        return cls(
            assets=options["name_assets"],
            liabilities=options["name_liabilities"],
            equity=options["name_equity"],
            income=options["name_income"],
            expenses=options["name_expenses"],
        )

    def root_of(self, account: str) -> Root:
        """The root category of an account the ledger loaded."""
        first = account.split(SEPARATOR, 1)[0]
        for root, _ in _ROOT_OPTIONS:
            if getattr(self, root) == first:
                return root
        # read() reports such an account as an error before building the coa.
        raise ValueError(f"{account!r} is under no root this ledger names")


@dataclass(frozen=True)
class LoadedFile:
    path: Path
    sha256: str


@dataclass(frozen=True)
class Reading:
    """One load of the ledger.

    ``errors`` is every error the load reported, as ``file:line: message``.
    :meth:`coa`, :meth:`corpus` and :meth:`existing` refuse while there is one,
    because Beancount drops an entry it cannot load: a contract built anyway would
    be silently incomplete. ``root_names`` and ``files`` stay readable, since they
    are what a caller needs to explain the errors.
    """

    main: Path
    root_names: RootNames
    files: tuple[LoadedFile, ...]
    errors: tuple[str, ...]
    # Built only from a clean load: entries Beancount reported errors for may not
    # satisfy the contracts at all (an account closed before it opens).
    _coa: CoaContract | None = field(repr=False)
    _corpus: CorpusContract | None = field(repr=False)
    # The files that were loaded, by normalised absolute path.
    _loaded: dict[str, _Read] = field(default_factory=dict, repr=False, compare=False)
    # The loaded entries, for ``existing``; like ``coa``, only from a clean load.
    _entries: tuple[data.Directive, ...] | None = field(default=None, repr=False, compare=False)
    # The configured statement accounts, joined: only these can have a bookmark.
    _sources: frozenset[str] = field(default=frozenset(), repr=False, compare=False)

    def coa(self) -> CoaContract:
        if self.errors or self._coa is None:
            raise self._load_error()
        return self._coa

    def corpus(self) -> CorpusContract:
        if self.errors or self._corpus is None:
            raise self._load_error()
        return self._corpus

    def existing(self, request: ExistingRequest) -> ExistingContract:
        """What this load already holds that ``request`` asks about.

        Built from the loaded entries, never by reading a file again. A net
        movement is summed exactly, whatever the caller's decimal context. Which
        commodities are securities, for the trade-evidence flag, is what this load
        declares (:func:`_securities`). The bookmarks, and what the load holds of
        each one's reconciled period, do not depend on the request, and no search or
        screen is narrowed by them: that is the pipeline's step.

        The request fails rather than be answered without an entry it must hold
        (ch.5 section 5.1): a net movement it sums that needs more than 100 digits
        raises ``decimal.Inexact`` or ``decimal.Rounded``, and an entry it carries
        that has an unbooked cost raises ``TypeError``.
        """
        if self.errors or self._entries is None:
            raise self._load_error()
        rows = _existing_rows(self._entries)
        counts = Counter(row.autobook_id for row in rows if row.autobook_id is not None)
        roots = self.root_names
        rules = _TradeRules.of(request, _securities(self._entries))
        bookmarks, invalid = _bookmarks(self._entries, self.coa(), self._sources)
        ids = tuple(
            ExistingId(
                autobook_id=row.autobook_id,
                file=_meta_file(row.entry),
                line=_meta_line(row.entry),
                count=counts[row.autobook_id],
                # Before the hash, so an unbooked cost is refused with the reader's
                # reason (_candidate).
                entry=_existing_entry(row.entry),
                content_hash=identity.content_hash(row.entry),
            )
            for row in rows
            if row.autobook_id is not None
        )
        return ExistingContract(
            root_names=ExistingRootNames(
                assets=roots.assets,
                liabilities=roots.liabilities,
                equity=roots.equity,
                income=roots.income,
                expenses=roots.expenses,
            ),
            files=tuple(ExistingFile(path=str(f.path), sha256=f.sha256) for f in self.files),
            errors=self.errors,
            ids=ids,
            candidates=tuple(
                SearchResult(search=search, candidates=tuple(_candidates(rows, search, rules)))
                for search in request.searches
            ),
            screen=tuple(
                ScreenResult(window=window, occurrences=occurrences(ids, window))
                for window in request.screen_windows
            ),
            settlement=tuple(
                SettlementResult(window=window, entries=tuple(_settlement(rows, window, rules)))
                for window in request.settlement_windows
            ),
            bookmarks=_with_loaded(bookmarks, self._entries, rows),
            invalid_bookmarks=invalid,
            balances=_balances(self._entries, request.balance_queries),
        )

    def _load_error(self) -> LedgerLoadError:
        shown = "\n".join(self.errors)
        return LedgerLoadError(f"the ledger has {len(self.errors)} load error(s):\n{shown}")


def read(main: Path, source_accounts: Collection[tuple[str, ...]]) -> Reading:
    """Load the ledger whose main file is ``main`` and build its contracts.

    ``source_accounts`` are the configured source accounts, as component tuples;
    they decide which transactions are corpus rows, and which accounts can have a
    bookmark. Raises
    :class:`RefusedLedgerError` for a ledger the reader will not load.
    """
    main = _absolute(main)
    entries, load_errors, options, snapshot = _load(main)
    root_names = RootNames.from_options(options)
    errors = [_describe(error) for error in load_errors]
    errors.extend(_root_problems(entries, root_names))
    sources = {SEPARATOR.join(account) for account in source_accounts}
    clean = not errors
    return Reading(
        main=main,
        root_names=root_names,
        files=tuple(
            LoadedFile(
                path=Path(name), sha256=hashlib.sha256(snapshot[name].content).hexdigest()
            )
            for name in options["include"]
        ),
        errors=tuple(errors),
        _coa=_coa(entries, root_names) if clean else None,
        _corpus=CorpusContract(rows=tuple(_corpus_rows(entries, sources, _securities(entries))))
        if clean
        else None,
        _loaded=snapshot,
        _entries=tuple(entries) if clean else None,
        _sources=frozenset(sources),
    )


def load(main: Path) -> tuple[list[data.Directive], list[Any], dict[str, Any]]:
    """Beancount's load of the ledger, without its pickle cache (module docstring).

    Returns the loaded entries, the load's errors and the options. Only the ledger
    package and its tests use Beancount's objects; everything else gets contracts.
    Raises :class:`RefusedLedgerError` for a ledger the reader will not load.
    """
    entries, errors, options, _ = _load(_absolute(main))
    return entries, errors, options


# Beancount's loader is module state the reader swaps parts of while it loads, so
# one load runs at a time.
_LOADING: Final = threading.Lock()


# The Decimal context Beancount is written for, whatever the caller's is. Beancount
# divides while it loads (a total price or cost becomes a per-unit number), so a
# caller's context would change the loaded numbers, and with them content hashes.
# Every setting is given: decimal.Context takes any it is not given from the
# process's mutable DefaultContext. These are Python's standard defaults.
_LOAD_CONTEXT: Final = decimal.Context(
    prec=28,
    rounding=decimal.ROUND_HALF_EVEN,
    Emin=-999999,
    Emax=999999,
    capitals=1,
    clamp=0,
    flags=[],
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
)


# How often a load is retaken when the files change under it (proposal 0005,
# section 8: up to three times, then exit 4).
_ATTEMPTS: Final = 3


def _load(
    main: Path,
) -> tuple[list[data.Directive], list[Any], dict[str, Any], _Snapshot]:
    path = str(main)
    with _LOADING, decimal.localcontext(_LOAD_CONTEXT):
        for _ in range(_ATTEMPTS):
            # A refusal of the ledger itself (an encrypted file, say) is final.
            try:
                snapshot = _snapshot(path)
                with _from_snapshot(snapshot):
                    entries, errors, options = loader._load([(path, True)], None, None, None)
            except _SnapshotMoved:
                continue
            # A save while loading, or between reading two files, would leave a
            # reading of bytes that are no longer, or never were together, the
            # ledger. Walking the includes again also finds a file an include
            # pattern matches that appeared after Beancount expanded the pattern.
            try:
                unchanged = (
                    set(options["include"]) == set(snapshot) and _snapshot(path) == snapshot
                )
            except (RefusedLedgerError, _SnapshotMoved):
                unchanged = False
            if unchanged:
                return entries, list(errors), options, snapshot
    raise RefusedLedgerError(
        f"the files under {path} changed while it was loading, {_ATTEMPTS} times"
    )


@dataclass(frozen=True)
class _Read:
    """One file as the snapshot read it."""

    content: bytes
    # (st_dev, st_ino) of the file that was opened, so a later check can tell
    # whether a path still names it.
    identity: tuple[int, int]
    # The path with symlinks resolved, when it was read: the directory entry the
    # ledger reaches the file through.
    realpath: str


class _Snapshot(dict[str, "_Read"]):
    """The files one load parses, by normalised path, and how its includes expanded."""

    def __init__(self) -> None:
        super().__init__()
        # Each include pattern, joined to its file's directory, and what it matched.
        self.globs: dict[str, list[str]] = {}

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, _Snapshot)
            and dict.__eq__(self, other)
            and self.globs == other.globs
        )

    __hash__ = None


def _snapshot(main: str) -> _Snapshot:
    """The bytes of every file the load will parse, refusing as the module says.

    Each file is read once. Includes are resolved as Beancount's loader resolves
    them: each pattern is a glob, relative to the directory of the file that names
    it. An include that matches nothing is left for the load to report.
    """
    snapshot = _Snapshot()
    # The name each file was first read under, by (st_dev, st_ino): a second name for
    # one inode would be parsed and counted twice.
    names: dict[tuple[int, int], str] = {}
    pending = [main]
    while pending:
        filename = os.path.normpath(pending.pop(0))
        if filename in snapshot or not os.path.lexists(filename):
            continue
        read = _read_regular(filename)
        first = names.setdefault(read.identity, filename)
        if first != filename:
            if not (_names(first, read.identity) and _names(filename, read.identity)):
                # A save since the reads moved the tree, it is not one file twice:
                # the first name's file was replaced and its freed number given to
                # the second (ext4 and xfs reuse them), or the second name now holds
                # a file of its own.
                raise _SnapshotMoved(filename)
            raise RefusedLedgerError(f"{filename} and {first} are the same file; name it once")
        content = read.content
        if _is_encrypted(filename, content):
            raise EncryptedLedgerError(
                f"{filename} is encrypted; Autobook does not run gpg to read it"
            )
        snapshot[filename] = read
        _, _, options = _PARSE_FILE(io.BytesIO(content), report_filename=filename)
        if options.get("insert_pythonpath"):
            if filename != main:
                raise RefusedLedgerError(
                    f"{filename} sets insert_pythonpath; only the main file may"
                )
            if os.path.realpath(os.path.dirname(main)) != os.path.dirname(
                os.path.realpath(main)
            ):
                # Beancount puts the directory of the path as named on the import
                # path, which is not where the file is.
                raise RefusedLedgerError(
                    f"{main} sets insert_pythonpath but is named through a symbolic "
                    "link; name the file in the directory that holds it"
                )
        directory = os.path.dirname(filename)
        for pattern in options["include"]:
            search = pattern if os.path.isabs(pattern) else os.path.join(directory, pattern)
            # In glob's own order, as Beancount takes it: the order can decide booking.
            matches = snapshot.globs.setdefault(search, glob.glob(search, recursive=True))
            pending.extend(
                match if os.path.isabs(match) else os.path.join(directory, match)
                for match in matches
            )
    return snapshot


def _names(filename: str, identity: tuple[int, int]) -> bool:
    """Whether ``filename`` names the file ``identity`` now, found without opening it."""
    try:
        status = os.stat(filename)
    except OSError:
        return False
    return (status.st_dev, status.st_ino) == identity


def _read_regular(filename: str) -> _Read:
    # stat first, which follows a link and opens nothing: opening a device node can
    # itself have effects, so a file that is not regular is refused unopened.
    try:
        listed = os.stat(filename)
    except OSError as error:
        raise RefusedLedgerError(f"{filename} cannot be read: {error.strerror}") from None
    if not stat.S_ISREG(listed.st_mode):
        raise RefusedLedgerError(f"{filename} is not a regular file")
    # O_NONBLOCK, then fstat, which stays the authoritative check: a regular file
    # replaced by a FIFO since the stat is refused without waiting for a writer.
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as error:
        raise RefusedLedgerError(f"{filename} cannot be read: {error.strerror}") from None
    try:
        status = os.fstat(fd)
        if not stat.S_ISREG(status.st_mode):
            raise RefusedLedgerError(f"{filename} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as file:
            content = file.read()
    finally:
        os.close(fd)
    return _Read(
        content=content,
        identity=(status.st_dev, status.st_ino),
        realpath=os.path.realpath(filename),
    )


def _is_encrypted(filename: str, content: bytes) -> bool:
    # Beancount's encryption.is_encrypted_file, applied to bytes already read
    # rather than to the file, which it would open again.
    extension = os.path.splitext(filename)[1]
    return extension == ".gpg" or (
        extension == ".asc" and b"--BEGIN PGP MESSAGE--" in content[:1024]
    )


_PARSE_FILE: Final = parser.parse_file
_PARSE_RECURSIVE: Final = loader._parse_recursive
_GLOB: Final = glob.glob


@contextlib.contextmanager
def _from_snapshot(snapshot: _Snapshot) -> Iterator[None]:
    """Make the load parse the snapshot's bytes, and never decrypt.

    Only while Beancount parses the ledger (``loader._parse_recursive``), before
    any plugin is imported: each file is parsed from the bytes the snapshot read
    and checked, and each include pattern expands to what it matched for the
    snapshot, so the load sees the tree the checks saw and the file hashes cover
    exactly what was loaded. A file or pattern the snapshot does not hold means
    the tree moved; the load stops before opening anything, and is retaken.
    Throughout the load, Beancount's ``encryption.read_encrypted_file``, which
    runs ``gpg``, refuses instead.
    """

    def parse(file: Any, *args: Any, **kw: Any) -> Any:
        if not isinstance(file, str):
            # Already open: parser.parse_string, from a plugin's module code.
            return _PARSE_FILE(file, *args, **kw)
        name = os.path.normpath(file)
        if name not in snapshot:
            raise _SnapshotMoved(name)
        kw.pop("report_filename", None)
        kw.pop("encoding", None)
        return _PARSE_FILE(io.BytesIO(snapshot[name].content), report_filename=name, **kw)

    def expand(pattern: str, **_: Any) -> list[str]:
        if pattern not in snapshot.globs:
            raise _SnapshotMoved(pattern)
        return list(snapshot.globs[pattern])

    outer = True

    def parse_recursive(*args: Any, **kw: Any) -> Any:
        nonlocal outer
        if not outer:
            # A plugin loading a ledger of its own, after the outer parse.
            return _PARSE_RECURSIVE(*args, **kw)
        outer = False
        parser.parse_file = parse
        # The glob module is the one Beancount's loader expands includes with.
        glob.glob = expand  # type: ignore[assignment]
        try:
            return _PARSE_RECURSIVE(*args, **kw)
        finally:
            parser.parse_file = _PARSE_FILE
            glob.glob = _GLOB

    def encrypted(filename: str | Path) -> bool:
        name = os.path.normpath(filename)
        return name in snapshot and _is_encrypted(name, snapshot[name].content)

    def refuse(filename: str | Path) -> str:
        raise EncryptedLedgerError(
            f"{filename} is encrypted; Autobook does not run gpg to read it"
        )

    original_decrypt = encryption.read_encrypted_file
    original_test = encryption.is_encrypted_file
    loader._parse_recursive = parse_recursive
    encryption.read_encrypted_file = refuse
    encryption.is_encrypted_file = encrypted
    try:
        yield
    finally:
        parser.parse_file = _PARSE_FILE
        loader._parse_recursive = _PARSE_RECURSIVE
        encryption.read_encrypted_file = original_decrypt
        encryption.is_encrypted_file = original_test


def _root_problems(entries: Iterable[data.Directive], roots: RootNames) -> list[str]:
    """Root names that do not say which category an account is in.

    Beancount judges each file's accounts by that file's own root options, so an
    included file with default options can open ``Assets:Bank`` while the main file
    calls the root ``Aktiva``; and it accepts two categories given one name.
    """
    names = [getattr(roots, root) for root, _ in _ROOT_OPTIONS]
    problems = [
        f"option {option!r} is {getattr(roots, root)!r}, which names another root too"
        for root, option in _ROOT_OPTIONS
        if names.count(getattr(roots, root)) > 1
    ]
    if problems:
        return problems
    for entry in entries:
        if isinstance(entry, data.Open) and entry.account.split(SEPARATOR, 1)[0] not in names:
            where = f"{entry.meta.get('filename', '?')}:{entry.meta.get('lineno', '?')}"
            problems.append(f"{where}: {entry.account} is under no root the main file names")
    return problems


def root_names_of(path: Path) -> RootNames:
    """The root names one file declares on its own, without its includes.

    An included file does not inherit the main file's ``name_*`` options (proposal
    0005 section 10.1), so what the owned file declares has to be read from the
    owned file itself. Any option it does not set reads as Beancount's default.
    """
    return _declared_roots(str(path), _read_regular(str(path)).content)


def _declared_roots(filename: str, content: bytes) -> RootNames:
    _, _, options = _PARSE_FILE(io.BytesIO(content), report_filename=filename)
    return RootNames.from_options(options)


class _NotOwnable(Exception):
    """Why a path cannot be the owned file; the message is the problem."""


def _owned_status(owned: Path) -> os.stat_result:
    """The status of the owned file as opened; :class:`_NotOwnable` if it cannot be one."""
    try:
        listed = os.lstat(owned)
    except FileNotFoundError:
        raise _NotOwnable(f"{owned} does not exist") from None
    if stat.S_ISLNK(listed.st_mode):
        # Autobook replaces the owned file; through a link it would replace the link.
        raise _NotOwnable(f"{owned} is a symbolic link; name the file itself")
    if not stat.S_ISREG(listed.st_mode):
        raise _NotOwnable(f"{owned} is not a regular file")
    # Open the file once, never following a link in its last component, and take
    # every later fact about the file from that descriptor: a path swapped after the
    # lstat above cannot change what is judged.
    try:
        fd = os.open(owned, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise _NotOwnable(f"{owned} is a symbolic link; name the file itself") from None
        if error.errno == errno.ENOENT:
            raise _NotOwnable(f"{owned} does not exist") from None
        raise _NotOwnable(f"{owned} cannot be read: {error.strerror}") from None
    try:
        status = os.fstat(fd)
    finally:
        os.close(fd)
    if (status.st_dev, status.st_ino) != (listed.st_dev, listed.st_ino):
        raise _NotOwnable(f"{owned} changed while it was being checked")
    if not stat.S_ISREG(status.st_mode):
        raise _NotOwnable(f"{owned} is not a regular file")
    return status


def _is_main(reading: Reading, owned: Path, identity: tuple[int, int], entry: str) -> bool:
    """Whether the owned file, as it was opened, is the main file.

    It is if it is named by the main path the reading holds, if it is reached through
    the directory entry the main file was loaded through, or if it is the file loaded
    as the main file, under another name (a hard link). Saved by rename since the
    load, the main file has a new number but the same path and entry. Nothing here
    looks at the main file again: a look after the open could find a file saved since
    then, not the one that was opened.
    """
    # Compared as named, without collapsing "..": the main path is absolute and holds
    # none, so a spelling with one is judged by its entry, resolved as the kernel does.
    if owned.absolute() == reading.main:
        return True
    loaded = reading._loaded.get(str(reading.main))
    return loaded is not None and (loaded.realpath == entry or loaded.identity == identity)


def owned_file_problems(reading: Reading, owned: Path) -> tuple[str, ...]:
    """Why the owned file cannot take Autobook's entries, if it cannot.

    All exit code 4 at apply (proposal 0005 section 4.3): the owned file must be a
    regular file named directly, not the main file, among the files the ledger
    loaded, and the root names it declares (in the bytes that were loaded) must be
    the main file's.
    """
    try:
        status = _owned_status(owned)
    except _NotOwnable as problem:
        return (str(problem),)
    identity = (status.st_dev, status.st_ino)
    # The directory entry the file is reached through: its directory as named, then
    # resolved (a ".." after a symlink goes up from where the link points), and the
    # name as given. Nothing follows the name itself by path.
    entry = os.path.join(os.path.realpath(owned.parent), owned.name)
    if _is_main(reading, owned, identity, entry):
        # The main file is among the loaded files and agrees with itself, so the
        # other checks would pass.
        return (f"{entry} is the main file; the owned file must be a file it includes",)
    # By the file that was opened, not by path: an include that is a symlink may
    # name another file by now.
    # And through the same directory entry: a hard link to an included file is a
    # name the ledger does not read, so replacing it would change nothing loaded.
    content = next(
        (
            read.content
            for read in reading._loaded.values()
            if read.identity == identity and read.realpath == entry
        ),
        None,
    )
    if content is None:
        return (f"{entry} is not included by {reading.main}",)
    problems = []
    declared = _declared_roots(entry, content)
    for root, option in _ROOT_OPTIONS:
        theirs, ours = getattr(reading.root_names, root), getattr(declared, root)
        if theirs != ours:
            problems.append(
                f"{entry}: option {option!r} is {ours!r}, the main file's is {theirs!r}"
            )
    return tuple(problems)


# --- coa ---------------------------------------------------------------------------


def _coa(entries: Iterable[data.Directive], roots: RootNames) -> CoaContract:
    opened: dict[str, data.Open] = {}
    closed: dict[str, data.Close] = {}
    for entry in entries:
        if isinstance(entry, data.Open):
            # A second open is a load error; keep the first, the reading refuses.
            opened.setdefault(entry.account, entry)
        elif isinstance(entry, data.Close):
            closed.setdefault(entry.account, entry)
    accounts = []
    for name in sorted(opened):
        entry = opened[name]
        close = closed.get(name)
        accounts.append(
            CoaAccount(
                path=tuple(name.split(SEPARATOR)),
                root=roots.root_of(name),
                open=entry.date,
                close=None if close is None else close.date,
                # Beancount accepts "EUR,EUR"; the contract lists each once.
                currencies=tuple(dict.fromkeys(entry.currencies or ())),
            )
        )
    return CoaContract(accounts=tuple(accounts))


# --- corpus ------------------------------------------------------------------------


def _securities(entries: Iterable[data.Directive]) -> frozenset[str]:
    """The commodities the ledger declares as securities (proposal 0005 section 14).

    A security carries its ISIN as ``isin:`` metadata or, where it has none,
    ``security: TRUE``; an ``ofx-secid:`` also marks one (section 18).
    """
    return frozenset(
        entry.currency
        for entry in entries
        if isinstance(entry, data.Commodity)
        and (
            "isin" in entry.meta
            or "ofx-secid" in entry.meta
            or entry.meta.get("security") is True
        )
    )


def _corpus_rows(
    entries: Iterable[data.Directive], sources: set[str], securities: frozenset[str]
) -> Iterable[CorpusRow]:
    """The transactions a classifier may learn from (proposal 0005 section 4.4).

    A row is a confirmed transaction with exactly two postings, exactly one of them
    in a source account, both in one currency that is not a security, neither with
    a cost or a price, the two amounts exact opposites in whole cents. A transfer
    between two source accounts is not a row: it is matched, never classified, and
    it would have no single source account.
    """
    for entry in entries:
        if not isinstance(entry, data.Transaction) or entry.flag != _CONFIRMED:
            continue
        row = _corpus_row(entry, sources, securities)
        if row is not None:
            yield row


def _corpus_row(
    entry: data.Transaction, sources: set[str], securities: frozenset[str]
) -> CorpusRow | None:
    if len(entry.postings) != 2:  # noqa: PLR2004 - the rule is "exactly two"
        return None
    first, second = entry.postings
    in_source = [posting.account in sources for posting in entry.postings]
    if in_source.count(True) != 1:
        return None
    source, destination = (first, second) if in_source[0] else (second, first)
    cents = _cents(source, destination, securities)
    if cents is None:
        return None
    number = source.units.number if source.units is not None else None
    return CorpusRow(
        raw_memo=entry.narration or "",
        amount_cents=cents,
        sign="out" if number is not None and number < 0 else "in",
        source_account=tuple(source.account.split(SEPARATOR)),
        destination_account=tuple(destination.account.split(SEPARATOR)),
        post_date=entry.date,
    )


def _cents(
    source: data.Posting, destination: data.Posting, securities: frozenset[str]
) -> int | None:
    """The magnitude in cents, if the two postings are a plain cash movement.

    Both in one currency that is not a security, neither with a cost or a price,
    the amounts exact opposites, not zero, in whole cents.
    """
    units, other = source.units, destination.units
    if units is None or other is None or units.currency != other.currency:
        return None
    plain = all(p.cost is None and p.price is None for p in (source, destination))
    number, opposite = units.number, other.number
    if not plain or units.currency in securities or number is None or opposite is None:
        return None
    # copy_negate and comparison are exact; arithmetic would round to the context.
    if number == 0 or number.copy_negate() != opposite:
        return None
    return _whole_cents(number)


def _whole_cents(number: Decimal) -> int | None:
    """``abs(number)`` in cents, by integer arithmetic, or None if not whole cents."""
    if not number.is_finite():
        return None
    _, digits, exponent = number.as_tuple()
    if not isinstance(exponent, int):
        return None
    magnitude = int("".join(map(str, digits)))
    shift = exponent + 2
    if shift >= 0:
        return magnitude * int(10**shift)
    whole, rest = divmod(magnitude, 10**-shift)  # both ints, so exact
    return whole if rest == 0 else None


# --- existing ----------------------------------------------------------------------


@dataclass(frozen=True)
class _ExistingRow:
    """One transaction ``existing`` can list."""

    entry: data.Transaction
    autobook_id: str | None


def _existing_rows(entries: Iterable[data.Directive]) -> list[_ExistingRow]:
    """Every transaction in the load except the loader's own, whatever its flag.

    The loader makes transactions of its own only for ``pad``, and gives each the
    pad directive's file and line. Transactions a user's plugin adds are the
    ledger's, like any other.
    """
    pads = {_position(entry) for entry in entries if isinstance(entry, data.Pad)}
    return [
        _ExistingRow(entry, _autobook_id(entry))
        for entry in entries
        if isinstance(entry, data.Transaction) and _position(entry) not in pads
    ]


def _position(entry: data.Directive) -> tuple[object, object]:
    return entry.meta.get("filename"), entry.meta.get("lineno")


def _meta_file(entry: data.Transaction | data.Custom) -> str | None:
    """The entry's file as the load gives it, or None where a plugin gave none."""
    value = entry.meta.get("filename")
    return value if isinstance(value, str) else None


def _meta_line(entry: data.Transaction | data.Custom) -> int | None:
    """The entry's line as the load gives it: a plugin's may be -1, 0 or missing."""
    value = entry.meta.get("lineno")
    # bool is a subclass of int, so isinstance() would let True through.
    return value if type(value) is int else None


def _autobook_id(entry: data.Transaction) -> str | None:
    value = entry.meta.get("autobook-id")
    return value if isinstance(value, str) and PROPOSAL_ID.fullmatch(value) else None


def _units(entry: data.Transaction) -> dict[tuple[str, str], list[Decimal]]:
    """The numbers the entry posts, by (account, currency), in posting order."""
    units: dict[tuple[str, str], list[Decimal]] = {}
    for posting in entry.postings:
        amount = posting.units
        if amount is None or not isinstance(amount.number, Decimal):
            raise TypeError(f"units: a loaded posting has a number, got {amount!r}")
        if not amount.number.is_finite():
            raise TypeError(f"units: a loaded posting has a finite number, got {amount!r}")
        units.setdefault((posting.account, amount.currency), []).append(amount.number)
    return units


@dataclass(frozen=True)
class _TradeRules:
    """What makes an entry trade evidence (proposal 0005 section 18.1)."""

    clearing: frozenset[tuple[str, ...]]
    settlement: frozenset[tuple[str, ...]]
    securities: frozenset[str]
    # The known currencies less the securities: a declaration always wins.
    currencies: frozenset[str]

    @classmethod
    def of(cls, request: ExistingRequest, securities: frozenset[str]) -> _TradeRules:
        return cls(
            clearing=frozenset(request.clearing_accounts),
            settlement=frozenset(request.settlement_accounts),
            securities=securities,
            currencies=frozenset(request.known_currencies) - securities,
        )

    def flags(self, entry: ExistingEntry) -> bool:
        """Whether a cash line may not take ``entry``.

        Only a posting that moves something counts, in every branch: a zero one
        records no movement. ``open`` directives are never consulted.
        """
        moving = [posting for posting in entry.postings if posting.moves]
        # A combined trade-and-fee entry, whatever its other accounts.
        if len(moving) >= 3 and any(  # noqa: PLR2004 - the rule is "three or more"
            posting.account in self.settlement for posting in moving
        ):
            return True
        return any(
            posting.account in self.clearing
            or posting.cost is not None
            or posting.units.currency in self.securities
            or (
                posting.price is not None
                and not {posting.units.currency, posting.price.currency} <= self.currencies
            )
            for posting in moving
        )


def _candidates(
    rows: list[_ExistingRow], search: ExistingSearch, rules: _TradeRules
) -> Iterator[Candidate]:
    searched = (SEPARATOR.join(search.account), search.currency)
    # Comparing Decimals is exact, so a sum of any exponent is compared as it is.
    wanted = decimal_cents(search.amount_cents)
    for row in rows:
        if not search.date_from <= row.entry.date <= search.date_to:
            continue
        units = _units(row.entry)
        # The other accounts are summed only for a candidate, which carries them.
        if searched not in units or exact_sum(units[searched]) != wanted:
            continue
        yield _candidate(row, units, rules)


def _settlement(
    rows: list[_ExistingRow], window: SettlementWindow, rules: _TradeRules
) -> Iterator[Candidate]:
    """Every entry that moves the account in the window, at any amount."""
    searched = SEPARATOR.join(window.account)
    for row in rows:
        if not window.date_from <= row.entry.date <= window.date_to:
            continue
        units = _units(row.entry)
        # One non-zero posting moves the account, even if its postings net to zero.
        if any(any(numbers) for (account, _), numbers in units.items() if account == searched):
            yield _candidate(row, units, rules)


def _candidate(
    row: _ExistingRow, units: dict[tuple[str, str], list[Decimal]], rules: _TradeRules
) -> Candidate:
    """The row as ``candidates`` and ``settlement`` carry it; ``units`` are its own."""
    # Carried before it is hashed, so an unbooked cost is refused with the
    # reader's reason (_existing_posting), not the hash's.
    entry = _existing_entry(row.entry)
    digest = identity.content_hash(row.entry)
    return Candidate(
        claim_key=row.autobook_id or digest,
        content_hash=digest,
        review_fingerprint=digest,
        entry=entry,
        net_movements=tuple(
            NetMovement(
                account=tuple(account.split(SEPARATOR)),
                currency=currency,
                amount=identity.number_text(exact_sum(numbers), "net movement"),
            )
            for (account, currency), numbers in units.items()
        ),
        trade_evidence=rules.flags(entry),
    )


def _existing_entry(entry: data.Transaction) -> ExistingEntry:
    """The entry as loaded: what the content hash covers (``identity``).

    A transaction a plugin adds may have no flag or no narration, which Beancount's
    types allow; each is carried as None, like a missing payee.
    """
    return ExistingEntry(
        date=entry.date,
        flag=entry.flag,
        payee=entry.payee,
        narration=entry.narration,
        tags=tuple(sorted(entry.tags or ())),
        links=tuple(sorted(entry.links or ())),
        postings=tuple(_existing_posting(entry, posting) for posting in entry.postings),
    )


def _existing_posting(entry: data.Transaction, posting: data.Posting) -> ExistingPosting:
    cost, price = posting.cost, posting.price
    # Refused on purpose (ch.5 section 5.1). Beancount books every cost a ledger
    # file writes before any plugin runs, so an unbooked one (a CostSpec) comes from
    # a plugin. Its lot is unknown, and neither the contract nor the content hash has
    # a form for one, so the request fails rather than leave the entry out or guess.
    if cost is not None and not isinstance(cost, Cost):
        where = f"{entry.meta.get('filename', '?')}:{entry.meta.get('lineno', '?')}"
        raise TypeError(
            f"{where}: a posting has an unbooked cost ({type(cost).__name__}),"
            " which existing does not carry"
        )
    return ExistingPosting(
        account=tuple(posting.account.split(SEPARATOR)),
        flag=posting.flag,
        units=_existing_amount(posting.units),
        cost=None
        if cost is None
        else ExistingCost(
            number=identity.number_text(cost.number, "cost"),
            currency=cost.currency,
            date=cost.date,
            label=cost.label,
        ),
        price=None if price is None else _existing_amount(price),
    )


def _existing_amount(amount: Amount | None) -> ExistingAmount:
    if not isinstance(amount, Amount):
        raise TypeError(f"expected an Amount, got {type(amount).__name__}")
    return ExistingAmount(
        number=identity.number_text(amount.number, "amount"), currency=amount.currency
    )


# --- bookmarks ---------------------------------------------------------------------


def _bookmarks(
    entries: Iterable[data.Directive], coa: CoaContract, sources: frozenset[str]
) -> tuple[tuple[Bookmark, ...], tuple[InvalidBookmark, ...]]:
    """Each account's bookmark, and the directives that do not count (section 11.3).

    Per account and currency the newest valid directive is the bookmark. Where two
    different ones share that date, neither counts and the next older date is
    judged the same way. What is older than the bookmark is superseded and is not
    judged for a tie. Copies are the same directive: the bookmark is the one at
    the first file and line.
    """
    opened = {SEPARATOR.join(found.path): found for found in coa.accounts}
    valid: dict[tuple[tuple[str, ...], str], dict[datetime.date, list[Bookmark]]] = {}
    invalid: list[InvalidBookmark] = []
    for entry in entries:
        if not isinstance(entry, data.Custom) or entry.type != _BOOKMARK:
            continue
        mark = _bookmark(entry, opened, sources)
        if isinstance(mark, Bookmark):
            dated = valid.setdefault((mark.account, mark.currency), {})
            dated.setdefault(mark.through_date, []).append(mark)
        else:
            invalid.append(InvalidBookmark(_meta_file(entry), _meta_line(entry), mark))
    bookmarks = []
    for key in sorted(valid):
        for through_date in sorted(valid[key], reverse=True):
            copies = valid[key][through_date]
            if len({_states(mark) for mark in copies}) == 1:
                bookmarks.append(min(copies, key=_place))
                break
            invalid.extend(InvalidBookmark(mark.file, mark.line, "tie") for mark in copies)
    return tuple(bookmarks), tuple(sorted(invalid, key=_place))


def _states(mark: Bookmark) -> tuple[int, int, frozenset[str], str]:
    """What two directives of one account, currency and date must agree on."""
    return (
        mark.bank_balance_cents,
        mark.ledger_balance_cents,
        frozenset(mark.in_transit),
        mark.statement_sha256,
    )


def _place(found: Bookmark | InvalidBookmark) -> tuple[bool, str, int]:
    """By file path, then line; a directive with no file sorts after those with one."""
    return found.file is None, found.file or "", found.line or 0


def _bookmark(
    entry: data.Custom, opened: dict[str, CoaAccount], sources: frozenset[str]
) -> Bookmark | BookmarkFault:
    """The directive as a bookmark, or why it does not count.

    Beancount checks nothing about a ``custom`` directive, so everything is checked
    here. A directive with no values loads with ``None`` for them.
    """
    values = entry.values or []
    # A plugin's values may be anything; the parser's carry their type.
    types = [getattr(value, "dtype", None) for value in values]
    if types != [account.TYPE, Amount] or not isinstance(values[1].value, Amount):
        return "not an account and an amount"
    name, balance = values[0].value, values[1].value
    fault = _account_fault(name, balance.currency, entry.date, opened, sources)
    if fault is not None:
        return fault
    bank = _signed_cents(balance, balance.currency)
    if bank is None:
        return "bank balance is not whole cents"
    recorded = _recorded(entry.meta, balance.currency)
    if isinstance(recorded, str):
        return recorded
    ledger, in_transit, statement = recorded
    return Bookmark(
        account=opened[name].path,
        currency=balance.currency,
        through_date=entry.date,
        bank_balance_cents=bank,
        ledger_balance_cents=ledger,
        in_transit=in_transit,
        statement_sha256=statement,
        file=_meta_file(entry),
        line=_meta_line(entry),
        # Of the load, not the directive: _with_loaded fills them in for the bookmark.
        loaded_balance_cents=None,
        loaded_in_transit=(),
    )


def _account_fault(
    name: str,
    currency: str,
    on: datetime.date,
    opened: dict[str, CoaAccount],
    sources: frozenset[str],
) -> BookmarkFault | None:
    """Why ``name`` cannot have a bookmark in ``currency`` dated ``on``, if it cannot."""
    if name not in sources:
        return "not a statement account"
    # Open for a transaction that day: Beancount sorts a day's open before its
    # transactions and its close after them.
    found = opened.get(name)
    if found is None or on < found.open or (found.close is not None and on > found.close):
        return "account not open on this date"
    if found.currencies and currency not in found.currencies:
        return "currency not allowed by the account's open"
    return None


def _recorded(
    meta: data.Meta, currency: str
) -> tuple[int, tuple[str, ...], str] | BookmarkFault:
    """The ledger balance, in-transit identities and checksum the metadata records."""
    ledger = _signed_cents(meta.get("autobook-ledger-balance"), currency)
    if ledger is None:
        return (
            "autobook-ledger-balance is missing or not whole cents in the directive's currency"
        )
    statement = meta.get("autobook-statement")
    if not isinstance(statement, str) or not _SHA256.fullmatch(statement):
        return "autobook-statement is missing or not 64 lowercase hex digits"
    in_transit: tuple[str, ...] = ()
    # Absent when there are none, so a key that names none is malformed.
    if "autobook-in-transit" in meta:
        written = meta["autobook-in-transit"]
        if isinstance(written, str):
            in_transit = tuple(part for part in written.split(" ") if part)
        if not in_transit or not all(map(is_identity, in_transit)):
            return "autobook-in-transit is not canonical identities"
    return ledger, in_transit, statement


def _signed_cents(amount: object, currency: str) -> int | None:
    """``amount`` in signed cents, or None unless it is whole cents of ``currency``."""
    if not isinstance(amount, Amount) or amount.currency != currency:
        return None
    number = amount.number
    if not isinstance(number, Decimal):
        return None
    cents = _whole_cents(number)
    if cents is None:
        return None
    return -cents if number < 0 else cents


def _with_loaded(
    bookmarks: tuple[Bookmark, ...],
    entries: Iterable[data.Directive],
    rows: list[_ExistingRow],
) -> tuple[Bookmark, ...]:
    """``bookmarks`` with what this load holds of each one's reconciled period.

    The balance is over every transaction up to ``through_date``, the loader's padding
    included, of the account itself and none below it. Identities are looked for in
    ``rows``, so never on a padding transaction.
    """
    transactions = [entry for entry in entries if isinstance(entry, data.Transaction)]
    carriers = _carriers(rows, {name for mark in bookmarks for name in mark.in_transit})
    found = []
    for mark in bookmarks:
        account, currency = SEPARATOR.join(mark.account), mark.currency
        until = (entry for entry in transactions if entry.date <= mark.through_date)
        counted: set[int] = set()  # the entries summed for an identity, by object
        in_transit = []
        for name in dict.fromkeys(mark.in_transit):
            fresh = [entry for entry in carriers[name] if id(entry) not in counted]
            counted.update(map(id, fresh))
            moved = _moved_cents(fresh, account, currency)
            in_transit.append(InTransit(name, len(carriers[name]), moved))
        found.append(
            dataclasses.replace(
                mark,
                loaded_balance_cents=_moved_cents(until, account, currency),
                loaded_in_transit=tuple(in_transit),
            )
        )
    return tuple(found)


def _carriers(rows: list[_ExistingRow], names: set[str]) -> dict[str, list[data.Transaction]]:
    """The entries that carry each identity of ``names``, as their ``autobook-id`` or as
    their content hash, which an entry keeps when it gains an ID."""
    found: dict[str, list[data.Transaction]] = {name: [] for name in names}
    hashes = any(not PROPOSAL_ID.fullmatch(name) for name in names)
    for row in rows:
        if row.autobook_id in found:
            found[row.autobook_id].append(row.entry)
        if not hashes:
            continue
        # An entry a plugin made that cannot be hashed (an unbooked cost, say) has no
        # content hash. It must not fail a request that does not carry it.
        try:
            digest = identity.content_hash(row.entry)
        except (TypeError, ValueError):
            continue
        if digest in found:
            found[digest].append(row.entry)
    return found


def _moved_cents(
    entries: Iterable[data.Transaction], account: str, currency: str
) -> int | None:
    """What ``entries`` move in ``account`` and ``currency``, in signed cents.

    None where that cannot be given exactly: a posting to the account without a finite
    number, a sum that ``_SUM_CONTEXT`` cannot hold, or one that is not whole cents. It
    raises for none of these, since the bookmarks are in every answer.
    """
    numbers = []
    for entry in entries:
        for posting in entry.postings:
            if posting.account != account:
                continue
            units = posting.units
            if not isinstance(units, Amount):
                return None
            if units.currency != currency:
                continue
            if not isinstance(units.number, Decimal) or not units.number.is_finite():
                return None
            numbers.append(units.number)
    try:
        total = exact_sum(numbers)
        # Beyond this, int() of a plugin's 1E+999999999 would take that many digits.
        if total.adjusted() >= _SUM_CONTEXT.prec:
            return None
        cents = _SUM_CONTEXT.scaleb(total, 2)
    except decimal.DecimalException:
        return None
    return int(cents) if cents == cents.to_integral_value() else None


# --- balances ----------------------------------------------------------------------


def _balances(
    entries: Iterable[data.Directive], queries: tuple[BalanceQuery, ...]
) -> tuple[BalanceResult, ...]:
    """The balance each query asks for: over every transaction up to its day, the loader's
    padding included, summed as a bookmark's is (:func:`_moved_cents`)."""
    transactions = [entry for entry in entries if isinstance(entry, data.Transaction)]
    return tuple(
        BalanceResult(
            query,
            _moved_cents(
                (entry for entry in transactions if entry.date <= query.through),
                SEPARATOR.join(query.account),
                query.currency,
            ),
        )
        for query in queries
    )


# --- helpers -----------------------------------------------------------------------


def _absolute(path: Path) -> Path:
    # Absolute, without resolving symlinks (module docstring).
    absolute = Path(os.path.abspath(path))
    if not absolute.is_file():
        raise FileNotFoundError(f"{absolute} is not a file")
    return absolute


def _describe(error: Any) -> str:
    source = getattr(error, "source", None) or {}
    where = f"{source.get('filename', '?')}:{source.get('lineno', '?')}"
    return f"{where}: {error.message}"
