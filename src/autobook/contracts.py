"""The versioned JSON contracts between the ledger package and the pipeline.

Building block: the "JSON contracts" of ch.5 section 5.1
(`docs/design/architecture/05-building-block-view.md`) and proposal 0005 section 4.4.
This module defines the three ledger -> pipeline contracts, ``corpus``, ``coa`` and
``existing``, and the typed request ``existing`` answers. ``apply-in`` and
``apply-out`` arrive with the steps that use them.

**Standard library only, and never ``beancount``.** The pipeline imports this
module; only the ledger package (``autobook.book``) imports Beancount.

Wire shape. A document is a JSON object that carries its ``contract`` name and an
integer ``version``; a reader accepts only a name and version it knows::

    {"contract": "corpus", "version": 1, "rows": [...]}
    {"contract": "coa", "version": 2, "accounts": [...]}
    {"contract": "existing", "version": 3, "root_names": {...}, "files": [...], ...}

Three rules hold for every contract. ``parse_*`` rejects a document that breaks
one with :class:`ContractError`, and so does building a contract object directly,
so ``serialise_*`` can only write a document that ``parse_*`` accepts:

* money is a plain ``int`` of cents. A ``float`` and a ``bool`` (a subclass of
  ``int`` in Python) are both refused;
* an account is a non-empty sequence of non-empty path components (a JSON array
  on the wire, a tuple in an object; a bare string is refused). Nothing here
  joins or splits a path on a separator character;
* no field is missing, none is unknown, and closed-set values (``sign``,
  ``provenance``, the account ``root``) are checked.

``existing`` also carries the ledger's own entries. Their units, costs, prices and
net movements need not be whole cents (1.5 shares, 0.004 USD), so they travel as
exact decimal text, never as a float and never rounded. Their accounts and
currencies are carried as the load gives them, each part any non-empty text: a
plugin can post in a currency no ledger file could spell, such as ``eur``. The
request it answers is held to the ledger's spelling: its currencies are currency
names, and its account components may not contain ``:``, since the reader joins
them with one.
"""

from __future__ import annotations

import datetime
import decimal
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal, NoReturn, TypeVar, get_args

__all__ = [
    "COA_NAME",
    "COA_VERSION",
    "CORPUS_NAME",
    "CORPUS_VERSION",
    "EXISTING_NAME",
    "EXISTING_VERSION",
    "PROPOSAL_ID",
    "ROOTS",
    "Bookmark",
    "BookmarkFault",
    "Candidate",
    "CoaAccount",
    "CoaContract",
    "ContractError",
    "CorpusContract",
    "CorpusRow",
    "ExistingAmount",
    "ExistingContract",
    "ExistingCost",
    "ExistingEntry",
    "ExistingFile",
    "ExistingId",
    "ExistingPosting",
    "ExistingRequest",
    "ExistingRootNames",
    "ExistingSearch",
    "InvalidBookmark",
    "NetMovement",
    "Occurrence",
    "ScreenResult",
    "ScreenSign",
    "ScreenWindow",
    "SearchResult",
    "SettlementResult",
    "SettlementWindow",
    "Sign",
    "coa_from_json",
    "coa_to_json",
    "corpus_from_json",
    "corpus_to_json",
    "decimal_cents",
    "existing_from_json",
    "existing_to_json",
    "is_identity",
    "parse_coa",
    "parse_corpus",
    "parse_existing",
    "serialise_coa",
    "serialise_corpus",
    "serialise_existing",
]

CORPUS_NAME: Final = "corpus"
CORPUS_VERSION: Final = 1
COA_NAME: Final = "coa"
# Version 2 replaced the GnuCash shape (type, placeholder, commodity, fraction)
# with what a Beancount ledger declares (proposal 0005 section 4.4).
COA_VERSION: Final = 2
EXISTING_NAME: Final = "existing"
# Version 2 added each candidate's trade_evidence flag and the settlement section;
# version 3 added the bookmarks and the invalid bookmarks.
EXISTING_VERSION: Final = 3

# An ``autobook-id`` of this form is Autobook's; any other value belongs to the
# user. Match it with ``fullmatch``.
PROPOSAL_ID: Final = re.compile(r"AB-[0-9A-HJKMNP-TV-Z]{26}")

# The direction of the searched account's own movement, in bank-statement terms:
# "debit" takes money out of it (a negative posting), "credit" puts money in.
ScreenSign = Literal["debit", "credit"]
_SCREEN_SIGNS: Final[tuple[str, ...]] = ("debit", "credit")

# A search amount is a statement line's amount or, for a transfer's destination,
# its negation. The OFX parser admits -(2**63), so the range includes +2**63.
_SEARCH_LIMIT: Final = 2**63

# A finite number as ``str(Decimal)`` writes it, at any exponent: a plugin can
# compute a number no ledger file could spell, and it is still the ledger's.
_DECIMAL_TEXT: Final = re.compile(r"-?[0-9]+(\.[0-9]+)?(E[+-][0-9]+)?")
# Only its traps matter: building a Decimal from text never rounds.
_TEXT_CONTEXT: Final = decimal.Context(traps=[decimal.InvalidOperation])
_SHA256: Final = re.compile(r"[0-9a-f]{64}")

# Direction of the money relative to ``source_account``: "out" leaves it (a
# payment), "in" enters it (a receipt). ``amount_cents`` is the magnitude, so the
# direction lives here and the kNN index can be keyed by (source_account, sign).
Sign = Literal["out", "in"]
_SIGNS: Final[tuple[str, ...]] = ("out", "in")

# The corpus comes from the ledger, so every row is observed; "corrected" rows are
# added by the pipeline from staging and never travel over this contract.
_PROVENANCE: Final = "observed"

_T = TypeVar("_T")

_ISO_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# The five root categories of a Beancount ledger, independent of what the ledger
# names them (its ``name_assets`` ... ``name_expenses`` options).
Root = Literal["assets", "liabilities", "equity", "income", "expenses"]
ROOTS: Final[tuple[str, ...]] = ("assets", "liabilities", "equity", "income", "expenses")

