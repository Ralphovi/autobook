"""The ``existing`` contract: what one load of the ledger already holds.

Design: proposal 0005 sections 4.4 (the contract) and 8.2 (which entry matches).
Every ledger here is invented and written to a temporary directory.
"""

from __future__ import annotations

import datetime
import decimal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from beancount.core import data
from beancount.core.position import CostSpec

from autobook import contracts
from autobook.book import identity, reader

GIRO = ("Aktiva", "Girokonto")
ZWEIT = ("Aktiva", "Zweitkonto")
DEPOT = ("Aktiva", "Depot")
FOOD = ("Ausgaben", "Lebensmittel")
SOURCES = (GIRO, ZWEIT)

ID_A = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKA"
ID_B = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKB"
ID_C = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKC"
ID_D = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKD"
ID_E = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKE"

HEADER = """\
option "name_assets" "Aktiva"
option "name_liabilities" "Passiva"
option "name_equity" "Eigenkapital"
option "name_income" "Einnahmen"
option "name_expenses" "Ausgaben"
2020-01-01 open Aktiva:Girokonto
2020-01-01 open Aktiva:Zweitkonto
2020-01-01 open Aktiva:Depot
2020-01-01 open Ausgaben:Lebensmittel
2020-01-01 open Ausgaben:Gebuehren
2020-01-01 open Eigenkapital:Anfang
"""

MARCH = (datetime.date(2026, 3, 1), datetime.date(2026, 3, 31))


def entry(
    amount: str = "-10.00",
    *,
    autobook_id: str | None = None,
    date: str = "2026-03-02",
    flag: str = "*",
    narration: str = "BEISPIELMARKT",
    currency: str = "EUR",
) -> str:
    """A two-posting transaction moving the Girokonto by ``amount``."""
    other = amount[1:] if amount.startswith("-") else f"-{amount}"
    meta = "" if autobook_id is None else f'  autobook-id: "{autobook_id}"\n'
    return (
        f'{date} {flag} "{narration}"\n{meta}'
        f"  Aktiva:Girokonto  {amount} {currency}\n"
        f"  Ausgaben:Lebensmittel  {other} {currency}\n"
    )


def read(tmp_path: Path, body: str) -> reader.Reading:
    main = tmp_path / "main.beancount"
    main.write_text(HEADER + body, encoding="utf-8")
    return reader.read(main, SOURCES)


def clean(tmp_path: Path, body: str) -> reader.Reading:
    reading = read(tmp_path, body)
    assert reading.errors == ()
    return reading


def search(
    cents: int,
    account: tuple[str, ...] = GIRO,
    currency: str = "EUR",
    window: tuple[datetime.date, datetime.date] = MARCH,
) -> contracts.ExistingSearch:
    return contracts.ExistingSearch(account, currency, cents, *window)


def screen(
    sign: contracts.ScreenSign,
    account: tuple[str, ...] = GIRO,
    currency: str = "EUR",
) -> contracts.ScreenWindow:
    return contracts.ScreenWindow(account, currency, sign, *MARCH)


def ask(
    reading: reader.Reading,
    *searches: contracts.ExistingSearch,
    windows: tuple[contracts.ScreenWindow, ...] = (),
) -> contracts.ExistingContract:
    return reading.existing(
        contracts.ExistingRequest(
            searches=searches,
            screen_windows=windows,
            clearing_accounts=(),
            settlement_accounts=(),
            known_currencies=(),
            settlement_windows=(),
            balance_queries=(),
        )
    )


def candidates(
    reading: reader.Reading, one: contracts.ExistingSearch
) -> tuple[contracts.Candidate, ...]:
    (result,) = ask(reading, one).candidates
    assert result.search == one
    return result.candidates


def loaded_hashes(tmp_path: Path) -> dict[str, str]:
    """The content hash of each loaded transaction, by narration."""
    entries, _, _ = reader.load(tmp_path / "main.beancount")
    return {
        str(e.narration): identity.content_hash(e)
        for e in entries
        if isinstance(e, data.Transaction)
    }


def movements(candidate: contracts.Candidate) -> dict[tuple[tuple[str, ...], str], str]:
    return {(m.account, m.currency): m.amount for m in candidate.net_movements}


def line_of(tmp_path: Path, start: str) -> int:
    lines = (tmp_path / "main.beancount").read_text(encoding="utf-8").splitlines()
    (number,) = [i for i, line in enumerate(lines, 1) if line.startswith(start)]
    return number


def round_trips(existing: contracts.ExistingContract) -> None:
    assert contracts.parse_existing(contracts.serialise_existing(existing)) == existing
    assert contracts.existing_from_json(contracts.existing_to_json(existing)) == existing


# --- A1 to A5: candidates, claim keys and IDs ---------------------------------------


def test_a_hand_written_and_an_autobook_entry_are_both_candidates(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        entry(narration="von Hand") + entry(narration="gebucht", autobook_id=ID_A),
    )
    hashes = loaded_hashes(tmp_path)

    existing = ask(reading, search(-1000))

    by_hand, booked = existing.candidates[0].candidates
    assert (by_hand.entry.narration, booked.entry.narration) == ("von Hand", "gebucht")
    assert by_hand.claim_key == by_hand.content_hash == hashes["von Hand"]
    assert booked.claim_key == ID_A
    assert booked.content_hash == hashes["gebucht"]
    assert [found.content_hash for found in existing.ids] == [hashes["gebucht"]]
    for candidate in (by_hand, booked):
        assert candidate.review_fingerprint == candidate.content_hash
        assert movements(candidate) == {(GIRO, "EUR"): "-10.00", (FOOD, "EUR"): "10.00"}
    (found,) = existing.ids
    assert (found.autobook_id, found.count, found.entry) == (ID_A, 1, booked.entry)
    assert found.file == str(tmp_path / "main.beancount")
    assert found.line == line_of(tmp_path, '2026-03-02 * "gebucht"')


