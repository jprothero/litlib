# Auto-exported by litlib from litlib.core.Call — do not edit by hand

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

@dataclass
class Call:
    """
    The context a `$` call hands to call-path callbacks (`before_call`, `after_call`, `on_error`). Frame-path callbacks get the `Frame` itself.

    `before_call` runs before `Runtime` looks for the notebook, so a callback can answer the call itself, even for a notebook that does not exist yet.

    ### Fields
    - `call_name: str` — root-absolute dotted name (e.g. `ml.softmax`).
    - `target: Any` — `resolve_path`'s result: the notebook's path and its `src/` module.
    - `args: tuple = ()` / `kwargs: dict` — the call's arguments.
    - `edit: bool = False` — `True` for `$!`, which always opens the notebook for editing.
    - `assign: str | None = None` — the variable the result is assigned to (`probs` in `probs = $ml.softmax(...)`), for a frame opened on the caller's behalf.
    - `value: Any = None` — the call's result, set before `after_call`.
    - `exc: BaseException | None = None` — the exception the call raised, set before `on_error`.

    ### Output
    - `type[Call]` — the `Call` dataclass.
    """
    call_name: str
    target: Any
    args: tuple = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    edit: bool = False
    assign: str | None = None
    value: Any = None
    exc: BaseException | None = None

__all__ = ['Call']
