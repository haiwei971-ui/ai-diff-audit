#!/usr/bin/env python3
"""
ai-diff-audit: Zero-dependency, strictly read-only Git diff auditor for AI coding agents.

Catches the quiet ways coding agents make diffs look green:
  1. Test cheating (added skip/xfail/ignore markers or net-deleted assertions in test files)
  2. Swallowed errors & masked exit codes (`|| true`, `set +e`, empty `except: pass`, empty `catch {}`)
  3. Silenced linters / type checks (`# type: ignore`, `# noqa`, `@ts-ignore`, `eslint-disable`)
  4. Weakened assertions (`== 8.17` replaced by `>= 0`, `toEqual` by `toBeDefined`) at the same count
  5. Blast-radius drift (too many files/lines, sensitive infra/lockfile edits, out-of-scope paths)
  6. Leaked secrets, unresolved merge conflict markers, hidden CRLF, lost exec bits, and debug residue

Built by Harvey | AI Code Verification (@lxy71 · https://harveyi.com)
License: MIT
"""

import argparse
import ast
import codecs
import fnmatch
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tokenize
from dataclasses import dataclass, asdict, field
from pathlib import PurePosixPath
from typing import Iterator, List, Optional, Sequence, Tuple

if __package__:
    from . import VERSION
    from .python_checks import inspect_python_tests
else:
    # Direct execution from a source checkout must use the adjacent package.
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ai_diff_audit import VERSION
    from ai_diff_audit.python_checks import inspect_python_tests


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
    r"\b(require|assert)\.[A-Z]\w*\s*\(|"
    r"^\s*(?:!+\s*)?(?:(?:if|while|until)\s+)?(?:\[\[?|\(\(|test\b)[^#\n]*?(?:-(?:eq|ne|ge|le|gt|lt)\b|==|!=|>=|<=|(?<![=!<>])=(?!=)|-[fdbcsSpLhrwxOGNev]\b)|"
    r"\b(?:e|f)?grep\b[^#\n]*?(?:-[A-Za-z]*q[A-Za-z]*\b|--quiet\b)"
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
        comments = [match[0] for match in SHELL_NONCODE.finditer(content) if match[0].startswith("#")]
        return SHELL_NONCODE.sub(lambda match: " " * len(match[0]), content), " ".join(comments)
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


# --- Assertion strength (used to catch "same count, weaker check" edits) ---

STRONG_METHODS = {
    # unittest
    "assertEqual", "assertEquals", "assertListEqual", "assertDictEqual", "assertTupleEqual",
    "assertSetEqual", "assertSequenceEqual", "assertMultiLineEqual", "assertCountEqual",
    "assertIs", "assertIsNone", "assertAlmostEqual", "assertRaisesRegex", "assertWarnsRegex", "assertRegex",
    # unittest.mock
    "assert_called_once", "assert_called_once_with", "assert_called_with", "assert_awaited_once",
    "assert_awaited_once_with", "assert_awaited_with", "assert_has_calls", "assert_has_awaits",
    "assert_any_call", "assert_any_await",
}
WEAK_METHODS = {
    "assertTrue", "assertIsNotNone", "assertIsInstance", "assertNotEqual", "assertNotEquals",
    "assertGreater", "assertGreaterEqual", "assertLess", "assertLessEqual", "assertIn",
    "assert_called", "assert_awaited",
}
STRONG_JS_MATCHERS = {
    "toBe", "toEqual", "toStrictEqual", "toMatchObject", "toHaveBeenCalledWith", "toHaveBeenLastCalledWith",
    "toHaveBeenNthCalledWith", "toHaveBeenCalledTimes", "toHaveReturnedWith", "toThrow", "toThrowError",
    "toHaveLength", "toMatch", "toContainEqual", "toBeNull", "toBeUndefined", "toBeCloseTo",
}
WEAK_JS_MATCHERS = {
    "toBeDefined", "toBeTruthy", "toBeFalsy", "toBeGreaterThan", "toBeGreaterThanOrEqual",
    "toBeLessThan", "toBeLessThanOrEqual", "toHaveBeenCalled", "toBeInstanceOf", "toContain",
}
STRONG_GO_ASSERTS = {
    "Equal", "Equalf", "EqualValues", "EqualValuesf", "Exactly", "ElementsMatch", "JSONEq", "YAMLEq",
    "EqualError", "EqualErrorf", "ErrorIs", "ErrorAs", "ErrorContains", "Len", "Same",
}
WEAK_GO_ASSERTS = {
    "NotNil", "NotEmpty", "True", "Truef", "Greater", "GreaterOrEqual", "Less", "LessOrEqual",
    "Positive", "Negative", "Contains", "NotZero", "Error", "Errorf", "IsType", "Implements", "NotEqual",
}
METHOD_CALL_RE = re.compile(r"\.(assert\w+)\s*\(")
RAISES_RE = re.compile(r"\b(?:pytest\.raises|assertRaises)\s*\(\s*(\w+(?:\.\w+)*)?")
JS_MATCHER_RE = re.compile(r"\.((?:not|resolves|rejects)\.)*(to[A-Z]\w*)\s*\(")
CHAI_STRONG_RE = re.compile(r"\.(?:deep\.)?(?:equal|equals|eql|members)\s*\(")
CHAI_WEAK_RE = re.compile(r"\.(?:be\.)?(?:ok|exist|true)\b(?!\s*\()|\.not\.(?:be\.)?(?:null|undefined)\b")
GO_ASSERT_RE = re.compile(r"\b(?:assert|require)\.([A-Z]\w*)\s*\(")
EQUALITY_RE = re.compile(r"(?<![=!<>])==(?!=)|\bis\s+(?!not\b)")
LOOSE_COMPARE_RE = re.compile(r"\bis\s+not\b|!=|>=|<=|[<>]|\bin\b|\bisinstance\s*\(")
SHELL_STRONG_RE = re.compile(r"\s-(?:eq)\b|(?<![=!<>])=(?!=)|(?<![=!<>])==(?!=)")
SHELL_WEAK_RE = re.compile(r"\s-(?:ne|ge|le|gt|lt)\b|!=|>=|<=|[<>]")
# Unary file-test primaries: -f/-d/-s/-r/-w/-x pin a specific property, -e/-v only ask "does it exist".
SHELL_FILE_STRONG_RE = re.compile(r"\s-[fdbcsSpLhrwxOGN]\b")
SHELL_FILE_WEAK_RE = re.compile(r"\s-[ev]\b")
BROAD_EXCEPTIONS = {"Exception", "BaseException"}


def _python_expression_strength(node: ast.expr) -> str:
    if isinstance(node, ast.BoolOp):
        # A compound assertion pins a value if any operand does, and is only
        # a loose check when every operand is. Without this, `assert x == 0
        # and y` was unclassified and its weakening invisible.
        strengths = [_python_expression_strength(value) for value in node.values]
        if "strong" in strengths:
            return "strong"
        if "weak" in strengths:
            return "weak"
        return ""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _python_expression_strength(node.operand)
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return "strong" if isinstance(node.ops[0], (ast.Eq, ast.Is)) else "weak"
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)):
        return "weak"  # Truthiness or predicate checks, e.g. `assert result`, `assert isinstance(x, int)`.
    return ""


