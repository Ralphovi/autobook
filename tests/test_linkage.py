"""The linkage backtest (ch.5 5.2 *Trial tooling*, ch.6 6.6, proposal 0002 D2).

Every memo, amount, account and document here is invented; the document type and field
names are the test environment's seed's (`testenv/seed/seed_paperless.py`, `PLAN`). The
window and the thresholds are test inputs, not a recommendation.

The corpus is built by hand, so that every count below is planted on purpose. The
comment on each row says what it is there for.

Only modules that exist without this change are imported at module scope. Every name
the change adds is reached through the module object inside a test body, so with the
change reverted each test runs and fails instead of the file failing to import.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import resource
import signal
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NoReturn

import pytest

from autobook import contracts
from autobook.pipeline import normaliser, paperless, trial
from tests.fakes.paperless import FakePaperless, SyntheticDocument
from tests.fakes.paperless_world import DOCUMENT_TYPES

GIRO = ("Aktiva", "Girokonto")
ZWEITKONTO = ("Aktiva", "Zweitkonto")
LEBENSMITTEL = ("Ausgaben", "Lebensmittel")
STROM = ("Ausgaben", "Strombezug")
GASBEZUG = ("Ausgaben", "Gasbezug")
SONSTIGES = ("Ausgaben", "Sonstiges")
GEHALT = ("Einnahmen", "Gehalt")

# Correspondent IDs. None of them has a name here: the matcher never sees one.
MARKT, WECHSEL, GLEICHSTAND, NEU, STREUUNG = 700001, 700002, 700003, 700004, 700005

BEFORE_DAYS, AFTER_DAYS = 3, 10
MAX_DISTANCE, MIN_MARGIN = 0.5, 0.5
BILL_TYPES, CREDIT_NOTE_TYPES = ("Rechnung",), ("Gutschrift",)
TOTAL_FIELD = "Betrag"

TOKEN = "geheimes-testtoken-0123456789"  # noqa: S105 - invented, opens nothing
URL = "http://paperless.invalid:8000/geheimpfad"


def _row(
    memo: str,
    month: int,
    day: int,
    cents: int,
    destination: tuple[str, ...] = SONSTIGES,
    *,
    source: tuple[str, ...] = GIRO,
    sign: contracts.Sign = "out",
) -> contracts.CorpusRow:
    return contracts.CorpusRow(
        raw_memo=memo,
        amount_cents=cents,
        sign=sign,
        source_account=source,
        destination_account=destination,
        post_date=datetime.date(2025, month, day),
    )


ROWS: tuple[contracts.CorpusRow, ...] = (
    # January: paired 6, ambiguous 1, none 2
    _row("BEISPIELMARKT SAGT DANKE 4711", 1, 7, 429017, LEBENSMITTEL),
    _row("ZOOHANDLUNG QUAK", 1, 8, 551123),
    _row("OPTIK JUWEL", 1, 9, 662231),  # first of a 1:1 tie, the larger token
    _row("APOTHEKE VIOLA", 1, 10, 773341),  # second of it, the smaller token
    _row("MUSTER ENERGIE AG", 1, 12, 590047, STROM),  # two equal bills
    _row("MUSTER ENERGIE AG", 1, 13, 884453, GASBEZUG),  # no bill
    _row("BUCHLADEN FJORD", 1, 30, 995561),
    _row("FIRMA LOHN", 1, 28, 25000067, GEHALT, sign="in"),
    _row("TANKSTELLE NORD", 1, 31, 336671),  # takes the bill February's row could take
    # February: paired 5, ambiguous 0, none 2
    _row("BEISPIELMARKT SAGT DANKE 12", 2, 5, 439079, LEBENSMITTEL),
    _row("TANKSTELLE NORD", 2, 2, 336671),  # its bill is already linked
    _row("NEUHEIM KIOSK", 2, 10, 121383),  # novel; correspondent new this month
    _row("EISDIELE POLAR", 2, 11, 141589),  # novel; same correspondent, same month
    _row("BLUMEN MYRTE", 2, 14, 161797),  # novel; bill without correspondent
    _row("SCHUHHAUS ZWIRN", 2, 20, 181913),  # novel; no bill
    _row("BEISPIELMARKT", 2, 21, 202127, LEBENSMITTEL, sign="in"),  # a credit note
    # March: paired 4, ambiguous 2, none 1
    _row("BEISPIELMARKT", 3, 4, 222329, LEBENSMITTEL, source=ZWEITKONTO),  # agrees
    _row("RADWERK UHU", 3, 6, 242537),  # disagrees so far, agrees over all months
    _row("APOTHEKE VIOLA", 3, 7, 262743, source=ZWEITKONTO),  # agrees, by the tie rule
    _row("MUSTER ENERGIE AG", 3, 10, 282949, STROM),  # kNN: no margin; no bill
    _row("FITNESS KOBRA", 3, 15, 303153),  # two rows, one bill
    _row("FITNESS KOBRA", 3, 16, 303153),
    _row("BEISPIELMARKT", 3, 20, 323359, LEBENSMITTEL),  # kNN accepts it
    # April: paired 4, ambiguous 0, none 1
    _row("RADWERK UHU", 4, 3, 343561),
    _row("RADWERK UHU", 4, 10, 363767),
    _row("IMKEREI DROHNE", 4, 12, 383971),  # disagrees
    _row("WEINGUT XERES", 4, 20, 404173),  # disagrees
    _row("SCHREINEREI ULME", 4, 25, 424379),  # novel; no bill
)


def _bill(
    number: int,
    month: int,
    day: int,
    total: str | None,
    correspondent: int | None = None,
    *,
    kind: str = "Rechnung",
    checksum: int | None = None,
) -> SyntheticDocument:
    return SyntheticDocument(
        id=number,
        created=datetime.date(2025, month, day),
        document_type=DOCUMENT_TYPES[kind],
        correspondent=correspondent,
        amounts={} if total is None else {TOTAL_FIELD: total},
        original_checksum=f"{number if checksum is None else checksum:064d}",
    )


DOCUMENTS: tuple[SyntheticDocument, ...] = (
    _bill(900001, 1, 5, "EUR4290.17", MARKT),
    _bill(900002, 1, 5, "EUR4290.17", MARKT, checksum=900001),  # a duplicate upload
    _bill(900003, 1, 8, "EUR5511.23", WECHSEL),
    _bill(900004, 1, 12, "EUR6622.31", GLEICHSTAND),
    _bill(900005, 1, 4, "EUR7733.41", GLEICHSTAND),
    _bill(900006, 1, 10, "EUR5900.47"),
    _bill(900007, 1, 10, "EUR5900.47"),
    _bill(900008, 1, 29, "EUR9955.61", STREUUNG),
    # This one and its duplicate are in January's and in February's range.
    _bill(900009, 1, 30, "EUR3366.71"),
    _bill(900010, 1, 30, "EUR3366.71", checksum=900009),
    _bill(900011, 2, 5, "EUR4390.79", MARKT),
    _bill(900012, 2, 8, "EUR1213.83", NEU),
    _bill(900013, 2, 11, "EUR1415.89", NEU),
    _bill(900014, 2, 12, "EUR1617.97"),
    _bill(900015, 2, 19, "EUR2021.27", MARKT, kind="Gutschrift"),
    _bill(900016, 3, 1, "EUR2223.29", MARKT),
    _bill(900017, 3, 5, "EUR2425.37", WECHSEL),
    _bill(900018, 3, 7, "EUR2627.43", GLEICHSTAND),
    _bill(900019, 3, 14, "EUR3031.53", STREUUNG),
    _bill(900020, 3, 22, "EUR3233.59", MARKT),
    _bill(900021, 4, 1, "EUR3435.61", WECHSEL),
    _bill(900022, 4, 10, "EUR3637.67", WECHSEL),
    _bill(900023, 4, 12, "EUR3839.71", STREUUNG),
    _bill(900024, 4, 14, "EUR4041.73", STREUUNG),
    # Totals that must be skipped, in two months' ranges, of both kinds.
    _bill(900101, 1, 30, None),
    _bill(900102, 1, 30, ""),
    _bill(900103, 1, 30, "1234.56"),
    _bill(900104, 1, 30, "EUR1234,56"),
    _bill(900105, 1, 30, "EUR1.005"),
    _bill(900106, 1, 30, "EUR0.00"),
    _bill(900107, 1, 30, None, kind="Gutschrift"),
    # Documents of neither a bill nor a credit-note type: the visibility probe's.
    SyntheticDocument(900201, datetime.date(2025, 1, 31), DOCUMENT_TYPES["Kontoauszug"]),
    SyntheticDocument(900202, datetime.date(2025, 2, 28), DOCUMENT_TYPES["Kontoauszug"]),
    SyntheticDocument(900203, datetime.date(2025, 1, 15), DOCUMENT_TYPES["Privat"]),
    SyntheticDocument(900204, datetime.date(2025, 1, 20), None),
)


def _norm(tmp_path: Path) -> normaliser.Normaliser:
    empty = tmp_path / "normaliser"
    empty.mkdir(exist_ok=True)
    return normaliser.load(empty)


def _report(
    tmp_path: Path,
    rows: Iterable[contracts.CorpusRow] = ROWS,
    documents: Iterable[SyntheticDocument] = DOCUMENTS,
    *,
    credit_note_types: tuple[str, ...] = CREDIT_NOTE_TYPES,
    reader: FakePaperless | None = None,
) -> dict[str, Any]:
    return trial.linkage(
        contracts.CorpusContract(rows=tuple(rows)),
        _norm(tmp_path),
        FakePaperless(documents) if reader is None else reader,
        currency="EUR",
        before_days=BEFORE_DAYS,
        after_days=AFTER_DAYS,
        bill_types=BILL_TYPES,
        credit_note_types=credit_note_types,
        total_field=TOTAL_FIELD,
        max_distance=MAX_DISTANCE,
        min_margin=MIN_MARGIN,
    )


def _month(rows: int, paired: int, ambiguous: int, none: int) -> dict[str, int]:
    return {"rows": rows, "paired": paired, "ambiguous": ambiguous, "none": none}


def _band(correspondents: int, pairs: int) -> dict[str, int]:
    return {"correspondents": correspondents, "pairs": pairs}


# --- the numbers ------------------------------------------------------------------


def test_the_report_holds_the_planted_numbers(tmp_path: Path) -> None:
    report = _report(tmp_path)

    assert report == {
        "report": "linkage",
        "report_version": 1,
        "normaliser_version": _norm(tmp_path).version,
        "thresholds": {"max_distance": 0.5, "min_margin": 0.5, "half_life_days": 548.0},
        "window": {"before_days": 3, "after_days": 10},
        "currency": "EUR",
        "matching": {
            "rows": 28,
            "paired": 19,
            "ambiguous": 3,
            "none": 6,
            "rates": {"paired": 19 / 28, "ambiguous": 3 / 28, "none": 6 / 28},
        },
        "months": {
            "first": "2025-01",
            "last": "2025-04",
            "by_month": {
                "2025-01": _month(9, 6, 1, 2),
                "2025-02": _month(7, 5, 0, 2),
                "2025-03": _month(7, 4, 2, 1),
                "2025-04": _month(5, 4, 0, 1),
            },
        },
        "lag_days": {"-3": 1, "-2": 1, "0": 6, "1": 3, "2": 5, "3": 1, "6": 2},
        "documents": {
            "skipped": {
                "missing_total": 3,
                "no_currency": 1,
                "unparseable_total": 1,
                "too_many_decimals": 1,
                "not_positive": 1,
                "malformed_metadata": 0,
            },
            "duplicates_dropped": 2,
            "outside_types": 4,
        },
        "residual": {
            "residual_basis": "knn_abstentions",
            "note": report["residual"]["note"],
            "abstained": 14,
            "paired": 9,
            "split": {
                "no_correspondent": 1,
                "no_earlier_pair": 2,
                "agrees": 3,
                # A split on the pairs of all months would count 2 here and 4 above.
                "disagrees": 3,
            },
        },
        "upper_bound": {
            "associations": {
                "derived_from": "the pairs of all months, the future included",
                "agreement_bands": {
                    "[0,0.5)": _band(1, 3),
                    "[0.5,0.7)": _band(2, 5),
                    "[0.7,0.9)": _band(1, 4),
                    "[0.9,1]": _band(1, 5),
                },
            }
        },
    }
    # The proxy is said in the report's own words.
    assert "rows that 0001's cascade would abstain on" in report["residual"]["note"]
    assert "proxy" in report["residual"]["note"]
    assert json.loads(json.dumps(report)) == report


def test_the_residual_is_what_the_backtest_abstains_on(tmp_path: Path) -> None:
    report = _report(tmp_path)
    accounts: dict[tuple[str, ...], contracts.Root] = {
        row.source_account: "assets" for row in ROWS
    }
    accounts.update({row.destination_account: "expenses" for row in ROWS})
    accounts.update({GEHALT: "income"})
    coa = contracts.CoaContract(
        accounts=tuple(
            contracts.CoaAccount(path, root, datetime.date(2020, 1, 1), None, ("EUR",))
            for path, root in accounts.items()
        )
    )
    knn = trial.backtest(
        contracts.CorpusContract(rows=ROWS),
        _norm(tmp_path),
        coa=coa,
        max_distance=MAX_DISTANCE,
        min_margin=MIN_MARGIN,
    )["methods"]["knn"]["strata"]["all"]

    assert report["residual"]["abstained"] == knn["rows"] - knn["accepted"]


def test_an_earlier_month_takes_the_bill_two_months_could(tmp_path: Path) -> None:
    rows = (
        # Given out of date order: the months are matched in date order all the same.
        _row("TANKSTELLE NORD", 2, 2, 336671),
        _row("TANKSTELLE NORD", 1, 31, 336671),
    )
    bill = _bill(900009, 1, 30, "EUR3366.71")
    report = _report(tmp_path, rows, [bill])

    assert report["months"]["by_month"] == {
        "2025-01": _month(1, 1, 0, 0),
        "2025-02": _month(1, 0, 0, 1),
    }
    assert report["lag_days"] == {"1": 1}
    # February's row alone does take it: only January's link keeps it away.
    assert _report(tmp_path, rows[:1], [bill])["matching"]["paired"] == 1


class _Changing(FakePaperless):
    """paperless that changes once it has answered ``after`` bill queries. A read is two."""

    def __init__(
        self,
        first: Iterable[SyntheticDocument],
        later: Iterable[SyntheticDocument],
        *,
        after: int = 2,
    ) -> None:
        super().__init__(first)
        self.later = FakePaperless(later)
        self.after = after
        self.queries: list[tuple[str, ...]] = []

    def bills(self, **query: Any) -> paperless.BillQueryResult:
        self.queries.append(tuple(query["document_types"]))
        if len(self.queries) > self.after:
            return self.later.bills(**query)
        return super().bills(**query)


@pytest.mark.parametrize("malformed_first", [False, True])
def test_every_month_is_matched_on_the_read_the_skips_are_counted_from(
    tmp_path: Path, malformed_first: bool
) -> None:
    """One document's metadata is malformed in one read and not in the next. Whichever
    answer is used, the counts and the matches must come from the same one."""
    # One of the two equal bills that make a January row ambiguous: without it the row pairs.
    broken = tuple(
        dataclasses.replace(document, original_checksum="")
        if document.id == 900007
        else document
        for document in DOCUMENTS
    )
    first, later = (broken, DOCUMENTS) if malformed_first else (DOCUMENTS, broken)
    reader = _Changing(first, later)

    report = _report(tmp_path, reader=reader)

    january = report["months"]["by_month"]["2025-01"]
    skipped = report["documents"]["skipped"]["malformed_metadata"]
    if malformed_first:
        assert (january, skipped) == (_month(9, 7, 0, 2), 1)
    else:
        assert (january, skipped) == (_month(9, 6, 1, 2), 0)
    assert report == _report(tmp_path, documents=first)
    assert reader.queries == [BILL_TYPES, CREDIT_NOTE_TYPES]


def test_a_document_counted_as_skipped_can_still_be_paired(tmp_path: Path) -> None:
    """The counts are of what the read's two queries skipped, not of what the months lack:
    a bill with malformed metadata is retyped to a credit note before the second query,
    which reads it whole."""
    first = [dataclasses.replace(_bill(900001, 1, 5, "EUR4290.17"), original_checksum="")]
    later = [_bill(900001, 1, 5, "EUR4290.17", kind="Gutschrift")]
    rows = [
        _row("BEISPIELMARKT", 1, 7, 429017),
        _row("BEISPIELMARKT", 1, 7, 429017, sign="in"),
    ]

    report = _report(tmp_path, rows, reader=_Changing(first, later, after=1))

    assert report["documents"]["skipped"]["malformed_metadata"] == 1
    assert report["months"]["by_month"] == {"2025-01": _month(2, 1, 0, 1)}


@pytest.mark.parametrize("month", [1, 4])
def test_a_copy_outside_the_months_own_range_does_not_change_its_match(
    tmp_path: Path, month: int
) -> None:
    """Two copies of one invoice differ in their date, so together they conflict and pair
    with nothing. The one read holds both, but each month's own range only one."""
    copies = [
        _bill(900001, 1, 5, "EUR4290.17"),
        _bill(900002, 4, 5, "EUR4290.17", checksum=900001),
    ]
    # The other month's row has no bill. It is there to widen the read to both copies.
    rows = [_row("BEISPIELMARKT", month, 7, 429017), _row("ZOOHANDLUNG", 5 - month, 7, 551123)]

    report = _report(tmp_path, rows, copies)

    assert report["documents"]["duplicates_dropped"] == 1  # both copies were read
    by_month = report["months"]["by_month"]
    assert by_month[f"2025-{month:02d}"] == _month(1, 1, 0, 0)
    assert by_month[f"2025-{5 - month:02d}"] == _month(1, 0, 0, 1)


