"""Python ``ast`` structural metrics: function length, branch complexity, symbol fan-out."""

from __future__ import annotations

import ast
from collections.abc import Iterator

from kepos.models import Measurement

BRANCH_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.Match, ast.IfExp)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
ScopeNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def branch_count(node: ast.AST) -> int:
    """Count decision points in a function body, excluding nested functions and classes."""

    total = 0
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, SCOPE_NODES):
            continue
        if isinstance(child, BRANCH_NODES):
            total += 1
        elif isinstance(child, ast.BoolOp):
            total += len(child.values) - 1
        elif isinstance(child, ast.comprehension):
            total += len(child.ifs)
        stack.extend(ast.iter_child_nodes(child))
    return total


def _target_names(target: ast.AST) -> Iterator[str]:
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _target_names(element)


def _statement_names(statement: ast.stmt) -> Iterator[str]:
    if isinstance(statement, SCOPE_NODES):
        yield statement.name
    elif isinstance(statement, ast.Assign):
        for target in statement.targets:
            yield from _target_names(target)
    elif isinstance(statement, ast.AnnAssign):
        yield from _target_names(statement.target)


def _literal_all(body: list[ast.stmt]) -> list[object] | None:
    for statement in body:
        if not isinstance(statement, ast.Assign):
            continue
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in statement.targets):
            if isinstance(statement.value, (ast.List, ast.Tuple)):
                return [e.value for e in statement.value.elts if isinstance(e, ast.Constant)]
    return None


def module_symbols(tree: ast.Module) -> int:
    """Count exported top-level symbols (``__all__`` when literal, else public names)."""

    exported = _literal_all(tree.body)
    if exported is not None:
        return len(set(exported))
    names = {name for stmt in tree.body for name in _statement_names(stmt)}
    return len({name for name in names if not name.startswith("_")})


def class_symbols(node: ast.ClassDef) -> int:
    """Count methods, nested classes, and attributes defined in a class body (dunders excluded)."""

    names = {name for stmt in node.body for name in _statement_names(stmt)}
    return len({name for name in names if not (name.startswith("__") and name.endswith("__"))})


def _walk_scopes(body: list[ast.stmt], prefix: str) -> Iterator[tuple[str, ScopeNode]]:
    for statement in body:
        if isinstance(statement, SCOPE_NODES):
            qualname = f"{prefix}{statement.name}"
            yield qualname, statement
            yield from _walk_scopes(statement.body, qualname + ".")
        else:
            for child in ast.iter_child_nodes(statement):
                if isinstance(child, ast.stmt):
                    yield from _walk_scopes([child], prefix)
                elif hasattr(child, "body") and isinstance(child.body, list):
                    yield from _walk_scopes(child.body, prefix)


def python_measurements(relpath: str, tree: ast.Module) -> list[Measurement]:
    """Return function/method and symbol fan-out measurements for one module."""

    best: dict[tuple[str, str, str], Measurement] = {}

    def record(measurement: Measurement) -> None:
        current = best.get(measurement.baseline_key)
        if current is None or measurement.value > current.value:
            best[measurement.baseline_key] = measurement

    record(Measurement("symbols", relpath, "symbols", module_symbols(tree), relpath, 1))
    for qualname, node in _walk_scopes(tree.body, ""):
        key = f"{relpath}::{qualname}"
        if isinstance(node, ast.ClassDef):
            record(Measurement("symbols", key, "symbols", class_symbols(node), relpath, node.lineno))
            continue
        length = (node.end_lineno or node.lineno) - node.lineno + 1
        record(Measurement("functions", key, "lines", length, relpath, node.lineno))
        record(Measurement("functions", key, "branches", branch_count(node), relpath, node.lineno))
    return list(best.values())