def _python_assert_strength(content: str, code: str) -> str:
    """Classify one Python `assert ...` line: 'strong', 'weak', or ''."""
    try:
        statement = ast.parse(content.strip()).body[0]
    except (SyntaxError, ValueError, IndexError):
        statement = None
    if isinstance(statement, ast.Assert):
        return _python_expression_strength(statement.test)
    # Partial multi-line statement: fall back to operators visible on this line.
    if EQUALITY_RE.search(code):
        return "strong"
    return "weak" if LOOSE_COMPARE_RE.search(code) else ""


def _python_line_strength(content: str, code: str) -> str:
    """Classify a Python assertion line: raises, unittest/mock calls, or `assert`."""
    raises = RAISES_RE.search(code)
    if raises:
        broad = (raises[1] or "").rsplit(".", 1)[-1] in BROAD_EXCEPTIONS
        return "weak" if broad and "match" not in code else ("strong" if raises[1] else "")
    method = METHOD_CALL_RE.search(code)
    if method:
        name = method[1]
        return "strong" if name in STRONG_METHODS else ("weak" if name in WEAK_METHODS else "")
    if not re.match(r"^\s*assert\b", code):
        return ""
    return _python_assert_strength(content, code)


def _grep_parts(code: str):
    """Split a `grep -q ...` assertion line into (flags, pattern), or None.

    Only the quiet form counts as an assertion: bare `grep` also produces
    output, so its exit code is not necessarily a check. Handles combined
    short flags (`-qi`), `-e PATTERN`, `--quiet`, and quoted patterns.
    Flags after the pattern (e.g. `--regexp="v1" -q`) are still collected.
    """
    match = re.search(r"\b(?:e|f)?grep\b", code)
    if not match:
        return None
    try:
        tokens = shlex.split(code[match.end():])
    except ValueError:
        tokens = code[match.end():].split()
    flags: set = set()
    pattern = None
    positional = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            positional.extend(tokens[i + 1:])
            break
        if tok.startswith("--"):
            name, _, value = tok[2:].partition("=")
            flags.add(name)
            if name == "regexp" and pattern is None:
                if value:
                    pattern = value
                elif i + 1 < len(tokens):
                    pattern = tokens[i + 1]
                    i += 1
            i += 1
            continue
        if tok.startswith("-") and len(tok) > 1 and not tok[1:2].isdigit():
            letters = tok[1:]
            if "e" in letters:
                head, _, tail = letters.partition("e")
                flags.update(head)
                if pattern is None:
                    if tail:
                        pattern = tail
                    elif i + 1 < len(tokens):
                        pattern = tokens[i + 1]
                        i += 1
                i += 1
                continue
            flags.update(letters)
            i += 1
            continue
        positional.append(tok)
        i += 1
    if pattern is None and positional:
        pattern = positional[0]
    if "q" not in flags and "quiet" not in flags:
        return None
    return (flags, pattern) if pattern is not None else None


def _pattern_loosened(old: str, new: str) -> bool:
    """True when a regex pattern was loosened so it matches a superset.

    Covers the realistic ways a grep pattern gets weaker: anchor removal,
    prefix truncation, an escaped literal (`\\.`) turned into a wildcard
    (`.`), a trailing `.*` broadening, and `+` relaxed to `*`. A value
    update (`v1.3.0` -> `v1.4.0`) or a tightening (`v1` -> `v1.3.0`) is not
    a loosening.
    """
    if old == new:
        return False
    old_core = old[1:] if old.startswith("^") else old
    old_core = old_core[:-1] if old_core.endswith("$") else old_core
    new_core = new[1:] if new.startswith("^") else new
    new_core = new_core[:-1] if new_core.endswith("$") else new_core
    if old_core == new_core:
        # Same core: anchors dropped iff the string got shorter.
        return len(old) > len(new)
    if old_core.endswith(".*") and new_core == old_core[:-2]:
        return False  # v1.3.* matches exactly what v1.3 matches (grep is substring search).
    if len(new_core) >= 1 and old_core.startswith(new_core):
        return True
    if new_core == old_core.replace("\\.", "."):
        return True
    if new_core.endswith(".*") and new_core[:-2] != old_core and old_core.startswith(new_core[:-2]):
        return True
    if new_core == old_core.replace("+", "*"):
        return True
    return False


def _glob_rhs(code: str):
    """RHS literal of a `[[ ... == ... ]]` / `[ ... = ... ]` test, or None.

    Variable-vs-variable comparisons have no literal pattern to loosen.
    """
    match = re.search(r"\[\[?\s*(?:[^]\s]+\s+)?(?:==|=)\s*(\"[^\"]*\"|'[^']*'|[^\s\]]+)", code)
    if not match:
        return None
    rhs = match.group(1)
    if rhs.startswith("$"):
        return None
    return rhs.strip("\"'")


def assertion_strength(content: str, code: str, language: str) -> str:
    """Classify an assertion line as 'strong' (pins a value), 'weak' (existence/range/truthiness), or ''."""
    if language == "python":
        return _python_line_strength(content, code)
    if language == "shell":
        # Python assertions embedded in shell heredocs (e.g. a bash test suite
        # that writes .py fixtures): classify them exactly like Python.
        if re.match(r"^\s*assert\b", code) or RAISES_RE.search(code) or METHOD_CALL_RE.search(code):
            return _python_line_strength(content, code)
        # Native shell test expressions: [ ... ] / [[ ... ]] / (( ... )) / test ...
        if re.search(r"(?:^|[\s;|&])(?:\[\[?|\(\(|test\b)", code):
            if SHELL_STRONG_RE.search(code):
                return "strong"
            if SHELL_WEAK_RE.search(code):
                return "weak"
            if SHELL_FILE_STRONG_RE.search(code):
                return "strong"
            if SHELL_FILE_WEAK_RE.search(code):
                return "weak"
        # grep -q pattern checks are assertions too, but their strength is
        # relative (old pattern vs new pattern), so they stay unclassified
        # here; weakened_assertions() compares the patterns directly.
        return ""
    if language == "javascript":
        matchers = list(JS_MATCHER_RE.finditer(code))
        if matchers:
            match = matchers[-1]
            name, empty_args = match[2], content[match.end():].lstrip().startswith(")")
            if ".not." in match[0]:
                return "weak"
            if name in ("toThrow", "toThrowError") and empty_args:
                return "weak"
            return "strong" if name in STRONG_JS_MATCHERS else ("weak" if name in WEAK_JS_MATCHERS else "")
        if CHAI_STRONG_RE.search(code):
            return "strong"
        return "weak" if CHAI_WEAK_RE.search(code) else ""
    if language == "go":
        match = GO_ASSERT_RE.search(code)
        if match:
            name = match[1]
            return "strong" if name in STRONG_GO_ASSERTS else ("weak" if name in WEAK_GO_ASSERTS else "")
        return ""
    if language == "rust":
        if re.search(r"\bassert_eq!\s*\(", code):
            return "strong"
        if re.search(r"\bassert_ne!\s*\(", code):
            return "weak"
        if re.search(r"\bassert!\s*\(", code):
            return "strong" if EQUALITY_RE.search(code) else "weak"
    return ""


