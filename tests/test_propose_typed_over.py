"""``autobook propose`` proposes a row again with the account or split the user typed for it.

Proposal 0005 section 7, *A user's edit survives*, and the review-file specification, R3,
*A destination typed over*. A **kept edit** is a ``pending`` row whose
``human_correction`` holds a ``saved`` destination. Every statement is built by
``tests/fixtures/synthetic/ofx_builder.py``; the ledger, the rules file and the
configuration are written to ``tmp_path``, and everything in them is invented. The commands
are called as ``autobook.cli.main([...])``, and staging is read back with the standard
library's ``sqlite3``. The world is ``test_propose_correlate``'s.

A kept edit is made in one of two ways. Through the commands alone, A's ``open`` loses its
currency after ``review-file``, so ``decide`` queues the row with the edit
(:meth:`Books.keep`). As it will be once a review records its searches (#299), the row's
record of them is added to the review with SQL (:meth:`Books.searched`); the rest runs
through the commands. What no review shows yet either, a match confirmed and a rebind, is
recorded with the code ``decide`` records it with (:meth:`Books.recorded`), and the status
that a writer leaves is set with SQL.

Nothing of Autobook is imported at module scope or in a fixture: a missing module must
fail a test, not the collection.
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tests.test_propose_classify import marked, postings, rule, shown, trade
from tests.test_propose_correlate import DUPLICATED, MULTI, RULES, A, B, Ledger

# M is a source of two currencies, or of one until a test says otherwise.
M = "Assets:Pound"
FOOD = "Expenses:Food"
FEES = "Expenses:Fees"
FUN = "Expenses:Fun"

X = "GROCER ONE"  # a line of A that the rule `grocer`, R, books to Expenses:Food
R = "grocer"

QUEUED_BY_DECIDE = "queued, its source or clearing account cannot book it"

# The queue reasons, written out: none is read from the code or from a run.
ELSEWHERE = (
    "the ledger already holds an entry of this amount that does not move the typed account"
)
MOVES = "the ledger already holds an entry of this amount that moves the typed account"
TAKEN = "an entry of this amount that moves the typed account is matched to another line"
AMBIGUOUS = "ambiguous match"
NOT_CONFIGURED = "the source account is not configured"
TWO_CURRENCIES = "the source account has more than one currency"
UNKNOWN = "destination currency unknown"
PENDING = "pending transfer"
AMBIGUOUS_TRANSFER = "ambiguous transfer"
NOT_BOOKABLE = "counterpart not bookable"
DISAGREE = "transfer amounts disagree"
UNVERIFIED = "the entry is claimed by an unverified row"


class Books(Ledger):
    """:class:`Ledger` with what a test of a typed destination does and reads."""

    # -- setting out --

    def again(self) -> None:
        """Another ``autobook propose``. It takes a file, so the first one is handed over
        once more, which stages nothing."""
        self.proposed(str(self.root / "statement-1.ofx"))

    def start(self, *more: tuple[str, int, int], memo: str = X) -> None:
        """Propose the line ``memo`` of A, -10.00 on the 10th, and ``more`` lines of A."""
        self.proposed(self.lines(A, (memo, -1000, 10), *more))

    def proposed_with(self, account: str) -> None:
        """X, proposed by R, typed over with ``account`` and proposed with it."""
        self.start()
        self.keep(account)
        self.again()

    def unbookable_source(self, text: str) -> str:
        """``decide`` over ``text`` while A's ``open`` names no currency; what it says."""
        before = self.ledger.read_text(encoding="utf-8")
        opening = f"open {A} EUR\n"
        assert opening in before
        self.ledger.write_text(before.replace(opening, f"open {A}\n"), encoding="utf-8")
        result = self.decide(text)
        self.ledger.write_text(before, encoding="utf-8")
        assert result.code == 0, result.err
        return result.err

    def keep(self, account: str, memo: str = X, *, text: str | None = None) -> str:
        """Type ``account`` over the row and keep the edit; the review as saved."""
        saved = marked(text or self.review(), self.row(memo), "a", account)
        assert QUEUED_BY_DECIDE in self.unbookable_source(saved)
        row = self.row(memo)
        assert (row["status"], row["approved_account"]) == ("pending", None)
        return saved

    def keep_unknown(self, account: str) -> None:
        """The same with an account of unknown currency: ``decide`` keeps such an edit, for
        the review did not show the gate's result."""
        self.save(self.review(), "a", account)
        assert self.decision_of() == ("pending", None)

    def save_split(self, *parts: tuple[str, str]) -> None:
        """The same with a split of X, a part of which goes to such an account."""
        result = self.decide(self.split(self.review(), *parts))
        assert result.code == 0, result.err
        assert self.decision_of() == ("pending", None)

    def searched(self, text: str, memo: str = X) -> str:
        """Record for the row in the review ``text`` that A was searched, as a review will
        once it records its searches, so that ``decide`` keeps an edit that changes them."""
        review_id = text.split()[2]
        (review,) = self.sql("SELECT baselines FROM reviews WHERE review_id = ?", review_id)
        baselines = json.loads(review["baselines"])
        baselines[self.proposal(memo)] = {
            "offer": "no_chosen_match",
            "held_match": None,
            "lines": [],
            "shown": {"exact": [{"account": A.split(":"), "currency": "EUR", "entries": []}]},
            "approved": None,
            "unrelated": None,
        }
        self.sql(
            "UPDATE reviews SET baselines = ? WHERE review_id = ?",
            json.dumps(baselines),
            review_id,
        )
        return text

    def save(self, text: str, status: str, account: str | None = None, memo: str = X) -> None:
        """``decide`` over ``text`` with the row marked, and typed over with ``account``."""
        result = self.decide(marked(text, self.row(memo), status, account))
        assert result.code == 0, result.err

    def recorded(
        self,
        text: str,
        kind: str,
        entry: str | None = None,
        *,
        held: str | None = None,
        orphaned: bool = False,
        memo: str = X,
    ) -> None:
        """Record a decision that no review can show yet (#299), as ``decide`` records one:
        of ``kind``, on ``entry``, where the review showed a match of the source ``held``.
        ``orphaned``: the row's entry has gone, and the review says so."""
        contracts = importlib.import_module("autobook.contracts")
        decide = importlib.import_module("autobook.pipeline.decide")
        parser = importlib.import_module("autobook.pipeline.review_parser")
        staging = importlib.import_module("autobook.staging")
        proposal = self.proposal(memo)
        match = None if entry is None else parser.MatchChoice(None, entry, entry)
        decision = parser.Decision(proposal, kind, match=match, held_source=held)
        store = staging.open_store(self.store)
        try:
            with store.transaction():
                facts = decide.load_facts(store, text.split()[2], contracts.CoaContract(()))
                if orphaned:
                    row, listed = facts.staged[proposal], facts.listed[proposal]
                    offer = {"offer": "orphan", "orphaned_claim": row.matched_entry}
                    row = dataclasses.replace(row, orphaned=True)
                    listed = dataclasses.replace(listed, baseline=offer)
                    facts = dataclasses.replace(
                        facts,
                        staged={**facts.staged, proposal: row},
                        listed={**facts.listed, proposal: listed},
                    )
                assert decide.record(store, facts, [decision]) == []
        finally:
            store.close()

    def confirm(self, text: str, memo: str = X) -> None:
        """Confirm the row's match."""
        entry = self.row(memo)["matched_entry"]
        self.recorded(text, "confirm", entry, held="search", memo=memo)

    def split(self, text: str, *parts: tuple[str, str], memo: str = X) -> str:
        """``text`` with the row marked ``a`` and booked as a split the user writes, each
        part an amount and an account."""
        row = self.row(memo)
        (row_id,) = [i for i in shown(text) if row["proposal_id"].endswith(i)]
        units, cents = divmod(abs(row["amount"]), 100)
        whole = f"{'-' if row['amount'] < 0 else ''}{units},{cents:02d} {row['currency']}"
        lines = [(whole, row["source_account"]), *parts]
        return marked(text, row, "a", "(split)") + "".join(
            f"{row_id}.{n}  >  {amount}  {account}\n"
            for n, (amount, account) in enumerate(lines)
        )

    def close(self, account: str) -> None:
        self.entries.append(f"2026-01-05 close {account}\n")
        self.write_ledger()

    def empty_ledger(self) -> None:
        """Delete every entry a test booked."""
        self.entries.clear()
        self.write_ledger()

    # -- reading --

    def record(self, memo: str = X) -> Any:
        """``human_correction``, decoded."""
        stored = self.row(memo)["human_correction"]
        return None if stored is None else json.loads(stored)

    def count(self) -> int:
        """The corrections counted against R."""
        found = self.sql("SELECT corrections FROM rule_corrections WHERE rule_id = ?", R)
        return found[0]["corrections"] if found else 0

    def proposal_of(self, memo: str = X) -> tuple[Any, ...]:
        row = self.row(memo)
        return (row["disposition"], row["queue_reason"], row["proposed_account"])

    def decision_of(self, memo: str = X) -> tuple[Any, ...]:
        row = self.row(memo)
        return (row["status"], row["approved_account"])

    def shown_as(self, text: str, memo: str = X) -> tuple[str, str]:
        """The row's status and account column in the review ``text``."""
        proposal = self.proposal(memo)
        (found,) = [at for row_id, at in shown(text).items() if proposal.endswith(row_id)]
        return found

    def comments(self, text: str, memo: str = X) -> list[str]:
        """The comment lines above the row line."""
        proposal, notes = self.proposal(memo), []
        for line in text.splitlines():
            if line.startswith("#   "):
                notes.append(line[4:])
            elif not line.startswith("#"):
                if proposal.endswith(line.split()[0]):
                    return notes
                notes = []
        raise AssertionError("the row is not in the review file")

    def indexed(self) -> list[str]:
        """The destinations of the rows the kNN index learns as corrected."""
        decide = importlib.import_module("autobook.pipeline.decide")
        normaliser = importlib.import_module("autobook.pipeline.normaliser")
        staging = importlib.import_module("autobook.staging")
        store = staging.open_store(self.store)
        try:
            found = decide.corrected_rows(store, normaliser.load())
        finally:
            store.close()
        return [":".join(row.destination_account) for row in found]

    def of_the_rule(self) -> list[Any]:
        """:meth:`Store.rule_corrected` of R."""
        staging = importlib.import_module("autobook.staging")
        store = staging.open_store(self.store)
        try:
            return list(store.rule_corrected(R))
        finally:
            store.close()

    def against_the_rule(self) -> tuple[Any, ...]:
        """The rows a stale R is measured by, as ``rule_staleness.corrected`` lists them."""
        staleness = importlib.import_module("autobook.pipeline.rule_staleness")
        normaliser = importlib.import_module("autobook.pipeline.normaliser")
        listed = staleness.corrected(
            self.of_the_rule(), ("Expenses", "Food"), normaliser.load()
        )
        return tuple(listed)


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Books:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return Books(tmp_path, capsys)


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The command leaves descriptor 1 on standard error; put it back after each test."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


