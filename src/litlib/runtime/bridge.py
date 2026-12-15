# Auto-exported by litlib from notebooks/litlib/runtime/bridge.ipynb — do not edit by hand

"""SolveIt `DialogHelperBridge`, `ActiveFrame`, `_LitlibCard`, `_LitlibAnswer`, and async/AST frame helpers."""

from __future__ import annotations

from ..transform.rewriter import transform_source

import ast
import asyncio
import html
import inspect
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_IPYTHON_HISTORY_RE = re.compile(r"^(_i?\d*|__|___|In|Out)$")

_COMPLETER_DOLLAR_RE = re.compile(r"\$!?(\.+[A-Za-z0-9_.]*|[A-Za-z_][A-Za-z0-9_.]*)?$")

def _is_ipython_internal_key(key: str) -> bool:
    if _IPYTHON_HISTORY_RE.match(key):
        return True
    return key in {
        "__builtins__",
        "__name__",
        "__doc__",
        "__package__",
        "__loader__",
        "__spec__",
        "get_ipython",
        "exit",
        "quit",
        "open",
        "_ih",
        "_oh",
        "_dh",
        "__litlib__",
        "litlib_search",
        "litlib_read",
        "litlib_extract",
    }

class _LitlibPause(Exception):
    """Silent cell-halt signal handled via `ip.set_custom_exc` so remaining lines in a multi-`$` cell don't run while unfolding."""

def _is_litlib_call_node(node: ast.AST) -> bool:
    if isinstance(node, ast.Await):
        node = node.value
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "__litlib__"
        and node.func.attr in ("call", "acall")
    )

def _is_direct_return_call(caller_source: str | None) -> bool:
    """Return True if `caller_source` is strictly a single `%return $foo(...)` or `%return $!foo(...)` cell."""
    if not caller_source or not caller_source.strip():
        return False
    try:
        rewritten = transform_source(caller_source)
        tree = ast.parse(rewritten)
    except SyntaxError:
        return False
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Expr):
        return False
    emit_node = tree.body[0].value
    if not (
        isinstance(emit_node, ast.Call)
        and isinstance(emit_node.func, ast.Attribute)
        and isinstance(emit_node.func.value, ast.Name)
        and emit_node.func.value.id == "__litlib__"
        and emit_node.func.attr in ("emit", "aemit")
        and len(emit_node.args) == 1
    ):
        return False
    arg0 = emit_node.args[0]
    if not _is_litlib_call_node(arg0):
        return False
    inner = arg0.value if isinstance(arg0, ast.Await) else arg0
    assert isinstance(inner, ast.Call)
    for child in (*inner.args, *(kw.value for kw in inner.keywords)):
        for sub in ast.walk(child):
            if _is_litlib_call_node(sub):
                return False
    return True

def _needs_caller_replay(caller_source: str | None) -> bool:
    """Return True if the caller cell has work remaining after the first `$` call (multi-`$`, trailing code, or nested `$`).

    Cells whose only `$` call is the final statement (e.g. `xs = [1, 2, 3]\\nscaled = $scale(xs, factor=2)`)
    already executed their setup lines before unfolding, so `%return` binds `scaled` directly without replaying!
    """
    if not caller_source or not caller_source.strip():
        return False
    try:
        rewritten = transform_source(caller_source)
        tree = ast.parse(rewritten)
    except SyntaxError:
        return True
    if not tree.body:
        return False
    # Any `$` call in earlier statements means multiple `$` calls -> replay needed
    for earlier in tree.body[:-1]:
        for sub in ast.walk(earlier):
            if _is_litlib_call_node(sub):
                return True
    stmt = tree.body[-1]
    call_expr: ast.AST | None = None
    if isinstance(stmt, ast.Expr):
        call_expr = stmt.value
    elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        call_expr = stmt.value
    else:
        return True
    if not _is_litlib_call_node(call_expr):
        return True
    # Any second `$` call inside arguments (e.g. `$step2($step1(x))`) requires replay!
    inner = call_expr.value if isinstance(call_expr, ast.Await) else call_expr
    assert isinstance(inner, ast.Call)
    for child in (*inner.args, *(kw.value for kw in inner.keywords)):
        for sub in ast.walk(child):
            if _is_litlib_call_node(sub):
                return True
    return False

