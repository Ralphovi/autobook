"""The correlator's pairing of transfers that have neither side booked, and the
reservations it holds in ``transfers_pending``.

Design: proposal 0005 section 7; AGENTS.md, *A transfer is booked once*. The rows are
built directly, with no classifier, and every one is synthetic. The staging store is real,
in ``tmp_path``.

Only modules that exist without the pairing are imported, and its names are reached inside
the test bodies, so each case fails in its own body where the pairing is missing.
"""

from __future__ import annotations

import datetime
import itertools
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from autobook import staging
from autobook.pipeline import correlator

A = "Assets:Checking"
B = "Assets:Savings"
C = "Assets:Card"
D = "Assets:Wallet"
GONE = "Assets:Closed"  # admitted statements, no longer mapped
FEES = "Expenses:Fees"
FOOD = "Expenses:Food"
PAY = "Income:Salary"
SOURCES = (A, B, C, D)  # configuration order

DAY = datetime.date(2026, 3, 10)

CREATE = ("create", None)
PENDING = ("queue", "pending transfer")
DISAGREE = ("queue", "transfer amounts disagree")
NOT_BOOKABLE = ("queue", "counterpart not bookable")
AMBIGUOUS = ("queue", "ambiguous transfer")
NOT_HERE = (None, None)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[staging.Store]:
    opened = staging.open_store(tmp_path / "state" / "staging.sqlite3")
    yield opened
    opened.close()


def row(
    proposal_id: str,
    account: str,
    cents: int,
    *postings: tuple[str, int],
    offset: int = 0,
    currency: str = "EUR",
    status: str = "pending",
    **flags: bool,
) -> Any:
    """A ``TransferRow``; ``postings`` are its destinations, the source posting left out."""
    return correlator.TransferRow(
        proposal_id,
        account,
        DAY + datetime.timedelta(days=offset),
        cents,
        currency,
        status,
        tuple((tuple(to.split(":")), amount) for to, amount in postings),
        **flags,
    )


def run(
    store: staging.Store,
    *rows: Any,
    sources: Sequence[str] = SOURCES,
    unmapped: Sequence[str] = (),
) -> dict[str, tuple[str | None, str | None]]:
    with store.transaction():
        # An iterator, which can be read only once: the pass takes any iterable.
        results = correlator.correlate_transfers(iter(rows), sources, unmapped, store)
    return {pid: (found.outcome, found.queue_reason) for pid, found in results.items()}


def held(store: staging.Store) -> list[tuple[str, str]]:
    """The reservations, each as its holder and the account it expects the line in."""
    return [(r.proposal_id, r.counterpart_account) for r in store.reservations()]


# --- the pair and the side that is kept ---------------------------------------------------


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize(("cents", "currency"), [(10000, "EUR"), (1, "USD")])
def test_two_sides_are_one_create_and_the_kept_side_reserves_the_other(
    store: staging.Store, cents: int, currency: str, flip: bool
) -> None:
    rows = [
        row("a", A, -cents, (B, cents), currency=currency),
        row("b", B, cents, (A, -cents), currency=currency, offset=2),
    ]

    assert run(store, *(rows[::-1] if flip else rows)) == {"a": CREATE, "b": PENDING}
    assert store.reservations() == [
        staging.Reservation(
            B,
            cents,
            currency,
            DAY - datetime.timedelta(days=5),
            DAY + datetime.timedelta(days=5),
            "a",
        )
    ]


@pytest.mark.parametrize("sources", [(A, B), (B, A)])
@pytest.mark.parametrize(
    "to_b",
    [
        pytest.param(((B, 10000),), id="one leg"),
        pytest.param(((B, 6000), (B, 4000)), id="two legs, summed"),
    ],
)
def test_the_fee_bearing_side_is_kept_whatever_the_order(
    store: staging.Store, sources: tuple[str, str], to_b: tuple[tuple[str, int], ...]
) -> None:
    fee = row("a", A, -10500, *to_b, (FEES, 500))
    plain = row("b", B, 10000, (A, -10000))

    assert run(store, plain, fee, sources=sources) == {"a": CREATE, "b": PENDING}
    assert held(store) == [("a", B)]


