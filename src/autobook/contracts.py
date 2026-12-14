"""The versioned JSON contracts between the ledger package and the pipeline.

Building block: the "JSON contracts" of ch.5 section 5.1
(`docs/design/architecture/05-building-block-view.md`) and proposal 0005 section 4.4.
This module defines the two ledger -> pipeline contracts the corpus export needs,
``corpus`` and ``coa``. ``existing``, ``apply-in`` and ``apply-out`` arrive with the
steps that use them.

**Standard library only, and never ``beancount``.** The pipeline imports this
module; only the ledger package (``autobook.book``) imports Beancount.

Wire shape. A document is a JSON object that carries its ``contract`` name and an
integer ``version``; a reader accepts only a name and version it knows::

    {"contract": "corpus", "version": 1, "rows": [...]}
    {"contract": "coa", "version": 2, "accounts": [...]}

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
"""

from __future__ import annotations

import datetime
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal, NoReturn, TypeVar

__all__ = [
    "COA_NAME",
    "COA_VERSION",
    "CORPUS_NAME",
    "CORPUS_VERSION",
    "ROOTS",
    "CoaAccount",
    "CoaContract",
    "ContractError",
    "CorpusContract",
    "CorpusRow",
    "Sign",
    "coa_from_json",
    "coa_to_json",
    "corpus_from_json",
    "corpus_to_json",
    "parse_coa",
    "parse_corpus",
    "serialise_coa",
    "serialise_corpus",
]

CORPUS_NAME: Final = "corpus"
CORPUS_VERSION: Final = 1
COA_NAME: Final = "coa"
# Version 2 replaced the GnuCash shape (type, placeholder, commodity, fraction)
# with what a Beancount ledger declares (proposal 0005 section 4.4).
COA_VERSION: Final = 2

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
        _cents(self.amount_cents, "amount_cents", minimum=1)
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


def _header(document: object, name: str, version: int, body: str) -> dict[str, Any]:
    mapping = _mapping(document, name, ("contract", "version", body))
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


def _cents(value: object, where: str, *, minimum: int) -> int:
    # bool is a subclass of int, so isinstance() would let True through.
    if type(value) is not int:
        _fail(where, f"expected an integer, got {type(value).__name__}")
    if value < minimum:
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


def _decode(text: str, name: str) -> object:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ContractError(f"{name}: not valid JSON: {exc}") from exc
