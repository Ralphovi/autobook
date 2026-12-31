"""The review file: the renderer over typed rows, and ``autobook review-file``.

Proposal 0005 section 12, the review-file specification
(``docs/design/specs/review-file/v1.md``) and architecture chapter 5 (*Review file*).
The renderer is driven with synthetic typed rows, the command with a synthetic staging
store in ``tmp_path``, read back with the standard library's ``sqlite3``. Everything is
invented.

The names the renderer adds are imported inside test bodies, never at module level or in
a fixture, so that a missing one fails a test and not the collection.
"""

from __future__ import annotations

import dataclasses
import datetime
import importlib
import itertools
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

REVIEW_ID = "01JZA1B2C3D4E5F6G7H8J9K0MN"
GIRO = "Aktiva:Bank:Girokonto"
POUNDS = "Aktiva:Bank:Pfundkonto"
BROKER = "Aktiva:Broker:Verrechnung"


def _module() -> Any:
    return importlib.import_module("autobook.pipeline.review_file")


def _pid(tail: str) -> str:
    """A synthetic proposal ID ending in ``tail``."""
    return "AB-" + "01JZ8N3Q4R5S6T7V8W9X0Y1Z2A"[: 26 - len(tail)] + tail


def _fp(start: str) -> str:
    """A synthetic review fingerprint beginning with ``start``."""
    return (start + "0" * 64)[:64]


def _day(day: int, month: int = 7) -> datetime.date:
    return datetime.date(2026, month, day)


def _passed() -> Any:
    return _module().Gates(batch=True, fx_leg=True, auto=True, unambiguous=True, unqueued=True)


def _row(tail: str, **fields: Any) -> Any:
    """A row that every gate passed and that the pre-mark function writes ``a``, but for
    what ``fields`` changes."""
    values: dict[str, Any] = {
        "proposal_id": _pid(tail),
        "date": _day(14),
        "amount": -4290,
        "currency": "EUR",
        "source_account": GIRO,
        "description": "REWE SAGT DANKE",
        "destination": "Ausgaben:Lebensmittel",
        "method": "rule",
        "rule_id": "lebensmittel",
        "gates": _passed(),
        "multi_currency": False,
    }
    values.update(fields)
    return _module().ReviewRow(**values)


def _render(*rows: Any) -> Any:
    return _module().write_review_file(REVIEW_ID, rows)


def _block(review: Any, tail: str) -> list[str]:
    """The lines of one row, the comments above it included: a comment as written, a row,
    candidate or posting line with single spaces."""
    row_id = review.row_ids[_pid(tail)]
    lines = [
        line if line.startswith("#") else " ".join(line.split())
        for line in review.text.splitlines()[2:]
    ]
    own = [n for n, line in enumerate(lines) if re.match(rf"{row_id}[ .]", line)]
    first, last = own[0], own[-1]
    while first and lines[first - 1].startswith("#"):
        first -= 1
    return lines[first : last + 1]


def _status(review: Any, tail: str) -> str:
    row_id = review.row_ids[_pid(tail)]
    (line,) = [ln for ln in review.text.splitlines() if ln.startswith(f"{row_id} ")]
    return str(line.split()[1])


# --- (1) the golden file ------------------------------------------------------------------

GOLDEN = """\
# autobook-review 01JZA1B2C3D4E5F6G7H8J9K0MN
# id      st  date        amount      account                            description
#   rule lebensmittel
#   doc 4711
AAAAA1    a   2026-07-14  -42,90 EUR  Ausgaben:Lebensmittel              REWE SAGT DANKE
#   knn: Ausgaben:Freizeit .81 | Ausgaben:Haushalt .07
BBBBB2    a   2026-07-16  -18,50 EUR  Ausgaben:Freizeit                  KLETTERHALLE NORD
#   rule versicherung
CCCCC3    a   2026-07-18  -89,00 EUR  (split)                            HUK-COBURG
CCCCC3.0  >               -89,00 EUR  Aktiva:Bank:Girokonto
CCCCC3.1  >                12,50 EUR  Ausgaben:Versicherung:Haftpflicht
CCCCC3.2  >                76,50 EUR  Ausgaben:Versicherung:Hausrat
#   queued: confidence under threshold
DDDDD4    ?   2026-07-19  -12,00 EUR  (none)                             MUSTERMARKT
#   llm
EEEEE5    ?   2026-07-20   -9,05 EUR  Ausgaben:Sonstiges                 NEUER LADEN
#   rule gehalt
FFFFF6    a   2026-07-21  100,00 GBP  Einnahmen:Gehalt                   MUSTER GEHALT
"""


def _golden_rows() -> list[Any]:
    review_file = _module()
    passed = _passed()
    return [
        _row("AAAAA1", doc_id=4711),
        _row(
            "BBBBB2",
            date=_day(16),
            amount=-1850,
            description="KLETTERHALLE NORD",
            destination="Ausgaben:Freizeit",
            method="knn",
            rule_id=None,
            knn=(("Ausgaben:Freizeit", 0.81), ("Ausgaben:Haushalt", 0.07)),
        ),
        _row(
            "CCCCC3",
            date=_day(18),
            amount=-8900,
            description="HUK-COBURG",
            destination=None,
            rule_id="versicherung",
            splits=(
                review_file.Posting("Ausgaben:Versicherung:Haftpflicht", 1250, "EUR"),
                review_file.Posting("Ausgaben:Versicherung:Hausrat", 7650, "EUR"),
            ),
        ),
        _row(
            "DDDDD4",
            date=_day(19),
            amount=-1200,
            description="MUSTERMARKT",
            destination=None,
            method=None,
            rule_id=None,
            queue_reason="confidence under threshold",
            gates=review_file.Gates(
                batch=passed.batch, fx_leg=True, auto=True, unambiguous=True, unqueued=False
            ),
        ),
        _row(
            "EEEEE5",
            date=_day(20),
            amount=-905,
            description="NEUER LADEN",
            destination="Ausgaben:Sonstiges",
            method="llm",
            rule_id=None,
        ),
        _row(
            "FFFFF6",
            date=_day(21),
            amount=10000,
            currency="GBP",
            source_account=POUNDS,
            description="MUSTER GEHALT",
            destination="Einnahmen:Gehalt",
            rule_id="gehalt",
        ),
    ]


def test_a_typed_batch_renders_the_golden_file() -> None:
    rows = _golden_rows()
    review = _render(*rows)
    assert review.text.encode("utf-8") == GOLDEN.encode("utf-8")
    # Deterministic, and in the pending queue's order whatever order the rows come in.
    assert _render(*reversed(rows)).text == review.text
    assert review.row_ids == {row.proposal_id: row.proposal_id[-6:] for row in rows}
    assert review.gate_results == {row.proposal_id: [] for row in rows}
    assert review.baselines == {}


def test_row_ids_are_lengthened_until_they_tell_the_rows_apart() -> None:
    review = _render(_row("A0XXXXXX"), _row("B0XXXXXX"), _row("YYYYYY"))
    assert sorted(review.row_ids.values()) == ["9XYYYYYY", "A0XXXXXX", "B0XXXXXX"]
    # And by no more than that: here a seventh character is enough (C308).
    review = _render(_row("8KHPV4Y"), _row("AKHPV4Y"), _row("PNQBYZB"))
    assert sorted(review.row_ids.values()) == ["8KHPV4Y", "AKHPV4Y", "PNQBYZB"]


