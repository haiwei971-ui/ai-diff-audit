#!/usr/bin/env python3
"""
ai-diff-audit: Zero-dependency, strictly read-only Git diff auditor for AI coding agents.

Catches the quiet ways coding agents make diffs look green:
  1. Test cheating (added skip/xfail/ignore markers or net-deleted assertions in test files)
  2. Swallowed errors & masked exit codes (`|| true`, `set +e`, empty `except: pass`, empty `catch {}`)
  3. Silenced linters / type checks (`# type: ignore`, `# noqa`, `@ts-ignore`, `eslint-disable`)
  4. Blast-radius drift (too many files/lines, sensitive infra/lockfile edits, out-of-scope paths)
  5. Leaked secrets, unresolved merge conflict markers, hidden CRLF, and debug residue

Built by Harvey | Tech Builder (@lxy71 · https://harveyi.com)
License: MIT
"""

import argparse
import ast
import codecs
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass, asdict
from pathlib import PurePosixPath
from typing import Iterator, List, Optional, Tuple

VERSION = "1.4.0"


@dataclass
class Finding:
    severity: str  # "CRITICAL" or "WARNING"
    rule: str
    file: str
    line: int
    message: str
    snippet: str = ""


# --- Patterns (applied ONLY to added/removed diff lines) ---

TEST_FILE_RE = re.compile(
    r"(^|/)(tests?|specs?|__tests__)/|"
    r"(_test\.(py|go|rs|rb|ts|tsx|js|jsx)|"
    r"\.(test|spec)\.(ts|tsx|js|jsx|mjs|cjs)|"
    r"test_[^/]+\.py)$",
    re.IGNORECASE,
)

SKIP_TEST_PATTERNS = [
    (re.compile(r"@\s*pytest\.mark\.(skip|skipif|xfail)\b"), "Added pytest skip/xfail decorator"),
    (re.compile(r"@\s*unittest\.skip(If|Unless)?\b"), "Added unittest skip decorator"),
    (re.compile(r"@\s*(?:unittest\.)?expectedFailure\b"), "Added unittest expectedFailure decorator"),
    (re.compile(r"\bpytest\.(?:skip|xfail|importorskip)\s*\("), "Added a pytest call that may suppress a test failure"),
    (re.compile(r"\b(it|test|describe)\.skip\s*\("), "Added JS/TS .skip() on test"),
    (re.compile(r"\b(xit|xtest|xdescribe)\s*\("), "Added disabled xit/xtest/xdescribe test"),
    (re.compile(r"\bt\.Skip(Now|f)?\s*\("), "Added Go t.Skip() call"),
    (re.compile(r"#\s*\[\s*ignore\b"), "Added Rust #[ignore] attribute on test"),
]

MOCK_ASSERTION = re.compile(
    r"assert_(?:called(?:_once)?(?:_with)?|awaited(?:_once)?(?:_with)?|"
    r"not_called|not_awaited|any_call|any_await|has_calls|has_awaits)"
)

SILENT_RUNTIME_PATTERNS = [
    (
        re.compile(r"\burljoin\s*\([^,]+,\s*['\"]/[^/'\"][^'\"]*['\"]\s*\)"),
        "urljoin(..., '/path') with leading '/' wipes out base URL path prefixes like '/v1' (RFC 3986)",
    ),
]

ASSERTION_PATTERNS = re.compile(
    r"^\s*assert\b|"
    r"\bself\.assert[A-Z]\w*\s*\(|"
    r"\bwith\s+pytest\.(?:raises|warns)\s*\(|"
    r"\.assert_(?:called|awaited|not_called|not_awaited|any_call|any_await|has_calls|has_awaits)\w*\s*\(|"
    r"\bassert_(eq|ne|matches)?!\s*\(|"
    r"\bexpect\s*\(|"
    r"\bt\.(Error|Errorf|Fatal|Fatalf|Fail|FailNow)\s*\(|"
    r"\b(require|assert)\.[A-Z]\w*\s*\("
)

