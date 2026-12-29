"""``autobook rules accept``: the one route of a mined rule into the rules file.

Proposal 0004 section 4 and R2, proposal 0005 section 4.2. The candidate files are written
by ``autobook trial mine`` over a synthetic corpus; the ``coa`` and the rules file are in
``tmp_path`` and the staging store is found through ``XDG_DATA_HOME``. Every memo, merchant,
creditor ID and account is invented.

The interleavings with an editor, a second run and a kill are driven at a named point, by
wrapping the call made there, never by timing. The editor's saves after the write are
made before **every** call that reads or checks the file, found by counting them in a run
with no save. SIGINT, SIGTERM and SIGHUP are sent for real, by a subprocess to itself at
a named point, since an exception raised in their place would pass without a handler.
Names the command adds are reached inside test bodies only, so that a missing one fails a
test and not the collection.
"""

from __future__ import annotations

import contextlib
import datetime
import errno
import importlib
import itertools
import json
import os
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from autobook import cli, contracts, staging
from tests import test_admission, test_decide

CHECKING = "Assets:Checking"
FOOD = "Expenses:Food"
FUN = "Expenses:Fun"
POWER = "Expenses:Power"
BOOKS = "Expenses:Books"
BUILD = "Expenses:Build"
CLOSED = "Expenses:Former"

CREDITOR = "DE98ZZZ09999999999"
POWER_MEMO = f"CRED+{CREDITOR} SVWZ+ABSCHLAG"
# The rule ID is the user's own label, here one that looks like a merchant's token: no
# message may show it.
PRIVATE_RULE = "zeta-markt-eck"
# What no message may quote: a token, a memo, a creditor ID, an account, a rule ID.
SECRETS = (
    "ZETA",
    "zeta",
    "KAPPA",
    "OMEGA",
    "ABSCHLAG",
    "HANDMADE",
    CREDITOR,
    "Assets",
    "Expenses",
    "Checking",
    PRIVATE_RULE,
    "mined-",
)

RULES = f"""version = 1

# my rules
[[rule]]
id = "{PRIVATE_RULE}"
match = {{ pattern = '^HANDMADE(?!\\w)' }}
target = "Expenses:Fun"
""".encode()

# The fixed messages, as `cli._fail` writes them.
MISSING = (
    'error: the rules file does not exist: create it with the line "version = 1" and mode'
    " 0600; nothing was changed\n"
)
NOT_PRIVATE = (
    "error: the rules file is not a private file of yours (it needs mode 0600); nothing was"
    " changed\n"
)
UNREADABLE = "error: cannot read or write the rules file; nothing was changed\n"
INVALID = "error: the rules file is not valid (RulesError); nothing was changed\n"
NO_ROOM = "error: the rules file would not load with the rule added; nothing was changed\n"
CHANGED_LEFT = (
    "error: the rules file changed while the rule was being added; the rule may have been"
    " left at the end of the rules file and nothing was recorded: run the same command"
    " again to record it\n"
)
CHANGED_UNLOADABLE = (
    "error: the rules file changed while the rule was being added and does not load with it"
    " left at its end; nothing was recorded: fix or remove the end of the rules file, then"
    " run the same command again\n"
)
CHANGED = (
    "error: the rules file changed while the rule was being added; nothing was changed or"
    " recorded: run the same command again\n"
)
STAGING_LEFT = (
    "error: the staging store failed; the rule may have been left at the end of the rules"
    " file and nothing was recorded: run the same command again to record it\n"
)
STAGING = (
    "error: the staging store failed; nothing was changed or recorded: run the same"
    " command again\n"
)
STAGING_OVERTAKEN = (
    "error: the staging store failed, and another run has since recorded some of the rules"
    " being added; the others may have been left at the end of the rules file and nothing"
    " was recorded for them: mark `a` only the lines whose rules are not accepted yet, then"
    " run the command again\n"
)
BUSY = "error: the staging store is in use by another run\n"
FAILED = "error: the staging store failed; nothing was recorded\n"
INTERRUPTED = "error: interrupted\n"

# The parser's reason for a changed measured column, ID, bar or cutoff.
EDITED = (
    "a measured column, the ID, a bar or the cutoff was changed (only the status and the"
    " target may be edited)"
)
DIFFERS = "the rules file holds another rule with this candidate's ID"
ALREADY = "the rule is already accepted"


def _line(number: int, reason: str) -> str:
    return f"error: candidate file line {number}: {reason}\n"


# --- the corpus ---------------------------------------------------------------------------


def _corpus_row(memo: str, destination: str, day: str) -> contracts.CorpusRow:
    return contracts.CorpusRow(
        raw_memo=memo,
        amount_cents=1290,
        sign="out",
        source_account=tuple(CHECKING.split(":")),
        destination_account=tuple(destination.split(":")),
        post_date=datetime.date.fromisoformat(day),
    )


def _monthly(memo: str, destination: str, year: int, months: range) -> list[Any]:
    return [_corpus_row(memo, destination, f"{year}-{month:02d}-05") for month in months]


# The newest row, so that the default cutoff is 2025-01-01. One row: never mined.
_NEWEST = _corpus_row("NEUJAHR", BOOKS, "2026-01-01")


def _history(*, zeta_first_held: str = FOOD, more: tuple[Any, ...] = ()) -> list[Any]:
    """Four merchants. Held out: the power supplier 3 of 3 right (meets bars of 0.9 and
    3), ZETA 4 of 5 (precision below), OMEGA 2 of 2 (too few rows), KAPPA none. The
    candidate file lists them in that order: POWER (tier 1), KAPPA, OMEGA, ZETA."""
    return [
        *_monthly(POWER_MEMO, POWER, 2024, range(1, 9)),
        *_monthly(POWER_MEMO, POWER, 2025, range(1, 4)),
        *_monthly("ZETA MARKT", FOOD, 2024, range(1, 13)),
        _corpus_row("ZETA MARKT", zeta_first_held, "2025-01-05"),
        *_monthly("ZETA MARKT", FOOD, 2025, range(2, 5)),
        _corpus_row("ZETA MARKT", FUN, "2025-05-09"),
        *_monthly("KAPPA VERLAG", BOOKS, 2024, range(1, 9)),
        *_monthly("OMEGA BAUHOF", BUILD, 2024, range(1, 9)),
        *_monthly("OMEGA BAUHOF", BUILD, 2025, range(1, 3)),
        *more,
        _NEWEST,
    ]


# --- the candidate file as the user edits it ----------------------------------------------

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


def _lines(text: str) -> list[tuple[int, dict[str, str]]]:
    """Every candidate line: its line number and its columns, a stale rule's flag (#243)
    under ``stale``."""
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        if line and not line.startswith("#"):
            values = _COLUMN.findall(line)
            names = _NAMES if len(values) == len(_NAMES) else (*_NAMES[:-1], "stale", "check")
            found.append((number, dict(zip(names, values, strict=True))))
    return found


def _find(text: str, word: str) -> tuple[int, dict[str, str]]:
    """The one line whose match names ``word``."""
    (found,) = [(n, c) for n, c in _lines(text) if word in c["match"]]
    return found


def _offered(text: str) -> set[str]:
    words = (CREDITOR, "ZETA", "KAPPA", "OMEGA")
    return {word for _, c in _lines(text) for word in words if word in c["match"]}


def _edited(text: str, number: int, **changes: str) -> str:
    """``text`` with columns of the candidate line ``number`` replaced."""
    lines = text.split("\n")
    columns = dict(_lines(text))[number] | changes
    lines[number - 1] = " ".join(columns.values())
    return "\n".join(lines)


def _word(word: str) -> str:
    return CREDITOR if word == "POWER" else word


def _marked(text: str, **marks: str) -> str:
    """``text`` with the status of the lines of the merchants named set."""
    for word, status in marks.items():
        number, _ = _find(text, _word(word))
        text = _edited(text, number, status=status)
    return text


def _rule_id(text: str, word: str) -> str:
    return "mined-" + _find(text, _word(word))[1]["id"]


# Three accepted lines, a tier-1 one and two tier-4 ones, and a rejected one. ZETA's is the
# last line, after two valid `a` lines.
THREE = {"POWER": "a", "KAPPA": "a", "OMEGA": "x", "ZETA": "a"}


# --- the world ----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No default path of a test reaches the user's own files."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """``review-file`` and ``decide`` leave descriptor 1 on standard error; put it back."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


def _coa() -> contracts.CoaContract:
    opened = datetime.date(2020, 1, 1)
    accounts: list[tuple[str, contracts.Root, datetime.date | None]] = [
        (CHECKING, "assets", None),
        *((name, "expenses", None) for name in (FOOD, FUN, POWER, BOOKS, BUILD)),
        (CLOSED, "expenses", datetime.date(2021, 1, 1)),
    ]
    return contracts.CoaContract(
        accounts=tuple(
            contracts.CoaAccount(tuple(name.split(":")), kind, opened, close, ())
            for name, kind, close in accounts
        )
    )


