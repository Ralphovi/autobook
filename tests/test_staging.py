"""Dedup, overlap and the staging schema, through ``autobook propose`` (proposal 0005
sections 4.1, 4.6 rule 7, 5, 8 and 11).

The world (``config.toml``, ledger and store, all in ``tmp_path``) is
``tests/test_admission.py``'s, with three accounts added; every statement is built by
``tests/fixtures/synthetic/ofx_builder.py``, and the store is read back with the standard
library's ``sqlite3``. Everything is invented. Nothing of Autobook is imported at module
scope.
"""

from __future__ import annotations

import importlib
import json
import sqlite3
from typing import Any

import pytest

from tests import test_admission as base
from tests.fixtures.synthetic import ofx_builder as b

World = base.World
checksum = base.checksum
records = base.records
# Assigned, not imported by name: pytest finds the fixtures in this module's namespace.
descriptor_1_restored = base.descriptor_1_restored

INCOMPLETE = "overlap with an admitted statement is incomplete"
CONFLICTING_LINE = "conflicting line for a known bank ID"
SAME_ORIGINAL = "already admitted from the same original statement"

# Beside test_admission's: a source with synthesised IDs in EUR and GBP, one with
# bank-supplied IDs in EUR and USD, and a periodless one with bank-supplied IDs.
ACCOUNTS = """\
2020-01-01 open Assets:Pounds EUR,GBP
2020-01-01 open Assets:Banked EUR,USD
2020-01-01 open Assets:Chained EUR
"""
SOURCES = """
[[sources]]
account = ["Assets", "Pounds"]
kind = "bank"
bankid = "121000"
acctid = "ACCT-0012"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR", "GBP"]

[[sources]]
account = ["Assets", "Banked"]
kind = "bank"
bankid = "131000"
acctid = "ACCT-0013"
accttype = "CHECKING"
ids = "bank"
currencies = ["EUR", "USD"]

[[sources]]
account = ["Assets", "Chained"]
kind = "bank"
bankid = "141000"
acctid = "ACCT-0014"
accttype = "CHECKING"
ids = "bank"
currencies = ["EUR"]
periodless = true
"""

MULTI = base.MULTI  # Assets:Multi, EUR and USD, synthesised
POUNDS = {"bankid": "121000", "acctid": "ACCT-0012"}
BANKED = {"bankid": "131000", "acctid": "ACCT-0013"}
CHAINED = {"bankid": "141000", "acctid": "ACCT-0014"}


