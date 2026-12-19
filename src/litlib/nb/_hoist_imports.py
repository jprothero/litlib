# Auto-exported by litlib from litlib.nb._hoist_imports — do not edit by hand

from __future__ import annotations

import ast

def _hoist_imports(code: str) -> tuple[str, str]:
    """Split `code` into `(imports, rest)`: the lines of its top-level `import` / `from` statements, and every other line (comments included) in original order."""
    lines = code.splitlines()
    tree = ast.parse(code)
    import_lns = {
        ln
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for ln in range(node.lineno - 1, node.end_lineno)
    }
    first, last = min(import_lns, default=0), max(import_lns, default=0)
    imports = '\n'.join(line for ln, line in enumerate(lines) if ln in import_lns or (first < ln < last and not line.strip()))
    rest = '\n'.join(line for ln, line in enumerate(lines) if ln not in import_lns).strip('\n')
    result = (imports, rest)
    return result

__all__ = ['_hoist_imports']
