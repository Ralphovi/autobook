"""The correlator's amount-independent screen of creates against the entries Autobook has
already booked, and the claims it takes from staging.

Design: proposal 0005 sections 7 (*A booked side whose amount differs*) and 8.2 (only
validated claims hide evidence); AGENTS.md, *A transfer is booked once*. The ``existing``
contract is built by the reader from a synthetic ledger, the staging store is real, and
both are in ``tmp_path``. ``applied_hash`` is set with SQL, as no code writes it yet.

Only modules that exist without the screen are imported, and its names are reached inside
the test bodies, so each case fails in its own body where the screen is missing.
"""

from __future__ import annotations

import dataclasses
import datetime
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from autobook import staging
from autobook.book import reader
from autobook.contracts import ExistingContract, ExistingRequest, SettlementWindow
from autobook.pipeline import correlator

A = "Assets:Checking"
B = "Assets:Savings"
C = "Assets:Card"
WALLET = "Assets:Wallet"  # the user's, but no configured source
LOAN = "Liabilities:Loan"  # likewise
FEES = "Expenses:Fees"
PAY = "Income:Salary"
OPENING = "Equity:Opening"
SOURCES = (A, B, C)

DAY = datetime.date(2026, 3, 10)

DISAGREE = "transfer amounts disagree"
UNVERIFIED = "the entry is claimed by an unverified row"
NOBODY = "AB-" + "0" * 26  # an `autobook-id` of no staged row

HEADER = """\
option "operating_currency" "EUR"
2020-01-01 open Assets:Checking EUR,USD
2020-01-01 open Assets:Savings EUR,USD
2020-01-01 open Assets:Card EUR,USD
2020-01-01 open Assets:Wallet EUR
2020-01-01 open Liabilities:Loan EUR
2020-01-01 open Expenses:Fees
2020-01-01 open Income:Salary
2020-01-01 open Equity:Opening
"""


def day(offset: int = 0) -> datetime.date:
    return DAY + datetime.timedelta(days=offset)


