"""The rules file and the rule engine — the classifier block of ch.5 section 5.2.

Design: proposal 0005 sections 6, 6.1 and 18.1, the precedence table of proposal 0002
section 5.1, and proposal 0004 section 4 for the fields of a mined rule.

* :func:`load` reads the user's rules file and refuses it whole if anything in it is off
  (:func:`loads` and :func:`check_private` are two of its steps, for
  :mod:`autobook.pipeline.rule_accept`, which reads and appends through its own
  descriptor);
* :func:`classify` decides one row through the whole precedence order;
* :func:`conflict_report` counts where rules, and rules and kNN, disagree on historical
  rows.

Nothing here writes anything, and no TOML is rendered.

**The file** is TOML, ``$XDG_CONFIG_HOME/autobook/rules.toml``
(``~/.config/autobook/rules.toml`` without it). Rules are personal data, so it must be a
regular file of the user with no permission for group or others (mode ``0600``)::

    version = 1
    ambiguity_flags = ["AMAZON", "PAYPAL"]  # optional; tier 3; words of A-Z and 0-9

    [[rule]]
    id = "rewe"  # unique, [a-z0-9][a-z0-9-]*
    source = "Aktiva:Bank:Girokonto"  # optional; absent means any account
    sign = "out"  # optional: "out" | "in"; absent means either
    match = { pattern = '^REWE(?!\\w)' }  # tier 4
    target = "Ausgaben:Lebensmittel"  # colon form, as in the ledger
    priority = 0  # optional integer; orders rules within a tier only
    auto = true  # optional; false: proposed, never pre-marked
    created-by = "user"  # optional: "user" (default) | "mined" | "llm"

    [[rule]]
    id = "versicherung-bundle"
    match = { creditor_id = "DE98ZZZ09999999999" }  # tier 1
    splits = [  # instead of `target`
        { account = "Ausgaben:Versicherung:Haftpflicht", type = "fixed", cents = 1250 },
        { account = "Ausgaben:Versicherung:Hausrat", type = "remainder" },
    ]

    [[rule]]
    id = "mined-0007"
    source = "Aktiva:Bank:Girokonto"  # a mined rule always has `source` and `sign`
    sign = "out"
    match = { pattern = '^ZETA\\ MARKT(?!\\w)' }
    target = "Ausgaben:Lebensmittel"
    created-by = "mined"
    mined_cutoff = 2025-03-31  # optional; a TOML local date
    held_out = { coverage = 40, correct = 40 }  # optional; integer counts

    [[rule]]
    id = "broker-trade"
    kind = "trade"
    source = "Aktiva:Broker:Verrechnung"  # required: one settlement source
    match = { pattern = '^WERTPAPIERKAUF(?!\\w)' }  # a pattern only; no target, no splits

``match`` holds exactly one of ``pattern`` (the rule-pattern language,
:mod:`autobook.pipeline.rule_pattern`) and ``creditor_id``. An ordinary rule has exactly
one of ``target`` and ``splits``. A split posting is ``fixed`` (a positive integer number
of ``cents``) or the one ``remainder``. An unknown key is refused, so a document-keyed
condition (tier 2, not built, #182) is too.

**The order** (:func:`classify`):

* trade recognition first, a structural check outside the table (0005 section 6): a line a
  trade rule matches goes to its source's active clearing account or is queued;
* tier 1, creditor-ID rules;
* tier 2, document-keyed rules: an empty seat;
* tier 3, the ambiguity flag: nothing below it pre-marks;
* tier 4, memo-pattern rules;
* tier 5, kNN (the caller runs the query);
* tier 6, the LLM: an empty seat;
* otherwise the row is queued.

Rules, tokens, creditor IDs, accounts and amounts are personal data (ch.8 section 8.5):
none of them is in an error message or in the ``repr`` of anything here. A rule's ``id`` is
how a rule is named.

Pipeline module: must never import `beancount`.
"""

from __future__ import annotations

import datetime
import itertools
import os
import re
import stat
import tomllib
from collections.abc import Callable, Iterable, Mapping, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

from autobook import config
from autobook.contracts import CoaAccount, CoaContract, Sign
from autobook.pipeline.classifier import KnnResult
from autobook.pipeline.mining import MiningRow, is_creditor_id, read_creditor_id
from autobook.pipeline.normaliser import Normaliser
from autobook.pipeline.rule_pattern import (
    RulePattern,
    RulePatternError,
    compile_flags,
    compile_pattern,
)

