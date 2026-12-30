"""``autobook propose`` searches the ledger before it classifies, then pairs transfers and
screens the creates.

Proposal 0005 sections 7 and 8.2; AGENTS.md, *A transfer is booked once* and the
``match_existing`` rule. Every statement is built by
``tests/fixtures/synthetic/ofx_builder.py``; the ledger, the rules file and the
configuration are written to ``tmp_path``, and everything in them is invented. The command
is called as ``autobook.cli.main([...])``, and staging is read back with the standard
library's ``sqlite3``. What no command writes yet is set with SQL: an ``applied`` or
``unverified`` row, and a match the user chose or rebound. The world is
``test_propose_classify``'s, with a ledger of this module's entries.

Nothing of Autobook is imported at module scope or in a fixture: a missing module must
fail a test, not the collection.
"""

from __future__ import annotations

import decimal
import importlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.synthetic import ofx_builder as b
from tests.test_propose_classify import (
    ACCOUNTS,
    SOURCES,
    Result,
    World,
    marked,
    rule,
    shown,
    split_rule,
    trade,
)

A = "Assets:Checking"
B = "Assets:Savings"
MULTI = "Assets:Multi"
POUND = "Assets:Pound"
FOOD = "Expenses:Food"
FEES = "Expenses:Fees"
# The user's own accounts of which no statement is handed over, the last one closed since.
DEPOSIT = "Assets:Deposit"
CARD = "Liabilities:Card"
CLOSED = "Assets:Closed"
# Accounts that are not the user's own, besides the expenses.
INCOME = "Income:Interest"
EQUITY = "Equity:Drawings"
OPENED = (
    # A statement is admitted only in a currency that its account's directive names.
    ACCOUNTS.replace(f"open {POUND}\n", f"open {POUND} EUR,GBP,USD\n")
    + "".join(
        f"2020-01-01 open {name} EUR\n" for name in (DEPOSIT, CARD, CLOSED, INCOME, EQUITY)
    )
    + f"2026-02-01 close {CLOSED}\n"
)

AMBIGUOUS = "ambiguous match"
PENDING = "pending transfer"
DISAGREE = "transfer amounts disagree"
NOT_BOOKABLE = "counterpart not bookable"
IN_LEDGER = "already in the ledger: typing an account and marking it a would book it twice"
DUPLICATED = "the entry's autobook-id is on more than one entry"
UNVERIFIED = "the entry is claimed by an unverified row"

STATEMENT = "0" * 64  # what a bookmark records of its statement

RULES = (
    rule("grocer", "GROCER", FOOD)
    + rule("to-savings", "TOSAVE", B)
    + rule("from-checking", "FROMCHECK", A)
)

# What decided a row, a matched one included.
_VERSIONS = ("classifier_version", "normaliser_version")


class Ledger(World):
    """:class:`World` with the entries a test books, and statements dated by the line."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.entries: list[str] = []
        super().__init__(root, capsys)
        self.rules(RULES)

    # -- the ledger --

    def write_ledger(self, *booked: tuple[str, str, str]) -> None:
        assert not booked
        self.ledger.write_text(OPENED + "".join(self.entries), encoding="utf-8")

    def book(
        self,
        day: int,
        *postings: tuple[str, int],
        narration: str = "by hand",
        autobook_id: str | None = None,
        currency: str = "EUR",
    ) -> int:
        """Append an entry of January 2026; its number, for :meth:`amend`."""
        self.entries.append(_entry(day, postings, narration, autobook_id, currency))
        self.write_ledger()
        return len(self.entries) - 1

    def amend(
        self,
        number: int,
        day: int,
        *postings: tuple[str, int],
        narration: str = "by hand",
        autobook_id: str | None = None,
    ) -> None:
        self.entries[number] = _entry(day, postings, narration, autobook_id)
        self.write_ledger()

    def bookmark(self, account: str, day: int, *, ledger: int, bank: int) -> None:
        self.entries.append(
            f'2026-01-{day:02d} custom "autobook-reconciled" {account} {_money(bank)} EUR\n'
            f"  autobook-ledger-balance: {_money(ledger)} EUR\n"
            f'  autobook-statement: "{STATEMENT}"\n'
        )
        self.write_ledger()

    def content_hash(self, narration: str) -> str:
        reader = importlib.import_module("autobook.book.reader")
        identity = importlib.import_module("autobook.book.identity")
        entries, errors, _ = reader.load(self.ledger)
        assert not errors
        (found,) = [e for e in entries if getattr(e, "narration", None) == narration]
        return str(identity.content_hash(found))

    # -- statements --

    def lines(
        self, source: str, *lines: tuple[str, int, int], currency: str | None = None
    ) -> str:
        """A file of one statement of ``source``: each line a memo, an amount in cents and
        a day of January 2026. It covers the days from its first line to its last, and is
        in EUR, or GBP for :data:`POUND`, where no ``currency`` is given."""
        bankid, acctid = SOURCES[source]
        days = [day for _, _, day in lines]
        statement = b.Stmt(
            bankid=bankid,
            acctid=acctid,
            curdef=currency or ("GBP" if source == POUND else "EUR"),
            start=f"202601{min(days):02d}",
            end=f"202601{max(days):02d}",
            txns=[
                b.Txn(f"T-{self.files}-{n}", f"202601{day:02d}", _money(cents), memo=memo)
                for n, (memo, cents, day) in enumerate(lines)
            ],
        )
        self.files += 1
        path = self.root / f"statement-{self.files}.ofx"
        path.write_bytes(b.ofx(statement))
        return str(path)

    # -- the command --

    def propose(self, *files: str) -> Result:
        """As :meth:`World.propose`. In every test, it leaves each row that is decided as it
        was, and proposes no movement that another row is to book."""
        before = self.decided()
        result = super().propose(*files)
        after = self.decided()
        assert {proposal_id: after.get(proposal_id) for proposal_id in before} == before
        assert self.booked_twice() == []
        return result

    # -- staging --

    def decided(self) -> dict[str, dict[str, Any]]:
        """The rows that are not pending, or whose match the user chose or rebound, but
        for the skipped ones: ``propose`` makes those pending again."""
        if not self.store.exists():
            return {}
        rows = self.sql(
            "SELECT * FROM proposals WHERE status != 'skipped'"
            " AND (status != 'pending' OR match_source IN ('chosen', 'rebound'))"
        )
        return {row["proposal_id"]: row for row in rows}

    def booked_twice(self) -> list[dict[str, Any]]:
        """The lines a reservation expects that are to be booked themselves: pending creates,
        and approved lines that a pending row's reservation is for."""
        return self.sql(
            "SELECT side.raw_memo AS side, line.raw_memo AS line FROM transfers_pending AS t"
            " JOIN proposals AS side ON side.proposal_id = t.proposal_id"
            " JOIN proposals AS line ON line.source_account = t.counterpart_account"
            " AND line.currency = t.currency AND line.amount = t.amount"
            " AND line.post_date BETWEEN t.window_start AND t.window_end"
            " WHERE line.status = 'pending' AND line.disposition IN ('create', 'create_split')"
            " OR line.status = 'approved' AND line.matched_entry IS NULL"
            " AND side.status = 'pending'"
        )

    def proposal(self, memo: str) -> str:
        return str(self.row(memo)["proposal_id"])

    def assert_queued(self, memo: str, reason: str) -> None:
        row = self.row(memo)
        assert (row["disposition"], row["queue_reason"]) == ("queue", reason), memo

    def assert_create(self, memo: str, account: str) -> None:
        row = self.row(memo)
        found = (row["disposition"], row["queue_reason"], row["proposed_account"])
        assert found == ("create", None, account), memo
        assert (row["matched_entry"], row["match_source"]) == (None, None), memo

    def assert_matched(self, memo: str, entry: str) -> None:
        row = self.row(memo)
        found = (row["disposition"], row["matched_entry"], row["match_source"])
        assert found == ("match_existing", entry, "search"), memo
        for column in (
            "queue_reason",
            "proposed_account",
            "proposed_splits",
            "method",
            "rule_id",
            "confidence",
            "applied_entry",
        ):
            assert row[column] is None, (memo, column)

    def reservations(self) -> list[tuple[str, int, str]]:
        """Counterpart account, amount and proposal ID of each reservation."""
        return [
            (r["counterpart_account"], r["amount"], r["proposal_id"])
            for r in self.sql("SELECT * FROM transfers_pending ORDER BY proposal_id")
        ]

    def claimed(self) -> set[str]:
        """The proposal IDs of the rows that claim an entry."""
        staging = importlib.import_module("autobook.staging")
        store = staging.open_store(self.store)
        try:
            return {claim[3] for claim in store.claims()}
        finally:
            store.close()

    def unchanged(self) -> tuple[list[dict[str, Any]], list[tuple[str, int, str]]]:
        """Every proposal, ``ts`` aside, and the reservations."""
        rows = self.sql("SELECT * FROM proposals ORDER BY proposal_id")
        for row in rows:
            del row["ts"]
        return rows, self.reservations()

    def set(self, memo: str, **columns: object) -> None:
        for column, value in columns.items():
            # The column names are the test's own.
            query = f"UPDATE proposals SET {column} = ? WHERE raw_memo = ?"  # noqa: S608
            self.sql(query, value, memo)

    def applied(self, memo: str) -> str:
        """Leave the row as a writer would have after creating its entry."""
        proposal_id = self.proposal(memo)
        self.set(memo, status="applied", applied_entry=proposal_id)
        return proposal_id

    def assert_out_of_scope(self, memo: str) -> None:
        row = self.row(memo)
        assert (row["disposition"], row["queue_reason"]) == ("out_of_scope", None), memo

    def approve_before_the_gate(self, memo: str, account: str | None = None) -> None:
        """The row as ``decide`` left it approved before the FX-leg gate, which refuses this
        now; the pairing still has to reckon with such a row. ``account`` was typed over."""
        row = self.row(memo)
        splits = None if account is not None else row["proposed_splits"]
        single = None if splits is not None else account or row["proposed_account"]
        self.set(memo, status="approved", disposition="queue")
        self.set(memo, approved_account=single, approved_splits=splits)

    def approve_one(self, memo: str, account: str | None = None) -> None:
        """Mark the row ``a`` in a review, typed over with ``account``, and hand it back."""
        text = marked(self.review(), self.row(memo), "a", account)
        decided = self.decide(text)
        assert decided.code == 0, decided.err
        self.approve_as_proposed(memo)
        assert self.row(memo)["status"] == "approved"

    def approve_as_proposed(self, memo: str) -> None:
        """Where ``decide`` has kept the row's edit instead of approving it, since the
        review did not search an account typed (R3): another ``propose``, which proposes
        the row with the edit, and ``a`` on that."""
        if self.row(memo)["status"] != "pending":
            return
        self.again()
        decided = self.decide(marked(self.review(), self.row(memo), "a"))
        assert decided.code == 0, decided.err