def test_a_month_without_rows_and_an_empty_corpus(tmp_path: Path) -> None:
    rows = (_row("BEISPIELMARKT", 1, 7, 429017), _row("BEISPIELMARKT", 3, 7, 429017))
    report = _report(tmp_path, rows, [])
    assert report["months"]["by_month"]["2025-02"] == _month(0, 0, 0, 0)
    assert report["residual"]["abstained"] == 0

    empty = _report(tmp_path, (), DOCUMENTS)
    assert empty["matching"]["rows"] == 0
    assert empty["matching"]["rates"] == {"paired": None, "ambiguous": None, "none": None}
    assert empty["months"] == {"first": None, "last": None, "by_month": {}}
    assert empty["documents"]["outside_types"] == 4


def test_no_credit_note_type_is_a_valid_setting(tmp_path: Path) -> None:
    report = _report(tmp_path, credit_note_types=())

    # The one credit note is never asked for, and is now outside the types.
    assert report["matching"]["paired"] == 18
    assert report["matching"]["none"] == 7
    assert report["documents"]["skipped"]["missing_total"] == 2
    assert report["documents"]["outside_types"] == 4 + 2


# --- counts only ------------------------------------------------------------------


def test_the_report_holds_no_personal_data(tmp_path: Path) -> None:
    report = _report(tmp_path)
    # So that an empty report cannot pass.
    assert report["matching"]["paired"] == 19
    text = json.dumps(report).lower()
    norm = _norm(tmp_path)

    values: set[str] = {TOTAL_FIELD, *DOCUMENT_TYPES}
    amounts: set[int] = {row.amount_cents for row in ROWS}
    for row in ROWS:
        values.add(row.raw_memo)
        values.add(norm.normalise(row.raw_memo, row.source_account).token)
        values.update(row.source_account)
        values.update(row.destination_account)
        values.add(row.post_date.isoformat())
    for document in DOCUMENTS:
        values.add(str(document.id))
        values.add(document.created.isoformat())
        if document.correspondent is not None:
            values.add(str(document.correspondent))
        total = paperless.parse_total(document.amounts.get(TOTAL_FIELD))
        if isinstance(total, tuple):
            amounts.add(total[0])
    for cents in amounts:
        values.add(str(cents))
        values.add(f"{cents // 100}.{cents % 100:02d}")

    assert "" not in values
    assert [value for value in sorted(values) if value.lower() in text] == []


