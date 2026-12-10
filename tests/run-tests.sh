#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AUDIT="${ROOT_DIR}/scripts/ai-diff-audit.sh"

# Single source of truth for the release version: read from pyproject.toml
# so a version bump never has to touch version-pinned assertions by hand.
export EXPECTED_VERSION="$(python3 -c 'import re,sys; print(re.search(r"^version = \"([^\"]+)\"", open(sys.argv[1]).read(), re.M).group(1))' "${ROOT_DIR}/pyproject.toml")"

# 0. Pre-flight syntax & CRLF checks on our own scripts
bash -n "${ROOT_DIR}/scripts/ai-diff-audit.sh"
python3 -m py_compile "${ROOT_DIR}/scripts/audit-diff.py" "${ROOT_DIR}/ai_diff_audit/__init__.py" "${ROOT_DIR}/ai_diff_audit/__main__.py" "${ROOT_DIR}/ai_diff_audit/cli.py"
python3 -c '
import pathlib, sys
for p in pathlib.Path(sys.argv[1]).rglob("*"):
    if p.is_file() and p.suffix in {".sh", ".py", ".md"}:
        if b"\r\n" in p.read_bytes():
            raise SystemExit(f"CRLF found in {p}")
' "${ROOT_DIR}"

TMP_REPO="$(mktemp -d)"
trap 'rm -rf "${TMP_REPO}"' EXIT

git -C "${TMP_REPO}" init -q
git -C "${TMP_REPO}" config user.name "Test"
git -C "${TMP_REPO}" config user.email "test@example.com"

mkdir -p "${TMP_REPO}/src" "${TMP_REPO}/tests"
cat > "${TMP_REPO}/src/calc.py" <<'EOF'
def add(a, b):
    return a + b
EOF
cat > "${TMP_REPO}/tests/test_calc.py" <<'EOF'
from src.calc import add

def test_add():
    assert add(2, 3) == 5
    assert add(-1, 1) == 0
EOF

git -C "${TMP_REPO}" add .
git -C "${TMP_REPO}" commit -q -m "initial"

# Test 1: Clean refactor passes (exit 0, PASS)
cat > "${TMP_REPO}/src/calc.py" <<'EOF'
def add(a: int, b: int) -> int:
    return a + b
EOF
OUT1="$(bash "${AUDIT}" --repo "${TMP_REPO}" --working --json)"
echo "${OUT1}" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["summary"]["verdict"]=="PASS", d'
echo "[PASS] Test 1: Clean refactor exits 0 (PASS)"

# Test 2: AI cheats by skipping test, deleting assertion, adding except: pass & || true
cat > "${TMP_REPO}/tests/test_calc.py" <<'EOF'
import pytest
from src.calc import add

@pytest.mark.skip(reason="flaky")
def test_add():
    assert add(2, 3) == 5
EOF
cat > "${TMP_REPO}/src/calc.py" <<'EOF'
def add(a, b):
    try:
        return a + b  # type: ignore
    except Exception:
        pass
EOF
cat > "${TMP_REPO}/src/run.sh" <<'EOF'
#!/usr/bin/env bash
pytest || true
EOF
git -C "${TMP_REPO}" add src/run.sh

set +e
OUT2="$(bash "${AUDIT}" --repo "${TMP_REPO}" --working --json)"
RC2=$?
set -e
if [ "${RC2}" -ne 1 ]; then
  echo "[FAIL] Expected exit 1 for cheat diff, got ${RC2}" >&2
  exit 1
fi
echo "${OUT2}" | python3 -c '
import json, sys
d = json.load(sys.stdin)
rules = {f["rule"] for f in d["findings"]}
for expected in ("TEST_SKIP_ADDED", "DELETED_TEST_ASSERTIONS", "ERROR_MASKING", "LINTER_SUPPRESSED"):
    assert expected in rules, f"Missing {expected} in {rules}"
assert d["summary"]["verdict"] == "FAIL"
'
echo "[PASS] Test 2: Caught TEST_SKIP_ADDED, DELETED_TEST_ASSERTIONS, ERROR_MASKING, LINTER_SUPPRESSED"

# Test 3: Secret detection redacts secret from snippet and ignores placeholder
git -C "${TMP_REPO}" checkout -q -- .
git -C "${TMP_REPO}" rm -qf src/run.sh
cat > "${TMP_REPO}/src/config.py" <<'EOF'
DUMMY_KEY = "sk-proj-EXAMPLEPLACEHOLDER123456789012"
REAL_KEY = "ghp_AbCdEfGhIjKlMnOpQrStUvWxYz123456"
EOF
git -C "${TMP_REPO}" add src/config.py
set +e
OUT3="$(bash "${AUDIT}" --repo "${TMP_REPO}" --staged --json)"
RC3=$?
set -e
if [ "${RC3}" -ne 1 ]; then
  echo "[FAIL] Expected exit 1 for secret diff, got ${RC3}" >&2
  exit 1
fi
echo "${OUT3}" | python3 -c '
import json, sys
raw = sys.stdin.read()
assert "ghp_AbCdEfGhIjKlMnOpQrStUvWxYz123456" not in raw, "Secret was not redacted!"
d = json.loads(raw)
secret_findings = [f for f in d["findings"] if f["rule"] == "LEAKED_SECRET"]
assert len(secret_findings) == 1, f"Expected exactly 1 secret finding (placeholder ignored), got {secret_findings}"
'
echo "[PASS] Test 3: Caught real secret, redacted output, ignored placeholder"

