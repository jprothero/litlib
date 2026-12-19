# Auto-exported by litlib from litlib.core._swap_refs — do not edit by hand

from __future__ import annotations

import sys
from typing import Any

def _swap_refs(swaps: list[tuple[Any, Any]], user_ns: dict) -> None:
    """
    Replace every reference to `old` with `new`, for each `(old, new)` pair, matching by identity. Anything that did `from ml.softmax import softmax` holds its own reference to the function, so reloading or mocking the module alone would not reach it.

    References are looked for in every loaded module, whatever name they go by there, in `user_ns`, and, while `$` frames are open, in the namespaces those frames have set aside: otherwise a `%return` would bring the old reference back. Ones held inside a list, a default argument or a `functools.partial` are not found.
    """
    by_id = {id(old): (old, new) for old, new in swaps}
    rt = user_ns.get('__litlib__')
    hidden = [*rt.scopes._saved, *(frame.inputs for frame in rt.frames)] if rt is not None else []
    modules = [m.__dict__ for m in list(sys.modules.values()) if hasattr(m, '__dict__')]
    for space in (user_ns, *hidden, *modules):
        for name, value in list(space.items()):
            if (swap := by_id.get(id(value))) is not None and swap[0] is value:
                space[name] = swap[1]
    return None

__all__ = ['_swap_refs']