# --- the command line -------------------------------------------------------------


def _argv(tmp_path: Path, **changes: str | list[str] | None) -> list[str]:
    """The `linkage` command line; a change replaces a flag's values, None drops it."""
    source = tmp_path / "corpus.json"
    if not source.exists():
        source.write_text(
            contracts.corpus_to_json(contracts.CorpusContract(rows=ROWS)), encoding="utf-8"
        )
    empty = tmp_path / "normaliser"
    empty.mkdir(exist_ok=True)
    flags: dict[str, str | list[str] | None] = {
        "corpus": str(source),
        "out": str(tmp_path / "report.json"),
        "max_distance": str(MAX_DISTANCE),
        "min_margin": str(MIN_MARGIN),
        "normaliser_dir": str(empty),
        "currency": "EUR",
        "before_days": str(BEFORE_DAYS),
        "after_days": str(AFTER_DAYS),
        "paperless_url": URL,
        "bill_type": list(BILL_TYPES),
        "credit_note_type": list(CREDIT_NOTE_TYPES),
        "total_field": TOTAL_FIELD,
    }
    flags.update(changes)
    argv = ["linkage"]
    for name, value in flags.items():
        for one in [value] if isinstance(value, str) else value or []:
            argv += [f"--{name.replace('_', '-')}", one]
    return argv


