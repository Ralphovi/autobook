"""The correlator's ``match_existing`` search, and the claims it takes off the ledger.

Design: proposal 0005 sections 8.2 (the search and claims), 7 (multi-currency sources),
11.3 (bookmarks and postings in transit) and 18.1 (trade evidence). Lines are admitted
from synthetic OFX by ``autobook propose``, their statuses are set through the store, and
the ``existing`` contract is built by the reader from a synthetic ledger, all in
``tmp_path``.

Only modules that exist without the search are imported at module scope or in a fixture,
so each case fails in its own body where the search is missing.
"""

from __future__ import annotations

import dataclasses
import datetime
import os
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from autobook import cli, staging
from autobook.book import reader
from autobook.contracts import ExistingContract, ExistingRequest, ExistingSearch
from autobook.pipeline import correlator, decide, review_parser
from tests.fixtures.synthetic import ofx_builder as b

CHECKING = "Assets:Checking"
SAVINGS = "Assets:Savings"
TRAVEL = "Assets:Travel"  # its statements come in EUR and in USD
FOOD = "Expenses:Food"
CLEARING = "Assets:Broker:Clearing"

DAY = datetime.date(2026, 3, 10)

# Checking also allows USD, so that only the search tells the two currencies apart.
HEADER = """\
option "operating_currency" "EUR"
2020-01-01 open Assets:Checking EUR,USD
2020-01-01 open Assets:Savings EUR
2020-01-01 open Assets:Travel EUR,USD
2020-01-01 open Assets:Broker:Clearing
2020-01-01 open Expenses:Food
"""

CONFIG = """\
[ledger]
main = "ledger.beancount"
owned = "autobook.beancount"

[[sources]]
account = ["Assets", "Checking"]
kind = "bank"
bankid = "111000"
acctid = "ACCT-0001"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Assets", "Savings"]
kind = "bank"
bankid = "222000"
acctid = "ACCT-0002"
accttype = "SAVINGS"
ids = "synthesised"
currencies = ["EUR"]

[[sources]]
account = ["Assets", "Travel"]
kind = "bank"
bankid = "333000"
acctid = "ACCT-0003"
accttype = "CHECKING"
ids = "synthesised"
currencies = ["EUR", "USD"]
"""

BANKS: dict[str, dict[str, Any]] = {
    CHECKING: {"bankid": "111000", "acctid": "ACCT-0001", "accttype": "CHECKING"},
    SAVINGS: {"bankid": "222000", "acctid": "ACCT-0002", "accttype": "SAVINGS"},
    TRAVEL: {"bankid": "333000", "acctid": "ACCT-0003", "accttype": "CHECKING"},
}

AMBIGUOUS = "ambiguous match"
DUPLICATE_ID = "the entry's autobook-id is on more than one entry"
MULTI_CURRENCY = "the source account has more than one currency"
UNVERIFIED = "the entry is claimed by an unverified row"
SOME_ID = "AB-" + "0" * 26  # an `autobook-id` of no staged row
HELD_STATUSES = ("pending", "approved", "unverified", "applied")
RELEASED_STATUSES = ("skipped", "rejected")


def day(offset: int = 0) -> datetime.date:
    return DAY + datetime.timedelta(days=offset)


def entry(
    *postings: str,
    on: datetime.date = DAY,
    autobook_id: str | None = None,
    narration: str = "synthetic entry",
) -> str:
    meta = "" if autobook_id is None else f'  autobook-id: "{autobook_id}"\n'
    return f'{on} * "{narration}"\n{meta}' + "".join(f"  {p}\n" for p in postings)


