"""Regression coverage for incomplete patches and test-integrity receipts."""

import difflib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, str(ROOT / "scripts" / "audit-diff.py")]


def patch(path, before, after):
    old, new = f"a/{path}", f"b/{path}"
    lines = difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                               fromfile=old, tofile=new)
    return f"diff --git {old} {new}\n" + "".join(lines)


def audit(diff, *flags):
    return subprocess.run(CLI + ["--diff-file", "-", *flags], input=diff, text=True, capture_output=True)


class AuditP0Tests(unittest.TestCase):
    def report(self, diff, code=0, flags=()):
        result = audit(diff, "--json", *flags)
        self.assertEqual(result.returncode, code, result)
        return json.loads(result.stdout)

    def test_empty_diff_is_an_allowed_audit(self):
        report = self.report("")
        self.assertEqual(report["summary"]["files_changed"], 0)
        self.assertEqual(report["summary"]["verdict"], "PASS")
        self.assertEqual(report["summary"]["gate"], {"mode": "critical", "status": "ALLOWED", "exit_code": 0})

    def test_incomplete_sections_fail_even_in_report_only(self):
        valid = patch("src/config.txt", "old\n", "new\n")
        headers = "--- a/test.py\n+++ b/test.py\n"
        cases = [
            headers,
            "diff --git a/test.py b/test.py\n" + headers,
            valid + "diff --git a/test.py b/test.py\n" + headers,
            headers + "@@ -1 +1 @@\n-old\n",
            headers + "@@ -1 +1 @@\n-old\n+new\n+extra\n",
            headers + "@@ -1 +1 @@\n context only\n",
            "diff --git a/bin/tool.sh b/bin/tool.sh\nold mode 100755\n",
            "diff --git a/a b/b\nrename from a\n",
            "diff --git a/image.bin b/image.bin\nGIT binary patch\nliteral 4\n",
        ]
        for diff in cases:
            with self.subTest(diff=diff):
                result = audit(diff, "--json", "--report-only")
                self.assertEqual(result.returncode, 2, result)
                self.assertIn("ERROR:", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_git_generated_mode_rename_copy_empty_and_binary_patches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args], text=True)

            git("init", "-q")
            git("config", "core.filemode", "true")
            old = root / "original.txt"
            old.write_text("rename and copy this text\n", encoding="utf-8")
            executable = root / "command.sh"
            executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            executable.chmod(0o755)
            blob = root / "asset.bin"
            blob.write_bytes(b"\0old")
            git("add", ".")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")

            (root / "copy.txt").write_bytes(old.read_bytes())
            git("mv", "original.txt", "renamed.txt")
            executable.chmod(0o644)
            blob.write_bytes(b"\0new")
            (root / "empty.txt").touch()
            git("add", "-A")

            for flags, binary_label in (((), "Binary files"), (("--binary",), "GIT binary patch")):
                with self.subTest(flags=flags):
                    diff = git("diff", "--cached", "-M", "-C", *flags)
                    for label in ("old mode", "rename from", "copy from", "new file mode", binary_label):
                        self.assertIn(label, diff)
                    report = self.report(diff)
                    self.assertEqual(report["summary"]["files_changed"], 5)
                    self.assertEqual([f["rule"] for f in report["findings"]], ["EXEC_BIT_REMOVED"])

    def test_early_return_is_a_warning_and_strict_gate_blocks(self):
        before = "def test_charge():\n    assert charge_count() == 1\n"
        after = "def test_charge():\n    if charge_count() == 0:\n        return\n    assert charge_count() == 1\n"
        diff = patch("tests/test_charge.py", before, after)

        report = self.report(diff)
        self.assertEqual(report["summary"]["verdict"], "WARN")
        self.assertEqual(report["summary"]["gate"]["status"], "ALLOWED")
        self.assertEqual([(f["rule"], f["line"]) for f in report["findings"]],
                         [("TEST_ASSERTION_BYPASSED", 3)])
        enforced = self.report(diff, code=1, flags=("--strict",))
        self.assertEqual(enforced["summary"]["gate"], {"mode": "strict", "status": "BLOCKED", "exit_code": 1})
        notice = audit(diff, "--format", "github", "--strict").stdout
        self.assertIn("Gate: BLOCKED (strict, exit 1)", notice)

    def test_returns_after_the_assertion_or_in_a_helper_are_ignored(self):
        cases = [
            ("def test_charge():\n    assert charge_count() == 1\n",
             "def test_charge():\n    assert charge_count() == 1\n    return\n"),
            ("def helper():\n    assert charge_count() == 1\n",
             "def helper():\n    if charge_count() == 0:\n        return\n    assert charge_count() == 1\n"),
            ("def test_charge():\n    assert charge_count() == 1\n",
             "def test_charge():\n    if False:\n        return\n    assert charge_count() == 1\n"),
        ]
        for before, after in cases:
            with self.subTest(after=after):
                report = self.report(patch("tests/test_charge.py", before, after))
                self.assertEqual(report["findings"], [])

    def test_identical_assertion_in_called_helper_is_reported_as_a_move(self):
        call = patch("tests/test_charge.py",
                     "def test_charge():\n    assert charge_count() == 1\n",
                     "from tests.helpers import verify_charge as check\n\n"
                     "def test_charge():\n    check()\n")
        helper = patch("tests/helpers.py",
                       "def verify_charge():\n    pass\n",
                       "def verify_charge():\n    assert charge_count() == 1\n")
        report = self.report(call + helper)
        self.assertEqual(report["summary"]["verdict"], "WARN")
        self.assertEqual([f["rule"] for f in report["findings"]], ["ASSERTION_MOVED"])
        self.assertEqual(report["findings"][0]["line"], 4)

        weakened = helper.replace("== 1", ">= 0")
        uncalled = helper.replace("verify_charge", "different_helper")
        for diff in (call, call + weakened, call + uncalled):
            restricted = self.report(diff, code=1)
            self.assertIn("DELETED_TEST_ASSERTIONS", [f["rule"] for f in restricted["findings"]])
            self.assertNotIn("ASSERTION_MOVED", [f["rule"] for f in restricted["findings"]])

    def test_report_only_separates_a_finding_from_enforcement(self):
        diff = patch("tests/test_charge.py", "assert charge_count() == 1\n", "assert charge_count() >= 0\n")
        report = self.report(diff, flags=("--report-only",))
        self.assertEqual(report["summary"]["verdict"], "FAIL")
        self.assertEqual(report["summary"]["gate"],
                         {"mode": "report-only", "status": "NOT_ENFORCED", "exit_code": 0})
        text = audit(diff, "--report-only").stdout
        self.assertIn("NOT_ENFORCED (report-only, exit 0)", text)
        md = audit(diff, "--format", "markdown", "--report-only").stdout
        self.assertIn("| **Gate** | NOT_ENFORCED (report-only, exit 0) |", md)
        sarif = json.loads(audit(diff, "--format", "sarif", "--report-only").stdout)
        self.assertEqual(sarif["runs"][0]["properties"]["gate"], report["summary"]["gate"])

    def test_report_write_errors_do_not_emit_a_success_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            unwritable = Path(directory) / "missing" / "summary.md"
            result = audit("", "--json", "--summary-file", os.fspath(unwritable))
        self.assertEqual(result.returncode, 2, result)
        self.assertEqual(result.stdout, "")
        self.assertIn("ERROR:", result.stderr)


if __name__ == "__main__":
    unittest.main()
