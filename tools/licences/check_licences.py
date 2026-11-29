"""Check that every installed distribution has a licence compatible with GPLv2.

Run by `nox -s licences` inside a fresh virtual environment that holds Autobook and
its runtime dependencies only (ADR-0005, ADR-0007). Standard library only.

For each distribution the checker reads, in this order:

1. the `License-Expression` field (PEP 639);
2. the `License` field, when it is a well-formed SPDX expression;
3. the trove classifiers under `License ::`, when they map to SPDX identifiers.
   Several classifiers are read as AND: a classifier gives no OR.

An expression passes when it evaluates true over the allowlist below: OR takes any
side, AND needs both, and `X WITH exception` is judged on `X`, since an exception only
adds permissions. A recognised identifier outside the allowlist is false; an
unrecognised one, or an unknown exception, makes the expression unreadable. A distribution whose
licence cannot be read, or reads false, fails, unless the `[tool.autobook]`
`licence-exceptions` table in `pyproject.toml` names it, pinned to the declaration
observed. An exception that matches nothing installed, that no longer matches the
declaration, that covers a distribution which passes on its own, or that covers one
Autobook depends on directly (`[project].dependencies`) or imports from `src/`, fails
too: the table only ever holds entries someone has reviewed against what is installed,
and ADR-0005's rule holds without exception for what Autobook itself uses.

This is the project's reading of the licences, not legal advice.

Exit status: 0 = every distribution passes, 1 = problems (listed on stdout),
2 = the exceptions table is malformed.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

# SPDX identifiers whose terms are compatible with GPL-2.0 on the FSF's reading.
# Deliberately absent: Apache-2.0, GPL-3.0-*, LGPL-3.0-* (convertible to GPLv3 only),
# MPL-2.0 (compatible only without its "Incompatible With Secondary Licenses" notice,
# which metadata does not say), BSD-4-Clause, and every LicenseRef-*.
ALLOWED = frozenset(
    s.lower()
    for s in (
        "0BSD",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "CC0-1.0",
        "GPL-2.0",
        "GPL-2.0+",
        "GPL-2.0-only",
        "GPL-2.0-or-later",
        "ISC",
        "LGPL-2.0",
        "LGPL-2.0+",
        "LGPL-2.0-only",
        "LGPL-2.0-or-later",
        "LGPL-2.1",
        "LGPL-2.1+",
        "LGPL-2.1-only",
        "LGPL-2.1-or-later",
        "MIT",
        "PSF-2.0",
        "Python-2.0",
        "Unlicense",
        "Zlib",
    )
)

# SPDX identifiers the checker recognises but rejects. An identifier in neither set is
# not recognised: the expression is unreadable rather than false, so a misspelt or
# invented identifier never hides behind an OR.
REJECTED = frozenset(
    s.lower()
    for s in (
        "AFL-3.0",
        "AGPL-3.0",
        "AGPL-3.0-only",
        "AGPL-3.0-or-later",
        "Apache-1.1",
        "Apache-2.0",
        "Artistic-1.0",
        "Artistic-2.0",
        "BSD-3-Clause-Open-MPI",
        "BSD-4-Clause",
        "BSL-1.0",
        "CC-BY-4.0",
        "CC-BY-SA-4.0",
        "CDDL-1.0",
        "CNRI-Python",
        "ECL-2.0",
        "EPL-1.0",
        "EPL-2.0",
        "EUPL-1.2",
        "GPL-1.0",
        "GPL-1.0-only",
        "GPL-1.0-or-later",
        "GPL-3.0",
        "GPL-3.0+",
        "GPL-3.0-only",
        "GPL-3.0-or-later",
        "HPND",
        "LGPL-3.0",
        "LGPL-3.0+",
        "LGPL-3.0-only",
        "LGPL-3.0-or-later",
        "MIT-CMU",
        "MPL-1.1",
        "MPL-2.0",
        "MS-PL",
        "OFL-1.1",
        "OpenSSL",
        "PostgreSQL",
        "Unicode-3.0",
        "Unicode-DFS-2016",
        "UPL-1.0",
        "W3C",
        "WTFPL",
        "X11",
        "ZPL-2.1",
    )
)

# SPDX licence exceptions accepted after WITH. An exception only adds permissions, so
# `X WITH e` is judged on X; an unknown exception makes the expression unreadable.
EXCEPTIONS = frozenset(
    s.lower()
    for s in (
        "Autoconf-exception-3.0",
        "Bison-exception-2.2",
        "Classpath-exception-2.0",
        "Font-exception-2.0",
        "GCC-exception-2.0",
        "GCC-exception-3.1",
        "Linux-syscall-note",
        "LLVM-exception",
        "OpenJDK-assembly-exception-1.0",
        "Qt-GPL-exception-1.0",
    )
)

# Trove classifiers that name exactly one SPDX licence. "BSD License" is not here: it
# does not say which BSD, and BSD-4-Clause is incompatible.
CLASSIFIERS = {
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "License :: OSI Approved :: zlib/libpng License": "Zlib",
    "License :: OSI Approved :: The Unlicense (Unlicense)": "Unlicense",
    "License :: CC0 1.0 Universal (CC0 1.0) Public Domain Dedication": "CC0-1.0",
    "License :: OSI Approved :: GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "License :: OSI Approved :: GNU General Public License v2 or later (GPLv2+)": (
        "GPL-2.0-or-later"
    ),
    "License :: OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)": (
        "LGPL-2.0-only"
    ),
    "License :: OSI Approved :: GNU Lesser General Public License v2 or later (LGPLv2+)": (
        "LGPL-2.0-or-later"
    ),
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    "License :: OSI Approved :: GNU General Public License v3 or later (GPLv3+)": (
        "GPL-3.0-or-later"
    ),
}

_TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+:-]+)")
_ID = re.compile(r"(?:LicenseRef-|DocumentRef-[A-Za-z0-9.-]+:LicenseRef-)?[A-Za-z0-9.+-]+")
_REF = re.compile(r"(?:DocumentRef-[A-Za-z0-9.-]+:)?LicenseRef-[A-Za-z0-9.-]+")
_OPERATORS = {"and", "or", "with"}
# `License` values that old tools wrote when no licence was stated.
_PLACEHOLDERS = {"UNKNOWN", "NONE"}
# A declaration longer than this is shown by length and hash, not quoted.
_SHOWN = 120


class ExpressionError(ValueError):
    """Text that is not a well-formed SPDX license expression."""


class UnknownIdentifier(ExpressionError):
    """A well-formed expression naming an identifier or exception the checker does not know.

    Unlike other malformed text, it is never read past: a `License` field shaped like an
    SPDX expression is the declaration, even when it cannot be judged.
    """


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None or match.end() == pos:
            raise ExpressionError(f"unexpected text at {pos}: {text[pos : pos + 20]!r}")
        tokens.append(match.group(1))
        pos = match.end()
    if not tokens:
        raise ExpressionError("empty expression")
    return tokens


def evaluate(expression: str, allowed: frozenset[str] = ALLOWED) -> bool:
    """True when the SPDX `expression` is satisfiable from `allowed` alone.

    Raises ExpressionError when it is not well formed.
    """
    tokens = _tokens(expression)
    pos = 0
    # Unrecognised identifiers are collected, not raised at once: only text that is a
    # well-formed expression throughout is an UnknownIdentifier; anything else is prose.
    unknown: list[str] = []

    def peek() -> str | None:
        return tokens[pos].lower() if pos < len(tokens) else None

    def take() -> str:
        nonlocal pos
        if pos >= len(tokens):
            raise ExpressionError("expression ends early")
        pos += 1
        return tokens[pos - 1]

    def licence() -> bool:
        word = take()
        if word == "(":
            value = disjunction()
            if take() != ")":
                raise ExpressionError("unbalanced parenthesis")
            return value
        if word == ")" or word.lower() in _OPERATORS or not _ID.fullmatch(word):
            raise ExpressionError(f"expected a licence identifier, got {word!r}")
        known = word.lower() in allowed or word.lower() in REJECTED
        if not known and not _REF.fullmatch(word):
            unknown.append(word)
        if peek() == "with":
            take()
            exception = take()
            if exception in "()" or exception.lower() in _OPERATORS:
                raise ExpressionError(f"expected a licence exception, got {exception!r}")
            if exception.lower() not in EXCEPTIONS:
                unknown.append(exception)
        return word.lower() in allowed

    def conjunction() -> bool:
        value = licence()
        while peek() == "and":
            take()
            value = licence() and value
        return value

    def disjunction() -> bool:
        value = conjunction()
        while peek() == "or":
            take()
            value = conjunction() or value
        return value

    result = disjunction()
    if pos != len(tokens):
        raise ExpressionError(f"unexpected {tokens[pos]!r}")
    if unknown:
        raise UnknownIdentifier(f"not a recognised SPDX identifier or exception: {unknown}")
    return result


@dataclass(frozen=True)
class Declaration:
    """What one distribution says about its licence, and how it was read."""

    source: str  # "License-Expression", "License", "classifiers", or "none"
    text: str  # exactly as the metadata states it ("" for none)
    expression: str | None  # the SPDX expression judged, or None if unreadable

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


class Metadata(Protocol):
    """The part of a distribution's metadata the checker reads (an email Message)."""

    def get(self, name: str, failobj: None = None) -> str | None: ...
    def get_all(self, name: str, failobj: None = None) -> list[str] | None: ...


