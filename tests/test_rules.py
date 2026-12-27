"""The rules file and the rule engine (ch.5 *Classifier*, proposal 0005 sections 6, 18.1).

Every memo, merchant, creditor ID, account and amount here is invented.

`autobook.pipeline.rules` is loaded inside the test bodies only, as `tests/test_mining.py`
does for the miner, so that without it each test runs and fails instead of the file
failing to import.
"""

from __future__ import annotations

import dataclasses
import datetime
import importlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from autobook import contracts
from autobook.pipeline import classifier, normaliser

GIRO = ("Aktiva", "Bank", "Girokonto")
BROKER = ("Aktiva", "Broker", "Verrechnung")
CLEARING = ("Aktiva", "Broker", "Clearing")
LEBENSMITTEL = ("Ausgaben", "Lebensmittel")
HAFTPFLICHT = ("Ausgaben", "Versicherung", "Haftpflicht")
HAUSRAT = ("Ausgaben", "Versicherung", "Hausrat")
SHOPPING = ("Ausgaben", "Shopping")
STROM = ("Ausgaben", "Strom")
GEBUEHREN = ("Ausgaben", "Gebuehren")
SPAETER = ("Ausgaben", "Spaeter")  # opened on 2025-06-01
FRUEHER = ("Ausgaben", "Frueher")  # closed on 2025-02-28
NUR_USD = ("Ausgaben", "NurUsd")
JEDE = ("Ausgaben", "JedeWaehrung")  # its `open` names no currency

CREDITOR = "DE98ZZZ09999999999"
OTHER_CREDITOR = "DE00ZZZ00000000001"
DAY = datetime.date(2025, 3, 15)
CLEARING_ACCOUNTS = {BROKER: CLEARING}


def rules_module() -> Any:
    """The module under test, loaded in the test body (see the module docstring)."""
    return importlib.import_module("autobook.pipeline.rules")


def coa() -> contracts.CoaContract:
    def account(
        path: tuple[str, ...],
        *,
        opened: datetime.date = datetime.date(2020, 1, 1),
        closed: datetime.date | None = None,
        currencies: tuple[str, ...] = ("EUR",),
    ) -> contracts.CoaAccount:
        root: contracts.Root = "assets" if path[0] == "Aktiva" else "expenses"
        return contracts.CoaAccount(path, root, opened, closed, currencies)

    plain = (GIRO, BROKER, CLEARING, LEBENSMITTEL, HAFTPFLICHT, HAUSRAT, SHOPPING, STROM)
    return contracts.CoaContract(
        accounts=(
            *(account(path) for path in plain),
            account(GEBUEHREN),
            account(SPAETER, opened=datetime.date(2025, 6, 1)),
            account(FRUEHER, closed=datetime.date(2025, 2, 28)),
            account(NUR_USD, currencies=("USD",)),
            account(JEDE, currencies=()),
        )
    )


def colon(account: tuple[str, ...]) -> str:
    return ":".join(account)


def rule(
    rule_id: str,
    *,
    pattern: str | None = None,
    creditor: str | None = None,
    target: tuple[str, ...] | None = None,
    extra: Iterable[str] = (),
) -> str:
    """One ``[[rule]]`` table as TOML text."""
    lines = ["[[rule]]", f'id = "{rule_id}"']
    if pattern is not None:
        lines.append(f"match = {{ pattern = '{pattern}' }}")
    if creditor is not None:
        lines.append(f'match = {{ creditor_id = "{creditor}" }}')
    if target is not None:
        lines.append(f'target = "{colon(target)}"')
    lines.extend(extra)
    return "\n".join(lines) + "\n"


def trade_rule(rule_id: str = "broker-trade", *extra: str) -> str:
    return rule(
        rule_id,
        pattern=r"^WERTPAPIERKAUF(?!\w)",
        extra=['kind = "trade"', f'source = "{colon(BROKER)}"', *extra],
    )


def write(directory: Path, text: str, mode: int = 0o600) -> Path:
    path = directory / "rules.toml"
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def load(directory: Path, *tables: str, flags: Iterable[str] = ()) -> Any:
    words = ", ".join(f'"{flag}"' for flag in flags)
    text = f"version = 1\nambiguity_flags = [{words}]\n\n" + "\n".join(tables)
    return rules_module().load(write(directory, text))


def line(
    token: str,
    *,
    creditor_id: str | None = None,
    source: tuple[str, ...] = GIRO,
    sign: contracts.Sign = "out",
    cents: int = 4000,
    date: datetime.date = DAY,
    currency: str = "EUR",
) -> Any:
    return rules_module().Row(
        source_account=source,
        sign=sign,
        date=date,
        amount_cents=cents,
        currency=currency,
        token=token,
        creditor_id=creditor_id,
    )


def classify(row: Any, rules: Any, **options: Any) -> Any:
    return rules_module().classify(row, rules, coa(), **options)


def accepted(account: tuple[str, ...]) -> classifier.KnnResult:
    return classifier.KnnResult(account, account, 0.0, 1.0, 1.0, frozenset())


def rejected(candidate: tuple[str, ...]) -> classifier.KnnResult:
    return classifier.KnnResult(None, candidate, 0.9, 1.0, 1.0, frozenset({"distance"}))


def assert_decided(
    result: Any, account: tuple[str, ...], rule_id: str | None, *, pre_markable: bool
) -> None:
    assert not result.queued
    assert result.account == account
    assert result.postings == ()
    assert result.method == ("knn" if rule_id is None else "rule")
    assert result.rule_id == rule_id
    assert result.pre_markable is pre_markable


def assert_queued(result: Any, code: str, *rule_ids: str) -> None:
    assert result.queued
    assert result.queue_reason.code == code
    assert result.queue_reason.rule_ids == rule_ids
    assert result.account is None
    assert result.postings == ()
    assert result.method is None
    assert result.rule_id is None
    assert result.pre_markable is False


# --- (1) a flagged merchant is never pre-marked ---------------------------------------

FLAGGED = "PAYPAL .VENDORX"
PAYPAL_PATTERN = r"^PAYPAL \.VENDORX(?!\w)"


@pytest.mark.parametrize(
    ("with_rule", "with_knn"), [(True, False), (False, True), (True, True)]
)
def test_a_flagged_row_is_proposed_but_never_pre_marked(
    tmp_path: Path, with_rule: bool, with_knn: bool
) -> None:
    tables = [rule("vendorx", pattern=PAYPAL_PATTERN, target=SHOPPING)] if with_rule else []
    rules = load(tmp_path, *tables, flags=["PAYPAL"])

    result = classify(line(FLAGGED), rules, knn=accepted(SHOPPING) if with_knn else None)

    assert_decided(result, SHOPPING, "vendorx" if with_rule else None, pre_markable=False)


@pytest.mark.parametrize(
    ("with_rule", "with_knn"), [(True, False), (False, True), (True, True)]
)
def test_the_same_row_without_the_flag_may_be_pre_marked(
    tmp_path: Path, with_rule: bool, with_knn: bool
) -> None:
    tables = [rule("vendorx", pattern=PAYPAL_PATTERN, target=SHOPPING)] if with_rule else []
    rules = load(tmp_path, *tables, flags=["AMAZON"])

    result = classify(line(FLAGGED), rules, knn=accepted(SHOPPING) if with_knn else None)

    assert_decided(result, SHOPPING, "vendorx" if with_rule else None, pre_markable=True)