@pytest.fixture
def world(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> World:
    base._environment(tmp_path, monkeypatch)
    made = World(tmp_path, monkeypatch, capsys)
    (tmp_path / "ledger.beancount").write_text(base.LEDGER + ACCOUNTS, encoding="utf-8")
    made.write_config(extra=SOURCES)
    return made


# --- statements ---------------------------------------------------------------------------


def txn(day: str, amount: str, memo: str | None = None, **kw: Any) -> b.Txn:
    """A line. Its ``FITID`` is what a converter would synthesise from it."""
    memo = f"synthetic {day} {amount}" if memo is None else memo
    return b.Txn(kw.pop("fitid", f"H-{day}-{amount}"), day, amount, memo=memo, **kw)


def st(start: str, end: str, *txns: b.Txn, balance: str | None = None, **kw: Any) -> bytes:
    """A statement of Assets:Checking (or of the account ``kw`` names)."""
    return b.ofx(b.Stmt(start=start, end=end, balance=balance, txns=list(txns), **kw))


def exported_again(data: bytes) -> bytes:
    """The same statement exported at another time: only ``DTSERVER`` differs."""
    again = data.replace(
        b"<DTSERVER>20260201000000</DTSERVER>", b"<DTSERVER>20260405000000</DTSERVER>"
    )
    assert checksum(again) != checksum(data)
    return again


RENT = txn("20260303", "-50.00")
SHOP = txn("20260326", "-10.00")
CAFE = txn("20260328", "-5.00")
APRIL = txn("20260405", "-7.00")

MARCH = st("20260301", "20260331", RENT, SHOP, CAFE, balance="935.00")


def late_march(*txns: b.Txn, **kw: Any) -> bytes:
    """25 March to 30 April: it shares the last week with ``MARCH``."""
    return st("20260325", "20260430", *txns, **kw)


# --- reading the store ----------------------------------------------------------------------


def propose(world: World, data: bytes, **kw: Any) -> str | None:
    """Hand ``data`` over on its own; its reason, None if it was admitted. A rejected
    one stages nothing and exits 7."""
    before = world.query("SELECT * FROM proposals ORDER BY proposal_id")
    path = world.put(data)
    originals = kw.pop("original", None)
    producer = kw.pop("producer", None)
    result = world.propose(
        path,
        originals=None if originals is None else records((originals, path)),
        producers=() if producer is None else ((path, producer),),
        as_json=True,
    )
    [entry] = json.loads(result.out)
    reason: str | None = entry["reason"]
    row = world.statement(data)
    assert (row["status"], row["reason"]) == (entry["status"], entry["reason"])
    if entry["status"] == "rejected":
        assert result.code == 7, result.err
        assert world.staged(data) == (0, 0)
        assert world.query("SELECT * FROM proposals ORDER BY proposal_id") == before
    else:
        assert (entry["status"], result.code) == ("admitted", 0), result.err
    return reason


def admit(world: World, *files: bytes) -> None:
    for data in files:
        assert propose(world, data) is None


def keys(world: World, data: bytes) -> list[str]:
    """The proposal each line of an admitted statement is, in the statement's order."""
    rows = world.query(
        "SELECT p.proposal_id FROM statement_lines l JOIN proposals p"
        " ON p.source_account = l.source_account AND p.line_key = l.line_key"
        " WHERE l.statement_checksum = ? ORDER BY l.ordinal",
        checksum(data),
    )
    return [row["proposal_id"] for row in rows]


def proposals(world: World) -> int:
    return len(world.query("SELECT * FROM proposals"))


# --- 1. the issue's two cases -----------------------------------------------------------------


def test_the_same_statement_exported_twice_stages_each_line_once(world: World) -> None:
    admit(world, MARCH)
    staged = world.query("SELECT * FROM proposals ORDER BY proposal_id")

    again = exported_again(MARCH)
    assert propose(world, again) is None

    assert world.query("SELECT * FROM proposals ORDER BY proposal_id") == staged
    assert len(keys(world, MARCH)) == 3
    assert keys(world, again) == keys(world, MARCH)
    assert len(world.query("SELECT * FROM statement_lines")) == 6
    assert world.statement(again)["status"] == "admitted"


def test_an_overlapping_statement_reuses_the_lines_of_the_shared_days(world: World) -> None:
    admit(world, MARCH)
    newer = late_march(SHOP, CAFE, APRIL)
    admit(world, newer)
    assert proposals(world) == 4
    assert keys(world, newer)[:2] == keys(world, MARCH)[1:]


@pytest.mark.parametrize(
    "changed",
    [
        txn("20260328", "-5.01", CAFE.memo),
        txn("20260329", "-5.00", CAFE.memo),
        txn("20260328", "-5.00", CAFE.memo, name="ANOTHER SYNTHETIC SHOP"),
        txn("20260328", "-5.00", "synthetic other memo"),
    ],
    ids=["amount", "date", "name", "memo"],
)
def test_one_changed_line_in_the_overlap_rejects(world: World, changed: b.Txn) -> None:
    admit(world, MARCH)
    assert propose(world, late_march(SHOP, changed, APRIL)) == INCOMPLETE


# --- 2. count-aware, both ways, per currency ------------------------------------------------

TWICE = st("20260301", "20260331", CAFE, CAFE)


def test_two_identical_lines_match_two_staged_rows(world: World) -> None:
    admit(world, TWICE)
    assert proposals(world) == 2
    again = late_march(CAFE, CAFE)
    admit(world, again)
    assert proposals(world) == 2
    assert sorted(keys(world, again)) == sorted(keys(world, TWICE))
    assert len(set(keys(world, again))) == 2


@pytest.mark.parametrize(
    "lines",
    [[CAFE, CAFE, CAFE], [CAFE], [], [CAFE, CAFE, SHOP]],
    ids=["three-for-two", "one-for-two", "none-for-two", "an-extra-line"],
)
def test_another_count_in_the_overlap_rejects(world: World, lines: list[b.Txn]) -> None:
    admit(world, TWICE)
    assert propose(world, late_march(*lines)) == INCOMPLETE


def test_repeats_outside_the_shared_days_are_new_lines(world: World) -> None:
    admit(world, TWICE)
    admit(world, late_march(CAFE, CAFE, APRIL, APRIL))
    assert proposals(world) == 4


def test_the_same_number_in_another_currency_is_a_different_line(world: World) -> None:
    admit(world, st("20260301", "20260331", CAFE, **MULTI))
    in_usd = txn("20260328", "-5.00", currency="USD")
    assert propose(world, late_march(in_usd, **MULTI)) == INCOMPLETE
    dollars = st("20260301", "20260331", CAFE, **MULTI, curdef="USD")
    admit(world, dollars)
    assert proposals(world) == 2


@pytest.mark.parametrize("first", ["EUR", "GBP"])
def test_separate_currency_statements_of_one_month_are_both_admitted(
    world: World, first: str
) -> None:
    euros = st("20260301", "20260331", SHOP, balance="90.00", **POUNDS)
    pounds = st("20260301", "20260331", SHOP, balance="40.00", curdef="GBP", **POUNDS)
    world.book("Assets:Pounds", "100.00")  # what each of the two opens with
    world.book("Assets:Pounds", "50.00", "GBP")
    admit(world, *((euros, pounds) if first == "EUR" else (pounds, euros)))
    assert proposals(world) == 2
    assert set(keys(world, euros)).isdisjoint(keys(world, pounds))


# A line in USD on a statement in EUR: it only observes USD. A statement in USD carries it.
SEEN = txn("20260328", "-5.00", currency="USD")
HELD = txn("20260328", "-5.00")
EURO = txn("20260310", "-1.00")


def observing(*txns: b.Txn, **kw: Any) -> bytes:
    return st("20260301", "20260331", *txns, **MULTI, **kw)


def carrying(*txns: b.Txn, **kw: Any) -> bytes:
    return st("20260301", "20260331", *txns, **MULTI, curdef="USD", **kw)


def test_an_observed_line_in_the_carrying_statement_is_that_line(world: World) -> None:
    dollars = carrying(HELD, txn("20260329", "-2.00"))
    euros = observing(EURO, SEEN)
    admit(world, dollars, euros)
    assert proposals(world) == 3
    assert keys(world, euros)[1] == keys(world, dollars)[0]


def test_a_carrying_statement_that_holds_the_observed_line_reuses_it(world: World) -> None:
    euros = observing(EURO, SEEN)
    dollars = carrying(HELD, txn("20260329", "-2.00"))
    admit(world, euros, dollars)
    assert proposals(world) == 3
    assert keys(world, dollars)[0] == keys(world, euros)[1]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (carrying(HELD), observing(txn("20260327", "-3.00", currency="USD"))),
        (carrying(HELD), observing(SEEN, SEEN)),
        (observing(SEEN), carrying()),
        (observing(SEEN), carrying(txn("20260328", "-5.01"))),
        (observing(SEEN, SEEN), carrying(HELD)),
    ],
    ids=[
        "carrier-first-lacks-it",
        "carrier-first-has-one-of-two",
        "observer-first-carrier-lacks-it",
        "observer-first-carrier-differs",
        "observer-first-carrier-has-one-of-two",
    ],
)
def test_an_observed_line_the_carrying_statement_lacks_rejects(
    world: World, first: bytes, second: bytes
) -> None:
    admit(world, first)
    assert propose(world, second) == INCOMPLETE


