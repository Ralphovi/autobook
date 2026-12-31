"""What ``review-file`` writes ``decide`` reads back, and no ``a`` books a line beside an
entry that the review showed as offered and that is a regular match by now.

The review-file specification (``docs/design/specs/review-file/v1.md``), R4 (with G5) and
R9 to R11; the case IDs are those of its *Conformance* table. The commands run over a
synthetic ledger and configuration in ``tmp_path``, through the worlds of
``test_decide`` and ``test_review_candidates``. Everything is invented.

Nothing of Autobook is imported at module scope or in a fixture: a missing piece must fail
a test, not the collection.
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_decide import (
    CHECKING,
    EQUITY,
    FOOD,
    FUN,
    HOUSEHOLD,
    NAME,
    World,
    _coa,
    _edit,
    _facts,
    _id,
    _message,
    _number,
    _parse,
    _record,
    _written,
)
from tests.test_propose_classify import shown
from tests.test_review_candidates import (
    CREATE,
    EITHER,
    KEPT,
    LEFT,
    LOST,
    UNSHOWN,
    Books,
    _autobook_id,
    _offered,
    _split_in_staging,
    _without_rows,
)
from tests.test_review_candidates import (
    DEPOSIT as OTHER,
)
from tests.test_review_candidates import (
    A as SOURCE,
)
from tests.test_review_candidates import (
    B as OWN,
)

CARD = "Liabilities:Card"  # as OTHER, the user's own, with no statements

# Each of the first two holds a character the file shows as U+FFFD, so they are shown alike.
# Most of the tests give the chart to the parser; one opens the account in the ledger.
HIDDEN = "Expenses:Zero\u200bWidth"
HIDDEN_TOO = "Expenses:Zero\u200cWidth"
SHOWN = "Expenses:Zero\ufffdWidth"

# What `decide` says of an `a` beside an offered entry that is a regular match by now, and
# how to go on, by the row's status.
REGULAR = (
    "an entry the review showed as only offered is now a regular match, so `a` cannot book"
    " the line beside it"
)
PENDING = "take a new review"
SKIPPED = "run `autobook propose`, then take a new review"
APPROVED = (
    "the earlier decision stands; to decide again, save the row with `?` and then take a new"
    " review"
)


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The commands leave descriptor 1 on standard error; put it back."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path


@pytest.fixture
def world(home: Path, capsys: pytest.CaptureFixture[str]) -> World:
    return World(home, capsys)


@pytest.fixture
def books(home: Path, capsys: pytest.CaptureFixture[str]) -> Books:
    return Books(home, capsys)


def _path(account: str) -> tuple[str, ...]:
    return tuple(account.split(":"))


def _stage_parts(world: World, *parts: tuple[str, int]) -> str:
    """A row a split rule proposed, with these parts in cents."""
    return world.stage(
        amount=-sum(cents for _, cents in parts),
        disposition="create_split",
        proposed_splits=json.dumps(
            [{"account": list(_path(a)), "amount_cents": c} for a, c in parts]
        ),
        method="rule",
        rule_id="parts",
    )


def _account(text: str, line_id: str) -> str:
    """The account column of a row line or a posting line."""
    tokens = text.split("\n")[_number(text, line_id) - 1].split()
    return str(tokens[4 if tokens[1] == ">" else 5])


def _amounts(text: str, row_id: str, **parts: str) -> str:
    """``text`` with the amounts of the posting lines ``p1``, ``p2``, ... typed over."""
    for name, amount in parts.items():
        text = _edit(text, f"{row_id}.{name[1:]}", amount=amount)
    return text


def _splits(decision: Any) -> list[tuple[tuple[str, ...], int]]:
    return [(posting.account, posting.amount) for posting in decision.splits]


def _refused_at(world: World, text: str, facts: Any, line_id: str, reason: str) -> None:
    """The parser refuses ``text`` for ``reason``, at the line ``line_id``."""
    parser = importlib.import_module("autobook.pipeline.review_parser")
    with pytest.raises(parser.ReviewFileError, match=reason) as raised:
        _parse(world, text, facts)
    assert raised.value.line == _number(text, line_id)


# --- 1. an untouched part of an edited split (R11) ------------------------------------------


@pytest.mark.parametrize(
    "beside", [(), (SHOWN,)], ids=["no account as shown", "an account as shown"]
)
def test_c324_an_untouched_part_of_an_edited_split_keeps_its_staged_account(
    world: World, beside: tuple[str, ...]
) -> None:
    proposal = _stage_parts(world, (HIDDEN, 1250), (HOUSEHOLD, 7650))
    text = world.review()
    row_id = _id(text, proposal)
    assert _account(text, f"{row_id}.1") == SHOWN
    saved = _amounts(_edit(text, row_id, status="a"), row_id, p1="10,00", p2="79,00")
    facts = _facts(world, saved, _coa(HIDDEN, *beside))

    decision = _parse(world, saved, facts)[proposal]

    assert _splits(decision) == [(_path(HIDDEN), 1000), (_path(HOUSEHOLD), 7900)]
    _record(world, facts, decision)
    row = world.row(proposal)
    stored = json.loads(row["approved_splits"])
    assert (row["status"], stored[0]["account"]) == ("approved", list(_path(HIDDEN)))
    # The split is the user's own all the same.
    assert json.loads(row["human_correction"])["saved"] == stored


def test_c324_the_ledger_opens_the_account_of_an_untouched_part(world: World) -> None:
    """The same through the commands, which load the ledger."""
    with (world.root / "ledger.beancount").open("a", encoding="utf-8") as ledger:
        ledger.write(f"2020-01-01 open {HIDDEN}\n")
    proposal = _stage_parts(world, (HIDDEN, 1250), (HOUSEHOLD, 7650))
    text = world.review()
    row_id = _id(text, proposal)
    saved = _amounts(_edit(text, row_id, status="a"), row_id, p1="10,00", p2="79,00")

    assert world.decide(saved) == (0, "")

    row = world.row(proposal)
    stored = [(p["account"], p["amount_cents"]) for p in json.loads(row["approved_splits"])]
    assert row["status"] == "approved"
    assert stored == [(list(_path(HIDDEN)), 1000), (list(_path(HOUSEHOLD)), 7900)]


def test_c358_an_untouched_part_keeps_its_staged_account_beside_an_added_one(
    world: World,
) -> None:
    proposal = _stage_parts(world, (HIDDEN, 1250), (HOUSEHOLD, 7650))
    text = world.review()
    row_id = _id(text, proposal)
    saved = _amounts(_edit(text, row_id, status="a"), row_id, p2="66,50")
    saved += f"{row_id}.3  >  10,00  EUR  {FUN}\n"

    decision = _parse(world, saved, _facts(world, saved, _coa(HIDDEN)))[proposal]

    assert _splits(decision) == [
        (_path(HIDDEN), 1250),
        (_path(HOUSEHOLD), 6650),
        (_path(FUN), 1000),
    ]


def _without_its_first_part(text: str, row_id: str) -> str:
    """A split of 10.00, 20.00 and 59.00 EUR, the second part shown as ``SHOWN``, once the
    user has deleted the first and renumbered the rest: what was ``.2`` is ``.1`` and takes
    the amounts of both."""
    parts = (f"30,00 EUR  {SHOWN}", f"59,00 EUR  {HOUSEHOLD}")
    return _written(text, row_id, *parts, source="-89,00 EUR")


@pytest.mark.parametrize("status", ["a", "?", "s"])
def test_c359_parts_shown_alike_are_read_as_text(world: World, status: str) -> None:
    """With the first of them deleted and the rest renumbered, the column of what is then
    ``.1`` does not say which account it stands for, so nothing is guessed."""
    proposal = _stage_parts(world, (HIDDEN, 1000), (HIDDEN_TOO, 2000), (HOUSEHOLD, 5900))
    text = world.review()
    row_id = _id(text, proposal)
    facts = _facts(world, text, _coa(HIDDEN, HIDDEN_TOO))

    saved = _edit(_without_its_first_part(text, row_id), row_id, status=status)
    _refused_at(world, saved, facts, f"{row_id}.1", "no such account in the ledger")
    # Nor where only amounts were changed and no number.
    saved = _amounts(_edit(text, row_id, status=status), row_id, p1="11,00", p2="19,00")
    _refused_at(world, saved, facts, f"{row_id}.1", "no such account in the ledger")


def test_c359_parts_shown_alike_of_one_account_keep_it(world: World) -> None:
    proposal = _stage_parts(world, (HIDDEN, 1000), (HIDDEN, 2000))
    text = world.review()
    row_id = _id(text, proposal)
    saved = _amounts(_edit(text, row_id, status="a"), row_id, p1="11,00", p2="19,00")

    decision = _parse(world, saved, _facts(world, saved, _coa(HIDDEN)))[proposal]

    assert _splits(decision) == [(_path(HIDDEN), 1100), (_path(HIDDEN), 1900)]


@pytest.mark.parametrize("status", ["a", "?", "s"])
def test_c373_a_part_under_another_number_is_read_as_text(world: World, status: str) -> None:
    """No other part is shown like it, but the column is not as ``.1`` was shown."""
    proposal = _stage_parts(world, (FOOD, 1000), (HIDDEN, 2000), (HOUSEHOLD, 5900))
    text = world.review()
    row_id = _id(text, proposal)
    facts = _facts(world, text, _coa(HIDDEN))

    saved = _edit(_without_its_first_part(text, row_id), row_id, status=status)

    _refused_at(world, saved, facts, f"{row_id}.1", "no such account in the ledger")


def test_c358_an_account_typed_on_a_part_of_an_edited_split_is_judged_as_typed(
    world: World,
) -> None:
    proposal = _stage_parts(world, (HIDDEN, 1250), (HOUSEHOLD, 7650))
    text = world.review()
    row_id = _id(text, proposal)
    saved = _amounts(_edit(text, row_id, status="a"), row_id, p1="10,00", p2="79,00")
    saved = _edit(saved, f"{row_id}.1", account=FUN)

    decision = _parse(world, saved, _facts(world, saved, _coa(HIDDEN)))[proposal]

    assert _splits(decision)[0] == (_path(FUN), 1000)


@pytest.mark.parametrize("status", ["a", "?", "s"])
@pytest.mark.parametrize(
    ("account", "reason"),
    [
        (CHECKING, "the destination is the source account"),
        ("Expenses:Gone", "no such account in the ledger"),
        (EQUITY, "a part of a split cannot book to equity"),
    ],
)
def test_c340_an_untouched_part_of_an_edited_split_is_checked_at_every_status(
    world: World, account: str, reason: str, status: str
) -> None:
    proposal = _stage_parts(world, (account, 100), (FOOD, 200))
    text = world.review()
    row_id = _id(text, proposal)
    saved = _amounts(_edit(text, row_id, status=status), row_id, p1="1,50", p2="1,50")

    _refused_at(world, saved, _facts(world, saved), f"{row_id}.1", reason)


@pytest.mark.parametrize(
    ("account", "at", "reason"),
    [
        (CHECKING, ".1", "the destination is the source account"),
        ("Expenses:Gone", "", "no such account in the ledger"),
    ],
)
def test_c340_a_split_left_as_written_is_refused_only_at_a(
    world: World, account: str, at: str, reason: str
) -> None:
    proposal = _stage_parts(world, (account, 100), (FOOD, 200))
    text = world.review()
    row_id = _id(text, proposal)
    facts = _facts(world, text)

    for status in ("?", "s"):
        _parse(world, _edit(text, row_id, status=status), facts)

    _refused_at(world, _edit(text, row_id, status="a"), facts, f"{row_id}{at}", reason)


# --- 2. a staged account named like a placeholder (R10, R11) --------------------------------

PLACEHOLDERS = ["(split)", "(none)", "(orphaned match)"]


def _no_account(world: World, saved: str, line_id: str) -> None:
    """The file is refused at the line of ``line_id``. All of the message is fixed text, so
    it does not quote the staged account (R13)."""
    line = _number(saved, line_id)
    assert world.refused(saved) == _message(line, "no such account in the ledger")


@pytest.mark.parametrize("name", PLACEHOLDERS)
def test_c360_a_row_whose_account_reads_as_a_placeholder_shows_none(
    world: World, name: str
) -> None:
    proposal = world.stage(proposed_account=name)
    text = world.review()
    row_id = _id(text, proposal)

    assert world.decide(text) == (0, "")
    assert world.row(proposal)["status"] == "pending"
    assert _account(text, row_id) == "(none)"
    _no_account(world, _edit(text, row_id, status="a"), row_id)
    assert world.decide(_edit(text, row_id, status="a", account=FOOD)) == (0, "")
    row = world.row(proposal)
    assert (row["status"], row["approved_account"]) == ("approved", FOOD)


@pytest.mark.parametrize("name", PLACEHOLDERS)
def test_c361_a_part_whose_account_reads_as_a_placeholder_shows_none(
    world: World, name: str
) -> None:
    proposal = _stage_parts(world, (name, 1250), (HOUSEHOLD, 7650))
    text = world.review()
    row_id = _id(text, proposal)

    assert world.decide(text) == (0, "")
    assert world.row(proposal)["status"] == "pending"
    assert _account(text, f"{row_id}.1") == "(none)"
    _no_account(world, _edit(text, row_id, status="a"), row_id)
    typed = _edit(_edit(text, row_id, status="a"), f"{row_id}.1", account=FOOD)
    assert world.decide(typed) == (0, "")
    row = world.row(proposal)
    assert row["status"] == "approved"
    assert json.loads(row["approved_splits"])[0]["account"] == list(_path(FOOD))


@pytest.mark.parametrize("name", PLACEHOLDERS)
@pytest.mark.parametrize("split", [False, True], ids=["row", "part of a split"])
def test_c372_a_review_that_shows_the_placeholder_name_itself_is_still_read(
    world: World, name: str, split: bool
) -> None:
    """As ``review-file`` wrote it before such a name was shown as ``(none)``: the staged
    name, its space replaced."""
    if split:
        proposal = _stage_parts(world, (name, 1250), (HOUSEHOLD, 7650))
    else:
        proposal = world.stage(proposed_account=name)
    text = world.review()
    row_id = _id(text, proposal)
    column = f"{row_id}.1" if split else row_id
    # The renderer before the change left the space replaced, so the edit is a no-op there.
    older = _edit(text, column, account=name.replace(" ", "\ufffd"))

    assert world.decide(older) == (0, "")
    row = world.row(proposal)
    assert (row["status"], row["human_correction"]) == ("pending", None)
    approving = _edit(older, row_id, status="a")
    _no_account(world, approving, row_id)
    assert world.decide(_edit(approving, column, account=FOOD)) == (0, "")
    row = world.row(proposal)
    saved = json.loads(row["approved_splits"])[0]["account"] if split else FOOD.split(":")
    assert (row["status"], saved) == ("approved", FOOD.split(":"))
    assert row["approved_account"] == (None if split else FOOD)


def test_c374_a_split_written_on_a_row_whose_account_is_named_split_is_read(
    world: World,
) -> None:
    """With posting lines under the row, ``(split)`` is no staged name left as written, in
    an older review either, which shows it."""
    proposal = world.stage(proposed_account="(split)")
    text = world.review()
    saved = _written(text, _id(text, proposal), f"30,00 EUR  {FOOD}", f"12,90 EUR  {FUN}")

    assert world.decide(saved) == (0, "")

    row = world.row(proposal)
    stored = [(p["account"], p["amount_cents"]) for p in json.loads(row["approved_splits"])]
    assert row["status"] == "approved"
    assert stored == [(list(_path(FOOD)), 3000), (list(_path(FUN)), 1290)]


def test_c325_none_typed_over_the_account_of_a_part_still_aborts(world: World) -> None:
    proposal = _stage_parts(world, (FOOD, 1250), (HOUSEHOLD, 7650))
    text = world.review()
    row_id = _id(text, proposal)

    for status in ("?", "a"):
        saved = _edit(_edit(text, row_id, status=status), f"{row_id}.1", account="(none)")
        assert "a posting needs an account" in world.refused(saved), status


def _asks(books: Books, text: str) -> str:
    """What the comment above the row says that `a` needs."""
    comment = books.comments(text, "SHOP ONE")[-1]
    return comment.partition("; ")[2]


@pytest.mark.parametrize("name", PLACEHOLDERS)
def test_c371_the_comment_asks_for_an_account_where_the_column_shows_none(
    books: Books, name: str
) -> None:
    unproposed = _asks(books, _offered(books))
    assert unproposed == f"a needs an account {EITHER}"
    books.set("SHOP ONE", proposed_account=name)

    text = books.review()

    assert shown(text)[books.row_id(text, "SHOP ONE")] == ("?", "(none)")
    assert _asks(books, text) == unproposed
    books.accepted(books.mark(text, "SHOP ONE", "a", FUN))
    assert books.state("SHOP ONE") == ("approved", None, None, FUN)


@pytest.mark.parametrize("name", PLACEHOLDERS)
def test_c371_the_comment_tells_the_parts_of_a_split_apart(books: Books, name: str) -> None:
    _offered(books)
    closed = "Expenses:Old"  # on 1 January 2026
    books.set("SHOP ONE", proposed_splits=_split_in_staging((name, 700), (closed, 300)))

    text = books.review()

    row_id = books.row_id(text, "SHOP ONE")
    needed = f"an account on {row_id}.1 and another account on {row_id}.2"
    assert _account(text, f"{row_id}.1") == "(none)"
    assert _asks(books, text) == f"a needs {needed} {EITHER}"
    typed = books.type_part(books.mark(text, "SHOP ONE", "a"), "SHOP ONE", 1, FUN)
    books.accepted(books.type_part(typed, "SHOP ONE", 2, FUN))
    assert books.state("SHOP ONE") == ("approved", None, None, None)
    saved = json.loads(books.row("SHOP ONE")["approved_splits"])
    assert saved == json.loads(_split_in_staging((FUN, 700), (FUN, 300)))


@pytest.mark.parametrize("name", PLACEHOLDERS)
def test_c371_the_comment_of_a_match_with_a_copy_asks_for_an_account(
    books: Books, name: str
) -> None:
    number = books.paid("by hand")
    books.spent("SHOP ONE")
    books.copy(number)
    unproposed = books.comments(books.review(), "SHOP ONE")
    assert unproposed[-1].endswith(f"; a needs an account {EITHER}")
    books.set("SHOP ONE", proposed_account=name)

    text = books.review()

    assert books.comments(text, "SHOP ONE") == unproposed
    books.accepted(books.mark(text, "SHOP ONE", "a", FUN))
    assert books.state("SHOP ONE") == ("approved", None, None, FUN)


# --- 3. too many posting lines (R9) ---------------------------------------------------------


def _not_written(world: World, proposal: str, what: str) -> None:
    """``review-file`` writes and records nothing, says that it cannot show ``what``, and
    names the row by its ID alone."""
    before = world.digest()
    cli = importlib.import_module("autobook.cli")

    assert cli.main(["review-file", "--config", str(world.config)]) == 2
    out, err = world.capsys.readouterr()

    assert (out, world.digest()) == ("", before)
    assert err == f"error: {what} {proposal} cannot be shown; nothing was recorded\n"


def test_c362_a_split_of_10000_posting_lines_is_written_and_read(world: World) -> None:
    proposal = _stage_parts(world, *[(FOOD, 1)] * 9999)
    text = world.review()
    row_id = _id(text, proposal)
    assert f"\n{row_id}.9999 " in text

    assert world.decide(_edit(text, row_id, status="a")) == (0, "")
    assert world.row(proposal)["status"] == "approved"


def test_c362_a_split_of_10001_posting_lines_is_not_written(world: World) -> None:
    proposal = _stage_parts(world, *[(FOOD, 1)] * 10000)
    world.update(proposal, name=NAME)

    _not_written(world, proposal, "the staged row")


def _book_postings(world: World, count: int) -> None:
    """An entry of ``count`` postings that the row's search finds."""
    lines = [f"  {CHECKING}  -42.90 EUR", f"  {FOOD}  42.90 EUR"]
    lines += [f"  {FUN}  0.00 EUR"] * (count - len(lines))
    with (world.root / "ledger.beancount").open("a", encoding="utf-8") as ledger:
        ledger.write('2026-07-14 * "many"\n' + "\n".join(lines) + "\n")


