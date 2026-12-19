# Auto-exported by litlib from litlib.nb._early_names — do not edit by hand

from __future__ import annotations

import ast

def _early_names(code: str) -> set[str]:
    """The names module-level `code` reads while it is being imported, rather than when one of its functions is called later: in plain statements, class bodies, base classes, decorators, defaults and annotations. A function or class that is itself used that early (`TABLE = build()`) counts with everything inside it."""
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    later: dict[str, list[ast.AST]] = {}
    early: set[str] = set()
    todo: list[ast.AST] = [ast.parse(code)]
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Name):
            early.add(node.id)
        if isinstance(node, functions):
            later.setdefault(node.name, []).extend(node.body)
            todo += [*node.decorator_list, node.args, *([node.returns] if node.returns else [])]
        else:
            if isinstance(node, ast.ClassDef):
                later.setdefault(node.name, []).extend(stmt for fn in ast.walk(node) if isinstance(fn, functions) for stmt in fn.body)
            todo += ast.iter_child_nodes(node)
        if not todo:
            todo += [stmt for name in early & later.keys() for stmt in later.pop(name)]
    return early

__all__ = ['_early_names']
