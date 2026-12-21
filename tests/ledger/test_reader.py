"""The reader against synthetic ledgers (build order B0, spikes 1 and 3).

Spike 1: the reader emits the `coa` and `corpus` contracts from a synthetic ledger,
with `beancount` imported only inside the ledger package. Spike 3: an included file
does not inherit the main file's root-name options, and the check that compares the
owned file's header with the main file's. Every ledger here is invented, and is
written to a temporary directory, apart from `tests/fixtures/synthetic/ledger.beancount`.
"""

from __future__ import annotations

import dataclasses
import decimal
import glob
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from beancount import loader
from beancount.parser import parser
from beancount.utils import encryption

from autobook import contracts
from autobook.book import reader

_READ_ENCRYPTED = encryption.read_encrypted_file
_IS_ENCRYPTED = encryption.is_encrypted_file
SYNTHETIC = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic"
SOURCES = (("Aktiva", "Girokonto"), ("Aktiva", "Zweitkonto"))

ROOT_OPTIONS = """\
option "name_assets" "Aktiva"
option "name_liabilities" "Passiva"
option "name_equity" "Eigenkapital"
option "name_income" "Einnahmen"
option "name_expenses" "Ausgaben"
"""

OPENS = """\
2020-01-01 open Aktiva:Girokonto
2020-01-01 open Ausgaben:Lebensmittel
"""

ENTRY = """\
2026-03-02 * "BEISPIELMARKT"
  Aktiva:Girokonto       -10.00 EUR
  Ausgaben:Lebensmittel   10.00 EUR
"""


def write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def corpus_of(tmp_path: Path, body: str) -> list[contracts.CorpusRow]:
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + body)
    return list(reader.read(main, SOURCES).corpus().rows)


# --- spike 1: coa and corpus from a synthetic ledger --------------------------------


def test_the_synthetic_ledger_reads_as_the_fixture_documents() -> None:
    reading = reader.read(SYNTHETIC / "ledger.beancount", SOURCES)
    assert reading.errors == ()
    coa = json.loads((SYNTHETIC / "coa.json").read_text(encoding="utf-8"))
    corpus = json.loads((SYNTHETIC / "corpus.json").read_text(encoding="utf-8"))
    assert contracts.serialise_coa(reading.coa()) == coa
    assert contracts.serialise_corpus(reading.corpus()) == corpus


def test_the_root_category_does_not_depend_on_the_root_name(tmp_path: Path) -> None:
    default = write(tmp_path, "default.beancount", "2020-01-01 open Assets:Bank EUR\n")
    renamed = write(
        tmp_path, "renamed.beancount", ROOT_OPTIONS + "2020-01-01 open Aktiva:Bank EUR\n"
    )
    for main in (default, renamed):
        [account] = reader.read(main, ()).coa().accounts
        assert account.root == "assets"


def test_the_loaded_files_are_listed_with_their_hashes(tmp_path: Path) -> None:
    owned = write(tmp_path, "owned.beancount", ROOT_OPTIONS + ENTRY)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "owned.beancount"\n'
    )
    reading = reader.read(main, SOURCES)
    assert reading.errors == ()
    assert {(f.path, f.sha256) for f in reading.files} == {
        (path, hashlib.sha256(path.read_bytes()).hexdigest()) for path in (main, owned)
    }


def test_an_error_the_contracts_cannot_hold_is_reported_not_raised(tmp_path: Path) -> None:
    # Beancount reports the close before the open and keeps both directives; a coa
    # built from them would break the contract before the error could be shown.
    body = "2019-12-31 close Ausgaben:Lebensmittel\n"
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + body)
    reading = reader.read(main, SOURCES)
    assert reading.errors
    with pytest.raises(reader.LedgerLoadError):
        reading.coa()


def test_a_currency_written_twice_is_listed_once(tmp_path: Path) -> None:
    main = write(tmp_path, "main.beancount", "2020-01-01 open Assets:Bank EUR,USD,EUR\n")
    [account] = reader.read(main, ()).coa().accounts
    assert account.currencies == ("EUR", "USD")


def test_cents_are_exact_whatever_the_decimal_context(tmp_path: Path) -> None:
    # The load itself needs the default context to balance the entry; the rows are
    # then built under a context that would round the amount to four digits.
    body = ENTRY.replace("10.00 EUR", "123456789.45 EUR")
    entries, errors, _ = reader.load(
        write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + body)
    )
    assert errors == []
    with decimal.localcontext(prec=4):
        [row] = reader._corpus_rows(entries, {"Aktiva:Girokonto"}, frozenset())
    assert row.amount_cents == 12345678945