def test_a_creditor_id_rule_stands_above_the_flag(tmp_path: Path) -> None:
    rules = load(
        tmp_path,
        rule("vendorx", pattern=PAYPAL_PATTERN, target=SHOPPING),
        rule("strom", creditor=CREDITOR, target=STROM),
        flags=["PAYPAL"],
    )

    result = classify(line(FLAGGED, creditor_id=CREDITOR), rules, knn=accepted(SHOPPING))

    assert_decided(result, STROM, "strom", pre_markable=True)


def test_a_flagged_row_nothing_proposes_for_is_queued(tmp_path: Path) -> None:
    rules = load(tmp_path, flags=["PAYPAL"])

    assert_queued(classify(line(FLAGGED), rules), "ambiguity-flag")


# --- (2) precedence -------------------------------------------------------------------

MARKET = "ZETA MARKT FILIALE"
MARKET_PATTERN = r"^ZETA MARKT(?!\w)"


def test_a_creditor_id_rule_beats_a_memo_rule_whatever_their_priority(tmp_path: Path) -> None:
    rules = load(
        tmp_path,
        rule("memo", pattern=MARKET_PATTERN, target=LEBENSMITTEL, extra=["priority = 100"]),
        rule("creditor", creditor=CREDITOR, target=STROM, extra=["priority = -1"]),
    )

    result = classify(line(MARKET, creditor_id=CREDITOR), rules, knn=accepted(SHOPPING))

    assert_decided(result, STROM, "creditor", pre_markable=True)


def test_a_memo_rule_beats_knn(tmp_path: Path) -> None:
    rules = load(tmp_path, rule("memo", pattern=MARKET_PATTERN, target=LEBENSMITTEL))

    result = classify(line(MARKET), rules, knn=accepted(SHOPPING))

    assert_decided(result, LEBENSMITTEL, "memo", pre_markable=True)


def test_knn_decides_where_no_rule_matches(tmp_path: Path) -> None:
    rules = load(
        tmp_path,
        rule("memo", pattern=r"^ANDERER(?!\w)", target=LEBENSMITTEL),
        rule("creditor", creditor=OTHER_CREDITOR, target=STROM),
    )

    result = classify(line(MARKET, creditor_id=CREDITOR), rules, knn=accepted(SHOPPING))

    assert_decided(result, SHOPPING, None, pre_markable=True)


@pytest.mark.parametrize("knn", [None, rejected(SHOPPING)], ids=["no query", "rejected"])
def test_a_row_nothing_decides_is_queued_with_no_method(tmp_path: Path, knn: Any) -> None:
    rules = load(tmp_path, rule("memo", pattern=r"^ANDERER(?!\w)", target=LEBENSMITTEL))

    assert_queued(classify(line(MARKET), rules, knn=knn), "no-match")


@pytest.mark.parametrize(
    "tables",
    [
        ({"pattern": MARKET_PATTERN}, {"pattern": r"^ZETA(?!\w)"}),
        ({"creditor": CREDITOR}, {"creditor": CREDITOR}),
    ],
    ids=["tier 4", "tier 1"],
)
def test_rules_of_one_tier_that_disagree_queue_the_row(
    tmp_path: Path, tables: tuple[dict[str, str], dict[str, str]]
) -> None:
    first, second = tables
    rules = load(
        tmp_path,
        rule("one", target=LEBENSMITTEL, **first),
        rule("two", target=SHOPPING, **second),
    )

    result = classify(line(MARKET, creditor_id=CREDITOR), rules, knn=accepted(SHOPPING))

    assert_queued(result, "rules-disagree", "one", "two")
    assert "ZETA" not in repr(result)


@pytest.mark.parametrize(
    ("second", "agree"),
    [
        (lambda: split_rule("two", (HAFTPFLICHT, 2000), (HAUSRAT, None)), False),
        (lambda: rule("two", creditor=CREDITOR, target=HAFTPFLICHT), False),
        (lambda: split_rule("two", (HAFTPFLICHT, 1000), (HAUSRAT, None)), True),
    ],
    ids=["another split", "a single target", "the same split"],
)
def test_a_split_rule_disagrees_with_any_other_destination_of_its_tier(
    tmp_path: Path, second: Any, agree: bool
) -> None:
    # Neither split rule has a `target`: they disagree on their postings.
    rules = load(tmp_path, split_rule("one", (HAFTPFLICHT, 1000), (HAUSRAT, None)), second())

    result = classify(line("VERSICHERUNG", creditor_id=CREDITOR), rules)

    if agree:
        assert (result.method, result.rule_id, result.pre_markable) == ("rule", "one", True)
        assert postings(result) == [(GIRO, -4000), (HAFTPFLICHT, 1000), (HAUSRAT, 3000)]
    else:
        assert_queued(result, "rules-disagree", "one", "two")


def test_the_miner_queues_the_same_disagreement(tmp_path: Path) -> None:
    mining = importlib.import_module("autobook.pipeline.mining")
    rules = load(
        tmp_path,
        rule("one", pattern=MARKET_PATTERN, target=LEBENSMITTEL),
        rule("two", pattern=r"^ZETA(?!\w)", target=SHOPPING),
    )
    candidates = [
        mining.Candidate(4, GIRO, "out", MARKET_PATTERN, LEBENSMITTEL, 1.0, 6),
        mining.Candidate(4, GIRO, "out", r"^ZETA(?!\w)", SHOPPING, 1.0, 6),
    ]
    mined = mining.RuleSet(candidates, mining.Exclusions(coa()))

    assert mining.apply_candidates(mined, historical(mining, MARKET, LEBENSMITTEL)) is None
    assert_queued(classify(line(MARKET), rules), "rules-disagree", "one", "two")


def test_priority_decides_within_a_tier_and_lower_matches_are_ignored(tmp_path: Path) -> None:
    rules = load(
        tmp_path,
        rule("low", pattern=MARKET_PATTERN, target=LEBENSMITTEL),
        rule("high", pattern=r"^ZETA(?!\w)", target=SHOPPING, extra=["priority = 5"]),
        rule("lowest", pattern=r"^ZETA(?!\w)", target=STROM, extra=["priority = -5"]),
    )

    assert_decided(classify(line(MARKET), rules), SHOPPING, "high", pre_markable=True)


def test_rules_that_agree_decide_and_one_without_auto_holds_the_row_back(
    tmp_path: Path,
) -> None:
    agreeing = (
        rule("one", pattern=MARKET_PATTERN, target=LEBENSMITTEL),
        rule("two", pattern=r"^ZETA(?!\w)", target=LEBENSMITTEL),
    )
    rules = load(tmp_path, *agreeing)

    assert_decided(classify(line(MARKET), rules), LEBENSMITTEL, "one", pre_markable=True)
    stale = classify(line(MARKET), rules, not_auto={"two"})
    assert_decided(stale, LEBENSMITTEL, "one", pre_markable=False)


