"""The OFX parser (proposal 0005 section 4.6), ``autobook.pipeline.statement_source``.

Every file is built by ``tests/fixtures/synthetic/ofx_builder.py`` (standard library
only; everything in it is invented). The parser is loaded inside each test, never at
module scope.
"""

from __future__ import annotations

import builtins
import datetime
import importlib
import shutil
import subprocess
import sys
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.synthetic import ofx_builder as b


def _source() -> Any:
    return importlib.import_module("autobook.pipeline.statement_source")


def _read(data: bytes) -> Any:
    return _source().read_statements(data)


def _refusal(data: bytes) -> Any:
    source = _source()
    with pytest.raises(source.Refused) as caught:
        source.read_statements(data)
    return caught.value


BANK = b.Stmt(
    bankid="111000",
    branchid="BR-7",
    acctid="ACCT-0001",
    accttype="SAVINGS",
    curdef="EUR",
    start="20260101",
    end="20260131",
    balance="1234.50",
    asof="20260131",
    txns=[
        b.Txn(fitid="F-1", posted="20260105", amount="-12.50", name="SYNTHETIC SHOP"),
        b.Txn(fitid="F-2", posted="20260106", amount="100", name="SYNTHETIC PAYER"),
    ],
)


def test_a_bank_statement_is_read_with_its_identity_period_balance_and_lines() -> None:
    statement = _read(b.ofx(BANK))
    identity = statement.identity
    assert statement.kind == "bank"
    assert (identity.bankid, identity.branchid, identity.acctid, identity.accttype) == (
        "111000",
        "BR-7",
        "ACCT-0001",
        "SAVINGS",
    )
    assert statement.curdef == "EUR"
    assert statement.start.day == datetime.date(2026, 1, 1)
    assert statement.end.day == datetime.date(2026, 1, 31)
    balance = statement.ledger_balance
    assert balance.amount == 123450
    assert isinstance(balance.amount, int)
    assert balance.asof.day == datetime.date(2026, 1, 31)
    assert [(x.fitid, x.posted, x.amount) for x in statement.lines] == [
        ("F-1", datetime.date(2026, 1, 5), -1250),
        ("F-2", datetime.date(2026, 1, 6), 10000),
    ]


def test_a_bank_statement_without_a_branch_has_none() -> None:
    statement = _read(b.ofx(b.Stmt(branchid=None)))
    assert statement.identity.branchid is None


def test_a_card_statement_takes_its_issuer_from_the_sign_on() -> None:
    card = b.Stmt(kind="card", acctid="CARD-0001", balance="-45.00", end="20260131")
    statement = _read(b.ofx(card, org="EXAMPLE CARD", fid="9001"))
    assert statement.kind == "card"
    identity = statement.identity
    assert (identity.acctid, identity.org, identity.fid) == (
        "CARD-0001",
        "EXAMPLE CARD",
        "9001",
    )
    assert statement.ledger_balance.amount == -4500
    assert _read(b.ofx(card, org=None, fid=None)).identity.org is None


def test_name_and_memo_are_kept_byte_for_byte() -> None:
    # 0005 section 4.6 rule 1: nothing is trimmed, closed or unclosed. Unclosed, the
    # builder writes the next tag right after a leaf's text: both forms hold its bytes.
    memo = "  first line\r\nsecond & <third> \"fourth\" 'fifth' äü " + "x" * 300 + "  "
    name = "NAME " + "y" * 80 + "\u00a0"
    line = b.Txn(name=name, memo=memo)
    for closed in (True, False):
        data = b.ofx(b.Stmt(txns=[line]), closed=closed)
        assert closed or b"\xc2\xa0<MEMO>  first line" in data  # no tag closes the NAME
        got = _read(data).lines[0]
        assert (got.name, got.memo) == (name, memo), f"closed={closed}"


# White space a memo or a name can end with, all of it the value's own.
OWN_WHITE_SPACE = [
    pytest.param(" ", id="a-space"),
    pytest.param("   ", id="spaces"),
    pytest.param("\u00a0", id="a-non-breaking-space"),
    pytest.param("\t", id="a-tab"),
    pytest.param(" \u00a0 ", id="mixed"),
    pytest.param("\r\n", id="a-line-break"),
    pytest.param("\n", id="a-line-feed"),
    pytest.param("\r", id="a-carriage-return"),
    pytest.param("\n  ", id="a-line-break-and-spaces"),
    pytest.param("\r\n\t", id="a-line-break-and-a-tab"),
    pytest.param("\r\n  ", id="a-line-break-and-two-spaces"),
    pytest.param("\r\n\r\n", id="two-line-breaks"),
    pytest.param("\u3000", id="an-ideographic-space"),
]


@pytest.mark.parametrize("ending", OWN_WHITE_SPACE)
def test_a_name_or_memo_reads_the_same_closed_or_unclosed(ending: str) -> None:
    # The same bytes, closed by their own end tag or followed at once by the next tag:
    # the value is all of them either way, whatever white space it ends with.
    line = b.Txn(name="SYNTHETIC SHOP" + ending, memo=ending + "synthetic memo" + ending)
    unclosed = b.ofx(b.Stmt(txns=[line]), closed=False)
    assert f"<NAME>{line.name}<MEMO>{line.memo}</STMTTRN>".encode() in unclosed
    read = [_read(b.ofx(b.Stmt(txns=[line]))).lines[0], _read(unclosed).lines[0]]
    assert [(x.name, x.memo) for x in read] == [(line.name, line.memo)] * 2


def test_an_unclosed_leaf_keeps_all_of_its_text_up_to_the_next_tag() -> None:
    # An indented OFX 1.x SGML record, every leaf unclosed, with CR LF line ends. Nothing
    # in the file tells a line break and an indent before the next tag from the value's
    # own, so NAME and MEMO keep them, as they would closed. A value read as a date, an
    # amount or an ID is read without the white space around it.
    record = (
        "<STMTTRN>\r\n  <TRNTYPE>OTHER\r\n  <DTPOSTED>20260105\r\n  <TRNAMT>-10.00\r\n"
        "  <FITID>R-1\r\n  <NAME>SYNTHETIC SHOP \r\n\t\t<MEMO>synthetic memo\u00a0\r\n"
        "</STMTTRN>\r\n"
    )
    (line,) = _read(_well_formed(records=record)).lines
    assert (line.fitid, line.amount, line.posted) == ("R-1", -1000, datetime.date(2026, 1, 5))
    assert (line.name, line.memo) == ("SYNTHETIC SHOP \r\n\t\t", "synthetic memo\u00a0\r\n")
    # The same bytes in closed leaves read the same.
    closed = record.replace("\t\t<MEMO>", "\t\t</NAME><MEMO>").replace(
        "\r\n</STMTTRN>", "\r\n</MEMO></STMTTRN>"
    )
    (same,) = _read(_well_formed(records=closed)).lines
    assert (same.name, same.memo) == (line.name, line.memo)


def test_xml_escapes_are_decoded_once() -> None:
    text = b.ofx("""<STMTRS>
<CURDEF>EUR</CURDEF>
<BANKTRANLIST><DTSTART>20260101</DTSTART><DTEND>20260131</DTEND>
<STMTTRN><DTPOSTED>20260105</DTPOSTED><TRNAMT>-1.00</TRNAMT><FITID>E-1</FITID>
<NAME>A &amp; B &lt;&gt; &quot;&apos;</NAME><MEMO>&#65;&#x42; &amp;amp; &bogus;</MEMO></STMTTRN>
</BANKTRANLIST></STMTRS>""")
    line = _read(text).lines[0]
    assert line.name == "A & B <> \"'"
    assert line.memo == "AB &amp; &bogus;"


def test_a_date_is_its_day_and_dtuser_is_never_read() -> None:
    line = b.Txn(posted="20260107235959.123[-5:EST]", user_date="20991231")
    got = _read(b.ofx(b.Stmt(txns=[line]))).lines[0]
    assert got.posted == datetime.date(2026, 1, 7)


def test_the_effective_currency_is_currency_over_curdef_never_origcurrency() -> None:
    lines = [
        b.Txn(fitid="1"),
        b.Txn(fitid="2", currency="USD"),
        b.Txn(fitid="3", orig_currency="GBP"),
        b.Txn(fitid="4", currency="USD", orig_currency="GBP"),
    ]
    got = _read(b.ofx(b.Stmt(curdef="EUR", txns=lines))).lines
    assert [x.currency for x in got] == ["EUR", "USD", "EUR", "USD"]


def test_correction_markers_are_reported_where_present() -> None:
    lines = [
        b.Txn(fitid="1"),
        b.Txn(fitid="2", correct_fitid="1"),
        b.Txn(fitid="3", correct_action="DELETE"),
        b.Txn(fitid="4", reversal_fitid="1"),
    ]
    got = _read(b.ofx(b.Stmt(txns=lines))).lines
    assert [(x.correct_fitid, x.correct_action, x.reversal_fitid) for x in got] == [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ]
    assert [x.has_marker for x in got] == [False, True, True, True]


def test_unclosed_leaf_elements_are_accepted() -> None:
    closed = _read(b.ofx(BANK, closed=True))
    unclosed = _read(b.ofx(BANK, closed=False))
    assert unclosed == closed


def test_an_empty_balamt_is_absent_and_a_statement_may_have_no_lines() -> None:
    statement = _read(b.ofx(b.Stmt(balance_empty=True, txns=[])))
    assert statement.lines == ()
    assert statement.ledger_balance.amount is None
    assert statement.ledger_balance.amount_state == "missing"


@pytest.mark.parametrize(
    "stmt",
    [
        pytest.param(b.Stmt(txns=[], balance_empty=True, asof="20260101"), id="self-closed"),
        pytest.param(b.Stmt(txns=[], balance="", asof="20260101"), id="empty"),
        pytest.param(
            b.Stmt(txns=[], balance_empty=True, asof="20260101", balance_currency="USD"),
            id="with-a-currency",
        ),
    ],
)
def test_a_balance_whose_amount_is_empty_dates_nothing(stmt: b.Stmt) -> None:
    # Section 4.6 rule 2: its DTASOF is still read (checked for a time of day), but it
    # dates nothing: not the last day the statement covers, not a day of any balance.
    statement = _read(b.ofx(stmt))
    balance = statement.ledger_balance
    assert balance.amount_state == "missing"
    assert balance.asof.day == datetime.date(2026, 1, 1)
    assert balance.day is None
    assert statement.last_day == datetime.date(2026, 1, 31)
    dated = _read(b.ofx(b.Stmt(txns=[], balance="1.00", asof="20260101")))
    assert (dated.ledger_balance.day, dated.last_day) == (datetime.date(2026, 1, 1),) * 2


def test_availbal_is_read_as_a_stated_balance_and_never_as_the_closing_one() -> None:
    statement = _read(b.ofx(b.Stmt(balance=None, available=("12.34", "20260131", None))))
    assert statement.ledger_balance is None
    (available,) = statement.other_balances
    assert (available.amount, available.amount_state, available.currency) == (1234, "ok", "EUR")
    assert available.day == datetime.date(2026, 1, 31)
    assert _source().scan(statement).closings == ()  # no closing balance for the scan either
    both = _read(
        b.ofx(
            b.Stmt(
                balance="1.00",
                available=("10.005", "20260131", "USD"),
                other_balances=[("2.00", "20260131", "EUR")],
            )
        )
    )
    assert both.ledger_balance.amount == 100
    assert [(x.amount, x.amount_state, x.currency) for x in both.other_balances] == [
        (None, "fraction", "USD"),
        (200, "ok", "EUR"),
    ]
    empty = _read(b.ofx(b.Stmt(available=("", "20260131", None)))).other_balances[0]
    assert (empty.amount_state, empty.day) == ("missing", None)


def test_a_balance_list_entry_that_is_a_rate_or_a_count_is_not_a_balance() -> None:
    # BALTYPE PERCENT or NUMBER: no amount of money, so not read. Any other type, or none,
    # is read as money and held to the amount rules.
    def bal(kind: str | None, value: str) -> str:
        baltype = "" if kind is None else f"<BALTYPE>{kind}</BALTYPE>\n"
        return (
            f"<BAL>\n<NAME>OTHER</NAME>\n<DESC>other</DESC>\n{baltype}<VALUE>{value}</VALUE>\n"
            "<CURRENCY><CURRATE>1.0</CURRATE><CURSYM>USD</CURSYM></CURRENCY>\n</BAL>\n"
        )

    entries = (
        bal("PERCENT", "2.125")
        + bal("NUMBER", "7.5")
        + bal("DOLLAR", "1.00")
        + bal(None, "2.005")
        + bal("OTHER", "3.00")
    )
    statement = _read(_well_formed(after_list=f"<BALLIST>\n{entries}</BALLIST>\n"))
    assert [(x.amount, x.amount_state, x.currency) for x in statement.other_balances] == [
        (100, "ok", "USD"),
        (None, "fraction", "USD"),
        (300, "ok", "USD"),
    ]


