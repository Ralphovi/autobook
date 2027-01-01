"""Staging store — building block of ch.5 section 5.1.

Design: `docs/design/architecture/05-building-block-view.md` (*Staging store*) and
proposal 0005 section 11.

Its own top-level block, not part of the pipeline, because both the pipeline and the
ledger package use it: the pipeline writes its decisions to it, and the ledger
package's writer records there what it applied and what undo may remove (proposal 0005
section 10; designed only). **Standard library only, and never `beancount`.**

What is built: the SQLite store at ``$XDG_DATA_HOME/autobook/staging.sqlite3``
(``~/.local/share/…`` without it), ``PRAGMA user_version = 7``, with every table and
column of section 11, the FX-leg gate's two columns of ``proposals``, the owned file the
store belongs to, and the records of the mined rules: ``rule_acceptances`` and
``rule_rejections`` (version 3), which ``rules accept`` writes and ``trial mine`` reads,
and ``rule_corrections`` with the two columns version 4 adds to ``rule_acceptances``: how
many corrections review recorded against each rule, and how many each acceptance saw
(proposal 0004 section 4, "Rules go stale"). ``propose`` writes ``statements``,
``statement_lines``, ``proposals`` and ``correction_holds``, and writes what it proposes
for the pending proposals, matches included (:class:`ProposalColumns`), ``review-file``
writes ``reviews``, and ``decide`` writes a proposal's decision columns
(:class:`DecisionColumns`) and, in the same transaction, counts each correction against a
rule. A ``pending`` row whose ``human_correction`` saves a destination has a **kept edit**,
an account or a split the user typed (:func:`load_saved`): ``propose`` proposes the row with
it, and takes out of the record what no kept edit needs any more. Before that, ``propose``
makes every ``skipped`` proposal ``pending`` again (:meth:`Store.return_skipped`), so that a
skipped row returns with the account typed over it. The correlator's pairing pass, which
``propose`` runs, rewrites ``transfers_pending`` whole
(:meth:`Store.replace_reservations`). ``clearing_accounts``, ``operations`` and
``preimages`` are created empty and nothing writes them yet. An older store is upgraded in
place: columns and tables are added, and no row is dropped or changed, but by one step.
Version 7 makes every ``rejected`` proposal ``skipped``, once: only ``decide``'s ``x`` had
written ``rejected``, and no bank line is rejected there any more (proposal 0005 section
11.2). :func:`open_store` upgrades as it opens.
``rules accept`` opens with :func:`open_as_is` and upgrades inside its own transaction
(:meth:`Store.upgrade`), so that a call that records nothing leaves the store at the
version it had. ``decide`` and ``trial mine`` open with :func:`open_current`, which creates
and upgrades nothing: version 2 holds everything of a review, and a version 1 store holds
no review to decide and no rejection. ``decide`` refuses, on a store older than version 4,
a decision that would record a correction against a rule, which it could not count
(:attr:`Store.counts_corrections`). The directory is mode 0700 and the file 0600; a
store with group or other permissions, another owner, or an unknown schema version is
refused (:class:`StoreError`). The PostgreSQL URI is not built.

**One store per owned file** (proposal 0005 section 11.1). There is one default store per
user, whatever ledger a configuration names. ``owned_file`` (version 5) records which
owned file a store belongs to: the first ``propose`` that commits binds it
(:meth:`Store.bind_owned_file`), and ``propose`` and ``decide`` then refuse a configuration
that names another. A store with no record is unbound, and ``decide`` neither refuses nor
binds it. The record is a property of the store, not data about a statement: nothing that
removes a statement's rows may remove it. It is the interim until ``autobook init`` (#38)
binds the two by the store's UUID, and it has limits:

* The first ``propose`` decides which ledger an existing store belongs to. A store that
  already mixes two ledgers is not detected.
* A moved owned file has a new path, so the store refuses it until ``init`` exists.
  Pointing the configuration back at the old path works.
* Only one direction is checked, one store with two owned files. Two stores used for one
  owned file need the UUID in the owned file (#38).
* An owned path that is itself a symbolic link is known by the link's own path: the link
  and its target count as two owned files, and pointing the link elsewhere is not noticed
  (#110).
* ``decide`` on an unbound store cannot check anything.
* ``review-file`` with no pending row reads no configuration and checks nothing.

:func:`pending_queue` and :func:`status_counts` leave out rows dispositioned
``out_of_scope`` (proposal 0005 section 8).

**One transaction per call** (D4 of the admission work, until the writer lock of #38):
:meth:`Store.transaction` starts ``BEGIN IMMEDIATE`` before the first read and commits
once at the end; an exception rolls everything back, so a call that fails leaves the
store as it found it. Nothing here commits on its own.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import secrets
import sqlite3
import stat
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import astuple, dataclass, field, replace
from pathlib import Path
from typing import Any, Final, Literal

__all__ = [
    "SCHEMA_VERSION",
    "BalanceCheck",
    "DecisionColumns",
    "PendingProposal",
    "ProposalColumns",
    "ProposalRecord",
    "Reservation",
    "ReviewRecord",
    "RuleRecord",
    "StatementRow",
    "Store",
    "StoreError",
    "UnclassifiedProposal",
    "default_path",
    "dump_fx_gate",
    "dump_splits",
    "holds_typed",
    "load_correction",
    "load_fx_gate",
    "load_not_open",
    "load_saved",
    "load_splits",
    "new_proposal_id",
    "new_ulid",
    "open_as_is",
    "open_current",
    "open_store",
    "out_of_scope_count",
    "pending_queue",
    "status_counts",
]

SCHEMA_VERSION: Final = 7

# Version 1. A new store is made as version 1 and then upgraded, so a new store and an
# upgraded one have the same schema.
_SCHEMA_1: Final = """
CREATE TABLE statements (
    checksum TEXT PRIMARY KEY,
    source_account TEXT,
    producer TEXT,
    original_checksum TEXT,
    period_start TEXT,
    period_end TEXT,
    periodless INTEGER,
    coverage_start TEXT,
    opening_balance INTEGER,
    closing_balance INTEGER,
    balance_currency TEXT,
    closing_balance_date TEXT,
    ofx_identity TEXT,
    statement_currency TEXT,
    status TEXT NOT NULL CHECK (status IN ('admitted', 'rejected')),
    reason TEXT,
    admitted_ts TEXT,
    balance_check TEXT CHECK (balance_check IN ('passed', 'not_possible')),
    balance_check_reason TEXT,
    balance_anchor TEXT
);
CREATE INDEX statements_original ON statements (original_checksum);
CREATE TABLE proposals (
    source_account TEXT NOT NULL,
    line_key TEXT NOT NULL,
    statement_checksum TEXT NOT NULL,
    proposal_id TEXT NOT NULL UNIQUE,
    post_date TEXT NOT NULL,
    amount INTEGER NOT NULL,
    currency TEXT NOT NULL,
    name TEXT NOT NULL,
    raw_memo TEXT NOT NULL,
    status TEXT NOT NULL,
    ts TEXT NOT NULL,
    PRIMARY KEY (source_account, line_key)
);
CREATE TABLE statement_lines (
    statement_checksum TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    source_account TEXT NOT NULL,
    line_key TEXT NOT NULL,
    PRIMARY KEY (statement_checksum, ordinal)
);
CREATE TABLE correction_holds (
    hold_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('cash_correction', 'balance_conflict')),
    balance_checksums TEXT,
    ofx_identity TEXT,
    checksum TEXT NOT NULL,
    ts TEXT NOT NULL
);
"""

# Version 2: the rest of proposal 0005 section 11. Additive only. `statement_lines` gains
# `name` and `raw_memo` for what a statement says of a line staged before it, where that
# differs from the proposal's (NULL where it does not).
_SCHEMA_2: Final = """
ALTER TABLE statements ADD COLUMN assertion TEXT
    CHECK (assertion IN ('asserted', 'deferred'));
ALTER TABLE statements ADD COLUMN assertion_reason TEXT;
ALTER TABLE statements ADD COLUMN assertion_batch TEXT;
ALTER TABLE proposals ADD COLUMN normalised_memo TEXT;
ALTER TABLE proposals ADD COLUMN disposition TEXT
    CHECK (disposition IN
        ('create', 'create_split', 'match_existing', 'out_of_scope', 'queue'));
ALTER TABLE proposals ADD COLUMN queue_reason TEXT;
ALTER TABLE proposals ADD COLUMN proposed_account TEXT;
ALTER TABLE proposals ADD COLUMN confidence REAL;
ALTER TABLE proposals ADD COLUMN method TEXT CHECK (method IN ('rule', 'knn', 'llm'));
ALTER TABLE proposals ADD COLUMN approved_account TEXT;
ALTER TABLE proposals ADD COLUMN proposed_splits TEXT;
ALTER TABLE proposals ADD COLUMN approved_splits TEXT;
ALTER TABLE proposals ADD COLUMN rule_id TEXT;
ALTER TABLE proposals ADD COLUMN matched_entry TEXT;
ALTER TABLE proposals ADD COLUMN match_source TEXT
    CHECK (match_source IN ('search', 'rebound', 'chosen'));
