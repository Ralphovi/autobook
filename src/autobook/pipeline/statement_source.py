"""Statement source — building block of ch.5 section 5.2: the OFX parser.

Design: proposal 0005 section 4.6 (the OFX profile) and section 5 (what a rejected file
still yields). **Standard library only**, a pure function from bytes: no file, no
ledger, no configuration, no staging. It never imports `beancount`.

What it reads is what the profile says (4.6): the OFX 1.0.2 SGML header and body,
closed or unclosed leaf elements, ``<BALAMT />`` as absent, and ``NAME`` and ``MEMO``
byte for byte (line breaks kept, the five XML escapes and numeric references decoded,
no length limit, and nothing trimmed: a leaf's text is all that stands between its
start tag and its end tag or, unclosed, the next markup, so the same bytes read the
same closed or unclosed, a line break and an indent before the next tag included). The
header's ``ENCODING`` is ``UTF-8`` or ``USASCII`` and its ``CHARSET`` ``NONE``, or they
are left out (UTF-8); a file that declares another is refused, never decoded as UTF-8,
and a ``USASCII`` one is read as ASCII, so a byte above 127 in it is a syntax error. Its
markup is ``<NAME>``, ``</NAME>``, ``<NAME />`` and comments: a ``<`` followed by a
letter, ``/``, ``!`` or ``?`` that makes none of these (``<NAME x>``, a ``<NAME`` with no
``>``, ``<!x>``) is a syntax error, never text (the profile writes a ``<`` in text as
``&lt;``); a ``<`` followed by anything else is text. Only a start tag has an empty
form: a closing tag with the ``/`` of one (``</NAME/>``, ``</STMTTRN />``) is a syntax
error too, though it still ends the element it names. A date and an amount are read
from ASCII digits only. A date is its day: time and zone are ignored, ``DTUSER`` is
unread. An amount is integer cents, or is recorded as "missing", "not whole cents" or
"out of range" (outside SQLite's signed 64-bit integer): whole cents are decided on the
exact decimal value, so the parser never rounds and never goes through a float. Every
stated balance is read so: ``LEDGERBAL`` (the closing balance), ``AVAILBAL`` and the
entries of ``BALLIST`` that are money (an entry of ``BALTYPE`` ``PERCENT`` or ``NUMBER``
is a rate or a count, no balance, and is not read). A balance without an amount (an
empty ``BALAMT``) dates nothing. A line's or a balance's currency is its ``CURRENCY``
aggregate's ``CURSYM``, else the statement's ``CURDEF``; ``ORIGCURRENCY`` is never read.

The file does not parse as OFX where an element the profile allows once in its
aggregate is repeated (a second ``BANKTRANLIST``, ``LEDGERBAL``, account aggregate or
``CURDEF``; a second ``TRNAMT``, ``DTPOSTED``, ``FITID``, ``NAME``, ``MEMO`` or
``CURRENCY`` in a record, …), where an element the reader reads stands anywhere but
directly in its profile parent (a ``BANKTRANLIST``, ``LEDGERBAL`` or account aggregate
not directly in the statement, a record not directly in ``BANKTRANLIST``, a correction
marker not directly in a record, an ``FI`` outside the sign-on, …), where a tag name is
not all upper case, where an aggregate of the profile is written as a leaf
(``<LEDGERBAL>12.50</LEDGERBAL>``: an aggregate is always read as one, and text in it
is a syntax error), and where a ``CURRENCY`` names no currency (no ``CURSYM``, or an
empty one): the parser never picks one of two values, never drops a record, and never
takes ``CURDEF`` for a currency the file left unsaid. A statement inside another counts
as a second statement. A file of several statements is refused for holding them, and is
told to be malformed besides where any of its statements is misshapen as above, so that
it would not parse even if it held one.

:func:`read_statements` returns the one statement a file holds, or raises
:class:`Refused` with a fixed, value-free reason (the file does not parse, is OFX 2.x,
has another header or declares another character set, holds several statements, or an
investment statement). A refusal still carries the **scan** admission needs for its
holds (section 5, "One statement per file"): for every readable cash statement, in a
file that is complete or not (cut off inside a character included), all in its encoding
or not, behind the OFX 1.0.2 header or another one (another character set included),
its identity, every intact end-of-day closing balance and whether any intact
transaction record carries a correction marker, wherever in the statement they are
nested and whatever wraps them (elements of any kind, past the depth limit too), and
whatever the case of their tag names. A card's identity holds the issuer of its own
**body**, the element at the top level it stands in: the ``ORG`` and ``FID`` of the
first ``FI`` on the sign-on's path in it, read where the body nests it, past the depth
limit too; none where the body has none, and never another body's (an ``OFX`` below the
top level is no body). Only a file that opens with an XML declaration
(OFX 2.x) is not read, and yields none. The scan reads on past a syntax error (stray
text, markup that is no tag, a stray or missing closing tag, an SGML comment, nesting
past the depth limit, a byte that is not in the file's encoding, which is read as
U+FFFD): a record that is itself well formed (its own opening and closing tags read, a
closing tag written ``</STMTTRN/>`` included, and nothing of the profile left open in
it) is intact wherever it stands. Markup that is no tag is read past as if it were not
there, but one that begins with a correction marker's name (``<CORRECTACTION x>``)
still marks the record it stands in. What is inside a comment is not read: a record in
it is no record.

The header and the body are read lazily, one row and one tag ahead. Only the one
statement the reader may return is kept as a tree, and only while the file can still
be well formed; the scan keeps only what it reports; and no more levels are kept open
than the depth limit. Past it, every element is still opened, and one level open below
the one it opens in is let go of to make room (see :meth:`_Parse._let_go`): the
innermost one the scan reads nothing of (an element of no profile, a list, a message
set, a record), or, where there is none, the innermost one but the statement the new
element is in. A level let go of ends for the scan there, as if its closing tag stood
there (a record, a closing balance or an account let go of counts as intact), but it
stays open, remembered in a few bytes, and ends where it would below the limit: at its
own closing tag, or at one that ends an element around it, never at a closing tag of
another name. Of what it holds until then, no leaf is read as a value, but a record, an
account aggregate, a closing balance or a statement opened in it is read whole; and a
correction marker in it, or in what is still open in a record let go of, counts at
once, at any depth, but in a record opened there, which counts it if intact, as below
the limit. What the scan reports is told apart in time proportional to it, on any
interpreter and whatever a file writes (see :meth:`_Parse.scanned`). So a large file of
junk costs a few times its size, in memory and in time,
not a tree of it; wrappers of any depth and of any kind (elements of no profile,
records, balances, account aggregates, statements, mixed) hide no record, closing
balance, account or statement: each is read whole, as below the limit; a record ends
only where it would below the limit, so a stray closing tag after a nesting in it hides
no marker; and what an element holding a nesting holds after it is read, but where that
element is itself let go of while the scan reads something of it (a statement, an
account aggregate, a closing balance or its ``CURRENCY``, a level of the sign-on's
path in the first element at the top level): only where all the elements open below
the one the new element opens in, 38 of them one in another, are such elements.

Nothing here decides admission: the checks that need the configuration, the ledger or
staging are in :mod:`autobook.pipeline.admission`.
"""

from __future__ import annotations

import datetime
import json
import re
from array import array
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal, Inexact, InvalidOperation, Rounded, localcontext
from typing import Final, Literal

__all__ = [
    "Balance",
    "EodBalance",
    "Identity",
    "Line",
    "Moment",
    "Refused",
    "Scanned",
    "Statement",
    "read_statements",
    "scan",
]

# The fixed reasons of a refusal. Value-free: none holds anything read from the file.
NOT_OFX: Final = "does not parse as OFX"
OFX2: Final = "OFX 2.x is not supported"
HEADER: Final = "unsupported OFX header"
CHARSET: Final = "unsupported character set"
MULTIPLE: Final = "holds more than one statement"
INVESTMENT: Final = "investment statements are not supported yet"

_Kind = Literal["bank", "card"]
_AmountState = Literal["ok", "missing", "invalid", "fraction", "range"]
# An account aggregate's ACCTID, BANKID, BRANCHID and ACCTTYPE, as written.
_Account = tuple[str | None, str | None, str | None, str | None]
# An end-of-day closing balance as the scan reads it: its amount, its day, and its
# CURRENCY's CURSYM (None: the statement's CURDEF).
_Closing = tuple[int, datetime.date, str | None]