@pytest.mark.parametrize(
    ("text", "cents", "state"),
    [
        ("12.50", 1250, "ok"),
        ("-0.10", -10, "ok"),
        ("7", 700, "ok"),
        ("12.500", 1250, "ok"),
        ("+3.0", 300, "ok"),
        ("12.505", None, "fraction"),
        ("0.001", None, "fraction"),
        # More digits than the default 28-digit context holds: decided on the exact value.
        ("1.000000000000000000000000000001", None, "fraction"),
        ("-1.00000000000000000000000000001", None, "fraction"),
        ("12345678901234567890123456.785", None, "fraction"),
        ("0." + "0" * 60 + "1", None, "fraction"),
        ("1.000000000000000000000000000000", 100, "ok"),
        # Whole cents outside SQLite's signed 64-bit INTEGER.
        ("92233720368547758.07", 2**63 - 1, "ok"),
        ("-92233720368547758.08", -(2**63), "ok"),
        ("92233720368547758.08", None, "range"),
        ("-92233720368547758.09", None, "range"),
        ("999999999999999999999.00", None, "range"),
        ("twelve", None, "invalid"),
        ("1E3", None, "invalid"),
        (None, None, "missing"),
    ],
)
def test_amounts_are_exact_cents_or_flagged_never_rounded(
    text: str | None, cents: int | None, state: str
) -> None:
    line = _read(b.ofx(b.Stmt(txns=[b.Txn(amount=text)]))).lines[0]
    assert (line.amount, line.amount_state) == (cents, state)
    balance = _read(b.ofx(b.Stmt(balance=text))).ledger_balance
    if text is None:
        assert balance is None
    else:
        assert (balance.amount, balance.amount_state) == (cents, state)


# Digits other than ASCII's, which name the same numbers: no OFX 1.0.2 converter writes
# one, and none is read as a number.
OTHER_DIGITS = [
    pytest.param(
        str.maketrans("0123456789", "".join(chr(0xFF10 + n) for n in range(10))), id="fullwidth"
    ),
    pytest.param(
        str.maketrans("0123456789", "".join(chr(0x0660 + n) for n in range(10))),
        id="arabic-indic",
    ),
]


@pytest.mark.parametrize("digits", OTHER_DIGITS)
def test_an_amount_or_a_date_in_digits_other_than_ascii_is_not_read(
    digits: dict[int, int],
) -> None:
    def other(text: str) -> str:
        return text.translate(digits)

    lines = [
        b.Txn(fitid="1", amount=other("-12.50")),
        b.Txn(fitid="2", amount="-12.5" + other("0")),  # one digit is enough
        b.Txn(fitid="3", posted=other("20260105")),
        b.Txn(fitid="4", posted="2026010" + other("5")),
    ]
    statement = _read(
        b.ofx(
            b.Stmt(
                start=other("20260101"),
                end="20260131",
                balance=other("1234.50"),
                asof=other("20260131"),
                txns=lines,
            )
        )
    )
    assert [(x.amount, x.amount_state) for x in statement.lines[:2]] == [(None, "invalid")] * 2
    assert [x.posted for x in statement.lines[2:]] == [None, None]
    assert [x.amount for x in statement.lines[2:]] == [-1000, -1000]  # ASCII: still read
    assert statement.start.day is None
    assert statement.end.day == datetime.date(2026, 1, 31)
    balance = statement.ledger_balance
    assert (balance.amount, balance.amount_state, balance.asof.day) == (None, "invalid", None)


def test_a_time_of_day_is_reported_for_the_period_and_the_balance() -> None:
    got = _read(b.ofx(b.Stmt(start="20260101120000", end="20260131235959", balance="1.00")))
    assert got.start.time == "120000"
    assert got.end.time == "235959"
    assert got.end.day == datetime.date(2026, 1, 31)


@pytest.mark.parametrize(
    ("written", "time"),
    [
        ("20260101000000.001", "000000.001"),
        ("20260101000000.5", "000000.5"),
        ("20260101000000.000", "000000"),  # a fraction of zeros only is none
        ("20260101000000.100[+1:CET]", "000000.1"),
        ("20260101235959.999", "235959.999"),
    ],
)
def test_a_fraction_of_a_second_is_part_of_the_time(written: str, time: str) -> None:
    got = _read(b.ofx(b.Stmt(start=written, end=written, balance="1.00", asof=written)))
    assert (got.start.time, got.end.time, got.ledger_balance.asof.time) == (time,) * 3
    assert got.start.day == datetime.date(2026, 1, 1)


@pytest.mark.parametrize(
    "data",
    [
        b"<?xml version='1.0' encoding='UTF-8'?><?OFX OFXHEADER='200' VERSION='211'?><OFX/>",
        b"OFXHEADER:200\nDATA:OFXSGML\nVERSION:211\n\n<OFX></OFX>",
    ],
)
def test_ofx_2_is_refused_as_unsupported(data: bytes) -> None:
    assert _refusal(data).reason == _source().OFX2


@pytest.mark.parametrize(
    "header",
    [
        b.HEADER.replace("VERSION:102", "VERSION:103"),
        b.HEADER.replace("DATA:OFXSGML", "DATA:OTHER"),
        b.HEADER.replace("OFXHEADER:100", "OFXHEADER:101"),
        "",
    ],
)
def test_another_header_is_refused(header: str) -> None:
    assert _refusal(b.ofx(BANK, header=header)).reason == _source().HEADER


def _declaring(encoding: str | None, charset: str | None) -> str:
    """The builder's header with ``ENCODING`` and ``CHARSET`` written as given (None
    leaves the row out)."""
    rows = b.HEADER.replace("ENCODING:UTF-8\n", "").replace("CHARSET:NONE\n", "")
    declared = "".join(
        f"{key}:{value}\n"
        for key, value in (("ENCODING", encoding), ("CHARSET", charset))
        if value is not None
    )
    return rows.replace("SECURITY:NONE\n", f"SECURITY:NONE\n{declared}")


# A name that is valid UTF-8 and not ASCII: read in another character set (cp1252), its
# bytes are other characters, so a file declaring one is never read as UTF-8.
ACCENTED = b.Stmt(txns=[b.Txn(name="SYNTHETIC \xc9 SHOP")])

# Headers declaring a character set the profile does not read (0005 section 4.6 rule 1).
OTHER_CHARACTER_SETS = [
    pytest.param(_declaring("USASCII", "1252"), id="usascii-1252"),
    pytest.param(_declaring("USASCII", "ISO-8859-1"), id="usascii-latin-1"),
    pytest.param(_declaring("UTF-8", "1252"), id="utf8-1252"),
    pytest.param(_declaring(None, "1252"), id="no-encoding-1252"),
    pytest.param(_declaring("UNICODE", "NONE"), id="unicode"),
    pytest.param(_declaring("utf-8", "NONE"), id="utf8-in-lower-case"),
    pytest.param(_declaring("", "NONE"), id="an-empty-encoding"),
    # A key in lower case declares as much: not an unknown row, skipped.
    pytest.param(_declaring("UTF-8", "1252").replace("CHARSET", "charset"), id="lower-key"),
    pytest.param(
        _declaring("UTF-8", "NONE").replace("CHARSET:NONE\n", "CHARSET:NONE\nCHARSET:NONE\n"),
        id="charset-twice",
    ),
    pytest.param(
        _declaring("UTF-8", "NONE").replace("ENCODING:UTF-8\n", "ENCODING:UTF-8\n" * 2),
        id="encoding-twice",
    ),
]


@pytest.mark.parametrize("header", OTHER_CHARACTER_SETS)
def test_a_declared_character_set_other_than_utf8_or_ascii_is_refused(header: str) -> None:
    # Never decoded as UTF-8 in its place: the name would read other characters than
    # the file says.
    assert _refusal(b.ofx(ACCENTED, header=header)).reason == _source().CHARSET


@pytest.mark.parametrize(
    ("encoding", "charset"),
    [
        pytest.param("UTF-8", "NONE", id="utf8"),
        pytest.param("UTF-8", None, id="utf8-without-a-charset"),
        pytest.param(None, "NONE", id="no-encoding"),
        pytest.param(None, None, id="neither"),
    ],
)
def test_utf8_declared_or_left_out_is_read_as_utf8(
    encoding: str | None, charset: str | None
) -> None:
    statement = _read(b.ofx(ACCENTED, header=_declaring(encoding, charset)))
    assert statement.lines[0].name == "SYNTHETIC \xc9 SHOP"


@pytest.mark.parametrize("charset", ["NONE", None], ids=["none", "no-charset"])
def test_an_ascii_file_is_read_as_ascii_and_a_byte_above_127_in_it_does_not_parse(
    charset: str | None,
) -> None:
    header = _declaring("USASCII", charset)
    assert _read(b.ofx(BANK, header=header)).lines[0].name == "SYNTHETIC SHOP"
    marked = b.Stmt(
        balance="10.00",
        txns=[
            b.Txn(fitid="1", name="SYNTHETIC \xc9 SHOP"),
            b.Txn(fitid="2", correct_action="X"),
        ],
    )
    refused = _refusal(b.ofx(marked, header=header))
    assert refused.reason == _source().NOT_OFX
    (only,) = refused.scanned  # what follows the byte is scanned as what precedes it
    assert (only.identity.acctid, only.markers) == ("ACCT-0001", True)
    assert [(c.amount, c.day) for c in only.closings] == [(1000, datetime.date(2026, 1, 31))]


@pytest.mark.parametrize(
    ("header", "reason"),
    [
        pytest.param(b.HEADER.replace("VERSION:102", "VERSION:103"), "HEADER", id="version"),
        pytest.param(b.HEADER.replace("DATA:OFXSGML\n", ""), "HEADER", id="no-data-row"),
        pytest.param(
            b.HEADER.replace("OFXHEADER:100", "OFXHEADER:101"), "HEADER", id="ofxheader"
        ),
        pytest.param("", "HEADER", id="no-header"),
        pytest.param(
            b.HEADER.replace("SECURITY:NONE", "SECURITY:NONE\nA STRAY ROW"),
            "NOT_OFX",
            id="stray-row",
        ),
        pytest.param(
            b.HEADER.replace("SECURITY:NONE", "SECURITY:NÖNE"), "NOT_OFX", id="non-ascii-row"
        ),
        pytest.param(
            b.HEADER.replace("OFXHEADER:100", "OFXHEADER:200"), "OFX2", id="ofxheader-2"
        ),
        pytest.param(_declaring("USASCII", "1252"), "CHARSET", id="another-character-set"),
    ],
)
def test_a_file_refused_for_its_header_still_yields_its_scan(header: str, reason: str) -> None:
    # Section 5, "One statement per file": every rejection scans every readable statement.
    # The body behind another SGML header is read for the scan, not for admission.
    marked = b.Stmt(
        balance="10.00", end="20260131", txns=[b.Txn(fitid="1", correct_action="X")]
    )
    refused = _refusal(b.ofx(marked, header=header))
    assert refused.reason == getattr(_source(), reason)
    (only,) = refused.scanned
    assert (only.identity.acctid, only.markers) == ("ACCT-0001", True)
    assert [(c.amount, c.day) for c in only.closings] == [(1000, datetime.date(2026, 1, 31))]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an OFX file at all",
        b.HEADER.encode() + b"<OFX><SIGNONMSGSRSV1></OFX>",
        b.HEADER.encode() + b"<OFX></OFX>",
        b.HEADER.encode() + b"stray<OFX>text</OFX>",
        b.HEADER.encode() + b"\xff\xfe<OFX></OFX>",
        b.ofx(BANK, truncate=40),
    ],
)
def test_unparsable_input_is_refused(data: bytes) -> None:
    assert _refusal(data).reason == _source().NOT_OFX


def test_a_hostile_nesting_is_refused_not_crashed_on() -> None:
    deep = b.HEADER.encode() + b"<OFX>" + b"<AGG>" * 50_000
    assert _refusal(deep).reason == _source().NOT_OFX