class _LitlibPendingUnfold(Exception):
    """Raised by sync `call()` so top-level `acall()` unfolds `$call_name` inline without blocking the kernel loop."""

    def __init__(
        self,
        call_name: str,
        nb_path: Path,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        exc: BaseException | None = None,
        *,
        is_edit: bool = False,
        top: bool = True,
        arg_names: tuple[str, ...] = (),
        kw_literals: tuple[str, ...] = (),
        arg_types: tuple[str, ...] = (),
        kw_types: dict[str, str] | None = None,
        return_type: str | None = None,
        tb: str = "",
        error_cell_idx: int | None = None,
        crash_locals: dict[str, Any] | None = None,
    ) -> None:
        why = f" after {type(exc).__name__}: {exc}" if exc is not None else ""
        super().__init__(f"${call_name} needs an inline unfold{why}; run it from a top-level cell")
        self.call_name, self.nb_path, self.args, self.kwargs, self.exc = call_name, nb_path, args, kwargs, exc
        self.is_edit, self.top, self.arg_names, self.kw_literals, self.tb = is_edit, top, arg_names, kw_literals, tb
        self.arg_types = arg_types
        self.kw_types = dict(kw_types) if kw_types else {}
        self.return_type = return_type
        self.error_cell_idx = error_cell_idx
        self.crash_locals = dict(crash_locals) if crash_locals else None

