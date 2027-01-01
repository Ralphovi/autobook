"""``autobook propose`` classifies the pending rows: the rules file, then kNN.

Proposal 0005 sections 6 and 7 and proposal 0004 section 4. Every statement is built by
``tests/fixtures/synthetic/ofx_builder.py``; the ledger, the rules file and the
configuration are written to ``tmp_path``, and everything in them is invented. The command
is called as ``autobook.cli.main([...])``, and as a process of its own with standard
descriptors closed; staging is read back with the standard library's ``sqlite3``. The
thresholds here are test values that separate an exact memo from an unrelated one: they
are no recommendation.

Nothing of Autobook is imported at module scope or in a fixture: a missing module must
fail a test, not the collection.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tests.fixtures.synthetic import ofx_builder as b

# --- the world ---------------------------------------------------------------------------

# Assets:Pound declares no currency, so any is allowed in it.
ACCOUNTS = """\
option "operating_currency" "EUR"
2020-01-01 open Assets:Checking EUR
2020-01-01 open Assets:Savings EUR
2020-01-01 open Assets:Multi EUR,USD
2020-01-01 open Assets:Pound
2020-01-01 open Expenses:Food
2020-01-01 open Expenses:Fees
2020-01-01 open Expenses:Fun
2020-01-01 open Expenses:New
2020-01-01 open Expenses:Insurance:A
2020-01-01 open Expenses:Insurance:B
2020-01-01 open Expenses:Euros EUR
2020-01-01 open Expenses:Old
2026-01-01 close Expenses:Old
"""

# The history kNN learns from: a narration is the corpus's raw memo.
HISTORY = (
    ("Assets:Checking", "ALPHA BAKERY", "Expenses:Food"),
    ("Assets:Checking", "BETA CHARGES", "Expenses:Fees"),
    ("Assets:Savings", "DELTA CLUB", "Expenses:Fun"),
)

GROCER = """
[[rule]]
id = "grocer"
match = { pattern = '^GROCER(?!\\w)' }
target = "Expenses:Food"
"""

BUNDLE = """
[[rule]]
id = "bundle"
match = { pattern = '^BUNDLE(?!\\w)' }
splits = [
  { account = "Expenses:Insurance:A", type = "fixed", cents = 1250 },
  { account = "Expenses:Insurance:B", type = "remainder" },
]
"""

RULES = GROCER + BUNDLE

CREDITOR = "DE98ZZZ09999999999"  # the example ID the scheme's own documents use


def rule(rule_id: str, pattern: str, target: str) -> str:
    return f"""
[[rule]]
id = "{rule_id}"
match = {{ pattern = '^{pattern}(?!\\w)' }}
target = "{target}"
"""


def split_rule(rule_id: str, pattern: str, first: str, rest: str) -> str:
    """A rule that books 1.00 to ``first`` and what remains to ``rest``."""
    return f"""
[[rule]]
id = "{rule_id}"
match = {{ pattern = '^{pattern}(?!\\w)' }}
splits = [
  {{ account = "{first}", type = "fixed", cents = 100 }},
  {{ account = "{rest}", type = "remainder" }},
]
"""


def trade(rule_id: str, source: str) -> str:
    return f"""
[[rule]]
id = "{rule_id}"
kind = "trade"
source = "{source}"
match = {{ pattern = '^SECURITIES(?!\\w)' }}
"""


# name: bankid, acctid
SOURCES = {
    "Assets:Checking": ("111000", "ACCT-0001"),
    "Assets:Savings": ("222000", "ACCT-0002"),
    "Assets:Multi": ("333000", "ACCT-0003"),
    "Assets:Pound": ("444000", "ACCT-0004"),
}
CURRENCIES = {
    "Assets:Checking": ("EUR",),
    "Assets:Savings": ("EUR",),
    "Assets:Multi": ("EUR", "USD"),
    "Assets:Pound": ("GBP",),
}
KNN = "[knn]\nmax_distance = 0.3\nmin_margin = 0.5\n"

PROPOSAL = (
    "disposition",
    "queue_reason",
    "proposed_account",
    "proposed_splits",
    "method",
    "rule_id",
    "confidence",
)
VERSION = re.compile(r"[0-9]+-[0-9a-f]{12}")
MULTI_REASON = "the source account has more than one currency"


class Result(NamedTuple):
    code: int
    out: str
    err: str


class World:
    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.capsys = capsys
        self.config = root / "config.toml"
        self.ledger = root / "ledger.beancount"
        self.rules_file = root / "xdg-config" / "autobook" / "rules.toml"
        self.store = root / "autobook" / "staging.sqlite3"
        self.files = 0
        self.write_ledger()
        self.configure()
        self.rules(RULES)

    def write_ledger(self, *booked: tuple[str, str, str]) -> None:
        """The accounts, ``HISTORY`` and ``booked``: each the day, the memo and the
        destination of a payment from Assets:Checking."""
        history = [
            (f"2025-0{month}-10", source, memo, target)
            for source, memo, target in HISTORY
            for month in (4, 5, 6)
        ]
        history += [(day, "Assets:Checking", memo, target) for day, memo, target in booked]
        entries = [
            f'{day} * "{memo}"\n  {source}  -3.00 EUR\n  {target}  3.00 EUR\n'
            for day, source, memo, target in history
        ]
        self.ledger.write_text(ACCOUNTS + "\n".join(entries), encoding="utf-8")

    def configure(
        self,
        *names: str,
        currencies: dict[str, tuple[str, ...]] | None = None,
        knn: str = "",
    ) -> None:
        text = '[ledger]\nmain = "ledger.beancount"\nowned = "autobook.beancount"\n'
        for name in names or tuple(SOURCES):
            bankid, acctid = SOURCES[name]
            listed = (currencies or {}).get(name, CURRENCIES[name])
            text += (
                f"[[sources]]\naccount = {name.split(':')!r}\nkind = 'bank'\n"
                f"bankid = '{bankid}'\nacctid = '{acctid}'\naccttype = 'CHECKING'\n"
                f"ids = 'synthesised'\ncurrencies = {list(listed)!r}\n"
            )
        self.config.write_text(text + knn, encoding="utf-8")

    def rules(self, text: str) -> None:
        self.rules_file.parent.mkdir(parents=True, exist_ok=True)
        self.rules_file.write_text("version = 1\n" + text, encoding="utf-8")
        self.rules_file.chmod(0o600)

    def profile(self, text: str) -> None:
        """The user's own ``default`` profile of the normaliser, which replaces the
        package's."""
        directory = self.rules_file.parent / "normaliser"
        directory.mkdir(exist_ok=True)
        (directory / "default.toml").write_text(text, encoding="utf-8")

    def statement(
        self,
        *lines: tuple[str, str],
        source: str = "Assets:Checking",
        month: int = 1,
        currency: str = "EUR",
        line_currency: str | None = None,
        balance_currency: str | None = None,
    ) -> str:
        """A file of one statement of ``month``: each line a memo and an amount, in
        ``line_currency`` if that is given and not the statement's. With
        ``balance_currency``, it states a closing balance of 0.00 in that currency."""
        bankid, acctid = SOURCES[source]
        statement = b.Stmt(
            bankid=bankid,
            acctid=acctid,
            curdef=currency,
            start=f"2026{month:02d}01",
            end=f"2026{month:02d}28" if month == 2 else f"2026{month:02d}31",
            txns=[
                b.Txn(
                    f"T-{n}",
                    f"2026{month:02d}{n:02d}",
                    amount,
                    memo=memo,
                    currency=line_currency,
                )
                for n, (memo, amount) in enumerate(lines, 1)
            ],
            balance=None if balance_currency is None else "0.00",
            balance_currency=balance_currency,
        )
        self.files += 1
        path = self.root / f"statement-{self.files}.ofx"
        path.write_bytes(b.ofx(statement))
        return str(path)

    def run(self, *argv: str) -> Result:
        cli = importlib.import_module("autobook.cli")
        self.capsys.readouterr()
        code = cli.main(list(argv))
        captured = self.capsys.readouterr()
        return Result(code, captured.out, captured.err)

    def propose(self, *files: str) -> Result:
        return self.run("propose", "--config", str(self.config), *files)

    def proposed(self, *files: str) -> None:
        result = self.propose(*files)
        assert result.code == 0, result.err

    def again(self) -> None:
        """Another ``autobook propose``. It takes a file, so the first one is handed over
        once more, which stages nothing."""
        self.proposed(str(self.root / "statement-1.ofx"))

    def before_searches(self, text: str) -> str:
        """The review ``text`` as one written before ``review-file`` recorded its
        searches: it holds no record of a row, so ``decide`` approves an account typed
        over that it would now keep as an edit. For a review with no candidate line."""
        self.sql("UPDATE reviews SET baselines = '{}' WHERE review_id = ?", text.split()[2])
        return text

    # -- staging, with plain SQL --

    def sql(self, statement: str, *args: object) -> list[dict[str, Any]]:
        db = sqlite3.connect(self.store)
        db.row_factory = sqlite3.Row
        try:
            with db:
                return [dict(row) for row in db.execute(statement, args)]
        finally:
            db.close()

    def rows(self) -> dict[str, dict[str, Any]]:
        """The proposals by memo; a memo staged twice keeps the later line."""
        found = self.sql("SELECT * FROM proposals ORDER BY post_date, proposal_id")
        return {row["raw_memo"]: row for row in found}

    def row(self, memo: str) -> dict[str, Any]:
        return self.rows()[memo]

    def snapshot(self) -> dict[str, list[tuple[Any, ...]]]:
        tables = self.sql("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {
            t["name"]: sorted(
                (tuple(r.values()) for r in self.sql(f"SELECT * FROM {t['name']}")),  # noqa: S608
                key=repr,
            )
            for t in tables
        }

    def forget(self, *memos: str) -> None:
        """Leave the rows as an older ``propose`` did: staged, and nothing proposed."""
        for memo in memos:
            self.sql(
                "UPDATE proposals SET revision = 0, disposition = NULL, queue_reason = NULL,"
                " proposed_account = NULL, proposed_splits = NULL, method = NULL,"
                " rule_id = NULL, confidence = NULL, classifier_version = NULL,"
                " normaliser_version = NULL WHERE raw_memo = ?",
                memo,
            )

    # -- the review loop --

    def review(self) -> str:
        result = self.run("review-file", "--config", str(self.config))
        assert result.code == 0, result.err
        return result.out

    def decide(self, text: str) -> Result:
        saved = self.root / "review.txt"
        saved.write_text(text, encoding="utf-8")
        saved.chmod(0o600)
        return self.run("decide", "--config", str(self.config), "--from", str(saved))

    def approve(self, account: str) -> None:
        """Approve every pending row in the review, each typed over with ``account``."""
        text = self.review()
        for row in self.sql("SELECT * FROM proposals WHERE status = 'pending'"):
            text = marked(text, row, "a", account)
        decided = self.decide(text)
        assert decided.code == 0, decided.err