def test_one_millisecond_of_proposal_ids_gets_distinct_row_ids() -> None:
    # Consecutive IDs of one millisecond differ in their last characters only.
    review = _render(_row("ZZZZY"), _row("ZZZZZ"))
    assert len(set(review.row_ids.values())) == 2


# --- (2) a row that failed a gate is never `a` --------------------------------------------


def test_the_passing_row_is_pre_marked() -> None:
    assert _status(_render(_row("AAAAA1")), "AAAAA1") == "a"


@pytest.mark.parametrize(
    "failure",
    [
        "queued",
        "queue_reason",
        "batch",
        "auto_false",
        "ambiguous",
        "llm",
        "destination_is_source",
        "split_to_source",
        "fx_held",
        "fx_leg",
        "fx_legs_alone",
        "no_gates",
        "no_method",
        "no_destination",
        "empty_destination",
        "empty_split_account",
        "knn_split",
        "destination_with_space",
        "destination_with_newline",
        "split_account_with_space",
        "source_with_space",
        "knn_candidate_with_tab",
        "currency_with_space",
        "destination_reads_none",
        "destination_reads_split",
        "destination_reads_orphaned",
        "split_account_reads_split",
        "source_reads_none",
        "currencies_unknown",
        "multi_currency",
        "out_of_scope",
        "fx_ground",
        "trade_match",
        "trade_queued",
        "trade_line",
        "settlement_evidence",
        "settlement_screen_on_the_confirmed_line",
        "paused",
        "skipped",
        "unverified",
        "applied",
    ],
)
def test_a_row_that_failed_a_gate_is_never_pre_marked(failure: str) -> None:
    review_file = _module()

    def gates(**changed: bool) -> Any:
        values = dict.fromkeys(("batch", "fx_leg", "auto", "unambiguous", "unqueued"), True)
        return review_file.Gates(**(values | changed))

    searched = review_file.Candidate(
        kind="m",
        date=_day(13),
        entries=(review_file.Entry("the entry", _fp("2c")),),
        amount=-4290,
        currency="EUR",
        account="Ausgaben:Lebensmittel",
    )

    changes: dict[str, dict[str, Any]] = {
        "queued": {"gates": gates(unqueued=False)},
        "queue_reason": {"queue_reason": "pending transfer"},
        "batch": {"gates": gates(batch=False)},
        "auto_false": {"gates": gates(auto=False)},
        "ambiguous": {"gates": gates(unambiguous=False)},
        "llm": {"method": "llm"},
        "destination_is_source": {"destination": GIRO},
        "split_to_source": {
            "destination": None,
            "splits": (review_file.Posting(GIRO, 4290, "EUR"),),
        },
        "fx_held": {
            "out_of_scope": True,
            "gates": gates(fx_leg=False),
            "fx_legs": (review_file.FxLeg(POUNDS, "GBP", "held back"),),
        },
        "fx_leg": {"gates": gates(fx_leg=False)},
        # A held leg, though every boolean gate says passed (#260).
        "fx_legs_alone": {"fx_legs": (review_file.FxLeg(POUNDS, "GBP", "held back"),)},
        "no_gates": {"gates": review_file.Gates()},
        "no_method": {"method": None},
        "no_destination": {"destination": None},
        # Shown as `(none)`: `a` there would approve no account.
        "empty_destination": {"destination": ""},
        "empty_split_account": {
            "destination": None,
            "splits": (
                review_file.Posting("", 2000, "EUR"),
                review_file.Posting("Ausgaben:Haushalt", 2290, "EUR"),
            ),
        },
        # Splits are rules-tier only (AGENTS.md, *Classifier*).
        "knn_split": {
            "method": "knn",
            "rule_id": None,
            "destination": None,
            "splits": (
                review_file.Posting("Ausgaben:Lebensmittel", 2000, "EUR"),
                review_file.Posting("Ausgaben:Haushalt", 2290, "EUR"),
            ),
        },
        # Escaping would show another account than the one proposed.
        "destination_with_space": {"destination": "Ausgaben:Foo Bar"},
        "destination_with_newline": {"destination": "Ausgaben:Foo\nBar"},
        "split_account_with_space": {
            "destination": None,
            "splits": (
                review_file.Posting("Ausgaben:Foo Bar", 2000, "EUR"),
                review_file.Posting("Ausgaben:Haushalt", 2290, "EUR"),
            ),
        },
        "source_with_space": {"source_account": "Aktiva:Bank:Giro Konto"},
        "knn_candidate_with_tab": {
            "method": "knn",
            "rule_id": None,
            "knn": (("Ausgaben:Leb\tensmittel", 0.9),),
        },
        # Escaping would show another currency than the one recorded.
        "currency_with_space": {"currency": "EU R"},
        # An account that reads as one of the account column's placeholders.
        "destination_reads_none": {"destination": "(none)"},
        "destination_reads_split": {"destination": "(split)"},
        "destination_reads_orphaned": {"destination": "(orphaned match)"},
        "split_account_reads_split": {
            "destination": None,
            "splits": (
                review_file.Posting("(split)", 2000, "EUR"),
                review_file.Posting("Ausgaben:Haushalt", 2290, "EUR"),
            ),
        },
        "source_reads_none": {"source_account": "(none)"},
        "currencies_unknown": {"multi_currency": None},
        "multi_currency": {"multi_currency": True},
        # Each of these alone, on a row that is otherwise `a`.
        "out_of_scope": {"out_of_scope": True},
        "fx_ground": {"fx_ground": True},
        "trade_match": {"trade_match": True},
        "trade_queued": {"trade_queued": True},
        "trade_line": {"clearing_destination": "Aktiva:Broker:Clearing"},
        "settlement_evidence": {"deferring_evidence": True},
        # Settlement evidence shown on the line of a `search` match that `a` would
        # otherwise confirm, the row not flagged as deferring an assertion.
        "settlement_screen_on_the_confirmed_line": {
            "match": review_file.Match("the entry", "search"),
            "candidates": (searched,),
            "screens": (review_file.Screen("settlement", GIRO, searched.entries),),
        },
        "paused": {"paused": True},
        "skipped": {"status": "skipped"},
        "unverified": {"status": "unverified"},
        "applied": {"status": "applied"},
    }
    row = _row("AAAAA1", **changes[failure])
    assert not review_file.may_premark(row)
    assert _status(_render(row), "AAAAA1") == "?"


def test_a_only_where_every_gate_field_says_passed() -> None:
    review_file = _module()
    seen = set()
    for *values, single, method, destination, split in itertools.product(
        *[(True, False, None)] * 5,
        (False, True, None),  # multi_currency: False is the gate passed
        ("rule", "knn", "llm", None),
        # Only the first is named, elsewhere and shown as it is.
        ("Ausgaben:Lebensmittel", GIRO, None, "", "Ausgaben:Foo Bar", "(none)"),
        (False, True),  # the destination as one account, or as a split's first posting
    ):
        place: dict[str, Any] = {"destination": destination}
        if split:
            place = {
                "destination": None,
                "splits": (
                    review_file.Posting(destination or "", 2000, "EUR"),
                    review_file.Posting("Ausgaben:Haushalt", 2290, "EUR"),
                ),
            }
        row = _row(
            "AAAAA1",
            gates=review_file.Gates(*values),
            multi_currency=single,
            method=method,
            **place,
        )
        expected = (
            all(value is True for value in values)
            and single is False
            and method in ("rule", "knn")
            and destination == "Ausgaben:Lebensmittel"
            and (not split or method == "rule")
        )
        assert review_file.may_premark(row) is expected, (values, single, method, place)
        seen.add(expected)
        assert _status(_render(row), "AAAAA1") == ("a" if expected else "?")
    assert seen == {True, False}


