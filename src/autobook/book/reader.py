"""The reader: loads the ledger and emits the ``coa`` and ``corpus`` contracts.

Building block: the reader of ch.5 section 5.3. Design: proposal 0005 sections 4.4
(the contracts), 10.1 (the root-name options) and 16 (build order B0, where the
reader starts as a spike). The ``existing`` contract arrives with the matcher.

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
    matches, which would block the load;
  - ``insert_pythonpath`` in an included file. Beancount puts that file's
    directory first on the import path before it imports the ledger's plugins, so
    an included directory could supply the code of a plugin the main file names.

  To do this the reader swaps Beancount's functions, and ``glob.glob``, for
  the length of a load or of its parse, so loads run one at a time.
* The load runs under a fixed ``Decimal`` context (28 digits, round half even,
  as Beancount expects), not the caller's: Beancount divides a total price or
  cost into a per-unit number while loading.
* Loading runs the plugins the main file names. They are the user's own
  configuration of their ledger, in this process; the reader adds none.
* The main file is loaded by its absolute path, not with symlinks resolved, as
  Beancount's own loader does: relative includes are found from the directory the
  user named, not from wherever a symlink points.

Diagnostics are Beancount's own, with paths and amounts: they are for the user,
and a caller decides where they go.
"""

from __future__ import annotations

import contextlib
import decimal
import glob
import hashlib
import io
import os
import stat
import threading
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from beancount import loader
from beancount.core import data
from beancount.parser import parser
from beancount.utils import encryption

from autobook.contracts import (
    CoaAccount,
    CoaContract,
    CorpusContract,
    CorpusRow,
    Root,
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

# Only a confirmed transaction is history to learn from: "!" marks one the user has
# not confirmed, and the loader's own transactions (padding "P", summarisation "S",
# transfers "T", conversions "C", unrealised gains "U") were never booked by anyone.
_CONFIRMED: Final = "*"


class LedgerLoadError(Exception):
    """The ledger loaded with errors, so the contracts would be incomplete.

    Beancount drops an entry it cannot load and carries on, so a ``coa`` or
    ``corpus`` built from a load with errors silently lacks whatever was dropped.
    """


class RefusedLedgerError(Exception):
    """The reader will not load this ledger at all (module docstring)."""


class _SnapshotMoved(Exception):
    """The load asked for a ledger file the snapshot does not hold; retake it."""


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
    :meth:`coa` and :meth:`corpus` refuse while there is one, because Beancount
    drops an entry it cannot load: a contract built anyway would be silently
    incomplete. ``root_names`` and ``files`` stay readable, since they are what a
    caller needs to explain the errors.
    """

    main: Path
    root_names: RootNames
    files: tuple[LoadedFile, ...]
    errors: tuple[str, ...]
    # Built only from a clean load: entries Beancount reported errors for may not
    # satisfy the contracts at all (an account closed before it opens).
    _coa: CoaContract | None
    _corpus: CorpusContract | None
    # The files that were loaded, by normalised absolute path.
    _loaded: dict[str, _Read] = field(default_factory=dict, repr=False, compare=False)

    def coa(self) -> CoaContract:
        if self.errors or self._coa is None:
            raise self._load_error()
        return self._coa

    def corpus(self) -> CorpusContract:
        if self.errors or self._corpus is None:
            raise self._load_error()
        return self._corpus

    def _load_error(self) -> LedgerLoadError:
        shown = "\n".join(self.errors)
        return LedgerLoadError(f"the ledger has {len(self.errors)} load error(s):\n{shown}")


def read(main: Path, source_accounts: Collection[tuple[str, ...]]) -> Reading:
    """Load the ledger whose main file is ``main`` and build its contracts.

    ``source_accounts`` are the configured source accounts, as component tuples;
    they decide which transactions are corpus rows. Raises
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
            snapshot = _snapshot(path)
            try:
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
            except RefusedLedgerError:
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
    pending = [main]
    while pending:
        filename = os.path.normpath(pending.pop(0))
        if filename in snapshot or not os.path.lexists(filename):
            continue
        read = _read_regular(filename)
        content = read.content
        if _is_encrypted(filename, content):
            raise EncryptedLedgerError(
                f"{filename} is encrypted; Autobook does not run gpg to read it"
            )
        snapshot[filename] = read
        _, _, options = _PARSE_FILE(io.BytesIO(content), report_filename=filename)
        if filename != main and options.get("insert_pythonpath"):
            raise RefusedLedgerError(
                f"{filename} sets insert_pythonpath; only the main file may"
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


def _read_regular(filename: str) -> _Read:
    # O_NONBLOCK, then fstat: a FIFO is refused without waiting for a writer, even
    # if it replaced a regular file a moment ago.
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


def owned_file_problems(reading: Reading, owned: Path) -> tuple[str, ...]:
    """Why the owned file cannot take Autobook's entries, if it cannot.

    All exit code 4 at apply (proposal 0005 section 4.3): the owned file must be a
    regular file named directly, not the main file, among the files the ledger
    loaded, and the root names it declares (in the bytes that were loaded) must be
    the main file's.
    """
    try:
        mode = os.lstat(owned).st_mode
    except FileNotFoundError:
        return (f"{owned} does not exist",)
    if stat.S_ISLNK(mode):
        # Autobook replaces the owned file; through a link it would replace the link.
        return (f"{owned} is a symbolic link; name the file itself",)
    if not stat.S_ISREG(mode):
        return (f"{owned} is not a regular file",)
    owned = owned.resolve(strict=True)
    if os.path.samefile(owned, reading.main):
        # The main file is among the loaded files and agrees with itself, so the
        # other checks would pass.
        return (f"{owned} is the main file; the owned file must be a file it includes",)
    # By the file that was opened, not by path: an include that is a symlink may
    # name another file by now.
    # And through the same directory entry: a hard link to an included file is a
    # name the ledger does not read, so replacing it would change nothing loaded.
    status = os.stat(owned)
    content = next(
        (
            read.content
            for read in reading._loaded.values()
            if read.identity == (status.st_dev, status.st_ino) and read.realpath == str(owned)
        ),
        None,
    )
    if content is None:
        return (f"{owned} is not included by {reading.main}",)
    problems = []
    declared = _declared_roots(str(owned), content)
    for root, option in _ROOT_OPTIONS:
        theirs, ours = getattr(reading.root_names, root), getattr(declared, root)
        if theirs != ours:
            problems.append(
                f"{owned}: option {option!r} is {ours!r}, the main file's is {theirs!r}"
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