@pytest.mark.parametrize(
    ("condition", "row_options", "matches"),
    [
        (f'source = "{colon(GIRO)}"', {}, True),
        (f'source = "{colon(GIRO)}"', {"source": BROKER}, False),
        ('sign = "out"', {}, True),
        ('sign = "out"', {"sign": "in"}, False),
        ("priority = 0", {"source": BROKER, "sign": "in"}, True),  # neither given: any
    ],
)
def test_source_and_sign_limit_a_rule(
    tmp_path: Path, condition: str, row_options: dict[str, Any], matches: bool
) -> None:
    rules = load(
        tmp_path,
        rule("memo", pattern=MARKET_PATTERN, target=LEBENSMITTEL, extra=[condition]),
    )

    result = classify(line(MARKET, **row_options), rules)

    assert (result.rule_id == "memo") is matches


def test_the_row_takes_its_creditor_id_as_the_miner_does(tmp_path: Path) -> None:
    rules = load(tmp_path, rule("creditor", creditor=CREDITOR, target=STROM))
    module = rules_module()

    def from_memo(memo: str) -> Any:
        return module.row_from_memo(
            memo,
            normaliser.load(),
            source_account=GIRO,
            sign="out",
            date=DAY,
            amount_cents=4000,
            currency="EUR",
        )

    trusted = from_memo(f"ABSCHLAG CRED+{CREDITOR} SVWZ+ RECHNUNG")
    # The counterparty writes the purpose text, so a creditor ID there is not believed.
    smuggled = from_memo(f"ABSCHLAG SVWZ+ RECHNUNG CRED+{CREDITOR}")

    assert trusted.creditor_id == CREDITOR
    assert classify(trusted, rules).rule_id == "creditor"
    assert smuggled.creditor_id is None
    assert_queued(classify(smuggled, rules), "no-match")


# --- (3) splits -----------------------------------------------------------------------


def split_rule(rule_id: str, *parts: tuple[tuple[str, ...], int | None]) -> str:
    rendered = ", ".join(
        f'{{ account = "{colon(account)}", type = "remainder" }}'
        if cents is None
        else f'{{ account = "{colon(account)}", type = "fixed", cents = {cents} }}'
        for account, cents in parts
    )
    return rule(rule_id, creditor=CREDITOR, extra=[f"splits = [{rendered}]"])


def postings(result: Any) -> list[tuple[tuple[str, ...], int]]:
    return [(posting.account, posting.amount_cents) for posting in result.postings]


@pytest.mark.parametrize(("sign", "direction"), [("out", -1), ("in", 1)])
@pytest.mark.parametrize(
    ("parts", "shares"),
    [
        (((HAFTPFLICHT, 1250), (HAUSRAT, None)), (1250, 2750)),
        (((HAFTPFLICHT, 1250), (HAUSRAT, 2750)), (1250, 2750)),
        (((HAFTPFLICHT, None), (HAUSRAT, 1)), (3999, 1)),
        (((HAFTPFLICHT, 3999), (HAUSRAT, None)), (3999, 1)),
    ],
    ids=["fixed and remainder", "fixed only", "remainder first", "one cent left over"],
)
def test_a_split_yields_every_posting_source_first(
    tmp_path: Path,
    sign: contracts.Sign,
    direction: int,
    parts: tuple[tuple[tuple[str, ...], int | None], ...],
    shares: tuple[int, int],
) -> None:
    rules = load(tmp_path, split_rule("bundle", *parts))

    result = classify(line("VERSICHERUNG", creditor_id=CREDITOR, sign=sign), rules)

    assert not result.queued
    assert (result.method, result.rule_id, result.account) == ("rule", "bundle", None)
    assert result.pre_markable
    assert postings(result) == [
        (GIRO, direction * 4000),
        (HAFTPFLICHT, -direction * shares[0]),
        (HAUSRAT, -direction * shares[1]),
    ]
    assert all(type(posting.amount_cents) is int for posting in result.postings)
    assert sum(posting.amount_cents for posting in result.postings) == 0


@pytest.mark.parametrize(
    "parts",
    [
        ((HAFTPFLICHT, 1250), (HAUSRAT, 2749)),
        ((HAFTPFLICHT, 1250), (HAUSRAT, 2751)),
        ((HAFTPFLICHT, 4001), (HAUSRAT, None)),
        ((HAFTPFLICHT, 3000), (HAUSRAT, 3000), (STROM, None)),
        ((HAFTPFLICHT, 4000), (HAUSRAT, None)),
        ((HAFTPFLICHT, 1000), (HAUSRAT, 3000), (STROM, None)),
    ],
    ids=[
        "a cent short",
        "a cent over",
        "negative remainder",
        "fixed over the amount",
        "nothing left over",
        "nothing left over for the third",
    ],
)
def test_a_split_that_cannot_sum_to_the_amount_fails_the_row(
    tmp_path: Path, parts: tuple[tuple[tuple[str, ...], int | None], ...]
) -> None:
    rules = load(tmp_path, split_rule("bundle", *parts))
    row = line("VERSICHERUNG", creditor_id=CREDITOR)

    result = classify(row, rules, knn=accepted(SHOPPING))

    # A remainder of 0 cents is no posting to book: the fixed postings use up the line,
    # so it no longer looks like the one the template was written for.
    assert_queued(result, "split-mismatch", "bundle")


@pytest.mark.parametrize(
    "parts",
    [((HAFTPFLICHT, None),), ((HAFTPFLICHT, None), (HAUSRAT, 1250))],
    ids=["remainder only", "fixed and remainder"],
)
def test_a_split_with_a_remainder_fails_a_zero_cent_line(
    tmp_path: Path, parts: tuple[tuple[tuple[str, ...], int | None], ...]
) -> None:
    rules = load(tmp_path, split_rule("bundle", *parts))
    row = line("VERSICHERUNG", creditor_id=CREDITOR, cents=0)

    assert_queued(classify(row, rules), "split-mismatch", "bundle")


def test_a_knn_result_cannot_carry_a_split(tmp_path: Path) -> None:
    result = classify(line(MARKET), load(tmp_path), knn=accepted(SHOPPING))

    assert result.method == "knn"
    assert result.postings == ()
    # By construction: the kNN result has no field a split could arrive in.
    assert {field.name for field in dataclasses.fields(classifier.KnnResult)}.isdisjoint(
        {"postings", "splits"}
    )


# --- (4) the conflict report ----------------------------------------------------------


def historical(
    mining: Any,
    token: str,
    destination: tuple[str, ...],
    *,
    creditor_id: str | None = None,
    source: tuple[str, ...] = GIRO,
) -> Any:
    row = classifier.IndexRow(token, source, "out", destination, DAY, "observed", "test-1")
    return mining.MiningRow(row, creditor_id)