def _serve(monkeypatch: pytest.MonkeyPatch, reader: object) -> list[tuple[str, ...]]:
    """Stand in for the Secret Service and the live client; returns the calls made."""
    calls: list[tuple[str, ...]] = []

    def lookup(url: str) -> str:
        calls.append(("lookup", url))
        return TOKEN

    def client(url: str, token: str) -> object:
        calls.append(("client", url, token))
        return reader

    monkeypatch.setattr(paperless, "lookup_token", lookup)
    monkeypatch.setattr(paperless, "PaperlessClient", client)
    return calls


def _forbid(monkeypatch: pytest.MonkeyPatch) -> None:
    def called(*args: object) -> NoReturn:
        pytest.fail("the token was looked up, or the client built, for a refused input")

    monkeypatch.setattr(paperless, "lookup_token", called)
    monkeypatch.setattr(paperless, "PaperlessClient", called)


def test_cli_writes_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _serve(monkeypatch, FakePaperless(DOCUMENTS))

    assert trial.main(_argv(tmp_path)) == 0

    written = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert written["report"] == "linkage"
    assert written == _report(tmp_path)
    assert calls == [("lookup", URL), ("client", URL, TOKEN)]
    assert capsys.readouterr() == ("", "")
    # Nothing but the report is left beside it.
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "corpus.json",
        "normaliser",
        "report.json",
    ]


