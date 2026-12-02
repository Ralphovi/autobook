"""Cost and price postings (build order B0, spike 5; proposal 0005 section 18.4).

Four facts the S2 and FX designs rest on:

* **Exact weights.** Beancount turns a total price (``@@``) or a total cost
  (``{{...}}``) into a per-unit number by dividing, at 28 significant digits. The
  loaded weight, units times that number, equals the stated total only when the
  division terminates within those 28 digits: compared as exact rationals, never
  under a ``Decimal`` context that rounds the product back to the total.
* **No exact form.** When the total divided by the units does not terminate (the
  units, as a reduced fraction of the total, have a prime factor other than 2 and
  5), no spelling loads that total exactly. When it terminates only after more
  than 28 digits, the total spellings round, but the per-unit number written out
  in full (``@`` or ``{...}``) is not divided and loads exactly. The 28-digit
  rule is necessary, not sufficient (Beancount's division can still land off the
  exact quotient), so the writer checks the loaded weight exactly in every case.
* **Stable hashes.** The content hash of an entry with cost and price postings is
  the same in every process and whatever the caller's ``Decimal`` context is.
* **Lots named by booking.** Loading runs the ledger's booking, so the reader names
  the lots a reduction takes, including a lot added by an earlier row of the same
  batch once the batch is loaded with the ledger.

Synthetic ledgers only.
"""

from __future__ import annotations

import datetime
import decimal
import os
import subprocess
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from beancount.core import convert, data
from beancount.core.amount import Amount
from beancount.core.position import Cost

from autobook.book import identity, reader

HEADER = """\
2020-01-01 open Assets:Cash EUR
2020-01-01 open Assets:Pounds GBP
2020-01-01 open Assets:Broker "FIFO"
2020-01-01 open Income:Gains EUR
2020-01-01 commodity ACME
  isin: "XX0000000001"
"""


def transactions(tmp_path: Path, body: str) -> list[data.Transaction]:
    main = tmp_path / "main.beancount"
    main.write_text(HEADER + body, encoding="utf-8")
    entries, errors, _ = reader.load(main)
    assert errors == [], errors
    return [entry for entry in entries if isinstance(entry, data.Transaction)]


def exchange(units: str, total: str, spelling: str) -> str:
    leg = {
        "@@": f"{units} GBP @@ {total} EUR",
        "{{}}": f"{units} GBP {{{{{total} EUR}}}}",
        "@": f"{units} GBP @ {total} EUR",
    }[spelling]
    return f'2026-03-02 * "WECHSEL"\n  Assets:Pounds  {leg}\n  Assets:Cash  -{total} EUR\n'


def exact_weight(posting: data.Posting) -> Fraction:
    """Units times the per-unit price or cost, as an exact rational."""
    per_unit = posting.cost if posting.cost is not None else posting.price
    return Fraction(_number(posting.units)) * Fraction(_number(per_unit))


def beancount_weight(posting: data.Posting) -> Decimal:
    """Beancount's own weight, computed at its context precision."""
    weight: Amount = convert.get_weight(posting)  # type: ignore[no-untyped-call]
    return _number(weight)


def _number(value: object) -> Decimal:
    assert isinstance(value, (Cost, Amount))
    assert isinstance(value.number, Decimal)
    return value.number


# --- exact weights -------------------------------------------------------------------


@pytest.mark.parametrize("spelling", ["@@", "{{}}"])
@pytest.mark.parametrize(
    ("units", "total", "exact"),
    [
        ("4.00", "100.00", True),  # 25
        ("8", "100.00", True),  # 12.5
        ("6.00", "100.00", False),  # 16.666...
        ("3", "100.00", False),  # 33.333...
        ("7.00", "100.00", False),  # 14.285714...
        # 10**16 / 2**50: it terminates, but needs more than 28 digits.
        ("0.1125899906842624", "1.00", False),
    ],
)
def test_a_total_loads_exactly_only_when_its_division_fits_28_digits(
    tmp_path: Path, spelling: str, units: str, total: str, exact: bool
) -> None:
    [entry] = transactions(tmp_path, exchange(units, total, spelling))
    posting = entry.postings[0]
    assert (exact_weight(posting) == Fraction(total)) is exact
    # The rule: the total over the units is a terminating decimal of at most 28
    # significant digits, Beancount's precision.
    ratio = Fraction(total) / Fraction(units)
    terminates = all(p in (2, 5) for p in _prime_factors(ratio.denominator))
    assert (terminates and _significant_digits(ratio) <= 28) is exact


def test_the_counterexample_compares_equal_only_under_rounding(tmp_path: Path) -> None:
    # 6.00 GBP @@ 100.00 EUR: the per-unit price is 16.66666666666666666666666667,
    # and Beancount's own weight rounds the product back to 100.
    [entry] = transactions(tmp_path, exchange("6.00", "100.00", "@@"))
    posting = entry.postings[0]
    assert posting.price is not None
    assert posting.price.number == Decimal("16.66666666666666666666666667")
    assert beancount_weight(posting) == Decimal("100.00")
    assert exact_weight(posting) == Fraction("100.00") + Fraction(2, 10**26)