def saved_as(account: str) -> list[str]:
    """An account as ``human_correction`` holds it."""
    return account.split(":")


# --- 1 to 3: proposed again, approved, counted once --------------------------------------


def test_a_kept_edit_is_proposed_again_and_approved_unchanged(world: Books) -> None:
    world.start()
    assert world.proposal_of() == ("create", None, FOOD)
    old = world.review()
    world.keep(B, text=old)
    kept = world.row(X)
    assert world.count() == 1

    world.again()

    row = world.row(X)
    assert (row["status"], *world.proposal_of()) == ("pending", "create", None, B)
    assert row["revision"] > kept["revision"]
    for column in ("method", "rule_id", "human_correction"):
        assert row[column] == kept[column], column
    assert (row["method"], row["rule_id"]) == ("rule", R)
    text = world.review()
    assert world.shown_as(text) == ("?", B)
    assert world.comments(text) == []

    # The review written before the run is of the older proposal.
    before = world.snapshot()["proposals"]
    stale = world.decide(marked(old, world.row(X), "a"))
    assert stale.code == 3, stale.err
    assert world.snapshot()["proposals"] == before

    world.save(text, "a")
    assert world.decision_of() == ("approved", B)
    assert world.count() == 1
    record = world.record()
    assert (record["proposed"], record["saved"]) == (saved_as(FOOD), saved_as(B))
    assert len(world.of_the_rule()) == 1
    assert world.indexed() == [B]


# --- 4: stable ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rules",
    [None, RULES.replace(FOOD, FEES), ""],
    ids=["nothing changed", "R has another target", "R is removed"],
)
def test_a_kept_edit_stays_whatever_the_rules_say(world: Books, rules: str | None) -> None:
    world.proposed_with(B)
    assert world.proposal_of() == ("create", None, B)
    before, count = world.unchanged(), world.count()
    if rules is not None:
        world.rules(rules)

    world.again()

    assert world.unchanged() == before
    assert world.count() == count == 1


@pytest.mark.parametrize(
    "record", ['{"matched_entry":"AB-0"}', "[]", "{"], ids=["a rebind's", "a list", "cut off"]
)
def test_a_record_that_saves_nothing_is_left_as_it_is(world: Books, record: str) -> None:
    """GROCER TWO has no edit, so it is classified, beside X that has one."""
    world.start(("GROCER TWO", -700, 10))
    world.keep(B)
    world.set("GROCER TWO", human_correction=record)

    world.again()

    assert world.proposal_of() == ("create", None, B)
    assert world.proposal_of("GROCER TWO") == ("create", None, FOOD)
    assert world.row("GROCER TWO")["human_correction"] == record


def test_only_what_an_edit_needs_is_taken_out_of_a_record(world: Books) -> None:
    """GROCER TWO has the record of a rebind and of an edit that is over."""
    world.start(("GROCER TWO", -700, 10))
    record = {"matched_entry": "AB-0", "proposed": saved_as(FEES), "kept_edit": None}
    world.set("GROCER TWO", human_correction=json.dumps(record))

    world.again()

    assert world.record("GROCER TWO") == {"matched_entry": "AB-0"}
    assert world.proposal_of("GROCER TWO") == ("create", None, FOOD)


# --- 5: transfers ------------------------------------------------------------------------


def test_the_typed_transfer_is_booked_once(world: Books) -> None:
    world.rules(RULES + rule("savings-in", "SAVINGS", FOOD))
    world.start()
    world.keep(B)

    world.proposed(world.lines(B, ("SAVINGS IN", 1000, 10)))

    assert world.proposal_of() == ("create", None, B)
    assert world.reservations() == [(B, 1000, world.proposal(X))]
    world.assert_queued("SAVINGS IN", "pending transfer")


def test_the_typed_account_is_screened(world: Books) -> None:
    world.start()
    world.proposed(world.lines(B, ("B SIDE", 900, 10)))
    booked = world.proposal("B SIDE")
    world.sql("UPDATE proposals SET status = 'applied' WHERE proposal_id = ?", booked)
    world.book(10, (A, -900), (B, 900), autobook_id=booked)
    world.keep(B)

    world.again()

    assert world.proposal_of() == ("queue", "transfer amounts disagree", B)


def test_a_typed_account_of_two_currencies_is_queued_never_out_of_scope(
    world: Books,
) -> None:
    world.configure(currencies={M: ("EUR",)})
    world.start()
    world.keep(M)
    world.configure(currencies={M: ("EUR", "GBP")})

    world.again()

    # R is a deciding rule, but it did not name M: the gate queues, as for a guess.
    assert world.proposal_of() == ("queue", "possible FX leg", M)
    row = world.row(X)
    assert (row["method"], row["rule_id"]) == ("rule", R)
    assert world.reservations() == []
    assert any(note.startswith("FX gate:") for note in world.comments(world.review()))


def test_a_typed_account_of_unknown_currency_is_accepted_once_shown(world: Books) -> None:
    """M is no source here, and its ``open`` names several currencies. ``decide`` keeps the
    edit, for the review did not show the gate's result. The next one does, and ``a``
    approves what it shows."""
    world.configure(A, B)
    world.start()
    world.save(world.review(), "a", M)
    assert world.decision_of() == ("pending", None)

    world.again()

    assert world.proposal_of() == ("queue", "destination currency unknown", M)
    world.save(world.review(), "a")
    assert world.decision_of() == ("approved", M)
    assert world.count() == 1


# --- 6: an entry that fits X in A --------------------------------------------------------


def test_an_entry_that_moves_the_typed_account_is_the_match(world: Books) -> None:
    world.start()
    world.keep(B)
    record = world.record()
    world.book(10, (A, -1000), (B, 1000), narration="moved")

    world.again()

    world.assert_matched(X, world.content_hash("moved"))
    assert world.record() == record

    world.empty_ledger()
    world.again()
    world.assert_create(X, B)
    # The known limit: the match cleared the rule from the row, and it does not come back.
    # What suspends the rule stays, its count.
    row = world.row(X)
    assert (row["method"], row["rule_id"]) == (None, None)
    assert world.count() == 1


@pytest.mark.parametrize("matched", [False, True], ids=["not matched before", "matched before"])
@pytest.mark.parametrize("approved_at_once", [False, True], ids=["kept", "approved at once"])
def test_an_entry_that_does_not_move_the_typed_account_is_not_taken(
    world: Books, matched: bool, approved_at_once: bool
) -> None:
    other = ("OTHER LINE", -1000, 11)
    if matched:
        world.book(10, (A, -1000), (FEES, 1000), narration="booked")
        world.start(other)
        world.assert_matched(X, world.content_hash("booked"))
        world.keep(B)
    else:
        world.start(other)
        world.keep(B)
        world.book(10, (A, -1000), (FEES, 1000), narration="booked")

    world.again()

    assert world.proposal_of() == ("queue", ELSEWHERE, B)
    row = world.row(X)
    assert (row["matched_entry"], row["match_source"], row["match_held"]) == (None, None, None)
    assert world.reservations() == []
    world.assert_matched("OTHER LINE", world.content_hash("booked"))
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before

    # From there, the expense account of the entry is typed over B.
    if approved_at_once:  # the known limit: a second booking, as on the base
        world.save(world.review(), "a", FEES)
        assert world.decision_of() == ("approved", FEES)
    else:
        world.keep(FEES)
        world.again()
        world.assert_matched(X, world.content_hash("booked"))


@pytest.mark.parametrize("day", [9, 11], ids=["earlier line", "later line"])
def test_the_entry_is_told_of_whichever_line_comes_first(world: Books, day: int) -> None:
    world.start(("OTHER LINE", -1000, day))
    world.keep(B)
    world.book(10, (A, -1000), (FEES, 1000), narration="booked")

    world.again()

    assert world.proposal_of() == ("queue", ELSEWHERE, B)
    assert world.reservations() == []
    world.assert_matched("OTHER LINE", world.content_hash("booked"))
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before

    # Once the user says whose entry it is, there is nothing to tell of any more.
    world.confirm(world.review(), "OTHER LINE")
    world.again()
    assert world.proposal_of() == ("create", None, B)


@pytest.mark.parametrize(
    ("first", "second", "proposal"),
    [
        (FEES, FUN, ("queue", "ambiguous match", B)),
        (B, FEES, ("queue", f"{ELSEWHERE}; {TAKEN}", B)),
        (FEES, B, ("queue", f"{ELSEWHERE}; {TAKEN}", B)),
        (B, B, ("queue", TAKEN, B)),
    ],
    ids=["neither moves B", "the first does", "the second does", "both do"],
)
def test_two_entries_that_earlier_lines_take(
    world: Books, first: str, second: str, proposal: tuple[str, str | None, str]
) -> None:
    """The window of X, on the 10th, holds both entries; each other line is the first that
    fits one of them. X is told of an entry that does not move B, for nobody has confirmed
    whose it is. One that does is left to the line that has it, and X is told that too."""
    world.start(("FIRST LINE", -1000, 3), ("SECOND LINE", -1000, 4))
    world.keep(B)
    world.book(8, (A, -1000), (first, 1000), narration="one")
    world.book(9, (A, -1000), (second, 1000), narration="two")

    world.again()

    world.assert_matched("FIRST LINE", world.content_hash("one"))
    world.assert_matched("SECOND LINE", world.content_hash("two"))
    assert world.proposal_of() == proposal


def test_a_transfer_beside_two_that_are_booked_is_paired(world: Books) -> None:
    """The ledger holds two transfers of the amount, and both sides of each have their line.
    That of X is a third one: its other side waits for it, whatever its own rule says. X is
    told of the two, and is paired as if it were not."""
    world.rules(RULES + rule("savings-in", "SAVINGS", FOOD))
    world.start(("FIRST LINE", -1000, 3), ("SECOND LINE", -1000, 8))
    world.keep(B)
    world.book(6, (A, -1000), (B, 1000), narration="one")
    world.book(9, (A, -1000), (B, 1000), narration="two")

    world.proposed(
        world.lines(
            B, ("FIRST SIDE", 1000, 3), ("SECOND SIDE", 1000, 8), ("SAVINGS IN", 1000, 10)
        )
    )

    for which, entry in (("FIRST", "one"), ("SECOND", "two")):
        world.assert_matched(f"{which} LINE", world.content_hash(entry))
        world.assert_matched(f"{which} SIDE", world.content_hash(entry))
    assert world.proposal_of() == ("queue", TAKEN, B)
    assert world.reservations() == [(B, 1000, world.proposal(X))]
    world.assert_queued("SAVINGS IN", "pending transfer")


