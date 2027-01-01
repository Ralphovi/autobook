"""The full balance chain of admission, through ``autobook propose`` (proposal 0005
sections 5, 9.3 and 11): statements out of order, the pair rule, periodless sources and
the retry within a call.

The world (ledger, ``config.toml``, store, all in ``tmp_path``) is
``tests/test_admission.py``'s, and every statement is built by
``tests/fixtures/synthetic/ofx_builder.py``: everything is invented. Nothing of Autobook
is imported at module scope.
"""

from __future__ import annotations

import datetime
import importlib
import itertools
import json
from typing import Any

import pytest

from tests import test_admission as base
from tests.fixtures.synthetic import ofx_builder as b

World = base.World
checksum = base.checksum
# Assigned, not imported by name: pytest finds the fixtures in this module's namespace.
world = base.world
descriptor_1_restored = base.descriptor_1_restored

OVERLAPS = "overlap with an admitted statement is incomplete"
MISSING = "previous statement not admitted"
DOES_NOT_RECONCILE = "does not reconcile with an admitted statement"
OWN_CHECK = "lines do not reconcile with the previous statement's closing balance"
CONFLICTING = "conflicting closing balance"
OUT_OF_ORDER = "periodless statement out of order"
UNLINKED = "previous statement not admitted, or lines do not reconcile"
DATES = "periodless statement dates not as the profile writes them"
NO_BALANCE = "periodless statement without an end-of-day closing balance"

OLD = {"bankid": "333000", "acctid": "ACCT-0004"}  # Assets:Old, periodless
MULTI = base.MULTI  # Assets:Multi, EUR and USD


def line(day: str, amount: str) -> b.Txn:
    return b.Txn(f"L-{day}-{amount}", day, amount, memo=f"synthetic {day}")


def st(start: str, end: str, balance: str | None, *txns: b.Txn, **kw: Any) -> bytes:
    """A statement of Assets:Checking (or of the account ``kw`` names)."""
    return b.ofx(b.Stmt(start=start, end=end, balance=balance, txns=list(txns), **kw))


def old(*txns: tuple[str, str], closes: str, balance: str | None, **kw: Any) -> bytes:
    """A statement of the periodless source, with the profile's dates: from its first
    line (or its closing date) to its closing date."""
    lines = [line(day, amount) for day, amount in txns]
    start = kw.pop("start", min((day for day, _ in txns), default=closes))
    return st(start, closes, balance, *lines, **{**OLD, **kw})


JAN = st("20260101", "20260131", "985.00", line("20260105", "-15.00"))
FEB = st("20260201", "20260228", "965.00", line("20260203", "-20.00"))
MAR = st("20260301", "20260331", "960.00", line("20260305", "-5.00"))


def recorded(world: World, data: bytes) -> tuple[str, str | None, str | None, int | None]:
    """The record of an admitted statement's balance check."""
    row = world.statement(data)
    assert row["status"] == "admitted", row["reason"]
    return (
        row["balance_check"],
        row["balance_check_reason"],
        row["balance_anchor"],
        row["opening_balance"],
    )


NO_PREDECESSOR = ("not_possible", "no_predecessor", None, None)
UNCOVERED = ("not_possible", "uncovered_day", None, None)


def passed(anchor: bytes, opening: int) -> tuple[str, None, str, int]:
    return ("passed", None, checksum(anchor), opening)


def reasons(world: World, *files: bytes) -> list[str | None]:
    """Hand ``files`` over in one call; each one's reason, None for an admitted one."""
    result = world.propose(*(world.put(f) for f in files), as_json=True)
    report = json.loads(result.out)
    assert result.code == (7 if any(r["reason"] for r in report) else 0), result.err
    for data, entry in zip(files, report, strict=True):
        row = world.statement(data)
        assert (row["status"], row["reason"]) == (entry["status"], entry["reason"])
        if entry["status"] == "rejected":
            assert world.staged(data) == (0, 0)
    return [r["reason"] for r in report]


def holds(world: World) -> list[tuple[str, str, set[str]]]:
    """Each hold: its kind, the file that raised it, the statements it names."""
    return [
        (h["kind"], h["checksum"], set(filter(None, (h["balance_checksums"] or "").split(","))))
        for h in world.query("SELECT * FROM correction_holds ORDER BY kind, hold_id")
    ]


def conflict(raiser: bytes, one: bytes, other: bytes) -> tuple[str, str, set[str]]:
    return ("balance_conflict", checksum(raiser), {checksum(one), checksum(other)})


# --- 1. a statement before its predecessor ------------------------------------------------


def test_a_predecessor_arriving_later_rewrites_the_check_in_its_own_transaction(
    world: World,
) -> None:
    world.book("Assets:Checking", "-15.00")  # FEB opens with 985.00
    world.admit(FEB)
    assert recorded(world, FEB) == NO_PREDECESSOR

    result, executed = base._traced(world, world.put(JAN))

    assert result.code == 0, result.err
    assert recorded(world, JAN) == NO_PREDECESSOR
    assert recorded(world, FEB) == passed(JAN, 98500)
    # One transaction: the admission and the rewritten record are committed together.
    ends = [s for s in executed if s.startswith(("BEGIN", "COMMIT", "ROLLBACK"))]
    assert ends == ["BEGIN IMMEDIATE", "COMMIT"]
    inside = executed[executed.index("BEGIN IMMEDIATE") : executed.index("COMMIT")]
    assert any(s.startswith("INSERT OR REPLACE INTO statements") for s in inside)
    assert any(s.startswith("UPDATE statements SET balance_check") for s in inside)


