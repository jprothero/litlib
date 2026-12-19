# Auto-exported by litlib from litlib.core._type_mismatch — do not edit by hand

from __future__ import annotations

import itertools
import numbers
import types
import typing
from typing import Any

def _type_mismatch(value: Any, hint: Any, label: str) -> str | None:
    """
    Say how `value` fails to fit a type hint (``"`xs[0]` is of type str"``, with `label` as the name of the whole value), or return `None` when it fits.

    It only objects when it is sure. A hint it can't check — a type variable, most protocols, a `TypedDict`, a name left as a string — always fits. Any integer or real number type, such as NumPy's, counts as `int` or `float`, and an `int` as a `float`; `True` and `False` count as neither. Only plain lists, tuples, sets and dicts are looked into, and only their first 100 items, so checking a long list costs nothing and an iterator is never used up.
    """
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    kind = type(None) if hint is None else origin or hint
    number = {int: numbers.Integral, float: numbers.Real, complex: numbers.Complex}.get(kind) if isinstance(kind, type) else None
    wrong = f"`{label}` is {None if value is None else f'of type {type(value).__name__}'}"
    result = None
    items: list[tuple[Any, Any, str]] = []
    if origin in (typing.Union, types.UnionType):
        tried = [_type_mismatch(value, arg, label) for arg in args]
        if None not in tried:
            result = next((why for why in tried if not why.startswith(f"`{label}` ")), wrong)
    elif origin is typing.Annotated:
        result = _type_mismatch(value, args[0], label)
    elif origin is typing.Literal:
        if not any(type(value) is type(arg) and value == arg for arg in args):
            result = f"`{label}` is {value!r}" if isinstance(value, (str, int)) else wrong
    elif isinstance(kind, type):
        try:
            fits = isinstance(value, number or kind) and not (number and isinstance(value, bool))
        except Exception:
            fits = True
        if not fits:
            result = wrong
        elif type(value) is tuple and origin is tuple and args[-1:] != (...,):
            if args and len(args) != len(value):
                result = f"`{label}` has length {len(value)}, not {len(args)}"
            else:
                items = [(v, arg, f"{label}[{i}]") for i, (v, arg) in enumerate(zip(value, args, strict=False))]
        elif type(value) in (list, tuple) and args:
            items = [(v, args[0], f"{label}[{i}]") for i, v in enumerate(value[:100])]
        elif type(value) in (set, frozenset) and args:
            items = [(v, args[0], f"an item of {label}") for v in itertools.islice(value, 100)]
        elif type(value) is dict and len(args) == 2:
            for k, v in itertools.islice(value.items(), 100):
                items += [(k, args[0], f"a key of {label}"), (v, args[1], f"{label}[{k!r}]")]
        if result is None:
            result = next((why for v, arg, name in items if (why := _type_mismatch(v, arg, name)) is not None), None)
    return result

__all__ = ['_type_mismatch']