def _license_field(field: str) -> Declaration | None:
    """The declaration a `License` field makes on its own, or None to read the classifiers."""
    if not field:
        return None
    try:
        evaluate(field)
    except UnknownIdentifier:
        # Shaped like an expression: it is the declaration, unreadable as it stands.
        # Only the legacy placeholder for "not stated" is read past.
        if field.upper() in _PLACEHOLDERS:
            return None
        return Declaration("License", field, None)
    except ExpressionError:
        return None  # prose, such as a copyright notice: the classifiers say more
    return Declaration("License", field, field)


def declaration(metadata: Metadata) -> Declaration:
    """Read the licence a distribution declares, in the order the module docstring gives."""
    expressions = metadata.get_all("License-Expression") or []
    if expressions:  # present but empty is unreadable, not absent
        if len(expressions) > 1:  # malformed: no single declaration to judge
            return Declaration("License-Expression", "\n".join(expressions), None)
        return Declaration("License-Expression", expressions[0], expressions[0].strip())
    field = (metadata.get("License") or "").strip()
    from_field = _license_field(field)
    if from_field is not None:
        return from_field
    classifiers = [
        c for c in metadata.get_all("Classifier") or [] if c.startswith("License ::")
    ]
    if classifiers:
        # The License field, when present, is part of what an exception pins, even
        # though only the classifiers are judged: licence text can change behind an
        # unchanged classifier.
        text = "; ".join(classifiers)
        if field:
            text = f"License: {field}\nClassifiers: {text}"
        ids = [CLASSIFIERS.get(c) for c in classifiers]
        judged = " AND ".join(str(i) for i in ids) if all(ids) else None
        return Declaration("classifiers", text, judged)
    if field:
        return Declaration("License", field, None)
    return Declaration("none", "", None)


