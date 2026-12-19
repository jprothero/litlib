# Auto-exported by litlib from litlib.callbacks.TypeCheckCB — do not edit by hand

from __future__ import annotations

import inspect
from typing import Any

from litlib.core.Callback import Callback

class TypeCheckCB(Callback):
    """
    Holds `$` calls and `%return` to the types written in Cell 0. Off by default; turn it on with `litlib.use(TypeCheckCB)`.

    Without it, a wrong argument fails somewhere inside the notebook and opens a frame there, although the mistake is in the call. With it, the call is refused before the notebook runs: `` `$ml.mean` takes `xs: list[float]`, but `xs[0]` is of type str ``. Only arguments actually passed are checked. `$!` is never refused, since opening the notebook is how you would widen its signature; nor is a call that fails before its types matter (a missing argument, a notebook that doesn't import), which reports itself better.

    `%return` is cancelled when its value, or an input the frame was opened with, doesn't fit the signature about to be saved: the next call like this one would be refused. That covers `--stub`, so a placeholder has the right type too. `%return --force` skips the check. A frame opened on a failure starts from the variables at the crash rather than from the call's arguments, so there only the value is checked.

    It is optional because Python's hints are often stricter than the code: a function marked `list[float]` usually works on a NumPy array, and this would refuse it. What counts as fitting is decided by `_type_mismatch`, which lets anything through that it can't judge. Exported code calls its helpers as plain Python, so those calls are not checked and cost nothing.

    It runs (`order = -2`) after `LinearFreshnessCB`, whose `--rerun` computes the value, and after `ArgPullCB`, which updates the signature.

    ### Output
    - `type[TypeCheckCB]` — the `TypeCheckCB` class.
    """
    order = -2

    @staticmethod
    def _misfit(values: dict[str, Any], hints: dict[str, tuple[str, Any]]) -> str | None:
        for name, value in values.items():
            text, hint = hints.get(name, ('', Any))
            if (why := _type_mismatch(value, hint, name)) is not None:
                return f"takes `{name}: {text}`, but {why}"
        return None

    def before_call(self, rt: Any, call: Any) -> None:
        if call.edit or not call.target.nb_path.is_file():
            return
        try:
            fn = _load_symbol(call.target, rt.root)
            given = inspect.signature(fn).bind(*call.args, **call.kwargs).arguments
        except Exception:  # the call itself is about to fail the same way, and says so better
            return
        if isinstance(fn, type):  # Cell 0 of a class isn't its constructor
            return
        sig, _ = _split_cell0(read_nb(call.target.nb_path))
        hints = _sig_hints(sig, [rt.ip.user_ns, getattr(inspect.unwrap(fn), '__globals__', {})])
        if (why := self._misfit(given, hints)) is not None:
            raise TypeError(f"`${call.call_name}` {why}")

    def before_return(self, rt: Any, frame: Any) -> None:
        if 'force' in frame.extra.get('flags', ()):
            return
        sig, _ = _split_cell0(frame.messages)
        hints = _sig_hints(sig or frame.sig, [rt.ip.user_ns])
        why = self._misfit({} if 'debug' in frame.extra else frame.inputs, hints)
        if why is None and 'return' in hints:
            text, hint = hints['return']
            if (bad := _type_mismatch(frame.return_value, hint, 'result')) is not None:
                why = f"says it returns `{text}`, but {bad}"
        if why is not None:
            raise self.CancelReturn(f"`%return` cancelled: {frame.call_name} {why}. Fix the value or the signature, then `%return` again (or `%return --force ...`).")

# Imported last, so that notebooks can call each other in any direction
from ..core._load_symbol import _load_symbol  # noqa: E402
from ..core._sig_hints import _sig_hints  # noqa: E402
from ..core._type_mismatch import _type_mismatch  # noqa: E402
from ..nb._split_cell0 import _split_cell0  # noqa: E402
from ..nb.read_nb import read_nb  # noqa: E402

__all__ = ['TypeCheckCB']
