# Changelog

All notable changes to `ai-diff-audit` are documented in this file.
This project follows [Semantic Versioning](https://semver.org/).

## Unreleased

- Read the package version when running `ai_diff_audit/cli.py` directly. For the original v1.7.0 checkout, use `python3 scripts/audit-diff.py --version` or `python3 -m ai_diff_audit --version`.

## [1.7.0] - 2026-12-15

- [GitHub Release](https://github.com/haiwei971-ui/ai-diff-audit/releases/tag/v1.7.0) with wheel, source distribution and SHA-256 checksums.
- Flag Python test assertions bypassed by early returns or moved into imported helpers. Report the enforcement decision separately from the audit verdict.

- Add detection benchmark and shared verification protocol.
- Package protocol resources and verify installed distributions on Python 3.9 and 3.13.
- Verify shared protocol compatibility with two Audit-only warning aliases.
- Preserve mainline receipt, labeled benchmark, and upgrade/rollback checks.

## [1.6.2] - 2026-12-07

- `ASSERTION_WEAKENED` now catches `grep -q` pattern loosening in shell tests (`grep -q "v1.3.0"` → `grep -q "v1"`, anchor removal, `\.` → `.`, trailing `.*` broadening, `+` → `*`, `-i` added, `-F` dropped) by comparing the old and new patterns directly, plus `[[ == ]]` glob loosening (`ok` → `o*`, `report.txt` → `*.txt`) and file-test primary loosening (`[ -f ... ]` → `[ -e ... ]`, `test -s ...` → `test -e ...`). Value updates and tightenings are not flagged.
- New `tests/test_classifier.py` (stdlib `unittest`, run as Test 15) covers the pattern/glob/grep helpers, shell strength, and compound Python asserts at unit level. It also asserts the package `VERSION` matches `pyproject.toml` — v1.6.1 shipped with `ai_diff_audit/__init__.py` still at 1.6.0, and this test exists so a version bump can never half-land again.
- Regression cases added to Test 10: 6 new weakenings caught, 4 new legitimate edits ignored (23 caught / 12 ignored, up from 17 / 8).

## [1.6.1] - 2026-12-07

- `ASSERTION_WEAKENED` now catches compound Python assertions (`assert x == 0 and ...` → `assert x >= 0 and ...`), which the AST classifier previously left unclassified, and shell test expressions (`[ ... -eq ... ]` → `[ ... -ge ... ]`, `[[ ... == ... ]]` → `[[ ... != ... ]]`, `(( ... == ... ))` → `(( ... >= ... ))`), including Python `assert` lines embedded in shell heredocs. Found by the first dogfood run of the action on `ai-verify-guards` (PR #2), where a planted `== 0` → `>= 0` weakening in a bash test suite went unflagged.
- Regression cases added to Test 10: 5 new weakenings caught, 2 new legitimate edits ignored (17 caught / 8 ignored, up from 12 / 6).

## [1.6.0] - 2026-12-07

- **Installable zero-dependency Python package (`pyproject.toml` + `ai_diff_audit/`)**: Supports `uvx`, `pipx`, `pip install`, and `python3 -m ai_diff_audit` with `dependencies = []` while keeping `scripts/audit-diff.py` and `scripts/ai-diff-audit.sh` working directly from source.
- **Native `pre-commit` integration (`.pre-commit-hooks.yaml`)**: Provides `ai-diff-audit` and `ai-diff-audit-strict` staged-diff hooks.
- **Markdown & SARIF 2.1.0 outputs**: Added `--format markdown`, `--format sarif`, `--summary-file PATH`, and `--sarif-file PATH` (including inline waiver `suppressions` in SARIF).
- **Marketplace-ready GitHub Action (`action.yml`)**: Added `branding`, automatic `$GITHUB_STEP_SUMMARY` Markdown report (`write-summary: "true"`), optional `sarif-file` output, and step `outputs` (`verdict`, `critical-count`, `warning-count`, `sarif-file`).

## [1.5.0] - 2026-12-07

- `ASSERTION_WEAKENED` (`CRITICAL`) flags an exact assertion replaced by a weaker one in the same change block, even when the assertion count stays the same. Covers Python `assert`, unittest, `unittest.mock`, `pytest.raises`, Jest/Vitest, Chai, Go testify, and Rust.
- Optional `.ai-diff-audit.json` policy with `max_files`, `max_lines`, `allow_paths`, `ignore_paths`, and per-rule `off`/`warning`/`critical`. The policy is read from the baseline commit, so a change cannot relax its own audit. Invalid policies exit 2.
- New CLI flags: `--ignore-path`, `--disable-rule`, `--config`, `--no-config`, and `--include-untracked`.
- Inline waivers (`# ai-diff-audit: ignore RULE reason=...`) for line-level heuristics. Waived findings stay visible in every output format. Secrets, conflict markers, and file-level rules cannot be waived inline.
- `UNTRACKED_FILES`, `EXEC_BIT_REMOVED`, `AUDIT_POLICY_CHANGED`, and `INVALID_SUPPRESSION` warnings.
- The GitHub Action gains an `ignore-paths` input. JSON output adds `policy` and `suppressed`.

## [1.4.0] - 2026-12-06

- Scope code heuristics by file type and skip matches inside same-line code examples and comments. Documentation still counts toward path and size policy.
- Detect more Python test weakening, including runtime `pytest.xfail()`, removed exception or mock assertions, and tuple assertions.
- Add a reusable GitHub Action with report-only rollout and configurable severity. Invalid inputs still fail the workflow.
- Add labeled regression cases for finding accuracy, scope, and exit behavior.

## [1.3.0] - 2026-12-06

- `--commit REF` audits a single commit in any output format. Merge commits are compared with their first parent, and root commits are compared with the empty tree.
- Combined patches and commits with unavailable history at a shallow boundary produce an explicit audit error.

## [1.2.0] - 2026-11-30

### Added
- **GitHub Actions PR Annotations (`--format github`)**: Emits native `::error`, `::warning`, and `::notice` workflow commands (with RFC-safe `%`/`\r`/`\n`/`:`/`,` escaping) so findings appear directly inline on Pull Request diffs with zero third-party actions or dependencies.
- **`TAUTOLOGICAL_TEST_ASSERT` (`CRITICAL`)**: Flags fake-green assertions added in test diffs — `assert True`, `mock.assert_called*` / `mock.assert_awaited*` without `()`, and vacuous `assert all([])`.
- **`SILENT_PATH_JOIN_WIPE` (`WARNING`)**: Flags `urljoin(base, "/...")` in Python diffs where a leading `/` on the endpoint argument silently strips `/v1` base path prefixes (RFC 3986 §5.2.2).
- **`--version` flag** (`ai-diff-audit 1.2.0`) and `version` field in JSON output.

## [1.1.0] - 2026-11-25

### Added & Fixed (PR #1 — `codex/reliable-diff-audits`)
- **Hardened Git diff invocation**: Added `--no-optional-locks`, `--no-ext-diff`, `--no-textconv`, `--find-renames`, `--end-of-options` base-ref validation (blocks flag injection), and empty-tree fallback for repositories without an initial `HEAD` commit.
- **Full path & hunk state parser (`diff_sections`)**: Accurately parses quoted UTF-8 paths, paths with spaces, binary/mode-only edits, renames (auditing both old and new paths against `--allow-path`), full test-file deletions (`DELETED_TEST_ASSERTIONS`), and truncated diff hunks (exit code `2`).
- **Context-aware `except: pass` detection**: Uses hunk context lines and indentation comparison to catch existing `except` blocks whose body was changed to `pass`.
- **Multi-match line secret scanning**: Evaluates each secret regex match independently so a comment containing `"example"` on the same line no longer masks a real token.
- **Terminal control-character sanitization** in human-readable receipts and raw binary stdin reading to preserve CRLF detection.

## [1.0.0] - 2026-11-23

### Added
- Initial public release of `scripts/audit-diff.py` and `scripts/ai-diff-audit.sh`.