def test_c363_a_candidate_of_10000_posting_lines_is_written_and_read(world: World) -> None:
    proposal = world.stage(proposed_account=FOOD)
    _book_postings(world, 10000)
    text = world.review()
    assert ".9999 " in text

    assert world.decide(text) == (0, "")
    assert world.decide(_edit(text, _id(text, proposal), status="a")) == (0, "")


def test_c363_a_candidate_of_10001_posting_lines_is_not_written(world: World) -> None:
    proposal = world.stage(proposed_account=FOOD, name=NAME)
    _book_postings(world, 10001)

    _not_written(world, proposal, "an entry of the ledger that may belong to the staged row")


# --- 4. an offered entry that is a regular match by now (R4, G5) ----------------------------
#
# C238's setup: SHOP ONE is matched (`search`) to the hand-written entry H, which moves
# 10.00 EUR to an account of the user's that is no source. The review is written while that
# account's `open` names a second currency, so section 7 only offers H.

ROW = "SHOP ONE"


def _only_offered(books: Books) -> str:
    books.write("by hand", f"{SOURCE}  -10.00 EUR", f"{OTHER}  10.00 EUR")
    books.spent(ROW)
    books.set(ROW, proposed_account=FOOD)
    books.reopen(OTHER, "EUR,GBP")
    text = books.review()
    assert [line["fx_offered"] for line in books.baseline(text, ROW)["lines"]] == [True]
    return text