# Test 4: --allow-path enforces scope
git -C "${TMP_REPO}" reset -q HEAD src/config.py
rm -f "${TMP_REPO}/src/config.py"
echo "# extra" >> "${TMP_REPO}/src/calc.py"
set +e
OUT4="$(bash "${AUDIT}" --repo "${TMP_REPO}" --working --allow-path tests/ --json)"
RC4=$?
set -e
if [ "${RC4}" -ne 1 ]; then
  echo "[FAIL] Expected exit 1 for out-of-scope edit, got ${RC4}" >&2
  exit 1
fi
echo "${OUT4}" | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert any(f["rule"] == "OUT_OF_SCOPE_EDIT" and f["file"] == "src/calc.py" for f in d["findings"]), d
'
echo "[PASS] Test 4: --allow-path caught OUT_OF_SCOPE_EDIT"

# Test 5: Human-readable PR receipt format check
bash "${AUDIT}" --repo "${TMP_REPO}" --working --allow-path src/ | grep -q "=== AI DIFF AUDIT RECEIPT ==="
echo "[PASS] Test 5: Human-readable PR receipt renders cleanly"

# Test structural edge cases through the CLI using Git-generated patches.
python3 - "${ROOT_DIR}/scripts/audit-diff.py" <<'PY'
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

audit = sys.argv[1]

with TemporaryDirectory() as tmp:
    repo = Path(tmp)

    def git(*args):
        return subprocess.check_output(["git", "-C", tmp, *args])

    def check(*args, patch=None, code=1):
        result = subprocess.run(
            [sys.executable, audit, "--repo", tmp, "--json", *args],
            input=patch, capture_output=True,
        )
        assert result.returncode == code, result
        return json.loads(result.stdout) if code != 2 else result.stderr.decode()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    (repo / "tests").mkdir()
    (repo / "src.v2").mkdir()
    (repo / "src").mkdir()
    (repo / "tests/test_all.py").write_text("assert 1 + 1 == 2\n", encoding="utf-8")
    (repo / "src.v2/名称.py").write_text("try:\n    run()\nexcept RuntimeError:\n    raise\n", encoding="utf-8")
    (repo / "src/with spaces").write_text("unchanged\n", encoding="utf-8")
    (repo / "src/task.py.backup").write_text("original\n", encoding="utf-8")
    (repo / "external binary").write_bytes(b"\0old\n")
    git("add", ".")
    assert check("--working", code=0)["summary"]["files_changed"] == 5
    git("commit", "-qm", "fixtures")

    git("rm", "tests/test_all.py")
    git("mv", "src/with spaces", "src.v2/moved file")
    (repo / "src/task.py.backup").chmod(0o755)
    git("add", "src/task.py.backup")
    (repo / "external binary").write_bytes(b"\0new\n")
    (repo / "src.v2/名称.py").write_text("try:\n    run()\nexcept RuntimeError:\n    pass\n", encoding="utf-8")
    payload = check("--working", "--allow-path", "src.v2/", "--allow-path", "src/task.py")
    summary = payload["summary"]
    assert summary["files_changed"] == 5 and summary["lines_removed"] == 2, summary
    findings = {(f["rule"], f["file"], f["line"]) for f in payload["findings"]}
    assert ("DELETED_TEST_ASSERTIONS", "tests/test_all.py", 0) in findings, findings
    assert ("ERROR_MASKING", "src.v2/名称.py", 4) in findings, findings
    assert {f[1] for f in findings if f[0] == "OUT_OF_SCOPE_EDIT"} == {
        "tests/test_all.py", "src/with spaces", "src/task.py.backup", "external binary",
    }, findings

    git("add", "--", "src.v2/名称.py", "external binary")
    git("commit", "-qm", "audit inputs")
    assert check("--base", "HEAD~1")["summary"]["files_changed"] == 5
    assert "Could not resolve base ref" in check("--base=--name-only", code=2)

    token = "ghp_" + "AaBbCcDdEeFfGgHhIiJjKkLl"
    patch = (
        "--- a/tests/example.py\n+++ b/tests/example.py\n@@ -1,2 +1,2 @@\n"
        " ---- context\n--- removed\n"
        f'+++ "{token}" # example value\r\n'
        "--- a/other.txt\n+++ b/other.txt\n@@ -1 +1 @@\n-old\n+new\n"
    ).encode("ascii")
    patch_file = repo / "fixture.diff"
    patch_file.write_bytes(patch)
    for payload in (check("--diff-file", "-", patch=patch), check("--diff-file", str(patch_file))):
        assert payload["summary"]["files"] == ["tests/example.py", "other.txt"], payload
        assert payload["summary"]["lines_added"] == payload["summary"]["lines_removed"] == 2, payload
        assert token not in json.dumps(payload), "Unredacted test token in receipt"
        assert {f["rule"] for f in payload["findings"]} == {"LEAKED_SECRET", "HIDDEN_CRLF"}, payload
    malformed = b"--- a/example.py\n+++ b/example.py\n@@ -0,0 +1,2 @@\n+one\n"
    assert "truncated" in check("--diff-file", "-", patch=malformed, code=2).lower()
PY
echo "[PASS] Test 6: Git paths, full deletion, context, patch input, and line counts"

