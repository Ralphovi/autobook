"""The bill matcher: ch.5 *Bill matcher*, ch.6 section 6.4, proposal 0002 sections 4.2-4.3.

Every batch is synthetic, and every bill comes from the in-memory fake paperless
(`tests/fakes/paperless.py`), in the invented world of `testenv/seed/seed_paperless.py`:
Beispielmarkt GmbH is correspondent 2 and its merchant token BEISPIELMARKT, and its bill
is EUR42.90, created 2026-01-02.

The matcher's names are reached only inside the test bodies, as attributes of the module:
none is imported at module level or used in a fixture. With the production change
reverted the module is the stub again, and every test must then run and fail rather than
stop pytest at collection or setup. For the same reason every test calls the matcher
before any assertion the stub would also satisfy.

Unless a case says otherwise, a bill is strong (its correspondent's confirmed tokens
include the row's), it is in the window, and the window is before=5, after=10. A row's
result is compared as ``(doc_match, doc_id, doc_candidates)``.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import datetime
import random
from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

import pytest

from autobook.contracts import Sign
from autobook.pipeline import bill_matcher as bm
from autobook.pipeline.paperless import (
    BillQueryResult,
    HistoryEntry,
    PaperlessReader,
    PaperlessUnreachableError,
    SkipReason,
)
from tests.fakes.paperless import FakePaperless, SyntheticDocument
from tests.fakes.paperless_world import DOCUMENT_TYPES

Result = tuple[str, int | None, int]

MERCHANT = "BEISPIELMARKT"
MARKET = 2  # Beispielmarkt GmbH, confirmed for MERCHANT
ENERGY = 3  # Muster Energie AG, confirmed for another token only
UNCONFIRMED = 7  # a correspondent with no confirmed association
CONFIRMED_NONE = 8  # one whose confirmed tokens are an empty set
ASSOCIATIONS: Mapping[int, frozenset[str]] = MappingProxyType(
    {
        MARKET: frozenset({MERCHANT}),
        ENERGY: frozenset({"MUSTERENERGIE"}),
        CONFIRMED_NONE: frozenset(),
    }
)

# The seed's document types, and a second bill type for copies filed under two of them.
TYPES: Mapping[str, int] = MappingProxyType({**DOCUMENT_TYPES, "Quittung": 5})
RECHNUNG, QUITTUNG, GUTSCHRIFT = TYPES["Rechnung"], TYPES["Quittung"], TYPES["Gutschrift"]
BILL_TYPES = ("Rechnung", "Quittung")
CREDIT_NOTE_TYPES = ("Gutschrift",)
TOTAL_FIELD = "Betrag"

POSTED = datetime.date(2026, 1, 5)
CREATED = datetime.date(2026, 1, 2)
DAY = datetime.timedelta(days=1)
SEEDS = range(20)
SHARED, OTHER, THIRD = "a" * 64, "b" * 64, "c" * 64  # checksums that copies share


# --- building batches --------------------------------------------------------------


def make_config(*, before: int = 5, after: int = 10) -> bm.MatchConfig:
    return bm.MatchConfig(
        before_days=before,
        after_days=after,
        bill_types=BILL_TYPES,
        credit_note_types=CREDIT_NOTE_TYPES,
        total_field=TOTAL_FIELD,
        associations=ASSOCIATIONS,
    )


def make_row(
    key: str,
    cents: int,
    *,
    sign: Sign = "out",
    posted: datetime.date = POSTED,
    currency: str = "EUR",
) -> bm.BankRow:
    return bm.BankRow(
        key=key,
        amount_cents=cents,
        sign=sign,
        currency=currency,
        post_date=posted,
        token=MERCHANT,
    )


def document(
    number: int,
    total: str,
    *,
    type_id: int = RECHNUNG,
    correspondent: int | None = MARKET,
    created: datetime.date = CREATED,
    checksum: str = "",
    tags: tuple[int, ...] = (),
) -> SyntheticDocument:
    """A document with a checksum of its own, unless it is given one to share."""
    return SyntheticDocument(
        id=number,
        created=created,
        document_type=type_id,
        correspondent=correspondent,
        tags=tags,
        amounts={TOTAL_FIELD: total},
        original_checksum=checksum or f"{number:064x}",
    )


def malformed(given: SyntheticDocument) -> SyntheticDocument:
    """``given`` with a malformed `/metadata/` answer, which the fake reads from an empty
    checksum."""
    return dataclasses.replace(given, original_checksum="")


def read(
    documents: Iterable[SyntheticDocument],
    rows: Sequence[bm.BankRow],
    *,
    linked: Collection[int] = (),
    config: bm.MatchConfig | None = None,
) -> bm.BillMatchReport:
    return bm.read_and_match_bills(
        FakePaperless(documents, document_types=TYPES),
        rows,
        config=make_config() if config is None else config,
        already_linked=linked,
    )


def read_two_states(
    bills_from: Iterable[SyntheticDocument],
    credit_notes_from: Iterable[SyntheticDocument],
    rows: Sequence[bm.BankRow],
) -> bm.BillMatchReport:
    reader = TwoStates(
        FakePaperless(bills_from, document_types=TYPES),
        FakePaperless(credit_notes_from, document_types=TYPES),
    )
    return bm.read_and_match_bills(reader, rows, config=make_config(), already_linked=())


def forms_of(documents: Iterable[SyntheticDocument]) -> list[bm.BillForm]:
    """Every bill among ``documents`` with its kind, read from the fake over all dates."""
    fake = FakePaperless(documents, document_types=TYPES)
    queries: tuple[tuple[bm.BillKind, tuple[str, ...]], ...] = (
        ("bill", BILL_TYPES),
        ("credit_note", CREDIT_NOTE_TYPES),
    )
    return [
        bm.BillForm(bill=bill, kind=kind)
        for kind, document_types in queries
        for bill in fake.bills(
            document_types=document_types,
            created_from=datetime.date.min,
            created_to=datetime.date.max,
            total_field=TOTAL_FIELD,
        ).bills
    ]


def outcome(found: bm.BillMatchReport | bm.BillMatching) -> dict[Hashable, Result]:
    return {
        match.key: (match.doc_match, match.doc_id, match.doc_candidates)
        for match in found.matches
    }


def counts(report: bm.BillMatchReport) -> tuple[int, int, list[int]]:
    """``(duplicates_dropped, conflicts, bill IDs)``, once nothing is seen to be skipped."""
    assert {reason: count for reason, count in report.skipped.items() if count} == {}
    return report.duplicates_dropped, report.conflicts, [b.document_id for b in report.bills]


def assert_mixed_pairs_are_stable(
    mixed: bm.BillMatchReport, *stable: bm.BillMatchReport
) -> None:
    """Every pair a mixed read makes is the same pair in each stable read, and it makes
    one: without a pair there would be nothing to compare."""
    paired = [match for match in mixed.matches if match.doc_match in ("linked", "weak")]
    assert paired, "the mixed read pairs no row"
    for match in paired:
        for each in stable:
            assert outcome(each)[match.key][:2] == (match.doc_match, match.doc_id)


# --- readers around the fake: each only chooses which fake answers -----------------

_Call = tuple[tuple[str, ...], datetime.date, datetime.date, str]


class Recording:
    """A reader that records every bills() call and lets the fake answer it."""

    def __init__(self, inner: PaperlessReader) -> None:
        self.inner = inner
        self.calls: list[_Call] = []

    def bills(
        self,
        *,
        document_types: Collection[str],
        created_from: datetime.date,
        created_to: datetime.date,
        total_field: str,
    ) -> BillQueryResult:
        self.calls.append((tuple(document_types), created_from, created_to, total_field))
        return self.inner.bills(
            document_types=document_types,
            created_from=created_from,
            created_to=created_to,
            total_field=total_field,
        )

    def history(self, document_id: int) -> tuple[HistoryEntry, ...]:
        return self.inner.history(document_id)

    def count_outside_types(self, allowed_types: Collection[str]) -> int:
        return self.inner.count_outside_types(allowed_types)


class TwoStates:
    """A reader that answers the bill query from one fake and the credit-note one from another.

    paperless as it is when a document changes between the matcher's two queries.
    """

    def __init__(self, bills_from: PaperlessReader, credit_notes_from: PaperlessReader) -> None:
        self.answers = {BILL_TYPES: bills_from, CREDIT_NOTE_TYPES: credit_notes_from}

    def bills(
        self,
        *,
        document_types: Collection[str],
        created_from: datetime.date,
        created_to: datetime.date,
        total_field: str,
    ) -> BillQueryResult:
        return self.answers[tuple(document_types)].bills(
            document_types=document_types,
            created_from=created_from,
            created_to=created_to,
            total_field=total_field,
        )

    def history(self, document_id: int) -> tuple[HistoryEntry, ...]:
        return self.answers[BILL_TYPES].history(document_id)

    def count_outside_types(self, allowed_types: Collection[str]) -> int:
        return self.answers[BILL_TYPES].count_outside_types(allowed_types)


class Unreachable:
    """A reader whose paperless does not answer."""

    def __init__(self, error: PaperlessUnreachableError) -> None:
        self.error = error

    def bills(
        self,
        *,
        document_types: Collection[str],
        created_from: datetime.date,
        created_to: datetime.date,
        total_field: str,
    ) -> BillQueryResult:
        raise self.error

    def history(self, document_id: int) -> tuple[HistoryEntry, ...]:
        raise self.error

    def count_outside_types(self, allowed_types: Collection[str]) -> int:
        raise self.error


if TYPE_CHECKING:

    def _are_paperless_readers(
        recording: Recording, two_states: TwoStates, unreachable: Unreachable
    ) -> tuple[PaperlessReader, ...]:
        return recording, two_states, unreachable  # mypy strict checks the protocol here


# --- (1) to (8): one case at a time ------------------------------------------------


def test_one_bill_and_one_row_link() -> None:
    rows = [make_row("r", 4290)]
    report = read([document(3, "EUR42.90")], rows)
    assert outcome(report) == {"r": ("linked", 3, 1)}
    assert counts(report) == (0, 0, [3])
    pure = bm.match_bills(
        rows, forms_of([document(3, "EUR42.90")]), config=make_config(), already_linked=()
    )
    assert outcome(pure) == {"r": ("linked", 3, 1)}


def test_ambiguity_stays_unlinked() -> None:
    two_bills = read([document(3, "EUR42.90"), document(4, "EUR42.90")], [make_row("r", 4290)])
    assert outcome(two_bills) == {"r": ("ambiguous", None, 2)}
    two_rows = read([document(3, "EUR42.90")], [make_row("r1", 4290), make_row("r2", 4290)])
    assert outcome(two_rows) == {"r1": ("ambiguous", None, 1), "r2": ("ambiguous", None, 1)}
    # A weak candidate counts toward ambiguity like a strong one.
    strong_and_weak = read(
        [document(3, "EUR42.90"), document(4, "EUR42.90", correspondent=None)],
        [make_row("r", 4290)],
    )
    assert outcome(strong_and_weak) == {"r": ("ambiguous", None, 2)}


def test_identical_copies_are_one_invoice() -> None:
    rows = [make_row("r", 4290)]
    identical = read(
        [
            document(4, "EUR42.90", checksum=SHARED, tags=(7,)),
            document(3, "EUR42.90", checksum=SHARED, tags=(7,)),
        ],
        rows,
    )
    assert outcome(identical) == {"r": ("linked", 3, 1)}
    assert counts(identical) == (1, 0, [3])
    # Filed under two bill types with other tags: still one invoice.
    filed_apart = read(
        [
            document(3, "EUR42.90", checksum=SHARED, type_id=RECHNUNG, tags=(7, 9)),
            document(4, "EUR42.9", checksum=SHARED, type_id=QUITTUNG, tags=()),
        ],
        rows,
    )
    assert outcome(filed_apart) == {"r": ("linked", 3, 1)}
    assert counts(filed_apart) == (1, 0, [3])


def test_a_bill_without_a_confirmed_correspondent_is_weak() -> None:
    for correspondent in (None, UNCONFIRMED, CONFIRMED_NONE):
        report = read(
            [document(3, "EUR42.90", correspondent=correspondent)], [make_row("r", 4290)]
        )
        assert outcome(report) == {"r": ("weak", 3, 1)}, correspondent


def test_a_correspondent_associated_elsewhere_is_no_candidate() -> None:
    rows = [make_row("r", 4290)]
    documents = [document(3, "EUR42.90", correspondent=ENERGY)]
    assert outcome(read(documents, rows)) == {"r": ("none", None, 0)}
    pure = bm.match_bills(rows, forms_of(documents), config=make_config(), already_linked=())
    assert outcome(pure) == {"r": ("none", None, 0)}


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (-3, ("linked", 3, 1)),
        (7, ("linked", 3, 1)),
        (-4, ("none", None, 0)),
        (8, ("none", None, 0)),
    ],
)
def test_the_window_is_inclusive_and_asymmetric(days: int, expected: Result) -> None:
    config = make_config(before=3, after=7)
    created = datetime.date(2026, 1, 10)
    rows = [make_row("r", 4290, posted=created + days * DAY)]
    documents = [document(3, "EUR42.90", created=created)]
    assert outcome(read(documents, rows, config=config)) == {"r": expected}
    # The window itself, with the bill given whatever range the query would have asked for.
    pure = bm.match_bills(rows, forms_of(documents), config=config, already_linked=())
    assert outcome(pure) == {"r": expected}


def test_a_match_is_exact() -> None:
    unmatched = {
        "a cent more": ([document(3, "EUR42.91")], make_row("r", 4290)),
        "another currency": ([document(3, "USD42.90")], make_row("r", 4290)),
        "a bill against an in row": ([document(3, "EUR42.90")], make_row("r", 4290, sign="in")),
        "a credit note against an out row": (
            [document(3, "EUR42.90", type_id=GUTSCHRIFT)],
            make_row("r", 4290),
        ),
    }
    for case, (documents, row) in unmatched.items():
        assert outcome(read(documents, [row])) == {"r": ("none", None, 0)}, case
    credit_note = read(
        [document(3, "EUR42.90", type_id=GUTSCHRIFT)], [make_row("r", 4290, sign="in")]
    )
    assert outcome(credit_note) == {"r": ("linked", 3, 1)}


def test_a_bill_linked_earlier_is_no_candidate_nor_is_its_copy() -> None:
    rows = [make_row("r", 4290)]
    assert outcome(read([document(10, "EUR42.90")], rows, linked=[10])) == {
        "r": ("none", None, 0)
    }
    copies = [
        document(10, "EUR42.90", checksum=SHARED),
        document(11, "EUR42.90", checksum=SHARED),
    ]
    assert outcome(read(copies, rows)) == {"r": ("linked", 10, 1)}
    for linked in ([11], [10]):  # whichever copy carried the link
        report = read(copies, rows, linked=linked)
        assert outcome(report) == {"r": ("none", None, 0)}, linked
        assert counts(report) == (1, 0, []), linked


# --- (9): one mixed batch, in any order ---------------------------------------------


def mixed_batch() -> tuple[list[bm.BankRow], list[SyntheticDocument]]:
    """Cases (1), (2), (3), (4), (5), (7), (12a) and (12b), and a chain, each with amounts
    no other case uses, so that they cannot interact."""
    rows = [
        make_row("1", 1001),
        make_row("2-two-bills", 2001),
        make_row("2-two-rows-1", 2002),
        make_row("2-two-rows-2", 2002),
        make_row("2-strong-and-weak", 2003),
        make_row("3-identical", 3001),
        make_row("3-filed-apart", 3002),
        make_row("4-no-correspondent", 4001),
        make_row("4-unconfirmed", 4002),
        make_row("4-confirmed-none", 4003),
        make_row("5-elsewhere", 5001),
        make_row("7-a-cent-more", 7001),
        make_row("7-another-currency", 7101),
        make_row("7-bill-against-in", 7201, sign="in"),
        make_row("7-credit-note-against-out", 7301),
        make_row("7-credit-note-against-in", 7401, sign="in"),
        make_row("12a-r1", 8001),
        make_row("12a-r2", 8002),
        make_row("12b-out", 8101),
        make_row("12b-in", 8101, sign="in"),
        # A greedy matcher, taking A first, would link A to b1 and then B to b2.
        make_row("chain-A", 1234, posted=datetime.date(2026, 1, 10)),
        make_row("chain-B", 1234, posted=datetime.date(2026, 1, 21)),
    ]
    documents = [
        document(101, "EUR10.01"),
        document(201, "EUR20.01"),
        document(202, "EUR20.01"),
        document(203, "EUR20.02"),
        document(204, "EUR20.03"),
        document(205, "EUR20.03", correspondent=None),
        document(301, "EUR30.01", checksum=SHARED),
        document(302, "EUR30.01", checksum=SHARED),
        document(303, "EUR30.02", checksum=OTHER, tags=(7,)),
        document(304, "EUR30.02", checksum=OTHER, type_id=QUITTUNG, tags=(9,)),
        document(401, "EUR40.01", correspondent=None),
        document(402, "EUR40.02", correspondent=UNCONFIRMED),
        document(403, "EUR40.03", correspondent=CONFIRMED_NONE),
        document(501, "EUR50.01", correspondent=ENERGY),
        document(701, "EUR70.02"),
        document(702, "USD71.01"),
        document(703, "EUR72.01"),
        document(704, "EUR73.01", type_id=GUTSCHRIFT),
        document(705, "EUR74.01", type_id=GUTSCHRIFT),
        document(801, "EUR80.01", checksum=THIRD),
        document(802, "EUR80.02", checksum=THIRD),
        document(803, "EUR80.02"),
        document(811, "EUR81.01", checksum="d" * 64),
        document(812, "EUR81.01", checksum="d" * 64, type_id=GUTSCHRIFT),
        # b1 is a candidate for A and B, b2 for B only.
        document(901, "EUR12.34", correspondent=None, created=datetime.date(2026, 1, 12)),
        document(902, "EUR12.34", correspondent=None, created=datetime.date(2026, 1, 25)),
    ]
    return rows, documents


def test_the_result_does_not_depend_on_the_order_of_rows_or_bills() -> None:
    rows, documents = mixed_batch()
    report = read(documents, rows)
    expected: dict[Hashable, Result] = {
        "1": ("linked", 101, 1),
        "2-two-bills": ("ambiguous", None, 2),
        "2-two-rows-1": ("ambiguous", None, 1),
        "2-two-rows-2": ("ambiguous", None, 1),
        "2-strong-and-weak": ("ambiguous", None, 2),
        "3-identical": ("linked", 301, 1),
        "3-filed-apart": ("linked", 303, 1),
        "4-no-correspondent": ("weak", 401, 1),
        "4-unconfirmed": ("weak", 402, 1),
        "4-confirmed-none": ("weak", 403, 1),
        "5-elsewhere": ("none", None, 0),
        "7-a-cent-more": ("none", None, 0),
        "7-another-currency": ("none", None, 0),
        "7-bill-against-in": ("none", None, 0),
        "7-credit-note-against-out": ("none", None, 0),
        "7-credit-note-against-in": ("linked", 705, 1),
        "12a-r1": ("ambiguous", None, 1),
        "12a-r2": ("ambiguous", None, 2),
        "12b-out": ("ambiguous", None, 1),
        "12b-in": ("ambiguous", None, 1),
        "chain-A": ("ambiguous", None, 1),
        "chain-B": ("ambiguous", None, 2),
    }
    found = outcome(report)
    for key, result in expected.items():
        assert found[key] == result, key
    assert found == expected
    # (duplicates_dropped, conflicts, bill IDs): four pairs of copies, two of them
    # conflicting (12a and 12b), and every other invoice by its lowest ID.
    bill_ids = [101, 201, 202, 203, 204, 205, 301, 303, 401, 402, 403, 501, 701, 702, 703]
    expected_counts = (4, 2, [*bill_ids, 704, 705, 803, 901, 902])
    assert counts(report) == expected_counts
    forms = forms_of(documents)
    for seed in SEEDS:
        rng = random.Random(seed)  # noqa: S311  # test data, not a security context
        shuffled_rows = rng.sample(rows, len(rows))
        shuffled = read(rng.sample(documents, len(documents)), shuffled_rows)
        assert outcome(shuffled) == expected, seed
        assert counts(shuffled) == expected_counts, seed
        # One result per row, in the order of the rows.
        assert [match.key for match in shuffled.matches] == [row.key for row in shuffled_rows]
        # The fake returns bills by ID, so give the pure function the bills shuffled too.
        pure = bm.match_bills(
            shuffled_rows,
            rng.sample(forms, len(forms)),
            config=make_config(),
            already_linked=(),
        )
        assert outcome(pure) == expected, seed


# --- (10): a link changes nothing else ---------------------------------------------

# bill_matcher's package: its relative imports resolve against it.
PACKAGE = ("autobook", "pipeline")
LEDGER_PACKAGE = "autobook.book"
# The modules that import a module named at run time. bill_matcher needs none of them, so
# importing one is refused under any name it is bound to: `from importlib import
# import_module as load` is caught at the import, whatever the call `load(...)` looks like.
IMPORTERS = ("importlib", "imp", "builtins", "__builtin__", "pkgutil", "runpy", "zipimport")
# The builtins that import a module or run source text, and the names that reach them.
# Each is refused as a name, as an attribute and as a string (`getattr(x, "__import__")`).
RUN_TIME_IMPORTS = frozenset(
    {"__import__", "__builtins__", "import_module", "importlib", "exec", "eval", "compile"}
)


def _full_names(node: ast.ImportFrom) -> list[str] | None:
    """``from M import n`` as both ``M`` and ``M.n`` (``n`` can be a module), with a
    relative ``M`` resolved against PACKAGE by its level; None if it leaves the package."""
    if node.level > len(PACKAGE):
        return None
    anchor = PACKAGE[: len(PACKAGE) - node.level + 1] if node.level else ()
    module = ".".join([*anchor, *([node.module] if node.module else [])])
    return [module, *(f"{module}.{alias.name}" for alias in node.names)]


def _refused(name: str) -> bool:
    """Whether a full dotted import name is in the ledger package or an importer."""
    return any(
        name == package or name.startswith(f"{package}.")
        for package in (LEDGER_PACKAGE, *IMPORTERS)
    )


def _spelled(node: ast.AST) -> tuple[int, str] | None:
    """The line and the text of a name, an attribute or a string; None for other nodes."""
    if isinstance(node, ast.Name):
        return node.lineno, node.id
    if isinstance(node, ast.Attribute):
        return node.lineno, node.attr
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.lineno, node.value
    return None


def boundary_problems(source: str) -> list[str]:
    """Every import of the ledger package anywhere in ``source``, and every means of
    importing a module named at run time, each with its line.

    Not `check_licences.imported_modules`, which reduces each name to its top level and
    skips relative imports: here every import statement is resolved to full dotted names.
    A run-time import is refused by its means, not by the shape of its call, so binding
    the importer to another name does not hide it. A syntax walk reads names, not values:
    an importer reached through a name built at run time, or through another module's
    internals, is beyond it. bill_matcher needs neither, and either stands out in review.
    """
    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        spelled = _spelled(node)
        if spelled is not None and spelled[1] in RUN_TIME_IMPORTS:
            problems.append(f"line {spelled[0]}: {spelled[1]}, a run-time import")
        if isinstance(node, ast.Import):
            names: list[str] | None = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = _full_names(node)
        else:
            continue
        if names is None:
            problems.append(f"line {node.lineno}: a relative import beyond the top package")
            continue
        problems.extend(
            f"line {node.lineno}: imports {name}" for name in names if _refused(name)
        )
    return problems


def test_a_link_changes_nothing_else() -> None:
    rows, documents = mixed_batch()
    before = copy.deepcopy(rows)
    report = read(documents, rows)
    assert rows == before
    for row in rows:
        with pytest.raises(dataclasses.FrozenInstanceError):
            row.amount_cents = 1  # type: ignore[misc]
    shape = ["key", "doc_match", "doc_id", "doc_candidates"]
    assert [field.name for field in dataclasses.fields(bm.BillMatch)] == shape
    assert {match.doc_match for match in report.matches} == {
        "linked",
        "weak",
        "ambiguous",
        "none",
    }
    for match in report.matches:
        assert type(match) is bm.BillMatch
        assert list(vars(match)) == shape
        with pytest.raises(dataclasses.FrozenInstanceError):
            match.doc_id = 1  # type: ignore[misc]

    # The matcher imports nothing from the ledger package, and has no means of importing a
    # module named at run time: its own syntax tree, read whole.
    assert boundary_problems(Path(bm.__file__).read_text(encoding="utf-8")) == []
    # ... read by a walk that catches each way of naming that package, and each run-time
    # import under any name, and nothing else.
    renamed = "from importlib import import_module as load\nload('autobook.book')"
    assert boundary_problems(renamed) == [
        "line 1: imports importlib",
        "line 1: imports importlib.import_module",
    ]
    for caught in (
        "from autobook.book import x",
        "from ..book import x",
        "from .. import book",
        "import autobook.book.ledger",
        "def f():\n    from autobook.book.reader import read",
        "from ... import x",
        "import importlib\nimportlib.import_module('autobook.book')",
        "import importlib as loader\nloader.import_module('autobook.book')",
        "from importlib import util",
        "__import__('autobook.book')",
        "load = __import__\nload('autobook.book')",
        "import builtins as b\nb.__import__('autobook.book')",
        "getattr(collections, '__builtins__')['__import__']('autobook.book')",
        "from pkgutil import resolve_name as find\nfind('autobook.book:x')",
        "exec('import autobook.book')",
        "code = compile('import autobook.book', '', 'exec')",
    ):
        assert boundary_problems(caught), caught
    for allowed in (
        "from autobook.pipeline.paperless import Bill",
        "from .paperless import Bill",
        "from autobook import contracts",
        "import autobook.bookkeeping",
        '"""Imports nothing at run time: no importlib, no __import__."""',
        "evaluate = 'execute'",
    ):
        assert boundary_problems(allowed) == [], allowed


# --- (11): reading the bills for a batch -------------------------------------------


def test_the_bills_are_read_in_two_queries_bills_first() -> None:
    rows = [
        make_row("out", 4290, posted=datetime.date(2026, 1, 20)),
        make_row("in", 490, sign="in", posted=datetime.date(2026, 1, 5)),
    ]
    documents = [
        document(3, "EUR42.90", created=datetime.date(2026, 1, 15)),
        document(7, "EUR4.90", type_id=GUTSCHRIFT),
        # Totals the reader skips, under both queries.
        document(20, "EUR-1.00"),
        document(21, "42.90"),
        document(22, "EUR0.00", type_id=GUTSCHRIFT),
        document(23, "EUR1.005", type_id=GUTSCHRIFT),
    ]
    reader = Recording(FakePaperless(documents, document_types=TYPES))
    report = bm.read_and_match_bills(reader, rows, config=make_config(), already_linked=())
    # [earliest posting - after, latest posting + before]
    window = (datetime.date(2025, 12, 26), datetime.date(2026, 1, 25))
    assert reader.calls == [
        (BILL_TYPES, *window, TOTAL_FIELD),
        (CREDIT_NOTE_TYPES, *window, TOTAL_FIELD),
    ]
    assert outcome(report) == {"out": ("linked", 3, 1), "in": ("linked", 7, 1)}
    assert dict(report.skipped) == {
        SkipReason.NOT_POSITIVE: 2,
        SkipReason.NO_CURRENCY: 1,
        SkipReason.TOO_MANY_DECIMALS: 1,
    }
    assert (report.duplicates_dropped, report.conflicts) == (0, 0)
    assert [bill.document_id for bill in report.bills] == [3, 7]

    # An empty batch asks nothing.
    idle = Recording(FakePaperless(documents, document_types=TYPES))
    empty = bm.read_and_match_bills(idle, [], config=make_config(), already_linked=())
    assert idle.calls == []
    assert (empty.matches, dict(empty.skipped), empty.duplicates_dropped) == ((), {}, 0)
    assert (empty.conflicts, empty.bills) == (0, ())


def test_dates_at_the_ends_of_the_calendar_do_not_abort_the_batch() -> None:
    first, last = datetime.date.min, datetime.date.max
    rows = [make_row("first", 4290, posted=first), make_row("last", 4290, posted=last)]
    reader = Recording(
        FakePaperless(
            [document(3, "EUR42.90", created=first), document(4, "EUR42.90", created=last)],
            document_types=TYPES,
        )
    )
    report = bm.read_and_match_bills(reader, rows, config=make_config(), already_linked=())
    assert [call[1:3] for call in reader.calls] == [(first, last), (first, last)]
    assert outcome(report) == {"first": ("linked", 3, 1), "last": ("linked", 4, 1)}


def test_part_of_a_batch_matches_on_its_read_as_on_one_of_its_own() -> None:
    part = [make_row("out", 4290), make_row("in", 490, sign="in")]
    rows = [*part, make_row("early", 4290, posted=POSTED - 90 * DAY)]
    first, last = POSTED - 10 * DAY, POSTED + 5 * DAY  # what a read for `part` asks for
    documents = [
        document(3, "EUR42.90", created=first, checksum=SHARED),
        # A copy that differs, a day too early: it makes a conflict only where it is read.
        document(4, "EUR42.90", created=first - DAY, checksum=SHARED),
        document(5, "EUR42.90", created=last + DAY),
        document(7, "EUR4.90", created=last, type_id=GUTSCHRIFT),
        document(8, "EUR4.90", created=first - DAY, type_id=GUTSCHRIFT),
    ]
    whole = read(documents, rows)
    assert len(whole.forms) == 4  # all but document 5
    config = make_config()

    forms = bm.forms_in_range(part, whole.forms, config=config)

    alone = read(documents, part)
    assert forms == alone.forms
    assert [form.bill.document_id for form in forms] == [3, 7]
    pure = bm.match_bills(part, forms, config=config, already_linked=())
    assert pure.matches == alone.matches
    assert outcome(alone) == {"out": ("linked", 3, 1), "in": ("linked", 7, 1)}
    assert bm.forms_in_range([], whole.forms, config=config) == ()


def test_a_document_with_malformed_metadata_costs_that_document_only() -> None:
    rows = [
        make_row("out", 4290),
        make_row("other", 1000),
        make_row("in", 490, sign="in"),
        make_row("broken", 5500),
    ]
    documents = [
        document(3, "EUR42.90"),
        document(4, "EUR10.00"),
        document(7, "EUR4.90", type_id=GUTSCHRIFT),
    ]
    broken_bill = malformed(document(5, "EUR55.00"))
    broken_note = malformed(document(8, "EUR66.00", type_id=GUTSCHRIFT))
    without = read(documents, rows)

    report = read([*documents, broken_bill], rows)

    assert report.matches == without.matches
    assert outcome(report) == {
        "out": ("linked", 3, 1),
        "other": ("linked", 4, 1),
        "in": ("linked", 7, 1),
        "broken": ("none", None, 0),
    }
    assert report.bills == without.bills
    assert dict(report.skipped) == {SkipReason("malformed_metadata"): 1}
    # One skipped by each query: the counts add up.
    both = read([*documents, broken_bill, broken_note], rows)
    assert both.matches == without.matches
    assert dict(both.skipped) == {SkipReason("malformed_metadata"): 2}


def test_a_retyped_document_that_one_query_skips_can_still_pair() -> None:
    """The counts say what each query skipped, not which documents are missing. A bill
    retyped to a credit note between the two queries is a conflict only where both return
    it. Skipped by one, it is counted and the other's form can pair (ch.5 names the gap)."""
    rows = [make_row("out", 4290), make_row("in", 4290, sign="in")]
    bill, note = document(3, "EUR42.90"), document(3, "EUR42.90", type_id=GUTSCHRIFT)
    linked: Result = ("linked", 3, 1)
    none: Result = ("none", None, 0)
    cases = {
        "the bill query skips it": (malformed(bill), note, none, linked, 1),
        "the credit-note query does": (bill, malformed(note), linked, none, 1),
        "both do": (malformed(bill), malformed(note), none, none, 2),
    }
    for case, (first, second, outgoing, incoming, skips) in cases.items():
        report = read_two_states([first], [second], rows)
        assert outcome(report) == {"out": outgoing, "in": incoming}, case
        assert dict(report.skipped) == {SkipReason("malformed_metadata"): skips}, case
        assert (len(report.forms), report.conflicts) == (2 - skips, 0), case