def amount(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def entry(
    *postings: tuple[str, int],
    autobook_id: str | None,
    offset: int = 0,
    currency: str = "EUR",
    narration: str = "synthetic entry",
) -> str:
    meta = "" if autobook_id is None else f'  autobook-id: "{autobook_id}"\n'
    lines = "".join(f"  {account}  {amount(cents)} {currency}\n" for account, cents in postings)
    return f'{day(offset)} * "{narration}"\n{meta}{lines}'


class World:
    """A ledger and a staging store in ``tmp_path``."""

    def __init__(self, root: Path, store: staging.Store) -> None:
        self.ledger = root / "ledger.beancount"
        self.database = root / "staging.sqlite3"
        self.store = store
        self.lines = 0
        self.entries: list[str] = []
        self.write()

    # --- the ledger ---------------------------------------------------------------------

    def write(self) -> None:
        self.ledger.write_text(HEADER + "".join(self.entries), encoding="utf-8")

    def add(self, text: str) -> None:
        self.entries.append(text)
        self.write()

    def read(self) -> reader.Reading:
        reading = reader.read(self.ledger, tuple(tuple(a.split(":")) for a in SOURCES))
        assert reading.errors == ()
        return reading

    def existing(
        self, windows: tuple[Any, ...] = (), settlement: tuple[SettlementWindow, ...] = ()
    ) -> ExistingContract:
        return self.read().existing(
            ExistingRequest(
                searches=(),
                screen_windows=windows,
                clearing_accounts=(),
                settlement_accounts=(),
                known_currencies=("EUR", "USD"),
                settlement_windows=settlement,
            )
        )

    def own(self) -> set[tuple[str, ...]]:
        accounts = self.read().coa().accounts
        return {a.path for a in accounts if a.root in ("assets", "liabilities")}

    def fingerprint(self, autobook_id: str) -> str:
        """The review fingerprint the reader gives the entry as it is now."""
        windows = tuple(
            SettlementWindow(account, day(-30), day(30)) for account in sorted(self.own())
        )
        (found,) = {
            candidate.review_fingerprint
            for result in self.existing(settlement=windows).settlement
            for candidate in result.entries
            if candidate.claim_key == autobook_id
        }
        return found

    # --- staging ------------------------------------------------------------------------

    def sql(self, query: str, *values: Any) -> list[tuple[Any, ...]]:
        db = sqlite3.connect(self.database)
        try:
            with db:
                return list(db.execute(query, values))
        finally:
            db.close()

    def stage(self, account: str, cents: int, offset: int = 0, currency: str = "EUR") -> str:
        """Admit a statement of ``account`` with one line; its proposal ID."""
        self.lines += 1
        key = f"synthetic-{self.lines}"
        statement = staging.AdmittedStatement(
            checksum=f"{self.lines:064x}",
            source=account,
            producer=None,
            original=None,
            period_start=day(-30),
            period_end=day(30),
            periodless=False,
            coverage_start=day(-30),
            closing_balance=None,
            balance_currency=None,
            closing_balance_date=None,
            identity=f"synthetic {account}",
            currency=currency,
            recorded=staging.BalanceCheck("not_possible", "synthetic"),
        )
        line = staging.StagedLine(key, day(offset), cents, currency, "synthetic", "synthetic")
        with self.store.transaction():
            self.store.admit(statement, [line])
        ((proposal_id,),) = self.sql(
            "SELECT proposal_id FROM proposals WHERE line_key = ?", key
        )
        return str(proposal_id)

    def set(self, proposal_id: str, **columns: Any) -> None:
        for column, value in columns.items():
            # The column names are the test's own.
            query = f"UPDATE proposals SET {column} = ? WHERE proposal_id = ?"  # noqa: S608
            self.sql(query, value, proposal_id)

    def created(
        self, source: str, *postings: tuple[str, int], offset: int = 0, currency: str = "EUR"
    ) -> str:
        """An entry Autobook created from a line of ``source``, its row ``applied`` and
        validated; its ``autobook-id``."""
        cents = sum(c for account, c in postings if account == source)
        proposal_id = self.stage(source, cents, offset, currency)
        self.add(entry(*postings, autobook_id=proposal_id, offset=offset, currency=currency))
        self.set(
            proposal_id,
            status="applied",
            disposition="create",
            applied_entry=proposal_id,
            applied_hash=self.fingerprint(proposal_id),
        )
        return proposal_id

    def claim(self, account: str, key: str, *, of: str, status: str = "applied") -> str:
        """A row of ``account`` that matched the entry ``of`` by ``key``, validated if
        ``applied``; its proposal ID."""
        proposal_id = self.stage(account, 10500)
        self.set(
            proposal_id,
            status=status,
            disposition="match_existing",
            matched_entry=key,
            applied_entry=key,
            applied_hash=self.fingerprint(of),
        )
        return proposal_id

    # --- the passes ---------------------------------------------------------------------

    def row(
        self,
        account: str,
        cents: int,
        *postings: tuple[str, int],
        offset: int = 0,
        currency: str = "EUR",
    ) -> Any:
        """A staged line with its proposed destinations, as a ``TransferRow``."""
        return correlator.TransferRow(
            self.stage(account, cents, offset, currency),
            account,
            day(offset),
            cents,
            currency,
            "pending",
            tuple((tuple(to.split(":")), c) for to, c in postings),
        )

    def pair(self, *rows: Any) -> dict[str, Any]:
        with self.store.transaction():
            return correlator.correlate_transfers(rows, SOURCES, (), self.store)

    def screen_with(
        self, rows: tuple[Any, ...], paired: dict[str, Any], existing: ExistingContract
    ) -> dict[str, Any]:
        ids = [found.autobook_id for found in existing.ids]
        origins = {
            proposal: record.source_account
            for proposal, record in self.store.proposals(ids).items()
        }
        unverified = self.sql("SELECT proposal_id FROM proposals WHERE status = 'unverified'")
        return correlator.screen_creates(
            rows,
            paired,
            existing,
            self.store.validated_claims(),
            origins,
            self.store.claims(),
            {proposal for (proposal,) in unverified},
            self.own(),
        )

    def screen(self, *rows: Any) -> dict[str, Any]:
        """The pairing pass over ``rows``, then the screen over what it leaves."""
        paired = self.pair(*rows)
        windows = correlator.screen_windows(rows, paired, self.own())
        return self.screen_with(rows, paired, self.existing(windows))


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    store = staging.open_store(tmp_path / "staging.sqlite3")
    yield World(tmp_path, store)
    store.close()


def seen(result: Any) -> dict[tuple[str, str, str], list[tuple[str, str, int, bool]]]:
    """A row's result: per searched account, currency and sign, each finding as its ID,
    fingerprint, count and hold."""
    found = {
        (":".join(s.window.account), s.window.currency, s.window.sign): [
            (
                f.occurrence.autobook_id,
                f.occurrence.review_fingerprint,
                f.occurrence.count,
                f.held,
            )
            for f in s.findings
        ]
        for s in result.accounts
    }
    assert len(found) == len(result.accounts), "an account is searched twice"
    return found


# --- what is found ------------------------------------------------------------------------


@pytest.mark.parametrize("destination", [PAY, A])
def test_a_side_booked_at_another_amount_queues_the_second_side(
    world: World, destination: str
) -> None:
    first = world.created(A, (A, -10500), (B, 10500))
    second = world.row(B, 9800, (destination, -9800))

    result = world.screen(second)[second.proposal_id]

    assert result.queue_reason == DISAGREE
    # In the leg into A, the entry was created from a line of A itself.
    leg: dict[tuple[str, str, str], list[Any]] = {}
    if destination == A:
        leg = {(A, "EUR", "debit"): []}
    assert seen(result) == {
        (B, "EUR", "credit"): [(first, world.fingerprint(first), 1, False)],
        **leg,
    }
    assert {(s.window.date_from, s.window.date_to) for s in result.accounts} == {
        (day(-5), day(5))
    }


def test_a_debit_is_screened_for_debits_of_its_source_account(world: World) -> None:
    first = world.created(B, (B, 10500), (A, -10500))
    second = world.row(A, -9800, (FEES, 9800))

    result = world.screen(second)[second.proposal_id]

    assert result.queue_reason == DISAGREE
    assert seen(result) == {(A, "EUR", "debit"): [(first, world.fingerprint(first), 1, False)]}


@pytest.mark.parametrize("origin", [A, C])
def test_a_create_into_an_account_another_lines_entry_moved_is_queued(
    world: World, origin: str
) -> None:
    first = world.created(origin, (origin, -10500), (B, 10500))
    create = world.row(A, -9800, (B, 9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason == DISAGREE
    assert seen(result) == {
        (A, "EUR", "debit"): [],
        (B, "EUR", "credit"): [(first, world.fingerprint(first), 1, False)],
    }


@pytest.mark.parametrize("own", [WALLET, LOAN])
@pytest.mark.parametrize("origin", [A, C])
def test_a_leg_into_an_account_that_is_no_source_is_screened(
    world: World, own: str, origin: str
) -> None:
    first = world.created(origin, (origin, -10500), (own, 10500))
    create = world.row(A, -9800, (own, 9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason == DISAGREE
    assert seen(result)[(own, "EUR", "credit")] == [(first, world.fingerprint(first), 1, False)]


def test_two_legs_into_one_account_are_summed_first(world: World) -> None:
    credit = world.created(C, (C, -500), (B, 500))
    world.created(C, (C, 700), (B, -700))  # what an unsummed second leg would find
    create = world.row(A, -10000, (B, 12000), (B, -2000))

    result = world.screen(create)[create.proposal_id]

    assert seen(result) == {
        (A, "EUR", "debit"): [],
        (B, "EUR", "credit"): [(credit, world.fingerprint(credit), 1, False)],
    }


def test_legs_that_net_to_zero_need_no_window(world: World) -> None:
    world.created(C, (C, -500), (B, 500))
    world.created(C, (C, 700), (B, -700))
    create = world.row(A, -10000, (B, 500), (B, -500), (FEES, 10000))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason is None
    assert seen(result) == {(A, "EUR", "debit"): []}


@pytest.mark.parametrize("offset", [-5, 5])
def test_an_entry_five_days_away_is_in_the_window(world: World, offset: int) -> None:
    world.created(A, (A, -10500), (B, 10500), offset=offset)
    second = world.row(B, 9800, (PAY, -9800))

    assert world.screen(second)[second.proposal_id].queue_reason == DISAGREE


def test_an_id_that_names_no_row_has_an_unknown_origin(world: World) -> None:
    world.add(entry((A, -10500), (B, 10500), autobook_id=NOBODY))
    second = world.row(B, 9800, (PAY, -9800))

    result = world.screen(second)[second.proposal_id]

    assert result.queue_reason == DISAGREE
    assert seen(result) == {
        (B, "EUR", "credit"): [(NOBODY, world.fingerprint(NOBODY), 1, False)]
    }


# --- what is not --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "variant",
    [
        "opposite sign",
        "another currency",
        "six days before",
        "six days after",
        "from a line of the searched account",
        "no autobook-id",
    ],
)
def test_no_finding_in_the_source_account(world: World, variant: str) -> None:
    plain = ((C, -10500), (B, 10500))
    if variant == "opposite sign":
        world.created(C, (C, 10500), (B, -10500))
    elif variant == "another currency":
        world.created(C, *plain, currency="USD")
    elif variant == "six days before":
        world.created(C, *plain, offset=-6)
    elif variant == "six days after":
        world.created(C, *plain, offset=6)
    elif variant == "from a line of the searched account":
        world.created(B, (B, 10500), (PAY, -10500))
    else:
        world.add(entry(*plain, autobook_id=None))
    create = world.row(B, 9800, (PAY, -9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason is None
    assert seen(result) == {(B, "EUR", "credit"): []}


def test_no_finding_in_a_leg_from_an_entry_of_that_accounts_own_line(world: World) -> None:
    world.created(B, (B, 10500), (PAY, -10500))
    create = world.row(A, -9800, (B, 9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason is None
    assert seen(result) == {(A, "EUR", "debit"): [], (B, "EUR", "credit"): []}


@pytest.mark.parametrize("claim", ["edited since", "no hash", "unverified"])
def test_the_origin_alone_leaves_out_an_entry_of_the_searched_accounts_line(
    world: World, claim: str
) -> None:
    # The creating row's own claim would hide the entry too, so it is made unvalidated.
    first = world.created(B, (B, 10500), (PAY, -10500))
    if claim == "no hash":
        world.set(first, applied_hash=None)
    elif claim == "unverified":
        world.set(first, status="unverified")
    else:
        world.entries[-1] = entry(
            (B, 10500), (PAY, -10500), autobook_id=first, narration="edited since"
        )
        world.write()
    in_source = world.row(B, 9800, (FEES, -9800))
    in_leg = world.row(A, -700, (B, 700))

    results = world.screen(in_source, in_leg)

    assert seen(results[in_source.proposal_id]) == {(B, "EUR", "credit"): []}
    assert seen(results[in_leg.proposal_id]) == {
        (A, "EUR", "debit"): [],
        (B, "EUR", "credit"): [],
    }


def test_income_expense_and_equity_accounts_are_not_searched(world: World) -> None:
    # The same accounts and signs as the row's legs, moved by another account's entry.
    world.created(C, (C, -14800), (FEES, 500), (PAY, 4300), (OPENING, 10000))
    create = world.row(A, -14800, (FEES, 500), (PAY, 4300), (OPENING, 10000))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason is None
    assert seen(result) == {(A, "EUR", "debit"): []}


# --- claims -------------------------------------------------------------------------------


def test_a_validated_claim_of_the_account_and_currency_hides_the_entry(world: World) -> None:
    first = world.created(A, (A, -10500), (B, 10500))
    world.claim(B, first, of=first)
    create = world.row(B, 9800, (PAY, -9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason is None
    assert seen(result) == {(B, "EUR", "credit"): []}


@pytest.mark.parametrize(
    "variant",
    [
        "pending",
        "approved",
        "another currency",
        "another account",
        "edited since",
        "no hash",
        "copied",
    ],
)
def test_a_claim_that_is_not_validated_there_does_not_hide_it(
    world: World, variant: str
) -> None:
    first = world.created(A, (A, -10500), (B, 10500))
    status = variant if variant in ("pending", "approved") else "applied"
    claimer = world.claim(
        C if variant == "another account" else B, first, of=first, status=status
    )
    count = 1
    if variant == "another currency":
        world.set(claimer, currency="USD")
    elif variant == "edited since":
        world.entries[-1] = entry(
            (A, -10500), (B, 10500), autobook_id=first, narration="edited since"
        )
        world.write()
    elif variant == "no hash":
        world.set(claimer, applied_hash=None)
    elif variant == "copied":
        world.add(world.entries[-1])
        count = 2
    create = world.row(B, 9800, (PAY, -9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason == DISAGREE
    expected = (first, world.fingerprint(first), count, False)
    assert seen(result) == {(B, "EUR", "credit"): [expected] * count}


def test_the_validated_claims_are_those_of_applied_rows_with_entry_and_hash(
    world: World,
) -> None:
    first = world.created(A, (A, -10500), (B, 10500))
    for status in ("pending", "approved", "unverified", "skipped", "rejected"):
        world.claim(B, first, of=first, status=status)
    world.set(world.claim(B, first, of=first), applied_hash=None)
    world.set(world.claim(B, first, of=first), applied_entry=None)

    assert world.store.validated_claims() == [(A, "EUR", first, world.fingerprint(first))]


# --- the hard hold ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "variant", ["matched by ID", "matched by hash", "created", "beside a validated claim"]
)
def test_an_entry_an_unverified_row_claims_is_a_hard_hold(world: World, variant: str) -> None:
    first = world.created(A, (A, -10500), (B, 10500))
    if variant == "matched by ID":
        world.claim(C, first, of=first, status="unverified")
    elif variant == "matched by hash":
        world.claim(C, world.fingerprint(first), of=first, status="unverified")
    elif variant == "created":
        world.set(first, status="unverified")
    else:
        world.claim(B, first, of=first)  # would hide the entry
        world.claim(C, first, of=first, status="unverified")
    create = world.row(B, 9800, (PAY, -9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason == UNVERIFIED
    assert seen(result) == {(B, "EUR", "credit"): [(first, world.fingerprint(first), 1, True)]}


def test_only_the_claimed_entry_is_held_and_the_hold_names_the_reason(world: World) -> None:
    free = world.created(A, (A, -10500), (B, 10500))
    held = world.created(C, (C, -700), (B, 700))
    other = world.created(C, (C, -900), (A, 900))  # not in the create's screen
    world.claim(C, held, of=held, status="unverified")
    world.claim(C, other, of=other, status="unverified")
    create = world.row(B, 9800, (PAY, -9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason == UNVERIFIED
    assert seen(result) == {
        (B, "EUR", "credit"): [
            (free, world.fingerprint(free), 1, False),
            (held, world.fingerprint(held), 1, True),
        ]
    }


def test_an_unverified_claim_on_another_entry_holds_nothing(world: World) -> None:
    world.created(A, (A, -10500), (B, 10500))
    other = world.created(C, (C, -900), (A, 900))
    world.claim(C, other, of=other, status="unverified")
    create = world.row(B, 9800, (PAY, -9800))

    result = world.screen(create)[create.proposal_id]

    assert result.queue_reason == DISAGREE
    assert [f.held for s in result.accounts for f in s.findings] == [False]


# --- the windows --------------------------------------------------------------------------


def test_each_window_is_asked_once_and_only_for_creates(world: World) -> None:
    rows = (
        world.row(A, -9800, (B, 9800)),
        world.row(A, -500, (B, 500)),
        world.row(C, -500, (FEES, 500), currency="USD"),
        world.row(C, -700),  # no destination: the pairing does not decide it
    )

    windows = correlator.screen_windows(rows, world.pair(*rows), world.own())

    assert [(":".join(w.account), w.currency, w.sign) for w in windows] == [
        (A, "EUR", "debit"),
        (B, "EUR", "credit"),
        (C, "USD", "debit"),
    ]


@pytest.mark.parametrize("variant", ["none", "a leg", "dates", "sign", "currency"])
def test_a_window_the_contract_does_not_answer_is_an_error(world: World, variant: str) -> None:
    create = world.row(A, -9800, (B, 9800))
    paired = world.pair(create)
    source, leg = correlator.screen_windows((create,), paired, world.own())
    asked = {
        "none": (),
        "a leg": (source,),
        "dates": (source, dataclasses.replace(leg, date_to=day(4))),
        "sign": (source, dataclasses.replace(leg, sign="debit")),
        "currency": (source, dataclasses.replace(leg, currency="USD")),
    }[variant]
    existing = world.existing(asked)

    with pytest.raises(ValueError, match="screen window"):
        world.screen_with((create,), paired, existing)


# --- the pairing stays as it was ----------------------------------------------------------


def test_rows_the_pairing_queued_are_not_screened(world: World) -> None:
    world.created(C, (C, -10500), (B, 10500))
    rows = (world.row(A, -10500, (B, 10500)), world.row(B, 9800, (A, -9800)))

    assert world.screen(*rows) == {}
    assert {r.queue_reason for r in world.pair(*rows).values()} == {DISAGREE}


def test_a_kept_side_that_the_screen_queues_releases_nothing(world: World) -> None:
    world.created(C, (C, -10000), (B, 10000))
    fee = world.row(A, -10500, (B, 10000), (FEES, 500))
    plain = world.row(B, 10000, (A, -10000))
    paired = world.pair(fee, plain)
    before = dict(paired)
    reserved = world.store.reservations()
    assert [r.proposal_id for r in reserved] == [fee.proposal_id]
    windows = correlator.screen_windows((fee, plain), paired, world.own())
    existing = world.existing(windows)
    ledger, staged = world.ledger.read_bytes(), world.database.read_bytes()

    results = world.screen_with((fee, plain), paired, existing)

    assert {p: r.queue_reason for p, r in results.items()} == {fee.proposal_id: DISAGREE}
    assert paired == before
    assert paired[plain.proposal_id].queue_reason == "pending transfer"
    assert world.store.reservations() == reserved
    assert (world.ledger.read_bytes(), world.database.read_bytes()) == (ledger, staged)


def test_an_empty_ledger_changes_no_decision(world: World) -> None:
    rows = (
        world.row(A, -10500, (B, 10000), (FEES, 500)),
        world.row(B, 10000, (A, -10000)),
        world.row(C, -700, (FEES, 700)),
    )

    results = world.screen(*rows)

    creates = {p for p, r in world.pair(*rows).items() if r.outcome == "create"}
    assert creates == {rows[0].proposal_id, rows[2].proposal_id}
    assert set(results) == creates
    assert {r.queue_reason for r in results.values()} == {None}
    assert all(s.findings == () for r in results.values() for s in r.accounts)