def test_the_report_counts_a_creditor_rule_against_a_memo_rule(tmp_path: Path) -> None:
    mining = importlib.import_module("autobook.pipeline.mining")
    rules = load(
        tmp_path,
        rule("strom-creditor", creditor=CREDITOR, target=STROM),
        rule("stadtwerke-memo", pattern=r"^STADTWERKE(?!\w)", target=SHOPPING),
        rule("stadtwerke-agrees", pattern=r"^STADTWERKE NORD(?!\w)", target=STROM),
    )
    history = [
        historical(mining, "STADTWERKE NORD", STROM, creditor_id=CREDITOR),
        historical(mining, "STADTWERKE SUED", STROM, creditor_id=CREDITOR),
        historical(mining, "STADTWERKE SUED", SHOPPING),  # one rule only
        historical(mining, "SOMEWHERE ELSE", STROM, creditor_id=CREDITOR),  # one rule only
        historical(mining, "NOTHING", STROM),
    ]

    report = rules_module().conflict_report(history, rules)

    assert report.rows == 5
    assert report.conflicting_rows == 2
    assert dict(report.rule_pairs) == {
        ("strom-creditor", "stadtwerke-memo"): 2,
        ("stadtwerke-memo", "stadtwerke-agrees"): 1,
    }
    assert dict(report.tier_pairs) == {
        ("creditor-id", "memo-pattern"): 2,
        ("memo-pattern", "memo-pattern"): 1,
    }
    shown = repr(report) + repr(dataclasses.asdict(report))
    # A historical row carries no amount, so there is none the report could show.
    for private in ("STADTWERKE", "SOMEWHERE", "NOTHING", CREDITOR, "Ausgaben", "Aktiva"):
        assert private not in shown


def test_the_report_shows_a_rule_that_priority_shadows(tmp_path: Path) -> None:
    mining = importlib.import_module("autobook.pipeline.mining")
    rules = load(
        tmp_path,
        rule("low", pattern=MARKET_PATTERN, target=LEBENSMITTEL),
        rule("high", pattern=MARKET_PATTERN, target=SHOPPING, extra=["priority = 5"]),
    )

    report = rules_module().conflict_report([historical(mining, MARKET, SHOPPING)], rules)

    assert dict(report.rule_pairs) == {("low", "high"): 1}


def test_the_report_compares_a_trade_rule_by_its_clearing_account(tmp_path: Path) -> None:
    mining = importlib.import_module("autobook.pipeline.mining")
    rules = load(
        tmp_path,
        rule("to-clearing", pattern=r"^WERTPAPIERKAUF ACME(?!\w)", target=CLEARING),
        rule("to-fees", pattern=r"^WERTPAPIERKAUF(?!\w)", target=GEBUEHREN),
        trade_rule(),
    )
    history = [historical(mining, "WERTPAPIERKAUF ACME", CLEARING, source=BROKER)]
    module = rules_module()

    report = module.conflict_report(history, rules, clearing_accounts=CLEARING_ACCOUNTS)

    assert dict(report.rule_pairs) == {
        ("to-clearing", "to-fees"): 1,
        ("to-fees", "broker-trade"): 1,
    }
    assert dict(report.tier_pairs) == {
        ("memo-pattern", "memo-pattern"): 1,
        ("memo-pattern", "trade"): 1,
    }


def test_the_report_counts_a_rule_against_an_accepted_knn_prediction(tmp_path: Path) -> None:
    mining = importlib.import_module("autobook.pipeline.mining")
    rules = load(
        tmp_path,
        rule("market", pattern=MARKET_PATTERN, target=LEBENSMITTEL),
        rule("strom-creditor", creditor=CREDITOR, target=STROM),
    )
    predictions = {
        "ZETA MARKT FILIALE": accepted(SHOPPING),  # disagrees with "market"
        "ZETA MARKT ZENTRUM": accepted(LEBENSMITTEL),  # agrees
        "ZETA MARKT NORD": rejected(SHOPPING),  # a rejected prediction proposes nothing
        "ZETA MARKT SUED": None,  # no query
        "STADTWERKE": accepted(SHOPPING),  # disagrees with "strom-creditor"
        "NO RULE": accepted(SHOPPING),  # nothing to disagree with
    }
    with_creditor = {"STADTWERKE"}
    history = [
        historical(
            mining, memo, SHOPPING, creditor_id=CREDITOR if memo in with_creditor else None
        )
        for memo in predictions
    ]
    module = rules_module()

    report = module.conflict_report(history, rules, knn=lambda row: predictions[row.row.token])
    without = module.conflict_report(history, rules)

    assert report.rows == 6
    assert report.conflicting_rows == 2
    assert dict(report.rule_pairs) == {}
    assert dict(report.knn_rules) == {"market": 1, "strom-creditor": 1}
    assert dict(report.tier_pairs) == {
        ("memo-pattern", "knn"): 1,
        ("creditor-id", "knn"): 1,
    }
    assert (without.conflicting_rows, dict(without.knn_rules)) == (0, {})
    shown = repr(report) + repr(dataclasses.asdict(report))
    for private in ("ZETA", "STADTWERKE", CREDITOR, "Ausgaben", "Aktiva"):
        assert private not in shown


def test_the_report_counts_knn_from_a_real_leave_one_out_query(tmp_path: Path) -> None:
    mining = importlib.import_module("autobook.pipeline.mining")
    rules = load(tmp_path, rule("market", pattern=MARKET_PATTERN, target=LEBENSMITTEL))
    history = [
        mining.MiningRow(
            classifier.IndexRow(
                f"ZETA MARKT FILIALE {number}",
                GIRO,
                "out",
                SHOPPING,
                DAY - datetime.timedelta(days=number),
                "observed",
                "test-1",
            )
        )
        for number in range(1, 6)
    ]
    index = classifier.KnnIndex.build(
        [row.row for row in history], max_distance=0.9, min_margin=0.5
    )

    def knn(row: Any) -> classifier.KnnResult:
        own = row.row
        return index.query(
            own.token,
            own.source_account,
            own.sign,
            as_of=DAY,
            normaliser_version="test-1",
            exclude=own,
        )

    assert all(knn(row).account == SHOPPING for row in history)
    report = rules_module().conflict_report(history, rules, knn=knn)

    assert report.conflicting_rows == 5
    assert dict(report.knn_rules) == {"market": 5}
    assert dict(report.tier_pairs) == {("memo-pattern", "knn"): 5}


def test_the_report_compares_knn_with_a_trade_rule_by_its_clearing_account(
    tmp_path: Path,
) -> None:
    mining = importlib.import_module("autobook.pipeline.mining")
    rules = load(tmp_path, trade_rule())
    history = [historical(mining, "WERTPAPIERKAUF ACME", CLEARING, source=BROKER)]
    module = rules_module()

    def report(prediction: tuple[str, ...]) -> Any:
        return module.conflict_report(
            history,
            rules,
            clearing_accounts=CLEARING_ACCOUNTS,
            knn=lambda row: accepted(prediction),
        )

    assert dict(report(CLEARING).tier_pairs) == {}
    assert dict(report(GEBUEHREN).tier_pairs) == {("knn", "trade"): 1}
    assert dict(report(GEBUEHREN).knn_rules) == {"broker-trade": 1}


# --- (5) auto, and destinations that cannot be used -----------------------------------


def test_auto_false_proposes_but_never_pre_marks(tmp_path: Path) -> None:
    rules = load(
        tmp_path,
        rule("memo", pattern=MARKET_PATTERN, target=LEBENSMITTEL, extra=["auto = false"]),
    )

    assert_decided(classify(line(MARKET), rules), LEBENSMITTEL, "memo", pre_markable=False)