def test_the_contract_carries_the_loads_root_names_and_files(tmp_path: Path) -> None:
    reading = clean(tmp_path, entry())

    existing = ask(reading)

    assert existing.root_names == contracts.ExistingRootNames(
        "Aktiva", "Passiva", "Eigenkapital", "Einnahmen", "Ausgaben"
    )
    assert [(f.path, f.sha256) for f in existing.files] == [
        (str(f.path), f.sha256) for f in reading.files
    ]
    assert existing.errors == ()
    assert (existing.candidates, existing.screen, existing.ids) == ((), (), ())


def test_lines_added_above_move_the_line_but_not_the_identity(tmp_path: Path) -> None:
    body = entry(narration="von Hand") + entry(narration="gebucht", autobook_id=ID_A)
    before = ask(clean(tmp_path, body), search(-1000))

    after = ask(clean(tmp_path, "; eins\n; zwei\n\n" + body), search(-1000))

    line = before.ids[0].line
    assert line is not None
    assert after.ids[0].line == line + 3
    keys = [(c.content_hash, c.claim_key) for c in before.candidates[0].candidates]
    assert len(keys) == 2
    assert [(c.content_hash, c.claim_key) for c in after.candidates[0].candidates] == keys


def test_another_currency_date_or_net_movement_is_no_candidate(tmp_path: Path) -> None:
    net_of_two = """\
2026-03-04 * "netto"
  Aktiva:Girokonto       -100.00 EUR
  Aktiva:Girokonto         20.00 EUR
  Ausgaben:Lebensmittel    80.00 EUR
"""
    reading = clean(
        tmp_path,
        entry(currency="USD", narration="dollar")
        + entry(date="2026-02-28", narration="davor")
        + entry(date="2026-03-01", narration="erster")
        + entry(date="2026-03-31", narration="letzter")
        + entry(date="2026-04-01", narration="danach")
        + net_of_two,
    )

    found = candidates(reading, search(-1000))

    assert [c.entry.narration for c in found] == ["erster", "letzter"]
    assert candidates(reading, search(-10000)) == ()
    assert [c.entry.narration for c in candidates(reading, search(-8000))] == ["netto"]
    assert candidates(reading, search(-1000, account=ZWEIT)) == ()


def test_security_and_sub_cent_legs_are_carried_as_exact_text(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        """\
2026-03-02 * "Broker" "Kauf"
  Aktiva:Girokonto      -100.00 EUR
  Aktiva:Depot              1.5 ACME {64.00 EUR, "lot-1"}
  Ausgaben:Gebuehren       4.00 EUR
  Aktiva:Depot            0.004 USD
  Eigenkapital:Anfang    -0.004 USD
""",
    )

    existing = ask(reading, search(-10000))

    (candidate,) = existing.candidates[0].candidates
    assert movements(candidate) == {
        (GIRO, "EUR"): "-100.00",
        (DEPOT, "ACME"): "1.5",
        (("Ausgaben", "Gebuehren"), "EUR"): "4.00",
        (DEPOT, "USD"): "0.004",
        (("Eigenkapital", "Anfang"), "USD"): "-0.004",
    }
    security = candidate.entry.postings[1]
    assert security.units == contracts.ExistingAmount("1.5", "ACME")
    # Booking fills in the date of a cost written without one; the label is kept.
    assert security.cost == contracts.ExistingCost(
        "64.00", "EUR", datetime.date(2026, 3, 2), "lot-1"
    )
    round_trips(existing)


@pytest.mark.parametrize(
    "value",
    [
        '"AB-123"',
        f'"{ID_A.lower()}"',
        f'"{ID_A}X"',
        f'"{ID_A}\\n"',
        f'"x{ID_A}"',
        '"AB-01JZ8M3Q6T5W9X2C4V7B1N0PKI"',
        "42",
    ],
)
def test_an_id_that_is_not_autobooks_leaves_the_entry_to_the_user(
    tmp_path: Path, value: str
) -> None:
    body = entry().replace("\n", f"\n  autobook-id: {value}\n", 1)
    reading = clean(tmp_path, body)

    existing = ask(reading, search(-1000), windows=(screen("debit"),))

    (candidate,) = existing.candidates[0].candidates
    assert candidate.claim_key == candidate.content_hash
    assert existing.ids == ()
    assert existing.screen[0].occurrences == ()


def test_two_entries_with_one_id_both_appear_with_a_count_of_two(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        entry(narration="eins", autobook_id=ID_A) + entry(narration="zwei", autobook_id=ID_A),
    )

    existing = ask(reading, search(-1000))

    assert [(f.autobook_id, f.count, f.entry.narration) for f in existing.ids] == [
        (ID_A, 2, "eins"),
        (ID_A, 2, "zwei"),
    ]
    assert [c.claim_key for c in existing.candidates[0].candidates] == [ID_A, ID_A]


# --- A6: which transactions are eligible --------------------------------------------


def test_hand_written_transactions_of_any_flag_are_listed(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        entry(flag="#", narration="raute", autobook_id=ID_A)
        + entry(flag="P", narration="pe", autobook_id=ID_B)
        + entry(flag="!", narration="merke", autobook_id=ID_C)
        + entry(flag="#", narration="ohne ID"),
    )

    existing = ask(reading, search(-1000))

    assert [(f.autobook_id, f.entry.flag) for f in existing.ids] == [
        (ID_A, "#"),
        (ID_B, "P"),
        (ID_C, "!"),
    ]
    found = existing.candidates[0].candidates
    assert [c.entry.flag for c in found] == ["#", "P", "!", "#"]
    assert found[3].claim_key == found[3].content_hash


