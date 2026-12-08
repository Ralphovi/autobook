"""Builder of synthetic OFX 1.0.2 statements, for the parser and admission tests.

**Standard library only**: it imports nothing of Autobook, so a test can build a file
whether or not the code under test exists. Everything it writes is invented (see
README.md): every identity, memo, name and amount is made up for the tests.

A field is written as given. ``None`` leaves an element out, and the builder takes
text, not numbers, so a test can write what a converter must not (a sub-cent amount,
a time of day, an empty ``BALAMT``). With ``closed=False`` a leaf has no end tag and the
next tag follows its text at once (``<NAME>text<MEMO>``): no line break is added that a
parser would read as part of the text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from xml.sax.saxutils import escape

HEADER = (
    "OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\nENCODING:UTF-8\n"
    "CHARSET:NONE\nCOMPRESSION:NONE\nOLDFILEUID:NONE\nNEWFILEUID:NONE\n\n"
)


@dataclass
class Txn:
    """One ``STMTTRN``."""

    fitid: str | None = "T-1"
    posted: str | None = "20260105"
    amount: str | None = "-10.00"
    name: str | None = "SYNTHETIC SHOP"
    memo: str | None = "synthetic memo"
    currency: str | None = None  # a CURRENCY aggregate's CURSYM
    orig_currency: str | None = None
    user_date: str | None = None
    correct_fitid: str | None = None
    correct_action: str | None = None
    reversal_fitid: str | None = None


@dataclass
class Stmt:
    """One ``STMTRS`` (``kind="bank"``) or ``CCSTMTRS`` (``kind="card"``)."""

    kind: str = "bank"
    bankid: str | None = "111000"
    branchid: str | None = None
    acctid: str | None = "ACCT-0001"
    accttype: str | None = "CHECKING"
    curdef: str | None = "EUR"
    start: str | None = "20260101"
    end: str | None = "20260131"
    txns: list[Txn] = field(default_factory=list)
    balance: str | None = None  # BALAMT's text; None leaves LEDGERBAL out
    asof: str | None = "END"  # DTASOF; "END" is the period's end, None leaves it out
    balance_empty: bool = False  # LEDGERBAL with `<BALAMT />`
    balance_currency: str | None = None  # a CURRENCY aggregate's CURSYM in LEDGERBAL
    # AVAILBAL, written after LEDGERBAL: BALAMT's text ("" an empty one), DTASOF (None
    # leaves it out) and a CURRENCY aggregate's CURSYM (None leaves it out).
    available: tuple[str, str | None, str | None] | None = None
    other_balances: list[tuple[str, str | None, str]] = field(
        default_factory=list
    )  # value, asof, cur
    tranlist: bool = True


def _leaf(tag: str, value: str | None, *, closed: bool) -> str:
    """A leaf element. Unclosed (OFX 1.x SGML), it is the closed one without its end tag:
    the next tag follows its text at once, so both hold the same bytes of text, and a
    parser reads the same value from either."""
    if value is None:
        return ""
    text = escape(value)
    return f"<{tag}>{text}</{tag}>\n" if closed else f"<{tag}>{text}"


def _txn(txn: Txn, *, closed: bool) -> str:
    def leaf(tag: str, value: str | None) -> str:
        return _leaf(tag, value, closed=closed)

    currency = (
        ""
        if txn.currency is None
        else f"<CURRENCY>\n{leaf('CURRATE', '1.0')}{leaf('CURSYM', txn.currency)}</CURRENCY>\n"
    )
    original = (
        ""
        if txn.orig_currency is None
        else f"<ORIGCURRENCY>\n{leaf('CURRATE', '2.0')}{leaf('CURSYM', txn.orig_currency)}"
        "</ORIGCURRENCY>\n"
    )
    return (
        "<STMTTRN>\n"
        + leaf("TRNTYPE", "OTHER")
        + leaf("DTPOSTED", txn.posted)
        + leaf("DTUSER", txn.user_date)
        + leaf("TRNAMT", txn.amount)
        + leaf("FITID", txn.fitid)
        + leaf("CORRECTFITID", txn.correct_fitid)
        + leaf("CORRECTACTION", txn.correct_action)
        + leaf("REVERSALFITID", txn.reversal_fitid)
        + leaf("NAME", txn.name)
        + leaf("MEMO", txn.memo)
        + currency
        + original
        + "</STMTTRN>\n"
    )


def statement(stmt: Stmt, *, closed: bool = True) -> str:
    """The text of one statement aggregate."""

    def leaf(tag: str, value: str | None) -> str:
        return _leaf(tag, value, closed=closed)

    card = stmt.kind == "card"
    tag = "CCSTMTRS" if card else "STMTRS"
    if card:
        account = f"<CCACCTFROM>\n{leaf('ACCTID', stmt.acctid)}</CCACCTFROM>\n"
    else:
        account = (
            "<BANKACCTFROM>\n"
            + leaf("BANKID", stmt.bankid)
            + leaf("BRANCHID", stmt.branchid)
            + leaf("ACCTID", stmt.acctid)
            + leaf("ACCTTYPE", stmt.accttype)
            + "</BANKACCTFROM>\n"
        )
    transactions = ""
    if stmt.tranlist:
        transactions = (
            "<BANKTRANLIST>\n"
            + leaf("DTSTART", stmt.start)
            + leaf("DTEND", stmt.end)
            + "".join(_txn(t, closed=closed) for t in stmt.txns)
            + "</BANKTRANLIST>\n"
        )

    def currency(cur: str | None) -> str:
        if cur is None:
            return ""
        return f"<CURRENCY>\n{leaf('CURRATE', '1.0')}{leaf('CURSYM', cur)}</CURRENCY>\n"

    asof = stmt.end if stmt.asof == "END" else stmt.asof
    ledger = ""
    if stmt.balance_empty:
        ledger = (
            f"<LEDGERBAL>\n<BALAMT />\n{leaf('DTASOF', asof)}"
            f"{currency(stmt.balance_currency)}</LEDGERBAL>\n"
        )
    elif stmt.balance is not None:
        ledger = (
            f"<LEDGERBAL>\n{leaf('BALAMT', stmt.balance)}{leaf('DTASOF', asof)}"
            f"{currency(stmt.balance_currency)}</LEDGERBAL>\n"
        )
    if stmt.available is not None:
        value, when, cur = stmt.available
        ledger += (
            f"<AVAILBAL>\n{leaf('BALAMT', value)}{leaf('DTASOF', when)}{currency(cur)}"
            "</AVAILBAL>\n"
        )
    others = ""
    if stmt.other_balances:
        rows = "".join(
            "<BAL>\n"
            + leaf("NAME", "OTHER")
            + leaf("DESC", "other balance")
            + leaf("BALTYPE", "DOLLAR")
            + leaf("VALUE", value)
            + leaf("DTASOF", when)
            + f"<CURRENCY>\n{leaf('CURRATE', '1.0')}{leaf('CURSYM', cur)}</CURRENCY>\n</BAL>\n"
            for value, when, cur in stmt.other_balances
        )
        others = f"<BALLIST>\n{rows}</BALLIST>\n"
    wrapper = "CREDITCARDMSGSRSV1" if card else "BANKMSGSRSV1"
    response = "CCSTMTTRNRS" if card else "STMTTRNRS"
    return (
        f"<{wrapper}>\n<{response}>\n{leaf('TRNUID', '0')}"
        f"<STATUS>\n{leaf('CODE', '0')}{leaf('SEVERITY', 'INFO')}</STATUS>\n"
        f"<{tag}>\n{leaf('CURDEF', stmt.curdef)}{account}{transactions}{ledger}{others}"
        f"</{tag}>\n</{response}>\n</{wrapper}>\n"
    )


def investment_statement() -> str:
    """An ``INVSTMTRS`` with no positions: enough to be recognised, never admitted."""
    return (
        "<INVSTMTMSGSRSV1>\n<INVSTMTTRNRS>\n<TRNUID>0</TRNUID>\n<INVSTMTRS>\n"
        "<DTASOF>20260131</DTASOF>\n<CURDEF>EUR</CURDEF>\n<INVACCTFROM>\n"
        "<BROKERID>BROKER-0</BROKERID>\n<ACCTID>INV-0001</ACCTID>\n</INVACCTFROM>\n"
        "</INVSTMTRS>\n</INVSTMTTRNRS>\n</INVSTMTMSGSRSV1>\n"
    )


def sign_on(org: str | None, fid: str | None, *, closed: bool = True) -> str:
    fi = ""
    if org is not None or fid is not None:
        fi = (
            f"<FI>\n{_leaf('ORG', org, closed=closed)}{_leaf('FID', fid, closed=closed)}</FI>\n"
        )
    return (
        "<SIGNONMSGSRSV1>\n<SONRS>\n<STATUS>\n<CODE>0</CODE>\n<SEVERITY>INFO</SEVERITY>\n"
        f"</STATUS>\n<DTSERVER>20260201000000</DTSERVER>\n<LANGUAGE>ENG</LANGUAGE>\n{fi}"
        "</SONRS>\n</SIGNONMSGSRSV1>\n"
    )


def ofx(
    *parts: Stmt | str,
    org: str | None = "EXAMPLE ORG",
    fid: str | None = "7001",
    header: str = HEADER,
    closed: bool = True,
    truncate: int | None = None,
) -> bytes:
    """A whole file: header, sign-on, then each statement (a ``Stmt`` or raw text).

    ``truncate`` cuts the body off that many characters from the end, as a
    transfer that stopped short would.
    """
    body = "".join(statement(p, closed=closed) if isinstance(p, Stmt) else p for p in parts)
    text = f"{header}<OFX>\n{sign_on(org, fid, closed=closed)}{body}</OFX>\n"
    if truncate:
        text = text[:-truncate]
    return text.encode("utf-8")