def test_many_edits_of_one_amount_are_searched_a_fixed_number_of_times(
    world: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each fits the one entry and leaves it to the next, which must not have all that
    follow searched again."""
    memos = [f"GROCER {number}" for number in range(12)]
    world.proposed(world.lines(A, *((memo, -1000, 10) for memo in memos)))
    text = world.review()
    for memo in memos:
        text = marked(text, world.row(memo), "a", B)
    world.unbookable_source(text)
    world.book(10, (A, -1000), (FEES, 1000))
    correlator = importlib.import_module("autobook.pipeline.correlator")
    search, searched = correlator.match_existing, []

    def counted(lines: Iterable[Any], *facts: Any) -> Any:
        some = list(lines)
        searched.extend(some)
        return search(some, *facts)

    monkeypatch.setattr(correlator, "match_existing", counted)
    world.again()

    assert {world.proposal_of(memo) for memo in memos} == {("queue", ELSEWHERE, B)}
    assert len(searched) <= 2 * len(memos)


# An entry of X's amount in A that moves an expense account; the same, M, whose currency is
# unknown where it is no source; and the same in a second currency.
FEES_ENTRY = f"  {A}  -10.00 EUR\n  {FEES}  10.00 EUR\n"
POUND_ENTRY = f"  {A}  -10.00 EUR\n  {M}  10.00 EUR\n"
ABROAD_ENTRY = f"  {A}  -10.00 EUR @@ 8.00 GBP\n  {FEES}  8.00 GBP\n"


@pytest.mark.parametrize("day", [None, 9, 11], ids=["alone", "earlier line", "later line"])
@pytest.mark.parametrize(
    ("typed", "entry", "reason"),
    [
        (M, FEES_ENTRY, f"destination currency unknown; {ELSEWHERE}"),
        (B, POUND_ENTRY, ELSEWHERE),
        (B, ABROAD_ENTRY, ELSEWHERE),
    ],
    ids=["typed account held", "account of the entry held", "entry in two currencies"],
)
def test_an_entry_the_gate_holds_does_not_bar_the_typed_account(
    world: Books, typed: str, entry: str, reason: str, day: int | None
) -> None:
    world.configure(A, B)
    world.start(*([] if day is None else [("OTHER LINE", -1000, day)]))
    (world.keep_unknown if typed == M else world.keep)(typed)
    world.entries.append(f'2026-01-10 * "booked"\n{entry}')
    world.write_ledger()

    world.again()

    assert world.proposal_of() == ("queue", reason, typed)
    assert world.row(X)["match_held"] is None
    world.save(world.review(), "a")
    assert world.decision_of() == ("approved", typed)


def test_an_entry_that_moves_the_typed_account_and_is_held_has_to_be_confirmed(
    world: Books,
) -> None:
    """A guard, with the base's gate: the entry is likely the booking the user asked for."""
    world.configure(A, B)
    world.start()
    world.keep_unknown(M)
    world.book(10, (A, -1000), (M, 1000))

    world.again()

    assert world.proposal_of() == ("queue", "destination currency unknown", M)
    assert world.row(X)["match_held"] == 1
    refused = world.decide(marked(world.review(), world.row(X), "a"))
    assert refused.code == 5
    assert world.decision_of() == ("pending", None)


def test_an_entry_that_moves_the_typed_account_by_nothing_does_not_move_it(
    world: Books,
) -> None:
    world.start()
    world.keep(B)
    world.book(10, (A, -1000), (B, 300), (B, -300), (FEES, 1000))

    world.again()

    assert world.proposal_of() == ("queue", ELSEWHERE, B)


def test_two_entries_that_fit_leave_the_typed_account_proposed(world: Books) -> None:
    world.start()
    world.keep(B)
    world.book(10, (A, -1000), (FEES, 1000))
    world.book(11, (A, -1000), (FUN, 1000))

    world.again()

    assert world.proposal_of() == ("queue", "ambiguous match", B)


def test_a_reason_of_the_search_itself_stands(world: Books) -> None:
    """It tells of the entry too, and of what is wrong with it."""
    copied = "AB-" + "0" * 26
    world.start()
    world.keep(B)
    world.book(10, (A, -1000), (FEES, 1000), autobook_id=copied)
    world.book(25, (A, -500), (FEES, 500), autobook_id=copied)

    world.again()

    assert world.proposal_of() == ("queue", DUPLICATED, B)
    assert world.row(X)["match_held"] is None


@pytest.mark.parametrize("claimed", ["by its ID", "by its hash", None])
def test_what_is_wrong_with_the_entry_that_fits_tells_of_it(
    world: Books, claimed: str | None
) -> None:
    """A row of B claims the entry, and nobody has verified that: the row wrote it, or was
    matched to it before the entry had an ID. Or the entry names a price in a currency that
    no source has, so it may be a security's. The row of B was skipped there: it returns,
    is queued for the same entry, and so the counterpart of X cannot be booked."""
    side, moved = "FROMCHECK ONE", ((A, -1000), (B, 1000))
    world.start()
    world.proposed(world.lines(B, (side, 1000, 10)))
    world.keep(B)
    if claimed == "by its ID":
        world.book(10, *moved, autobook_id=world.applied(side))
        world.set(side, status="unverified")
    elif claimed == "by its hash":
        entry = world.book(10, *moved, narration="moved")
        world.set(side, status="unverified", disposition="match_existing")
        world.set(side, matched_entry=world.content_hash("moved"), match_source="search")
        world.amend(entry, 10, *moved, narration="moved", autobook_id="AB-" + "0" * 26)
    else:
        world.set(side, status="skipped")
        priced = f"  {A}  -10.00 EUR @ 1.10 CHF\n  {B}  10.00 EUR @ 1.10 CHF\n"
        world.entries.append(f'2026-01-10 * "priced"\n{priced}')
        world.write_ledger()

    world.again()

    wrong = UNVERIFIED if claimed else f"the entry is trade evidence; {NOT_BOOKABLE}"
    assert world.proposal_of() == ("queue", wrong, B)


GIVES_UP = "OTHER LINE"


@pytest.mark.parametrize("why", ["its own edit", "the gate"])
@pytest.mark.parametrize("later", [False, True], ids=["alone", "a later line takes the other"])
def test_an_entry_an_earlier_line_gives_up_counts_for_the_row(
    world: Books, why: str, later: bool
) -> None:
    """OTHER LINE is the first that fits the entry that moves B, but it is refused: it has an
    edit to another account, or the gate holds what its rule proposes. The entry is free
    again, so X must not be told only of the one that does not move B."""
    world.rules(RULES + rule("held", GIVES_UP, M))
    world.configure(A, B)
    world.start((GIVES_UP, -1000, 3), *([("LATER LINE", -1000, 12)] if later else []))
    world.keep(B)
    if why == "its own edit":
        world.keep(FUN, GIVES_UP)
    world.book(6, (A, -1000), (B, 1000), narration="moved")
    world.book(10, (A, -1000), (FEES, 1000), narration="fees")

    world.again()

    assert world.proposal_of() == ("queue", "ambiguous match", B)
    if why == "its own edit":
        assert world.proposal_of(GIVES_UP) == ("queue", ELSEWHERE, FUN)
    else:
        assert world.row(GIVES_UP)["match_held"] == 1
    if later:
        world.assert_matched("LATER LINE", world.content_hash("fees"))
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before


def test_an_entry_that_one_edit_gives_up_is_the_match_of_another(world: Books) -> None:
    """GROCER TWO is the first that fits the entry, and no line of the amount is without an
    edit."""
    world.start(("GROCER TWO", -1000, 8))
    world.keep(B, "GROCER TWO")
    world.keep(FEES)
    world.book(10, (A, -1000), (FEES, 1000), narration="booked")

    world.again()

    assert world.proposal_of("GROCER TWO") == ("queue", ELSEWHERE, B)
    world.assert_matched(X, world.content_hash("booked"))


def test_an_entry_the_row_gives_up_counts_for_a_later_line_the_gate_holds(
    world: Books,
) -> None:
    """Two entries fit HELD LINE once X does not take the first, so no one entry has to be
    confirmed for it."""
    world.rules(RULES + rule("held", "HELD LINE", M))
    world.configure(A, B)
    world.start(("HELD LINE", -1000, 15))
    world.keep(B)
    world.book(12, (A, -1000), (FEES, 1000))
    world.book(18, (A, -1000), (FUN, 1000))

    world.again()

    assert world.proposal_of() == ("queue", ELSEWHERE, B)
    world.assert_queued("HELD LINE", "destination currency unknown; ambiguous match")
    assert world.row("HELD LINE")["match_held"] is None


def test_an_edit_changes_nothing_for_two_lines_the_gate_holds(world: Books) -> None:
    """Both fit the entries too, and are searched together, as they are without an edit."""
    world.rules(RULES + rule("held", "HELD LINE", M))
    world.configure(A, B)
    world.start(("HELD LINE ONE", -1000, 3), ("HELD LINE TWO", -1000, 6))
    world.book(4, (A, -1000), (FEES, 1000))
    world.book(9, (A, -1000), (FUN, 1000))
    world.again()
    before = [world.row(memo) for memo in ("HELD LINE ONE", "HELD LINE TWO")]
    assert [row["match_held"] for row in before] == [1, 1]

    world.keep(B)
    world.again()

    assert world.proposal_of() == ("queue", ELSEWHERE, B)
    assert [world.row(memo) for memo in ("HELD LINE ONE", "HELD LINE TWO")] == before


# --- 7: how the edit ends or changes -----------------------------------------------------


def test_the_proposed_account_typed_back_ends_the_edit(world: Books) -> None:
    world.proposed_with(B)
    world.save(world.searched(world.review()), "a", FOOD)

    assert world.decision_of() == ("pending", None)
    assert "saved" not in world.record()
    # B is still proposed until the next `propose`, and no rule is named for it.
    text = world.review()
    assert world.shown_as(text) == ("?", B)
    assert world.comments(text) == []
    world.rules(RULES.replace(FOOD, FEES))
    world.again()
    assert world.proposal_of() == ("create", None, FEES)
    assert world.record() is None
    assert world.count() == 1


def approved_as_first_proposed(world: Books) -> str:
    """X proposed with B, then Expenses:Food typed back and approved at once; the
    review, which shows B."""
    world.proposed_with(B)
    text = world.review()
    world.save(text, "a", FOOD)
    assert world.decision_of() == ("approved", FOOD)
    assert "saved" not in world.record()
    return text


def test_the_proposed_account_approved_is_no_correction(world: Books) -> None:
    approved_as_first_proposed(world)

    assert world.indexed() == []
    staleness = importlib.import_module("autobook.pipeline.rule_staleness")
    normaliser = importlib.import_module("autobook.pipeline.normaliser")
    rows = world.of_the_rule()
    assert staleness.corrected(rows, ("Expenses", "Fees"), normaliser.load()) == ()
    assert world.count() == 1


def test_no_rule_is_named_for_what_the_user_typed_before(world: Books) -> None:
    """The edit to B is proposed, another one is kept over it, and that one is taken back
    before any ``propose``: what the row still shows is B, which no rule proposed."""
    world.proposed_with(B)
    text = world.review()
    world.keep(FUN, text=text)

    world.save(world.searched(text), "a", FOOD)

    assert world.decision_of() == ("pending", None)
    text = world.review()
    assert world.shown_as(text) == ("?", B)
    assert world.comments(text) == []


def test_the_rule_is_named_for_what_it_proposed(world: Books) -> None:
    """No ``propose`` has run since B was typed over R's account, so the row still shows that
    one. The user goes back to it, and the row cannot be booked yet."""
    world.start()
    world.keep(B)

    world.unbookable_source(marked(world.review(), world.row(X), "a"))

    assert world.decision_of() == ("pending", None)
    assert "saved" not in world.record()
    text = world.review()
    assert world.shown_as(text) == ("?", FOOD)
    assert world.comments(text) == [f"rule {R}"]


def test_the_same_review_saved_with_a_question_mark_brings_the_edit_back(
    world: Books,
) -> None:
    text = approved_as_first_proposed(world)

    world.save(text, "?")

    assert world.decision_of() == ("pending", None)
    assert world.record() == {"proposed": saved_as(FOOD), "saved": saved_as(B)}
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before


@pytest.mark.parametrize(
    ("typed", "approved", "count"), [(None, B, 1), (FUN, FUN, 2)], ids=["B", "C"]
)
def test_the_same_review_saved_with_an_approval_records_it(
    world: Books, typed: str | None, approved: str, count: int
) -> None:
    text = approved_as_first_proposed(world)

    world.save(text, "a", typed)

    assert world.decision_of() == ("approved", approved)
    record = world.record()
    assert (record["proposed"], record["saved"]) == (saved_as(FOOD), saved_as(approved))
    assert world.indexed() == [approved]
    assert world.count() == count


def test_another_account_typed_over_is_the_edit_from_then_on(world: Books) -> None:
    world.proposed_with(B)

    world.keep(FUN)

    assert world.record() == {"proposed": saved_as(FOOD), "saved": saved_as(FUN)}
    world.again()
    assert world.proposal_of() == ("create", None, FUN)
    assert world.count() == 2


@pytest.mark.parametrize(
    ("typed", "count"), [(None, 1), (FUN, 2)], ids=["B approved", "C approved"]
)
def test_an_approval_withdrawn_brings_the_edit_back(
    world: Books, typed: str | None, count: int
) -> None:
    world.proposed_with(B)
    text = world.review()
    world.save(text, "a", typed)
    assert world.decision_of() == ("approved", typed or B)

    world.save(text, "?")

    assert world.decision_of() == ("pending", None)
    assert world.record() == {"proposed": saved_as(FOOD), "saved": saved_as(B)}
    assert world.count() == count
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before


ANOTHER = "f" * 64  # an entry that a match or a rebind takes, whatever the ledger holds

# `s` and `x`, and the status each leaves.
SET_ASIDE = pytest.mark.parametrize(
    ("mark", "status"), [("s", "skipped"), ("x", "rejected")], ids=["skipped", "rejected"]
)


@SET_ASIDE
def test_a_row_set_aside_keeps_the_edit(world: Books, mark: str, status: str) -> None:
    world.proposed_with(B)

    world.save(world.review(), mark)

    assert world.decision_of() == (status, None)
    assert world.record() == {
        "proposed": saved_as(FOOD),
        "saved": saved_as(B),
        "kept_edit": saved_as(B),
    }
    assert world.count() == 1


@SET_ASIDE
def test_a_row_set_aside_before_it_is_proposed_again_keeps_the_edit(
    world: Books, mark: str, status: str
) -> None:
    """The review still shows what R proposed, and the user leaves it as it is: that takes
    back no edit, and the same edit typed again is no second correction."""
    world.start()
    world.keep(B)
    text = world.review()
    assert world.shown_as(text) == ("?", FOOD)

    world.save(text, mark)

    assert world.decision_of() == (status, None)
    assert world.record()["proposed"] == saved_as(FOOD)
    assert world.record()["saved"] == saved_as(B)

    world.keep(B, text=text)
    assert world.count() == 1
    world.again()
    assert world.proposal_of() == ("create", None, B)


@SET_ASIDE
def test_a_correction_saved_again_with_another_mark_counts_once(
    world: Books, mark: str, status: str
) -> None:
    world.proposed_with(B)
    text = world.review()
    world.save(text, "a", FUN)

    world.save(text, mark, FUN)

    assert world.decision_of() == (status, None)
    assert world.record() == {
        "proposed": saved_as(FOOD),
        "saved": saved_as(FUN),
        "kept_edit": saved_as(B),
    }
    assert world.count() == 2


@SET_ASIDE
def test_the_proposed_account_typed_back_on_a_row_set_aside_is_no_edit(
    world: Books, mark: str, status: str
) -> None:
    world.proposed_with(B)

    world.save(world.review(), mark, FOOD)

    assert world.decision_of() == (status, None)
    assert world.record() == {"proposed": saved_as(FOOD), "kept_edit": saved_as(B)}
    assert world.count() == 1


@pytest.mark.parametrize("kept", [False, True], ids=["approved", "kept"])
@SET_ASIDE
def test_an_edit_typed_back_does_not_return_with_a_row_set_aside(
    world: Books, mark: str, status: str, kept: bool
) -> None:
    """Expenses:Food is typed back over B, and approved or kept as an edit; then the row is
    marked, with B left as shown, before any ``propose``."""
    world.proposed_with(B)
    text = world.review()
    world.save(world.searched(text) if kept else text, "a", FOOD)
    assert world.decision_of() == (("pending", None) if kept else ("approved", FOOD))

    world.save(text, mark)

    assert world.decision_of() == (status, None)
    record = world.record()
    assert record["proposed"] == saved_as(FOOD)
    assert "saved" not in record
    assert world.against_the_rule() == ()
    assert world.count() == 1

    world.save(text, "?")
    assert world.decision_of() == (status, None)
    assert world.record() == record


def test_an_edit_typed_back_on_a_matched_row_is_over(world: Books) -> None:
    """R leads to B here. The match stays on the row, but nobody has confirmed it."""
    world.rules(RULES.replace(FOOD, B))
    world.start()
    world.keep(FOOD)
    world.book(10, (A, -1000), (FOOD, 1000))
    world.again()
    text = world.searched(world.review())
    world.save(text, "a", B)
    assert world.decision_of() == ("pending", None)
    assert world.row(X)["matched_entry"] is not None
    assert "saved" not in world.record()

    world.save(text, "s")

    assert world.decision_of() == ("skipped", None)
    assert "saved" not in world.record()
    assert world.count() == 1


@pytest.mark.parametrize("then", ["?", "s", "x"])
@pytest.mark.parametrize(
    ("typed", "saved"), [(None, saved_as(B)), (FUN, None)], ids=["B as shown", "C typed over"]
)
def test_an_approval_after_the_edit_was_typed_back_is_taken_back(
    world: Books, typed: str | None, saved: list[str] | None, then: str
) -> None:
    """The edit to B is over. Approved as it is still shown, B is the user's word again, and
    stays the edit. Of another account that was typed over and is taken back nothing stays,
    and nor does B return: the row is classified afresh."""
    text = approved_as_first_proposed(world)
    world.save(text, "a", typed)

    world.save(text, then)

    assert world.record()["proposed"] == saved_as(FOOD)
    assert world.record().get("saved") == saved
    if then == "?":
        assert world.decision_of() == ("pending", None)
        assert world.comments(world.review()) == []
        world.again()
        assert world.proposal_of() == ("create", None, B if saved else FOOD)


def test_a_match_chosen_after_the_edit_was_typed_back_does_not_bring_it_back(
    world: Books,
) -> None:
    """A match leaves no ``saved`` either, like the account typed back, and there ``s`` keeps
    an edit that is not over."""
    text = approved_as_first_proposed(world)
    world.recorded(text, "match", ANOTHER)
    assert world.row(X)["match_source"] == "chosen"

    world.save(text, "s")

    assert world.decision_of() == ("skipped", None)
    assert "saved" not in world.record()


def test_a_trade_rule_ends_the_edit(world: Books) -> None:
    world.proposed_with(B)
    world.rules(RULES + trade("broker", A).replace("SECURITIES", "GROCER"))

    world.again()

    disposition, reason, account = world.proposal_of()
    assert (disposition, account) == ("queue", None)
    assert reason.startswith("no-clearing-account")
    assert world.record() is None

    # The known limit: the edit is gone for good, also where that rule was too broad.
    world.rules(RULES)
    world.again()
    assert world.proposal_of() == ("create", None, FOOD)
    assert world.record() is None
    assert world.count() == 1


# --- 8: an account that can no longer be booked ------------------------------------------


def test_a_closed_account_queues_the_row_and_stays_shown(world: Books) -> None:
    world.start()
    world.keep(B)
    world.close(B)

    world.again()

    assert world.proposal_of() == ("queue", "account-not-open", B)
    assert world.shown_as(world.review()) == ("?", B)

    world.empty_ledger()
    world.again()
    assert world.proposal_of() == ("create", None, B)


def test_a_closed_account_is_not_one_the_gate_holds_as_well(world: Books) -> None:
    """M's currency is unknown too, but the user cannot accept that of a closed account."""
    world.configure(A, B)
    world.start()
    world.keep_unknown(M)
    world.close(M)

    world.again()

    assert world.proposal_of() == ("queue", "account-not-open", M)
    assert world.comments(world.review()) == ["queued: account-not-open"]


def test_an_expense_account_of_another_currency_queues_the_row(world: Books) -> None:
    """The gate holds only accounts of the user's own, so the engine's code has to tell."""
    world.start()
    world.keep(FUN)
    opened = world.ledger.read_text(encoding="utf-8")
    assert f"open {FUN}\n" in opened
    opened = opened.replace(f"open {FUN}\n", f"open {FUN} GBP\n")
    world.ledger.write_text(opened, encoding="utf-8")

    world.again()

    assert world.proposal_of() == ("queue", "currency-not-allowed", FUN)
    assert world.shown_as(world.review()) == ("?", FUN)


def test_a_booking_made_before_the_account_was_closed_is_the_match(world: Books) -> None:
    """Case 6 goes before case 8: the booking exists, so nothing is created in the account
    that is closed on the line's date."""
    world.start()
    world.keep(B)
    world.book(5, (A, -1000), (B, 1000), narration="moved")
    world.close(B)

    world.again()

    world.assert_matched(X, world.content_hash("moved"))
    assert world.record()["saved"] == saved_as(B)

    world.empty_ledger()
    world.close(B)
    world.again()
    assert world.proposal_of() == ("queue", "account-not-open", B)


def test_a_closed_account_is_told_of_beside_the_entry_that_fits(world: Books) -> None:
    world.start()
    world.keep(B)
    world.book(5, (A, -1000), (FEES, 1000))
    world.close(B)

    world.again()

    assert world.proposal_of() == ("queue", f"account-not-open; {ELSEWHERE}", B)


# --- 9: a split the user wrote -----------------------------------------------------------


def split_kept(world: Books) -> tuple[tuple[tuple[str, ...], int], ...]:
    """X booked as a split with one part to B, and the edit kept; its parts."""
    world.start()
    saved = world.split(world.review(), ("4,00 EUR", B), ("6,00 EUR", FUN))
    assert QUEUED_BY_DECIDE in world.unbookable_source(saved)
    return ((tuple(saved_as(B)), 400), (tuple(saved_as(FUN)), 600))


def test_a_kept_split_is_proposed_and_approved_unchanged(world: Books) -> None:
    parts = split_kept(world)

    world.again()

    assert world.proposal_of() == ("create_split", None, None)
    assert postings(world.row(X)) == parts
    text = world.review()
    assert world.shown_as(text) == ("?", "(split)")
    assert world.comments(text) == []
    listed = [line.split()[2:] for line in text.splitlines() if " > " in line]
    assert listed == [["-10,00", "EUR", A], ["4,00", "EUR", B], ["6,00", "EUR", FUN]]

    world.save(text, "a")
    row = world.row(X)
    assert (row["status"], row["approved_account"]) == ("approved", None)
    assert row["approved_splits"] == row["proposed_splits"]
    assert world.count() == 1


def test_an_entry_has_to_move_every_account_of_a_split(world: Books) -> None:
    parts = split_kept(world)
    world.book(10, (A, -1000), (B, 1000))

    world.again()

    assert world.proposal_of() == ("queue", ELSEWHERE, None)
    assert postings(world.row(X)) == parts


@pytest.mark.parametrize(
    ("moved", "is_the_match"), [(FUN, True), (FEES, False)], ids=["the part left", "another"]
)
def test_parts_that_cancel_out_are_not_asked_of_an_entry(
    world: Books, moved: str, is_the_match: bool
) -> None:
    """An account whose parts add up to nothing is not moved by the split either."""
    world.start()
    parts = (("4,00 EUR", B), ("-4,00 EUR", B), ("10,00 EUR", FUN))
    world.unbookable_source(world.split(world.review(), *parts))
    assert world.decision_of() == ("pending", None)
    world.book(10, (A, -1000), (moved, 1000), narration="booked")

    world.again()

    if is_the_match:
        world.assert_matched(X, world.content_hash("booked"))
    else:
        assert world.proposal_of() == ("queue", ELSEWHERE, None)
        assert world.row(X)["matched_entry"] is None

    # Without the entry, every part is proposed as the user wrote it.
    world.empty_ledger()
    world.again()
    row = world.row(X)
    assert (row["disposition"], row["queue_reason"]) == ("create_split", None)
    b, fun = tuple(saved_as(B)), tuple(saved_as(FUN))
    assert postings(row) == ((b, 400), (b, -400), (fun, 1000))


def test_a_closed_part_is_told_of_beside_the_reason_of_the_gate(world: Books) -> None:
    """M is no source here, so its currency is unknown. The user can accept that as shown,
    but not the closed account, for which ``decide`` refuses the whole file."""
    world.configure(A, B)
    world.start()
    saved = world.split(world.review(), ("4,00 EUR", B), ("6,00 EUR", M))
    assert world.decide(saved).code == 0
    assert world.decision_of() == ("pending", None)
    world.close(B)

    world.again()

    reason = "destination currency unknown; account-not-open"
    assert world.proposal_of() == ("queue", reason, None)
    assert f"queued: {reason}" in world.comments(world.review())

    world.empty_ledger()
    world.again()
    assert world.proposal_of() == ("queue", "destination currency unknown", None)


def test_a_currency_the_gate_already_refuses_is_told_of_once(world: Books) -> None:
    world.configure(currencies={M: ("EUR",)})
    world.start()
    world.keep(M)
    world.configure(currencies={M: ("GBP",)})
    opened = world.ledger.read_text(encoding="utf-8")
    assert f"open {M} EUR,GBP,USD\n" in opened
    world.ledger.write_text(
        opened.replace(f"open {M} EUR,GBP,USD\n", f"open {M} GBP\n"), encoding="utf-8"
    )

    world.again()

    assert world.proposal_of() == ("queue", "possible FX leg", M)


# --- 10: nothing was proposed before -----------------------------------------------------


def test_an_account_typed_where_nothing_was_proposed(world: Books) -> None:
    memo = "UNKNOWN SHOP"
    world.start(memo=memo)
    assert world.proposal_of(memo) == ("queue", "no-match", None)
    world.keep(B, memo)

    world.again()

    assert world.proposal_of(memo) == ("create", None, B)
    assert world.record(memo) == {"proposed": None, "saved": saved_as(B)}
    text = world.review()
    assert world.shown_as(text, memo) == ("?", B)
    world.save(text, "a", memo=memo)
    assert world.decision_of(memo) == ("approved", B)
    assert world.indexed() == [B]
    assert world.sql("SELECT * FROM rule_corrections") == []


# --- 11: an edit on a matched row --------------------------------------------------------


def matched_with_an_edit(world: Books) -> None:
    """X matched to an entry that moves B, the edit to B on record."""
    world.start()
    world.keep(B)
    world.book(10, (A, -1000), (B, 1000), narration="moved")
    world.again()
    world.assert_matched(X, world.content_hash("moved"))


def b_is_proposed_once_the_entry_is_deleted(world: Books) -> None:
    assert world.record()["saved"] == saved_as(B)
    world.empty_ledger()
    world.again()
    assert world.proposal_of() == ("create", None, B)


def test_another_account_approved_and_withdrawn_leaves_the_edit(world: Books) -> None:
    matched_with_an_edit(world)
    text = world.review()
    world.save(text, "a", FUN)
    assert world.decision_of() == ("approved", FUN)

    world.save(text, "?")

    # B only: a matched row names no rule that C could correct.
    assert world.count() == 1
    b_is_proposed_once_the_entry_is_deleted(world)


def test_a_match_confirmed_and_withdrawn_leaves_the_edit(world: Books) -> None:
    matched_with_an_edit(world)
    text = world.review()
    world.confirm(text)
    assert world.decision_of() == ("approved", None)
    assert world.record() == {"proposed": saved_as(FOOD), "kept_edit": saved_as(B)}

    world.save(text, "?")

    assert world.count() == 1
    b_is_proposed_once_the_entry_is_deleted(world)


KEPT = {"proposed": saved_as(FOOD), "kept_edit": saved_as(B)}


def rebound(world: Books, *, applied: bool = False) -> tuple[str, dict[str, Any]]:
    """The match confirmed, and written if ``applied``; then its entry has gone and the row
    is bound to another. The review, and what the record keeps of the match replaced."""
    matched_with_an_edit(world)
    text = world.review()
    world.confirm(text)
    former = world.row(X)["matched_entry"]
    if applied:
        world.set(X, status="applied", applied_entry=former)
    world.recorded(text, "match", ANOTHER, orphaned=True)
    assert world.row(X)["match_source"] == "rebound"
    return text, {
        "matched_entry": former,
        "match_source": "search",
        "applied_entry": former if applied else None,
    }


def test_a_rebind_withdrawn_leaves_the_edit(world: Books) -> None:
    text, replaced = rebound(world)
    assert world.decision_of() == ("approved", None)
    assert world.record() == {**replaced, **KEPT}

    world.save(text, "?")

    assert world.decision_of() == ("pending", None)
    b_is_proposed_once_the_entry_is_deleted(world)


def test_a_repair_withdrawn_leaves_the_record_as_it_was(world: Books) -> None:
    """The row is applied again, not pending: it has no kept edit, only the record of one,
    which another repair needs as well."""
    text, replaced = rebound(world, applied=True)
    assert world.record() == {**replaced, **KEPT}

    for _ in range(2):
        world.recorded(text, "keep", held="rebound")
        row = world.row(X)
        assert (row["status"], row["applied_entry"]) == ("applied", replaced["applied_entry"])
        assert world.record() == KEPT

        world.recorded(text, "match", ANOTHER, orphaned=True)
        assert world.record() == {**replaced, **KEPT}


def test_a_rebound_row_rejected_keeps_both_records(world: Books) -> None:
    text, replaced = rebound(world)

    world.save(text, "x")

    assert world.decision_of() == ("rejected", None)
    assert world.record() == {**replaced, **KEPT, "saved": saved_as(B)}
    assert world.count() == 1


def test_a_rebound_row_rejected_and_then_skipped_keeps_the_edit(world: Books) -> None:
    """As for any row, ``s`` drops the record of the match that the rebind replaced."""
    text, _ = rebound(world)
    world.save(text, "x")

    world.save(text, "s")

    assert world.decision_of() == ("skipped", None)
    assert world.record() == {**KEPT, "saved": saved_as(B)}
    assert world.count() == 1


def test_a_skip_of_the_matched_row_leaves_the_edit(world: Books) -> None:
    matched_with_an_edit(world)

    world.save(world.review(), "s")

    assert world.decision_of() == ("skipped", None)
    assert world.record()["saved"] == saved_as(B)


# --- a source account that is not configured ---------------------------------------------


def test_an_unconfigured_source_proposes_the_edit_and_not_one_taken_back(
    world: Books,
) -> None:
    world.proposed_with(B)
    world.configure(B, M)

    world.again()

    assert world.proposal_of() == ("queue", "the source account is not configured", B)

    world.save(world.searched(world.review()), "a", FOOD)
    world.again()
    assert world.proposal_of() == ("queue", "the source account is not configured", FOOD)
    assert world.record() is None


@pytest.mark.parametrize(
    "entry",
    [FEES_ENTRY, POUND_ENTRY, ABROAD_ENTRY],
    ids=["an expense", "account held by the gate", "in two currencies"],
)
def test_an_unconfigured_source_tells_of_the_entry_beside_its_own_reason(
    world: Books, entry: str
) -> None:
    """``a`` is accepted beside the entry, so the reason has to tell of it."""
    world.configure(A, B)
    world.start()
    world.keep(B)
    world.configure(B)
    world.entries.append(f'2026-01-10 * "booked"\n{entry}')
    world.write_ledger()

    world.again()

    reason = f"the source account is not configured; {ELSEWHERE}"
    assert world.proposal_of() == ("queue", reason, B)
    assert world.row(X)["match_held"] is None
    text = world.review()
    assert world.comments(text) == [f"queued: {reason}"]
    world.save(text, "a")
    assert world.decision_of() == ("approved", B)


def test_an_unconfigured_source_still_bars_a_create_beside_the_typed_booking(
    world: Books,
) -> None:
    """A guard, with the base's gate: the entry moves the typed account, and is held."""
    world.configure(A, B)
    world.start()
    world.keep_unknown(M)
    world.configure(B)
    world.book(10, (A, -1000), (M, 1000))

    world.again()

    assert world.proposal_of() == ("queue", "the source account is not configured", M)
    assert world.row(X)["match_held"] == 1
    refused = world.decide(marked(world.review(), world.row(X), "a"))
    assert refused.code == 5
    assert world.decision_of() == ("pending", None)


# --- 12: the disclosure rule -------------------------------------------------------------

# What is known of a transfer that ``a`` on X would book a second time, and its text. It is
# told under every cover.
TRANSFERS: dict[str, str | None] = {
    "no transfer": None,
    "an approved row of B leads to A": PENDING,
    "a line of B is approved to an expense": PENDING,
    "a pending row of B leads to A": PENDING,
    "two pending rows of B lead to A": AMBIGUOUS_TRANSFER,
    "the other side is booked at another amount": DISAGREE,
}


class Cover(NamedTuple):
    """Something else that X is told, with its text. The base keeps X out of the pairing and
    of the screen for it. ``entries``: what each entry that fits X moves besides A.
    ``split``: X is booked with 6.00 to B and 4.00 to M, which the gate holds."""

    text: str | None
    entries: tuple[str, ...] = ()
    configured: bool = True
    split: bool = False


COVERS = {
    "nothing": Cover(None),
    "one entry": Cover(ELSEWHERE, (FEES,)),
    "two entries": Cover(AMBIGUOUS, (FEES, FUN)),
    "A not configured": Cover(NOT_CONFIGURED, configured=False),
    "A not configured, one entry": Cover(
        f"{NOT_CONFIGURED}; {ELSEWHERE}", (FEES,), configured=False
    ),
    "A not configured, two entries": Cover(
        f"{NOT_CONFIGURED}; {AMBIGUOUS}", (FEES, FUN), configured=False
    ),
    "A not configured, the entry typed": Cover(
        f"{NOT_CONFIGURED}; {MOVES}", (B,), configured=False
    ),
    "the gate": Cover(UNKNOWN, split=True),
    "the gate, one entry": Cover(f"{UNKNOWN}; {ELSEWHERE}", (FEES,), split=True),
}

# The entry typed is matched to a pending row of B, which leaves another transfer to tell of,
# or none: test_the_side_that_an_entry_books_is_no_transfer_to_tell_of.
CELLS = [
    (cover, transfer)
    for cover in COVERS
    for transfer in TRANSFERS
    if not (COVERS[cover].entries == (B,) and "pending row" in transfer)
]


def transfer_known(world: Books, transfer: str, part: int) -> None:
    """Stage what is known of the transfer. ``part`` is what X moves B by, in cents."""
    if transfer == "an approved row of B leads to A":
        world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10)))
        world.approve_one("FROMCHECK ONE")
    elif transfer == "a line of B is approved to an expense":
        world.proposed(world.lines(B, ("B SIDE", part, 10)))
        world.approve_one("B SIDE", FEES)
    elif transfer == "a pending row of B leads to A":
        world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10)))
    elif transfer == "two pending rows of B lead to A":
        sides = (("FROMCHECK ONE", 1000, 10), ("FROMCHECK TWO", 1000, 11))
        world.proposed(world.lines(B, *sides))
    elif transfer == "the other side is booked at another amount":
        world.proposed(world.lines(B, ("B SIDE", 900, 10)))
        world.book(10, (A, -900), (B, 900), autobook_id=world.applied("B SIDE"))


