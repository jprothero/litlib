# Auto-exported by litlib from litlib.syntax._add_param — do not edit by hand

from __future__ import annotations

import ast

def _add_param(sig: str, name: str, annotation: str | None = None, default: str | None = None) -> str:
    """
    Add a parameter to a signature such as `(logits) -> list[float]`, or change the type or default of one it already has, keeping it valid Python.

    A new parameter goes after the others as an ordinary one — `(logits, temp=1.0)`, so `$ml.softmax(logits, 0.5)` works — unless Python would not allow that: after `*args` or keyword-only parameters, or a required one after a parameter with a default (`(xs, k=2)` + `secret` → `(xs, k=2, *, secret)`), it becomes keyword-only. The signature is rebuilt with `ast`, so spacing is normalised.
    """
    fn = ast.parse(f"def _f{sig}: pass").body[0]
    a = fn.args
    ann = ast.parse(annotation, mode='eval').body if annotation else None
    dflt = ast.parse(default, mode='eval').body if default else None
    positional = a.posonlyargs + a.args
    if (hit := next((p for p in positional + a.kwonlyargs if p.arg == name), None)) is not None:
        hit.annotation = ann or hit.annotation
        if dflt is not None and hit in a.kwonlyargs:
            a.kw_defaults[a.kwonlyargs.index(hit)] = dflt
        elif dflt is not None:
            k, first = positional.index(hit), len(positional) - len(a.defaults)
            if k >= first:
                a.defaults[k - first] = dflt
            elif k == first - 1:
                a.defaults.insert(0, dflt)
            else:
                raise ValueError(f"`{name}` can't get a default in {sig}: a parameter after it has none")
    elif a.vararg or a.kwonlyargs or (dflt is None and a.defaults):
        a.kwonlyargs.append(ast.arg(name, ann))
        a.kw_defaults.append(dflt)
    else:
        a.args.append(ast.arg(name, ann))
        if dflt is not None:
            a.defaults.append(dflt)
    result = ast.unparse(fn).split('\n')[0][len('def _f'):-1]
    return result

__all__ = ['_add_param']