__all__ = [
    "FILE_VERSION",
    "Classification",
    "ConflictReport",
    "CreatedBy",
    "HeldOut",
    "Method",
    "Posting",
    "QueueCode",
    "QueueReason",
    "ReportTier",
    "Row",
    "Rule",
    "Rules",
    "RulesError",
    "SplitPart",
    "Tier",
    "check_private",
    "classify",
    "conflict_report",
    "default_path",
    "load",
    "loads",
    "read",
    "row_from_memo",
]

FILE_VERSION: Final = 1

CreatedBy = Literal["user", "mined", "llm"]
Method = Literal["rule", "knn"]
# The tiers a rule can belong to; "trade" is the structural check outside the table.
Tier = Literal["creditor-id", "memo-pattern", "trade"]
# The tiers the conflict report compares: a rule's, and kNN's (tier 5).
ReportTier = Literal["creditor-id", "memo-pattern", "knn", "trade"]
QueueCode = Literal[
    "no-match",  # no rule matches and kNN does not accept
    "ambiguity-flag",  # a flagged token that nothing proposes for, or a flagged trade line
    "rules-disagree",  # the matching rules of one tier and priority name different targets
    "split-mismatch",  # the split does not sum to the amount, or leaves a 0-cent remainder
    "account-not-open",  # the destination is not open on the row's date
    "currency-not-allowed",  # the destination's `open` does not allow the row's currency
    "destination-is-source",  # a created row never posts back to its source account
    "clearing-account",  # a clearing account is reached only through a trade rule
    "no-clearing-account",  # a trade line whose source has no active clearing account
    "trade-conflict",  # another rule would book a trade line elsewhere
]

_Account = tuple[str, ...]

_CREATED_BY: Final[tuple[CreatedBy, ...]] = ("user", "mined", "llm")
_SIGNS: Final[tuple[Sign, ...]] = ("out", "in")
_REPORT_TIERS: Final[tuple[ReportTier, ...]] = ("creditor-id", "memo-pattern", "knn", "trade")

_RULE_ID: Final = re.compile(r"[a-z0-9][a-z0-9-]*")
# An unknown key's name is shown only in this shape. It has no digit, so a creditor ID
# written where a key belongs is never quoted.
_SHOWN_KEY: Final = re.compile(r"[a-z_-]{1,32}")
_TOML_LINE: Final = re.compile(r"\(at line ([0-9]+), column [0-9]+\)\Z")

_TOP_KEYS: Final = frozenset({"version", "ambiguity_flags", "rule"})
_RULE_KEYS: Final = frozenset(
    {
        "id",
        "kind",
        "source",
        "sign",
        "match",
        "target",
        "splits",
        "priority",
        "auto",
        "created-by",
        "mined_cutoff",
        "held_out",
    }
)
_MATCH_KEYS: Final = frozenset({"pattern", "creditor_id"})
_SPLIT_KEYS: Final = frozenset({"account", "type", "cents"})
_HELD_OUT_KEYS: Final = frozenset({"coverage", "correct"})


class RulesError(ValueError):
    """The rules file, or a row for the engine, was not accepted; the text is safe to show.

    For a rule it names the position (counted from 1), the id and the field,
    ``rule[3] (id "rewe"): target: …``. It never holds a pattern, a creditor ID, an account
    or an amount.
    """


# --- the rules ------------------------------------------------------------------------


@dataclass(frozen=True)
class SplitPart:
    """One destination posting of a split template: ``cents`` fixed, or ``None`` for the
    remainder."""

    account: _Account = field(repr=False)
    cents: int | None = field(repr=False)


@dataclass(frozen=True)
class HeldOut:
    """A rule's held-out score at acceptance: rows it decided, and those it booked right."""

    coverage: int
    correct: int


@dataclass(frozen=True)
class Rule:
    """One rule of the file. A trade rule (``kind="trade"``) has no ``target`` and no
    ``splits``; every other rule has exactly one of them."""

    id: str
    kind: Literal["trade"] | None
    source: _Account | None = field(repr=False)
    sign: Sign | None
    pattern: RulePattern | None
    creditor_id: str | None = field(repr=False)
    target: _Account | None = field(repr=False)
    splits: tuple[SplitPart, ...] = field(repr=False)
    priority: int
    auto: bool
    created_by: CreatedBy
    mined_cutoff: datetime.date | None
    held_out: HeldOut | None

    @property
    def tier(self) -> Tier:
        if self.kind == "trade":
            return "trade"
        return "memo-pattern" if self.creditor_id is None else "creditor-id"