def _money(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def _entry(
    day: int,
    postings: tuple[tuple[str, int], ...],
    narration: str,
    autobook_id: str | None,
    currency: str = "EUR",
) -> str:
    meta = "" if autobook_id is None else f'  autobook-id: "{autobook_id}"\n'
    legs = "".join(f"  {account}  {_money(cents)} {currency}\n" for account, cents in postings)
    return f'2026-01-{day:02d} * "{narration}"\n{meta}{legs}'


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Ledger:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return Ledger(tmp_path, capsys)


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The command leaves descriptor 1 on standard error; put it back after each test."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


# --- 1 to 3. the search ------------------------------------------------------------------


def test_a_line_booked_by_hand_is_matched_and_listed_with_its_entry(world: Ledger) -> None:
    world.book(6, (A, -1000), (FOOD, 1000))
    world.proposed(
        world.lines(A, ("GROCER ONE", -1000, 5), ("GROCER TWO", -700, 6), ("NOTICE", 0, 7))
    )
    world.assert_matched("GROCER ONE", world.content_hash("by hand"))
    world.assert_create("GROCER TWO", FOOD)
    for version in _VERSIONS:
        assert world.row("GROCER ONE")[version] is not None
        assert world.row("GROCER ONE")[version] == world.row("GROCER TWO")[version]
    world.assert_queued("NOTICE", "no-match")  # an amount of zero is searched for nothing

    text = world.review()
    assert shown(text)[world.proposal("GROCER ONE")[-6:]] == ("?", "(none)")
    lines = text.splitlines()
    row = next(
        n for n, line in enumerate(lines) if line.startswith(world.proposal("GROCER ONE")[-6:])
    )
    # The entry stands under the row, in place of the comment that only said there was one.
    proposal = world.proposal("GROCER ONE")[-6:]
    line_id = f"{proposal}.m{world.content_hash('by hand')[:12]}"
    assert lines[row + 1].split()[:3] == [line_id, "-", "2026-01-06"]
    assert lines[row + 1].endswith("by hand")
    assert IN_LEDGER not in text

    # Saved as it is, the review records nothing against the match.
    before = world.row("GROCER ONE")
    decided = world.decide(text)
    assert decided.code == 0, decided.err
    assert world.row("GROCER ONE") == before


def test_two_candidates_are_ambiguous_and_the_proposal_is_shown(world: Ledger) -> None:
    world.book(5, (A, -1000), (FOOD, 1000), narration="first")
    world.book(6, (A, -1000), (FOOD, 1000), narration="second")
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))

    world.assert_queued("GROCER ONE", AMBIGUOUS)
    row = world.row("GROCER ONE")
    assert (row["matched_entry"], row["match_source"]) == (None, None)
    assert (row["proposed_account"], row["method"]) == (FOOD, "rule")
    text = world.review()
    assert shown(text)[row["proposal_id"][-6:]] == ("?", FOOD)
    assert IN_LEDGER not in text

    # With one of them chosen, its line shows the entry, and no comment says so.
    world.set("GROCER ONE", matched_entry=world.content_hash("first"), match_source="chosen")
    lines = world.review().splitlines()
    under = lines[lines.index(f"#   queued: {AMBIGUOUS}") + 1 :]
    assert [line.split()[0].partition(".")[2][:13] for line in under[1:]] == [
        f"m{world.content_hash(narration)[:12]}" for narration in ("first", "second")
    ]
    assert not any(IN_LEDGER in line for line in lines)


def test_an_edited_entry_is_searched_again(world: Ledger) -> None:
    entry = world.book(5, (A, -1000), (FOOD, 1000))
    statement = world.lines(A, ("GROCER ONE", -1000, 5))
    world.proposed(statement)
    matched = world.row("GROCER ONE")
    world.assert_matched("GROCER ONE", world.content_hash("by hand"))

    world.amend(entry, 5, (A, -1000), (FOOD, 1000), narration="renamed")
    world.proposed(statement)
    renamed = world.row("GROCER ONE")
    world.assert_matched("GROCER ONE", world.content_hash("renamed"))
    assert renamed["matched_entry"] != matched["matched_entry"]
    assert renamed["revision"] == matched["revision"] + 1

    world.amend(entry, 5, (A, -999), (FOOD, 999))
    world.proposed(statement)
    world.assert_create("GROCER ONE", FOOD)
    assert world.row("GROCER ONE")["revision"] == renamed["revision"] + 1