def test_the_earlier_statement_stays_admitted_when_a_gap_appears_behind_it(
    world: World,
) -> None:
    world.book("Assets:Checking", "-35.00")  # MAR opens with 965.00
    world.admit(MAR)
    assert recorded(world, MAR) == NO_PREDECESSOR
    world.admit(JAN)  # February is still missing
    assert recorded(world, JAN) == NO_PREDECESSOR
    assert recorded(world, MAR) == UNCOVERED
    assert world.staged(MAR) == (1, 1)
    world.admit(FEB)
    assert recorded(world, FEB) == passed(JAN, 98500)
    assert recorded(world, MAR) == passed(FEB, 96500)
    assert holds(world) == []


def test_a_single_uncovered_day_leaves_the_check_not_possible(world: World) -> None:
    # January's statement ends on the 30th: the 31st, one day, is covered by nothing.
    short = st("20260101", "20260130", "985.00", line("20260105", "-15.00"))
    world.book("Assets:Checking", "-15.00")  # FEB opens with 985.00
    world.admit(FEB)
    world.admit(short)
    assert recorded(world, short) == NO_PREDECESSOR
    assert recorded(world, FEB) == UNCOVERED
    assert holds(world) == []


@pytest.mark.parametrize("order", list(itertools.permutations([JAN, FEB, MAR])))
def test_the_order_of_arrival_does_not_change_what_is_admitted_or_recorded(
    world: World, order: tuple[bytes, ...]
) -> None:
    waiting = list(order)
    for _ in order:  # a rejected file is handed over again
        waiting = [f for f in waiting if world.propose(world.put(f)).code != 0]
    assert waiting == []
    assert [recorded(world, f) for f in (JAN, FEB, MAR)] == [
        NO_PREDECESSOR,
        passed(JAN, 98500),
        passed(FEB, 96500),
    ]


# February's lines up to the 20th, its closing balance dated the 28th: it includes the
# -5.00 of the 25th, which only the following statement lists.
LATER_ASOF = st("20260201", "20260220", "960.00", line("20260203", "-20.00"), asof="20260228")


def test_a_closing_balance_dated_after_the_period_waits_for_the_days_to_be_covered(
    world: World,
) -> None:
    world.admit(JAN)
    world.admit(LATER_ASOF)
    assert recorded(world, LATER_ASOF) == UNCOVERED
    rest = st(
        "20260221",
        "20260331",
        "959.00",
        line("20260225", "-5.00"),
        line("20260305", "-1.00"),
    )
    world.admit(rest)
    assert recorded(world, LATER_ASOF) == passed(JAN, 98500)
    assert recorded(world, rest) == passed(JAN, 98500)


def test_a_balance_dated_after_its_period_anchors_no_later_check(world: World) -> None:
    # Only 11 to 20 February is not covered. The early statement's balance, dated the
    # 20th, lies past its own period (1 to 10 February), so it is no anchor: March's
    # check runs from January and lacks those days.
    tail = st("20260221", "20260228", None)
    early = st("20260201", "20260210", "980.00", line("20260205", "-5.00"), asof="20260220")
    march = st("20260301", "20260331", "979.00", line("20260310", "-1.00"))
    for data in (tail, JAN, early, march):
        world.admit(data)
    assert recorded(world, early) == UNCOVERED
    assert recorded(world, march) == UNCOVERED
    assert holds(world) == []


def test_a_later_balance_date_lets_no_line_in_after_the_period_end(world: World) -> None:
    world.admit(JAN)
    late = st("20260201", "20260220", "960.00", line("20260225", "-25.00"), asof="20260228")
    assert reasons(world, late) == ["line dated after the period end or the closing balance"]


def test_a_recheck_that_fails_rejects_the_newcomer_and_holds_the_source(world: World) -> None:
    world.admit(JAN)
    world.admit(LATER_ASOF)
    # Its own check passes (985 - 20 - 7 - 1), but the 25th is -7.00, not -5.00.
    rest = st(
        "20260221",
        "20260331",
        "957.00",
        line("20260225", "-7.00"),
        line("20260305", "-1.00"),
    )
    assert reasons(world, rest) == [DOES_NOT_RECONCILE]
    assert conflict(rest, JAN, LATER_ASOF) in holds(world)
    assert recorded(world, LATER_ASOF) == UNCOVERED


# --- 2. the retry within a call ------------------------------------------------------------


def test_a_missing_statement_rejection_is_tried_again_after_the_others(world: World) -> None:
    world.admit(JAN)
    # A sorts before B (its last day is earlier) and misses 1 to 9 February.
    a = st("20260210", "20260220", "978.00", line("20260212", "-4.00"))
    b_ = st(
        "20260201",
        "20260225",
        "976.00",
        line("20260205", "-3.00"),
        line("20260212", "-4.00"),
        line("20260222", "-2.00"),
    )
    # Judged again once B is in, A repeats B's line of the 12th: it is admitted, and the
    # line stays B's proposal.
    assert reasons(world, b_, a) == [None, None]
    assert holds(world) == []
    assert world.staged(b_) == (3, 3)
    assert world.staged(a) == (0, 1)
    assert recorded(world, a) == passed(JAN, 98500)