# Only the leaf elements whose emptiness an unclosed tag cannot show (a leaf is told
# from an aggregate by its text, or by its closing tag; an empty one by this list).
_LEAVES: Final = frozenset(
    {
        "ACCTID", "ACCTKEY", "ACCTTYPE", "BALAMT", "BALTYPE", "BANKID", "BRANCHID",
        "CHECKNUM", "CODE", "CORRECTACTION", "CORRECTFITID", "CURDEF", "CURRATE",
        "CURSYM", "DESC", "DTACCTUP", "DTASOF", "DTAVAIL", "DTEND", "DTPOSTED",
        "DTSERVER", "DTSTART", "DTUSER", "FID", "FITID", "LANGUAGE", "MEMO",
        "MESSAGE", "NAME", "ORG", "PAYEEID", "REFNUM", "REVERSALFITID", "SEVERITY",
        "SIC", "SRVRTID", "TRNAMT", "TRNTYPE", "TRNUID", "VALUE",
    }
)  # fmt: skip
# The aggregates of the profile and of its message sets: always read as aggregates,
# even when written empty (``<CURRENCY />``). Text directly in one is a syntax error, so
# an aggregate written as a leaf (``<LEDGERBAL>12.50</LEDGERBAL>``) never passes for an
# empty one, and a closing tag of one ends only it.
_AGGREGATES: Final = frozenset(
    {
        "OFX", "SIGNONMSGSRSV1", "SONRS", "STATUS", "FI", "BANKMSGSRSV1", "STMTTRNRS",
        "CREDITCARDMSGSRSV1", "CCSTMTTRNRS", "INVSTMTMSGSRSV1", "INVSTMTTRNRS",
        "STMTRS", "CCSTMTRS", "INVSTMTRS", "BANKACCTFROM", "CCACCTFROM", "BANKACCTTO",
        "CCACCTTO", "BANKTRANLIST", "STMTTRN", "PAYEE", "LEDGERBAL", "AVAILBAL",
        "BALLIST", "BAL", "CURRENCY", "ORIGCURRENCY",
    }
)  # fmt: skip
# The names of the profile, each as one string, which the tree shares. Any other name is
# read as it is: never interned, which would grow a table as long-lived as the process
# with every name of a hostile file.
_KNOWN: Final = {name: name for name in _LEAVES | _AGGREGATES}

# Markup: what a ``<`` begins when a letter, ``/``, ``!`` or ``?`` follows it; any other
# ``<`` is text. A tag is ``<NAME>``, ``</NAME>`` or ``<NAME />``: after its name only
# white space, and the ``/`` of an empty element (which only a start tag may have: a
# closing tag with it, ``</NAME/>``, is a syntax error, though still read as the closing
# tag it is). Anything else after the name (``<NAME x>``), or no ``>`` before the next
# ``<`` or the end, makes a **malformed** tag;
# a ``</``, ``<!`` or ``<?`` that begins no tag and no comment is markup that names
# nothing. Both are syntax errors, never text. ``<!--`` begins a comment, whose end is
# looked for once one is met, never by this pattern: a comment that does not end would
# make every attempt read to the end of the file.
_MARKUP: Final = re.compile(
    r"<(?:(?P<comment>!--)"
    r"|(?P<close>/?)(?P<name>[A-Za-z][A-Za-z0-9._-]*)(?P<rest>[^<>]*)(?P<end>>?)"
    r"|[/!?])"
)
# What a tag that is not malformed holds after its name.
_AFTER_NAME: Final = re.compile(r"[ \t\r\n]*(/?)")
_TEXT: Final = re.compile(r"\S")  # text that is more than the layout between tags
_ENTITY: Final = re.compile(
    r"&(?:(amp|lt|gt|quot|apos)|#([0-9]{1,7})|#[xX]([0-9a-fA-F]{1,6}));"
)
_NAMED: Final = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}
# A date and an amount are written in ASCII digits: ``[0-9]``, never ``\d``, which in a
# str pattern takes any Unicode digit (a fullwidth or an Arabic-Indic one) for one.
_DATE: Final = re.compile(
    r"([0-9]{4})([0-9]{2})([0-9]{2})"
    r"(?:([0-9]{2})([0-9]{2})([0-9]{2})(?:\.([0-9]{1,3}))?)?(?:\[[^\]]*\])?"
)
_AMOUNT: Final = re.compile(r"[+-]?(?:[0-9]{1,100}(?:\.[0-9]{0,100})?|\.[0-9]{1,100})")
# The range of an amount in cents: what SQLite's INTEGER holds (signed 64 bits).
_CENTS_MIN: Final = -(2**63)
_CENTS_MAX: Final = 2**63 - 1
# Real OFX nests a dozen levels at most. Nesting deeper than this is a syntax error, and
# no more levels than this are kept open (`_Parse._let_go`), so that a hostile nesting
# cannot grow a tree; a level let go of is remembered in a few bytes (`_Parse.kinds`).
_MAX_DEPTH: Final = 40
# What an open element is, for the closing tags: an aggregate of the profile (its code), an
# element of no profile (0), or the root. One of no profile is found by its name, in a hash
# table of the names open (`_BUCKETS` buckets at first), by `_NAME` read again where it
# stands.
_CODES: Final = {name: code for code, name in enumerate(sorted(_AGGREGATES), 1)}
_ROOT_CODE: Final = 255
_BUCKETS: Final = 64
_NAME: Final = re.compile(r"[A-Za-z][A-Za-z0-9._-]*")
# The elements the profile allows once in their aggregate. A second one is not a value
# to choose from: the file is refused (it does not parse as OFX).
_ONCE: Final[dict[str, frozenset[str]]] = {
    "OFX": frozenset({"SIGNONMSGSRSV1"}),
    "SIGNONMSGSRSV1": frozenset({"SONRS"}),
    "SONRS": frozenset({"FI"}),
    "FI": frozenset({"ORG", "FID"}),
    "STMTRS": frozenset(
        {"CURDEF", "BANKACCTFROM", "BANKTRANLIST", "LEDGERBAL", "AVAILBAL", "BALLIST"}
    ),
    "CCSTMTRS": frozenset(
        {"CURDEF", "CCACCTFROM", "BANKTRANLIST", "LEDGERBAL", "AVAILBAL", "BALLIST"}
    ),
    "BANKACCTFROM": frozenset({"BANKID", "BRANCHID", "ACCTID", "ACCTTYPE", "ACCTKEY"}),
    "CCACCTFROM": frozenset({"ACCTID", "ACCTKEY"}),
    "BANKTRANLIST": frozenset({"DTSTART", "DTEND"}),
    "STMTTRN": frozenset(
        {
            "TRNTYPE",
            "DTPOSTED",
            "DTUSER",
            "DTAVAIL",
            "TRNAMT",
            "FITID",
            "CORRECTFITID",
            "CORRECTACTION",
            "REVERSALFITID",
            "SRVRTID",
            "CHECKNUM",
            "REFNUM",
            "SIC",
            "PAYEEID",
            "NAME",
            "MEMO",
            "CURRENCY",
            "ORIGCURRENCY",
        }
    ),
    "LEDGERBAL": frozenset({"BALAMT", "DTASOF", "CURRENCY"}),
    "AVAILBAL": frozenset({"BALAMT", "DTASOF", "CURRENCY"}),
    "BAL": frozenset({"NAME", "DESC", "BALTYPE", "VALUE", "DTASOF", "CURRENCY"}),
    "CURRENCY": frozenset({"CURRATE", "CURSYM"}),
    "ORIGCURRENCY": frozenset({"CURRATE", "CURSYM"}),
}
# The aggregates the reader looks for by name: kept in its tree even when empty.
_STRUCTURE: Final = frozenset(
    {
        "OFX", "FI", "STMTRS", "CCSTMTRS", "INVSTMTRS", "BANKACCTFROM", "CCACCTFROM",
        "BANKTRANLIST", "STMTTRN", "LEDGERBAL", "AVAILBAL", "BALLIST", "BAL", "CURRENCY",
    }
)  # fmt: skip
_STATEMENTS: Final = ("STMTRS", "CCSTMTRS")
_ACCOUNTS: Final = ("BANKACCTFROM", "CCACCTFROM")
_MARKERS: Final = ("CORRECTFITID", "CORRECTACTION", "REVERSALFITID")
_ROOT: Final = "#root"
# The path of the sign-on's FI, the only one a card's issuer is read from.
_SIGNON: Final = ("OFX", "SIGNONMSGSRSV1", "SONRS", "FI")
_ISSUER: Final = ("ORG", "FID")  # what is read of that FI
# The longest text OFX writes in an ORG or a FID (A-32; a currency is A-3). One no longer
# compares with another in a few steps as it is; a longer one, which only junk writes, is
# kept as one string (`_Parse._text`), so that it compares in one.
_SHORT: Final = 32
# Where an element the reader reads may stand: directly in one of these. Anywhere else
# the reader would not see it (a list, a balance or a record one level down would be
# dropped), so the file is refused. Names the profile also uses elsewhere in a cash
# statement (``NAME``, ``BANKID``, ``ACCTID``, … in ``BANKACCTTO`` or ``PAYEE``) are not
# listed: where they are not read, they cannot hide anything.
_IN_STATEMENT: Final = frozenset(_STATEMENTS)
_IN_RECORD: Final = frozenset({"STMTTRN"})
_IN_BALANCE: Final = frozenset({"LEDGERBAL", "AVAILBAL"})
_PLACE: Final[dict[str, frozenset[str]]] = {
    "OFX": frozenset({_ROOT}),
    "SIGNONMSGSRSV1": frozenset({"OFX"}),
    "SONRS": frozenset({"SIGNONMSGSRSV1"}),
    "FI": frozenset({"SONRS"}),
    "ORG": frozenset({"FI"}),
    "FID": frozenset({"FI"}),
    "CURDEF": _IN_STATEMENT,
    "BANKACCTFROM": frozenset({"STMTRS"}),
    "CCACCTFROM": frozenset({"CCSTMTRS"}),
    "BANKTRANLIST": _IN_STATEMENT,
    "LEDGERBAL": _IN_STATEMENT,
    "AVAILBAL": _IN_STATEMENT,
    "BALLIST": _IN_STATEMENT,
    "DTSTART": frozenset({"BANKTRANLIST"}),
    "DTEND": frozenset({"BANKTRANLIST"}),
    "STMTTRN": frozenset({"BANKTRANLIST"}),
    "DTPOSTED": _IN_RECORD,
    "TRNAMT": _IN_RECORD,
    "FITID": _IN_RECORD,
    "MEMO": _IN_RECORD,
    "CORRECTFITID": _IN_RECORD,
    "CORRECTACTION": _IN_RECORD,
    "REVERSALFITID": _IN_RECORD,
    "BALAMT": _IN_BALANCE,
    "DTASOF": _IN_BALANCE | {"BAL"},
    "BAL": frozenset({"BALLIST"}),
    "VALUE": frozenset({"BAL"}),
    "CURRENCY": _IN_RECORD | _IN_BALANCE | {"BAL"},
    "CURSYM": frozenset({"CURRENCY", "ORIGCURRENCY"}),
}
# The types of a BALLIST entry (BAL) that are no amount of money: a rate, a count.
_NOT_MONEY: Final = frozenset({"PERCENT", "NUMBER"})
_CODE_POINTS: Final = range(1, 0x110000)
_SURROGATES: Final = range(0xD800, 0xE000)
_END_OF_DAY: Final = (None, "000000", "235959")