def test_of_two_equal_payments_the_earlier_one_takes_the_only_entry(world: Ledger) -> None:
    """Also from a later line that matched it in the run before, which nobody confirmed."""
    world.book(6, (A, -1000), (FOOD, 1000))
    world.proposed(world.lines(A, ("GROCER LATER", -1000, 7)))
    world.assert_matched("GROCER LATER", world.content_hash("by hand"))
    world.proposed(world.lines(A, ("GROCER EARLIER", -1000, 5)))
    world.assert_matched("GROCER EARLIER", world.content_hash("by hand"))
    world.assert_create("GROCER LATER", FOOD)


def test_a_match_recorded_without_its_source_is_a_change(world: Ledger) -> None:
    world.book(5, (A, -1000), (FOOD, 1000))
    statement = world.lines(A, ("GROCER ONE", -1000, 5))
    world.proposed(statement)
    matched = world.row("GROCER ONE")
    world.set("GROCER ONE", match_source=None)
    world.proposed(statement)
    world.assert_matched("GROCER ONE", matched["matched_entry"])
    assert world.row("GROCER ONE")["revision"] == matched["revision"] + 1


@pytest.mark.parametrize(("priced", "matched"), [("USD", True), ("CHF", False)])
def test_a_price_in_a_currency_of_the_sources_is_no_trade(
    world: Ledger, priced: str, matched: bool
) -> None:
    """USD is configured for another source; CHF, for none, may be a security."""
    world.entries.append(
        f'2026-01-05 * "priced"\n  {A}  -10.00 EUR @ 1.10 {priced}\n'
        f"  {FOOD}  10.00 EUR @ 1.10 {priced}\n"
    )
    world.write_ledger()
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))
    if matched:
        world.assert_matched("GROCER ONE", world.content_hash("priced"))
    else:
        world.assert_queued("GROCER ONE", "the entry is trade evidence")


def test_an_ambiguous_side_holds_no_reservation(world: Ledger) -> None:
    """Its proposal is shown, and books nothing: the other side is not booked alone."""
    world.book(5, (A, -10000), (FOOD, 10000), narration="first")
    world.book(6, (A, -10000), (FOOD, 10000), narration="second")
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 5)),
        world.lines(B, ("FROMCHECK ONE", 10000, 5)),
    )
    world.assert_queued("TOSAVE ONE", AMBIGUOUS)
    assert world.row("TOSAVE ONE")["proposed_account"] == B
    world.assert_queued("FROMCHECK ONE", NOT_BOOKABLE)
    assert world.reservations() == []


def test_a_reservation_does_not_change_why_the_search_queued_a_line(world: Ledger) -> None:
    """Neither line has a proposal, and both are in a kept row's reservations."""
    world.book(5, (B, 10000), (FEES, -10000), narration="first")
    world.book(6, (B, 10000), (FEES, -10000), narration="second")
    world.proposed(world.lines(A, ("GROCER SEED", -100, 4)))
    copied = world.applied("GROCER SEED")
    world.book(20, (B, 20000), (FEES, -20000), autobook_id=copied)
    world.book(28, (B, 20000), (FEES, -20000), autobook_id=copied)  # out of the window
    received = world.lines(B, ("UNKNOWN ONE", 10000, 5), ("UNKNOWN TWO", 20000, 20))
    world.proposed(received)
    reasons = {"UNKNOWN ONE": AMBIGUOUS, "UNKNOWN TWO": DUPLICATED}
    for memo, reason in reasons.items():
        world.assert_queued(memo, reason)
        assert world.row(memo)["method"] is None

    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5), ("TOSAVE TWO", -20000, 20)))
    assert {(account, cents) for account, cents, _ in world.reservations()} == {
        (B, 10000),
        (B, 20000),
    }
    for memo, reason in reasons.items():
        world.assert_queued(memo, reason)


def test_an_entry_an_unverified_row_claims_holds_a_line_and_a_create(world: Ledger) -> None:
    world.rules(RULES + rule("fees", "PAYBACK", FEES))
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    side = world.applied("TOSAVE ONE")
    world.set("TOSAVE ONE", status="unverified")
    world.book(5, (A, -10000), (B, 10000), autobook_id=side)
    world.proposed(world.lines(B, ("UNKNOWN ONE", 10000, 6), ("PAYBACK ONE", 9800, 7)))
    world.assert_queued("UNKNOWN ONE", UNVERIFIED)
    world.assert_queued("PAYBACK ONE", UNVERIFIED)


# --- 4 and 5. a transfer, and a run that changes nothing ----------------------------------


def test_of_a_transfer_s_two_sides_one_is_created(world: Ledger) -> None:
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 5)),
        world.lines(B, ("FROMCHECK ONE", 10000, 6)),
    )
    world.assert_create("TOSAVE ONE", B)
    world.assert_queued("FROMCHECK ONE", PENDING)
    assert world.row("FROMCHECK ONE")["proposed_account"] == A
    assert world.reservations() == [(B, 10000, world.proposal("TOSAVE ONE"))]


def test_a_line_is_searched_and_paired_in_its_own_currency(world: Ledger) -> None:
    world.configure(currencies={MULTI: ("USD",), POUND: ("USD",)})
    world.rules(RULES + rule("to", "TOPOUND", POUND) + rule("from", "FROMMULTI", MULTI))
    world.book(5, (MULTI, -1000), (FOOD, 1000), narration="in euros")
    world.book(5, (MULTI, -1000), (FOOD, 1000), narration="in dollars", currency="USD")
    paid = (("GROCER ONE", -1000, 5), ("TOPOUND ONE", -10000, 5))
    world.proposed(
        world.lines(MULTI, *paid, currency="USD"),
        world.lines(POUND, ("FROMMULTI ONE", 10000, 6), currency="USD"),
    )
    world.assert_matched("GROCER ONE", world.content_hash("in dollars"))
    world.assert_create("TOPOUND ONE", POUND)
    world.assert_queued("FROMMULTI ONE", PENDING)
    assert world.sql("SELECT * FROM transfers_pending") == [
        {
            "counterpart_account": POUND,
            "amount": 10000,
            "currency": "USD",
            "window_start": "2025-12-31",
            "window_end": "2026-01-10",
            "proposal_id": world.proposal("TOPOUND ONE"),
        }
    ]


@pytest.mark.parametrize("beside_an_approved_line", [False, True])
def test_the_account_configured_first_keeps_its_side(
    world: Ledger, beside_an_approved_line: bool
) -> None:
    """The configuration's order, not the alphabet's, also where another row is behind an
    approved line and the rest is paired again without it."""
    world.configure(B, A, MULTI, POUND)
    held = [("FROMCHECK HELD", 7000, 20)] if beside_an_approved_line else []
    if held:
        world.proposed(world.lines(A, ("GROCER ONE", -7000, 20)))
        world.approve_one("GROCER ONE")
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 5)),
        world.lines(B, ("FROMCHECK ONE", 10000, 5), *held),
    )
    world.assert_create("FROMCHECK ONE", A)
    world.assert_queued("TOSAVE ONE", PENDING)
    for memo, _, _ in held:
        world.assert_queued(memo, PENDING)
    assert world.reservations() == [(A, -10000, world.proposal("FROMCHECK ONE"))]


