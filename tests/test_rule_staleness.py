"""Stale mined rules: counted corrections, the stale set, re-mining and re-acceptance.

Proposal 0004 section 4 ("Rules go stale"), R2 and graduation criterion 4. A rule is mined
by ``autobook trial mine`` from a synthetic corpus and accepted by ``autobook rules
accept``; review corrects the rows it proposed through ``autobook review-file``, an edited
copy of the file and ``autobook decide --from``. No command writes a row with ``method =
'rule'`` yet (#232), so those rows are seeded **pending** with ``sqlite3``; every
correction is then recorded by ``decide`` itself. A rebind, which ``decide --from``
cannot record yet, goes through :func:`autobook.pipeline.decide.record`, the same
recording step. Every memo, creditor ID and account is invented.

The bars are ``--min-precision 0.9 --min-held-out 3`` throughout, so a line meets them at
``coverage >= 3 and correct >= 0.9 * coverage``: 3 correct corpus rows and one correction
(3 of 4) miss, 9 and one (9 of 10) meet. Only the tests of the bars a re-acceptance is held
to mine again at others, after a first acceptance at these, and so does the test of a rule
review corrected before any acceptance measured it, at the 0 and 1 of the probe that found
its gap.

The names this adds are imported inside test bodies only, so that a missing one fails a
test and not the collection.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import hashlib
import importlib
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from autobook import cli, contracts
from tests import test_decide
from tests.test_decide import CHECKING, FOOD, FUN, HOUSEHOLD, LIABILITY

CREDITOR = "DE98ZZZ09999999999"
MEMO = f"CRED+{CREDITOR} SVWZ+ABSCHLAG"
BARS = ("0.9", "3")
RULES = b"version = 1\n"
# What no refusal may quote: a token, a memo, a creditor ID, an account.
SECRETS = (CREDITOR, "ABSCHLAG", "Assets", "Expenses", "Checking", "Food", "Fun")

EDITED = (
    "a measured column, the ID, a bar or the cutoff was changed (only the status and the"
    " target may be edited)"
)
ALREADY = "the rule is already accepted"
ACCEPTED_SINCE = "the rule has been accepted again since this line was written"
DELETED = "the rule this line offers again is not in the rules file"
CORRECTED_AGAIN = "review has corrected the rule again since this line was written"
TARGET_CHANGED = "the target of a rule offered again cannot be changed"
RULE_CHANGED = "the rules file holds this rule changed since it was mined"
CORRECTED_SINCE = (
    "review has corrected this rule, and an unflagged line does not count that: mine again"
    " for its flagged line"
)
BARS_LOWERED = (
    "a bar of this file is below the one the rule was last accepted with: mine again with"
    " bars at least as strict"
)
NOT_PARSED = "not a candidate line: its columns do not parse"
OLD_STORE = (
    "error: a correction against a rule needs the staging store at version 4, which"
    " `autobook review-file` upgrades it to; nothing was recorded\n"
)

_NAMES = (
    "id",
    "status",
    "tier",
    "match",
    "target",
    "coverage",
    "precision",
    "correct",
    "source",
    "sign",
    "mined",
    "check",
)
_COLUMN = re.compile(r'"(?:[^"\\]|\\.)*"|[^ ]+')


def _refusal(number: int, reason: str) -> str:
    return f"error: candidate file line {number}: {reason}\n"


def _stays(rule: str) -> str:
    """The note of an acceptance that meets both bars and cannot lift the suspension."""
    return (
        f"note: the rule {rule} meets both bars but stays suspended: review corrected it"
        " before any acceptance measured it\n"
    )


def _rejected_note(rule: str) -> str:
    return (
        f"note: the stale rule {rule} is not offered: its line was rejected at the same"
        " held-out numbers; it stays suspended, and is offered again once they change\n"
    )


# --- the corpus ---------------------------------------------------------------------------


def _row(memo: str, destination: str, day: datetime.date) -> contracts.CorpusRow:
    return contracts.CorpusRow(
        raw_memo=memo,
        amount_cents=4290,
        sign="out",
        source_account=tuple(CHECKING.split(":")),
        destination_account=tuple(destination.split(":")),
        post_date=day,
    )


def _history(held: int, *, mined: int = 8) -> list[contracts.CorpusRow]:
    """The creditor's debits booked to food: ``mined`` of them before the cutoff, and
    ``held`` after it, all correct. The newest row, one of its own, sets the default
    cutoff to 2025-01-01."""
    return [
        *(_row(MEMO, FOOD, datetime.date(2024, month, 5)) for month in range(1, mined + 1)),
        *(_row(MEMO, FOOD, datetime.date(2025, month, 5)) for month in range(1, held + 1)),
        _row("NEUJAHR", LIABILITY, datetime.date(2026, 1, 1)),
    ]


# --- the candidate file -------------------------------------------------------------------


def _lines(text: str) -> list[tuple[int, dict[str, str]]]:
    """Every candidate line: its number and its columns, a stale flag under ``stale``."""
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        if line and not line.startswith("#"):
            values = _COLUMN.findall(line)
            names = _NAMES if len(values) == len(_NAMES) else (*_NAMES[:-1], "stale", "check")
            found.append((number, dict(zip(names, values, strict=True))))
    return found


def _line(text: str) -> tuple[int, dict[str, str]]:
    """The creditor's line."""
    (found,) = [(n, c) for n, c in _lines(text) if CREDITOR in c["match"]]
    return found


def _edited(text: str, **changes: str) -> str:
    """``text`` with columns of the creditor's line replaced (``stale=""`` drops it)."""
    number, columns = _line(text)
    columns = {name: value for name, value in (columns | changes).items() if value}
    lines = text.split("\n")
    lines[number - 1] = " ".join(columns.values())
    return "\n".join(lines)


def _flagged(text: str, flag: str) -> str:
    """``text`` with ``flag`` put before the check value of the creditor's line."""
    number, columns = _line(text)
    lines = text.split("\n")
    lines[number - 1] = " ".join([*list(columns.values())[:-1], flag, columns["check"]])
    return "\n".join(lines)


