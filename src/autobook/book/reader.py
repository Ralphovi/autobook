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
* Before the load, the reader walks the include tree itself, resolving includes
  as Beancount does, and refuses (:class:`RefusedLedgerError`) a ledger that names:

  - an encrypted file (``.gpg``, or ``.asc`` holding a PGP message), as the main
    file or an include. Beancount decrypts it by running ``gpg``, and Autobook
    starts no other program (AGENTS.md). As a second guard, decryption during the
    load raises :class:`EncryptedLedgerError` before ``gpg`` starts;
  - something other than a regular file, such as a FIFO an include pattern
    matches, which would block the load;
  - ``insert_pythonpath`` in an included file. Beancount puts that file's
    directory first on the import path before it imports the ledger's plugins, so
    an included directory could supply the code of a plugin the main file names.

  After the load, the files Beancount read must be exactly the files walked;
  otherwise something changed in between and the load is refused.
* Loading runs the plugins the main file names. They are the user's own
  configuration of their ledger, in this process; the reader adds none.
* The main file is loaded by its absolute path, not with symlinks resolved, as
  Beancount's own loader does: relative includes are found from the directory the
  user named, not from wherever a symlink points.

The file hashes in :class:`Reading` are taken from the files on disk after the
load. They identify what was loaded only if nothing changed in between; the writer
(build step 5) loads from a snapshot instead (AGENTS.md, "Compare before
replacing"). Nothing written is based on this reader yet.
"""

from __future__ import annotations

import contextlib
import glob
import hashlib
import os
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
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
        # The loader refuses an account under any other root, so this is a bug.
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
    :class:`EncryptedLedgerError` if the ledger names an encrypted file.
    """
    main = _absolute(main)
    entries, errors, options = load(main)
    root_names = RootNames.from_options(options)
    sources = {SEPARATOR.join(account) for account in source_accounts}
    clean = not errors
    return Reading(
        main=main,
        root_names=root_names,
        files=tuple(_hash(Path(name)) for name in options["include"]),
        errors=tuple(_describe(error) for error in errors),
        _coa=_coa(entries, root_names) if clean else None,
        _corpus=CorpusContract(rows=tuple(_corpus_rows(entries, sources, _securities(entries))))
        if clean
        else None,
    )


def load(main: Path) -> tuple[list[data.Directive], list[Any], dict[str, Any]]:
    """Beancount's load of the ledger, without its pickle cache (module docstring).

    Returns the loaded entries, the load's errors and the options. Only the ledger
    package and its tests use Beancount's objects; everything else gets contracts.
    Raises :class:`RefusedLedgerError` for a ledger the reader will not load.
    """
    path = str(_absolute(main))
    walked = _walk(path)
    with _no_decryption():
        entries, errors, options = loader._load([(path, True)], None, None, None)
    if set(options["include"]) != walked:
        raise RefusedLedgerError(f"the files under {path} changed while it was loading")
    return entries, list(errors), options


def _walk(main: str) -> set[str]:
    """Every file the load will read, refusing the ledger as the module says.

    Mirrors how Beancount's loader resolves includes: each pattern is a glob,
    relative to the directory of the file that names it. An include that matches
    nothing is left for the load to report.
    """
    seen: set[str] = set()
    pending = [main]
    while pending:
        filename = os.path.normpath(pending.pop(0))
        if filename in seen or not os.path.exists(filename):
            continue
        if not os.path.isfile(filename):
            raise RefusedLedgerError(f"{filename} is not a regular file")
        if encryption.is_encrypted_file(filename):
            raise EncryptedLedgerError(
                f"{filename} is encrypted; Autobook does not run gpg to read it"
            )
        seen.add(filename)
        _, _, options = parser.parse_file(filename)
        if filename != main and options.get("insert_pythonpath"):
            raise RefusedLedgerError(
                f"{filename} sets insert_pythonpath; only the main file may"
            )
        directory = os.path.dirname(filename)
        for pattern in options["include"]:
            search = pattern if os.path.isabs(pattern) else os.path.join(directory, pattern)
            pending.extend(
                match if os.path.isabs(match) else os.path.join(directory, match)
                for match in sorted(glob.glob(search, recursive=True))
            )
    return seen


@contextlib.contextmanager
def _no_decryption() -> Iterator[None]:
    # Beancount decides a file is encrypted with encryption.is_encrypted_file and
    # then calls encryption.read_encrypted_file, which runs gpg. Replacing the
    # second for the length of the load refuses exactly the files Beancount would
    # decrypt, before gpg starts.
    def refuse(filename: str | Path) -> str:
        raise EncryptedLedgerError(
            f"{filename} is encrypted; Autobook does not run gpg to read it"
        )

    original = encryption.read_encrypted_file
    encryption.read_encrypted_file = refuse
    try:
        yield
    finally:
        encryption.read_encrypted_file = original


def root_names_of(path: Path) -> RootNames:
    """The root names one file declares on its own, without its includes.

    An included file does not inherit the main file's ``name_*`` options (proposal
    0005 section 10.1), so what the owned file declares has to be read from the
    owned file itself. Any option it does not set reads as Beancount's default.
    """
    _, _, options = parser.parse_file(str(path))
    return RootNames.from_options(options)


def owned_file_problems(reading: Reading, owned: Path) -> tuple[str, ...]:
    """Why the owned file cannot take Autobook's entries, if it cannot.

    Three checks, all exit code 4 at apply (proposal 0005 section 4.3): the owned
    file must not be the main file, it must be among the files the ledger loaded,
    and the root names it declares must be the main file's.
    """
    owned = owned.resolve(strict=True)
    problems = []
    if owned == reading.main.resolve():
        # The main file is among the loaded files and agrees with itself, so the
        # other checks would pass.
        return (f"{owned} is the main file; the owned file must be a file it includes",)
    if owned not in {loaded.path.resolve() for loaded in reading.files}:
        problems.append(f"{owned} is not included by {reading.main}")
    declared = root_names_of(owned)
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
    ``security: TRUE``.
    """
    return frozenset(
        entry.currency
        for entry in entries
        if isinstance(entry, data.Commodity)
        and ("isin" in entry.meta or entry.meta.get("security") is True)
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


def _hash(path: Path) -> LoadedFile:
    return LoadedFile(path=path, sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def _describe(error: Any) -> str:
    source = getattr(error, "source", None) or {}
    where = f"{source.get('filename', '?')}:{source.get('lineno', '?')}"
    return f"{where}: {error.message}"