def test_a_second_run_changes_nothing(world: Ledger) -> None:
    world.book(20, (A, -333), (FOOD, 333))
    files = (
        world.lines(
            A,
            ("TOSAVE ONE", -10000, 5),
            ("GROCER APPROVED", -100, 6),
            ("GROCER CHOSEN", -200, 7),
            ("GROCER REBOUND", -250, 8),
            ("GROCER MATCHED", -333, 20),
        ),
        world.lines(B, ("FROMCHECK ONE", 10000, 6)),
    )
    world.proposed(*files)
    world.approve_one("GROCER APPROVED")
    for memo, source in (("GROCER CHOSEN", "chosen"), ("GROCER REBOUND", "rebound")):
        world.set(memo, disposition="match_existing", matched_entry="0" * 64)
        world.set(memo, match_source=source)
    decided = [world.row(m) for m in ("GROCER APPROVED", "GROCER CHOSEN", "GROCER REBOUND")]
    before = world.unchanged()

    world.proposed(*files)
    assert world.unchanged() == before

    # Also where the rules and the ledger give the other rows another result.
    world.rules(rule("grocer", "GROCER", FEES))
    world.book(6, (A, -100), (FOOD, 100), narration="later")
    world.book(7, (A, -200), (FOOD, 200), narration="later too")
    world.proposed(*files)
    assert [
        world.row(m) for m in ("GROCER APPROVED", "GROCER CHOSEN", "GROCER REBOUND")
    ] == decided


@pytest.mark.parametrize(
    ("status", "source", "second"),
    [
        ("pending", "chosen", "create"),
        ("pending", "rebound", "create"),
        ("approved", "search", "create"),
        ("applied", "search", "create"),
        ("unverified", "search", "queue"),
        ("skipped", "search", "create"),  # it returns, and is the earlier line
        ("rejected", "search", "match_existing"),
    ],
)
def test_a_second_payment_takes_the_first_one_s_entry_only_where_that_line_gave_it_up(
    world: Ledger, status: str, source: str, second: str
) -> None:
    """Both are lines of one account, and the ledger holds one entry of their amount."""
    world.book(5, (A, -1000), (FOOD, 1000))
    entry = world.content_hash("by hand")
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))
    world.assert_matched("GROCER ONE", entry)
    world.set("GROCER ONE", status=status, match_source=source)
    first = world.row("GROCER ONE")

    world.proposed(world.lines(A, ("GROCER TWO", -1000, 6)))
    if second == "create":
        world.assert_create("GROCER TWO", FOOD)
    elif second == "queue":
        world.assert_queued("GROCER TWO", UNVERIFIED)
    else:
        world.assert_matched("GROCER TWO", entry)
    if status == "skipped":
        world.assert_matched("GROCER ONE", entry)
        assert world.row("GROCER ONE")["status"] == "pending"
    else:
        assert world.row("GROCER ONE") == first


def test_a_create_typed_over_a_match_is_approved_and_gives_the_entry_up(world: Ledger) -> None:
    """The comment in the review is the only warning until #299 shows the entry."""
    world.book(5, (A, -1000), (FOOD, 1000))
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))
    world.assert_matched("GROCER ONE", world.content_hash("by hand"))
    world.approve_one("GROCER ONE", FEES)
    approved = world.row("GROCER ONE")
    assert approved["approved_account"] == FEES
    assert (approved["matched_entry"], approved["match_source"]) == (None, None)

    world.proposed(world.lines(A, ("GROCER TWO", -1000, 6)))
    world.assert_matched("GROCER TWO", world.content_hash("by hand"))
    assert world.row("GROCER ONE") == approved


# --- 6. trade lines ----------------------------------------------------------------------


@pytest.mark.parametrize("auto", ["", "auto = false\n"])
def test_a_trade_line_takes_no_match(world: Ledger, auto: str) -> None:
    """Whether or not its rule may pre-mark."""
    world.rules(RULES + trade("broker", A) + auto)
    world.book(5, (A, -5000), (FEES, 5000))
    world.proposed(world.lines(A, ("SECURITIES BUY", -5000, 5)))
    row = world.row("SECURITIES BUY")
    world.assert_queued("SECURITIES BUY", "no-clearing-account: broker")
    assert (row["matched_entry"], row["match_source"]) == (None, None)
    assert world.claimed() == set()

    world.proposed(world.lines(A, ("GROCER ONE", -5000, 6)))
    world.assert_matched("GROCER ONE", world.content_hash("by hand"))
    world.assert_queued("SECURITIES BUY", "no-clearing-account: broker")


def test_a_match_made_before_the_trade_rule_is_dropped(world: Ledger) -> None:
    world.book(5, (A, -5000), (FEES, 5000))
    statement = world.lines(A, ("SECURITIES BUY", -5000, 5))
    world.proposed(statement)
    world.assert_matched("SECURITIES BUY", world.content_hash("by hand"))
    matched = world.row("SECURITIES BUY")
    assert world.claimed() == {matched["proposal_id"]}

    world.rules(RULES + trade("broker", A))
    world.proposed(statement)
    row = world.row("SECURITIES BUY")
    world.assert_queued("SECURITIES BUY", "no-clearing-account: broker")
    assert (row["matched_entry"], row["match_source"]) == (None, None)
    assert row["revision"] > matched["revision"]
    assert world.claimed() == set()


def test_another_line_takes_the_entry_a_new_trade_rule_released(world: Ledger) -> None:
    """In the run that drops the trade line's match, not in the one after it."""
    world.book(5, (A, -5000), (FEES, 5000))
    world.proposed(world.lines(A, ("SECURITIES BUY", -5000, 5)))
    world.assert_matched("SECURITIES BUY", world.content_hash("by hand"))

    world.rules(RULES + trade("broker", A))
    world.proposed(world.lines(A, ("GROCER ONE", -5000, 6)))
    world.assert_matched("GROCER ONE", world.content_hash("by hand"))
    world.assert_queued("SECURITIES BUY", "no-clearing-account: broker")


def test_a_reservation_does_not_change_why_a_trade_line_is_queued(world: Ledger) -> None:
    world.rules(RULES + trade("broker", B))
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 5)),
        world.lines(B, ("SECURITIES SOLD", 10000, 5)),
    )
    world.assert_queued("SECURITIES SOLD", "no-clearing-account: broker")


def test_neither_a_trade_line_nor_an_ambiguous_one_beside_it_is_pending(
    world: Ledger,
) -> None:
    """One run holds both reasons against the reservations of A's lines."""
    world.rules(RULES + trade("broker", B))
    world.book(20, (B, 20000), (FEES, -20000), narration="first")
    world.book(21, (B, 20000), (FEES, -20000), narration="second")
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 5), ("TOSAVE TWO", -20000, 20)),
        world.lines(B, ("SECURITIES SOLD", 10000, 5), ("UNKNOWN ONE", 20000, 20)),
    )
    world.assert_queued("SECURITIES SOLD", "no-clearing-account: broker")
    world.assert_queued("UNKNOWN ONE", AMBIGUOUS)


# --- 7. held accounts --------------------------------------------------------------------


@pytest.mark.parametrize("narrowed", [False, True])
def test_no_line_of_a_source_with_two_currencies_is_matched(
    world: Ledger, narrowed: bool
) -> None:
    """Also where the configuration lists one of them, and staging holds the other."""
    if narrowed:
        world.proposed(world.lines(MULTI, ("UNKNOWN ONE", -100, 1), currency="USD"))
        world.configure(currencies={MULTI: ("EUR",)})
    world.book(5, (MULTI, -1000), (FOOD, 1000))
    world.proposed(world.lines(MULTI, ("GROCER ONE", -1000, 5)))
    world.assert_queued("GROCER ONE", "the source account has more than one currency")
    row = world.row("GROCER ONE")
    assert (row["matched_entry"], row["match_source"]) == (None, None)
    assert row["proposed_account"] == FOOD