_ROW_LINE = re.compile(
    r"(?P<id>[0-9A-Z]+)(?P<gap>\s+)(?P<status>\S+)(?P<middle>\s+\S+\s+\S+\s+\S+\s+)"
    r"(?P<account>\S+)(?P<rest>.*)"
)


def legs(row: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The legs the FX-leg gate stored for a row: account, currency and result."""
    staging = importlib.import_module("autobook.staging")
    return [
        (":".join(account), currency, result)
        for account, currency, result in staging.load_fx_gate(row["fx_gate"])
    ]


def postings(row: dict[str, Any]) -> tuple[tuple[tuple[str, ...], int], ...]:
    """The destination postings stored for a row as a split."""
    staging = importlib.import_module("autobook.staging")
    found: tuple[tuple[tuple[str, ...], int], ...] = staging.load_splits(row["proposed_splits"])
    return found


def shown(text: str) -> dict[str, tuple[str, str]]:
    """Each row line of a review file: its status and account column, by row ID."""
    found = {}
    for line in text.splitlines():
        match = _ROW_LINE.fullmatch(line)
        if match:
            found[match["id"]] = (match["status"], match["account"])
    return found


def marked(text: str, proposal: dict[str, Any], status: str, account: str | None = None) -> str:
    """``text`` with the line of ``proposal`` marked, and its account typed over."""
    lines = text.split("\n")
    for number, line in enumerate(lines):
        match = _ROW_LINE.fullmatch(line)
        if match and proposal["proposal_id"].endswith(match["id"]):
            lines[number] = (
                f"{match['id']}{match['gap']}{status}{match['middle']}"
                f"{account or match['account']}{match['rest']}"
            )
            return "\n".join(lines)
    raise AssertionError("the row is not in the review file")


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> World:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return World(tmp_path, capsys)


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The command leaves descriptor 1 on standard error; put it back after each test."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


# --- 1. the rules ------------------------------------------------------------------------


def test_a_rule_and_a_split_rule_decide_their_lines(world: World) -> None:
    world.proposed(world.statement(("GROCER ONE", "-10.00"), ("BUNDLE COVER", "-30.00")))

    single = world.row("GROCER ONE")
    assert (single["method"], single["rule_id"]) == ("rule", "grocer")
    assert (single["disposition"], single["proposed_account"]) == ("create", "Expenses:Food")
    assert (single["proposed_splits"], single["confidence"]) == (None, None)

    split = world.row("BUNDLE COVER")
    assert (split["method"], split["rule_id"]) == ("rule", "bundle")
    assert (split["disposition"], split["proposed_account"]) == ("create_split", None)
    staging = importlib.import_module("autobook.staging")
    postings = staging.load_splits(split["proposed_splits"])
    assert postings == (
        (("Expenses", "Insurance", "A"), 1250),
        (("Expenses", "Insurance", "B"), 1750),
    )
    assert sum(cents for _, cents in postings) == 3000


def test_an_incoming_line_is_decided_as_incoming(world: World) -> None:
    """A split has the other sign, and neither a rule for outgoing lines nor the history of
    outgoing payments decides money that comes in. A line of 0.00 counts as incoming, as in
    the corpus."""
    world.configure(knn=KNN)
    world.rules(GROCER + 'sign = "out"\n' + BUNDLE)
    world.proposed(
        world.statement(
            ("BUNDLE COVER", "30.00"),
            ("GROCER ONE", "-5.00"),
            ("GROCER REFUND", "5.00"),
            ("GROCER NOTICE", "0.00"),
            ("ALPHA BAKERY", "4.00"),
        )
    )
    split = world.row("BUNDLE COVER")
    assert (split["amount"], split["disposition"]) == (3000, "create_split")
    staging = importlib.import_module("autobook.staging")
    postings = staging.load_splits(split["proposed_splits"])
    assert postings == (
        (("Expenses", "Insurance", "A"), -1250),
        (("Expenses", "Insurance", "B"), -1750),
    )
    assert world.row("GROCER ONE")["rule_id"] == "grocer"
    for memo in ("GROCER REFUND", "GROCER NOTICE", "ALPHA BAKERY"):
        row = world.row(memo)
        assert (row["disposition"], row["queue_reason"]) == ("queue", "no-match")
        assert [row[c] for c in PROPOSAL[2:]] == [None] * 5


def test_a_rule_and_the_history_of_another_source_do_not_decide(world: World) -> None:
    world.configure(knn=KNN)
    world.rules(GROCER + 'source = "Assets:Savings"\n')
    lines = (("GROCER ONE", "-5.00"), ("DELTA CLUB", "-9.00"))
    world.proposed(world.statement(*lines), world.statement(*lines, source="Assets:Savings"))
    decided = {
        (row["source_account"], row["raw_memo"]): row["method"]
        for row in world.sql("SELECT * FROM proposals")
    }
    assert decided == {
        ("Assets:Checking", "GROCER ONE"): None,
        ("Assets:Checking", "DELTA CLUB"): None,
        ("Assets:Savings", "GROCER ONE"): "rule",
        ("Assets:Savings", "DELTA CLUB"): "knn",
    }


def test_a_creditor_id_rule_reads_the_id_from_the_raw_memo(world: World) -> None:
    world.rules(
        f"""
[[rule]]
id = "creditor"
match = {{ creditor_id = "{CREDITOR}" }}
target = "Expenses:Fees"
"""
    )
    memo = f"CRED+{CREDITOR} SVWZ+GROCER ONE"
    world.proposed(world.statement((memo, "-5.00")))
    row = world.row(memo)
    assert (row["rule_id"], row["proposed_account"]) == ("creditor", "Expenses:Fees")


def test_a_destination_is_checked_on_the_line_s_day_and_in_its_currency(world: World) -> None:
    """Expenses:Old closes on 1 January 2026, and Expenses:Euros takes EUR only."""
    world.rules(rule("old", "OLD", "Expenses:Old") + rule("euros", "EURO", "Expenses:Euros"))
    ledger = world.ledger.read_text(encoding="utf-8")
    world.ledger.write_text(
        ledger.replace("open Assets:Pound\n", "open Assets:Pound GBP\n"), encoding="utf-8"
    )
    world.proposed(
        world.statement(("OLD ONE", "-5.00"), ("OLD TWO", "-5.00"), ("EURO ONE", "-5.00")),
        world.statement(("EURO POUND", "-5.00"), source="Assets:Pound", currency="GBP"),
    )
    found = {
        memo: (row["disposition"], row["queue_reason"]) for memo, row in world.rows().items()
    }
    assert found == {
        "OLD ONE": ("create", None),  # on 1 January, the day it closes
        "OLD TWO": ("queue", "account-not-open: old"),
        "EURO ONE": ("create", None),
        "EURO POUND": ("queue", "currency-not-allowed: euros"),
    }


def test_without_a_rules_file_every_row_is_queued(world: World) -> None:
    world.rules_file.unlink()
    world.proposed(world.statement(("GROCER ONE", "-10.00")))
    row = world.row("GROCER ONE")
    assert (row["disposition"], row["queue_reason"]) == ("queue", "no-match")
    assert VERSION.fullmatch(row["classifier_version"])


def test_rules_that_disagree_are_named_in_the_reason(world: World) -> None:
    """In the engine's order, that of the file."""
    world.rules(rule("other", "GROCER", "Expenses:Fun") + GROCER)
    world.proposed(world.statement(("GROCER ONE", "-10.00")))
    row = world.row("GROCER ONE")
    assert row["queue_reason"] == "rules-disagree: other, grocer"
    assert (row["proposed_account"], row["method"], row["rule_id"]) == (None, None, None)


# --- 2 and 3. kNN ------------------------------------------------------------------------


def test_knn_proposes_a_close_line_and_abstains_on_a_far_one(world: World) -> None:
    """The history's own memo, one at a distance of 0.25, one of 0.48, and one that shares
    nothing with it, under a limit of 0.3."""
    world.configure(knn=KNN)
    close, far = ("ALPHA BAKERY", "THE ALPHA BAKERY"), ("ALPHA BAKERIES", "ZQXV KWJH")
    world.proposed(world.statement(*[(memo, "-4.00") for memo in close + far]))

    for memo in close:
        row = world.row(memo)
        assert (row["method"], row["disposition"]) == ("knn", "create")
        assert (row["proposed_account"], row["rule_id"]) == ("Expenses:Food", None)
        assert row["confidence"] == pytest.approx(1.0)

    for memo in far:
        row = world.row(memo)
        assert (row["disposition"], row["queue_reason"]) == ("queue", "no-match")
        assert [row[c] for c in PROPOSAL[2:]] == [None] * 5


def test_the_confidence_is_the_vote_share_as_of_the_line_s_own_date(world: World) -> None:
    """Two payments to one account 184 days before the line, and one to another account
    after it, which counts in full: the share, the margin, and either as of another day
    all differ."""
    booked = [
        ("2025-07-01", "OMEGA KIOSK", "Expenses:Food"),
        ("2025-07-01", "OMEGA KIOSK", "Expenses:Food"),
        ("2026-06-01", "OMEGA KIOSK", "Expenses:Fun"),
    ]
    world.write_ledger(*booked)
    world.configure(knn="[knn]\nmax_distance = 0.3\nmin_margin = 0.1\n")
    files = world.statement(("OMEGA KIOSK", "-4.00"))  # on 2026-01-01
    world.proposed(files)
    row = world.row("OMEGA KIOSK")
    assert (row["method"], row["proposed_account"]) == ("knn", "Expenses:Food")
    food = 2 * 0.5 ** (184 / 548)
    assert row["confidence"] == pytest.approx(food / (food + 1))

    # A changed confidence alone is recorded, and is no new revision.
    world.write_ledger(*booked, ("2025-07-01", "OMEGA KIOSK", "Expenses:Food"))
    world.proposed(files)
    again = world.row("OMEGA KIOSK")
    assert again["confidence"] == pytest.approx(1.5 * food / (1.5 * food + 1))
    assert again["revision"] == row["revision"]


@pytest.mark.parametrize(("distance", "margin"), [("0.0", "1.0"), ("0", "1")])
def test_the_strictest_thresholds_are_accepted(
    world: World, distance: str, margin: str
) -> None:
    """The limits the ranges include: only the very token, and only a unanimous vote, not
    one of two to one."""
    booked = [
        ("2025-07-01", "OMEGA KIOSK", "Expenses:Food"),
        ("2025-07-01", "OMEGA KIOSK", "Expenses:Food"),
        ("2025-07-01", "OMEGA KIOSK", "Expenses:Fun"),
    ]
    world.write_ledger(*booked)
    world.configure(knn=f"[knn]\nmax_distance = {distance}\nmin_margin = {margin}\n")
    memos = ("ALPHA BAKERY", "ALPHA BAKERIES", "OMEGA KIOSK")
    world.proposed(world.statement(*[(memo, "-4.00") for memo in memos]))
    found = {memo: row["proposed_account"] for memo, row in world.rows().items()}
    assert found == {
        "ALPHA BAKERY": "Expenses:Food",
        "ALPHA BAKERIES": None,
        "OMEGA KIOSK": None,
    }


@pytest.mark.parametrize(
    ("rules", "disposition", "method"),
    [
        pytest.param(rule("alpha", "ALPHA", "Expenses:Fun"), "create", "rule", id="rule"),
        pytest.param(
            split_rule("alpha", "ALPHA", "Expenses:Fees", "Expenses:Fun"),
            "create_split",
            "rule",
            id="split",
        ),
        pytest.param(
            rule("alpha", "ALPHA", "Expenses:Fun") + rule("other", "ALPHA", "Expenses:New"),
            "queue",
            None,
            id="queued",
        ),
    ],
)
def test_where_the_rules_decide_what_knn_knows_there_is_no_confidence(
    world: World, rules: str, disposition: str, method: str | None
) -> None:
    world.configure(knn=KNN)
    world.rules("")
    files = world.statement(("ALPHA BAKERY", "-40.00"))
    world.proposed(files)
    known = world.row("ALPHA BAKERY")
    assert (known["method"], known["confidence"]) == ("knn", pytest.approx(1.0))

    world.rules(rules)
    world.proposed(files)
    row = world.row("ALPHA BAKERY")
    assert (row["disposition"], row["method"]) == (disposition, method)
    assert row["confidence"] is None


def test_a_new_ledger_has_no_history_to_propose_from(world: World) -> None:
    world.configure(knn=KNN)
    world.ledger.write_text(ACCOUNTS, encoding="utf-8")
    world.proposed(world.statement(("ALPHA BAKERY", "-4.00"), ("GROCER ONE", "-5.00")))
    found = {memo: (row["disposition"], row["method"]) for memo, row in world.rows().items()}
    assert found == {"ALPHA BAKERY": ("queue", None), "GROCER ONE": ("create", "rule")}


@pytest.mark.parametrize("knn", ["", "[knn]\n"], ids=["no-table", "neither-key"])
def test_without_thresholds_both_are_queued(world: World, knn: str) -> None:
    world.configure(knn=knn)
    world.proposed(world.statement(("ALPHA BAKERY", "-4.00"), ("ZQXV KWJH", "-7.00")))
    for memo in ("ALPHA BAKERY", "ZQXV KWJH"):
        row = world.row(memo)
        assert (row["disposition"], row["queue_reason"]) == ("queue", "no-match")
        assert (row["proposed_account"], row["method"]) == (None, None)


def test_the_index_learns_from_the_corrections_of_review(world: World) -> None:
    world.configure(knn=KNN)
    world.proposed(world.statement(*[("GAMMA STUDIO", f"-{n}.00") for n in (5, 6, 7)]))
    booked = world.sql("SELECT * FROM proposals")
    assert [row["disposition"] for row in booked] == ["queue"] * 3
    world.approve("Expenses:New")

    world.proposed(world.statement(("GAMMA STUDIO", "-8.00"), month=2))
    new = world.sql("SELECT * FROM proposals WHERE amount = -800")[0]
    assert (new["method"], new["proposed_account"]) == ("knn", "Expenses:New")
    assert new["disposition"] == "create"


# --- 4. versions -------------------------------------------------------------------------


def test_every_classified_row_has_both_versions_whatever_was_decided(world: World) -> None:
    world.configure(knn=KNN)
    world.rules(
        RULES
        + rule("over", "OVER", "Assets:Pound")
        + rule("one", "TWICE", "Expenses:Fun")
        + rule("two", "TWICE", "Expenses:New")
        + trade("broker", "Assets:Checking")
    )
    removed = world.statement(("GROCER GONE", "-1.00"), source="Assets:Savings")
    world.proposed(removed)
    world.forget("GROCER GONE")
    world.configure("Assets:Checking", "Assets:Multi", "Assets:Pound", knn=KNN)
    world.proposed(
        world.statement(
            ("GROCER ONE", "-10.00"),
            ("BUNDLE COVER", "-30.00"),
            ("ALPHA BAKERY", "-4.00"),
            ("ZQXV KWJH", "-7.00"),
            ("TWICE RULED", "-5.00"),
            ("SECURITIES ORDER", "-100.00"),
            ("OVER THERE", "-20.00"),
        ),
        world.statement(("GROCER ABROAD", "-1.00"), source="Assets:Multi"),
    )
    rows = world.rows()
    assert {memo: (r["queue_reason"], r["method"]) for memo, r in rows.items()} == {
        "GROCER ONE": (None, "rule"),
        "BUNDLE COVER": (None, "rule"),
        "ALPHA BAKERY": (None, "knn"),
        "ZQXV KWJH": ("no-match", None),
        "TWICE RULED": ("rules-disagree: one, two", None),
        "SECURITIES ORDER": ("no-clearing-account: broker", None),
        "OVER THERE": (None, "rule"),
        "GROCER ABROAD": (MULTI_REASON, "rule"),
        "GROCER GONE": ("the source account is not configured", "rule"),
    }
    assert rows["OVER THERE"]["disposition"] == "out_of_scope"
    ((classifier, normaliser),) = {
        (r["classifier_version"], r["normaliser_version"]) for r in rows.values()
    }
    assert VERSION.fullmatch(classifier)
    assert VERSION.fullmatch(normaliser)


@pytest.mark.parametrize(
    "added",
    [rule("unused", "NOTHING", "Expenses:Fun"), "# a note\n"],
    ids=["a-rule", "a-comment"],
)
def test_a_changed_rules_file_changes_the_classifier_version_only(
    world: World, added: str
) -> None:
    files = world.statement(("GROCER ONE", "-10.00"), ("ZQXV KWJH", "-7.00"))
    world.proposed(files)
    before = world.rows()

    world.rules(RULES + added)
    world.proposed(files)
    after = world.rows()
    for memo, row in after.items():
        assert row["classifier_version"] != before[memo]["classifier_version"]
        assert row["normaliser_version"] == before[memo]["normaliser_version"]
        # Nothing an approval binds to changed.
        assert row["revision"] == before[memo]["revision"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param("max_distance = 0.3", "max_distance = 0.2", id="max_distance"),
        pytest.param("min_margin = 0.5", "min_margin = 0.4", id="min_margin"),
    ],
)
def test_a_changed_threshold_changes_the_classifier_version_only(
    world: World, old: str, new: str
) -> None:
    world.configure(knn=KNN)
    files = world.statement(("ALPHA BAKERY", "-4.00"))
    world.proposed(files)
    before = world.row("ALPHA BAKERY")
    assert old in KNN
    world.configure(knn=KNN.replace(old, new))
    world.proposed(files)
    after = world.row("ALPHA BAKERY")
    assert after["classifier_version"] != before["classifier_version"]
    assert after["revision"] == before["revision"]


