"""The reader against synthetic ledgers (build order B0, spikes 1 and 3).

Spike 1: the reader emits the `coa` and `corpus` contracts from a synthetic ledger,
with `beancount` imported only inside the ledger package. Spike 3: an included file
does not inherit the main file's root-name options, and the check that compares the
owned file's header with the main file's. Every ledger here is invented, and is
written to a temporary directory, apart from `tests/fixtures/synthetic/ledger.beancount`.
"""

from __future__ import annotations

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