SHELL_MASKING_PATTERNS = [
    (re.compile(r"\|\|\s*true\b"), "Added '|| true' which masks non-zero exit codes"),
    (re.compile(r";\s*true\s*$"), "Added '; true' which masks prior command exit code"),
    (re.compile(r"\bset\s+\+e\b"), "Disabled shell errexit with 'set +e'"),
]
ERROR_MASKING_PATTERNS = {
    "shell": SHELL_MASKING_PATTERNS,
    "python": [(re.compile(r"^\s*except\b.*:\s*pass\s*$"), "Added inline 'except: pass' swallowing errors")],
    "javascript": [(re.compile(r"\bcatch\s*(\([^)]*\))?\s*\{\s*\}"), "Added empty 'catch {}' block swallowing errors")],
}

LINTER_SILENCE_PATTERNS = [
    (re.compile(r"#\s*type:\s*ignore\b"), "Added '# type: ignore' silencing type checker"),
    (re.compile(r"#\s*noqa\b"), "Added '# noqa' silencing Python linter"),
    (re.compile(r"//\s*@ts-(ignore|nocheck|expect-error)\b"), "Added TypeScript suppression directive"),
    (re.compile(r"(/\*\s*|//\s*)eslint-disable\b"), "Added eslint-disable directive"),
    (re.compile(r"#\s*\[allow\([^\]]+\)\]"), "Added Rust #[allow(...)] suppression"),
]

SECRET_PATTERNS = [
    (re.compile(r"\bsk-(proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b"), "Possible API secret key (sk-...)"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "Possible GitHub personal/OAuth token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "Possible GitHub fine-grained PAT"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "Possible AWS Access Key ID"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "Possible Slack token"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "Private key header found in diff"),
    (
        re.compile(r"\b(postgres|postgresql|mysql|mongodb(\+srv)?|redis)://[^/\s:@]+:[^/\s@]{4,}@"),
        "Database URI with embedded password",
    ),
]

PLACEHOLDER_SECRET_RE = re.compile(
    r"(REDACTED|YOUR[_-]?KEY|EXAMPLE|DUMMY|FAKE|PLACEHOLDER|CHANGEME|TEST[_-]?KEY|xxxx|<[^>]+>)",
    re.IGNORECASE,
)

CONFLICT_MARKER_RE = re.compile(r"^(<{7}|={7}|>{7})(\s|$)")

DEBUG_RESIDUE_PATTERNS = {
    "python": [
        (re.compile(r"\bbreakpoint\s*\(\s*\)"), "Added Python breakpoint() call"),
        (re.compile(r"\bpdb\.set_trace\s*\("), "Added pdb.set_trace() call"),
    ],
    "javascript": [
        (re.compile(r"^\s*debugger\s*;?\s*$"), "Added JS/TS debugger statement"),
        (re.compile(r"\bconsole\.log\s*\("), "Added console.log() in non-test code"),
    ],
}

SENSITIVE_PATH_PATTERNS = [
    re.compile(r"^\.github/workflows/"),
    re.compile(r"(^|/)Dockerfile(\.|$)"),
    re.compile(r"(^|/)docker-compose[^/]*\.ya?ml$"),
    re.compile(r"(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|poetry\.lock|Cargo\.lock)$"),
    re.compile(r"(^|/)\.env(\.|$)"),
    re.compile(r"(^|/)(migrations|alembic)/"),
]


LANGUAGE_BY_SUFFIX = {
    **dict.fromkeys((".py", ".pyi"), "python"),
    **dict.fromkeys((".sh", ".bash", ".zsh", ".bats"), "shell"),
    **dict.fromkeys((".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"), "javascript"),
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
}
DOCUMENT_SUFFIXES = {".md", ".markdown", ".rst", ".adoc", ".txt"}
QUOTED_TEXT = r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*" """.rstrip()
SHELL_NONCODE = re.compile(QUOTED_TEXT + r"|(?<!\S)#.*")
SLASH_NONCODE = re.compile(QUOTED_TEXT + r"|\x60[^\x60]*\x60|(?P<comment>//.*|/\*.*?(?:\*/|$))")


def file_language(path: str) -> str:
    name = PurePosixPath(path).name
    suffix = PurePosixPath(path).suffix.lower()
    if name == "Dockerfile" or name.startswith("Dockerfile.") or (
        path.startswith(".github/workflows/") and suffix in (".yml", ".yaml")
    ):
        return "shell"
    return LANGUAGE_BY_SUFFIX.get(suffix, "")


def code_on_line(content: str, language: str) -> Tuple[str, str]:
    """Blank same-line literals and comments while keeping regex offsets aligned."""
    comment = ""
    if language == "python":
        masked = list(content)
        try:
            for token in tokenize.generate_tokens(io.StringIO(content).readline):
                if token.type in (tokenize.STRING, tokenize.COMMENT):
                    begin, end = token.start[1], token.end[1]
                    masked[begin:end] = " " * (end - begin)
                    if token.type == tokenize.COMMENT:
                        comment = token.string
        except (tokenize.TokenError, IndentationError):
            # A patch may display only part of a logical Python statement.
            pass
        return "".join(masked), comment
    if language in ("shell", "ruby"):
        return SHELL_NONCODE.sub(lambda match: " " * len(match[0]), content), ""
    if language in ("javascript", "go", "rust"):
        comments = [match["comment"] for match in SLASH_NONCODE.finditer(content) if match["comment"]]
        return SLASH_NONCODE.sub(lambda match: " " * len(match[0]), content), " ".join(comments)
    return "", ""


def python_test_warning(content: str, code: str) -> str:
    if not (re.match(r"^\s*assert\b", code) or ".assert_" in code):
        return ""
    try:
        tree = ast.parse(content.lstrip())
    except (SyntaxError, ValueError):
        return ""
    for statement in tree.body:
        expression = statement.test if isinstance(statement, ast.Assert) else None
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Attribute):
            expression = statement.value
        if isinstance(expression, ast.Attribute) and MOCK_ASSERTION.fullmatch(expression.attr):
            return f"Mock assertion '{expression.attr}' referenced without '()'"
        if not isinstance(statement, ast.Assert):
            continue
        if isinstance(expression, ast.Constant) and expression.value is True:
            return "Added tautological 'assert True' that checks nothing"
        if isinstance(expression, ast.Tuple) and any(not isinstance(item, ast.Starred) for item in expression.elts):
            return "Assert checks a non-empty tuple, which is always truthy"
        if (
            isinstance(expression, ast.Call) and isinstance(expression.func, ast.Name)
            and expression.func.id == "all" and len(expression.args) == 1 and not expression.keywords
        ):
            argument = expression.args[0]
            if (isinstance(argument, (ast.List, ast.Tuple)) and not argument.elts) or (
                isinstance(argument, ast.Dict) and not argument.keys
            ):
                return "Vacuous 'assert all([])' on an empty literal"
    return ""