def test_a_changed_profile_changes_the_normaliser_version(world: World) -> None:
    """Alone where the token stays the same, and with a new revision where a rule now
    decides the row."""
    files = world.statement(("GROCER ONE", "-10.00"), ("NOISE GROCER", "-7.00"))
    world.proposed(files)
    before = world.rows()
    assert before["NOISE GROCER"]["queue_reason"] == "no-match"

    world.profile("[[rules]]\npattern = '^NOISE '\n")
    world.proposed(files)
    after = world.rows()
    same, found = after["GROCER ONE"], after["NOISE GROCER"]
    assert VERSION.fullmatch(same["normaliser_version"])
    assert same["normaliser_version"] != before["GROCER ONE"]["normaliser_version"]
    assert same == before["GROCER ONE"] | {"normaliser_version": same["normaliser_version"]}
    assert (found["rule_id"], found["normaliser_version"]) == (
        "grocer",
        same["normaliser_version"],
    )
    assert found["revision"] == before["NOISE GROCER"]["revision"] + 1


def test_the_classifier_version_counts_the_code_and_the_half_life(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    disposition = importlib.import_module("autobook.pipeline.disposition")
    files = world.statement(("GROCER ONE", "-10.00"))

    def version() -> tuple[str, str]:
        world.proposed(files)
        number, _, digits = world.row("GROCER ONE")["classifier_version"].partition("-")
        return number, digits

    number, digits = version()
    assert int(number) == disposition.CLASSIFIER_VERSION
    monkeypatch.setattr(disposition, "CLASSIFIER_VERSION", int(number) + 1)
    assert version() == (str(int(number) + 1), digits)
    monkeypatch.setattr(disposition, "HALF_LIFE_DAYS", disposition.HALF_LIFE_DAYS + 1)
    assert version()[1] != digits


# --- 5 and 6. revisions ------------------------------------------------------------------


def test_a_second_run_changes_nothing_and_a_new_target_raises_the_revision(
    world: World,
) -> None:
    files = world.statement(("GROCER ONE", "-10.00"), ("BUNDLE COVER", "-30.00"))
    world.proposed(files)
    first = world.rows()
    world.proposed(files)
    second = world.rows()
    for memo, row in first.items():
        assert {k: v for k, v in row.items() if k != "ts"} == {
            k: v for k, v in second[memo].items() if k != "ts"
        }

    world.rules(rule("grocer", "GROCER", "Expenses:Fun") + BUNDLE)
    world.proposed(files)
    changed = world.row("GROCER ONE")
    assert changed["proposed_account"] == "Expenses:Fun"
    assert changed["revision"] > first["GROCER ONE"]["revision"]
    assert world.row("BUNDLE COVER")["revision"] == first["BUNDLE COVER"]["revision"]


@pytest.mark.parametrize(
    ("memo", "first", "then", "changed"),
    [
        pytest.param(
            "GROCER ONE",
            GROCER,
            rule("grocer", "GROCER", "Expenses:Fun"),
            {"proposed_account"},
            id="account",
        ),
        pytest.param(
            "BUNDLE COVER",
            BUNDLE,
            BUNDLE.replace("1250", "1300"),
            {"proposed_splits"},
            id="split",
        ),
        pytest.param(
            "GROCER ONE",
            GROCER,
            GROCER.replace('"grocer"', '"renamed"'),
            {"rule_id"},
            id="rule-id",
        ),
        pytest.param(
            "GROCER ONE",
            GROCER + rule("other", "GROCER", "Expenses:Fun"),
            GROCER + rule("third", "GROCER", "Expenses:Fun"),
            {"queue_reason"},
            id="queue-reason",
        ),
    ],
)
def test_a_review_of_a_changed_row_cannot_approve_it(
    world: World, memo: str, first: str, then: str, changed: set[str]
) -> None:
    world.rules(first)
    files = world.statement((memo, "-30.00"))
    world.proposed(files)
    shown_row = world.row(memo)
    # A row with nothing proposed needs an account to be approved.
    typed = None if shown_row["method"] else "Expenses:Food"
    stale = marked(world.review(), shown_row, "a", typed)
    world.rules(then)
    world.proposed(files)
    now = world.row(memo)
    assert {c for c in PROPOSAL if now[c] != shown_row[c]} == changed
    assert now["revision"] == shown_row["revision"] + 1

    before = world.snapshot()
    decided = world.decide(stale)
    assert decided.code == 3, decided.err
    assert world.snapshot() == before


@pytest.mark.parametrize(
    ("column", "value", "raised"),
    [
        ("disposition", None, 1),
        ("disposition", "queue", 1),
        ("queue_reason", "no-match", 1),
        ("proposed_account", None, 1),
        ("proposed_account", "Expenses:Fun", 1),
        ("proposed_splits", "[]", 1),
        ("method", None, 1),
        ("method", "llm", 1),
        ("rule_id", "grocer", 1),
        ("confidence", None, 0),
        ("confidence", 0.5, 0),
        ("classifier_version", None, 0),
        ("classifier_version", "1-000000000000", 0),
        ("normaliser_version", None, 0),
        ("normaliser_version", "1-000000000000", 0),
    ],
)
def test_a_column_that_differs_alone_is_put_right(
    world: World, column: str, value: object, raised: int
) -> None:
    """Under a new revision where an approval binds to the column, NULL included."""
    world.configure(knn=KNN)
    files = world.statement(("ALPHA BAKERY", "-4.00"))
    world.proposed(files)
    before = world.row("ALPHA BAKERY")
    assert before[column] != value
    world.sql(f"UPDATE proposals SET {column} = ?", value)  # noqa: S608
    world.proposed(files)
    assert world.row("ALPHA BAKERY") == before | {"revision": before["revision"] + raised}


def test_a_classification_that_fails_takes_the_admission_back(world: World) -> None:
    world.proposed(world.statement(("GROCER ONE", "-10.00")))
    world.sql(
        "CREATE TRIGGER refused BEFORE UPDATE OF disposition ON proposals"
        " BEGIN SELECT RAISE(ABORT, 'refused'); END"
    )
    before = world.snapshot()
    result = world.propose(world.statement(("GROCER TWO", "-11.00"), month=2))
    assert (result.code, result.out) == (2, "")
    assert "nothing was recorded" in result.err
    assert world.snapshot() == before


def test_a_review_of_a_row_without_a_proposal_cannot_approve_its_first(world: World) -> None:
    files = world.statement(("GROCER ONE", "-10.00"))
    world.proposed(files)
    world.forget("GROCER ONE")
    stale = marked(world.review(), world.row("GROCER ONE"), "a", "Expenses:Fun")
    world.proposed(files)
    before = world.snapshot()
    decided = world.decide(stale)
    assert decided.code == 3, decided.err
    assert world.snapshot() == before
    assert world.row("GROCER ONE")["revision"] == 1


# --- 7. what is not classified -----------------------------------------------------------


def test_decided_rows_and_chosen_matches_are_left_as_they_are(world: World) -> None:
    memos = [f"GROCER {w}" for w in ("A", "B", "C", "D", "E", "F", "G", "H", "I")]
    files = world.statement(*[(memo, "-10.00") for memo in memos])
    world.proposed(files)
    statuses = ("approved", "skipped", "rejected", "applied", "unverified")
    for memo, status in zip(memos[:5], statuses, strict=True):
        world.sql("UPDATE proposals SET status = ? WHERE raw_memo = ?", status, memo)
    matched = zip(memos[5:8], ("chosen", "rebound", "search"), strict=True)
    for memo, source in matched:
        world.sql(
            "UPDATE proposals SET disposition = 'match_existing', matched_entry = 'AB-X',"
            " match_source = ? WHERE raw_memo = ?",
            source,
            memo,
        )
    world.sql(
        "UPDATE proposals SET approved_account = 'Expenses:New', approved_splits = '[]',"
        " human_correction = '{}' WHERE raw_memo = ?",
        memos[8],
    )
    before = world.rows()

    world.rules(rule("grocer", "GROCER", "Expenses:Fun"))
    world.proposed(files)
    after = world.rows()
    skipped = memos[statuses.index("skipped")]  # it returns (test_propose_again)
    assert (after[skipped]["status"], after[skipped]["proposed_account"]) == (
        "pending",
        "Expenses:Fun",
    )
    for memo in memos[:7]:
        if memo != skipped:
            assert after[memo] == before[memo], memo
    # The other pending rows are classified, also one with a match the search found, which
    # is searched again: the ledger holds no such entry, so the match goes. No column of a
    # decision is written.
    written = {"proposed_account", "revision", "classifier_version"}
    dropped = {"disposition", "matched_entry", "match_source"}
    for memo, more in ((memos[7], dropped), (memos[8], set())):
        changed = {c for c in after[memo] if after[memo][c] != before[memo][c]}
        assert changed == written | more, memo
        assert after[memo]["proposed_account"] == "Expenses:Fun"


def test_a_stale_mined_rule_still_decides_and_is_not_to_be_pre_marked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No column holds what may be pre-marked, so this reads the engine's own answers."""
    rules = importlib.import_module("autobook.pipeline.rules")
    classify, answers = rules.classify, []

    def watched(*args: Any, **kwargs: Any) -> Any:
        answers.append(classify(*args, **kwargs))
        return answers[-1]

    monkeypatch.setattr(rules, "classify", watched)
    mined = 'created-by = "mined"\nsource = "Assets:Checking"\nsign = "out"\n'
    world.rules(GROCER + mined)
    files = world.statement(("GROCER ONE", "-10.00"), ("GROCER TWO", "-10.00"))

    def pre_markable() -> list[bool]:
        answers.clear()
        world.proposed(files)
        return [answer.pre_markable for answer in answers]

    assert pre_markable() == [False, False]  # no acceptance record
    # What `rules accept` records of a rule it accepts.
    world.sql(
        "INSERT INTO rule_acceptances (rule_id, candidate_id, held_out_coverage,"
        " held_out_correct, min_precision, min_held_out, mined_cutoff, accepted_ts)"
        " VALUES ('grocer', 'C', 5, 5, '0.9', 3, '2025-03-31', '2025-04-01T00:00:00Z')"
    )
    assert pre_markable() == [True, True]
    corrected = marked(world.review(), world.row("GROCER ONE"), "a", "Expenses:Fun")
    assert world.decide(corrected).code == 0
    assert pre_markable() == [False]
    row = world.row("GROCER TWO")
    assert (row["rule_id"], row["proposed_account"]) == ("grocer", "Expenses:Food")


# --- 8 and 9. holds ----------------------------------------------------------------------


def test_a_trade_line_is_queued_for_want_of_a_clearing_account(world: World) -> None:
    world.rules(RULES + trade("broker", "Assets:Checking"))
    world.proposed(world.statement(("SECURITIES ORDER", "-100.00")))
    row = world.row("SECURITIES ORDER")
    assert (row["disposition"], row["queue_reason"]) == ("queue", "no-clearing-account: broker")


def test_every_line_of_a_source_with_two_currencies_is_queued(world: World) -> None:
    world.rules(RULES + trade("broker", "Assets:Multi"))
    world.proposed(
        world.statement(
            ("GROCER ABROAD", "-10.00"),
            ("BUNDLE COVER", "-30.00"),
            ("SECURITIES ORDER", "-100.00"),
            ("ZQXV KWJH", "-7.00"),
            source="Assets:Multi",
        )
    )
    for row in world.rows().values():
        assert (row["disposition"], row["queue_reason"]) == ("queue", MULTI_REASON)
    assert world.row("GROCER ABROAD")["proposed_account"] == "Expenses:Food"
    assert world.row("BUNDLE COVER")["proposed_splits"] is not None
    shown_accounts = [account for _, account in shown(world.review()).values()]
    assert "Expenses:Food" in shown_accounts


def test_a_narrowed_currency_list_hides_no_currency_staging_holds(world: World) -> None:
    world.rules(RULES + rule("over", "OVER", "Assets:Multi"))
    in_usd = world.statement(("GROCER ABROAD", "-10.00"), source="Assets:Multi", currency="USD")
    world.proposed(in_usd)
    world.configure(currencies={"Assets:Multi": ("EUR",)})
    world.proposed(world.statement(("OVER THERE", "-20.00")))

    abroad = world.row("GROCER ABROAD")
    assert (abroad["disposition"], abroad["queue_reason"]) == ("queue", MULTI_REASON)
    assert abroad["proposed_account"] == "Expenses:Food"
    into = world.row("OVER THERE")
    assert (into["disposition"], into["queue_reason"]) == ("out_of_scope", None)


@pytest.mark.parametrize(
    ("lines", "currencies"),
    [
        pytest.param([], {"currency": "USD"}, id="declared"),
        pytest.param([], {"balance_currency": "USD"}, id="balance"),
        pytest.param([("ABROAD", "-1.00")], {"line_currency": "USD"}, id="line"),
    ],
)
def test_each_currency_an_admitted_statement_holds_counts(
    world: World, lines: list[tuple[str, str]], currencies: dict[str, Any]
) -> None:
    """USD is there once only: declared, of the balance, or of the line."""
    world.rules(RULES + rule("over", "OVER", "Assets:Multi"))
    world.proposed(world.statement(*lines, source="Assets:Multi", **currencies))
    world.configure(currencies={"Assets:Multi": ("EUR",)})
    world.proposed(
        world.statement(("GROCER ABROAD", "-10.00"), source="Assets:Multi", month=2),
        world.statement(("OVER THERE", "-20.00")),
    )
    assert world.row("GROCER ABROAD")["queue_reason"] == MULTI_REASON
    into = world.row("OVER THERE")
    assert (into["disposition"], into["queue_reason"]) == ("out_of_scope", None)


def test_a_rejected_statement_adds_no_currency(world: World) -> None:
    """One wrong file does not hold every line of the account it names, and the rows of the
    other files of the call are classified."""
    world.rules(RULES + rule("over", "OVER", "Assets:Checking"))
    result = world.propose(
        world.statement(("GROCER ABROAD", "-1.00"), currency="USD"),
        world.statement(("GROCER ONE", "-10.00"), month=2),
        world.statement(("OVER THERE", "-20.00"), source="Assets:Savings"),
    )
    assert result.code == 7, result.err
    recorded = "SELECT source_account, statement_currency FROM statements WHERE status = ?"
    assert [tuple(row.values()) for row in world.sql(recorded, "rejected")] == [
        ("Assets:Checking", "USD")
    ]
    assert set(world.rows()) == {"GROCER ONE", "OVER THERE"}
    for memo in ("GROCER ONE", "OVER THERE"):
        row = world.row(memo)
        assert (row["disposition"], row["queue_reason"]) == ("create", None)


def test_a_posting_into_a_source_known_only_from_staging_is_held(world: World) -> None:
    world.rules(RULES + rule("over", "OVER", "Assets:Multi"))
    world.proposed(
        world.statement(("GROCER ABROAD", "-1.00"), source="Assets:Multi", currency="USD")
    )
    world.configure("Assets:Checking")
    world.proposed(world.statement(("OVER THERE", "-20.00")))
    row = world.row("OVER THERE")
    assert (row["disposition"], row["queue_reason"]) == ("out_of_scope", None)
    # Every posting of a row out of scope is kept as a split is, a single one too.
    assert legs(row) == [("Assets:Multi", "EUR", "FX leg")]
    assert postings(row) == ((("Assets", "Multi"), 2000),)


@pytest.mark.parametrize(
    ("target", "result"),
    [("Assets:Multi", "two currencies"), ("Assets:Pound", "FX leg")],
)
def test_a_posting_into_a_source_of_other_currencies_is_out_of_scope(
    world: World, target: str, result: str
) -> None:
    world.rules(
        rule("over", "OVER", target) + split_rule("part", "PART", "Expenses:Fees", target)
    )
    world.proposed(world.statement(("OVER THERE", "-20.00"), ("PART THERE", "-20.00")))
    for memo in ("OVER THERE", "PART THERE"):
        row = world.row(memo)
        assert (row["disposition"], row["queue_reason"]) == ("out_of_scope", None)
        assert row["method"] == "rule"
        assert legs(row) == [(target, "EUR", result)]
    assert world.row("OVER THERE")["proposed_account"] is None


def test_a_source_of_another_currency_that_knn_proposes_is_held_too(world: World) -> None:
    """Three transfers to Assets:Pound were approved before the FX-leg gate, which refuses
    that now; kNN learns them. A guess is queued, not out of scope."""
    world.configure(knn=KNN)
    world.proposed(world.statement(*[("KAPPA SEND", f"-{n}.00") for n in (5, 6, 7)]))
    world.sql("UPDATE proposals SET status = 'approved', approved_account = 'Assets:Pound'")

    world.proposed(world.statement(("KAPPA SEND", "-8.00"), month=2))
    row = world.sql("SELECT * FROM proposals WHERE amount = -800")[0]
    assert (row["method"], row["proposed_account"]) == ("knn", "Assets:Pound")
    assert (row["disposition"], row["queue_reason"]) == ("queue", "possible FX leg")
    assert row["confidence"] == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("first", "rest"),
    [("Assets:Pound", "Assets:Multi"), ("Assets:Multi", "Assets:Pound")],
)
def test_of_two_such_sources_each_has_its_own_result(
    world: World, first: str, rest: str
) -> None:
    world.rules(split_rule("part", "PART", first, rest))
    world.proposed(world.statement(("PART THERE", "-20.00")))
    row = world.row("PART THERE")
    assert (row["disposition"], row["queue_reason"]) == ("out_of_scope", None)
    assert legs(row) == [
        ("Assets:Multi", "EUR", "two currencies"),
        ("Assets:Pound", "EUR", "FX leg"),
    ]


