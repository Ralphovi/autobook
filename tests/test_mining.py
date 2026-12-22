"""Rule mining in the rolling-origin backtest (ch.5 5.2, proposals 0004 and 0005).

Every memo, merchant, creditor ID and account here is invented. The thresholds the
backtest takes are test inputs, not a recommendation.

Only modules that exist without this change are imported at module scope. Every name the
change adds (`autobook.pipeline.mining`, `trial.backtest`'s new options, the `trial`
command of `autobook`) is reached inside a test body, as `tests/test_admission.py` reaches
`autobook.staging`, so with the change reverted each test runs and fails instead of the
file failing to import.
"""

from __future__ import annotations

import datetime
import importlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from autobook import cli, contracts
from autobook.pipeline import classifier, normaliser

GIRO = ("Aktiva", "Girokonto")
ZWEITKONTO = ("Aktiva", "Zweitkonto")  # imported: the source account of some rows
VERRECHNUNG = ("Aktiva", "Verrechnung")  # a clearing account, when configured
DARLEHEN = ("Passiva", "Darlehen")  # a loan no statement is imported for
STROM = ("Ausgaben", "Strom")
MIETE = ("Ausgaben", "Miete")
LEBENSMITTEL = ("Ausgaben", "Lebensmittel")
GEHALT = ("Einnahmen", "Gehalt")
# Sixteen merchants of one partition, each booked to an account of its own.
OTHERS = (
    "ALPHA",
    "BRAVO",
    "CHARLIE",
    "DELTA",
    "ECHO",
    "FOXTROT",
    "GOLF",
    "HOTEL",
    "INDIA",
    "JULIETT",
    "KILO",
    "LIMA",
    "MIKE",
    "NOVEMBER",
    "OSCAR",
    "PAPA",
)
OTHER_ACCOUNTS = tuple(("Ausgaben", f"Sonstiges{word.title()}") for word in OTHERS)

MAX_DISTANCE = 0.5
MIN_MARGIN = 0.5
BAND_LABELS = ["[0,0.5)", "[0.5,0.7)", "[0.7,0.9)", "[0.9,1]"]
CUTOFF = datetime.date(2025, 3, 1)


def mining() -> Any:
    """The mining module, loaded in the test body (see the module docstring)."""
    return importlib.import_module("autobook.pipeline.mining")


def trial() -> Any:
    return importlib.import_module("autobook.pipeline.trial")


def creditor(number: int) -> str:
    """An obviously synthetic SEPA creditor identifier."""
    return f"DE00ZZZ{number:011d}"


def coa() -> contracts.CoaContract:
    roots: dict[tuple[str, ...], contracts.Root] = {
        GIRO: "assets",
        ZWEITKONTO: "assets",
        VERRECHNUNG: "assets",
        DARLEHEN: "liabilities",
        STROM: "expenses",
        MIETE: "expenses",
        LEBENSMITTEL: "expenses",
        GEHALT: "income",
    }
    roots.update(dict.fromkeys(OTHER_ACCOUNTS, "expenses"))
    return contracts.CoaContract(
        accounts=tuple(
            contracts.CoaAccount(path, root, datetime.date(2020, 1, 1), None, ("EUR",))
            for path, root in roots.items()
        )
    )


def row(
    memo: str,
    destination: tuple[str, ...],
    *date: int,
    cents: int = 1000,
    source: tuple[str, ...] = GIRO,
    sign: contracts.Sign = "out",
) -> contracts.CorpusRow:
    return contracts.CorpusRow(
        raw_memo=memo,
        amount_cents=cents,
        sign=sign,
        source_account=source,
        destination_account=destination,
        post_date=datetime.date(*date),
    )


def creditor_rows(
    number: int, destination: tuple[str, ...], *dates: tuple[int, int, int], word: str = "STROM"
) -> list[contracts.CorpusRow]:
    """Rows whose memo carries creditor ``number`` before the purpose text."""
    return [
        row(
            f"{word} ABSCHLAG {n} CRED+{creditor(number)} SVWZ+ RECHNUNG {n}", destination, *day
        )
        for n, day in enumerate(dates, 1)
    ]


JAN_FEB = [
    (2025, 1, 3),
    (2025, 1, 10),
    (2025, 1, 17),
    (2025, 2, 3),
    (2025, 2, 10),
    (2025, 2, 17),
]

# A row of the second, imported account: it makes `ZWEITKONTO` a transfer destination.
IMPORTED = row("GEHALT", GEHALT, 2025, 1, 2, source=ZWEITKONTO, sign="in")


def corpus(*groups: Any) -> contracts.CorpusContract:
    rows: list[contracts.CorpusRow] = []
    for group in groups:
        rows.extend(group if isinstance(group, list | tuple) else [group])
    return contracts.CorpusContract(rows=tuple(rows))


def norm(tmp_path: Path) -> normaliser.Normaliser:
    empty = tmp_path / "normaliser"
    empty.mkdir(exist_ok=True)
    return normaliser.load(empty)


def run(data: contracts.CorpusContract, tmp_path: Path, **options: Any) -> dict[str, Any]:
    report: dict[str, Any] = trial().backtest(
        data,
        norm(tmp_path),
        coa=coa(),
        max_distance=MAX_DISTANCE,
        min_margin=MIN_MARGIN,
        **options,
    )
    return report


def mined(
    data: contracts.CorpusContract,
    tmp_path: Path,
    cutoff: datetime.date = CUTOFF,
    **options: Any,
) -> tuple[Any, ...]:
    library = mining()
    result: tuple[Any, ...] = library.mine(
        library.mining_rows(data, norm(tmp_path)),
        coa=coa(),
        cutoff=cutoff,
        max_distance=MAX_DISTANCE,
        min_margin=MIN_MARGIN,
        **options,
    )
    return result


def counts(entry: dict[str, Any]) -> tuple[int, int, int]:
    return (entry["rows"], entry["accepted"], entry["correct"])