def _regular_now(books: Books) -> None:
    """H stays as it is, and section 7 no longer only offers it."""
    books.reopen(OTHER, "EUR")


def _refused_beside(books: Books, saved: str, go_on: str) -> None:
    """G5 refuses the file at the line of ROW, and the message says how to ``go_on``. All of
    it is fixed text, so it quotes nothing of the row, the file or the entry (R13)."""
    line = _number(saved, books.row_id(saved, ROW))
    message = f"error: review file line {line}: {REGULAR}: {go_on}; nothing was recorded\n"
    books.refused(saved, message)
    assert books.checked(saved).err == message


def _listed_again(books: Books) -> str:
    """A new review lists the row, and shows H as the ordinary match it is."""
    text = books.review()
    assert books.row_id(text, ROW) in shown(text)
    lines = books.baseline(text, ROW)["lines"]
    assert [line["fx_offered"] for line in lines] == [False]
    return text


def test_c364_a_with_an_account_typed_over_is_refused(books: Books) -> None:
    text = _only_offered(books)
    typed = books.mark(text, ROW, "a", FUN)
    _regular_now(books)

    _refused_beside(books, typed, PENDING)

    again = _listed_again(books)
    books.accepted(books.mark(again, ROW, "a"))
    assert books.state(ROW) == ("approved", books.content_hash("by hand"), "search", None)


