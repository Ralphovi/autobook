"""Tests for check_licences.py. Standard library only; run by `nox -s licences`."""

from __future__ import annotations

import ast
import email.message
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_licences as cl


def meta(
    expression: str | None = None, licence: str | None = None, classifiers: tuple[str, ...] = ()
) -> email.message.Message:
    msg = email.message.Message()
    if expression is not None:
        msg["License-Expression"] = expression
    if licence is not None:
        msg["License"] = licence
    for c in classifiers:
        msg["Classifier"] = c
    return msg


def dist(
    name: str,
    expression: str | None = None,
    licence: str | None = None,
    classifiers: tuple[str, ...] = (),
) -> cl.Distribution:
    return cl.Distribution(name, "1.0", cl.declaration(meta(expression, licence, classifiers)))


PARENT = "parent"


def requiring(*names: str) -> cl.Distribution:
    """The distribution every test exception names as `required-by`."""
    return cl.Distribution(
        PARENT, "1.0", cl.declaration(meta(expression="MIT")), frozenset(names)
    )


def exception(name: str, **declared: str) -> cl.LicenceException:
    return cl.LicenceException(
        name=name,
        licence="BSD-3-Clause",
        required_by=PARENT,
        reason="reviewed",
        declared=declared.get("declared"),
        declared_sha256=frozenset([declared["sha"]]) if "sha" in declared else frozenset(),
    )


class Evaluate(unittest.TestCase):
    def test_allowed_identifiers_pass(self) -> None:
        for expr in ("MIT", "BSD-3-Clause", "GPL-2.0-only", "GPL-2.0-or-later", "LGPL-2.1+"):
            self.assertTrue(cl.evaluate(expr), expr)

    def test_incompatible_identifiers_fail(self) -> None:
        for expr in (
            "Apache-2.0",
            "GPL-3.0-or-later",
            "LGPL-3.0-only",
            "MPL-2.0",
            "BSD-4-Clause",
        ):
            self.assertFalse(cl.evaluate(expr), expr)

    def test_identifiers_are_case_insensitive(self) -> None:
        self.assertTrue(cl.evaluate("mit"))

    def test_or_takes_either_side(self) -> None:
        self.assertTrue(cl.evaluate("Apache-2.0 OR BSD-2-Clause"))
        self.assertTrue(cl.evaluate("MIT or Apache-2.0"))
        self.assertFalse(cl.evaluate("Apache-2.0 OR GPL-3.0-only"))

    def test_and_needs_both(self) -> None:
        self.assertTrue(cl.evaluate("BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0"))
        self.assertFalse(cl.evaluate("Apache-2.0 AND CNRI-Python"))
        self.assertFalse(cl.evaluate("MIT AND Apache-2.0"))

    def test_and_binds_tighter_than_or(self) -> None:
        self.assertTrue(cl.evaluate("MIT OR Apache-2.0 AND GPL-3.0-only"))
        self.assertFalse(cl.evaluate("(MIT OR Apache-2.0) AND GPL-3.0-only"))

    def test_with_is_judged_on_the_licence(self) -> None:
        self.assertTrue(cl.evaluate("GPL-2.0-or-later WITH Classpath-exception-2.0"))
        self.assertFalse(cl.evaluate("GPL-3.0-only WITH GCC-exception-3.1"))

    def test_licence_refs_fail(self) -> None:
        self.assertFalse(cl.evaluate("LicenseRef-Proprietary"))

    def test_malformed_expressions_raise(self) -> None:
        for expr in (
            "",
            "MIT AND",
            "(MIT",
            "MIT)",
            "AND MIT",
            "MIT OR OR BSD-3-Clause",
            "Copyright (c) 2001 Someone, Inc.",
            "MIT WITH",
        ):
            with self.assertRaises(cl.ExpressionError, msg=expr):
                cl.evaluate(expr)


