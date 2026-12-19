# Auto-exported by litlib from litlib.callbacks.LinearFreshnessCB — do not edit by hand

from __future__ import annotations

import traceback
from collections import Counter
from typing import Any

from litlib.core.Callback import Callback

class LinearFreshnessCB(Callback):
    """
    Refuse a `%return` whose cells, read top to bottom, are not what actually ran.

    In SolveIt any cell can be edited and not rerun, run out of order, or never run at all, and `%return` would save — and export to `src/` — code that never produced the value being returned. So every code cell about to be saved must have run in this frame with its current code, and the latest runs must go top to bottom. Otherwise `%return` is cancelled with the first stale cell named and selected, and the frame stays open: run it and the cells below it, then `%return` again.

    Runs are logged in `after_cell` from IPython's own result — the source of each successful cell, with no call to the dialog — so they are matched to cells by their code. A cell that has not run with its current code may have been edited or never run; both read the same. Cells the notebook does not export are left out (SolveIt's skipped cells, the `%return` cell itself), and so are cells above the failing one in a frame `DebugUnfoldCB` opened, which ran to produce its crash-time variables.

    `%return --force value` skips the check. Outside SolveIt every cell of a frame is recorded as it runs, so a frame is in order by construction and nothing is checked. It runs early (`order = -10`), before the export is rendered.

    `%return --rerun value` makes the frame fresh instead, in SolveIt or not: the namespace goes back to just the frame's inputs (`ScopeStack.reset`, nothing copied), so values from deleted cells are gone and rebinding an input (`xs = [x - 1 for x in xs]`) cannot compound, and every code cell about to be saved runs again top to bottom. The `%return` line's value, evaluated last, is what returns. If a cell fails, `%return` is cancelled; in SolveIt that cell shows the error and is selected. A rerun never opens a frame: a `$` call that fails during it fails the rerun, with its own error. An input mutated in place (`xs.append(...)`) is not restored.

    ### Output
    - `type[LinearFreshnessCB]` — the `LinearFreshnessCB` class.
    """
    order = -10
    RERUN = '<litlib rerun>'

    def __init__(self) -> None:
        self._rerunning = False

    @staticmethod
    def _returns(text: str) -> bool:
        return any(d is not None and d.kind == 'return' for _, d in _scan_lines(text))

    @staticmethod
    def _checked(messages: list[dict]) -> list[tuple[int, int, str]]:
        cells, n = [], 0
        for i, m in enumerate(messages):
            if (m.get('msg_type') or 'code') != 'code':
                continue
            n += 1
            text = (m.get('content') or '').strip()
            if text and not m.get('skipped') and not LinearFreshnessCB._returns(text):
                cells.append((i, n, text))
        return cells

    def after_cell(self, rt: Any, result: Any) -> None:
        if rt.frames and result.success and (source := getattr(result.info, 'raw_cell', None)):
            rt.frames[-1].extra.setdefault('runs', []).append(source.strip())

    def before_enter(self, rt: Any, frame: Any) -> None:
        if self._rerunning:
            raise self.CancelEnter(f"`%return --rerun` never opens a frame (`${frame.call_name}`)")

    def after_enter(self, rt: Any, frame: Any) -> None:
        if 'debug' in frame.extra and 'focus' in frame.extra:
            frame.extra['runs'] = [text for _, _, text in self._checked(frame.messages[: frame.extra['focus']])]

    async def before_return(self, rt: Any, frame: Any) -> None:
        flags = frame.extra.get('flags', ())
        if 'rerun' in flags:
            await self._rerun(rt, frame)
        elif rt.bridge is not None and 'force' not in flags:
            await self._check(rt, frame)

    async def _check(self, rt: Any, frame: Any) -> None:
        runs, cells = frame.extra.get('runs', []), self._checked(frame.messages)
        need, seen, last, stale = Counter(text for _, _, text in cells), Counter(), (-1, 0), None
        for i, n, text in cells:
            times = [k for k, run in enumerate(runs) if run == text]
            left = need[text] - seen[text]
            seen[text] += 1
            if len(times) < left:
                stale = (i, f"cell {n} hasn't run with its current code")
            elif times[-left] < last[0]:
                stale = (i, f"cell {n} ran before cell {last[1]}")
            else:
                last = (times[-left], n)
                continue
            break
        if stale is not None:
            i, why = stale
            await rt.bridge.focus(frame.messages[i].get('id'))
            raise self.CancelReturn(f"`%return` cancelled: {why}. Run it and the cells below it, then `%return` again (or `%return --rerun ...`, or `%return --force ...`).")

    async def _rerun(self, rt: Any, frame: Any) -> None:
        rt.scopes.reset(frame.inputs)
        frame.extra['runs'], n = [], 0
        for m in frame.messages:
            if (m.get('msg_type') or 'code') != 'code':
                continue
            n += 1
            text = m.get('content') or ''
            if m.get('skipped') or not text.strip():
                continue
            lines, returns = [], False
            for line, d in _scan_lines(text):
                if d is not None and d.kind == 'return':
                    lines.append(f"{d.indent}{d.expr or 'None'}")
                    returns = True
                    break
                lines.append(line)
            self._rerunning = True
            try:
                value = await rt.run_source('\n'.join(lines), self.RERUN)
            except rt.Unfold:
                raise
            except Exception as exc:
                cause = exc.__context__ if isinstance(exc, self.CancelEnter) and exc.__context__ is not None else exc
                at = next((fs.lineno for fs in reversed(traceback.extract_tb(cause.__traceback__)) if fs.filename == self.RERUN), None)
                if rt.bridge is not None and m.get('id'):
                    shown = lines[at - 1].strip() if at and at <= len(lines) else ''
                    where = f"in ${frame.call_name} at cell {n}" + (f", line {at}" if at else '')
                    await rt.bridge.set_output(m['id'], [_error_output(cause, where, at, shown)])
                    await rt.bridge.focus(m['id'])
                raise self.CancelReturn(f"`%return --rerun` cancelled: cell {n} failed — {type(cause).__name__}: {cause}") from cause
            finally:
                self._rerunning = False
            if returns:
                frame.return_value = value
            else:
                frame.extra['runs'].append(text.strip())

# Imported last, so that notebooks can call each other in any direction
from ..syntax._scan_lines import _scan_lines  # noqa: E402
from ._error_output import _error_output  # noqa: E402

__all__ = ['LinearFreshnessCB']