@pytest.mark.parametrize("confirmed", ["m", "a"])
def test_c365_a_after_a_confirm_is_refused(books: Books, confirmed: str) -> None:
    text = _only_offered(books)
    if confirmed == "m":
        books.accepted(books.choose(text, ROW, "by hand"))
        _regular_now(books)
    else:
        _regular_now(books)
        books.accepted(books.mark(books.review(), ROW, "a"))
    stands = books.state(ROW)

    _refused_beside(books, books.mark(text, ROW, "a"), APPROVED)

    assert books.state(ROW) == stands
    books.accepted(text)  # its row is `?`
    assert books.state(ROW)[0] == "pending"
    assert books.approvals(ROW) == {}
    _listed_again(books)


def test_c366_a_after_s_is_refused(books: Books) -> None:
    text = _only_offered(books)
    books.accepted(books.mark(text, ROW, "s"))
    _regular_now(books)

    _refused_beside(books, books.mark(text, ROW, "a"), SKIPPED)

    books.propose_again()
    _listed_again(books)


def test_c367_a_create_recorded_while_offered_is_not_recorded_again(books: Books) -> None:
    text = _only_offered(books)
    saved = books.mark(text, ROW, "a")
    books.accepted(saved)
    _regular_now(books)

    _refused_beside(books, saved, APPROVED)

    assert books.state(ROW) == ("approved", None, None, FOOD)  # the create stays
    books.accepted(text)
    assert books.state(ROW)[0] == "pending"
    _listed_again(books)