# --- (3) candidate lines and the special rows ---------------------------------------------


def _special_rows() -> list[Any]:
    """One synthetic batch holding every kind of row the specification adds."""
    review_file = _module()
    entry = review_file.Entry
    candidate = review_file.Candidate
    posting = review_file.Posting
    screen = review_file.Screen

    def one(start: str, **fields: Any) -> Any:
        values: dict[str, Any] = {
            "kind": "m",
            "date": _day(13),
            "entries": (entry(_fp(start), _fp(start)),),
            "amount": -4290,
            "currency": "EUR",
            "account": "Ausgaben:Lebensmittel",
            "narration": "Mustermarkt",
        }
        return candidate(**(values | fields))

    def exact(account: str, *lines: Any) -> Any:
        return screen("exact", account, tuple(e for line in lines for e in line.entries))

    evidence = one(
        "e1",
        kind="e",
        amount=-150,
        account="Ausgaben:Gebuehren",
        narration="Entgelt",
        unrelated=True,
    )
    split = one(
        "d0",
        account=None,
        fx_offered=True,
        narration="Uebertrag Pfund",
        postings=(posting(GIRO, -4290, "EUR"), posting(POUNDS, 3700, "GBP")),
    )
    chosen = one("2c")
    other = one("8a", date=_day(12), account="Ausgaben:Freizeit", narration="Zeta Markt")
    held_entry = one("3b", entries=(entry(_fp("3b"), _fp("3b"), count=2),))
    searched = one("5e")
    # The gate holds the postings of the rule that decides the row.
    excluded = {
        "out_of_scope": True,
        "destination": POUNDS,
        "fx_legs": (review_file.FxLeg(POUNDS, "EUR", "FX leg"),),
    }
    return [
        # orphan
        _row(
            "RPHAN2",
            status="approved",
            orphaned=True,
            match=review_file.Match("the old entry", "chosen"),
            candidates=(chosen,),
            screens=(exact(GIRO, chosen),),
        ),
        # no_create: FX-held, two legs shown, with deferring settlement evidence.
        _row(
            "FXHED3",
            source_account=BROKER,
            out_of_scope=True,
            destination=POUNDS,
            method=None,
            rule_id=None,
            gates=review_file.Gates(batch=True, fx_leg=False),
            fx_legs=(
                review_file.FxLeg(POUNDS, "GBP", "held back"),
                review_file.FxLeg("Aktiva:Bank:Dollarkonto", "USD", "possible FX leg"),
            ),
            deferring_evidence=True,
            candidates=(evidence,),
            screens=(exact(BROKER), screen("settlement", BROKER, evidence.entries)),
        ),
        # no_create: rule-excluded, with the same evidence.
        _row(
            "XCDED1",
            source_account=BROKER,
            deferring_evidence=True,
            candidates=(evidence,),
            screens=(exact(BROKER), screen("settlement", BROKER, evidence.entries)),
            **excluded,
        ),
        # no_create: held back until its build step, so there is no gate result to show.
        _row("STEPS2", out_of_scope=True, method=None, rule_id=None),
        # no_create_multi: rule-excluded, with a chosen match an identical entry shares the
        # line of.
        _row(
            "MANY04",
            status="approved",
            multi_currency=True,
            match=review_file.Match(_fp("3b"), "chosen"),
            candidates=(held_entry,),
            screens=(exact(GIRO, held_entry),),
            **excluded,
        ),
        # full: a line of a multi-currency source, its chosen match written again.
        _row(
            "MC24QR",
            status="approved",
            multi_currency=True,
            match=review_file.Match(_fp("d0"), "chosen"),
            candidates=(split, other),
            screens=(exact(GIRO, split, other),),
        ),
        # full: the same, with an identical entry on the line of the match.
        _row(
            "MC32QQ",
            status="approved",
            multi_currency=True,
            match=review_file.Match(_fp("3b"), "chosen"),
            candidates=(held_entry, other),
            screens=(exact(GIRO, held_entry, other),),
        ),
        # full: a trade line's automatic match, never pre-marked.
        _row(
            "TRADE5",
            source_account=BROKER,
            destination=None,
            clearing_destination="Aktiva:Broker:Clearing",
            trade_match=True,
            match=review_file.Match(_fp("5e"), "search"),
            deferring_evidence=True,
            candidates=(one("5e", unrelated=True),),
            screens=(
                exact(BROKER, searched),
                screen("settlement", BROKER, searched.entries),
            ),
        ),
        # full: deferring settlement evidence, an earlier judgement shown again.
        _row(
            "EVDNC6",
            source_account=BROKER,
            deferring_evidence=True,
            candidates=(evidence,),
            screens=(exact(BROKER), screen("settlement", BROKER, evidence.entries)),
        ),
        # fx_confirmation
        _row(
            "FXCNF7",
            destination=None,
            method=None,
            candidates=(split,),
            screens=(exact(GIRO, split),),
        ),
        # no_chosen_match, with a chosen match written again on its line.
        _row(
            "RECRD8",
            status="approved",
            match=review_file.Match(_fp("2c"), "chosen"),
            candidates=(chosen, other),
            screens=(exact(GIRO, chosen, other),),
        ),
        # paused by another row's orphaned claim.
        _row("PAWSE9", paused=True),
    ]