def test_errors_from_the_reader_propagate_unchanged() -> None:
    rows = [make_row("r", 4290)]
    error = PaperlessUnreachableError("paperless could not be reached (TimeoutError)")
    with pytest.raises(PaperlessUnreachableError) as raised:
        bm.read_and_match_bills(
            Unreachable(error), rows, config=make_config(), already_linked=()
        )
    assert raised.value is error


# --- (12): copies that disagree and documents that change only fail to link ---------


def test_copies_that_disagree_on_the_total_never_pair() -> None:
    documents = [
        document(3, "EUR42.90", checksum=SHARED),
        document(9, "EUR10.00", checksum=SHARED),
        document(5, "EUR10.00"),
    ]
    report = read(documents, [make_row("r1", 4290), make_row("r2", 1000)])
    assert outcome(report) == {"r1": ("ambiguous", None, 1), "r2": ("ambiguous", None, 2)}
    assert counts(report) == (1, 1, [5])


def test_copies_that_disagree_on_the_kind_never_pair() -> None:
    documents = [
        document(7, "EUR40.00", checksum=SHARED),
        document(8, "EUR40.00", checksum=SHARED, type_id=GUTSCHRIFT),
    ]
    report = read(documents, [make_row("out", 4000), make_row("in", 4000, sign="in")])
    assert outcome(report) == {"out": ("ambiguous", None, 1), "in": ("ambiguous", None, 1)}
    assert counts(report) == (1, 1, [])