@pytest.mark.parametrize(
    ("sources", "kept", "other", "account"), [((A, B), "a", "b", B), ((B, A), "b", "a", A)]
)
def test_configuration_order_breaks_a_tie(
    store: staging.Store, sources: tuple[str, str], kept: str, other: str, account: str
) -> None:
    rows = (row("a", A, -10000, (B, 10000)), row("b", B, 10000, (A, -10000)))

    assert run(store, *rows, sources=sources) == {kept: CREATE, other: PENDING}
    assert held(store) == [(kept, account)]


def test_amounts_that_neither_side_represents_queue_both(store: staging.Store) -> None:
    results = run(store, row("a", A, -10500, (B, 10500)), row("b", B, 9800, (A, -9800)))

    assert results == {"a": DISAGREE, "b": DISAGREE}
    assert store.reservations() == []


@pytest.mark.parametrize(("offset", "paired"), [(-5, True), (5, True), (-6, False), (6, False)])
def test_the_window_is_five_days_either_side(
    store: staging.Store, offset: int, paired: bool
) -> None:
    results = run(
        store,
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (A, -10000), offset=offset),
    )

    assert results == {"a": CREATE, "b": PENDING if paired else CREATE}


@pytest.mark.parametrize(
    ("day", "inward", "window"),
    [
        pytest.param(
            datetime.date.min,
            1,
            (datetime.date.min, datetime.date(1, 1, 6)),
            id="the first day",
        ),
        pytest.param(
            datetime.date.max,
            -1,
            (datetime.date(9999, 12, 26), datetime.date.max),
            id="the last day",
        ),
    ],
)
def test_the_window_ends_with_the_calendar(
    store: staging.Store,
    day: datetime.date,
    inward: int,
    window: tuple[datetime.date, datetime.date],
) -> None:
    # An OFX date can be any day of the calendar, and one such line must not stop the rest.
    edge = (day - DAY).days
    results = run(
        store,
        row("a", A, -10000, (B, 10000), offset=edge),
        row("b", B, 10000, (PAY, -10000), offset=edge + 5 * inward),
        row("late", B, 10000, (PAY, -10000), offset=edge + 6 * inward),
        row("o", C, -777, (FOOD, 777)),
    )

    assert results == {"a": CREATE, "b": PENDING, "late": CREATE, "o": CREATE}
    assert store.reservations() == [staging.Reservation(B, 10000, "EUR", *window, "a")]


@pytest.mark.parametrize(
    ("cents", "postings", "nearest"),
    [
        pytest.param(-(2**63), ((B, 2**63),), 2**63 - 1, id="above the range"),
        pytest.param(2**63 - 1, ((B, -(2**63) - 1), (FEES, 2)), -(2**63), id="below the range"),
    ],
)
def test_a_reservation_no_line_can_match_is_not_held(
    store: staging.Store, cents: int, postings: tuple[tuple[str, int], ...], nearest: int
) -> None:
    # An OFX amount goes down to -2**63 cents and up to 2**63 - 1, so no line can carry the
    # other side of `a`. That must not stop the rest, and the line one cent off is not what
    # `a` expects.
    results = run(
        store,
        row("a", A, cents, *postings),
        row("b", B, nearest, (PAY, -nearest)),
        row("o", C, -777, (FOOD, 777)),
    )

    assert results == {"a": CREATE, "b": CREATE, "o": CREATE}
    assert store.reservations() == []