@dataclass(frozen=True)
class Rules:
    """A loaded rules file: the rules in file order, the ambiguity flags' matcher, and the
    flag words as the file lists them, which mining excludes by (``trial mine``)."""

    rules: tuple[Rule, ...]
    flags: RulePattern
    flag_words: tuple[str, ...] = field(default=(), repr=False)


# --- loading --------------------------------------------------------------------------


def default_path() -> Path:
    """``rules.toml`` beside the default configuration file."""
    return config.default_path().with_name("rules.toml")


def _file_owner(info: os.stat_result) -> int:
    return info.st_uid


def load(
    path: Path | None = None,
    *,
    owner_of: Callable[[os.stat_result], int] = _file_owner,
) -> Rules:
    """Read and check the rules file at ``path`` (:func:`default_path` if None).

    Raises :class:`RulesError`, and returns nothing, for a file that is not a private
    regular file of the user, is not TOML, or holds anything outside the schema in the
    module docstring. ``owner_of`` says who owns the file; tests replace it.

    A rule's accounts are not checked against the chart of accounts here: an account that
    is missing or closed queues the rows the rule would decide (ch.6 section 6.3).
    """
    return loads(read(path, owner_of=owner_of))


def read(
    path: Path | None = None,
    *,
    owner_of: Callable[[os.stat_result], int] = _file_owner,
) -> bytes:
    """The bytes of the rules file at ``path`` (:func:`default_path` if None), read
    through one descriptor after the checks :func:`load` makes of the file itself, for a
    caller that also records which bytes it loaded (:func:`loads` checks the content)."""
    return _read_private(default_path() if path is None else path, owner_of)


def loads(content: bytes) -> Rules:
    """The rules of ``content``, the bytes of a rules file, checked as :func:`load` checks
    them."""
    return _rules(_parse(content))


def check_private(
    info: os.stat_result, *, owner_of: Callable[[os.stat_result], int] = _file_owner
) -> None:
    """Raise :class:`RulesError` unless ``info`` is that of a private regular file of the
    user's."""
    if not stat.S_ISREG(info.st_mode):
        raise RulesError("the rules file is not a regular file")
    if owner_of(info) != os.getuid():
        raise RulesError("the rules file belongs to another user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise RulesError(
            "the rules file is not private to its owner: group or others have a "
            "permission on it (it needs mode 0600)"
        )


def _read_private(path: Path, owner_of: Callable[[os.stat_result], int]) -> bytes:
    """The file's content, checked and read through one descriptor."""
    try:
        # O_NONBLOCK: opening a FIFO that has no writer would otherwise never return.
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            check_private(os.fstat(descriptor), owner_of=owner_of)
            with os.fdopen(descriptor, "rb", closefd=False) as file:
                return file.read()
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise RulesError(
            f"cannot read the rules file: {exc.strerror or 'an I/O error'}"
        ) from None


def _parse(content: bytes) -> dict[str, Any]:
    # Only the line is taken from tomllib's error: its text can quote a key, and the
    # exception holds the whole file. So the refusal is raised outside the `except`,
    # with nothing chained.
    try:
        return tomllib.loads(content.decode("utf-8"))
    except tomllib.TOMLDecodeError as error:
        found = _TOML_LINE.search(str(error))
        where = " at the end of the file" if found is None else f" at line {found[1]}"
    except (ValueError, RecursionError):  # not UTF-8, or nested too deeply
        where = ""
    raise RulesError(f"the rules file is not valid TOML{where}")


def _rules(document: dict[str, Any]) -> Rules:
    _no_unknown(document, _TOP_KEYS, "the rules file")
    version = document.get("version")
    # `type(...) is int`: true == 1 and 1.0 == 1, and neither is a version.
    if type(version) is not int or version != FILE_VERSION:
        raise RulesError(f"the rules file: version: must be {FILE_VERSION}")
    words = document.get("ambiguity_flags", [])
    flags = _flags(words)
    entries = document.get("rule", [])
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise RulesError("the rules file: rule: write each rule as a [[rule]] table")
    rules: list[Rule] = []
    positions: dict[str, int] = {}
    for position, entry in enumerate(entries, 1):
        rule = _rule(entry, position)
        if rule.id in positions:
            raise RulesError(
                f'rule[{position}] (id "{rule.id}"): id: already used by '
                f"rule[{positions[rule.id]}]"
            )
        positions[rule.id] = position
        rules.append(rule)
    return Rules(tuple(rules), flags, tuple(words))