# A currency or commodity name as Beancount 3 spells it (beancount.core.amount's
# CURRENCY_RE). Checked here so that a document cannot pass an empty string or an
# account path off as one.
_CURRENCY: Final = re.compile(
    r"[A-Z](?:[A-Z0-9'._-]*[A-Z0-9])?|/[A-Z0-9'._-]*[A-Z](?:[A-Z0-9'._-]*[A-Z0-9])?"
)


class ContractError(ValueError):
    """A contract document or contract object was not accepted."""


# Every contract object checks its own fields when it is built, so an object that
# exists is one ``serialise_*`` may write. ``parse_*`` only turns JSON shapes into
# Python ones (array -> tuple, string -> date) and leaves the value rules to these.


@dataclass(frozen=True)
class CorpusRow:
    """One two-posting transaction exported from the ledger."""

    raw_memo: str
    amount_cents: int
    sign: Sign
    source_account: tuple[str, ...]
    destination_account: tuple[str, ...]
    post_date: datetime.date
    provenance: Literal["observed"] = "observed"

    def __post_init__(self) -> None:
        _text(self.raw_memo, "raw_memo")
        _integer(self.amount_cents, "amount_cents", minimum=1)
        if self.sign not in _SIGNS:
            _fail("sign", f"expected one of {list(_SIGNS)}, got {self.sign!r}")
        _path(self.source_account, "source_account")
        _path(self.destination_account, "destination_account")
        _plain_date(self.post_date, "post_date")
        if self.provenance != _PROVENANCE:
            _fail(
                "provenance",
                f"the corpus contract accepts only {_PROVENANCE!r}, got {self.provenance!r}",
            )


@dataclass(frozen=True)
class CorpusContract:
    rows: tuple[CorpusRow, ...]

    def __post_init__(self) -> None:
        _items(self.rows, "rows", CorpusRow)


@dataclass(frozen=True)
class CoaAccount:
    """One account the ledger opens, with its root category and life span."""

    path: tuple[str, ...]
    root: Root
    open: datetime.date
    close: datetime.date | None
    # The currencies its ``open`` directive allows, in the order written; empty
    # means the directive names none, so any currency is allowed.
    currencies: tuple[str, ...]

    def __post_init__(self) -> None:
        _path(self.path, "path")
        # String check first: the tuple lookup compares the value, and a JSON array
        # or object must raise ContractError, not pass or fail by accident.
        if _text(self.root, "root") not in ROOTS:
            _fail("root", f"expected one of {list(ROOTS)}, got {self.root!r}")
        _plain_date(self.open, "open")
        if self.close is not None:
            _plain_date(self.close, "close")
            if self.close < self.open:
                _fail("close", f"{self.close} is before the open date {self.open}")
        if not isinstance(self.currencies, tuple):
            _fail("currencies", f"expected a tuple, got {type(self.currencies).__name__}")
        for i, currency in enumerate(self.currencies):
            if not _CURRENCY.fullmatch(_text(currency, f"currencies[{i}]")):
                _fail(f"currencies[{i}]", f"not a currency name: {currency!r}")
        if len(set(self.currencies)) != len(self.currencies):
            _fail("currencies", f"a currency is listed twice: {list(self.currencies)}")


@dataclass(frozen=True)
class CoaContract:
    accounts: tuple[CoaAccount, ...]

    def __post_init__(self) -> None:
        _items(self.accounts, "accounts", CoaAccount)
        paths = [account.path for account in self.accounts]
        if len(set(paths)) != len(paths):
            _fail("accounts", "an account is listed twice")


# --- existing: the request (pipeline -> reader) ------------------------------------


@dataclass(frozen=True)
class ExistingSearch:
    """Which entries move ``account`` by exactly this much, between these dates?

    One per searched leg: the source account and, for a transfer, each own-account
    destination. Both dates are inclusive; the pipeline computes them.
    """

    account: tuple[str, ...]
    currency: str
    amount_cents: int
    date_from: datetime.date
    date_to: datetime.date

    def __post_init__(self) -> None:
        _account(self.account, "account")
        _currency(self.currency, "currency")
        _search_amount(self.amount_cents, "amount_cents")
        _window(self.date_from, self.date_to)


@dataclass(frozen=True)
class ScreenWindow:
    """Which of Autobook's entries move ``account`` this way, at any amount?"""

    account: tuple[str, ...]
    currency: str
    sign: ScreenSign
    date_from: datetime.date
    date_to: datetime.date

    def __post_init__(self) -> None:
        _account(self.account, "account")
        _currency(self.currency, "currency")
        if _text(self.sign, "sign") not in _SCREEN_SIGNS:
            _fail("sign", f"expected one of {list(_SCREEN_SIGNS)}, got {self.sign!r}")
        _window(self.date_from, self.date_to)


@dataclass(frozen=True)
class SettlementWindow:
    """Which entries move the settlement ``account`` between these dates?

    Both dates are inclusive; any amount, currency and sign.
    """

    account: tuple[str, ...]
    date_from: datetime.date
    date_to: datetime.date

    def __post_init__(self) -> None:
        _account(self.account, "account")
        _window(self.date_from, self.date_to)


@dataclass(frozen=True)
class ExistingRequest:
    """What the pipeline asks, and what the reader needs to flag trade evidence.

    No field has a default: an account left out by accident would flag fewer
    trades, so less would be checked.
    """

    searches: tuple[ExistingSearch, ...]
    screen_windows: tuple[ScreenWindow, ...]
    # Every configured clearing account, active and retired.
    clearing_accounts: tuple[tuple[str, ...], ...]
    settlement_accounts: tuple[tuple[str, ...], ...]
    known_currencies: tuple[str, ...]
    settlement_windows: tuple[SettlementWindow, ...]

    def __post_init__(self) -> None:
        _items(self.searches, "searches", ExistingSearch)
        _items(self.screen_windows, "screen_windows", ScreenWindow)
        _accounts(self.clearing_accounts, "clearing_accounts")
        _accounts(self.settlement_accounts, "settlement_accounts")
        _currencies(self.known_currencies, "known_currencies")
        _items(self.settlement_windows, "settlement_windows", SettlementWindow)


# --- existing: the answer (reader -> pipeline) -------------------------------------


@dataclass(frozen=True)
class ExistingAmount:
    """A number and its currency as the load gives them.

    The currency is any non-empty text, not only a currency name a ledger file can
    spell: Beancount takes any text from a plugin, and the entry is the ledger's.
    """

    number: str
    currency: str

    def __post_init__(self) -> None:
        _decimal_text(self.number, "number")
        _text(self.currency, "currency", non_empty=True)