def _usd(day: str, amount: str = "-5.00") -> b.Txn:
    return txn(day, amount, currency="USD")


def usd_proposals(world: World) -> int:
    return len(world.query("SELECT * FROM proposals WHERE currency = 'USD'"))


@pytest.mark.parametrize("swapped", [False, True], ids=["one-order", "the-other"])
@pytest.mark.parametrize(
    ("one", "other"),
    [
        (observing(EURO, SEEN), exported_again(observing(EURO, SEEN))),
        (observing(EURO, SEEN), observing(EURO, _usd("20260327"))),
        # Only one of the two lines is on a day both cover.
        (observing(SEEN), st("20260325", "20260430", _usd("20260405"), **MULTI)),
        # Neither line is on a day both cover.
        (observing(_usd("20260305")), st("20260325", "20260430", _usd("20260405"), **MULTI)),
        # Only one of them observes USD, and nothing carries it: no statement holds
        # the observed line, so nothing shows it is not one the other will have.
        (observing(EURO, SEEN), observing(EURO)),
    ],
    ids=[
        "the-same-line",
        "another-line",
        "a-line-of-one-on-the-shared-days",
        "nothing-on-the-shared-days",
        "one-observes",
    ],
)
def test_where_neither_carries_a_currency_any_line_of_it_rejects(
    world: World, one: bytes, other: bytes, swapped: bool
) -> None:
    first, second = (other, one) if swapped else (one, other)
    admit(world, first)
    held = usd_proposals(world)
    assert propose(world, second) == INCOMPLETE
    # The rejected statement staged no USD line, nor any other (``propose`` checks).
    assert usd_proposals(world) == held


def test_where_neither_carries_a_currency_a_carrier_holding_its_line_settles_it(
    world: World,
) -> None:
    # The USD statement holds the line the EUR one observes: it is one line, whatever
    # export of the EUR statement comes next.
    dollars = carrying(HELD)
    euros = observing(EURO, SEEN)
    admit(world, dollars, euros)
    again = exported_again(euros)
    assert propose(world, again) is None
    assert usd_proposals(world) == 1
    assert keys(world, again) == keys(world, euros)
    assert keys(world, again)[1] == keys(world, dollars)[0]


def test_an_observed_line_a_carrier_holds_rejects_no_statement_without_one(
    world: World,
) -> None:
    # March observes a USD line on the 5th, which a USD statement holds; the next EUR
    # statement has no USD line at all.
    on_the_fifth = _usd("20260305")
    admit(world, carrying(on_the_fifth), observing(EURO, on_the_fifth))
    newer = st("20260325", "20260430", APRIL, **MULTI)
    assert propose(world, newer) is None
    assert usd_proposals(world) == 1


def test_a_missing_statement_is_counted_from_the_first_day_not_yet_covered(
    world: World,
) -> None:
    # 4 January is covered by nothing, but lies before a day an admitted statement
    # already covers: the newcomer's first new day, the 11th, follows on the 10th.
    later = st("20260105", "20260110")
    earlier = st("20260101", "20260103")
    admit(world, later, earlier)
    admit(world, st("20260105", "20260120"))