@pytest.mark.parametrize("configured", [True, False], ids=["configured", "removed"])
def test_a_transfer_between_sources_of_one_currency_is_not_held(
    world: World, configured: bool
) -> None:
    world.rules(rule("over", "OVER", "Assets:Savings"))
    world.proposed(world.statement(source="Assets:Savings"))
    if not configured:
        world.configure("Assets:Checking")
    world.proposed(world.statement(("OVER THERE", "-20.00")))
    row = world.row("OVER THERE")
    assert (row["disposition"], row["queue_reason"]) == ("create", None)


@pytest.mark.parametrize(
    ("opened", "reason"),
    [
        pytest.param(
            "2020-01-01 open Assets:Checking EUR\n2026-01-02 close Assets:Checking\n",
            "the source account is not open on the line's date",
            id="closed",
        ),
        pytest.param(
            "2026-01-04 open Assets:Checking EUR\n",
            "the source account is not open on the line's date",
            id="opened-later",
        ),
        pytest.param(
            "2020-01-01 open Assets:Checking USD\n",
            "the source account does not declare the line's currency",
            id="other-currency",
        ),
        pytest.param(
            "2020-01-01 open Assets:Checking\n",
            "the source account does not declare the line's currency",
            id="no-currency",
        ),
    ],
)
def test_a_source_account_the_ledger_changed_since_admission_is_checked_again(
    world: World, opened: str, reason: str
) -> None:
    """The statement is not admitted again, so only classification can see the change. A line
    on the day the account closes is still good."""
    files = world.statement(
        ("GROCER ONE", "-10.00"),
        ("GROCER TWO", "-11.00"),
        ("BUNDLE COVER", "-30.00"),
    )
    world.proposed(files)
    before = world.rows()
    assert {row["queue_reason"] for row in before.values()} == {None}

    line = "2020-01-01 open Assets:Checking EUR\n"
    world.ledger.write_text(ACCOUNTS.replace(line, opened), encoding="utf-8")
    world.proposed(files)
    held = world.rows()
    good = {"GROCER ONE", "GROCER TWO"} if "close" in opened else set()
    for memo, row in held.items():
        expected = ("create", None) if memo in good else ("queue", reason)
        assert (row["disposition"], row["queue_reason"]) == expected
        assert row["proposed_account"] == before[memo]["proposed_account"]
        assert row["proposed_splits"] == before[memo]["proposed_splits"]

    world.write_ledger()
    world.proposed(files)
    assert {row["queue_reason"] for row in world.rows().values()} == {None}