def test_copies_that_differ_in_one_matched_field_never_pair() -> None:
    rows = [make_row("r", 4290)]
    fits = document(20, "EUR42.90", checksum=SHARED)
    variants = {
        "total": [fits, document(21, "EUR42.91", checksum=SHARED)],
        "currency": [fits, document(21, "USD42.90", checksum=SHARED)],
        "created": [fits, document(21, "EUR42.90", checksum=SHARED, created=CREATED + DAY)],
        # 20 fits weakly, with no correspondent; 21's is confirmed for another token only.
        "correspondent": [
            document(20, "EUR42.90", checksum=SHARED, correspondent=None),
            document(21, "EUR42.90", checksum=SHARED, correspondent=ENERGY),
        ],
        "kind": [fits, document(21, "EUR42.90", checksum=SHARED, type_id=GUTSCHRIFT)],
    }
    for variant, documents in variants.items():
        report = read(documents, rows)
        assert outcome(report) == {"r": ("ambiguous", None, 1)}, variant
        assert counts(report) == (1, 1, []), variant


def test_a_document_seen_under_two_checksums_joins_both_invoices() -> None:
    # "own" and its document 9 take no part in this: they are the pair the mixed read makes.
    rows = [make_row("r", 4290), make_row("own", 1100)]
    stays = [
        document(4, "EUR42.90", checksum=SHARED),
        document(5, "EUR42.90", checksum=OTHER),
        document(7, "EUR42.90", checksum=THIRD),
        document(9, "EUR11.00"),
    ]
    state_1 = [document(3, "EUR99.99", checksum=SHARED), *stays]
    state_2 = [document(3, "EUR99.99", checksum=OTHER, type_id=GUTSCHRIFT), *stays]
    stable_1, stable_2 = read(state_1, rows), read(state_2, rows)
    own: Result = ("linked", 9, 1)
    assert outcome(stable_1) == {"r": ("ambiguous", None, 3), "own": own}
    assert outcome(stable_2) == {"r": ("ambiguous", None, 3), "own": own}
    mixed = read_two_states(state_1, state_2, rows)
    # One invoice {3, 4, 5}, conflicting, document 7, and document 9 for "own".
    expected: dict[Hashable, Result] = {"r": ("ambiguous", None, 2), "own": own}
    assert outcome(mixed) == expected
    assert counts(mixed) == (2, 1, [7, 9])
    assert_mixed_pairs_are_stable(mixed, stable_1, stable_2)
    # The fake returns bills by ID, so shuffling its documents would change nothing: give
    # the pure function the forms the mixed read saw, shuffled.
    forms = [form for form in forms_of(state_1) if form.kind == "bill"]
    forms += [form for form in forms_of(state_2) if form.kind == "credit_note"]
    for seed in SEEDS:
        rng = random.Random(seed)  # noqa: S311  # test data, not a security context
        pure = bm.match_bills(
            rng.sample(rows, len(rows)),
            rng.sample(forms, len(forms)),
            config=make_config(),
            already_linked=(),
        )
        assert outcome(pure) == expected, seed
        assert (pure.duplicates_dropped, pure.conflicts) == (2, 1), seed
        assert [bill.document_id for bill in pure.bills] == [7, 9], seed