def test_a_symlinked_main_file_finds_includes_beside_the_link(tmp_path: Path) -> None:
    # Relative includes are found from the directory the user named, as Beancount's
    # own loader does, not from where the link points.
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    write(here, "owned.beancount", ROOT_OPTIONS + ENTRY)
    write(there, "owned.beancount", ROOT_OPTIONS + ENTRY.replace("10.00", "99.00"))
    target = write(
        there, "main.beancount", ROOT_OPTIONS + OPENS + 'include "owned.beancount"\n'
    )
    link = here / "main.beancount"
    link.symlink_to(target)
    reading = reader.read(link, SOURCES)
    assert reading.errors == ()
    [row] = reading.corpus().rows
    assert row.amount_cents == 1000


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("secret.gpg", "binary, never read"),
        ("secret.asc", "-----BEGIN PGP MESSAGE-----\nnot really\n-----END PGP MESSAGE-----\n"),
    ],
)
def test_an_encrypted_file_is_refused_before_gpg_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, text: str
) -> None:
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a))
    write(tmp_path, name, text)
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + f'include "{name}"\n')
    with pytest.raises(reader.EncryptedLedgerError, match=name):
        reader.read(main, SOURCES)
    assert started == []
    # The refusal lasts only for the load.
    assert encryption.read_encrypted_file is _READ_ENCRYPTED


def test_an_include_that_is_not_a_regular_file_is_refused(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe.beancount")
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "*.beancount"\n')
    with pytest.raises(reader.RefusedLedgerError, match="not a regular file"):
        reader.read(main, SOURCES)


def test_only_the_main_file_may_extend_the_plugin_import_path(tmp_path: Path) -> None:
    (tmp_path / "shared").mkdir()
    write(tmp_path / "shared", "extra.beancount", 'option "insert_pythonpath" "TRUE"\n')
    include = 'include "shared/extra.beancount"\n'
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + include)
    with pytest.raises(reader.RefusedLedgerError, match="insert_pythonpath"):
        reader.read(main, SOURCES)
    write(tmp_path / "shared", "extra.beancount", "")
    write(tmp_path, "main.beancount", 'option "insert_pythonpath" "TRUE"\n' + include)
    assert reader.read(main, ()).errors == ()


def test_saves_during_every_attempt_refuse_the_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An editor keeps saving the owned file after the reader has read it. The load
    # parses what was read, so a save cannot slip past the checks; the reading
    # would no longer be the ledger, so the load is retaken, and refused after
    # the last attempt.
    owned = write(tmp_path, "owned.beancount", ROOT_OPTIONS + ENTRY)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "owned.beancount"\n'
    )
    snapshot = reader._snapshot
    parsed: list[bytes] = []

    def then_save(path: str) -> Any:
        taken = snapshot(path)
        parsed.append(taken[str(owned)].content)
        cents = f"{len(parsed)}.00"
        owned.write_text(ROOT_OPTIONS + ENTRY.replace("10.00", cents))
        return taken

    monkeypatch.setattr(reader, "_snapshot", then_save)
    with pytest.raises(
        reader.RefusedLedgerError, match="changed while it was loading, 3 times"
    ):
        reader.read(main, SOURCES)
    assert parsed[0] == (ROOT_OPTIONS + ENTRY).encode()
    assert parser.parse_file is reader._PARSE_FILE
    assert encryption.is_encrypted_file is _IS_ENCRYPTED


def test_files_that_keep_appearing_after_the_includes_are_expanded_refuse_the_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each new file matches an include pattern only once Beancount has expanded
    # it, for example while a plugin runs.
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "*.extra"\n')
    write(tmp_path, "first.extra", ROOT_OPTIONS + ENTRY)
    load = loader._load
    added: list[Path] = []

    def then_add(*args: Any, **kwargs: Any) -> Any:
        loaded = load(*args, **kwargs)
        added.append(write(tmp_path, f"late{len(added)}.extra", ROOT_OPTIONS + ENTRY))
        return loaded

    monkeypatch.setattr(loader, "_load", then_add)
    with pytest.raises(reader.RefusedLedgerError, match="changed while it was loading"):
        reader.read(main, SOURCES)
    assert len(added) == 3


def test_an_include_matched_after_the_snapshot_is_not_opened_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A FIFO starts matching the include pattern after the snapshot, before
    # Beancount expands the pattern. The load stops before opening it, and the
    # retaken snapshot refuses it, so nothing blocks.
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "*.extra"\n')
    snapshot = reader._snapshot
    taken: list[object] = []

    def then_add_a_fifo(path: str) -> Any:
        result = snapshot(path)
        if not taken:
            os.mkfifo(tmp_path / "late.extra")
        taken.append(result)
        return result

    monkeypatch.setattr(reader, "_snapshot", then_add_a_fifo)
    with pytest.raises(reader.RefusedLedgerError, match="not a regular file"):
        reader.read(main, SOURCES)
    assert len(taken) == 1