def _run_now(coro: Any) -> Any:
    """Run `coro` from sync code when no event loop is running here; otherwise refuse rather than deadlock."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise RuntimeError("litlib: an event loop is running; use the awaited top-level form (`%return`, `%revert`)")

class _LitlibCard:
    """Compact inline HTML banner returned when entering/exiting an inline frame."""

    def __init__(self, title: str, detail: str = "", *, tone: str = "indigo", traceback_text: str = "", attached_to_cell: bool = False) -> None:
        self.title = title
        self.detail = detail
        self.tone = tone
        self.traceback_text = traceback_text
        self.attached_to_cell = attached_to_cell

    def __repr__(self) -> str:
        base = f"{self.title}" + (f" — {self.detail}" if self.detail else "")
        return f"{base}\n{self.traceback_text}" if self.traceback_text else base

    def _repr_html_(self) -> str:
        accents = {
            "indigo": ("#2563eb", "#f8fafc", "#1e293b"),
            "emerald": ("#059669", "#f0fdf4", "#065f46"),
            "rose": ("#dc2626", "#fef2f2", "#991b1b"),
            "amber": ("#d97706", "#fffbeb", "#92400e"),
        }
        accent, bg, fg = accents.get(self.tone, accents["indigo"])
        det = f'<div style="margin-top:2px;font-size:12px;color:#475569;">{html.escape(self.detail)}</div>' if self.detail else ""
        tb_html = (
            f'<pre style="margin:6px 0 0;padding:6px 8px;font-size:11.5px;line-height:1.4;'
            'background:rgba(15,23,42,0.04);border-radius:4px;overflow-x:auto;white-space:pre-wrap;'
            'font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">'
            f"{html.escape(self.traceback_text.rstrip())}</pre>"
            if self.traceback_text
            else ""
        )
        return (
            f'<div style="border-left:3px solid {accent};background:{bg};color:{fg};'
            'border-radius:4px;padding:7px 11px;font-family:inherit;font-size:13px;">'
            f'<strong style="font-weight:600;">{html.escape(self.title)}</strong>{det}{tb_html}</div>'
        )

class DialogHelperBridge:
    """Thin adapter around SolveIt's `dialoghelper.core` (easily mocked in unit tests)."""

    def __init__(self, module: Any | None = None) -> None:
        self._msgid_override: str | None = None
        if module is False:
            self._dh = None
        elif module is not None:
            self._dh = module
        else:
            try:
                import dialoghelper.core as dhc  # type: ignore[import-not-found]

                self._dh = dhc
            except Exception:
                self._dh = None

    @property
    def available(self) -> bool:
        return self._dh is not None

    async def _acall(self, fn_name: str, *args: Any, **kwargs: Any) -> Any:
        """Call `dialoghelper.core.<fn_name>`, awaiting it on the current loop when it is `async def` (sync mocks pass through)."""
        res = getattr(self._dh, fn_name)(*args, **kwargs)
        return await res if inspect.isawaitable(res) else res

    _KEY_TRACKER_JS = r"""
        if (!window.__litlibKeyTrackInstalled) {
            window.__litlibKeyTrackInstalled = true;
            window.__litlibLastRunKey = {shift: true, ctrl: false, ts: 0};
            window.__litlibFrameRunInPlace = {};
            document.addEventListener("keydown", (e) => {
                if (e.key === "Enter" && (e.shiftKey || e.ctrlKey || e.metaKey || e.altKey)) {
                    window.__litlibLastRunKey = {
                        shift: !!e.shiftKey,
                        ctrl: !!(e.ctrlKey || e.metaKey),
                        ts: Date.now(),
                    };
                }
            }, true);
        }
    """

    async def install_key_tracker(self) -> None:
        """Install the idempotent Enter-modifier tracker in SolveIt's tab so the very first `$` call is tracked."""
        if not hasattr(self._dh, "browser"):
            return
        await self._acall("browser", self._KEY_TRACKER_JS, wait=False)

    async def focus_cell(
        self,
        mid: str,
        *,
        edit: bool = True,
        wait_for_mid: str | None = None,
        scroll_top_mid: str | None = None,
        stay_mid: str | None = None,
        frame_id: str | None = None,
        record_frame_key: bool = False,
    ) -> None:
        """Select/focus a SolveIt message cell.

        - `wait_for_mid`: wait until this message (e.g. last inserted `%return`) is also in the DOM.
        - `scroll_top_mid`: align this message (e.g. `$` caller) to the top only if needed.
        - `record_frame_key`: snapshot whether the `$` caller was invoked with Ctrl/Cmd+Enter (run-in-place).
        - `stay_mid`: on `%return`, focus `stay_mid` if the original `$` call was run-in-place, else advance to `mid`.
        """
        if not hasattr(self._dh, "browser"):
            return
        js = self._KEY_TRACKER_JS + (
            r"""
        const frameId = %s;
        const recordFrameKey = %s;
        const lastKey = window.__litlibLastRunKey || {};
        if (recordFrameKey && frameId) {
            window.__litlibFrameRunInPlace[frameId] = !!(
                lastKey.ctrl && !lastKey.shift && (Date.now() - (lastKey.ts || 0) < 15000)
            );
        }
        const defaultId = "_" + %s;
        const stayId = %s ? ("_" + %s) : null;
        let ranInPlace = false;
        if (stayId && frameId && window.__litlibFrameRunInPlace) {
            ranInPlace = !!window.__litlibFrameRunInPlace[frameId];
            delete window.__litlibFrameRunInPlace[frameId];
        } else if (!recordFrameKey && frameId && window.__litlibFrameRunInPlace) {
            delete window.__litlibFrameRunInPlace[frameId];
        }
        const id = ranInPlace ? stayId : defaultId;
        const wantEdit = %s;
        const waitId = %s ? ("_" + %s) : null;
        const topId = %s ? ("_" + %s) : null;
        let retries = 45;
        function alignTopIfNeeded() {
            if (!topId) return;
            const topEl = document.getElementById(topId);
            const endEl = waitId ? document.getElementById(waitId) : document.getElementById(id);
            if (!topEl) return;
            const topRect = topEl.getBoundingClientRect();
            const endRect = (endEl || topEl).getBoundingClientRect();
            const vh = window.innerHeight || document.documentElement.clientHeight;
            const alreadyVisible = topRect.top >= 56 && endRect.bottom <= vh - 16;
            const alreadyAtTop = topRect.top >= 56 && topRect.top <= 88;
            if (alreadyVisible || alreadyAtTop) return;
            const prevMargin = topEl.style.scrollMarginTop;
            topEl.style.scrollMarginTop = "64px";
            topEl.scrollIntoView({block: "start", behavior: "auto"});
            topEl.style.scrollMarginTop = prevMargin;
        }
        function _isEmptyComposerFocus() {
            const ae = document.activeElement;
            if (!ae || ae === document.body) return true;
            if (ae.closest && ae.closest(".ace_editor")) {
                try {
                    const ed = window.ace && ace.edit(ae.closest(".ace_editor"));
                    return !ed || !ed.getValue();
                } catch (e) {}
            }
            if ("value" in ae) return !(ae.value || "").length;
            return true;
        }
        function _hasVisibleEditor(el) {
            const nodes = el.querySelectorAll(".ace_editor, textarea, .cm-content, [contenteditable='true']");
            for (const n of nodes) {
                const r = n.getBoundingClientRect();
                if (r.width > 0 && r.height > 0 && n.offsetParent !== null) return true;
            }
            return false;
        }
        function _focusEditorInside(el) {
            const aceRoot = el.querySelector(".ace_editor");
            if (aceRoot && window.ace) {
                const r = aceRoot.getBoundingClientRect();
                if (r.width > 0 && r.height > 0) {
                    try { ace.edit(aceRoot).focus(); } catch (e) {}
                }
            }
            if (!el.contains(document.activeElement)) {
                const nodes = el.querySelectorAll(".ace_text-input, textarea, .cm-content, [contenteditable='true']");
                for (const inp of nodes) {
                    const r = inp.getBoundingClientRect();
                    if ((r.width > 0 || r.height > 0 || inp.classList.contains("ace_text-input")) && typeof inp.focus === "function") {
                        inp.focus();
                        if (el.contains(document.activeElement)) break;
                    }
                }
            }
            return el.contains(document.activeElement);
        }
        function _applyFocus(el, inView) {
            const ae = document.activeElement;
            const visibleEd = _hasVisibleEditor(el);
            if (ae && ae !== document.body && !el.contains(ae)) {
                if (!visibleEd) {
                    try { if (typeof exitEditMode === "function") exitEditMode(); } catch (e) {}
                }
                try { if (typeof ae.blur === "function") ae.blur(); } catch (e) {}
            }
            selectMsg($(el), {centered: !topId && !inView});
            if (wantEdit) {
                if (!visibleEd || !_focusEditorInside(el)) {
                    enterEditMode();
                    _focusEditorInside(el);
                    setTimeout(() => {
                        const cur = document.getElementById(id);
                        if (cur && !cur.contains(document.activeElement)) _focusEditorInside(cur);
                    }, 50);
                }
            } else {
                exitEditMode();
            }
        }
        function focusTarget() {
            const el = document.getElementById(id);
            const waitEl = waitId ? document.getElementById(waitId) : el;
            if (!el || !waitEl) {
                if (retries-- > 0) requestAnimationFrame(focusTarget);
                return;
            }
            const vh = window.innerHeight || document.documentElement.clientHeight;
            const r = el.getBoundingClientRect();
            const inView = r.top >= 56 && r.bottom <= vh - 24;
            _applyFocus(el, inView);
            if (wantEdit) {
                for (const delay of [140, 320, 600]) {
                    setTimeout(() => {
                        const cur = document.getElementById(id);
                        if (!cur || cur.contains(document.activeElement)) return;
                        if (!_isEmptyComposerFocus()) return;
                        _applyFocus(cur, true);
                    }, delay);
                }
            }
            if (topId) {
                alignTopIfNeeded();
                setTimeout(alignTopIfNeeded, 120);
            }
        }
        focusTarget();
        """
            % (
                json.dumps(frame_id),
                "true" if record_frame_key else "false",
                json.dumps(mid),
                json.dumps(stay_mid),
                json.dumps(stay_mid),
                "true" if edit else "false",
                json.dumps(wait_for_mid),
                json.dumps(wait_for_mid),
                json.dumps(scroll_top_mid),
                json.dumps(scroll_top_mid),
            )
        )
        await self._acall("browser", js, wait=False)

    async def focus_header(self, mid: str) -> None:
        await self.focus_cell(mid, edit=False)

    async def run_cells(self, mid: str) -> Any:
        """Re-execute a dialog message by id (used to auto-resume multi-`$` caller cells on `%return`)."""
        if self._dh is None or not mid or not hasattr(self._dh, "run_cells"):
            return None
        try:
            return await self._acall("run_cells", [mid])
        except TypeError:
            try:
                return await self._acall("run_cells", ids=mid)
            except TypeError:
                return await self._acall("run_cells", mid)

    async def run_prompt(self, mid: str) -> Any:
        """Execute a SolveIt `prompt` message by id via `dialoghelper.core.run_prompt` (falling back to `run_cells`)."""
        if self._dh is None or not mid:
            return None
        if hasattr(self._dh, "run_prompt"):
            return await self._acall("run_prompt", msgid=mid, show=False)
        return await self.run_cells(mid)

    def _unwrap(self, res: Any) -> Any:
        """Resolve an `async def` result from sync code via `dhc.run_sync`; refuse while this thread's loop runs (it would deadlock)."""
        if not inspect.isawaitable(res):
            return res
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self._dh is not None and hasattr(self._dh, "run_sync"):
                return self._dh.run_sync(res)
            return asyncio.run(res)
        getattr(res, "close", lambda: None)()
        raise RuntimeError("dialoghelper is async here: use the awaited top-level form instead of a sync call")

    async def current_msgid(self) -> str | None:
        if self._msgid_override:
            return self._msgid_override
        if self._dh is None:
            return None
        try:
            # Verified in SolveIt: `read_msg(0, relative=True)` returns the currently executing message
            msg = await self._acall("read_msg", 0, relative=True)
            if isinstance(msg, dict) and msg.get("id"):
                return str(msg["id"])
        except Exception:
            pass
        try:
            msgs = await self.find_msgs()
            if msgs:
                return str(msgs[-1].get("id") or "")
        except Exception:
            pass
        return None

    async def read_msg_by_id(self, mid: str) -> dict[str, Any] | None:
        """Read a specific SolveIt message dict by id reliably across `dialoghelper` versions."""
        if self._dh is None or not mid:
            return None
        if hasattr(self._dh, "read_msgid"):
            try:
                msg = await self._acall("read_msgid", mid)
                if isinstance(msg, dict) and msg.get("id"):
                    return msg
            except Exception:
                pass
        try:
            msg = await self._acall("read_msg", id=mid, relative=False)
            if isinstance(msg, dict) and msg.get("id"):
                return msg
        except Exception:
            pass
        try:
            for m in await self.find_msgs():
                if str(m.get("id") or "") == mid:
                    return m
        except Exception:
            pass
        return None

    async def find_msgs(self) -> list[dict[str, Any]]:
        if self._dh is None:
            return []
        res = await self._acall("find_msgs", include_output=True, include_meta=True, include_skipped=True)
        return list(res or [])

    async def add_msg(
        self,
        content: str,
        *,
        msg_type: str = "code",
        msgid: str | None = None,
        position: str = "after",
        output: str = "",
        exported: int = 0,
        skipped: int = 0,
        i_collapsed: int = 0,
        o_collapsed: int = 0,
        heading_collapsed: int = 0,
        pinned: int = 0,
        meta: dict[str, Any] | None = None,
    ) -> str:
        if self._dh is None:
            raise RuntimeError("dialoghelper is not available in this environment")
        mid = await self._acall(
            "add_msg",
            content,
            msg_type=msg_type,
            msgid=msgid,
            position=position,
            output=output,
            exported=exported,
            skipped=skipped,
            i_collapsed=i_collapsed,
            o_collapsed=o_collapsed,
            heading_collapsed=heading_collapsed,
            pinned=pinned,
        )
        if meta:
            await self.update_msg(str(mid), mergemeta=meta)
        return str(mid)

    async def update_msg(self, mid: str, **kwargs: Any) -> Any:
        if self._dh is None:
            return None
        return await self._acall("update_msg", id=mid, **kwargs)

    async def del_msgs(self, mids: list[str]) -> Any:
        if self._dh is None or not mids:
            return None
        # `dialoghelper.core.del_msgs` accepts a list or comma-separated ids depending on version
        try:
            return await self._acall("del_msgs", mids)
        except TypeError:
            return await self._acall("del_msgs", ids=",".join(mids))

    def dialog_link(self, rel_path: str) -> str | None:
        if self._dh is None or not hasattr(self._dh, "dialog_link"):
            return None
        try:
            res = self._unwrap(self._dh.dialog_link(rel_path))
            return str(res) if res else None
        except Exception:
            return None

    async def adialog_link(self, rel_path: str) -> str | None:
        if self._dh is None or not hasattr(self._dh, "dialog_link"):
            return None
        try:
            res = await self._acall("dialog_link", rel_path)
            res = getattr(res, "data", res)  # SolveIt returns an IPython `HTML` object wrapping an `<a>` tag
            return str(res) if res else None
        except Exception:
            return None