def test_c368_a_after_the_match_was_given_up_is_refused(books: Books) -> None:
    text = _only_offered(books)
    books.accepted(books.choose(text, ROW, "by hand"))
    assert books.state(ROW) == ("approved", books.content_hash("by hand"), "chosen", None)
    books.accepted(text)
    assert books.state(ROW)[:3] == ("pending", None, None)
    _regular_now(books)

    _refused_beside(books, books.mark(text, ROW, "a"), PENDING)

    _listed_again(books)


def test_c369_a_that_would_only_queue_the_row_is_refused(books: Books) -> None:
    text = _only_offered(books)
    typed = books.mark(text, ROW, "a", FUN)
    _regular_now(books)
    books.reopen(SOURCE, "")  # so the source account cannot book the line: L1 queues it

    _refused_beside(books, typed, PENDING)


def _offers(books: Books, text: str) -> list[bool]:
    """``fx_offered`` of each line the review shows under the row, the offered ones last."""
    return sorted(line["fx_offered"] for line in books.baseline(text, ROW)["lines"])


def _beside_two(books: Books, **proposed: object) -> str:
    """The review of ROW beside H, offered, and K, a match like any other: the search found
    both, so the row holds no match. It is proposed as given, or to FOOD."""
    books.write("by hand", f"{SOURCE}  -10.00 EUR", f"{OTHER}  10.00 EUR")
    books.paid("also by hand")
    books.spent(ROW)
    assert books.row(ROW)["matched_entry"] is None
    books.set(ROW, **(proposed or {"proposed_account": FOOD}))
    books.reopen(OTHER, "EUR,GBP")
    text = books.review()
    assert _offers(books, text) == [False, True]
    return text


