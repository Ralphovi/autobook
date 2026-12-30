"""Parts of the review-file specification's cases that no other test covered.

The cases are those of *Conformance* in ``docs/design/specs/review-file/v1.md``;
``review_file_cases.py`` says which part each test here covers. Of the parts that lacked a
test, these are some where a wrong result would book, approve, release or withdraw
something; the list marks the others ``untested``.

A case that rests on an example of the specification runs here over a ledger and lines of
the same shape, not over the example's own figures. Everything is invented. Where no
command reaches a state yet (a row ``applied`` or ``unverified``, one that offers no create,
or a review of an ``approved`` row), it is set by hand and the file is the renderer's.

The worlds are those of ``test_decide`` (:class:`~tests.test_decide.World`) and of
``test_review_candidates`` (:class:`~tests.test_review_candidates.Books`): A =
``Assets:Checking`` and B = ``Assets:Savings`` are EUR sources, M = ``Assets:Pound`` a
source of EUR and GBP.

Nothing of Autobook is imported at module scope or in a fixture: a missing name must fail a
test, not the collection.
"""

from __future__ import annotations

import dataclasses
import datetime
import importlib
import json
import os
import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tests.test_decide import (
    BY_RULE,
    CHECKING,
    CLEARING,
    HOUSEHOLD,
    NO_CREATE,
    SAVINGS,
    World,
    _candidate,
    _edit,
    _held_back,
    _id,
    _line_id,
    _message,
    _number,
    _parse,
    _rf,
    _screen,
    _typed_row,
    _written,
)
from tests.test_propose_classify import rule
from tests.test_review_candidates import (
    CREATE,
    DAY,
    DEPOSIT,
    EXCLUDED,
    FOOD,
    FUN,
    GONE,
    INCOME,
    KEPT,
    LOST,
    NOT_OFFERED,
    TO_CONFIRM,
    UNSHOWN,
    A,
    B,
    Books,
    M,
    _autobook_id,
    _mark,
    _match,
    _offered,
    _review_of_parts,
    _without_rows,
)

# Fixed texts of `decide`.
UNDO = "another decision on an applied row needs `autobook undo`"
NOT_HELD = "the row no longer holds the match the review showed"
AS_IT_STANDS = "an unverified row is reapproved only as it stands"
OUTDATED = "the row was proposed again since this review"

ONE, TWO, THREE = "SHOP ONE", "SHOP TWO", "SHOP THREE"


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The commands leave descriptor 1 on standard error; put it back."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> World:
    _home(tmp_path, monkeypatch)
    return World(tmp_path, capsys)


