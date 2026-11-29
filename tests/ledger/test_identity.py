"""Content-hash stability (build order B0, spike 2; proposal 0005 sections 8.2, 18.1).

The content hash identifies a matched hand-written entry, and the same value is
the review fingerprint approvals bind to. It must be the same in every process and
wherever the entry sits in the ledger, change on every edit a user could see, and
keep field boundaries: entries that differ only in where a boundary falls must
hash differently. Synthetic ledgers only.
"""

from __future__ import annotations

import decimal
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
from beancount.core import compare, data

from autobook.book import identity, reader

HEADER = """\
2020-01-01 open Assets:Bank:Giro EUR
2020-01-01 open Expenses:Food
2020-01-01 open Expenses:Rent
"""

ENTRY = """\
2026-03-02 * "Beispielmarkt" "KARTE 17" #urlaub #essen ^beleg-1 ^beleg-2
  autobook-id: "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKD"
  Assets:Bank:Giro   -42.90 EUR
    note: "posting metadata"
  Expenses:Food       42.90 EUR
"""

OTHER = """\
2026-03-01 * "Beispielvermieter" "MIETE MAERZ"
  Assets:Bank:Giro  -750.00 EUR
  Expenses:Rent      750.00 EUR
"""


def transactions(tmp_path: Path, files: dict[str, str]) -> list[data.Transaction]:
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    entries, errors, _ = reader.load(tmp_path / "main.beancount")
    assert errors == [], errors
    return [entry for entry in entries if isinstance(entry, data.Transaction)]


def only(tmp_path: Path, text: str) -> data.Transaction:
    [entry] = transactions(tmp_path, {"main.beancount": HEADER + text})
    return entry


def narrated(entries: list[data.Transaction], narration: str) -> data.Transaction:
    [entry] = [e for e in entries if e.narration == narration]
    return entry


# --- stable --------------------------------------------------------------------------


HASH_IN_A_CHILD = """\
import sys
from pathlib import Path
from beancount.core import data
from autobook.book import identity, reader
entries, errors, _ = reader.load(Path(sys.argv[1]))
assert not errors, errors
print(identity.content_hash(next(e for e in entries if isinstance(e, data.Transaction))))
"""