def test_cli_a_failed_write_leaves_the_earlier_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _serve(monkeypatch, FakePaperless(DOCUMENTS))
    out = tmp_path / "report.json"
    earlier = json.dumps({"report": "linkage", "earlier": True, "padding": "x" * 200}) + "\n"
    out.write_text(earlier, encoding="utf-8")
    argv = _argv(tmp_path)  # writes the corpus file, so before the limit
    # A file-size limit far below the report's size makes the write fail part way, as
    # a full disk would. The signal it raises is ignored, so the write returns EFBIG.
    limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (64, limit[1]))
    try:
        code = trial.main(argv)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limit)
        signal.signal(signal.SIGXFSZ, handler)

    assert code == 2
    assert capsys.readouterr().err == "error: cannot write the report: OSError\n"
    assert out.read_text(encoding="utf-8") == earlier
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "corpus.json",
        "normaliser",
        "report.json",
    ]


def test_cli_needs_no_credit_note_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, FakePaperless(DOCUMENTS))

    assert trial.main(_argv(tmp_path, credit_note_type=None)) == 0

    written = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert written == _report(tmp_path, credit_note_types=())


class _Failing(FakePaperless):
    """A reader whose first query fails, as the live client does on its first request."""

    def __init__(self, error: Exception) -> None:
        super().__init__(DOCUMENTS)
        self._error = error

    def bills(self, **query: Any) -> NoReturn:
        raise self._error