# A row that its source account cannot book is matched with nothing (#373).

CHECKING = "2020-01-01 open Assets:Checking EUR\n"
CLOSED = CHECKING + "2026-01-02 close Assets:Checking\n"
NOT_OPEN = "the source account is not open on the line's date"
NO_CURRENCY = "the source account does not declare the line's currency"
# Two other lines, so that the line after them is dated 3 January.
EARLIER = (("CORNER SHOP", "-1.00"), ("PAPER SHOP", "-2.00"))


def booked_by_hand(world: World, opened: str, *paid: tuple[str, str]) -> None:
    """The ledger with ``opened`` as what opens and closes Assets:Checking, and a payment of
    10.00 from it for each of ``paid``, a day and a destination. No history, so that the
    account can open late."""
    entries = [
        f'{day} * "BY HAND"\n  Assets:Checking  -10.00 EUR\n  {target}  10.00 EUR\n'
        for day, target in paid
    ]
    world.ledger.write_text(
        ACCOUNTS.replace(CHECKING, opened) + "\n".join(entries), encoding="utf-8"
    )


def matched(row: dict[str, Any]) -> tuple[str, str | None, bool]:
    """A row's disposition, its reason and whether it has a match."""
    return row["disposition"], row["queue_reason"], row["matched_entry"] is not None


