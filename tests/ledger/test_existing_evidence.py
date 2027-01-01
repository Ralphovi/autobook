"""The ``existing`` contract's trade evidence and settlement-window evidence.

Design: proposal 0005 sections 18.1 (*What other lines may not take*, the
settlement screen) and 4.4. Every ledger here is invented and written to a
temporary directory.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pytest
from beancount.core import data

from autobook import contracts
from autobook.book import identity, reader

GIRO = ("Aktiva", "Girokonto")
ZWEIT = ("Aktiva", "Zweitkonto")
DEPOT = ("Aktiva", "Depot")
CLEARING = ("Aktiva", "Broker", "Clearing")
RETIRED = ("Aktiva", "Broker", "Alt")
FOOD = ("Ausgaben", "Lebensmittel")

ID_A = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKA"

# The Franken account's ``open`` names CHF: that alone does not make CHF known.
HEADER = """\
option "name_assets" "Aktiva"
option "name_liabilities" "Passiva"
option "name_equity" "Eigenkapital"
option "name_income" "Einnahmen"
option "name_expenses" "Ausgaben"
2020-01-01 open Aktiva:Girokonto
2020-01-01 open Aktiva:Zweitkonto
2020-01-01 open Aktiva:Depot
2020-01-01 open Aktiva:Franken CHF
2020-01-01 open Aktiva:Broker:Clearing
2020-01-01 open Aktiva:Broker:Alt
2020-01-01 open Ausgaben:Lebensmittel
2020-01-01 open Ausgaben:Gebuehren
2020-01-01 open Eigenkapital:Anfang
"""

MARCH = (datetime.date(2026, 3, 1), datetime.date(2026, 3, 31))


def txn(
    narration: str, *postings: str, date: str = "2026-03-02", autobook_id: str | None = None
) -> str:
    meta = "" if autobook_id is None else f'  autobook-id: "{autobook_id}"\n'
    return f'{date} * "{narration}"\n{meta}' + "".join(f"  {p}\n" for p in postings)


def clean(tmp_path: Path, body: str) -> reader.Reading:
    main = tmp_path / "main.beancount"
    main.write_text(HEADER + body, encoding="utf-8")
    reading = reader.read(main, (GIRO, ZWEIT))
    assert reading.errors == ()
    return reading


def ask(
    reading: reader.Reading,
    *searches: contracts.ExistingSearch,
    clearing: tuple[tuple[str, ...], ...] = (CLEARING, RETIRED),
    settlement: tuple[tuple[str, ...], ...] = (GIRO,),
    known: tuple[str, ...] = ("EUR", "USD"),
    windows: tuple[Any, ...] = (),
) -> contracts.ExistingContract:
    return reading.existing(
        contracts.ExistingRequest(
            searches=searches,
            screen_windows=(),
            clearing_accounts=clearing,
            settlement_accounts=settlement,
            known_currencies=known,
            settlement_windows=windows,
            balance_queries=(),
        )
    )


def search(
    cents: int, account: tuple[str, ...] = GIRO, currency: str = "EUR"
) -> contracts.ExistingSearch:
    return contracts.ExistingSearch(account, currency, cents, *MARCH)


def window(account: tuple[str, ...] = GIRO) -> Any:
    return contracts.SettlementWindow(account, *MARCH)


def flag_of(reading: reader.Reading, one: contracts.ExistingSearch, **inputs: Any) -> bool:
    """The flag of the one candidate ``one`` finds."""
    ((candidate,),) = [result.candidates for result in ask(reading, one, **inputs).candidates]
    return candidate.trade_evidence


def settled(
    reading: reader.Reading, account: tuple[str, ...] = GIRO, **inputs: Any
) -> dict[str, bool]:
    """The narration and flag of every settlement entry of ``account`` in March."""
    (result,) = ask(reading, windows=(window(account),), **inputs).settlement
    assert result.window == window(account)
    return {str(found.entry.narration): found.trade_evidence for found in result.entries}


# --- B1: each branch sets the flag on its own ---------------------------------------


@pytest.mark.parametrize("account", ["Aktiva:Broker:Clearing", "Aktiva:Broker:Alt"])
def test_a_movement_of_an_active_or_retired_clearing_account_is_evidence(
    tmp_path: Path, account: str
) -> None:
    reading = clean(
        tmp_path, txn("kauf", "Aktiva:Girokonto  -100.00 EUR", f"{account}  100.00 EUR")
    )

    assert flag_of(reading, search(-10000)) is True
    assert settled(reading) == {"kauf": True}
    # It is the passed-in list that makes it one, not the account's name.
    assert flag_of(reading, search(-10000), clearing=()) is False


def test_three_movements_with_a_settlement_account_are_evidence(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        txn(
            "mit Gebuehr",
            "Aktiva:Girokonto       -105.00 EUR",
            "Ausgaben:Lebensmittel   100.00 EUR",
            "Ausgaben:Gebuehren        5.00 EUR",
        ),
    )

    assert flag_of(reading, search(-10500)) is True
    assert settled(reading) == {"mit Gebuehr": True}
    assert flag_of(reading, search(-10500), settlement=()) is False
    # Any passed-in settlement account, not only the searched one.
    assert flag_of(reading, search(-10500), settlement=(FOOD,)) is True


def test_a_posting_held_at_cost_is_evidence(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        txn("Anteile", "Aktiva:Zweitkonto  -100.00 EUR", "Aktiva:Depot  2 TEIL {50.00 EUR}"),
    )

    assert flag_of(reading, search(-10000, ZWEIT)) is True


# A security's units booked through equity beside the cash: no cost and no price.
TRADING = txn(
    "Handelskonten",
    "Aktiva:Zweitkonto      -10.00 EUR",
    "Ausgaben:Lebensmittel   10.00 EUR",
    "Aktiva:Depot                1 ACME",
    "Eigenkapital:Anfang        -1 ACME",
)


@pytest.mark.parametrize(
    "price",
    [
        pytest.param(("-10.00 EUR @ 1.00 CHF", "10.00 CHF"), id="price-currency-unknown"),
        pytest.param(("-10.00 CHF @ 1.00 EUR", "10.00 EUR"), id="units-currency-unknown"),
    ],
)
def test_a_price_outside_the_known_currencies_is_evidence(
    tmp_path: Path, price: tuple[str, str]
) -> None:
    mine, other = price
    reading = clean(
        tmp_path,
        txn("Wechsel", f"Aktiva:Girokonto  {mine}", f"Ausgaben:Lebensmittel  {other}"),
    )

    assert settled(reading) == {"Wechsel": True}
    # Only the passed-in currencies are known, not one an ``open`` names.
    assert settled(reading, known=("EUR", "USD", "CHF")) == {"Wechsel": False}


def test_a_declared_security_is_no_known_currency(tmp_path: Path) -> None:
    # Both postings are in EUR, so only the price's currency is a security's. It is
    # passed in as a known currency too: the declaration wins.
    reading = clean(
        tmp_path,
        '2020-01-01 commodity ACME\n  isin: "XX0000000001"\n'
        + txn(
            "bewertet",
            "Aktiva:Girokonto       -10.00 EUR @ 2.00 ACME",
            "Ausgaben:Lebensmittel   10.00 EUR @ 2.00 ACME",
        ),
    )

    assert flag_of(reading, search(-1000), known=("EUR", "ACME")) is True


# --- B2 and B3: what does not set the flag ------------------------------------------


def test_plain_cash_entries_are_no_evidence(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        txn("zwei", "Aktiva:Girokonto  -10.00 EUR", "Ausgaben:Lebensmittel  10.00 EUR")
        + txn(
            "drei ohne Abrechnungskonto",
            "Aktiva:Zweitkonto      -105.00 EUR",
            "Ausgaben:Lebensmittel   100.00 EUR",
            "Ausgaben:Gebuehren        5.00 EUR",
        )
        + txn(
            "bekannte Waehrungen",
            "Aktiva:Girokonto       -10.00 EUR @ 1.10 USD",
            "Ausgaben:Lebensmittel   11.00 USD",
        ),
    )

    assert settled(reading) == {"zwei": False, "bekannte Waehrungen": False}
    assert settled(reading, ZWEIT) == {"drei ohne Abrechnungskonto": False}


@pytest.mark.parametrize(
    "zero",
    [
        pytest.param("Aktiva:Broker:Clearing  0.00 EUR", id="clearing"),
        pytest.param("Aktiva:Broker:Alt  0.00 EUR", id="retired-clearing"),
        # The memo leg is a third posting, but not a third movement.
        pytest.param("Ausgaben:Gebuehren  0.00 EUR", id="memo"),
        pytest.param("Aktiva:Girokonto  0.00 EUR", id="memo-on-the-settlement-account"),
    ],
)
def test_a_zero_posting_adds_no_evidence(tmp_path: Path, zero: str) -> None:
    reading = clean(
        tmp_path,
        txn("Markt", "Aktiva:Girokonto  -10.00 EUR", "Ausgaben:Lebensmittel  10.00 EUR", zero),
    )

    assert flag_of(reading, search(-1000)) is False
    assert settled(reading) == {"Markt": False}


def test_three_movements_need_one_on_the_settlement_account_itself(tmp_path: Path) -> None:
    reading = clean(
        tmp_path,
        txn(
            "nur Notiz",
            "Aktiva:Zweitkonto      -105.00 EUR",
            "Ausgaben:Lebensmittel   100.00 EUR",
            "Ausgaben:Gebuehren        5.00 EUR",
            "Aktiva:Girokonto          0.00 EUR",
        ),
    )

    assert flag_of(reading, search(-10500, ZWEIT)) is False


# --- B4: the settlement section -----------------------------------------------------


def test_the_settlement_section_holds_every_movement_of_the_account(tmp_path: Path) -> None:
    def cash(amount: str, narration: str, **kw: Any) -> str:
        other = amount[1:] if amount.startswith("-") else f"-{amount}"
        return txn(
            narration,
            f"Aktiva:Girokonto  {amount} EUR",
            f"Ausgaben:Lebensmittel  {other} EUR",
            **kw,
        )

    reading = clean(
        tmp_path,
        # Padded before every entry in the window that moves the account.
        "2026-03-01 pad Aktiva:Girokonto Eigenkapital:Anfang\n"
        "2026-03-02 balance Aktiva:Girokonto  50.00 EUR\n"
        + cash("-10.00", "davor", date="2026-02-28")
        + cash("-10.00", "erster", date="2026-03-01")
        + cash("-77.77", "anderer Betrag", autobook_id=ID_A)
        + txn("hin und her", "Aktiva:Girokonto  100.00 EUR", "Aktiva:Girokonto  -100.00 EUR")
        + txn(
            "nur Null",
            "Aktiva:Girokonto          0.00 EUR",
            "Aktiva:Zweitkonto        -5.00 EUR",
            "Ausgaben:Lebensmittel     5.00 EUR",
        )
        + txn("Verrechnung", "Aktiva:Girokonto  95.00 EUR", "Aktiva:Broker:Alt  -95.00 EUR")
        + cash("-10.00", "letzter", date="2026-03-31")
        + cash("-10.00", "danach", date="2026-04-01"),
    )
    entries, _, _ = reader.load(tmp_path / "main.beancount")
    loaded = {
        str(e.narration): identity.content_hash(e)
        for e in entries
        if isinstance(e, data.Transaction)
    }
    # The pad did generate an entry in the window that moves the account.
    (padding,) = [e for e in entries if isinstance(e, data.Transaction) and e.flag == "P"]
    assert MARCH[0] <= padding.date <= MARCH[1]
    assert padding.postings[0].account == "Aktiva:Girokonto"
    assert all(p.units is not None and p.units.number != 0 for p in padding.postings)

    existing = ask(reading, search(-1000), windows=(window(), window(DEPOT), window(ZWEIT)))

    giro, depot, zweit = existing.settlement
    assert [result.window for result in existing.settlement] == [
        window(),
        window(DEPOT),
        window(ZWEIT),
    ]
    assert [(found.entry.narration, found.trade_evidence) for found in giro.entries] == [
        ("erster", False),
        ("anderer Betrag", False),
        ("hin und her", False),
        ("Verrechnung", True),
        ("letzter", False),
    ]
    assert depot.entries == ()
    assert [found.entry.narration for found in zweit.entries] == ["nur Null"]
    for found in giro.entries:
        assert found.content_hash == loaded[str(found.entry.narration)]
        assert found.review_fingerprint == found.content_hash
    by_name = {found.entry.narration: found for found in giro.entries}
    assert by_name["anderer Betrag"].claim_key == ID_A
    assert by_name["erster"].claim_key == by_name["erster"].content_hash
    assert by_name["hin und her"].net_movements == (contracts.NetMovement(GIRO, "EUR", "0"),)
    # An entry that is also a candidate is the same object in both sections.
    (result,) = existing.candidates
    assert result.candidates == (by_name["erster"], by_name["letzter"])


# --- B5: the wire shape -------------------------------------------------------------


def full_document(tmp_path: Path) -> dict[str, Any]:
    """A document with a candidate and a settlement entry, both Autobook's."""
    reading = clean(
        tmp_path,
        txn(
            "kauf",
            "Aktiva:Girokonto  -100.00 EUR",
            "Aktiva:Broker:Clearing  100.00 EUR",
            autobook_id=ID_A,
        ),
    )
    existing = ask(reading, search(-10000), windows=(window(),))
    assert [len(result.candidates) for result in existing.candidates] == [1]
    assert [len(result.entries) for result in existing.settlement] == [1]
    assert contracts.parse_existing(contracts.serialise_existing(existing)) == existing
    assert contracts.existing_from_json(contracts.existing_to_json(existing)) == existing
    return contracts.serialise_existing(existing)