def test_the_retry_ends_once_a_pass_admits_nothing(world: World) -> None:
    world.admit(JAN)
    gap = st("20260401", "20260430", None)
    later = st("20260601", "20260630", None)
    assert reasons(world, later, FEB, gap) == [MISSING, None, MISSING]


# --- 3. the pair rule -----------------------------------------------------------------------

# March says 950.00 after -5.00: February would have to close at 955.00, not 965.00.
MAR_OFF = st("20260301", "20260331", "950.00", line("20260305", "-5.00"))


def _gap_between(world: World, later: bytes, adjustment: str = "-45.00") -> None:
    """``later`` (March) and January admitted, February missing. ``adjustment`` brings the
    ledger to the balance ``later`` opens with: MAR_OFF's is 955.00."""
    world.book("Assets:Checking", adjustment)
    world.admit(later)
    world.admit(JAN)
    assert recorded(world, later) == UNCOVERED


def test_a_balance_that_contradicts_a_later_one_rejects_and_holds(world: World) -> None:
    _gap_between(world, MAR_OFF)
    result = world.propose(world.put(FEB))
    assert result.code == 7
    assert f"rejected: {DOES_NOT_RECONCILE}" in result.err
    assert checksum(MAR_OFF) in result.err  # the report names the other statement
    assert world.statement(FEB)["reason"] == DOES_NOT_RECONCILE
    assert world.staged(FEB) == (0, 0)
    assert holds(world) == [conflict(FEB, FEB, MAR_OFF)]
    assert recorded(world, MAR_OFF) == UNCOVERED  # nothing of the newcomer is kept


def test_two_admitted_balances_whose_days_a_statement_completes_must_agree(
    world: World,
) -> None:
    _gap_between(world, MAR_OFF)
    filler = st("20260201", "20260228", None, line("20260203", "-20.00"))
    result = world.propose(world.put(filler))
    assert result.code == 7
    assert world.statement(filler)["reason"] == DOES_NOT_RECONCILE
    assert world.staged(filler) == (0, 0)
    assert holds(world) == [conflict(filler, JAN, MAR_OFF)]
    assert checksum(JAN) in result.err
    assert checksum(MAR_OFF) in result.err


def test_every_admitted_statement_whose_recheck_fails_is_named(world: World) -> None:
    # March 1 to 10 states 950.00 as of the 20th, past its period, so it anchors nothing:
    # April's check runs from January. Once February's -20.00 covers the gap, March's
    # balance should be 965.00 and April's 960.00. Only January and March are
    # neighbouring balances that disagree (March and April agree); April fails its recheck
    # against January, and is named as well.
    april = st("20260401", "20260430", "945.00", line("20260410", "-5.00"))
    world.book("Assets:Checking", "-50.00")  # April opens with 950.00
    rest_of_march = st("20260311", "20260331", None)
    early_march = st("20260301", "20260310", "950.00", asof="20260320")
    for data in (april, rest_of_march, early_march, JAN):
        world.admit(data)
    assert recorded(world, early_march) == UNCOVERED
    assert recorded(world, april) == UNCOVERED
    filler = st("20260201", "20260228", None, line("20260203", "-20.00"))
    result = world.propose(world.put(filler))
    assert result.code == 7
    assert world.statement(filler)["reason"] == DOES_NOT_RECONCILE
    assert world.staged(filler) == (0, 0)
    for other in (JAN, early_march, april):
        assert checksum(other) in result.err

    # Compare as lists sorted on a canonical key, with each statement set listed in sorted
    # order: a set's iteration order (and so its str()) depends on PYTHONHASHSEED. Sorting
    # keeps the count, so a missing or duplicated hold still fails.
    def canonical(found: list[tuple[str, str, set[str]]]) -> list[tuple[str, str, list[str]]]:
        return sorted((kind, raiser, sorted(named)) for kind, raiser, named in found)

    assert canonical(holds(world)) == canonical(
        [conflict(filler, JAN, early_march), conflict(filler, JAN, april)]
    )
    assert recorded(world, april) == UNCOVERED  # nothing of the newcomer is kept


@pytest.mark.parametrize(
    ("march", "held"),
    [("955.00", False), ("950.00", True)],
    ids=["agrees-with-the-later-one", "contradicts-the-later-one"],
)
def test_a_failed_own_check_holds_only_through_the_scan_over_admitted_coverage(
    world: World, march: str, held: bool
) -> None:
    later = st("20260301", "20260331", march, line("20260305", "-5.00"))
    _gap_between(world, later, "-45.00" if held else "-40.00")
    wrong = st("20260201", "20260228", "960.00", line("20260203", "-20.00"))
    assert reasons(world, wrong) == [OWN_CHECK]
    assert holds(world) == ([conflict(wrong, wrong, later)] if held else [])