@pytest.mark.parametrize(("cover", "transfer"), CELLS, ids=[" + ".join(cell) for cell in CELLS])
def test_no_fact_hides_another(world: Books, cover: str, transfer: str) -> None:
    text, entries, configured, split = COVERS[cover]
    known = TRANSFERS[transfer]
    b_first = transfer == "a pending row of B leads to A"
    world.configure(*((B, A) if b_first else (A, B)))  # M is no source in this test
    world.start()
    transfer_known(world, transfer, 600 if split else 1000)
    if split:
        world.save_split(("6,00 EUR", B), ("4,00 EUR", M))
    else:
        world.keep(B)
    for day, other in enumerate(entries, 10):
        world.book(day, (A, -1000), (other, 1000), narration=f"on the {day}th")
    if not configured:
        world.configure(B)

    world.again()

    told = [each for each in (text, known) if each is not None]
    reason = "; ".join(told) or None
    account = None if split else B
    assert world.proposal_of() == ("queue" if told else "create", reason, account)
    notes = [note for note in world.comments(world.review()) if note.startswith("queued: ")]
    assert notes == ([] if reason is None else [f"queued: {reason}"])
    # To be told gives X no reservation, and takes none away.
    reserves = cover == "nothing" and known in (None, DISAGREE)
    mine = [each for each in world.reservations() if each[2] == world.proposal(X)]
    assert mine == ([(B, 1000, world.proposal(X))] if reserves else [])
    if transfer == "an approved row of B leads to A":
        assert (A, -1000, world.proposal("FROMCHECK ONE")) in world.reservations()
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before

    world.save(world.review(), "a")

    assert world.decision_of() == ("approved", account)
    row = world.row(X)
    if split:
        assert row["approved_splits"] == row["proposed_splits"]
        assert postings(row) == ((tuple(saved_as(B)), 600), (tuple(saved_as(M)), 400))