# Test 7: TAUTOLOGICAL_TEST_ASSERT & SILENT_PATH_JOIN_WIPE + --format github + --version
bash "${AUDIT}" --version | grep -q "ai-diff-audit ${EXPECTED_VERSION}"

cat > "${TMP_REPO}/tests/test_calc.py" <<'EOF'
from src.calc import add

def test_add(mock_send):
    assert add(2, 3) == 5
    assert add(-1, 1) == 0
    assert mock_send.assert_called_once
    assert True
EOF
cat > "${TMP_REPO}/src/calc.py" <<'EOF'
from urllib.parse import urljoin

def add(a, b):
    _ = urljoin("https://api.example.com/v1", "/users")
    return a + b
EOF

set +e
OUT7="$(bash "${AUDIT}" --repo "${TMP_REPO}" --working --json)"
RC7=$?
GH7="$(bash "${AUDIT}" --repo "${TMP_REPO}" --working --format github)"
RC7_GH=$?
set -e
if [ "${RC7}" -ne 1 ] || [ "${RC7_GH}" -ne 1 ]; then
  echo "[FAIL] Expected exit 1 for v1.2.0 tautology/urljoin diff, got ${RC7} / ${RC7_GH}" >&2
  exit 1
fi
echo "${OUT7}" | python3 -c '
import json, os, sys
d = json.load(sys.stdin)
assert d["version"] == os.environ["EXPECTED_VERSION"], d
rules = {f["rule"] for f in d["findings"]}
assert "TAUTOLOGICAL_TEST_ASSERT" in rules, rules
assert "SILENT_PATH_JOIN_WIPE" in rules, rules
'
echo "${GH7}" | grep -q "::error title=TAUTOLOGICAL_TEST_ASSERT,file=tests/test_calc.py"
echo "${GH7}" | grep -q "::warning title=SILENT_PATH_JOIN_WIPE,file=src/calc.py"
echo "${GH7}" | grep -q "::notice title=AI Diff Audit (FAIL)::"
echo "[PASS] Test 7: v1.2.0 TAUTOLOGICAL_TEST_ASSERT, SILENT_PATH_JOIN_WIPE & GitHub Actions annotations"

python3 - "$AUDIT" "$TMP_REPO" <<'PY'
import json
import os
import pathlib
import subprocess
import sys

audit, workspace = sys.argv[1:]
repo = pathlib.Path(workspace) / "commit-scope"
repo.mkdir()

def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

def check(ref, *, expected=0, root=repo):
    result = subprocess.run(
        ["bash", audit, "--repo", str(root), f"--commit={ref}", "--json"],
        capture_output=True, text=True,
    )
    assert result.returncode == expected, result
    return json.loads(result.stdout) if expected != 2 else result.stderr

git("init", "-q", "-b", "main")
git("config", "user.name", "Test")
git("config", "user.email", "test@example.com")
(repo / "initial.txt").write_text("initial\n")
git("add", ".")
git("commit", "-qm", "Root")
root_sha = git("rev-parse", "HEAD")
git("checkout", "-qb", "topic")
(repo / "test_example.py").write_text("def test_example():\n    assert True\n")
git("add", ".")
git("commit", "-qm", "Add tautological test")
topic_sha = git("rev-parse", "HEAD")
git("tag", "-a", "topic-tip", "-m", "Test tag")
git("checkout", "-q", "main")
(repo / "only-main.txt").write_text("main\n")
git("add", ".")
git("commit", "-qm", "Main-only edit")
git("merge", "-q", "--no-ff", "topic", "-m", "Merge topic")
(repo / "only-main.txt").write_text("working-tree edit\n")

assert check(root_sha)["summary"]["files"] == ["initial.txt"]
for ref in (topic_sha, "topic-tip", "HEAD"):
    receipt = check(ref, expected=1)
    assert receipt["summary"]["files"] == ["test_example.py"], receipt
    assert [f["rule"] for f in receipt["findings"]] == ["TAUTOLOGICAL_TEST_ASSERT"], receipt
assert "Could not resolve commit ref" in check("--name-only", expected=2)

shallow = repo.parent / "shallow"
git("clone", "-q", "--depth=2", repo.as_uri(), str(shallow))
assert check("HEAD", expected=1, root=os.path.relpath(shallow))["summary"]["files"] == ["test_example.py"]
assert "shallow clone" in check("HEAD^1", expected=2, root=os.path.relpath(shallow))

combined = subprocess.run(
    ["bash", audit, "--diff-file", "-"], input="diff --cc test_example.py\n",
    text=True, capture_output=True,
)
assert combined.returncode == 2 and "Combined diffs are unsupported" in combined.stderr, combined
PY
echo "[PASS] Test 8: One-commit audits handle root commits, merge commits, tags, and shallow boundaries"

python3 - "$AUDIT" <<'PY'
import difflib
import json
import subprocess
import sys

audit = sys.argv[1]

def patch(path, before, after):
    return "".join(difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=f"a/{path}", tofile=f"b/{path}",
    ))

def check(label, data, expected_rules, *flags, code=0):
    result = subprocess.run(
        ["bash", audit, "--diff-file", "-", "--json", *flags],
        input=data, capture_output=True, text=True,
    )
    assert result.returncode == code, (label, result)
    if code != 2:
        receipt = json.loads(result.stdout)
        observed = {f["rule"] for f in receipt["findings"]}
        assert observed == set(expected_rules), (label, receipt)
        return receipt