@pytest.mark.parametrize("cents", [-(2**63), 2**63 - 1])
def test_the_largest_amounts_a_line_can_have_are_reserved(
    store: staging.Store, cents: int
) -> None:
    results = run(
        store,
        row("a", A, -cents, (B, cents)),
        row("b", B, cents, (PAY, -cents)),
    )

    assert results == {"a": CREATE, "b": PENDING}
    assert [(r.proposal_id, r.amount) for r in store.reservations()] == [("a", cents)]


def test_a_row_reserves_nothing_in_its_own_account(store: staging.Store) -> None:
    results = run(
        store,
        row("a", A, -10000, (A, 4000), (FOOD, 6000)),
        row("a2", A, 4000, (PAY, -4000)),
    )

    assert results == {"a": CREATE, "a2": CREATE}
    assert store.reservations() == []


# --- more than one possible counterpart ----------------------------------------------------


@pytest.mark.parametrize("eligible", [True, False])
def test_two_possible_counterparts_queue_the_whole_group(
    store: staging.Store, eligible: bool
) -> None:
    results = run(
        store,
        row("a1", A, -10000, (B, 10000)),
        row("a2", A, -10000, (B, 10000), eligible=eligible),
        row("b", B, 10000, (A, -10000)),
    )

    assert results == {
        "a1": AMBIGUOUS,
        "a2": AMBIGUOUS if eligible else NOT_HERE,
        "b": AMBIGUOUS,
    }
    assert store.reservations() == []


def test_the_group_is_the_connected_component(store: staging.Store) -> None:
    rows = (
        row("a1", A, -10000, (B, 10000), offset=1),
        row("a2", A, -10000, (B, 10000), offset=6),
        row("b1", B, 10000, (A, -10000), offset=4),  # within reach of a1 and a2
        row("b2", B, 10000, (A, -10000), offset=10),  # within reach of a2 only
    )

    assert run(store, *rows) == dict.fromkeys(("a1", "a2", "b1", "b2"), AMBIGUOUS)
    assert store.reservations() == []


# --- a row that posts into two of the user's accounts ---------------------------------------
# Each case runs with the two legs in either order: neither may stand for both.


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize(
    ("account", "eligible", "own", "others", "reserved"),
    [
        pytest.param(A, True, CREATE, PENDING, [(C, 20000), (B, 10000)], id="kept"),
        pytest.param(A, False, NOT_HERE, NOT_BOOKABLE, [], id="ineligible"),
        pytest.param(GONE, True, NOT_HERE, NOT_BOOKABLE, [], id="unmapped"),
    ],
)
def test_a_row_into_two_accounts_expects_a_line_in_each(
    store: staging.Store,
    account: str,
    eligible: bool,
    own: tuple[str | None, ...],
    others: tuple[str | None, ...],
    reserved: list[tuple[str, int]],
    flip: bool,
) -> None:
    legs = ((B, 10000), (C, 20000))
    results = run(
        store,
        row("a", account, -30000, *(legs[::-1] if flip else legs), eligible=eligible),
        row("b", B, 10000, (PAY, -10000)),
        row("c", C, 20000, (PAY, -20000)),
        row("c2", C, 10000, (PAY, -10000)),  # what B should show, not C
        unmapped=(GONE,),
    )

    assert results == {"a": own, "b": others, "c": others, "c2": CREATE}
    assert [(r.counterpart_account, r.amount) for r in store.reservations()] == reserved


@pytest.mark.parametrize("flip", [False, True])
def test_the_other_side_is_found_in_either_account(store: staging.Store, flip: bool) -> None:
    # The other side is in C, where the fee is left in: neither side represents both.
    legs = ((B, 10000), (C, 20500))
    results = run(
        store,
        row("a", A, -30500, *(legs[::-1] if flip else legs)),
        row("c", C, 20000, (A, -20000)),
    )

    assert results == {"a": DISAGREE, "c": DISAGREE}
    assert store.reservations() == []


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize(("second", "outcome"), [(C, AMBIGUOUS), (GONE, NOT_HERE)])
def test_a_possible_counterpart_in_each_account_is_ambiguous(
    store: staging.Store, second: str, outcome: tuple[str | None, ...], flip: bool
) -> None:
    legs = ((B, 10000), (second, 20000))
    results = run(
        store,
        row("a", A, -30000, *(legs[::-1] if flip else legs)),
        row("b", B, 10000, (A, -10000)),
        row("c", second, 20000, (A, -20000)),
        unmapped=(GONE,),
    )

    assert results == {"a": AMBIGUOUS, "b": AMBIGUOUS, "c": outcome}
    assert store.reservations() == []