def spent(
    cents_text: str = "42.90", *, source: str = CHECKING, currency: str = "EUR", **kw: Any
) -> str:
    """A payment of ``cents_text`` out of ``source``."""
    return entry(
        f"{source}  -{cents_text} {currency}", f"{FOOD}  {cents_text} {currency}", **kw
    )


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """``propose`` leaves descriptor 1 on standard error; put it back."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


class World:
    """A ledger, a configuration and a staging store in ``tmp_path``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.files = 0
        self.ledger = root / "ledger.beancount"
        self.ledger.write_text(HEADER, encoding="utf-8")
        self.config = root / "config.toml"
        self.config.write_text(CONFIG, encoding="utf-8")

    def write(self, *entries: str) -> None:
        self.ledger.write_text(HEADER + "".join(entries), encoding="utf-8")

    def sql(self, query: str, *values: Any) -> list[tuple[Any, ...]]:
        db = sqlite3.connect(self.root / "autobook" / "staging.sqlite3")
        try:
            with db:
                return list(db.execute(query, values))
        finally:
            db.close()

    def stage(
        self,
        *lines: tuple[datetime.date, str],
        source: str = CHECKING,
        currency: str = "EUR",
    ) -> list[str]:
        """Admit one statement of ``source`` in ``currency`` with these (date, amount)
        lines; their proposal IDs, in the order given."""
        self.files += 1
        txns = [
            b.Txn(
                f"T-{self.files}-{n}",
                f"{on:%Y%m%d}",
                amount,
                memo=f"synthetic line {self.files}-{n}",
            )
            for n, (on, amount) in enumerate(lines)
        ]
        statement = b.Stmt(
            start="20260301", end="20260331", curdef=currency, txns=txns, **BANKS[source]
        )
        path = self.root / f"statement-{self.files}.ofx"
        path.write_bytes(b.ofx(statement))
        assert cli.main(["propose", "--config", str(self.config), str(path)]) == 0
        staged = self.sql(
            "SELECT p.proposal_id FROM statement_lines l JOIN proposals p"
            " ON p.source_account = l.source_account AND p.line_key = l.line_key"
            " WHERE l.source_account = ? AND p.statement_checksum = l.statement_checksum"
            " AND l.statement_checksum ="
            "  (SELECT statement_checksum FROM statement_lines ORDER BY rowid DESC LIMIT 1)"
            " ORDER BY l.ordinal",
            source,
        )
        assert len(staged) == len(lines)
        return [row[0] for row in staged]

    def set(self, proposal_id: str, *, disposition: str | None = None, **columns: Any) -> None:
        """Set a row's decision columns through the store."""
        store = staging.open_store()
        try:
            with store.transaction():
                held = store.proposals([proposal_id])[proposal_id].columns
                store.decide_row(proposal_id, dataclasses.replace(held, **columns))
        finally:
            store.close()
        if disposition is not None:  # no method of the store writes it yet
            self.sql(
                "UPDATE proposals SET disposition = ? WHERE proposal_id = ?",
                disposition,
                proposal_id,
            )

    def claims(self) -> list[tuple[str, str, str, str]]:
        store = staging.open_store()
        try:
            return store.claims()
        finally:
            store.close()

    def records(self, *ids: str) -> list[staging.ProposalRecord]:
        store = staging.open_store()
        try:
            found = store.proposals(ids)
        finally:
            store.close()
        return [found[i] for i in ids]

    def reading(self) -> reader.Reading:
        accounts = tuple(tuple(name.split(":")) for name in BANKS)
        reading = reader.read(self.ledger, accounts)
        assert reading.errors == ()
        return reading

    def existing(
        self,
        records: list[staging.ProposalRecord],
        *,
        days: tuple[int, int] = (5, 5),
        clearing: tuple[str, ...] = (),
    ) -> ExistingContract:
        """The ``existing`` contract for the lines' windows, of ``days`` before and after.
        It takes no search for an amount of zero."""
        before, after = (datetime.timedelta(days=n) for n in days)
        searches = tuple(
            ExistingSearch(
                tuple(r.source_account.split(":")),
                r.currency,
                r.amount,
                r.post_date - before,
                r.post_date + after,
            )
            for r in records
            if r.amount != 0
        )
        existing = self.reading().existing(
            ExistingRequest(
                searches=searches,
                screen_windows=(),
                clearing_accounts=tuple(tuple(name.split(":")) for name in clearing),
                settlement_accounts=(),
                known_currencies=("EUR", "USD"),
                settlement_windows=(),
                balance_queries=(),
            )
        )
        # A directive that does not count would let a bookmark test pass for no reason.
        assert existing.invalid_bookmarks == ()
        return existing

    def search(
        self,
        *ids: str,
        unverified: tuple[str, ...] | None = None,
        multi: tuple[str, ...] = (),
        days: tuple[int, int] = (5, 5),
        clearing: tuple[str, ...] = (),
    ) -> dict[str, tuple[str | None, str | None, str | None]]:
        """``match_existing`` over the rows ``ids``: for each, its disposition, claim key
        and queue reason. ``unverified`` is what staging holds, unless given."""
        records = self.records(*ids)
        existing = self.existing(records, days=days, clearing=clearing)
        claims = self.claims()
        if unverified is None:
            held = self.sql("SELECT proposal_id FROM proposals WHERE status = 'unverified'")
            unverified = tuple(row[0] for row in held)
        lines = [
            correlator.Line(r.proposal_id, r.source_account, r.post_date, r.amount, r.currency)
            for r in records
        ]
        results = correlator.match_existing(
            lines, existing, claims, set(unverified), set(multi)
        )
        return {
            proposal: (found.disposition, found.claim_key, found.queue_reason)
            for proposal, found in results.items()
        }

    def only_key(self, proposal_id: str) -> str:
        """The claim key of the one candidate the reader finds for the line."""
        (result,) = self.existing(self.records(proposal_id)).candidates
        (candidate,) = result.candidates
        return str(candidate.claim_key)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return World(tmp_path)


def matched(key: str) -> tuple[str, str, None]:
    return ("match_existing", key, None)


def queued(reason: str) -> tuple[str, None, str]:
    return ("queue", None, reason)


NO_MATCH = (None, None, None)


# --- one candidate, none, several ---------------------------------------------------------


@pytest.mark.parametrize("offset", [-5, 0, 5])
def test_one_hand_written_entry_in_the_window_is_matched_by_its_content_hash(
    world: World, offset: int
) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent(on=day(offset)))
    (result,) = world.existing(world.records(line)).candidates
    (candidate,) = result.candidates

    assert world.search(line) == {line: matched(candidate.content_hash)}


@pytest.mark.parametrize("offset", [-6, 6])
def test_a_line_with_no_candidate_gets_no_match(world: World, offset: int) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    # One day outside the window, and the caller asked for a wider one.
    world.write(spent(on=day(offset)))

    assert world.search(line, days=(8, 8)) == {line: NO_MATCH}


def test_two_such_entries_are_an_ambiguous_match(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent(narration="one"), spent(on=day(1), narration="two"))

    assert world.search(line) == {line: queued(AMBIGUOUS)}


@pytest.mark.parametrize(("days", "offset"), [((5, 4), 5), ((4, 5), -5)])
def test_a_contract_that_does_not_cover_a_lines_window_is_refused(
    world: World, days: tuple[int, int], offset: int
) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent(on=day(offset)))
    records = world.records(line)
    narrow = world.existing(records, days=days)
    (record,) = records
    asked = correlator.Line(line, CHECKING, DAY, record.amount, "EUR")

    # Not "no match": the entry five days off was never asked for.
    with pytest.raises(ValueError, match="window"):
        correlator.match_existing([asked], narrow, [], set(), set())


def test_each_line_reads_the_answer_to_its_own_search(world: World) -> None:
    # Each of the last four differs from the first in one thing that a search asks for: the
    # amount, the date, the currency, the account. Every line has an entry of its own.
    lines = [
        *world.stage((DAY, "-42.90"), (DAY, "-7.00"), (day(15), "-42.90"), source=TRAVEL),
        *world.stage((DAY, "-42.90"), source=TRAVEL, currency="USD"),
        *world.stage((DAY, "-42.90")),
    ]
    world.write(
        spent(source=TRAVEL),
        spent("7.00", source=TRAVEL),
        spent(source=TRAVEL, on=day(15)),
        spent(source=TRAVEL, currency="USD"),
        spent(),
    )
    keys = {line: world.only_key(line) for line in lines}
    assert len(set(keys.values())) == len(lines)

    # Whichever search the contract answers first.
    for order in (lines, lines[::-1]):
        assert world.search(*order) == {line: matched(keys[line]) for line in lines}