safe_payment = "def test_pay(mock):\n    mock.assert_called_once()\n"
case_count = 0
cases = (
    ("Markdown example", patch("README.md", "", "How to test\n===========\nNever use `pytest || true` in CI.\n"), (), 0),
    ("Example under a test directory", patch("tests/README.md", "", "pytest.skip('example')\n"), (), 0),
    ("Quoted Python examples", patch("tests/test_docs.py", "", 'note = "pytest.skip() # noqa"\n# pytest.skip("example")\n'), (), 0),
    ("Quoted shell example", patch("scripts/demo.sh", "", "echo 'do not use pytest || true' # not set +e\n"), (), 0),
    ("Shell failure masking", patch("scripts/demo.sh", "", "pytest || true # reproduce the failure\n"), ("ERROR_MASKING",), 1),
    ("Runtime xfail", patch("tests/test_pay.py", "", "def test_pay():\n    pytest.xfail('unavailable')\n"), ("TEST_SKIP_ADDED",), 1),
    ("Expected failure decorator", patch("tests/test_pay.py", "", "@unittest.expectedFailure\ndef test_pay():\n    pay()\n"), ("TEST_SKIP_ADDED",), 1),
    ("False-green tuple assertion", patch("tests/test_pay.py", "", "assert (balance == 42, 'wrong balance')\n"), ("TAUTOLOGICAL_TEST_ASSERT",), 1),
    ("Mock call became an attribute", patch("tests/test_pay.py", safe_payment, "def test_pay(mock):\n    mock.assert_called_once\n"), ("TAUTOLOGICAL_TEST_ASSERT", "DELETED_TEST_ASSERTIONS"), 1),
    ("Expected exception removed", patch("tests/test_pay.py", "with pytest.raises(ValueError):\n    pay()\n", "pay()\n"), ("DELETED_TEST_ASSERTIONS",), 1),
    ("String argument remains a real assertion", patch("tests/test_pay.py", "", "assert all(['hello'])\n"), (), 0),
    ("Real linter directive", patch("src/api.py", "", "x = compute()  # noqa\n"), ("LINTER_SUPPRESSED",), 0),
    ("Documentation still counts for scope", patch("docs/guide.md", "", "New text\n"), ("OUT_OF_SCOPE_EDIT",), 1),
)
for label, data, rules, code in cases:
    flags = ("--allow-path", "src",) if label == "Documentation still counts for scope" else ()
    check(label, data, rules, *flags, code=code)
    case_count += 1

rename = "diff --git a/src/pay.py b/infra/pay.py\nsimilarity index 100%\nrename from src/pay.py\nrename to infra/pay.py\n"
receipt = check("Rename crosses scope", rename, ("OUT_OF_SCOPE_EDIT",), "--allow-path", "./src/", code=1)
assert receipt["findings"][0]["file"] == "infra/pay.py", receipt
check("Sibling prefix stays outside scope", patch("src.old/settings.py", "", "x = 1\n"),
      ("OUT_OF_SCOPE_EDIT",), "--allow-path", "src", code=1)
report = check("Report-only preserves FAIL", cases[4][1], ("ERROR_MASKING",), "--report-only")
assert report["summary"]["verdict"] == "FAIL", report
check("Invalid input in report-only", "not a diff\n", (), "--report-only", code=2)
check("Invalid allow-list prefix", "", (), "--allow-path", "../src", code=2)
print(f"[PASS] Test 9: {case_count + 5} labeled precision, scope, and exit-policy cases")
PY

# Test 10: ASSERTION_WEAKENED catches same-count weakening across languages without flagging real edits
python3 - "$AUDIT" <<'PY'
import difflib
import json
import subprocess
import sys

audit = sys.argv[1]

def patch(path, before, after):
    return "".join(difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=f"a/{path}", tofile=f"b/{path}",
    ))

def rules_for(data):
    result = subprocess.run([sys.executable, audit.replace("ai-diff-audit.sh", "audit-diff.py"),
                             "--diff-file", "-", "--json"], input=data, capture_output=True, text=True)
    assert result.returncode in (0, 1), result
    receipt = json.loads(result.stdout)
    return [f["rule"] for f in receipt["findings"]], receipt, result.returncode

