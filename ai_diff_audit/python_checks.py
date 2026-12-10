"""Conservative checks over parseable Python test hunks."""

import ast
import textwrap
from dataclasses import dataclass
from itertools import chain
from typing import Dict, Iterator, List, Optional, Tuple, Union

PatchLine = Tuple[str, int, str, bool]
TestFunction = Union[ast.FunctionDef, ast.AsyncFunctionDef]


@dataclass
class PythonHunk:
    tree: ast.Module
    lines: List[PatchLine]

    def marker(self, node: ast.stmt) -> str:
        return self.lines[node.lineno - 1][0]

    def line(self, node: ast.stmt) -> int:
        return self.lines[node.lineno - 1][1]


def parse_side(lines: List[PatchLine], omit: str) -> Optional[PythonHunk]:
    rows = [row for row in lines if row[0] != omit]
    source = textwrap.dedent("\n".join(row[2] for row in rows))
    try:
        return PythonHunk(ast.parse(source), rows)
    except (SyntaxError, ValueError, RecursionError):
        # A diff can cut through a statement. Do not infer structure from fragments.
        return None


def parse_hunks(changes: List[PatchLine]) -> Iterator[Tuple[Optional[PythonHunk], PythonHunk]]:
    hunk: List[PatchLine] = []
    for row in chain(changes, [("", 0, "", False)]):
        if row[0]:
            hunk.append(row)
        elif hunk:
            after = parse_side(hunk, "-")
            if after is not None:
                yield parse_side(hunk, "+"), after
            hunk = []


def test_functions(tree: ast.Module) -> Iterator[Tuple[Tuple[str, str], TestFunction]]:
    for node in tree.body:
        members = node.body if isinstance(node, ast.ClassDef) else [node]
        namespace = node.name if isinstance(node, ast.ClassDef) else ""
        for member in members:
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test"):
                yield (namespace, member.name), member


def bypass_lines(test: TestFunction, hunk: PythonHunk) -> Iterator[int]:
    assertion_follows = False
    for stmt in reversed(test.body):
        if isinstance(stmt, ast.Assert) and hunk.marker(stmt) == " ":
            assertion_follows = True
        if not assertion_follows:
            continue
        early = stmt
        if isinstance(stmt, ast.If) and not stmt.orelse and len(stmt.body) == 1:
            if isinstance(stmt.test, ast.Constant) and not stmt.test.value:
                continue
            early = stmt.body[0]
        if isinstance(early, ast.Return) and early.value is None and hunk.marker(early) == "+":
            yield hunk.line(early)


def moved_assertion(before: PythonHunk, after: PythonHunk, old_test: TestFunction,
                    new_test: TestFunction) -> Optional[Tuple[str, str, int]]:
    if (
        type(old_test) is not type(new_test)
        or len(old_test.body) != len(new_test.body)
        or ast.dump(old_test.args) != ast.dump(new_test.args)
        or [ast.dump(d) for d in old_test.decorator_list] != [ast.dump(d) for d in new_test.decorator_list]
    ):
        return None
    edits = [(old, new) for old, new in zip(old_test.body, new_test.body) if ast.dump(old) != ast.dump(new)]
    if len(edits) != 1:
        return None
    old, new = edits[0]
    if not isinstance(old, ast.Assert) or before.marker(old) != "-":
        return None
    if not isinstance(new, ast.Expr) or after.marker(new) != "+" or not isinstance(new.value, ast.Call):
        return None
    call = new.value
    if not isinstance(call.func, ast.Name) or call.args or call.keywords:
        return None
    return call.func.id, ast.dump(old), after.line(new)


def inspect_python_tests(changes_by_path: Dict[str, List[PatchLine]]):
    helpers = {}
    imports_by_path = {}
    bypasses = {}
    potential_moves = {}
    for path, changes in changes_by_path.items():
        imports = imports_by_path.setdefault(path, {})
        for before, after in parse_hunks(changes):
            for node in after.tree.body:
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    module = node.module.replace(".", "/") + ".py"
                    for alias in node.names:
                        imports.setdefault(alias.asname or alias.name, set()).add((module, alias.name))
                if isinstance(node, ast.FunctionDef) and not node.decorator_list and len(node.body) == 1:
                    args = node.args
                    if args.posonlyargs or args.args or args.kwonlyargs or args.vararg or args.kwarg:
                        continue
                    assertion = node.body[0]
                    if isinstance(assertion, ast.Assert) and after.marker(assertion) == "+":
                        helpers[path, node.name] = ast.dump(assertion)
            old_tests = dict(test_functions(before.tree)) if before is not None else {}
            for key, new_test in test_functions(after.tree):
                for line in bypass_lines(new_test, after):
                    bypasses.setdefault(path, set()).add(line)
                if before is not None and key in old_tests:
                    move = moved_assertion(before, after, old_tests[key], new_test)
                    if move is not None:
                        potential_moves.setdefault(path, set()).add(move)

    moves = {}
    for path, candidates in potential_moves.items():
        for local_name, assertion, line in candidates:
            targets = imports_by_path[path].get(local_name, set())
            if len(targets) != 1:
                continue
            target, helper = next(iter(targets))
            if target != path and helpers.get((target, helper)) == assertion:
                moves.setdefault(path, set()).add((line, target, helper))
    return bypasses, moves