FIRST_TEN = st("20260201", "20260210", "100.00", line("20260205", "-10.00"))
NEXT_TEN = st(
    "20260211", "20260220", "94.00", line("20260213", "-5.00"), line("20260218", "-1.00")
)


@pytest.mark.parametrize(
    ("closes", "balance", "against"),
    [
        ("20260215", "80.00", FIRST_TEN),
        ("20260215", "95.00", None),
        # Dated before every admitted balance: compared with the nearest later one.
        ("20260208", "80.00", FIRST_TEN),
        ("20260208", "100.00", None),
    ],
    ids=["contradicts", "agrees", "earlier-contradicts", "earlier-agrees"],
)
def test_a_rejected_file_is_compared_over_admitted_coverage(
    world: World, closes: str, balance: str, against: bytes | None
) -> None:
    world.book("Assets:Checking", "-890.00")  # FIRST_TEN opens with 110.00
    world.admit(FIRST_TEN)
    world.admit(NEXT_TEN)
    # Rejected by the overlap rule: it lacks the line of the 5th.
    rejected = st("20260202", closes, balance)
    assert reasons(world, rejected) == [OVERLAPS]
    expected = [] if against is None else [conflict(rejected, rejected, against)]
    assert holds(world) == expected


@pytest.mark.parametrize(
    "rejected",
    [
        b.ofx(
            b.Stmt(start="20260202", end="20260215", balance="80.00"),
            b.Stmt(start="20260202", end="20260215", balance="80.00", acctid="ACCT-9999"),
        ),
        b.ofx(b.Stmt(start="20260202", end="20260215", balance="80.00"), truncate=30),
    ],
    ids=["several-statements", "cut-off"],
)
def test_a_refused_file_is_compared_over_admitted_coverage_too(
    world: World, rejected: bytes
) -> None:
    world.book("Assets:Checking", "-890.00")  # FIRST_TEN opens with 110.00
    world.admit(FIRST_TEN)
    world.admit(NEXT_TEN)
    assert world.propose(world.put(rejected)).code == 7
    assert holds(world) == [conflict(rejected, rejected, FIRST_TEN)]


# Each rejected for its own reason (a line dated before its period), whatever else is in
# the call. EARLY_LINE states 100.00 on 15 February, LATE_LINE 90.00 on the 24th.
EARLY_LINE = st("20260211", "20260215", "100.00", line("20260209", "-1.00"))
LATE_LINE = st("20260221", "20260224", "90.00", line("20260219", "-1.00"))
BEFORE_THE_PERIOD = "line dated before the period starts"
# Admitted before FIRST_TEN, so that only 11 to 15 February lie uncovered between them.
LAST_DAYS = st("20260216", "20260228", "91.00", line("20260225", "-4.00"))
# Covers those days: once it is admitted, FIRST_TEN's is the balance nearest before the
# 15th that is covered.
MIDDLE = st("20260211", "20260220", "95.00", line("20260213", "-5.00"))
# GAPPED misses the 11th and 12th, so it is rejected as a missing statement until UNDATED
# (no closing balance) covers them, and admitted on the retry.
GAPPED = st(
    "20260213", "20260220", "94.00", line("20260213", "-5.00"), line("20260218", "-1.00")
)
UNDATED = st("20260211", "20260225", None, line("20260213", "-5.00"), line("20260218", "-1.00"))
# EARLY_LINE's period and closing date, another balance. Its checksum sorts it after
# EARLY_LINE, so in one call EARLY_LINE is judged before it is admitted.
SAME_DAY = st("20260211", "20260215", "95.00", line("20260213", "-5.00"))


@pytest.mark.parametrize("together", [False, True], ids=["two-calls", "one-call"])
@pytest.mark.parametrize(
    ("before", "admitted", "rejected", "against"),
    [
        # Judged in one call before NEXT_TEN is in, nothing covers the 11th to the 15th.
        ((FIRST_TEN,), (NEXT_TEN,), EARLY_LINE, FIRST_TEN),
        # Judged in one call before MIDDLE is in, the nearest covered balance is the later
        # one, LAST_DAYS'; the call ends with the earlier one, FIRST_TEN's, covered.
        ((LAST_DAYS, FIRST_TEN), (MIDDLE,), EARLY_LINE, FIRST_TEN),
        # Compared with a statement the call admits only on its retry.
        ((FIRST_TEN,), (GAPPED, UNDATED), LATE_LINE, GAPPED),
        # The same-date comparison, with a balance of its own day admitted after it.
        ((FIRST_TEN,), (SAME_DAY,), EARLY_LINE, SAME_DAY),
    ],
    ids=[
        "admitted-after-it",
        "a-nearer-one-admitted-after-it",
        "admitted-on-the-retry",
        "the-same-day-admitted-after-it",
    ],
)
def test_the_holds_of_a_rejected_file_do_not_depend_on_where_it_sorts_in_the_call(
    world: World,
    before: tuple[bytes, ...],
    admitted: tuple[bytes, ...],
    rejected: bytes,
    against: bytes,
    together: bool,
) -> None:
    assert checksum(EARLY_LINE) < checksum(SAME_DAY)  # the one call's order on one day
    # The first one admitted opens with 95.00 (LAST_DAYS) or 110.00 (FIRST_TEN).
    world.book("Assets:Checking", "-905.00" if before[0] == LAST_DAYS else "-890.00")
    for data in before:
        world.admit(data)
    if together:
        expected = [BEFORE_THE_PERIOD, *(None for _ in admitted)]
        assert reasons(world, rejected, *admitted) == expected
    else:
        assert reasons(world, *admitted) == [None for _ in admitted]
        assert reasons(world, rejected) == [BEFORE_THE_PERIOD]
    # In both: one hold, raised by the rejected file, against what the call ends with (and
    # against no balance it was compared with on the way).
    assert holds(world) == [conflict(rejected, rejected, against)]