def _comments(text: str) -> list[str]:
    """The ``disagrees`` comments under the creditor's line."""
    lines = text.split("\n")
    number, _ = _line(text)
    found = []
    for line in lines[number:]:
        if not line.startswith("#     disagrees"):
            break
        found.append(line)
    return found


# --- the world ----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """``review-file`` and ``decide`` leave descriptor 1 on standard error; put it back."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


class World(test_decide.World):
    """``test_decide``'s ledger, configuration and store, and a corpus, a ``coa``, a
    normaliser and a rules file for ``trial mine`` and ``rules accept``."""

    def __init__(self, root: Path, capfd: pytest.CaptureFixture[str]) -> None:
        super().__init__(root, capfd)
        self.capfd = capfd
        self.rules = root / "rules.toml"
        self.corpus = root / "corpus.json"
        self.coa = root / "coa.json"
        self.out = root / "candidates.txt"
        self.normaliser = root / "normaliser"
        self.normaliser.mkdir()
        self.coa.write_text(contracts.coa_to_json(test_decide._coa()), encoding="utf-8")
        self.history(3)
        self.write_rules(RULES)

    def history(self, held: int, *, mined: int = 8) -> None:
        rows = tuple(_history(held, mined=mined))
        document = contracts.corpus_to_json(contracts.CorpusContract(rows=rows))
        self.corpus.write_text(document, encoding="utf-8")

    def write_rules(self, content: bytes) -> None:
        self.rules.write_bytes(content)
        self.rules.chmod(0o600)

    def mine(self, bars: tuple[str, str] = BARS) -> tuple[str, str]:
        """``trial mine`` with ``bars``: the candidate file and standard error."""
        argv = ["trial", "mine", "--corpus", str(self.corpus), "--coa", str(self.coa)]
        argv += ["--out", str(self.out), "--max-distance", "0.5", "--min-margin", "0.5"]
        argv += ["--normaliser-dir", str(self.normaliser), "--rules", str(self.rules)]
        argv += ["--min-precision", bars[0], "--min-held-out", bars[1]]
        code = cli.main(argv)
        output = self.capfd.readouterr()
        assert (code, output.out) == (0, ""), output.err
        return self.out.read_text(encoding="utf-8"), output.err

    def accept(self, text: str, *extra: str) -> tuple[int, str]:
        """``rules accept`` on ``text``: its exit code and standard error."""
        saved = self.root / "saved.candidates"
        saved.write_text(text, encoding="utf-8")
        saved.chmod(0o600)
        argv = ["rules", "accept", "--from", str(saved), "--coa", str(self.coa)]
        code = cli.main([*argv, "--rules", str(self.rules), *extra])
        output = self.capfd.readouterr()
        assert output.out == ""
        return code, output.err

    def accepted(self, text: str) -> None:
        assert self.accept(text) == (0, "")

    def snapshot(self) -> tuple[bytes, str]:
        return self.rules.read_bytes(), hashlib.sha256(self.store.read_bytes()).hexdigest()

    def refuses(self, text: str, message: str) -> None:
        """Exactly ``message`` (exit 5), by ``--check`` and by the run, nothing changed,
        nothing quoted."""
        before = self.snapshot()
        for flags in (("--check",), ()):
            assert self.accept(text, *flags) == (5, message), flags
            assert self.snapshot() == before, flags
        assert not [secret for secret in SECRETS if secret in message]

    def stage_rule_row(self, rule_id: str, **values: Any) -> str:
        """A pending row the rule proposed, as `propose` will write it (#232)."""
        row = {
            "proposed_account": FOOD,
            "disposition": "create",
            "method": "rule",
            "rule_id": rule_id,
            "raw_memo": MEMO,
        }
        return self.stage(**(row | values))

    def correct(self, proposal: str, account: str = FUN, status: str = "a") -> str:
        """Review ``proposal`` and save it ``status`` with ``account`` typed over; the
        saved review file."""
        text = self.review()
        saved = test_decide._edit(text, test_decide._id(text, proposal), status=status)
        saved = test_decide._edit(saved, test_decide._id(text, proposal), account=account)
        assert self.decide(saved) == (0, "")
        return saved

    def corrections(self) -> dict[str, int]:
        found = self.sql("SELECT rule_id, corrections FROM rule_corrections")
        return {row["rule_id"]: row["corrections"] for row in found}

    def acceptances(self) -> list[dict[str, Any]]:
        return self.sql(
            "SELECT rule_id, held_out_coverage, held_out_correct, corrections_baseline,"
            " suspended FROM rule_acceptances ORDER BY sequence"
        )

    def stale(self) -> frozenset[str]:
        """The stale set, from the library function."""
        staleness = importlib.import_module("autobook.pipeline.rule_staleness")
        rules = importlib.import_module("autobook.pipeline.rules")
        found: frozenset[str] = staleness.stale_rules(rules.load(self.rules))
        return found

    def version(self) -> int:
        return int(self.sql("PRAGMA user_version")[0]["user_version"])

    def downgrade(self, version: int) -> None:
        """The store as version 3 or 2 left it: what versions 4 to 6 added taken out."""
        statements = [
            "DROP TABLE rule_corrections",
            "DROP TABLE owned_file",
            "ALTER TABLE proposals DROP COLUMN fx_gate",
            "ALTER TABLE proposals DROP COLUMN match_held",
        ]
        if version == 3:
            statements += [
                "ALTER TABLE rule_acceptances DROP COLUMN corrections_baseline",
                "ALTER TABLE rule_acceptances DROP COLUMN suspended",
            ]
        else:
            statements += ["DROP TABLE rule_acceptances", "DROP TABLE rule_rejections"]
        with contextlib.closing(sqlite3.connect(self.store)) as db:
            for statement in statements:
                db.execute(statement)
            db.execute(f"PRAGMA user_version = {version}")
            db.commit()


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> World:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return World(tmp_path, capfd)