class Identifiers(unittest.TestCase):
    def test_unrecognised_identifiers_are_unreadable_not_false(self) -> None:
        for expr in ("MIT OR made-up", "made-up", "Apache-2.0 OR Nonsense-1.0"):
            with self.assertRaises(cl.ExpressionError, msg=expr):
                cl.evaluate(expr)

    def test_unknown_licence_exception_is_unreadable(self) -> None:
        with self.assertRaises(cl.ExpressionError):
            cl.evaluate("MIT WITH NotAnException")

    def test_licence_refs_are_recognised_and_rejected(self) -> None:
        self.assertFalse(cl.evaluate("LicenseRef-Custom OR Apache-2.0"))
        self.assertTrue(cl.evaluate("LicenseRef-Custom OR MIT"))

    def test_allowed_and_rejected_sets_do_not_overlap(self) -> None:
        self.assertEqual(cl.ALLOWED & cl.REJECTED, frozenset())

    def test_every_classifier_maps_to_a_recognised_identifier(self) -> None:
        for spdx in cl.CLASSIFIERS.values():
            cl.evaluate(spdx)


class Declaration(unittest.TestCase):
    def test_license_expression_comes_first(self) -> None:
        d = cl.declaration(meta(expression="MIT", licence="Apache-2.0"))
        self.assertEqual((d.source, d.expression), ("License-Expression", "MIT"))

    def test_duplicate_license_expressions_are_unreadable(self) -> None:
        msg = meta(expression="MIT")
        msg["License-Expression"] = "GPL-3.0-only"
        self.assertIsNone(cl.declaration(msg).expression)

    def test_empty_license_expression_is_unreadable(self) -> None:
        d = cl.declaration(
            meta(expression="", classifiers=("License :: OSI Approved :: MIT License",))
        )
        self.assertEqual(d.source, "License-Expression")
        self.assertIsNone(cl.judge(cl.Distribution("a", "1", d)))

    def test_importlib_attributes_are_not_escapes(self) -> None:
        tree = ast.parse("import importlib\nimportlib.metadata.version('x')")
        self.assertEqual(cl.imported_modules(tree), [(1, "importlib")])

    def test_spdx_shaped_license_field_is_read(self) -> None:
        d = cl.declaration(meta(licence="GPL-2.0-only"))
        self.assertEqual((d.source, d.expression), ("License", "GPL-2.0-only"))

    def test_licence_text_falls_through_to_classifiers(self) -> None:
        d = cl.declaration(
            meta(
                licence="Copyright (c) 2001 X\nlong text",
                classifiers=("License :: OSI Approved :: MIT License",),
            )
        )
        self.assertEqual((d.source, d.expression), ("classifiers", "MIT"))

    def test_unknown_license_field_falls_through_to_classifiers(self) -> None:
        d = cl.declaration(
            meta(licence="UNKNOWN", classifiers=("License :: OSI Approved :: MIT License",))
        )
        self.assertEqual((d.source, d.expression), ("classifiers", "MIT"))

    def test_spdx_shaped_license_with_an_unknown_id_is_not_read_past(self) -> None:
        d = cl.declaration(
            meta(
                licence="Apache-2.0 AND BSD-2-Clause-Typo",
                classifiers=("License :: OSI Approved :: MIT License",),
            )
        )
        self.assertEqual((d.source, d.expression), ("License", None))

    def test_licence_text_is_pinned_with_the_classifiers(self) -> None:
        bsd = ("License :: OSI Approved :: BSD License",)
        a = cl.declaration(meta(licence="Copyright 2001 A\nterms one", classifiers=bsd))
        b = cl.declaration(meta(licence="Copyright 2001 A\nterms two", classifiers=bsd))
        self.assertIn("terms one", a.text)
        self.assertNotEqual(a.sha256, b.sha256)

    def test_generic_bsd_classifier_cannot_be_read(self) -> None:
        d = cl.declaration(meta(classifiers=("License :: OSI Approved :: BSD License",)))
        self.assertEqual(d.source, "classifiers")
        self.assertIsNone(d.expression)

    def test_several_classifiers_are_read_as_and(self) -> None:
        d = cl.declaration(
            meta(
                classifiers=(
                    "License :: OSI Approved :: MIT License",
                    "License :: OSI Approved :: Apache Software License",
                )
            )
        )
        self.assertEqual(d.expression, "MIT AND Apache-2.0")

    def test_unparseable_license_without_classifiers_cannot_be_read(self) -> None:
        d = cl.declaration(meta(licence="see LICENSE file"))
        self.assertEqual(
            (d.source, d.text, d.expression), ("License", "see LICENSE file", None)
        )

    def test_no_declaration(self) -> None:
        d = cl.declaration(meta())
        self.assertEqual((d.source, d.expression), ("none", None))