def _flags(value: object) -> RulePattern:
    if not isinstance(value, list):
        raise RulesError("the rules file: ambiguity_flags: must be a list of words")
    try:
        return compile_flags(value)
    except RulePatternError as error:
        reason = str(error)  # `ambiguity_flags[<i>]: …`, without the word
    raise RulesError(f"the rules file: {reason}")


def _rule(entry: dict[str, Any], position: int) -> Rule:
    rule_id = entry.get("id")
    if not isinstance(rule_id, str) or not _RULE_ID.fullmatch(rule_id):
        raise RulesError(f"rule[{position}]: id: required, and of the form [a-z0-9][a-z0-9-]*")
    where = f'rule[{position}] (id "{rule_id}")'
    _no_unknown(entry, _RULE_KEYS, where)
    if "kind" in entry and entry["kind"] != "trade":
        raise RulesError(f'{where}: kind: must be "trade", or absent')
    trade = "kind" in entry

    created_by = entry.get("created-by", "user")
    if created_by not in _CREATED_BY:
        raise RulesError(f'{where}: created-by: must be "user", "mined" or "llm"')
    source = _account(entry["source"], f"{where}: source") if "source" in entry else None
    sign = entry.get("sign")
    if "sign" in entry and sign not in _SIGNS:
        raise RulesError(f'{where}: sign: must be "out" or "in"')
    if trade and source is None:
        raise RulesError(f"{where}: source: required for a trade rule")
    # A mined rule was measured on one account and one direction, and holds only there.
    if created_by == "mined" and (source is None or sign is None):
        missing = "source" if source is None else "sign"
        raise RulesError(f"{where}: {missing}: required for a mined rule")

    pattern, creditor_id = _match(entry, where)
    if trade and creditor_id is not None:
        raise RulesError(f"{where}: match.creditor_id: a trade rule matches by pattern only")
    target, splits = _destination(entry, where, trade)

    priority = entry.get("priority", 0)
    if type(priority) is not int:
        raise RulesError(f"{where}: priority: must be an integer")
    auto = entry.get("auto", True)
    if type(auto) is not bool:
        raise RulesError(f"{where}: auto: must be true or false")
    mined_cutoff = entry.get("mined_cutoff")
    # Exactly a date: a TOML date-time is a subclass of it.
    if "mined_cutoff" in entry and type(mined_cutoff) is not datetime.date:
        raise RulesError(f"{where}: mined_cutoff: must be a date, such as 2025-03-31")

    return Rule(
        id=rule_id,
        kind="trade" if trade else None,
        source=source,
        sign=sign,
        pattern=pattern,
        creditor_id=creditor_id,
        target=target,
        splits=splits,
        priority=priority,
        auto=auto,
        created_by=created_by,
        mined_cutoff=mined_cutoff,
        held_out=_held_out(entry, where),
    )


def _match(entry: dict[str, Any], where: str) -> tuple[RulePattern | None, str | None]:
    """The rule's compiled pattern or its creditor ID; exactly one of them."""
    match = entry.get("match")
    if not isinstance(match, dict):
        raise RulesError(f"{where}: match: required, a table with pattern or creditor_id")
    _no_unknown(match, _MATCH_KEYS, f"{where}: match")
    if len(match) != 1:
        raise RulesError(f"{where}: match: needs exactly one of pattern and creditor_id")
    if "pattern" in match:
        return _pattern(match["pattern"], where), None
    creditor_id = match["creditor_id"]
    if not isinstance(creditor_id, str) or not is_creditor_id(creditor_id):
        raise RulesError(
            f"{where}: match.creditor_id: not a SEPA creditor identifier (upper case, no "
            "spaces; a German ID has 18 characters)"
        )
    return None, creditor_id


def _pattern(value: Any, where: str) -> RulePattern:
    try:
        return compile_pattern(f"{where}: match.pattern", value)
    except RulePatternError as error:
        reason = str(error)  # the location given above and the reason, never the pattern
    raise RulesError(reason)


def _destination(
    entry: dict[str, Any], where: str, trade: bool
) -> tuple[_Account | None, tuple[SplitPart, ...]]:
    if trade:
        for key in ("target", "splits"):
            if key in entry:
                raise RulesError(
                    f"{where}: {key}: a trade rule has none; its destination is its "
                    "source's active clearing account"
                )
        return None, ()
    if ("target" in entry) == ("splits" in entry):
        raise RulesError(f"{where}: target, splits: needs exactly one of them")
    if "target" in entry:
        return _account(entry["target"], f"{where}: target"), ()
    return None, _splits(entry["splits"], where)


