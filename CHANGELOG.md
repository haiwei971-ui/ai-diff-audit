# Changelog

All notable changes to `ai-diff-audit` are documented in this file.
This project follows [Semantic Versioning](https://semver.org/).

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
