"""FX-leg gate — building block of ch.5 section 5.2.

Design: `docs/design/architecture/05-building-block-view.md` (*FX-leg gate*) and proposal
0005 section 7 (*A transfer leg in another currency is caught without its counterpart*).

One bank statement shows only its own side's amount, so v1 cannot book a line that moves
money into an account of another currency. The gate looks at the postings a row would get
and tells which of them it holds, and what that makes of the row. It is a structural check
outside the precedence table. It is pure: postings, what is known of the accounts'
currencies and who decided the row go in. ``autobook propose`` runs it after
classification and on an early match, ``review-file`` on the postings proposed for each row
it lists, ``decide`` on the saved ones; apply has to run it again on its own load of the
ledger (#38).

Pipeline module: must never import `beancount`. ``decide`` uses it, so it must load
neither numpy nor scikit-learn either.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from autobook.contracts import CoaContract, ExistingEntry, exact_sum

__all__ = [
    "FX_LEG",
    "POSSIBLE_FX_LEG",
    "TWO_CURRENCIES",
    "UNKNOWN_CURRENCY",
    "Accounts",
    "Leg",
    "Verdict",
    "accounts_of",
    "excludes",
    "held_legs",
    "held_movement",
    "only_offered",
    "verdict",
]

# A held leg's result. Fixed texts: staging stores them and the review file shows them.
FX_LEG: Final = "FX leg"  # the account does not carry the currency
TWO_CURRENCIES: Final = "two currencies"  # the account, or the source, has more than one
UNKNOWN_CURRENCY: Final = "destination currency unknown"  # it may be another

# The queue reason of a row that only a guess leads into an excluded leg.
POSSIBLE_FX_LEG: Final = "possible FX leg"


@dataclass(frozen=True)
class Leg:
    """One account a row posts into that the gate holds, and why."""

    account: tuple[str, ...]
    currency: str
    result: str


@dataclass(frozen=True)
class Accounts:
    """What the gate knows of the accounts, each colon-form.

    ``sources`` holds every source account with its currencies: those the configuration
    lists together with every one staging holds for it from admitted statements, also for
    an account the configuration no longer maps. ``others`` holds every other asset or
    liability account with the currencies of its ``open`` directive, empty where that
    names none. An account in neither is not held, and nor is one of ``clearing``.
    """

    sources: Mapping[str, Collection[str]]
    others: Mapping[str, Collection[str]]
    clearing: frozenset[str] = frozenset()  # empty until #127


@dataclass(frozen=True)
class Verdict:
    """What the held legs make of a row: ``out_of_scope``, with no reason, or ``queue``
    with one."""

    disposition: Literal["out_of_scope", "queue"]
    reason: str | None = None


def accounts_of(sources: Mapping[str, Collection[str]], coa: CoaContract) -> Accounts:
    """:class:`Accounts` for the source accounts with their currencies, and the chart."""
    others = {}
    for account in coa.accounts:
        name = ":".join(account.path)
        if account.root in ("assets", "liabilities") and name not in sources:
            others[name] = account.currencies
    return Accounts(sources, others)


def _result(account: str, currency: str, known: Accounts, *, two: bool) -> str | None:
    """The result for a posting in ``currency`` to ``account``, or None where the gate
    does not hold it. ``two``: the row's source account has more than one currency, so a
    posting into any account of the user's touches two."""
    if account in known.clearing:
        return None
    source = known.sources.get(account)
    carried = known.others.get(account) if source is None else source
    if carried is None:
        return None  # income, expense or equity
    if carried and currency not in carried:
        return FX_LEG
    # An `open` that names several currencies leaves open which one the account holds; a
    # source account's statements carry each of its currencies.
    if two or (source is not None and len(carried) > 1):
        return TWO_CURRENCIES
    return None if len(carried) == 1 else UNKNOWN_CURRENCY


def held_legs(
    source: str,
    postings: Iterable[tuple[tuple[str, ...], str, int | Decimal]],
    known: Accounts,
) -> tuple[Leg, ...]:
    """The legs the gate holds of a row of ``source`` (colon-form), one for each account
    and currency it moves, in their order. ``postings`` are each posting's account path,
    currency and amount, all amounts in one unit; one to the source account is left out.
    Postings that add up to zero in an account and currency move nothing there."""
    two = len(known.sources.get(source, ())) > 1
    moved: dict[tuple[tuple[str, ...], str], int | Decimal] = {}
    for path, currency, amount in postings:
        moved[path, currency] = moved.get((path, currency), 0) + amount
    legs = []
    for (path, currency), amount in sorted(moved.items()):
        account = ":".join(path)
        if amount == 0 or account == source:
            continue
        result = _result(account, currency, known, two=two)
        if result is not None:
            legs.append(Leg(path, currency, result))
    return tuple(legs)


def held_movement(
    source: str, currency: str, moved: Iterable[tuple[str, ...]], known: Accounts
) -> tuple[Leg, ...]:
    """The legs the gate would hold of a line of ``source`` in ``currency`` that goes to the
    accounts ``moved``, those an entry moves, in whatever currency it moves them."""
    return held_legs(source, [(account, currency, 1) for account in moved], known)


def only_offered(source: str, currency: str, entry: ExistingEntry, known: Accounts) -> bool:
    """Whether section 7 only offers ``entry`` as the match of a line of ``source`` in
    ``currency``, for the user to confirm: it moves more than one currency, however it
    balances, or the gate would hold back its own postings."""
    posted: dict[tuple[tuple[str, ...], str], list[Decimal]] = {}
    for posting in entry.postings:
        units = posting.units
        posted.setdefault((posting.account, units.currency), []).append(Decimal(units.number))
    moved = [key for key, numbers in posted.items() if exact_sum(numbers) != 0]
    if len({moved_currency for _, moved_currency in moved}) > 1:
        return True
    return bool(held_movement(source, currency, {account for account, _ in moved}, known))


def excludes(legs: Iterable[Leg]) -> bool:
    """Whether a leg is one Autobook cannot book, not merely one it may not be able to."""
    return any(leg.result != UNKNOWN_CURRENCY for leg in legs)


def verdict(legs: Collection[Leg], *, deciding: bool) -> Verdict | None:
    """What ``legs`` make of the row, or None where there is none. ``deciding``: a rule
    that is ``auto``, not stale and not overridden by an ambiguity flag decided the row; a
    guess (any other rule, or kNN) only queues it, so that the user can correct it."""
    if excludes(legs):
        if deciding:
            return Verdict("out_of_scope")
        return Verdict("queue", POSSIBLE_FX_LEG)
    return Verdict("queue", UNKNOWN_CURRENCY) if legs else None
