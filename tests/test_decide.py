"""The strict review-file parser and ``autobook decide``.

Proposal 0005 sections 10.3 and 12, the review-file specification
(``docs/design/specs/review-file/v1.md``, R1 to R6) and architecture chapter 5 (*Review
file*). The command runs over a synthetic ledger and ``config.toml`` in ``tmp_path`` and a
staging store there, read back with the standard library's ``sqlite3``; the review files
are ``autobook review-file``'s, the renderer's, or built by hand. Everything is invented.

The parser's abuse cases are those of the threat model (chapter 14): a file over the size
or line limit, a malformed or duplicated ID, a posting number out of range, an account not
in the chart, the encoding tricks, and a split that does not sum to zero.

The names this adds are imported inside test bodies, never at module level or in a
fixture, so that a missing one fails a test and not the collection.
"""

from __future__ import annotations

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

CHECKING = "Assets:Checking"
SAVINGS = "Assets:Savings"
CLEARING = "Assets:Clearing"
POUND = "Assets:Pound"
FOOD = "Expenses:Food"
FUN = "Expenses:Fun"
LIABILITY = "Expenses:Insurance:Liability"
HOUSEHOLD = "Expenses:Insurance:Household"
CLOSED = "Expenses:Closed"
FOREIGN = "Expenses:Foreign"
EQUITY = "Equity:Opening"

# name, root, the day it was closed, the currencies its `open` allows.
ACCOUNTS: tuple[tuple[str, str, str | None, str], ...] = (
    (CHECKING, "assets", None, "EUR"),
    (SAVINGS, "assets", None, "EUR"),
    (CLEARING, "assets", None, "EUR"),
    (POUND, "assets", None, "GBP"),
    (FOOD, "expenses", None, ""),
    (FUN, "expenses", None, ""),
    (LIABILITY, "expenses", None, ""),
    (HOUSEHOLD, "expenses", None, ""),
    (CLOSED, "expenses", "2026-06-30", ""),
    (FOREIGN, "expenses", None, "USD"),
    (EQUITY, "equity", None, ""),
)

# What no message may quote: a memo, a description, a typed account.
MEMO = "GEHEIMMEMO 4711"
NAME = "GEHEIMNAME"
TYPED = "Expenses:Geheimkonto"
SECRETS = (MEMO, NAME, TYPED, "Geheimkonto")

REVIEW_ID = "01JZA1B2C3D4E5F6G7H8J9K0MN"


# --- the world ----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The commands leave descriptor 1 on standard error; put it back."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


class World:
    """A ledger, a configuration and a staging store in ``tmp_path``."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.capsys = capsys
        self.config = root / "config.toml"
        self.store = root / "autobook" / "staging.sqlite3"
        ledger = ['option "operating_currency" "EUR"']
        for name, _, close, currencies in ACCOUNTS:
            ledger.append(f"2020-01-01 open {name} {currencies}".rstrip())
            if close:
                ledger.append(f"{close} close {name}")
        (root / "ledger.beancount").write_text("\n".join(ledger) + "\n", encoding="utf-8")
        self.config.write_text(
            '[ledger]\nmain = "ledger.beancount"\nowned = "autobook.beancount"\n'
            '[[sources]]\naccount = ["Assets", "Checking"]\nkind = "bank"\n'
            'bankid = "111000"\nacctid = "ACCT-0001"\naccttype = "CHECKING"\n'
            'ids = "bank"\ncurrencies = ["EUR"]\n',
            encoding="utf-8",
        )
        importlib.import_module("autobook.staging").open_store().close()

    def sql(self, query: str, *values: Any) -> list[dict[str, Any]]:
        db = sqlite3.connect(self.store)
        db.row_factory = sqlite3.Row
        try:
            with db:
                return [dict(row) for row in db.execute(query, values)]
        finally:
            db.close()

    def stage(self, **values: Any) -> str:
        """Stage one synthetic line and return its proposal ID."""
        staging = importlib.import_module("autobook.staging")
        proposal_id: str = staging.new_proposal_id()
        row: dict[str, Any] = {
            "source_account": CHECKING,
            "line_key": proposal_id,
            "statement_checksum": "c0ffee",
            "proposal_id": proposal_id,
            "post_date": "2026-07-14",
            "amount": -4290,
            "currency": "EUR",
            "name": "MUSTERMARKT",
            "raw_memo": MEMO,
            "status": "pending",
            "ts": "2026-07-15T00:00:00+00:00",
        }
        row.update(values)
        self.sql(
            f"INSERT INTO proposals ({', '.join(row)})"  # noqa: S608 - our own names
            f" VALUES ({', '.join('?' * len(row))})",
            *row.values(),
        )
        return proposal_id

    def update(self, proposal_id: str, **values: Any) -> None:
        self.sql(
            f"UPDATE proposals SET {', '.join(f'{k} = ?' for k in values)}"  # noqa: S608
            " WHERE proposal_id = ?",
            *values.values(),
            proposal_id,
        )

    def row(self, proposal_id: str) -> dict[str, Any]:
        (row,) = self.sql("SELECT * FROM proposals WHERE proposal_id = ?", proposal_id)
        return row

    def digest(self) -> str:
        return hashlib.sha256(self.store.read_bytes()).hexdigest()

    def review(self) -> str:
        """The file ``autobook review-file`` writes for the pending rows."""
        cli = importlib.import_module("autobook.cli")
        assert cli.main(["review-file", "--config", str(self.config)]) == 0
        return self.capsys.readouterr().out

    def decide(self, saved: str | bytes, *options: str) -> tuple[int, str]:
        """``autobook decide`` on ``saved``: its exit code and standard error."""
        path = self.root / "saved.review"
        path.write_bytes(saved.encode() if isinstance(saved, str) else saved)
        path.chmod(0o600)  # as a driver hands it back; the umask would not
        cli = importlib.import_module("autobook.cli")
        try:
            code = cli.main(
                ["decide", "--from", str(path), "--config", str(self.config), *options]
            )
        except SystemExit as exc:
            pytest.fail(f"autobook refused the arguments of `decide`: exit {exc.code}")
        out, err = self.capsys.readouterr()
        assert out == ""
        return code, err

    def record(self, *rows: Any) -> str:
        """Render typed rows with the renderer, record that review, return the file."""
        review_file = importlib.import_module("autobook.pipeline.review_file")
        staging = importlib.import_module("autobook.staging")
        review = review_file.write_review_file(staging.new_ulid(), rows)
        revisions = {
            row.proposal_id: {
                "row_id": review.row_ids[row.proposal_id],
                "revision": self.row(row.proposal_id)["revision"],
            }
            for row in rows
        }
        store = staging.open_store()
        try:
            with store.transaction():
                store.record_review(
                    review.review_id, revisions, review.gate_results, review.baselines
                )
        finally:
            store.close()
        return str(review.text)

    def refused(self, saved: str | bytes, code: int = 5) -> str:
        """``saved`` is refused with ``code``, staging and the ledger byte-identical,
        nothing quoted."""
        ledger = self.root / "ledger.beancount"
        before = self.digest(), ledger.read_bytes()
        found, err = self.decide(saved)
        assert (found, (self.digest(), ledger.read_bytes())) == (code, before), err
        assert "nothing was recorded" in err
        assert not [secret for secret in SECRETS if secret in err], err
        return err


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> World:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return World(tmp_path, capsys)


# --- editing a saved file -----------------------------------------------------------------


def _id(text: str, proposal_id: str) -> str:
    """The ID the file shows the proposal's row under."""
    (found,) = {
        line.split()[0] for line in text.splitlines() if re.match(rf"{proposal_id[-6:]} ", line)
    }
    return found


def _edit(text: str, line_id: str, **columns: str) -> str:
    """``text`` with columns of the line ``line_id`` typed over."""
    lines = text.split("\n")
    (at,) = [n for n, line in enumerate(lines) if line.split(" ")[0] == line_id]
    tokens = lines[at].split()
    posting = tokens[1] == ">"
    where = (
        {"status": 1, "amount": 2, "currency": 3, "account": 4}
        if posting
        else {"status": 1, "date": 2, "amount": 3, "currency": 4, "account": 5}
    )
    for column, value in columns.items():
        tokens[where[column]] = value
    lines[at] = "  ".join(tokens)
    return "\n".join(lines)


def _number(text: str, line_id: str) -> int:
    (found,) = [
        n for n, line in enumerate(text.split("\n"), 1) if line.split(" ")[0] == line_id
    ]
    return found


def _rows_reversed(text: str) -> str:
    header, *body = text.rstrip("\n").split("\n")
    return "\n".join([header, *reversed(body)]) + "\n"


def _without(text: str, *line_ids: str) -> str:
    return "\n".join(
        line
        for line in text.split("\n")
        if not any(line.split(" ")[0].split(".")[0] == i for i in line_ids)
    )


def _dropped(text: str, line_id: str) -> str:
    """``text`` without the one line ``line_id``."""
    lines = text.split("\n")
    del lines[_number(text, line_id) - 1]
    return "\n".join(lines)


# --- parser-level facts -------------------------------------------------------------------


def _coa(*more: str) -> Any:
    """The chart of the synthetic ledger, with the expense accounts ``more``, which no
    Beancount ledger can open, for the parser alone."""
    contracts = importlib.import_module("autobook.contracts")
    extra = tuple((name, "expenses", None, "") for name in more)
    return contracts.CoaContract(
        accounts=tuple(
            contracts.CoaAccount(
                path=tuple(name.split(":")),
                root=root,
                open=datetime.date(2020, 1, 1),
                close=None if close is None else datetime.date.fromisoformat(close),
                currencies=(currencies,) if currencies else (),
            )
            for name, root, close, currencies in ACCOUNTS + extra
        )
    )