def test_a_transfer_with_a_side_of_two_currencies_reserves_nothing(world: Ledger) -> None:
    world.rules(rule("to-multi", "TOMULTI", MULTI) + rule("from-checking", "FROMCHECK", A))
    world.proposed(
        world.lines(A, ("TOMULTI ONE", -10000, 5)),
        world.lines(MULTI, ("FROMCHECK ONE", 10000, 5)),
    )
    world.assert_out_of_scope("TOMULTI ONE")
    assert world.reservations() == []
    row = world.row("FROMCHECK ONE")
    assert row["matched_entry"] is None
    assert row["disposition"] == "queue"


def test_the_other_side_of_a_held_transfer_is_not_bookable(world: Ledger) -> None:
    """A's configured currencies, not B's, hold the transfer: B posts into them."""
    world.configure(currencies={A: ("EUR", "USD")})
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 5)),
        world.lines(B, ("FROMCHECK ONE", 10000, 5)),
    )
    world.assert_queued("TOSAVE ONE", "the source account has more than one currency")
    world.assert_out_of_scope("FROMCHECK ONE")
    assert world.reservations() == []

    # The line that books nothing to A is still the counterpart of the held side.
    world.rules(rule("to-savings", "TOSAVE", B))
    world.proposed(world.lines(B, ("OTHER ONE", 10000, 6)))
    world.assert_queued("OTHER ONE", NOT_BOOKABLE)


@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize(("first", "rest", "to_b"), [(MULTI, B, 9900), (B, MULTI, 100)])
def test_the_other_leg_of_a_split_into_two_currencies_is_not_bookable(
    world: Ledger, first: str, rest: str, to_b: int, approved: bool
) -> None:
    """The split posts 1.00 into the one account, and the rest into the other."""
    world.rules(split_rule("parts", "PARTS", first, rest))
    world.proposed(world.lines(A, ("PARTS ONE", -10000, 5)))
    world.assert_out_of_scope("PARTS ONE")
    if approved:
        world.approve_before_the_gate("PARTS ONE")
    world.proposed(world.lines(B, ("OTHER ONE", to_b, 5)))
    world.assert_queued("OTHER ONE", NOT_BOOKABLE)
    assert world.reservations() == []


def test_a_line_into_a_source_of_another_currency_reserves_nothing(world: Ledger) -> None:
    world.rules(rule("to-pound", "TOPOUND", POUND))
    world.proposed(world.lines(A, ("TOPOUND ONE", -10000, 5)))
    world.assert_out_of_scope("TOPOUND ONE")
    assert world.reservations() == []


def test_a_removed_source_holds_no_match_claim_or_reservation(world: Ledger) -> None:
    world.book(20, (A, -333), (FOOD, 333))
    files = (
        world.lines(A, ("TOSAVE ONE", -10000, 5), ("GROCER MATCHED", -333, 20)),
        world.lines(B, ("FROMCHECK ONE", 10000, 5)),
    )
    world.proposed(*files)
    matched = world.row("GROCER MATCHED")
    world.assert_matched("GROCER MATCHED", world.content_hash("by hand"))
    assert world.reservations() == [(B, 10000, world.proposal("TOSAVE ONE"))]

    # A match on a row with a proposal goes too, though the proposal is kept.
    world.set("TOSAVE ONE", matched_entry="0" * 64, match_source="search")
    world.configure(B, MULTI, POUND)
    world.proposed(files[1])
    world.assert_queued("FROMCHECK ONE", NOT_BOOKABLE)
    for memo in ("TOSAVE ONE", "GROCER MATCHED"):
        row = world.row(memo)
        world.assert_queued(memo, "the source account is not configured")
        assert (row["matched_entry"], row["match_source"]) == (None, None), memo
    assert row["revision"] > matched["revision"]
    assert world.claimed() == set()
    assert world.reservations() == []


# --- 8. a second side booked at another amount -------------------------------------------


def test_a_second_side_booked_at_another_amount_is_queued(world: Ledger) -> None:
    world.rules(RULES + rule("fees", "PAYBACK", FEES))
    world.proposed(world.lines(A, ("TOSAVE ONE", -10500, 5)))
    side = world.applied("TOSAVE ONE")
    world.book(5, (A, -10500), (B, 10500), autobook_id=side)
    later = world.lines(B, ("PAYBACK ONE", 9800, 8))
    world.proposed(later)
    world.assert_queued("PAYBACK ONE", DISAGREE)
    assert world.row("PAYBACK ONE")["proposed_account"] == FEES

    # A bookmark of B on the entry's day, its period unchanged, accounts for the entry.
    world.bookmark(B, 5, ledger=10500, bank=10500)
    world.proposed(later)
    world.assert_create("PAYBACK ONE", FEES)

    # A line of B from that period that is not applied: the period is not evidenced.
    world.proposed(world.lines(B, ("PAYBACK EARLIER", 100, 4)))
    world.assert_queued("PAYBACK ONE", DISAGREE)


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("account", [DEPOSIT, CARD, CLOSED])
def test_a_side_booked_in_an_account_without_statements_queues_a_create(
    world: Ledger, account: str, split: bool
) -> None:
    """B's line is booked into an account of the user's that is no source, and a line of A,
    or the rest of it, is to go there too. Only a search of that account shows the entry."""
    world.rules(rule("own", "OWN", account) + split_rule("parts", "PARTS", FEES, account))
    world.proposed(world.lines(B, ("OWN SEED", -10500, 5)))
    world.assert_create("OWN SEED", account)
    assert world.reservations() == []  # no line of that account will come
    world.book(5, (B, -10500), (account, 10500), autobook_id=world.applied("OWN SEED"))
    memo = "PARTS ONE" if split else "OWN ONE"
    world.proposed(world.lines(A, (memo, -9800, 6)))
    world.assert_queued(memo, DISAGREE)
    assert world.row(memo)["proposed_splits" if split else "proposed_account"] is not None


@pytest.mark.parametrize("account", [FOOD, INCOME, EQUITY])
def test_an_entry_in_the_same_account_of_another_kind_queues_no_create(
    world: Ledger, account: str
) -> None:
    """Assets and liabilities are the user's own: two payments booked to one expense, income
    or equity account are no transfer."""
    world.rules(rule("same", "SAME", account))
    world.proposed(world.lines(B, ("SAME SEED", -10500, 5)))
    world.book(5, (B, -10500), (account, 10500), autobook_id=world.applied("SAME SEED"))
    world.proposed(world.lines(A, ("SAME ONE", -9800, 6)))
    world.assert_create("SAME ONE", account)


def test_the_screen_keeps_the_proposal_and_the_reservation(world: Ledger) -> None:
    world.proposed(world.lines(B, ("GROCER SEED", -100, 1)))
    side = world.applied("GROCER SEED")
    world.book(5, (B, -10500), (A, 10500), autobook_id=side)
    world.proposed(world.lines(A, ("TOSAVE ONE", -9800, 5)))
    world.assert_create("TOSAVE ONE", B)  # the entry moves A the other way

    world.book(6, (B, -200), (A, -200), (FEES, 400), autobook_id=side)
    world.proposed(world.lines(A, ("GROCER ONE", -10, 6)))
    world.assert_queued("TOSAVE ONE", DISAGREE)
    assert world.row("TOSAVE ONE")["proposed_account"] == B
    assert world.reservations() == [(B, 9800, world.proposal("TOSAVE ONE"))]