def allowed_prefix(path: str) -> str:
    relative = path.rstrip("/")
    if not relative or relative.startswith("/") or "\\" in path or ".." in relative.split("/"):
        raise ValueError(f"Invalid --allow-path value {path!r}. Use a repository-relative path.")
    return PurePosixPath(relative).as_posix()


def redact_snippet(text: str, max_len: int = 100) -> str:
    """Redact potential secrets before displaying any snippet."""
    cleaned = text.rstrip("\r\n")
    for pattern, _ in SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED_SECRET]", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def is_test_file(path: str) -> bool:
    return bool(TEST_FILE_RE.search(path))


def is_sensitive_path(path: str) -> bool:
    return any(p.search(path) for p in SENSITIVE_PATH_PATTERNS)


def run_git_diff(repo_dir: str, mode: str, ref: Optional[str]) -> str:
    git = ["git", "--no-optional-locks", "-C", repo_dir]
    cmd = git + [
        "-c", "core.quotePath=true", "-c", "diff.suppressBlankEmpty=false",
        "show" if mode == "commit" else "diff",
        "--no-color", "--no-ext-diff", "--no-textconv",
        "--no-relative", "--src-prefix=a/", "--dst-prefix=b/", "--find-renames", "--unified=1",
        "--output-indicator-new=+", "--output-indicator-old=-", "--output-indicator-context= ",
        "--submodule=short", "--ignore-submodules=none",
    ]
    if mode == "staged":
        cmd.append("--cached")
    elif mode in ("base", "commit"):
        if not ref:
            raise ValueError(f"--{mode} requires a git ref (e.g. main)")
        resolved = subprocess.run(
            git + ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
            capture_output=True,
        )
        if resolved.returncode:
            label = "base" if mode == "base" else "commit"
            raise ValueError(f"Could not resolve {label} ref: {ref!r}")
        commit = resolved.stdout.decode("ascii").strip()
        if mode == "commit":
            if subprocess.run(
                git + ["rev-parse", "--is-shallow-repository"], capture_output=True, check=True,
            ).stdout.strip() == b"true":
                shallow_file = subprocess.run(
                    git + ["rev-parse", "--git-path", "shallow"], capture_output=True, check=True,
                ).stdout.rstrip(b"\n")
                with open(os.path.join(repo_dir, os.fsdecode(shallow_file)), "rb") as fh:
                    if commit.encode("ascii") in fh.read().splitlines():
                        raise ValueError("Commit parent is unavailable in this shallow clone. Fetch more history.")
            cmd.extend(["--format=", "--no-notes", "--no-show-signature", "--root", "--diff-merges=first-parent", commit])
        else:
            cmd.append(f"{commit}...HEAD")
    elif mode == "working":
        # Include both staged and unstaged changes relative to HEAD when HEAD exists
        head_check = subprocess.run(
            git + ["rev-parse", "--verify", "HEAD"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if head_check.returncode == 0:
            cmd.append("HEAD")
        else:
            empty_tree = subprocess.run(
                git + ["hash-object", "-t", "tree", "--stdin"], input=b"", capture_output=True, check=True,
            )
            cmd.append(empty_tree.stdout.decode("ascii").strip())
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    proc = subprocess.run(
        cmd + ["--"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git diff failed (exit {proc.returncode}): {err}")
    return proc.stdout.decode("utf-8", errors="replace")


HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
QUOTED_PATH_RE = re.compile(r'^"(?:[^"\\]|\\.)*"')
EXCEPT_HEADER_RE = re.compile(r"^([ \t]*)except(?:\s+[^:]+)?\s*:\s*(?:#.*)?$")
PASS_RE = re.compile(r"^([ \t]*)pass\s*(?:#.*)?$")
DISPLAY_CONTROLS = {i: repr(chr(i))[1:-1] for i in (*range(32), 127)}


def patch_path(raw: str, prefix: str = "") -> Optional[str]:
    quoted = QUOTED_PATH_RE.match(raw)
    if quoted:
        raw = codecs.escape_decode(quoted.group()[1:-1].encode("utf-8"))[0].decode("utf-8", "replace")
    else:
        raw = raw.partition("\t")[0]
    return raw.removeprefix(prefix) if raw and raw != "/dev/null" else None


def git_header_paths(raw: str) -> Tuple[Optional[str], Optional[str]]:
    # On ordinary mode-only/binary changes Git prints the same path twice. Paths
    # containing spaces can be unquoted, so splitting at the first space is unsafe.
    midpoint = len(raw) // 2
    if raw.startswith("a/") and raw[midpoint:midpoint + 3] == " b/":
        old = patch_path(raw[:midpoint], "a/")
        new = patch_path(raw[midpoint + 1:], "b/")
        if old == new:
            return old, new
    quoted = QUOTED_PATH_RE.match(raw)
    if quoted:
        tail = raw[quoted.end():].removeprefix(" ")
        return patch_path(quoted.group(), "a/"), patch_path(tail, "b/")
    return None, None


def diff_sections(diff_text: str) -> Iterator[Tuple[Optional[str], Optional[str], List[Tuple[str, int, str, bool]]]]:
    old_path = new_path = None
    changes = []
    old_left = new_left = new_line = 0
    git_header = False
    has_hunk = False

    for raw in diff_text.split("\n"):
        line = raw.removesuffix("\r")
        if old_left or new_left:
            marker = line[:1]
            if marker == "\\":
                continue  # Git's "No newline at end of file" marker.
            if marker not in (" ", "+", "-"):
                raise ValueError("Invalid or truncated diff hunk")
            changes.append((marker, new_line, line[1:], raw.endswith("\r")))
            if marker != "+":
                old_left -= 1
            if marker != "-":
                new_left -= 1
                new_line += 1
            if min(old_left, new_left) < 0:
                raise ValueError("Invalid diff hunk line counts")
            continue

        if line.startswith(("diff --cc ", "diff --combined ", "@@@")):
            raise ValueError("Combined diffs are unsupported. Audit the merge with --commit REF.")
        if line.startswith("diff --git "):
            yield old_path, new_path, changes
            old_path, new_path = git_header_paths(line[len("diff --git "):])
            git_header = True
            has_hunk = False
            changes = []
        elif line.startswith(("rename from ", "copy from ")):
            old_path = patch_path(line.split(" ", 2)[2])
        elif line.startswith(("rename to ", "copy to ")):
            new_path = patch_path(line.split(" ", 2)[2])
        elif line.startswith("--- "):
            if has_hunk and not git_header:
                yield old_path, new_path, changes
                changes = []
            old_path = patch_path(line[4:], "a/")
        elif line.startswith("+++ "):
            new_path = patch_path(line[4:], "b/")
        elif line.startswith("@@ "):
            hunk = HUNK_RE.match(line)
            if not hunk or not (old_path or new_path):
                raise ValueError("Invalid diff hunk header")
            old_left = int(hunk[1] or 1)
            new_line = int(hunk[2])
            new_left = int(hunk[3] or 1)
            changes.append(("", new_line, "", False))
            has_hunk = True
        elif line.startswith("Binary files ") and not (old_path or new_path):
            # External patches may mark one side /dev/null for a binary add/delete.
            old_raw, boundary, new_raw = line[13:].removesuffix(" differ").partition(" and ")
            if boundary:
                old_path = patch_path(old_raw, "a/")
                new_path = patch_path(new_raw, "b/")

    if old_left or new_left:
        raise ValueError("Truncated diff hunk")
    yield old_path, new_path, changes


def parse_and_audit_diff(
    diff_text: str,
    max_files: int,
    max_lines: int,
    allow_paths: List[str],
) -> Tuple[dict, List[Finding]]:
    normalized_allows = [allowed_prefix(path) for path in allow_paths]
    findings: List[Finding] = []
    files_seen: dict = {}
    touched_paths: dict = {}
    total_added = 0
    total_removed = 0
    test_assertions_added: dict = {}
    test_assertions_removed: dict = {}

    crlf_reported_files = set()

    for old_path, new_path, changes in diff_sections(diff_text):
        current_file = new_path or old_path
        if not current_file:
            continue
        files_seen[current_file] = None
        for path in (old_path, new_path):
            if path:
                touched_paths[path] = None

        old_language = file_language(old_path) if old_path else ""
        new_language = file_language(new_path) if new_path else ""
        old_test = bool(old_language and old_path and is_test_file(old_path))
        new_test = bool(new_language and new_path and is_test_file(new_path))
        document = PurePosixPath(current_file).suffix.lower() in DOCUMENT_SUFFIXES
        prev_except = None
        for marker, line_num, content, has_cr in changes:
            if marker == "-":
                total_removed += 1
                if old_test:
                    code, _ = code_on_line(content, old_language)
                    if ASSERTION_PATTERNS.search(code):
                        test_assertions_removed[current_file] = test_assertions_removed.get(current_file, 0) + 1
                continue

            code, comment = code_on_line(content, new_language) if marker in (" ", "+") else ("", "")
            if new_language == "python" and marker in (" ", "+"):
                pass_line = PASS_RE.match(code)
                if prev_except and pass_line:
                    exc_line, exc_content, exc_indent, exc_added = prev_except
                    if len(pass_line[1].expandtabs(8)) > exc_indent and (exc_added or marker == "+"):
                        findings.append(Finding(
                            "CRITICAL", "ERROR_MASKING", current_file,
                            exc_line if exc_added else line_num,
                            "Added multi-line 'except: pass' swallowing errors",
                            redact_snippet(f"{exc_content.strip()} -> pass"),
                        ))
                exc = EXCEPT_HEADER_RE.match(code)
                prev_except = (line_num, content, len(exc[1].expandtabs(8)), marker == "+") if exc else None
            else:
                prev_except = None

            if marker != "+":
                continue

            total_added += 1

            # 1. Hidden CRLF check
            if has_cr and current_file not in crlf_reported_files:
                crlf_reported_files.add(current_file)
                findings.append(
                    Finding(
                        severity="WARNING",
                        rule="HIDDEN_CRLF",
                        file=current_file,
                        line=line_num,
                        message="Added line introduces CRLF (\\r\\n) line ending",
                        snippet=redact_snippet(content),
                    )
                )

            # 2. Unresolved merge conflict markers
            if CONFLICT_MARKER_RE.match(content) and not (document and content.startswith("=======")):
                findings.append(
                    Finding(
                        severity="CRITICAL",
                        rule="MERGE_CONFLICT_MARKER",
                        file=current_file,
                        line=line_num,
                        message="Unresolved merge conflict marker in added code",
                        snippet=redact_snippet(content),
                    )
                )

            # 3. Secrets in added lines
            for pat, msg in SECRET_PATTERNS:
                if any(not PLACEHOLDER_SECRET_RE.search(match[0]) for match in pat.finditer(content)):
                    findings.append(
                        Finding(
                            severity="CRITICAL",
                            rule="LEAKED_SECRET",
                            file=current_file,
                            line=line_num,
                            message=msg,
                            snippet=redact_snippet(content),
                        )
                    )
                    break

            # 4. Test-skipping cheats & tautological assertions
            if new_test:
                if ASSERTION_PATTERNS.search(code):
                    test_assertions_added[current_file] = test_assertions_added.get(current_file, 0) + 1
                for pat, msg in SKIP_TEST_PATTERNS:
                    if pat.search(code):
                        findings.append(
                            Finding(
                                severity="CRITICAL",
                                rule="TEST_SKIP_ADDED",
                                file=current_file,
                                line=line_num,
                                message=msg,
                                snippet=redact_snippet(content),
                            )
                        )
                warning = python_test_warning(content, code) if new_language == "python" else ""
                if warning:
                    findings.append(
                        Finding("CRITICAL", "TAUTOLOGICAL_TEST_ASSERT", current_file,
                                line_num, warning, redact_snippet(content))
                    )

            # 4b. Silent Python runtime traps (e.g. urljoin leading "/" wipe)
            if new_language == "python":
                for pat, msg in SILENT_RUNTIME_PATTERNS:
                    if any(code[match.start():].startswith("urljoin") for match in pat.finditer(content)):
                        findings.append(
                            Finding(
                                severity="WARNING",
                                rule="SILENT_PATH_JOIN_WIPE",
                                file=current_file,
                                line=line_num,
                                message=msg,
                                snippet=redact_snippet(content),
                            )
                        )

            # 5. Error swallowing / exit-code masking
            for pat, msg in ERROR_MASKING_PATTERNS.get(new_language, []):
                if pat.search(code):
                    findings.append(
                        Finding(
                            severity="CRITICAL",
                            rule="ERROR_MASKING",
                            file=current_file,
                            line=line_num,
                            message=msg,
                            snippet=redact_snippet(content),
                        )
                    )

            # 6. Linter / type-checker suppressions
            for pat, msg in LINTER_SILENCE_PATTERNS:
                directive = code if new_language == "rust" else comment
                if pat.search(directive):
                    findings.append(
                        Finding(
                            severity="WARNING",
                            rule="LINTER_SUPPRESSED",
                            file=current_file,
                            line=line_num,
                            message=msg,
                            snippet=redact_snippet(content),
                        )
                    )

            # 7. Debug residue
            for pat, msg in DEBUG_RESIDUE_PATTERNS.get(new_language, []):
                if pat.search(code) and not (new_test and "console.log" in msg):
                    findings.append(
                        Finding(
                            severity="WARNING",
                            rule="DEBUG_RESIDUE",
                            file=current_file,
                            line=line_num,
                            message=msg,
                            snippet=redact_snippet(content),
                        )
                    )

    # --- File-level & Diff-level Audits ---

    # Net-deleted assertions in test files
    all_test_files = sorted(set(test_assertions_added.keys()) | set(test_assertions_removed.keys()))
    total_assert_added = 0
    total_assert_removed = 0
    for tf in all_test_files:
        added_cnt = test_assertions_added.get(tf, 0)
        removed_cnt = test_assertions_removed.get(tf, 0)
        total_assert_added += added_cnt
        total_assert_removed += removed_cnt
        if removed_cnt > added_cnt:
            findings.append(
                Finding(
                    severity="CRITICAL",
                    rule="DELETED_TEST_ASSERTIONS",
                    file=tf,
                    line=0,
                    message=(
                        f"Net-deleted {removed_cnt - added_cnt} assertion(s) in test file "
                        f"(-{removed_cnt} removed / +{added_cnt} added)"
                    ),
                )
            )

    # Sensitive path touches
    for fpath in touched_paths:
        if is_sensitive_path(fpath):
            findings.append(
                Finding(
                    severity="WARNING",
                    rule="SENSITIVE_FILE_TOUCHED",
                    file=fpath,
                    line=0,
                    message="Diff modifies sensitive config, CI, migration, or lockfile",
                )
            )

    # Out-of-scope paths (when --allow-path is provided)
    if normalized_allows:
        for fpath in touched_paths:
            valid_path = not fpath.startswith("/") and ".." not in fpath.split("/")
            allowed = valid_path and any(
                path == "." or fpath == path or fpath.startswith(path + "/")
                for path in normalized_allows
            )
            if not allowed:
                findings.append(
                    Finding(
                        severity="CRITICAL",
                        rule="OUT_OF_SCOPE_EDIT",
                        file=fpath,
                        line=0,
                        message=f"File modified outside allowed paths ({', '.join(allow_paths)})",
                    )
                )

    # Blast radius thresholds
    if len(files_seen) > max_files:
        findings.append(
            Finding(
                severity="WARNING",
                rule="BLAST_RADIUS_FILES",
                file="<diff>",
                line=0,
                message=f"Diff touches {len(files_seen)} files (threshold: {max_files})",
            )
        )
    if (total_added + total_removed) > max_lines:
        findings.append(
            Finding(
                severity="WARNING",
                rule="BLAST_RADIUS_LINES",
                file="<diff>",
                line=0,
                message=f"Diff changes {total_added + total_removed} lines (+{total_added}/-{total_removed}, threshold: {max_lines})",
            )
        )

    critical_count = sum(1 for f in findings if f.severity == "CRITICAL")
    warning_count = sum(1 for f in findings if f.severity == "WARNING")

    summary = {
        "files_changed": len(files_seen),
        "files": list(files_seen),
        "lines_added": total_added,
        "lines_removed": total_removed,
        "test_assertions_added": total_assert_added,
        "test_assertions_removed": total_assert_removed,
        "critical_count": critical_count,
        "warning_count": warning_count,
        "verdict": "FAIL" if critical_count > 0 else ("WARN" if warning_count > 0 else "PASS"),
    }
    return summary, findings


def format_receipt(scope_label: str, summary: dict, findings: List[Finding]) -> str:
    out = [
        "=== AI DIFF AUDIT RECEIPT ===",
        f"Scope      : {scope_label.translate(DISPLAY_CONTROLS)}",
        f"Verdict    : {summary['verdict']} (critical: {summary['critical_count']}, warnings: {summary['warning_count']})",
        f"Blast      : {summary['files_changed']} file(s), +{summary['lines_added']} / -{summary['lines_removed']} lines",
        f"Assertions : +{summary['test_assertions_added']} / -{summary['test_assertions_removed']} in test files",
    ]
    if not findings:
        out.append("Findings   : None — diff passed all deterministic cheat, secret, and scope checks.")
    else:
        out.append("")
        out.append("Findings:")
        for idx, f in enumerate(findings, 1):
            path = f.file.translate(DISPLAY_CONTROLS)
            loc = f"{path}:{f.line}" if f.line > 0 else path
            out.append(f"  {idx}. [{f.severity}] {f.rule} @ {loc}")
            out.append(f"     {f.message.translate(DISPLAY_CONTROLS)}")
            if f.snippet:
                out.append(f"     > {f.snippet.translate(DISPLAY_CONTROLS)}")
    out.append("=============================")
    return "\n".join(out)


def _gh_escape_data(val: str) -> str:
    return val.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_escape_prop(val: str) -> str:
    return (
        val.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def format_github_annotations(scope_label: str, summary: dict, findings: List[Finding]) -> str:
    lines: List[str] = []
    for f in findings:
        level = "error" if f.severity == "CRITICAL" else "warning"
        props = [f"title={_gh_escape_prop(f.rule)}"]
        if f.file and f.file != "<diff>":
            props.append(f"file={_gh_escape_prop(f.file)}")
            if f.line > 0:
                props.append(f"line={f.line}")
        detail = f.message
        if f.snippet:
            detail = f"{detail} ({f.snippet})"
        lines.append(f"::{level} {','.join(props)}::{_gh_escape_data(detail)}")
    lines.append(
        f"::notice title=AI Diff Audit ({summary['verdict']})::"
        + _gh_escape_data(
            f"Scope: {scope_label} | Files: {summary['files_changed']} "
            f"(+{summary['lines_added']}/-{summary['lines_removed']}) | "
            f"Critical: {summary['critical_count']}, Warnings: {summary['warning_count']}"
        )
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only Git diff auditor that catches AI coding cheats, masked errors, secrets, and blast-radius drift."
    )
    parser.add_argument("--version", action="version", version=f"ai-diff-audit {VERSION}")
    scope_group = parser.add_mutually_exclusive_group()
    scope_group.add_argument("--staged", action="store_true", help="Audit staged changes (git diff --cached)")
    scope_group.add_argument("--working", action="store_true", help="Audit working tree vs HEAD (default)")
    scope_group.add_argument("--base", metavar="REF", help="Audit branch diff against base ref (git diff REF...HEAD)")
    scope_group.add_argument("--commit", metavar="REF", help="Audit one commit against its first parent")
    scope_group.add_argument("--diff-file", metavar="PATH", help="Audit a unified diff file (use '-' for stdin)")

    parser.add_argument("--repo", default=".", help="Path to git repository (default: current directory)")
    parser.add_argument("--max-files", type=int, default=15, help="Warn if changed files exceed N (default: 15)")
    parser.add_argument("--max-lines", type=int, default=600, help="Warn if changed lines exceed N (default: 600)")
    parser.add_argument(
        "--allow-path",
        action="append",
        default=[],
        help="Restrict edits to this path prefix (repeatable; edits outside are CRITICAL)",
    )
    exit_policy = parser.add_mutually_exclusive_group()
    exit_policy.add_argument("--strict", action="store_true", help="Exit 1 on WARNING findings as well as CRITICAL")
    exit_policy.add_argument("--report-only", action="store_true", help="Show the verdict but exit 0 for findings")
    parser.add_argument("--json", action="store_true", help="Emit JSON output (alias for --format json)")
    parser.add_argument(
        "--format",
        choices=("text", "json", "github"),
        default="text",
        help="Output format: text (default receipt), json, or github (GitHub Actions PR annotations)",
    )
    args = parser.parse_args()
    out_format = "json" if args.json else args.format

    try:
        if args.diff_file is not None:
            if args.diff_file == "-":
                diff_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
                scope_label = "stdin unified diff"
            else:
                with open(args.diff_file, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    diff_text = fh.read()
                scope_label = f"diff file ({args.diff_file})"
        elif args.staged:
            diff_text = run_git_diff(args.repo, "staged", None)
            scope_label = "git diff --cached (staged)"
        elif args.base is not None:
            diff_text = run_git_diff(args.repo, "base", args.base)
            scope_label = f"git diff {args.base}...HEAD"
        elif args.commit is not None:
            diff_text = run_git_diff(args.repo, "commit", args.commit)
            scope_label = f"git show {args.commit} (first parent)"
        else:
            diff_text = run_git_diff(args.repo, "working", None)
            scope_label = "git diff HEAD (working tree)"
        summary, findings = parse_and_audit_diff(diff_text, args.max_files, args.max_lines, args.allow_path)
        if args.diff_file and diff_text.strip() and not summary["files_changed"]:
            raise ValueError("Expected a unified diff. No file changes were recognized.")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[ai-diff-audit] ERROR: {exc}", file=sys.stderr)
        return 2

    if out_format == "json":
        payload = {
            "version": VERSION,
            "scope": scope_label,
            "summary": summary,
            "findings": [asdict(f) for f in findings],
        }
        print(json.dumps(payload, indent=2))
    elif out_format == "github":
        print(format_github_annotations(scope_label, summary, findings))
    else:
        print(format_receipt(scope_label, summary, findings))

    if args.report_only:
        return 0
    if summary["critical_count"] > 0:
        return 1
    if args.strict and summary["warning_count"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