def test_an_unrelated_entry_does_not_hide_a_transfer_to_be_booked(world: Books) -> None:
    """The user has approved the other side, which books X's line. That another payment of the
    amount is in the ledger changes nothing of that."""
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 12)))
    world.approve_one("FROMCHECK ONE")
    world.keep(B)
    world.again()
    assert world.proposal_of() == ("queue", PENDING, B)

    world.book(8, (A, -1000), (FEES, 1000))
    world.again()

    assert world.proposal_of() == ("queue", f"{ELSEWHERE}; {PENDING}", B)


def test_an_unconfigured_source_tells_of_the_booking_the_user_typed(world: Books) -> None:
    """A row of such an account is matched with nothing, so nothing else tells that ``a``
    would book exactly this a second time."""
    world.start()
    world.keep(B)
    world.book(10, (A, -1000), (B, 1000), narration="moved")
    world.configure(B, M)

    world.again()

    assert world.proposal_of() == ("queue", f"{NOT_CONFIGURED}; {MOVES}", B)
    row = world.row(X)
    assert (row["matched_entry"], row["match_held"]) == (None, None)

    # Configured again, the row is matched to it.
    world.configure()
    world.again()
    world.assert_matched(X, world.content_hash("moved"))


def test_the_side_that_an_entry_books_is_no_transfer_to_tell_of(world: Books) -> None:
    """The entry typed is the match of B's row, so that one is booked already."""
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10)))
    world.keep(B)
    world.book(10, (A, -1000), (B, 1000), narration="moved")
    world.configure(B, M)

    world.again()

    world.assert_matched("FROMCHECK ONE", world.content_hash("moved"))
    assert world.proposal_of() == ("queue", f"{NOT_CONFIGURED}; {MOVES}", B)