@dataclass(frozen=True)
class LicenceException:
    """One reviewed entry of the exceptions table."""

    name: str
    licence: str
    required_by: str
    reason: str
    declared: str | None
    declared_sha256: frozenset[str]

    def matches(self, found: Declaration) -> bool:
        if self.declared is not None:
            return found.text == self.declared
        return found.sha256 in self.declared_sha256


def normalise(name: str) -> str:
    """PEP 503 name normalisation."""
    return re.sub(r"[-_.]+", "-", name).lower()


class TableError(ValueError):
    """The exceptions table in pyproject.toml is malformed."""


def load_exceptions(pyproject: Path) -> dict[str, LicenceException]:
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    rows = data.get("tool", {}).get("autobook", {}).get("licence-exceptions", [])
    if not isinstance(rows, list):
        raise TableError("[tool.autobook] licence-exceptions must be an array of tables")
    required = {"name", "licence", "required-by", "reason"}
    table: dict[str, LicenceException] = {}
    for i, row in enumerate(rows):
        where = f"licence-exceptions[{i}]"
        if not isinstance(row, dict):
            raise TableError(f"{where}: not a table")
        missing = required - row.keys()
        if missing:
            raise TableError(f"{where}: missing {', '.join(sorted(missing))}")
        unknown = row.keys() - required - {"declared", "declared-sha256"}
        if unknown:
            raise TableError(f"{where}: unknown key {', '.join(sorted(unknown))}")
        if ("declared" in row) == ("declared-sha256" in row):
            raise TableError(f"{where}: give exactly one of declared, declared-sha256")
        sha = row.get("declared-sha256", [])
        # One hash, or several: the declaration a dependency states can differ by the
        # interpreter it resolves for (scipy on Python 3.11), each reviewed.
        hashes = [sha] if isinstance(sha, str) else sha
        others = [v for k, v in row.items() if k != "declared-sha256"]
        if not all(isinstance(v, str) and v.strip() for v in others):
            raise TableError(f"{where}: every value must be a non-empty string")
        if "declared-sha256" in row and not (
            isinstance(hashes, list)
            and hashes
            and all(isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes)
        ):
            raise TableError(
                f"{where}: declared-sha256 must be a lowercase sha256 or a non-empty list"
            )
        name = normalise(row["name"])
        if name in table:
            raise TableError(f"{where}: {row['name']} is listed twice")
        table[name] = LicenceException(
            name=name,
            licence=row["licence"],
            required_by=row["required-by"],
            reason=row["reason"],
            declared=row.get("declared"),
            declared_sha256=frozenset(hashes),
        )
    return table