# --- what is no pair ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        pytest.param(-10000, -10000, id="two debits"),
        pytest.param(10000, 10000, id="two credits"),
        pytest.param(0, 10000, id="a line of zero"),
    ],
)
def test_two_lines_without_opposite_signs_are_two_movements(
    store: staging.Store, a: int, b: int
) -> None:
    rows = (row("a", A, a, (B, -a)), row("b", B, b, (A, -b)))

    assert run(store, *rows) == {"a": CREATE, "b": CREATE}
    assert held(store) == [("a", B), ("b", A)]


def test_a_matched_row_is_nobodys_counterpart(store: staging.Store) -> None:
    results = run(
        store,
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (A, -10000)),
        row("b2", B, 10000, (A, -10000), matched=True),
    )

    assert results == {"a": CREATE, "b": PENDING, "b2": NOT_HERE}


def test_two_currencies_are_never_paired(store: staging.Store) -> None:
    rows = (
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (A, -10000), currency="USD"),
    )

    assert run(store, *rows) == {"a": CREATE, "b": CREATE}


# --- across batches --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("postings", "alone"),
    [
        pytest.param(((PAY, -10000),), CREATE, id="proposed elsewhere"),
        pytest.param((), NOT_HERE, id="no proposal"),
    ],
)
def test_a_reservation_queues_a_later_line_that_the_pairing_cannot_catch(
    store: staging.Store, postings: tuple[tuple[str, int], ...], alone: tuple[str | None, ...]
) -> None:
    first = row("a", A, -10000, (B, 10000))
    later = row("b", B, 10000, *postings, offset=3)

    assert run(store, later) == {"b": alone}  # it is the reservation that queues it
    assert run(store, first) == {"a": CREATE}
    assert held(store) == [("a", B)]
    assert run(store, first, later) == {"a": CREATE, "b": PENDING}
    assert held(store) == [("a", B)]


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        pytest.param({"currency": "USD"}, CREATE, id="another currency"),
        pytest.param({"cents": 9999}, CREATE, id="another amount"),
        pytest.param({"offset": 6}, CREATE, id="outside the window"),
        pytest.param({"offset": -5}, PENDING, id="the window's first day"),
        pytest.param({"matched": True}, NOT_HERE, id="already matched"),
    ],
)
def test_a_reservation_is_for_one_amount_currency_and_window(
    store: staging.Store, changed: dict[str, Any], expected: tuple[str | None, ...]
) -> None:
    later = {"cents": 10000, **changed}
    results = run(
        store,
        row("a", A, -10000, (B, 10000)),
        row("b", B, later.pop("cents"), (PAY, -10000), **later),
    )

    assert results == {"a": CREATE, "b": expected}


# --- a side that is never kept --------------------------------------------------------------


@pytest.mark.parametrize("kind", ["ineligible", "unmapped"])
@pytest.mark.parametrize("proposal", ["into the account", "elsewhere", "none"])
def test_the_counterpart_of_a_side_that_cannot_be_booked_is_queued(
    store: staging.Store, kind: str, proposal: str
) -> None:
    other = GONE if kind == "unmapped" else A
    postings: tuple[tuple[str, int], ...] = {
        "into the account": ((other, -10000),),
        "elsewhere": ((PAY, -10000),),
        "none": (),
    }[proposal]

    results = run(
        store,
        row("x", other, -10000, (B, 10000), eligible=kind != "ineligible"),
        row("b", B, 10000, *postings),
        unmapped=(GONE,),
    )

    assert results == {"x": NOT_HERE, "b": NOT_BOOKABLE}
    assert store.reservations() == []


