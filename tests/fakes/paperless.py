"""An in-memory `PaperlessReader` over synthetic documents. No network.

It keeps the live client's contract: the same filtering with inclusive date bounds,
the same skip reasons (it parses totals with the client's own `parse_total`; a document
whose `original_checksum` is empty stands for one with malformed metadata), history and
probe semantics, and the same errors. `tests/fakes/paperless_contract.py` holds the
assertions both are checked against.
"""

from __future__ import annotations

import datetime
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING

from autobook.pipeline.paperless import (
    AuditLogDisabledError,
    Bill,
    BillQueryResult,
    HistoryEntry,
    PaperlessConfigurationError,
    PaperlessReader,
    PaperlessRefusedError,
    SkipReason,
    parse_total,
)
from tests.fakes.paperless_world import CUSTOM_FIELDS, DOCUMENT_TYPES, SyntheticDocument

__all__ = ["FakePaperless", "SyntheticDocument"]


class FakePaperless:
    """paperless as one user sees it: ``documents`` are the visible ones.

    ``document_types`` maps each visible type name to its id, and ``custom_fields`` each
    field name to ``(id, data type)``. With ``audit_log_enabled=False`` every history
    call fails as it does on such an instance.
    """

    def __init__(
        self,
        documents: Iterable[SyntheticDocument],
        *,
        document_types: Mapping[str, int] = DOCUMENT_TYPES,
        custom_fields: Mapping[str, tuple[int, str]] = CUSTOM_FIELDS,
        audit_log_enabled: bool = True,
    ) -> None:
        self._documents = {document.id: document for document in documents}
        self._types = {name.casefold(): number for name, number in document_types.items()}
        self._fields = {
            name.casefold(): (name, kind) for name, (_, kind) in custom_fields.items()
        }
        self._audit_log_enabled = audit_log_enabled

    def bills(
        self,
        *,
        document_types: Collection[str],
        created_from: datetime.date,
        created_to: datetime.date,
        total_field: str,
    ) -> BillQueryResult:
        if not document_types:
            raise PaperlessConfigurationError("no bill document type was named")
        type_ids = self._type_ids(document_types, "document_types")
        field_name = self._monetary_field(total_field)
        bills: list[Bill] = []
        skipped: Counter[SkipReason] = Counter()
        for number, document in sorted(self._documents.items()):
            type_id = document.document_type
            if type_id is None or type_id not in type_ids:
                continue
            if not created_from <= document.created <= created_to:
                continue
            total = parse_total(document.amounts.get(field_name))
            if isinstance(total, SkipReason):
                skipped[total] += 1
                continue
            if not document.original_checksum:
                # By value: the module still imports where the reason does not exist.
                skipped[SkipReason("malformed_metadata")] += 1
                continue
            bills.append(
                Bill(
                    document_id=number,
                    total_cents=total[0],
                    currency=total[1],
                    created=document.created,
                    correspondent_id=document.correspondent,
                    document_type_id=type_id,
                    tag_ids=document.tags,
                    original_checksum=document.original_checksum,
                )
            )
        return BillQueryResult(bills=tuple(bills), skipped=dict(skipped))

    def history(self, document_id: int) -> tuple[HistoryEntry, ...]:
        if not self._audit_log_enabled:
            raise AuditLogDisabledError(
                "paperless keeps no history: PAPERLESS_AUDIT_LOG_ENABLED is off"
            )
        document = self._documents.get(document_id)
        if document is None:
            raise PaperlessRefusedError(404)
        if not document.history_allowed:
            raise PaperlessRefusedError(403)
        return tuple(
            HistoryEntry(timestamp=datetime.datetime.fromisoformat(when), actor=actor)
            for when, actor in document.history
        )

    def count_outside_types(self, allowed_types: Collection[str]) -> int:
        allowed = self._type_ids(allowed_types, "allowed_types")
        return sum(
            document.document_type is None or document.document_type not in allowed
            for document in self._documents.values()
        )

    def _type_ids(self, names: Collection[str], argument: str) -> set[int]:
        ids = set()
        for position, name in enumerate(names):
            if name.casefold() not in self._types:
                raise PaperlessConfigurationError(
                    f"{argument}[{position}]: no such document type is visible"
                )
            ids.add(self._types[name.casefold()])
        return ids

    def _monetary_field(self, name: str) -> str:
        found = self._fields.get(name.casefold())
        if found is None or found[1] != "monetary":
            raise PaperlessConfigurationError("total_field: no such monetary custom field")
        return found[0]


if TYPE_CHECKING:

    def _is_a_paperless_reader(fake: FakePaperless) -> PaperlessReader:
        return fake  # mypy strict checks here that the fake matches the protocol
