# Auto-exported by litlib from litlib.core.Callback — do not edit by hand

from __future__ import annotations

from typing import Any

class Callback:
    """
    Base class for litlib callbacks: small objects that hook into `Runtime` at fixed points in the life of a `$` call.

    A callback defines only the hooks it needs, as methods named after the event, each taking `(rt, ctx)`. `ctx` is a `Call` on the call path and the `Frame` on the frame path. Callbacks run sorted by `order`, lowest first.

    - Call path: `before_call`, `after_call`, `on_error`.
    - Frame path: `before_enter`, `after_enter`, `before_return`, `after_return`, `before_revert`, `after_revert`; and `on_arg` for an `%arg` line, whose `ctx` has `frame`, `name`, `annotation` and `default`.
    - Cell path: `before_cell`, `after_cell`, around every cell that runs, with IPython's info and result as `ctx`.

    Three exceptions let a hook change what happens next:
    - `ShortCircuit(value)` — from `before_call` or `on_error`: the `$` call returns `value` at once (caches, recovery).
    - `CancelEnter(reason)` — from `before_enter`: the frame does not open, and the calling cell stops with `reason`.
    - `CancelReturn(reason)` — from `before_return`: the frame stays open and nothing is saved, so `%return` can simply be retried. `before_revert` and `on_arg` can raise it too, to refuse a `%revert` or an `%arg`.

    By convention `before_*` hooks check and may veto, and `after_*` hooks only act.

    ### Fields
    - `order: int = 0` — position among the callbacks; lower runs first.

    ### Output
    - `type[Callback]` — the `Callback` class.
    """
    order: int = 0

    class ShortCircuit(Exception):
        """Raised by `before_call` or `on_error`: the `$` call returns `value` without running."""

        def __init__(self, value: Any = None) -> None:
            super().__init__(value)
            self.value = value

    class CancelEnter(Exception):
        """Raised by `before_enter`: the frame does not open; the calling cell stops with this reason."""

    class CancelReturn(Exception):
        """Raised by `before_return`: the frame stays open and nothing is saved."""

__all__ = ['Callback']