def test_each_offer_and_what_the_review_records_for_it() -> None:
    review = _render(*_special_rows())
    offers = {pid[-6:]: offer for pid, offer in review.offers.items()}
    assert offers == {
        "RPHAN2": "orphan",
        "FXHED3": "no_create",
        "XCDED1": "no_create",
        "STEPS2": "no_create",
        "MANY04": "no_create_multi",
        "MC24QR": "full",
        "MC32QQ": "full",
        "TRADE5": "full",
        "EVDNC6": "full",
        "FXCNF7": "fx_confirmation",
        "RECRD8": "no_chosen_match",
        "PAWSE9": "no_chosen_match",
    }
    records = {pid[-6:]: record for pid, record in review.baselines.items()}
    # R3 keys rows with lines, a screen baseline or another offer: not the paused row.
    assert sorted(records) == sorted(set(offers) - {"PAWSE9"})
    assert {tail: record["offer"] for tail, record in records.items()} == {
        tail: offers[tail] for tail in records
    }
    assert all(r["approved"] is None and r["unrelated"] is None for r in records.values())

    fx = records["FXCNF7"]
    assert fx["lines"] == [
        {
            "id": "md00000000000",
            "date": "2026-07-13",
            "amount_cents": -4290,
            "currency": "EUR",
            "account": None,
            "postings": [
                {
                    "account": ["Aktiva", "Bank", "Girokonto"],
                    "currency": "EUR",
                    "amount_cents": -4290,
                },
                {
                    "account": ["Aktiva", "Bank", "Pfundkonto"],
                    "currency": "GBP",
                    "amount_cents": 3700,
                },
            ],
            "fx_offered": True,
            "entries": [{"identity": _fp("d0"), "fingerprint": _fp("d0"), "count": 1}],
        }
    ]
    assert fx["shown"] == {
        "exact": [
            {
                "account": ["Aktiva", "Bank", "Girokonto"],
                "entries": [{"identity": _fp("d0"), "fingerprint": _fp("d0"), "count": 1}],
            }
        ]
    }
    broker = ["Aktiva", "Broker", "Verrechnung"]
    assert records["FXHED3"]["shown"]["exact"] == [  # empty is not none
        {"account": broker, "entries": []}
    ]
    trade = records["TRADE5"]
    found = [{"identity": _fp("5e"), "fingerprint": _fp("5e"), "count": 1}]
    assert [(line["id"], line["entries"]) for line in trade["lines"]] == [
        ("m5e0000000000", found)
    ]
    searched = [{"account": broker, "entries": found}]
    assert trade["shown"] == {"exact": searched, "settlement": searched}

    held = {tail: record["held_match"] for tail, record in records.items()}
    assert held["RECRD8"] == {"line": "m2c0000000000", "match_source": "chosen"}
    assert held["MC24QR"] == {"line": "md00000000000", "match_source": "chosen"}
    assert held["TRADE5"] == {"line": "m5e0000000000", "match_source": "search"}
    assert held["MANY04"] == {
        "line": None,
        "match_source": "chosen",
        "entry": _fp("3b"),
        "fingerprint": _fp("3b"),
        "count": 2,
    }
    assert held["MC32QQ"] == held["MANY04"]
    assert held["RPHAN2"] is None
    assert records["RPHAN2"]["orphaned_claim"] == "the old entry"
    assert {r["orphaned_claim"] for t, r in records.items() if t != "RPHAN2"} == {None}

    legs = review.gate_results[_pid("FXHED3")]
    assert legs == [
        {
            "account": ["Aktiva", "Bank", "Pfundkonto"],
            "currency": "GBP",
            "result": "held back",
        },
        {
            "account": ["Aktiva", "Bank", "Dollarkonto"],
            "currency": "USD",
            "result": "possible FX leg",
        },
    ]
    assert {t[-6:] for t, r in review.gate_results.items() if r} == {
        "FXHED3",
        "XCDED1",
        "MANY04",
    }
    json.dumps([review.baselines, review.gate_results], allow_nan=False)


def test_candidate_lines_and_comments_of_the_special_rows() -> None:
    review = _render(*_special_rows())
    assert not [t for t in review.row_ids.values() if _status(review, t) == "a"]

    assert _block(review, "RPHAN2") == [
        "#   rule lebensmittel",
        "RPHAN2 ? 2026-07-14 -42,90 EUR (orphaned match) REWE SAGT DANKE",
        "RPHAN2.m2c0000000000 - 2026-07-13 -42,90 EUR Ausgaben:Lebensmittel Mustermarkt",
    ]
    # An FX-held row shows its gate result; its judged evidence is written `u` again.
    assert _block(review, "FXHED3") == [
        "#   out of scope (Aktiva:Bank:Pfundkonto GBP: held back; "
        "Aktiva:Bank:Dollarkonto USD: possible FX leg): no create",
        "FXHED3 ? 2026-07-14 -42,90 EUR Aktiva:Bank:Pfundkonto REWE SAGT DANKE",
        "FXHED3.ee10000000000 u 2026-07-13 -1,50 EUR Ausgaben:Gebuehren Entgelt",
    ]
    # A rule-excluded row names the rule, and shows the result for its postings.
    no_create = "#   out of scope (Aktiva:Bank:Pfundkonto EUR: FX leg): no create"
    assert _block(review, "XCDED1")[:3] == [
        "#   rule lebensmittel",
        no_create,
        "XCDED1 ? 2026-07-14 -42,90 EUR Aktiva:Bank:Pfundkonto REWE SAGT DANKE",
    ]
    assert _block(review, "STEPS2") == [
        "#   out of scope: no create",
        "STEPS2 ? 2026-07-14 -42,90 EUR Ausgaben:Lebensmittel REWE SAGT DANKE",
    ]
    # A held match: no `m`, the two comments, the no-create one directly above.
    kept = (
        "#   match kept, not marked: an identical entry shares its line; to withdraw the "
        "match, remove the copy and review again"
    )
    assert _block(review, "MANY04") == [
        "#   rule lebensmittel",
        kept,
        no_create,
        "MANY04 ? 2026-07-14 -42,90 EUR Aktiva:Bank:Pfundkonto REWE SAGT DANKE",
        "#   2 identical entries",
        "MANY04.m3b0000000000 - 2026-07-13 -42,90 EUR Ausgaben:Lebensmittel Mustermarkt",
    ]
    # On a line of a multi-currency source that offers a create: the chosen match again, and
    # then the match that is held.
    assert _block(review, "MC24QR") == [
        "#   rule lebensmittel",
        "MC24QR ? 2026-07-14 -42,90 EUR Ausgaben:Lebensmittel REWE SAGT DANKE",
        "MC24QR.m8a0000000000 - 2026-07-12 -42,90 EUR Ausgaben:Freizeit Zeta Markt",
        "MC24QR.md00000000000 m 2026-07-13 -42,90 EUR (split) Uebertrag Pfund",
        "MC24QR.md00000000000.0 > -42,90 EUR Aktiva:Bank:Girokonto",
        "MC24QR.md00000000000.1 > 37,00 GBP Aktiva:Bank:Pfundkonto",
    ]
    assert _block(review, "MC32QQ") == [
        "#   rule lebensmittel",
        kept,
        "MC32QQ ? 2026-07-14 -42,90 EUR Ausgaben:Lebensmittel REWE SAGT DANKE",
        "MC32QQ.m8a0000000000 - 2026-07-12 -42,90 EUR Ausgaben:Freizeit Zeta Markt",
        "#   2 identical entries",
        "MC32QQ.m3b0000000000 - 2026-07-13 -42,90 EUR Ausgaben:Lebensmittel Mustermarkt",
    ]
    # A trade line: its clearing destination fixed, `-` on the proposed match's line.
    assert _block(review, "TRADE5") == [
        "#   rule lebensmittel",
        "#   trade line: the clearing account is fixed",
        "TRADE5 ? 2026-07-14 -42,90 EUR Aktiva:Broker:Clearing REWE SAGT DANKE",
        "TRADE5.m5e0000000000 - 2026-07-13 -42,90 EUR Ausgaben:Lebensmittel Mustermarkt",
    ]
    # The evidence-only "unrelated" decision: its line takes `u`.
    assert _block(review, "EVDNC6")[-1] == (
        "EVDNC6.ee10000000000 u 2026-07-13 -1,50 EUR Ausgaben:Gebuehren Entgelt"
    )
    assert _block(review, "FXCNF7") == [
        "FXCNF7 ? 2026-07-14 -42,90 EUR (none) REWE SAGT DANKE",
        "FXCNF7.md00000000000 - 2026-07-13 -42,90 EUR (split) Uebertrag Pfund",
        "FXCNF7.md00000000000.0 > -42,90 EUR Aktiva:Bank:Girokonto",
        "FXCNF7.md00000000000.1 > 37,00 GBP Aktiva:Bank:Pfundkonto",
    ]
    # `m` only on the recorded match's line.
    assert _block(review, "RECRD8") == [
        "#   rule lebensmittel",
        "RECRD8 ? 2026-07-14 -42,90 EUR Ausgaben:Lebensmittel REWE SAGT DANKE",
        "RECRD8.m8a0000000000 - 2026-07-12 -42,90 EUR Ausgaben:Freizeit Zeta Markt",
        "RECRD8.m2c0000000000 m 2026-07-13 -42,90 EUR Ausgaben:Lebensmittel Mustermarkt",
    ]
    assert _block(review, "PAWSE9")[:2] == [
        "#   rule lebensmittel",
        "#   matching is paused in this account: a matched entry changed",
    ]