def test_the_loaders_padding_entry_is_in_no_section(tmp_path: Path) -> None:
    # The pad directive's metadata is copied to the transaction it generates.
    reading = clean(
        tmp_path,
        f"""\
2026-03-02 pad Aktiva:Girokonto Eigenkapital:Anfang
  autobook-id: "{ID_A}"
2026-03-03 balance Aktiva:Girokonto -10.00 EUR
""",
    )
    entries, _, _ = reader.load(tmp_path / "main.beancount")
    assert [e.flag for e in entries if isinstance(e, data.Transaction)] == ["P"]

    existing = ask(
        reading,
        search(-1000),
        search(1000, account=("Eigenkapital", "Anfang")),
        windows=(screen("debit"),),
    )

    assert existing.ids == ()
    assert [result.candidates for result in existing.candidates] == [(), ()]
    assert existing.screen[0].occurrences == ()


@dataclass(frozen=True)
class Leg:
    """One posting a test plugin adds; ``cost`` and ``price`` are Python source."""

    account: str
    number: str
    currency: str = "EUR"
    cost: str = "None"
    price: str = "None"
    # Beancount's own mark for a posting it filled in. Its tolerance check skips
    # one, so the number can have any exponent and the load is still clean.
    automatic: bool = False

    def source(self) -> str:
        units = f"amount.Amount(Decimal({self.number!r}), {self.currency!r})"
        meta = {"__automatic__": True} if self.automatic else None
        rest = f"{self.cost}, {self.price}, None, {meta!r}"
        return f"data.Posting({self.account!r}, {units}, {rest})"


def with_plugin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    *legs: tuple[str, str] | Leg,
    body: str = "",
    date: str = "2026-03-02",
    autobook_id: str | None = ID_A,
    position: tuple[object, object] = ("<plugin>", 0),
    flag: str | None = "*",
    narration: str | None = "vom Plugin",
) -> reader.Reading:
    """Load a ledger whose plugin adds one transaction with ``legs``.

    A leg given as ``(account, number)`` is in EUR. ``body`` follows the plugin
    line in the main file. The transaction is dated ``date`` and carries
    ``autobook_id`` (None for none); ``position`` is the file name and line the
    plugin gives it. ``flag`` and ``narration`` are the values it gives them; None
    leaves one unset.
    """
    filename, lineno = position
    meta: dict[str, object] = {"filename": filename, "lineno": lineno}
    if autobook_id is not None:
        meta["autobook-id"] = autobook_id
    postings = ", ".join((leg if isinstance(leg, Leg) else Leg(*leg)).source() for leg in legs)
    (tmp_path / f"{name}.py").write_text(
        f"""\
import datetime
from decimal import Decimal

from beancount.core import amount, data, position

__plugins__ = ["add"]


def add(entries, options_map):
    added = data.Transaction(
        {meta!r},
        datetime.date.fromisoformat({date!r}),
        {flag!r},
        None,
        {narration!r},
        data.EMPTY_SET,
        data.EMPTY_SET,
        [{postings}],
    )
    return [*entries, added], []
""",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, name, raising=False)
    return clean(tmp_path, f'plugin "{name}"\n' + body)


@pytest.mark.parametrize(
    ("position", "listed_at"),
    [
        (("<plugin>", 0), ("<plugin>", 0)),
        # Beancount's own convention for an entry with no line in any file.
        (("<plugin>", -1), ("<plugin>", -1)),
        # A plugin may give no position at all, and the load is still clean.
        ((None, None), (None, None)),
        (("<plugin>", "7"), ("<plugin>", None)),
    ],
)
def test_a_transaction_a_plugin_adds_is_listed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    position: tuple[object, object],
    listed_at: tuple[str | None, int | None],
) -> None:
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_plugin",
        ("Aktiva:Girokonto", "-10.00"),
        ("Ausgaben:Lebensmittel", "10.00"),
        position=position,
    )

    existing = ask(reading, search(-1000), windows=(screen("debit"),))

    (found,) = existing.ids
    assert (found.autobook_id, found.file, found.line) == (ID_A, *listed_at)
    (candidate,) = existing.candidates[0].candidates
    assert (candidate.claim_key, candidate.entry.narration) == (ID_A, "vom Plugin")
    assert [o.autobook_id for o in existing.screen[0].occurrences] == [ID_A]
    round_trips(existing)


@pytest.mark.parametrize(
    ("flag", "narration", "encoded"),
    [
        (None, "vom Plugin", b'null,null,"vom Plugin"'),
        ("*", None, b'"*",null,null'),
        (None, None, b"null,null,null"),
        # Empty text is not unset: it is carried as it is, and hashes apart from null.
        ("", "", b'"",null,""'),
    ],
)
def test_a_plugin_transaction_with_no_flag_or_narration_is_listed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str | None,
    narration: str | None,
    encoded: bytes,
) -> None:
    # Beancount's types allow both to be None, and the load is clean.
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_unset",
        ("Aktiva:Girokonto", "-10.00"),
        ("Ausgaben:Lebensmittel", "10.00"),
        flag=flag,
        narration=narration,
    )

    existing = ask(reading, search(-1000), windows=(screen("debit"),))

    (found,) = existing.ids
    assert (found.autobook_id, found.entry.flag, found.entry.narration) == (
        ID_A,
        flag,
        narration,
    )
    (candidate,) = existing.candidates[0].candidates
    assert (candidate.claim_key, candidate.entry) == (ID_A, found.entry)
    assert existing.screen[0].occurrences == (
        contracts.Occurrence(ID_A, candidate.content_hash, 1, datetime.date(2026, 3, 2)),
    )
    round_trips(existing)
    # The hash keeps each of the flag, payee and narration as its own field.
    entries, _, _ = reader.load(tmp_path / "main.beancount")
    (loaded,) = [e for e in entries if isinstance(e, data.Transaction)]
    assert candidate.content_hash == identity.content_hash(loaded)
    prefix = b'["autobook-entry/1","2026-03-02",' + encoded + b","
    assert identity.encode(loaded).startswith(prefix)