def test_c370_a_beside_an_offered_entry_the_row_was_not_matched_to_is_refused(
    books: Books,
) -> None:
    saved = books.mark(_beside_two(books), ROW, "a")
    assert books.checked(saved).code == 0
    _regular_now(books)

    _refused_beside(books, saved, PENDING)

    again = books.review()
    books.accepted(books.mark(again, ROW, "a"))
    assert books.state(ROW)[0] == "approved"


def test_c370_a_beside_an_offered_entry_that_is_gone_is_a_create(books: Books) -> None:
    saved = books.mark(_beside_two(books), ROW, "a")
    books.delete(0)  # H
    _regular_now(books)

    books.accepted(saved)

    assert books.state(ROW) == ("approved", None, None, FOOD)


def test_c233_one_offered_entry_that_is_a_regular_match_is_enough(books: Books) -> None:
    """The fifth copy: the entry itself moves two currencies, so it is still only offered."""
    _offered(books, account=FOOD)
    copy = (f"{SOURCE}  -10.00 EUR", f"{OTHER}  10.00 EUR")
    books.write("copy", *copy, autobook_id=_autobook_id("A"))
    books.reopen(OTHER, "EUR,GBP")
    text = books.review()
    assert _offers(books, text) == [True, True]
    saved = books.mark(text, ROW, "a")
    assert books.checked(saved).code == 0
    _regular_now(books)

    _refused_beside(books, saved, PENDING)

    books.delete(0)  # nor does it matter what becomes of the other
    _refused_beside(books, saved, PENDING)