class Check(unittest.TestCase):
    def test_compatible_distributions_pass(self) -> None:
        self.assertEqual(
            cl.check([dist("a", expression="MIT"), dist("b", licence="ISC")], {}), []
        )

    def test_incompatible_distribution_fails(self) -> None:
        (problem,) = cl.check([dist("regex", expression="Apache-2.0 AND CNRI-Python")], {})
        self.assertIn("regex 1.0: licence is not compatible with GPLv2", problem)

    def test_unreadable_distribution_fails(self) -> None:
        (problem,) = cl.check(
            [dist("scipy", classifiers=("License :: OSI Approved :: BSD License",))], {}
        )
        self.assertIn("cannot be read", problem)

    def test_exception_with_matching_declaration_passes(self) -> None:
        d = dist("regex", expression="Apache-2.0 AND CNRI-Python")
        ex = exception("regex", declared="Apache-2.0 AND CNRI-Python")
        self.assertEqual(cl.check([d, requiring("regex")], {"regex": ex}), [])

    def test_exception_by_sha256_passes(self) -> None:
        text = "Copyright (c) 2001 X\n" + "long licence text " * 20
        d = dist("scipy", licence=text)
        sha = hashlib.sha256(text.strip().encode()).hexdigest()
        self.assertEqual(
            cl.check([d, requiring("scipy")], {"scipy": exception("scipy", sha=sha)}), []
        )

    def test_exception_whose_declaration_drifted_fails(self) -> None:
        d = dist("regex", expression="Apache-2.0")
        ex = exception("regex", declared="Apache-2.0 AND CNRI-Python")
        (problem,) = cl.check([d, requiring("regex")], {"regex": ex})
        self.assertIn("declaration changed", problem)

    def test_exception_for_a_passing_distribution_fails(self) -> None:
        (problem,) = cl.check(
            [dist("a", expression="MIT"), requiring("a")], {"a": exception("a", declared="MIT")}
        )
        self.assertIn("remove its licence exception", problem)

    def test_exception_whose_parent_no_longer_requires_it_fails(self) -> None:
        d = dist("regex", expression="Apache-2.0 AND CNRI-Python")
        ex = exception("regex", declared="Apache-2.0 AND CNRI-Python")
        for parents in ([], [requiring("other")]):
            (problem,) = cl.check([d, *parents], {"regex": ex})
            self.assertIn("no longer so", problem)

    def test_exception_for_a_missing_distribution_fails(self) -> None:
        (problem,) = cl.check([], {"gone": exception("gone", declared="X")})
        self.assertIn("not installed", problem)


class Direct(unittest.TestCase):
    def test_exception_for_a_direct_dependency_fails(self) -> None:
        d = dist("regex", expression="Apache-2.0 AND CNRI-Python")
        ex = exception("regex", declared="Apache-2.0 AND CNRI-Python")
        (problem,) = cl.check([d], {"regex": ex}, frozenset({"regex"}))
        self.assertIn("no licence exception may cover it", problem)

    def test_a_compatible_direct_dependency_passes(self) -> None:
        self.assertEqual(cl.check([dist("a", expression="MIT")], {}, frozenset({"a"})), [])

    def test_direct_dependencies_are_read_and_normalised(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pyproject.toml"
            path.write_text(
                "[project]\n"
                'dependencies = ["scikit-learn>=1.5", "Py_Thing[x] ; python_version>\'3\'"]\n',
                encoding="utf-8",
            )
            self.assertEqual(cl.direct_dependencies(path), {"scikit-learn", "py-thing"})

    def test_imports_from_src_are_mapped_to_distributions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "a.py").write_text(
                "import sklearn.neighbors\nfrom regex import x\nfrom . import y\nimport json\n",
                encoding="utf-8",
            )
            owners = {"sklearn": ["scikit-learn"], "regex": ["regex"], "json": []}
            self.assertEqual(cl.imported_distributions(src, owners), {"scikit-learn", "regex"})


