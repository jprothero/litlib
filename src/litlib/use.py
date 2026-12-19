# Auto-exported by litlib from litlib.use — do not edit by hand

from __future__ import annotations

from litlib.core.Callback import Callback

def use(cb: Callback | type[Callback], off: bool = False) -> None:
    """
    Add a callback to the running litlib, or take one out: `litlib.use(TypeCheckCB)` turns type checking on, and `litlib.use(TypeCheckCB, off=True)` turns it off again.

    There is at most one callback of each class, so using one again replaces it. That makes the cell safe to rerun, even when the same cell defines the class: classes are compared by name, since every run creates a new one. A callback's `order`, not the order of the calls, decides when it runs. Loading litlib again goes back to the default callbacks.

    ### Inputs
    - `cb: Callback | type[Callback]` — a callback, or just its class when it needs no settings.
    - `off: bool = False` — remove the callback of this class instead; nothing happens if there is none.
    """
    kind = cb if isinstance(cb, type) else type(cb)
    if not issubclass(kind, Callback):
        raise TypeError(f"use() takes a litlib callback, such as `TypeCheckCB`, not {cb!r}")
    rt = _user_ns().get('__litlib__')
    if rt is None:
        raise RuntimeError("litlib isn't running here: start it with `%load_ext litlib`")
    others = [c for c in rt.cbs if (type(c).__module__, type(c).__qualname__) != (kind.__module__, kind.__qualname__)]
    if not off:
        others.append(cb() if isinstance(cb, type) else cb)
    rt.cbs[:] = others
    return None

# Imported last, so that notebooks can call each other in any direction
from .core._user_ns import _user_ns  # noqa: E402

__all__ = ['use']