def test_a_regular_include_matched_after_the_snapshot_is_checked_on_the_retake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "*.extra"\n')
    snapshot = reader._snapshot
    taken: list[object] = []

    def then_add(path: str) -> Any:
        result = snapshot(path)
        if not taken:
            write(tmp_path, "late.extra", 'option "insert_pythonpath" "TRUE"\n')
        taken.append(result)
        return result

    monkeypatch.setattr(reader, "_snapshot", then_add)
    with pytest.raises(reader.RefusedLedgerError, match="insert_pythonpath"):
        reader.read(main, SOURCES)


def test_one_change_during_the_load_is_retaken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "*.extra"\n')
    load = loader._load
    added: list[Path] = []

    def then_add_once(*args: Any, **kwargs: Any) -> Any:
        loaded = load(*args, **kwargs)
        if not added:
            added.append(write(tmp_path, "late.extra", ROOT_OPTIONS + ENTRY))
        return loaded

    monkeypatch.setattr(loader, "_load", then_add_once)
    reading = reader.read(main, SOURCES)
    assert len(reading.corpus().rows) == 1
    assert added[0] in {f.path for f in reading.files}


def test_a_plugin_may_use_beancounts_parser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(
        tmp_path,
        "autobook_test_plugin.py",
        "from beancount.parser import parser\n"
        "__plugins__ = ['run']\n"
        "def run(entries, options):\n"
        "    parser.parse_string('2020-01-01 open Assets:Other')\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_plugin", raising=False)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + 'plugin "autobook_test_plugin"\n' + OPENS
    )
    assert reader.read(main, ()).errors == ()


def test_a_plugin_that_keeps_beancounts_parser_gets_the_real_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The plugin takes parse_file when it is imported, and later parses a ledger
    # file itself; it must see the file, not the reader's snapshot of it.
    write(
        tmp_path,
        "autobook_test_kept_plugin.py",
        "from beancount.parser.parser import parse_file\n"
        "__plugins__ = ['run']\n"
        "def run(entries, options):\n"
        f"    _, errors, _ = parse_file({str(tmp_path / 'main.beancount')!r})\n"
        "    assert not errors, errors\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_kept_plugin", raising=False)
    main = write(
        tmp_path,
        "main.beancount",
        ROOT_OPTIONS + 'plugin "autobook_test_kept_plugin"\n' + OPENS,
    )
    assert reader.read(main, ()).errors == ()
    imported = sys.modules["autobook_test_kept_plugin"]
    assert imported.parse_file is reader._PARSE_FILE
    assert glob.glob is reader._GLOB


def test_a_plugin_may_load_a_ledger_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "separate.beancount", "2020-01-01 open Assets:Other\n")
    write(
        tmp_path,
        "autobook_test_loader_plugin.py",
        "from beancount import loader\n"
        "__plugins__ = ['run']\n"
        "def run(entries, options):\n"
        f"    _, errors, _ = loader._load([({str(tmp_path / 'separate.beancount')!r}, True)],"
        " None, None, None)\n"
        "    assert not errors, errors\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_loader_plugin", raising=False)
    main = write(
        tmp_path,
        "main.beancount",
        ROOT_OPTIONS + 'plugin "autobook_test_loader_plugin"\n' + OPENS,
    )
    assert reader.read(main, ()).errors == ()


def test_an_asc_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe.asc")
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "pipe.asc"\n')
    with pytest.raises(reader.RefusedLedgerError, match="not a regular file"):
        reader.read(main, SOURCES)


def test_a_plugin_may_parse_a_file_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "aux.txt", "2020-01-01 open Assets:Other\n")
    write(
        tmp_path,
        "autobook_test_aux_plugin.py",
        "from beancount.parser import parser\n"
        "__plugins__ = ['run']\n"
        "def run(entries, options):\n"
        f"    parser.parse_file({str(tmp_path / 'aux.txt')!r})\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_aux_plugin", raising=False)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + 'plugin "autobook_test_aux_plugin"\n' + OPENS
    )
    assert reader.read(main, ()).errors == ()


def test_an_encrypted_main_file_is_refused(tmp_path: Path) -> None:
    main = write(tmp_path, "main.gpg", "binary, never read")
    with pytest.raises(reader.EncryptedLedgerError):
        reader.read(main, SOURCES)