@pytest.mark.parametrize("kind", ["ineligible", "unmapped"])
@pytest.mark.parametrize(
    "to_b",
    [
        # No reservation for B +100.00 would come from this one: only the pairing queues `b`.
        pytest.param(((B, 10500),), id="a side with the fee left in"),
        pytest.param(((B, 10000), (FEES, 500)), id="a side with the fee split off"),
    ],
)
def test_the_other_side_of_a_pair_with_a_fee_is_not_booked_alone(
    store: staging.Store, kind: str, to_b: tuple[tuple[str, int], ...]
) -> None:
    other = GONE if kind == "unmapped" else A

    results = run(
        store,
        row("x", other, -10500, *to_b, eligible=kind != "ineligible"),
        row("b", B, 10000, (other, -10000)),
        unmapped=(GONE,),
    )

    assert results == {"x": NOT_HERE, "b": NOT_BOOKABLE}
    assert store.reservations() == []


def test_every_line_that_such_rows_would_have_reserved_is_queued(store: staging.Store) -> None:
    results = run(
        store,
        row("x", A, -10000, (B, 10000), eligible=False),
        row("y", GONE, -20000, (C, 20000)),
        row("b1", B, 10000, (PAY, -10000)),
        row("b2", B, 10000, offset=3),
        row("c", C, 20000, (PAY, -20000)),
        unmapped=(GONE,),
    )

    assert results == {
        **dict.fromkeys(("x", "y"), NOT_HERE),
        **dict.fromkeys(("b1", "b2", "c"), NOT_BOOKABLE),
    }


@pytest.mark.parametrize(
    ("account", "eligible"),
    [pytest.param(B, False, id="ineligible"), pytest.param(GONE, True, id="unmapped")],
)
def test_a_reservation_does_not_decide_a_line_that_cannot_be_booked(
    store: staging.Store, account: str, eligible: bool
) -> None:
    # `x` proposes nothing into A, so `a` has no other side here and is kept.
    results = run(
        store,
        row("a", A, -10000, (account, 10000)),
        row("x", account, 10000, (PAY, -10000), eligible=eligible),
        unmapped=(GONE,),
    )

    assert results == {"a": CREATE, "x": NOT_HERE}
    assert held(store) == [("a", account)]


def _held(proposal_id: str, account: str, cents: int, *to: tuple[str, int], **more: Any) -> Any:
    """A row the FX-leg gate holds."""
    return row(proposal_id, account, cents, *to, eligible=False, gate_held=True, **more)


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("to", [((D, -10000),), ((PAY, -10000),), ()])
def test_a_line_the_gate_holds_is_the_other_side_wherever_it_leads(
    store: staging.Store, to: tuple[tuple[str, int], ...], flip: bool
) -> None:
    # Unlike the ineligible `x` above: the rule that leads `x` elsewhere may be wrong.
    rows = [row("a", A, -10000, (B, 10000)), _held("x", B, 10000, *to)]

    assert run(store, *(rows[::-1] if flip else rows)) == {"a": NOT_BOOKABLE, "x": NOT_HERE}
    assert held(store) == []


@pytest.mark.parametrize(
    "line",
    [
        pytest.param({"cents": 9999}, id="another-amount"),
        pytest.param({"account": C}, id="another-account"),
        pytest.param({"currency": "USD"}, id="another-currency"),
        pytest.param({"offset": 6}, id="outside-the-window"),
        pytest.param({"matched": True}, id="booked-already"),
    ],
)
def test_a_held_line_that_the_row_would_not_reserve_is_not_its_other_side(
    store: staging.Store, line: dict[str, Any]
) -> None:
    given: dict[str, Any] = {"account": B, "cents": 10000} | line
    results = run(store, row("a", A, -10000, (B, 10000)), _held("x", **given))

    assert results == {"a": CREATE, "x": NOT_HERE}


