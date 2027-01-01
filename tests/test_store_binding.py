"""One staging store serves one owned file (#177; proposal 0005 section 11.1).

The store is one per user, whatever ledger a configuration names. Each ledger here is a
directory of its own, with ``tests/test_admission.py``'s ledger and configuration, and all
of them share one ``XDG_DATA_HOME``. The commands are called as
``autobook.cli.main([...])``, and the store is read back with the standard library's
``sqlite3``. Everything is invented. Nothing of Autobook is imported at module scope.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests import test_admission as base
from tests import test_decide

World = base.World
# Assigned, not imported by name: pytest finds the fixtures in this module's namespace.
descriptor_1_restored = base.descriptor_1_restored

REFUSAL = "the staging store belongs to another owned file"

Ledger = Callable[[str], World]


@pytest.fixture
def ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Ledger:
    """A ledger and configuration in a directory of their own; the store is shared."""
    base._environment(tmp_path, monkeypatch)

    def make(name: str) -> World:
        root = tmp_path / name
        root.mkdir()
        made = World(root, monkeypatch, capsys)
        made.store = tmp_path / "autobook" / "staging.sqlite3"
        return made

    return make


def owned(world: World, value: str) -> None:
    """Point the configuration's ``[ledger] owned`` at ``value``."""
    world.write_config(head=f'main = "ledger.beancount"\nowned = "{value}"\n')