# --- 3. bank-supplied IDs -------------------------------------------------------------------


def bank(fitid: str, day: str, amount: str, **kw: Any) -> b.Txn:
    return b.Txn(fitid, day, amount, **kw)


def banked(*txns: b.Txn, start: str = "20260301", end: str = "20260331") -> bytes:
    return st(start, end, *txns, **BANKED)


KNOWN = banked(bank("F-1", "20260328", "-5.00", memo="synthetic first"))


def test_a_repeated_bank_id_reuses_its_proposal_and_records_the_new_memo(
    world: World,
) -> None:
    admit(world, KNOWN)
    [staged] = world.query("SELECT * FROM proposals")
    later = banked(
        bank("F-1", "20260328", "-5.00", memo="synthetic reworded", name="SYNTHETIC SHOP SE"),
        bank("F-2", "20260405", "-7.00"),
        start="20260325",
        end="20260430",
    )

    admit(world, later)

    assert proposals(world) == 2
    assert world.query("SELECT * FROM proposals WHERE line_key = 'F-1'") == [staged]
    assert keys(world, later)[0] == staged["proposal_id"]
    said = world.query(
        "SELECT line_key, name, raw_memo FROM statement_lines WHERE statement_checksum = ?"
        " ORDER BY ordinal",
        checksum(later),
    )
    assert said == [
        {"line_key": "F-1", "name": "SYNTHETIC SHOP SE", "raw_memo": "synthetic reworded"},
        {"line_key": "F-2", "name": None, "raw_memo": None},
    ]


@pytest.mark.parametrize(
    "changed",
    [
        bank("F-1", "20260327", "-5.00"),
        bank("F-1", "20260328", "-5.01"),
        bank("F-1", "20260328", "-5.00", currency="USD"),
    ],
    ids=["date", "amount", "currency"],
)
def test_a_changed_fact_of_a_known_bank_id_rejects_the_statement(
    world: World, changed: b.Txn
) -> None:
    admit(world, KNOWN)
    later = banked(changed, bank("F-2", "20260329", "-1.00"))
    assert propose(world, later) == CONFLICTING_LINE


def test_a_known_bank_id_on_a_later_day_than_any_overlap_conflicts(world: World) -> None:
    admit(world, KNOWN)
    april = banked(bank("F-1", "20260405", "-5.00"), start="20260401", end="20260430")
    assert propose(world, april) == CONFLICTING_LINE


@pytest.mark.parametrize(
    "lines",
    [[], [bank("F-9", "20260328", "-5.00")]],
    ids=["missing", "another-id-for-the-same-facts"],
)
def test_bank_ids_must_match_both_ways(world: World, lines: list[b.Txn]) -> None:
    admit(world, KNOWN)
    assert propose(world, banked(*lines, end="20260330")) == INCOMPLETE


def test_an_extra_bank_id_on_a_shared_day_rejects(world: World) -> None:
    admit(world, KNOWN)
    extra = banked(
        bank("F-1", "20260328", "-5.00", memo="synthetic first"),
        bank("F-2", "20260329", "-1.00"),
    )
    assert propose(world, extra) == INCOMPLETE


def test_bank_ids_tell_observed_lines_apart(world: World) -> None:
    data = banked(bank("F-1", "20260328", "-5.00", currency="USD"))
    admit(world, data, exported_again(data))
    assert proposals(world) == 1


@pytest.mark.parametrize("swapped", [False, True], ids=["one-order", "the-other"])
def test_with_bank_ids_observed_lines_neither_carries_are_told_apart(
    world: World, swapped: bool
) -> None:
    one = banked(
        bank("F-1", "20260310", "-1.00"), bank("F-2", "20260328", "-5.00", currency="USD")
    )
    other = banked(
        bank("F-1", "20260310", "-1.00"), bank("F-3", "20260329", "-2.00", currency="USD")
    )
    admit(world, *((other, one) if swapped else (one, other)))
    assert proposals(world) == 3
    assert usd_proposals(world) == 2


def banked_ids(world: World, ids: str) -> None:
    """Turn Assets:Banked's ``ids`` to ``ids``."""
    block = 'acctid = "ACCT-0013"\naccttype = "CHECKING"\nids = '
    was = "synthesised" if ids == "bank" else "bank"
    text = world.config.read_text(encoding="utf-8")
    assert text.count(f'{block}"{was}"') == 1
    world.config.write_text(text.replace(f'{block}"{was}"', f'{block}"{ids}"'), "utf-8")


def test_a_line_staged_before_the_source_turned_to_bank_ids_is_not_staged_again(
    world: World,
) -> None:
    # Staged under its (checksum, ordinal) key, the observed line is not found by the
    # bank ID its next export comes with, and nothing carries USD to hold it.
    data = banked(bank("F-1", "20260328", "-5.00", currency="USD"))
    banked_ids(world, "synthesised")
    admit(world, data)
    [staged] = world.query("SELECT * FROM proposals")
    assert staged["line_key"] == f"{checksum(data)}:0"
    banked_ids(world, "bank")

    assert propose(world, exported_again(data)) == INCOMPLETE

    assert world.query("SELECT * FROM proposals") == [staged]
    assert usd_proposals(world) == 1