def test_without_rounding_the_product_beancount_shows_the_gap(tmp_path: Path) -> None:
    # 3 GBP @@ 100.00 EUR: here even Beancount's weight is not 100.00.
    [entry] = transactions(tmp_path, exchange("3", "100.00", "@@"))
    assert beancount_weight(entry.postings[0]) == Decimal("99.99999999999999999999999999")


@pytest.mark.parametrize("spelling", ["@", "{}"])
def test_a_long_per_unit_number_written_out_loads_exactly(
    tmp_path: Path, spelling: str
) -> None:
    # 1.00 / 0.1125899906842624 terminates after 35 digits: "@@" rounds it, but the
    # per-unit number written out is not divided.
    per_unit = "8.8817841970012523233890533447265625"
    units = "0.1125899906842624"
    leg = (
        f"{units} GBP @ {per_unit} EUR"
        if spelling == "@"
        else f"{units} GBP {{{per_unit} EUR}}"
    )
    body = f'2026-03-02 * "WECHSEL"\n  Assets:Pounds  {leg}\n  Assets:Cash  -1.00 EUR\n'
    [entry] = transactions(tmp_path, body)
    assert exact_weight(entry.postings[0]) == Fraction("1.00")


def test_a_terminating_per_unit_price_written_with_at_is_exact(tmp_path: Path) -> None:
    # Where the division terminates, writing the per-unit price is the same entry.
    [total] = transactions(tmp_path, exchange("4.00", "100.00", "@@"))
    [per_unit] = transactions(
        tmp_path, exchange("4.00", "25", "@").replace("-25 EUR", "-100.00 EUR")
    )
    assert exact_weight(total.postings[0]) == exact_weight(per_unit.postings[0])


# --- stable hashes -------------------------------------------------------------------


COSTED = """\
2026-01-10 * "KAUF"
  Assets:Broker  6 ACME {{100.00 EUR}}
  Assets:Cash  -100.00 EUR
2026-03-02 * "WECHSEL"
  Assets:Pounds  6.00 GBP @@ 100.00 EUR
  Assets:Cash  -100.00 EUR
"""

HASHES_IN_A_CHILD = """\
import decimal, sys
if sys.argv[3] == "trap-inexact":
    # A host that changes the process defaults before importing the reader.
    decimal.DefaultContext.traps[decimal.Inexact] = True
from pathlib import Path
from beancount.core import data
from autobook.book import identity, reader
with decimal.localcontext(prec=int(sys.argv[2])):
    entries, errors, _ = reader.load(Path(sys.argv[1]))
    assert not errors, errors
    hashes = [identity.content_hash(e) for e in entries if isinstance(e, data.Transaction)]
    print(" ".join(hashes))
"""


def test_hashes_with_cost_and_price_are_the_same_in_every_process_and_context(
    tmp_path: Path,
) -> None:
    main = tmp_path / "main.beancount"
    main.write_text(HEADER + COSTED, encoding="utf-8")
    seen = set()
    runs = (("1", "28", "-"), ("2", "10", "-"), ("3", "50", "-"), ("4", "28", "trap-inexact"))
    for seed, precision, defaults in runs:
        result = subprocess.run(  # noqa: S603 - the interpreter running this test
            [sys.executable, "-c", HASHES_IN_A_CHILD, str(main), precision, defaults],
            env=dict(os.environ, PYTHONHASHSEED=seed),
            capture_output=True,
            text=True,
            check=True,
        )
        seen.add(result.stdout.strip())
    assert len(seen) == 1
    with decimal.localcontext(prec=6):
        entries = transactions(tmp_path, COSTED)
    assert seen == {" ".join(identity.content_hash(e) for e in entries)}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            "{{100.00 EUR}}\n  Assets:Cash  -100.00 EUR",
            "{{100.01 EUR}}\n  Assets:Cash  -100.01 EUR",
        ),
        (
            "@@ 100.00 EUR\n  Assets:Cash  -100.00 EUR",
            "@@ 100.01 EUR\n  Assets:Cash  -100.01 EUR",
        ),
        ("6.00 GBP", "6.01 GBP"),
    ],
)
def test_hashes_change_when_a_cost_or_price_changes(tmp_path: Path, old: str, new: str) -> None:
    assert old in COSTED
    before = [identity.content_hash(e) for e in transactions(tmp_path, COSTED)]
    after = [identity.content_hash(e) for e in transactions(tmp_path, COSTED.replace(old, new))]
    assert before != after