ALTER TABLE proposals ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE proposals ADD COLUMN released_entry TEXT;
ALTER TABLE proposals ADD COLUMN applied_entry TEXT;
ALTER TABLE proposals ADD COLUMN applied_hash TEXT;
ALTER TABLE proposals ADD COLUMN batch TEXT;
ALTER TABLE proposals ADD COLUMN human_correction TEXT;
ALTER TABLE proposals ADD COLUMN classifier_version TEXT;
ALTER TABLE proposals ADD COLUMN normaliser_version TEXT;
ALTER TABLE statement_lines ADD COLUMN name TEXT;
ALTER TABLE statement_lines ADD COLUMN raw_memo TEXT;
CREATE TABLE clearing_accounts (
    account TEXT NOT NULL PRIMARY KEY,
    source_account TEXT NOT NULL,
    currency TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('active', 'retired'))
);
CREATE TABLE transfers_pending (
    counterpart_account TEXT NOT NULL,
    amount INTEGER NOT NULL,
    currency TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    proposal_id TEXT NOT NULL
);
CREATE TABLE reviews (
    review_id TEXT NOT NULL PRIMARY KEY,
    version_tuple TEXT,
    row_revisions TEXT,
    ts TEXT,
    gate_results TEXT,
    baselines TEXT
);
CREATE TABLE operations (
    operation_id TEXT NOT NULL PRIMARY KEY,
    batch TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('apply', 'undo')),
    committed_ts TEXT
);
CREATE TABLE preimages (
    path TEXT NOT NULL PRIMARY KEY,
    batch TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('apply', 'undo')),
    kind TEXT NOT NULL CHECK (kind IN ('before', 'rejected')),
    sha256 TEXT NOT NULL,
    kept_ts TEXT NOT NULL
);
"""

# Version 3: what `rules accept` records of the mined rules (proposal 0004 section 4).
# Additive only, so everything version 2 holds is where it was.
_SCHEMA_3: Final = """
CREATE TABLE rule_acceptances (
    sequence INTEGER PRIMARY KEY,
    rule_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    held_out_coverage INTEGER NOT NULL,
    held_out_correct INTEGER NOT NULL,
    min_precision TEXT NOT NULL,
    min_held_out INTEGER NOT NULL,
    mined_cutoff TEXT NOT NULL,
    accepted_ts TEXT NOT NULL
);
CREATE TABLE rule_rejections (
    candidate_id TEXT NOT NULL PRIMARY KEY,
    held_out_coverage INTEGER NOT NULL,
    held_out_correct INTEGER NOT NULL,
    rejected_ts TEXT NOT NULL
);
"""

# Version 4: how often review corrected each rule, and how often each acceptance saw it
# (proposal 0004 section 4, "Rules go stale"). Additive only: an acceptance version 3
# recorded saw none, for nothing could count one before this version.
# `corrections` only grows: a correction withdrawn is still counted.
_SCHEMA_4: Final = """
CREATE TABLE rule_corrections (
    rule_id TEXT NOT NULL PRIMARY KEY,
    corrections INTEGER NOT NULL
);
ALTER TABLE rule_acceptances ADD COLUMN corrections_baseline INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rule_acceptances ADD COLUMN suspended INTEGER NOT NULL DEFAULT 0
    CHECK (suspended IN (0, 1));
"""

# Version 5: the owned file the store belongs to (proposal 0005 section 11.1), at most one.
# Additive only: an older store gets the table empty, and so is unbound.
_SCHEMA_5: Final = """
CREATE TABLE owned_file (
    id INTEGER NOT NULL PRIMARY KEY CHECK (id = 1),
    path BLOB NOT NULL
);
"""

# Version 6: what the FX-leg gate found of a proposal (proposal 0005 section 7). `fx_gate` is
# the legs it holds, a JSON list: `[]` where it ran and held none, NULL where it never ran;
# and, marked, the accounts of a kept edit that are not open, which it did not judge.
# `match_held` is 1 where an entry in the ledger may be the row's line and only the user can
# say so, so that no create may stand beside it. Additive only: an older row has neither.
_SCHEMA_6: Final = """
ALTER TABLE proposals ADD COLUMN fx_gate TEXT;
ALTER TABLE proposals ADD COLUMN match_held INTEGER CHECK (match_held IN (0, 1));
"""

# Version 7: no column and no table; the one step that changes rows. Until it, only
# `decide`, on an `x` in a review file, wrote `rejected` on a proposal. A bank line ends in
# the ledger, so such a row becomes `skipped`, which the next `propose` returns to the review.
# A `chosen` match goes, as `s` clears it on an `approved` row; every other column stays.
# `rejected` written afterwards is `autobook resolve --reject`'s, and stays: a later version
# must not run this step on a store that has had it.
_SCHEMA_7: Final = """
UPDATE proposals SET status = 'skipped',
    matched_entry = CASE WHEN match_source IS 'chosen' THEN NULL ELSE matched_entry END,
    match_source = CASE WHEN match_source IS 'chosen' THEN NULL ELSE match_source END
    WHERE status = 'rejected';
"""

_SELECT: Final = (
    "SELECT checksum, source_account, status, reason, period_start, period_end,"
    " coverage_start, closing_balance, balance_currency, closing_balance_date,"
    " statement_currency, ofx_identity, original_checksum, periodless, balance_check,"
    " balance_check_reason, balance_anchor, opening_balance, producer FROM statements"
)
_BY_CHECKSUM: Final = _SELECT + " WHERE checksum = ?"
_ADMITTED_OF: Final = (
    _SELECT + " WHERE source_account = ? AND status = 'admitted' ORDER BY period_end, checksum"
)

_CROCKFORD: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_RANDOM_BITS: Final = 80
_BUSY_SECONDS: Final = 5.0
_REVIEW_VERSION: Final = 2  # the first version that holds a review
_RULE_RECORDS_VERSION: Final = 3  # the version that added the two tables
_RULE_CORRECTIONS_VERSION: Final = 4  # the version that counts corrections against a rule
_OWNED_FILE_VERSION: Final = 5  # the version that records the owned file
_FX_GATE_VERSION: Final = 6  # the version that records the FX-leg gate's results

# Both ways out, and no path: a `StoreError`'s text holds none.
_OTHER_OWNED_FILE: Final = (
    "the staging store belongs to another owned file; nothing was recorded. For another "
    "ledger, set XDG_DATA_HOME to a directory of its own, given as an absolute path (a "
    "relative value is ignored). If the owned file was moved or renamed, put it back at "
    "its old path: a new store would leave the pending rows and decisions behind"
)
_UNENCODABLE_OWNED_FILE: Final = (
    "the path of the owned file cannot be written in the file system's encoding; nothing "
    "was recorded. Run Autobook in a UTF-8 locale"
)


class StoreError(Exception):
    """The store cannot be used; the text is safe to show (it holds no path or value)."""


@dataclass(frozen=True)
class BalanceCheck:
    """How an admitted statement's balance check ended (proposal 0005 section 5,
    *Recording the check*): ``passed`` with the anchor's checksum and the opening, or
    ``not_possible`` with its reason. All None for a rejected statement."""

    check: str | None
    reason: str | None = None
    anchor: str | None = None
    opening: int | None = None  # integer cents


@dataclass(frozen=True)
class StatementRow:
    """A row of ``statements``, as read."""

    checksum: str
    source_account: str | None
    status: str
    reason: str | None
    period_start: datetime.date | None
    period_end: datetime.date | None
    coverage_start: datetime.date | None
    closing_balance: int | None
    balance_currency: str | None
    closing_balance_date: datetime.date | None
    statement_currency: str | None
    ofx_identity: str | None
    original_checksum: str | None
    periodless: bool  # the source's mode when it was admitted; False for a rejected one
    recorded: BalanceCheck
    producer: str | None  # the driver's producer string

    @property
    def coverage_end(self) -> datetime.date | None:
        """The last day it covers: the end of its period, or the date of its closing
        balance where that is earlier (proposal 0005 section 5)."""
        if self.period_end is None:
            return None
        if self.closing_balance_date is None:
            return self.period_end
        return min(self.period_end, self.closing_balance_date)


@dataclass(frozen=True)
class PendingProposal:
    """A row of the pending review queue."""

    source_account: str
    line_key: str
    proposal_id: str
    post_date: datetime.date
    amount: int  # integer cents
    currency: str
    name: str
    raw_memo: str
    disposition: str | None  # None until the line is dispositioned
    queue_reason: str | None
    revision: int
    proposed_account: str | None
    proposed_splits: str | None
    method: str | None
    confidence: float | None
    rule_id: str | None
    matched_entry: str | None = None
    fx_gate: str | None = None
    match_held: bool = False  # an entry waits for the user to confirm it as the row's
    match_source: str | None = None  # how `matched_entry` was found
    typed: bool = False  # the user has typed over the classifier's (`holds_typed`)


@dataclass(frozen=True)
class ProposalColumns:
    """The columns of a proposal that the disposition step writes (proposal 0005 sections
    6, 7, 8 and 11), as stored: accounts colon-form, ``proposed_splits`` JSON
    (:func:`dump_splits`). None is NULL. Of ``human_correction``, which a decision writes,
    the step only takes out what a row without a kept edit no longer needs."""

    disposition: str | None = None
    queue_reason: str | None = None
    proposed_account: str | None = None
    proposed_splits: str | None = None
    method: str | None = None
    rule_id: str | None = None
    confidence: float | None = None
    classifier_version: str | None = None
    normaliser_version: str | None = None
    matched_entry: str | None = None
    match_source: str | None = None
    fx_gate: str | None = None  # the legs the FX-leg gate holds (:func:`dump_fx_gate`)
    match_held: bool | None = None  # an entry waits for the user to confirm it as the row's
    human_correction: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class UnclassifiedProposal:
    """A pending proposal that classification may write: the line facts and what is
    stored of an earlier classification."""

    proposal_id: str
    source_account: str
    post_date: datetime.date
    amount: int  # integer cents
    currency: str
    raw_memo: str = field(repr=False)
    stored: ProposalColumns = field(repr=False)


@dataclass(frozen=True)
class DecisionColumns:
    """The columns of a proposal that a decision writes (proposal 0005 sections 8.2, 10.3
    and 11), as stored: accounts colon-form, ``approved_splits`` and ``human_correction``
    JSON."""

    status: str
    revision: int
    approved_account: str | None
    approved_splits: str | None
    human_correction: str | None
    matched_entry: str | None
    match_source: str | None
    applied_entry: str | None


@dataclass(frozen=True)
class ProposalRecord:
    """A proposal as `decide` reads it: the line facts, what was proposed and what has
    been decided. No memo and no name."""

    proposal_id: str
    source_account: str
    post_date: datetime.date
    amount: int  # integer cents
    currency: str
    proposed_account: str | None
    proposed_splits: str | None
    columns: DecisionColumns
    rule_id: str | None = None  # the rule that proposed it, where its method is `rule`
    match_held: bool = False  # no create may stand beside the entry that waits
    queue_reason: str | None = None


@dataclass(frozen=True)
class RuleRecord:
    """What the acceptance records of one rule say: how many there are; the count of
    corrections against the rule the first of them saw; and, as the latest recorded them,
    the count it saw, whether the rule's suspension stands and the bars it was held to.
    """

    acceptances: int
    baseline: int  # the rule's correction count at its latest acceptance
    suspended: bool  # the latest left the rule suspended (`rules accept` tells why)
    bars: tuple[str, int]  # the latest's: minimum precision (as written), held-out rows
    first_baseline: int  # the rule's correction count at its first acceptance


@dataclass(frozen=True)
class ReviewRecord:
    """A row of ``reviews``: each listed proposal's row ID and revision, the baselines
    shown (the review-file specification, R3) and the FX-leg gate's results shown."""

    row_revisions: dict[str, dict[str, Any]]
    baselines: dict[str, dict[str, Any]]
    gate_results: dict[str, list[dict[str, Any]]]