# In January, without lines: OPENS states 100.00 on the 10th, CLOSES 80.00 on the 31st,
# and UNSTATED covers the 16th to the 20th without a balance. UNRECONCILED (the 11th to
# the 15th, 100.00) completes their coverage: judged against them alone, the pair rule
# rejects it, its balance and CLOSES' failing.
OPENS = st("20260101", "20260110", "100.00")
UNSTATED = st("20260116", "20260120", None)
CLOSES = st("20260121", "20260131", "80.00")
UNRECONCILED = st("20260111", "20260115", "100.00")
# Each admitted after UNRECONCILED in one call, and changing what it is judged against:
# BRIDGE agrees with CLOSES, so the pair that fails is UNRECONCILED's balance and BRIDGE's;
# ITS_DAY states 80.00 on UNRECONCILED's closing date, after a line of -20.00 (its
# checksum sorts it after UNRECONCILED); SPANNING covers the 11th to the 20th, with a line
# on the 14th that UNRECONCILED lacks.
BRIDGE = st("20260116", "20260120", "80.00")
ITS_DAY = st("20260111", "20260115", "80.00", line("20260113", "-20.00"))
SPANNING = st("20260111", "20260120", "80.00", line("20260114", "-20.00"))


@pytest.mark.parametrize("together", [False, True], ids=["two-calls", "one-call"])
@pytest.mark.parametrize(
    ("admitted", "alone", "named", "against"),
    [
        # Judged once BRIDGE is in, the pair rule rejects it, against BRIDGE.
        (BRIDGE, DOES_NOT_RECONCILE, BRIDGE, BRIDGE),
        # Judged once ITS_DAY is in, the same-date comparison rejects it before the pair
        # rule, against ITS_DAY.
        (ITS_DAY, CONFLICTING, None, ITS_DAY),
        # Judged once SPANNING is in, the overlap rule rejects it before the pair rule; the
        # scan holds it against OPENS, now covered up to its balance.
        (SPANNING, OVERLAPS, None, OPENS),
    ],
    ids=["the-pair-rule", "the-same-date-comparison-first", "the-overlap-rule-first"],
)
def test_a_pair_rule_rejection_names_only_what_the_call_ends_holding_it_against(
    world: World,
    admitted: bytes,
    alone: str,
    named: bytes | None,
    against: bytes,
    together: bool,
) -> None:
    assert checksum(UNRECONCILED) < checksum(ITS_DAY)  # the one call's order on one day
    world.book("Assets:Checking", "-920.00")  # CLOSES opens with 80.00
    for data in (CLOSES, UNSTATED, OPENS):
        world.admit(data)
    if together:
        # Judged before `admitted` is in, it keeps that reason: the pair rule's, against
        # CLOSES. Its holds are those of what the call ends with.
        result = world.propose(world.put(UNRECONCILED), world.put(admitted))
        reason = DOES_NOT_RECONCILE
    else:
        world.admit(admitted)
        result = world.propose(world.put(UNRECONCILED))
        reason = alone
    assert result.code == 7
    assert world.statement(UNRECONCILED)["reason"] == reason
    assert world.statement(admitted)["status"] == "admitted"
    # The rejection names the statements of the pairs held, and none where there are none:
    # never CLOSES, which it is not held against.
    shown = reason if named is None else f"{reason} (statement {checksum(named)})"
    assert f"error: file 1: rejected: {shown}\n" in result.err
    assert checksum(CLOSES) not in result.err
    assert holds(world) == [conflict(UNRECONCILED, UNRECONCILED, against)]


def test_a_periodless_source_has_only_the_same_date_comparison(world: World) -> None:
    first = old(("20260205", "-10.00"), closes="20260210", balance="100.00")
    second = old(
        ("20260213", "-5.00"), ("20260218", "-1.00"), closes="20260220", balance="94.00"
    )
    world.book("Assets:Old", "-890.00")  # ``first`` opens with 110.00
    assert reasons(world, first, second) == [None, None]
    rejected = old(
        ("20260205", "-10.00"), ("20260213", "-5.00"), closes="20260215", balance="80.00"
    )
    assert reasons(world, rejected) == [OUT_OF_ORDER]
    assert holds(world) == []
    same_day = old(("20260213", "-5.00"), closes="20260220", balance="80.00")
    assert reasons(world, same_day) == [CONFLICTING]
    assert holds(world) == [conflict(same_day, same_day, second)]


def eur(month: str, last: str, balance: str, *txns: b.Txn) -> bytes:
    return st(f"2026{month}01", f"2026{month}{last}", balance, *txns, **MULTI)