def test_a_plugin_currency_outside_the_window_hides_no_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Beancount takes any text as a plugin's currency; no ledger file can spell
    # "eur". The load is clean, and the entry is listed as loaded.
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_eur",
        Leg("Aktiva:Girokonto", "-5.00", "eur"),
        Leg("Ausgaben:Lebensmittel", "5.00", "eur"),
        body=entry(narration="von Hand"),
        date="2025-01-02",
    )

    existing = ask(reading, search(-1000))

    assert [c.entry.narration for c in existing.candidates[0].candidates] == ["von Hand"]
    (found,) = existing.ids
    assert found.autobook_id == ID_A
    assert [posting.units for posting in found.entry.postings] == [
        contracts.ExistingAmount("-5.00", "eur"),
        contracts.ExistingAmount("5.00", "eur"),
    ]
    round_trips(existing)
    # The request is held to what a ledger file can spell.
    with pytest.raises(contracts.ContractError, match="not a currency name: 'eur'"):
        search(-500, currency="eur")


def test_a_candidate_carries_plugin_currencies_as_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lot = 'position.Cost(Decimal("2"), "eur", datetime.date(2026, 3, 2), "los")'
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_aktie",
        ("Aktiva:Girokonto", "-10.00"),
        ("Ausgaben:Lebensmittel", "10.00"),
        Leg("Aktiva:Depot", "3", "aktie", cost=lot),
        Leg("Ausgaben:Gebuehren", "1", "xyz", price='amount.Amount(Decimal("2"), "eur")'),
        Leg("Eigenkapital:Anfang", "-8", "eur"),
    )

    existing = ask(reading, search(-1000), windows=(screen("debit"),))

    (candidate,) = existing.candidates[0].candidates
    assert movements(candidate) == {
        (GIRO, "EUR"): "-10.00",
        (FOOD, "EUR"): "10.00",
        (DEPOT, "aktie"): "3",
        (("Ausgaben", "Gebuehren"), "xyz"): "1",
        (("Eigenkapital", "Anfang"), "eur"): "-8",
    }
    depot, fee = candidate.entry.postings[2:4]
    assert depot.cost == contracts.ExistingCost("2", "eur", datetime.date(2026, 3, 2), "los")
    assert fee.price == contracts.ExistingAmount("2", "eur")
    assert existing.ids[0].entry == candidate.entry
    assert [o.autobook_id for o in existing.screen[0].occurrences] == [ID_A]
    round_trips(existing)


# Beancount books every cost a ledger file writes before any plugin runs, so only a
# plugin can add an unbooked one; the load is still clean.
UNBOOKED = 'position.CostSpec(Decimal("1"), None, "EUR", None, None, False)'


def with_unbooked_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, autobook_id: str | None, date: str
) -> reader.Reading:
    """A hand-written match, and a plugin's transaction with an unbooked cost."""
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_unbooked",
        ("Aktiva:Girokonto", "-10.00"),
        Leg("Ausgaben:Lebensmittel", "10.00", cost=UNBOOKED),
        body=entry(narration="von Hand"),
        date=date,
        autobook_id=autobook_id,
    )
    entries, _, _ = reader.load(tmp_path / "main.beancount")
    costs = [p.cost for e in entries if isinstance(e, data.Transaction) for p in e.postings]
    assert [type(cost) for cost in costs if cost is not None] == [CostSpec]
    return reading


@pytest.mark.parametrize(
    ("autobook_id", "date"),
    [
        # In ids, whatever the request asks.
        (ID_A, "2025-01-02"),
        # A candidate for the search.
        (None, "2026-03-02"),
    ],
)
def test_an_unbooked_cost_refuses_a_request_that_carries_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, autobook_id: str | None, date: str
) -> None:
    reading = with_unbooked_cost(tmp_path, monkeypatch, autobook_id, date)

    with pytest.raises(TypeError, match=r"^<plugin>:0: a posting has an unbooked cost"):
        ask(reading, search(-1000))


def test_an_unbooked_cost_the_contract_does_not_carry_refuses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No ID and outside the window: no section would list the entry.
    reading = with_unbooked_cost(tmp_path, monkeypatch, None, "2025-01-02")

    existing = ask(reading, search(-1000), windows=(screen("debit"),))

    assert [c.entry.narration for c in existing.candidates[0].candidates] == ["von Hand"]
    assert (existing.ids, existing.screen[0].occurrences) == ((), ())


# --- A7: numbers --------------------------------------------------------------------

# Two postings in one account, so that the net movement is a sum that a short
# decimal context would round. The amounts are -(2**63) and +2**63 cents.
EXTREME = f"""\
2026-03-02 * "gross"
  autobook-id: "{ID_A}"
  Aktiva:Girokonto   -92233720368547758.00 EUR
  Aktiva:Girokonto                   -0.08 EUR
  Aktiva:Zweitkonto   92233720368547758.08 EUR
"""


def test_the_extreme_amounts_are_found_in_any_decimal_context(tmp_path: Path) -> None:
    reading = clean(tmp_path, EXTREME)

    with decimal.localcontext(prec=6):
        existing = ask(
            reading,
            search(-(2**63)),
            search(2**63, account=ZWEIT),
            windows=(screen("debit"), screen("credit", account=ZWEIT)),
        )
        round_trips(existing)

    for result in existing.candidates:
        (candidate,) = result.candidates
        assert movements(candidate) == {
            (GIRO, "EUR"): "-92233720368547758.08",
            (ZWEIT, "EUR"): "92233720368547758.08",
        }
    assert [len(result.occurrences) for result in existing.screen] == [1, 1]