# Fewer levels than the parser keeps open (40), and more.
SHALLOW, DEEP = 30, 45
# A statement whose second record carries a correction marker and whose closing balance
# is 100.00 on 31 January: what the scan must find, however deep it is wrapped.
HELD = b.Stmt(
    balance="100.00",
    txns=[
        b.Txn(fitid="1", posted="20260121", amount="-1.00"),
        b.Txn(fitid="2", posted="20260125", amount="-1.00", correct_action="DELETE"),
    ],
)
# The same, of a card: its identity holds the sign-on's FI.
HELD_CARD = b.Stmt(kind="card", acctid="CARD-0001", balance="-50.00", txns=HELD.txns)


def _span(data: bytes, element: str, nth: int) -> tuple[int, int]:
    """Where the ``nth`` ``element`` of ``data`` starts, and where it ends."""
    start = -1
    for _ in range(nth):
        start = data.index(f"<{element}>".encode(), start + 1)
    return start, data.index(f"</{element}>".encode(), start) + len(f"</{element}>")


def _nesting(wrappers: str, depth: int) -> tuple[bytes, bytes]:
    """``depth`` elements one in another, named after ``wrappers`` in turn (``A/B``: A, B,
    A, …, the outermost first): their start tags, and their closing tags."""
    cycle = wrappers.split("/")
    names = [cycle[i % len(cycle)] for i in range(depth)]
    opened = "".join(f"<{name}>" for name in names)
    closed = "".join(f"</{name}>" for name in reversed(names))
    return opened.encode(), closed.encode()


def _deep(data: bytes, element: str, wrappers: str, nth: int = 1, depth: int = DEEP) -> bytes:
    """``data`` with its ``nth`` ``element``, start tag to end tag, wrapped in ``depth``
    elements (:func:`_nesting`), each closed after it."""
    start, end = _span(data, element, nth)
    opened, closed = _nesting(wrappers, depth)
    return data[:start] + opened + data[start:end] + closed + data[end:]


def _holding(
    data: bytes,
    element: str,
    wrappers: str,
    nth: int = 1,
    depth: int = DEEP,
    *,
    closed: bool = True,
) -> bytes:
    """``data`` with ``depth`` elements (:func:`_nesting`) first thing in its ``nth``
    ``element``, before all it holds: closed there, or left open (a syntax error)."""
    start, _ = _span(data, element, nth)
    at = start + len(f"<{element}>")
    opened, closing = _nesting(wrappers, depth)
    return data[:at] + opened + (closing if closed else b"") + data[at:]


def _scan_of(data: bytes) -> set[Any]:
    """What the scan reads of ``data``, read or refused."""
    source = _source()
    try:
        return {source.scan(source.read_statements(data))}
    except source.Refused as refused:
        return set(refused.scanned)


# What is wrapped, and in what: elements of no profile, aggregates of the profile the scan
# reads nothing of, the elements it reads (records, closing balances, account aggregates,
# statements), and a mix of them.
PAST_THE_DEPTH_LIMIT = [
    pytest.param("STMTTRN", 2, "XWRAP", id="the-marked-record-in-elements-of-no-profile"),
    pytest.param("STMTTRN", 2, "BANKTRANLIST", id="the-marked-record-in-transaction-lists"),
    pytest.param("STMTTRN", 2, "STMTTRN", id="the-marked-record-in-records"),
    pytest.param("STMTTRN", 2, "LEDGERBAL", id="the-marked-record-in-closing-balances"),
    pytest.param("STMTTRN", 2, "BANKACCTFROM", id="the-marked-record-in-account-aggregates"),
    pytest.param(
        "STMTTRN", 2, "LEDGERBAL/BANKACCTFROM/STMTTRN", id="the-marked-record-in-a-mix"
    ),
    pytest.param("LEDGERBAL", 1, "XWRAP", id="the-closing-balance-in-elements-of-no-profile"),
    pytest.param("LEDGERBAL", 1, "BANKACCTTO", id="the-closing-balance-in-accounts-to"),
    pytest.param("LEDGERBAL", 1, "LEDGERBAL", id="the-closing-balance-in-closing-balances"),
    pytest.param("LEDGERBAL", 1, "STMTTRN", id="the-closing-balance-in-records"),
    pytest.param(
        "LEDGERBAL", 1, "BANKACCTFROM", id="the-closing-balance-in-account-aggregates"
    ),
    pytest.param("STMTRS", 1, "XWRAP", id="the-statement-in-elements-of-no-profile"),
    pytest.param("STMTRS", 1, "STMTTRNRS", id="the-statement-in-transaction-responses"),
    pytest.param("STMTRS", 1, "STMTTRN", id="the-statement-in-records"),
    pytest.param("STMTRS", 1, "LEDGERBAL", id="the-statement-in-closing-balances"),
    pytest.param("STMTRS", 1, "BANKACCTFROM", id="the-statement-in-account-aggregates"),
    pytest.param("STMTRS", 1, "STMTRS", id="the-statement-in-statements"),
    pytest.param("STMTRS", 1, "STMTTRN/STMTRS/LEDGERBAL", id="the-statement-in-a-mix"),
    pytest.param("BANKMSGSRSV1", 1, "XWRAP", id="the-message-set-in-elements-of-no-profile"),
    pytest.param("BANKMSGSRSV1", 1, "STMTTRN", id="the-message-set-in-records"),
]


@pytest.mark.parametrize(("element", "nth", "wrappers"), PAST_THE_DEPTH_LIMIT)
def test_a_record_or_a_closing_balance_past_the_depth_limit_is_still_scanned(
    element: str, nth: int, wrappers: str
) -> None:
    # Nesting past the limit refuses the file, and the parser keeps no more levels open
    # than the limit; but to open one more it lets go of one below the level the new one
    # opens in: the innermost the scan reads nothing of, else the innermost but the
    # statement the new level is in. So whatever wraps an intact record, closing balance
    # or statement, the scan reads all of it as behind fewer wrappers than the limit, and
    # finds the statement as it is unwrapped.
    data = b.ofx(HELD)
    refused = _refusal(_deep(data, element, wrappers, nth))
    assert refused.reason == _source().NOT_OFX
    assert set(refused.scanned) == _scan_of(_deep(data, element, wrappers, nth, SHALLOW))
    assert _scan_of(data) <= set(refused.scanned)


# What holds a nesting past the limit before all it holds, and of what: the elements the
# scan reads that hold it stay open, so what they hold after it is read.
HOLDING_PAST_THE_DEPTH_LIMIT = [
    pytest.param(HELD, "STMTTRN", 2, "XWRAP", True, id="the-marked-record-of-no-profile"),
    pytest.param(
        HELD, "STMTTRN", 2, "XWRAP", False, id="the-marked-record-of-no-profile-left-open"
    ),
    pytest.param(HELD, "STMTTRN", 2, "LEDGERBAL", True, id="the-marked-record-of-balances"),
    pytest.param(
        HELD, "STMTTRN", 2, "STMTTRN/STMTRS/LEDGERBAL", True, id="the-marked-record-of-a-mix"
    ),
    pytest.param(HELD, "LEDGERBAL", 1, "STMTRS", True, id="the-closing-balance-of-statements"),
    pytest.param(
        HELD, "LEDGERBAL", 1, "STMTRS/BANKACCTFROM/LEDGERBAL", True, id="the-balance-of-a-mix"
    ),
    pytest.param(HELD, "BANKACCTFROM", 1, "STMTRS", True, id="the-account-of-statements"),
    pytest.param(
        HELD, "BANKACCTFROM", 1, "STMTTRN/STMTRS/LEDGERBAL", True, id="the-account-of-a-mix"
    ),
    pytest.param(HELD, "STMTRS", 1, "STMTRS", True, id="the-statement-of-statements"),
    pytest.param(HELD, "STMTRS", 1, "LEDGERBAL", True, id="the-statement-of-balances"),
    pytest.param(HELD, "BANKTRANLIST", 1, "XWRAP", True, id="the-list-of-no-profile"),
    pytest.param(HELD_CARD, "FI", 1, "STMTRS", True, id="the-sign-on-fi-of-statements"),
    pytest.param(HELD_CARD, "SONRS", 1, "CCSTMTRS", True, id="the-sign-on-of-statements"),
    pytest.param(HELD_CARD, "CCACCTFROM", 1, "STMTRS", True, id="the-card-of-statements"),
]


@pytest.mark.parametrize(
    ("stmt", "element", "nth", "wrappers", "closed"), HOLDING_PAST_THE_DEPTH_LIMIT
)
def test_what_an_element_holds_after_a_nesting_past_the_depth_limit_is_still_scanned(
    stmt: b.Stmt, element: str, nth: int, wrappers: str, *, closed: bool
) -> None:
    # The levels let go of are the nesting's own, those just around what is read next:
    # the record, the closing balance, the account, the statement or the sign-on holding
    # it stay open, and what they hold after it is read as behind a shallower nesting.
    data = b.ofx(stmt)
    refused = _refusal(_holding(data, element, wrappers, nth, closed=closed))
    assert refused.reason == _source().NOT_OFX
    shallow = _holding(data, element, wrappers, nth, SHALLOW, closed=closed)
    assert set(refused.scanned) == _scan_of(shallow)
    assert _scan_of(data) <= set(refused.scanned)


# What is wrapped past the limit holds a short nesting of its own, first thing in it (three
# elements of no profile, two of them open one in another), before its amount or its ID:
# the element wrapped, and the one holding the nesting.
WRAPPED_HOLDING_A_NESTING = [
    pytest.param(HELD, "LEDGERBAL", "LEDGERBAL", id="the-closing-balance"),
    pytest.param(HELD, "BANKACCTFROM", "BANKACCTFROM", id="the-account"),
    pytest.param(HELD, "STMTRS", "LEDGERBAL", id="the-statement-by-its-balance"),
    pytest.param(HELD_CARD, "CCSTMTRS", "LEDGERBAL", id="the-card-by-its-balance"),
]


@pytest.mark.parametrize(("stmt", "element", "holder"), WRAPPED_HOLDING_A_NESTING)
def test_an_element_wrapped_past_the_depth_limit_is_read_whole_with_a_nesting_of_its_own(
    stmt: b.Stmt, element: str, holder: str
) -> None:
    # The levels let go of are the wrappers, which the scan reads nothing of, never the
    # closing balance or the account it reads: what it holds after the nesting is read.
    data = _holding(b.ofx(stmt), holder, "JUNK", 1, 3)
    refused = _refusal(_deep(data, element, "XWRAP"))
    assert refused.reason == _source().NOT_OFX
    assert set(refused.scanned) == _scan_of(_deep(data, element, "XWRAP", depth=SHALLOW))
    assert _scan_of(b.ofx(stmt)) <= set(refused.scanned)


def test_a_marker_in_a_record_let_go_of_still_counts_when_its_statement_is_let_go_of() -> None:
    # A statement wrapped in 40 others, its record holding a statement and more: past the
    # limit the record is let go of, so the marker read in what is still open in it counts
    # at once for the statement; and where every level open is one the scan reads, that
    # statement is let go of in turn, reported again once the marker counts.
    data = (
        b.HEADER
        + "<OFX>"
        + "<STMTRS>" * 40
        + "<STMTRS><CURDEF>EUR<BANKACCTFROM><BANKID>1<ACCTID>F</BANKACCTFROM>"
        + "<STMTTRN><STMTRS><XWRAP><YWRAP><CORRECTACTION>DELETE</YWRAP></XWRAP></STMTRS>"
        + "</STMTTRN></STMTRS>"
        + "</STMTRS>" * 40
        + "</OFX>"
    ).encode()
    refused = _refusal(data)
    assert refused.reason == _source().NOT_OFX
    (held,) = [s for s in refused.scanned if s.identity is not None]
    assert (held.identity.acctid, held.markers) == ("F", True)


# The depths a nesting is tried at below, against the shallow one: wherever its innermost
# level stands against the limit, whichever level is let go of.
AROUND_THE_DEPTH_LIMIT = range(SHALLOW + 1, DEEP + 6)


def _within(data: bytes, before: bytes, text: bytes) -> bytes:
    """``data`` with ``text`` written just before the first ``before``."""
    at = data.index(before)
    return data[:at] + text + data[at:]


def _differs(
    data: bytes, before: bytes, around: tuple[bytes, bytes], wrappers: str, *, closed: bool
) -> list[int]:
    """The depths of :data:`AROUND_THE_DEPTH_LIMIT` at which the scan of ``data`` with a
    nesting (:func:`_nesting`), closed or left open, between the two parts of ``around``,
    written just before ``before``, is not the scan of it with the shallow nesting. Each is
    refused as not OFX; the shallow one's scan holds what ``data``'s own does."""
    source = _source()
    ahead, behind = around

    def scan(depth: int) -> set[Any]:
        opened, closing = _nesting(wrappers, depth)
        nesting = opened + (closing if closed else b"")
        refused = _refusal(_within(data, before, ahead + nesting + behind))
        assert refused.reason == source.NOT_OFX
        return set(refused.scanned)

    shallow = scan(SHALLOW)
    assert _scan_of(data) <= shallow
    return [depth for depth in AROUND_THE_DEPTH_LIMIT if scan(depth) != shallow]