def stratum(block: dict[str, Any], method: str, name: str = "all") -> tuple[int, int, int]:
    return counts(block["methods"][method]["strata"][name])


def transfers_add_up(report: dict[str, Any]) -> None:
    """(9): every test-month transfer row is rule-decided or residual."""
    rule = report["methods"]["rule"]["transfers"]
    assert rule + report["residual"]["transfers"] == report["transfers"]


# --- (1) the report ---------------------------------------------------------------------


def planted_report(tmp_path: Path, **options: Any) -> dict[str, Any]:
    return run(
        corpus(
            # Six rows of creditor 1, three in each of the first two months.
            creditor_rows(1, STROM, *JAN_FEB),
            [row("BRAVO", MIETE, 2025, 1, d) for d in (4, 11, 18)],
            # March: three rows of creditor 1 (one of them booked elsewhere), a seen
            # merchant and two novel ones. Only the creditor's rows are decided by `rule`.
            creditor_rows(1, STROM, (2025, 3, 3), (2025, 3, 10)),
            creditor_rows(1, MIETE, (2025, 3, 17)),
            row("BRAVO", MIETE, 2025, 3, 5),
            row("ZULU KIOSK", LEBENSMITTEL, 2025, 3, 12),
            row("YANKEE BAR", LEBENSMITTEL, 2025, 3, 19),
        ),
        tmp_path,
        **options,
    )


def test_the_report_carries_method_rule_like_knn(tmp_path: Path) -> None:
    report = planted_report(tmp_path)

    assert report["report_version"] == 2
    rule, knn = report["methods"]["rule"], report["methods"]["knn"]
    assert set(rule["strata"]) == set(knn["strata"]) == {"seen", "novel", "all"}
    assert list(rule["bands"]) == list(knn["bands"]) == BAND_LABELS
    assert set(rule["bands"]["[0.9,1]"]) == set(knn["bands"]["[0.9,1]"])
    # February: three creditor rows, none decided yet, since January holds three rows of
    # the creditor. March: six rows, three decided by the creditor's rule, one wrongly.
    assert counts(rule["strata"]["all"]) == (9, 3, 2)
    assert rule["strata"]["all"]["precision"] == pytest.approx(2 / 3)
    assert counts(rule["strata"]["seen"]) == (7, 3, 2)
    assert counts(rule["strata"]["novel"]) == (2, 0, 0)
    # The confidence of a rule is the agreement of its mining rows: six of six.
    bands = {label: counts(band) for label, band in rule["bands"].items() if band["accepted"]}
    assert bands == {"[0.9,1]": (9, 3, 2)}
    assert report["months"]["by_month"]["2025-03"]["rule"] == {
        "rows": 6,
        "accepted": 3,
        "correct": 2,
    }
    assert report["months"]["by_month"]["2025-02"]["rule"] == {
        "rows": 3,
        "accepted": 0,
        "correct": 0,
    }
    assert report["transfers"] == 0
    transfers_add_up(report)


def test_the_residual_counts_only_the_rows_rule_did_not_decide(tmp_path: Path) -> None:
    report = planted_report(tmp_path)
    residual = report["residual"]

    # All 9 tested rows less the 3 that `rule` decided.
    assert residual["rows"] == 6
    assert residual["flagged"] == 0
    assert residual["transfers"] == 0
    for method in ("knn", "token_bayes"):
        assert stratum(report, method)[0] == 9
        assert stratum(residual, method)[0] == 6
        assert list(residual["methods"][method]["bands"]) == BAND_LABELS
        month = report["months"]["by_month"]["2025-03"]
        assert month[method]["rows"] == 6
        assert month["residual"][method]["rows"] == 3
    # The residual of March is BRAVO (decided right by kNN), and the two novel merchants.
    assert counts(report["months"]["by_month"]["2025-03"]["residual"]["knn"]) == (3, 1, 1)
    assert report["months"]["by_month"]["2025-02"]["residual"]["knn"]["rows"] == 3

    # `flagged` counts the residual rows whose token carries a flag: BRAVO in March.
    flagged = planted_report(tmp_path, ambiguity_flags=["BRAVO"])
    assert flagged["residual"]["flagged"] == 1
    assert flagged["residual"]["rows"] == 6


# --- (2) no row's future votes for it ---------------------------------------------------


def test_a_group_that_reaches_six_only_with_the_origin_month_decides_nothing(
    tmp_path: Path,
) -> None:
    data = corpus(
        creditor_rows(2, STROM, (2025, 1, 3), (2025, 1, 10), (2025, 1, 17), (2025, 1, 20)),
        creditor_rows(2, STROM, (2025, 1, 24)),
        # February: with its own two rows the group has seven; the history has five.
        creditor_rows(2, STROM, (2025, 2, 3), (2025, 2, 10)),
    )
    report = run(data, tmp_path)

    assert report["months"]["by_month"]["2025-02"]["rule"] == {
        "rows": 2,
        "accepted": 0,
        "correct": 0,
    }
    assert stratum(report, "rule") == (2, 0, 0)

    # In March the history holds seven rows: the same rule now decides.
    later = corpus(data.rows, creditor_rows(2, STROM, (2025, 3, 5)))
    march = run(later, tmp_path)["months"]["by_month"]["2025-03"]["rule"]
    assert march == {"rows": 1, "accepted": 1, "correct": 1}


def test_rows_dated_after_the_origin_change_nothing_before_it(tmp_path: Path) -> None:
    base = corpus(creditor_rows(3, STROM, *JAN_FEB[:5]), creditor_rows(3, STROM, (2025, 2, 20)))
    future = creditor_rows(3, MIETE, *[(2025, 3, d) for d in range(1, 9)])
    before = run(base, tmp_path)
    after = run(corpus(base.rows, future), tmp_path)

    assert (
        after["months"]["by_month"]["2025-02"]["rule"]
        == before["months"]["by_month"]["2025-02"]["rule"]
    )
    assert after["months"]["by_month"]["2025-02"]["rule"]["accepted"] == 0