def test_a_periodless_chain_refuses_a_known_bank_id_on_a_new_day(world: World) -> None:
    first = st(
        "20260110", "20260131", bank("F-1", "20260110", "-5.00"), balance="95.00", **CHAINED
    )
    world.book("Assets:Chained", "100.00")  # what ``first`` opens with
    admit(world, first)
    again = st(
        "20260210", "20260228", bank("F-1", "20260210", "-5.00"), balance="90.00", **CHAINED
    )
    assert propose(world, again) == CONFLICTING_LINE


# --- 4. the memo format ----------------------------------------------------------------------

OLD_FORMAT = "synthetic-plugin 1.4.0 1"
NEW_FORMAT = "synthetic-plugin 1.5.0 2"
REWORDED = late_march(
    txn("20260326", "-10.00", "synthetic new format shop"),
    txn("20260328", "-5.00", "synthetic new format cafe", name="SYNTHETIC CAFE"),
    APRIL,
)


def test_a_changed_memo_format_is_the_reason_given(world: World) -> None:
    assert propose(world, MARCH, producer=OLD_FORMAT) is None
    reason = propose(world, REWORDED, producer=NEW_FORMAT)
    assert reason == "memo format changed from 1 to 2"
    assert world.statement(REWORDED)["producer"] == NEW_FORMAT


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (None, None),
        (None, NEW_FORMAT),
        (OLD_FORMAT, None),
        (OLD_FORMAT, "synthetic-plugin 1.5.0 1"),
        (OLD_FORMAT, "synthetic-plugin 2 1.5.0"),
        ("synthetic-plugin 1.4.0 v1", NEW_FORMAT),
        (OLD_FORMAT, "synthetic-plugin 1.5.0 2 "),
        (OLD_FORMAT, "synthetic-plugin 1.5.0 -2"),
        (OLD_FORMAT, "synthetic-plugin 1.5.0 \u00b2"),
    ],
    ids=[
        "no-producers",
        "unknown-before",
        "unknown-after",
        "the-same-version",
        "version-not-last",
        "not-an-integer",
        "trailing-space",
        "negative",
        "no-ascii-digit",
    ],
)
def test_without_two_different_versions_it_is_an_unresolved_overlap(
    world: World, before: str | None, after: str | None
) -> None:
    assert propose(world, MARCH, producer=before) is None
    assert propose(world, REWORDED, producer=after) == INCOMPLETE


def test_a_version_of_any_length_is_read(world: World) -> None:
    assert propose(world, MARCH, producer=OLD_FORMAT) is None
    long = "9" * 5000
    reason = propose(world, REWORDED, producer=f"synthetic-plugin 2 {long}")
    assert reason == f"memo format changed from 1 to {long}"


@pytest.mark.parametrize(
    "lines",
    [
        [txn("20260326", "-10.01"), txn("20260328", "-5.00", "synthetic new format")],
        [txn("20260328", "-5.00", "synthetic new format")],
    ],
    ids=["another-amount-too", "a-line-missing-too"],
)
def test_more_than_the_memo_differing_is_an_unresolved_overlap(
    world: World, lines: list[b.Txn]
) -> None:
    assert propose(world, MARCH, producer=OLD_FORMAT) is None
    assert propose(world, late_march(*lines), producer=NEW_FORMAT) == INCOMPLETE


def test_the_original_checksum_is_looked_at_before_the_memo_format(world: World) -> None:
    assert propose(world, MARCH, producer=OLD_FORMAT, original="ORIGINAL-1") is None
    reason = propose(world, REWORDED, producer=NEW_FORMAT, original="ORIGINAL-1")
    assert reason == SAME_ORIGINAL


# --- 5. the balance check over an overlap ----------------------------------------------------

FEBRUARY = st("20260201", "20260228", txn("20260210", "-15.00"), balance="1000.00")


def test_the_balance_check_counts_each_overlapped_line_once(world: World) -> None:
    newer = late_march(SHOP, CAFE, APRIL, balance="928.00")
    world.book("Assets:Checking", "15.00")  # FEBRUARY opens with 1015.00
    admit(world, FEBRUARY, MARCH, newer)
    row = world.statement(newer)
    assert (row["balance_check"], row["balance_anchor"], row["opening_balance"]) == (
        "passed",
        checksum(FEBRUARY),
        100000,
    )
    assert world.statement(MARCH)["balance_check"] == "passed"
    assert world.query("SELECT * FROM correction_holds") == []
    assert proposals(world) == 5  # February's one, March's three, April's one


def test_a_line_dropped_from_the_newer_export_is_not_supplied_by_the_older(
    world: World,
) -> None:
    # Its balance is the one the older export's line would make add up.
    world.book("Assets:Checking", "15.00")  # FEBRUARY opens with 1015.00
    admit(world, FEBRUARY, MARCH)
    assert propose(world, late_march(SHOP, APRIL, balance="928.00")) == INCOMPLETE