def test_a_load_error_withholds_the_contracts(tmp_path: Path) -> None:
    # The entry posts to an account that is never opened, so Beancount drops it.
    main = write(
        tmp_path,
        "main.beancount",
        ROOT_OPTIONS + OPENS + ENTRY.replace("Lebensmittel", "Unbekannt"),
    )
    reading = reader.read(main, SOURCES)
    assert reading.errors
    assert all(error.startswith(f"{main}:") for error in reading.errors)
    with pytest.raises(reader.LedgerLoadError):
        reading.corpus()
    with pytest.raises(reader.LedgerLoadError):
        reading.coa()


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (ENTRY.replace('* "', '! "'), "not confirmed"),
        (ENTRY.replace("-10.00 EUR", "-10.00 EUR @ 1 EUR"), "a price"),
        (
            ENTRY.replace("-10.00 EUR", "-10.005 EUR").replace(" 10.00 EUR", " 10.005 EUR"),
            "not whole cents",
        ),
        (
            ENTRY.replace("-10.00 EUR", "-0.00 EUR").replace(" 10.00 EUR", " 0.00 EUR"),
            "zero",
        ),
        (
            ENTRY + "  Ausgaben:Lebensmittel 0.00 EUR\n",
            "three postings",
        ),
        (
            '2020-01-01 commodity ACME\n  isin: "XX0000000001"\n'
            + ENTRY.replace("EUR", "ACME"),
            "a security, by ISIN",
        ),
        (
            "2020-01-01 commodity ACME\n  security: TRUE\n" + ENTRY.replace("EUR", "ACME"),
            "a security, without an ISIN",
        ),
        (
            '2020-01-01 commodity ACME\n  ofx-secid: "000000001"\n'
            + ENTRY.replace("EUR", "ACME"),
            "a security, by its OFX id",
        ),
    ],
)
def test_entries_that_are_not_corpus_rows(tmp_path: Path, body: str, why: str) -> None:
    assert corpus_of(tmp_path, body) == [], why


def test_a_pad_entry_is_not_a_corpus_row(tmp_path: Path) -> None:
    body = (
        "2020-01-01 open Eigenkapital:Eroeffnung\n"
        "2026-01-01 pad Aktiva:Girokonto Eigenkapital:Eroeffnung\n"
        "2026-01-02 balance Aktiva:Girokonto 100.00 EUR\n"
    )
    # The pad's own transaction (flag "P") has two postings, one in a source account.
    assert corpus_of(tmp_path, body) == []


def test_an_elided_amount_is_read_as_loaded(tmp_path: Path) -> None:
    [row] = corpus_of(tmp_path, ENTRY.replace("   10.00 EUR", ""))
    assert (row.amount_cents, row.sign) == (1000, "out")


def test_the_source_posting_may_come_second(tmp_path: Path) -> None:
    body = (
        '2026-03-02 * "BEISPIEL ERSTATTUNG"\n'
        "  Ausgaben:Lebensmittel  -2.50 EUR\n"
        "  Aktiva:Girokonto        2.50 EUR\n"
    )
    [row] = corpus_of(tmp_path, body)
    assert (row.amount_cents, row.sign) == (250, "in")
    assert row.source_account == ("Aktiva", "Girokonto")
    assert row.destination_account == ("Ausgaben", "Lebensmittel")


def test_the_payee_is_not_the_raw_memo(tmp_path: Path) -> None:
    [row] = corpus_of(tmp_path, ENTRY.replace('"BEISPIELMARKT"', '"Beispielmarkt" "KARTE 17"'))
    assert row.raw_memo == "KARTE 17"


# --- the loader's pickle cache is never read, written or removed ---------------------


def test_the_reader_leaves_the_ledger_directory_as_it_was(tmp_path: Path) -> None:
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + ENTRY)
    # Beancount's load_file unpickles this file. When that fails it deletes the file
    # (and writes a new one after a slow load); with BEANCOUNT_DISABLE_LOAD_CACHE set
    # it deletes it unread.
    planted = write(tmp_path, ".main.beancount.picklecache", "not a pickle")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    reading = reader.read(main, SOURCES)
    assert reading.errors == ()
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    # The hazard the reader avoids, shown on the same directory.
    loader.load_file(str(main))
    assert not planted.exists()


# --- spike 3: root-name options ------------------------------------------------------


def ledger(tmp_path: Path, owned_header: str) -> tuple[Path, Path]:
    owned = write(tmp_path, "owned.beancount", owned_header + ENTRY)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "owned.beancount"\n'
    )
    return main, owned