@dataclass(frozen=True)
class Reservation:
    """A row of ``transfers_pending``: the line that a transfer's kept side expects in
    another of the user's accounts (proposal 0005 section 7). The account is colon-form,
    and the amount has the sign that account's statement will show."""

    counterpart_account: str
    amount: int  # integer cents
    currency: str
    window_start: datetime.date
    window_end: datetime.date
    proposal_id: str  # of the side that is kept


# The statuses whose matched entry is a claim (proposal 0005 section 8.2): a skipped or
# rejected row claims nothing.
_CLAIMING: Final = ("pending", "approved", "unverified", "applied")
# Those in which the entry a row created is one: it has been written, or may have been.
_CREATED: Final = ("unverified", "applied")
# That the decision on a row, in one of these statuses or ``approved``, makes an entry of its
# own: the row has no match, but a create disposition or a saved destination. A review saves
# one on a queued row, or on one whose proposed match it overrode, and leaves the disposition
# as it was.
_CREATES: Final = (
    "matched_entry IS NULL AND (disposition IN ('create', 'create_split')"
    " OR approved_account IS NOT NULL OR approved_splits IS NOT NULL)"
)


def load_splits(text: str | None) -> tuple[tuple[tuple[str, ...], int], ...]:
    """The postings of ``proposed_splits`` or ``approved_splits``: each destination
    account's path and its amount in cents, with the ledger's sign. The stored form is
    ``[{"account": [...], "amount_cents": 1250}, ...]``. Empty for NULL and for a value
    that is not that form."""
    try:
        postings = [(p["account"], p["amount_cents"]) for p in json.loads(text or "[]")]
    except (ValueError, TypeError, KeyError):
        return ()
    for account, amount in postings:
        if type(account) is not list or not account or type(amount) is not int:
            return ()
        if not all(type(part) is str and part for part in account):
            return ()
    return tuple((tuple(account), amount) for account, amount in postings)


def dump_splits(postings: Iterable[tuple[tuple[str, ...], int]]) -> str:
    """The stored form :func:`load_splits` reads."""
    return json.dumps(
        [{"account": list(account), "amount_cents": amount} for account, amount in postings]
    )


def dump_fx_gate(
    legs: Iterable[tuple[tuple[str, ...], str, str]],
    not_open: Iterable[tuple[tuple[str, ...], str, str | None]] = (),
) -> str:
    """The stored form of ``fx_gate``, which :func:`load_fx_gate` reads: each leg's account
    path, currency and result. The same legs in the same order give the same text.

    ``not_open`` are the accounts of a kept edit that were not open, so that the gate did not
    judge them, each with the currency and the result it would have had there, or None. They
    are no legs: each is marked ``not_open``, and :func:`load_not_open` reads them."""
    held = [
        {"account": list(account), "currency": currency, "result": result}
        for account, currency, result in legs
    ]
    marked = [
        {"account": list(account), "currency": currency, "result": result, "not_open": True}
        for account, currency, result in not_open
    ]
    return json.dumps([*held, *marked])


def load_fx_gate(text: str | None) -> tuple[tuple[tuple[str, ...], str, str], ...]:
    """The legs of ``fx_gate``, those that the gate holds; empty for NULL.

    :raises ValueError: the value is not the form :func:`dump_fx_gate` writes. Where
        :func:`load_splits` reads such a value as no posting, this does not read it as "no
        leg is held".
    """
    return tuple(
        (account, currency, result)
        for account, currency, result, not_open in _fx_gate(text)
        if not not_open
    )


def load_not_open(text: str | None) -> tuple[tuple[tuple[str, ...], str, str | None], ...]:
    """The accounts of ``fx_gate`` that were not open (:func:`dump_fx_gate`); empty for NULL,
    and for a row that an earlier version staged, which did not record them.

    :raises ValueError: as :func:`load_fx_gate`.
    """
    return tuple(
        (account, currency, result)
        for account, currency, result, not_open in _fx_gate(text)
        if not_open
    )


def _fx_gate(text: str | None) -> list[tuple[tuple[str, ...], str, Any, bool]]:
    """Each account of ``fx_gate``, with its currency, its result and whether it is marked
    ``not_open``. Only then can the result be None."""
    try:
        stored = json.loads(text or "[]")
        found = [
            (each["account"], each["currency"], each["result"], each.get("not_open", False))
            for each in stored
        ]
    except (ValueError, TypeError, KeyError):
        raise ValueError("fx_gate is not a list of legs") from None
    sound = type(stored) is list and all(
        type(account) is list
        and account
        and all(type(part) is str for part in (*account, currency))
        and type(not_open) is bool
        and (type(result) is str or (not_open and result is None))
        for account, currency, result, not_open in found
    )
    if not sound:
        raise ValueError("fx_gate is not a list of legs")
    return [
        (tuple(account), currency, result, not_open)
        for account, currency, result, not_open in found
    ]


def _other_legs(stored: str | None, found: str | None) -> bool:
    """Whether the gate holds other legs in ``found`` than in ``stored``, or ``stored`` is a
    value that cannot be read."""
    try:
        return load_fx_gate(stored) != load_fx_gate(found)
    except ValueError:
        return True


def load_correction(text: str | None) -> dict[str, Any]:
    """The record of ``human_correction``; empty for NULL and for a value that is none."""
    try:
        record = json.loads(text or "{}")
    except ValueError:
        return {}
    return record if type(record) is dict else {}