def test_the_document_carries_the_flag_and_the_settlement_section(tmp_path: Path) -> None:
    document = full_document(tmp_path)

    assert document["version"] == contracts.EXISTING_VERSION
    (candidate,) = document["candidates"][0]["candidates"]
    (result,) = document["settlement"]
    assert result["window"] == {
        "account": ["Aktiva", "Girokonto"],
        "date_from": "2026-03-01",
        "date_to": "2026-03-31",
    }
    assert result["entries"] == [candidate]
    assert candidate["trade_evidence"] is True
    assert "file" not in candidate
    assert "line" not in candidate


def test_parse_refuses_the_previous_version(tmp_path: Path) -> None:
    document = full_document(tmp_path)
    document["version"] = contracts.EXISTING_VERSION - 1

    with pytest.raises(contracts.ContractError, match="unsupported version"):
        contracts.parse_existing(document)


CANDIDATE = ("candidates", 0, "candidates", 0)
SETTLED = ("settlement", 0, "entries", 0)


def _at(document: dict[str, Any], path: tuple[str | int, ...]) -> Any:
    target: Any = document
    for key in path:
        target = target[key]
    return target


@pytest.mark.parametrize("value", [1.0, 0.0, 1, 0, "true", None])
@pytest.mark.parametrize("listed", [CANDIDATE, SETTLED], ids=["candidate", "settlement"])
def test_parse_refuses_a_flag_that_is_no_boolean(
    tmp_path: Path, listed: tuple[str | int, ...], value: object
) -> None:
    document = full_document(tmp_path)
    _at(document, listed)["trade_evidence"] = value

    with pytest.raises(contracts.ContractError, match="trade_evidence: expected true or false"):
        contracts.parse_existing(document)