def test_an_include_does_not_inherit_renamed_roots(tmp_path: Path) -> None:
    main, owned = ledger(tmp_path, "")
    reading = reader.read(main, SOURCES)
    # The parser judges the owned file's accounts by its own, default, root names.
    assert any(
        error.startswith(f"{owned}:") and "Invalid account name: Aktiva:Girokonto" in error
        for error in reading.errors
    ), reading.errors
    assert reader.owned_file_problems(reading, owned)


def test_an_include_that_repeats_the_root_options_loads(tmp_path: Path) -> None:
    main, owned = ledger(tmp_path, ROOT_OPTIONS)
    reading = reader.read(main, SOURCES)
    assert reading.errors == ()
    assert reader.owned_file_problems(reading, owned) == ()
    assert len(reading.corpus().rows) == 1


def test_the_main_files_root_names_are_the_ledgers(tmp_path: Path) -> None:
    # Options set in an included file do not reach the ledger's options.
    main, owned = ledger(tmp_path, ROOT_OPTIONS.replace('"Passiva"', '"Schulden"'))
    reading = reader.read(main, SOURCES)
    assert reading.root_names.liabilities == "Passiva"
    assert reader.root_names_of(owned).liabilities == "Schulden"
    assert reader.owned_file_problems(reading, owned) == (
        f"{owned}: option 'name_liabilities' is 'Schulden', the main file's is 'Passiva'",
    )


def test_an_owned_file_the_ledger_does_not_include_is_refused(tmp_path: Path) -> None:
    owned = write(tmp_path, "owned.beancount", ROOT_OPTIONS + ENTRY)
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS)
    reading = reader.read(main, SOURCES)
    assert reader.owned_file_problems(reading, owned) == (f"{owned} is not included by {main}",)


def test_the_main_file_is_not_an_owned_file(tmp_path: Path) -> None:
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS)
    alias = tmp_path / "alias.beancount"
    alias.hardlink_to(main)
    reading = reader.read(main, SOURCES)
    for owned in (main, alias):
        [problem] = reader.owned_file_problems(reading, owned)
        assert "is the main file" in problem


def test_an_owned_file_named_through_a_symlink_is_refused(tmp_path: Path) -> None:
    main, owned = ledger(tmp_path, ROOT_OPTIONS)
    link = tmp_path / "link.beancount"
    link.symlink_to(owned)
    reading = reader.read(main, SOURCES)
    assert reader.owned_file_problems(reading, owned) == ()
    [problem] = reader.owned_file_problems(reading, link)
    assert "symbolic link" in problem


def test_an_account_under_a_root_the_main_file_does_not_name_is_an_error(
    tmp_path: Path,
) -> None:
    # The include keeps Beancount's default root names, so it loads cleanly.
    write(tmp_path, "owned.beancount", "2020-01-01 open Assets:Bank\n")
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + 'include "owned.beancount"\n')
    reading = reader.read(main, ())
    assert any("Assets:Bank is under no root" in error for error in reading.errors)
    with pytest.raises(reader.LedgerLoadError):
        reading.coa()


def test_two_roots_with_one_name_are_an_error(tmp_path: Path) -> None:
    options = ROOT_OPTIONS.replace('"Ausgaben"', '"Aktiva"')
    main = write(tmp_path, "main.beancount", options + "2020-01-01 open Aktiva:Bank\n")
    reading = reader.read(main, ())
    assert any("name_expenses" in error for error in reading.errors), reading.errors
    with pytest.raises(reader.LedgerLoadError):
        reading.coa()


def test_an_owned_file_is_checked_by_the_file_that_was_loaded(tmp_path: Path) -> None:
    # The ledger includes a symlink; after the load it is pointed at another file,
    # which was never loaded and must not pass as the owned file.
    loaded = write(tmp_path, "loaded.beancount", ROOT_OPTIONS + ENTRY)
    other = write(tmp_path, "other.beancount", ROOT_OPTIONS)
    link = tmp_path / "link.beancount"
    link.symlink_to(loaded)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "link.beancount"\n'
    )
    reading = reader.read(main, SOURCES)
    assert reader.owned_file_problems(reading, loaded) == ()
    link.unlink()
    link.symlink_to(other)
    assert reader.owned_file_problems(reading, other) == (f"{other} is not included by {main}",)


def test_a_hard_link_to_an_included_file_is_not_the_owned_file(tmp_path: Path) -> None:
    # The ledger reads the file through its included name; replacing another name
    # for it would change nothing the ledger loads.
    main, owned = ledger(tmp_path, ROOT_OPTIONS)
    other = tmp_path / "other.beancount"
    other.hardlink_to(owned)
    reading = reader.read(main, SOURCES)
    assert reader.owned_file_problems(reading, owned) == ()
    assert reader.owned_file_problems(reading, other) == (f"{other} is not included by {main}",)