def test_a_line_of_zero_gets_no_match(world: World) -> None:
    line, nil = world.stage((DAY, "-42.90"), (DAY, "0.00"))
    world.write(spent())

    # The contract takes no search for it, and the other line is answered all the same.
    assert world.search(line, nil) == {line: matched(world.only_key(line)), nil: NO_MATCH}


# --- the second side of a transfer --------------------------------------------------------


def _transfer(world: World, status: str) -> tuple[str, str, str, str]:
    """A's line created a transfer, B has two lines of its amount and A a second one."""
    created, second_a = world.stage((DAY, "-100.00"), (day(1), "-100.00"))
    first_b, second_b = world.stage((day(1), "100.00"), (day(2), "100.00"), source=SAVINGS)
    world.set(created, status=status, disposition="create")
    world.write(
        entry(f"{CHECKING}  -100.00 EUR", f"{SAVINGS}  100.00 EUR", autobook_id=created)
    )
    return created, second_a, first_b, second_b


def test_a_transfers_second_side_matches_the_created_entry_exactly_once(world: World) -> None:
    created, second_a, first_b, second_b = _transfer(world, "applied")

    # Passed latest first: the search has its own order.
    assert world.search(second_b, first_b, second_a) == {
        first_b: matched(created),
        second_b: NO_MATCH,
        second_a: NO_MATCH,  # the creator claims the entry for A
    }


def test_a_transfers_second_side_waits_for_an_unverified_first_side(world: World) -> None:
    created, second_a, first_b, _ = _transfer(world, "unverified")

    # A's second line waits too: "no match" would let it be created beside a write that
    # nobody has validated.
    assert world.search(first_b, second_a) == {
        first_b: queued(UNVERIFIED),
        second_a: queued(UNVERIFIED),
    }
    # The row that wrote the entry still finds it.
    assert world.search(created) == {created: matched(created)}


def test_both_sides_of_a_hand_written_transfer_match_it_in_one_call(world: World) -> None:
    (paid,) = world.stage((DAY, "-100.00"))
    (received,) = world.stage((day(1), "100.00"), source=SAVINGS)
    world.write(entry(f"{CHECKING}  -100.00 EUR", f"{SAVINGS}  100.00 EUR"))
    key = world.only_key(paid)

    # The first claims the entry for its own account only.
    assert world.search(paid, received) == {paid: matched(key), received: matched(key)}


# --- the currency -------------------------------------------------------------------------


def test_the_same_number_in_another_currency_is_not_a_candidate(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent(currency="USD"))

    assert world.search(line) == {line: NO_MATCH}


# --- another row's claim ------------------------------------------------------------------


def _claimed(
    world: World, status: str, *, source: str = CHECKING, on: datetime.date = DAY
) -> tuple[str, str]:
    """A line of checking and, in ``source``, another row that matched its candidate."""
    if source == CHECKING:
        line, other = world.stage((on, "-42.90"), (day(20), "-42.90"))
    else:
        (line,) = world.stage((on, "-42.90"))
        (other,) = world.stage((day(20), "-42.90"), source=source)
    world.write(spent())
    key = world.only_key(line)
    world.set(other, status=status, matched_entry=key, match_source="search")
    return line, key


@pytest.mark.parametrize("status", ["pending", "approved", "applied"])
def test_an_entry_another_row_of_the_account_claims_is_not_a_candidate(
    world: World, status: str
) -> None:
    line, _ = _claimed(world, status)

    assert world.search(line) == {line: NO_MATCH}


@pytest.mark.parametrize("status", RELEASED_STATUSES)
def test_a_skipped_or_rejected_row_claims_nothing(world: World, status: str) -> None:
    line, key = _claimed(world, status)

    assert world.search(line) == {line: matched(key)}


def test_another_accounts_claim_does_not_take_the_entry(world: World) -> None:
    line, key = _claimed(world, "pending", source=SAVINGS)

    assert world.search(line) == {line: matched(key)}


