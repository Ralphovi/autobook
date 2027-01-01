"""``autobook propose``: admission of OFX statements into the staging store.

Proposal 0005 sections 4.2, 4.3, 4.6, 5 and 11, and the driver contract of #158. Every
statement is built by ``tests/fixtures/synthetic/ofx_builder.py`` (standard library
only, everything invented); the ledger and ``config.toml`` are written to ``tmp_path``,
and ``XDG_DATA_HOME`` is ``tmp_path``, so the store is too. The command is called as
``autobook.cli.main([...])``, and once as the installed command in a process of its own
(what reaches its standard output); the store is read back with the standard library's
``sqlite3``, independently of ``autobook.staging``.

Nothing of Autobook is imported at module scope or in a fixture: a missing module
must fail a test, not the collection.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tests.fixtures.synthetic import ofx_builder as b

# --- the world: a ledger, a configuration, a store, all in tmp_path ----------------------

# Every source account declares its currencies on its `open`, as admission requires, but
# Assets:Bare, which declares none (Beancount then allows any). Assets:Checking declares
# GBP too, which its source does not configure.
ACCOUNTS = """\
option "operating_currency" "EUR"
2020-01-01 open Assets:Checking EUR,GBP
2020-01-01 open Assets:Bare
2020-01-01 open Assets:Savings EUR
2020-01-01 open Assets:Old EUR
2020-01-01 open Assets:Extra EUR
2020-01-01 open Assets:Closed EUR
2025-12-31 close Assets:Closed
2026-02-01 open Assets:Late EUR
2020-01-01 open Assets:Multi EUR,USD
2020-01-01 open Liabilities:Card EUR
2020-01-01 open Liabilities:Card2 EUR
2020-01-01 open Expenses:Food
"""

# What the statements here imply each account held before them: a first statement that
# states a closing balance has to agree with it (proposal 0005 section 5).
LEDGER = (
    ACCOUNTS
    + """\
2020-01-01 open Equity:Opening
2020-01-02 * "SYNTHETIC OPENING"
  Assets:Checking  1000.00 EUR
  Equity:Opening
2020-01-02 * "SYNTHETIC OPENING"
  Assets:Old  1000.00 EUR
  Equity:Opening
2020-01-02 * "SYNTHETIC OPENING"
  Assets:Savings  1000.00 EUR
  Equity:Opening
2020-01-02 * "SYNTHETIC OPENING"
  Assets:Extra  1000.00 EUR
  Equity:Opening
"""
)

SOURCES = """\
[[sources]]
account = ["Assets", "Checking"]
kind = "bank"
bankid = "111000"
acctid = "ACCT-0001"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Assets", "Savings"]
kind = "bank"
bankid = "222000"
acctid = "ACCT-0002"
accttype = "SAVINGS"
ids = "bank"
currencies = ["EUR", "USD"]

[[sources]]
account = ["Liabilities", "Card"]
kind = "card"
acctid = "CARD-0001"
issuer = { org = "EXAMPLE CARD" }
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Liabilities", "Card2"]
kind = "card"
acctid = "CARD-0001"
issuer = { fid = "9001" }
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Assets", "Old"]
kind = "bank"
bankid = "333000"
acctid = "ACCT-0004"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]
periodless = true

[[sources]]
account = ["Assets", "Missing"]
kind = "bank"
bankid = "444000"
acctid = "ACCT-0005"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Assets", "Closed"]
kind = "bank"
bankid = "555000"
acctid = "ACCT-0006"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Assets", "Late"]
kind = "bank"
bankid = "666000"
acctid = "ACCT-0007"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Assets", "Multi"]
kind = "bank"
bankid = "888000"
acctid = "ACCT-0010"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR", "USD"]

