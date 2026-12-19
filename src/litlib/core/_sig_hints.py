# Auto-exported by litlib from litlib.core._sig_hints — do not edit by hand

from __future__ import annotations

import ast
import collections.abc
import typing
from typing import Any

def _sig_hints(sig: str | None, spaces: list[dict[str, Any]]) -> dict[str, tuple[str, Any]]:
    """
    Read the type hints out of a Cell 0 signature, as `{name: (text, hint)}`, with the return type under `'return'`.

    The text is kept for messages, so they quote the signature as written. Names in a hint are looked up in `spaces`, the last one first, then in `collections.abc` and `typing`. A hint that can't be evaluated is left out, and so is everything in a signature that doesn't parse: exporting reports that better. `x: int = None` allows `None`, and `*args: int` and `**kwargs: int` give the type of the whole tuple or dict.
    """
    try:
        fn = ast.parse(f"def _f{sig or '()'}: pass").body[0]
    except SyntaxError:
        fn = ast.parse("def _f(): pass").body[0]
    a = fn.args
    positional = [*a.posonlyargs, *a.args]
    defaults = [*[None] * (len(positional) - len(a.defaults)), *a.defaults, *a.kw_defaults]
    notes = [(p.arg, p.annotation, isinstance(d, ast.Constant) and d.value is None) for p, d in zip([*positional, *a.kwonlyargs], defaults, strict=True)]
    notes += [(p.arg, p.annotation, False) for p in (a.vararg, a.kwarg) if p is not None]
    names = {name: getattr(mod, name) for mod in (typing, collections.abc) for name in mod.__all__}
    for space in spaces:
        names.update(space)
    hints = {}
    for name, node, none_ok in [*notes, ('return', fn.returns, False)]:
        if node is None:
            continue
        text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ast.unparse(node)
        try:
            hint = eval(text, dict(names))
            if none_ok:
                hint = typing.Optional[hint]
            elif a.vararg is not None and name == a.vararg.arg:
                hint = tuple[hint, ...]
            elif a.kwarg is not None and name == a.kwarg.arg:
                hint = dict[str, hint]
        except Exception:
            continue
        hints[name] = (text, hint)
    return hints

__all__ = ['_sig_hints']