def test_the_same_in_separate_processes_with_different_hash_seeds(tmp_path: Path) -> None:
    # Tags and links are sets, whose iteration order follows the string hash seed.
    main = tmp_path / "main.beancount"
    main.write_text(HEADER + ENTRY, encoding="utf-8")
    seen = set()
    for seed in ("1", "2", "3"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        result = subprocess.run(  # noqa: S603 - the interpreter running this test
            [sys.executable, "-c", HASH_IN_A_CHILD, str(main)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        seen.add(result.stdout.strip())
    assert seen == {identity.content_hash(only(tmp_path, ENTRY))}


def test_the_same_whatever_the_decimal_context(tmp_path: Path) -> None:
    # str(Decimal) writes "1E-7" or "1e-7" depending on the context's capitals.
    entry = only(
        tmp_path,
        '2026-03-02 * "KLEIN"\n'
        "  Expenses:Food   0.0000001 EUR\n"
        "  Expenses:Rent  -0.0000001 EUR\n",
    )
    hashes = set()
    for capitals in (0, 1):
        with decimal.localcontext(capitals=capitals):
            hashes.add(identity.content_hash(entry))
    assert len(hashes) == 1


def test_the_encoding_is_pinned(tmp_path: Path) -> None:
    # Any change to the layout must bump identity.ENCODING, which changes this value.
    entry = only(tmp_path, ENTRY)
    expected = (
        b'["autobook-entry/1","2026-03-02","*","Beispielmarkt","KARTE 17",'
        b'["essen","urlaub"],["beleg-1","beleg-2"],'
        b'[["Assets:Bank:Giro",null,["-42.90","EUR"],null,null],'
        b'["Expenses:Food",null,["42.90","EUR"],null,null]]]'
    )
    assert identity.encode(entry) == expected
    assert identity.content_hash(entry) == hashlib.sha256(expected).hexdigest()


def test_the_same_when_the_entry_moves_in_its_file(tmp_path: Path) -> None:
    first = only(tmp_path, ENTRY)
    entries = transactions(
        tmp_path, {"main.beancount": HEADER + OTHER + "\n; a comment\n\n" + ENTRY}
    )
    moved = narrated(entries, "KARTE 17")
    assert moved.meta["lineno"] != first.meta["lineno"]
    assert identity.content_hash(moved) == identity.content_hash(first)


def test_the_same_when_the_entry_moves_to_another_file(tmp_path: Path) -> None:
    first = only(tmp_path, ENTRY)
    entries = transactions(
        tmp_path,
        {
            "main.beancount": HEADER + 'include "other.beancount"\n',
            "other.beancount": OTHER + ENTRY,
        },
    )
    moved = narrated(entries, "KARTE 17")
    assert moved.meta["filename"].endswith("other.beancount")
    assert identity.content_hash(moved) == identity.content_hash(first)


@pytest.mark.parametrize(
    "edit",
    [
        lambda t: t.replace('  autobook-id: "AB-01JZ8M3Q6T5W9X2C4V7B1N0PKD"\n', ""),
        lambda t: t.replace('"posting metadata"', '"changed"'),
        lambda t: t.replace(
            "#urlaub #essen ^beleg-1 ^beleg-2", "^beleg-2 #essen ^beleg-1 #urlaub"
        ),
        lambda t: t.replace("Assets:Bank:Giro   -42.90", "Assets:Bank:Giro -42.90"),
    ],
)
def test_the_same_after_changes_to_metadata_order_of_sets_or_spacing(
    tmp_path: Path, edit: object
) -> None:
    assert callable(edit)
    before = identity.content_hash(only(tmp_path, ENTRY))
    assert identity.content_hash(only(tmp_path, edit(ENTRY))) == before


# --- changes on every visible edit ---------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("2026-03-02", "2026-03-03"),
        ('* "Beispielmarkt"', '! "Beispielmarkt"'),
        ('"Beispielmarkt" "KARTE 17"', '"Beispielmarkt2" "KARTE 17"'),
        ('"Beispielmarkt" "KARTE 17"', '"KARTE 17"'),
        ('"KARTE 17"', '"KARTE 18"'),
        ("#urlaub ", ""),
        ("#urlaub", "#reise"),
        (" ^beleg-2", ""),
        ("Expenses:Food ", "Expenses:Rent "),
        ("-42.90 EUR\n", "-42.80 EUR\n  Expenses:Food -0.10 EUR\n"),
        ("Assets:Bank:Giro   -42.90", "! Assets:Bank:Giro   -42.90"),
        # The same amount written with another exponent is a different text.
        ("-42.90 EUR", "-42.9 EUR"),
    ],
)
def test_changes_on_an_edit(tmp_path: Path, old: str, new: str) -> None:
    assert old in ENTRY
    before = identity.content_hash(only(tmp_path, ENTRY))
    assert identity.content_hash(only(tmp_path, ENTRY.replace(old, new))) != before


def test_changes_when_equal_postings_swap_accounts(tmp_path: Path) -> None:
    # Two postings of the same amount; swapping their accounts keeps every count and
    # total but books the money the other way.
    text = (
        '2026-03-02 * "UMBUCHUNG"\n  Expenses:Food   10.00 EUR\n  Expenses:Rent  -10.00 EUR\n'
    )
    swapped = text.replace("Food   10", "Rent   10").replace("Rent  -10", "Food  -10")
    assert identity.content_hash(only(tmp_path, text)) != identity.content_hash(
        only(tmp_path, swapped)
    )


# --- field boundaries ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ('"Broker" " BUY ACME"', '"Broker BUY ACME" ""'),
        ('"Broker" "BUY ACME"', '"BrokerBUY" " ACME"'),
        ('"" "Broker BUY ACME"', '"Broker BUY ACME" ""'),
    ],
)
def test_entries_differing_only_in_a_field_boundary_hash_differently(
    tmp_path: Path, one: str, other: str
) -> None:
    template = "2026-03-02 * {}\n  Assets:Bank:Giro  -1.00 EUR\n  Expenses:Food  1.00 EUR\n"
    first = only(tmp_path, template.format(one))
    second = only(tmp_path, template.format(other))
    assert identity.content_hash(first) != identity.content_hash(second)


def test_beancounts_hash_entry_does_not_keep_the_boundary(tmp_path: Path) -> None:
    # Why identity does not use hash_entry: it joins the fields without boundaries.
    template = "2026-03-02 * {}\n  Assets:Bank:Giro  -1.00 EUR\n  Expenses:Food  1.00 EUR\n"
    first = only(tmp_path, template.format('"Broker" " BUY ACME"'))
    second = only(tmp_path, template.format('"Broker BUY ACME" ""'))
    assert compare.hash_entry(first, exclude_meta=True) == compare.hash_entry(
        second, exclude_meta=True
    )


def test_only_a_transaction_has_a_content_hash(tmp_path: Path) -> None:
    entries, _, _ = reader.load(_write(tmp_path, HEADER))
    with pytest.raises(TypeError):
        identity.content_hash(entries[0])  # type: ignore[arg-type]


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "main.beancount"
    path.write_text(text, encoding="utf-8")
    return path