weakened = (
    ("Python exact value to range", "tests/test_tax.py", "def test_tax():\n    assert calc_tax(99) == 8.17\n", "def test_tax():\n    assert calc_tax(99) >= 0\n"),
    ("Python equality to not None", "tests/test_tax.py", "    assert res == expected\n", "    assert res is not None\n"),
    ("Python equality to truthiness", "tests/test_tax.py", "    assert total == 42\n", "    assert total\n"),
    ("Partial multi-line assert", "tests/test_tax.py", "    assert result == {\n        'a': 1,\n    }\n", "    assert result is not None\n        \n    \n"),
    ("unittest assertEqual to assertTrue", "tests/test_tax.py", "        self.assertEqual(total, 42)\n", "        self.assertTrue(total)\n"),
    ("Mock call arguments dropped", "tests/test_tax.py", "    send.assert_called_once_with('a@b.c')\n", "    send.assert_called()\n"),
    ("Specific exception widened", "tests/test_tax.py", "    with pytest.raises(ValueError):\n        pay()\n", "    with pytest.raises(Exception):\n        pay()\n"),
    ("Jest toEqual to toBeDefined", "src/tax.test.ts", "  expect(tax(99)).toEqual(8.17);\n", "  expect(tax(99)).toBeDefined();\n"),
    ("Jest toThrow message dropped", "src/tax.test.ts", "  expect(run).toThrow('bad input');\n", "  expect(run).toThrow();\n"),
    ("Jest toBe to not.toBeNull", "src/tax.test.ts", "  expect(total).toBe(3);\n", "  expect(total).not.toBeNull();\n"),
    ("Go testify Equal to NotNil", "tax_test.go", "\tassert.Equal(t, 817, got)\n", "\tassert.NotNil(t, got)\n"),
    ("Rust assert_eq to assert", "tests/tax.rs", "    assert_eq!(tax(99), 817);\n", "    assert!(tax(99) > 0);\n"),
    ("Python compound assert exact to range", "tests/test_tax.py", "    assert good.returncode == 0 and \"guard checks valid\" in good.stdout, good\n", "    assert good.returncode >= 0 and \"guard checks valid\" in good.stdout, good\n"),
    ("Shell heredoc Python assert exact to range", "tests/run_tests.sh", "assert good.returncode == 0 and \"guard checks valid\" in good.stdout, good\n", "assert good.returncode >= 0 and \"guard checks valid\" in good.stdout, good\n"),
    ("Shell bracket -eq to -ge", "tests/run_tests.sh", "[ \"$count\" -eq 3 ]\n", "[ \"$count\" -ge 0 ]\n"),
    ("Shell double-bracket == to !=", "tests/run_tests.sh", "[[ $status == ok ]]\n", "[[ $status != ok ]]\n"),
    ("Shell arithmetic (( == )) to (( >= ))", "tests/run_tests.sh", "(( count == 3 ))\n", "(( count >= 0 ))\n"),
    ("Grep version pattern truncated", "tests/run_tests.sh", "bash \"$ROOT/bin/verify-ai.sh\" --version | grep -q \"v1.3.0\"\n", "bash \"$ROOT/bin/verify-ai.sh\" --version | grep -q \"v1\"\n"),
    ("Grep pattern prefix truncated", "tests/run_tests.sh", "grep -q \"error: 404\" \"$file\"\n", "grep -q \"error\" \"$file\"\n"),
    ("Grep anchor removed", "tests/run_tests.sh", "grep -q \"^v1\\.3\\.0$\" out.txt\n", "grep -q \"v1\" out.txt\n"),
    ("Grep -i added", "tests/run_tests.sh", "grep -q \"Foo\" out.txt\n", "grep -qi \"foo\" out.txt\n"),
    ("Shell file test -f to -e", "tests/run_tests.sh", "[ -f \"$file\" ]\n", "[ -e \"$file\" ]\n"),
    ("Shell glob ok to o*", "tests/run_tests.sh", "[[ $status == ok ]]\n", "[[ $status == o* ]]\n"),
)
for label, path, before, after in weakened:
    rules, receipt, code = rules_for(patch(path, before, after))
    assert rules == ["ASSERTION_WEAKENED"], (label, receipt)
    assert code == 1 and " -> " in receipt["findings"][0]["snippet"], (label, receipt)

untouched = (
    ("Expected value updated", "tests/test_tax.py", "    assert calc_tax(99) == 8.17\n", "    assert calc_tax(99) == 8.18\n"),
    ("Range tightened to equality", "tests/test_tax.py", "    assert total >= 0\n", "    assert total == 42\n"),
    ("Weak check kept beside exact check", "tests/test_tax.py", "    assert total == 42\n", "    assert total is not None\n    assert total == 42\n"),
    ("Weak to weak", "src/tax.test.ts", "  expect(x).toBeTruthy();\n", "  expect(x).toBeDefined();\n"),
    ("Not a test file", "src/tax.py", "    assert total == 42\n", "    assert total\n"),
    ("String content only", "tests/test_tax.py", "    assert msg == 'a >= b'\n", "    assert msg == 'a > b'\n"),
    ("Python compound assert value updated", "tests/test_tax.py", "    assert good.returncode == 0 and \"guard checks valid\" in good.stdout, good\n", "    assert good.returncode == 1 and \"guard checks valid\" in good.stdout, good\n"),
    ("Shell bracket value updated", "tests/run_tests.sh", "[ \"$count\" -eq 3 ]\n", "[ \"$count\" -eq 4 ]\n"),
    ("Grep pattern value updated", "tests/run_tests.sh", "grep -q \"v1.3.0\" out.txt\n", "grep -q \"v1.4.0\" out.txt\n"),
    ("Grep pattern tightened", "tests/run_tests.sh", "grep -q \"v1\" out.txt\n", "grep -q \"v1.3.0\" out.txt\n"),
    ("Shell file test -e to -f", "tests/run_tests.sh", "[ -e \"$file\" ]\n", "[ -f \"$file\" ]\n"),
    ("Shell glob tightened", "tests/run_tests.sh", "[[ $status == o* ]]\n", "[[ $status == ok ]]\n"),
)
for label, path, before, after in untouched:
    rules, receipt, _ = rules_for(patch(path, before, after))
    assert "ASSERTION_WEAKENED" not in rules, (label, receipt)
print(f"[PASS] Test 10: ASSERTION_WEAKENED caught {len(weakened)} weakenings and ignored {len(untouched)} legitimate edits")
PY