def test_a_claim_in_another_currency_does_not_take_the_entry(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"), source=TRAVEL)
    (other,) = world.stage((DAY, "46.00"), source=TRAVEL, currency="USD")
    world.write(entry(f"{TRAVEL}  -42.90 EUR @@ 46.00 USD", f"{TRAVEL}  46.00 USD"))
    key = world.only_key(other)
    world.set(other, status="applied", matched_entry=key, match_source="chosen")
    assert world.claims() == [(TRAVEL, "USD", key, other)]

    # The entry is still the line's one candidate, which it may not take automatically.
    assert world.search(line) == {line: queued("the entry moves more than one currency")}


@pytest.mark.parametrize("status", HELD_STATUSES)
def test_a_row_never_excludes_or_holds_its_own_candidate(world: World, status: str) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    world.set(line, status=status, matched_entry=key, match_source="search")

    assert world.search(line) == {line: matched(key)}


def test_an_unverified_creator_finds_the_entry_it_wrote(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.set(line, status="unverified", disposition="create")
    world.write(spent(autobook_id=line))
    assert world.claims() == [(CHECKING, "EUR", line, line)]

    assert world.search(line) == {line: matched(line)}


def test_an_identical_copy_of_a_claimed_entry_is_ambiguous_not_absent(world: World) -> None:
    line, _ = _claimed(world, "pending")
    # Two entries no field tells apart share one identity, and one row claims it.
    world.write(spent(), spent())

    assert world.search(line) == {line: queued(AMBIGUOUS)}


def test_an_entry_matched_by_its_hash_stays_claimed_once_it_has_an_id(world: World) -> None:
    line, key = _claimed(world, "pending")
    gained = staging.new_proposal_id()
    world.write(spent(autobook_id=gained))
    assert world.only_key(line) == gained != key

    assert world.search(line) == {line: NO_MATCH}


def test_a_row_with_two_claims_on_one_entry_is_counted_once(world: World) -> None:
    first, line, holder = world.stage((DAY, "-42.90"), (day(5), "-42.90"), (day(12), "-42.90"))
    # `line` can see both entries, the other two rows only the one they match.
    world.write(spent(on=day(1)), spent(on=day(9), narration="twice"))
    world.set(
        first, status="pending", matched_entry=world.only_key(first), match_source="search"
    )
    world.set(
        holder, status="pending", matched_entry=world.only_key(holder), match_source="search"
    )
    # The first entry gains an ID and moves nowhere, so `first` matches it by that ID and
    # then holds it twice. The other one is written a second time, beside a free one.
    gained = staging.new_proposal_id()
    world.write(
        spent(on=day(1), autobook_id=gained),
        spent(on=day(9), narration="twice"),
        spent(on=day(9), narration="twice"),
        spent(on=day(8), narration="free"),
    )

    assert world.search(line) == {line: queued(AMBIGUOUS)}
    assert world.search(first, line) == {first: matched(gained), line: queued(AMBIGUOUS)}


def test_a_row_with_two_claims_on_one_entry_takes_no_identical_one(world: World) -> None:
    first, line = world.stage((DAY, "-42.90"), (day(1), "-42.90"))
    world.write(spent())
    world.set(
        first, status="pending", matched_entry=world.only_key(first), match_source="search"
    )
    # The entry gains an ID, and `line` holds another that differs from it only in its ID.
    gained, own = staging.new_proposal_id(), staging.new_proposal_id()
    world.set(line, status="pending", matched_entry=own, match_source="search")
    world.write(spent(autobook_id=gained), spent(autobook_id=own))

    assert world.search(first, line) == {first: matched(gained), line: matched(own)}


def test_a_second_claim_on_one_entry_does_not_hide_a_copy_of_another(world: World) -> None:
    line, *others = world.stage(
        (DAY, "-42.90"), (day(18), "-42.90"), (day(19), "-42.90"), (day(20), "-42.90")
    )
    one, two = spent(narration="one"), spent(narration="two")
    keys = []
    for written in (one, two):
        world.write(written)
        keys.append(world.only_key(line))
    # Two rows on "one", one row on "two", which is written twice.
    for other, key in zip(others, (keys[0], keys[0], keys[1]), strict=True):
        world.set(other, status="pending", matched_entry=key, match_source="search")
    world.write(one, two, two)

    assert world.search(line) == {line: queued(AMBIGUOUS)}


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param(lambda creator: (spent(autobook_id=creator), spent()), id="one by ID"),
        pytest.param(lambda _: (spent(), spent()), id="both by the hash"),
    ],
)
def test_two_rows_claims_do_not_account_for_two_identical_entries(
    world: World, entries: Callable[[str], tuple[str, ...]]
) -> None:
    line, creator, other = world.stage((DAY, "-42.90"), (day(1), "-42.90"), (day(2), "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    written = entries(creator)
    if "autobook-id" in written[0]:
        world.set(creator, status="applied", disposition="create")
    else:
        world.set(creator, status="pending", matched_entry=key, match_source="search")
    world.set(other, status="pending", matched_entry=key, match_source="search")
    world.write(*written)

    # The hash is that of both entries, so both rows may hold the same one.
    assert world.search(line) == {line: queued(AMBIGUOUS)}


def test_identical_entries_that_rows_claim_by_id_are_all_taken(world: World) -> None:
    line, one, two, other = world.stage(*((day(n), "-42.90") for n in range(4)))
    world.write(spent())
    key = world.only_key(line)
    for creator in (one, two):
        world.set(creator, status="applied", disposition="create")
    world.write(spent(autobook_id=one), spent(autobook_id=two))
    assert world.search(line) == {line: NO_MATCH}

    # A claim by their hash is on one of the two, so it changes nothing.
    world.set(other, status="pending", matched_entry=key, match_source="search")
    assert world.search(line) == {line: NO_MATCH}


# --- two lines of one call ----------------------------------------------------------------


@pytest.mark.parametrize(("source", "currency"), [(CHECKING, "EUR"), (TRAVEL, "USD")])
def test_the_earlier_post_date_wins_whatever_the_proposal_ids(
    world: World, source: str, currency: str
) -> None:
    # The later-dated line comes first in the statement, so the two orders disagree.
    later, earlier = world.stage(
        (day(1), "-42.90"), (DAY, "-42.90"), source=source, currency=currency
    )
    assert later < earlier
    world.write(spent(source=source, currency=currency))
    key = world.only_key(earlier)

    for order in ((earlier, later), (later, earlier)):
        assert world.search(*order) == {earlier: matched(key), later: NO_MATCH}


def test_on_one_post_date_the_lower_proposal_id_wins(world: World) -> None:
    lower, higher = sorted(world.stage((DAY, "-42.90"), (DAY, "-42.90")))
    world.write(spent())
    key = world.only_key(lower)

    for order in ((lower, higher), (higher, lower)):
        assert world.search(*order) == {lower: matched(key), higher: NO_MATCH}


@pytest.mark.parametrize("status", RELEASED_STATUSES)
def test_a_skipped_or_rejected_line_claims_the_entry_it_finds(
    world: World, status: str
) -> None:
    first, second = world.stage((DAY, "-42.90"), (day(1), "-42.90"))
    world.write(spent())
    key = world.only_key(first)
    world.set(first, status=status, matched_entry=key, match_source="search")
    assert world.claims() == []

    # Its old claim is released, and it finds the entry again: a match to propose, which
    # leaves nothing for the second line. One entry never answers for two payments.
    assert world.search(first, second) == {first: matched(key), second: NO_MATCH}


def test_a_repeated_search_keeps_the_match_a_row_already_has(world: World) -> None:
    earlier, later = world.stage((DAY, "-42.90"), (day(1), "-42.90"))
    one, two = spent(narration="one"), spent(narration="two")
    keys = []
    for written in (one, two):
        world.write(written)
        keys.append(world.only_key(later))
    world.set(later, status="pending", matched_entry=keys[0], match_source="search")
    world.write(one, two)

    # Both lines see both entries, and the one searched first leaves the claimed one alone.
    assert world.search(earlier, later) == {earlier: matched(keys[1]), later: matched(keys[0])}


def test_a_stored_claim_stands_until_the_caller_records_another(world: World) -> None:
    first, second = world.stage((DAY, "-42.90"), (day(5), "-42.90"))
    # The entry `first` matched was given a date that only `second` still reaches, and
    # `first` finds another one.
    moved = staging.new_proposal_id()
    world.set(first, status="pending", matched_entry=moved, match_source="search")
    world.write(spent(on=day(-1)), spent(on=day(8), autobook_id=moved))

    # The search writes nothing, so its row still refers to the old one.
    assert world.search(first, second) == {
        first: matched(world.only_key(first)),
        second: NO_MATCH,
    }


def test_two_rows_on_one_entry_do_not_both_get_an_identical_one(world: World) -> None:
    creator, other = world.stage((DAY, "-42.90"), (day(1), "-42.90"))
    world.write(spent())
    key = world.only_key(other)
    # `decide` can still let a second row match the entry a row created (#229), and the
    # ledger has another entry that differs from it only in having no ID.
    world.set(creator, status="applied", disposition="create")
    world.set(other, status="pending", matched_entry=creator, match_source="chosen")
    world.write(spent(autobook_id=creator), spent())

    # Each finds the created entry claimed by the other, and only one gets the second.
    assert world.search(creator, other) == {creator: matched(key), other: queued(AMBIGUOUS)}


def test_a_queued_line_claims_nothing(world: World) -> None:
    first, second = world.stage((DAY, "-42.90"), (day(6), "-42.90"))
    world.write(spent(narration="one"), spent(on=day(3), narration="two"))

    # `second` reaches only one of the two entries that `first` cannot choose between.
    assert world.search(first, second) == {
        first: queued(AMBIGUOUS),
        second: matched(world.only_key(second)),
    }


# --- the fail-closed holds ----------------------------------------------------------------


def test_an_autobook_id_two_entries_carry_holds_the_match(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    copied = staging.new_proposal_id()
    # The second carries the ID far from the line: only `ids` counts it.
    world.write(spent(autobook_id=copied), spent("7.00", on=day(19), autobook_id=copied))

    assert world.search(line) == {line: queued(DUPLICATE_ID)}


@pytest.mark.parametrize(
    ("original", "copy_on"),
    [
        pytest.param(spent, 6, id="the original is outside the window"),
        pytest.param(
            lambda **kw: spent("10.00", **kw), 1, id="the original has another amount"
        ),
        pytest.param(spent, 1, id="both are candidates"),
    ],
)
def test_a_copied_entry_does_not_hide_behind_the_originals_claim(
    world: World, original: Callable[..., str], copy_on: int
) -> None:
    creator, line = world.stage((DAY, "-42.90"), (day(copy_on), "-42.90"))
    world.set(creator, status="applied", disposition="create")
    world.write(original(autobook_id=creator), spent(on=day(copy_on), autobook_id=creator))
    assert world.claims() == [(CHECKING, "EUR", creator, creator)]

    # Not "no match": the copy may well be this line, booked by hand.
    assert world.search(line) == {line: queued(DUPLICATE_ID)}


def test_an_entry_an_unverified_row_of_any_account_claims_holds_the_match(
    world: World,
) -> None:
    line, key = _claimed(world, "unverified", source=SAVINGS)

    assert world.search(line) == {line: queued(UNVERIFIED)}
    # The hold is the status, not the claim.
    assert world.search(line, unverified=()) == {line: matched(key)}


@pytest.mark.parametrize("free", [(), ("free",)], ids=["alone", "beside a free entry"])
@pytest.mark.parametrize("how", ["created", "matched"])
def test_an_entry_an_unverified_row_of_the_same_account_claims_holds_the_line(
    world: World, how: str, free: tuple[str, ...]
) -> None:
    beside = [spent(on=day(1), narration=text) for text in free]
    if how == "created":
        other, line = world.stage((DAY, "-42.90"), (day(1), "-42.90"))
        world.set(other, status="unverified", disposition="create")
        world.write(spent(autobook_id=other), *beside)
    else:
        line, _ = _claimed(world, "unverified")
        world.write(spent(), *beside)

    # The claim takes the entry from the candidates, and still the line may not go on to
    # classification: the write or match it stands for is not validated.
    assert world.search(line) == {line: queued(UNVERIFIED)}


def test_the_hold_of_an_unverified_row_outlasts_a_new_id_on_its_entry(world: World) -> None:
    line, _ = _claimed(world, "unverified", source=SAVINGS)
    world.write(spent(autobook_id=staging.new_proposal_id()))

    assert world.search(line) == {line: queued(UNVERIFIED)}


def test_an_entry_that_moves_two_currencies_is_not_matched_automatically(
    world: World,
) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(
        entry(f"{CHECKING}  -42.90 EUR", f"{FOOD}  46.00 USD @@ 42.90 EUR"),
    )

    assert world.search(line) == {line: queued("the entry moves more than one currency")}


def test_a_currency_the_entry_nets_to_zero_is_not_moved(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(
        entry(
            f"{CHECKING}  -42.90 EUR",
            f"{FOOD}  42.90 EUR",
            f"{FOOD}  5.00 USD",
            f"{FOOD}  -5.00 USD",
        )
    )

    assert world.search(line) == {line: matched(world.only_key(line))}


def test_trade_evidence_is_not_matched_automatically(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(entry(f"{CHECKING}  -42.90 EUR", f"{CLEARING}  42.90 EUR"))

    assert world.search(line, clearing=(CLEARING,)) == {
        line: queued("the entry is trade evidence")
    }
    assert world.search(line)[line][0] == "match_existing"


def test_the_first_answer_that_applies_is_given(world: World) -> None:
    line, other = world.stage((DAY, "-42.90"), (day(20), "-42.90"))
    (waiting,) = world.stage((day(20), "-42.90"), source=SAVINGS)
    world.set(waiting, status="unverified", matched_entry=SOME_ID, match_source="search")
    # Three holds apply to `held`: its two currencies, its ID on a second entry, and the
    # claim of an unverified row.
    held = entry(
        f"{CHECKING}  -42.90 EUR", f"{FOOD}  46.00 USD @@ 42.90 EUR", autobook_id=SOME_ID
    )
    copied = spent("7.00", on=day(19), autobook_id=SOME_ID)

    world.write(held, copied, spent())
    assert world.search(line, multi=(CHECKING,)) == {line: queued(MULTI_CURRENCY)}
    assert world.search(line) == {line: queued(AMBIGUOUS)}
    world.write(held, copied)
    assert world.search(line) == {line: queued(DUPLICATE_ID)}
    world.write(held)
    assert world.search(line) == {line: queued(UNVERIFIED)}
    moves_two = queued("the entry moves more than one currency")
    assert world.search(line, unverified=()) == {line: moves_two}
    world.set(other, status="applied", matched_entry=SOME_ID, match_source="chosen")
    assert world.search(line, unverified=()) == {line: NO_MATCH}


# --- a source account with more than one currency -----------------------------------------


@pytest.mark.parametrize(
    ("entries", "claimed", "otherwise"),
    [
        pytest.param(
            (spent(source=TRAVEL),), False, ("match_existing", None), id="one free candidate"
        ),
        pytest.param(
            (spent(source=TRAVEL),), True, (None, None), id="only one another row claims"
        ),
        pytest.param(
            (spent(source=TRAVEL), spent(source=TRAVEL, narration="two")),
            False,
            ("queue", AMBIGUOUS),
            id="several candidates",
        ),
        pytest.param(
            (
                spent(source=TRAVEL, autobook_id=SOME_ID),
                spent("7.00", source=TRAVEL, autobook_id=SOME_ID),
            ),
            False,
            ("queue", DUPLICATE_ID),
            id="an entry with a duplicated ID",
        ),
        pytest.param((), False, (None, None), id="no candidate"),
    ],
)
def test_every_line_of_a_multi_currency_source_is_queued(
    world: World,
    entries: tuple[str, ...],
    claimed: bool,
    otherwise: tuple[str | None, str | None],
) -> None:
    line, other = world.stage((DAY, "-42.90"), (day(20), "-42.90"), source=TRAVEL)
    world.write(*entries)
    if claimed:
        key = world.only_key(line)
        world.set(other, status="pending", matched_entry=key, match_source="search")

    # What the line would get if only another source had more than one currency.
    disposition, _, reason = world.search(line, multi=(CHECKING,))[line]
    assert (disposition, reason) == otherwise
    assert world.search(line, multi=(TRAVEL,)) == {line: queued(MULTI_CURRENCY)}


def test_a_line_of_zero_of_a_multi_currency_source_is_queued_too(world: World) -> None:
    (nil,) = world.stage((DAY, "0.00"), source=TRAVEL)

    assert world.search(nil) == {nil: NO_MATCH}
    assert world.search(nil, multi=(TRAVEL,)) == {nil: queued(MULTI_CURRENCY)}


def test_a_line_of_a_multi_currency_source_needs_no_search(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"), source=TRAVEL)
    (record,) = world.records(line)
    asked = correlator.Line(line, TRAVEL, DAY, record.amount, "EUR")
    unsearched = world.existing([])

    with pytest.raises(ValueError, match="window"):
        correlator.match_existing([asked], unsearched, [], set(), set())
    assert correlator.match_existing([asked], unsearched, [], set(), {TRAVEL}) == {
        line: correlator.MatchResult("queue", queue_reason=MULTI_CURRENCY)
    }


def test_a_line_of_a_multi_currency_source_claims_nothing(world: World) -> None:
    (paid,) = world.stage((DAY, "-100.00"), source=TRAVEL)
    (received,) = world.stage((day(1), "100.00"))
    world.write(entry(f"{TRAVEL}  -100.00 EUR", f"{CHECKING}  100.00 EUR"))
    key = world.only_key(received)
    # The row holds no claim. One it made in the call would hold the entry in every account.
    world.set(paid, status="unverified")
    assert world.claims() == []
    assert world.search(paid, received) == {paid: matched(key), received: queued(UNVERIFIED)}

    # The line of the other source is answered as if it were alone.
    assert world.search(paid, received, multi=(TRAVEL,)) == {
        paid: queued(MULTI_CURRENCY),
        received: matched(key),
    }


# --- the claim lookup ---------------------------------------------------------------------


def _refuses_a_second_claim(world: World, holder: str, taker: str, key: str) -> None:
    """``decide``'s record step refuses ``taker`` the entry ``holder`` claims."""
    review_id = staging.new_ulid()
    store = staging.open_store()
    try:
        with store.transaction():
            shown = {
                holder: {"row_id": "r1", "revision": 0},
                taker: {"row_id": "r2", "revision": 0},
            }
            store.record_review(review_id, shown, {}, {})
        taking = review_parser.Decision(
            taker, "match", match=review_parser.MatchChoice(None, key, "0" * 64)
        )
        with store.transaction():
            facts = decide.load_facts(store, review_id, world.reading().coa())
            with pytest.raises(review_parser.ReviewFileError, match="already claims"):
                decide.record(store, facts, [taking])
    finally:
        store.close()


@pytest.mark.parametrize(
    ("status", "disposition"),
    [
        ("applied", "create"),
        ("unverified", "create"),
        ("applied", "create_split"),
        ("unverified", "create_split"),
    ],
)
def test_the_claims_include_the_entry_a_row_created(
    world: World, status: str, disposition: str
) -> None:
    creator, second = world.stage((DAY, "-42.90"), (day(1), "-42.90"))
    world.set(creator, status=status, disposition=disposition)

    assert world.claims() == [(CHECKING, "EUR", creator, creator)]
    _refuses_a_second_claim(world, creator, second, creator)


@pytest.mark.parametrize("disposition", ["queue", "match_existing"])
@pytest.mark.parametrize(
    "saved",
    [
        {"approved_account": FOOD},
        {"approved_splits": staging.dump_splits([(("Expenses", "Food"), 4290)])},
    ],
    ids=["account", "splits"],
)
def test_a_row_the_user_made_a_create_claims_its_entry_too(
    world: World, disposition: str, saved: dict[str, str]
) -> None:
    # `decide` saves the destination and leaves the disposition as it was.
    creator, second = world.stage((DAY, "-42.90"), (day(1), "-42.90"))
    world.set(creator, status="applied", disposition=disposition, **saved)

    assert world.claims() == [(CHECKING, "EUR", creator, creator)]
    _refuses_a_second_claim(world, creator, second, creator)


def test_a_create_that_wrote_nothing_yet_claims_nothing(world: World) -> None:
    ids = world.stage(*((day(n), "-42.90") for n in range(4)))
    for proposal, status in zip(
        ids, ("pending", "approved", "skipped", "rejected"), strict=True
    ):
        world.set(proposal, status=status, disposition="create", approved_account=FOOD)

    assert world.claims() == []


@pytest.mark.parametrize("status", ["approved", "unverified", "applied"])
@pytest.mark.parametrize(
    "says",
    [{"disposition": "create"}, {"approved_account": FOOD}],
    ids=["disposition", "account"],
)
def test_a_decided_row_without_a_match_creates_an_entry(
    world: World, status: str, says: dict[str, str]
) -> None:
    creating, undecided, matched = world.stage(*((day(n), "-42.90") for n in range(3)))
    world.set(creating, status=status, **says)
    world.set(undecided, status="pending", **says)
    world.set(matched, status=status, matched_entry="1" * 64, match_source="search", **says)

    store = staging.open_store()
    try:
        assert store.ids_creating() == {creating}
    finally:
        store.close()


@pytest.mark.parametrize("status", ["unverified", "applied"])
def test_a_row_that_is_neither_matched_nor_a_create_claims_nothing(
    world: World, status: str
) -> None:
    (row,) = world.stage((DAY, "-42.90"))
    world.set(row, status=status, disposition="queue")

    assert world.claims() == []


def test_a_matched_rows_claim_is_what_it_was(world: World) -> None:
    statuses = (*HELD_STATUSES, *RELEASED_STATUSES)
    ids = world.stage(*((day(n), "-42.90") for n in range(len(statuses) + 1)))
    taker = ids.pop()
    keys = {proposal: f"{n}" * 64 for n, proposal in enumerate(ids, 1)}
    for proposal, status in zip(ids, statuses, strict=True):
        # A create disposition and a saved destination must not add a second claim.
        world.set(
            proposal,
            status=status,
            disposition="create",
            matched_entry=keys[proposal],
            match_source="search",
            approved_account=FOOD,
        )

    claims = world.claims()

    assert sorted(claims) == sorted(
        (CHECKING, "EUR", keys[proposal], proposal)
        for proposal, status in zip(ids, statuses, strict=True)
        if status in HELD_STATUSES
    )
    assert len({claim[3] for claim in claims}) == len(claims)
    applied = ids[statuses.index("applied")]
    _refuses_a_second_claim(world, applied, taker, keys[applied])


# --- the bookmark, and the postings it lists as in transit --------------------------------


def bookmark(
    through: datetime.date,
    currency: str = "EUR",
    *,
    account: str = CHECKING,
    in_transit: tuple[str, ...] = (),
) -> str:
    """A valid directive. Its balances are placeholders: nothing here compares them."""
    listed = f'  autobook-in-transit: "{" ".join(in_transit)}"\n' if in_transit else ""
    return (
        f'{through} custom "autobook-reconciled" {account} 100.00 {currency}\n'
        f"  autobook-ledger-balance: 100.00 {currency}\n"
        f"{listed}"
        f'  autobook-statement: "{"1" * 64}"\n'
    )


@pytest.mark.parametrize(
    "in_transit", [(), (SOME_ID, "0" * 64)], ids=["nothing listed", "others listed"]
)
@pytest.mark.parametrize(("offset", "candidate"), [(-1, False), (0, False), (1, True)])
def test_an_entry_on_or_before_the_bookmark_is_not_a_candidate(
    world: World, offset: int, candidate: bool, in_transit: tuple[str, ...]
) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent(on=day(offset)), bookmark(DAY, in_transit=in_transit))
    existing = world.existing(world.records(line))
    assert [mark.through_date for mark in existing.bookmarks] == [DAY]
    (found,) = existing.candidates[0].candidates

    expected = matched(found.claim_key) if candidate else NO_MATCH
    assert world.search(line) == {line: expected}


@pytest.mark.parametrize(
    "reason", [UNVERIFIED, DUPLICATE_ID], ids=["unverified claim", "duplicated ID"]
)
def test_an_entry_the_bookmark_rules_out_holds_no_line(world: World, reason: str) -> None:
    if reason == UNVERIFIED:
        line, _ = _claimed(world, "unverified", source=SAVINGS, on=day(1))
        entries = [spent()]
    else:
        (line,) = world.stage((day(1), "-42.90"))
        entries = [spent(autobook_id=SOME_ID), spent("7.00", on=day(19), autobook_id=SOME_ID)]

    for through, expected in ((day(-1), queued(reason)), (DAY, NO_MATCH)):
        world.write(*entries, bookmark(through))
        assert world.search(line) == {line: expected}


def test_a_transfer_credited_after_the_bookmark_matches_the_entry_it_lists(
    world: World,
) -> None:
    (created,) = world.stage((DAY, "-100.00"))
    first, second = world.stage((day(1), "100.00"), (day(2), "100.00"), source=SAVINGS)
    world.set(created, status="applied", disposition="create")
    # Savings is reconciled through the entry's date, and its bank had not booked it by then.
    world.write(
        entry(f"{CHECKING}  -100.00 EUR", f"{SAVINGS}  100.00 EUR", autobook_id=created),
        bookmark(DAY, account=SAVINGS, in_transit=(SOME_ID, created)),
    )
    assert world.claims() == [(CHECKING, "EUR", created, created)]

    # "No match" would book the transfer a second time.
    assert world.search(first, second) == {first: matched(created), second: NO_MATCH}


@pytest.mark.parametrize("gained", [None, SOME_ID], ids=["as listed", "with an ID since"])
def test_an_entry_the_bookmark_lists_by_its_hash_is_matched(
    world: World, gained: str | None
) -> None:
    (line,) = world.stage((day(1), "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    world.write(spent(autobook_id=gained), bookmark(DAY, in_transit=(key,)))

    assert world.search(line) == {line: matched(gained or key)}


def test_a_listed_entry_stays_with_the_row_that_matched_it(world: World) -> None:
    holder, line = world.stage((day(1), "-42.90"), (day(2), "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    world.set(holder, status="pending", matched_entry=key, match_source="search")
    world.write(spent(), bookmark(DAY, in_transit=(key,)))

    assert world.search(line) == {line: NO_MATCH}
    # A repeated search of the row itself still finds it.
    assert world.search(holder) == {holder: matched(key)}


@pytest.mark.parametrize("source", [CHECKING, SAVINGS], ids=["its account", "another account"])
def test_a_listed_entry_an_unverified_row_claims_holds_the_line(
    world: World, source: str
) -> None:
    line, key = _claimed(world, "unverified", source=source, on=day(1))
    world.write(spent(), bookmark(DAY, in_transit=(key,)))

    assert world.search(line) == {line: queued(UNVERIFIED)}


def test_a_listed_entry_whose_id_was_copied_holds_the_line(world: World) -> None:
    (line,) = world.stage((day(1), "-42.90"))
    world.write(
        spent(autobook_id=SOME_ID),
        spent("7.00", on=day(19), autobook_id=SOME_ID),
        bookmark(DAY, in_transit=(SOME_ID,)),
    )

    assert world.search(line) == {line: queued(DUPLICATE_ID)}


def test_a_listed_entry_beside_another_candidate_is_ambiguous(world: World) -> None:
    (line,) = world.stage((day(1), "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    world.write(
        spent(), spent(on=day(1), narration="after it"), bookmark(DAY, in_transit=(key,))
    )

    assert world.search(line) == {line: queued(AMBIGUOUS)}


def test_a_listed_entry_is_a_candidate_only_within_the_window(world: World) -> None:
    near, far = world.stage((day(5), "-42.90"), (day(6), "-42.90"))
    world.write(spent())
    key = world.only_key(near)
    world.write(spent(), bookmark(DAY, in_transit=(key,)))

    # The caller asked for more than the window, so the contract offers it to both lines.
    assert world.search(near, days=(8, 8)) == {near: matched(key)}
    assert world.search(far, days=(8, 8)) == {far: NO_MATCH}


def test_two_identical_entries_whose_hash_is_listed_once_are_ambiguous(world: World) -> None:
    (line,) = world.stage((day(1), "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    world.write(spent(), spent(), bookmark(DAY, in_transit=(key,)))

    assert world.search(line) == {line: queued(AMBIGUOUS)}


@pytest.mark.parametrize("both", [False, True], ids=["the hash only", "both"])
def test_the_identical_entry_left_is_matched_only_if_the_list_names_both(
    world: World, both: bool
) -> None:
    line, other = world.stage((day(1), "-42.90"), (day(2), "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    world.set(other, status="pending", matched_entry=SOME_ID, match_source="search")
    listed = (SOME_ID, key) if both else (key,)
    world.write(spent(autobook_id=SOME_ID), spent(), bookmark(DAY, in_transit=listed))

    # By the hash alone, the one in transit may be the one `other` has, and this evidenced.
    assert world.search(line) == {line: matched(key) if both else queued(AMBIGUOUS)}


def test_a_claim_by_hash_may_be_on_an_identical_entry_that_is_not_listed(
    world: World,
) -> None:
    line, other = world.stage((day(1), "-42.90"), (day(2), "-42.90"))
    world.write(spent())
    key = world.only_key(line)
    world.write(spent(autobook_id=SOME_ID), spent(), bookmark(DAY, in_transit=(SOME_ID,)))
    assert world.search(line) == {line: matched(SOME_ID)}

    world.set(other, status="pending", matched_entry=key, match_source="search")
    # Not "no match": the listed entry may be free, and the line its second side.
    assert world.search(line) == {line: queued(AMBIGUOUS)}


@pytest.mark.parametrize(
    ("account", "currency"),
    [(SAVINGS, "EUR"), (CHECKING, "USD")],
    ids=["another account", "another currency"],
)
def test_the_list_of_another_bookmark_keeps_nothing(
    world: World, account: str, currency: str
) -> None:
    (line,) = world.stage((day(1), "-42.90"))
    world.write(spent())
    key = world.only_key(line)

    for own, other, expected in (((), (key,), NO_MATCH), ((key,), (), matched(key))):
        world.write(
            spent(),
            bookmark(DAY, in_transit=own),
            bookmark(DAY, currency, account=account, in_transit=other),
        )
        assert world.search(line) == {line: expected}


def test_a_bookmark_in_another_currency_filters_nothing(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent(), bookmark(day(10), "USD"))
    existing = world.existing(world.records(line))
    assert [mark.currency for mark in existing.bookmarks] == ["USD"]

    assert world.search(line) == {line: matched(world.only_key(line))}


def test_another_accounts_bookmark_filters_nothing(world: World) -> None:
    (line,) = world.stage((DAY, "-42.90"))
    world.write(spent(), bookmark(day(10), account=SAVINGS))
    existing = world.existing(world.records(line))
    assert [mark.account for mark in existing.bookmarks] == [("Assets", "Savings")]

    assert world.search(line) == {line: matched(world.only_key(line))}


# --- the ends of the calendar -------------------------------------------------------------


@pytest.mark.parametrize(
    ("on", "booked", "first", "last"),
    [
        (
            datetime.date(1, 1, 3),
            datetime.date.min,
            datetime.date.min,
            datetime.date(1, 1, 8),
        ),
        (
            datetime.date(9999, 12, 29),
            datetime.date.max,
            datetime.date(9999, 12, 24),
            datetime.date.max,
        ),
    ],
    ids=["the first days", "the last days"],
)
def test_a_line_near_an_end_of_the_calendar_is_searched(
    world: World,
    on: datetime.date,
    booked: datetime.date,
    first: datetime.date,
    last: datetime.date,
) -> None:
    # `date.__str__` writes the year with four digits, as a ledger needs it.
    header = HEADER.replace("2020-01-01", str(datetime.date.min))
    world.ledger.write_text(header + spent(on=booked), encoding="utf-8")
    account = tuple(CHECKING.split(":"))
    existing = world.reading().existing(
        ExistingRequest(
            searches=(ExistingSearch(account, "EUR", -4290, first, last),),
            screen_windows=(),
            clearing_accounts=(),
            settlement_accounts=(),
            known_currencies=("EUR",),
            settlement_windows=(),
            balance_queries=(),
        )
    )
    (candidate,) = existing.candidates[0].candidates
    line = correlator.Line(SOME_ID, CHECKING, on, -4290, "EUR")

    results = correlator.match_existing((line,), existing, (), set(), set())

    assert results == {SOME_ID: correlator.MatchResult("match_existing", candidate.claim_key)}