# What stands in the marked record: a nesting, closed again, just before its marker, then a
# closing tag that ends nothing open there (of an element of no profile, of a leaf, of an
# aggregate of the profile not open there); or just after FITID's start tag, so that the
# rest of FITID's text and its closing tag follow it.
NESTED_IN_THE_MARKED_RECORD = [
    pytest.param(b"<CORRECTACTION>", "BANKACCTFROM", b"</FOO>", id="then-a-stray-closing-tag"),
    pytest.param(b"<CORRECTACTION>", "BANKACCTFROM", b"</NAME>", id="then-a-leaf-closing-tag"),
    pytest.param(b"<CORRECTACTION>", "BANKACCTFROM", b"</FITID>", id="then-fitids-closing-tag"),
    pytest.param(
        b"<CORRECTACTION>", "BANKACCTFROM", b"</CURRENCY>", id="then-an-aggregates-closing-tag"
    ),
    pytest.param(b"<CORRECTACTION>", "LEDGERBAL", b"</FOO>", id="of-closing-balances"),
    pytest.param(b"<CORRECTACTION>", "STMTRS", b"</NAME>", id="of-statements"),
    pytest.param(b"<CORRECTACTION>", "STMTTRN", b"</FOO>", id="of-records"),
    pytest.param(b"<CORRECTACTION>", "XWRAP", b"</FOO>", id="of-no-profile"),
    pytest.param(b"<CORRECTACTION>", "XWRAP/YWRAP", b"</XWRAP>", id="of-no-profile-two-names"),
    pytest.param(b"2</FITID>", "BANKACCTFROM", b"", id="in-fitid"),
    pytest.param(
        b"2</FITID>", "CCSTMTRS/INVSTMTRS/STMTRS/BANKACCTFROM", b"", id="in-fitid-of-a-mix"
    ),
]


@pytest.mark.parametrize(("before", "wrappers", "after"), NESTED_IN_THE_MARKED_RECORD)
def test_a_record_holding_a_nesting_ends_only_at_its_own_closing_tag(
    before: bytes, wrappers: str, after: bytes
) -> None:
    # Past the limit the record may be the level let go of; it still ends only at its own
    # closing tag, or one around it, never at a closing tag of another name: what it holds
    # after the nesting, its marker, is read in it, as with fewer levels than the limit.
    data = b.ofx(HELD)
    assert _differs(data, before, (b"", after), wrappers, closed=True) == []


# What a closing balance holds before its amount: an element of no profile holding a
# nesting, closed (of account aggregates, of elements of no profile) or left open (of
# elements of no profile: an aggregate of the profile left open would keep it open), and
# then what stays in that element, up to its closing tag: a closing tag of another name
# and an amount (a decoy, never the balance's), or an element left open.
HELD_IN_AN_ELEMENT_OF_NO_PROFILE = [
    *[
        pytest.param(ahead, behind, wrappers, True, id=f"{name}-in-{wrappers}")
        for name, ahead, behind in [
            ("a-decoy-amount", b"<X>", b"</FOO><BALAMT>999.00</X>"),
            ("a-decoy-amount-after-a-leaf-end", b"<X>", b"</BALAMT><BALAMT>999.00</X>"),
            ("an-element-left-open-around-it", b"<X><YWRAP>", b"</X>"),
        ]
        for wrappers in ("BANKACCTFROM", "XWRAP", "XWRAP/YWRAP")
    ],
    pytest.param(b"<X>", b"</X>", "XWRAP", False, id="the-nesting-left-open"),
    pytest.param(b"<X>", b"</X>", "XWRAP/YWRAP", False, id="the-nesting-of-two-left-open"),
]


@pytest.mark.parametrize(
    ("ahead", "behind", "wrappers", "closed"), HELD_IN_AN_ELEMENT_OF_NO_PROFILE
)
def test_an_element_of_no_profile_holding_a_nesting_ends_only_at_its_own_closing_tag(
    ahead: bytes, behind: bytes, wrappers: str, *, closed: bool
) -> None:
    # The element of no profile ends at its own closing tag, past the limit as below it,
    # and what is left open in it ends with it: the amount in it is never the closing
    # balance's, and the balance's own amount after it is read.
    data = b.ofx(HELD)
    assert _differs(data, b"<BALAMT>", (ahead, behind), wrappers, closed=closed) == []


def test_two_statements_in_a_file_are_refused() -> None:
    other = b.Stmt(acctid="ACCT-0002")
    assert _refusal(b.ofx(BANK, other)).reason == _source().MULTIPLE
    assert _refusal(b.ofx(BANK, b.investment_statement())).reason == _source().MULTIPLE


def test_an_investment_statement_is_refused() -> None:
    assert _refusal(b.ofx(b.investment_statement())).reason == _source().INVESTMENT


def test_a_refusal_holds_no_value_from_the_file() -> None:
    memo = "SECRET-MEMO"
    reasons = [
        _refusal(b.ofx(b.Stmt(acctid="SECRET-ACCT", txns=[b.Txn(memo=memo)]), BANK)).reason,
        _refusal(
            b.ofx(b.Stmt(acctid="SECRET-ACCT", txns=[b.Txn(memo=memo)]), truncate=30)
        ).reason,
    ]
    assert all("SECRET" not in reason for reason in reasons)


def test_a_multi_statement_file_still_yields_every_statements_scan_data() -> None:
    first = b.Stmt(
        acctid="ACCT-0001",
        balance="10.00",
        end="20260131",
        txns=[b.Txn(correct_action="DELETE")],
    )
    second = b.Stmt(acctid="ACCT-0002", balance="20.00", end="20260228", start="20260201")
    refusal = _refusal(b.ofx(first, second))
    one, two = refusal.scanned
    assert (one.identity.acctid, one.markers) == ("ACCT-0001", True)
    assert [(c.amount, c.day) for c in one.closings] == [(1000, datetime.date(2026, 1, 31))]
    assert (two.identity.acctid, two.markers) == ("ACCT-0002", False)
    assert [(c.amount, c.day) for c in two.closings] == [(2000, datetime.date(2026, 2, 28))]


def test_a_truncated_file_still_yields_the_intact_records_and_the_closing_balance() -> None:
    lines = [b.Txn(fitid="1"), b.Txn(fitid="2", reversal_fitid="1"), b.Txn(fitid="3")]
    full = b.ofx(b.Stmt(balance="10.00", end="20260131", txns=lines)).decode()
    # cut inside the last record: the first two are intact, the balance is gone
    cut = full[: full.rindex("<FITID>3")].encode()
    scanned = _refusal(cut).scanned
    assert [(s.identity.acctid, s.markers, s.closings) for s in scanned] == [
        ("ACCT-0001", True, ())
    ]
    # cut after the balance, inside the closing tags: the balance is intact
    after = full[: full.index("</BANKMSGSRSV1>")].encode()
    kept = _refusal(after).scanned[0]
    assert kept.markers
    assert [c.amount for c in kept.closings] == [1000]


@pytest.mark.parametrize("cut", [1, 2])
def test_a_file_cut_inside_a_character_still_yields_what_came_before(cut: int) -> None:
    marked = b.Stmt(
        acctid="ACCT-0001",
        balance="10.00",
        end="20260131",
        txns=[b.Txn(fitid="1", reversal_fitid="0")],
    )
    accented = b.Stmt(
        acctid="ACCT-0002", txns=[b.Txn(fitid="2", memo="synthetic memo \u00e9 \u20ac")]
    )
    full = b.ofx(marked, accented)
    # The last character of the memo takes three bytes in UTF-8: cut after one or two.
    euro = full.index("\u20ac".encode())
    scanned = _refusal(full[: euro + cut]).scanned
    first = scanned[0]
    assert (first.identity.acctid, first.markers) == ("ACCT-0001", True)
    assert [(c.amount, c.day) for c in first.closings] == [(1000, datetime.date(2026, 1, 31))]
    assert [s.identity.acctid for s in scanned] == ["ACCT-0001", "ACCT-0002"]


def test_a_closing_balance_with_a_time_other_than_end_of_day_is_not_scanned() -> None:
    source = _source()
    midday = _read(b.ofx(b.Stmt(balance="1.00", asof="20260131120000")))
    assert source.scan(midday).closings == ()
    for asof in ("20260131", "20260131000000", "20260131235959"):
        scanned = source.scan(_read(b.ofx(b.Stmt(balance="1.00", asof=asof))))
        assert [c.amount for c in scanned.closings] == [100]
    assert source.scan(_read(b.ofx(b.Stmt(balance="1.005")))).closings == ()


# --- an element allowed once, repeated, refuses the file (never first-wins) ----------------

TRANLIST = "<BANKTRANLIST>\n<DTSTART>20260101</DTSTART>\n<DTEND>20260131</DTEND>\n"
RECORD = (
    "<STMTTRN>\n<TRNTYPE>OTHER</TRNTYPE>\n<DTPOSTED>20260105</DTPOSTED>\n"
    "<TRNAMT>-10.00</TRNAMT>\n<FITID>R-1</FITID>\n<NAME>SYNTHETIC SHOP</NAME>\n"
    "<MEMO>synthetic memo</MEMO>\n</STMTTRN>\n"
)
MARKED = RECORD.replace(
    "<FITID>R-1</FITID>", "<FITID>R-2</FITID><CORRECTACTION>DELETE</CORRECTACTION>"
)
LEDGER = "<LEDGERBAL>\n<BALAMT>{}</BALAMT>\n<DTASOF>20260131</DTASOF>\n</LEDGERBAL>\n"
ACCOUNT = (
    "<BANKACCTFROM>\n<BANKID>111000</BANKID>\n<ACCTID>{}</ACCTID>\n"
    "<ACCTTYPE>CHECKING</ACCTTYPE>\n</BANKACCTFROM>\n"
)


def _raw(statement: str) -> bytes:
    """A bank statement whose ``STMTRS`` content is written as given."""
    return b.ofx(
        "<BANKMSGSRSV1>\n<STMTTRNRS>\n<TRNUID>0</TRNUID>\n"
        f"<STMTRS>\n{statement}</STMTRS>\n</STMTTRNRS>\n</BANKMSGSRSV1>\n"
    )


def _well_formed(
    *,
    curdef: str = "<CURDEF>EUR</CURDEF>\n",
    account: str = ACCOUNT.format("ACCT-0001"),
    records: str = RECORD,
    after_list: str = "",
    ledger: str = LEDGER.format("100.00"),
) -> bytes:
    return _raw(f"{curdef}{account}{TRANLIST}{records}</BANKTRANLIST>\n{after_list}{ledger}")


def _in_record(extra: str) -> bytes:
    return _well_formed(records=RECORD.replace("</STMTTRN>", f"{extra}</STMTTRN>"))


def test_the_well_formed_base_of_the_shape_cases_is_read() -> None:
    statement = _read(_well_formed())
    assert [(x.fitid, x.amount) for x in statement.lines] == [("R-1", -1000)]
    assert statement.ledger_balance.amount == 10000