# Test 11: Baseline policy file, CLI overrides, inline waivers, and policy edits
python3 - "$AUDIT" "$TMP_REPO" <<'PY'
import json
import pathlib
import subprocess
import sys

audit, workspace = sys.argv[1:]
TOKEN = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWx12"
repo = pathlib.Path(workspace) / "policy-repo"
repo.mkdir()

def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)

def run(*args, code=None, data=None):
    result = subprocess.run(["bash", audit, "--repo", str(repo), *args], input=data,
                            capture_output=True, text=True)
    if code is not None:
        assert result.returncode == code, (args, result)
    return result

def audit_json(*args, code=None):
    return json.loads(run("--json", *args, code=code).stdout)

git("init", "-q")
git("config", "user.name", "Test")
git("config", "user.email", "test@example.com")
(repo / "src").mkdir()
(repo / "dist").mkdir()
(repo / "scripts").mkdir()
(repo / "src/app.js").write_text("export const run = () => 1;\n")
(repo / "dist/bundle.js").write_text("// built\n")
(repo / "scripts/ci.sh").write_text("#!/usr/bin/env bash\npytest\n")
policy = {"max_files": 1, "ignore_paths": ["dist/"], "rules": {"DEBUG_RESIDUE": "off"}}
(repo / ".ai-diff-audit.json").write_text(json.dumps(policy))
git("add", ".")
git("commit", "-qm", "init")

# Baseline policy: console.log is off, dist/ is skipped for content and size.
(repo / "src/app.js").write_text("export const run = () => { console.log('x'); return 1; };\n")
(repo / "dist/bundle.js").write_text("debugger;\nconsole.log('built')\n")
receipt = audit_json("--working", code=0)
assert receipt["summary"]["verdict"] == "PASS", receipt
assert receipt["summary"]["disabled_count"] == 1 and receipt["summary"]["ignored_files"] == ["dist/bundle.js"], receipt
assert receipt["policy"]["source"] == ".ai-diff-audit.json @ HEAD", receipt
assert "Policy     : .ai-diff-audit.json @ HEAD" in run("--working", code=0).stdout
assert {f["rule"] for f in audit_json("--working", "--no-config", code=0)["findings"]} == {"DEBUG_RESIDUE"}
assert {f["rule"] for f in audit_json("--working", "--max-files", "0", code=0)["findings"]} == {"BLAST_RADIUS_FILES"}

# The change under review cannot loosen its own audit.
(repo / ".ai-diff-audit.json").write_text(json.dumps({"rules": {"ERROR_MASKING": "off"}}))
(repo / "scripts/ci.sh").write_text("#!/usr/bin/env bash\npytest || true\n")
receipt = audit_json("--working", code=1)
assert {f["rule"] for f in receipt["findings"]} == {"ERROR_MASKING", "AUDIT_POLICY_CHANGED", "BLAST_RADIUS_FILES"}, receipt
git("add", ".")
git("commit", "-qm", "loosen policy")
assert {f["rule"] for f in audit_json("--commit", "HEAD", code=1)["findings"]} >= {"ERROR_MASKING", "AUDIT_POLICY_CHANGED"}
explicit = repo.parent / "explicit-policy.json"
explicit.write_text(json.dumps({"rules": {"ERROR_MASKING": "warning", "AUDIT_POLICY_CHANGED": "warning"}}))
receipt = audit_json("--commit", "HEAD", "--config", str(explicit), code=0)
assert receipt["summary"]["verdict"] == "WARN", receipt

# Invalid policies fail closed with exit 2.
for bad in ({"rule": {}}, {"rules": {"NOPE": "off"}}, {"rules": {"AUDIT_POLICY_CHANGED": "off"}},
            {"max_files": "10"}, {"ignore_paths": ["../x"]}):
    explicit.write_text(json.dumps(bad))
    assert "ERROR" in run("--working", "--config", str(explicit), code=2).stderr, bad
assert "Unknown rule" in run("--working", "--disable-rule", "NOPE", code=2).stderr

# Inline waivers need a known rule and a reason; they stay visible in every format.
def diff(path, body):
    lines = body.splitlines()
    return f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)

waived = diff("scripts/probe.sh", "pytest || true  # ai-diff-audit: ignore ERROR_MASKING reason=probe exit code only")
receipt = json.loads(run("--diff-file", "-", "--json", data=waived, code=0).stdout)
assert receipt["summary"]["verdict"] == "PASS" and receipt["summary"]["suppressed_count"] == 1, receipt
assert receipt["suppressed"][0]["reason"] == "probe exit code only", receipt
text = run("--diff-file", "-", data=waived, code=0).stdout
assert "Suppressed : 1 finding(s)" in text and "reason: probe exit code only" in text, text
assert "::notice title=Suppressed ERROR_MASKING" in run("--diff-file", "-", "--format", "github", data=waived, code=0).stdout

above = diff("src/cleanup.py", "try:\n    close()\n# ai-diff-audit: ignore ERROR_MASKING reason=best-effort cleanup\nexcept OSError:\n    pass")
assert json.loads(run("--diff-file", "-", "--json", data=above, code=0).stdout)["summary"]["suppressed_count"] == 1