# The header: an XML declaration (OFX 2.x) after white space, one row, and the rows an
# OFX 1.0.2 header must hold, in this order.
_XML: Final = re.compile(rb"[ \t\n\r\x0b\x0c]*<\?(?:xml|ofx)", re.IGNORECASE)
_ROW: Final = re.compile(rb"[^\r\n]+")
_REQUIRED: Final = (("OFXHEADER", "100"), ("DATA", "OFXSGML"), ("VERSION", "102"))
_REQUIRED_KEYS: Final = frozenset(key for key, _ in _REQUIRED)
# The header rows that declare how the body's bytes are characters, and the values the
# profile reads: ``ENCODING`` ``UTF-8`` or ``USASCII`` (with the codec the body is then
# read in), ``CHARSET`` ``NONE``. A row left out declares nothing: the body is UTF-8.
_DECLARING: Final = ("ENCODING", "CHARSET")
_ENCODINGS: Final = {"UTF-8": "utf-8", "USASCII": "ascii"}
_CHARSETS: Final = frozenset({"NONE"})


@dataclass(frozen=True)
class Moment:
    """A date as the file writes it: its day (None if unusable) and its time, if any."""

    day: datetime.date | None
    time: str | None  # "HHMMSS" or "HHMMSS.fff"; None when the file writes a date only


