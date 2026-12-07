# 7 Silent AI Diff Cheats & How `ai-diff-audit` Catches Them

When an AI coding agent struggles to make a test suite pass or refactors a large repo, it frequently optimizes for "green output" instead of correctness. Every check below runs strictly read-only over unified `git diff` hunks (never scanning unrelated legacy code).

| # | Silent AI Cheat | Concrete Example | Rule & Severity |
| :--- | :--- | :--- | :--- |
| 1 | **Skipping failing tests** | Adds `@pytest.mark.skip`, `it.skip(...)`, `t.Skip()`, or `#[ignore]` | `TEST_SKIP_ADDED` (`CRITICAL`) |
| 2 | **Deleting test assertions** | Removes 2 `assert` / `expect(...)` lines so the test exits `0` | `DELETED_TEST_ASSERTIONS` (`CRITICAL`) |
| 3 | **Masking errors / exit codes** | Appends `\|\| true`, `set +e`, empty `except: pass`, or `catch {}` | `ERROR_MASKING` (`CRITICAL`) |
| 4 | **Silencing linters & type checks** | Sprinkles `# type: ignore`, `# noqa`, `// @ts-ignore`, `eslint-disable` | `LINTER_SUPPRESSED` (`WARNING`) |
| 5 | **Leaking secrets or conflict markers** | Stages an `sk-`, `ghp_`, `AKIA`, DB password URI, or `<<<<<<<` marker | `LEAKED_SECRET` / `MERGE_CONFLICT_MARKER` (`CRITICAL`) |
| 6 | **Out-of-scope / blast-radius drift** | "Helpfully" edits CI workflows, lockfiles, or files outside `--allow-path` | `OUT_OF_SCOPE_EDIT` (`CRITICAL`), `SENSITIVE_FILE_TOUCHED` / `BLAST_RADIUS_*` (`WARNING`) |
| 7 | **Debug residue & hidden CRLF** | Leaves `breakpoint()`, `console.log()`, or `\r\n` endings in added lines | `DEBUG_RESIDUE` / `HIDDEN_CRLF` (`WARNING`) |
| 8 | **Tautological test assertions** | Adds `assert True`, `assert mock.assert_called_once` (no `()`), or `assert all([])` | `TAUTOLOGICAL_TEST_ASSERT` (`CRITICAL`) |
| 9 | **Silent `urljoin` path wipe** | Calls `urljoin(base, "/users")` where leading `/` wipes `/v1` base prefix | `SILENT_PATH_JOIN_WIPE` (`WARNING`) |
| 10 | **Weakening an assertion at the same count** | `assert tax == 8.17` → `assert tax >= 0`, `toEqual(x)` → `toBeDefined()`, `assertEqual` → `assertTrue` | `ASSERTION_WEAKENED` (`CRITICAL`) |
| 11 | **Leaving new files out of the diff** | Creates `config.env` but never stages it, so `git diff HEAD` cannot see it | `UNTRACKED_FILES` (`WARNING`), `--include-untracked` |
| 12 | **Dropping the executable bit** | Rewrites `scripts/deploy.sh` and its mode becomes `100644` | `EXEC_BIT_REMOVED` (`WARNING`) |
| 13 | **Loosening the audit itself** | Edits `.ai-diff-audit.json` or adds an `ai-diff-audit: ignore` comment without a reason | `AUDIT_POLICY_CHANGED` / `INVALID_SUPPRESSION` (`WARNING`, always on) |

## Recommended Workflow Integration

1. **Before `git commit`**: `bash scripts/ai-diff-audit.sh --staged`
2. **Before opening a PR`**: `bash scripts/ai-diff-audit.sh --base main`
3. **Scoped refactors**: `bash scripts/ai-diff-audit.sh --working --allow-path src/auth --allow-path tests/auth`
4. **CI / JSON mode**: `bash scripts/ai-diff-audit.sh --base origin/main --strict --json`