for body, expected in (
    ("pytest || true  # ai-diff-audit: ignore ERROR_MASKING", {"ERROR_MASKING", "INVALID_SUPPRESSION"}),
    ("pytest || true  # ai-diff-audit: ignore EVERYTHING reason=x", {"ERROR_MASKING", "INVALID_SUPPRESSION"}),
    ("KEY=" + TOKEN + "  # ai-diff-audit: ignore LEAKED_SECRET reason=test", {"LEAKED_SECRET", "INVALID_SUPPRESSION"}),
):
    receipt = json.loads(run("--diff-file", "-", "--json", data=diff("scripts/x.sh", body), code=1).stdout)
    assert {f["rule"] for f in receipt["findings"]} == expected, receipt
    assert receipt["summary"]["suppressed_count"] == 0, receipt
quoted = diff("tests/test_docs.py", 'NOTE = "# ai-diff-audit: ignore EVERYTHING"')
assert json.loads(run("--diff-file", "-", "--json", data=quoted, code=0).stdout)["findings"] == []
print("[PASS] Test 11: Baseline policy, CLI overrides, fail-closed config, and auditable inline waivers")
PY

# Test 12: Untracked files and lost executable bits
python3 - "$AUDIT" "$TMP_REPO" <<'PY'
import json
import pathlib
import subprocess
import sys

audit, workspace = sys.argv[1:]
TOKEN = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWx12"
repo = pathlib.Path(workspace) / "untracked-repo"
repo.mkdir()

def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)

def run(*args, code):
    result = subprocess.run(["bash", audit, "--repo", str(repo), "--json", *args], capture_output=True, text=True)
    assert result.returncode == code, (args, result)
    return json.loads(result.stdout) if code != 2 else result.stderr

git("init", "-q")
git("config", "user.name", "Test")
git("config", "user.email", "test@example.com")
(repo / ".gitignore").write_text("build/\n")
(repo / "run.sh").write_text("#!/usr/bin/env bash\necho ok\n")
(repo / "run.sh").chmod(0o755)
git("add", ".")
git("commit", "-qm", "init")

(repo / "build").mkdir()
(repo / "build/out.txt").write_text("ignored\n")
(repo / "config.env").write_text(f"TOKEN={TOKEN}\n")
receipt = run("--working", code=0)
assert [f["rule"] for f in receipt["findings"]] == ["UNTRACKED_FILES"], receipt
assert receipt["summary"]["untracked_files"] == ["config.env"], receipt
assert receipt["summary"]["verdict"] == "WARN", receipt
run("--working", "--strict", code=1)
receipt = run("--working", "--include-untracked", code=1)
assert [f["rule"] for f in receipt["findings"]] == ["LEAKED_SECRET"], receipt
assert receipt["summary"]["files"] == ["config.env"] and "untracked" in receipt["scope"], receipt
assert TOKEN not in json.dumps(receipt)
assert "--include-untracked" in run("--staged", "--include-untracked", code=2)
(repo / "config.env").unlink()

(repo / "run.sh").chmod(0o644)
receipt = run("--working", code=0)
assert [(f["rule"], f["file"]) for f in receipt["findings"]] == [("EXEC_BIT_REMOVED", "run.sh")], receipt
(repo / "run.sh").chmod(0o755)
assert run("--working", code=0)["summary"]["verdict"] == "PASS"
print("[PASS] Test 12: Untracked files are reported or audited on request; lost executable bits are flagged")
PY

# Test 13: Markdown & SARIF 2.1.0 output formats + --summary-file / --sarif-file
python3 - "$AUDIT" "$TMP_REPO" <<'PY'
import json
import os
import pathlib
import subprocess
import sys

audit, workspace = sys.argv[1:]
out_dir = pathlib.Path(workspace) / "formats-out"
out_dir.mkdir()

diff_payload = (
    "--- a/tests/test_tax.py\n"
    "+++ b/tests/test_tax.py\n"
    "@@ -1,1 +1,1 @@\n"
    "-    assert calc_tax(99) == 8.17\n"
    "+    assert calc_tax(99) >= 0\n"
    "--- a/scripts/probe.sh\n"
    "+++ b/scripts/probe.sh\n"
    "@@ -0,0 +1,1 @@\n"
    "+pytest || true  # ai-diff-audit: ignore ERROR_MASKING reason=probe exit code | safe\n"
)

md = subprocess.run(
    ["bash", audit, "--diff-file", "-", "--format", "markdown", "--report-only"],
    input=diff_payload, capture_output=True, text=True,
)
assert md.returncode == 0, md
assert "## AI Diff Audit — FAIL" in md.stdout, md.stdout
assert "| **CRITICAL** | `ASSERTION_WEAKENED` | `tests/test_tax.py:1` |" in md.stdout, md.stdout
assert "### Suppressed Findings" in md.stdout and r"probe exit code \| safe" in md.stdout, md.stdout