def _accepted_rule(world: World) -> tuple[str, str]:
    """Mine and accept the creditor's rule; its rule ID and the first candidate file."""
    text, _ = world.mine()
    world.accepted(_edited(text, status="a"))
    return "mined-" + _line(text)[1]["id"], text


def _classify(world: World, not_auto: frozenset[str]) -> Any:
    rules = importlib.import_module("autobook.pipeline.rules")
    normaliser = importlib.import_module("autobook.pipeline.normaliser")
    row = rules.row_from_memo(
        MEMO,
        normaliser.load(world.normaliser),
        source_account=tuple(CHECKING.split(":")),
        sign="out",
        date=datetime.date(2026, 7, 14),
        amount_cents=4290,
        currency="EUR",
    )
    return rules.classify(row, rules.load(world.rules), test_decide._coa(), not_auto=not_auto)


# --- B1: what counts as a correction against a rule ----------------------------------------


def test_a_typed_over_correction_makes_an_accepted_rule_stale(world: World) -> None:
    rule, _ = _accepted_rule(world)
    other = world.stage(post_date="2026-07-15", proposed_account=FOOD)  # no rule's
    proposal = world.stage_rule_row(rule)
    assert world.stale() == frozenset()

    world.correct(proposal)

    assert world.corrections() == {rule: 1}
    assert world.stale() == {rule}
    assert json.loads(world.row(proposal)["human_correction"])["saved"] == FUN.split(":")
    assert world.row(other)["status"] == "pending"


def test_a_rebind_and_a_reject_without_a_typed_over_account_count_nothing(
    world: World,
) -> None:
    rule, _ = _accepted_rule(world)
    rejected = world.stage_rule_row(rule, post_date="2026-07-15")
    text = world.review()
    assert (
        world.decide(test_decide._edit(text, test_decide._id(text, rejected), status="x"))[0]
        == 0
    )

    # A rebind of an orphaned match keeps the match it replaced, and saves no account.
    rebound = world.stage_rule_row(rule)
    world.update(rebound, matched_entry=test_decide._fp("0ld"), match_source="search")
    line = test_decide._candidate("ee")
    review = world.record(
        test_decide._typed_row(
            rebound,
            orphaned=True,
            match=test_decide._rf().Match(test_decide._fp("0ld"), "search"),
            candidates=(line,),
        )
    )
    saved = test_decide._edit(
        review, test_decide._line_id(test_decide._id(review, rebound), line), status="m"
    )
    facts = test_decide._facts(world, saved)
    row = dataclasses.replace(facts.staged[rebound], orphaned=True)
    facts = dataclasses.replace(facts, staged={rebound: row})
    test_decide._record(world, facts, *test_decide._parse(world, saved, facts).values())

    assert world.row(rebound)["match_source"] == "rebound"
    assert world.row(rejected)["status"] == "rejected"
    assert world.corrections() == {}
    assert world.stale() == frozenset()


def test_a_typed_over_skip_counts(world: World) -> None:
    rule, _ = _accepted_rule(world)
    proposal = world.stage_rule_row(rule)

    world.correct(proposal, status="s")

    assert world.row(proposal)["status"] == "skipped"
    assert world.corrections() == {rule: 1}
    assert world.stale() == {rule}


def test_a_typed_over_reject_on_a_rebound_row_counts_once(world: World) -> None:
    """Rejected to an account typed over, again to the same one, then created to it: one
    correction, since only the saved account is compared."""
    rule, _ = _accepted_rule(world)
    proposal = world.stage_rule_row(rule)
    text = world.review()
    former = {
        "matched_entry": test_decide._fp("0ld"),
        "match_source": "search",
        "applied_entry": None,
    }
    world.update(
        proposal,
        matched_entry=test_decide._fp("new"),
        match_source="rebound",
        human_correction=json.dumps(former),
    )
    line = test_decide._id(text, proposal)
    rejected = test_decide._edit(test_decide._edit(text, line, status="x"), line, account=FUN)

    assert world.decide(rejected) == (0, "")
    stored = json.loads(world.row(proposal)["human_correction"])
    assert stored["matched_entry"] == test_decide._fp("0ld")  # the rebind stays on record
    assert world.corrections() == {rule: 1}

    assert world.decide(rejected) == (0, "")  # the same account again
    assert world.corrections() == {rule: 1}

    created = test_decide._edit(rejected, line, status="a")
    assert world.decide(created) == (0, "")
    assert world.row(proposal)["status"] == "approved"
    assert world.corrections() == {rule: 1}


def test_a_correction_saved_again_unchanged_counts_once_and_a_new_one_again(
    world: World,
) -> None:
    rule, _ = _accepted_rule(world)
    proposal = world.stage_rule_row(rule)
    saved = world.correct(proposal)
    line = test_decide._id(saved, proposal)

    assert world.decide(saved) == (0, "")  # saved again unchanged
    assert world.corrections() == {rule: 1}
    assert world.decide(test_decide._edit(saved, line, account=HOUSEHOLD)) == (0, "")
    assert world.corrections() == {rule: 2}
    # Withdrawn (the rule's own account): never lowered; made again: one more.
    assert world.decide(test_decide._edit(saved, line, account=FOOD)) == (0, "")
    assert world.row(proposal)["human_correction"] is None
    assert world.corrections() == {rule: 2}
    assert world.decide(saved) == (0, "")
    assert world.corrections() == {rule: 3}


