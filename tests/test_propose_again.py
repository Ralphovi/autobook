"""``autobook propose`` searches again for the rows the user skipped.

Proposal 0005 section 7: ``s`` means "not now", so a skipped row returns on the next run,
and a ``match_existing`` search then finds the entry the user may have booked by hand.
Every statement is built by ``tests/fixtures/synthetic/ofx_builder.py``; the ledger, the
rules file and the configuration are written to ``tmp_path``, and everything in them is
invented. The commands are called as ``autobook.cli.main([...])``, and staging is read back
with the standard library's ``sqlite3``. The world is ``test_propose_typed_over``'s. What
no command writes yet is set with SQL: an ``applied`` or ``unverified`` row, a match the
user chose or rebound, a skipped row that is ``out_of_scope``, and a ``rejected`` one.

Nothing of Autobook is imported at module scope or in a fixture: a missing module must
fail a test, not the collection.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_propose_classify import marked, rule, shown, trade
from tests.test_propose_correlate import RULES, A, B
from tests.test_propose_typed_over import (
    AMBIGUOUS,
    ELSEWHERE,
    FEES,
    FOOD,
    Books,
    M,
    R,
    X,
    saved_as,
)

POSSIBLE = "possible FX leg"
CONVERSION = "the entry moves more than one currency"


class Again(Books):
    """:class:`Books` that marks rows ``s`` and checks that they return."""

    def skip(self, account: str | None = None, memo: str = X) -> str:
        """Mark the row ``s``, typed over with ``account``; the review as saved."""
        saved = marked(self.review(), self.row(memo), "s", account)
        result = self.decide(saved)
        assert result.code == 0, result.err
        assert self.row(memo)["status"] == "skipped"
        return saved

    def assert_returned(self, skipped: dict[str, Any], memo: str = X) -> None:
        row = self.row(memo)
        assert row["status"] == "pending"
        assert row["revision"] > skipped["revision"]


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Again:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return Again(tmp_path, capsys)


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The command leaves descriptor 1 on standard error; put it back after each test."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


# --- 1. skipped comes back ---------------------------------------------------------------


def test_a_skipped_row_comes_back_and_the_review_it_was_skipped_in_is_stale(
    world: Again,
) -> None:
    world.start(("GROCER TWO", -700, 11))
    old = world.skip()
    skipped = world.row(X)

    world.again()

    world.assert_returned(skipped)
    world.assert_create(X, FOOD)
    row, pending = world.row(X), world.row("GROCER TWO")
    for column in ("disposition", "queue_reason", "proposed_account", "method", "rule_id"):
        assert row[column] == pending[column], column
    assert world.shown_as(world.review()) == ("?", FOOD)
    before = world.snapshot()["proposals"]
    stale = world.decide(marked(old, row, "a"))
    assert stale.code == 3, stale.err
    assert world.snapshot()["proposals"] == before


def test_without_the_returned_row_its_old_review_still_decides_the_others(
    world: Again,
) -> None:
    """The limit the threat model names: the review is refused only while it holds the line
    of the row that returned."""
    world.start(("GROCER TWO", -700, 11))
    text = marked(world.review(), world.row(X), "s")
    result = world.decide(marked(text, world.row("GROCER TWO"), "a"))
    assert result.code == 0, result.err
    assert world.row("GROCER TWO")["status"] == "approved"
    world.again()
    returned = world.row(X)
    assert returned["status"] == "pending"

    withdrawn = marked(text, world.row("GROCER TWO"), "?")
    assert world.decide(withdrawn).code == 3
    assert world.row("GROCER TWO")["status"] == "approved"
    shown_id = world.proposal(X)[-6:]
    rest = "".join(
        line for line in withdrawn.splitlines(keepends=True) if shown_id not in line.split()
    )
    assert rest != withdrawn
    result = world.decide(rest)

    assert result.code == 0, result.err
    assert world.row("GROCER TWO")["status"] == "pending"
    assert world.row(X) == returned


# --- 1b. an account typed over with the skip ---------------------------------------------


@pytest.mark.parametrize(
    "rules",
    [
        None,
        RULES.replace(FOOD, FEES),
        rule("other", "GROCER", FEES),
        "",
    ],
    ids=["R unchanged", "R has another target", "another rule decides", "R is removed"],
)
def test_the_typed_account_comes_back_with_the_row(world: Again, rules: str | None) -> None:
    world.start()
    world.skip(B)
    skipped, record = world.row(X), world.record()
    assert (record["proposed"], record["saved"]) == (saved_as(FOOD), saved_as(B))
    assert world.count() == 1
    if rules is not None:
        world.rules(rules)

    world.again()

    world.assert_returned(skipped)
    assert world.proposal_of() == ("create", None, B)
    row = world.row(X)
    assert (row["method"], row["rule_id"]) == ("rule", R)
    assert world.record() == record
    assert world.count() == 1
    assert len(world.of_the_rule()) == 1
    text = world.review()
    assert world.shown_as(text) == ("?", B)
    world.save(text, "a")
    assert world.decision_of() == ("approved", B)
    assert world.count() == 1


def test_a_row_proposed_with_the_typed_account_and_then_skipped_keeps_it(
    world: Again,
) -> None:
    world.proposed_with(B)
    world.skip()
    skipped, record = world.row(X), world.record()
    assert "kept_edit" in record
    assert world.count() == 1

    world.again()

    world.assert_returned(skipped)
    assert world.proposal_of() == ("create", None, B)
    assert (world.row(X)["method"], world.row(X)["rule_id"]) == ("rule", R)
    assert world.record() == {"proposed": saved_as(FOOD), "saved": saved_as(B)}
    assert world.count() == 1
    assert len(world.of_the_rule()) == 1
    text = world.review()
    assert world.shown_as(text) == ("?", B)
    world.save(text, "a")
    assert world.decision_of() == ("approved", B)
    assert world.count() == 1


def test_a_typed_split_comes_back_with_the_row(world: Again) -> None:
    world.start()
    text = world.split(world.review(), ("6,00 EUR", FOOD), ("4,00 EUR", FEES))
    result = world.decide(marked(text, world.row(X), "s", "(split)"))
    assert result.code == 0, result.err
    skipped = world.row(X)
    assert skipped["status"] == "skipped"

    world.again()

    world.assert_returned(skipped)
    row = world.row(X)
    assert (row["disposition"], row["proposed_account"]) == ("create_split", None)
    assert [part["account"] for part in json.loads(row["proposed_splits"])] == [
        saved_as(FOOD),
        saved_as(FEES),
    ]
    assert row["human_correction"] == skipped["human_correction"]


def test_an_edit_typed_back_before_the_skip_is_gone(world: Again) -> None:
    world.proposed_with(B)
    world.skip(FOOD)
    skipped = world.row(X)
    assert "saved" not in world.record()

    world.again()

    world.assert_returned(skipped)
    world.assert_create(X, FOOD)
    assert world.row(X)["human_correction"] is None


def test_a_trade_rule_ends_the_edit_of_a_skipped_row(world: Again) -> None:
    world.start()
    world.skip(B)
    skipped = world.row(X)
    world.rules(RULES + trade("sell", A).replace("SECURITIES", "GROCER"))
    world.book(10, (A, -1000), (B, 1000))

    world.again()

    world.assert_returned(skipped)
    row = world.row(X)
    assert (row["disposition"], row["matched_entry"], row["match_source"]) == (
        "queue",
        None,
        None,
    )
    assert row["human_correction"] is None


def test_an_entry_that_moves_the_typed_account_is_the_skipped_rows_match(
    world: Again,
) -> None:
    world.start()
    world.skip(B)
    skipped, record = world.row(X), world.record()
    world.book(10, (A, -1000), (B, 1000), narration="moved")

    world.again()

    world.assert_returned(skipped)
    world.assert_matched(X, world.content_hash("moved"))
    assert world.record() == record
    assert world.count() == 1


def test_an_entry_that_does_not_move_the_typed_account_is_told_of(world: Again) -> None:
    world.start()
    world.skip(B)
    skipped = world.row(X)
    world.book(10, (A, -1000), (FEES, 1000))

    world.again()

    world.assert_returned(skipped)
    assert world.proposal_of() == ("queue", ELSEWHERE, B)
    assert world.row(X)["matched_entry"] is None


# --- 1c. a skipped possible FX leg -------------------------------------------------------


@pytest.mark.parametrize(
    "entry",
    [
        f"  {A}  -10.00 EUR\n  {FOOD}  10.00 EUR\n",
        f"  {A}  -10.00 EUR @@ 8.50 GBP\n  {M}  8.50 GBP\n",
    ],
    ids=["booked in one currency", "booked as a conversion"],
)
def test_a_skipped_possible_fx_leg_is_never_matched(world: Again, entry: str) -> None:
    # A guess, so the row is queued, not out of scope.
    world.rules(rule("to-pound", "GROCER", M) + "auto = false\n")
    world.start()
    world.assert_queued(X, POSSIBLE)
    world.skip()
    skipped = world.row(X)
    world.entries.append(f'2026-01-10 * "by hand"\n{entry}')
    world.write_ledger()

    world.again()

    world.assert_returned(skipped)
    row = world.row(X)
    assert row["disposition"] == "queue"
    assert row["queue_reason"].startswith(POSSIBLE)
    assert (row["matched_entry"], row["match_source"], row["match_held"]) == (None, None, 1)


def test_a_skipped_row_whose_entry_moves_two_currencies_is_not_matched(
    world: Again,
) -> None:
    world.start()
    world.skip()
    skipped = world.row(X)
    world.entries.append(
        f'2026-01-10 * "by hand"\n  {A}  -10.00 EUR @@ 8.50 GBP\n  {FEES}  8.50 GBP\n'
    )
    world.write_ledger()

    world.again()

    world.assert_returned(skipped)
    world.assert_queued(X, CONVERSION)
    row = world.row(X)
    assert (row["matched_entry"], row["match_source"], row["match_held"]) == (None, None, 1)


# --- 2. booked by hand -------------------------------------------------------------------


def test_a_skipped_line_booked_by_hand_is_proposed_as_a_match(
    world: Again,
) -> None:
    world.start()
    world.skip()
    skipped = world.row(X)
    world.book(10, (A, -1000), (FEES, 1000))

    world.again()

    world.assert_returned(skipped)
    world.assert_matched(X, world.content_hash("by hand"))
    text = world.review()
    assert shown(text)[world.proposal(X)[-6:]] == ("?", "(none)")
    line_id = f"{world.proposal(X)[-6:]}.m{world.content_hash('by hand')[:12]}"
    assert f"\n{line_id}  -" in text


# --- 3. nothing to match -----------------------------------------------------------------


def test_two_candidates_leave_a_skipped_row_ambiguous(world: Again) -> None:
    world.start()
    world.skip()
    skipped = world.row(X)
    world.book(10, (A, -1000), (FEES, 1000), narration="one")
    world.book(11, (A, -1000), (FEES, 1000), narration="two")

    world.again()

    world.assert_returned(skipped)
    world.assert_queued(X, AMBIGUOUS)
    assert world.row(X)["matched_entry"] is None


def test_a_returned_row_is_classified_and_paired_and_then_stable(world: Again) -> None:
    world.rules(rule("to-savings", "GROCER", B))
    world.start()
    world.skip()
    skipped = world.row(X)
    assert world.reservations() != []
    world.sql("DELETE FROM transfers_pending")

    world.again()

    world.assert_returned(skipped)
    world.assert_create(X, B)
    assert world.reservations() == [(B, 1000, world.proposal(X))]
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before


# --- 4. claims ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "columns",
    [
        {"status": "approved", "match_source": "search"},
        {"status": "applied", "match_source": "search"},
        {"status": "pending", "match_source": "chosen"},
    ],
    ids=["approved", "applied", "chosen"],
)
def test_an_entry_another_row_holds_is_not_proposed(
    world: Again, columns: dict[str, str]
) -> None:
    world.start(("GROCER TWO", -1000, 11))
    world.skip()
    skipped = world.row(X)
    world.book(10, (A, -1000), (FEES, 1000))
    held = world.content_hash("by hand")
    world.set("GROCER TWO", matched_entry=held, **columns)

    world.again()

    world.assert_returned(skipped)
    world.assert_create(X, FOOD)
    assert world.row("GROCER TWO")["matched_entry"] == held


@pytest.mark.parametrize("memo", [X, "GROCER TWO"], ids=["earlier", "later"])
def test_of_a_returned_and_a_pending_row_the_earlier_takes_the_entry(
    world: Again, memo: str
) -> None:
    world.start(("GROCER TWO", -1000, 11))
    world.skip(memo=memo)
    skipped = world.row(memo)
    world.book(10, (A, -1000), (FEES, 1000))

    world.again()

    world.assert_returned(skipped, memo)
    world.assert_matched(X, world.content_hash("by hand"))
    world.assert_create("GROCER TWO", FOOD)


def test_of_two_skipped_lines_that_fit_one_entry_exactly_one_gets_it(world: Again) -> None:
    world.start(("GROCER TWO", -1000, 11))
    world.skip()
    world.skip(memo="GROCER TWO")
    world.book(10, (A, -1000), (FEES, 1000))

    world.again()

    world.assert_matched(X, world.content_hash("by hand"))
    world.assert_create("GROCER TWO", FOOD)
    assert world.claimed() == {world.proposal(X)}


@pytest.mark.parametrize("source", ["search", "chosen", "rebound"])
def test_a_match_left_on_a_skipped_row_is_replaced(world: Again, source: str) -> None:
    """The row claims nothing while it is skipped, and what it matched before is searched
    anew."""
    world.book(10, (A, -1000), (FEES, 1000))
    world.start()
    old = world.content_hash("by hand")
    world.assert_matched(X, old)
    world.skip()
    world.set(X, match_source=source)
    assert world.claimed() == set()
    world.empty_ledger()

    world.again()

    world.assert_create(X, FOOD)


# --- 5. trade lines ----------------------------------------------------------------------


def test_a_skipped_trade_line_is_not_searched(world: Again) -> None:
    world.rules(RULES + trade("sell", A))
    world.start(memo="SECURITIES")
    world.skip(memo="SECURITIES")
    skipped = world.row("SECURITIES")
    world.book(10, (A, -1000), (FEES, 1000))

    world.again()

    world.assert_returned(skipped, "SECURITIES")
    row = world.row("SECURITIES")
    assert (row["disposition"], row["matched_entry"], row["match_source"]) == (
        "queue",
        None,
        None,
    )


# --- 6. which rows return ----------------------------------------------------------------


def test_the_status_decides_which_rows_return(world: Again) -> None:
    others = ("REJECTED", "APPROVED", "APPLIED", "UNVERIFIED")
    lines = [(f"GROCER {name}", -700, 11) for name in (*others, "OUTSIDE")]
    world.start(*lines)
    world.skip()
    world.skip(memo="GROCER OUTSIDE")
    world.set("GROCER OUTSIDE", disposition="out_of_scope")
    world.set("GROCER REJECTED", status="rejected")  # `resolve --reject`'s, not built
    result = world.decide(marked(world.review(), world.row("GROCER APPROVED"), "a"))
    assert result.code == 0, result.err
    world.applied("GROCER APPLIED")
    world.set("GROCER UNVERIFIED", status="unverified", approved_account=FOOD)
    before = {name: world.row(f"GROCER {name}") for name in others}
    assert [row["status"] for row in before.values()] == [
        "rejected",
        "approved",
        "applied",
        "unverified",
    ]
    skipped, outside = world.row(X), world.row("GROCER OUTSIDE")

    world.again()

    world.assert_returned(skipped)
    world.assert_returned(outside, "GROCER OUTSIDE")
    world.assert_create("GROCER OUTSIDE", FOOD)
    assert {name: world.row(f"GROCER {name}") for name in others} == before