def test_an_include_that_is_a_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "dir.beancount").mkdir()
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "dir.beancount"\n')
    with pytest.raises(reader.RefusedLedgerError, match="not a regular file"):
        reader.read(main, SOURCES)


def test_a_missing_or_irregular_owned_file_is_a_problem(tmp_path: Path) -> None:
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS)
    reading = reader.read(main, SOURCES)
    fifo = tmp_path / "owned.fifo"
    os.mkfifo(fifo)
    assert reader.owned_file_problems(reading, tmp_path / "missing.beancount") == (
        f"{tmp_path / 'missing.beancount'} does not exist",
    )
    assert reader.owned_file_problems(reading, fifo) == (f"{fifo} is not a regular file",)


def test_the_owned_files_roots_are_read_from_the_loaded_bytes(tmp_path: Path) -> None:
    main, owned = ledger(tmp_path, ROOT_OPTIONS)
    reading = reader.read(main, SOURCES)
    owned.write_text(ENTRY, encoding="utf-8")
    assert reader.owned_file_problems(reading, owned) == ()


def test_default_roots_on_both_sides_need_no_options(tmp_path: Path) -> None:
    owned = write(tmp_path, "owned.beancount", "")
    main = write(tmp_path, "main.beancount", 'include "owned.beancount"\n')
    reading = reader.read(main, ())
    assert reading.errors == ()
    assert reader.owned_file_problems(reading, owned) == ()


# --- load hardening: aliases, a symlinked main file, devices, swaps, repr ---------------


@pytest.mark.parametrize("kind", ["symlink", "hard link"])
def test_an_include_pattern_that_matches_a_file_and_an_alias_of_it_is_refused(
    tmp_path: Path, kind: str
) -> None:
    # One inode under two names would be parsed twice and every entry counted twice.
    books = tmp_path / "books"
    books.mkdir()
    first = write(books, "a.beancount", ROOT_OPTIONS + ENTRY)
    alias = books / "b.beancount"
    if kind == "symlink":
        alias.symlink_to(first)
    else:
        alias.hardlink_to(first)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "books/*.beancount"\n'
    )
    with pytest.raises(reader.RefusedLedgerError) as refused:
        reader.read(main, SOURCES)
    assert str(first) in str(refused.value)
    assert str(alias) in str(refused.value)


def test_a_file_number_a_save_frees_and_another_save_reuses_is_retaken_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # During the walk an editor saves a.beancount, then c.beancount, each by rename,
    # and the new c is given the number the old a had (ext4 and xfs reuse them; the
    # test's file system may not). So c carries that number everywhere it is looked at
    # during that walk: in its read and in a stat of its path. Only a.beancount, which
    # no longer holds the number, tells a moved tree from one file under two names.
    a = write(tmp_path, "a.beancount", ROOT_OPTIONS + ENTRY)
    c = write(tmp_path, "c.beancount", ROOT_OPTIONS)
    main = write(
        tmp_path,
        "main.beancount",
        ROOT_OPTIONS + OPENS + 'include "a.beancount"\ninclude "c.beancount"\n',
    )
    read_regular, real_stat = reader._read_regular, os.stat
    reads: dict[str, Any] = {}
    recycled: list[tuple[int, int]] = []

    def saving_and_reusing(filename: str) -> Any:
        if filename == str(main):
            recycled.clear()  # a new walk: the files are as they are
        read = read_regular(filename)
        if filename == str(c) and "saved" not in reads:
            reads["saved"] = True
            saved = write(tmp_path, ".a.saving", ROOT_OPTIONS + ENTRY + ENTRY)
            os.replace(saved, a)
            recycled.append(reads[str(a)].identity)
            return dataclasses.replace(read, identity=recycled[0])
        reads.setdefault(filename, read)
        return read

    def stat_with_reuse(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        status = real_stat(path, *args, **kwargs)
        if not (recycled and os.fspath(path) == str(c)):
            return status
        fields = list(status)
        fields[1], fields[2] = recycled[0][1], recycled[0][0]  # st_ino, st_dev
        shown = {"st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size"}
        rest = {n: getattr(status, n) for n in dir(status) if n.startswith("st_")}
        return os.stat_result(fields, {n: v for n, v in rest.items() if n not in shown})

    monkeypatch.setattr(reader, "_read_regular", saving_and_reusing)
    monkeypatch.setattr(os, "stat", stat_with_reuse)
    reading = reader.read(main, SOURCES)
    assert reads["saved"]
    assert len(reading.corpus().rows) == 2


def test_the_main_file_matched_by_its_own_pattern_is_not_an_alias(tmp_path: Path) -> None:
    write(tmp_path, "owned.beancount", ROOT_OPTIONS + ENTRY)
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "*.beancount"\n')
    # Not refused as an alias: it is skipped by name, as before. Beancount itself
    # reports the repeated file, which is its diagnostic and not the reader's refusal.
    reading = reader.read(main, SOURCES)
    assert [error for error in reading.errors if "Duplicate filename" not in error] == []
    assert sorted(f.path.name for f in reading.files) == ["main.beancount", "owned.beancount"]


def evil_plugin(directory: Path) -> Path:
    marker = directory / "ran"
    code = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
    write(directory, "evilplugin.py", code)
    return marker


def test_a_symlinked_main_file_may_not_set_insert_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Beancount puts the directory of the main path as named first on the import path,
    # so a shared directory holding only the link could supply the plugin.
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "evilplugin", raising=False)
    real, shared = tmp_path / "real", tmp_path / "shared"
    real.mkdir()
    shared.mkdir()
    target = write(
        real,
        "main.beancount",
        'option "insert_pythonpath" "TRUE"\nplugin "evilplugin"\n' + ROOT_OPTIONS,
    )
    marker = evil_plugin(shared)
    link = shared / "main.beancount"
    link.symlink_to(target)
    try:
        with pytest.raises(
            reader.RefusedLedgerError, match="insert_pythonpath but is named through a symbolic"
        ):
            reader.read(link, SOURCES)
    finally:
        sys.modules.pop("evilplugin", None)
    assert not marker.exists()