@pytest.mark.parametrize("condition", ["pattern", "creditor"])
def test_a_rule_in_the_not_auto_set_proposes_but_never_pre_marks(
    tmp_path: Path, condition: str
) -> None:
    match = {"pattern": MARKET_PATTERN} if condition == "pattern" else {"creditor": CREDITOR}
    rules = load(
        tmp_path,
        rule("stale", target=LEBENSMITTEL, **match),
    )
    row = line(MARKET, creditor_id=CREDITOR)

    lowered = classify(row, rules, not_auto={"stale"})
    unchanged = classify(row, rules, not_auto=set())

    assert_decided(lowered, LEBENSMITTEL, "stale", pre_markable=False)
    assert unchanged == classify(row, rules)
    assert_decided(unchanged, LEBENSMITTEL, "stale", pre_markable=True)


UNUSABLE = [
    (SPAETER, {}, "account-not-open"),
    (FRUEHER, {}, "account-not-open"),
    (("Ausgaben", "GibtEsNicht"), {}, "account-not-open"),
    (NUR_USD, {}, "currency-not-allowed"),
    (LEBENSMITTEL, {"currency": "CHF"}, "currency-not-allowed"),
    (GIRO, {}, "destination-is-source"),
]


@pytest.mark.parametrize(("destination", "row_options", "code"), UNUSABLE)
def test_a_rule_with_an_unusable_target_queues_the_row(
    tmp_path: Path, destination: tuple[str, ...], row_options: dict[str, Any], code: str
) -> None:
    rules = load(tmp_path, rule("memo", pattern=MARKET_PATTERN, target=destination))

    # An accepting kNN result does not take the rule's place.
    result = classify(line(MARKET, **row_options), rules, knn=accepted(SHOPPING))

    assert_queued(result, code, "memo")


@pytest.mark.parametrize(("destination", "row_options", "code"), UNUSABLE)
def test_a_split_with_an_unusable_posting_queues_the_row(
    tmp_path: Path, destination: tuple[str, ...], row_options: dict[str, Any], code: str
) -> None:
    first = JEDE if "currency" in row_options else HAFTPFLICHT
    rules = load(tmp_path, split_rule("bundle", (first, 100), (destination, None)))

    result = classify(line("X", creditor_id=CREDITOR, **row_options), rules)

    assert_queued(result, code, "bundle")


@pytest.mark.parametrize(("destination", "row_options", "code"), UNUSABLE)
def test_a_knn_result_with_an_unusable_account_queues_the_row(
    tmp_path: Path, destination: tuple[str, ...], row_options: dict[str, Any], code: str
) -> None:
    result = classify(line(MARKET, **row_options), load(tmp_path), knn=accepted(destination))

    assert_queued(result, code)


@pytest.mark.parametrize(("destination", "row_options", "code"), UNUSABLE)
def test_a_destination_its_currency_rules_out_is_told(
    tmp_path: Path, destination: tuple[str, ...], row_options: dict[str, Any], code: str
) -> None:
    """The FX-leg gate looks at it, and at the other part of a split whatever rules this one
    out. It leaves an account that no currency would open to the row as it is."""
    told = rules_module().Discarded if code == "currency-not-allowed" else lambda *_: None
    first = JEDE if "currency" in row_options else HAFTPFLICHT
    rules = load(
        tmp_path,
        rule("memo", pattern=MARKET_PATTERN, target=destination),
        split_rule("bundle", (first, 100), (destination, None)),
    )

    by_rule = classify(line(MARKET, **row_options), rules)
    by_split = classify(line("X", creditor_id=CREDITOR, **row_options), rules)
    by_knn = classify(line("X", **row_options), rules, knn=accepted(destination))

    parts = ((GIRO, -4000), (first, 100), (destination, 3900))
    postings = tuple(rules_module().Posting(*part) for part in parts)
    barred = frozenset() if code == "currency-not-allowed" else frozenset({destination})
    assert by_rule.discarded == told(destination, (), "rule", "memo", True)
    assert by_split.discarded == rules_module().Discarded(
        None, postings, "rule", "bundle", True, barred
    )
    assert by_knn.discarded == told(destination, (), "knn", None, False)


@pytest.mark.parametrize(
    ("first", "rest", "code", "barred"),
    [
        (NUR_USD, SPAETER, "currency-not-allowed", {SPAETER}),
        (SPAETER, NUR_USD, "account-not-open", {SPAETER}),
        (SPAETER, GIRO, "account-not-open", None),
    ],
)
def test_a_split_is_told_unless_every_part_is_barred(
    tmp_path: Path,
    first: tuple[str, ...],
    rest: tuple[str, ...],
    code: str,
    barred: set[tuple[str, ...]] | None,
) -> None:
    """The first unusable part gives the reason, whatever is told."""
    rules = load(tmp_path, split_rule("bundle", (first, 100), (rest, None)))
    result = classify(line("X", creditor_id=CREDITOR), rules)
    assert_queued(result, code, "bundle")
    told = result.discarded
    assert (told is None) if barred is None else (told.barred == barred)


@pytest.mark.parametrize("extra", [[], ["auto = false"]])
@pytest.mark.parametrize("not_auto", [set(), {"memo"}])
@pytest.mark.parametrize("flags", [[], ["ZETA"]])
def test_a_discarded_destination_says_whether_a_rule_decided_it(
    tmp_path: Path, extra: list[str], not_auto: set[str], flags: list[str]
) -> None:
    table = rule("memo", pattern=MARKET_PATTERN, target=NUR_USD, extra=extra)

    result = classify(line(MARKET), load(tmp_path, table, flags=flags), not_auto=not_auto)

    guess = bool(extra or not_auto or flags)
    assert (result.discarded.pre_markable, result.pre_markable) == (not guess, False)


@pytest.mark.parametrize(
    ("destination", "date"),
    [
        (SPAETER, datetime.date(2025, 6, 1)),  # the open date
        (FRUEHER, datetime.date(2025, 2, 28)),  # the close date
        (JEDE, DAY),  # no currency named: any is allowed
    ],
)
def test_a_target_usable_on_the_rows_date_decides(
    tmp_path: Path, destination: tuple[str, ...], date: datetime.date
) -> None:
    rules = load(tmp_path, rule("memo", pattern=MARKET_PATTERN, target=destination))

    result = classify(line(MARKET, date=date), rules)

    assert_decided(result, destination, "memo", pre_markable=True)


# --- (6) strict loading ---------------------------------------------------------------

PRIVATE_NAME = "GEHEIMLADEN"
GOOD_MATCH = f"match = {{ pattern = '^{PRIVATE_NAME}' }}"
GOOD_TARGET = 'target = "Ausgaben:Shopping"'
GOOD = [GOOD_MATCH, GOOD_TARGET]
TRADE = ['kind = "trade"', f'source = "{colon(BROKER)}"']


def splits(*parts: str) -> list[str]:
    return [GOOD_MATCH, "splits = [" + ", ".join(f"{{ {part} }}" for part in parts) + "]"]