[[sources]]
account = ["Assets", "Bare"]
kind = "bank"
bankid = "999000"
acctid = "ACCT-0011"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]
"""

EXTRA = """
[[sources]]
account = ["Assets", "Extra"]
kind = "bank"
bankid = "777000"
acctid = "ACCT-0009"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]
"""

TABLES = ("statements", "proposals", "statement_lines", "correction_holds")


class Result(NamedTuple):
    code: int
    out: str
    err: str


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def records(*pairs: tuple[str, str]) -> bytes:
    """The ``--originals-from -`` input: ``checksum<TAB>path`` records ended by NUL."""
    return b"".join(c.encode() + b"\t" + os.fsencode(p) + b"\0" for c, p in pairs)


class World:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
        self.root = root
        self.monkeypatch = monkeypatch
        self.capsys = capsys
        self.config = root / "config.toml"
        self.store = root / "autobook" / "staging.sqlite3"
        self.count = 0
        (root / "ledger.beancount").write_text(LEDGER, encoding="utf-8")
        (root / "in").mkdir()
        self.write_config()

    def write_config(self, extra: str = "", head: str | None = None) -> None:
        head = head or 'main = "ledger.beancount"\nowned = "autobook.beancount"\n'
        text = f"[ledger]\n{head}\n{SOURCES}{extra}"
        self.config.write_text(text, encoding="utf-8")

    def book(self, account: str, amount: str, currency: str = "EUR") -> None:
        """Book ``amount`` to ``account`` long before any statement, so that the ledger
        holds what a test's statements imply it did before them."""
        with (self.root / "ledger.beancount").open("a", encoding="utf-8") as ledger:
            ledger.write(
                f'2020-01-03 * "SYNTHETIC OPENING"\n  {account}  {amount} {currency}\n'
                "  Equity:Opening\n"
            )

    def put(self, data: bytes, name: str | None = None) -> str:
        self.count += 1
        path = self.root / "in" / (name or f"file-{self.count}.ofx")
        path.write_bytes(data)
        return str(path)

    def propose(
        self,
        *paths: str,
        producers: tuple[tuple[str, str], ...] = (),
        originals: bytes | None = None,
        as_json: bool = False,
        extra: tuple[str, ...] = (),
    ) -> Result:
        cli = importlib.import_module("autobook.cli")
        argv = ["propose", "--config", str(self.config)]
        for path, value in producers:
            argv += ["--producer", path, value]
        if originals is not None:
            argv += ["--originals-from", "-"]
            self.monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(originals)))
        if as_json:
            argv.append("--json")
        argv += [*extra, *paths]
        self.capsys.readouterr()
        try:
            code = cli.main(argv)
        except SystemExit as exc:  # argparse refused the command line
            pytest.fail(f"argparse refused `autobook {' '.join(argv[:1])}`: exit {exc.code}")
        captured = self.capsys.readouterr()
        return Result(code, captured.out, captured.err)

    def admit(self, data: bytes, **kwargs: Any) -> Result:
        result = self.propose(self.put(data), **kwargs)
        assert result.code == 0, result.err
        return result

    # -- reading the store back, independently of autobook.staging --

    def query(self, sql: str, *args: object) -> list[dict[str, Any]]:
        if not self.store.exists():
            return []
        db = sqlite3.connect(f"file:{self.store}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in db.execute(sql, args)]
        finally:
            db.close()

    def snapshot(self) -> dict[str, list[tuple[Any, ...]]]:
        return {
            table: sorted(tuple(row.values()) for row in self.query(f"SELECT * FROM {table}"))  # noqa: S608
            for table in TABLES
        }

    def statement(self, data: bytes) -> dict[str, Any]:
        rows = self.query("SELECT * FROM statements WHERE checksum = ?", checksum(data))
        assert len(rows) == 1
        return rows[0]

    def staged(self, data: bytes) -> tuple[int, int]:
        """The proposals and statement_lines rows of the file."""
        ck = checksum(data)
        proposals = self.query("SELECT * FROM proposals WHERE statement_checksum = ?", ck)
        lines = self.query("SELECT * FROM statement_lines WHERE statement_checksum = ?", ck)
        return len(proposals), len(lines)


def _environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> World:
    _environment(tmp_path, monkeypatch)
    return World(tmp_path, monkeypatch, capsys)


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """Put descriptor 1 back after each test.

    The command leaves it on standard error for the rest of the process it runs in,
    which here is the test process.
    """
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


@pytest.fixture
def world_at_the_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> World:
    """A world whose output is captured at descriptors 1 and 2 (``capfd``), so that what
    is written past ``sys.stdout``, to the descriptor itself, shows where it went."""
    _environment(tmp_path, monkeypatch)
    return World(tmp_path, monkeypatch, capfd)


# --- statements ------------------------------------------------------------------------

SAVINGS = {"bankid": "222000", "acctid": "ACCT-0002", "accttype": "SAVINGS"}
MULTI = {"bankid": "888000", "acctid": "ACCT-0010"}


def jan(**kw: Any) -> b.Stmt:
    base: dict[str, Any] = {
        "start": "20260101",
        "end": "20260131",
        "balance": "985.00",
        "txns": [
            b.Txn("A-1", "20260105", "-10.00", memo="synthetic one"),
            b.Txn("A-2", "20260110", "-5.00", memo="synthetic two"),
        ],
    }
    return b.Stmt(**{**base, **kw})


def feb(**kw: Any) -> b.Stmt:
    base: dict[str, Any] = {
        "start": "20260201",
        "end": "20260228",
        "balance": "965.00",
        "txns": [b.Txn("B-1", "20260203", "-20.00", memo="synthetic three")],
    }
    return b.Stmt(**{**base, **kw})


def mar(**kw: Any) -> b.Stmt:
    base: dict[str, Any] = {
        "start": "20260301",
        "end": "20260331",
        "balance": "965.00",
        "txns": [],
    }
    return b.Stmt(**{**base, **kw})


def card(**kw: Any) -> b.Stmt:
    base: dict[str, Any] = {
        "kind": "card",
        "acctid": "CARD-0001",
        "balance": "-30.00",
        "txns": [b.Txn("C-1", "20260106", "-30.00", memo="synthetic card")],
    }
    return b.Stmt(**{**base, **kw})


def file_of(*parts: Any, **kw: Any) -> bytes:
    return b.ofx(*parts, **kw)


def card_file(**kw: Any) -> bytes:
    return b.ofx(card(**kw), org="EXAMPLE CARD", fid="1111")


# --- 2. each rejection rejects the whole statement and stages nothing ---------------------


@dataclass
class Case:
    name: str
    data: bytes
    reason: str
    setup: tuple[tuple[bytes, str | None], ...] = field(default=())
    original: str | None = None


def _after(*files: bytes) -> tuple[tuple[bytes, str | None], ...]:
    return tuple((f, None) for f in files)


JAN = file_of(jan())
JAN_SAVINGS = file_of(
    jan(**SAVINGS, txns=[b.Txn("F-1", "20260105", "-10.00")], balance="990.00")
)
FEB = file_of(feb())
# A January whose only stated balance is in USD: it carries EUR and USD.
JAN_MULTI_USD = file_of(
    jan(**MULTI, txns=[], balance=None, other_balances=[("5.00", "20260131", "USD")])
)
FEB_MULTI_EUR = file_of(feb(**MULTI, txns=[], balance=None))
# A February that carries EUR only: its USD balance has no date, so it carries nothing.
FEB_MULTI_UNDATED_USD = file_of(
    feb(**MULTI, txns=[], balance=None, other_balances=[("5.00", None, "USD")])
)
# Februaries that carry EUR only: their USD balance is dated but states no amount, so it
# dates nothing and carries nothing (section 4.6 rule 2).
FEB_MULTI_EMPTY_USD = file_of(
    feb(**MULTI, txns=[], balance=None, other_balances=[("", "20260228", "USD")])
)
FEB_MULTI_EMPTY_CLOSING_USD = file_of(
    feb(**MULTI, txns=[], balance=None, balance_empty=True, balance_currency="USD")
)
FEB_MULTI_EMPTY_AVAILABLE_USD = file_of(
    feb(**MULTI, txns=[], balance=None, available=("", "20260228", "USD"))
)


def _insert(data: bytes, before: str, text: str) -> bytes:
    """``data`` with ``text`` written just before the first ``before``."""
    at = data.index(before.encode())
    return data[:at] + text.encode() + data[at:]


def _swap(data: bytes, tag: str, text: str) -> bytes:
    """``data`` with its first ``tag`` element, from its start tag to its end tag,
    written as ``text``."""
    start = data.index(f"<{tag}>".encode())
    end = data.index(f"</{tag}>".encode(), start) + len(f"</{tag}>")
    return data[:start] + text.encode() + data[end:]


def _slashed(data: bytes, tag: str, nth: int = 1, slash: str = "/") -> bytes:
    """``data`` with the ``nth`` closing tag of ``tag`` written with the ``/`` of an empty
    element (``</TAG/>``), which only a start tag may have."""
    end = f"</{tag}>".encode()
    at = -1
    for _ in range(nth):
        at = data.index(end, at + 1)
    return data[:at] + f"</{tag}{slash}>".encode() + data[at + len(end) :]


# CURRENCY aggregates that name no currency: never read as CURDEF.
NAMELESS_CURRENCIES = {
    "no-cursym": "<CURRENCY><CURRATE>0.92</CURRATE></CURRENCY>\n",
    "a-leaf-with-text": "<CURRENCY>USD</CURRENCY>\n",
    "self-closed": "<CURRENCY />\n",
    "empty-cursym": "<CURRENCY><CURRATE>1.0</CURRATE><CURSYM></CURSYM></CURRENCY>\n",
    "self-closed-cursym": "<CURRENCY><CURSYM /></CURRENCY>\n",
}


def _stmttrn(txn: b.Txn) -> str:
    """One ``STMTTRN`` as the builder writes it, and nothing around it."""
    text = b.statement(jan(txns=[txn]))
    return text[text.index("<STMTTRN>") : text.index("</STMTTRN>")] + "</STMTTRN>\n"


# A record in a BANKTRANLIST nested inside the list: never dropped, the file is refused.
NESTED_RECORD = _insert(
    JAN,
    "</BANKTRANLIST>",
    "<BANKTRANLIST>" + _stmttrn(b.Txn("A-9", "20260120", "-500.00")) + "</BANKTRANLIST>\n",
)
# The same, the nested record a correction.
NESTED_CORRECTION = _insert(
    JAN,
    "</BANKTRANLIST>",
    "<XWRAP><BANKTRANLIST>"
    + _stmttrn(b.Txn("A-9", "20260120", "-1.00", correct_action="DELETE"))
    + "</BANKTRANLIST></XWRAP>\n",
)
# A first statement whose second record is written in lower case.
LOWER_CASE_RECORD = _insert(
    JAN,
    "</BANKTRANLIST>",
    _stmttrn(b.Txn("A-9", "20260120", "-5.00"))
    .replace("<STMTTRN>", "<stmttrn>")
    .replace("</STMTTRN>", "</stmttrn>"),
)
# Markup that is no tag, written in a memo: a syntax error, never text (a converter of the
# profile writes a `<` in text as `&lt;`).
NO_TAGS = {
    "text-after-the-name": "<B x>",
    "no-closing-bracket": "<B",
    "a-closing-tag-with-text-after-the-name": "</B x>",
    "a-declaration": "<!B>",
    "a-processing-instruction": "<?B?>",
    "a-closing-slash-without-a-name": "</ >",
}
# A second record, -500.00, written in markup that is no tag behind an unclosed NAME: read
# as text, the NAME would swallow it, and the statement would be admitted without it.
HIDDEN_RECORD = _swap(
    JAN,
    "NAME",
    "<NAME>SYNTHETIC SHOP\n</STMTTRN x>\n<STMTTRN x>\n<TRNTYPE x>DEBIT\n"
    "<DTPOSTED x>20260106\n<TRNAMT x>-500.00\n<FITID x>A-9\n",
)
# Elements of every level, leaves and aggregates, whose closing tag `_slashed` writes with
# the slash of an empty element.
SLASHED_TAGS = (
    "NAME", "MEMO", "TRNAMT", "FITID", "DTPOSTED", "STMTTRN", "BANKTRANLIST", "DTEND",
    "LEDGERBAL", "BALAMT", "BANKACCTFROM", "ACCTID", "CURDEF", "STMTRS", "FI", "OFX",
)  # fmt: skip
# Any other malformed closing tag, written in place of an element's own: text after the
# name, or no `>` before the next tag.
MALFORMED_ENDS = {
    "text-after-a-memos-name": ("MEMO", "</MEMO x>"),
    "text-after-a-records-name": ("STMTTRN", "</STMTTRN x>"),
    "a-transaction-lists-without-its-bracket": ("BANKTRANLIST", "</BANKTRANLIST"),
    "a-closing-balances-without-its-bracket": ("LEDGERBAL", "</LEDGERBAL"),
}
# Headers declaring the body's character set: one the profile does not read (cp1252), and
# ASCII, which holds no byte above 127 (0005 section 4.6 rule 1).
USASCII_1252 = b.HEADER.replace("ENCODING:UTF-8", "ENCODING:USASCII").replace(
    "CHARSET:NONE", "CHARSET:1252"
)
USASCII = b.HEADER.replace("ENCODING:UTF-8", "ENCODING:USASCII")
# A name that is valid UTF-8 and not ASCII: in cp1252 its two bytes are two other letters.
ACCENTED_NAME = "SYNTHETIC \xc9 SHOP"
# Not the same bytes as JAN, but the same statement: another conversion of one original.
JAN_RECONVERTED = file_of(
    jan(txns=[b.Txn("A-1", "20260105", "-10.00", memo="synthetic one "), jan().txns[1]])
)
# Digits other than ASCII's, which name the same numbers. No OFX 1.0.2 converter writes
# one, and none is read as a number.
FULLWIDTH = str.maketrans("0123456789", "".join(chr(0xFF10 + n) for n in range(10)))
ARABIC_INDIC = str.maketrans("0123456789", "".join(chr(0x0660 + n) for n in range(10)))
OTHER_DIGITS = {"fullwidth": FULLWIDTH, "arabic-indic": ARABIC_INDIC}
CASES = [
    Case("parse", b"this is not an OFX file", "does not parse as OFX"),
    Case("ofx2", b"<?xml version='1.0'?><OFX></OFX>", "OFX 2.x is not supported"),
    Case(
        "header",
        file_of(jan(), header=b.HEADER.replace("102", "103")),
        "unsupported OFX header",
    ),
    Case(
        # Never decoded as UTF-8 in its place: the name would be staged as other letters
        # than the file says.
        "another-character-set",
        file_of(
            jan(txns=[b.Txn("A-1", "20260105", "-10.00", name=ACCENTED_NAME)]),
            header=USASCII_1252,
        ),
        "unsupported character set",
    ),
    Case(
        "a-byte-above-127-in-an-ascii-file",
        file_of(
            jan(txns=[b.Txn("A-1", "20260105", "-10.00", name=ACCENTED_NAME)]), header=USASCII
        ),
        "does not parse as OFX",
    ),
    Case("multiple", file_of(jan(), jan(acctid="ACCT-0003")), "holds more than one statement"),
    Case(
        "nested-statement",
        _insert(
            JAN, "<LEDGERBAL>", "<XWRAP>" + b.statement(feb(acctid="ACCT-0003")) + "</XWRAP>"
        ),
        "holds more than one statement",
    ),
    Case("nested-transaction-list", NESTED_RECORD, "does not parse as OFX"),
    Case("nested-correction-record", NESTED_CORRECTION, "does not parse as OFX"),
    Case("lower-case-record", LOWER_CASE_RECORD, "does not parse as OFX"),
    *[
        Case(
            f"markup-that-is-no-tag-{name}",
            _swap(JAN, "MEMO", f"<MEMO>synthetic one {text}</MEMO>"),
            "does not parse as OFX",
        )
        for name, text in NO_TAGS.items()
    ],
    Case("a-record-hidden-behind-an-unclosed-name", HIDDEN_RECORD, "does not parse as OFX"),
    *[
        # Only a start tag has an empty form: a closing tag written with its `/` refuses
        # the file, though it is still read as the closing tag it names.
        Case(
            f"closing-tag-with-a-slash-{tag.lower()}",
            _slashed(JAN, tag),
            "does not parse as OFX",
        )
        for tag in SLASHED_TAGS
    ],
    Case(
        "closing-tag-with-a-space-and-a-slash",
        _slashed(JAN, "MEMO", 2, " /"),
        "does not parse as OFX",
    ),
    *[
        # Any other malformed closing tag is markup that is no tag: it refuses the file.
        Case(
            f"malformed-closing-tag-{name}",
            JAN.replace(f"</{tag}>".encode(), written.encode(), 1),
            "does not parse as OFX",
        )
        for name, (tag, written) in MALFORMED_ENDS.items()
    ],
    *[
        # A CURRENCY that names no currency is never the statement's CURDEF.
        Case(f"line-currency-{name}", _insert(JAN, "</STMTTRN>", text), "does not parse as OFX")
        for name, text in NAMELESS_CURRENCIES.items()
    ],
    *[
        Case(
            f"closing-balance-currency-{name}",
            _insert(JAN, "</LEDGERBAL>", text),
            "does not parse as OFX",
        )
        for name, text in NAMELESS_CURRENCIES.items()
    ],
    # An aggregate of the profile written as a leaf: it does not parse, never "no closing
    # balance", "no account", "no period" or "no record".
    Case(
        "closing-balance-written-as-a-leaf",
        _swap(JAN, "LEDGERBAL", "<LEDGERBAL>985.00</LEDGERBAL>"),
        "does not parse as OFX",
    ),
    Case(
        "account-written-as-a-leaf",
        _swap(JAN, "BANKACCTFROM", "<BANKACCTFROM>ACCT-0001</BANKACCTFROM>"),
        "does not parse as OFX",
    ),
    Case(
        "transaction-list-written-as-a-leaf",
        _swap(JAN, "BANKTRANLIST", "<BANKTRANLIST>20260131</BANKTRANLIST>"),
        "does not parse as OFX",
    ),
    Case(
        "record-written-as-a-leaf",
        _insert(JAN, "</BANKTRANLIST>", "<STMTTRN>A-9</STMTTRN>\n"),
        "does not parse as OFX",
    ),
    Case(
        "record-written-as-an-empty-element",
        _insert(JAN, "</BANKTRANLIST>", "<STMTTRN />\n"),
        "does not parse as OFX",
    ),
    Case(
        "closing-balance-written-as-an-empty-element",
        _swap(JAN, "LEDGERBAL", "<LEDGERBAL />"),
        "does not parse as OFX",
    ),
    Case(
        "investment",
        file_of(b.investment_statement()),
        "investment statements are not supported yet",
    ),
    Case(
        "line-without-date",
        file_of(jan(txns=[b.Txn("A-1", None, "-1.00")])),
        "line without a date, an amount or a currency",
    ),
    Case(
        "line-without-amount",
        file_of(jan(txns=[b.Txn("A-1", "20260105", None)])),
        "line without a date, an amount or a currency",
    ),
    Case(
        "line-without-currency",
        file_of(jan(curdef=None, balance=None, txns=[b.Txn("A-1", "20260105", "-1.00")])),
        "line without a date, an amount or a currency",
    ),
    *[
        # An amount or a date in digits other than ASCII's is none: never read as the
        # number those digits name.
        Case(
            f"line-{field}-in-{name}-digits",
            file_of(jan(txns=[b.Txn("A-1", **{field: value.translate(digits)})])),
            "line without a date, an amount or a currency",
        )
        for name, digits in OTHER_DIGITS.items()
        for field, value in (("amount", "-10.00"), ("posted", "20260105"))
    ],
    Case(
        "line-amount-with-one-arabic-indic-digit",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "-10.0" + "0".translate(ARABIC_INDIC))])),
        "line without a date, an amount or a currency",
    ),
    Case(
        "closing-balance-in-arabic-indic-digits",
        file_of(jan(balance="985.00".translate(ARABIC_INDIC))),
        "does not parse as OFX",
    ),
    Case(
        "period-start-in-fullwidth-digits",
        file_of(jan(start="20260101".translate(FULLWIDTH))),
        "period missing",
    ),
    Case(
        "no-statement-currency",
        file_of(jan(curdef=None, balance=None, txns=[])),
        "statement currency missing",
    ),
    Case(
        "sub-cent-line",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "-10.005")])),
        "amount not in whole cents",
    ),
    Case("sub-cent-balance", file_of(jan(balance="985.005")), "amount not in whole cents"),
    Case(
        # AVAILBAL is a stated balance like any other: its amount is whole cents.
        "sub-cent-available-balance",
        file_of(jan(available=("10.005", "20260131", None))),
        "amount not in whole cents",
    ),
    Case(
        "sub-cent-available-balance-without-a-closing-one",
        file_of(jan(balance=None, available=("10.005", "20260131", None))),
        "amount not in whole cents",
    ),
    Case(
        "available-balance-out-of-range",
        file_of(jan(available=("92233720368547758.08", "20260131", None))),
        "amount out of range",
    ),
    Case(
        # A BALLIST entry of money (BALTYPE DOLLAR) is a stated balance: its amount is
        # whole cents. Only a rate or a count is no balance.
        "sub-cent-balance-list-entry",
        file_of(jan(other_balances=[("10.005", "20260131", "EUR")])),
        "amount not in whole cents",
    ),
    Case(
        "sub-cent-line-beyond-28-digits",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "1.000000000000000000000000000001")])),
        "amount not in whole cents",
    ),
    Case(
        "sub-cent-balance-beyond-28-digits",
        file_of(jan(txns=[], balance="12345678901234567890123456.785")),
        "amount not in whole cents",
    ),
    Case(
        "line-amount-out-of-range",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "-92233720368547758.09")])),
        "amount out of range",
    ),
    Case(
        "balance-amount-out-of-range",
        file_of(jan(txns=[], balance="92233720368547758.08")),
        "amount out of range",
    ),
    Case(
        "two-balance-currencies",
        file_of(jan(other_balances=[("5.00", "20260131", "USD")])),
        "balances in more than one currency",
    ),
    Case(
        "unconfigured", file_of(jan(acctid="ACCT-9999")), "account identity is not configured"
    ),
    Case(
        "another-branch",
        file_of(jan(branchid="BR-1")),
        "account identity is not configured",
    ),
    Case(
        "several-sources",
        file_of(card(), org="EXAMPLE CARD", fid="9001"),
        "account identity matches several sources",
    ),
    Case(
        "card-issuer-missing",
        file_of(card(), org=None, fid=None),
        "card issuer not established",
    ),
    Case(
        # The issuer is the sign-on's: an FI inside the statement establishes nothing.
        "card-issuer-inside-the-statement",
        _insert(
            file_of(card(), org=None, fid=None),
            "<CCACCTFROM>",
            "<FI><ORG>EXAMPLE CARD</ORG></FI>\n",
        ),
        "does not parse as OFX",
    ),
    Case(
        "currency-not-on-open",
        file_of(jan(**SAVINGS, curdef="USD", txns=[], balance=None)),
        "currency not declared by the ledger account",
    ),
    Case(
        "line-currency-not-on-open",
        file_of(jan(**SAVINGS, txns=[b.Txn("F-1", "20260105", "-1.00", currency="USD")])),
        "currency not declared by the ledger account",
    ),
    Case(
        "balance-currency-not-on-open",
        file_of(
            jan(**SAVINGS, txns=[], balance=None, other_balances=[("5.00", "20260131", "USD")])
        ),
        "currency not declared by the ledger account",
    ),
    Case(
        # Its `open` names no currency: Beancount would allow any, but the account
        # declares none of the statement's, and apply would refuse its lines.
        "account-declares-no-currency",
        file_of(jan(bankid="999000", acctid="ACCT-0011")),
        "currency not declared by the ledger account",
    ),
    Case(
        "currency-not-configured",
        file_of(jan(curdef="GBP", txns=[], balance=None)),
        "currency not configured for the source",
    ),
    Case(
        "line-currency-not-configured",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "-1.00", currency="GBP")])),
        "currency not configured for the source",
    ),
    Case(
        "account-not-in-the-ledger",
        file_of(jan(bankid="444000", acctid="ACCT-0005")),
        "ledger account is not open",
    ),
    Case(
        "account-closed",
        file_of(jan(bankid="555000", acctid="ACCT-0006")),
        "ledger account is not open",
    ),
    Case(
        "account-not-yet-open",
        file_of(jan(bankid="666000", acctid="ACCT-0007")),
        "ledger account is not open",
    ),
    Case(
        # No line, but the closing balance is dated before the account's open.
        "account-not-yet-open-on-the-balance-date",
        file_of(jan(bankid="666000", acctid="ACCT-0007", txns=[], balance="0.00")),
        "ledger account is not open",
    ),
    Case("no-start", file_of(jan(start=None)), "period missing"),
    Case("no-end", file_of(jan(end=None)), "period missing"),
    Case("unreadable-end", file_of(jan(end="soon")), "period missing"),
    Case(
        "intraday-start",
        file_of(jan(start="20260101120000")),
        "intraday cutoff not supported",
    ),
    Case("intraday-end", file_of(jan(end="20260131120000")), "intraday cutoff not supported"),
    Case(
        "intraday-start-by-a-fraction",
        file_of(jan(start="20260101000000.001")),
        "intraday cutoff not supported",
    ),
    Case(
        "intraday-end-by-a-fraction",
        file_of(jan(end="20260131000000.5", asof="20260131")),
        "intraday cutoff not supported",
    ),
    Case(
        "intraday-balance-by-a-fraction",
        file_of(jan(asof="20260131235959.999")),
        "intraday cutoff not supported",
    ),
    Case(
        "intraday-balance",
        file_of(jan(asof="20260131120000")),
        "intraday cutoff not supported",
    ),
    Case(
        # Section 4.6 rule 2: a closing balance without an amount dates nothing, but its
        # DTASOF is still checked for a time of day.
        "intraday-balance-without-an-amount",
        file_of(jan(balance=None, balance_empty=True, asof="20260131120000")),
        "intraday cutoff not supported",
    ),
    *[
        # Every stated balance's DTASOF is checked for a time of day, not the closing
        # balance's only (section 4.6 rule 9): dated during a day, an available balance or
        # a BALLIST entry would carry its currency over the whole day. Without an amount
        # too, as for the closing balance.
        Case(f"intraday-{name}", file_of(stmt), "intraday cutoff not supported")
        for name, stmt in [
            ("available-balance", jan(available=("985.00", "20260131120000", None))),
            (
                "available-balance-without-an-amount",
                jan(available=("", "20260131120000", None)),
            ),
            (
                "available-balance-without-a-closing-one",
                jan(balance=None, available=("985.00", "20260131120000", None)),
            ),
            (
                "available-balance-by-a-fraction",
                jan(available=("985.00", "20260131235959.5", None)),
            ),
            (
                "balance-list-entry",
                jan(other_balances=[("985.00", "20260131120000", "EUR")]),
            ),
            (
                "balance-list-entry-without-an-amount",
                jan(other_balances=[("", "20260131120000", "EUR")]),
            ),
        ]
    ],
    Case(
        "period-reversed",
        file_of(jan(start="20260131", end="20260101", txns=[], balance=None)),
        "period ends before it starts",
    ),
    Case(
        "line-after-period-end",
        file_of(jan(txns=[b.Txn("A-1", "20260201", "-1.00")])),
        "line dated after the period end or the closing balance",
    ),
    Case(
        "line-after-balance-date",
        file_of(jan(asof="20260120", txns=[b.Txn("A-1", "20260125", "-1.00")])),
        "line dated after the period end or the closing balance",
    ),
    Case(
        "line-before-start",
        file_of(jan(txns=[b.Txn("A-1", "20251231", "-1.00")])),
        "line dated before the period starts",
    ),
    Case(
        "balance-before-start",
        file_of(jan(asof="20251231", txns=[])),
        "closing balance dated before the period starts",
    ),
    Case(
        "correct-action",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "-1.00", correct_action="DELETE")])),
        "cash correction or reversal record",
    ),
    Case(
        "correct-fitid",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "-1.00", correct_fitid="A-0")])),
        "cash correction or reversal record",
    ),
    Case(
        "reversal-fitid",
        file_of(jan(txns=[b.Txn("A-1", "20260105", "-1.00", reversal_fitid="A-0")])),
        "cash correction or reversal record",
    ),
    Case(
        "bank-id-missing",
        file_of(jan(**SAVINGS, txns=[b.Txn(None, "20260105", "-1.00")])),
        "bank ID missing",
    ),
    Case(
        "bank-id-twice",
        file_of(jan(**SAVINGS, txns=[b.Txn("F-1", "20260105", "-1.00")] * 2)),
        "duplicate bank ID in the statement",
    ),
    Case(
        # January's line of the 10th is on a day both cover, and is not in it.
        "overlap-incomplete",
        file_of(jan(start="20260108", end="20260215", txns=[], balance=None)),
        "overlap with an admitted statement is incomplete",
        _after(JAN),
    ),
    Case(
        # January's bank ID again, on another day.
        "bank-id-conflicting",
        file_of(feb(**SAVINGS, txns=[b.Txn("F-1", "20260203", "-10.00")], balance="980.00")),
        "conflicting line for a known bank ID",
        _after(JAN_SAVINGS),
    ),
    Case(
        # A periodless source's statement starts at its first line, not at a printed
        # period's start.
        "periodless-with-a-printed-period",
        file_of(jan(bankid="333000", acctid="ACCT-0004")),
        "periodless statement dates not as the profile writes them",
    ),
    Case(
        "same-original",
        JAN_RECONVERTED,
        "already admitted from the same original statement",
        ((JAN, "ORIGINAL-1"),),
        original="ORIGINAL-1",
    ),
    Case(
        "month-skipped",
        file_of(mar()),
        "previous statement not admitted",
        _after(JAN),
    ),
    Case(
        "one-day-skipped-without-movement",
        file_of(mar(start="20260202", end="20260228", balance=None)),
        "previous statement not admitted",
        _after(JAN),
    ),
    Case(
        # January carried USD too (a dated USD balance); March's USD misses February.
        "month-skipped-in-a-carried-currency",
        file_of(mar(**MULTI, curdef="USD", balance="5.00")),
        "previous statement not admitted",
        _after(JAN_MULTI_USD, FEB_MULTI_EUR),
    ),
    Case(
        # February's undated USD balance carries nothing: March's USD misses February.
        "month-skipped-behind-an-undated-balance",
        file_of(mar(**MULTI, curdef="USD", balance="5.00")),
        "previous statement not admitted",
        _after(JAN_MULTI_USD, FEB_MULTI_UNDATED_USD),
    ),
    *[
        # February's USD balance is dated but states no amount: it dates nothing, so it
        # carries nothing, and March's USD misses February.
        Case(
            f"month-skipped-behind-{name}-without-an-amount",
            file_of(mar(**MULTI, curdef="USD", balance="5.00")),
            "previous statement not admitted",
            _after(JAN_MULTI_USD, february),
        )
        for name, february in [
            ("a-balance-list-entry", FEB_MULTI_EMPTY_USD),
            ("a-closing-balance", FEB_MULTI_EMPTY_CLOSING_USD),
            ("an-available-balance", FEB_MULTI_EMPTY_AVAILABLE_USD),
        ]
    ],
    Case(
        "lines-do-not-reconcile",
        file_of(feb(balance="900.00")),
        "lines do not reconcile with the previous statement's closing balance",
        _after(JAN),
    ),
    Case(
        "conflicting-closing-balance",
        file_of(jan(start="20260120", txns=[], balance="100.00")),
        "conflicting closing balance",
        _after(JAN),
    ),
]