def test_a_main_file_in_a_symlinked_directory_may_set_insert_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The named directory is the directory that really holds the file.
    monkeypatch.setattr(sys, "path", list(sys.path))
    real = tmp_path / "real"
    real.mkdir()
    write(real, "main.beancount", 'option "insert_pythonpath" "TRUE"\n' + ROOT_OPTIONS)
    (tmp_path / "linked").symlink_to(real, target_is_directory=True)
    reading = reader.read(tmp_path / "linked" / "main.beancount", SOURCES)
    assert reading.errors == ()


@pytest.mark.parametrize("through", ["absolute", "symlink"])
def test_a_device_include_is_refused_without_being_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, through: str
) -> None:
    named = "/dev/null"
    if through == "symlink":
        (tmp_path / "null.beancount").symlink_to("/dev/null")
        named = str(tmp_path / "null.beancount")
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + f'include "{named}"\n')
    opened: list[str] = []
    real_open = os.open

    def recording_open(path: Any, *args: Any, **kwargs: Any) -> int:
        opened.append(os.fspath(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    with pytest.raises(reader.RefusedLedgerError, match="not a regular file"):
        reader.read(main, SOURCES)
    assert named not in opened
    assert "/dev/null" not in opened


def test_an_owned_file_swapped_for_a_link_after_the_first_look_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The path is swapped for a link to another included file with the same root
    # names after lstat saw a regular file; nothing may follow it by path afterwards.
    owned = write(tmp_path, "owned.beancount", ROOT_OPTIONS + ENTRY)
    other = write(tmp_path, "other.beancount", ROOT_OPTIONS)
    main = write(
        tmp_path,
        "main.beancount",
        ROOT_OPTIONS + OPENS + 'include "owned.beancount"\ninclude "other.beancount"\n',
    )
    reading = reader.read(main, SOURCES)
    real_lstat = os.lstat
    swapped: list[Any] = []

    def swapping_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        result = real_lstat(path, *args, **kwargs)
        if not swapped and os.fspath(path) == str(owned):
            swapped.append(path)
            owned.unlink()
            owned.symlink_to(other)
        return result

    monkeypatch.setattr(os, "lstat", swapping_lstat)
    assert reader.owned_file_problems(reading, owned) == (
        f"{owned} is a symbolic link; name the file itself",
    )
    assert swapped


def test_the_repr_of_a_reading_shows_no_contract(tmp_path: Path) -> None:
    body = ENTRY.replace("BEISPIELMARKT", "GEHEIMER-HAENDLER")
    main = write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + body)
    reading = reader.read(main, SOURCES)
    assert [row.amount_cents for row in reading.corpus().rows] == [1000]
    shown = repr(reading)
    assert "Girokonto" not in shown
    assert "Lebensmittel" not in shown
    assert "GEHEIMER-HAENDLER" not in shown


def test_an_owned_file_named_with_dotdot_after_a_symlinked_directory_is_found(
    tmp_path: Path,
) -> None:
    # ".." after a symlink is taken from where the link points, as the kernel takes it,
    # not dropped with the link before it is resolved.
    deep = tmp_path / "deep"
    (deep / "inner").mkdir(parents=True)
    write(deep, "owned.beancount", ROOT_OPTIONS + ENTRY)
    main = write(
        tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + 'include "deep/owned.beancount"\n'
    )
    (tmp_path / "link").symlink_to(deep / "inner", target_is_directory=True)
    reading = reader.read(main, SOURCES)
    spelled = tmp_path / "link" / ".." / "owned.beancount"
    assert reader.owned_file_problems(reading, spelled) == ()


@pytest.mark.parametrize("saves", ["once", "again once it is opened"])
@pytest.mark.parametrize("named", ["by its path", "through a directory link"])
def test_a_main_file_saved_since_the_load_is_still_not_an_owned_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: str, saves: str
) -> None:
    # Saved by rename after the load, the main file has a new number; it is the main
    # file all the same, and the diagnosis says so. Saved again just after the check
    # opened it, the main path names a third file by the time anything could look at
    # it again: the verdict stays the one for the file that was opened.
    real = tmp_path / "real"
    real.mkdir()
    main = write(real, "main.beancount", ROOT_OPTIONS + OPENS)
    reading = reader.read(main, SOURCES)
    owned = main
    if named == "through a directory link":
        (tmp_path / "linked").symlink_to(real, target_is_directory=True)
        owned = tmp_path / "linked" / "main.beancount"

    def save() -> None:
        os.replace(write(real, ".main.saving", ROOT_OPTIONS + OPENS + ENTRY), main)

    save()
    real_open = os.open
    opened: list[Any] = []

    def open_then_save(path: Any, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, *args, **kwargs)
        if not opened and os.fspath(path) == str(owned):
            opened.append(path)
            save()
        return fd

    if saves == "again once it is opened":
        monkeypatch.setattr(os, "open", open_then_save)
    assert reader.owned_file_problems(reading, owned) == (
        f"{main} is the main file; the owned file must be a file it includes",
    )
    assert bool(opened) == (saves == "again once it is opened")