class _LitlibAnswer(str):
    """Approved Markdown answer returned by `$?"..."` (behaves as a `str` and renders cleanly as Markdown)."""

    def __new__(cls, text: str, *, cached: bool = False, cache_key: str = "") -> _LitlibAnswer:
        obj = super().__new__(cls, text)
        obj.cached = cached  # type: ignore[attr-defined]
        obj.cache_key = cache_key  # type: ignore[attr-defined]
        return obj

    def _repr_markdown_(self) -> str:
        body = str(self)
        if getattr(self, "cached", False):
            return f"{body}\n\n---\n<sub>⚡ cached `$?` result (`{getattr(self, 'cache_key', '')}`) — reopen with `$?!\"...\"` to inspect or iterate</sub>"
        return body

class _LitlibMessage(str):
    """Plain `str` subclass that renders unquoted multi-line text in IPython/SolveIt while staying a real `str` for Python & AI tools."""

    def _repr_pretty_(self, p: Any, cycle: bool) -> None:
        del cycle
        p.text(str(self))

class _LitlibResult(dict):
    """Real `dict` subclass that renders a crisp 1-line summary in IPython/SolveIt (unless `verbose=True`)."""

    def __init__(self, data: dict[str, Any], summary: str, *, verbose: bool = False) -> None:
        super().__init__(data)
        self._summary = summary
        self._verbose = verbose

    def _repr_pretty_(self, p: Any, cycle: bool) -> None:
        if cycle or self._verbose:
            p.pretty(dict(self))
        else:
            p.text(self._summary)