# --- (3) held-out scoring and the thresholds --------------------------------------------


def test_a_candidate_with_no_held_out_rows_is_unproven_and_has_no_precision(
    tmp_path: Path,
) -> None:
    (candidate,) = mined(corpus(creditor_rows(4, STROM, *JAN_FEB)), tmp_path)

    assert candidate.key == creditor(4)
    assert candidate.tier == 1
    assert candidate.destination == STROM
    assert candidate.rows == 6
    assert candidate.agreement == pytest.approx(1.0)
    assert candidate.unproven
    assert candidate.held_out_coverage == 0
    assert candidate.held_out_precision is None
    assert candidate.held_out_disagreeing == ()


def test_held_out_rows_score_a_candidate_and_a_group_wholly_after_the_cutoff_has_none(
    tmp_path: Path,
) -> None:
    candidates = mined(
        corpus(
            creditor_rows(5, STROM, *JAN_FEB),
            # Held out: one right, one wrong, and a row of another creditor, not decided.
            creditor_rows(5, STROM, (2025, 3, 4)),
            creditor_rows(5, MIETE, (2025, 3, 11)),
            creditor_rows(6, STROM, (2025, 3, 12)),
            # Seven rows, all on or after the cutoff: nothing was mined from them.
            creditor_rows(7, STROM, *[(2025, m, 5) for m in (3, 3, 4, 4, 5, 5, 6)]),
            # Five rows before it: too few, and the held-out row does not make a sixth.
            creditor_rows(8, STROM, *JAN_FEB[:5]),
            creditor_rows(8, STROM, (2025, 3, 6)),
        ),
        tmp_path,
    )

    assert [candidate.key for candidate in candidates] == [creditor(5)]
    (candidate,) = candidates
    assert not candidate.unproven
    assert (candidate.held_out_coverage, candidate.held_out_correct) == (2, 1)
    assert candidate.held_out_precision == pytest.approx(0.5)
    (wrong,) = candidate.held_out_disagreeing
    assert (wrong.destination_account, wrong.post_date) == (MIETE, datetime.date(2025, 3, 11))


def test_mining_sees_no_row_dated_on_or_after_the_cutoff(tmp_path: Path) -> None:
    # Six rows only if the row on the cutoff day itself were counted.
    data = corpus(creditor_rows(9, STROM, *JAN_FEB[:5]), creditor_rows(9, STROM, (2025, 3, 1)))

    assert mined(data, tmp_path, datetime.date(2025, 3, 1)) == ()
    assert len(mined(data, tmp_path, datetime.date(2025, 3, 2))) == 1


def test_a_row_two_agreeing_patterns_decide_counts_for_each_of_them(tmp_path: Path) -> None:
    data = corpus(
        [row("ZETA", LEBENSMITTEL, *day) for day in JAN_FEB],
        [row("ZETA MARKT", LEBENSMITTEL, *day) for day in JAN_FEB],
        # Held out: `^ZETA(?!\w)` and `^ZETA MARKT(?!\w)` both match the first row and
        # agree, so it counts once for each; only `^ZETA(?!\w)` matches the second.
        row("ZETA MARKT", LEBENSMITTEL, 2025, 3, 4),
        row("ZETA", MIETE, 2025, 3, 5),
    )
    found = {candidate.key: candidate for candidate in mined(data, tmp_path)}

    short, long = found["^ZETA(?!\\w)"], found["^ZETA\\ MARKT(?!\\w)"]
    assert (short.tier, long.tier) == (4, 4)
    assert (short.rows, long.rows) == (12, 6)
    assert (short.held_out_coverage, short.held_out_correct) == (2, 1)
    assert (long.held_out_coverage, long.held_out_correct) == (1, 1)
    assert long.held_out_precision == pytest.approx(1.0)
    assert short.held_out_precision == pytest.approx(0.5)


def tier1_creditor(destination: tuple[str, ...], *day: int) -> contracts.CorpusRow:
    return row(f"A CRED+{creditor(10)} SVWZ+ X", destination, *day)


def test_a_candidate_needs_its_newest_rows_to_agree_whatever_its_agreement(
    tmp_path: Path,
) -> None:
    library = mining()
    cutoff = datetime.date(2025, 2, 1)
    # 60 agreeing rows dated within 30 days of the newest row (2025-01-02 to 2025-01-31).
    agreeing = [tier1_creditor(STROM, 2025, 1, 2 + n % 29) for n in range(60)]
    newest_disagrees = tier1_creditor(MIETE, 2025, 1, 31)
    oldest_disagrees = tier1_creditor(MIETE, 2025, 1, 1)

    # The recency-weighted agreement is still over 0.98 with the newest row disagreeing,
    # weighed as the miner weighs a row (the kNN half-life, ages to the cutoff).
    def weight(*day: int) -> float:
        age = (cutoff - datetime.date(*day)).days
        return float(0.5 ** (age / classifier.HALF_LIFE_DAYS))

    agree = sum(weight(2025, 1, 2 + n % 29) for n in range(60))
    assert agree / (agree + weight(2025, 1, 31)) >= library.MIN_AGREEMENT

    assert mined(corpus(agreeing, newest_disagrees), tmp_path, cutoff) == ()
    # Two rows share the newest date and one of them disagrees.
    twins = [tier1_creditor(STROM, 2025, 1, 31), tier1_creditor(MIETE, 2025, 1, 31)]
    assert mined(corpus(agreeing, twins), tmp_path, cutoff) == ()
    # The control: the same rows with the odd one oldest are a candidate.
    (found,) = mined(corpus(oldest_disagrees, agreeing), tmp_path, cutoff)
    assert library.MIN_AGREEMENT <= found.agreement < 1.0
    assert (library.MIN_ROWS, library.MIN_AGREEMENT) == (6, 0.98)
    # Five rows, however unanimous; six are a candidate.
    assert mined(corpus(creditor_rows(11, STROM, *JAN_FEB[:5])), tmp_path) == ()
    assert len(mined(corpus(creditor_rows(11, STROM, *JAN_FEB)), tmp_path)) == 1