def _matched(status: str, source: str, **fields: Any) -> Any:
    review_file = _module()
    line = review_file.Candidate(
        kind="m",
        date=_day(13),
        entries=(review_file.Entry("the entry", _fp("2c")),),
        amount=-4290,
        currency="EUR",
        account="Ausgaben:Lebensmittel",
        unrelated=True,
    )
    return _row(
        "AAAAA1",
        status=status,
        match=review_file.Match("the entry", source),
        candidates=(line,),
        **fields,
    )


@pytest.mark.parametrize(
    ("status", "source", "mark", "held"),
    [
        ("approved", "chosen", "m", "chosen"),
        ("approved", "rebound", "m", "rebound"),
        ("unverified", "chosen", "m", "chosen"),
        ("unverified", "rebound", "m", "rebound"),
        ("pending", "chosen", "-", None),
        ("applied", "chosen", "-", None),
        ("applied", "rebound", "-", None),
        ("approved", "search", "-", "search"),
    ],
)
def test_m_is_pre_marked_only_for_a_recorded_chosen_or_rebound_match(
    status: str, source: str, mark: str, held: str | None
) -> None:
    expected = None if held is None else {"line": "m2c0000000000", "match_source": held}
    for multi_currency, offer in ((False, "no_chosen_match"), (True, "full")):
        review = _render(_matched(status, source, multi_currency=multi_currency))
        assert _block(review, "AAAAA1")[-1].split()[1] == mark
        record = review.baselines[_pid("AAAAA1")]
        assert (record["offer"], record["held_match"]) == (offer, expected)


def test_a_search_match_alone_on_its_line_is_pre_marked_a() -> None:
    # The spec's E6, b8d1c4: `a` confirms the match its `held_match` names (C116).
    review = _render(_matched("pending", "search"))
    assert _status(review, "AAAAA1") == "a"
    # A create over an entry the file shows is never pre-marked.
    review_file = _module()
    line = _matched("pending", "search").candidates[0]
    unmatched = _row("AAAAA1", candidates=(line,))
    assert not review_file.may_premark(unmatched)
    # Nor is an `a` that `decide` refuses: the entry has a copy, or another row claims it.
    row = _matched("pending", "search")
    held = frozenset((entry.identity, entry.fingerprint) for entry in line.entries)
    assert not review_file.may_premark(dataclasses.replace(row, copied=held))
    assert not review_file.may_premark(dataclasses.replace(row, claimed=held))
    # Nor with an identical copy, which stands on the line of the entry (C127).
    twice = dataclasses.replace(line, entries=(dataclasses.replace(line.entries[0], count=2),))
    copied = dataclasses.replace(row, copied=held, candidates=(twice,))
    assert _status(_render(copied), "AAAAA1") == "?"


def test_a_search_match_on_a_line_section_7_offers_stays_for_m() -> None:
    # 0005 section 7: an entry moving two currencies is never matched automatically; the
    # user confirms it with `m`, and `a` is a create over the candidates shown.
    review_file = _module()
    line = review_file.Candidate(
        kind="m",
        date=_day(13),
        entries=(review_file.Entry("the entry", _fp("d0")),),
        amount=-4290,
        currency="EUR",
        account=None,
        postings=(
            review_file.Posting(GIRO, -4290, "EUR"),
            review_file.Posting(POUNDS, 3700, "GBP"),
        ),
        fx_offered=True,
    )
    row = _row("AAAAA1", match=review_file.Match("the entry", "search"), candidates=(line,))
    review = _render(row)
    assert not review_file.may_premark(row)
    assert _status(review, "AAAAA1") == "?"
    assert _block(review, "AAAAA1")[-3].split()[1] == "-"
    record = review.baselines[_pid("AAAAA1")]
    assert record["offer"] == "fx_confirmation"
    assert record["held_match"] is None
    # The user's own `m` on it, seen again on re-review, is still written `m` (R4).
    chosen = _row(
        "AAAAA1",
        status="approved",
        match=review_file.Match("the entry", "chosen"),
        candidates=(line,),
    )
    review = _render(chosen)
    assert _status(review, "AAAAA1") == "?"
    assert _block(review, "AAAAA1")[-3].split()[1] == "m"
    assert review.baselines[_pid("AAAAA1")]["held_match"] == {
        "line": "md00000000000",
        "match_source": "chosen",
    }


def test_a_judged_line_of_shown_settlement_evidence_keeps_its_u() -> None:
    # R5: `decide` takes the judgement lines from the settlement evidence the review
    # records in `shown`, so a `-` written there would end the judgement in force on an
    # unchanged save. The row does not say the evidence defers an assertion.
    review_file = _module()
    entry = review_file.Entry("the fee", _fp("e1"))
    line = review_file.Candidate(
        kind="e",
        date=_day(13),
        entries=(entry,),
        amount=-150,
        currency="EUR",
        account="Ausgaben:Gebuehren",
        unrelated=True,
    )
    row = _row(
        "AAAAA1",
        candidates=(line,),
        screens=(review_file.Screen("settlement", GIRO, (entry,)),),
    )
    assert not row.deferring_evidence
    review = _render(row)
    assert review.offers[_pid("AAAAA1")] == "full"
    assert review.baselines[_pid("AAAAA1")]["shown"]["settlement"][0]["entries"] == [
        {"identity": "the fee", "fingerprint": _fp("e1"), "count": 1}
    ]
    assert _status(review, "AAAAA1") == "?"
    assert _block(review, "AAAAA1")[-1].split()[1] == "u"
    # It moves the row's own account, so it is not the row's other side.
    assert "other side" not in review.text
    # Not judged: written `-`.
    unjudged = _row(
        "AAAAA1",
        candidates=(dataclasses.replace(line, unrelated=False),),
        screens=row.screens,
    )
    assert _block(_render(unjudged), "AAAAA1")[-1].split()[1] == "-"


def _offered_match(**fields: Any) -> Any:
    """A row whose match section 7 only offers, and under it a judged line, as in the spec's
    C239. No command writes a `u` before the trade screens (#127)."""
    review_file = _module()
    fee = review_file.Entry("the fee", _fp("e1"))
    judged = review_file.Candidate(
        kind="e",
        date=_day(13),
        entries=(fee,),
        amount=-150,
        currency="EUR",
        account="Ausgaben:Gebuehren",
        unrelated=True,
    )
    offered = review_file.Candidate(
        kind="m",
        date=_day(14),
        entries=(review_file.Entry("the entry", _fp("d0")),),
        amount=-4290,
        currency="EUR",
        account=POUNDS,
        fx_offered=True,
    )
    return _row(
        "AAAAA1",
        match=review_file.Match("the entry", "search"),
        candidates=(judged, offered),
        screens=(review_file.Screen("settlement", GIRO, (fee,)),),
        **fields,
    )


CLEAR_U = "clear every u under this row first; then "