@pytest.mark.parametrize("value", [True, -100.0])
@pytest.mark.parametrize(
    ("path", "message"),
    [
        ((*SETTLED, "net_movements", 0, "amount"), "amount: expected a string"),
        ((*SETTLED, "entry", "postings", 0, "units", "number"), "number: expected a string"),
        (("candidates", 0, "search", "amount_cents"), "amount_cents: expected an integer"),
        ((*SETTLED, "entry", "flag"), "flag: expected a string"),
    ],
)
def test_parse_refuses_a_bool_or_float_amount_or_entry_flag(
    tmp_path: Path, path: tuple[str | int, ...], message: str, value: object
) -> None:
    document = full_document(tmp_path)
    _at(document, path[:-1])[path[-1]] = value

    with pytest.raises(contracts.ContractError, match=message):
        contracts.parse_existing(document)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("settlement", 0, "window", "account"), ["Aktiva", "Depot"], "does not move"),
        (("settlement", 0, "window", "date_from"), "2026-03-03", "outside the window"),
        (("settlement", 0, "window", "date_to"), "2026-03-01", "outside the window"),
        (("settlement", 0, "window", "account"), ["Aktiva:Girokonto"], "may not contain"),
        ((*SETTLED, "claim_key"), ID_A[:-1] + "B", "not the ID of an entry listed in ids"),
        ((*SETTLED, "file"), "main.beancount", "unknown field"),
    ],
)
def test_parse_holds_the_settlement_section_to_the_same_rules(
    tmp_path: Path, path: tuple[str | int, ...], value: object, message: str
) -> None:
    document = full_document(tmp_path)
    _at(document, path[:-1])[path[-1]] = value

    with pytest.raises(contracts.ContractError, match=message):
        contracts.parse_existing(document)