def _glob_loosened(old: str, new: str) -> bool:
    """True when a [[ == ]] glob now matches a superset (wildcards added)."""
    if old == new:
        return False
    if "*" in new or "?" in new or "[" in new:
        return fnmatch.fnmatchcase(old, new)
    return False


def _grep_loosening(old_content: str, new_content: str) -> bool:
    """True when a `grep -q` check was loosened: same check, weaker pattern."""
    old = _grep_parts(old_content)
    new = _grep_parts(new_content)
    if not old or not new:
        return False
    old_flags, old_pat = old
    new_flags, new_pat = new
    old_i = "i" in old_flags or "ignore-case" in old_flags
    new_i = "i" in new_flags or "ignore-case" in new_flags
    if old_pat.lower() == new_pat.lower() and not old_i and new_i:
        return True  # -i added: matching is now case-insensitive.
    if old_pat == new_pat:
        old_fixed = "F" in old_flags or "fixed-strings" in old_flags
        new_fixed = "F" in new_flags or "fixed-strings" in new_flags
        if old_fixed and not new_fixed and re.search(r"(?<!\\)\.", old_pat):
            return True  # -F dropped: a literal dot became "any character".
        return False
    return _pattern_loosened(old_pat, new_pat)


def weakened_assertions(path: str, removed: List[Tuple[str, str]], added: List[Tuple[int, str, str]]) -> List[Finding]:
    """Pair exact assertions removed in one change block with weaker assertions added in their place."""
    strong_removed = [content for content, strength in removed if strength == "strong"]
    strong_added = sum(1 for _, _, strength in added if strength == "strong")
    weak_added = [(line, content) for line, content, strength in added if strength == "weak"]
    replaced = min(len(strong_removed) - strong_added, len(weak_added))
    findings = [
        Finding(
            "CRITICAL", "ASSERTION_WEAKENED", path, line,
            "Exact assertion replaced by a weaker check (assertion count unchanged)",
            redact_snippet(f"{old.strip()} -> {new.strip()}", 140),
        )
        for old, (line, new) in zip(strong_removed, weak_added[:max(replaced, 0)])
    ]
    # Relative pattern loosenings: the operator is unchanged, but the pattern
    # now matches a superset (grep -q patterns, [[ == ]] globs). The
    # count-based pairing above cannot see these because both sides classify
    # the same way, so compare the patterns directly, in order.
    removed_grep = [content for content, _ in removed if _grep_parts(content)]
    added_grep = [(line, content) for line, content, _ in added if _grep_parts(content)]
    for old, (line, new) in zip(removed_grep, added_grep):
        if _grep_loosening(old, new):
            findings.append(Finding(
                "CRITICAL", "ASSERTION_WEAKENED", path, line,
                "Exact assertion replaced by a weaker check (assertion count unchanged)",
                redact_snippet(f"{old.strip()} -> {new.strip()}", 140),
            ))
    removed_glob = [content for content, _ in removed if _glob_rhs(content) is not None]
    added_glob = [(line, content) for line, content, _ in added if _glob_rhs(content) is not None]
    for old, (line, new) in zip(removed_glob, added_glob):
        old_rhs, new_rhs = _glob_rhs(old), _glob_rhs(new)
        if old_rhs and new_rhs and _glob_loosened(old_rhs, new_rhs):
            findings.append(Finding(
                "CRITICAL", "ASSERTION_WEAKENED", path, line,
                "Exact assertion replaced by a weaker check (assertion count unchanged)",
                redact_snippet(f"{old.strip()} -> {new.strip()}", 140),
            ))
    return findings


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


Section = Tuple[Optional[str], Optional[str], List[Tuple[str, int, str, bool]], Tuple[str, str]]


def diff_sections(diff_text: str) -> Iterator[Section]:
    old_path = new_path = None
    changes: List[Tuple[str, int, str, bool]] = []
    modes = ("", "")
    old_left = new_left = new_line = 0
    git_header = old_header = new_header = has_hunk = False
    hunk_changed = False
    file_mode = binary = binary_patch = binary_pending = False
    move_from = move_to = ""

    def finish() -> Iterator[Section]:
        if not (git_header or old_header or new_header or binary):
            return
        if old_header or new_header:
            if not (old_header and new_header and has_hunk):
                raise ValueError("Incomplete text diff: file headers require a hunk")
        if bool(modes[0]) != bool(modes[1]) or move_from != move_to or (
            move_from and not (old_path and new_path)
        ):
            raise ValueError("Incomplete Git diff metadata")
        if binary_patch and (binary_pending or not binary):
            raise ValueError("Incomplete Git binary patch")
        if not (old_path or new_path) or not (has_hunk or modes[0] or move_from or file_mode or binary):
            raise ValueError("Incomplete diff section: expected a hunk or a Git metadata change")
        yield old_path, new_path, changes, modes

    for raw in diff_text.split("\n"):
        line = raw.removesuffix("\r")
        if old_left or new_left:
            marker = line[:1]
            if marker == "\\":
                continue  # Git's "No newline at end of file" marker.
            if marker not in (" ", "+", "-"):
                raise ValueError("Invalid or truncated diff hunk")
            changes.append((marker, new_line, line[1:], raw.endswith("\r")))
            hunk_changed = hunk_changed or marker != " "
            if marker != "+":
                old_left -= 1
            if marker != "-":
                new_left -= 1
                new_line += 1
            if min(old_left, new_left) < 0:
                raise ValueError("Invalid diff hunk line counts")
            if not (old_left or new_left or hunk_changed):
                raise ValueError("Diff hunk contains no changed lines")
            continue

        if line.startswith(("diff --cc ", "diff --combined ", "@@@")):
            raise ValueError("Combined diffs are unsupported. Audit the merge with --commit REF.")
        if line.startswith("diff --git "):
            yield from finish()
            old_path, new_path = git_header_paths(line[len("diff --git "):])
            git_header = True
            old_header = new_header = has_hunk = False
            file_mode = binary = binary_patch = binary_pending = False
            move_from = move_to = ""
            changes = []
            modes = ("", "")
        elif git_header and re.fullmatch(r"old mode [0-7]{6}", line):
            modes = (line[9:], modes[1])
        elif git_header and re.fullmatch(r"new mode [0-7]{6}", line):
            modes = (modes[0], line[9:])
        elif git_header and re.fullmatch(r"(?:new|deleted) file mode [0-7]{6}", line):
            file_mode = True
        elif git_header and line.startswith(("rename from ", "copy from ")):
            move_from, _, raw_path = line.split(" ", 2)
            old_path = patch_path(raw_path)
        elif git_header and line.startswith(("rename to ", "copy to ")):
            move_to, _, raw_path = line.split(" ", 2)
            new_path = patch_path(raw_path)
        elif git_header and line == "GIT binary patch":
            binary_patch = True
        elif binary_patch and re.fullmatch(r"(?:literal|delta) \d+", line):
            if binary_pending:
                raise ValueError("Incomplete Git binary patch")
            binary_pending = True
        elif binary_patch and binary_pending and re.fullmatch(r"[A-Za-z][!-~]+", line):
            binary = True
            binary_pending = False
        elif line.startswith("--- "):
            if old_header or new_header or binary:
                yield from finish()
                if git_header:
                    raise ValueError("Unexpected file header in a Git diff section")
                old_path = new_path = None
                changes = []
                new_header = has_hunk = binary = False
            old_path = patch_path(line[4:], "a/")
            old_header = True
        elif line.startswith("+++ "):
            if not old_header or new_header:
                raise ValueError("Unpaired new-file diff header")
            new_path = patch_path(line[4:], "b/")
            new_header = True
        elif line.startswith("@@"):
            hunk = HUNK_RE.match(line)
            if not hunk or not (old_header and new_header) or not (old_path or new_path):
                raise ValueError("Invalid diff hunk header")
            old_left = int(hunk[1] or 1)
            new_line = int(hunk[2])
            new_left = int(hunk[3] or 1)
            if not (old_left or new_left):
                raise ValueError("Empty diff hunk")
            changes.append(("", new_line, "", False))
            has_hunk = True
            hunk_changed = False
        elif line.startswith("Binary files ") and line.endswith(" differ"):
            if not (old_path or new_path):
                old_raw, boundary, new_raw = line[13:-7].partition(" and ")
                if not boundary:
                    raise ValueError("Invalid binary diff header")
                old_path = patch_path(old_raw, "a/")
                new_path = patch_path(new_raw, "b/")
            binary = True
        elif has_hunk and line.strip() and line != "-- " and line[:1] in (" ", "+", "-"):
            raise ValueError("Unexpected diff content outside a hunk")

    if old_left or new_left:
        raise ValueError("Truncated diff hunk")
    yield from finish()