def rows(world: World) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every table of the store."""
    names = world.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {
        row["name"]: sorted(
            (tuple(r.values()) for r in world.query(f"SELECT * FROM {row['name']}")),  # noqa: S608
            key=repr,
        )
        for row in names
    }


def version(world: World) -> int:
    [row] = world.query("PRAGMA user_version")
    return int(row["user_version"])


def older(world: World, to: int) -> None:
    """The store as version ``to`` (2 to 4) left it: unbound, its rows kept."""
    statements = [
        "DROP TABLE IF EXISTS owned_file",
        "ALTER TABLE proposals DROP COLUMN fx_gate",
        "ALTER TABLE proposals DROP COLUMN match_held",
    ]
    if to == 3:
        statements += [
            "DROP TABLE rule_corrections",
            "ALTER TABLE rule_acceptances DROP COLUMN corrections_baseline",
            "ALTER TABLE rule_acceptances DROP COLUMN suspended",
        ]
    elif to == 2:
        statements += [
            "DROP TABLE rule_corrections",
            "DROP TABLE rule_acceptances",
            "DROP TABLE rule_rejections",
        ]
    with contextlib.closing(sqlite3.connect(world.store)) as db:
        for statement in statements:
            db.execute(statement)
        db.execute(f"PRAGMA user_version = {to}")
        db.commit()


def refused(world: World, data: bytes, **kwargs: Any) -> str:
    """``propose`` of ``data`` is refused for its owned file: exit 2, no result on
    standard output, every row of the store as it was. What it said."""
    before = rows(world)
    result = world.propose(world.put(data), **kwargs)
    assert (result.code, result.out) == (2, ""), result.err
    assert REFUSAL in result.err
    assert rows(world) == before
    return result.err


# --- propose --------------------------------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("data", [base.JAN, base.FEB], ids=["same-file", "another-file"])
def test_propose_refuses_a_store_of_another_owned_file(
    ledger: Ledger, data: bytes, as_json: bool
) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)

    refused(b, data, as_json=as_json)

    # The store still serves its own ledger.
    assert a.admit(base.FEB).out == "file 1: admitted\n"


def test_the_refusal_names_both_ways_out_and_no_path(ledger: Ledger, tmp_path: Path) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)

    err = refused(b, base.JAN)

    # Another ledger: a data directory of its own.
    assert "XDG_DATA_HOME" in err
    assert "absolute path" in err
    assert "relative value is ignored" in err
    # A moved owned file: back to its old path, not to a new store.
    assert "moved or renamed, put it back at its old path" in err
    assert "pending rows and decisions" in err
    assert str(tmp_path) not in err
    assert "autobook.beancount" not in err


def test_a_data_directory_of_its_own_serves_each_ledger(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("a", "b"):
        world = ledger(name)
        data_home = tmp_path / f"data-{name}"
        monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
        world.store = data_home / "autobook" / "staging.sqlite3"

        assert world.admit(base.JAN).out == "file 1: admitted\n"


# --- one owned file, spelled differently ----------------------------------------------


def _absolute(a: World, tmp_path: Path) -> str:
    return str(a.root / "autobook.beancount")


def _dot_dot(a: World, tmp_path: Path) -> str:
    (a.root / "sub").mkdir()
    return "sub/../autobook.beancount"


def _linked_directory(a: World, tmp_path: Path) -> str:
    (tmp_path / "alias").symlink_to(a.root)
    return str(tmp_path / "alias" / "autobook.beancount")


def _dot_dot_after_a_link(a: World, tmp_path: Path) -> str:
    """``..`` goes up from where the link points, not from where the link is."""
    (a.root / "sub").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "deep").symlink_to(a.root / "sub")
    return str(tmp_path / "elsewhere" / "deep" / ".." / "autobook.beancount")


@pytest.mark.parametrize("exists", [False, True], ids=["no-file", "file"])
@pytest.mark.parametrize(
    "spelling", [_absolute, _dot_dot, _linked_directory, _dot_dot_after_a_link]
)
def test_one_owned_file_spelled_differently_is_no_mismatch(
    ledger: Ledger,
    tmp_path: Path,
    spelling: Callable[[World, Path], str],
    exists: bool,
) -> None:
    a, b = ledger("a"), ledger("b")
    if exists:
        (a.root / "autobook.beancount").write_text("", encoding="utf-8")
    a.admit(base.JAN)  # bound as the relative "autobook.beancount"

    owned(a, spelling(a, tmp_path))
    a.admit(base.FEB)

    refused(b, base.JAN)


def test_another_main_with_the_same_owned_file_is_no_mismatch(ledger: Ledger) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)
    owned(b, str(a.root / "autobook.beancount"))  # b's own main, a's owned file

    assert b.admit(base.FEB).out == "file 1: admitted\n"


def test_an_owned_directory_that_is_not_utf8_binds_and_compares(ledger: Ledger) -> None:
    a, b = ledger("a"), ledger("b")
    directory = a.root / os.fsdecode(b"dir-\xff")
    directory.mkdir()
    (a.root / "link").symlink_to(directory)
    (a.root / "second-link").symlink_to(directory)
    owned(a, "link/autobook.beancount")

    a.admit(base.JAN)
    owned(a, "second-link/autobook.beancount")
    a.admit(base.FEB)

    refused(b, base.JAN)


def test_an_owned_path_with_a_nul_is_a_configuration_error(ledger: Ledger) -> None:
    a = ledger("a")
    owned(a, r"sub\u0000/autobook.beancount")  # TOML's escape for NUL

    result = a.propose(a.put(base.JAN))

    assert (result.code, result.out) == (2, ""), result.err
    assert "[ledger] needs owned as a path" in result.err


def ascii_process(*argv: str) -> base.Result:
    """The command in a process of its own whose file-system encoding is ASCII: Python
    fixes that encoding as it starts."""
    ascii_only = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    child = subprocess.run(  # noqa: S603 - the interpreter running this test
        [sys.executable, "-c", base.CONSOLE_SCRIPT, str(base.PYPROJECT), *argv],
        env={**os.environ, **ascii_only},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=120,
    )
    return base.Result(child.returncode, child.stdout.decode(), child.stderr.decode())


def refused_as_unencodable(result: base.Result, world: World) -> None:
    assert (result.code, result.out) == (2, ""), result.err
    assert "cannot be written in the file system's encoding" in result.err
    assert "nothing was recorded" in result.err
    assert "Traceback" not in result.err
    assert str(world.root) not in result.err
    assert "autobook.beancount" not in result.err


@pytest.mark.parametrize("name", ["Łedger/autobook.beancount", "Łautobook.beancount"])
def test_propose_refuses_an_owned_path_the_file_system_encoding_cannot_write(
    ledger: Ledger, name: str
) -> None:
    a, b = ledger("a"), ledger("b")
    owned(a, name)

    result = ascii_process("propose", "--config", str(a.config), a.put(base.JAN))

    refused_as_unencodable(result, a)
    # The store is unbound still, and the same path binds where it can be written.
    a.admit(base.JAN)
    refused(b, base.JAN)


# --- the first propose binds ----------------------------------------------------------


def test_a_version_4_store_keeps_its_rows_and_is_bound_by_the_first_propose(
    ledger: Ledger,
) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)
    older(a, 4)
    before = rows(a)

    a.admit(base.FEB)

    assert version(a) == 7
    after = rows(a)
    for table, held in before.items():
        # Version 6 adds columns at the end: the ones the row had are compared.
        kept = {row[: len(held[0])] for row in after[table]} if held else set()
        assert set(held) <= kept, table
    refused(b, base.JAN)


def test_a_call_that_skips_every_file_binds(ledger: Ledger) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)
    older(a, 4)

    assert a.admit(base.JAN).out == "file 1: skipped\n"

    refused(b, base.FEB)


def test_a_call_that_rejects_every_file_binds(ledger: Ledger) -> None:
    a, b = ledger("a"), ledger("b")

    result = a.propose(a.put(b"not an OFX file"))

    assert result.code == 7, result.err
    refused(b, base.JAN)


def test_a_call_whose_ledger_does_not_load_leaves_the_store_unbound(ledger: Ledger) -> None:
    a, b = ledger("a"), ledger("b")
    (a.root / "ledger.beancount").write_text("not a directive\n", encoding="utf-8")

    result = a.propose(a.put(base.JAN))

    assert result.code == 2, result.err
    b.admit(base.JAN)


def test_a_call_the_version_gate_refuses_leaves_the_store_unbound(ledger: Ledger) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)
    older(a, 4)
    # The first source, Assets:Checking, is periodless now; its statement says it was not.
    ids = 'ids = "synthesised"\n'
    changed = base.SOURCES.replace(ids, f"{ids}periodless = true\n", 1)
    a.config.write_text(
        f'[ledger]\nmain = "ledger.beancount"\nowned = "autobook.beancount"\n{changed}',
        encoding="utf-8",
    )

    result = a.propose(a.put(base.FEB))

    assert result.code == 3, result.err
    b.admit(base.FEB)


# --- review-file ----------------------------------------------------------------------


def test_review_file_refuses_a_store_of_another_owned_file(ledger: Ledger) -> None:
    """Else it would list one ledger's rows beside another ledger's entries."""
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)  # binds the store
    before = a.store.read_bytes()
    cli = importlib.import_module("autobook.cli")
    a.capsys.readouterr()

    code = cli.main(["review-file", "--config", str(b.config)])

    captured = a.capsys.readouterr()
    assert (code, captured.out) == (2, ""), captured.err
    assert REFUSAL in captured.err
    assert "nothing was recorded" in captured.err
    assert a.store.read_bytes() == before


# --- decide ---------------------------------------------------------------------------


def saved_review(world: World) -> tuple[str, str]:
    """A saved review of the store that approves its first row: that row's proposal ID
    and the file."""
    cli = importlib.import_module("autobook.cli")
    world.capsys.readouterr()
    assert cli.main(["review-file", "--config", str(world.config)]) == 0
    text = world.capsys.readouterr().out
    first = world.query("SELECT proposal_id FROM proposals ORDER BY post_date")[0]
    proposal: str = first["proposal_id"]
    line = test_decide._id(text, proposal)
    return proposal, test_decide._edit(text, line, status="a", account="Expenses:Food")


def save(world: World, saved: str) -> str:
    """The file, as a driver hands it back; its path."""
    path = world.root / "saved.review"
    path.write_text(saved, encoding="utf-8")
    path.chmod(0o600)
    return str(path)


def decide(world: World, config: Path, saved: str, *options: str) -> base.Result:
    cli = importlib.import_module("autobook.cli")
    path = save(world, saved)
    world.capsys.readouterr()
    code = cli.main(["decide", "--from", path, "--config", str(config), *options])
    captured = world.capsys.readouterr()
    return base.Result(code, captured.out, captured.err)


def status(world: World, proposal: str) -> str:
    [row] = world.query("SELECT status FROM proposals WHERE proposal_id = ?", proposal)
    return str(row["status"])


@pytest.mark.parametrize("check", [False, True], ids=["decide", "decide --check"])
def test_decide_refuses_a_store_of_another_owned_file(ledger: Ledger, check: bool) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)  # binds the store
    proposal, saved = saved_review(a)
    before = a.store.read_bytes()
    flags = ["--check"] if check else []

    result = decide(a, b.config, saved, *flags)

    assert (result.code, result.out) == (2, ""), result.err
    assert REFUSAL in result.err
    assert "nothing was recorded" in result.err
    assert a.store.read_bytes() == before

    result = decide(a, a.config, saved, *flags)
    assert result.code == 0, result.err
    assert status(a, proposal) == ("pending" if check else "approved")


@pytest.mark.parametrize("check", [False, True], ids=["decide", "decide --check"])
def test_decide_refuses_an_owned_path_the_file_system_encoding_cannot_write(
    ledger: Ledger, check: bool
) -> None:
    a = ledger("a")
    a.admit(base.JAN)  # binds the store
    _, saved = saved_review(a)
    path = save(a, saved)
    owned(a, "Łedger/autobook.beancount")
    before = a.store.read_bytes()

    result = ascii_process(
        "decide", "--from", path, "--config", str(a.config), *(["--check"] if check else [])
    )

    refused_as_unencodable(result, a)
    assert a.store.read_bytes() == before


@pytest.mark.parametrize("to", [2, 3, 4])
def test_decide_on_an_older_store_neither_binds_nor_upgrades_it(
    ledger: Ledger, to: int
) -> None:
    a, b = ledger("a"), ledger("b")
    a.admit(base.JAN)
    proposal, saved = saved_review(a)
    older(a, to)

    result = decide(a, b.config, saved)

    assert result.code == 0, result.err
    assert status(a, proposal) == "approved"
    assert version(a) == to
    assert a.query("SELECT name FROM sqlite_master WHERE name = 'owned_file'") == []


def test_decide_on_a_new_unbound_store_does_not_bind_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base._environment(tmp_path, monkeypatch)
    staged = test_decide.World(tmp_path, capsys)  # its rows are written directly
    proposal = staged.stage(proposed_account=test_decide.FOOD)
    text = staged.review()
    saved = test_decide._edit(text, test_decide._id(text, proposal), status="a")
    other = tmp_path / "other.toml"
    config = staged.config.read_text(encoding="utf-8")
    other.write_text(config.replace('owned = "autobook', 'owned = "other'), encoding="utf-8")

    code, err = staged.decide(saved)
    assert code == 0, err
    staged.config, first = other, staged.config
    code, err = staged.decide(saved, "--check")
    assert code == 0, err

    # Still unbound: the first `propose` decides, whatever `decide` was called with.
    cli = importlib.import_module("autobook.cli")
    statement = tmp_path / "jan.ofx"
    statement.write_bytes(base.JAN)
    # What JAN implies the account held before it (proposal 0005 section 5).
    with (tmp_path / "ledger.beancount").open("a", encoding="utf-8") as ledger:
        ledger.write(
            "2020-01-01 open Equity:Synthetic\n"
            '2020-01-02 * "SYNTHETIC OPENING"\n'
            "  Assets:Checking  1000.00 EUR\n  Equity:Synthetic\n"
        )
    assert cli.main(["propose", "--config", str(first), str(statement)]) == 0
    capsys.readouterr()
    assert cli.main(["propose", "--config", str(other), str(statement)]) == 2
    assert REFUSAL in capsys.readouterr().err