@pytest.mark.parametrize(
    ("held", "shown", "meets"),
    [(3, (4, 3), False), (9, (10, 9), True)],
    ids=["3 of 4 miss", "9 of 10 meet"],
)
def test_a_correction_before_acceptance_is_taken_in_only_by_the_flagged_line(
    world: World, held: int, shown: tuple[int, int], meets: bool
) -> None:
    """A correction counted before the rule's first acceptance: its unflagged line, whose
    numbers do not count it, is refused, and ``trial mine`` offers the rule flagged
    ``stale:0:1`` instead. The rules file does not hold the rule, so accepting that line
    appends it, on the numbers that count the correction, with it as the baseline. Its
    bars were chosen with the correction in view, so it lifts nothing even where those
    numbers meet them: the rule is appended ``auto = false`` and stays suspended, and
    standard error says so."""
    world.history(held)
    text, _ = world.mine()
    number, columns = _line(text)
    rule = "mined-" + columns["id"]
    assert "stale" not in columns
    staged_early = world.stage_rule_row(rule, post_date="2026-07-20")
    world.correct(world.stage_rule_row(rule))
    assert world.corrections() == {rule: 1}

    world.refuses(_edited(text, status="a"), _refusal(number, CORRECTED_SINCE))

    again, _ = world.mine()
    _, columns = _line(again)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:0:1",
        *map(str, shown),
    )
    assert len(_comments(again)) == 1
    assert world.accept(_edited(again, status="a")) == (0, _stays(rule) if meets else "")
    content = world.rules.read_bytes()
    assert f'id = "{rule}"'.encode() in content
    assert b"auto = false" in content
    assert b"auto = true" not in content
    assert f"held_out = {{ coverage = {shown[0]}, correct = {shown[1]} }}".encode() in content
    (record,) = world.acceptances()
    assert (record["held_out_coverage"], record["held_out_correct"]) == shown
    assert (record["corrections_baseline"], record["suspended"]) == (1, 1)
    assert world.stale() == {rule}
    assert not _classify(world, world.stale()).pre_markable
    # After it, a correction on a row staged before it counts against it.
    world.correct(staged_early, account=HOUSEHOLD)
    assert world.corrections() == {rule: 2}
    assert world.stale() == {rule}


def test_a_mined_rule_without_an_acceptance_record_is_stale(world: World) -> None:
    rule, _ = _accepted_rule(world)
    world.sql("DELETE FROM rule_acceptances")  # the state a killed `rules accept` leaves

    assert world.stale() == {rule}


# --- B2: the effect --------------------------------------------------------------------------


def test_a_stale_rule_is_never_pre_marked_and_the_rules_file_is_untouched(
    world: World,
) -> None:
    rule, _ = _accepted_rule(world)
    content = world.rules.read_bytes()
    assert _classify(world, frozenset()).pre_markable
    world.correct(world.stage_rule_row(rule))

    found = _classify(world, world.stale())

    assert (found.method, found.rule_id, found.account) == (
        "rule",
        rule,
        tuple(FOOD.split(":")),
    )
    assert not found.pre_markable
    assert world.rules.read_bytes() == content


# --- B3: re-mining and re-acceptance ---------------------------------------------------------


def test_one_correction_and_three_correct_rows_is_offered_at_4_and_stays_suspended(
    world: World,
) -> None:
    rule, _ = _accepted_rule(world)
    content = world.rules.read_bytes()
    world.correct(world.stage_rule_row(rule))

    text, err = world.mine()

    _, columns = _line(text)
    assert err == ""
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:1:1",
        "4",
        "3",
    )
    assert columns["precision"] == "0.7500"
    token = _comments(text)
    assert len(token) == 1
    assert token[0].startswith(f"#     disagrees 2026-07-14 {FUN} ")
    world.accepted(_edited(text, status="a"))
    assert world.rules.read_bytes() == content  # nothing appended
    assert [(r["held_out_coverage"], r["held_out_correct"]) for r in world.acceptances()] == [
        (3, 3),
        (4, 3),
    ]
    assert (
        world.acceptances()[-1]["corrections_baseline"],
        world.acceptances()[-1]["suspended"],
    ) == (
        1,
        1,
    )
    assert world.stale() == {rule}  # suspended
    assert not _classify(world, world.stale()).pre_markable


def test_one_correction_and_nine_correct_rows_lifts_the_suspension(world: World) -> None:
    world.history(9)
    rule, _ = _accepted_rule(world)
    content = world.rules.read_bytes()
    world.correct(world.stage_rule_row(rule))
    assert world.stale() == {rule}

    text, _ = world.mine()

    _, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:1:1",
        "10",
        "9",
    )
    world.accepted(_edited(text, status="a"))
    assert world.stale() == frozenset()
    assert world.rules.read_bytes() == content
    assert _classify(world, world.stale()).pre_markable


def test_a_withdrawn_correction_is_no_miss_and_three_of_three_lifts(world: World) -> None:
    rule, _ = _accepted_rule(world)
    proposal = world.stage_rule_row(rule)
    saved = world.correct(proposal)
    line = test_decide._id(saved, proposal)
    assert world.decide(test_decide._edit(saved, line, account=FOOD)) == (0, "")  # withdrawn

    text, _ = world.mine()

    _, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:1:1",
        "3",
        "3",
    )
    assert _comments(text) == []
    world.accepted(_edited(text, status="a"))
    assert world.stale() == frozenset()
    assert world.acceptances()[-1]["corrections_baseline"] == 1


def test_a_correction_after_a_lift_suspends_again_and_flags_2_2(world: World) -> None:
    world.history(9)
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    world.accepted(_edited(world.mine()[0], status="a"))
    assert world.stale() == frozenset()

    world.correct(world.stage_rule_row(rule, post_date="2026-07-20"), account=HOUSEHOLD)

    assert world.stale() == {rule}
    text, _ = world.mine()
    _, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:2:2",
        "11",
        "9",
    )
    assert len(_comments(text)) == 2


@pytest.mark.parametrize(
    "bars",
    [("0", "1"), ("0.5", "3"), ("0.9", "2")],
    ids=["0 and 1", "precision lowered", "held-out rows lowered"],
)
def test_bars_lowered_after_a_correction_do_not_lift_the_suspension(
    world: World, bars: tuple[str, str]
) -> None:
    """Accepted at 0.9 and 3, corrected, and mined again at bars the user lowered once the
    miss showed: 3 of 4 meet 0 and 1, and 0.5 and 3. The flagged line is refused, whole,
    and nothing is recorded; so it is at 0.9 and 2, which 3 of 4 miss as well, so that no
    acceptance holds lower bars than the one before it for a later one to be held to. The
    rule stays suspended."""
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))

    text, _ = world.mine(bars)

    number, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:1:1",
        "4",
        "3",
    )
    world.refuses(_edited(text, status="a"), _refusal(number, BARS_LOWERED))
    assert [r["held_out_coverage"] for r in world.acceptances()] == [3]
    assert world.stale() == {rule}
    assert not _classify(world, world.stale()).pre_markable