@pytest.mark.parametrize("cents", [0, 2**63 + 1, -(2**63) - 1])
def test_a_search_amount_out_of_range_is_refused(tmp_path: Path, cents: int) -> None:
    with pytest.raises(contracts.ContractError, match="amount_cents: must be non-zero"):
        search(cents)
    document = contracts.serialise_existing(ask(clean(tmp_path, ""), search(-1000)))
    document["candidates"][0]["search"]["amount_cents"] = cents
    with pytest.raises(contracts.ContractError, match="amount_cents: must be non-zero"):
        contracts.parse_existing(document)


def test_a_movement_that_is_not_whole_cents_is_no_candidate(tmp_path: Path) -> None:
    reading = clean(tmp_path, entry("-10.005") + entry("-10.000", narration="genau"))

    assert candidates(reading, search(-1001)) == ()
    assert [c.entry.narration for c in candidates(reading, search(-1000))] == ["genau"]


def test_a_sum_far_beyond_any_context_is_exact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Longer than any number a ledger file can spell; a plugin can still compute it.
    # The Girokonto nets to exactly one cent: 1E+2000 and a cent take 2003 digits,
    # but the two 1E+2000 cancel each other out before the cent is added.
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_huge",
        # In this order the load's own balance check comes out at zero.
        ("Aktiva:Girokonto", "1E+2000"),
        ("Ausgaben:Lebensmittel", "-1E+2000"),
        ("Aktiva:Girokonto", "0.01"),
        ("Ausgaben:Lebensmittel", "-0.01"),
        ("Aktiva:Girokonto", "-1E+2000"),
        ("Ausgaben:Lebensmittel", "1E+2000"),
    )

    with decimal.localcontext(prec=6):
        existing = ask(reading, search(1), windows=(screen("credit"),))
        round_trips(existing)

    (candidate,) = existing.candidates[0].candidates
    assert candidate.claim_key == ID_A
    assert movements(candidate) == {(GIRO, "EUR"): "0.01", (FOOD, "EUR"): "-0.01"}
    assert [o.autobook_id for o in existing.screen[0].occurrences] == [ID_A]


def test_a_number_of_any_exponent_is_exact_and_round_trips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_tiny",
        ("Aktiva:Girokonto", "-0.01"),
        ("Ausgaben:Lebensmittel", "0.01"),
        # Cancelling in the searched account: beside the cent they would take 4999
        # digits, but they add nothing, so the sum is the cent.
        ("Aktiva:Girokonto", "1E-5000"),
        ("Aktiva:Girokonto", "-1E-5000"),
        # A seven-digit exponent in two other accounts.
        ("Aktiva:Depot", "1E-1000001"),
        ("Ausgaben:Gebuehren", "-1E-1000001"),
        # And in two more, a number 2000 digits above the cent that nothing cancels:
        # summed on its own, it takes the one digit it has.
        ("Aktiva:Zweitkonto", "1E+2000"),
        ("Eigenkapital:Anfang", "-1E+2000"),
    )

    existing = ask(reading, search(-1))
    round_trips(existing)

    (candidate,) = existing.candidates[0].candidates
    moved = movements(candidate)
    assert moved[(GIRO, "EUR")] == "-0.01"
    assert moved[(DEPOT, "EUR")] == "1E-1000001"
    assert moved[(("Ausgaben", "Gebuehren"), "EUR")] == "-1E-1000001"
    assert moved[(("Aktiva", "Zweitkonto"), "EUR")] == "1E+2000"
    assert moved[(("Eigenkapital", "Anfang"), "EUR")] == "-1E+2000"
    assert candidate.entry.postings[4].units.number == "1E-1000001"


@pytest.mark.parametrize(
    "fine",
    [
        # A zero posting moves nothing and adds nothing, at any exponent.
        ("0E-10000000000",),
        ("0E-999999999999999999",),
        # Nor do two numbers that cancel each other out.
        ("1E-999999999999999999", "-1E-999999999999999999"),
    ],
)
def test_a_fine_scale_number_beside_cash_is_summed_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fine: tuple[str, ...]
) -> None:
    # Added to the cent at its own exponent, each would take more digits than
    # memory holds.
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_fine",
        ("Aktiva:Girokonto", "-0.01"),
        ("Ausgaben:Lebensmittel", "0.01"),
        *(Leg("Aktiva:Girokonto", number, automatic=True) for number in fine),
    )

    existing = ask(reading, search(-1), windows=(screen("debit"),))

    (candidate,) = existing.candidates[0].candidates
    assert movements(candidate) == {(GIRO, "EUR"): "-0.01", (FOOD, "EUR"): "0.01"}
    assert [p.units.number for p in candidate.entry.postings[2:]] == list(fine)
    assert [o.autobook_id for o in existing.screen[0].occurrences] == [ID_A]
    round_trips(existing)


def test_a_sum_beyond_the_precision_fails_only_a_request_that_needs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exactly, the Depot's sum takes 10**18 digits.
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_beyond",
        ("Aktiva:Girokonto", "-0.02"),
        ("Ausgaben:Lebensmittel", "0.02"),
        ("Aktiva:Depot", "1"),
        Leg("Aktiva:Depot", "1E-999999999999999999", automatic=True),
        ("Eigenkapital:Anfang", "-1"),
        Leg("Eigenkapital:Anfang", "-1E-999999999999999999", automatic=True),
    )

    # A candidate carries the Depot's sum, so the request fails at once: never a
    # rounded sum, and never out of memory.
    with pytest.raises((decimal.Inexact, decimal.Rounded)):
        ask(reading, search(-2))
    # Not a candidate for one cent, and the screen sums the Girokonto alone.
    existing = ask(reading, search(-1), windows=(screen("debit"),))
    assert existing.candidates[0].candidates == ()
    assert [o.autobook_id for o in existing.screen[0].occurrences] == [ID_A]


# --- A8 and "moves" -----------------------------------------------------------------


