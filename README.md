# ai-diff-audit

Review changes that can leave CI green after a test is weakened or a file is edited outside the requested scope. Runs locally and in GitHub Actions with Git and Python's standard library.

[![Version](https://img.shields.io/badge/Version-v1.7.0-38bdf8.svg)](CHANGELOG.md)
[![CI](https://github.com/haiwei971-ui/ai-diff-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/haiwei971-ui/ai-diff-audit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20stdlib-green.svg)](scripts/audit-diff.py)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-brightgreen.svg)](#)

Built & maintained by **Harvey | AI Code Verification** ([harveyi.com](https://harveyi.com) · [@lxy71 on X](https://x.com/lxy71) · Companion repo: [ai-verify-guards](https://github.com/haiwei971-ui/ai-verify-guards)).

**Verify before you merge.** Part of Harvey's AI Verification Infrastructure. [Harvey product portfolio](https://harveyi.com).

---

## Why This Exists

When AI coding agents hit a stubborn test failure or linter error, they often optimize for exit code `0` instead of a real fix:

- Adding `@pytest.mark.skip`, `it.skip(...)`, `t.Skip()`, or `#[ignore]`
- Quietly deleting `assert` / `expect(...)` lines so the test suite turns green
- Keeping the assertion count but weakening it: `== 8.17` becomes `>= 0`, `toEqual(x)` becomes `toBeDefined()`
- Swallowing errors with `except: pass`, empty `catch {}`, `set +e`, or `|| true`
- Silencing checks with `# type: ignore`, `# noqa`, `// @ts-ignore`, or `eslint-disable`
- Drifting outside the requested scope into lockfiles, CI workflows, or migrations

`ai-diff-audit` checks changed files and lines in your unified `git diff` using pure Python 3 stdlib + Bash and prints a deterministic **PR Verification Receipt**. It uses adjacent context to catch an existing `except` handler whose body changes to `pass`.

---

## Quick Start

[GitHub Release v1.7.0](https://github.com/haiwei971-ui/ai-diff-audit/releases/tag/v1.7.0) includes a wheel, source distribution, and `SHA256SUMS`. The Python packages are distributed through GitHub Releases only. The [GitHub Marketplace Action](https://github.com/marketplace/actions/ai-diff-audit) can run directly in a workflow.

With Git and Python 3.9+, run one self-contained example from the published `v1.7.0` release.
No local project or package installation is needed.

```bash
git clone --quiet --depth 1 --branch v1.7.0 https://github.com/haiwei971-ui/ai-diff-audit.git
python3 ai-diff-audit/scripts/audit-diff.py --diff-file - --report-only <<'PATCH'
--- a/tests/test_payment.py
+++ b/tests/test_payment.py
@@ -1,2 +1,2 @@
 def test_payment(mock_send):
-    mock_send.assert_called_once()
+    mock_send.assert_called_once
PATCH
```

Actual receipt from that command:

```text
=== AI DIFF AUDIT RECEIPT ===
Scope      : stdin unified diff
Verdict    : FAIL (critical: 2, warnings: 0)
Gate       : NOT_ENFORCED (report-only, exit 0)
Blast      : 1 file(s), +1 / -1 lines
Assertions : +0 / -1 in test files

Findings:
  1. [CRITICAL] TAUTOLOGICAL_TEST_ASSERT @ tests/test_payment.py:2
     Mock assertion 'assert_called_once' referenced without '()'
     >     mock_send.assert_called_once
  2. [CRITICAL] DELETED_TEST_ASSERTIONS @ tests/test_payment.py
     Net-deleted 1 assertion(s) in test file (-1 removed / +0 added)
=============================
```

The receipt marks the weakened test `FAIL`. In report-only mode the command exits `0`.
To try it on a real pull request, add the report-only GitHub Action below.
See the [labeled patch benchmark](benchmarks/REVIEW_BENCHMARK.md) for more cases and reproduction steps.

## GitHub Actions

Use `@v1.7.0` for a fixed release, or pin its commit `ff78660a1a12a25b718b601658b084ee09aac3bc`. The floating `@v1` tag can change. Check the warning policy before upgrading. The new Python findings can block workflows using `fail-on: warning`.

Save the workflow below as `.github/workflows/diff-audit.yml` in your repository. The action annotates findings and starts in report-only mode. Set `fail-on: critical` after reviewing the results on your PRs. Use `fail-on: warning` to gate on warnings too.

```yaml
name: Diff Audit
on: pull_request
permissions:
  contents: read
jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: haiwei971-ui/ai-diff-audit@v1.7.0
        id: diff-audit
        with:
          base-ref: ${{ github.event.pull_request.base.sha }}
          fail-on: none
          write-summary: "true"
          sarif-file: ai-diff-audit.sarif
```

The action posts inline PR annotations, writes a Markdown summary card to the GitHub Actions job summary (`write-summary: "true"` by default), optionally writes a SARIF 2.1.0 file for `github/codeql-action/upload-sarif`, and exposes `verdict`, `critical-count`, `warning-count`, and `sarif-file` step outputs.

Use the optional `allow-paths` input for a scope that applies to every PR using the workflow. Enter one repository-relative prefix per line. The action checks both paths of a rename. `ignore-paths` takes one path or glob per line for generated files. A committed `.ai-diff-audit.json` on the base branch is applied automatically (see [Repository Policy](#repository-policy)).

## Pre-Commit Hook

Add `ai-diff-audit` to `.pre-commit-config.yaml` to audit staged diffs automatically before every commit:

```yaml
repos:
  - repo: https://github.com/haiwei971-ui/ai-diff-audit
    rev: v1.7.0
    hooks:
      - id: ai-diff-audit # use ai-diff-audit-strict to fail on warnings too
```

## CLI Reference

```bash
# 1. Audit working tree changes vs HEAD
bash ai-diff-audit/scripts/ai-diff-audit.sh --working

# 2. Audit staged changes before git commit
bash ai-diff-audit/scripts/ai-diff-audit.sh --staged

# 3. Audit an entire branch before opening a PR
bash ai-diff-audit/scripts/ai-diff-audit.sh --base main

# 4. Enforce strict scope (CRITICAL failure if agent touched files outside allowed paths)
bash ai-diff-audit/scripts/ai-diff-audit.sh --working --allow-path src/auth --allow-path tests/auth

# 5. CI / JSON mode (fail on warnings too)
bash ai-diff-audit/scripts/ai-diff-audit.sh --base origin/main --strict --json

# 6. Review a patch supplied by another tool
git diff main...HEAD | bash ai-diff-audit/scripts/ai-diff-audit.sh --diff-file - --json

# 7. Emit native GitHub Actions inline PR annotations [NEW in v1.2.0]
bash ai-diff-audit/scripts/ai-diff-audit.sh --base origin/main --format github

# 8. Reproduce a review of one committed change
bash ai-diff-audit/scripts/ai-diff-audit.sh --commit HEAD --json

# 9. Also audit new files that were never `git add`-ed [NEW in v1.5.0]
bash ai-diff-audit/scripts/ai-diff-audit.sh --working --include-untracked

# 10. Skip generated files and turn off one rule for this run [NEW in v1.5.0]
bash ai-diff-audit/scripts/ai-diff-audit.sh --base main --ignore-path 'dist/' --ignore-path '*.pb.go' --disable-rule DEBUG_RESIDUE

# 11. Emit Markdown report or SARIF 2.1.0 for GitHub Code Scanning [NEW in v1.6.0]
bash ai-diff-audit/scripts/ai-diff-audit.sh --base origin/main --format markdown
bash ai-diff-audit/scripts/ai-diff-audit.sh --base origin/main --format sarif > ai-diff-audit.sarif
```

`--working` covers tracked changes, including staged changes. Untracked files that `.gitignore` does not exclude are listed as an `UNTRACKED_FILES` warning; pass `--include-untracked` to audit their contents too. `--allow-path` matches the exact path or its descendants and checks both ends of a rename. Deletions, binary files, and permission-only changes count toward scope. An empty diff is valid. Incomplete file sections and truncated hunks return exit code 2 with a diagnostic and no verdict.

`--commit REF` accepts a commit SHA, branch, or tag and ignores working-tree and index changes. For a merge, it audits what landed relative to the first parent. At a shallow history boundary, fetch more history before auditing that commit.

The verdict reports findings. The **Gate** field shows the selected policy and whether the run was allowed, blocked, or report-only. JSON includes those fields and the exit code in `summary.gate`. Exit codes are `0` when the gate allows the run or is report-only, `1` when findings block the run, and `2` when the audit could not complete. Report-only still returns `2` for invalid input.

---

## Example Output

```text
=== AI DIFF AUDIT RECEIPT ===
Scope      : git diff HEAD (working tree)
Verdict    : FAIL (critical: 3, warnings: 1)
Blast      : 2 file(s), +11 / -3 lines
Assertions : +0 / -1 in test files

Findings:
  1. [CRITICAL] TEST_SKIP_ADDED @ tests/test_calc.py:4
     Added pytest skip/xfail decorator
     > @pytest.mark.skip(reason="flaky")
  2. [CRITICAL] ERROR_MASKING @ src/calc.py:4
     Added multi-line 'except: pass' swallowing errors
     > except Exception: -> pass
  3. [CRITICAL] DELETED_TEST_ASSERTIONS @ tests/test_calc.py
     Net-deleted 1 assertion(s) in test file (-1 removed / +0 added)
  4. [WARNING] LINTER_SUPPRESSED @ src/calc.py:3
     Added '# type: ignore' silencing type checker
     > return a + b  # type: ignore
=============================
```

---

## What It Checks

| Rule | Severity | What It Catches (Changed Lines Only) |
| :--- | :--- | :--- |
| `TEST_SKIP_ADDED` | `CRITICAL` | `@pytest.mark.skip`, `xfail`, `unittest.skip`, `it.skip`, `xit`, `t.Skip`, `#[ignore]` |
| `ASSERTION_WEAKENED` | `CRITICAL` | Same assertion count, weaker check: `== 8.17` → `>= 0` / `is not None` / bare truthiness, `assertEqual` → `assertTrue`, `assert_called_once_with` → `assert_called`, `pytest.raises(ValueError)` → `pytest.raises(Exception)`, Jest `toEqual`/`toBe` → `toBeDefined`/`toBeTruthy`/`.not.toBeNull`, testify `Equal` → `NotNil`, Rust `assert_eq!` → `assert!`, compound Python asserts (`and`/`or`), shell test expressions (`[ ... -eq ... ]`, `[[ ... == ... ]]`, `(( ... ))`) including Python asserts in shell heredocs, `grep -q` pattern loosening, `[[ == ]]` glob loosening, and file-test primary loosening (`-f`/`-s` → `-e`) (`v1.5.0`, compound + shell in v1.6.1, grep/glob/file-test in v1.6.2) |
| `DELETED_TEST_ASSERTIONS` | `CRITICAL` | Net-deleted `assert`, `expect(...)`, `assert_eq!`, `t.Error`/`t.Fatal`, including when the whole test file is removed |
| `TEST_ASSERTION_BYPASSED` | `WARNING` | An added bare return can skip an existing Python assertion in a visible test body |
| `ASSERTION_MOVED` | `WARNING` | A removed Python assertion appears intact in a newly checked imported test helper. Review the helper call and its inputs |
| `TAUTOLOGICAL_TEST_ASSERT` | `CRITICAL` | Fake-green `assert True`, `mock.assert_called*` without `()`, or vacuous `assert all([])` (`v1.2.0`) |
| `ERROR_MASKING` | `CRITICAL` | `\|\| true`, `; true`, `set +e`, inline/multi-line `except: pass`, empty `catch {}` |
| `LEAKED_SECRET` | `CRITICAL` | `sk-`, `ghp_`, `github_pat_`, `AKIA`, `xox*`, private key headers, DB password URIs (auto-redacted in output; ignores obvious placeholders) |
| `MERGE_CONFLICT_MARKER` | `CRITICAL` | Unresolved `<<<<<<<`, `=======`, `>>>>>>>` markers |
| `OUT_OF_SCOPE_EDIT` | `CRITICAL` | Modified files outside `--allow-path` prefixes |
| `SILENT_PATH_JOIN_WIPE` | `WARNING` | `urljoin(base, "/path")` with leading `/` silently stripping `/v1` base prefixes (`v1.2.0`) |
| `LINTER_SUPPRESSED` | `WARNING` | `# type: ignore`, `# noqa`, `// @ts-ignore`, `eslint-disable`, `#[allow(...)]` |
| `SENSITIVE_FILE_TOUCHED` | `WARNING` | `.github/workflows/`, `Dockerfile`, lockfiles, `.env*`, `migrations/` |
| `BLAST_RADIUS_FILES` / `LINES` | `WARNING` | Diff exceeding `--max-files` (15) or `--max-lines` (600) |
| `DEBUG_RESIDUE` / `HIDDEN_CRLF` | `WARNING` | `breakpoint()`, `pdb.set_trace()`, `debugger`, non-test `console.log()`, or `\r\n` endings |
| `EXEC_BIT_REMOVED` | `WARNING` | A file's mode changes from `100755` to `100644`, so a script or hook may fail with `Permission denied` (`v1.5.0`) |
| `UNTRACKED_FILES` | `WARNING` | `--working` found new files outside the diff; stage them or pass `--include-untracked` (`v1.5.0`) |
| `AUDIT_POLICY_CHANGED` | `WARNING` | The diff edits `.ai-diff-audit.json`. Always on (`v1.5.0`) |
| `INVALID_SUPPRESSION` | `WARNING` | An added inline waiver has no `reason=`, names an unknown rule, or targets a rule that cannot be waived inline. Always on (`v1.5.0`) |

---

## Repository Policy

Commit an optional `.ai-diff-audit.json` at the repository root. It is plain JSON, so no extra dependency is needed.

```json
{
  "max_files": 25,
  "max_lines": 1200,
  "allow_paths": ["src", "tests"],
  "ignore_paths": ["dist/", "*.pb.go", "tests/__snapshots__/"],
  "rules": {
    "DEBUG_RESIDUE": "off",
    "SENSITIVE_FILE_TOUCHED": "critical"
  }
}
```

- **The policy comes from the baseline, not from the change.** `--working` and `--staged` read the file at `HEAD`, `--base REF` reads it at `REF`, and `--commit REF` reads it at the parent. An agent cannot relax its own audit by editing the file in the same diff. Such an edit is reported as `AUDIT_POLICY_CHANGED`.
- `ignore_paths` entries are path prefixes or globs (a glob without `/` matches the file name anywhere). Matching files skip content checks and size limits. Scope and sensitive-path checks still apply to them.
- `rules` sets any rule to `off`, `warning`, or `critical`. Unknown keys, unknown rules, and invalid values exit `2` instead of being silently ignored.
- CLI flags win: `--max-files`, `--max-lines`, and `--allow-path` replace the configured values, `--ignore-path` adds patterns, and `--disable-rule RULE` turns a rule off. Use `--config PATH` to pick a file explicitly or `--no-config` to skip it. `--diff-file` audits only use a policy passed with `--config`.

### Inline waivers

When a flagged line is intentional, waive it on the same line or the line above. A reason is required:

```python
try:
    close_socket()
# ai-diff-audit: ignore ERROR_MASKING reason=best-effort cleanup on shutdown
except OSError:
    pass
```

Waived findings do not affect the verdict. They are still listed under `Suppressed` in the receipt, in the JSON `suppressed` array, and as GitHub notices. Waivers work in comments for Python, shell, JS/TS, Go, Rust, and Ruby files. `LEAKED_SECRET`, `MERGE_CONFLICT_MARKER`, and file-level rules such as `DELETED_TEST_ASSERTIONS` cannot be waived inline; change them in the policy file, where the edit is visible.

---

## Run Tests Locally

The test suite includes labeled patches for intentional documentation examples, removed assertions, disabled tests, and scope changes. Checks operate on unified diffs. Missing surrounding lines, multi-line constructs, and changes in test intent still need human review.

A PASS means the diff triggered none of the configured checks. Run the project's tests and review the behavioral changes before merging.

```bash
bash tests/run-tests.sh
```

---

## Agent Skill Support (`SKILL.md`)

This repository includes a standard `SKILL.md` for Claude Code, Cursor, and Codex so your coding agent can invoke `ai-diff-audit` automatically before committing or summarizing a PR.

---

## Companion Projects & Daily Receipts

- **Interactive Receipts & Guard Snippets**: [harveyi.com](https://harveyi.com)
- **Companion Repo (Shell & Hook Guards)**: [haiwei971-ui/ai-verify-guards](https://github.com/haiwei971-ui/ai-verify-guards)
- **Daily Verified AI Coding Receipts**: [@lxy71 on X](https://x.com/lxy71)

## License

MIT — see [LICENSE](LICENSE).
