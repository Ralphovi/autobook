"""Tests for check_licences.py. Standard library only; run by `nox -s licences`."""

from __future__ import annotations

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


def exception(name: str, **declared: str) -> cl.LicenceException:
    return cl.LicenceException(
        name=name,
        licence="BSD-3-Clause",
        required_by="x",
        reason="reviewed",
        declared=declared.get("declared"),
        declared_sha256=declared.get("sha"),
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


class Declaration(unittest.TestCase):
    def test_license_expression_comes_first(self) -> None:
        d = cl.declaration(meta(expression="MIT", licence="Apache-2.0"))
        self.assertEqual((d.source, d.expression), ("License-Expression", "MIT"))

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
        self.assertEqual(cl.check([d], {"regex": ex}), [])

    def test_exception_by_sha256_passes(self) -> None:
        text = "Copyright (c) 2001 X\n" + "long licence text " * 20
        d = dist("scipy", licence=text)
        sha = hashlib.sha256(text.strip().encode()).hexdigest()
        self.assertEqual(cl.check([d], {"scipy": exception("scipy", sha=sha)}), [])

    def test_exception_whose_declaration_drifted_fails(self) -> None:
        d = dist("regex", expression="Apache-2.0")
        ex = exception("regex", declared="Apache-2.0 AND CNRI-Python")
        (problem,) = cl.check([d], {"regex": ex})
        self.assertIn("declaration changed", problem)

    def test_exception_for_a_passing_distribution_fails(self) -> None:
        (problem,) = cl.check(
            [dist("a", expression="MIT")], {"a": exception("a", declared="MIT")}
        )
        self.assertIn("remove its licence exception", problem)

    def test_exception_for_a_missing_distribution_fails(self) -> None:
        (problem,) = cl.check([], {"gone": exception("gone", declared="X")})
        self.assertIn("not installed", problem)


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

    def test_duplicate_names_are_refused(self) -> None:
        row = self.ROW + 'declared = "a"\n'
        with self.assertRaises(cl.TableError):
            self.load(row + row.replace("Py_Thing", "py.thing"))


if __name__ == "__main__":
    unittest.main()
