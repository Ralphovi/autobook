"""What every `PaperlessReader` must do, checked against a world that is described to it.

The in-memory fake, the live client over the tests' loopback server
(`tests/test_paperless.py`) and the live client over the testenv's paperless-ngx
(`tests/live/test_paperless_client.py`) all run these.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from dataclasses import dataclass

import pytest

from autobook.pipeline.paperless import (
    Bill,
    PaperlessConfigurationError,
    PaperlessReader,
    SkipReason,
)

__all__ = ["ExpectedWorld", "assert_reader_contract"]

_DAY = datetime.timedelta(days=1)


@dataclass(frozen=True)
class ExpectedWorld:
    """The answers a reader must give.

    ``bills`` are all bills of ``bill_types`` (name to id) created from ``created_from``
    to ``created_to``, and ``skipped`` what that same query skips.
    """

    bill_types: Mapping[str, int]
    total_field: str
    created_from: datetime.date
    created_to: datetime.date
    bills: tuple[Bill, ...]
    skipped: Mapping[SkipReason, int]
    history_document: int
    history_actors: frozenset[str | None]
    allowed_types: tuple[str, ...]
    outside_allowed: int


def _by_id(bills: tuple[Bill, ...]) -> list[Bill]:
    return sorted(bills, key=lambda bill: bill.document_id)


def assert_reader_contract(
    reader: PaperlessReader, history_reader: PaperlessReader, world: ExpectedWorld
) -> None:
    """``history_reader`` may be another user's: paperless restricts who reads history."""
    names = tuple(world.bill_types)

    def query(
        types: tuple[str, ...], first: datetime.date, last: datetime.date
    ) -> tuple[Bill, ...]:
        found = reader.bills(
            document_types=types,
            created_from=first,
            created_to=last,
            total_field=world.total_field,
        )
        return found.bills

    # The same records and the same skip counts.
    result = reader.bills(
        document_types=names,
        created_from=world.created_from,
        created_to=world.created_to,
        total_field=world.total_field,
    )
    assert _by_id(result.bills) == _by_id(world.bills)
    assert dict(result.skipped) == dict(world.skipped)

    # Both date bounds are inclusive: one day alone finds that day's bills, and the day
    # on either side of them does not.
    for day in sorted({bill.created for bill in world.bills}):
        on_day = tuple(bill for bill in world.bills if bill.created == day)
        assert _by_id(query(names, day, day)) == _by_id(on_day)
        assert not set(query(names, world.created_from, day - _DAY)) & set(on_day)
        assert not set(query(names, day + _DAY, world.created_to)) & set(on_day)

    # Type filtering.
    for name, type_id in world.bill_types.items():
        of_type = tuple(bill for bill in world.bills if bill.document_type_id == type_id)
        assert of_type, "the world has no bill of this type, so it proves nothing"
        assert _by_id(query((name,), world.created_from, world.created_to)) == _by_id(of_type)

    # An unknown name is an error, never an empty answer.
    with pytest.raises(PaperlessConfigurationError):
        query((*names, "Gibtsnicht"), world.created_from, world.created_to)
    with pytest.raises(PaperlessConfigurationError):
        reader.bills(
            document_types=names,
            created_from=world.created_from,
            created_to=world.created_to,
            total_field="Gibtsnicht",
        )
    with pytest.raises(PaperlessConfigurationError):
        reader.count_outside_types(("Gibtsnicht",))

    # History actors.
    entries = history_reader.history(world.history_document)
    assert {entry.actor for entry in entries} == world.history_actors
    assert all(entry.timestamp.tzinfo is not None for entry in entries)

    # The visibility probe.
    assert reader.count_outside_types(world.allowed_types) == world.outside_allowed