def test_the_default_cutoff_is_twelve_months_before_the_newest_row(tmp_path: Path) -> None:
    library = mining()

    def cutoff(*date: int) -> datetime.date:
        rows = library.mining_rows(
            corpus(row("ALPHA", STROM, 2023, 1, 1), row("ALPHA", STROM, *date)), norm(tmp_path)
        )
        found: datetime.date = library.default_cutoff(rows)
        return found

    assert cutoff(2024, 3, 31) == datetime.date(2023, 3, 31)
    # The same day of the month, clamped to the month's last day.
    assert cutoff(2024, 2, 29) == datetime.date(2023, 2, 28)
    with pytest.raises(library.MiningError):
        library.default_cutoff(())


# --- (4) never mined, never credited ----------------------------------------------------


def tier1(destination: tuple[str, ...], word: str = "STROM") -> contracts.CorpusContract:
    return corpus(creditor_rows(12, destination, *JAN_FEB, word=word), IMPORTED)


def tier4(destination: tuple[str, ...], word: str = "ZETA") -> contracts.CorpusContract:
    return corpus(
        [row(f"{word} MARKT {n}", destination, *day) for n, day in enumerate(JAN_FEB)],
        IMPORTED,
    )


@pytest.mark.parametrize("build", [tier1, tier4], ids=["creditor", "pattern"])
def test_no_ordinary_candidate_for_a_flag_a_transfer_or_a_clearing_account(
    build: Any, tmp_path: Path
) -> None:
    # The control: the same rows book to an ordinary account and are mined.
    (control,) = mined(build(STROM, word="ZETA"), tmp_path)
    assert control.destination == STROM

    # An ambiguity flag on the token.
    flagged = build(STROM, word="ZETA")
    assert mined(flagged, tmp_path, ambiguity_flags=["ZETA"]) == ()
    # `^FLAG(?!\w)`: a longer word that merely starts with it carries no flag.
    assert len(mined(flagged, tmp_path, ambiguity_flags=["ZET"])) == 1

    # A transfer: the destination is an imported account.
    assert mined(build(ZWEITKONTO), tmp_path) == ()
    # A configured clearing account.
    assert len(mined(build(VERRECHNUNG), tmp_path)) == 1
    assert mined(build(VERRECHNUNG), tmp_path, clearing_accounts=[VERRECHNUNG]) == ()


def test_a_loan_no_statement_is_imported_for_is_mined_like_any_account(tmp_path: Path) -> None:
    (candidate,) = mined(tier1(DARLEHEN), tmp_path)

    assert (candidate.tier, candidate.key, candidate.destination) == (1, creditor(12), DARLEHEN)
    # Once the loan's statements are imported, its rows are transfers, never mined.
    imported_loan = corpus(
        tier1(DARLEHEN).rows, row("ZINS", GEHALT, 2025, 1, 2, source=DARLEHEN)
    )
    assert mined(imported_loan, tmp_path) == ()


def test_the_exclusions_know_transfers_clearing_accounts_and_flags() -> None:
    library = mining()
    exclusions = library.Exclusions(coa(), [VERRECHNUNG], ["ZETA"], [GIRO, ZWEITKONTO])

    assert exclusions.is_transfer(ZWEITKONTO)
    assert not exclusions.is_transfer(DARLEHEN)
    assert not exclusions.is_transfer(STROM)
    assert exclusions.is_clearing(VERRECHNUNG)
    assert not exclusions.is_clearing(ZWEITKONTO)
    assert exclusions.carries_flag("ZETA MARKT")
    assert exclusions.carries_flag("ZETA")
    assert exclusions.carries_flag("ZETA.")
    assert not exclusions.carries_flag("ZETAMARKT")
    assert not exclusions.carries_flag("MARKT ZETA")


def near_corpus(destination: tuple[str, ...]) -> contracts.CorpusContract:
    """Three history rows, a seen row and a novel, near one: all accepted by both gates."""
    return corpus(
        [row("ALPHA MARKT", destination, 2025, 1, d) for d in (3, 10, 17)],
        row("ALPHA MARKT", destination, 2025, 2, 5),  # seen
        row("ALPHA MARKTS", destination, 2025, 2, 12),  # novel, near
    )


def assert_abstained_everywhere(report: dict[str, Any]) -> None:
    for method in ("knn", "token_bayes"):
        assert stratum(report, method) == (2, 0, 0), method
        assert stratum(report["residual"], method) == (2, 0, 0), method
        assert report["months"]["by_month"]["2025-02"][method] == {
            "rows": 2,
            "accepted": 0,
            "correct": 0,
        }
    assert {entry["accepted"] for entry in report["novel_sweep"]} == {0}
    # The rows are still the residual's: work for the human.
    assert report["residual"]["rows"] == 2


def test_a_prediction_of_a_clearing_account_counts_as_an_abstention(tmp_path: Path) -> None:
    plain = run(near_corpus(VERRECHNUNG), tmp_path)
    for method in ("knn", "token_bayes"):
        assert stratum(plain, method) == (2, 2, 2)
        assert stratum(plain["residual"], method) == (2, 2, 2)
    assert max(entry["accepted"] for entry in plain["novel_sweep"]) == 1

    report = run(near_corpus(VERRECHNUNG), tmp_path, clearing_accounts=[VERRECHNUNG])

    assert_abstained_everywhere(report)
    # The leave-one-out upper bound is a ceiling, and is not changed.
    assert report["upper_bound"] == plain["upper_bound"]


def test_a_prediction_for_a_flagged_token_counts_as_an_abstention(tmp_path: Path) -> None:
    plain = run(near_corpus(LEBENSMITTEL), tmp_path)
    for method in ("knn", "token_bayes"):
        assert stratum(plain, method) == (2, 2, 2)
    assert max(entry["accepted"] for entry in plain["novel_sweep"]) == 1
    assert plain["residual"]["flagged"] == 0

    report = run(near_corpus(LEBENSMITTEL), tmp_path, ambiguity_flags=["ALPHA"])

    assert_abstained_everywhere(report)
    assert report["residual"]["flagged"] == 2
    assert report["upper_bound"] == plain["upper_bound"]