def test_a_closing_balance_without_balamt_dates_nothing() -> None:
    absent = _read(
        _well_formed(ledger="<LEDGERBAL>\n<DTASOF>20260101</DTASOF>\n</LEDGERBAL>\n")
    )
    assert (absent.ledger_balance.amount_state, absent.ledger_balance.day) == ("missing", None)
    assert absent.last_day == datetime.date(2026, 1, 31)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            _well_formed(
                after_list=TRANLIST + RECORD.replace("R-1", "R-9") + "</BANKTRANLIST>\n"
            ),
            id="second-banktranlist",
        ),
        pytest.param(
            _well_formed(ledger=LEDGER.format("999.00") + LEDGER.format("100.00")),
            id="second-ledgerbal",
        ),
        pytest.param(
            _well_formed(account=ACCOUNT.format("ACCT-0001") + ACCOUNT.format("ACCT-0002")),
            id="second-account-aggregate",
        ),
        pytest.param(
            _well_formed(curdef="<CURDEF>EUR</CURDEF>\n<CURDEF>USD</CURDEF>\n"),
            id="second-curdef",
        ),
        pytest.param(_in_record("<TRNAMT>-99.00</TRNAMT>\n"), id="second-trnamt"),
        pytest.param(_in_record("<DTPOSTED>20260106</DTPOSTED>\n"), id="second-dtposted"),
        pytest.param(_in_record("<FITID>R-7</FITID>\n"), id="second-fitid"),
        pytest.param(_in_record("<NAME>OTHER SHOP</NAME>\n"), id="second-name"),
        pytest.param(_in_record("<MEMO>other memo</MEMO>\n"), id="second-memo"),
        pytest.param(
            _in_record("<CURRENCY><CURRATE>1.0</CURRATE><CURSYM>USD</CURSYM></CURRENCY>\n" * 2),
            id="second-currency",
        ),
        pytest.param(
            _well_formed(after_list=RECORD.replace("R-1", "R-9")),
            id="record-directly-in-the-statement",
        ),
        pytest.param(
            _well_formed(
                records=RECORD
                + "<OTHERLIST>\n"
                + RECORD.replace("R-1", "R-9")
                + "</OTHERLIST>\n"
            ),
            id="record-in-another-aggregate",
        ),
        pytest.param(
            _well_formed().replace(
                b"</OFX>", RECORD.replace("R-1", "R-9").encode() + b"</OFX>"
            ),
            id="record-outside-the-statement",
        ),
    ],
)
def test_an_element_allowed_once_repeated_or_a_record_out_of_place_is_refused(
    data: bytes,
) -> None:
    assert _refusal(data).reason == _source().NOT_OFX


NESTED_LIST = TRANLIST + RECORD.replace("R-1", "R-9") + "</BANKTRANLIST>\n"


def _wrapped(inner: str) -> str:
    """``inner`` inside an aggregate the profile does not know."""
    return f"<XWRAP>\n{inner}</XWRAP>\n"


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_well_formed(records=RECORD + NESTED_LIST), id="list-in-the-list"),
        pytest.param(
            _well_formed(records=RECORD.replace("</STMTTRN>", NESTED_LIST + "</STMTTRN>")),
            id="list-in-a-record",
        ),
        pytest.param(_well_formed(after_list=_wrapped(NESTED_LIST)), id="list-in-an-aggregate"),
        pytest.param(
            _well_formed(after_list=_wrapped(LEDGER.format("999.00")), ledger=""),
            id="balance-in-an-aggregate",
        ),
        pytest.param(
            _well_formed(records=RECORD + LEDGER.format("999.00")), id="balance-in-the-list"
        ),
        pytest.param(
            _well_formed(account=_wrapped(ACCOUNT.format("ACCT-0001"))),
            id="account-in-an-aggregate",
        ),
        pytest.param(
            _well_formed(account="<CCACCTFROM>\n<ACCTID>CARD-0001</ACCTID>\n</CCACCTFROM>\n"),
            id="card-account-in-a-bank-statement",
        ),
        pytest.param(
            _well_formed(curdef=_wrapped("<CURDEF>EUR</CURDEF>\n")), id="curdef-in-an-aggregate"
        ),
        pytest.param(
            _well_formed(records=_wrapped("<DTEND>20260228</DTEND>\n") + RECORD),
            id="period-end-in-an-aggregate",
        ),
        pytest.param(
            _in_record(_wrapped("<CORRECTACTION>DELETE</CORRECTACTION>\n")),
            id="marker-in-an-aggregate-in-a-record",
        ),
        pytest.param(
            _well_formed(records=RECORD + "<REVERSALFITID>R-1</REVERSALFITID>\n"),
            id="marker-outside-a-record",
        ),
        pytest.param(_in_record(_wrapped("<TRNAMT>-99.00</TRNAMT>\n")), id="amount-nested"),
        pytest.param(
            _in_record(
                _wrapped("<CURRENCY><CURRATE>1.0</CURRATE><CURSYM>USD</CURSYM></CURRENCY>")
            ),
            id="currency-nested",
        ),
        pytest.param(
            _well_formed(after_list="<FI>\n<ORG>OTHER ORG</ORG>\n</FI>\n"),
            id="fi-in-the-statement",
        ),
    ],
)
def test_an_element_read_anywhere_but_in_its_profile_parent_is_refused(data: bytes) -> None:
    assert _refusal(data).reason == _source().NOT_OFX


# A CURRENCY that names no currency: never read as CURDEF, the file is refused.
NAMELESS_CURRENCIES = [
    pytest.param("<CURRENCY><CURRATE>0.92</CURRATE></CURRENCY>", id="no-cursym"),
    pytest.param("<CURRENCY><CURRATE>0.92</CURRENCY>", id="no-cursym-unclosed-leaf"),
    pytest.param("<CURRENCY><CURRATE>0.92</CURRATE><CURSYM></CURSYM></CURRENCY>", id="empty"),
    pytest.param("<CURRENCY><CURSYM /></CURRENCY>", id="self-closed-cursym"),
    pytest.param("<CURRENCY><CURSYM>   </CURSYM></CURRENCY>", id="blank-cursym"),
    pytest.param("<CURRENCY></CURRENCY>", id="empty-aggregate"),
    pytest.param("<CURRENCY />", id="self-closed"),
    pytest.param("<CURRENCY>USD</CURRENCY>", id="a-leaf-with-text"),
]


@pytest.mark.parametrize("currency", NAMELESS_CURRENCIES)
def test_a_currency_that_names_none_is_refused_and_never_read_as_curdef(currency: str) -> None:
    in_record = _in_record(currency + "\n")
    in_balance = _well_formed(
        ledger=LEDGER.format("100.00").replace("</LEDGERBAL>", currency + "\n</LEDGERBAL>")
    )
    in_bal = _well_formed(
        after_list="<BALLIST>\n<BAL>\n<NAME>OTHER</NAME>\n<DESC>other</DESC>\n"
        "<BALTYPE>DOLLAR</BALTYPE>\n<VALUE>1.00</VALUE>\n"
        f"{currency}\n</BAL>\n</BALLIST>\n"
    )
    for data in (in_record, in_balance, in_bal):
        assert _refusal(data).reason == _source().NOT_OFX
    # A closing balance whose currency names none is no closing balance for the scan.
    (only,) = _refusal(in_balance).scanned
    assert only.closings == ()


def test_a_currency_that_names_one_is_read() -> None:
    named = "<CURRENCY><CURRATE>0.92</CURRATE><CURSYM>USD</CURSYM></CURRENCY>\n"
    assert [x.currency for x in _read(_in_record(named)).lines] == ["USD"]
    ledger = LEDGER.format("100.00").replace("</LEDGERBAL>", named + "</LEDGERBAL>")
    statement = _read(_well_formed(ledger=ledger))
    assert statement.ledger_balance.currency == "USD"
    assert [c.currency for c in _source().scan(statement).closings] == ["USD"]


# An aggregate of the profile written as a leaf, or as an empty element: it does not
# parse, never "no closing balance", "no account" or "no record".
@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_well_formed(ledger="<LEDGERBAL>100.00</LEDGERBAL>\n"), id="ledgerbal"),
        pytest.param(_well_formed(ledger="<LEDGERBAL>100.00\n"), id="ledgerbal-unclosed"),
        pytest.param(_well_formed(ledger="<LEDGERBAL />\n"), id="ledgerbal-self-closed"),
        pytest.param(_well_formed(after_list="<AVAILBAL>100.00</AVAILBAL>\n"), id="availbal"),
        pytest.param(
            _well_formed(account="<BANKACCTFROM>ACCT-0001</BANKACCTFROM>\n"), id="bankacctfrom"
        ),
        pytest.param(
            _raw(
                "<CURDEF>EUR</CURDEF>\n"
                + ACCOUNT.format("ACCT-0001")
                + "<BANKTRANLIST>20260131</BANKTRANLIST>\n"
                + LEDGER.format("100.00")
            ),
            id="banktranlist",
        ),
        pytest.param(_well_formed(records=RECORD + "<STMTTRN>R-9</STMTTRN>\n"), id="stmttrn"),
        pytest.param(_well_formed(records=RECORD + "<STMTTRN />\n"), id="stmttrn-self-closed"),
        pytest.param(_well_formed(after_list="<BALLIST>1.00</BALLIST>\n"), id="ballist"),
        pytest.param(
            b.ofx(BANK).replace(b"<STMTRS>", b"<STMTRS>junk", 1), id="text-in-the-statement"
        ),
    ],
)
def test_an_aggregate_written_as_a_leaf_or_empty_element_is_refused(data: bytes) -> None:
    assert _refusal(data).reason == _source().NOT_OFX


INNER = (
    "<STMTRS>\n<CURDEF>EUR</CURDEF>\n"
    + ACCOUNT.format("ACCT-0002")
    + TRANLIST
    + MARKED
    + "</BANKTRANLIST>\n"
    + LEDGER.format("7.00")
    + "</STMTRS>\n"
)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_well_formed(after_list=_wrapped(INNER)), id="statement-in-an-aggregate"),
        pytest.param(_well_formed(after_list=INNER), id="statement-in-the-statement"),
        pytest.param(
            _well_formed(records=RECORD.replace("</STMTTRN>", INNER + "</STMTTRN>")),
            id="statement-in-a-record",
        ),
        pytest.param(
            _well_formed(after_list=b.investment_statement()), id="investment-in-the-statement"
        ),
    ],
)
def test_a_statement_nested_in_a_statement_is_a_second_statement(data: bytes) -> None:
    assert _refusal(data).reason == _source().MULTIPLE


def test_a_nested_statement_is_scanned_on_its_own() -> None:
    scanned = _refusal(_well_formed(after_list=_wrapped(INNER))).scanned
    assert [(s.identity.acctid, s.markers) for s in scanned] == [
        ("ACCT-0001", False),
        ("ACCT-0002", True),
    ]
    assert [[c.amount for c in s.closings] for s in scanned] == [[10000], [700]]


def test_a_refused_misshapen_file_still_yields_every_records_marker_and_every_balance() -> None:
    second_list = TRANLIST + MARKED + "</BANKTRANLIST>\n"
    scanned = _refusal(_well_formed(after_list=second_list)).scanned
    assert [(s.identity.acctid, s.markers) for s in scanned] == [("ACCT-0001", True)]
    loose = _refusal(_well_formed(after_list=MARKED)).scanned
    assert [s.markers for s in loose] == [True]
    two = _well_formed(ledger=LEDGER.format("999.00") + LEDGER.format("100.00"))
    (only,) = _refusal(two).scanned
    assert sorted(c.amount for c in only.closings) == [10000, 99900]
    # nested, not repeated: still seen
    nested = TRANLIST + MARKED + "</BANKTRANLIST>\n"
    for data in (
        _well_formed(records=RECORD + nested),
        _well_formed(after_list=_wrapped(nested)),
        _in_record(_wrapped("<CORRECTFITID>R-0</CORRECTFITID>\n")),
    ):
        assert [(s.identity.acctid, s.markers) for s in _refusal(data).scanned] == [
            ("ACCT-0001", True)
        ]
    hidden = _well_formed(after_list=_wrapped(LEDGER.format("999.00")))
    (only,) = _refusal(hidden).scanned
    assert sorted(c.amount for c in only.closings) == [10000, 99900]


# --- tag names are upper case: another case refuses the file, and is still scanned -------


def _lower(text: str, *tags: str) -> str:
    for tag in tags:
        text = text.replace(f"<{tag}>", f"<{tag.lower()}>").replace(
            f"</{tag}>", f"</{tag.lower()}>"
        )
    return text


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_well_formed(records=RECORD + _lower(MARKED, "STMTTRN")), id="stmttrn"),
        pytest.param(
            _well_formed(records=RECORD.replace("STMTTRN>", "StmtTrn>")), id="mixed-case"
        ),
        pytest.param(_in_record("<correctfitid>R-0</correctfitid>\n"), id="correctfitid"),
        pytest.param(_in_record("<reversalfitid>R-0\n"), id="reversalfitid-unclosed"),
        pytest.param(
            _well_formed(after_list=_lower(LEDGER.format("9.00"), "LEDGERBAL")), id="ledgerbal"
        ),
        pytest.param(
            _well_formed(records=RECORD.replace("</TRNAMT>", "</trnamt>")), id="a-closing-tag"
        ),
        pytest.param(
            _well_formed(records=RECORD.replace("</STMTTRN>", "</stmttrn>")),
            id="a-closing-aggregate-tag",
        ),
    ],
)
def test_a_tag_name_not_in_upper_case_is_refused(data: bytes) -> None:
    assert _refusal(data).reason == _source().NOT_OFX