FIXED = 'account = "Ausgaben:Strom", type = "fixed"'
REMAINDER = 'account = "Ausgaben:Strom", type = "remainder"'

BAD_RULES = {
    "unknown key": ([*GOOD, "targett = 1"], "unknown key targett"),
    "unknown match key": (
        [f'match = {{ paperless_correspondent = "{PRIVATE_NAME}" }}', GOOD_TARGET],
        "match: unknown key paperless_correspondent",
    ),
    "creditor id as a key": (
        [f"match = {{ {CREDITOR} = 1 }}", GOOD_TARGET],
        "match: unknown key",
    ),
    "unknown split key": (splits(f"{FIXED}, cents = 1, value = 12"), "unknown key value"),
    "cents as a float": (splits(f"{FIXED}, cents = 1250.0"), "splits[1].cents"),
    "cents as a string": (splits(f'{FIXED}, cents = "1250"'), "splits[1].cents"),
    "cents as a boolean": (splits(f"{FIXED}, cents = true"), "splits[1].cents"),
    "cents negative": (splits(f"{FIXED}, cents = -5"), "splits[1].cents"),
    "cents zero": (splits(f"{FIXED}, cents = 0"), "splits[1].cents"),
    "fixed without cents": (splits(FIXED), "splits[1].cents"),
    "remainder with cents": (splits(f"{REMAINDER}, cents = 5"), "splits[1].cents"),
    "two remainders": (splits(REMAINDER, REMAINDER), "splits[2].type"),
    "unknown split type": (
        splits('account = "Ausgaben:Strom", type = "percent"'),
        "splits[1].type",
    ),
    "no split posting": ([GOOD_MATCH, "splits = []"], "splits"),
    "target and splits": ([*splits(REMAINDER), GOOD_TARGET], "target, splits"),
    "neither target nor splits": ([GOOD_MATCH], "target, splits"),
    "target not an account": ([GOOD_MATCH, 'target = "Ausgaben:"'], "target"),
    "unknown created-by": ([*GOOD, 'created-by = "robot"'], "created-by"),
    "unknown kind": ([*GOOD, 'kind = "transfer"'], "kind"),
    "unknown sign": ([*GOOD, 'sign = "both"'], "sign"),
    "priority as a float": ([*GOOD, "priority = 1.5"], "priority"),
    "auto as a string": ([*GOOD, 'auto = "no"'], "auto"),
    "no match": ([GOOD_TARGET], "match"),
    "two match conditions": (
        [
            f"match = {{ pattern = '^{PRIVATE_NAME}', creditor_id = \"{CREDITOR}\" }}",
            GOOD_TARGET,
        ],
        "match",
    ),
    "malformed creditor id": (
        [f'match = {{ creditor_id = "{CREDITOR.lower()}" }}', GOOD_TARGET],
        "match.creditor_id",
    ),
    "trade without source": (['kind = "trade"', GOOD_MATCH], "source"),
    "trade with a target": ([*TRADE, *GOOD], "target"),
    "trade with splits": ([*TRADE, *splits(REMAINDER)], "splits"),
    "trade with a creditor id": (
        [*TRADE, f'match = {{ creditor_id = "{CREDITOR}" }}'],
        "match.creditor_id",
    ),
    "unanchored pattern": (
        [f"match = {{ pattern = '{PRIVATE_NAME}' }}", GOOD_TARGET],
        "match.pattern: does not start with `^`",
    ),
    "backtracking pattern": (
        [f"match = {{ pattern = '^({PRIVATE_NAME}+)+B' }}", GOOD_TARGET],
        "match.pattern: a quantified group",
    ),
    "pattern not a string": (["match = { pattern = 12 }", GOOD_TARGET], "match.pattern"),
    "mined without source": (
        [*GOOD, 'created-by = "mined"', 'sign = "out"'],
        "source: required for a mined rule",
    ),
    "mined without sign": (
        [*GOOD, 'created-by = "mined"', 'source = "Aktiva:Bank"'],
        "sign: required for a mined rule",
    ),
    "held-out coverage as a float": (
        [*GOOD, "held_out = { coverage = 40.0, correct = 40 }"],
        "held_out.coverage",
    ),
    "held-out correct as a float": (
        [*GOOD, "held_out = { coverage = 40, correct = 40.0 }"],
        "held_out.correct",
    ),
    "held-out count missing": ([*GOOD, "held_out = { coverage = 40 }"], "held_out.correct"),
    "more correct than covered": (
        [*GOOD, "held_out = { coverage = 4, correct = 5 }"],
        "held_out.correct",
    ),
    "cutoff as a string": ([*GOOD, 'mined_cutoff = "2025-03-31"'], "mined_cutoff"),
    "cutoff as a date-time": ([*GOOD, "mined_cutoff = 2025-03-31T00:00:00"], "mined_cutoff"),
}


def refusal(path: Path, **options: Any) -> str:
    module = rules_module()
    with pytest.raises(module.RulesError) as caught:
        module.load(path, **options)
    return str(caught.value)


@pytest.mark.parametrize("case", sorted(BAD_RULES))
def test_a_bad_rule_refuses_the_whole_file(tmp_path: Path, case: str) -> None:
    lines, expected = BAD_RULES[case]
    text = "\n".join(
        [
            "version = 1",
            rule("first", pattern="^A", target=STROM),
            rule("second", pattern="^B", target=STROM),
            "\n".join(["[[rule]]", 'id = "rewe"', *lines]),
        ]
    )

    message = refusal(write(tmp_path, text))

    assert message.startswith('rule[3] (id "rewe"): ')
    assert expected in message
    assert PRIVATE_NAME not in message
    assert CREDITOR not in message.upper()


def test_a_german_creditor_id_of_17_characters_is_refused(tmp_path: Path) -> None:
    short = CREDITOR[:-1]
    assert (short[:2], len(short)) == ("DE", 17)
    table = rule("strom", creditor=short, target=STROM)

    message = refusal(write(tmp_path, "version = 1\n" + table))

    assert message.startswith('rule[1] (id "strom"): match.creditor_id: ')
    assert "a German ID has 18 characters" in message
    assert short not in message.upper()


def test_a_duplicate_id_is_refused(tmp_path: Path) -> None:
    table = rule("rewe", pattern="^A", target=STROM)
    other = rule("other", pattern="^B", target=STROM)

    message = refusal(write(tmp_path, "version = 1\n" + table + other + table))

    assert message.startswith('rule[3] (id "rewe"): id: ')
    assert "rule[1]" in message


@pytest.mark.parametrize("line_of_id", ["", 'id = "Not An Id"', "id = 7"])
def test_a_rule_without_a_usable_id_is_named_by_position(
    tmp_path: Path, line_of_id: str
) -> None:
    text = f"version = 1\n[[rule]]\n{line_of_id}\n{GOOD_MATCH}\n{GOOD_TARGET}\n"

    message = refusal(write(tmp_path, text))

    assert message.startswith("rule[1]: id: ")
    assert "Not An Id" not in message


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "version"),
        ("version = 2", "version"),
        ("version = true", "version"),
        ("version = 1.0", "version"),
        ("version = 1\nrules = []", "unknown key rules"),
        ("version = 1\n[rule]\nid = 'x'", "[[rule]]"),
        ('version = 1\nambiguity_flags = "PAYPAL"', "ambiguity_flags"),
        ('version = 1\nambiguity_flags = ["OK", "not a word"]', "ambiguity_flags[1]"),
    ],
)
def test_a_bad_top_level_refuses_the_file(tmp_path: Path, text: str, expected: str) -> None:
    message = refusal(write(tmp_path, text))

    assert expected in message
    assert "not a word" not in message.replace("not an ambiguity flag", "")