@pytest.mark.parametrize(
    ("opened", "reason"),
    [
        pytest.param(CLOSED, NOT_OPEN, id="closed"),
        pytest.param("2020-01-01 open Assets:Checking\n", NO_CURRENCY, id="no-currency"),
    ],
)
def test_a_source_account_that_cannot_book_the_line_takes_no_match(
    world: World, opened: str, reason: str
) -> None:
    files = world.statement(*EARLIER, ("GROCER", "-10.00"))
    world.proposed(files)
    assert matched(world.row("GROCER")) == ("create", None, False)

    booked_by_hand(world, opened, ("2026-01-01", "Expenses:Food"))
    world.proposed(files)
    held = world.row("GROCER")
    assert matched(held) == ("queue", reason, False)
    assert (held["match_source"], held["proposed_account"]) == (None, "Expenses:Food")
    # And an `a` does not approve it.
    decided = world.decide(marked(world.review(), held, "a"))
    assert decided.code == 0, decided.err
    assert world.row("GROCER")["status"] == "pending"

    # Once the ledger is put back, the row is matched again.
    booked_by_hand(world, CHECKING, ("2026-01-01", "Expenses:Food"))
    world.proposed(files)
    assert matched(world.row("GROCER")) == ("match_existing", None, True)


def test_a_line_on_the_day_the_source_account_closes_is_still_matched(world: World) -> None:
    files = world.statement(*EARLIER, ("GROCER", "-10.00"))
    world.proposed(files)
    booked_by_hand(
        world,
        CHECKING + "2026-01-03 close Assets:Checking\n",
        ("2026-01-01", "Expenses:Food"),
    )
    world.proposed(files)
    assert matched(world.row("GROCER")) == ("match_existing", None, True)


