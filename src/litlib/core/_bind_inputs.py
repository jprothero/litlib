# Auto-exported by litlib from litlib.core._bind_inputs — do not edit by hand

from __future__ import annotations

import inspect
import reprlib

def _bind_inputs(sig: str | None, args: tuple, kwargs: dict, arg_names: tuple[str, ...]) -> tuple[dict, str]:
    """Bind a `$` call's arguments into `(inputs, sig)` for a new frame: by Python's own rules against `sig` when the notebook has one, else by the call-site variable names (inferring the signature). A notebook without a signature never gets invented input names: a literal passed by position, or a name passed twice, raises `ValueError`."""
    if sig is not None:
        stub_ns: dict = {}
        exec(f"from __future__ import annotations\ndef _f{sig}: pass", stub_ns)
        bound = inspect.signature(stub_ns['_f']).bind(*args, **kwargs)
        bound.apply_defaults()
        result = (dict(bound.arguments), sig)
    else:
        names = [arg_names[i] if i < len(arg_names) else '' for i in range(len(args))]
        if '' in names:
            i = names.index('')
            raise ValueError(f"the notebook has no signature yet, so every input needs a name: argument {i + 1} ({reprlib.repr(args[i])}) has none; pass a variable or a keyword, e.g. `x={reprlib.repr(args[i])}`")
        if dup := next((n for n in [*names, *kwargs] if [*names, *kwargs].count(n) > 1), None):
            raise ValueError(f"the notebook has no signature yet, so every input needs its own name: `{dup}` is passed twice; use keywords instead")
        inputs = {**dict(zip(names, args, strict=True)), **kwargs}
        result = (inputs, f"({', '.join(inputs)})")
    return result

__all__ = ['_bind_inputs']