@pytest.mark.parametrize(
    ("listed", "field"),
    [((), "settlement"), (CANDIDATE, "trade_evidence"), (SETTLED, "trade_evidence")],
)
def test_parse_refuses_a_missing_section_or_flag(
    tmp_path: Path, listed: tuple[str | int, ...], field: str
) -> None:
    document = full_document(tmp_path)
    del _at(document, listed)[field]

    with pytest.raises(contracts.ContractError, match=f"missing field.*{field}"):
        contracts.parse_existing(document)


INPUTS: dict[str, tuple[Any, ...]] = {
    "clearing_accounts": (),
    "settlement_accounts": (),
    "known_currencies": (),
    "settlement_windows": (),
    "balance_queries": (),
}


@pytest.mark.parametrize("omitted", list(INPUTS))
def test_every_new_request_input_is_required(omitted: str) -> None:
    given = {name: value for name, value in INPUTS.items() if name != omitted}

    with pytest.raises(TypeError, match=omitted):
        contracts.ExistingRequest((), (), **given)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("clearing_accounts", (("Aktiva:Depot",),), "may not contain"),
        ("clearing_accounts", ("Aktiva",), "non-empty tuple"),
        ("clearing_accounts", [CLEARING], "expected a tuple"),
        ("settlement_accounts", (("Aktiva:Girokonto",),), "may not contain"),
        ("settlement_accounts", [GIRO], "expected a tuple"),
        ("known_currencies", ("eur",), "not a currency name"),
        ("known_currencies", "EUR", "expected a tuple"),
        ("settlement_windows", (GIRO,), "expected a SettlementWindow"),
        ("balance_queries", (GIRO,), "expected a BalanceQuery"),
    ],
)
def test_a_request_input_of_the_wrong_shape_is_refused(
    field: str, value: object, message: str
) -> None:
    given: dict[str, Any] = {**INPUTS, field: value}

    with pytest.raises(contracts.ContractError, match=message):
        contracts.ExistingRequest((), (), **given)


# --- B6: the securities come from the load ------------------------------------------


@pytest.mark.parametrize(
    ("declaration", "evidence"),
    [
        pytest.param('\n  isin: "XX0000000001"', True, id="isin"),
        pytest.param('\n  ofx-secid: "000000000"', True, id="ofx-secid"),
        pytest.param("\n  security: TRUE", True, id="security-true"),
        pytest.param('\n  name: "Acme"', False, id="none-of-the-three"),
        pytest.param("\n  security: FALSE", False, id="security-false"),
    ],
)
def test_a_posting_in_a_declared_security_is_evidence(
    tmp_path: Path, declaration: str, evidence: bool
) -> None:
    reading = clean(tmp_path, f"2020-01-01 commodity ACME{declaration}\n" + TRADING)

    assert flag_of(reading, search(-1000, ZWEIT)) is evidence
    # Passing it in as a currency does not undo the declaration.
    assert flag_of(reading, search(-1000, ZWEIT), known=("EUR", "ACME")) is evidence
