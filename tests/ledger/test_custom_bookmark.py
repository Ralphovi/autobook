"""A bookmark as a custom directive (build order B0; proposal 0005 section 11.3).

Autobook records how far a statement account is reconciled as a
``custom "autobook-reconciled"`` directive in the owned file. These tests pin
what Beancount does with one, so the design can rely on it:

* it loads without error from the owned file, an included file that repeats
  the main file's root-name options;
* its values keep their types: the account is typed as an account, the bank
  balance as an amount, and the metadata as an amount and a string;
* it moves no balance and asserts nothing: a ``balance`` directive that
  disagrees with the bookmark's amount still passes;
* Beancount checks **nothing** about the account it names: not that it is open,
  not that it is open on the directive's date, not that it allows the
  currency. Autobook's reader therefore validates every bookmark itself.

Synthetic ledgers only.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from beancount.core import amount, data

from autobook.book import reader

BOOKMARK = """\
2026-01-31 custom "autobook-reconciled" Aktiva:Bank:Girokonto 999.99 EUR
  autobook-ledger-balance: 1049.99 EUR
  autobook-statement: "a3f9"
"""

MAIN = """\
option "name_assets" "Aktiva"
include "autobook.beancount"
2025-01-01 open Aktiva:Bank:Girokonto EUR
2025-01-01 open Equity:Opening
2025-01-02 * "Eröffnung"
  Aktiva:Bank:Girokonto  100.00 EUR
  Equity:Opening        -100.00 EUR
2026-02-01 balance Aktiva:Bank:Girokonto 100.00 EUR
"""

OWNED = 'option "name_assets" "Aktiva"\n' + BOOKMARK


def load(
    tmp_path: Path, main: str, owned: str | None = None
) -> tuple[list[data.Directive], list[object]]:
    (tmp_path / "main.beancount").write_text(main, encoding="utf-8")
    if owned is not None:
        (tmp_path / "autobook.beancount").write_text(owned, encoding="utf-8")
    entries, errors, _ = reader.load(tmp_path / "main.beancount")
    return entries, errors


def test_bookmark_in_the_owned_file_loads_with_typed_values(tmp_path: Path) -> None:
    entries, errors = load(tmp_path, MAIN, OWNED)
    assert errors == []
    [bookmark] = [e for e in entries if isinstance(e, data.Custom)]
    assert bookmark.type == "autobook-reconciled"
    account_value, balance_value = bookmark.values
    assert account_value.value == "Aktiva:Bank:Girokonto"
    assert account_value.dtype is not str  # typed as an account, not a string
    assert balance_value.value == amount.Amount(Decimal("999.99"), "EUR")
    assert bookmark.meta["autobook-ledger-balance"] == amount.Amount(Decimal("1049.99"), "EUR")
    assert bookmark.meta["autobook-statement"] == "a3f9"


def test_bookmark_moves_no_balance_and_asserts_nothing(tmp_path: Path) -> None:
    entries, errors = load(tmp_path, MAIN, OWNED)
    # The balance directive says 100.00 while the bookmark says 999.99: no error.
    assert errors == []
    moved = Decimal(0)
    for entry in entries:
        if isinstance(entry, data.Transaction):
            for posting in entry.postings:
                units = posting.units
                if posting.account == "Aktiva:Bank:Girokonto" and units is not None:
                    assert isinstance(units.number, Decimal)
                    moved += units.number
    assert moved == Decimal("100.00")


@pytest.mark.parametrize(
    "header",
    [
        pytest.param("", id="never-opened"),
        pytest.param("2026-06-01 open Aktiva:Bank:Girokonto EUR\n", id="before-open"),
        pytest.param(
            "2025-01-01 open Aktiva:Bank:Girokonto EUR\n"
            "2025-06-01 close Aktiva:Bank:Girokonto\n",
            id="after-close",
        ),
        pytest.param("2025-01-01 open Aktiva:Bank:Girokonto USD\n", id="currency-not-allowed"),
    ],
)
def test_beancount_does_not_validate_the_account(tmp_path: Path, header: str) -> None:
    entries, errors = load(tmp_path, 'option "name_assets" "Aktiva"\n' + header + BOOKMARK)
    assert errors == []
    assert any(isinstance(e, data.Custom) for e in entries)