def test_the_entry_carries_every_field_the_content_hash_covers(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        f"""\
2026-03-02 ! "Markt" "Einkauf" #urlaub #essen ^rechnung-7
  autobook-id: "{ID_A}"
  ! Aktiva:Girokonto       -10.00 EUR
  Ausgaben:Lebensmittel      5.00 USD @ 2.00 EUR
""",
    )

    existing = ask(reading, search(-1000))

    assert existing.ids[0].entry == contracts.ExistingEntry(
        date=datetime.date(2026, 3, 2),
        flag="!",
        payee="Markt",
        narration="Einkauf",
        tags=("essen", "urlaub"),
        links=("rechnung-7",),
        postings=(
            contracts.ExistingPosting(
                GIRO, "!", contracts.ExistingAmount("-10.00", "EUR"), None, None
            ),
            contracts.ExistingPosting(
                FOOD,
                None,
                contracts.ExistingAmount("5.00", "USD"),
                None,
                contracts.ExistingAmount("2.00", "EUR"),
            ),
        ),
    )
    assert existing.candidates[0].candidates[0].entry == existing.ids[0].entry
    round_trips(existing)


def test_only_a_non_zero_posting_moves_an_account(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        f"""\
2026-03-02 * "hin und her"
  autobook-id: "{ID_A}"
  Aktiva:Girokonto    100.00 EUR
  Aktiva:Girokonto   -100.00 EUR
  Aktiva:Zweitkonto     0.00 EUR
"""
        + entry(autobook_id=ID_B, narration="einfach"),
    )

    existing = ask(reading, windows=(screen("debit"), screen("credit")))

    both_ways, one_way = (found.entry for found in existing.ids)
    assert both_ways.moves(GIRO)
    assert not both_ways.moves(ZWEIT)
    assert not both_ways.moves(FOOD)
    # One posting in each account: out of the Girokonto, into Lebensmittel. A
    # posting of either sign moves its account.
    assert one_way.moves(GIRO)
    assert one_way.moves(FOOD)
    assert not one_way.moves(ZWEIT)
    # A net of zero is neither a debit nor a credit.
    assert [[o.autobook_id for o in result.occurrences] for result in existing.screen] == [
        [ID_B],
        [],
    ]


# --- A9: the screen, one load and transactions only ---------------------------------


def test_the_screen_lists_autobooks_movements_at_any_amount(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        entry(autobook_id=ID_A, narration="Kopie")
        + entry(autobook_id=ID_A, narration="Kopie")
        + entry("-77.77", autobook_id=ID_B, narration="irgendein Betrag")
        + entry("10.00", autobook_id=ID_C, narration="Eingang")
        + entry(autobook_id=ID_C, narration="Dollar", currency="USD")
        + entry(autobook_id=ID_C, narration="April", date="2026-04-01")
        + entry(autobook_id=ID_C, narration="Februar", date="2026-02-28")
        + entry(narration="ohne ID")
        + entry(autobook_id="AB-nein", narration="falsche ID")
        # Both dates of the window are in it.
        + entry(autobook_id=ID_D, narration="erster", date="2026-03-01")
        + entry(autobook_id=ID_E, narration="letzter", date="2026-03-31"),
    )
    hashes = loaded_hashes(tmp_path)

    existing = ask(reading, search(-1000), windows=(screen("debit"), screen("credit")))

    debit, credit = existing.screen
    first, second, last = (datetime.date(2026, 3, day) for day in (1, 2, 31))
    copy = contracts.Occurrence(ID_A, hashes["Kopie"], 2, second)
    assert debit.occurrences == (
        contracts.Occurrence(ID_D, hashes["erster"], 1, first),
        copy,
        copy,
        contracts.Occurrence(ID_B, hashes["irgendein Betrag"], 1, second),
        contracts.Occurrence(ID_E, hashes["letzter"], 1, last),
    )
    # ID_C is on four entries, so its count is ledger-wide, not the window's.
    assert credit.occurrences == (contracts.Occurrence(ID_C, hashes["Eingang"], 4, second),)
    round_trips(existing)


def test_the_contract_is_built_from_the_one_load(tmp_path: Path) -> None:
    reading = clean(tmp_path, entry(autobook_id=ID_A))
    (tmp_path / "main.beancount").write_text(HEADER, encoding="utf-8")

    first = ask(reading, search(-1000))
    second = ask(reading, windows=(screen("debit"),))

    assert [c.claim_key for c in first.candidates[0].candidates] == [ID_A]
    assert [o.autobook_id for o in second.screen[0].occurrences] == [ID_A]
    assert [f.autobook_id for f in first.ids] == [f.autobook_id for f in second.ids] == [ID_A]
    assert first.files == second.files


def test_only_transactions_are_listed_and_counted(tmp_path: Path) -> None:
    others = f"""\
2020-01-01 open Aktiva:Extra
  autobook-id: "{ID_A}"
2026-03-02 custom "autobook-test" "x"
  autobook-id: "{ID_A}"
2026-03-02 note Aktiva:Girokonto "x"
  autobook-id: "{ID_A}"
"""
    reading = clean(tmp_path, others + entry(autobook_id=ID_A))

    existing = ask(reading, search(-1000), windows=(screen("debit"),))

    assert [(f.autobook_id, f.count) for f in existing.ids] == [(ID_A, 1)]
    assert len(existing.candidates[0].candidates) == 1
    assert [o.count for o in existing.screen[0].occurrences] == [1]


# --- A10: the wire shape and refusals -----------------------------------------------


def full_document(tmp_path: Path) -> dict[str, Any]:
    """A document with every section filled; the second search finds nothing."""
    reading = clean(tmp_path, entry(autobook_id=ID_A))
    existing = ask(reading, search(-1000), search(-999), windows=(screen("debit"),))
    assert [len(result.candidates) for result in existing.candidates] == [1, 0]
    assert len(existing.screen[0].occurrences) == 1
    round_trips(existing)
    return contracts.serialise_existing(existing)