def test_the_pairing_does_not_hide_what_the_screen_finds(world: Books) -> None:
    """Two rows of B: one is approved and books X's line, and the entry that the other wrote
    moves A by another amount."""
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10), ("B SIDE", 900, 9)))
    world.approve_one("FROMCHECK ONE")
    world.book(9, (A, -900), (B, 900), autobook_id=world.applied("B SIDE"))
    world.keep(B)

    world.again()

    assert world.proposal_of() == ("queue", f"{PENDING}; {DISAGREE}", B)

    # Once X is matched nothing is created for it, so it is told of neither.
    world.book(10, (A, -1000), (B, 1000), narration="moved")
    world.again()
    world.assert_matched(X, world.content_hash("moved"))


def test_an_entry_to_be_verified_does_not_hide_one_of_another_amount(world: Books) -> None:
    """Two entries that rows of B wrote, and one of these rows is not verified yet."""
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 900, 9), ("FROMCHECK TWO", 800, 11)))
    one, two = (world.applied(memo) for memo in ("FROMCHECK ONE", "FROMCHECK TWO"))
    world.set("FROMCHECK ONE", status="unverified")
    world.keep(B)
    world.book(9, (A, -900), (B, 900), autobook_id=one)
    world.again()
    assert world.proposal_of() == ("queue", UNVERIFIED, B)

    world.book(11, (A, -800), (B, 800), autobook_id=two)
    world.again()

    assert world.proposal_of() == ("queue", f"{UNVERIFIED}; {DISAGREE}", B)


class Sides(NamedTuple):
    """Two facts of a transfer that hold for X at once, with their texts. ``leading`` are
    lines of B that lead to A. ``booked``: one of B that X would book is approved to an
    expense account. ``approved``: the first of the ``leading`` is approved. ``third``: a line
    of a third source leads to A too, and is ``undecided`` where what the ledger holds of it
    is not clear. ``b_first``: B comes before A in the configuration."""

    told: str
    leading: tuple[tuple[str, int, int], ...] = ()
    booked: bool = False
    approved: bool = False
    third: bool = False
    undecided: bool = False
    b_first: bool = False