# Bought at cost, with a price as well. The price does not take part in balancing,
# and the cost's date and label do not change its number, so each edit below
# changes the cost or the price alone: every other field stays as it was.
AT_COST_AND_PRICE = """\
2026-01-10 * "KAUF"
  Assets:Broker  6 ACME {{100.00 EUR, 2026-01-10, "erste"}} @ 17.00 EUR
  Assets:Cash  -100.00 EUR
"""


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("@ 17.00 EUR", "@ 18.00 EUR"),
        ("2026-01-10, ", "2026-01-11, "),
        ('"erste"', '"zweite"'),
    ],
)
def test_hashes_change_when_only_the_cost_or_the_price_changes(
    tmp_path: Path, old: str, new: str
) -> None:
    assert old in AT_COST_AND_PRICE
    [before] = transactions(tmp_path, AT_COST_AND_PRICE)
    [after] = transactions(tmp_path, AT_COST_AND_PRICE.replace(old, new))
    assert [p.units for p in before.postings] == [p.units for p in after.postings]
    assert identity.content_hash(before) != identity.content_hash(after)


def test_a_reductions_hash_covers_the_lot_booking_chose(tmp_path: Path) -> None:
    # "{}" names no lot; booking fills in the one it takes. So the hash of the
    # reduction changes when an earlier lot does, without any edit to the
    # reduction's own text.
    sale = (
        '2026-03-10 * "VERKAUF"\n'
        "  Assets:Broker  -6 ACME {}\n"
        "  Assets:Cash  120.00 EUR\n"
        "  Income:Gains\n"
    )
    before = transactions(tmp_path, COSTED + sale)[-1]
    cheaper = COSTED.replace(
        "{{100.00 EUR}}\n  Assets:Cash  -100.00 EUR", "{{90.00 EUR}}\n  Assets:Cash  -90.00 EUR"
    )
    after = transactions(tmp_path, cheaper + sale)[-1]
    assert before.narration == after.narration == "VERKAUF"
    assert identity.content_hash(before) != identity.content_hash(after)


# --- lots named by booking ------------------------------------------------------------


LOTS = """\
2026-01-10 * "KAUF 1"
  Assets:Broker  10 ACME {10.00 EUR}
  Assets:Cash  -100.00 EUR
2026-02-10 * "KAUF 2"
  Assets:Broker  10 ACME {12.00 EUR}
  Assets:Cash  -120.00 EUR
"""


def test_booking_names_the_lots_a_reduction_takes(tmp_path: Path) -> None:
    body = LOTS + (
        '2026-03-10 * "VERKAUF"\n'
        "  Assets:Broker  -15 ACME {}\n"
        "  Assets:Cash  200.00 EUR\n"
        "  Income:Gains\n"
    )
    sale = transactions(tmp_path, body)[-1]
    taken = [
        (_number(p.units), _number(p.cost), p.cost.date)
        for p in sale.postings
        if p.account == "Assets:Broker" and isinstance(p.cost, Cost)
    ]
    # FIFO: all of the first lot, then five units of the second.
    assert taken == [
        (Decimal(-10), Decimal("10.00"), datetime.date(2026, 1, 10)),
        (Decimal(-5), Decimal("12.00"), datetime.date(2026, 2, 10)),
    ]


def test_booking_names_a_lot_an_earlier_row_of_the_same_batch_adds(tmp_path: Path) -> None:
    # The batch is a buy and then a sale that reaches into it. Loaded with the
    # ledger (as the writer loads its candidate), booking names the batch's lot.
    owned = tmp_path / "owned.beancount"
    owned.write_text(
        '2026-03-01 * "KAUF 3"\n'
        "  Assets:Broker  10 ACME {14.00 EUR}\n"
        "  Assets:Cash  -140.00 EUR\n"
        '2026-03-10 * "VERKAUF"\n'
        "  Assets:Broker  -25 ACME {}\n"
        "  Assets:Cash  400.00 EUR\n"
        "  Income:Gains\n",
        encoding="utf-8",
    )
    sale = transactions(tmp_path, LOTS + 'include "owned.beancount"\n')[-1]
    lots = [p.cost.date for p in sale.postings if isinstance(p.cost, Cost)]
    assert lots == [
        datetime.date(2026, 1, 10),
        datetime.date(2026, 2, 10),
        datetime.date(2026, 3, 1),
    ]


def test_a_reduction_beyond_the_lots_held_is_a_load_error(tmp_path: Path) -> None:
    main = tmp_path / "main.beancount"
    body = LOTS + (
        '2026-03-10 * "VERKAUF"\n'
        "  Assets:Broker  -25 ACME {}\n"
        "  Assets:Cash  300.00 EUR\n"
        "  Income:Gains\n"
    )
    main.write_text(HEADER + body, encoding="utf-8")
    reading = reader.read(main, ())
    assert any(
        "reduction" in error.lower() or "lot" in error.lower() for error in reading.errors
    ), reading.errors


def _significant_digits(ratio: Fraction) -> int:
    """The significant digits of a terminating decimal, computed exactly."""
    with decimal.localcontext(prec=1000):
        value = (Decimal(ratio.numerator) / Decimal(ratio.denominator)).normalize()
    return len(value.as_tuple().digits)


def _prime_factors(n: int) -> set[int]:
    factors, p = set(), 2
    while p * p <= n:
        while n % p == 0:
            factors.add(p)
            n //= p
        p += 1
    if n > 1:
        factors.add(n)
    return factors