def test_bars_as_strict_written_otherwise_lift_the_suspension(world: World) -> None:
    """The bars are compared as numbers: 0.90 is the 0.9 the rule was accepted with."""
    world.history(9)
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))

    text, _ = world.mine(("0.90", "3"))
    world.accepted(_edited(text, status="a"))  # 9 of 10

    assert world.stale() == frozenset()
    assert _classify(world, world.stale()).pre_markable


def test_the_bars_of_the_latest_acceptance_are_the_ones_held_to(world: World) -> None:
    """Accepted again at stricter bars, which 9 of 10 miss: those are the bars held to
    now, and the first acceptance's, which 9 of 10 meet, no longer lift the suspension."""
    world.history(9)
    rule, _ = _accepted_rule(world)  # at 0.9 and 3
    world.correct(world.stage_rule_row(rule))
    stricter, _ = world.mine(("0.95", "4"))
    world.accepted(_edited(stricter, status="a"))
    assert world.acceptances()[-1]["suspended"] == 1

    again, _ = world.mine()

    number, columns = _line(again)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:2:1",
        "10",
        "9",
    )
    world.refuses(_edited(again, status="a"), _refusal(number, BARS_LOWERED))
    fewer = _edited(world.mine(("0.95", "3"))[0], status="a")  # only the rows lowered
    world.refuses(fewer, _refusal(_line(fewer)[0], BARS_LOWERED))
    assert world.stale() == {rule}