@dataclass(frozen=True)
class ExistingCost:
    """A booked lot as the load gives it; the currency as for :class:`ExistingAmount`."""

    number: str
    currency: str
    date: datetime.date
    label: str | None

    def __post_init__(self) -> None:
        _decimal_text(self.number, "number")
        _text(self.currency, "currency", non_empty=True)
        _plain_date(self.date, "date")
        _optional_text(self.label, "label")


@dataclass(frozen=True)
class ExistingPosting:
    # The account as the load gives it, split at ":": each component is any
    # non-empty text. The reader never writes a component holding ":".
    account: tuple[str, ...]
    flag: str | None
    units: ExistingAmount
    cost: ExistingCost | None
    price: ExistingAmount | None

    def __post_init__(self) -> None:
        _path(self.account, "account")
        _optional_text(self.flag, "flag")
        _instance(self.units, "units", ExistingAmount)
        if self.cost is not None:
            _instance(self.cost, "cost", ExistingCost)
        if self.price is not None:
            _instance(self.price, "price", ExistingAmount)

    @property
    def moves(self) -> bool:
        """Whether the posting moves its account: only non-zero units do."""
        # Building from text and comparing are exact in any decimal context.
        return Decimal(self.units.number) != 0


@dataclass(frozen=True)
class ExistingEntry:
    """A transaction as the ledger loaded it: every field the content hash covers.

    ``flag``, ``payee`` and ``narration`` are each any text, or None where the entry
    has none. Beancount's types allow that, and a plugin can add a transaction with
    no flag or no narration; it is the ledger's like any other, so it is carried as
    loaded.
    """

    date: datetime.date
    flag: str | None
    payee: str | None
    narration: str | None
    tags: tuple[str, ...]
    links: tuple[str, ...]
    postings: tuple[ExistingPosting, ...]

    def __post_init__(self) -> None:
        _plain_date(self.date, "date")
        _optional_text(self.flag, "flag")
        _optional_text(self.payee, "payee")
        _optional_text(self.narration, "narration")
        _texts(self.tags, "tags")
        _texts(self.links, "links")
        _items(self.postings, "postings", ExistingPosting)

    def moves(self, account: tuple[str, ...]) -> bool:
        """Whether a posting moves ``account``, even if the postings net to zero."""
        return any(posting.account == account and posting.moves for posting in self.postings)


@dataclass(frozen=True)
class NetMovement:
    """The sum of one entry's postings in one account and currency.

    The account and currency are a posting's, so they are checked as a posting's
    are (:class:`ExistingPosting`, :class:`ExistingAmount`).
    """

    account: tuple[str, ...]
    currency: str
    amount: str

    def __post_init__(self) -> None:
        _path(self.account, "account")
        _text(self.currency, "currency", non_empty=True)
        _decimal_text(self.amount, "amount")


@dataclass(frozen=True)
class ExistingId:
    """An entry carrying an ``autobook-id``; ``count`` is how many carry that one.

    ``file`` and ``line`` are where the load says the entry is. An entry a plugin
    adds has whatever position the plugin gave it: Beancount's own convention for
    one is a name such as ``<plugin>`` and a line of 0 or -1, and a plugin may give
    none. So ``line`` is any integer, and either is null where the load carries no
    file name or no integer line; the entry is listed all the same.
    """

    autobook_id: str
    file: str | None
    line: int | None
    count: int
    entry: ExistingEntry

    def __post_init__(self) -> None:
        _proposal_id(self.autobook_id, "autobook_id")
        _position(self.file, self.line)
        _integer(self.count, "count", minimum=1)
        _instance(self.entry, "entry", ExistingEntry)


@dataclass(frozen=True)
class Candidate:
    """An entry that matches a search, or that moves a settlement account in a window.

    Claim-blind: the pipeline applies claims.
    """

    # The entry's ``autobook-id`` if it has one, otherwise its content hash.
    claim_key: str
    content_hash: str
    # What an approval binds to: the same value as the content hash.
    review_fingerprint: str
    entry: ExistingEntry
    # Every account and currency the entry has a posting in.
    net_movements: tuple[NetMovement, ...]
    # Whether a cash line may not take the entry (proposal 0005 section 18.1). The
    # reader decides it from the request's inputs, which the entry does not carry.
    trade_evidence: bool

    def __post_init__(self) -> None:
        _digest(self.content_hash, "content_hash")
        _digest(self.review_fingerprint, "review_fingerprint")
        if self.review_fingerprint != self.content_hash:
            _fail("review_fingerprint", "differs from the content hash")
        if _text(self.claim_key, "claim_key") != self.content_hash:
            _proposal_id(self.claim_key, "claim_key")
        _instance(self.entry, "entry", ExistingEntry)
        _items(self.net_movements, "net_movements", NetMovement)
        keys = [(movement.account, movement.currency) for movement in self.net_movements]
        if len(set(keys)) != len(keys):
            _fail("net_movements", "an account and currency is listed twice")
        _flag(self.trade_evidence, "trade_evidence")


@dataclass(frozen=True)
class SearchResult:
    search: ExistingSearch
    candidates: tuple[Candidate, ...]

    def __post_init__(self) -> None:
        _instance(self.search, "search", ExistingSearch)
        _items(self.candidates, "candidates", Candidate)
        wanted = decimal_cents(self.search.amount_cents)
        searched = (self.search.account, self.search.currency)
        for i, candidate in enumerate(self.candidates):
            # Decimal comparison is exact; multiplying the text by 100 would round
            # to the caller's context.
            if not any(
                (movement.account, movement.currency) == searched
                and Decimal(movement.amount) == wanted
                for movement in candidate.net_movements
            ):
                _fail(f"candidates[{i}]", "does not move the searched account by the amount")


@dataclass(frozen=True)
class Occurrence:
    """One entry the screen found. A copied entry appears once per copy."""

    autobook_id: str
    review_fingerprint: str
    count: int

    def __post_init__(self) -> None:
        _proposal_id(self.autobook_id, "autobook_id")
        _digest(self.review_fingerprint, "review_fingerprint")
        _integer(self.count, "count", minimum=1)


