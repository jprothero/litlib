# Auto-exported by litlib from litlib.callbacks.HITLGateCB — do not edit by hand

from __future__ import annotations

from typing import Any

from litlib.core.Callback import Callback

class HITLGateCB(Callback):
    """
    In SolveIt, only a person opens, returns, reverts or adds inputs to a frame; the AI proposes those steps as cells for them to run.

    A frame is the person's workspace: opening one rearranges the dialog and the namespace, and `%return` saves and exports. SolveIt's AI runs code with its `exec` tool. That skips litlib's input transformer, so `$ml.f(x)` or `%return` written there is only a syntax error, but the plain Python behind them — `__litlib__.call('ml.f', x)`, `await __litlib__.emit(value)` — is one step away. Two things tell such a run from a person's: it fires no `pre_run_cell` / `post_run_cell` events, and while it runs, the message SolveIt is running is the `prompt`, not a code cell.

    So the gate tracks whether a cell is running (`before_cell` / `after_cell`). Opening a frame — a new notebook, `$!`, or `DebugUnfoldCB` unfolding a failure — is refused outside a cell; `before_enter` can't ask the dialog, so that is its only signal. `%return` (with `--rerun` too), `%revert` and `%arg` are refused if either signal says the AI is running: outside a cell, or with a `prompt` running. Each refusal says what to do instead, for the AI to read; for a failed `$` call it names the original error. `$` calls to notebooks that already exist run as usual, since that is only running exported code.

    Without a SolveIt dialog nothing is checked. In the cell that loads the extension, the gate has not seen that cell start, so it does not refuse anything there. It runs first (`order = -20`), so a refused `%return --rerun` reruns nothing.

    ### Output
    - `type[HITLGateCB]` — the `HITLGateCB` class.
    """
    order = -20
    ASK = "add it as a code cell and ask the person to run it"

    def __init__(self) -> None:
        self._in_cell: bool | None = None

    def before_cell(self, rt: Any, info: Any) -> None:
        self._in_cell = True

    def after_cell(self, rt: Any, result: Any) -> None:
        self._in_cell = False

    async def _refuse(self, rt: Any, what: str) -> None:
        if rt.bridge is None:
            return
        running = await rt.bridge.running() if self._in_cell is not False else None
        if self._in_cell is False or (running or {}).get('msg_type') == 'prompt':
            raise self.CancelReturn(f"{what} is for the person working in the frame: {self.ASK}")

    def before_enter(self, rt: Any, frame: Any) -> None:
        if rt.bridge is None or self._in_cell is not False:
            return
        if (debug := frame.extra.get('debug')) is not None:
            exc = debug[0]
            raise self.CancelEnter(f"`${frame.call_name}` failed ({type(exc).__name__}: {exc}); only a person opens it to debug: {self.ASK}")
        raise self.CancelEnter(f"`${frame.call_name}` would open a frame, which only a person does: {self.ASK}")

    async def before_return(self, rt: Any, frame: Any) -> None:
        await self._refuse(rt, "`%return`")

    async def before_revert(self, rt: Any, frame: Any) -> None:
        await self._refuse(rt, "`%revert`")

    async def on_arg(self, rt: Any, ctx: Any) -> None:
        await self._refuse(rt, "`%arg`")

__all__ = ['HITLGateCB']
