#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AUDIT="${ROOT_DIR}/scripts/ai-diff-audit.sh"

# 0. Pre-flight syntax & CRLF checks on our own scripts
bash -n "${ROOT_DIR}/scripts/ai-diff-audit.sh"
python3 -m py_compile "${ROOT_DIR}/scripts/audit-diff.py"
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
bash "${AUDIT}" --version | grep -q "ai-diff-audit 1.4.0"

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
import json, sys
d = json.load(sys.stdin)
assert d["version"] == "1.4.0", d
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

echo "ALL TESTS PASSED"