@dataclass(frozen=True)
class ScreenResult:
    window: ScreenWindow
    occurrences: tuple[Occurrence, ...]

    def __post_init__(self) -> None:
        _instance(self.window, "window", ScreenWindow)
        _items(self.occurrences, "occurrences", Occurrence)


@dataclass(frozen=True)
class SettlementResult:
    """Every entry that moves the window's account in it, trade evidence or not."""

    window: SettlementWindow
    entries: tuple[Candidate, ...]

    def __post_init__(self) -> None:
        _instance(self.window, "window", SettlementWindow)
        _items(self.entries, "entries", Candidate)
        for i, found in enumerate(self.entries):
            if not self.window.date_from <= found.entry.date <= self.window.date_to:
                _fail(f"entries[{i}]", "is dated outside the window")
            if not found.entry.moves(self.window.account):
                _fail(f"entries[{i}]", "does not move the window's account")


@dataclass(frozen=True)
class ExistingRootNames:
    """What the main file names the five root categories."""

    assets: str
    liabilities: str
    equity: str
    income: str
    expenses: str

    def __post_init__(self) -> None:
        for root in ROOTS:
            _text(getattr(self, root), root, non_empty=True)


@dataclass(frozen=True)
class ExistingFile:
    path: str
    sha256: str

    def __post_init__(self) -> None:
        _text(self.path, "path", non_empty=True)
        _digest(self.sha256, "sha256")


@dataclass(frozen=True)
class Bookmark:
    """A statement account reconciled with the bank through the end of ``through_date``.

    The newest valid ``custom "autobook-reconciled"`` directive of the account and
    currency (proposal 0005 section 11.3). Both balances are signed: what the bank
    stated, and what the ledger held then, which differs by the postings in transit.
    ``in_transit`` holds their canonical identities as the directive writes them.
    ``file`` and ``line`` are as for :class:`ExistingId`.
    """

    account: tuple[str, ...]
    currency: str
    through_date: datetime.date
    bank_balance_cents: int
    ledger_balance_cents: int
    in_transit: tuple[str, ...]
    statement_sha256: str
    file: str | None
    line: int | None

    def __post_init__(self) -> None:
        _account(self.account, "account")
        _text(self.currency, "currency", non_empty=True)
        _plain_date(self.through_date, "through_date")
        _integer(self.bank_balance_cents, "bank_balance_cents")
        _integer(self.ledger_balance_cents, "ledger_balance_cents")
        _texts(self.in_transit, "in_transit")
        for i, identity in enumerate(self.in_transit):
            if not is_identity(identity):
                _fail(f"in_transit[{i}]", f"not a canonical identity: {identity!r}")
        _digest(self.statement_sha256, "statement_sha256")
        _position(self.file, self.line)


# Why a ``custom "autobook-reconciled"`` directive does not count (proposal 0005
# section 11.3). "tie": two different ones share an account, currency and date.
BookmarkFault = Literal[
    "not an account and an amount",
    "not a statement account",
    "account not open on this date",
    "currency not allowed by the account's open",
    "bank balance is not whole cents",
    "autobook-ledger-balance is missing or not whole cents in the directive's currency",
    "autobook-statement is missing or not 64 lowercase hex digits",
    "autobook-in-transit is not canonical identities",
    "tie",
]


@dataclass(frozen=True)
class InvalidBookmark:
    """An ``autobook-reconciled`` directive that does not count, and why.

    ``file`` and ``line`` are as for :class:`ExistingId`.
    """

    file: str | None
    line: int | None
    reason: BookmarkFault

    def __post_init__(self) -> None:
        _position(self.file, self.line)
        if _text(self.reason, "reason") not in get_args(BookmarkFault):
            _fail(
                "reason",
                f"expected one of {list(get_args(BookmarkFault))}, got {self.reason!r}",
            )


@dataclass(frozen=True)
class ExistingContract:
    """What is already in the ledger, for one request."""

    root_names: ExistingRootNames
    files: tuple[ExistingFile, ...]
    errors: tuple[str, ...]
    ids: tuple[ExistingId, ...]
    # One per search, screen window and settlement window, in the request's order.
    candidates: tuple[SearchResult, ...]
    screen: tuple[ScreenResult, ...]
    settlement: tuple[SettlementResult, ...]
    # One per account and currency that has one, and every directive that does not
    # count. Neither depends on the request.
    bookmarks: tuple[Bookmark, ...]
    invalid_bookmarks: tuple[InvalidBookmark, ...]

    def __post_init__(self) -> None:
        _instance(self.root_names, "root_names", ExistingRootNames)
        _items(self.files, "files", ExistingFile)
        _texts(self.errors, "errors")
        # Beancount drops an entry it cannot load, so a contract from a load with
        # errors would be silently incomplete: it is never built, so never accepted.
        if self.errors:
            _fail("errors", "the contract is built only from a load with no errors")
        _items(self.ids, "ids", ExistingId)
        _items(self.candidates, "candidates", SearchResult)
        _items(self.screen, "screen", ScreenResult)
        _items(self.settlement, "settlement", SettlementResult)
        _items(self.bookmarks, "bookmarks", Bookmark)
        _items(self.invalid_bookmarks, "invalid_bookmarks", InvalidBookmark)
        marked = {(mark.account, mark.currency) for mark in self.bookmarks}
        if len(marked) != len(self.bookmarks):
            _fail("bookmarks", "an account and currency is listed twice")
        counts = Counter(found.autobook_id for found in self.ids)
        for i, found in enumerate(self.ids):
            if found.count != counts[found.autobook_id]:
                _fail(f"ids[{i}].count", "is not the number of entries listed with the ID")
        # A claim key that is an ID makes the candidate Autobook's entry, so it must
        # be an entry ids lists under that ID; otherwise a hand-written entry could
        # be given an ID it does not carry.
        listed = {(found.autobook_id, found.entry) for found in self.ids}
        carried = [
            (f"candidates[{i}].candidates[{j}]", candidate)
            for i, searched in enumerate(self.candidates)
            for j, candidate in enumerate(searched.candidates)
        ] + [
            (f"settlement[{i}].entries[{j}]", candidate)
            for i, moved in enumerate(self.settlement)
            for j, candidate in enumerate(moved.entries)
        ]
        for where, candidate in carried:
            key = candidate.claim_key
            if key != candidate.content_hash and (key, candidate.entry) not in listed:
                _fail(f"{where}.claim_key", "is not the ID of an entry listed in ids")
        for i, result in enumerate(self.screen):
            for j, seen in enumerate(result.occurrences):
                if seen.count != counts[seen.autobook_id]:
                    _fail(f"screen[{i}].occurrences[{j}]", "its ID or count is not as in ids")


