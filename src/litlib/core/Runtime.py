# Auto-exported by litlib from litlib.core.Runtime — do not edit by hand

from __future__ import annotations

import ast
import asyncio
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn

from litlib.core.Callback import Callback

class Runtime:
    """
    The small orchestrator behind `$` calls, `%return`, and `%revert`.

    `probs = $ml.softmax(logits)` reaches `call` as `__litlib__.call('ml.softmax', logits, ...)`. If the notebook exists, `call` runs its exported Python straight from `src/`. If it does not — or `$!` asks to edit it — `call` opens a `Frame`: it binds the inputs, isolates the namespace, and halts the calling cell. In SolveIt, a `Bridge` lays the frame out in the dialog (for `$!`, the saved cells including their `%return`); elsewhere each cell that then runs successfully is recorded into the frame, and `$!` starts from the saved cells minus their `%return`. `%return value` saves the frame's cells as a git-clean notebook (writing the inferred signature into Cell 0 when there is none), restores the parent namespace, and binds `probs`. `%revert` closes the frame without saving.

    Everything else is done by callbacks, fired at fixed points on the way (see `Callback`): exporting to `src/` and reloading is `AutoExportCB`. A `before_return` hook can cancel `%return`, which then leaves the frame open, so it is always safe to retry; an `after_return` hook may replace the frame's `return_value`, as a replayed calling cell does with its own result. `show_exception` is the shell's handler for the exceptions that halt a cell, and it adds a hint to a `NameError` for a name that exists only outside the open frame.

    ### Fields
    - `ip: Any` — the IPython shell.
    - `root: Path` — workspace root holding `notebooks/` and `src/`.
    - `bridge: Bridge | None` — the SolveIt dialog adapter, or `None` outside SolveIt.
    - `cbs: list[Callback]` — the callbacks, fired in `order`.
    - `frames: list[Frame]` — open frames, innermost last.
    - `scopes: ScopeStack` — the isolated namespaces matching `frames`.

    ### Output
    - `type[Runtime]` — the `Runtime` class.
    """
    class Unfold(Exception):
        """Halts the calling cell once a frame opens; its value arrives later, on `%return`."""

    def __init__(self, ip: Any, root_dir: Path | str, bridge: Any = None, cbs: Any = ()) -> None:
        self.ip = ip
        self.root = Path(root_dir).resolve()
        self.bridge = bridge
        self.cbs: list[Any] = list(cbs)
        self.frames: list[Any] = []
        self._cell: str | None = None
        self._tasks: set[Any] = set()
        self._closing: Any = None
        ip.user_ns['__litlib__'] = self
        self.scopes = ScopeStack(ip.user_ns)
        if str(self.root / 'src') not in sys.path:
            sys.path.insert(0, str(self.root / 'src'))

    def _hooks(self, event: str) -> list[Any]:
        cbs = sorted(self.cbs, key=lambda cb: getattr(cb, 'order', 0))
        return [hook for cb in cbs if (hook := getattr(cb, event, None)) is not None]

    def fire(self, event: str, ctx: Any) -> None:
        for hook in self._hooks(event):
            hook(self, ctx)

    async def afire(self, event: str, ctx: Any) -> None:
        for hook in self._hooks(event):
            if inspect.isawaitable(res := hook(self, ctx)):
                await res

    def transform(self, lines: list[str]) -> list[str]:
        return transform_source(''.join(lines)).splitlines(keepends=True)

    def pre_run_cell(self, info: Any) -> None:
        self._cell = info.raw_cell
        self.fire('before_cell', info)

    def post_run_cell(self, result: Any) -> None:
        if self.frames and self._cell is not None and result.success:
            self.frames[-1].messages.append({'msg_type': 'code', 'content': self._cell})
        self.fire('after_cell', result)
        if self._closing is not None:
            coro, self._closing = self._closing, None
            self._spawn(coro)
        elif self.frames and self.bridge is not None:
            self._spawn(self.bridge.indent())

    def _spawn(self, coro: Any) -> Any:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            asyncio.run(coro)
            return None
        self._tasks.add(task)
        task.add_done_callback(self._report)
        return task

    def _report(self, task: Any) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            print(f"litlib: SolveIt dialog update failed: {task.exception()!r}")

    def call(self, call_name: str, *args: Any, _assign: str | None = None, _arg_names: tuple[str, ...] = (), _edit: bool = False, **kwargs: Any) -> Any:
        target = resolve_path(call_name, self.root)
        ctx = Call(target.call_name, target, args, kwargs, edit=_edit, assign=_assign)
        try:
            self.fire('before_call', ctx)
        except Callback.ShortCircuit as sc:
            return sc.value
        if _edit or not target.nb_path.is_file():
            return self.enter(target, args=args, kwargs=kwargs, arg_names=_arg_names, assign=_assign)
        try:
            ctx.value = _load_symbol(target, self.root)(*args, **kwargs)
        except Exception as exc:
            ctx.exc = exc
            try:
                self.fire('on_error', ctx)
            except Callback.ShortCircuit as sc:
                return sc.value
            raise
        self.fire('after_call', ctx)
        return ctx.value

    def enter(self, target: Any, inputs: dict[str, Any] | None = None, *, args: tuple = (), kwargs: dict[str, Any] | None = None, arg_names: tuple[str, ...] = (), assign: str | None = None, extra: dict[str, Any] | None = None) -> NoReturn:
        old = read_nb(target.nb_path) if target.nb_path.is_file() else []
        messages = old if self.bridge is not None else [m for m in old if not m['content'].lstrip().startswith('%return')]
        sig, _ = _split_cell0(messages)
        if inputs is None or sig is None:
            inputs, sig = _bind_inputs(sig, args, kwargs or {}, arg_names) if inputs is None else (inputs, f"({', '.join(inputs)})")
        frame = Frame(target.call_name, target.nb_path, sig=sig, inputs=inputs, assign_target=assign, messages=messages, extra=dict(extra or {}))
        self.fire('before_enter', frame)
        self.frames.append(frame)
        self.scopes.push(inputs)
        if self.bridge is not None:
            self._spawn(self.bridge.open(frame, self._cell))
        self.fire('after_enter', frame)
        todo = f"{frame.extra['error']} — fix it" if 'error' in frame.extra else "build it in the next cells"
        raise self.Unfold(f"↳ {target.call_name}{sig}: {todo}, then `%return <value>` (or `%revert`)")

    async def _collect(self, frame: Any) -> tuple[list[dict[str, Any]], list[str]]:
        while pending := [t for t in self._tasks if not t.done()]:
            await asyncio.gather(*pending)
        if self.bridge is None:
            return [*frame.messages, {'msg_type': 'code', 'content': self._cell or '%return'}], []
        return await self.bridge.collect(frame, await self.bridge.current_id(self._cell))

    async def emit(self, value: Any = None, _flags: tuple[str, ...] = ()) -> Any:
        if not self.frames:
            raise RuntimeError("`%return` needs an open `$` frame")
        frame = self.frames[-1]
        messages, gone = await self._collect(frame)
        messages = _strip_flags(messages)
        frame.extra['flags'] = set(_flags)
        if _split_cell0(messages)[0] is None:
            head = f"`{frame.sig}`"
            if messages and messages[0].get('msg_type') == 'note':
                messages[0] = {**messages[0], 'content': f"{head}\n\n{messages[0]['content']}"}
            else:
                messages.insert(0, {'msg_type': 'note', 'content': head})
        prev, frame.messages, frame.return_value = frame.messages, messages, value
        try:
            await self.afire('before_return', frame)
        except Exception:
            frame.messages = prev
            raise
        save_nb(frame.messages, frame.nb_path)
        value = frame.return_value
        self.frames.pop()
        self.scopes.pop()
        self._cell = None
        try:
            await self.afire('after_return', frame)
        finally:
            value = frame.return_value
            if frame.assign_target:
                self.ip.user_ns[frame.assign_target] = value
            if self.bridge is not None:
                self._closing = self.bridge.close(frame, gone, value if frame.assign_target is None else None)
        return value

    async def revert(self) -> None:
        if not self.frames:
            raise RuntimeError("`%revert` needs an open `$` frame")
        frame = self.frames[-1]
        await self.afire('before_revert', frame)
        self.frames.pop()
        self.scopes.pop()
        _, gone = await self._collect(frame)
        self._cell = None
        if self.bridge is not None:
            self._closing = self.bridge.close(frame, gone)
        await self.afire('after_revert', frame)

    async def arg(self, name: str, annotation: str | None = None, default: str | None = None) -> None:
        if not self.frames:
            raise RuntimeError("`%arg` needs an open `$` frame")
        if not self._hooks('on_arg'):
            raise RuntimeError("`%arg` needs a callback that handles it, such as `ArgPullCB`")
        await self.afire('on_arg', SimpleNamespace(frame=self.frames[-1], name=name, annotation=annotation, default=default))

    async def run_source(self, source: str, filename: str = '<litlib>') -> Any:
        transform = getattr(self.ip, 'transform_cell', None)
        code = transform(source) if transform is not None else transform_source(source)
        tree = compile(code, filename, 'exec', ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
        result = None
        for node, mode in ((tree, 'exec'), (ast.Expression(last.value) if last else None, 'eval')):
            if node is not None:
                compiled = compile(node, filename, mode, ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
                result = eval(compiled, self.ip.user_ns)
                if compiled.co_flags & inspect.CO_COROUTINE:
                    result = await result
        return result if last is not None else None

    def show_exception(self, shell: Any, etype: type, value: BaseException, tb: Any, tb_offset: int | None = None) -> None:
        if isinstance(value, NameError):
            if (hint := self.scopes.hint(value)) and hint not in getattr(value, '__notes__', ()):
                value.add_note(hint)
            shell.showtraceback((etype, value, tb), tb_offset=tb_offset)
        elif not (etype is self.Unfold and self.bridge is not None):
            print(value)

# Imported last, so that notebooks can call each other in any direction
from ..nb._split_cell0 import _split_cell0  # noqa: E402
from ..nb._strip_flags import _strip_flags  # noqa: E402
from ..nb.read_nb import read_nb  # noqa: E402
from ..nb.save_nb import save_nb  # noqa: E402
from ..syntax.transform_source import transform_source  # noqa: E402
from .Call import Call  # noqa: E402
from .Frame import Frame  # noqa: E402
from .ScopeStack import ScopeStack  # noqa: E402
from ._bind_inputs import _bind_inputs  # noqa: E402
from ._load_symbol import _load_symbol  # noqa: E402
from .resolve_path import resolve_path  # noqa: E402

__all__ = ['Runtime']