def test_a_lower_case_marker_or_balance_is_still_scanned() -> None:
    marker = _refusal(_in_record("<correctaction>DELETE</correctaction>\n")).scanned
    assert [s.markers for s in marker] == [True]
    record = _refusal(_well_formed(records=RECORD + _lower(MARKED, "STMTTRN"))).scanned
    assert [s.markers for s in record] == [True]
    balance = _lower(LEDGER.format("100.00"), "LEDGERBAL", "BALAMT", "DTASOF")
    (only,) = _refusal(_well_formed(ledger=balance)).scanned
    assert [c.amount for c in only.closings] == [10000]


# --- the scan reads on past a syntax error (0005 section 5, "One statement per file") ----

# Each a syntax error written before a record that is itself well formed: the file does
# not parse, and the record and the closing balance after it are still scanned.
SYNTAX_ERRORS = [
    pytest.param(RECORD + "x\n" + MARKED, id="stray-text-before-the-record"),
    pytest.param(RECORD + "</FOO>\n" + MARKED, id="stray-closing-tag-before-the-record"),
    pytest.param(
        RECORD.replace("<NAME>", "x\n<NAME>") + MARKED, id="stray-text-in-an-earlier-record"
    ),
    pytest.param(RECORD + "<!-- a comment -->\n" + MARKED, id="comment-before-the-record"),
    pytest.param(
        RECORD + "</STMTRS>\n" + MARKED, id="closing-tag-of-the-open-statement-in-the-list"
    ),
    pytest.param(
        RECORD.replace("</STMTTRN>", "</BANKTRANLIST></STMTTRN>") + MARKED,
        id="closing-tag-of-the-open-list-in-a-record",
    ),
    pytest.param("x\n" + MARKED + "</NOTOPEN>\n", id="errors-before-and-after"),
    # An empty element of no profile, left unclosed in the record: read as an aggregate
    # (nothing follows it), it ends with the record, which is still intact.
    pytest.param(
        RECORD + MARKED.replace("</STMTTRN>", "<XEMPTY>\n</STMTTRN>"),
        id="empty-element-of-no-profile-left-open-in-the-record",
    ),
]


@pytest.mark.parametrize("records", SYNTAX_ERRORS)
def test_the_scan_reads_on_past_a_syntax_error(records: str) -> None:
    refused = _refusal(_well_formed(records=records, ledger=LEDGER.format("100.00")))
    assert refused.reason == _source().NOT_OFX
    (only,) = refused.scanned
    assert (only.identity.acctid, only.markers) == ("ACCT-0001", True)
    assert [(c.amount, c.day) for c in only.closings] == [(10000, datetime.date(2026, 1, 31))]


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(b"\xff", id="a-stray-byte"),
        pytest.param(b"\xc3", id="a-two-byte-character-cut-short"),
        pytest.param(b"\xe2\x82", id="a-three-byte-character-cut-short"),
        pytest.param(b"\xed\xa0\x80", id="a-surrogate"),
        pytest.param(b"\xc0\xaf", id="an-overlong-form"),
    ],
)
@pytest.mark.parametrize(
    "where",
    [
        pytest.param(lambda bad: RECORD + bad + MARKED, id="between-records"),
        pytest.param(
            lambda bad: RECORD.replace("synthetic memo", f"synthetic {bad} memo") + MARKED,
            id="in-an-earlier-memo",
        ),
    ],
)
def test_a_byte_that_is_not_utf8_does_not_end_the_scan(
    bad: bytes, where: Callable[[str], str]
) -> None:
    # The file does not parse, and what follows the bad byte is scanned as what precedes
    # it: the marked record and the closing balance after it are read.
    data = _well_formed(records=where("@BAD@"), ledger=LEDGER.format("100.00"))
    refused = _refusal(data.replace(b"@BAD@", bad))
    assert refused.reason == _source().NOT_OFX
    (only,) = refused.scanned
    assert (only.identity.acctid, only.markers) == ("ACCT-0001", True)
    assert [(c.amount, c.day) for c in only.closings] == [(10000, datetime.date(2026, 1, 31))]


# Markup that is no tag of the grammar, each written in a record's memo.
NO_TAGS = [
    pytest.param("<B x>", id="text-after-the-name"),
    pytest.param('<B id="1">', id="an-attribute"),
    pytest.param("<B", id="no-closing-bracket"),
    pytest.param("<B/x>", id="a-slash-then-text"),
    pytest.param("</B x>", id="a-closing-tag-with-text-after-the-name"),
    pytest.param("<!B>", id="a-declaration"),
    pytest.param("<![CDATA[x]]>", id="a-cdata-section"),
    pytest.param("<?B?>", id="a-processing-instruction"),
    pytest.param("</ >", id="a-closing-slash-without-a-name"),
    pytest.param("</>", id="an-empty-closing-tag"),
]


@pytest.mark.parametrize("text", NO_TAGS)
def test_markup_that_is_no_tag_is_a_syntax_error_never_text(text: str) -> None:
    # A converter of the profile writes `<` in text as `&lt;` (0005 section 4.6 rule 1).
    data = _well_formed(records=RECORD.replace("synthetic memo", f"synthetic {text} memo"))
    refused = _refusal(data)
    assert refused.reason == _source().NOT_OFX
    (only,) = refused.scanned  # read past: the record and the balance are still intact
    assert (only.identity.acctid, only.markers) == ("ACCT-0001", False)
    assert [c.amount for c in only.closings] == [10000]


def test_a_record_in_markup_that_is_no_tag_is_never_swallowed_by_an_unclosed_name() -> None:
    # OFX 1.x SGML: an unclosed NAME, then a second record (-500.00) in malformed tags, then
    # the first record's own end. Read as text, the NAME would hold the second record.
    hidden = RECORD.replace(
        "<NAME>SYNTHETIC SHOP</NAME>",
        "<NAME>SYNTHETIC SHOP\n</STMTTRN x>\n<STMTTRN x>\n<TRNTYPE x>DEBIT\n"
        "<DTPOSTED x>20260106\n<TRNAMT x>-500.00\n<FITID x>2\n",
    )
    assert _refusal(_well_formed(records=hidden)).reason == _source().NOT_OFX


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("<CORRECTACTION x>DELETE", id="text-after-the-name"),
        pytest.param('<CORRECTFITID id="R-0">', id="an-attribute"),
        pytest.param("<REVERSALFITID", id="no-closing-bracket"),
        pytest.param("<correctaction x>DELETE", id="in-lower-case"),
    ],
)
def test_a_correction_marker_in_markup_that_is_no_tag_still_marks_its_record(text: str) -> None:
    data = _well_formed(records=RECORD.replace("synthetic memo", f"synthetic {text} memo"))
    refused = _refusal(data)
    assert refused.reason == _source().NOT_OFX
    assert [(s.identity.acctid, s.markers) for s in refused.scanned] == [("ACCT-0001", True)]


def test_markup_that_is_no_tag_opens_nothing_so_its_record_stays_intact() -> None:
    # Read as the record it names, `<STMTTRN y>` would open a second record in the first,
    # which the first's own end would then close: the first, marked, would never end, and
    # its marker would be lost to the scan. Read past, it opens nothing.
    marked = MARKED.replace("synthetic memo", "synthetic <STMTTRN y> memo")
    refused = _refusal(_well_formed(records=RECORD + marked))
    assert refused.reason == _source().NOT_OFX
    assert [(s.identity.acctid, s.markers) for s in refused.scanned] == [("ACCT-0001", True)]


def test_markup_that_is_no_tag_makes_no_element_one_that_holds_what_follows() -> None:
    # An element of no profile followed by text is a leaf; followed by markup that is no
    # tag, it is one too, so the amount and date after it are still the closing balance's.
    ledger = (
        "<LEDGERBAL>\n<XFOO><B x>\n<BALAMT>100.00</BALAMT>\n<DTASOF>20260131</DTASOF>\n"
        "</LEDGERBAL>\n"
    )
    refused = _refusal(_well_formed(ledger=ledger))
    assert refused.reason == _source().NOT_OFX
    (only,) = refused.scanned
    assert [(c.amount, c.day) for c in only.closings] == [(10000, datetime.date(2026, 1, 31))]


def _slashed(data: bytes, tag: str, nth: int = 1, slash: str = "/") -> bytes:
    """``data`` with the ``nth`` closing tag of ``tag`` written with the ``/`` of an empty
    element (``</TAG/>``)."""
    end = f"</{tag}>".encode()
    at = -1
    for _ in range(nth):
        at = data.index(end, at + 1)
    return data[:at] + f"</{tag}{slash}>".encode() + data[at + len(end) :]


# Elements of every level, leaves and aggregates, whose first closing tag `_slashed` writes
# with the slash of an empty element.
SLASHED_TAGS = (
    "NAME", "MEMO", "TRNAMT", "FITID", "DTPOSTED", "DTSTART", "DTEND", "ACCTID", "CURDEF",
    "BALAMT", "DTASOF", "BANKACCTFROM", "BANKTRANLIST", "LEDGERBAL", "STMTRS", "STMTTRNRS",
    "BANKMSGSRSV1", "ORG", "FI", "SONRS", "OFX",
)  # fmt: skip
# Closing tags written with the `/` of an empty element, which only a start tag may have:
# each in a statement whose second record (MARKED) carries a correction marker.
SLASHED_ENDS = [
    *[pytest.param(tag, 1, "/", id=tag.lower()) for tag in SLASHED_TAGS],
    pytest.param("STMTTRN", 1, "/", id="an-earlier-record"),
    pytest.param("STMTTRN", 2, "/", id="the-marked-record"),
    pytest.param("NAME", 1, " /", id="a-space-before-the-slash"),
    pytest.param("STMTTRN", 2, "\n/", id="a-line-break-before-the-slash"),
]


@pytest.mark.parametrize(("tag", "nth", "slash"), SLASHED_ENDS)
def test_a_closing_tag_with_the_slash_of_an_empty_element_is_refused(
    tag: str, nth: int, slash: str
) -> None:
    # It refuses the file, never admitted as the closing tag it names; but it is still
    # read as one, so the scan sees what it ends: the marked record and the closing
    # balance stay intact, wherever the slash is.
    data = _slashed(_well_formed(records=RECORD + MARKED), tag, nth, slash)
    refused = _refusal(data)
    assert refused.reason == _source().NOT_OFX
    (only,) = refused.scanned
    assert (only.identity.acctid, only.markers) == ("ACCT-0001", True)
    assert [(c.amount, c.day) for c in only.closings] == [(10000, datetime.date(2026, 1, 31))]


def test_a_closing_tag_with_white_space_before_its_bracket_is_a_tag() -> None:
    # `</NAME >` is a closing tag of the grammar (white space after the name); only the
    # slash of an empty element makes one a syntax error.
    spaced = RECORD.replace("</NAME>", "</NAME >").replace("</STMTTRN>", "</STMTTRN\r\n>")
    (line,) = _read(_well_formed(records=spaced)).lines
    assert line.name == "SYNTHETIC SHOP"


def test_a_less_than_sign_that_begins_no_markup_is_text() -> None:
    # Only a letter, `/`, `!` or `?` after `<` makes markup: the rest is kept byte for byte.
    memo = "1 < 2 <3 <= 4 <- 5 <"
    statement = _read(_well_formed(records=RECORD.replace("synthetic memo", memo)))
    assert [line.memo for line in statement.lines] == [memo]


def test_a_closing_balance_after_a_syntax_error_is_still_scanned() -> None:
    for error in ("x\n", "</FOO>\n", "<!-- a comment -->\n", "</STMTTRN>\n"):
        refused = _refusal(_well_formed(after_list=error, ledger=LEDGER.format("999.00")))
        assert refused.reason == _source().NOT_OFX
        (only,) = refused.scanned
        assert [c.amount for c in only.closings] == [99900], error
        assert only.markers is False


def test_what_a_comment_holds_is_not_read_and_a_comment_that_does_not_end_hides_the_rest() -> (
    None
):
    commented = _refusal(_well_formed(records=RECORD + f"<!-- {MARKED} -->\n"))
    assert commented.reason == _source().NOT_OFX
    assert [(s.identity.acctid, s.markers) for s in commented.scanned] == [("ACCT-0001", False)]
    endless = _refusal(_well_formed(records=RECORD + "<!-- no end\n" + MARKED))
    assert endless.reason == _source().NOT_OFX
    assert [s.markers for s in endless.scanned] == [False]
    # A record that is not itself well formed (an aggregate of the profile left open in
    # it) is not intact: its closing tag does not end it.
    unended = MARKED.replace("</STMTTRN>", "<CURRENCY><CURSYM>EUR</CURSYM></STMTTRN>")
    assert [s.markers for s in _refusal(_well_formed(records=unended)).scanned] == [False]