def test_a_later_statement_counts_a_line_two_exports_hold_once(world: World) -> None:
    world.book("Assets:Checking", "15.00")  # FEBRUARY opens with 1015.00
    admit(world, FEBRUARY, MARCH, exported_again(MARCH))
    # Anchored on February, its interval crosses March, which two statements hold.
    both = st("20260325", "20260430", SHOP, CAFE, APRIL, balance="928.00")
    admit(world, both)
    assert world.statement(both)["balance_check"] == "passed"


# --- 6. the schema ---------------------------------------------------------------------------

# Version 1 as admission first wrote it.
VERSION_1 = """
CREATE TABLE statements (
    checksum TEXT PRIMARY KEY, source_account TEXT, producer TEXT, original_checksum TEXT,
    period_start TEXT, period_end TEXT, periodless INTEGER, coverage_start TEXT,
    opening_balance INTEGER, closing_balance INTEGER, balance_currency TEXT,
    closing_balance_date TEXT, ofx_identity TEXT, statement_currency TEXT,
    status TEXT NOT NULL CHECK (status IN ('admitted', 'rejected')), reason TEXT,
    admitted_ts TEXT,
    balance_check TEXT CHECK (balance_check IN ('passed', 'not_possible')),
    balance_check_reason TEXT, balance_anchor TEXT
);
CREATE INDEX statements_original ON statements (original_checksum);
CREATE TABLE proposals (
    source_account TEXT NOT NULL, line_key TEXT NOT NULL,
    statement_checksum TEXT NOT NULL, proposal_id TEXT NOT NULL UNIQUE,
    post_date TEXT NOT NULL, amount INTEGER NOT NULL, currency TEXT NOT NULL,
    name TEXT NOT NULL, raw_memo TEXT NOT NULL, status TEXT NOT NULL, ts TEXT NOT NULL,
    PRIMARY KEY (source_account, line_key)
);
CREATE TABLE statement_lines (
    statement_checksum TEXT NOT NULL, ordinal INTEGER NOT NULL,
    source_account TEXT NOT NULL, line_key TEXT NOT NULL,
    PRIMARY KEY (statement_checksum, ordinal)
);
CREATE TABLE correction_holds (
    hold_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('cash_correction', 'balance_conflict')),
    balance_checksums TEXT, ofx_identity TEXT, checksum TEXT NOT NULL, ts TEXT NOT NULL
);
PRAGMA user_version = 1;
"""

# Proposal 0005 section 11, table by table; statement_lines also keeps the name and memo
# a statement gives a line staged before it.
COLUMNS = {
    "statements": """checksum source_account producer original_checksum period_start
        period_end periodless coverage_start opening_balance closing_balance
        balance_currency closing_balance_date ofx_identity statement_currency status reason
        admitted_ts balance_check balance_check_reason balance_anchor assertion
        assertion_reason assertion_batch""",
    "proposals": """source_account line_key statement_checksum proposal_id post_date amount
        currency name raw_memo normalised_memo disposition queue_reason proposed_account
        confidence method approved_account proposed_splits approved_splits rule_id
        matched_entry match_source revision released_entry status applied_entry
        applied_hash batch human_correction classifier_version normaliser_version ts
        fx_gate match_held""",  # the last two: version 6, the FX-leg gate's
    "correction_holds": "hold_id kind balance_checksums ofx_identity checksum ts",
    "clearing_accounts": "account source_account currency state",
    "transfers_pending": """counterpart_account amount currency window_start window_end
        proposal_id""",
    "statement_lines": """statement_checksum ordinal source_account line_key name
        raw_memo""",
    "reviews": "review_id version_tuple row_revisions ts gate_results baselines",
    "operations": "operation_id batch operation committed_ts",
    "preimages": "path batch operation kind sha256 kept_ts",
    # Version 3: what `rules accept` records of the mined rules; version 4 adds the count
    # of corrections against a rule, and the count each acceptance saw.
    "rule_acceptances": """sequence rule_id candidate_id held_out_coverage held_out_correct
        min_precision min_held_out mined_cutoff accepted_ts corrections_baseline
        suspended""",
    "rule_rejections": "candidate_id held_out_coverage held_out_correct rejected_ts",
    "rule_corrections": "rule_id corrections",
    # Version 5: the owned file the store belongs to.
    "owned_file": "id path",
}
NOT_YET_WRITTEN = (
    "clearing_accounts",
    "transfers_pending",
    "reviews",
    "operations",
    "preimages",
    "rule_acceptances",
    "rule_rejections",
    "rule_corrections",
)


def columns(world: World, table: str) -> set[str]:
    return {row["name"] for row in world.query(f"PRAGMA table_info({table})")}


def version(world: World) -> int:
    [row] = world.query("PRAGMA user_version")
    return int(row["user_version"])