def test_a_document_retyped_between_the_queries_never_pairs() -> None:
    rows = [make_row("out", 4290), make_row("in", 4290, sign="in"), make_row("own", 1100)]
    others = [
        document(7, "EUR42.90"),
        document(8, "EUR42.90", type_id=GUTSCHRIFT),
        document(9, "EUR11.00"),
    ]
    state_1 = [document(3, "EUR42.90"), *others]
    state_2 = [document(3, "EUR42.90", type_id=GUTSCHRIFT), *others]
    stable_1, stable_2 = read(state_1, rows), read(state_2, rows)
    own: Result = ("linked", 9, 1)
    assert outcome(stable_1) == {
        "out": ("ambiguous", None, 2),
        "in": ("linked", 8, 1),
        "own": own,
    }
    assert outcome(stable_2) == {
        "out": ("linked", 7, 1),
        "in": ("ambiguous", None, 2),
        "own": own,
    }
    mixed = read_two_states(state_1, state_2, rows)
    assert outcome(mixed) == {
        "out": ("ambiguous", None, 2),
        "in": ("ambiguous", None, 2),
        "own": own,
    }
    assert counts(mixed) == (0, 1, [7, 8, 9])
    assert_mixed_pairs_are_stable(mixed, stable_1, stable_2)


def test_a_copy_retyped_between_the_queries_never_pairs() -> None:
    rows = [make_row("r", 4290), make_row("own", 1100)]
    other = document(9, "EUR11.00")
    state_1 = [
        document(4, "EUR42.90", checksum=SHARED),
        document(6, "EUR42.90", checksum=SHARED),
        other,
    ]
    retyped = document(6, "EUR42.90", checksum=SHARED, type_id=GUTSCHRIFT)
    state_2 = [state_1[0], retyped, other]
    stable_1, stable_2 = read(state_1, rows), read(state_2, rows)
    own: Result = ("linked", 9, 1)
    assert outcome(stable_1) == {"r": ("linked", 4, 1), "own": own}
    assert outcome(stable_2) == {"r": ("ambiguous", None, 1), "own": own}
    mixed = read_two_states(state_1, state_2, rows)
    assert outcome(mixed) == {"r": ("ambiguous", None, 1), "own": own}
    assert counts(mixed) == (1, 1, [9])
    assert_mixed_pairs_are_stable(mixed, stable_1, stable_2)