def test_a_transfer_applied_on_both_sides_queues_no_later_create(world: Ledger) -> None:
    world.rules(RULES + rule("fees", "PAYBACK", FEES))
    world.proposed(world.lines(A, ("TOSAVE ONE", -10500, 5)))
    side = world.applied("TOSAVE ONE")
    world.book(5, (A, -10500), (B, 10500), narration="moved", autobook_id=side)
    world.proposed(world.lines(B, ("ARRIVED ONE", 10500, 6)))
    world.assert_matched("ARRIVED ONE", side)
    later = world.lines(B, ("PAYBACK ONE", 9800, 7))

    # A match that is only proposed does not account for the entry.
    world.proposed(later)
    world.assert_queued("PAYBACK ONE", DISAGREE)

    world.set("ARRIVED ONE", status="applied", applied_entry=side)
    world.set("ARRIVED ONE", applied_hash=world.content_hash("moved"))
    world.proposed(later)
    world.assert_create("PAYBACK ONE", FEES)


@pytest.mark.parametrize("status", ["applied", "unverified"])
def test_the_entry_of_the_account_s_own_line_is_no_match_and_no_first_side(
    world: Ledger, status: str
) -> None:
    """Later payments of the account, of the same amount and of another one. The first may
    be the line of an entry that is not validated."""
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))
    world.book(5, (A, -1000), (FOOD, 1000), autobook_id=world.applied("GROCER ONE"))
    world.set("GROCER ONE", status=status)
    world.proposed(world.lines(A, ("GROCER TWO", -1000, 6), ("GROCER THREE", -700, 6)))
    if status == "applied":
        world.assert_create("GROCER TWO", FOOD)
    else:
        world.assert_queued("GROCER TWO", UNVERIFIED)
    world.assert_create("GROCER THREE", FOOD)


# --- 9. the bookmark in the search -------------------------------------------------------


def test_an_entry_on_or_before_the_bookmark_is_no_match(world: Ledger) -> None:
    world.book(5, (A, -1000), (FOOD, 1000), narration="evidenced")
    world.bookmark(A, 5, ledger=-1000, bank=-1000)
    statement = world.lines(A, ("GROCER ONE", -1000, 7))
    world.proposed(statement)
    world.assert_create("GROCER ONE", FOOD)

    world.book(6, (A, -1000), (FOOD, 1000), narration="after it")
    world.proposed(statement)
    world.assert_matched("GROCER ONE", world.content_hash("after it"))


# --- 10 and 11. what the user approved ---------------------------------------------------


def test_the_other_side_of_an_approved_transfer_is_pending(world: Ledger) -> None:
    world.rules(RULES + rule("fees", "OTHER", FEES))
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    world.approve_one("TOSAVE ONE")
    approved = world.row("TOSAVE ONE")

    world.proposed(world.lines(B, ("OTHER ONE", 10000, 6)))
    world.assert_queued("OTHER ONE", PENDING)
    assert world.row("OTHER ONE")["proposed_account"] == FEES
    assert world.row("TOSAVE ONE") == approved
    assert world.reservations() == [(B, 10000, approved["proposal_id"])]


def test_an_approved_side_is_not_booked_again_from_the_side_listed_first(
    world: Ledger,
) -> None:
    """The configuration order would keep the pending side; the approved one cannot wait."""
    world.configure(B, A, MULTI, POUND)
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    world.approve_one("TOSAVE ONE")
    approved = world.row("TOSAVE ONE")

    world.proposed(world.lines(B, ("FROMCHECK ONE", 10000, 6)))
    world.assert_queued("FROMCHECK ONE", PENDING)
    assert world.row("FROMCHECK ONE")["proposed_account"] == A
    assert world.row("TOSAVE ONE") == approved
    assert world.reservations() == [(B, 10000, approved["proposal_id"])]


def test_an_account_typed_over_to_a_source_holds_its_line(world: Ledger) -> None:
    world.rules(rule("grocer", "GROCER", FOOD) + rule("fees", "OTHER", FEES))
    world.proposed(world.lines(A, ("GROCER ONE", -10000, 5)))
    world.approve_one("GROCER ONE", B)
    world.proposed(world.lines(B, ("OTHER ONE", 10000, 6)))
    world.assert_queued("OTHER ONE", PENDING)
    assert world.reservations() == [(B, 10000, world.proposal("GROCER ONE"))]


def test_an_account_typed_over_away_from_a_source_holds_nothing(world: Ledger) -> None:
    world.rules(RULES + rule("fees", "OTHER", FEES))
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    world.approve_one("TOSAVE ONE", FOOD)
    world.proposed(world.lines(B, ("OTHER ONE", 10000, 6)))
    world.assert_create("OTHER ONE", FEES)
    assert world.reservations() == []


@pytest.mark.parametrize(
    ("typed", "removed"), [(None, False), (FOOD, False), (MULTI, False), (FOOD, True)]
)
def test_a_line_approved_elsewhere_is_not_booked_from_the_other_account(
    world: Ledger, typed: str | None, removed: bool
) -> None:
    """Approved to an account that is not B, A's line is still booked once: B's line would
    move A by the same amount again. So too once A has left the configuration."""
    memo = "GROCER ONE" if typed is None else "TOSAVE ONE"
    world.proposed(world.lines(A, (memo, -10000, 5)))
    approve = world.approve_before_the_gate if typed == MULTI else world.approve_one
    approve(memo, typed)
    approved = world.row(memo)
    if removed:
        world.configure(B, MULTI, POUND)
    received = world.lines(B, ("FROMCHECK ONE", 10000, 6))
    world.proposed(received)
    world.assert_queued("FROMCHECK ONE", PENDING)
    assert world.row("FROMCHECK ONE")["proposed_account"] == A
    assert world.reservations() == []
    assert world.row(memo) == approved

    before = world.unchanged()
    world.proposed(received)
    assert world.unchanged() == before


@pytest.mark.parametrize(
    ("memo", "reserved"),
    [("FROMCHECK ONE", False), ("FROMCHECK ONE", True), ("UNKNOWN ONE", True)],
)
@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (B, AMBIGUOUS),
        (MULTI, "the source account has more than one currency"),
        (POUND, "the source account is not configured"),
    ],
)
def test_an_approved_line_does_not_change_why_a_line_is_held(
    world: Ledger, source: str, reason: str, memo: str, reserved: bool
) -> None:
    """Whether A's approved line is booked to the held line's account, and reserves it, or
    elsewhere, and the held line's proposal would move A by its amount again."""
    world.book(5, (B, 10000), (FEES, -10000), narration="first")
    world.book(6, (B, 10000), (FEES, -10000), narration="second")
    statement = world.lines(A, ("GROCER ONE", -10000, 5))
    world.proposed(statement)
    if reserved and source != B:
        world.approve_before_the_gate("GROCER ONE", source)
    else:
        world.approve_one("GROCER ONE", source if reserved else None)
    world.configure(currencies={POUND: ("EUR",)})
    world.proposed(world.lines(source, (memo, 10000, 6), currency="EUR"))
    world.configure(A, B, MULTI)
    world.proposed(statement)
    world.assert_queued(memo, reason)
    assert world.row(memo)["proposed_account"] == (None if memo == "UNKNOWN ONE" else A)


def test_a_split_does_not_book_a_line_approved_elsewhere(world: Ledger) -> None:
    world.rules(RULES + split_rule("parts", "PARTS", FEES, A))
    world.proposed(world.lines(A, ("GROCER ONE", -10000, 5)))
    world.approve_one("GROCER ONE")
    # 1.00 of it is the fee, and the rest A's 100.00.
    world.proposed(world.lines(B, ("PARTS ONE", 10100, 6)))
    world.assert_queued("PARTS ONE", PENDING)
    assert world.row("PARTS ONE")["proposed_splits"] is not None
    assert world.reservations() == []