def test_a_line_that_cannot_be_booked_takes_the_entry_from_no_later_one(world: World) -> None:
    files = world.statement(
        ("GROCER ONE", "-10.00"), ("PAPER SHOP", "-2.00"), ("GROCER TWO", "-10.00")
    )
    world.proposed(files)
    booked_by_hand(
        world, "2026-01-02 open Assets:Checking EUR\n", ("2026-01-02", "Expenses:Food")
    )
    world.proposed(files)
    assert matched(world.row("GROCER ONE")) == ("queue", NOT_OPEN, False)
    assert matched(world.row("GROCER TWO")) == ("match_existing", None, True)


def test_a_kept_edit_of_a_source_account_that_is_closed_is_not_matched(world: World) -> None:
    """It is still told of the entry that moves what was typed."""
    files = world.statement(*EARLIER, ("GROCER", "-10.00"))
    world.proposed(files)
    # `s` keeps what was typed, and the next `propose` returns the row to pending with it.
    typed = marked(world.review(), world.row("GROCER"), "s", "Expenses:Fees")
    decided = world.decide(typed)
    assert decided.code == 0, decided.err
    world.proposed(files)
    assert world.row("GROCER")["proposed_account"] == "Expenses:Fees"

    booked_by_hand(world, CLOSED, ("2026-01-01", "Expenses:Fees"))
    world.proposed(files)
    held = world.row("GROCER")
    told = "the ledger already holds an entry of this amount that moves the typed account"
    assert matched(held) == ("queue", f"{NOT_OPEN}; {told}", False)
    assert held["proposed_account"] == "Expenses:Fees"


def test_a_row_that_cannot_be_booked_is_not_told_of_an_ambiguous_match(world: World) -> None:
    files = world.statement(*EARLIER, ("GROCER", "-10.00"))
    world.proposed(files)
    booked_by_hand(
        world, CLOSED, ("2026-01-01", "Expenses:Food"), ("2026-01-02", "Expenses:Food")
    )
    world.proposed(files)
    assert matched(world.row("GROCER")) == ("queue", NOT_OPEN, False)


# --- 10. a source that left the configuration ---------------------------------------------


def test_the_rows_of_a_removed_source_are_queued_and_come_back(world: World) -> None:
    files = world.statement(("GROCER ONE", "-10.00"), source="Assets:Savings")
    world.proposed(files)
    before = world.row("GROCER ONE")

    world.configure("Assets:Checking")
    world.proposed(files)
    held = world.row("GROCER ONE")
    changed = {"disposition", "queue_reason", "revision"}
    assert {c for c in held if held[c] != before[c]} == changed
    assert held["disposition"] == "queue"
    assert held["queue_reason"] == "the source account is not configured"
    assert held["revision"] == before["revision"] + 1

    # It keeps the proposal it has, whatever the rules say meanwhile.
    world.rules(rule("grocer", "GROCER", "Expenses:Fun"))
    world.proposed(files)
    assert world.row("GROCER ONE") == held

    world.configure()
    world.proposed(files)
    back = world.row("GROCER ONE")
    assert (back["disposition"], back["queue_reason"]) == ("create", None)
    assert back["proposed_account"] == "Expenses:Fun"
    assert back["revision"] == held["revision"] + 1


def test_a_removed_source_keeps_what_knn_proposed_from_its_history(world: World) -> None:
    world.configure(knn=KNN)
    files = world.statement(("DELTA CLUB", "-9.00"), source="Assets:Savings")
    world.proposed(files)
    before = world.row("DELTA CLUB")
    assert (before["method"], before["proposed_account"]) == ("knn", "Expenses:Fun")

    world.configure("Assets:Checking", knn=KNN)
    world.proposed(files)
    held = world.row("DELTA CLUB")
    assert held["queue_reason"] == "the source account is not configured"
    for column in PROPOSAL[2:]:
        assert held[column] == before[column]


def test_a_removed_source_with_two_currencies_is_told_as_removed(world: World) -> None:
    """With a proposal, with none, and as an older ``propose`` staged it: that the source
    is not configured comes before its currencies."""
    memos = ("GROCER ONE", "ZQXV KWJH", "GROCER TWO")
    files = world.statement(*[(memo, "-10.00") for memo in memos], source="Assets:Multi")
    # Staging holds both currencies, so the source has two without its configuration.
    world.proposed(files, world.statement(source="Assets:Multi", currency="USD", month=2))
    assert {world.row(memo)["queue_reason"] for memo in memos} == {MULTI_REASON}
    world.forget("GROCER TWO")

    world.configure("Assets:Checking")
    world.proposed(files)
    for memo in memos:
        row = world.row(memo)
        assert row["disposition"] == "queue"
        assert row["queue_reason"] == "the source account is not configured"
    assert world.row("GROCER ONE")["proposed_account"] == "Expenses:Food"
    assert world.row("ZQXV KWJH")["proposed_account"] is None
    first = world.row("GROCER TWO")
    assert (first["proposed_account"], first["rule_id"]) == ("Expenses:Food", "grocer")


# --- 11. what is refused before the ledger loads ------------------------------------------


def _bad_rules(world: World) -> None:
    world.rules('[[rule]]\nid = "broken"\n')


def _public_rules(world: World) -> None:
    world.rules_file.chmod(0o644)


def _dangling_rules(world: World) -> None:
    world.rules_file.unlink()
    world.rules_file.symlink_to(world.root / "nowhere")


def _rules_out_of_reach(world: World) -> None:
    world.rules_file.unlink()
    world.rules_file.parent.rmdir()
    world.rules_file.parent.write_text("a file, where the directory should be", "utf-8")


def _profile(text: str) -> Any:
    return lambda world: world.profile(text)


def _knn(text: str, header: str = "[knn]") -> Any:
    return lambda world: world.configure(knn=f"{header}\n{text}")


_NESTED = "[" * 5000


faulty = pytest.mark.parametrize(
    ("spoil", "named"),
    [
        pytest.param(_bad_rules, "rule[1]", id="rules"),
        pytest.param(_public_rules, "rules file", id="rules-mode"),
        pytest.param(_dangling_rules, "rules file", id="rules-dangling"),
        pytest.param(_rules_out_of_reach, "rules file", id="rules-out-of-reach"),
        # The normaliser's own words name the file, and quote this key.
        pytest.param(_profile("'ZQXV-PATTERN' = 1\n"), "normaliser", id="normaliser"),
        pytest.param(_profile(f"rules = {_NESTED}"), "normaliser", id="normaliser-nested"),
        pytest.param(
            _profile("[[rules]]\npattern = 'A{99999999999}'\n"),
            "normaliser",
            id="normaliser-repeat",
        ),
        pytest.param(_knn("max_distance = 0.3\n"), "min_margin", id="one-key"),
        pytest.param(_knn("min_margin = 0.5\n"), "max_distance", id="the-other-key"),
        pytest.param(
            _knn("max_distance = 'ZQXV'\nmin_margin = 0.5\n"), "max_distance", id="text"
        ),
        pytest.param(_knn("max_distance = 0.3\nmin_margin = true\n"), "min_margin", id="bool"),
        pytest.param(
            _knn("max_distance = false\nmin_margin = 0.5\n"), "max_distance", id="false"
        ),
        pytest.param(
            _knn("max_distance = -7.25\nmin_margin = 0.5\n"), "max_distance", id="distance-low"
        ),
        pytest.param(
            _knn("max_distance = 1\nmin_margin = 0.5\n"), "max_distance", id="distance-1"
        ),
        pytest.param(_knn("max_distance = nan\nmin_margin = 0.5\n"), "max_distance", id="nan"),
        pytest.param(_knn("max_distance = 0.3\nmin_margin = 0\n"), "min_margin", id="margin-0"),
        pytest.param(
            _knn("max_distance = 0.3\nmin_margin = 7.25\n"), "min_margin", id="margin-high"
        ),
        pytest.param(
            _knn("max_distance = 0.3\nmin_margin = nan\n"), "min_margin", id="margin-nan"
        ),
        pytest.param(
            _knn("max_distance = 0.3\nmin_margin = 0.5\nmetric = 'ZQXV'\n"),
            "[knn]: unknown key metric",
            id="another-key",
        ),
        pytest.param(
            _knn("max_distance = 0.3\nmin_margin = 0.5\n", "[[knn]]"), "[knn]", id="a-list"
        ),
        # A number and a nesting the TOML reader itself refuses, so no key is known yet.
        pytest.param(
            _knn(f"max_distance = {'9' * 5000}\nmin_margin = 0.5\n"), "TOML", id="too-long"
        ),
        pytest.param(_knn(f"max_distance = {_NESTED}"), "TOML", id="too-deep"),
    ],
)