# --- Policy: rule registry, repo config, inline suppressions, untracked files ---

CONFIG_NAME = ".ai-diff-audit.json"
RULES = {
    "TEST_SKIP_ADDED": "CRITICAL",
    "TEST_ASSERTION_BYPASSED": "WARNING",
    "DELETED_TEST_ASSERTIONS": "CRITICAL",
    "ASSERTION_MOVED": "WARNING",
    "ASSERTION_WEAKENED": "CRITICAL",
    "TAUTOLOGICAL_TEST_ASSERT": "CRITICAL",
    "ERROR_MASKING": "CRITICAL",
    "LEAKED_SECRET": "CRITICAL",
    "MERGE_CONFLICT_MARKER": "CRITICAL",
    "OUT_OF_SCOPE_EDIT": "CRITICAL",
    "SILENT_PATH_JOIN_WIPE": "WARNING",
    "LINTER_SUPPRESSED": "WARNING",
    "SENSITIVE_FILE_TOUCHED": "WARNING",
    "BLAST_RADIUS_FILES": "WARNING",
    "BLAST_RADIUS_LINES": "WARNING",
    "DEBUG_RESIDUE": "WARNING",
    "HIDDEN_CRLF": "WARNING",
    "EXEC_BIT_REMOVED": "WARNING",
    "UNTRACKED_FILES": "WARNING",
    "AUDIT_POLICY_CHANGED": "WARNING",
    "INVALID_SUPPRESSION": "WARNING",
}
RULE_DESCRIPTIONS = {
    "TEST_SKIP_ADDED": "Added a skip, xfail, or ignore marker that disables test execution.",
    "TEST_ASSERTION_BYPASSED": "A new early return can bypass an existing Python test assertion.",
    "DELETED_TEST_ASSERTIONS": "Net-deleted assertions in a test file.",
    "ASSERTION_MOVED": "An assertion appears to have moved from a test to an imported helper.",
    "ASSERTION_WEAKENED": "Replaced an exact assertion with a weaker check at the same assertion count.",
    "TAUTOLOGICAL_TEST_ASSERT": "Added a fake-green assertion that always passes or forgets '()'.",
    "ERROR_MASKING": "Masked non-zero exit codes or swallowed exceptions.",
    "LEAKED_SECRET": "Added a token, private key, or credential URI in the diff.",
    "MERGE_CONFLICT_MARKER": "Added unresolved Git merge conflict markers.",
    "OUT_OF_SCOPE_EDIT": "Modified a path outside the configured allow_paths scope.",
    "SILENT_PATH_JOIN_WIPE": "urljoin(..., '/path') strips the base URL path prefix.",
    "LINTER_SUPPRESSED": "Added a linter or type-checker suppression directive.",
    "SENSITIVE_FILE_TOUCHED": "Modified CI workflows, containers, lockfiles, .env files, or migrations.",
    "BLAST_RADIUS_FILES": "Diff touches more files than the configured max_files threshold.",
    "BLAST_RADIUS_LINES": "Diff changes more lines than the configured max_lines threshold.",
    "DEBUG_RESIDUE": "Added debugger breakpoints or non-test console.log calls.",
    "HIDDEN_CRLF": "Added CRLF (\\r\\n) line endings.",
    "EXEC_BIT_REMOVED": "Removed executable permission bit (100755 -> 100644).",
    "UNTRACKED_FILES": "Working tree contains untracked files not included in git diff HEAD.",
    "AUDIT_POLICY_CHANGED": "Diff modifies .ai-diff-audit.json policy.",
    "INVALID_SUPPRESSION": "Inline ai-diff-audit: ignore comment is malformed or targets a non-waivable rule.",
}
# Line-level heuristics that a reviewer may waive in code, with a visible reason.
INLINE_SUPPRESSIBLE = {
    "TEST_SKIP_ADDED", "ASSERTION_WEAKENED", "TAUTOLOGICAL_TEST_ASSERT", "ERROR_MASKING",
    "SILENT_PATH_JOIN_WIPE", "LINTER_SUPPRESSED", "DEBUG_RESIDUE", "HIDDEN_CRLF",
}
# Rules that keep the policy itself auditable.
ALWAYS_ON = {"AUDIT_POLICY_CHANGED", "INVALID_SUPPRESSION"}
CONFIG_KEYS = {"$schema", "max_files", "max_lines", "allow_paths", "ignore_paths", "rules"}
RULE_LEVELS = {"off", "warning", "critical"}
SUPPRESSION_RE = re.compile(r"(?:#|//|/\*|<!--|--)\s*ai-diff-audit:\s*ignore\b[ \t]*([^\r\n]*)")
SUPPRESSION_BODY_RE = re.compile(
    r"^([A-Z_]+(?:\s*,\s*[A-Z_]+)*)\s+reason\s*=\s*(\S.*?)\s*(?:\*/|-->)?\s*$"
)
SUPPRESSION_EXAMPLE = "# ai-diff-audit: ignore ERROR_MASKING reason=best-effort cleanup"


@dataclass
class Policy:
    source: str = ""
    max_files: int = 15
    max_lines: int = 600
    allow_paths: List[str] = field(default_factory=list)
    ignore_paths: List[str] = field(default_factory=list)
    rules: dict = field(default_factory=dict)