def load_saved(
    text: str | None, member: Literal["saved", "proposed"] = "saved"
) -> tuple[str | None, str | None] | None:
    """The destination that ``member`` of ``human_correction`` holds, as
    ``proposed_account`` and ``proposed_splits`` hold one: the account, colon-form, or the
    split's stored form. None where it holds none. A ``pending`` row whose record holds a
    ``saved`` one has a kept edit."""
    saved = load_correction(text).get(member)
    if type(saved) is list and saved and all(type(part) is str for part in saved):
        return ":".join(saved), None
    postings = load_splits(json.dumps(saved))
    return (None, dump_splits(postings)) if postings else None


def holds_typed(account: str | None, splits: str | None, correction: str | None) -> bool:
    """Whether the user has typed over what the classifier proposed for a ``pending`` row,
    whose ``proposed_account`` and ``proposed_splits`` are given: it has a kept edit, or it
    has had one (``kept_edit``) and is still proposed with something else than the classifier
    had ``proposed``."""
    if load_saved(correction) is not None:
        return True
    before = load_saved(correction, "proposed") or (None, None)
    return "kept_edit" in load_correction(correction) and before != (account, splits)


def default_path() -> Path:
    """``$XDG_DATA_HOME/autobook/staging.sqlite3``; a relative value is invalid, ignored."""
    data = os.environ.get("XDG_DATA_HOME", "")
    base = Path(data) if data and os.path.isabs(data) else Path.home() / ".local" / "share"
    return base / "autobook" / "staging.sqlite3"


def open_store(path: Path | None = None) -> Store:
    """Create the store, or open the one at ``path`` (the default location if None),
    upgrading an older store in place.

    Raises :class:`StoreError` for a store that is not private, is another user's, or
    has an unknown schema version.
    """
    connection = _connect(default_path() if path is None else path)
    try:
        _check_schema(connection)
    except BaseException:
        connection.close()
        raise
    return Store(connection)


def open_as_is(path: Path | None = None) -> Store:
    """Open the store at ``path`` (the default location if None) without touching its
    schema, for a writer that upgrades it inside its own transaction
    (:meth:`Store.upgrade`). A missing store is made, privately, as an empty file.

    Raises :class:`StoreError` for a store that is not private, is another user's, or
    has an unknown schema version.
    """
    connection = _connect(default_path() if path is None else path)
    try:
        version, tables = _schema(connection)
        if not _known(version, tables):
            raise _unknown_version(version)
    except BaseException:
        connection.close()
        raise
    return Store(connection)


def _connect(path: Path) -> sqlite3.Connection:
    """Open the private store at ``path``, its directory and an empty file made if
    missing."""
    directory = path.parent
    try:
        if not directory.exists():
            directory.parent.mkdir(parents=True, exist_ok=True)
            directory.mkdir(mode=0o700)
        _check_private(directory, "directory")
        if not path.exists():
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        _check_private(path, "file")
        return sqlite3.connect(path, timeout=_BUSY_SECONDS, isolation_level=None)
    except OSError as exc:
        raise _cannot_open(exc) from None
    except sqlite3.Error:
        raise StoreError("cannot open the staging store") from None


def _cannot_open(exc: OSError) -> StoreError:
    return StoreError(f"cannot open the staging store: {exc.strerror or 'an I/O error'}")


def open_current(path: Path | None = None) -> Store | None:
    """Open the store at ``path`` (the default location if None) as it is, at version 2
    or later: None where there is none, or it is empty or at version 1, so that it holds
    no review and no rejection. Unlike :func:`open_store` it creates, upgrades and writes
    nothing, so a command that refuses leaves the store byte-identical.

    Raises :class:`StoreError` for a store that is not private, is another user's, or
    has an unknown schema version.
    """
    path = default_path() if path is None else path
    try:
        if not path.exists():
            return None
        _check_private(path.parent, "directory")
        _check_private(path, "file")
        # `mode=rw`: a store removed since the check is not created again.
        uri = f"{path.absolute().as_uri()}?mode=rw"
        connection = sqlite3.connect(uri, uri=True, timeout=_BUSY_SECONDS, isolation_level=None)
    except OSError as exc:
        raise _cannot_open(exc) from None
    except sqlite3.Error:
        raise StoreError("cannot open the staging store") from None
    try:
        version, tables = _schema(connection)
    except BaseException:
        connection.close()
        raise
    if _REVIEW_VERSION <= version <= SCHEMA_VERSION:
        return Store(connection)
    connection.close()
    if _known(version, tables):
        return None
    raise _unknown_version(version)


def _schema(connection: sqlite3.Connection) -> tuple[int, int]:
    """The store's schema version and the number of objects in its schema."""
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
    except sqlite3.Error:
        raise StoreError("cannot read the staging store") from None
    return version, tables


def _known(version: int, tables: int) -> bool:
    """Whether the store is empty, or of a version this code reads or upgrades."""
    return 1 <= version <= SCHEMA_VERSION or (version == 0 and tables == 0)


def _unknown_version(version: int) -> StoreError:
    return StoreError(
        f"the staging store has schema version {version}; Autobook uses {SCHEMA_VERSION}"
    )


def _check_private(path: Path, what: str) -> None:
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise StoreError(
            f"the staging store's {what} is not private to its owner (mode 0700 for the "
            "directory, 0600 for the file)"
        )


def _check_schema(connection: sqlite3.Connection) -> None:
    """Make the schema of an empty store, or upgrade an older one, in one transaction;
    refuse an unknown version."""
    version, tables = _schema(connection)
    if not _known(version, tables):
        raise _unknown_version(version)
    if version == SCHEMA_VERSION:
        return
    try:
        connection.execute("BEGIN IMMEDIATE")
        _upgrade(connection)
        connection.execute("COMMIT")
    except sqlite3.Error:
        with contextlib.suppress(sqlite3.Error):
            connection.execute("ROLLBACK")
        raise StoreError("cannot read the staging store") from None


def _upgrade(connection: sqlite3.Connection) -> None:
    """Bring the schema to :data:`SCHEMA_VERSION` in the transaction already begun."""
    # Read under the lock: another process may have done it since any check before it.
    version, tables = _schema(connection)
    if not _known(version, tables):
        raise _unknown_version(version)
    if version == SCHEMA_VERSION:
        return
    if version == 0:
        _run(connection, _SCHEMA_1)
    if version <= 1:
        _run(connection, _SCHEMA_2)
    if version < _RULE_RECORDS_VERSION:
        _run(connection, _SCHEMA_3)
    if version < _RULE_CORRECTIONS_VERSION:
        _run(connection, _SCHEMA_4)
    if version < _OWNED_FILE_VERSION:
        _run(connection, _SCHEMA_5)
    if version < _FX_GATE_VERSION:
        _run(connection, _SCHEMA_6)
    _run(connection, _SCHEMA_7)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _run(connection: sqlite3.Connection, script: str) -> None:
    """Run each statement of ``script`` in the transaction already begun
    (``executescript`` would commit it first)."""
    for statement in script.split(";\n"):
        if statement.strip():
            connection.execute(statement)


