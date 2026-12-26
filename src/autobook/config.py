"""The configuration file (proposal 0005 section 4.5; ch.5 section 5.5).

TOML at ``$XDG_CONFIG_HOME/autobook/config.toml`` (``~/.config/autobook/config.toml``
without it), or the file ``--config`` names. **Standard library only**; it never
imports `beancount`. Credentials are never in it.

What is read so far::

    [ledger]
    main  = "ledger/main.beancount"        # relative paths are from this file's directory
    owned = "ledger/autobook.beancount"    # the staging store is bound to it (`staging`)

    [[sources]]
    account  = ["Assets", "Checking"]      # the ledger account, as path components
    kind     = "bank"                      # or "card"
    bankid   = "…"                         # bank: bankid, acctid, accttype; branchid optional
    acctid   = "…"
    accttype = "CHECKING"
    ids      = "bank"                      # or "synthesised"
    currencies = ["EUR"]
    periodless = false                     # optional

    [[sources]]
    account  = ["Liabilities", "Card"]
    kind     = "card"
    acctid   = "…"                         # card: acctid, and an issuer with org, fid or both
    issuer   = { org = "…", fid = "…" }
    ids      = "synthesised"
    currencies = ["EUR"]

    [knn]                                  # optional: the thresholds of the kNN tier
    max_distance = …                       # 0 <= max_distance < 1
    min_margin = …                         # 0 < min_margin <= 1

``[knn]`` takes both keys or neither; without them ``propose`` builds no index and asks
no kNN. There is no default and no recommended number: the values come from backtest
evidence on the user's own history (``autobook trial backtest``).

A key the file does not know, a duplicate source and a value of the wrong shape are
:class:`ConfigError`. Its text names the section and position, and an unknown key's
name; it never quotes a value, so an account ID in the file does not reach a log.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from autobook.pipeline.statement_source import Identity

__all__ = [
    "Config",
    "ConfigError",
    "Issuer",
    "KnnThresholds",
    "Source",
    "default_path",
    "load",
]

_CURRENCY: Final = re.compile(r"[A-Z][A-Z0-9'._-]{0,23}")

_LEDGER_KEYS: Final = frozenset({"main", "owned"})
_COMMON_KEYS: Final = frozenset({"account", "kind", "ids", "currencies", "periodless"})
_BANK_KEYS: Final = frozenset({"bankid", "branchid", "acctid", "accttype"})
_CARD_KEYS: Final = frozenset({"acctid", "issuer"})
_TOP_KEYS: Final = frozenset({"ledger", "sources", "knn"})
_KNN_KEYS: Final = frozenset({"max_distance", "min_margin"})
_ISSUER_KEYS: Final = frozenset({"org", "fid"})


class ConfigError(Exception):
    """The configuration cannot be used; the text is safe to show."""


@dataclass(frozen=True)
class Issuer:
    """A card's issuer as the sign-on's ``ORG`` and ``FID``; each one given must match."""

    org: str | None
    fid: str | None


@dataclass(frozen=True)
class Source:
    """One source account: the OFX identity that names it, and what it is booked to."""

    account: tuple[str, ...]
    kind: Literal["bank", "card"]
    acctid: str
    bankid: str | None
    branchid: str | None
    accttype: str | None
    issuer: Issuer | None
    ids: Literal["bank", "synthesised"]
    currencies: tuple[str, ...]
    periodless: bool

    def matches(self, identity: Identity) -> bool:
        """Whether a statement's identity is this source's (section 4.5)."""
        if identity.kind != self.kind or identity.acctid != self.acctid:
            return False
        if self.kind == "bank":
            return (
                identity.bankid == self.bankid
                and identity.branchid == self.branchid
                and identity.accttype == self.accttype
            )
        issuer = self.issuer
        assert issuer is not None  # noqa: S101 - a card source always has one
        return (issuer.org is None or identity.org == issuer.org) and (
            issuer.fid is None or identity.fid == issuer.fid
        )


@dataclass(frozen=True)
class KnnThresholds:
    """The two gates of the kNN tier (:meth:`autobook.pipeline.classifier.KnnIndex.
    build`), in the ranges it takes."""

    max_distance: float  # 0 <= max_distance < 1
    min_margin: float  # 0 < min_margin <= 1


@dataclass(frozen=True)
class Config:
    main: Path
    owned: Path
    sources: tuple[Source, ...]
    knn: KnnThresholds | None = None  # None: no kNN


def default_path() -> Path:
    """``$XDG_CONFIG_HOME/autobook/config.toml``; a relative value is invalid, ignored."""
    config = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(config) if config and os.path.isabs(config) else Path.home() / ".config"
    return base / "autobook" / "config.toml"


def load(path: Path | None = None) -> Config:
    """Read and check the configuration at ``path`` (the default location if None)."""
    path = default_path() if path is None else path
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(
            f"cannot read the configuration: {exc.strerror or 'an I/O error'}"
        ) from None
    except (ValueError, RecursionError):
        # Not TOML, not UTF-8, a number longer than Python converts, or nested too deeply.
        raise ConfigError("the configuration is not valid TOML") from None
    return _config(raw, path.resolve().parent)


def _config(raw: dict[str, Any], base: Path) -> Config:
    _no_unknown(raw, _TOP_KEYS, "the configuration")
    ledger = raw.get("ledger")
    if not isinstance(ledger, dict):
        raise ConfigError("[ledger] is missing")
    _no_unknown(ledger, _LEDGER_KEYS, "[ledger]")
    paths = {}
    for key in ("main", "owned"):
        value = ledger.get(key)
        if not isinstance(value, str) or not value or "\0" in value:  # no path has a NUL
            raise ConfigError(f"[ledger] needs {key} as a path")
        paths[key] = base / value
    entries = raw.get("sources", [])
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ConfigError("[[sources]] must be a list of tables")
    sources = tuple(_source(entry, n) for n, entry in enumerate(entries, 1))
    _no_duplicates(sources)
    return Config(main=paths["main"], owned=paths["owned"], sources=sources, knn=_knn(raw))


def _knn(raw: dict[str, Any]) -> KnnThresholds | None:
    """The ``[knn]`` table's thresholds: both keys, or neither. A refusal names the key,
    never the value. The ranges are checked here, before the ledger loads, as the index
    checks them again when it is built."""
    table = raw.get("knn", {})
    if not isinstance(table, dict):
        raise ConfigError("[knn] must be a table with max_distance and min_margin")
    _no_unknown(table, _KNN_KEYS, "[knn]")
    if not table:
        return None
    if set(table) != _KNN_KEYS:
        raise ConfigError("[knn] needs max_distance and min_margin together, or neither")
    for key in ("max_distance", "min_margin"):
        # `type(...)`, not isinstance: true is an int in Python, and no threshold.
        if type(table[key]) not in (int, float):
            raise ConfigError(f"[knn]: {key} must be a number")
    # NaN and the infinities fail these comparisons.
    if not 0 <= table["max_distance"] < 1:
        raise ConfigError("[knn]: max_distance must satisfy 0 <= max_distance < 1")
    if not 0 < table["min_margin"] <= 1:
        raise ConfigError("[knn]: min_margin must satisfy 0 < min_margin <= 1")
    return KnnThresholds(float(table["max_distance"]), float(table["min_margin"]))


def _source(entry: dict[str, Any], position: int) -> Source:
    where = f"[[sources]] {position}"
    kind = entry.get("kind")
    if kind not in ("bank", "card"):
        raise ConfigError(f'{where}: kind must be "bank" or "card"')
    _no_unknown(entry, _COMMON_KEYS | (_BANK_KEYS if kind == "bank" else _CARD_KEYS), where)
    account = entry.get("account")
    if (
        not isinstance(account, list)
        or not account
        or not all(isinstance(c, str) and c and ":" not in c for c in account)
    ):
        raise ConfigError(f"{where}: account must be a list of path components")
    ids = entry.get("ids")
    if ids not in ("bank", "synthesised"):
        raise ConfigError(f'{where}: ids must be "bank" or "synthesised"')
    currencies = entry.get("currencies")
    if (
        not isinstance(currencies, list)
        or not currencies
        or not all(isinstance(c, str) and _CURRENCY.fullmatch(c) for c in currencies)
        or len(set(currencies)) != len(currencies)
    ):
        raise ConfigError(
            f"{where}: currencies must be a non-empty list of distinct currencies"
        )
    periodless = entry.get("periodless", False)
    if not isinstance(periodless, bool):
        raise ConfigError(f"{where}: periodless must be true or false")
    fields = {
        key: _text(entry, key, where, required=_required(kind, key)) for key in _BANK_KEYS
    }
    return Source(
        account=tuple(account),
        kind=kind,
        acctid=fields.pop("acctid") or "",
        bankid=fields["bankid"],
        branchid=fields["branchid"],
        accttype=fields["accttype"],
        issuer=_issuer(entry, where) if kind == "card" else None,
        ids=ids,
        currencies=tuple(currencies),
        periodless=periodless,
    )


def _required(kind: str, key: str) -> bool:
    return key == "acctid" or (kind == "bank" and key in ("bankid", "accttype"))


def _text(entry: dict[str, Any], key: str, where: str, *, required: bool) -> str | None:
    if key not in entry:
        if required:
            raise ConfigError(f"{where}: {key} is required")
        return None
    value = entry[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: {key} must be a non-empty string")
    return value


def _issuer(entry: dict[str, Any], where: str) -> Issuer:
    issuer = entry.get("issuer")
    if not isinstance(issuer, dict) or not issuer:
        raise ConfigError(f"{where}: a card needs an issuer with org, fid or both")
    _no_unknown(issuer, _ISSUER_KEYS, f"{where} issuer")
    return Issuer(
        org=_text(issuer, "org", f"{where} issuer", required=False),
        fid=_text(issuer, "fid", f"{where} issuer", required=False),
    )


def _no_unknown(table: dict[str, Any], known: frozenset[str], where: str) -> None:
    for key in table:
        if key not in known:
            shown = key if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,31}", key) else "…"
            raise ConfigError(f"{where}: unknown key {shown}")


def _no_duplicates(sources: tuple[Source, ...]) -> None:
    for later, source in enumerate(sources, 1):
        for earlier, other in enumerate(sources[: later - 1], 1):
            if source.account == other.account:
                raise ConfigError(f"[[sources]] {later} repeats the account of {earlier}")
            if _identity(source) == _identity(other):
                raise ConfigError(f"[[sources]] {later} repeats the identity of {earlier}")


def _identity(source: Source) -> tuple[object, ...]:
    return (
        source.kind,
        source.bankid,
        source.branchid,
        source.acctid,
        source.accttype,
        source.issuer,
    )