def test_an_entry_that_cannot_be_hashed_fails_no_bookmark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A listed hash has every entry hashed, and every answer carries the bookmarks.
    listed = "0" * 64
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_unhashable",
        ("Aktiva:Girokonto", "-10.00"),
        Leg("Ausgaben:Lebensmittel", "10.00", cost=UNBOOKED),
        body='2026-03-31 custom "autobook-reconciled" Aktiva:Girokonto -10.00 EUR\n'
        "  autobook-ledger-balance: -10.00 EUR\n"
        f'  autobook-in-transit: "{listed}"\n'
        f'  autobook-statement: "{"1" * 64}"\n',
        autobook_id=None,
    )

    (mark,) = ask(reading).bookmarks

    # Its units count: only the hash needs the cost.
    assert mark.loaded_balance_cents == -1000
    assert mark.loaded_in_transit == (contracts.InTransit(listed, 0, 0),)


@pytest.mark.parametrize(
    "numbers",
    # The last two are whole cents, but their sum takes more than 100 digits.
    [["1E+999999999"], ["1E-999999999"], ["0.001"], ["1E+200", "0.01"]],
)
def test_a_balance_that_cannot_be_given_in_cents_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, numbers: list[str]
) -> None:
    reading = with_plugin(
        tmp_path,
        monkeypatch,
        "autobook_test_existing_balance",
        *(
            Leg(account, sign + number, automatic=True)
            for number in numbers
            for account, sign in (("Aktiva:Girokonto", ""), ("Ausgaben:Lebensmittel", "-"))
        ),
        body='2026-03-31 custom "autobook-reconciled" Aktiva:Girokonto 0.00 EUR\n'
        "  autobook-ledger-balance: 0.00 EUR\n"
        f'  autobook-in-transit: "{ID_A}"\n'
        f'  autobook-statement: "{"1" * 64}"\n',
        # Unconfirmed, so no corpus row: `corpus` converts to cents on its own.
        flag="!",
    )

    (mark,) = ask(reading).bookmarks

    assert mark.loaded_balance_cents is None
    assert mark.loaded_in_transit == (contracts.InTransit(ID_A, 1, None),)


def test_the_document_names_the_contract_and_its_version(tmp_path: Path) -> None:
    document = full_document(tmp_path)

    assert document["contract"] == contracts.EXISTING_NAME
    assert document["version"] == contracts.EXISTING_VERSION


CANDIDATE = ("candidates", 0, "candidates", 0)
POSTING = (*CANDIDATE, "entry", "postings", 0)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("version",), 99, "unsupported version"),
        (("version",), True, "unsupported version"),
        (("candidates", 1, "search", "amount_cents"), -999.0, "expected an integer"),
        (("candidates", 1, "search", "amount_cents"), True, "expected an integer"),
        ((*POSTING, "units", "number"), -10.0, "number: expected a string"),
        ((*POSTING, "units", "number"), "NaN", "not a decimal number"),
        ((*CANDIDATE, "net_movements", 0, "amount"), -10.0, "amount: expected a string"),
        ((*CANDIDATE, "net_movements", 0, "amount"), "-10.01", "does not move"),
        ((*CANDIDATE, "review_fingerprint"), "0" * 64, "differs from the content hash"),
        ((*CANDIDATE, "claim_key"), "1" * 64, "not an Autobook ID"),
        ((*CANDIDATE, "claim_key"), ID_B, "not the ID of an entry listed in ids"),
        ((*CANDIDATE, "entry", "narration"), "anders", "not the ID of an entry listed"),
        (("ids", 0, "line"), True, "line: expected an integer or null"),
        (("ids", 0, "line"), "3", "line: expected an integer or null"),
        (("ids", 0, "file"), 3, "file: expected a string"),
        # The request is held to a ledger file's spelling.
        (("candidates", 0, "search", "account"), ["Aktiva:Girokonto"], "may not contain"),
        (("screen", 0, "window", "account"), ["Aktiva:Girokonto"], "may not contain"),
        (("candidates", 0, "search", "currency"), "eur", "not a currency name"),
        (("screen", 0, "window", "currency"), "eur", "not a currency name"),
        # An entry's values only to non-empty text.
        ((*POSTING, "account"), ["Aktiva", ""], "must not be empty"),
        ((*POSTING, "units", "currency"), "", "currency: must not be empty"),
        ((*CANDIDATE, "net_movements", 1, "account"), [], "non-empty tuple"),
        ((*CANDIDATE, "net_movements", 1, "currency"), "", "currency: must not be empty"),
        (("screen", 0, "window", "sign"), "out", "expected one of"),
        (("screen", 0, "window", "date_to"), "2026-02-01", "is before date_from"),
        (("screen", 0, "occurrences", 0, "autobook_id"), ID_B, "not as in ids"),
        (("screen", 0, "occurrences", 0, "count"), 2, "not as in ids"),
        (("screen", 0, "occurrences", 0, "date"), "20260302", "expected YYYY-MM-DD"),
        (("screen", 0, "occurrences", 0, "date"), "2026-03-01", "not as in ids"),
        (("screen", 0, "occurrences", 0, "review_fingerprint"), "0" * 64, "not as in ids"),
        (("screen", 0, "occurrences"), [], "not as in ids"),
        (("ids", 0, "entry", "date"), "2026-03-01", "not the ID of an entry listed"),
        (("ids", 0, "content_hash"), "0" * 64, "not the ID of an entry listed"),
        (("ids", 0, "content_hash"), "0" * 63, "content_hash: "),
        (("screen", 0, "window", "date_from"), "2026-03-03", "not as in ids"),
        (("screen", 0, "window", "account"), ["Aktiva", "Tresor"], "not as in ids"),
        (("screen", 0, "window", "currency"), "USD", "not as in ids"),
        (("screen", 0, "window", "sign"), "credit", "not as in ids"),
        (("ids", 0, "count"), 2, "not the number of entries"),
        (("ids", 0, "autobook_id"), f"{ID_A}\n", "not an Autobook ID"),
        (("ids", 0, "surprise"), 1, "unknown field"),
        (("errors",), ["main.beancount:3: boom"], "only from a load with no errors"),
    ],
)
def test_parse_refuses(
    tmp_path: Path, path: tuple[str | int, ...], value: object, message: str
) -> None:
    document = full_document(tmp_path)
    target: Any = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    with pytest.raises(contracts.ContractError, match=message):
        contracts.parse_existing(document)