@pytest.mark.parametrize(
    ("broken", "line_number"),
    [
        (f'match = {{ pattern = "^{PRIVATE_NAME} }}', 4),
        (f'match = {{ creditor_id = "{CREDITOR}" }} x', 4),
        # tomllib's own message quotes the key declared twice.
        (f"{CREDITOR} = 1\n{CREDITOR} = 2", 5),
    ],
)
def test_a_toml_syntax_error_gives_the_line_and_nothing_of_the_file(
    tmp_path: Path, broken: str, line_number: int
) -> None:
    module = rules_module()
    path = write(tmp_path, f'version = 1\n[[rule]]\nid = "rewe"\n{broken}\n')

    with pytest.raises(module.RulesError) as caught:
        module.load(path)

    assert f"line {line_number}" in str(caught.value)
    assert PRIVATE_NAME not in str(caught.value)
    assert CREDITOR not in str(caught.value)
    # tomllib's error holds the whole file; it is not chained.
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_a_toml_error_at_the_end_of_the_file_says_so(tmp_path: Path) -> None:
    # An unclosed literal string: tomllib reports the end of the document, not a line.
    message = refusal(write(tmp_path, f"version = 1\nx = '{PRIVATE_NAME}\n"))

    assert message == "the rules file is not valid TOML at the end of the file"


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = write(tmp_path, "")
    path.write_bytes(b"version = 1\n# \xff\n")

    assert "not valid TOML" in refusal(path)


# --- (7) trade rules ------------------------------------------------------------------

TRADE_MEMO = "WERTPAPIERKAUF ACME"


def trade_line(**options: Any) -> Any:
    return line(TRADE_MEMO, source=BROKER, **options)


def assert_trade_queued(result: Any, code: str, *rule_ids: str) -> None:
    assert_queued(result, code, *rule_ids)
    assert result.trade_line


def test_a_trade_rule_books_to_the_active_clearing_account(tmp_path: Path) -> None:
    rules = load(tmp_path, trade_rule())

    result = classify(trade_line(), rules, clearing_accounts=CLEARING_ACCOUNTS)

    assert_decided(result, CLEARING, "broker-trade", pre_markable=True)
    assert result.trade_line


@pytest.mark.parametrize(
    ("table", "not_auto"),
    [(trade_rule("broker-trade", "auto = false"), set()), (trade_rule(), {"broker-trade"})],
)
def test_a_trade_rule_without_auto_fixes_the_destination_only(
    tmp_path: Path, table: str, not_auto: set[str]
) -> None:
    rules = load(tmp_path, table)

    result = classify(
        trade_line(), rules, clearing_accounts=CLEARING_ACCOUNTS, not_auto=not_auto
    )

    assert_decided(result, CLEARING, "broker-trade", pre_markable=False)
    assert result.trade_line


