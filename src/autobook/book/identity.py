"""The content hash of a loaded transaction: its identity and its review fingerprint.

Building block: the reader (ch.5 section 5.3). Design: proposal 0005 section 8.2
(a matched hand-written entry is identified by its content hash) and section 18.1
(approvals bind to the review fingerprint of the entry the review showed).

The two are the same value. Both cover date, flag, payee, narration, tags, links
and postings, and neither covers metadata or the entry's position in its file, so
an entry keeps its hash when lines above it are edited or it moves to another file.

**Field-delimited, not Beancount's ``hash_entry``.** ``hash_entry`` joins the
fields without boundaries, so payee "Broker" with narration " BUY ACME" hashes like
payee "Broker BUY ACME" with no narration: two entries a user can tell apart in the
review would share one identity. Here every field is an element of a JSON array, so
a boundary cannot move without changing the encoding.

What is encoded, in this order (``ENCODING`` names the layout):

* the date (ISO 8601), the flag (or null), the payee (or null), the narration (or
  null). Beancount's types allow all three to be missing, and a plugin can add a
  transaction with no flag or no narration. Null is not the empty string, so the
  two hash differently;
* the tags and the links, each sorted, so the hash does not depend on set order;
* the postings in the order the loaded entry holds them, each as account, flag
  (or null), units (number as written, currency), cost (number, currency, date,
  label, or null) and price (number, currency, or null).

Numbers are encoded as ``str(Decimal)`` under a fixed context, which keeps the
exponent: ``42.90`` and ``42.9`` are different text, so rewriting an amount
changes the hash. That fails closed: an entry that looks edited is treated as
edited (proposal 0005 section 8.2, an orphaned claim), never as unchanged.

The hash is of the entry *as loaded*: where the user left an amount for Beancount
to fill in, or a cost without a date, the hash covers the values the load filled
in.
"""

from __future__ import annotations

import datetime
import decimal
import hashlib
import json
from decimal import Decimal
from typing import Final

from beancount.core import data
from beancount.core.amount import Amount
from beancount.core.position import Cost

__all__ = ["ENCODING", "content_hash", "encode", "number_text"]

# Bumped whenever the layout below changes: a hash recorded under one layout must
# never be compared with one computed under another.
ENCODING: Final = "autobook-entry/1"

_Json = None | str | list["_Json"]

# str(Decimal) follows the active context's ``capitals`` ("1E-7" or "1e-7"); this
# fixed context makes the text the same whatever the caller's context is.
_TEXT: Final = decimal.Context(capitals=1)


def content_hash(entry: data.Transaction) -> str:
    """The SHA-256, as 64 lowercase hex digits, of the entry's encoding."""
    return hashlib.sha256(encode(entry)).hexdigest()


def encode(entry: data.Transaction) -> bytes:
    """The canonical, field-delimited encoding of a loaded transaction."""
    if not isinstance(entry, data.Transaction):
        raise TypeError(f"expected a Transaction, got {type(entry).__name__}")
    tags = list[_Json](sorted(_text(tag, "tag") for tag in (entry.tags or ())))
    links = list[_Json](sorted(_text(link, "link") for link in (entry.links or ())))
    document: list[_Json] = [
        ENCODING,
        _date(entry.date),
        # Null where the entry has none, as Beancount's types allow for all three.
        # Every entry with a flag and a narration encodes as it did when both were
        # required, so ENCODING is not bumped.
        None if entry.flag is None else _text(entry.flag, "flag"),
        None if entry.payee is None else _text(entry.payee, "payee"),
        None if entry.narration is None else _text(entry.narration, "narration"),
        tags,
        links,
        [_posting(posting) for posting in entry.postings],
    ]
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _posting(posting: data.Posting) -> list[_Json]:
    return [
        _text(posting.account, "account"),
        None if posting.flag is None else _text(posting.flag, "posting flag"),
        _amount(posting.units, "units"),
        _cost(posting.cost),
        None if posting.price is None else _amount(posting.price, "price"),
    ]


def _amount(amount: object, where: str) -> list[_Json]:
    # A loaded entry always has its units filled in; a missing number here means the
    # entry did not load cleanly, and a hash of it would identify nothing.
    if not isinstance(amount, Amount):
        raise TypeError(f"{where}: expected an Amount, got {type(amount).__name__}")
    return [number_text(amount.number, where), _text(amount.currency, f"{where} currency")]


def _cost(cost: object) -> _Json:
    if cost is None:
        return None
    # A CostSpec is what the parser holds before booking; a loaded entry has a Cost.
    if not isinstance(cost, Cost):
        raise TypeError(f"cost: expected a booked Cost, got {type(cost).__name__}")
    return [
        number_text(cost.number, "cost"),
        _text(cost.currency, "cost currency"),
        # Booking fills in the date of a cost written without one.
        _date(cost.date),
        None if cost.label is None else _text(cost.label, "cost label"),
    ]


def number_text(value: object, where: str) -> str:
    """A finite ``Decimal`` as exact text, its exponent kept (module docstring)."""
    if type(value) is not Decimal or not value.is_finite():
        raise TypeError(f"{where}: expected a finite Decimal, got {value!r}")
    return _TEXT.to_sci_string(value)


def _date(value: object) -> str:
    # datetime is a subclass of date; Beancount never produces one, so refuse it.
    if type(value) is not datetime.date:
        raise TypeError(f"expected a date, got {type(value).__name__}")
    return value.isoformat()


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{where}: expected a string, got {type(value).__name__}")
    return value