def usd(month: str, last: str, balance: str, *txns: b.Txn) -> bytes:
    return st(f"2026{month}01", f"2026{month}{last}", balance, *txns, **MULTI, curdef="USD")


def test_each_currency_has_its_own_chain(world: World) -> None:
    e1 = eur("01", "31", "100.00")
    e2 = eur("02", "28", "90.00", line("20260210", "-10.00"))
    e3 = eur("03", "31", "85.00", line("20260310", "-5.00"))
    u1 = usd("04", "30", "500.00")
    u3 = usd("06", "30", "450.00", line("20260610", "-30.00"))
    world.book("Assets:Multi", "90.00")  # what e3 opens with
    world.book("Assets:Multi", "480.00", "USD")  # and u3
    world.admit(e3)
    world.admit(u3)
    world.admit(u1)  # May is missing in USD
    assert recorded(world, u3) == UNCOVERED
    assert recorded(world, e3) == NO_PREDECESSOR  # the USD gap is no matter of EUR's
    world.admit(e1)
    assert recorded(world, e3) == UNCOVERED
    usd_rows = [world.statement(u1), world.statement(u3)]

    result, executed = base._traced(world, world.put(e2))

    assert result.code == 0, result.err
    assert recorded(world, e2) == passed(e1, 10000)
    assert recorded(world, e3) == passed(e2, 9000)
    assert [world.statement(u1), world.statement(u3)] == usd_rows
    rewritten = [s for s in executed if s.startswith("UPDATE statements")]
    assert len(rewritten) == 1  # EUR March's only

    u2 = usd("05", "31", "481.00", line("20260510", "-19.00"))  # June needs 480.00
    assert reasons(world, u2) == [DOES_NOT_RECONCILE]
    assert holds(world) == [conflict(u2, u2, u3)]
    (hold,) = world.query("SELECT ofx_identity FROM correction_holds")
    assert hold["ofx_identity"] == world.statement(e1)["ofx_identity"]  # the source's


def test_a_day_covered_in_another_currency_is_not_covered_in_this_one(world: World) -> None:
    e1 = eur("01", "31", "100.00")
    u2 = usd("02", "28", "500.00")  # February is covered in USD only
    e3 = eur("03", "31", "95.00", line("20260310", "-5.00"))
    world.book("Assets:Multi", "100.00")  # what e3 opens with
    world.book("Assets:Multi", "500.00", "USD")  # and u2
    for data in (e3, u2, e1):
        world.admit(data)
    assert recorded(world, e3) == UNCOVERED
    assert recorded(world, u2) == NO_PREDECESSOR
    assert holds(world) == []


def test_a_line_in_another_currency_is_not_in_this_currencys_sum(world: World) -> None:
    e1 = eur("01", "31", "100.00")
    world.book("Assets:Multi", "100.00")  # what e1 opens with
    world.admit(e1)
    dollars = b.Txn("L-USD", "20260215", "-7.00", currency="USD")
    e2 = eur("02", "28", "90.00", line("20260210", "-10.00"), dollars)
    assert reasons(world, e2) == [None]
    assert recorded(world, e2) == passed(e1, 10000)


def test_a_currency_a_statement_only_observes_covers_no_day_and_adds_no_line(
    world: World,
) -> None:
    u1 = usd("01", "31", "500.00")
    # February is covered in EUR only. Its line in USD only observes the currency: the EUR
    # statement covers no USD day, and adds no line to the USD sum.
    dollars = b.Txn("L-USD", "20260215", "-7.00", currency="USD")
    e2 = eur("02", "28", "90.00", line("20260210", "-10.00"), dollars)
    u3 = usd("03", "31", "488.00", line("20260310", "-5.00"))
    world.book("Assets:Multi", "493.00", "USD")  # what u3 opens with
    world.book("Assets:Multi", "100.00")  # and e2
    for data in (u3, u1, e2):
        world.admit(data)
    assert recorded(world, e2) == NO_PREDECESSOR
    assert recorded(world, u3) == UNCOVERED
    assert holds(world) == []
    # The USD sum from January's balance to March's, over the statements the calls left
    # in the store, though not every day between is covered: March's line only, without
    # February's. No check reads a sum across a day not covered, so it is read here.
    staging = importlib.import_module("autobook.staging")
    admission = importlib.import_module("autobook.pipeline.admission")
    store = staging.open_current(world.store)
    assert store is not None
    try:
        source = world.statement(e2)["source_account"]
        parts = admission._parts(store.admitted(source), store.staged_lines(source))
    finally:
        store.close()
    view = admission._views(parts)["USD"]
    january, march = (datetime.date(2026, month, 31).toordinal() for month in (1, 3))
    assert not view.covered(january, march)
    assert view.total(january, march) == -500
    # A USD February must carry the line itself; then it is in the USD sum, once, though
    # two admitted statements hold it: 500.00 - 7.00, then 493.00 - 5.00.
    u2 = usd("02", "28", "493.00", dollars)
    assert reasons(world, u2) == [None]
    assert recorded(world, u2) == passed(u1, 50000)
    assert recorded(world, u3) == passed(u2, 49300)
    assert holds(world) == []


# --- 4. a periodless source -------------------------------------------------------------------