@pytest.mark.parametrize("gone", [0, 1])
def test_c376_each_entry_of_an_offered_line_counts(books: Books, gone: int) -> None:
    """R2: H and a like entry with an ID stand on one line, whichever of them is left."""
    postings = (f"{SOURCE}  -10.00 EUR", f"{OTHER}  10.00 EUR")
    books.write("by hand", *postings)
    books.write("by hand", *postings, autobook_id=_autobook_id("A"))
    books.spent(ROW)
    books.set(ROW, proposed_account=FOOD)
    books.reopen(OTHER, "EUR,GBP")
    text = books.review()
    (line,) = books.baseline(text, ROW)["lines"]
    assert (line["fx_offered"], len(line["entries"])) == (True, 2)
    saved = books.mark(text, ROW, "a")
    assert books.checked(saved).code == 0
    books.delete(gone)
    _regular_now(books)

    _refused_beside(books, saved, PENDING)


def test_c376_g5_is_reported_where_g3_refuses_too(books: Books) -> None:
    _offered(books, account=FOOD)
    copy = (f"{SOURCE}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    books.write("copy", *copy, autobook_id=_autobook_id("A"))  # as section 7 would match it
    books.write("by hand too", f"{SOURCE}  -10.00 EUR", f"{OTHER}  10.00 EUR")
    books.reopen(OTHER, "EUR,GBP")
    text = books.review()
    assert _offers(books, text) == [False, True, True]
    saved = books.mark(text, ROW, "a")
    books.refused(saved, UNSHOWN)
    _regular_now(books)

    _refused_beside(books, saved, PENDING)


def _matched_beside_an_offered_one(books: Books) -> str:
    """The review of ROW matched to K, which `a` confirms, beside H, booked since."""
    books.paid("also by hand")
    books.spent(ROW)
    assert books.row(ROW)["matched_entry"] is not None
    books.write("by hand", f"{SOURCE}  -10.00 EUR", f"{OTHER}  10.00 EUR")
    books.reopen(OTHER, "EUR,GBP")
    text = books.review()
    assert _offers(books, text) == [False, True]
    return text


def test_c376_g4_is_reported_where_g5_refuses_too(books: Books) -> None:
    typed = books.mark(_matched_beside_an_offered_one(books), ROW, "a", FUN)
    _regular_now(books)
    _refused_beside(books, typed, PENDING)

    books.delete(0)  # K, so the row's match is lost

    books.refused(typed, LOST)


# --- what stays as it was


@pytest.mark.parametrize("account", [None, FUN], ids=["as shown", "typed over"])
@pytest.mark.parametrize("first", [None, "m", "s"], ids=["at once", "after m", "after s"])
def test_c238_a_beside_an_entry_still_only_offered_is_a_create(
    books: Books, first: str | None, account: str | None
) -> None:
    text = _only_offered(books)
    record = books.baseline(text, ROW)
    if first == "m":
        books.accepted(books.choose(text, ROW, "by hand"))
    elif first == "s":
        books.accepted(books.mark(text, ROW, "s"))

    books.accepted(books.mark(text, ROW, "a", account))

    assert books.state(ROW) == ("approved", None, None, account or FOOD)
    assert books.baseline(text, ROW) == {**record, "approved": CREATE}


@pytest.mark.parametrize("account", [None, FUN], ids=["as shown", "typed over"])
@pytest.mark.parametrize("confirmed", [False, True], ids=["at once", "after a confirm"])
def test_c234_a_beside_an_entry_changed_since_the_review_is_a_create(
    books: Books, confirmed: bool, account: str | None
) -> None:
    text = _offered(books, account=FOOD)
    postings = (f"{SOURCE}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    books.edit(0, "by hand", *postings, autobook_id=_autobook_id("A"))
    if confirmed:
        books.accepted(books.mark(books.review(), "SHOP ONE", "a"))

    books.accepted(books.mark(text, "SHOP ONE", "a", account))

    assert books.state("SHOP ONE") == ("approved", None, None, account or FOOD)


@pytest.mark.parametrize("first", [None, "a", "s"], ids=["at once", "after a", "after s"])
def test_c129_a_over_a_match_shown_as_an_ordinary_one_is_a_create(
    books: Books, first: str | None
) -> None:
    books.paid("by hand")
    books.spent(ROW)
    books.set(ROW, proposed_account=FOOD)
    text = books.review()
    if first is not None:
        books.accepted(books.mark(text, ROW, first))

    books.accepted(books.mark(text, ROW, "a", FUN))

    assert books.state(ROW) == ("approved", None, None, FUN)
    assert books.approvals(ROW) == {text.split()[2]: CREATE}


def test_c364_an_edit_that_changes_a_search_is_kept_and_creates_nothing(books: Books) -> None:
    text = _only_offered(books)
    typed = books.mark(text, ROW, "a", OWN)
    matched = books.row(ROW)["matched_entry"]
    _regular_now(books)

    assert KEPT in books.accepted(typed)

    assert books.state(ROW) == ("pending", matched, "search", None)
    assert json.loads(books.row(ROW)["human_correction"])["saved"] == OWN.split(":")
    assert books.approvals(ROW) == {}


def test_c375_m_on_the_entry_is_a_match(books: Books) -> None:
    text = _only_offered(books)
    _regular_now(books)

    books.accepted(books.choose(text, ROW, "by hand"))

    assert books.state(ROW) == ("approved", books.content_hash("by hand"), "chosen", None)


def test_c375_an_a_that_confirms_another_entry_is_a_confirm(books: Books) -> None:
    text = _matched_beside_an_offered_one(books)
    matched = books.row(ROW)["matched_entry"]
    _regular_now(books)

    books.accepted(books.mark(text, ROW, "a"))

    assert books.state(ROW) == ("approved", matched, "search", None)


# A decision that creates nothing, over a ledger where H is a regular match by now, or that
# cannot be searched. The row holds no match, so `decide` needs no search for it.


def _unsearchable(books: Books) -> None:
    """The ledger still loads, but an entry moves the row's account by a sum of more digits
    than the reader adds exactly."""
    wide = "1" + "0" * 110
    postings = (f"{SOURCE}  {wide} EUR", f"{FOOD}  -{wide} EUR", f"{SOURCE}  -1.00 EUR", FOOD)
    books.write("wide", *postings)


whatever_became_of_it = pytest.mark.parametrize("since", [_regular_now, _unsearchable])


@whatever_became_of_it
@pytest.mark.parametrize(
    ("mark", "account", "status"),
    [
        (None, None, "pending"),
        ("?", None, "pending"),
        ("s", None, "skipped"),
        ("a", OWN, "pending"),
    ],
    ids=["left out", "?", "s", "a with an edit that changes a search"],
)
def test_c375_a_decision_that_creates_nothing_is_recorded(
    books: Books,
    mark: str | None,
    account: str | None,
    status: str,
    since: Callable[[Books], None],
) -> None:
    text = _beside_two(books)
    saved = _without_rows(text) if mark is None else books.mark(text, ROW, mark, account)
    since(books)

    said = books.accepted(saved)

    assert (KEPT in said) == (account is not None)
    assert books.state(ROW) == (status, None, None, None)
    assert (books.row(ROW)["human_correction"] is not None) == (account is not None)


@whatever_became_of_it
@pytest.mark.parametrize("typed", [True, False], ids=["its edit kept", "left out"])
def test_c375_an_a_whose_gate_result_is_new_is_recorded(
    books: Books, typed: bool, since: Callable[[Books], None]
) -> None:
    """Of a part that nobody typed over, whose account names no currency any more. With
    another part typed over the edit is kept, although it changes no search."""
    parts = _split_in_staging((CARD, 700), (FOOD, 300))
    saved = books.mark(_beside_two(books, proposed_splits=parts), ROW, "a")
    if typed:
        saved = books.type_part(saved, ROW, 2, FUN)
    since(books)
    books.reopen(CARD, "")

    assert (KEPT if typed else LEFT) in books.accepted(saved)

    assert books.state(ROW) == ("pending", None, None, None)
    assert (books.row(ROW)["human_correction"] is not None) == typed


@whatever_became_of_it
@pytest.mark.parametrize("status", ["applied", "unverified"])
def test_c375_an_a_on_a_row_already_booked_is_recorded(
    books: Books, status: str, since: Callable[[Books], None]
) -> None:
    text = _beside_two(books)
    books.set(ROW, status=status, approved_account=FOOD, applied_entry=books.proposal(ROW))
    since(books)

    books.accepted(books.mark(text, ROW, "a"))

    assert books.state(ROW) == (status, None, None, FOOD)


@pytest.mark.parametrize("account", [None, FUN], ids=["as shown", "typed over"])
def test_c375_an_a_that_would_create_is_not_recorded_unsearched(
    books: Books, account: str | None
) -> None:
    saved = books.mark(_beside_two(books), ROW, "a", account)
    _unsearchable(books)

    books.refused(saved, "the ledger cannot be searched", code=2)