def _raiser(error: Exception) -> Any:
    def fail(*args: object) -> NoReturn:
        raise error

    return fail


@pytest.mark.parametrize("where", ["lookup_token", "PaperlessClient", "query"])
def test_cli_unreachable_paperless_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    # `URL` passes the real URL check; the error text holds its path, a query and the
    # token, none of which may be passed on.
    error = paperless.PaperlessUnreachableError(
        f"no answer from {URL}?schluessel=geheimwert for {TOKEN}"
    )
    calls = _serve(monkeypatch, _Failing(error))
    if where != "query":
        monkeypatch.setattr(paperless, where, _raiser(error))

    assert trial.main(_argv(tmp_path)) == 2

    if where == "query":
        assert calls == [("lookup", URL), ("client", URL, TOKEN)]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["corpus.json", "normaliser"]
    out, err = capsys.readouterr()
    assert out == ""
    assert err == "error: paperless is unreachable (PaperlessUnreachableError)\n"
    assert TOKEN not in err
    assert "geheim" not in err


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (paperless.PaperlessRefusedError(403), "paperless refused the request"),
        (paperless.AuditLogDisabledError("off"), "paperless's audit log is disabled"),
        (
            paperless.PaperlessSecretError(f"no token for paperless={URL}"),
            "no token could be read from the Secret Service",
        ),
        (paperless.PaperlessError("shape"), "paperless's answer was not understood"),
    ],
)
def test_cli_names_the_kind_of_a_paperless_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: paperless.PaperlessError,
    message: str,
) -> None:
    _serve(monkeypatch, _Failing(error))

    assert trial.main(_argv(tmp_path)) == 2

    assert not (tmp_path / "report.json").exists()
    assert capsys.readouterr().err == f"error: {message} ({type(error).__name__})\n"