P1 = old(("20260105", "-10.00"), closes="20260131", balance="990.00")
P2 = old(("20260203", "-20.00"), closes="20260228", balance="970.00")
P3 = old(closes="20260331", balance="970.00")  # without lines


def test_a_periodless_chain_admits_in_closing_date_order(world: World) -> None:
    assert reasons(world, P3, P2, P1) == [None, None, None]
    rows = [world.statement(f) for f in (P1, P2, P3)]
    assert [r["coverage_start"] for r in rows] == ["2026-01-05", "2026-02-01", "2026-03-01"]
    assert [r["periodless"] for r in rows] == [1, 1, 1]
    assert [recorded(world, f) for f in (P1, P2, P3)] == [
        NO_PREDECESSOR,
        passed(P1, 99000),
        passed(P2, 97000),
    ]
    assert world.staged(P2) == (1, 1)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (old(("20260210", "-1.00"), closes="20260215", balance="989.00"), OUT_OF_ORDER),
        (old(("20260210", "-1.00"), closes="20260228", balance="970.00"), OUT_OF_ORDER),
        (
            old(("20260228", "-1.00"), closes="20260331", balance="969.00"),
            "line before the previous statement's closing date",
        ),
        (old(("20260310", "-1.00"), closes="20260331", balance="900.00"), UNLINKED),
        (old(("20260310", "-1.00"), closes="20260331", balance=None), NO_BALANCE),
        (
            old(("20260310", "-1.00"), closes="20260331", balance="969.00", asof=None),
            NO_BALANCE,
        ),
        (
            old(("20260310", "-1.00"), closes="20260331", balance="969.00", asof="20260401"),
            DATES,
        ),
        (
            old(("20260310", "-1.00"), closes="20260331", balance="969.00", asof="20260320"),
            DATES,
        ),
        (
            old(("20260310", "-1.00"), closes="20260331", balance="969.00", start="20260301"),
            DATES,
        ),
        (old(closes="20260331", balance="970.00", start="20260301"), DATES),
    ],
    ids=[
        "closes-before-the-previous",
        "closes-on-the-previous-date",
        "line-on-the-previous-closing-date",
        "does-not-reconcile",
        "no-closing-balance",
        "undated-closing-balance",
        "balance-dated-after-dtend",
        "balance-dated-before-dtend",
        "dtstart-before-the-first-line",
        "dtstart-without-lines",
    ],
)
def test_a_periodless_statement_that_does_not_continue_the_chain_is_rejected(
    world: World, data: bytes, reason: str
) -> None:
    assert reasons(world, P1, P2) == [None, None]
    assert reasons(world, data) == [reason]
    assert holds(world) == []


def test_a_periodless_chain_resumes_once_the_missing_statement_is_admitted(
    world: World,
) -> None:
    world.admit(P1)
    march = old(("20260310", "-1.00"), closes="20260331", balance="969.00")
    assert reasons(world, march) == [UNLINKED]
    world.admit(P2)
    world.admit(march)
    assert recorded(world, march) == passed(P2, 97000)
    assert holds(world) == []


def test_a_periodless_statement_before_the_sources_first_is_out_of_order(world: World) -> None:
    world.book("Assets:Old", "-10.00")  # P2 opens with 990.00
    world.admit(P2)
    assert reasons(world, P1) == [OUT_OF_ORDER]
    assert holds(world) == []


def test_a_periodless_same_date_different_balance_is_a_conflict(world: World) -> None:
    assert reasons(world, P1, P2) == [None, None]
    other = old(("20260203", "-21.00"), closes="20260228", balance="969.00")
    assert reasons(world, other) == [CONFLICTING]
    assert holds(world) == [conflict(other, other, P2)]


def test_a_first_call_with_one_bad_file_admits_none(world: World) -> None:
    bad = old(("20260310", "-1.00"), closes="20260331", balance="900.00")
    assert reasons(world, P1, P2, bad, base.JAN_SAVINGS) == [MISSING, MISSING, UNLINKED, None]
    assert world.query("SELECT * FROM proposals WHERE source_account = 'Assets:Old'") == []
    assert (
        world.query("SELECT * FROM statement_lines WHERE source_account = 'Assets:Old'") == []
    )
    assert reasons(world, P1, P2) == [None, None]  # the next call starts the chain
    assert holds(world) == []


def test_the_first_call_drops_the_holds_raised_only_against_what_it_discards(
    world: World,
) -> None:
    # Two files closing on one date with different balances: whichever the order admits
    # first, the other conflicts with it, and then neither is admitted.
    other = old(("20260105", "-11.00"), closes="20260131", balance="989.00")
    assert sorted(map(str, reasons(world, P1, other))) == sorted([CONFLICTING, MISSING])
    assert holds(world) == []
    # A correction hold is not raised against a statement: it stays.
    correction = b.Txn("C-1", "20260310", "-1.00", correct_action="DELETE")
    marked = st("20260310", "20260331", "969.00", correction, **OLD)
    assert reasons(world, P1, marked)[0] == MISSING
    assert [(kind, raiser) for kind, raiser, _ in holds(world)] == [
        ("cash_correction", checksum(marked))
    ]