def test_a_saved_split_and_another_rules_correction_are_told_apart(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A split the rule proposed, typed over in one of its parts, and a row another rule
    proposed, typed over, are saved in one review file and recorded by ``decide --from``:
    ``decide`` counts one correction against each rule, in that one transaction. The split
    has no one account: it is a disagreeing row all the same, shown with ``-``, and the
    other rule's correction is not one of this rule's."""
    decide = importlib.import_module("autobook.pipeline.decide")
    counted: list[dict[str, int]] = []
    count = decide._counted

    def counting(*args: Any) -> dict[str, int]:
        found: dict[str, int] = count(*args)
        counted.append(found)
        return found

    monkeypatch.setattr(decide, "_counted", counting)
    rule, _ = _accepted_rule(world)
    other_rule = "mined-0123456789abcdef"
    split = world.stage_rule_row(
        rule,
        post_date="2026-07-16",
        amount=-8900,
        disposition="create_split",
        proposed_account=None,
        proposed_splits=test_decide.SPLITS,
    )
    other = world.stage_rule_row(other_rule, post_date="2026-07-17")
    review = world.review()
    saved = test_decide._edit(review, test_decide._id(review, split), status="a")
    saved = test_decide._edit(saved, test_decide._id(review, split) + ".2", account=FUN)
    saved = test_decide._edit(saved, test_decide._id(review, other), status="a")
    saved = test_decide._edit(saved, test_decide._id(review, other), account=FUN)

    assert world.decide(saved) == (0, "")

    assert counted == [{rule: 1, other_rule: 1}]
    assert world.corrections() == {rule: 1, other_rule: 1}
    stored = json.loads(world.row(split)["human_correction"])
    assert [part["account"] for part in stored["saved"]] == [
        LIABILITY.split(":"),
        FUN.split(":"),
    ]
    assert world.stale() == {rule}

    text, _ = world.mine()

    _, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:1:1",
        "4",
        "3",
    )
    (comment,) = _comments(text)
    assert comment.startswith("#     disagrees 2026-07-16 - ")


def test_a_hostile_memo_from_staging_stays_one_comment_line(world: World) -> None:
    """A counterparty's memo reaches the candidate file from staging, too: a row the rule
    proposed and review corrected is listed under the stale rule's line. Its token is
    written as the corpus's are, a JSON string with every character that would not show
    escaped, so it adds no line, column or candidate, and the file reads back."""
    normaliser = importlib.import_module("autobook.pipeline.normaliser")
    rule_candidates = importlib.import_module("autobook.pipeline.rule_candidates")
    hostile = (
        f'{MEMO} EVIL" }}\n[[rule]]\nid = "x UMBRA\u2028LADEN\rNIMBUS\u0085HAUS\t'
        "QUARZ\u202eDIENST VULKAN\x7fWERK"
    )
    loaded = normaliser.load(world.normaliser)
    token = loaded.normalise(hostile, tuple(CHECKING.split(":"))).token
    # What the normaliser does not turn into a space reaches the writer.
    assert {'"', "\u202e", "\x7f"} <= set(token)
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule, raw_memo=hostile))

    text, _ = world.mine()

    assert text.splitlines() == text.split("\n")[:-1]
    assert not set("\x7f\x85\u2028\u202e\r\t") & set(text)
    for line in text.splitlines()[1:]:
        assert line.startswith("#") or re.match(r"[0-9a-f]{16} ", line), line
    assert len(_lines(text)) == 1
    assert _line(text)[1]["stale"] == "stale:1:1"
    (comment,) = _comments(text)
    assert json.loads(comment.split(f" {FUN} ", 1)[1]) == token
    (read,) = rule_candidates.parse(text.encode("utf-8")).lines
    assert (read.stale, read.coverage, read.correct) == ((1, 1), 4, 3)


def test_an_unflagged_line_of_an_accepted_rule_is_still_refused(world: World) -> None:
    rule, first = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))

    world.refuses(_edited(first, status="a"), _refusal(_line(first)[0], ALREADY))


def test_a_flag_removed_or_edited_fails_the_check(world: World) -> None:
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    text = _edited(world.mine()[0], status="a")
    number = _line(text)[0]

    world.refuses(_edited(text, stale=""), _refusal(number, EDITED))
    world.refuses(_edited(text, stale="stale:2:1"), _refusal(number, EDITED))
    world.refuses(_edited(text, stale="stale:1:0"), _refusal(number, EDITED))


@pytest.mark.parametrize("flag", ["Stale:1:1", "stal:1:1", "xstale:1:1", "1:1", "stale"])
def test_a_flag_whose_prefix_was_edited_is_refused_as_edited(world: World, flag: str) -> None:
    """The flag's column is read as it is written, so that the check value judges an edit
    of it, of its prefix too, and not the parsing of the columns."""
    rule, first = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    text = _edited(world.mine()[0], status="a")
    number = _line(text)[0]

    world.refuses(_edited(text, stale=flag), _refusal(number, EDITED))
    # So is a flag added to a line that had none; columns moved by a word added at the end
    # of a line do not parse, as before.
    plain = _edited(first, status="a")
    number, columns = _line(plain)
    world.refuses(_flagged(plain, flag), _refusal(number, EDITED))
    extra = _edited(plain, check=f"{columns['check']} extra")
    world.refuses(extra, _refusal(number, NOT_PARSED))


# --- B3(iv): refusals --------------------------------------------------------------------


def test_an_older_offer_is_refused(world: World) -> None:
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    offer = _edited(world.mine()[0], status="a")
    world.accepted(offer)

    world.refuses(offer, _refusal(_line(offer)[0], ACCEPTED_SINCE))


def test_an_offer_of_a_deleted_rule_is_refused_and_never_appended(world: World) -> None:
    """The saved-offer replay: a stale:1 offer after the rule was deleted and corrected
    again neither recreates it nor marks both corrections as seen."""
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    offer = _edited(world.mine()[0], status="a")
    world.write_rules(RULES)
    world.correct(world.stage_rule_row(rule, post_date="2026-07-21"), account=HOUSEHOLD)
    acceptances = world.acceptances()

    world.refuses(offer, _refusal(_line(offer)[0], DELETED))

    assert world.rules.read_bytes() == RULES
    assert world.acceptances() == acceptances
    assert world.corrections() == {rule: 2}


def test_a_correction_after_the_offer_is_refused_and_a_withdrawal_is_not(
    world: World,
) -> None:
    rule, _ = _accepted_rule(world)
    proposal = world.stage_rule_row(rule)
    saved = world.correct(proposal)
    offer = _edited(world.mine()[0], status="a")
    line = test_decide._id(saved, proposal)

    assert world.decide(test_decide._edit(saved, line, account=FOOD)) == (0, "")  # withdrawn
    assert world.corrections() == {rule: 1}
    before = world.snapshot()
    assert world.accept(offer, "--check") == (0, "")
    assert world.snapshot() == before

    assert world.decide(saved) == (0, "")  # made again: counted
    world.refuses(offer, _refusal(_line(offer)[0], CORRECTED_AGAIN))


def test_a_stale_line_whose_target_was_edited_is_refused(world: World) -> None:
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    offer = _edited(world.mine()[0], status="a", target=FUN)

    world.refuses(offer, _refusal(_line(offer)[0], TARGET_CHANGED))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f'creditor_id = "{CREDITOR}"', 'creditor_id = "DE11ZZZ00000000001"'),
        ('sign = "out"', 'sign = "in"'),
        ('target = "Expenses:Food"', 'target = "Expenses:Fun"'),
    ],
)
def test_a_rule_changed_in_the_rules_file_is_refused(world: World, old: str, new: str) -> None:
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    offer = _edited(world.mine()[0], status="a")
    content = world.rules.read_bytes()
    assert old.encode() in content
    world.write_rules(content.replace(old.encode(), new.encode()))

    world.refuses(offer, _refusal(_line(offer)[0], RULE_CHANGED))


def test_a_rule_a_kill_left_is_not_recorded_once_review_corrected_it(world: World) -> None:
    text, _ = world.mine()
    offer = _edited(text, status="a")
    world.accepted(offer)
    rule = "mined-" + _line(text)[1]["id"]
    content = world.rules.read_bytes()
    world.sql("DELETE FROM rule_acceptances")  # the record a kill would not have made
    proposal = world.stage_rule_row(rule)
    world.correct(proposal)

    world.refuses(offer, _refusal(_line(offer)[0], CORRECTED_SINCE))
    # Nor once its block is taken out of the rules file: appended again on the numbers of
    # this line, which never saw the correction, the rule would be in force again.
    world.write_rules(RULES)
    world.refuses(offer, _refusal(_line(offer)[0], CORRECTED_SINCE))
    assert world.rules.read_bytes() == RULES
    assert world.acceptances() == []

    # Without a correction, the same file records it, as before.
    world.write_rules(content)
    world.sql("DELETE FROM rule_corrections")
    world.accepted(offer)
    assert [r["rule_id"] for r in world.acceptances()] == [rule]
    assert world.rules.read_bytes() == content


@pytest.mark.parametrize("removed", [False, True], ids=["kept", "taken out"])
def test_a_rule_a_kill_left_and_review_corrected_comes_back_only_from_its_flagged_line(
    world: World, removed: bool
) -> None:
    """The way back from the refusal above: ``trial mine`` offers the rule flagged
    ``stale:0:1`` on numbers that count the correction, whether the rules file still holds
    it or the user took its block out. Accepted, it is recorded (appended where it was
    taken out) with the correction as its baseline; 3 of 4 miss, so it stays suspended."""
    text, _ = world.mine()
    world.accepted(_edited(text, status="a"))
    rule = "mined-" + _line(text)[1]["id"]
    content = world.rules.read_bytes()
    world.sql("DELETE FROM rule_acceptances")  # the record a kill would not have made
    world.correct(world.stage_rule_row(rule))
    if removed:
        world.write_rules(RULES)

    again, _ = world.mine()

    number, columns = _line(again)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:0:1",
        "4",
        "3",
    )
    offer = _edited(again, status="a")
    world.accepted(offer)
    (record,) = world.acceptances()
    assert (record["held_out_coverage"], record["held_out_correct"]) == (4, 3)
    assert (record["corrections_baseline"], record["suspended"]) == (1, 1)
    assert world.stale() == {rule}
    assert not _classify(world, world.stale()).pre_markable
    if removed:
        appended = world.rules.read_bytes()
        assert appended.startswith(RULES)
        assert f'id = "{rule}"'.encode() in appended
        assert b"auto = false" in appended
        assert b"held_out = { coverage = 4, correct = 3 }" in appended
    else:
        assert world.rules.read_bytes() == content  # nothing appended
    # Once accepted, the rule taken out of the file is not appended again by its line.
    world.write_rules(RULES)
    world.refuses(offer, _refusal(number, DELETED))


# The ways a mined rule review corrected has no acceptance record that measured it: a killed
# `rules accept` appended it and lost its record, and the user kept it in the rules file or
# took its block out; or it was never accepted.
UNMEASURED = ("kept", "taken out", "never accepted")


def _corrected_unmeasured(world: World, variant: str) -> tuple[str, bytes]:
    """A mined rule corrected once by review, in the ``variant`` of :data:`UNMEASURED`:
    its rule ID and the rules file as it is then."""
    text, _ = world.mine()
    rule = "mined-" + _line(text)[1]["id"]
    if variant != "never accepted":
        world.accepted(_edited(text, status="a"))  # 3 of 3: appended `auto = true`
        world.sql("DELETE FROM rule_acceptances")  # the record a kill would not have made
    world.correct(world.stage_rule_row(rule))
    if variant == "taken out":
        world.write_rules(RULES)
    return rule, world.rules.read_bytes()


@pytest.mark.parametrize("variant", UNMEASURED)
def test_bars_lowered_for_a_rule_no_acceptance_measured_never_lift_it(
    world: World, variant: str
) -> None:
    """The probe that found the gap: with no acceptance record there were no bars to hold
    the ``stale:0:1`` line to, so mined again at 0 and 1, which 3 of 4 meet, its acceptance
    lifted the suspension, and the rule pre-marked rows again or was appended ``auto =
    true``. Its acceptance is recorded now, and lifts nothing. Nor does the next one, held
    to the bars of that one, which were chosen with the correction in view."""
    rule, content = _corrected_unmeasured(world, variant)

    text, _ = world.mine(("0", "1"))

    _, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"]) == (
        "stale:0:1",
        "4",
        "3",
    )
    assert world.accept(_edited(text, status="a")) == (0, _stays(rule))
    after = world.rules.read_bytes()
    if variant == "kept":
        assert after == content  # nothing appended: its `auto = true` stays, not in force
    else:
        assert after.startswith(content)
        assert f'id = "{rule}"'.encode() in after[len(content) :]
        assert b"auto = false" in after[len(content) :]
        assert b"auto = true" not in after[len(content) :]
    (record,) = world.acceptances()
    assert (record["held_out_coverage"], record["held_out_correct"]) == (4, 3)
    assert (record["corrections_baseline"], record["suspended"]) == (1, 1)
    assert world.stale() == {rule}
    assert not _classify(world, world.stale()).pre_markable

    # The second step: mined again at the bars of that acceptance, which it is held to.
    again, _ = world.mine(("0", "1"))

    assert _line(again)[1]["stale"] == "stale:1:1"
    assert world.accept(_edited(again, status="a")) == (0, _stays(rule))
    assert world.rules.read_bytes() == after
    assert [(r["corrections_baseline"], r["suspended"]) for r in world.acceptances()] == [
        (1, 1),
        (1, 1),
    ]
    assert world.stale() == {rule}
    assert not _classify(world, world.stale()).pre_markable


# --- B3(v), B3(vi) ----------------------------------------------------------------------------


def test_a_stale_rule_mining_no_longer_finds_is_named_on_standard_error(world: World) -> None:
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    world.history(3, mined=5)  # below mining's minimum of rows
    before = world.snapshot()

    text, err = world.mine()

    assert _lines(text) == []
    assert err == (
        f"note: the stale rule {rule} is not offered: mining no longer finds its candidate,"
        " so it cannot be measured again, and it stays suspended\n"
    )
    assert world.snapshot() == before
    assert world.stale() == {rule}


@pytest.mark.parametrize(
    ("labels", "counted"),
    [
        (
            ("synthetic-label-x",),
            "1 stale rule whose ID is not a mined rule's is not offered: mining cannot"
            " measure it again, and it stays suspended",
        ),
        (
            ("synthetic-label-x", "mined-0007"),
            "2 stale rules whose IDs are not mined rules' are not offered: mining cannot"
            " measure them again, and they stay suspended",
        ),
    ],
    ids=["one", "two"],
)
def test_a_stale_rule_whose_id_is_the_users_own_label_is_counted_never_named(
    world: World, labels: tuple[str, ...], counted: str
) -> None:
    """The note names a stale rule only by an ID of the form ``mined-`` and a candidate ID,
    which shows a hash. A stale rule whose ID the user chose (a rule of theirs marked
    ``created-by = "mined"``, or a mined rule renamed) is counted, its ID never written."""
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    own = "".join(
        f'\n[[rule]]\nid = "{label}"\ncreated-by = "mined"\nsource = "{CHECKING}"\n'
        f'sign = "out"\nmatch = {{ creditor_id = "DE11ZZZ0000000000{n}" }}\n'
        f'target = "{FOOD}"\n'
        for n, label in enumerate(labels, 1)
    )
    world.write_rules(world.rules.read_bytes() + own.encode())
    world.history(3, mined=5)  # below mining's minimum of rows: nothing is mined
    before = world.snapshot()

    text, err = world.mine()

    assert _lines(text) == []
    assert err == (
        f"note: the stale rule {rule} is not offered: mining no longer finds its candidate,"
        f" so it cannot be measured again, and it stays suspended\nnote: {counted}\n"
    )
    assert not [label for label in labels if label in err]
    assert world.snapshot() == before
    assert world.stale() == {rule, *labels}


def test_a_rejected_stale_offer_is_hidden_and_named_on_standard_error(world: World) -> None:
    """An ``x`` on a stale rule's line hides it while its numbers stand, as any rejected
    candidate's, but never silently: the rule stays suspended, and standard error names it
    by its mined rule ID, a hash, and says nothing else of it."""
    rule, _ = _accepted_rule(world)
    world.correct(world.stage_rule_row(rule))
    offer, _ = world.mine()
    world.accepted(_edited(offer, status="x"))  # at 4 and 3
    before = world.snapshot()

    text, err = world.mine()

    assert _lines(text) == []
    assert err == _rejected_note(rule)
    assert not [secret for secret in SECRETS if secret in err]
    assert world.snapshot() == before
    assert world.stale() == {rule}
    # Once its numbers change, it is offered again, flagged, and nothing is said of it.
    world.correct(world.stage_rule_row(rule, post_date="2026-07-20"), account=HOUSEHOLD)
    text, err = world.mine()
    _, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"], err) == (
        "stale:1:2",
        "5",
        "3",
        "",
    )


@pytest.mark.parametrize("variant", UNMEASURED)
def test_a_rejected_recovery_offer_is_hidden_and_named_on_standard_error(
    world: World, variant: str
) -> None:
    """The ``stale:0:1`` line of a rule review corrected while no acceptance measured it,
    the rules file holding it or not, is the only line it is offered on: an ``x`` on it
    hides it while its numbers stand, and standard error says so, by the mined rule ID
    alone, as for any stale rule's rejected line."""
    rule, _ = _corrected_unmeasured(world, variant)
    offer, _ = world.mine()
    assert _line(offer)[1]["stale"] == "stale:0:1"
    world.accepted(_edited(offer, status="x"))  # at 4 and 3
    before = world.snapshot()

    text, err = world.mine()

    assert _lines(text) == []
    assert err == _rejected_note(rule)
    assert not [secret for secret in SECRETS if secret in err]
    assert world.snapshot() == before
    # Once its numbers change, it is offered again, flagged, and nothing is said of it.
    world.correct(world.stage_rule_row(rule, post_date="2026-07-20"), account=HOUSEHOLD)
    text, err = world.mine()
    _, columns = _line(text)
    assert (columns["stale"], columns["coverage"], columns["correct"], err) == (
        "stale:0:2",
        "5",
        "3",
        "",
    )


def test_re_acceptance_never_raises_a_rule_the_file_says_is_not_auto(world: World) -> None:
    world.history(9)
    rule, _ = _accepted_rule(world)
    content = world.rules.read_bytes().replace(b"auto = true", b"auto = false")
    world.write_rules(content)
    world.correct(world.stage_rule_row(rule))

    code, err = world.accept(_edited(world.mine()[0], status="a"))

    assert code == 0
    assert err == (
        f"note: the rule {rule} meets both bars again; its `auto = false` in the rules file"
        " is left as it is, and may be set to true by hand\n"
    )
    assert world.rules.read_bytes() == content
    assert world.stale() == frozenset()
    assert not _classify(world, world.stale()).pre_markable


# --- B4: the schema step ---------------------------------------------------------------------


@pytest.mark.parametrize("version", [2, 3])
def test_rules_accept_upgrades_an_older_store_in_the_commit_of_its_record(
    world: World, version: int
) -> None:
    text, _ = world.mine()
    world.downgrade(version)
    before = world.snapshot()
    number = _line(text)[0]

    world.refuses(_edited(text, status="y"), _refusal(number, "unknown status"))
    assert (world.snapshot(), world.version()) == (before, version)
    world.accepted(_edited(text, status="a"))

    assert world.version() == 6
    (record,) = world.acceptances()
    assert (record["corrections_baseline"], record["suspended"]) == (0, 0)


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("check", [False, True], ids=["decide", "decide --check"])
def test_decide_refuses_a_correction_against_a_rule_on_an_older_store(
    world: World, version: int, check: bool
) -> None:
    rule, _ = _accepted_rule(world)
    proposal = world.stage_rule_row(rule)
    plain = world.stage(post_date="2026-07-15", proposed_account=FOOD)
    text = world.review()
    world.downgrade(version)
    before = world.digest()
    flags = ["--check"] if check else []
    corrected = test_decide._edit(text, test_decide._id(text, proposal), status="a")
    corrected = test_decide._edit(corrected, test_decide._id(text, proposal), account=FUN)

    assert world.decide(corrected, *flags) == (2, OLD_STORE)
    assert (world.digest(), world.version()) == (before, version)

    # One that records no correction against a rule is decided as before.
    approved = test_decide._edit(text, test_decide._id(text, plain), status="a")
    approved = test_decide._edit(approved, test_decide._id(text, plain), account=FUN)
    approved = test_decide._edit(approved, test_decide._id(text, proposal), status="a")
    assert world.decide(approved, *flags) == (0, "")
    assert world.version() == version
    assert world.row(proposal)["status"] == ("pending" if check else "approved")
    assert world.row(plain)["status"] == ("pending" if check else "approved")


def test_trial_mine_reads_a_version_2_store_and_flags_every_mined_rule(world: World) -> None:
    rule, _ = _accepted_rule(world)
    world.downgrade(2)
    before = world.snapshot()

    text, _ = world.mine()

    assert _line(text)[1]["stale"] == "stale:0:0"
    assert world.snapshot() == before
    assert world.version() == 2
    assert world.stale() == {rule}


def test_trial_mine_reads_a_version_3_store_and_counts_no_correction(world: World) -> None:
    rule, _ = _accepted_rule(world)
    world.downgrade(3)
    before = world.snapshot()

    text, _ = world.mine()

    assert _lines(text) == []  # accepted, and not stale
    assert world.snapshot() == before
    assert world.stale() == frozenset()
    world.sql("DELETE FROM rule_acceptances")
    assert world.stale() == {rule}
    assert _line(world.mine()[0])[1]["stale"] == "stale:0:0"