# --- a card's issuer is the sign-on's ----------------------------------------------------


def test_a_card_issuer_is_read_from_the_sign_on_only() -> None:
    card = b.Stmt(kind="card", acctid="CARD-0001", balance="-1.00")
    inside = b.statement(card).replace(
        "<CCACCTFROM>", "<FI>\n<ORG>INNER ORG</ORG>\n<FID>1</FID>\n</FI>\n<CCACCTFROM>"
    )
    # An FI inside the statement is out of its place: the file is refused, whatever the
    # sign-on says, and the scan names the sign-on's issuer (here: none).
    refused = _refusal(b.ofx(inside, org=None, fid=None))
    assert refused.reason == _source().NOT_OFX
    assert [(s.identity.org, s.identity.fid) for s in refused.scanned] == [(None, None)]
    # An FI ahead of the sign-on is not the sign-on's either.
    early = b.ofx(card, org="EXAMPLE CARD", fid="9001").replace(
        b"<OFX>\n", b"<OFX>\n<XWRAP>\n<FI>\n<ORG>INNER ORG</ORG>\n</FI>\n</XWRAP>\n"
    )
    refused = _refusal(early)
    assert [(s.identity.org, s.identity.fid) for s in refused.scanned] == [
        ("EXAMPLE CARD", "9001")
    ]


# A body is an element at the top level of the file: its cards take the issuer of its own
# sign-on, whatever the bodies before or after it say.

A = ("CARD-0001", "ISSUER A", "1111")  # an account and an issuer: its ORG and FID
B = ("CARD-0001", "ISSUER B", "2222")


def _body(
    issuer: tuple[str | None, str | None, str | None], *, header: str = b.HEADER
) -> bytes:
    """A file of a card statement (``issuer``'s account), under ``issuer``'s sign-on, and
    with no header for ``header=""``: a body to write in another."""
    acctid, org, fid = issuer
    return b.ofx(b.Stmt(kind="card", acctid=acctid), org=org, fid=fid, header=header)


def _issuers(data: bytes) -> list[tuple[str | None, str | None, str | None]]:
    """The cards the scan of the refused file ``data`` names: each one's account and
    issuer, in the order found."""
    return [
        (s.identity.acctid, s.identity.org, s.identity.fid)
        for s in _refusal(data).scanned
        if s.identity is not None and s.identity.kind == "card"
    ]


def test_each_body_reads_its_cards_under_its_own_sign_on() -> None:
    assert _issuers(_body(A) + _body(B)) == [A, B]
    # A body with no FI on its sign-on's path gives its cards none, never another's.
    unsigned = ("CARD-0001", None, None)
    assert _issuers(_body(unsigned) + _body(B)) == [unsigned, B]
    assert _issuers(_body(A) + _body(unsigned)) == [A, unsigned]
    # A card read again under an issuer it was read under is the same entry.
    assert _issuers(_body(A) + _body(B) + _body(A)) == [A, B]


def test_an_ofx_below_the_top_level_is_no_body() -> None:
    inner = _body(("CARD-0002", "ISSUER B", "2222"), header="")
    nested = _body(A).replace(b"</OFX>", inner + b"</OFX>")
    assert _issuers(nested) == [A, ("CARD-0002", "ISSUER A", "1111")]
    # Nor in an element at the top level that is no OFX, even once that element is let go
    # of past the depth limit (statements nested in it, levels the scan reads, make it the
    # innermost level it reads nothing of), and the OFX opens in no level kept but the
    # root: it is still in that element, which has no sign-on.
    statements = b"<STMTRS>" * 40 + b"</STMTRS>" * 40
    hidden = b.HEADER.encode() + b"<X>" + statements + inner + b"</X>"
    assert _issuers(hidden) == [("CARD-0002", None, None)]


def test_a_later_body_reads_its_issuer_where_its_sign_on_is_let_go_of() -> None:
    # The scan reads the levels of the first body's sign-on, so that they are let go of
    # past the depth limit only after what it reads nothing of. A later body's are levels
    # it reads nothing of: statements nested past the depth limit in its FI let go of the
    # FI first, and the ORG and FID after them are its issuer all the same.
    statements = b"<STMTRS>" * 38 + b"</STMTRS>" * 38
    later = _body(B, header="").replace(b"<FI>\n", b"<FI>\n" + statements)
    assert _issuers(_body(A) + later) == [A, B]


# --- a large file of junk costs a few times its size, not a tree of it -------------------

_SIZE = 1_000_000