@pytest.mark.parametrize("status", ["pending", "approved"])
def test_a_matched_line_takes_no_part_in_the_pairing(world: Ledger, status: str) -> None:
    """The entry it matched is its booking. Whether that entry was the transfer is not
    asked: B's line, which matches nothing, is proposed."""
    world.book(5, (A, -10000), (FOOD, 10000))
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    world.assert_matched("TOSAVE ONE", world.content_hash("by hand"))
    world.set("TOSAVE ONE", status=status)
    world.proposed(world.lines(B, ("FROMCHECK ONE", 10000, 6)))
    world.assert_create("FROMCHECK ONE", A)
    assert world.reservations() == [(A, -10000, world.proposal("FROMCHECK ONE"))]
    # Reserved by that create, A's line still has its match.
    world.assert_matched("TOSAVE ONE", world.content_hash("by hand"))


def test_an_approved_transfer_does_not_undo_a_match_of_its_other_side(world: Ledger) -> None:
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    world.approve_one("TOSAVE ONE")
    world.book(6, (B, 10000), (FEES, -10000))
    world.proposed(world.lines(B, ("UNKNOWN ONE", 10000, 6)))
    world.assert_matched("UNKNOWN ONE", world.content_hash("by hand"))


def test_a_line_held_twice_stays_held_when_one_of_the_two_goes(world: Ledger) -> None:
    """B's pending line would move A for A's approved one, and is also the other side of
    A's pending line, which itself waits for B's approved one. All four are booked by the
    two that are approved."""
    world.rules(RULES + rule("fees", "OTHER", FEES))
    world.proposed(
        world.lines(A, ("GROCER ONE", -10000, 5)), world.lines(B, ("OTHER ONE", 10000, 5))
    )
    world.approve_one("GROCER ONE")
    world.approve_one("OTHER ONE")
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 6)), world.lines(B, ("FROMCHECK ONE", 10000, 6))
    )
    world.assert_queued("TOSAVE ONE", PENDING)
    world.assert_queued("FROMCHECK ONE", PENDING)
    assert world.reservations() == []


def test_the_screen_leaves_an_approved_row_as_it_is(world: Ledger) -> None:
    """Its finding is for apply, which screens again; the call does not fail on it."""
    world.proposed(
        world.lines(A, ("GROCER ONE", -9800, 5)), world.lines(B, ("GROCER SEED", -10500, 5))
    )
    world.approve_one("GROCER ONE")
    approved = world.row("GROCER ONE")
    side = world.applied("GROCER SEED")
    world.book(5, (B, -10500), (A, -200), (FEES, 10700), autobook_id=side)
    world.proposed(world.lines(A, ("GROCER TWO", -700, 6)))
    world.assert_queued("GROCER TWO", DISAGREE)
    assert world.row("GROCER ONE") == approved


@pytest.mark.parametrize(("typed", "removed"), [(None, False), (None, True), (MULTI, False)])
def test_only_the_row_behind_an_approved_line_is_held(
    world: Ledger, typed: str | None, removed: bool
) -> None:
    """The held row reserves nothing, so A's second line is not held for it: whatever
    account the approved line is booked to, and also where staging holds a line of a source
    that left the configuration."""
    world.proposed(
        world.lines(A, ("GROCER ONE", -10000, 5)), world.lines(POUND, ("GROCER GONE", -100, 5))
    )
    approve = world.approve_one if typed is None else world.approve_before_the_gate
    approve("GROCER ONE", typed)
    if removed:
        world.configure(A, B, MULTI)
    world.proposed(
        world.lines(A, ("GROCER TWO", -10000, 6)), world.lines(B, ("FROMCHECK ONE", 10000, 6))
    )
    world.assert_queued("FROMCHECK ONE", PENDING)
    world.assert_create("GROCER TWO", FOOD)
    assert world.reservations() == []


def test_a_side_behind_an_approved_line_releases_no_side_that_moves_less(
    world: Ledger,
) -> None:
    """Only B's split represents both movements, with 1.00 to Assets:Pound. An approved line
    there holds it, and A's side, which would move B by 100.00 and not by 101.00, still
    waits."""
    world.configure(currencies={POUND: ("EUR",)})
    world.rules(RULES + rule("to", "FROMB", B) + split_rule("parts", "PARTS", POUND, A))
    world.proposed(world.lines(POUND, ("GROCER ONE", 100, 5), currency="EUR"))
    world.approve_one("GROCER ONE")
    world.proposed(
        world.lines(B, ("PARTS ONE", -10100, 5)), world.lines(A, ("FROMB ONE", 10000, 5))
    )
    world.assert_queued("PARTS ONE", PENDING)
    world.assert_queued("FROMB ONE", PENDING)
    assert world.reservations() == []


@pytest.mark.parametrize(
    ("later", "reason"),
    [
        ((("FROMCHECK X", 9000, 9),), DISAGREE),
        ((("FROMCHECK X", 9000, 9), ("FROMCHECK Y", 10000, 10)), "ambiguous transfer"),
    ],
)
def test_an_approved_transfer_keeps_its_reservation(
    world: Ledger, later: tuple[tuple[str, int, int], ...], reason: str
) -> None:
    """Whatever the pairing says of it: it is booked, and its other side is not again."""
    world.rules(RULES + rule("fees", "OTHER", FEES))
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    world.approve_one("TOSAVE ONE")
    approved = world.row("TOSAVE ONE")
    reserved = [(B, 10000, approved["proposal_id"])]
    world.proposed(world.lines(B, ("OTHER ONE", 10000, 6), ("UNKNOWN ONE", 10000, 8)))
    for memo in ("OTHER ONE", "UNKNOWN ONE"):
        world.assert_queued(memo, PENDING)
    assert world.reservations() == reserved

    world.proposed(world.lines(B, *later))
    for memo, _, _ in later:
        world.assert_queued(memo, reason)
    for memo in ("OTHER ONE", "UNKNOWN ONE"):
        world.assert_queued(memo, PENDING)
    assert world.reservations() == reserved
    assert world.row("TOSAVE ONE") == approved


@pytest.mark.parametrize("approved", [False, True])
def test_a_transfer_into_a_removed_source_reserves_its_line(
    world: Ledger, approved: bool
) -> None:
    world.proposed(
        world.lines(A, ("TOSAVE ONE", -10000, 5)), world.lines(B, ("GROCER ONE", -100, 5))
    )
    if approved:
        world.approve_one("TOSAVE ONE")
    world.configure(A, MULTI, POUND)
    world.proposed(world.lines(A, ("GROCER TWO", -700, 6)))
    assert world.reservations() == [(B, 10000, world.proposal("TOSAVE ONE"))]


def test_an_approved_row_of_a_removed_source_reserves_nothing(world: Ledger) -> None:
    world.proposed(world.lines(A, ("TOSAVE ONE", -10000, 5)))
    world.approve_one("TOSAVE ONE")
    world.configure(B, MULTI, POUND)
    world.rules(rule("fees", "OTHER", FEES))
    world.proposed(world.lines(B, ("OTHER ONE", 10000, 6)))
    world.assert_queued("OTHER ONE", NOT_BOOKABLE)
    assert world.reservations() == []


@pytest.mark.parametrize("since", ["as it was", "narrowed", "removed"])
@pytest.mark.parametrize(("typed", "other"), [(MULTI, "USD"), (POUND, "GBP")])
def test_an_account_typed_over_to_other_currencies_reserves_nothing(
    world: Ledger, typed: str, other: str, since: str
) -> None:
    """Two currencies, the line's among them, or one that is not the line's. Staging still
    knows the other one where the configuration lists only the line's, or not the source."""
    world.proposed(
        world.lines(A, ("GROCER ONE", -10000, 5)),
        world.lines(typed, ("UNKNOWN ONE", -100, 1), currency=other),
    )
    world.approve_before_the_gate("GROCER ONE", typed)
    if since == "narrowed":
        world.configure(currencies={typed: ("EUR",)})
    elif since == "removed":
        world.configure(A, B)
    world.proposed(world.lines(B, ("GROCER TWO", -100, 6)))
    assert world.reservations() == []