def _admit_setup(world: World, case: Case) -> None:
    for data, original in case.setup:
        path = world.put(data)
        originals = None if original is None else records((original, path))
        result = world.propose(path, originals=originals)
        assert result.code == 0, result.err


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_each_rejection_rejects_the_whole_statement_and_stages_nothing(
    world: World, case: Case
) -> None:
    _admit_setup(world, case)
    before = world.snapshot()
    path = world.put(case.data)
    originals = None if case.original is None else records((case.original, path))

    result = world.propose(path, originals=originals)

    assert result.code == 7, result.err
    assert f"file 1: rejected: {case.reason}" in result.err
    row = world.statement(case.data)
    assert (row["status"], row["reason"]) == ("rejected", case.reason)
    assert world.staged(case.data) == (0, 0)
    after = world.snapshot()
    assert after["proposals"] == before["proposals"]
    assert after["statement_lines"] == before["statement_lines"]


def test_a_rejected_file_is_judged_again_and_changes_nothing_the_second_time(
    world: World,
) -> None:
    data = file_of(jan(txns=[b.Txn("A-1", "20260105", "-1.00", correct_action="DELETE")]))
    world.propose(world.put(data))
    first = world.snapshot()
    again = world.propose(world.put(data))
    assert again.code == 7
    assert world.snapshot() == first  # not skipped on its checksum, and not decided twice


# --- holds -------------------------------------------------------------------------------


def _holds(world: World) -> list[dict[str, Any]]:
    return world.query("SELECT * FROM correction_holds ORDER BY kind, hold_id")


def test_a_cash_correction_records_a_hold_for_the_file_that_raised_it(world: World) -> None:
    data = file_of(jan(txns=[b.Txn("A-1", "20260105", "-1.00", reversal_fitid="A-0")]))
    assert world.propose(world.put(data)).code == 7
    (hold,) = _holds(world)
    assert (hold["kind"], hold["checksum"]) == ("cash_correction", checksum(data))
    assert hold["ofx_identity"] is not None


def test_the_cash_correction_hold_is_recorded_when_another_reason_rejects_first(
    world: World,
) -> None:
    marker = b.Txn("A-1", "20260105", "-1.00", correct_fitid="A-0")
    multi = file_of(jan(txns=[marker]), jan(acctid="ACCT-0003"))
    truncated = file_of(jan(txns=[marker, b.Txn("A-2", "20260106", "-2.00")]), truncate=60)
    both = [("holds more than one statement", multi), ("does not parse as OFX", truncated)]
    for reason, data in both:
        result = world.propose(world.put(data))
        assert result.code == 7
        assert f"rejected: {reason}" in result.err
        assert world.statement(data)["reason"] == reason
        assert world.staged(data) == (0, 0)
    assert {h["checksum"] for h in _holds(world)} == {checksum(multi), checksum(truncated)}
    assert {h["kind"] for h in _holds(world)} == {"cash_correction"}


def test_a_correction_in_a_repeated_transaction_list_is_held_and_nothing_is_staged(
    world: World,
) -> None:
    # A second BANKTRANLIST is not read past (first-wins): the file does not parse, and
    # the correction record in it still raises the hold.
    marked = b.Txn("A-9", "20260120", "-1.00", correct_action="DELETE")
    text = file_of(jan()).decode()
    cut = text.index("</BANKTRANLIST>") + len("</BANKTRANLIST>\n")
    second = (
        b.statement(jan(txns=[marked])).split("<BANKTRANLIST>")[1].split("</BANKTRANLIST>")[0]
    )
    data = (text[:cut] + f"<BANKTRANLIST>{second}</BANKTRANLIST>\n" + text[cut:]).encode()
    result = world.propose(world.put(data))
    assert result.code == 7
    assert "file 1: rejected: does not parse as OFX" in result.err
    assert world.staged(data) == (0, 0)
    assert [h["kind"] for h in _holds(world)] == ["cash_correction"]


def test_a_correction_record_nested_out_of_place_is_held_and_nothing_is_staged(
    world: World,
) -> None:
    lower = _insert(
        JAN, "</STMTTRN>", "<correctfitid>A-0</correctfitid>\n"
    )  # a marker in lower case
    for data in (NESTED_CORRECTION, lower):
        result = world.propose(world.put(data))
        assert result.code == 7
        assert world.statement(data)["reason"] == "does not parse as OFX"
        assert world.staged(data) == (0, 0)
    assert sorted((h["kind"], h["checksum"]) for h in _holds(world)) == sorted(
        [("cash_correction", checksum(NESTED_CORRECTION)), ("cash_correction", checksum(lower))]
    )
    assert all(h["ofx_identity"] is not None for h in _holds(world))


def test_a_closing_balance_nested_out_of_place_still_raises_its_conflict_hold(
    world: World,
) -> None:
    world.admit(JAN)
    ledger = "<LEDGERBAL><BALAMT>100.00</BALAMT><DTASOF>20260131</DTASOF></LEDGERBAL>"
    data = _insert(
        file_of(jan(start="20260120", txns=[], balance=None)),
        "</STMTRS>",
        f"<XWRAP>{ledger}</XWRAP>",
    )
    result = world.propose(world.put(data))
    assert result.code == 7
    assert [(h["kind"], h["checksum"]) for h in _holds(world)] == [
        ("balance_conflict", checksum(data))
    ]
    assert world.statement(data)["reason"] == "does not parse as OFX"