ONE, TWO = ("FROMCHECK ONE", 1000, 10), ("FROMCHECK TWO", 1000, 11)
LESS = ("FROMCHECK LESS", 900, 10)
BOTH_FACTS = {
    "one approved of two that lead to A": Sides(
        f"{AMBIGUOUS_TRANSFER}; {PENDING}", (ONE, TWO), approved=True
    ),
    "one approved to an expense, two that lead to A": Sides(
        f"{AMBIGUOUS_TRANSFER}; {PENDING}", (ONE, TWO), booked=True
    ),
    "one approved to an expense, one of another amount": Sides(
        f"{DISAGREE}; {PENDING}", (LESS,), booked=True
    ),
    "one of another amount, one of a third source": Sides(
        f"{DISAGREE}; {PENDING}", (LESS,), third=True
    ),
    "one of another amount, one undecided of a third source": Sides(
        f"{DISAGREE}; {NOT_BOOKABLE}", (LESS,), third=True, undecided=True
    ),
    "one approved that leads to A, one undecided of a third source": Sides(
        f"{PENDING}; {NOT_BOOKABLE}",
        (ONE,),
        approved=True,
        third=True,
        undecided=True,
        b_first=True,
    ),
    "two that lead to A, one of a third source": Sides(
        f"{AMBIGUOUS_TRANSFER}; {PENDING}", (ONE, TWO), third=True
    ),
    "two that lead to A, one undecided of a third source": Sides(
        f"{AMBIGUOUS_TRANSFER}; {NOT_BOOKABLE}", (ONE, TWO), third=True, undecided=True
    ),
    "one approved to an expense, one undecided of a third source": Sides(
        f"{NOT_BOOKABLE}; {PENDING}", booked=True, third=True, undecided=True
    ),
}


@pytest.mark.parametrize("cover", ["nothing", "one entry", "A not configured", "the gate"])
@pytest.mark.parametrize("facts", BOTH_FACTS)
def test_no_fact_of_a_transfer_hides_another(world: Books, facts: str, cover: str) -> None:
    """The pairing gives a row one reason. ``a`` is accepted whichever it is, so X is told of
    each: above all that a line which is approved already books the same payment."""
    known, over = BOTH_FACTS[facts], COVERS[cover]
    order = (B, A) if known.b_first else (A, B)
    world.configure(*order, MULTI, currencies={MULTI: ("EUR",)})
    world.start()
    if known.leading:
        world.proposed(world.lines(B, *known.leading))
    if known.booked:
        world.proposed(world.lines(B, ("B SIDE", 600 if over.split else 1000, 9)))
        world.approve_one("B SIDE", FEES)
    if known.approved:
        world.approve_one(known.leading[0][0])
    if known.third:
        world.proposed(world.lines(MULTI, ("FROMCHECK THREE", 1000, 12), currency="EUR"))
    if over.split:
        world.save_split(("6,00 EUR", B), ("4,00 EUR", M))
    else:
        world.keep(B)
    if known.undecided:
        for narration in ("this one", "or this one"):
            world.book(12, (MULTI, 1000), (FUN, -1000), narration=narration)
    for other in over.entries:
        world.book(10, (A, -1000), (other, 1000))
    if not over.configured:
        world.configure(B, MULTI, currencies={MULTI: ("EUR",)})

    world.again()

    reason = known.told if over.text is None else f"{over.text}; {known.told}"
    account = None if over.split else B
    assert world.proposal_of() == ("queue", reason, account)
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before
    world.save(world.review(), "a")
    assert world.decision_of() == ("approved", account)


class Further(NamedTuple):
    """Another line of the account in which the gate holds the line that X would book, and
    what X is told with it."""

    told: str = f"{DISAGREE}; {NOT_BOOKABLE}"
    line: tuple[str, int, int] | None = None
    currency: str = "EUR"


@pytest.mark.parametrize(
    "further",
    [
        pytest.param(Further(), id="alone"),
        pytest.param(
            Further(AMBIGUOUS_TRANSFER, ("FROMCHECK TWO", 350, 11)), id="one that leads back"
        ),
        pytest.param(Further(line=("FROMCHECK TWO", -350, 11)), id="the same way as X"),
        pytest.param(Further(line=("FROMCHECK TWO", 350, 16)), id="six days later"),
        pytest.param(Further(line=("TOSAVE TWO", 350, 11)), id="one that leads to B"),
        pytest.param(
            Further(
                f"possible FX leg; {DISAGREE}; {NOT_BOOKABLE}",
                ("FROMCHECK TWO", 350, 11),
                currency="USD",
            ),
            id="in another currency",
        ),
    ],
)
def test_what_is_known_of_one_part_does_not_hide_the_line_of_the_other(
    world: Books, further: Further
) -> None:
    """X is a split over two accounts of the user's. A row of the first leads back at another
    amount, and the line in the second is one that the gate holds. As for any row, that one is
    not X's other side where another row of its account leads back."""
    told, line, currency = further
    world.rules(RULES + rule("to-pound", "TOPOUND", M))
    world.configure(A, B, MULTI, currencies={MULTI: ("EUR",)})
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 550, 11)))
    held, more = ("TOPOUND ONE", 400, 10), () if line is None else (line,)
    world.proposed(
        world.lines(MULTI, held, *(more if currency == "EUR" else ()), currency="EUR")
    )
    world.unbookable_source(
        world.split(world.searched(world.review()), ("6,00 EUR", B), ("4,00 EUR", MULTI))
    )
    if currency != "EUR":
        world.configure(A, B, MULTI, currencies={MULTI: ("EUR", currency)})
        world.proposed(world.lines(MULTI, *more, currency=currency))

    world.again()

    assert world.proposal_of() == ("queue", told, None)
    if currency == "EUR":  # ``decide`` refuses the other
        world.save(world.review(), "a")
        assert world.decision_of() == ("approved", None)


def test_an_approved_split_that_books_the_line_is_told_of_beside_another_row(
    world: Books,
) -> None:
    """9.00 of X's 10.00 arrived in B, for a fee was taken out. The user approved that row,
    and a second one leads to A as well."""
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK LESS", 900, 10), ("FROMCHECK TWO", 1000, 11)))
    parts = (("-10,00 EUR", A), ("1,00 EUR", FEES))
    decided = world.decide(world.split(world.review(), *parts, memo="FROMCHECK LESS"))
    assert decided.code == 0, decided.err
    assert world.row("FROMCHECK LESS")["status"] == "approved"
    world.keep(B)

    world.again()

    assert world.proposal_of() == ("queue", f"{AMBIGUOUS_TRANSFER}; {PENDING}", B)


def test_a_line_that_an_approved_row_books_is_not_the_other_side(world: Books) -> None:
    """The gate holds TOPOUND ONE, which OTHER LINE books. X would book a line of its own."""
    world.rules(RULES + rule("to-pound", "TOPOUND", M))
    world.configure(A, B)
    world.start(("OTHER LINE", -1000, 10))
    world.approve_one("OTHER LINE", B)
    world.keep(B)

    world.proposed(world.lines(B, ("TOPOUND ONE", 1000, 10)))

    world.assert_queued("TOPOUND ONE", f"{UNKNOWN}; {PENDING}")
    assert world.proposal_of() == ("create", None, B)


def test_an_approved_row_is_told_of_where_its_own_account_has_left(world: Books) -> None:
    """B is no longer configured, so the pairing would not book FROMCHECK ONE. But the user
    has approved it, and it books X's line."""
    world.configure(A, B)
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10)))
    world.approve_one("FROMCHECK ONE")
    world.save_split(("6,00 EUR", B), ("4,00 EUR", M))
    world.configure(A)

    world.again()

    reason = f"{UNKNOWN}; {NOT_BOOKABLE}; {PENDING}"
    assert world.proposal_of() == ("queue", reason, None)


def test_only_the_row_itself_is_let_in(world: Books) -> None:
    """X is told what the pairing would say if that one row of A were let in. If the approved
    OTHER LINE were let in with it, that one would book FROMCHECK ONE's line, and nothing
    would tell X of the row that leads back to it."""
    world.proposed(world.lines(A, (X, 500, 10), ("OTHER LINE", -1000, 10)))
    world.proposed(world.lines(B, ("FROMCHECK ONE", -500, 10)))
    parts = (("-5,00 EUR", B), ("15,00 EUR", FEES))
    decided = world.decide(world.split(world.review(), *parts, memo="OTHER LINE"))
    assert decided.code == 0, decided.err
    assert world.row("OTHER LINE")["status"] == "approved"
    world.keep(B)
    world.configure(B, M)

    world.again()

    assert world.proposal_of() == ("queue", f"{NOT_CONFIGURED}; {PENDING}", B)


@pytest.mark.parametrize("configured", [True, False], ids=["configured", "not configured"])
def test_an_account_that_cannot_be_booked_hides_no_transfer(
    world: Books, configured: bool
) -> None:
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10)))
    world.approve_one("FROMCHECK ONE")
    world.keep(B)
    world.close(B)
    if not configured:
        world.configure(B, M)

    world.again()

    reason = f"account-not-open; {PENDING}"
    if not configured:
        reason = f"{NOT_CONFIGURED}; {reason}"
    assert world.proposal_of() == ("queue", reason, B)


@pytest.mark.parametrize(
    ("moved", "text"), [(FUN, MOVES), (FEES, ELSEWHERE)], ids=["typed", "another"]
)
@pytest.mark.parametrize("configured", [True, False], ids=["configured", "not configured"])
def test_a_source_of_two_currencies_hides_no_fact(
    world: Books, moved: str, text: str, configured: bool
) -> None:
    """A line of such an account is matched with nothing, but ``a`` is accepted where it is
    booked to an expense. The row of B that books X's line was approved before A had the
    second currency, so the pairing would not book that one either."""
    world.configure(A, B)
    world.start()
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10)))
    world.approve_one("FROMCHECK ONE")
    world.keep(FUN)
    world.book(10, (A, -1000), (moved, 1000), narration="booked")
    opened = world.ledger.read_text(encoding="utf-8")
    opened = opened.replace(f"open {A} EUR\n", f"open {A} EUR,GBP\n")
    world.ledger.write_text(opened, encoding="utf-8")
    world.configure(A, B, currencies={A: ("EUR", "GBP")})
    world.proposed(world.lines(A, ("IN POUNDS", -500, 20), currency="GBP"))
    if not configured:
        world.configure(B)

    world.again()

    hold = TWO_CURRENCIES if configured else NOT_CONFIGURED
    assert world.proposal_of() == ("queue", f"{hold}; {text}; {NOT_BOOKABLE}", FUN)
    row = world.row(X)
    assert (row["matched_entry"], row["match_held"]) == (None, None)
    world.save(world.review(), "a")
    assert world.decision_of() == ("approved", FUN)


@pytest.mark.parametrize("day", [4, 18], ids=["earlier line", "later line"])
def test_two_entries_of_which_another_line_takes_one(world: Books, day: int) -> None:
    """X fits both, and nobody has confirmed the other line's match. So X is told of both,
    whichever line comes first."""
    world.start(("OTHER LINE", -1000, day))
    world.keep(B)
    world.book(8, (A, -1000), (FEES, 1000), narration="on the 8th")
    world.book(14, (A, -1000), (FUN, 1000), narration="on the 14th")

    world.again()

    taken = "on the 8th" if day == 4 else "on the 14th"
    world.assert_matched("OTHER LINE", world.content_hash(taken))
    assert world.proposal_of() == ("queue", AMBIGUOUS, B)

    # The user says whose the one is, and the other is still there.
    world.confirm(world.review(), "OTHER LINE")
    world.again()
    assert world.proposal_of() == ("queue", ELSEWHERE, B)