class World:
    def __init__(self, root: Path, capfd: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.capfd = capfd
        self.rules = root / "rules.toml"
        self.default_rules = root / "config" / "autobook" / "rules.toml"
        self.store = root / "data" / "autobook" / "staging.sqlite3"
        self.out = root / "candidates.txt"
        self.saved = root / "saved.candidates"
        self.corpus = root / "corpus.json"
        self.coa = root / "coa.json"
        self.normaliser = root / "normaliser"
        self.normaliser.mkdir()
        self.coa.write_text(contracts.coa_to_json(_coa()), encoding="utf-8")
        self.history(_history())
        self.write_rules(RULES)

    def history(self, rows: list[Any]) -> None:
        document = contracts.corpus_to_json(contracts.CorpusContract(rows=tuple(rows)))
        self.corpus.write_text(document, encoding="utf-8")

    def write_rules(self, content: bytes, path: Path | None = None) -> Path:
        """Write ``content`` in place (through a link, to its target), mode 0600."""
        path = self.rules if path is None else path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(0o600)
        return path

    def save_by_rename(self, content: bytes, over: Path | None = None) -> None:
        """An editor's atomic save: a new file moved over ``over`` (the rules path)."""
        over = self.rules if over is None else over
        new = self.write_rules(content, over.parent / "editor.tmp")
        os.replace(new, over)

    def mine(self, *, bars: tuple[str, str] = ("0.9", "3")) -> str:
        argv = ["trial", "mine", "--corpus", str(self.corpus), "--coa", str(self.coa)]
        argv += ["--out", str(self.out), "--max-distance", "0.5", "--min-margin", "0.5"]
        argv += ["--normaliser-dir", str(self.normaliser), "--rules", str(self.rules)]
        argv += ["--min-precision", bars[0], "--min-held-out", bars[1]]
        code = cli.main(argv)
        output = self.capfd.readouterr()
        assert (code, output.out, output.err) == (0, "", "")
        return self.out.read_text(encoding="utf-8")

    def save(self, text: str, name: str | None = None) -> Path:
        """The candidate file as a driver hands it back: private."""
        path = self.saved if name is None else self.root / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return path

    def accept(
        self, *extra: str, saved: Path | None = None, named_rules: bool = True
    ) -> tuple[int, str]:
        """``autobook rules accept``: its exit code and what it wrote to standard error."""
        argv = [
            "rules",
            "accept",
            "--from",
            str(self.saved if saved is None else saved),
            "--coa",
            str(self.coa),
            *(("--rules", str(self.rules)) if named_rules else ()),
            *extra,
        ]
        try:
            code = cli.main(argv)
        except SystemExit as exc:  # argparse refused the arguments
            code = int(str(exc.code))
        output = self.capfd.readouterr()
        assert output.out == ""
        assert not [secret for secret in SECRETS if secret in output.err], output.err
        return code, output.err

    def accepted(self, *extra: str, **options: Any) -> None:
        assert self.accept(*extra, **options) == (0, "")

    def snapshot(self) -> tuple[bytes | None, bytes | None, bool]:
        """The bytes of the rules file and of the store, and whether its directory is."""
        return (
            self.rules.read_bytes() if self.rules.is_file() else None,
            self.store.read_bytes() if self.store.is_file() else None,
            self.store.parent.exists(),
        )

    def refused(
        self, code: int, message: str, *extra: str, check: bool = True, **options: Any
    ) -> None:
        """Exactly ``message``, and nothing changed or made, by ``--check`` first (unless
        ``check`` is false) and then by the run itself."""
        before = self.snapshot()
        for flags in (("--check",), ()) if check else ((),):
            assert self.accept(*extra, *flags, **options) == (code, message), flags
            assert self.snapshot() == before, flags

    def old_store(self, version: int = 2) -> None:
        """A store of the schema before this command, seeded with a row, as it was made."""
        self.store.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        script = staging._SCHEMA_1 + (staging._SCHEMA_2 if version == 2 else "")
        with contextlib.closing(sqlite3.connect(self.store)) as db:
            db.executescript(script)
            db.execute(
                "INSERT INTO statements (checksum, status) VALUES ('c0ffee', 'rejected')"
            )
            db.execute(f"PRAGMA user_version = {version}")
            db.commit()
        self.store.chmod(0o600)

    def query(self, query: str) -> list[tuple[Any, ...]]:
        with contextlib.closing(sqlite3.connect(self.store)) as db:
            return db.execute(query).fetchall()

    def version(self) -> int:
        return int(self.query("PRAGMA user_version")[0][0])

    def records(self) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        """The acceptances and the rejections staging holds: none without its tables."""
        if not self.store.is_file():
            return [], []
        tables = {name for (name,) in self.query("SELECT name FROM sqlite_master")}
        if "rule_acceptances" not in tables:
            return [], []
        return (
            self.query(
                "SELECT rule_id, candidate_id, held_out_coverage, held_out_correct,"
                " min_precision, min_held_out, mined_cutoff"
                " FROM rule_acceptances ORDER BY sequence"
            ),
            self.query(
                "SELECT candidate_id, held_out_coverage, held_out_correct"
                " FROM rule_rejections ORDER BY candidate_id"
            ),
        )

    def recorded(self) -> list[str]:
        return [row[0] for row in self.records()[0]]


@pytest.fixture
def world(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> World:
    return World(tmp_path, capfd)


def _rules_module() -> Any:
    return importlib.import_module("autobook.pipeline.rules")


def _load(path: Path) -> dict[str, Any]:
    """The rules of the file as the engine loads them, by their ID."""
    return {rule.id: rule for rule in _rules_module().load(path).rules}


def _load_bytes(content: bytes) -> dict[str, Any]:
    """The rules of ``content`` as the engine loads them, by their ID."""
    return {rule.id: rule for rule in _rules_module().loads(content).rules}


def _loads(content: bytes) -> bool:
    rules = _rules_module()
    try:
        rules.loads(content)
    except rules.RulesError:
        return False
    return True


def _added(world: World, before: bytes = RULES) -> list[dict[str, Any]]:
    """The tables appended after the user's own, whose bytes must be as they were."""
    content = world.rules.read_bytes()
    assert content.startswith(before)
    found: list[dict[str, Any]] = tomllib.loads(content.decode())["rule"]
    return found[len(tomllib.loads(before.decode()).get("rule", [])) :]


def _classify(world: World, memo: str) -> Any:
    rules = _rules_module()
    normaliser = importlib.import_module("autobook.pipeline.normaliser")
    row = rules.row_from_memo(
        memo,
        normaliser.load(world.normaliser),
        source_account=tuple(CHECKING.split(":")),
        sign="out",
        date=datetime.date(2026, 2, 5),
        amount_cents=1290,
        currency="EUR",
    )
    return rules.classify(row, rules.load(world.rules), _coa())


# --- A1: the round trip -------------------------------------------------------------------


@pytest.mark.parametrize("named", [True, False], ids=["--rules", "default"])
def test_an_accepted_line_becomes_one_rule_that_fires(world: World, named: bool) -> None:
    if not named:
        world.rules = world.write_rules(RULES, world.default_rules)
    text = world.mine()
    rule_id = _rule_id(text, "POWER")
    candidate = _find(text, CREDITOR)[1]["id"]
    world.save(_marked(text, POWER="a"))
    inode = world.rules.stat().st_ino

    world.accepted(named_rules=named)

    assert world.rules.stat().st_ino == inode  # appended to, never replaced
    assert len(_added(world)) == 1
    rules = _load(world.rules)
    assert list(rules) == [PRIVATE_RULE, rule_id]
    rule = rules[rule_id]
    assert (rule.created_by, rule.mined_cutoff, rule.auto) == (
        "mined",
        datetime.date(2025, 1, 1),
        True,
    )
    assert (rule.held_out.coverage, rule.held_out.correct) == (3, 3)
    assert (rule.source, rule.sign, rule.creditor_id, rule.target) == (
        ("Assets", "Checking"),
        "out",
        CREDITOR,
        ("Expenses", "Power"),
    )
    assert world.records() == ([(rule_id, candidate, 3, 3, "0.9", 3, "2025-01-01")], [])
    assert world.version() == staging.SCHEMA_VERSION

    decided = _classify(world, POWER_MEMO)
    assert (decided.method, decided.rule_id, decided.pre_markable) == ("rule", rule_id, True)

    # And the review file shows it as that rule.
    review_file = importlib.import_module("autobook.pipeline.review_file")
    reader = importlib.import_module("autobook.book.reader")
    ledger = world.root / "ledger.beancount"
    ledger.write_text(
        f"2020-01-01 open {CHECKING} EUR\n2020-01-01 open {POWER}\n", encoding="utf-8"
    )
    reading = reader.read(ledger, [tuple(CHECKING.split(":"))])
    books = review_file.Books(reading.coa(), reading.existing, {CHECKING: ("EUR",)})
    proposal = staging.new_proposal_id()
    store = staging.open_store()
    try:
        with store.transaction():
            store._db.execute(
                "INSERT INTO proposals (source_account, line_key, statement_checksum,"
                " proposal_id, post_date, amount, currency, name, raw_memo, status, ts,"
                " disposition, proposed_account, method, rule_id)"
                " VALUES (?, 'k', 'c0ffee', ?, '2026-02-05', -1290, 'EUR', 'NAME', 'M',"
                " 'pending', 't', 'create', ?, ?, ?)",
                (CHECKING, proposal, POWER, decided.method, decided.rule_id),
            )
            shown = review_file.review_pending(store, books)
    finally:
        store.close()
    assert shown is not None
    assert f"rule {rule_id}" in shown


def test_a_hostile_memo_adds_one_table_and_matches_only_itself(world: World) -> None:
    """The memo tries to close its string and open a rule of its own."""
    hostile = (
        'EVIL" }\n[[rule]]\nid = "x',
        "UMBRA\u2028LADEN",
        "QUARZ\u202eDIENST",
        "VULKAN\x7fWERK",
    )
    rule_pattern = importlib.import_module("autobook.pipeline.rule_pattern")
    normaliser = importlib.import_module("autobook.pipeline.normaliser")
    loaded = normaliser.load(world.normaliser)
    tokens = [loaded.normalise(memo, ("Assets", "Checking")).token for memo in hostile]
    for memo, token in zip(hostile, tokens, strict=True):
        world.history([*(_monthly(memo, FOOD, 2024, range(1, 9))), _NEWEST])
        world.write_rules(RULES)
        text = world.mine()
        ((number, columns),) = _lines(text)
        world.save(_edited(text, number, status="a"))

        world.accepted()

        (table,) = _added(world)
        assert table["id"] == f"mined-{columns['id']}"
        assert table["match"] == {"pattern": str(rule_pattern.literal_pattern(token))}
        assert list(_load(world.rules)) == [PRIVATE_RULE, table["id"]]
        assert "x" not in _load(world.rules)
        # Nothing that would not show reaches the user's file as itself.
        assert not set("\x7f\u2028\u202e") & set(world.rules.read_text(encoding="utf-8"))


def test_a_rules_file_without_a_last_line_feed_takes_a_rule(world: World) -> None:
    text = world.mine()
    world.write_rules(RULES.rstrip(b"\n"))
    world.save(_marked(text, POWER="a", KAPPA="a"))

    world.accepted()

    assert len(_added(world, RULES.rstrip(b"\n"))) == 2
    assert len(_load(world.rules)) == 3


# --- A1b: several lines, one append, one commit ---------------------------------------------


def test_several_accepted_lines_are_one_append_and_one_commit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = world.mine()
    world.save(_marked(text, **THREE))
    inode = world.rules.stat().st_ino
    writes: list[bytes] = []
    real_write, real_fstat = os.write, os.fstat

    def write(descriptor: int, data: bytes) -> int:
        if real_fstat(descriptor).st_ino == inode:
            writes.append(bytes(data))
        return real_write(descriptor, data)

    transactions: list[bool] = []
    real_transaction = staging.Store.transaction

    @contextlib.contextmanager
    def transaction(store: staging.Store) -> Iterator[staging.Store]:
        transactions.append(True)
        with real_transaction(store):
            yield store

    with monkeypatch.context() as patched:
        patched.setattr(os, "write", write)
        patched.setattr(staging.Store, "transaction", transaction)
        world.accepted()

    assert len(writes) == 1
    assert len(transactions) == 1
    assert world.rules.read_bytes() == RULES + writes[0]
    in_order = [_rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")]
    assert [table["id"] for table in _added(world)] == in_order
    assert world.recorded() == in_order
    assert world.records()[1] == [(_find(text, "OMEGA")[1]["id"], 2, 2)]


# --- A1c: a rules file reached through a symbolic link ------------------------------------


def _linked(world: World) -> Path:
    """The rules path made a link to a private file elsewhere, as a dotfiles setup has it."""
    target = world.write_rules(RULES, world.root / "dotfiles" / "rules.toml")
    world.rules.unlink()
    world.rules.symlink_to(target)
    return target


def test_a_linked_rules_file_is_followed_and_stays_a_link(world: World) -> None:
    text = world.mine()
    target = _linked(world)
    world.save(_marked(text, POWER="a"))

    world.accepted()

    assert world.rules.is_symlink()
    assert world.rules.readlink() == target
    assert [table["id"] for table in _added(world)] == [_rule_id(text, "POWER")]
    assert world.recorded() == [_rule_id(text, "POWER")]


@pytest.mark.parametrize("fault", ["missing-target", "group-readable-target"])
def test_a_link_to_a_file_that_cannot_be_taken_is_refused(world: World, fault: str) -> None:
    text = world.mine()
    target = _linked(world)
    world.save(_marked(text, POWER="a", KAPPA="x"))
    if fault == "missing-target":
        target.unlink()
        world.refused(2, MISSING)
        world.write_rules(RULES, target)
    else:
        target.chmod(0o640)
        world.refused(2, NOT_PRIVATE)
        target.chmod(0o600)

    world.accepted()
    assert world.rules.is_symlink()


# --- A2: rejection ------------------------------------------------------------------------


def test_a_rejected_candidate_is_offered_again_only_when_its_numbers_change(
    world: World,
) -> None:
    text = world.mine()
    candidate = _find(text, "ZETA")[1]["id"]
    world.save(_marked(text, ZETA="x"))

    world.accepted()

    assert world.records() == ([], [(candidate, 5, 4)])
    assert world.rules.read_bytes() == RULES
    others = {CREDITOR, "KAPPA", "OMEGA"}
    assert _offered(world.mine()) == others

    # The correct count differs, the coverage does not.
    world.history(_history(zeta_first_held=FUN))
    assert _offered(world.mine()) == {*others, "ZETA"}
    # The coverage differs, the correct count does not.
    world.history(_history(more=(_corpus_row("ZETA MARKT", FUN, "2025-06-09"),)))
    again = world.mine()
    assert (_find(again, "ZETA")[1]["coverage"], _find(again, "ZETA")[1]["correct"]) == (
        "6",
        "4",
    )
    # Rejected again, at the new numbers, which replace the old.
    world.save(_marked(again, ZETA="x"))
    world.accepted()
    assert world.records() == ([], [(candidate, 6, 4)])
    assert _offered(world.mine()) == others
    world.history(_history())
    assert _offered(world.mine()) == {*others, "ZETA"}


def test_accepting_a_candidate_drops_its_rejection(world: World) -> None:
    text = world.mine()
    world.save(_marked(text, ZETA="x"))
    world.accepted()

    world.save(_marked(text, ZETA="a"))
    world.accepted()

    assert world.recorded() == [_rule_id(text, "ZETA")]
    assert world.records()[1] == []


def _writes_to_the_rules_file(monkeypatch: pytest.MonkeyPatch, world: World) -> list[bytes]:
    """What each ``os.write`` to the rules file's descriptor was given."""
    inode = world.rules.stat().st_ino
    real_write, real_fstat = os.write, os.fstat
    writes: list[bytes] = []

    def write(descriptor: int, data: bytes) -> int:
        if real_fstat(descriptor).st_ino == inode:
            writes.append(bytes(data))
        return real_write(descriptor, data)

    monkeypatch.setattr(os, "write", write)
    return writes


@pytest.mark.parametrize("store", ["no-store", "version-2"])
def test_a_file_of_rejections_alone_is_recorded_again_each_time_and_writes_no_rule(
    world: World, monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """A2: a file with no `a` line appends nothing. Its rules file is still checked as an
    accept checks it, read-only, and run again it writes each rejection again, with the same
    numbers, and exits 0."""
    if store == "version-2":
        world.old_store()
    text = world.mine()
    world.save(_marked(text, ZETA="x", KAPPA="x"))
    rejections = sorted(
        [(_find(text, "ZETA")[1]["id"], 5, 4), (_find(text, "KAPPA")[1]["id"], 0, 0)]
    )
    world.rules.unlink()
    world.refused(2, MISSING)
    world.write_rules(RULES)

    with monkeypatch.context() as patched:
        writes = _writes_to_the_rules_file(patched, world)
        world.accepted()
        assert world.records() == ([], rejections)
        world.accepted()  # the same file again: no "already recorded"

    assert writes == []
    assert world.records() == ([], rejections)
    assert world.rules.read_bytes() == RULES
    assert world.version() == staging.SCHEMA_VERSION


# --- A2b: an accepted candidate is not offered again -----------------------------------------


def test_an_accepted_candidate_is_not_offered_again_once_its_rule_is_deleted(
    world: World,
) -> None:
    """Its acceptance record keeps it out, whatever its numbers: re-accepting is #243's."""
    text = world.mine()
    world.save(_marked(text, ZETA="a"))
    world.accepted()

    world.write_rules(RULES)  # the rule deleted by hand
    assert _offered(world.mine()) == {CREDITOR, "KAPPA", "OMEGA"}
    world.history(_history(zeta_first_held=FUN))  # other numbers
    assert _offered(world.mine()) == {CREDITOR, "KAPPA", "OMEGA"}


def test_an_accepted_candidate_is_not_offered_again_with_another_rules_file(
    world: World,
) -> None:
    text = world.mine()
    world.save(_marked(text, ZETA="a", KAPPA="a"))
    world.accepted()

    world.rules = world.write_rules(RULES, world.root / "elsewhere" / "rules.toml")
    assert _offered(world.mine()) == {CREDITOR, "OMEGA"}


# --- A3: strict, all or nothing -----------------------------------------------------------


def _bad(column: str, value: str, reason: str) -> Callable[[str], tuple[str, int, str]]:
    """ZETA's line, the last, after the two valid `a` lines, edited."""

    def edit(text: str) -> tuple[str, int, str]:
        number = _find(text, "ZETA")[0]
        return _edited(text, number, **{column: value}), number, reason

    return edit


def _twice(text: str) -> tuple[str, int, str]:
    number = _find(text, "ZETA")[0]
    lines = text.split("\n")
    lines.insert(number, lines[number - 1])
    return "\n".join(lines), number + 1, "the ID occurs twice"


def _header(old: str, new: str) -> Callable[[str], tuple[str, int, str]]:
    def edit(text: str) -> tuple[str, int, str]:
        # The header's check value is in each line: the first line is refused.
        return text.replace(old, new, 1), _lines(text)[0][0], EDITED

    return edit


def _forged(text: str) -> tuple[str, int, str]:
    """ZETA's line under another ID, its check value computed again: the parser takes it."""
    rule_candidates = importlib.import_module("autobook.pipeline.rule_candidates")
    header = re.search(r"cutoff=(\S+) min-precision=(\S+) min-held-out=(\S+)", text)
    assert header is not None
    number, columns = _find(text, "ZETA")
    forged = "0123456789abcdef"
    measured = (forged, *(columns[name] for name in _NAMES[2:4]))
    measured += tuple(columns[name] for name in _NAMES[5:11])
    check = rule_candidates._check(header.groups(), measured)
    edited = _edited(text, number, id=forged, check=check)
    rule_candidates.parse(edited.encode())  # the check value vouches for it
    return edited, number, "the ID does not match the line's rule"


_REFUSALS = {
    "status": _bad("status", "y", "unknown status"),
    "duplicated-id": _twice,
    "score": _bad("coverage", "50", EDITED),
    "correct": _bad("correct", "5", EDITED),
    "cutoff": _header("cutoff=2025-01-01", "cutoff=2024-12-31"),
    "bar": _header("min-precision=0.9", "min-precision=0.5"),
    "id": _bad("id", "0123456789abcdef", EDITED),
    "forged-id": _forged,
    "closed-target": _bad("target", CLOSED, "the target is not an open account"),
    "unknown-target": _bad("target", "Expenses:Nowhere", "the target is not an open account"),
    "source-target": _bad("target", CHECKING, "the target is the source account"),
}


@pytest.mark.parametrize("store", ["no-store", "version-2"])
@pytest.mark.parametrize("case", _REFUSALS)
def test_one_bad_line_refuses_the_whole_file(world: World, case: str, store: str) -> None:
    if store == "version-2":
        world.old_store()
    good = _marked(world.mine(), **THREE)
    text, number, reason = _REFUSALS[case](good)
    world.save(text)

    world.refused(5, _line(number, reason))
    if store == "no-store":
        assert not world.store.parent.exists()
    else:
        assert world.version() == 2

    world.save(good)
    world.accepted()
    assert world.version() == staging.SCHEMA_VERSION
    assert len(world.recorded()) == 3


@pytest.mark.parametrize("status", ["x", "?"])
def test_an_edited_target_is_checked_whatever_the_status(world: World, status: str) -> None:
    text = _marked(world.mine(), POWER="a", KAPPA="a")
    number = _find(text, "ZETA")[0]
    world.save(_edited(text, number, status=status, target=CLOSED))

    world.refused(5, _line(number, "the target is not an open account"))

    world.save(text)
    world.accepted()


@pytest.mark.parametrize("store", ["no-store", "version-2"])
def test_a_rule_id_the_file_holds_otherwise_refuses(world: World, store: str) -> None:
    if store == "version-2":
        world.old_store()
    text = _marked(world.mine(), **THREE)
    # Written by hand since: another match and target under the candidate's rule ID.
    hand = RULES.replace(PRIVATE_RULE.encode(), _rule_id(text, "ZETA").encode())
    world.write_rules(hand)
    world.save(text)

    world.refused(5, _line(_find(text, "ZETA")[0], DIFFERS))

    world.write_rules(RULES)
    world.accepted()
    assert world.version() == staging.SCHEMA_VERSION


@pytest.mark.parametrize("store", ["no-store", "version-2"])
def test_a_candidate_file_that_is_not_private_is_refused(world: World, store: str) -> None:
    if store == "version-2":
        world.old_store()
    world.save(_marked(world.mine(), **THREE))
    world.saved.chmod(0o640)

    world.refused(
        5,
        "error: the candidate file is refused: group or others have access to it (mode 0640,"
        " not 0600); nothing was recorded\n",
    )

    world.saved.chmod(0o600)
    world.accepted()
    assert world.version() == staging.SCHEMA_VERSION


# A5b: what is wrong with the candidate file or the coa, and the reason, in the order they
# are checked; each fault also breaks every input checked after it.
_INPUTS = {
    "from-missing": "error: cannot read the candidate file: No such file or directory\n",
    "coa-missing": "error: cannot read the coa: FileNotFoundError\n",
    "coa-unreadable": "error: cannot read the coa: PermissionError\n",
    "coa-not-utf-8": "error: cannot read the coa: UnicodeDecodeError\n",
    "coa-not-a-contract": "error: the coa file is not a valid `coa` contract\n",
}


@pytest.mark.parametrize("fault", list(_INPUTS))
def test_the_candidate_file_and_the_coa_are_refused_before_the_rules_file_and_the_store(
    world: World, fault: str
) -> None:
    """A5b: exit 2 with the fixed reason, the same by `--check`, before the rules file and
    the store are opened: here the rules file is missing and the store not private, which
    would refuse the call with another reason. Nothing is made or changed."""
    if fault == "coa-unreadable" and os.geteuid() == 0:
        pytest.skip("root reads every file")
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.store.chmod(0o640)
    world.rules.unlink()
    good = world.coa.read_bytes()
    if fault == "from-missing":
        world.coa.unlink()
    else:
        world.save(text)
        if fault == "coa-missing":
            world.coa.unlink()
        elif fault == "coa-unreadable":
            world.coa.chmod(0o200)
        elif fault == "coa-not-utf-8":
            world.coa.write_bytes(b'{"accounts": "Assets:\xff"}')
        else:  # ContractError would quote the value it refuses
            world.coa.write_text('{"contract": "Assets:Secret"}', encoding="utf-8")

    world.refused(2, _INPUTS[fault])
    assert not world.rules.exists()

    world.save(text)
    world.coa.write_bytes(good)
    world.coa.chmod(0o600)
    world.store.chmod(0o600)
    world.write_rules(RULES)
    world.accepted()
    assert len(world.recorded()) == 3


@pytest.mark.parametrize("error", [KeyError, ValueError, TypeError])
def test_an_unforeseen_error_is_told_without_its_words(
    world: World, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    """As `decide`: an error the call does not foresee may quote a token or a rule ID, so
    its words are not passed on, and nothing is changed or recorded."""
    world.old_store()
    world.save(_marked(world.mine(), **THREE))

    def failing(store: staging.Store) -> Any:
        raise error(f"ZETA MARKT {PRIVATE_RULE}")

    with monkeypatch.context() as patched:
        patched.setattr(staging.Store, "rule_records", failing, raising=False)
        world.refused(2, "error: a record or a rule cannot be read; nothing was recorded\n")

    world.accepted()
    assert len(world.recorded()) == 3


# --- A4: `auto` ---------------------------------------------------------------------------


def test_auto_is_set_from_each_lines_own_numbers(world: World) -> None:
    text = world.mine()
    world.save(_marked(text, POWER="a", ZETA="a", OMEGA="a", KAPPA="a"))

    world.accepted()

    rules = _load(world.rules)
    found = {
        word: (rule.auto, rule.held_out.coverage, rule.held_out.correct)
        for word in ("POWER", "ZETA", "OMEGA", "KAPPA")
        for rule in [rules[_rule_id(text, word)]]
    }
    assert found == {
        "POWER": (True, 3, 3),
        "ZETA": (False, 5, 4),  # below the precision bar
        "OMEGA": (False, 2, 2),  # too few held-out rows
        "KAPPA": (False, 0, 0),  # none
    }


@pytest.mark.parametrize(
    ("bars", "auto"),
    [(("0.8", "5"), True), (("0.800000000001", "5"), False), (("0.8", "6"), False)],
)
def test_the_bars_are_met_exactly(world: World, bars: tuple[str, str], auto: bool) -> None:
    text = world.mine(bars=bars)  # ZETA: 4 of 5
    world.save(_marked(text, ZETA="a"))

    world.accepted()

    assert _load(world.rules)[_rule_id(text, "ZETA")].auto is auto


def test_a_rule_with_an_edited_target_has_no_score_and_is_not_pre_marked(world: World) -> None:
    text = _marked(world.mine(), POWER="a")
    number = _find(text, CREDITOR)[0]
    world.save(_edited(text, number, target=FUN))

    world.accepted()

    rule = _load(world.rules)[_rule_id(text, "POWER")]
    assert (rule.target, rule.auto, rule.held_out) == (("Expenses", "Fun"), False, None)
    assert rule.mined_cutoff == datetime.date(2025, 1, 1)


def test_a_pattern_that_looked_flawless_only_next_to_another_rule_is_not_auto(
    world: World,
) -> None:
    """One merchant, two destinations told apart by the creditor ID. The user rejects the
    creditor-ID rule; the pattern alone books every power row as food."""
    with_creditor = f"ZETA MARKT CRED+{CREDITOR}"
    world.history(
        [
            *_monthly("ZETA MARKT", FOOD, 2024, range(1, 13)),
            *_monthly("ZETA MARKT", FOOD, 2025, range(1, 5)),
            *_monthly(with_creditor, POWER, 2024, range(1, 13)),
            *_monthly(with_creditor, POWER, 2025, range(1, 5)),
            _NEWEST,
        ]
    )
    text = world.mine()
    (first, creditor), (second, pattern) = _lines(text)
    assert (creditor["tier"], pattern["tier"]) == ("1", "4")
    world.save(_edited(_edited(text, first, status="x"), second, status="a"))

    world.accepted()

    rule = _load(world.rules)[f"mined-{pattern['id']}"]
    assert (rule.auto, rule.held_out.coverage, rule.held_out.correct) == (False, 8, 4)
    decided = _classify(world, with_creditor)
    assert (decided.method, decided.pre_markable) == ("rule", False)


# --- A5: a rules file that cannot be added to ---------------------------------------------

_BAD_RULES = {
    # The hand-written rule's ID looks like a token: RulesError would quote it.
    "a-malformed-field": (RULES + b'auto = "yes"\n', INVALID),
    "an-unknown-key": (RULES + b'geheim = "Expenses:Fun"\n', INVALID),
    "a-duplicated-id": (RULES + RULES.split(b"# my rules\n")[1], INVALID),
    "not-toml": (RULES + b"[[rule\n", INVALID),
    "not-utf-8": (RULES + b"# \xff\n", INVALID),
    "inline-rules": (
        b"version = 1\nrule = [{ id = 'zeta-markt-eck', match = { pattern = '^HANDMADE' },"
        b" target = 'Expenses:Fun' }]\n",
        NO_ROOM,
    ),
    "a-static-rule-list": (b"version = 1\nrule = []\n", NO_ROOM),
}


@pytest.mark.parametrize("store", ["no-store", "version-2"])
@pytest.mark.parametrize(
    "fault",
    [
        *_BAD_RULES,
        "not-private",
        "another-kind",
        "read-only",
        "unreadable",
        "a-directory",
        "missing",
    ],
)
def test_a_rules_file_that_cannot_be_taken_is_refused_without_its_words(  # noqa: PLR0912 - one per fault
    world: World, fault: str, store: str
) -> None:
    if store == "version-2":
        world.old_store()
    world.save(_marked(world.mine(), **THREE))
    content, message = _BAD_RULES.get(fault, (RULES, UNREADABLE))
    world.write_rules(content)
    if fault == "not-private":
        world.rules.chmod(0o644)
        message = NOT_PRIVATE
    elif fault == "another-kind":
        world.rules.unlink()
        os.mkfifo(world.rules, 0o600)
        message = NOT_PRIVATE
    elif fault in ("unreadable", "read-only"):
        if os.geteuid() == 0:
            pytest.skip("root reads and writes every file")
        world.rules.chmod(0o200 if fault == "unreadable" else 0o400)
    elif fault in ("a-directory", "missing"):
        world.rules.unlink()
        if fault == "a-directory":
            world.rules.mkdir(mode=0o700)
            message = NOT_PRIVATE  # not as a file that cannot be opened to write
        else:
            message = MISSING

    if fault in ("unreadable", "another-kind"):  # the snapshot cannot read it
        before = world.store.read_bytes() if store == "version-2" else None
        for flags in (("--check",), ()):
            assert world.accept(*flags) == (2, message)
            assert (world.store.read_bytes() if store == "version-2" else None) == before
            assert world.store.parent.exists() == (store == "version-2")
        if fault == "unreadable":
            world.rules.chmod(0o600)
            assert world.rules.read_bytes() == content
    else:
        world.refused(2, message)
    if store == "no-store":
        assert not world.store.parent.exists()
    else:
        assert world.version() == 2
    assert world.records() == ([], [])

    if fault == "a-directory":
        world.rules.rmdir()
    else:
        world.rules.unlink(missing_ok=True)
    world.write_rules(RULES)
    world.accepted()
    assert world.version() == staging.SCHEMA_VERSION


@pytest.mark.parametrize("via", ["named", "a-link"])
@pytest.mark.parametrize("marks", [THREE, {"OMEGA": "x"}], ids=["accepts", "rejects-only"])
def test_a_file_of_another_user_is_refused_as_not_private(
    world: World, marks: dict[str, str], via: str
) -> None:
    """A5: a rules file of another user, which the user cannot open to write, is not a
    private file of the user's. It is refused as one, by `--check` too, whether the file
    accepts a rule or only rejects, named by `--rules` or through a link: not as a file
    that cannot be read or written. A system file stands in for another user's; its
    content is never read here, only its identity compared."""
    if os.geteuid() == 0:
        pytest.skip("root owns the system files")
    theirs = Path("/etc/passwd")
    if not theirs.is_file() or theirs.stat().st_uid == os.geteuid():
        pytest.skip("no file of another user to name")
    world.old_store()
    world.save(_marked(world.mine(), **marks))
    own = world.rules
    if via == "a-link":
        own.unlink()
        own.symlink_to(theirs)
    else:
        world.rules = theirs

    def unchanged() -> tuple[Any, ...]:
        info = theirs.stat()
        return info.st_ino, info.st_size, info.st_mtime_ns, world.store.read_bytes()

    before = unchanged()
    for flags in (("--check",), ()):
        assert world.accept(*flags) == (2, NOT_PRIVATE), flags
        assert unchanged() == before, flags
    assert world.version() == 2
    assert world.records() == ([], [])

    world.rules = own
    own.unlink()
    world.write_rules(RULES)
    world.accepted()  # the user's own file
    assert world.version() == staging.SCHEMA_VERSION


def test_a_missing_default_rules_file_is_not_made(world: World) -> None:
    world.save(_marked(world.mine(), POWER="a"))

    world.refused(2, MISSING, named_rules=False)
    assert not world.default_rules.exists()

    world.write_rules(b"version = 1\n", world.default_rules)
    world.accepted(named_rules=False)
    assert len(_load(world.default_rules)) == 1


# --- the calls that read or check the file, and an editor's save before each ---------------

_READS = ("stat", "fstat", "lstat", "open", "pread", "read", "lseek")
_LOOKUPS = ("stat", "lstat", "open")


class _Call(NamedTuple):
    name: str
    args: tuple[Any, ...]
    result: Any


class _Calls:
    """The ``os`` calls that read or check a file, as the writer's module sees them, made
    while ``armed``; ``save`` is run before the call numbered ``at`` (from 1). ``fdopen``
    is noted too (``moved``), never counted: it would read through the descriptor's
    offset."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.armed = False
        self.busy = False
        self.calls: list[_Call] = []
        self.moved: list[_Call] = []
        self.descriptor: int | None = None  # the rules file's, once written to
        self.at: int | None = None
        self.save: Callable[[], object] = lambda: None
        self.saved = False
        module = importlib.import_module("autobook.pipeline.rule_accept")
        for name in _READS:
            monkeypatch.setattr(module.os, name, self._wrapped(name, getattr(os, name)))
        real_fdopen = os.fdopen

        def fdopen(*args: Any, **kwargs: Any) -> Any:
            if self.armed:
                self.moved.append(_Call("fdopen", args, None))
            return real_fdopen(*args, **kwargs)

        monkeypatch.setattr(module.os, "fdopen", fdopen)

    def _wrapped(self, name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if not self.armed or self.busy:
                return real(*args, **kwargs)
            if len(self.calls) + 1 == self.at:
                self.busy = True
                try:
                    self.save()
                    self.saved = True
                finally:
                    self.busy = False
            try:
                result = real(*args, **kwargs)
            except BaseException:
                self.calls.append(_Call(name, args, None))
                raise
            self.calls.append(_Call(name, args, result))
            return result

        return wrapped

    def assert_offset_left_to_the_write(self) -> None:
        """A6(d): after the write, the rules file's descriptor is read with ``pread`` alone
        and its offset only asked (``lseek(fd, 0, SEEK_CUR)``), so that nothing but the
        write moves it, up to the end of a take-back."""
        assert self.descriptor is not None, "the rules file was not written to"
        on_it = [
            call for call in self.calls + self.moved if call.args[:1] == (self.descriptor,)
        ]
        assert not [call for call in on_it if call.name in ("read", "fdopen")], on_it
        moving = [c for c in on_it if c.name == "lseek" and c.args[1:] != (0, os.SEEK_CUR)]
        assert not moving, on_it


def _armed_by_the_write(monkeypatch: pytest.MonkeyPatch, world: World) -> _Calls:
    """Counting from when the write to the rules file returns to the commit."""
    inode = world.rules.stat().st_ino
    real_write, real_fstat = os.write, os.fstat
    calls = _Calls(monkeypatch)

    def write(descriptor: int, data: bytes) -> int:
        written = real_write(descriptor, data)
        if real_fstat(descriptor).st_ino == inode:
            calls.descriptor = descriptor
            calls.armed = True
        return written

    real_transaction = staging.Store.transaction

    @contextlib.contextmanager
    def transaction(store: staging.Store) -> Iterator[staging.Store]:
        with real_transaction(store):
            yield store
            calls.armed = False  # the body is done: COMMIT is next

    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(staging.Store, "transaction", transaction)
    return calls


def _counted(world: World, arm: Callable[[pytest.MonkeyPatch], _Calls]) -> list[_Call]:
    """The calls of a run with no save, which succeeds."""
    with pytest.MonkeyPatch.context() as patched:
        calls = arm(patched)
        world.accepted()
    assert calls.calls, "no call was counted"
    calls.assert_offset_left_to_the_write()
    return calls.calls


def _assert_content_read_last(counted: list[_Call], content: bytes) -> None:
    """A6(d): the last call counted before COMMIT is the one ``pread`` of the final check,
    which asked for a byte more than the file holds and got ``content``, all of it."""
    last = counted[-1]
    assert last.name == "pread", counted
    assert last.args[1:] == (len(content) + 1, 0), counted
    assert last.result == content, counted


def _same_length(length: int) -> bytes:
    """A whole other rules file of ``length`` bytes, without the rule."""
    head = b"version = 1\n# saved by the editor "
    return head + b"#" * (length - len(head) - 1) + b"\n"


def _earlier_line(content: bytes) -> bytes:
    """``content`` with an earlier line typed over, the length kept: the hand-written
    rule's target."""
    return content.replace(b"Expenses:Fun", b"Expenses:Fan")


def _recorded_rules_are_in_the_file(world: World) -> None:
    in_file = set(_load(world.rules)) if world.rules.exists() else set()
    assert set(world.recorded()) <= in_file


# --- A6: a second run, and editors --------------------------------------------------------


def _at_the_write(
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    *,
    before: Callable[[], object] | None = None,
    after: Callable[[], object] | None = None,
    call: str = "write",
) -> None:
    """Run ``before`` and ``after`` around the first ``os.write`` (or ``os.fsync``) of the
    rules file."""
    real, real_fstat = getattr(os, call), os.fstat
    inode = world.rules.stat().st_ino
    fired: list[bool] = []

    def wrapped(descriptor: int, *args: Any) -> Any:
        if fired or real_fstat(descriptor).st_ino != inode:
            return real(descriptor, *args)
        fired.append(True)
        if before is not None:
            before()
        result = real(descriptor, *args)
        if after is not None:
            after()
        return result

    monkeypatch.setattr(os, call, wrapped)


def test_a_second_run_is_refused_while_the_first_holds_the_store(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = world.mine()
    world.save(_marked(text, POWER="a"))
    other = world.save(_marked(text, KAPPA="a"), "other.candidates")
    monkeypatch.setattr(staging, "_BUSY_SECONDS", 0.05)
    second: list[tuple[int, str]] = []
    snapshots: list[Any] = []

    def second_run() -> None:
        snapshots.append(world.snapshot())
        second.append(world.accept(saved=other))
        snapshots.append(world.snapshot())

    _at_the_write(monkeypatch, world, before=second_run)

    world.accepted()

    assert second == [(2, BUSY)]
    assert snapshots[0] == snapshots[1]  # the second run changed nothing
    assert world.recorded() == [_rule_id(text, "POWER")]
    assert len(_added(world)) == 1
    world.accepted(saved=other)
    assert world.recorded() == [_rule_id(text, "POWER"), _rule_id(text, "KAPPA")]
    assert len(_added(world)) == 2


@pytest.mark.parametrize("by_rename", [False, True], ids=["in-place", "rename"])
def test_a_file_changed_between_read_and_write_is_not_written(
    world: World, monkeypatch: pytest.MonkeyPatch, by_rename: bool
) -> None:
    world.old_store()
    world.save(_marked(world.mine(), **THREE))
    edit = _earlier_line(RULES)
    real = staging.open_as_is

    def saved_first(*args: Any, **kwargs: Any) -> Any:
        (world.save_by_rename if by_rename else world.write_rules)(edit)
        return real(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(staging, "open_as_is", saved_first)
        store = world.store.read_bytes()
        assert world.accept() == (2, CHANGED)
    assert (world.rules.read_bytes(), world.store.read_bytes()) == (edit, store)

    world.accepted()  # the file left alone
    assert world.rules.read_bytes().startswith(edit)
    assert len(world.recorded()) == 3


@pytest.mark.parametrize(
    "kind", ["same-length", "shorter", "longer"], ids=["same-length", "shorter", "longer"]
)
def test_a_save_in_place_before_any_check_after_the_write_is_kept(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A6(d): an in-place save before each call after the write that reads or checks the
    file. None ends with a record of a rule the file lacks, and each keeps the save."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    counted = _counted(world, lambda patched: _armed_by_the_write(patched, world))
    whole = world.rules.read_bytes()  # before + B
    _assert_content_read_last(counted, whole)
    saves = {
        "same-length": _same_length(len(whole)),
        "shorter": _earlier_line(RULES),
        "longer": _same_length(len(whole) + 40),
    }
    saved = saves[kind]
    assert b"mined-" not in saved
    world.store.unlink()  # the records of the run with no save
    world.old_store()

    store = world.store.read_bytes()
    for at in range(1, len(counted) + 1):
        world.write_rules(RULES)
        with monkeypatch.context() as patched:
            calls = _armed_by_the_write(patched, world)
            calls.at = at
            calls.save = lambda: world.rules.write_bytes(saved)
            assert world.accept() == (2, CHANGED), (at, counted)
            assert calls.saved, at
            calls.assert_offset_left_to_the_write()
        assert world.rules.read_bytes() == saved, (at, counted)
        assert world.store.read_bytes() == store
        assert world.records() == ([], [])

    world.accepted()  # the file left alone: the rules are added behind the save
    assert world.rules.read_bytes().startswith(saved)
    assert len(world.recorded()) == 3
    _recorded_rules_are_in_the_file(world)


@pytest.mark.parametrize("link", ["none", "link-retargeted", "renamed-over-the-target"])
def test_a_save_by_rename_before_any_lookup_after_the_write_is_kept(
    world: World, monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    """A6(c): a save by rename before each call after the write that looks the path up."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    target = _linked(world) if link != "none" else world.rules
    counted = _counted(world, lambda patched: _armed_by_the_write(patched, world))
    lookups = [at for at, call in enumerate(counted, 1) if call.name in _LOOKUPS]
    assert lookups, counted
    saved = _earlier_line(RULES)
    other = world.write_rules(_same_length(200), world.root / "other" / "rules.toml")
    world.store.unlink()  # the records of the run with no save
    world.old_store()

    def save() -> None:
        if link == "link-retargeted":
            new = world.root / "link.tmp"
            new.symlink_to(other)
            os.replace(new, world.rules)
        else:
            world.save_by_rename(saved, over=target)

    store = world.store.read_bytes()
    for at in lookups:
        if link == "link-retargeted":
            world.rules.unlink()
            world.rules.symlink_to(target)
        world.write_rules(RULES, target)
        with monkeypatch.context() as patched:
            calls = _armed_by_the_write(patched, world)
            calls.at = at
            calls.save = save
            assert world.accept() == (2, CHANGED), (at, counted)
            assert calls.saved
        expected = other.read_bytes() if link == "link-retargeted" else saved
        assert world.rules.read_bytes() == expected, (at, counted)
        assert world.store.read_bytes() == store
        assert world.records() == ([], [])
        if link != "none":
            assert world.rules.is_symlink()

    world.accepted()  # left alone: added to what the path names
    assert len(world.recorded()) == 3
    _recorded_rules_are_in_the_file(world)


@pytest.mark.parametrize("kind", ["same-length", "shorter", "longer", "by-rename"])
def test_a_save_after_the_write_that_keeps_the_rules_says_they_may_be_left(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A6(c)/(d) with a save that kept the block: an editor that reloaded the file after
    the write saves it with an earlier line changed, in place before each call that reads
    or checks the file, or by rename before each that looks the path up. The call exits 2
    and records nothing, the save is kept, and since the file the path names holds the
    rules the message says they may have been left; the same file run again records them
    and appends nothing."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    counted = _counted(world, lambda patched: _armed_by_the_write(patched, world))
    block = world.rules.read_bytes()[len(RULES) :]
    _assert_content_read_last(counted, RULES + block)
    edits = {
        "same-length": _earlier_line(RULES),
        "shorter": RULES.replace(b"# my rules\n", b"# mine\n"),
        "longer": RULES.replace(b"# my rules\n", b"# my own rules\n"),
        "by-rename": RULES.replace(b"# my rules\n", b"# mine\n"),
    }
    saved = edits[kind] + block
    assert _loads(saved)
    if kind == "by-rename":
        points = [at for at, call in enumerate(counted, 1) if call.name in _LOOKUPS]
        assert points, counted
    else:
        points = list(range(1, len(counted) + 1))
    world.store.unlink()  # the records of the run with no save
    world.old_store()

    store = world.store.read_bytes()
    for at in points:
        world.write_rules(RULES)
        with monkeypatch.context() as patched:
            calls = _armed_by_the_write(patched, world)
            calls.at = at
            if kind == "by-rename":
                calls.save = lambda: world.save_by_rename(saved)
            else:
                calls.save = lambda: world.rules.write_bytes(saved)
            assert world.accept() == (2, CHANGED_LEFT), (at, counted)
            assert calls.saved, at
            calls.assert_offset_left_to_the_write()
        assert world.rules.read_bytes() == saved, (at, counted)
        assert world.store.read_bytes() == store
        assert world.records() == ([], [])

    world.accepted()  # the rules are in the file: recorded, nothing appended
    assert world.rules.read_bytes() == saved
    assert world.recorded() == [_rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")]


def test_a_save_after_the_final_read_is_a_later_edit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W1, which stays open: a save after the final read and before COMMIT is a later edit
    of a rule already accepted."""
    world.old_store()
    text = _marked(world.mine(), POWER="a")
    world.save(text)
    real_transaction = staging.Store.transaction

    @contextlib.contextmanager
    def transaction(store: staging.Store) -> Iterator[staging.Store]:
        with real_transaction(store):
            yield store
            world.rules.write_bytes(_earlier_line(world.rules.read_bytes()))

    with monkeypatch.context() as patched:
        patched.setattr(staging.Store, "transaction", transaction)
        world.accepted()

    # Here the save kept the rule: it is recorded, and in the file.
    assert world.recorded() == [_rule_id(text, "POWER")]
    _recorded_rules_are_in_the_file(world)


# --- A7: a save before the write, the take-back, and what the user is told -----------------

# W4, which stays open: an editor's save in place lands after the check before the write
# and before the write, so the block, or the start of it a short write got in, lands
# behind the save. That file is not the bytes read and the block: it is left.
_W4_SAVES = {
    "edit": _earlier_line(RULES),  # a hand-written rule's target, the length kept
    "longer": RULES.replace(b"# my rules\n", b"# my own rules, typed over\n"),
    "rule-list": b"version = 1\n\n# my rules\nrule = []\n",  # shorter; nothing loads behind it
}


def _first_rule_end(block: bytes) -> int:
    return block.index(b"\n[[rule]]\n", 1)


# How much of the block the one write gets in.
_W4_WRITES: dict[str, Callable[[bytes], int]] = {
    "full": len,
    "short-before-the-first-id": lambda block: block.index(b"id = ") + len(b"id = "),
    "short-in-the-second-rule": lambda block: _first_rule_end(block) + 30,
    "short-after-the-first-rule": _first_rule_end,
}


def _saved_then_written(
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    saved: bytes,
    size: Callable[[bytes], int],
    *,
    raises: bool = False,
) -> list[bytes]:
    """At the one write to the rules file an editor's save in place lands first, then the
    write gets ``size(block)`` bytes of the block in and returns that count, or, with
    ``raises``, raises a full disk's error instead, so that the call never learns how much
    got in. The blocks the call gave the write, one per call."""
    real, real_fstat = os.write, os.fstat
    inode = world.rules.stat().st_ino
    blocks: list[bytes] = []

    def write(descriptor: int, data: bytes) -> int:
        if real_fstat(descriptor).st_ino != inode:
            return real(descriptor, data)
        blocks.append(bytes(data))
        world.rules.write_bytes(saved)  # in place: the same file
        written = real(descriptor, data[: size(data)])
        if raises:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return written

    monkeypatch.setattr(os, "write", write)
    return blocks


@pytest.mark.parametrize("way", ["returns", "enospc"])
@pytest.mark.parametrize("write", list(_W4_WRITES))
@pytest.mark.parametrize("save", list(_W4_SAVES))
def test_a_save_in_place_before_the_write_is_left_with_what_got_in_behind_it(
    world: World, monkeypatch: pytest.MonkeyPatch, save: str, write: str, way: str
) -> None:
    """A7, W4: the call exits 2, records nothing, and leaves the save with what the write
    got in behind it. (i) Where that loads, the message says the rules may have been left,
    and the same file run again records them and appends the rest. (ii) Where it does not,
    the message says to fix or remove the end of the file; run again, the file is refused
    as not valid and nothing changes; repaired by hand, by deleting what the write left at
    its end (or the line `rule = []`), the same file run again takes every rule.

    The write returns its count, or raises a full disk's error after the bytes got in, so
    that only the offset says how much did. A save that changed the file's length moved
    where the write began (iteration 5's P1): the message is still told from what got in,
    not from the offset less the bytes read."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    saved = _W4_SAVES[save]
    assert _loads(saved)
    store = world.store.read_bytes()
    meant = [_rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")]

    with monkeypatch.context() as patched:
        blocks = _saved_then_written(
            patched, world, saved, _W4_WRITES[write], raises=way == "enospc"
        )
        code, message = world.accept()

    (block,) = blocks  # one write, never a second for the rest
    got_in = block[: _W4_WRITES[write](block)]
    left = world.rules.read_bytes()
    assert left == saved + got_in
    assert world.store.read_bytes() == store
    assert world.records() == ([], [])
    loads = _loads(left)
    assert loads is (save != "rule-list" and write in ("full", "short-after-the-first-rule"))
    assert (code, message) == (2, CHANGED_LEFT if loads else CHANGED_UNLOADABLE)

    if not loads:
        world.refused(2, INVALID)
        repaired = left.replace(b"rule = []\n", b"")  # or the bytes the write left
        if not _loads(repaired):
            repaired = repaired[: len(repaired) - len(got_in)]
        world.write_rules(repaired)
        left = repaired
    world.accepted()  # the same candidate file again
    assert world.rules.read_bytes().startswith(left)
    assert list(_load(world.rules))[-3:] == meant
    assert world.recorded() == meant
    assert world.records()[1] == [(_find(text, "OMEGA")[1]["id"], 2, 2)]


def test_a_staging_failure_behind_a_save_before_the_write_says_the_rule_may_be_left(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save lands before the write and the insert then fails: the rules stay behind
    the save, which loads with them, and the user is told so."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    saved = _earlier_line(RULES)
    store = world.store.read_bytes()

    with monkeypatch.context() as patched:
        _failing_insert(patched)
        _at_the_write(patched, world, before=lambda: world.rules.write_bytes(saved))
        assert world.accept() == (2, STAGING_LEFT)

    left = world.rules.read_bytes()
    assert left.startswith(saved)
    assert _loads(left)
    assert list(_load(world.rules))[-3:] == [
        _rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")
    ]
    assert world.store.read_bytes() == store
    world.accepted()  # records them, and appends nothing
    assert world.rules.read_bytes() == left
    assert len(world.recorded()) == 3


def _failing_insert(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The first acceptance record fails to be inserted, after the write."""
    failed: list[bool] = []
    real = staging.Store.record_acceptance

    def record_acceptance(store: staging.Store, *args: Any, **kwargs: Any) -> None:
        if not failed:
            failed.append(True)
            raise sqlite3.OperationalError("disk I/O error")
        real(store, *args, **kwargs)

    monkeypatch.setattr(staging.Store, "record_acceptance", record_acceptance)
    return failed


class _CommitFails:
    """A connection whose first ``COMMIT`` of an acceptance fails: leaving the
    transaction open, or with ``ended``, rolled back by SQLite itself."""

    def __init__(self, db: sqlite3.Connection, ended: bool, fired: list[bool]) -> None:
        self._db = db
        self._ended = ended
        self._fired = fired
        self._recorded = False

    def execute(self, sql: str, *args: Any) -> Any:
        if sql.startswith("INSERT INTO rule_acceptances"):
            self._recorded = True
        if sql == "COMMIT" and self._recorded and not self._fired:
            self._fired.append(True)
            if self._ended:
                self._db.execute("ROLLBACK")
            raise sqlite3.OperationalError("database or disk is full")
        return self._db.execute(sql, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)


def _failing_commit(monkeypatch: pytest.MonkeyPatch, *, ended: bool) -> list[bool]:
    fired: list[bool] = []
    real = staging.Store.__init__

    def init(store: staging.Store, connection: sqlite3.Connection) -> None:
        real(store, _CommitFails(connection, ended, fired))  # type: ignore[arg-type]

    monkeypatch.setattr(staging.Store, "__init__", init)
    return fired


@pytest.mark.parametrize("where", ["insert", "commit-left-open", "commit-ended"])
def test_a_staging_failure_after_the_write_records_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """A7(iii): a failed insert, and a failed COMMIT, end with no record. With no save, the
    file holds exactly what was read and what was written: the take-back cuts it back,
    under the lock (taken again where SQLite ended the transaction)."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    store = world.store.read_bytes()

    with monkeypatch.context() as patched:
        if where == "insert":
            fired = _failing_insert(patched)
        else:
            fired = _failing_commit(patched, ended=where == "commit-ended")
        code, message = world.accept()

    assert fired
    assert world.rules.read_bytes() == RULES
    assert (code, message) == (2, STAGING)
    assert world.records() == ([], [])  # the store opened again
    assert world.store.read_bytes() == store
    assert world.version() == 2  # the upgrade went with the records

    world.accepted()
    assert len(world.recorded()) == 3
    assert [table["id"] for table in _added(world)] == [
        _rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")
    ]


def _full_last_page(world: World) -> set[str]:
    """A version 3 store whose acceptance table has no room left on its last page, so
    that the next acceptance needs a new one: earlier acceptances of other rules, of the
    size of those a call records, inserted until one more does not fit in the store's
    pages. Their rule IDs."""
    world.old_store()
    staging.open_store().close()  # upgraded to version 3, as `propose` upgrades it
    fillers: set[str] = set()
    full = ""
    with contextlib.closing(sqlite3.connect(world.store, isolation_level=None)) as db:
        assert db.execute("PRAGMA freelist_count").fetchone()[0] == 0
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        db.execute(f"PRAGMA max_page_count = {pages}")
        for count in itertools.count():
            rule_id = f"mined-{count:016x}"
            try:
                db.execute(
                    "INSERT INTO rule_acceptances (rule_id, candidate_id,"
                    " held_out_coverage, held_out_correct, min_precision, min_held_out,"
                    " mined_cutoff, accepted_ts) VALUES (?, ?, 0, 0, '0.9', 0,"
                    " '2020-01-01', '2020-01-01T00:00:00+00:00')",
                    (rule_id, rule_id.removeprefix("mined-")),
                )
            except sqlite3.OperationalError as error:
                full = error.sqlite_errorname
                break
            fillers.add(rule_id)
    assert (full, bool(fillers)) == ("SQLITE_FULL", True)
    return fillers


@pytest.mark.parametrize(
    "second", ["alone", "another-run-records-one", "another-run-records-all"]
)
def test_a_full_disk_that_ends_the_transaction_takes_back_only_an_unrecorded_append(
    world: World, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    """A7(iii) with SQLite's own `SQLITE_FULL` on the acceptance insert, the store's pages
    capped where they are, as a full disk caps them. SQLite then ends the transaction
    itself and gives the lock up, before the call can take its append back. A second run in
    that gap finds rules of the block in the file and records them: one, its file marking
    only that line `a`, or all three, the same file. The first run must then leave the
    block, for no record may lack its rule. The same file run again is refused whole as
    accepted (A8, unchanged), so the message does not say to run it again: it says to mark
    `a` only the lines whose rules are not accepted yet, and so marked, the file records
    the rest and appends nothing. Alone, the call takes the block back under the lock
    taken again."""
    fillers = _full_last_page(world)
    mined = world.mine()
    text = _marked(mined, **THREE)
    world.save(text)
    ours = [_rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")]
    if second == "another-run-records-one":
        other = world.save(_marked(mined, POWER="a"), "other.candidates")
    else:
        other = world.saved
    real = staging.Store.record_acceptance
    seen: list[tuple[str, bool]] = []
    runs: list[tuple[int, str]] = []

    def record_acceptance(store: staging.Store, *args: Any, **kwargs: Any) -> None:
        if seen:
            real(store, *args, **kwargs)
            return
        pages = store._db.execute("PRAGMA page_count").fetchone()[0]
        store._db.execute(f"PRAGMA max_page_count = {pages}")  # the disk is full
        try:
            real(store, *args, **kwargs)
        except sqlite3.OperationalError as error:
            seen.append((error.sqlite_errorname, store.in_transaction))
            if second != "alone":
                runs.append(world.accept(saved=other))
            raise
        raise AssertionError("the acceptance went in")

    with monkeypatch.context() as patched:
        patched.setattr(staging.Store, "record_acceptance", record_acceptance)
        code, message = world.accept()

    assert seen == [("SQLITE_FULL", False)]  # SQLite ended the transaction itself
    content = world.rules.read_bytes()
    recorded = set(world.recorded()) - fillers
    if second == "alone":
        assert (code, message) == (2, STAGING)
        assert (content, recorded, world.records()[1]) == (RULES, set(), [])
        world.accepted()  # the disk has room again
        assert set(world.recorded()) - fillers == set(ours)
        assert list(_load(world.rules)) == [PRIVATE_RULE, *ours]
        return

    assert runs == [(0, "")]
    assert (code, message) == (2, STAGING_OVERTAKEN)
    assert recorded == (set(ours[:1]) if second == "another-run-records-one" else set(ours))
    assert list(_load(world.rules)) == [PRIVATE_RULE, *ours]  # the block left whole
    # Run again unchanged, the file is refused as accepted, and nothing changes.
    world.refused(5, _line(_find(text, CREDITOR)[0], ALREADY))

    # As the message says: the lines whose rules are accepted made undecided, the rest kept.
    done = {
        word: "?" for word in ("POWER", "KAPPA", "ZETA") if _rule_id(text, word) in recorded
    }
    world.save(_marked(text, **done))
    world.accepted()
    assert world.rules.read_bytes() == content  # recorded, nothing appended
    assert set(world.recorded()) - fillers == set(ours)
    assert world.records()[1] == [(_find(text, "OMEGA")[1]["id"], 2, 2)]


def _armed_by_the_failure(monkeypatch: pytest.MonkeyPatch, world: World) -> _Calls:
    """Counting from when the record fails, after the write, to the cut."""
    inode = world.rules.stat().st_ino
    real_write, real_fstat, real_ftruncate = os.write, os.fstat, os.ftruncate
    calls = _Calls(monkeypatch)

    def write(descriptor: int, data: bytes) -> int:
        if real_fstat(descriptor).st_ino == inode:
            calls.descriptor = descriptor
        return real_write(descriptor, data)

    def record_acceptance(store: staging.Store, *args: Any, **kwargs: Any) -> None:
        calls.armed = True
        raise sqlite3.OperationalError("disk I/O error")

    def ftruncate(descriptor: int, length: int) -> None:
        calls.armed = False
        real_ftruncate(descriptor, length)

    module = importlib.import_module("autobook.pipeline.rule_accept")
    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(staging.Store, "record_acceptance", record_acceptance)
    monkeypatch.setattr(module.os, "ftruncate", ftruncate)
    return calls


@pytest.mark.parametrize(
    "kind", ["in-place-keeping-the-block", "in-place-without-it", "by-rename"]
)
def test_a_save_before_the_take_backs_read_is_never_cut(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A7: the insert fails after the whole block got in, and an editor's save lands before
    each call of the take-back up to its last read: in place, as long as the bytes read and
    the block, the block kept and an earlier comment changed; in place without the block; or
    by rename (the take-back finds the path names another file). The save is never cut, and
    the message says whether the rules may have been left in what the path names."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    store = world.store.read_bytes()
    with monkeypatch.context() as patched:
        writes = _writes_to_the_rules_file(patched, world)
        calls = _armed_by_the_failure(patched, world)
        assert world.accept() == (2, STAGING)
    (block,) = writes
    counted = calls.calls
    assert counted
    _assert_content_read_last(counted, RULES + block)  # the take-back's, before its cut
    calls.assert_offset_left_to_the_write()
    assert world.rules.read_bytes() == RULES  # taken back
    if kind == "in-place-keeping-the-block":
        saved = RULES.replace(b"# my rules", b"# My rules") + block
        assert len(saved) == len(RULES + block)
    else:
        saved = _earlier_line(RULES)

    for at in range(1, len(counted) + 1):
        world.write_rules(RULES)
        with monkeypatch.context() as patched:
            calls = _armed_by_the_failure(patched, world)
            calls.at = at
            if kind == "by-rename":
                calls.save = lambda: world.save_by_rename(saved)
            else:
                calls.save = lambda: world.rules.write_bytes(saved)
            told = STAGING_LEFT if kind == "in-place-keeping-the-block" else STAGING
            assert world.accept() == (2, told), (at, counted)
            assert calls.saved
        assert world.rules.read_bytes() == saved, (at, counted)
        assert world.store.read_bytes() == store
        assert world.records() == ([], [])

    world.accepted()  # the same file again: records the rules the save kept, or adds them
    assert len(world.recorded()) == 3
    _recorded_rules_are_in_the_file(world)


@pytest.mark.parametrize("call", ["write", "fsync"])
def test_an_interrupt_right_after_the_write_records_and_leaves_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    world.old_store()
    world.save(_marked(world.mine(), **THREE))

    def interrupt() -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        _at_the_write(patched, world, after=interrupt, call=call)
        world.refused(130, INTERRUPTED, check=False)

    world.accepted()
    assert len(_added(world)) == 3


# The one write to the rules file stops part way. It returns its count (a full disk took no
# more), or raises a full disk's error or a Ctrl-C instead, so that only the descriptor's
# offset knows how much got in. Each way's exit code and message where no save came.
_CUT_SHORT = {
    "returns": (2, UNREADABLE),
    "enospc": (2, UNREADABLE),
    "interrupted": (130, INTERRUPTED),
}


def _cut_short(
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    size: Callable[[bytes], int],
    way: str,
    save: Callable[[], object] | None = None,
) -> tuple[_Calls, list[bytes]]:
    """The one write to the rules file gets ``size(block)`` bytes of the block in, then
    goes on as ``way`` says (:data:`_CUT_SHORT`); ``save``, if given, lands right after
    the bytes got in. The calls that read or check a file are counted from the write to
    the take-back's cut. Also the blocks given to the write, one per call."""
    inode = world.rules.stat().st_ino
    real_write, real_fstat, real_ftruncate = os.write, os.fstat, os.ftruncate
    calls = _Calls(monkeypatch)
    blocks: list[bytes] = []

    def write(descriptor: int, data: bytes) -> int:
        if real_fstat(descriptor).st_ino != inode:
            return real_write(descriptor, data)
        blocks.append(bytes(data))
        written = real_write(descriptor, data[: size(data)])
        if save is not None:
            save()
        calls.descriptor = descriptor
        calls.armed = True
        if way == "enospc":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        if way == "interrupted":
            raise KeyboardInterrupt
        return written

    def ftruncate(descriptor: int, length: int) -> None:
        calls.armed = False  # the cut: the counting ends
        real_ftruncate(descriptor, length)

    module = importlib.import_module("autobook.pipeline.rule_accept")
    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(module.os, "ftruncate", ftruncate)
    return calls, blocks


@pytest.mark.parametrize("way", list(_CUT_SHORT))
def test_a_write_that_stops_part_way_is_cut_off(
    world: World, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """A7: half the block gets in, through one write and never a second for the rest. With
    no save, what got in is cut off, the count taken from the offset where the write did
    not return it: the file is as it was and nothing is recorded."""
    world.old_store()
    world.save(_marked(world.mine(), **THREE))

    with monkeypatch.context() as patched:
        calls, blocks = _cut_short(patched, world, lambda block: len(block) // 2, way)
        world.refused(*_CUT_SHORT[way], check=False)

    assert len(blocks) == 1
    calls.assert_offset_left_to_the_write()
    world.accepted()
    assert len(_added(world)) == 3


# A rules file with a comment before the hand-written rule, and one right before the block.
COMMENTED = RULES.replace(b"# my rules\n", b"# first\n") + b"# last\n"
# A comment typed over, the length kept.
_COMMENTS = {"first": (b"# first", b"# FIRST"), "last": (b"# last", b"# LAST")}


def _rule_starts(block: bytes) -> list[int]:
    return [match.start() for match in re.finditer(rb"\n\[\[rule\]\]\n", block)]


# Where the write stops: always after the whole first rule of the three, in the second.
_IN_THE_SECOND: dict[str, Callable[[bytes], int]] = {
    "its-first-byte": lambda block: _rule_starts(block)[1] + 1,
    "in-its-id": lambda block: _rule_starts(block)[1] + 25,
    "in-its-target": lambda block: _rule_starts(block)[2] - 2,
}


@pytest.mark.parametrize("comment", list(_COMMENTS))
@pytest.mark.parametrize("stop", list(_IN_THE_SECOND))
@pytest.mark.parametrize("way", list(_CUT_SHORT))
def test_a_save_after_a_short_write_is_never_cut(
    world: World, monkeypatch: pytest.MonkeyPatch, way: str, stop: str, comment: str
) -> None:
    """A7 (v4's T3 failure): the one write gets the first rule and part of the second in,
    and an editor's save lands after it, before the take-back's last read: right after the
    write, or before each call of the take-back. The save keeps what the write got in and
    types over an earlier comment, so it is exactly as long as the bytes read and what got
    in, yet it is not them: it is never cut. The call records nothing, and the message is
    the one that fits the file the save left; a Ctrl-C's is `interrupted`. (A whole block
    behind such a save, and a save by rename after the write:
    `test_a_save_after_the_write_that_keeps_the_rules_says_they_may_be_left`.)"""
    world.old_store()
    world.write_rules(COMMENTED)
    world.save(_marked(world.mine(), **THREE))
    store = world.store.read_bytes()
    size = _IN_THE_SECOND[stop]

    with monkeypatch.context() as patched:
        calls, blocks = _cut_short(patched, world, size, way)
        world.refused(*_CUT_SHORT[way], check=False)
    (block,) = blocks
    got_in = block[: size(block)]
    assert _rule_starts(block)[1] < len(got_in) < _rule_starts(block)[2]
    counted = calls.calls
    _assert_content_read_last(counted, COMMENTED + got_in)  # the take-back's last read
    calls.assert_offset_left_to_the_write()
    old, new = _COMMENTS[comment]
    saved = COMMENTED.replace(old, new) + got_in
    assert len(saved) == len(COMMENTED + got_in)
    code, message = _CUT_SHORT[way]
    if code == 2:
        message = CHANGED_LEFT if _loads(saved) else CHANGED_UNLOADABLE

    for at in range(len(counted) + 1):  # 0: in the write, right after the bytes got in
        world.write_rules(COMMENTED)
        with monkeypatch.context() as patched:
            in_the_write = (lambda: world.rules.write_bytes(saved)) if at == 0 else None
            calls, blocks = _cut_short(patched, world, size, way, in_the_write)
            if at:
                calls.at = at
                calls.save = lambda: world.rules.write_bytes(saved)
            assert world.accept() == (code, message), (at, counted)
            assert at == 0 or calls.saved
        assert len(blocks) == 1
        calls.assert_offset_left_to_the_write()
        assert world.rules.read_bytes() == saved, (at, counted)
        assert world.store.read_bytes() == store
        assert world.records() == ([], [])


# Saves that do not load and end with a line feed, as the block begins, and hold nothing
# of it: a value left open, and the hand-written rule's target emptied.
_HOLDING_NOTHING_WRITTEN = {
    "value-left-open": b"version = [\n",
    "target-emptied": RULES.replace(b'target = "Expenses:Fun"\n', b"target =\n"),
}

# Where the one write stops: in the first table's header (the line feed and `[[r`), or in
# the second rule.
_HEADER_OR_LATER: dict[str, Callable[[bytes], int]] = {
    "in-the-first-header": lambda block: block.index(b"[[rule]]") + 3,
    "in-the-second-rule": lambda block: _rule_starts(block)[1] + 25,
}


@pytest.mark.parametrize("stop", list(_HEADER_OR_LATER))
@pytest.mark.parametrize("save", list(_HOLDING_NOTHING_WRITTEN))
@pytest.mark.parametrize("by_rename", [False, True], ids=["in-place", "by-rename"])
def test_a_save_holding_nothing_written_is_not_told_to_hold_it_where_the_count_is_unknown(
    world: World, monkeypatch: pytest.MonkeyPatch, by_rename: bool, save: str, stop: str
) -> None:
    """A7's reason where the write's count is unknown: the one write gets part of the block
    in and raises a full disk's error instead of returning, and an editor's save lands
    right after, in place or by rename. The save does not load, ends with a line feed, the
    byte the block begins with, and holds nothing the write got in. It is kept and nothing
    is recorded, and since the file the path names holds nothing written, the message says
    that nothing was changed, not to fix or remove the end of the file: the line feed alone
    is not taken as the write's. Run again, the user's own file is refused as not valid;
    once they mend it, the same candidate file takes every rule."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    saved = _HOLDING_NOTHING_WRITTEN[save]
    assert saved.endswith(b"\n")
    assert not _loads(saved)
    size = _HEADER_OR_LATER[stop]
    store = world.store.read_bytes()

    def save_it() -> None:
        if by_rename:
            world.save_by_rename(saved)
        else:
            world.rules.write_bytes(saved)

    with monkeypatch.context() as patched:
        calls, blocks = _cut_short(patched, world, size, "enospc", save_it)
        assert world.accept() == (2, CHANGED)
    (block,) = blocks  # one write, never a second for the rest
    got_in = block[: size(block)]
    assert block.startswith(b"\n")
    assert len(got_in) > 1
    assert not saved.endswith(got_in)  # what got in is not at its end
    assert b"mined-" not in saved  # nor a rule ID of the block in it
    calls.assert_offset_left_to_the_write()
    assert world.rules.read_bytes() == saved
    assert world.store.read_bytes() == store
    assert world.records() == ([], [])

    world.refused(2, INVALID)  # the user's own save is what does not load
    world.write_rules(RULES)  # mended by hand
    world.accepted()
    assert list(_load(world.rules))[-3:] == [
        _rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")
    ]
    assert len(world.recorded()) == 3


_KILLED_AFTER_THE_WRITE = """
import os, sys
from autobook import cli

inode = os.stat(sys.argv[1]).st_ino
saved = bytes.fromhex(sys.argv[2])  # an editor's save in place just before the write
size = int(sys.argv[3])  # what the write gets in; all of it where negative
real = os.write

def write(descriptor, data):
    if os.fstat(descriptor).st_ino != inode:
        return real(descriptor, data)
    if saved:
        with open(sys.argv[1], "r+b") as file:
            file.write(saved)
            file.truncate()
    real(descriptor, data if size < 0 else data[:size])
    os._exit(77)

os.write = write
sys.exit(cli.main(sys.argv[4:]))
"""


@pytest.mark.parametrize("case", ["behind-a-save-it-does-not-load-with", "after-a-short-write"])
def test_a_kill_after_the_write_that_leaves_a_file_that_does_not_load_is_repaired_by_hand(
    world: World, case: str
) -> None:
    """W3, which stays open: a kill no handler sees right after the write, before the
    take-back. Behind a save in place just before the write whose last line is `rule = []`
    (W4), the whole block does not load; after a short write, the start of a rule does not
    load. Nothing is recorded, and run again the file is refused as not valid and nothing
    changes. Repaired by hand (that line deleted, or what the write left at the end), the
    same candidate file run again takes every rule."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    saved = b"version = 1\n\n# my rules\nrule = []\n" if case.startswith("behind") else b""
    size = -1 if saved else 100
    argv = ["rules", "accept", "--from", str(world.saved), "--coa", str(world.coa)]
    child = subprocess.run(  # noqa: S603 - the interpreter running this test
        [
            sys.executable,
            "-c",
            _KILLED_AFTER_THE_WRITE,
            str(world.rules),
            saved.hex(),
            str(size),
            *argv,
            "--rules",
            str(world.rules),
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert child.returncode == 77, child.stderr.decode()

    content = world.rules.read_bytes()
    head = saved or RULES
    assert content.startswith(head)
    assert not _loads(content)
    assert world.records() == ([], [])
    meant = [_rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")]
    if saved:
        block = content[len(saved) :]
        assert list(_load_bytes(RULES + block)) == [PRIVATE_RULE, *meant]  # the whole block
    else:
        assert len(content) == len(RULES) + size

    world.refused(2, INVALID)

    # By hand: the save's broken line removed, or what the write left at the end deleted.
    repaired = content.replace(b"rule = []\n", b"") if saved else content[: len(RULES)]
    world.write_rules(repaired)
    world.accepted()
    assert world.rules.read_bytes().startswith(repaired)
    assert list(_load(world.rules))[-3:] == meant
    assert world.recorded() == meant


@pytest.mark.parametrize("marks", [{"ZETA": "a"}, THREE], ids=["one-rule", "three-rules"])
def test_no_start_of_the_append_loads_as_another_rule(
    world: World, marks: dict[str, str]
) -> None:
    """The short-write window: a kill no handler sees, after a short write, can leave any
    start of the block at the end of the file. None loads with a rule of the block that
    differs from the one meant, an `auto = false` fallen back to `true` above all."""
    text = _marked(world.mine(), **marks)
    world.save(text)
    world.accepted()
    whole = world.rules.read_bytes()
    block = whole[len(RULES) :]
    rules = _rules_module()
    meant = {rule.id: rule for rule in rules.loads(whole).rules if rule.id != PRIVATE_RULE}
    assert len(meant) == len([mark for mark in marks.values() if mark == "a"])
    assert meant[_rule_id(text, "ZETA")].auto is False

    loading = 0
    for k in range(len(block) + 1):
        try:
            found = rules.loads(RULES + block[:k])
        except rules.RulesError:
            continue
        loading += 1
        for rule in found.rules:
            if rule.id in meant:
                assert rule == meant[rule.id], (k, rule.id)
    assert loading >= len(meant) + 1  # at least the file as it was and each whole rule


def test_a_rule_another_run_recorded_after_the_rollback_stays_in_the_file(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first run appends two rules and is interrupted before its commit. While it has
    given up the lock, a second run finds one of them in the file and records it. The
    first run's clean-up then must not cut that rule off."""
    world.old_store()
    text = world.mine()
    power, kappa = _rule_id(text, "POWER"), _rule_id(text, "KAPPA")
    world.save(_marked(text, POWER="a", KAPPA="a"))
    other = world.save(_marked(text, POWER="a"), "other.candidates")
    real = staging.Store.transaction
    calls: list[bool] = []
    second: list[tuple[int, str]] = []

    @contextlib.contextmanager
    def transaction(store: staging.Store) -> Iterator[staging.Store]:
        calls.append(True)
        call = len(calls)
        if call == 2:  # the first run's clean-up, before it takes the lock again
            second.append(world.accept(saved=other))
        with real(store):
            yield store
            if call == 1:  # appended and recorded, not committed
                raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(staging.Store, "transaction", transaction)
        assert world.accept() == (130, INTERRUPTED)

    assert second == [(0, "")]
    assert world.recorded() == [power]
    _recorded_rules_are_in_the_file(world)
    assert set(list(_load(world.rules))[-2:]) == {power, kappa}

    # The rule left without a record is recorded by a file that accepts it, and nothing
    # is appended; the first file is refused, since one of its rules has a record.
    content = world.rules.read_bytes()
    world.refused(5, _line(_find(text, CREDITOR)[0], ALREADY))
    world.save(_marked(text, KAPPA="a"), "kappa.candidates")
    world.accepted(saved=world.root / "kappa.candidates")
    assert world.recorded() == [power, kappa]
    assert world.rules.read_bytes() == content


# --- A7: SIGINT, SIGTERM and SIGHUP, sent for real -------------------------------------------

# `rules accept` in a process of its own, which sends itself each signal planned at a named
# point, for real: an exception raised in its place would pass without a handler. It prints
# the signals it sent and whether the handlers are as they were before the call.
_SIGNALLED = r"""
import contextlib, errno, json, os, signal, sqlite3, sys

# As a command started from a terminal has them: Ctrl-C raises, SIGTERM and SIGHUP end it.
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
signal.signal(signal.SIGHUP, signal.SIG_DFL)

from autobook import cli, staging
from autobook.pipeline import rule_accept

plan = json.loads(sys.argv[1])
inode = os.stat(plan["rules"]).st_ino
sent = []
failed = []  # the COMMIT made to fail, once it has
traced = []  # the lines of `_commit` run after it, while a handler of the call is in place

def send(point):
    for at, name in plan["signals"]:
        if at == point and [at, name] not in sent:
            sent.append([at, name])
            if name == "KeyboardInterrupt":  # raised where it would be, with no signal
                raise KeyboardInterrupt
            os.kill(os.getpid(), getattr(signal, name))
            return

def ours(descriptor):
    with contextlib.suppress(OSError):
        return os.fstat(descriptor).st_ino == inode
    return False

real_write = os.write
def write(descriptor, data):
    if not ours(descriptor):
        return real_write(descriptor, data)
    if plan.get("short"):
        data = data[: len(data) // 2]
    written = real_write(descriptor, data)
    send("write")  # right after the system call
    if plan.get("enospc"):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    return written
os.write = write

real_record = rule_accept._record
def record(*args, **kwargs):
    real_record(*args, **kwargs)
    send("records")
rule_accept._record = record

real_check = rule_accept._RulesFile.check
def check(self, added):
    real_check(self, added)
    if added:
        send("final-check")
rule_accept._RulesFile.check = check

real_lseek = os.lseek
def lseek(descriptor, position, how):
    if ours(descriptor):
        send("take-back")  # its first call, before its last read
    return real_lseek(descriptor, position, how)
os.lseek = lseek

real_ftruncate = os.ftruncate
def ftruncate(descriptor, length):
    real_ftruncate(descriptor, length)
    send("cut")  # after the cut, before the rollback
os.ftruncate = ftruncate

real_transaction = staging.Store.transaction
@contextlib.contextmanager
def transaction(store):
    with real_transaction(store):
        yield store
        send("before-commit")  # the body is done, and COMMIT is next
    send("commit")  # COMMIT has returned
staging.Store.transaction = transaction

class Busy:
    # A connection whose first COMMIT fails as that of a store another process reads
    # does, once the busy timeout is out: it raises and leaves the transaction open.
    def __init__(self, db):
        self._db = db
    def execute(self, sql, *args):
        if sql == "COMMIT" and not failed:
            failed.append(True)
            raise sqlite3.OperationalError("database is locked")
        return self._db.execute(sql, *args)
    def __getattr__(self, name):
        return getattr(self._db, name)

if plan.get("busy"):
    real_init = staging.Store.__init__
    def init(store, connection):
        real_init(store, Busy(connection))
    staging.Store.__init__ = init

numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
before = [signal.getsignal(number) for number in numbers]

# A trace function makes a signal land before a chosen line that `_commit` runs once the
# COMMIT failed, while a handler of the call is in place: the handler runs in the trace
# function, before that line. Python checks for a signal between the steps of the
# interpreter where it likes, so only this puts one there every time.
if "trace" in plan:
    committing = rule_accept._commit.__code__
    def local(frame, event, arg):
        if event == "line" and failed and signal.getsignal(signal.SIGTERM) != before[1]:
            traced.append(frame.f_lineno)
            if len(traced) == plan["trace"]:
                send("after-the-failed-commit")
        return local
    def tracer(frame, event, arg):
        return local if frame.f_code is committing else None
    real_commit = rule_accept._commit
    def commit(*args, **kwargs):
        sys.settrace(tracer)
        try:
            return real_commit(*args, **kwargs)
        finally:
            sys.settrace(None)
    rule_accept._commit = commit

code = cli.main(plan["argv"])
after = [signal.getsignal(number) for number in numbers]
printed = {"sent": sent, "restored": after == before}
if "trace" in plan:
    printed["traced"] = traced
print(json.dumps(printed))
sys.exit(code)
"""


def _signalled(
    world: World, signals: list[tuple[str, str]], **plan: object
) -> tuple[int, str, dict[str, Any]]:
    """``rules accept`` of the saved candidate file in a process that sends itself each of
    ``signals`` (a point, a signal's name) there: its exit code, standard error, and what it
    printed."""
    argv = ["rules", "accept", "--from", str(world.saved), "--coa", str(world.coa)]
    argv += ["--rules", str(world.rules)]
    planned = {"rules": str(world.rules), "argv": argv, "signals": signals, **plan}
    child = subprocess.run(  # noqa: S603 - the interpreter running this test
        [sys.executable, "-c", _SIGNALLED, json.dumps(planned)],
        capture_output=True,
        timeout=120,
        check=False,
    )
    err = child.stderr.decode()
    printed: dict[str, Any] = json.loads(child.stdout) if child.stdout.strip() else {}
    return child.returncode, err, printed


def _exit_code(name: str) -> int:
    """128 and the signal's number; a ``KeyboardInterrupt`` raised is SIGINT's."""
    return 128 + int(signal.SIGINT if name == "KeyboardInterrupt" else getattr(signal, name))


@pytest.mark.parametrize("point", ["write", "records", "final-check"])
@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP", "KeyboardInterrupt"])
def test_a_signal_before_the_commit_takes_the_write_back(
    world: World, name: str, point: str
) -> None:
    """A7: SIGTERM and SIGHUP are handled as Ctrl-C from just before the write: right after
    the write, after the records and after the final check, the take-back cuts what got in
    and nothing is recorded, as for a `KeyboardInterrupt` raised there. The exit code is
    128 and the signal's number, the handlers are put back, and the same file run again
    takes every rule. (Once the body is done, with COMMIT next, a signal is held:
    `test_a_signal_once_the_body_is_done_changes_nothing_where_the_commit_returns`.)"""
    world.old_store()
    world.save(_marked(world.mine(), **THREE))
    store = world.store.read_bytes()

    code, err, printed = _signalled(world, [(point, name)])

    assert (code, err) == (_exit_code(name), INTERRUPTED), err
    assert printed == {"sent": [[point, name]], "restored": True}
    assert world.rules.read_bytes() == RULES
    assert world.store.read_bytes() == store
    assert world.records() == ([], [])
    world.accepted()
    assert len(_added(world)) == 3


@pytest.mark.parametrize("then", ["take-back", "cut"])
@pytest.mark.parametrize(("first", "second"), [("SIGHUP", "SIGTERM"), ("SIGINT", "SIGINT")])
def test_a_second_signal_does_not_stop_the_take_back(
    world: World, first: str, second: str, then: str
) -> None:
    """A7: once the take-back has begun, a second signal, inside it before its last read or
    between its cut and the rollback, is dropped: the file, the records, the exit code and
    the message are those of the first."""
    world.old_store()
    world.save(_marked(world.mine(), **THREE))
    store = world.store.read_bytes()

    code, err, printed = _signalled(world, [("write", first), (then, second)])

    assert (code, err) == (_exit_code(first), INTERRUPTED), err
    assert printed == {"sent": [["write", first], [then, second]], "restored": True}
    assert world.rules.read_bytes() == RULES
    assert world.store.read_bytes() == store
    assert world.records() == ([], [])


def test_a_signal_in_the_take_back_of_a_short_write_does_not_change_its_reason(
    world: World,
) -> None:
    """A7: the write gets half the block in and raises ENOSPC; a SIGTERM inside the
    take-back is dropped, so the call exits 2 with the reason of the short write."""
    world.old_store()
    world.save(_marked(world.mine(), **THREE))
    store = world.store.read_bytes()

    code, err, printed = _signalled(world, [("take-back", "SIGTERM")], short=True, enospc=True)

    assert (code, err) == (2, UNREADABLE), err
    assert printed == {"sent": [["take-back", "SIGTERM"]], "restored": True}
    assert world.rules.read_bytes() == RULES
    assert world.store.read_bytes() == store
    assert world.records() == ([], [])


@pytest.mark.parametrize("point", ["before-commit", "commit"])
@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_a_signal_once_the_body_is_done_changes_nothing_where_the_commit_returns(
    world: World, name: str, point: str
) -> None:
    """A7: a signal handled after COMMIT returned, before the handlers are put back, starts
    no take-back: the rules stay, every record is committed, and the call exits 0 with
    nothing on standard error. So does one handled once the transaction's body is done,
    with COMMIT next: it is held, never raised, and COMMIT then returns. Run again, the
    file is refused as accepted."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)

    code, err, printed = _signalled(world, [(point, name)])

    assert (code, err) == (0, ""), err
    assert printed == {"sent": [[point, name]], "restored": True}
    meant = [_rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")]
    assert [table["id"] for table in _added(world)] == meant
    assert world.recorded() == meant  # the store opened again
    world.refused(5, _line(_find(text, CREDITOR)[0], ALREADY))


def test_a_signal_in_the_handling_of_a_failed_commit_does_not_skip_its_take_back(
    world: World,
) -> None:
    """A7(iii) and the signals (iteration 5's security review): COMMIT fails as that of a
    store another process reads does, leaving the transaction open, and a SIGTERM lands
    before each line the call runs after that while its handlers are in place, put there
    by a trace function. However it lands, the take-back is done: the file is as read and
    nothing is recorded. A signal that came before the take-back began then ends the call
    as `interrupted` (143); after, it is dropped, and the failure's reason stands. The
    first line run after the failure, where the review's signal skipped the take-back and
    left the block in the file, is one of the former."""
    world.old_store()
    world.save(_marked(world.mine(), **THREE))
    store = world.store.read_bytes()

    code, err, printed = _signalled(world, [], busy=True, trace=0)
    assert (code, err) == (2, STAGING), err  # no signal: the failure taken back
    lines = printed["traced"]
    assert lines, printed  # the call ran lines after the failure, its handlers in place
    assert world.rules.read_bytes() == RULES

    told = []
    for at in range(1, len(lines) + 1):
        sent = [("after-the-failed-commit", "SIGTERM")]
        code, err, printed = _signalled(world, sent, busy=True, trace=at)
        assert printed["sent"] == [list(each) for each in sent], (at, lines, err)
        assert printed["restored"] is True, at
        assert world.rules.read_bytes() == RULES, (at, lines)  # taken back
        assert world.store.read_bytes() == store, at
        assert world.records() == ([], []), at
        told.append((code, err))

    held = list(itertools.takewhile(lambda each: each == (143, INTERRUPTED), told))
    assert held, told
    assert told == held + [(2, STAGING)] * (len(told) - len(held)), (told, lines)
    world.accepted()  # the store free again: the same file takes every rule
    assert len(_added(world)) == 3


# --- A8: a kill, and running again --------------------------------------------------------

_KILLED_AFTER_THE_APPEND = """
import os, sys
from autobook import cli

inode = os.stat(sys.argv[1]).st_ino
real = os.write

def write(descriptor, data):
    written = real(descriptor, data)
    if os.fstat(descriptor).st_ino == inode:
        os._exit(77)
    return written

os.write = write
sys.exit(cli.main(sys.argv[2:]))
"""


def _killed(world: World, count: int = 1) -> None:
    """``rules accept``, killed between its append and its commit."""
    argv = ["rules", "accept", "--from", str(world.saved), "--coa", str(world.coa)]
    child = subprocess.run(  # noqa: S603 - the interpreter running this test
        [
            sys.executable,
            "-c",
            _KILLED_AFTER_THE_APPEND,
            str(world.rules),
            *argv,
            "--rules",
            str(world.rules),
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert child.returncode == 77, child.stderr.decode()
    assert len(_added(world)) == count
    assert world.recorded() == []


_MEANT = {
    "POWER": (CREDITOR, None, POWER, True, (3, 3)),
    "ZETA": (None, "^ZETA\\ MARKT(?!\\w)", FOOD, False, (5, 4)),
}


@pytest.mark.parametrize("word", ["POWER", "ZETA"], ids=["tier-1", "tier-4"])
@pytest.mark.parametrize("store", ["no-store", "version-2"])
def test_the_same_file_run_again_records_a_rule_a_kill_left(
    world: World, store: str, word: str
) -> None:
    if store == "version-2":
        world.old_store()
    text = _marked(world.mine(), **{word: "a"})
    world.save(text)
    _killed(world)
    # The user adds a rule of their own after it.
    mine = b"\n[[rule]]\nid = 'later'\nmatch = { pattern = '^L' }\ntarget = 'Expenses:Fun'\n"
    content = world.rules.read_bytes() + mine
    world.write_rules(content)
    # With no record the rule is stale, so it is offered again only flagged (#243).
    assert _find(world.mine(), _word(word))[1]["stale"] == "stale:0:0"

    world.accepted()

    assert world.rules.read_bytes() == content
    assert world.recorded() == [_rule_id(text, word)]
    assert world.version() == staging.SCHEMA_VERSION
    rule = _load(world.rules)[_rule_id(text, word)]
    creditor, pattern, target, auto, held_out = _MEANT[word]
    assert (rule.id, rule.source, rule.sign) == (
        _rule_id(text, word),
        ("Assets", "Checking"),
        "out",
    )
    rule_pattern = importlib.import_module("autobook.pipeline.rule_pattern")
    assert rule.creditor_id == creditor
    expected = None if pattern is None else rule_pattern.compile_pattern("p", pattern)
    assert rule.pattern == expected
    assert (rule.target, rule.auto, rule.created_by) == (
        tuple(target.split(":")),
        auto,
        "mined",
    )
    assert (rule.mined_cutoff, (rule.held_out.coverage, rule.held_out.correct)) == (
        datetime.date(2025, 1, 1),
        held_out,
    )


def test_a_rule_taken_out_after_a_kill_is_appended_again_and_all_recorded(
    world: World,
) -> None:
    """Partial presence: of three rules a kill left, the user deleted one."""
    world.old_store()
    text = _marked(world.mine(), **THREE)
    world.save(text)
    _killed(world, 3)
    whole = world.rules.read_bytes()
    kappa = _rule_id(text, "KAPPA")
    start = whole.index(b'\n[[rule]]\nid = "' + kappa.encode())
    end = whole.index(b"\n[[rule]]", start + 1)
    edited = whole[:start] + whole[end:]
    world.write_rules(edited)
    assert kappa not in _load(world.rules)

    world.accepted()

    after = world.rules.read_bytes()
    assert after == edited + whole[start:end]
    assert set(world.recorded()) == {_rule_id(text, w) for w in ("POWER", "KAPPA", "ZETA")}
    _recorded_rules_are_in_the_file(world)


@pytest.mark.parametrize("by_rename", [False, True], ids=["in-place", "rename"])
def test_a_rule_removed_before_the_repair_is_recorded_is_not_recorded(
    world: World, monkeypatch: pytest.MonkeyPatch, by_rename: bool
) -> None:
    """With the rule already in the file nothing is appended, and it is still looked for
    once more under the staging lock."""
    world.old_store()
    world.save(_marked(world.mine(), POWER="a"))
    _killed(world)
    left = world.rules.read_bytes()
    real = staging.open_as_is

    def removed_first(*args: Any, **kwargs: Any) -> Any:
        (world.save_by_rename if by_rename else world.write_rules)(RULES)
        return real(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(staging, "open_as_is", removed_first)
        store = world.store.read_bytes()
        assert world.accept() == (2, CHANGED)
    assert (world.rules.read_bytes(), world.store.read_bytes()) == (RULES, store)

    world.write_rules(left)
    world.accepted()
    assert world.rules.read_bytes() == left
    assert len(world.recorded()) == 1


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("auto = true", "auto = false"),
        ('target = "Expenses:Power"', 'target = "Expenses:Fun"'),
        ('source = "Assets:Checking"', 'source = "Assets:Other"'),
        ('sign = "out"', 'sign = "in"'),
        (f'creditor_id = "{CREDITOR}"', 'pattern = "^STROM"'),
        ("auto = true", "auto = true\npriority = 1"),
        ('created-by = "mined"', 'created-by = "user"'),
        ("mined_cutoff = 2025-01-01", "mined_cutoff = 2024-01-01"),
        ("coverage = 3, correct = 3", "coverage = 4, correct = 3"),
        ("held_out = { coverage = 3, correct = 3 }\n", ""),
    ],
)
def test_a_rule_that_differs_in_any_field_is_not_taken_for_it(
    world: World, old: str, new: str
) -> None:
    text = _marked(world.mine(), POWER="a")
    world.save(text)
    world.accepted()
    appended = world.rules.read_bytes()
    world.store.unlink()  # the record a kill would not have made
    assert old.encode() in appended
    world.write_rules(appended.replace(old.encode(), new.encode()))

    world.refused(5, _line(_find(text, CREDITOR)[0], DIFFERS))

    world.write_rules(appended)
    world.accepted()
    assert world.rules.read_bytes() == appended


def test_a_file_run_again_after_it_was_accepted_is_refused(world: World) -> None:
    text = _marked(world.mine(), **THREE)
    world.save(text)
    world.accepted()
    refusal = _line(_find(text, CREDITOR)[0], ALREADY)

    world.refused(5, refusal)
    # Nor after the user took the rules out: a saved offer is not replayed.
    world.write_rules(RULES)
    world.refused(5, refusal)


@pytest.mark.parametrize(
    ("word", "old", "new"),
    [
        ("POWER", "auto = true", "auto = false"),
        ("POWER", 'target = "Expenses:Power"', 'target = "Expenses:Fun"'),
        ("ZETA", "auto = false", "auto = true"),
    ],
)
def test_a_rule_edited_after_it_was_accepted_is_refused_as_accepted(
    world: World, word: str, old: str, new: str
) -> None:
    """A8: the user edits an accepted rule, then runs the same file again. The record is
    looked at before the rule is compared, so the reason is that it is accepted, not that
    the file holds another rule with its ID."""
    text = _marked(world.mine(), **THREE)
    world.save(text)
    world.accepted()
    rule_id = _rule_id(text, word)
    accepted = _load(world.rules)[rule_id]
    content = world.rules.read_bytes()
    start = content.index(f'id = "{rule_id}"'.encode())
    assert content.find(old.encode(), start) > start
    edited = content[:start] + content[start:].replace(old.encode(), new.encode(), 1)
    world.write_rules(edited)
    assert _load(world.rules)[rule_id] != accepted  # another rule with its ID now

    world.refused(5, _line(_find(text, CREDITOR)[0], ALREADY))

    assert world.rules.read_bytes() == edited
    assert world.recorded() == [_rule_id(text, w) for w in ("POWER", "KAPPA", "ZETA")]


def test_an_accepted_line_after_two_new_ones_refuses_the_file(world: World) -> None:
    text = world.mine()
    world.save(_marked(text, ZETA="a"))
    world.accepted()
    world.save(_marked(text, **THREE))

    world.refused(5, _line(_find(text, "ZETA")[0], ALREADY))
    assert world.recorded() == [_rule_id(text, "ZETA")]


@pytest.mark.parametrize("store", ["no-store", "version-2"])
@pytest.mark.parametrize("second", ["accepts-the-same-file", "rejects-another-line"])
@pytest.mark.parametrize("left", [False, True], ids=["new-rules", "rules-a-kill-left"])
def test_each_line_is_decided_from_the_records_read_under_the_lock(
    world: World, monkeypatch: pytest.MonkeyPatch, store: str, second: str, left: bool
) -> None:
    """A8: run 1 has read the rules file and the store, and is paused before it takes the
    lock. Run 2 accepts the same candidate file meanwhile: run 1 then finds the records
    under the lock and refuses the file as accepted, appending and recording nothing, also
    where the rules were in the file without a record (a kill left them) and it would only
    have recorded them. A run 2 that records only the rejection of another line lets run 1
    through."""
    if store == "version-2":
        world.old_store()
    text = world.mine()
    good = _marked(text, POWER="a", KAPPA="a", ZETA="a")
    world.save(good)
    meant = [_rule_id(text, word) for word in ("POWER", "KAPPA", "ZETA")]
    if left:
        _killed(world, 3)
    content = world.rules.read_bytes()
    other = good if second == "accepts-the-same-file" else _marked(text, OMEGA="x")
    other_path = world.save(other, "second.candidates")
    real = staging.open_as_is
    opened: list[None] = []
    runs: list[tuple[int, str]] = []

    def paused(*args: Any, **kwargs: Any) -> Any:
        opened.append(None)
        if len(opened) == 1:  # run 1, after its reads and before BEGIN: run 2 goes first
            runs.append(world.accept(saved=other_path))
        return real(*args, **kwargs)

    with monkeypatch.context() as patched:
        writes = _writes_to_the_rules_file(patched, world)
        patched.setattr(staging, "open_as_is", paused)
        code, message = world.accept()

    assert runs == [(0, "")]
    if second == "accepts-the-same-file":
        assert (code, message) == (5, _line(_find(text, CREDITOR)[0], ALREADY))
        assert len(writes) == (0 if left else 1)  # run 2's alone
        assert list(_load(world.rules)) == [PRIVATE_RULE, *meant]  # each rule once
        assert world.recorded() == meant  # one record per rule
        if left:
            assert world.rules.read_bytes() == content
    else:
        assert (code, message) == (0, "")
        assert list(_load(world.rules)) == [PRIVATE_RULE, *meant]
        assert world.recorded() == meant
        assert world.records()[1] == [(_find(text, "OMEGA")[1]["id"], 2, 2)]


# --- A9: staging of the earlier version, and first use ------------------------------------


@pytest.mark.parametrize("store", ["no-store", "empty", "version-1", "version-2"])
def test_check_and_a_refusal_leave_the_store_as_it_is(world: World, store: str) -> None:
    if store == "empty":
        world.store.parent.mkdir(parents=True, mode=0o700)
        world.store.touch(mode=0o600)
    elif store != "no-store":
        world.old_store(int(store[-1]))
    good = _marked(world.mine(), **THREE)
    before = world.snapshot()

    world.save(good)
    world.accepted("--check")
    assert world.snapshot() == before
    number = _find(good, "ZETA")[0]
    world.save(_edited(good, number, status="y"))
    world.refused(5, _line(number, "unknown status"))
    assert world.snapshot() == before

    world.save(good)
    world.accepted()
    assert world.version() == staging.SCHEMA_VERSION
    assert (len(world.records()[0]), len(world.records()[1])) == (3, 1)
    assert stat.S_IMODE(world.store.stat().st_mode) == 0o600
    assert stat.S_IMODE(world.store.parent.stat().st_mode) == 0o700
    if store.startswith("version"):
        assert world.query("SELECT checksum FROM statements") == [("c0ffee",)]


@pytest.mark.parametrize("fault", ["not-private", "unknown-version"])
def test_a_store_that_cannot_be_taken_is_refused_by_check_and_run(
    world: World, fault: str
) -> None:
    world.old_store()
    world.save(_marked(world.mine(), **THREE))
    if fault == "not-private":
        world.store.chmod(0o640)
        message = (
            "error: the staging store's file is not private to its owner (mode 0700 for"
            " the directory, 0600 for the file)\n"
        )
    else:
        world.query("PRAGMA user_version = 9")
        message = "error: the staging store has schema version 9; Autobook uses 7\n"

    world.refused(2, message)


@pytest.mark.parametrize("marks", [{"KAPPA": "x"}, {}], ids=["a-rejection", "undecided"])
def test_a_file_that_accepts_nothing_leaves_the_rules_file(
    world: World, marks: dict[str, str]
) -> None:
    world.old_store()
    world.save(_marked(world.mine(), **marks))
    store = world.store.read_bytes()

    world.accepted()

    assert world.rules.read_bytes() == RULES
    if marks:
        assert world.version() == staging.SCHEMA_VERSION
    else:
        assert world.store.read_bytes() == store


def test_trial_mine_reads_an_earlier_store_and_writes_nothing_to_it(world: World) -> None:
    world.old_store()
    before = world.store.read_bytes()

    text = world.mine()

    assert _offered(text) == {CREDITOR, "KAPPA", "OMEGA", "ZETA"}
    assert world.store.read_bytes() == before
    assert world.version() == 2


def _mine_refused(world: World) -> tuple[int, str, bool]:
    """``trial mine``: its exit code, its standard error, and whether it wrote ``--out``."""
    out = world.root / "refused.txt"
    argv = ["trial", "mine", "--corpus", str(world.corpus), "--coa", str(world.coa)]
    argv += ["--out", str(out), "--max-distance", "0.5", "--min-margin", "0.5"]
    argv += ["--normaliser-dir", str(world.normaliser), "--rules", str(world.rules)]
    argv += ["--min-precision", "0.9", "--min-held-out", "3"]
    code = cli.main(argv)
    return code, world.capfd.readouterr().err, out.exists()


@pytest.mark.parametrize("fault", ["not-private", "version-9", "sqlite-error"])
def test_trial_mine_refuses_a_store_it_cannot_read(
    world: World, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Rejected candidates are never offered again for want of a readable store. Each
    store is made here, with `sqlite3`, so that where `trial mine` never opens staging it
    runs, writes `--out` and exits 0, and the test fails on that."""
    world.old_store()
    if fault == "not-private":
        world.store.chmod(0o640)
        message = (
            "error: the staging store's file is not private to its owner (mode 0700 for"
            " the directory, 0600 for the file)\n"
        )
    elif fault == "version-9":
        world.query("PRAGMA user_version = 9")
        message = "error: the staging store has schema version 9; Autobook uses 7\n"
    else:

        def failing(store: staging.Store) -> Any:
            raise sqlite3.OperationalError("disk I/O error")

        # `raising=False`: on a store module without the read, `trial mine` runs on.
        monkeypatch.setattr(staging.Store, "rule_rejections", failing, raising=False)
        message = "error: the staging store failed; nothing was written\n"
    before = world.store.read_bytes()

    assert _mine_refused(world) == (2, message, False)
    assert world.store.read_bytes() == before


def test_an_accept_makes_a_missing_store_privately_and_nothing_else_does(
    world: World,
) -> None:
    text = world.mine()
    world.save(_marked(text, **THREE))
    world.accepted("--check")
    assert not world.store.parent.exists()
    world.save(_edited(_marked(text, **THREE), _find(text, "ZETA")[0], target=CLOSED))
    world.refused(5, _line(_find(text, "ZETA")[0], "the target is not an open account"))
    assert not world.store.parent.exists()

    world.save(_marked(text, **THREE))
    world.accepted()

    assert stat.S_IMODE(world.store.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(world.store.stat().st_mode) == 0o600
    assert world.version() == staging.SCHEMA_VERSION
    assert len(world.recorded()) == 3


@pytest.mark.parametrize("check", [False, True], ids=["decide", "decide --check"])
def test_decide_takes_a_version_2_store_as_it_is(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    check: bool,
) -> None:
    root = tmp_path / "decide"
    root.mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(root))
    world = test_decide.World(root, capsys)
    proposal = world.stage(proposed_account=test_decide.FOOD)
    text = world.review()
    for table in ("rule_acceptances", "rule_rejections", "rule_corrections"):
        world.sql(f"DROP TABLE IF EXISTS {table}")
    world.sql("PRAGMA user_version = 2")
    before = world.digest()

    saved = test_decide._edit(text, test_decide._id(text, proposal), status="a")
    code, err = world.decide(saved, *(["--check"] if check else []))

    assert code == 0, err
    assert world.sql("PRAGMA user_version") == [{"user_version": 2}]
    assert world.row(proposal)["status"] == ("pending" if check else "approved")
    assert (world.digest() == before) is check


def test_review_file_upgrades_a_version_2_store(world: World) -> None:
    world.old_store()

    assert cli.main(["review-file"]) == 1  # nothing to review
    world.capfd.readouterr()

    assert world.version() == staging.SCHEMA_VERSION
    assert world.query("SELECT checksum FROM statements") == [("c0ffee",)]


def test_propose_upgrades_a_version_2_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "propose"
    root.mkdir()
    test_admission._environment(root, monkeypatch)
    world = test_admission.World(root, monkeypatch, capsys)
    staging.open_store().close()
    with contextlib.closing(sqlite3.connect(world.store)) as db:
        db.executescript(
            "DROP TABLE IF EXISTS rule_acceptances; DROP TABLE IF EXISTS rule_rejections;"
            " DROP TABLE IF EXISTS rule_corrections; DROP TABLE IF EXISTS owned_file;"
            " ALTER TABLE proposals DROP COLUMN fx_gate;"
            " ALTER TABLE proposals DROP COLUMN match_held;"
            " PRAGMA user_version = 2;"
        )

    world.admit(test_admission.JAN)

    assert world.query("PRAGMA user_version") == [{"user_version": staging.SCHEMA_VERSION}]