def test_a_file_cut_inside_a_character_still_raises_its_correction_hold(world: World) -> None:
    marked = b.Txn("A-1", "20260105", "-1.00", reversal_fitid="A-0")
    after = b.Txn("A-2", "20260106", "-2.00", memo="synthetic memo \u00e9")
    full = file_of(jan(txns=[marked, after]))
    data = full[: full.index("\u00e9".encode()) + 1]  # one byte of a two-byte character
    result = world.propose(world.put(data))
    assert result.code == 7
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert [(h["kind"], h["checksum"]) for h in _holds(world)] == [
        ("cash_correction", checksum(data))
    ]


MARKED_RECORD = _stmttrn(b.Txn("A-9", "20260120", "-1.00", correct_action="DELETE"))


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            _insert(JAN, "</BANKTRANLIST>", "x\n" + MARKED_RECORD), id="stray-text-before-it"
        ),
        pytest.param(
            _insert(JAN, "</BANKTRANLIST>", "</FOO>\n" + MARKED_RECORD),
            id="stray-closing-tag-before-it",
        ),
        pytest.param(
            _insert(_insert(JAN, "<NAME>", "x\n"), "</BANKTRANLIST>", MARKED_RECORD),
            id="stray-text-in-an-earlier-record",
        ),
        pytest.param(
            _insert(JAN, "</BANKTRANLIST>", "<!-- a comment -->\n" + MARKED_RECORD),
            id="comment-before-it",
        ),
    ],
)
def test_a_correction_record_after_a_syntax_error_still_raises_its_hold(
    world: World, data: bytes
) -> None:
    # 0005 section 5, "One statement per file": a file that does not parse still scans
    # every intact record, and a record that is itself well formed after a syntax error
    # is intact.
    result = world.propose(world.put(data))
    assert result.code == 7
    assert "file 1: rejected: does not parse as OFX" in result.err
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    assert [(h["kind"], h["checksum"]) for h in _holds(world)] == [
        ("cash_correction", checksum(data))
    ]
    assert _holds(world)[0]["ofx_identity"] is not None


def test_a_closing_balance_after_a_syntax_error_still_raises_its_conflict_hold(
    world: World,
) -> None:
    world.admit(JAN)
    data = _insert(
        file_of(jan(start="20260120", txns=[], balance="100.00")), "<LEDGERBAL>", "x\n"
    )
    result = world.propose(world.put(data))
    assert result.code == 7
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    assert [(h["kind"], h["checksum"]) for h in _holds(world)] == [
        ("balance_conflict", checksum(data))
    ]


# Bytes that are not UTF-8, each written (in place of the first `old`) before a correction
# record and a closing balance: neither ends what the file is scanned for.
NOT_UTF8 = {
    "a-stray-byte-in-a-memo": (b"synthetic one", b"synthetic \xff one"),
    "a-stray-byte-between-records": (b"</STMTTRN>\n", b"</STMTTRN>\n\xff\n"),
    "a-character-cut-short-in-a-memo": (b"synthetic one", b"synthetic \xe2\x82 one"),
    "a-surrogate-in-a-memo": (b"synthetic one", b"synthetic \xed\xa0\x80 one"),
}


@pytest.mark.parametrize(("old", "new"), list(NOT_UTF8.values()), ids=list(NOT_UTF8))
def test_a_byte_that_is_not_utf8_does_not_end_the_hold_scan(
    world: World, old: bytes, new: bytes
) -> None:
    # 0005 section 5, "One statement per file": every intact record and every readable
    # closing balance of a rejected file is scanned, what follows a bad byte included.
    world.admit(JAN)
    clean = file_of(
        jan(
            start="20260120",
            balance="100.00",  # dated 31 January, as JAN's 985.00: a conflict
            txns=[
                b.Txn("A-7", "20260121", "-1.00", memo="synthetic one"),
                b.Txn("A-9", "20260125", "-1.00", correct_action="DELETE"),
            ],
        )
    )
    data = clean.replace(old, new, 1)
    assert data.index(new) < data.index(b"<CORRECTACTION>") < data.index(b"<LEDGERBAL>")

    result = world.propose(world.put(data))

    assert result.code == 7, result.err
    assert "file 1: rejected: does not parse as OFX" in result.err
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    holds = _holds(world)
    assert [(h["kind"], h["checksum"]) for h in holds] == [
        ("balance_conflict", checksum(data)),
        ("cash_correction", checksum(data)),
    ]
    assert set(holds[0]["balance_checksums"].split(",")) == {checksum(data), checksum(JAN)}


# Where a closing tag is written with the slash of an empty element, in a file whose second
# record is a correction and whose closing balance conflicts with JAN's: its `nth` end tag
# of the element.
SLASHED_IN_A_HELD_FILE = {
    "a-leaf-of-an-earlier-record": ("NAME", 1),
    "an-earlier-records-end": ("STMTTRN", 1),
    "the-correction-records-end": ("STMTTRN", 2),
    "the-transaction-lists-end": ("BANKTRANLIST", 1),
    "the-closing-balances-end": ("LEDGERBAL", 1),
}


@pytest.mark.parametrize(
    ("tag", "nth"), list(SLASHED_IN_A_HELD_FILE.values()), ids=list(SLASHED_IN_A_HELD_FILE)
)
def test_a_closing_tag_with_a_slash_refuses_the_file_and_the_hold_scan_reads_on(
    world: World, tag: str, nth: int
) -> None:
    # The file is refused as not OFX, whatever else it holds; the tag is still read as the
    # closing tag it names, so every record and the closing balance are scanned, the one it
    # ends included, and both holds are recorded.
    world.admit(JAN)
    clean = file_of(
        jan(
            start="20260120",
            balance="100.00",  # dated 31 January, as JAN's 985.00: a conflict
            txns=[
                b.Txn("A-7", "20260121", "-1.00", memo="synthetic one"),
                b.Txn("A-9", "20260125", "-1.00", correct_action="DELETE"),
            ],
        )
    )
    data = _slashed(clean, tag, nth)

    result = world.propose(world.put(data))

    assert result.code == 7, result.err
    assert "file 1: rejected: does not parse as OFX" in result.err
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    holds = _holds(world)
    assert [(h["kind"], h["checksum"]) for h in holds] == [
        ("balance_conflict", checksum(data)),
        ("cash_correction", checksum(data)),
    ]
    assert set(holds[0]["balance_checksums"].split(",")) == {checksum(data), checksum(JAN)}
    assert holds[1]["ofx_identity"] is not None


# Fewer levels than the parser keeps open (40), and more: 34 levels in a record make it
# just reach the limit, 45 pass it; and what is wrapped in that many: the correction
# record, the closing balance or the whole statement, in elements of no profile, in
# aggregates of the profile the hold scan reads nothing of, in elements it reads (records,
# closing balances, account aggregates), or in a mix of them (``A/B``: A, B, A, …, the
# outermost first).
SHALLOW, DEPTHS = 30, (34, 45)
WRAPPED_PAST_THE_DEPTH_LIMIT = {
    "the-correction-record-in-elements-of-no-profile": ("STMTTRN", 2, "XWRAP"),
    "the-correction-record-in-transaction-lists": ("STMTTRN", 2, "BANKTRANLIST"),
    "the-correction-record-in-records": ("STMTTRN", 2, "STMTTRN"),
    "the-correction-record-in-closing-balances": ("STMTTRN", 2, "LEDGERBAL"),
    "the-correction-record-in-account-aggregates": ("STMTTRN", 2, "BANKACCTFROM"),
    "the-correction-record-in-a-mix": ("STMTTRN", 2, "LEDGERBAL/BANKACCTFROM/STMTTRN"),
    "the-closing-balance-in-elements-of-no-profile": ("LEDGERBAL", 1, "XWRAP"),
    "the-closing-balance-in-accounts-to": ("LEDGERBAL", 1, "BANKACCTTO"),
    "the-closing-balance-in-closing-balances": ("LEDGERBAL", 1, "LEDGERBAL"),
    "the-closing-balance-in-records": ("LEDGERBAL", 1, "STMTTRN"),
    "the-closing-balance-in-account-aggregates": ("LEDGERBAL", 1, "BANKACCTFROM"),
    "the-statement-in-elements-of-no-profile": ("STMTRS", 1, "XWRAP"),
    "the-statement-in-transaction-responses": ("STMTRS", 1, "STMTTRNRS"),
    "the-statement-in-records": ("STMTRS", 1, "STMTTRN"),
    "the-statement-in-a-mix": ("STMTRS", 1, "STMTTRN/LEDGERBAL/BANKACCTFROM"),
}


def _wrappers(wrappers: str, depth: int) -> tuple[str, str]:
    """The start tags of ``depth`` elements one in another, named after ``wrappers`` in
    turn, the outermost first, and their closing tags, the innermost first."""
    cycle = wrappers.split("/")
    names = [cycle[i % len(cycle)] for i in range(depth)]
    return "".join(f"<{name}>" for name in names), "".join(
        f"</{name}>" for name in reversed(names)
    )


def _deep(data: bytes, element: str, nth: int, wrappers: str, depth: int) -> bytes:
    """``data`` with its ``nth`` ``element``, start tag to end tag, wrapped in ``depth``
    elements one in another, named after ``wrappers`` in turn, each closed after it."""
    start = -1
    for _ in range(nth):
        start = data.index(f"<{element}>".encode(), start + 1)
    end = data.index(f"</{element}>".encode(), start) + len(f"</{element}>")
    opened, closed = _wrappers(wrappers, depth)
    return data[:start] + opened.encode() + data[start:end] + closed.encode() + data[end:]


def _raised(world: World, data: bytes) -> list[tuple[str, str | None, list[str]]]:
    """The holds ``data`` raised: each one's kind, the identity it is for, and the other
    statements whose closing balance it conflicts with."""
    own = checksum(data)
    rows = world.query("SELECT * FROM correction_holds WHERE checksum = ?", own)
    return sorted(
        (
            (
                row["kind"],
                row["ofx_identity"],
                sorted(set((row["balance_checksums"] or "").split(",")) - {own, ""}),
            )
            for row in rows
        ),
        key=repr,
    )


# JAN's account, a file of it whose closing balance conflicts with JAN's and whose second
# record is a correction.
HELD = file_of(
    jan(
        start="20260120",
        balance="100.00",  # dated 31 January, as JAN's 985.00: a conflict
        txns=[
            b.Txn("A-7", "20260121", "-1.00", memo="synthetic one"),
            b.Txn("A-9", "20260125", "-1.00", correct_action="DELETE"),
        ],
    )
)


def _held_alike(world: World, data: bytes, shallow: bytes) -> None:
    """``data`` and ``shallow`` are both refused as not OFX and stage nothing; ``data``
    raises both holds for JAN's account, and the same holds as ``shallow``."""
    identity = world.statement(JAN)["ofx_identity"]
    result = world.propose(world.put(data))
    assert world.propose(world.put(shallow)).code == 7

    assert result.code == 7, result.err
    assert "file 1: rejected: does not parse as OFX" in result.err
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    raised = _raised(world, data)
    assert ("balance_conflict", identity, [checksum(JAN)]) in raised
    assert ("cash_correction", identity, []) in raised
    assert raised == _raised(world, shallow)


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize(
    ("element", "nth", "wrappers"),
    list(WRAPPED_PAST_THE_DEPTH_LIMIT.values()),
    ids=list(WRAPPED_PAST_THE_DEPTH_LIMIT),
)
def test_holds_are_raised_past_the_depth_limit(
    world: World, element: str, nth: int, wrappers: str, depth: int
) -> None:
    # Nesting past the limit refuses the file, and the depth limit still bounds what the
    # parser keeps open; but the correction record and the closing balance, intact behind
    # wrappers of any kind, still raise their holds, the same as behind fewer wrappers
    # than the limit (0005 section 5, "One statement per file").
    world.admit(JAN)
    data = _deep(HELD, element, nth, wrappers, depth)
    _held_alike(world, data, _deep(HELD, element, nth, wrappers, SHALLOW))


# A nesting, closed again, in the correction record: just before its marker, and then a
# closing tag that ends nothing open (of an element of no profile, of a leaf, of an
# aggregate of the profile not open there); or just after FITID's start tag, so that the
# rest of FITID's text and its closing tag follow it. In aggregates the hold scan reads
# (account aggregates, closing balances, statements), or in a mix of them.
NESTED_IN_THE_CORRECTION_RECORD = {
    "before-the-marker-then-a-stray-closing-tag": ("<CORRECTACTION>", "BANKACCTFROM", "</FOO>"),
    "before-the-marker-then-a-leaf-closing-tag": ("<CORRECTACTION>", "BANKACCTFROM", "</NAME>"),
    "before-the-marker-then-an-aggregates-closing-tag": (
        "<CORRECTACTION>",
        "BANKACCTFROM",
        "</CURRENCY>",
    ),
    "in-closing-balances-before-the-marker": ("<CORRECTACTION>", "LEDGERBAL", "</FOO>"),
    "in-statements-before-the-marker": ("<CORRECTACTION>", "STMTRS", "</NAME>"),
    "in-fitid": ("A-9</FITID>", "BANKACCTFROM", ""),
    "in-fitid-in-a-mix": ("A-9</FITID>", "CCSTMTRS/INVSTMTRS/STMTRS/BANKACCTFROM", ""),
}


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize(
    ("before", "wrappers", "stray"),
    list(NESTED_IN_THE_CORRECTION_RECORD.values()),
    ids=list(NESTED_IN_THE_CORRECTION_RECORD),
)
def test_a_correction_record_holding_a_nesting_is_read_to_its_own_closing_tag(
    world: World, before: str, wrappers: str, stray: str, depth: int
) -> None:
    # Whether the nesting reaches the depth limit or passes it, the record it stands in is
    # read up to its own closing tag, not ended by a closing tag of another name after the
    # nesting: the marker after it still raises the hold, as with fewer levels.
    world.admit(JAN)
    opened, closed = _wrappers(wrappers, depth)
    data = _insert(HELD, before, opened + closed + stray)
    opened, closed = _wrappers(wrappers, SHALLOW)
    _held_alike(world, data, _insert(HELD, before, opened + closed + stray))