@faulty
def test_a_faulty_input_exits_2_before_the_ledger_loads(
    world: World, spoil: Any, named: str
) -> None:
    files = world.statement(("GROCER ONE", "-10.00"))
    world.proposed(files)
    before = world.snapshot()
    spoil(world)
    world.ledger.write_text("this is no ledger\n", encoding="utf-8")

    result = world.propose(files, world.statement(("GROCER TWO", "-11.00"), month=2))
    assert (result.code, result.out) == (2, "")
    assert named in result.err
    assert "load error" not in result.err
    # Nothing of a row, and no value of the file at fault.
    for value in ("GROCER", "SYNTHETIC SHOP", "Expenses", "Assets", "10.00", "ZQXV", "7.25"):
        assert value not in result.err
    assert str(world.root) not in result.err
    assert world.snapshot() == before


@faulty
def test_a_faulty_input_does_not_upgrade_an_older_store(
    world: World, spoil: Any, named: str
) -> None:
    files = world.statement(("GROCER ONE", "-10.00"))
    world.proposed(files)
    # The store as version 4 left it: version 5 adds this table, version 6 two columns.
    world.sql("ALTER TABLE proposals DROP COLUMN fx_gate")
    world.sql("ALTER TABLE proposals DROP COLUMN match_held")
    world.sql("DROP TABLE owned_file")
    world.sql("PRAGMA user_version = 4")
    before = world.store.read_bytes()
    spoil(world)
    result = world.propose(files)
    assert result.code == 2
    assert named in result.err
    assert world.store.read_bytes() == before


@faulty
def test_a_faulty_input_makes_no_store(world: World, spoil: Any, named: str) -> None:
    spoil(world)
    result = world.propose(world.statement(("GROCER ONE", "-10.00")))
    assert result.code == 2
    assert named in result.err
    assert not world.store.parent.exists()


# --- 11a. the rules file is read again under the staging lock (#361) -----------------------


def _once_the_lock_is_held(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]
) -> list[bool]:
    """Run ``change`` in the next staging transaction, once ``BEGIN IMMEDIATE`` has
    succeeded and before the body of the transaction runs: what another run did to the
    rules file between ``propose``'s first read and the lock. The list returned is empty
    until it has run."""
    staging = importlib.import_module("autobook.staging")
    transaction = staging.Store.transaction
    ran: list[bool] = []

    @contextlib.contextmanager
    def changed(store: Any) -> Iterator[Any]:
        with transaction(store) as held:
            if not ran:
                ran.append(True)
                change()
            yield held

    monkeypatch.setattr(staging.Store, "transaction", changed)
    return ran


@pytest.mark.parametrize(
    ("before", "after", "decided"),
    [
        pytest.param(RULES, BUNDLE, ("queue", "no-match", None, None), id="a-rule-lost"),
        pytest.param(
            BUNDLE, RULES, ("create", None, "Expenses:Food", "grocer"), id="a-rule-gained"
        ),
    ],
)
def test_the_rules_file_as_it_stands_under_the_lock_decides(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    before: str,
    after: str,
    decided: tuple[str, str | None, str | None, str | None],
) -> None:
    columns = ("disposition", "queue_reason", "proposed_account", "rule_id")
    world.rules(before)
    ran = _once_the_lock_is_held(monkeypatch, lambda: world.rules(after))

    world.proposed(world.statement(("GROCER ONE", "-10.00")))

    assert ran
    first = world.row("GROCER ONE")
    assert tuple(first[c] for c in columns) == decided
    # A run on the file as it now stands stores what this one stored, the version included.
    world.again()
    assert world.row("GROCER ONE") == first


@pytest.mark.parametrize("ledger_loads", [True, False], ids=["ledger", "no-ledger"])
@pytest.mark.parametrize(
    "spoil", [_bad_rules, _public_rules, _dangling_rules, _rules_out_of_reach]
)
def test_a_rules_file_refused_under_the_lock_records_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, spoil: Any, ledger_loads: bool
) -> None:
    staging = importlib.import_module("autobook.staging")
    staging.open_store().close()
    empty = world.snapshot()
    files = world.statement(("GROCER ONE", "-10.00"))
    if not ledger_loads:
        world.ledger.write_text("this is no ledger\n", encoding="utf-8")
    ran = _once_the_lock_is_held(monkeypatch, lambda: spoil(world))

    late = world.propose(files)

    assert ran
    assert (late.code, late.out) == (2, "")
    # No statement, row, hold or owned-file binding.
    assert world.snapshot() == empty
    # The reason is the one given for such a file at the first read, which the next run
    # makes; the rules file's, whether the ledger loads or not.
    early = world.propose(files)
    assert (early.code, late.err) == (2, early.err)
    assert "rules file" in late.err or "rule[1]" in late.err
    assert "load error" not in late.err


# --- 12. the review file ------------------------------------------------------------------


def test_the_review_file_lists_every_row_with_its_proposal_marked_open(world: World) -> None:
    # A guess into an account of another currency: queued, so it is listed.
    world.rules(RULES + rule("over", "OVER", "Assets:Pound") + "auto = false\n")
    world.proposed(
        world.statement(
            ("GROCER ONE", "-10.00"),
            ("BUNDLE COVER", "-30.00"),
            ("OVER THERE", "-20.00"),
            ("ZQXV KWJH", "-7.00"),
        )
    )
    text = world.review()
    lines = shown(text)
    expected = {
        "GROCER ONE": "Expenses:Food",
        "BUNDLE COVER": "(split)",
        "OVER THERE": "Assets:Pound",
        "ZQXV KWJH": "(none)",
    }
    for memo, account in expected.items():
        proposal = world.row(memo)["proposal_id"]
        found = [value for row_id, value in lines.items() if proposal.endswith(row_id)]
        assert found == [("?", account)], memo
    assert "Expenses:Insurance:A" in text
    assert "Expenses:Insurance:B" in text


# --- 13. a standard descriptor closed -----------------------------------------------------

# Records where descriptor 1 points as the ledger loads, once for each load, and writes to it.
WATCHING_PLUGIN = """\
import os

__plugins__ = ["watch"]


def watch(entries, options_map):
    with open(os.environ["WATCHED"], "a", encoding="utf-8") as found:
        found.write(os.readlink("/proc/self/fd/1") + "\\n")
    os.write(1, b"a plugin's own words")
    return entries, []
"""

RUN = "from autobook.cli import main; raise SystemExit(main())"


@pytest.mark.parametrize(
    ("run", "closed", "report"),
    [
        pytest.param(RUN, "2>&-", "file 1: admitted\n", id="error"),
        pytest.param(RUN, ">&-", "", id="output"),
        pytest.param(RUN, "<&- >&-", "", id="input-and-output"),
        pytest.param(RUN, ">&- 2>&-", "", id="output-and-error"),
        pytest.param("import os; os.close(1); " + RUN, "", "", id="output-by-the-caller"),
    ],
)
def test_with_a_standard_descriptor_closed_the_rows_are_classified(
    world: World, run: str, closed: str, report: str
) -> None:
    """The report is all of standard output. What a plugin writes there goes to standard
    error, or to /dev/null where that is closed: never to a library that an import left
    open at the closed descriptor, which would refuse it and fail the load."""
    (world.root / "watching_plugin.py").write_text(WATCHING_PLUGIN, encoding="utf-8")
    ledger = world.ledger.read_text(encoding="utf-8")
    world.ledger.write_text('plugin "watching_plugin"\n' + ledger, encoding="utf-8")
    files = world.statement(("GROCER ONE", "-10.00"))
    watched, out, err = (world.root / name for name in ("watched", "out", "err"))
    argv = [sys.executable, "-c", run, "propose", "--config", str(world.config), files]
    with out.open("wb") as to_out, err.open("wb") as to_err:
        done = subprocess.run(  # noqa: S603 - this interpreter and our own arguments
            ["/bin/sh", "-c", f"{shlex.join(argv)} {closed}"],
            env=dict(
                os.environ,
                PYTHONPATH=os.pathsep.join([str(world.root), *(p for p in sys.path if p)]),
                WATCHED=str(watched),
            ),
            stdin=subprocess.DEVNULL,
            stdout=to_out,
            stderr=to_err,
            check=False,
            timeout=60,
        )
    said = err.read_text(encoding="utf-8")
    assert (done.returncode, out.read_text(encoding="utf-8")) == (0, report), said
    assert world.row("GROCER ONE")["rule_id"] == "grocer"
    aside = os.devnull if "2>&-" in closed else str(err)
    assert watched.read_text(encoding="utf-8") == f"{aside}\n"  # and one load
    if "2>&-" in closed:
        assert said == ""
    else:
        assert "a plugin's own words" in said
        # Standard output is closed, and its owner is told.
        assert "cannot write to standard output" in said