@pytest.mark.parametrize(
    ("match", "says"),
    [
        (
            "offered",
            f"an entry already in the ledger may be this line: {CLEAR_U}m on {{line}} confirms"
            " it; a books the line again",
        ),
        (
            "with a copy",
            f"the entry this row was matched to ({{line}}) cannot be confirmed now: {CLEAR_U}"
            "remove its copy from the ledger and review again; a needs another account first,"
            " and then books the line again or at most queues this row",
        ),
        (
            "with a copy, and a split",
            f"the entry this row was matched to ({{line}}) cannot be confirmed now: {CLEAR_U}"
            "remove its copy from the ledger and review again; a needs another account first,"
            " and then books the line again or at most queues this row",
        ),
        (
            "beside another",
            f"{CLEAR_U}a confirms {{line}}, the entry this row was matched to",
        ),
    ],
)
def test_the_comment_of_a_match_asks_to_clear_every_u_first(match: str, says: str) -> None:
    # Beside a `u` neither the `a` nor the `m` it names would be taken (R5, R1).
    parts = [("Ausgaben:Lebensmittel", 4000), ("Ausgaben:Haushalt", 290)]
    split = tuple(_module().Posting(account, cents, "EUR") for account, cents in parts)
    row = _offered_match(**({"destination": None, "splits": split} if "split" in match else {}))
    judged, line = row.candidates
    if match != "offered":
        line = dataclasses.replace(line, fx_offered=False)
    lines = [line]
    if "with a copy" in match:
        row = dataclasses.replace(row, copied=frozenset({("the entry", _fp("d0"))}))
    if match == "beside another":
        another = _module().Entry("another", _fp("d1"))
        lines.append(dataclasses.replace(line, entries=(another,)))

    review = _render(dataclasses.replace(row, candidates=(judged, *lines)))

    says = f"#   {says}".format(line=f"{review.row_ids[_pid('AAAAA1')]}.md00000000000")
    block = _block(review, "AAAAA1")
    assert says in block
    assert "u" in [each.split()[1] for each in block]
    cleared = dataclasses.replace(judged, unrelated=False)
    review = _render(dataclasses.replace(row, candidates=(cleared, *lines)))
    assert says.replace(CLEAR_U, "") in _block(review, "AAAAA1")


@pytest.mark.parametrize(
    "fields",
    [{"status": "skipped"}, {"status": "unverified"}, {"out_of_scope": True}],
    ids=["skipped", "unverified", "no create"],
)
def test_only_a_row_that_takes_a_is_told_of_an_offered_match(fields: dict[str, Any]) -> None:
    """R4: on a `pending` or `approved` row whose offer takes `a`."""
    told = "may be this line"
    for status in ("pending", "approved"):
        assert told in _render(_offered_match(status=status)).text
    assert told not in _render(_offered_match(**fields)).text


def test_only_a_row_that_takes_a_is_told_that_it_books_an_entry_again() -> None:
    review_file = _module()
    mine, other = (review_file.Entry(name, _fp(name)) for name in ("aa", "bb"))
    line = review_file.Candidate(
        kind="m",
        date=_day(14),
        entries=(mine,),
        amount=-4290,
        currency="EUR",
        account="Ausgaben:Lebensmittel",
    )
    side = dataclasses.replace(line, kind="e", entries=(other,), amount=-4300)
    screens = tuple(
        review_file.Screen(screen, GIRO, (entry,))
        for screen, entry in (("exact", mine), ("transfer", other))
    )
    unclaimed = frozenset({(mine.identity, mine.fingerprint)})

    for creates in (True, False):
        row = _row(
            "AAAAA1",
            candidates=(line, side),
            screens=screens,
            unclaimed=unclaimed,
            out_of_scope=not creates,
        )
        text = _render(row).text
        for told in ("may be this line", "may be the other side of this line"):
            assert (told in text) == creates


def test_a_match_no_line_stands_for_is_not_marked() -> None:
    # An entry edited so that it no longer passes the predicate, its claim not orphaned.
    review = _render(_row("AAAAA1", status="approved", match=_module().Match("gone", "chosen")))
    assert _status(review, "AAAAA1") == "?"
    assert review.baselines == {}


def test_units_and_a_split_amount_are_written_as_the_specification_says() -> None:
    # The spec's R1 example (C73), and an entry with a commodity posting, held as `units`
    # (C76), that only the searches of two destinations found.
    review_file = _module()
    broker = "Aktiva:Broker:Devisenkonto"
    found_in = ("Aktiva:Bank:Tagesgeld", "Aktiva:Bank:Bausparkonto")
    entry = review_file.Entry(_fp("e5d4c3b2a1f09"), _fp("e5d4c3b2a1f09"))
    for amount, currency, written, destinations, comments in (
        (6300, "USD", "63,00 USD", (), []),
        ("0.125", "ACME", "0,125 ACME", found_in, [f"#   only in {' and '.join(found_in)}"]),
    ):
        line = review_file.Candidate(
            kind="e",
            date=_day(9, 8),
            entries=(entry,),
            amount=None,
            currency=None,
            account=None,
            postings=(
                review_file.Posting(broker, -5000, "GBP"),
                review_file.Posting(broker, amount, currency),
            ),
            narration="Umtausch Pfund Dollar",
            destinations=destinations,
        )
        review = _render(
            _row(
                "AAAAA1",
                source_account=broker,
                multi_currency=True,
                candidates=(line,),
                screens=(review_file.Screen("settlement", broker, (entry,)),),
            )
        )
        block = _block(review, "AAAAA1")
        (row_at,) = [n for n, shown in enumerate(block) if shown.startswith("AAAAA1 ")]
        assert block[row_at + 1 :] == [
            *comments,
            "AAAAA1.ee5d4c3b2a1f0 - 2026-08-09 (split) (split) Umtausch Pfund Dollar",
            f"AAAAA1.ee5d4c3b2a1f0.0 > -50,00 GBP {broker}",
            f"AAAAA1.ee5d4c3b2a1f0.1 > {written} {broker}",
        ]
        (recorded,) = review.baselines[_pid("AAAAA1")]["lines"]
        nulls = [recorded[key] for key in ("amount_cents", "currency", "account")]
        assert nulls == [None] * 3
    assert recorded["postings"][1]["units"] == "0.125"
    assert "amount_cents" not in recorded["postings"][1]
    floats: list[str] = []
    json.loads(json.dumps(review.baselines), parse_float=floats.append)
    assert floats == []


def test_an_entry_a_screen_found_without_a_line_is_refused() -> None:
    review_file = _module()
    screen = review_file.Screen("exact", GIRO, (review_file.Entry("x", _fp("aa")),))
    with pytest.raises(ValueError, match="binds only to entries the file shows"):
        _render(_row("AAAAA1", screens=(screen,)))


def test_money_is_integer_cents_and_a_split_sums_exactly() -> None:
    review_file = _module()
    with pytest.raises(TypeError):
        _row("AAAAA1", amount=-42.9)
    with pytest.raises(TypeError):
        review_file.Posting("Ausgaben:Lebensmittel", 42.9, "EUR")
    with pytest.raises(ValueError, match="exactly"):
        _row(
            "AAAAA1",
            splits=(review_file.Posting("Ausgaben:Lebensmittel", 4289, "EUR"),),
        )


# --- (6) never a document's content -------------------------------------------------------


