"""What Fava does when the owned file is replaced under it (build order B0, spike 4).

Autobook replaces the owned file with an atomic exchange: a new file at the same
path. These tests drive Fava's own web application (its JSON API, as the browser
does) against such a replacement. Fava's polling watcher is used so the tests do
not depend on a background thread's timing; the findings for its default watcher
are recorded in ch.10.

Findings:

* **The source editor refuses a stale save it checks after the replacement.**
  Fava sends the SHA-256 of the source it showed; ``set_source`` compares it
  with the file on disk and refuses (``ExternallyChangedError``). The check and
  the write are separate steps, so a save that passes the check just before the
  exchange can still overwrite it; only the writer's read-back catches that.
* **Fava notices a replacement by modification time only.** It reloads when a
  watched file's mtime exceeds the newest mtime it has seen across all the
  ledger's files, not only the owned file's. A replacement newer than all of
  them is noticed, and an entry added through Fava lands where the replacement
  says it should.
* **A replacement that is not newer goes unnoticed**, and Fava then inserts an
  added entry at the line its stale load names, into the replacement's text:
  here, between a transaction's header and its postings. Only line-based
  inserts (before an ``insert-entry`` marker) are affected; an append reads the
  current file. A replacement dated after every ledger file helps, but Fava
  compares with the highest mtime it has ever seen, so no timestamp guarantees a
  reload (ch.10).
  Fava's default watcher (a background thread) can lag the same way.

Fava is a test-only dependency (noxfile ``TEST_DEPS``): it is not in
``[project].dependencies``, so the module is skipped where Fava is not installed
(the test environment's image, the PDCA instance). Synthetic ledgers only.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fava")

from fava.application import create_app

from autobook.book import reader

MAIN = """\
option "title" "Synthetic"
2020-01-01 open Assets:Bank
2020-01-01 open Expenses:Food
include "owned.beancount"
"""

# Fava inserts an added entry for Expenses:Food just before this directive.
MARKER = '2020-01-01 custom "fava-option" "insert-entry" "Expenses:Food"\n'

# Timestamps far enough apart to stay ordered on a coarse-timestamp filesystem.
SECOND = 10**9

ROW = """\
2026-03-01 * "AUTOBOOK ZEILE"
  Assets:Bank     -1.00 EUR
  Expenses:Food    1.00 EUR
"""

ADDED = {
    "t": "Transaction",
    "date": "2026-03-05",
    "flag": "*",
    "payee": "",
    "narration": "IN FAVA ERFASST",
    "meta": {},
    "tags": [],
    "links": [],
    "postings": [
        {"account": "Assets:Bank", "amount": "-3.00 EUR"},
        {"account": "Expenses:Food", "amount": "3.00 EUR"},
    ],
}


def fava(tmp_path: Path, owned_text: str) -> tuple[Any, Path, Path]:
    main = tmp_path / "main.beancount"
    main.write_text(MAIN, encoding="utf-8")
    owned = tmp_path / "owned.beancount"
    owned.write_text(owned_text, encoding="utf-8")
    app = create_app([str(main)], load=True, poll_watcher=True)
    client = app.test_client()
    assert client.get("/synthetic/api/changed").status_code == 200
    return client, main, owned


def replace(path: Path, text: str, *, mtime_ns: int | None = None) -> None:
    """Replace ``path`` as the writer does: a new file renamed over it."""
    new = path.with_name(".autobook-new")
    new.write_text(text, encoding="utf-8")
    if mtime_ns is not None:
        os.utime(new, ns=(mtime_ns, mtime_ns))
    os.replace(new, path)


def test_the_source_editor_refuses_a_save_over_a_replaced_file(tmp_path: Path) -> None:
    client, _, owned = fava(tmp_path, MARKER)
    shown = client.get("/synthetic/api/source", query_string={"filename": str(owned)})
    source = shown.get_json()["data"]
    # Autobook appends a row; the user's editor still holds the old text.
    replace(owned, source["source"] + ROW)
    refused = client.put(
        "/synthetic/api/source",
        json={
            "file_path": str(owned),
            "source": source["source"] + "; an unsaved edit\n",
            "sha256sum": source["sha256sum"],
        },
    )
    assert refused.status_code != 200
    assert "changed externally" in str(refused.get_data(as_text=True))
    assert owned.read_text(encoding="utf-8") == MARKER + ROW


def test_an_entry_added_after_a_newer_replacement_lands_where_it_should(
    tmp_path: Path,
) -> None:
    client, main, owned = fava(tmp_path, MARKER)
    # Newer than every ledger file, by a clear margin, so a coarse timestamp
    # cannot make it equal.
    newest = max(path.stat().st_mtime_ns for path in (main, owned))
    replace(owned, ROW + MARKER, mtime_ns=newest + 10 * SECOND)
    assert owned.stat().st_mtime_ns > newest
    response = client.put("/synthetic/api/add_entries", json={"entries": [ADDED]})
    assert response.status_code == 200, response.get_json()
    text = owned.read_text(encoding="utf-8")
    # The replacement is intact, and the new entry sits just before the marker.
    assert text.startswith(ROW)
    assert text.index("IN FAVA ERFASST") < text.index(MARKER)
    assert reader.read(main, ()).errors == ()


def test_a_replacement_not_newer_than_every_ledger_file_goes_unnoticed(tmp_path: Path) -> None:
    # The marker is on the fourth line. The replacement puts a transaction there
    # instead (header on the third line, postings on the fourth and fifth) and the
    # marker below it. Fava keeps its stale line number.
    client, main, owned = fava(tmp_path, "; eins\n; zwei\n; drei\n" + MARKER)
    # Newer than the owned file it replaces, but not than the main file, which is
    # dated later: Fava compares with the newest mtime it has seen.
    loaded = owned.stat().st_mtime_ns
    os.utime(main, ns=(loaded + 20 * SECOND,) * 2)
    client.get("/synthetic/api/changed")
    replace(owned, "; eins\n; zwei\n" + ROW + MARKER, mtime_ns=loaded + 10 * SECOND)
    # Ordered as intended even on a filesystem with coarse timestamps.
    assert loaded < owned.stat().st_mtime_ns < main.stat().st_mtime_ns
    response = client.put("/synthetic/api/add_entries", json={"entries": [ADDED]})
    assert response.status_code == 200, response.get_json()
    lines = owned.read_text(encoding="utf-8").splitlines()
    # The added entry went in at the stale position, between the replacement's
    # row and its postings, so the ledger no longer loads cleanly.
    assert lines[2:4] == ['2026-03-01 * "AUTOBOOK ZEILE"', '2026-03-05 * "IN FAVA ERFASST"']
    assert reader.read(main, ()).errors != ()