def _junk_body(junk: bytes, header: str = b.HEADER) -> bytes:
    """A header, then ``junk`` repeated in ``<OFX>``, to about ``_SIZE`` bytes."""
    return header.encode() + b"<OFX>" + junk * (_SIZE // len(junk)) + b"</OFX>"


def _junk_header(row: str, *, required: bool = True) -> bytes:
    """A header of ``row`` repeated to about ``_SIZE`` bytes, after the required rows or
    without them, and an empty body."""
    head = b.HEADER if required else ""
    rows = row * max(1, _SIZE // len(row))
    return (head + rows + "\n").encode() + b"<OFX></OFX>"


def _distinct(template: bytes, count: int, head: bytes = b"<OFX>") -> bytes:
    """A header, then ``template`` written ``count`` times, each with its own number."""
    return b.HEADER.encode() + head + b"".join(template % i for i in range(count))


JUNK_FILES = [
    pytest.param(lambda: _junk_body(b"<A></A>"), id="flat-closed-pairs"),
    pytest.param(lambda: _junk_body(b"<A>x"), id="flat-unclosed-leaves"),
    pytest.param(lambda: _junk_body(b"<A><B></B></A>"), id="nested-pairs"),
    pytest.param(lambda: _junk_body(b"<NAME>x"), id="known-leaves-out-of-place"),
    pytest.param(lambda: _junk_body(b"<CORRECTFITID>x"), id="markers-out-of-place"),
    pytest.param(lambda: _junk_body(b"<correctfitid>x"), id="lower-case-markers-out-of-place"),
    # A long header: rows are checked one at a time, none is kept.
    pytest.param(lambda: _junk_header("X:Y\n"), id="header-many-rows"),
    pytest.param(lambda: _junk_header("X:" + "Y" * _SIZE), id="header-one-long-row"),
    pytest.param(lambda: _junk_header("X:Y\n", required=False), id="header-no-required-row"),
    pytest.param(lambda: _junk_header("\n"), id="header-blank-rows"),
    pytest.param(lambda: _junk_header(":\n"), id="header-rows-of-a-colon"),
    # A refused header: the body behind it is still read, for the scan, in the same bound.
    pytest.param(
        lambda: _junk_body(b"<A></A>", b.HEADER.replace("VERSION:102", "VERSION:103")),
        id="refused-header-then-junk",
    ),
    pytest.param(
        lambda: _junk_body(b"<STMTTRN><CORRECTFITID>x</STMTTRN>", "A STRAY ROW\n"),
        id="stray-header-row-then-marked-records",
    ),
    # Structures of the profile out of their place: nothing of them is kept.
    pytest.param(lambda: _junk_body(b"<STMTTRN></STMTTRN>"), id="empty-records"),
    pytest.param(lambda: _junk_body(b"<STMTTRN/>"), id="self-closed-records"),
    pytest.param(
        lambda: _junk_body(b"<STMTTRN><CORRECTFITID>x</STMTTRN>"), id="marked-records"
    ),
    pytest.param(lambda: _junk_body(b"<FI></FI>"), id="empty-fi"),
    pytest.param(lambda: _junk_body(b"<FI><ORG>x</ORG></FI>"), id="fi-with-an-org"),
    pytest.param(lambda: _junk_body(b"<BAL/>"), id="self-closed-bal"),
    pytest.param(lambda: _junk_body(b"<CURRENCY/>"), id="self-closed-currency"),
    pytest.param(
        lambda: _junk_body(b"<LEDGERBAL><BALAMT>1<DTASOF>20260101</LEDGERBAL>"),
        id="closing-balances-outside-a-statement",
    ),
    pytest.param(lambda: _junk_body(b"<STMTRS></STMTRS>"), id="empty-statements"),
    pytest.param(lambda: _junk_body(b"<STMTRS/>"), id="self-closed-statements"),
    pytest.param(
        lambda: _junk_body(b"<STMTRS><BANKACCTFROM><ACCTID>1</BANKACCTFROM></STMTRS>"),
        id="statements-of-one-account",
    ),
    pytest.param(lambda: _junk_body(b"<INVSTMTRS/>"), id="investment-statements"),
    # What the scan keeps: one entry per distinct account or closing balance.
    pytest.param(
        lambda: _distinct(b"<STMTRS><BANKACCTFROM><ACCTID>%d</BANKACCTFROM></STMTRS>", 18_000),
        id="statements-of-distinct-accounts",
    ),
    pytest.param(
        lambda: _distinct(b"<BANKACCTFROM><ACCTID>%d</BANKACCTFROM>", 25_000, b"<OFX><STMTRS>"),
        id="distinct-accounts-in-one-statement",
    ),
    pytest.param(
        lambda: _distinct(
            b"<LEDGERBAL><BALAMT>%d<DTASOF>20260101</LEDGERBAL>", 20_000, b"<OFX><STMTRS>"
        ),
        id="distinct-closing-balances-in-one-statement",
    ),
    pytest.param(lambda: _junk_body(b"<!-- x -->"), id="comments"),
    pytest.param(lambda: _junk_body(b"<!--"), id="comments-that-do-not-end"),
    # Markup that is no tag: read past, nothing of it kept.
    pytest.param(lambda: _junk_body(b"<A x>"), id="tags-with-text-after-the-name"),
    pytest.param(lambda: _junk_body(b"<A"), id="tags-without-an-end"),
    pytest.param(lambda: _junk_body(b"<!A>"), id="declarations"),
    pytest.param(lambda: _junk_body(b"<X>y<A x>"), id="leaves-cut-short-by-markup"),
    pytest.param(
        lambda: _junk_body(b"<STMTTRN><CORRECTFITID x></STMTTRN>"),
        id="records-marked-in-markup-that-is-no-tag",
    ),
    # Closing tags with the slash of an empty element: syntax errors, read as closing tags.
    pytest.param(lambda: _junk_body(b"<A></A/>"), id="closing-tags-with-a-slash"),
    pytest.param(
        lambda: _junk_body(b"<STMTTRN><CORRECTFITID>x</STMTTRN/>"),
        id="marked-records-ended-with-a-slash",
    ),
    # Nesting past the depth limit: no more levels are kept open, however deep it goes.
    pytest.param(lambda: _junk_body(b"<A>"), id="nesting-without-end"),
    pytest.param(lambda: _junk_body(b"<STMTTRN>"), id="records-nested-without-end"),
    pytest.param(lambda: _junk_body(b"<STMTRS>"), id="statements-nested-without-end"),
    pytest.param(lambda: _junk_body(b"<LEDGERBAL>"), id="balances-nested-without-end"),
    pytest.param(
        lambda: _junk_body(b"<STMTTRN><LEDGERBAL><BANKACCTFROM><STMTRS>"),
        id="records-balances-accounts-and-statements-nested-without-end",
    ),
    # Statements nested in one another end from the innermost out: each shares the entry
    # of the one next to it that ended first.
    pytest.param(
        lambda: _junk_body(b"<STMTRS>" * 37 + b"</STMTRS>" * 37),
        id="statements-nested-in-one-another-and-closed",
    ),
    pytest.param(
        lambda: _junk_body(
            b"<A>" * DEEP + b"<STMTTRN><CORRECTFITID>x</STMTTRN>" + b"</A>" * DEEP
        ),
        id="marked-records-past-the-depth-limit",
    ),
    # Past the limit, every element still open is remembered in a few bytes, to be found
    # by its closing tag: of a name each, and with closing tags of none of them.
    pytest.param(
        lambda: _distinct(b"<A%d>", _SIZE // 8), id="distinct-names-nested-without-end"
    ),
    pytest.param(
        lambda: _junk_body(b"<A><B></C>"), id="nesting-without-end-and-stray-closing-tags"
    ),
    # Bytes that are not UTF-8: each read as U+FFFD, two bytes a character in memory.
    pytest.param(lambda: _junk_body(b"\xff"), id="bytes-that-are-not-utf8"),
    pytest.param(lambda: _junk_body(b"<A>\xff</A>"), id="leaves-of-bytes-that-are-not-utf8"),
    pytest.param(
        lambda: _junk_body(b"<A></A>") + b"\xff", id="a-byte-that-is-not-utf8-at-the-end"
    ),
]


@pytest.mark.parametrize("build", JUNK_FILES)
def test_a_large_junk_file_is_refused_in_memory_proportional_to_its_size(
    build: Callable[[], bytes],
) -> None:
    source = _source()
    data = build()
    tracemalloc.start()
    try:
        with pytest.raises(source.Refused):
            source.read_statements(data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * len(data), f"peak {peak / len(data):.1f} times the file's size"


class _Counted:
    """A pattern whose matches are counted."""

    def __init__(self, pattern: Any) -> None:
        self.pattern = pattern
        self.calls = 0

    def match(self, *args: Any) -> Any:
        self.calls += 1
        return self.pattern.match(*args)


# Elements of no profile nested past the limit, of one name, of two in turn, of many in
# turn or of a name each; then closing tags of none of them, of theirs, or none.
MANY_OPEN = [
    pytest.param(1, b"</Z>", id="one-name-then-stray-closing-tags"),
    pytest.param(2, b"</Z>", id="two-names-then-stray-closing-tags"),
    pytest.param(10_000, b"</Z%d>", id="many-names-then-stray-closing-tags"),
    pytest.param(10_000, b"</N%d>", id="many-names-then-their-closing-tags"),
    pytest.param(_SIZE, b"", id="a-name-each"),
]


@pytest.mark.parametrize(("names", "closing"), MANY_OPEN)
def test_a_closing_tag_finds_what_it_ends_in_a_few_steps_however_many_are_open(
    monkeypatch: pytest.MonkeyPatch, names: int, closing: bytes
) -> None:
    # An element of no profile is found by its name, read again where it stands (`_NAME`):
    # a few times a tag, whatever is open, so that a hostile file of 1 MB costs time in
    # proportion to its size.
    source = _source()
    counted = _Counted(source._NAME)
    monkeypatch.setattr(source, "_NAME", counted)
    count = _SIZE // 16
    opened = b"".join(b"<N%d>" % (i % names) for i in range(count))
    ends = b"".join(closing % (i % names) if b"%" in closing else closing for i in range(count))
    data = b.HEADER.encode() + b"<OFX>" + opened + ends
    with pytest.raises(source.Refused):
        source.read_statements(data)
    assert counted.calls < 5 * data.count(b"<"), counted.calls / data.count(b"<")


# --- the hold scan costs time in proportion to the file, on any interpreter --------------


def _accounts_and_balances(n: int) -> bytes:
    """One statement of ``n`` accounts and ``n`` closing balances, every one its own: a
    refused file, each of whose accounts the scan reads with every balance."""
    accounts = _distinct(
        b"<BANKACCTFROM><ACCTID>%d</BANKACCTFROM>", n, b"<OFX><STMTRS><CURDEF>EUR"
    )
    balances = b"".join(
        b"<LEDGERBAL><BALAMT>%d<DTASOF>20260101</LEDGERBAL>" % i for i in range(n)
    )
    return accounts + balances + b"</STMTRS></OFX>"


# Run with the parser's own `src` (and the repository) first on `sys.path`, the refused
# file on its standard input: the interpreter, how many entries the scan yields, and how
# often it hashed and compared a closing balance.
_SCAN_COUNTED = """\
import sys

sys.path[:0] = sys.argv[1:]
from autobook.pipeline import statement_source as source

calls = {"__hash__": 0, "__eq__": 0}
for name, method in [(name, getattr(source.EodBalance, name)) for name in calls]:
    def counted(*args, name=name, method=method):
        calls[name] += 1
        return method(*args)

    setattr(source.EodBalance, name, counted)
try:
    source.read_statements(sys.stdin.buffer.read())
except source.Refused as refused:
    print(*sys.version_info[:2], len(refused.scanned), calls["__hash__"], calls["__eq__"])
"""


def _python_that_does_not_keep_a_tuple_s_hash() -> str | None:
    """An interpreter that hashes a tuple anew each time (Python 3.13 and before): this
    one if it is one, else the first of python3.13, 3.12 and 3.11 on PATH."""
    keeps = sys.version_info >= (3, 14)
    if not keeps:
        return sys.executable
    return next(
        filter(None, map(shutil.which, ["python3.13", "python3.12", "python3.11"])), None
    )


def test_the_scan_reads_a_closing_balance_once_however_many_accounts_share_it() -> None:
    # Where a tuple's hash is not kept, a scan that hashed an entry for each account of a
    # statement would hash every closing balance of it again for each: n x n times. It
    # costs a few times n + n instead, on Python 3.13 as on 3.14.
    python = _python_that_does_not_keep_a_tuple_s_hash()
    if python is None:
        pytest.skip(
            "no Python 3.13 or earlier to run the scan in (the python3.13 doctor row): "
            "this interpreter keeps a tuple's hash, and python3.13, python3.12 and "
            "python3.11 are not on PATH"
        )
    n = 1_000
    parser = Path(_source().__file__).resolve().parents[2]  # the `src` it is imported from
    repository = Path(__file__).resolve().parents[1]
    done = subprocess.run(  # noqa: S603 (an interpreter, the script above, two paths)
        [python, "-I", "-c", _SCAN_COUNTED, str(parser), str(repository)],
        input=_accounts_and_balances(n),
        capture_output=True,
        check=True,
        timeout=600,
    )
    major, minor, entries, hashes, compares = map(int, done.stdout.split())
    assert (major, minor) < (3, 14), "the scan ran where a tuple's hash is kept"
    assert entries == n  # every account, with every balance
    assert hashes <= 4 * (n + n), f"{hashes} hashes of a closing balance"
    assert compares <= 4 * (n + n), f"{compares} comparisons of a closing balance"


def _counted(monkeypatch: pytest.MonkeyPatch, name: str) -> list[int]:
    """Count the calls of ``EodBalance``'s method ``name`` (in the one item returned)."""
    source = _source()
    method = getattr(source.EodBalance, name)
    calls = [0]

    def counted(*args: Any) -> Any:
        calls[0] += 1
        return method(*args)

    monkeypatch.setattr(source.EodBalance, name, counted)
    return calls


def test_closing_balances_that_hash_alike_are_not_compared_with_one_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An amount's hash is the amount modulo 2**61 - 1, so a file can write amounts that
    # hash alike, and closing balances of them, and statements of those: 4**5 statements
    # of five balances, each of four amounts that hash alike. They are told apart without
    # comparing each with every other, on any interpreter.
    compares = _counted(monkeypatch, "__eq__")
    modulus = 2**61 - 1

    def balance(cents: int, day: int) -> bytes:
        return b"<LEDGERBAL><BALAMT>%d.%02d<DTASOF>202601%02d</LEDGERBAL>" % (
            cents // 100,
            cents % 100,
            day,
        )

    statements = [
        b"<STMTRS><CURDEF>EUR<BANKACCTFROM><ACCTID>A</BANKACCTFROM>"
        + b"".join(balance(1000 + (k >> 2 * j & 3) * modulus, j + 1) for j in range(5))
        + b"</STMTRS>"
        for k in range(4**5)
    ]
    data = b.HEADER.encode() + b"<OFX>" + b"".join(statements) + b"</OFX>"
    assert len(_refusal(data).scanned) == 4**5
    assert compares[0] <= 2 * data.count(b"<LEDGERBAL>"), compares[0]


def test_a_statement_let_go_of_is_reported_again_for_its_first_marker_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 35 statements one in another, then S of many closing balances, and in it a list, a
    # record and a statement, then levels the scan reads, past the depth limit: the
    # record, the list and then S are let go of, S reported. A marker after that, in the
    # record let go of, counts for S at once and reports it again, once: a file of many
    # markers costs no report of its balances for each.
    hashes = _counted(monkeypatch, "__hash__")
    balances = markers = 1_000
    s = b"<STMTRS><CURDEF>EUR<BANKACCTFROM><ACCTID>S</BANKACCTFROM>" + b"".join(
        b"<LEDGERBAL><BALAMT>%d<DTASOF>20260101</LEDGERBAL>" % i for i in range(balances)
    )
    deep = b"<BANKTRANLIST><STMTTRN><STMTRS>" + b"<BANKACCTFROM>" * 6 + b"</BANKACCTFROM>" * 6
    data = (
        b.HEADER.encode()
        + b"<OFX>"
        + b"<STMTRS>" * 35
        + s
        + deep
        + b"<CORRECTFITID>x" * markers
    )
    (held,) = [s for s in _refusal(data).scanned if s.identity and s.identity.acctid == "S"]
    assert held.markers
    assert len(held.closings) == balances
    assert hashes[0] <= 4 * (balances + markers), hashes[0]


def test_a_long_currency_read_again_is_one_string() -> None:
    # Comparing closing balances compares their currencies. One longer than OFX writes
    # one (A-3) is kept as the string first read of it, so that it compares in a step for
    # each balance however long it is, wherever the statements that write it are.
    long = "X" * 10_000
    one = "<STMTRS><CURDEF>" + long + "<BANKACCTFROM><ACCTID>%s</BANKACCTFROM>%s</STMTRS>"
    balance = "<LEDGERBAL><BALAMT>%d<DTASOF>20260101</LEDGERBAL>"
    text = one % ("A", balance % 1) + one % ("B", balance % 2 + balance % 3) + one % ("C", "")
    scanned = _refusal((b.HEADER + "<OFX>" + text + "</OFX>").encode()).scanned
    currencies = [c.currency for s in scanned for c in s.closings]
    assert currencies == [long] * 3
    assert all(currency is currencies[0] for currency in currencies)


def test_closing_balances_whose_numbers_are_alike_are_still_told_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The scan numbers closing balances by the hash of their bytes, and compares balances
    # only where those are alike. Where every number is alike, it yields all the same.
    source = _source()
    marked = "<BANKTRANLIST><STMTTRN><FITID>1<CORRECTFITID>x</STMTTRN></BANKTRANLIST>"

    def statement(account: str | None, amount: int, *, marker: bool = False) -> str:
        held = "" if account is None else f"<BANKACCTFROM><ACCTID>{account}</BANKACCTFROM>"
        closing = f"<LEDGERBAL><BALAMT>{amount}<DTASOF>20260101</LEDGERBAL>"
        return f"<STMTRS><CURDEF>EUR{held}{closing}{marker * marked}</STMTRS>"

    statements = [
        statement("A", 1),
        statement("A", 2),
        statement("B", 1),
        statement(None, 3),
        statement(None, 4),
        statement("A", 1, marker=True),
        statement(None, 3, marker=True),
        statement("A", 2),  # the second one again
        statement(None, 4),  # the fifth one again
    ]
    data = (b.HEADER + "<OFX>" + "".join(statements) + "</OFX>").encode()
    apart = _refusal(data).scanned
    assert len(apart) == 7
    alike = builtins.hash

    def hashed(value: object) -> int:
        return 0 if isinstance(value, bytes) else alike(value)

    monkeypatch.setattr(source, "hash", hashed, raising=False)
    assert _refusal(data).scanned == apart


# What the scan keeps to tell its entries apart: a number for each shape of closing
# balances, a key for each entry, each body's issuer. A file of many costs no more than the
# junk files above: a few times its size.
SCAN_FILES = [
    pytest.param(
        lambda: _distinct(
            b"<STMTRS><CURDEF>%d<LEDGERBAL><BALAMT>1<DTASOF>20260101</LEDGERBAL></STMTRS>",
            13_000,
        ),
        id="statements-of-a-currency-and-closing-balance-each",
    ),
    pytest.param(
        lambda: _distinct(
            b"<STMTRS><CURDEF>EUR<BANKACCTFROM><ACCTID>1</BANKACCTFROM>"
            b"<LEDGERBAL><BALAMT>%d<DTASOF>20260101</LEDGERBAL></STMTRS>",
            10_000,
        ),
        id="statements-of-one-account-and-a-closing-balance-each",
    ),
    pytest.param(
        lambda: _distinct(
            b"<OFX><SIGNONMSGSRSV1><SONRS><FI><ORG>%d</FI></SONRS></SIGNONMSGSRSV1>"
            b"<CCSTMTRS><CCACCTFROM><ACCTID>1</CCACCTFROM></CCSTMTRS></OFX>",
            7_000,
            b"",
        ),
        id="bodies-of-a-card-each-of-its-own-issuer",
    ),
]


@pytest.mark.parametrize("build", SCAN_FILES)
def test_what_the_scan_keeps_to_tell_its_entries_apart_costs_a_few_times_the_file(
    build: Callable[[], bytes],
) -> None:
    test_a_large_junk_file_is_refused_in_memory_proportional_to_its_size(build)