class Store:
    """The staging store, with its one transaction per call."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def close(self) -> None:
        self._db.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Store]:
        """``BEGIN IMMEDIATE`` now, one commit at the end, a rollback on any exception."""
        try:
            self._db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            raise StoreError("the staging store is in use by another run") from None
        try:
            yield self
        except BaseException:
            with contextlib.suppress(sqlite3.Error):  # an error may have ended it already
                self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def rollback(self) -> None:
        """End the transaction that is open, if one is, so that nothing of it is
        committed: :meth:`transaction` leaves one open when its ``COMMIT`` fails."""
        if self._db.in_transaction:
            self._db.execute("ROLLBACK")

    def upgrade(self) -> None:
        """Bring the schema to :data:`SCHEMA_VERSION` inside the transaction already
        begun, so that it is committed, or rolled back, with what the caller records."""
        _upgrade(self._db)

    @property
    def counts_corrections(self) -> bool:
        """Whether the store can count a correction against a rule (version 4): an older
        one, which ``decide`` opens as it is, cannot."""
        return _schema(self._db)[0] >= _RULE_CORRECTIONS_VERSION

    # --- the owned file ------------------------------------------------------------

    def check_owned_file(self, owned: Path) -> None:
        """Refuse (:class:`StoreError`) a store that belongs to another owned file than
        ``owned``. An unbound store, one older than version 5 included, passes. Writes
        nothing."""
        if _schema(self._db)[0] < _OWNED_FILE_VERSION:
            return
        row = self._db.execute("SELECT path FROM owned_file").fetchone()
        if row is not None and row[0] != _owned_entry(owned):
            raise StoreError(_OTHER_OWNED_FILE)

    def bind_owned_file(self, owned: Path) -> None:
        """:meth:`check_owned_file`, then record ``owned`` as the file an unbound store
        belongs to. For a store at :data:`SCHEMA_VERSION`, in the transaction already
        begun, so that a call that fails leaves the store unbound."""
        self.check_owned_file(owned)
        self._db.execute(
            "INSERT OR IGNORE INTO owned_file (id, path) VALUES (1, ?)", (_owned_entry(owned),)
        )

    # --- reads ---------------------------------------------------------------------

    def statement(self, checksum: str) -> StatementRow | None:
        rows = self._statements(_BY_CHECKSUM, (checksum,))
        return rows[0] if rows else None

    def admitted(self, source: str) -> list[StatementRow]:
        """The source's admitted statements, in coverage order."""
        return self._statements(_ADMITTED_OF, (source,))

    def admitted_identities(self) -> dict[str, set[str]]:
        """For each OFX identity of an admitted statement, the source accounts statements
        with it were admitted for: all of them, in one read."""
        found: dict[str, set[str]] = {}
        rows = self._db.execute(
            "SELECT DISTINCT ofx_identity, source_account FROM statements"
            " WHERE status = 'admitted' AND ofx_identity IS NOT NULL"
        )
        for identity, source in rows:
            found.setdefault(identity, set()).add(source)
        return found

    def original_admitted(self, source: str, currency: str, original: str) -> bool:
        """Whether an admitted statement of the source and currency came from ``original``."""
        row = self._db.execute(
            "SELECT 1 FROM statements WHERE status = 'admitted' AND source_account = ?"
            " AND statement_currency = ? AND original_checksum = ? LIMIT 1",
            (source, currency, original),
        ).fetchone()
        return row is not None

    def line_facts(
        self, source: str, keys: list[str]
    ) -> dict[str, tuple[datetime.date, int, str]]:
        """Those of ``keys`` already staged as a line of ``source``, each with its date,
        its amount in cents and its currency."""
        found: dict[str, tuple[datetime.date, int, str]] = {}
        for key in keys:
            row = self._db.execute(
                "SELECT post_date, amount, currency FROM proposals"
                " WHERE source_account = ? AND line_key = ?",
                (source, key),
            ).fetchone()
            if row is not None:
                found[key] = (datetime.date.fromisoformat(row[0]), int(row[1]), row[2])
        return found

    def staged_lines(self, source: str) -> dict[str, list[StagedLine]]:
        """The lines of each admitted statement of the source, under its checksum and in
        its order: every line it holds (``statement_lines``), those staged by an earlier
        statement included, each under its proposal's key and with the name and memo this
        statement gave it.

        The caller sums them in Python, not by SQLite's ``sum()``: each amount fits its 64
        bits, but their sum need not, and an overflow must not end the call."""
        rows = self._db.execute(
            "SELECT l.statement_checksum, l.line_key, p.post_date, p.amount, p.currency,"
            " coalesce(l.name, p.name), coalesce(l.raw_memo, p.raw_memo)"
            " FROM statement_lines l JOIN proposals p"
            "  ON p.source_account = l.source_account AND p.line_key = l.line_key"
            " WHERE l.source_account = ?"
            " AND l.statement_checksum IN (SELECT checksum FROM statements"
            "  WHERE status = 'admitted' AND source_account = ?)"
            " ORDER BY l.statement_checksum, l.ordinal",
            (source, source),
        )
        found: dict[str, list[StagedLine]] = {}
        for checksum, key, day, amount, currency, name, memo in rows:
            line = StagedLine(
                key, datetime.date.fromisoformat(day), int(amount), currency, name, memo
            )
            found.setdefault(checksum, []).append(line)
        return found

    def open_proposals(self) -> list[UnclassifiedProposal]:
        """The pending proposals that classification may write, oldest line first: every
        pending row but one whose match the user chose or rebound (``match_source``), of
        which classification changes nothing."""
        rows = self._db.execute(
            "SELECT proposal_id, source_account, post_date, amount, currency, raw_memo,"
            " disposition, queue_reason, proposed_account, proposed_splits, method,"
            " rule_id, confidence, classifier_version, normaliser_version, matched_entry,"
            " match_source, fx_gate, match_held, human_correction FROM proposals"
            " WHERE status = 'pending'"
            " AND (match_source IS NULL OR match_source NOT IN ('chosen', 'rebound'))"
            " ORDER BY post_date, proposal_id"
        )
        return [
            UnclassifiedProposal(
                r[0],
                r[1],
                datetime.date.fromisoformat(r[2]),
                r[3],
                r[4],
                r[5],
                ProposalColumns(*r[6:]),
            )
            for r in rows
        ]

    def held_currencies(self) -> dict[str, set[str]]:
        """For each source account with an admitted statement, every currency staging
        holds for it from those statements: declared, balance and line currencies
        (proposal 0005 section 7)."""
        rows = self._db.execute(
            "WITH admitted AS (SELECT * FROM statements WHERE status = 'admitted')"
            " SELECT source_account, statement_currency FROM admitted"
            " UNION SELECT source_account, balance_currency FROM admitted"
            # Every proposal is a line of an admitted statement.
            " UNION SELECT source_account, currency FROM proposals"
        )
        found: dict[str, set[str]] = {}
        for source, currency in rows:
            if currency is not None:  # NULL: the statement states no balance
                found.setdefault(source, set()).add(currency)
        return found

    def periodless_modes(self) -> dict[str, set[bool]]:
        """For each source account with an admitted statement, the ``periodless`` modes
        its admitted statements record."""
        found: dict[str, set[bool]] = {}
        rows = self._db.execute(
            "SELECT DISTINCT source_account, periodless FROM statements"
            " WHERE status = 'admitted'"
        )
        for source, periodless in rows:
            found.setdefault(source, set()).add(bool(periodless))
        return found

    def review(self, review_id: str) -> ReviewRecord | None:
        """The review a file's header names, or None."""
        row = self._db.execute(
            "SELECT row_revisions, baselines, gate_results FROM reviews WHERE review_id = ?",
            (review_id,),
        ).fetchone()
        if row is None:
            return None
        return ReviewRecord(
            json.loads(row[0]), json.loads(row[1] or "{}"), json.loads(row[2] or "{}")
        )

    def proposals(self, proposal_ids: Iterable[str]) -> dict[str, ProposalRecord]:
        """Those of ``proposal_ids`` that staging holds."""
        found: dict[str, ProposalRecord] = {}
        # `decide` reads an older store as it is, which has no such column.
        held = "match_held" if _schema(self._db)[0] >= _FX_GATE_VERSION else "NULL"
        query = (
            "SELECT source_account, post_date, amount, currency, proposed_account,"  # noqa: S608
            " proposed_splits, status, revision, approved_account, approved_splits,"
            " human_correction, matched_entry, match_source, applied_entry,"
            f" CASE WHEN method = 'rule' THEN rule_id END, {held}, queue_reason"
            " FROM proposals WHERE proposal_id = ?"
        )
        for proposal_id in proposal_ids:
            r = self._db.execute(query, (proposal_id,)).fetchone()
            if r is not None:
                found[proposal_id] = ProposalRecord(
                    proposal_id,
                    r[0],
                    datetime.date.fromisoformat(r[1]),
                    r[2],
                    r[3],
                    r[4],
                    r[5],
                    DecisionColumns(*r[6:14]),
                    rule_id=r[14],
                    match_held=bool(r[15]),
                    queue_reason=r[16],
                )
        return found

    def proposal_ids(self) -> set[str]:
        return {r[0] for r in self._db.execute("SELECT proposal_id FROM proposals")}

    def ids_with_status(self, *statuses: str) -> list[str]:
        """The proposal IDs of the rows of these statuses, oldest line first."""
        marks = ", ".join("?" * len(statuses))
        query = (
            f"SELECT proposal_id FROM proposals WHERE status IN ({marks})"  # noqa: S608
            " ORDER BY post_date, proposal_id"
        )
        return [r[0] for r in self._db.execute(query, statuses)]

    def ids_between(
        self, source_account: str, first: datetime.date, last: datetime.date
    ) -> list[str]:
        """The proposal IDs of an account's lines of these days, of every status, oldest
        line first."""
        rows = self._db.execute(
            "SELECT proposal_id FROM proposals"
            " WHERE source_account = ? AND post_date BETWEEN ? AND ?"
            " ORDER BY post_date, proposal_id",
            (source_account, first.isoformat(), last.isoformat()),
        )
        return [r[0] for r in rows]

    def ids_creating(self) -> set[str]:
        """The proposal IDs of the rows whose saved decision makes an entry of their own,
        written or not. So no other entry of the ledger is their line's."""
        rows = self._db.execute(
            f"SELECT proposal_id FROM proposals WHERE status IN (?, ?, ?) AND {_CREATES}",  # noqa: S608
            ("approved", *_CREATED),
        )
        return {r[0] for r in rows}

    def claims(self) -> list[tuple[str, str, str, str]]:
        """The claims in force: source account, currency, entry and proposal ID, at most
        one for each row. Claims are per source account and currency (proposal 0005
        section 8.2).

        A row claims the entry it matched (``matched_entry``). A row with no match claims
        the entry it created, by its proposal ID, which is that entry's ``autobook-id``,
        once it is ``applied`` or while it is ``unverified``. The ledger is not read here,
        so a created row is known by what staging holds (``_CREATES``). The ID of a row that
        wrote no entry claims nothing, for no entry carries it."""
        rows = self._db.execute(
            "SELECT source_account, currency, coalesce(matched_entry, proposal_id),"  # noqa: S608
            " proposal_id FROM proposals"
            " WHERE (matched_entry IS NOT NULL AND status IN (?, ?, ?, ?))"
            f" OR (status IN (?, ?) AND {_CREATES})",
            (*_CLAIMING, *_CREATED),
        )
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    def validated_claims(self) -> list[tuple[str, str, str, str]]:
        """The claims that can hide an entry from a screen: source account, currency,
        ``applied_entry`` and ``applied_hash`` of each ``applied`` row that has both
        (proposal 0005 section 8.2).

        Such a claim is validated only while the entry is unchanged and alone under its
        ID. The ledger is not read here, so the caller compares ``applied_hash`` with the
        entry's review fingerprint and counts the entries."""
        rows = self._db.execute(
            "SELECT source_account, currency, applied_entry, applied_hash FROM proposals"
            " WHERE status = 'applied' AND applied_entry IS NOT NULL"
            " AND applied_hash IS NOT NULL"
        )
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    def first_unapplied(self) -> dict[tuple[str, str], datetime.date]:
        """For each source account and currency with a line that is not ``applied``, the
        date of the earliest one. A bookmark dated on or after it does not bound the
        transfer screen (``correlator.screen_creates``)."""
        rows = self._db.execute(
            "SELECT source_account, currency, min(post_date) FROM proposals"
            " WHERE status != 'applied' GROUP BY source_account, currency"
        )
        return {(r[0], r[1]): datetime.date.fromisoformat(r[2]) for r in rows}

    def reservations(self) -> list[Reservation]:
        """The reservations of ``transfers_pending``, by proposal ID and account."""
        rows = self._db.execute(
            "SELECT counterpart_account, amount, currency, window_start, window_end,"
            " proposal_id FROM transfers_pending ORDER BY proposal_id, counterpart_account"
        )
        return [
            Reservation(
                r[0],
                r[1],
                r[2],
                datetime.date.fromisoformat(r[3]),
                datetime.date.fromisoformat(r[4]),
                r[5],
            )
            for r in rows
        ]

    def clearing_accounts(self) -> set[tuple[str, str, str]]:
        """Every clearing account ever configured, with its source and currency."""
        rows = self._db.execute(
            "SELECT account, source_account, currency FROM clearing_accounts"
        )
        return {(r[0], r[1], r[2]) for r in rows}

    def corrected(self) -> list[tuple[str, str, int, str, datetime.date]]:
        """The approved and applied rows whose saved destination differs from the
        proposed one: raw memo, source account, amount in cents, saved destination and
        date. A split has no one destination, so none is here.

        For a row that has had a kept edit (``kept_edit`` in ``human_correction``),
        ``proposed_account`` can be the user's own account, so its record says whether it
        differs from what the classifier had proposed: it has ``saved`` if so."""
        rows = self._db.execute(
            "SELECT raw_memo, source_account, amount, approved_account, post_date,"
            " human_correction,"
            " approved_account IS NOT proposed_account OR proposed_splits IS NOT NULL"
            " FROM proposals WHERE status IN ('approved', 'applied')"
            " AND approved_account IS NOT NULL"
            " ORDER BY post_date, proposal_id"
        )
        found = []
        for memo, source, amount, account, day, correction, differs in rows:
            record = load_correction(correction)
            corrected = "saved" in record if "kept_edit" in record else differs
            if corrected:
                found.append((memo, source, amount, account, datetime.date.fromisoformat(day)))
        return found

    def accepted_rules(self) -> set[str]:
        """The rule IDs that have an acceptance record. None in a store older than
        version 3."""
        if _schema(self._db)[0] < _RULE_RECORDS_VERSION:
            return set()
        return {r[0] for r in self._db.execute("SELECT rule_id FROM rule_acceptances")}

    def rule_rejections(self) -> dict[str, tuple[int, int]]:
        """For each rejected rule candidate, the held-out coverage and correct count it
        was rejected at. None in a store older than version 3."""
        if _schema(self._db)[0] < _RULE_RECORDS_VERSION:
            return {}
        rows = self._db.execute(
            "SELECT candidate_id, held_out_coverage, held_out_correct FROM rule_rejections"
        )
        return {r[0]: (r[1], r[2]) for r in rows}

    def rule_records(self) -> dict[str, RuleRecord]:
        """For each rule with an acceptance record, how many it has, the correction count
        the first saw and what the latest recorded. None in a store older than version 3;
        an acceptance version 3 recorded saw no correction and lifted nothing."""
        version = _schema(self._db)[0]
        if version < _RULE_RECORDS_VERSION:
            return {}
        counted = version >= _RULE_CORRECTIONS_VERSION
        rows = self._db.execute(
            "SELECT rule_id, corrections_baseline, suspended, min_precision, min_held_out"
            " FROM rule_acceptances ORDER BY sequence"
            if counted
            else "SELECT rule_id, 0, 0, min_precision, min_held_out FROM rule_acceptances"
            " ORDER BY sequence"
        )
        found: dict[str, RuleRecord] = {}
        for rule_id, baseline, suspended, precision, held_out in rows:
            held = found.get(rule_id)
            acceptances = 1 if held is None else held.acceptances + 1
            first = int(baseline) if held is None else held.first_baseline
            found[rule_id] = RuleRecord(
                acceptances, int(baseline), bool(suspended), (precision, held_out), first
            )
        return found

    def rule_corrections(self) -> dict[str, int]:
        """For each rule review has corrected, how many corrections were recorded against
        it, withdrawn ones included. None in a store older than version 4, which counted
        none."""
        if _schema(self._db)[0] < _RULE_CORRECTIONS_VERSION:
            return {}
        rows = self._db.execute("SELECT rule_id, corrections FROM rule_corrections")
        return {r[0]: int(r[1]) for r in rows}

    def rule_corrected(self, rule_id: str) -> list[tuple[str, str, int, str, datetime.date]]:
        """The rows the rule proposed that hold a ``human_correction``, whatever their
        status or date: raw memo, source account, amount in cents, the correction as
        stored and date. The caller tells which of them still disagree with the rule."""
        rows = self._db.execute(
            "SELECT raw_memo, source_account, amount, human_correction, post_date"
            " FROM proposals WHERE method = 'rule' AND rule_id = ?"
            " AND human_correction IS NOT NULL"
            " ORDER BY post_date, proposal_id",
            (rule_id,),
        )
        return [(r[0], r[1], r[2], r[3], datetime.date.fromisoformat(r[4])) for r in rows]

    def _statements(self, query: str, args: tuple[object, ...]) -> list[StatementRow]:
        rows = self._db.execute(query, args)
        return [
            StatementRow(
                checksum=r[0],
                source_account=r[1],
                status=r[2],
                reason=r[3],
                period_start=_day(r[4]),
                period_end=_day(r[5]),
                coverage_start=_day(r[6]),
                closing_balance=r[7],
                balance_currency=r[8],
                closing_balance_date=_day(r[9]),
                statement_currency=r[10],
                ofx_identity=r[11],
                original_checksum=r[12],
                periodless=bool(r[13]),
                recorded=BalanceCheck(r[14], r[15], r[16], r[17]),
                producer=r[18],
            )
            for r in rows
        ]

    # --- writes --------------------------------------------------------------------

    def reject(
        self,
        checksum: str,
        reason: str,
        *,
        source: str | None = None,
        producer: str | None = None,
        original: str | None = None,
        identity: str | None = None,
        currency: str | None = None,
        period: tuple[datetime.date | None, datetime.date | None] = (None, None),
    ) -> None:
        """Record that the file was rejected. Replaces an earlier decision about it."""
        self._db.execute(
            "INSERT OR REPLACE INTO statements (checksum, source_account, producer,"
            " original_checksum, period_start, period_end, ofx_identity, statement_currency,"
            " status, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'rejected', ?)",
            (
                checksum,
                source,
                producer,
                original,
                _text(period[0]),
                _text(period[1]),
                identity,
                currency,
                reason,
            ),
        )

    def admit(
        self,
        row: AdmittedStatement,
        lines: list[StagedLine],
    ) -> None:
        """Record the statement as admitted and stage its lines, once, under their keys.

        A line whose key is already staged for the source is that proposal, which
        admission has checked: the proposal is left as it is, and the statement's
        membership of it is recorded, with its name or memo where they differ.

        This is the one write of an admission: a statement is admitted whole or not at
        all, so the row and every line go in together or (the transaction rolled back)
        not at all.
        """
        self._db.execute(
            "INSERT OR REPLACE INTO statements (checksum, source_account, producer,"
            " original_checksum, period_start, period_end, periodless, coverage_start,"
            " opening_balance, closing_balance, balance_currency, closing_balance_date,"
            " ofx_identity, statement_currency, status, reason, admitted_ts, balance_check,"
            " balance_check_reason, balance_anchor)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'admitted', NULL, ?, ?, ?, ?)",
            (
                row.checksum,
                row.source,
                row.producer,
                row.original,
                _text(row.period_start),
                _text(row.period_end),
                int(row.periodless),
                _text(row.coverage_start),
                row.recorded.opening,
                row.closing_balance,
                row.balance_currency,
                _text(row.closing_balance_date),
                row.identity,
                row.currency,
                _now(),
                row.recorded.check,
                row.recorded.reason,
                row.recorded.anchor,
            ),
        )
        for ordinal, line in enumerate(lines):
            held = self._db.execute(
                "SELECT name, raw_memo FROM proposals"
                " WHERE source_account = ? AND line_key = ?",
                (row.source, line.key),
            ).fetchone()
            name = memo = None
            if held is None:
                self._db.execute(
                    "INSERT INTO proposals (source_account, line_key, statement_checksum,"
                    " proposal_id, post_date, amount, currency, name, raw_memo, status, ts)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                    (
                        row.source,
                        line.key,
                        row.checksum,
                        new_proposal_id(),
                        line.date.isoformat(),
                        line.amount,
                        line.currency,
                        line.name,
                        line.memo,
                        _now(),
                    ),
                )
            else:
                name = None if line.name == held[0] else line.name
                memo = None if line.memo == held[1] else line.memo
            self._db.execute(
                "INSERT INTO statement_lines (statement_checksum, ordinal, source_account,"
                " line_key, name, raw_memo) VALUES (?, ?, ?, ?, ?, ?)",
                (row.checksum, ordinal, row.source, line.key, name, memo),
            )

    def recheck(self, checksum: str, recorded: BalanceCheck) -> None:
        """Overwrite an admitted statement's record with how its balance check ends now,
        in the transaction that admits the statement that changed it."""
        self._db.execute(
            "UPDATE statements SET balance_check = ?, balance_check_reason = ?,"
            " balance_anchor = ?, opening_balance = ?"
            " WHERE checksum = ? AND status = 'admitted'",
            (recorded.check, recorded.reason, recorded.anchor, recorded.opening, checksum),
        )

    def withdraw(self, checksum: str) -> None:
        """Take back an admission this transaction made: the statement's row, its lines,
        and the holds raised only against it (a periodless source's first call admits all
        its files or none; its statements share no line, so none of these proposals is
        another statement's). The caller records the rejection that replaces it."""
        self._db.execute("DELETE FROM proposals WHERE statement_checksum = ?", (checksum,))
        self._db.execute(
            "DELETE FROM statement_lines WHERE statement_checksum = ?", (checksum,)
        )
        self._db.execute("DELETE FROM statements WHERE checksum = ?", (checksum,))
        self._db.execute(
            "DELETE FROM correction_holds WHERE kind = 'balance_conflict'"
            " AND checksum != ? AND instr(balance_checksums, ?) > 0",
            (checksum, checksum),
        )

    def hold(
        self,
        kind: str,
        checksum: str,
        identity: str | None,
        balance_checksums: tuple[str, ...] | None = None,
    ) -> None:
        """Record a source hold. The same hold, raised again by the same file, is one."""
        joined = None if balance_checksums is None else ",".join(sorted(balance_checksums))
        hold_id = f"{kind}:{checksum}:{identity or ''}:{joined or ''}"
        self._db.execute(
            "INSERT OR IGNORE INTO correction_holds (hold_id, kind, balance_checksums,"
            " ofx_identity, checksum, ts) VALUES (?, ?, ?, ?, ?, ?)",
            (hold_id, kind, joined, identity, checksum, _now()),
        )

    def record_approvals(
        self, review_id: str, approvals: Mapping[str, Mapping[str, Any] | None]
    ) -> None:
        """Record what a file of the review ``review_id`` approved (the review-file
        specification, R3): each proposal's ``approved`` in that review's baseline, where it
        has one, and ``null`` in every other review's, so that at most one record holds an
        approval of a row. None ends the approval in all of them."""
        reviews = self._db.execute("SELECT review_id, baselines FROM reviews").fetchall()
        for found, text in reviews:
            baselines = json.loads(text or "{}")
            decided = approvals.keys() & baselines.keys()
            for proposal_id in decided:
                approval = approvals[proposal_id] if found == review_id else None
                baselines[proposal_id]["approved"] = approval
            if decided:
                self._db.execute(
                    "UPDATE reviews SET baselines = ? WHERE review_id = ?",
                    (json.dumps(baselines), found),
                )

    def decide_row(self, proposal_id: str, columns: DecisionColumns) -> None:
        """Record a decision on a proposal; no other column is written."""
        self._db.execute(
            "UPDATE proposals SET status = ?, revision = ?, approved_account = ?,"
            " approved_splits = ?, human_correction = ?, matched_entry = ?,"
            " match_source = ?, applied_entry = ? WHERE proposal_id = ?",
            (*astuple(columns), proposal_id),
        )

    def return_skipped(self) -> None:
        """Make every ``skipped`` proposal ``pending`` again, whatever its ``disposition``,
        for the disposition step that follows in the same transaction: a row marked ``s``
        is one for a later review (proposal 0005 section 7).

        The row gets a new revision, so that no review written before can decide it. Its
        match goes, whatever its source: the row claimed nothing while it was skipped, and
        the search finds it a match anew or none. An edit the user typed stays: where
        ``human_correction`` holds ``saved``, a ``kept_edit`` beside it goes, and ``saved``
        is the kept edit again (:func:`load_saved`)."""
        skipped = self._db.execute(
            "SELECT proposal_id, human_correction FROM proposals WHERE status = 'skipped'"
        ).fetchall()
        for proposal_id, correction in skipped:
            record = load_correction(correction)
            drop = "kept_edit" in record and load_saved(correction) is not None
            if drop:
                del record["kept_edit"]
            self._db.execute(
                "UPDATE proposals SET status = 'pending', revision = revision + 1,"
                " matched_entry = NULL, match_source = NULL, human_correction = ?"
                " WHERE proposal_id = ?",
                (json.dumps(record) if drop else correction, proposal_id),
            )

    def classify_row(self, proposal_id: str, columns: ProposalColumns) -> None:
        """Record what the disposition step found for a proposal. Of the columns a decision
        writes (:meth:`decide_row`), only ``matched_entry``, ``match_source`` and
        ``human_correction`` are written, so the caller passes only rows whose match the
        search owns (:meth:`open_proposals`), each with the record it is to keep.

        ``revision`` goes up by one where ``disposition``, ``queue_reason``,
        ``proposed_account``, ``proposed_splits``, ``method``, ``rule_id``,
        ``matched_entry`` or ``match_source`` differs from what is stored, NULL included,
        or the legs of ``fx_gate`` (:func:`load_fx_gate`) or ``match_held`` do: an approval
        binds to those. For these two a NULL is the same as ``[]`` and as 0, so that a row
        first gated after an upgrade, with nothing held, stays as it was. For the same reason
        ``match_held`` does not count on a row the gate never saw: ``decide`` reads it from
        the row, whatever the review showed. ``confidence``, which a review shows too, the two
        versions, ``human_correction`` and what ``fx_gate`` records of accounts that are not
        open (:func:`load_not_open`), which no review shows, are written without it: a review
        that shows an older confidence can still approve the row."""
        bound = (
            columns.disposition,
            columns.queue_reason,
            columns.proposed_account,
            columns.proposed_splits,
            columns.method,
            columns.rule_id,
            columns.matched_entry,
            columns.match_source,
        )
        (stored,) = self._db.execute(
            "SELECT fx_gate FROM proposals WHERE proposal_id = ?", (proposal_id,)
        ).fetchone()
        self._db.execute(
            # Each expression of an UPDATE reads the row as it was before.
            "UPDATE proposals SET revision = revision + (disposition IS NOT ?"
            "  OR queue_reason IS NOT ? OR proposed_account IS NOT ?"
            "  OR proposed_splits IS NOT ? OR method IS NOT ? OR rule_id IS NOT ?"
            "  OR matched_entry IS NOT ? OR match_source IS NOT ? OR ?"
            "  OR (fx_gate IS NOT NULL"
            "   AND coalesce(match_held, 0) IS NOT coalesce(?, 0))),"
            " disposition = ?, queue_reason = ?, proposed_account = ?,"
            " proposed_splits = ?, method = ?, rule_id = ?, matched_entry = ?,"
            " match_source = ?, fx_gate = ?, match_held = ?, confidence = ?,"
            " classifier_version = ?, normaliser_version = ?, human_correction = ?"
            " WHERE proposal_id = ?",
            (
                *bound,
                _other_legs(stored, columns.fx_gate),
                columns.match_held,
                *bound,
                columns.fx_gate,
                columns.match_held,
                columns.confidence,
                columns.classifier_version,
                columns.normaliser_version,
                columns.human_correction,
                proposal_id,
            ),
        )

    def replace_reservations(self, reservations: Iterable[Reservation]) -> None:
        """Make ``reservations`` the whole of ``transfers_pending``, in the caller's
        transaction. The set is computed anew on each run, never patched, so a re-pairing
        leaves nothing behind."""
        self._db.execute("DELETE FROM transfers_pending")
        self._db.executemany(
            "INSERT INTO transfers_pending (counterpart_account, amount, currency,"
            " window_start, window_end, proposal_id) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    r.counterpart_account,
                    r.amount,
                    r.currency,
                    r.window_start.isoformat(),
                    r.window_end.isoformat(),
                    r.proposal_id,
                )
                for r in reservations
            ],
        )

    def record_review(
        self,
        review_id: str,
        row_revisions: object,
        gate_results: object,
        baselines: object,
    ) -> None:
        """Record the review a review file's header names (proposal 0005 sections 10.3
        and 11). No version gate exists yet, so ``version_tuple`` is NULL."""
        # deferred: #46 - once the version gate lands it must treat a NULL tuple as stale
        self._db.execute(
            "INSERT INTO reviews (review_id, version_tuple, row_revisions, ts,"
            " gate_results, baselines) VALUES (?, NULL, ?, ?, ?, ?)",
            (
                review_id,
                json.dumps(row_revisions),
                _now(),
                json.dumps(gate_results),
                json.dumps(baselines),
            ),
        )

    def record_acceptance(
        self,
        rule_id: str,
        candidate_id: str,
        *,
        held_out: tuple[int, int],  # coverage, correct
        bars: tuple[str, int],  # minimum precision (as written), minimum held-out rows
        mined_cutoff: datetime.date,
        baseline: int,  # the rule's correction count this acceptance saw
        suspended: bool = False,
    ) -> None:
        """Record that a mined rule was accepted, or accepted again; ``sequence`` counts
        the acceptances in order. An earlier rejection of its candidate no longer counts.
        The caller refuses a rule that has a record already, unless the line is a re-offer
        of it; it has upgraded the store to version 4 first."""
        self._db.execute(
            "INSERT INTO rule_acceptances (rule_id, candidate_id, held_out_coverage,"
            " held_out_correct, min_precision, min_held_out, mined_cutoff, accepted_ts,"
            " corrections_baseline, suspended) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rule_id,
                candidate_id,
                *held_out,
                *bars,
                mined_cutoff.isoformat(),
                _now(),
                baseline,
                int(suspended),
            ),
        )
        self._db.execute("DELETE FROM rule_rejections WHERE candidate_id = ?", (candidate_id,))

    def count_corrections(self, counted: Mapping[str, int]) -> None:
        """Add ``counted``, the corrections a decision records against each rule, to the
        rules' counts, in the transaction that records the decision. A count only grows."""
        for rule_id, corrections in counted.items():
            self._db.execute(
                "INSERT INTO rule_corrections (rule_id, corrections) VALUES (?, ?)"
                " ON CONFLICT (rule_id)"
                " DO UPDATE SET corrections = corrections + excluded.corrections",
                (rule_id, corrections),
            )

    def record_rejection(self, candidate_id: str, coverage: int, correct: int) -> None:
        """Record that a candidate was rejected at these held-out numbers, replacing an
        earlier rejection of it."""
        self._db.execute(
            "INSERT OR REPLACE INTO rule_rejections (candidate_id, held_out_coverage,"
            " held_out_correct, rejected_ts) VALUES (?, ?, ?, ?)",
            (candidate_id, coverage, correct, _now()),
        )

    @property
    def in_transaction(self) -> bool:
        """Whether the transaction is still open, so that nothing of it is committed and
        its lock is held. SQLite ends one itself on some errors, a full disk among
        them."""
        return self._db.in_transaction