def _traced(world: World, path: str) -> tuple[Result, list[str]]:
    """``propose`` of ``path``, with every SQL statement the store runs recorded."""
    executed: list[str] = []
    connect = sqlite3.connect

    def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection: sqlite3.Connection = connect(*args, **kwargs)
        connection.set_trace_callback(executed.append)
        return connection

    world.monkeypatch.setattr(sqlite3, "connect", traced)
    try:
        return world.propose(path), executed
    finally:
        world.monkeypatch.setattr(sqlite3, "connect", connect)


def test_the_hold_scan_reads_staging_a_bounded_number_of_times(world: World) -> None:
    # A refused file of many statements, each with a correction record and a closing
    # balance on an admitted closing day: the scan reads the source's admitted statements
    # and writes each hold once, not once per statement, while the call holds the store.
    world.admit(JAN)
    world.admit(FEB)

    def statements(count: int) -> bytes:
        return file_of(
            *[
                jan(
                    start="20260120",
                    balance=f"{100 + n}.00",  # dated 31 January, as JAN's 985.00
                    txns=[b.Txn("A-9", "20260125", "-1.00", correct_action="DELETE")],
                )
                for n in range(count)
            ]
        )

    few, many = statements(4), statements(400)
    few_result, few_run = _traced(world, world.put(few))
    many_result, many_run = _traced(world, world.put(many))

    for result, data in ((few_result, few), (many_result, many)):
        assert result.code == 7, result.err
        assert world.statement(data)["reason"] == "holds more than one statement"
        assert world.staged(data) == (0, 0)
        held = [h for h in _holds(world) if h["checksum"] == checksum(data)]
        assert [(h["kind"], h["balance_checksums"]) for h in held] == [
            ("balance_conflict", ",".join(sorted((checksum(data), checksum(JAN))))),
            ("cash_correction", None),
        ]
    # As many statements run for 400 statements as for 4: none of them once per statement.
    assert len(many_run) == len(few_run) < 400


# Markup that is no tag, naming a correction marker, written in a memo.
MARKERS_IN_NO_TAG = {
    "text-after-the-name": "<CORRECTACTION x>DELETE",
    "an-attribute": '<CORRECTFITID id="A-0">',
    "no-closing-bracket": "<REVERSALFITID",
    "in-lower-case": "<correctaction x>DELETE",
}


@pytest.mark.parametrize("text", list(MARKERS_IN_NO_TAG.values()), ids=list(MARKERS_IN_NO_TAG))
def test_a_correction_marker_in_markup_that_is_no_tag_is_refused_and_still_held(
    world: World, text: str
) -> None:
    # Read as text, `<CORRECTACTION x>` would be part of the memo: the statement admitted,
    # its correction never seen. It is a syntax error, and its marker is still scanned.
    data = _swap(JAN, "MEMO", f"<MEMO>synthetic one {text}</MEMO>")
    result = world.propose(world.put(data))
    assert result.code == 7, result.err
    assert "file 1: rejected: does not parse as OFX" in result.err
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    assert [(h["kind"], h["checksum"]) for h in _holds(world)] == [
        ("cash_correction", checksum(data))
    ]
    assert _holds(world)[0]["ofx_identity"] is not None


# Headers other than OFX 1.0.2's, each with the reason the file is refused for. The body
# behind them is SGML the parser reads, so it is still scanned for holds (0005 section 5,
# "One statement per file": every rejection scans every readable statement).
OTHER_HEADERS = [
    pytest.param(
        b.HEADER.replace("VERSION:102", "VERSION:103"), "unsupported OFX header", id="version"
    ),
    pytest.param(
        b.HEADER.replace("DATA:OFXSGML\n", ""), "unsupported OFX header", id="no-data-row"
    ),
    pytest.param(
        b.HEADER.replace("SECURITY:NONE\n", "SECURITY:NONE\nA STRAY ROW\n"),
        "does not parse as OFX",
        id="stray-row",
    ),
    pytest.param(
        b.HEADER.replace("OFXHEADER:100", "OFXHEADER:200"),
        "OFX 2.x is not supported",
        id="ofxheader-200",
    ),
    pytest.param(USASCII_1252, "unsupported character set", id="another-character-set"),
]


@pytest.mark.parametrize(("header", "reason"), OTHER_HEADERS)
def test_a_file_refused_for_its_header_still_raises_its_correction_hold(
    world: World, header: str, reason: str
) -> None:
    marked = b.Txn("A-1", "20260105", "-1.00", correct_fitid="A-0", correct_action="DELETE")
    data = file_of(jan(txns=[marked]), header=header)
    result = world.propose(world.put(data))
    assert result.code == 7, result.err
    assert f"file 1: rejected: {reason}" in result.err
    assert world.statement(data)["reason"] == reason
    assert world.staged(data) == (0, 0)
    assert [(h["kind"], h["checksum"]) for h in _holds(world)] == [
        ("cash_correction", checksum(data))
    ]
    assert _holds(world)[0]["ofx_identity"] is not None


@pytest.mark.parametrize(("header", "reason"), OTHER_HEADERS)
def test_a_file_refused_for_its_header_still_raises_its_conflict_hold(
    world: World, header: str, reason: str
) -> None:
    world.admit(JAN)
    data = file_of(jan(start="20260120", txns=[], balance="100.00"), header=header)
    result = world.propose(world.put(data))
    assert result.code == 7, result.err
    assert world.statement(data)["reason"] == reason
    assert world.staged(data) == (0, 0)
    (hold,) = _holds(world)
    assert (hold["kind"], hold["checksum"]) == ("balance_conflict", checksum(data))
    assert set(hold["balance_checksums"].split(",")) == {checksum(data), checksum(JAN)}


def test_a_correction_record_inside_a_comment_raises_no_hold(world: World) -> None:
    # What a comment holds is not read: a record in it is no record (a hold has no
    # clearing path in v1, so it is raised only for an intact record).
    data = _insert(JAN, "</BANKTRANLIST>", f"<!-- {MARKED_RECORD} -->\n")
    result = world.propose(world.put(data))
    assert result.code == 7
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    assert _holds(world) == []


def test_a_conflicting_closing_balance_holds_the_source_and_rejects(world: World) -> None:
    admitted = JAN
    world.admit(admitted)
    data = file_of(jan(start="20260120", txns=[], balance="100.00"))
    result = world.propose(world.put(data))
    assert result.code == 7
    assert "rejected: conflicting closing balance" in result.err
    (hold,) = _holds(world)
    assert hold["kind"] == "balance_conflict"
    assert hold["checksum"] == checksum(data)
    assert set(hold["balance_checksums"].split(",")) == {checksum(data), checksum(admitted)}


def test_a_conflicting_balance_holds_even_when_the_file_is_rejected_for_another_reason(
    world: World,
) -> None:
    world.admit(JAN)
    misdated = file_of(jan(balance="100.00", txns=[b.Txn("A-9", "20251231", "-1.00")]))
    multiple = file_of(jan(balance="100.00", txns=[]), jan(acctid="ACCT-0003"))
    unparsable = file_of(jan(balance="100.00", txns=[]), truncate=30)
    for data, reason in [
        (misdated, "line dated before the period starts"),
        (multiple, "holds more than one statement"),
        (unparsable, "does not parse as OFX"),
    ]:
        assert world.propose(world.put(data)).code == 7
        assert world.statement(data)["reason"] == reason
        held = [h for h in _holds(world) if h["checksum"] == checksum(data)]
        assert [h["kind"] for h in held] == ["balance_conflict"], reason
    world_holds = len(_holds(world))
    world.propose(world.put(misdated))
    assert len(_holds(world)) == world_holds  # a hold raised again is the same hold


def test_a_conflict_against_a_source_no_longer_configured_still_holds(world: World) -> None:
    world.write_config(EXTRA)
    world.admit(file_of(jan(bankid="777000", acctid="ACCT-0009")))
    world.write_config()  # the source is gone from the configuration
    data = file_of(jan(bankid="777000", acctid="ACCT-0009", balance="100.00", txns=[]))
    result = world.propose(world.put(data))
    assert result.code == 7
    assert "account identity is not configured" in result.err
    assert [h["kind"] for h in _holds(world)] == ["balance_conflict"]


def test_each_body_of_a_refused_file_holds_its_card_under_its_own_issuer(world: World) -> None:
    # One card number, two issuers: Liabilities:Card is issuer A's (ORG "EXAMPLE CARD"),
    # Liabilities:Card2 issuer B's (FID 9001). Each body's card is read under the issuer
    # of its own sign-on, never the first body's.
    statement_source = importlib.import_module("autobook.pipeline.statement_source")
    admitted = b.ofx(card(), org="OTHER CARD", fid="9001")  # -30.00 on 31 January
    world.admit(admitted)
    correction = b.Txn("C-2", "20260107", "-1.00", correct_fitid="C-1")
    data = b.ofx(card(), org="EXAMPLE CARD", fid="1111") + b.ofx(
        card(balance="-99.00", txns=[correction]), org="OTHER CARD", fid="9001"
    )
    result = world.propose(world.put(data))
    assert result.code == 7, result.err
    assert world.statement(data)["reason"] == "does not parse as OFX"
    assert world.staged(data) == (0, 0)
    a = statement_source.Identity("card", "CARD-0001", org="EXAMPLE CARD", fid="1111")
    held = world.statement(admitted)["ofx_identity"]
    assert (
        held
        == statement_source.Identity("card", "CARD-0001", org="OTHER CARD", fid="9001").text()
    )
    assert _raised(world, data) == [
        ("balance_conflict", held, [checksum(admitted)]),
        ("cash_correction", held, []),
    ]
    assert [h["ofx_identity"] for h in _holds(world)] == [held, held]  # none names A
    assert a.text() not in {h["ofx_identity"] for h in _holds(world)}


def test_an_admitted_statement_raises_no_hold(world: World) -> None:
    world.admit(JAN)
    world.admit(FEB)
    assert _holds(world) == []


# --- 3. chain basics ----------------------------------------------------------------------


def test_consecutive_statements_chain_and_record_how_their_balance_check_ended(
    world: World,
) -> None:
    files = [JAN, FEB, file_of(mar())]
    for data in files:
        world.admit(data)
    rows = [world.statement(data) for data in files]
    assert [r["status"] for r in rows] == ["admitted"] * 3
    assert [r["balance_check"] for r in rows] == ["not_possible", "passed", "passed"]
    assert rows[0]["balance_check_reason"] == "no_predecessor"
    assert rows[0]["balance_anchor"] is None
    assert rows[1]["balance_anchor"] == checksum(JAN)
    assert rows[2]["balance_anchor"] == checksum(FEB)
    assert [r["opening_balance"] for r in rows] == [None, 98500, 96500]
    assert [r["closing_balance"] for r in rows] == [98500, 96500, 96500]
    assert world.staged(files[2]) == (0, 0)  # the third has no lines, and continues the chain
    assert world.staged(JAN) == (2, 2)


def test_a_statement_without_a_closing_balance_or_a_dated_one_is_admitted_and_chained_past(
    world: World,
) -> None:
    jan_, feb_ = JAN, FEB
    apr = file_of(
        b.Stmt(
            start="20260401",
            end="20260430",
            balance=None,
            txns=[b.Txn("D-1", "20260410", "-5.00", memo="synthetic four")],
        )
    )
    may = file_of(
        b.Stmt(
            start="20260501",
            end="20260531",
            balance="950.00",  # 965.00 (March) - 5.00 (April, no balance) - 10.00
            txns=[b.Txn("E-1", "20260510", "-10.00", memo="synthetic five")],
        )
    )
    jun = file_of(
        b.Stmt(
            start="20260601",
            end="20260630",
            balance="949.00",
            asof=None,  # a balance, but no date: it anchors nothing
            txns=[b.Txn("G-1", "20260610", "-1.00", memo="synthetic six")],
        )
    )
    jul = file_of(
        b.Stmt(
            start="20260701",
            end="20260731",
            balance="947.00",  # 950.00 (May) - 1.00 (June, undated balance) - 2.00
            txns=[b.Txn("H-1", "20260710", "-2.00", memo="synthetic seven")],
        )
    )
    for data in (jan_, feb_, file_of(mar()), apr, may, jun, jul):
        world.admit(data)
    assert (
        world.statement(apr)["balance_check"],
        world.statement(apr)["balance_check_reason"],
    ) == ("not_possible", "no_closing_balance")
    assert world.statement(apr)["closing_balance"] is None
    assert (world.statement(may)["balance_check"], world.statement(may)["balance_anchor"]) == (
        "passed",
        checksum(file_of(mar())),
    )
    assert (
        world.statement(jun)["balance_check"],
        world.statement(jun)["balance_check_reason"],
    ) == ("not_possible", "undated_balance")
    assert world.statement(jun)["closing_balance_date"] is None
    assert world.statement(jun)["balance_currency"] is None  # undated: it carries nothing
    assert world.statement(may)["balance_currency"] == "EUR"
    assert (world.statement(jul)["balance_check"], world.statement(jul)["balance_anchor"]) == (
        "passed",
        checksum(may),
    )