# --- validation helpers ------------------------------------------------------------


def _fail(where: str, message: str) -> NoReturn:
    raise ContractError(f"{where}: {message}")


def _mapping(value: object, where: str, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(where, f"expected a JSON object, got {type(value).__name__}")
    found = set(value)
    missing = [key for key in keys if key not in found]
    unknown = sorted(str(key) for key in found - set(keys))
    if missing:
        _fail(where, f"missing field(s): {', '.join(missing)}")
    if unknown:
        _fail(where, f"unknown field(s): {', '.join(unknown)}")
    return value


def _header(document: object, name: str, version: int, *body: str) -> dict[str, Any]:
    mapping = _mapping(document, name, ("contract", "version", *body))
    if mapping["contract"] != name:
        _fail(name, f"contract name is {mapping['contract']!r}, expected {name!r}")
    found = mapping["version"]
    # `type(...) is int` on purpose: True == 1 and 1.0 == 1, neither is a version.
    if type(found) is not int or found != version:
        _fail(name, f"unsupported version {found!r}; this code reads version {version}")
    return mapping


def _text(value: object, where: str, *, non_empty: bool = False) -> str:
    if not isinstance(value, str):
        _fail(where, f"expected a string, got {type(value).__name__}")
    if non_empty and not value:
        _fail(where, "must not be empty")
    return value


def _integer(value: object, where: str, *, minimum: int | None = None) -> int:
    # bool is a subclass of int, so isinstance() would let True through.
    if type(value) is not int:
        _fail(where, f"expected an integer, got {type(value).__name__}")
    if minimum is not None and value < minimum:
        _fail(where, f"must be at least {minimum}, got {value}")
    return value


def _flag(value: object, where: str) -> bool:
    if type(value) is not bool:
        _fail(where, f"expected true or false, got {type(value).__name__}")
    return value


def _path(value: object, where: str) -> None:
    # A str is itself a sequence, so without the tuple check "Aktiva" would pass
    # as the six components "A", "k", "t", ... and be written that way.
    if not isinstance(value, tuple) or not value:
        _fail(where, "an account is a non-empty tuple of path components")
    for i, part in enumerate(value):
        _text(part, f"{where}[{i}]", non_empty=True)


def _items(value: object, where: str, kind: type) -> None:
    if not isinstance(value, tuple):
        _fail(where, f"expected a tuple, got {type(value).__name__}")
    for i, item in enumerate(value):
        if type(item) is not kind:
            _fail(f"{where}[{i}]", f"expected a {kind.__name__}, got {type(item).__name__}")


def _account(value: tuple[str, ...], where: str) -> None:
    """A canonical account path: ``_path``, and no component containing ``:``."""
    _path(value, where)
    for i, part in enumerate(value):
        if ":" in part:
            _fail(f"{where}[{i}]", f"a component may not contain ':': {part!r}")


def _currency(value: object, where: str) -> None:
    if not _CURRENCY.fullmatch(_text(value, where)):
        _fail(where, f"not a currency name: {value!r}")


def _accounts(value: object, where: str) -> None:
    if not isinstance(value, tuple):
        _fail(where, f"expected a tuple, got {type(value).__name__}")
    for i, account in enumerate(value):
        _account(account, f"{where}[{i}]")


def _currencies(value: object, where: str) -> None:
    if not isinstance(value, tuple):
        _fail(where, f"expected a tuple, got {type(value).__name__}")
    for i, currency in enumerate(value):
        _currency(currency, f"{where}[{i}]")


def _optional_text(value: object, where: str) -> None:
    if value is not None:
        _text(value, where)


def _texts(value: object, where: str) -> None:
    if not isinstance(value, tuple):
        _fail(where, f"expected a tuple, got {type(value).__name__}")
    for i, item in enumerate(value):
        _text(item, f"{where}[{i}]")


def _search_amount(value: object, where: str) -> None:
    if type(value) is not int:
        _fail(where, f"expected an integer, got {type(value).__name__}")
    if value == 0 or not -_SEARCH_LIMIT <= value <= _SEARCH_LIMIT:
        _fail(where, f"must be non-zero and within +/-{_SEARCH_LIMIT}, got {value}")


def _decimal_text(value: object, where: str) -> None:
    text = _text(value, where)
    if not _DECIMAL_TEXT.fullmatch(text):
        _fail(where, f"not a decimal number: {value!r}")
    # The pattern allows an exponent of any length; Decimal cannot hold one beyond
    # its limits (about 10**18). Building it is exact in every context, but whether
    # such text raises or becomes NaN is the context's choice, so it is built here
    # under a fixed one. Text that passes builds exactly in any context.
    with decimal.localcontext(_TEXT_CONTEXT):
        try:
            Decimal(text)
        except decimal.InvalidOperation:
            _fail(where, f"not a number Decimal can hold: {text[:40]!r}")


def decimal_cents(cents: int) -> Decimal:
    """``cents`` as a Decimal amount, such as ``-10.00`` for -1000.

    Built from digits and exponent, so it is exact whatever the caller's decimal
    context is. Comparing a Decimal with it is exact too; multiplying the Decimal by
    100 instead would round to the context.
    """
    sign, digits, _ = Decimal(cents).as_tuple()
    return Decimal((sign, digits, -2))


def _position(file: object, line: object) -> None:
    """Where the load says a directive is; either part is None where it gives none."""
    _optional_text(file, "file")
    # bool is a subclass of int, so isinstance() would let True through.
    if line is not None and type(line) is not int:
        _fail("line", f"expected an integer or null, got {type(line).__name__}")


def is_identity(text: str) -> bool:
    """Whether ``text`` is a canonical identity (proposal 0005 section 8.2).

    The content hash of a hand-written entry, or the ``autobook-id`` of an entry
    Autobook created.
    """
    return bool(PROPOSAL_ID.fullmatch(text) or _SHA256.fullmatch(text))


def _proposal_id(value: object, where: str) -> None:
    if not PROPOSAL_ID.fullmatch(_text(value, where)):
        _fail(where, f"not an Autobook ID: {value!r}")


def _digest(value: object, where: str) -> None:
    if not _SHA256.fullmatch(_text(value, where)):
        _fail(where, "expected 64 lowercase hex digits")


def _window(date_from: datetime.date, date_to: datetime.date) -> None:
    _plain_date(date_from, "date_from")
    _plain_date(date_to, "date_to")
    if date_to < date_from:
        _fail("date_to", f"{date_to} is before date_from {date_from}")


def _instance(value: object, where: str, kind: type) -> None:
    if type(value) is not kind:
        _fail(where, f"expected a {kind.__name__}, got {type(value).__name__}")


def _components(value: object, where: str) -> tuple[str, ...]:
    """A JSON array of path components as a tuple; the object checks the parts."""
    if not isinstance(value, list):
        _fail(where, "an account is a non-empty list of path components")
    return tuple(value)


def _build(where: str, factory: Callable[..., _T], **fields: object) -> _T:
    """Construct a contract object, naming the document location on failure."""
    try:
        return factory(**fields)
    except ContractError as exc:
        raise ContractError(f"{where}.{exc}") from None


def _date(value: object, where: str) -> datetime.date:
    text = _text(value, where)
    # fromisoformat() alone also takes "20260102" and "2026-W01-5" on 3.11+.
    if not _ISO_DATE.fullmatch(text):
        _fail(where, f"expected YYYY-MM-DD, got {text!r}")
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        _fail(where, f"not a calendar date: {text!r}")


def _plain_date(value: object, where: str) -> None:
    # datetime is a subclass of date and would serialise with a time part.
    if type(value) is not datetime.date:
        _fail(where, f"expected a date, got {type(value).__name__}")


def _list(value: object, where: str) -> list[Any]:
    if not isinstance(value, list):
        _fail(where, f"expected a JSON array, got {type(value).__name__}")
    return value


# --- corpus -----------------------------------------------------------------------

_ROW_KEYS: Final = (
    "raw_memo",
    "amount_cents",
    "sign",
    "source_account",
    "destination_account",
    "post_date",
    "provenance",
)


def parse_corpus(document: object) -> CorpusContract:
    """Validate a decoded ``corpus`` document and return it as an object."""
    body = _header(document, CORPUS_NAME, CORPUS_VERSION, "rows")
    rows: list[CorpusRow] = []
    for i, raw in enumerate(_list(body["rows"], "corpus.rows")):
        where = f"corpus.rows[{i}]"
        row = _mapping(raw, where, _ROW_KEYS)
        rows.append(
            _build(
                where,
                CorpusRow,
                raw_memo=row["raw_memo"],
                amount_cents=row["amount_cents"],
                sign=row["sign"],
                source_account=_components(row["source_account"], f"{where}.source_account"),
                destination_account=_components(
                    row["destination_account"], f"{where}.destination_account"
                ),
                post_date=_date(row["post_date"], f"{where}.post_date"),
                provenance=row["provenance"],
            )
        )
    return CorpusContract(rows=tuple(rows))


def serialise_corpus(corpus: CorpusContract) -> dict[str, Any]:
    """The canonical document for ``corpus``; ``parse_corpus`` reads it back."""
    return {
        "contract": CORPUS_NAME,
        "version": CORPUS_VERSION,
        "rows": [
            {
                "raw_memo": row.raw_memo,
                "amount_cents": row.amount_cents,
                "sign": row.sign,
                "source_account": list(row.source_account),
                "destination_account": list(row.destination_account),
                "post_date": row.post_date.isoformat(),
                "provenance": row.provenance,
            }
            for row in corpus.rows
        ],
    }


def corpus_to_json(corpus: CorpusContract) -> str:
    return json.dumps(serialise_corpus(corpus), ensure_ascii=False)


def corpus_from_json(text: str) -> CorpusContract:
    return parse_corpus(_decode(text, CORPUS_NAME))


# --- coa --------------------------------------------------------------------------

_ACCOUNT_KEYS: Final = ("path", "root", "open", "close", "currencies")


def parse_coa(document: object) -> CoaContract:
    """Validate a decoded ``coa`` document and return it as an object."""
    body = _header(document, COA_NAME, COA_VERSION, "accounts")
    accounts: list[CoaAccount] = []
    for i, raw in enumerate(_list(body["accounts"], "coa.accounts")):
        where = f"coa.accounts[{i}]"
        account = _mapping(raw, where, _ACCOUNT_KEYS)
        close = account["close"]
        accounts.append(
            _build(
                where,
                CoaAccount,
                path=_components(account["path"], f"{where}.path"),
                root=account["root"],
                open=_date(account["open"], f"{where}.open"),
                close=None if close is None else _date(close, f"{where}.close"),
                currencies=tuple(_list(account["currencies"], f"{where}.currencies")),
            )
        )
    return CoaContract(accounts=tuple(accounts))


def serialise_coa(coa: CoaContract) -> dict[str, Any]:
    """The canonical document for ``coa``; ``parse_coa`` reads it back."""
    return {
        "contract": COA_NAME,
        "version": COA_VERSION,
        "accounts": [
            {
                "path": list(account.path),
                "root": account.root,
                "open": account.open.isoformat(),
                "close": None if account.close is None else account.close.isoformat(),
                "currencies": list(account.currencies),
            }
            for account in coa.accounts
        ],
    }


def coa_to_json(coa: CoaContract) -> str:
    return json.dumps(serialise_coa(coa), ensure_ascii=False)


def coa_from_json(text: str) -> CoaContract:
    return parse_coa(_decode(text, COA_NAME))


# --- existing ---------------------------------------------------------------------

_EXISTING_KEYS: Final = (
    "root_names",
    "files",
    "errors",
    "ids",
    "candidates",
    "screen",
    "settlement",
    "bookmarks",
    "invalid_bookmarks",
)
_FILE_KEYS: Final = ("path", "sha256")
_ID_KEYS: Final = ("autobook_id", "file", "line", "count", "entry")
_ENTRY_KEYS: Final = ("date", "flag", "payee", "narration", "tags", "links", "postings")
_POSTING_KEYS: Final = ("account", "flag", "units", "cost", "price")
_AMOUNT_KEYS: Final = ("number", "currency")
_COST_KEYS: Final = ("number", "currency", "date", "label")
_MOVEMENT_KEYS: Final = ("account", "currency", "amount")
_CANDIDATE_KEYS: Final = (
    "claim_key",
    "content_hash",
    "review_fingerprint",
    "entry",
    "net_movements",
    "trade_evidence",
)
_SEARCH_KEYS: Final = ("account", "currency", "amount_cents", "date_from", "date_to")
_WINDOW_KEYS: Final = ("account", "currency", "sign", "date_from", "date_to")
_OCCURRENCE_KEYS: Final = ("autobook_id", "review_fingerprint", "count")
_SETTLEMENT_WINDOW_KEYS: Final = ("account", "date_from", "date_to")
_BOOKMARK_KEYS: Final = (
    "account",
    "currency",
    "through_date",
    "bank_balance_cents",
    "ledger_balance_cents",
    "in_transit",
    "statement_sha256",
    "file",
    "line",
)
_INVALID_BOOKMARK_KEYS: Final = ("file", "line", "reason")


def parse_existing(document: object) -> ExistingContract:
    """Validate a decoded ``existing`` document and return it as an object."""
    body = _header(document, EXISTING_NAME, EXISTING_VERSION, *_EXISTING_KEYS)
    where = EXISTING_NAME
    roots = _mapping(body["root_names"], f"{where}.root_names", ROOTS)
    return _build(
        where,
        ExistingContract,
        root_names=_build(f"{where}.root_names", ExistingRootNames, **roots),
        files=_each(body["files"], f"{where}.files", _parse_file),
        errors=tuple(_list(body["errors"], f"{where}.errors")),
        ids=_each(body["ids"], f"{where}.ids", _parse_id),
        candidates=_each(body["candidates"], f"{where}.candidates", _parse_search_result),
        screen=_each(body["screen"], f"{where}.screen", _parse_screen_result),
        settlement=_each(body["settlement"], f"{where}.settlement", _parse_settlement_result),
        bookmarks=_each(body["bookmarks"], f"{where}.bookmarks", _parse_bookmark),
        invalid_bookmarks=_each(
            body["invalid_bookmarks"], f"{where}.invalid_bookmarks", _parse_invalid_bookmark
        ),
    )


def _each(value: object, where: str, parse: Callable[[object, str], _T]) -> tuple[_T, ...]:
    return tuple(parse(item, f"{where}[{i}]") for i, item in enumerate(_list(value, where)))


def _parse_file(raw: object, where: str) -> ExistingFile:
    return _build(where, ExistingFile, **_mapping(raw, where, _FILE_KEYS))


def _parse_id(raw: object, where: str) -> ExistingId:
    found = _mapping(raw, where, _ID_KEYS)
    entry = _parse_entry(found["entry"], f"{where}.entry")
    return _build(where, ExistingId, **{**found, "entry": entry})


def _parse_entry(raw: object, where: str) -> ExistingEntry:
    entry = _mapping(raw, where, _ENTRY_KEYS)
    return _build(
        where,
        ExistingEntry,
        date=_date(entry["date"], f"{where}.date"),
        flag=entry["flag"],
        payee=entry["payee"],
        narration=entry["narration"],
        tags=tuple(_list(entry["tags"], f"{where}.tags")),
        links=tuple(_list(entry["links"], f"{where}.links")),
        postings=_each(entry["postings"], f"{where}.postings", _parse_posting),
    )


def _parse_posting(raw: object, where: str) -> ExistingPosting:
    posting = _mapping(raw, where, _POSTING_KEYS)
    cost, price = posting["cost"], posting["price"]
    return _build(
        where,
        ExistingPosting,
        account=_components(posting["account"], f"{where}.account"),
        flag=posting["flag"],
        units=_parse_amount(posting["units"], f"{where}.units"),
        cost=None if cost is None else _parse_cost(cost, f"{where}.cost"),
        price=None if price is None else _parse_amount(price, f"{where}.price"),
    )


def _parse_amount(raw: object, where: str) -> ExistingAmount:
    return _build(where, ExistingAmount, **_mapping(raw, where, _AMOUNT_KEYS))


def _parse_cost(raw: object, where: str) -> ExistingCost:
    cost = _mapping(raw, where, _COST_KEYS)
    date = _date(cost["date"], f"{where}.date")
    return _build(where, ExistingCost, **{**cost, "date": date})


def _parse_movement(raw: object, where: str) -> NetMovement:
    movement = _mapping(raw, where, _MOVEMENT_KEYS)
    account = _components(movement["account"], f"{where}.account")
    return _build(where, NetMovement, **{**movement, "account": account})


def _parse_candidate(raw: object, where: str) -> Candidate:
    candidate = _mapping(raw, where, _CANDIDATE_KEYS)
    return _build(
        where,
        Candidate,
        claim_key=candidate["claim_key"],
        content_hash=candidate["content_hash"],
        review_fingerprint=candidate["review_fingerprint"],
        entry=_parse_entry(candidate["entry"], f"{where}.entry"),
        net_movements=_each(
            candidate["net_movements"], f"{where}.net_movements", _parse_movement
        ),
        trade_evidence=candidate["trade_evidence"],
    )


def _parse_search_result(raw: object, where: str) -> SearchResult:
    result = _mapping(raw, where, ("search", "candidates"))
    at = f"{where}.search"
    search = _mapping(result["search"], at, _SEARCH_KEYS)
    return _build(
        where,
        SearchResult,
        search=_build(
            at,
            ExistingSearch,
            account=_components(search["account"], f"{at}.account"),
            currency=search["currency"],
            amount_cents=search["amount_cents"],
            date_from=_date(search["date_from"], f"{at}.date_from"),
            date_to=_date(search["date_to"], f"{at}.date_to"),
        ),
        candidates=_each(result["candidates"], f"{where}.candidates", _parse_candidate),
    )


def _parse_screen_result(raw: object, where: str) -> ScreenResult:
    result = _mapping(raw, where, ("window", "occurrences"))
    at = f"{where}.window"
    window = _mapping(result["window"], at, _WINDOW_KEYS)
    return _build(
        where,
        ScreenResult,
        window=_build(
            at,
            ScreenWindow,
            account=_components(window["account"], f"{at}.account"),
            currency=window["currency"],
            sign=window["sign"],
            date_from=_date(window["date_from"], f"{at}.date_from"),
            date_to=_date(window["date_to"], f"{at}.date_to"),
        ),
        occurrences=_each(result["occurrences"], f"{where}.occurrences", _parse_occurrence),
    )


def _parse_occurrence(raw: object, where: str) -> Occurrence:
    return _build(where, Occurrence, **_mapping(raw, where, _OCCURRENCE_KEYS))


def _parse_settlement_result(raw: object, where: str) -> SettlementResult:
    result = _mapping(raw, where, ("window", "entries"))
    at = f"{where}.window"
    window = _mapping(result["window"], at, _SETTLEMENT_WINDOW_KEYS)
    return _build(
        where,
        SettlementResult,
        window=_build(
            at,
            SettlementWindow,
            account=_components(window["account"], f"{at}.account"),
            date_from=_date(window["date_from"], f"{at}.date_from"),
            date_to=_date(window["date_to"], f"{at}.date_to"),
        ),
        entries=_each(result["entries"], f"{where}.entries", _parse_candidate),
    )


def _parse_bookmark(raw: object, where: str) -> Bookmark:
    mark = _mapping(raw, where, _BOOKMARK_KEYS)
    return _build(
        where,
        Bookmark,
        **{
            **mark,
            "account": _components(mark["account"], f"{where}.account"),
            "through_date": _date(mark["through_date"], f"{where}.through_date"),
            "in_transit": tuple(_list(mark["in_transit"], f"{where}.in_transit")),
        },
    )


def _parse_invalid_bookmark(raw: object, where: str) -> InvalidBookmark:
    return _build(where, InvalidBookmark, **_mapping(raw, where, _INVALID_BOOKMARK_KEYS))


def serialise_existing(existing: ExistingContract) -> dict[str, Any]:
    """The canonical document for ``existing``; ``parse_existing`` reads it back."""
    roots = existing.root_names
    return {
        "contract": EXISTING_NAME,
        "version": EXISTING_VERSION,
        "root_names": {root: getattr(roots, root) for root in ROOTS},
        "files": [{"path": file.path, "sha256": file.sha256} for file in existing.files],
        "errors": list(existing.errors),
        "ids": [
            {
                "autobook_id": found.autobook_id,
                "file": found.file,
                "line": found.line,
                "count": found.count,
                "entry": _entry_document(found.entry),
            }
            for found in existing.ids
        ],
        "candidates": [
            {
                "search": {
                    "account": list(result.search.account),
                    "currency": result.search.currency,
                    "amount_cents": result.search.amount_cents,
                    "date_from": result.search.date_from.isoformat(),
                    "date_to": result.search.date_to.isoformat(),
                },
                "candidates": [_candidate_document(found) for found in result.candidates],
            }
            for result in existing.candidates
        ],
        "screen": [
            {
                "window": {
                    "account": list(result.window.account),
                    "currency": result.window.currency,
                    "sign": result.window.sign,
                    "date_from": result.window.date_from.isoformat(),
                    "date_to": result.window.date_to.isoformat(),
                },
                "occurrences": [
                    {
                        "autobook_id": seen.autobook_id,
                        "review_fingerprint": seen.review_fingerprint,
                        "count": seen.count,
                    }
                    for seen in result.occurrences
                ],
            }
            for result in existing.screen
        ],
        "settlement": [
            {
                "window": {
                    "account": list(result.window.account),
                    "date_from": result.window.date_from.isoformat(),
                    "date_to": result.window.date_to.isoformat(),
                },
                "entries": [_candidate_document(found) for found in result.entries],
            }
            for result in existing.settlement
        ],
        "bookmarks": [
            {
                "account": list(mark.account),
                "currency": mark.currency,
                "through_date": mark.through_date.isoformat(),
                "bank_balance_cents": mark.bank_balance_cents,
                "ledger_balance_cents": mark.ledger_balance_cents,
                "in_transit": list(mark.in_transit),
                "statement_sha256": mark.statement_sha256,
                "file": mark.file,
                "line": mark.line,
            }
            for mark in existing.bookmarks
        ],
        "invalid_bookmarks": [
            {"file": bad.file, "line": bad.line, "reason": bad.reason}
            for bad in existing.invalid_bookmarks
        ],
    }


def _candidate_document(candidate: Candidate) -> dict[str, Any]:
    return {
        "claim_key": candidate.claim_key,
        "content_hash": candidate.content_hash,
        "review_fingerprint": candidate.review_fingerprint,
        "entry": _entry_document(candidate.entry),
        "net_movements": [
            {
                "account": list(movement.account),
                "currency": movement.currency,
                "amount": movement.amount,
            }
            for movement in candidate.net_movements
        ],
        "trade_evidence": candidate.trade_evidence,
    }


def _entry_document(entry: ExistingEntry) -> dict[str, Any]:
    return {
        "date": entry.date.isoformat(),
        "flag": entry.flag,
        "payee": entry.payee,
        "narration": entry.narration,
        "tags": list(entry.tags),
        "links": list(entry.links),
        "postings": [_posting_document(posting) for posting in entry.postings],
    }


def _posting_document(posting: ExistingPosting) -> dict[str, Any]:
    cost = posting.cost
    return {
        "account": list(posting.account),
        "flag": posting.flag,
        "units": _amount_document(posting.units),
        "cost": None
        if cost is None
        else {
            "number": cost.number,
            "currency": cost.currency,
            "date": cost.date.isoformat(),
            "label": cost.label,
        },
        "price": None if posting.price is None else _amount_document(posting.price),
    }


def _amount_document(amount: ExistingAmount) -> dict[str, Any]:
    return {"number": amount.number, "currency": amount.currency}


def existing_to_json(existing: ExistingContract) -> str:
    return json.dumps(serialise_existing(existing), ensure_ascii=False)


def existing_from_json(text: str) -> ExistingContract:
    return parse_existing(_decode(text, EXISTING_NAME))


def _decode(text: str, name: str) -> object:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ContractError(f"{name}: not valid JSON: {exc}") from exc