SEVERAL = "holds more than one statement"
# A record's CURRENCY that names a currency, and one that names none.
NAMED = "<CURRENCY>\n<CURRATE>0.92</CURRATE>\n<CURSYM>EUR</CURSYM>\n</CURRENCY>\n"
NAMELESS = "<CURRENCY>\n<CURRATE>0.92</CURRATE>\n</CURRENCY>\n"


def jan_with(currency: str) -> str:
    """The regular source's January as a statement's text, its first record holding
    ``currency`` as written."""
    return b.statement(base.jan()).replace("</STMTTRN>", f"{currency}</STMTTRN>", 1)


@pytest.mark.parametrize(
    ("stray", "reason"),
    [
        (b"this is not an OFX file", "does not parse as OFX"),
        (base.file_of(base.jan(acctid="ACCT-9999")), "account identity is not configured"),
        (base.file_of(base.jan(), base.jan(**OLD)), SEVERAL),
        # A configured cash statement beside an investment statement no source maps.
        (base.file_of(base.jan(), b.investment_statement()), SEVERAL),
        # Two statements of the regular source, the first with its CURDEF written twice:
        # refused for holding several, it would not parse if it held one.
        (
            base.file_of(base.jan(), base.jan()).replace(
                b"<CURDEF>EUR", b"<CURDEF>EUR<CURDEF>EUR", 1
            ),
            SEVERAL,
        ),
        # The same, misshapen in the second statement, which is not the one the reader
        # keeps: a record's CURRENCY there names no currency.
        (base.file_of(base.jan(), jan_with(NAMELESS)), SEVERAL),
    ],
    ids=[
        "does-not-parse",
        "not-configured",
        "statements-of-several-sources",
        "with-an-investment-statement",
        "several-statements-one-malformed",
        "several-statements-a-later-one-malformed",
    ],
)
def test_a_file_attributed_to_no_single_source_starts_no_periodless_chain(
    world: World, stray: bytes, reason: str
) -> None:
    first, second = reasons(world, P1, stray)
    assert first == MISSING
    assert second == reason
    assert world.staged(P1) == (0, 0)
    assert world.query("SELECT * FROM statement_lines") == []
    # A chain already started is not held back by it.
    world.admit(P1)
    assert reasons(world, P2, stray)[0] is None


def test_a_rejected_file_of_another_source_does_not_stop_a_periodless_chain(
    world: World,
) -> None:
    bad = base.file_of(base.jan(txns=[line("20251231", "-1.00")]))
    assert reasons(world, P1, bad) == [None, "line dated before the period starts"]


def test_several_well_formed_statements_of_another_source_do_not_stop_a_periodless_chain(
    world: World,
) -> None:
    # Two statements of the regular source, a record's CURRENCY in the second naming one:
    # refused for holding several, the file is attributed to that source all the same.
    several = base.file_of(base.jan(), jan_with(NAMED))
    assert reasons(world, P1, several) == [None, SEVERAL]


def _setting(world: World, old_text: str, new_text: str) -> None:
    text = world.config.read_text(encoding="utf-8")
    assert old_text in text
    world.config.write_text(text.replace(old_text, new_text), encoding="utf-8")


@pytest.mark.parametrize("started", ["periodless", "with-periods"])
def test_a_changed_periodless_setting_is_refused_with_exit_3_and_writes_nothing(
    world: World, started: str
) -> None:
    if started == "periodless":
        world.admit(P1)
        _setting(world, "periodless = true\n", "periodless = false\n")
    else:
        world.admit(JAN)
        _setting(world, 'acctid = "ACCT-0001"\n', 'acctid = "ACCT-0001"\nperiodless = true\n')
    before = world.snapshot()
    marked = base.file_of(
        base.jan(txns=[b.Txn("C-1", "20260105", "-1.00", correct_action="DELETE")])
    )
    result = world.propose(world.put(base.card_file()), world.put(marked))
    assert result.code == 3, result.err
    assert "periodless" in result.err
    assert result.out == ""
    assert world.snapshot() == before


def test_a_source_no_longer_configured_is_not_compared(world: World) -> None:
    world.admit(P1)
    text = world.config.read_text(encoding="utf-8")
    sources = text.split("[[sources]]")
    kept = [s for s in sources if 'acctid = "ACCT-0004"' not in s]
    assert len(kept) == len(sources) - 1
    world.config.write_text("[[sources]]".join(kept), encoding="utf-8")
    world.admit(JAN)


def test_a_periodless_source_has_one_currency(world: World) -> None:
    _setting(
        world,
        'currencies = ["EUR"]\nperiodless = true',
        'currencies = ["EUR", "USD"]\nperiodless = true',
    )
    assert reasons(world, P1) == ["periodless source configured with more than one currency"]


def test_a_periodless_chain_does_not_go_on_in_another_currency(world: World) -> None:
    ledger = world.root / "ledger.beancount"
    text = ledger.read_text(encoding="utf-8")
    ledger.write_text(
        text.replace("open Assets:Old EUR", "open Assets:Old EUR,USD"), encoding="utf-8"
    )
    world.admit(P1)
    _setting(
        world,
        'currencies = ["EUR"]\nperiodless = true',
        'currencies = ["USD"]\nperiodless = true',
    )
    dollars = old(closes="20260228", balance="990.00", curdef="USD")
    assert reasons(world, dollars) == ["currency differs from the periodless chain's"]
