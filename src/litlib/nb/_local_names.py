# Auto-exported by litlib from litlib.nb._local_names — do not edit by hand

from __future__ import annotations

import builtins
import itertools
import symtable

def _local_names(code: str, sig: str | None, call_name: str) -> dict[str, str]:
    """
    Choose the name each notebook called in `code` goes by in the exported module, as `{call_name: name}`.

    Normally that is just the last part of its dotted name: `$ml.total(ys)` becomes `total(ys)`. But in a live frame `$ml.total` can never be confused with a variable, and in plain Python it can: `total = $ml.total(ys)` would become `total = total(ys)`, where Python takes `total` for a local variable with no value yet. So a name already in use gets an alias instead, `_total`. "In use" covers the parameters in `sig`, anything the code assigns, imports or defines in any scope, a builtin it uses by name (`sum`), the module's own function, and another notebook with the same last part (`$a.parse` and `$b.parse` become `parse` and `_b_parse`).

    `sig` is `None` for a notebook that defines its own name at module level, such as a class, where a call back to itself means that definition.
    """
    symbol = call_name.rsplit('.', 1)[-1]
    blanked, refs = _rewrite_dollars(code, lambda ref: '__litlib__')
    imports, body = _hoist_imports(blanked)
    if sig is not None:
        body = f"def __litlib__{sig}:\n" + _indent_code(body)
    taken: set[str] = set()
    tables = [symtable.symtable(f"{imports}\n{body}", call_name, 'exec')]
    for table in tables:
        tables += table.get_children()
        for s in table.get_symbols():
            if s.is_assigned() or s.is_imported() or s.is_parameter() or hasattr(builtins, s.get_name()):
                taken.add(s.get_name())
    if sig is None:
        taken.discard(symbol)
    names: dict[str, str] = {}
    for ref in sorted(dict.fromkeys(refs), key=lambda ref: ref != call_name):
        if ref != call_name:
            taken.add(symbol)
        parts = ref.split('.')
        shared = parts[-1] in names.values()
        longer = ['_' + '_'.join(parts[-n:]) for n in range(1 + shared, len(parts) + 1)]
        options = itertools.chain([parts[-1]], longer, (f"_{n}_{parts[-1]}" for n in itertools.count(2)))
        names[ref] = next(name for name in options if name not in taken and not name.startswith('__'))
        taken.add(names[ref])
    return names

# Imported last, so that notebooks can call each other in any direction
from ._hoist_imports import _hoist_imports  # noqa: E402
from ._indent_code import _indent_code  # noqa: E402
from ._rewrite_dollars import _rewrite_dollars  # noqa: E402

__all__ = ['_local_names']
