# Auto-exported by litlib from litlib.core.Bridge — do not edit by hand

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
from typing import Any

_DIRECTIVE = re.compile(r'^\s*%(return|revert)\b', re.M)
_FLAGS = ('output', 'exported', 'skipped', 'i_collapsed', 'o_collapsed', 'heading_collapsed', 'pinned')
_FOCUS_JS = '''
const id = %s, edit = %s;
const pick = (el) => {
  try { exitEditMode(); } catch (e) {}
  document.activeElement?.blur?.();
  selectMsg($(el), {centered: true});
};
let tries = 45;
const go = () => {
  const el = document.getElementById(id);
  if (!el) { if (tries-- > 0) requestAnimationFrame(go); return; }
  pick(el);
  if (edit) setTimeout(() => {
    const cur = document.getElementById(id);
    if (!cur) return;
    pick(cur);
    document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true}));
  }, 80);
};
go();
'''

class Bridge:
    """
    The thin adapter between `Runtime` and a SolveIt dialog (`dialoghelper.core`).

    In SolveIt a frame lives in the dialog itself, between two bookend notes placed under the calling cell: `#### ↳ $ml.softmax(logits)` and `#### ↰ $ml.softmax(logits)`. `open` inserts them, with the notebook's saved cells in between for `$!` (its `%return` cell included, so running it returns again), or one blank code cell to type into for a new notebook. The signature is shown once, in `↳`, and can be edited there: Cell 0 appears without it, or not at all when there is nothing else in it, and `%return` writes it back. `collect` reads the frame back for `%return`, the signature in `↳` included (`read_sig`): every cell from `↳` down to the cell that ran `%return`, including cells typed below `↰` in SolveIt's bottom input box. `close` then folds the frame away and shows a bare call's result under the calling cell — or the outputs a callback left in `frame.extra['caller_output']`, such as a replayed calling cell's. A frame whose `%return` handed over to a new frame (`frame.extra['handed_off']`) only folds away: the calling cell and the focus belong to the new frame.

    Everything from `↳` to `↰` is indented, nested frames further than the one around them. `indent` draws that for the frames that are open now. `Runtime` calls it again after each cell, because a browser refresh loses it.

    `focus` moves SolveIt's selection: into the frame's first code cell (or the cell named by `frame.extra['focus']`, such as a failing one), in edit mode, once it opens; and onto the cell below the caller once it folds away. `open` finishes by clearing the calling cell's output, the empty error box SolveIt attaches to a halted cell.

    `running` is the message SolveIt is running now (`read_msg(0, relative=True)`), or `None`. `set_output` replaces a cell's outputs (a list of Jupyter output dicts; empty clears them); `find` and `set_content` read and replace one message; `read_sig` takes over a signature edited by hand in `↳`, and `retitle` rewrites both bookends after the frame's signature changed. A signature that isn't valid Python is taken over too: exporting refuses it and says why, and the frame stays open.

    `dialoghelper`'s functions are async in SolveIt. Each result is awaited only when it is awaitable, so a plain synchronous stand-in works too.

    ### Fields
    - `dh: Any` — the `dialoghelper.core` module, or any object with the same functions.

    ### Output
    - `type[Bridge]` — the `Bridge` class.
    """
    def __init__(self, dh: Any) -> None:
        self.dh = dh
        self.frames: list[Any] = []

    async def _call(self, fn: str, *args: Any, **kwargs: Any) -> Any:
        res = getattr(self.dh, fn)(*args, **kwargs)
        return await res if inspect.isawaitable(res) else res

    async def msgs(self) -> list[dict[str, Any]]:
        return list(await self._call('find_msgs', include_output=True, include_meta=True, include_skipped=True) or [])

    async def current_id(self, source: str | None = None) -> str | None:
        msg = await self.running()
        if msg and msg.get('id') and (source is None or msg.get('content') == source):
            return str(msg['id'])
        msgs = await self.msgs()
        same = [m for m in msgs if m.get('content') == source]
        return str((same or msgs)[-1]['id']) if msgs else None

    async def running(self) -> dict[str, Any] | None:
        try:
            return await self._call('read_msg', 0, relative=True)
        except Exception:
            return None

    async def _add(self, msg: dict[str, Any], after: str | None) -> str:
        flags = {k: msg[k] for k in _FLAGS if msg.get(k)}
        return str(await self._call('add_msg', msg.get('content') or '', msg_type=msg.get('msg_type') or 'code', msgid=after, position='after', **flags))

    async def open(self, frame: Any, source: str | None = None) -> None:
        frame.extra['seen'] = {str(m.get('id')) for m in await self.msgs()}
        frame.caller_msgid = frame.caller_msgid or await self.current_id(source)
        frame.header_msgid = await self._add({'msg_type': 'note', 'content': f"#### ↳ {self._title(frame)}"}, frame.caller_msgid)
        frame.footer_msgid = await self._add({'msg_type': 'note', 'content': f"#### ↰ {self._title(frame)}"}, frame.header_msgid)
        self.frames.append(frame)
        await self.indent()
        sig, doc = _split_cell0(frame.messages)
        shown = list(frame.messages)
        if sig is not None:
            shown[:1] = [{**shown[0], 'content': doc}] if doc else []
        skip = len(frame.messages) - len(shown)
        anchor, added = frame.header_msgid, []
        for msg in shown or [{'msg_type': 'code', 'content': ''}]:
            anchor = await self._add(msg, anchor)
            added.append((anchor, (msg.get('msg_type') or 'code') == 'code'))
        if sig is not None:
            body_note = len(frame.messages) > 1 and frame.messages[1].get('msg_type') == 'note'
            frame.extra['notes'] = (added[0][0] if doc else None, added[1 - skip][0] if body_note else None)
        target = added[frame.extra['focus'] - skip][0] if 'focus' in frame.extra else next((mid for mid, is_code in added if is_code), anchor)
        await self.focus(target, edit=True)
        if frame.caller_msgid:
            await self.set_output(frame.caller_msgid, [])

    async def collect(self, frame: Any, end_id: str | None) -> tuple[list[dict[str, Any]], list[str]]:
        msgs = await self.msgs()
        ids = [str(m.get('id')) for m in msgs]
        start, footer = ids.index(frame.header_msgid), ids.index(frame.footer_msgid)
        await self.read_sig(frame, msgs[start])
        stop = ids.index(end_id) if end_id in ids[start:] else footer
        if stop > footer and not _DIRECTIVE.search(msgs[stop].get('content') or ''):
            stop = footer
        seen = frame.extra.get('seen', set())
        blank = [m.get('msg_type') == 'code' and not (m.get('content') or '').strip() for m in msgs]
        span = [i for i in range(start, max(stop, footer) + 1) if i <= footer or ids[i] not in seen]
        stale = [i != stop and (m.get('content') or '').lstrip().startswith('%return') for i, m in enumerate(msgs)]
        saved = [msgs[i] for i in span if start < i <= stop and i != footer and not blank[i] and not stale[i]]
        cell0, body_note = frame.extra.get('notes', (None, None))
        saved.sort(key=lambda m: str(m.get('id')) != cell0)  # Cell 0 stays on top, whatever was typed above it
        if saved and str(saved[0].get('id')) == body_note:  # a note of its own, not Cell 0's text
            saved.insert(0, {'msg_type': 'note', 'content': f"`{frame.sig}`"})
        gone = [ids[i] for i in span]
        return saved, gone

    async def close(self, frame: Any, gone: list[str], shown: Any = None) -> None:
        await asyncio.sleep(0.05)
        self.frames = [f for f in self.frames if f is not frame]
        await self._call('del_msgs', ','.join(gone))
        await self.indent()
        if frame.extra.get('handed_off'):
            return
        outputs = frame.extra.get('caller_output')
        if outputs is None:
            outputs = [] if shown is None else [{'output_type': 'execute_result', 'data': {'text/plain': repr(shown)}, 'metadata': {}, 'execution_count': None}]
        if frame.caller_msgid:
            await self.set_output(frame.caller_msgid, outputs)
        ids = [str(m.get('id')) for m in await self.msgs()]
        if frame.caller_msgid in ids:
            await self.focus(ids[min(ids.index(frame.caller_msgid) + 1, len(ids) - 1)])

    @staticmethod
    def _title(frame: Any) -> str:
        return f"`${frame.call_name}{frame.sig}`"

    async def read_sig(self, frame: Any, header: dict[str, Any] | None = None) -> None:
        header = header or await self.find(frame.header_msgid) or {}
        text = header.get('content') or ''
        if text == f"#### ↳ {self._title(frame)}":
            return
        edited = re.search(re.escape('$' + frame.call_name) + r'\s*(\([^`\n]*)', text)
        if edited is not None:
            frame.sig = edited[1].strip()
            await self.retitle(frame)

    async def retitle(self, frame: Any) -> None:
        for mid, arrow in ((frame.header_msgid, '↳'), (frame.footer_msgid, '↰')):
            if mid:
                await self._call('update_msg', id=mid, content=f"#### {arrow} {self._title(frame)}")

    async def find(self, mid: str) -> dict[str, Any] | None:
        return next((m for m in await self.msgs() if str(m.get('id')) == mid), None)

    async def set_content(self, mid: str, content: str) -> None:
        await self._call('update_msg', id=mid, content=content)

    async def set_output(self, mid: str, outputs: list[dict[str, Any]]) -> None:
        await self._call('update_msg', id=mid, output=json.dumps(outputs) if outputs else '')

    @staticmethod
    def _dom_id(mid: str) -> str:
        return mid if mid.startswith('_') else f"_{mid}"

    async def indent(self) -> None:
        if hasattr(self.dh, 'browser'):
            pairs = [[self._dom_id(f.header_msgid), self._dom_id(f.footer_msgid)] for f in self.frames]
            with contextlib.suppress(Exception):  # only looks: it must not keep a frame from opening or closing
                await self._call('browser', _indent_js(pairs), wait=False)

    async def focus(self, mid: str | None, edit: bool = False) -> None:
        if mid and hasattr(self.dh, 'browser'):
            await self._call('browser', _FOCUS_JS % (json.dumps(self._dom_id(mid)), 'true' if edit else 'false'), wait=False)

# Imported last, so that notebooks can call each other in any direction
from ..nb._split_cell0 import _split_cell0  # noqa: E402
from ._indent_js import _indent_js  # noqa: E402

__all__ = ['Bridge']