def test_a_creditor_rule_decides_a_flagged_row_and_leaves_the_residual(tmp_path: Path) -> None:
    # Proposal 0005 section 6: tier 1 comes before the ambiguity flag of tier 3. The
    # March row's token carries the flag; the rows the rule was mined from do not.
    data = corpus(
        creditor_rows(23, STROM, *JAN_FEB),
        creditor_rows(23, STROM, (2025, 3, 5), word="ZETA"),
    )
    report = run(data, tmp_path, ambiguity_flags=["ZETA"])

    assert report["months"]["by_month"]["2025-03"]["rule"] == {
        "rows": 1,
        "accepted": 1,
        "correct": 1,
    }
    assert report["months"]["by_month"]["2025-03"]["residual"]["knn"]["rows"] == 0
    assert report["residual"]["flagged"] == 0


# --- (6) tier 4 in a partition shared with other merchants ------------------------------


def mixed_partition(zeta_rows: int) -> contracts.CorpusContract:
    days = [(2025, 1, d) for d in range(2, 29)] + [(2025, 2, d) for d in range(2, 27)]
    return corpus(
        [row("ZETA MARKT", LEBENSMITTEL, *days[n]) for n in range(zeta_rows)],
        [
            row(word, account, *days[10 + n])
            for n, (word, account) in enumerate(zip(OTHERS, OTHER_ACCOUNTS, strict=True))
        ],
    )


def test_tier4_keeps_the_six_row_minimum_among_other_merchants(tmp_path: Path) -> None:
    # 22 rows: every query in the partition has 15 voters or more, 16 of them other
    # merchants with 16 other destinations. They take part in the gates, but cannot veto.
    (candidate,) = mined(mixed_partition(6), tmp_path)

    assert (candidate.tier, candidate.destination, candidate.rows) == (4, LEBENSMITTEL, 6)
    assert re.compile(candidate.key).match("ZETA MARKT") is not None
    # Five rows of the merchant are too few, as for any group.
    assert mined(mixed_partition(5), tmp_path) == ()


def test_tier4_mines_nothing_when_a_seed_fails_the_knn_gates(tmp_path: Path) -> None:
    # Two merchants one letter apart, booked differently. Each has enough rows of its own,
    # which agree, so only the gates keep the pair from being mined.
    markt = [row("ZETA MARKT", LEBENSMITTEL, 2025, 1, day) for day in range(2, 8)]
    markts = [row("ZETA MARKTS", MIETE, 2025, 1, day) for day in range(10, 20)]

    assert mined(corpus(markt, markts), tmp_path) == ()
    # The control: each alone is mined.
    assert [c.rows for c in mined(corpus(markt), tmp_path)] == [6]
    assert [c.rows for c in mined(corpus(markts), tmp_path)] == [10]


def test_tier4_takes_no_seed_whose_own_rows_disagree(tmp_path: Path) -> None:
    # One booking of four years ago disagrees. It weighs too little to fail the group's
    # agreement or the kNN gates, so only the seed's own rows refuse the token.
    old = row("ZETA", MIETE, 2021, 1, 15)
    recent = [row("ZETA", LEBENSMITTEL, 2025, 1, day) for day in range(2, 14)]

    assert mined(corpus(old, recent), tmp_path) == ()
    assert [c.rows for c in mined(corpus(recent), tmp_path)] == [12]


def test_tier4_needs_six_rows_of_the_token_that_seeds_the_pattern(tmp_path: Path) -> None:
    # Six rows match `ZETA`, but only one of them is `ZETA`: not enough to book whatever
    # else starts with that word.
    one = row("ZETA", LEBENSMITTEL, 2025, 1, 2)
    longer = [row("ZETA MARKT", LEBENSMITTEL, 2025, 1, day) for day in range(3, 6)]
    longer += [row("ZETA BACKEREI", LEBENSMITTEL, 2025, 1, day) for day in range(6, 8)]

    assert mined(corpus(one, longer), tmp_path) == ()

    own = [row("ZETA", LEBENSMITTEL, 2025, 1, day) for day in range(10, 15)]
    # Five rows of its own are one too few, though the pattern's group has six.
    assert mined(corpus(own, longer[0]), tmp_path) == ()

    (candidate,) = mined(corpus(one, own, longer), tmp_path)

    # Six rows of its own seed it; `rows` counts the whole pattern group.
    assert (candidate.tier, candidate.destination, candidate.rows) == (4, LEBENSMITTEL, 11)
    assert re.compile(candidate.key).match("ZETA APOTHEKE") is not None
    assert re.compile(candidate.key).match("ZETAX") is None


# --- (7) the pattern's anchor -----------------------------------------------------------


@pytest.mark.parametrize("token", ["MUSTER GMBH.", "SHOP*"])
def test_a_pattern_matches_a_token_that_ends_in_punctuation(token: str, tmp_path: Path) -> None:
    library = mining()
    data = corpus([row(token, LEBENSMITTEL, *day) for day in JAN_FEB])
    rows = library.mining_rows(data, norm(tmp_path))
    assert {item.row.token for item in rows} == {token}

    (candidate,) = mined(data, tmp_path)

    assert (candidate.tier, candidate.rows) == (4, 6)
    for item in rows:
        assert re.compile(candidate.key).match(item.row.token) is not None


def test_a_pattern_stops_at_the_end_of_a_word(tmp_path: Path) -> None:
    data = corpus(
        [row("ZETA", LEBENSMITTEL, *day) for day in JAN_FEB],
        # Held out, both booked elsewhere, so which ones it decides shows in its errors.
        row("ZETAX", MIETE, 2025, 3, 4),
        row("ZETA MARKT", MIETE, 2025, 3, 5),
    )
    (candidate,) = mined(data, tmp_path)

    assert candidate.held_out_coverage == 1
    # The ZETA MARKT row of 5 March, not the ZETAX row of the 4th.
    (decided,) = candidate.held_out_disagreeing
    assert decided.post_date == datetime.date(2025, 3, 5)