@pytest.fixture
def books(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Books:
    _home(tmp_path, monkeypatch)
    return Books(tmp_path, capsys)


# --- rows the command does not list ---------------------------------------------------------


class Row(NamedTuple):
    """A staged row of -10.00 EUR of 5 January, as the renderer is handed it."""

    memo: str
    status: str
    source: str
    entries: tuple[str, ...] = ()  # the narrations of the entries under it, one line each
    match: tuple[str, str] | None = None  # what `_unverified` stages: narration, source
    destination: str = FOOD
    passed: bool = False  # a rule proposed it, and every gate is recorded as passed


def _alike(books: Books, narration: str) -> Any:
    """The entries with this narration as one candidate line holds them: identical ones."""
    review_file = importlib.import_module("autobook.pipeline.review_file")
    reader = importlib.import_module("autobook.book.reader")
    identity = importlib.import_module("autobook.book.identity")
    entries, errors, _ = reader.load(books.ledger)
    assert not errors
    found = [
        (entry.meta.get("autobook-id") or identity.content_hash(entry), entry)
        for entry in entries
        if getattr(entry, "narration", None) == narration
    ]
    ((entry_id, fingerprint),) = {(i, identity.content_hash(entry)) for i, entry in found}
    return review_file.Entry(entry_id, fingerprint, len(found))


def _rendered(books: Books, *rows: Row) -> str:
    """The renderer's file of ``rows``, its review recorded: `review-file` lists only
    ``pending`` rows."""
    review_file = importlib.import_module("autobook.pipeline.review_file")
    staging = importlib.import_module("autobook.staging")
    handed = []
    for row in rows:
        lines = {narration: _alike(books, narration) for narration in row.entries}
        staged = books.row(row.memo)
        match = None
        if staged["matched_entry"] is not None:  # which the ledger may have lost
            match = review_file.Match(staged["matched_entry"], staged["match_source"])
        searched = [row.source]
        if row.destination == DEPOSIT:
            searched.append(DEPOSIT)
        screens = tuple(
            review_file.Screen(
                name, account, tuple(lines.values()) if account == row.source else ()
            )
            for account in searched
            for name in ("exact", "transfer")
        )
        held_legs = staging.load_fx_gate(staged["fx_gate"])
        handed.append(
            review_file.ReviewRow(
                proposal_id=books.proposal(row.memo),
                date=datetime.date(2026, 1, 5),
                amount=-1000,
                currency="EUR",
                source_account=row.source,
                description=row.memo,
                status=row.status,
                multi_currency=row.source == M,
                out_of_scope=staged["disposition"] == "out_of_scope",
                fx_legs=tuple(
                    review_file.FxLeg(":".join(account), currency, result)
                    for account, currency, result in held_legs
                ),
                destination=row.destination,
                match=match,
                method="rule" if row.passed else staged["method"],
                rule_id=staged["rule_id"],
                gates=review_file.Gates(*[row.passed or None] * 5),
                candidates=tuple(
                    review_file.Candidate(
                        "m", DAY, (entry,), -1000, "EUR", FOOD, narration=narration
                    )
                    for narration, entry in lines.items()
                ),
                screens=screens,
            )
        )
    review = review_file.write_review_file(staging.new_ulid(), handed)
    revisions = {
        books.proposal(row.memo): {
            "row_id": review.row_ids[books.proposal(row.memo)],
            "revision": books.row(row.memo)["revision"],
        }
        for row in rows
    }
    store = staging.open_store()
    try:
        with store.transaction():
            store.record_review(
                review.review_id, revisions, review.gate_results, review.baselines
            )
    finally:
        store.close()
    return str(review.text)


# --- what the tests ask of a file and of staging --------------------------------------------


def _marks(books: Books, text: str, memo: str) -> list[str]:
    """The status column of the row of ``memo``, then of each candidate line under it."""
    row = re.search(rf"(?m)^{books.row_id(text, memo)} +(\S)", text)
    assert row is not None
    return [row[1], *(cells[0] for cells in books.under(text, memo).values())]


def _offer_and_held(books: Books, text: str, memo: str) -> tuple[str, Any]:
    record = books.baseline(text, memo)
    return record["offer"], record["held_match"]


def _claims() -> dict[str, str]:
    """The entry each row claims, by proposal ID."""
    store = importlib.import_module("autobook.staging").open_store()
    try:
        return {proposal: entry for _, _, entry, proposal in store.claims()}
    finally:
        store.close()


def _claim(books: Books, memo: str) -> str | None:
    """The entry the row of ``memo`` claims."""
    return _claims().get(books.proposal(memo))


def _nothing_of(books: Books, saved: str) -> None:
    """``saved`` is accepted and leaves every table as it was."""
    before = books.snapshot()
    books.accepted(saved)
    assert books.snapshot() == before


# --- E6: decisions over time ----------------------------------------------------------------


def _e6(books: Books) -> str:
    """The file F1 of the specification's E6, in shape: SHOP ONE, a line of A matched
    (`search`) to P; SHOP TWO and SHOP THREE, lines of M proposed to FUN, each beside Q and
    R."""
    books.paid("P")
    books.paid("Q", M)
    books.paid("R", M)
    books.spent(ONE)
    books.spent(TWO, THREE, source=M)
    books.set(ONE, proposed_account=FOOD)
    for memo in (TWO, THREE):
        books.set(memo, proposed_account=FUN)
    return books.review()


def _confirm(books: Books, text: str) -> str:
    return books.mark(text, ONE, "a")


def _edit_p(books: Books) -> None:
    """The user books P to another account."""
    books.edit(0, "P", f"{A}  -10.00 EUR", f"{FUN}  10.00 EUR")


def _edit_q(books: Books) -> None:
    """The user edits the narration of Q."""
    books.edit(1, "Q edited", f"{M}  -10.00 EUR", f"{FOOD}  10.00 EUR")


def _given_up(books: Books, status: str, revision: int) -> None:
    """SHOP TWO holds no approval, match or claim any more, and has a new revision."""
    assert books.state(TWO) == (status, None, None, None)
    assert books.approvals(TWO) == {}
    assert _claim(books, TWO) is None
    assert books.row(TWO)["revision"] == revision + 1


def test_c117_the_file_as_written_confirms_the_match_it_marks_alone(books: Books) -> None:
    """The one file saved without an edit whose `a` the renderer wrote."""
    _e6(books)
    f1 = _rendered(
        books,
        Row(ONE, "pending", A, ("P",), passed=True),
        *(Row(memo, "pending", M, ("Q", "R"), destination=FUN) for memo in (TWO, THREE)),
    )
    assert [_marks(books, f1, memo)[0] for memo in (ONE, TWO, THREE)] == ["a", "?", "?"]
    untouched = books.row(TWO), books.row(THREE)
    p = books.content_hash("P")

    books.accepted(f1)

    assert books.state(ONE) == ("approved", p, "search", None)
    assert books.approvals(ONE) == {f1.split()[2]: _match(p)}
    assert (books.row(TWO), books.row(THREE)) == untouched
    assert books.approvals(TWO) == books.approvals(THREE) == {}


def _applied(books: Books) -> tuple[str, str, str]:
    """C14: F1; F1 with `a` on SHOP ONE and `m` on Q; and F1 with `a` on SHOP THREE. The last
    two are recorded, and their rows ``applied``."""
    f1 = _e6(books)
    first = books.choose(_confirm(books, f1), TWO, "Q")
    second = books.mark(f1, THREE, "a")
    for saved, memos in ((first, (ONE, TWO)), (second, (THREE,))):
        books.accepted(saved)
        for memo in memos:
            books.set(memo, status="applied")
    return f1, first, second


def test_c14_an_applied_match_takes_its_own_file_again(books: Books) -> None:
    """Also once the user edited both entries: G2 judges no row that is ``applied``."""
    _, first, second = _applied(books)
    _nothing_of(books, first)
    _nothing_of(books, second)

    _edit_p(books)
    _edit_q(books)

    _nothing_of(books, first)


def test_c14_an_applied_row_takes_no_other_decision(books: Books) -> None:
    f1, _, second = _applied(books)

    books.refused(books.mark(second, THREE, "a", FOOD), UNDO)
    books.refused(books.mark(f1, TWO, "s"), UNDO)
    books.refused(books.choose(f1, TWO, "R"), UNDO)


def test_c152_an_applied_row_keeps_its_match_once_the_entry_was_edited(books: Books) -> None:
    f1, _, _ = _applied(books)
    p, q = books.content_hash("P"), books.content_hash("Q")
    _edit_p(books)
    _edit_q(books)

    for saved in (f1, _without_rows(f1)):  # `?` on both rows, then without them
        _nothing_of(books, saved)
    assert books.state(ONE) == ("applied", p, "search", None)
    assert books.state(TWO) == ("applied", q, "chosen", None)
    assert (_claim(books, ONE), _claim(books, TWO)) == (p, q)
    books.refused(books.mark(f1, ONE, "s"), UNDO)


def test_c152_a_review_after_the_edits_decides_no_applied_row(books: Books) -> None:
    f1, _, _ = _applied(books)
    _edit_p(books)
    _edit_q(books)
    text = _rendered(
        books,
        Row(ONE, "applied", A, ("P",), passed=True),
        Row(TWO, "applied", M, ("Q edited", "R"), destination=FUN),
    )
    assert _marks(books, text, ONE) == ["?", "-"]
    assert _marks(books, text, TWO) == ["?", "-", "-"]
    assert books.line(text, ONE, "P") not in books.under(f1, ONE)
    assert books.line(text, TWO, "Q edited") not in books.under(f1, TWO)
    assert _offer_and_held(books, text, ONE) == ("no_chosen_match", None)
    assert _offer_and_held(books, text, TWO) == ("full", None)

    _nothing_of(books, text)
    books.refused(books.mark(text, ONE, "a"), UNDO)
    books.refused(books.mark(text, ONE, "s"), UNDO)
    books.refused(books.choose(text, TWO, "Q edited"), UNDO)


def test_c119_a_skipped_row_takes_an_m(books: Books) -> None:
    f1 = _e6(books)
    q = books.content_hash("Q")
    books.accepted(books.mark(f1, TWO, "s"))
    assert books.state(TWO) == ("skipped", None, None, None)
    assert books.approvals(TWO) == {}

    books.accepted(books.choose(f1, TWO, "Q"))

    assert books.state(TWO) == ("approved", q, "chosen", None)
    assert books.approvals(TWO) == {f1.split()[2]: _match(q)}
    assert _claim(books, TWO) == q


def test_c122_an_s_gives_a_lost_chosen_match_up(books: Books) -> None:
    f1 = _e6(books)
    books.accepted(books.choose(f1, TWO, "Q"))
    revision = books.row(TWO)["revision"]
    _edit_q(books)

    books.accepted(books.mark(f1, TWO, "s"))

    _given_up(books, "skipped", revision)


def test_c124_a_copy_of_one_match_refuses_the_whole_file(books: Books) -> None:
    f1 = _e6(books)
    saved = books.choose(_confirm(books, f1), TWO, "Q")
    books.copy(1)

    books.refused(saved, GONE)

    assert books.approvals(ONE) == {}


def test_c126_each_decision_replaces_the_one_before_it(books: Books) -> None:
    f1 = _e6(books)
    q, r = books.content_hash("Q"), books.content_hash("R")
    create = books.mark(f1, TWO, "a")
    shown = books.baseline(f1, TWO)["shown"]
    assert {e["identity"] for e in shown["exact"][0]["entries"]} == {q, r}

    for saved, state, approval in (
        (create, ("approved", None, None, FUN), CREATE),
        (books.choose(f1, TWO, "Q"), ("approved", q, "chosen", None), _match(q)),
        (books.choose(f1, TWO, "Q"), ("approved", q, "chosen", None), _match(q)),
        (books.choose(f1, TWO, "R"), ("approved", r, "chosen", None), _match(r)),
        (create, ("approved", None, None, FUN), CREATE),
        (f1, ("pending", None, None, None), None),
    ):
        books.accepted(saved)

        assert books.state(TWO) == state
        assert _claim(books, TWO) == state[1]
        record = books.baseline(f1, TWO)
        assert (record["approved"], record["shown"]) == (approval, shown)


def _f4(books: Books, status: str) -> str:
    """F4: a review of SHOP ONE written while the ledger holds an identical copy of P."""
    books.copy(0)
    return _rendered(books, Row(ONE, status, A, ("P",), passed=True))


def test_c127_a_copy_ends_the_confirm_and_keeps_the_match(books: Books) -> None:
    books.accepted(_confirm(books, _e6(books)))
    p = books.content_hash("P")
    f4 = _f4(books, "approved")
    assert _marks(books, f4, ONE) == ["?", "-"]
    assert _offer_and_held(books, f4, ONE) == ("no_chosen_match", None)
    assert "#   2 identical entries\n" in f4

    books.refused(books.mark(f4, ONE, "a"), UNSHOWN)
    books.accepted(f4)

    assert books.state(ONE) == ("pending", p, "search", None)
    assert books.approvals(ONE) == {}
    assert _claim(books, ONE) == p


def test_c128_an_a_after_an_s_creates_beside_the_copies(books: Books) -> None:
    _e6(books)
    p = books.content_hash("P")
    f4 = _f4(books, "pending")

    books.accepted(books.mark(f4, ONE, "s"))
    assert books.state(ONE) == ("skipped", p, "search", None)

    books.accepted(books.mark(f4, ONE, "a"))
    assert books.state(ONE) == ("approved", None, None, FOOD)
    assert books.approvals(ONE) == {f4.split()[2]: CREATE}
    assert _claim(books, ONE) is None


@pytest.mark.parametrize("how", ["?", "left out", "? once P is edited"])
def test_c134_a_confirm_is_withdrawn_and_the_match_stays(books: Books, how: str) -> None:
    f1 = _e6(books)
    books.accepted(_confirm(books, f1))
    p, revision = books.content_hash("P"), books.row(ONE)["revision"]
    if how == "? once P is edited":
        _edit_p(books)

    books.accepted(_without_rows(f1) if how == "left out" else f1)

    assert books.state(ONE) == ("pending", p, "search", None)
    assert books.approvals(ONE) == {}
    assert _claim(books, ONE) == p
    assert books.row(ONE)["revision"] == revision


@pytest.mark.parametrize(
    ("memo", "confirmed"),
    [(ONE, False), (TWO, False), (ONE, True)],
    ids=["matched", "no match", "confirmed"],
)
def test_c141_an_s_releases_the_match_and_a_second_changes_nothing(
    books: Books, memo: str, confirmed: bool
) -> None:
    f1 = _e6(books)
    if confirmed:
        books.accepted(_confirm(books, f1))
    matched = books.row(memo)["matched_entry"]
    assert _claim(books, memo) == matched
    skip = books.mark(f1, memo, "s")

    books.accepted(skip)

    assert books.state(memo) == ("skipped", matched, "search" if matched else None, None)
    assert books.approvals(memo) == {}
    assert _claim(books, memo) is None
    _nothing_of(books, skip)


def test_c143_a_confirm_after_an_s_takes_the_claim_again(books: Books) -> None:
    f1 = _e6(books)
    p = books.content_hash("P")
    books.accepted(books.mark(f1, ONE, "s"))
    assert _claim(books, ONE) is None

    books.accepted(_confirm(books, f1))

    assert books.state(ONE) == ("approved", p, "search", None)
    assert books.approvals(ONE) == {f1.split()[2]: _match(p)}
    assert _claim(books, ONE) == p


@pytest.mark.parametrize("first", ["a", "s"], ids=["confirmed", "skipped"])
def test_c144_an_own_account_typed_over_is_kept_and_creates_nothing(
    books: Books, first: str
) -> None:
    f1 = _e6(books)
    books.accepted(books.mark(f1, ONE, first))
    match = (books.content_hash("P"), "search") if first == "a" else (None, None)

    assert KEPT in books.accepted(books.mark(f1, ONE, "a", B))

    assert books.state(ONE) == ("pending", *match, None)
    assert json.loads(books.row(ONE)["human_correction"])["saved"] == B.split(":")
    assert books.approvals(ONE) == {}
    assert _claim(books, ONE) == match[0]


def test_c150_a_file_with_no_held_match_cannot_create_an_applied_confirm(
    books: Books,
) -> None:
    f1 = _e6(books)
    f4 = _f4(books, "pending")
    books.delete_last()
    books.accepted(_confirm(books, f1))
    books.set(ONE, status="applied")

    books.refused(books.mark(f4, ONE, "a"), UNDO)


def _f10(books: Books) -> tuple[str, str]:
    """F1, and F10: a review of SHOP TWO, approved with its chosen match on Q, written once
    the ledger holds a copy of Q, so that no line can carry the match."""
    f1 = _e6(books)
    books.accepted(books.choose(f1, TWO, "Q"))
    books.copy(1)
    f10 = _rendered(books, Row(TWO, "approved", M, ("Q", "R"), destination=FUN))
    held = books.baseline(f10, TWO)["held_match"]
    assert (held["line"], held["count"]) == (None, 2)
    return f1, f10


@pytest.mark.parametrize("left_out", [False, True], ids=["as written", "left out"])
@pytest.mark.parametrize("change", ["edited", "deleted"])
def test_c200_a_held_match_is_not_kept_once_its_entry_is_gone(
    books: Books, change: str, left_out: bool
) -> None:
    _, f10 = _f10(books)
    books.delete_last()  # the copy
    if change == "edited":
        _edit_q(books)
    else:
        books.delete(1)

    books.refused(_without_rows(f10) if left_out else f10, LOST)


@pytest.mark.parametrize("later", ["m on R", "s", "?"])
def test_c205_a_held_match_does_not_undo_a_later_decision(books: Books, later: str) -> None:
    f1, f10 = _f10(books)
    if later == "m on R":
        r = books.content_hash("R")
        books.accepted(books.choose(f10, TWO, "R"))
        assert books.state(TWO) == ("approved", r, "chosen", None)
        assert _claim(books, TWO) == r
        books.refused(f10, NOT_HELD)
    else:
        books.accepted(books.mark(f1, TWO, later))
        status = "skipped" if later == "s" else "pending"
        assert books.state(TWO) == (status, None, None, None)
        assert books.approvals(TWO) == {}
        assert _claim(books, TWO) is None

    books.refused(_without_rows(f10), NOT_HELD)


def test_c206_a_pre_marked_m_does_not_undo_a_later_choice(books: Books) -> None:
    books.accepted(books.choose(_e6(books), TWO, "Q"))
    f7 = _rendered(books, Row(TWO, "approved", M, ("Q", "R"), destination=FUN))
    q, r = books.line(f7, TWO, "Q"), books.content_hash("R")
    assert books.under(f7, TWO)[q][0] == "m"

    books.accepted(_mark(books.choose(f7, TWO, "R"), q, "-"))

    assert books.state(TWO) == ("approved", r, "chosen", None)
    assert books.approvals(TWO) == {f7.split()[2]: _match(r)}
    assert _claim(books, TWO) == r
    books.refused(f7, NOT_HELD)


@pytest.mark.parametrize(
    ("memo", "change"),
    [(ONE, "edited"), (TWO, "edited"), (TWO, "deleted")],
    ids=["P edited", "Q edited", "Q deleted"],
)
def test_c221_a_recorded_match_is_not_repeated_once_its_entry_is_gone(
    books: Books, memo: str, change: str
) -> None:
    f1 = _e6(books)
    saved = _confirm(books, f1) if memo == ONE else books.choose(f1, TWO, "Q")
    books.accepted(saved)
    if change == "deleted":
        books.delete(1)
    elif memo == ONE:
        _edit_p(books)
    else:
        _edit_q(books)

    books.refused(saved, LOST)


def _after_the_edit_of_q(books: Books) -> str:
    """C222: a review written after Q was edited, while SHOP TWO is approved with its chosen
    match on Q as it was."""
    books.accepted(books.choose(_e6(books), TWO, "Q"))
    _edit_q(books)
    return _rendered(books, Row(TWO, "approved", M, ("Q edited", "R"), destination=FUN))


@pytest.mark.parametrize("left_out", [False, True], ids=["as written", "left out"])
def test_c222_a_review_after_the_edit_withdraws_the_match(books: Books, left_out: bool) -> None:
    text = _after_the_edit_of_q(books)
    assert _marks(books, text, TWO) == ["?", "-", "-"]
    assert _offer_and_held(books, text, TWO) == ("full", None)
    revision = books.row(TWO)["revision"]

    books.accepted(_without_rows(text) if left_out else text)

    _given_up(books, "pending", revision)


def test_c222_the_edited_entry_is_not_chosen_over_the_lost_match(books: Books) -> None:
    text = _after_the_edit_of_q(books)

    books.refused(books.choose(text, TWO, "Q edited"), LOST)


def test_c228_a_review_after_the_edit_cannot_create_over_the_lost_match(books: Books) -> None:
    text = _after_the_edit_of_q(books)

    books.refused(books.mark(text, TWO, "a"), LOST)


def test_c228_an_s_after_the_edit_gives_the_lost_match_up(books: Books) -> None:
    text = _after_the_edit_of_q(books)
    revision = books.row(TWO)["revision"]

    books.accepted(books.mark(text, TWO, "s"))

    _given_up(books, "skipped", revision)
    books.refused(books.choose(text, TWO, "Q edited"), OUTDATED, code=3)


def _after_the_edit_of_p(books: Books, status: str) -> str:
    """C225: a review written after P was edited, while SHOP ONE holds its `search` match on
    P as it was, confirmed or not."""
    f1 = _e6(books)
    if status == "approved":
        books.accepted(_confirm(books, f1))
    _edit_p(books)
    return _rendered(books, Row(ONE, status, A, ("P",), passed=True))


@pytest.mark.parametrize("status", ["pending", "approved"])
def test_c225_a_review_after_the_edit_keeps_the_match_and_no_approval(
    books: Books, status: str
) -> None:
    text = _after_the_edit_of_p(books, status)
    assert _marks(books, text, ONE) == ["?", "-"]
    assert _offer_and_held(books, text, ONE) == ("no_chosen_match", None)
    before = books.row(ONE)
    assert before["matched_entry"] != books.content_hash("P")

    books.accepted(text)

    assert books.row(ONE) == {**before, "status": "pending"}
    assert books.approvals(ONE) == {}
    assert _claim(books, ONE) == before["matched_entry"]


@pytest.mark.parametrize("status", ["pending", "approved"])
def test_c225_the_edited_entry_is_neither_confirmed_nor_chosen(
    books: Books, status: str
) -> None:
    text = _after_the_edit_of_p(books, status)

    books.refused(books.mark(text, ONE, "a"), LOST)
    books.refused(books.mark(text, ONE, "a", FUN), LOST)  # G3 does not reach this one
    books.refused(books.choose(text, ONE, "P"), NOT_OFFERED)


def test_c226_an_id_that_two_entries_carry_names_no_match(books: Books) -> None:
    """The row is rule-excluded: a rule books it from M, which holds two currencies, into B."""
    books.rules(rule("shop", "SHOP", B))
    carried = _autobook_id("A")
    books.paid("A", M, carried)
    books.spent(ONE, source=M)
    # As the specification has such a row; `propose` leaves every line of M queued instead.
    books.set(ONE, disposition="out_of_scope", queue_reason=None)
    row = Row(ONE, "pending", M, ("A",), destination=B)
    first = _rendered(books, row)
    held = f"#   out of scope ({B} EUR: two currencies): no create"
    assert books.comments(first, ONE) == ["#   rule shop", held]
    books.accepted(books.choose(first, ONE, "A"))
    assert books.state(ONE) == ("approved", carried, "chosen", None)
    books.paid("A2", M, carried)
    text = _rendered(books, row._replace(status="approved", entries=("A", "A2")))
    assert _marks(books, text, ONE) == ["?", "-", "-"]
    assert _offer_and_held(books, text, ONE) == ("no_create_multi", None)
    assert books.comments(text, ONE)[-1] == held

    books.refused(books.choose(text, ONE, "A"), GONE)
    books.refused(books.choose(text, ONE, "A2"), GONE)
    books.accepted(text)

    assert books.state(ONE) == ("pending", None, None, None)
    assert books.approvals(ONE) == {}
    assert _claim(books, ONE) is None


def test_c234_no_create_once_the_offered_entry_is_deleted(books: Books) -> None:
    """G3's exception holds, but the match is lost."""
    text = _offered(books, account=FOOD)
    books.delete(0)

    books.refused(books.mark(text, ONE, "a"), LOST)


# --- E4: unverified rows --------------------------------------------------------------------


def _unverified(books: Books, *rows: Row) -> str:
    """A review of ``rows``, as staging then holds them, every candidate line `-` as the
    specification writes it: the renderer marks a `chosen` match `m` all the same."""
    for row in rows:
        # The destination the file shows is the one staged: anything else is an edit.
        columns: dict[str, object] = {
            "status": "unverified",
            "proposed_account": row.destination,
        }
        if row.match is None:
            columns |= {"approved_account": row.destination}
        else:
            entry = books.content_hash(row.match[0])
            columns |= {"matched_entry": entry, "match_source": row.match[1]}
        books.set(row.memo, **columns)
    text = _rendered(books, *rows)
    return re.sub(r"(?m)^(\S+\.m[0-9a-f]{12} +)m ", r"\1- ", text)


# Lines of A take `no_chosen_match`, lines of M `full`. Under each of the two creates stands
# the entry that the other one wrote. For E4's trade line see `_unverified_trade`.
CHOSEN_A = Row(ONE, "unverified", A, ("M", "N"), ("M", "chosen"))
CHOSEN_M = Row(TWO, "unverified", M, ("X", "Y"), ("X", "chosen"))
CREATED_ROW = Row("GROCER ONE", "unverified", A, ("wrote two",))
CREATED_TOO = Row("GROCER TWO", "unverified", A, ("wrote one",))


def _e4(books: Books) -> None:
    for narration in ("M", "N", "wrote one", "wrote two"):
        books.paid(narration)
    books.paid("X", M)
    books.paid("Y", M)
    books.spent(ONE, "GROCER ONE", "GROCER TWO")
    books.spent(TWO, source=M)


@pytest.mark.parametrize("candidate", [False, True], ids=["U1", "F6"])
def test_c45_an_unverified_create_is_reapproved(books: Books, candidate: bool) -> None:
    """C13 and C45. In F6 an entry that the create may double stands under the row."""
    _e4(books)
    row = Row(TWO, "unverified", M, ("X",)) if candidate else CREATED_ROW
    text = _unverified(books, row)
    assert books.baseline(text, row.memo)["held_match"] is None

    books.accepted(books.mark(text, row.memo, "a"))

    assert books.state(row.memo) == ("unverified", None, None, FOOD)
    assert books.approvals(row.memo) == {text.split()[2]: CREATE}
    later = _unverified(books, row)
    for saved in (later, books.mark(later, row.memo, "s"), _without_rows(later)):
        _nothing_of(books, saved)  # the approval stays where it is


def test_c13_an_unverified_create_takes_no_m(books: Books) -> None:
    _e4(books)
    f6 = _unverified(books, Row(TWO, "unverified", M, ("X",)))

    books.refused(books.choose(f6, TWO, "X"), "a row is never both matched and created")


def test_c46_an_unverified_match_left_out_stays(books: Books) -> None:
    _e4(books)
    u1 = _unverified(books, CHOSEN_M)
    x = books.content_hash("X")

    _nothing_of(books, _without_rows(u1))

    assert books.state(TWO) == ("unverified", x, "chosen", None)
    assert _claim(books, TWO) == x


def test_c46_an_unverified_create_whose_gate_result_changed_is_left_out(
    books: Books,
) -> None:
    _e4(books)
    books.reopen(DEPOSIT, "EUR")
    u1 = _unverified(books, CREATED_ROW._replace(destination=DEPOSIT))
    before = books.row("GROCER ONE")
    books.reopen(DEPOSIT, "")

    said = books.accepted(books.mark(u1, "GROCER ONE", "a"))

    assert "since the FX-leg gate's result is not the one the review showed" in said
    assert books.row("GROCER ONE") == before
    assert books.approvals("GROCER ONE") == {}


def test_c48_a_review_older_than_a_rejection_reapproves_nothing(books: Books) -> None:
    """`autobook resolve --reject` is not built (#38): the row is as 0005 section 10.4 has
    it leave one, ``rejected`` with a new revision."""
    _e4(books)
    v = _unverified(books, CREATED_ROW, CREATED_TOO)
    rejected = "GROCER TWO"
    books.set(rejected, status="rejected", revision=books.row(rejected)["revision"] + 1)
    left_out = books.row_id(v, "GROCER ONE")
    saved = re.sub(rf"(?m)^{left_out}[ .].*\n", "", books.mark(v, rejected, "a"))
    assert left_out not in saved

    books.refused(saved, OUTDATED, code=3)


@pytest.mark.parametrize(
    ("row", "narration", "why"),
    [
        (CHOSEN_M, "Y", AS_IT_STANDS),
        (CHOSEN_M, None, AS_IT_STANDS),
        (CHOSEN_A, "N", NOT_OFFERED),
    ],
    ids=["m on Y", "a", "m on N"],
)
def test_c177_an_unverified_match_takes_no_other_decision(
    books: Books, row: Row, narration: str | None, why: str
) -> None:
    _e4(books)
    u1 = _unverified(books, row)
    if narration is None:
        saved = books.mark(u1, row.memo, "a")
    else:
        saved = books.choose(u1, row.memo, narration)

    books.refused(saved, why)


def _approved_in(books: Books, review: str, *rows: Row) -> None:
    """The record of ``review`` holds an approval of the match of each of ``rows``. It is
    written by hand, since `decide` refuses the `m` that would record it (the list's defect
    ``REASSERT``)."""
    review_id = review.split()[2]
    (record,) = books.sql("SELECT baselines FROM reviews WHERE review_id = ?", review_id)
    baselines = json.loads(record["baselines"])
    for row in rows:
        assert row.match is not None
        approval = _match(books.content_hash(row.match[0]))
        baselines[books.proposal(row.memo)]["approved"] = approval
    held = json.dumps(baselines)
    books.sql("UPDATE reviews SET baselines = ? WHERE review_id = ?", held, review_id)


@pytest.mark.parametrize("left_out", [False, True], ids=["marks of v1", "left out"])
def test_c187_a_later_review_leaves_the_approval_in_the_earlier_one(
    books: Books, left_out: bool
) -> None:
    """The renderer marks both matches `m` (the list's defect ``PRE_MARK``), so the file here
    has the `-` of the specification."""
    _e4(books)
    u1 = _unverified(books, CHOSEN_A, CHOSEN_M)
    _approved_in(books, u1, CHOSEN_A, CHOSEN_M)
    u2 = _unverified(books, CHOSEN_A, CHOSEN_M)

    _nothing_of(books, _without_rows(u2) if left_out else u2)

    for row, narration in ((CHOSEN_A, "M"), (CHOSEN_M, "X")):
        entry = books.content_hash(narration)
        assert books.state(row.memo) == ("unverified", entry, "chosen", None)
        assert books.approvals(row.memo) == {u1.split()[2]: _match(entry)}


def test_c188_a_row_proposed_again_and_left_out_stays_unapproved(books: Books) -> None:
    _e4(books)
    u2 = _unverified(books, CHOSEN_A)
    entry = books.content_hash("M")
    books.set(ONE, revision=books.row(ONE)["revision"] + 1)
    books.refused(u2, OUTDATED, code=3)
    u5 = _unverified(books, CHOSEN_A)

    _nothing_of(books, _without_rows(u5))

    assert books.state(ONE) == ("unverified", entry, "chosen", None)
    assert _claim(books, ONE) == entry
    assert books.approvals(ONE) == {}


# --- trade lines: an automatic match, and E4's `unverified` one -----------------------------


SETTLED = ((CHECKING, -4290), (CLEARING, 4290))


def _booked(world: World, *postings: tuple[str, int]) -> str:
    """Book a trade's settlement by hand; the entry's content hash."""
    ledger = world.root / "ledger.beancount"
    entry = '2026-07-14 * "Zeta Markt"\n' + "".join(
        f"  {account}  {Decimal(cents) / 100:.2f} EUR\n"
        for account, cents in postings or SETTLED
    )
    ledger.write_text(ledger.read_text(encoding="utf-8") + entry, encoding="utf-8")
    reader = importlib.import_module("autobook.book.reader")
    identity = importlib.import_module("autobook.book.identity")
    entries, errors, _ = reader.load(ledger)
    assert not errors
    (found,) = [e for e in entries if getattr(e, "narration", None) == "Zeta Markt"]
    return str(identity.content_hash(found))


def _trade_match(world: World, *evidence: Any) -> tuple[str, str, Any, Any]:
    """A trade line with its automatic match: the file, the proposal's ID, the candidate
    line and the row as the renderer is handed it. With ``evidence``, that line and these
    are the row's settlement evidence."""
    world.sql(
        "INSERT INTO clearing_accounts (account, source_account, currency, state)"
        " VALUES (?, ?, 'EUR', 'active')",
        CLEARING,
        CHECKING,
    )
    entry = _booked(world)
    proposal = world.stage(proposed_account=CLEARING)
    world.update(proposal, matched_entry=entry, match_source="search")
    line = _candidate("dd", entries=(_rf().Entry(entry, entry),))
    settled = (_screen(line, *evidence, name="settlement"),) if evidence else ()
    row = _typed_row(
        proposal,
        trade_match=True,
        destination=CLEARING,
        match=_rf().Match(entry, "search"),
        candidates=(line, *evidence),
        screens=(_screen(line), *settled),
    )
    return world.record(row), proposal, line, row


def _held(world: World, proposal: str) -> tuple[str, str]:
    row = world.row(proposal)
    return row["status"], row["match_source"]


def _taken(world: World, saved: str) -> None:
    """`decide` takes ``saved`` and says and books nothing."""
    ledger = world.root / "ledger.beancount"
    before = ledger.read_bytes()
    assert world.decide(saved) == (0, "")
    assert ledger.read_bytes() == before


def _unverified_trade(world: World) -> tuple[str, str, str, Any]:
    """U1 for E4's trade line, ``unverified`` with its confirmed match on T: the file, the
    proposal's ID, the ID of T's line and the row as the renderer is handed it."""
    _, proposal, line, row = _trade_match(world)
    world.update(proposal, status="unverified")
    row = dataclasses.replace(row, status="unverified")
    u1 = world.record(row)
    record = _record_of(world, proposal)
    held = {"line": line.id, "match_source": "search"}
    assert (record["offer"], record["held_match"], record["approved"]) == ("full", held, None)
    return u1, proposal, _line_id(_id(u1, proposal), line), row


def _approved_again(world: World, proposal: str, row: Any, source: str) -> None:
    """The row keeps its match and stays unverified; the review holds its approval."""
    staged = world.row(proposal)
    assert (staged["matched_entry"], staged["approved_account"]) == (row.match.entry, None)
    assert _held(world, proposal) == ("unverified", source)
    assert _record_of(world, proposal)["approved"] == _match(row.match.entry)


def test_c179_m_on_the_search_match_reapproves_it_as_chosen(world: World) -> None:
    u1, proposal, line_id, row = _unverified_trade(world)

    _taken(world, _edit(u1, line_id, status="m"))

    _approved_again(world, proposal, row, "chosen")


def test_c179_a_reapproves_the_confirmed_search_match(world: World) -> None:
    u1, proposal, _, row = _unverified_trade(world)

    _taken(world, _edit(u1, _id(u1, proposal), status="a"))

    _approved_again(world, proposal, row, "search")


def test_c179_a_reapproval_needs_the_matched_entry(world: World) -> None:
    """C179 and C180: the user has edited T's narration."""
    u1, proposal, _, _ = _unverified_trade(world)
    ledger = world.root / "ledger.beancount"
    opened = ledger.read_text(encoding="utf-8")
    ledger.write_text(opened.replace('"Zeta Markt"', '"T edited"'), encoding="utf-8")

    assert GONE in world.refused(_edit(u1, _id(u1, proposal), status="a"))


def test_c179_a_stale_confirm_is_not_the_match_the_row_holds(world: World) -> None:
    u1, proposal, line_id, row = _unverified_trade(world)
    w1 = world.record(row)
    _taken(world, _edit(u1, line_id, status="m"))
    saved = _edit(w1, _id(w1, proposal), status="a")

    assert world.refused(saved) == _message(_number(saved, _id(w1, proposal)), AS_IT_STANDS)


@pytest.mark.parametrize("both", [True, False], ids=["C67", "C68"])
def test_c67_c68_a_create_over_a_trade_match_takes_no_u_but_the_one_on_it(
    world: World, both: bool
) -> None:
    fee = _candidate("5b", kind="e", amount=-110, narration="Fee")
    text, proposal, line, _ = _trade_match(world, fee)
    row_id = _id(text, proposal)
    on_match, on_fee = _line_id(row_id, line), _line_id(row_id, fee)
    saved = _edit(text, row_id, status="a")
    create = _edit(saved, on_match, status="u")
    assert _parse(world, create)[proposal].kind == "create"  # the one `u` that R1 has

    judged = _edit(create if both else saved, on_fee, status="u")

    marked = [on_match, on_fee] if both else [on_fee]
    first = min(_number(judged, line_id) for line_id in marked)
    assert world.refused(judged) == _message(first, "`a` with `u`")


def test_c132_an_m_makes_a_confirmed_match_a_chosen_one(world: World) -> None:
    text, proposal, line, row = _trade_match(world)
    row_id = _id(text, proposal)
    assert world.decide(_edit(text, row_id, status="a")) == (0, "")
    assert _held(world, proposal) == ("approved", "search")

    assert world.decide(_edit(text, _line_id(row_id, line), status="m")) == (0, "")

    assert _held(world, proposal) == ("approved", "chosen")
    assert world.row(proposal)["matched_entry"] == row.match.entry
    assert _record_of(world, proposal)["approved"] == _match(row.match.entry)


def test_c168_a_create_over_a_match_confirmed_after_the_review_is_refused(
    world: World,
) -> None:
    """The later review marks `m` for the `chosen` match; the row is matched by `search`
    again by the time it is saved."""
    text, proposal, line, row = _trade_match(world)
    row_id = _id(text, proposal)
    confirm = _edit(text, row_id, status="a")
    assert world.decide(confirm) == (0, "")
    assert world.decide(_edit(text, _line_id(row_id, line), status="m")) == (0, "")
    chosen = _rf().Match(row.match.entry, "chosen")
    later = world.record(dataclasses.replace(row, status="approved", match=chosen))
    assert re.search(rf"(?m)^{_line_id(row_id, line)} +m ", later)
    assert world.decide(confirm) == (0, "")
    assert _held(world, proposal) == ("approved", "search")

    cleared = _edit(later, _line_id(row_id, line), status="-")
    saved = _edit(cleared, row_id, status="a")

    assert world.refused(saved) == _message(_number(saved, row_id), UNSHOWN)


# --- marks the offer or the record does not allow -------------------------------------------


def test_c51_a_typed_account_opens_no_create_on_a_rule_excluded_row(world: World) -> None:
    columns, fields = _held_back(rule=True)
    proposal = world.stage(**columns)
    line = _candidate("aa")
    screens = (_screen(line),)
    text = world.record(_typed_row(proposal, candidates=(line,), screens=screens, **fields))
    row_id = _id(text, proposal)
    assert f"\n{BY_RULE}\n{NO_CREATE}\n{row_id} " in text
    assert _record_of(world, proposal)["offer"] == "no_create"

    saved = _edit(text, row_id, status="a", account=FUN)

    reason = "the review did not offer this status for the row"
    assert world.refused(saved) == _message(_number(saved, row_id), reason)


def _screened(world: World, count: int) -> tuple[str, str]:
    """C84's row, whose record's transfer screen holds the entry of its one line ``count``
    times, set in the record by hand: the file, the row marked `a`, and the proposal's ID."""
    proposal = world.stage(proposed_account=FOOD)
    line = _candidate("aa", kind="e", amount=-4390)
    screens = (_screen(line, name="transfer"),)
    text = world.record(
        _typed_row(proposal, destination=FOOD, candidates=(line,), screens=screens)
    )
    record = _record_of(world, proposal)
    ((held,),) = [searched["entries"] for searched in record["shown"]["transfer"]]
    held["count"] = count
    _set_record(world, proposal, record)
    return _edit(text, _id(text, proposal), status="a"), proposal


def _record_of(world: World, proposal: str) -> dict[str, Any]:
    """What the latest review records of the row."""
    *_, review = world.sql("SELECT baselines FROM reviews ORDER BY review_id")
    record: dict[str, Any] = json.loads(review["baselines"])[proposal]
    return record


def _set_record(world: World, proposal: str, record: dict[str, Any]) -> None:
    world.sql("UPDATE reviews SET baselines = ?", json.dumps({proposal: record}))


NOT_SHOWN = "the review records an entry that no line shows"


def test_c85_an_entry_the_record_holds_and_no_line_shows_is_not_approved(
    world: World,
) -> None:
    saved, proposal = _screened(world, 1)
    _set_record(world, proposal, _record_of(world, proposal) | {"lines": []})
    without = re.sub(rf"(?m)^{_id(saved, proposal)}\..*\n", "", saved)
    assert without != saved

    assert NOT_SHOWN in world.refused(without)


def test_c92_an_occurrence_no_line_shows_is_not_approved(world: World) -> None:
    saved, _ = _screened(world, 2)

    assert NOT_SHOWN in world.refused(saved)


# --- a match of which the gate would now hold a posting --------------------------------------


def _moved(world: World, *, trade: bool) -> tuple[str, str, Any]:
    """C239: a row matched (`search`) to an entry that moves a clearing account and another
    account of the user's too. The file, the proposal's ID and the entry's line. Under the
    trade line stands a judged fee as well, its `u` cleared again."""
    if trade:
        world.sql(
            "INSERT INTO clearing_accounts (account, source_account, currency, state)"
            " VALUES (?, ?, 'EUR', 'active')",
            CLEARING,
            CHECKING,
        )
    # A second currency makes the gate hold a posting to SAVINGS from now on.
    source = f'account = {json.dumps(SAVINGS.split(":"))}\nkind = "bank"\nbankid = "111000"\n'
    source += 'acctid = "ACCT-0002"\naccttype = "CHECKING"\nids = "bank"\n'
    source += 'currencies = ["EUR", "GBP"]\n'
    configured = world.config.read_text(encoding="utf-8")
    world.config.write_text(f"{configured}[[sources]]\n{source}", encoding="utf-8")
    moved = ((CHECKING, -4290), (CLEARING, 4290), (SAVINGS, 500), (FUN, -500))
    entry = _booked(world, *moved)
    destination = CLEARING if trade else FOOD
    proposal = world.stage(proposed_account=destination)
    world.update(proposal, matched_entry=entry, match_source="search")
    line = _candidate(
        "dd",
        entries=(_rf().Entry(entry, entry),),
        account=None,
        postings=tuple(_rf().Posting(account, cents, "EUR") for account, cents in moved),
        fx_offered=True,
    )
    fee = _candidate("5b", kind="e", amount=-110, narration="Fee", unrelated=True)
    text = world.record(
        _typed_row(
            proposal,
            trade_match=trade,
            trade_queued=not trade,
            clearing_destination=CLEARING if trade else None,
            destination=destination,
            match=_rf().Match(entry, "search"),
            candidates=(line, fee) if trade else (line,),
            screens=(_screen(line), *([_screen(line, fee, name="settlement")] * trade)),
        )
    )
    record = _record_of(world, proposal)
    assert (record["offer"], record["held_match"]) == ("full", None)
    if trade:
        fee_id = _line_id(_id(text, proposal), fee)
        assert re.search(rf"(?m)^{re.escape(fee_id)} +u ", text)
        text = _edit(text, fee_id, status="-")
    return text, proposal, line


@pytest.mark.parametrize("trade", [False, True], ids=["queued", "trade line"])
def test_c239_a_creates_over_a_match_shown_as_only_offered(world: World, trade: bool) -> None:
    text, proposal, _ = _moved(world, trade=trade)
    record = _record_of(world, proposal)

    assert world.decide(_edit(text, _id(text, proposal), status="a")) == (0, "")

    row = world.row(proposal)
    assert (row["status"], row["matched_entry"], row["match_source"]) == (
        "approved",
        None,
        None,
    )
    assert row["approved_account"] == (CLEARING if trade else FOOD)
    assert _record_of(world, proposal) == {**record, "approved": CREATE}
    assert _claims() == {}


def test_c239_m_confirms_the_match_of_the_trade_line(world: World) -> None:
    text, proposal, line = _moved(world, trade=True)
    entry = world.row(proposal)["matched_entry"]

    chosen = _edit(text, _line_id(_id(text, proposal), line), status="m")
    assert world.decide(chosen) == (0, "")

    row = world.row(proposal)
    assert (row["status"], row["matched_entry"], row["match_source"]) == (
        "approved",
        entry,
        "chosen",
    )
    assert row["approved_account"] is None
    assert _record_of(world, proposal)["approved"] == _match(entry)


# --- what is never written `a` ---------------------------------------------------------------


def test_c322_an_account_that_escaping_changes_is_never_marked_a(books: Books) -> None:
    """The file shows another name than the one an `a` would approve."""
    books.spent(ONE)
    marked = {
        account: _marks(
            books,
            _rendered(books, Row(ONE, "pending", A, destination=account, passed=True)),
            ONE,
        )
        for account in (FUN, f"{FUN}\u202e")
    }

    assert marked == {FUN: ["a"], f"{FUN}\u202e": ["?"]}


# --- splits ---------------------------------------------------------------------------------


def _of_one_part(world: World) -> tuple[str, str]:
    """C339: a row for which a split rule proposed a single part, every gate passed: the
    file and the proposal's ID."""
    split = [{"account": FUN.split(":"), "amount_cents": 4290}]
    proposal = world.stage(
        disposition="create_split", proposed_splits=json.dumps(split), method="rule"
    )
    text = world.record(
        _typed_row(
            proposal,
            splits=(_rf().Posting(FUN, 4290, "EUR"),),
            method="rule",
            gates=_rf().Gates(*[True] * 5),
        )
    )
    return text, proposal


def _approved_split(world: World, proposal: str) -> list[tuple[str, int]]:
    row = world.row(proposal)
    assert (row["status"], row["approved_account"]) == ("approved", None)
    load_splits = importlib.import_module("autobook.staging").load_splits
    return [
        (":".join(account), cents) for account, cents in load_splits(row["approved_splits"])
    ]


def test_c339_a_split_of_one_part_is_approved_only_as_it_was_proposed(world: World) -> None:
    text, proposal = _of_one_part(world)
    row_id = _id(text, proposal)
    assert re.search(rf"(?m)^{row_id} +a ", text)

    assert world.decide(text) == (0, "")
    assert _approved_split(world, proposal) == [(FUN, 4290)]

    assert world.decide(_edit(text, f"{row_id}.1", account=HOUSEHOLD)) == (0, "")
    assert _approved_split(world, proposal) == [(HOUSEHOLD, 4290)]

    changed = _edit(text, f"{row_id}.1", amount="42,91")
    reason = "a split needs two parts or more"
    assert world.refused(changed) == _message(_number(changed, row_id), reason)

    of_two = _written(text, row_id, f"30,00 EUR  {FUN}", f"12,90 EUR  {HOUSEHOLD}")
    assert world.decide(of_two) == (0, "")
    assert _approved_split(world, proposal) == [(FUN, 3000), (HOUSEHOLD, 1290)]


def test_c96_exchanged_accounts_of_a_split_are_not_approved(books: Books) -> None:
    """One entry from elsewhere moves both of the user's accounts that the split names."""
    books.write("arrived", f"{B}  6.00 EUR", f"{DEPOSIT}  3.00 EUR", f"{INCOME}  -9.00 EUR")
    text = _review_of_parts(books, (B, 600), (DEPOSIT, 300))
    exchanged = books.type_part(books.mark(text, "PARTS ONE", "a"), "PARTS ONE", 1, DEPOSIT)
    exchanged = books.type_part(exchanged, "PARTS ONE", 2, B)

    assert KEPT in books.accepted(exchanged)

    saved_as = json.loads(books.row("PARTS ONE")["human_correction"])["saved"]
    assert [(":".join(p["account"]), p["amount_cents"]) for p in saved_as] == [
        (DEPOSIT, 600),
        (B, 300),
        (FOOD, 100),
    ]
    assert books.state("PARTS ONE") == ("pending", None, None, None)
    assert books.approvals("PARTS ONE") == {}


# --- multi-currency and possible FX legs ----------------------------------------------------


def test_c107_a_possible_fx_leg_with_a_candidate_cannot_be_created(books: Books) -> None:
    books.rules(rule("shop", "SHOP", M) + "auto = false\n")
    books.spent(ONE)
    assert books.row(ONE)["queue_reason"] == "possible FX leg"
    books.paid("by hand")
    text = books.review()
    assert books.baseline(text, ONE)["offer"] == "full"
    books.refused(books.mark(text, ONE, "a"), EXCLUDED)

    books.propose_again()  # which finds the entry and leaves it to the user

    again = books.review()
    assert books.baseline(again, ONE)["offer"] == "full"
    books.refused(books.mark(again, ONE, "a"), TO_CONFIRM)