@dataclass(frozen=True, slots=True)
class Identity:
    """The OFX account identity as the file carries it; a field it lacks is None."""

    kind: _Kind
    acctid: str | None
    bankid: str | None = None
    branchid: str | None = None
    accttype: str | None = None
    org: str | None = None  # the sign-on's issuer, read for a card
    fid: str | None = None

    def text(self) -> str:
        """The identity as one stable string, what staging records."""
        return json.dumps(
            [
                self.kind,
                self.bankid,
                self.branchid,
                self.acctid,
                self.accttype,
                self.org,
                self.fid,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )


@dataclass(frozen=True)
class Balance:
    """A stated balance: ``LEDGERBAL``, ``AVAILBAL``, or a money entry of ``BALLIST``."""

    amount: int | None  # integer cents
    amount_state: _AmountState
    asof: Moment | None
    currency: str | None

    @property
    def day(self) -> datetime.date | None:
        """The day it is dated: its ``DTASOF``'s, where usable, if it states an amount at
        all. A balance whose amount is empty or absent dates nothing (section 4.6 rule
        2); its ``DTASOF`` is still read, for the time of day."""
        if self.amount_state == "missing" or self.asof is None:
            return None
        return self.asof.day


@dataclass(frozen=True)
class Line:
    """One transaction record."""

    ordinal: int  # position among the statement's records, from 0
    fitid: str | None
    posted: datetime.date | None  # the day of DTPOSTED
    amount: int | None  # integer cents
    amount_state: _AmountState
    currency: str | None  # CURRENCY's CURSYM over CURDEF; never ORIGCURRENCY
    name: str
    memo: str
    correct_fitid: bool  # the element is present
    correct_action: bool
    reversal_fitid: bool

    @property
    def has_marker(self) -> bool:
        return self.correct_fitid or self.correct_action or self.reversal_fitid


@dataclass(frozen=True, slots=True)
class EodBalance:
    """A closing balance usable for comparing: whole cents, a day, no intraday time."""

    amount: int
    day: datetime.date
    currency: str


@dataclass(frozen=True, slots=True)
class Scanned:
    """What a readable statement yields for the hold scan, complete file or not."""

    identity: Identity | None  # None where the file ends before it is read
    markers: bool
    closings: tuple[EodBalance, ...]  # every intact one; a well-formed file has one at most


@dataclass(frozen=True)
class Statement:
    """The one statement of a file."""

    kind: _Kind
    identity: Identity
    curdef: str | None
    start: Moment | None
    end: Moment | None
    ledger_balance: Balance | None
    # AVAILBAL and the money entries of BALLIST: never the closing balance.
    other_balances: tuple[Balance, ...]
    lines: tuple[Line, ...]

    @property
    def balances(self) -> tuple[Balance, ...]:
        have = () if self.ledger_balance is None else (self.ledger_balance,)
        return have + self.other_balances

    @property
    def last_day(self) -> datetime.date | None:
        """The last day it covers by its own words: the earlier of the dates of ``DTEND``
        and of the closing balance's ``DTASOF``, else ``DTEND``'s; None without a
        usable ``DTEND``. A closing balance without an amount dates nothing."""
        if self.end is None or self.end.day is None:
            return None
        asof = None if self.ledger_balance is None else self.ledger_balance.day
        return self.end.day if asof is None else min(self.end.day, asof)


class Refused(Exception):
    """The file is refused whole. ``reason`` is fixed text; ``scanned`` is what the
    readable statements yield for the hold scan. ``investment`` says the file also holds
    an investment statement, which ``scanned`` does not list and no source maps.
    ``malformed`` says a file refused for holding several statements would not parse
    even if it held one (an element repeated, out of place, not in upper case or an
    aggregate written empty, or a ``CURRENCY`` that names none, in any of them): its
    contents cannot all be read as statements. An investment statement's ``CURDEF`` and
    ``DTASOF`` are out of the places the profile gives them, so a file holding one is
    malformed too."""

    def __init__(
        self,
        reason: str,
        scanned: tuple[Scanned, ...] = (),
        *,
        investment: bool = False,
        malformed: bool = False,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.scanned = scanned
        self.investment = investment
        self.malformed = malformed


# --- the tree -------------------------------------------------------------------------


class _Node:
    """An element kept: a leaf with its text (None if self-closed), or an aggregate with
    the elements kept in it."""

    __slots__ = ("children", "closed", "tag", "value")

    def __init__(self, tag: str, value: str | None = None, *, closed: bool = False) -> None:
        self.tag = tag
        self.value = value  # a leaf's text; always None for an aggregate
        self.closed = closed  # its end was read: a leaf's at once, an aggregate's tag
        # Nothing kept in it: the empty tuple, shared, rather than a list of its own.
        self.children: Sequence[_Node] = ()

    def child(self, tag: str) -> _Node | None:
        return next((c for c in self.children if c.tag == tag), None)

    def text(self, tag: str) -> str | None:
        """The text of a leaf child read as a value (a date, an amount, an ID), without
        white space at either end; None if absent, self-closed, empty or only white
        space. ``NAME`` and ``MEMO`` are not read through it, but verbatim."""
        node = self.child(tag)
        if node is None or node.value is None or not node.value.strip():
            return None
        return node.value.strip()

    def present(self, tag: str) -> bool:
        return self.child(tag) is not None


def _after_name(match: re.Match[str]) -> re.Match[str] | None:
    """What a tag of the grammar holds after its name (its group 1 is the ``/`` of an
    empty element); None for a malformed tag, a comment, or markup that names nothing.
    On a closing tag (``</NAME/>``) the ``/`` is a syntax error: see :meth:`_Parse.run`."""
    if match["name"] is None or not match["end"]:
        return None
    return _AFTER_NAME.fullmatch(match.string, match.start("rest"), match.end("rest"))


def _is_malformed(match: re.Match[str]) -> bool:
    """Whether a markup match is neither a tag of the grammar nor a comment's start."""
    return match["comment"] is None and _after_name(match) is None


def _decode(text: str) -> str:
    def one(match: re.Match[str]) -> str:
        named, decimal_, hexadecimal = match.groups()
        if named:
            return _NAMED[named]
        code = int(decimal_) if decimal_ else int(hexadecimal, 16)
        return chr(code) if code in _CODE_POINTS and code not in _SURROGATES else match[0]

    return _ENTITY.sub(one, text)


# An account of a statement as the scan holds it: what its aggregate says, until the scan
# reads it as an identity (`_Parse.scanned`), then that identity, which holds it all.
_Held = _Account | Identity | None


class _Found:
    """A cash statement as the scan reads it, while it is open: what is reported for it
    once it ends (in a well-formed file, at its closing tag)."""

    __slots__ = ("accounts", "card", "closings", "curdef", "markers", "slot")

    def __init__(self, card: bool, slot: int) -> None:
        self.card = card
        self.slot = slot  # its place among the statements, in the order they open
        self.accounts: list[_Held] = []  # one per account aggregate in it
        self.closings: dict[_Closing, None] = {}  # every intact end-of-day closing balance
        self.curdef: str | None = None  # the first CURDEF directly in it
        # An intact record in it carries a correction marker, or one that counts at once
        # (past the depth limit, `_Parse._mark`) was read in it.
        self.markers = False

    def account(self, account: _Account) -> None:
        if not self.accounts or self.accounts[-1] != account:  # a run of one is one
            self.accounts.append(account)


# What a cash statement yields, once it ended: whether it is a card's, its accounts (a
# None for none), whether it carries markers, and its closing balances.
_Entry = tuple[bool, list[_Held], bool, tuple[EodBalance, ...]]
# A card's issuer: the ORG and FID of the sign-on of its body.
_Issuer = tuple[str | None, str | None]


class _Mark:
    """A transaction record's: whether a correction marker was read in it, at any depth.
    What is open in the record shares it (rather than the record itself, which would
    then refer to itself: a cycle, let go of only when the collector runs).

    Once the record is let go of past the depth limit (`_Parse._let_go`), it no longer
    knows whether it ends intact: it is ``gone``, and a marker read in what is still open
    in it counts at once, for the statement it is in (``found``; None: outside every
    statement known). What is opened in a level let go of shares a gone one."""

    __slots__ = ("found", "gone", "marked")

    def __init__(self, found: _Found | None = None, *, gone: bool = False) -> None:
        self.marked = False
        self.gone = gone
        self.found = found


class _Open:
    """An aggregate being read, and what the reader and the scan know of it."""

    __slots__ = (
        "attached",
        "children",
        "collect",
        "found",
        "keep",
        "named",
        "node",
        "once",
        "owns",
        "pos",
        "reads",
        "record",
        "seen",
        "tag",
    )

    def __init__(self, node: _Node, pos: int) -> None:
        self.node = node
        self.tag = node.tag
        self.pos = pos  # its place among the open elements (`_Parse.kinds`)
        self.children: list[_Node] = []
        node.children = self.children
        self.once = _ONCE.get(node.tag, frozenset())
        self.seen: set[str] | None = None  # the once-only elements seen in it
        # A CURRENCY's first CURSYM names a currency, kept or not (`_Parse.leaf`).
        self.named = False
        self.keep = False  # what is read in it is kept (in the reader's tree, or for the scan)
        self.attached = False  # it is kept in its parent
        self.collect = False  # the scan reads what is in it (an account, a balance)
        self.found: _Found | None = None  # the innermost cash statement around it
        self.owns = False  # it is that statement
        self.record: _Mark | None = None  # the innermost transaction record's around it
        # The scan reads something of it: a cash statement, what it collects from, or a
        # level of the sign-on's path in the first element at the top level. Set when it
        # opens (`_Parse.open`).
        self.reads = True

    def admit(self, name: str, parse: _Parse) -> bool:
        """Check the place of ``name`` here; whether it is the first of its kind here
        (always, for an element the profile does not allow once)."""
        place = _PLACE.get(name)
        if place is not None and self.tag not in place:
            parse.misshape()
        if name not in self.once:
            return True
        group = "account" if name in _ACCOUNTS else name
        if self.seen is None:
            self.seen = set()
        if group in self.seen:
            parse.misshape()
            return False
        self.seen.add(group)
        return True


class _Parse:
    """One pass over the body. It keeps the tree of the one statement the reader may
    return, while the file can still be well formed, and the scan, always."""

    def __init__(self, body: str) -> None:
        self.body = body
        root = _Open(_Node(_ROOT), 0)
        self.stack: list[_Open] = [root]  # the open elements kept, at most `_MAX_DEPTH`
        # Every open element, kept or let go of past the depth limit, in the order they
        # nest: what it is (`_CODES`), where its name stands in the body, and, of one of no
        # profile, the one of its name open around it and, the innermost of its name, the
        # next name's innermost in its bucket (-1: none); the aggregates of the profile
        # open, the root first, and the cash statements open, by place; and the buckets.
        ints = "i" if len(body) < 2**31 else "q"
        self.kinds = bytearray([_ROOT_CODE])
        self.names = array(ints, [0])
        self.same = array(ints, [-1])
        self.link = array(ints, [-1])
        self.blocks = array(ints, [0])
        self.statements = array(ints)
        self.heads = array(ints, [-1]) * _BUCKETS
        self.distinct = 0  # the names of no profile open
        self.tree = True  # the reader's tree is still kept
        # A syntax error: stray text or closing tag, markup that is no tag, an unended
        # element, nesting past the depth limit, a byte that is not in the file's encoding.
        self.broken = False
        # An element repeated, out of place, or not in upper case, an aggregate written
        # empty, or a CURRENCY that names none: anywhere in the file, kept or not.
        self.misshapen = False
        self.tops = 0  # elements at the top level
        self.top: str | None = None  # the first one's name
        self.cash = 0  # cash statements, at any depth
        self.invest = 0  # investment statements, at any depth
        self.statement: _Node | None = None  # the cash statement, while the tree is kept
        # The sign-on of the body being read (the element at the top level), each body its
        # own: how many levels of its path (`_SIGNON`) opened in it, where the name of the
        # last one stands (`names`; 0, the root's, for none), and the first ORG and FID
        # read directly in its FI. It follows the elements as they nest, kept or let go of
        # past the depth limit, so that letting go of a level does not lose its issuer.
        self.signon = 0
        self.signon_at = 0
        self.signed: dict[str, str | None] = {}
        self.since = 0  # the place (`_Found.slot`) the body's statements begin at
        # Where the issuer of the statements changes, as their bodies end (`_body_ended`):
        # the place of the first statement of each run of bodies of one issuer, and that
        # issuer. A run of many bodies of one issuer costs one.
        self.bounds = array("q")
        self.issuers: list[_Issuer] = []
        # Each currency and issuer the scan compares that is longer than OFX writes one, as
        # one string (the first read), so that it compares in a step (`_text`).
        self.texts: dict[str, str] = {}
        # An intact record outside every cash statement carries a correction marker, or one
        # that counts at once (`_mark`) was read in no statement known.
        self.loose = False
        self.entries: list[_Entry | None] = []  # each cash statement's, in the order they open
        self.idle = 0  # open levels the scan reads nothing of (`_Open.reads`)

    # -- what makes the file unreadable as one statement --

    def error(self) -> None:
        self.broken = True
        self._drop()

    def misshape(self) -> None:
        self.misshapen = True
        self._drop()

    def _drop(self) -> None:
        """The file cannot be one well-formed statement: stop keeping the reader's tree
        and let go of it. What the scan reads in an open account or balance is kept until
        it ends."""
        if not self.tree:
            return
        self.tree = False
        self.statement = None
        for parent, child in zip(self.stack, self.stack[1:], strict=False):
            if not parent.collect:
                child.attached = False
        for here in self.stack:
            if not here.collect:
                here.keep = False
                here.children.clear()

    def upper(self, name: str) -> str:
        """The tag name in upper case, one string for each name of the profile
        (:data:`_KNOWN`). OFX names are upper case: another case (``<stmttrn>``) makes
        the file misshapen, but the element is still read as the one it names, so that
        the scan sees it."""
        upper = name.upper()
        upper = _KNOWN.get(upper, upper)
        if name != upper:
            self.misshape()
        return upper

    # -- reading --

    def run(self) -> None:
        """Read the body, one tag ahead (never a list of them all)."""
        body = self.body
        tags: Iterator[re.Match[str]] = _MARKUP.finditer(body)
        following = next(tags, None)
        cursor = 0
        while following is not None:
            match, following = following, next(tags, None)
            if _TEXT.search(body, cursor, match.start()):
                self.error()  # text outside a leaf: read on past it
            if match["comment"]:  # an SGML comment: read on after its end
                cursor = self._comment(match.end())
                tags = _MARKUP.finditer(body, cursor)
                following = next(tags, None)
                continue
            cursor = match.end()
            after = _after_name(match)
            if after is None:
                self._malformed(match)  # a syntax error: read on past it
                continue
            name, at = self.upper(match["name"]), match.start("name")
            if match["close"]:
                self._closing_slash(after)
                self.close(name)
                continue
            if self.start(name, at, empty=after[1] == "/"):
                continue
            end = len(body) if following is None else following.start()
            if (
                following is not None
                and following["close"]
                and (ending := _after_name(following)) is not None
                and self.upper(following["name"]) == name
            ):
                self._closing_slash(ending)
                self.leaf(name, cursor, end)
                cursor = following.end()
                following = next(tags, None)
            elif (
                name in _LEAVES
                or _TEXT.search(body, cursor, end)
                or (following is not None and _is_malformed(following))
            ):
                # An unclosed leaf (OFX 1.x SGML): its text is all of it up to the next
                # markup (`_value`). Markup that is no tag stands where its text would: it
                # never makes an element of no profile one that holds what follows.
                self.leaf(name, cursor, end)
                cursor = end
            else:
                self.open(name, at)  # an element of no profile, holding elements
        self._end(cursor)

    def _closing_slash(self, after: re.Match[str]) -> None:
        """A closing tag written with the ``/`` of an empty element (``</NAME/>``): only a
        start tag has an empty form, so it is a syntax error, and the file is refused.
        It is still read as the closing tag it names, which it is but for the ``/``: the
        scan reads the element it ends, a record or a closing balance, as ended."""
        if after[1]:
            self.error()

    def _malformed(self, match: re.Match[str]) -> None:
        """Markup that is no tag of the grammar (``<NAME x>``, ``<NAME`` with no ``>``,
        ``</ >``, ``<!x>``): a syntax error, read past as if it were not there, so that it
        cuts a leaf's text short but opens, ends and drops nothing. Only for the scan, the
        start of a malformed tag that names a correction marker marks the record it
        stands in, so a marker cannot hide in markup that breaks the file."""
        self.error()
        name = match["name"]
        if name is not None and not match["close"] and name.upper() in _MARKERS:
            self._mark()

    def _mark(self) -> None:
        """A correction marker begins: the innermost record around it carries one. Read in
        a level let go of past the depth limit, or in a record let go of, which no longer
        knows whether it ends intact, it counts at once: for the statement it is in, or,
        where that is not known, as one outside every statement."""
        here = self.stack[-1]
        record = here.record
        hidden, covers = self._hidden()
        if hidden:
            self._count_marker(None if covers else here.found)
        elif record is not None and record.gone:
            self._count_marker(record.found)
        elif record is not None:
            record.marked = True

    def _count_marker(self, found: _Found | None) -> None:
        """A marker counts for the cash statement ``found`` (None: outside every one). A
        statement let go of past the depth limit was reported already: it is again, for
        its first marker only. It is let go of only below another statement that every
        level kept above it is in (:meth:`_let_go`), so nothing more is read for it but a
        marker, and a marker after its first changes nothing: a file of many markers
        counted at once costs no report of the statement for each."""
        if found is None:
            self.loose = True
            return
        if found.markers:
            return
        found.markers = True
        if self.entries[found.slot] is not None:
            found.accounts = list(found.accounts)  # not the list its first report holds
            self._report(found)

    def _comment(self, start: int) -> int:
        """An SGML comment, read up to ``start``: outside the profile, and what is in it
        is not read (a record in it is no record). Where reading goes on: after its end,
        or at the end of the file for a comment that does not end."""
        self.error()
        close = self.body.find("-->", start)
        return len(self.body) if close < 0 else close + 3

    def start(self, name: str, at: int, *, empty: bool) -> bool:
        """A start tag, its name at ``at``, ``empty`` if it is written ``<NAME />``.
        Whether it is read here: an aggregate of the profile, or an empty element.
        Otherwise it is a leaf or an element of no profile, which only what follows it
        tells apart."""
        if name in _MARKERS:
            self._mark()
        if name in _AGGREGATES:
            if empty:
                self.misshape()  # <STMTTRN />: an aggregate is written with its end tag
            self.open(name, at)
            if empty:
                self.finish(closed=True)  # read as an empty one, for the scan
            return True
        if empty:
            self.leaf(name, -1, -1)  # <BALAMT />: an empty leaf, absent
            return True
        return False

    def _end(self, cursor: int) -> None:
        """The last tag is read, up to ``cursor``: end what is still open."""
        if _TEXT.search(self.body, cursor):
            self.error()  # text after the last tag
        self._unwind(0)  # an element not ended
        self._body_ended()
        self.body = ""  # read: what is kept of it is in the tree and the scan

    def _count(self, parent: _Open, name: str) -> bool:
        """Count an element at the top level; whether it is the first there. It is a body
        of its own, with a sign-on of its own: the one before it ended."""
        if parent.tag != _ROOT:
            return True
        self._body_ended()
        self.signon = self.signon_at = 0
        self.signed = {}
        self.since = len(self.entries)
        self.tops += 1
        if self.tops > 1:
            self._drop()  # the body is not one element
            return False
        self.top = name
        return True

    @property
    def issuer(self) -> _Issuer | None:
        """The ORG and FID of the sign-on of the body being read; None without its FI."""
        if self.signon < len(_SIGNON):
            return None
        return self.signed.get("ORG"), self.signed.get("FID")

    def _body_ended(self) -> None:
        """The element at the top level being read ended: its statements take its issuer
        (its texts as :meth:`_text` keeps them)."""
        if self.since == len(self.entries):
            return  # it holds no statement
        org, fid = self.issuer or (None, None)
        issuer = (self._text(org), self._text(fid))
        if not self.issuers or self.issuers[-1] != issuer:
            self.bounds.append(self.since)
            self.issuers.append(issuer)

    def _text(self, text: str | None) -> str | None:
        """A currency or an issuer as the scan keeps it, to compare it with others: as it
        is, where it is no longer than OFX writes one (`_SHORT`), so that it compares in a
        few steps; else the first string read of what it says, so that, read again, it is
        the same object, which compares in one, however long it is and however often it
        is compared. Only a text that long is kept for it: no more than the file holds."""
        if text is None or len(text) <= _SHORT:
            return text
        return self.texts.setdefault(text, text)

    def _signs_on(self, name: str, at: int) -> bool:
        """Whether the aggregate ``name`` that opens now, its name at ``at``, is the next
        level of the sign-on's path in the body being read: it opens directly in the last
        one (the innermost element open, kept or let go of past the depth limit), and no
        level of its name opened before it (each opens once in a body: the first that
        stands there). Its FI is the one the body's issuer is read from (:meth:`leaf`)."""
        level = self.signon
        if level == len(_SIGNON) or name != _SIGNON[level] or self.names[-1] != self.signon_at:
            return False
        self.signon, self.signon_at = level + 1, at
        return True

    def leaf(self, name: str, start: int, end: int) -> None:
        """A leaf element, its text ``body[start:end]`` (none for -1): kept where the
        reader or the scan reads it, else only checked for its place. One of a level let
        go of past the depth limit is not read: its value is no value of the level below;
        but for the first ``ORG`` and ``FID`` directly in the body's sign-on ``FI``, its
        issuer, which are read where the body nests them, kept or not. A ``CURRENCY``'s
        first ``CURSYM`` is read kept or not too, for whether it names a currency: so one
        that names none refuses the file in every statement of it, not only in the one
        the reader may return (:meth:`_ended`)."""
        parent = self.stack[-1]
        if (
            name in _ISSUER
            and self.signon == len(_SIGNON)
            and self.names[-1] == self.signon_at
            and name not in self.signed
        ):
            value = self._value(start, end)
            self.signed[name] = None if value is None else value.strip() or None
        if self._hidden()[0]:
            return
        first = self._count(parent, name)
        first = parent.admit(name, self) and first
        if name == "CURDEF" and parent.owns and first and parent.found is not None:
            value = self._value(start, end)
            parent.found.curdef = value.strip() or None if value is not None else None
        if name == "CURSYM" and parent.tag == "CURRENCY" and first:
            value = self._value(start, end)
            parent.named = value is not None and bool(value.strip())
        if first and parent.keep and name in parent.once:
            parent.children.append(_Node(name, self._value(start, end), closed=True))

    def _value(self, start: int, end: int) -> str | None:
        """A leaf's text, decoded and otherwise exactly as written: all that stands
        between its start tag and its end tag or, unclosed, the next markup. Nothing is
        trimmed, so the same bytes read the same closed or unclosed, a line break and an
        indent before the next tag included."""
        if start < 0:
            return None
        return _decode(self.body[start:end])

    def open(self, name: str, at: int) -> None:
        """An aggregate begins, its name at ``at``, however deep: no more than
        ``_MAX_DEPTH`` levels are kept open, so nesting deeper is a syntax error, and one
        open level is let go of to make room for it (:meth:`_let_go`). Opened in a level
        let go of, an element is none of the level below's: it is not counted or checked
        there, it is in the statement that level is in, if no statement let go of is open
        around it, and a correction marker in it counts at once (:meth:`_mark`), unless it
        is in a record opened there."""
        parent = self.stack[-1]
        hidden, covers = self._hidden()
        if len(self.stack) >= _MAX_DEPTH:
            self.error()
            self._let_go()
        first = False
        if not hidden:
            first = self._count(parent, name)
            first = parent.admit(name, self) and first
        signon = self._signs_on(name, at)
        here = _Open(_Node(name), self._enter(name, at))
        here.found = None if covers else parent.found
        here.record = _Mark(here.found, gone=True) if hidden else parent.record
        if name in _STATEMENTS:
            self.cash += 1
            here.found = _Found(name == "CCSTMTRS", len(self.entries))
            here.owns = True
            self.entries.append(None)
            if self.cash > 1 or self.invest:
                self._drop()  # several statements: refused, only scanned
            elif self.tree:
                self.statement = here.node
                here.keep = True
        elif name == "INVSTMTRS":
            self.invest += 1
            self._drop()  # refused, only scanned
        elif name == "STMTTRN":
            here.record = _Mark()
        if name in _ACCOUNTS or name == "LEDGERBAL":
            here.collect = here.found is not None
        elif name == "CURRENCY":
            here.collect = parent.collect and parent.tag == "LEDGERBAL" and not hidden
        # The levels of the sign-on's path, its FI included, are levels the scan reads in
        # the first element at the top level only, as they were when no other body's
        # issuer was read: so what `_let_go` lets go of is what it was, in every body, and
        # so is what the scan reads. A later body's issuer is read all the same (`leaf`).
        here.reads = here.owns or here.collect or (signon and self.tops == 1)
        self.idle += not here.reads
        here.keep = here.keep or here.collect or (self.tree and parent.keep)
        here.attached = parent.keep and (self.tree or (first and name in parent.once))
        if here.attached:
            parent.children.append(here.node)
        self.stack.append(here)

    def _let_go(self) -> None:
        """Make room for one more open level, past the depth limit: let go of one open
        below the one the new level opens in (never that one, nor the root). Which one, by
        what the scan reads of it (:attr:`_Open.reads`: a cash statement, what it collects
        from, which is an account aggregate, a closing balance or its ``CURRENCY``, and, in
        the first element at the top level, the levels of the sign-on's path to its ``FI``,
        that ``FI`` included; a later body's issuer is read all the same): the
        innermost one it reads nothing of (an element of no profile, a list, a message set,
        a record: what a record carries still counts, see :meth:`_mark`); only where every
        one open there is one it reads (38 of them, one in another), the innermost one but
        the cash statement the new level is in. So the levels let go of are the nesting's
        own, those just around what is read next.

        The level let go of ends for the scan there, as if its closing tag stood there
        (:meth:`_ended`): a record, a closing balance or an account let go of counts as
        intact. It stays open all the same (:attr:`kinds`) until its own closing tag, or
        one around it, ends it (:meth:`close`): what is read in it until then is no value
        of the level below's."""
        stack = self.stack
        top = stack[-1]
        depth = len(stack) - 2
        if self.idle > (not top.reads):  # one below `top` is one the scan reads nothing of
            while stack[depth].reads:
                depth -= 1
        elif stack[depth].owns and not top.owns:  # the statement the new level is in
            depth -= 1
        level = stack.pop(depth)
        self.idle -= not level.reads
        if level.tag == "STMTTRN" and level.record is not None:
            level.record.gone = True  # a marker read in what is open in it counts at once
            level.record.found = level.found
        self._ended(level, closed=True)

    def _hidden(self) -> tuple[bool, bool]:
        """Whether what is read now is in a level let go of past the depth limit (one open
        in the innermost level kept), and whether a cash statement let go of is open
        around it, so that the statement it is in is not known."""
        kept = self.stack[-1].pos
        hidden = len(self.kinds) - 1 > kept
        return hidden, hidden and bool(self.statements) and self.statements[-1] > kept

    def _enter(self, name: str, at: int) -> int:
        """An element opens, its name at ``at``: its place among the open elements."""
        pos = len(self.kinds)
        code = _CODES.get(name, 0)
        self.kinds.append(code)
        self.names.append(at)
        if code:
            self.same.append(-1)
            self.link.append(-1)
            self.blocks.append(pos)
            if name in _STATEMENTS:
                self.statements.append(pos)
            return pos
        around, before, bucket = self._innermost(name)
        self.same.append(around)
        if around < 0:  # a name not open yet: first in its bucket
            self.link.append(self.heads[bucket])
            self.heads[bucket] = pos
            self.distinct += 1
            if self.distinct > len(self.heads):
                self._grow()
        else:  # it takes the place of the one of its name around it
            self.link.append(self.link[around])
            self._relink(bucket, before, pos)
        return pos

    def _leave(self) -> None:
        """The innermost open element ends."""
        pos = len(self.kinds) - 1
        if self.kinds.pop():
            self.blocks.pop()
            if self.statements and self.statements[-1] == pos:
                self.statements.pop()
        else:
            _, before, bucket = self._innermost(self._name(pos))
            around = self.same[pos]
            if around < 0:
                self._relink(bucket, before, self.link[pos])
                self.distinct -= 1
            else:  # the one of its name around it is the innermost again
                self.link[around] = self.link[pos]
                self._relink(bucket, before, around)
        del self.names[pos], self.same[pos], self.link[pos]

    def _innermost(self, name: str) -> tuple[int, int, int]:
        """The innermost open element of no profile named ``name`` (-1: none), the one
        before it in its bucket (-1: none), and the bucket."""
        bucket = hash(name) & (len(self.heads) - 1)
        before, pos = -1, self.heads[bucket]
        while pos >= 0 and self._name(pos) != name:
            before, pos = pos, self.link[pos]
        return pos, before, bucket

    def _relink(self, bucket: int, before: int, pos: int) -> None:
        if before < 0:
            self.heads[bucket] = pos
        else:
            self.link[before] = pos

    def _grow(self) -> None:
        """Twice the buckets, so that there are no more names open than buckets: a
        bucket holds one name on average, however many are open."""
        old, mask = self.heads, 2 * len(self.heads) - 1
        self.heads = array(old.typecode, [-1]) * (mask + 1)
        for head in old:
            pos = head
            while pos >= 0:
                bucket, after = hash(self._name(pos)) & mask, self.link[pos]
                self.link[pos], self.heads[bucket] = self.heads[bucket], pos
                pos = after

    def _name(self, pos: int) -> str:
        """The name of the open element at ``pos``, in upper case, read where it stands."""
        match = _NAME.match(self.body, self.names[pos])
        return "" if match is None else match[0].upper()

    def close(self, name: str) -> None:
        """A closing tag ends the innermost open element of its name, kept or let go of
        past the depth limit, as long as no aggregate of the profile of another name is
        open in it. What is still open in it ends with it: an element of no profile, read
        as an aggregate because no text followed it, which was an empty leaf (a syntax
        error all the same). A closing tag of nothing open, or of an element outside an
        aggregate of the profile still open, is a syntax error and is skipped: the scan
        reads on. An aggregate of the profile is found as the innermost one open, one of
        no profile by its name in a hash table of the names open: neither is found slower
        for a hostile nesting, of one name or of many."""
        pos = self.blocks[-1]
        if name in _CODES:
            pos = pos if self.kinds[pos] == _CODES[name] else 0
        else:
            floor, pos = pos, self._innermost(name)[0]
            pos = pos if pos > floor else 0
        if not pos:
            self.error()
            return
        self._unwind(pos)
        self._end_top(closed=True)

    def _unwind(self, pos: int) -> None:
        """End what is open in the element at ``pos``, unclosed: a syntax error."""
        if len(self.kinds) - 1 > pos:
            self.error()
            while len(self.kinds) - 1 > pos:
                self._end_top(closed=False)

    def _end_top(self, *, closed: bool) -> None:
        """The innermost open element ends: one kept is finished; one let go of past the
        depth limit ended for the scan when it was let go of."""
        if self.stack[-1].pos == len(self.kinds) - 1:
            self.finish(closed=closed)
        else:
            self._leave()

    def finish(self, *, closed: bool) -> None:
        """The aggregate on top of the stack ends: ``closed`` by its own closing tag, or
        not (at a closing tag around it, or at the end of the file)."""
        done = self.stack.pop()
        self._leave()
        self.idle -= not done.reads
        self._ended(done, closed=closed)
        node = done.node
        if not node.children and done.attached and done.tag not in _STRUCTURE:
            children = self.stack[-1].children  # nothing in it is kept: drop it there
            if children and children[-1] is node:
                children.pop()

    def _ended(self, done: _Open, *, closed: bool) -> None:
        """What the scan reads of an aggregate that ended: one closed by its own closing
        tag, or not; or one let go of past the depth limit, ended as if closed there."""
        node, tag, found = done.node, done.tag, done.found
        node.closed = closed
        if tag == "CURRENCY" and not done.named:
            self.misshape()  # a currency that names none is never read as CURDEF
        if tag == "STMTTRN":
            if closed and done.record is not None and done.record.marked:  # intact, marked
                self._count_marker(found)
        elif done.collect and found is not None and tag in _ACCOUNTS:
            found.account(_account(node))
        elif done.collect and found is not None and tag == "LEDGERBAL" and closed:
            closing = _closing(node)
            if closing is not None:
                amount, day, written = closing
                found.closings[(amount, day, self._text(written))] = None
        if done.owns and found is not None:
            self._report(found)
        node.children = tuple(done.children)  # no room to grow, now that it ended

    def _report(self, found: _Found) -> None:
        """What a cash statement yields, now that it ended. A run of statements that
        yield the same shares one entry, so that junk repeating one costs no more: one
        that ended next to one that yields the same shares that one's, whichever ended
        first (statements nested in one another end from the innermost out). The
        currencies of its balances are kept as :meth:`_text` keeps them, so that comparing
        them with those of another statement, here or in :meth:`scanned`, takes a few
        steps for each balance, however long a currency a file writes."""
        curdef = self._text(found.curdef) if found.closings else None
        closings = tuple(
            dict.fromkeys(
                EodBalance(amount, day, currency)
                for amount, day, written in found.closings
                if (currency := written or curdef) is not None
            )
        )
        entry: _Entry = (found.card, found.accounts or [None], found.markers, closings)
        entries, slot = self.entries, found.slot
        for other in (slot - 1, slot + 1):
            shared = entries[other] if 0 <= other < len(entries) else None
            if shared is not None and shared == entry:
                entry = shared
                break
        entries[slot] = entry

    def scanned(self) -> tuple[Scanned, ...]:
        """What the file yields for the hold scan, each entry once, in the order found. A
        card's identity holds the issuer of its body (:meth:`_body_ended`): an entry a run
        of statements shares is read once, and again only where a card's issuer changes
        in the run. What the statements left is let go of as it is read, so that it and
        the result are not both kept: an account as it is read, unless the next statement
        shares its entry, which may read it again under another issuer; until then, it
        is replaced by the identity it is read as, which the result holds anyway.

        The entries are told apart in time proportional to what they hold, on any
        interpreter and whatever a file writes. An entry's closing balances are read once
        each time the entry is read, never for each of its accounts (as hashing a
        ``Scanned`` would, where a tuple's hash is not kept: Python 3.13 and before): they
        are numbered by their shape. The number is Python's randomized hash of the
        balances written out as bytes: a file can write amounts that make balances hash
        alike (an amount's hash is the amount, modulo 2**61 - 1), and many statements of
        them would each be compared with every other, but it cannot make the bytes of
        different ones hash alike. Two are compared, balance by balance, only where their
        numbers are equal: where the balances are, but for a chance a file cannot make.
        Each currency and issuer compares in a few steps (:meth:`_text`).

        An account's identity is looked up under itself, and, where it was found with
        other markers or balances, under its markers and its balances' number; a
        statement of no account, under its number (and its markers, if it carries any):
        what is kept to look an entry up is a few words, for each entry of the result."""
        shapes: dict[int, tuple[EodBalance, ...]] = {}  # each shape's balances, first read
        found: dict[Identity | int | tuple[Identity | None, bool, int], Scanned] = {}

        def number_of(closings: tuple[EodBalance, ...]) -> tuple[int, tuple[EodBalance, ...]]:
            """The number of a shape of closing balances, and its balances first read."""
            packed = array("q")
            for balance in closings:
                packed.extend((balance.amount, balance.day.toordinal(), hash(balance.currency)))
            number = hash(packed.tobytes())
            while (kept := shapes.setdefault(number, closings)) is not closings and (
                kept != closings
            ):
                number += 1  # another shape has the number: take the next one it has not
            return number, kept

        def add(
            identity: Identity | None,
            markers: bool,
            number: int,
            closings: tuple[EodBalance, ...],
        ) -> None:
            key: Identity | int | tuple[Identity | None, bool, int]
            if identity is None:
                key = (None, True, number) if markers else number
            else:
                kept = found.get(identity)
                if kept is None:
                    found[identity] = Scanned(identity, markers, closings)
                    return
                if kept.markers == markers and kept.closings is closings:
                    return
                key = (identity, markers, number)
            if key not in found:
                found[key] = Scanned(identity, markers, closings)

        entries, bounds, issuers = self.entries, self.bounds, self.issuers
        run = -1  # the run of bodies of one issuer the statement at `slot` is in
        read: tuple[_Entry, _Issuer] | None = None  # the entry read last, and its issuer
        for slot, entry in enumerate(entries):
            entries[slot] = None
            while run + 1 < len(bounds) and bounds[run + 1] <= slot:
                run += 1
            if entry is None:
                continue
            issuer = issuers[run] if run >= 0 else (None, None)
            card, accounts, markers, closings = entry
            if read is not None and read[0] is entry and (not card or read[1] == issuer):
                continue  # read already (a bank's identity holds no issuer)
            read = (entry, issuer)
            number, closings = number_of(closings)
            org, fid = issuer
            if card and slot + 1 < len(entries) and entries[slot + 1] is entry:
                for at, account in enumerate(accounts):  # kept, to be read again
                    accounts[at] = identity = _read_as(card, account, org, fid)
                    add(identity, markers, number, closings)
            else:
                accounts.reverse()
                while accounts:  # each let go of as it is read
                    add(_read_as(card, accounts.pop(), org, fid), markers, number, closings)
        if self.loose:
            add(None, True, *number_of(()))
        return tuple(found.values())


# --- the header -----------------------------------------------------------------------


def _body(data: bytes) -> tuple[str, bool, str | None]:
    """The text after the header, whether all of it is in its declared encoding, and the
    reason the header is refused for (None for the OFX 1.0.2 header).

    The body is read in the encoding the header declares (:func:`_header`): UTF-8, or
    ASCII for ``USASCII``. Where it is not all that (a stray byte, a byte above 127 in an
    ASCII file, a file cut off inside a character), each bad byte or cut sequence is read
    as U+FFFD, the replacement character: the file is refused, but all of it is still
    scanned, what follows a bad byte as much as what precedes it. The body behind a
    refused header is read all the same (as UTF-8), for the scan: every rejection scans
    every readable statement (section 5). Raises :class:`Refused`, with nothing to scan,
    only where there is no body to read: an XML declaration (OFX 2.x, an XML body this
    parser does not read), or no markup."""
    start = 3 if data.startswith(b"\xef\xbb\xbf") else 0
    if _XML.match(data, start):
        raise Refused(OFX2)
    first = data.find(b"<", start)
    if first < 0:
        raise Refused(NOT_OFX)
    refused, codec = _header(data, start, first)
    body = memoryview(data)[first:]
    try:
        return str(body, codec), True, refused
    except UnicodeDecodeError:
        pass  # the error holds a copy of the body: let go of it before reading it again
    return str(body, codec, "replace"), False, refused


def _header(data: bytes, start: int, end: int) -> tuple[str | None, str]:
    """Check the header, ``data[start:end]``, one row at a time: every row a ``key:value``
    pair in ASCII, the required rows present once each, in order, and a character set
    the profile reads. The reason it is refused for (None if it is not), and the codec
    its body is read in. Nothing of it is kept, however long it is.

    ``ENCODING`` is ``UTF-8`` or ``USASCII`` (the body then read as ASCII) and
    ``CHARSET`` is ``NONE``; a row left out declares nothing, and the body is UTF-8.
    Another value of either (``CHARSET:1252``), or either row twice, in whatever case its
    key is written, is a character set the parser would have to guess at: the file is
    refused for it, and never decoded as UTF-8 in its place."""
    seen = 0  # how many of the required rows came, in order
    wrong = newer = twice = False
    declared: dict[str, str] = {}  # ENCODING's and CHARSET's values, as written
    for row in _ROW.finditer(data, start, end):
        if not row[0].isascii():
            return NOT_OFX, "utf-8"
        key, colon, value = row[0].decode("ascii").partition(":")
        if not colon:
            if key.strip():
                return NOT_OFX, "utf-8"
            continue
        key, value = key.strip(), value.strip()
        if key == "OFXHEADER" and value.startswith("2"):
            newer = True
        if key in _REQUIRED_KEYS:
            if seen < len(_REQUIRED) and (key, value) == _REQUIRED[seen]:
                seen += 1
            else:
                wrong = True
        elif (declaring := key.upper()) in _DECLARING:
            twice = twice or declaring in declared
            declared[declaring] = value
    if wrong or seen != len(_REQUIRED):
        return (OFX2 if newer else HEADER), "utf-8"
    codec = _ENCODINGS.get(declared.get("ENCODING", "UTF-8"))
    if twice or codec is None or declared.get("CHARSET", "NONE") not in _CHARSETS:
        return CHARSET, "utf-8"
    return None, codec


# --- values ---------------------------------------------------------------------------


def _moment(text: str | None) -> Moment | None:
    if text is None:
        return None
    match = _DATE.fullmatch(text)
    if match is None:
        return Moment(None, None)
    year, month, day, hour, minute, second, fraction = match.groups()
    try:
        when = datetime.date(int(year), int(month), int(day))
    except ValueError:
        return Moment(None, None)
    if hour is None:
        return Moment(when, None)
    # A fraction of a second is part of the time: ``000000.001`` is not midnight. One
    # of zeros only is no fraction.
    fraction = (fraction or "").rstrip("0")
    return Moment(when, f"{hour}{minute}{second}" + (f".{fraction}" if fraction else ""))


def _cents(text: str | None) -> tuple[int | None, _AmountState]:
    if text is None:
        return None, "missing"
    if _AMOUNT.fullmatch(text) is None:
        return None, "invalid"
    try:
        value = Decimal(text)  # exact: a Decimal made from a string is never rounded
        # Scaled in a context wide enough to hold every digit, and trapping any
        # rounding: whole cents are decided on the exact value, never on one the
        # default 28-digit context rounded.
        with localcontext() as context:
            context.prec = len(value.as_tuple().digits) + 2
            context.traps[Inexact] = context.traps[Rounded] = True
            scaled = value.scaleb(2)
            whole = scaled == scaled.to_integral_value()
    except (InvalidOperation, Inexact, Rounded):  # cannot happen at that precision
        return None, "invalid"
    if not whole:
        return None, "fraction"
    cents = int(scaled)
    if not _CENTS_MIN <= cents <= _CENTS_MAX:
        return None, "range"
    return cents, "ok"


def _currency(node: _Node, default: str | None) -> str | None:
    """A line's or a balance's currency: its ``CURRENCY`` aggregate's ``CURSYM``, else
    ``default`` (the statement's ``CURDEF``). A ``CURRENCY`` that names none gives none,
    never the default (and the file is refused for it)."""
    aggregate = node.child("CURRENCY")
    return default if aggregate is None else aggregate.text("CURSYM")


def _line(node: _Node, ordinal: int, curdef: str | None) -> Line:
    amount, state = _cents(node.text("TRNAMT"))
    posted = _moment(node.text("DTPOSTED"))
    return Line(
        ordinal=ordinal,
        fitid=node.text("FITID"),
        posted=None if posted is None else posted.day,
        amount=amount,
        amount_state=state,
        currency=_currency(node, curdef),
        name=_verbatim(node, "NAME"),
        memo=_verbatim(node, "MEMO"),
        correct_fitid=node.present("CORRECTFITID"),
        correct_action=node.present("CORRECTACTION"),
        reversal_fitid=node.present("REVERSALFITID"),
    )


def _verbatim(node: _Node, tag: str) -> str:
    leaf = node.child(tag)
    return "" if leaf is None or leaf.value is None else leaf.value


def _balance(node: _Node, amount_tag: str, curdef: str | None) -> Balance:
    amount, state = _cents(node.text(amount_tag))
    return Balance(amount, state, _moment(node.text("DTASOF")), _currency(node, curdef))


def _money(bal: _Node) -> bool:
    """Whether a ``BALLIST`` entry is a balance. One whose ``BALTYPE`` is ``PERCENT`` or
    ``NUMBER`` is a rate or a count, no amount of money: not a balance, and not read. One
    of another type, or of none, is read as money, held to the amount rules."""
    return bal.text("BALTYPE") not in _NOT_MONEY


def _account(node: _Node) -> _Account:
    return (
        node.text("ACCTID"),
        node.text("BANKID"),
        node.text("BRANCHID"),
        node.text("ACCTTYPE"),
    )


def _identity(card: bool, account: _Account, org: str | None, fid: str | None) -> Identity:
    acctid, bankid, branchid, accttype = account
    if card:
        return Identity("card", acctid, org=org, fid=fid)
    return Identity("bank", acctid, bankid=bankid, branchid=branchid, accttype=accttype)


def _read_as(card: bool, account: _Held, org: str | None, fid: str | None) -> Identity | None:
    """The identity of an account the scan holds, a card's under the issuer ``org``,
    ``fid``: of what its aggregate says or, read already under another issuer, of the
    identity it was read as (:meth:`_Parse.scanned`)."""
    if account is None:
        return None
    if not isinstance(account, Identity):
        return _identity(card, account, org, fid)
    if not card:
        return account  # a bank's identity holds no issuer
    return Identity("card", account.acctid, org=org, fid=fid)


def _statement(node: _Node, org: str | None, fid: str | None) -> Statement:
    """The statement of a well-formed ``STMTRS`` or ``CCSTMTRS`` node."""
    card = node.tag == "CCSTMTRS"
    curdef = node.text("CURDEF")
    account = node.child("CCACCTFROM" if card else "BANKACCTFROM") or _Node("none")
    tranlist = node.child("BANKTRANLIST") or _Node("none")
    records = [
        _line(record, ordinal, curdef)
        for ordinal, record in enumerate(c for c in tranlist.children if c.tag == "STMTTRN")
        if record.closed
    ]
    ledger = node.child("LEDGERBAL")
    available = node.child("AVAILBAL")
    others = node.child("BALLIST") or _Node("none")
    return Statement(
        kind="card" if card else "bank",
        identity=_identity(card, _account(account), org, fid),
        curdef=curdef,
        start=_moment(tranlist.text("DTSTART")),
        end=_moment(tranlist.text("DTEND")),
        ledger_balance=None
        if ledger is None or not ledger.closed
        else _balance(ledger, "BALAMT", curdef),
        other_balances=(
            ()
            if available is None or not available.closed
            else (_balance(available, "BALAMT", curdef),)
        )
        + tuple(
            _balance(bal, "VALUE", curdef)
            for bal in others.children
            if bal.tag == "BAL" and _money(bal)
        ),
        lines=tuple(records),
    )


# --- the scan -------------------------------------------------------------------------


def _end_of_day(balance: Balance | None) -> EodBalance | None:
    """The balance as one usable for comparing, if it is one."""
    if (
        balance is not None
        and balance.amount_state == "ok"
        and balance.amount is not None
        and balance.asof is not None
        and balance.asof.day is not None
        and balance.asof.time in _END_OF_DAY
        and balance.currency is not None
    ):
        return EodBalance(balance.amount, balance.asof.day, balance.currency)
    return None


def _closing(node: _Node) -> _Closing | None:
    """An intact ``LEDGERBAL`` as the scan reads it, if it is an end-of-day closing
    balance: its amount, its day, and its ``CURSYM`` (None: the statement's ``CURDEF``).
    Of a repeated leaf, the first value is read; a ``CURRENCY`` that names none makes it
    none, never one in ``CURDEF``."""
    aggregate = node.child("CURRENCY")
    currency = None if aggregate is None else aggregate.text("CURSYM")
    if aggregate is not None and currency is None:
        return None
    amount, state = _cents(node.text("BALAMT"))
    asof = _moment(node.text("DTASOF"))
    if (
        state != "ok"
        or amount is None
        or asof is None
        or asof.day is None
        or asof.time not in _END_OF_DAY
    ):
        return None
    return amount, asof.day, currency


def scan(statement: Statement) -> Scanned:
    """What ``statement`` yields for the hold scan (section 5)."""
    closing = _end_of_day(statement.ledger_balance)
    return Scanned(
        statement.identity,
        any(line.has_marker for line in statement.lines),
        () if closing is None else (closing,),
    )


# --- the entry point ------------------------------------------------------------------


def read_statements(data: bytes) -> Statement:
    """The one statement the OFX file ``data`` holds.

    Raises :class:`Refused` for a file that is OFX 2.x, has another header, declares a
    character set other than UTF-8 or ASCII, does not parse (a syntax error; a byte that
    is not in its encoding, an element the profile allows once repeated, an element read
    out of its place, an aggregate written as a leaf, a ``CURRENCY`` that names none, or
    a tag name not in upper case, included), holds several statements (one nested in
    another included), or holds an investment statement. The refusal carries what the
    readable statements yield for the hold scan, behind a refused header too, and, for
    several statements, whether the file would not parse even if it held one
    (:attr:`Refused.malformed`): what is misshapen is found in every statement.
    """
    body, decoded, header = _body(data)
    parse = _Parse(body)
    del body  # the parse lets go of it once it is read
    if not decoded:
        parse.error()  # cut off inside a character, or a byte not in its encoding
    parse.run()
    scanned = parse.scanned()
    if header is not None:
        raise Refused(header, scanned)  # the header's reason; the body is still scanned
    if parse.broken or parse.tops != 1 or parse.top != "OFX":
        raise Refused(NOT_OFX, scanned)
    if parse.cash + parse.invest > 1:
        raise Refused(MULTIPLE, scanned, investment=parse.invest > 0, malformed=parse.misshapen)
    if parse.invest:
        raise Refused(INVESTMENT, scanned)
    if parse.statement is None or parse.misshapen:
        raise Refused(NOT_OFX, scanned)
    org, fid = parse.issuer or (None, None)
    return _statement(parse.statement, org, fid)