@dataclass
class ActiveFrame:
    """State for one active inline sub-notebook frame."""

    frame_id: str
    call_name: str
    nb_path: Path
    caller_msgid: str | None
    header_msgid: str | None
    assign_target: str | None
    footer_msgid: str | None = None
    inserted_msgids: list[str] = field(default_factory=list)
    saved_ns: dict[str, Any] = field(default_factory=dict)
    inputs_bound: dict[str, Any] = field(default_factory=dict)
    inputs_spec: str = ""
    replay_caller: bool = False
    direct_parent_return: bool = False
    explicit_edit: bool = False
    raw_call_name: str = ""
    had_inputs_cell: bool = False
    return_type: str | None = None
    added_args: list[str] = field(default_factory=list)
    is_ai_scratch: bool = False
    ai_prompt: str = ""
    ai_context_hash: str = ""
    ai_cache_key: str = ""

    def to_checkpoint(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "call_name": self.call_name,
            "nb_path": str(self.nb_path),
            "caller_msgid": self.caller_msgid,
            "header_msgid": self.header_msgid,
            "footer_msgid": self.footer_msgid,
            "assign_target": self.assign_target,
            "inserted_msgids": list(self.inserted_msgids),
            "inputs_spec": self.inputs_spec,
            "replay_caller": self.replay_caller,
            "direct_parent_return": self.direct_parent_return,
            "explicit_edit": self.explicit_edit,
            "raw_call_name": self.raw_call_name,
            "had_inputs_cell": self.had_inputs_cell,
            "return_type": self.return_type,
            "added_args": list(self.added_args),
            "is_ai_scratch": self.is_ai_scratch,
            "ai_prompt": self.ai_prompt,
            "ai_context_hash": self.ai_context_hash,
            "ai_cache_key": self.ai_cache_key,
        }

__all__ = ['_IPYTHON_HISTORY_RE', '_COMPLETER_DOLLAR_RE', '_is_ipython_internal_key', '_LitlibPause', '_is_litlib_call_node', '_is_direct_return_call', '_needs_caller_replay', '_LitlibPendingUnfold', '_run_now', '_LitlibCard', 'DialogHelperBridge', '_LitlibAnswer', '_LitlibMessage', '_LitlibResult', 'ActiveFrame']