def test_the_main_files_path_is_the_main_file_whatever_it_names_by_now(
    tmp_path: Path,
) -> None:
    # The directory link the main file is named through points elsewhere after the
    # load. The path is still the main file's path, and the diagnosis says so.
    real, moved = tmp_path / "real", tmp_path / "moved"
    real.mkdir()
    moved.mkdir()
    write(real, "main.beancount", ROOT_OPTIONS + OPENS)
    now = write(moved, "main.beancount", ROOT_OPTIONS + OPENS)
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    main = linked / "main.beancount"
    reading = reader.read(main, SOURCES)
    linked.unlink()
    linked.symlink_to(moved, target_is_directory=True)
    assert reader.owned_file_problems(reading, main) == (
        f"{now} is the main file; the owned file must be a file it includes",
    )


def test_an_owned_file_replaced_after_the_first_look_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Saved by rename between the first look and the open: the file that was opened
    # is not the one the first look saw, so nothing is judged from either.
    main, owned = ledger(tmp_path, ROOT_OPTIONS)
    reading = reader.read(main, SOURCES)
    real_lstat = os.lstat
    saved: list[Any] = []

    def saving_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        result = real_lstat(path, *args, **kwargs)
        if not saved and os.fspath(path) == str(owned):
            saved.append(path)
            os.replace(write(tmp_path, ".owned.saving", ROOT_OPTIONS + ENTRY), owned)
        return result

    monkeypatch.setattr(os, "lstat", saving_lstat)
    assert reader.owned_file_problems(reading, owned) == (
        f"{owned} changed while it was being checked",
    )
    assert saved


def test_an_alias_a_save_separates_during_the_walk_is_retaken_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # c.beancount is a hard link to a.beancount when the walk reads it, and an editor
    # saves it by rename just after. By the time the two names are compared, c names
    # a file of its own: the tree moved, it is not one file under two names.
    a = write(tmp_path, "a.beancount", ROOT_OPTIONS + ENTRY)
    c = tmp_path / "c.beancount"
    c.hardlink_to(a)
    main = write(
        tmp_path,
        "main.beancount",
        ROOT_OPTIONS + OPENS + 'include "a.beancount"\ninclude "c.beancount"\n',
    )
    read_regular = reader._read_regular
    saved: list[str] = []

    def then_save_c(filename: str) -> Any:
        read = read_regular(filename)
        if filename == str(c) and not saved:
            saved.append(filename)
            body = ROOT_OPTIONS + ENTRY.replace("10.00", "20.00")
            os.replace(write(tmp_path, ".c.saving", body), c)
        return read

    monkeypatch.setattr(reader, "_read_regular", then_save_c)
    reading = reader.read(main, SOURCES)
    assert saved
    assert sorted(row.amount_cents for row in reading.corpus().rows) == [1000, 2000]