@dataclass(frozen=True)
class StagedLine:
    key: str
    date: datetime.date
    amount: int
    currency: str
    name: str
    memo: str


@dataclass(frozen=True)
class AdmittedStatement:
    checksum: str
    source: str
    producer: str | None
    original: str | None
    period_start: datetime.date
    period_end: datetime.date
    periodless: bool
    coverage_start: datetime.date  # the first day it covers (proposal 0005 section 11)
    closing_balance: int | None
    balance_currency: str | None  # of the balances with a usable date; None if none has one
    closing_balance_date: datetime.date | None
    identity: str
    currency: str
    recorded: BalanceCheck


def pending_queue(store: Store) -> list[PendingProposal]:
    """The pending review queue, oldest line first. A row dispositioned ``out_of_scope``
    is never in it (proposal 0005 section 8)."""
    rows = store._db.execute(
        "SELECT source_account, line_key, proposal_id, post_date, amount, currency, name,"
        " raw_memo, disposition, queue_reason, revision, proposed_account,"
        " proposed_splits, method, confidence, rule_id, matched_entry, fx_gate,"
        " coalesce(match_held, 0), match_source, human_correction FROM proposals"
        # IS NOT, not !=: a row not yet dispositioned (NULL) is pending too.
        " WHERE status = 'pending' AND disposition IS NOT 'out_of_scope'"
        " ORDER BY post_date, proposal_id"
    )
    return [
        replace(
            PendingProposal(r[0], r[1], r[2], datetime.date.fromisoformat(r[3]), *r[4:-1]),
            typed=holds_typed(r[11], r[12], r[-1]),
        )
        for r in rows
    ]