def test_a_statement_after_a_gap_it_cannot_close_is_rejected_but_not_held(world: World) -> None:
    world.admit(JAN)
    skipped = file_of(mar())
    assert world.propose(world.put(skipped)).code == 7
    world.admit(FEB)  # the missing statement arrives
    result = world.propose(world.put(skipped))  # the rejected file is judged from the start
    assert result.code == 0
    assert world.statement(skipped)["status"] == "admitted"
    assert _holds(world) == []


def test_admitted_lines_are_staged_once_under_stable_keys(world: World) -> None:
    world.admit(
        file_of(jan(**SAVINGS, txns=[b.Txn("F-9", "20260105", "-10.00")], balance="990.00"))
    )
    world.admit(JAN)
    keyed = world.query("SELECT * FROM proposals ORDER BY source_account, line_key")
    assert [(r["source_account"], r["line_key"]) for r in keyed] == [
        ("Assets:Checking", f"{checksum(JAN)}:0"),
        ("Assets:Checking", f"{checksum(JAN)}:1"),
        ("Assets:Savings", "F-9"),
    ]
    first = keyed[0]
    assert (first["post_date"], first["amount"], first["currency"], first["status"]) == (
        "2026-01-05",
        -1000,
        "EUR",
        "pending",
    )
    assert (first["name"], first["raw_memo"]) == ("SYNTHETIC SHOP", "synthetic one")
    ids = [r["proposal_id"] for r in keyed]
    assert len(set(ids)) == 3
    assert all(len(i) == 29 and i.startswith("AB-") for i in ids)
    assert all(set(i[3:]) <= set("0123456789ABCDEFGHJKMNPQRSTVWXYZ") for i in ids)
    members = world.query(
        "SELECT * FROM statement_lines WHERE statement_checksum = ?", checksum(JAN)
    )
    assert sorted(m["ordinal"] for m in members) == [0, 1]


def test_name_and_memo_are_staged_exactly_as_written_closed_or_unclosed(world: World) -> None:
    # 0005 section 4.6 rule 1: kept verbatim, so normalisation is Autobook's. Written
    # unclosed (OFX 1.x SGML), a leaf's text is all of it up to the next tag: the same
    # bytes stage the same text closed or unclosed, a line break and an indent at the end
    # included (CR LF and a tab in the name, CR LF and two spaces in the memo).
    name, memo = "SYNTHETIC SHOP\r\n\t", "  synthetic memo\r\nsecond line \u00a0\r\n  "
    closed = file_of(jan(txns=[b.Txn("A-1", "20260105", "-10.00", name=name, memo=memo)]))
    unclosed = file_of(
        jan(**SAVINGS, txns=[b.Txn("F-1", "20260105", "-10.00", name=name, memo=memo)]),
        closed=False,
    )
    # Unclosed, the next tag follows each at once: no line break of the file's after it.
    assert f"<NAME>{name}<MEMO>{memo}</STMTTRN>".encode() in unclosed
    # One line of -10.00 to a balance of 985.00: each account held 995.00 before.
    world.book("Assets:Checking", "-5.00")
    world.book("Assets:Savings", "-5.00")

    result = world.propose(world.put(closed), world.put(unclosed))

    assert result.code == 0, result.err
    for data in (closed, unclosed):
        staged = world.query(
            "SELECT name, raw_memo FROM proposals WHERE statement_checksum = ?", checksum(data)
        )
        assert staged == [{"name": name, "raw_memo": memo}]


# --- 4. idempotency -------------------------------------------------------------------------


def test_a_statement_is_admitted_when_the_account_opens_before_its_first_line_and_balance(
    world: World,
) -> None:
    # Assets:Late opens on 1 February: days of the period before it, without a line,
    # do not keep the statement out.
    data = file_of(
        b.Stmt(
            bankid="666000",
            acctid="ACCT-0007",
            start="20260115",
            end="20260215",
            balance="-3.00",
            txns=[b.Txn("L-1", "20260210", "-3.00", memo="synthetic late")],
        )
    )
    result = world.propose(world.put(data))
    assert result.code == 0, result.err
    assert world.statement(data)["status"] == "admitted"
    assert world.staged(data) == (1, 1)


def test_a_currency_carried_by_every_month_continues_its_chain(world: World) -> None:
    usd = [("5.00", "20260228", "USD")]
    feb_usd = file_of(feb(**MULTI, txns=[], balance=None, other_balances=usd))
    mar_usd = file_of(mar(**MULTI, curdef="USD", balance="5.00"))
    world.book("Assets:Multi", "5.00", "USD")
    for data in (JAN_MULTI_USD, feb_usd, mar_usd):
        world.admit(data)
    assert world.statement(mar_usd)["status"] == "admitted"


def test_handing_over_an_admitted_file_again_changes_nothing(world: World) -> None:
    world.admit(JAN)
    world.admit(FEB)
    before = world.snapshot()
    again = world.propose(world.put(JAN), world.put(FEB), as_json=True)
    assert again.code == 0
    assert [r["status"] for r in json.loads(again.out)] == ["skipped", "skipped"]
    assert world.snapshot() == before


def test_an_admitted_file_is_skipped_whatever_producer_or_original_comes_with_it(
    world: World,
) -> None:
    world.admit(JAN)
    before = world.snapshot()
    path = world.put(JAN)
    result = world.propose(
        path, producers=((path, "another-plugin 9"),), originals=records(("ORIGINAL-9", path))
    )
    assert result.code == 0
    assert world.snapshot() == before


def test_a_file_rejected_for_an_unconfigured_account_is_admitted_once_it_is_configured(
    world: World,
) -> None:
    data = file_of(jan(bankid="777000", acctid="ACCT-0009"))
    first = world.propose(world.put(data))
    assert first.code == 7
    assert world.statement(data)["reason"] == "account identity is not configured"
    world.write_config(EXTRA)
    second = world.propose(world.put(data))
    assert second.code == 0, second.err
    row = world.statement(data)
    assert (row["status"], row["reason"]) == ("admitted", None)
    assert world.staged(data) == (2, 2)


def test_in_one_call_a_file_that_fails_the_balance_check_does_not_stop_another(
    world: World,
) -> None:
    world.admit(JAN)
    bad = file_of(feb(balance="900.00"))
    good = card_file()
    result = world.propose(world.put(bad), world.put(good), as_json=True)
    assert result.code == 7
    assert [(r["position"], r["status"]) for r in json.loads(result.out)] == [
        (1, "rejected"),
        (2, "admitted"),
    ]
    assert "file 1: rejected: lines do not reconcile" in result.err
    assert world.staged(bad) == (0, 0)
    assert world.staged(good) == (1, 1)
    assert world.statement(good)["status"] == "admitted"


def test_in_one_call_an_amount_out_of_range_rejects_its_file_and_not_the_others(
    world: World,
) -> None:
    huge = file_of(
        feb(**SAVINGS, txns=[b.Txn("F-1", "20260203", "92233720368547758.08")], balance=None)
    )
    result = world.propose(world.put(JAN), world.put(huge), as_json=True)
    assert result.code == 7, result.err
    assert [(r["position"], r["status"], r["reason"]) for r in json.loads(result.out)] == [
        (1, "admitted", None),
        (2, "rejected", "amount out of range"),
    ]
    assert world.staged(JAN) == (2, 2)
    assert world.staged(huge) == (0, 0)


def test_a_line_key_staged_as_a_bank_id_rejects_its_file_and_not_the_others(
    world: World,
) -> None:
    # Assets:Savings stages bank IDs. One of them is written as the key a line of
    # `february` takes once the source turns to synthesised IDs: `checksum:ordinal`.
    february = file_of(
        feb(**SAVINGS, txns=[b.Txn("F-2", "20260203", "-10.00")], balance="980.00")
    )
    january = file_of(
        jan(
            **SAVINGS,
            txns=[b.Txn(f"{checksum(february)}:0", "20260105", "-10.00")],
            balance="990.00",
        )
    )
    world.admit(january)
    text = world.config.read_text(encoding="utf-8")
    world.config.write_text(
        text.replace('ids = "bank"', 'ids = "synthesised"'), encoding="utf-8"
    )
    staged = world.snapshot()["proposals"]
    other = card_file()

    result = world.propose(world.put(february), world.put(other), as_json=True)

    assert result.code == 7, result.err
    assert [(r["position"], r["status"], r["reason"]) for r in json.loads(result.out)] == [
        (1, "rejected", "line key already staged"),
        (2, "admitted", None),
    ]
    assert "file 1: rejected: line key already staged" in result.err
    assert world.statement(february)["status"] == "rejected"
    assert world.staged(february) == (0, 0)
    assert world.staged(other) == (1, 1)
    assert set(staged) <= set(world.snapshot()["proposals"])  # the bank ID stays staged


def test_lines_whose_sum_exceeds_64_bits_are_still_reconciled_exactly(world: World) -> None:
    # Each amount fits SQLite's INTEGER; February's two lines together do not. March's
    # balance check sums February's staged lines: the sum must not overflow.
    half = "46116860184273879.04"  # 2**62 cents
    world.book("Assets:Checking", "-1000.00")  # January opens and closes at 0.00
    world.admit(file_of(jan(txns=[], balance="0.00")))
    world.admit(
        file_of(
            feb(
                balance=None,
                txns=[
                    b.Txn("B-1", "20260203", half, memo="synthetic big one"),
                    b.Txn("B-2", "20260204", half, memo="synthetic big two"),
                ],
            )
        )
    )
    march = file_of(
        mar(
            balance="92233720368547758.07",  # 2**63 - 1 cents: 0 + 2**63 - 1
            txns=[b.Txn("C-1", "20260305", "-0.01", memo="synthetic small")],
        )
    )
    result = world.propose(world.put(march))
    assert result.code == 0, result.err
    row = world.statement(march)
    assert (row["balance_check"], row["opening_balance"]) == ("passed", 0)


def test_the_files_of_a_call_are_judged_in_the_order_of_the_days_they_cover(
    world: World,
) -> None:
    # Handed over latest first: February would be "previous statement not admitted"
    # if it were judged before January, which the fixed order puts first.
    result = world.propose(world.put(FEB), world.put(JAN))
    assert result.code == 0, result.err
    assert world.statement(FEB)["balance_anchor"] == checksum(JAN)


# Januaries whose closing balance is dated 1 January but states no amount.
WHOLE_MONTH_DATED_WITHOUT_AN_AMOUNT = {
    "self-closed": file_of(jan(txns=[], balance=None, balance_empty=True, asof="20260101")),
    "empty": file_of(jan(txns=[], balance="", asof="20260101")),
    "absent": _swap(
        file_of(jan(txns=[], asof="20260101")),
        "LEDGERBAL",
        "<LEDGERBAL><DTASOF>20260101</DTASOF></LEDGERBAL>",
    ),
}


@pytest.mark.parametrize("balamt", list(WHOLE_MONTH_DATED_WITHOUT_AN_AMOUNT))
def test_a_closing_balance_without_an_amount_does_not_move_its_file_ahead(
    world: World, balamt: str
) -> None:
    # The first file covers 1 to 31 January; its closing balance is dated 1 January but
    # states no amount, so it dates nothing (section 4.6 rule 2): the file covers up to
    # 31 January, and comes after the second, which covers up to 15 January. The second
    # is admitted, and the first, without its line of the 5th, overlaps it incompletely.
    whole_month = WHOLE_MONTH_DATED_WITHOUT_AN_AMOUNT[balamt]
    first_half = file_of(
        jan(end="20260115", txns=[b.Txn("A-1", "20260105", "-10.00")], balance="100.00")
    )
    world.book("Assets:Checking", "-890.00")  # the first half opens with 110.00
    result = world.propose(world.put(whole_month), world.put(first_half), as_json=True)
    assert result.code == 7, result.err
    assert [(r["position"], r["status"], r["reason"]) for r in json.loads(result.out)] == [
        (1, "rejected", "overlap with an admitted statement is incomplete"),
        (2, "admitted", None),
    ]
    assert world.staged(whole_month) == (0, 0)


def test_an_available_balance_is_never_the_closing_balance(world: World) -> None:
    data = file_of(jan(balance=None, available=("985.00", "20260131", None)))
    world.admit(data)
    row = world.statement(data)
    assert (row["balance_check"], row["balance_check_reason"]) == (
        "not_possible",
        "no_closing_balance",
    )
    assert (row["closing_balance"], row["closing_balance_date"]) == (None, None)
    world.admit(FEB)  # nothing to anchor February's balance check on
    assert world.statement(FEB)["balance_check"] == "not_possible"
    assert world.statement(FEB)["balance_anchor"] is None


# A February of Assets:Multi in EUR whose only stated balance is a USD available balance
# dated at noon: it would carry USD over the whole of February.
FEB_MULTI_INTRADAY_AVAILABLE_USD = file_of(
    feb(**MULTI, txns=[], balance=None, available=("5.00", "20260228120000", "USD"))
)