@pytest.mark.parametrize("sources", [SOURCES, SOURCES[::-1]])
def test_a_held_line_beside_the_other_side_queues_nothing(
    store: staging.Store, sources: Sequence[str]
) -> None:
    results = run(
        store,
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (A, -10000)),
        _held("x", B, 10000, (D, -10000)),
        sources=sources,
    )

    first, second = ("a", "b") if sources == SOURCES else ("b", "a")
    assert results == {first: CREATE, second: PENDING, "x": NOT_HERE}


def test_a_held_line_queues_a_row_whose_other_side_is_in_another_account(
    store: staging.Store,
) -> None:
    # `c` is the other side in C, and says nothing of the line in B.
    results = run(
        store,
        row("a", A, -30000, (B, 10000), (C, 20000)),
        row("c", C, 20000, (A, -20000)),
        _held("x", B, 10000, (D, -10000)),
    )

    assert results == {"a": NOT_BOOKABLE, "c": PENDING, "x": NOT_HERE}
    assert held(store) == []


def test_the_pairings_reason_comes_before_a_held_line(store: staging.Store) -> None:
    results = run(
        store,
        row("a", A, -30000, (B, 10000), (C, 20000)),
        row("c1", C, 20000, (A, -20000)),
        row("c2", C, 20000, (A, -20000)),
        _held("x", B, 10000, (D, -10000)),
    )

    assert results == {**dict.fromkeys(("a", "c1", "c2"), AMBIGUOUS), "x": NOT_HERE}


def test_a_side_that_cannot_be_booked_queues_no_line_of_another_currency(
    store: staging.Store,
) -> None:
    results = run(
        store,
        row("a", A, -10000, (B, 10000), eligible=False),
        row("b", B, 10000, (A, -10000), currency="USD"),
    )

    assert results == {"a": NOT_HERE, "b": CREATE}


def test_the_pairings_reason_comes_first(store: staging.Store) -> None:
    # `x` would have reserved `b`, and `k` reserves it too. The pairing queues `b` already,
    # as the side that loses to `a`.
    results = run(
        store,
        row("x", C, -10000, (B, 10000), eligible=False),
        row("k", D, -10000, (B, 10000)),
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (A, -10000)),
    )

    assert results == {"x": NOT_HERE, "k": CREATE, "a": CREATE, "b": PENDING}


def test_not_bookable_comes_before_pending_and_releases_nothing(store: staging.Store) -> None:
    # The pairing keeps `b`; `x` would have reserved it, and so does `k`. Its other side
    # stays queued.
    results = run(
        store,
        row("x", C, -10000, (B, 10000), eligible=False),
        row("k", D, -10000, (B, 10000)),
        row("b", B, 10000, (A, -10000)),
        row("a", A, -10000, (B, 10000)),
        sources=(B, A, C, D),
    )

    assert results == {"x": NOT_HERE, "k": CREATE, "b": NOT_BOOKABLE, "a": PENDING}
    assert held(store) == [("k", B)]


@pytest.mark.parametrize(
    ("cents", "fee", "sources"),
    [
        pytest.param(-10000, (), (A, B, C), id="a tie"),
        pytest.param(-10500, ((FEES, 500),), (B, A, C), id="the side with the fee"),
    ],
)
def test_a_reservation_for_the_kept_side_does_not_release_the_other(
    store: staging.Store,
    cents: int,
    fee: tuple[tuple[str, int], ...],
    sources: tuple[str, ...],
) -> None:
    # The pairing keeps `a`, and `k` expects `a`'s line.
    results = run(
        store,
        row("a", A, cents, (B, 10000), *fee),
        row("b", B, 10000, (A, -10000)),
        row("k", C, -cents, (A, cents)),
        sources=sources,
    )

    assert results == {"a": PENDING, "b": PENDING, "k": CREATE}
    assert held(store) == [("k", A)]