def _facts(world: World, text: str, coa: Any = None) -> Any:
    decide = importlib.import_module("autobook.pipeline.decide")
    parser = importlib.import_module("autobook.pipeline.review_parser")
    staging = importlib.import_module("autobook.staging")
    store = staging.open_store()
    try:
        with store.transaction():
            return decide.load_facts(
                store, parser.read_review_id(text.encode()), _coa() if coa is None else coa
            )
    finally:
        store.close()


def _parse(world: World, text: str, facts: Any = None) -> dict[str, Any]:
    parser = importlib.import_module("autobook.pipeline.review_parser")
    facts = _facts(world, text) if facts is None else facts
    return {d.proposal_id: d for d in parser.parse_review_file(text.encode(), facts)}


def _record(world: World, facts: Any, *decisions: Any) -> list[str]:
    """The record step of ``decide`` over typed decisions, in one transaction."""
    decide = importlib.import_module("autobook.pipeline.decide")
    staging = importlib.import_module("autobook.staging")
    store = staging.open_store()
    try:
        with store.transaction():
            return list(decide.record(store, facts, decisions))
    finally:
        store.close()


def _rf() -> Any:
    return importlib.import_module("autobook.pipeline.review_file")


def _typed_row(proposal_id: str, **fields: Any) -> Any:
    values: dict[str, Any] = {
        "proposal_id": proposal_id,
        "date": datetime.date(2026, 7, 14),
        "amount": -4290,
        "currency": "EUR",
        "source_account": CHECKING,
        "description": "MUSTERMARKT",
        "multi_currency": False,
    }
    values.update(fields)
    return _rf().ReviewRow(**values)


def _fp(start: str) -> str:
    return (start + "0" * 64)[:64]


def _candidate(start: str, *, count: int = 1, **fields: Any) -> Any:
    values: dict[str, Any] = {
        "kind": "m",
        "date": datetime.date(2026, 7, 14),
        "entries": (_rf().Entry(_fp(start), _fp(start), count),),
        "amount": -4290,
        "currency": "EUR",
        "account": FUN,
        "narration": "Zeta Markt",
    }
    values.update(fields)
    return _rf().Candidate(**values)


def _screen(*candidates: Any, name: str = "exact") -> Any:
    return _rf().Screen(name, CHECKING, tuple(e for c in candidates for e in c.entries))


def _line_id(row_id: str, candidate: Any) -> str:
    return f"{row_id}.{candidate.id}"


# The comments that the renderer writes above a row of `_held_back`.
BY_RULE = "#   rule to-pound"
NO_CREATE = f"#   out of scope ({POUND} EUR: FX leg): no create"