def test_an_approved_line_of_a_source_of_two_currencies_reserves_nothing(
    world: Ledger,
) -> None:
    """The currencies of its own account count, not only those of the one it posts into."""
    world.proposed(world.lines(MULTI, ("FROMCHECK ONE", -10000, 5)))
    world.approve_before_the_gate("FROMCHECK ONE")
    assert world.row("FROMCHECK ONE")["approved_account"] == A
    world.proposed(world.lines(A, ("UNKNOWN ONE", 10000, 6)))
    world.assert_queued("UNKNOWN ONE", NOT_BOOKABLE)
    assert world.reservations() == []


def test_a_split_the_user_approved_is_what_reserves(world: Ledger) -> None:
    world.rules(split_rule("parts", "PARTS", FEES, B) + rule("fees", "OTHER", FEES))
    world.proposed(world.lines(A, ("PARTS ONE", -10000, 5)))
    world.approve_one("PARTS ONE")
    world.proposed(world.lines(B, ("OTHER ONE", 9900, 6)))
    world.assert_queued("OTHER ONE", PENDING)
    assert world.reservations() == [(B, 9900, world.proposal("PARTS ONE"))]


# --- 12 and 13. the result does not depend on the run before ------------------------------


def test_a_dropped_claim_frees_the_entry_in_the_same_run(world: Ledger) -> None:
    world.proposed(world.lines(A, ("TOSAVE ONE", -5000, 5)))
    side = world.applied("TOSAVE ONE")
    entry = world.book(5, (A, -5000), (B, 5000), autobook_id=side)
    lines = world.lines(B, ("LINE X", 5000, 6), ("LINE Y", 6000, 7))
    world.proposed(lines)
    world.assert_matched("LINE X", side)

    world.amend(entry, 5, (A, -6000), (B, 6000), autobook_id=side)
    world.proposed(lines)
    world.assert_matched("LINE Y", side)
    row = world.row("LINE X")
    assert (row["matched_entry"], row["match_source"]) == (None, None)


def test_a_second_entry_makes_both_lines_ambiguous(world: Ledger) -> None:
    world.book(10, (A, -1000), (FOOD, 1000), narration="first")
    first = world.lines(A, ("GROCER X", -1000, 10))
    world.proposed(first)
    world.assert_matched("GROCER X", world.content_hash("first"))

    world.book(11, (A, -1000), (FOOD, 1000), narration="second")
    second = world.lines(A, ("GROCER Y", -1000, 11))

    def found() -> dict[str, tuple[Any, ...]]:
        columns = ("disposition", "queue_reason", "matched_entry", "proposed_account")
        return {memo: tuple(row[c] for c in columns) for memo, row in world.rows().items()}

    expected = {memo: ("queue", AMBIGUOUS, None, FOOD) for memo in ("GROCER X", "GROCER Y")}
    world.proposed(second)
    assert found() == expected
    before = world.unchanged()
    world.proposed(second)
    assert world.unchanged() == before

    world.store.unlink()
    world.proposed(first, second)
    assert found() == expected


def test_a_configured_currency_no_ledger_can_name_does_not_stop_the_search(
    world: Ledger,
) -> None:
    """The configuration takes "X." as a currency, and the `existing` request does not."""
    world.configure(currencies={MULTI: ("EUR", "X.")})
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))
    world.assert_create("GROCER ONE", FOOD)


def test_an_amount_no_line_can_answer_reserves_nothing(world: Ledger) -> None:
    """The other side of the smallest amount staging holds is one it cannot hold."""
    world.proposed(world.lines(A, ("TOSAVE ONE", -(2**63), 5)))
    world.assert_create("TOSAVE ONE", B)
    assert world.reservations() == []


def test_a_line_on_the_calendar_s_last_day_is_searched(world: Ledger) -> None:
    path = Path(world.lines(A, ("GROCER LATE", -1000, 5)))
    content = path.read_bytes().replace(b"202601", b"999912")
    path.write_bytes(content.replace(b"99991205", b"99991231"))
    world.proposed(str(path))
    assert world.row("GROCER LATE")["post_date"] == "9999-12-31"


# --- 14. a ledger that cannot be searched ------------------------------------------------


def test_the_ledger_is_asked_only_for_what_a_row_needs(
    world: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So one that cannot be searched refuses no run that needs no search."""
    reader = importlib.import_module("autobook.book.reader")
    existing = reader.Reading.existing
    asked: list[Any] = []

    def answered(reading: Any, request: Any) -> Any:
        asked.append(request)
        return existing(reading, request)

    monkeypatch.setattr(reader.Reading, "existing", answered)
    # No amount to search for, a source the search does not decide, and no create to screen.
    statement = world.lines(A, ("NOTICE", 0, 5))
    world.proposed(statement, world.lines(MULTI, ("UNKNOWN ONE", -1000, 5)))
    assert not [request for request in asked if request.searches or request.screen_windows]

    # No row the search could decide at all: approved ones, and a trade line.
    asked.clear()
    world.sql("UPDATE proposals SET status = 'approved', approved_account = ?", FOOD)
    world.proposed(statement)
    world.rules(RULES + trade("broker", A))
    world.proposed(world.lines(A, ("SECURITIES BUY", -1000, 6)))
    assert asked == []

    world.proposed(world.lines(A, ("GROCER ONE", -1000, 7)))
    assert asked[0].searches


@pytest.mark.parametrize("call", ["search", "screen"])
@pytest.mark.parametrize("error", [decimal.Inexact, decimal.Rounded, TypeError])
def test_a_ledger_that_cannot_be_searched_refuses_the_run(
    world: Ledger, monkeypatch: pytest.MonkeyPatch, error: type[Exception], call: str
) -> None:
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))
    before = world.snapshot()
    quoted = "GROCER SECRET Jane Doe Assets:Checking 1234.56"
    asked = _fail_the_ledger(monkeypatch, error(quoted), call)

    result = world.propose(world.lines(A, ("GROCER TWO", -123456, 6)))

    assert asked, "the ledger was not asked"
    assert (result.code, result.out) == (2, "")
    assert "the ledger cannot be searched" in result.err
    for part in ("SECRET", "Jane", "Doe", "Checking", "1234", "GROCER", "Traceback"):
        assert part not in result.err, part
    assert world.snapshot() == before


@pytest.mark.parametrize("error", [RuntimeError, ValueError, decimal.InvalidOperation])
def test_another_failure_of_the_search_is_not_caught(
    world: Ledger, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    world.proposed(world.lines(A, ("GROCER ONE", -1000, 5)))
    before = world.snapshot()
    _fail_the_ledger(monkeypatch, error("synthetic"), "screen")
    with pytest.raises(error, match="synthetic"):
        world.propose(world.lines(A, ("GROCER TWO", -200, 6)))
    assert world.snapshot() == before


def _fail_the_ledger(
    monkeypatch: pytest.MonkeyPatch, error: Exception, call: str
) -> list[object]:
    """Make ``Reading.existing`` raise ``error`` for the search's request or the screen's;
    what it was asked when it raised."""
    reader = importlib.import_module("autobook.book.reader")
    existing = reader.Reading.existing
    asked: list[object] = []

    def failing(reading: Any, request: Any) -> Any:
        if request.searches if call == "search" else request.screen_windows:
            asked.append(request)
            raise error
        return existing(reading, request)

    monkeypatch.setattr(reader.Reading, "existing", failing)
    return asked