def out_of_scope_count(store: Store) -> tuple[int, int]:
    """The numbers of pending rows dispositioned ``out_of_scope``, the bank lines Autobook
    cannot book, which no review lists: those the ledger holds no entry for, and those an
    entry in it may already be (``match_held``)."""
    waiting, total = store._db.execute(
        "SELECT coalesce(sum(coalesce(match_held, 0)), 0), count(*) FROM proposals"
        " WHERE status = 'pending' AND disposition = 'out_of_scope'"
    ).fetchone()
    return total - waiting, waiting


def status_counts(store: Store) -> dict[str, int]:
    """The number of proposals of each status, rows dispositioned ``out_of_scope`` left
    out (proposal 0005 section 8). A status no row has is not listed."""
    rows = store._db.execute(
        "SELECT status, count(*) FROM proposals"
        " WHERE disposition IS NOT 'out_of_scope' GROUP BY status"
    )
    return dict(rows.fetchall())


def _owned_entry(owned: Path) -> bytes:
    """The directory entry ``owned`` names: its directory resolved, plus the name as given,
    never following a link at the name itself (the rule of the ledger reader's
    ``owned_file_problems``). The file need not exist. As bytes: a directory's name need
    not be UTF-8, and SQLite takes no such text. A path the file system's encoding cannot
    write, as in an ASCII locale, names no file there: :class:`StoreError`."""
    try:
        return os.fsencode(os.path.join(os.path.realpath(owned.parent), owned.name))
    except UnicodeEncodeError:
        raise StoreError(_UNENCODABLE_OWNED_FILE) from None