class DynamicImports(unittest.TestCase):
    def test_literal_dynamic_imports_count_as_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "a.py").write_text(
                "import importlib as il\nil.import_module('regex.x')\n", encoding="utf-8"
            )
            self.assertEqual(cl.imported_distributions(src, {"regex": ["regex"]}), {"regex"})

    def targets(self, source: str) -> list[str | None]:
        return [
            m
            for _, m in cl.imported_modules(ast.parse(source))
            if m not in ("importlib", "builtins")
        ]

    def test_relative_dynamic_import_resolves_against_its_package(self) -> None:
        self.assertEqual(
            self.targets("import importlib\nimportlib.import_module('.x', 'pkg.a')"), ["pkg"]
        )
        self.assertEqual(
            self.targets(
                "import importlib\nimportlib.import_module('.loader', package='beancount')"
            ),
            ["beancount"],
        )
        self.assertEqual(
            self.targets("import importlib\nimportlib.import_module(name='regex')"), ["regex"]
        )

    def test_unresolvable_dynamic_imports_give_none(self) -> None:
        for source in (
            "import importlib\nimportlib.import_module('.x')",
            "import importlib\nimportlib.import_module('.x', pkg)",
            "import importlib\nimportlib.import_module(*args)",
            "import importlib\nimportlib.import_module(**kw)",
            "__import__('x', globals(), None, (), 1)",
            "__import__('x', level=n)",
        ):
            self.assertEqual(self.targets(source), [None], source)

    def test_import_function_used_other_than_as_a_call_gives_none(self) -> None:
        for source in (
            "from importlib import import_module\nload = import_module\nload('beancount')",
            "import importlib\nload = importlib.import_module",
            "load = __import__",
            "f(importlib.import_module)",
            "loader = importlib\nloader.import_module('beancount')",
            "f(importlib)",
        ):
            self.assertIn(None, self.targets("import importlib\n" + source), source)

    def test_absolute_dunder_import_is_read(self) -> None:
        self.assertEqual(self.targets("__import__('regex', level=0)"), ["regex"])
        self.assertEqual(
            self.targets("from builtins import __import__ as i\ni('regex')"), ["regex"]
        )


class Table(unittest.TestCase):
    def load(self, text: str) -> dict[str, cl.LicenceException]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pyproject.toml"
            path.write_text(text, encoding="utf-8")
            return cl.load_exceptions(path)

    ROW = (
        "[[tool.autobook.licence-exceptions]]\n"
        'name = "Py_Thing"\nlicence = "BSD-3-Clause"\nrequired-by = "x"\nreason = "r"\n'
    )

    def test_absent_table_is_empty(self) -> None:
        self.assertEqual(self.load("[project]\nname = 'x'\n"), {})

    def test_row_is_loaded_with_a_normalised_name(self) -> None:
        table = self.load(self.ROW + 'declared = "BSD"\n')
        self.assertEqual(list(table), ["py-thing"])

    def test_both_or_neither_declaration_is_refused(self) -> None:
        with self.assertRaises(cl.TableError):
            self.load(self.ROW)
        with self.assertRaises(cl.TableError):
            self.load(self.ROW + 'declared = "a"\ndeclared-sha256 = "' + "0" * 64 + '"\n')

    def test_missing_unknown_and_empty_keys_are_refused(self) -> None:
        for text in (
            '[[tool.autobook.licence-exceptions]]\nname = "x"\ndeclared = "a"\n',
            self.ROW + 'declared = "a"\nnote = "n"\n',
            self.ROW.replace('reason = "r"', 'reason = " "') + 'declared = "a"\n',
            self.ROW + 'declared-sha256 = "ABC"\n',
        ):
            with self.assertRaises(cl.TableError, msg=text):
                self.load(text)

    def test_several_reviewed_hashes_are_accepted(self) -> None:
        table = self.load(
            self.ROW + 'declared-sha256 = ["' + "a" * 64 + '", "' + "b" * 64 + '"]\n'
        )
        found = cl.Declaration("License", "x", None)
        self.assertFalse(table["py-thing"].matches(found))
        self.assertEqual(table["py-thing"].declared_sha256, {"a" * 64, "b" * 64})

    def test_empty_or_malformed_hash_list_is_refused(self) -> None:
        for value in ("[]", '["abc"]', "[1]"):
            with self.assertRaises(cl.TableError, msg=value):
                self.load(self.ROW + f"declared-sha256 = {value}\n")

    def test_duplicate_names_are_refused(self) -> None:
        row = self.ROW + 'declared = "a"\n'
        with self.assertRaises(cl.TableError):
            self.load(row + row.replace("Py_Thing", "py.thing"))


if __name__ == "__main__":
    unittest.main()
