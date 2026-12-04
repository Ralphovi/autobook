"""The synthetic paperless world the fake and the loopback server both serve.

It reuses the invented names, amounts and dates of the test environment's seed
(`testenv/seed/seed_paperless.py`, `PLAN`), so the fake and the testenv describe one
world, and adds what the seed has no document for: totals that must be skipped, a
second currency, tags, documents just outside January and February 2026 and one with no
document type. Everything is invented. Standard library only, so it can be imported
without the production code.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

DOCUMENT_TYPES: Mapping[str, int] = MappingProxyType(
    {"Kontoauszug": 1, "Rechnung": 2, "Gutschrift": 3, "Privat": 4}
)
CUSTOM_FIELDS: Mapping[str, tuple[int, str]] = MappingProxyType(
    {"Betrag": (1, "monetary"), "Rechnungsdatum": (2, "date")}
)
MARKET, ENERGY, BANK = 2, 3, 1  # correspondent ids


@dataclass(frozen=True)
class SyntheticDocument:
    """One document as the test's paperless user sees it.

    ``amounts`` maps a custom field name to its stored value; a field that is not in it
    is not set on the document. ``history`` is newest first, as paperless gives it, as
    ``(ISO 8601 timestamp, actor user name or None)``.
    """

    id: int
    created: datetime.date
    document_type: int | None
    correspondent: int | None = None
    tags: tuple[int, ...] = ()
    amounts: Mapping[str, str | None] = field(default_factory=dict)
    original_checksum: str = "0" * 64
    history: tuple[tuple[str, str | None], ...] = ()
    history_allowed: bool = True


def _day(month: int, day: int, year: int = 2026) -> datetime.date:
    return datetime.date(year, month, day)


def _checksum(digit: str) -> str:
    return digit * 64


_RECHNUNG = DOCUMENT_TYPES["Rechnung"]
_GUTSCHRIFT = DOCUMENT_TYPES["Gutschrift"]

BILL_MARKET = SyntheticDocument(
    id=3,
    created=_day(1, 2),
    document_type=_RECHNUNG,
    correspondent=MARKET,
    tags=(7, 9),
    amounts={"Betrag": "EUR42.90", "Rechnungsdatum": "2026-01-02"},
    original_checksum=_checksum("3"),
    history=(
        ("2026-12-03T20:59:18.348718Z", "admin"),
        ("2026-12-03T20:58:43.240684Z", None),
        ("2026-12-03T20:58:42.751098Z", "autobook"),
    ),
)
BILL_ENERGY = SyntheticDocument(
    id=4,
    created=_day(1, 1),
    document_type=_RECHNUNG,
    correspondent=ENERGY,
    amounts={"Betrag": "EUR59.00", "Rechnungsdatum": "2026-01-10"},
    original_checksum=_checksum("4"),
)
BILL_ENERGY_DUP = SyntheticDocument(
    id=5,
    created=_day(1, 1),
    document_type=_RECHNUNG,
    correspondent=ENERGY,
    amounts={"Betrag": "EUR59", "Rechnungsdatum": "2026-01-10"},
    original_checksum=_checksum("4"),
)
BILL_NO_CORR = SyntheticDocument(
    id=6,
    created=_day(2, 14),
    document_type=_RECHNUNG,
    amounts={"Betrag": "EUR59.00", "Rechnungsdatum": "2026-02-14"},
    original_checksum=_checksum("6"),
)
CREDIT_NOTE = SyntheticDocument(
    id=7,
    created=_day(1, 5),
    document_type=_GUTSCHRIFT,
    correspondent=MARKET,
    amounts={"Betrag": "EUR4.90", "Rechnungsdatum": "2026-01-05"},
    original_checksum=_checksum("7"),
)
BILL_USD = SyntheticDocument(
    id=10,
    created=_day(2, 28),
    document_type=_RECHNUNG,
    correspondent=MARKET,
    amounts={"Betrag": "USD10.00"},
    original_checksum=_checksum("a"),
)

# Documents of a bill type in January and February 2026 whose total must not be guessed.
UNUSABLE_TOTALS: tuple[tuple[int, Mapping[str, str | None]], ...] = (
    (20, {}),  # the field is not set
    (21, {"Betrag": None}),
    (22, {"Betrag": ""}),
    (23, {"Betrag": "42.90"}),  # no currency
    (24, {"Betrag": "EUR42,90"}),  # does not parse
    (25, {"Betrag": "EUR1.005"}),
    (26, {"Betrag": "EUR-5.00"}),
    (27, {"Betrag": "EUR0.00"}),
)
EXPECTED_SKIPS: Mapping[str, int] = MappingProxyType(
    {
        "missing_total": 3,
        "no_currency": 1,
        "unparseable_total": 1,
        "too_many_decimals": 1,
        "not_positive": 2,
    }
)

# Statements, one document of a type outside the bills, one with no type at all.
STATEMENT_JAN = SyntheticDocument(
    id=1, created=_day(1, 31), document_type=DOCUMENT_TYPES["Kontoauszug"], correspondent=BANK
)
UNOWNED = SyntheticDocument(id=9, created=_day(1, 15), document_type=DOCUMENT_TYPES["Privat"])
UNTYPED = SyntheticDocument(id=11, created=_day(1, 20), document_type=None)
HISTORY_FORBIDDEN = SyntheticDocument(
    id=12,
    created=_day(1, 3, year=2025),
    document_type=_RECHNUNG,
    history=(("2025-01-03T10:00:00Z", "admin"),),
    history_allowed=False,
)
# Bills one day outside January and February 2026.
BEFORE_RANGE = SyntheticDocument(
    id=13, created=_day(12, 31, year=2025), document_type=_RECHNUNG, amounts={"Betrag": "EUR1"}
)
AFTER_RANGE = SyntheticDocument(
    id=14, created=_day(3, 1), document_type=_RECHNUNG, amounts={"Betrag": "EUR2.50"}
)

DOCUMENTS: tuple[SyntheticDocument, ...] = (
    STATEMENT_JAN,
    BILL_MARKET,
    BILL_ENERGY,
    BILL_ENERGY_DUP,
    BILL_NO_CORR,
    CREDIT_NOTE,
    UNOWNED,
    BILL_USD,
    UNTYPED,
    HISTORY_FORBIDDEN,
    BEFORE_RANGE,
    AFTER_RANGE,
    *(
        SyntheticDocument(
            id=number, created=_day(2, 1), document_type=_RECHNUNG, amounts=amounts
        )
        for number, amounts in UNUSABLE_TOTALS
    ),
)