def test_the_document_hint_line_holds_a_number_and_nothing_of_the_document() -> None:
    title = "Rechnung Geheimtitel Dr. Mustermann"
    review = _render(_row("AAAAA1", doc_id=4711, doc_count=2))
    assert "#   doc 4711; doc candidates: 2\n" in review.text
    assert "Geheimtitel" not in review.text
    for field in ("doc_id", "doc_count"):
        with pytest.raises(TypeError):
            _row("AAAAA1", **{field: title})


# --- (7) echoed text cannot forge structure ------------------------------------------------

FAKE = "AB0000  a  2026-01-01  -1,00 EUR  Ausgaben:Fake  X"
HOSTILE = f"EVIL\n{FAKE}\r{FAKE}\t\x00\u2028{FAKE}\u2029\u202e\u2066\x85\x0b\x1c"
FORBIDDEN = "\r\t\x00\u2028\u2029\u202e\u2066\x85\x0b\x1c"


def test_hostile_text_stays_on_its_line_wherever_a_typed_row_echoes_it() -> None:
    review_file = _module()
    line = review_file.Candidate(
        kind="m",
        date=_day(13),
        entries=(review_file.Entry("x", _fp("aa")),),
        amount=-4290,
        currency="EUR",
        account="Ausgaben:Lebensmittel",
        narration=HOSTILE,
    )
    row = _row(
        "AAAAA1",
        description=HOSTILE,
        rule_id=HOSTILE,
        queue_reason=HOSTILE,
        fx_legs=(review_file.FxLeg(HOSTILE, HOSTILE, HOSTILE),),
        destination=HOSTILE,
        candidates=(line,),
    )
    text = _render(row).text
    # Header, column header; rule, queued and gate comments; the row and its candidate.
    assert len(text.splitlines()) == 7
    assert text.count("\n") == 7
    assert not [ln for ln in text.splitlines() if ln.startswith(("AB0000", "EVIL"))]
    assert not set(FORBIDDEN) & set(text)


# --- the command --------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The command leaves descriptor 1 on standard error for the rest of the process."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty staging store in ``tmp_path``, where the command finds it, with a
    configuration and a ledger where it finds those too."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    config = tmp_path / "xdg-config" / "autobook"
    config.mkdir(parents=True)
    roots = {"assets": "Aktiva", "liabilities": "Passiva", "equity": "Eigenkapital"}
    roots |= {"income": "Einnahmen", "expenses": "Ausgaben"}
    ledger = "".join(f'option "name_{key}" "{name}"\n' for key, name in roots.items())
    (config / "ledger.beancount").write_text(
        f"{ledger}2020-01-01 open {GIRO} EUR\n", encoding="utf-8"
    )
    (config / "config.toml").write_text(
        '[ledger]\nmain = "ledger.beancount"\nowned = "autobook.beancount"\n'
        '[[sources]]\naccount = ["Aktiva", "Bank", "Girokonto"]\nkind = "bank"\n'
        'bankid = "111000"\nacctid = "ACCT-0001"\naccttype = "CHECKING"\n'
        'ids = "bank"\ncurrencies = ["EUR"]\n',
        encoding="utf-8",
    )
    staging = importlib.import_module("autobook.staging")
    staging.open_store().close()
    return tmp_path / "autobook" / "staging.sqlite3"


def _stage(store: Path, **values: Any) -> str:
    staging = importlib.import_module("autobook.staging")
    proposal_id = staging.new_proposal_id()
    row: dict[str, Any] = {
        "source_account": GIRO,
        "line_key": proposal_id,
        "statement_checksum": "c0ffee",
        "proposal_id": proposal_id,
        "post_date": "2026-07-14",
        "amount": -4290,
        "currency": "EUR",
        "name": "MUSTERMARKT",
        "raw_memo": "GEHEIMMEMO 4711",
        "status": "pending",
        "ts": "2026-07-15T00:00:00+00:00",
    }
    row.update(values)
    with sqlite3.connect(store) as db:
        db.execute(
            f"INSERT INTO proposals ({', '.join(row)})"  # noqa: S608 - our own names
            f" VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )
    db.close()
    return str(proposal_id)


def _reviews(store: Path) -> list[dict[str, Any]]:
    db = sqlite3.connect(store)
    db.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in db.execute("SELECT * FROM reviews")]
    finally:
        db.close()