def assert_version_7(world: World) -> None:
    """Version 7 changes rows only, so the tables and columns are version 6's."""
    assert version(world) == 7
    for table, names in COLUMNS.items():
        assert columns(world, table) == set(names.split()), table
    for table in NOT_YET_WRITTEN:
        assert world.query(f"SELECT * FROM {table}") == []  # noqa: S608


def write(world: World, sql: str, *args: object) -> None:
    db = sqlite3.connect(world.store)
    try:
        with db:
            db.execute(sql, args)
    finally:
        db.close()


INSERT_PROPOSAL = (
    "INSERT INTO proposals (source_account, line_key, statement_checksum, proposal_id,"
    " post_date, amount, currency, name, raw_memo, status, disposition, ts)"
    " VALUES (?, ?, 'synthetic', ?, '2026-03-01', -100, 'EUR', 'N', 'M', ?, ?,"
    " '2026-03-01T00:00:00+00:00')"
)


def test_a_fresh_store_has_every_table_and_column_of_version_7(world: World) -> None:
    admit(world, MARCH)
    assert world.store == world.root / "autobook" / "staging.sqlite3"
    assert_version_7(world)


def test_a_line_is_staged_once_by_the_primary_key(world: World) -> None:
    admit(world, MARCH)
    info = world.query("PRAGMA table_info(proposals)")
    primary = sorted((row["pk"], row["name"]) for row in info if row["pk"])
    assert primary == [(1, "source_account"), (2, "line_key")]
    indexes = world.query("PRAGMA index_list(proposals)")
    assert [row["unique"] for row in indexes if row["origin"] == "pk"] == [1]
    [staged, *_] = world.query("SELECT * FROM proposals")
    with pytest.raises(sqlite3.IntegrityError, match=r"source_account, proposals\.line_key"):
        write(
            world,
            INSERT_PROPOSAL,
            staged["source_account"],
            staged["line_key"],
            "AB-ANOTHER",
            "pending",
            None,
        )


def version_1_store(world: World, data: bytes, lines: list[b.Txn]) -> None:
    """The store version 1 left after admitting ``data``, a March of Assets:Checking."""
    world.store.parent.mkdir(mode=0o700)
    db = sqlite3.connect(world.store)
    try:
        db.executescript(VERSION_1)
        with db:
            db.execute(
                "INSERT INTO statements VALUES (?, 'Assets:Checking', NULL, NULL,"
                " '2026-03-01', '2026-03-31', 0, '2026-03-01', NULL, 93500, 'EUR',"
                " '2026-03-31', ?, 'EUR', 'admitted', NULL, '2026-04-01T00:00:00+00:00',"
                " 'not_possible', 'no_predecessor', NULL)",
                (checksum(data), IDENTITY),
            )
            for ordinal, one in enumerate(lines):
                key = f"{checksum(data)}:{ordinal}"
                day = f"{one.posted[:4]}-{one.posted[4:6]}-{one.posted[6:]}"  # type: ignore[index]
                db.execute(
                    "INSERT INTO proposals VALUES ('Assets:Checking', ?, ?, ?, ?, ?, 'EUR',"
                    " ?, ?, 'pending', '2026-04-01T00:00:00+00:00')",
                    (
                        key,
                        checksum(data),
                        f"AB-{ordinal:026d}",
                        day,
                        int((one.amount or "").replace(".", "")),
                        one.name,
                        one.memo,
                    ),
                )
                db.execute(
                    "INSERT INTO statement_lines VALUES (?, ?, 'Assets:Checking', ?)",
                    (checksum(data), ordinal, key),
                )
            db.execute(
                "INSERT INTO correction_holds VALUES ('synthetic-hold', 'cash_correction',"
                " NULL, NULL, 'synthetic', '2026-04-01T00:00:00+00:00')"
            )
    finally:
        db.close()
    world.store.chmod(0o600)


# Stands for the account identity: only the hold scan reads it, and no file here raises one.
IDENTITY = "synthetic identity"
VERSION_1_TABLES = ("statements", "proposals", "statement_lines", "correction_holds")


def rows(world: World, table: str, names: list[str]) -> list[tuple[Any, ...]]:
    selected = ", ".join(names)
    found = world.query(f"SELECT {selected} FROM {table}")  # noqa: S608
    return sorted((tuple(row.values()) for row in found), key=repr)


def test_a_version_1_store_is_upgraded_in_place_with_every_row_kept(world: World) -> None:
    version_1_store(world, MARCH, [RENT, SHOP, CAFE])
    names = {
        table: [r["name"] for r in world.query(f"PRAGMA table_info({table})")]
        for table in VERSION_1_TABLES
    }
    before = {table: rows(world, table, names[table]) for table in VERSION_1_TABLES}
    inode = world.store.stat().st_ino

    again = exported_again(MARCH)
    result = world.propose(world.put(again))
    assert result.code == 0, result.err

    assert_version_7(world)
    assert world.store.stat().st_ino == inode
    for table in VERSION_1_TABLES:
        assert set(before[table]) <= set(rows(world, table, names[table])), table
    # What version 1 staged is what the overlap rule now matches.
    assert proposals(world) == 3
    assert keys(world, again) == keys(world, MARCH) == [f"AB-{n:026d}" for n in range(3)]
    # The rows were staged with nothing proposed, and this run classified them for the
    # first time: what a review shows of them changed, so their revision did.
    assert [r["revision"] for r in world.query("SELECT revision FROM proposals")] == [1] * 3