def test_cli_names_the_setting_paperless_refuses_never_its_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _serve(monkeypatch, FakePaperless(DOCUMENTS))

    assert trial.main(_argv(tmp_path, bill_type="Geheimrechnung")) == 2

    assert not (tmp_path / "report.json").exists()
    assert capsys.readouterr().err == (
        "error: the paperless settings were refused"
        " (PaperlessConfigurationError at document_types[0])\n"
    )


def test_cli_a_missing_flag_is_argparses_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid(monkeypatch)

    with pytest.raises(SystemExit) as stopped:
        trial.main(_argv(tmp_path, paperless_url=None))

    assert stopped.value.code == 2
    assert "the following arguments are required: --paperless-url" in capsys.readouterr().err
    assert not (tmp_path / "report.json").exists()


_SETTING = "the bill matching settings were refused (BillMatchError at "
_THRESHOLD = "the kNN index refused the thresholds or a row (KnnError at "
# Located nowhere: the URL is never quoted, nor any part of it.
_URL = "the paperless settings were refused (PaperlessConfigurationError)"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"before_days": "-1"}, f"{_SETTING}before_days)"),
        ({"after_days": "-1"}, f"{_SETTING}after_days)"),
        ({"before_days": "314159x"}, f"{_SETTING}before_days)"),
        ({"credit_note_type": "RECHNUNG"}, f"{_SETTING}credit_note_types[0])"),
        ({"bill_type": ""}, f"{_SETTING}bill_types[0])"),
        ({"total_field": ""}, f"{_SETTING}total_field)"),
        ({"currency": "Geheim"}, f"{_SETTING}currency)"),
        ({"max_distance": "1.5"}, f"{_THRESHOLD}max_distance)"),
        ({"min_margin": "314159x"}, f"{_THRESHOLD}min_margin)"),
        ({"paperless_url": f"{URL}?schluessel=geheimwert"}, _URL),
        ({"paperless_url": "http://nutzer:geheimwort@paperless.invalid/"}, _URL),
        ({"paperless_url": "ftp://paperless.invalid/geheimpfad"}, _URL),
    ],
)
def test_cli_refuses_an_input_before_it_reads_the_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changes: dict[str, str],
    message: str,
) -> None:
    _forbid(monkeypatch)

    assert trial.main(_argv(tmp_path, **changes)) == 2

    assert not (tmp_path / "report.json").exists()
    assert capsys.readouterr().err == f"error: {message}\n"


