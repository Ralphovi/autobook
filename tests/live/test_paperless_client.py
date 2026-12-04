"""The paperless read client against the test environment's paperless-ngx 3.3.0.

It reads with the seed's restricted `autobook` token. Synthetic documents only. The
code under test is imported inside the test bodies, as in `tests/test_paperless.py`.
"""

# ruff: noqa: PLC0415

from __future__ import annotations

import datetime
import json
import os
import urllib.request
from pathlib import Path
from typing import Any

import pytest

pytestmark = [
    pytest.mark.live_paperless,
    pytest.mark.skipif(
        "AUTOBOOK_PAPERLESS_TOKENS" not in os.environ, reason="needs the testenv paperless-ngx"
    ),
]

FIRST = datetime.date(2026, 1, 1)
LAST = datetime.date(2026, 2, 28)
BILL_TYPES = ("Rechnung", "Gutschrift")


@pytest.fixture(scope="module")
def seed() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(Path(os.environ["AUTOBOOK_PAPERLESS_TOKENS"]).read_text())
    return data


def _client(token: str) -> Any:
    from autobook.pipeline.paperless import PaperlessClient

    return PaperlessClient(os.environ["AUTOBOOK_PAPERLESS_URL"], token)


def _checksum(seed: dict[str, Any], key: str) -> str:
    """Read apart from the client, with the admin token, to compare its records with."""
    request = urllib.request.Request(
        f"{os.environ['AUTOBOOK_PAPERLESS_URL']}/api/documents/{seed['documents'][key]}/metadata/",
        headers={
            "Accept": "application/json; version=10",
            "Authorization": f"Token {seed['admin']}",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return str(json.load(response)["original_checksum"])


def _expected_bills(seed: dict[str, Any]) -> tuple[Any, ...]:
    from autobook.pipeline.paperless import Bill

    def bill(
        key: str, cents: int, created: str, correspondent: str | None, document_type: str
    ) -> Bill:
        return Bill(
            document_id=seed["documents"][key],
            total_cents=cents,
            currency="EUR",
            created=datetime.date.fromisoformat(created),
            correspondent_id=None
            if correspondent is None
            else seed["correspondents"][correspondent],
            document_type_id=seed["document_types"][document_type],
            tag_ids=(),
            original_checksum=_checksum(seed, key),
        )

    market, energy = "Beispielmarkt GmbH", "Muster Energie AG"
    return (
        bill("bill_market", 4290, "2026-01-02", market, "Rechnung"),
        bill("bill_energy", 5900, "2026-01-01", energy, "Rechnung"),
        bill("bill_energy_dup", 5900, "2026-01-01", energy, "Rechnung"),
        bill("bill_no_corr", 5900, "2026-02-14", None, "Rechnung"),
        bill("credit_note", 490, "2026-01-05", market, "Gutschrift"),
    )


def test_the_restricted_user_finds_the_bills_and_no_statement(seed: dict[str, Any]) -> None:
    result = _client(seed["autobook"]).bills(
        document_types=BILL_TYPES,
        created_from=FIRST,
        created_to=LAST,
        total_field="Betrag",
    )

    found = {bill.document_id: bill for bill in result.bills}
    assert found == {bill.document_id: bill for bill in _expected_bills(seed)}
    assert len(result.bills) == len(found)
    assert result.skipped == {}
    assert not {seed["documents"]["statement_jan"], seed["documents"]["statement_feb"]} & set(
        found
    )
    energy, copy = (found[seed["documents"][k]] for k in ("bill_energy", "bill_energy_dup"))
    assert energy.document_id != copy.document_id
    assert energy.original_checksum == copy.original_checksum


def test_the_client_follows_paperless_next_links(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from autobook.pipeline import paperless

    # Five bills, two to a page: three pages of paperless's own `next` links.
    monkeypatch.setattr(paperless, "_PAGE_SIZE", 2)
    result = _client(seed["autobook"]).bills(
        document_types=BILL_TYPES,
        created_from=FIRST,
        created_to=LAST,
        total_field="Betrag",
    )

    assert {bill.document_id for bill in result.bills} == {
        bill.document_id for bill in _expected_bills(seed)
    }


def test_history_is_read_by_the_owner_and_refused_to_the_restricted_user(
    seed: dict[str, Any],
) -> None:
    from autobook.pipeline.paperless import PaperlessRefusedError

    doc = seed["documents"]["bill_market"]

    actors = {entry.actor for entry in _client(seed["admin"]).history(doc)}
    assert "admin" in actors
    # The 3.3.0 rule: history needs `auditlog.view_logentry` and a document that is
    # unowned or the user's own (testenv/README.md).
    with pytest.raises(PaperlessRefusedError) as raised:
        _client(seed["autobook"]).history(doc)
    assert raised.value.status == 403


def test_the_probe_finds_the_one_unowned_private_document(seed: dict[str, Any]) -> None:
    probe = _client(seed["autobook"]).count_outside_types

    assert probe(("Rechnung", "Gutschrift", "Kontoauszug")) == 1


def test_the_live_client_keeps_the_fakes_contract(seed: dict[str, Any]) -> None:
    from tests.fakes.paperless_contract import ExpectedWorld, assert_reader_contract

    world = ExpectedWorld(
        bill_types={name: seed["document_types"][name] for name in BILL_TYPES},
        total_field="Betrag",
        created_from=FIRST,
        created_to=LAST,
        bills=_expected_bills(seed),
        skipped={},
        history_document=seed["documents"]["bill_market"],
        # `None` is paperless's own change when it files the consumed document.
        history_actors=frozenset({"admin", None}),
        allowed_types=("Rechnung", "Gutschrift", "Kontoauszug"),
        outside_allowed=1,
    )

    assert_reader_contract(_client(seed["autobook"]), _client(seed["admin"]), world)