def test_a_used_up_invoice_whose_copies_disagree_is_kept() -> None:
    documents = [
        document(30, "EUR42.90", checksum=SHARED),
        document(31, "EUR42.91", checksum=SHARED),
    ]
    report = read(documents, [make_row("r", 4290)], linked=[31])
    assert outcome(report) == {"r": ("ambiguous", None, 1)}
    assert counts(report) == (1, 1, [])


def test_a_document_given_as_two_records_never_pairs() -> None:
    rows = [make_row("r", 4290)]
    (form,) = forms_of([document(3, "EUR42.90", tags=(7,))])
    retagged = dataclasses.replace(form, bill=dataclasses.replace(form.bill, tag_ids=(9,)))
    config = make_config()
    once = bm.match_bills(rows, [form, form], config=config, already_linked=())
    assert outcome(once) == {"r": ("linked", 3, 1)}
    assert (once.duplicates_dropped, once.conflicts) == (0, 0)
    twice = bm.match_bills(rows, [form, retagged], config=config, already_linked=())
    assert outcome(twice) == {"r": ("ambiguous", None, 1)}
    assert (twice.duplicates_dropped, twice.conflicts, twice.bills) == (0, 1, ())


# --- the inputs are checked ----------------------------------------------------------


def test_the_configuration_is_checked() -> None:
    config = make_config()
    for change, field in (
        ({"before_days": -1}, "before_days"),
        ({"after_days": True}, "after_days"),
        ({"bill_types": ()}, "bill_types"),
        ({"bill_types": ["Rechnung"]}, "bill_types"),
        ({"credit_note_types": ("Gutschrift", "RECHNUNG")}, r"credit_note_types\[1\]"),
        ({"total_field": ""}, "total_field"),
        ({"associations": {MARKET: {MERCHANT}}}, "associations"),
        ({"associations": {MARKET: frozenset({""})}}, "associations"),
        ({"associations": {"2": frozenset({MERCHANT})}}, "associations"),
    ):
        with pytest.raises(bm.BillMatchError, match=field):
            dataclasses.replace(config, **change)
    # The configuration keeps its own copy of the associations.
    associations = {MARKET: frozenset({MERCHANT})}
    kept = dataclasses.replace(config, associations=associations)
    associations[MARKET] = frozenset({"SOMETHINGELSE"})
    assert kept.associations == {MARKET: frozenset({MERCHANT})}


def test_rows_and_their_batch_are_checked() -> None:
    row = make_row("r", 4290)
    for change, field in (
        ({"amount_cents": 0}, "amount_cents"),
        ({"amount_cents": 42.9}, "amount_cents"),
        ({"sign": "both"}, "sign"),
        ({"currency": ""}, "currency"),
        ({"post_date": datetime.datetime(2026, 1, 5, tzinfo=datetime.UTC)}, "post_date"),
        ({"token": None}, "token"),
        ({"key": ["r"]}, "key"),
    ):
        with pytest.raises(bm.BillMatchError, match=field):
            dataclasses.replace(row, **change)
    config = make_config()
    with pytest.raises(bm.BillMatchError, match="same key"):
        bm.match_bills([row, make_row("r", 1000)], [], config=config, already_linked=())
    with pytest.raises(bm.BillMatchError, match="already_linked"):
        bm.match_bills([row], [], config=config, already_linked=["3"])  # type: ignore[list-item]
    (form,) = forms_of([document(3, "EUR42.90")])
    with pytest.raises(bm.BillMatchError, match="kind"):
        dataclasses.replace(form, kind="invoice")  # type: ignore[arg-type]
