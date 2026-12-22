"""Bill matcher — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*Bill matcher*),
`06-runtime-view.md` section 6.4, and proposal 0002 sections 4.2, 4.3 and 5.3.

It pairs a batch's bank rows with the bills paperless holds, for the whole batch at
once, so that whether a row is linked depends on the rows and the bills as sets and
never on their order. A link is evidence, never a booking decision: a
:class:`BillMatch` carries the row's key and the three ``doc_*`` fields, and nothing
that could change an amount, a date, an account or a posting.

The matcher sees only the bills its two queries return, each as it was returned. Among
those, a duplicate, a copy edited apart from its twin, a document returned in two forms
because it changed while it was read, a missing correspondent or a second candidate can
only make a row fail to link, never pick a bill for it. What the read does not return,
it cannot see: a copy or a competing bill that neither query returned (because it was
skipped, deleted, retyped or out of the range), or a change between the two queries to
a document only one of them returned. ch.5 names the residuals this leaves. Because the
amount must be exactly equal, a misread total usually matches nothing (proposal 0002
section 4.2); but the matcher cannot tell it from a true total, so where it happens to
fit another row by every rule, it links there.

:func:`match_bills` is the pure part. :func:`read_and_match_bills` reads a batch's
bills through a :class:`~autobook.pipeline.paperless.PaperlessReader` and calls it.
The linkage backtest (:func:`~autobook.pipeline.trial.linkage`) calls it once for all its
rows, then matches each month on what that read returned (:func:`forms_in_range`);
staging (build step 3), which records the links, does not exist yet.

Errors name the field, never a merchant token, a row key or a configured name: those
are personal data (ch.8 section 8.5).

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import datetime
from collections import Counter
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal, NoReturn

from autobook.contracts import Sign
from autobook.pipeline.paperless import Bill, PaperlessReader, SkipReason

__all__ = [
    "BankRow",
    "BillForm",
    "BillKind",
    "BillMatch",
    "BillMatchError",
    "BillMatchReport",
    "BillMatching",
    "DocMatch",
    "MatchConfig",
    "forms_in_range",
    "match_bills",
    "read_and_match_bills",
]

# Which of the two queries returned a bill: `Bill` carries its type's ID, not its name.
BillKind = Literal["bill", "credit_note"]
DocMatch = Literal["linked", "weak", "ambiguous", "none"]
_Fit = Literal["strong", "weak"]

_SIGNS: Final[tuple[str, ...]] = ("out", "in")
_KINDS: Final[tuple[str, ...]] = ("bill", "credit_note")
# A bill is paid out of the account, a credit note into it (proposal 0002 section 4.2).
_KIND_FOR_SIGN: Final[Mapping[str, BillKind]] = MappingProxyType(
    {"out": "bill", "in": "credit_note"}
)
_FIRST_DAY: Final = datetime.date.min.toordinal()
_LAST_DAY: Final = datetime.date.max.toordinal()


class BillMatchError(ValueError):
    """A row, the configuration, a bill form or a linked ID was not accepted."""


def _fail(where: str, message: str) -> NoReturn:
    raise BillMatchError(f"{where}: {message}")


# Field checks compare exact types, as the classifier's do: a `str` or `int` subclass can
# define its own `__eq__` and pass an equality or membership test, and `bool` is an `int`.
# The checked value is typed `object` so the check is not dead code to the type checker.


def _integer(value: object, where: str, *, minimum: int) -> None:
    if type(value) is not int:
        _fail(where, f"expected an integer, got {type(value).__name__}")
    if value < minimum:
        _fail(where, f"must be at least {minimum}")


def _text(value: object, where: str, *, non_empty: bool) -> None:
    if type(value) is not str:
        _fail(where, f"expected a string, got {type(value).__name__}")
    if non_empty and not value:
        _fail(where, "must not be empty")


def _choice(value: object, where: str, allowed: tuple[str, ...]) -> None:
    if type(value) is not str or value not in allowed:
        _fail(where, f"expected one of {list(allowed)}")


def _type_names(value: object, where: str, *, non_empty: bool) -> None:
    if type(value) is not tuple or (non_empty and not value):
        kind = "a non-empty tuple" if non_empty else "a tuple"
        _fail(where, f"expected {kind} of document type names")
    for position, name in enumerate(value):
        _text(name, f"{where}[{position}]", non_empty=True)


def _associations(value: object) -> None:
    if not isinstance(value, Mapping):
        _fail("associations", f"expected a mapping, got {type(value).__name__}")
    for correspondent, tokens in value.items():
        if type(correspondent) is not int:
            _fail("associations", "a correspondent ID is not an integer")
        if type(tokens) is not frozenset or not all(
            type(token) is str and token for token in tokens
        ):
            _fail("associations", "expected a frozenset of non-empty tokens per correspondent")


# --- records ----------------------------------------------------------------------


@dataclass(frozen=True)
class BankRow:
    """One bank row of the batch, as the matcher sees it.

    ``key`` is opaque, hashable and unique within the batch; it comes back on the row's
    :class:`BillMatch`. ``amount_cents`` is the magnitude and ``sign`` the direction, as
    in the contracts: ``"out"`` leaves the account, ``"in"`` enters it. ``token`` is the
    normalised merchant token.
    """

    key: Hashable
    amount_cents: int
    sign: Sign
    currency: str
    post_date: datetime.date
    token: str

    def __post_init__(self) -> None:
        _check_row(self)


def _hashable(value: object) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _check_row(row: BankRow) -> None:
    # A module function, not a method, as in the classifier: the matcher runs it again on
    # every row (one built around the constructor must still be refused), and a subclass
    # cannot override it.
    if not _hashable(row.key):
        _fail("key", f"expected a hashable value, got {type(row.key).__name__}")
    _integer(row.amount_cents, "amount_cents", minimum=1)
    _choice(row.sign, "sign", _SIGNS)
    _text(row.currency, "currency", non_empty=True)
    # datetime is a subclass of date.
    if type(row.post_date) is not datetime.date:
        _fail("post_date", f"expected a date, got {type(row.post_date).__name__}")
    _text(row.token, "token", non_empty=False)


@dataclass(frozen=True)
class MatchConfig:
    """The matcher's configuration. Every field is required; none has a default.

    The window is ``created - before_days <= post_date <= created + after_days``, both
    ends included; its values come from D2's measurements (proposal 0002 section 4.2).
    ``bill_types`` and ``credit_note_types`` name paperless document types and must be
    disjoint, ignoring case as paperless does. There is at least one bill type;
    ``credit_note_types`` is empty where paperless has no type for credit notes, and then
    no row that enters the account finds a bill. ``total_field`` names the monetary custom
    field. ``associations`` maps a paperless correspondent ID to the merchant tokens
    confirmed for it (proposal 0002 section 4.4): it is keyed by ID, so no correspondent
    name reaches the matcher (ch.8 section 8.5). It is copied when the configuration is
    built, so a later change to the caller's mapping does not reach it.
    """

    before_days: int
    after_days: int
    bill_types: tuple[str, ...]
    credit_note_types: tuple[str, ...]
    total_field: str
    associations: Mapping[int, frozenset[str]]

    def __post_init__(self) -> None:
        _check_config(self)
        object.__setattr__(self, "associations", MappingProxyType(dict(self.associations)))


def _check_config(config: MatchConfig) -> None:
    # The matchers run it again, so a configuration of another type is refused too.
    if type(config) is not MatchConfig:
        _fail("config", f"expected a MatchConfig, got {type(config).__name__}")
    _integer(config.before_days, "before_days", minimum=0)
    _integer(config.after_days, "after_days", minimum=0)
    _type_names(config.bill_types, "bill_types", non_empty=True)
    _type_names(config.credit_note_types, "credit_note_types", non_empty=False)
    bill_types = {name.casefold() for name in config.bill_types}
    for position, name in enumerate(config.credit_note_types):
        # paperless resolves a type name ignoring case, so this is the same type.
        if name.casefold() in bill_types:
            _fail(
                f"credit_note_types[{position}]", "is also a bill type; they must be disjoint"
            )
    _text(config.total_field, "total_field", non_empty=True)
    _associations(config.associations)


@dataclass(frozen=True)
class BillForm:
    """A bill as one query returned it: the full record, and the kind of that query."""

    bill: Bill
    kind: BillKind

    def __post_init__(self) -> None:
        _check_form(self)


def _check_form(form: BillForm) -> None:
    if type(form.bill) is not Bill:
        _fail("bill", f"expected a Bill, got {type(form.bill).__name__}")
    _choice(form.kind, "kind", _KINDS)


@dataclass(frozen=True)
class BillMatch:
    """What the matcher found for one row: the row's key and the three ``doc_*`` fields.

    ``doc_id`` is the invoice's lowest document ID for ``linked`` and ``weak``, and None
    otherwise. Only ``linked`` is a link: a ``weak`` row's ``doc_id`` names the document
    for the review file's hint line and is never input to a rule. ``doc_candidates``
    counts the row's candidate invoices.
    """

    key: Hashable
    doc_match: DocMatch
    doc_id: int | None
    doc_candidates: int


@dataclass(frozen=True)
class BillMatching:
    """What :func:`match_bills` found for a batch.

    ``matches`` holds one :class:`BillMatch` per row, in the order of the rows.
    ``duplicates_dropped`` is the number of distinct document IDs given, minus the number
    of invoices they form. ``conflicts`` counts the conflicting invoices, consumed ones
    included. ``bills`` holds the lowest-ID bill of every consistent, unconsumed invoice,
    by document ID.
    """

    matches: tuple[BillMatch, ...]
    duplicates_dropped: int
    conflicts: int
    bills: tuple[Bill, ...]


@dataclass(frozen=True)
class BillMatchReport:
    """What :func:`read_and_match_bills` found: :class:`BillMatching`, and the skips.

    ``skipped`` is the reader's count of skipped documents by reason, summed over both
    queries. ``forms`` is everything the two queries returned, for a caller that matches
    parts of the batch on the same read (:func:`forms_in_range`). The two can overlap: a
    document retyped between the queries can be skipped by one and returned by the other.
    One that both skip is counted twice.
    """

    matches: tuple[BillMatch, ...]
    skipped: Mapping[SkipReason, int]
    duplicates_dropped: int
    conflicts: int
    bills: tuple[Bill, ...]
    forms: tuple[BillForm, ...]


# --- invoices (rule 1) ------------------------------------------------------------


@dataclass(frozen=True)
class _Invoice:
    """The documents that are copies of one bill, with every form they came back in."""

    document_ids: tuple[int, ...]  # ascending, so the first one represents the invoice
    forms: frozenset[BillForm]
    conflicting: bool
    consumed: bool
    representative: Bill | None  # the lowest-ID document's bill; None when conflicting


def _terms(form: BillForm) -> tuple[object, ...]:
    """What the copies of one invoice must agree on: neither the tags nor the type ID."""
    bill = form.bill
    return (bill.total_cents, bill.currency, bill.created, bill.correspondent_id, form.kind)


def _invoices(forms: tuple[BillForm, ...], linked: frozenset[int]) -> tuple[_Invoice, ...]:
    """The bills grouped into invoices, in ascending order of their lowest document ID.

    Two documents are one invoice when they share an ``original_checksum`` or a document
    ID, transitively: a document returned with two checksums joins both groups.
    """
    forms_of: dict[int, set[BillForm]] = {}
    documents_with: dict[str, set[int]] = {}
    for form in forms:
        forms_of.setdefault(form.bill.document_id, set()).add(form)
        documents_with.setdefault(form.bill.original_checksum, set()).add(form.bill.document_id)
    invoices: list[_Invoice] = []
    grouped: set[int] = set()
    for start in sorted(forms_of):
        if start in grouped:
            continue
        members = {start}
        pending = [start]
        while pending:
            for form in forms_of[pending.pop()]:
                found = documents_with[form.bill.original_checksum] - members
                members |= found
                pending.extend(found)
        grouped |= members
        invoices.append(_invoice(tuple(sorted(members)), forms_of, linked))
    return tuple(invoices)


def _invoice(
    document_ids: tuple[int, ...], forms_of: Mapping[int, set[BillForm]], linked: frozenset[int]
) -> _Invoice:
    forms = frozenset(form for document_id in document_ids for form in forms_of[document_id])
    # A document in more than one form came back from both queries, or as two different
    # records: it changed while it was read. Copies that disagree are not one bill.
    conflicting = any(len(forms_of[document_id]) > 1 for document_id in document_ids) or (
        len({_terms(form) for form in forms}) > 1
    )
    representative = None
    if not conflicting:
        # Consistent, so the lowest-ID document came back in exactly one form.
        (form,) = forms_of[document_ids[0]]
        representative = form.bill
    return _Invoice(
        document_ids=document_ids,
        forms=forms,
        conflicting=conflicting,
        consumed=not linked.isdisjoint(document_ids),
        representative=representative,
    )


# --- candidates and pairs (rules 2 to 6) ------------------------------------------


def _fit(
    token: str, correspondent_id: int | None, associations: Mapping[int, frozenset[str]]
) -> _Fit | None:
    """How a bill's correspondent fits a row's merchant token; None if it does not."""
    confirmed = None if correspondent_id is None else associations.get(correspondent_id)
    if not confirmed:
        # No correspondent, or none of its associations is confirmed (an empty set is none).
        return "weak"
    return "strong" if token in confirmed else None


def _in_window(post_date: datetime.date, created: datetime.date, config: MatchConfig) -> bool:
    # On ordinals: `created - before_days` overflows near either end of the date range.
    day = created.toordinal()
    return day - config.before_days <= post_date.toordinal() <= day + config.after_days


def _candidates(
    rows: tuple[BankRow, ...], invoices: tuple[_Invoice, ...], config: MatchConfig
) -> list[dict[int, _Fit]]:
    """For every row, its candidate invoices (by position) and how each one fits it.

    An invoice is a candidate when any one of its forms has the row's currency, exactly
    its amount and the kind its sign takes, is in the window and has a compatible
    correspondent. A consumed consistent invoice is no candidate: whichever copy carried
    the earlier link, the invoice is used. A consumed conflicting one stays, since
    dropping it could leave another row with a single candidate.
    """
    forms_for: dict[tuple[int, str, str], list[tuple[int, Bill]]] = {}
    for position, invoice in enumerate(invoices):
        if invoice.consumed and not invoice.conflicting:
            continue
        for form in invoice.forms:
            terms = (form.bill.total_cents, form.bill.currency, form.kind)
            forms_for.setdefault(terms, []).append((position, form.bill))
    found: list[dict[int, _Fit]] = []
    for row in rows:
        fits: dict[int, _Fit] = {}
        for position, bill in forms_for.get(
            (row.amount_cents, row.currency, _KIND_FOR_SIGN[row.sign]), []
        ):
            fit = _fit(row.token, bill.correspondent_id, config.associations)
            if fit is not None and _in_window(row.post_date, bill.created, config):
                # Every form of a consistent invoice fits alike; a conflicting one never
                # pairs, so which of its forms is kept here does not matter.
                fits[position] = fit
        found.append(fits)
    return found


def _pairs(
    rows: tuple[BankRow, ...], invoices: tuple[_Invoice, ...], candidates: list[dict[int, _Fit]]
) -> tuple[BillMatch, ...]:
    """A row pairs with its one candidate if no other row has it and it is consistent."""
    claims = Counter(position for fits in candidates for position in fits)
    matches: list[BillMatch] = []
    for row, fits in zip(rows, candidates, strict=True):
        if len(fits) == 1:
            ((position, fit),) = fits.items()
            invoice = invoices[position]
            if claims[position] == 1 and not invoice.conflicting:
                matches.append(
                    BillMatch(
                        key=row.key,
                        doc_match="linked" if fit == "strong" else "weak",
                        doc_id=invoice.document_ids[0],
                        doc_candidates=1,
                    )
                )
                continue
        matches.append(
            BillMatch(
                key=row.key,
                doc_match="ambiguous" if fits else "none",
                doc_id=None,
                doc_candidates=len(fits),
            )
        )
    return tuple(matches)


# --- the batch --------------------------------------------------------------------


def _batch(rows: Iterable[BankRow]) -> tuple[BankRow, ...]:
    batch = tuple(rows)
    for position, row in enumerate(batch):
        if type(row) is not BankRow:
            _fail(f"rows[{position}]", f"expected a BankRow, got {type(row).__name__}")
        try:
            _check_row(row)
        except BillMatchError as error:
            raise BillMatchError(f"rows[{position}].{error}") from None
    if len({row.key for row in batch}) != len(batch):
        _fail("rows", "two rows have the same key")
    return batch


def _forms(forms: Iterable[BillForm]) -> tuple[BillForm, ...]:
    given = tuple(forms)
    for position, form in enumerate(given):
        if type(form) is not BillForm:
            _fail(f"forms[{position}]", f"expected a BillForm, got {type(form).__name__}")
        try:
            _check_form(form)
        except BillMatchError as error:
            raise BillMatchError(f"forms[{position}].{error}") from None
    return given


def _linked(already_linked: Iterable[int]) -> frozenset[int]:
    linked = tuple(already_linked)
    for document_id in linked:
        if type(document_id) is not int:
            _fail("already_linked", f"expected document IDs, got {type(document_id).__name__}")
    return frozenset(linked)


def _created_range(
    rows: tuple[BankRow, ...], config: MatchConfig
) -> tuple[datetime.date, datetime.date]:
    """The ``created`` dates a candidate of some row can have, both ends included.

    The window turned around: ``post_date - after_days <= created <= post_date +
    before_days``. Computed on ordinals and clamped to the calendar, so a row near either
    end of the date range cannot make the range overflow and abort the batch.
    """
    first = min(row.post_date for row in rows).toordinal() - config.after_days
    last = max(row.post_date for row in rows).toordinal() + config.before_days
    return (
        datetime.date.fromordinal(max(first, _FIRST_DAY)),
        datetime.date.fromordinal(min(last, _LAST_DAY)),
    )


def forms_in_range(
    rows: Iterable[BankRow], forms: Iterable[BillForm], *, config: MatchConfig
) -> tuple[BillForm, ...]:
    """The ``forms`` that a read for ``rows`` alone would have returned.

    ``forms`` come from one read for a batch that holds ``rows``, so its range includes
    theirs. The rest is left out because it can change a match: a copy created outside the
    range can make an invoice conflict.
    """
    batch = _batch(rows)
    _check_config(config)
    given = _forms(forms)
    if not batch:
        return ()
    first, last = _created_range(batch, config)
    return tuple(form for form in given if first <= form.bill.created <= last)


def match_bills(
    rows: Iterable[BankRow],
    forms: Iterable[BillForm],
    *,
    config: MatchConfig,
    already_linked: Iterable[int],
) -> BillMatching:
    """Pair a batch's rows with its bills, by the rules of ch.5 *Bill matcher*. No I/O.

    ``forms`` are the bills, each with the kind of the query that returned it.
    ``already_linked`` holds the IDs of the bills that earlier batches linked. The
    result holds one :class:`BillMatch` per row, in the order of ``rows``; it depends on
    the rows and the forms as sets, not on their order.
    """
    batch = _batch(rows)
    _check_config(config)
    given = _forms(forms)
    invoices = _invoices(given, _linked(already_linked))
    matches = _pairs(batch, invoices, _candidates(batch, invoices, config))
    return BillMatching(
        matches=matches,
        duplicates_dropped=len({form.bill.document_id for form in given}) - len(invoices),
        conflicts=sum(invoice.conflicting for invoice in invoices),
        bills=tuple(
            sorted(
                (
                    invoice.representative
                    for invoice in invoices
                    if invoice.representative is not None and not invoice.consumed
                ),
                key=lambda bill: bill.document_id,
            )
        ),
    )


def read_and_match_bills(
    reader: PaperlessReader,
    rows: Iterable[BankRow],
    *,
    config: MatchConfig,
    already_linked: Iterable[int],
) -> BillMatchReport:
    """Read a batch's bills through ``reader``, then :func:`match_bills` them.

    Two queries per batch, bills first: the bill types, then the credit-note types, each
    for the ``created`` range a candidate of some row can have. A bill's kind is the
    query that returned it. With no credit-note type there is no second query. An empty
    batch asks nothing. Errors from the reader propagate unchanged.
    """
    batch = _batch(rows)
    _check_config(config)
    linked = _linked(already_linked)
    queries: tuple[tuple[BillKind, tuple[str, ...]], ...] = (
        ("bill", config.bill_types),
        ("credit_note", config.credit_note_types),
    )
    forms: list[BillForm] = []
    skipped: Counter[SkipReason] = Counter()
    if batch:
        created_from, created_to = _created_range(batch, config)
        for kind, document_types in queries:
            if not document_types:
                continue  # the reader refuses an empty list rather than ask for all
            result = reader.bills(
                document_types=document_types,
                created_from=created_from,
                created_to=created_to,
                total_field=config.total_field,
            )
            forms.extend(BillForm(bill=bill, kind=kind) for bill in result.bills)
            skipped.update(result.skipped)
    matching = match_bills(batch, forms, config=config, already_linked=linked)
    return BillMatchReport(
        matches=matching.matches,
        skipped=MappingProxyType(dict(skipped)),
        duplicates_dropped=matching.duplicates_dropped,
        conflicts=matching.conflicts,
        bills=matching.bills,
        forms=tuple(forms),
    )