@pytest.mark.parametrize("one_call", [False, True], ids=["call-by-call", "in-one-call"])
def test_a_balance_dated_during_the_day_does_not_bridge_a_gap_in_its_currency(
    world: World, one_call: bool
) -> None:
    # January carries EUR and USD. February's USD balance is dated during the day: an
    # intraday cutoff, rejected (section 4.6 rule 9), so February covers no day of USD,
    # and March's USD misses February (section 5, *Overlap is judged per currency*).
    march = file_of(mar(**MULTI, curdef="USD", balance="5.00"))
    files = (JAN_MULTI_USD, FEB_MULTI_INTRADAY_AVAILABLE_USD, march)
    if one_call:
        result = world.propose(*(world.put(f) for f in files), as_json=True)
        assert result.code == 7, result.err
        reports = [(r["status"], r["reason"]) for r in json.loads(result.out)]
    else:
        reports = []
        for data, code in zip(files, (0, 7, 7), strict=True):
            result = world.propose(world.put(data))
            assert result.code == code, result.err
            row = world.statement(data)
            reports.append((row["status"], row["reason"]))
    assert reports == [
        ("admitted", None),
        ("rejected", "intraday cutoff not supported"),
        ("rejected", "previous statement not admitted"),
    ]
    assert world.staged(FEB_MULTI_INTRADAY_AVAILABLE_USD) == (0, 0)
    assert world.staged(march) == (0, 0)


@pytest.mark.parametrize("currency", [None, "USD"], ids=["no-currency", "another-currency"])
def test_a_balance_list_entry_that_is_a_rate_or_a_count_is_no_balance(
    world: World, currency: str | None
) -> None:
    # Its BALTYPE says it is no amount of money: it is not held to whole cents, and its
    # currency is none the statement states or carries.
    named = (
        ""
        if currency is None
        else f"<CURRENCY>\n<CURRATE>1.0</CURRATE>\n<CURSYM>{currency}</CURSYM>\n</CURRENCY>\n"
    )
    entries = "".join(
        f"<BAL>\n<NAME>RATE</NAME>\n<DESC>synthetic rate</DESC>\n<BALTYPE>{kind}</BALTYPE>\n"
        f"<VALUE>{value}</VALUE>\n<DTASOF>20260131</DTASOF>\n{named}</BAL>\n"
        for kind, value in (("PERCENT", "2.125"), ("NUMBER", "1.125"))
    )
    data = _insert(JAN, "</STMTRS>", f"<BALLIST>\n{entries}</BALLIST>\n")
    result = world.propose(world.put(data))
    assert result.code == 0, result.err
    row = world.statement(data)
    assert (row["status"], row["balance_currency"]) == ("admitted", "EUR")
    assert world.staged(data) == (2, 2)
    world.admit(FEB)  # February chains onto January's closing balance
    assert world.statement(FEB)["balance_anchor"] == checksum(data)


# Januaries of Assets:Multi (EUR and USD) that state one balance in EUR, and another that
# states no amount (section 4.6 rule 2: no balance at all) in another currency.
EMPTY_BALANCE_IN_ANOTHER_CURRENCY = {
    "closing-self-closed": jan(
        **MULTI,
        balance=None,
        balance_empty=True,
        balance_currency="USD",
        available=("985.00", "20260131", None),
    ),
    "closing-empty": jan(
        **MULTI, balance="", balance_currency="USD", available=("985.00", "20260131", None)
    ),
    "available-empty": jan(**MULTI, available=("", "20260131", "USD")),
    # GBP is neither on the account's `open` nor configured: no balance names it.
    "available-empty-in-a-currency-of-neither": jan(**MULTI, available=("", "20260131", "GBP")),
}


@pytest.mark.parametrize(
    "stmt",
    list(EMPTY_BALANCE_IN_ANOTHER_CURRENCY.values()),
    ids=list(EMPTY_BALANCE_IN_ANOTHER_CURRENCY),
)
def test_a_balance_without_an_amount_states_no_currency(world: World, stmt: b.Stmt) -> None:
    # Not "balances in more than one currency", and no currency to declare or configure.
    world.book("Assets:Multi", "1000.00")
    data = file_of(stmt)
    result = world.propose(world.put(data))
    assert result.code == 0, result.err
    row = world.statement(data)
    assert (row["status"], row["balance_currency"]) == ("admitted", "EUR")
    assert world.staged(data) == (2, 2)


def test_json_reports_each_file_with_its_position_checksum_status_and_reason(
    world: World,
) -> None:
    bad = file_of(jan(acctid="ACCT-9999"))
    result = world.propose(world.put(JAN), world.put(bad), as_json=True)
    assert json.loads(result.out) == [
        {"position": 1, "checksum": checksum(JAN), "status": "admitted", "reason": None},
        {
            "position": 2,
            "checksum": checksum(bad),
            "status": "rejected",
            "reason": "account identity is not configured",
        },
    ]
    assert result.code == 7


NOISY_PLUGIN = (
    "import os, sys\n"
    "__plugins__ = ['run']\n"
    "os.write(1, b'written at import\\n')\n"
    "sys.__stdout__.write('through sys.__stdout__ at import\\n')\n"
    "def run(entries, options_map):\n"
    "    os.write(1, b'written while loading\\n')\n"
    "    sys.__stdout__.write('left in the buffer\\n')\n"
    "    print('printed while loading')\n"
    "    return entries, []\n"
)


@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
def test_what_a_ledger_plugin_writes_to_standard_output_stays_out_of_the_report(
    world_at_the_descriptors: World, monkeypatch: pytest.MonkeyPatch, as_json: bool
) -> None:
    # Past sys.stdout: straight to descriptor 1, and through sys.__stdout__, whose buffer
    # is flushed later. Standard output carries the report and nothing else.
    world = world_at_the_descriptors
    module = "autobook_test_propose_noisy"
    (world.root / f"{module}.py").write_text(NOISY_PLUGIN, encoding="utf-8")
    monkeypatch.syspath_prepend(str(world.root))
    monkeypatch.delitem(sys.modules, module, raising=False)
    (world.root / "ledger.beancount").write_text(
        f'plugin "{module}"\n{LEDGER}', encoding="utf-8"
    )
    rejected = file_of(jan(acctid="ACCT-9999"))

    result = world.propose(world.put(JAN), world.put(rejected), as_json=as_json)

    assert result.code == 7, result.err
    if as_json:
        assert result.out.count("\n") == 1
        report = json.loads(result.out)  # one document, and nothing but it
        assert [(r["position"], r["status"]) for r in report] == [
            (1, "admitted"),
            (2, "rejected"),
        ]
    else:
        assert result.out == "file 1: admitted\n"
    assert "file 2: rejected: account identity is not configured" in result.err
    for said in (
        "written at import",
        "through sys.__stdout__ at import",
        "written while loading",
        "left in the buffer",
        "printed while loading",
    ):
        assert said in result.err, said


# The installed command: the `autobook` entry point of pyproject.toml, as a process of its
# own (the first argument is the pyproject.toml to read it from).
CONSOLE_SCRIPT = """\
import importlib, sys, tomllib
with open(sys.argv.pop(1), "rb") as file:
    module, function = tomllib.load(file)["project"]["scripts"]["autobook"].split(":")
sys.argv[0] = "autobook"
sys.exit(getattr(importlib.import_module(module), function)())
"""
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_in_a_process_of_its_own_the_report_alone_reaches_standard_output(
    world: World,
) -> None:
    # Standard output a pipe, as the driver reads it: the report is written to the copy of
    # descriptor 1 taken before the ledger loads; what the plugin writes to descriptor 1,
    # or leaves in sys.__stdout__'s buffer, goes to standard error.
    module = "autobook_test_propose_noisy_process"
    (world.root / f"{module}.py").write_text(NOISY_PLUGIN, encoding="utf-8")
    (world.root / "ledger.beancount").write_text(
        f'plugin "{module}"\n{LEDGER}', encoding="utf-8"
    )
    path = world.put(JAN)
    paths = os.pathsep.join(filter(None, (str(world.root), os.environ.get("PYTHONPATH"))))
    argv = ["propose", "--config", str(world.config), "--json", path]

    child = subprocess.run(  # noqa: S603 - the interpreter running this test
        [sys.executable, "-c", CONSOLE_SCRIPT, str(PYPROJECT), *argv],
        env=dict(os.environ, PYTHONPATH=paths),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=120,
    )

    err = child.stderr.decode("utf-8", "replace")
    assert child.returncode == 0, err
    out = child.stdout.decode("utf-8")
    assert out.count("\n") == 1
    assert json.loads(out) == [
        {"position": 1, "checksum": checksum(JAN), "status": "admitted", "reason": None}
    ]
    for said in (
        "written at import",
        "through sys.__stdout__ at import",
        "written while loading",
        "left in the buffer",
        "printed while loading",
    ):
        assert said in err, said
    assert world.statement(JAN)["status"] == "admitted"


# --- 5. the driver contract ----------------------------------------------------------------


def test_a_producer_string_is_stored_with_the_statement(world: World) -> None:
    path = world.put(JAN)
    result = world.propose(path, producers=((path, "synthetic-plugin 1.2 memo-format 3"),))
    assert result.code == 0, result.err
    assert world.statement(JAN)["producer"] == "synthetic-plugin 1.2 memo-format 3"


def test_a_producer_string_that_is_not_utf8_is_a_usage_error(world: World) -> None:
    # An argument that is not UTF-8 reaches Python with a lone surrogate (os.fsdecode),
    # which the store cannot hold as text: a usage error of section 4.2, exit 2, named by
    # its position and never by its value, before the store is opened.
    first, second = world.put(JAN), world.put(FEB)
    plain = "synthetic-plugin \u00e4 1"  # UTF-8, if not ASCII
    result = world.propose(
        first,
        second,
        producers=((first, plain), (second, os.fsdecode(b"SECRET-PLUGIN \xff 2"))),
    )
    assert result.code == 2, result.err
    assert "error: --producer 2 is not UTF-8" in result.err
    assert "SECRET" not in result.err
    assert "Traceback" not in result.err
    assert not world.store.exists()  # nothing was opened, let alone recorded
    # A producer string that is UTF-8, however far from ASCII, is stored.
    result = world.propose(
        first, second, producers=((first, plain), (second, "plugin \u00e9 2"))
    )
    assert result.code == 0, result.err
    assert (world.statement(JAN)["producer"], world.statement(FEB)["producer"]) == (
        plain,
        "plugin \u00e9 2",
    )


def test_original_checksums_are_read_from_stdin_and_compared_as_raw_bytes(
    world: World,
) -> None:
    plain = world.put(JAN, "plain.ofx")
    odd = world.put(FEB, os.fsdecode(b"fil\xe9.ofx"))  # a name that is not UTF-8
    result = world.propose(
        plain, odd, originals=records(("ORIGINAL-A", odd), ("ORIGINAL-B", plain))
    )
    assert result.code == 0, result.err
    assert world.statement(JAN)["original_checksum"] == "ORIGINAL-B"
    assert world.statement(FEB)["original_checksum"] == "ORIGINAL-A"


def test_a_file_without_a_record_has_no_original_checksum(world: World) -> None:
    first, second = world.put(JAN), world.put(FEB)
    assert world.propose(first, second, originals=records(("ORIGINAL-A", second))).code == 0
    assert world.statement(JAN)["original_checksum"] is None
    assert world.statement(FEB)["original_checksum"] == "ORIGINAL-A"


def test_a_rejected_file_records_the_producer_and_original_of_the_last_handover(
    world: World,
) -> None:
    data = file_of(jan(bankid="777000", acctid="ACCT-0009"))
    path = world.put(data)
    world.propose(
        path, producers=((path, "plugin 1"),), originals=records(("ORIGINAL-1", path))
    )
    row = world.statement(data)
    assert (row["status"], row["producer"], row["original_checksum"]) == (
        "rejected",
        "plugin 1",
        "ORIGINAL-1",
    )
    world.write_config(EXTRA)
    world.propose(path, producers=((path, "plugin 2"),))
    row = world.statement(data)
    assert (row["status"], row["producer"], row["original_checksum"]) == (
        "admitted",
        "plugin 2",
        None,
    )


def test_copies_of_one_file_with_different_producers_are_all_rejected(world: World) -> None:
    first, second, third = world.put(JAN), world.put(JAN), world.put(JAN)
    result = world.propose(
        first,
        second,
        third,
        producers=((first, "plugin 1"), (second, "plugin 2")),
        as_json=True,
    )
    assert result.code == 7
    assert [r["reason"] for r in json.loads(result.out)] == ["one file, two producers"] * 3
    for position in (1, 2, 3):
        assert f"file {position}: rejected: one file, two producers" in result.err
    row = world.statement(JAN)
    assert (row["status"], row["producer"], row["original_checksum"]) == (
        "rejected",
        None,
        None,
    )
    assert world.staged(JAN) == (0, 0)
    assert "plugin" not in result.err
    assert world.query("SELECT * FROM statements WHERE producer IS NOT NULL") == []


def test_copies_of_one_file_with_different_originals_are_all_rejected(world: World) -> None:
    first, second = world.put(JAN), world.put(JAN)
    result = world.propose(first, second, originals=records(("ORIGINAL-1", first)))
    assert result.code == 7
    assert result.err.count("rejected: one file, two originals") == 2
    row = world.statement(JAN)
    assert (row["reason"], row["producer"], row["original_checksum"]) == (
        "one file, two originals",
        None,
        None,
    )
    assert world.staged(JAN) == (0, 0)


def test_copies_that_agree_are_one_file(world: World) -> None:
    first, second = world.put(JAN), world.put(JAN)
    result = world.propose(
        first,
        second,
        producers=((first, "plugin 1"), (second, "plugin 1")),
        as_json=True,
    )
    assert result.code == 0, result.err
    assert [r["status"] for r in json.loads(result.out)] == ["admitted", "skipped"]
    assert world.staged(JAN) == (2, 2)


def test_a_conversion_of_an_admitted_original_is_rejected_even_when_admitted_in_the_call(
    world: World,
) -> None:
    first, second = world.put(JAN), world.put(JAN_RECONVERTED)
    result = world.propose(
        first, second, originals=records(("ORIGINAL-1", first), ("ORIGINAL-1", second))
    )
    assert result.code == 7
    outcomes = {checksum(d): world.statement(d)["status"] for d in (JAN, JAN_RECONVERTED)}
    assert sorted(outcomes.values()) == ["admitted", "rejected"]