@pytest.mark.parametrize("fits", ["by hand", "with an ID", "other side matched"])
@pytest.mark.parametrize("wrong", [DUPLICATED, UNVERIFIED])
def test_what_is_wrong_with_another_entry_does_not_hide_the_one_that_fits(
    world: Books, wrong: str, fits: str
) -> None:
    """Autobook wrote an entry for another line of A, and the user has copied it with its ID,
    or nobody has verified it. That holds X as well, and tells nothing of the entry that is
    free for X, also where that one has an ID or is the match of a line of a third source."""
    world.configure(A, B, MULTI, currencies={MULTI: ("EUR",)})
    world.start(("GROCER TWO", -1000, 6))
    wrote = world.applied("GROCER TWO")
    world.keep(B)
    world.book(6, (A, -1000), (FOOD, 1000), autobook_id=wrote)
    if wrong == DUPLICATED:
        world.book(25, (A, -500), (FOOD, 500), autobook_id=wrote)
    else:
        world.set("GROCER TWO", status="unverified")
    world.again()
    assert world.proposal_of() == ("queue", wrong, B)

    third = fits == "other side matched"
    if third:
        world.proposed(world.lines(MULTI, ("THIRD SIDE", 1000, 12), currency="EUR"))
    own = "AB-" + "0" * 26 if fits == "with an ID" else None
    moved = MULTI if third else FEES
    world.book(12, (A, -1000), (moved, 1000), narration="fits", autobook_id=own)
    world.again()

    assert world.proposal_of() == ("queue", f"{ELSEWHERE}; {wrong}", B)
    if third:
        world.assert_matched("THIRD SIDE", world.content_hash("fits"))


@pytest.mark.parametrize(
    ("moved", "earlier", "reason"),
    [(FEES, False, ELSEWHERE), (FEES, True, ELSEWHERE), (B, True, TAKEN)],
    ids=["free", "of an earlier line", "typed, of an earlier line"],
)
def test_an_entry_autobook_wrote_is_told_of_once(
    world: Books, moved: str, earlier: bool, reason: str
) -> None:
    """The screen looks for entries with an ``autobook-id`` at any amount. That this one's
    amount disagrees would be false."""
    world.start(*([("EARLIER LINE", -1000, 8)] if earlier else []))
    world.keep(B)
    world.book(10, (A, -1000), (moved, 1000), autobook_id="AB-" + "0" * 26)

    world.again()

    if earlier:
        world.assert_matched("EARLIER LINE", "AB-" + "0" * 26)
    assert world.proposal_of() == ("queue", reason, B)
    world.configure(B, M)
    world.again()
    # Nothing is matched in A now, so the entry is X's own to be told of.
    known = ELSEWHERE if moved == FEES else MOVES
    assert world.proposal_of() == ("queue", f"{NOT_CONFIGURED}; {known}", B)


def test_a_copy_of_an_entry_autobook_wrote_is_told_of_once(world: Books) -> None:
    """Another line is matched to the entry written by hand, which cannot say which of two
    alike it is. "Ambiguous match" tells X of both, and the amount of neither disagrees."""
    world.start(("OTHER LINE", -1000, 8))
    world.keep(B)
    world.proposed(world.lines(B, ("B SIDE", 1000, 8)))
    world.book(8, (A, -1000), (B, 1000), narration="moved")
    world.again()
    world.confirm(world.review(), "OTHER LINE")
    world.book(8, (A, -1000), (B, 1000), narration="moved", autobook_id=world.applied("B SIDE"))

    world.again()

    assert world.proposal_of() == ("queue", AMBIGUOUS, B)


def test_the_screen_finds_an_entry_until_its_match_is_applied(world: Books) -> None:
    """Only the claim of an ``applied`` row hides an entry from the screen (proposal 0005
    section 8.2). That the user has confirmed the match does not, so X is told no less than
    TOSAVE ONE, which a rule books to B."""
    world.start(("EARLIER LINE", -1000, 8), ("TOSAVE ONE", -1000, 12))
    world.proposed(world.lines(B, ("B SIDE", 1000, 8)))
    world.keep(B)
    wrote = world.applied("B SIDE")
    world.book(8, (A, -1000), (B, 1000), autobook_id=wrote)
    world.again()
    world.assert_matched("EARLIER LINE", wrote)

    world.confirm(world.review(), "EARLIER LINE")
    world.again()

    for memo in (X, "TOSAVE ONE"):
        assert world.proposal_of(memo) == ("queue", DISAGREE, B), memo
    now = world.content_hash("by hand")
    world.set("EARLIER LINE", status="applied", applied_entry=wrote, applied_hash=now)
    world.again()
    for memo in (X, "TOSAVE ONE"):
        assert world.proposal_of(memo) == ("create", None, B), memo


def test_what_a_row_is_told_changes_no_other_row(world: Books) -> None:
    """The gate holds X, for the account typed, and HELD LINE, for what its rule proposes. The
    approved row of B books one of the two, the one nearest to it, which is X: that X is told
    of the entry of OTHER LINE makes it no worse a fit."""
    world.rules(RULES + rule("held", "HELD LINE", M))
    world.configure(A, B)
    world.start(("OTHER LINE", -1000, 3), ("HELD LINE", -1000, 12))
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 10)))
    world.approve_one("FROMCHECK ONE")
    world.keep_unknown(M)
    world.book(6, (A, -1000), (FEES, 1000), narration="booked")

    world.again()

    world.assert_matched("OTHER LINE", world.content_hash("booked"))
    assert world.proposal_of() == ("queue", f"{UNKNOWN}; {ELSEWHERE}; {PENDING}", M)
    world.assert_queued("HELD LINE", UNKNOWN)


@pytest.mark.parametrize("typed", [M, B], ids=["typed account held", "entry held"])
@pytest.mark.parametrize("known", [False, True], ids=["alone", "with a transfer fact"])
def test_an_entry_to_be_confirmed_is_told_of_beside_the_hold(
    world: Books, known: bool, typed: str
) -> None:
    """The entry typed is one the gate holds, so ``a`` is refused, and the review says why."""
    world.configure(A, B)
    world.start()
    (world.keep_unknown if typed == M else world.keep)(typed)
    world.configure(B)
    world.book(10, (A, -1000), (typed, 600), (M, 400))
    if known:
        world.book(9, (A, -900), (typed, 900), autobook_id="AB-" + "0" * 26)

    world.again()

    reason = f"{NOT_CONFIGURED}; {DISAGREE}" if known else NOT_CONFIGURED
    assert world.proposal_of() == ("queue", reason, typed)
    assert world.row(X)["match_held"] == 1
    notes = world.comments(world.review())
    assert f"queued: {reason}" in notes
    assert any("an entry already in the ledger may be this line" in note for note in notes)


# --- 13: the entry an earlier line has taken ---------------------------------------------


def test_the_entry_typed_that_an_earlier_line_has_is_told_of(world: Books) -> None:
    """X may well be the payment that entry books, for the user named its account and nobody
    has confirmed the match. X is told, and is paired as if it were not."""
    world.rules(RULES + rule("savings-in", "SAVINGS", FOOD))
    world.start(("EARLIER LINE", -1000, 3))
    world.keep(B)
    world.book(5, (A, -1000), (B, 1000), narration="moved")

    world.proposed(world.lines(B, ("SAVINGS IN", 1000, 12)))

    world.assert_matched("EARLIER LINE", world.content_hash("moved"))
    assert world.proposal_of() == ("queue", TAKEN, B)
    assert f"queued: {TAKEN}" in world.comments(world.review())
    assert world.reservations() == [(B, 1000, world.proposal(X))]
    world.assert_queued("SAVINGS IN", PENDING)
    before = world.unchanged()
    world.again()
    assert world.unchanged() == before

    text = world.review()
    world.save(text, "a")
    assert world.decision_of() == ("approved", B)
    world.save(text, "?")

    # The user says whose the entry is, and there is nothing to tell of any more.
    world.confirm(text, "EARLIER LINE")
    world.again()
    assert world.proposal_of() == ("create", None, B)
    assert world.reservations() == [(B, 1000, world.proposal(X))]
    world.assert_queued("SAVINGS IN", PENDING)


@pytest.mark.parametrize(
    ("day", "moved"),
    [(4, ((B, 400), (FUN, 600))), (6, ((FEES, 400), (FUN, 600)))],
    ids=["out of the window", "not all that was typed"],
)
def test_an_entry_that_is_not_the_one_typed_is_not_told_of_as_such(
    world: Books, day: int, moved: tuple[tuple[str, int], ...]
) -> None:
    """X is booked with 4.00 to B and 6.00 to Expenses:Fun."""
    world.start(("EARLIER LINE", -1000, 3))
    world.unbookable_source(world.split(world.review(), ("4,00 EUR", B), ("6,00 EUR", FUN)))
    world.book(day, (A, -1000), *moved, narration="booked")

    world.again()

    world.assert_matched("EARLIER LINE", world.content_hash("booked"))
    reason = None if day == 4 else ELSEWHERE
    assert world.proposal_of() == ("create_split" if day == 4 else "queue", reason, None)


def test_the_entry_an_earlier_line_has_is_told_of_before_the_transfer(world: Books) -> None:
    world.start(("EARLIER LINE", -1000, 3))
    world.proposed(world.lines(B, ("FROMCHECK ONE", 1000, 12)))
    world.approve_one("FROMCHECK ONE")
    world.keep(B)
    world.book(5, (A, -1000), (B, 1000), narration="moved")

    world.again()

    world.assert_matched("EARLIER LINE", world.content_hash("moved"))
    assert world.proposal_of() == ("queue", f"{TAKEN}; {PENDING}", B)


def test_a_match_the_gate_drops_takes_no_entry(world: Books) -> None:
    """EARLIER LINE is the first that fits the entry, but the gate holds what its rule
    proposes: the entry is free again, and X is matched to it."""
    world.rules(RULES + rule("held", "EARLIER LINE", M))
    world.configure(A, B)
    world.start(("EARLIER LINE", -1000, 3))
    world.keep(B)
    world.book(6, (A, -1000), (B, 1000), narration="moved")

    world.again()

    world.assert_matched(X, world.content_hash("moved"))
    assert world.row("EARLIER LINE")["match_held"] is None
    world.empty_ledger()
    world.again()
    assert world.proposal_of() == ("create", None, B)