# --- projection ------------------------------------------------------------------------------


def test_the_creates_and_matches_move_each_account_by_its_lines(store: staging.Store) -> None:
    # A transfer whose first side was applied before, so its line is not in the pass's
    # input: C's line made the entry, and `t3a` below is matched to it.
    applied = row("t3c", C, -5000, (A, 5000))
    rows = (
        # equal amounts
        row("t1a", A, -10000, (B, 10000)),
        row("t1b", B, 10000, (A, -10000), offset=1),
        # a fee, the fee-bearing side listed later
        row("t2b", B, -20500, (C, 20000), (FEES, 500)),
        row("t2c", C, 20000, (B, -20000), offset=2),
        # the second side of the booked transfer
        row("t3a", A, 5000, (C, -5000), matched=True),
        # one payment into both other accounts, one of its lines proposed elsewhere; out of
        # the first transfer's window, for `t4b` could be the other side of `t1a` too
        row("t4a", A, -70000, (B, 30000), (C, 40000), offset=20),
        row("t4b", B, 30000, (A, -30000), offset=20),
        row("t4c", C, 40000, (PAY, -40000), offset=24),
        # ordinary lines, one of them between a transfer's days and of its amount
        row("o1", A, -10000, (FOOD, 10000)),
        row("o2", B, 123456, (PAY, -123456)),
        row("o3", C, -777, (FOOD, 700), (FEES, 77)),
    )

    results = run(store, *rows)

    moved = dict.fromkeys((A, B, C), 0)
    for booked in (applied, *(r for r in rows if results[r.proposal_id] == CREATE)):
        moved[booked.source_account] += booked.amount_cents
        for path, cents in booked.postings:
            account = ":".join(path)
            if account in moved:
                moved[account] += cents
    assert moved == {
        account: sum(r.amount_cents for r in (applied, *rows) if r.source_account == account)
        for account in moved
    }
    assert results == {
        "t1a": CREATE,
        "t1b": PENDING,
        "t2b": CREATE,
        "t2c": PENDING,
        "t3a": NOT_HERE,
        "t4a": CREATE,
        "t4b": PENDING,
        "t4c": PENDING,
        **dict.fromkeys(("o1", "o2", "o3"), CREATE),
    }


# --- the reservations are computed anew -----------------------------------------------------


def test_a_re_pairing_moves_the_reservation_and_leaves_none_behind(
    store: staging.Store,
) -> None:
    rows = (row("a", A, -10000, (B, 10000)), row("b", B, 10000, (A, -10000)))

    run(store, *rows, sources=(A, B))
    assert held(store) == [("a", B)]
    run(store, *rows, sources=(B, A))
    assert held(store) == [("b", A)]
    before = store.reservations()
    run(store, *rows, sources=(B, A))
    assert store.reservations() == before
    run(store)
    assert store.reservations() == []


def test_the_reservations_are_written_in_the_callers_transaction(
    store: staging.Store,
) -> None:
    run(store, row("a", A, -10000, (B, 10000)))
    before = store.reservations()

    with pytest.raises(RuntimeError), store.transaction():  # noqa: PT012
        store.count_corrections({"any-rule": 1})  # a write of the caller's own
        correlator.correlate_transfers([row("c", C, -200, (D, 200))], SOURCES, (), store)
        raise RuntimeError("the call fails after the pairing")

    assert store.reservations() == before
    assert store.rule_corrections() == {}


# --- approved rows ---------------------------------------------------------------------------


def test_an_approved_row_holds_a_reservation(store: staging.Store) -> None:
    results = run(
        store,
        row("a", A, -10000, (B, 10000), status="approved"),
        row("b", B, 10000, (PAY, -10000)),
    )

    assert results == {"a": CREATE, "b": PENDING}
    assert held(store) == [("a", B)]