def test_an_occurrence_may_not_stand_for_an_entry_another_one_has(tmp_path: Path) -> None:
    # Each is that of an entry in ids, so only their number shows the wrong one.
    body = entry(autobook_id=ID_A) + entry(autobook_id=ID_A, date="2026-03-20")
    document = contracts.serialise_existing(
        ask(clean(tmp_path, body), windows=(screen("debit"),))
    )
    first, second = document["screen"][0]["occurrences"]
    assert (first["date"], second["date"]) == ("2026-03-02", "2026-03-20")
    contracts.parse_existing(document)

    second.update(first)

    with pytest.raises(contracts.ContractError, match="occurrences: not as in ids"):
        contracts.parse_existing(document)


@pytest.mark.parametrize(
    ("which", "digest", "message"),
    [
        (1, "the first's", "is that of an entry that differs from this one"),
        (2, "0" * 64, "is not that of the same entry listed before"),
    ],
)
def test_entries_have_one_content_hash_if_they_are_alike_and_only_then(
    tmp_path: Path, which: int, digest: str, message: str
) -> None:
    body = (
        entry(autobook_id=ID_A)
        + entry(autobook_id=ID_B, narration="letzter")
        + entry(autobook_id=ID_C)
    )
    document = contracts.serialise_existing(ask(clean(tmp_path, body)))
    first, other, alike = (found["content_hash"] for found in document["ids"])
    assert first == alike != other
    contracts.parse_existing(document)

    document["ids"][which]["content_hash"] = first if digest == "the first's" else digest

    with pytest.raises(
        contracts.ContractError, match=rf"ids\[{which}\]\.content_hash: {message}"
    ):
        contracts.parse_existing(document)


def test_a_document_whose_postings_no_reader_can_sum_is_refused(tmp_path: Path) -> None:
    body = (
        f'2026-03-02 * "gebucht"\n  autobook-id: "{ID_A}"\n'
        "  Aktiva:Girokonto  -10.00 EUR\n"
        "  Aktiva:Girokonto  -5.00 EUR\n"
        "  Ausgaben:Lebensmittel  15.00 EUR\n"
    )
    document = contracts.serialise_existing(
        ask(clean(tmp_path, body), windows=(screen("debit"),))
    )
    document["ids"][0]["entry"]["postings"][0]["units"]["number"] = "-1E+200"

    with pytest.raises(contracts.ContractError, match="needs more than 100 digits"):
        contracts.parse_existing(document)


def test_parse_takes_entry_accounts_and_currencies_as_loaded(tmp_path: Path) -> None:
    document = full_document(tmp_path)
    # One posting, in ids and in the candidate alike, and its net movement. The
    # reader splits an account at ":", so it never writes such a component itself.
    loaded = (["Ausgaben", "Lebens:mittel"], "eur")
    for listed in (document["ids"][0], document["candidates"][0]["candidates"][0]):
        posting = listed["entry"]["postings"][1]
        posting["account"], posting["units"]["currency"] = loaded
    movement = document["candidates"][0]["candidates"][0]["net_movements"][1]
    movement["account"], movement["currency"] = loaded

    existing = contracts.parse_existing(document)

    posting = existing.ids[0].entry.postings[1]
    assert (posting.account, posting.units.currency) == (("Ausgaben", "Lebens:mittel"), "eur")
    assert contracts.serialise_existing(existing) == document


# An exponent beyond what Decimal can hold (about 10**18): the text pattern allows it.
UNHOLDABLE = "1E+99999999999999999999"


@pytest.mark.parametrize(
    "path",
    [
        (*CANDIDATE, "net_movements", 0, "amount"),
        (*CANDIDATE, "net_movements", 1, "amount"),
        (*POSTING, "units", "number"),
        ("ids", 0, "entry", "postings", 0, "units", "number"),
    ],
)
@pytest.mark.parametrize("traps", [True, False])
def test_a_number_decimal_cannot_hold_is_refused_in_any_context(
    tmp_path: Path, path: tuple[str | int, ...], traps: bool
) -> None:
    document = full_document(tmp_path)
    target: Any = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = UNHOLDABLE

    # Whether the caller's context raises on such text or makes it NaN, the
    # answer is the same refusal.
    context = decimal.Context(traps=[decimal.InvalidOperation] if traps else [])
    with (
        decimal.localcontext(context),
        pytest.raises(contracts.ContractError, match="not a number Decimal can hold"),
    ):
        contracts.parse_existing(document)


def test_a_ledger_with_a_load_error_refuses_to_build_the_contract(tmp_path: Path) -> None:
    unbalanced = """\
2026-03-03 * "schief"
  Aktiva:Girokonto       -10.00 EUR
  Ausgaben:Lebensmittel    9.00 EUR
"""
    reading = read(tmp_path, entry(autobook_id=ID_A) + unbalanced)

    assert reading.errors
    assert [f.path for f in reading.files] == [tmp_path / "main.beancount"]
    assert reading.root_names.assets == "Aktiva"
    with pytest.raises(reader.LedgerLoadError, match="load error"):
        ask(reading, search(-1000))
