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
* Loading runs the plugins the ledger names, and an included ``.gpg`` file is
  decrypted by running ``gpg``. Both are the user's own configuration of their
  ledger; the reader adds no plugin of its own.

The file hashes in :class:`Reading` are taken from the files on disk after the
load. They identify what was loaded only if nothing changed in between; the writer
(build step 5) loads from a snapshot instead (AGENTS.md, "Compare before
replacing"). Nothing written is based on this reader yet.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from beancount import loader
from beancount.core import data
from beancount.parser import parser

from autobook.contracts import (
    CoaAccount,
    CoaContract,
    CorpusContract,
    CorpusRow,
    Root,
)

__all__ = [
    "LedgerLoadError",
    "LoadedFile",
    "Reading",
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
    _coa: CoaContract
    _corpus: CorpusContract

    def coa(self) -> CoaContract:
        self._require_clean()
        return self._coa

    def corpus(self) -> CorpusContract:
        self._require_clean()
        return self._corpus

    def _require_clean(self) -> None:
        if self.errors:
            shown = "\n".join(self.errors)
            raise LedgerLoadError(f"the ledger has {len(self.errors)} load error(s):\n{shown}")


def read(main: Path, source_accounts: Collection[tuple[str, ...]]) -> Reading:
    """Load the ledger whose main file is ``main`` and build its contracts.

    ``source_accounts`` are the configured source accounts, as component tuples;
    they decide which transactions are corpus rows.
    """
    main = main.resolve(strict=True)
    entries, errors, options = load(main)
    root_names = RootNames.from_options(options)
    sources = {SEPARATOR.join(account) for account in source_accounts}
    return Reading(
        main=main,
        root_names=root_names,
        files=tuple(_hash(Path(name)) for name in options["include"]),
        errors=tuple(_describe(error) for error in errors),
        _coa=_coa(entries, root_names),
        _corpus=CorpusContract(
            rows=tuple(_corpus_rows(entries, sources, _securities(entries)))
        ),
    )


def load(main: Path) -> tuple[list[data.Directive], list[Any], dict[str, Any]]:
    """Beancount's load of the ledger, without its pickle cache (module docstring).

    Returns the loaded entries, the load's errors and the options. Only the ledger
    package and its tests use Beancount's objects; everything else gets contracts.
    """
    path = str(main.resolve(strict=True))
    entries, errors, options = loader._load([(path, True)], None, None, None)
    return entries, list(errors), options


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

    Two checks, both exit code 4 at apply (proposal 0005 section 4.3): the owned
    file must be among the files the ledger loaded, and the root names it declares
    must be the main file's.
    """
    owned = owned.resolve(strict=True)
    problems = []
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
                currencies=tuple(entry.currencies or ()),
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
    # scaleb shifts the exponent; it does not divide, so nothing is rounded.
    cents = number.copy_abs().scaleb(2)
    if number + opposite != 0 or number == 0 or cents != cents.to_integral_value():
        return None
    return int(cents)


# --- helpers -----------------------------------------------------------------------


def _hash(path: Path) -> LoadedFile:
    return LoadedFile(path=path, sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def _describe(error: Any) -> str:
    source = getattr(error, "source", None) or {}
    where = f"{source.get('filename', '?')}:{source.get('lineno', '?')}"
    return f"{where}: {error.message}"
