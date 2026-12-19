# Auto-exported by litlib from litlib.nb._undefined_names — do not edit by hand

from __future__ import annotations

import ast
import builtins
import symtable

def _undefined_names(py_src: str) -> list[str]:
    """The names a module reads but never defines — not assigned or imported anywhere at module level, not a builtin, not a `__dunder__` — in first-seen order, found with the standard library's `symtable`. Every scope is walked (functions, classes, lambdas, nested ones), and a name a scope reads without binding it must come from the module. Names that only appear in annotations under `from __future__ import annotations` are never read, so they don't count. A module with `import *` is not checked, since what it brings in is unknown."""
    result = []
    if not any(isinstance(n, ast.ImportFrom) and any(a.name == '*' for a in n.names) for n in ast.walk(ast.parse(py_src))):
        top = symtable.symtable(py_src, '<module>', 'exec')
        tables, defined, read = [top], set(dir(builtins)), []
        while tables:
            table = tables.pop(0)
            tables.extend(table.get_children())
            for s in table.get_symbols():
                if table is top and (s.is_assigned() or s.is_imported()) or s.is_declared_global() and s.is_assigned():
                    defined.add(s.get_name())
                if s.is_referenced() and (not (s.is_assigned() or s.is_imported()) if table is top else s.is_global()):
                    read.append(s.get_name())
        result = [n for n in dict.fromkeys(read) if n not in defined and not (n.startswith('__') and n.endswith('__'))]
    return result

__all__ = ['_undefined_names']