def _held_back(*, rule: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """A no-create row of either kind the specification tells apart: the FX-leg gate holds
    the postings of a rule that decides the row (rule-excluded) or, without ``rule``, the
    row's own (FX-held). What staging holds of it, and what the renderer is handed."""
    fx_gate = importlib.import_module("autobook.pipeline.fx_gate")
    staging = importlib.import_module("autobook.staging")
    known = fx_gate.accounts_of({CHECKING: {"EUR"}}, _coa())
    posting = (tuple(POUND.split(":")), "EUR", 4290)
    (leg,) = fx_gate.held_legs(CHECKING, [posting], known)
    by = {"method": "rule", "rule_id": "to-pound"} if rule else {}
    columns = {
        "disposition": "out_of_scope",
        "proposed_account": POUND,
        "fx_gate": staging.dump_fx_gate([(leg.account, leg.currency, leg.result)]),
    }
    shown = _rf().FxLeg(POUND, leg.currency, leg.result)
    fields = {"out_of_scope": True, "destination": POUND, "fx_legs": (shown,)}
    return columns | by, fields | by


SPLITS = json.dumps(
    [
        {"account": LIABILITY.split(":"), "amount_cents": 1250},
        {"account": HOUSEHOLD.split(":"), "amount_cents": 7650},
    ]
)


def _stage_split(world: World, **values: Any) -> str:
    return world.stage(
        amount=-8900,
        disposition="create_split",
        proposed_splits=SPLITS,
        method="rule",
        rule_id="insurance",
        **values,
    )


# --- A1: by ID, never by position; the implicit withdrawal ---------------------------------


def test_reordered_and_deleted_rows_parse_to_the_same_decisions_by_id(world: World) -> None:
    food = world.stage(proposed_account=FOOD)
    fun = world.stage(post_date="2026-07-15", proposed_account=FUN)
    split = _stage_split(world, post_date="2026-07-16")
    text = world.review()
    saved = text
    for proposal in (food, fun, split):
        saved = _edit(saved, _id(text, proposal), status="a")

    def decided(file: str) -> dict[str, Any]:
        return {
            p: (d.kind, d.destination, d.splits, d.typed_over)
            for p, d in _parse(world, file).items()
        }

    expected = decided(saved)
    assert {kind for kind, *_ in expected.values()} == {"create"}
    assert decided(_rows_reversed(saved)) == expected
    deleted = decided(_without(_rows_reversed(saved), _id(text, fun)))
    assert deleted[fun][0] == "omitted"
    assert {p: d for p, d in deleted.items() if p != fun} == {
        p: d for p, d in expected.items() if p != fun
    }

    assert world.decide(_without(_rows_reversed(saved), _id(text, fun))) == (0, "")
    assert (world.row(food)["status"], world.row(food)["approved_account"]) == (
        "approved",
        FOOD,
    )
    assert world.row(split)["status"] == "approved"
    assert (world.row(fun)["status"], world.row(fun)["approved_account"]) == ("pending", None)


def test_an_approved_row_the_file_omits_or_no_longer_marks_is_withdrawn(world: World) -> None:
    omitted = world.stage(proposed_account=FOOD)
    unmarked = _stage_split(world, post_date="2026-07-15")
    kept = world.stage(post_date="2026-07-16", proposed_account=FUN)
    text = world.review()
    saved = text
    for proposal in (omitted, unmarked, kept):
        saved = _edit(saved, _id(text, proposal), status="a")
    saved = _edit(saved, _id(text, omitted), account=FUN)
    assert world.decide(saved) == (0, "")
    assert world.row(omitted)["approved_account"] == FUN
    assert world.row(unmarked)["approved_splits"] is not None

    later = _edit(_without(saved, _id(text, omitted)), _id(text, unmarked), status="?")
    assert world.decide(later) == (0, "")

    for proposal in (omitted, unmarked):
        row = world.row(proposal)
        assert (row["status"], row["approved_account"], row["approved_splits"]) == (
            "pending",
            None,
            None,
        )
        assert row["human_correction"] is None
    assert (world.row(kept)["status"], world.row(kept)["approved_account"]) == (
        "approved",
        FUN,
    )


@pytest.mark.parametrize("mark", ["omitted", "?", "a"])
def test_a_chosen_match_the_file_no_longer_carries_is_cleared(world: World, mark: str) -> None:
    proposal = world.stage(proposed_account=FOOD)
    world.stage(post_date="2026-07-15")
    text = world.review()
    # An entry the ledger holds: an approval over a lost match is refused.
    chosen = "AB-" + "0" * 25 + "C"
    ledger = world.root / "ledger.beancount"
    ledger.write_text(
        ledger.read_text(encoding="utf-8")
        + f'2026-07-14 * "chosen"\n  autobook-id: "{chosen}"\n'
        f"  {CHECKING}  -42.90 EUR\n  {FOOD}  42.90 EUR\n",
        encoding="utf-8",
    )
    world.update(proposal, status="approved", matched_entry=chosen, match_source="chosen")

    row_id = _id(text, proposal)
    saved = _without(text, row_id) if mark == "omitted" else _edit(text, row_id, status=mark)
    assert world.decide(saved) == (0, "")

    row = world.row(proposal)
    assert (row["matched_entry"], row["match_source"]) == (None, None)
    # Decided by this file alone.
    assert row["status"] == ("approved" if mark == "a" else "pending")
    assert row["approved_account"] == (FOOD if mark == "a" else None)


def test_a_rebound_row_the_file_omits_gets_its_orphaned_claim_back(world: World) -> None:
    proposal = world.stage()
    world.stage(post_date="2026-07-15")
    text = world.review()
    former = {"matched_entry": _fp("0ld"), "match_source": "search", "applied_entry": None}
    world.update(
        proposal,
        status="approved",
        matched_entry=_fp("new"),
        match_source="rebound",
        human_correction=json.dumps(former),
    )

    assert world.decide(_without(text, _id(text, proposal))) == (0, "")

    row = world.row(proposal)
    assert (row["status"], row["matched_entry"], row["match_source"]) == (
        "pending",
        _fp("0ld"),
        "search",
    )
    assert row["human_correction"] is None


def test_an_omitted_rejected_skipped_or_unverified_row_is_untouched(world: World) -> None:
    others = [world.stage(post_date=f"2026-07-1{n}") for n in (1, 2, 3)]
    listed = world.stage(proposed_account=FOOD)
    text = world.review()
    for proposal, status in zip(others, ("rejected", "skipped", "unverified"), strict=True):
        world.update(
            proposal,
            status=status,
            approved_account=FOOD if status == "unverified" else None,
            matched_entry=_fp("cd") if status != "unverified" else None,
            match_source="chosen" if status != "unverified" else None,
            human_correction='{"proposed":null,  "saved":["Expenses","Food"]}',
        )
    before = [world.row(proposal) for proposal in others]

    saved = _edit(text, _id(text, listed), status="a")
    for proposal in others:
        saved = _without(saved, _id(text, proposal))
    assert world.decide(saved) == (0, "")

    assert [world.row(proposal) for proposal in others] == before
    assert world.row(listed)["status"] == "approved"


# --- A2: each of these aborts with exit 5 and its line number ------------------------------


@pytest.fixture
def filed(world: World) -> tuple[World, str, dict[str, str]]:
    """A review of a plain row, a split row and a trade line, as saved and accepted."""
    world.sql(
        "INSERT INTO clearing_accounts (account, source_account, currency, state)"
        " VALUES (?, ?, 'EUR', 'active')",
        CLEARING,
        CHECKING,
    )
    plain = "AB-01K9B7Q4M21DVM5K9H68KHPV4Y"  # an ending with letters in it
    world.stage(proposal_id=plain, proposed_account=FOOD, name=NAME)
    split = _stage_split(world, post_date="2026-07-16")
    trade = world.stage(post_date="2026-07-18", proposed_account=CLEARING)
    text = world.review()
    ids = {
        "plain": _id(text, plain),
        "split": _id(text, split),
        "trade": _id(text, trade),
    }
    saved = text
    for row_id in ids.values():
        saved = _edit(saved, row_id, status="a")
    return world, saved, ids


def _duplicated(saved: str, line_id: str) -> str:
    lines = saved.split("\n")
    at = _number(saved, line_id) - 1
    return "\n".join(lines[: at + 1] + lines[at:])


# (what the user did, the file it gives, the line the refusal names)
ABORTS: dict[str, Any] = {
    "a typo'd account": lambda s, i: (_edit(s, i["plain"], account=TYPED), i["plain"]),
    "a typo'd account left at ?": lambda s, i: (
        _edit(s, i["plain"], status="?", account=TYPED),
        i["plain"],
    ),
    "a closed account": lambda s, i: (_edit(s, i["plain"], account=CLOSED), i["plain"]),
    "a currency the account refuses": lambda s, i: (
        _edit(s, i["plain"], account=FOREIGN),
        i["plain"],
    ),
    "the source as destination": lambda s, i: (
        _edit(s, i["plain"], account=CHECKING),
        i["plain"],
    ),
    "no account on a": lambda s, i: (_edit(s, i["plain"], account="(none)"), i["plain"]),
    "an unknown ID": lambda s, i: (
        s.replace(f"\n{i['plain']} ", "\nZZZZZZ "),
        "ZZZZZZ",
    ),
    "a duplicate ID": lambda s, i: (
        _duplicated(s, i["plain"]),
        _number(s, i["plain"]) + 1,
    ),
    "a duplicate posting line": lambda s, i: (
        _duplicated(s, i["split"] + ".1"),
        _number(s, i["split"] + ".1") + 1,
    ),
    "an unknown status": lambda s, i: (_edit(s, i["plain"], status="y"), i["plain"]),
    "m on a row line": lambda s, i: (_edit(s, i["plain"], status="m"), i["plain"]),
    "a changed date": lambda s, i: (
        _edit(s, i["plain"], date="2026-07-13"),
        i["plain"],
    ),
    "a changed amount": lambda s, i: (_edit(s, i["plain"], amount="-42,91"), i["plain"]),
    "a changed currency": lambda s, i: (_edit(s, i["plain"], currency="USD"), i["plain"]),
    # A changed part makes the split the user's (0005 section 12), and this one no
    # longer sums.
    "a changed posting amount": lambda s, i: (
        _edit(s, i["split"] + ".1", amount="12,51"),
        i["split"],
    ),
    "a changed source posting amount": lambda s, i: (
        _edit(s, i["split"] + ".0", amount="-89,01"),
        i["split"] + ".0",
    ),
    "a changed source account": lambda s, i: (
        _edit(s, i["split"] + ".0", account=SAVINGS),
        i["split"] + ".0",
    ),
    "a split's account column": lambda s, i: (
        _edit(s, i["split"], account=FOOD),
        i["split"],
    ),
    "a posting with no parent": lambda s, i: (
        "\n".join(line for line in s.split("\n") if not line.startswith(i["split"] + " ")),
        _number(s, i["split"] + ".0") - 1,
    ),
    "a parent missing a posting": lambda s, i: (
        "\n".join(line for line in s.split("\n") if not line.startswith(i["split"] + ".2 ")),
        i["split"],
    ),
    "a posting on a row without any": lambda s, i: (
        s + f"{i['plain']}.0  >  -42,90  EUR  {CHECKING}\n",
        len(s.split("\n")),
    ),
    "a trade line's destination": lambda s, i: (
        _edit(s, i["trade"], account=SAVINGS),
        i["trade"],
    ),
    "a trade line's destination at ?": lambda s, i: (
        _edit(s, i["trade"], status="?", account=SAVINGS),
        i["trade"],
    ),
}
# The reason each is refused for. With the line, it is all that the message says (R13).
DIFFERS = "the amount or currency differs from staging"
ABORT_REASONS = {
    "a typo'd account": "no such account in the ledger",
    "a typo'd account left at ?": "no such account in the ledger",
    "a closed account": "the account is not open on the row's date",
    "a currency the account refuses": "the account does not allow the row's currency",
    "the source as destination": "the destination is the source account",
    "no account on a": "a row marked `a` needs an account",
    "an unknown ID": "unknown ID",
    "a duplicate ID": "the ID occurs twice",
    "a duplicate posting line": "the ID occurs twice",
    "an unknown status": "unknown status",
    "m on a row line": "`m` goes on a candidate line, not a row line",
    "a changed date": "the date differs from staging",
    "a changed amount": DIFFERS,
    "a changed currency": DIFFERS,
    "a changed posting amount": "the split does not sum to zero",
    "a changed source posting amount": DIFFERS,
    "a changed source account": "the source account cannot be edited",
    "a split's account column": "this account column cannot be edited",
    "a posting with no parent": "a line with no parent line",
    "a parent missing a posting": "a split needs two parts or more",
    "a posting on a row without any": "a posting line on a row that has none",
    "a trade line's destination": "a trade line's clearing account is fixed",
    "a trade line's destination at ?": "a trade line's clearing account is fixed",
}


def _message(line: int, reason: str) -> str:
    """All that ``decide`` says of a file it refuses at ``line``."""
    return f"error: review file line {line}: {reason}; nothing was recorded\n"


@pytest.mark.parametrize("case", ABORTS)
def test_a_file_that_does_not_parse_aborts_with_its_line_number(
    filed: tuple[World, str, dict[str, str]], case: str
) -> None:
    world, saved, ids = filed
    changed, at = ABORTS[case](saved, ids)
    line = at if isinstance(at, int) else _number(changed, at)

    assert world.refused(changed) == _message(line, ABORT_REASONS[case])


def test_the_unchanged_file_those_aborts_start_from_is_accepted(
    filed: tuple[World, str, dict[str, str]],
) -> None:
    world, saved, _ = filed
    assert world.decide(saved) == (0, "")
    assert {r["status"] for r in world.sql("SELECT status FROM proposals")} == {"approved"}


def test_a_trade_line_whose_clearing_account_closed_is_queued_alone(world: World) -> None:
    world.sql(
        "INSERT INTO clearing_accounts (account, source_account, currency, state)"
        " VALUES (?, ?, 'EUR', 'retired')",
        CLOSED,
        CHECKING,
    )
    trade = world.stage(proposed_account=CLOSED)
    plain = world.stage(post_date="2026-07-15", proposed_account=FOOD)
    text = world.review()
    saved = _edit(_edit(text, _id(text, trade), status="a"), _id(text, plain), status="a")

    code, err = world.decide(saved)

    assert code == 0, err
    assert "queued" in err
    assert world.row(trade)["status"] == "pending"
    assert world.row(plain)["status"] == "approved"
    (review,) = world.sql("SELECT baselines FROM reviews")
    approved = {p: r["approved"] for p, r in json.loads(review["baselines"]).items()}
    assert approved == {trade: None, plain: {"decision": "create", "match": None}}


def _conversion(world: World) -> tuple[str, list[str], list[Any]]:
    """Two rows of one account that show the same entry, both offered `m`."""
    first = world.stage()
    second = world.stage(post_date="2026-07-15")
    line = _candidate("aa", account=FUN)
    rows = [
        _typed_row(first, multi_currency=True, candidates=(line,)),
        _typed_row(
            second, date=datetime.date(2026, 7, 15), multi_currency=True, candidates=(line,)
        ),
    ]
    return world.record(*rows), [first, second], [line]


def test_two_m_on_one_entry_in_one_account_and_currency_abort(world: World) -> None:
    text, (first, second), (line,) = _conversion(world)
    lines = [_line_id(_id(text, p), line) for p in (first, second)]
    one = _edit(text, lines[0], status="m")
    both = _edit(one, lines[1], status="m")
    assert _parse(world, one)[first].kind == "match"

    parser = importlib.import_module("autobook.pipeline.review_parser")
    with pytest.raises(parser.ReviewFileError, match="two `m` on one entry") as raised:
        _parse(world, both)
    assert raised.value.line == _number(both, _id(text, second))
    world.refused(both)


# --- A3: not the current review ------------------------------------------------------------


def _other_review(text: str) -> str:
    return re.sub(r"(?m)^# autobook-review \S+$", f"# autobook-review {REVIEW_ID}", text)


@pytest.mark.parametrize(
    "stale",
    ["no header", "no recorded review", "a re-proposed row", "a row not in the review"],
)
def test_a_file_that_is_not_of_a_current_review_exits_3(world: World, stale: str) -> None:
    proposal = world.stage(proposed_account=FOOD, name=NAME)
    text = world.review()
    saved = _edit(text, _id(text, proposal), status="a")
    if stale == "no header":
        saved = saved.split("\n", 1)[1]
        line, reason = 1, "no `# autobook-review <ULID>` header"
    elif stale == "no recorded review":
        saved = _other_review(saved)
        line, reason = 1, "the header names no recorded review"
    elif stale == "a re-proposed row":
        world.update(proposal, revision=1)
        line = _number(saved, _id(text, proposal))
        reason = "the row was proposed again since this review"
    else:
        later = world.stage(post_date="2026-07-15")
        saved += f"{later[-6:]}  ?  2026-07-15  -42,90 EUR  (none)  MUSTERMARKT\n"
        line, reason = saved.count("\n"), "a row that is not in this review"

    assert world.refused(saved, code=3) == _message(line, reason)
    assert world.row(proposal)["status"] == "pending"


def test_a_re_proposed_row_the_file_omits_is_not_decided(world: World) -> None:
    proposal = world.stage(proposed_account=FOOD)
    world.stage(post_date="2026-07-15")
    text = world.review()
    world.update(proposal, revision=1, status="approved", approved_account=FUN)

    assert world.decide(_without(text, _id(text, proposal))) == (0, "")
    assert world.row(proposal)["approved_account"] == FUN


# A version 1 store as admission first wrote it, before `reviews` existed (the same
# schema `tests/test_staging.py` upgrades).
VERSION_1 = """
CREATE TABLE statements (
    checksum TEXT PRIMARY KEY, source_account TEXT, producer TEXT, original_checksum TEXT,
    period_start TEXT, period_end TEXT, periodless INTEGER, coverage_start TEXT,
    opening_balance INTEGER, closing_balance INTEGER, balance_currency TEXT,
    closing_balance_date TEXT, ofx_identity TEXT, statement_currency TEXT,
    status TEXT NOT NULL CHECK (status IN ('admitted', 'rejected')), reason TEXT,
    admitted_ts TEXT,
    balance_check TEXT CHECK (balance_check IN ('passed', 'not_possible')),
    balance_check_reason TEXT, balance_anchor TEXT
);
CREATE INDEX statements_original ON statements (original_checksum);
CREATE TABLE proposals (
    source_account TEXT NOT NULL, line_key TEXT NOT NULL,
    statement_checksum TEXT NOT NULL, proposal_id TEXT NOT NULL UNIQUE,
    post_date TEXT NOT NULL, amount INTEGER NOT NULL, currency TEXT NOT NULL,
    name TEXT NOT NULL, raw_memo TEXT NOT NULL, status TEXT NOT NULL, ts TEXT NOT NULL,
    PRIMARY KEY (source_account, line_key)
);
CREATE TABLE statement_lines (
    statement_checksum TEXT NOT NULL, ordinal INTEGER NOT NULL,
    source_account TEXT NOT NULL, line_key TEXT NOT NULL,
    PRIMARY KEY (statement_checksum, ordinal)
);
CREATE TABLE correction_holds (
    hold_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('cash_correction', 'balance_conflict')),
    balance_checksums TEXT, ofx_identity TEXT, checksum TEXT NOT NULL, ts TEXT NOT NULL
);
INSERT INTO proposals VALUES ('Assets:Checking', 'k1', 'c0ffee',
    'AB-01JZA1B2C3D4E5F6G7H8J9K0MN', '2026-07-14', -4290, 'EUR', 'MUSTERMARKT', 'M',
    'pending', '2026-07-15T00:00:00+00:00');
PRAGMA user_version = 1;
"""


@pytest.mark.parametrize("check", [False, True], ids=["decide", "decide --check"])
@pytest.mark.parametrize(
    ("case", "code"),
    [("no header", 3), ("invalid UTF-8", 5), ("a review it cannot hold", 3)],
)
def test_a_version_1_store_is_left_as_it_is(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str, code: int, check: bool
) -> None:
    """A store `decide` refuses for, or only checks against, is never upgraded."""
    data = world.root / "v1"
    (data / "autobook").mkdir(parents=True, mode=0o700)
    store = data / "autobook" / "staging.sqlite3"
    db = sqlite3.connect(store)
    try:
        db.executescript(VERSION_1)
    finally:
        db.close()
    store.chmod(0o600)
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    before = store.read_bytes()
    saved = {
        "no header": b"# not a review\n",
        "invalid UTF-8": f"# autobook-review {REVIEW_ID}\n".encode() + b"\xff\n",
        "a review it cannot hold": f"# autobook-review {REVIEW_ID}\n".encode(),
    }[case]

    found, err = world.decide(saved, *(["--check"] if check else []))

    assert (found, store.read_bytes() == before) == (code, True), err
    assert "nothing was recorded" in err
    db = sqlite3.connect(store)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        db.close()


def test_decide_creates_no_store(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    proposal = world.stage(proposed_account=FOOD)
    text = world.review()
    monkeypatch.setenv("XDG_DATA_HOME", str(world.root / "elsewhere"))

    found, err = world.decide(_edit(text, _id(text, proposal), status="a"))

    assert found == 3, err
    assert "no recorded review" in err
    assert not (world.root / "elsewhere").exists()


# --- A4: what is recorded ------------------------------------------------------------------


def test_a_and_s_record_the_decision_and_the_correction(world: World) -> None:
    confirmed = world.stage(proposed_account=FOOD)
    corrected = world.stage(post_date="2026-07-15", proposed_account=FOOD)
    typed = world.stage(post_date="2026-07-16")  # nothing proposed
    split = _stage_split(world, post_date="2026-07-17")
    edited = _stage_split(world, post_date="2026-07-18")
    skipped = world.stage(post_date="2026-07-19", proposed_account=FOOD)
    text = world.review()
    saved = text
    for proposal, status in (
        (confirmed, "a"),
        (corrected, "a"),
        (typed, "a"),
        (split, "a"),
        (edited, "a"),
        (skipped, "s"),
    ):
        saved = _edit(saved, _id(text, proposal), status=status)
    saved = _edit(saved, _id(text, corrected), account=FUN)
    saved = _edit(saved, _id(text, typed), account=FOOD)
    saved = _edit(saved, _id(text, edited) + ".2", account=FUN)

    assert world.decide(saved) == (0, "")

    rows = {p: world.row(p) for p in (confirmed, corrected, typed, split, edited)}
    assert {r["status"] for r in rows.values()} == {"approved"}
    assert rows[confirmed]["approved_account"] == FOOD
    assert rows[confirmed]["human_correction"] is None
    assert rows[corrected]["approved_account"] == FUN
    assert json.loads(rows[corrected]["human_correction"]) == {
        "proposed": ["Expenses", "Food"],
        "saved": ["Expenses", "Fun"],
    }
    assert rows[corrected]["proposed_account"] == FOOD
    assert rows[typed]["approved_account"] == FOOD
    assert json.loads(rows[typed]["human_correction"])["proposed"] is None
    assert rows[split]["approved_account"] is None
    assert json.loads(rows[split]["approved_splits"]) == json.loads(SPLITS)
    assert rows[split]["human_correction"] is None
    saved_splits = json.loads(rows[edited]["approved_splits"])
    assert [p["account"] for p in saved_splits] == [LIABILITY.split(":"), FUN.split(":")]
    assert json.loads(rows[edited]["human_correction"])["saved"] == saved_splits
    assert rows[edited]["proposed_splits"] == SPLITS
    row = world.row(skipped)
    assert (row["status"], row["approved_account"]) == ("skipped", None)
    assert row["human_correction"] is None
    assert {r["revision"] for r in world.sql("SELECT revision FROM proposals")} == {0}

    # A later save of the same review replaces the decision.
    again = _edit(saved, _id(text, corrected), account=FOOD)
    again = _edit(again, _id(text, skipped), status="a")
    assert world.decide(again) == (0, "")
    assert world.row(corrected)["human_correction"] is None
    assert world.row(skipped)["status"] == "approved"


def test_check_validates_and_records_nothing(world: World) -> None:
    proposal = world.stage(proposed_account=FOOD)
    text = world.review()
    saved = _edit(text, _id(text, proposal), status="a")
    before = world.digest()

    assert world.decide(saved, "--check") == (0, "")
    assert world.digest() == before
    code, err = world.decide(_edit(saved, _id(text, proposal), account=TYPED), "--check")
    assert (code, world.digest()) == (5, before), err


def test_an_untouched_account_column_records_the_staged_account(world: World) -> None:
    """The renderer shows an account it cannot show as itself with U+FFFD; left as shown,
    the column is the staged account, never another account the shown text names. No
    Beancount ledger opens such accounts, so the chart is given to the parser."""
    hidden, hidden_part = "Expenses:Zero\u202eWidth", "Expenses:Zero\u200bWidth"
    shown = "Expenses:Zero\ufffdWidth"
    proposal = world.stage(proposed_account=hidden)
    parts = [
        {"account": hidden_part.split(":"), "amount_cents": 1250},
        {"account": HOUSEHOLD.split(":"), "amount_cents": 7650},
    ]
    split = world.stage(post_date="2026-07-15", amount=-8900, proposed_splits=json.dumps(parts))
    text = world.review()
    assert f"  {shown}  " in text
    assert f"  {shown}\n" in text  # the split's posting line
    saved = _edit(text, _id(text, proposal), status="a")
    saved = _edit(saved, _id(text, split), status="a")
    facts = _facts(world, saved, _coa(hidden, hidden_part, shown))

    decisions = _parse(world, saved, facts)

    assert (decisions[proposal].destination, decisions[proposal].typed_over) == (
        tuple(hidden.split(":")),
        False,
    )
    assert decisions[split].splits[0].account == tuple(hidden_part.split(":"))
    assert not decisions[split].typed_over
    _record(world, facts, *decisions.values())
    row = world.row(proposal)
    assert (row["approved_account"], row["human_correction"]) == (hidden, None)
    assert json.loads(world.row(split)["approved_splits"]) == parts
    assert world.row(split)["human_correction"] is None


def test_an_m_is_recorded_as_a_chosen_match(world: World) -> None:
    text, (first, second), (line,) = _conversion(world)
    saved = _edit(text, _line_id(_id(text, first), line), status="m")
    facts = _facts(world, saved)
    decisions = _parse(world, saved, facts)
    assert decisions[first].kind == "match"
    assert decisions[first].approval == {
        "decision": "match",
        "match": {"identity": _fp("aa"), "fingerprint": _fp("aa")},
    }

    assert _record(world, facts, *decisions.values()) == []

    row = world.row(first)
    assert (row["status"], row["matched_entry"], row["match_source"]) == (
        "approved",
        _fp("aa"),
        "chosen",
    )
    assert (row["approved_account"], row["human_correction"]) == (None, None)
    assert world.row(second)["status"] == "pending"
    (review,) = world.sql("SELECT baselines FROM reviews")
    approved = {p: r["approved"] for p, r in json.loads(review["baselines"]).items()}
    assert approved == {first: decisions[first].approval, second: None}

    # The entry is claimed for the account and currency: no second row may take it.
    parser = importlib.import_module("autobook.pipeline.review_parser")
    other = _edit(text, _line_id(_id(text, second), line), status="m")
    other = _without(other, _id(text, first))
    facts = _facts(world, other)
    taking = _parse(world, other, facts)[second]
    before = world.digest()
    with pytest.raises(parser.ReviewFileError, match="already claims"):
        _record(world, facts, taking)
    assert world.digest() == before


def test_an_m_on_an_orphaned_row_rebinds_it(world: World) -> None:
    proposal = world.stage()
    world.update(proposal, matched_entry=_fp("0ld"), match_source="search")
    line = _candidate("ee")
    text = world.record(
        _typed_row(
            proposal,
            orphaned=True,
            match=_rf().Match(_fp("0ld"), "search"),
            candidates=(line,),
        )
    )
    saved = _edit(text, _line_id(_id(text, proposal), line), status="m")
    facts = _facts(world, saved)
    row = dataclasses.replace(facts.staged[proposal], orphaned=True)
    facts = dataclasses.replace(facts, staged={proposal: row})

    _record(world, facts, *_parse(world, saved, facts).values())

    stored = world.row(proposal)
    assert (stored["status"], stored["matched_entry"], stored["match_source"]) == (
        "approved",
        _fp("ee"),
        "rebound",
    )
    assert json.loads(stored["human_correction"]) == {
        "matched_entry": _fp("0ld"),
        "match_source": "search",
        "applied_entry": None,
    }
    parser = importlib.import_module("autobook.pipeline.review_parser")
    for status in ("a", "s"):
        with pytest.raises(parser.ReviewFileError, match="did not offer this status"):
            _parse(world, _edit(text, _id(text, proposal), status=status), facts)


@pytest.mark.parametrize("mark", ["a", "s", "?", "omitted"])
def test_a_decision_on_an_unverified_row_is_staging_only(world: World, mark: str) -> None:
    proposal = world.stage(proposed_account=FOOD)
    world.stage(post_date="2026-07-15")
    text = world.review()
    world.update(proposal, status="unverified")
    before = world.row(proposal)

    row_id = _id(text, proposal)
    saved = _without(text, row_id) if mark == "omitted" else _edit(text, row_id, status=mark)
    assert world.decide(saved) == (0, "")

    row = world.row(proposal)
    (review,) = world.sql("SELECT baselines FROM reviews")
    approval = json.loads(review["baselines"])[proposal]["approved"]
    if mark == "a":
        assert row == {**before, "approved_account": FOOD}
        assert approval == {"decision": "create", "match": None}
    else:
        assert (row, approval) == (before, None)


def test_an_unverified_row_is_reapproved_only_as_it_stands(world: World) -> None:
    proposal = world.stage(proposed_account=FOOD)
    text = world.review()
    world.update(proposal, status="unverified", approved_account=FOOD)
    row_id = _id(text, proposal)

    world.refused(_edit(text, row_id, status="a", account=FUN))
    world.update(proposal, approved_account=FUN)
    world.refused(_edit(text, row_id, status="a"))
    assert world.row(proposal)["approved_account"] == FUN


def test_an_applied_row_takes_no_other_decision(world: World) -> None:
    proposal = world.stage(proposed_account=FOOD)
    text = world.review()
    world.update(proposal, status="applied", approved_account=FOOD)
    before = world.digest()
    row_id = _id(text, proposal)

    assert world.decide(_edit(text, row_id, status="a")) == (0, "")
    assert world.decide(_without(text, row_id)) == (0, "")
    assert world.digest() == before
    assert "autobook undo" in world.refused(_edit(text, row_id, status="s"))
    assert "no decision on a bank line" in world.refused(_edit(text, row_id, status="x"))


def test_corrections_become_corrected_index_rows_never_corpus_rows(
    world: World, tmp_path: Path
) -> None:
    confirmed = world.stage(proposed_account=FOOD)
    corrected = world.stage(post_date="2026-07-15", amount=1500, proposed_account=FOOD)
    skipped = world.stage(post_date="2026-07-16", proposed_account=FOOD)
    text = world.review()
    saved = _edit(text, _id(text, confirmed), status="a")
    saved = _edit(saved, _id(text, corrected), status="a", account=FUN)
    saved = _edit(saved, _id(text, skipped), status="s", account=FUN)
    assert world.decide(saved) == (0, "")

    decide = importlib.import_module("autobook.pipeline.decide")
    classifier = importlib.import_module("autobook.pipeline.classifier")
    normaliser = importlib.import_module("autobook.pipeline.normaliser").load(tmp_path / "none")
    staging = importlib.import_module("autobook.staging")
    store = staging.open_store()
    try:
        with store.transaction():
            (row,) = decide.corrected_rows(store, normaliser)
    finally:
        store.close()

    assert isinstance(row, classifier.IndexRow)
    assert row.provenance == "corrected"
    assert row.destination_account == ("Expenses", "Fun")
    assert row.source_account == ("Assets", "Checking")
    assert (row.sign, row.post_date) == ("in", datetime.date(2026, 7, 15))
    assert row.token == normaliser.normalise(MEMO, row.source_account).token
    assert row.normaliser_version == normaliser.version


# --- A4: candidate lines and `u`, at parser level ------------------------------------------


def test_candidate_lines_and_the_approved_set_parse_as_the_specification_says(
    world: World,
) -> None:
    proposal = world.stage()
    exact = _candidate("aa")
    conversion = _candidate(
        "bb",
        account=None,
        postings=(
            _rf().Posting(CHECKING, -4290, "EUR"),
            _rf().Posting(SAVINGS, 3700, "GBP"),
        ),
    )
    text = world.record(
        _typed_row(
            proposal,
            multi_currency=True,
            candidates=(exact, conversion),
            screens=(_screen(exact, conversion),),
        )
    )
    row_id = _id(text, proposal)
    shown = json.loads(world.sql("SELECT baselines FROM reviews")[0]["baselines"])[proposal]

    chosen = _parse(world, _edit(text, _line_id(row_id, conversion), status="m"))[proposal]
    assert (chosen.kind, chosen.match.identity) == ("match", _fp("bb"))
    assert chosen.approved_set == shown["shown"]

    created = _parse(world, _edit(text, row_id, status="a", account=FOOD))[proposal]
    assert created.approval == {"decision": "create", "match": None}
    assert created.approved_set == shown["shown"]

    kept = _parse(world, text)[proposal]
    assert (kept.kind, kept.approval, kept.approved_set) == ("keep", None, None)

    # An edit that changes what the review searched is no approval over that set (R3).
    typed_over = _parse(world, _edit(text, row_id, status="a", account=SAVINGS))[proposal]
    assert (typed_over.searches_changed, typed_over.approval) == (True, None)

    parser = importlib.import_module("autobook.pipeline.review_parser")
    line, other = _line_id(row_id, exact), _line_id(row_id, conversion)
    marked = _edit(text, other, status="m")
    for changed, reason in (
        (_edit(_edit(text, line, status="m"), row_id, status="a"), "no other decision"),
        (_edit(text, line, amount="-42,91"), "amount or currency differs"),
        (_edit(text, line, account=FOOD), "account differs"),
        (_edit(text, f"{other}.1", amount="36,00"), "amount or currency differs"),
        (_edit(marked, f"{other}.1", amount="36,00"), "amount or currency differs"),
        (_dropped(text, line), "a candidate line of the row is missing"),
        (text.replace(line, line[:-1] + "f"), "did not show"),
        (_edit(text, line, status="u"), "not offered"),
        (_edit(text, row_id, status="a", account=CLOSED), "not open on the row's date"),
    ):
        with pytest.raises(parser.ReviewFileError, match=reason):
            _parse(world, changed)


def test_identical_entries_take_no_m(world: World) -> None:
    """On two rows whose offer, `full`, allows it: a line of a multi-currency source, and a
    trade line (C17)."""
    world.sql(
        "INSERT INTO clearing_accounts (account, source_account, currency, state)"
        " VALUES (?, ?, 'EUR', 'active')",
        CLEARING,
        CHECKING,
    )
    parser = importlib.import_module("autobook.pipeline.review_parser")
    twice = _candidate("aa", count=2)
    trade: dict[str, Any] = {"trade_queued": True, "clearing_destination": CLEARING}
    for destination, fields in ((FOOD, {"multi_currency": True}), (CLEARING, trade)):
        proposal = world.stage(proposed_account=destination)
        row = _typed_row(proposal, destination=destination, candidates=(twice,), **fields)
        assert _rf()._offer(row) == "full"
        text = world.record(row)
        with pytest.raises(parser.ReviewFileError, match="identical entries"):
            _parse(world, _edit(text, _line_id(_id(text, proposal), twice), status="m"))


def test_a_review_recorded_with_the_evidence_only_offer_still_parses(world: World) -> None:
    """No renderer writes the offer any more, and no decision leaves a row ``rejected``;
    a review recorded before, over a store not yet upgraded, holds both."""
    proposal = world.stage()
    line = _candidate("cc")
    text = world.record(_typed_row(proposal, candidates=(line,), screens=(_screen(line),)))
    world.update(proposal, status="rejected")
    world.sql(
        "UPDATE reviews SET baselines = json_set(baselines, ?, 'evidence_only')",
        f'$."{proposal}".offer',
    )
    line_id = _line_id(_id(text, proposal), line)
    saved = _edit(text, line_id, status="u")

    decision = _parse(world, saved)[proposal]

    assert decision.kind == "keep"
    assert decision.unrelated == (
        {
            "account": ["Assets", "Checking"],
            "entries": [{"identity": _fp("cc"), "fingerprint": _fp("cc"), "count": 1}],
        },
    )
    assert decision.judgement_lines == (line.id,)
    parser = importlib.import_module("autobook.pipeline.review_parser")
    with pytest.raises(parser.ReviewFileError, match="did not offer this status"):
        _parse(world, _edit(saved, _id(text, proposal), status="a"))
    # The command records no `u` yet; saved as written, the file records nothing.
    world.refused(saved)
    before = world.digest()
    assert world.decide(text) == (0, "")
    assert world.digest() == before


def test_an_automatic_trade_match_is_confirmed_or_overridden(world: World) -> None:
    world.sql(
        "INSERT INTO clearing_accounts (account, source_account, currency, state)"
        " VALUES (?, ?, 'EUR', 'active')",
        CLEARING,
        CHECKING,
    )
    proposal = world.stage(proposed_account=CLEARING)
    world.update(proposal, matched_entry=_fp("dd"), match_source="search")
    line = _candidate("dd")
    text = world.record(
        _typed_row(
            proposal,
            trade_match=True,
            destination=CLEARING,
            match=_rf().Match(_fp("dd"), "search"),
            candidates=(line,),
            screens=(_screen(line),),
        )
    )
    row_id = _id(text, proposal)
    line_id = _line_id(row_id, line)

    facts = _facts(world, text)
    confirmed = _parse(world, _edit(text, row_id, status="a"), facts)[proposal]
    assert (confirmed.kind, confirmed.match.identity) == ("confirm", _fp("dd"))
    override = _edit(_edit(text, row_id, status="a"), line_id, status="u")
    created = _parse(world, override)[proposal]
    assert (created.kind, created.unrelated) == ("create", ())

    parser = importlib.import_module("autobook.pipeline.review_parser")
    for changed, reason in (
        (_edit(text, line_id, status="u"), "not offered"),
        (_edit(text, row_id, account=FOOD), "clearing account is fixed"),
    ):
        with pytest.raises(parser.ReviewFileError, match=reason):
            _parse(world, changed)

    assert _record(world, facts, confirmed) == []
    row = world.row(proposal)
    assert (row["status"], row["matched_entry"], row["match_source"]) == (
        "approved",
        _fp("dd"),
        "search",
    )


def test_a_on_an_account_typed_over_creates_to_it_and_confirms_no_match(
    world: World,
) -> None:
    """C129 and L1: `a` with the account typed over is a create to the typed account,
    never a confirm of the match the review proposed; a closed one is refused."""
    proposal = world.stage(proposed_account=FOOD)
    world.update(proposal, matched_entry=_fp("dd"), match_source="search")
    line = _candidate("dd")
    text = world.record(
        _typed_row(
            proposal,
            destination=FOOD,
            match=_rf().Match(_fp("dd"), "search"),
            candidates=(line,),
            screens=(_screen(line),),
        )
    )
    row_id = _id(text, proposal)
    facts = _facts(world, text)
    confirmed = _parse(world, _edit(text, row_id, status="a"), facts)[proposal]
    assert (confirmed.kind, confirmed.match.identity) == ("confirm", _fp("dd"))

    edited = _parse(world, _edit(text, row_id, status="a", account=FUN), facts)[proposal]

    assert (edited.kind, edited.match, edited.destination) == (
        "create",
        None,
        ("Expenses", "Fun"),
    )
    assert (edited.typed_over, edited.searches_changed) == (True, False)
    assert edited.approval == {"decision": "create", "match": None}
    parser = importlib.import_module("autobook.pipeline.review_parser")
    with pytest.raises(parser.ReviewFileError, match="not open on the row's date"):
        _parse(world, _edit(text, row_id, status="a", account=CLOSED), facts)

    assert _record(world, facts, edited) == []
    row = world.row(proposal)
    assert (row["status"], row["approved_account"]) == ("approved", FUN)
    assert (row["matched_entry"], row["match_source"]) == (None, None)
    assert json.loads(row["human_correction"]) == {
        "proposed": ["Expenses", "Food"],
        "saved": ["Expenses", "Fun"],
    }


@pytest.mark.parametrize(
    "later",
    [
        {"status": "rejected"},
        {"status": "rejected", "matched_entry": None, "match_source": None},
        {"status": "pending", "matched_entry": None, "match_source": None},
        {"status": "approved", "match_source": "search"},
    ],
    ids=["rejected", "rejected, released", "withdrawn", "another source"],
)
def test_an_older_review_never_reasserts_a_match_a_later_decision_ended(
    world: World, later: dict[str, Any]
) -> None:
    """G2: the `m` a review pre-marked, saved after a later decision that kept the row's
    revision, is refused, never recorded over that decision (C205 to C207)."""
    proposal = world.stage(proposed_account=FOOD)
    world.update(proposal, status="approved", matched_entry=_fp("aa"), match_source="chosen")
    line = _candidate("aa")
    text = world.record(
        _typed_row(
            proposal,
            status="approved",
            match=_rf().Match(_fp("aa"), "chosen"),
            candidates=(line,),
        )
    )
    line_id = _line_id(_id(text, proposal), line)
    assert re.search(rf"(?m)^{re.escape(line_id)} +m ", text)  # pre-marked
    facts = _facts(world, text)
    decision = _parse(world, text, facts)[proposal]
    assert (decision.kind, decision.match.line) == ("match", line.id)
    # While the row holds the match, the file saved as written sees it again.
    assert _record(world, facts, decision) == []

    world.update(proposal, **later)
    facts = _facts(world, text)
    before = world.digest()
    parser = importlib.import_module("autobook.pipeline.review_parser")
    with pytest.raises(parser.ReviewFileError, match="no longer holds the match"):
        _record(world, facts, *_parse(world, text, facts).values())
    assert world.digest() == before


def test_an_unedited_file_of_every_row_kind_parses(world: World) -> None:
    """The renderer's output is the parser's input, whatever the row kind."""
    rf = _rf()
    ids = [world.stage(post_date=f"2026-07-{day}") for day in range(10, 18)]
    for proposal in ids:
        world.update(proposal, post_date="2026-07-14")
    world.update(ids[3], status="approved", matched_entry=_fp("22"), match_source="chosen")
    # What the typed rows below show as proposed, staging holds too.
    world.sql(
        "INSERT INTO clearing_accounts (account, source_account, currency, state)"
        " VALUES (?, ?, 'EUR', 'active')",
        CLEARING,
        CHECKING,
    )
    world.update(ids[4], proposed_account=CLEARING)
    world.update(
        ids[5],
        proposed_splits=json.dumps(
            [
                {"account": FOOD.split(":"), "amount_cents": 4000},
                {"account": FUN.split(":"), "amount_cents": 290},
            ]
        ),
    )
    world.update(ids[7], proposed_account=SAVINGS)
    units = _candidate(
        "33",
        kind="e",
        amount=None,
        currency=None,
        account=None,
        postings=(rf.Posting(SAVINGS, "0.125", "HOOL"), rf.Posting(FUN, -500, "USD")),
        narration="evil\n000000  a  2026-07-14  -1,00 EUR  Expenses:Fun",
    )
    elsewhere = _candidate("44", kind="e", destinations=(SAVINGS,))
    twice = _candidate("22", count=2)
    text = world.record(
        _typed_row(ids[0], orphaned=True, match=rf.Match(_fp("11"), "search")),
        _typed_row(ids[1], out_of_scope=True, candidates=(_candidate("55"),)),
        _typed_row(ids[2], candidates=(_candidate("66", unrelated=True),)),
        _typed_row(
            ids[3],
            status="approved",
            match=rf.Match(_fp("22"), "chosen"),
            candidates=(twice,),
            multi_currency=True,
        ),
        _typed_row(ids[4], clearing_destination=CLEARING, screens=(_screen(),)),
        _typed_row(
            ids[5],
            splits=(rf.Posting(FOOD, 4000, "EUR"), rf.Posting(FUN, 290, "EUR")),
            method="rule",
        ),
        _typed_row(
            ids[6],
            screens=(_screen(units, name="settlement"),),
            candidates=(units,),
            deferring_evidence=True,
        ),
        _typed_row(ids[7], candidates=(elsewhere,), destination=SAVINGS),
    )

    decisions = _parse(world, text)

    assert set(decisions) == set(ids)
    assert decisions[ids[3]].kind == "match"  # held: an identical entry shares its line
    assert {decisions[p].kind for p in ids if p != ids[3]} == {"keep"}


# --- A5: the parser's abuse cases ------------------------------------------------------------


def _abused(saved: str, ids: dict[str, str]) -> dict[str, bytes]:
    plain = ids["plain"]
    size_limit, line_limit = 4 * 1024 * 1024, 8192
    encoded = saved.encode()
    return {
        "over the size limit": encoded + b"# padding\n" * (size_limit // 10 + 1),
        "over the line limit": encoded + b"#" + b"x" * line_limit + b"\n",
        "a malformed ID": saved.replace(f"\n{plain} ", "\n../etc ").encode(),
        "an ID in lower case": saved.replace(f"\n{plain} ", f"\n{plain.lower()} ").encode(),
        "an ID of five characters": saved.replace(f"\n{plain} ", f"\n{plain[1:]} ").encode(),
        "a longer ending of the row's ID": saved.replace(
            f"\n{plain} ", f"\n8{plain} "
        ).encode(),
        "a malformed candidate ID": (
            saved + f"{plain}.m12  -  2026-07-14  -1,00 EUR  x\n"
        ).encode(),
        "a malformed posting number": saved.replace(
            f"{ids['split']}.1 ", f"{ids['split']}.01 "
        ).encode(),
        "a posting number of five digits": saved.replace(
            f"{ids['split']}.1 ", f"{ids['split']}.10000 "
        ).encode(),
        "an endless posting number": (
            saved + f"{ids['split']}.{'1' * 5000}  >  12,50  EUR  {FOOD}\n"
        ).encode(),
        "a posting number out of range": (
            saved + f"{ids['split']}.7  >  12,50  EUR  {FOOD}\n"
        ).encode(),
        "an account not in the chart": _edit(saved, plain, account=TYPED).encode(),
        "a split destination not in the chart": _edit(
            saved, ids["split"] + ".1", account=TYPED
        ).encode(),
        "invalid UTF-8": encoded.replace(NAME.encode(), b"\xff\xfe"),
        "a byte order mark": b"\xef\xbb\xbf" + encoded,
        "a NUL": encoded.replace(f"  {FOOD}".encode(), f"  {FOOD}\x00".encode()),
        "a tab": saved.replace(f"\n{plain} ", f"\n{plain}\t").encode(),
        "CRLF line endings": encoded.replace(b"\n", b"\r\n"),
        "a bidi control": _edit(saved, plain, account="Expenses:\u202eFood").encode(),
        "a homoglyph": _edit(saved, plain, account="Expenses:F\u03bfod").encode(),
        "a no-break space between columns": saved.replace(
            f"\n{plain}  ", f"\n{plain}\u00a0 "
        ).encode(),
        "a no-break space in an account": _edit(
            saved, plain, account="Expenses:\u00a0Food"
        ).encode(),
        "no final line feed": encoded.rstrip(b"\n"),
    }


# Each abuse case, the reason the parser gives for it, so that each reaches the check its name
# says, and the line at fault: the first, that of the row or of the split's first part, the
# last, one added after it, or the one that holds the first byte over the limit.
CONTROL = "a control or format character (a tab, CR and bidi controls included)"
ABUSES = {
    "over the size limit": ("the file is larger than 4194304 bytes", "over"),
    "over the line limit": ("the line is longer than 8192 bytes", "added"),
    "a malformed ID": ("malformed ID", "row"),
    "an ID in lower case": ("malformed ID", "row"),
    "an ID of five characters": ("malformed ID", "row"),
    "a longer ending of the row's ID": ("unknown ID", "row"),
    "a malformed candidate ID": ("malformed ID", "added"),
    "a malformed posting number": ("malformed ID", "part"),
    "a posting number of five digits": ("malformed ID", "part"),
    "an endless posting number": ("malformed ID", "added"),
    "a posting number out of range": ("posting number out of range", "added"),
    "an account not in the chart": ("no such account in the ledger", "row"),
    "a split destination not in the chart": ("no such account in the ledger", "part"),
    "invalid UTF-8": ("the file is not UTF-8", "row"),
    "a byte order mark": ("the file starts with a byte order mark", "first"),
    "a NUL": (CONTROL, "row"),
    "a tab": (CONTROL, "row"),
    "CRLF line endings": (CONTROL, "first"),
    "a bidi control": (CONTROL, "row"),
    "a homoglyph": ("no such account in the ledger", "row"),
    "a no-break space between columns": ("malformed ID", "row"),
    "a no-break space in an account": ("no such account in the ledger", "row"),
    "no final line feed": ("the last line does not end with a line feed", "last"),
}


@pytest.mark.parametrize("case", list(ABUSES))
def test_the_parsers_abuse_cases_abort_and_record_nothing(
    filed: tuple[World, str, dict[str, str]], case: str
) -> None:
    world, saved, ids = filed
    abused = _abused(saved, ids)[case]
    assert abused != saved.encode()
    reason, at = ABUSES[case]
    last = saved.count("\n")
    line = {
        "first": 1,
        "row": _number(saved, ids["plain"]),
        "part": _number(saved, f"{ids['split']}.1"),
        "last": last,
        "added": last + 1,
        "over": abused[: 4 * 1024 * 1024].count(b"\n") + 1,
    }[at]

    assert world.refused(abused) == _message(line, reason)


def test_a_split_that_does_not_sum_to_zero_aborts(world: World) -> None:
    proposal = _stage_split(world)
    # The renderer writes no such split, so staging is changed after the review.
    text = world.review()
    short = json.loads(SPLITS)
    short[1]["amount_cents"] = 7649
    world.update(proposal, proposed_splits=json.dumps(short))
    saved = _edit(text, _id(text, proposal) + ".2", amount="76,49")

    assert "does not sum to zero" in world.refused(saved)


def _written(text: str, row_id: str, *parts: str, source: str = "-42,90 EUR") -> str:
    """``text`` with the row ``row_id`` marked `a` and booked as a split the user writes:
    the source posting ``source``, then ``parts`` (each `amount currency account`), in
    place of any posting lines the row showed."""
    saved = _edit(text, row_id, status="a", account="(split)")
    kept = [line for line in saved.split("\n") if not line.startswith(row_id + ".")]
    postings = [f"{source}  {CHECKING}", *parts]
    return "\n".join(kept) + "".join(
        f"{row_id}.{n}  >  {posting}\n" for n, posting in enumerate(postings)
    )


def test_a_split_the_user_writes_is_recorded_as_saved(world: World) -> None:
    plain = world.stage(proposed_account=FOOD)
    rule = _stage_split(world, post_date="2026-07-16")
    text = world.review()
    saved = _written(text, _id(text, plain), f"30,00 EUR  {FOOD}", f"12,90 EUR  {FUN}")
    saved = _written(
        saved,
        _id(text, rule),
        f"20,00 EUR  {LIABILITY}",
        f"60,00 EUR  {HOUSEHOLD}",
        f"9,00 EUR  {FUN}",
        source="-89,00 EUR",
    )

    code, err = world.decide(saved)

    assert code == 0, err
    staging = importlib.import_module("autobook.staging")
    expected = {
        plain: ((("Expenses", "Food"), 3000), (("Expenses", "Fun"), 1290)),
        rule: (
            (("Expenses", "Insurance", "Liability"), 2000),
            (("Expenses", "Insurance", "Household"), 6000),
            (("Expenses", "Fun"), 900),
        ),
    }
    for proposal, splits in expected.items():
        row = world.row(proposal)
        assert (row["status"], row["approved_account"]) == ("approved", None)
        assert staging.load_splits(row["approved_splits"]) == splits
        assert json.loads(row["human_correction"])["saved"] == [
            {"account": list(account), "amount_cents": cents} for account, cents in splits
        ]


NO_PART = "a part is not a non-zero amount in whole cents in the row's currency"
# (the split the user writes on a -42,90 EUR row, the reason the parser gives, the line at
# fault after the row's ID)
WRITTEN_ABORTS: dict[str, tuple[tuple[str, ...], str, str]] = {
    "one part": ((f"42,90 EUR  {FOOD}",), "a split needs two parts or more", ""),
    "a zero part": ((f"0,00 EUR  {FOOD}", f"42,90 EUR  {FUN}"), NO_PART, ".1"),
    "a part not in whole cents": ((f"30,5 EUR  {FOOD}", f"12,40 EUR  {FUN}"), NO_PART, ".1"),
    "a part in another currency": (
        (f"30,00 USD  {FOOD}", f"12,90 EUR  {FUN}"),
        NO_PART,
        ".1",
    ),
    "parts that do not sum": (
        (f"30,00 EUR  {FOOD}", f"12,91 EUR  {FUN}"),
        "the split does not sum to zero",
        "",
    ),
    "a part to equity": (
        (f"30,00 EUR  {FOOD}", f"12,90 EUR  {EQUITY}"),
        "a part of a split cannot book to equity",
        ".2",
    ),
    "a part to the source account": (
        (f"30,00 EUR  {FOOD}", f"12,90 EUR  {CHECKING}"),
        "the destination is the source account",
        ".2",
    ),
    "a part not in the chart": (
        (f"30,00 EUR  {TYPED}", f"12,90 EUR  {FUN}"),
        "no such account in the ledger",
        ".1",
    ),
}
# (what a line of a split that is accepted says after the row's ID, what the user makes of it,
# the reason, the line at fault)
CHANGED_LINES: dict[str, tuple[str, str, str, str]] = {
    "a gap": (".2 ", ".3 ", "posting number out of range", ".3"),
    "a changed source posting": (".0  >  -42,90 EUR", ".0  >  -42,91 EUR", DIFFERS, ".0"),
    "a source posting in another currency": (
        ".0  >  -42,90 EUR",
        ".0  >  -42,90 USD",
        DIFFERS,
        ".0",
    ),
    "a source posting in another account": (
        f".0  >  -42,90 EUR  {CHECKING}",
        f".0  >  -42,90 EUR  {HOUSEHOLD}",
        "the source account cannot be edited",
        ".0",
    ),
}


@pytest.mark.parametrize("case", [*WRITTEN_ABORTS, *CHANGED_LINES])
def test_a_split_the_user_writes_that_breaks_a_rule_aborts(world: World, case: str) -> None:
    proposal = world.stage(proposed_account=FOOD)
    text = world.review()
    row_id = _id(text, proposal)
    if case in WRITTEN_ABORTS:
        parts, reason, at = WRITTEN_ABORTS[case]
        saved = _written(text, row_id, *parts)
    else:
        written, changed, reason, at = CHANGED_LINES[case]
        accepted = _written(text, row_id, f"30,00 EUR  {FOOD}", f"12,90 EUR  {FUN}")
        saved = accepted.replace(row_id + written, row_id + changed)
        assert saved != accepted

    assert world.refused(saved) == _message(_number(saved, row_id + at), reason)


@pytest.mark.parametrize("change", ["closed", "no longer declares the currency"])
def test_a_create_whose_source_account_changed_since_staging_is_queued(
    world: World, change: str
) -> None:
    plain = world.stage(proposed_account=FOOD)
    split = _stage_split(world, post_date="2026-07-16")
    text = world.review()
    ledger = world.root / "ledger.beancount"
    opening = f"2020-01-01 open {CHECKING} EUR\n"
    before = ledger.read_text(encoding="utf-8")
    assert opening in before
    if change == "closed":
        after = before + f"2026-07-01 close {CHECKING}\n"
    else:
        after = before.replace(opening, f"2020-01-01 open {CHECKING}\n")
    ledger.write_text(after, encoding="utf-8")
    saved = _edit(_edit(text, _id(text, plain), status="a"), _id(text, split), status="a")

    code, err = world.decide(saved)

    assert code == 0, err
    assert "queued, its source or clearing account" in err
    for proposal in (plain, split):
        row = world.row(proposal)
        assert (row["status"], row["approved_account"], row["approved_splits"]) == (
            "pending",
            None,
            None,
        )
    (review,) = world.sql("SELECT baselines FROM reviews")
    assert [r["approved"] for r in json.loads(review["baselines"]).values()] == [None, None]


def test_a_memo_with_an_injected_row_round_trips_as_one_row(world: World) -> None:
    forged = "MARKT\n000000  a  2026-07-14  -1,00 EUR  Expenses:Fun  forged\u2028\u202e\x00"
    ids = [
        world.stage(name=forged, raw_memo=forged, proposed_account=FOOD),
        world.stage(post_date="2026-07-15", name=forged, proposed_account=FUN),
    ]
    text = world.review()

    assert set(_parse(world, text)) == set(ids)
    assert world.decide(text) == (0, "")
    assert {r["status"] for r in world.sql("SELECT status FROM proposals")} == {"pending"}


@pytest.mark.parametrize(
    "name",
    ["X" * 9000, "Ä" * 9000, "€" * 9000],
    ids=["ASCII", "two-byte", "three-byte"],
)
def test_a_long_description_round_trips(world: World, name: str) -> None:
    """`review-file` writes no line its own parser refuses: a counterparty's long name is
    cut short, and the file is decided as written."""
    proposal = world.stage(name=name, raw_memo=name, proposed_account=FOOD)
    world.stage(post_date="2026-07-15", proposed_account=FUN)
    text = world.review()
    assert max(len(line.encode()) for line in text.split("\n")) <= 8192 // 2
    cut = text.split("\n")[_number(text, _id(text, proposal)) - 1]
    assert cut.endswith("…")
    assert "\ufffd" not in cut  # whole characters before it

    assert world.decide(text) == (0, "")
    assert world.decide(_edit(text, _id(text, proposal), status="a")) == (0, "")
    assert (world.row(proposal)["status"], world.row(proposal)["approved_account"]) == (
        "approved",
        FOOD,
    )


def _long_account(world: World) -> str:
    """Open in the ledger an expense account that alone takes a line over the 4096 bytes
    a description is cut to."""
    account = "Expenses:" + "L" * (4200 - len("Expenses:"))
    with (world.root / "ledger.beancount").open("a", encoding="utf-8") as ledger:
        ledger.write(f"2020-01-01 open {account}\n")
    return account


def test_a_split_to_a_very_long_account_round_trips(world: World) -> None:
    """A posting line has no description, so nothing of it is cut and nothing marks it:
    `decide` reads the proposed split `review-file` wrote."""
    account = _long_account(world)
    splits = json.dumps(
        [
            {"account": account.split(":"), "amount_cents": 1250},
            {"account": HOUSEHOLD.split(":"), "amount_cents": 7650},
        ]
    )
    proposal = world.stage(
        amount=-8900,
        disposition="create_split",
        proposed_splits=splits,
        method="rule",
        rule_id="insurance",
    )
    text = world.review()
    row_id = _id(text, proposal)
    lines = text.split("\n")
    posting = lines[_number(text, f"{row_id}.1") - 1]
    assert posting.split() == [f"{row_id}.1", ">", "12,50", "EUR", account]
    assert posting.endswith(account)
    assert len(posting.encode()) > 8192 // 2
    # The row line does have a description, and no room for it: `…` stands in its place.
    assert lines[_number(text, row_id) - 1].endswith("  …")

    assert world.decide(text) == (0, "")
    assert world.decide(_edit(text, row_id, status="a")) == (0, "")
    row = world.row(proposal)
    assert row["status"] == "approved"
    staging = importlib.import_module("autobook.staging")
    assert staging.load_splits(row["approved_splits"]) == staging.load_splits(splits)


def test_a_candidates_long_posting_line_is_not_marked_as_cut(world: World) -> None:
    account = _long_account(world)
    proposal = world.stage(proposed_account=FOOD)
    posting = _rf().Posting
    candidate = _candidate(
        "ab",
        amount=None,
        currency=None,
        account=None,
        postings=(posting(CHECKING, -4290, "EUR"), posting(account, 4290, "EUR")),
    )
    text = world.record(_typed_row(proposal, candidates=(candidate,)))
    line_id = f"{_line_id(_id(text, proposal), candidate)}.1"
    line = text.split("\n")[_number(text, line_id) - 1]
    assert line.split() == [line_id, ">", "42,90", "EUR", account]
    assert line.endswith(account)
    assert len(line.encode()) > 8192 // 2

    decisions = _parse(world, text, _facts(world, text, _coa(account)))
    assert decisions[proposal].kind == "keep"


@pytest.mark.parametrize(
    "blank", ["", "   ", "\u00a0\u3000"], ids=["empty", "spaces", "other white space"]
)
def test_a_long_line_without_a_description_is_not_marked_as_cut(
    world: World, blank: str
) -> None:
    """A row line as `review-file` writes it, and a candidate line as the renderer does:
    where there is no description, the line ends with its account."""
    account = _long_account(world)
    proposal = world.stage(name=blank, proposed_account=account)
    written = world.review()
    candidate = _candidate("ab", account=account, narration=blank)
    rendered = world.record(
        _typed_row(proposal, description=blank, destination=account, candidates=(candidate,))
    )
    for text, line_id in (
        (written, _id(written, proposal)),
        (rendered, _line_id(_id(rendered, proposal), candidate)),
    ):
        line = text.split("\n")[_number(text, line_id) - 1]
        assert len(line.encode()) > 8192 // 2
        assert line.endswith(account), line[-8:]


def test_a_review_too_large_to_read_back_is_not_written(world: World) -> None:
    """Nor a file over the parser's size limit: `review-file` refuses, records nothing."""
    staging = importlib.import_module("autobook.staging")
    rows = [
        (
            CHECKING,
            proposal,
            "c0ffee",
            proposal,
            "2026-07-14",
            -4290,
            "EUR",
            "Y" * 9000,
            MEMO,
            "pending",
            "2026-07-15T00:00:00+00:00",
        )
        for proposal in (staging.new_proposal_id() for _ in range(1100))
    ]
    db = sqlite3.connect(world.store)
    try:
        with db:
            db.executemany(
                "INSERT INTO proposals (source_account, line_key, statement_checksum,"
                " proposal_id, post_date, amount, currency, name, raw_memo, status, ts)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
    finally:
        db.close()
    before = world.digest()
    cli = importlib.import_module("autobook.cli")

    assert cli.main(["review-file", "--config", str(world.config)]) == 2
    out, err = world.capsys.readouterr()

    assert out == ""
    assert "larger than `decide` reads" in err
    assert "nothing was recorded" in err
    assert world.digest() == before


def test_a_file_that_cannot_be_read_is_a_usage_error(world: World) -> None:
    cli = importlib.import_module("autobook.cli")
    before = world.digest()
    try:
        code = cli.main(
            ["decide", "--from", str(world.root / "absent"), "--config", str(world.config)]
        )
    except SystemExit as exc:
        pytest.fail(f"autobook refused the arguments of `decide`: exit {exc.code}")
    assert (code, world.digest()) == (2, before)
