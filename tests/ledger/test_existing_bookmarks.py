"""Bookmarks in the ``existing`` contract: how far each account is reconciled.

Design: proposal 0005 sections 4.4 (the contract), 8.2 (no entry on or before a
bookmark is a new match candidate) and 11.3 (which ``custom "autobook-reconciled"``
directive is the bookmark). Beancount checks nothing about such a directive
(``test_custom_bookmark``), so every one the reader does not count here loads
without an error. Every ledger is invented and written to a temporary directory.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from autobook import contracts
from autobook.book import reader

GIRO = ("Aktiva", "Bank", "Girokonto")
ZWEIT = ("Aktiva", "Bank", "Zweitkonto")
# Configured, but never opened.
FEHLT = ("Aktiva", "Bank", "Fehlt")
SOURCES = (GIRO, ZWEIT, FEHLT)

# The Girokonto is open from 2026-01-15 to 2026-06-30 and allows only EUR; the
# Zweitkonto allows any currency; the Tresor is no statement account.
HEADER = """\
option "name_assets" "Aktiva"
option "name_liabilities" "Passiva"
option "name_equity" "Eigenkapital"
option "name_income" "Einnahmen"
option "name_expenses" "Ausgaben"
include "autobook.beancount"
2026-01-15 open Aktiva:Bank:Girokonto EUR
2026-06-30 close Aktiva:Bank:Girokonto
2020-01-01 open Aktiva:Bank:Zweitkonto
2020-01-01 open Aktiva:Tresor EUR
2020-01-01 open Ausgaben:Lebensmittel
"""

# The owned file repeats the root names, as an included file must.
OWNED_HEADER = """\
option "name_assets" "Aktiva"
option "name_liabilities" "Passiva"
option "name_equity" "Eigenkapital"
option "name_income" "Einnahmen"
option "name_expenses" "Ausgaben"
"""

S1 = "1" * 64
S2 = "2" * 64
S3 = "3" * 64
ID_A = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKA"
ID_B = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKB"
ID_C = "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKC"
HASH = "0123456789abcdef" * 4


def directive(
    on: str,
    *,
    values: str = "Aktiva:Bank:Girokonto 1234.56 EUR",
    ledger: str | None = "1284.56 EUR",
    statement: str | None = f'"{S1}"',
    in_transit: str | None = None,
    extra: str = "",
) -> str:
    """One bookmark directive; each metadata value is ledger text, None leaves it out."""
    text = f'{on} custom "autobook-reconciled" {values}\n'
    for key, value in (
        ("autobook-ledger-balance", ledger),
        ("autobook-in-transit", in_transit),
        ("autobook-statement", statement),
    ):
        if value is not None:
            text += f"  {key}: {value}\n"
    return text + extra


def read(tmp_path: Path, main: str = "", owned: str = "") -> reader.Reading:
    (tmp_path / "main.beancount").write_text(HEADER + main, encoding="utf-8")
    (tmp_path / "autobook.beancount").write_text(OWNED_HEADER + owned, encoding="utf-8")
    return reader.read(tmp_path / "main.beancount", SOURCES)


def answer(
    reading: reader.Reading, *searches: contracts.ExistingSearch
) -> contracts.ExistingContract:
    """``existing`` as the other side of the wire reads it, from a load with no errors."""
    assert reading.errors == ()
    existing = reading.existing(
        contracts.ExistingRequest(
            searches=searches,
            screen_windows=(),
            clearing_accounts=(),
            settlement_accounts=(),
            known_currencies=(),
            settlement_windows=(),
            balance_queries=(),
        )
    )
    parsed = contracts.parse_existing(contracts.serialise_existing(existing))
    assert parsed == existing
    assert contracts.existing_from_json(contracts.existing_to_json(existing)) == existing
    return parsed


def place(tmp_path: Path, name: str, start: str, occurrence: int = 0) -> tuple[str, int]:
    """The file and line of the ``occurrence``-th line of ``name`` that starts so."""
    path = tmp_path / name
    lines = path.read_text(encoding="utf-8").splitlines()
    found = [number for number, line in enumerate(lines, 1) if line.startswith(start)]
    return str(path), found[occurrence]


# --- the newest valid directive is the bookmark -------------------------------------


def test_the_newest_directive_of_each_account_and_currency_is_the_bookmark(
    tmp_path: Path,
) -> None:
    zweit = "Aktiva:Bank:Zweitkonto"
    reading = read(
        tmp_path,
        # The newest of the Girokonto's is in the included file, not the last one
        # in the main file, and the main file writes its own out of date order.
        main=directive("2026-02-28", values="Aktiva:Bank:Girokonto 2.00 EUR")
        + directive("2026-01-31", values="Aktiva:Bank:Girokonto 1.00 EUR")
        + directive(
            "2026-04-30", values=f"{zweit} 0.00 EUR", ledger="0.00 EUR", statement=f'"{S3}"'
        ),
        owned=directive(
            "2026-03-31",
            values="Aktiva:Bank:Girokonto -12.34 EUR",
            ledger="-62.30 EUR",
            statement=f'"{S2}"',
            in_transit=f'"{ID_A} {HASH}"',
        )
        + directive("2026-03-31", values=f"{zweit} 1000 USD", ledger="999.5 USD"),
    )

    existing = answer(reading)

    assert existing.invalid_bookmarks == ()
    assert existing.bookmarks == (
        contracts.Bookmark(
            GIRO,
            "EUR",
            date(2026, 3, 31),
            -1234,
            -6230,
            (ID_A, HASH),
            S2,
            *place(tmp_path, "autobook.beancount", "2026-03-31"),
            0,
            (contracts.InTransit(ID_A, 0, 0), contracts.InTransit(HASH, 0, 0)),
        ),
        contracts.Bookmark(
            ZWEIT,
            "EUR",
            date(2026, 4, 30),
            0,
            0,
            (),
            S3,
            *place(tmp_path, "main.beancount", "2026-04-30"),
            0,
            (),
        ),
        contracts.Bookmark(
            ZWEIT,
            "USD",
            date(2026, 3, 31),
            100000,
            99950,
            (),
            S1,
            *place(tmp_path, "autobook.beancount", "2026-03-31", 1),
            0,
            (),
        ),
    )
    assert all(
        type(cents) is int
        for found in existing.bookmarks
        for cents in (found.bank_balance_cents, found.ledger_balance_cents)
    )


def test_a_directive_dated_on_the_open_or_the_close_date_counts(tmp_path: Path) -> None:
    for name, on in (("open", "2026-01-15"), ("close", "2026-06-30")):
        directory = tmp_path / name
        directory.mkdir()

        existing = answer(read(directory, owned=directive(on)))

        assert existing.invalid_bookmarks == ()
        assert [(b.account, b.through_date) for b in existing.bookmarks] == [
            (GIRO, date.fromisoformat(on))
        ]


# --- an invalid directive is reported and does not count ----------------------------


@pytest.mark.parametrize(
    ("on", "values", "reason"),
    [
        pytest.param(
            "2026-02-28",
            "Aktiva:Tresor 1.00 EUR",
            "not a statement account",
            id="not-configured",
        ),
        pytest.param(
            "2026-02-28",
            "Aktiva:Bank:Unbekannt 1.00 EUR",
            "not a statement account",
            id="not-configured-and-never-opened",
        ),
        pytest.param(
            "2026-02-28",
            "Aktiva:Bank:Fehlt 1.00 EUR",
            "account not open on this date",
            id="configured-and-never-opened",
        ),
        pytest.param(
            "2026-01-14",
            "Aktiva:Bank:Girokonto 1.00 EUR",
            "account not open on this date",
            id="the-day-before-open",
        ),
        pytest.param(
            "2026-07-01",
            "Aktiva:Bank:Girokonto 1.00 EUR",
            "account not open on this date",
            id="the-day-after-close",
        ),
        pytest.param(
            "2026-02-28",
            "Aktiva:Bank:Girokonto 1.00 USD",
            "currency not allowed by the account's open",
            id="currency-not-allowed",
        ),
    ],
)
def test_an_account_that_cannot_be_bookmarked_is_reported(
    tmp_path: Path, on: str, values: str, reason: str
) -> None:
    # The ledger balance is in the directive's own currency, so only the account
    # is at fault.
    currency = values.rsplit(" ", 1)[1]
    reading = read(
        tmp_path,
        main=directive("2026-01-31"),
        owned=directive(on, values=values, ledger=f"1.00 {currency}"),
    )

    existing = answer(reading)

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*place(tmp_path, "autobook.beancount", on), reason)
    ]
    assert [(b.account, b.currency, b.through_date) for b in existing.bookmarks] == [
        (GIRO, "EUR", date(2026, 1, 31))
    ]


VALUES = "not an account and an amount"
BALANCE = "bank balance is not whole cents"
LEDGER = "autobook-ledger-balance is missing or not whole cents in the directive's currency"
STATEMENT = "autobook-statement is missing or not 64 lowercase hex digits"
TRANSIT = "autobook-in-transit is not canonical identities"


@pytest.mark.parametrize(
    "earlier", [pytest.param(True, id="earlier"), pytest.param(False, id="only")]
)
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        # What the directive's values are.
        pytest.param({"values": "Aktiva:Bank:Girokonto"}, VALUES, id="no-amount"),
        pytest.param({"values": "1.00 EUR"}, VALUES, id="no-account"),
        pytest.param({"values": "1.00 EUR Aktiva:Bank:Girokonto"}, VALUES, id="swapped"),
        pytest.param(
            {"values": '"Aktiva:Bank:Girokonto" 1.00 EUR'}, VALUES, id="account-as-text"
        ),
        pytest.param({"values": "Aktiva:Bank:Girokonto 1.00"}, VALUES, id="bare-number"),
        pytest.param(
            {"values": 'Aktiva:Bank:Girokonto "1.00 EUR"'}, VALUES, id="amount-as-text"
        ),
        pytest.param(
            {"values": "Aktiva:Bank:Girokonto 1.00 EUR 2.00 EUR"}, VALUES, id="three-values"
        ),
        # The two amounts.
        pytest.param(
            {"values": "Aktiva:Bank:Girokonto 1.234 EUR"}, BALANCE, id="balance-sub-cent"
        ),
        pytest.param({"ledger": None}, LEDGER, id="ledger-missing"),
        pytest.param({"ledger": '"1284.56 EUR"'}, LEDGER, id="ledger-as-text"),
        pytest.param({"ledger": "1284.56"}, LEDGER, id="ledger-bare-number"),
        pytest.param({"ledger": "1284.56 USD"}, LEDGER, id="ledger-other-currency"),
        pytest.param({"ledger": "1284.565 EUR"}, LEDGER, id="ledger-sub-cent"),
        # The statement checksum.
        pytest.param({"statement": None}, STATEMENT, id="statement-missing"),
        pytest.param({"statement": "5"}, STATEMENT, id="statement-number"),
        pytest.param({"statement": '"a3f9"'}, STATEMENT, id="statement-short"),
        pytest.param({"statement": f'"{"A" * 64}"'}, STATEMENT, id="statement-uppercase"),
        pytest.param({"statement": f'"{"g" * 64}"'}, STATEMENT, id="statement-not-hex"),
        pytest.param({"statement": f'"{S1}0"'}, STATEMENT, id="statement-long"),
        # The in-transit identities.
        pytest.param({"in_transit": "5"}, TRANSIT, id="transit-number"),
        pytest.param({"in_transit": "1.00 EUR"}, TRANSIT, id="transit-amount"),
        pytest.param({"in_transit": ""}, TRANSIT, id="transit-no-value"),
        pytest.param({"in_transit": '""'}, TRANSIT, id="transit-empty"),
        pytest.param({"in_transit": '"abc"'}, TRANSIT, id="transit-not-an-identity"),
        pytest.param({"in_transit": f'"{ID_A} abc"'}, TRANSIT, id="transit-one-bad"),
        pytest.param({"in_transit": f'"{ID_A},{ID_B}"'}, TRANSIT, id="transit-commas"),
    ],
)
def test_a_malformed_directive_is_reported_and_the_earlier_one_counts(
    tmp_path: Path, fault: dict[str, Any], reason: str, earlier: bool
) -> None:
    before = directive("2026-01-31", statement=f'"{S2}"') if earlier else ""
    reading = read(tmp_path, main=before, owned=directive("2026-02-28", **fault))

    existing = answer(reading)

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*place(tmp_path, "autobook.beancount", "2026-02-28"), reason)
    ]
    assert [(b.through_date, b.statement_sha256) for b in existing.bookmarks] == (
        [(date(2026, 1, 31), S2)] if earlier else []
    )


def test_an_invalid_directive_does_not_tie_with_a_valid_one(tmp_path: Path) -> None:
    reading = read(
        tmp_path,
        main=directive("2026-02-28"),
        owned=directive("2026-02-28", statement=None),
    )

    existing = answer(reading)

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*place(tmp_path, "autobook.beancount", "2026-02-28"), STATEMENT)
    ]
    assert [(b.through_date, b.file, b.line) for b in existing.bookmarks] == [
        (date(2026, 2, 28), *place(tmp_path, "main.beancount", "2026-02-28"))
    ]


# Without its own plugins Beancount loads what they would refuse.
RAW = 'option "plugin_processing_mode" "raw"\n'


def test_a_directive_with_no_values_is_reported(tmp_path: Path) -> None:
    reading = read(tmp_path, main=RAW, owned=directive("2026-02-28", values=""))

    existing = answer(reading)

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*place(tmp_path, "autobook.beancount", "2026-02-28"), VALUES)
    ]
    assert existing.bookmarks == ()


@pytest.mark.parametrize(
    ("position", "listed_at"),
    [
        pytest.param(
            '{"filename": "<plugin>", "lineno": 0}', ("<plugin>", 0), id="plugin-position"
        ),
        # Beancount sorts by line, so a plugin gives at least that.
        pytest.param('{"lineno": -1}', (None, -1), id="no-file"),
    ],
)
def test_a_directive_a_plugin_adds_is_judged_like_any_other(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    position: str,
    listed_at: tuple[str | None, int | None],
) -> None:
    name = "autobook_test_bookmark_plugin"
    (tmp_path / f"{name}.py").write_text(
        f"""\