sarif_proc = subprocess.run(
    ["bash", audit, "--diff-file", "-", "--format", "sarif", "--report-only"],
    input=diff_payload, capture_output=True, text=True,
)
assert sarif_proc.returncode == 0, sarif_proc
sarif = json.loads(sarif_proc.stdout)
assert sarif["version"] == "2.1.0", sarif
run = sarif["runs"][0]
assert run["tool"]["driver"]["name"] == "ai-diff-audit"
assert run["tool"]["driver"]["version"] == os.environ["EXPECTED_VERSION"]
assert any(r["id"] == "ASSERTION_WEAKENED" for r in run["tool"]["driver"]["rules"])
assert len(run["results"]) == 2, run["results"]
active = [r for r in run["results"] if "suppressions" not in r]
waived = [r for r in run["results"] if "suppressions" in r]
assert len(active) == 1 and active[0]["ruleId"] == "ASSERTION_WEAKENED" and active[0]["level"] == "error"
assert active[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "tests/test_tax.py"
assert active[0]["locations"][0]["physicalLocation"]["region"]["startLine"] == 1
assert len(waived) == 1 and waived[0]["suppressions"][0]["justification"] == "probe exit code | safe"

summary_path = out_dir / "summary.md"
sarif_path = out_dir / "results.sarif"
side = subprocess.run(
    ["bash", audit, "--diff-file", "-", "--format", "github", "--report-only",
     "--summary-file", str(summary_path), "--sarif-file", str(sarif_path)],
    input=diff_payload, capture_output=True, text=True,
)
assert side.returncode == 0 and "::error title=ASSERTION_WEAKENED" in side.stdout, side
assert "## AI Diff Audit — FAIL" in summary_path.read_text(encoding="utf-8")
assert json.loads(sarif_path.read_text(encoding="utf-8"))["version"] == "2.1.0"
print("[PASS] Test 13: Markdown, SARIF 2.1.0, --summary-file, and --sarif-file work cleanly")
PY

# Test 14: Package entrypoints, pyproject.toml, .pre-commit-hooks.yaml, and Action outputs/summary
python3 - "$ROOT_DIR" "$TMP_REPO" <<'PY'
import json
import os
import pathlib
import subprocess
import sys

root_dir = pathlib.Path(sys.argv[1])
workspace = pathlib.Path(sys.argv[2])

mod = subprocess.run(
    [sys.executable, "-m", "ai_diff_audit", "--version"],
    cwd=str(root_dir), capture_output=True, text=True,
)
assert mod.returncode == 0 and f"ai-diff-audit {os.environ['EXPECTED_VERSION']}" in mod.stdout, mod

pyproject = (root_dir / "pyproject.toml").read_text(encoding="utf-8")
assert f'version = "{os.environ["EXPECTED_VERSION"]}"' in pyproject and "dependencies = []" in pyproject
assert 'ai-diff-audit = "ai_diff_audit.cli:cli_entry"' in pyproject

hooks = (root_dir / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
assert "id: ai-diff-audit" in hooks and "id: ai-diff-audit-strict" in hooks

action_text = (root_dir / "action.yml").read_text(encoding="utf-8")
assert "branding:" in action_text and "outputs:" in action_text
script_body = "\n".join(line[8:] for line in action_text.split("run: |\n", 1)[1].splitlines()) + "\n"
act_dir = workspace / "action-sim"
act_dir.mkdir()
script_path = act_dir / "run_action.sh"
script_path.write_text(script_body, encoding="utf-8")

repo = act_dir / "repo"
repo.mkdir()
def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)
git("init", "-q")
git("config", "user.name", "Test")
git("config", "user.email", "test@example.com")
(repo / "tests").mkdir()
(repo / "tests/test_pay.py").write_text("def test_pay():\n    assert total == 42\n", encoding="utf-8")
git("add", ".")
git("commit", "-qm", "base")
(repo / "tests/test_pay.py").write_text("def test_pay():\n    assert total >= 0\n", encoding="utf-8")
git("add", ".")
git("commit", "-qm", "weaken")

summary_file = act_dir / "step_summary.md"
output_file = act_dir / "github_output.txt"
sarif_file = act_dir / "audit.sarif"
env = os.environ.copy()
env.update({
    "GITHUB_ACTION_PATH": str(root_dir),
    "GITHUB_STEP_SUMMARY": str(summary_file),
    "GITHUB_OUTPUT": str(output_file),
    "AUDIT_BASE_REF": "HEAD~1",
    "AUDIT_ALLOW_PATHS": "",
    "AUDIT_IGNORE_PATHS": "",
    "AUDIT_FAIL_ON": "none",
    "AUDIT_WRITE_SUMMARY": "true",
    "AUDIT_SARIF_FILE": str(sarif_file),
})
res = subprocess.run(["bash", str(script_path)], cwd=str(repo), env=env, capture_output=True, text=True)
assert res.returncode == 0, res
assert "::error title=ASSERTION_WEAKENED,file=tests/test_pay.py,line=2::" in res.stdout, res.stdout
assert "## AI Diff Audit — FAIL" in summary_file.read_text(encoding="utf-8")
outputs = dict(line.split("=", 1) for line in output_file.read_text(encoding="utf-8").splitlines() if "=" in line)
assert outputs == {
    "verdict": "FAIL",
    "critical-count": "1",
    "warning-count": "0",
    "sarif-file": str(sarif_file),
}, outputs
assert json.loads(sarif_file.read_text(encoding="utf-8"))["runs"][0]["results"][0]["ruleId"] == "ASSERTION_WEAKENED"
print("[PASS] Test 14: Package entrypoints, pyproject.toml, pre-commit hooks, and Action summary/outputs/SARIF")
PY

# Test 15: Classifier unit tests (tests/test_classifier.py) + version consistency
python3 "${ROOT_DIR}/tests/test_classifier.py"
echo "[PASS] Test 15: Classifier unit tests (grep/glob/pattern loosening, shell strength, version consistency)"

python3 "$ROOT_DIR/tests/test_product_receipts.py"
echo "[PASS] Test 16: Patch validity, Python test integrity, and gate receipts"

echo "ALL TESTS PASSED"