def _account(value: object, where: str) -> _Account:
    if not isinstance(value, str) or not all(value.split(":")):
        raise RulesError(f'{where}: must be an account, such as "Expenses:Food"')
    return tuple(value.split(":"))


def _splits(value: object, where: str) -> tuple[SplitPart, ...]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(part, dict) for part in value)
    ):
        raise RulesError(f"{where}: splits: must be a non-empty list of tables")
    parts: list[SplitPart] = []
    for number, part in enumerate(value, 1):
        at = f"{where}: splits[{number}]"
        _no_unknown(part, _SPLIT_KEYS, at)
        account = _account(part.get("account"), f"{at}.account")
        kind = part.get("type")
        cents = part.get("cents")
        if kind == "fixed":
            # `type(...) is int`: never a float, and `true` is not one cent.
            if type(cents) is not int or cents < 1:
                raise RulesError(
                    f"{at}.cents: a fixed posting needs a positive whole number of cents, "
                    "such as 1250"
                )
        elif kind == "remainder":
            if "cents" in part:
                raise RulesError(f"{at}.cents: the remainder posting has none")
            if any(earlier.cents is None for earlier in parts):
                raise RulesError(f"{at}.type: a second remainder; a split has at most one")
        else:
            raise RulesError(f'{at}.type: must be "fixed" or "remainder"')
        parts.append(SplitPart(account, cents))
    return tuple(parts)


def _held_out(entry: dict[str, Any], where: str) -> HeldOut | None:
    if "held_out" not in entry:
        return None
    value = entry["held_out"]
    if not isinstance(value, dict):
        raise RulesError(f"{where}: held_out: must be a table with coverage and correct")
    _no_unknown(value, _HELD_OUT_KEYS, f"{where}: held_out")
    for key in ("coverage", "correct"):
        count = value.get(key)
        if type(count) is not int or count < 0:
            raise RulesError(f"{where}: held_out.{key}: must be a count, a whole number")
    if value["correct"] > value["coverage"]:
        raise RulesError(f"{where}: held_out.correct: more than held_out.coverage")
    return HeldOut(value["coverage"], value["correct"])


def _no_unknown(table: dict[str, Any], known: frozenset[str], where: str) -> None:
    for key in table:
        if key not in known:
            shown = key if _SHOWN_KEY.fullmatch(key) else "…"
            raise RulesError(f"{where}: unknown key {shown}")


