# Changelog

All notable changes to `ai-diff-audit` are documented in this file.
This project follows [Semantic Versioning](https://semver.org/).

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