def _record(checksum_: str, path: str) -> bytes:
    return checksum_.encode() + b"\t" + os.fsencode(path) + b"\0"


# Each case builds, from the paths of two real files, the extra arguments, the FILE
# arguments and the standard input of a call that section 4.2 calls a usage error.
USAGE_ERRORS = [
    pytest.param(
        lambda a, b_: (["--producer", b_ + ".nope", "x"], [a], None),
        "--producer 1 names no FILE",
        id="producer-names-no-file",
    ),
    pytest.param(
        lambda a, b_: (["--producer", a, "x", "--producer", a, "y"], [a], None),
        "--producer 2 repeats the file",
        id="producer-twice",
    ),
    pytest.param(
        lambda a, b_: (
            ["--producer", a, "plugin 1", "--producer", b_, os.fsdecode(b"SECRET \xff 2")],
            [a, b_],
            None,
        ),
        "--producer 2 is not UTF-8",
        id="producer-not-utf8",
    ),
    pytest.param(
        lambda a, b_: ([], [a, a], None), "FILE 2 repeats FILE 1", id="same-path-twice"
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("SECRETSUM1", a) + _record("SECRETSUM2", a)),
        "record 2 repeats the file",
        id="record-twice",
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("SECRETSUM1", b_ + ".nope")),
        "record 1 names no FILE",
        id="record-names-no-file",
    ),
    pytest.param(
        lambda a, b_: ([], [a], b"SECRETSUM1 " + os.fsencode(a) + b"\0"),
        "record 1 has no tab",
        id="record-without-tab",
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("SECRETSUM1", a)[:-1]),
        "record 1 is not ended by a NUL",
        id="record-not-ended",
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("SECRETSUM1", a) + b"SECRETSUM2"),
        "record 2 is not ended by a NUL",
        id="bytes-after-the-last-nul",
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("SECRET SUM", a)),
        "record 1: the checksum",
        id="checksum-with-a-space",
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("", a)), "record 1: the checksum", id="checksum-empty"
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("S" * 129, a)),
        "record 1: the checksum",
        id="checksum-too-long",
    ),
    pytest.param(
        lambda a, b_: ([], [a], b"SECRET\xc3\xa4\t" + os.fsencode(a) + b"\0"),
        "record 1: the checksum",
        id="checksum-not-ascii",
    ),
    pytest.param(
        lambda a, b_: ([], [a], _record("SECRET\x01", a)),
        "record 1: the checksum",
        id="checksum-control-character",
    ),
    pytest.param(
        lambda a, b_: (
            [],
            [a, b_],
            _record("OKSUM", a) + _record("OKSUM-2", b_) + _record("SECRETSUM3 ", a),
        ),
        "record 3: the checksum",
        id="a-later-record-is-named-by-its-position",
    ),
]


@pytest.mark.parametrize(("build", "message"), USAGE_ERRORS)
def test_a_usage_error_exits_2_names_the_position_and_never_the_checksum(
    world: World, build: Any, message: str
) -> None:
    first, second = world.put(JAN), world.put(FEB)
    extra, files, stdin = build(first, second)
    result = world.propose(*files, originals=stdin, extra=tuple(extra))
    assert result.code == 2, result.err
    assert message in result.err
    assert "SECRET" not in result.err
    assert "OKSUM" not in result.err
    assert not world.store.exists()  # nothing was opened, let alone recorded


def _closed_stream() -> io.TextIOWrapper:
    stream = io.TextIOWrapper(io.BytesIO(b""))
    stream.close()
    return stream


# Standard inputs that offer no bytes to read: one of text only (its bytes cannot be told
# from the text: encoded again, a path that is not UTF-8 would not be the one passed), a
# closed descriptor (Python sets sys.stdin to None), and a stream closed already.
STDIN_WITHOUT_BYTES = [
    pytest.param(
        lambda path: io.StringIO(f"SECRETSUM1\t{path}\0"), id="text-without-a-byte-stream"
    ),
    pytest.param(lambda path: None, id="closed"),
    pytest.param(lambda path: _closed_stream(), id="a-closed-stream"),
]


@pytest.mark.parametrize("stdin", STDIN_WITHOUT_BYTES)
def test_original_checksums_are_read_from_standard_input_as_bytes_only(
    world: World, stdin: Any
) -> None:
    path = world.put(JAN)
    world.monkeypatch.setattr(sys, "stdin", stdin(path))
    result = world.propose(path, extra=("--originals-from", "-"))
    assert result.code == 2, result.err
    assert "--originals-from -: standard input cannot be read as bytes" in result.err
    assert "SECRET" not in result.err
    assert not world.store.exists()  # nothing was opened, let alone recorded


# --- 6. one store transaction per call (D4) ---------------------------------------------


def test_a_failure_after_the_first_file_was_written_leaves_the_store_as_it_was(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.admit(JAN)  # the store exists, with content
    before = world.snapshot()
    staging = importlib.import_module("autobook.staging")
    original = staging.Store.admit
    written: list[int] = []

    def seam(self: Any, row: Any, lines: Any) -> None:
        # The seam: Store.admit, the one write that records an admitted statement.
        if written:
            raise sqlite3.OperationalError("disk I/O error")
        original(self, row, lines)
        count = self._db.execute("SELECT count(*) FROM statements").fetchone()[0]
        written.append(count)

    monkeypatch.setattr(staging.Store, "admit", seam)
    second, third = card_file(), FEB
    result = world.propose(world.put(second), world.put(third))

    assert written == [2]  # the first file's admission had been written to the store
    assert result.code == 2
    assert world.snapshot() == before
    assert (
        world.query(
            "SELECT * FROM statements WHERE checksum IN (?, ?)",
            checksum(second),
            checksum(third),
        )
        == []
    )


def test_a_ledger_that_does_not_load_leaves_the_store_unchanged(world: World) -> None:
    world.admit(JAN)
    before = world.snapshot()
    (world.root / "ledger.beancount").write_text("this is not beancount\n", encoding="utf-8")
    data = FEB
    result = world.propose(world.put(data))
    assert result.code == 2
    assert "ledger" in result.err
    assert world.snapshot() == before
    assert world.query("SELECT * FROM statements WHERE checksum = ?", checksum(data)) == []


def test_a_rejection_in_the_call_does_not_undo_the_others(world: World) -> None:
    # One commit at the end: the rejection and the admission are recorded together.
    bad = file_of(jan(acctid="ACCT-9999"))
    result = world.propose(world.put(JAN), world.put(bad))
    assert result.code == 7
    assert world.statement(JAN)["status"] == "admitted"
    assert world.statement(bad)["status"] == "rejected"


# --- 7. privacy and the store -----------------------------------------------------------------


def test_nothing_private_reaches_standard_error_or_a_stored_reason(world: World) -> None:
    secret = {
        "memo": "PRIVATE-MEMO-QQ",
        "name": "PRIVATE-NAME-QQ",
        "acct": "ACCT-PRIVATE-QQ",
        "bank": "BANK-PRIVATE-QQ",
        "amount": "-123.456",
    }
    shared = {"name": secret["name"], "memo": secret["memo"]}
    files = [
        file_of(jan(acctid=secret["acct"], bankid=secret["bank"], txns=[b.Txn(**shared)])),
        file_of(jan(txns=[b.Txn(amount=secret["amount"], **shared)])),
        file_of(jan(txns=[b.Txn(posted="20260301", **shared)])),
        file_of(jan(txns=[b.Txn(fitid=None, posted=None, **shared)])),
        file_of(jan(txns=[b.Txn(correct_action="DELETE", **shared)])),
        file_of(jan(), jan(acctid=secret["acct"], txns=[b.Txn(**shared)])),
        file_of(jan(acctid=secret["acct"], txns=[b.Txn(**shared)]), truncate=50),
    ]
    paths = [world.put(data, f"private-dir-{n}.ofx") for n, data in enumerate(files)]
    result = world.propose(*paths)
    assert result.code == 7
    assert result.err.count("rejected:") == len(files)
    stored = " ".join(r["reason"] for r in world.query("SELECT reason FROM statements"))
    shown = result.err + stored
    for value in [*secret.values(), "private-dir", str(world.root), "985", "10.00", "1000"]:
        assert value not in shown, value


def test_the_store_is_private(world: World) -> None:
    world.admit(JAN)
    assert stat.S_IMODE(world.store.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(world.store.stat().st_mode) == 0o600


@pytest.mark.parametrize("version", [0, 8, 99])
def test_a_store_with_another_schema_version_is_refused(world: World, version: int) -> None:
    world.admit(JAN)
    db = sqlite3.connect(world.store)
    db.execute(f"PRAGMA user_version = {version}")
    db.close()
    before = world.snapshot()
    result = world.propose(world.put(FEB))
    assert result.code == 2
    assert "schema version" in result.err
    assert world.snapshot() == before


def test_a_new_store_has_schema_version_7(world: World) -> None:
    world.admit(JAN)
    assert world.query("PRAGMA user_version") == [{"user_version": 7}]


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_a_store_file_with_group_or_other_permissions_is_refused(
    world: World, mode: int
) -> None:
    world.admit(JAN)
    world.store.chmod(mode)
    result = world.propose(world.put(FEB))
    assert result.code == 2
    assert "not private" in result.err
    world.store.chmod(0o600)
    assert world.query("SELECT * FROM statements WHERE checksum = ?", checksum(FEB)) == []


@pytest.mark.parametrize("mode", [0o750, 0o705, 0o755])
def test_a_store_directory_with_group_or_other_permissions_is_refused(
    world: World, mode: int
) -> None:
    world.admit(JAN)
    world.store.parent.chmod(mode)
    try:
        result = world.propose(world.put(FEB))
    finally:
        world.store.parent.chmod(0o700)
    assert result.code == 2
    assert "not private" in result.err
    assert world.query("SELECT * FROM statements WHERE checksum = ?", checksum(FEB)) == []


# --- the command and the configuration ---------------------------------------------------


def test_exit_0_when_nothing_is_rejected_and_the_ledger_is_never_written(world: World) -> None:
    ledger = world.root / "ledger.beancount"
    before = ledger.read_bytes()
    result = world.propose(world.put(JAN), world.put(card_file()))
    assert result.code == 0, result.err
    assert "file 1: admitted" in result.out
    assert ledger.read_bytes() == before
    assert sorted(p.name for p in world.root.iterdir()) == [
        "autobook",
        "config.toml",
        "in",
        "ledger.beancount",
    ]


def test_the_default_configuration_is_read_from_xdg_config_home(world: World) -> None:
    default = world.root / "xdg-config" / "autobook"
    default.mkdir(parents=True)
    (default / "config.toml").write_bytes(
        world.config.read_bytes().replace(
            b'main = "ledger.beancount"', f'main = "{world.root}/ledger.beancount"'.encode()
        )
    )
    cli = importlib.import_module("autobook.cli")
    path = world.put(JAN)
    assert cli.main(["propose", path]) == 0


CONFIG_ERRORS = [
    pytest.param(
        lambda text: text.replace('ids = "bank"', 'ids = "bank"\nsecret = 1'), id="unknown-key"
    ),
    pytest.param(lambda text: text + "\n[extra]\nx = 1\n", id="unknown-section"),
    pytest.param(
        lambda text: text.replace('bankid = "111000"', 'bankid = "222000"', 1)
        .replace('acctid = "ACCT-0001"', 'acctid = "ACCT-0002"', 1)
        .replace('"CHECKING"', '"SAVINGS"', 1),
        id="duplicate-identity",
    ),
    pytest.param(
        lambda text: text.replace(
            'account = ["Assets", "Savings"]', 'account = ["Assets", "Checking"]'
        ),
        id="duplicate-account",
    ),
    pytest.param(
        lambda text: text.replace('currencies = ["EUR", "USD"]', "currencies = []"),
        id="no-currencies",
    ),
    pytest.param(lambda text: text.replace('ids = "bank"', 'ids = "maybe"'), id="bad-ids"),
    pytest.param(
        lambda text: text.replace('issuer = { org = "EXAMPLE CARD" }', "issuer = {}"),
        id="empty-issuer",
    ),
    pytest.param(
        lambda text: text.replace('kind = "bank"', 'kind = "broker"', 1), id="bad-kind"
    ),
    pytest.param(lambda text: text.replace('bankid = "111000"\n', "", 1), id="missing-bankid"),
    pytest.param(
        lambda text: text.replace("[ledger]", "[ledger]\nextra = 1"), id="unknown-ledger-key"
    ),
    pytest.param(lambda text: "not = [valid", id="invalid-toml"),
]


@pytest.mark.parametrize("edit", CONFIG_ERRORS)
def test_a_configuration_error_exits_2_and_quotes_no_value(world: World, edit: Any) -> None:
    world.config.write_text(edit(world.config.read_text(encoding="utf-8")), encoding="utf-8")
    result = world.propose(world.put(JAN))
    assert result.code == 2
    for value in ("ACCT-0001", "ACCT-0002", "111000", "222000", "EXAMPLE CARD", "secret = 1"):
        assert value not in result.err
    assert not world.store.exists()


def test_a_missing_configuration_exits_2(world: World) -> None:
    world.config.unlink()
    assert world.propose(world.put(JAN)).code == 2


def test_a_file_that_cannot_be_read_is_a_usage_error_and_nothing_is_recorded(
    world: World,
) -> None:
    result = world.propose(world.put(JAN), str(world.root / "in" / "absent.ofx"))
    assert result.code == 2
    assert not world.store.exists()