def test_cli_refuses_a_file_that_is_not_a_corpus_before_it_reads_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _forbid(monkeypatch)
    source = tmp_path / "coa.json"
    source.write_text('{"contract": "coa", "version": 2, "accounts": []}', encoding="utf-8")

    assert trial.main(_argv(tmp_path, corpus=str(source))) == 2

    assert not (tmp_path / "report.json").exists()
    err = capsys.readouterr().err
    assert err.startswith("error: the corpus file is not a valid `corpus` contract")


_UNUSABLE_OUT = (
    "error: cannot write the report there (a directory, or a name or directory that"
    " cannot be used)\n"
)


def _too_long(directory: Path) -> str:
    """A file name one byte longer than the file system allows."""
    return "x" * (os.pathconf(directory, "PC_NAME_MAX") + 1)


@pytest.mark.parametrize(
    "out",
    [
        "fehlt/report.json",  # no such directory
        "verzeichnis",  # a directory
        "corpus.json/report.json",  # a file used as a directory
        "schleife/report.json",  # a symlink loop
        None,  # a name too long for the file system
        pytest.param(
            "gesperrt/report.json",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere"),
        ),  # a directory that does not take a new file
    ],
)
def test_cli_refuses_a_report_path_it_cannot_write_before_it_reads_the_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    out: str | None,
) -> None:
    _forbid(monkeypatch)
    argv = _argv(tmp_path, out=str(tmp_path / (out or _too_long(tmp_path))))
    (tmp_path / "verzeichnis").mkdir()
    (tmp_path / "schleife").symlink_to("schleife")
    (tmp_path / "gesperrt").mkdir(mode=0o500)

    try:
        code = trial.main(argv)
    finally:
        (tmp_path / "gesperrt").chmod(0o700)

    assert code == 2
    assert capsys.readouterr().err == _UNUSABLE_OUT
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "corpus.json",
        "gesperrt",
        "normaliser",
        "schleife",
        "verzeichnis",
    ]
    assert list((tmp_path / "verzeichnis").iterdir()) == []
    assert list((tmp_path / "gesperrt").iterdir()) == []


def test_cli_refuses_to_replace_another_users_report_in_a_sticky_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # In a sticky directory such as /tmp, only the owner of a file or of the directory
    # may replace the file. A test cannot make a file another user owns, so the run is
    # given an effective user who owns neither; the kernel would refuse that user.
    _forbid(monkeypatch)
    shared = tmp_path / "geteilt"
    shared.mkdir()
    shared.chmod(0o1777)
    out = shared / "report.json"
    out.write_text("{}\n", encoding="utf-8")
    argv = _argv(tmp_path, out=str(out))
    someone = max(out.stat().st_uid, shared.stat().st_uid) + 1
    monkeypatch.setattr(os, "geteuid", lambda: someone)

    assert trial.main(argv) == 2

    assert capsys.readouterr().err == _UNUSABLE_OUT
    assert out.read_text(encoding="utf-8") == "{}\n"
    assert sorted(path.name for path in shared.iterdir()) == ["report.json"]