def _run(capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    cli = importlib.import_module("autobook.cli")
    code = cli.main(["review-file"])
    out, err = capsys.readouterr()
    return code, out, err


def _rows_of(out: str) -> list[list[str]]:
    return [line.split() for line in out.splitlines() if not line.startswith("#")]


def test_the_command_writes_the_pending_queue_and_records_the_review(
    store: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two proposal IDs of one millisecond: only their last characters differ.
    with monkeypatch.context() as clock:
        # The generator's monotonic state is put back with the clock.
        clock.setattr("autobook.staging._last_ulid", (0, 0))
        clock.setattr("time.time_ns", lambda: 1_780_000_000_000_000_000)
        first = _stage(store, name="MUSTERMARKT")
        second = _stage(store, name="ZETA MARKT", revision=3)
    assert first[:-6] == second[:-6]
    # What classification will record, shown; still `?`, as no gate result is.
    ruled = _stage(
        store,
        post_date="2026-07-16",
        disposition="create",
        method="rule",
        rule_id="lebensmittel",
        proposed_account="Ausgaben:Lebensmittel",
    )
    nearest = _stage(
        store,
        post_date="2026-07-17",
        disposition="queue",
        queue_reason="confidence under threshold",
        method="knn",
        confidence=0.5,
        proposed_account="Ausgaben:Freizeit",
    )
    split = _stage(
        store,
        post_date="2026-07-18",
        disposition="create_split",
        proposed_account="Ausgaben:Nur:Eine",
        proposed_splits="[]",
    )
    listed = [first, second, ruled, nearest, split]
    _stage(store, status="approved", name="SCHON ENTSCHIEDEN")

    code, out, err = _run(capsys)

    assert (code, err) == (0, "")
    header = out.splitlines()[0]
    match = re.fullmatch(r"# autobook-review ([0-9A-HJKMNP-TV-Z]{26})", header)
    assert match
    (review,) = _reviews(store)
    assert review["review_id"] == match[1]
    assert not review["review_id"].startswith("AB-")
    assert review["version_tuple"] is None
    assert datetime.datetime.fromisoformat(review["ts"]).tzinfo is not None
    revisions = json.loads(review["row_revisions"])
    assert sorted(revisions) == sorted(listed)
    assert [revisions[pid]["revision"] for pid in listed] == [0, 3, 0, 0, 0]
    shown = [cells[0] for cells in _rows_of(out)]
    assert shown == [revisions[pid]["row_id"] for pid in listed]
    assert len(set(shown)) == len(listed)
    assert all(pid.endswith(revisions[pid]["row_id"]) for pid in listed)
    assert [cells[1] for cells in _rows_of(out)] == ["?"] * 5
    assert json.loads(review["gate_results"]) == {pid: [] for pid in listed}
    # Each row's screens ran and found nothing (R3): the ledger holds no entry.
    baselines = json.loads(review["baselines"])
    assert sorted(baselines) == sorted(listed)
    assert all((b["lines"], b["approved"]) == ([], None) for b in baselines.values())
    accounts = [cells[5] for cells in _rows_of(out)]
    assert accounts == [
        "(none)",
        "(none)",
        "Ausgaben:Lebensmittel",
        "Ausgaben:Freizeit",
        "(none)",
    ]
    assert "#   rule lebensmittel\n" in out
    assert "#   knn: Ausgaben:Freizeit .50\n#   queued: confidence under threshold\n" in out
    assert "GEHEIMMEMO" not in out
    assert "SCHON ENTSCHIEDEN" not in out


def test_the_review_is_recorded_in_the_transaction_that_read_the_rows(
    store: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(store)
    statements: list[str] = []
    connect = sqlite3.connect

    def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection: sqlite3.Connection = connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced)
    assert _run(capsys)[0] == 0
    words = [s.split()[0] for s in statements if not s.startswith("PRAGMA")]
    begun = words.index("BEGIN")
    # One transaction: the reads, then the one write.
    assert words[begun] == "BEGIN"
    assert words[-2:] == ["INSERT", "COMMIT"]
    assert set(words[begun + 1 : -2]) <= {"SELECT", "WITH"}
    assert statements[[s.split()[0] for s in statements].index("BEGIN")] == "BEGIN IMMEDIATE"
    assert not any("FROM proposals" in s for s in statements[:begun])


def test_with_no_pending_rows_there_is_nothing_to_do(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stage(store, status="rejected")
    code, out, err = _run(capsys)
    assert (code, out) == (1, "")
    assert "nothing to review" in err
    assert _reviews(store) == []


def test_an_out_of_scope_row_is_not_listed_until_staging_can_show_it(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A recorded deviation from the spec, which shows such a row for `m`: staging holds
    no gate result, no kind of no-create row and no number of currencies. #128 brings
    them, and changes this test."""
    listed = _stage(store)
    _stage(store, disposition="out_of_scope", name="FREMDWAEHRUNG")
    code, out, _ = _run(capsys)
    assert code == 0
    assert "FREMDWAEHRUNG" not in out
    assert list(json.loads(_reviews(store)[0]["row_revisions"])) == [listed]


def test_hostile_staged_text_renders_its_row_on_one_line(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stage(store, name=HOSTILE, raw_memo=HOSTILE)
    _stage(store, post_date="2026-07-15")
    code, out, err = _run(capsys)
    assert (code, err) == (0, "")
    # The header, the column header and the two rows.
    assert out.count("\n") == len(out.splitlines()) == 4
    assert not [ln for ln in out.splitlines() if ln.startswith(("AB0000", "EVIL"))]
    assert not set(FORBIDDEN) & set(out)
    assert out.splitlines()[2].split("(none)")[1].strip().startswith("EVIL\ufffdAB0000")


def test_the_file_goes_to_standard_output_of_a_process_of_its_own(store: Path) -> None:
    # Past `capsys`: the command writes to a copy of descriptor 1, as `export` does, so
    # a redirected or closed standard output behaves the same.
    _stage(store)
    run = "from autobook.cli import main; raise SystemExit(main(['review-file']))"
    paths = os.pathsep.join(path for path in sys.path if path)

    def child(command: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603 - the interpreter running this test
            ["/bin/sh", "-c", command, "sh", sys.executable, run],
            env=dict(os.environ, PYTHONPATH=paths),
            capture_output=True,
            check=False,
            timeout=60,
        )

    written = child('"$1" -c "$2"')
    assert (written.returncode, written.stderr) == (0, b"")
    assert written.stdout.startswith(b"# autobook-review ")
    assert b" MUSTERMARKT\n" in written.stdout

    closed = child('"$1" -c "$2" >&-')
    assert (closed.returncode, closed.stdout) == (2, b"")
    assert b"cannot write to standard output" in closed.stderr
    assert b"MUSTERMARKT" not in closed.stderr


# --- (5) no leak beyond the file -----------------------------------------------------------

SECRETS = ("GEHEIMNAME", "GEHEIMMEMO", "Girokonto", "Ausgaben", "4290", "42,90")


def _no_secret(err: str) -> None:
    assert not [secret for secret in SECRETS if secret in err], err


@pytest.mark.parametrize(
    "broken",
    [
        {"amount": 42.9},
        {"post_date": "GEHEIMNAME"},
        {"name": b"GEHEIMNAME"},
        {"proposal_id": "GEHEIMNAME"},
    ],
)
def test_a_row_that_cannot_be_shown_records_nothing_and_names_nothing(
    store: Path, capsys: pytest.CaptureFixture[str], broken: dict[str, Any]
) -> None:
    staged = _stage(store, **({"name": "GEHEIMNAME"} | broken))
    code, out, err = _run(capsys)
    assert (code, out) == (2, "")
    assert "nothing was recorded" in err
    _no_secret(err.replace(staged, ""))  # the proposal ID may be named (below)
    assert _reviews(store) == []


@pytest.mark.parametrize("broken", [{"amount": 42.9}, {"name": b"GEHEIMNAME"}])
def test_a_row_that_cannot_be_shown_is_named_by_its_proposal_id(
    store: Path, capsys: pytest.CaptureFixture[str], broken: dict[str, Any]
) -> None:
    _stage(store, post_date="2026-07-13")
    staged = _stage(store, **({"name": "GEHEIMNAME"} | broken))
    code, out, err = _run(capsys)
    assert (code, out) == (2, "")
    assert err == f"error: the staged row {staged} cannot be shown; nothing was recorded\n"
    assert _reviews(store) == []


def test_text_that_is_not_utf8_is_not_quoted_in_the_error(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stage(store)
    with sqlite3.connect(store) as db:
        db.execute("UPDATE proposals SET name = CAST(X'47454845494DFF' AS TEXT)")
    db.close()
    code, out, err = _run(capsys)
    assert (code, out) == (2, "")
    assert "GEHEIM" not in err
    _no_secret(err)


def test_a_store_that_is_not_private_is_refused(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stage(store, name="GEHEIMNAME")
    store.chmod(0o644)
    code, out, err = _run(capsys)
    assert (code, out) == (2, "")
    assert "not private" in err
    _no_secret(err)


def test_standard_output_that_cannot_be_written_names_nothing(
    store: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Closed:
        def fileno(self) -> int:
            raise OSError

        def flush(self) -> None:
            raise OSError(32, "Broken pipe")

        def write(self, _: str) -> int:
            raise OSError(32, "Broken pipe")

        def close(self) -> None:
            pass

    _stage(store, name="GEHEIMNAME")
    monkeypatch.setattr("sys.stdout", Closed())
    cli = importlib.import_module("autobook.cli")
    assert cli.main(["review-file"]) == 2
    err = capsys.readouterr().err
    assert "cannot write to standard output" in err
    _no_secret(err)


def test_no_row_is_shown_by_repr_with_its_name() -> None:
    review_file = _module()
    line = review_file.Candidate(
        kind="m",
        date=_day(13),
        entries=(review_file.Entry("x", _fp("aa")),),
        amount=-4290,
        currency="EUR",
        account="Ausgaben:Lebensmittel",
        narration="GEHEIMMEMO",
    )
    row = _row("AAAAA1", description="GEHEIMNAME", candidates=(line,))
    review = _render(row)
    assert "GEHEIMNAME" in review.text
    # Nor what the ledger is asked for and answers.
    correlator = importlib.import_module("autobook.pipeline.correlator")
    found = correlator.Found("x", _fp("aa"), "GEHEIMMEMO")
    books = review_file.Books(None, "GEHEIMPFAD", {})
    for shown in map(repr, (row, line, review, found, books)):
        assert "GEHEIM" not in shown
