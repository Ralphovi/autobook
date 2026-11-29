"""The import boundary of AGENTS.md, checked over the source tree.

- Only the ledger package (`src/autobook/book/`) imports `beancount`.
- Nothing in `src/` imports `gnucash` or `ofxstatement`.

ruff's banned-api rule covers the last two, but it cannot allow a module in one
package only, so the `beancount` rule needs this test. It reads every module's syntax
tree rather than importing it: an import inside a function, behind a `try`, or through
`importlib.import_module` / `__import__` with a literal name counts as well. A dynamic
import whose name is not a literal is refused outright in `src/`, because nothing could
check it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
LEDGER_PACKAGE = SRC / "autobook" / "book"
NOWHERE = ("gnucash", "ofxstatement")


def _dynamic_importers(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Names bound to a module that offers an import function, and to such a function.

    Follows `import importlib as il`, `from importlib import import_module as im` and the
    `builtins` spellings, so an alias does not hide a dynamic import.
    """
    modules = {"importlib", "builtins"}
    functions = {"__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in ("importlib", "builtins"):
                    modules.add(a.asname or a.name)
        elif isinstance(node, ast.ImportFrom) and node.module in ("importlib", "builtins"):
            for a in node.names:
                if a.name in ("import_module", "__import__"):
                    functions.add(a.asname or a.name)
    return modules, functions


def imported(tree: ast.AST) -> list[tuple[int, str | None]]:
    """(line, top-level module name) for each import; None for a non-literal dynamic one."""
    modules, functions = _dynamic_importers(tree)
    found: list[tuple[int, str | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, a.name.split(".")[0]) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.append((node.lineno, node.module.split(".")[0]))
        elif isinstance(node, ast.Call):
            func = node.func
            dynamic = (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id in modules
                and func.attr in ("import_module", "__import__")
            ) or (isinstance(func, ast.Name) and func.id in functions)
            if not dynamic:
                continue
            arg = node.args[0] if node.args else None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append((node.lineno, arg.value.lstrip(".").split(".")[0] or None))
            else:
                found.append((node.lineno, None))
    return found


def violations(path: Path, source: str) -> list[str]:
    in_ledger = path.is_relative_to(LEDGER_PACKAGE)
    problems = []
    for line, name in imported(ast.parse(source, filename=str(path))):
        where = f"{path.relative_to(SRC.parent)}:{line}"
        if name is None:
            problems.append(f"{where}: dynamic import with a non-literal name")
        elif name in NOWHERE:
            problems.append(f"{where}: imports {name}")
        elif name == "beancount" and not in_ledger:
            problems.append(f"{where}: imports beancount outside the ledger package")
    return problems


def test_source_tree_respects_the_import_boundary() -> None:
    modules = sorted(SRC.rglob("*.py"))
    assert len(modules) > 10, "the source tree was not found"
    problems = [p for m in modules for p in violations(m, m.read_text(encoding="utf-8"))]
    assert problems == [], "\n".join(problems)


PIPELINE = SRC / "autobook" / "pipeline" / "x.py"
LEDGER = LEDGER_PACKAGE / "x.py"


@pytest.mark.parametrize(
    "source",
    [
        "import beancount",
        "import beancount.loader as l",
        "from beancount.core import data",
        "def f():\n    import beancount",
        "try:\n    import beancount\nexcept ImportError:\n    pass",
        "import importlib\nimportlib.import_module('beancount.loader')",
        "from importlib import import_module\nimport_module('beancount')",
        "__import__('beancount')",
        "import importlib as il\nil.import_module('beancount')",
        "from importlib import import_module as im\nim('beancount')",
        "import builtins\nbuiltins.__import__('beancount')",
        "from builtins import __import__ as imp\nimp('beancount')",
    ],
)
def test_beancount_outside_the_ledger_package_is_caught(source: str) -> None:
    assert violations(PIPELINE, source)
    assert violations(LEDGER, source) == []


@pytest.mark.parametrize("name", NOWHERE)
def test_gnucash_and_ofxstatement_are_caught_everywhere(name: str) -> None:
    for path in (PIPELINE, LEDGER):
        assert violations(path, f"import {name}.x")
        assert violations(path, f"from {name} import y")


def test_non_literal_dynamic_import_is_caught() -> None:
    assert violations(PIPELINE, "import importlib\nimportlib.import_module(name)")


def test_relative_and_unrelated_imports_pass() -> None:
    source = "from . import beancount\nfrom .beancount import x\nimport json\nimport autobook"
    assert violations(PIPELINE, source) == []