# --- (8) the creditor ID ----------------------------------------------------------------


def test_the_creditor_id_is_trusted_only_where_the_bank_put_it(tmp_path: Path) -> None:
    library = mining()
    cid = creditor(21)
    memos = {
        "plain": (f"EREF+X CRED+{cid} SVWZ+ ALPHA", cid, None),
        "lower case": (f"cred+{cid.lower()} svwz+ alpha", cid, None),
        "glued tags": (f"EREF+NOTPROVIDEDCRED+{cid}SVWZ+ALPHA", cid, None),
        "tag split by a break": (f"C\nRED+{cid} SVWZ+ ALPHA", cid, None),
        "break before the plus": (f"CRE\r\nD\n+{cid} SVWZ+ ALPHA", cid, None),
        "value split by breaks and spaces": (
            f"CRED+{cid[:7]}\n{cid[7:12]} {cid[12:]}",
            cid,
            None,
        ),
        "only in the purpose text": (f"SVWZ+ ALPHA CRED+{cid}", None, "after_purpose"),
        "after the ultimate creditor": (f"ABWE+ ALPHA CRED+{cid}", None, "after_purpose"),
        "after a split purpose tag": (f"SV\nWZ+ ALPHA CRED+{cid}", None, "after_purpose"),
        "one real, one in the purpose text": (
            f"CRED+{cid} SVWZ+ ALPHA CRED+{creditor(99)}",
            None,
            "multiple",
        ),
        "two before the purpose text": (f"CRED+{cid} CRED+{cid} SVWZ+ ALPHA", None, "multiple"),
        "no tag": (f"ALPHA {cid}", None, None),
        "no value": ("CRED+ SVWZ+ ALPHA", None, "malformed"),
        "not an identifier": ("CRED+12345 SVWZ+ ALPHA", None, "malformed"),
        "too long": (f"CRED+{cid}{'A' * 40} SVWZ+ ALPHA", None, "malformed"),
    }
    data = corpus([row(memo, STROM, 2025, 1, 5) for memo, _, _ in memos.values()])

    found = {
        name: item.creditor_id
        for name, item in zip(memos, library.mining_rows(data, norm(tmp_path)), strict=True)
    }
    assert found == {name: expected for name, (_, expected, _) in memos.items()}
    reasons = {name: library.creditor_id_refusal(memo) for name, (memo, _, _) in memos.items()}
    assert reasons == {name: reason for name, (_, _, reason) in memos.items()}


@pytest.mark.parametrize(
    "memo",
    [
        f"EREF+CRED+{creditor(1)} SVWZ+ GUTSCHRIFT",
        f"UEBERWEISUNG CRED+{creditor(1)}",
    ],
)
def test_a_creditor_id_the_bank_did_not_write_is_still_read(memo: str) -> None:
    # A known limit of the trust rule, pinned so that a change to it is deliberate: where
    # the bank wrote no `CRED+`, the value of `EREF+` or untagged text can supply one.
    assert mining().read_creditor_id(memo) == creditor(1)
    assert mining().creditor_id_refusal(memo) is None


@pytest.mark.parametrize(
    "memo",
    [
        # Upper-cased, each value would be a German identifier of 18 characters.
        "CRED+DE00Zß00000000001 SVWZ+ X",
        "CRED+DE00Z\u017f000000000001 SVWZ+ X",  # long s
        "CRED+DE00Z\u0131000000000001",  # dotless i
        # The next tag begins inside the `SS` that `ß` becomes.
        "CRED+DE00ZZZ0000000000ßVWZ+ X",
        # Non-ASCII text in front moves the positions.
        "STRAßE CRED+DE00Z\u017f000000000001 SVWZ+ X",
    ],
)
def test_a_creditor_id_with_a_non_ascii_character_is_malformed(
    memo: str, tmp_path: Path
) -> None:
    assert mining().read_creditor_id(memo) is None
    assert mining().creditor_id_refusal(memo) == "malformed"

    data = corpus(row("ALPHA", STROM, 2025, 1, 3), row(memo, STROM, 2025, 2, 3))
    report = run(data, tmp_path)

    assert report["creditor_id_refused"] == {
        "multiple": 0,
        "after_purpose": 0,
        "malformed": 1,
    }


@pytest.mark.parametrize(
    "memo",
    [
        f"STRAßE CRED+{creditor(1)} SVWZ+ CAFÉ",
        # Two ligatures, and a long s that makes the `SVWZ+` tag.
        f"\ufb06\ufb06 CRED+{creditor(1)}\u017fVWZ+ CAFÉ",
        f"straße cred+{creditor(1).lower()} svwz+ café",
    ],
)
def test_non_ascii_text_outside_the_creditor_id_changes_nothing(memo: str) -> None:
    assert mining().read_creditor_id(memo) == creditor(1)
    assert mining().creditor_id_refusal(memo) is None


@pytest.mark.parametrize(
    "value",
    [
        f"{creditor(1)} RECHNUNG 4711",
        f"{creditor(1)} MAX MUSTERMANN",
        f"{creditor(1)} 4711",
        creditor(1)[:-1],
    ],
)
def test_a_german_creditor_id_that_is_not_18_characters_is_malformed(value: str) -> None:
    for memo in (f"CRED+{value}", f"CRED+{value} SVWZ+ X"):
        assert mining().read_creditor_id(memo) is None
        assert mining().creditor_id_refusal(memo) == "malformed"
    assert not mining().is_creditor_id(value.replace(" ", ""))


