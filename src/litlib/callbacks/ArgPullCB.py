# Auto-exported by litlib from litlib.callbacks.ArgPullCB — do not edit by hand

from __future__ import annotations

import ast
from typing import Any

from litlib.core.Callback import Callback

class ArgPullCB(Callback):
    """
    `%arg secret` adds an input to the frame you are in, so a value from the calling cell can be pulled in without starting over.

    Halfway through building `$ml.scale(logits)` it turns out to need `secret`. `%arg secret` takes it from the scope the frame was opened from — the same object, nothing copied — binds it in the frame, makes it an input (so `%return --rerun` keeps it) and adds it to the signature, retitling the `↳` / `↰` bookends in SolveIt. Changes made by hand in `↳` are kept; taking an input out there again undoes its `%arg`, once the `%arg` line is gone too. `%arg temp: float = 1.0` gives a type and a default, used when the calling scope has no `temp`. Running an `%arg` line again — by hand, or in a rerun — changes nothing new, and naming an input the frame already had only updates its type or default.

    On `%return` the `%arg` lines are taken out of the saved cells (a cell left empty is dropped) and Cell 0's signature is brought up to date. After the save, the calling cell's `$` call is patched to pass what was pulled from the calling scope (`$ml.scale(logits, secret=secret)`) in SolveIt; outside SolveIt the new call is printed, since the calling cell can't be edited. A default needs no patch. `%revert` changes nothing.

    Only the calling cell is patched. If the notebook already existed and gained an input without a default, other calls to it must now pass it, and `%return` says so.

    It runs at `order = -5`: after the freshness check has seen the cells as they ran, before the export is rendered.

    ### Output
    - `type[ArgPullCB]` — the `ArgPullCB` class.
    """
    order = -5

    def after_enter(self, rt: Any, frame: Any) -> None:
        frame.extra['existed'] = frame.nb_path.is_file()

    async def on_arg(self, rt: Any, ctx: Any) -> None:
        frame, name = ctx.frame, ctx.name
        if rt.bridge is not None:
            await rt.bridge.read_sig(frame)
        added = frame.extra.setdefault('args', {})
        frame.extra['arg_used'] = True
        if name in added or name not in frame.inputs:
            found, value = rt.scopes.outer(name)
            if not found and ctx.default is None:
                raise NameError(f"`{name}` isn't defined where `${frame.call_name}` was called: give it a default (`%arg {name} = ...`)", name=name)
            if not found:
                value = eval(ctx.default, rt.ip.user_ns)
            added[name] = {'pulled': found, 'required': ctx.default is None}
            frame.inputs[name] = rt.ip.user_ns[name] = value
        frame.sig = _add_param(frame.sig, name, ctx.annotation, ctx.default)
        if rt.bridge is not None:
            await rt.bridge.retitle(frame)

    def before_return(self, rt: Any, frame: Any) -> None:
        if not frame.extra.get('arg_used'):
            return
        messages = []
        for m in frame.messages:
            text = m.get('content') or ''
            if (m.get('msg_type') or 'code') == 'code' and '%arg' in text:
                lines = [line for line, d in _scan_lines(text) if d is None or d.kind != 'arg']
                if not '\n'.join(lines).strip():
                    continue
                m = {**m, 'content': '\n'.join(lines)}
            messages.append(m)
        sig, _ = _split_cell0(messages)
        if sig is not None and sig != frame.sig:
            rest = messages[0]['content'].strip().partition('\n')[2]
            messages[0] = {**messages[0], 'content': f"`{frame.sig}`" + (f"\n{rest}" if rest else '')}
        frame.messages = messages

    async def after_return(self, rt: Any, frame: Any) -> None:
        params = {a.arg for a in ast.walk(ast.parse(f"def _f{frame.sig}: pass")) if isinstance(a, ast.arg)}
        added = {name: how for name, how in frame.extra.get('args', {}).items() if name in params}
        pulled = [name for name, how in added.items() if how['pulled']]
        if pulled:
            caller = await rt.bridge.find(frame.caller_msgid) if rt.bridge is not None and frame.caller_msgid else None
            source = (caller or {}).get('content') or ''
            if caller is not None and (patched := _add_call_kwargs(source, frame.call_name, pulled)) != source:
                await rt.bridge.set_content(frame.caller_msgid, patched)
            else:
                print(f"litlib: ${frame.call_name} now takes {', '.join(f'`{n}`' for n in pulled)}; call it as `${frame.call_name}(..., {', '.join(f'{n}={n}' for n in pulled)})`")
        if frame.extra.get('existed') and (required := [name for name, how in added.items() if how['required']]):
            print(f"litlib: other calls to ${frame.call_name} must now pass {', '.join(f'`{n}`' for n in required)}")

# Imported last, so that notebooks can call each other in any direction
from ..nb._split_cell0 import _split_cell0  # noqa: E402
from ..syntax._add_call_kwargs import _add_call_kwargs  # noqa: E402
from ..syntax._add_param import _add_param  # noqa: E402
from ..syntax._scan_lines import _scan_lines  # noqa: E402

__all__ = ['ArgPullCB']