@pytest.mark.parametrize("order", [("trade-b", "trade-a"), ("trade-a", "trade-b")])
def test_of_two_matching_trade_rules_the_first_in_file_order_is_named(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    rules = load(tmp_path, *(trade_rule(rule_id) for rule_id in order))

    result = classify(trade_line(), rules, clearing_accounts=CLEARING_ACCOUNTS)

    assert_decided(result, CLEARING, order[0], pre_markable=True)
    assert result.trade_line


def test_a_trade_rule_does_not_reach_another_source(tmp_path: Path) -> None:
    rules = load(tmp_path, trade_rule())

    result = classify(line(TRADE_MEMO), rules, clearing_accounts=CLEARING_ACCOUNTS)

    assert_queued(result, "no-match")
    assert not result.trade_line


def test_without_a_clearing_account_the_trade_line_is_queued(tmp_path: Path) -> None:
    rules = load(
        tmp_path,
        trade_rule(),
        rule("fees", pattern=r"^WERTPAPIERKAUF(?!\w)", target=GEBUEHREN),
    )

    result = classify(trade_line(), rules, knn=accepted(SHOPPING))

    assert_trade_queued(result, "no-clearing-account", "broker-trade")


@pytest.mark.parametrize("priority", [-1, 0, 100])
@pytest.mark.parametrize("condition", ["pattern", "creditor"])
def test_another_rule_with_another_target_queues_a_trade_line(
    tmp_path: Path, condition: str, priority: int
) -> None:
    match = (
        {"pattern": r"^WERTPAPIERKAUF(?!\w)"}
        if condition == "pattern"
        else {"creditor": CREDITOR}
    )
    rules = load(
        tmp_path,
        trade_rule("broker-trade", f"priority = {priority}"),
        rule("fees", target=GEBUEHREN, **match),
    )

    result = classify(
        trade_line(creditor_id=CREDITOR), rules, clearing_accounts=CLEARING_ACCOUNTS
    )

    assert_trade_queued(result, "trade-conflict", "broker-trade", "fees")


def test_a_split_rule_conflicts_with_a_trade_rule(tmp_path: Path) -> None:
    rules = load(tmp_path, trade_rule(), split_rule("bundle", (CLEARING, None)))

    result = classify(
        trade_line(creditor_id=CREDITOR), rules, clearing_accounts=CLEARING_ACCOUNTS
    )

    assert_trade_queued(result, "trade-conflict", "broker-trade", "bundle")


def test_another_rule_naming_the_clearing_account_is_no_conflict(tmp_path: Path) -> None:
    rules = load(
        tmp_path,
        rule("same", creditor=CREDITOR, target=CLEARING),
        trade_rule(),
    )

    result = classify(
        trade_line(creditor_id=CREDITOR), rules, clearing_accounts=CLEARING_ACCOUNTS
    )

    assert_decided(result, CLEARING, "broker-trade", pre_markable=True)


@pytest.mark.parametrize("knn", [None, accepted(SHOPPING)], ids=["alone", "with kNN"])
def test_a_flagged_trade_line_is_queued(tmp_path: Path, knn: Any) -> None:
    rules = load(tmp_path, trade_rule(), flags=["WERTPAPIERKAUF"])

    result = classify(trade_line(), rules, knn=knn, clearing_accounts=CLEARING_ACCOUNTS)

    assert_trade_queued(result, "ambiguity-flag", "broker-trade")


@pytest.mark.parametrize("clearing", [CLEARING_ACCOUNTS, {}], ids=["active", "none"])
@pytest.mark.parametrize("knn", [accepted(SHOPPING), accepted(CLEARING), rejected(SHOPPING)])
def test_knn_never_changes_a_trade_line(tmp_path: Path, knn: Any, clearing: Any) -> None:
    rules = load(tmp_path, trade_rule())

    with_knn = classify(trade_line(), rules, knn=knn, clearing_accounts=clearing)

    assert with_knn == classify(trade_line(), rules, clearing_accounts=clearing)
    assert with_knn.trade_line


def test_a_clearing_account_that_cannot_take_the_line_queues_it(tmp_path: Path) -> None:
    rules = load(tmp_path, trade_rule())

    result = classify(trade_line(currency="USD"), rules, clearing_accounts=CLEARING_ACCOUNTS)

    assert_trade_queued(result, "currency-not-allowed", "broker-trade")


@pytest.mark.parametrize("through", ["rule", "split", "knn"])
def test_only_a_trade_rule_reaches_a_clearing_account(tmp_path: Path, through: str) -> None:
    tables = {
        "rule": [rule("memo", pattern=MARKET_PATTERN, target=CLEARING)],
        "split": [split_rule("memo", (CLEARING, None))],
        "knn": [],
    }[through]
    rules = load(tmp_path, *tables)

    result = classify(
        line(MARKET, creditor_id=CREDITOR),
        rules,
        knn=accepted(CLEARING) if through == "knn" else None,
        clearing_accounts=CLEARING_ACCOUNTS,
    )

    assert_queued(result, "clearing-account", *([] if through == "knn" else ["memo"]))


# --- (8) the fields of a mined rule ---------------------------------------------------

MINED = r"""
version = 1

[[rule]]
id = "mined-0007"
source = "Aktiva:Bank:Girokonto"
sign = "out"
match = { pattern = "^ZETA MARKT(?!\\w)" }
target = "Ausgaben:Lebensmittel"
auto = true
created-by = "mined"
mined_cutoff = 2025-03-31
held_out = { coverage = 40, correct = 39 }
"""


def test_a_mined_rule_loads_with_its_fields(tmp_path: Path) -> None:
    module = rules_module()

    (mined,) = module.load(write(tmp_path, MINED)).rules

    assert mined.id == "mined-0007"
    assert (mined.source, mined.sign, mined.target) == (GIRO, "out", LEBENSMITTEL)
    assert mined.created_by == "mined"
    assert mined.auto is True
    assert mined.mined_cutoff == datetime.date(2025, 3, 31)
    assert (mined.held_out.coverage, mined.held_out.correct) == (40, 39)
    assert mined.pattern.matches("ZETA MARKT FILIALE")


# The example of the module docstring and of architecture chapter 5.
EXAMPLE = r"""
version = 1
ambiguity_flags = ["AMAZON", "PAYPAL"]            # tier 3; [A-Z0-9]+ words

[[rule]]
id = "rewe"                                       # unique, [a-z0-9][a-z0-9-]*
source = "Aktiva:Bank:Girokonto"                  # optional for user rules; colon form
sign = "out"                                      # optional: out | in
match = { pattern = "^REWE(?!\\w)" }              # tier 4
target = "Ausgaben:Lebensmittel"                  # colon form, as in the ledger
priority = 0                                      # optional int; orders within a tier only
auto = true                                       # optional; default true
created-by = "user"                               # user | mined | llm

[[rule]]
id = "versicherung-bundle"
match = { creditor_id = "DE98ZZZ09999999999" }
splits = [
  { account = "Ausgaben:Versicherung:Haftpflicht", type = "fixed", cents = 1250 },
  { account = "Ausgaben:Versicherung:Hausrat", type = "remainder" },
]

[[rule]]
id = "broker-trade"
kind = "trade"
source = "Aktiva:Broker:Verrechnung"              # required: one settlement source
match = { pattern = "^WERTPAPIERKAUF(?!\\w)" }    # pattern only; no target, no splits
"""


def test_the_documented_example_loads_with_its_defaults(tmp_path: Path) -> None:
    module = rules_module()

    rules = module.load(write(tmp_path, EXAMPLE))

    first, second, third = rules.rules
    assert (first.id, second.id, third.id) == ("rewe", "versicherung-bundle", "broker-trade")
    assert (second.priority, second.auto, second.created_by) == (0, True, "user")
    assert (second.source, second.sign, second.target) == (None, None, None)
    assert [part.cents for part in second.splits] == [1250, None]
    assert (third.kind, third.source) == ("trade", BROKER)
    assert rules.flags.matches("PAYPAL .VENDORX")
    assert not rules.flags.matches("PAYPALX")


def test_nothing_personal_is_in_a_repr(tmp_path: Path) -> None:
    module = rules_module()
    rules = module.load(write(tmp_path, EXAMPLE))
    row = line("VERSICHERUNG GEHEIM", creditor_id=CREDITOR)
    result = classify(row, rules)
    assert result.postings

    shown = repr(rules) + repr(row) + repr(result) + repr(result.postings)

    for private in (CREDITOR, "GEHEIM", "Versicherung", "Aktiva", "REWE", "4000", "1250"):
        assert private not in shown

    split = classify(line("VERSICHERUNG", creditor_id=CREDITOR, currency="CHF"), rules)
    table = rule("memo", pattern=MARKET_PATTERN, target=NUR_USD)
    single = classify(line(MARKET), load(tmp_path, table))
    assert split.discarded.postings
    assert single.discarded.account
    shown = repr(split) + repr(single)
    assert shown.count("Discarded(") == 2
    assert not any(private in shown for private in ("Versicherung", "Aktiva", "1250", "Nur"))


# --- (9) the file is private ----------------------------------------------------------

# Not TOML: a refusal that mentions TOML would show that the file was parsed.
UNPARSEABLE = f"{PRIVATE_NAME} {CREDITOR} ["


def assert_refused_unread(message: str, reason: str) -> None:
    assert "the rules file" in message
    assert reason in message
    assert "TOML" not in message
    assert PRIVATE_NAME not in message
    assert CREDITOR not in message


def test_a_private_file_of_the_user_loads(tmp_path: Path) -> None:
    module = rules_module()

    assert module.load(write(tmp_path, "version = 1\n", 0o600)).rules == ()


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o620, 0o601])
def test_a_file_others_have_a_permission_on_is_refused(tmp_path: Path, mode: int) -> None:
    message = refusal(write(tmp_path, UNPARSEABLE, mode))

    assert_refused_unread(message, "not private")


def test_a_directory_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "rules.toml"
    path.mkdir(mode=0o700)

    assert_refused_unread(refusal(path), "not a regular file")


def test_a_fifo_is_refused_without_waiting_for_a_writer(tmp_path: Path) -> None:
    path = tmp_path / "rules.toml"
    os.mkfifo(path, 0o600)

    assert_refused_unread(refusal(path), "not a regular file")


def test_a_file_of_another_user_is_refused(tmp_path: Path) -> None:
    path = write(tmp_path, UNPARSEABLE)

    message = refusal(path, owner_of=lambda info: os.getuid() + 1)

    assert_refused_unread(message, "another user")


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    assert "cannot read the rules file" in refusal(tmp_path / "rules.toml")


def test_the_default_file_is_beside_the_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = rules_module()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "autobook").mkdir()
    write(tmp_path / "autobook", MINED)

    assert module.default_path() == tmp_path / "autobook" / "rules.toml"
    assert [r.id for r in module.load().rules] == ["mined-0007"]