def test_an_18_character_german_creditor_id_may_be_split_by_layout() -> None:
    cid = creditor(1)
    assert len(cid) == 18
    memo = f"CRED+ {cid[:2]} {cid[2:9]}\r\n{cid[9:]} \nSVWZ+ X"

    assert mining().read_creditor_id(memo) == cid
    assert mining().is_creditor_id(cid)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("AT00ZZZ0000000001", "AT00ZZZ0000000001"),
        ("NL00ZZZ000000000001", "NL00ZZZ000000000001"),
        # A known limit: untagged text after another country's identifier is glued to it.
        ("AT00ZZZ00000000001 RECHNUNG 4711", "AT00ZZZ00000000001RECHNUNG4711"),
    ],
)
def test_only_a_german_creditor_id_has_its_length_checked(value: str, expected: str) -> None:
    assert len(expected) != 18

    assert mining().read_creditor_id(f"CRED+{value} SVWZ+ X") == expected
    assert mining().creditor_id_refusal(f"CRED+{value} SVWZ+ X") is None
    assert mining().is_creditor_id(expected)


def test_a_german_creditor_id_too_short_takes_the_text_that_completes_it() -> None:
    # The other known limit: 17 characters and one of untagged text make 18.
    assert mining().read_creditor_id("CRED+DE00ZZZ0000000001 X") == "DE00ZZZ0000000001X"


def test_a_creditor_id_in_the_purpose_text_mines_no_creditor_rule(tmp_path: Path) -> None:
    # Six agreeing rows whose only `CRED+` is the counterparty's: they go to tier 4.
    data = corpus(
        [row(f"STROM SVWZ+ RECHNUNG CRED+{creditor(24)}", STROM, *day) for day in JAN_FEB]
    )
    candidates = mined(data, tmp_path)

    assert [candidate.tier for candidate in candidates] == [4]
    # The control: the same rows with the tag before the purpose text.
    data = corpus(
        [row(f"STROM CRED+{creditor(24)} SVWZ+ RECHNUNG", STROM, *day) for day in JAN_FEB]
    )
    assert [(c.tier, c.key) for c in mined(data, tmp_path)] == [(1, creditor(24))]


def test_a_row_is_mined_by_its_creditor_id_not_by_its_token(tmp_path: Path) -> None:
    # Different merchants' words, one creditor: a tier-1 group. No two tokens agree.
    words = ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT"]
    data = corpus(
        [
            row(f"{word} CRED+{creditor(22)} SVWZ+ {word}", STROM, *day)
            for word, day in zip(words, JAN_FEB, strict=True)
        ]
    )
    (candidate,) = mined(data, tmp_path)
    assert (candidate.tier, candidate.key) == (1, creditor(22))


@pytest.mark.parametrize(
    ("memo", "reason"),
    [
        (f"CRED+{creditor(25)} SVWZ+ X CRED+{creditor(26)}", "multiple"),
        (f"SVWZ+ X CRED+{creditor(25)}", "after_purpose"),
        ("CRED+NOTANID SVWZ+ X", "malformed"),
        (f"CRED+{creditor(25)} SVWZ+ X", None),
        ("SVWZ+ X", None),
    ],
)
def test_the_report_counts_each_refused_creditor_id_by_reason(
    memo: str, reason: str | None, tmp_path: Path
) -> None:
    data = corpus(row("ALPHA", STROM, 2025, 1, 3), row(memo, STROM, 2025, 2, 3))
    report = run(data, tmp_path)

    expected = dict.fromkeys(("multiple", "after_purpose", "malformed"), 0)
    if reason is not None:
        expected[reason] = 1
    assert report["creditor_id_refused"] == expected


def test_candidates_and_mining_rows_keep_personal_data_out_of_their_repr(
    tmp_path: Path,
) -> None:
    library = mining()
    both = corpus(tier1(STROM).rows, tier4(LEBENSMITTEL, word="OMEGA").rows)
    candidates = mined(both, tmp_path)
    assert {candidate.tier for candidate in candidates} == {1, 4}

    secrets = [creditor(12), "omega", "markt", "abschlag", "rechnung"]
    secrets += [part for account in (GIRO, STROM, LEBENSMITTEL) for part in account]
    for candidate in candidates:
        text = repr(candidate).lower()
        for secret in secrets:
            assert secret.lower() not in text, secret
    for item in library.mining_rows(both, norm(tmp_path)):
        text = repr(item).lower()
        for secret in secrets:
            assert secret.lower() not in text, secret


# --- (9) transfers ----------------------------------------------------------------------


def test_a_transfer_a_rule_decides_is_counted_and_scored_as_an_error(tmp_path: Path) -> None:
    data = corpus(
        creditor_rows(27, STROM, *JAN_FEB),
        IMPORTED,
        # March: the creditor's row booked to the imported account, and one left over.
        creditor_rows(27, ZWEITKONTO, (2025, 3, 4)),
        row("UMBUCHUNG", ZWEITKONTO, 2025, 3, 5),
        row("ALPHA", STROM, 2025, 3, 6),
    )
    report = run(data, tmp_path)

    rule = report["methods"]["rule"]
    assert rule["transfers"] == 1
    assert report["months"]["by_month"]["2025-03"]["rule"] == {
        "rows": 3,
        "accepted": 1,
        "correct": 0,
    }
    assert report["residual"]["transfers"] == 1
    assert report["transfers"] == 2
    transfers_add_up(report)
    # Every other report holds the same invariant.
    for other in (planted_report(tmp_path), run(tier1(ZWEITKONTO), tmp_path)):
        transfers_add_up(other)


# --- (5) and (9) the command ------------------------------------------------------------


def files(tmp_path: Path, data: contracts.CorpusContract) -> dict[str, Path]:
    (tmp_path / "normaliser").mkdir(exist_ok=True)
    names = {
        "corpus": (tmp_path / "corpus.json", contracts.corpus_to_json(data)),
        "coa": (tmp_path / "coa.json", contracts.coa_to_json(coa())),
    }
    for path, text in names.values():
        path.write_text(text, encoding="utf-8")
    return {
        "corpus": names["corpus"][0],
        "coa": names["coa"][0],
        "normaliser": tmp_path / "normaliser",
        "out": tmp_path / "report.json",
    }