@dataclass(frozen=True)
class Distribution:
    name: str
    version: str
    declaration: Declaration
    requires: frozenset[str] = frozenset()  # normalised names of its runtime requirements


def installed() -> list[Distribution]:
    found: dict[str, Distribution] = {}
    for dist in importlib.metadata.distributions():
        name = normalise(dist.metadata["Name"] or "")
        if name and name not in found:
            metadata = cast("Metadata", dist.metadata)
            requires = frozenset(
                normalise(m.group(1))
                for r in dist.requires or []
                if "extra" not in r and (m := re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", r))
            )
            found[name] = Distribution(name, dist.version, declaration(metadata), requires)
    return sorted(found.values(), key=lambda d: d.name)


def judge(dist: Distribution) -> bool | None:
    """True or False for a readable licence, None for one that cannot be read."""
    if dist.declaration.expression is None:
        return None
    try:
        return evaluate(dist.declaration.expression)
    except ExpressionError:
        return None


def direct_dependencies(pyproject: Path) -> frozenset[str]:
    """Normalised names of `[project].dependencies`."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    names = set()
    for requirement in data.get("project", {}).get("dependencies", []):
        match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
        if match is None:
            raise TableError(f"cannot read the dependency {requirement!r}")
        names.add(normalise(match.group(1)))
    return frozenset(names)


def _dynamic_importers(tree: ast.AST) -> tuple[set[str], dict[str, str]]:
    """Names bound to a module that offers an import function, and to such a function.

    Follows `import importlib as il`, `from importlib import import_module as im` and the
    `builtins` spellings, so an alias does not hide a dynamic import.
    """
    modules = {"importlib", "builtins"}
    functions = {"__import__": "__import__"}  # bound name -> the function it is
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in ("importlib", "builtins"):
                    modules.add(a.asname or a.name)
        elif isinstance(node, ast.ImportFrom) and node.module in ("importlib", "builtins"):
            for a in node.names:
                if a.name in ("import_module", "__import__"):
                    functions[a.asname or a.name] = a.name
    return modules, functions


def _literal(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _argument(call: ast.Call, position: int, keyword: str) -> tuple[bool, ast.expr | None]:
    """(given, value) of an argument passed by position or by keyword."""
    if len(call.args) > position:
        return True, call.args[position]
    for kw in call.keywords:
        if kw.arg == keyword:
            return True, kw.value
    return False, None


def _dynamic_target(call: ast.Call, function: str) -> str | None:
    """The top-level module a dynamic import call loads, or None if it cannot be said.

    `import_module(name, package)` resolves a relative name against `package`;
    `__import__(name, globals, locals, fromlist, level)` is relative when `level` is not 0.
    """
    if any(isinstance(a, ast.Starred) for a in call.args) or any(
        kw.arg is None for kw in call.keywords
    ):
        return None  # *args or **kwargs: the arguments cannot be read
    _, name_node = _argument(call, 0, "name")
    name = _literal(name_node)
    if name is None:
        return None
    if function == "__import__":
        given, level = _argument(call, 4, "level")
        if given and not (isinstance(level, ast.Constant) and level.value == 0):
            return None  # relative to the caller's package, which the call does not name
        return name.split(".")[0] or None
    if not name.startswith("."):
        return name.split(".")[0] or None
    _, package_node = _argument(call, 1, "package")
    return _relative_top(_literal(package_node))


def _relative_top(package: str | None) -> str | None:
    """The top-level module a relative `import_module` name resolves to under `package`."""
    if not package or package.startswith("."):
        return None
    return package.split(".")[0]


def imported_modules(tree: ast.AST) -> list[tuple[int, str | None]]:
    """(line, top-level module) for each absolute import in `tree`.

    Covers import statements anywhere (in functions, behind a `try`) and calls to
    `importlib.import_module` or `__import__` under any alias. A dynamic import whose
    name is not a string literal gives None: nothing can say what it loads.
    Shared with tests/test_import_boundary.py.
    """
    modules, functions = _dynamic_importers(tree)
    found: list[tuple[int, str | None]] = []
    called: set[int] = set()  # the func nodes of the dynamic-import calls read below
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, a.name.split(".")[0]) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.append((node.lineno, node.module.split(".")[0]))
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id in modules
                and func.attr in ("import_module", "__import__")
            ):
                function = func.attr
            elif isinstance(func, ast.Name) and func.id in functions:
                function = functions[func.id]
            else:
                continue
            called.add(id(func))
            found.append((node.lineno, _dynamic_target(node, function)))
    # An import function used any other way (`load = import_module`, passed as an
    # argument) cannot be followed, nor can an importer module bound to another name
    # (`loader = importlib`): each counts as a dynamic import of unknown target.
    attribute_bases = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Name)
            and node.id in modules
            and id(node) not in attribute_bases
            and isinstance(node.ctx, ast.Load)
        ):
            found.append((node.lineno, None))
            continue
        escaped = (isinstance(node, ast.Name) and node.id in functions) or (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
            and node.attr in ("import_module", "__import__")
        )
        if escaped and id(node) not in called and isinstance(node, ast.expr):
            found.append((node.lineno, None))
    return found


def imported_distributions(src: Path, owners: Mapping[str, list[str]]) -> frozenset[str]:
    """Normalised names of the distributions that Autobook's own code imports.

    `owners` maps a top-level module to the distributions providing it
    (`importlib.metadata.packages_distributions()`). A non-literal dynamic import is
    refused by tests/test_import_boundary.py and is not seen here.
    """
    names: set[str] = set()
    for path in sorted(src.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for _, module in imported_modules(tree):
            if module is not None:
                names.update(normalise(d) for d in owners.get(module, []))
    return frozenset(names)


def check(
    dists: Iterable[Distribution],
    exceptions: Mapping[str, LicenceException],
    direct: frozenset[str] = frozenset(),
) -> list[str]:
    """Every problem, one line each; empty when all distributions pass.

    `direct` holds the distributions Autobook depends on or imports itself: ADR-0005's
    rule holds for them with no exception.
    """
    dists = list(dists)
    by_name = {d.name: d for d in dists}
    problems: list[str] = []
    seen: set[str] = set()
    for dist in dists:
        seen.add(dist.name)
        verdict = judge(dist)
        decl = dist.declaration
        shown = (
            f"{decl.source}: {decl.text!r}"
            if len(decl.text) <= _SHOWN
            else (f"{decl.source}: {len(decl.text)} characters, sha256 {decl.sha256}")
        )
        exception = exceptions.get(dist.name)
        if exception is not None and dist.name in direct:
            problems.append(
                f"{dist.name} {dist.version}: Autobook depends on or imports it directly, so "
                "no licence exception may cover it (ADR-0005, ADR-0007)"
            )
            continue
        if exception is not None:
            parent = by_name.get(normalise(exception.required_by))
            if parent is None or dist.name not in parent.requires:
                problems.append(
                    f"{dist.name} {dist.version}: its licence exception says "
                    f"{exception.required_by} requires it, which is no longer so; "
                    "re-review the exception"
                )
                continue
            if verdict is True:
                problems.append(
                    f"{dist.name} {dist.version}: passes on its own ({shown}); "
                    "remove its licence exception"
                )
            elif not exception.matches(decl):
                problems.append(
                    f"{dist.name} {dist.version}: its licence declaration changed since the "
                    f"exception was reviewed; now {shown}. Re-verify the licence and "
                    "update the exception"
                )
            continue
        if verdict is True:
            continue
        reason = "is not compatible with GPLv2" if verdict is False else "cannot be read"
        problems.append(f"{dist.name} {dist.version}: licence {reason} ({shown})")
    for name in sorted(exceptions.keys() - seen):
        problems.append(f"{name}: licence exception for a distribution that is not installed")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pyproject", type=Path, default=Path("pyproject.toml"))
    parser.add_argument("--src", type=Path, default=Path("src"))
    args = parser.parse_args(argv)
    try:
        exceptions = load_exceptions(args.pyproject)
        direct = direct_dependencies(args.pyproject)
    except (TableError, tomllib.TOMLDecodeError) as err:
        print(f"check_licences: {args.pyproject}: {err}")
        return 2
    if not args.src.is_dir():
        print(f"check_licences: {args.src}: not a directory")
        return 2
    owners = importlib.metadata.packages_distributions()
    direct |= imported_distributions(args.src, owners)
    dists = installed()
    problems = check(dists, exceptions, direct)
    for problem in problems:
        print(problem)
    excepted = sum(1 for d in dists if d.name in exceptions)
    print(
        f"check_licences: {len(dists)} distributions, {excepted} by reviewed exception, "
        f"{len(problems)} problems"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