def _day(text: str | None) -> datetime.date | None:
    return None if text is None else datetime.date.fromisoformat(text)


def _text(day: datetime.date | None) -> str | None:
    return None if day is None else day.isoformat()


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


_last_ulid: tuple[int, int] = (0, 0)


def new_proposal_id() -> str:
    """``AB-`` and a ULID (:func:`new_ulid`)."""
    return f"AB-{new_ulid()}"


def new_ulid() -> str:
    """A ULID: 48 bits of milliseconds, 80 random, Crockford base 32.

    Strictly increasing within a process: in the same millisecond the random part is
    incremented, so IDs sort in the order they were made.
    """
    global _last_ulid  # noqa: PLW0603 - the monotonic state of the generator
    millis = time.time_ns() // 1_000_000
    last_millis, last_random = _last_ulid
    if millis <= last_millis:
        millis, random = last_millis, last_random + 1
        if random >> _ULID_RANDOM_BITS:
            millis, random = millis + 1, secrets.randbits(_ULID_RANDOM_BITS)
    else:
        random = secrets.randbits(_ULID_RANDOM_BITS)
    _last_ulid = (millis, random)
    value = (millis << _ULID_RANDOM_BITS) | random
    return "".join(_CROCKFORD[(value >> shift) & 31] for shift in range(125, -1, -5))