def argv(paths: dict[str, Path], *extra: str, distance: str = "0.5") -> list[str]:
    return [
        "trial",
        "backtest",
        "--corpus",
        str(paths["corpus"]),
        "--coa",
        str(paths["coa"]),
        "--out",
        str(paths["out"]),
        "--max-distance",
        distance,
        "--min-margin",
        "0.5",
        "--normaliser-dir",
        str(paths["normaliser"]),
        *extra,
    ]


def autobook(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    """``autobook ARGUMENTS``: the exit code (an argparse refusal is 2) and standard error."""
    capsys.readouterr()
    try:
        code = cli.main(arguments)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, capsys.readouterr().err


def test_autobook_trial_backtest_writes_a_report_without_identifying_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = corpus(
        [
            row(f"STROM CRED+{creditor(31)} SVWZ+ NR {n}", STROM, *day, cents=987654)
            for n, day in enumerate(JAN_FEB)
        ],
        [
            row(f"ZETA MARKT {n}", LEBENSMITTEL, *day, cents=987654)
            for n, day in enumerate(JAN_FEB)
        ],
        row("ZETA MARKT", LEBENSMITTEL, 2025, 3, 4, cents=987654),
        creditor_rows(31, STROM, (2025, 3, 6)),
    )
    paths = files(tmp_path, data)

    code, err = autobook(argv(paths, "--json", "--ambiguity-flag", "OMEGA"), capsys)

    assert (code, err) == (0, "")
    text = paths["out"].read_text(encoding="utf-8")
    report = json.loads(text)
    assert report["report"] == "backtest"
    assert report["report_version"] == 2
    assert report["months"]["by_month"]["2025-03"]["rule"]["accepted"] == 2
    lowered = text.lower()
    for private in (
        "strom",
        "zeta",
        "markt",
        "omega",
        "abschlag",
        "rechnung",
        creditor(31),
        "aktiva",
        "girokonto",
        "ausgaben",
        "lebensmittel",
        "987654",
        "9876.54",
    ):
        assert private.lower() not in lowered, private
    # Only month labels carry a date: no day.
    assert re.search(r"\d{4}-\d{2}-\d{2}", text) is None
    # `python -m autobook.pipeline.trial backtest` takes the same options, same report.
    other = tmp_path / "other.json"
    again = argv(paths, "--ambiguity-flag", "OMEGA")[1:]
    again[again.index("--out") + 1] = str(other)
    assert trial().main(again) == 0
    assert json.loads(other.read_text(encoding="utf-8")) == report


def test_autobook_trial_backtest_refuses_a_setting_by_field_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = files(tmp_path, corpus(creditor_rows(32, STROM, *JAN_FEB)))
    cases = [
        # Not an account of the coa.
        (
            argv(paths, "--clearing-account", "Aktiva:Nirgendwo"),
            "clearing_accounts[0]",
            "nirgend",
        ),
        (
            argv(
                paths, "--clearing-account", "Aktiva:Verrechnung", "--clearing-account", "X:Y"
            ),
            "clearing_accounts[1]",
            "x:y",
        ),
        (
            argv(paths, "--clearing-account", "Aktiva::Verrechnung"),
            "clearing_accounts[0]",
            "::",
        ),
        # An account of the coa, under another root than `assets`.
        (argv(paths, "--clearing-account", "Ausgaben:Strom"), "clearing_accounts[0]", "strom"),
        (argv(paths, "--clearing-account", "Passiva:Darlehen"), "clearing_accounts[0]", "darl"),
        (argv(paths, distance="ZULU"), "max_distance", "zulu"),
        (argv(paths, distance="1.5"), "max_distance", "1.5"),
        (argv(paths, "--ambiguity-flag", "zeta"), "ambiguity_flags[0]", "zeta"),
        (argv(paths, "--ambiguity-flag", "ZETA MARKT"), "ambiguity_flags[0]", "zeta"),
    ]
    for arguments, field, value in cases:
        code, err = autobook(arguments, capsys)

        assert code == 2, arguments
        assert field in err, (arguments, err)
        assert value not in err.lower(), (arguments, err)
        assert not paths["out"].exists()
        assert err.count("\n") == 1, err

    # A coa file that is not a `coa` contract.
    paths["coa"].write_text(
        '{"contract": "corpus", "version": 1, "rows": []}', encoding="utf-8"
    )
    code, err = autobook(argv(paths), capsys)
    assert code == 2
    assert "coa" in err
    assert "corpus.json" not in err
    assert str(tmp_path) not in err
    assert not paths["out"].exists()

    # A corpus destination the coa does not hold: named by field, never by account.
    stray = files(
        tmp_path,
        corpus(
            creditor_rows(32, STROM, *JAN_FEB), row("A", ("Ausgaben", "Geheim"), 2025, 3, 1)
        ),
    )
    code, err = autobook(argv(stray), capsys)
    assert code == 2
    assert "corpus.rows[6].destination_account" in err
    assert "geheim" not in err.lower()
    assert not stray["out"].exists()

    # The `python -m` entry point refuses the same way.
    capsys.readouterr()
    assert trial().main(argv(paths, distance="ZULU")[1:]) == 2
    assert "max_distance" in capsys.readouterr().err


def test_a_refusal_with_standard_error_closed_still_returns_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = files(tmp_path, corpus(creditor_rows(33, STROM, *JAN_FEB)))
    invalid = tmp_path / "invalid.json"
    invalid.write_text("not a corpus\n", encoding="utf-8")
    module = argv(paths)[1:]
    module[module.index("--corpus") + 1] = str(invalid)
    monkeypatch.setattr(sys, "stderr", None)

    # The returned value, not a SystemExit: the module's own error writer is guarded.
    assert trial().main(module) == 2
    assert not paths["out"].exists()
    assert cli.main(argv(paths, "--clearing-account", "Aktiva:Nirgendwo")) == 2
    assert not paths["out"].exists()