def test_a_failed_upgrade_leaves_the_version_1_store_as_it_was(world: World) -> None:
    version_1_store(world, MARCH, [RENT, SHOP, CAFE])
    write(world, "CREATE TABLE preimages (something TEXT)")  # the upgrade's last table
    before = world.query("SELECT type, name, sql FROM sqlite_master ORDER BY name")

    result = world.propose(world.put(exported_again(MARCH)))

    assert result.code == 2, result.err
    assert "cannot read the staging store" in result.err
    assert version(world) == 1
    assert world.query("SELECT type, name, sql FROM sqlite_master ORDER BY name") == before


@pytest.mark.parametrize("unknown", [8, 99])
def test_an_unknown_version_is_refused(world: World, unknown: int) -> None:
    admit(world, MARCH)
    write(world, f"PRAGMA user_version = {unknown}")
    before = world.snapshot()
    result = world.propose(world.put(exported_again(MARCH)))
    assert result.code == 2
    assert "schema version" in result.err
    assert world.snapshot() == before
    assert version(world) == unknown


def test_out_of_scope_rows_are_in_neither_the_queue_nor_the_counts(world: World) -> None:
    admit(world, MARCH)  # three pending rows
    write(world, "UPDATE proposals SET disposition = NULL")  # not yet dispositioned
    for key, status, disposition in [
        ("queued", "pending", "queue"),
        ("outside", "pending", "out_of_scope"),
        ("outside-skipped", "skipped", "out_of_scope"),
        ("held-over", "skipped", "queue"),
    ]:
        write(world, INSERT_PROPOSAL, "Assets:Checking", key, f"AB-{key}", status, disposition)
    staging: Any = importlib.import_module("autobook.staging")
    store = staging.open_store()
    try:
        queue = staging.pending_queue(store)
        counts = staging.status_counts(store)
    finally:
        store.close()
    assert len(queue) == 4
    assert {row.disposition for row in queue} == {None, "queue"}
    assert "outside" not in {row.line_key for row in queue}
    assert counts == {"pending": 4, "skipped": 1}


# --- the FX-leg gate's result --------------------------------------------------------------


def test_the_legs_the_gate_holds_are_read_back_as_written() -> None:
    staging = importlib.import_module("autobook.staging")
    legs = (
        (("Assets", "Loose"), "EUR", "destination currency unknown"),
        (("Assets", "Pound", "Café"), "EUR", "FX leg"),
    )
    assert staging.load_fx_gate(staging.dump_fx_gate(legs)) == legs
    assert staging.load_fx_gate(staging.dump_fx_gate([])) == ()
    assert staging.load_fx_gate(None) == ()


def test_an_account_recorded_as_not_open_is_no_leg_the_gate_holds() -> None:
    staging = importlib.import_module("autobook.staging")
    held = ((("Assets", "Loose"), "EUR", "destination currency unknown"),)
    not_open = (
        (("Assets", "Pound"), "EUR", "FX leg"),
        (("Assets", "Savings"), "EUR", None),  # it would hold nothing there
    )
    text = staging.dump_fx_gate(held, not_open)
    assert staging.load_fx_gate(text) == held
    assert staging.load_not_open(text) == not_open
    assert staging.load_not_open(staging.dump_fx_gate(held)) == ()
    assert staging.load_not_open(None) == ()
    with pytest.raises(ValueError, match=r"^fx_gate is not a list of legs$"):
        staging.load_not_open("{}")


@pytest.mark.parametrize(
    "text",
    [
        "[",
        "{}",
        "1",
        "[1]",
        '[{"account": ["Assets", "Pound"], "currency": "EUR"}]',
        '[{"account": [], "currency": "EUR", "result": "FX leg"}]',
        '[{"account": "Assets:Pound", "currency": "EUR", "result": "FX leg"}]',
        '[{"account": ["Assets", 1], "currency": "EUR", "result": "FX leg"}]',
        '[{"account": ["Assets", "Pound"], "currency": null, "result": "FX leg"}]',
        '[{"account": ["Assets", "Pound"], "currency": "EUR", "result": null}]',
        '[{"account": ["Assets"], "currency": "EUR", "result": "FX leg", "not_open": 1}]',
        '[{"account": ["Assets"], "currency": "EUR", "result": 1, "not_open": true}]',
    ],
)
def test_another_value_is_not_read_as_no_leg_held(text: str) -> None:
    staging = importlib.import_module("autobook.staging")
    with pytest.raises(ValueError, match=r"^fx_gate is not a list of legs$"):
        staging.load_fx_gate(text)
