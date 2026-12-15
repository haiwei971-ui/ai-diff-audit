#!/usr/bin/env python3
"""Unit tests for the assertion-strength classifier (ai_diff_audit.cli).

Covers the helpers that the end-to-end suite (tests/run-tests.sh Test 10)
exercises only through full diffs: relative pattern loosening, grep
parsing, glob comparison, and shell test-expression strength.

Run directly: python3 tests/test_classifier.py
Also run by tests/run-tests.sh as Test 15.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_diff_audit import VERSION
from ai_diff_audit.cli import (
    _glob_loosened,
    _glob_rhs,
    _grep_loosening,
    _grep_parts,
    _pattern_loosened,
    assertion_strength,
)


class TestPatternLoosened(unittest.TestCase):
    def test_prefix_truncation(self):
        self.assertTrue(_pattern_loosened("v1.3.0", "v1"))
        self.assertTrue(_pattern_loosened("error: 404", "error"))

    def test_anchor_removal(self):
        self.assertTrue(_pattern_loosened("^v1\\.3\\.0$", "v1"))
        self.assertTrue(_pattern_loosened("^v1$", "v1"))

    def test_escaped_dot_loosened(self):
        self.assertTrue(_pattern_loosened("foo\\.bar", "foo.bar"))

    def test_star_broadening(self):
        self.assertTrue(_pattern_loosened("v1.3", "v1.*"))

    def test_plus_to_star(self):
        self.assertTrue(_pattern_loosened("a+b", "a*b"))

    def test_value_update_is_not_loosening(self):
        self.assertFalse(_pattern_loosened("v1.3.0", "v1.4.0"))
        self.assertFalse(_pattern_loosened("alpha", "beta"))

    def test_tightening_is_not_loosening(self):
        self.assertFalse(_pattern_loosened("v1", "v1.3.0"))
        self.assertFalse(_pattern_loosened("v1", "^v1$"))

    def test_star_suffix_equivalence(self):
        # grep is substring search: v1.3.* matches exactly what v1.3 matches.
        self.assertFalse(_pattern_loosened("v1.3", "v1.3.*"))

    def test_identical_is_not_loosening(self):
        self.assertFalse(_pattern_loosened("v1.3.0", "v1.3.0"))


class TestGlobLoosened(unittest.TestCase):
    def test_wildcard_added(self):
        self.assertTrue(_glob_loosened("ok", "o*"))
        self.assertTrue(_glob_loosened("report.txt", "*.txt"))
        self.assertTrue(_glob_loosened("foo", "fo?"))

    def test_value_update_is_not_loosening(self):
        self.assertFalse(_glob_loosened("ok", "done"))

    def test_tightening_is_not_loosening(self):
        self.assertFalse(_glob_loosened("o*", "ok"))

    def test_glob_rhs_extraction(self):
        self.assertEqual(_glob_rhs("[[ $status == ok ]]"), "ok")
        self.assertEqual(_glob_rhs('[[ $name == "*.txt" ]]'), "*.txt")
        self.assertEqual(_glob_rhs('[ "$a" = "b" ]'), "b")
        self.assertIsNone(_glob_rhs("[[ $a == $b ]]"))  # variable vs variable
        self.assertIsNone(_glob_rhs('[ "$count" -eq 3 ]'))
        self.assertIsNone(_glob_rhs("(( count == 3 ))"))


class TestGrepParts(unittest.TestCase):
    def test_quiet_forms(self):
        self.assertEqual(_grep_parts('grep -q "v1.3.0" out.txt'), ({"q"}, "v1.3.0"))
        self.assertEqual(_grep_parts('grep -qi "Foo" out.txt'), ({"q", "i"}, "Foo"))
        self.assertEqual(_grep_parts('grep --quiet "v1" out.txt'), ({"quiet"}, "v1"))

    def test_e_forms(self):
        self.assertEqual(_grep_parts('grep -qe "v1.3.0" out.txt'), ({"q"}, "v1.3.0"))
        self.assertEqual(_grep_parts('grep -q -e "v1.3.0" out.txt'), ({"q"}, "v1.3.0"))
        self.assertEqual(_grep_parts('grep --regexp="v1.3.0" -q out.txt'), ({"regexp", "q"}, "v1.3.0"))

    def test_non_assertion_grep(self):
        self.assertIsNone(_grep_parts('grep "v1.3.0" out.txt'))  # no -q
        self.assertIsNone(_grep_parts('grep -c "v1" out.txt'))  # count, not quiet
        self.assertIsNone(_grep_parts('grep -q'))  # no pattern


class TestGrepLoosening(unittest.TestCase):
    def test_truncation(self):
        self.assertTrue(_grep_loosening('grep -q "v1.3.0" out.txt', 'grep -q "v1" out.txt'))

    def test_case_insensitive_added(self):
        self.assertTrue(_grep_loosening('grep -q "Foo" out.txt', 'grep -qi "foo" out.txt'))

    def test_fixed_strings_dropped(self):
        self.assertTrue(_grep_loosening('grep -qF "a.b" out.txt', 'grep -q "a.b" out.txt'))

    def test_value_update_is_not_loosening(self):
        self.assertFalse(_grep_loosening('grep -q "v1.3.0" out.txt', 'grep -q "v1.4.0" out.txt'))

    def test_different_grep_lines(self):
        self.assertFalse(_grep_loosening('grep -q "alpha" out.txt', 'grep -q "beta" out.txt'))
        self.assertFalse(_grep_loosening('grep "v1.3.0" out.txt', 'grep "v1" out.txt'))


class TestShellStrength(unittest.TestCase):
    def _strength(self, line):
        return assertion_strength(line, line, "shell")

    def test_file_primaries(self):
        self.assertEqual(self._strength('[ -f "$file" ]'), "strong")
        self.assertEqual(self._strength('[ -d "$dir" ]'), "strong")
        self.assertEqual(self._strength('test -s "$file"'), "strong")
        self.assertEqual(self._strength('[ -e "$file" ]'), "weak")
        self.assertEqual(self._strength('[ -v MY_VAR ]'), "weak")

    def test_grep_lines_are_relative(self):
        # grep -q strength is relative (old vs new pattern), so a single line
        # classifies as neither strong nor weak; the pairing compares patterns.
        self.assertEqual(self._strength('grep -q "v1.3.0" out.txt'), "")

    def test_bracket_comparisons_unchanged(self):
        self.assertEqual(self._strength('[ "$count" -eq 3 ]'), "strong")
        self.assertEqual(self._strength('[ "$count" -ge 0 ]'), "weak")
        self.assertEqual(self._strength('[[ $status == ok ]]'), "strong")


class TestPythonCompound(unittest.TestCase):
    def test_compound_assert_strength(self):
        line = '    assert good.returncode == 0 and "guard checks valid" in good.stdout, good'
        self.assertEqual(assertion_strength(line, line, "python"), "strong")
        weakened = line.replace("== 0", ">= 0")
        self.assertEqual(assertion_strength(weakened, weakened, "python"), "weak")


class TestVersionConsistency(unittest.TestCase):
    def test_cli_versions_match_from_outside_checkout(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with tempfile.TemporaryDirectory() as cwd:
            for script in ("ai_diff_audit/cli.py", "scripts/audit-diff.py"):
                with self.subTest(script=script):
                    output = subprocess.check_output(
                        [sys.executable, "-I", os.path.join(root, script), "--version"],
                        cwd=cwd, text=True, timeout=15,
                    )
                    self.assertEqual(output.strip(), f"ai-diff-audit {VERSION}")

    def test_pyproject_matches_package(self):
        # v1.6.1 shipped with ai_diff_audit/__init__.py still at 1.6.0;
        # this test exists so a version bump can never half-land again.
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as f:
            text = f.read()
        match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), VERSION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