# --- the engine -----------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    """One statement line as the engine sees it.

    ``amount_cents`` is the magnitude and ``sign`` the direction relative to
    ``source_account``, as in the ``corpus`` contract. ``token`` is the normalised memo.
    ``creditor_id`` is the one :func:`autobook.pipeline.mining.read_creditor_id` trusts,
    never one read from the token; :func:`row_from_memo` builds both from the raw memo.
    """

    source_account: _Account = field(repr=False)
    sign: Sign
    date: datetime.date = field(repr=False)
    amount_cents: int = field(repr=False)
    currency: str = field(repr=False)
    token: str = field(repr=False)
    creditor_id: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.sign not in _SIGNS:
            raise RulesError('row: sign: must be "out" or "in"')
        if type(self.date) is not datetime.date:
            raise RulesError("row: date: must be a date")
        if type(self.amount_cents) is not int or self.amount_cents < 0:
            raise RulesError("row: amount_cents: must be a whole number of cents, not below 0")
        if not self.currency:
            raise RulesError("row: currency: must not be empty")


def row_from_memo(
    raw_memo: str,
    normaliser: Normaliser,
    *,
    source_account: _Account,
    sign: Sign,
    date: datetime.date,
    amount_cents: int,
    currency: str,
) -> Row:
    """The :class:`Row` of a statement line, its token and creditor ID from ``raw_memo``."""
    return Row(
        source_account=source_account,
        sign=sign,
        date=date,
        amount_cents=amount_cents,
        currency=currency,
        token=normaliser.normalise(raw_memo, source_account).token,
        creditor_id=read_creditor_id(raw_memo),
    )


@dataclass(frozen=True)
class Posting:
    """One posting of a split, with the sign it gets in the ledger."""

    account: _Account = field(repr=False)
    amount_cents: int = field(repr=False)


@dataclass(frozen=True)
class QueueReason:
    """Why a row is queued: a fixed code and the ids of the rules involved, nothing else."""

    code: QueueCode
    rule_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Discarded:
    """What a row queued for an unusable destination would have been booked to: evidence for
    the FX-leg gate, never a proposal. Its fields are those a decided :class:`Classification`
    would have had, and ``barred``: the accounts of a split that no currency would make a
    destination, one that is not open for example. The gate has nothing to say of these."""

    account: _Account | None = field(repr=False)
    postings: tuple[Posting, ...] = field(default=(), repr=False)
    method: Method | None = None
    rule_id: str | None = None
    pre_markable: bool = False
    barred: frozenset[_Account] = field(default=frozenset(), repr=False)


@dataclass(frozen=True)
class Classification:
    """What the engine says about one row.

    A decided row has a ``method`` and either an ``account`` (the one destination) or
    ``postings`` (a split: the source posting first, then the destinations, summing to
    zero). ``rule_id`` is set when ``method`` is ``rule``; where several rules agree, it is
    the first of them in the file. A queued row has none of these, only a
    ``queue_reason``. ``pre_markable`` says whether the cascade allows the row to be
    pre-marked ``a``; the later checks (matching, the batch gate) can still hold it back.
    ``trade_line`` says a trade rule matched, whether or not the row is queued.
    ``discarded`` is set where the row is queued for an unusable destination, unless no
    currency would make any of its destinations usable.
    """

    account: _Account | None = field(default=None, repr=False)
    postings: tuple[Posting, ...] = field(default=(), repr=False)
    method: Method | None = None
    rule_id: str | None = None
    pre_markable: bool = False
    trade_line: bool = False
    queue_reason: QueueReason | None = None
    discarded: Discarded | None = None

    @property
    def queued(self) -> bool:
        return self.queue_reason is not None


def classify(
    row: Row,
    rules: Rules,
    coa: CoaContract,
    *,
    knn: KnnResult | None = None,
    clearing_accounts: Mapping[_Account, _Account] | None = None,
    not_auto: Set[str] = frozenset(),
) -> Classification:
    """Decide ``row`` through the precedence order of the module docstring.

    ``knn`` is the result of the row's kNN query, if one was run; the engine runs none.
    ``clearing_accounts`` maps a settlement source to its **active** clearing account.
    ``not_auto`` holds rule ids to treat as ``auto = false`` whatever the file says
    (proposal 0004 section 4, stale rules).

    Within a tier only the matching rules of the highest ``priority`` present count, and
    if they name different targets the row is queued. A row is queued, too, when the
    destination (any destination, for a split) is its source account, is a clearing
    account reached without a trade rule, is not open on the row's date or does not allow
    its currency. The next tier is never asked instead.
    """
    clearing = {} if clearing_accounts is None else clearing_accounts
    accounts = {account.path: account for account in coa.accounts}
    matched = _matching(rules, row.source_account, row.sign, row.token, row.creditor_id)
    creditor = _top(rule for rule in matched if rule.tier == "creditor-id")
    memo = _top(rule for rule in matched if rule.tier == "memo-pattern")
    trade = _top(rule for rule in matched if rule.tier == "trade")
    flagged = rules.flags.matches(row.token)

    if trade:
        clearing_account = clearing.get(row.source_account)
        return _trade_line(
            row, accounts, trade, creditor + memo, flagged, clearing_account, not_auto
        )
    reserved = frozenset(clearing.values())
    # Tier 1 stands above the flag. Tier 2, document-keyed rules, is not built (#182).
    if creditor:
        return _by_rules(row, accounts, creditor, reserved, not_auto, flagged=False)
    # Tier 3, the flag, holds back everything from here down.
    if memo:
        return _by_rules(row, accounts, memo, reserved, not_auto, flagged=flagged)
    if knn is not None and knn.accepted and knn.account is not None:
        problem = _unusable(knn.account, row, accounts, reserved)
        if problem is not None:
            discarded = None
            if problem == "currency-not-allowed":
                discarded = Discarded(account=knn.account, method="knn")
            return _queued(problem, discarded=discarded)
        return Classification(account=knn.account, method="knn", pre_markable=not flagged)
    # Tier 6, the LLM, is not built.
    return _queued("ambiguity-flag" if flagged else "no-match")


def _matching(
    rules: Rules, source: _Account, sign: Sign, token: str, creditor_id: str | None
) -> list[Rule]:
    """The rules, in file order, whose conditions all hold."""
    return [
        rule
        for rule in rules.rules
        if rule.source in (None, source)
        and rule.sign in (None, sign)
        and (
            rule.pattern.matches(token)
            if rule.pattern is not None
            else rule.creditor_id == creditor_id
        )
    ]


def _top(rules: Iterable[Rule]) -> list[Rule]:
    """The rules of the highest priority present, in file order."""
    found = list(rules)
    highest = max((rule.priority for rule in found), default=0)
    return [rule for rule in found if rule.priority == highest]


def _ids(rules: Iterable[Rule]) -> tuple[str, ...]:
    return tuple(rule.id for rule in rules)


def _auto(rules: Iterable[Rule], not_auto: Set[str]) -> bool:
    return all(rule.auto and rule.id not in not_auto for rule in rules)


def _queued(
    code: QueueCode,
    rule_ids: tuple[str, ...] = (),
    *,
    trade_line: bool = False,
    discarded: Discarded | None = None,
) -> Classification:
    reason = QueueReason(code, rule_ids)
    return Classification(trade_line=trade_line, queue_reason=reason, discarded=discarded)


def _unusable(
    account: _Account,
    row: Row,
    accounts: Mapping[_Account, CoaAccount],
    reserved: frozenset[_Account],
) -> QueueCode | None:
    """Why ``account`` cannot be a destination of ``row``, or ``None``."""
    if account == row.source_account:
        return "destination-is-source"
    if account in reserved:
        return "clearing-account"
    held = accounts.get(account)
    # Beancount takes postings on both the open and the close date.
    if (
        held is None
        or row.date < held.open
        or (held.close is not None and row.date > held.close)
    ):
        return "account-not-open"
    if held.currencies and row.currency not in held.currencies:
        return "currency-not-allowed"
    return None


def _by_rules(
    row: Row,
    accounts: Mapping[_Account, CoaAccount],
    deciding: list[Rule],
    reserved: frozenset[_Account],
    not_auto: Set[str],
    *,
    flagged: bool,
) -> Classification:
    """What the rules of one tier and priority, all matching ``row``, decide."""
    if len({(rule.target, rule.splits) for rule in deciding}) > 1:
        return _queued("rules-disagree", _ids(deciding))
    rule = deciding[0]
    postings: tuple[Posting, ...] = ()
    destinations: list[_Account] = []
    if rule.target is not None:
        destinations = [rule.target]
    else:
        split = _split(rule.splits, row)
        if split is None:
            return _queued("split-mismatch", _ids(deciding))
        postings = split
        destinations = [part.account for part in rule.splits]
    pre_markable = not flagged and _auto(deciding, not_auto)
    problems = {d: _unusable(d, row, accounts, reserved) for d in destinations}
    problem = next((found for found in problems.values() if found is not None), None)
    if problem is not None:
        barred = frozenset(
            d for d, found in problems.items() if found not in (None, "currency-not-allowed")
        )
        discarded = None
        if barred != problems.keys():
            discarded = Discarded(rule.target, postings, "rule", rule.id, pre_markable, barred)
        return _queued(problem, _ids(deciding), discarded=discarded)
    return Classification(
        account=rule.target,
        postings=postings,
        method="rule",
        rule_id=rule.id,
        pre_markable=pre_markable,
    )


def _split(parts: tuple[SplitPart, ...], row: Row) -> tuple[Posting, ...] | None:
    """The postings of a split template for ``row``, the source posting first, or ``None``
    when it cannot sum exactly to the line's amount.

    A remainder posting must get at least one cent: when the fixed postings use up the
    whole line, the line no longer looks like the one the template was written for (an
    insurer dropped part of a bundle, say), so the row is queued rather than booked with
    a 0-cent posting. A remainder-only template on a 0-cent line is queued the same way.
    """
    remainder = row.amount_cents - sum(part.cents or 0 for part in parts)
    has_remainder = any(part.cents is None for part in parts)
    if remainder < 0 or (remainder > 0) != has_remainder:
        return None
    # The source account loses the money of an "out" line and gains that of an "in" one.
    direction = -1 if row.sign == "out" else 1
    source = Posting(row.source_account, direction * row.amount_cents)
    return (
        source,
        *(
            Posting(
                part.account,
                -direction * (remainder if part.cents is None else part.cents),
            )
            for part in parts
        ),
    )


def _trade_line(
    row: Row,
    accounts: Mapping[_Account, CoaAccount],
    trade: list[Rule],
    others: list[Rule],
    flagged: bool,
    clearing_account: _Account | None,
    not_auto: Set[str],
) -> Classification:
    """A line a trade rule matches: a create to the clearing account, or queued.

    ``others`` are the creditor-ID and memo-pattern rules that would decide the line if it
    were not a trade line. One that names anything but the clearing account queues it, as
    does an ambiguity flag; kNN is never asked (proposal 0005 sections 6 and 18.1).
    """
    if clearing_account is None:
        return _queued("no-clearing-account", _ids(trade), trade_line=True)
    if flagged:
        return _queued("ambiguity-flag", _ids(trade), trade_line=True)
    conflicting = [rule for rule in others if rule.target != clearing_account]
    if conflicting:
        return _queued("trade-conflict", _ids(trade + conflicting), trade_line=True)
    problem = _unusable(clearing_account, row, accounts, frozenset())
    if problem is not None:
        return _queued(problem, _ids(trade), trade_line=True)
    return Classification(
        account=clearing_account,
        method="rule",
        rule_id=trade[0].id,
        pre_markable=_auto(trade, not_auto),
        trade_line=True,
    )


# --- conflicts on history -------------------------------------------------------------


@dataclass(frozen=True)
class ConflictReport:
    """Where rules, and rules and kNN, disagree on historical rows: counts only.

    ``rule_pairs`` counts, per pair of rule ids (in file order), the rows both rules match
    while naming different destinations. ``knn_rules`` counts, per rule id, the rows the
    rule matches while an accepted kNN prediction names another account. ``tier_pairs``
    counts, per pair of tiers, the rows on which a rule of the one disagrees with a rule
    of the other, or with kNN; a row counts once per pair of tiers however many rules
    disagree on it. A pair of one tier with itself is two rules of that tier.
    """

    rows: int
    conflicting_rows: int
    rule_pairs: Mapping[tuple[str, str], int]
    knn_rules: Mapping[str, int]
    tier_pairs: Mapping[tuple[ReportTier, ReportTier], int]


def conflict_report(
    rows: Iterable[MiningRow],
    rules: Rules,
    *,
    clearing_accounts: Mapping[_Account, _Account] | None = None,
    knn: Callable[[MiningRow], KnnResult | None] | None = None,
) -> ConflictReport:
    """Count the rows of ``rows`` on which two tiers, or two rules, name different
    destinations.

    Every matching rule takes part, whatever its priority, so a rule that another one
    shadows shows up too. A trade rule's destination is its source's account in
    ``clearing_accounts``; with none there, it differs from every other destination.
    ``knn`` gives a row's kNN result, as :func:`classify` takes it; the caller runs the
    query, usually leaving the row itself out (``KnnIndex.query``'s ``exclude``). An
    accepted prediction is compared with every matching rule; a rejected one, or none,
    proposes nothing. The ambiguity flag proposes no account, so it is not counted.
    """
    clearing = {} if clearing_accounts is None else clearing_accounts
    total = conflicting = 0
    rule_pairs: dict[tuple[str, str], int] = {}
    knn_rules: dict[str, int] = {}
    tier_pairs: dict[tuple[ReportTier, ReportTier], int] = {}
    for mining in rows:
        total += 1
        index = mining.row
        matched = _matching(
            rules, index.source_account, index.sign, index.token, mining.creditor_id
        )
        clearing_account = clearing.get(index.source_account)
        tiers: set[tuple[ReportTier, ReportTier]] = set()
        for first, second in itertools.combinations(matched, 2):
            if _books_to(first, clearing_account) == _books_to(second, clearing_account):
                continue
            pair = (first.id, second.id)
            rule_pairs[pair] = rule_pairs.get(pair, 0) + 1
            tiers.add(_tier_pair(first.tier, second.tier))
        result = None if knn is None or not matched else knn(mining)
        if result is not None and result.accepted and result.account is not None:
            predicted = (result.account, ())
            for each in matched:
                if _books_to(each, clearing_account) != predicted:
                    knn_rules[each.id] = knn_rules.get(each.id, 0) + 1
                    tiers.add(_tier_pair(each.tier, "knn"))
        conflicting += bool(tiers)
        for tier_pair in tiers:
            tier_pairs[tier_pair] = tier_pairs.get(tier_pair, 0) + 1
    return ConflictReport(total, conflicting, rule_pairs, knn_rules, tier_pairs)


def _tier_pair(first: ReportTier, second: ReportTier) -> tuple[ReportTier, ReportTier]:
    low, high = sorted((first, second), key=_REPORT_TIERS.index)
    return low, high


def _books_to(rule: Rule, clearing_account: _Account | None) -> object:
    """What ``rule`` books a row to, for comparing two rules."""
    if rule.tier != "trade":
        return (rule.target, rule.splits)
    return "trade" if clearing_account is None else (clearing_account, ())