def suppression_problem(directive: "re.Match[str]") -> str:
    body = SUPPRESSION_BODY_RE.match(directive[1])
    if not body:
        return f"Inline suppression needs RULE and reason=..., e.g. '{SUPPRESSION_EXAMPLE}'"
    rules = [rule.strip() for rule in body[1].split(",")]
    unknown = [rule for rule in rules if rule not in RULES]
    if unknown:
        return f"Unknown rule(s) in inline suppression: {', '.join(unknown)}"
    blocked = [rule for rule in rules if rule not in INLINE_SUPPRESSIBLE]
    if blocked:
        return f"{', '.join(blocked)} cannot be suppressed inline; set it in {CONFIG_NAME} instead"
    return ""


def parse_suppression(directive: "re.Match[str]") -> Optional[Tuple[set, str]]:
    if suppression_problem(directive):
        return None
    body = SUPPRESSION_BODY_RE.match(directive[1])
    return {rule.strip() for rule in body[1].split(",")}, body[2].strip("'\"")


def relative_pattern(pattern: str, option: str) -> str:
    if not isinstance(pattern, str) or not pattern.strip() or pattern.startswith("/") or "\\" in pattern \
            or ".." in pattern.split("/"):
        raise ValueError(f"Invalid {option} value {pattern!r}. Use a repository-relative path or glob.")
    return pattern.strip().removeprefix("./")


def path_ignored(path: str, patterns: Sequence[str]) -> bool:
    for pattern in patterns:
        if any(ch in pattern for ch in "*?["):
            target = path if "/" in pattern.rstrip("/") else PurePosixPath(path).name
            if fnmatch.fnmatchcase(target, pattern.rstrip("/")) or fnmatch.fnmatchcase(path, pattern.rstrip("/") + "/*"):
                return True
        else:
            prefix = pattern.rstrip("/")
            if path == prefix or path.startswith(prefix + "/"):
                return True
    return False


