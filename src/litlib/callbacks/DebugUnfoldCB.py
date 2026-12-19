# Auto-exported by litlib from litlib.callbacks.DebugUnfoldCB — do not edit by hand

from __future__ import annotations

import contextlib
import io
import json
import traceback
from typing import Any

from litlib.core.Callback import Callback

class DebugUnfoldCB(Callback):
    """
    When a `$` call fails, open the notebook where it really failed, inline, with everything it had at the crash — like `%debug`, but you fix it in place.

    `on_error` finds the deepest notebook frame in the traceback, which may be a notebook several calls down. It opens a frame on that notebook through `rt.enter`, seeded with the crash-time variables, so the failing line can be rerun and fixed straight away. `before_enter` then marks the failing cell: in SolveIt it carries the coloured traceback and gets the focus; elsewhere the banner names the cell and the error.

    A failure in the called notebook itself binds on `%return`, as if the call had succeeded (`probs = $ml.lse(xs)` binds `probs`). A failure deeper down opens the inner notebook, whose return value is not the caller's: once it returns, `after_return` re-runs the whole calling cell with the fix in place, so `r = $ml.outer(0)` binds `r` and `print($ml.outer(0))` prints. In SolveIt, what the re-run prints and returns lands under the calling cell. Statements before the failing call run a second time, so a calling cell that is not safe to repeat (`counter += 1`) needs care.

    The re-run goes through IPython's own input transformers and is compiled with top-level `await` allowed, since it never passes through a cell execution. If it fails in yet another notebook, that notebook opens in turn, under the same calling cell, and the frame just returned folds away quietly (`handed_off`) without taking the focus; fix and return until the re-run succeeds. Any other failure of the re-run is shown under the calling cell in SolveIt, and raised as usual elsewhere.

    It runs late (`order = 100`), so a callback that recovers with `ShortCircuit` gets its turn first. An error with no notebook frame — a wrong argument count, say — is left to raise as usual.

    ### Output
    - `type[DebugUnfoldCB]` — the `DebugUnfoldCB` class.
    """
    order = 100
    REPLAY = '<litlib replay>'

    def __init__(self) -> None:
        self._replaying: tuple[str, str | None] | None = None

    def on_error(self, rt: Any, call: Any) -> None:
        if (site := _crash_site(call.exc, rt.root)) is None:
            return
        call_name, line, names = site
        target = resolve_path(call_name, rt.root)
        if not target.nb_path.is_file():
            return
        extra, assign = {'debug': (call.exc, line)}, None
        if self._replaying is None and call_name == call.call_name:
            assign = call.assign
        elif replay := self._replaying or ((rt._cell, None) if rt._cell else None):
            extra['replay'] = replay
        rt.enter(target, inputs=names, assign=assign, extra=extra)

    def before_enter(self, rt: Any, frame: Any) -> None:
        if (debug := frame.extra.get('debug')) is None:
            return
        if (replay := frame.extra.get('replay')) is not None and replay[1]:
            frame.caller_msgid = replay[1]
        exc, line = debug
        where = ''
        if (at := _locate_line(frame.messages, line)) is not None:
            i, n = at
            cell = sum((m.get('msg_type') or 'code') == 'code' for m in frame.messages[: i + 1])
            where = f" at cell {cell}, line {n}"
            shown = frame.messages[i]['content'].splitlines()[n - 1].strip()
            output = _error_output(exc, f"in ${frame.call_name}{where}", n, shown)
            frame.messages[i] = {**frame.messages[i], 'output': json.dumps([output])}
            frame.extra['focus'] = i
        frame.extra['error'] = f"failed{where} — {type(exc).__name__}: {exc}"

    async def after_return(self, rt: Any, frame: Any) -> None:
        if (replay := frame.extra.get('replay')) is None:
            return
        source, outputs, printed = replay[0], [], io.StringIO()
        self._replaying = (source, frame.caller_msgid or replay[1])
        try:
            with contextlib.redirect_stdout(printed) if rt.bridge is not None else contextlib.nullcontext():
                frame.return_value = await rt.run_source(source, self.REPLAY)
        except rt.Unfold:
            frame.extra['handed_off'] = True
            raise
        except Exception as exc:
            if rt.bridge is None:
                raise
            frame.return_value = None
            lines = source.splitlines()
            n = next((fs.lineno for fs in reversed(traceback.extract_tb(exc.__traceback__)) if fs.filename == self.REPLAY), None)
            line = lines[n - 1].strip() if n and n <= len(lines) else ''
            outputs.append(_error_output(exc, 'in the calling cell' + (f", line {n}" if n else ''), n, line))
        finally:
            self._replaying = None
        if printed.getvalue():
            outputs.insert(0, {'output_type': 'stream', 'name': 'stdout', 'text': printed.getvalue()})
        if frame.return_value is not None:
            outputs.append({'output_type': 'execute_result', 'data': {'text/plain': repr(frame.return_value)}, 'metadata': {}, 'execution_count': None})
        frame.extra['caller_output'] = outputs

# Imported last, so that notebooks can call each other in any direction
from ..core._crash_site import _crash_site  # noqa: E402
from ..core.resolve_path import resolve_path  # noqa: E402
from ..nb._locate_line import _locate_line  # noqa: E402
from ._error_output import _error_output  # noqa: E402

__all__ = ['DebugUnfoldCB']