def test_the_status_plays_no_part_in_the_side_choice(store: staging.Store) -> None:
    results = run(
        store,
        row("a", A, -10000, (B, 10000), status="approved"),
        row("b", B, 10000, (A, -10000)),
        sources=(B, A),
    )

    assert results == {"a": PENDING, "b": CREATE}
    assert held(store) == [("b", A)]


# --- reservations in rounds -------------------------------------------------------------------


def test_a_chain_of_reservations_does_not_depend_on_the_input_order(
    store: staging.Store,
) -> None:
    rows = (
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (C, -10000)),
        row("c", C, -10000, (FOOD, 10000)),
    )

    for order in itertools.permutations(rows):
        assert run(store, *order) == {"a": CREATE, "b": PENDING, "c": CREATE}
        assert held(store) == [("a", B)]


def test_a_row_that_a_queued_one_releases_queues_the_next(store: staging.Store) -> None:
    rows = (
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (C, -10000)),
        row("c", C, -10000, (D, 10000)),
        row("d", D, 10000, (PAY, -10000)),
    )

    for order in itertools.permutations(rows):
        assert run(store, *order) == {"a": CREATE, "b": PENDING, "c": CREATE, "d": PENDING}
        assert held(store) == [("a", B), ("c", D)]


def test_a_ring_of_reservations_is_queued_as_a_whole(store: staging.Store) -> None:
    rows = (
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (C, -10000)),
        row("c", C, -10000, (D, 10000)),
        row("d", D, 10000, (A, -10000)),
    )

    for order in itertools.permutations(rows):
        assert run(store, *order) == dict.fromkeys("abcd", PENDING)
        assert store.reservations() == []


def test_a_line_that_only_a_ring_reserves_is_queued_with_it(store: staging.Store) -> None:
    ring = (
        row("a", A, -10000, (B, 10000)),
        row("b", B, 10000, (C, -10000)),
        row("c", C, -10000, (D, 10000)),
        row("d", D, 10000, (A, -10000)),
    )
    also = row("b2", B, 10000, (PAY, -10000))  # what `a` would reserve, as `b` is

    assert run(store, *ring, also) == dict.fromkeys(("a", "b", "c", "d", "b2"), PENDING)
    assert store.reservations() == []


# --- rows the pairing does not decide ---------------------------------------------------------


def test_rows_the_pairing_does_not_decide_have_no_reason(store: staging.Store) -> None:
    results = run(
        store,
        row("ineligible", A, -100, (FOOD, 100), eligible=False),
        row("unmapped", GONE, -200, (FOOD, 200)),
        row("matched", B, -300, (C, 300), matched=True),
        row("bare", C, -400),
        unmapped=(GONE,),
    )

    assert results == dict.fromkeys(("ineligible", "unmapped", "matched", "bare"), NOT_HERE)
    assert store.reservations() == []


@pytest.mark.parametrize("b_kind", ["ineligible", "unmapped"])
def test_two_sides_that_cannot_be_booked_are_both_not_decided(
    store: staging.Store, b_kind: str
) -> None:
    other = GONE if b_kind == "unmapped" else B

    results = run(
        store,
        row("a", A, -10000, (other, 10000), eligible=False),
        row("b", other, 10000, (A, -10000), eligible=b_kind != "ineligible"),
        unmapped=(GONE,),
    )

    assert results == {"a": NOT_HERE, "b": NOT_HERE}


def test_a_row_of_an_unknown_account_is_refused(store: staging.Store) -> None:
    rows = [row(name, A, -100, (FOOD, 100)) for name in ("a", "b")]
    rows.insert(1, row("stray", GONE, -100, (FOOD, 100)))

    with pytest.raises(ValueError, match="neither a source nor an unmapped one"):
        run(store, *rows)