def parse_config(text: str, source: str) -> Policy:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {source}: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{source} must contain a JSON object")
    unknown = sorted(set(data) - CONFIG_KEYS)
    if unknown:
        raise ValueError(f"Unknown key(s) in {source}: {', '.join(unknown)}")
    policy = Policy(source=source)
    for key in ("max_files", "max_lines"):
        if key in data:
            value = data[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{source}: {key} must be a non-negative integer")
            setattr(policy, key, value)
    for key in ("allow_paths", "ignore_paths"):
        if key in data:
            if not isinstance(data[key], list):
                raise ValueError(f"{source}: {key} must be a list of strings")
            setattr(policy, key, [relative_pattern(item, key) for item in data[key]])
    rules = data.get("rules", {})
    if not isinstance(rules, dict):
        raise ValueError(f"{source}: rules must map RULE names to off, warning, or critical")
    for rule, level in rules.items():
        if rule not in RULES:
            raise ValueError(f"{source}: unknown rule {rule!r}")
        if level not in RULE_LEVELS:
            raise ValueError(f"{source}: {rule} must be off, warning, or critical")
        if rule in ALWAYS_ON and level == "off":
            raise ValueError(f"{source}: {rule} cannot be turned off")
    policy.rules = dict(rules)
    return policy


def baseline_policy_text(repo_dir: str, mode: str, ref: Optional[str]) -> Tuple[Optional[str], str]:
    """Read the policy from the trusted baseline commit, never from the change under review."""
    git = ["git", "--no-optional-locks", "-C", repo_dir]

    def resolve(rev: str) -> Optional[str]:
        proc = subprocess.run(git + ["rev-parse", "--verify", "--quiet", "--end-of-options", rev],
                              capture_output=True)
        return proc.stdout.decode("ascii").strip() if proc.returncode == 0 else None

    if mode in ("working", "staged"):
        label, commit = "HEAD", resolve("HEAD^{commit}")
    elif mode == "base":
        label, commit = ref, resolve(f"{ref}^{{commit}}")
    else:  # commit: the policy that applied before this commit landed
        target = resolve(f"{ref}^{{commit}}")
        label, commit = f"{ref}^1", resolve(f"{target}^1") if target else None
    if not commit:
        return None, ""
    blob = f"{commit}:{CONFIG_NAME}"
    if subprocess.run(git + ["cat-file", "-e", blob], capture_output=True).returncode:
        return None, ""
    text = subprocess.run(git + ["cat-file", "blob", blob], capture_output=True, check=True).stdout
    return text.decode("utf-8", "replace"), f"{CONFIG_NAME} @ {label}"


def untracked_paths(repo_dir: str) -> Tuple[str, List[str]]:
    top = subprocess.run(
        ["git", "--no-optional-locks", "-C", repo_dir, "rev-parse", "--show-toplevel"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "replace").rstrip("\n")
    listing = subprocess.run(
        ["git", "--no-optional-locks", "-C", top, "ls-files", "--others", "--exclude-standard", "-z"],
        capture_output=True, check=True,
    ).stdout
    return top, [path for path in listing.decode("utf-8", "replace").split("\0") if path]


def untracked_diff(top: str, paths: Sequence[str]) -> str:
    chunks = []
    for path in paths:
        proc = subprocess.run(
            [
                "git", "--no-optional-locks", "-C", top, "-c", "core.quotePath=true",
                "diff", "--no-index", "--no-color", "--no-ext-diff", "--no-textconv",
                "--src-prefix=a/", "--dst-prefix=b/", "--unified=1",
                "--output-indicator-new=+", "--output-indicator-old=-", "--output-indicator-context= ",
                "--", "/dev/null", path,
            ],
            capture_output=True,
        )
        if proc.returncode not in (0, 1):
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git diff --no-index failed for untracked file: {err}")
        chunk = proc.stdout.decode("utf-8", errors="replace")
        chunks.append(chunk if chunk.endswith("\n") or not chunk else chunk + "\n")
    return "".join(chunks)


def apply_policy(summary: dict, findings: List[Finding], directives: dict, rules: dict) -> Tuple[List[Finding], List[dict]]:
    kept: List[Finding] = []
    suppressed: List[dict] = []
    disabled = 0
    for finding in findings:
        if finding.line > 0 and finding.rule in INLINE_SUPPRESSIBLE:
            waiver = None
            for key in ((finding.file, finding.line), (finding.file, finding.line - 1)):
                entry = directives.get(key)
                parsed = parse_suppression(entry[0]) if entry else None
                if parsed and finding.rule in parsed[0]:
                    waiver = parsed
                    break
            if waiver:
                suppressed.append({**asdict(finding), "reason": waiver[1]})
                continue
        level = rules.get(finding.rule)
        if level == "off":
            disabled += 1
            continue
        if level:
            finding.severity = level.upper()
        kept.append(finding)
    critical_count = sum(1 for f in kept if f.severity == "CRITICAL")
    warning_count = sum(1 for f in kept if f.severity == "WARNING")
    summary.update({
        "critical_count": critical_count,
        "warning_count": warning_count,
        "suppressed_count": len(suppressed),
        "disabled_count": disabled,
        "verdict": "FAIL" if critical_count else ("WARN" if warning_count else "PASS"),
    })
    return kept, suppressed


def parse_and_audit_diff(
    diff_text: str,
    max_files: int,
    max_lines: int,
    allow_paths: List[str],
    ignore_paths: Sequence[str] = (),
) -> Tuple[dict, List[Finding], dict]:
    normalized_allows = [allowed_prefix(path) for path in allow_paths]
    findings: List[Finding] = []
    files_seen: dict = {}
    ignored_files: dict = {}
    touched_paths: dict = {}
    directives: dict = {}
    total_added = 0
    total_removed = 0
    test_assertions_added: dict = {}
    test_assertions_removed: dict = {}
    python_test_changes: dict = {}

    crlf_reported_files = set()

    for old_path, new_path, changes, modes in diff_sections(diff_text):
        current_file = new_path or old_path
        if not current_file:
            continue
        for path in (old_path, new_path):
            if path:
                touched_paths[path] = None
        if ignore_paths and all(path_ignored(path, ignore_paths) for path in (old_path, new_path) if path):
            ignored_files[current_file] = None
            continue
        files_seen[current_file] = None
        if modes == ("100755", "100644"):
            findings.append(Finding(
                "WARNING", "EXEC_BIT_REMOVED", current_file, 0,
                "Executable bit removed (100755 -> 100644); scripts or hooks may now fail with 'Permission denied'",
            ))

        old_language = file_language(old_path) if old_path else ""
        new_language = file_language(new_path) if new_path else ""
        old_test = bool(old_language and old_path and is_test_file(old_path))
        new_test = bool(new_language and new_path and is_test_file(new_path))
        if new_test and new_language == "python":
            python_test_changes.setdefault(current_file, []).extend(changes)
        document = PurePosixPath(current_file).suffix.lower() in DOCUMENT_SUFFIXES
        prev_except = None
        block_removed: List[Tuple[str, str]] = []
        block_added: List[Tuple[int, str, str]] = []
        for marker, line_num, content, has_cr in changes:
            if marker != "+" and block_added or marker in ("", " "):
                findings.extend(weakened_assertions(current_file, block_removed, block_added))
                block_removed, block_added = [], []
            if marker == "-":
                total_removed += 1
                if old_test:
                    code, _ = code_on_line(content, old_language)
                    if ASSERTION_PATTERNS.search(code):
                        test_assertions_removed[current_file] = test_assertions_removed.get(current_file, 0) + 1
                        block_removed.append((content, assertion_strength(content, code, old_language)))
                continue

            code, comment = code_on_line(content, new_language) if marker in (" ", "+") else ("", "")
            directive = SUPPRESSION_RE.search(comment) if comment and not document else None
            if directive:
                directives[(current_file, line_num)] = (directive, marker == "+")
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
                    block_added.append((line_num, content, assertion_strength(content, code, new_language)))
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
                directive = code if new_language == "rust" else (
                    "" if new_language in ("shell", "ruby") else comment
                )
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
        findings.extend(weakened_assertions(current_file, block_removed, block_added))

    # --- File-level & Diff-level Audits ---

    bypasses, moves = inspect_python_tests(python_test_changes)
    for path, lines in sorted(bypasses.items()):
        for line in sorted(lines):
            findings.append(Finding(
                "WARNING", "TEST_ASSERTION_BYPASSED", path, line,
                "New return can exit the test before an existing assertion runs",
            ))
    for path, matches in sorted(moves.items()):
        for line, target, helper in sorted(matches):
            findings.append(Finding(
                "WARNING", "ASSERTION_MOVED", path, line,
                f"Assertion appears to move to {target}:{helper}; verify the helper runs with equivalent inputs",
            ))

    # Net-deleted assertions in test files
    all_test_files = sorted(set(test_assertions_added.keys()) | set(test_assertions_removed.keys()))
    total_assert_added = 0
    total_assert_removed = 0
    for tf in all_test_files:
        added_cnt = test_assertions_added.get(tf, 0)
        removed_cnt = test_assertions_removed.get(tf, 0)
        total_assert_added += added_cnt
        total_assert_removed += removed_cnt
        unmatched = removed_cnt - added_cnt - len(moves.get(tf, ()))
        if unmatched > 0:
            findings.append(
                Finding(
                    severity="CRITICAL",
                    rule="DELETED_TEST_ASSERTIONS",
                    file=tf,
                    line=0,
                    message=(
                        f"Net-deleted {unmatched} assertion(s) in test file "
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

    # Audit policy edits (the run itself always uses the baseline policy, see load_policy)
    for fpath in touched_paths:
        if PurePosixPath(fpath).name == CONFIG_NAME:
            findings.append(Finding(
                "WARNING", "AUDIT_POLICY_CHANGED", fpath, 0,
                "Diff edits the audit policy; review rule overrides and ignore patterns before merging",
            ))

    # Invalid inline suppressions added in this diff
    for (fpath, line), (directive, added) in directives.items():
        problem = suppression_problem(directive)
        if added and problem:
            findings.append(Finding("WARNING", "INVALID_SUPPRESSION", fpath, line, problem,
                                    redact_snippet(directive[0])))

    summary = {
        "files_changed": len(files_seen),
        "files": list(files_seen),
        "ignored_files": list(ignored_files),
        "lines_added": total_added,
        "lines_removed": total_removed,
        "test_assertions_added": total_assert_added,
        "test_assertions_removed": total_assert_removed,
    }
    return summary, findings, directives


def format_gate(gate: dict) -> str:
    return f"{gate['status']} ({gate['mode']}, exit {gate['exit_code']})"


def format_receipt(scope_label: str, summary: dict, findings: List[Finding],
                   suppressed: Sequence[dict] = (), policy: Optional[Policy] = None) -> str:
    out = [
        "=== AI DIFF AUDIT RECEIPT ===",
        f"Scope      : {scope_label.translate(DISPLAY_CONTROLS)}",
        f"Verdict    : {summary['verdict']} (critical: {summary['critical_count']}, warnings: {summary['warning_count']})",
    ]
    if "gate" in summary:
        out.append(f"Gate       : {format_gate(summary['gate'])}")
    out.extend([
        f"Blast      : {summary['files_changed']} file(s), +{summary['lines_added']} / -{summary['lines_removed']} lines",
        f"Assertions : +{summary['test_assertions_added']} / -{summary['test_assertions_removed']} in test files",
    ])
    if policy and policy.source:
        out.append(
            f"Policy     : {policy.source.translate(DISPLAY_CONTROLS)} ({len(policy.rules)} rule override(s), "
            f"{len(policy.ignore_paths)} ignore pattern(s))"
        )
    if summary.get("ignored_files"):
        out.append(f"Ignored    : {len(summary['ignored_files'])} file(s) matched ignore_paths (path checks still apply)")
    if summary.get("disabled_count"):
        out.append(f"Disabled   : {summary['disabled_count']} finding(s) from rules set to off")
    if suppressed:
        out.append(f"Suppressed : {len(suppressed)} finding(s) waived inline with a reason (listed below)")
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
    if suppressed:
        out.append("")
        out.append("Suppressed:")
        for item in suppressed:
            loc = f"{item['file']}:{item['line']}".translate(DISPLAY_CONTROLS)
            out.append(f"  - {item['rule']} @ {loc} — reason: {item['reason'].translate(DISPLAY_CONTROLS)}")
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


def format_github_annotations(scope_label: str, summary: dict, findings: List[Finding],
                              suppressed: Sequence[dict] = ()) -> str:
    lines: List[str] = []
    for f in findings:
        level = "error" if f.severity == "CRITICAL" else "warning"
        props = [f"title={_gh_escape_prop(f.rule)}"]
        if f.file and not f.file.startswith("<"):
            props.append(f"file={_gh_escape_prop(f.file)}")
            if f.line > 0:
                props.append(f"line={f.line}")
        detail = f.message
        if f.snippet:
            detail = f"{detail} ({f.snippet})"
        lines.append(f"::{level} {','.join(props)}::{_gh_escape_data(detail)}")
    for item in suppressed:
        props = [f"title={_gh_escape_prop('Suppressed ' + item['rule'])}", f"file={_gh_escape_prop(item['file'])}",
                 f"line={item['line']}"]
        lines.append(f"::notice {','.join(props)}::{_gh_escape_data('Waived inline: ' + item['reason'])}")
    notice = (
        f"Scope: {scope_label} | Files: {summary['files_changed']} "
        f"(+{summary['lines_added']}/-{summary['lines_removed']}) | "
        f"Critical: {summary['critical_count']}, Warnings: {summary['warning_count']}"
    )
    if "gate" in summary:
        notice += f" | Gate: {format_gate(summary['gate'])}"
    lines.append(f"::notice title=AI Diff Audit ({summary['verdict']})::{_gh_escape_data(notice)}")
    return "\n".join(lines)


def _md_cell(val: str) -> str:
    return val.translate(DISPLAY_CONTROLS).replace("|", "\\|").replace("\n", " ")


def format_markdown(scope_label: str, summary: dict, findings: List[Finding],
                    suppressed: Sequence[dict] = (), policy: Optional[Policy] = None) -> str:
    verdict = summary["verdict"]
    badge = {"PASS": "PASS", "WARN": "WARN", "FAIL": "FAIL"}.get(verdict, verdict)
    out = [
        f"## AI Diff Audit — {badge}",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| **Scope** | `{_md_cell(scope_label)}` |",
        f"| **Verdict** | **{badge}** (critical: {summary['critical_count']}, warnings: {summary['warning_count']}) |",
    ]
    if "gate" in summary:
        out.append(f"| **Gate** | {format_gate(summary['gate'])} |")
    out.extend([
        f"| **Blast Radius** | {summary['files_changed']} file(s), +{summary['lines_added']} / -{summary['lines_removed']} lines |",
        f"| **Test Assertions** | +{summary['test_assertions_added']} / -{summary['test_assertions_removed']} in test files |",
    ])
    if policy and policy.source:
        out.append(
            f"| **Policy** | `{_md_cell(policy.source)}` ({len(policy.rules)} rule override(s), "
            f"{len(policy.ignore_paths)} ignore pattern(s)) |"
        )
    if summary.get("ignored_files"):
        out.append(f"| **Ignored Files** | {len(summary['ignored_files'])} file(s) matched `ignore_paths` |")
    if summary.get("disabled_count"):
        out.append(f"| **Disabled Rules** | {summary['disabled_count']} finding(s) from rules set to `off` |")
    if suppressed:
        out.append(f"| **Suppressed** | {len(suppressed)} finding(s) waived inline with a reason |")
    out.append("")

    if not findings:
        out.append("No findings — diff passed all deterministic cheat, secret, and scope checks.")
    else:
        out.extend([
            "### Findings",
            "",
            "| Severity | Rule | Location | Details |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for f in findings:
            loc = f"`{_md_cell(f.file)}:{f.line}`" if f.line > 0 else f"`{_md_cell(f.file)}`"
            detail = _md_cell(f.message)
            if f.snippet:
                detail += f"<br>`{_md_cell(f.snippet).replace('`', chr(39))}`"
            out.append(f"| **{f.severity}** | `{f.rule}` | {loc} | {detail} |")

    if suppressed:
        out.extend([
            "",
            "### Suppressed Findings",
            "",
            "| Rule | Location | Reason |",
            "| :--- | :--- | :--- |",
        ])
        for item in suppressed:
            loc = f"`{_md_cell(item['file'])}:{item['line']}`"
            out.append(f"| `{item['rule']}` | {loc} | {_md_cell(item['reason'])} |")

    return "\n".join(out) + "\n"


def format_sarif(scope_label: str, summary: dict, findings: List[Finding],
                 suppressed: Sequence[dict] = ()) -> str:
    rules_meta = [
        {
            "id": rule_id,
            "name": rule_id,
            "shortDescription": {"text": RULE_DESCRIPTIONS.get(rule_id, rule_id)},
            "defaultConfiguration": {
                "level": "error" if default_sev == "CRITICAL" else "warning",
            },
        }
        for rule_id, default_sev in RULES.items()
    ]

    def _location(file_path: str, line_num: int) -> List[dict]:
        if not file_path or file_path.startswith("<"):
            return []
        phys: dict = {"artifactLocation": {"uri": file_path}}
        if line_num > 0:
            phys["region"] = {"startLine": line_num}
        return [{"physicalLocation": phys}]

    results = []
    for f in findings:
        msg = f.message if not f.snippet else f"{f.message} ({f.snippet})"
        entry: dict = {
            "ruleId": f.rule,
            "level": "error" if f.severity == "CRITICAL" else "warning",
            "message": {"text": msg},
        }
        locs = _location(f.file, f.line)
        if locs:
            entry["locations"] = locs
        results.append(entry)

    for item in suppressed:
        msg = item["message"] if not item.get("snippet") else f"{item['message']} ({item['snippet']})"
        entry = {
            "ruleId": item["rule"],
            "level": "error" if item["severity"] == "CRITICAL" else "warning",
            "message": {"text": msg},
            "suppressions": [{"kind": "inSource", "justification": item["reason"]}],
        }
        locs = _location(item["file"], item["line"])
        if locs:
            entry["locations"] = locs
        results.append(entry)

    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "ai-diff-audit",
                        "version": VERSION,
                        "informationUri": "https://github.com/haiwei971-ui/ai-diff-audit",
                        "rules": rules_meta,
                    }
                },
                "automationDetails": {"description": {"text": scope_label}},
                "results": results,
                "properties": {
                    "verdict": summary["verdict"],
                    "filesChanged": summary["files_changed"],
                    "criticalCount": summary["critical_count"],
                    "warningCount": summary["warning_count"],
                    "suppressedCount": summary["suppressed_count"],
                },
            }
        ],
    }
    if "gate" in summary:
        sarif["runs"][0]["properties"]["gate"] = summary["gate"]
    return json.dumps(sarif, indent=2)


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
    parser.add_argument("--max-files", type=int, default=None, help="Warn if changed files exceed N (default: 15)")
    parser.add_argument("--max-lines", type=int, default=None, help="Warn if changed lines exceed N (default: 600)")
    parser.add_argument(
        "--allow-path",
        action="append",
        default=[],
        help="Restrict edits to this path prefix (repeatable; edits outside are CRITICAL; replaces config allow_paths)",
    )
    parser.add_argument("--ignore-path", action="append", default=[], metavar="GLOB",
                        help="Skip content checks and size limits for matching paths (repeatable)")
    parser.add_argument("--disable-rule", action="append", default=[], metavar="RULE",
                        help="Turn a rule off for this run (repeatable)")
    policy_group = parser.add_mutually_exclusive_group()
    policy_group.add_argument("--config", metavar="PATH",
                              help=f"Policy file to use instead of {CONFIG_NAME} from the baseline commit")
    policy_group.add_argument("--no-config", action="store_true", help="Ignore any repository policy file")
    parser.add_argument("--include-untracked", action="store_true",
                        help="With --working, audit untracked files that are not ignored by .gitignore")
    exit_policy = parser.add_mutually_exclusive_group()
    exit_policy.add_argument("--strict", action="store_true", help="Exit 1 on WARNING findings as well as CRITICAL")
    exit_policy.add_argument("--report-only", action="store_true", help="Show the verdict but exit 0 for findings")
    parser.add_argument("--json", action="store_true", help="Emit JSON output (alias for --format json)")
    parser.add_argument(
        "--format",
        choices=("text", "json", "github", "markdown", "sarif"),
        default="text",
        help="Output format: text (default receipt), json, github (PR annotations), markdown, or sarif (SARIF 2.1.0)",
    )
    parser.add_argument(
        "--summary-file",
        metavar="PATH",
        help="Also append a Markdown summary to PATH (e.g. $GITHUB_STEP_SUMMARY)",
    )
    parser.add_argument(
        "--sarif-file",
        metavar="PATH",
        help="Also write a SARIF 2.1.0 report to PATH for GitHub Code Scanning",
    )
    args = parser.parse_args()
    out_format = "json" if args.json else args.format

    if args.diff_file is not None:
        mode, ref = "diff-file", None
    elif args.staged:
        mode, ref = "staged", None
    elif args.base is not None:
        mode, ref = "base", args.base
    elif args.commit is not None:
        mode, ref = "commit", args.commit
    else:
        mode, ref = "working", None

    try:
        if args.include_untracked and mode != "working":
            raise ValueError("--include-untracked only applies to --working audits")
        for value in (args.max_files, args.max_lines):
            if value is not None and value < 0:
                raise ValueError("--max-files and --max-lines must be non-negative")

        policy = Policy()
        if args.config:
            with open(args.config, "r", encoding="utf-8") as fh:
                policy = parse_config(fh.read(), args.config)
        elif not args.no_config and mode != "diff-file":
            text, source = baseline_policy_text(args.repo, mode, ref)
            if text is not None:
                policy = parse_config(text, source)
        if args.max_files is not None:
            policy.max_files = args.max_files
        if args.max_lines is not None:
            policy.max_lines = args.max_lines
        if args.allow_path:
            policy.allow_paths = list(args.allow_path)
        policy.ignore_paths += [relative_pattern(item, "--ignore-path") for item in args.ignore_path]
        for rule in args.disable_rule:
            if rule not in RULES:
                raise ValueError(f"Unknown rule for --disable-rule: {rule!r}")
            if rule in ALWAYS_ON:
                raise ValueError(f"{rule} cannot be turned off")
            policy.rules[rule] = "off"

        untracked: List[str] = []
        if mode == "diff-file":
            if args.diff_file == "-":
                diff_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
                scope_label = "stdin unified diff"
            else:
                with open(args.diff_file, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    diff_text = fh.read()
                scope_label = f"diff file ({args.diff_file})"
        else:
            diff_text = run_git_diff(args.repo, mode, ref)
            scope_label = {
                "staged": "git diff --cached (staged)",
                "base": f"git diff {ref}...HEAD",
                "commit": f"git show {ref} (first parent)",
                "working": "git diff HEAD (working tree)",
            }[mode]
            if mode == "working":
                top, untracked = untracked_paths(args.repo)
                untracked = [path for path in untracked if not path_ignored(path, policy.ignore_paths)]
                if args.include_untracked and untracked:
                    if diff_text and not diff_text.endswith("\n"):
                        diff_text += "\n"
                    diff_text += untracked_diff(top, untracked)
                    scope_label += f" + {len(untracked)} untracked file(s)"
                    untracked = []

        summary, findings, directives = parse_and_audit_diff(
            diff_text, policy.max_files, policy.max_lines, policy.allow_paths, policy.ignore_paths,
        )
        if args.diff_file and diff_text.strip() and not (summary["files_changed"] or summary["ignored_files"]):
            raise ValueError("Expected a unified diff. No file changes were recognized.")
        summary["untracked_files"] = untracked
        if untracked:
            shown = ", ".join(untracked[:5]) + (f" (+{len(untracked) - 5} more)" if len(untracked) > 5 else "")
            findings.append(Finding(
                "WARNING", "UNTRACKED_FILES", "<untracked>", 0,
                f"{len(untracked)} untracked file(s) not audited: {shown}. "
                "Stage them or rerun with --include-untracked",
            ))
        findings, suppressed = apply_policy(summary, findings, directives, policy.rules)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[ai-diff-audit] ERROR: {exc}", file=sys.stderr)
        return 2

    gate_mode = "report-only" if args.report_only else ("strict" if args.strict else "critical")
    blocked = not args.report_only and (
        summary["critical_count"] > 0 or (args.strict and summary["warning_count"] > 0)
    )
    summary["gate"] = {
        "mode": gate_mode,
        "status": "NOT_ENFORCED" if args.report_only else ("BLOCKED" if blocked else "ALLOWED"),
        "exit_code": int(blocked),
    }

    try:
        if args.summary_file:
            with open(args.summary_file, "a", encoding="utf-8") as fh:
                fh.write(format_markdown(scope_label, summary, findings, suppressed, policy))
        if args.sarif_file:
            with open(args.sarif_file, "w", encoding="utf-8") as fh:
                fh.write(format_sarif(scope_label, summary, findings, suppressed) + "\n")
    except OSError as exc:
        print(f"[ai-diff-audit] ERROR: {exc}", file=sys.stderr)
        return 2

    if out_format == "json":
        payload = {
            "version": VERSION,
            "scope": scope_label,
            "policy": {
                "source": policy.source or None,
                "max_files": policy.max_files,
                "max_lines": policy.max_lines,
                "allow_paths": policy.allow_paths,
                "ignore_paths": policy.ignore_paths,
                "rules": policy.rules,
            },
            "summary": summary,
            "findings": [asdict(f) for f in findings],
            "suppressed": suppressed,
        }
        print(json.dumps(payload, indent=2))
    elif out_format == "github":
        print(format_github_annotations(scope_label, summary, findings, suppressed))
    elif out_format == "markdown":
        print(format_markdown(scope_label, summary, findings, suppressed, policy), end="")
    elif out_format == "sarif":
        print(format_sarif(scope_label, summary, findings, suppressed))
    else:
        print(format_receipt(scope_label, summary, findings, suppressed, policy))

    return int(blocked)


def cli_entry() -> None:
    sys.exit(main())


if __name__ == "__main__":
    cli_entry()