import datetime

from beancount.core import data

__plugins__ = ["add"]


def add(entries, options_map):
    # Plain strings, not the parser's typed values.
    added = data.Custom(
        {position}, datetime.date(2026, 2, 28), "autobook-reconciled", ["x", "y"]
    )
    return [*entries, added], []
""",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, name, raising=False)

    # Beancount's own plugins refuse such values, so only a raw load carries them.
    existing = answer(read(tmp_path, main=f'{RAW}plugin "{name}"\n'))

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*listed_at, VALUES)
    ]
    assert existing.bookmarks == ()


# --- two different directives on the latest date count for neither ------------------


@pytest.mark.parametrize(
    "difference",
    [
        pytest.param({"values": "Aktiva:Bank:Girokonto 1234.57 EUR"}, id="bank-balance"),
        pytest.param({"ledger": "1284.57 EUR"}, id="ledger-balance"),
        pytest.param({"statement": f'"{S2}"'}, id="statement"),
        pytest.param({"in_transit": f'"{ID_B}"'}, id="another-identity"),
        pytest.param({"in_transit": f'"{ID_A} {ID_B}"'}, id="one-identity-more"),
        pytest.param({"in_transit": None}, id="no-identity"),
    ],
)
def test_two_different_directives_on_the_latest_date_count_for_neither(
    tmp_path: Path, difference: dict[str, Any]
) -> None:
    one: dict[str, Any] = {"in_transit": f'"{ID_A}"'}
    reading = read(
        tmp_path,
        main=directive("2026-01-31", statement=f'"{S3}"') + directive("2026-02-28", **one),
        owned=directive("2026-02-28", **{**one, **difference}),
    )

    existing = answer(reading)

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*place(tmp_path, "autobook.beancount", "2026-02-28"), "tie"),
        (*place(tmp_path, "main.beancount", "2026-02-28"), "tie"),
    ]
    assert [(b.through_date, b.statement_sha256) for b in existing.bookmarks] == [
        (date(2026, 1, 31), S3)
    ]


def test_identical_directives_count_once_at_the_first_file_and_line(tmp_path: Path) -> None:
    # In Beancount's order, by line within one date, the main file's copy would
    # come first; by file name the included one does. The copies differ in the
    # order of their identities and in other metadata, which do not matter.
    reading = read(
        tmp_path,
        main=directive("2026-02-28", in_transit=f'"{ID_A} {ID_B}"'),
        owned="\n" * 40
        + directive("2026-02-28", in_transit=f'"{ID_B}  {ID_A}"', extra='  note: "kopiert"\n')
        + directive("2026-02-28", in_transit=f'"{ID_A} {ID_B}"'),
    )

    existing = answer(reading)

    assert existing.invalid_bookmarks == ()
    assert [(b.through_date, b.in_transit, b.file, b.line) for b in existing.bookmarks] == [
        (date(2026, 2, 28), (ID_B, ID_A), *place(tmp_path, "autobook.beancount", "2026-02-28"))
    ]


def test_a_copy_of_one_side_of_a_tie_is_in_the_tie(tmp_path: Path) -> None:
    other = directive("2026-02-28", statement=f'"{S2}"')
    reading = read(
        tmp_path,
        main=directive("2026-01-31", statement=f'"{S3}"') + directive("2026-02-28"),
        owned=directive("2026-02-28") + other,
    )

    existing = answer(reading)

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*place(tmp_path, "autobook.beancount", "2026-02-28", 0), "tie"),
        (*place(tmp_path, "autobook.beancount", "2026-02-28", 1), "tie"),
        (*place(tmp_path, "main.beancount", "2026-02-28"), "tie"),
    ]
    assert [(b.through_date, b.statement_sha256) for b in existing.bookmarks] == [
        (date(2026, 1, 31), S3)
    ]


@pytest.mark.parametrize(
    "earlier", [pytest.param(True, id="earlier"), pytest.param(False, id="only")]
)
def test_the_fallback_from_a_tie_is_judged_by_the_same_rule(
    tmp_path: Path, earlier: bool
) -> None:
    def pair(on: str) -> str:
        return directive(on) + directive(on, statement=f'"{S2}"')

    before = directive("2026-01-31", statement=f'"{S3}"') if earlier else ""
    reading = read(tmp_path, owned=before + pair("2026-02-28") + pair("2026-03-31"))

    existing = answer(reading)

    assert [(i.file, i.line, i.reason) for i in existing.invalid_bookmarks] == [
        (*place(tmp_path, "autobook.beancount", on, side), "tie")
        for on in ("2026-02-28", "2026-03-31")
        for side in (0, 1)
    ]
    assert [(b.through_date, b.statement_sha256) for b in existing.bookmarks] == (
        [(date(2026, 1, 31), S3)] if earlier else []
    )


def test_a_tie_before_the_bookmark_is_not_reported(tmp_path: Path) -> None:
    # Only the latest date can tie (proposal 0005 section 11.3): what is older than
    # the bookmark is superseded, whether or not it agrees with itself.
    reading = read(
        tmp_path,
        owned=directive("2026-01-31")
        + directive("2026-01-31", statement=f'"{S2}"')
        + directive("2026-02-28", statement=f'"{S3}"'),
    )

    existing = answer(reading)

    assert existing.invalid_bookmarks == ()
    assert [(b.through_date, b.statement_sha256) for b in existing.bookmarks] == [
        (date(2026, 2, 28), S3)
    ]


# --- no directive, no bookmark ------------------------------------------------------


def test_an_account_with_no_directive_has_no_bookmark(tmp_path: Path) -> None:
    existing = answer(read(tmp_path, main='2026-02-28 custom "fava-option" "x" "y"\n'))

    assert existing.bookmarks == ()
    assert existing.invalid_bookmarks == ()


def test_the_bookmark_filters_no_candidate(tmp_path: Path) -> None:
    # Narrowing a search to after the bookmark is the pipeline's job.
    search = contracts.ExistingSearch(GIRO, "EUR", -1000, date(2026, 2, 1), date(2026, 2, 28))
    reading = read(
        tmp_path,
        main='2026-02-02 * "BEISPIELMARKT"\n'
        "  Aktiva:Bank:Girokonto  -10.00 EUR\n"
        "  Ausgaben:Lebensmittel  10.00 EUR\n",
        owned=directive("2026-02-28"),
    )

    existing = answer(reading, search)

    assert [(b.account, b.through_date) for b in existing.bookmarks] == [
        (GIRO, date(2026, 2, 28))
    ]
    (result,) = existing.candidates
    assert [candidate.entry.date for candidate in result.candidates] == [date(2026, 2, 2)]


# --- what the load holds of the reconciled period ----------------------------------


def paid(on: str, cents: str, *, meta: str = "", narration: str = "synthetic") -> str:
    """An entry moving the Girokonto by ``cents`` EUR."""
    other = cents[1:] if cents.startswith("-") else f"-{cents}"
    return (
        f'{on} * "{narration}"\n{meta}'
        f"  Aktiva:Bank:Girokonto  {cents} EUR\n"
        f"  Ausgaben:Lebensmittel  {other} EUR\n"
    )


def carried(autobook_id: str) -> str:
    return f'  autobook-id: "{autobook_id}"\n'


def test_the_balance_is_the_accounts_own_at_the_end_of_the_date(tmp_path: Path) -> None:
    main = (
        "2020-01-01 open Aktiva:Bank:Zweitkonto:Fach\n"
        + paid("2026-02-27", "-10.00")
        + paid("2026-02-28", "-2.50")
        + paid("2026-03-01", "-100.00")  # after the date
        + '2026-02-02 * "other currencies and accounts"\n'
        "  Aktiva:Bank:Zweitkonto       5.00 USD\n"
        "  Aktiva:Bank:Zweitkonto       7.00 EUR\n"
        "  Aktiva:Bank:Zweitkonto:Fach  9.00 EUR\n"
        "  Aktiva:Tresor              -16.00 EUR\n"
        "  Ausgaben:Lebensmittel       -5.00 USD\n"
    )
    zweit = "Aktiva:Bank:Zweitkonto 0.00 EUR"

    existing = answer(
        read(
            tmp_path,
            main=main,
            owned=directive("2026-02-28")
            + directive("2026-02-28", values=zweit, ledger="0.00 EUR"),
        )
    )

    assert [mark.loaded_balance_cents for mark in existing.bookmarks] == [-1250, 700]


def in_transit(tmp_path: Path) -> contracts.ExistingContract:
    """A bookmark with these in transit: an ID; the hash its entry has beside the ID; an ID
    on two entries; the hash of three alike, one of them with an ID, which the search finds;
    and a hash on none."""
    once = paid("2026-02-02", "-1.00", meta=carried(ID_A), narration="once")
    twice = paid("2026-02-03", "-2.00", meta=carried(ID_B), narration="twice")
    alike = paid("2026-02-04", "-4.00", narration="alike")
    with_id = paid("2026-02-04", "-4.00", meta=carried(ID_C), narration="alike")
    body = once + twice + twice + alike + alike + with_id
    search = contracts.ExistingSearch(GIRO, "EUR", -400, date(2026, 2, 1), date(2026, 3, 1))
    unmarked = answer(read(tmp_path, main=body), search)
    hashes = {found.autobook_id: found.content_hash for found in unmarked.ids}
    named = (ID_A, hashes[ID_A], ID_B, hashes[ID_C], HASH, ID_A)
    owned = directive("2026-02-28", in_transit=f'"{" ".join(named)}"')
    return answer(read(tmp_path, main=body, owned=owned), search)


def test_each_identity_is_counted_and_summed(tmp_path: Path) -> None:
    (mark,) = in_transit(tmp_path).bookmarks
    assert [found.identity for found in mark.loaded_in_transit] == list(mark.in_transit[:-1])
    assert [(found.count, found.moved_cents) for found in mark.loaded_in_transit] == [
        (1, -100),
        (1, 0),  # summed with the ID already
        (2, -400),
        (3, -1200),
        (0, 0),
    ]


@pytest.mark.parametrize(
    ("which", "changes", "refused"),
    [
        (0, {"moved_cents": 0}, "moved_cents"),
        (1, {"moved_cents": -100}, "moved_cents"),
        (1, {"count": 0}, "count"),
        (2, {"count": 1, "moved_cents": -200}, "count"),
        (2, {"count": 3}, "count"),
        # `ids` lists one of them and the search's result two more.
        (3, {"count": 2, "moved_cents": -800}, "count"),
        # A fourth would move as much as each of the others.
        (3, {"count": 4}, "moved_cents"),
        (4, {"moved_cents": 100}, "moved_cents"),
    ],
)
def test_parse_refuses_what_the_entries_listed_contradict(
    tmp_path: Path, which: int, changes: dict[str, int], refused: str
) -> None:
    found = contracts.serialise_existing(in_transit(tmp_path))
    found["bookmarks"][0]["loaded_in_transit"][which].update(changes)

    message = rf"loaded_in_transit\[{which}\]\.{refused}: not as the entries listed show"
    with pytest.raises(contracts.ContractError, match=message):
        contracts.parse_existing(found)


@pytest.mark.parametrize(
    ("which", "changes"),
    [
        (0, {"moved_cents": None}),
        # A copy without the ID, which the search does not look for.
        (1, {"count": 2, "moved_cents": -100}),
        (4, {"count": 1, "moved_cents": 700}),  # an entry that no section lists
    ],
)
def test_parse_takes_what_the_entries_listed_do_not_contradict(
    tmp_path: Path, which: int, changes: dict[str, int | None]
) -> None:
    found = contracts.serialise_existing(in_transit(tmp_path))
    found["bookmarks"][0]["loaded_in_transit"][which].update(changes)

    parsed = contracts.parse_existing(found)

    assert contracts.serialise_existing(parsed) == found


# --- the wire -----------------------------------------------------------------------


def document(tmp_path: Path) -> dict[str, Any]:
    reading = read(
        tmp_path,
        owned=directive("2026-02-28", in_transit=f'"{ID_A}"')
        + directive("2026-03-31", statement=None),
    )
    return contracts.serialise_existing(answer(reading))


def test_the_document_is_version_5_and_carries_both_lists(tmp_path: Path) -> None:
    found = document(tmp_path)
    file, first = place(tmp_path, "autobook.beancount", "2026-02-28")
    _, second = place(tmp_path, "autobook.beancount", "2026-03-31")

    assert found["version"] == 5
    assert found["bookmarks"] == [
        {
            "account": ["Aktiva", "Bank", "Girokonto"],
            "currency": "EUR",
            "through_date": "2026-02-28",
            "bank_balance_cents": 123456,
            "ledger_balance_cents": 128456,
            "in_transit": [ID_A],
            "statement_sha256": S1,
            "file": file,
            "line": first,
            "loaded_balance_cents": 0,
            "loaded_in_transit": [{"identity": ID_A, "count": 0, "moved_cents": 0}],
        }
    ]
    assert found["invalid_bookmarks"] == [{"file": file, "line": second, "reason": STATEMENT}]


def test_a_version_2_document_is_refused() -> None:
    version_2: dict[str, Any] = {
        "contract": "existing",
        "version": 2,
        "root_names": {
            "assets": "Aktiva",
            "liabilities": "Passiva",
            "equity": "Eigenkapital",
            "income": "Einnahmen",
            "expenses": "Ausgaben",
        },
        "files": [],
        "errors": [],
        "ids": [],
        "candidates": [],
        "screen": [],
        "settlement": [],
    }

    with pytest.raises(contracts.ContractError):
        contracts.parse_existing(version_2)


BOOKMARK = ("bookmarks", 0)
HELD = (*BOOKMARK, "loaded_in_transit", 0)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("version",), 3, "unsupported version 3"),
        ((*BOOKMARK, "loaded_balance_cents"), 0.0, "expected an integer"),
        ((*HELD, "identity"), "abc", "not a canonical identity"),
        ((*HELD, "identity"), ID_B, "does not list each identity"),
        ((*HELD, "count"), -1, "must be at least 0"),
        ((*HELD, "moved_cents"), True, "expected an integer"),
        ((*BOOKMARK, "bank_balance_cents"), 1234.56, "expected an integer"),
        ((*BOOKMARK, "ledger_balance_cents"), True, "expected an integer"),
        ((*BOOKMARK, "account"), ["Aktiva:Bank:Girokonto"], "may not contain"),
        ((*BOOKMARK, "currency"), "", "must not be empty"),
        ((*BOOKMARK, "through_date"), "20260228", "expected YYYY-MM-DD"),
        ((*BOOKMARK, "in_transit"), ["abc"], "not a canonical identity"),
        ((*BOOKMARK, "in_transit"), ID_A, "expected a JSON array"),
        ((*BOOKMARK, "statement_sha256"), "a3f9", "64 lowercase hex"),
        ((*BOOKMARK, "line"), True, "line: expected an integer or null"),
        ((*BOOKMARK, "file"), 3, "file: expected a string"),
        (("invalid_bookmarks", 0, "reason"), "unknown", "expected one of"),
        (("invalid_bookmarks", 0, "line"), "3", "line: expected an integer or null"),
    ],
)
def test_parse_refuses(
    tmp_path: Path, path: tuple[str | int, ...], value: object, message: str
) -> None:
    found = document(tmp_path)
    target: Any = found
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    with pytest.raises(contracts.ContractError, match=message):
        contracts.parse_existing(found)


def test_parse_refuses_two_bookmarks_for_one_account_and_currency(tmp_path: Path) -> None:
    found = document(tmp_path)
    found["bookmarks"] *= 2

    with pytest.raises(contracts.ContractError, match="listed twice"):
        contracts.parse_existing(found)
